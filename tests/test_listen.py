"""Listening to the output device while FL plays, with the recording itself faked."""

import json

import pytest
from mcp import Client

from fl_mcp import listen, server

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
sf = pytest.importorskip("soundfile")

pytestmark = pytest.mark.anyio


def tone(seconds, level=0.25, hz=220.0, side=0.0):
    t = np.arange(int(seconds * listen.RATE)) / listen.RATE
    mid = level * np.sin(2 * np.pi * hz * t)
    wide = side * level * np.sin(2 * np.pi * hz * 3 * t)
    return np.stack([mid + wide, mid - wide], axis=1).astype("float32")


@pytest.fixture
def ears(fl, tmp_path, monkeypatch):
    """Tools wired to the FL fake, with a recorder that returns a tone and notes the transport."""
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setattr(listen, "missing", lambda: None)
    fl.heard = []

    def record(seconds, device=None):
        fl.heard.append((seconds, fl.fake.playing))
        return tone(seconds, side=0.3), listen.RATE, "Speakers"

    monkeypatch.setattr(listen, "capture", record)
    monkeypatch.setattr(listen.hear, "__kwdefaults__", {"record": record, "sleep": lambda s: None})
    return fl


async def call(tool, **args):
    async with Client(server.mcp) as client:
        result = await client.call_tool(tool, args)
    text = result.content[0].text
    return text if result.is_error else json.loads(text)


async def test_listen_plays_records_measures_and_stops(ears):
    out = await call("fl_mix", action="listen", seconds=2, bar=5)
    assert ears.heard == [(2.0, True)] and ears.fake.playing is False
    assert out["heard_s"] == 2.0 and out["device"] == "Speakers"
    assert -20 < out["lufs_i"] < -8 and out["peak_db"] == pytest.approx(-9.76, abs=0.5)
    assert set(out["bands_db"]) == {"sub", "bass", "low_mid", "mid", "high_mid", "high", "air"}
    assert 0 < out["stereo"]["corr"] < 1
    assert "render" in out["note"]
    data, rate = sf.read(out["file"])
    assert rate == listen.RATE and data.shape == (2 * listen.RATE, 2)


async def test_listen_leaves_a_playing_project_playing(ears):
    ears.call({"o": "tr", "a": "play"})
    await call("fl_mix", action="listen", seconds=1)
    assert ears.heard == [(1.0, True)] and ears.fake.playing is True


async def test_silence_is_reported_with_the_likely_reasons(ears, monkeypatch):
    quiet = {"record": lambda s: (np.zeros((int(s * listen.RATE), 2), "float32"), 48000, "Out")}
    monkeypatch.setattr(listen.hear, "__kwdefaults__", {**quiet, "sleep": lambda s: None})
    out = await call("fl_mix", action="listen", seconds=1)
    assert out["silent"] is True and "ASIO" in out["why"]
    assert "file" not in out and "lufs_i" not in out


async def test_listen_works_in_read_only_and_draft_mode(ears, monkeypatch):
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "lufs_i" in await call("fl_mix", action="listen", seconds=1)


async def test_listen_says_what_is_missing_before_it_plays(ears, monkeypatch):
    monkeypatch.setattr(listen, "missing", lambda: "listening needs the soundcard package")
    out = await call("fl_mix", action="listen", seconds=1)
    assert "soundcard" in out and ears.heard == [] and ears.fake.playing is False


def test_what_is_missing_names_the_extra_or_the_platform(monkeypatch):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "soundcard" else real(name)
    )
    assert "fl-mcp[listen]" in listen.missing()
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: object())
    monkeypatch.setattr(listen.sys, "platform", "darwin")
    monkeypatch.delenv(listen.DEVICE_ENV, raising=False)
    assert "BlackHole" in listen.missing()
    monkeypatch.setenv(listen.DEVICE_ENV, "BlackHole 2ch")
    assert listen.missing() is None


def test_a_recording_that_fails_stops_playback(fl, monkeypatch):
    monkeypatch.setattr(listen, "missing", lambda: None)

    def broken(seconds):
        raise listen.ListenError("could not record 'Speakers': Error 0x88890004")

    with pytest.raises(listen.ListenError, match="could not record"):
        listen.hear(fl.bridge.call, 1.0, record=broken, sleep=lambda s: None)
    assert fl.fake.playing is False
