"""Hear what FL Studio plays: a few seconds of an output device, measured like a render.

The audio comes from the operating system's loopback of an output device (WASAPI on Windows, a
monitor source on Linux) through the optional `soundcard` package. It is the whole device mix:
anything else that plays in those seconds is in it, and its level follows the volume the system
gives FL Studio. macOS has no loopback without a virtual device, and an ASIO driver that owns its
device cannot be heard this way.
"""

from __future__ import annotations

import math
import os
import sys
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import audio
from fl_mcp.paths import data_dir
from fl_mcp.produce import rows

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


MAX_TRACKS = 8
APART_BUDGET_S = 60.0


def _band_levels(x: Any, fs: int) -> dict[str, float]:
    """Level of each band in dB, not as a share: two captures can be set side by side."""
    _, signal, _ = audio._libs()
    mono = x.mean(axis=1).astype("float64")
    freqs, power = signal.welch(mono, fs, window="hann", nperseg=min(8192, len(mono)))
    return {
        name: 10 * math.log10(max(float(power[(freqs >= lo) & (freqs < hi)].sum()), 1e-20))
        for name, lo, hi in audio.BANDS
    }


def collisions(levels: dict[int, dict[str, float]], top: int = 8) -> list[dict[str, Any]]:
    """Pairs of tracks that both put much of their energy into one band at a similar level.

    A band counts for a track when it is within 12 dB of that track's strongest band; two tracks
    collide there when their levels are within 9 dB of each other. The track the band matters
    less to is the one to cut. A score under 0.25 is two tracks that only brush each other."""
    found = []
    order = sorted(levels)
    weight = {t: {b: 1 - (max(v.values()) - v[b]) / 12 for b in v} for t, v in levels.items()}
    for i, a in enumerate(order):
        for b in order[i + 1 :]:
            for name, lo, hi in audio.BANDS:
                wa, wb = weight[a][name], weight[b][name]
                gap = abs(levels[a][name] - levels[b][name])
                score = round((1 - gap / 9) * min(wa, wb), 2)
                if wa <= 0 or wb <= 0 or gap > 9 or score < 0.25:
                    continue
                cut = a if (wa, levels[a][name]) < (wb, levels[b][name]) else b
                found.append(
                    {
                        "tracks": [a, b],
                        "band": name,
                        "hz": [lo, hi],
                        "gap_db": round(gap, 1),
                        "score": score,
                        "cut": cut,
                    }
                )
    found.sort(key=lambda c: -c["score"])
    return found[:top]


def _flow(call: Call, routes: list[tuple[int, int]]) -> dict[int, set[int]]:
    """Which insert plays into which, through a route that carries audio."""
    if not routes:
        return {}
    level = call({"o": "call", "c": [["mixer.getRouteToLevel", a, b] for a, b in routes]})
    out: dict[int, set[int]] = {}
    for (a, b), lv in zip(routes, level, strict=True):
        if isinstance(lv, (int, float)) and lv > 0.0:
            out.setdefault(a, set()).add(b)
    return out


def _with(track: int, flow: dict[int, set[int]]) -> set[int]:
    """The track, what plays into it and what it plays into: all of them stay audible."""
    back: dict[int, set[int]] = {}
    for a, outs in flow.items():
        for b in outs:
            back.setdefault(b, set()).add(a)
    keep = {track}
    for graph in (flow, back):
        todo = [track]
        while todo:
            for nxt in graph.get(todo.pop(), ()):
                if nxt not in keep:
                    keep.add(nxt)
                    todo.append(nxt)
    return keep


def apart(
    call: Call,
    tracks: list[int],
    seconds: float = 6.0,
    bar: float | None = None,
    *,
    record: Callable[[float], tuple[Any, int, str]] = capture,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Hear mixer tracks one at a time and say where two of them crowd the same band.

    FL's own solo is not used: taking a solo off unmutes every track, and a solo keeps the
    target of a level 0 route audible. Every other used insert is muted for the capture and all
    mutes are put back as they were. `seconds` is per track."""
    why = missing()
    if why:
        raise ListenError(why)
    mixer = rows(call, "mixer")
    chans = rows(call, "channels")
    # the mixer list holds inserts that were changed from their defaults; one at its defaults
    # that a channel plays into is in use all the same, and is called by that channel
    names = {int(c[7]): c[1] for c in reversed(chans) if int(c[7]) > 0}
    for r in mixer:
        if int(r[0]) > 0 and (int(r[0]) not in names or r[1] != f"Insert {r[0]}"):
            names[int(r[0])] = r[1]
    wanted = list(dict.fromkeys(tracks))
    if not wanted or len(wanted) > MAX_TRACKS or any(t not in names for t in wanted):
        raise ListenError(
            f"give 1 to {MAX_TRACKS} mixer tracks that are in use, for example '1,2,5'; in use: "
            + ", ".join(f"{t} {names[t]}" for t in sorted(names))
        )
    if any(r[5] for r in mixer):
        raise ListenError("a mixer track is soloed: take the solo off first")
    used = sorted(names)
    before = dict.fromkeys(used, 0)
    before.update({int(r[0]): int(bool(r[4])) for r in mixer if int(r[0]) > 0})
    span = max(1.0, min(seconds, APART_BUDGET_S / len(wanted)))
    flow = _flow(call, [(int(r[0]), int(d)) for r in mixer if int(r[0]) > 0 for d in r[7] if d])
    status = call({"o": "status"})
    now = dict(before)

    def mute(want: dict[int, int]) -> None:
        moves = {t: m for t, m in want.items() if now[t] != m}
        if moves:
            # unknown until FL answers: a request that fails may have muted some of them
            now.update(dict.fromkeys(moves, -1))
            call({"o": "call", "c": [["mixer.muteTrack", t, m] for t, m in moves.items()]})
            now.update(moves)

    if bar is not None:
        call({"o": "tr", "a": "position", "v": bar})
    start = int(call({"o": "call", "c": [["transport.getSongPos", 2]]})[0])
    heard: dict[int, dict[str, Any]] = {}
    levels: dict[int, dict[str, float]] = {}
    device = ""
    try:
        for track in wanted:
            keep = _with(track, flow)
            mute({t: int(t not in keep) for t in used})
            call({"o": "call", "c": [["transport.setSongPos", start, 2]]})
            if not status["play"]:
                call({"o": "tr", "a": "play"})
            try:
                sleep(0.2)  # the mutes and the first audio buffer take a moment
                x, fs, device = record(span)
            finally:
                if not status["play"]:
                    call({"o": "tr", "a": "stop"})
            heard[track] = measure(x, fs)
            if not heard[track].get("silent"):
                levels[track] = _band_levels(x, fs)
    finally:
        try:
            mute(before)
        except Exception as exc:
            left = ", ".join(str(t) for t in used if now[t] != before[t])
            raise ListenError(
                f"the mutes could not be put back ({exc}): check tracks {left} in the mixer"
            ) from exc
    bands = [name for name, _, _ in audio.BANDS]
    table = []
    for track in wanted:
        m = heard[track]
        if not m.get("silent"):
            table.append(
                [
                    track,
                    names[track],
                    m["lufs_i"],
                    round(m["peak_db"], 1),
                    *(m["bands_db"][b] for b in bands),
                ]
            )
    out: dict[str, Any] = {
        "device": device,
        "per_track_s": round(span, 1),
        "cols": ["track", "name", "lufs", "peak_db", *bands],
        "rows": table,
        "collisions": collisions(levels),
    }
    silent = [t for t in wanted if heard[t].get("silent")]
    if silent:
        out["silent"] = silent
    out["note"] = (
        "each track alone with what plays into it and what it plays into; band columns are "
        "shares of that track's energy in dB. Levels follow the system's volume for FL Studio, "
        "so compare tracks with each other, not with a target. For each collision, cut the "
        "'cut' track in that band, or below 250 Hz duck it with fl_mix action=sidechain"
    )
    straight = [c[1] for c in chans if int(c[7]) == 0 and c[2] != "automation"]
    if straight:
        out["note"] += (
            "; channels that play straight into the master are in every capture: "
            + ", ".join(straight[:6])
        )
    return out
