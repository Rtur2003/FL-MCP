"""What was played in a recording, as the tools take it: drums as step grids, chords by name, and
the groove of a performance.

A loop or a stem reads best; the drums and the chords of a whole song come out better after
action=separate. The drums are read by a small network of our own (scripts/train_drums.py)."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from statistics import median
from typing import Any

from fl_mcp import audio, paths
from fl_mcp.deliver import write_midi
from fl_mcp.hum import _hz
from fl_mcp.music.theory import chords_to_notes

FS, SIZE, HOP, BANDS = 44100, 2048, 256, 40
_AROUND = (-3, -2, -1, 0, 1, 2, 4, 7, 11, 18)  # frames before and after the one that is judged
MAX_SECONDS = 600.0
LANES = {  # the General MIDI note, and the range in Hz that says how hard it is hit
    "kick": (36, 30, 150),
    "snare": (38, 150, 9000),
    "hat": (42, 6000, 18000),
    "open": (46, 6000, 18000),
    "cymbal": (49, 3000, 18000),
    "tom": (45, 60, 500),
}
_NEAR_S = 0.045  # two hits of one drum are at least this far apart
MAX_PATTERNS = 8
_ALIKE = 0.2  # share of its hits in which a bar may differ from the pattern it repeats
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _mono(path: str | Path) -> Any:
    np, signal, _ = audio._libs()
    x, fs = audio.load(path)
    if len(x) / fs > MAX_SECONDS:
        raise ValueError(f"the file is {len(x) / fs:.0f} s long; up to {MAX_SECONDS:.0f} is read")
    mono = x.mean(axis=1).astype("float64")
    peak = float(np.abs(mono).max(initial=0.0))
    if peak < 1e-3:
        raise ValueError("the file is silent")
    return audio._resample_1d(np, signal, mono / peak, fs, FS)


def features(y: Any) -> Any:
    """What the network sees of each 5.8 ms: the level of 40 bands, 30 Hz to 18 kHz on a log
    scale, at the frames of `_AROUND`."""
    np, _, _ = audio._libs()
    n = len(y) // HOP + 1
    padded = np.pad(y, (SIZE // 2, SIZE))
    edges = 30.0 * (18000 / 30.0) ** (np.arange(BANDS + 2) / (BANDS + 1))
    freqs = np.fft.rfftfreq(SIZE, 1 / FS)
    low, mid, high = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    bank = np.clip(np.minimum((freqs - low) / (mid - low), (high - freqs) / (high - mid)), 0, None)
    for k in np.flatnonzero(~bank.any(axis=1)):  # narrower than a bin of the spectrum
        bank[k, round(edges[k + 1] / FS * SIZE)] = 1.0
    bank /= bank.sum(axis=1, keepdims=True)
    window = np.hanning(SIZE)
    level = np.empty((n, BANDS), "float32")
    for a in range(0, n, 1024):
        at = np.arange(a, min(n, a + 1024)) * HOP
        power = np.abs(np.fft.rfft(padded[at[:, None] + np.arange(SIZE)] * window)) ** 2
        level[a : a + 1024] = np.sqrt(power @ bank.T)
    level = np.log1p(1000 * level / max(1e-9, float(np.percentile(level.max(axis=1), 99)))) / 7
    first, last = -_AROUND[0], _AROUND[-1]
    framed = np.pad(level, ((first, last), (0, 0)))
    return np.concatenate([framed[first + k : first + k + n] for k in _AROUND], axis=1)


@lru_cache(maxsize=1)
def _network() -> dict[str, Any]:
    np, _, _ = audio._libs()
    with np.load(Path(__file__).parent / "data" / "drums.npz") as file:
        return {name: file[name].astype("float32") for name in file.files}


def _likely(x: Any) -> Any:
    """How sure the network is of a hit of each lane, by frame."""
    np, _, _ = audio._libs()
    net = _network()
    x = (x - net["mean"]) / net["spread"]
    x = np.maximum(x @ net["w0"] + net["b0"], 0)
    x = np.maximum(x @ net["w1"] + net["b1"], 0)
    return 1 / (1 + np.exp(-(x @ net["w2"] + net["b2"])))


def hits(y: Any) -> list[tuple[float, str, float]]:
    """(second, lane, strength 0 to 1) of each drum hit."""
    np, _, _ = audio._libs()
    x = features(y)
    sure = _likely(x)
    now = _AROUND.index(0) * BANDS
    level = np.expm1(7 * x[:, now : now + BANDS])
    middle = 30.0 * (18000 / 30.0) ** (np.arange(1, BANDS + 1) / (BANDS + 1))
    near = round(_NEAR_S * FS / HOP)
    found = []
    for lane, (name, (_, low, high)) in enumerate(LANES.items()):
        p, bands = sure[:, lane], (middle >= low) & (middle <= high)
        heard = []
        for k in np.flatnonzero(p > float(_network()["least"][lane])):
            a = max(0, k - near)
            if p[k] < p[a : k + near + 1].max() or (p[a:k] == p[k]).any():
                continue
            first = max(0, k - 2)
            around = p[first : k + 3]
            at = first + float((around * np.arange(len(around))).sum() / around.sum())
            rise = level[k : k + 6, bands].max(axis=0) - level[max(0, k - 3), bands]
            heard.append((at * HOP / FS, name, float(np.maximum(rise, 0).mean())))
        if heard:
            top = max(1e-9, float(np.percentile([v for *_, v in heard], 90)))
            found += [(t, lane, min(1.0, v / top)) for t, lane, v in heard]
    return sorted(found)


def _fit(np: Any, times: Any, weights: Any, tempos: Any, parts: float) -> Any:
    """How well the times stand on a grid of `parts` to the beat, 0 to 1 for each tempo."""
    out = np.empty(len(tempos))
    for a in range(0, len(tempos), 256):
        turns = 2j * np.pi * parts / 60 * tempos[a : a + 256, None] * times
        out[a : a + 256] = np.abs(np.exp(turns) @ weights)
    return out / weights.sum()


def tempo_of(
    times: list[float], weights: list[float], seconds: float, bpm: float | None = None
) -> tuple[float, float]:
    """The one tempo that beats, eighths and sixteenths agree on, and how much they do (0 to 1)."""
    np, _, _ = audio._libs()
    t, w = np.array(times), np.array(weights)
    if len(t) > 1500:
        keep = np.sort(np.argsort(w)[-1500:])
        t, w = t[keep], w[keep]
    t = t - t[0]

    def score(tempos: Any) -> Any:
        likely = np.exp(-(np.log2(tempos / 115) ** 2) / (2 * 0.7**2))
        ways = [_fit(np, t, w, tempos, k) for k in (0.25, 0.5, 1, 2, 4)]
        return (0.2 * (ways[0] + ways[1]) + 0.6 * ways[2] + ways[3] + ways[4]) * likely

    if bpm:
        tempos = np.array([float(bpm)])
    else:
        near = t <= 40.0  # over a longer time the right tempo is too narrow to be found
        every = t, w
        t, w = t[near], w[near]
        tempos = np.arange(60, 200, 0.05)
        best = float(tempos[score(tempos).argmax()])
        t, w = every
        for reach in (0.15, 0.02):
            tempos = best + np.arange(-1, 1.001, 0.02) * reach * (1 + 9 * (t[-1] < 10))
            best = float(tempos[score(tempos).argmax()])
        most = float(score(np.array([best]))[0])
        bars = seconds * best / 240
        whole = 240 * round(bars) / seconds if round(bars) else best
        for guess, least in ((round(whole, 3), 0.95), (float(round(best)), 0.985)):
            # A loop is a whole number of bars long, and most tempos are whole numbers.
            if abs(guess / best - 1) < 0.02 and score(np.array([guess]))[0] >= least * most:
                best = float(round(guess)) if abs(guess - round(guess)) < 0.06 else guess
                break
        tempos = np.array([best])
    sure = max(float(_fit(np, t, w, tempos, k)[0]) for k in (2, 4))
    # What random times would fit at the best of the tempos searched: about 150 of them differ
    # in a loop of a few seconds, and a fit of 1/sqrt(hits) is what chance gives each of them.
    chance = math.sqrt(2 * math.log(150) * (w**2).sum()) / w.sum()
    sure = 0.0 if chance >= 0.9 else max(0.0, (sure - chance) / (1 - chance))
    return round(float(tempos[0]), 3), round(sure * min(1.0, (len(t) - 1) / 7), 2)


def drum_tempo(
    found: list[tuple[float, str, float]], seconds: float, bpm: float | None = None
) -> tuple[float, float, float | None]:
    """The tempo of drum hits, how sure it is, and the tempo that fits them as well, if any.

    A beat fits twice its tempo too. That is the wrong one where nothing is hit between its
    eighths and the snare comes once in its four beats: 172 is then 86. Under 160 it can be
    either, since trap is written that way, so both are given."""
    np, _, _ = audio._libs()
    tempo, sure = tempo_of([f[0] for f in found], [f[2] for f in found], seconds, bpm)
    if bpm or tempo < 120:
        return tempo, sure, None
    first, sixteenth = found[0][0], 15 / tempo
    sums = [0.0, 0.0]
    for t, _, strength in found:
        sums[round((t - first) / sixteenth) % 2] += strength
    snares = [(t - first, strength) for t, lane, strength in found if lane == "snare"]
    if not snares or min(sums) > 0.045 * sum(sums):
        return tempo, sure, None
    times, weights = np.array(snares).T
    if _fit(np, times, np.sqrt(weights), np.array([tempo]), 0.25)[0] < 0.15:
        return tempo, sure, None
    return (round(tempo / 2, 3), sure, tempo) if tempo >= 160 else (tempo, sure, tempo / 2)


class Bars:
    """The hits on their sixteenths: `rows` of (bar, sixteenth, lane, strength, steps too late),
    from the bar that starts at `zero` seconds."""

    def __init__(
        self, found: list[tuple[float, str, float]], bpm: float, seconds: float = 0.0
    ) -> None:
        np, _, _ = audio._libs()
        self.bpm, self.step = bpm, 15 / bpm
        times, weights = np.array([f[0] for f in found]), np.array([f[2] for f in found])
        zero = self._phase(np, times, weights, 0.0)
        place = np.round((times - zero) / self.step).astype(int)
        says = np.zeros(16)
        for (_, lane, strength), k in zip(found, place, strict=True):
            for sixteenth, share in _WHERE.get(lane, {}).items():
                says[(k - sixteenth) % 16] += strength * share
        loud = np.flatnonzero(weights >= 0.1)  # a faint hit at the very start is no first beat
        head = int(loud[0]) if len(loud) else 0
        first = int(place[head])
        # A cut loop starts on its first beat; so does most music that starts with a drum.
        says[first % 16] += (0.5 if times[head] < 0.1 else 0.2) * (1 + (place[-1] - first) // 16)
        start = first - (first - int(says.argmax())) % 16
        count = seconds * bpm / 240  # a file of whole bars that starts with a hit was cut there
        if times[head] < 0.06 and round(count) and abs(count - round(count)) * 240 / bpm < 0.03:
            start = first
        even = (place - start) % 2 == 0  # the odd ones may swing
        if even.any():
            zero = self._phase(np, times[even], weights[even], zero)
        self.zero = zero + start * self.step
        self.rows = []
        for t, lane, strength in found:
            at = (t - self.zero) / self.step
            k = max(0, round(at))
            self.rows.append((k // 16, k % 16, lane, strength, at - k))
        self.count = max(row[0] for row in self.rows) + 1

    def _phase(self, np: Any, times: Any, weights: Any, near: float) -> float:
        """The second closest to `near` from which a grid of sixteenths fits best."""
        turn = np.exp(2j * np.pi * (times - near) / self.step) @ weights
        return near + float(np.angle(turn)) / (2 * math.pi) * self.step

    def patterns(self) -> tuple[list[dict[str, Any]], list[int]]:
        """Bars that say the same as one pattern, which has what most of them have, and the
        pattern of each bar (-1 for an empty one)."""
        played: list[dict[tuple[str, int], float]] = [{} for _ in range(self.count)]
        for bar, k, lane, strength, _ in self.rows:
            played[bar][lane, k] = max(strength, played[bar].get((lane, k), 0.0))
        members: list[list[int]] = []
        order = []
        for bar, cells in enumerate(played):
            best, most = -1, _ALIKE
            for k, group in enumerate(members):
                other = set(self._common([played[m] for m in group]))
                apart = len(other ^ set(cells)) / max(1, len(other | set(cells)))
                if apart <= most:
                    best, most = k, apart
            if cells and best < 0:
                members.append([])
                best = len(members) - 1
            if cells:
                members[best].append(bar)
            order.append(best if cells else -1)
        out = []
        for group in members:
            cells = self._common([played[m] for m in group])
            grids = {}
            for lane in LANES:
                if any(name == lane for name, _ in cells):
                    signs = [cells.get((lane, k), 0.0) for k in range(16)]
                    grids[lane] = "".join(_DIGITS[_digit(v)] if v else "." for v in signs)
            out.append({"bars": len(group), **grids})
        return out, order

    @staticmethod
    def _common(bars: list[dict[tuple[str, int], float]]) -> dict[tuple[str, int], float]:
        every = {cell for bar in bars for cell in bar}
        out = {}
        for cell in every:
            heard = [bar[cell] for bar in bars if cell in bar]
            if 2 * len(heard) >= len(bars):
                out[cell] = sum(heard) / len(heard)
        return out

    def groove(self) -> dict[str, Any]:
        """How far from the grid it was played, as swing, by sixteenth and by drum."""
        ms = 1000 * self.step
        swings = []  # by drum, so that a snare that is always late is no swing
        for lane in LANES:
            here = [(k % 2, late) for _, k, name, _, late in self.rows if name == lane]
            odd, even = ([late for side, late in here if side == s] for s in (1, 0))
            if len(odd) >= 4:
                swings += [median(odd) - (median(even) if len(even) >= 4 else 0.0)] * len(odd)
        swing = median(swings) if swings else 0.0
        out: dict[str, Any] = {"swing_pct": round(50 + 50 * swing, 1)}
        spread = []
        offsets: list[float | None] = []
        accents: list[float | None] = []
        for k in range(16):
            here = [(v, late) for _, at, _, v, late in self.rows if at == k]
            offsets.append(round(median(late for _, late in here) * ms, 1) if here else None)
            accents.append(round(sum(v for v, _ in here) / len(here), 2) if here else None)
            if len(here) > 1:
                middle = median(late for _, late in here)
                spread += [abs(late - middle) * ms for _, late in here]
        out["offsets_ms"], out["accents"] = offsets, accents
        if spread:
            out["tightness_ms"] = round(1.48 * median(spread), 1)
        lanes = {}
        for lane in LANES:
            late = [
                late - (swing if k % 2 else 0) for _, k, name, _, late in self.rows if name == lane
            ]
            if len(late) >= 4:
                lanes[lane] = round(median(late) * ms, 1)
        out["late_ms"] = lanes
        return out


def _digit(strength: float) -> int:
    """The sign of a step grid: its 35 is velocity 127, and a normal hit has 100."""
    return max(3, min(35, round(35 / 127 * 105 * strength**0.7)))


def drums(
    path: str | Path,
    bpm: float | None = None,
    midi: bool = False,
    out_dir: str | Path | None = None,
    *,
    grids: bool = True,
) -> dict[str, Any]:
    """The drums of a recording as step grids for `fl_steps`, bars that repeat told once."""
    y = _mono(path)
    found = hits(y)
    if len(found) < 2:
        raise ValueError("no drums in this file")
    seconds = len(y) / FS
    tempo, sure, other = drum_tempo(found, seconds, bpm)
    bars = Bars(found, tempo, seconds)
    out: dict[str, Any] = {"file": str(Path(path)), "bpm": tempo}
    remarks = []
    if bpm is None:
        out["bpm_confidence"] = min(sure, 0.5) if other else sure  # two tempos fit: a coin flip
    if other:
        remarks.append(f"it may be {other:g} BPM as well: call with bpm={other:g} to read it so")
    if sure < 0.5:
        remarks.append(
            "the hits do not stand on one grid of sixteenths: the tempo moves, it is played in "
            "triplets, or the tempo is wrong; give bpm, or cut a few bars out (action=chop)"
        )
    out.update(starts_at_s=round(bars.zero, 3), bars_count=bars.count)
    if grids:
        patterns, order = bars.patterns()
        names = [chr(65 + k) if k < 26 else f"P{k + 1}" for k in range(len(patterns))]
        out["order"] = _runs([names[k] if k >= 0 else "-" for k in order])
        out["patterns"] = dict(zip(names, patterns[:MAX_PATTERNS], strict=False))
        if len(patterns) > MAX_PATTERNS:
            remarks.append(f"{len(patterns)} different bars: the first {MAX_PATTERNS} are shown")
    out["groove"] = bars.groove()
    if bpm is None and out["groove"]["swing_pct"] < 45:  # a straight beat reads near 50
        out["bpm_confidence"] = min(out["bpm_confidence"], 0.5)
        remarks.append("the off-beats come early: the tempo may be half or double, give bpm")
    if midi:
        events = [
            (max(0.0, t - bars.zero), 0.1, LANES[lane][0], _digit(v) * 127 / 35)
            for t, lane, v in found
        ]
        out["midi"] = str(
            write_midi(events, _folder(out_dir) / f"{Path(path).stem} drums.mid", bpm=tempo)
        )
    if remarks:
        out["remarks"] = remarks
    return out


def feel(path: str | Path) -> tuple[list[float], list[float]]:
    """How late each sixteenth of the bar is played, in beats, and how loud against the others."""
    file = paths.allowed(path)
    if not file.is_file():
        raise ValueError(f"no such audio file: {file}")
    return _feel(file, file.stat().st_mtime_ns)


@lru_cache(maxsize=8)
def _feel(file: Path, saved: int) -> tuple[list[float], list[float]]:
    read = drums(file, grids=False)
    groove, beat = read["groove"], 60_000 / read["bpm"]
    swing = (groove["swing_pct"] / 100 - 0.5) / 2
    late = [
        (swing if k % 2 else 0.0) if ms is None else ms / beat
        for k, ms in enumerate(groove["offsets_ms"])
    ]
    heard = [v for v in groove["accents"] if v is not None]
    mean = sum(heard) / len(heard)
    return late, [1.0 if v is None else v / mean for v in groove["accents"]]


def _folder(out_dir: str | Path | None) -> Path:
    return Path(out_dir).expanduser() if out_dir else paths.data_dir() / "exports" / "midi"


def _runs(names: list[str]) -> str:
    """'A A A B' as 'A*3 B'."""
    out: list[list[Any]] = []
    for name in names:
        if out and out[-1][0] == name:
            out[-1][1] += 1
        else:
            out.append([name, 1])
    return " ".join(name if n == 1 else f"{name}*{n}" for name, n in out)


# Where in the bar a drum is heard, and how much that says that the bar starts there
_WHERE: dict[str, dict[int, float]] = {
    "kick": {0: 1.0, 8: 0.3, 4: -0.2, 12: -0.3},
    "snare": {4: 1.0, 12: 1.0, 0: -1.0, 8: -0.5},
    "cymbal": {0: 1.0},
}


_CHORD_FS, _CHORD_SIZE, _CHORD_HOP = 22050, 8192, 1024
_LOWEST, _HIGHEST = 28, 88  # notes that are looked for: E1 to E6
_FINE = 3  # parts of a semitone
# What the notes of each kind weigh, by semitones over the root, and what the name costs
_KINDS: dict[str, tuple[dict[int, float], float]] = {
    "": ({0: 1.0, 4: 0.9, 7: 0.9}, 0.0),
    "m": ({0: 1.0, 3: 0.9, 7: 0.9}, 0.0),
    "7": ({0: 1.0, 4: 0.9, 7: 0.8, 10: 0.8}, 0.18),
    "maj7": ({0: 1.0, 4: 0.9, 7: 0.8, 11: 0.8}, 0.18),
    "m7": ({0: 1.0, 3: 0.9, 7: 0.8, 10: 0.8}, 0.18),
    "sus2": ({0: 1.0, 2: 0.9, 7: 0.9}, 0.25),
    "sus4": ({0: 1.0, 5: 0.9, 7: 0.9}, 0.25),
    "dim": ({0: 1.0, 3: 0.9, 6: 0.9}, 0.25),
    "m7b5": ({0: 1.0, 3: 0.9, 6: 0.8, 10: 0.8}, 0.3),
    "5": ({0: 1.0, 7: 0.9}, 0.35),
}


def _notes_heard(y: Any, edges: Any) -> Any:
    """How strongly each note from `_LOWEST` sounds between two edges, in seconds, its overtones
    explained by the notes below."""
    np, signal, _ = audio._libs()
    from scipy.optimize import nnls

    y = audio._resample_1d(np, signal, y, FS, _CHORD_FS)
    size, hop = _CHORD_SIZE, _CHORD_HOP
    n = len(y) // hop + 1
    padded = np.pad(y, size // 2)
    window = np.hanning(size)
    freqs = np.fft.rfftfreq(size, 1 / _CHORD_FS)
    top = _HIGHEST + 24
    places = np.arange(_LOWEST - 1, top, 1 / _FINE)
    shift = 12 * np.log2(np.maximum(freqs, 1) / 440) + 69
    # Each place hears the bins around it, at least the closest two of them.
    width = np.maximum(0.35, 12 * np.log2(1 + 1.2 * _CHORD_FS / size / _hz(np, places)))
    hears = np.exp(-0.5 * ((shift[None, :] - places[:, None]) / width[:, None] * 2) ** 2)
    hears[:, freqs < 20] = 0
    hears /= hears.sum(axis=1, keepdims=True)
    level = np.empty((n, len(places)))
    for a in range(0, n, 256):
        at = np.arange(a, min(n, a + 256)) * hop
        level[a : a + 256] = (
            np.abs(np.fft.rfft(padded[at[:, None] + np.arange(size)] * window)) @ hears.T
        )
    # The same note at the same strength in the bass and in the treble, whatever the sound is
    around = np.ones(18 * _FINE) / (18 * _FINE)
    keys = np.arange(_LOWEST, _HIGHEST + 1)
    sound = np.zeros((len(places), len(keys)))
    for h in range(1, 9):
        apart = places[:, None] - (keys[None, :] + 12 * math.log2(h))
        sound += 0.7 ** (h - 1) * np.exp(-0.5 * (apart / 0.35) ** 2)
    out = np.zeros((len(edges) - 1, len(keys)))
    middle = np.arange(n) * hop / _CHORD_FS
    for k, (a, b) in enumerate(zip(edges, edges[1:], strict=False)):
        inside = level[(middle >= a + 0.15 * (b - a)) & (middle < b - 0.15 * (b - a))]
        if not len(inside):
            inside = level[[min(n - 1, int(a * _CHORD_FS / hop))]]
        mean = inside.mean(axis=0)
        if mean.max() > 1e-6:
            even = np.convolve(np.pad(mean, 9 * _FINE, mode="edge"), around, "same")
            even = even[9 * _FINE : 9 * _FINE + len(mean)]
            out[k] = nnls(sound, mean / np.sqrt(even + 0.02 * mean.max()))[0]
    return out


def _beats(y: Any, bpm: float | None) -> tuple[float, float, float, bool, float | None]:
    """Tempo, how sure it is, the second of a beat, whether that beat starts a bar, and the other
    tempo that fits as well, if any."""
    np, _, _ = audio._libs()
    seconds = len(y) / FS
    found = hits(y)
    if len(found) >= 8:
        tempo, sure, other = drum_tempo(found, seconds, bpm)
        if sure >= 0.5:
            return tempo, min(sure, 0.5) if other else sure, Bars(found, tempo).zero, True, other
    x = features(y)
    now = _AROUND.index(0) * BANDS
    level = x[:, now : now + BANDS]
    rise = np.maximum(level[4:] - level[:-4], 0).mean(axis=1)
    rise = np.pad(rise, (4, 0))
    near = 12
    least = 0.25 * float(np.percentile(rise, 99.5))
    marks = [
        (k * HOP / FS, float(rise[k]))
        for k in np.flatnonzero(rise > least)
        if rise[k] == rise[max(0, k - near) : k + near + 1].max()
    ]
    if len(marks) < 2:
        return bpm or 120.0, 0.0, 0.0, False, None
    times, weights = [m[0] for m in marks], [m[1] for m in marks]
    tempo, sure = tempo_of(times, weights, seconds, bpm)
    other = None
    if bpm is None:
        other = _rival(np, np.array(times), np.array(weights), tempo)
        if other or _one_lattice(np, np.array(times) * tempo / 60, np.array(weights)):
            sure = min(sure, 0.3 if not other else 0.5)  # a guess, or two tempos fit as well
    turn = np.exp(2j * np.pi * np.array(times) * tempo / 60) @ np.array(weights)
    angle = float(np.angle(turn)) / (2 * math.pi) * 60 / tempo
    return tempo, sure, angle, False, other


def _rival(np: Any, times: Any, weights: Any, tempo: float) -> float | None:
    """A tempo in a simple ratio to `tempo` that the sounds fit at least 85% as well, or None."""

    def fit(bpm: float) -> float:
        tempos = np.array([bpm])
        ways = [float(_fit(np, times, weights, tempos, k)[0]) for k in (0.25, 0.5, 1, 2, 4)]
        return 0.2 * (ways[0] + ways[1]) + 0.6 * ways[2] + ways[3] + ways[4]

    near = [round(tempo * r, 1) for r in (0.5, 2 / 3, 0.75, 4 / 3, 1.5, 2)]
    near = [b for b in near if 60 <= b <= 200]
    if not near:
        return None
    top = max(near, key=fit)
    return float(round(top)) if fit(top) >= 0.85 * fit(tempo) else None


def _one_lattice(np: Any, beats: Any, weights: Any) -> bool:
    """Whether nearly all of the sound starts on one beat of every 2, 3 or 4: a tempo that is a
    multiple or a fraction of the true one fits such sound as well."""
    share = weights / weights.sum()
    for period in (2, 3, 4):
        phase = np.round(beats).astype(int) % period
        if np.bincount(phase, weights=share, minlength=period).max() >= 0.9:
            return True
    return False


def _path(np: Any, cost: Any, change: Any) -> list[int]:
    """The cheapest row of states, `cost` by beat and state, `change` the price of a new one."""
    best, back = cost[0].copy(), np.empty(cost.shape, int)
    for k in range(1, len(cost)):
        low = int(best.argmin())
        new = best[low] + change[k] < best
        back[k] = np.where(new, low, np.arange(cost.shape[1]))
        best = np.where(new, best[low] + change[k], best) + cost[k]
    state = int(best.argmin())
    out = [state]
    for k in range(len(cost) - 1, 0, -1):
        state = int(back[k, state])
        out.append(state)
    return out[::-1]


def chords(
    path: str | Path,
    bpm: float | None = None,
    midi: bool = False,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """The chords of a recording by name, as `fl_notes chords` takes them."""
    np, _, _ = audio._libs()
    y = _mono(path)
    seconds = len(y) / FS
    tempo, sure, zero, bar_known, other = _beats(y, bpm)
    beat = 60 / tempo
    first = math.ceil((0 - zero) / beat - 0.5)
    count = max(1, round((seconds - zero) / beat) - first)
    edges = zero + (first + np.arange(count + 1)) * beat
    heard = np.sqrt(_notes_heard(y, edges))
    keys = np.arange(_LOWEST, _HIGHEST + 1)
    treble = np.clip((keys - 33) / 8, 0, 1) * np.clip((94 - keys) / 14, 0, 1)
    low = np.clip((55 - keys) / 7, 0, 1)
    upper, bass = np.zeros((count, 12)), np.zeros((count, 12))
    for k, key in enumerate(keys):
        upper[:, key % 12] += heard[:, k] * treble[k]
        bass[:, key % 12] += heard[:, k] * low[k]
    sounding = upper.sum(axis=1) + bass.sum(axis=1)
    quiet = sounding < 0.08 * np.percentile(sounding, 90)
    # A bass that is much louder than the chord over it does not make the chord small.
    order = np.sort(upper, axis=1)
    upper = np.minimum(1, upper / np.maximum(0.5 * (order[:, -1:] + order[:, -3:-2]), 1e-9))
    bass /= np.maximum(bass.max(axis=1, keepdims=True), 1e-9)
    names, cost = ["-"], [np.where(quiet, 0.0, 3.0)]
    for root in range(12):
        for kind, (parts, price) in _KINDS.items():
            want = np.zeros(12)
            for apart, weight in parts.items():
                want[(root + apart) % 12] = weight
            away = np.square(upper - want).sum(axis=1)
            names.append(audio._NOTE_NAMES[root] + kind)
            cost.append(np.where(quiet, 0.5, away + price + 0.25 * (1 - bass[:, root])))
    table = np.stack(cost, axis=1)
    row = _path(np, table, np.full(count, 1.2))
    # Chords change at the start of a bar more than elsewhere; so say the drums, or the first
    # sound of the file.
    turns = [k % 4 for k in range(1, count) if row[k] != row[k - 1]]
    votes = [turns.count(p) / max(1, len(turns)) for p in range(4)]
    votes[(-first if bar_known else int(np.argmin(quiet))) % 4] += 0.5
    phase = votes.index(max(votes))
    price = np.array([(0.8, 1.8, 1.2, 1.8)[(k - phase) % 4] for k in range(count)])
    row = _path(np, table, price)
    start = phase - 4 if phase and any(row[k] for k in range(phase)) else phase
    out: dict[str, Any] = {"file": str(Path(path)), "bpm": tempo}
    if bpm is None:
        out["bpm_confidence"] = sure
    out["starts_at_s"] = round(float(edges[0]) + start * beat, 3)
    runs: list[list[int]] = []
    for k, state in enumerate(row):
        if runs and runs[-1][0] == state:
            runs[-1][2] += 1
        else:
            runs.append([state, k - start, 1])
    runs = [[state, max(0, at), length + min(0, at)] for state, at, length in runs]
    said = [f"{names[s]}@{at}:{n}" for s, at, n in runs if s and n > 0]
    if not said:
        raise ValueError("no chords in this file")
    out["key"], out["key_confidence"], _ = audio._key_of(np, (upper[~quiet] ** 2).sum(axis=0))
    out["chords"] = ", ".join(said)
    if midi:
        events = [
            (at * beat, length * beat, pitch, velocity)
            for pitch, at, length, velocity in chords_to_notes(out["chords"])
        ]
        file = _folder(out_dir) / f"{Path(path).stem} chords.mid"
        out["midi"] = str(write_midi(events, file, bpm=tempo))
    if bpm is None and (sure < 0.4 or other):
        fits = f": {other:g} BPM fits as well" if other else ""
        out["remarks"] = [f"the tempo is a guess{fits}: give bpm when you know it"]
    return out


READERS = ("drums", "groove", "chords")


def run(
    path: str | Path,
    ops: str,
    bpm: float | None = None,
    midi: bool = False,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    if bpm is not None and not 30 <= bpm <= 300:
        raise ValueError("bpm must be between 30 and 300")
    what = ops.lower().strip()
    if what == "chords":
        return chords(path, bpm, midi, out_dir)
    return drums(path, bpm, midi, out_dir, grids=what == "drums")
