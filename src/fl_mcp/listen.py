"""Hear what FL Studio plays: a few seconds of an output device, measured like a render.

The audio comes from the operating system's loopback of an output device (WASAPI on Windows, a
monitor source on Linux) through the optional `soundcard` package. It is the whole device mix:
anything else that plays in those seconds is in it, and its level follows the volume the system
gives FL Studio. macOS has no loopback without a virtual device, and an ASIO driver that owns its
device cannot be heard this way.
"""

from __future__ import annotations

import os
import sys
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import audio
from fl_mcp.paths import data_dir

RATE = 48000
SILENT_DB = -70.0
DEVICE_ENV = "FL_MCP_LISTEN_DEVICE"

Call = Callable[[dict[str, Any]], Any]


class ListenError(ValueError):
    pass


def missing() -> str | None:
    """Why listening cannot work here, or None when it can."""
    import importlib.util

    if not audio.available():
        return (
            "listening needs numpy, scipy and soundfile: install fl-mcp with the listen extra "
            "(uv tool install 'fl-mcp[listen]')"
        )
    if importlib.util.find_spec("soundcard") is None:
        return (
            "listening needs the soundcard package: install fl-mcp with the listen extra "
            "(uv tool install 'fl-mcp[listen]')"
        )
    if sys.platform == "darwin" and not os.environ.get(DEVICE_ENV):
        return (
            "macOS cannot record its own output: send FL Studio to a virtual device such as "
            f"BlackHole and name it in {DEVICE_ENV}"
        )
    return None


def capture(seconds: float, device: str | None = None) -> tuple[Any, int, str]:
    """Record the output device (or the named one) for `seconds`: samples, rate, device name."""
    try:
        import soundcard  # its first import initialises COM for the thread it happens in
    except (ImportError, RuntimeError, OSError) as exc:
        raise ListenError(f"audio capture could not start: {exc}") from None
    held = False
    if sys.platform == "win32":  # COM is per thread, and each tool call runs in another one
        import ctypes

        held = ctypes.windll.ole32.CoInitializeEx(None, 0) in (0, 1)
    try:
        name = device or os.environ.get(DEVICE_ENV)
        try:
            if name:
                mic = soundcard.get_microphone(name, include_loopback=True)
            else:
                mic = soundcard.get_microphone(
                    str(soundcard.default_speaker().id), include_loopback=True
                )
        except (IndexError, RuntimeError) as exc:
            raise ListenError(
                f"no output device to listen to ({exc or 'none found'}); name one in {DEVICE_ENV}"
            ) from None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a gap before the first block is expected
            try:
                with mic.recorder(samplerate=RATE, channels=2) as rec:
                    data = rec.record(numframes=int(seconds * RATE))
            except RuntimeError as exc:
                raise ListenError(f"could not record '{mic.name}': {exc}") from None
        return data, RATE, str(mic.name)
    finally:
        if held:
            ctypes.windll.ole32.CoUninitialize()


def measure(x: Any, fs: int) -> dict[str, Any]:
    """Loudness, peaks, stereo field and spectrum of captured samples."""
    p = audio.peaks(x)
    if p["peak_db"] < SILENT_DB:
        return {
            "silent": True,
            "why": "nothing reached the output device: FL Studio may be using an ASIO driver "
            "that Windows cannot hear, another output device, or a muted master",
        }
    return {
        **audio.loudness(x, fs),
        "true_peak_db": audio.true_peak(x),
        "peak_db": p["peak_db"],
        "crest_db": p["crest_db"],
        "stereo": audio.stereo(x, fs),
        "bands_db": audio.spectrum(x, fs),
    }


def _keep(x: Any, fs: int) -> Path:
    """The capture as a file, so compare and masking can take it as `path`."""
    _, _, sf = audio._libs()
    out = data_dir() / "listen" / "last.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), x, fs, subtype="PCM_24")
    return out


def hear(
    call: Call,
    seconds: float = 6.0,
    bar: float | None = None,
    *,
    record: Callable[[float], tuple[Any, int, str]] = capture,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Play (from `bar` if given), record the output, stop again if we started playback."""
    why = missing()
    if why:
        raise ListenError(why)
    was_playing = call({"o": "status"})["play"]
    if bar is not None:
        call({"o": "tr", "a": "position", "v": bar})
    if not was_playing:
        call({"o": "tr", "a": "play"})
    try:
        if not was_playing:
            sleep(0.2)  # the first audio buffer takes a moment to reach the device
        x, fs, device = record(seconds)
    finally:
        if not was_playing:
            call({"o": "tr", "a": "stop"})
    out: dict[str, Any] = {
        "heard_s": round(len(x) / fs, 1),
        "device": device,
        **measure(x, fs),
    }
    if not out.get("silent"):
        out["file"] = str(_keep(x, fs))
        out["note"] = (
            "the whole device mix at the volume the system gives FL Studio: trust the "
            "balance, width and dynamics; for release loudness and true peak, render"
        )
    return out
