"""Drums, 808s and transition effects made from nothing: each a WAV file in the key and the length
that the song needs, with no sample pack and nobody else's recording in it."""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import audio, paths
from fl_mcp.music.theory import number, pc_of

FS = 44100
PEAK = 10 ** (-1 / 20)
MAX_SECONDS = 30.0


def _time(np: Any, seconds: float) -> Any:
    return np.arange(max(64, round(seconds * FS))) / FS


def _band(np: Any, x: Any, low: float, high: float) -> Any:
    """What lies between two frequencies; each edge falls by about 12 dB an octave."""
    size = -(-2 * len(x) // 1024) * 1024  # a length with a large prime in it is ten times slower
    freqs = np.fft.rfftfreq(size, 1 / FS)
    gain = 1 / np.sqrt(1 + (np.maximum(low, 1e-3) / np.maximum(freqs, 1e-3)) ** 4)
    gain = gain / np.sqrt(1 + (freqs / high) ** 4)
    return np.fft.irfft(np.fft.rfft(x, size) * gain, size)[: len(x)]


def _sweep(np: Any, t: Any, end: float, start: float, fall: float) -> Any:
    """A sine that falls from one frequency to another, most of the way in `fall` seconds."""
    return np.sin(2 * np.pi * (end * t + (start - end) * fall * (1 - np.exp(-t / fall))))


def _drive(np: Any, x: Any, amount: float) -> Any:
    if amount <= 0:
        return x
    push = 1 + 9 * amount
    return np.tanh(push * x) / math.tanh(push)


def _kick(
    np: Any, rng: Any, *, hz: float = 49.0, decay: float = 0.32, punch: float = 0.5,
    click: float = 0.4, drive: float = 0.2,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 4))
    body = _sweep(np, t, hz, hz * (2.5 + 5 * punch), 0.012 + 0.03 * (1 - punch))
    body = body * np.exp(-t / decay * 1.6)
    knock = _sweep(np, t, hz * 3, hz * 14, 0.004) * np.exp(-t / 0.012)
    tick = _band(np, rng.normal(0, 1, len(t)), 1500, 7000) * np.exp(-t / 0.0025)
    return _drive(np, body + punch * 0.35 * knock + click * 0.35 * tick, drive)


def _808(
    np: Any, rng: Any, *, hz: float = 43.65, decay: float = 1.2, punch: float = 0.35,
    click: float = 0.15, drive: float = 0.6,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 3))
    body = _sweep(np, t, hz, hz * (1.5 + 3 * punch), 0.02)
    body = body * np.exp(-t / decay * 1.6)
    tick = _band(np, rng.normal(0, 1, len(t)), 800, 5000) * np.exp(-t / 0.003)
    if drive > 0:
        # overtones beside the clean note: an 808 without them is not there on a small speaker
        dirt = np.tanh((1 + 10 * drive) * (body + np.abs(body)))
        body = np.tanh((1 - 0.7 * drive) * body + 4 * drive * _band(np, dirt, 1.7 * hz, 5000))
    return _band(np, body + click * 0.4 * tick, 20, 6000)


def _snare(
    np: Any, rng: Any, *, hz: float = 185.0, decay: float = 0.18, punch: float = 0.5,
    tone: float = 0.5, drive: float = 0.15,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 5))
    drum = _sweep(np, t, hz, hz * (1.3 + punch), 0.01) * np.exp(-t / (0.35 * decay + 0.02))
    drum += 0.6 * _sweep(np, t, hz * 1.78, hz * 2.4, 0.008) * np.exp(-t / (0.25 * decay + 0.01))
    wires = _band(np, rng.normal(0, 1, len(t)), 1400, 9500)
    wires *= 0.75 * np.exp(-t / decay * 1.4) + 0.8 * punch * np.exp(-t / 0.008)
    return _drive(np, 0.9 * tone * drum + (1.1 - 0.6 * tone) * 0.55 * wires, drive)


def _clap(
    np: Any, rng: Any, *, decay: float = 0.2, tone: float = 0.5, hands: float = 4.0,
    drive: float = 0.1,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 5))
    noise = _band(np, rng.normal(0, 1, len(t)), 700 + 500 * tone, 2500 + 5000 * tone)
    env, at = np.zeros(len(t)), 0.0
    for _ in range(max(1, int(hands))):
        env += np.where(t >= at, np.exp(-np.maximum(t - at, 0) / 0.004), 0)
        last, at = at, at + 0.009 + 0.004 * rng.random()
    env += 0.8 * np.where(t >= last, np.exp(-np.maximum(t - last, 0) / decay * 2.2), 0)
    return _drive(np, noise * env * 0.5, drive)


def _metal(np: Any, rng: Any, t: Any, base: float) -> Any:
    """Six square waves whose ratios have no common note, as in the analogue machines."""
    out = np.zeros(len(t))
    for ratio in (2.0, 3.0, 4.16, 5.43, 6.79, 8.21):
        wave = np.sin(2 * np.pi * base * ratio * t + 2 * np.pi * rng.random())
        out += np.tanh(8 * wave)
    return out / 6


def _hat(
    np: Any, rng: Any, *, hz: float = 165.0, decay: float = 0.05, tone: float = 0.5,
    drive: float = 0.0,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 6 + 0.02))
    out = []
    metal = _metal(np, rng, t, hz)
    for _ in range(2):  # the noise differs left and right
        x = tone * metal + (1 - tone) * 0.6 * rng.normal(0, 1, len(t))
        x = _band(np, _band(np, x, 6500, 17000), 6500, 17000)
        out.append(_drive(np, x * (np.exp(-t / decay * 1.5) + 0.5 * np.exp(-t / 0.004)), drive))
    return np.stack(out, axis=1)


def _cymbal(
    np: Any, rng: Any, *, hz: float = 240.0, decay: float = 1.4, tone: float = 0.35,
    punch: float = 0.4,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 3))
    shared = np.zeros(len(t))
    for _ in range(48):  # partials without order; the high ones die first
        f = hz * 2 ** (rng.random() * 5.6)
        ring = np.exp(-t / decay * (1 + f / 6000))
        shared += np.sin(2 * np.pi * (f * t + rng.random())) * ring
    out = []
    for _ in range(2):
        noise = _band(np, rng.normal(0, 1, len(t)), 3500, 15000)
        wash = noise * (np.exp(-t / decay * 1.8) + punch * np.exp(-t / 0.02))
        x = _band(np, 0.16 * tone * shared + (1 - tone) * wash, 900, 16000)
        out.append(x * np.minimum(1, t / 0.0008))
    return np.stack(out, axis=1)


def _tom(
    np: Any, rng: Any, *, hz: float = 110.0, decay: float = 0.3, punch: float = 0.4,
    tone: float = 0.8, drive: float = 0.1,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 4))
    x = _sweep(np, t, hz, hz * (1.3 + punch), 0.04) * np.exp(-t / decay * 1.6)
    x += 0.3 * _sweep(np, t, hz * 1.59, hz * 2.2, 0.03) * np.exp(-t / decay * 3)
    skin = _band(np, rng.normal(0, 1, len(t)), 300, 5000) * np.exp(-t / 0.012)
    return _drive(np, tone * x + 0.35 * (1.2 - tone) * skin, drive)


def _rim(np: Any, rng: Any, *, hz: float = 480.0, decay: float = 0.03, tone: float = 0.6) -> Any:
    t = _time(np, min(MAX_SECONDS, decay * 8 + 0.02))
    x = np.sin(2 * np.pi * hz * t) + 0.8 * np.sin(2 * np.pi * hz * 3.47 * t)
    tick = _band(np, rng.normal(0, 1, len(t)), 2000, 9000) * np.exp(-t / 0.002)
    return _drive(np, tone * x * np.exp(-t / decay * 1.5) + (1 - tone) * tick, 0.2)


def _shaker(np: Any, rng: Any, *, decay: float = 0.07, tone: float = 0.5) -> Any:
    t = _time(np, min(MAX_SECONDS, decay * 5))
    rise = np.minimum(1, t / (0.35 * decay)) ** 2
    noise = _band(np, rng.normal(0, 1, len(t)), 3500 + 3000 * tone, 14000)
    return noise * rise * np.exp(-np.maximum(t - 0.35 * decay, 0) / decay * 2)


def _slide(np: Any, rng: Any, t: Any, share: Any, tone: float) -> Any:
    """Noise through a band whose place `share` (0 low, 1 high) says, with a rising tone in it."""
    size, hop = 2048, 512
    window = np.hanning(size)
    out = np.zeros((len(t) + 2 * size, 2))
    freqs = np.fft.rfftfreq(size, 1 / FS)
    for side in range(2):
        noise = rng.normal(0, 1, len(out))
        for a in range(0, len(t) + size, hop):
            place = share[min(len(share) - 1, a)]
            middle = 200 * 60 ** float(place)
            gain = np.exp(-0.5 * (np.log2(np.maximum(freqs, 1) / middle) / 0.9) ** 2)
            piece = np.fft.irfft(np.fft.rfft(noise[a : a + size] * window) * gain)
            out[a : a + size, side] += piece * window
    out = out[size // 2 : size // 2 + len(t)]
    out /= max(1e-9, float(np.abs(out).max()))
    hz = 110 * 2 ** (3 * share)
    voice = np.cumsum(hz) / FS
    saw = sum(np.sin(2 * np.pi * k * voice) / k for k in (1, 2, 3, 4))
    return out * (1 - 0.5 * tone) + 0.25 * tone * saw[:, None]


def _riser(np: Any, rng: Any, *, seconds: float = 4.0, tone: float = 0.4) -> Any:
    t = _time(np, seconds)
    part = t / t[-1]
    return _slide(np, rng, t, part**1.3, tone) * (0.03 + part**2)[:, None]


def _downlifter(np: Any, rng: Any, *, seconds: float = 4.0, tone: float = 0.4) -> Any:
    t = _time(np, seconds)
    part = t / t[-1]
    return _slide(np, rng, t, (1 - part) ** 1.3, tone) * ((1 - part) ** 1.6)[:, None]


def _impact(
    np: Any, rng: Any, *, hz: float = 41.2, decay: float = 1.8, tone: float = 0.5,
    drive: float = 0.4,
) -> Any:  # fmt: skip
    t = _time(np, min(MAX_SECONDS, decay * 2.5))
    boom = _drive(np, _sweep(np, t, hz, hz * 4, 0.05) * np.exp(-t / decay * 1.8), drive)
    out = []
    for _ in range(2):
        noise = rng.normal(0, 1, len(t))
        crash = _band(np, noise, 300, 9000) * np.exp(-t / decay * 4)
        air = _band(np, noise, 2500, 14000) * np.exp(-t / decay * 2) * 0.25
        out.append(boom * (0.5 + 0.5 * tone) + (1 - 0.7 * tone) * 0.3 * (crash + air))
    return np.stack(out, axis=1)


KINDS: dict[str, Callable[..., Any]] = {
    "kick": _kick, "808": _808, "snare": _snare, "clap": _clap, "hat": _hat, "open": _hat,
    "cymbal": _cymbal, "tom": _tom, "rim": _rim, "shaker": _shaker, "riser": _riser,
    "downlifter": _downlifter, "impact": _impact,
}  # fmt: skip
_DEFAULTS = {"open": {"decay": 0.32}}
_RANGE = {"hz": (20.0, 2000.0), "decay": (0.01, 8.0), "seconds": (0.1, MAX_SECONDS),
          "hands": (1.0, 8.0)}  # fmt: skip


def shapes(kind: str) -> dict[str, float]:
    """What can be set for a kind, with the value it has when it is not."""
    given = {
        name: p.default
        for name, p in inspect.signature(KINDS[kind]).parameters.items()
        if p.kind is p.KEYWORD_ONLY
    }
    return {**given, **_DEFAULTS.get(kind, {})}


def make(kind: str, *, seed: int = 0, **shape: float) -> Any:
    """The sound as an array of frames and channels at 44.1 kHz, its peak at -1 dBFS."""
    np, _, _ = audio._libs()
    if kind not in KINDS:
        raise ValueError(f"no recipe for {kind!r}: there is {', '.join(KINDS)}")
    known = shapes(kind)
    if unknown := sorted(set(shape) - set(known)):
        raise ValueError(
            f"{kind} has no {', '.join(unknown) or 'such setting'}: it takes {', '.join(known)}"
        )
    for name, value in shape.items():
        low, high = _RANGE.get(name, (0.0, 1.0))
        if not low <= value <= high:
            raise ValueError(f"{name} of {kind} is between {low:g} and {high:g}, not {value:g}")
    x = KINDS[kind](np, np.random.default_rng(seed), **{**known, **shape})
    x = np.atleast_2d(x.T).T.astype("float64")
    fade = min(len(x) // 4, round(0.01 * FS))
    if kind == "riser":  # it stops at the drop, without a click
        fade = min(fade, round(0.003 * FS))
    x[-fade:] *= np.linspace(1, 0, fade)[:, None]
    x[:16] *= np.linspace(0, 1, 16)[:, None]
    return x * (PEAK / max(1e-9, float(np.abs(x).max())))


def _midi(text: str) -> int:
    """29 or F1, with C4 = 60."""
    if text.isdecimal():
        return int(text)
    found = re.fullmatch(r"([A-Ga-g][#b]?)(-?\d)", text)
    if not found:
        raise ValueError("a note is a MIDI number, or a name such as F1 with C4 = 60")
    return pc_of(found[1]) + 12 * (int(found[2]) + 1)


def run(ops: str, bpm: float | None = None, out_dir: str | Path | None = None) -> dict[str, Any]:
    """`make kick note=F1 decay=0.4`: write the sound and say what it is made of."""
    import soundfile

    words = ops.split()[1:]
    if not words or words[0].lower() not in KINDS:
        raise ValueError(
            f"make what? One of {', '.join(KINDS)}, as in 'make 808 note=F1 decay=1.5'"
        )
    kind = words[0].lower()
    shape: dict[str, float] = {}
    seed, note = 0, None
    for word in words[1:]:
        name, eq, value = word.partition("=")
        if not eq:
            raise ValueError(f"'{word}' is no setting: write it as name=value")
        if name == "note":
            note = _midi(value)
            shape["hz"] = 440.0 * 2 ** ((note - 69) / 12)
        elif name == "beats":
            if not bpm:
                raise ValueError("beats needs bpm")
            shape["seconds"] = number(value, name) * 60 / bpm
        elif name == "seed":
            if not re.fullmatch(r"\d{1,20}", value):
                raise ValueError(f"seed must be a whole number, not {value[:40]!r}")
            seed = int(value)  # a plan without a seed of its own has one of up to ten digits
        else:
            shape[name] = number(value, name)
    x = make(kind, seed=seed, **shape)
    folder = Path(out_dir).expanduser() if out_dir else paths.data_dir() / "samples" / "made"
    folder.mkdir(parents=True, exist_ok=True)
    label = "-".join([kind, *(w.replace("=", "") for w in words[1:])])
    path = paths.unused(folder / f"{label.replace('#', 's')}.wav")
    soundfile.write(path, x, FS, subtype="PCM_24")
    out = {"file": str(path), "kind": kind, "dur_s": round(len(x) / FS, 3)}
    out["shape"] = {k: round(v, 3) for k, v in {**shapes(kind), **shape}.items()}
    if note is not None:
        out["root"] = note
    return out
