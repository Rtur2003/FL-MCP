"""Which stem hides which in a mix, in the ear's own critical bands.

Excitation patterns and partial loudness after Moore, Glasberg & Baer (1997), with the closed-form
constants of D. Ward, "Applications of Loudness Models in Audio Engineering" (Birmingham City
University, 2017, eqs. 3.51-3.56 and 3.75-3.78). Each ear hears its own channel, as on headphones,
so panning two stems apart lowers their score. Every frame is judged by itself: what a loud hit
hides in the moment after it is not counted."""

import copy
import math
from pathlib import Path
from typing import Any, NamedTuple

from fl_mcp import audio, samplefile

LISTENING_DB = 83.0  # the mix is judged at this sound level, whatever the level of the files
SILENT_DB = 60.0  # a stem this far below the mix is silent
QUIET_DB = 20.0  # frames this far below a stem's own level do not count (as in EBU 3342)
MAX_FRAMES, PLAN_FRAMES = 800, 300
MAX_STEMS = 40
BANDS = 38  # one ERB wide each
CUTS = tuple(x / 2 for x in range(2, 13))  # dB
MAX_WIDTH = 6  # bands in one collision: about an octave, what one EQ band can treat
MAX_MOVES, MAX_PER_STEM, MAX_COLLISIONS = 8, 3, 12
_FIRST, _STEP = 1.5, 0.5  # ERB number where the bands start, and between two points of a band
_SONE = 0.046871 * _STEP
# threshold of hearing, dB SPL (ISO 226:2003), held above 12.5 kHz
_HEARD_HZ = (
    20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250,
    1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500,
)  # fmt: skip
_HEARD_DB = (
    78.5, 68.7, 59.5, 51.1, 44.0, 37.5, 31.5, 26.5, 22.1, 17.9, 14.4, 11.4, 8.6, 6.2, 4.4, 3.0,
    2.2, 2.4, 3.5, 1.7, -1.3, -4.2, -6.0, -5.4, -1.5, 6.0, 12.6, 13.9, 12.3,
)  # fmt: skip


class _Ear(NamedTuple):
    fc: Any  # centre of each point, Hz
    quiet: Any  # excitation at the threshold of hearing
    k: Any  # masked threshold over masker excitation
    gain: Any
    a: Any
    alpha: Any


def erb_number(np: Any, f: Any) -> Any:
    return 21.4 * np.log10(1 + 0.00437 * f)


def erb_hz(number: Any) -> Any:
    return (10 ** (number / 21.4) - 1) / 0.00437


def _quiet_db(np: Any, f: Any) -> Any:
    x = np.log10(np.minimum(f, 500.0))
    low = 10 ** (0.430688 * x**3 - 2.79761 * x**2 + 5.07385 * x - 1.20606)
    return np.where(f < 500, low, 3.73)


def _ear(np: Any) -> _Ear:
    fc = erb_hz(_FIRST + _STEP * (np.arange(2 * BANDS) + 0.5))
    quiet = _quiet_db(np, fc)
    g = 3.73 - quiet
    a = -1.0706497e-6 * g**5 - 6.0648487e-5 * g**4 - 0.0012047327 * g**3
    a += -0.0068190418 * g**2 - 0.11847826 * g + 4.7138722
    # eq. 3.56 prints a minus before the square; only a plus gives the values of its figure 3.9
    alpha = 2.686429e-5 * g**2 - 0.002002336 * g + 0.1999311
    x = np.log10(np.minimum(fc, 1000.0))
    k = 317.075 - 418.886 * x + 212.891 * x**2 - 49.680 * x**3 + 4.468 * x**4
    low = fc < 500
    return _Ear(
        fc,
        10 ** (quiet / 10),
        10 ** (np.where(fc < 1000, k, -3.01) / 10),
        10 ** (np.where(low, g, 0.0) / 10),
        np.where(low, a, 4.72096),
        np.where(low, alpha, 0.2),
    )


def _to_inner_ear(np: Any, f: Any) -> Any:
    """Power gain of the outer and middle ear: what brings a tone at the threshold of hearing to
    the excitation the model has there."""
    heard = np.interp(np.log(f), np.log(_HEARD_HZ), _HEARD_DB)
    return 10 ** ((_quiet_db(np, f) - heard) / 10)


def _filters(np: Any, mix: Any, f: Any, fc: Any) -> Any:
    """Auditory filter weights (frame, ear, component, point). A filter's lower side gets wider
    with the level of the whole mix there, which is why loud lows hide what is above them."""
    number = erb_number(np, f)
    near = (abs(number[:, None] - number) <= 0.5).astype("float32")
    level = 10 * np.log10(np.maximum(mix @ near, 1e-10)).astype("float32")
    p = 4 * fc / (24.7 * (0.00437 * fc + 1))
    p_1k = 4000 / (24.7 * 5.37)
    g = (f[:, None] - fc) / fc
    fixed = (np.where(g < 0, p * (1 + 0.35 * 51 / p_1k), p) * abs(g)).astype("float32")
    wider = (np.where(g < 0, 0.35 * p / p_1k, 0.0) * abs(g)).astype("float32")
    out = np.empty((*level.shape, len(fc)), dtype="float32")
    for n in range(0, len(out), 100):
        x = fixed - wider * np.minimum(level[n : n + 100, ..., None], 110)
        out[n : n + 100] = (1 + x) * np.exp(-x)
    return out


def _excite(power: Any, filters: Any) -> Any:
    return (power[..., None, :] @ filters)[..., 0, :].astype("float64")


def _alone(np: Any, e: Any, ear: _Ear) -> Any:
    """Loudness of each point (sones) with nothing else playing."""
    n = (ear.gain * e + ear.a) ** ear.alpha - ear.a**ear.alpha
    return _SONE * np.where(e < ear.quiet, n * (2 * e / (e + ear.quiet)) ** 1.5, n)


def _beside(np: Any, e: Any, masker: Any, ear: _Ear) -> Any:
    """Loudness that is left of `e` while `masker` plays."""

    def power(x: Any) -> Any:
        return (ear.gain * x + ear.a) ** ear.alpha

    edge = ear.k * masker + ear.quiet  # the masked threshold
    total, under, at_edge = power(e + masker), power(masker), power(masker + edge)
    at_quiet, base = power(ear.quiet), ear.a**ear.alpha
    over = total - base - (at_edge - at_quiet) * (edge / np.maximum(e, 1e-12)) ** 0.3
    below = (2 * e / (e + edge)) ** 1.5 * (at_quiet - base) * (total - under) / (at_edge - under)
    return _SONE * np.where(e >= edge, over, below)


def _lost(np: Any, alone: Any, e: Any, masker: Any, ear: _Ear) -> tuple[Any, Any]:
    """Per band, summed over frames and ears: loudness alone, and how much of it is hidden."""
    lost = np.clip(alone - _beside(np, e, masker, ear), 0, alone)
    return tuple(x.sum(axis=(0, 1)).reshape(-1, 2).sum(axis=1) for x in (alone, lost))


def peak_gain(f: Any, hz: float, db: float, q: float) -> Any:
    """Power gain of a peaking EQ band, the curve of Fruity Parametric EQ 2."""
    a, x = 10 ** (db / 40), f / hz
    return ((1 - x * x) ** 2 + (a * x / q) ** 2) / ((1 - x * x) ** 2 + (x / (a * q)) ** 2)


def _q(octaves: float) -> float:
    return math.sqrt(2**octaves) / (2**octaves - 1)


def _pct(part: float, whole: float) -> int:
    return round(100 * part / whole) if whole > 0 else 0


class _Scene:
    """The stems of one mix as the inner ear gets them."""

    def __init__(self, files: list[Path]) -> None:
        self.np, signal, _ = audio._libs()
        np = self.np
        rates, seconds = [], []
        for file in files:
            if not file.is_file():
                raise ValueError(f"audio file not found: {file}")
            try:
                frames, rate = samplefile.length(file)
            except Exception as exc:
                raise ValueError(f"cannot read {file.name} as audio ({exc})") from None
            if frames < rate // 10:
                raise ValueError(f"{file.name} is shorter than a tenth of a second")
            rates.append(rate)
            seconds.append(frames / rate)
        fs = max(rates)
        size = 2 ** round(math.log2(0.085 * fs))
        starts = np.arange(0, max(1, max(seconds) * fs - size // 2), size // 2, dtype="int64")
        self.seconds = max(seconds)
        if len(starts) > MAX_FRAMES:  # one from each slice at random: an even step could lock
            slices = np.linspace(0, len(starts), MAX_FRAMES + 1)  # on to the beat
            pick = np.random.default_rng(0).uniform(slices[:-1], slices[1:]).astype("int64")
            starts = starts[pick]
        bins = np.fft.rfftfreq(size, 1 / fs)[1:]
        splits = np.flatnonzero(np.diff(np.floor(4 * erb_number(np, bins)), prepend=-1))
        self.f = np.add.reduceat(bins, splits) / np.diff(splits, append=len(bins))
        window = np.hanning(size)[:, None]
        scale = 2 / (size * (window**2).sum()) * _to_inner_ear(np, self.f)
        power = np.zeros((len(files), len(starts), 2, len(splits)), dtype="float32")
        for s, file in enumerate(files):
            x, rate = audio.load(file)
            x = x[:, :2] if x.shape[1] > 1 else np.repeat(x, 2, axis=1)
            if rate != fs:
                sides = [audio._resample_1d(np, signal, x[:, c], rate, fs) for c in (0, 1)]
                x = np.stack(sides, axis=1)
            for n, start in enumerate(starts):
                part = x[start : start + size]
                if len(part):
                    spec = np.fft.rfft(part * window[: len(part)], n=size, axis=0)[1:]
                    grouped = np.add.reduceat(spec.real**2 + spec.imag**2, splits, axis=0)
                    power[s, n] = (grouped * scale[:, None]).T

        level = power.sum(axis=(2, 3), dtype="float64")
        mix = level.sum(axis=0)
        if mix.max() < 1e-7:
            raise ValueError("every stem is silent")
        mean = mix[mix > 1e-7].mean()
        to_level = 10 ** (LISTENING_DB / 10) / mix[mix > mean / 10].mean()
        level *= to_level
        self.on = level > 10 ** ((LISTENING_DB - SILENT_DB) / 10)
        for s, on in enumerate(self.on):
            if on.any():
                self.on[s] = on & (level[s] > level[s][on].mean() / 10 ** (QUIET_DB / 10))
        self.live = [s for s in range(len(files)) if self.on[s].any()]
        self.power = power * np.float32(to_level)
        self.ear = _ear(np)
        self.filters = _filters(np, self.power.sum(axis=0), self.f, self.ear.fc)
        self.eq = np.ones((len(files), len(self.f)))
        self.e = {s: _excite(self.power[s], self.filters) for s in self.live}
        self.alone = {s: _alone(np, e, self.ear) for s, e in self.e.items()}
        self.total = sum(self.e.values())
        self.full = {s: self.in_mix(s)[0].sum() for s in self.live}

    def thin(self) -> "_Scene":
        """The same mix on fewer frames, to try EQ moves on."""
        few, step = copy.copy(self), slice(None, None, math.ceil(self.on.shape[1] / PLAN_FRAMES))
        few.on, few.power, few.filters = self.on[:, step], self.power[:, step], self.filters[step]
        few.live = [s for s in self.live if few.on[s].any()]
        few.e = {s: self.e[s][step] for s in few.live}
        few.alone = {s: self.alone[s][step] for s in few.live}
        few.total = sum(few.e.values())
        few.full = {s: few.in_mix(s)[0].sum() for s in few.live}
        return few

    def cut(self, s: int, gain: Any) -> "_Scene":
        """The same mix with an EQ gain on stem `s`."""
        new = copy.copy(self)
        new.power, new.eq = self.power.copy(), self.eq.copy()
        new.power[s] *= gain.astype("float32")
        new.eq[s] *= gain
        new.e = {**self.e, s: _excite(new.power[s], self.filters)}
        new.alone = {**self.alone, s: _alone(self.np, new.e[s], self.ear)}
        new.total = self.total - self.e[s] + new.e[s]
        return new

    def pair(self, a: int, b: int) -> tuple[Any, Any]:
        """Loudness of `a` alone and hidden by `b`, per band, over the frames where both play."""
        both = self.on[a] & self.on[b]
        return _lost(self.np, self.alone[a][both], self.e[a][both], self.e[b][both], self.ear)

    def in_mix(self, s: int) -> tuple[Any, Any]:
        """Loudness of `s` alone and hidden by all the others together, per band."""
        np, on = self.np, self.on[s]
        rest = np.maximum(self.total[on] - self.e[s][on], 0)
        return _lost(np, self.alone[s][on], self.e[s][on], rest, self.ear)

    def hidden(self, s: int) -> float:
        """Share of the loudness `s` had alone, before any cut, that is not heard in the mix."""
        alone, lost = self.in_mix(s)
        return float(1 - (alone.sum() - lost.sum()) / self.full[s])

    def index(self) -> float:
        """1 minus the geometric mean of what is heard of each stem, so that a gain for the stem
        that is hidden most counts more than the same gain for one that is clear already."""
        heard = [max(1 - self.hidden(s), 0.01) for s in self.live]
        return 1 - math.exp(sum(math.log(x) for x in heard) / len(heard))

    def coverage(self, keeps: int, gives: int, lo: int, hi: int) -> Any:
        """Where in `gives` the power sits that hides `keeps` in the bands lo..hi."""
        np, both = self.np, self.on[keeps] & self.on[gives]
        pts = slice(2 * lo, 2 * hi + 2)
        ear = _Ear(*(x[pts] for x in self.ear))
        e, masker = self.e[keeps][both][..., pts], self.e[gives][both][..., pts]
        lost = self.alone[keeps][both][..., pts] - _beside(np, e, masker, ear)
        weight = np.clip(lost, 0, None) / np.maximum(masker, 1e-12)
        spread = (self.filters[both][..., pts] @ weight[..., None])[..., 0]
        return (spread * self.power[gives][both]).sum(axis=(0, 1))

    def hidden_after(self, keeps: int, gives: int, lo: int, hi: int, gain: Any) -> float:
        """Share of `keeps` in the bands lo..hi that `gives` hides once EQ `gain` is on it."""
        both, pts = self.on[keeps] & self.on[gives], slice(2 * lo, 2 * hi + 2)
        ear = _Ear(*(x[pts] for x in self.ear))
        power = (self.power[gives][both] * gain).astype("float32")
        masker = _excite(power, self.filters[both][..., pts])
        own = (x[both][..., pts] for x in (self.alone[keeps], self.e[keeps]))
        alone, lost = _lost(self.np, *own, masker, ear)
        return float(lost.sum() / max(alone.sum(), 1e-12))


def _regions(lost: Any) -> list[tuple[int, int]]:
    """Runs of neighbouring bands around each peak of the lost loudness, worst first."""
    left, out = lost.copy(), []
    while len(out) < 3 and left.max() > 0 and left.max() >= 0.25 * lost.max():
        lo = hi = int(left.argmax())
        half = left[lo] / 2
        while lo > 0 and left[lo - 1] >= half and hi - lo < MAX_WIDTH - 1:
            lo -= 1
        while hi < len(left) - 1 and left[hi + 1] >= half and hi - lo < MAX_WIDTH - 1:
            hi += 1
        out.append((lo, hi))
        left[max(0, lo - 1) : hi + 2] = 0
    return out


def _move(scene: _Scene, keeps: int, gives: int, lo: int, hi: int) -> dict[str, Any] | None:
    """The smallest cut in `gives` that takes a quarter off what it hides of `keeps` there."""
    np = scene.np
    before = scene.hidden_after(keeps, gives, lo, hi, 1.0)
    if before < 0.15:
        return None
    cover = scene.coverage(keeps, gives, lo, hi)
    x = np.log2(scene.f)
    mid = float((cover * x).sum() / cover.sum())
    width = 3 * math.sqrt(float((cover * (x - mid) ** 2).sum() / cover.sum()))
    shapes = [(2**mid, width), (float(scene.f[cover.argmax()]), width / 2)]
    found = []
    for hz, octaves in shapes:
        hz, octaves = min(max(hz, 30.0), 16000.0), round(min(max(octaves, 0.3), 2.0), 2)
        cut_already = -10 * math.log10(scene.eq[gives][abs(scene.f - hz).argmin()])
        tried = None
        for db in CUTS:
            if db + cut_already > CUTS[-1] + 0.01:
                break
            gain = peak_gain(scene.f, hz, -db, _q(octaves))
            after = scene.hidden_after(keeps, gives, lo, hi, gain)
            enough = after <= before * 3 / 4
            tried = ((0, db) if enough else (1, after), db, after, hz, octaves, gain)
            if enough:
                break
        if tried:
            found.append(tried)
    if not found:
        return None
    _, db, after, hz, octaves, gain = min(found, key=lambda t: t[0])
    if after > 0.9 * before:
        return None
    return {
        "hz": round(hz) if hz >= 100 else round(hz, 1),
        "db": -db,
        "q": round(_q(octaves), 2),
        "octaves": octaves,
        "hidden_pct": [round(100 * before), round(100 * after)],
        "gain": gain,
    }


def _plan(
    scene: _Scene, found: list[dict[str, Any]], names: list[str]
) -> tuple[list[dict[str, Any]], _Scene]:
    """EQ cuts for the collisions, worst first. Either stem may give way: the cut that lowers the
    index more wins, and one that does not lower it, on some frames or on all, is dropped."""
    moves: list[dict[str, Any]] = []
    few = scene.thin()
    index, whole = few.index(), scene.index()
    for place, hit in enumerate(found):
        if len(moves) == MAX_MOVES:
            break
        tries = []
        for keeps, gives in (hit["pair"], hit["pair"][::-1]):
            if sum(m["stem"] == names[gives] for m in moves) == MAX_PER_STEM:
                continue
            if not (few.on[keeps] & few.on[gives]).any():
                continue
            move = _move(few, keeps, gives, *hit["bands"])
            if move:
                gain = move.pop("gain")
                then = few.cut(gives, gain)
                row = {"stem": names[gives], "for": names[keeps], **move, "collision": place}
                tries.append((then.index(), gives, gain, then, row))
        for now, gives, gain, then, row in sorted(tries, key=lambda t: t[0]):
            if now >= index - 0.001:
                break
            tried = scene.cut(gives, gain)
            if (after := tried.index()) < whole:
                index, few, scene, whole = now, then, tried, after
                moves.append(row)
                break
    return moves, scene


def index(files: list[Path]) -> float:
    """The `masking_index` of `matrix` alone."""
    return round(100 * _Scene(files).index(), 1)


def matrix(stems: str | Path | list[str | Path]) -> dict[str, Any]:
    """How much of every stem each other stem hides, the worst places, and EQ cuts for them.

    `stems` is a folder or a list of files that start at the same moment. Files may differ in
    sample rate and length; a master among them is left out."""
    every = audio.stem_files(stems)
    files = [f for f in every if not audio.is_master(f, every)]
    if len(files) < 2:
        raise ValueError("a masking matrix needs two or more stems besides the master")
    names = [f.stem for f in files]
    if len(set(names)) < len(names):
        names = [f"{f.parent.name}/{f.name}" for f in files]
    scene = _Scene(files)
    live = scene.live
    if len(live) < 2:
        raise ValueError(f"only {names[live[0]]} makes a sound: nothing can hide it")
    if len(live) > MAX_STEMS:
        raise ValueError(f"{len(live)} stems play; pass at most {MAX_STEMS} as a comma list")

    edges = [erb_hz(_FIRST + n) for n in range(BANDS + 1)]
    edges[0] = 20.0  # the lowest band also takes what is under it
    pairs = {(a, b): scene.pair(a, b) for a in live for b in live if a != b}
    found: list[dict[str, Any]] = []
    for a, b in ((a, b) for a in live for b in live if a < b):
        (alone_a, lost_a), (alone_b, lost_b) = pairs[a, b], pairs[b, a]
        for lo, hi in _regions(lost_a + lost_b):
            cut = slice(lo, hi + 1)
            sides = [(alone_a, lost_a), (alone_b, lost_b)]
            hidden = [float(x[cut].sum() / max(n[cut].sum(), 1e-12)) for n, x in sides]
            # a place counts when a stem loses a real part of it, and of itself
            if not any(
                h >= 0.15 and x[cut].sum() >= 0.02 * n.sum()
                for h, (n, x) in zip(hidden, sides, strict=True)
            ):
                continue
            found.append(
                {
                    "pair": (a, b),
                    "bands": (lo, hi),
                    "hidden": hidden,
                    "sone": float((lost_a + lost_b)[cut].sum() / scene.on.shape[1]),
                }
            )
    found.sort(key=lambda hit: -hit["sone"])
    found = found[:MAX_COLLISIONS]

    moves, after = _plan(scene, found, names)
    rows = []
    for s in live:
        alone, lost = scene.in_mix(s)
        rows.append(
            {
                "name": names[s],
                "plays_pct": round(100 * float(scene.on[s].mean())),
                "hidden_pct": round(100 * scene.hidden(s)),
                "after_moves_pct": round(100 * after.hidden(s)),
                "by_band": [
                    _pct(x, n) if n >= 0.005 * alone.sum() else None
                    for x, n in zip(lost, alone, strict=True)
                ],
            }
        )
    out: dict[str, Any] = {
        "read": "matrix[row][column]: % of the row stem's loudness that the column stem hides "
        "while both play; by_band: % that all other stems hide, per band of bands_hz (null: the "
        "stem has next to nothing there)",
        "dur_s": round(scene.seconds, 1),
        "masking_index": round(100 * scene.index(), 1),
        "after_moves": round(100 * after.index(), 1),
        "bands_hz": [round(x) for x in edges],
        "stems": rows,
        "matrix": [
            [0 if a == b else _pct(pairs[a, b][1].sum(), pairs[a, b][0].sum()) for b in live]
            for a in live
        ],
        "collisions": [
            {
                "stems": [names[s] for s in hit["pair"]],
                "hz": [round(edges[hit["bands"][0]]), round(edges[hit["bands"][1] + 1])],
                "hidden_pct": [round(100 * h) for h in hit["hidden"]],
                "lost_sone": round(hit["sone"], 2),
                "together_pct": _pct(
                    (scene.on[hit["pair"][0]] & scene.on[hit["pair"][1]]).sum(),
                    min(scene.on[s].sum() for s in hit["pair"]),
                ),
            }
            for hit in found
        ],
        "moves": moves,
    }
    if len(live) < len(files):
        out["silent"] = [n for s, n in enumerate(names) if s not in live]
    notes = []
    for n, row in enumerate(rows):
        column = sorted(line[n] for m, line in enumerate(out["matrix"]) if m != n)
        if len(column) > 1 and column[(len(column) - 1) // 2] >= 55 and row["hidden_pct"] <= 40:
            notes.append(
                f"{row['name']} hides more than half of most other stems and is hardly hidden "
                "itself: lower its level first, then measure again"
            )
    if len(moves) < len(found):
        notes.append(
            "a collision without a move: an EQ cut there does too little, or takes more from one "
            "stem than it gives the other. Change a level, a pan or a part, or use a sidechain"
        )
    if notes:
        out["notes"] = notes
    return out
