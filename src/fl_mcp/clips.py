"""List and edit the playlist clips and automation clips of a saved project, and nothing else.

FL's scripting API reaches neither, so both are edited in the `.flp` file. The layouts were read
from 77 projects Image-Line ships (FL 10 to 25.2) and checked on FL Studio 25.2.5 renders:

- A playlist record says which part of its content plays: ticks for a pattern, beats for an
  automation clip, milliseconds for audio, -1 and -1 for all of it. Every clip has its own number,
  which FL keeps from save to save.
- An automation clip is a channel of type 5. Its event 234 holds the points: beats since the point
  before, value 0 to 1, tension -1 to 1, and the curve that leads up to the point.
- Event 227 links that channel to what it moves, one event for each target.

Times are beats (quarter notes) from the start of the song or, for a point, of its clip.
"""

import math
import struct
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from fl_mcp import flp, paths, wine
from fl_mcp.flp import PL_BASE, Event, Flp, FlpError

POINTS, LINK = 234, 227
_POINT = struct.Struct("<ddfI")
_LINK = struct.Struct("<HHIIII")
_HEAD, _COUNT_AT = 21, 17  # of event 234: the first point, the number of points
CLIP_NUMBER_AT, CLIP_GROUP_AT, CLIP_PART_AT = 32, 14, 24
CURVES = (
    "single",
    "double",
    "hold",
    "stairs",
    "smooth stairs",
    "pulse",
    "wave",
    "single 2",
    "double 2",
    "half sine",
    "smooth",
    "single 3",
    "double 3",
)
MAX_POINTS = 4000
SAME = 1e-4  # beats: two points closer than this are the same point
# What all 327 automation clips FL 24 and 25 saved in Image-Line's projects have in common, next
# to what `flp` puts into every new channel. The other events of a channel are not theirs.
_POINTS_HEAD = bytes.fromhex("0100000040000000000400000003000000")
_POINTS_TAIL = bytes.fromhex(
    "01000000ffffffffffffffffffffffffffffffff800000008000000000000000800000000500000003000000"
    "010000000000000000000000000000000000f03f00000000000000000100000000000000ffffffffffffffff"
    "fffffffffbb2000000000000000000000000000000000000"
)
_CHANNEL = {
    flp.PLUGIN_NAME: "0000",
    flp.PLUGIN_FLAGS: "0000000000000000ffffffff0000000050000000000000000000000000000000"
    "000000000c000000600000000000000000000000",
    32: "00",
    41: "01",
    48: "00",
    50: "01",
    51: "00",
    132: "00000000",
    139: "00000100",
    144: "00000000",
    155: "00000000",
    170: "00000000",
    143: "03000000",
    145: "01000000",
    flp.CHAN_PARAMS: "ffffffff0000000001000000ffffffff3c0000000000803f0000803f0000803f0000803f"
    "0000803f0000000001000000ffffffff000400003000000000000100a705000000000000000100000000000000"
    "0000000000000000000000010000000000000000000000000000000000000002000000feffffffffffffff0000"
    "00000000000000000000000000000000f03f0000000000000000ffffffff01010000000000000000e03f",
    flp.CHAN_LEVELS: "000000000032000000000000000100000000000000000000",
    221: "01000000f401000000",
}
_CHANNEL_IDS = {*_CHANNEL, *flp._NEW_CHANNEL, flp.NEW_CHAN, flp.CHAN_TYPE, flp.CHAN_NAME} | {
    flp.CHAN_COLOR,
    flp.CHAN_ROUTE,
    flp.CHAN_ROUTE_16,
    POINTS,
}
_COLOR = (0x3C, 0x3F, 0x40)
_LINK_END = (8, 0x1D5)
_OLD_MIXER, _MIXER = flp.OLD_MIXER, flp.NEW_MIXER
_CHANNEL_NAMES = {4: "pitch", 0x10: "pan offset", 0x11: "vol offset", 0x12: "pitch offset"}


# ---- reading


def current(project: Flp) -> int:
    """The arrangement FL shows when it opens the project."""
    return project.current_arrangement()


def _records(project: Flp, arrangement: int) -> tuple[Event, int, list[bytes]]:
    ev = project._playlist_event(arrangement)
    size = project._record_size(ev.data)
    if size < 60:
        raise FlpError(
            f"this project was saved by FL Studio {project.version or '20 or older'}, whose clips "
            "have no numbers: save it once in FL Studio 21 or newer (when it is open there: "
            "fl_transport action=save)"
        )
    return ev, size, [ev.data[k : k + size] for k in range(0, len(ev.data), size)]


def number(record: bytes) -> int:
    return int(struct.unpack_from("<I", record, CLIP_NUMBER_AT)[0])


def _part(record: bytes, kind: str) -> tuple[float, float] | None:
    """The part of its content a clip plays, None for all of it."""
    raw = record[CLIP_PART_AT : CLIP_PART_AT + 8]
    if raw in (b"\xff" * 8, struct.pack("<ff", -1.0, -1.0)):
        return None
    return struct.unpack("<ii" if kind == "pattern" else "<ff", raw)  # type: ignore[return-value]


def _facts(record: bytes, kinds: dict[int, str], ppq: int) -> dict[str, Any]:
    pos, _, item, length, row = struct.unpack_from("<IHHIH", record)
    kind = "pattern" if item >= PL_BASE else kinds.get(item, "?")
    part = _part(record, kind)
    unit = {"pattern": float(ppq), "audio": 1000.0}.get(kind, 1.0)
    return {
        "number": number(record),
        "track": 500 - row,
        "start": pos / ppq,
        "length": length / ppq,
        "kind": kind,
        "item": item - PL_BASE if item >= PL_BASE else item,
        "muted": bool(struct.unpack_from("<H", record, flp.CLIP_FLAGS_AT)[0] & flp.CLIP_MUTED),
        "from": None if part is None else part[0] / unit,  # beats; seconds for audio
    }


def clips(project: Flp, arrangement: int | None = None) -> list[dict[str, Any]]:
    """Every clip of an arrangement (default: the one FL shows), by start and track."""
    where = current(project) if arrangement is None else arrangement
    kinds = {c.iid: c.kind for c in project.channels()}
    _, _, records = _records(project, where)
    rows = [_facts(r, kinds, project.ppq) for r in records]
    return sorted(rows, key=lambda r: (r["start"], r["track"], r["number"]))


def next_number(project: Flp) -> int:
    """The number the next new clip gets; no two clips of a project share one."""
    last = 0
    for k in range(sum(e.id == flp.PLAYLIST for e in project.events)):
        last = max([last, *(number(r) for r in _records(project, k)[2])])
    return last + 1


Listing = list[dict[int, tuple[Any, ...]]]  # per arrangement: number -> what that clip plays


def _rows(project: Flp, arrangement: int) -> list[tuple[int, tuple[Any, ...]]]:
    """(number, what else tells the clip from others) of each clip, in the order of the file."""
    kinds = {c.iid: c.kind for c in project.channels()}
    out = []
    for record in _records(project, arrangement)[2]:
        r = _facts(record, kinds, project.ppq)
        part = None if r["from"] is None else round(r["from"], 2)
        what = (r["track"], r["start"], r["length"], r["kind"], r["item"], r["muted"], part)
        out.append((r["number"], what))
    return out


def listing(project: Flp) -> Listing:
    return [
        dict(_rows(project, k)) for k in range(sum(e.id == flp.PLAYLIST for e in project.events))
    ]


def keep_numbers(project: Flp, known: Listing, ops: list[Any] | None = None) -> None:
    """Give the clips of `project` the numbers they have in `known`, which `ops` was written from.

    FL counts its clips anew when it loads a project, from 1 after a start and from its last number
    otherwise. The number in a listing then names another clip, or none. A clip that `known` does
    not have (made or changed in FL since) gets a number nobody was told, so that no plan touches
    it unseen."""
    last = top = max((n for part in known for n in part), default=0)
    for k in range(sum(e.id == flp.PLAYLIST for e in project.events)):
        waiting: dict[tuple[Any, ...], list[int]] = {}
        for n, what in (known[k] if k < len(known) else {}).items():
            waiting.setdefault(what, []).append(n)
        rows = _rows(project, k)
        names: dict[int, int] = {}
        for own in (True, False):  # of clips that play the same, each keeps its own number first
            for i, (n, what) in enumerate(rows):
                left = waiting.get(what, [])
                if i not in names and left and (n in left or not own):
                    names[i] = n if own else left[0]
                    left.remove(names[i])
        event, _, records = _records(project, k)
        for i, record in enumerate(records):
            if i not in names:
                last += 1
            new = bytearray(record)
            struct.pack_into("<I", new, CLIP_NUMBER_AT, names.get(i, last))
            records[i] = bytes(new)
        if b"".join(records) != event.data:
            event.data, event.raw = b"".join(records), None
    named = [op.get("clip") for op in ops or () if isinstance(op, dict)]
    ahead = [n for n in named if isinstance(n, int) and n > top]
    if last > top and ahead:
        raise FlpError(
            f"clips were made or changed in FL since they were listed, so clip {max(ahead)} may "
            "not be the one that is meant: list the clips again"
        )


def read_points(data: bytes) -> list[list[float]]:
    """[beat, value 0-1, tension, curve number] of each point in the data of event 234."""
    if len(data) < _HEAD:
        raise FlpError("an automation clip has no point data")
    count = struct.unpack_from("<I", data, _COUNT_AT)[0]
    if _HEAD + count * _POINT.size > len(data):
        raise FlpError("the points of an automation clip run past its data")
    out, beat = [], 0.0
    for k in range(count):
        delta, value, tension, mode = _POINT.unpack_from(data, _HEAD + k * _POINT.size)
        beat += delta
        out.append([beat, value, tension, mode & 0xFF])
    return out


def _mode(curve: int, tension: float) -> int:
    """FL keeps the sign of the tension in the top byte, next to the curve."""
    return curve | (0x01 if tension > 0 else 0xFF if tension < 0 else 0x02) << 24


def _write_points(data: bytes, points: list[list[float]]) -> bytes:
    """`data` with other points. A point that keeps its place and values keeps its bytes."""
    count = struct.unpack_from("<I", data, _COUNT_AT)[0]
    end = _HEAD + count * _POINT.size
    old = read_points(data)
    raw = [data[k : k + _POINT.size] for k in range(_HEAD, end, _POINT.size)]
    known = {(tuple(old[k - 1][:1]) if k else (), tuple(old[k])): raw[k] for k in range(count)}
    body, before = [], None
    for point in points:
        beat, value, tension, curve = point
        same = known.get(((before,) if before is not None else (), tuple(point)))
        body.append(
            same
            or _POINT.pack(
                beat - (before or 0.0),
                value,
                tension,
                0 if before is None else _mode(int(curve), tension),
            )
        )
        before = beat
    return data[:_COUNT_AT] + struct.pack("<I", len(body)) + b"".join(body) + data[end:]


def links(project: Flp) -> dict[int, list[int]]:
    """automation channel id -> the REC ids it moves."""
    out: dict[int, list[int]] = {}
    for ev in project.events:
        if ev.id == LINK and len(ev.data) == _LINK.size:
            _, iid, _, rid, *_ = _LINK.unpack(ev.data)
            out.setdefault(iid, []).append(rid)
    return out


def _effect_name(project: Flp, rid: int) -> tuple[str, flp.Knob] | None:
    """What a knob of one of FL's own effects is called in a target, and the knob."""
    hi, lo = rid >> 16, rid & 0xFFFF
    insert, slot = divmod(hi - project.mixer_ids(), 0x40)
    if lo < flp.PLUGIN_PARAM or not 0 <= insert <= project.last_insert():
        return None
    param = lo - flp.PLUGIN_PARAM
    for name, (effect, knobs) in flp.EFFECT_KNOBS.items():
        held, at, _ = project._insert_effect(insert, effect)
        if held is None or at != slot:
            continue
        for what, knob in knobs.items():
            band = param - knob.param
            if name == "eq" and 0 <= band < flp.EQ2_BANDS:
                return f"insert:{insert}:eq:{band + 1}:{what}", knob
            if name != "eq" and band == 0:
                return f"insert:{insert}:{name}:{what}", knob
    return None


def describe(rid: int) -> str:
    """The target name of a link, in the words `target` takes; `raw:0x...` for the rest."""
    hi, lo = rid >> 16, rid & 0xFFFF
    if _OLD_MIXER <= hi < _OLD_MIXER + 127 * 0x40:
        hi += _MIXER - _OLD_MIXER
    if hi < 0x1000 and lo in _CHANNEL_NAMES:
        return f"channel:{hi}:{_CHANNEL_NAMES[lo]}"
    return flp.describe_automation_id(hi << 16 | lo)


def name_of(project: Flp, rid: int) -> str:
    known = _effect_name(project, rid)
    return known[0] if known else describe(rid)


def target_id(project: Flp, target: str) -> int:
    """The REC id of a target name that `flp.automation_target` knows, as this project counts its
    inserts."""
    text = str(target).strip()
    parts = text.split(":")
    names = {c.name.lower(): c.iid for c in project.channels() if c.name}
    if parts[0].lower() == "channel" and len(parts) > 2:
        last = -2 if parts[-2].lower() == "param" else -1
        name = ":".join(parts[1:last])
        same = [c.iid for c in project.channels() if c.name and c.name.lower() == name.lower()]
        if len(same) > 1:
            raise FlpError(
                f"{len(same)} channels are called {name!r}: name the one you mean by its number, "
                f"as in channel:{same[0]}:{':'.join(parts[last:])} (they are "
                f"{', '.join(map(str, same))})"
            )
    rid = flp.automation_target(text, names, project.effect_slot)[0]
    if _MIXER <= rid >> 16 < _MIXER + 501 * 0x40:
        project.need_insert(((rid >> 16) - _MIXER) // 0x40)
        rid -= (_MIXER - project.mixer_ids()) << 16
    return rid


Scale = tuple[str, Callable[[float], float], Callable[[float], float]]


def _fader_db(position: float) -> float:
    gain = (11.0**position - 1.0) / 10.0
    return -120.0 if gain <= 1e-6 else round(20.0 * math.log10(gain), 2)


def _scale(project: Flp, rids: Iterable[int]) -> Scale:
    """(unit, unit -> knob 0-1, knob 0-1 -> unit) for the targets of one automation clip."""
    rids = list(rids)
    named = [_effect_name(project, r) for r in rids]
    if named and all(named) and len({n[0].rsplit(":", 1)[-1] for n in named if n}) == 1:
        name, knob = named[0]  # type: ignore[misc]
        span = knob.raw_high - knob.raw_low
        return (
            f"{name.rsplit(':', 1)[-1]}, {knob.low:g} to {knob.high:g}",
            lambda v: (knob.raw(flp._within(name, v, knob.low, knob.high)) - knob.raw_low) / span,
            lambda x: float(f"{knob.natural(knob.raw_low + span * x):.4g}"),
        )
    names = [describe(r) for r in rids]
    kinds = {
        ("tempo" if n == "tempo" else n.split(":")[0].replace("master", "insert"))
        + ":"
        + n.rsplit(":", 1)[-1]
        for n in names
    }
    kind = kinds.pop() if len(kinds) == 1 else ""
    if kind == "tempo:tempo":
        return "BPM", lambda v: (v - 10.0) / 512.0, lambda x: round(10.0 + 512.0 * x, 3)
    if kind == "insert:vol":
        return (
            "dB",
            lambda v: 0.0 if v <= -120 else 0.8 * flp.fader_position(v),
            lambda x: _fader_db(x / 0.8),
        )
    if kind in ("insert:pan", "channel:pan"):
        return "-1 to 1", lambda v: (v + 1.0) / 2.0, lambda x: round(2.0 * x - 1.0, 4)
    if kind == "insert:stereo":
        return "-1 to 1", lambda v: (1.0 - v) / 2.0, lambda x: round(1.0 - 2.0 * x, 4)
    return "0 to 1", lambda v: v, lambda x: round(x, 5)


def _channel_events(project: Flp, iid: int) -> list[Event]:
    s, e = project._channel_spans()[iid]
    return project.events[s:e]


def _reach(project: Flp, iid: int) -> tuple[float, float]:
    """The lowest and the highest knob position an automation clip can set (its Min and Max)."""
    ev = next((e for e in _channel_events(project, iid) if e.id == flp.CHAN_LEVELS), None)
    if ev is None or len(ev.data) < 8:
        return 0.0, 1.0
    low, high = struct.unpack_from("<ii", ev.data)
    return low / 12800, high / 12800


def _to_value(scale: Scale, reach: tuple[float, float], given: Any) -> float:
    unit, inward, outward = scale
    try:
        wanted = float(given)
        knob = inward(wanted)
    except (TypeError, ValueError, OverflowError):
        raise FlpError(f"{given!r} is not a value ({unit})") from None
    low, high = reach
    value = (knob - low) / (high - low) if high != low else math.nan
    if not -1e-6 <= value <= 1 + 1e-6:
        raise FlpError(f"{given!r} is outside this clip's range, {outward(low)} to {outward(high)}")
    return min(1.0, max(0.0, value))


def _from_value(scale: Scale, reach: tuple[float, float], value: float) -> float:
    return scale[2](reach[0] + (reach[1] - reach[0]) * value)


def automation_clips(project: Flp) -> list[dict[str, Any]]:
    """Every automation clip with its targets and its points in the unit of the target."""
    linked = links(project)
    out = []
    for ch in project.channels():
        if ch.kind != "automation":
            continue
        ev = next((e for e in _channel_events(project, ch.iid) if e.id == POINTS), None)
        if ev is None:
            continue
        scale, reach = _scale(project, linked.get(ch.iid, ())), _reach(project, ch.iid)
        out.append(
            {
                "channel": ch.iid,
                "name": ch.name,
                "targets": [name_of(project, r) for r in linked.get(ch.iid, ())],
                "unit": scale[0],
                "points": [
                    [round(b, 4), _from_value(scale, reach, v), round(t, 4), _curve_name(c)]
                    for b, v, t, c in read_points(ev.data)
                ],
            }
        )
    return out


def tempo(project: Flp, arrangement: int | None = None) -> list[tuple[int, float]]:
    """The tempo that automation clips play, as (tick, bpm) steps. A ramp is cut into eighths of a
    beat, each at the tempo of its middle; a bent one counts as straight."""
    linked, kinds = links(project), {c.iid: c.kind for c in project.channels()}
    scale = _scale(project, [flp.REC_TEMPO])  # whatever else the clip moves
    curves = {}
    for iid in (i for i, kind in kinds.items() if kind == "automation"):
        ev = next((e for e in _channel_events(project, iid) if e.id == POINTS), None)
        if ev is not None and flp.REC_TEMPO in linked.get(iid, ()):
            reach = _reach(project, iid)
            curves[iid] = [
                [b, _from_value(scale, reach, v), t, _curve_name(c)]
                for b, v, t, c in read_points(ev.data)
            ]
    if not curves:
        return []
    data = project._playlist_event(arrangement).data
    size = project._record_size(data)
    rows = [  # the records of FL 20 end before the number of the clip
        _facts(data[k : k + size].ljust(60, b"\0"), kinds, project.ppq)
        for k in range(0, len(data), size)
    ]
    steps = []
    for clip in sorted(rows, key=lambda r: (r["start"], r["track"], r["number"])):
        points = curves.get(clip["item"]) if clip["kind"] == "automation" else None
        if not points or clip["muted"]:
            continue
        first = clip["from"] or 0.0

        def at(beat: float, points: list[Any] = points) -> float:
            for (b0, low, *_), (b1, high, _, curve) in zip(points, points[1:], strict=False):
                if beat < b1:
                    share = 0.0 if curve == "hold" or beat < b0 else (beat - b0) / (b1 - b0)
                    return float(low + share * (high - low))
            return float(points[-1][1])

        cells = max(1, round(8 * clip["length"]))
        for k in range(cells):
            beat = clip["length"] * k / cells
            bpm = at(first + beat + clip["length"] / cells / 2)
            steps.append((round((clip["start"] + beat) * project.ppq), bpm))
        end = clip["start"] + clip["length"]
        steps.append((round(end * project.ppq), at(first + clip["length"])))
    return [s for k, s in enumerate(steps) if not k or s[1] != steps[k - 1][1]]


def _several(op: dict[str, Any], key: str) -> list[Any]:
    given = op.get(key)
    if given is None:
        return []
    if not isinstance(given, list):
        raise FlpError(f"{key} must be a list, not {given!r}")
    return given


def _curve_name(curve: float) -> str:
    return CURVES[int(curve)] if curve < len(CURVES) else str(int(curve))


def state(project: Flp) -> dict[str, Any]:
    """What the edits here can change, in a form that compares a file with what FL saved of it."""
    where = current(project)
    rows = [
        (
            r["track"],
            round(r["start"] * project.ppq),
            round(r["length"] * project.ppq),
            r["kind"],
            r["item"],
            r["muted"],
            None if r["from"] is None else round(r["from"], 2),
        )
        for r in clips(project, where)
    ]
    points = {}
    for ch in project.channels():
        if ch.kind == "automation":
            ev = next((e for e in _channel_events(project, ch.iid) if e.id == POINTS), None)
            if ev is not None:
                points[ch.iid] = [
                    (round(b, 3), round(v, 4), round(t, 3), c)
                    for b, v, t, c in read_points(ev.data)
                ]
    lanes = {(row["pattern"], row["id"]): row["points"] for row in project.automation()}
    return {
        "clips": sorted(rows, key=str),
        "points": points,
        "lanes": lanes,
        "links": links(project),
    }


# ---- editing


class _Edit:
    """One run of edits on a project in memory."""

    def __init__(self, project: Flp) -> None:
        self.project = project
        self.where = current(project)
        self.ppq = project.ppq
        self.event, self.size, self.records = _records(project, self.where)
        self.notes: list[str] = []

    # -- helpers

    def kinds(self) -> dict[int, str]:
        return {c.iid: c.kind for c in self.project.channels()}

    def ticks(self, beats: Any, what: str, least: int = 0) -> int:
        try:
            n = round(float(beats) * self.ppq)
        except (TypeError, ValueError, OverflowError):
            raise FlpError(f"{what} must be a number of beats, not {beats!r}") from None
        if not least <= n < 2**31:
            raise FlpError(f"{what} {beats!r} is out of range")
        return n

    def find(self, op: dict[str, Any]) -> int:
        wanted = op.get("clip")
        for k, record in enumerate(self.records):
            if number(record) == wanted and not isinstance(wanted, bool):
                return k
        for k in range(sum(e.id == flp.PLAYLIST for e in self.project.events)):
            if k != self.where and wanted in map(number, _records(self.project, k)[2]):
                raise FlpError(
                    f"clip {wanted} is in arrangement {k + 1}, and FL shows arrangement "
                    f"{self.where + 1}: open that one in FL's playlist first"
                )
        raise FlpError(f"no playlist clip has the number {wanted!r}: list the clips again")

    def next_number(self) -> int:
        self.store()
        return next_number(self.project)

    def track(self, given: Any) -> int:
        if isinstance(given, bool) or not isinstance(given, int) or not 1 <= given <= 500:
            raise FlpError(f"track must be 1-500, not {given!r}")
        return 500 - given

    def store(self) -> None:
        data = b"".join(self.records)
        if data != self.event.data:
            self.event.data, self.event.raw = data, None

    def cut(self, record: bytes, start: int, end: int) -> bytes:
        """The record playing its content from `start` to `end`, in ticks from where the clip's
        content starts now. Position and length are the caller's."""
        facts = _facts(record, self.kinds(), self.ppq)
        kind = facts["kind"]
        length = struct.unpack_from("<I", record, 8)[0]
        part = _part(record, kind)
        if kind == "pattern":
            begin = int(part[0]) if part else 0
            if begin + start < 0:
                raise FlpError("the clip has nothing before the start of its pattern")
            raw = struct.pack("<ii", begin + start, begin + end)
        elif kind == "automation":
            first = part[0] if part else 0.0
            if first + start / self.ppq < -SAME:
                raise FlpError("the clip has nothing before its first automation point")
            raw = struct.pack("<ff", first + start / self.ppq, first + end / self.ppq)
        elif kind == "audio":
            first, rate = self.audio_rate(record, part, length)
            if first + start * rate < -0.5:
                raise FlpError("the audio clip has nothing before the start of its file")
            raw = struct.pack("<ff", max(0.0, first + start * rate), first + end * rate)
        else:
            raise FlpError(f"clips of a {kind} channel cannot be cut here")
        return record[:CLIP_PART_AT] + raw + record[CLIP_PART_AT + 8 :]

    def audio_rate(
        self, record: bytes, part: tuple[float, float] | None, length: int
    ) -> tuple[float, float]:
        """(where the clip starts in its file, file milliseconds for one tick)."""
        project = self.project
        moving = any(rid == flp.REC_TEMPO for rids in links(project).values() for rid in rids)
        if moving or any(row["id"] == flp.REC_TEMPO for row in project.automation()):
            raise FlpError("the tempo of this project moves: cut its audio clips in FL Studio")
        if part is not None:
            return part[0], (part[1] - part[0]) / length
        iid = struct.unpack_from("<H", record, 6)[0]
        path = next(
            (flp._text(e.data) for e in _channel_events(project, iid) if e.id == flp.SAMPLE_PATH),
            "",
        )
        plain = 60_000.0 / (self.ppq * project.tempo)
        try:
            whole = 1000.0 * flp._sample_seconds(str(wine.from_fl(path)))
        except (FlpError, OSError, EOFError, ValueError):
            whole = 0.0
        if not whole or abs(whole - length * plain) > max(20.0, 0.02 * whole):
            raise FlpError(
                "this audio clip is stretched, or its file cannot be read, so the cut cannot be "
                "worked out: cut it once in FL Studio"
            )
        return 0.0, plain

    # -- playlist clips

    def move(self, op: dict[str, Any]) -> str:
        k = self.find(op)
        record = bytearray(self.records[k])
        if "at" not in op and "track" not in op:
            raise FlpError("move needs at (beats), track or both")
        if "at" in op:
            struct.pack_into("<I", record, 0, self.ticks(op["at"], "at"))
        if "track" in op:
            struct.pack_into("<H", record, 12, self.track(op["track"]))
        self.records[k] = bytes(record)
        return self.where_is(self.records[k])

    def trim(self, op: dict[str, Any]) -> str:
        """`start` cuts or extends the left edge, `length` sets how long the clip then is."""
        k = self.find(op)
        record = self.records[k]
        pos, length = (struct.unpack_from("<I", record, at)[0] for at in (0, 8))
        if "start" not in op and "length" not in op:
            raise FlpError("trim needs start (beats in the song), length or both")
        start = self.ticks(op["start"], "start") if "start" in op else pos
        new = (
            self.ticks(op["length"], "length", 1)
            if "length" in op
            else pos + length - start  # the right edge stays
        )
        if new < 1:
            raise FlpError("the new start is behind the end of the clip")
        cut = bytearray(self.cut(record, start - pos, start - pos + new))
        struct.pack_into("<I", cut, 0, start)
        struct.pack_into("<I", cut, 8, new)
        self.records[k] = bytes(cut)
        return self.where_is(self.records[k])

    def split(self, op: dict[str, Any]) -> str:
        k = self.find(op)
        record = self.records[k]
        pos, length = (struct.unpack_from("<I", record, at)[0] for at in (0, 8))
        at = self.ticks(op.get("at"), "at") - pos
        if not 0 < at < length:
            raise FlpError(
                f"split needs at between {pos / self.ppq:g} and {(pos + length) / self.ppq:g}"
            )
        left = bytearray(self.cut(record, 0, at))
        right = bytearray(self.cut(record, at, length))
        struct.pack_into("<I", left, 8, at)
        struct.pack_into("<I", right, 0, pos + at)
        struct.pack_into("<I", right, 8, length - at)
        struct.pack_into("<I", right, CLIP_NUMBER_AT, self.next_number())
        self.records[k : k + 1] = [bytes(left), bytes(right)]
        return f"{self.where_is(bytes(left))}; {self.where_is(bytes(right))}"

    def mute(self, op: dict[str, Any]) -> str:
        k = self.find(op)
        record = bytearray(self.records[k])
        flags = struct.unpack_from("<H", record, flp.CLIP_FLAGS_AT)[0]
        on = op.get("on", True)
        if not isinstance(on, bool):
            raise FlpError("on must be true (muted) or false")
        flags = flags | flp.CLIP_MUTED if on else flags & ~flp.CLIP_MUTED
        struct.pack_into("<H", record, flp.CLIP_FLAGS_AT, flags)
        self.records[k] = bytes(record)
        return f"{self.where_is(self.records[k])}, {'muted' if on else 'plays'}"

    def remove(self, op: dict[str, Any]) -> str:
        return "removed " + self.where_is(self.records.pop(self.find(op)))

    def copy(self, op: dict[str, Any]) -> str:
        k = self.find(op)
        record = bytearray(self.records[k])
        struct.pack_into("<I", record, 0, self.ticks(op.get("at"), "at"))
        if "track" in op:
            struct.pack_into("<H", record, 12, self.track(op["track"]))
        struct.pack_into("<H", record, CLIP_GROUP_AT, 0)  # not grouped with the original
        struct.pack_into("<I", record, CLIP_NUMBER_AT, self.next_number())
        self.records.append(bytes(record))
        return self.where_is(self.records[-1])

    def place(self, op: dict[str, Any]) -> str:
        """A clip of a pattern, by number or name."""
        iid = self.pattern(op.get("pattern"))
        whole = self.pattern_length(iid)
        length = whole if op.get("length") is None else self.ticks(op["length"], "length", 1)
        record = flp._clip_record(
            self.size,
            self.ticks(op.get("at"), "at"),
            PL_BASE + iid,
            length,
            500 - self.track(op.get("track", 1)),
            self.next_number(),
            seed=next((r for r in self.records if flp._is_whole_pattern(r)), None),
        )
        if length != whole:  # a clip of the whole pattern plays all of it, however short it is
            record = self.cut(record, 0, length)
        self.records.append(record)
        return self.where_is(record)

    def pattern(self, given: Any) -> int:
        known = self.project.patterns()
        if isinstance(given, int) and given in known:
            return given
        named = [i for i, p in known.items() if p["name"] and p["name"] == given]
        if len(named) != 1:
            why = "several patterns have the name" if named else "no pattern has the number or name"
            raise FlpError(f"{why} {given!r}")
        return named[0]

    def pattern_length(self, iid: int) -> int:
        ends = [0]
        for s, e in self.project._pattern_blocks()[iid]["notes"]:
            for ev in self.project.events[s:e]:
                if ev.id == flp.NOTES:
                    ends += [
                        pos + length
                        for pos, _, _, length, *_ in flp.NOTE.iter_unpack(
                            ev.data[: len(ev.data) // flp.NOTE.size * flp.NOTE.size]
                        )
                    ]
        beats, unit = self.project.own_signature()  # the markers of the playlist do not count
        bar = max(1, 4 * self.ppq * beats // unit)
        return -(-max(1, *ends) // bar) * bar

    def where_is(self, record: bytes) -> str:
        f = _facts(record, self.kinds(), self.ppq)
        return (
            f"clip {f['number']}: {f['kind']} {f['item']} on track {f['track']}, "
            f"beat {f['start']:g} to {f['start'] + f['length']:g}"
        )

    # -- automation

    def automation(self, given: Any) -> int:
        """The channel id of an automation clip, by id or name."""
        known = {c.iid: c.name for c in self.project.channels() if c.kind == "automation"}
        if isinstance(given, int) and not isinstance(given, bool) and given in known:
            return given
        named = [i for i, name in known.items() if name and name == given]
        if len(named) != 1:
            why = "several automation clips have" if named else "no automation clip has"
            raise FlpError(f"{why} the name or channel {given!r}")
        return named[0]

    def points(self, op: dict[str, Any]) -> str:
        """Set, remove or replace the points of an automation clip."""
        iid = self.automation(op.get("channel"))
        ev = next((e for e in _channel_events(self.project, iid) if e.id == POINTS), None)
        if ev is None:
            raise FlpError(f"automation clip {iid} has no points in this file")
        scale = _scale(self.project, links(self.project).get(iid, ()))
        reach = _reach(self.project, iid)
        new, gone, changed = (_several(op, k) for k in ("replace", "remove", "set"))
        if not (new or gone or changed):
            raise FlpError("points needs set, remove or replace")
        now = read_points(ev.data)
        end = max((p[0] for p in now), default=0.0)
        if new:
            now = []
            for given in new:
                now = self.set_point(now, given, scale, reach)
        for beat in gone:
            at = self.beat(beat)
            kept = [p for p in now if abs(p[0] - at) > 0.002]
            if len(kept) == len(now):
                raise FlpError(f"there is no automation point at beat {beat!r}")
            now = kept
        for given in changed:
            now = self.set_point(now, given, scale, reach)
        if now and now[0][0] > SAME:
            self.notes.append(
                f"FL starts an automation clip at beat 0: automation {iid} holds the value of its "
                f"first point, at beat {now[0][0]:g}, from there"
            )
        now = self.whole(now)
        if len(now) > MAX_POINTS:
            raise FlpError(f"an automation clip takes at most {MAX_POINTS} points here")
        data = _write_points(ev.data, now)
        if data != ev.data:
            ev.data, ev.raw = data, None
        if abs(end - now[-1][0]) > SAME:
            self.follow(iid, now[-1][0])
        return f"automation {iid}: {len(now)} points, beat 0 to {now[-1][0]:g}"

    @staticmethod
    def beat(given: Any) -> float:
        try:
            at = float(given)
        except (TypeError, ValueError):
            at = -1.0
        if not 0 <= at < 1e6:
            raise FlpError(f"{given!r} is not a beat inside the automation clip")
        return at

    def set_point(
        self,
        points: list[list[float]],
        given: Any,
        scale: Scale,
        reach: tuple[float, float],
    ) -> list[list[float]]:
        """`given` is [beat, value], [beat, value, tension] or [beat, value, tension, curve]."""
        if not isinstance(given, list | tuple) or not 2 <= len(given) <= 4:
            raise FlpError(f"an automation point is [beat, value, tension, curve], not {given!r}")
        at = self.beat(given[0])
        value = _to_value(scale, reach, given[1])
        old = next((p for p in points if abs(p[0] - at) <= 0.002), None)
        tension = old[2] if old else 0.0
        curve = old[3] if old else 0
        if len(given) > 2 and given[2] is not None:
            tension = flp._within("tension", given[2], -1, 1)
        if len(given) > 3 and given[3] is not None:
            name = str(given[3]).strip().lower()
            if name not in CURVES:
                raise FlpError(f"unknown curve {given[3]!r}: use {', '.join(CURVES)}")
            curve = CURVES.index(name)
        if at <= SAME and (curve or tension) and len(given) > 2:
            self.notes.append(
                "a curve shapes the way up to its point, so the one at beat 0 does nothing: give "
                "it to the next point"
            )
        new = [old[0] if old else at, value, tension, curve]
        return sorted([p for p in points if p is not old] + [new], key=lambda p: p[0])

    @staticmethod
    def whole(points: list[list[float]]) -> list[list[float]]:
        """FL starts every automation clip with a point at beat 0 and has at least two points."""
        if not points:
            raise FlpError("an automation clip needs at least one point")
        if points[0][0] > SAME:
            points = [[0.0, points[0][1], 0.0, 0], *points]
        if len(points) == 1:
            points = [points[0], [points[0][0] + 4.0, points[0][1], 0.0, 0]]
        return points

    def follow(self, iid: int, end: float) -> None:
        """A playlist clip that shows the whole automation is as long as the automation."""
        for k, record in enumerate(self.records):
            if struct.unpack_from("<H", record, 6)[0] != iid:
                continue
            part = _part(record, "automation")
            if part is None:
                new = bytearray(record)
                struct.pack_into("<I", new, 8, max(1, round(end * self.ppq)))
                self.records[k] = bytes(new)
            elif part[1] < end - SAME:
                self.notes.append(
                    f"clip {number(record)} shows beat {part[0]:g} to {part[1]:g} of it: trim the "
                    "clip to hear the rest"
                )

    def automate(self, op: dict[str, Any]) -> str:
        """A new automation clip for a target, placed in the playlist."""
        project = self.project
        rid = target_id(project, op.get("target", ""))
        scale = _scale(project, [rid])
        if any(rid in rids for rids in links(project).values()) or any(
            row["id"] == rid for row in project.automation()
        ):
            self.notes.append(
                f"other automation moves {name_of(project, rid)} too: do not let both play at one "
                "time"
            )
        now: list[list[float]] = []
        for given in _several(op, "points"):
            now = self.set_point(now, given, scale, (0.0, 1.0))
        now = self.whole(now)
        start = self.ticks(op.get("at", 0), "at")
        tracks = [500 - struct.unpack_from("<H", r, 12)[0] for r in self.records]
        track = 500 - self.track(op.get("track", min(500, max(tracks, default=0) + 1)))
        name = str(op.get("name") or f"{name_of(project, rid)} automation")[:100]
        self.store()  # the channel is added to the event list, which must hold the clips so far
        iid = self.new_channel(name, _write_points(_blank_points(), now))
        self.link(iid, rid)
        length = max(1, round(now[-1][0] * self.ppq))
        record = flp._clip_record(self.size, start, iid, length, track, self.next_number())
        self.records.append(record)
        return f"{self.where_is(record)}, moves {name_of(project, rid)}"

    def new_channel(self, name: str, points: bytes) -> int:
        project = self.project
        order = ("automation", "sampler", "audio", "plugin")
        seeds = sorted((order.index(c.kind), c.iid) for c in project.channels() if c.kind in order)
        if not seeds:
            raise FlpError("the project needs a channel to build a new automation clip from")
        seed = seeds[0][1]
        own = {e.id for e in _channel_events(project, seed)}
        updates: list[tuple[int, bytes, int | None]] = [
            (flp.CHAN_TYPE, b"\x05", None),
            (POINTS, points, 32),
        ]
        updates += [(i, bytes.fromhex(v), None) for i, v in _CHANNEL.items() if i in own]
        return project._clone_channel_block(
            seed, name, 0, _COLOR, updates=updates, drop_ids=own - _CHANNEL_IDS, fresh=True
        )

    def link(self, iid: int, rid: int) -> None:
        events = self.project.events
        first = next(k for k, e in enumerate(events) if e.id == flp.NEW_CHAN)
        last = max((k for k in range(first) if events[k].id in (LINK, 226)), default=first - 1)
        events.insert(last + 1, Event(LINK, _LINK.pack(0, iid, 0, rid, *_LINK_END)))


def _blank_points() -> bytes:
    return _POINTS_HEAD + struct.pack("<I", 0) + _POINTS_TAIL


OPS = ("move", "trim", "split", "mute", "remove", "copy", "place", "points", "automate")
_FIELDS = {
    "move": {"clip", "at", "track"},
    "trim": {"clip", "start", "length"},
    "split": {"clip", "at"},
    "mute": {"clip", "on"},
    "remove": {"clip"},
    "copy": {"clip", "at", "track"},
    "place": {"pattern", "at", "length", "track"},
    "points": {"channel", "set", "remove", "replace"},
    "automate": {"target", "points", "at", "track", "name"},
}


def edit(project: Flp, ops: list[dict[str, Any]]) -> dict[str, Any]:
    """Run `ops` in order on `project` in memory. The first one that cannot be done raises, and
    the caller must not write the project then."""
    if not isinstance(ops, list) or not ops:
        raise FlpError("the plan is a list of edits: [{'op': 'move', 'clip': 3, 'at': 16}]")
    run = _Edit(project)
    done = []
    for k, op in enumerate(ops, 1):
        name = op.get("op") if isinstance(op, dict) else None
        if not isinstance(name, str) or name not in _FIELDS:
            raise FlpError(f"edit {k}: op must be one of {', '.join(OPS)}")
        extra = sorted(op.keys() - _FIELDS[name] - {"op"})
        if extra:
            takes = ", ".join(sorted(_FIELDS[name]))
            raise FlpError(f"edit {k} ({name}) does not take {', '.join(extra)}: it takes {takes}")
        try:
            done.append(f"{name}: {getattr(run, name)(op)}")
        except FlpError as exc:
            raise FlpError(f"edit {k} ({name}): {exc}") from None
        run.store()
    return {"done": done, **({"notes": run.notes} if run.notes else {})}


def untouched(before: bytes, after: bytes) -> dict[str, int]:
    """Prove from the bytes of two files that only clips and automation differ, and count what
    does. Everything else must be there, in order and byte for byte."""
    old, new = Flp.parse(before), Flp.parse(after)
    seen = {"playlists": 0, "point_lists": 0, "new_channels": 0, "new_links": 0}
    have = set(old._channel_spans())
    spans = new._channel_spans()
    added = {iid: spans[iid] for iid in spans.keys() - have}
    skip = {k for s, e in added.values() for k in range(s, e)}
    seen["new_channels"] = len(added)
    left = [
        e
        for k, e in enumerate(new.events)
        if k not in skip and not (e.id == LINK and _LINK.unpack(e.data)[1] in added)
    ]
    seen["new_links"] = len(new.events) - len(skip) - len(left)
    if len(left) != len(old.events):
        raise FlpError("the edit changed the number of events outside clips and automation")
    for a, b in zip(old.events, left, strict=True):
        if a.encode() == b.encode():
            continue
        if a.id != b.id or a.id not in (flp.PLAYLIST, POINTS):
            raise FlpError(f"the edit changed event {a.id}, which is neither clip nor automation")
        seen["playlists" if a.id == flp.PLAYLIST else "point_lists"] += 1
    count = struct.pack("<H", struct.unpack("<H", old.header[10:12])[0] + len(added))
    if new.header != old.header[:10] + count + old.header[12:]:
        raise FlpError("the edit changed the header of the project")
    return seen


def load(path: str | Path) -> tuple[bytes, Flp]:
    raw = paths.read_whole(path)
    return raw, Flp.parse(raw)
