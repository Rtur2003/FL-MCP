"""Hear what FL Studio plays: a few seconds of an output device, measured like a render.

On Windows the audio is what FL Studio itself plays (`tap`). Where that is not possible it is the
operating system's loopback of an output device (WASAPI on Windows, a monitor source on Linux)
through the optional `soundcard` package: the whole device mix, with anything else that plays in
those seconds in it. The level follows the volume the system gives FL Studio. While it records,
FL's own linear peak on the master is read as well; where one of those readings and the capture
show the same moment, the capture is brought to FL's level, and what comes back is what leaves
FL's master, whatever the system's volume. macOS has no loopback without a virtual device, and
an ASIO driver that owns its device cannot be heard this way.
"""

from __future__ import annotations

import contextlib
import math
import os
import sys
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from fl_mcp import audio, tap
from fl_mcp.paths import data_dir, unused
from fl_mcp.produce import rows, send

RATE = 48000
SILENT_DB = -70.0
DEVICE_ENV = "FL_MCP_LISTEN_DEVICE"
MIC_ENV = "FL_MCP_MIC"  # 1, or the name of a microphone; without it no microphone is opened
ALONE = "FL Studio alone"  # the name of the output when it is not a device

MAX_RAISE_DB = 60.0  # a capture further under FL's own peak than this is noise, not FL
# FL shows one peak of its master for 80 to 90 ms, and the device plays that sound 50 to 165 ms
# after FL first shows it (FL Studio 25.2.5, docs/FL_STUDIO_NOTES.md). A reading is compared
# with the capture from BEFORE_S ahead of it to AFTER_S past it, which holds that sound with
# room for a slower device.
BEFORE_S, AFTER_S = 0.25, 0.45
SHOWN_S = 0.1  # the longest FL shows one peak
GAP_S = 0.05  # readings further apart than this may have missed a peak
FAINT = 0.003  # a master peak under -50 dBFS says nothing about the level
MOMENTS = 6  # how many moments of one capture are compared; they have to agree

Call = Callable[[dict[str, Any]], Any]


class ListenError(ValueError):
    pass


def missing() -> str | None:
    """Why listening cannot work here, or None when it can."""
    import importlib.util

    from fl_mcp import clients

    if not audio.available():
        return (
            "listening needs numpy, scipy and soundfile: install fl-mcp with the listen extra "
            f"({clients.install_command('audio,listen')})"
        )
    if _alone():
        return None
    if importlib.util.find_spec("soundcard") is None:
        return (
            "listening needs the soundcard package: install fl-mcp with the listen extra "
            f"({clients.install_command('audio,listen')})"
        )
    if sys.platform == "darwin" and not os.environ.get(DEVICE_ENV):
        return (
            "macOS cannot record its own output: send FL Studio to a virtual device such as "
            f"BlackHole and name it in {DEVICE_ENV}"
        )
    return None


def _soundcard() -> Any:
    """The soundcard module, or ListenError when the system's audio cannot be reached.

    Its first import does real work: on Windows it initialises COM, on Linux it connects to
    PulseAudio (or PipeWire's PulseAudio server) right away. With no such server running, as
    on a headless box, under WSL or over SSH, that connection fails as a bare AssertionError,
    and `python -c` makes it raise IndexError while it names the program. Both reached the
    caller as a crash instead of a reason."""
    try:
        import soundcard  # its first import initialises COM for the thread it happens in
    except (ImportError, RuntimeError, OSError) as exc:
        raise ListenError(f"audio capture could not start: {exc}") from None
    except Exception as exc:  # AssertionError, IndexError, ... from inside the package
        why = (
            "no PulseAudio or PipeWire sound server answered"
            if sys.platform.startswith("linux")
            else f"{type(exc).__name__}: {exc}".rstrip(": ")
        )
        raise ListenError(f"audio capture could not start: {why}") from None
    return soundcard


def _alone() -> int | None:
    """The process of FL Studio when it can be heard without the rest of the device."""
    return None if os.environ.get(DEVICE_ENV) else tap.program()


@contextlib.contextmanager
def output(device: str | None = None, mic: bool = False) -> Iterator[tuple[Any, str]]:
    """A recorder of FL Studio, or of the output device (or the named one), and its name. With
    `mic` it is a microphone."""
    if pid := None if device or mic else _alone():
        alone = tap.Tap(pid)
        try:
            alone.__enter__()
        except (tap.TapError, OSError):
            pass  # an FL that runs as administrator, or a Windows without this: the device then
        else:
            try:
                yield alone, ALONE
            except tap.TapError as exc:
                raise ListenError(f"could not record FL Studio: {exc}") from None
            finally:
                alone.__exit__()
            return
    soundcard = _soundcard()
    # a gap before the first block is expected, and a busy computer makes more
    warnings.filterwarnings("ignore", message="data discontinuity")
    held = False
    if sys.platform == "win32":  # COM is per thread, and each tool call runs in another one
        import ctypes

        held = ctypes.windll.ole32.CoInitializeEx(None, 0) in (0, 1)
    try:
        name = device or (None if mic else os.environ.get(DEVICE_ENV))
        try:
            if name:
                source = soundcard.get_microphone(name, include_loopback=not mic)
            elif mic:
                source = soundcard.default_microphone()
            else:
                source = soundcard.get_microphone(
                    str(soundcard.default_speaker().id), include_loopback=True
                )
        except (IndexError, RuntimeError) as exc:
            what, where = ("microphone", MIC_ENV) if mic else ("output device", DEVICE_ENV)
            raise ListenError(
                f"no {what} to listen to ({exc or 'none found'}); name one in {where}"
            ) from None
        try:
            with source.recorder(samplerate=RATE, channels=2) as rec:
                yield rec, str(source.name)
        except RuntimeError as exc:
            raise ListenError(f"could not record '{source.name}': {exc}") from None
    finally:
        if held:
            ctypes.windll.ole32.CoUninitialize()


def default_output() -> str | None:
    """The device `output` opens when none is named, for a thread that has it open; None when
    the environment names one or the system has none."""
    if os.environ.get(DEVICE_ENV):
        return None
    if pid := _alone():
        return f"process {pid}"
    try:
        return str(_soundcard().default_speaker().id)
    except (ListenError, IndexError, RuntimeError):
        return None


def capture(seconds: float, device: str | None = None) -> tuple[Any, int, str]:
    """Record the output device (or the named one) for `seconds`: samples, rate, device name."""
    with output(device) as (rec, name):
        return rec.record(numframes=int(seconds * RATE)), RATE, name


def microphone(seconds: float) -> dict[str, Any]:
    """Record the user, who has to have switched this on, into a file of the data folder."""
    wanted = os.environ.get(MIC_ENV, "").strip()
    if wanted.lower() in ("", "0", "off", "no", "false"):
        raise ListenError(
            f"the microphone is switched off: the user turns it on with {MIC_ENV}=1 (or the name "
            "of a microphone) in the server's environment. A recording made elsewhere is read "
            "with path=<file>"
        )
    np, _, sf = audio._libs()
    named = None if wanted.lower() in ("1", "on", "yes", "true") else wanted
    with output(named, mic=True) as (rec, name):
        x = rec.record(numframes=int(seconds * RATE))
    if not len(x) or float(np.abs(x).max()) < 10 ** (SILENT_DB / 20):
        raise ListenError(
            f"'{name}' gave silence: it is muted, or the system's privacy settings keep programs "
            f"from the microphone; {MIC_ENV} can name another one"
        )
    folder = data_dir() / "recordings"
    folder.mkdir(parents=True, exist_ok=True)
    file = unused(folder / f"mic {time.strftime('%Y-%m-%d %H%M%S')}.wav")
    sf.write(file, x, RATE, subtype="PCM_24")
    return {"file": str(file), "from": name, "seconds": round(len(x) / RATE, 1)}


Reading = tuple[float, float, float]  # asked at, answered at (time.monotonic()), linear peak


@contextlib.contextmanager
def master_peak(call: Call) -> Iterator[list[Reading]]:
    """While the body records, read the linear peak FL shows on its master, as often as the
    bridge answers; oldest first.

    The list stays empty when the script does not report that peak. It is read on a second
    thread because the recording blocks this one; the two never ask FL anything at the same
    moment, since this thread only waits while the other reads. Measured on FL Studio 25.2.5:
    the reading is the sample peak also for one short hit, where the track meter is up to 5 dB
    low (docs/FL_STUDIO_NOTES.md)."""
    reads: list[Reading] = []
    stop = threading.Event()

    def watch() -> None:
        while True:
            asked = time.monotonic()
            try:
                m = call({"o": "peaks", "t": [0]}).get("m")
            except Exception:
                return  # the capture is the result; these readings are an extra
            if not isinstance(m, (int, float)):
                return
            reads.append((asked, time.monotonic(), float(m)))
            if stop.is_set():
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield reads
    finally:
        stop.set()
        thread.join()


def at_fl_level(x: Any, fs: int, reads: list[Reading], end: float) -> tuple[Any, float | None]:
    """The capture, which ended at `end`, scaled to the level FL had on its master, and the dB
    it was raised by; unchanged, with None, when no moment of the two can be matched.

    The loudest reading and the capture's peak are not compared as they are: a hit just before
    the recorder started is in the readings and not in the capture. A reading is used when the
    capture holds all of the time around it, and when nothing louder was read in the time whose
    sound that part of the capture holds: then the loudest sample there is the one FL read.
    The loudest such moments of a capture have to give the same answer, and nothing in it may
    come back louder than the loudest reading."""
    np, _, _ = audio._libs()
    if len(reads) < 2 or not len(x):
        return x, None
    asked, answered, m = (np.array(col) for col in zip(*reads, strict=True))
    start = end - len(x) / fs
    found: list[float] = []
    moments: list[float] = []
    for i in np.argsort(-m, kind="stable"):
        if m[i] < FAINT or len(found) == MOMENTS:
            break
        first, last = asked[i] - BEFORE_S, answered[i] + AFTER_S
        if first < start or last > end:
            continue  # the capture does not hold all that surrounds it
        if any(abs(asked[i] - at) < BEFORE_S + AFTER_S for at in moments):
            continue  # that moment has been compared
        # readings that could show a sound from that part of the capture
        lo, hi = first - AFTER_S, last + SHOWN_S
        if asked[0] > lo or answered[-1] < min(hi, end):
            continue  # FL was not read all around it
        a, b = np.searchsorted(answered, lo), np.searchsorted(asked, hi, side="right")
        if m[a:b].max() > m[i] or (asked[a + 1 : b] - answered[a : b - 1]).max(initial=0) > GAP_S:
            continue
        heard = float(np.abs(x[int((first - start) * fs) : int((last - start) * fs)]).max())
        if heard <= 0:
            break
        found.append(20 * math.log10(float(m[i]) / heard))
        moments.append(float(asked[i]))
    # moments that disagree, or FL quieter than the device: something else played there as well
    if not found or max(found) - min(found) > 0.3 or not -0.5 <= found[0] <= MAX_RAISE_DB:
        return x, None
    gain = 10 ** (found[0] / 20)
    # the same when a sound elsewhere in the capture would come back louder than FL ever was;
    # the first moments may hold a sound from before FL was read
    known = x[max(0, int((asked[0] + AFTER_S - start) * fs)) :]
    if len(known) and float(np.abs(known).max()) * gain > float(m.max()) * 10 ** (0.3 / 20):
        return x, None
    return x * gain, round(found[0], 1)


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
        with master_peak(call) as reads:
            if not was_playing:
                sleep(0.2)  # the first audio buffer takes a moment to reach the device
            x, fs, device = record(seconds)
            end = time.monotonic()
    finally:
        if not was_playing:
            call({"o": "tr", "a": "stop"})
    x, raised = at_fl_level(x, fs, reads, end)
    top = max((r[2] for r in reads), default=None)
    out: dict[str, Any] = {
        "heard_s": round(len(x) / fs, 1),
        "device": device,
        **measure(x, fs),
    }
    if out.get("silent"):
        if top:
            out["why"] = (
                f"FL Studio's master peaked at {20 * math.log10(top):.1f} dBFS, but nothing "
                f"reached the output device '{device}': FL Studio may be using an ASIO driver "
                "that Windows cannot hear or another output device, or the system's volume for "
                "FL Studio is at zero"
            )
        elif top is not None:
            out["why"] = (
                "FL Studio's master was silent too: nothing plays at this position, or the "
                "master is muted"
            )
        return out
    out["file"] = str(_keep(x, fs))
    if raised is None:
        out["note"] = (
            f"{device if device == ALONE else 'the whole device mix'} at the volume the system "
            "gives FL Studio (no moment of it "
            "could be matched to FL's own master peak; a longer capture usually can)" + _trust(out)
        )
    else:
        out["raised_db"] = raised
        out["note"] = (
            "levels are what leaves FL Studio's master: the capture was raised by raised_db, "
            "the difference between a peak FL read there and the same moment in the capture, "
            "so they do not follow the system's volume. "
            + ("" if device == ALONE else "Anything else that played on the device is in it. ")
            + "For a release number, render"
        )
    return out


def _trust(out: dict[str, Any]) -> str:
    """What a capture can be judged on: width needs two channels, loudness a few seconds."""
    if out.get("lufs_i") is None:
        return ": too short to judge the mix, so hear it for longer"
    said = ["balance"] + (["width"] if out.get("stereo") else []) + ["dynamics"]
    words = ", ".join(said[:-1]) + " and " + said[-1] if len(said) > 1 else said[0]
    return f": trust the {words}; for release loudness and true peak, render"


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


def collisions(
    levels: dict[int, dict[str, float]],
    top: int = 8,
    together: dict[int, set[int]] | None = None,
) -> list[dict[str, Any]]:
    """Pairs of tracks that both put much of their energy into one band at a similar level.

    A band counts for a track when it is within 12 dB of that track's strongest band; two tracks
    collide there when their levels are within 9 dB of each other. The track the band matters
    less to is the one to cut. A score under 0.25 is two tracks that only brush each other.

    `together` names, per track, the tracks that were audible with it. A bus and a track that
    feeds it are one signal heard twice, not two tracks in one band, so such a pair is left out."""
    found = []
    order = sorted(levels)
    weight = {t: {b: 1 - (max(v.values()) - v[b]) / 12 for b in v} for t, v in levels.items()}
    one = together or {}
    for i, a in enumerate(order):
        for b in order[i + 1 :]:
            if b in one.get(a, ()) or a in one.get(b, ()):
                continue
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


# where the mixer's own three-band EQ answers a collision: band, then Hz. 0 is the low shelf,
# 1 the peak, 2 the high shelf
EQ_MOVES = {
    "sub": (0, 80),
    "bass": (0, 200),
    "low_mid": (1, 350),
    "mid": (1, 1000),
    "high_mid": (1, 3500),
    "high": (2, 8000),
    "air": (2, 12000),
}
EQ_KIND = ("low shelf", "peak", "high shelf")


def plan_cuts(
    hits: list[dict[str, Any]],
    levels: dict[int, dict[str, float]],
    held: dict[tuple[int, int], float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One EQ move per track, for its worst collision that can be cut: 2 to 4 dB by how close
    the two are.

    A track whose weight is in the low end is not cut there: the low shelf would take that
    weight with it, and a kick and a bass that both live there want a sidechain, not an EQ. A
    band of the mixer's EQ that already holds a move (`held`: dB by track and EQ band) is left
    alone, because someone set it for a reason. Either way the track's next collision is
    looked at."""
    cuts: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    done: set[int] = set()
    told: set[tuple[int, int]] = set()
    has = held or {}
    for hit in hits:
        track, band = hit["cut"], hit["band"]
        if track in done:
            continue
        eq_band, hz = EQ_MOVES[band]
        other = next(t for t in hit["tracks"] if t != track)
        strongest = max(levels[track], key=lambda b: levels[track][b])
        duck = (
            f"duck it under track {other} with fl_mix action=sidechain targets='{other}->{track}'"
        )
        if band in ("sub", "bass") and max(levels[track].values()) - levels[track][band] < 0.5:
            why = f"its strongest band: {duck}"
        elif eq_band == 0 and strongest in ("sub", "bass"):
            why = f"the low shelf would also cut its strongest band, {strongest}: {duck}"
        elif abs(has.get((track, eq_band), 0.0)) > 0.25:
            why = (
                f"its {EQ_KIND[eq_band]} already holds {round(has[(track, eq_band)], 1)} dB: "
                "change it with an EQ plugin and fl_param"
            )
        else:
            done.add(track)
            cuts.append(
                {
                    "track": track,
                    "band": band,
                    "eq_band": eq_band,
                    "eq": f"{EQ_KIND[eq_band]} {hz} Hz",
                    "gain_db": round(-(2 + 2 * hit["score"]), 1),
                }
            )
            continue
        if (track, eq_band) not in told:  # say it once for each band of the EQ
            told.add((track, eq_band))
            skipped.append({"track": track, "band": band, "why": why})
    return cuts, skipped


def _held(call: Call, hits: list[dict[str, Any]]) -> dict[tuple[int, int], float]:
    """The gain in dB of every mixer EQ band a cut could land on."""
    keys = sorted({(h["cut"], EQ_MOVES[h["band"]][0]) for h in hits})
    if not keys:
        return {}
    gains = call({"o": "call", "c": [["mixer.getEqGain", t, b, 1] for t, b in keys]})
    return {k: float(g) for k, g in zip(keys, gains, strict=True) if isinstance(g, (int, float))}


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
    cut: bool = False,
    record: Callable[[float], tuple[Any, int, str]] = capture,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Hear mixer tracks one at a time and say where two of them crowd the same band.

    FL's own solo is not used: taking a solo off unmutes every track, and a solo keeps the
    target of a level 0 route audible. Every other used insert is muted for the capture and all
    mutes are put back as they were. `seconds` is per track.

    With `cut`, each collision's track is cut in that band on the mixer's own EQ and heard
    again, so the result says what the cut measured, not what it was meant to do."""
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
    span = max(1.0, min(seconds, APART_BUDGET_S / (len(wanted) * (2 if cut else 1))))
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
    loose: set[int] = set()  # heard, but not brought to the level FL's master had
    device = ""

    def hear_each(which: list[int], into: dict[int, dict[str, float]]) -> None:
        nonlocal device
        for track in which:
            keep = _with(track, flow)
            mute({t: int(t not in keep) for t in used})
            call({"o": "call", "c": [["transport.setSongPos", start, 2]]})
            if not status["play"]:
                call({"o": "tr", "a": "play"})
            try:
                with master_peak(call) as reads:
                    sleep(0.2)  # the mutes and the first audio buffer take a moment
                    x, fs, device = record(span)
                    end = time.monotonic()
            finally:
                if not status["play"]:
                    call({"o": "tr", "a": "stop"})
            x, raised = at_fl_level(x, fs, reads, end)
            heard[track] = measure(x, fs)
            into.pop(track, None)
            loose.discard(track)
            if not heard[track].get("silent"):
                into[track] = _band_levels(x, fs)
                if raised is None:
                    loose.add(track)

    cuts: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    left: list[dict[str, Any]] | None = None
    unheard = ""
    sent = False
    together = {t: _with(t, flow) for t in wanted}
    try:
        hear_each(wanted, levels)
        hits = collisions(levels, together=together)
        if cut and hits:
            cuts, skipped = plan_cuts(hits, levels, _held(call, hits))
        if cuts:
            ops = [
                {
                    "o": "eq",
                    "i": c["track"],
                    "b": c["eq_band"],
                    "f": EQ_MOVES[c["band"]][1],
                    "g": c["gain_db"],
                }
                for c in cuts
            ]
            sent = True  # from here on FL may hold the cuts: whatever happens, name them
            try:
                lost = send(call, ops, "cut colliding bands")
            except Exception as exc:
                on = ", ".join(str(c["track"]) for c in cuts)
                raise ListenError(
                    f"the EQ cuts on tracks {on} were sent but FL did not confirm them ({exc}): "
                    "fl_transport action=rollback takes back any that arrived"
                ) from exc
            for c in cuts:
                c.pop("eq_band")
            after = dict(levels)
            first = dict(heard)
            try:
                hear_each([c["track"] for c in cuts], after)
            except Exception as exc:
                unheard = str(exc)
                heard.clear()  # a pass that stopped half-way: keep the rows of one moment
                heard.update(first)
            else:
                for c in cuts:
                    if c["track"] in after:
                        c["measured_db"] = round(
                            after[c["track"]][c["band"]] - levels[c["track"]][c["band"]], 1
                        )
                left = collisions(after, together=together)
    finally:
        try:
            mute(before)
        except Exception as exc:
            stuck = ", ".join(str(t) for t in used if now[t] != before[t])
            made = ", ".join(str(c["track"]) for c in cuts) if sent else ""
            raise ListenError(
                f"the mutes could not be put back ({exc}): check tracks {stuck} in the mixer"
                + (
                    f"; EQ cuts were made on tracks {made}: fl_transport action=rollback takes "
                    "them back"
                    if made
                    else ""
                )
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
        "collisions": hits,
    }
    if cuts:
        out["cuts"] = cuts
        if unheard:
            out["not_measured"] = unheard
        else:
            out["left"] = left
        if lost:
            out["not_kept"] = lost
    if skipped:
        out["skipped"] = skipped
    silent = [t for t in wanted if heard[t].get("silent")]
    if silent:
        out["silent"] = silent
    out["note"] = (
        "each track alone with what plays into it and what it plays into (a bus and a track "
        "that feeds it are not compared with each other); band columns are "
        "shares of that track's energy in dB. "
    )
    if not loose:
        out["note"] += (
            "lufs and peak_db are what leaves FL Studio's master with that track alone: each "
            "capture was raised to the level FL read there, so they do not follow the system's "
            "volume and a short hit reads at its real peak. "
        )
    else:
        if len(loose) < len(table):
            out["device_level"] = sorted(loose)
        out["note"] += (
            (
                "No moment of a capture could be matched to FL Studio's own master peak, so levels"
                if len(loose) == len(table)
                else "The tracks in device_level could not be matched to FL Studio's own "
                "master peak: their levels"
            )
            + " follow the system's volume for FL Studio: compare those tracks with each "
            "other, not with a target (more seconds usually match). "
        )
    if unheard:
        out["note"] += (
            "The cuts were made on the mixer's own EQ but could not be heard again (see "
            "not_measured), so rows are the tracks before the cuts: fl_transport "
            "action=rollback takes them back"
        )
    elif cuts:
        out["note"] += (
            "rows are the tracks after the cuts; measured_db is how far each cut moved its band "
            "(a cut of 3 dB in the middle of a band moves the whole band by less). The cuts are "
            "on the mixer's own EQ: fl_transport action=rollback takes them back"
        )
    elif cut:
        out["note"] += "Nothing was cut" + (": see skipped" if skipped else "")
    else:
        out["note"] += (
            "For each collision, cut the 'cut' track in that band (apply=true does it and "
            "measures again), or below 250 Hz duck it with fl_mix action=sidechain"
        )
    straight = [c[1] for c in chans if int(c[7]) == 0 and c[2] != "automation"]
    if straight:
        out["note"] += (
            "; channels that play straight into the master are in every capture: "
            + ", ".join(straight[:6])
        )
    return out
