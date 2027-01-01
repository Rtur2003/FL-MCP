"""One picture of a sound for a model that can see: its wave, its spectrum over time on a log scale
and its loudness, on one time axis. Drawn without an imaging library, as a PNG."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Any

from fl_mcp import audio

WIDTH, LEFT, PAD = 960, 44, 6
WAVE, SPECTRUM, LOUD = 90, 260, 90
LOW_HZ, HIGH_HZ = 30.0, 18000.0
RANGE_DB = 72.0  # from the loudest point of the spectrum to black

_BACK, _GRID, _TEXT = (17, 18, 23), (52, 55, 66), (196, 200, 212)
_WAVE, _PEAK, _LINE, _GOAL = (74, 144, 217), (142, 190, 236), (255, 184, 77), (120, 200, 120)
# from black over violet and orange to pale yellow, even in brightness
_HEAT = ((0, 0, 6), (40, 11, 84), (101, 21, 110), (159, 42, 99), (212, 72, 66), (245, 125, 21),
         (250, 193, 39), (252, 255, 164))  # fmt: skip
# 3 x 5 dots for each sign, a row for three bits
_FONT = {
    "0": 0o75557, "1": 0o26227, "2": 0o71747, "3": 0o71717, "4": 0o55711, "5": 0o74717,
    "6": 0o74757, "7": 0o71122, "8": 0o75757, "9": 0o75717, "-": 0o00700, ".": 0o00002,
    ":": 0o02020, "k": 0o45655, "s": 0o06427, "L": 0o44447, "U": 0o55557, "F": 0o74644,
    "S": 0o74717, "A": 0o25755, "B": 0o65656,
}  # fmt: skip


def _text(image: Any, x: int, y: int, words: str, color: tuple[int, int, int] = _TEXT) -> None:
    """Write at twice the size of the dots, the top left corner at x, y."""
    for sign in words:
        dots = _FONT.get(sign, 0)
        for row in range(5):
            for col in range(3):
                if dots >> (3 * (4 - row) + 2 - col) & 1:
                    image[y + 2 * row : y + 2 * row + 2, x + 2 * col : x + 2 * col + 2] = color
        x += 8


def _png(image: Any) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(name + data)
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", crc)

    height, width, _ = image.shape
    rows = b"".join(b"\0" + row.tobytes() for row in image)
    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + body


def _wave(np: Any, image: Any, x: Any, top: int) -> None:
    n = image.shape[1] - LEFT - PAD
    edges = np.linspace(0, len(x), n + 1).astype(int)
    mid = top + WAVE // 2
    image[mid, LEFT : LEFT + n] = _GRID
    for k in range(n):
        piece = x[edges[k] : max(edges[k] + 1, edges[k + 1])]
        high, low = float(piece.max()), float(piece.min())
        rms = float(np.sqrt(np.mean(piece.astype("float64") ** 2)))
        half = WAVE // 2 - 1
        for a, b, color in ((high, low, _PEAK), (rms, -rms, _WAVE)):
            first, last = (mid - round(half * max(-1.0, min(1.0, v))) for v in (a, b))
            image[first : last + 1, LEFT + k] = color


def _spectrum(np: Any, signal: Any, image: Any, x: Any, fs: int, top: int) -> None:
    n = image.shape[1] - LEFT - PAD
    mono = x.mean(axis=1).astype("float64")
    size = 4096
    if len(mono) < size:
        mono = np.pad(mono, (0, size - len(mono)))
    freqs = np.fft.rfftfreq(size, 1 / fs)
    high = min(HIGH_HZ, 0.49 * fs)
    rows = LOW_HZ * (high / LOW_HZ) ** (1 - np.arange(SPECTRUM) / (SPECTRUM - 1))
    window = np.hanning(size)
    per = 3  # frames averaged in a column
    at = np.linspace(0, len(mono) - size, n * per).astype(int)
    level = np.empty((SPECTRUM, n))
    tilt = 10 * np.log10(np.maximum(rows, 60) / 1000) * 0.9  # music falls by about 3 dB an octave
    for a in range(0, n, 64):
        block = at[a * per : (a + 64) * per]
        power = np.abs(np.fft.rfft(mono[block[:, None] + np.arange(size)] * window)) ** 2
        power = power.reshape(-1, per, power.shape[1]).mean(axis=1)
        for k, column in enumerate(power):
            level[:, a + k] = 10 * np.log10(np.interp(rows, freqs, column) + 1e-14) + tilt
    share = np.clip(1 + (level - np.percentile(level, 99.8)) / RANGE_DB, 0, 1) * (len(_HEAT) - 1)
    heat = np.array(_HEAT, dtype="float64")
    low = np.minimum(share.astype(int), len(_HEAT) - 2)
    part = (share - low)[..., None]
    image[top : top + SPECTRUM, LEFT : LEFT + n] = heat[low] * (1 - part) + heat[low + 1] * part
    for hz, words in ((50, "50"), (100, "100"), (200, "200"), (500, "500"), (1000, "1k"),
                      (2000, "2k"), (5000, "5k"), (10000, "10k")):  # fmt: skip
        if hz < high:
            y = top + round((1 - math.log(hz / LOW_HZ) / math.log(high / LOW_HZ)) * (SPECTRUM - 1))
            image[y, LEFT - 4 : LEFT] = _TEXT
            _text(image, LEFT - 8 - 8 * len(words), y - 5, words)


def _loudness(np: Any, image: Any, x: Any, fs: int, top: int, target: float | None) -> None:
    """Short-term loudness, three seconds long, or shorter in a short file."""
    n = image.shape[1] - LEFT - PAD
    span = max(1, min(3 * fs, len(x) // 4))
    _, signal, _ = audio._libs()
    total = np.zeros(len(x) + 1)
    for c in range(x.shape[1]):
        v = x[:, c].astype("float64")
        for b, a in audio.k_filters(fs):
            v = signal.lfilter(b, a, v)
        total[1:] += np.cumsum(v * v)
    middle = np.linspace(0, len(x), n)
    first = np.clip(middle - span / 2, 0, len(x) - 1).astype(int)
    last = np.clip(middle + span / 2, 1, len(x)).astype(int)
    level = -0.691 + 10 * np.log10((total[last] - total[first]) / (last - first) + 1e-12)
    roof = 6 * math.ceil((max(float(level.max()), target or -99.0) + 1) / 6)

    def y_of(db: Any) -> Any:
        return top + np.clip((roof - db) / 30 * (LOUD - 1), 0, LOUD - 1).astype(int)

    for db in range(roof - 6, roof - 30, -6):
        y = int(y_of(np.float64(db)))
        image[y, LEFT : LEFT + n] = _GRID
        _text(image, LEFT - 8 - 8 * len(str(db)), y - 5, str(db))
    if target is not None:
        image[int(y_of(np.float64(target))), LEFT : LEFT + n : 2] = _GOAL
    ys = y_of(level)
    for k in range(n):
        a, b = sorted((int(ys[max(0, k - 1)]), int(ys[k])))
        image[a : b + 2, LEFT + k] = _LINE


def _times(image: Any, seconds: float, y: int) -> None:
    n = image.shape[1] - LEFT - PAD
    steps = (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800)
    step = next((s for s in steps if seconds / s <= 12), 3600)
    for k in range(int(seconds / step) + 1):
        t = k * step
        at = LEFT + min(n - 1, round(t / seconds * n))
        image[y - 4 : y, at] = _TEXT
        words = f"{int(t) // 60}:{int(t) % 60:02d}" if seconds >= 60 else f"{t:g}s"
        if at + 8 * len(words) < image.shape[1]:
            _text(image, at + 3, y - 1, words)


def draw(
    path: str | Path, target: float | None = None, reference: str | Path | None = None
) -> bytes:
    """The PNG of one file, or of two of them below each other, the second as loud as the first."""
    np, signal, _ = audio._libs()
    files = [audio.load(f) for f in (path, reference) if f]
    if len(files) == 2:
        loud = [audio.loudness(*f).get("lufs_i") for f in files]
        if None not in loud:
            sound, fs = files[1]
            files[1] = (np.clip(sound * 10 ** ((loud[0] - loud[1]) / 20), -1, 1), fs)
    part = WAVE + SPECTRUM + LOUD + 4 * PAD + 14
    image = np.empty((part * len(files), WIDTH, 3), "uint8")
    image[:] = _BACK
    for k, (x, fs) in enumerate(files):
        top = part * k + PAD
        _wave(np, image, x, top)
        _spectrum(np, signal, image, x, fs, top + WAVE + PAD)
        _loudness(np, image, x, fs, top + WAVE + SPECTRUM + 2 * PAD, target)
        _times(image, len(x) / fs, top + part - 14 - PAD)
    return _png(image)
