"""compose(): genre profile + brief -> Plan. Deterministic for a given seed."""

import hashlib
import random
import re
import secrets
from collections.abc import Sequence
from dataclasses import replace

from fl_mcp.music import theory as th
from fl_mcp.music.genres import BASE_MIX, DRUM_ROLES, GENRES, MOODS, ROLE_ORDER, Genre, Sec
from fl_mcp.music.groove import PPQ, STEP, bar_hits, jitter_vel, micro, swing_delay
from fl_mcp.music.plan import Clip, Ev, Mix, Part, Pattern, Plan, Section

GROUPS = (
    ("Drums", DRUM_ROLES),
    ("Bass", ("bass",)),
    ("Harmony", ("chords", "pad")),
    ("Melody", ("lead", "arp")),
    ("FX", ("fx",)),
)
LENGTHS = ("sketch", "short", "full")
ONE_SHOT = 60  # samples play unpitched at C5 (FL's label) = MIDI 60


def fit_sections(g: Genre, length: str | int) -> list[Sec]:
    if isinstance(length, int):
        options = [fit_sections(g, k) for k in LENGTHS]
        return min(options, key=lambda o: abs(sum(s.bars for s in o) - length))
    if length == "full":
        return list(g.sections)
    core = [s for s in g.sections if s.core]
    if length == "short":
        return core
    if length == "sketch":
        return [
            replace(s, bars=max(4, s.bars // (4 if s.kind in ("intro", "outro") else 2)))
            for s in core
        ]
    raise ValueError(f"length must be one of {', '.join(LENGTHS)} or a bar count")


def unit_sizes(bars: int) -> list[int]:
    out = []
    while bars > 0:
        out.append(min(8, bars))
        bars -= out[-1]
    return out


def tidy_mono(events: list[Ev], end: float) -> list[Ev]:
    """Clamp durations so a monophonic line never overlaps itself or runs past `end`."""
    events = sorted(events, key=lambda e: (e.t, e.p))
    for i, e in enumerate(events):
        limit = (events[i + 1].t if i + 1 < len(events) else end) - e.t
        e.d = max(0.05, min(e.d, limit - 0.01))
    return events


def clashes(p: int, pcs: list[int]) -> bool:
    """A semitone or a tritone between a note and a chord it is no part of: the seventh of a
    chord is a semitone from its root."""
    return p % 12 not in pcs and any((p - c) % 12 in (1, 6, 11) for c in pcs)


class Composer:
    def __init__(
        self,
        g: Genre,
        seed: int,
        tonic: int,
        scale: str,
        family: str,
        progression: tuple[str, ...],
        energy: float,
        roles: set[str],
        picks: dict[str, int],
    ) -> None:
        self.g, self.seed, self.tonic, self.scale = g, seed, tonic, scale
        self.family, self.prog, self.energy, self.roles = family, progression, energy, roles
        self.picks = picks
        self.per = g.chords.per
        self.prev_voicing: dict[str, list[int] | None] = {}

    def rng(self, *tag) -> random.Random:
        return random.Random(":".join(map(str, (self.seed, *tag))))

    # ---- harmony

    def chord(self, bar: int) -> tuple[int, tuple[int, ...]]:
        """(root pitch class, interval tuple) for a bar inside a unit."""
        root, iv = th.parse_chord(self.prog[(bar // self.per) % len(self.prog)])
        return (self.tonic + root) % 12, iv

    def chord_pcs(self, bar: int) -> list[int]:
        root, iv = self.chord(bar)
        return [(root + i) % 12 for i in iv]

    # ---- helpers

    def at(self, bar: int, step: float, rng: random.Random, role: str, ticks: int = 0) -> float:
        t = bar * 4 + step * STEP
        if step == int(step):
            t += swing_delay(int(step), self.g.swing)
        return t + (micro(rng, ticks) if ticks else 0.0)

    # ---- drums

    def kick_hits(self, key: str, bar: int, unit_bars: int, dens: float) -> list[tuple[int, int]]:
        rng = self.rng("kick", key, bar)
        variants = self.g.drums.get("kick", ())
        if not variants:
            return []
        main = self.picks.get("drum:kick", 0)
        vi = main
        if bar % 4:
            weights = [3 if i == main else 1 for i in range(len(variants))]
            vi = rng.choices(range(len(variants)), weights)[0]
        hits = bar_hits(variants[vi], rng, dens)
        if bar == unit_bars - 1 and rng.random() < 0.22 and len(hits) > 1:
            hits = [h for h in hits if h[0] < 12]  # drop the last beat before the next phrase
        return hits

    def drums(
        self,
        role: str,
        sec: Sec,
        key: str,
        unit_bars: int,
        u: int,
        dens: float,
        prev_kind: str | None,
        fill: bool = False,
    ) -> list[Ev]:
        variants = self.g.drums[role]
        main = self.picks.get(f"drum:{role}", 0)
        events: list[Ev] = []
        for bar in range(unit_bars):
            rng = self.rng(role, key, bar)
            last = bar == unit_bars - 1
            if role == "kick":
                hits = self.kick_hits(key, bar, unit_bars, dens)
            elif sec.kind == "build" and role == self.build_roll_role(sec):
                hits = self.roll(bar, unit_bars)
            else:
                alt = len(variants) > 1 and (
                    bar % 4 == 3 or (bar % 2 and rng.random() < 0.25 * (u + 1))
                )
                hits = bar_hits(variants[(main + alt) % len(variants)], rng, dens)
                if last and role in ("snare", "clap") and (fill or rng.random() < 0.3 + 0.4 * dens):
                    hits = [h for h in hits if h[0] < 12] + [
                        (s, 60 + 15 * i)
                        for i, s in enumerate((12, 13, 14, 15))
                        if rng.random() < 0.8
                    ]
                if last and role in ("hat", "ohat") and rng.random() < 0.35:
                    hits = [h for h in hits if h[0] < 14]
            for step, vel in hits:
                spread = 6 if role in ("hat", "ohat", "perc") else 3
                events.append(
                    Ev(
                        self.at(bar, step, rng, role, 2 if role in ("hat", "ohat", "perc") else 0),
                        STEP * 0.5,
                        ONE_SHOT,
                        jitter_vel(vel, rng, spread),
                    )
                )
        return events

    def build_roll_role(self, sec: Sec) -> str | None:
        return "snare" if "snare" in sec.roles else ("clap" if "clap" in sec.roles else None)

    @staticmethod
    def roll(bar: int, unit_bars: int) -> list[tuple[int, int]]:
        p = (bar + 1) / unit_bars
        every = 4 if p <= 0.34 else (2 if p <= 0.67 else 1)
        return [(s, int(50 + 75 * (bar * 16 + s) / (unit_bars * 16))) for s in range(0, 16, every)]

    # ---- bass

    def bass(self, sec: Sec, key: str, unit_bars: int, dens: float) -> list[Ev]:
        b, events, prev = self.g.bass, [], None
        for bar in range(unit_bars):
            rng = self.rng("bass", key, bar)
            root_pc, _ = self.chord(bar)
            root = b.lo + (root_pc - b.lo) % 12
            pat = b.patterns[(self.picks.get("bass", 0) + (bar % 4 == 3)) % len(b.patterns)]
            if pat == "follow":
                kicks = self.kick_hits(key, bar, unit_bars, dens)
                steps = sorted({s: v for s, v in kicks}.items())
                extra = [
                    s for s in (6, 10, 14) if s not in dict(steps) and rng.random() < 0.12 * dens
                ]
                steps = sorted(steps + [(s, 90) for s in extra])
            else:
                steps = bar_hits(pat, rng, dens)
            if sec.intensity < 0.6:  # thin out in quiet sections, keep the downbeat
                steps = [h for i, h in enumerate(steps) if i == 0 or rng.random() < 0.7]
            for i, (s, v) in enumerate(steps):
                pitch = root
                if i > 0 and b.pitch == "root_oct" and rng.random() < 0.28 and root + 12 <= b.hi:
                    pitch = root + 12
                elif i > 0 and b.pitch == "root_fifth" and rng.random() < 0.35 and root + 7 <= b.hi:
                    pitch = root + 7
                nxt = steps[i + 1][0] if i + 1 < len(steps) else 16
                d = max(0.1, min(nxt - s, b.max_len) * STEP * 0.94)
                events.append(
                    Ev(
                        self.at(bar, s, rng, "bass"),
                        d,
                        pitch,
                        jitter_vel(v, rng, 3),
                        b.slide and prev is not None and pitch != prev,
                    )
                )
                prev = pitch
        return events

    # ---- chords and pads

    def harmony(self, role: str, spec, key: str, unit_bars: int, dens: float) -> list[Ev]:
        events = []
        sustained = spec.gate >= 16
        for bar in range(unit_bars):
            if sustained and bar % self.per:
                continue
            rng = self.rng(role, key, bar)
            root_pc, iv = self.chord(bar)
            raw = [60 + root_pc + i for i in iv]
            voicing = th.voice_lead(self.prev_voicing.get(role), raw, spec.lo, spec.hi)
            self.prev_voicing[role] = voicing
            pat = spec.patterns[1 if bar % 4 == 3 and len(spec.patterns) > 1 else 0]
            steps = [(0, 100)] if sustained else bar_hits(pat, rng, dens)
            span = 4.0 * (self.per if sustained else 1)
            for i, (s, v) in enumerate(steps):
                gap = (steps[i + 1][0] * STEP if i + 1 < len(steps) else span) - s * STEP
                d = min(spec.gate * STEP, gap) if spec.gate else gap
                for vi, pitch in enumerate(voicing):
                    off = (rng.randint(0, spec.strum) * vi) / PPQ if spec.strum else 0.0
                    start = self.at(bar, s, rng, role) + off
                    room = bar * 4 + (span if sustained else 4.0) - start  # stay inside the chord
                    events.append(
                        Ev(
                            start,
                            max(0.1, min(d * 0.97 - off, room)),
                            pitch,
                            jitter_vel(round(v * 0.82), rng, 4),
                        )
                    )
        for pitch in {e.p for e in events}:  # a stab a little early does not run into the last one
            line = sorted((e for e in events if e.p == pitch), key=lambda e: e.t)
            for e, after in zip(line, line[1:], strict=False):
                e.d = min(e.d, after.t - e.t)
        return events

    def arp(self, key: str, unit_bars: int, dens: float) -> list[Ev]:
        a, events, idx = self.g.arp, [], 0
        for bar in range(unit_bars):
            rng = self.rng("arp", key, bar)
            root_pc, iv = self.chord(bar)
            tones = sorted(
                {
                    p
                    for o in range(-12, 48, 12)
                    for i in iv
                    if a.lo <= (p := 60 + root_pc + i + o) <= a.hi
                }
            )
            seq = {"up": tones, "down": tones[::-1], "updown": tones + tones[-2:0:-1]}.get(a.shape)
            for s, v in bar_hits(a.pattern, rng, dens):
                pitch = rng.choice(tones) if seq is None else seq[idx % len(seq)]
                idx += 1
                events.append(
                    Ev(self.at(bar, s, rng, "arp"), STEP * 0.55, pitch, jitter_vel(v - 10, rng, 4))
                )
        return events

    # ---- melody

    @staticmethod
    def avoid_run(
        pitch: int, hist: list[int], pool: list[int], prefer: list[int] | None = None
    ) -> int:
        """Never repeat a pitch more than twice in a row: step to the nearest other tone."""
        if len(hist) >= 2 and hist[-1] == hist[-2] == pitch:
            options = [p for p in (prefer or pool) if p != pitch] or [p for p in pool if p != pitch]
            return min(options, key=lambda p: abs(p - pitch))
        return pitch

    @staticmethod
    def shifted(
        notes: list[tuple[int, int]], by: int, pool: list[int], tones: list[int], prev: int
    ) -> list[int]:
        """The pitches of notes (step, place in the pool) moved by so many degrees, the ones on
        a beat to the nearest tone of the chord."""
        row = []
        for s, k in notes:
            pitch = pool[max(0, min(len(pool) - 1, k + by))]
            if s % 4 == 0 and pitch % 12 not in tones:
                near = [q for q in pool if q % 12 in tones] or [pitch]
                pitch = min(near, key=lambda q: abs(q - pitch) + 3 * (q == prev))
            row.append(pitch)
            prev = pitch
        return row

    def again(
        self, phrase: list[tuple[int, int, int, int]], later: int, pool: list[int], before: int
    ) -> list[tuple[int, int, int, int]]:
        """The phrase once more `later` bars on: the same rhythm and shape, moved in the scale as
        far as its chords have moved, or nearly, where that would leap. `before` is the note it
        follows."""
        degrees = list(dict.fromkeys(p % 12 for p in pool))

        def degree(pc: int) -> int:
            near = min(degrees, key=lambda d: min((d - pc) % 12, (pc - d) % 12))
            return degrees.index(near)

        size, last, out = len(degrees), before, []
        for bar in sorted({row[0] for row in phrase}):
            here = [row for row in phrase if row[0] == bar]
            notes = [(s, pool.index(p)) for _, s, p, _ in here]
            low, high = min(k for _, k in notes), max(k for _, k in notes)
            moved = (degree(self.chord(bar + later)[0]) - degree(self.chord(bar)[0])) % size
            tones = self.chord_pcs(bar + later)
            best = []
            for by in range(-size, size + 1):
                row = self.shifted(notes, by, pool, tones, last)
                off = min((by - moved) % size, (moved - by) % size)
                steps = zip([last, *row], row, strict=False)
                leaps = sum(max(0, abs(q - p) - 7) for p, q in steps)
                beyond = max(0, -low - by) + max(0, high + by - len(pool) + 1)
                best.append((off + 4 * leaps + 3 * beyond + 0.1 * abs(by), by, row))
            row = min(best)[2]
            out += [(bar + later, s, p, v) for (_, s, _, v), p in zip(here, row, strict=True)]
            last = row[-1]
        return out

    def settle(
        self, phrase: list[tuple[int, int, int, int]], pool: list[int], end: float, before: int
    ) -> None:
        """A note on a beat that clashes with its chord and is held a beat or more moves to the
        nearest tone that does not, on the side the line was going. After a leap of more than a
        fifth the line turns back by step where that clashes with nothing; the last note stays."""
        for i, (bar, s, p, v) in enumerate(phrase):
            onset = bar * 4 + s * STEP
            held = phrase[i + 1][0] * 4 + phrase[i + 1][1] * STEP if i + 1 < len(phrase) else end
            pcs = self.chord_pcs(bar)
            if s % 4 == 0 and held - onset >= 1.0 and clashes(p, pcs):
                way = p - (phrase[i - 1][2] if i else before)
                left = phrase[i - 1][2] if i else before
                right = phrase[i + 1][2] if i + 1 < len(phrase) else left
                options = [q for q in pool if 0 < abs(q - p) <= 7 and not clashes(q, pcs)]
                options = [q for q in options if abs(q - left) <= 5] or options
                if options:
                    best = min(
                        options,
                        key=lambda q: (
                            abs(q - p),
                            max(abs(q - left), abs(q - right)),
                            (q - p) * way < 0,
                        ),
                    )
                    phrase[i] = (bar, s, best, v)
        for i in range(1, len(phrase) - 2):
            a, b, c = phrase[i - 1][2], phrase[i][2], phrase[i + 1][2]
            if abs(b - a) > 7 and abs(c - b) > 2:
                bar, s, _, v = phrase[i + 1]
                back = [
                    q
                    for q in pool
                    if 0 < abs(q - b) <= 2
                    and (q - b) * (a - b) > 0
                    and not (s % 4 == 0 and clashes(q, self.chord_pcs(bar)))
                ]
                if back:
                    phrase[i + 1] = (bar, s, min(back, key=lambda q: abs(q - b)), v)

    def lead(self, sec: Sec, key: str, unit_bars: int, occurrence: int, dens: float) -> list[Ev]:
        spec, events = self.g.lead, []
        pool = th.scale_pitches(self.tonic, self.scale, spec.lo, spec.hi)
        prev = before = pool[len(pool) // 2]
        hist = []
        theme = {"hook": "h", "drop": "h", "verse": "v", "bridge": "b"}.get(sec.kind, "i")
        motifs: dict[int, list[tuple[int, int, int, int]]] = {}
        for ph in range(0, unit_bars, 2):
            base = self.rng("lead", theme, ph % 8)  # same theme every time this kind returns
            var = self.rng("leadvar", key, ph, occurrence)  # but varied by occurrence
            opening = spec.cells[(self.picks.get("lead", 0) + ph // 2) % len(spec.cells)]
            cells = [opening, base.choice(spec.cells)]
            # a hook is one idea: two bars, their answer on the next chords, both again, an end
            nth = ph // 2 % 4 if theme == "h" else 0
            first = motifs.get(ph - {1: 2, 2: 4, 3: 4}.get(nth, 0), [])
            phrase = self.again(first, 2 if nth == 1 else 4, pool, before) if nth and first else []
            motifs[ph] = phrase
            for i, (bar, s, pitch, v) in enumerate(phrase):
                if nth == 3 and var.random() < 0.25 * min(1, occurrence):
                    pitch = var.choice([q for q in pool if abs(q - pitch) <= 2])
                    phrase[i] = (bar, s, pitch, v)
                hist.append(pitch)
                prev = pitch
            for bi in range(0 if phrase else min(2, unit_bars - ph)):
                bar = ph + bi
                tones = set(self.chord_pcs(bar))
                for s, v in bar_hits(cells[bi], base, 1.0):
                    strong = s % 4 == 0
                    cands = ([p for p in pool if p % 12 in tones] if strong else pool) or pool
                    reach = 5 if strong else 4
                    near = [p for p in cands if 0 < abs(p - prev) <= reach]
                    near = near or sorted(cands, key=lambda p: abs(p - prev))[:3]
                    weights = [3 if abs(p - prev) <= 2 else 1 for p in near]
                    pitch = base.choices(near, weights)[0]
                    if var.random() < 0.25 * min(1, occurrence):  # return visits vary the line
                        pitch = var.choice([q for q in pool if abs(q - pitch) <= 2] or [pitch])
                    pitch = self.avoid_run(pitch, hist, pool)
                    hist.append(pitch)
                    phrase.append((bar, s, pitch, v))
                    prev = pitch
            if phrase:  # cadence: land the last note of the phrase on a chord tone
                bar, s, _, v = phrase[-1]
                end = [p for p in pool if p % 12 in self.chord_pcs(bar)] or pool
                if nth == 3:  # the end of the idea comes to rest on the root
                    root = self.chord(bar)[0]
                    near = phrase[-2][2] if len(phrase) > 1 else prev
                    end = [p for p in end if p % 12 == root and abs(p - near) <= 7] or end
                final = self.avoid_run(min(end, key=lambda p: abs(p - prev)), hist[:-1], pool, end)
                hist[-1] = final
                phrase[-1] = (bar, s, final, v)
            if sec.intensity < 0.6:
                phrase = phrase[::2]
            phrase = list(phrase)
            self.settle(phrase, pool, (ph + 2) * 4.0, before)
            if phrase:
                before = phrase[-1][2]
            for i, (bar, s, pitch, v) in enumerate(phrase):
                nxt = (
                    (phrase[i + 1][0] * 4 + phrase[i + 1][1] * STEP)
                    if i + 1 < len(phrase)
                    else (ph + 2) * 4
                )
                d = max(0.2, min(nxt - (bar * 4 + s * STEP), 2.0) * 0.92)
                t = self.at(bar, s, var, "lead", 2)
                if spec.ornament and d >= 0.5 and t >= 0.2 and var.random() < 0.25:
                    lower = [p for p in pool if p < pitch]
                    if lower:
                        events.append(Ev(t - 0.125, 0.125, lower[-1], max(1, v - 25)))
                events.append(Ev(t, d, pitch, jitter_vel(round(v * 0.9), var, 5)))
        return events

    # ---- transitions

    def fx(
        self, sec: Sec, unit_index: int, units: int, unit_bars: int, prev_kind: str | None
    ) -> list[Ev]:
        out = []
        if sec.kind == "build" and unit_index == units - 1:
            n = min(unit_bars, 4)
            out.append(Ev((unit_bars - n) * 4.0, n * 4.0, ONE_SHOT, 90))  # riser
        if sec.kind in ("drop", "hook") and unit_index == 0 and prev_kind in ("build", "break"):
            out.append(Ev(0.0, 2.0, ONE_SHOT, 120))  # impact
        if sec.kind == "break" and unit_index == 0 and prev_kind in ("drop", "hook"):
            out.append(Ev(0.0, 4.0, ONE_SHOT, 80))  # downlifter
        return out


def song_picks(g: Genre, seed: int, family: str) -> dict[str, int]:
    """The grooves a seed plays: a progression, one variant per drum role, a bass pattern and
    the opening lead cell. The seed is counted in mixed radix over them, so neighbouring seeds
    differ in the first choice that has more than one option."""
    radix = [("prog", len(g.progressions[family]))]
    radix += [(f"drum:{r}", len(v)) for r, v in sorted(g.drums.items()) if len(v) > 1]
    radix += [("bass", len(g.bass.patterns)), ("lead", len(g.lead.cells))]
    picks, n = {}, seed
    for name, count in radix:
        picks[name] = n % count
        n //= count
    return picks


def pick_key(
    rng: random.Random, key: str | None, g: Genre, mood: str | None
) -> tuple[int, str, str, list[str]]:
    notes: list[str] = []
    if key:
        tonic, scale = th.parse_key(key)
        if mood and re.fullmatch(r"\s*[A-Ga-g][#b♯♭]?\s*", key):  # a tonic without a scale
            scale = g.mood_scale[mood]
    else:
        tonic = th.pc_of(rng.choice(("C", "D", "E", "F", "G", "A", "A", "Bb", "F#", "C#")))
        scale = g.mood_scale[mood] if mood else g.default_scale
    family = scale
    if scale not in g.progressions:
        family = g.default_scale
        notes.append(f"{g.name} has no '{scale}' progressions; using {family} harmony")
        scale = family
    return tonic, scale, family, notes


def build_mix(g: Genre) -> dict[str, Mix]:
    out = {}
    for role in ROLE_ORDER:
        peak, pan, rev, dly, sc, hpf, eq = BASE_MIX[role]
        mix = Mix(role, peak, pan, [list(e) for e in eq], hpf, rev, dly, sc, g.sounds.get(role, ""))
        for k, v in g.mix_over.get(role, {}).items():
            setattr(mix, k, v)
        out[role] = mix
    return out


def compose(
    genre: str,
    *,
    key: str | None = None,
    bpm: int | None = None,
    length: str | int = "short",
    mood: str | None = None,
    energy: float = 0.75,
    seed: int | None = None,
    roles: list[str] | None = None,
    progression: Sequence[str] | None = None,
    sung: bool = False,
) -> Plan:
    """`progression` instead of one that the seed picks; `sung`: a voice takes the place of the
    lead, over chords."""
    if genre not in GENRES:
        raise ValueError(f"unknown genre '{genre}'; use one of {', '.join(GENRES)}")
    if mood is not None and mood not in MOODS:
        raise ValueError(f"mood must be one of {', '.join(MOODS)}")
    if not 0.0 <= energy <= 1.0:
        raise ValueError("energy must be between 0 and 1")
    if seed is not None and not 0 <= seed < 2**64:
        raise ValueError("seed must be a whole number from 0 to 18446744073709551615")
    g = GENRES[genre]
    if seed is None:
        seed = secrets.randbelow(2**31)
    rng = random.Random(f"{seed}:{genre}")
    tonic, scale, family, notes = pick_key(rng, key, g, mood)
    bpm = bpm or g.bpm[1]
    if not 40 <= bpm <= 220:
        raise ValueError("bpm must be between 40 and 220")
    if not g.bpm[0] <= bpm <= g.bpm[2]:
        notes.append(f"{bpm} BPM is outside the usual {g.bpm[0]}-{g.bpm[2]} for {g.name}")
    picks = song_picks(g, seed, family)
    progression = tuple(progression or g.progressions[family][picks["prog"]])
    allowed = set(roles) if roles else set(ROLE_ORDER)
    unknown = allowed - set(ROLE_ORDER)
    if unknown:
        raise ValueError(f"unknown roles {sorted(unknown)}; use {', '.join(ROLE_ORDER)}")
    cp = Composer(g, seed, tonic, scale, family, progression, energy, allowed, picks)

    sections: list[Section] = []
    patterns: list[Pattern] = []
    clips: list[Clip] = []
    seen: dict[str, int] = {}
    cache: dict[str, int] = {}
    bar = 0
    prev_kind: str | None = None
    occurrences: dict[str, int] = {}
    song = fit_sections(g, length)
    for si, sec in enumerate(song):
        if sung:
            sec = replace(sec, roles=tuple("chords" if r == "lead" else r for r in sec.roles))
        active = [r for r in ROLE_ORDER if r in sec.roles and r in allowed]
        occ = occurrences[sec.kind] = occurrences.get(sec.kind, -1) + 1
        sections.append(Section(sec.name, sec.kind, bar, sec.bars, sec.intensity, active))
        dens = max(0.2, min(1.5, sec.intensity * (0.5 + energy)))
        sizes = unit_sizes(sec.bars)
        offset = 0
        for ui, ubars in enumerate(sizes):
            letter = "ABCDEFGH"[ui % 8]
            key_ = f"{sec.name}:{letter}:{occ}"
            for track, (gname, group) in enumerate(GROUPS, start=1):
                parts: dict[str, Part] = {}
                for role in group:
                    if role not in active and not (role == "fx" and "fx" in allowed):
                        continue
                    if role in DRUM_ROLES and role in g.drums:
                        last_unit = ui == len(sizes) - 1 and si < len(song) - 1
                        ev = cp.drums(
                            role, sec, key_, ubars, ui + 2 * occ, dens, prev_kind, last_unit
                        )
                    elif role == "bass":
                        ev = tidy_mono(cp.bass(sec, key_, ubars, dens), ubars * 4.0)
                    elif role == "chords":
                        ev = cp.harmony("chords", g.chords, key_, ubars, dens)
                    elif role == "pad":
                        ev = cp.harmony("pad", g.pad, key_, ubars, dens)
                    elif role == "arp":
                        ev = cp.arp(key_, ubars, dens)
                    elif role == "lead":
                        ev = tidy_mono(cp.lead(sec, key_, ubars, occ, dens), ubars * 4.0)
                    elif role == "fx":
                        ev = cp.fx(sec, ui, len(sizes), ubars, prev_kind)
                    else:
                        continue
                    if role in ("kick", "bass") and sec.kind == "build" and ui == len(sizes) - 1:
                        # the low end leaves before the drop, so that its return is heard
                        out_at = (ubars - min(2, ubars // 2)) * 4.0
                        ev = [e for e in ev if e.t < out_at - 0.05]
                        for e in ev:
                            e.d = min(e.d, max(0.05, out_at - e.t))
                    if ev:
                        parts[role] = Part(
                            role,
                            role in DRUM_ROLES or role == "fx",
                            sorted(ev, key=lambda e: (e.t, e.p)),
                        )
                if not parts:
                    continue
                sig = hashlib.sha1(
                    repr(
                        (
                            ubars,
                            [
                                (r, [(e.t, e.d, e.p, e.v, e.slide) for e in p.events])
                                for r, p in parts.items()
                            ],
                        )
                    ).encode()
                ).hexdigest()
                if sig not in cache:
                    seen[f"{sec.name} {letter} - {gname}"] = len(patterns)
                    cache[sig] = len(patterns)
                    patterns.append(Pattern(f"{sec.name} {letter} - {gname}", ubars, parts))
                clips.append(Clip(cache[sig], bar + offset, ubars, track))
            offset += ubars
        bar += sec.bars
        prev_kind = sec.kind

    used = {r for p in patterns for r in p.parts}
    return Plan(
        id=f"{genre}-{seed:x}",
        genre=genre,
        seed=seed,
        bpm=bpm,
        swing=g.swing,
        key=th.key_name(tonic, scale),
        tonic=tonic,
        scale=scale,
        progression=list(progression),
        roles=[r for r in ROLE_ORDER if r in used],
        sections=sections,
        patterns=patterns,
        clips=clips,
        mix=build_mix(g),
        master={"lufs": g.lufs, "ceiling_db": -1.0},
        notes=notes,
    )
