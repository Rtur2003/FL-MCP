"""Reads a score before anything is built from it: a mistake is named by its place in the score."""

from __future__ import annotations

import math
import re
from typing import Any

# what FL's piano roll holds; a time beyond a day is a wrong unit
PITCH, VELOCITY, LATEST = (0, 131), (0, 128), 100_000.0

FIELDS = {
    "tempo", "tempo_map", "time_signatures", "time_unit", "sections", "channels", "audio",
    "inserts", "automation", "chords", "chord_bounds", "resolve_harmony", "hall",
    # about the song; nothing is built from them
    "title", "artist", "album", "about", "source", "key", "genre", "comment",
}  # fmt: skip
CHANNEL = {
    "id", "name", "kind", "sf2", "wav", "sample", "insert", "level_db", "pan", "color", "enabled",
    "sf2_release", "events", "mode", "pre_ms", "lo", "hi", "min_ring", "audit_mel",
    "program", "drums", "comment",
}  # fmt: skip
AUDIO = {
    "wav", "sample", "start", "length", "offset_s", "insert", "name", "pan", "gain_db", "track",
    "comment",
}  # fmt: skip


def number(where: str, value: Any, low: float = -math.inf, high: float = math.inf) -> float:
    try:
        found = math.nan if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        found = math.nan
    if not math.isfinite(found):
        raise ValueError(f"{where} must be a number, got {value!r}")
    if not low <= found <= high:
        raise ValueError(f"{where} must be {_range(low, high)}, got {value!r}")
    return found


def _range(low: float, high: float) -> str:
    if high == math.inf:
        return f"{low:g} or more"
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
    """`[r, g, b]` or `"#rrggbb"`."""
    if value is None:
        return None
    if isinstance(value, str) and (hexed := re.fullmatch(r"#?([0-9a-fA-F]{6})", value.strip())):
        value = list(bytes.fromhex(hexed[1]))
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f'{where} must be [red, green, blue] or "#rrggbb", got {value!r}')
    red, green, blue = (whole(where, part, 0, 255) for part in value)
    return red, green, blue


def channel_keys(channels: list[dict[str, Any]]) -> list[str]:
    """What each channel is called in the answer and in `channel:<id>`: its `id`, or its `name`
    when no channel before it has that one."""
    ids = [str(c["id"]) for c in channels if c.get("id")]
    if double := next((i for k, i in enumerate(ids) if i in ids[:k]), None):
        raise ValueError(f"two channels have the id {double!r}: give each its own")
    keys: list[str] = []
    for k, channel in enumerate(channels):
        key = str(channel.get("id") or channel.get("name") or f"ch{k}")
        if not channel.get("id") and (key in keys or key in ids):
            key = f"{key} {k + 1}"
            while key in keys or key in ids:
                key += "'"
        keys.append(key)
    return keys


def check(score: Any) -> list[str]:
    """Raise a ValueError that names the first wrong place. Returns the fields nothing reads."""
    if not isinstance(score, dict):
        raise ValueError("a score must be an object with a 'channels' list")
    unit = score.get("time_unit")
    if unit is not None and str(unit).lower() not in ("seconds", "beats"):
        raise ValueError(f"time_unit must be 'seconds' or 'beats', got {unit!r}")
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
            whole(f"{where}.insert", channel["insert"], 0, 126)
        _optional(where, channel, level_db=(-200, 24), pan=(-1, 1), pre_ms=(0, 1000), lo=(0, 131),
                  hi=(0, 131), min_ring=(0, 600), sf2_release=(0, 65535))  # fmt: skip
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
            whole(f"{where}.insert", item["insert"], 0, 126)
        if item.get("track") is not None:
            whole(f"{where}.track", item["track"], 1, 500)
        _optional(where, item, start=(0, LATEST), length=(0, LATEST), offset_s=(0, LATEST),
                  pan=(-1, 1), gain_db=(-200, 24))  # fmt: skip
        ignored += [f"{where}.{key}" for key in sorted(set(map(str, item)) - AUDIO)]
    for k, lane in enumerate(_objects("automation", score.get("automation"))):
        where = f"automation[{k}]"
        for n, row in enumerate(_rows(f"{where}.points", lane.get("points"), "time", "value")):
            number(f"{where}.points[{n}] time", row[0], 0, LATEST)
            number(f"{where}.points[{n}] value", row[1])
    for name in ("inserts", "hall"):
        if score.get(name) is not None and not isinstance(score[name], dict):
            raise ValueError(f"{name} must be an object, got {score[name]!r}")
    for insert, item in (score.get("inserts") or {}).items():
        where = f"inserts.{insert}"
        whole(f"{where}: the insert", insert, 0, 126)
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object, got {item!r}")
        _optional(where, item, gain_db=(-200, 24), pan=(-1, 1), stereo=(-1, 1))
        for key, kind in (("sends", dict), ("eq", list), ("comp", dict)):
            if item.get(key) is not None and not isinstance(item[key], kind):
                what = "an object" if kind is dict else "a list of bands"
                raise ValueError(f"{where}.{key} must be {what}, got {item[key]!r}")
        for target, level in (item.get("sends") or {}).items():
            whole(f"{where}.sends: the insert", target, 0, 126)
            number(f"{where}.sends.{target}", level, 0, 1)
    return ignored
