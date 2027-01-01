"""Take a sound or an effect chain out of another project or a preset file, FL closed.

A source is the path of a `.fst` preset (of a plugin, a channel or a whole mixer track), or a
project and what to take from it after a `#`:
`C:/songs/old.flp#Lead` is the channel called Lead, `C:/songs/old.flp#Vocals` (or `#3`) the effects
of that mixer insert. Plugins come with their whole state, so a sound tuned by ear in one song
plays the same in the next.
"""

import re
import struct
from pathlib import Path

from fl_mcp import flp, paths, wine
from fl_mcp.flp import Event, Flp, FlpError

SOUNDS = ("plugin", "sampler")
SLOT_ON = 0x1F00
_GROUP = 145  # the channel rack filter a channel is listed under, counted by its project
_SLOT_EVENTS = {flp.PLUGIN_NAME, flp.PLUGIN_FLAGS, flp.CHAN_NAME, 155, flp.CHAN_COLOR, 41,
                flp.PLUGIN_PARAMS}  # fmt: skip


def split(source: str) -> tuple[Path, str | None]:
    """(file, what to take from it) of a source; the second is None for a preset."""
    text = str(source).strip()
    found = re.fullmatch(r"(.+\.flp)#(.+)", text, re.IGNORECASE)
    name, part = (found[1], found[2].strip()) if found else (text, None)
    path = paths.allowed(wine.from_fl(name))
    if part is None and path.suffix.lower() == ".flp":
        raise FlpError(f"say what to take from {path.name}: '{text}#<channel or mixer insert>'")
    if path.suffix.lower() not in (".flp", ".fst"):
        raise FlpError(
            f"{text!r} is no source of a sound: use a .fst preset (fl_library action=find "
            "role=preset lists them) or 'project.flp#Name'"
        )
    if not path.is_file():
        raise FlpError(f"no such file: {path}")
    return path, part


class Donors:
    """The projects sounds are taken from, each read once."""

    def __init__(self) -> None:
        self._read: dict[Path, Flp] = {}

    def __getitem__(self, path: Path) -> Flp:
        if path not in self._read:
            self._read[path] = Flp.open(path)
        return self._read[path]


def _pick(what: str, wanted: str, names: dict[int, str], where: str) -> int:
    """The number of the thing called `wanted`: its name, whatever its capitals, or its number."""
    same = [n for n, name in names.items() if name.lower() == wanted.lower()]
    if len(same) == 1:
        return same[0]
    if len(same) > 1:
        raise FlpError(
            f"{len(same)} {what}s of {where} are called {wanted!r}: name one by its number "
            f"({', '.join(map(str, same))})"
        )
    if wanted.isdigit() and int(wanted) in names:
        return int(wanted)
    have = ", ".join(f"{n} {name}".strip() for n, name in list(names.items())[:40])
    raise FlpError(f"{where} has no {what} {wanted!r}. It has: {have or 'none'}")


def _sample_beside(block: list[Event], folder: Path) -> list[Event]:
    """A sample that lies next to its project is found from another one only by its full path."""
    out = []
    for ev in block:
        if ev.id == flp.SAMPLE_PATH:
            name = flp._text(ev.data)
            beside = folder / name
            if name and not name.startswith("%") and not Path(wine.from_fl(name)).is_absolute():
                if beside.is_file():
                    ev = Event(ev.id, flp._utf16(str(beside.absolute())))
        out.append(ev)
    return out


def channel(
    project: Flp,
    source: str,
    donors: Donors,
    name: str,
    insert: int,
    color: tuple[int, int, int] | None = None,
    volume: float | None = None,
    pan: float | None = None,
) -> int:
    """Add a channel that plays the sound of `source`; returns its number."""
    path, part = split(source)
    if part is None:
        return project.add_plugin_from_fst(path, name, insert, None, color, volume, pan)
    donor = donors[path]
    sounds = {c.iid: c.name for c in donor.channels() if c.kind in SOUNDS}
    found = _pick("channel with a sound", part, sounds, path.name)
    block = donor.events[slice(*donor._channel_spans()[found])]
    own = project.channels()
    if own:
        first = project.events[slice(*project._channel_spans()[own[0].iid])]
        group = next((e.data for e in first if e.id == _GROUP), None)
        block = [Event(e.id, group) if e.id == _GROUP and group else e for e in block]
    block = _sample_beside(block, path.parent)
    return project._clone_channel_block(block, name, insert, color, volume, pan)


def slots(project: Flp, insert: int) -> list[tuple[int, list[Event]]]:
    """(slot, its events) of every filled effect slot of an insert, in order."""
    out: list[tuple[int, list[Event]]] = []
    held: list[Event] = []
    for ev in project.events[project._insert_blocks()[insert] + 1 :]:
        if ev.id == flp.INSERT_OUTPUT:
            break
        if ev.id != flp.SLOT_END:
            held.append(ev)
            continue
        if any(e.id == flp.PLUGIN_NAME for e in held):
            out.append((struct.unpack("<H", ev.data)[0], held))
        held = []
    return out


def _slot_levels(project: Flp) -> dict[tuple[int, int, int], int]:
    """(insert, slot, 0x1F00 on or 0x1F01 mix) -> value."""
    ev = project.first(flp.INIT_EVENTS)
    out = {}
    for _, rid, value in (
        struct.iter_unpack("<IIi", ev.data[: len(ev.data) // 12 * 12]) if ev else ()
    ):
        if rid & 0xFFFF in (SLOT_ON, flp.SLOT_MIX):
            insert, slot = divmod((rid >> 16) - project.mixer_ids(), 0x40)
            out[insert, slot, rid & 0xFFFF] = value
    return out


def _put(project: Flp, insert: int, block: list[Event], after: int = -1) -> int:
    """Put one effect into the first free slot of an insert behind slot `after`; returns it."""
    project._ten_slots(insert)
    free = next((f for f in project.free_slots(insert) if f[1] > after), None)
    if free is None:
        raise FlpError(f"mixer insert {insert} has no free effect slot left")
    at, slot = free
    new = []
    for ev in block:
        data = ev.data
        if ev.id in (flp.PLUGIN_NAME, flp.CHAN_NAME):
            data = flp._utf16(flp._text(data))  # a preset file spells it in single bytes
        elif ev.id == flp.PLUGIN_FLAGS:
            data = struct.pack("<II", insert, slot) + data[8:]
        elif ev.id == 41 and project._version_major() < 21:
            continue
        if ev.id in _SLOT_EVENTS:
            new.append(Event(ev.id, data))
    project.events[at:at] = new
    return slot


def effects(project: Flp, insert: int, source: str, donors: Donors) -> list[str]:
    """Add the effect of a preset, or every effect of another project's insert, behind the ones an
    insert has. Returns their names."""
    path, part = split(source)
    if part is None:
        return _preset_effects(project, insert, path)
    donor = donors[path]
    given = donor.insert_names()
    names = {
        n: flp._text(given[n].data) if n in given else "" for n in range(donor.last_insert() + 1)
    }
    found = _pick("mixer insert", part, names, path.name)
    chain = slots(donor, found)
    if not chain:
        full = [f"{n} {names[n]}".strip() for n in names if slots(donor, n)]
        raise FlpError(
            f"mixer insert {part!r} of {path.name} has no effects. "
            f"These have: {', '.join(full) or 'none'}"
        )
    levels = {k[1:]: v for k, v in _slot_levels(donor).items() if k[0] == found}
    return _put_chain(project, insert, chain, levels)


def _put_chain(
    project: Flp,
    insert: int,
    chain: list[tuple[int, list[Event]]],
    levels: dict[tuple[int, int], int],
    after: int = -1,
) -> list[str]:
    """Add `(slot, events)` effects, each with the switch and the mix it had in `levels`."""
    for slot, block in chain:
        at = _put(project, insert, block, after)
        kept = {
            (insert, what): levels[slot, what]
            for what in (SLOT_ON, flp.SLOT_MIX)
            if (slot, what) in levels
        }
        project.patch_init_events(kept, slot=at)
    return [plugin_name(block) for _, block in chain]


def _preset_effects(project: Flp, insert: int, path: Path) -> list[str]:
    raw = path.read_bytes()
    if raw[:4] != b"FLhd" or raw[8:10] != struct.pack("<H", flp.MIXER_FST):
        preset = flp.read_fst(path)
        form = struct.unpack("<H", raw[8:10])[0]
        events = flp._parse_header_and_events(raw, expected_formats=(form,))[3]
        _put(project, insert, events)
        return [preset["plugin"]]
    events = flp._parse_header_and_events(raw, expected_formats=(flp.MIXER_FST,))[3]
    chain: list[tuple[int, list[Event]]] = []
    levels: dict[tuple[int, int], int] = {}
    for ev in events:
        if ev.id == flp.PLUGIN_NAME:
            chain.append((len(chain), []))
        if ev.id == flp.PLUGIN_FLAGS and chain:
            chain[-1] = (struct.unpack_from("<I", ev.data, 4)[0], chain[-1][1])
        if ev.id == flp.INIT_EVENTS:
            for _, rid, value in struct.iter_unpack("<IIi", ev.data[: len(ev.data) // 12 * 12]):
                levels[(rid >> 16) & 0x3F, rid & 0xFFFF] = value
        elif chain and ev.id in _SLOT_EVENTS:
            chain[-1][1].append(ev)
    if not chain:
        raise FlpError(f"{path.name} holds no effects")
    if max((v for (_, what), v in levels.items() if what == flp.SLOT_MIX), default=0) <= 128:
        # FL counted a mix to 128 before it counted to 12800
        levels = {k: v * 100 if k[1] == flp.SLOT_MIX else v for k, v in levels.items()}
    return _put_chain(project, insert, chain, levels)


def plugin_name(block: list[Event]) -> str:
    """What the plugin of a slot or a channel is called; a VST goes by the name of its slot."""
    texts = {e.id: flp._text(e.data) for e in block if e.id in (flp.PLUGIN_NAME, flp.CHAN_NAME)}
    name = texts.get(flp.PLUGIN_NAME, "")
    return texts.get(flp.CHAN_NAME) or name if name == "Fruity Wrapper" else name


def _insert_of(block: list[Event]) -> int:
    for ev in block:
        if ev.id == flp.CHAN_ROUTE_16:
            return int(struct.unpack("<H", ev.data)[0])
        if ev.id == flp.CHAN_ROUTE:
            return ev.data[0]
    return 0


def parts(project: Flp) -> dict[str, list[list[object]]]:
    """What can be taken from a project: `[number, name, plugin, insert]` of every channel with a
    sound and `[number, name, [effects]]` of every mixer insert with effects."""
    spans = project._channel_spans()
    channels: list[list[object]] = []
    for ch in project.channels():
        if ch.kind in SOUNDS:
            block = project.events[slice(*spans[ch.iid])]
            what = plugin_name(block) if ch.kind == "plugin" else "Sampler"
            channels.append([ch.iid, ch.name, what, _insert_of(block)])
    given = project.insert_names()
    inserts: list[list[object]] = []
    for n in range(project.last_insert() + 1 if project._has_mixer() else 0):
        if chain := slots(project, n):
            name = flp._text(given[n].data) if n in given else ""
            inserts.append([n, name, [plugin_name(block) for _, block in chain]])
    return {"channels": channels, "inserts": inserts}
