"""FL Studio 26.2 in the controller script: slots per track, the slot switch, change reports.

Every test with two versions runs against a fake FL without the 26.2 functions (API 37, today's
rule) and one with them (API 46), which answer the same questions with the same meaning.
"""

from types import SimpleNamespace

import midi
import pytest

from fl_mcp import paths, server
from fl_mcp.bridge import FLError
from tests.fakefl import FakeFL, LoopbackBridge, load_script

UNDO, GRAPH_EDITOR, MIXER_CONTROLS = 131072, 524288, 4


def rig(monkeypatch, api):
    fake = FakeFL(api=api)
    fake.install(monkeypatch)
    script = load_script()
    bridge = LoopbackBridge(script, fake)
    return SimpleNamespace(fake=fake, script=script, bridge=bridge, call=bridge.call)


@pytest.fixture
def fl46(monkeypatch):
    return rig(monkeypatch, 46)


@pytest.fixture(params=(37, 46), ids=("api37", "api46"))
def either(request, monkeypatch):
    return rig(monkeypatch, request.param)


def slot(track, number, **more):
    return {"o": "param", "t": "mixer", "i": track, "s": number, **more}


def mute_writes(fake):
    """The REC events that set a slot's mute (property 0 of REC_Plug_Mute)."""
    rec_plug_mute = 536878848
    return [
        e
        for e in fake.rec_events
        if e[2] == midi.REC_SetAll
        and e[0] >= rec_plug_mute
        and (e[0] - rec_plug_mute) & 0xFFFF == 0
    ]


def small_mixer(fake, inserts=4):
    """Master, a few inserts and the Current track: a request can touch every track."""
    fake.tracks = fake.tracks[: inserts + 1] + fake.tracks[-1:]


# ---- effect slots per track


def test_a_track_lists_the_slots_it_holds_on_api_46(fl46):
    f = fl46.fake
    f.tracks[2].update(n_slots=4, slots={3: "Fruity Reeverb 2"})
    f.tracks[5].update(n_slots=16, slots={15: "Fruity Limiter"})
    f.params[("m", 2, 3)] = [["Wet", 0.3, "%"]]
    f.params[("m", 5, 15)] = [["Gain", 0.5, "db"]]
    mixer = fl46.call({"o": "list", "k": "mixer", "s": 2, "n": 4, "a": 1})
    fx = {row[0]: row[6] for row in mixer["rows"]}
    assert fx[2] == "Fruity Reeverb 2" and fx[5] == "Fruity Limiter"
    plugs = fl46.call({"o": "list", "k": "plugins", "n": 50})["rows"]
    assert [(r[2], r[3]) for r in plugs if r[1] == "m"] == [(2, 3), (5, 15), (10, 0)]
    assert fl46.call(slot(5, 15, a="info"))["plugin"] == "Fruity Limiter"
    assert f.slot_overreach == []


def test_a_slot_the_track_does_not_have_is_refused_with_its_count(fl46):
    fl46.fake.tracks[2].update(n_slots=4, slots={3: "Fruity Reeverb 2"})
    fl46.fake.params[("m", 2, 3)] = [["Wet", 0.3, "%"]]
    for number in (4, 7, 24):
        with pytest.raises(FLError, match="track 2 has 4 effect slots"):
            fl46.call(slot(2, number))
    assert fl46.call(slot(2, 3))["plugin"] == "Fruity Reeverb 2"  # the last one it has
    with pytest.raises(FLError, match="no plugin there"):
        fl46.call(slot(2, 2))
    fl46.fake.tracks[3]["n_slots"] = 0
    with pytest.raises(FLError, match="track 3 has 0 effect slots"):
        fl46.call({"o": "param", "t": "mixer", "i": 3})
    with pytest.raises(FLError, match="mixer needs slot 0-3"):
        fl46.call({"o": "param", "t": "mixer", "i": 2})
    assert fl46.fake.slot_overreach == []


def test_without_the_slot_count_every_track_keeps_todays_rule(monkeypatch):
    fl = rig(monkeypatch, 37)
    assert not hasattr(midi, "HW_Dirty_Undo")
    assert fl.call({"o": "probe"})["n_slots"] == 10
    with pytest.raises(FLError, match=r"\b10\b"):
        fl.call(slot(3, 10))
    with pytest.raises(FLError, match="no plugin there"):
        fl.call(slot(3, 9))
    monkeypatch.setattr(fl.script.ui, "getVersion", lambda: "26.2.3.5000")
    assert fl.call({"o": "probe"})["n_slots"] == 25
    with pytest.raises(FLError, match="no plugin there"):
        fl.call(slot(3, 24))
    with pytest.raises(FLError, match=r"\b25\b"):
        fl.call(slot(3, 25))
    assert fl.fake.slot_asked == {}


def test_the_status_never_promises_more_slots_than_a_track_holds(fl46):
    assert fl46.call({"o": "probe"})["n_slots"] == 10
    fl46.fake.tracks[7]["n_slots"] = 6
    fl46.fake.tracks[8]["n_slots"] = 25
    assert fl46.call({"o": "probe"})["n_slots"] == 6
    fl46.fake.tracks[0]["n_slots"] = 3  # the master counts too
    assert fl46.call({"o": "probe"})["n_slots"] == 3


def test_a_big_mixer_list_asks_each_track_once(fl46):
    small_mixer(fl46.fake)
    fl46.fake.tracks[2].update(n_slots=12, slots={11: "Fruity Limiter"})
    fl46.fake.params[("m", 2, 11)] = [["Gain", 0.5, "db"]]
    out = fl46.call({"o": "summary", "inc": "mixer,plugins", "a": 1})
    assert {r[0]: r[6] for r in out["mixer"]["rows"]}[2] == "Fruity Limiter"
    assert fl46.fake.slot_asked == {0: 1, 1: 1, 2: 1, 3: 1, 4: 1}
    fl46.call({"o": "list", "k": "mixer", "n": 50, "a": 1})  # the next request asks again
    assert set(fl46.fake.slot_asked.values()) == {2}


def test_the_io_view_walks_the_slots_of_its_track(fl46):
    f = fl46.fake
    f.tracks[4].update(n_slots=14, slots={0: "Fruity Reeverb 2", 13: "Fruity Limiter"})
    f.params[("m", 4, 0)] = [["Wet", 0.3, "%"]]
    f.params[("m", 4, 13)] = [["Gain", 0.5, "db"]]
    io = fl46.call(slot(4, 13, a="io"))
    assert [row[0] for row in io["fx_slots"]] == [0, 13]
    assert f.slot_overreach == []


# ---- switching an effect on and off


def read_muted(fl, track=4, number=0):
    return fl.call(slot(track, number, a="io"))["muted"]


@pytest.fixture
def reverb(either):
    f = either.fake
    f.tracks[4]["slots"] = {0: "Fruity Reeverb 2"}
    f.params[("m", 4, 0)] = [["Wet", 0.3, "%"]]
    return either


def test_a_muted_slot_reads_as_muted_on_both_versions(reverb):
    f = reverb.fake
    assert read_muted(reverb) is False
    f.slot_ctrl[(4, 0)] = {"muted": True, "mix": 1.0, "auto": True}
    assert read_muted(reverb) is True
    io = reverb.call(slot(4, 0, a="io"))
    assert io["fx_slots"][0][2] == 1  # the column of the list says muted too
    f.slot_ctrl[(4, 0)]["muted"] = False
    assert read_muted(reverb) is False
    assert reverb.call(slot(4, 0, a="io"))["fx_slots"][0][2] == 0
    if f.api >= 46:
        assert ("get", 4, 0) in f.mute_calls  # the slot's own switch is what answers
    else:
        assert f.mute_calls == []


def test_fl_mute_switches_the_slot_the_way_the_version_allows(reverb):
    f = reverb.fake
    muted = reverb.call(slot(4, 0, p="fl:mute", v=1))["param"]
    assert muted[1:4] == ["fl:mute", 1.0, "Muted"]
    assert f.slot_ctrl[(4, 0)]["muted"] is True
    active = reverb.call(slot(4, 0, p="fl:mute", v=0))["param"]
    assert active[1:4] == ["fl:mute", 0.0, "Active"]
    assert f.slot_ctrl[(4, 0)]["muted"] is False
    if f.api >= 46:
        assert [c for c in f.mute_calls if c[0] == "set"] == [("set", 4, 0, 0), ("set", 4, 0, 1)]
        assert mute_writes(f) == []  # the slot's own switch did it: no REC event
    else:
        assert [v for _, v, _ in mute_writes(f)] == [0, 1]
        assert f.mute_calls == []


def test_a_slot_switch_that_changes_nothing_falls_back_to_the_rec_event(fl46):
    f = fl46.fake
    f.tracks[4]["slots"] = {0: "Fruity Reeverb 2"}
    f.params[("m", 4, 0)] = [["Wet", 0.3, "%"]]
    f.mute_set_stuck = True  # FL 26.2.3 before the fix of note 22979
    row = fl46.call(slot(4, 0, p="fl:mute", v=1))["param"]
    assert row[1:4] == ["fl:mute", 1.0, "Muted"]
    assert f.slot_ctrl[(4, 0)]["muted"] is True
    assert ("set", 4, 0, 0) in f.mute_calls  # it tried the switch first
    assert [v for _, v, _ in mute_writes(f)] == [0]
    # asking for what the slot already is needs no fallback
    row = fl46.call(slot(4, 0, p="fl:mute", v=1))["param"]
    assert row[3] == "Muted"
    assert len(mute_writes(f)) == 1


def test_the_slot_switch_is_read_back_after_it_is_written(fl46):
    f = fl46.fake
    f.tracks[4]["slots"] = {0: "Fruity Reeverb 2"}
    f.params[("m", 4, 0)] = [["Wet", 0.3, "%"]]
    fl46.call(slot(4, 0, p="fl:mute", v=1))
    assert [c[0] for c in f.mute_calls[:2]] == ["set", "get"]


# ---- changes FL reports


@pytest.fixture
def feed(either):
    now = [1000.0]
    either.script._clock = lambda: now[0]
    either.now = now
    either.changes = lambda since=0: either.call({"o": "changes", "since": since})
    return either


def test_undo_and_graph_editor_reports_are_edits_by_hand_when_midi_names_them(feed):
    feed.script.OnRefresh(UNDO)
    if feed.fake.api >= 46:
        assert feed.changes() == {"e": 1, "areas": ["undo"]}
        feed.now[0] += 5
        feed.script.OnRefresh(GRAPH_EDITOR)
        assert feed.changes(1) == {"e": 2, "areas": ["graph"]}
    else:
        assert feed.changes() == {"e": 0}  # midi has no such flag: nothing to tell
        feed.script.OnRefresh(GRAPH_EDITOR)
        assert feed.changes() == {"e": 0}


def test_the_undo_history_is_not_named_beside_the_edit_that_made_it(feed):
    feed.script.OnDirtyMixerTrack(3)
    feed.script.OnRefresh(MIXER_CONTROLS | UNDO)
    assert feed.changes() == {"e": 1, "mixer": [3]}
    feed.now[0] += 5
    feed.script.OnRefresh(UNDO | GRAPH_EDITOR)
    expected = {"e": 2, "areas": ["graph"]} if feed.fake.api >= 46 else {"e": 1}
    assert feed.changes(1) == expected


def test_the_scripts_own_edits_do_not_come_back_as_edits_by_hand(feed):
    feed.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    feed.now[0] += 0.1  # FL reports the write a moment later, undo history and graph editor too
    feed.script.OnDirtyMixerTrack(3)
    feed.script.OnRefresh(MIXER_CONTROLS | UNDO | GRAPH_EDITOR)
    assert feed.changes() == {"e": 0}
    feed.now[0] += 2.0
    feed.script.OnRefresh(UNDO)  # the user's own undo, long after
    expected = {"e": 1, "areas": ["undo"]} if feed.fake.api >= 46 else {"e": 0}
    assert feed.changes() == expected


# ---- api.json and the version sort


def test_the_api_reference_has_what_version_46_documents():
    api = server._api()
    names = {m: server._api_names(lines) for m, lines in api.items()}
    assert {
        "getSlotCount",
        "getPluginMuteState",
        "setPluginMuteState",
        "getInputCount",
        "getInputName",
        "getTrackInput",
        "setTrackInput",
    } <= names["mixer"]
    assert {"setNoteFeedback", "getPlayingNotes"} <= names["channels"]
    assert {"PAD_Empty", "PAD_Muted"} <= names["midi"]
    assert "PAD_Empty=3" in api["midi"] and "PAD_Muted=4" in api["midi"]
    assert "getSlotCount(index:int)->int" in api["mixer"]
    assert "getPluginMuteState(index:int, plugIndex:int)->int" in api["mixer"]
    assert "setPluginMuteState(index:int, plugIndex:int, value:int=-1)" in api["mixer"]
    assert "getInputCount()->int" in api["mixer"]
    assert "getInputName(input:int)->str" in api["mixer"]
    assert "getTrackInput(index:int)->int" in api["mixer"]
    assert "setTrackInput(index:int, input:int)" in api["mixer"]
    assert "setNoteFeedback(index:int, value:int=1, useGlobalIndex:bool=False)" in api["channels"]
    assert (
        "getPlayingNotes(index:int, useGlobalIndex:bool=False)->tuple[tuple[int, int], ...]"
        in api["channels"]
    )


def test_fl_26_sorts_above_the_year_named_versions():
    names = ["FL Studio 9", "FL Studio 2024", "FL Studio 25", "FL Studio 26"]
    ranked = sorted(names, key=paths.fl_version_sort_key, reverse=True)
    assert ranked == ["FL Studio 26", "FL Studio 25", "FL Studio 2024", "FL Studio 9"]
    # this PC: the registry key says 26 and the folder 2026, both the same release
    key = paths.fl_version_sort_key
    assert key("FL Studio 2026")[0] == key("FL Studio 26")[0]
    assert key("FL Studio 2026") > key("FL Studio 2024")
    assert key("FL Studio 2024")[0] > key("FL Studio 21")[0]
    assert paths.fl_version_sort_key("FL Studio 20") > paths.fl_version_sort_key("FL Studio 12")
    assert paths.fl_version_sort_key("FL Studio")[0] == 0
