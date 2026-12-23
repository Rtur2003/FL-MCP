"""Opens the sample files that common readers refuse.

Most of the packs FL Studio ships are Ogg Vorbis in a WAV: the file ends in `.wav`, its format tag
says Vorbis, and the data chunk is a whole Ogg file. libsndfile and Python's `wave` read neither.
The Ogg file is often padded to the next half second; the WAV states the real length."""

import io
import struct
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

_VORBIS = {0x674F, 0x6750, 0x6751, 0x676F, 0x6770, 0x6771}


class _Ogg(NamedTuple):
    start: int
    size: int
    frames: int
    rate: int


def _chunks(file: BinaryIO) -> dict[bytes, tuple[int, int]]:
    """Where the first chunk of each name is: its start and its size."""
    head = file.read(12)
    if head[:4] != b"RIFF" or head[8:] != b"WAVE":
        return {}
    found: dict[bytes, tuple[int, int]] = {}
    at = 12
    while len(head := file.read(8)) == 8:
        name, size = struct.unpack("<4sI", head)
        if not size and name == bytes(4):  # silence behind a data chunk of unknown size
            break
        at += 8
        found.setdefault(name, (at, size))
        at += size + (size & 1)
        file.seek(at)
    return found


def _ogg(path: str | Path) -> _Ogg | None:
    """The Ogg file inside a WAV; None for any other file."""
    with open(path, "rb") as file:
        chunks = _chunks(file)
        if not {b"fmt ", b"fact", b"data"} <= chunks.keys():
            return None
        file.seek(chunks[b"fmt "][0])
        head = file.read(8)
        file.seek(chunks[b"fact"][0])
        frames = int.from_bytes(file.read(4), "little")
        start, size = chunks[b"data"]
        file.seek(start)
        if len(head) < 8 or file.read(4) != b"OggS":
            return None
    tag, _, rate = struct.unpack("<HHI", head)
    return _Ogg(start, size, frames, rate) if tag in _VORBIS and rate and frames else None


def load(path: str | Path, seconds: float | None = None) -> tuple[Any, int]:
    """Samples as float32 of shape (frames, channels) and the sample rate, all of them or the
    first `seconds`. Needs soundfile."""
    import soundfile

    file: Any = str(path)
    limit = None
    if inside := _ogg(path):
        with open(path, "rb") as wav:
            wav.seek(inside.start)
            file = io.BytesIO(wav.read(inside.size))
        limit = inside.frames
    with soundfile.SoundFile(file) as sound:
        if seconds is not None:
            first = int(seconds * sound.samplerate)
            limit = first if limit is None else min(limit, first)
        data = sound.read(-1 if limit is None else limit, always_2d=True, dtype="float32")
        return data, sound.samplerate


def length(path: str | Path) -> tuple[int, int]:
    """Frames and sample rate. Needs soundfile for any file but an Ogg in a WAV."""
    if inside := _ogg(path):
        return inside.frames, inside.rate
    import soundfile

    info = soundfile.info(str(path))
    return info.frames, info.samplerate
