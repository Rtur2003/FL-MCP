"""Key a Fruity Limiter's compressor from another mixer track.

FL's scripting API cannot choose a plugin's sidechain input. A preset file can: Fruity Limiter
keeps the input number in its state, FL lists a new file in the user's preset folder at once, and
a script can step to it. A preset replaces the limiter's parameters, so they are read first and
written back after. Measured on FL Studio 25.2.5 (docs/FL_STUDIO_NOTES.md, section 7).
"""

from __future__ import annotations

import bisect
import math
import re
import statistics
import struct
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fl_mcp import flp, paths, units
from fl_mcp.bridge import FLError
from fl_mcp.mixing import amplitude
from fl_mcp.produce import send

Call = Callable[[dict[str, Any]], Any]

LIMITER = "Fruity Limiter"
PARAMS = 18
DUCK = "Comp threshold=-24dB, Comp ratio=4:1, Comp attack time=1ms, Comp release time=150ms"
COMP = {8: "threshold", 9: "ratio", 11: "attack", 12: "release"}

# A preset file laid out as FL's own limiter presets are. The version text and the wrapper block
# are theirs and must stay as they are: a file with a newer version text, or without one of the
# two, made FL replace the limiter with an empty Fruity Wrapper and keep the file open.
_HEAD = struct.pack("<4sIHHH", b"FLhd", 6, flp.FST_FORMAT, 7, 96)
_VERSION = b"7.0.2\0"
_WRAPPER = bytes.fromhex(
    "00000000000000000200000000000000410000009892e800cce5e800"
    "01c0f6002074c300ba000000b60000002e02000041010000"
)
# The limiter's default state as FL saves it in a project: a layout number, two banks of the 18
# parameters, then flags. The last int32 is the sidechain input, 0 for none.
_LAYOUT = 7
_BANK = (1000, 1000, 1000, 1115, 3, 5000, 3, 2882, 1000, 0, 0, 0, 6666, 1, 650, 1000, 0, 4187)
# Noise release time is kept in ten-thousandths. Each preset gets its own value there, so reading
# that parameter says which preset FL has applied, whatever name FL reports for it.
_MARK = 17


def preset_name(n: int) -> str:
    return f"FL-MCP sidechain {n}" if n else "FL-MCP sidechain off"


def mark(n: int) -> float:
    """What Noise release time reads while the preset for input `n` is loaded."""
    return (4300 + n) / 10000


def state(n: int = 0, bank: Sequence[int] = _BANK) -> bytes:
    """A Fruity Limiter that listens to sidechain input `n`, at its default settings."""
    head = struct.pack("<37i", _LAYOUT, *bank, *bank)
    return head + struct.pack("<5i", 50, 0, 0x01010101, 0, n) + b"\0"


def preset_file(n: int) -> bytes:
    """A Fruity Limiter preset at its default settings that listens to sidechain input `n`.

    Input 0 is none: the compressor then follows the track's own signal."""
    if not 0 <= n <= 125:
        raise ValueError("a sidechain input is 1 to 125, or 0 for none")
    bank = list(_BANK)
    bank[_MARK] = 4300 + n
    events = (
        (199, _VERSION),
        (flp.PLUGIN_NAME, LIMITER.encode("ascii") + b"\0"),
        (flp.PLUGIN_FLAGS, _WRAPPER),
        (flp.PLUGIN_PARAMS, state(n, bank)),
    )
    body = b"".join(flp.Event(eid, data).encode() for eid, data in events)
    return _HEAD + b"FLdt" + struct.pack("<I", len(body)) + body


def folder() -> Path:
    """Where FL looks for the user's own Fruity Limiter presets."""
    return paths.fl_user_dir() / "Presets" / "Plugin presets" / "Effects" / LIMITER


def ensure_preset(n: int, where: Path | None = None) -> Path:
    path = (where or folder()) / f"{preset_name(n)}.fst"
    raw = preset_file(n)
    if not path.is_file() or path.read_bytes() != raw:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return path


def limiter_slot(call: Call, track: int) -> int | None:
    """The first effect slot of a mixer track that holds a Fruity Limiter."""
    start: int | None = 0
    while start is not None:
        out = call({"o": "list", "k": "plugins", "s": start, "n": 60, "a": 1})
        for _, at, index, slot, plugin, *_ in out["rows"]:
            if at == "m" and index == track and plugin == LIMITER:
                return int(slot)
        start = out.get("next")
    return None


def _feeds(call: Call, ref: dict[str, Any]) -> list[int]:
    """The tracks routed into this one, in the order FL numbers them as sidechain inputs."""
    return sorted(int(row[0]) for row in call({**ref, "a": "io"}).get("in_tracks") or [])


def _values(call: Call, ref: dict[str, Any]) -> list[float]:
    track, slot = ref["i"], ref["s"]
    got = call(
        {
            "o": "call",
            "x": 1,  # as FL holds them: they are written back after the preset
            "c": [["plugins.getParamValue", p, track, slot, False] for p in range(PARAMS)],
        }
    )
    return [float(v) for v in got]


def _applied(call: Call, ref: dict[str, Any], n: int, sleep: Callable[[float], None], tries: int):
    """FL applies a preset after the request that stepped to it: wait until its mark shows."""
    for _ in range(tries):
        (now,) = call(
            {"o": "call", "c": [["plugins.getParamValue", _MARK, ref["i"], ref["s"], False]]}
        )
        if isinstance(now, (int, float)) and abs(now - mark(n)) < 4e-5:
            return True
        sleep(0.03)
    return False


def _load(call: Call, ref: dict[str, Any], n: int, sleep: Callable[[float], None]) -> None:
    name = preset_name(n)
    try:
        call({**ref, "a": "preset", "q": name})
        if _applied(call, ref, n, sleep, 40):
            return
    except FLError as exc:
        if "no preset matches" in str(exc) or "no internal presets" in str(exc):
            raise ValueError(
                f"FL Studio does not list the preset '{name}' that was written to {folder()}: "
                "is that the user data folder of the FL Studio that is running?"
            ) from None
    # the name FL reports for the current preset cannot be trusted here: walk the whole list
    count = int(call({**ref, "a": "preset", "d": 0}).get("count") or 0)
    for _ in range(count):
        call({**ref, "a": "preset", "d": 1})
        if _applied(call, ref, n, sleep, 4):
            return
    raise ValueError(
        f"the preset '{name}' did not load on mixer track {ref['i']}. Presets were stepped "
        "through, so the limiter's sidechain input may have changed: check it in the plugin"
    )


def _put_back(
    call: Call, ref: dict[str, Any], before: list[float], sleep: Callable[[float], None]
) -> bool:
    """Write back the parameters the preset replaced. True when all of them read as before."""
    for _ in range(3):
        now = _values(call, ref)
        moved = [{"p": p, "v": v} for p, v in enumerate(before) if abs(v - now[p]) > 1e-6]
        if not moved:
            return True
        call({**ref, "a": "many", "set": moved})
        sleep(0.05)
    return False


def _route(call: Call, source: int, target: int, on: bool) -> None:
    ops = [{"o": "call", "c": [["mixer.setRouteTo", source, target, on, True]]}]
    if on:
        ops.append({"o": "call", "c": [["mixer.setRouteToLevel", source, target, 0.0]]})
    ops.append({"o": "call", "c": [["mixer.afterRoutingChanged"]]})
    send(call, ops, f"mix.sidechain {source}->{target}")


def _number(text: Any) -> float | None:
    hit = re.search(r"-?\d+(?:\.\d+)?", str(text or ""))
    return float(hit.group()) if hit else None


def key(
    call: Call,
    source: int,
    target: int,
    *,
    duck: bool = False,
    load: Callable[[int], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    where: Path | None = None,
) -> dict[str, Any]:
    """Make mixer track `source` the sidechain input of the Fruity Limiter on `target`.

    The route is made at level 0 when there is none. `load` adds a limiter to a track that has
    none; a limiter added here, or `duck`, gets starting values that duck audibly. Source 0
    takes the input away again and leaves the routes as they are."""
    if source < 0 or target < 1 or source == target:
        raise ValueError(
            "sidechain needs two different insert tracks, for example '1->5'; '0->5' turns it off"
        )
    slot, loaded = limiter_slot(call, target), False
    if slot is None and source and load is not None:
        load(target)
        slot, loaded = limiter_slot(call, target), True
    if slot is None:
        raise ValueError(
            f"mixer track {target} has no {LIMITER}: load one with fl_ui action=load "
            f"query='{LIMITER}' index={target}, then repeat"
        )
    ref = {"o": "param", "t": "mixer", "i": target, "s": slot}
    feeds, route, moved = _feeds(call, ref), "kept", []
    n = sorted({*feeds, source}).index(source) + 1 if source else 0
    ensure_preset(n, where)  # first: when the file cannot be written, nothing has changed yet
    if source and source not in feeds:
        moved = [t for t in feeds if t > source]
        _route(call, source, target, True)
        feeds, route = _feeds(call, ref), "made at level 0"
        if source not in feeds:
            raise ValueError(f"FL Studio did not route track {source} to track {target}")
        n = feeds.index(source) + 1
    before: list[float] = []
    try:
        before = _values(call, ref)
        if abs(before[_MARK] - mark(n)) < 4e-5:
            # the mark must not read as arrived before the preset has: move it off first
            call({**ref, "a": "many", "set": [{"p": _MARK, "v": _BANK[_MARK] / 10000}]})
        _load(call, ref, n, sleep)
    except Exception:
        if before:
            _put_back(call, ref, before, sleep)
        if route != "kept":
            _route(call, source, target, False)
        raise
    restored = _put_back(call, ref, before, sleep)
    if source and (duck or loaded):
        call({**ref, "a": "many", "set": units.parse_settings(DUCK)})
    rows = {r[0]: r for r in call({**ref, "a": "list", "st": 0, "n": PARAMS}).get("rows") or []}
    comp = {name: rows[p][3] for p, name in COMP.items() if p in rows}
    out: dict[str, Any] = {
        "sidechain": {"from": source, "to": target, "slot": slot, "input": n},
        "route": route,
        "limiter": "loaded" if loaded else "kept",
        "comp": comp,
    }
    notes = []
    if moved:
        notes.append(
            f"the new route renumbered the inputs of track {target}: tracks "
            f"{', '.join(map(str, moved))} moved up by one, so another sidechained plugin on "
            "that track now listens to a different track"
        )
    if not restored:
        notes.append("some of the limiter's parameters did not read back as before: check them")
    ratio, threshold = _number(comp.get("ratio")), _number(comp.get("threshold"))
    if not source:
        notes.append("the compressor follows the track's own signal again; routes were left alone")
    elif (ratio is not None and ratio <= 1.0) or (threshold is not None and threshold >= 0.0):
        notes.append(
            "the compressor is not working yet: lower Comp threshold and raise Comp ratio with "
            "fl_param, or repeat with apply=true for starting values"
        )
    else:
        notes.append(f"measure the dip with fl_mix action=meter targets='{source}->{target}'")
    out["note"] = "; ".join(notes)
    return out


def _db(value: float) -> float:
    return 20.0 * math.log10(max(value, 1e-6))


# a trigger whose loudest reading is under this (dBFS) may never have reached the compressor
QUIET_DB = -30.0

# the limiter's release and the meter's fall from the keyed pass would read as a duck
SETTLE_S = 0.3


def _dips(
    keyed: list[tuple[int, float, float]], free: list[tuple[int, float, float]], near: int
) -> tuple[list[float], list[float], float]:
    """Target level without the key minus with it, at the same song positions.

    Returns the differences where the source was loud (within 6 dB of its loudest), where it
    was quiet (20 dB under), and the source's loudest reading."""
    ref: dict[int, float] = {}
    for pos, _, level in free:
        ref[pos] = max(ref.get(pos, 0.0), level)
    places = sorted(ref)
    top = max((src for _, src, _ in keyed), default=0.0)
    loud: list[float] = []
    quiet: list[float] = []
    last = None
    for row in keyed:
        if row == last or not places:  # FL had not moved on between two readings
            continue
        last = row
        pos, src, level = row
        at = bisect.bisect_left(places, pos)
        best = min(places[max(at - 1, 0) : at + 1], key=lambda place: abs(place - pos))
        # a reading at the meter's floor is a gap between notes, not a duck
        if abs(best - pos) > near or ref[best] < 1e-3 or level < 1e-3:
            continue
        dip = _db(ref[best]) - _db(level)
        if src >= top * 0.5:
            loud.append(dip)
        elif src <= top * 0.1:
            quiet.append(dip)
    return loud, quiet, top


def depth(
    call: Call,
    source: int,
    target: int,
    seconds: float = 6.0,
    bar: float | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """How far mixer track `target` dips while `source` is loud, on FL's own meter.

    The same bars play twice, the second time with the source muted so that nothing keys the
    compressor. Mute and playback are put back as they were."""
    if source < 1 or target < 1 or source == target:
        raise ValueError("the duck is measured between two insert tracks, for example '1->5'")
    status = call({"o": "status"})
    if call({"o": "call", "c": [["mixer.isTrackMuted", source]]})[0]:
        raise ValueError(f"mixer track {source} is muted, so nothing keys track {target}")
    probe = {
        "o": "call",
        "c": [
            ["mixer.getTrackPeaks", source, 2],
            ["mixer.getTrackPeaks", target, 2],
            ["transport.getSongPos", 2],
        ],
    }

    def take(span: float) -> list[tuple[int, float, float]]:
        rows, end = [], clock() + span
        while clock() < end:
            src, level, pos = call(probe)
            rows.append((int(pos), amplitude(src), amplitude(level)))
            sleep(0.02)
        return rows

    def mute(on: int) -> None:  # a plain call: there is nothing here for the journal to keep
        call({"o": "call", "c": [["mixer.muteTrack", source, on]]})

    if bar is not None:
        call({"o": "tr", "a": "position", "v": bar})
    if not status["play"]:
        call({"o": "tr", "a": "play"})
    try:
        start = int(call({"o": "call", "c": [["transport.getSongPos", 2]]})[0])
        keyed = take(seconds / 2)
        back = {"o": "call", "c": [["transport.setSongPos", start, 2]]}
        try:
            mute(1)  # inside the try: a request that fails may have muted it all the same
            call(back)
            sleep(SETTLE_S)
            call(back)
            free = take(seconds / 2)
        finally:
            mute(0)
    finally:
        if not status["play"]:
            call({"o": "tr", "a": "stop"})
    loud, quiet, top = _dips(keyed, free, max(1, int(status.get("ppq") or 96) // 8))
    out: dict[str, Any] = {"from": source, "to": target, "readings": len(loud)}
    if top < 1e-3:
        out["readings"] = 0
        note = f"track {source} was silent in the bars that played: give bar= where it plays"
    elif not loud:
        note = (
            f"track {target} was silent, or the two passes did not line up: start from a bar "
            "where both play"
        )
    else:
        out["depth_db"] = round(statistics.median(loud), 1)
        out["max_db"] = round(max(loud), 1)
        if quiet:
            out["between_db"] = round(statistics.median(quiet), 1)
        out["source_db"] = round(_db(top), 1)
        if out["depth_db"] < 1.0:
            note = (
                f"track {target} does not duck with track {source}: set the input with fl_mix "
                "action=sidechain, then lower Comp threshold or raise Comp ratio with fl_param"
            )
            if out["source_db"] < QUIET_DB:
                note += (
                    f"; track {source} only reached {out['source_db']} dBFS in these bars, "
                    "which may be under the threshold: measure from a bar where it is loud"
                )
        else:
            note = (
                f"track {target} is {out['depth_db']} dB lower while track {source} is loud "
                "(read from FL's peak meter: good to a dB or two)"
            )
    if call({"o": "call", "c": [["mixer.getRouteSendActive", source, target]]})[0]:
        level = call({"o": "call", "c": [["mixer.getRouteToLevel", source, target]]})[0]
        if isinstance(level, (int, float)) and level > 0.0:
            note += f"; track {source} also plays into track {target}, which the muted pass lacks"
    return {"duck": out, "note": note}
