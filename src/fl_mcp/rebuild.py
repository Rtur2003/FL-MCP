"""A drum loop as a project that can be edited: its hits as notes, each drum as a sample cut out of
the loop itself. The drums are read as in `transcribe`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fl_mcp import audio, paths, transcribe

# lane -> the longest a cut of it gets in seconds, below what Hz the rest of a kick is taken out,
# the colour of its channel
_LANES = {
    "kick": (0.6, 0, "#d9534f"),
    "snare": (0.6, 90, "#f0ad4e"),
    "hat": (0.15, 400, "#5bc0de"),
    "open": (0.7, 400, "#5bc0de"),
    "cymbal": (2.5, 250, "#9b8bd9"),
    "tom": (0.8, 0, "#8fbf6f"),
}
_ALONE_S = 0.03  # hits closer than this sound as one
_BEFORE_S = 0.004


Hit = tuple[float, str, float]  # second, lane, strength


def _best(found: list[Hit], lane: str, end: float) -> tuple[Hit, float, list[str]]:
    """(hit, length, what else sounds in it) for the hit of `lane` that stands most alone."""
    best: tuple[float, Hit, float, list[str]] = (-1.0, (0.0, lane, 0.0), 0.0, [])
    for at, name, strength in found:
        if name != lane:
            continue
        others = [(t, n) for t, n, _ in found if (t, n) != (at, name)]
        beside = sorted({n for t, n in others if abs(t - at) <= _ALONE_S and n != lane})
        after = min([t for t, _ in others if t > at + _ALONE_S], default=end) - at
        room = min(1.0, after / min(0.3, _LANES[lane][0]))
        score = (0.1 if beside else 1.0) * room * (0.3 + strength)
        if score > best[0]:
            best = (score, (at, name, strength), after, beside)
    return best[1:]


def _once(found: list[Hit], cuts: dict[str, tuple[Hit, float, list[str]]]) -> list[Hit]:
    """The hits without those that sound in the cut of another drum that plays at that time."""
    left = list(found)
    for lane in ("snare", "kick", "tom", "cymbal", "open", "hat"):
        for other in cuts[lane][2] if lane in cuts else ():
            times = [t for t, name, _ in left if name == lane]
            left = [
                (t, name, v)
                for t, name, v in left
                if name != other or all(abs(t - at) > _ALONE_S for at in times)
            ]
    return left


def _cut(x: Any, fs: int, at: float, length: float, lowest: float) -> Any:
    np, signal, _ = audio._libs()
    first = max(0, int((at - _BEFORE_S) * fs))
    part = x[first : first + int((length + _BEFORE_S) * fs)].astype("float64")
    if lowest and len(part) > 64:
        part = signal.sosfiltfilt(signal.butter(2, lowest, "high", fs=fs, output="sos"), part, 0)
    rise, fall = min(len(part), int(0.001 * fs)), min(len(part), int(0.012 * fs))
    part[:rise] *= np.linspace(0, 1, rise)[:, None]
    part[len(part) - fall :] *= np.linspace(1, 0, fall)[:, None]
    return part


def score(
    path: str | Path, bpm: float | None = None, out_dir: str | Path | None = None
) -> dict[str, Any]:
    """The score of `flp.build_from_score` that plays the loop again, with its samples written."""
    np, _, sf = audio._libs()
    file = paths.allowed(path)
    y = transcribe._mono(file)
    found = transcribe.hits(y)
    if len(found) < 2:
        raise ValueError(f"no drums in {file.name}")
    seconds = len(y) / transcribe.FS
    tempo, sure, other = transcribe.drum_tempo(found, seconds, bpm)
    bars = transcribe.Bars(found, tempo, seconds)
    x, fs = audio.load(file)
    folder = Path(out_dir) if out_dir else paths.data_dir() / "samples" / "cut" / file.stem
    folder.mkdir(parents=True, exist_ok=True)
    cuts = {
        lane: _best(found, lane, len(x) / fs) for lane in _LANES if lane in {f[1] for f in found}
    }
    notes = _once(found, cuts)
    channels: list[dict[str, Any]] = []
    mixed, peaks = {}, []
    for lane, (longest, lowest, color) in _LANES.items():
        mine = [f for f in notes if f[1] == lane]
        if not mine:
            continue
        (at, _, loudness), after, beside = cuts[lane]
        cut = _cut(x, fs, at, min(longest, after - _BEFORE_S), 0 if beside else lowest)
        peak = float(np.abs(cut).max(initial=0.0))
        if peak <= 0:
            continue
        if beside:
            mixed[lane] = " + ".join(beside)
        wav = paths.unused(folder / f"{lane}.wav")
        sf.write(wav, cut * 0.98 / peak, fs, subtype="PCM_24")
        peaks.append(peak)
        channels.append(
            {
                "name": lane.capitalize(),
                "wav": str(wav),
                "insert": len(channels) + 1,
                "color": color,
                # the hit that was cut plays at velocity 100, the others as much harder or softer
                "events": [
                    [
                        round(float(max(0.0, t - bars.zero)) * tempo / 60, 4),
                        0.25,
                        60,
                        max(15, min(127, round(100 * (v / max(0.01, loudness)) ** 0.7))),
                    ]
                    for t, _, v in mine
                ],
            }
        )
    top = max(peaks)
    for channel, peak in zip(channels, peaks, strict=True):
        channel["level_db"] = round(float(20 * np.log10(peak / top)), 1)
    remarks = [
        f"the {lane} never plays alone: its cut has {other} in it, so that plays no note of its "
        "own at the same time"
        for lane, other in mixed.items()
    ]
    if other:
        remarks.append(f"it may be {other:g} BPM as well: call with bpm={other:g} to read it so")
    if sure < 0.5:
        remarks.append("the tempo is a guess: give bpm when you know it")
    return {
        "score": {
            "tempo": tempo,
            "time_unit": "beats",
            "sections": [[0, file.stem[:40]]],
            "channels": channels,
        },
        "bars": bars.count,
        "starts_at_s": round(float(bars.zero), 3),
        "swing_pct": bars.groove()["swing_pct"],
        **({"remarks": remarks} if remarks else {}),
    }
