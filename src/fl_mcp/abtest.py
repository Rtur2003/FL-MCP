"""Two versions of one piece of music, before and after a change: put on top of each other to the
sample, made equally loud, and told apart by what is left. The louder one sounds better to
anybody, so nothing is said about tone or punch before the loudness is the same."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from fl_mcp import audio, paths

FARTHEST_S = 10.0  # how far one version may start after the other
SAME_DB = -60.0  # a rest this far below the music is not heard
PLACES = 3


def _shift(np: Any, a: Any, b: Any, fs: int) -> tuple[int, float]:
    """How many samples `a` is behind `b`, and how alike they then are (0 to 1)."""
    from scipy import signal

    slow = max(1, fs // 4000)
    n = min(len(a), len(b), 60 * fs) + round(FARTHEST_S * fs)
    low = [signal.resample_poly(v[:n].mean(axis=1), 1, slow) for v in (a, b)]
    cross = signal.correlate(low[0], low[1], method="fft")
    middle, reach = len(low[1]) - 1, round(FARTHEST_S * fs / slow)
    first = max(0, middle - reach)
    near = first + int(np.abs(cross[first : middle + reach + 1]).argmax()) - middle
    # to the sample, within the step of the slow one
    at, span = near * slow, 2 * slow
    size = 1 << 18
    end = min(len(b), len(a) - at) - span
    start = _loudest(np, b, size, max(0, -at) + span, end)
    if end - start < fs // 4:
        return at, 0.0
    piece = b[start : min(start + size, end)].mean(axis=1).astype("float64")
    wide = a[start + at - span : start + at + len(piece) + span].mean(axis=1).astype("float64")
    fine = signal.correlate(wide, piece, mode="valid", method="fft")
    at += int(np.abs(fine).argmax()) - span
    same = a[start + at : start + at + len(piece)].mean(axis=1).astype("float64")
    alike = float(np.dot(same, piece)) / math.sqrt(
        max(1e-20, float(np.dot(same, same)) * float(np.dot(piece, piece)))
    )
    return at, alike


def _loudest(np: Any, x: Any, size: int, first: int, last: int) -> int:
    if last - first <= size:
        return max(0, first)
    power = np.concatenate([[0.0], np.cumsum(np.square(x[first:last]).mean(axis=1, dtype=float))])
    starts = np.arange(0, last - first - size, size // 4)
    return first + int(starts[(power[starts + size] - power[starts]).argmax()])


def _db(np: Any, x: Any) -> float:
    return 10 * math.log10(float(np.mean(np.square(x, dtype="float64"))) + 1e-20)


def ab(path: str | Path, before: str | Path, out_dir: str | Path | None = None) -> dict[str, Any]:
    """What a change did: `path` is the version after it, `before` the one without. With
    `out_dir` both are written equally loud and starting together, to be heard one after the
    other."""
    np, signal, sf = audio._libs()
    a, fs = audio.load(path)
    b, rate = audio.load(before)
    if rate != fs:
        g = math.gcd(rate, fs)
        b = signal.resample_poly(b, fs // g, rate // g, axis=0).astype("float32")
    wide = max(a.shape[1], b.shape[1])
    a, b = (np.repeat(v, wide, axis=1) if v.shape[1] < wide else v for v in (a, b))
    if min(len(a), len(b)) < fs:
        raise ValueError("both files must be at least a second long")
    late, alike = _shift(np, a, b, fs)
    if abs(alike) < 0.3:
        raise ValueError(
            "these are not two versions of one piece: nothing in them lines up. To compare with "
            "another song leave ops out"
        )
    a, b = a[max(0, late) :], b[max(0, -late) :]
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    loud = [audio.loudness(v, fs)["lufs_i"] for v in (a, b)]
    if None in loud:
        raise ValueError("one of the files is silent")
    out: dict[str, Any] = {"after": str(path), "before": str(before), "dur_s": round(n / fs, 1)}
    out["late_ms"] = round(1000 * late / fs, 2)
    out["louder_lu"] = louder = round(loud[0] - loud[1], 1)
    if alike < 0:
        out["polarity"] = "turned over"
    # the gain at which the least is left of the difference
    gain = float(np.dot(a.ravel().astype("float64"), b.ravel().astype("float64")))
    gain /= max(1e-20, float(np.square(b, dtype="float64").sum()))
    rest = a - gain * b
    out["rest_db"] = left = round(max(-150.0, _db(np, rest) - _db(np, a)), 1)
    raw = a  # the rest is in this level, so its places are compared with it
    a = a * 10 ** (-max(0.0, louder) / 20)
    b = b * 10 ** (min(0.0, louder) / 20)
    if left < SAME_DB:
        change = "nothing" if abs(louder) < 0.1 else f"only the level, by {louder:+.1f} dB"
        out["changed"] = [change]
    else:
        out["changed"] = _changes(np, a, b, fs)
        out["most_changed"] = _places(np, rest, raw, fs)
    if out_dir:
        folder = Path(out_dir).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        out["listen"] = []
        for name, x in ((f"A before {Path(before).stem}", b), (f"B after {Path(path).stem}", a)):
            file = paths.unused(folder / f"{name}.wav")
            sf.write(file, x, fs, subtype="PCM_24")
            out["listen"].append(str(file))
    return out


def _changes(np: Any, a: Any, b: Any, fs: int) -> list[str]:
    """In words, the largest first, at the same loudness."""
    found: list[tuple[float, str]] = []
    tone = [audio.spectrum(v, fs) for v in (a, b)]
    level = [_db(np, v) for v in (a, b)]
    for band, _, _ in audio.BANDS:
        if tone[1][band] < -60 and tone[0][band] < -60:
            continue
        diff = tone[0][band] + level[0] - tone[1][band] - level[1]
        if abs(diff) >= 0.5:
            found.append((abs(diff), f"{band} {diff:+.1f} dB"))
    crest = [audio.peaks(v)["crest_db"] for v in (a, b)]
    if abs(crest[0] - crest[1]) >= 0.5:
        word = "more" if crest[0] > crest[1] else "less"
        size = abs(crest[0] - crest[1])
        found.append((size, f"{word} punch: crest {crest[0] - crest[1]:+.1f} dB"))
    span = [audio.loudness(v, fs)["lra"] for v in (a, b)]
    if None not in span and abs(span[0] - span[1]) >= 0.5:
        found.append((abs(span[0] - span[1]), f"loudness range {span[0] - span[1]:+.1f} LU"))
    room = [audio.stereo(v, fs) for v in (a, b)]
    if room[0] and room[1]:
        diff = room[0]["side_db"] - room[1]["side_db"]
        if abs(diff) >= 0.5 and max(room[0]["side_db"], room[1]["side_db"]) > -40:
            word = "wider" if diff > 0 else "narrower"
            found.append((abs(diff), f"{word}: side {diff:+.1f} dB"))
    return [text for _, text in sorted(found, reverse=True)] or ["less than 0.5 dB of anything"]


def _places(np: Any, rest: Any, a: Any, fs: int) -> list[dict[str, float]]:
    """The seconds in which the most is left, next to how loud the music is there."""
    size = max(fs, len(rest) // 40)
    spans = [(k, min(len(rest), k + size)) for k in range(0, len(rest) - size // 2, size)]
    table = [(_db(np, rest[p:q]), _db(np, a[p:q]), p, q) for p, q in spans]
    table.sort(reverse=True)
    return [
        {"from_s": round(p / fs, 1), "to_s": round(q / fs, 1), "rest_db": round(r - m, 1)}
        for r, m, p, q in table[:PLACES]
    ]
