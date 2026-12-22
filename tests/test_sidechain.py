"""Sidechain in one call: a preset file carries the input FL's API cannot set."""

import json
import struct

import pytest
from mcp import Client

from fl_mcp import draft, flp, server, sidechain

pytestmark = pytest.mark.anyio

KEY = ("m", 5, 0)
NAMES = [
    ("Gain", "db"),
    ("Soft saturation threshold", "db"),
    ("Limiter ceiling", "db"),
    ("Limiter attack time", "ms"),
    ("Limiter attack curve", ""),
    ("Limiter release time", "ms"),
    ("Limiter release curve", ""),
    ("Limiter peak window", "ms"),
    ("Comp threshold", "db"),
    ("Comp ratio", "biratio"),
    ("Comp knee", "pct"),
    ("Comp attack time", "ms"),
    ("Comp release time", "ms"),
    ("Comp curve", "silent"),
    ("Comp RMS window", "ms"),
    ("Noise gain", "db"),
    ("Noise threshold", "db"),
    ("Noise release time", "ms"),
]
DEFAULTS = [0.5, 1.0, 0.5, 0.1115, 0.2857, 0.5, 0.2857, 0.2882, 1.0, 0.5, 0.5, 0.0, 0.6666, 0.0]
DEFAULTS += [0.065, 1.0, 0.0, 0.4187]


OURS = ("FL-MCP sidechain 1", "FL-MCP sidechain 2", "FL-MCP sidechain off")


def add_limiter(fake, track=5, presets=("Default", *OURS)):
    """A Fruity Limiter that takes a preset's state one tick after the step, as FL does."""
    key = ("m", track, 0)
    fake.tracks[track]["slots"][0] = sidechain.LIMITER
    fake.params[key] = [[n, v, k] for (n, k), v in zip(NAMES, DEFAULTS, strict=True)]
    fake.presets[key], fake.preset_at[key] = [*presets, "Max loudness"], -1
    fake.keyed = getattr(fake, "keyed", {})

    def loaded(which, name):
        for row, value in zip(fake.params[which], DEFAULTS, strict=True):
            row[1] = value
        ours = name.startswith("FL-MCP sidechain")
        n = int(name.rsplit(" ", 1)[1]) if ours and name[-1].isdigit() else 0
        if ours:
            fake.params[which][17][1] = sidechain.mark(n)
        fake.keyed[which] = n

    fake.preset_loaded = loaded
    return key


@pytest.fixture
def duck(fl, tmp_path, monkeypatch):
    monkeypatch.setattr(sidechain, "folder", lambda: tmp_path / "Fruity Limiter")
    fl.folder = tmp_path / "Fruity Limiter"
    fl.key = lambda *a, **kw: sidechain.key(fl.call, *a, sleep=lambda s: None, **kw)
    return fl


def test_the_preset_file_is_laid_out_as_fl_lays_out_its_own():
    raw = sidechain.preset_file(3)
    _, fmt, _, events = flp._parse_header_and_events(raw, expected_formats=(flp.FST_FORMAT,))
    assert fmt == flp.FST_FORMAT and [e.id for e in events] == [199, 201, 212, 213]
    assert events[0].data == b"7.0.2\0" and len(events[2].data) == 52
    state = events[3].data
    assert len(state) == 169 and state[-1] == 0
    ints = struct.unpack("<42i", state[:168])
    assert ints[0] == 7 and ints[1:19] == ints[19:37]  # the layout, then the two banks
    assert ints[18] == 4303 and ints[37:] == (50, 0, 0x01010101, 0, 3)
    assert sidechain.mark(3) == pytest.approx(0.4303)
    off = flp._parse_header_and_events(sidechain.preset_file(0), expected_formats=(flp.FST_FORMAT,))
    assert struct.unpack("<42i", off[3][3].data[:168])[37:] == (50, 0, 0x01010101, 0, 0)
    assert sidechain.preset_name(0) == "FL-MCP sidechain off" and sidechain.mark(0) == 0.43
    for bad in (-1, 126):
        with pytest.raises(ValueError, match="1 to 125"):
            sidechain.preset_file(bad)


def test_the_route_the_input_and_the_settings(duck):
    key = add_limiter(duck.fake)
    duck.fake.mixer_setRouteTo(4, 5, True, True)
    duck.fake.mixer_setRouteToLevel(4, 5, 0.3)  # a real send: FL counts it as an input too
    duck.call({"o": "param", "t": "mixer", "i": 5, "s": 0, "a": "many", "set": [
        {"p": 8, "v": 0.2}, {"p": 9, "v": 0.8}, {"p": 0, "v": 0.45}]})  # fmt: skip
    duck.fake.params[key][3][1] = 0.123456789  # a knob between the four places a reading has
    before = [row[1] for row in duck.fake.params[key]]

    out = duck.key(1, 5)
    assert out["sidechain"] == {"from": 1, "to": 5, "slot": 0, "input": 1}
    assert out["route"] == "made at level 0" and out["limiter"] == "kept"
    assert duck.fake.mixer_getRouteToLevel(1, 5) == 0.0 and 0 in duck.fake.tracks[1]["routes"]
    assert duck.fake.keyed[key] == 1
    assert [row[1] for row in duck.fake.params[key]] == before  # what the preset replaced is back
    assert (duck.folder / "FL-MCP sidechain 1.fst").read_bytes() == sidechain.preset_file(1)
    assert (
        out["comp"]["threshold"] == "-48.0 dB"
        and "fl_mix action=meter targets='1->5'" in out["note"]
    )

    again = duck.key(4, 5)  # inputs are numbered by source track, lowest first
    assert again["sidechain"]["input"] == 2 and again["route"] == "kept"
    assert duck.fake.mixer_getRouteToLevel(4, 5) == 0.3 and duck.fake.keyed[key] == 2
    assert [row[1] for row in duck.fake.params[key]] == before
    assert "tracks 4 moved up" in out["note"] and "renumbered" not in again["note"]

    off = duck.key(0, 5, duck=True)  # the input goes, the routes and the settings stay
    assert off["sidechain"]["input"] == 0 and duck.fake.keyed[key] == 0
    assert "own signal" in off["note"] and off["route"] == "kept"
    assert 5 in duck.fake.tracks[1]["routes"] and 5 in duck.fake.tracks[4]["routes"]
    assert [row[1] for row in duck.fake.params[key]] == before


def test_a_limiter_at_its_defaults_is_told_it_does_not_duck_yet(duck):
    key = add_limiter(duck.fake)
    out = duck.key(1, 5)
    assert "not working yet" in out["note"] and duck.fake.keyed[key] == 1
    ducked = duck.key(1, 5, duck=True)  # the starting values, solved to the plugin's own text
    assert ducked["comp"]["ratio"] == "4.0:1" and ducked["comp"]["threshold"] == "-24.0 dB"
    assert "measure the dip" in ducked["note"] and duck.fake.keyed[key] == 1


def test_a_missing_limiter_is_loaded_when_the_caller_can(duck):
    with pytest.raises(ValueError, match="has no Fruity Limiter: load one with fl_ui"):
        duck.key(1, 5)
    assert 5 not in duck.fake.tracks[1]["routes"]  # nothing was changed
    asked = []
    out = duck.key(1, 5, load=lambda track: asked.append(track) or add_limiter(duck.fake, track))
    assert asked == [5] and out["limiter"] == "loaded" and out["comp"]["ratio"] == "4.0:1"
    with pytest.raises(ValueError, match="has no Fruity Limiter"):
        duck.key(1, 6, load=lambda track: None)
    with pytest.raises(ValueError, match="has no Fruity Limiter"):
        duck.key(0, 6, load=lambda track: add_limiter(duck.fake, track))  # off loads nothing
    assert 0 not in duck.fake.tracks[6]["slots"]
    for source, target in ((3, 3), (-1, 5), (1, 0)):
        with pytest.raises(ValueError, match="two different insert tracks"):
            duck.key(source, target)


def test_the_list_is_walked_when_fl_does_not_name_the_current_preset(duck, monkeypatch):
    key = add_limiter(duck.fake)
    duck.fake.preset_at[key] = 2
    real = duck.fake.plugins_getName

    def unnamed(index, slot, flag, param, glob):
        current = (
            flag == duck.script.midi.FPN_Preset and param == duck.script.midi.GPN_GetCurrentPreset
        )
        return "" if current else real(index, slot, flag, param, glob)

    monkeypatch.setattr(duck.script.plugins, "getName", unnamed)
    duck.fake.params[key][8][1] = 0.3
    out = duck.key(1, 5)  # the step count by name lands elsewhere; the mark finds the preset
    assert out["sidechain"]["input"] == 1 and duck.fake.keyed[key] == 1
    assert duck.fake.params[key][8][1] == 0.3


def test_a_preset_that_cannot_be_written_changes_nothing(duck, tmp_path):
    add_limiter(duck.fake)
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    with pytest.raises(OSError):
        duck.key(1, 5, where=blocked)
    assert 5 not in duck.fake.tracks[1]["routes"]


def test_a_preset_fl_does_not_list_changes_nothing(duck):
    key = add_limiter(duck.fake, presets=("Default",))
    duck.fake.params[key][8][1] = 0.3
    before = [row[1] for row in duck.fake.params[key]]
    with pytest.raises(ValueError, match="does not list the preset 'FL-MCP sidechain 1'"):
        duck.key(1, 5)
    assert [row[1] for row in duck.fake.params[key]] == before
    assert 5 not in duck.fake.tracks[1]["routes"]  # the route made for it is taken back

    duck.fake.presets[key] = ["Default", "FL-MCP sidechain 1"]
    duck.fake.preset_loaded = lambda which, name: None  # a preset that never takes effect
    with pytest.raises(ValueError, match="did not load on mixer track 5.*may have changed"):
        duck.key(1, 5)
    assert [row[1] for row in duck.fake.params[key]] == before
    assert 5 not in duck.fake.tracks[1]["routes"]


def test_a_route_from_a_lower_track_says_which_inputs_moved(duck):
    key = add_limiter(duck.fake)
    assert duck.key(4, 5)["sidechain"]["input"] == 1
    out = duck.key(1, 5)  # track 1 is input 1 now and track 4 input 2
    assert out["sidechain"]["input"] == 1 and duck.fake.keyed[key] == 1
    assert "renumbered the inputs of track 5: tracks 4 moved up" in out["note"]
    assert duck.key(4, 5)["sidechain"]["input"] == 2


def test_a_parameter_that_already_reads_as_the_mark_does_not_pass_for_the_preset(duck):
    key = add_limiter(duck.fake)
    duck.fake.params[key][17][1] = sidechain.mark(1)
    duck.fake.params[key][8][1] = 0.3
    before = [row[1] for row in duck.fake.params[key]]
    assert duck.key(1, 5)["sidechain"]["input"] == 1
    assert duck.fake.keyed[key] == 1 and [row[1] for row in duck.fake.params[key]] == before


def test_a_two_sided_ratio_is_solved_on_the_side_that_was_asked(duck):
    key = add_limiter(duck.fake)
    ref = {"o": "param", "t": "mixer", "i": 5, "s": 0, "a": "set", "p": "Comp ratio"}
    duck.fake.params[key][9][1] = 0.0  # shows 1:4.0, the same number as 4:1
    assert duck.call({**ref, "r": "4:1"})["param"][3] == "4.0:1"
    assert duck.fake.params[key][9][1] > 0.5
    assert duck.call({**ref, "r": "1:2"})["param"][3] == "1:2.0"
    assert duck.fake.params[key][9][1] < 0.5
    assert duck.call({**ref, "r": "8:1"})["param"][3] == "8.0:1"
    far = duck.call({**ref, "r": "1:10"})["param"]  # the control stops at 1:4
    assert far[3] == "1:4.0" and far[4] == 0


def playing_loop(fake, dip=0.5, kick=0.8):
    """One bar on a loop: track 1 is loud on steps 0 and 8, and track 5 dips with it unless
    track 1 is muted."""
    fake.tick_step, fake.loop_ticks = 12, 384

    def peak(index):
        hit = fake.ticks // 24 % 8 == 0
        if index == 1:
            return kick if hit else kick * 0.02
        keyed = hit and not fake.tracks[1]["mute"]
        return 0.5 * (dip if keyed else 1.0) if index == 5 else 0.0

    fake.peak_fn = peak


def steady_clock(monkeypatch):
    """The duck measured on a clock that moves with the readings, not with the machine: a
    slow sleep must not decide how many bars a pass covers."""
    real, now = sidechain.depth, iter(range(10**7))
    monkeypatch.setattr(
        sidechain,
        "depth",
        lambda *a, **kw: real(*a, sleep=lambda s: None, clock=lambda: next(now) / 100, **kw),
    )


def measure(duck, *args, **kw):
    now = iter(range(10**6))
    return sidechain.depth(
        duck.call, *args, sleep=lambda s: None, clock=lambda: next(now) / 10, **kw
    )


def test_the_duck_is_measured_on_two_passes_over_the_same_bars(duck):
    duck.fake.enable_history()
    playing_loop(duck.fake)
    out = measure(duck, 1, 5)
    assert out["duck"]["depth_db"] == 6.0 and out["duck"]["max_db"] == 6.0
    assert out["duck"]["between_db"] == 0.0 and out["duck"]["readings"] >= 2
    assert "track 5 is 6.0 dB lower while track 1 is loud" in out["note"]
    assert duck.fake.tracks[1]["mute"] == 0 and duck.fake.playing is False  # both put back
    assert duck.call({"o": "undo", "a": "list"})["rows"] == []  # nothing for the journal

    duck.fake.playing = True  # playback that was running is left running
    measure(duck, 1, 5, 2.0, 3)
    assert duck.fake.playing is True and duck.fake.tracks[1]["mute"] == 0


def test_a_duck_that_is_not_there_is_said_so(duck, monkeypatch):
    playing_loop(duck.fake, dip=1.0)
    level = duck.script.mixer.getRouteToLevel

    def strict(index, dest):  # FL raises for a route that does not exist
        if dest not in duck.fake.tracks[index]["routes"]:
            raise RuntimeError("Index out of range")
        return level(index, dest)

    monkeypatch.setattr(duck.script.mixer, "getRouteToLevel", strict)
    out = measure(duck, 1, 5)
    assert out["duck"]["depth_db"] == 0.0 and "does not duck with track 1" in out["note"]
    assert out["duck"]["source_db"] == -1.9 and "only reached" not in out["note"]

    playing_loop(duck.fake, dip=1.0, kick=0.02)  # a trigger too quiet to key anything
    out = measure(duck, 1, 5)
    assert out["duck"]["depth_db"] == 0.0 and out["duck"]["source_db"] == pytest.approx(
        -34, abs=0.1
    )
    assert "track 1 only reached" in out["note"] and "a bar where it is loud" in out["note"]

    duck.fake.mixer_setRouteTo(1, 5, True, True)
    duck.fake.mixer_setRouteToLevel(1, 5, 0.4)
    assert "also plays into track 5" in measure(duck, 1, 5)["note"]

    playing_loop(duck.fake, kick=0.0)
    silent = measure(duck, 1, 5)
    assert "depth_db" not in silent["duck"] and "track 1 was silent" in silent["note"]
    assert silent["duck"]["readings"] == 0

    duck.fake.tracks[1]["mute"] = 1
    with pytest.raises(ValueError, match="track 1 is muted"):
        measure(duck, 1, 5)
    assert duck.fake.tracks[1]["mute"] == 1 and duck.fake.playing is False
    with pytest.raises(ValueError, match="two insert tracks"):
        measure(duck, 5, 5)


def test_the_trigger_is_unmuted_when_the_second_pass_fails(duck):
    playing_loop(duck.fake)
    real, seen = duck.call, []

    def flaky(req):
        seen.append(req)
        if req.get("o") == "call" and req["c"][0][0] == "transport.setSongPos":
            raise RuntimeError("bridge gone")
        return real(req)

    with pytest.raises(RuntimeError, match="bridge gone"):
        sidechain.depth(flaky, 1, 5, sleep=lambda s: None, clock=iter(range(10**6)).__next__)
    assert duck.fake.tracks[1]["mute"] == 0 and duck.fake.playing is False


def test_the_trigger_is_unmuted_when_the_mute_itself_loses_its_answer(duck):
    playing_loop(duck.fake)
    real = duck.call

    def flaky(req):
        out = real(req)
        if req.get("c") == [["mixer.muteTrack", 1, 1]]:
            raise RuntimeError("no answer")  # FL muted the track; the host never heard so
        return out

    with pytest.raises(RuntimeError, match="no answer"):
        sidechain.depth(flaky, 1, 5, sleep=lambda s: None, clock=iter(range(10**6)).__next__)
    assert duck.fake.tracks[1]["mute"] == 0 and duck.fake.playing is False


def test_the_second_pass_waits_for_the_limiter_and_the_meter_to_settle(duck):
    playing_loop(duck.fake)
    seen, real = [], duck.call

    def spy(req):
        if req.get("o") == "call" and req["c"][0][0] in ("transport.setSongPos", "mixer.muteTrack"):
            seen.append(tuple(req["c"][0]))
        return real(req)

    now = iter(range(10**6))
    sidechain.depth(spy, 1, 5, sleep=lambda s: seen.append(s), clock=lambda: next(now) / 10)
    waits = [x for x in seen if x == sidechain.SETTLE_S or isinstance(x, tuple)]
    start = waits[1][1]
    assert waits == [
        ("mixer.muteTrack", 1, 1),
        ("transport.setSongPos", start, 2),
        sidechain.SETTLE_S,
        ("transport.setSongPos", start, 2),
        ("mixer.muteTrack", 1, 0),
    ]


def test_a_reading_at_the_meters_floor_is_not_a_duck():
    keyed = [(0, 0.8, 0.25), (12, 0.8, 0.0), (24, 0.01, 0.5)]
    free = [(0, 0.0, 0.5), (12, 0.0, 0.5), (24, 0.0, 0.5)]
    loud, quiet, top = sidechain._dips(keyed, free, 12)
    assert loud == [pytest.approx(6.02, abs=0.01)] and quiet == [0.0] and top == 0.8


async def test_fl_mix_meter_measures_the_duck_from_a_client(duck, monkeypatch):
    monkeypatch.setattr(server, "bridge", duck.bridge)
    steady_clock(monkeypatch)
    playing_loop(duck.fake)
    async with Client(server.mcp) as client:

        async def meter(**args):
            result = await client.call_tool("fl_mix", {"action": "meter", **args})
            return result.content[0].text

        draft.set_on(True)  # a measurement is not an edit: draft mode lets it through
        try:
            out = json.loads(await meter(targets="1->5", seconds=1))
        finally:
            draft.set_on(False)
        assert out["duck"]["depth_db"] == 6.0 and duck.fake.tracks[1]["mute"] == 0
        assert "meter needs targets='1->5'" in await meter(targets="kick->5")
        assert "turns it off" not in await meter(targets="kick->5")
        assert '"rows"' in await meter(seconds=1)  # without a pair it reads peaks as before
        monkeypatch.setenv("FL_MCP_READONLY", "1")
        assert "read-only mode" in await meter(targets="1->5", seconds=1)


async def test_fl_mix_sidechain_from_a_client(duck, monkeypatch):
    monkeypatch.setattr(server, "bridge", duck.bridge)
    key = add_limiter(duck.fake)
    async with Client(server.mcp) as client:

        async def mix(**args):
            result = await client.call_tool("fl_mix", {"action": "sidechain", **args})
            return result.content[0].text

        assert '"input":1' in (await mix(targets="1->5", apply=True)).replace(" ", "")
        assert duck.fake.keyed[key] == 1 and duck.fake.params[key][9][1] > 0.5
        for bad in ("kick", "1", "1->", "1->5@0.3"):
            assert "sidechain needs targets='1->5'" in await mix(targets=bad)
        assert '"input":0' in (await mix(targets="0->5")).replace(" ", "")
        assert "has no Fruity Limiter" not in await mix(targets="1->5")
        draft.set_on(True)
        staged = await mix(targets="4->5")
        assert "staged" in staged and 5 not in duck.fake.tracks[4]["routes"]
        draft.set_on(False)
