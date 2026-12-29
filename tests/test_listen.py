"""Listening to the output device while FL plays, with the recording itself faked."""

import contextlib
import json
import math
import time

import pytest
from mcp import Client

from fl_mcp import draft, listen, server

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


@pytest.fixture
def watched(fl, monkeypatch):
    """FL's master read every 10 ms for the eight seconds before a capture ended, at the level
    the fake has then. The real reader cannot do that for a recording that returns at once."""

    @contextlib.contextmanager
    def steady(call):
        reads = []
        try:
            yield reads
        finally:
            now, level = time.monotonic(), fl.fake.mixer_getLastPeakVol(0)
            reads[:] = [(now - i / 100 - 0.002, now - i / 100, level) for i in range(800, -1, -1)]

    monkeypatch.setattr(listen, "master_peak", steady)


def timeline(seconds, hits, gain=0.3, lag=0.12, lead=1.0, end=500.0):
    """A capture that ended at `end` and FL's readings of its master around it. `hits` are
    (seconds after the capture began, linear peak) in FL; the device plays each `lag` later
    and `gain` quieter. FL shows the peak of the 85 ms before for 85 ms; it is read every 10."""
    x = np.zeros((int(seconds * listen.RATE), 2), "float32")
    for at, peak in hits:
        i = int((at + lag) * listen.RATE)
        if 0 <= i < len(x) - 96:
            x[i : i + 96] = peak * gain
    start, reads = end - seconds, []
    for k in range(int((seconds + lead) * 100) + 1):
        t = start - lead + k / 100
        shown = start + math.floor((t - start) / 0.085) * 0.085  # when FL last changed the value
        level = max((p for at, p in hits if shown - 0.085 < start + at <= shown), default=0.0)
        reads.append((t - 0.002, t, level))
    return x, reads, end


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
    assert out["silent"] is True and "master was silent too" in out["why"]
    assert "file" not in out and "lufs_i" not in out
    ears.fake.peaks[0] = 0.4  # FL makes sound; the device hears none of it
    out = await call("fl_mix", action="listen", seconds=1)
    assert out["silent"] is True and "ASIO" in out["why"] and "at zero" in out["why"]
    assert "master peaked at -8.0 dBFS, but nothing reached the output device 'Out'" in out["why"]


async def test_levels_are_the_ones_fl_has_on_its_master(ears, watched):
    """The capture follows the system's volume; FL's own peak on the master does not."""
    as_heard = await call("fl_mix", action="listen", seconds=2)
    assert "raised_db" not in as_heard and "system gives FL Studio" in as_heard["note"]
    ears.fake.peaks[0] = 0.65  # the tone was captured 6 dB under what FL put out
    out = await call("fl_mix", action="listen", seconds=2)
    assert out["raised_db"] == pytest.approx(6.0, abs=0.1) and "FL Studio's master" in out["note"]
    assert out["peak_db"] == pytest.approx(-3.74, abs=0.05)
    assert out["lufs_i"] - as_heard["lufs_i"] == pytest.approx(6.0, abs=0.1)
    assert out["crest_db"] == as_heard["crest_db"] and out["bands_db"] == as_heard["bands_db"]
    data, _ = sf.read(out["file"])
    assert np.abs(data).max() == pytest.approx(0.65, abs=0.005)  # the file is at FL's level too

    ears.fake.peaks[0] = 0.1  # quieter in FL than on the device: something else played there
    out = await call("fl_mix", action="listen", seconds=2)
    assert "raised_db" not in out and out["lufs_i"] == as_heard["lufs_i"]


def test_the_master_is_read_for_as_long_as_a_capture_runs(fl):
    fl.fake.peaks[0] = 0.5
    with listen.master_peak(fl.call) as reads:
        while len(reads) < 3:
            time.sleep(0.001)
        fl.fake.peaks[0] = 0.25
        seen = len(reads)
        while len(reads) < seen + 2:  # one reading may have been under way
            time.sleep(0.001)
    assert [r[2] for r in reads[:3]] == [0.5] * 3 and reads[-1][2] == 0.25
    assert all(asked <= answered for asked, answered, _ in reads)
    assert [r[1] for r in reads] == sorted(r[1] for r in reads)

    def old_script(req):
        return {"p": [0.3]}  # a script that does not report the master's linear peak

    def gone(req):
        raise RuntimeError("no answer")

    for other in (old_script, gone):
        with listen.master_peak(other) as reads:
            pass
        assert reads == []
        x = tone(1.0)
        assert listen.at_fl_level(x, listen.RATE, reads, time.monotonic()) == (x, None)


def test_a_capture_is_matched_to_fl_at_one_moment_not_by_its_loudest():
    """A hit just before the recorder started is in FL's readings and not in the capture."""
    x, reads, end = timeline(3.0, [(-0.3, 0.9), (1.2, 0.5), (2.9, 0.9)])
    assert max(r[2] for r in reads) == 0.9 and np.abs(x).max() == pytest.approx(0.15)
    out, raised = listen.at_fl_level(x, listen.RATE, reads, end)
    assert raised == 10.5 and np.abs(out).max() == pytest.approx(0.5, abs=0.001)

    slow = timeline(3.0, [(1.2, 0.5)], lag=0.3)  # a device that plays later still holds it
    assert listen.at_fl_level(slow[0], listen.RATE, *slow[1:])[1] == 10.5
    two = timeline(4.0, [(1.2, 0.5), (2.4, 0.25)])
    assert listen.at_fl_level(two[0], listen.RATE, *two[1:])[1] == 10.5


def test_a_capture_that_cannot_be_matched_is_left_as_it_was():
    def raised(x, reads, end):
        out, by = listen.at_fl_level(x, listen.RATE, reads, end)
        assert by is not None or out is x
        return by

    assert raised(*timeline(3.0, [(1.2, 0.5)])) == 10.5
    assert raised(*timeline(0.6, [(0.3, 0.5)])) is None  # too short to hold what surrounds it
    assert raised(*timeline(3.0, [(0.1, 0.5), (2.8, 0.5)])) is None  # hits at its edges only
    assert raised(*timeline(3.0, [(1.2, 0.002)])) is None  # too faint to say anything
    assert raised(*timeline(3.0, [(0.4, 0.5)])) == 10.5
    assert raised(*timeline(3.0, [(0.4, 0.5)], lead=0.1)) is None  # FL was not read before it

    x, reads, end = timeline(3.0, [(1.2, 0.5)])
    late = [r for r in reads if not end - 3.0 + 1.0 < r[1] < end - 3.0 + 1.08]
    assert raised(x, late, end) is None  # the bridge stalled: a louder peak may be missing

    x[int(1.0 * listen.RATE)] = 0.9  # louder on the device than FL was: something else played
    assert raised(x, reads, end) is None
    x, reads, end = timeline(4.0, [(1.2, 0.5), (2.6, 0.5)])
    x[int(2.75 * listen.RATE)] = 0.2  # another sound over one of two hits: they disagree
    assert raised(x, reads, end) is None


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
    assert "fl-mcp[audio,listen] @ https" in listen.missing()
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


HZ = {1: 50.0, 2: 1000.0, 3: 55.0, 5: 3000.0}


@pytest.fixture
def band(ears):
    """Kick on 1 and a sub on 3 share the low end; the snare on 2 plays through a bus on 10; the
    lead is on 5, which the kick keys through a route at level 0."""
    fake = ears.fake
    fake.chans.append(fake._chan("Sub", 0))
    for chan, track in zip(fake.chans, (1, 2, 5, 3), strict=True):
        chan["fx"] = track
    fake.tracks[2]["routes"] = {10}
    fake.tracks[1]["routes"] = {0, 5}
    fake.tracks[1]["levels"][5] = 0.0
    ears.level = dict.fromkeys(HZ, 0.2)
    ears.muted = []

    def reaches_master(track):
        t = fake.tracks[track]
        if t["mute"]:
            return False
        outs = [d for d in t["routes"] if t["levels"].get(d, 1.0) > 0]
        return 0 in outs or any(reaches_master(d) for d in outs)

    def record(seconds, device=None):
        ears.muted.append(sorted(t for t in (1, 2, 3, 5, 10) if fake.tracks[t]["mute"]))
        ears.heard.append((seconds, fake.playing, fake.ticks))
        # the mixer's own EQ, as one gain for the whole track: enough to see a cut land
        eq = {t: sum(fake.mixer_getEqGain(t, b, 1) for b in range(3)) for t in HZ}
        mix = sum(
            tone(seconds, ears.level[t] * 10 ** (eq[t] / 20), hz)
            for t, hz in HZ.items()
            if reaches_master(t)
        )
        return mix + tone(seconds, 0.0), listen.RATE, "Speakers"

    ears.listen = lambda *a, **kw: listen.apart(
        ears.call, *a, record=record, sleep=lambda s: None, **kw
    )
    ears.defaults = {"record": record, "sleep": lambda s: None}
    return ears


def test_tracks_are_heard_one_at_a_time_and_mutes_are_put_back(band):
    band.fake.tracks[5]["mute"] = 1  # muted by the user: heard all the same, and muted after
    band.fake.ticks = 96
    out = band.listen([1, 2, 5], 2.0)
    # the snare keeps its bus; the kick does not keep the lead it only keys
    assert band.muted == [[2, 3, 5, 10], [1, 3, 5], [1, 2, 3, 10]]
    assert [h[0] for h in band.heard] == [2.0, 2.0, 2.0] and all(h[1] for h in band.heard)
    assert {h[2] for h in band.heard} == {96}  # each capture starts where the first one did
    assert [t for t in (1, 2, 3, 5, 10) if band.fake.tracks[t]["mute"]] == [5]
    assert band.fake.playing is False and out["per_track_s"] == 2.0
    assert out["cols"][:4] == ["track", "name", "lufs", "peak_db"]
    assert [(r[0], r[1]) for r in out["rows"]] == [(1, "Kick"), (2, "Snare"), (5, "Lead")]
    kick, snare, lead = ({c: v for c, v in zip(out["cols"], r, strict=True)} for r in out["rows"])
    assert kick["sub"] > -1 and snare["mid"] > -1 and lead["high_mid"] > -1
    assert out["collisions"] == [] and "silent" not in out
    assert "device_level" not in out and "follow the system's volume" in out["note"]


def test_a_track_alone_is_read_at_the_level_fl_has_on_its_master(band, watched):
    """Each capture is raised to FL's own level, so a row is dBFS whatever the system's volume."""
    loud = {1: 0.5, 2: 0.25, 5: 0.0}  # what FL reads on the master while that track is alone
    as_heard = {r[0]: r for r in band.listen([1, 2, 5], 2.0)["rows"]}  # the fake's master is 0
    assert {r[3] for r in as_heard.values()} == {-14.0}
    band.fake.peak_fn = lambda i: max(
        (v for t, v in loud.items() if not band.fake.tracks[t]["mute"]), default=0.0
    )
    out = band.listen([1, 2, 5], 2.0)
    kick, snare, lead = out["rows"]
    assert (kick[3], snare[3], lead[3]) == (-6.0, -12.0, -14.0)  # the lead as the device had it
    assert kick[2] - as_heard[1][2] == pytest.approx(7.96, abs=0.1)  # loudness moves with the peak
    assert snare[2] - as_heard[2][2] == pytest.approx(1.94, abs=0.1) and lead[2] == as_heard[5][2]
    assert kick[4:] == as_heard[1][4:]  # the shares of a track's energy do not move
    assert out["device_level"] == [5] and "tracks in device_level" in out["note"]

    loud[5] = 0.5
    out = band.listen([1, 2, 5], 2.0)
    assert "device_level" not in out and "do not follow the system's volume" in out["note"]
    assert [r[3] for r in out["rows"]] == [-6.0, -12.0, -6.0]


def test_two_tracks_in_one_band_are_named_with_the_one_to_cut(band):
    band.level[3] = 0.1  # the sub is 6 dB under the kick
    out = band.listen([1, 3, 2])
    assert len(out["collisions"]) == 1
    hit = out["collisions"][0]
    assert hit["tracks"] == [1, 3] and hit["band"] == "sub" and hit["hz"] == [20, 60]
    assert hit["cut"] == 3 and 5.5 < hit["gap_db"] < 6.5 and 0 < hit["score"] < 1
    band.level[3] = 0.01  # 26 dB under: the kick owns the band
    assert band.listen([1, 3])["collisions"] == []


def test_a_silent_track_and_a_long_list_are_handled(band):
    band.level[5] = 0.0
    out = band.listen([5, 1], 30)
    assert out["silent"] == [5] and [r[0] for r in out["rows"]] == [1]
    band.heard.clear()
    assert band.listen([1, 2, 3, 5, 10], 30)["per_track_s"] == 12.0  # a minute in all
    assert [h[0] for h in band.heard] == [12.0] * 5

    with pytest.raises(listen.ListenError, match="in use: 1 Kick, 2 Snare, 3 Sub, 5 Lead, 10 Dr"):
        band.listen([1, 99])
    with pytest.raises(listen.ListenError, match="give 1 to 8 mixer tracks"):
        band.listen([])
    band.fake.tracks[2]["solo"] = 1
    with pytest.raises(listen.ListenError, match="a mixer track is soloed"):
        band.listen([1])


def test_mutes_come_back_when_a_recording_fails(band):
    band.fake.tracks[3]["mute"] = 1

    def broken(seconds, device=None):
        raise listen.ListenError("device unplugged")

    with pytest.raises(listen.ListenError, match="device unplugged"):
        listen.apart(band.call, [1, 2], record=broken, sleep=lambda s: None)
    assert [t for t in (1, 2, 3, 5, 10) if band.fake.tracks[t]["mute"]] == [3]
    assert band.fake.playing is False


def test_mutes_come_back_when_a_mute_request_loses_its_answer(band):
    real, lost = band.call, []

    def flaky(req):
        out = real(req)
        if req.get("o") == "call" and req["c"][0][0] == "mixer.muteTrack" and not lost:
            lost.append(req)
            raise RuntimeError("no answer")  # FL muted the tracks; the host never heard so
        return out

    with pytest.raises(RuntimeError, match="no answer"):
        listen.apart(flaky, [1, 2], record=band.defaults["record"], sleep=lambda s: None)
    assert len(lost[0]["c"]) == 4  # tracks 2, 3, 5 and 10 were muted in FL
    assert [t for t in (1, 2, 3, 5, 10) if band.fake.tracks[t]["mute"]] == []


def test_mutes_that_cannot_be_put_back_are_named(band):
    real = band.call

    def dead(req):
        if req.get("o") == "call" and req["c"][0][0] == "mixer.muteTrack":
            if any(m == 0 for _, _, m in req["c"]):
                raise RuntimeError("bridge gone")
        return real(req)

    with pytest.raises(listen.ListenError, match=r"could not be put back \(bridge gone\): check"):
        listen.apart(dead, [1], record=band.defaults["record"], sleep=lambda s: None)


def test_a_collision_is_cut_on_the_mixer_eq_and_heard_again(band, monkeypatch):
    monkeypatch.setitem(HZ, 5, 1200.0)  # the lead sits in the snare's band, 6 dB under it
    band.level[5] = 0.1
    band.fake.enable_history()
    band.call({"o": "undo", "a": "mark"})
    out = band.listen([2, 5], 30, cut=True)
    assert out["per_track_s"] == 15.0  # a minute in all, and the cut tracks are heard twice
    assert [h[0] for h in band.heard] == [15.0] * 3 and band.muted[-1] == [1, 2, 3, 10]
    assert [(c["tracks"], c["band"], c["cut"]) for c in out["collisions"]] == [([2, 5], "mid", 5)]
    (cut,) = out["cuts"]
    assert cut["measured_db"] == pytest.approx(-2.7, abs=0.15)
    assert {**cut, "measured_db": 0} == {
        "track": 5,
        "band": "mid",
        "eq": "peak 1000 Hz",
        "gain_db": -2.7,
        "measured_db": 0,
    }
    assert out["left"] == [] and "skipped" not in out and "rollback takes them back" in out["note"]
    assert band.fake.mixer_getEqGain(5, 1, 1) == pytest.approx(-2.7, abs=0.06)
    assert [t for t in (1, 2, 3, 5, 10) if band.fake.tracks[t]["mute"]] == []

    assert [r[1] for r in band.call({"o": "undo"})["rows"]] == ["mark", "batch"]
    band.call({"o": "undo", "a": "to"})
    assert band.fake.mixer_getEqGain(5, 1, 1) == 0.0  # FL's undo alone would have left it


def test_a_cut_leaves_alone_what_it_should_not_touch(band, monkeypatch):
    band.level[3] = 0.1  # kick and sub both live in the low end: that is a sidechain's job
    out = band.listen([1, 3], cut=True)
    assert "cuts" not in out and "left" not in out and len(band.heard) == 2
    assert out["skipped"] == [
        {
            "track": 3,
            "band": "sub",
            "why": "its strongest band: duck it under track 1 with fl_mix action=sidechain "
            "targets='1->3'",
        }
    ]
    assert out["note"].endswith("Nothing was cut: see skipped")
    assert band.fake.eq == {} or all(v["g"] == 0.5 for v in band.fake.eq.values())

    monkeypatch.setitem(HZ, 5, 1200.0)
    band.level[5] = 0.15
    band.call({"o": "eq", "i": 5, "b": 1, "f": 320, "g": -1.5})  # a move someone made
    held = dict(band.fake.eq[(5, 1)])
    band.heard.clear()
    out = band.listen([2, 5], cut=True)
    assert "cuts" not in out and len(band.heard) == 2 and band.fake.eq[(5, 1)] == held
    assert "its peak already holds -1.5 dB" in out["skipped"][0]["why"]

    band.level[5] = 0.0001  # nothing collides: nothing to do
    out = band.listen([2, 5], cut=True)
    assert out["collisions"] == [] and out["note"].endswith("Nothing was cut")


def test_a_bus_and_a_track_that_feeds_it_are_not_compared(band):
    """The snare on 2 plays through the bus on 10: heard alone, each is the same signal."""
    out = band.listen([2, 10], cut=True)
    assert [r[0] for r in out["rows"]] == [2, 10] and band.muted == [[1, 3, 5], [1, 3, 5]]
    assert out["collisions"] == [] and "cuts" not in out and "skipped" not in out
    assert "a bus and a track that feeds it are not compared" in out["note"]
    assert all(v["g"] == 0.5 for v in band.fake.eq.values())

    bands = [name for name, _, _ in listen.audio.BANDS]
    levels = {t: dict.fromkeys(bands, -20.0) for t in (1, 2, 3)}
    assert len(listen.collisions(levels, top=99)) == 3 * len(bands)
    hits = listen.collisions(levels, top=99, together={1: {1, 3}, 2: {2}, 3: {3, 1}})
    assert {tuple(h["tracks"]) for h in hits} == {(1, 2), (2, 3)}


def test_cuts_that_cannot_be_heard_again_are_still_named(band, monkeypatch):
    monkeypatch.setitem(HZ, 5, 1200.0)
    band.level[5] = 0.1
    takes = []

    def record(seconds, device=None):
        takes.append(seconds)
        if len(takes) == 3:  # the first pass heard both tracks; the cut is in FL by now
            raise RuntimeError("the output device went away")
        return band.defaults["record"](seconds)

    out = listen.apart(band.call, [2, 5], cut=True, record=record, sleep=lambda s: None)
    (cut,) = out["cuts"]
    assert cut["track"] == 5 and "measured_db" not in cut and "left" not in out
    assert out["not_measured"] == "the output device went away"
    assert "rows are the tracks before the cuts" in out["note"]
    assert out["note"].endswith("fl_transport action=rollback takes them back")
    assert band.fake.mixer_getEqGain(5, 1, 1) == pytest.approx(cut["gain_db"], abs=0.06)
    assert not any(band.fake.tracks[t]["mute"] for t in (1, 2, 3, 5, 10))

    real, takes[:] = band.call, []
    band.call({"o": "eq", "i": 5, "b": 1, "g": 0.0})

    def dead(req):  # this time the bridge goes with the device: the mutes stay too
        if len(takes) >= 3 and req.get("o") == "call" and req["c"][0][0] == "mixer.muteTrack":
            raise RuntimeError("bridge gone")
        return real(req)

    with pytest.raises(listen.ListenError) as err:
        listen.apart(dead, [2, 5], cut=True, record=record, sleep=lambda s: None)
    assert "could not be put back (bridge gone)" in str(err.value)
    assert str(err.value).endswith(
        "EQ cuts were made on tracks 5: fl_transport action=rollback takes them back"
    )


def test_a_second_pass_that_stops_half_way_leaves_rows_of_one_moment(band, monkeypatch):
    """Two cuts, the second track cannot be heard again: no row may show a track after its cut."""
    plain = listen.apart(band.call, [2, 5, 3], record=band.defaults["record"], sleep=lambda s: None)
    takes = []

    def record(seconds, device=None):
        takes.append(seconds)
        if len(takes) == 5:  # three tracks heard, one heard again, then the device goes
            raise RuntimeError("the output device went away")
        return band.defaults["record"](seconds)

    monkeypatch.setattr(
        listen,
        "plan_cuts",
        lambda hits, levels, held=None: (
            [
                {"track": t, "band": "mid", "eq": "peak 1000 Hz", "gain_db": -3.0, "eq_band": 1}
                for t in (2, 5)
            ],
            [],
        ),
    )
    hit = {
        "tracks": [2, 5],
        "band": "mid",
        "hz": [500, 2000],
        "gap_db": 0.0,
        "score": 1.0,
        "cut": 2,
    }
    monkeypatch.setattr(listen, "collisions", lambda levels, top=8, together=None: [hit])
    out = listen.apart(band.call, [2, 5, 3], cut=True, record=record, sleep=lambda s: None)
    assert [c["track"] for c in out["cuts"]] == [2, 5] and "not_measured" in out
    assert out["rows"] == plain["rows"]


def test_cuts_are_named_when_fl_does_not_confirm_them(band, monkeypatch):
    monkeypatch.setitem(HZ, 5, 1200.0)
    band.level[5] = 0.1

    def send(call, ops, label):
        raise RuntimeError("no answer from FL")

    monkeypatch.setattr(listen, "send", send)
    with pytest.raises(listen.ListenError) as failed:
        listen.apart(
            band.call, [2, 5], cut=True, record=band.defaults["record"], sleep=lambda s: None
        )
    text = str(failed.value)
    assert "tracks 5 were sent but FL did not confirm them (no answer from FL)" in text
    assert "fl_transport action=rollback" in text
    assert not any(band.fake.tracks[t]["mute"] for t in (1, 2, 3, 5, 10))


def test_a_track_that_cannot_be_cut_in_one_band_is_cut_in_its_next():
    quiet = dict.fromkeys(("sub", "bass", "low_mid", "mid", "high_mid", "high", "air"), -90.0)
    levels = {
        1: {**quiet, "sub": -20.0, "bass": -24.0},  # a kick
        2: {**quiet, "sub": -21.0, "bass": -25.0, "low_mid": -24.0},  # a bass with some body
        3: {**quiet, "low_mid": -22.0, "mid": -24.0},  # a pad
    }
    hits = listen.collisions(levels)
    assert [(h["band"], h["cut"]) for h in hits] == [("sub", 2), ("bass", 2), ("low_mid", 2)]
    cuts, skipped = listen.plan_cuts(hits, levels)
    # the low end is a sidechain's job, said once; the body under the pad is cut
    assert [(c["track"], c["eq"]) for c in cuts] == [(2, "peak 350 Hz")]
    assert [(k["track"], k["band"]) for k in skipped] == [(2, "sub")]
    assert skipped[0]["why"].startswith("its strongest band: duck it under track 1")

    # the peak band is taken: nothing else on this track can answer the pad
    cuts, skipped = listen.plan_cuts(hits, levels, {(2, 1): -3.0})
    assert cuts == [] and [k["band"] for k in skipped] == ["sub", "low_mid"]
    assert skipped[1]["why"].startswith("its peak already holds -3.0 dB")

    # a low shelf would take a sub-heavy track's weight with it, whichever low band collides
    levels[1] = {**quiet, "bass": -24.0}
    levels[2] = {**quiet, "sub": -18.0, "bass": -25.0}
    hits = listen.collisions(levels)
    assert [(h["band"], h["cut"]) for h in hits] == [("bass", 2)]
    cuts, skipped = listen.plan_cuts(hits, levels)
    assert cuts == [] and skipped[0]["why"].startswith(
        "the low shelf would also cut its strongest band, sub: duck it under track 1"
    )


def test_one_cut_per_track_for_its_worst_collision():
    levels = {
        1: {"sub": -90, "bass": -60, "low_mid": -30, "mid": -20, "high_mid": -22, "high": -60},
        2: {"sub": -90, "bass": -60, "low_mid": -60, "mid": -21, "high_mid": -20, "high": -60},
    }
    levels = {t: {**v, "air": -90} for t, v in levels.items()}
    hits = listen.collisions(levels)
    assert [(h["band"], h["cut"]) for h in hits] == [("mid", 2), ("high_mid", 1)]
    cuts, skipped = listen.plan_cuts(hits, levels)
    assert skipped == [] and [(c["track"], c["eq"], c["gain_db"]) for c in cuts] == [
        (2, "peak 1000 Hz", -3.6),
        (1, "peak 3500 Hz", -3.3),
    ]
    assert listen.plan_cuts([], levels) == ([], [])


async def test_fl_mix_listen_takes_tracks_from_a_client(band, monkeypatch):
    monkeypatch.setattr(listen.apart, "__kwdefaults__", band.defaults)
    band.level[3] = 0.1
    async with Client(server.mcp) as client:

        async def hear(**args):
            result = await client.call_tool("fl_mix", {"action": "listen", **args})
            return result.content[0].text

        out = json.loads(await hear(targets="1, 3", seconds=1))
        assert [r[0] for r in out["rows"]] == [1, 3] and out["collisions"][0]["cut"] == 3
        assert "listen takes mixer tracks" in await hear(targets="kick,bass")
        draft.set_on(True)
        try:
            assert '"rows"' in await hear(targets="1,3", seconds=1)  # hearing is not an edit
            assert "staged" in await hear(targets="1,3", seconds=1, apply=True)  # a cut is
        finally:
            draft.set_on(False)
        monkeypatch.setenv("FL_MCP_READONLY", "1")
        assert "read-only mode" in await hear(targets="1,3")
        assert "heard_s" in await hear(seconds=1)  # the whole mix is still a plain read


@pytest.mark.parametrize(
    "error",
    [AssertionError(), IndexError("list index out of range"), RuntimeError("COM failed")],
)
def test_audio_that_cannot_be_reached_is_a_reason_not_a_crash(monkeypatch, error):
    """soundcard connects to the sound server while it is imported; without one (headless
    Linux, WSL, SSH) that raised a bare AssertionError, which no caller expected."""
    import builtins
    import sys

    real_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "soundcard":
            raise error
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "soundcard", raising=False)
    monkeypatch.setattr(builtins, "__import__", failing_import)
    with pytest.raises(listen.ListenError, match="audio capture could not start"):
        listen.capture(0.1)
    monkeypatch.delenv(listen.DEVICE_ENV, raising=False)
    assert listen.default_output() is None


def test_no_sound_server_on_linux_is_named(monkeypatch):
    import builtins
    import sys

    real_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "soundcard":
            raise AssertionError()
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "soundcard", raising=False)
    monkeypatch.setattr(builtins, "__import__", failing_import)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(listen.ListenError, match="no PulseAudio or PipeWire sound server"):
        listen.capture(0.1)


def test_a_capture_is_judged_only_on_what_it_has(monkeypatch):
    monkeypatch.setattr(listen, "missing", lambda: None)

    def idle(req):
        return {"play": True} if req.get("o") == "status" else {}

    short = tone(0.1)[:, :1]
    out = listen.hear(idle, 0.1, record=lambda s: (short, listen.RATE, "dev"), sleep=lambda s: None)
    assert "too short" in out["note"] and "width" not in out["note"]
    full = tone(4.0)
    out = listen.hear(idle, 4.0, record=lambda s: (full, listen.RATE, "dev"), sleep=lambda s: None)
    assert "trust the balance, width and dynamics" in out["note"]
