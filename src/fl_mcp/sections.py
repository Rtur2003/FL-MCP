"""A mix against a reference section by section: verse with verse, chorus with chorus.

The sections come from the caller, from the markers of a `.flp`, or from the audio. Found in the
audio, a boundary is where level, tone and width change and stay changed; the names are read off
the energy, so "chorus" means the full, loud parts and "verse" the parts under them."""

import math
import re
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any, NamedTuple

from fl_mcp import audio
from fl_mcp.flp import Flp, _seconds_at

FINE_S, COARSE_S = 0.05, 0.5  # steps in which a boundary is placed and looked for
MAX_STEPS = 1200  # longer files are read in longer steps
SHORTEST_S = 6.0  # a section that is found lasts at least this long
CHANGE_DB = 2.5  # and differs by this much from the one before it
LEVELS_DB = 1.5  # energy between verse and chorus, at least
BELOW_DB = 3.0  # a first, last or middle section this far under the verses is not a verse
TAIL_S = 12.0  # a last stretch up to this long that only dies away is no section
GAP_S = 1.0  # silence this long is cut out before sections are looked for
MONO_DB = -40.0  # side level that stands for mono
STEP_S = 8.0  # as much of a section on either side of its border is what a step is heard by
SAME_DB = 2.0  # a difference this alike in every section belongs to the whole song
_TOP = ("high_mid", "high", "air")
_HEARD_BANDS = ("bass", "low_mid", "mid", "high_mid", "high")
_SILENT = {"lufs_i": -120.0}
_KINDS = (
    ("build", r"\bpre\b|pre-?chorus|build|\brise|ramp|transition|ön nakarat"),
    ("break", r"break|bridge|interlude|\bcalm\b|mid(dle)? ?8|köprü"),
    ("chorus", r"chorus|hook|drop|refrain|nakarat|climax|\bpeak|groove|^b$"),
    ("verse", r"verse|\btheme|\bkita|strophe|couplet|\brap\b|^v ?\d*$|^a$"),
    ("intro", r"intro|opening|^start$|giriş"),
    ("outro", r"outro|ending|closing|\bcoda\b|çikiş|bitiş"),
)

Marks = list[tuple[float, str]]


class Section(NamedTuple):
    start: float
    end: float
    name: str


def _lower(name: str) -> str:
    text = name.strip().replace("İ", "i")
    return (text if text.isascii() else text.replace("I", "ı")).lower()


def _base(name: str) -> str:
    """The name without its number: 'Verse 2' is a 'verse'."""
    return re.sub(r"[\s_#.-]*\d+$", "", _lower(name)) or _lower(name)


def kind_of(name: str) -> str:
    """What a section is for: 'Drop 2' and 'Final chorus' are both a chorus."""
    forms = [form.replace("ı", "i") for form in (_lower(name), _base(name))]  # 'Intro (kısa)'
    return next(
        (kind for kind, words in _KINDS if any(re.search(words, t) for t in forms)), _base(name)
    )


def project_marks(path: str | Path) -> Marks:
    """The section markers of a project, in seconds of its render."""
    flp = Flp.open(path)
    tempo = flp.tempo_steps()
    marks = [
        (_seconds_at(tempo, m["position"], flp.ppq), m["name"].strip())
        for m in flp.markers()
        if m["flags"] != 8 and m["name"].strip()  # 8 is a time signature
    ]
    if not marks:
        raise ValueError(f"{Path(path).name} has no section markers in its playlist")
    return marks


def _bounds(marks: Marks, dur: float, who: str) -> list[Section]:
    marks = sorted((max(0.0, float(t)), str(name)) for t, name in marks)
    stop = next((t for t, name in marks if name.strip().lower() == "end"), None)
    if stop is not None:
        dur, marks = min(dur, stop), [m for m in marks if m[0] < stop]
    late = [f"{name} at {t:g} s" for t, name in marks if t >= dur - 0.5]
    if late:
        raise ValueError(f"{who} lasts {dur:.1f} s, but its sections have {', '.join(late)}")
    ends = [t for t, _ in marks[1:]] + [dur]
    out = [
        Section(t, end, name)
        for (t, name), end in zip(marks, ends, strict=False)
        if end - t >= 0.5 and name.strip()
    ]
    if not out:
        raise ValueError(f"no section of {who} lasts half a second or more")
    return out


class _Profile(NamedTuple):
    step: float  # seconds
    power: Any  # (steps, bands) of both channels
    side: Any  # (steps,)
    mid: Any
    heard: Any  # K-weighted power


def _profile(np: Any, signal: Any, x: Any, fs: int) -> _Profile:
    size, hop = 2 ** round(math.log2(0.085 * fs)), round(FINE_S * fs)
    left, right = x[:, 0], x[:, min(1, x.shape[1] - 1)]
    pair = np.stack([(left + right) / 2, (left - right) / 2]).astype("float32")
    pair = np.pad(pair, ((0, 0), (0, size)))
    freqs = np.fft.rfftfreq(size, 1 / fs)
    edges = [f for f in np.geomspace(40, 16000, 19) if f < fs / 2]
    at = np.searchsorted(freqs, edges)
    weight = np.ones(len(freqs))
    for b, a in audio.k_filters(fs):
        weight *= abs(signal.freqz(b, a, worN=freqs, fs=fs)[1]) ** 2
    window = np.hanning(size).astype("float32")
    frames = np.lib.stride_tricks.sliding_window_view(pair, size, axis=1)[:, ::hop]
    frames = frames[:, : max(1, math.ceil(len(x) / hop))]
    power, heard, mid, side = [], [], [], []
    for n in range(0, frames.shape[1], 400):
        spec = np.fft.rfft(frames[:, n : n + 400] * window, axis=2)
        energy = (spec.real**2 + spec.imag**2) * 2 / (size * float((window**2).sum()))
        both = 2 * energy.sum(axis=0)  # mid and side powers to left plus right
        power.append(np.add.reduceat(both, at, axis=1)[:, : len(at) - 1])
        heard.append(both @ weight)
        mid.append(energy[0].sum(axis=1))
        side.append(energy[1].sum(axis=1))
    return _Profile(hop / fs, *(np.concatenate(v) for v in (power, side, mid, heard)))


def _pool(np: Any, p: _Profile, count: int) -> _Profile:
    """The profile in steps `count` times as long."""
    cuts = np.arange(0, len(p.heard), count)
    sizes = np.diff(cuts, append=len(p.heard))
    pooled = [
        (np.add.reduceat(v, cuts, axis=0).T / sizes).T for v in (p.power, p.side, p.mid, p.heard)
    ]
    return _Profile(p.step * count, *pooled)


def _features(np: Any, p: _Profile, floor: float) -> Any:
    """Level per half octave, loudness and width, scaled so that a distance reads in dB."""

    def db(v: Any) -> Any:
        return 10 * np.log10(np.maximum(v, floor))

    width = np.clip(db(p.side) - db(p.mid), -30, 6)
    bands = db(p.power) / math.sqrt(p.power.shape[1])
    return np.concatenate([bands, db(p.heard)[:, None], width[:, None] * 0.4], axis=1)


def _split(np: Any, f: Any, shortest: int) -> list[int]:
    """Starts of the sections: the division into level stretches that explains `f` best, where
    each further section has to pay for itself (optimal partitioning)."""
    n = len(f)
    sums = np.concatenate([np.zeros((1, f.shape[1])), np.cumsum(f, axis=0)])
    squares = np.concatenate([[0.0], np.cumsum((f**2).sum(axis=1))])
    noise = float(np.median((np.diff(f, axis=0) ** 2).sum(axis=1))) if n > 1 else 0.0
    price = max(shortest / 2 * CHANGE_DB**2, 2 * noise * math.log(max(n, 2)))
    best, back = np.full(n + 1, np.inf), np.zeros(n + 1, dtype=int)
    best[0] = -price
    for end in range(shortest, n + 1):
        starts = np.arange(0, end - shortest + 1)
        inside = squares[end] - squares[starts]
        inside -= ((sums[end] - sums[starts]) ** 2).sum(axis=1) / (end - starts)
        cost = best[starts] + inside + price
        back[end] = int(cost.argmin())
        best[end] = cost[back[end]]
    out, end = [], n
    while end > 0:
        end = int(back[end])
        out.append(end)
    return out[::-1]


def _place(np: Any, f: Any, at: int, reach: int) -> int:
    """Move a boundary to the fine step that divides its surroundings best."""
    lo, hi = max(0, at - reach), min(len(f), at + reach)
    part = f[lo:hi]
    count = np.arange(1, len(part))[:, None]
    left = np.cumsum(part, axis=0)[:-1]
    right = part.sum(axis=0) - left
    gain = (left**2 / count + right**2 / (len(part) - count)).sum(axis=1)
    return lo + 1 + int(gain.argmax())


def _two_levels(energy: list[float], length: list[float]) -> tuple[float, float, float] | None:
    """The threshold that parts `energy` into two levels best, the mean of the lower level and
    how far the upper one is above it. None when there is only one level."""
    best = None
    order = sorted(set(energy))
    pairs = list(zip(energy, length, strict=True))
    for below, above in zip(order, order[1:], strict=False):
        mass, mean = [], []
        for side in ([p for p in pairs if p[0] <= below], [p for p in pairs if p[0] > below]):
            mass.append(sum(w for _, w in side))
            mean.append(sum(e * w for e, w in side) / mass[-1])
        apart = mean[1] - mean[0]
        score = mass[0] * mass[1] * apart**2
        if apart >= LEVELS_DB and (best is None or score > best[0]):
            best = (score, (below + above) / 2, mean[0], apart)
    return best and best[1:]


def _names(energy: list[float], length: list[float]) -> list[str]:
    """Names for the sections of one song from how much energy each has.

    Two levels are verse and chorus. A few sections far under both are intro, outro or a break,
    by where they stand."""
    n, total = len(energy), sum(length)
    levels, aside = _two_levels(energy, length), set()
    order = sorted(range(n), key=lambda i: energy[i])
    for count in range(1, n - 1):
        under, rest = order[:count], order[count:]
        two = _two_levels([energy[i] for i in rest], [length[i] for i in rest])
        if two is None:
            continue
        # The longer the quiet parts, the more likely they are the verses and the small step
        # above them is between two choruses. And verses are a good part of a song.
        share = sum(length[i] for i in under) / total
        step = two[1] - energy[under[-1]]
        verses = sum(length[i] for i in rest if energy[i] <= two[0]) / total
        if share <= 0.4 and verses >= 0.15 and step >= BELOW_DB and two[2] >= share * min(step, 10):
            levels, aside = two, set(under)
            break
    if levels is None:
        return ["whole"] * n
    names = ["verse" if e <= levels[0] else "chorus" for e in energy]
    for i in aside:
        before, after = set(range(i)) <= aside, set(range(i + 1, n)) <= aside
        names[i] = "intro" if before else "outro" if after else "break"
    return names


def _rings_out(np: Any, heard: Any, step: float) -> bool:
    """Whether a last stretch is only the notes and the reverb of the song dying away."""
    count = round(1 / step)
    seconds = len(heard) // count
    if not 3 <= seconds <= TAIL_S:
        return False
    level = 10 * np.log10(heard[: seconds * count].reshape(seconds, count).mean(axis=1) + 1e-15)
    return bool(np.diff(level).max() < 2 and level[-1] < level[0] - 10)


def _sounding(np: Any, on: Any, gap: int) -> Any:
    """The steps that are not part of a silence of `gap` steps or more, or of one at an end."""
    at = np.flatnonzero(on)
    if not len(at):
        return at
    runs = np.split(at, np.flatnonzero(np.diff(at) > gap) + 1)
    return np.concatenate([np.arange(r[0], r[-1] + 1) for r in runs])


def detect(x: Any, fs: int) -> list[Section]:
    """The sections of a song, found and named from its sound."""
    np, signal, _ = audio._libs()
    dur = len(x) / fs
    fine = _profile(np, signal, x, fs)
    floor = max(float(np.percentile(fine.heard, 95)) * 1e-6, 1e-12)
    heard = _sounding(np, fine.heard > floor, round(GAP_S / fine.step))
    if not len(heard):
        raise ValueError("the file is silent")
    part = _Profile(fine.step, *(v[heard] for v in fine[1:]))
    count = max(round(COARSE_S / fine.step), math.ceil(len(heard) / MAX_STEPS))
    coarse = _features(np, _pool(np, part, count), floor)
    shortest = max(2, math.ceil(SHORTEST_S / (count * fine.step)))
    cuts = [0, len(heard)]
    if len(coarse) >= 2 * shortest:
        close, reach = _features(np, part, floor), round(2 * COARSE_S / fine.step)
        starts = _split(np, coarse, shortest)[1:]
        cuts[1:1] = [_place(np, close, s * count, reach) for s in starts]
    if len(cuts) > 2 and _rings_out(np, part.heard[cuts[-2] :], fine.step):
        cuts.pop()
    energy, length = [], []
    for a, b in zip(cuts, cuts[1:], strict=False):
        loud = 10 * math.log10(max(float(part.heard[a:b].mean()), floor))
        full = 10 * np.log10(np.maximum(part.power[a:b].mean(axis=0), floor))
        energy.append((loud + float(full.mean())) / 2)
        length.append((b - a) * fine.step)
    out: list[Section] = []
    for a, b, name in zip(cuts, cuts[1:], _names(energy, length), strict=False):
        t0, t1 = float(heard[a] * fine.step), float(min((heard[b - 1] + 1) * fine.step, dur))
        if out and out[-1].name == name:
            out[-1] = out[-1]._replace(end=t1)
        else:
            out.append(Section(t0, t1, name))
    return out


class _Song:
    """One track, its sections, and what is measured in each kind of them."""

    def __init__(self, path: str | Path, marks: Marks | None, who: str) -> None:
        self.np = audio._libs()[0]
        self.x, self.fs = audio.load(path)
        dur = len(self.x) / self.fs
        self.found = marks is None
        self.sections = detect(self.x, self.fs) if marks is None else _bounds(marks, dur, who)

    def groups(self, shared: set[str]) -> dict[str, list[Section]]:
        """Sections by the name both tracks use, otherwise by what they are for."""
        out: dict[str, list[Section]] = {}
        for s in self.sections:
            base = _base(s.name)
            out.setdefault(base if base in shared else kind_of(s.name), []).append(s)
        return out

    def measure(self, parts: list[Section]) -> dict[str, Any] | None:
        """The parts as one piece of audio; None when they are silent."""
        cut = [self.x[round(p.start * self.fs) : round(p.end * self.fs)] for p in parts]
        x = self.np.concatenate(cut)
        lufs = audio.loudness(x, self.fs)["lufs_i"]
        if lufs is None:
            return None
        wide, bands = audio.stereo(x, self.fs), audio.spectrum(x, self.fs)
        return {
            "at": [[round(p.start, 1), round(p.end, 1)] for p in parts],
            "lufs_i": lufs,
            "crest_db": audio.peaks(x)["crest_db"],
            "side_db": MONO_DB if wide is None else max(MONO_DB, wide["side_db"]),
            "top_db": round(10 * math.log10(sum(10 ** (bands[b] / 10) for b in _TOP)), 1),
            "bands_db": bands,
        }


def _pairs(
    mix: _Song, ref: _Song, mine: dict[str, list[Section]], theirs: dict[str, list[Section]]
) -> tuple[list[tuple[str, str]], dict[str, Any]]:
    """The groups to compare as (mix, reference), and what has to be said about the choice."""
    notes: list[str] = []
    if any(song.found and len(song.sections) > 1 for song in (mix, ref)):
        notes.append(
            "sections found in the audio are named by energy (chorus = the full, loud parts): "
            "check `structure`, and give the times yourself where it is wrong"
        )
    if list(mine) == ["whole"] and list(theirs) != ["whole"]:
        name = max(
            theirs, key=lambda k: (k == "chorus", (ref.measure(theirs[k]) or _SILENT)["lufs_i"])
        )
        notes.append(
            f"the mix has one section, so it is compared with the reference's {name}: name it, "
            "as in '0:Verse | auto', to compare it with another"
        )
        return [("whole", name)], {"notes": notes}
    if list(theirs) == ["whole"] and list(mine) != ["whole"]:
        notes.append("the reference has one section: all of it stands against each of the mix")
        return [(name, "whole") for name in mine], {"notes": notes}
    both = [(name, name) for name in mine if name in theirs]
    if not both:
        raise ValueError(
            f"no section in common: the mix has {', '.join(mine)}, the reference "
            f"{', '.join(theirs)}. Use the same names on both sides"
        )
    said: dict[str, Any] = {"notes": notes}
    left = {
        side: [name for name in names if name not in dict(both)]
        for side, names in (("mix", mine), ("reference", theirs))
    }
    if any(left.values()):
        said["unmatched"] = {side: names for side, names in left.items() if names}
    return both, said


def _row(name: str, a: dict[str, Any], b: dict[str, Any], top_hz: float) -> dict[str, Any]:
    # against the middle band: one band too many must not make all the others look weak
    diff = {k: a["bands_db"][k] - b["bands_db"][k] for k, _, hi in audio.BANDS if hi <= top_hz}
    middle = median(diff.values())
    return {
        "section": name,
        **{
            side: {k: v[k] for k in ("at", "lufs_i", "crest_db", "side_db")}
            for side, v in (("mix", a), ("reference", b))
        },
        "loudness_diff_lu": round(a["lufs_i"] - b["lufs_i"], 1),
        "width_diff_db": round(a["side_db"] - b["side_db"], 1),
        "crest_diff_db": round(a["crest_db"] - b["crest_db"], 1),
        "bands_diff_db": {k: round(v - middle, 1) for k, v in diff.items()},
    }


def _of(row: dict[str, Any], about: str) -> float:
    bands = row["bands_diff_db"]
    return float(bands[about] if about in bands else row[f"{about}_diff_db"])


def _add_moves(rows: list[dict[str, Any]], anchor: dict[str, Any]) -> None:
    """Moves for each section: tone, width, dynamics, then its level against the loudest one."""
    for row in rows:
        tonal = [
            {"band": band, "delta_db": d}
            for band, d in row["bands_diff_db"].items()
            if abs(d) >= 1.5
        ]
        moves = audio._moves(
            tonal,
            row["loudness_diff_lu"] if row is anchor else None,
            row["width_diff_db"],
            row["crest_diff_db"],
        )
        for move in moves if len(rows) > 1 else []:
            about = move["about"]
            alike = about == "loudness" or all(
                _of(other, about) * move["diff"] > 0
                and abs(_of(other, about)) >= (2.0 if about in ("width", "crest") else 1.5)
                and abs(_of(other, about) - move["diff"]) < SAME_DB
                for other in rows
            )
            move["where"] = "every section" if alike else "this section"
        apart = round(row["loudness_diff_lu"] - anchor["loudness_diff_lu"], 1)
        if abs(apart) >= 1.0:
            moves.append(
                {
                    "about": "level",
                    "diff": apart,
                    "do": f"{'lower' if apart > 0 else 'raise'} the {row['section']} by about "
                    f"{abs(apart)} dB against the {anchor['section']} with volume automation, "
                    "not the limiter",
                    "where": "this section",
                }
            )
        row["moves"] = moves


def _contrast(
    quiet: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
    loud: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
) -> dict[str, Any]:
    """What changes from one section to the next in the mix, against the reference. Each side is
    (row, mix values, reference values)."""
    one, two = quiet[0]["section"], loud[0]["section"]
    steps = {
        side: {
            name: round(loud[n][key] - quiet[n][key], 1)
            for name, key in (
                ("loudness_lu", "lufs_i"),
                ("width_db", "side_db"),
                ("top_db", "top_db"),
            )
        }
        for n, side in ((1, "mix"), (2, "reference"))
    }
    mix, ref = steps["mix"], steps["reference"]
    notes = []
    miss = round(mix["loudness_lu"] - ref["loudness_lu"], 1)
    if abs(miss) >= 1.0:
        notes.append(
            f"loudness: from {one} to {two} the reference goes {ref['loudness_lu']:+.1f} LU, the "
            f"mix {mix['loudness_lu']:+.1f}. {'Lower' if miss < 0 else 'Raise'} the {one} by about "
            f"{abs(miss)} dB (its level move)"
        )
    for name, key, least, more, less in (
        (
            "width",
            "width_db",
            2.0,
            "widen pads, doubles and effects",
            "bring pads, doubles and effects closer to the centre",
        ),
        (
            "top end (above 2 kHz)",
            "top_db",
            1.5,
            "open the hats, cymbals and upper parts",
            "thin the hats and upper parts, or low-pass them",
        ),
    ):
        miss = round(mix[key] - ref[key], 1)
        if abs(miss) < least:
            continue
        source = "side_db" if key == "width_db" else key
        off = {n: part[1][source] - part[2][source] for n, part in ((one, quiet), (two, loud))}
        worse = max(off, key=lambda n: abs(off[n]))  # change the section that is further away
        notes.append(
            f"{name}: from {one} to {two} the reference goes {ref[key]:+.1f} dB, the mix "
            f"{mix[key]:+.1f}. In the {worse}, {more if off[worse] < 0 else less}"
        )
    if not notes:
        notes.append(f"the step from {one} to {two} is like the reference's")
    return {"from": one, "to": two, **steps, "notes": notes}


def compare(
    path: str | Path,
    reference: str | Path,
    mix_marks: Marks | None = None,
    reference_marks: Marks | None = None,
) -> dict[str, Any]:
    """`audio.compare` with the same comparison for each section the two tracks share.

    Marks are (seconds, name); a track without them is divided by its sound."""
    out = audio.compare(path, reference)
    mix = _Song(path, mix_marks, "the mix")
    ref = _Song(reference, reference_marks, "the reference")
    shared = {_base(s.name) for s in mix.sections} & {_base(s.name) for s in ref.sections}
    mine, theirs = mix.groups(shared), ref.groups(shared)
    pairs, said = _pairs(mix, ref, mine, theirs)
    top_hz = min(mix.fs, ref.fs) / 2
    parts = []
    for a, b in pairs:
        values = mix.measure(mine[a]), ref.measure(theirs[b])
        if None in values:
            said["notes"].append(f"{a} is silent in one of the tracks and is left out")
            continue
        parts.append((_row(a, *values, top_hz), *values))
    if not parts:
        raise ValueError("the sections the tracks share are silent")
    rows = [row for row, _, _ in parts]
    loudest = max(
        parts, key=lambda p: (kind_of(p[0]["section"]) == "chorus", p[2]["lufs_i"], p[1]["lufs_i"])
    )
    _add_moves(rows, loudest[0])
    out["sections"] = rows
    if len(parts) > 1 and pairs[0][1] != "whole":
        others = [p for p in parts if p is not loudest]
        quiet = min(others, key=lambda p: (kind_of(p[0]["section"]) != "verse", p[2]["lufs_i"]))
        out["contrast"] = _contrast(quiet, loudest)
    out["structure"] = {
        side: [[round(s.start, 1), s.name] for s in song.sections]
        for side, song in (("mix", mix), ("reference", ref))
    }
    if top_hz < 20000:
        said["notes"].append(f"nothing above {top_hz:g} Hz is compared: one file ends there")
    out.update({k: v for k, v in said.items() if v})
    return out


# what a listener can tell apart, and what it is called when it grows and when it shrinks
_STEPS = (
    ("loudness_lu", 1.0, "louder", "quieter", "LU"),
    ("width_db", 2.0, "wider", "narrower", "dB"),
    ("top_db", 1.5, "brighter", "darker", "dB"),
    ("low_db", 2.0, "more low end", "less low end", "dB"),
    ("busy_pct", 25.0, "busier", "calmer", "%"),
)
_LOUDER_ALONE = 3.0  # LU that make a chorus lift without any other change
_LIFT = {
    "loudness_lu": "take 2-3 dB off the section before it",
    "width_db": "bring in wide doubles or open the pads",
    "top_db": "open the hats or add an octave above",
    "low_db": "keep the sub out until it starts",
    "busy_pct": "double the hats or add a layer in sixteenths",
}


def arc(path: str | Path, marks: Marks | None = None) -> dict[str, Any]:
    """Each section measured, and what changes from one to the next: the step into a chorus that
    nobody would hear is named, and so is a section that only repeats an earlier one."""
    from fl_mcp import chop

    song = _Song(path, marks, "the song")
    np, fs = song.np, song.fs
    out = audio.section_arc(path, [(s.start, s.name) for s in song.sections])
    starts = np.array(chop.find_onsets(song.x.mean(axis=1), fs)) / fs

    def heard(s: Section) -> tuple[dict[str, Any] | None, float]:
        """What `measure` says of it, and the sounds that start in it a second."""
        hits = int(((starts >= s.start) & (starts < s.end)).sum())
        return song.measure([s]), round(hits / max(0.5, s.end - s.start), 1)

    def low(got: dict[str, Any]) -> float:
        return 10 * math.log10(sum(10 ** (got["bands_db"][n] / 10) for n in ("sub", "bass")))

    held = []
    for row, s in zip(out["sections"], song.sections, strict=False):
        got, busy = heard(s)
        row["width_db"] = None if got is None else got["side_db"]
        row["hits_per_s"] = busy
        if got is not None:
            held.append((s, got, busy))
    steps, notes = [], []
    for (a, all_a, hits_a), (b, all_b, hits_b) in pairwise(held):
        # a build that empties out in its last bars makes the lift: what counts is the border
        one, busy_a = heard(a._replace(start=max(a.start, a.end - STEP_S)))
        two, busy_b = heard(b._replace(end=min(b.end, b.start + STEP_S)))
        if one is None or two is None:
            one, busy_a, two, busy_b = all_a, hits_a, all_b, hits_b
        moved = {
            "loudness_lu": round(two["lufs_i"] - one["lufs_i"], 1),
            "width_db": round(two["side_db"] - one["side_db"], 1),
            "top_db": round(two["top_db"] - one["top_db"], 1),
            "low_db": round(low(two) - low(one), 1),
            "busy_pct": round(100 * (busy_b - busy_a) / max(1.0, busy_a)),
        }
        told = [
            f"{more if moved[key] > 0 else less} by {abs(moved[key]):g} {unit}"
            for key, least, more, less, unit in _STEPS
            if abs(moved[key]) >= least
        ]
        steps.append({"from": a.name, "to": b.name, "at_s": round(b.start, 1),
                      "changes": told or ["nothing that is heard"]})  # fmt: skip
        up = {key: moved[key] for key, least, *_ in _STEPS if moved[key] >= least}
        lifts = len(up) >= 2 or moved["loudness_lu"] >= _LOUDER_ALONE
        if kind_of(b.name) == "chorus" and kind_of(a.name) != "chorus" and not lifts:
            ways = [_LIFT[key] for key, *_ in _STEPS if key not in up][:3]
            notes.append(
                f"{b.name} at {b.start:.0f} s does not lift off {a.name}: {'; '.join(ways)}"
            )
    for k, (s, got, busy) in enumerate(held):
        for before, was, busy_was in held[:k]:
            apart = max(abs(got["bands_db"][n] - was["bands_db"][n]) for n in _HEARD_BANDS)
            if (
                _base(before.name) == _base(s.name)
                and max(apart, abs(got["lufs_i"] - was["lufs_i"])) < 0.5
                and abs(busy - busy_was) <= 0.1 * max(busy, busy_was)
            ):
                notes.append(
                    f"{s.name} at {s.start:.0f} s sounds the same as {before.name} at "
                    f"{before.start:.0f} s: change one part of it"
                )
                break
    out["steps"] = steps
    if marks is None and len(song.sections) > 1:
        notes.append("the sections were found in the audio and named by their energy: give the "
                     "times, or the .flp with its markers, where that is wrong")  # fmt: skip
    if notes:
        out["notes"] = notes
    return out
