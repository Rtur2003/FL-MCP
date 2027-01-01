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


def _mono(np: Any, x: Any) -> Any:
    x = np.asarray(x)
    return x.astype("float64") if x.ndim == 1 else x.mean(axis=1, dtype="float64")


def _side(np: Any, x: Any) -> Any:
    x = np.asarray(x)
    if x.ndim == 1 or x.shape[1] < 2:
        return None
    return (x[:, 0].astype("float64") - x[:, 1]) * 0.5


def _read_as_side(np: Any, a: Any, b: Any) -> bool:
    """Both versions read as the side only when one of them has no middle: one choice for
    both, so a change of width or level stays the same signal."""
    sa, sb = _side(np, a), _side(np, b)
    if sa is None or sb is None or not len(sa) or not len(sb):
        return False
    ea, eb = float(np.square(sa).sum()), float(np.square(sb).sum())
    if ea <= 0.0 or eb <= 0.0:
        return False
    ma, mb = _mono(np, a), _mono(np, b)
    return min(float(np.square(ma).sum()) / ea, float(np.square(mb).sum()) / eb) < 0.01


def _shift(np: Any, a: Any, b: Any, fs: int) -> tuple[int, float]:
    """How many samples `a` is behind `b`, and how alike they then are (0 to 1)."""
    from scipy import signal

    reach = round(FARTHEST_S * fs)
    n = min(len(a), len(b), 60 * fs) + reach
    a, b = a[:n], b[:n]
    if _read_as_side(np, a, b):
        ma, mb = _side(np, a), _side(np, b)
    else:
        ma, mb = _mono(np, a), _mono(np, b)
    if not len(ma) or not len(mb):
        return 0, 0.0
    cross = signal.correlate(ma, mb, method="fft")
    offset = len(mb) - 1
    lo = max(-reach, -(len(mb) - 1))
    hi = min(reach, len(ma) - 1)
    if lo > hi:
        return 0, 0.0
    lags = np.arange(lo, hi + 1)
    a0, a1 = np.maximum(0, lags), np.minimum(len(ma), lags + len(mb))
    b0, b1 = np.maximum(0, -lags), np.minimum(len(mb), len(ma) - lags)
    overlap = np.minimum(a1 - a0, b1 - b0)
    ca = np.concatenate([[0.0], np.cumsum(np.square(ma))])
    cb = np.concatenate([[0.0], np.cumsum(np.square(mb))])
    ea = np.maximum(0.0, ca[a1] - ca[a0])
    eb = np.maximum(0.0, cb[b1] - cb[b0])
    den = np.sqrt(ea * eb)
    ok = (overlap >= fs // 4) & (den > 1e-12 * float(ca[-1] + cb[-1]))
    if not ok.any():
        return 0, 0.0
    r = np.zeros(len(lags))
    r[ok] = cross[offset + lags][ok] / den[ok]
    score = np.abs(r)
    best = float(score[ok].max())
    if best < 0.3:
        at = int(lags[int(np.argmax(score))])
    else:
        cand = np.flatnonzero(ok & (score >= best - 1e-5))
        at = int(lags[cand[int(np.argmax(ea[cand] + eb[cand]))]])
    span, size = 2 * max(1, fs // 4000), 1 << 18
    end = min(len(mb), len(ma) - at) - span
    start = _loudest(np, b, size, max(0, -at) + span, end)
    if end - start < fs // 4:
        return at, 0.0
    piece = mb[start : min(start + size, end)]
    same = ma[at + start : at + start + len(piece)]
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
    if any(audio.loudness(v, fs)["lufs_i"] is None for v in (a, b)):
        raise ValueError("one of the files is silent")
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
