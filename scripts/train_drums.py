"""Train the small network that `fl_mcp.transcribe` reads drums with.

Usage:
    python scripts/train_drums.py --out drums.npz              the network as it is shipped
    python scripts/train_drums.py --out x.npz --songs 90 --rounds 2    a quick try

Nothing is recorded or downloaded. The drums come from `fl_mcp.oneshot` and from a simple model of
a struck skin with wires under it, the music behind them from plain waves, and the grooves from
chance, so the weights hold nobody else's sounds. `--check` measures a network on grooves it was
not trained on. Needs the `audio` extra; the full run takes about half an hour on three cores."""

import argparse
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fl_mcp import oneshot, transcribe  # noqa: E402

FS, HOP = transcribe.FS, transcribe.HOP
LANES = tuple(transcribe.LANES)
SOUNDS = {"kick": 900, "snare": 1100, "hat": 500, "open": 300, "cymbal": 450, "tom": 500}
SKINS = {  # the range of a struck drum: Hz, ring in s, how loud its wires and its stick are
    "kick": ((42, 95), (0.04, 0.25), (0.005, 0.05), (700, 3000)),
    "snare": ((140, 300), (0.03, 0.16), (0.3, 1.6), (1500, 5000)),
    "tom": ((65, 260), (0.12, 0.5), (0.01, 0.12), (1500, 5000)),
}
BACKINGS = 260
HIDDEN = (96, 32)
SECONDS = 6.0
NAMES = ("w0", "b0", "w1", "b1", "w2", "b2")

Rng = random.Random


def between(r: Rng, low: float, high: float) -> float:
    """A number between two others, even in ratios."""
    return low * (high / low) ** r.random()


def noise(r: Rng, n: int) -> Any:
    return np.random.default_rng(r.randrange(1 << 30)).normal(0, 1, n)


def quick(n: int) -> int:
    """The next length that a Fourier transform is fast with."""
    return -(-n // 1024) * 1024


def room(r: Rng, x: Any, seconds: float, much: float) -> Any:
    n = int(seconds * FS)
    tail = noise(r, n) * np.exp(-np.arange(n) / n * 6)
    tail /= np.sqrt((tail**2).sum())
    size = quick(len(x) + n)
    return x + much * np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(tail, size), size)[: len(x)]


def made(r: Rng, lane: str) -> Any:
    """A drum of `oneshot`, somewhere in the range that its kind can have."""
    u = r.random
    kind, shape = lane, {"tone": u(), "drive": u() ** 2}
    if lane == "kick":
        kind = "808" if u() < 0.2 else "kick"
        low, high, short, long = (30, 70, 0.25, 1.2) if kind == "808" else (35, 85, 0.08, 0.6)
        shape = {"hz": between(r, low, high), "decay": between(r, short, long), "punch": u(),
                 "click": u(), "drive": u() ** 2}  # fmt: skip
    elif lane == "snare" and u() < 0.33:
        kind = "clap"
        shape |= {"decay": between(r, 0.06, 0.45), "hands": r.randint(1, 6)}
    elif lane == "snare" and u() < 0.1:
        kind, shape = "rim", {"hz": between(r, 300, 1200), "decay": between(r, 0.01, 0.08)}
    elif lane == "snare":
        shape |= {"hz": between(r, 120, 330), "decay": between(r, 0.06, 0.5), "punch": u()}
    elif lane == "hat" and u() < 0.15:
        kind, shape = "shaker", {"decay": between(r, 0.02, 0.1), "tone": u()}
    elif lane in ("hat", "open"):
        short, long = (0.012, 0.1) if lane == "hat" else (0.16, 0.8)
        shape |= {"hz": between(r, 90, 320), "decay": between(r, short, long)}
    elif lane == "cymbal":
        shape = {"hz": between(r, 120, 500), "decay": between(r, 0.5, 2.5), "tone": u(),
                 "punch": u()}  # fmt: skip
    else:
        shape |= {"hz": between(r, 60, 320), "decay": between(r, 0.1, 0.7), "punch": u()}
    return oneshot.make(kind, seed=r.randrange(1 << 30), **shape).mean(axis=1)


def band(x: Any, low: float, high: float) -> Any:
    f = np.fft.rfftfreq(len(x), 1 / FS)
    sieve = np.sqrt(1 + (low / np.maximum(f, 1)) ** 4) * np.sqrt(1 + (f / high) ** 4)
    return np.fft.irfft(np.fft.rfft(x) / sieve, len(x))


def struck(r: Rng, lane: str) -> Any:
    """A skin with its modes, wires under it, a stick and a room: what a recorded drum has."""
    n = int(1.2 * FS)
    t = np.arange(n) / FS
    pitches, rings, rattles, sticks = SKINS[lane]
    pitch, fall = between(r, *pitches), 1.5 if lane == "kick" else 0.06
    skin = np.zeros(n)
    for ratio in (1, 1.59, 2.14, 2.3, 2.65, 2.92, 3.16, 3.5):  # the modes of a round skin
        hz = pitch * ratio * r.uniform(0.98, 1.02)
        ring = between(r, *rings) / ratio**0.6
        bend = r.uniform(0, fall) * 0.03 * (1 - np.exp(-t / 0.03))
        level = r.uniform(0.2, 1) / ratio ** (r.uniform(0.3, 1.4) + (lane == "kick"))
        skin += level * np.sin(2 * np.pi * hz * (t + bend) + r.random() * 6) * np.exp(-t / ring)
    wires = band(noise(r, n), between(r, 900, 3500), between(r, 5000, 16000))
    wires *= np.exp(-t / between(r, 0.03, 0.22)) * (1 - np.exp(-t / between(r, 0.0005, 0.006)))
    stick = band(noise(r, n), between(r, *sticks), 16000)
    stick *= np.exp(-t / between(r, 0.0008, 0.004))
    skin, wires, stick = (x / np.abs(x).max() for x in (skin, wires, stick))
    x = skin * between(r, 0.3 if lane == "kick" else 0.15, 1)
    x = x + wires * between(r, *rattles) + stick * r.uniform(0, 0.8)
    x = room(r, x, between(r, 0.08, 0.6), r.uniform(0, 0.5))
    if r.random() < 0.5:
        x = np.tanh(x * r.uniform(1, 4))
    end = int(np.flatnonzero(np.abs(x) > np.abs(x).max() * 1e-3)[-1]) + 1
    return x[:end] * np.minimum(1, np.arange(end, 0, -1) / 200)


def coloured(r: Rng, x: Any) -> Any:
    """Another equalizer, and sometimes another room."""
    size = quick(2 * len(x))
    f = np.fft.rfftfreq(size, 1 / FS)
    db = np.zeros(len(f))
    for _ in range(3):
        octaves = np.log2(np.maximum(f, 1) / between(r, 60, 14000)) / between(r, 0.3, 1.5)
        db += r.uniform(-9, 9) * np.exp(-0.5 * octaves**2)
    if r.random() < 0.3:
        db -= 10 * np.log10(1 + (f / between(r, 5000, 16000)) ** 6)
    x = np.fft.irfft(np.fft.rfft(x, size) * 10 ** (db / 20), size)[: len(x)]
    return room(r, x, r.uniform(0.05, 0.35), r.uniform(0.05, 0.4)) if r.random() < 0.25 else x


def worn(r: Rng, x: Any) -> Any:
    """What a sampler, a tape or a hot desk does to a sound."""
    top = max(1e-9, np.abs(x).max())
    if r.random() < 0.3:
        x = np.tanh(x / top * r.uniform(1, 6)) * top
    if r.random() < 0.2:
        hold, levels = r.choice([1, 2, 2, 3]), 2 ** r.randint(6, 11)
        x = np.repeat(np.round(x[::hold] / top * levels) / levels * top, hold)[: len(x)]
    if r.random() < 0.15:
        x = x + noise(r, len(x)) * top * between(r, 0.001, 0.02)
    return x


def loudest_one(x: Any) -> Any:
    return (x / max(1e-9, np.abs(x).max())).astype("float32")


@cache
def drum(lane: str, number: int) -> Any:
    """Sound `number` of a lane. Two in five kicks, snares and toms are struck ones."""
    r = Rng(f"{lane} {number}")
    if lane in SKINS and number // 5 % 5 < 2:
        x = struck(r, lane)
    else:
        x = made(r, lane)
    if r.random() < 0.2:  # two sounds on one hit, as producers layer them
        other = made(r, lane)
        n = max(len(x), len(other))
        x = np.pad(x, (0, n - len(x))) + r.uniform(0.2, 1) * np.pad(other, (0, n - len(other)))
    return loudest_one(worn(r, coloured(r, x))[: int(1.5 * FS)])


def voice(r: Rng, hz: float, seconds: float, kind: str, bright: float) -> Any:
    t = np.arange(int(seconds * FS)) / FS
    y = np.zeros(len(t))
    for h in range(1, int(min(40, 12000 / hz)) + 1):
        shares = {"square": h % 2 / h, "sine": h == 1, "organ": 0.5 * (h in (1, 2, 3, 4, 6, 8))}
        level = shares.get(kind, 1 / h) * np.exp(-(h - 1) / bright)
        if level > 1e-3:
            wave = np.sin(2 * np.pi * hz * h * t + r.random() * 6)
            y += level * wave * (np.exp(-t * h * 0.8) if kind == "bell" else 1)
    return y


@cache
def backing(number: int) -> Any:
    """Some seconds of music without drums: a bass line, chords, plucks or a pad."""
    r = Rng(f"backing {number}")
    n = int(r.uniform(4, 8) * FS)
    y = np.zeros(n)
    step = 60 / r.uniform(70, 170) / r.choice([1, 2, 4, 0.5])
    kind, bright = r.choice(["saw", "square", "sine", "organ", "bell"]), between(r, 1.5, 30)
    part = r.choice(["bass", "chord", "pluck", "pad"])
    base = r.randrange(28, 45) if part == "bass" else r.randrange(48, 72)
    attack = between(r, 0.05, 0.6) if part == "pad" else between(r, 0.002, 0.02)
    decay = between(r, 0.08, 1.5)
    at = 0
    while at < n:
        length = min(4, step * (4 if part == "pad" else r.choice([1, 1, 2, 4])))
        chord = r.choice([[0, 3, 7], [0, 4, 7], [0, 3, 7, 10], [0, 5, 7]])
        if part in ("bass", "pluck"):
            chord = [r.choice([0, 0, 3, 5, 7, 12])]
        hz = [440 * 2 ** ((base + semi - 69) / 12) for semi in chord]
        x = sum(voice(r, one, length, kind, bright) for one in hz)
        t = np.arange(len(x)) / FS
        x = x * np.minimum(1, t / attack) * np.minimum(1, (length - t) / 0.01)
        x = (x * np.exp(-t / decay) if part in ("bass", "pluck") else x)[: n - at]
        y[at : at + len(x)] += x
        at += int((length if part == "pad" else step * r.choice([1, 1, 2])) * FS)
    if r.random() < 0.3:
        y += noise(r, n) * np.abs(y).max() * 0.02
    return loudest_one(coloured(r, y))


def pattern(r: Rng, four: bool, busy: float) -> dict[str, list[int]]:
    """One bar: a backbeat, hats on some raster, and what chance adds."""
    back = (4, 12) if r.random() < 0.8 else (8,)
    every, hats = r.choice([1, 2, 2, 2, 4]), r.random() < 0.88
    offbeat, rolls = (0.7 if four else 0.15), (0.35 if r.random() < 0.2 else 0.03)
    ride, crash = r.random() < 0.12, r.random() < 0.25

    def kick(i: int) -> bool:
        if four or i == 0:
            return i % 4 == 0
        return r.random() < (0.3 if i % 4 == 0 else 0.14) * busy

    return {
        "kick": [i for i in range(16) if kick(i)],
        "snare": [i for i in range(16) if i in back or r.random() < 0.07 * busy],
        "hat": [
            i
            for i in range(16)
            if hats and ((i % every == 0 and r.random() < 0.95) or r.random() < 0.08 * busy)
        ],
        "open": [
            i for i in range(16) if (i % 4 == 2 and r.random() < offbeat) or r.random() < 0.02
        ],
        "cymbal": list(range(0, 16, 2)) if ride else [0] if crash else [],
        "tom": [i for i in range(16) if r.random() < rolls],
    }


def groove(seed: int, held_out: bool = False) -> tuple[Any, list[tuple[float, int]]]:
    """Some seconds of drums, often with music behind them, and `(second, lane)` of each hit.
    One sound in five is only heard in the grooves that are `held_out`."""
    r = Rng(seed)
    n = int(SECONDS * FS)
    step = 15 / r.uniform(70, 175)
    swing = r.choice([0, 0, 0, 0.15, 0.3])
    busy, four = r.uniform(0.5, 1.6), r.random() < 0.35
    usual, fourth = pattern(r, four, busy), pattern(r, four, busy)

    def pick(count: int) -> int:
        return r.choice([i for i in range(count) if (i % 5 == 0) == held_out])

    kit = {lane: drum(lane, pick(count)) for lane, count in SOUNDS.items()}
    level = {"kick": r.uniform(0.6, 1), "snare": r.uniform(0.45, 0.95),
             "hat": r.uniform(0.12, 0.55), "open": r.uniform(0.15, 0.55),
             "cymbal": r.uniform(0.2, 0.6), "tom": r.uniform(0.4, 0.9)}  # fmt: skip
    y, truth = np.zeros(n), []
    for bar in range(int(SECONDS / (16 * step)) + 1):
        for lane, steps in (fourth if bar % 4 == 3 else usual).items():
            for i in steps:
                late = swing if i % 2 else 0
                at = int(((bar * 16 + i + late) * step + r.gauss(0, 0.004)) * FS)
                if not 0 <= at < n - 2000:
                    continue
                x = kit[lane][: n - at]
                y[at : at + len(x)] += x * r.uniform(0.35, 1) ** 1.2 * level[lane]
                truth.append((at / FS, LANES.index(lane)))
    y /= max(1e-6, np.abs(y).max())
    if behind := r.choice([0, 0, r.uniform(0.1, 0.5), r.uniform(0.3, 1)]):
        music = np.zeros(n)
        for _ in range(r.choice([1, 2, 3])):
            x, at = backing(pick(BACKINGS)), r.randrange(FS)
            while at < n:
                piece = x[: n - at]
                music[at : at + len(piece)] += piece * r.uniform(0.4, 1)
                at += max(len(x), int(8 * step * FS))
        y += music * behind / max(1e-6, np.abs(music).max())
    if r.random() < 0.4:
        y = np.tanh(y * r.uniform(1, 3))
    if r.random() < 0.3:
        y = room(r, y, r.uniform(0.1, 0.5), r.uniform(0.03, 0.25))
    return y / np.abs(y).max(), truth


def examples(seeds: range) -> tuple[Any, Any]:
    """The frames of some grooves as the network sees them, and what is hit in each."""
    rng = np.random.default_rng(seeds.start)
    seen, hit = [], []
    for seed in seeds:
        y, truth = groove(seed)
        x = transcribe.features(y)
        wanted, near = np.zeros((len(x), len(LANES)), "uint8"), np.zeros(len(x), bool)
        for second, lane in truth:
            k = round(second * FS / HOP)
            wanted[max(0, k - 1) : k + 2, lane] = 1
            near[max(0, k - 3) : k + 5] = True
        keep = near | (rng.random(len(x)) < 0.2)  # most of the rest is easy
        seen.append(x[keep].astype("float16"))
        hit.append(wanted[keep])
    return np.concatenate(seen), np.concatenate(hit)


def train(x: Any, wanted: Any, rounds: int) -> dict[str, Any]:
    """Two hidden layers, by Adam with dropout; a hit counts twice as much as none."""
    rng = np.random.default_rng(0)
    mean = x[::7].astype("float32").mean(axis=0)
    spread = x[::7].astype("float32").std(axis=0) + 1e-3
    sizes = (x.shape[1], *HIDDEN, len(LANES))
    net: list[Any] = []
    for a, b in zip(sizes, sizes[1:], strict=False):
        net += [rng.normal(0, np.sqrt(2 / a), (a, b)).astype("float32"), np.zeros(b, "float32")]
    net[4] *= 0.1
    net[5] -= 2
    first, second = ([np.zeros_like(p) for p in net] for _ in range(2))
    size, turn = 512, 0
    turns = rounds * (len(x) // size)
    for no in range(rounds):
        order, loss = rng.permutation(len(x)), 0.0
        for at in range(0, len(x) - size + 1, size):
            take = np.sort(order[at : at + size])
            y = wanted[take].astype("float32")
            turn += 1
            inp = (x[take].astype("float32") - mean) / spread * (rng.random((size, sizes[0])) > 0.1)
            a = inp @ net[0] + net[1]
            drop = (rng.random(a.shape) > 0.2) / 0.8
            a_out = np.maximum(a, 0) * drop
            b = a_out @ net[2] + net[3]
            b_out = np.maximum(b, 0)
            sure = 1 / (1 + np.exp(-(b_out @ net[4] + net[5])))
            right = y * np.log(sure + 1e-7) + (1 - y) * np.log(1 - sure + 1e-7)
            loss -= float(((1 + y) * right).mean())
            d_out = (sure - y) * (1 + y) / size
            d_b = (d_out @ net[4].T) * (b > 0)
            d_a = (d_b @ net[2].T) * (a > 0) * drop
            slopes = []
            for layer_in, d in ((inp, d_a), (a_out, d_b), (b_out, d_out)):
                slopes += [layer_in.T @ d, d.sum(axis=0)]
            rate = 1e-3 * (1 + np.cos(np.pi * turn / turns)) + 1e-5
            for k, slope in enumerate(slopes):
                if k % 2 == 0:
                    slope = slope + 1e-5 * net[k]
                first[k] = 0.9 * first[k] + 0.1 * slope
                second[k] = 0.999 * second[k] + 0.001 * slope**2
                move = first[k] / (1 - 0.9**turn)
                move = move / (np.sqrt(second[k] / (1 - 0.999**turn)) + 1e-8)
                net[k] -= (rate * move).astype("float32")
        print(f"round {no + 1}: loss {loss / (len(x) // size):.4f}", flush=True)
    return dict(zip(NAMES, net, strict=True)) | {"mean": mean, "spread": spread}


@cache
def unheard(seed: int) -> tuple[Any, list[tuple[float, int]]]:
    return groove(seed, held_out=True)


def scores(net: dict[str, Any], seeds: range) -> Any:
    """F1 of each lane, a hit found within 30 ms."""
    transcribe._network = lambda: net  # type: ignore[assignment]
    count = np.zeros((len(LANES), 2))
    for seed in seeds:
        y, truth = unheard(seed)
        found = transcribe.hits(y)
        for lane, name in enumerate(LANES):
            mine = [t for t, heard, _ in found if heard == name]
            open_ = [t for t, played in truth if played == lane]
            count[lane, 1] += len(mine) + len(open_)
            for t in mine:
                near = min(open_, key=lambda other, t=t: abs(other - t), default=9e9)
                if abs(near - t) <= 0.03:
                    open_.remove(near)
                    count[lane, 0] += 2
    return count[:, 0] / np.maximum(1, count[:, 1])


def with_limits(net: dict[str, Any]) -> dict[str, Any]:
    """How sure the network has to be of each drum: what gives the best F1."""
    best, limits = np.zeros(len(LANES)), np.full(len(LANES), 0.5, "float32")
    for limit in np.arange(0.2, 0.9, 0.05):
        now = scores({**net, "least": np.full(len(LANES), limit)}, range(900_000, 900_060))
        limits[now > best] = limit
        best = np.maximum(best, now)
    return {**net, "least": limits}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--out", type=Path, help="where to write the network")
    parser.add_argument("--check", type=Path, help="measure this network instead")
    parser.add_argument("--songs", type=int, default=5100, help="grooves to train on")
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--jobs", type=int, default=3, help="processes that make the grooves")
    args = parser.parse_args()
    if args.check:
        with np.load(args.check) as file:
            net = {name: file[name].astype("float32") for name in file.files}
    elif args.out:
        parts = [range(at, min(at + 60, args.songs)) for at in range(0, args.songs, 60)]
        with ProcessPoolExecutor(args.jobs) as pool:
            made_ = list(pool.map(examples, parts))
        x, wanted = (np.concatenate(column) for column in zip(*made_, strict=True))
        print(f"{len(x)} frames", flush=True)
        net = with_limits(train(x, wanted, args.rounds))
        whole = {k: v.astype("float32" if k in ("mean", "spread", "least") else "float16")
                 for k, v in net.items()}  # fmt: skip
        np.savez(args.out, **whole)
    else:
        parser.error("say --out or --check")
    for lane, f1 in zip(LANES, scores(net, range(800_000, 800_100)), strict=True):
        print(f"{lane:7} F1 {f1:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
