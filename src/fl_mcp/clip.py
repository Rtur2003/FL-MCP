"""A few seconds of a file as sound, for a model that can hear: its loudest place, or the one that
is asked for. Two files come as loud as each other, because the louder one always seems better."""

from __future__ import annotations

import io
import math
import re
from pathlib import Path
from typing import Any

from fl_mcp import audio

SECONDS = 10.0
WORD = re.compile(r"\bhear(?:@(\d+)(?::(\d\d))?)?(?![\w@])")


def wanted(ops: str | None) -> bool:
    return WORD.search((ops or "").lower()) is not None


def _place(ops: str) -> float | None:
    """The second that `hear@75` or `hear@1:15` names."""
    found = WORD.search(ops.lower())
    if not found or not found[1]:
        return None
    return int(found[1]) * 60 + int(found[2]) if found[2] else float(found[1])


def _loudest(x: Any, fs: int, size: int) -> int:
    np, _, _ = audio._libs()
    if len(x) <= size:
        return 0
    power = np.concatenate([[0.0], np.cumsum(np.square(x, dtype="float64").sum(axis=1))])
    starts = np.arange(0, len(x) - size + 1, max(1, fs // 4))
    return int(starts[int(np.argmax(power[starts + size] - power[starts]))])


def cut(path: str | Path, reference: str | Path | None = None, ops: str = "hear") -> Any:
    """([MP3 of each file], what they are)."""
    np, _, sf = audio._libs()
    at, pieces, rows = _place(ops), [], []
    for file in (path, reference) if reference else (path,):
        x, fs = audio.load(file)
        size = min(len(x), round(SECONDS * fs))
        start = _loudest(x, fs, size) if at is None else round(at * fs)
        if start >= len(x):
            raise ValueError(f"{Path(file).name} ends at {len(x) / fs:.0f} s, before hear@{at:g}")
        piece = x[start : start + size].astype("float32")
        pieces.append((piece, fs, audio.loudness(piece, fs)["lufs_i"]))
        rows.append({"file": Path(file).name, "from_s": round(start / fs, 1),
                     "seconds": round(len(piece) / fs, 1)})  # fmt: skip
    known = [loud for *_, loud in pieces if loud is not None]
    made = []
    for (piece, fs, loud), row in zip(pieces, rows, strict=True):
        turn = min(known) - loud if len(known) == 2 else 0.0
        if turn:
            row["turned_db"] = round(turn, 1)
        edge = min(len(piece) // 2, fs // 100)
        ramp = np.linspace(0, 1, edge, dtype="float32")[:, None]
        piece = piece * np.float32(10 ** (turn / 20))
        if edge:
            piece[:edge] *= ramp
            piece[-edge:] *= ramp[::-1]
        if fs not in (32000, 44100, 48000):  # what an MP3 can hold and every client plays
            piece, fs = _resampled(piece, fs), 48000
        file = io.BytesIO()
        sf.write(file, piece[:, :2], fs, format="MP3")
        made.append(file.getvalue())
    note = "for a model that hears; it went to the AI service with this answer"
    return made, {"clips": rows, "note": note}


def _resampled(x: Any, fs: int) -> Any:
    _, signal, _ = audio._libs()
    by = math.gcd(fs, 48000)
    return signal.resample_poly(x, 48000 // by, fs // by, axis=0).astype("float32")
