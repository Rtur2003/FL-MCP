"""The sound of one program: the recorder around Windows' process loopback, and when it is used."""

import sys

import pytest

from fl_mcp import listen, tap

np = pytest.importorskip("numpy")


class Pieces(tap.Tap):
    """A tap that gets its packets from a list of (time, frames)."""

    def __init__(self, packets):
        super().__init__(1)
        self.packets, self.now = list(packets), 0.0

    def _packet(self, np):
        if self.packets and self.packets[0][0] <= self.now:
            _, n = self.packets.pop(0)
            return np.ones((n, 2), "float32")
        return None

    def take(self, n):
        def sleep(seconds):
            self.now += seconds

        return self.record(n, clock=lambda: self.now, sleep=sleep)


def test_packets_are_cut_to_the_length_that_was_asked_for():
    tapped = Pieces([(0.01 * k, 480) for k in range(1, 100)])
    first, second = tapped.take(1000), tapped.take(1000)
    assert first.shape == second.shape == (1000, 2) and first.all() and second.all()


def test_a_program_that_plays_nothing_is_silence_and_not_a_wait_for_ever():
    tapped = Pieces([(0.01, 480)])
    x = tapped.take(48000)
    assert x.shape == (48000, 2) and x[:480].all() and not x[480:].any()
    assert 1.0 <= tapped.now < 1.6


class FakeTap:
    opened = []

    def __init__(self, pid):
        self.pid = pid

    def __enter__(self):
        self.opened.append(self.pid)
        return self

    def __exit__(self, *_):
        self.opened.append(-self.pid)

    def record(self, numframes):
        return np.zeros((numframes, 2), "float32")


@pytest.fixture
def studio(monkeypatch):
    monkeypatch.delenv(listen.DEVICE_ENV, raising=False)
    monkeypatch.setattr(tap, "program", lambda: 77)
    monkeypatch.setattr(tap, "Tap", FakeTap)
    monkeypatch.setattr(FakeTap, "opened", [])
    return monkeypatch


def test_the_open_studio_is_heard_alone(studio):
    x, rate, name = listen.capture(0.5)
    assert name == listen.ALONE and x.shape == (rate // 2, 2) and FakeTap.opened == [77, -77]
    assert listen.default_output() == "process 77" and listen.missing() is None


def test_a_named_device_is_heard_whole(studio):
    studio.setenv(listen.DEVICE_ENV, "Speakers")
    assert listen._alone() is None


def test_when_windows_refuses_the_device_is_used(studio):
    def refuse(self):
        raise tap.TapError("0x80070005")

    studio.setattr(FakeTap, "__enter__", refuse)

    def device():
        raise listen.ListenError("the device was asked")

    studio.setattr(listen, "_soundcard", device)
    with pytest.raises(listen.ListenError, match="the device was asked"):
        listen.capture(0.1)


def test_a_tap_that_breaks_while_it_records_says_so(studio):
    def broken(self, numframes):
        raise tap.TapError("0x88890004")

    studio.setattr(FakeTap, "record", broken)
    with pytest.raises(listen.ListenError, match="could not record FL Studio"):
        listen.capture(0.1)
    assert FakeTap.opened == [77, -77]


@pytest.mark.skipif(not tap.available(), reason="needs Windows 10 version 2004")
def test_windows_gives_a_recorder_for_this_process():
    import os

    try:
        with tap.Tap(os.getpid()) as recorder:
            x = recorder.record(4800)
    except tap.TapError as exc:
        pytest.skip(f"no audio service here: {exc}")
    assert x.shape == (4800, 2) and x.dtype == "float32" and not x.any()


@pytest.mark.skipif(sys.platform == "win32", reason="for the other systems")
def test_other_systems_have_none():
    assert not tap.available() and tap.program() is None
