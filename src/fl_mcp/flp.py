"""Lossless FL Studio project (.flp) reader plus a small patcher for generated songs.

A project is a header and a stream of events (id byte, then 1/2/4 bytes of data for ids below
64/128/192, or a varint length and bytes above). Every event the patcher does not touch is
written back byte for byte. Only tempo, pattern notes/names and the playlist are modified, and
only by cloning structure that FL Studio itself wrote into the template. Format facts come from
the public reverse-engineering work (see NOTICE); no code from it is included.
"""

import contextlib
import io
import math
import os
import re
import struct
import wave
import zipfile
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

from fl_mcp import paths, samplefile, wine
from fl_mcp.music.plan import Plan

PPQS = (24, 48, 72, 96, 120, 144, 168, 192, 384, 768, 960)
TEMPO, VERSION = 156, 199
NEW_CHAN, CHAN_TYPE, CHAN_NAME, PLUGIN_NAME, SAMPLE_PATH = 64, 21, 203, 201, 196
INSERT_NAME = 204
INSERT_OUTPUT, INSERT_FLAGS = 147, 236  # last and first event of a mixer insert's block
INSERT_EFFECTS_ON = 4  # in the second number of 236
INSERT_ROUTES = 235  # one byte per target insert: 1 = this insert plays into it
MIXER_BLOCKS = 103  # how many insert blocks follow, with the master and the current track
SLOT_END = 98  # closes an effect slot of an insert; the effect's events precede it
INSERT_SLOTS = 53  # FL 26.2 and newer: how many slots the insert has; before that all have ten
PLUGIN_FLAGS, PLUGIN_PARAMS = 212, 213
CHAN_ROUTE, CHAN_ROUTE_16, CHAN_COLOR, CHAN_LEVELS = 22, 104, 128, 219  # insert, RGB, pan/vol
NEW_PAT, PAT_NAME, PAT_COLOR, AUTOMATION_DATA, NOTES, INIT_EVENTS = 65, 193, 150, 223, 224, 225
NEW_ARR, ARR_NAME, CURRENT_ARR, PLAYLIST = 99, 241, 100, 233
CHAN_ENABLED, CHAN_PARAMS, TRACK_DATA = 0, 215, 238
CHAN_CUT, CHAN_ROOT = 132, 135  # cut group and cut-by group, two numbers in one; MIDI note
CLIP_GAIN_AT = 52  # in a playlist record of FL 21 and newer
CLIP_FLAGS_AT, CLIP_PLAYS, CLIP_MUTED = 18, 0x40, 0x2000  # of ten values rendered, this bit mutes
TIME_MARKER_POS, TIME_MARKER_NAME, TIME_MARKER_NUM, TIME_MARKER_DEN = 148, 205, 33, 34
REC_TEMPO = 0x40000005
SIGNATURE = (17, 18)  # beats to the bar, and the note that is one beat
SONG_MODE = 9  # 1 = song mode (the playlist plays), 0 = pattern mode (one pattern plays)
AUTOMATION_PATTERN = "Automation"
# Event automation targets. FL plays these REC ids back from pattern event data (223); ids and
# value ranges were measured on FL Studio renders. Mixer ids are (0x7000 + insert * 0x40) << 16,
# up to FL 24.1 (0x2000 + insert * 0x40) << 16.
OLD_MIXER, NEW_MIXER = 0x2000, 0x7000
INSERT_PARAMS = {"vol": 0x1FC0, "pan": 0x1FC1, "stereo": 0x1FC2}
SLOT_MIX, PLUGIN_PARAM = 0x1F01, 0x8000  # of an effect slot; the second is that of parameter 0
SLOTS = 25
CHANNEL_PARAMS = {"vol": 0, "pan": 1, "cutoff": 2, "res": 3}
MAX_AUTOMATION_EVENTS = 200_000
REEVERB2_NAME = "Fruity Reeverb 2"
REEVERB2_FIELDS = {
    "lowcut": 1,  # Hz
    "highcut": 2,  # 100 Hz
    "predelay": 3,  # 1/192 of half a second, or of a beat when the state's tempo byte is set
    "size": 4,
    "diffusion": 5,
    "decay": 6,  # 0.1 s
    "damping": 7,  # 100 Hz
    "bass": 8,  # %
    "crossover": 9,  # Hz
    "stereo": 10,  # -64 wide to 64 mono
    "dry": 11,  # 128 = 100 %, as are the next two
    "early": 12,
    "wet": 13,
    "mod_speed": 14,
    "mod": 15,  # 2048 = 100 %
}
REEVERB2_DEFAULTS = struct.pack(
    "<16i", 10001, 150, 80, 8, 50, 100, 20, 80, 100, 500, 0, 0, 64, 128, 684, 0
) + bytes(2)
FSC_FORMAT = 16
FST_FORMAT = 48
CHANNEL_FST, PLUGIN_FSTS, MIXER_FST = 32, (48, 49, 50), 64
# The Sampler settings (215) FL Studio writes for a new Sampler channel.
SAMPLER_DEFAULTS = bytes.fromhex(
    "ffffffff0000000000000001ffffffff3c0000000000803f0000803f0000803f0000803f0000803f0000"
    "000001000000ffffffff000400003000000000000000a705000000000000000100000000000000000000"
    "0000000000000000010000000000000000000000000000000000000002000000feffffffffffffff0000"
    "00000000000000000000000000000000f03f0000000000000000ffffffff00010000000000000000e03f"
)
# Fruity Parametric EQ 2 (state version 8, 88 int32 and two bytes): for bands 1-7 the gains in
# 0.01 dB, frequencies, widths, types and slopes, then the main level; then the same again for the
# spare state, then the view.
EQ2_NAME, EQ2_BANDS = "Fruity Parametric EQ 2", 7
_EQ2_FLAT = (
    *(0, 0, 0, 0, 0, 0, 0),
    *(10923, 18204, 25486, 32768, 40050, 47332, 54613),
    *(40124, 25412, 25412, 25412, 25412, 25412, 40124),
    *(5, 6, 6, 6, 6, 6, 7),
    *(0, 0, 0, 0, 0, 0, 0),
    0,
)
_EQ2_VIEW = (1, 0, 513, 256, 512, 0, 8339968, 65536, 0, 196608, 65536, 131072, 131072, 131072, 0)
EQ2_TYPES = {"low_pass": 1, "high_pass": 3, "low_shelf": 5, "peak": 6, "high_shelf": 7}
EQ2_SLOPES = {12: 0, 24: -1, 36: -2, 48: -3}  # dB per octave
COMP_NAME = "Fruity Compressor"
LIMITER_NAME = "Fruity Limiter"
COMP_KNEES = {"hard": 0, "medium": 1, "vintage": 2, "soft": 3}
# The same for the channel of an audio clip, without a stretch or a fade.
AUDIO_CLIP_DEFAULTS = bytes.fromhex(
    "8c0000000000000001000000ffffffff3c0000000000803f0000803f0000803f0000803f0000803f0000"
    "00000300000000000000000400003000000000000100a705000000000000000100000000000000000001"
    "0000000000000000010000000000000000000000000000000000000002000000feffffffffffffff0000"
    "00000000000000000000000000000000f03f0000000000000000ffffffff01010000000000000000e03f"
)
_ENVELOPES = [  # pan, volume, cutoff, resonance, pitch
    struct.pack(
        "<17i", on, 0, 100, 20000, 20000, 30000, 50, 20000, 0, 100, 20000, 0, 32950, 0, 0, 0, end
    )
    for on, end in [(0, 0), (4, -101), (0, 0), (0, 0), (0, 0)]
]
# Every event of a channel that shapes its sound, as FL writes it into a new one: on, no filter,
# echo, arpeggio or portamento, default level, envelopes off. In order where an id comes twice.
_NEW_CHANNEL = {
    key: [bytes.fromhex(v) if isinstance(v, str) else v for v in values]
    for key, values in {
        CHAN_ENABLED: ["01"],
        20: ["00"],
        69: ["8000"],
        70: ["0000"],
        71: ["0004"],
        74: ["0000"],
        75: ["0000"],
        76: ["0000"],
        83: ["0000"],
        85: ["0008"],
        86: ["0001"],
        89: ["0000"],
        97: ["8000"],
        131: ["00008000"],
        132: ["00000000"],
        138: ["80008000"],
        209: ["0000000000190000000000000400000090000000"],
        218: _ENVELOPES,
        CHAN_LEVELS: ["001900001027000000000000000100000000000000000000"],
        221: ["00000000f401000000"],
        228: ["64" + "00" * 15, "3c" + "00" * 15],
        229: ["000000000032" + "00" * 14],
    }.items()
}
_FL24_PL_TAIL = bytes.fromhex("00000000000000000000f03f0000000000000000")
_FL26_PL_TAIL = bytes.fromhex("00000000000000000000f03f00000000ffffffff0000000000000000")
PATTERN_EVENTS = {
    25,
    26,
    33,
    34,
    45,
    46,
    52,
    72,
    91,
    101,
    148,
    150,
    157,
    158,
    160,
    161,
    162,
    164,
    168,
    171,
    193,
    205,
    223,
    224,
    226,
    227,
    230,
    252,
    253,
}
NOTE = struct.Struct("<IHHIHH8B")  # position, flags, channel iid, length, key, group, 8 bytes
NOTE_SLIDE = 0x08  # in the flags
PL_BASE = 20480
CHANNEL_KINDS = {0: "sampler", 1: "hybrid", 2: "plugin", 3: "layer", 4: "audio", 5: "automation"}


class FlpError(ValueError):
    """The file is not a project we can safely patch; the message says why."""


@dataclass
class Event:
    id: int
    data: bytes
    raw: bytes | None = None  # the exact bytes read, kept so untouched events round-trip

    def encode(self) -> bytes:
        if self.raw is not None:
            return self.raw
        n = len(self.data)
        if (
            self.id < 64
            and n != 1
            or 64 <= self.id < 128
            and n != 2
            or 128 <= self.id < 192
            and n != (3 if self.id == 172 else 4)
        ):
            raise FlpError(f"event {self.id} has {n} data bytes")
        if self.id < 192:
            return bytes([self.id]) + self.data
        size, out = n, bytearray()
        while True:
            out.append((size & 0x7F) | (0x80 if size >> 7 else 0))
            size >>= 7
            if not size:
                break
        return bytes([self.id]) + bytes(out) + self.data


@dataclass
class Channel:
    iid: int
    name: str
    kind: str


# The wrapper (212) of a channel as FL writes it. Without the generator bit, 0x10, FL drops the
# channel's name and colour.
CHANNEL_WRAPPER = bytes(8) + b"\xff" * 4 + bytes(4) + b"\x50" + bytes(35)


def _text(data: bytes) -> str:
    if not data:
        return ""
    if len(data) >= 2 and len(data) % 2 == 0 and (data[-2:] == b"\x00\x00" or data[1] == 0):
        return data.decode("utf-16le", "replace").rstrip("\x00")
    return data.rstrip(b"\x00").decode("cp1252", "replace")


def _utf16(text: str) -> bytes:
    return text.encode("utf-16le") + b"\x00\x00"


# every event that holds a name, a path or a comment; 199, the version, is ASCII in every project
TEXTS = frozenset({*range(192, 199), *range(200, 208), 231, 239, 241})


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    size = n
    while True:
        out.append((size & 0x7F) | (0x80 if size >> 7 else 0))
        size >>= 7
        if not size:
            return bytes(out)


def _decode_varint(raw: bytes, pos: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        if pos >= len(raw) or shift > 28:
            raise FlpError(f"truncated varint at byte {pos}")
        b = raw[pos]
        pos += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return n, pos


def _parse_header_and_events(
    raw: bytes, *, expected_formats: tuple[int, ...] = (0,)
) -> tuple[bytes, int, int, list[Event]]:
    if len(raw) < 22 or raw[:4] != b"FLhd":
        kind = "project" if expected_formats == (0,) else "file"
        raise FlpError(f"not an FL Studio {kind} (missing FLhd header)")
    size, fmt, channels, ppq = struct.unpack("<IHHH", raw[4:14])
    if size != 6:
        raise FlpError("unexpected header size")
    if fmt not in expected_formats:
        raise FlpError("only project files (.flp) are supported, not scores or states")
    if expected_formats == (0,) and ppq not in PPQS:
        raise FlpError(f"unsupported timebase {ppq}")
    if raw[14:18] != b"FLdt":
        raise FlpError("missing FLdt data chunk")
    dlen = struct.unpack("<I", raw[18:22])[0]
    if dlen == 0 or dlen != len(raw) - 22:
        raise FlpError("data chunk size does not match the file (truncated or corrupted?)")
    events, pos = [], 22
    while pos < len(raw):
        start, eid = pos, raw[pos]
        pos += 1
        if eid == 172:
            n = 3
        elif eid < 192:
            n = 1 if eid < 64 else 2 if eid < 128 else 4
        else:
            try:
                n, pos = _decode_varint(raw, pos)
            except FlpError as exc:
                raise FlpError(f"truncated event at byte {start}") from exc
        if pos + n > len(raw):
            raise FlpError(f"event at byte {start} runs past the end of the file")
        events.append(Event(eid, raw[pos : pos + n], raw[start : pos + n]))
        pos += n
    return raw[:14], fmt, channels, events


_SF2_HEADER_BYTES = 56
_SF2_RELEASE_OFFSET = 9 * 4
_SF2_PATH_RE = re.compile(rb"(?:[A-Za-z]:\\|/)[^\x00\r\n]{1,500}\.sf2", re.IGNORECASE)


def _find_soundfont_path_span(blob: bytes) -> tuple[int, int, int] | None:
    """Locate (varint_pos, path_start, path_end) inside a SoundFont Player event 213 blob."""
    if len(blob) >= _SF2_HEADER_BYTES + 2:
        try:
            length, path_start = _decode_varint(blob, _SF2_HEADER_BYTES)
            path_end = path_start + length
            if length > 0 and path_end <= len(blob):
                sample = blob[path_start:path_end].decode("utf-8", "replace")
                if ".sf2" in sample.lower() or "\\" in sample or "/" in sample:
                    return _SF2_HEADER_BYTES, path_start, path_end
        except FlpError:
            pass
    # Fallback scan for FL builds where SoundFont Player header size differs from 56 bytes
    for m in _SF2_PATH_RE.finditer(blob):
        path_start, path_end = m.start(), m.end()
        length = path_end - path_start
        for back in (1, 2, 3):
            vpos = path_start - back
            if vpos < 0:
                continue
            try:
                dec_len, dec_start = _decode_varint(blob, vpos)
            except FlpError:
                continue
            if dec_start == path_start and dec_len == length:
                return vpos, path_start, path_end
    return None


def set_soundfont_release(blob: bytes, release_value: int) -> bytes:
    """Override the SoundFont Player release knob (event 213 int32 at byte offset 36)."""
    if len(blob) < _SF2_RELEASE_OFFSET + 4:
        raise FlpError("SoundFont Player plugin state blob is too short for release override")
    out = bytearray(blob)
    struct.pack_into("<i", out, _SF2_RELEASE_OFFSET, int(release_value))
    return bytes(out)


def patch_soundfont_blob(blob: bytes, sf2_path: str, *, release: int | None = None) -> bytes:
    """Replace the `.sf2` path (and optional release override) inside SoundFont Player event 213."""
    span = _find_soundfont_path_span(blob)
    if span is None:
        if len(blob) < _SF2_HEADER_BYTES + 2:
            raise FlpError("SoundFont Player plugin state blob is too short")
        old_len, path_start = _decode_varint(blob, _SF2_HEADER_BYTES)
        path_end = path_start + old_len
        if path_end > len(blob):
            raise FlpError("SoundFont Player plugin state path runs past end of blob")
        vpos = _SF2_HEADER_BYTES
    else:
        vpos, _path_start, path_end = span
    encoded = wine.for_fl(sf2_path).encode("utf-8")
    patched = blob[:vpos] + _encode_varint(len(encoded)) + encoded + blob[path_end:]
    if release is not None:
        patched = set_soundfont_release(patched, release)
    return patched


def read_soundfont_blob_path(blob: bytes) -> str | None:
    """Extract the `.sf2` path stored inside a SoundFont Player event 213 blob, if readable."""
    span = _find_soundfont_path_span(blob)
    if span is None:
        return None
    _, path_start, path_end = span
    return blob[path_start:path_end].decode("utf-8", "replace")


def read_fst(path: str | Path) -> dict[str, Any]:
    """Read an FL Studio `.fst` plugin preset into structured fields for offline injection."""
    p = Path(path)
    raw = p.read_bytes()
    if len(raw) < 22 or raw[:4] != b"FLhd":
        raise FlpError(f"not an FL Studio preset (.fst): {p.name}")
    fmt = struct.unpack("<H", raw[8:10])[0]
    if fmt == MIXER_FST:
        raise FlpError(f"{p.name} is a mixer track preset: it goes on a mixer insert")
    if fmt not in (CHANNEL_FST, *PLUGIN_FSTS):
        raise FlpError(f"{p.name} is no preset of a plugin or a channel (format {fmt})")
    _, _, _, events = _parse_header_and_events(raw, expected_formats=(fmt,))
    by_id: dict[int, bytes] = {}
    for ev in events:
        by_id.setdefault(ev.id, ev.data)
    plugin = _text(by_id[PLUGIN_NAME]) if PLUGIN_NAME in by_id else ""
    if not plugin:
        raise FlpError(
            f".fst preset {p.name} has no plugin identifier (event {PLUGIN_NAME}): it is a "
            "Sampler or an automation clip"
        )
    name = _text(by_id[CHAN_NAME]) if CHAN_NAME in by_id else p.stem
    params = by_id.get(PLUGIN_PARAMS, b"")
    sf2 = read_soundfont_blob_path(params) if "soundfont" in plugin.lower() else None
    return {
        "file": str(p),
        "plugin": plugin,
        "name": name or plugin,
        "flags": by_id.get(PLUGIN_FLAGS),
        "params": params,
        "color": by_id.get(CHAN_COLOR),
        "sf2": sf2,
    }


def read_fsc(path: str | Path) -> dict[str, Any]:
    """Read an FL `.fsc` Piano Roll score into `[pitch, start_beat, length_beat, vel]` rows."""
    p = Path(path)
    raw = p.read_bytes()
    header, _, _, events = _parse_header_and_events(raw, expected_formats=(FSC_FORMAT,))
    ppq = struct.unpack("<H", header[12:14])[0]
    notes: list[list[Any]] = []
    for ev in events:
        if ev.id != NOTES:
            continue
        for k in range(0, len(ev.data) - (len(ev.data) % NOTE.size), NOTE.size):
            pos, _flags, _ch, length, key, _grp, _fp, _u1, _rel, _mc, _pan, vel, _mx, _my = (
                NOTE.unpack_from(ev.data, k)
            )
            notes.append([key, round(pos / ppq, 4), round(length / ppq, 4), vel])
    return {"file": str(p), "ppq": ppq, "count": len(notes), "notes": notes}


def write_project(path: Path, raw: bytes) -> None:
    """Put `raw` in place of `path` in one step: a crash or a full disk leaves the old file."""
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        with open(part, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        paths.replace_whole(part, path)
    finally:
        part.unlink(missing_ok=True)


def write_fsc(path: str | Path, notes: list[list[Any]], ppq: int = 96) -> Path:
    """Write notes `[pitch, start_beat, length_beat, vel]` into an FL Studio `.fsc` score file."""
    if ppq not in PPQS:
        raise FlpError(f"unsupported PPQ {ppq}")
    records = [
        note_record(
            round(float(n[1]) * ppq),
            max(1, round(float(n[2]) * ppq)),
            int(n[0]),
            0,
            int(n[3]) if len(n) > 3 else 100,
        )
        for n in notes
    ]
    events = [Event(NOTES, b"".join(sorted(records, key=lambda r: struct.unpack_from("<I", r)[0])))]
    body = b"".join(e.encode() for e in events)
    header = b"FLhd" + struct.pack("<IHHH", 6, FSC_FORMAT, 0, ppq)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_project(out, header + b"FLdt" + struct.pack("<I", len(body)) + body)
    return out


MAX_PACKED_PROJECT = 512 << 20  # the unpacked .flp of a zipped loop package


def _safe_member(name: str) -> bool:
    """False for a zip member name that is absolute or leads out of its folder."""
    parts = name.replace("\\", "/").split("/")
    return not name.startswith(("/", "\\")) and ":" not in parts[0] and ".." not in parts


class Flp:
    def __init__(self, header: bytes, events: list[Event]) -> None:
        self.header, self.events = header, events

    # ---- reading / writing

    @classmethod
    def parse(cls, raw: bytes) -> "Flp":
        header, _, _, events = _parse_header_and_events(raw, expected_formats=(0,))
        ids = [e.id for e in events]
        if TRACK_DATA in ids and PLAYLIST not in ids and NEW_ARR not in ids:
            # FL 11 leaves an empty playlist out. This one writes nothing until it gets a clip.
            events.insert(ids.index(TRACK_DATA), Event(PLAYLIST, b"", raw=b""))
        return cls(header, events)

    @classmethod
    def open(cls, path: str | Path) -> "Flp":
        """Open a `.flp` file or a Zipped Loop Package (`.zip`) containing a `.flp`."""
        p = Path(path).expanduser()
        try:
            raw = paths.read_whole(p)
        except ValueError as exc:
            raise FlpError(str(exc)) from None
        if p.suffix.lower() == ".zip" or raw[:4] == b"PK\x03\x04":
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    flps = [
                        n for n in zf.namelist() if n.lower().endswith(".flp") and _safe_member(n)
                    ]
                    if not flps:
                        raise FlpError(f"zipped loop package {p.name} contains no .flp project")
                    if zf.getinfo(flps[0]).file_size > MAX_PACKED_PROJECT:
                        raise FlpError(
                            f"the project in {p.name} is larger than "
                            f"{MAX_PACKED_PROJECT >> 20} MB when unpacked"
                        )
                    raw = zf.read(flps[0])
            except zipfile.BadZipFile as exc:
                raise FlpError(f"{p.name} is not a whole zip file: {exc}") from None
        return cls.parse(raw)

    def _single_bytes(self) -> bool:
        """FL Studio 11 and older write text in single bytes, later ones in UTF-16."""
        found = re.match(r"(\d+)\.(\d+)", self.version)
        return found is not None and (int(found[1]), int(found[2])) < (11, 5)

    def dumps(self) -> bytes:
        old = self._single_bytes()
        for e in self.events:  # what was written here or comes from a project of another version
            if e.raw is None and e.data and e.id in TEXTS:
                text = _text(e.data)
                single = text.encode("cp1252", "replace")
                if old and e.id == SAMPLE_PATH and single.decode("cp1252") != text:
                    raise FlpError(
                        f"a project of FL Studio {self.version} cannot hold the path {text!r}: "
                        "save it once in a newer FL Studio"
                    )
                e.data = single + b"\0" if old else _utf16(text)
        body = b"".join(e.encode() for e in self.events)
        return self.header + b"FLdt" + struct.pack("<I", len(body)) + body

    @property
    def ppq(self) -> int:
        return struct.unpack("<H", self.header[12:14])[0]

    # ---- reading the project

    def first(self, eid: int) -> Event | None:
        return next((e for e in self.events if e.id == eid), None)

    @property
    def version(self) -> str:
        e = self.first(VERSION)
        return e.data.rstrip(b"\x00").decode("ascii", "replace") if e else ""

    @property
    def tempo(self) -> float:
        e = self.first(TEMPO)
        if e is None:
            raise FlpError("project has no tempo event")
        return struct.unpack("<I", e.data)[0] / 1000

    def _first_arrangement(self) -> int:
        return next((i for i, e in enumerate(self.events) if e.id == NEW_ARR), len(self.events))

    def channels(self) -> list[Channel]:
        spans = self._channel_spans()
        out = []
        for iid, (s, e) in sorted(spans.items(), key=lambda kv: kv[1][0]):
            span = self.events[s:e]
            get = lambda i, span=span: next((ev.data for ev in span if ev.id == i), None)  # noqa: E731
            name = _text(get(CHAN_NAME) or b"")
            if not name and get(SAMPLE_PATH):
                name = (
                    _text(get(SAMPLE_PATH)).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
                )
            name = name or _text(get(PLUGIN_NAME) or b"")
            kind = get(CHAN_TYPE)
            out.append(
                Channel(
                    iid,
                    name,
                    CHANNEL_KINDS.get(kind[0], "?") if kind else "?",
                )
            )
        return out

    def _channel_spans(self) -> dict[int, tuple[int, int]]:
        """channel iid -> (first event, one past the last): up to the next channel, pattern list
        or arrangement, because FL writes the pattern list in the middle of the first channel.
        FL 12 and older have no arrangements: there the playlist follows the last channel."""
        ends = (NEW_CHAN, NEW_PAT, NEW_ARR, PLAYLIST, TRACK_DATA)
        spans = {}
        for i, e in enumerate(self.events):
            if e.id != NEW_CHAN:
                continue
            j = i + 1
            while j < len(self.events) and self.events[j].id not in ends:
                j += 1
            spans[struct.unpack("<H", e.data)[0]] = (i, j)
        return spans

    def inserts_in_use(self) -> set[int]:
        used = set()
        for s, e in self._channel_spans().values():
            for x in self.events[s:e]:
                if x.id == CHAN_ROUTE:
                    used.add(x.data[0])
                elif x.id == CHAN_ROUTE_16:
                    used.add(struct.unpack("<H", x.data)[0])
        return used

    def _taken_inserts(self) -> set[int]:
        """The inserts that hold something: a channel, a name, an effect or a send to them."""
        taken = self.inserts_in_use()
        for n, ev in self.insert_names().items():
            if _text(ev.data) not in ("", f"Insert {n}"):
                taken.add(n)
        for n, start in enumerate(self._insert_blocks()):
            for ev in self.events[start:]:
                if ev.id == PLUGIN_NAME:
                    taken.add(n)
                elif ev.id == INSERT_ROUTES:
                    taken |= {to for to, on in enumerate(ev.data) if on}
                elif ev.id == INSERT_OUTPUT:
                    break
        return taken

    def _max_insert(self) -> int:
        return 500 if (self._version_major() >= 25 or self.version.startswith("24.2.99")) else 125

    def mixer_ids(self) -> int:
        """The high word that REC ids of the mixer start at: FL moved them for its 500 inserts."""
        return NEW_MIXER if self._max_insert() == 500 or not self.version else OLD_MIXER

    def _clone_channel_block(
        self,
        seed: int | list[Event],
        name: str,
        insert: int = 0,
        color: tuple[int, int, int] | None = None,
        volume: float | None = None,
        pan: float | None = None,
        *,
        updates: list[tuple[int, bytes, int | None]] | None = None,
        drop_ids: set[int] | None = None,
        fresh: bool = False,
    ) -> int:
        """Add a channel made after `seed`, a channel id of this project or the events of a channel
        of another one. It is switched on whatever the seed is. `fresh` leaves the seed's own sound
        behind: its level, filter and envelopes."""
        limit = self._max_insert()
        if not 0 <= insert <= limit:
            raise FlpError(f"insert must be 0-{limit}")
        self.add_inserts(insert)
        spans = self._channel_spans()
        source = self.events[slice(*spans[seed])] if isinstance(seed, int) else seed
        block = [Event(e.id, e.data) for e in source if not drop_ids or e.id not in drop_ids]
        if fresh:
            for eid, values in _NEW_CHANNEL.items():
                mine = [e for e in block if e.id == eid]
                for e, data in zip(mine, values, strict=False):
                    if len(e.data) == len(data):
                        e.data, e.raw = data, None
            for e in block:  # older versions of FL write a shorter one that begins the same
                if e.id == CHAN_PARAMS and len(e.data) <= len(SAMPLER_DEFAULTS):
                    e.data, e.raw = SAMPLER_DEFAULTS[: len(e.data)], None
        for e in block:
            if e.id == CHAN_ENABLED:
                e.data = b"\x01"
        iid = max(spans, default=-1) + 1
        block[0] = Event(NEW_CHAN, struct.pack("<H", iid))

        def put(
            eid: int, data: bytes, before_id: int | None = None, after_id: int | None = None
        ) -> None:
            for k, e in enumerate(block):
                if e.id == eid:
                    block[k] = Event(eid, data)
                    return
            if before_id is not None:
                pos = next((k for k, e in enumerate(block) if e.id == before_id), None)
                if pos is not None:
                    block.insert(pos, Event(eid, data))
                    return
            if after_id is not None:
                pos = next((k for k, e in enumerate(block) if e.id == after_id), None)
                if pos is not None:
                    block.insert(pos + 1, Event(eid, data))
                    return
            block.append(Event(eid, data))

        for eid, data, before_id in updates or ():
            after_id = (
                CHAN_TYPE
                if eid in (PLUGIN_NAME, PLUGIN_FLAGS)
                else CHAN_COLOR
                if eid == PLUGIN_PARAMS
                else None
            )
            put(eid, data, before_id=before_id, after_id=after_id)
        put(CHAN_NAME, _utf16(name))
        if insert > 255 or any(e.id == CHAN_ROUTE_16 for e in block):
            block[:] = [e for e in block if e.id != CHAN_ROUTE]
            put(CHAN_ROUTE_16, struct.pack("<H", insert))
        else:
            put(CHAN_ROUTE, bytes([insert]))
        if color is not None:
            put(CHAN_COLOR, bytes([*color, 0]))
        levels = next((e for e in block if e.id == CHAN_LEVELS), None)
        if levels is not None and (volume is not None or pan is not None):
            data = bytearray(levels.data)
            if pan is not None and len(data) >= 4:
                struct.pack_into("<I", data, 0, round((max(-1.0, min(1.0, pan)) + 1) * 6400))
            if volume is not None and len(data) >= 8:
                struct.pack_into("<I", data, 4, round(max(0.0, min(1.0, volume)) * 12800))
            put(CHAN_LEVELS, bytes(data))
        last_end = max((stop for _, stop in spans.values()), default=self._first_arrangement())
        self.events[last_end:last_end] = block
        count = len(spans) + 1
        self.header = self.header[:10] + struct.pack("<H", count) + self.header[12:]
        return iid

    def add_sampler(
        self,
        name: str,
        sample: str,
        insert: int = 0,
        color: tuple[int, int, int] | None = None,
        volume: float | None = None,
        pan: float | None = None,
    ) -> int:
        """Add a Sampler channel playing `sample`, cloned from a sampler channel FL wrote."""
        seeds = [c.iid for c in self.channels() if c.kind == "sampler"]
        if not seeds:
            raise FlpError(
                "the template needs one Sampler channel (it can be empty) to build sample channels"
            )
        return self._clone_sampler(seeds[0], name, sample, insert, color, volume, pan)

    def _clone_sampler(
        self,
        seed: int | list[Event],
        name: str,
        sample: str,
        insert: int,
        color: tuple[int, int, int] | None,
        volume: float | None,
        pan: float | None,
    ) -> int:
        updates = [(SAMPLE_PATH, _utf16(wine.for_fl(sample)), 170)]
        return self._clone_channel_block(
            seed, name, insert, color, volume, pan, updates=updates, fresh=True
        )

    def set_channel_level(self, iid: int, position: float) -> None:
        """The volume knob of a channel, 0 to 1. A new channel has 0.78."""
        start, stop = self._channel_spans()[iid]
        ev = next((e for e in self.events[start:stop] if e.id == CHAN_LEVELS), None)
        if ev is None or len(ev.data) < 8:
            raise FlpError(f"channel {iid} has no volume to change")
        data = bytearray(ev.data)
        struct.pack_into("<I", data, 4, round(12800 * max(0.0, min(1.0, position))))
        ev.data, ev.raw = bytes(data), None

    def tune_sampler(self, iid: int, root: int | None = None, alone: int | None = None) -> None:
        """`root`: the MIDI note at which a Sampler channel plays its file as it is. `alone`: a
        cut group of its own, so that a new note ends the one before."""
        start, stop = self._channel_spans()[iid]
        block = self.events[start:stop]
        wanted = {CHAN_ROOT: root, CHAN_CUT: None if alone is None else alone | alone << 16}
        for eid, value in wanted.items():
            if value is None:
                continue
            block = [e for e in block if e.id != eid]
            at = next((k for k, e in enumerate(block) if e.id in (144, 32)), len(block))
            block.insert(at, Event(eid, struct.pack("<I", value)))
        self.events[start:stop] = block

    def add_plugin_from_fst(
        self,
        fst_path: str | Path,
        name: str | None = None,
        insert: int = 0,
        sf2_path: str | None = None,
        color: tuple[int, int, int] | None = None,
        volume: float | None = None,
        pan: float | None = None,
    ) -> int:
        """Clone a new generator plugin channel offline from an FL Studio `.fst` preset."""
        preset = read_fst(fst_path)
        chans = self.channels()
        if not chans:
            raise FlpError("the template needs at least one channel to build plugin channels")
        seed = next((c for c in chans if c.kind == "plugin"), chans[0])
        params = bytes(preset["params"])
        if sf2_path is not None:
            if "soundfont" not in preset["plugin"].lower():
                raise FlpError(f"preset plugin {preset['plugin']!r} is not SoundFont Player")
            params = patch_soundfont_blob(params, str(sf2_path))
        if color is None and preset["color"] and len(preset["color"]) >= 3:
            c = preset["color"]
            color = (c[0], c[1], c[2])
        updates: list[tuple[int, bytes, int | None]] = [
            (CHAN_TYPE, b"\x02", None),
            (PLUGIN_NAME, _utf16(preset["plugin"]), None),
        ]
        if preset["flags"]:
            updates.append((PLUGIN_FLAGS, preset["flags"], None))
        if params:
            updates.append((PLUGIN_PARAMS, params, None))
        return self._clone_channel_block(
            seed.iid,
            name or preset["name"],
            insert,
            color,
            volume,
            pan,
            updates=updates,
            drop_ids={SAMPLE_PATH},
            fresh=True,
        )

    def set_soundfont(self, channel_iid: int, sf2_path: str, name: str | None = None) -> None:
        """Swap the `.sf2` bank path on an existing SoundFont Player channel in this `.flp`."""
        spans = self._channel_spans()
        if channel_iid not in spans:
            raise FlpError(f"channel id {channel_iid} not found")
        s, e = spans[channel_iid]
        pname = next((_text(x.data) for x in self.events[s:e] if x.id == PLUGIN_NAME), "")
        if "soundfont" not in pname.lower():
            raise FlpError(
                f"channel {channel_iid} uses {pname or 'no plugin'}, not SoundFont Player"
            )
        ev = next((x for x in self.events[s:e] if x.id == PLUGIN_PARAMS), None)
        if ev is None:
            raise FlpError(f"channel {channel_iid} has no plugin state event ({PLUGIN_PARAMS})")
        ev.data, ev.raw = patch_soundfont_blob(ev.data, str(sf2_path)), None
        if name:
            cev = next((x for x in self.events[s:e] if x.id == CHAN_NAME), None)
            if cev is not None:
                cev.data, cev.raw = _utf16(name), None

    def _pattern_blocks(self) -> dict[int, dict[str, list[tuple[int, int]]]]:
        """pattern iid -> {'notes': [(start, end)], 'meta': [(start, end)]} event index ranges."""
        blocks: dict[int, dict[str, list[tuple[int, int]]]] = {}
        i = 0
        while i < len(self.events):
            if self.events[i].id != NEW_PAT:
                i += 1
                continue
            j = i + 1
            while j < len(self.events) and self.events[j].id in PATTERN_EVENTS:
                j += 1
            iid = struct.unpack("<H", self.events[i].data)[0]
            has_notes = any(e.id == NOTES for e in self.events[i:j])
            blocks.setdefault(iid, {"notes": [], "meta": []})[
                "notes" if has_notes else "meta"
            ].append((i, j))
            i = j
        return blocks

    def patterns(self) -> dict[int, dict]:
        out = {}
        for iid, b in self._pattern_blocks().items():
            name = ""
            for s, e in (*b["meta"], *b["notes"]):
                name = next((_text(x.data) for x in self.events[s:e] if x.id == PAT_NAME), name)
            n = sum(
                len(x.data) // NOTE.size
                for s, e in b["notes"]
                for x in self.events[s:e]
                if x.id == NOTES
            )
            out[iid] = {"name": name, "notes": n}
        return out

    def _record_size(self, data: bytes) -> int:
        """Playlist records are 32 bytes up to FL 20, 60 in FL 21-24, 80 in FL 25, and 88 in FL 26+;
        verify PL_BASE at +4 when non-empty, falling back to version-ordered divisibility."""
        vm = self._version_major()
        order = (
            (88, 80, 60, 32)
            if vm >= 26
            else (80, 88, 60, 32)
            if (vm == 25 or self.version.startswith("24.2.99"))
            else (60, 88, 80, 32)
            if vm >= 21
            else (32, 60, 80, 88)
        )
        if data:
            for size in order:
                if len(data) % size == 0 and all(
                    struct.unpack_from("<H", data, k + 4)[0] == PL_BASE
                    for k in range(0, len(data), size)
                ):
                    return size
        for size in order:
            if len(data) % size == 0:
                return size
        raise FlpError("unrecognised playlist layout; this project version is not supported")

    def playlist_items(self, arrangement: int | None = None) -> list[dict[str, int]]:
        ev = self._playlist_event(arrangement)
        size = self._record_size(ev.data)
        out = []
        for k in range(0, len(ev.data), size):
            pos, _, idx, length, rv = struct.unpack("<IHHIH", ev.data[k : k + 14])
            if idx >= PL_BASE:
                out.append(
                    {"position": pos, "pattern": idx - PL_BASE, "length": length, "track": 500 - rv}
                )
            else:
                out.append(
                    {
                        "position": pos,
                        "channel": idx,
                        "kind": "channel",
                        "length": length,
                        "track": 500 - rv,
                    }
                )
        return out

    def _playlist_event(self, arrangement: int | None) -> Event:
        """The clips of an arrangement; without a number, of the one that FL opens."""
        if arrangement is None:
            arrangement = self.current_arrangement()
        found = [e for e in self.events if e.id == PLAYLIST]
        if arrangement >= len(found):
            raise FlpError("project has no playlist data")
        return found[arrangement]

    def summary(self) -> dict:
        pats = self.patterns()
        has_playlist = any(e.id == PLAYLIST for e in self.events)
        return {
            "version": self.version,
            "ppq": self.ppq,
            "tempo": self.tempo,
            "channels": [[c.iid, c.name, c.kind] for c in self.channels()],
            "patterns": len(pats),
            "named_pattern_with_notes": self._seed_pattern() is not None,
            "sampler_channel": any(c.kind == "sampler" for c in self.channels()),
            "playlist_items": len(self.playlist_items()) if has_playlist else 0,
            "song_mode": self.song_mode,
            "automation": self.automation(),
        }

    # ---- patching

    def set_tempo(self, bpm: float) -> None:
        e = self.first(TEMPO)
        if e is None:
            raise FlpError("project has no tempo event")
        if not 10 <= bpm <= 522:
            raise FlpError("tempo must be 10-522 BPM")
        e.data, e.raw = struct.pack("<I", round(bpm * 1000)), None

    def _seed_pattern(self) -> int | None:
        for iid, b in self._pattern_blocks().items():
            if (
                b["notes"]
                and b["meta"]
                and any(x.id == PAT_NAME for s, e in b["meta"] for x in self.events[s:e])
            ):
                return iid
        return None

    def put_pattern(
        self,
        iid: int,
        notes: list[bytes],
        name: str,
        color: tuple[int, int, int] | None = None,
    ) -> None:
        """Set a pattern's notes and name. One that does not exist yet is cloned from a named
        pattern with notes, or written from nothing in a project without one."""
        blob = b"".join(sorted(notes, key=lambda n: struct.unpack_from("<I", n)[0]))
        blocks = self._pattern_blocks()
        if iid not in blocks:
            seed = self._seed_pattern()
            if seed is None:
                anchor = next(
                    (idx for idx, ev in enumerate(self.events) if ev.id in (NEW_ARR, PLAYLIST)),
                    len(self.events),
                )
                col = color or (153, 153, 153)
                self.events[anchor:anchor] = [
                    Event(NEW_PAT, struct.pack("<H", iid)),
                    Event(PAT_COLOR, bytes([*col, 0])),
                    Event(PAT_NAME, _utf16(name)),
                    Event(NOTES, blob),
                ]
                return
            self._clone_pattern(seed, iid)
            blocks = self._pattern_blocks()
        wrote_notes = False
        for s, e in blocks[iid]["notes"]:
            for x in self.events[s:e]:
                if x.id == NOTES:
                    x.data, x.raw = blob, None
                    wrote_notes = True
        if not wrote_notes and blob:
            meta_spans = blocks[iid]["meta"]
            if meta_spans:
                ins_at = meta_spans[-1][1]
                self.events.insert(ins_at, Event(NOTES, blob))
                blocks = self._pattern_blocks()
        wrote_name = False
        for s, e in blocks[iid]["meta"]:
            for x in self.events[s:e]:
                if x.id == PAT_NAME:
                    x.data, x.raw = _utf16(name), None
                    wrote_name = True
                elif x.id == PAT_COLOR and color is not None:
                    x.data, x.raw = bytes([*color, 0]), None
        if not wrote_name and name:
            target_spans = blocks[iid]["meta"] or blocks[iid]["notes"]
            if target_spans:
                self.events.insert(target_spans[0][0] + 1, Event(PAT_NAME, _utf16(name)))

    def _clone_pattern(self, seed: int, iid: int) -> None:
        b = self._pattern_blocks()
        copy = lambda s, e: [Event(x.id, x.data) for x in self.events[s:e]]  # noqa: E731
        for kind in ("meta", "notes"):  # insert the later block first so indices stay valid
            last = max((e for blk in b.values() for s, e in blk[kind]), default=None)
            if last is None:
                continue
            s, e = b[seed][kind][0]
            cloned = copy(s, e)
            cloned[0] = Event(NEW_PAT, struct.pack("<H", iid))
            self.events[last:last] = cloned

    def set_playlist(
        self,
        items: list[tuple[int, int, int, int]],
        mode: str = "append",
        arrangement: int | None = None,
        *,
        synthesize: bool = False,
        instead_of: Collection[int] = (),
    ) -> int:
        """items: (position ticks, pattern iid, length ticks, track 1-500); returns the count.

        `append` starts after the last existing clip, `merge` keeps existing clips, but those of
        the patterns `instead_of`, and places the new ones at their own positions, `replace` drops
        existing clips."""
        ev = self._playlist_event(arrangement)
        size = self._record_size(ev.data)
        old = [ev.data[k : k + size] for k in range(0, len(ev.data), size)]
        if not old and size in (60, 80, 88) and not synthesize:
            raise FlpError("the template playlist needs one clip to build on")
        start = 0
        if mode == "append" and old:
            start = max(
                struct.unpack_from("<I", r)[0] + struct.unpack_from("<I", r, 8)[0] for r in old
            )
            start = self.next_bar(start, arrangement)
        elif mode not in ("append", "replace", "merge"):
            raise FlpError("playlist mode must be append, merge or replace")
        kept = old if mode in ("append", "merge") else []
        if instead_of:
            gone = {PL_BASE + iid for iid in instead_of}
            kept = [r for r in kept if struct.unpack_from("<H", r, 6)[0] not in gone]
        first = self._next_clip_number(kept, size)
        # What a newer FL adds to a record is kept by cloning a pattern clip it wrote. The first
        # record is often an audio or automation clip, cut and faded, so only a whole one will do.
        seed = next((r for r in old if _is_whole_pattern(r)), None)
        new = [
            _clip_record(size, start + pos, PL_BASE + iid, length, track, first + k, seed=seed)
            for k, (pos, iid, length, track) in enumerate(items)
        ]
        self._write_clips(ev, kept + new)
        if new:
            self.set_song_mode(True)
        return len(new)

    @staticmethod
    def _next_clip_number(records: list[bytes], size: int) -> int:
        if size < 60:
            return 1
        return max((struct.unpack_from("<I", r, 32)[0] for r in records), default=0) + 1

    @staticmethod
    def _write_clips(ev: Event, records: list[bytes]) -> None:
        records.sort(
            key=lambda r: (struct.unpack_from("<I", r)[0], -struct.unpack_from("<H", r, 12)[0])
        )
        ev.data, ev.raw = b"".join(records), None

    def add_audio_clip(
        self,
        sample: str,
        position: int,
        length: int,
        track: int,
        *,
        name: str | None = None,
        insert: int = 0,
        color: tuple[int, int, int] | None = None,
        volume: float | None = None,
        pan: float | None = None,
        gain_db: float = 0.0,
        offset_s: float = 0.0,
        seconds: float | None = None,
        arrangement: int | None = None,
    ) -> int:
        """Place `sample` in the playlist as an audio clip (ticks); returns its channel id.

        The clip plays the file at its own speed from `offset_s` seconds in, and stops after
        `length` ticks. FL keeps that cut in milliseconds, so set the tempo first, and pass
        `seconds` (how long `length` lasts) when the tempo changes under the clip. `gain_db` is
        the clip's gain, which projects of FL 20 and older do not have."""
        ev = self._playlist_event(arrangement)
        size = self._record_size(ev.data)
        if position < 0 or length < 1 or not 0 <= offset_s < math.inf:
            raise FlpError("an audio clip needs position >= 0, length >= 1 (ticks), offset_s >= 0")
        if seconds is not None and not 0 < seconds < math.inf:
            raise FlpError("seconds is how long the audio clip lasts and must be above 0")
        if math.isnan(gain_db) or gain_db == math.inf:
            raise FlpError("the gain of an audio clip must be a number in dB")
        begin = 1000.0 * offset_s
        if seconds is None:
            seconds = length * 60.0 / (self.ppq * self.tempo)
        span = (begin, begin + 1000.0 * seconds)
        silent = gain_db == -math.inf
        gain = 0.0 if silent else 10 ** (max(-60.0, min(12.0, float(gain_db))) / 20)
        if size < 60 and abs(gain_db) > 0.005:
            raise FlpError("clip gain needs a project saved by FL Studio 21 or newer")
        _clip_record(size, position, 0, length, track, 1)  # a bad track fails before any change
        seeds = [c.iid for c in self.channels() if c.kind in ("audio", "sampler")]
        if not seeds:
            raise FlpError(
                "the template needs one Sampler channel (it can be empty) to build audio clips"
            )
        iid = self._clone_channel_block(
            seeds[0],
            name or Path(sample.replace("\\", "/")).stem,
            insert,
            color,
            volume,
            pan,
            updates=[
                (CHAN_TYPE, b"\x04", None),
                (CHAN_PARAMS, AUDIO_CLIP_DEFAULTS, None),
                (SAMPLE_PATH, _utf16(wine.for_fl(sample)), 170),
            ],
            fresh=True,
        )
        old = [ev.data[k : k + size] for k in range(0, len(ev.data), size)]
        number = self._next_clip_number(old, size)
        rec = _clip_record(size, position, iid, length, track, number, gain, span)
        self._write_clips(ev, [*old, rec])
        self.set_song_mode(True)
        return iid

    def _version_major(self) -> int:
        head = self.version.split(".")[0]
        return int(head) if head.isdigit() else 0

    def _arrangement_bounds(self, arrangement: int | None = None) -> tuple[int, int]:
        if arrangement is None:
            arrangement = self.current_arrangement()
        arrs = [i for i, e in enumerate(self.events) if e.id == NEW_ARR]
        if not arrs:
            ev = self._playlist_event(arrangement)
            idx = self.events.index(ev)
            return idx, len(self.events)
        if arrangement >= len(arrs):
            raise FlpError("project has no playlist data")
        start = arrs[arrangement]
        stop = arrs[arrangement + 1] if arrangement + 1 < len(arrs) else len(self.events)
        return start, stop

    def markers(self, arrangement: int | None = None) -> list[dict[str, Any]]:
        """Return arrangement time markers (position ticks, flags, name, event indices)."""
        start, stop = self._arrangement_bounds(arrangement)
        pl_idx = next(
            (i for i in range(start, stop) if self.events[i].id == PLAYLIST),
            start,
        )
        out: list[dict[str, Any]] = []
        i = pl_idx + 1
        while i < stop:
            if self.events[i].id != TIME_MARKER_POS:
                i += 1
                continue
            raw_val = struct.unpack("<I", self.events[i].data)[0]
            flags, pos = raw_val >> 24, raw_val & 0x00FFFFFF
            name, name_idx = "", None
            j = i + 1
            while j < stop and self.events[j].id not in (TIME_MARKER_POS, NEW_ARR, PLAYLIST, 238):
                if self.events[j].id == TIME_MARKER_NAME:
                    name = _text(self.events[j].data)
                    name_idx = j
                    break
                j += 1
            out.append(
                {
                    "position": pos,
                    "flags": flags,
                    "name": name,
                    "idx_pos": i,
                    "idx_name": name_idx,
                }
            )
            i = max(i + 1, j + 1)
        return out

    def set_end_marker(
        self, ticks: int, arrangement: int | None = None, *, create: bool = True
    ) -> dict[str, Any] | None:
        """Move the arrangement 'end' marker to `ticks` (preserving upper flag bits), or insert."""
        if ticks < 0:
            raise FlpError("end marker ticks must be >= 0")
        existing = _end_marker(self.markers(arrangement))
        if existing is not None:
            begin = existing["idx_pos"]
            stop = (existing["idx_name"] or begin) + 1
            block = self.events[begin:stop]
            old_raw = struct.unpack("<I", block[0].data)[0]
            new_raw = (old_raw & 0xFF000000) | (ticks & 0x00FFFFFF)
            block[0].data, block[0].raw = struct.pack("<I", new_raw), None
            del self.events[begin:stop]
            at = self._marker_place(ticks, arrangement)
            self.events[at:at] = block
            return {"action": "updated", "position": ticks}
        if not create:
            return None
        return self.add_marker(ticks, "end", arrangement=arrangement)

    def _marker_place(self, ticks: int, arrangement: int | None) -> int:
        """Where a marker's events go: FL stores the markers in the order of their time."""
        marks = self.markers(arrangement)
        later = next((m for m in marks if m["position"] > ticks), None)
        if later is not None:
            return later["idx_pos"]
        if marks:
            return (marks[-1]["idx_name"] or marks[-1]["idx_pos"]) + 1
        start, stop = self._arrangement_bounds(arrangement)
        return next(
            (i + 1 for i in range(start, stop) if self.events[i].id == PLAYLIST),
            stop,
        )

    def add_marker(
        self,
        ticks: int,
        name: str,
        *,
        mode: int = 0,
        ts_num: int = 4,
        ts_den: int = 4,
        arrangement: int | None = None,
    ) -> dict[str, Any]:
        """Insert a playlist marker (mode=8 for time-signature change) into `arrangement`."""
        if ticks < 0:
            raise FlpError("marker ticks must be >= 0")
        if not (1 <= ts_num <= 16 and ts_den in (1, 2, 4, 8, 16)):
            raise FlpError(f"invalid time signature {ts_num}/{ts_den}")
        anchor = self._marker_place(ticks, arrangement)
        raw_pos = ((int(mode) & 0xFF) << 24) | (int(ticks) & 0x00FFFFFF)
        block = [
            Event(TIME_MARKER_POS, struct.pack("<I", raw_pos)),
            Event(TIME_MARKER_NUM, bytes([ts_num])),
            Event(TIME_MARKER_DEN, bytes([ts_den])),
            Event(TIME_MARKER_NAME, _utf16(name)),
        ]
        self.events[anchor:anchor] = block
        return {
            "action": "created",
            "position": ticks,
            "name": name,
            "mode": int(mode),
            "ts": [int(ts_num), int(ts_den)],
        }

    def set_time_signature(
        self, numerator: int, denominator: int, *, ticks: int = 0, arrangement: int | None = None
    ) -> dict[str, Any]:
        """Insert a time-signature marker (`mode=8`) at `ticks` in `arrangement`."""
        return self.add_marker(
            ticks,
            f"{numerator}/{denominator}",
            mode=8,
            ts_num=numerator,
            ts_den=denominator,
            arrangement=arrangement,
        )

    def _bar_lengths(self, arrangement: int | None = None) -> list[tuple[int, int]]:
        """(tick, ticks to the bar) from tick 0. A marker with a time signature starts a new bar."""
        return [(at, max(1, 4 * self.ppq * n // d)) for at, n, d in self.signatures(arrangement)]

    def own_signature(self) -> tuple[int, int]:
        own = [self.first(eid) for eid in SIGNATURE]
        num, den = (ev.data[0] if ev is not None and ev.data[0] else 4 for ev in own)
        return num, den

    def signatures(self, arrangement: int | None = None) -> list[tuple[int, int, int]]:
        """(tick, beats, beat unit) from tick 0: the project's own, then the markers with one."""
        steps = {0: self.own_signature()}
        for mark in self.markers(arrangement):
            if mark["flags"] == 8:
                held = {e.id: e.data[0] for e in self.events[mark["idx_pos"] + 1 :][:3] if e.data}
                num, den = held.get(TIME_MARKER_NUM) or 4, held.get(TIME_MARKER_DEN) or 4
                steps[mark["position"]] = (num, den)
        return [(at, n, d) for at, (n, d) in sorted(steps.items())]

    def bars_at(self, ticks: int, arrangement: int | None = None) -> float:
        """How many bars lie before `ticks`."""
        steps = self._bar_lengths(arrangement)
        ends = [*(at for at, _ in steps[1:]), ticks]
        return sum(
            max(0, min(end, ticks) - at) / bar for (at, bar), end in zip(steps, ends, strict=True)
        )

    def next_bar(self, ticks: int, arrangement: int | None = None) -> int:
        """The first bar line at or after `ticks`."""
        steps = self._bar_lengths(arrangement)
        at, bar = max(s for s in steps if s[0] <= ticks)
        line = at - (at - ticks) // bar * bar
        return min([line, *(s[0] for s in steps if s[0] >= ticks)])

    def tempo_steps(self, arrangement: int | None = None) -> list[tuple[int, float]]:
        """The tempo as (tick, bpm) steps from tick 0: the project's own and the tempo events of
        the patterns and of the automation clips in the playlist."""
        if self.first(PLAYLIST) is None:
            return [(0, self.tempo)]
        events: dict[int, list[tuple[int, float]]] = {}
        for pat, ev in self._automation_events():
            for tick, rid, val in struct.iter_unpack("<IIi", ev.data[: len(ev.data) // 12 * 12]):
                if rid == REC_TEMPO:
                    events.setdefault(pat, []).append((tick, val / 1000))
        from fl_mcp import clips

        steps = {0: self.tempo, **dict(clips.tempo(self, arrangement))}
        if events:
            data = self._playlist_event(arrangement).data
            size = self._record_size(data)
            for n, it in enumerate(self.playlist_items(arrangement)):
                skip = max(0, struct.unpack_from("<i", data, n * size + 24)[0])
                for tick, bpm in events.get(it.get("pattern", -1), ()):
                    if skip <= tick < skip + it["length"] and bpm > 0:
                        steps[it["position"] + tick - skip] = bpm
        return sorted(steps.items())

    def insert_names(self) -> dict[int, Event]:
        """The name event of every named mixer insert (0 = Master).

        FL writes a name only for an insert that has one, just before that insert's block, so
        the insert number is the count of blocks that ended before it (584 names in 100 real
        projects). A stream without insert blocks numbers its names in order."""
        blocks = any(ev.id == INSERT_OUTPUT for ev in self.events)
        out: dict[int, Event] = {}
        at = 0
        for ev in self.events:
            if ev.id == INSERT_NAME:
                out[at] = ev
                at += 0 if blocks else 1
            elif ev.id == INSERT_OUTPUT:
                at += 1
        return out

    def rename_insert(self, insert: int, name: str) -> bool:
        """Rename mixer insert (0 = Master, 1..N = Insert 1..N) via INSERT_NAME (event 204)."""
        ev = self.insert_names().get(insert)
        if ev is not None:
            ev.data, ev.raw = _utf16(name), None
            return True
        blocks = self._insert_blocks()
        if not 0 <= insert < len(blocks):
            return False
        self.events.insert(blocks[insert], Event(INSERT_NAME, _utf16(name)))
        return True

    def patch_init_events(
        self, updates: dict[tuple[int, int], int], *, append_missing: bool = True, slot: int = 0
    ) -> int:
        """Patch/append FLP_InitEvents (id=225, 12-byte <IIi) records keyed by (insert, param_lo).

        param_lo: 0x1fc0=fader (12800=0 dB), 0x1fc1=pan (-6400..6400), 0x1fc2=stereo sep
        (64=mono, -64=side doubled, see `stereo_raw`), 0x2000+dst=send level to insert dst
        (0..12800); of an effect `slot`: 0x1f00=on, 0x1f01=mix (12800=100 %).
        """
        ev = self.first(INIT_EVENTS)
        if ev is None:
            if not append_missing:
                return 0
            buf = bytearray()
            ev = Event(INIT_EVENTS, b"")
            anchor = self._first_arrangement()
            self.events.insert(anchor, ev)
        else:
            buf = bytearray(ev.data)
        remaining = {
            (self.mixer_ids() + int(ins) * 0x40 + slot, int(lo)): int(v)
            for (ins, lo), v in updates.items()
        }
        changed = 0
        for off in range(0, len(buf) - 11, 12):
            _a, b, _val = struct.unpack_from("<IIi", buf, off)
            key = (b >> 16, b & 0xFFFF)
            if key in remaining:
                struct.pack_into("<i", buf, off + 8, remaining.pop(key))
                changed += 1
        if append_missing and remaining:
            for (hi, lo), val in remaining.items():
                buf.extend(struct.pack("<IIi", 0, (hi << 16) | (lo & 0xFFFF), val))
                changed += 1
        ev.data, ev.raw = bytes(buf), None
        return changed

    def set_mixer_fader(
        self, insert: int, gain_db: float | None = None, *, raw: int | None = None
    ) -> int:
        """Set offline mixer insert fader in InitEvents (12800 = 0 dB unity)."""
        if raw is None:
            if gain_db is None:
                raise FlpError("set_mixer_fader needs gain_db or raw")
            raw = max(0, min(16000, int(round(12800 * fader_position(gain_db)))))
        return self.patch_init_events({(insert, 0x1FC0): int(raw)})

    def set_mixer_pan(self, insert: int, pan: float) -> int:
        """Set offline mixer insert pan (-1.0 left .. +1.0 right) in InitEvents."""
        raw = max(-6400, min(6400, int(round(float(pan) * 6400))))
        return self.patch_init_events({(insert, 0x1FC1): raw})

    def set_mixer_stereo(self, insert: int, separation: float) -> int:
        """Set offline mixer stereo separation (-1.0 merged .. +1.0 separated) in InitEvents."""
        return self.patch_init_events({(insert, 0x1FC2): stereo_raw(separation)})

    def set_mixer_send(self, src_insert: int, dst_insert: int, level: float) -> int:
        """Set offline mixer send level (0.0..1.0 -> 0..12800) from src_insert to dst_insert."""
        self._route(int(src_insert), int(dst_insert))
        raw = max(0, min(12800, int(round(max(0.0, min(1.0, float(level))) * 12800))))
        return self.patch_init_events({(src_insert, 0x2000 + int(dst_insert)): raw})

    def _insert_blocks(self) -> list[int]:
        """Where the block of each mixer insert starts, the master first. The last block of a
        mixer is no insert: it holds FL's "Current" track."""
        blocks = [i for i, e in enumerate(self.events) if e.id == INSERT_FLAGS]
        return blocks[:-1] or blocks

    def last_insert(self) -> int:
        return len(self._insert_blocks()) - 1 if self._has_mixer() else self._max_insert()

    def _has_mixer(self) -> bool:
        return any(e.id == INSERT_FLAGS for e in self.events)

    def add_inserts(self, last: int) -> bool:
        """Give the mixer its inserts up to `last`. FL 25 saves as many as a project has, often
        16; a channel can go to a higher one only when the file holds it."""
        have = self.last_insert()
        more = min(last, self._max_insert()) - have
        if more <= 0:
            return False
        ends = [i for i, e in enumerate(self.events) if e.id == INSERT_OUTPUT]
        if len(ends) < 2:
            return False  # a mixer cut down to its master: nothing to copy an insert from
        plain = (42, INSERT_FLAGS, INSERT_SLOTS, SLOT_END, INSERT_ROUTES)
        plain += (165, 166, 49, 154, INSERT_OUTPUT)
        current = self.events[ends[-2] + 1 : ends[-1] + 1]

        shape = list(current)
        bare = not any(e.id == INSERT_ROUTES for e in current)
        if bare:  # FL 24.2 writes no routes for a track that plays nowhere
            slots = [i for i, e in enumerate(current) if e.id == SLOT_END]
            shape.insert(slots[-1] + 1 if slots else -1, Event(INSERT_ROUTES, b"\x00"))

        def empty(flags: int, plays: bool) -> list[Event]:
            own = {INSERT_FLAGS: struct.pack("<III", 0, flags, 0), INSERT_ROUTES: bytes([plays])}
            ids = [i for i in plain if plays or not bare or i != INSERT_ROUTES]
            return [Event(e.id, own.get(e.id, e.data)) for e in shape if e.id in ids]

        blocks = [e for _ in range(more) for e in empty(0x4C, True)]
        if have + 1 in self.inserts_in_use():
            # A file written for more inserts than it has: this block was meant for a channel.
            for e in shape:
                if e.id == INSERT_FLAGS:
                    e.data, e.raw = struct.pack("<III", 0, 0x4C, 0), None
                elif e.id == INSERT_ROUTES:
                    e.data, e.raw = b"\x01" + e.data[1:], None
            current = [*shape, *blocks[: -len(blocks) // more], *empty(0x0C, False)]
        else:
            current = [*blocks, *current]
        self.events[ends[-2] + 1 : ends[-1] + 1] = current
        count = self.first(MIXER_BLOCKS)
        if count is not None:
            count.data, count.raw = struct.pack("<H", len(ends) + more), None
        return True

    def need_insert(self, insert: int) -> None:
        last = self.last_insert()
        if not 0 <= insert <= last:
            raise FlpError(f"mixer insert {insert} is not in the project (0..{last})")

    def set_insert(
        self,
        insert: int,
        *,
        name: str | None = None,
        gain_db: float | None = None,
        pan: float | None = None,
        stereo: float | None = None,
        sends: dict[int, float] | None = None,
    ) -> dict[str, Any]:
        """Configure a mixer insert offline (name, fader dB, pan, stereo sep, sends) in 1 call.

        `sends` is `{target insert: level}`, level 0 to 1 on FL's fader curve, 1 = 0 dB."""
        self.need_insert(insert)
        updates: dict[tuple[int, int], int] = {}
        if gain_db is not None:
            raw_v = max(0, min(16000, int(round(12800 * fader_position(gain_db)))))
            updates[(insert, 0x1FC0)] = raw_v
        if pan is not None:
            updates[(insert, 0x1FC1)] = max(-6400, min(6400, int(round(float(pan) * 6400))))
        if stereo is not None:
            updates[(insert, 0x1FC2)] = stereo_raw(stereo)
        for dst, lvl in (sends or {}).items():
            self._route(insert, int(dst))
            raw_s = max(0, min(12800, int(round(max(0.0, min(1.0, float(lvl))) * 12800))))
            updates[(insert, 0x2000 + int(dst))] = raw_s
        renamed = self.rename_insert(insert, name) if name is not None else False
        patched = self.patch_init_events(updates) if updates else 0
        return {"insert": insert, "renamed": renamed, "patched_init_events": patched}

    def _route(self, insert: int, target: int) -> None:
        """Open the route from one insert to another; FL ignores a send level without it."""
        blocks = self._insert_blocks()
        if not blocks:  # every project FL saves has them
            return
        if not (0 <= insert < len(blocks) and 0 <= target < len(blocks)):
            raise FlpError(
                f"cannot send mixer insert {insert} to {target}: the project has the inserts "
                f"0..{len(blocks) - 1}"
            )
        if insert == 0 or insert == target:
            why = "to itself" if insert else "anywhere: it is the master"
            raise FlpError(f"cannot send mixer insert {insert} {why}")
        for i in range(blocks[insert], len(self.events)):
            ev = self.events[i]
            if ev.id == INSERT_ROUTES:
                routes = bytearray(ev.data.ljust(target + 1, b"\x00"))
                routes[target] = 1
                ev.data, ev.raw = bytes(routes), None
                return
            if ev.id in (INSERT_OUTPUT, 165):
                routes = bytearray(target + 1)
                routes[0] = routes[target] = 1
                self.events.insert(i, Event(INSERT_ROUTES, bytes(routes)))
                return

    def _insert_effect(
        self, insert: int, name: str
    ) -> tuple[Event | None, int, tuple[int, int] | None]:
        """(state event, slot) of the effect `name` on an insert, and (event index, slot) of the
        first free slot."""
        blocks = self._insert_blocks()
        if not 0 <= insert < len(blocks):
            raise FlpError(f"mixer insert {insert} is not in the project (0..{len(blocks) - 1})")
        free: tuple[int, int] | None = None
        begin = blocks[insert] + 1
        for i in range(begin, len(self.events)):
            if self.events[i].id == INSERT_OUTPUT:
                break
            if self.events[i].id != SLOT_END:
                continue
            slot = struct.unpack("<H", self.events[i].data)[0]
            held = {e.id: e for e in self.events[begin:i]}
            begin = i + 1
            if PLUGIN_NAME not in held:
                free = free or (i, slot)
            elif _text(held[PLUGIN_NAME].data) == name and PLUGIN_PARAMS in held:
                return held[PLUGIN_PARAMS], slot, free
        return None, -1, free

    def effect_slot(self, insert: int, name: str) -> int:
        """The slot that holds the effect `name` on a mixer insert."""
        held, slot, _ = self._insert_effect(insert, name)
        if held is None:
            raise FlpError(f"mixer insert {insert} has no {name} to automate")
        return slot

    def set_insert_effect(self, insert: int, name: str, state: bytes) -> int:
        """Give a mixer insert the effect `name` with the plugin state `state`; returns its slot.

        An effect of that name that is already on the insert is changed, otherwise the first free
        slot takes it."""
        held, slot, free = self._insert_effect(insert, name)
        if held is not None:
            held.data, held.raw = state, None
            return slot
        if free is None:
            self._ten_slots(insert)
            free = next(iter(self.free_slots(insert)), None)
        if free is None:
            raise FlpError(f"mixer insert {insert} has no free effect slot for {name}")
        self.fill_slot(insert, free[1], name, state)
        return free[1]

    def _slots_said(self, insert: int) -> tuple[Event | None, int, int]:
        """(what FL 26.2 says of the number of slots, index of the last slot's end, slots)."""
        said, at, have = None, 0, 0
        for i in range(self._insert_blocks()[insert] + 1, len(self.events)):
            ev = self.events[i]
            if ev.id == INSERT_OUTPUT:
                break
            if ev.id == INSERT_SLOTS:
                said, at = ev, i
            elif ev.id == SLOT_END:
                at, have = i, struct.unpack("<H", ev.data)[0] + 1
        return said, at, have

    def _ten_slots(self, insert: int) -> None:
        """Give an insert that FL 26.2 saved with fewer slots the ten that the others have."""
        said, at, have = self._slots_said(insert)
        if said is None and not have:
            raise FlpError(
                f"this project was saved by FL Studio {self.version}, which keeps effects in "
                "another way: save it once in a newer FL Studio"
            )
        if said is None or have >= 10:
            return
        new = [Event(SLOT_END, struct.pack("<H", slot)) for slot in range(have, 10)]
        self.events[at + 1 : at + 1] = new
        said.data, said.raw = b"\x0a", None

    def free_slots(self, insert: int) -> list[tuple[int, int]]:
        """(event index, slot) of every empty effect slot of an insert, in order. The slots that
        an insert of FL 26.2 can still get have the index behind its last one."""
        out, empty = [], True
        for i in range(self._insert_blocks()[insert] + 1, len(self.events)):
            ev = self.events[i]
            if ev.id == INSERT_OUTPUT:
                break
            if ev.id == PLUGIN_NAME:
                empty = False
            elif ev.id == SLOT_END:
                if empty:
                    out.append((i, struct.unpack("<H", ev.data)[0]))
                empty = True
        said, at, have = self._slots_said(insert)
        return out + [(at + 1, slot) for slot in range(have, 10) if said is not None]

    def fill_slot(self, insert: int, slot: int, name: str, state: bytes) -> None:
        """Write the effect `name` with the plugin state `state` into an empty slot."""
        self._ten_slots(insert)
        at = next((i for i, s in self.free_slots(insert) if s == slot), None)
        if at is None:
            raise FlpError(f"effect slot {slot} of mixer insert {insert} is not free")
        self.events[at:at] = [
            Event(PLUGIN_NAME, _utf16(name)),
            Event(PLUGIN_FLAGS, struct.pack("<5I", insert, slot, 2, 0, 0x140) + bytes(32)),
            Event(155, bytes(4)),
            Event(CHAN_COLOR, bytes.fromhex("48515600")),
            *([Event(41, b"\x00")] if self._version_major() >= 21 else []),
            Event(PLUGIN_PARAMS, state),
        ]

    def set_insert_eq(self, insert: int, bands: list[dict[str, Any]]) -> int:
        """A Fruity Parametric EQ 2 on a mixer insert; see `eq2_state` for the bands."""
        return self.set_insert_effect(insert, EQ2_NAME, eq2_state(bands))

    def set_insert_compressor(self, insert: int, **settings: Any) -> int:
        """A Fruity Compressor on a mixer insert; see `compressor_state` for the settings."""
        return self.set_insert_effect(insert, COMP_NAME, compressor_state(**settings))

    def patch_fruity_reeverb2(
        self,
        *,
        insert: int | None = None,
        occurrence: int = 0,
        highcut_hz: float | None = None,
        lowcut_hz: float | None = None,
        size: float | None = None,
        diffusion: int | None = None,
        decay_s: float | None = None,
        predelay_ms: float | None = None,
        damping_hz: float | None = None,
        wet: float | None = None,
        mod: float | None = None,
        send_bus: bool = False,
    ) -> list[int] | None:
        """Set a Fruity Reeverb 2 offline; returns its raw state, None when there is none.

        With `insert` it is the one on that mixer insert, which gets one if it has none; without,
        the one at `occurrence` in the project. `size`, `diffusion`, `wet` and `mod` are in % (a
        size up to 1 is a share). When `send_bus=True` the dry signal is off and `wet` stays in
        100..125 (default 115), so a reverb send never loses its return or doubles the dry sound.
        """
        if insert is not None:
            ev = self._insert_effect(insert, REEVERB2_NAME)[0]
            if ev is None:
                self.set_insert_effect(insert, REEVERB2_NAME, REEVERB2_DEFAULTS)
                ev = self._insert_effect(insert, REEVERB2_NAME)[0]
        else:
            found = []
            for i, e in enumerate(self.events):
                if e.id == PLUGIN_NAME and "reeverb 2" in _text(e.data).lower():
                    states = (x for x in self.events[i : i + 10] if x.id == PLUGIN_PARAMS)
                    found += [x for x in states if len(x.data) >= 56][:1]
            ev = found[occurrence] if occurrence < len(found) else None
        if ev is None:
            return None
        count = min(16, len(ev.data) // 4)
        vals = list(struct.unpack_from(f"<{count}i", ev.data))
        tail = bytearray(ev.data[4 * count :])
        if send_bus:
            wet = max(100, min(125, 115 if wet is None else wet))
        if size is not None and size <= 1:
            size *= 100
        updates = {
            "lowcut": lowcut_hz,
            "highcut": None if highcut_hz is None else highcut_hz / 100,
            "predelay": None if predelay_ms is None else predelay_ms * 192 / 500,
            "size": size,
            "diffusion": diffusion,
            "decay": None if decay_s is None else decay_s * 10,
            "damping": None if damping_hz is None else damping_hz / 100,
            "dry": 0 if send_bus else None,
            "wet": None if wet is None else max(0, min(125, wet)) * 1.28,
            "mod": None if mod is None else mod * 20.48,
        }
        for key, value in updates.items():
            if value is not None and REEVERB2_FIELDS[key] < count:
                vals[REEVERB2_FIELDS[key]] = round(value)
        if predelay_ms is not None and tail:
            tail[0] = 0
        ev.data, ev.raw = struct.pack(f"<{count}i", *vals) + bytes(tail), None
        return vals

    def add_sampler_from_donor(
        self,
        donor: "Flp | str | Path",
        name: str,
        sample: str,
        insert: int = 0,
        color: tuple[int, int, int] | None = None,
        volume: float | None = None,
        pan: float | None = None,
    ) -> int:
        """Clone a Sampler channel from `donor` `.flp` when this project lacks a Sampler seed."""
        src = donor if isinstance(donor, Flp) else Flp.open(donor)
        seeds = [c.iid for c in src.channels() if c.kind == "sampler"]
        if not seeds:
            raise FlpError("donor .flp has no Sampler channel to clone")
        block = src.events[slice(*src._channel_spans()[seeds[0]])]
        return self._clone_sampler(block, name, sample, insert, color, volume, pan)

    def set_tempo_map(
        self,
        points: list[tuple[int, float]],
        *,
        pattern_iid: int | None = None,
        arrangement: int | None = None,
    ) -> dict[str, Any]:
        """Write a multi-point tempo map: base TEMPO plus REC_Tempo event automation.

        The points go to the dedicated automation pattern unless `pattern_iid` names a pattern
        that holds notes."""
        if not points:
            raise FlpError("tempo map needs at least one (ticks, bpm) point")
        ordered = sorted((int(t), float(b)) for t, b in points)
        if ordered[0][0] < 0 or any(not 10.0 <= b <= 522.0 for _, b in ordered):
            raise FlpError("tempo points need ticks >= 0 and bpm in 10..522")
        self.set_tempo(ordered[0][1])
        lane = [(tick, int(round(bpm * 1000))) for tick, bpm in ordered]
        blocks = self._pattern_blocks()
        if pattern_iid in blocks and blocks[pattern_iid]["notes"]:
            auto_blob = b"".join(struct.pack("<IIi", t, REC_TEMPO, v) for t, v in lane)
            s, e = blocks[pattern_iid]["notes"][0]
            existing_auto = next((x for x in self.events[s:e] if x.id == AUTOMATION_DATA), None)
            if existing_auto is not None:
                existing_auto.data, existing_auto.raw = auto_blob, None
            else:
                self.events.insert(e, Event(AUTOMATION_DATA, auto_blob))
            target_pat = pattern_iid
        else:
            target_pat = self.set_automation({REC_TEMPO: lane}, arrangement=arrangement)["pattern"]
        return {"base_bpm": ordered[0][1], "points": len(ordered), "pattern": target_pat}

    def _hidden_arrangement(self) -> Event | None:
        """The first arrangement when none has number 0, which is the one FL opens."""
        arrs = [ev for ev in self.events if ev.id == NEW_ARR]
        if self.first(CURRENT_ARR) is not None or any(not any(ev.data) for ev in arrs):
            return None
        return arrs[0] if arrs else None

    def _blank_samplers(self) -> dict[int, Event]:
        """Channels whose Sampler settings are all zero: FL plays them as silence."""
        out: dict[int, Event] = {}
        for iid, (s, e) in self._channel_spans().items():
            for ev in self.events[s:e]:
                if ev.id == CHAN_PARAMS and not any(ev.data):
                    out[iid] = ev
        return out

    def mend(self) -> list[str]:
        """Put right what makes FL open a hand-written template as silence or drop the names in it;
        what was done.

        FL Studio never writes any of these faults (101 saved projects), but the starter templates
        of earlier FL-MCP versions have them. A project FL saved comes back unchanged."""
        done = []
        arr = self._hidden_arrangement()
        if arr is not None:
            arr.data, arr.raw = struct.pack("<H", 0), None
            at = next(i for i, ev in enumerate(self.events) if ev is arr) + 1
            if at < len(self.events) and self.events[at].id == CHAN_NAME:
                self.events[at] = Event(ARR_NAME, self.events[at].data)
            done.append("the arrangement got number 0, the one FL opens")
        blank = self._blank_samplers()
        for ev in blank.values():
            ev.data, ev.raw = SAMPLER_DEFAULTS, None
        if blank:
            done.append(f"{len(blank)} Sampler channels with blank settings got FL's defaults")
        bare = [
            ev
            for s, e in self._channel_spans().values()
            for ev in self.events[s:e]
            if ev.id == PLUGIN_FLAGS and not any(ev.data)
        ]
        for ev in bare:
            ev.data, ev.raw = CHANNEL_WRAPPER, None
        if bare:
            done.append(f"{len(bare)} channels keep their names and colours in FL")
        stray, in_mixer = [], False
        for k in range(self._first_arrangement(), len(self.events)):
            eid = self.events[k].id
            in_mixer = eid == INSERT_FLAGS or (in_mixer and eid != INSERT_OUTPUT)
            if eid == CHAN_NAME and not in_mixer:
                stray.append(k)
        for k in reversed(stray):
            del self.events[k]
        if stray:
            done.append("a name that belongs to nothing is gone: FL gave it to the last channel")
        if not self._has_mixer():
            self._add_mixer()
            done.append("the mixer got its inserts, so names, sends and effects reach FL")
        last = self.last_insert()
        if self.add_inserts(max(self.inserts_in_use(), default=0)):
            done.append(f"the mixer got its inserts after {last}, which channels play into")
        return done

    def _add_mixer(self) -> None:
        """Write the empty mixer FL saves with every project: 126 inserts and the current one."""
        blocks = []
        for n in range(127):
            plays = 0 < n < 126  # into the master
            blocks += [
                Event(INSERT_FLAGS, struct.pack("<III", 0, 0x4C if plays else 0x0C, 0)),
                *(Event(SLOT_END, struct.pack("<H", slot)) for slot in range(10)),
                Event(INSERT_ROUTES, bytes([plays])),
                Event(165, bytes(4)),
                Event(154, b"\xff" * 4),
                Event(INSERT_OUTPUT, b"\xff" * 4 if n else bytes(4)),
            ]
        at = next((k for k, ev in enumerate(self.events) if ev.id == INIT_EVENTS), None)
        at = self._first_arrangement() if at is None else at
        self.events[at:at] = blocks

    def muted_tracks(self, arrangement: int | None = None) -> set[int]:
        """Playlist tracks that are switched off."""
        start, stop = self._arrangement_bounds(arrangement)
        return {
            struct.unpack_from("<I", ev.data)[0]
            for ev in self.events[start:stop]
            if ev.id == TRACK_DATA and len(ev.data) > 12 and not ev.data[12]
        }

    def silence_causes(self) -> list[str]:
        """What in the file makes FL play part of it, or all of it, as silence."""
        out = []
        if self._hidden_arrangement() is not None:
            out.append("no arrangement has number 0: FL opens an empty playlist")
        blank = self._blank_samplers()
        if blank:
            out.append(f"{len(blank)} Sampler channels have blank settings and play silence")
        last = self.last_insert()
        beyond = sorted(n for n in self.inserts_in_use() if n > last)
        if beyond:
            out.append(
                f"channels play into mixer inserts the project does not have (0..{last}): "
                + ", ".join(map(str, beyond))
            )
        if self.first(PLAYLIST) is None:
            return out
        items = self.playlist_items()
        muted = sorted(self.muted_tracks() & {it["track"] for it in items})
        if muted:
            out.append(f"clips on muted playlist tracks stay silent: {', '.join(map(str, muted))}")
        data = self._playlist_event(None).data
        size = self._record_size(data)
        audio = {c.iid for c in self.channels() if c.kind == "audio"}
        gone = sum(
            struct.unpack_from("<H", data, k + 6)[0] in audio
            and struct.unpack_from("<f", data, k + CLIP_GAIN_AT)[0] == 0
            for k in (range(0, len(data), size) if size >= 60 else ())
        )
        if gone:
            out.append(f"{gone} audio clips have a gain of 0 and play silence")
        off = sum(
            bool(struct.unpack_from("<H", data, k + CLIP_FLAGS_AT)[0] & CLIP_MUTED)
            for k in range(0, len(data), size)
        )
        if off:
            out.append(f"{off} playlist clips are muted and stay silent")
        played, spans = self._played(), self._channel_spans()
        idle = [
            c.name
            for c in self.channels()
            if c.iid in played and c.kind != "automation" and not self._is_on(*spans[c.iid])
        ]
        if idle:
            more = f" and {len(idle) - 12} more" if len(idle) > 12 else ""
            out.append(f"switched-off channels stay silent: {', '.join(idle[:12])}{more}")
        return out

    def _is_on(self, start: int, stop: int) -> bool:
        return all(ev.data[0] for ev in self.events[start:stop] if ev.id == CHAN_ENABLED)

    def set_channel_enabled(self, iid: int, on: bool) -> None:
        """Switch a channel on or off (the green light in the Channel Rack)."""
        spans = self._channel_spans()
        if iid not in spans:
            raise FlpError(f"channel id {iid} not found")
        s, e = spans[iid]
        ev = next((x for x in self.events[s:e] if x.id == CHAN_ENABLED), None)
        if ev is None:
            raise FlpError(f"channel {iid} has no on/off event to change")
        ev.data, ev.raw = bytes([1 if on else 0]), None

    def _channel_insert(self, start: int, stop: int) -> int:
        insert = 0
        for ev in self.events[start:stop]:
            if ev.id == CHAN_ROUTE:
                insert = ev.data[0]
            elif ev.id == CHAN_ROUTE_16:
                insert = struct.unpack("<H", ev.data)[0]
        return insert

    def sounding_inserts(self) -> list[int]:
        """The mixer inserts that channels with notes or clips in the playlist play into.

        The notes of a Layer play other channels, so with one of those every channel counts."""
        kinds = {c.iid: c.kind for c in self.channels()}
        played = self._played()
        layered = any(kinds.get(iid) == "layer" for iid in played)
        found = set()
        for iid, span in self._channel_spans().items():
            plays = kinds[iid] not in ("layer", "automation") and (layered or iid in played)
            if plays and self._is_on(*span):
                found.add(self._channel_insert(*span))
        return sorted(n for n in found if n <= self.last_insert())

    def _played(self) -> set[int]:
        """The channels with notes or clips in the playlist."""
        placed = set()
        for e in self.events:
            if e.id == PLAYLIST:
                size = self._record_size(e.data)
                placed |= {
                    struct.unpack_from("<H", e.data, k + 6)[0] for k in range(0, len(e.data), size)
                }
        played = {n for n in placed if n < PL_BASE}
        for pattern, block in self._pattern_blocks().items():
            if PL_BASE + pattern in placed or not self.song_mode:
                for s, e in block["notes"]:
                    for x in self.events[s:e]:
                        if x.id == NOTES:
                            played |= {n[2] for n in NOTE.iter_unpack(x.data)}
        return played

    def solo_insert(self, insert: int) -> None:
        """Only the channels of one mixer insert play, and the effects on the master are off."""
        kinds = {c.iid: c.kind for c in self.channels()}
        for iid, (s, e) in self._channel_spans().items():
            if kinds[iid] not in ("layer", "automation") and self._channel_insert(s, e) != insert:
                self.set_channel_enabled(iid, False)
        if self._has_mixer():
            master = self.events[self._insert_blocks()[0]]
            flags = struct.unpack_from("<I", master.data, 4)[0] & ~INSERT_EFFECTS_ON
            master.data = master.data[:4] + struct.pack("<I", flags) + master.data[8:]
            master.raw = None

    def set_song_mode(self, song: bool = True) -> None:
        """Song mode plays the playlist; in pattern mode FL plays and renders one pattern only."""
        ev = self.first(SONG_MODE)
        if ev is None:
            anchor = next((i for i, e in enumerate(self.events) if e.id == TEMPO), -1) + 1
            ev = Event(SONG_MODE, b"\x00")
            self.events.insert(anchor, ev)
        ev.data, ev.raw = bytes([1 if song else 0]), None

    @property
    def song_mode(self) -> bool:
        ev = self.first(SONG_MODE)
        return bool(ev is not None and ev.data[:1] == b"\x01")

    def _automation_events(self) -> list[tuple[int, Event]]:
        out, pat = [], 0
        for ev in self.events:
            if ev.id == NEW_PAT:
                pat = struct.unpack("<H", ev.data)[0]
            elif ev.id == AUTOMATION_DATA:
                out.append((pat, ev))
        return out

    def automation(self) -> list[dict[str, Any]]:
        """Event automation stored in patterns, one row per pattern and target (raw values)."""
        rows: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for pat, ev in self._automation_events():
            for off in range(0, len(ev.data) - 11, 12):
                tick, rid, val = struct.unpack_from("<IIi", ev.data, off)
                rows.setdefault((pat, rid), []).append((tick, val))
        return [
            {
                "pattern": pat,
                "target": describe_automation_id(rid),
                "id": rid,
                "points": len(pts),
                "ticks": [min(t for t, _ in pts), max(t for t, _ in pts)],
                "range": [min(v for _, v in pts), max(v for _, v in pts)],
            }
            for (pat, rid), pts in sorted(rows.items())
        ]

    def set_automation(
        self,
        lanes: dict[int, list[tuple[int, int]]],
        *,
        track: int | None = None,
        arrangement: int | None = None,
    ) -> dict[str, Any]:
        """Write event automation lanes, {REC id: [(tick, raw value), ...]}, to one pattern.
        A mixer insert the project does not have is refused.

        The lanes live in a pattern named "Automation" that holds no notes. FL plays pattern
        event data from the playlist only, so the pattern gets a clip at tick 0 on a free
        playlist track and the project is switched to song mode. Lanes written earlier stay
        unless the same id is written again."""
        fresh: dict[tuple[int, int], int] = {}  # the last value written for a tick wins
        for rid, pts in lanes.items():
            if not 0 <= int(rid) <= 0xFFFFFFFF:
                raise FlpError(f"automation id {rid} is out of range")
            if NEW_MIXER <= rid >> 16 < NEW_MIXER + 501 * 0x40:
                self.need_insert(((rid >> 16) - NEW_MIXER) // 0x40)
                rid -= (NEW_MIXER - self.mixer_ids()) << 16
            for tick, val in pts:
                if int(tick) < 0 or not -(2**31) <= int(val) < 2**31:
                    raise FlpError("automation points need ticks >= 0 and 32-bit values")
                fresh[(int(tick), int(rid))] = int(val)
        if not fresh:
            raise FlpError("automation needs at least one point")
        blocks = self._pattern_blocks()
        iid, span = None, None
        for pid, blk in blocks.items():
            for s, e in blk["meta"]:
                if any(
                    x.id == PAT_NAME and _text(x.data) == AUTOMATION_PATTERN
                    for x in self.events[s:e]
                ):
                    iid, span = pid, (s, e)
        written = {rid for _, rid in fresh}  # as this project numbers its mixer
        kept: list[tuple[int, int, int]] = []
        existing = None
        if span is not None:
            existing = next(
                (x for x in self.events[span[0] : span[1]] if x.id == AUTOMATION_DATA), None
            )
            if existing is not None:
                for off in range(0, len(existing.data) - 11, 12):
                    rec = struct.unpack_from("<IIi", existing.data, off)
                    if rec[1] not in written:
                        kept.append(rec)
        records = sorted(kept + [(t, rid, val) for (t, rid), val in fresh.items()])
        if len(records) > MAX_AUTOMATION_EVENTS:
            raise FlpError(f"automation is limited to {MAX_AUTOMATION_EVENTS} events")
        blob = b"".join(struct.pack("<IIi", *rec) for rec in records)
        if existing is not None:
            existing.data, existing.raw = blob, None
        elif span is not None:
            self.events.insert(span[1], Event(AUTOMATION_DATA, blob))
        else:
            iid = max(blocks, default=0) + 1
            anchor = next(
                (idx for idx, ev in enumerate(self.events) if ev.id in (NEW_ARR, PLAYLIST)),
                len(self.events),
            )
            self.events[anchor:anchor] = [
                Event(NEW_PAT, struct.pack("<H", iid)),
                Event(PAT_COLOR, bytes([255, 122, 47, 0])),
                Event(PAT_NAME, _utf16(AUTOMATION_PATTERN)),
                Event(AUTOMATION_DATA, blob),
            ]
        placed = None
        if any(e.id == PLAYLIST for e in self.events):
            items = self.playlist_items(arrangement)
            clip = next((it for it in items if it.get("pattern") == iid), None)
            if clip is not None:
                placed = clip["track"]
            else:
                placed = track or min(500, max((it["track"] for it in items), default=0) + 1)
                end = max([records[-1][0], 1, *(it["position"] + it["length"] for it in items)])
                self.set_playlist(
                    [(0, iid, self.next_bar(end, arrangement), placed)],
                    mode="merge",
                    arrangement=arrangement,
                    synthesize=True,
                )
        return {
            "pattern": iid,
            "events": len(records),
            "lanes": len({rec[1] for rec in records}),
            "track": placed,
        }

    def current_arrangement(self) -> int:
        """The arrangement FL opens and renders, counted as they stand in the file."""
        ev = self.first(CURRENT_ARR)
        now = ev.data if ev is not None else bytes(2)
        numbers = [e.data for e in self.events if e.id == NEW_ARR]
        return numbers.index(now) if now in numbers else 0

    def song_seconds(self) -> float | None:
        """How long the song plays up to its end marker or its last note or audio clip, without
        the ring after it. None in pattern mode and for an empty playlist."""
        if not self.song_mode or self.first(PLAYLIST) is None:
            return None
        at = self.current_arrangement()
        end, mark = self._last_sound(at), _end_marker(self.markers(at))
        if mark is not None and mark["position"]:
            end = min(end, mark["position"])
        return _seconds_at(self.tempo_steps(at), end, self.ppq) if end else None

    def loop_end(self) -> int:
        """The tick where the song repeats: the bar line after its last sound, or its end marker.
        0 in pattern mode and for an empty playlist."""
        if not self.song_mode or self.first(PLAYLIST) is None:
            return 0
        at = self.current_arrangement()
        last, mark = self._last_sound(at), _end_marker(self.markers(at))
        if last and mark is not None and mark["position"]:
            return int(mark["position"])
        return self.next_bar(last, at) if last else 0

    def _files(self) -> Iterator[tuple[int, Event, str]]:
        """(channel id, its event, path) of every sample and SoundFont."""
        for iid, (s, e) in self._channel_spans().items():
            block = self.events[s:e]
            plugin = next((_text(ev.data).lower() for ev in block if ev.id == PLUGIN_NAME), "")
            for ev in block:
                path = ""
                if ev.id == SAMPLE_PATH:
                    path = _text(ev.data)
                elif ev.id == PLUGIN_PARAMS and "soundfont" in plugin:
                    path = read_soundfont_blob_path(ev.data) or ""
                if path:
                    yield iid, ev, path

    @staticmethod
    def _set_file(ev: Event, path: str) -> None:
        sample = ev.id == SAMPLE_PATH
        ev.data, ev.raw = _utf16(path) if sample else patch_soundfont_blob(ev.data, path), None

    def missing_files(self) -> list[str]:
        """The samples and SoundFonts of channels that sound, which are not on this computer."""
        played, spans, out = self._played(), self._channel_spans(), []
        for iid, _, file in self._files():
            there = wine.from_fl(file)
            if iid in played and self._is_on(*spans[iid]) and there.is_absolute():
                if not there.is_file():
                    out.append(file)
        return list(dict.fromkeys(out))

    def use_files_beside(self, folder: Path) -> int:
        """Point samples and SoundFonts that are not where the project says at the files of the
        same name in its own folder, as FL does when it opens the project there."""
        lost = [
            (ev, file)
            for _, ev, file in self._files()
            if not file.startswith("%") and not wine.from_fl(file).is_file()
        ]
        if not lost:
            return 0
        wanted = {re.split(r"[\\/]", file)[-1].lower() for _, file in lost}
        there: dict[str, Path] = {}
        walked = 0
        for where, _, files in os.walk(folder):
            for name in wanted.intersection(f.lower() for f in files):
                there.setdefault(name, Path(where) / next(f for f in files if f.lower() == name))
            walked += 1 + len(files)
            if walked > 20000 or len(there) == len(wanted):
                break
        found = 0
        for ev, file in lost:
            if here := there.get(re.split(r"[\\/]", file)[-1].lower()):
                self._set_file(ev, wine.for_fl(here))
                found += 1
        return found

    def drop_unheard_banks(self) -> int:
        """Take the SoundFont out of channels that are switched off: FL loads it all the same,
        and some are hundreds of megabytes."""
        spans, n = self._channel_spans(), 0
        for iid, ev, _ in list(self._files()):
            if ev.id == PLUGIN_PARAMS and not self._is_on(*spans[iid]):
                self._set_file(ev, "")
                n += 1
        return n

    def generators_on(self) -> set[str]:
        """The plugins of the channels that are switched on, in small letters."""
        return {
            _text(ev.data).lower()
            for s, e in self._channel_spans().values()
            if self._is_on(s, e)
            for ev in self.events[s:e]
            if ev.id == PLUGIN_NAME
        }

    def start_later(self, seconds: float) -> float:
        """Put whole bars that last at least `seconds` before everything in the playlist; how
        long they last."""
        at = self.current_arrangement()
        bar = self._bar_lengths(at)[0][1]
        ticks = math.ceil(seconds * self.tempo / 60 * self.ppq / bar) * bar
        ev = self._playlist_event(at)
        data, size = bytearray(ev.data), self._record_size(ev.data)
        for k in range(0, len(data), size):
            struct.pack_into("<I", data, k, struct.unpack_from("<I", data, k)[0] + ticks)
        ev.data, ev.raw = bytes(data), None
        for mark in self.markers(at):
            place = self.events[mark["idx_pos"]]
            raw = mark["flags"] << 24 | (mark["position"] + ticks) & 0x00FFFFFF
            place.data, place.raw = struct.pack("<I", raw), None
        return ticks / self.ppq * 60 / self.tempo

    def song_notes(self) -> dict[int, list[tuple[int, int, int, int]]]:
        """The notes that the playlist plays, `(tick, length, key, velocity)` by channel id: clips
        cut where the playlist cuts them, without muted clips and tracks and switched-off channels.
        A slide note only bends another one and is left out."""
        at = self.current_arrangement()
        data = self._playlist_event(at).data
        size, muted = self._record_size(data), self.muted_tracks(at)
        on = {iid for iid, span in self._channel_spans().items() if self._is_on(*span)}
        held = {
            pattern: [
                n
                for s, e in block["notes"]
                for ev in self.events[s:e]
                if ev.id == NOTES
                for n in NOTE.iter_unpack(ev.data[: len(ev.data) // NOTE.size * NOTE.size])
                if n[2] in on and not n[1] & NOTE_SLIDE
            ]
            for pattern, block in self._pattern_blocks().items()
        }
        out: dict[int, list[tuple[int, int, int, int]]] = {}
        for k, it in enumerate(self.playlist_items(at)):
            off = struct.unpack_from("<H", data, k * size + CLIP_FLAGS_AT)[0] & CLIP_MUTED
            if off or it["track"] in muted:
                continue
            skip = max(0, struct.unpack_from("<i", data, k * size + 24)[0])
            for note in held.get(it.get("pattern", -1), ()):
                begin, length = note[0] - skip, note[3] or self.ppq // 4
                if 0 <= begin < it["length"]:
                    length = min(length, it["length"] - begin)
                    row = (it["position"] + begin, length, note[4], note[11])
                    out.setdefault(note[2], []).append(row)
        return {iid: sorted(rows) for iid, rows in sorted(out.items())}

    def _last_sound(self, arrangement: int | None = None) -> int:
        """The tick where the last note or audio clip of the playlist ends. The clip of a pattern
        is often longer than its music."""
        notes = {
            iid: [
                NOTE.unpack_from(ev.data, k)[:4]
                for s, e in b["notes"]
                for ev in self.events[s:e]
                if ev.id == NOTES
                for k in range(0, len(ev.data) - NOTE.size + 1, NOTE.size)
            ]
            for iid, b in self._pattern_blocks().items()
        }
        ends = {iid: max((n[0] + n[3] for n in all_), default=0) for iid, all_ in notes.items()}
        audio = {c.iid for c in self.channels() if c.kind == "audio"}
        data = self._playlist_event(arrangement).data
        size, last = self._record_size(data), 0
        for n, it in enumerate(self.playlist_items(arrangement)):
            begin, length = it["position"], it["length"]
            if it.get("channel") in audio:
                last = max(last, begin + length)
            # where a cut clip starts in its pattern; -1 is a clip that is not cut
            skip = max(0, struct.unpack_from("<i", data, n * size + 24)[0])
            pattern = it.get("pattern", -1)
            if not skip and 0 < ends.get(pattern, 0) <= length:  # the whole of it plays
                last = max(last, begin + ends[pattern])
                continue
            for at, _, _, held in notes.get(pattern, ()):
                if skip <= at < skip + length:
                    last = max(last, begin + at - skip + min(held, skip + length - at))
        return last

    def verify(self) -> dict[str, Any]:
        """Run an offline structural & musical readiness check on this `.flp`."""
        chans = self.channels()
        spans = self._channel_spans()
        pats = self.patterns()
        has_playlist = any(e.id == PLAYLIST for e in self.events)
        items = self.playlist_items() if has_playlist else []
        marks = self.markers() if has_playlist else []
        max_tick = max((it["position"] + it["length"] for it in items), default=0)
        end_m = _end_marker(marks)
        bars = round(self.bars_at(max_tick), 2)
        duration_s = round(_seconds_at(self.tempo_steps(), max_tick, self.ppq), 2)

        channel_routes: dict[int, int] = {}
        channel_plugins: list[dict[str, Any]] = []
        for c in chans:
            s, e = spans.get(c.iid, (0, 0))
            route = 0
            plugin = ""
            sf2 = None
            for ev in self.events[s:e]:
                if ev.id == CHAN_ROUTE:
                    route = ev.data[0]
                elif ev.id == CHAN_ROUTE_16:
                    route = struct.unpack("<H", ev.data)[0]
                elif ev.id == PLUGIN_NAME:
                    plugin = _text(ev.data)
                elif ev.id == PLUGIN_PARAMS and "soundfont" in plugin.lower():
                    sf2 = read_soundfont_blob_path(ev.data)
            channel_routes[c.iid] = route
            if plugin or sf2:
                info: dict[str, Any] = {
                    "iid": c.iid,
                    "name": c.name,
                    "plugin": plugin,
                    "insert": route,
                }
                if sf2:
                    info["sf2"] = sf2
                channel_plugins.append(info)

        warnings: list[str] = []
        if not items:
            warnings.append("playlist has no arrangement clips")
        if end_m is not None and end_m["position"] < max_tick:
            last = self._last_sound()
            if end_m["position"] < last - self.ppq // 8:  # less of a held note is no loss
                warnings.append(
                    f"'end' marker at tick {end_m['position']} cuts off arrangement ending at "
                    f"{last}"
                )
        # up to half a minute is the ring of the last notes
        ring = 30 * self.ppq * max(1.0, self.tempo) / 60
        if end_m is not None and max_tick > 0 and end_m["position"] > max_tick + ring:
            warnings.append(
                f"'end' marker at tick {end_m['position']} extends past arrangement end {max_tick}"
            )
        warnings += self.silence_causes()
        empty_pats = [pid for pid, pinfo in pats.items() if pinfo["notes"] == 0 and pinfo["name"]]
        if len(pats) > 0 and len(empty_pats) == len(pats):
            warnings.append("all patterns have 0 notes")
        unrouted = [
            c.name for c in chans if c.kind != "automation" and channel_routes.get(c.iid, 0) == 0
        ]
        if chans and len(unrouted) == len([c for c in chans if c.kind != "automation"]):
            warnings.append("all channels route to Master (insert 0); separate inserts help mixing")

        return {
            "ok": not warnings,
            "version": self.version,
            "ppq": self.ppq,
            "tempo": self.tempo,
            "bars": bars,
            "duration_s": duration_s,
            "channels": len(chans),
            "plugins": channel_plugins,
            "patterns": len(pats),
            "empty_patterns": len(empty_pats),
            "playlist_items": len(items),
            "end_marker_ticks": end_m["position"] if end_m else None,
            "warnings": warnings,
        }


# ---------------------------------------------------------------- plan -> project


def fader_position(gain_db: float) -> float:
    """Fader travel (1.0 = 0 dB) for a gain in dB on FL's volume curve, gain = (11^x - 1) / 10.

    Mixer faders and channel volume share the curve; it was measured on FL Studio renders."""
    gain = 10.0 ** (min(max(float(gain_db), -120.0), 120.0) / 20.0)
    return math.log(1.0 + 10.0 * gain, 11)


def velocity_gain_db(velocity: int) -> float:
    """Level of a sampler note against velocity 100: FL runs velocity through the fader curve."""
    gain = (11.0 ** (min(max(int(velocity), 1), 127) / 100.0) - 1.0) / 10.0
    return 20.0 * math.log10(gain)


def velocity_for_db(gain_db: float) -> int:
    """The note velocity that plays a sample `gain_db` away from velocity 100 (+6 dB at most)."""
    return min(127, max(1, round(100.0 * fader_position(gain_db))))


def _clamp(value: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(value))))


def _clip_record(
    size: int,
    position: int,
    item: int,
    length: int,
    track: int,
    number: int,
    gain: float = 1.0,
    span: tuple[float, float] | None = None,
    seed: bytes | None = None,
) -> bytes:
    """One playlist record as FL writes it for an unmuted clip without fades.

    `item` is a channel id for an audio clip and PL_BASE + the pattern id for a pattern; `span`
    is the part of the sample an audio clip plays, in ms (None = all of it, also past the end of
    the clip). The layouts are the most common ones in 50 projects FL 10 to 25 saved. With a gain
    of 0 an audio clip is silent. With a `seed` record everything after the track is its, but
    for the flags (a clip can be muted or selected) and the number, which FL gives only once."""
    if not 1 <= track <= 500:
        raise FlpError("playlist track must be 1-500")
    part = b"\xff" * 8 if item >= PL_BASE else struct.pack("<ff", *(span or (-1.0, -1.0)))
    rec = struct.pack("<IHHIHH", position, PL_BASE, item, length, 500 - track, 0)
    if seed is not None:
        flags = struct.pack("<H", CLIP_PLAYS)
        rec += seed[len(rec) : CLIP_FLAGS_AT] + flags + seed[CLIP_FLAGS_AT + 2 :]
        return rec if size < 60 else rec[:32] + struct.pack("<I", number) + rec[36:]
    rec += bytes([120, 0, 64, 0, 64, 100, 128, 128]) + part
    if size >= 60:
        rec += struct.pack("<I16xf4x", number, gain)
    return rec + {80: _FL24_PL_TAIL, 88: _FL26_PL_TAIL}.get(size, b"")


def _is_whole_pattern(record: bytes) -> bool:
    whole = (b"\xff" * 8, struct.pack("<ff", -1.0, -1.0))
    return struct.unpack_from("<H", record, 6)[0] >= PL_BASE and record[24:32] in whole


def stereo_raw(separation: float) -> int:
    """FL's raw stereo separation for -1.0 (mono) .. 1.0 (the side signal doubled).

    FL counts the other way round: 64 is mono, 0 leaves the sound alone and -64 doubles the
    side. It does not stop at -64: -512 made the side nine times as loud in a render."""
    return _clamp(-float(separation) * 64, -64, 64)


def _eq2_hz(hz: float) -> int:
    return round(65536 * math.log2(hz / 20) / math.log2(1000))


def _eq2_width(octaves: float) -> int:
    return round((octaves - 0.1) / 4.9 * 65536)


class Knob(NamedTuple):
    """A setting of one of FL's own effects: its parameter number, its natural range, and the raw
    value FL stores. Automation clips move it over the whole raw range."""

    param: int
    low: float
    high: float
    raw: Callable[[float], float]
    natural: Callable[[float], float]
    raw_low: float
    raw_high: float

    @classmethod
    def linear(cls, param: int, low: float, high: float, factor: float) -> "Knob":
        return cls(
            param,
            low,
            high,
            lambda v: v * factor,
            lambda r: r / factor,
            low * factor,
            high * factor,
        )


def limiter_gain(db: float) -> float:
    """The raw input gain of a Fruity Limiter: 1000 is 0 dB and 2000, its end, 18 dB. The curve is
    gain = (7^x - 1) / 6, within 0.01 dB of what FL renders from -20 to 18 dB."""
    return 1000 * math.log(1 + 6 * 10 ** (db / 20), 7)


def limiter_ceiling(db: float) -> float:
    """The raw ceiling of a Fruity Limiter: peak = (3^x - 1) / 2, and 0.22 dB below that is the
    highest sample it lets through."""
    return 1000 * math.log(1 + 2 * 10 ** (db / 20), 3)


def limiter_ceiling_before(db: float, soft_db: float) -> float:
    """The ceiling in dB whose peaks leave a Fruity Limiter at `db` when its saturation begins at
    `soft_db`: what is over that is bent toward 0 dBFS, after the limiting."""
    bend, peak = 10 ** (soft_db / 20), min(0.99, 10 ** (db / 20))
    if peak > bend:
        peak = bend - (1 - bend) * math.log((1 - peak) / (1 - bend))
    return 20 * math.log10(peak)


def _curve_db(base: float) -> Callable[[float], float]:
    return lambda raw: 20 * math.log10(max(1e-6, (base ** (raw / 1000) - 1) / (base - 1)))


# The settings that automation can name, each with its range measured on hidden renders of FL
# Studio 2025. A band of the EQ adds its number to the parameter.
EFFECT_KNOBS: dict[str, tuple[str, dict[str, Knob]]] = {
    "eq": (
        EQ2_NAME,
        {
            "db": Knob.linear(0, -18, 18, 100),
            "hz": Knob(7, 20, 20000, _eq2_hz, lambda r: 20 * 1000 ** (r / 65536), 0, 65536),
            "octaves": Knob(14, 0.1, 5, _eq2_width, lambda r: 0.1 + 4.9 * r / 65536, 0, 65536),
        },
    ),
    "comp": (
        COMP_NAME,
        {
            "threshold_db": Knob.linear(0, -60, 0, 10),
            "ratio": Knob.linear(1, 1, 30, 10),
            "gain_db": Knob.linear(2, -30, 30, 10),
            "attack_ms": Knob.linear(3, 0, 400, 10),
            "release_ms": Knob.linear(4, 1, 4000, 1),
        },
    ),
    "reverb": (
        REEVERB2_NAME,
        {
            "size": Knob.linear(REEVERB2_FIELDS["size"] - 1, 1, 100, 1),
            "decay_s": Knob.linear(REEVERB2_FIELDS["decay"] - 1, 0.1, 20, 10),
            "dry": Knob.linear(REEVERB2_FIELDS["dry"] - 1, 0, 125, 1.28),
            "wet": Knob.linear(REEVERB2_FIELDS["wet"] - 1, 0, 125, 1.28),
        },
    ),
    "limiter": (
        LIMITER_NAME,
        {
            "gain_db": Knob(0, -60, 18, limiter_gain, _curve_db(7), 0, 2000),
            "soft_db": Knob(1, -40, 0, limiter_ceiling, _curve_db(3), 0, 1000),
            "ceiling_db": Knob(2, -40, 0, limiter_ceiling, _curve_db(3), 0, 2000),
        },
    ),
}


def effect_knob(name: str, words: list[str]) -> tuple[str, int, Knob]:
    """(effect, parameter, knob) of the words after the insert in `eq:<band>:hz`,
    `comp:threshold_db` and so on; raises KeyError or ValueError for anything else."""
    effect, knobs = EFFECT_KNOBS[name]
    band = 0
    if name == "eq":
        band = int(words[0]) - 1
        words = words[1:]
        if not 0 <= band < EQ2_BANDS:
            raise ValueError
    (what,) = words
    return effect, knobs[what].param + band, knobs[what]


def _plugin_target(
    insert: int, words: list[str], slot_of: Callable[[int, str], int] | None
) -> tuple[int, Callable[[float], int]]:
    """The target `words` name on a mixer insert's effects; see `automation_target`."""
    if words[0] != "slot":
        effect, param, knob = effect_knob(words[0], words[1:])
        if slot_of is None:
            raise ValueError
        what, slot = f"{words[0]} {words[-1]}", slot_of(insert, effect)
        low, raw = PLUGIN_PARAM + param, lambda v: round(knob.raw(_within(what, v, *knob[1:3])))
    elif words[2:] == ["mix"]:
        slot, low, raw = int(words[1]), SLOT_MIX, lambda v: _clamp(v * 12800, 0, 12800)
    elif len(words) == 4 and words[2] == "param" and 0 <= int(words[3]) < 0x8000:
        slot, low, raw = int(words[1]), PLUGIN_PARAM + int(words[3]), lambda v: int(round(v))
    else:
        raise ValueError
    if not 0 <= insert <= 500 or not 0 <= slot < SLOTS:
        raise ValueError
    return ((NEW_MIXER + insert * 0x40 + slot) << 16) | low, raw


def automation_target(
    target: str,
    channels: dict[str, int] | None = None,
    slot_of: Callable[[int, str], int] | None = None,
) -> tuple[int, Callable[[float], int]]:
    """Resolve an automation target to its REC id and a converter from natural units to raw.

    Targets: `insert:<n>:vol|pan|stereo` and `master:vol|pan|stereo` (vol in dB, pan and stereo
    -1..1), `channel:<name or iid>:vol|pan|cutoff|res` (vol, cutoff, res 0..1, pan -1..1),
    `tempo` (BPM) and `raw:<id>` (raw integer values).

    Effects: `insert:<n>:slot:<0-24>:mix` (0..1), `insert:<n>:eq:<band 1-7>:hz|db|octaves`,
    `insert:<n>:comp:threshold_db|ratio|gain_db|attack_ms|release_ms`,
    `insert:<n>:reverb:wet|dry|size|decay_s` (wet, dry, size in %) and
    `insert:<n>:limiter:gain_db|ceiling_db`, where `slot_of(insert, effect name)` says which slot
    holds the effect. Any other knob goes by number, with raw values:
    `insert:<n>:slot:<s>:param:<i>` and `channel:<name>:param:<i>`."""
    text = str(target).strip()
    kind, _, rest = text.partition(":")
    kind = kind.lower()
    words = rest.lower().split(":")
    try:
        if kind in ("master", "insert") and len(words) > (kind == "insert") + 1:
            insert = int(words.pop(0)) if kind == "insert" else 0
            return _plugin_target(insert, words, slot_of)
        if kind == "tempo" and not rest:
            return REC_TEMPO, lambda v: _clamp(v * 1000, 10_000, 522_000)
        if kind == "raw":
            return int(rest, 0), lambda v: int(round(v))
        if kind in ("master", "insert"):
            num, _, param = rest.partition(":") if kind == "insert" else ("0", "", rest)
            insert = int(num)
            if not 0 <= insert <= 500 or param.lower() not in INSERT_PARAMS:
                raise ValueError
            rid = ((NEW_MIXER + insert * 0x40) << 16) | INSERT_PARAMS[param.lower()]
            if param.lower() == "vol":
                return rid, lambda v: _clamp(12800 * fader_position(v), 0, 16000)
            if param.lower() == "stereo":
                return rid, stereo_raw
            return rid, lambda v: _clamp(v * 6400, -6400, 6400)
        if kind == "channel":
            name, _, param = rest.rpartition(":")
            knob = None
            if name.lower().endswith(":param"):
                name, knob = name[: -len(":param")], int(param)
            named = {str(k): int(i) for k, i in (channels or {}).items()}
            alike = [i for k, i in named.items() if k.lower() == name.lower()]
            if len(alike) > 1 and name not in named:
                raise ValueError
            iid = named[name] if name in named else alike[0] if alike else int(name)
            if knob is not None and 0 <= iid < 0x1000 and 0 <= knob < 0x8000:
                return (iid << 16) | (PLUGIN_PARAM + knob), lambda v: int(round(v))
            if not 0 <= iid < 0x1000 or param.lower() not in CHANNEL_PARAMS:
                raise ValueError
            rid = (iid << 16) | CHANNEL_PARAMS[param.lower()]
            if param.lower() == "vol":
                return rid, lambda v: _clamp(v * 12800, 0, 12800)
            if param.lower() == "pan":
                return rid, lambda v: _clamp(6400 + v * 6400, 0, 12800)
            return rid, lambda v: _clamp(v * 256, 0, 256)
    except FlpError:
        raise
    except (ValueError, KeyError):
        pass
    raise FlpError(
        f"unknown automation target {target!r}: use insert:<n>:vol|pan|stereo, "
        "master:vol|pan|stereo, channel:<name>:vol|pan|cutoff|res, tempo, "
        "insert:<n>:eq:<1-7>:hz|db|octaves, "
        + "".join(
            f"insert:<n>:{name}:{'|'.join(knobs)}, "
            for name, (_, knobs) in EFFECT_KNOBS.items()
            if name != "eq"
        )
        + "insert:<n>:slot:<0-24>:mix|param:<i>, channel:<name>:param:<i> or raw:<id>"
    )


def describe_automation_id(rid: int) -> str:
    """The automation target name of a REC id, or `raw:0x...` for ids without a name here."""
    hi, lo = rid >> 16, rid & 0xFFFF
    if rid == REC_TEMPO:
        return "tempo"
    if OLD_MIXER <= hi < OLD_MIXER + 127 * 0x40:
        hi += NEW_MIXER - OLD_MIXER
    if NEW_MIXER <= hi < NEW_MIXER + 501 * 0x40 and hi % 0x40 == 0:
        name = next((k for k, v in INSERT_PARAMS.items() if v == lo), None)
        if name:
            insert = (hi - NEW_MIXER) // 0x40
            return f"master:{name}" if insert == 0 else f"insert:{insert}:{name}"
    if NEW_MIXER <= hi < NEW_MIXER + 501 * 0x40:
        insert, slot = divmod(hi - NEW_MIXER, 0x40)
        if lo >= PLUGIN_PARAM:
            return f"insert:{insert}:slot:{slot}:param:{lo - PLUGIN_PARAM}"
        if lo == SLOT_MIX:
            return f"insert:{insert}:slot:{slot}:mix"
    if hi < 0x1000:
        if lo >= PLUGIN_PARAM:
            return f"channel:{hi}:param:{lo - PLUGIN_PARAM}"
        name = next((k for k, v in CHANNEL_PARAMS.items() if v == lo), None)
        if name:
            return f"channel:{hi}:{name}"
    return f"raw:0x{rid:08x}"


def _within(what: str, value: Any, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not low <= number <= high:
        raise FlpError(f"{what} must be a number from {low:g} to {high:g}, not {value!r}")
    return number


def eq2_state(bands: list[dict[str, Any]]) -> bytes:
    """The state of a Fruity Parametric EQ 2 with up to seven bands.

    A band is `{"hz", "db", "type", "octaves", "slope"}`. `type` is peak (default), low_shelf,
    high_shelf, low_pass or high_pass; `octaves` is a peak's width at half its gain (default 1);
    `slope` is a pass filter's 12, 24, 36 or 48 dB per octave (default 12), -3 dB at `hz`."""
    if not isinstance(bands, list) or not 1 <= len(bands) <= EQ2_BANDS:
        raise FlpError(f"an EQ takes a list of 1 to {EQ2_BANDS} bands")
    v = list(_EQ2_FLAT)
    for n, band in enumerate(bands):
        known = {"hz", "db", "type", "octaves", "slope"}
        if not isinstance(band, dict) or "hz" not in band or set(band) - known:
            raise FlpError(f"EQ band {n + 1} needs 'hz' and takes only {', '.join(sorted(known))}")
        kind = str(band.get("type") or "peak")
        if kind not in EQ2_TYPES:
            raise FlpError(f"EQ band type must be one of {', '.join(EQ2_TYPES)}, not '{kind}'")
        slope = band.get("slope") or 12
        if not isinstance(slope, (int, float)) or slope not in EQ2_SLOPES:
            raise FlpError("EQ slope must be 12, 24, 36 or 48 (dB per octave)")
        hz = _within("EQ hz", band["hz"], 20, 20000)
        width = 36000  # for a pass filter this is the one without a bump at the corner
        if kind == "peak":
            octaves = _within("EQ octaves", band.get("octaves") or 1, 0.1, 5)
            width = _eq2_width(octaves)
        cut = kind.endswith("_pass")
        if cut and band.get("db"):
            raise FlpError(f"a {kind} band has no db")
        if not cut and band.get("db") is None:
            raise FlpError(f"EQ band {n + 1} ({kind}) needs 'db', from -18 to 18")
        v[n] = 0 if cut else round(100 * _within("EQ db", band.get("db"), -18, 18))
        v[7 + n] = _eq2_hz(hz)
        v[14 + n] = width
        v[21 + n] = EQ2_TYPES[kind]
        v[28 + n] = EQ2_SLOPES[slope] if cut else 0
    return struct.pack("<88i", 8, *v, *v, *_EQ2_VIEW) + bytes(2)


def compressor_state(
    *,
    threshold_db: float,
    ratio: float,
    attack_ms: float = 10,
    release_ms: float = 100,
    gain_db: float = 0,
    knee: str = "medium",
) -> bytes:
    """The state of a Fruity Compressor. `gain_db` is its make-up gain."""
    if knee not in COMP_KNEES:
        raise FlpError(f"compressor knee must be one of {', '.join(COMP_KNEES)}")
    return struct.pack(
        "<9i",
        3,
        round(10 * _within("compressor threshold_db", threshold_db, -60, 0)),
        round(10 * _within("compressor ratio", ratio, 1, 30)),
        round(10 * _within("compressor gain_db", gain_db, -30, 30)),
        round(10 * _within("compressor attack_ms", attack_ms, 0, 400)),
        round(_within("compressor release_ms", release_ms, 1, 4000)),
        COMP_KNEES[knee],
        1,
        0,
    )


def automation_lanes(
    specs: list[dict[str, Any]],
    to_tick: Callable[[float], float],
    ppq: int,
    channels: dict[str, int] | None = None,
    slot_of: Callable[[int, str], int] | None = None,
) -> dict[int, list[tuple[int, int]]]:
    """Turn score automation into REC id lanes for `Flp.set_automation`. `to_tick` gives the tick
    of a time of the score, `slot_of` the slot of an effect (see `automation_target`).

    Each spec is `{"target", "points": [[time, value], ...], "curve": "linear" | "hold"}`.
    FL plays event automation as steps, so a linear segment is written as one event every
    1/32 note. A sweep of a frequency is even in octaves, not in Hz."""
    step = max(1, ppq // 8)
    lanes: dict[int, list[tuple[int, int]]] = {}
    for spec in specs:
        rid, to_raw = automation_target(str(spec.get("target", "")), channels, slot_of)
        even = str(spec["target"]).strip().lower().endswith(":hz")
        curve = str(spec.get("curve") or "linear").lower()
        if curve not in ("linear", "hold"):
            raise FlpError("automation curve must be linear or hold")
        pts = sorted((float(p[0]), float(p[1])) for p in (spec.get("points") or []))
        if not pts or pts[0][0] < 0:
            raise FlpError(f"automation {spec.get('target')!r} needs points with time >= 0")
        lane: list[tuple[int, int]] = []
        for (t0, v0), (t1, v1) in zip(pts, pts[1:], strict=False):
            a, b = int(round(to_tick(t0))), int(round(to_tick(t1)))
            if curve == "hold" or b - a <= step:
                lane.append((a, to_raw(v0)))
                continue
            for t in range(a, b, step):
                share = (t - a) / (b - a)
                value = v0 * (v1 / v0) ** share if even and v0 > 0 < v1 else v0 + (v1 - v0) * share
                lane.append((t, to_raw(value)))
        lane.append((int(round(to_tick(pts[-1][0]))), to_raw(pts[-1][1])))
        deduped = [lane[0]]
        for point in lane[1:]:
            if point[1] != deduped[-1][1]:
                deduped.append(point)
        lanes[rid] = deduped
    return lanes


def note_record(
    position: int, length: int, key: int, channel: int, velocity: int, slide: bool = False
) -> bytes:
    flags = 0x4000 | (NOTE_SLIDE if slide else 0)
    return NOTE.pack(
        position, flags, channel, length, key, 0, 120, 0, 64, 0, 64, velocity, 128, 128
    )


def _full_path(path: str) -> str:
    """FL looks for a relative path in other folders than the server. FL's own %folder% names
    stay as they are."""
    if not path or paths.fl_folder(path):
        return path
    return str(paths.allowed(wine.from_fl(path)).absolute())


def _sample_seconds(path: str) -> float:
    try:
        frames, rate = samplefile.length(path)
        return frames / rate
    except Exception:
        pass  # no soundfile, or a format it does not know
    try:
        with contextlib.closing(wave.open(path, "rb")) as fh:
            return fh.getnframes() / fh.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        raise FlpError(f"cannot read the length of '{path}': pass length") from None


def _end_marker(marks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The marker that ends the song. A section may be called "End" too, and starts before it."""
    named = [m for m in marks if m["name"].strip().lower() == "end"]
    plain = [m for m in named if m["flags"] == 0]
    return max(plain or named, key=lambda m: m["position"], default=None)


def _seconds_at(tempo: list[tuple[int, float]], tick: float, ppq: int) -> float:
    """Song time at `tick`, with `tempo` as (tick, bpm) steps from tick 0."""
    total, (at, bpm) = 0.0, tempo[0]
    for nxt, new in tempo[1:]:
        if nxt >= tick:
            break
        total, at, bpm = total + (nxt - at) * 60.0 / (ppq * bpm), nxt, new
    return total + (tick - at) * 60.0 / (ppq * bpm)


def _ticks(tempo: list[tuple[int, float]], ppq: int) -> Callable[[float], float]:
    """The inverse of `_seconds_at`, for one tempo and many times: a ramp has a lot of steps."""
    starts = [0.0]
    for (at, bpm), (nxt, _) in pairwise(tempo):
        starts.append(starts[-1] + (nxt - at) * 60.0 / (ppq * bpm))

    def tick(seconds: float) -> float:
        k = max(0, bisect_left(starts, seconds) - 1)
        at, bpm = tempo[k]
        return at + (seconds - starts[k]) * ppq * bpm / 60.0

    return tick


def _score_tempo(
    score: dict[str, Any], bpm: float, ppq: int, seconds: bool
) -> list[tuple[int, float]]:
    """The tempo of a score as (tick, bpm) steps from tick 0. Automation of the tempo takes the
    place of `tempo_map` from its first point to its last."""
    points = [(float(p[0]), float(p[1]), False) for p in score.get("tempo_map") or []]
    for spec in score.get("automation") or []:
        if str(spec.get("target", "")).strip().lower() == "tempo" and spec.get("points"):
            own = sorted((float(p[0]), float(p[1])) for p in spec["points"])
            ramp = str(spec.get("curve") or "linear").lower() != "hold"
            points = [p for p in points if not own[0][0] <= p[0] <= own[-1][0]]
            points += [(at, value, ramp and k > 0) for k, (at, value) in enumerate(own)]
    points.sort(key=lambda p: p[0])
    if any(at < 0 or not 10.0 <= value <= 522.0 for at, value, _ in points):
        raise FlpError("tempo points need a time >= 0 and bpm in 10..522")
    if not points or points[0][0] > 0:
        points.insert(0, (0.0, bpm, False))  # `tempo` holds up to the first point
    step = max(1, ppq // 8)
    steps, at, tick, now = [(0, points[0][1])], 0.0, 0.0, points[0][1]
    for time, new, ramp in points:
        if not seconds:
            tick = time * ppq
        elif ramp and abs(new - now) > 1e-6:
            # the mean tempo of a ramp over time, which is linear in ticks, is the logarithmic one
            tick += (time - at) * ppq * (new - now) / math.log(new / now) / 60.0
        else:
            tick += (time - at) * ppq * now / 60.0
        begin, end = steps[-1][0], int(round(tick))
        if ramp:
            steps += [
                (t, now + (new - now) * (t - begin) / (end - begin))
                for t in range(begin + step, end, step)
            ]
        steps.append((end, new))
        at, now = time, new
    return steps


def _add_score_audio(
    flp: Flp,
    specs: list[dict[str, Any]],
    to_tick: Callable[[float], float],
    tempo: list[tuple[int, float]],
) -> list[dict]:
    """Place the `audio` files of a score as audio clips, one playlist track per mixer insert."""
    muted, used = flp.muted_tracks(), {it["track"] for it in flp.playlist_items()}
    tracks: dict[int, int] = {}
    placed = []
    for spec in specs:
        path = _full_path(str(spec.get("wav") or spec.get("sample") or ""))
        if not path:
            raise FlpError("an audio clip needs 'wav': the path of the file")
        if not paths.fl_folder(path) and not Path(path).is_file():
            raise FlpError(f"no audio file at '{path}'")
        insert = int(spec.get("insert") or 0)
        offset = float(spec.get("offset_s") or 0.0)
        at = float(spec.get("start") or 0.0)
        start = int(round(to_tick(at)))
        begin = _seconds_at(tempo, start, flp.ppq)
        try:
            lasts = _sample_seconds(path)
        except FlpError:
            if spec.get("length") is None:
                raise
            lasts = math.inf  # a format only FL reads
        if offset >= lasts:
            raise FlpError(f"offset_s {offset:g} is past the end of '{path}' ({lasts:.2f} s)")
        if spec.get("length") is not None:
            ticks = int(round(to_tick(at + float(spec["length"])))) - start
        else:
            ticks = int(round(_ticks(tempo, flp.ppq)(begin + lasts - offset))) - start
        if insert not in tracks:
            free = (t for t in range(2, 501) if t not in used and t not in muted)
            tracks[insert] = next(free, 500)
            used.add(tracks[insert])
        track = int(spec.get("track") or tracks[insert])
        iid = flp.add_audio_clip(
            path,
            start,
            ticks,
            track,
            name=None if spec.get("name") is None else str(spec["name"]),
            insert=insert,
            pan=spec.get("pan"),
            gain_db=float(spec.get("gain_db") or 0.0),
            offset_s=offset,
            seconds=_seconds_at(tempo, start + ticks, flp.ppq) - begin,
        )
        placed.append({"channel": iid, "track": track, "ticks": [start, start + ticks]})
    return placed


def _find_soundfont_fst() -> Path | None:
    """FL's preset of its SoundFont Player. Only FL's preset folders are searched: an install
    folder can be the user's home, which takes minutes to walk."""
    user = paths.fl_user_dir()
    bases = [user / "Presets", user / "Patches"]
    bases += [d / "Data" / "Patches" for d in paths.fl_install_dirs()]
    for base in bases:
        for kind in ("Plugin database", "Plugin presets"):
            for folder in (base / kind / "Generators", base / kind / "Installed" / "Generators"):
                hits = (f for f in folder.rglob("*.fst") if "soundfont" in f.stem.lower())
                if (hit := min(hits, default=None)) is not None:
                    return hit
    return None


def _add_soundfont_channel(
    flp: Flp,
    role: str,
    sf2_path: str,
    insert: int,
    color: tuple[int, int, int],
    pan: float | None,
) -> int:
    spans = flp._channel_spans()
    for ch in flp.channels():
        s, e = spans.get(ch.iid, (0, 0))
        pname = next((_text(x.data) for x in flp.events[s:e] if x.id == PLUGIN_NAME), "")
        if "soundfont" in pname.lower():
            blob = next((x.data for x in flp.events[s:e] if x.id == PLUGIN_PARAMS), None)
            if blob is not None:
                patched = patch_soundfont_blob(blob, sf2_path)
                return flp._clone_channel_block(
                    ch.iid,
                    role.capitalize(),
                    insert,
                    color,
                    pan=pan,
                    updates=[(PLUGIN_PARAMS, patched, None)],
                    fresh=True,
                )
    fst = _find_soundfont_fst()
    if fst is None:
        raise FlpError(
            "adding an .sf2 instrument needs a SoundFont Player channel in the template or "
            "a SoundFont Player.fst preset in FL Studio's plugin database"
        )
    return flp.add_plugin_from_fst(
        fst,
        name=role.capitalize(),
        insert=insert,
        sf2_path=sf2_path,
        color=color,
        pan=pan,
    )


def build(
    template: Path,
    plan: Plan,
    out: Path,
    mapping: dict[str, int] | None = None,
    playlist: str = "append",
    sounds: dict[str, str] | None = None,
    inserts: bool = True,
) -> dict:
    """Write `out` = template + the plan's patterns and playlist. The template is never changed.

    sounds maps a role to a sample (.wav/.ogg), plugin preset (.fst), or SoundFont (.sf2):
    that role gets its own channel on a free mixer insert (unless inserts is False)."""
    from fl_mcp.produce import GROUP_COLORS, detect_roles

    flp = Flp.open(template)
    mended = flp.mend()
    chans = flp.channels()
    found, unmatched = detect_roles([c.name for c in chans])
    iids = {r: chans[i].iid for r, i in found.items()}
    for r, i in (mapping or {}).items():
        if not 0 <= i < len(chans):
            raise FlpError(f"channel index {i} for {r} is out of range 0..{len(chans) - 1}")
        iids[r] = chans[i].iid
    created: dict[str, dict] = {}
    insert, taken = max(flp.inserts_in_use(), default=0), flp._taken_inserts()
    for role in plan.roles:
        sample = (sounds or {}).get(role)
        if not sample:
            continue
        mix = plan.mix.get(role)
        color = GROUP_COLORS.get(_group_of(role), "#999999").lstrip("#")
        rgb = (int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16))
        if inserts:
            insert += 1
            while insert in taken:
                insert += 1
            if insert > flp._max_insert():
                raise FlpError("the mixer has no free insert left for another channel")
        target_insert = insert if inserts else 0
        low = sample.lower()
        if low.endswith(".fst"):
            iids[role] = flp.add_plugin_from_fst(
                sample,
                name=role.capitalize(),
                insert=target_insert,
                color=rgb,
                pan=mix.pan if mix else None,
            )
        elif low.endswith(".sf2"):
            iids[role] = _add_soundfont_channel(
                flp, role, sample, target_insert, rgb, mix.pan if mix else None
            )
        else:
            iids[role] = flp.add_sampler(
                role.capitalize(), sample, target_insert, rgb, pan=mix.pan if mix else None
            )
        if inserts:
            flp.rename_insert(insert, role.capitalize())
        created[role] = {"iid": iids[role], "insert": target_insert, "sample": sample}
    existing = flp.patterns()
    base = max(existing, default=0)
    if base + len(plan.patterns) > 999:
        raise FlpError("FL Studio allows 999 patterns")
    ppq = flp.ppq
    skipped: set[str] = set()
    for i, pat in enumerate(plan.patterns):
        notes = []
        for role, part in pat.parts.items():
            if role not in iids:
                skipped.add(role)
                continue
            for e in part.events:
                notes.append(
                    note_record(
                        round(e.t * ppq), max(1, round(e.d * ppq)), e.p, iids[role], e.v, e.slide
                    )
                )
        group = pat.name.rsplit(" - ", 1)[-1]
        hexcolor = GROUP_COLORS.get(group, "#999999").lstrip("#")
        flp.put_pattern(
            base + 1 + i,
            notes,
            pat.name,
            tuple(int(hexcolor[k : k + 2], 16) for k in (0, 2, 4)),
        )
    flp.set_tempo(plan.bpm)
    written = flp.set_playlist(
        [
            (round(c.bar * 4 * ppq), base + 1 + c.pattern, round(c.bars * 4 * ppq), c.track)
            for c in plan.clips
        ],
        playlist,
        synthesize=True,
    )
    end_tick = max((it["position"] + it["length"] for it in flp.playlist_items()), default=0)
    if end_tick > 0:
        flp.set_end_marker(end_tick, create=False)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_project(out, flp.dumps())
    return {
        "file": str(out),
        "patterns": [base + 1, base + len(plan.patterns)],
        "clips": written,
        "channels": {r: c for r, c in iids.items() if r in plan.roles},
        "no_channel": sorted(skipped),
        "unmatched_channels": unmatched,
        "created": created,
        "tempo": plan.bpm,
        **({"mended": mended} if mended else {}),
        **(
            {"note": "the plan is in 4/4 and this project is not: its bar lines do not meet them"}
            if any(num * 4 != 4 * den for _, num, den in flp.signatures())
            else {}
        ),
    }


def _group_of(role: str) -> str:
    """The colour group a role belongs to, as the composer groups them."""
    from fl_mcp.music.compose import GROUPS

    return next((name for name, roles in GROUPS if role in roles), "FX")


def _note_changes(
    before: dict[str, list[list[Any]]], after: dict[str, list[list[Any]]]
) -> dict[str, dict[str, Any]]:
    """For each channel: how many notes were joined with another, moved to another pitch and
    given another length, and [time, old pitch, new pitch] of the first ten that moved."""
    out: dict[str, dict[str, Any]] = {}
    for key, old in before.items():
        new = after.get(key, [])
        gone = Counter((round(e[0], 4), int(e[2])) for e in old)
        gone.subtract((round(e[0], 4), int(e[2])) for e in new)
        left = sorted(k for k, n in gone.items() if n > 0)
        moved = []
        for at, pitch in sorted(k for k, n in gone.items() if n < 0):
            was = next((k for k in left if k[0] == at), None)
            if was is not None:
                left.remove(was)
                moved.append([at, was[1], pitch])
        lasts = {(round(e[0], 4), int(e[2])): e[1] for e in new}
        resized = sum(abs(lasts.get((round(e[0], 4), int(e[2])), e[1]) - e[1]) > 0.005 for e in old)
        if len(old) > len(new) or moved or resized:
            out[key] = {
                "joined": len(old) - len(new),
                "moved": len(moved),
                "resized": resized,
                "first": moved[:10],
            }
    return out


def _kind(spec: dict[str, Any]) -> str:
    """What makes the sound of a channel of a score, stated or told by the file it names."""
    sample = spec.get("wav") or spec.get("sample")
    guess = "wav" if sample else "preset" if spec.get("preset") else "sf2"
    return str(spec.get("kind") or guess).lower()


def build_from_score(
    template: str | Path,
    score: dict[str, Any],
    out: str | Path,
    *,
    donor_flp: str | Path | None = None,
    resolve_harmony: bool | None = None,
) -> dict[str, Any]:
    """Build a hybrid multi-channel, multi-section `.flp` from a structured score dict (D1/D2).

    `score` supports:
      - `tempo`: float (default 120.0)
      - `tempo_map`: list of `[ticks_or_sec, bpm]` (uses seconds when `time_unit == 'seconds'`)
      - `time_signatures`: list of `[pos, num, den]`
      - `sections`: list of `[pos, name]`
      - `time_unit`: `'seconds'` (default) or `'beats'`
      - `channels`: list of channel dicts (`name`, `kind`: `'sf2'|'wav'|'sampler'|'preset'`,
        `sf2`/`wav`/`preset` (see `graft`), `insert`, `level_db`, `pan`, `color`, `enabled`,
        `sf2_release`,
        `events`: `[[start, dur, midi, vel]]`,
        optional `mode` (an `articulation.MODES` name; applies acoustic physics), `pre_ms`, `lo`,
        `hi`, `min_ring`, `audit_mel` (melody-vs-chord audit))
      - `chords`: optional `[[t0_sec, t1_sec, "Am7"], ...]` (pedal / let-ring boundaries + audit)
      - `chord_bounds`: optional extra chord-change times in seconds
      - `audio`: optional files placed as audio clips: `{wav, start, length, offset_s, insert,
        name, pan, gain_db, track}` (start and length in the score's time unit)
      - `inserts`: optional dict `{insert_idx: {name, gain_db, pan, stereo, sends, fx, eq, comp}}`
        with `fx` a list of effect presets and of inserts of other projects (see `graft`)
      - `hall`: optional dict for `patch_fruity_reeverb2(..., send_bus=True)`
      - `resolve_harmony`: optional, `true` lets the ensemble solver change the notes of a score in
        seconds (see `music.theory.resolve_ensemble_harmony`); the answer lists what it changed
      - `automation`: optional list of `{target, points: [[time, value]], curve}` in the score's
        time unit (see `automation_target` for targets and units)
    """
    from fl_mcp import graft
    from fl_mcp.music import articulation as artic
    from fl_mcp.music import score as scores
    from fl_mcp.music.theory import (
        _DEFAULT_SKIP_CHANNELS,
        audit_ensemble_harmony,
        resolve_ensemble_harmony,
    )

    try:
        score = scores.written(score)
        ignored = scores.check(score)
    except ValueError as exc:
        raise FlpError(str(exc)) from None
    flp = Flp.open(template)
    mended = flp.mend()
    bpm = 120.0 if score.get("tempo") is None else float(score["tempo"])
    flp.set_tempo(bpm)
    ppq = flp.ppq
    unit = scores.time_unit(score)
    tempo = _score_tempo(score, bpm, ppq, unit == "seconds")
    in_seconds = _ticks(tempo, ppq)

    def to_tick(time: float) -> float:
        return in_seconds(time) if unit == "seconds" else time * ppq

    ch_specs: list[dict[str, Any]] = list(score.get("channels") or [])
    audio_specs: list[dict[str, Any]] = list(score.get("audio") or [])
    if not ch_specs and not audio_specs:
        raise FlpError("score needs at least one channel in 'channels' or one file in 'audio'")
    keys = scores.channel_keys(ch_specs)

    # Optional ensemble harmony solver (E20) when working in seconds
    raw_by_ch = {
        key: [
            [float(e[0]), float(e[1]), int(e[2]), int(float(e[3])) if len(e) > 3 else 100]
            for e in (c.get("events") or [])
        ]
        for key, c in zip(keys, ch_specs, strict=True)
    }
    harmony_audit: dict[str, Any] | None = None
    physics: dict[str, str] = {}
    melody_audit: dict[str, list[Any]] = {}
    chords = score.get("chords") or []
    chord_slots = [(float(row[0]), float(row[1]), str(row[2])) for row in chords]
    if unit == "seconds":
        extra_bounds = {float(x) for x in (score.get("chord_bounds") or [])}
        bounds = sorted(extra_bounds | set(artic.slot_boundaries(chord_slots)))
        for key, c in zip(keys, ch_specs, strict=True):
            mode = c.get("mode")
            if not mode or mode == "wav" or _kind(c) in ("wav", "sampler"):
                continue
            raw_by_ch[key] = artic.apply_instrument_physics(
                raw_by_ch[key],
                str(mode),
                bounds,
                attack_pre_ms=float(c.get("pre_ms") or 0.0),
                pitch_lo=21 if c.get("lo") is None else int(c["lo"]),
                pitch_hi=108 if c.get("hi") is None else int(c["hi"]),
                min_ring=2.8 if c.get("min_ring") is None else float(c["min_ring"]),
            )
            physics[key] = str(mode)
    if resolve_harmony is None:
        resolve_harmony = bool(score.get("resolve_harmony"))
    if unit == "seconds":
        quiet = {
            key
            for key, c in zip(keys, ch_specs, strict=True)
            if _kind(c) in ("wav", "sampler") or c.get("mode") in ("wav", "perc")
        }
        skip = frozenset({*_DEFAULT_SKIP_CHANNELS, *(k.lower() for k in quiet)})
        solved = raw_by_ch
        if resolve_harmony:
            solved = resolve_ensemble_harmony(raw_by_ch, skip_channels=skip)
        harmony_audit = audit_ensemble_harmony(solved, skip_channels=skip)
        if resolve_harmony:
            harmony_audit["changed"] = _note_changes(raw_by_ch, solved)
        raw_by_ch = solved
        if chord_slots:
            for key, c in zip(keys, ch_specs, strict=True):
                if c.get("audit_mel") and raw_by_ch.get(key):
                    melody_audit[key] = [
                        list(x)
                        for x in artic.audit_melody_clashes(
                            raw_by_ch[key], chord_slots, pre_ms=float(c.get("pre_ms") or 0.0)
                        )
                    ]

    donor = Flp.open(donor_flp) if donor_flp else None
    has_local_sampler = any(c.kind == "sampler" for c in flp.channels())
    ch_iids: dict[str, int] = {}
    donors = graft.Donors()
    grafted: dict[str, list[str]] = {}

    for idx, (key, spec) in enumerate(zip(keys, ch_specs, strict=True)):
        label = str(spec.get("name") or key)
        kind = _kind(spec)
        insert = idx + 1 if spec.get("insert") is None else int(spec["insert"])
        own_color = scores.color("color", spec.get("color"))
        rgb = own_color or (120, 160, 210)
        pan = float(spec["pan"]) if spec.get("pan") is not None else None
        vol: float | None = None
        if spec.get("level_db") is not None:
            # level_db is relative to the channel default, 10000/12800 on FL's volume curve
            default_db = 20.0 * math.log10((11.0 ** (10000.0 / 12800.0) - 1.0) / 10.0)
            vol = max(0.0, min(1.0, fader_position(default_db + float(spec["level_db"]))))
        if kind == "preset":
            if not spec.get("preset"):
                raise FlpError(f"channel '{label}' (kind=preset) needs 'preset'")
            source = str(spec["preset"])
            iid = graft.channel(flp, source, donors, label, insert, own_color, vol, pan)
        elif kind in ("wav", "sampler"):
            sample_path = _full_path(str(spec.get("wav") or spec.get("sample") or ""))
            if not sample_path:
                raise FlpError(f"channel '{label}' (kind={kind}) needs 'wav' or 'sample' path")
            if has_local_sampler:
                iid = flp.add_sampler(label, sample_path, insert, rgb, volume=vol, pan=pan)
            elif donor is not None:
                iid = flp.add_sampler_from_donor(
                    donor, label, sample_path, insert, rgb, volume=vol, pan=pan
                )
            else:
                raise FlpError(
                    f"channel '{label}' needs a Sampler channel in template or donor_flp="
                )
        else:
            sf2_path = _full_path(str(spec.get("sf2") or ""))
            if not sf2_path:
                raise FlpError(f"channel '{label}' (kind=sf2) needs 'sf2' path")
            iid = _add_soundfont_channel(flp, label, sf2_path, insert, rgb, pan)
            if spec.get("sf2_release") is not None or vol is not None:
                s0, e0 = flp._channel_spans()[iid]
                for ev in flp.events[s0:e0]:
                    if ev.id == PLUGIN_PARAMS and spec.get("sf2_release") is not None:
                        ev.data = set_soundfont_release(ev.data, int(spec["sf2_release"]))
                        ev.raw = None
                    elif ev.id == CHAN_LEVELS and vol is not None and len(ev.data) >= 8:
                        buf = bytearray(ev.data)
                        struct.pack_into("<I", buf, 4, round(vol * 12800))
                        ev.data, ev.raw = bytes(buf), None
        ch_iids[key] = iid
        if spec.get("enabled") is False:
            flp.set_channel_enabled(iid, False)
        flp.rename_insert(insert, label)

    # Apply offline mixer inserts & optional send-bus Reeverb 2
    hall = score["hall"].get("insert") if isinstance(score.get("hall"), dict) else None
    wanted = [
        *(score.get("inserts") or {}),
        hall or 0,
        *(a.get("insert") or 0 for a in audio_specs),
    ]
    flp.add_inserts(max(map(int, wanted)))
    for ins_k, ins_cfg in (score.get("inserts") or {}).items():
        if isinstance(ins_cfg, dict):
            flp.set_insert(
                int(ins_k),
                name=None if ins_cfg.get("name") is None else str(ins_cfg["name"]),
                gain_db=ins_cfg.get("gain_db"),
                pan=ins_cfg.get("pan"),
                stereo=ins_cfg.get("stereo"),
                sends=ins_cfg.get("sends"),
            )
            for source in ins_cfg.get("fx") or []:
                names = graft.effects(flp, int(ins_k), str(source), donors)
                grafted.setdefault(str(ins_k), []).extend(names)
            if ins_cfg.get("eq"):
                flp.set_insert_eq(int(ins_k), ins_cfg["eq"])
            if ins_cfg.get("comp"):
                try:
                    flp.set_insert_compressor(int(ins_k), **ins_cfg["comp"])
                except TypeError:
                    raise FlpError(
                        f"comp of insert {ins_k} needs threshold_db and ratio, and takes "
                        "attack_ms, release_ms, gain_db and knee"
                    ) from None
    if isinstance(score.get("hall"), dict):
        h = score["hall"]
        made = flp.patch_fruity_reeverb2(
            insert=None if h.get("insert") is None else int(h["insert"]),
            highcut_hz=h.get("highcut_hz", h.get("highcut")),
            lowcut_hz=h.get("lowcut_hz", h.get("lowcut")),
            size=h.get("size"),
            diffusion=h.get("diffusion"),
            decay_s=h.get("decay_s", h.get("decay")),
            predelay_ms=h.get("predelay_ms", h.get("predelay")),
            damping_hz=h.get("damping_hz"),
            wet=h.get("wet"),
            mod=h.get("mod"),
            send_bus=bool(h.get("send_bus", True)),
        )
        if made is None:
            raise FlpError(
                "the template has no Fruity Reeverb 2 for 'hall': add 'insert', the mixer insert "
                "that gets one"
            )

    # a grace note before the first beat plays on it
    raw_by_ch = {k: [[max(0.0, e[0]), *e[1:]] for e in evs] for k, evs in raw_by_ch.items()}

    # Slice notes by sections (or build one master section if none provided)
    raw_secs = score.get("sections") or [[0.0, "Main"]]
    sec_list = sorted((max(0.0, float(s[0])), str(s[1])) for s in raw_secs)
    if any(e[0] < sec_list[0][0] - 1e-4 for evs in raw_by_ch.values() for e in evs):
        sec_list.insert(0, (0.0, "Main"))  # what plays before the first section starts
    max_end_unit = max(
        (float(e[0]) + float(e[1]) for evs in raw_by_ch.values() for e in evs),
        default=4.0,
    )
    if max(to_tick(max_end_unit), to_tick(sec_list[-1][0])) > 0xFFFFFF:
        raise FlpError("the score is longer than FL's playlist can be: is time_unit right?")
    existing_pats = flp.patterns()
    pat_iid = max(existing_pats, default=0)
    clips: list[tuple[int, int, int, int]] = []

    for s_idx, (s_start, s_name) in enumerate(sec_list):
        s_end = sec_list[s_idx + 1][0] if s_idx + 1 < len(sec_list) else max_end_unit
        s_start_tk = int(round(to_tick(s_start)))
        s_len_tk = max(ppq, int(round(to_tick(s_end))) - s_start_tk)
        sec_notes: list[bytes] = []
        for key, iid in ch_iids.items():
            for t0, dur, pitch, vel in raw_by_ch.get(key, ()):
                if s_start - 1e-4 <= t0 < s_end - 1e-4 or (
                    s_idx + 1 == len(sec_list) and t0 >= s_start - 1e-4
                ):
                    begin = to_tick(t0)
                    rel_tk = max(0, int(round(begin)) - s_start_tk)
                    d_tk = max(1, int(round(to_tick(t0 + dur) - begin)))
                    sec_notes.append(note_record(rel_tk, d_tk, int(pitch), iid, int(vel)))
        if sec_notes:
            pat_iid += 1
            flp.put_pattern(pat_iid, sec_notes, s_name)
            clips.append((s_start_tk, pat_iid, s_len_tk, 1))

    if clips or audio_specs:
        flp.set_playlist(clips, mode="replace", synthesize=True)

    for ts_item in score.get("time_signatures") or []:
        t_pos, num, den = ts_item[:3]
        flp.set_time_signature(int(num), int(den), ticks=int(round(to_tick(float(t_pos)))))

    lanes: dict[int, list[tuple[int, int]]] = {}
    if score.get("automation"):
        lanes = automation_lanes(list(score["automation"]), to_tick, ppq, ch_iids, flp.effect_slot)
    if len(tempo) > 2 or tempo[0][1] != bpm:
        flp.set_tempo(tempo[0][1])
        lanes[REC_TEMPO] = [(t, round(v * 1000)) for t, v in tempo]
    audio_clips = _add_score_audio(flp, audio_specs, to_tick, tempo)

    ends = [c[0] + c[2] for c in clips] + [c["ticks"][1] for c in audio_clips]
    end_tk = max(ends, default=int(round(to_tick(max_end_unit))))
    auto_report: dict[str, Any] | None = None
    # an event on or after the end tick adds a bar to the song
    lanes = {
        rid: [(min(t, end_tk - 1), v) for t, v in p if t <= end_tk] for rid, p in lanes.items()
    }
    if any(lanes.values()):
        auto_report = flp.set_automation(lanes)
    flp.set_end_marker(end_tk, create=True)
    for s_start, s_name in sec_list:  # after it: a section called "End" is not the end marker
        flp.add_marker(int(round(to_tick(s_start))), s_name)

    out_path = Path(out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_project(out_path, flp.dumps())
    return {
        "file": str(out_path),
        "tempo": bpm,
        "ppq": ppq,
        "channels": ch_iids,
        **({"ignored": ignored} if ignored else {}),
        "sections": len(sec_list),
        "clips": len(clips),
        **({"audio": audio_clips} if audio_clips else {}),
        **({"effects": grafted} if grafted else {}),
        "end_ticks": end_tk,
        "harmony_audit": harmony_audit,
        "articulation": physics,
        "melody_audit": melody_audit,
        "automation": auto_report,
        **({"mended": mended} if mended else {}),
    }
