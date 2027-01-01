"""What a musician does with notes that are there: play a chord as an arpeggio, a strum or a rhythm,
take its bass line, lead its voices, turn a motif over, or play it with the feel of a recording.

Notes are rows of [midi, start, length, velocity, ...] in beats."""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from typing import Any

from fl_mcp.music import theory

Rows = list[list[Any]]
_TOGETHER = 0.03  # notes that start this close in beats are one chord
_BASS = (28, 39)  # E1 to D#2, where the root of a bass line lies
_STEP = 0.25


def grid(text: str) -> str:
    """The step string of 'z...x...|z.o.x.z.', '....x...*4' or the even spread '5/16>2' (five hits
    on sixteen steps, turned by two)."""
    base, star, times = text.strip().rpartition("*")
    if not star or not times.strip().isdecimal():
        base, times = text.strip(), "1"
    if found := re.fullmatch(r"(\d{1,3})/(\d{1,3})(?:>(\d{1,3}))?", base.strip()):
        hits, steps, turn = int(found[1]), int(found[2]), int(found[3] or 0)
        if not 0 < hits <= steps:
            raise ValueError(f"{base.strip()}: hits/steps, such as 5/16")
        base = "".join("s" if (k - turn) * hits % steps < hits else "." for k in range(steps))
    clean = re.sub(r"[\s|-]+", "", base).lower() * max(1, int(times))
    if not re.fullmatch(r"[.0-9a-z]{1,512}", clean):
        raise ValueError(
            "a grid is 1 to 512 characters of . 0-9 a-z (spaces and | allowed), or hits/steps "
            "such as 5/16"
        )
    return clean


def velocity(sign: str) -> int:
    """What a character of a grid means: z is 127, 0 and . are no hit."""
    return 0 if sign == "." else round(int(sign, 36) * 127 / 35)


def chords(rows: Rows) -> list[Rows]:
    """The notes that start together, in the order of time, each from low to high."""
    out: list[Rows] = []
    for row in sorted(rows, key=lambda r: (r[1], r[0])):
        if out and row[1] - out[-1][0][1] <= _TOGETHER:
            out[-1].append(row)
        else:
            out.append([row])
    return [sorted(group, key=lambda r: r[0]) for group in out]


def _end(group: Rows) -> float:
    return max(r[1] + r[2] for r in group)


def _times(group: Rows, step: float) -> list[float]:
    start, end = group[0][1], _end(group)
    return [start + k * step for k in range(int((end - start) / step + 1e-6) or 1)]


def _note(like: list[Any], pitch: float, start: float, length: float, vel: float) -> list[Any]:
    if not 0 <= pitch <= 127:
        raise ValueError(f"that takes a note to {pitch:.0f}, out of 0 to 127")
    loud = max(1, min(127, round(vel)))
    return [int(pitch), round(max(0.0, start), 4), round(max(0.03125, length), 4), loud, *like[4:]]


def _duration(text: str | None, usual: float) -> float:
    return theory.parse_duration(text) if text else usual


def _number(args: list[str], place: int, usual: float, what: str) -> float:
    return theory.number(args[place], what) if len(args) > place and args[place] else usual


def arp(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """arp=up|down|updown|random[:1/16[:octaves]]"""
    order = args[0] or "up"
    if order not in ("up", "down", "updown", "random"):
        raise ValueError(f"arp={order}: up, down, updown or random")
    step = _duration(args[1] if len(args) > 1 else None, _STEP)
    octaves = max(1, min(4, int(_number(args, 2, 1, "the octaves of arp"))))
    out = []
    for group in chords(rows):
        tones = [(r, r[0] + 12 * k) for k in range(octaves) for r in group]
        if order == "down":
            tones.reverse()
        elif order == "updown" and len(tones) > 2:
            tones += tones[-2:0:-1]
        for k, at in enumerate(_times(group, step)):
            row, pitch = rng.choice(tones) if order == "random" else tones[k % len(tones)]
            out.append(_note(row, pitch, at, 0.9 * step, row[3]))
    return out


def strum(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """strum=0.03: beats between the notes of a chord, from the low one; -0.03 from the high one"""
    apart = _number(args, 0, 0.03, "strum")
    if abs(apart) > 0.5:
        raise ValueError("strum is in beats between two notes, at most 0.5")
    out = []
    for group in chords(rows):
        for k, row in enumerate(group if apart > 0 else group[::-1]):
            late = min(k * abs(apart), 0.5 * row[2])
            out.append(_note(row, row[0], row[1] + late, row[2] - late, row[3]))
    return out


def rhythm(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """rhythm=x..x..x.: plays what sounds on these sixteenths, `-` holds; or hits/steps, 5/16"""
    text = args[0].replace("|", "").strip()
    cells = text.lower() if re.fullmatch(r"[.\-0-9a-z]+", text.lower()) else grid(text)
    if not cells.strip(".-"):
        raise ValueError("rhythm needs a pattern such as x..x..x. or 5/16")
    out = []
    for group in chords(rows):
        first, last = round(group[0][1] / _STEP), round(_end(group) / _STEP)
        for k in range(first, max(first + 1, last)):
            sign = cells[k % len(cells)]
            if sign in ".-0":
                continue
            held = 1
            while k + held < last and cells[(k + held) % len(cells)] == "-":
                held += 1
            loud = 1.0 if sign == "x" else velocity(sign) / 100
            out += [_note(r, r[0], k * _STEP, (held - 0.1) * _STEP, r[3] * loud) for r in group]
    return out


def bass(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """bass=root|octave|fifth|walk[:1/8]: a bass line under the chords, one note at a time"""
    style = args[0] or "root"
    if style not in ("root", "octave", "fifth", "walk"):
        raise ValueError(f"bass={style}: root, octave, fifth or walk")
    given = args[1] if len(args) > 1 else None
    groups = chords(rows)
    low = [_BASS[0] + (group[0][0] - _BASS[0]) % 12 for group in groups]
    out = []
    for n, (group, root) in enumerate(zip(groups, low, strict=True)):
        length = _end(group) - group[0][1]
        step = _duration(given, {"root": length, "walk": 1.0}.get(style, 0.5))
        tones = [root + (r[0] - group[0][0]) % 12 for r in group]
        fifth = next((t for t in tones if t - root in (6, 7, 8)), root)
        times = _times(group, step)
        for k, at in enumerate(times):
            pitch = root
            if style == "octave":
                pitch = root + 12 * (k % 2)
            elif style == "fifth":
                pitch = (root, root, fifth, root + 12)[k % 4]
            elif style == "walk" and k:
                pitch = sorted(set(tones))[k % len(set(tones))]
                if k == len(times) - 1 and n + 1 < len(low):  # a semitone from the next root
                    pitch = low[n + 1] + (1 if pitch > low[n + 1] else -1)
            loud = group[0][3] * (1.0 if k % 2 == 0 else 0.88)
            out.append(_note(group[0], pitch, at, 0.95 * step, loud))
    return out


def voicelead(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """voicelead[=52..79]: the inversion of each chord that moves least from the one before"""
    a, _, b = args[0].partition("..")
    low, high = int(_number([a], 0, 52, "voicelead")), int(_number([b], 0, 79, "voicelead"))
    if not 0 <= low <= high - 12 <= 115:
        raise ValueError("voicelead takes two notes at least an octave apart, as in 52..79")
    out, before = [], None
    for group in chords(rows):
        before = theory.voice_lead(before, [int(r[0]) for r in group], low, high)
        out += [_note(r, p, *r[1:4]) for r, p in zip(group, before, strict=True)]
    return out


def invert(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """invert=1: the lowest note of each chord an octave up, so many times; -1 the highest down"""
    turns = int(_number(args, 0, 1, "invert"))
    if abs(turns) > 24:
        raise ValueError("invert turns a chord at most 24 times")
    out = []
    for group in chords(rows):
        pitches = [r[0] for r in group]
        for _ in range(abs(turns)):
            pitches.sort()
            pitches[0 if turns > 0 else -1] += 12 if turns > 0 else -12
        out += [_note(r, p, *r[1:4]) for r, p in zip(group, sorted(pitches), strict=True)]
    return out


def spread(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """open: the second highest note of each chord an octave down (drop 2)"""
    out = []
    for group in chords(rows):
        drop = len(group) - 2 if len(group) > 2 else -1
        out += [_note(r, r[0] - 12 * (k == drop), *r[1:4]) for k, r in enumerate(group)]
    return out


def mirror(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """mirror[=60]: a rise becomes a fall, around this note or the first one"""
    first = min(rows, key=lambda r: (r[1], r[0]))[0]
    axis = int(_number(args, 0, first, "mirror"))
    return [_note(r, 2 * axis - r[0], *r[1:4]) for r in rows]


def reverse(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """reverse: from the end to the start, within the bars the notes fill; reverse=3 counts bars of
    three beats"""
    bar = _number(args, 0, 4, "reverse")
    if not 0.25 <= bar <= 64:
        raise ValueError("reverse needs the beats of a bar, 0.25-64")
    first = bar * int(min(r[1] for r in rows) / bar)
    last = bar * -(-max(r[1] + r[2] for r in rows) // bar)
    return [_note(r, r[0], first + last - r[1] - r[2], r[2], r[3]) for r in rows]


def stretch(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """time=2: twice as slow; 0.5 twice as fast"""
    by = _number(args, 0, 0, "time")
    if not 0.125 <= by <= 8:
        raise ValueError("time must be between 0.125 and 8")
    return [_note(r, r[0], by * r[1], by * r[2], r[3]) for r in rows]


def echo(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """echo=3/16[:n[:decay]]: repeats as notes, each softer"""
    after = _duration(args[0], 0.75)
    times = max(1, min(8, int(_number(args, 1, 3, "the repeats of echo"))))
    decay = _number(args, 2, 0.6, "the decay of echo")
    if not 0 < decay <= 1:
        raise ValueError("the decay of an echo is between 0 and 1")
    out = [list(r) for r in rows]
    for k in range(1, times + 1):
        soft = [(r, r[3] * decay**k) for r in rows]
        out += [_note(r, r[0], r[1] + k * after, min(r[2], after), v) for r, v in soft if v >= 4]
    return out


def groove(rows: Rows, args: list[str], rng: random.Random) -> Rows:
    """groove=<audio file>[@0.7]: the timing and the accents of a recording, as far as given"""
    from fl_mcp import transcribe

    file, at, share = ":".join(args).rpartition("@")
    if not at:
        file, share = share, "1"
    try:
        much = float(share)
    except ValueError:
        file, much = f"{file}@{share}", 1.0
    if not 0 < much <= 1.5:
        raise ValueError("groove takes a share between 0 and 1.5, as in groove=loop.wav@0.7")
    late, accents = transcribe.feel(file)
    out = []
    for row in rows:
        k = round(row[1] / _STEP)
        near = abs(row[1] - k * _STEP) < 0.04  # what is off the grid already stays there
        start = row[1] + much * late[k % 16] if near else row[1]
        loud = row[3] * (1 + much * (accents[k % 16] - 1)) if near else row[3]
        out.append(_note(row, row[0], start, row[2], loud))
    return out


MOVES: dict[str, Callable[[Rows, list[str], random.Random], Rows]] = {
    "arp": arp,
    "strum": strum,
    "rhythm": rhythm,
    "bass": bass,
    "voicelead": voicelead,
    "invert": invert,
    "open": spread,
    "mirror": mirror,
    "reverse": reverse,
    "time": stretch,
    "echo": echo,
    "groove": groove,
}


def move(name: str, rows: Rows, text: str, rng: random.Random) -> Rows:
    args = text.split(":") if name == "groove" else [a.strip() for a in text.lower().split(":")]
    try:
        return MOVES[name](rows, args, rng)
    except (IndexError, ValueError) as exc:
        if isinstance(exc, IndexError) or "could not convert" in str(exc) or "literal" in str(exc):
            raise ValueError(f"cannot read {name}={text}: {MOVES[name].__doc__}") from None
        raise
