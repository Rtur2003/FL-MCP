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
        self._unit_bass: dict[str, list[Ev]] = {}
        self._first_lead_hook_sec: tuple[str, int] | None = None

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

    @staticmethod
    def _bass_at(bass_evs: Sequence[Ev], t: float, tol: float = 0.08) -> int | None:
        """Pitch of a bass note actively sounding at `t` within boundary tolerance `tol`."""
        if not bass_evs:
            return None
        chosen: int | None = None
        chosen_start = -1e9
        for e in bass_evs:
            if e.t - tol > t:
                break
            if e.t - tol <= t <= e.t + max(0.0, e.d) + tol and e.t >= chosen_start:
                chosen_start = e.t
                chosen = e.p
        return chosen

    @staticmethod
    def _bass_support_at(bass_evs: Sequence[Ev], t: float, tol: float = 0.08) -> int | None:
        """Active sounding bass at `t`, or latest same-bar bass onset when bass is staccato."""
        active = Composer._bass_at(bass_evs, t, tol)
        if active is not None:
            return active
        if not bass_evs:
            return None
        bar = int((t + 0.03) // 4)
        chosen: int | None = None
        for e in bass_evs:
            if e.t <= t + tol:
                if int((e.t + 0.03) // 4) == bar:
                    chosen = e.p
            else:
                break
        return chosen

    @staticmethod
    def _motion_cost(
        p0: int,
        p1: int,
        b0: int | None,
        b1: int | None,
        *,
        weight: float = 1.0,
        par_run: int = 0,
    ) -> float:
        """Counterpoint cost of a lead transition against bass.

        Normal parallel thirds/sixths and short (1-2 step) similar motion carry zero penalty,
        and contrary/oblique motion carries no generic reward that overrides melodic shape.
        Only parallel unisons/octaves/fifths, direct leaps into fifths/octaves, and long
        contiguous same-direction runs (>=3 consecutive parallel steps) are penalized.
        """
        if b0 is None or b1 is None or b0 == b1:
            return 0.0
        dl = p1 - p0
        db = b1 - b0
        if dl == 0 or dl * db < 0:
            return 0.0
        iv0 = (p0 - b0) % 12
        iv1 = (p1 - b1) % 12
        cost = 0.0
        if iv0 == iv1 and iv1 in (0, 7):
            cost += 8.0 * weight
        elif iv1 in (0, 7) and abs(dl) > 2:
            cost += 3.0 * weight
        if par_run >= 2:
            cost += 5.0 * weight
        return cost

    def _next_par_run(
        self, bass_evs: Sequence[Ev], t0: float, t1: float, p0: int, p1: int, par_run: int
    ) -> int:
        """Update contiguous same-phrase active-bass parallel run length."""
        if not bass_evs or t0 < 0 or (t1 - t0) > 4.0:
            return 0
        if int((t0 + 0.03) // 8.0) != int((t1 + 0.03) // 8.0):
            return 0
        b0, b1 = self._bass_at(bass_evs, t0), self._bass_at(bass_evs, t1)
        if b0 is None or b1 is None or b0 == b1 or p0 == p1:
            return 0
        return par_run + 1 if (p1 - p0) * (b1 - b0) > 0 else 0

    def _step_bass_cost(
        self,
        bass_evs: Sequence[Ev],
        t0: float,
        t1: float,
        p0: int,
        p1: int,
        par_run: int = 0,
    ) -> float:
        """Full counterpoint cost when bass actively sounds at both onsets; gentler harmonic
        support cost when bass is staccato between onsets."""
        if not bass_evs or t0 < 0:
            return 0.0
        b0, b1 = self._bass_at(bass_evs, t0), self._bass_at(bass_evs, t1)
        if b0 is not None and b1 is not None:
            return self._motion_cost(p0, p1, b0, b1, weight=1.0, par_run=par_run)
        s0, s1 = self._bass_support_at(bass_evs, t0), self._bass_support_at(bass_evs, t1)
        if s0 is not None and s1 is not None:
            return self._motion_cost(p0, p1, s0, s1, weight=0.45, par_run=par_run)
        return 0.0

    @staticmethod
    def _breath_trim(hits: list[tuple[int, int]], max_step: int) -> list[tuple[int, int]]:
        """Drop bar-2 tail hits inside the phrase-end breath window while keeping >= 1 hit."""
        kept = [h for h in hits if h[0] <= max_step]
        return kept or hits[:1]

    def again(
        self,
        phrase: list[tuple[int, int, int, int]],
        later: int,
        pool: list[int],
        before: int,
        bass_evs: Sequence[Ev] = (),
        before_t: float = -1.0,
    ) -> list[tuple[int, int, int, int]]:
        """The phrase once more `later` bars on: the same rhythm and shape, transposed to follow
        harmony smoothly while favoring contrary/oblique motion against the bass line."""
        degrees = list(dict.fromkeys(p % 12 for p in pool))

        def degree(pc: int) -> int:
            near = min(degrees, key=lambda d: min((d - pc) % 12, (pc - d) % 12))
            return degrees.index(near)

        size, last, last_t, out = len(degrees), before, before_t, []
        for bar in sorted({row[0] for row in phrase}):
            here = [row for row in phrase if row[0] == bar]
            notes = [(s, pool.index(p)) for _, s, p, _ in here]
            low, high = min(k for _, k in notes), max(k for _, k in notes)
            moved = (degree(self.chord(bar + later)[0]) - degree(self.chord(bar)[0])) % size
            tones = self.chord_pcs(bar + later)
            times = [(bar + later) * 4 + s * STEP for s, _ in notes]
            best = []
            for by in range(-size, size + 1):
                row = self.shifted(notes, by, pool, tones, last)
                off = min((by - moved) % size, (moved - by) % size)
                steps = zip([last, *row], row, strict=False)
                leaps = sum(max(0, abs(q - p) - 7) for p, q in steps)
                beyond = max(0, -low - by) + max(0, high + by - len(pool) + 1)
                par_cost = 0.0
                run = 0
                for p, q, tp, tq in zip([last, *row], row, [last_t, *times], times, strict=False):
                    par_cost += self._step_bass_cost(bass_evs, tp, tq, p, q, run)
                    run = self._next_par_run(bass_evs, tp, tq, p, q, run)
                best.append(
                    (0.75 * off + 12.0 * leaps + 3.0 * beyond + 0.1 * abs(by) + par_cost, by, row)
                )
            row = min(best)[2]
            out += [(bar + later, s, p, v) for (_, s, _, v), p in zip(here, row, strict=True)]
            last = row[-1]
            last_t = times[-1]
        return out

    def _contrary_nudge(
        self,
        phrase: list[tuple[int, int, int, int]],
        pool: list[int],
        bass_evs: Sequence[Ev],
        before: int,
        before_t: float,
        *,
        protect_head: int = 0,
        lock_last: bool = False,
    ) -> None:
        """Adjust eligible notes by 1-2 scale steps only for parallel fifths/octaves, direct
        leaps into fifths/octaves, or long (>=3 step) contiguous parallel runs."""
        if not bass_evs or not phrase:
            return
        last_idx = len(phrase) - (1 if lock_last else 0)
        head_budget = max(1, len(phrase) // 3)
        head_used = 0
        par_run = 0
        for i in range(last_idx):
            bar, s, p, v = phrase[i]
            t = bar * 4 + s * STEP
            p_prev = phrase[i - 1][2] if i > 0 else before
            t_prev = (phrase[i - 1][0] * 4 + phrase[i - 1][1] * STEP) if i > 0 else before_t
            p_next = phrase[i + 1][2] if i + 1 < len(phrase) else None
            t_next = (
                (phrase[i + 1][0] * 4 + phrase[i + 1][1] * STEP) if i + 1 < len(phrase) else -1.0
            )
            cur_in_cost = (
                self._step_bass_cost(bass_evs, t_prev, t, p_prev, p, par_run)
                if t_prev >= 0
                else 0.0
            )
            cur_next_run = (
                self._next_par_run(bass_evs, t_prev, t, p_prev, p, par_run) if t_prev >= 0 else 0
            )
            cur_out_cost = (
                self._step_bass_cost(bass_evs, t, t_next, p, p_next, cur_next_run)
                if (p_next is not None and lock_last and i == last_idx - 1)
                else 0.0
            )
            if cur_in_cost <= 0 and cur_out_cost <= 0:
                par_run = cur_next_run
                continue
            in_head = i < protect_head
            severe = max(cur_in_cost, cur_out_cost) >= 6.0
            if in_head and not severe and head_used >= head_budget:
                par_run = cur_next_run
                continue
            pcs = self.chord_pcs(bar)
            cands = []
            for q in pool:
                if q == p or abs(q - p) > 5:
                    continue
                if t_prev >= 0 and abs(q - p_prev) > 7:
                    continue
                if p_next is not None and abs(p_next - q) > 7:
                    continue
                if s % 4 == 0 and (q % 12 not in pcs or clashes(q, pcs)):
                    continue
                if i >= 2 and phrase[i - 1][2] == phrase[i - 2][2] == q:
                    continue
                q_run = (
                    self._next_par_run(bass_evs, t_prev, t, p_prev, q, par_run)
                    if t_prev >= 0
                    else 0
                )
                cost = (
                    self._step_bass_cost(bass_evs, t_prev, t, p_prev, q, par_run)
                    if t_prev >= 0
                    else 0.0
                )
                if p_next is not None:
                    cost += self._step_bass_cost(bass_evs, t, t_next, q, p_next, q_run)
                cands.append((cost, abs(q - p), q))
            if cands:
                best_cost, _, best_q = min(cands)
                cur_cost = cur_in_cost + (
                    self._step_bass_cost(bass_evs, t, t_next, p, p_next, cur_next_run)
                    if p_next is not None
                    else 0.0
                )
                if best_cost < cur_cost - 0.5:
                    phrase[i] = (bar, s, best_q, v)
                    p = best_q
                    if in_head:
                        head_used += 1
            par_run = (
                self._next_par_run(bass_evs, t_prev, t, p_prev, p, par_run) if t_prev >= 0 else 0
            )

    def _shape_answer_tail(
        self,
        phrase: list[tuple[int, int, int, int]],
        question: list[tuple[int, int, int, int]],
        pool: list[int],
        nth: int,
        theme: str,
        style: str,
        bass_evs: Sequence[Ev],
        before: int,
        before_t: float,
    ) -> None:
        """Shape consequent phrases (nth 1, 3) with an answer turn beyond pure transposition."""
        if len(phrase) < 2:
            return
        q_contour = [
            (1 if b[2] > a[2] else (-1 if b[2] < a[2] else 0))
            for a, b in zip(question, question[1:], strict=False)
        ]
        bar, s, _, v = phrase[-1]
        prev_p = phrase[-2][2]
        prev_t = phrase[-2][0] * 4 + phrase[-2][1] * STEP
        last_t = bar * 4 + s * STEP
        pcs = self.chord_pcs(bar)
        chord_tones = [p for p in pool if p % 12 in pcs] or pool
        root = self.chord(bar)[0]

        # Closing answer of a hook always resolves to root (or fifth if root is > 7 st away)
        if nth == 3 and (theme == "h" or style in ("vocal", "makam", "club")):
            roots = [p for p in chord_tones if p % 12 == root and abs(p - prev_p) <= 7]
            if not roots:
                fifth = (root + 7) % 12
                roots = [p for p in chord_tones if p % 12 in (root, fifth) and abs(p - prev_p) <= 7]
            end_pool = roots or [p for p in chord_tones if abs(p - prev_p) <= 7] or chord_tones
        else:
            end_pool = [p for p in chord_tones if abs(p - prev_p) <= 7] or chord_tones

        q_last_dir = q_contour[-1] if q_contour else 0

        # Prefer answering in a different final contour direction + contrary to bass
        def score_end(cand: int) -> tuple[float, float]:
            d_last = 1 if cand > prev_p else (-1 if cand < prev_p else 0)
            same_dir_pen = (
                3.0
                if (q_last_dir != 0 and d_last == q_last_dir)
                else (1.5 if d_last == q_last_dir else 0.0)
            )
            if style == "makam" and nth == 3 and cand >= prev_p:
                same_dir_pen += 1.5  # makam karar prefers descending arrival where available
            m_cost = self._step_bass_cost(bass_evs, prev_t, last_t, prev_p, cand)
            run_pen = 4.0 if (len(phrase) >= 3 and phrase[-2][2] == phrase[-3][2] == cand) else 0.0
            return (same_dir_pen + m_cost + run_pen + 0.25 * abs(cand - prev_p), abs(cand - prev_p))

        final = min(end_pool, key=score_end)
        phrase[-1] = (bar, s, final, v)

        # If answer contour still matches question contour identically, inflect the penultimate note
        a_contour = [
            (1 if b[2] > a[2] else (-1 if b[2] < a[2] else 0))
            for a, b in zip(phrase, phrase[1:], strict=False)
        ]
        if q_contour and a_contour == q_contour and len(phrase) >= 3:
            pbar, ps, pp, pv = phrase[-2]
            left_p = phrase[-3][2]
            ppcs = self.chord_pcs(pbar)
            pt = pbar * 4 + ps * STEP
            lt = phrase[-3][0] * 4 + phrase[-3][1] * STEP
            alts = []
            for q in pool:
                if q == pp or abs(q - pp) > 5 or abs(q - left_p) > 7 or abs(final - q) > 7:
                    continue
                if ps % 4 == 0 and (q % 12 not in ppcs or clashes(q, ppcs)):
                    continue
                d1 = 1 if q > left_p else (-1 if q < left_p else 0)
                d2 = 1 if final > q else (-1 if final < q else 0)
                if d1 == q_contour[-2] and d2 == q_contour[-1]:
                    continue
                mc = self._step_bass_cost(bass_evs, lt, pt, left_p, q) + self._step_bass_cost(
                    bass_evs, pt, last_t, q, final
                )
                alts.append((mc + 0.3 * abs(q - pp), q))
            if alts:
                phrase[-2] = (pbar, ps, min(alts)[1], pv)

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
        bass_evs = self._unit_bass.get(key, ())
        prev = before = pool[len(pool) // 2]
        before_t = -1.0
        hist: list[int] = []
        theme = {"hook": "h", "drop": "h", "verse": "v", "bridge": "b"}.get(sec.kind, "i")
        if theme == "h" and self._first_lead_hook_sec is None:
            self._first_lead_hook_sec = (sec.name, occurrence)
        is_exact_hook_return = theme == "h" and (
            occurrence == 0 or self._first_lead_hook_sec == (sec.name, occurrence)
        )
        motifs: dict[int, list[tuple[int, int, int, int]]] = {}
        p0_emitted: list[Ev] = []
        extra_ans_breath = 0.25 if spec.style != "sequenced" else 0.0
        max_end_step = max(4, int((4.0 - (spec.breath + extra_ans_breath) - 0.28) / STEP))

        for ph in range(0, unit_bars, 2):
            base = self.rng("lead", theme, ph % 8)  # same theme every time this kind returns
            var = self.rng("leadvar", key, ph, occurrence)  # but varied by occurrence
            opening = spec.cells[(self.picks.get("lead", 0) + ph // 2) % len(spec.cells)]
            cells = [opening, base.choice(spec.cells)]
            # Four-phrase parallel period (A -> A' answer -> A return -> A'' close) for hooks and
            # multi-phrase sections; 4-bar units form a 2-bar question + 2-bar answer.
            nth = ph // 2 % 4

            # Exact third-phrase return (P2 == P0 + 16.0 beats) on eligible hook/drop units whose
            # bars 5-6 chords match bars 1-2 chords: reproduce P0's final emitted events verbatim.
            if (
                is_exact_hook_return
                and nth == 2
                and p0_emitted
                and self.chord(ph) == self.chord(0)
                and self.chord(ph + 1) == self.chord(1)
            ):
                p2_copy = [Ev(e.t + 16.0, e.d, e.p, e.v, e.slide) for e in p0_emitted]
                events.extend(p2_copy)
                p0_rows = motifs.get(ph - 4, [])
                motifs[ph] = [(bar + 4, s, p, v) for bar, s, p, v in p0_rows]
                for _, _, p, _ in motifs[ph]:
                    hist.append(p)
                    prev = p
                if motifs[ph]:
                    before = motifs[ph][-1][2]
                    before_t = motifs[ph][-1][0] * 4 + motifs[ph][-1][1] * STEP
                continue

            first = motifs.get(ph - {1: 2, 2: 4, 3: 4}.get(nth, 0), [])
            phrase = (
                self.again(first, 2 if nth == 1 else 4, pool, before, bass_evs, before_t)
                if nth and first
                else []
            )
            if phrase:
                for i, (bar, s, pitch, v) in enumerate(phrase):
                    if nth == 3 and var.random() < 0.25 * min(1, occurrence):
                        cands = [q for q in pool if abs(q - pitch) <= 2]
                        if cands:
                            pitch = var.choice(cands)
                    if len(hist) >= 2 and hist[-1] == hist[-2] == pitch:
                        pcs = self.chord_pcs(bar)
                        prefer = [q for q in pool if q % 12 in pcs and not clashes(q, pcs)]
                        pitch = self.avoid_run(pitch, hist, pool, prefer if s % 4 == 0 else None)
                    phrase[i] = (bar, s, pitch, v)
                    hist.append(pitch)
                    prev = pitch
            else:
                prev_t = before_t
                par_run = 0
                for bi in range(min(2, unit_bars - ph)):
                    bar = ph + bi
                    tones = set(self.chord_pcs(bar))
                    hits = bar_hits(cells[bi], base, 1.0)
                    if bi == 1:
                        hits = self._breath_trim(hits, max_end_step)
                    for s, v in hits:
                        t_now = bar * 4 + s * STEP
                        strong = s % 4 == 0
                        cands = ([p for p in pool if p % 12 in tones] if strong else pool) or pool
                        reach = 5 if strong else 4
                        near = [p for p in cands if 0 < abs(p - prev) <= reach]
                        near = near or sorted(cands, key=lambda p: abs(p - prev))[:3]
                        weights = []
                        is_unit_start = ph == 0 and not phrase and theme == "h" and unit_bars >= 8
                        b_start = self._bass_at(bass_evs, t_now) if is_unit_start else None
                        wrap_moves = (
                            is_unit_start
                            and b_start is not None
                            and self.chord(unit_bars - 1)[0] != self.chord(0)[0]
                        )
                        has_non_root = wrap_moves and any((p - b_start) % 12 != 0 for p in near)
                        for p in near:
                            w = 3.0 if abs(p - prev) <= 2 else 1.0
                            mc = self._step_bass_cost(bass_evs, prev_t, t_now, prev, p, par_run)
                            if mc >= 5.0:
                                w *= 0.05
                            elif mc > 0.0:
                                w *= 0.35
                            if has_non_root and (p - b_start) % 12 == 0:
                                w *= 0.15
                            weights.append(w)
                        pitch = base.choices(near, weights)[0]
                        if var.random() < 0.25 * min(1, occurrence):  # return visits vary the line
                            alt_p = [q for q in pool if abs(q - pitch) <= 2] or [pitch]
                            pitch = var.choice(alt_p)
                        pitch = self.avoid_run(pitch, hist, pool)
                        par_run = self._next_par_run(bass_evs, prev_t, t_now, prev, pitch, par_run)
                        hist.append(pitch)
                        phrase.append((bar, s, pitch, v))
                        prev = pitch
                        prev_t = t_now

            # Save the un-thinned opening phrase for motif return before section thinning
            motifs[ph] = list(phrase)

            if phrase:
                bar, s, _, v = phrase[-1]
                pcs = self.chord_pcs(bar)
                end_tones = [p for p in pool if p % 12 in pcs] or pool
                if nth in (1, 3):
                    q_ref = motifs.get(ph - 2, first)
                    self._shape_answer_tail(
                        phrase, q_ref, pool, nth, theme, spec.style, bass_evs, before, before_t
                    )
                else:
                    # Question cadence: vocal/makam/club prefer an open non-root chord tone
                    root = self.chord(bar)[0]
                    open_tones = [p for p in end_tones if p % 12 != root and abs(p - prev) <= 5]
                    if spec.style in ("vocal", "makam", "club") and open_tones:
                        end_pool = open_tones
                    else:
                        end_pool = [p for p in end_tones if abs(p - prev) <= 7] or end_tones
                    prev_p = phrase[-2][2] if len(phrase) > 1 else before
                    prev_t = (
                        (phrase[-2][0] * 4 + phrase[-2][1] * STEP) if len(phrase) > 1 else before_t
                    )
                    end_t = bar * 4 + s * STEP
                    final = min(
                        end_pool,
                        key=lambda p: (
                            self._step_bass_cost(bass_evs, prev_t, end_t, prev_p, p)
                            + 0.35 * abs(p - prev_p),
                            abs(p - prev_p),
                        ),
                    )
                    final = self.avoid_run(final, hist[:-1], pool, end_pool)
                    phrase[-1] = (bar, s, final, v)
                hist[-1] = phrase[-1][2]

            # Reduce residual parallel motion against bass while keeping the opening motif head
            if phrase and bass_evs:
                head_keep = max(1, len(phrase) // 2) if nth in (1, 2, 3) else 0
                self._contrary_nudge(
                    phrase,
                    pool,
                    bass_evs,
                    before,
                    before_t,
                    protect_head=head_keep,
                    lock_last=(nth == 3 and theme == "h"),
                )
            if phrase:
                hist[-1] = phrase[-1][2]
                motifs[ph] = list(phrase)

            if sec.intensity < 0.6 and len(phrase) >= 4:
                phrase = phrase[::2]
                # Thinning skips alternate notes; smooth any leap > fifth or >2-note repeat run
                anchor = before
                thin_hist = list(hist[-2:]) if len(hist) >= 2 else list(hist)
                for i, (bar, s, p, v) in enumerate(phrase):
                    pcs = self.chord_pcs(bar)
                    if abs(p - anchor) > 7:
                        cands = [
                            q
                            for q in pool
                            if abs(q - anchor) <= 7
                            and (s % 4 != 0 or (q % 12 in pcs and not clashes(q, pcs)))
                        ]
                        if cands:
                            p = min(cands, key=lambda q: (abs(q - p), abs(q - anchor)))
                    if len(thin_hist) >= 2 and thin_hist[-1] == thin_hist[-2] == p:
                        prefer = [
                            q
                            for q in pool
                            if abs(q - anchor) <= 7
                            and (s % 4 != 0 or (q % 12 in pcs and not clashes(q, pcs)))
                        ]
                        p = self.avoid_run(p, thin_hist, pool, prefer or None)
                    phrase[i] = (bar, s, p, v)
                    thin_hist.append(p)
                    anchor = p
            phrase = list(phrase)
            self.settle(phrase, pool, (ph + 2) * 4.0, before)
            if (
                phrase
                and is_exact_hook_return
                and nth == 1
                and p0_emitted
                and ph + 3 < unit_bars
                and self.chord(ph + 2) == self.chord(0)
                and self.chord(ph + 3) == self.chord(1)
            ):
                # Keep P1's ending within an octave of P2's verbatim opening note (P0[0])
                # and avoid parallel fifths/octaves across the P1[-1] -> P2[0] boundary.
                p0_first = p0_emitted[0].p
                p2_first_t = p0_emitted[0].t + 16.0
                bar, s, p_end, v = phrase[-1]
                p1_last_t = bar * 4 + s * STEP
                prev_p = phrase[-2][2] if len(phrase) > 1 else before
                prev_t_p1 = (
                    (phrase[-2][0] * 4 + phrase[-2][1] * STEP) if len(phrase) > 1 else before_t
                )
                bnd_perf = self._step_bass_cost(bass_evs, p1_last_t, p2_first_t, p_end, p0_first)
                if abs(p_end - p0_first) > 12 or bnd_perf >= 6.0:
                    pcs = self.chord_pcs(bar)
                    bridge = [
                        q
                        for q in pool
                        if q % 12 in pcs
                        and not clashes(q, pcs)
                        and abs(q - p0_first) <= 12
                        and abs(q - prev_p) <= 12
                    ]
                    if bridge:
                        phrase[-1] = (
                            bar,
                            s,
                            min(
                                bridge,
                                key=lambda q: (
                                    self._step_bass_cost(
                                        bass_evs, p1_last_t, p2_first_t, q, p0_first
                                    )
                                    + self._step_bass_cost(
                                        bass_evs, prev_t_p1, p1_last_t, prev_p, q
                                    ),
                                    abs(q - prev_p) > 7,
                                    abs(q - p0_first),
                                ),
                            ),
                            v,
                        )
            if phrase:
                before = phrase[-1][2]
                before_t = phrase[-1][0] * 4 + phrase[-1][1] * STEP

            phrase_end = min(unit_bars * 4.0, (ph + 2) * 4.0)
            target_breath = spec.breath + (extra_ans_breath if nth in (1, 3) else 0.0)
            times = [self.at(bar, s, var, "lead", 2) for bar, s, _, _ in phrase]
            phrase_evs: list[Ev] = []
            for i, ((_bar, s, pitch, v), t) in enumerate(zip(phrase, times, strict=True)):
                if i + 1 < len(phrase):
                    gap = max(0.18, times[i + 1] - t)
                    d = max(0.15, min(gap * spec.gate, spec.max_dur, gap - 0.01))
                else:
                    end_cap = phrase_end - target_breath
                    d = max(0.18, min(max(0.18, end_cap - t), spec.max_dur, phrase_end - t - 0.02))
                if (
                    spec.ornament
                    and (i > 0 or s > 0)
                    and d >= 0.45
                    and t >= 0.2
                    and (not phrase_evs or (t - 0.125) - phrase_evs[-1].t >= 0.18)
                    and var.random() < 0.25
                ):
                    lower = [p for p in pool if p < pitch]
                    if lower:
                        grace_t = t - 0.125
                        if phrase_evs:
                            prev_ev = phrase_evs[-1]
                            prev_ev.d = max(0.15, min(prev_ev.d, grace_t - prev_ev.t - 0.01))
                        phrase_evs.append(Ev(grace_t, 0.125, lower[-1], max(1, v - 25)))
                phrase_evs.append(Ev(t, d, pitch, jitter_vel(round(v * 0.9), var, 5)))
            if nth == 0:
                p0_emitted = [Ev(e.t, e.d, e.p, e.v, e.slide) for e in phrase_evs]
            events.extend(phrase_evs)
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
                        cp._unit_bass[key_] = ev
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
