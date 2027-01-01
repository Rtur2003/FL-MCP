"""File transfer between the bridge and the FL script, the undo journal and the live API list."""

import json

import pytest

from fl_mcp import bridge as b
from fl_mcp import server
from fl_mcp.bridge import FLError
from tests.test_server import run

LONG = {"o": "list", "k": "mixer", "s": 0, "n": 120, "a": 1}


@pytest.fixture
def boxed(fl, monkeypatch, tmp_path):
    """The FL fake with a folder the script and the bridge can both write to."""
    monkeypatch.setenv("FL_MCP_BOX", str(tmp_path))
    fl.box = tmp_path
    fl.ccs = []
    fl.bridge.tamper = lambda cc, value: (fl.ccs.append(cc), (cc, value))[1]
    return fl


def test_files_stay_off_when_the_script_cannot_write(fl):
    assert "box" not in fl.call({"o": "ping"})
    assert fl.call({"o": "status"})["bpm"] == 140.0
    assert fl.bridge.box is None
    assert fl.call({"o": "diag"})["files"] == "off: switched off"


def test_files_stay_off_in_a_folder_fl_cannot_write_to(fl, boxed, monkeypatch):
    def refuse(*_args, **_kw):
        raise PermissionError("read-only folder")

    monkeypatch.setattr(fl.script, "open", refuse, raising=False)
    assert "box" not in fl.call({"o": "ping"})
    assert fl.bridge.box is None and len(fl.call(LONG)["rows"]) == 120
    assert "read-only folder" in fl.call({"o": "diag"})["files"]


def test_a_long_answer_travels_as_a_file(fl, boxed):
    got = fl.call(LONG)
    assert fl.bridge.box == str(boxed.box) and len(got["rows"]) == 120
    assert (boxed.box / b.BOX_OUT).stat().st_size > 4000
    assert boxed.ccs.count(b.DATA) < 400  # the handshake and a pointer, not the rows

    fl.bridge.box = None  # the same request over MIDI alone gives the same rows
    boxed.ccs.clear()
    assert fl.call(LONG) == got and boxed.ccs.count(b.DATA) > 4000


def test_a_folder_without_the_script_is_not_trusted(fl, boxed, monkeypatch, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.setattr(fl.script, "_box", {"dir": str(elsewhere), "tried": True, "why": ""})
    assert fl.call(LONG)["max"] == 125
    assert fl.bridge.box is None and not list(elsewhere.iterdir())


def test_short_answers_stay_on_midi(fl, boxed):
    fl.call({"o": "status"})
    (boxed.box / b.BOX_OUT).write_bytes(b"stale")
    assert fl.call({"o": "call", "c": [["mixer.getTrackName", 10]]}) == ["Drums"]
    assert (boxed.box / b.BOX_OUT).read_bytes() == b"stale"


def test_a_request_over_the_midi_limit_goes_as_a_file(fl, boxed):
    calls = [["mixer.getTrackName", i % 100] for i in range(1500)]
    assert len(b.dumps({"o": "call", "c": calls})) > b.MAX_REQ
    names = fl.call({"o": "call", "c": calls})
    assert len(names) == 1500 and names[10] == "Drums"
    assert json.loads((boxed.box / b.BOX_IN).read_bytes())["fb"] == 1


def test_an_unreadable_file_answer_is_asked_again_over_midi(fl, boxed):
    want = fl.call(LONG)
    fl.bridge.close()
    fl.call({"o": "status"})

    def spoil(cc, value):
        if cc == b.BEGIN:
            (boxed.box / b.BOX_OUT).write_bytes(b"{}")
        return cc, value

    fl.bridge.tamper = spoil
    assert fl.call(LONG) == want
    assert fl.bridge.box is None  # the rest of the session stays on MIDI
    fl.bridge.tamper = None
    assert fl.call(LONG) == want


def test_an_answer_too_long_for_midi_is_not_run_twice_when_its_file_is_lost(fl, boxed):
    calls = [["mixer.getTrackName", i % 100] for i in range(1500)]
    fl.call({"o": "status"})

    def spoil(cc, value):
        if cc == b.BEGIN:
            (boxed.box / b.BOX_OUT).write_bytes(b"{}")
        return cc, value

    before = fl.call({"o": "diag"})["n"]
    fl.bridge.tamper = spoil
    with pytest.raises(FLError, match="too long for MIDI.*the request did run"):
        fl.call({"o": "call", "c": calls})
    fl.bridge.tamper = None
    # the batch, the request to say it again and this diag: nothing was sent twice
    assert fl.call({"o": "diag"})["n"] == before + 3


def test_asking_again_with_nothing_to_repeat_is_an_error_not_a_crash(fl):
    fl.call({"o": "status"})
    fl.script._last["full"] = b""
    with pytest.raises(FLError, match="no answer to repeat"):
        fl.bridge._roundtrip(b.dumps({"o": "again"}), None)


def test_a_file_frame_that_does_not_match_its_file_is_refused(fl, boxed):
    fl.call({"o": "status"})
    (boxed.box / b.BOX_IN).write_bytes(b'{"o":"tr","a":"play"}')
    with pytest.raises(FLError, match="bad file frame"):
        fl.bridge._roundtrip(b.dumps({"o": "box", "n": 21, "d": ["c", 1]}), None)
    assert fl.fake.playing is False


def test_the_checksum_falls_back_to_the_frame_sums_without_zlib(fl, boxed, monkeypatch):
    monkeypatch.setattr(fl.script, "_crc32", None)
    assert fl.call({"o": "ping"})["sum"] == "s"
    fl.bridge.close()
    assert len(fl.call(LONG)["rows"]) == 120 and fl.bridge._sum == "s"
    assert b.digest(b"abc", "s") == ["s", *b.sums(b"abc")]


# ---------------------------------------------------------------- undo journal


def test_edits_are_journaled_and_rolled_back_to_a_checkpoint(fl):
    fl.fake.enable_history()
    mark = fl.call({"o": "undo", "a": "mark"})["mark"]
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": "BASS", "color": "#FF7A2F"}})
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.3, "mute": 1}})
    track = fl.fake.tracks[3]
    assert (track["vol"], track["name"], track["mute"]) == (0.3, "BASS", 1)

    hist = fl.call({"o": "undo"})
    assert [r[1] for r in hist["rows"]] == ["mark", "set mixer 3", "set mixer 3", "set mixer 3"]
    assert all(r[4] == 0 for r in hist["rows"]) and hist["pos"] == hist["count"]

    back = fl.call({"o": "undo", "a": "to"})
    assert back["to"] == mark and back["pos"] == 0 and back["moved"] == hist["pos"]
    # FL's undo brought the level back; the name, colour and mute came from the journal
    assert back["restored"] == 3
    # a track that had FL's default label goes back to unnamed, not to a name that looks like it
    assert (track["vol"], track["name"], track["mute"], track["color"]) == (0.8, "", 0, 0)
    assert fl.call({"o": "call", "c": [["mixer.getTrackName", 3]]}) == ["Insert 3"]
    assert [r[4] for r in back["rows"]] == [0, 1, 1, 1]


def test_rollback_gives_a_named_coloured_track_its_own_name_and_colour(fl):
    fl.fake.enable_history()
    fl.fake.tracks[10]["color"] = 0xE04A4A
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "set", "k": "mixer", "i": 10, "p": {"name": "BUS", "color": "#2CC878"}})
    assert fl.fake.tracks[10]["color"] == 0x2CC878  # 0xRRGGBB, as FL takes it
    assert fl.call({"o": "undo", "a": "to"})["restored"] == 2
    assert (fl.fake.tracks[10]["name"], fl.fake.tracks[10]["color"]) == ("Drums", 0xE04A4A)


def test_rollback_restores_a_channel_name(fl):
    fl.fake.enable_history()
    name = [["channels.getChannelName", 0, True]]
    was = fl.call({"o": "call", "c": name})
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "set", "k": "channel", "i": 0, "p": {"name": "Renamed"}})
    assert fl.call({"o": "call", "c": name}) == ["Renamed"]
    assert fl.call({"o": "undo", "a": "to"})["restored"] == 1
    assert fl.call({"o": "call", "c": name}) == was


def test_redo_brings_the_names_back_with_the_levels(fl):
    fl.fake.enable_history()
    track = fl.fake.tracks[3]
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5, "name": "BASS"}})
    back = fl.call({"o": "undo", "a": "to"})
    assert (track["vol"], track["name"]) == (0.8, "") and [r[4] for r in back["rows"]] == [0, 1]

    again = fl.call({"o": "undo", "a": "forward", "n": back["moved"]})
    assert again["moved"] == back["moved"] and again["restored"] == 1
    assert (track["vol"], track["name"]) == (0.5, "BASS")
    assert [r[4] for r in again["rows"]] == [0, 0]
    # the entry is live again, so it can be rolled back a second time
    assert fl.call({"o": "undo", "a": "to"})["restored"] == 1 and track["name"] == ""

    fl.call({"o": "tr", "a": "redo", "v": back["moved"]})  # the transport action does the same
    assert (track["vol"], track["name"]) == (0.5, "BASS")


def test_a_request_that_fails_half_way_can_still_be_taken_back(fl):
    fl.fake.enable_history()
    fl.call({"o": "undo", "a": "mark"})
    steps = [
        {"o": "set", "k": "mixer", "i": 3, "p": {"name": "HALF"}},
        {"o": "set", "k": "mixer", "i": 9999, "p": {"name": "nowhere"}},
    ]
    with pytest.raises(FLError, match="step 1"):
        fl.call({"o": "batch", "s": steps})
    assert fl.fake.tracks[3]["name"] == "HALF"
    assert fl.call({"o": "undo", "a": "to"})["restored"] == 1
    assert fl.fake.tracks[3]["name"] == ""


@pytest.mark.parametrize("ring", [True, False])
def test_a_full_undo_history_moves_the_journal_with_it(fl, monkeypatch, ring):
    fl.fake.enable_history(cap=6)
    if not ring:  # an FL without the ring index: the script counts its own undo points
        monkeypatch.setattr(fl.script.general, "getUndoHistoryPos", lambda: None)
    first = fl.call({"o": "undo", "a": "mark"})["mark"]
    for n in range(5):
        fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": f"N{n}"}})
    mark = fl.call({"o": "undo", "a": "mark"})["mark"]
    for n in range(4):  # the history holds 6: three of these push an old entry out
        fl.call({"o": "set", "k": "mixer", "i": 4, "p": {"name": f"M{n}"}})
    hist = fl.call({"o": "undo"})
    assert hist["count"] == 6 and hist["pos"] == 6
    assert [r[2:4] for r in hist["rows"]][-5:] == [[2, 2], [2, 3], [3, 4], [4, 5], [5, 6]]

    back = fl.call({"o": "undo", "a": "to"})
    # one name was changed four times: it is written once, as the first change found it
    assert (back["to"], back["moved"], back["restored"]) == (mark, 4, 1)
    assert (fl.fake.tracks[3]["name"], fl.fake.tracks[4]["name"]) == ("N4", "")
    with pytest.raises(FLError, match="no such journal entry"):  # FL no longer holds that one
        fl.call({"o": "undo", "a": "to", "n": first})


def test_edits_made_in_fl_while_the_history_is_full_are_followed(fl):
    fl.fake.enable_history(cap=10)
    for n in range(12):
        fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": f"N{n}"}})
    mark = fl.call({"o": "undo", "a": "mark"})["mark"]
    for _ in range(2):  # the user works in FL: two entries the script did not make
        fl.fake.general_saveUndo("by hand", 0, 0)
    fl.call({"o": "set", "k": "mixer", "i": 4, "p": {"name": "Z"}})
    back = fl.call({"o": "undo", "a": "to"})
    # the history is one line: going back to the mark passes the two entries made by hand
    assert (back["to"], back["moved"], back["restored"]) == (mark, 3, 1)
    assert (fl.fake.tracks[3]["name"], fl.fake.tracks[4]["name"]) == ("N11", "")


def test_a_new_branch_after_steps_back_keeps_the_earlier_entries(fl):
    fl.fake.enable_history(cap=10)
    for n in range(12):  # fills the history and wraps the ring index round to 3
        fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": f"N{n}"}})
    back = fl.call({"o": "undo", "a": "back", "n": 5})  # further back than the ring index is high
    assert back["moved"] == 5 and fl.fake.tracks[3]["name"] == "N6"
    fl.call({"o": "set", "k": "mixer", "i": 5, "p": {"name": "branch"}})
    hist = fl.call({"o": "undo"})
    assert hist["rows"][-1][1:4] == ["set mixer 5", 5, 6] and hist["rows"][-2][2:4] == [4, 5]
    assert fl.call({"o": "undo", "a": "to", "n": hist["rows"][-2][0]})["moved"] == 2
    assert (fl.fake.tracks[3]["name"], fl.fake.tracks[5]["name"]) == ("N5", "")


def test_the_journal_is_dropped_when_positions_can_no_longer_be_known(fl):
    fl.fake.enable_history(cap=10)
    fl.call({"o": "undo", "a": "mark"})
    for n in range(8):
        fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": f"N{n}"}})
    for _ in range(4):  # made in FL, and the ring index wraps: how many is not knowable
        fl.fake.general_saveUndo("by hand", 0, 0)
    assert fl.call({"o": "undo"})["rows"] == []
    with pytest.raises(FLError, match="no such journal entry"):
        fl.call({"o": "undo", "a": "to"})
    assert fl.fake.tracks[3]["name"] == "N7"  # refused, not walked to the wrong place


def test_rollback_says_when_fl_stops_short(fl, monkeypatch):
    fl.fake.enable_history()
    fl.call({"o": "undo", "a": "mark"})
    for n in range(3):
        fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"name": f"N{n}"}})
    steps = [0]

    def stuck():  # FL refuses to step past the second entry
        steps[0] += 1
        return fl.fake._hist_step(1) if steps[0] <= 2 else 0

    monkeypatch.setattr(fl.script.general, "undoUp", stuck)
    back = fl.call({"o": "undo", "a": "to"})
    assert back["moved"] == 2 and "1 steps short" in back["note"]
    assert fl.fake.tracks[3]["name"] == "N0"  # only what was really undone is put back


def test_rollback_to_an_entry_undoes_it_and_what_followed(fl):
    fl.fake.enable_history()
    fl.call({"o": "set", "k": "mixer", "i": 1, "p": {"volume": 0.6}})
    second = fl.call({"o": "set", "k": "mixer", "i": 2, "p": {"volume": 0.4}})
    assert second["vol"] == 0.4
    fl.call({"o": "set", "k": "mixer", "i": 2, "p": {"name": "PAD"}})
    rows = fl.call({"o": "undo"})["rows"]
    fl.call({"o": "undo", "a": "to", "n": rows[1][0]})
    assert fl.fake.tracks[1]["vol"] == 0.6  # the first edit stays
    assert fl.fake.tracks[2]["vol"] == 0.8 and fl.fake.mixer_getTrackName(2) == "Insert 2"

    # a new edit replaces what was undone; an undone entry cannot be a target again
    fl.call({"o": "set", "k": "mixer", "i": 4, "p": {"pan": -0.5}})
    assert [r[1] for r in fl.call({"o": "undo"})["rows"]] == ["set mixer 1", "set mixer 4"]
    with pytest.raises(FLError, match="no such journal entry"):
        fl.call({"o": "undo", "a": "to", "n": rows[2][0]})


def test_a_mute_changed_twice_comes_back_as_it_was(fl):
    """FL Studio 25.2.5 answers a read in the same tick with what it held before the tick and
    takes a mute write as one pending flip against that, so each value is written once."""
    fake = fl.fake
    fake.enable_history()
    shown, flips = {}, set()

    def muted(index):
        return bool(shown.setdefault(index, fake.tracks[index]["mute"]))

    def mute(index, value):
        if value == -1 or bool(value) != muted(index):
            flips.add(index)

    def call(req):  # one request is one tick
        out = fl.call(req)
        for index in flips:
            fake.tracks[index]["mute"] = 1 - fake.tracks[index]["mute"]
        flips.clear()
        shown.clear()
        return out

    fake.mixer_isTrackMuted, fake.mixer_muteTrack = muted, mute
    call({"o": "undo", "a": "mark"})
    for only in (3, 2, 4):  # three tracks soloed in turn by muting the others
        for t in (1, 2, 3, 4, 5):
            call({"o": "set", "k": "mixer", "i": t, "p": {"mute": int(t != only)}})
    assert [fake.tracks[t]["mute"] for t in (1, 2, 3, 4, 5)] == [1, 1, 1, 0, 1]
    back = call({"o": "undo", "a": "to"})
    assert [fake.tracks[t]["mute"] for t in (1, 2, 3, 4, 5)] == [0, 0, 0, 0, 0]
    assert back["restored"] == 4  # track 4 is as it was at the checkpoint already

    call({"o": "undo", "a": "forward", "n": back["moved"]})
    assert [fake.tracks[t]["mute"] for t in (1, 2, 3, 4, 5)] == [1, 1, 1, 0, 1]


def test_a_mute_fl_lost_is_written_again(fl, monkeypatch):
    """Mute then unmute inside the time FL takes to show a mute: FL judges the second write
    against the old state and drops it. The script remembers what it wrote and settles it."""
    fake, script = fl.fake, fl.script
    now = [100.0]
    monkeypatch.setattr(script, "_clock", lambda: now[0])
    pending = {}  # what FL will show once its own cycle has run

    def mute(index, value):
        if bool(value) != bool(fake.tracks[index]["mute"]):  # judged against what it shows
            pending[index] = 1 - fake.tracks[index]["mute"]

    def fl_cycle():
        for index, value in pending.items():
            fake.tracks[index]["mute"] = value
        pending.clear()

    monkeypatch.setattr(script.mixer, "muteTrack", mute)
    assert fl.call({"o": "set", "k": "mixer", "i": 2, "p": {"mute": 1}})["mute"] == 1
    assert fake.tracks[2]["mute"] == 0  # FL has not shown it yet, the answer is what was written
    now[0] += 0.03
    assert fl.call({"o": "set", "k": "mixer", "i": 2, "p": {"mute": 0}})["mute"] == 0  # lost
    fl_cycle()
    assert fake.tracks[2]["mute"] == 1  # the first write landed, the second did not
    script.OnIdle()  # too early to tell
    assert fake.tracks[2]["mute"] == 1
    now[0] += 0.2
    script.OnIdle()
    fl_cycle()
    assert fake.tracks[2]["mute"] == 0
    now[0] += 0.2
    script.OnIdle()
    assert script._mutes == {}

    # the checkpoint sees the mute the script wrote, not the one FL still shows
    fake.enable_history()
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"mute": 1}})
    now[0] += 0.03
    fl.call({"o": "set", "k": "mixer", "i": 3, "p": {"mute": 0}})
    fl_cycle()
    now[0] += 0.2
    script.OnIdle()
    fl_cycle()
    assert fake.tracks[3]["mute"] == 0
    now[0] += 1.0
    script.OnIdle()
    assert fl.call({"o": "undo", "a": "to"})["restored"] == 0 and fake.tracks[3]["mute"] == 0

    # a mute sent as a plain call (hearing tracks one at a time does) lands the same way
    fl.call({"o": "call", "c": [["mixer.muteTrack", 4, 1]]})
    now[0] += 0.03
    fl.call({"o": "call", "c": [["mixer.muteTrack", 4, 0]]})
    fl_cycle()
    assert fake.tracks[4]["mute"] == 1
    now[0] += 0.2
    script.OnIdle()
    fl_cycle()
    assert fake.tracks[4]["mute"] == 0

    # a mute still waiting does not follow the user into the next project
    fl.call({"o": "set", "k": "mixer", "i": 5, "p": {"mute": 1}})
    assert 5 in script._mutes
    script.OnProjectLoad(script._PL_OK)
    assert script._mutes == {}


def test_rollback_restores_the_step_grid(fl):
    fl.fake.enable_history()
    fl.call({"o": "steps", "c": 0, "on": [0, 4]})
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "steps", "c": 0, "on": [8, 12], "off": [4]})
    fl.call({"o": "grid", "c": 1, "p": 1, "g": "..z...z."})
    assert fl.call({"o": "steps", "c": 0})["on"] == [0, 8, 12]
    assert fl.call({"o": "steps", "c": 1})["on"] == [2, 6]

    back = fl.call({"o": "undo", "a": "to"})
    assert back["restored"] == 5  # three steps on channel 0, two on channel 1
    assert fl.call({"o": "steps", "c": 0})["on"] == [0, 4]
    assert fl.call({"o": "steps", "c": 1})["on"] == []
    assert [r[1] for r in back["rows"] if r[4]] == ["steps 0", "grid 1"]


def test_rollback_restores_the_mixer_eq(fl):
    """FL's undo history does not hold a move on a mixer track's own EQ (measured on 25.2.5)."""
    fl.fake.enable_history()
    fl.call({"o": "eq", "i": 2, "b": 0, "f": 110, "g": -4.0})  # there before the checkpoint
    held = dict(fl.fake.eq[(2, 0)])
    fl.call({"o": "undo", "a": "mark"})
    fl.call(
        {
            "o": "batch",
            "u": "cuts",
            "s": [
                {"o": "eq", "i": 2, "b": 1, "f": 3500, "g": -3.7},
                {"o": "eq", "i": 2, "b": 0, "g": -6.0},
                {"o": "eq", "i": 4, "b": 2, "w": 0.8},
            ],
        }
    )
    cut = {k: dict(v) for k, v in fl.fake.eq.items()}
    assert cut[(2, 1)]["g"] < 0.5 and cut[(2, 0)]["g"] < held["g"] and cut[(4, 2)]["w"] == 0.8

    back = fl.call({"o": "undo", "a": "to"})
    assert back["restored"] == 4
    assert fl.fake.eq[(2, 1)] == {"g": 0.5, "f": 0.5, "w": 0.5}
    assert fl.fake.eq[(2, 0)] == held and fl.fake.eq[(4, 2)]["w"] == 0.5

    fl.call({"o": "undo", "a": "forward"})
    assert {k: dict(v) for k, v in fl.fake.eq.items()} == cut


def test_a_master_eq_move_is_rolled_back_and_redone(fl):
    """The master shows a write to its EQ only in the next request, so the journal keeps what
    the script wrote, not what FL still showed when the request ended."""
    fl.fake.enable_history()
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "eq", "i": 0, "b": 1, "f": 2500, "g": -3.0, "w": 0.4})
    cut = dict(fl.fake.eq[(0, 1)])
    assert cut == pytest.approx({"g": 0.41667, "f": 0.60838, "w": 0.4}, abs=1e-4)
    assert fl.call({"o": "undo", "a": "to"})["restored"] == 3
    assert fl.fake.eq[(0, 1)] == {"g": 0.5, "f": 0.5, "w": 0.5}
    fl.call({"o": "undo", "a": "forward"})
    assert fl.fake.eq[(0, 1)] == cut


def test_undo_and_redo_take_a_step_count(fl):
    fl.fake.enable_history()
    for vol in (0.7, 0.6, 0.5):
        fl.call({"o": "set", "k": "mixer", "i": 1, "p": {"volume": vol}})
    steps = fl.call({"o": "undo"})["pos"]
    fl.call({"o": "tr", "a": "undo", "v": steps})
    assert fl.fake.tracks[1]["vol"] == 0.8 and fl.fake.undos == 0
    fl.call({"o": "tr", "a": "redo", "v": steps})
    assert fl.fake.tracks[1]["vol"] == 0.5
    assert fl.call({"o": "undo", "a": "back", "n": 200})["moved"] == steps  # stops at the start


def test_reads_are_not_journaled_and_no_history_is_said_plainly(fl):
    with pytest.raises(FLError, match="does not report its undo history"):
        fl.call({"o": "undo"})
    fl.call({"o": "tr", "a": "undo"})
    assert fl.fake.undos == 1  # the old single undo still works there

    fl.fake.enable_history()
    fl.call({"o": "status"})
    fl.call({"o": "list", "k": "mixer"})
    assert fl.call({"o": "undo"})["rows"] == []
    with pytest.raises(FLError, match="no such journal entry"):
        fl.call({"o": "undo", "a": "to"})


# ---------------------------------------------------------------- live API names


def test_api_lists_the_names_the_running_fl_has(fl):
    live = fl.call({"o": "api", "m": "mixer"})
    assert list(live["mods"]) == ["mixer"] and "getTrackPeaks" in live["mods"]["mixer"]
    assert not any(n.startswith("_") for n in live["mods"]["mixer"])
    with pytest.raises(FLError, match="unknown module"):
        fl.call({"o": "api", "m": "os"})


@pytest.mark.anyio
async def test_tools_reach_history_checkpoint_rollback_and_the_live_api(fl, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    fl.fake.enable_history()
    assert (await run("fl_transport", {"action": "checkpoint"}))["mark"] == 1
    await run("fl_set", {"kind": "mixer", "index": 5, "volume": 0.2, "name": "VOX"})
    assert [r[1] for r in (await run("fl_transport", {"action": "history"}))["rows"]] == [
        "mark",
        "set mixer 5",
    ]
    back = await run("fl_transport", {"action": "rollback"})
    assert back["restored"] == 1 and fl.fake.mixer_getTrackName(5) == "Insert 5"
    assert fl.fake.tracks[5]["vol"] == 0.8

    live = json.loads(await run("fl_api", {"module": "live", "query": "undo"}))
    assert live["api"] == fl.call({"o": "ping"})["api"]
    assert live["modules"]["general"]["live"] >= 5  # MIDI alone: asked module by module
    assert "missing_in_this_fl" not in live["modules"]["general"]

    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "rows" in await run("fl_transport", {"action": "history"})
    assert "read-only" in await run("fl_transport", {"action": "rollback"}, expect_error=True)


def test_rollback_restores_the_tempo_and_a_long_pattern(fl):
    fl.fake.enable_history()
    was = fl.fake.bpm
    fl.call({"o": "steps", "c": 0, "on": [0, 40]})
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "tr", "a": "tempo", "v": 90})
    fl.call({"o": "tr", "a": "tempo", "v": 91.5})
    fl.call({"o": "steps", "c": 0, "clear": 1})
    back = fl.call({"o": "undo", "a": "to"})
    assert fl.fake.bpm == was and back["restored"] == 2  # both steps: FL brings back the tempo
    assert fl.call({"o": "steps", "c": 0, "n": 64})["on"] == [0, 40]
    fl.call({"o": "undo", "a": "forward", "n": 3})
    assert "areas" not in fl.call({"o": "changes", "since": 0})  # none of it looks like a hand edit


def test_a_quiet_request_is_not_logged_as_a_file_either(boxed, monkeypatch):
    """The live meters ask eight times a second. Past 96 bytes the request travels as a file."""
    from fl_mcp import telemetry

    boxed.call({"o": "status"})
    logged = []
    monkeypatch.setattr(telemetry, "record_midi", lambda **kw: logged.append(kw["op"]))
    req = {"o": "peaks", "t": [0, *range(100, 116)], "lr": 1}
    boxed.call(req, quiet=True)
    assert boxed.bridge.box and logged == []
    boxed.call(req)
    assert logged == ["box"]
    with pytest.raises(FLError):
        boxed.call({"o": "no such thing"}, quiet=True)
    assert len(logged) == 2


def muted(fl):
    return [i for i, t in enumerate(fl.fake.tracks) if t["mute"]]


def solo(fl, track, on):
    fl.call({"o": "set", "k": "mixer", "i": track, "p": {"solo": on}})


def test_the_mutes_from_before_a_solo_are_there_after_it(fl):
    fl.fake.enable_history()
    for track in (1, 4):
        fl.fake.tracks[track]["mute"] = 1
    fl.call({"o": "undo", "a": "mark"})
    solo(fl, 1, True)  # one of the muted tracks itself
    assert 1 not in muted(fl) and 2 in muted(fl)
    fl.call({"o": "undo", "a": "to"})
    assert muted(fl) == [1, 4]  # a rollback
    solo(fl, 2, True)
    solo(fl, 3, True)  # the solo goes on to another track
    solo(fl, 3, False)
    assert muted(fl) == [1, 4]  # and a solo taken off


def test_a_mute_the_script_still_watches_does_not_break_into_a_solo(fl, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(fl.script, "_clock", lambda: now[0])
    fl.call({"o": "set", "k": "mixer", "i": 2, "p": {"mute": False}})
    fl.call({"o": "set", "k": "mixer", "i": 4, "p": {"mute": True}})
    solo(fl, 4, True)
    now[0] += 0.2
    fl.script.OnIdle()  # the time at which a mute that FL lost is written again
    assert 2 in muted(fl) and 4 not in muted(fl)
    solo(fl, 4, False)
    now[0] += 0.2
    fl.script.OnIdle()
    assert muted(fl) == [4]


def test_a_solo_set_by_hand_brings_back_no_mutes_of_an_earlier_one(fl):
    fl.fake.tracks[4]["mute"] = 1
    solo(fl, 1, True)
    fl.fake.mixer_soloTrack(1, 0, 0)  # by hand: FL unmutes them all, and the user solos track 2
    fl.fake.mixer_soloTrack(2, 1, 0)
    solo(fl, 2, False)
    assert muted(fl) == []
    fl.fake.mixer_soloTrack(2, 1, 0)
    solo(fl, 3, True)
    solo(fl, 3, False)
    assert muted(fl) == []


def test_rollback_and_redo_restore_solo_on_channel_mixer_and_playlist(fl):
    fl.fake.enable_history()
    fl.call({"o": "undo", "a": "mark"})
    fl.call({"o": "set", "k": "channel", "i": 0, "p": {"solo": True}})
    fl.call({"o": "set", "k": "mixer", "i": 1, "p": {"solo": True}})
    fl.call({"o": "set", "k": "playlist", "i": 2, "p": {"solo": True}})
    assert fl.fake.channels_isChannelSolo(0, True)
    assert fl.fake.mixer_isTrackSolo(1)
    assert fl.fake.playlist_isTrackSolo(2)
    back = fl.call({"o": "undo", "a": "to"})
    assert back["restored"] == 3
    assert not fl.fake.channels_isChannelSolo(0, True)
    assert not fl.fake.mixer_isTrackSolo(1)
    assert not fl.fake.playlist_isTrackSolo(2)
    fl.call({"o": "undo", "a": "forward", "n": 3})
    assert fl.fake.channels_isChannelSolo(0, True)
    assert fl.fake.mixer_isTrackSolo(1)
    assert fl.fake.playlist_isTrackSolo(2)
