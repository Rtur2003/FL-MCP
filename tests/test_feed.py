"""The change feed: what was edited by hand in FL, told apart from what the bridge wrote."""

import json

import pytest
from mcp import Client

from fl_mcp import server

LEDS, MIXER_CONTROLS, NAMES_FLAG, PATTERNS, UNDO = 256, 4, 16384, 1024, 131072
CE_RENAME, CE_SELECT = 3, 4


@pytest.fixture
def feed(fl, monkeypatch):
    """The FL fake with a clock the test moves by hand."""
    now = [1000.0]
    monkeypatch.setattr(fl.script, "_clock", lambda: now[0])
    fl.now = now
    fl.changes = lambda since=0: fl.call({"o": "changes", "since": since})
    return fl


def test_a_hand_edit_is_reported_with_its_index(feed):
    assert feed.changes() == {"e": 0}
    feed.script.OnDirtyMixerTrack(3)
    feed.script.OnRefresh(MIXER_CONTROLS)
    assert feed.changes() == {"e": 1, "mixer": [3]}
    assert feed.call({"o": "status"})["ce"] == 1


def test_the_bridge_does_not_report_its_own_writes(feed):
    feed.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    feed.now[0] += 0.1  # FL reports the write a moment later
    feed.script.OnDirtyMixerTrack(3)
    feed.script.OnRefresh(MIXER_CONTROLS | UNDO)
    assert feed.changes() == {"e": 0}
    assert feed.call({"o": "changes", "raw": 1})["reports"] == [2, 2, 100]
    feed.now[0] += 2.0  # long after: this one is the user's
    feed.script.OnDirtyMixerTrack(5)
    assert feed.changes() == {"e": 1, "mixer": [5]}


def test_reading_does_not_hide_what_the_user_does_next(feed):
    feed.fake.enable_history()
    feed.call({"o": "status"})
    feed.call({"o": "list", "k": "mixer", "s": 0, "n": 5, "a": 0})
    feed.call({"o": "undo"})
    feed.script.OnDirtyMixerTrack(2)
    assert feed.changes()["mixer"] == [2]


def test_a_reader_gets_only_what_is_new_to_it(feed):
    feed.script.OnDirtyMixerTrack(1)
    feed.now[0] += 0.1  # the same drag
    feed.script.OnDirtyMixerTrack(1)
    assert feed.changes()["e"] == 1
    feed.now[0] += 5
    feed.script.OnDirtyChannel(2, CE_RENAME)
    feed.script.OnRefresh(NAMES_FLAG)
    assert feed.changes(0) == {"e": 2, "mixer": [1], "channels": [2], "areas": ["names"]}
    assert feed.changes(1) == {"e": 2, "channels": [2], "areas": ["names"]}
    assert feed.changes(2) == {"e": 2}


def test_selection_and_meters_are_not_edits(feed):
    feed.script.OnDirtyChannel(1, CE_SELECT)
    feed.script.OnRefresh(LEDS | 1 | 32 | 64 | UNDO)
    assert feed.changes() == {"e": 0}
    feed.script.OnRefresh(PATTERNS)
    feed.script.OnDirtyMixerTrack(-1)  # FL's way of saying "all of them"
    assert feed.changes() == {"e": 1, "mixer": "some", "areas": ["patterns"]}


def test_a_tempo_changed_by_hand_is_noticed_and_one_set_by_the_bridge_is_not(feed):
    feed.call({"o": "status"})
    feed.call({"o": "tr", "a": "tempo", "v": 128})
    feed.now[0] += 5
    assert feed.call({"o": "status"})["ce"] == 0
    feed.fake.bpm = 150.0  # the user typed a tempo in FL
    assert feed.call({"o": "status"})["ce"] == 1
    assert feed.changes() == {"e": 1, "areas": ["tempo"]}
    assert feed.call({"o": "status"})["ce"] == 1


def test_loading_another_project_forgets_the_journal(feed):
    feed.fake.enable_history()
    feed.call({"o": "undo", "a": "mark"})
    feed.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": "BASS"}})
    assert feed.call({"o": "undo"})["rows"]
    feed.script.OnDirtyMixerTrack(4)
    feed.script.OnProjectLoad(0)  # loading started: nothing to say yet
    assert feed.call({"o": "undo"})["rows"]
    feed.script.OnProjectLoad(100)
    assert feed.call({"o": "undo"})["rows"] == []
    assert feed.changes() == {"e": 1, "areas": ["project"]}


def test_without_a_clock_nothing_is_claimed(fl, monkeypatch):
    monkeypatch.setattr(fl.script, "_clock", None)
    fl.script.OnDirtyMixerTrack(3)
    fl.script.OnRefresh(MIXER_CONTROLS)
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    assert fl.call({"o": "changes", "raw": 1}) == {
        "e": 0,
        "flags": 4,
        "clock": False,
        "reports": [0, 0, 0],
        "late": [],
    }


def test_a_handler_never_raises_into_fl(feed):
    feed.script.OnRefresh("x")
    feed.script.OnDirtyMixerTrack(None)
    feed.script.OnDirtyChannel("a", "b")
    feed.script.OnProjectLoad(None)
    assert feed.changes() == {"e": 0}


# ---- through the server


@pytest.fixture
def wired(feed, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "bridge", feed.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setitem(server._FEED, "epoch", None)
    return feed


async def status():
    async with Client(server.mcp) as client:
        result = await client.call_tool("fl_status", {})
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


@pytest.mark.anyio
async def test_status_reports_hand_edits_once(wired):
    wired.script.OnDirtyMixerTrack(9)  # before the first look: not this reader's business
    first = await status()
    assert "changed" not in first and "ce" not in first
    wired.now[0] += 5
    wired.script.OnDirtyMixerTrack(3)
    wired.fake.bpm = 150.0
    second = await status()
    assert second["changed"]["mixer"] == [3] and second["changed"]["areas"] == ["tempo"]
    assert "read these again" in second["changed"]["note"]
    assert "changed" not in await status()


@pytest.mark.anyio
async def test_status_ignores_its_own_edits_and_a_restarted_script(wired):
    await status()
    async with Client(server.mcp) as client:
        await client.call_tool("fl_set", {"kind": "mixer", "index": 3, "volume": 0.4})
    wired.now[0] += 0.05
    wired.script.OnDirtyMixerTrack(3)
    assert "changed" not in await status()
    wired.now[0] += 5
    wired.script.OnDirtyMixerTrack(4)
    assert (await status())["changed"]["mixer"] == [4]
    wired.script._feed.update({"e": 0, "at": {}})  # FL was restarted: the count starts over
    assert "changed" not in await status()
    wired.now[0] += 5
    wired.script.OnDirtyMixerTrack(6)
    assert (await status())["changed"]["mixer"] == [6]


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_reading_the_open_pattern_is_a_read_and_reading_another_is_not(feed):
    feed.call({"o": "steps", "c": 0, "p": 0, "n": 16, "clear": 0, "on": [], "off": []})
    feed.call({"o": "ui", "a": "win", "w": "mixer", "v": "?"})
    feed.script.OnDirtyMixerTrack(2)
    assert feed.changes() == {"e": 1, "mixer": [2]}
    feed.now[0] += 5
    feed.call({"o": "steps", "c": 0, "p": 2, "n": 16})  # FL jumps to pattern 2 for this
    feed.script.OnRefresh(PATTERNS)
    assert feed.changes(1) == {"e": 1}


def test_a_late_report_is_kept_with_the_write_it_followed(feed):
    """For the self-test: which of the server's own writes FL reported after the window."""
    feed.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    feed.now[0] += 0.9
    feed.script.OnDirtyMixerTrack(3)
    assert feed.call({"o": "changes", "raw": 1})["late"] == [["mixer:3", 900, "set mixer"]]


def test_the_host_can_hold_the_feed_while_it_drives_fl_itself(feed):
    """A plugin load goes through FL's own browser and menus and takes seconds."""
    feed.call({"o": "changes", "hold": 20})
    feed.now[0] += 6.0
    feed.script.OnDirtyMixerTrack(3)
    feed.script.OnRefresh(MIXER_CONTROLS | NAMES_FLAG)
    assert feed.changes() == {"e": 0}
    feed.call({"o": "changes", "hold": 1})  # done: a moment for FL's last reports
    feed.now[0] += 0.5
    feed.script.OnRefresh(PATTERNS)
    assert feed.changes() == {"e": 0}
    feed.now[0] += 1.0
    feed.script.OnDirtyMixerTrack(4)
    assert feed.changes() == {"e": 1, "mixer": [4]}
    feed.call({"o": "changes", "hold": 9999})  # a host that dies must not blind the feed
    feed.now[0] += 31
    feed.script.OnDirtyMixerTrack(5)
    assert feed.changes(1)["mixer"] == [5]


def test_what_fl_reports_right_after_a_project_load_is_the_load(feed):
    """Measured on FL Studio 25.2.5: names and channels are reported after a project opens."""
    feed.script.OnProjectLoad(100)
    feed.now[0] += 1.0
    feed.script.OnRefresh(NAMES_FLAG)
    feed.script.OnDirtyChannel(0, CE_RENAME)
    assert feed.changes() == {"e": 1, "areas": ["project"]}
    feed.now[0] += 5
    feed.script.OnDirtyMixerTrack(2)
    assert feed.changes(1) == {"e": 2, "mixer": [2]}


def test_a_write_through_fls_own_windows_may_be_reported_later(feed):
    """A browser step was reported 723 ms later, past the window of an ordinary write."""
    feed.call({"o": "ui", "a": "win", "w": "mixer", "v": "show"})
    feed.now[0] += 0.75
    feed.script.OnRefresh(PATTERNS)
    assert feed.changes() == {"e": 0}
    feed.now[0] += 1.0
    feed.script.OnRefresh(PATTERNS)
    assert feed.changes() == {"e": 1, "areas": ["patterns"]}


def test_a_drag_that_goes_on_after_a_reader_looked_still_reaches_that_reader(feed):
    """A fader is dragged while fl_status or the Studio window polls: the end must arrive."""
    feed.script.OnDirtyMixerTrack(3)
    assert feed.call({"o": "status"})["ce"] == 1  # the reader now holds epoch 1
    feed.now[0] += 0.1  # the same drag, still inside one burst
    feed.script.OnDirtyMixerTrack(3)
    assert feed.changes(1) == {"e": 2, "mixer": [3]}
    feed.now[0] += 0.1
    feed.script.OnDirtyMixerTrack(3)
    assert feed.changes(2) == {"e": 3, "mixer": [3]}


def test_a_tempo_set_by_hand_just_before_a_write_is_still_a_hand_edit(feed):
    feed.call({"o": "status"})
    feed.fake.bpm = 150.0  # typed in FL
    feed.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})  # no read in between
    assert feed.changes() == {"e": 1, "areas": ["tempo"]}
    feed.call({"o": "tr", "a": "tempo", "v": 128})  # the bridge's own tempo is not one
    feed.now[0] += 5
    assert feed.changes(1) == {"e": 1}


def test_a_tempo_that_moves_while_the_song_plays_is_not_a_hand_edit(feed):
    """Tempo automation: every poll would otherwise report a change made by hand."""
    feed.call({"o": "status"})
    feed.fake.playing = True
    for bpm in (141.0, 143.5, 147.0):
        feed.fake.bpm = bpm
        assert feed.call({"o": "status"})["ce"] == 0
    feed.fake.playing = False
    assert feed.call({"o": "status"})["ce"] == 0
    feed.fake.bpm = 120.0  # stopped: this one is the user's
    assert feed.call({"o": "status"})["ce"] == 1


def test_ending_a_hold_does_not_cut_short_what_a_project_load_still_reports(feed):
    """fl_desk opens a project: the host's last short hold must not end the load's window."""
    feed.call({"o": "changes", "hold": 8})
    feed.now[0] += 2.0
    feed.script.OnProjectLoad(100)
    feed.call({"o": "changes", "hold": 1.5})  # the host is done
    feed.now[0] += 2.5  # past the host's 1.5 s, inside the load's 3 s
    feed.script.OnRefresh(NAMES_FLAG)
    feed.script.OnDirtyChannel(0, CE_RENAME)
    assert feed.changes() == {"e": 1, "areas": ["project"]}
    feed.now[0] += 2.0
    feed.script.OnDirtyMixerTrack(2)
    assert feed.changes(1) == {"e": 2, "mixer": [2]}


def test_a_raw_call_that_only_reads_does_not_hide_a_hand_edit(feed):
    feed.call({"o": "call", "c": [["mixer.getTrackVolume", 3], ["mixer.trackCount"]]})
    feed.script.OnDirtyMixerTrack(2)
    assert feed.changes() == {"e": 1, "mixer": [2]}
    feed.now[0] += 5
    feed.call({"o": "call", "c": [["mixer.getTrackVolume", 3], ["mixer.setTrackVolume", 3, 0.5]]})
    feed.script.OnDirtyMixerTrack(3)  # FL's echo of the write in that batch
    assert feed.changes(1) == {"e": 1}


@pytest.mark.anyio
async def test_edits_are_reported_later_when_fl_did_not_answer(wired, monkeypatch):
    await status()
    wired.now[0] += 5
    wired.script.OnDirtyMixerTrack(3)
    ask = server._fl

    async def silent(req, *args, **kwargs):
        if req.get("o") == "changes":
            raise server.ToolError("no answer")
        return await ask(req, *args, **kwargs)

    monkeypatch.setattr(server, "_fl", silent)
    assert "changed" not in await status()
    monkeypatch.setattr(server, "_fl", ask)
    assert (await status())["changed"]["mixer"] == [3]
