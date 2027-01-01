"""Faults in a finished file that its loudness does not show: clicks, mains hum, a noise floor, an
end that is cut off, and a top that a lossy encoder has taken away."""

from __future__ import annotations

import math
from typing import Any

from fl_mcp import audio

CLICK = 0.02  # a jump smaller than this between two samples is not heard as one
STANDS_OUT = 10.0  # times the steepest slope within 1.5 ms on both sides
CUT_DB = -50.0
CLIFF_DB = 15.0


def _clicks(x: Any, fs: int) -> list[float]:
    """Where a sample jumps away from a wave that is smooth on both sides of it, in seconds."""
    np, _, _ = audio._libs()
    size, near = 16, max(32, int(fs * 0.0015))  # two blocks each side, at any rate
    reach = near // size  # whole blocks of `size` samples within 1.5 ms, but the next one
    found: set[int] = set()
    for c in range(x.shape[1]):
        slope = np.abs(np.diff(x[:, c], prepend=x[:1, c]))
        blocks = slope[: len(slope) // size * size].reshape(-1, size).max(axis=1)
        edge = np.pad(blocks, reach + 1)
        around = np.sort(
            [
                edge[reach + 1 + k : len(edge) - reach - 1 + k]
                for k in range(-reach, reach + 1)
                if abs(k) > 1
            ],
            axis=0,
        )[-2]  # the jump back may be one of them
        for k in np.flatnonzero((blocks > CLICK) & (blocks > STANDS_OUT * around)):
            i = int(k) * size + int(np.argmax(slope[k * size : (k + 1) * size]))
            sides = np.r_[slope[max(0, i - near) : max(0, i - 2)], slope[i + 3 : i + near]]
            if slope[i] > STANDS_OUT * np.sort(np.r_[0, 0, sides])[-2]:
                found.add(i)
    out: list[float] = []
    for i in sorted(found):
        if not out or i / fs - out[-1] > 0.005:
            out.append(i / fs)
    return out


def _hum(x: Any, fs: int, frames: Any, hop: int) -> tuple[int, float] | None:
    """The mains frequency that sounds in the quiet parts, and its level in dB."""
    np, _, _ = audio._libs()
    size = fs  # a bin for each hertz
    level = np.array(
        [frames[k : k + size // hop].max() for k in range(0, len(frames), size // hop)]
    )
    loud = np.percentile(level, 90)
    quiet = [k for k, v in enumerate(level) if -90 < v < loud - 15 and (k + 1) * size <= len(x)]
    if len(quiet) < 2:
        return None
    mono = x.mean(axis=1).astype("float64")
    window = np.hanning(size)
    power = np.mean(
        [np.abs(np.fft.rfft(mono[k * size : (k + 1) * size] * window)) ** 2 for k in quiet[:30]],
        axis=0,
    )
    best = None
    for mains in (50, 60):
        stands = []
        for k in (1, 2, 3):
            at = mains * k - 1 + int(power[mains * k - 1 : mains * k + 2].argmax())
            peak = power[at]
            floor = np.median(np.r_[power[at - 12 : at - 4], power[at + 5 : at + 13]])
            a, b, c = np.log(power[at - 1 : at + 2] + 1e-20)
            exact = at + (a - c) / (2 * (a - 2 * b + c) or 1.0)
            in_tune = abs(exact - mains * k) < 0.2 * (k + 1)  # G1 is a whole hertz away from 50
            stands.append((10 * math.log10((peak + 1e-20) / (floor + 1e-20)) * in_tune, peak))
        if sum(rise > 15 for rise, _ in stands) >= 2:
            total = sum(peak for _, peak in stands)
            db = 10 * math.log10(2 * total / window.sum() ** 2 + 1e-20)
            if best is None or db > best[1]:
                best = (mains, round(db, 1))
    return best


def _is_noise(x: Any, frames: Any, hop: int, loud: float) -> bool:
    np, _, _ = audio._libs()
    quiet = np.flatnonzero((frames > -120) & (frames < loud - 30))[:200]
    window = np.hanning(hop)[:, None]
    power = (
        np.mean(
            [np.abs(np.fft.rfft(x[k * hop : (k + 1) * hop] * window, axis=0)) ** 2 for k in quiet],
            axis=0,
        ).mean(axis=1)[hop // 200 : hop // 4]
        + 1e-20
    )
    return bool(np.exp(np.log(power).mean()) / power.mean() > 0.05)


def _cliff(x: Any, fs: int) -> int | None:
    """Where the spectrum ends as if cut with a knife, in Hz: the mark of an MP3 or an AAC."""
    np, _, _ = audio._libs()
    if fs < 44100 or len(x) < fs:
        return None
    freqs, power = audio._psd(x, fs, 4096)
    level = 10 * np.log10(power + 1e-20)
    best, where = CLIFF_DB, None
    for hz in range(14000, min(20600, fs // 2 - 1500), 100):
        below = level[(freqs > hz - 700) & (freqs < hz - 150)].mean()
        above = level[(freqs > hz + 150) & (freqs < hz + 700)].mean()
        if below > -145 and below - above > best:
            best, where = below - above, hz
    # a little higher is where samples of 44.1 kHz end in a project of 48 kHz
    return where if where is None or where <= 20200 else None


def check(x: Any, fs: int, *, loops: bool = False) -> tuple[dict[str, Any], list[str]]:
    """What was found, and advice about it. A file that `loops` may end at any level."""
    np, _, _ = audio._libs()
    hop = max(1, fs // 20)
    n = len(x) // hop
    out: dict[str, Any] = {}
    tips: list[str] = []
    if not n:
        return out, tips
    span = 4096 * hop  # a block at a time: a long file is not copied to float64 whole
    power = np.concatenate(
        [
            np.square(
                x[at : min(n * hop, at + span)].reshape(-1, hop, x.shape[1]), dtype="float64"
            ).mean(axis=(1, 2))
            for at in range(0, n * hop, span)
        ]
    )
    frames = 10 * np.log10(power + 1e-20)
    loud = float(np.percentile(frames, 95))
    if loud < -70:
        return out, tips
    gaps = frames[(frames > -120) & (frames < loud - 30)]
    if len(gaps) >= 5:  # noise is steady and has every frequency, the end of a note does not
        low, middle = np.percentile(gaps, [10, 50])
        if low > -85 and middle - low < 6 and _is_noise(x, frames, hop, loud):
            out["noise_floor_db"] = round(float(low), 1)
    clicks = _clicks(x, fs)
    if clicks:
        out["clicks"] = len(clicks)
        first = ", ".join(f"{t:.2f}" for t in clicks[:5])
        tips.append(
            f"{len(clicks)} clicks, the first at {first} s: a sample or an edit that does not "
            "start or end at zero. Give it a short fade; the attack of a drum is no fault"
        )
    if hum := _hum(x, fs, frames, hop):
        out["hum"] = {"hz": hum[0], "db": hum[1]}
        tips.append(
            f"{hum[0]} Hz mains hum at {hum[1]} dB in the quiet parts: notch {hum[0]}, "
            f"{2 * hum[0]} and {3 * hum[0]} Hz on the recording"
        )
    end = x[-max(1, fs // 100) :].astype("float64")
    end_db = 10 * math.log10(float(np.square(end).mean()) + 1e-20)
    if not loops and end_db > max(CUT_DB, loud - 45):
        out["end_db"] = round(end_db, 1)
        tips.append(
            f"the sound is cut off at the end, at {end_db:.0f} dB: let it ring out, or fade it"
        )
    if top := _cliff(x, fs):
        out["cutoff_hz"] = top
        tips.append(
            f"nothing sounds above {top / 1000:.1f} kHz: it was an MP3 or AAC before, so it is no "
            "lossless source"
        )
    return out, tips
