"""Chop, rearrange and treat audio offline: what Slicex, Edison and Gross Beat do by hand.

A recipe is a list of operations applied in order to one audio file. Positions and lengths are
in beats, so a recipe written for one loop works on another at a different tempo. Samples are
float32 of shape (frames, channels) throughout.
"""

from __future__ import annotations

import json
import math
import re
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import audio, paths

MAX_SECONDS = 600.0
MAX_STEPS = 20_000
MAX_SLICES = 128
MAX_SCORE_CHANNELS = 32
SENSITIVITY = {"low": 0.22, "medium": 0.12, "high": 0.06}

_GRID = re.compile(r"^(\d+)/(\d+)([td]?)$")
_TOKEN = re.compile(r"^(\d+)((?:r|x\d+|\^[+-]?\d+(?:\.\d+)?|/\d+|@[+-]?\d+(?:\.\d+)?)*)$")
_MOD = re.compile(r"r|x\d+|\^[+-]?\d+(?:\.\d+)?|/\d+|@[+-]?\d+(?:\.\d+)?")


def grid_beats(value: Any) -> float:
    """A note value as beats: 1/4 is one beat, 1/16 a quarter, 1/8t a triplet, 1/8d dotted."""
    text = str(value).strip().lower()
    m = _GRID.match(text)
    try:
        beats = 4.0 * int(m[1]) / int(m[2]) if m else float(text)
    except (ValueError, ZeroDivisionError):
        beats = 0.0
    if not 0 < beats <= 1024:
        raise ValueError(f"bad grid '{value}': use 1/16, 1/8t, 1/8d or a number of beats")
    return beats * (2.0 / 3.0 if m and m[3] == "t" else 1.5 if m and m[3] == "d" else 1.0)


def parse_recipe(recipe: Any) -> list[dict[str, Any]]:
    """Operations from JSON ([{"op": "stutter", "at": 3}]) or text ('stutter at=3; reverse')."""
    if isinstance(recipe, dict):
        recipe = [recipe]
    if isinstance(recipe, list):
        ops = [dict(op) for op in recipe]
    else:
        text = str(recipe or "").strip()
        if text[:1] in ("[", "{"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"the recipe is not valid JSON ({exc.msg})") from None
            ops = [dict(op) for op in (data if isinstance(data, list) else [data])]
        else:
            ops = []
            for line in re.split(r"[;\n]+", text):
                parts = line.split()
                if not parts:
                    continue
                op: dict[str, Any] = {"op": parts[0]}
                args: list[str] = []
                for part in parts[1:]:
                    key, eq, val = part.partition("=")
                    if eq and key.isidentifier():
                        op[key.lower()] = val
                    else:
                        args.append(part)
                if args:
                    op["args"] = args
                ops.append(op)
    if not ops:
        raise ValueError("the recipe is empty: e.g. 'slice grid=1/8; order 0 0 3 2r'")
    for op in ops:
        name = str(op.get("op") or "").strip().lower()
        if name not in _OPS:
            raise ValueError(
                f"unknown chop operation '{name}': use one of {', '.join(sorted(_OPS))}"
            )
        op["op"] = name
    return ops


def _num(
    op: dict[str, Any], key: str, default: float | None = None, place: int | None = None
) -> float | None:
    """The number of an option. `place` is where it stands when it is written without a name."""
    value, args = op.get(key), op.get("args") or []
    if value is None and place is not None and len(args) > place:
        value = args[place]
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not abs(number) <= (2**53 if key == "seed" else 1e6):
        raise ValueError(f"{op['op']}: {key} must be a number up to 1000000, got '{value}'")
    return number


def _gain(op: dict[str, Any], key: str, default: float) -> float:
    """An option in dB as the factor it stands for."""
    db = _num(op, key, default) or 0.0
    if abs(db) > 120:
        raise ValueError(f"{op['op']}: {key} is in dB, between -120 and 120")
    return 10.0 ** (db / 20.0)


def _within(op: dict[str, Any], key: str, default: float, low: float, high: float) -> float:
    value = _num(op, key, default) or default
    if not low <= value <= high:
        raise ValueError(f"{op['op']}: {key} must be {low:g} to {high:g}, got {value:g}")
    return value


def _need(op: dict[str, Any], key: str) -> float:
    value = _num(op, key)
    if value is None:
        raise ValueError(f"{op['op']} needs {key}")
    return value


class _Ctx:
    def __init__(self, np: Any, signal: Any, fs: int, bpm: float) -> None:
        self.np, self.signal, self.fs, self.bpm = np, signal, fs, bpm
        self.cuts: list[int] | None = None
        self.fades = (2.0, 8.0)
        self.grid: float | None = None
        self.placed: list[tuple[float, str, float]] | None = None
        self.notes: list[str] = []

    def samples(self, beats: float) -> int:
        return int(round(beats * 60.0 / self.bpm * self.fs))

    def beats(self, samples: float) -> float:
        return samples / self.fs * self.bpm / 60.0

    def ms(self, value: float) -> int:
        return max(1, int(round(value * self.fs / 1000.0)))

    def span(self, x: Any, op: dict[str, Any], length: float | None = None) -> tuple[int, int]:
        """Sample range of an operation; a negative `at` counts from the end."""
        at = _num(op, "at", 0.0) or 0.0
        size = _num(op, "len", length)
        a = self.samples(at) if at >= 0 else len(x) + self.samples(at)
        a = min(max(a, 0), len(x))
        b = len(x) if size is None else min(len(x), a + self.samples(size))
        if b <= a:
            raise ValueError(f"{op['op']}: the range at={at} is empty or past the end")
        return a, b


def _fade(np: Any, seg: Any, n_in: int, n_out: int) -> Any:
    seg = seg.copy()
    n_in, n_out = min(n_in, len(seg) // 2), min(n_out, len(seg) // 2)
    if n_in > 0:
        seg[:n_in] *= (np.sin(np.linspace(0.0, math.pi / 2, n_in)) ** 2)[:, None]
    if n_out > 0:
        seg[-n_out:] *= (np.cos(np.linspace(0.0, math.pi / 2, n_out)) ** 2)[:, None]
    return seg


def _resample(np: Any, seg: Any, ratio: float) -> Any:
    """Play faster by `ratio`: 2.0 is an octave up and half as long."""
    if abs(ratio - 1.0) < 1e-9 or len(seg) < 16:
        return seg
    try:
        import soxr

        return soxr.resample(seg.astype("float32"), 48000.0 * ratio, 48000.0).astype("float32")
    except Exception:
        n = max(2, int(round(len(seg) / ratio)))
        src = np.linspace(0.0, len(seg) - 1.0, n)
        cols = [np.interp(src, np.arange(len(seg)), seg[:, c]) for c in range(seg.shape[1])]
        return np.stack(cols, axis=1).astype("float32")


def _read(np: Any, x: Any, pos: Any) -> Any:
    """Samples at fractional positions, linear between neighbours."""
    lo = np.floor(pos).astype("int64")
    frac = (pos - lo).astype("float32")[:, None]
    i0 = np.clip(lo, 0, len(x) - 1)
    i1 = np.clip(lo + 1, 0, len(x) - 1)
    return x[i0] * (1.0 - frac) + x[i1] * frac


def _wsola(np: Any, x: Any, fs: int, rate: float) -> Any:
    """Waveform-similarity overlap-add: the stretch used when pedalboard is not installed."""
    win = max(256, int(fs * 0.04)) // 2 * 2
    hop = win // 2
    seek = int(fs * 0.01)
    mono = x.mean(axis=1)
    window = np.hanning(win + 1)[:win].astype("float32")[:, None]
    n_out = int(len(x) / rate)
    out = np.zeros((n_out + win, x.shape[1]), dtype="float32")
    pos, k = 0, 0
    while k * hop + win <= len(out) and pos + win + hop <= len(x):
        out[k * hop : k * hop + win] += x[pos : pos + win] * window
        k += 1
        target = int(round(k * hop * rate))
        want = mono[pos + hop : pos + hop + win]
        lo = max(0, target - seek)
        hi = min(len(x) - win, target + seek)
        if hi <= lo or len(want) < win:
            break
        best, score = target, -1e30
        for cand in range(lo, hi, 8):
            s = float(np.dot(mono[cand : cand + win], want))
            if s > score:
                best, score = cand, s
        pos = min(max(best, 0), len(x) - win)
    return out[:n_out]


def _time_stretch(np: Any, x: Any, fs: int, rate: float, semitones: float = 0.0) -> Any:
    """Change length by `rate` (2.0 = twice as fast) and pitch independently."""
    if abs(rate - 1.0) < 1e-9 and abs(semitones) < 1e-9:
        return x
    try:
        import pedalboard

        y = pedalboard.time_stretch(
            np.ascontiguousarray(x.T, dtype="float32"),
            float(fs),
            stretch_factor=float(rate),
            pitch_shift_in_semitones=float(semitones),
        )
        return np.ascontiguousarray(y.T, dtype="float32")
    except ImportError:
        ratio = 2.0 ** (semitones / 12.0)
        return _resample(np, _wsola(np, x, fs, rate / ratio), ratio)


def _rms(np: Any, x: Any, n: int) -> Any:
    return np.sqrt(np.convolve(x.astype("float64") ** 2, np.ones(n) / n, mode="same"))


def _peak(np: Any, x: Any, n: int) -> Any:
    env = np.abs(x.astype("float64"))
    pad = np.pad(env, n // 2)
    out = env.copy()
    for k in range(n):
        out = np.maximum(out, pad[k : k + len(env)])
    return out


def find_onsets(mono: Any, fs: int, sensitivity: str = "medium", min_ms: float = 60.0) -> list[int]:
    """Sample positions where a new sound starts, from spectral flux."""
    np, signal, _ = audio._libs()
    if sensitivity not in SENSITIVITY:
        raise ValueError(f"sens must be one of {', '.join(SENSITIVITY)}")
    win = 1024 if fs <= 50000 else 2048
    hop = win // 4
    if len(mono) < win * 2:
        return []
    _, _, spec = signal.stft(mono, fs, nperseg=win, noverlap=win - hop, boundary=None, padded=False)
    mag = np.abs(spec)
    # A kick moves a handful of low bins and a hat hundreds of high ones, so each band is
    # scaled on its own. Energy is summed per band first: a pitch sweep inside a band is not
    # an onset.
    edges = [0, *(int(f * win / fs) for f in (200.0, 800.0, 4000.0)), mag.shape[0]]
    bands = []
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        if b > a:
            level = np.log1p(50.0 * mag[a:b].sum(axis=0))
            bands.append(np.maximum(level[1:] - level[:-1], 0.0))
    top = max(float(band.max()) for band in bands)
    if top <= 0:
        return []
    flux = np.max([band / band.max() for band in bands if band.max() >= 0.1 * top], axis=0)
    around = max(3, int(0.2 * fs / hop)) | 1
    floor = signal.medfilt(flux, around)
    gap = max(1, int(min_ms / 1000.0 * fs / hop))
    picked: list[int] = []
    for i in np.argsort(-flux):
        i = int(i)
        if flux[i] < floor[i] + SENSITIVITY[sensitivity]:
            break
        lo, hi = max(0, i - 2), min(len(flux), i + 3)
        if flux[i] < flux[lo:hi].max():
            continue
        if all(abs(i - j) >= gap for j in picked):
            picked.append(i)
    # Log scaling makes the flux peak as soon as a hit enters the frame, so the hit lies
    # anywhere from the frame's middle to just past its end. A hit is a rise: a decaying tail
    # of an earlier hit is not one, so the level must be at least 1.3 times higher just after
    # the point than just before it, unless the flux is strong (a new note on a steady level).
    # The cut is where the level rises fastest in the frame
    # around the flux peak, taken on the peak envelope and on the RMS, whichever is earlier.
    slow_n = max(2, int(fs * 0.02))
    fast_n = max(2, int(fs * 0.001))
    lag = max(2, int(fs * 0.002))
    out: list[int] = []
    for i in sorted(picked):
        centre = (i + 1) * hop + win // 2
        a, b = max(0, centre - win // 2 - slow_n), min(len(mono), centre + win // 2 + hop + slow_n)
        seg = mono[a:b]
        rel = centre - a
        slow = _rms(np, seg, slow_n)
        before, after = slow[max(0, rel - slow_n) : rel], slow[rel : rel + 2 * slow_n]
        rising = len(before) and len(after) and after.max() >= 1.3 * (before.min() + 1e-4)
        if not rising and flux[i] < 0.5:
            continue
        lo, hi = max(0, rel - win), min(len(seg) - lag, rel + win // 2 + hop)
        if hi <= lo:
            continue
        cuts = []
        for env in (_peak(np, seg, fast_n), _rms(np, seg, fast_n)):
            rise = env[lo + lag : hi + lag] - env[lo:hi]
            cuts.append(lo + int(np.argmax(rise)))
        out.append(a + min(cuts) + lag // 2)
    apart = int(min_ms / 1000.0 * fs)
    kept: list[int] = []
    for at in out:
        if not kept or at - kept[-1] >= apart:
            kept.append(at)
    return kept


def _snap_zero(np: Any, mono: Any, idx: int, reach: int) -> int:
    a, b = max(1, idx - reach), min(len(mono) - 1, idx + reach)
    if b <= a:
        return idx
    flips = np.nonzero(np.signbit(mono[a:b]) != np.signbit(mono[a - 1 : b - 1]))[0]
    if not len(flips):
        return idx
    return a + int(flips[np.argmin(np.abs(flips + a - idx))])


def _slices(ctx: _Ctx, x: Any) -> list[Any]:
    if not ctx.cuts:
        raise ValueError(
            "slice the audio first: 'slice transient', 'slice grid=1/16' or 'slice n=8'"
        )
    edges = [*ctx.cuts, len(x)]
    n_in, n_out = ctx.ms(ctx.fades[0]), ctx.ms(ctx.fades[1])
    return [_fade(ctx.np, x[a:b], n_in, n_out) for a, b in zip(edges[:-1], edges[1:], strict=True)]


def _band(np: Any, seg: Any, fs: int) -> str:
    head = seg[: max(64, int(fs * 0.08))].mean(axis=1)
    spec = np.abs(np.fft.rfft(head * np.hanning(len(head))))
    total = float(spec.sum())
    if total <= 0:
        return "silent"
    centroid = float((spec * np.fft.rfftfreq(len(head), 1.0 / fs)).sum() / total)
    return "low" if centroid < 400 else "mid" if centroid < 3000 else "high"


def _op_slice(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    args = [str(a).lower() for a in op.get("args", [])]
    mode = str(op.get("mode") or (args[0] if args else "")).lower()
    if not mode:
        mode = "grid" if op.get("grid") else "count" if op.get("n") else "transient"
    mono = x.mean(axis=1)
    ctx.grid = None
    if mode == "transient":
        sens = str(op.get("sens") or (args[1] if len(args) > 1 else "medium")).lower()
        found = find_onsets(mono, ctx.fs, sens, _num(op, "min_ms", 60.0) or 60.0)
        cuts = [0] + [c for c in found if c > ctx.ms(_num(op, "min_ms", 60.0) or 60.0)]
        if len(cuts) < 2:
            raise ValueError("no transients found: raise sens (sens=high) or slice by grid")
    elif mode == "grid":
        ctx.grid = grid_beats(op.get("grid") or (args[1] if len(args) > 1 else "1/16"))
        step = ctx.grid * 60.0 / ctx.bpm * ctx.fs
        if step < 32:
            raise ValueError("the slice grid is shorter than 32 samples")
        cuts = [int(round(k * step)) for k in range(int(math.ceil(len(x) / step - 1e-6)))]
    elif mode == "count":
        n = int(_num(op, "n", 8.0, place=1) or 8)
        if n < 2:
            raise ValueError("slice n must be 2 or more")
        cuts = [int(round(k * len(x) / n)) for k in range(n)]
        ctx.grid = ctx.beats(len(x) / n)
    else:
        raise ValueError("slice mode must be transient, grid or count")
    snap = _num(op, "zero", 1.0 if mode == "transient" else 0.0)
    if snap:
        reach = ctx.ms(2.0)
        cuts = [0] + [_snap_zero(np, mono, c, reach) for c in cuts[1:]]
    cuts = sorted({c for c in cuts if 0 <= c < len(x) - 16})
    if len(cuts) > MAX_SLICES:
        raise ValueError(
            f"{len(cuts)} slices is over the limit of {MAX_SLICES}: use a coarser grid"
        )
    ctx.cuts = cuts
    ctx.fades = (_num(op, "fade_in", 2.0) or 0.0, _num(op, "fade_out", 8.0) or 0.0)
    ctx.placed = None
    return x


def parse_token(text: str) -> dict[str, Any] | None:
    """One step of an order: slice index plus modifiers, or None for a rest ('_')."""
    if text in ("_", ".", "-"):
        return None
    m = _TOKEN.match(text)
    if not m:
        raise ValueError(
            f"bad order step '{text}': use a slice number with optional r (reverse), x4 (stutter), "
            "^-3 (semitones), /2 (gate to half) and @-6 (dB), or _ for a rest"
        )
    tok: dict[str, Any] = {"i": int(m[1]), "r": False, "x": 1, "st": 0.0, "gate": 1, "db": 0.0}
    for mod in _MOD.findall(m[2]):
        if mod == "r":
            tok["r"] = True
        elif mod[0] == "x":
            tok["x"] = max(1, int(mod[1:]))
        elif mod[0] == "^":
            tok["st"] = float(mod[1:])
            if abs(tok["st"]) > 48:
                raise ValueError(f"order step '{text}': ^ is in semitones, between -48 and 48")
        elif mod[0] == "/":
            tok["gate"] = max(1, int(mod[1:]))
        else:
            tok["db"] = float(mod[1:])
            if abs(tok["db"]) > 120:
                raise ValueError(f"order step '{text}': @ is in dB, between -120 and 120")
    return tok


def _fits(ctx: _Ctx, samples: float, what: str) -> None:
    if samples > MAX_SECONDS * ctx.fs:
        raise ValueError(
            f"{what} would be {samples / ctx.fs:.0f} s long; chop makes up to {MAX_SECONDS:.0f} s"
        )


def _render_token(ctx: _Ctx, slices: list[Any], tok: dict[str, Any], slot: int | None) -> Any:
    np = ctx.np
    if tok["i"] >= len(slices):
        raise ValueError(f"order names slice {tok['i']} but there are only {len(slices)} (0-based)")
    seg = slices[tok["i"]]
    edge = ctx.ms(2.0)
    if tok["x"] > 1:
        piece = _fade(np, seg[: max(16, len(seg) // tok["x"])], edge, edge)
        seg = np.tile(piece, (min(tok["x"], len(seg) // 16 + 1), 1))[: len(seg)]
    if tok["r"]:
        seg = seg[::-1]
    if tok["st"]:
        ratio = 2.0 ** (tok["st"] / 12.0)
        _fits(ctx, len(seg) / ratio, f"slice {tok['i']} at {tok['st']:g} semitones")
        seg = _resample(np, seg, ratio)
    keep = len(seg) if slot is None else min(len(seg), slot)
    keep = max(16, keep // tok["gate"])
    seg = _fade(np, seg[:keep], ctx.ms(ctx.fades[0]), ctx.ms(ctx.fades[1]))
    if tok["db"]:
        seg = seg * 10.0 ** (tok["db"] / 20.0)
    return seg.astype("float32")


def _place(ctx: _Ctx, x: Any, steps: list[str], op: dict[str, Any]) -> Any:
    np = ctx.np
    slices = _slices(ctx, x)
    repeat = max(1, int(_num(op, "repeat", 1.0) or 1))
    if len(steps) * repeat > MAX_STEPS:
        raise ValueError(f"{len(steps) * repeat} steps are over the limit of {MAX_STEPS}")
    steps = steps * repeat
    step_beats = grid_beats(op["step"]) if op.get("step") is not None else ctx.grid
    ring = bool(_num(op, "ring", 0.0))
    swing = _num(op, "swing", 50.0) or 50.0
    if not 50.0 <= swing <= 80.0:
        raise ValueError("swing is the off-beat position in percent: 50 (straight) to 80")
    toks = [parse_token(s) for s in steps]
    placed: list[tuple[float, str, float]] = []
    if step_beats is None:
        parts = []
        cursor = 0
        for text, tok in zip(steps, toks, strict=True):
            if tok is None:
                raise ValueError("a rest needs a step size: add step=1/16 to order")
            seg = _render_token(ctx, slices, tok, None)
            placed.append((ctx.beats(cursor), text, ctx.beats(len(seg))))
            parts.append(seg)
            cursor += len(seg)
            _fits(ctx, cursor, "the order")
        ctx.placed = placed
        return np.concatenate(parts, axis=0)
    slot = step_beats * 60.0 / ctx.bpm * ctx.fs
    _fits(ctx, len(steps) * slot, "the order")
    total = int(round(len(steps) * slot))
    late = (swing / 100.0 - 0.5) * 2.0 * slot
    out = np.zeros((total, x.shape[1]), dtype="float32")
    for k, (text, tok) in enumerate(zip(steps, toks, strict=True)):
        if tok is None:
            continue
        start = int(round(k * slot + (late if k % 2 else 0.0)))
        room = int(round((k + 1) * slot)) - start
        seg = _render_token(ctx, slices, tok, None if ring else room)
        seg = seg[: total - start]
        out[start : start + len(seg)] += seg
        placed.append((ctx.beats(start), text, ctx.beats(len(seg))))
    ctx.placed = placed
    return out


def _op_order(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    steps = [str(s) for s in (op.get("steps") or op.get("args") or [])]
    if isinstance(op.get("steps"), str):
        steps = str(op["steps"]).split()
    if not steps:
        raise ValueError("order needs the steps to play: e.g. 'order 0 0 3 2r _ 5x4'")
    return _place(ctx, x, steps, op)


def _op_shuffle(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    count = len(_slices(ctx, x))
    keep = op.get("keep", "0")
    named = keep if isinstance(keep, list) else str(keep).split(",")
    keep = {int(k) for k in named if str(k).strip().isdigit()}
    rng = np.random.default_rng(int(_num(op, "seed", 1.0) or 1))
    free = [i for i in range(count) if i not in keep]
    mixed = iter(rng.permutation(free).tolist())
    steps = [str(i) if i in keep else str(next(mixed)) for i in range(count)]
    ctx.notes.append("shuffle order: " + " ".join(steps))
    return _place(ctx, x, steps, op)


def _op_reverse(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    a, b = ctx.span(x, op)
    x = x.copy()
    x[a:b] = _fade(ctx.np, x[a:b][::-1], ctx.ms(3.0), ctx.ms(3.0))
    return x


def _op_stutter(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    at = _num(op, "at", 0.0) or 0.0
    a = ctx.samples(at) if at >= 0 else len(x) + ctx.samples(at)
    size = ctx.samples(grid_beats(op.get("grid", "1/16")))
    n = int(_num(op, "n", 4.0) or 4)
    decay = _within(op, "decay", 1.0, 0.01, 4)
    climb = _num(op, "pitch", 0.0) or 0.0
    if abs(climb) > 36:
        raise ValueError("stutter: pitch is in semitones a step, between -36 and 36")
    if a < 0 or a + size > len(x) or size < 16 or n < 1:
        raise ValueError(f"stutter: the cell at={at} does not fit in the audio")
    piece = _fade(np, x[a : a + size], ctx.ms(2.0), ctx.ms(2.0))
    x = x.copy()
    for k in range(n):
        start = a + k * size
        if start >= len(x):
            break
        seg = piece * decay**k
        if climb:
            seg = _resample(np, seg, 2.0 ** (k * climb / 12.0))
            pad = np.zeros((max(0, size - len(seg)), x.shape[1]), dtype="float32")
            seg = np.concatenate([seg[:size], pad], axis=0)
        seg = seg[: len(x) - start]
        x[start : start + len(seg)] = seg
    return x


def _op_gate(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    pattern = str(op.get("pattern") or " ".join(map(str, op.get("args", [])))).replace(" ", "")
    if not pattern or set(pattern) - set("xX1.-0"):
        raise ValueError("gate needs pattern: x for open and . for closed, e.g. pattern=x.x.xx..")
    a, b = ctx.span(x, op)
    size = ctx.samples(grid_beats(op.get("grid", "1/16")))
    floor = 1.0 - min(1.0, max(0.0, _num(op, "depth", 1.0) or 0.0))
    up, down = ctx.ms(_num(op, "attack", 3.0) or 3.0), ctx.ms(_num(op, "release", 8.0) or 8.0)
    opened = [c in "xX1" for c in pattern]
    gain = np.full(b - a, floor, dtype="float32")
    steps = int(math.ceil((b - a) / size))
    for k in range(steps):
        if not opened[k % len(opened)]:
            continue
        s, e = k * size, min(b - a, (k + 1) * size)
        gain[s:e] = 1.0
        if not opened[(k - 1) % len(opened)] or k == 0:
            n = min(up, e - s)
            gain[s : s + n] = np.linspace(floor, 1.0, n)
        if not opened[(k + 1) % len(opened)] or k == steps - 1:
            n = min(down, e - s)
            gain[e - n : e] = np.linspace(1.0, floor, n)
    x = x.copy()
    x[a:b] *= gain[:, None]
    return x


def _op_tapestop(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    a, b = ctx.span(x, op, 1.0)
    curve = max(0.1, _num(op, "curve", 2.0) or 2.0)
    n = b - a
    u = np.arange(n, dtype="float64") / n
    pos = a + n * (1.0 - (1.0 - u) ** (curve + 1.0)) / (curve + 1.0)
    x = x.copy()
    x[a:b] = _fade(np, _read(np, x, pos), 0, ctx.ms(20.0))
    return x


def _op_halftime(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    a, b = ctx.span(x, op)
    rate = _num(op, "rate", 0.5) or 0.5
    if not 0.05 <= rate <= 4.0:
        raise ValueError("halftime rate must be between 0.05 and 4")
    pos = a + np.arange(b - a, dtype="float64") * rate
    x = x.copy()
    x[a:b] = _fade(np, _read(np, x, np.minimum(pos, len(x) - 1.0)), ctx.ms(3.0), ctx.ms(3.0))
    return x


def _rescale(ctx: _Ctx, factor: float) -> None:
    if ctx.cuts:
        ctx.cuts = sorted({int(round(c * factor)) for c in ctx.cuts})


def _op_pitch(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    st = _num(op, "st", place=0)
    if st is None or abs(st) > 36:
        raise ValueError("pitch needs st: semitones between -36 and 36")
    mode = str(op.get("mode", "stretch")).lower()
    if mode == "resample":
        ratio = 2.0 ** (st / 12.0)
        y = _resample(ctx.np, x, ratio)
        ctx.bpm *= ratio
        _rescale(ctx, len(y) / len(x))
        return y
    if mode != "stretch":
        raise ValueError("pitch mode must be stretch (length kept) or resample (tape speed)")
    return _time_stretch(ctx.np, x, ctx.fs, 1.0, st)[: len(x)]


def _op_stretch(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    to = _num(op, "to")
    rate = to / ctx.bpm if to else _num(op, "rate")
    if not rate or not 0.25 <= rate <= 4.0:
        raise ValueError("stretch needs to=<bpm> or rate=<speed> within 0.25 to 4 times")
    mode = str(op.get("mode", "stretch")).lower()
    if mode == "resample":
        y = _resample(ctx.np, x, rate)
    elif mode == "stretch":
        y = _time_stretch(ctx.np, x, ctx.fs, rate)
    else:
        raise ValueError("stretch mode must be stretch (pitch kept) or resample (pitch follows)")
    ctx.bpm *= rate
    _rescale(ctx, len(y) / len(x))
    return y


def _op_crush(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    bits = int(_num(op, "bits", 8.0) or 8)
    hold = int(_num(op, "rate", 1.0) or 1)
    mix = min(1.0, max(0.0, _num(op, "mix", 1.0) or 0.0))
    if not 2 <= bits <= 16 or not 1 <= hold <= 64:
        raise ValueError("crush: bits 2 to 16, rate (sample hold) 1 to 64")
    a, b = ctx.span(x, op)
    levels = float(2 ** (bits - 1))
    seg = np.round(x[a:b] * levels) / levels
    if hold > 1:
        seg = seg[(np.arange(len(seg)) // hold) * hold]
    x = x.copy()
    x[a:b] = x[a:b] * (1.0 - mix) + seg * mix
    return x


def _op_lofi(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np, signal = ctx.np, ctx.signal
    n = len(x)
    rng = np.random.default_rng(int(_num(op, "seed", 1.0) or 1))
    wow = _num(op, "wow", 0.5) or 0.0
    cents = _num(op, "depth", 10.0) or 0.0
    if wow > 0 and cents > 0:
        dev = 2.0 ** (cents / 1200.0) - 1.0
        t = np.arange(n, dtype="float64")
        x = _read(
            np, x, t + dev * ctx.fs / (2 * math.pi * wow) * np.sin(2 * math.pi * wow * t / ctx.fs)
        )
    drive = _num(op, "drive", 1.5) or 0.0
    if drive > 0:
        x = np.tanh(x * drive) / math.tanh(drive)
    lp = _num(op, "lp", 7000.0) or 0.0
    if 0 < lp < ctx.fs / 2 - 100:
        x = signal.sosfilt(signal.butter(2, lp, "low", fs=ctx.fs, output="sos"), x, axis=0)
    crackle = _num(op, "crackle", -36.0)
    if crackle is not None and crackle > -90:
        level = _gain(op, "crackle", -36.0)
        dust = np.zeros(n, dtype="float64")
        hits = rng.integers(0, n, size=max(1, int(8 * n / ctx.fs)))
        dust[hits] = rng.uniform(-1.0, 1.0, size=len(hits))
        dust += rng.normal(0.0, 0.25, size=n) * 0.25
        dust = signal.sosfilt(signal.butter(2, 1000.0, "high", fs=ctx.fs, output="sos"), dust)
        x = x + (dust * level)[:, None]
    return x.astype("float32")


def _biquad(kind: str, fc: float, q: float, fs: int) -> tuple[list[float], list[float]]:
    w = 2 * math.pi * min(max(fc, 10.0), fs * 0.49) / fs
    alpha, cw = math.sin(w) / (2 * q), math.cos(w)
    if kind == "hp":
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
    else:
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]
    a0 = 1 + alpha
    return [v / a0 for v in b], [1.0, -2 * cw / a0, (1 - alpha) / a0]


def _op_sweep(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np, signal = ctx.np, ctx.signal
    kind = str(op.get("type") or (op.get("args") or ["hp"])[0]).lower()
    if kind not in ("hp", "lp"):
        raise ValueError("sweep type must be hp or lp")
    f0, f1 = _need(op, "from"), _need(op, "to")
    if min(f0, f1) < 10 or max(f0, f1) > ctx.fs / 2:
        raise ValueError("sweep from/to are cutoff frequencies in Hz, 10 to half the sample rate")
    q = _num(op, "q", 0.707) or 0.707
    a, b = ctx.span(x, op)
    x = x.copy()
    state = np.zeros((2, x.shape[1]))
    block = 64
    for k in range(a, b, block):
        fc = f0 * (f1 / f0) ** ((k - a + block / 2) / (b - a))
        num, den = _biquad(kind, fc, q, ctx.fs)
        x[k : k + block][: b - k], state = signal.lfilter(
            num, den, x[k : min(b, k + block)], axis=0, zi=state
        )
    return x


def _op_pump(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    a, b = ctx.span(x, op)
    floor = 10.0 ** (-abs(_num(op, "depth", 6.0) or 0.0) / 20.0)
    every = ctx.samples(grid_beats(op.get("grid", "1/4")))
    att = ctx.ms(_num(op, "attack", 2.0) or 2.0)
    hold = ctx.ms(_num(op, "hold", 10.0) or 10.0)
    rel = ctx.ms(_num(op, "release", 150.0) or 150.0)
    shape = np.concatenate(
        [
            np.linspace(1.0, floor, att),
            np.full(hold, floor),
            floor + (1.0 - floor) * (1.0 - np.cos(np.linspace(0.0, math.pi, rel))) / 2.0,
        ]
    )
    gain = np.ones(b - a, dtype="float32")
    for start in range(0, b - a, max(1, every)):
        seg = shape[: b - a - start]
        gain[start : start + len(seg)] = np.minimum(gain[start : start + len(seg)], seg)
    x = x.copy()
    x[a:b] *= gain[:, None]
    return x


def _op_swell(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    """Reverse reverb: the hit's reverb tail, reversed, rising into the hit."""
    np, signal = ctx.np, ctx.signal
    hit = ctx.samples(_need(op, "at"))
    size = ctx.samples(_num(op, "len", 2.0) or 2.0)
    src = x[hit : hit + ctx.samples(_num(op, "src", 1.0) or 1.0)]
    if hit <= 0 or not len(src):
        raise ValueError("swell needs at: the beat of the hit to swell into, after the start")
    decay = _within(op, "decay", 1.5, 0.05, 30)
    rng = np.random.default_rng(int(_num(op, "seed", 1.0) or 1))
    n_ir = int(decay * ctx.fs)
    ir = (
        rng.normal(0.0, 1.0, size=(n_ir, x.shape[1]))
        * np.exp(-6.9 * np.arange(n_ir) / n_ir)[:, None]
    )
    wet = np.stack(
        [signal.fftconvolve(src[:, c], ir[:, c])[:size] for c in range(x.shape[1])], axis=1
    )
    peak = float(np.abs(wet).max())
    if peak <= 0:
        return x
    wet *= float(np.abs(src).max()) / peak * _gain(op, "gain", -6.0)
    wet = _fade(np, wet[::-1].astype("float32"), len(wet) // 2, ctx.ms(5.0))
    start = max(0, hit - len(wet))
    x = x.copy()
    x[start:hit] += wet[len(wet) - (hit - start) :]
    return x


def _op_throw(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    """Delay throw: echoes of one window only, ringing after it."""
    np, signal = ctx.np, ctx.signal
    a, b = ctx.span(x, op, 1.0)
    delay = ctx.samples(grid_beats(op.get("time", "1/8d")))
    n = int(_num(op, "n", 4.0) or 4)
    fb = _num(op, "fb", 0.45) or 0.45
    if delay < 16 or not 0 < fb < 1 or not 1 <= n <= 64:
        raise ValueError("throw: time is a note value, fb between 0 and 1, n 1 to 64")
    gain = _gain(op, "gain", -3.0)
    echo = _fade(np, x[a:b], ctx.ms(3.0), ctx.ms(10.0))
    lp = _num(op, "lp", 4000.0) or 0.0
    sos = signal.butter(1, lp, "low", fs=ctx.fs, output="sos") if 0 < lp < ctx.fs / 2 else None
    end = a + n * delay + len(echo)
    if _num(op, "tail", 1.0) and end > len(x):
        _fits(ctx, end, "throw with its echoes")
        x = np.concatenate([x, np.zeros((end - len(x), x.shape[1]), dtype="float32")], axis=0)
    else:
        x = x.copy()
    for k in range(1, n + 1):
        if sos is not None:
            echo = signal.sosfilt(sos, echo, axis=0)
        start = a + k * delay
        seg = (echo * gain * fb ** (k - 1))[: len(x) - start]
        if len(seg):
            x[start : start + len(seg)] += seg.astype("float32")
    return x


def _op_granular(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    np = ctx.np
    grain = ctx.ms(_num(op, "grain", 60.0) or 60.0) // 2 * 2
    spacing = _num(op, "spacing", 0.5) or 0.5
    jitter = (_num(op, "rand", 0.0) or 0.0) * grain
    if grain < 32 or grain >= len(x) or not 0.05 <= abs(spacing) <= 8:
        raise ValueError(
            "granular: grain in ms shorter than the audio, spacing 0.05 to 8 (negative reverses)"
        )
    rng = np.random.default_rng(int(_num(op, "seed", 1.0) or 1))
    hop = grain // 2
    n_out = min(int(len(x) / abs(spacing)), int(len(x) * 4))
    out = np.zeros((n_out + grain, x.shape[1]), dtype="float32")
    window = np.hanning(grain + 1)[:grain].astype("float32")[:, None]
    last = len(x) - grain
    for k in range(n_out // hop):
        src = k * hop * abs(spacing)
        if spacing < 0:
            src = last - src
        src = int(min(max(src + rng.uniform(-jitter, jitter), 0), last))
        out[k * hop : k * hop + grain] += x[src : src + grain] * window
    ctx.cuts = None
    return out[:n_out]


def _op_fade(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    n_in = ctx.samples(_num(op, "in", 0.0) or 0.0)
    n_out = ctx.samples(_num(op, "out", 0.0) or 0.0)
    return _fade(ctx.np, x, n_in, n_out)


def _op_gain(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    db = _num(op, "db", place=0)
    if db is None or abs(db) > 120:
        raise ValueError("gain needs db between -120 and 120")
    a, b = ctx.span(x, op)
    x = x.copy()
    x[a:b] *= 10.0 ** (db / 20.0)
    return x


def _op_normalize(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    peak = float(ctx.np.abs(x).max())
    return x if peak <= 0 else x * (_gain(op, "peak", -1.0) / peak)


def _op_repeat(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    n = int(_num(op, "n", 2.0, place=0) or 2)
    if not 2 <= n <= 64:
        raise ValueError("repeat n must be 2 to 64")
    ctx.cuts = None
    return ctx.np.tile(x, (n, 1))


def _op_dropout(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    a, b = ctx.span(x, op, 1.0)
    edge = min(ctx.ms(5.0), (b - a) // 2)
    x = x.copy()
    x[a:b] = 0.0
    if a >= edge:
        x[a - edge : a] = _fade(ctx.np, x[a - edge : a], 0, edge)
    if b + edge <= len(x):
        x[b : b + edge] = _fade(ctx.np, x[b : b + edge], edge, 0)
    return x


def _op_trim(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    a, b = ctx.span(x, op)
    ctx.cuts = None
    return _fade(ctx.np, x[a:b], ctx.ms(1.0), ctx.ms(3.0))


def _op_export(ctx: _Ctx, x: Any, op: dict[str, Any]) -> Any:
    return x


_OPS = {
    "slice": _op_slice,
    "order": _op_order,
    "shuffle": _op_shuffle,
    "reverse": _op_reverse,
    "stutter": _op_stutter,
    "gate": _op_gate,
    "tapestop": _op_tapestop,
    "halftime": _op_halftime,
    "pitch": _op_pitch,
    "stretch": _op_stretch,
    "crush": _op_crush,
    "lofi": _op_lofi,
    "sweep": _op_sweep,
    "pump": _op_pump,
    "swell": _op_swell,
    "throw": _op_throw,
    "granular": _op_granular,
    "fade": _op_fade,
    "gain": _op_gain,
    "normalize": _op_normalize,
    "repeat": _op_repeat,
    "dropout": _op_dropout,
    "trim": _op_trim,
    "export": _op_export,
}


_TEMPO = r"(?<![\d.])(\d{2,3}(?:\.\d+)?)(?!\d)"


def named_tempo(name: str, fits: Callable[[float], float] | None = None) -> float | None:
    """The tempo a sample pack writes into its names: "Amen_174bpm", "Loop 92.5 BPM". A number
    that touches "bpm" counts before one that does not, and one in front of it before one behind;
    `fits` says how well the audio keeps a tempo, for names with several."""
    name = re.sub(r"-[0-9a-f]{8}$", "", name)  # what `run` adds
    for near in ("", "[ _-]"):
        found = [
            float(m[1])
            for pattern in (rf"{_TEMPO}{near}bpm", rf"bpm{near}{_TEMPO}")
            for m in re.finditer(pattern, name, re.I)
        ]
        found = list(dict.fromkeys(bpm for bpm in found if 30.0 <= bpm <= 300.0))
        if found:
            return max(found, key=fits) if fits and len(found) > 1 else found[0]
    return None


def _renamed(stem: str, bpm: float) -> str:
    """The name for audio of this tempo: the one in the name of the source may have changed."""
    named = named_tempo(stem)
    if named is None or abs(named - bpm) < 0.01:
        return stem
    return re.sub(_TEMPO, lambda m: f"{bpm:.4g}" if float(m[1]) == named else m[0], stem)


def _keeps(np: Any, mono: Any, fs: int, bpm: float) -> float:
    """How well the onsets lie on the 1/16 notes of about this tempo, 0 to 1."""
    hop = max(1, round(fs * 0.005))
    n = len(mono) // hop
    level = np.sqrt(np.mean(mono[: n * hop].reshape(n, hop) ** 2, axis=1))
    onset = np.maximum(0.0, np.diff(level, prepend=0.0))
    around = np.linspace(0.96, 1.04, 61) * bpm / 15.0
    turns = np.exp(2j * np.pi * np.outer(around, np.arange(n) * hop / fs))
    return float(np.abs(turns @ onset).max() / max(float(onset.sum()), 1e-12))


def loop_tempo(seconds: float, estimate: float | None, sure: bool = False) -> tuple[float, str]:
    """A loop is a whole number of bars, which pins its tempo better than beat tracking. `sure`
    says that the audio keeps the 1/16 notes of the estimate."""
    options = [240.0 * bars / seconds for bars in (1, 2, 4, 8, 16, 32) if seconds > 0]
    options = [bpm for bpm in options if 60.0 <= bpm <= 200.0]
    if estimate and options:
        # Beat tracking cannot tell 60 from 120, and a 3-3-2 pattern at 120 looks like 80 or 160.
        for folds in ((1.0, 2.0, 0.5), () if sure else (1.5, 0.75)):
            fits = [
                bpm for bpm in options if any(abs(bpm / (estimate * f) - 1) <= 0.04 for f in folds)
            ]
            if fits:  # the usual range wins a tie
                best = min(fits, key=lambda bpm: (not 80.0 <= bpm <= 175.0, abs(bpm - estimate)))
                return round(best, 3), "loop length"
    if estimate:
        return round(estimate, 2), "estimated"
    if options:
        return round(min(options, key=lambda bpm: abs(bpm - 120.0)), 3), "loop length (assumed)"
    return 120.0, "default"


def _slice_table(ctx: _Ctx, x: Any) -> dict[str, Any]:
    np = ctx.np
    edges = [*(ctx.cuts or []), len(x)]
    rows = []
    for i, (a, b) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        seg = x[a:b]
        peak = float(np.abs(seg).max()) if len(seg) else 0.0
        rows.append(
            [
                i,
                round(ctx.beats(a), 3),
                round((b - a) * 1000.0 / ctx.fs),
                round(20.0 * math.log10(peak), 1) if peak > 0 else -120.0,
                _band(np, seg, ctx.fs) if len(seg) > 64 else "silent",
            ]
        )
    return {"cols": ["i", "beat", "ms", "peak_db", "band"], "count": len(rows), "rows": rows[:64]}


def _export_score(ctx: _Ctx, source: Any, folder: Path, sf: Any, stem: str) -> dict[str, Any]:
    """One sampler channel per distinct step, with notes where the order plays it."""
    slices = _slices(ctx, source)
    placed = ctx.placed
    if placed is None:
        placed = [
            (ctx.beats(c), str(i), ctx.beats(len(slices[i]))) for i, c in enumerate(ctx.cuts or [])
        ]
    folder.mkdir(parents=True, exist_ok=True)
    channels: dict[tuple[str, int], dict[str, Any]] = {}
    for beat, text, length in placed:
        size = ctx.samples(length)
        key = (text, size)
        if key not in channels:
            if len(channels) >= MAX_SCORE_CHANNELS:
                raise ValueError(
                    f"the order uses more than {MAX_SCORE_CHANNELS} distinct steps: "
                    "the score would need that many sampler channels"
                )
            tok = parse_token(text)
            assert tok is not None
            seg = _render_token(ctx, slices, tok, size)
            name = re.sub(r"[^0-9a-z]+", "_", text.replace("^", "p").replace("@", "g").lower())
            wav = folder / f"{stem}_{len(channels):02d}_{name}.wav"
            sf.write(str(wav), seg, ctx.fs, subtype="PCM_24")
            channels[key] = {
                "id": f"chop{len(channels):02d}",
                "name": f"Chop {text}",
                "kind": "wav",
                "wav": str(wav),
                "events": [],
            }
        channels[key]["events"].append([round(beat, 4), round(length, 4), 60, 100])
    return {"tempo": round(ctx.bpm, 3), "time_unit": "beats", "channels": list(channels.values())}


def run(
    path: str | Path,
    recipe: Any,
    bpm: float | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Apply a recipe to an audio file; writes a new file and never touches the source."""
    np, signal, sf = audio._libs()
    ops = parse_recipe(recipe)
    x, fs = audio.load(path)
    seconds = len(x) / fs
    if seconds > MAX_SECONDS:
        raise ValueError(
            f"the file is {seconds:.0f} s long; chop works on up to {MAX_SECONDS:.0f} s"
        )
    if bpm:
        if not 30.0 <= bpm <= 300.0:
            raise ValueError("bpm must be between 30 and 300")
        tempo, origin = float(bpm), "given"
    elif named := named_tempo(
        Path(path).stem, lambda bpm: round(_keeps(np, x.mean(axis=1), fs, bpm), 1)
    ):
        tempo, origin = named, "file name"
    else:
        guess, sure = None, False
        if seconds >= 3.0:
            try:
                mono = x.mean(axis=1)
                found, confidence = audio._estimate_bpm(np, mono, fs)
                if found and confidence > 0.1:
                    # Measured: 0.37 at most in FL's loops that are heard a third too slow, and
                    # above 0.9 in drums at the tempo that is heard.
                    guess, sure = float(found), _keeps(np, mono, fs, found) > 0.5
            except Exception:
                guess = None
        tempo, origin = loop_tempo(seconds, guess, sure)
    ctx = _Ctx(np, signal, fs, tempo)
    source, table, score_at = x, None, None
    exports = any(op["op"] == "export" for op in ops)
    for op in ops:
        if op["op"] == "export":
            score_at = (source, list(ctx.cuts or []), ctx.fades, ctx.placed, ctx.bpm)
            if not ctx.cuts:
                raise ValueError("export needs slices: put 'slice ...' before it")
            continue
        if op["op"] in ("order", "shuffle"):
            source = x
        if exports and ctx.cuts and op["op"] in ("pitch", "stretch"):
            # the cuts move with the audio, so what an export cuts has to move as well
            source = _OPS[op["op"]](_Ctx(np, signal, fs, ctx.bpm), source, op)
        x = _OPS[op["op"]](ctx, x, op)
        if op["op"] == "slice":
            source, table = x, _slice_table(ctx, x)
        if len(x) / fs > MAX_SECONDS:
            raise ValueError(f"{op['op']} made the audio longer than {MAX_SECONDS:.0f} s")
    x = np.nan_to_num(np.asarray(x, dtype="float32"))
    src = Path(path).expanduser()
    made_of = json.dumps([ops, tempo, str(src.resolve())], sort_keys=True, default=str)
    stamp = zlib.crc32(made_of.encode())
    stem = f"{_renamed(src.stem, ctx.bpm)}-{stamp:08x}"
    folder = Path(out_dir).expanduser() if out_dir else paths.data_dir() / "exports" / "chops"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{stem}.wav"
    peak = float(np.abs(x).max()) if len(x) else 0.0
    if peak > 1.0:
        ctx.notes.append(f"peak was {20 * math.log10(peak):+.1f} dBFS: scaled down to -0.3 dBFS")
        x = x * (10.0 ** (-0.3 / 20.0) / peak)
        peak = 10.0 ** (-0.3 / 20.0)
    sf.write(str(out), x, fs, subtype="PCM_24")
    beats = ctx.beats(len(x))
    result: dict[str, Any] = {
        "audio": str(out),
        "seconds": round(len(x) / fs, 3),
        "bpm": round(ctx.bpm, 3),
        "bpm_source": origin,
        "beats": round(beats, 3),
        "bars": round(beats / 4.0, 3),
        "peak_db": round(20.0 * math.log10(peak), 1) if peak > 0 else -120.0,
        "ops": [op["op"] for op in ops],
    }
    if table is not None:
        result["slices"] = table
    if score_at is not None:
        ctx.cuts, ctx.fades, ctx.placed, ctx.bpm = score_at[1:]
        score = _export_score(ctx, score_at[0], folder / f"{stem}-slices", sf, src.stem)
        score_file = folder / f"{stem}.score.json"
        score_file.write_bytes(json.dumps(score, indent=1).encode("utf-8"))
        result["score"] = str(score_file)
        result["score_channels"] = len(score["channels"])
        result["score_notes"] = sum(len(c["events"]) for c in score["channels"])
        result["slice_dir"] = str(folder / f"{stem}-slices")
    if ctx.notes:
        result["notes"] = ctx.notes
    return result
