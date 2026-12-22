"""What the output device and FL's mixer tracks play right now, for the Studio.

`Meter` does the arithmetic, a tenth of a second at a time, with the same BS.1770 filters and
gates as `audio.loudness`. `Feed` runs it on the output device for as long as somebody reads it.
Only the numbers leave this module: no sound is kept. `Tracks` reads the levels FL shows on its
mixer.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Any

from fl_mcp import audio, listen, mixing
from fl_mcp.bridge import FLError

STEP_S = 0.1
LEASE_S = 3.0  # the device is let go this long after the last read
SMOOTH_S = 0.3  # time constant of the spectrum
# third-octave bands from 20 Hz to 20 kHz: centres a tenth of a decade apart (IEC 61260)
CENTRES = tuple(1000 * 10 ** (n / 10) for n in range(-17, 14))
SLOWER = 4  # the bands up to 4 kHz are filtered at a quarter of the rate, for a third of the work
_SLOW_BANDS = 24
_LAP = 32  # samples of the last step kept, so a peak across the border is seen
_BINS_PER_LU = 10
_LOOK_S = 2.0  # how often a feed looks whether the device or the tracks are others now
TRACKS_S = 0.12  # FL's meters are read this often, or less where a request takes long
TRACKS_MAX = 24  # the strips the Studio draws
_ANSWER_S = 0.5  # a level that takes longer is not worth holding the port for


@lru_cache(maxsize=2)
def _filters(fs: int) -> tuple[Any, list[Any], Any]:
    """What keeps the slower rate free of aliases, the bands, and the peak's interpolator."""
    _, signal, _ = audio._libs()
    edge = 10 ** (1 / 20)
    guard = signal.ellip(8, 0.05, 80, 4600, fs=fs, output="sos")
    bands = [
        signal.butter(
            3,
            (f / edge, f * edge),
            "bandpass",
            fs=fs / SLOWER if i < _SLOW_BANDS else fs,
            output="sos",
        )
        for i, f in enumerate(CENTRES)
    ]
    return guard, bands, signal.firwin(81, 0.25, window=("kaiser", 5.0))


class Meter:
    """Loudness, true peak, correlation and third-octave levels of a stereo signal so far."""

    def __init__(self, fs: int = listen.RATE) -> None:
        np, signal, _ = audio._libs()
        self._np, self._signal = np, signal
        self.size = round(STEP_S * fs)
        self.steps = 0
        self._weighting = [(b, a, np.zeros((2, 2))) for b, a in audio.k_filters(fs)]
        # -200 dB under everything the filters get: on plain zeros their states decay into
        # denormal numbers, and a step then takes ten times as long
        self._hiss = np.random.default_rng(0).normal(0.0, 1e-10, (self.size, 2))
        guard, bands, self._between = _filters(fs)
        self._guard = (guard, np.zeros((len(guard), 2, 2)))
        self._bank = [(sos, np.zeros((len(sos), 2, 2))) for sos in bands]
        self._bands = np.zeros(len(CENTRES))
        self._keep = math.exp(-STEP_S / SMOOTH_S)
        self._energy: deque[float] = deque(maxlen=30)  # 3 s, the short-term window
        self._products: deque[tuple[float, float, float]] = deque(maxlen=4)
        self._lap = np.zeros((_LAP, 2))
        self._top = 0.0
        # the gate needs every 0.4 s window since the start: how many fell in each tenth of a
        # LU from -70 up, and their energy
        self._count = np.zeros(80 * _BINS_PER_LU)
        self._sum = np.zeros(80 * _BINS_PER_LU)

    def step(self, x: Any) -> None:
        """Take in the next `size` frames."""
        np, signal = self._np, self._signal
        x = np.asarray(x, dtype="float64")
        self.steps += 1
        y = hissed = x + self._hiss
        for i, (b, a, state) in enumerate(self._weighting):
            y, state = signal.lfilter(b, a, y, axis=0, zi=state)
            self._weighting[i] = (b, a, state)
        self._energy.append(float((y * y).mean(axis=0).sum()))
        if len(self._energy) >= 4:
            window = sum(list(self._energy)[-4:]) / 4
            place = int((audio._lufs(window) + 70) * _BINS_PER_LU)
            if place >= 0 and audio._lufs(window) > -70:
                place = min(place, len(self._count) - 1)
                self._count[place] += 1
                self._sum[place] += window

        left, right = x[:, 0], x[:, 1]
        self._products.append((float(left @ left), float(right @ right), float(left @ right)))
        joined = np.concatenate([self._lap, x])
        fine = signal.resample_poly(joined, 4, 1, axis=0, window=self._between)
        # the ends of a piece are not exact; each border lies inside the next step's piece
        self._top = max(self._top, float(np.abs(fine[2 * _LAP : -2 * _LAP]).max()))
        self._lap = x[-_LAP:]

        guard, state = self._guard
        slow, state = signal.sosfilt(guard, hissed, axis=0, zi=state)
        self._guard, slow = (guard, state), slow[::SLOWER]
        power = np.empty(len(CENTRES))
        for i, (sos, state) in enumerate(self._bank):
            out, state = signal.sosfilt(sos, slow if i < _SLOW_BANDS else hissed, axis=0, zi=state)
            self._bank[i] = (sos, state)
            power[i] = (out * out).mean()
        keep = self._keep if self.steps > 1 else 0.0
        self._bands = keep * self._bands + (1 - keep) * power

    def _integrated(self) -> float | None:
        if not self._count.any():
            return None
        gate = audio._lufs(float(self._sum.sum() / self._count.sum())) - 10
        first = max(0, math.ceil((gate + 70) * _BINS_PER_LU))
        return audio._lufs(float(self._sum[first:].sum() / self._count[first:].sum()))

    def reading(self) -> dict[str, Any]:
        """Levels now: LUFS over 0.4 s, 3 s and since the start (None where there is none yet),
        the highest true peak since the start, and each band in dB, where 0 is a full-scale
        sine on both channels."""
        e = list(self._energy)

        def lufs(n: int) -> float | None:
            return round(audio._lufs(sum(e[-n:]) / n), 1) if len(e) >= n else None

        ll, rr, lr = (sum(col) for col in zip(*self._products, strict=True))
        both = math.sqrt(ll * rr)
        whole = self._integrated()
        return {
            "t": round(self.steps * STEP_S, 1),
            "m": lufs(4),
            "s": lufs(30),
            "i": None if whole is None else round(whole, 1),
            "tp": audio._db(self._top),
            "corr": round(lr / both, 2) if both > 1e-6 else None,
            "bands": [round(10 * math.log10(max(2 * p, 1e-12)), 1) for p in self._bands.tolist()],
        }


class Shared:
    """Readings that one thread takes for everyone who asks, for as long as somebody does."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._until = 0.0
        self._fresh = False
        self._last: dict[str, Any] = {}
        self.n = 0  # readings so far

    def missing(self) -> str | None:
        """Why there can be no readings on this machine."""
        return None

    def _hear(self) -> bool:
        """Take readings while they are `_wanted`; True to be called again."""
        raise NotImplementedError

    def read(
        self, after: int, *, wait: float = 1.0, fresh: bool = False
    ) -> tuple[int, dict[str, Any]]:
        """The newest reading and its number, once there is one past `after` or `wait` is over.

        The first read starts the thread, and it goes on while reads keep coming. `fresh` starts
        what is added up over time again."""
        with self._cond:
            self._until = time.monotonic() + LEASE_S
            self._fresh = self._fresh or fresh
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="fl-mcp-live", daemon=True)
                self._thread.start()
            self._cond.wait_for(lambda: self.n > after, wait)
            return self.n, self._last

    def _put(self, reading: dict[str, Any]) -> None:
        with self._cond:
            self.n += 1
            self._last = reading
            self._cond.notify_all()

    def _wanted(self) -> bool:
        with self._cond:
            if time.monotonic() < self._until:
                return True
            self._thread = None  # under the lock: a read after this starts another thread
            return False

    def _rest(self, seconds: float) -> bool:
        """Wait; False as soon as nobody reads any more, and then the thread has to end."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if not self._wanted():
                return False
            time.sleep(min(left, 0.25))
        return True

    def _run(self) -> None:
        try:
            while self._hear():
                pass
        except Exception as exc:  # the reader is in another thread and has to hear of it
            with self._cond:
                if self._thread is not threading.current_thread():
                    return  # nobody was reading any more, or somebody reads the next thread
                self._thread = None
            self._put({"error": str(exc) or type(exc).__name__})


class Feed(Shared):
    """The output device's meter. A fresh start forgets the loudness and the highest peak."""

    def __init__(
        self,
        output: Callable[[], Any] = listen.output,
        playing_on: Callable[[], str | None] = listen.default_output,
    ) -> None:
        super().__init__()
        self._output = output
        self._playing_on = playing_on

    def missing(self) -> str | None:
        return listen.missing()

    def _hear(self) -> bool:
        """Measure one device; True when the system has moved on to another one."""
        meter = Meter()  # first: SciPy takes a while to load, and the device would not wait
        on = None
        try:
            with self._output() as (recorder, device):
                on, looked = self._playing_on(), time.monotonic()
                while self._wanted():
                    if self._fresh:
                        self._fresh, meter = False, Meter()
                    meter.step(recorder.record(numframes=meter.size))
                    self._put({"device": device, **meter.reading()})
                    if time.monotonic() - looked > _LOOK_S:
                        if self._playing_on() != on:
                            return True
                        looked = time.monotonic()
        except Exception:
            if not self._unplugged(on):
                raise
            return True
        return False

    def _unplugged(self, device: str | None) -> bool:
        """Whether the system plays on another device now, or does within a second."""
        for _ in range(5 if device else 0):
            if self._playing_on() not in (None, device):
                return self._wanted()
            time.sleep(0.2)
        return False


FEED = Feed()


class Tracks(Shared):
    """The left and right peak of the mixer tracks the Studio shows, from FL's own meters."""

    def __init__(self, bridge: Callable[[], Any], shown: Callable[[], list[int]] | None = None):
        """`bridge` gives a context manager around the bridge to ask."""
        super().__init__()
        self._bridge = bridge
        self._shown = shown or _tracks_shown

    def _hear(self) -> bool:
        tracks, looked, failed = [0], -math.inf, 0
        with self._bridge() as bridge:
            while self._wanted():
                began = time.monotonic()
                if began - looked > _LOOK_S:
                    tracks, looked = self._shown(), began
                try:
                    got = bridge.call({"o": "peaks", "t": tracks, "lr": 1}, _ANSWER_S, quiet=True)
                    failed = 0
                    self._put({"rows": _levels(tracks, got)})
                except FLError:
                    failed += 1
                    if failed == 3:
                        raise
                    self._put({"rows": [[t, None, None] for t in tracks]})
                took = time.monotonic() - began
                # what the assistant asks for goes through the same port: leave it most of the time
                if not self._rest(max(TRACKS_S - took, 3 * took)):
                    break
        return False


def _tracks_shown() -> list[int]:
    from fl_mcp import telemetry

    mixer = telemetry.read_snapshot().get("mixer") or {}
    return [int(row[0]) for row in mixer.get("rows", [])[:TRACKS_MAX]] or [0]


def _levels(tracks: list[int], got: dict[str, Any]) -> list[list[Any]]:
    """[track, left, right] in dBFS, None for silence."""
    rows: list[list[Any]] = []
    if "lr" not in got:
        raise FLError(
            "the controller script in FL Studio is an older one: run `fl-mcp install`, then "
            "restart FL Studio"
        )
    for track, sides in zip(tracks, got["lr"], strict=True):
        peaks = [mixing.amplitude(v) for v in sides]
        if track == 0 and got.get("m") and max(peaks) > 0:
            # the master's linear peak is exact where the meter reads a short hit low
            peaks = [p * float(got["m"]) / max(peaks) for p in peaks]
        rows.append([track, *(mixing.to_db(p) if p > 1e-4 else None for p in peaks)])
    return rows


def stream(feed: Shared | None = None, *, fresh: bool = False) -> Iterator[str]:
    """The readings as server-sent events; an `error` is the last one."""
    feed = feed or FEED
    why = feed.missing()
    if why:
        yield _event({"error": why})
        return
    n = feed.n
    while True:
        seen, reading = feed.read(n, fresh=fresh)
        fresh = False
        if seen == n:
            yield ": waiting\n\n"  # a write is how a closed page is noticed
            continue
        n = seen
        yield _event(reading)
        if "error" in reading:
            return


def _event(data: dict[str, Any]) -> str:
    return f"data: {json.dumps(data, separators=(',', ':'))}\n\n"
