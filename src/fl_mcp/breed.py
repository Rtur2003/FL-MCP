"""A new preset on the way to a recorded sound: cross the presets of an instrument, play the
children in a hidden FL, keep the nearest and cross those.

Many of FL's own instruments keep their state in a block of one length, so the same place is the
same knob in every preset. A child takes each knob from one of two parents, or a value between
them, now and then that of a third preset; so every knob stays at a place that some sound uses.
What comes out is an ordinary `.fst` file.
"""

import itertools
import math
import random
import re
import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import audio, audition, flp, jobs, paths

WORD = "design"  # behind the ':' of a query
FIRST = 40  # presets that are played to begin with
CHILDREN, ROUNDS, PARENTS = 24, 5, 8
_FEW = 8  # presets with one layout, below which there is nothing to cross
_WHOLE = 0.9  # of the knobs have to read as numbers, or the layout is not understood
_EDGES = (0.0, 0.03, 0.12, 0.35, 0.7, 1.0, 1.4)  # s of a note that are compared one by one


def _layout(states: list[bytes]) -> list[tuple[int, str]]:
    """The knobs of equally long states, (place, struct format): the four-byte numbers that are
    not the same everywhere. ValueError when they do not read as numbers."""
    np, _, _ = audio._libs()
    table = np.frombuffer(b"".join(states), np.uint8).reshape(len(states), -1)
    best: tuple[float, list[tuple[int, str]]] = (0.0, [])
    for skip in range(4):
        cut = table[:, skip : skip + (table.shape[1] - skip) // 4 * 4].copy()
        whole, real = cut.view("<i4"), cut.view("<f4")
        differ = np.flatnonzero((whole != whole[0]).any(axis=0))
        with np.errstate(invalid="ignore"):
            size = np.abs(real)
            is_real = (size > 1e-5) & (size < 1e5) | (real == 0)
        is_whole = np.abs(whole.astype("int64")) < 1 << 18
        if not len(differ):
            continue
        fits = float((is_real | is_whole)[:, differ].mean())
        knobs = [
            (skip + 4 * int(k), "<f4" if is_real[:, k].mean() > is_whole[:, k].mean() else "<i4")
            for k in differ
        ]
        if fits > best[0]:
            best = (fits, knobs)
    if best[0] < _WHOLE:
        raise ValueError("its presets have no layout that can be crossed")
    return best[1]


def _cross(
    a: bytes, b: bytes, all_: list[bytes], knobs: list[tuple[int, str]], rng: random.Random
) -> bytes:
    """A child of two states."""
    import numpy as np

    child = bytearray(a)
    one, two = sorted(rng.sample(range(len(knobs) + 1), 2))
    in_a_row = rng.random() < 0.5  # knobs that belong together stand together
    for n, (at, kind) in enumerate(knobs):
        values = {s[at : at + 4] for s in all_}
        if rng.random() < 1.5 / len(knobs):
            child[at : at + 4] = rng.choice(all_)[at : at + 4]
        elif one <= n < two if in_a_row else rng.random() < 0.4:
            child[at : at + 4] = b[at : at + 4]
        elif len(values) > _FEW and rng.random() < 0.25:  # a knob, not a switch
            x, y = (float(np.frombuffer(s[at : at + 4], kind)[0]) for s in (a, b))
            seen = [float(np.frombuffer(v, kind)[0]) for v in values]
            mixed = min(max(seen), max(min(seen), x + (y - x) * rng.uniform(-0.3, 1.3)))
            child[at : at + 4] = np.array(round(mixed) if kind == "<i4" else mixed, kind).tobytes()
    return bytes(child)


def _write(parent: Path, state: bytes, name: str, file: Path) -> None:
    """The preset file of `parent` with another state in it."""
    raw = parent.read_bytes()
    fmt = int.from_bytes(raw[8:10], "little")
    header, _, _, events = flp._parse_header_and_events(raw, expected_formats=(fmt,))
    for ev in events:
        if ev.id == flp.PLUGIN_PARAMS:
            ev.data, ev.raw = state, None
        elif ev.id == flp.CHAN_NAME:
            ev.data, ev.raw = flp._utf16(name), None
    body = b"".join(ev.encode() for ev in events)
    flp.write_project(file, header + b"FLdt" + len(body).to_bytes(4, "little") + body)


def _course(x: Any, fs: int) -> Any:
    """How a note goes on: the level of 40 bands in each part of it, in dB, and its width."""
    np, _, _ = audio._libs()
    if x.ndim == 1:
        x = x[:, None]
    env = audition._envelope(np, x, fs)
    start = int(np.argmax(env > env.max() - 40) * 0.005 * fs) if len(env) else 0
    mono = x.mean(axis=1)[start:]
    rows = []
    for a, b in zip(_EDGES, _EDGES[1:], strict=False):
        part = mono[int(a * fs) : int(b * fs)]
        if len(part) < 0.5 * (b - a) * fs:
            break
        level = 10 * math.log10(float((part**2).mean()) + 1e-12)
        rows.append(audition._bands(np, part, fs) + level)
    return np.array(rows)


def _apart(a: Any, b: Any) -> float:
    """0 for the same course; 1 is clearly another sound."""
    np, _, _ = audio._libs()
    n = min(len(a), len(b))
    if not n:
        return 9.0
    a, b = (np.maximum(x[:n] - x[:n].max(), -50.0) for x in (a, b))
    return float(np.sqrt(np.square(a - b).mean(axis=1)).mean()) / 12


def _family(found: list[dict[str, Any]]) -> tuple[str, dict[Path, bytes]]:
    """The plugin that has most of the presets in `found`, and the states of those with the
    layout that most of them have."""
    plugins: dict[str, dict[Path, bytes]] = {}
    for p in found:
        file = Path(p["path"])
        if "#" in p["path"] or file.suffix.lower() != ".fst":
            continue
        try:
            preset = flp.read_fst(file)
        except (OSError, ValueError):
            continue
        plugins.setdefault(preset["plugin"], {})[file] = preset["params"]
    if not plugins:
        raise ValueError("no preset of an instrument has these words in its name or folder")
    plugin, states = max(plugins.items(), key=lambda kv: len(kv[1]))
    usual = Counter(map(len, states.values())).most_common(1)[0][0]
    states = {f: s for f, s in states.items() if len(s) == usual and s}
    if len(states) < _FEW:
        raise ValueError(
            f"{plugin} has only {len(states)} presets alike: name an instrument with more, such "
            "as Kepler, SimSynth, Fruity DX10, Sawer, Sakura or PoiZone"
        )
    return plugin, states


def design(
    found: list[dict[str, Any]],
    path: str | Path,
    seed: int = 1,
    rounds: int | None = None,
    popen: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Breed a preset that sounds like the note at the start of a recording, out of `found`
    (rows of `library.list_presets`)."""
    rounds = ROUNDS if rounds is None else rounds
    target = Path(path).expanduser()
    x, fs = audio.load(target)
    first = audition.measure(x[: int(audition.NEXT_S * fs)], fs, None)
    if first is None:
        raise ValueError(f"{target.name} is silent at its start")
    wanted, pitch = _course(x[: int(audition.NEXT_S * fs)], fs), first["pitch"]
    note = max(12, min(108, pitch or audition.NOTE))
    plugin, states = _family(found)
    try:
        knobs = _layout(list(states.values()))
    except ValueError as exc:
        raise ValueError(f"{plugin}: {exc}") from None
    rng = random.Random(seed)
    files = list(states)
    step = max(1.0, len(files) / FIRST)
    begin = [files[int(k * step)] for k in range(min(FIRST, len(files)))]
    away: dict[Path, float] = {}
    state_of = dict(states)
    course: list[float] = []
    with paths.scratch() as tmp:
        folder = Path(tmp) / "heard"

        def play(batch: list[Path]) -> None:
            shutil.rmtree(folder, ignore_errors=True)  # the names are those of the last round
            todo = [(f"p{n}", str(f), note) for n, f in enumerate(batch)]
            named = {key: Path(source) for key, source, _ in todo}
            for key, got in audition._record(todo, popen, folder).items():
                if isinstance(got, str):
                    continue
                y, rate = audio.load(got)
                y = y[: int(audition.NEXT_S * rate)]
                f = audition.measure(y, rate, None)
                if f is None:
                    continue
                far = _apart(wanted, _course(y, rate))
                far += abs(max(first["width"], -30) - max(f["width"], -30)) / 60
                if pitch and f["pitch"] != pitch:  # another octave is far, another note is wrong
                    far += 0.3 if f["pitch"] and (f["pitch"] - pitch) % 12 == 0 else 1.0
                away[named[key]] = far

        jobs.say(f"FL Studio plays {len(begin)} presets of {plugin}")
        play(begin)
        if not away:
            raise ValueError(f"FL Studio played none of the presets of {plugin}")
        origin = min(away, key=away.__getitem__)
        course.append(away[origin])
        for turn in range(rounds):
            ranked = sorted(away, key=away.__getitem__)[:PARENTS]
            jobs.say(
                f"round {turn + 1} of {rounds}: score {_score(away[ranked[0]])}",
                (turn + 0.5) / rounds,
            )
            batch = []
            for n in range(CHILDREN):
                a = ranked[min(int(rng.expovariate(0.6)), len(ranked) - 1)]
                b = rng.choice([p for p in ranked if p != a] or files)
                child = Path(tmp) / f"r{turn}c{n}.fst"
                state = _cross(state_of[a], state_of[b], list(states.values()), knobs, rng)
                _write(origin, state, child.stem, child)
                state_of[child] = state
                batch.append(child)
            play(batch)
            course.append(min(away.values()))
        best = min(away, key=away.__getitem__)
        name = re.sub(r"[^\w -]+", " ", f"{plugin} like {target.stem}").strip()[:60]
        shelf = paths.data_dir() / "presets"
        shelf.mkdir(parents=True, exist_ok=True)
        names = (f"{name} {n}" if n > 1 else name for n in itertools.count(1))
        out = next(f for f in (shelf / f"{n}.fst" for n in names) if not f.exists())
        _write(origin, state_of[best], out.stem, out)
    heard = audition.hear({str(out): note}, popen)[str(out)]
    return {
        "preset": str(out),
        "plugin": plugin,
        "audio": heard.get("audio"),
        "note": note,
        "score": _score(away[best]),
        "nearest_stock": {"name": origin.stem, "path": str(origin), "score": _score(away[origin])},
        "scores_by_round": [_score(c) for c in course],
        "knobs": len(knobs),
        "played": len(begin) + rounds * CHILDREN,
        "says": "score 1 is the same sound; another query or a longer list of presets gives "
        "other parents",
    }


def _score(far: float) -> float:
    return round(1 / (1 + far), 3)
