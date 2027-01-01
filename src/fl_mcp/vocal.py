"""A song around a recorded voice: its tempo, its key, chords that carry its notes, room for it.

The voice is read as notes (`hum`). The plan takes its tempo, folded into what the genre plays,
and its key; of the genre's chord progressions the one that holds most of what is sung is used;
the lead part is left out, because that is the voice. In the project the recording is an audio
clip on the beat, with an insert of its own, and the chords get out of its way.
"""

import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from fl_mcp import audio, automix, flp, hum
from fl_mcp.music import theory
from fl_mcp.music.compose import LENGTHS, compose
from fl_mcp.music.genres import CREST, GENRES, peak_shift
from fl_mcp.music.plan import Plan

ROLE = "vocal"
HOOK_BARS = 16  # a voice of up to this many bars is a hook: it comes back in every hook
HOOKS = ("drop", "hook")
ROOM = {"hz": 2600, "db": -2.5, "octaves": 1.6}  # cut in the chords: where words are understood
_EQ = [
    {"hz": 90, "type": "high_pass"},
    {"hz": 320, "db": -2.0, "octaves": 1.0},
    {"hz": 9000, "db": 2.0, "type": "high_shelf"},
]


def read(path: str, bpm: float | None = None) -> dict[str, Any]:
    """The voice as notes in beats, with its tempo, key and the second of beat 0."""
    file = Path(path).expanduser()
    if not file.is_file():
        raise ValueError(f"audio file not found: {file}")
    return _read(str(file), file.stat().st_mtime_ns, bpm)


@lru_cache(maxsize=8)
def _read(path: str, _saved: int, bpm: float | None) -> dict[str, Any]:
    return hum.transcribe(path, grid="off", bpm=bpm)


def tempo_for(genre: str, tempo: float) -> int:
    """The tempo itself, half of it or twice, whichever the genre plays."""
    low, usual, high = GENRES[genre].bpm
    ways = [tempo, 2 * tempo, tempo / 2]
    inside = [t for t in ways if low - 2 <= t <= high + 2]
    return round((inside or sorted(ways, key=lambda t: abs(math.log(t / usual))))[0])


def key_for(genre: str, key: str) -> str:
    """The key, or the one with the same notes when the genre has no chords in its scale."""
    tonic, scale = theory.parse_key(key)
    known = GENRES[genre].progressions
    other = {"major": (9, "minor"), "minor": (3, "major")}.get(scale)
    if scale not in known and other and other[1] in known:
        return theory.key_name((tonic + other[0]) % 12, other[1])
    return key


def downbeat(notes: list[list[float]]) -> int:
    """Which beat of the voice is the first of a bar: long notes start there."""
    weight = [0.0] * 4
    for _, start, beats, *_ in notes:
        if abs(start - round(start)) < 0.2:
            weight[round(start) % 4] += beats
    weight[0] *= 1.15  # in doubt nobody comes in early
    return weight.index(max(weight))


def lead_in(notes: list[list[float]]) -> int:
    """Beats from a bar line to the first note: -1 for a pickup of one beat."""
    first = downbeat(notes)
    return 1 if first == 3 else -first


def carries(plan: Plan, notes: list[list[float]], at: float) -> float:
    """How much of what is sung lies on the chord under it, less what rubs against it, when the
    voice starts at beat `at` of the song."""
    under: dict[int, set[int]] = {}
    for clip in plan.clips:
        for role in ("chords", "pad"):
            part = plan.patterns[clip.pattern].parts.get(role)
            for e in part.events if part else ():
                for beat in range(int(e.t + 1e-6), max(int(e.t) + 1, math.ceil(e.t + e.d - 0.05))):
                    under.setdefault(clip.bar * 4 + beat, set()).add(e.p % 12)
    good = whole = 0.0
    for pitch, start, beats, *_ in notes:
        chord = under.get(int(at + start + 0.25))
        if chord:
            whole += beats
            if pitch % 12 in chord:
                good += beats
            elif (pitch - 1) % 12 in chord:
                good -= beats / 2
    return good / whole if whole else 0.0


def places(plan: Plan, bars: int) -> list[int]:
    """The bars where the voice starts: every hook for a short one, else after the intro."""
    if bars <= HOOK_BARS:
        hooks = [s.bar for s in plan.sections if s.kind in HOOKS and s.bars >= bars]
        if hooks:
            return hooks
    first = plan.sections[0]
    return [first.bars if first.kind == "intro" and len(plan.sections) > 1 else 0]


def _bars(notes: list[list[float]]) -> int:
    last = max(start + beats for _, start, beats, *_ in notes)
    return max(1, math.ceil((last + max(0, lead_in(notes)) - 0.5) / 4))


def write(path: str, genre: str, *, key: str | None = None, bpm: int | None = None,
          length: str = "short", roles: list[str] | None = None, **how: Any) -> Plan:  # fmt: skip
    """A plan in the genre for the voice in `path`."""
    heard = read(path, bpm)
    tempo = bpm or tempo_for(genre, heard["bpm"])
    heard = read(path, tempo)
    notes, bars = heard["notes"], _bars(heard["notes"])
    how |= {
        "key": key_for(genre, key or heard["key"]),
        "bpm": tempo,
        "roles": roles,
        "sung": True,
    }
    sizes = list(LENGTHS)
    for size in sizes[sizes.index(length) :]:
        plan = compose(genre, length=size, **how)
        if places(plan, bars)[0] + bars <= plan.bars:
            break
    how |= {"length": size, "seed": plan.seed}
    at = places(plan, bars)[0] * 4 + lead_in(notes)
    known = GENRES[genre].progressions
    ways = {tuple(p): compose(genre, progression=p, **how) for p in
            known.get(plan.scale, known[GENRES[genre].default_scale])}  # fmt: skip
    return max(ways.values(), key=lambda p: (carries(p, notes, at), p.progression))


def place(
    song: flp.Flp, plan: Plan, path: str, buses: dict[str, int], begins: float = 0.0
) -> dict[str, Any]:
    """Put the recording into the project on the beat, on an insert of its own. The plan `begins`
    at that beat of the project."""
    np, _, _ = audio._libs()
    heard = read(path, plan.bpm)
    notes, bars = heard["notes"], _bars(heard["notes"])
    x, fs = audio.load(path)
    seconds, beat = len(x) / fs, 60 / plan.bpm
    insert, taken = (
        max(song.inserts_in_use() | set(buses.values()), default=0) + 1,
        song._taken_inserts(),
    )
    while insert in taken:
        insert += 1
    song.add_inserts(insert)
    starts = places(plan, bars)
    track = max((c.track for c in plan.clips), default=0) + 1
    for bar in starts:
        # The first note belongs on its beat; what is before it in the file comes before it.
        begin = (begins + bar * 4 + lead_in(notes)) * beat - heard["starts_at_s"]
        cut = max(0.0, -begin)
        song.add_audio_clip(
            str(Path(path).expanduser().resolve()),
            round(max(0.0, begin) / beat * song.ppq),
            max(1, round((seconds - cut) / beat * song.ppq)),
            track,
            name="Vocal",
            insert=insert,
            offset_s=cut,
        )
    peak = 20 * math.log10(float(np.abs(x).max()) + 1e-6)  # a clip plays its file as it is
    goal = automix.levels(plan.genre, sung=True)[ROLE]
    if (crest := audio.crest(x, fs)) is not None:
        goal += peak_shift(crest - CREST[ROLE])
    song.set_insert(
        insert,
        name="Vocal",
        gain_db=max(-30.0, min(5.0, goal - peak)),
        sends={n: flp.fader_position(-15 if k == "Reverb" else -20) for k, n in buses.items()},
    )
    song.set_insert_eq(insert, _EQ)
    out = {
        "at_bar": [round(begins / 4) + b + 1 for b in starts],
        "bars": bars,
        "insert": insert,
        "bpm": plan.bpm,
        "key": plan.key,
        "on_the_chords": round(carries(plan, notes, starts[0] * 4 + lead_in(notes)), 2),
        "tuning_cents": heard["tuning_cents"],
    }
    if starts[0] + bars > plan.bars:
        out["note"] = f"the voice is {bars} bars long and the song ends before it"
    return out
