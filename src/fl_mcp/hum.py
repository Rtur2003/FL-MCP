"""One hummed or sung line, or a bass line, as notes for the piano roll.

The pitch of every 12 ms comes from the difference function of YIN, and with the Basic Pitch
model in the vault also from its pitch map; the cheapest path through all of them leaves no room
for octave jumps. A second path cuts the pitch line into notes: vibrato and slides cost little
and a new note has to be worth its price, which an onset the model hears makes lower."""

import math
from pathlib import Path
from statistics import median
from typing import Any

from fl_mcp import audio, paths
from fl_mcp.chop import grid_beats
from fl_mcp.deliver import write_midi

MAX_SECONDS = 600.0
MAX_NOTES = 400  # in the answer; the MIDI file has all of them
FS, HOP = 22050, 256  # what Basic Pitch works in
STEP_S = HOP / FS
SPANS = {"hum": (35.0, 85.0), "bass": (22.0, 62.0)}  # B1 to C#6, wider than any voice; A#0 to D4
_FINE, _COARSE = 0.2, 0.25  # semitones between the pitches and between the note levels tried

# Chosen on 20 of the 40 annotated singers of vocadito, checked on the other 20.
_JUMP, _FARTHEST = 0.1, 1.5  # price of a semitone between two frames, and at most
_NO_PITCH, _IN_OUT = 0.55, 0.6
_NEW_NOTE = 10.0  # frames times semitones that a new note has to save
_OCTAVE_MARGIN, _OCTAVE_PENALTY = 0.1, 0.2  # the octave above, nearly as good, is the note
_OFF = 1.5  # semitones off the note, as in a slide, count at most this much
_ONSET, _ONSET_CUT = 0.75, 0.65  # an onset this sure lowers the price by up to this share
_SWING = 0.3  # semitones; less is no vibrato
_DIP_DB, _GAP_DB = 4.0, 8.0  # level falls and comes back: maybe, and surely, a new note
_SHORTEST_S = 0.08
_CROWDED = 0.4  # single singers reach 0.19, whole songs start at 0.67


def _difference(np: Any, y: Any, n: int, low: float) -> tuple[Any, Any]:
    """YIN's normalised difference per frame and lag, and the power of each frame."""
    size, lags = 1024, int(1.03 * FS / _hz(np, low)) + 2
    long = size + lags
    pad = np.pad(y.astype("float64"), long)
    first = np.arange(n) * HOP + long - long // 2
    fft = 2 ** math.ceil(math.log2(2 * long))
    out, power = np.empty((n, lags), "float32"), np.empty(n)
    for a in range(0, n, 512):
        frames = pad[first[a : a + 512, None] + np.arange(long)]
        spec = np.conj(np.fft.rfft(frames[:, :size], fft)) * np.fft.rfft(frames, fft)
        cross = np.fft.irfft(spec, fft)[:, :lags]
        sums = np.cumsum(np.pad(frames**2, ((0, 0), (1, 0))), axis=1)
        energy = sums[:, size:long] - sums[:, :lags]
        diff = np.maximum(energy[:, :1] + energy - 2 * cross, 0)
        mean = np.cumsum(diff[:, 1:], axis=1) / np.arange(1, lags)
        out[a : a + 512, 0] = 1
        out[a : a + 512, 1:] = diff[:, 1:] / np.maximum(mean, 1e-12)
        power[a : a + 512] = energy[:, 0] / size
    return out, power


def _hz(np: Any, midi: Any) -> Any:
    return 440.0 * 2.0 ** ((np.asarray(midi) - 69) / 12)


def _pitch(np: Any, diff: Any, power: Any, contour: Any, what: str) -> Any:
    """MIDI pitch of each frame with its cents, NaN where nothing is sung."""
    span = SPANS[what]
    n, bins = len(diff), int(round((span[1] - span[0]) / _FINE))
    grid = span[0] + np.arange(bins) * _FINE
    lag = FS / _hz(np, grid)
    at = lag.astype(int)
    part = lag - at
    cost = np.minimum(1, diff[:, at] * (1 - part) + diff[:, at + 1] * part)
    none = _NO_PITCH
    if contour is not None:
        near = np.clip(np.round((grid - 21) * 3).astype(int), 0, contour.shape[1] - 1)
        cost, none = cost + 0.5 * (1 - contour[:, near]), 1.5 * _NO_PITCH
    if what == "hum":  # a chord under the voice has its own period an octave down
        up = int(round(12 / _FINE))
        cost[:, :-up] += _OCTAVE_PENALTY * (cost[:, up:] <= cost[:, :-up] + _OCTAVE_MARGIN)
    cost[power < power.max() * 10**-4.5] += 5
    move = np.minimum(np.abs(grid[:, None] - grid) * _JUMP, _FARTHEST)
    best, rest = cost[0].copy(), none
    back = np.empty((n, bins + 1), "int32")
    rows = np.arange(bins)
    for k in range(1, n):
        ways = best + move
        came = ways.argmin(axis=1)
        price = ways[rows, came]
        start = rest + _IN_OUT < price
        back[k, :bins] = np.where(start, bins, came)
        low = int(best.argmin())
        stop = best[low] + _IN_OUT < rest
        back[k, bins] = low if stop else bins
        rest_next = (best[low] + _IN_OUT if stop else rest) + none
        best, rest = np.where(start, rest + _IN_OUT, price) + cost[k], rest_next
    state = bins if rest < best.min() else int(best.argmin())
    out = np.full(n, np.nan)
    for k in range(n - 1, -1, -1):
        if state < bins:
            lo = max(1, int(lag[state] * 0.985))
            hi = min(diff.shape[1] - 2, int(lag[state] * 1.015) + 1)
            i = lo + int(diff[k, lo : hi + 1].argmin())
            y0, y1, y2 = (float(v) for v in diff[k, i - 1 : i + 2])
            bend = y0 - 2 * y1 + y2
            shift = max(-0.5, min(0.5, 0.5 * (y0 - y2) / bend)) if bend > 1e-9 else 0.0
            out[k] = 69 + 12 * math.log2(FS / (i + shift) / 440)
        if k:
            state = int(back[k, state])
    return out


def _vibrato(np: Any, signal: Any, pitch: Any) -> Any:
    """Frames where the pitch swings around its middle: three crossings or more in 0.36 s."""
    n, sung = len(pitch), np.flatnonzero(~np.isnan(pitch))
    if len(sung) < 2:
        return np.zeros(n, bool)
    line = np.interp(np.arange(n), sung, pitch[sung])
    swing = line - signal.medfilt(line, 31)
    around = np.ones(31)
    turns = np.convolve(np.diff(np.sign(swing), prepend=0) != 0, around, "same")
    size = np.sqrt(np.convolve(swing**2, around / 31, "same"))
    return (turns >= 3) & (size > _SWING)


def _dips(np: Any, power: Any) -> tuple[Any, Any]:
    """How far the level falls around each frame and comes back within 0.1 s, in dB, and whether
    the frame is the lowest point."""
    from scipy.ndimage import maximum_filter1d, minimum_filter1d

    level = 10 * np.log10(power + 1e-12)
    low, high = minimum_filter1d(level, 9), maximum_filter1d(level, 11)
    return np.minimum(np.roll(high, 9), np.roll(high, -9)) - low, level == low


def _strikes(np: Any, y: Any, n: int) -> Any:
    """How much of an attack each frame has, 0 to 1: a plucked or struck note that follows itself
    shows there and hardly in the level."""
    size = 1024
    pad = np.pad(y.astype("float64"), size)
    first = np.arange(n) * HOP + size - size // 2
    level = np.empty((n, 140))  # to 3 kHz
    window = np.hanning(size)
    for a in range(0, n, 1024):
        frames = pad[first[a : a + 1024, None] + np.arange(size)] * window
        level[a : a + 1024] = np.abs(np.fft.rfft(frames))[:, :140]
    level = np.log1p(100 * level / max(1e-9, float(np.percentile(level.max(axis=1), 95))))
    rise = np.pad(np.maximum(level[2:] - level[:-2], 0).mean(axis=1), (1, 1))
    usual = np.convolve(np.pad(rise, 20, mode="edge"), np.ones(41) / 41, "same")[20:-20]
    rise = np.maximum(rise - 1.5 * usual, 0)
    out = np.zeros(n)
    top = float(np.percentile(rise[rise > 0], 90)) if (rise > 0).any() else 0.0
    for k in np.flatnonzero(rise > 0.15 * top):
        if rise[k] == rise[max(0, k - 4) : k + 5].max():
            out[k] = min(1.0, rise[k] / top)
    return out


def _cut(
    np: Any, signal: Any, pitch: Any, onset: Any, power: Any, span: tuple[float, float],
    strikes: Any = None,
) -> list[tuple[int, int, float]]:  # fmt: skip
    """(first frame, frame after the last, pitch) of each note on the pitch line."""
    n, sung = len(pitch), ~np.isnan(pitch)
    levels = np.arange(*span, _COARSE)
    cost = np.minimum(np.abs(np.nan_to_num(pitch)[:, None] - levels), _OFF)
    cost[~sung] = 0.5
    price, peak = np.full(n, _NEW_NOTE), np.zeros(n, bool)
    dip, lowest = _dips(np, power)
    if onset is not None:
        key = np.clip(np.round(np.nan_to_num(pitch, nan=60)).astype(int) - 21, 1, 86)
        near = np.max([onset[np.arange(n), key + d] for d in (-1, 0, 1)], axis=0)
        near = np.where(sung, near, onset.max(axis=1))
        peak = (near >= _ONSET) & (near >= np.roll(near, 1)) & (near > np.roll(near, -1))
        # The model hears each swing of a vibrato as a new note.
        peak &= ~_vibrato(np, signal, pitch) | (dip >= _DIP_DB)
        price[peak] *= 1 - _ONSET_CUT * np.minimum(1, near[peak] / 0.8)
    gap = np.roll((dip >= _GAP_DB) & lowest, 2)
    price[gap] *= 1 - _ONSET_CUT
    peak |= gap
    if strikes is not None:
        price *= 1 - _ONSET_CUT * strikes
        peak |= strikes > 0.3
    best = cost[0].copy()
    back, fresh = np.empty((n, len(levels)), "int32"), np.zeros((n, len(levels)), bool)
    same = np.arange(len(levels))
    for k in range(1, n):
        low = int(best.argmin())
        new = best[low] + price[k] < best
        back[k], fresh[k] = np.where(new, low, same), new
        fresh[k, low] |= peak[k]  # the same note sung again
        best = np.where(new, best[low] + price[k], best) + cost[k]
    state, starts = int(best.argmin()), [n]
    for k in range(n - 1, 0, -1):
        if fresh[k, state]:
            starts.append(k)
        state = int(back[k, state])
    starts = [0, *starts[::-1]]
    out = []
    for a, b in zip(starts, starts[1:], strict=False):
        on = a + np.flatnonzero(sung[a:b])
        for run in np.split(on, np.flatnonzero(np.diff(on) > 1) + 1):
            if len(run) * STEP_S >= _SHORTEST_S:
                out.append((int(run[0]), int(run[-1]) + 1, float(np.median(pitch[run]))))
    return out


def _tuning(np: Any, pitches: Any, weight: Any) -> float:
    """How far the singer is from A = 440 Hz, in semitones (-0.5 to 0.5)."""
    turn = (weight * np.exp(2j * np.pi * pitches)).sum() / weight.sum()
    return float(np.angle(turn) / (2 * np.pi)) if abs(turn) > 0.2 else 0.0


def _tempo(np: Any, starts: Any) -> tuple[float, float]:
    """The tempo whose beats and eighths the notes start on best, and how well they do (0 to 1).
    A few notes fit any tempo: below 8 of them it is worth less."""
    tempos = np.arange(60, 180, 0.1)
    turns = 2j * np.pi * starts[None, :] * tempos[:, None] / 60
    fit = [abs(np.exp(turns * k).mean(axis=1)) for k in (1, 2, 4)]
    likely = np.exp(-(np.log2(tempos / 110) ** 2) / (2 * 0.6**2))
    best = int(((fit[0] + fit[1] + 0.5 * fit[2]) * likely).argmax())
    sure = float((fit[0] + fit[1])[best] / 2) * min(1.0, (len(starts) - 1) / 7)
    return round(float(tempos[best]), 1), round(sure, 2)


def _on_grid(rows: list[list[float]], grid: float) -> list[list[float]]:
    """Starts and ends on the grid, one note at a time. Of two notes on one step the longer
    stays."""
    out: list[list[float]] = []
    lengths: list[float] = []
    for pitch, start, length, vel in rows:
        a = round(start / grid)
        b = max(a + 1, round((start + length) / grid))
        if out and a <= out[-1][1]:
            if length > lengths[-1]:
                out[-1], lengths[-1] = [pitch, out[-1][1], b, vel], length
            continue
        if out:
            out[-1][2] = min(out[-1][2], a)
        out.append([pitch, a, b, vel])
        lengths.append(length)
    return [[p, round(a * grid, 4), round((b - a) * grid, 4), v] for p, a, b, v in out]


def _is_voice(found: list[tuple[int, int, float]], voice: Any) -> list[bool]:
    """False for notes that Silero VAD hears as no voice. It misses some singers altogether, so
    it only judges where it hears most of the notes."""
    heard = [
        float(voice[int(a * STEP_S / 0.032) :][: max(1, round((b - a) * STEP_S / 0.032))].mean())
        for a, b, _ in found
        if a * STEP_S / 0.032 < len(voice)
    ]
    heard += [1.0] * (len(found) - len(heard))  # behind the last whole window
    return [h >= 0.5 or median(heard) < 0.8 for h in heard]


def _crowded(np: Any, found: list[tuple[int, int, float]], pitch: Any, diff: Any) -> bool:
    """Whether the sound keeps no steady period under the notes, as when others play along."""
    k = np.concatenate([np.arange(a, b) for a, b, _ in found])
    lag = np.round(FS / _hz(np, pitch[k])).astype(int)
    return float((diff[k, np.minimum(lag, diff.shape[1] - 1)] > 0.2).mean()) > _CROWDED


def transcribe(
    path: str | Path,
    *,
    what: str = "hum",
    grid: str = "1/16",
    bpm: float | None = None,
    midi: bool = False,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Notes `[midi, start_beat, beats, velocity]` of one voice (`what`: hum or bass), ready for
    the piano roll."""
    span = SPANS[what]
    np, signal, _ = audio._libs()
    step = None if grid.lower() == "off" else grid_beats(grid)
    if bpm is not None and not 30 <= bpm <= 300:
        raise ValueError("bpm must be between 30 and 300")
    x, fs = audio.load(path)
    if len(x) / fs > MAX_SECONDS:
        raise ValueError(f"the file is {len(x) / fs:.0f} s long; hum reads up to {MAX_SECONDS:.0f}")
    mono = x.mean(axis=1).astype("float64")
    if not float(np.abs(mono).max(initial=0.0)) > 1e-3:  # -60 dBFS
        raise ValueError("the file is silent")
    y = audio._resample_1d(np, signal, mono, fs, FS)
    n = max(1, len(y) // HOP)
    frames = audio._basic_pitch_frames(np, signal, mono, fs)
    onset = contour = None
    if frames is not None:
        near = np.searchsorted(frames[0], (np.arange(n) - 0.5) * STEP_S)
        near = np.minimum(near, len(frames[0]) - 1)
        onset, contour = frames[2][near], frames[3][near]
    if what == "bass":  # its overtones are detuned more often than not
        low = signal.sosfiltfilt(signal.butter(3, 300, fs=FS, output="sos"), y)
    diff, power = _difference(np, low if what == "bass" else y, n, span[0])
    pitch = _pitch(np, diff, power, contour, what)
    strikes = _strikes(np, y, n) if what == "bass" else None
    found = _cut(np, signal, pitch, onset, power, span, strikes)
    voice = audio._vad_probabilities(np, signal, mono, fs) if what == "hum" else None
    notes = []
    if found and voice is not None:
        keep = _is_voice(found, voice)
        if not all(keep):
            notes.append(f"{keep.count(False)} notes that are no voice were left out")
        found = [f for f, ok in zip(found, keep, strict=True) if ok]
    if not found:
        raise ValueError(f"no {'bass line' if what == 'bass' else 'hummed or sung pitch'} in it")
    if _crowded(np, found, pitch, diff):
        notes.append(
            "more than one voice or a lot of noise, so many notes may be wrong: for a song, "
            f"action=separate first and then its {'bass' if what == 'bass' else 'vocals'}.wav"
        )

    starts = np.array([a * STEP_S for a, _, _ in found])
    lengths = np.array([(b - a) * STEP_S for a, b, _ in found])
    pitches = np.array([p for _, _, p in found])
    level = np.array([10 * math.log10(power[a:b].max() + 1e-12) for a, b, _ in found])
    out: dict[str, Any] = {"file": str(Path(path)), "engine": what}
    out["models"] = [
        name for name, used in (("basic_pitch", frames), ("silero_vad", voice)) if used is not None
    ]
    if frames is None:
        notes.append("fewer wrong notes with the models: fl-mcp vault download --target models")
    if bpm:
        out["bpm"] = tempo = float(bpm)
    else:
        tempo, sure = _tempo(np, starts)
        out.update(bpm=tempo, bpm_confidence=sure)
        if sure < 0.5 or len(found) < 8:
            notes.append("the tempo is a guess: give bpm when you know it")
    off = _tuning(np, pitches, lengths)
    beat = 60 / tempo
    grid_s = (step or 0.25) * beat
    # Nobody starts on the first sample: the first note is beat 0, moved by what the others say.
    late = np.angle(np.exp(2j * np.pi * (starts - starts[0]) / grid_s).mean()) / (2 * np.pi)
    zero = starts[0] + float(late) * grid_s
    rows = [
        [int(p), float(s), float(d), int(v)]
        for p, s, d, v in zip(
            np.round(pitches - off),
            np.maximum(starts - zero, 0) / beat,
            lengths / beat,
            np.clip(np.round(100 + 2 * (level - np.median(level))), 30, 127),
            strict=True,
        )
    ]
    rows = (
        _on_grid(rows, step) if step else [[p, *(round(v, 3) for v in r), w] for p, *r, w in rows]
    )
    chroma = np.bincount([r[0] % 12 for r in rows], [r[2] for r in rows], 12)
    out["key"], out["key_confidence"], _ = audio._key_of(np, chroma)
    out["tuning_cents"] = round(off * 100)
    out["starts_at_s"] = round(zero, 3)
    if midi:
        src = Path(path)
        folder = Path(out_dir).expanduser() if out_dir else paths.data_dir() / "exports" / "midi"
        events = [(a * beat, d * beat, p, v) for p, a, d, v in rows]
        out["midi"] = str(write_midi(events, folder / f"{src.stem}.mid", bpm=tempo))
    if len(rows) > MAX_NOTES:
        notes.append(
            f"only the first {MAX_NOTES} notes are listed"
            + ("" if midi else ": fmt=mid writes all")
        )
    out["notes_count"] = len(rows)
    out["notes"] = rows[:MAX_NOTES]
    if notes:
        out["remarks"] = notes
    return out


def run(
    path: str | Path,
    ops: str,
    bpm: float | None = None,
    midi: bool = False,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """`transcribe` from an option string: 'hum', 'bass grid=1/8' or 'hum grid=off'."""
    name, *options = ops.split() or [""]
    given = dict(o.partition("=")[::2] for o in options)
    if name.lower() not in SPANS or set(given) - {"grid"}:
        raise ValueError(
            f"transcribe knows ops=drums, chords, groove, and hum or bass with grid=1/16 or "
            f"grid=off, not '{ops}'"
        )
    return transcribe(path, what=name.lower(), **given, bpm=bpm, midi=midi, out_dir=out_dir)
