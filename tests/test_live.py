"""The live meter: its numbers against the whole-file measurement, and who keeps the device open."""

import contextlib
import json
import math
import threading
import time
import urllib.request

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
pytest.importorskip("soundfile")

from fl_mcp import (  # noqa: E402
    audio,
    dashboard,
    listen,
    live,
    mixing,
    server,
    service_daemon,
    telemetry,
)
from fl_mcp.bridge import FLError  # noqa: E402

FS = listen.RATE


def fed(x):
    m = live.Meter()
    for k in range(0, len(x) - m.size + 1, m.size):
        m.step(x[k : k + m.size])
    return m.reading()


def sine(freq, seconds, amp=0.5, phase=0.0):
    t = np.arange(int(seconds * FS)) / FS
    return amp * np.sin(2 * np.pi * freq * t + phase)


def test_the_meter_agrees_with_the_measurement_of_the_whole_file():
    rng = np.random.default_rng(3)
    loud = rng.normal(0, 0.15, (6 * FS, 2))
    quiet = rng.normal(0, 0.002, (6 * FS, 2))  # under the relative gate
    x = np.concatenate([loud, quiet, 0.5 * loud])
    whole, got = audio.loudness(x, FS), fed(x)
    assert got["t"] == 18.0
    assert got["i"] == pytest.approx(whole["lufs_i"], abs=0.11)
    assert got["m"] == pytest.approx(audio.loudness(x[-FS:], FS)["lufs_m_max"], abs=0.5)
    # a sample is a sine's peak only by luck; between the samples it reaches 0.5
    between = np.stack([sine(FS / 4, 1, phase=np.pi / 4)] * 2, axis=1)
    assert np.abs(between).max() < 0.36
    assert fed(between)["tp"] == pytest.approx(-6.0, abs=0.35)


def test_a_reference_sine_reads_its_level_and_its_band():
    x = np.stack([sine(1000, 4, amp=1.0)] * 2, axis=1)
    got = fed(x)
    assert got["m"] == got["s"] == got["i"] == pytest.approx(0.0, abs=0.1)  # EBU Tech 3341
    at = [round(f) for f in live.CENTRES].index(1000)
    assert got["bands"][at] == pytest.approx(0.0, abs=0.2)
    assert got["bands"][at + 3] < -40 and got["bands"][at - 3] < -40
    low = fed(np.stack([sine(50, 4)] * 2, axis=1))["bands"]
    assert live.CENTRES[low.index(max(low))] == pytest.approx(50.1, abs=0.1)
    assert len(got["bands"]) == 31


def test_silence_after_sound_costs_no_more_than_sound():
    meter = live.Meter()
    noise = np.random.default_rng(1).normal(0, 0.1, (meter.size, 2))
    silence = np.zeros((meter.size, 2))

    def cost(x, n=20):
        begin = time.thread_time()
        for _ in range(n):
            meter.step(x)
        return time.thread_time() - begin

    cost(noise, 3)
    loud = cost(noise)
    cost(silence, 10)
    assert cost(silence) < 4 * max(loud, 0.05)  # it was ten times as much
    got = meter.reading()
    assert got["m"] == -120.0 and got["corr"] is None and max(got["bands"]) < -60


@pytest.mark.parametrize("freq", [31.62, 3981.07, 5011.87, 10000.0])
def test_bands_on_both_sides_of_the_slower_rate_read_the_same_level(freq):
    bands = fed(np.stack([sine(freq, 3, amp=1.0)] * 2, axis=1))["bands"]
    at = min(range(31), key=lambda i: abs(live.CENTRES[i] - freq))
    assert bands[at] == pytest.approx(0.0, abs=0.3)
    # nothing folds back into the bands below
    assert max([b for i, b in enumerate(bands) if abs(i - at) > 3], default=-99) < -40


def test_correlation_and_what_is_not_there_yet():
    a, b = sine(300, 0.5), sine(300, 0.5, phase=np.pi)
    assert fed(np.stack([a, a], axis=1))["corr"] == 1.0
    assert fed(np.stack([a, b], axis=1))["corr"] == -1.0
    short = fed(np.stack([a, a], axis=1)[: live.Meter().size * 2])
    assert short["m"] is short["s"] is short["i"] is None
    silent = fed(np.zeros((4 * FS, 2)))
    assert silent["corr"] is silent["i"] is None and silent["m"] == audio.FLOOR_DB
    json.dumps(silent, allow_nan=False)


class Device:
    """An output device that plays a sine faster than real time."""

    def __init__(self, fail_after=None):
        self.opened, self.closed, self.fail_after = 0, threading.Event(), fail_after

    @contextlib.contextmanager
    def __call__(self):
        self.opened += 1
        self.closed.clear()
        try:
            yield self, "Test Speakers"
        finally:
            self.closed.set()

    def record(self, numframes):
        time.sleep(0.005)
        if self.fail_after is not None:
            self.fail_after -= 1
            if self.fail_after < 0:
                raise listen.ListenError("the device was unplugged")
        return np.stack([sine(440, numframes / FS)] * 2, axis=1)


def feed_on(dev):
    return live.Feed(dev, playing_on=lambda: "speakers")


def test_the_device_is_open_only_while_somebody_reads(monkeypatch):
    monkeypatch.setattr(live, "LEASE_S", 0.3)
    dev = Device()
    feed = feed_on(dev)
    assert dev.opened == 0
    n, first = feed.read(0, wait=20)
    assert n >= 1 and first["device"] == "Test Speakers"
    n2, later = feed.read(n, wait=20)
    assert n2 > n and later["t"] > first["t"]
    feed.read(n2, wait=20)
    assert dev.opened == 1  # a second reader shares it
    assert dev.closed.wait(20)
    n3, again = feed.read(feed.n, wait=20)
    assert dev.opened == 2 and n3 > n2


def test_a_device_that_fails_as_it_closes_leaves_the_next_reader_alone(monkeypatch):
    monkeypatch.setattr(live, "LEASE_S", 0.2)
    closing, go_on = threading.Event(), threading.Event()

    class Slow(Device):
        @contextlib.contextmanager
        def __call__(self):
            self.opened += 1
            first = self.opened == 1
            yield self, "Test Speakers"
            if first:
                closing.set()
                go_on.wait(20)
                raise RuntimeError("could not close")

    dev = Slow()
    feed = feed_on(dev)
    feed.read(0, wait=20)
    assert closing.wait(20)
    monkeypatch.setattr(live, "LEASE_S", 20)
    seen = [feed.read(feed.n, wait=20)[1]]  # opens it a second time while the first one closes
    go_on.set()
    for _ in range(30):
        seen.append(feed.read(feed.n, wait=20)[1])
    feed._until = 0
    assert dev.opened == 2 and not any("error" in r for r in seen)
    assert [r["t"] for r in seen] == sorted(r["t"] for r in seen)


def test_the_feed_follows_the_system_to_another_device(monkeypatch):
    monkeypatch.setattr(live, "_LOOK_S", 0.05)
    dev, on = Device(), ["speakers"]
    feed = live.Feed(dev, playing_on=lambda: on[0])
    feed.read(0, wait=20)
    on[0] = "headphones"
    end = time.monotonic() + 30
    while dev.opened < 2 and time.monotonic() < end:
        feed.read(feed.n, wait=20)
    assert dev.opened == 2


def test_an_unplugged_device_hands_over_to_the_one_the_system_turns_to():
    dev = Device(fail_after=2)

    def playing_on():
        if dev.fail_after is not None and dev.fail_after >= 0:
            return "speakers"
        dev.fail_after = None  # the headphones work
        return "headphones"

    feed = live.Feed(dev, playing_on=playing_on)
    n, readings = 0, []
    while len(readings) < 6:
        n, reading = feed.read(n, wait=20)
        readings.append(reading)
    assert dev.opened == 2 and not any("error" in r for r in readings)


def test_a_fresh_start_forgets_the_loudness_so_far():
    feed = feed_on(Device())
    n = 0
    while feed.read(n, wait=20)[1]["t"] < 2:
        n = feed.n
    feed.read(feed.n, wait=20, fresh=True)
    end = time.monotonic() + 20
    while (got := feed.read(feed.n, wait=20)[1])["t"] >= 2 and time.monotonic() < end:
        pass
    assert got["t"] < 2


def test_the_stream_ends_with_what_went_wrong(monkeypatch):
    monkeypatch.setattr(listen, "missing", lambda: None)
    events = list(live.stream(feed_on(Device(fail_after=3))))
    got = [json.loads(e.removeprefix("data: ")) for e in events if e.startswith("data: ")]
    assert got[-1] == {"error": "the device was unplugged"}
    assert all(e.endswith("\n\n") for e in events)
    monkeypatch.setattr(listen, "missing", lambda: "listening needs the soundcard package")
    dev = Device()
    assert list(live.stream(feed_on(dev))) == [
        'data: {"error":"listening needs the soundcard package"}\n\n'
    ]
    assert dev.opened == 0


def test_track_levels_come_from_fls_meters(fl, monkeypatch):
    monkeypatch.setattr(live, "LEASE_S", 0.3)
    logged = []
    monkeypatch.setattr(telemetry, "record_midi", lambda **kw: logged.append(kw["op"]))
    telemetry.update_snapshot(mixer={"rows": [[0, "Master"], [1, "Kick"], [4, "Pad"]]})
    levels = {0: 0.25, 1: 0.5, 4: 0.0}
    fl.fake.peaks = levels
    tracks = live.Tracks(lambda: contextlib.nullcontext(fl.bridge))
    n, first = tracks.read(0, wait=20)
    assert first == {"rows": [[0, -12.0, -12.0], [1, -6.0, -6.0], [4, None, None]]}
    levels[4] = 1.0
    end = time.monotonic() + 20
    while tracks.read(n, wait=1)[1]["rows"][2][1] != 0.0 and time.monotonic() < end:
        n = tracks.n
    assert tracks._last["rows"][2] == [4, 0.0, 0.0]
    assert "peaks" not in logged  # eight lines a second would push everything else out


def test_a_slow_fl_is_left_alone_for_three_times_as_long(monkeypatch):
    clock, rests = [100.0], []

    class Clock:
        monotonic = staticmethod(lambda: clock[0])

        @staticmethod
        def sleep(seconds):
            rests[-1] += seconds
            clock[0] += seconds

    class Bridge:
        def call(self, req, timeout, *, quiet):
            rests.append(0.0)
            clock[0] += took[len(rests) - 1]
            return {"lr": [[0.0, 0.0]]}

    took = [0.015, 0.8, 2.0, 0.015]
    monkeypatch.setattr(live, "time", Clock)
    tracks = live.Tracks(lambda: contextlib.nullcontext(Bridge()), lambda: [0])
    monkeypatch.setattr(tracks, "_wanted", lambda: len(rests) < 4)
    assert tracks._hear() is False
    assert rests[:3] == pytest.approx([live.TRACKS_S - 0.015, 2.4, 6.0])


def test_the_masters_sides_are_scaled_to_its_exact_peak():
    # the meter reads this hit 6 dB low, twice as strong on the left
    k = mixing.METER_K
    left, right = (math.log1p(a * math.expm1(k)) / k for a in (0.25, 0.125))
    rows = live._levels([0, 1], {"lr": [[left, right], [left, right]], "m": 0.5})
    assert rows == [[0, -6.0, -12.0], [1, -12.0, -18.1]]


def test_track_levels_stop_with_a_reason_after_three_failures(monkeypatch):
    monkeypatch.setattr(live, "TRACKS_S", 0.01)
    asked = []

    class Bridge:
        def call(self, req, timeout, *, quiet):
            asked.append(req)
            if len(asked) in (1, 3, 4, 5):
                raise FLError("FL Studio does not answer")
            return {"lr": [[0.0, 0.0]]}

    events = list(live.stream(live.Tracks(lambda: contextlib.nullcontext(Bridge()), lambda: [3])))
    got = [json.loads(e[6:]) for e in events if e.startswith("data: ")]
    assert all(
        g == {"rows": [[3, None, None]]} for g in got[:-1]
    )  # the bars fall, they do not stay
    assert got[-1] == {"error": "FL Studio does not answer"} and len(asked) == 5
    with pytest.raises(FLError, match="fl-mcp install"):
        live._levels([3], {"p": [0.1]})  # a script that does not know the two sides


@pytest.fixture
def played(monkeypatch):
    dev = Device()
    monkeypatch.setattr(listen, "missing", lambda: None)
    monkeypatch.setattr(live, "LEASE_S", 0.3)
    monkeypatch.setattr(live, "FEED", feed_on(dev))
    return dev


def read_some(url, count=3):
    with urllib.request.urlopen(url, timeout=60) as r:
        assert r.headers["Content-Type"].startswith("text/event-stream")
        got = []
        while len(got) < count:
            line = r.readline().decode()
            if line.startswith("data: "):
                got.append(json.loads(line[6:]))
        return got


def test_both_servers_stream_and_let_the_device_go(played, fl, monkeypatch):
    import uvicorn

    fl.fake.peak_fn = lambda i: 0.5
    monkeypatch.setattr(server, "bridge", fl.bridge)
    handler = dashboard.make_handler(lambda: fl.bridge)
    small = dashboard.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=small.serve_forever, daemon=True).start()
    big = uvicorn.Server(
        uvicorn.Config(
            service_daemon.create_asgi_app(poll=False),
            port=0,
            log_level="warning",
            timeout_graceful_shutdown=service_daemon.STOP_S,
        )
    )
    thread = threading.Thread(target=big.run, daemon=True)
    thread.start()
    try:
        end = time.monotonic() + 60
        while not big.started and time.monotonic() < end:
            time.sleep(0.05)
        ports = [small.server_address[1], big.servers[0].sockets[0].getsockname()[1]]
        for port in ports:
            got = read_some(f"http://127.0.0.1:{port}/api/live?fresh")
            assert [g["device"] for g in got] == ["Test Speakers"] * 3
            assert got[0]["t"] < got[-1]["t"]
            assert played.closed.wait(30)  # the page is gone, so the device is let go
            got = read_some(f"http://127.0.0.1:{port}/api/meters")
            assert got[0] == {"rows": [[0, -6.0, -6.0]]}
        # an open live view does not keep the server from stopping
        held = urllib.request.urlopen(f"http://127.0.0.1:{ports[1]}/api/live", timeout=60)
        held.readline()
        big.should_exit = True
        thread.join(30)
        assert not thread.is_alive()
        held.close()
    finally:
        big.should_exit = True
        small.shutdown()
        small.server_close()
