"""Reads a score before anything is built from it: a mistake is named by its place in the score."""

from __future__ import annotations

import math
import re
from typing import Any

# what FL's piano roll holds; a time beyond a day is a wrong unit
PITCH, VELOCITY, LATEST = (0, 131), (0, 128), 100_000.0
# FL 25 has up to 500 mixer inserts; whether the project has one is seen when it is used
INSERTS = (0, 500)
LEVEL_DB = (-math.inf, 24)  # "-inf" is silence

FIELDS = {
    "tempo", "tempo_map", "time_signatures", "time_unit", "sections", "channels", "audio",
    "inserts", "automation", "chords", "chord_bounds", "resolve_harmony", "hall",
    # about the song; nothing is built from them
    "title", "artist", "album", "about", "source", "key", "genre", "comment",
}  # fmt: skip
CHANNEL = {
    "id", "name", "kind", "sf2", "wav", "sample", "preset", "insert", "level_db", "pan", "color",
    "enabled", "sf2_release", "events", "mode", "pre_ms", "lo", "hi", "min_ring", "audit_mel",
    "program", "drums", "comment", "chords", "grid", "note", "transform",
}  # fmt: skip
AUDIO = {
    "wav", "sample", "start", "length", "offset_s", "insert", "name", "pan", "gain_db", "track",
    "comment",
}  # fmt: skip
INSERT = {"name", "gain_db", "pan", "stereo", "sends", "fx", "eq", "comp", "comment"}
AUTOMATION = {"target", "points", "curve", "comment"}
HALL = {
    "highcut_hz": (0, 48000), "highcut": (0, 48000), "lowcut_hz": (0, 20000), "lowcut": (0, 20000),
    "size": (0, 100), "diffusion": (0, 100), "decay_s": (0, 100), "decay": (0, 100),
    "predelay_ms": (0, 10000), "predelay": (0, 10000), "damping_hz": (0, 48000), "wet": (0, 1000),
    "mod": (0, 100),
}  # fmt: skip


def number(where: str, value: Any, low: float | None = None, high: float | None = None) -> float:
    try:
        found = math.nan if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        found = math.nan
    if not math.isfinite(found) and found != low:
        raise ValueError(f"{where} must be a number, got {value!r}")
    if (low is not None and found < low) or (high is not None and found > high):
        raise ValueError(f"{where} must be {_range(low, high)}, got {value!r}")
    return found


def _range(low: float | None, high: float | None) -> str:
    if high is None:
        return f"{low:g} or more"
    if low in (None, -math.inf):
        return f"{high:g} or less"
    return f"{low:g} to {high:g}"


def whole(where: str, value: Any, low: float, high: float) -> int:
    found = number(where, value, low, high)
    if found != int(found) or (
        isinstance(value, str) and not re.fullmatch(r"\s*[+-]?\d+\s*", value)
    ):
        raise ValueError(f"{where} must be a whole number, got {value!r}")
    return int(found)


def _rows(where: str, value: Any, *names: str, least: int | None = None) -> list[list[Any]]:
    """The lists inside a list; `least` is how many of their items have to be there."""
    if value is None:
        return []
    shape = f"[{', '.join(names)}]"
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{where} must be a list of {shape}, got {value!r}")
    for k, row in enumerate(value):
        if not isinstance(row, (list, tuple)) or len(row) < (least or len(names)):
            raise ValueError(f"{where}[{k}] must be {shape}, got {row!r}")
    return [list(row) for row in value]


def _objects(where: str, value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{where} must be a list of objects, got {value!r}")
    for k, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"{where}[{k}] must be an object, got {item!r}")
    return list(value)


def _optional(where: str, item: dict[str, Any], **ranges: tuple[float, float]) -> None:
    for key, (low, high) in ranges.items():
        if item.get(key) is not None:
            number(f"{where}.{key}", item[key], low, high)


def color(where: str, value: Any) -> tuple[int, int, int] | None:
    """`[r, g, b]` or `"#rrggbb"`. A fourth number would be the opacity, which FL has not."""
    if value is None:
        return None
    if isinstance(value, str) and (hexed := re.fullmatch(r"#?([0-9a-fA-F]{6})", value.strip())):
        value = list(bytes.fromhex(hexed[1]))
    if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
        raise ValueError(f'{where} must be [red, green, blue] or "#rrggbb", got {value!r}')
    red, green, blue = (whole(where, part, 0, 255) for part in value[:3])
    return red, green, blue


def time_unit(score: dict[str, Any]) -> str:
    """'seconds' or 'beats'."""
    given = str(score.get("time_unit") or "seconds").strip().lower()
    unit = given if given.endswith("s") else f"{given}s"
    if unit not in ("seconds", "beats"):
        raise ValueError(f"time_unit must be 'seconds' or 'beats', got {score['time_unit']!r}")
    return unit


def channel_keys(channels: list[dict[str, Any]]) -> list[str]:
    """What each channel is called in the answer and in `channel:<id>`: its `id`, or its `name`
    when no channel before it has that one in large or small letters."""
    ids = [str(c["id"]) for c in channels if c.get("id")]
    if double := next((i for k, i in enumerate(ids) if i in ids[:k]), None):
        raise ValueError(f"two channels have the id {double!r}: give each its own")
    keys: list[str] = []
    taken = {i.lower() for i in ids}
    for k, channel in enumerate(channels):
        key = str(channel.get("id") or channel.get("name") or f"ch{k}")
        if not channel.get("id"):
            if key.lower() in taken:
                key = f"{key} {k + 1}"
            while key.lower() in taken:
                key += "'"
            taken.add(key.lower())
        keys.append(key)
    return keys


def written(score: Any) -> Any:
    """The score with the notes that a channel gives in short written out as `events`: `chords`
    by name, a step `grid` of its `note`, and a `transform` of all of them."""
    if not isinstance(score, dict) or not isinstance(score.get("channels"), (list, tuple)):
        return score
    channels = []
    for k, channel in enumerate(score["channels"]):
        if isinstance(channel, dict) and any(
            channel.get(f) for f in ("chords", "grid", "transform")
        ):
            where = f"channels[{k}]" + (f" ({channel['name']})" if channel.get("name") else "")
            try:
                channel = _write_out(score, channel)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{where}: {exc}") from None
        channels.append(channel)
    return {**score, "channels": channels}


def _write_out(score: dict[str, Any], channel: dict[str, Any]) -> dict[str, Any]:
    from fl_mcp.music import moves, theory

    beat = 1.0  # how long a beat is in the unit of the score
    if time_unit(score) == "seconds":
        lanes = score.get("automation") or []
        if score.get("tempo_map") or any("tempo" == str(lane.get("target")) for lane in lanes):
            raise ValueError("chords, grid and transform count beats: with a tempo that changes, "
                             'set "time_unit": "beats"')  # fmt: skip
        beat = 60 / number("tempo", score.get("tempo") or 120, 10, 522)
    signatures = _rows(
        "time_signatures", score.get("time_signatures"), "time", "numerator", "denominator"
    )
    bars = {
        4 * number("numerator", num, 1, 16) / number("denominator", den, 1, 16)
        for _, num, den, *_ in signatures
    }
    if all(at for at, *_ in signatures):  # until the first signature the song is in 4/4
        bars.add(4)
    bar = min(bars)
    if len(bars) > 1 and (channel.get("chords") or channel.get("transform")):
        raise ValueError("chords and transform count bars of one length, and here they change: "
                         "write events")  # fmt: skip
    events = _rows("events", channel.get("events"), "start", "length", "note", "velocity", least=3)
    rows = [[n, s / beat, d / beat, *(rest or [100])] for s, d, n, *rest in events]
    if channel.get("chords"):
        rows += theory.chords_to_notes(str(channel["chords"]), bar)
    if given := channel.get("grid"):
        note = whole("note", channel.get("note", 60), *PITCH)
        steps = "".join(
            map(moves.grid, given if isinstance(given, (list, tuple)) else [str(given)])
        )
        rows += [
            [note, k / 4, 0.25, moves.velocity(sign)]
            for k, sign in enumerate(steps)
            if sign not in ".0"
        ]
    if channel.get("transform") and rows:
        rows = theory.transform_notes(rows, str(channel["transform"]), beats_per_bar=bar)
    short = ("chords", "grid", "note", "transform")
    return {
        **{key: value for key, value in channel.items() if key not in short},
        "events": [[s * beat, d * beat, n, v] for n, s, d, v, *_ in rows],
    }


def check(score: Any) -> list[str]:
    """Raise a ValueError that names the first wrong place. Returns the fields nothing reads."""
    if not isinstance(score, dict):
        raise ValueError("a score must be an object with a 'channels' list")
    time_unit(score)
    if score.get("tempo") is not None:
        number("tempo", score["tempo"], 10, 522)
    for k, row in enumerate(_rows("tempo_map", score.get("tempo_map"), "time", "bpm")):
        number(f"tempo_map[{k}] time", row[0], 0, LATEST)
        number(f"tempo_map[{k}] bpm", row[1], 10, 522)
    signatures = score.get("time_signatures")
    for k, row in enumerate(
        _rows("time_signatures", signatures, "time", "numerator", "denominator")
    ):
        number(f"time_signatures[{k}] time", row[0], 0, LATEST)
        whole(f"time_signatures[{k}] numerator", row[1], 1, 16)
        if whole(f"time_signatures[{k}] denominator", row[2], 1, 16) not in (1, 2, 4, 8, 16):
            raise ValueError(f"time_signatures[{k}] denominator must be 1, 2, 4, 8 or 16")
    for k, row in enumerate(_rows("sections", score.get("sections"), "time", "name")):
        number(f"sections[{k}] time", row[0], -1, LATEST)
    for k, row in enumerate(_rows("chords", score.get("chords"), "start", "end", "chord")):
        for name, at in zip(("start", "end"), row, strict=False):
            number(f"chords[{k}] {name}", at, 0, LATEST)
    bounds = score.get("chord_bounds") or []
    if not isinstance(bounds, (list, tuple)):
        raise ValueError(f"chord_bounds must be a list of times, got {bounds!r}")
    for k, at in enumerate(bounds):
        number(f"chord_bounds[{k}]", at, 0, LATEST)

    ignored = sorted(set(map(str, score)) - FIELDS)
    channels = _objects("channels", score.get("channels"))
    channel_keys(channels)
    for k, channel in enumerate(channels):
        where = f"channels[{k}]" + (f" ({channel['name']})" if channel.get("name") else "")
        if channel.get("insert") is not None:
            whole(f"{where}.insert", channel["insert"], *INSERTS)
        _optional(
            where, channel, level_db=LEVEL_DB, pan=(-1, 1), pre_ms=(0, 1000), min_ring=(0, 600)
        )
        for key, limits in (("sf2_release", (0, 65535)), ("lo", (0, 131)), ("hi", (11, 131))):
            if isinstance(channel.get(key), str):
                whole(f"{where}.{key}", channel[key], *limits)
            elif channel.get(key) is not None:
                number(f"{where}.{key}", channel[key], *limits)
        low, high = channel.get("lo"), channel.get("hi")
        if low is not None and high is not None and int(low) > int(high):
            raise ValueError(f"{where}.lo ({low}) is above its hi ({high})")
        color(f"{where}.color", channel.get("color"))
        notes = _rows(
            f"{where}.events", channel.get("events"), "start", "length", "note", "velocity", least=3
        )
        for n, note in enumerate(notes):
            at = f"{where}.events[{n}]"
            number(f"{at} start", note[0], -1, LATEST)
            number(f"{at} length", note[1], 0, LATEST)
            whole(f"{at} note", note[2], *PITCH)
            if len(note) > 3:
                number(f"{at} velocity", note[3], *VELOCITY)
        ignored += [f"channels[{k}].{key}" for key in sorted(set(map(str, channel)) - CHANNEL)]
    for k, item in enumerate(_objects("audio", score.get("audio"))):
        where = f"audio[{k}]"
        if item.get("insert") is not None:
            whole(f"{where}.insert", item["insert"], *INSERTS)
        if item.get("track") is not None:
            whole(f"{where}.track", item["track"], 1, 500)
        _optional(where, item, start=(0, LATEST), length=(0, LATEST), offset_s=(0, LATEST),
                  pan=(-1, 1), gain_db=LEVEL_DB)  # fmt: skip
        ignored += [f"{where}.{key}" for key in sorted(set(map(str, item)) - AUDIO)]
    for k, lane in enumerate(_objects("automation", score.get("automation"))):
        where = f"automation[{k}]"
        for n, row in enumerate(_rows(f"{where}.points", lane.get("points"), "time", "value")):
            number(f"{where}.points[{n}] time", row[0], 0, LATEST)
            number(f"{where}.points[{n}] value", row[1])
        ignored += [f"{where}.{key}" for key in sorted(set(map(str, lane)) - AUTOMATION)]
    for name in ("inserts", "hall"):
        if score.get(name) and not isinstance(score[name], dict):
            raise ValueError(f"{name} must be an object, got {score[name]!r}")
    hall = score.get("hall") or {}
    _optional("hall", hall, **HALL)
    if hall.get("insert") is not None:
        whole("hall.insert", hall["insert"], *INSERTS)
    ignored += [f"hall.{k}" for k in sorted({*map(str, hall)} - {*HALL, "insert", "send_bus"})]
    for insert, item in (score.get("inserts") or {}).items():
        where = f"inserts.{insert}"
        whole(f"{where}: the insert", insert, *INSERTS)
        if item is None:
            continue
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object, got {item!r}")
        _optional(where, item, gain_db=LEVEL_DB, pan=(-1, 1), stereo=(-1, 1))
        for key, kind in (("sends", dict), ("eq", list), ("comp", dict), ("fx", list)):
            if item.get(key) is not None and not isinstance(item[key], kind):
                what = {"eq": "a list of bands", "fx": "a list of paths"}.get(key, "an object")
                raise ValueError(f"{where}.{key} must be {what}, got {item[key]!r}")
        for target, level in (item.get("sends") or {}).items():
            whole(f"{where}.sends: the insert", target, *INSERTS)
            number(f"{where}.sends.{target}", level, 0, 1)
        ignored += [f"{where}.{key}" for key in sorted(set(map(str, item)) - INSERT)]
    return ignored
