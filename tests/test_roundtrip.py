"""Save, edit the file, load it again: the whole way with a fake FL, and every place it can stop."""

import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace

import midi
import pytest

from fl_mcp import clips, draft, flp, locks, roundtrip, server
from fl_mcp.bridge import FLError
from fl_mcp.flp import Flp
from tests.fakefl import FakeFL, LoopbackBridge, load_script
from tests.test_clips import project, row
from tests.test_server import run as tool

PROGRAM = "C:/FL/FL64.exe"


class OpenFL(FakeFL):
    """An FL Studio with one project open: it saves to disk and loads what it is started with."""

    def __init__(self, path):
        super().__init__()
        self.counted = 0
        self.path, self.memory = path, self.recount(path.read_bytes())
        self.title = f"{path.name} - FL Studio 2025"
        self.on_save = self.write
        self.on_load = lambda raw: raw
        self.answers = self.loads_files = True
        self.log = []
        self.script = None

    def recount(self, raw):
        """FL numbers the clips anew when it loads them, from 1 after a start and on from there."""
        p = Flp.parse(raw)
        for ev in p.events:
            if ev.id == flp.PLAYLIST and ev.data:
                size, data = p._record_size(ev.data), bytearray(ev.data)
                for at in range(0, len(data), size):
                    self.counted += 1
                    struct.pack_into("<I", data, at + clips.CLIP_NUMBER_AT, self.counted)
                ev.data, ev.raw = bytes(data), None
        return p.dumps()

    def write(self):
        later = self.path.stat().st_mtime_ns + 2_000_000_000  # FL's saves are seconds apart
        self.path.write_bytes(self.memory)
        os.utime(self.path, ns=(later, later))
        self.changed = 0

    def transport_globalTransport(self, command, value, pmeflags, flags):
        super().transport_globalTransport(command, value, pmeflags, flags)
        if command == midi.FPT_Save:
            self.log.append("save")
            self.on_save()

    def ui_getProgTitle(self):
        return "FL Studio 2025"  # the real one leaves the project's name to the window

    def load(self, path):
        self.log.append("load")
        self.path, self.memory = path, self.recount(self.on_load(path.read_bytes()))
        self.title = f"{path.name} - FL Studio 2025"
        self.script.OnProjectLoad(0)
        self.script.OnProjectLoad(self.script._PL_OK)


@pytest.fixture
def song(monkeypatch, tmp_path):
    """`song.edit(ops)` runs the tool's function on a project the fake FL has open."""
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    path = tmp_path / "projects" / "Night drive.flp"
    path.parent.mkdir()
    path.write_bytes(project())
    os.utime(path, (1e9, 1e9))
    fake = OpenFL(path)
    fake.install(monkeypatch)
    fake.script = load_script()
    bridge = LoopbackBridge(fake.script, fake)
    time = SimpleNamespace(now=1_000.0, due=[])

    def sleep(seconds):
        time.now += seconds
        due, time.due = (
            [d for d in time.due if d[0] <= time.now],
            [d for d in time.due if d[0] > time.now],
        )
        for _, do in due:
            do()

    def call(req, timeout=None):
        if not fake.answers:
            raise FLError("no answer")
        return bridge.call(req, timeout)

    def start(file, program):
        assert program == PROGRAM
        fake.log.append("start")
        if fake.loads_files:
            time.due.append((time.now + 2, lambda: fake.load(file)))

    out = SimpleNamespace(
        fake=fake, path=path, call=call, time=time, windows=[[None, PROGRAM]], bridge=bridge
    )
    studio = roundtrip.Studio(
        lambda: [(t if t is not None else fake.title, p) for t, p in out.windows],
        start,
        sleep,
        lambda: time.now,
    )
    monkeypatch.setattr(roundtrip, "STUDIO", studio)
    out.studio = studio
    out.edit = lambda *ops, plan=None, at=str(path): roundtrip.edit(
        call, at, plan or json.dumps(list(ops)), studio
    )
    out.backups = lambda: roundtrip.backups(path)
    out.left = lambda: sorted(f.name for f in path.parent.iterdir())
    return out


def content(where):
    """A project without the numbers of its clips, which change with every load."""
    p = Flp.parse(where if isinstance(where, bytes) else where.read_bytes())
    for ev in p.events:
        if ev.id == flp.PLAYLIST and ev.data:
            size, data = p._record_size(ev.data), bytearray(ev.data)
            for at in range(clips.CLIP_NUMBER_AT, len(data), size):
                data[at : at + 4] = bytes(4)
            ev.data, ev.raw = bytes(data), None
    return p.dumps()


def listed(song):
    """number -> (kind, start) as the tool shows it."""
    rows = roundtrip.show(song.call, str(song.path), studio=song.studio)["clips"]["rows"]
    return {r[0]: (r[4], r[2]) for r in rows}


MOVE = {"op": "move", "clip": 1, "at": 40}
POINT = {"op": "points", "channel": "Ramp", "set": [[8, -6]]}


# ---- the way through


def test_the_project_is_saved_backed_up_edited_loaded_and_checked(song):
    hand_made = Flp.parse(song.fake.memory)
    hand_made.set_tempo(133)  # what the user did since the last save
    song.fake.memory = unsaved = hand_made.dumps()
    out = song.edit(MOVE, POINT)
    assert song.fake.log == ["save", "start", "load", "save"]
    assert out["loaded"] is True and out["verified"].startswith("FL saved the project again")
    assert out["checked"] == {
        "playlists": 1, "point_lists": 1, "new_channels": 0, "new_links": 0,
    }  # fmt: skip
    now = Flp.parse(song.path.read_bytes())
    assert song.fake.memory == song.path.read_bytes()
    assert now.tempo == 133 and listed(song)[1] == ("pattern", 40)
    assert clips.automation_clips(now)[0]["points"][1][1] == -6
    (kept,) = song.backups()
    assert str(kept) == out["backup"] and kept.read_bytes() == unsaved
    assert kept.name in out["undo"] and song.left() == ["Night drive.flp"]


def test_a_change_made_in_fl_during_the_edit_is_kept(song, monkeypatch):
    """FL would drop it with the load, or save it over the edited file."""
    before, put = content(song.path), roundtrip._put

    def meanwhile(*args):
        put(*args)
        song.fake.changed = 1

    monkeypatch.setattr(roundtrip, "_put", meanwhile)
    with pytest.raises(ValueError, match="something was changed in FL .* as FL saved it") as said:
        song.edit(MOVE)
    assert song.fake.log == ["save"]  # the edited file never reached FL
    assert content(song.path) == before and song.left() == ["Night drive.flp"]
    assert str(song.backups()[0]) in str(said.value)
    monkeypatch.setattr(roundtrip, "_put", put)
    assert song.edit(MOVE)["loaded"] is True


def test_an_fl_that_always_reports_a_change_can_still_be_edited(song):
    def save():
        song.fake.write()
        song.fake.changed = 2

    song.fake.on_save, song.fake.changed = save, 2
    assert song.edit(MOVE)["loaded"] is True


def test_the_undo_it_names_brings_the_project_back(song):
    before = content(song.path)
    out = song.edit(MOVE)
    edited = content(song.path)
    plan = out["undo"].split("plan=")[1]
    back = song.edit(plan=plan)
    assert content(song.path) == before == content(song.fake.memory)
    assert back["loaded"] and back["verified"] and back["done"] == ["restored the backup"]
    song.edit(plan="restore")  # and the restore can be taken back as well
    assert content(song.path) == edited == content(song.fake.memory)


def test_a_clip_keeps_the_number_the_client_knows(song):
    first = listed(song)
    assert first == {
        1: ("pattern", 0),
        2: ("automation", 0),
        3: ("pattern", 8),
        6: ("audio", 4),
        7: ("audio", 20),
    }
    out = song.edit({"op": "copy", "clip": 6, "at": 60}, {"op": "move", "clip": 8, "at": 64})
    assert out["loaded"] and "clip 8" in out["done"][1]
    assert min(c["number"] for c in clips.clips(Flp.open(song.path))) > 5  # FL counted anew
    song.edit({"op": "move", "clip": 8, "at": 70}, {"op": "remove", "clip": 6})
    assert listed(song) == {**{n: first[n] for n in (1, 2, 3, 7)}, 8: ("audio", 70)}


def test_a_plan_from_before_fl_was_started_finds_its_clips(song):
    """FL starts from 1: clip 3 of the file is clip 1 of FL, and clip 1 is clip 2."""
    out = song.edit({"op": "remove", "clip": 3})  # nothing was listed: the file has the numbers
    assert out["loaded"] and listed(song) == {
        1: ("pattern", 0), 2: ("automation", 0), 6: ("audio", 4), 7: ("audio", 20),
    }  # fmt: skip


def by_hand(song, *ops):
    p = Flp.parse(song.fake.memory)
    clips.edit(p, list(ops))
    song.fake.memory = p.dumps()


def test_a_clip_made_by_hand_is_not_taken_for_the_next_one(song):
    listed(song)
    by_hand(song, {"op": "copy", "clip": 1, "at": 80, "track": 9})
    ops = [{"op": "copy", "clip": 6, "at": 60}, {"op": "move", "clip": 8, "at": 64}]
    with pytest.raises(ValueError, match="clip 8 may not be the one that is meant: list"):
        song.edit(*ops)
    assert song.fake.log == ["save"] and song.backups() == []
    now = listed(song)
    assert now[8] == ("pattern", 80)
    assert song.edit(ops[0], {"op": "move", "clip": 9, "at": 64})["loaded"]
    assert listed(song) == {**now, 9: ("audio", 64)}


def test_a_clip_changed_by_hand_has_to_be_listed_again(song):
    listed(song)
    by_hand(song, {"op": "move", "clip": 4, "at": 90})  # what the listing calls 6
    with pytest.raises(ValueError, match="no playlist clip has the number 6: list"):
        song.edit({"op": "remove", "clip": 6})
    assert ("audio", 90) in listed(song).values()


def test_a_new_clip_under_an_old_number_is_not_touched(song):
    """After a start FL gives the number of a clip that was removed to the next one made."""
    song.fake.write()  # with the numbers 1 to 5
    assert sorted(listed(song)) == [1, 2, 3, 4, 5]
    by_hand(song, {"op": "remove", "clip": 5}, {"op": "copy", "clip": 1, "at": 80, "track": 9})
    assert max(c["number"] for c in clips.clips(Flp.parse(song.fake.memory))) == 5
    with pytest.raises(ValueError, match="no playlist clip has the number 5: list"):
        song.edit({"op": "move", "clip": 5, "at": 64})
    assert ("pattern", 80) in listed(song).values()


def test_playback_stops_first(song):
    song.fake.playing = True
    assert song.edit(MOVE)["loaded"] is True and song.fake.playing is False


def test_the_open_project_is_found_by_its_title(song, monkeypatch):
    monkeypatch.setenv("FL_MCP_PROJECTS", str(song.path.parent))
    assert roundtrip.show(song.call, None)["project"] == str(song.path)
    assert song.edit(MOVE, at="auto")["loaded"] is True
    twin = song.path.parent / "old" / song.path.name
    twin.parent.mkdir()
    twin.write_bytes(b"")
    with pytest.raises(ValueError, match="in several project folders: pass template"):
        song.edit(MOVE, at=None)


def test_fl_may_lose_and_find_the_bridge_while_it_loads(song):
    song.fake.on_load = lambda raw: (
        setattr(song.fake, "answers", False),
        song.time.due.append((song.time.now + 20, lambda: setattr(song.fake, "answers", True))),
        raw,
    )[-1]
    assert song.edit(MOVE)["loaded"] is True and song.time.now > 1_020


def test_without_fl_the_file_is_edited_alone(song):
    song.windows.clear()
    out = song.edit(MOVE)
    assert out["loaded"] is False and out["note"] == "FL Studio is not running: the file is edited"
    assert song.fake.log == [] and row(Flp.parse(song.path.read_bytes()), 1)["start"] == 40
    assert f"template={song.path}" in out["undo"] and len(song.backups()) == 1


def test_an_edit_that_changes_nothing_writes_nothing(song):
    song.windows.clear()
    before = song.path.stat().st_mtime_ns
    out = song.edit({"op": "mute", "clip": 1, "on": False})
    assert "nothing differs" in out["note"] and "backup" not in out
    assert song.path.stat().st_mtime_ns == before and song.backups() == []


# ---- refused before anything happens


def refused(song, why, *ops, **kw):
    before = content(song.path)
    with pytest.raises(ValueError, match=why) as caught:
        song.edit(*(ops or (MOVE,)), **kw)
    assert content(song.path) == before and song.left() == ["Night drive.flp"]
    return str(caught.value)


def test_recording_another_project_and_an_unsaved_one_are_refused(song):
    song.fake.recording = True
    refused(song, "is recording")
    song.fake.recording = False
    song.fake.title = "Night drive 2.flp - FL Studio 2025"
    refused(song, "shows 'Night drive 2.flp - FL Studio 2025', not Night drive.flp")
    song.fake.title = "FL Studio 2025"
    refused(song, "never saved has to be saved once")
    refused(song, "which project", at=None)
    song.fake.title = "Night drive.flp - FL Studio 2025"
    song.windows.append(["Other.flp - FL Studio 21", "C:/FL21/FL64.exe"])
    refused(song, "2 FL Studio windows are open")
    assert song.fake.log == [] and song.backups() == []


@pytest.mark.parametrize(
    "plan, why",
    [
        ('[{"op": "move", "clip": 99, "at": 1}]', "no playlist clip has the number 99"),
        ("[{]", "not valid JSON"),
        ("nothing.json", "plan is a JSON list"),
        ("restore", "there is no backup"),
        ("restore:other.flp", "there is no backup"),
    ],
)
def test_a_plan_that_cannot_work_stops_before_fl_saves(song, plan, why):
    refused(song, why, plan=plan)
    assert song.fake.log == [] and song.backups() == []


def test_only_backups_of_this_project_can_be_restored(song):
    song.edit(MOVE)
    outside = song.path.parent.parent / "loose.flp"
    outside.write_bytes(project())
    for name in ("loose.flp", str(outside), "../loose.flp"):
        with pytest.raises(ValueError, match="no backup of this project is called"):
            song.edit(plan=f"restore:{name}")


def test_fl_not_answering_is_an_error_and_not_an_edit(song):
    song.fake.answers = False
    with pytest.raises(FLError):
        song.edit(MOVE)
    assert song.fake.log == [] and song.backups() == []


# ---- stopped on the way


def test_a_save_that_writes_nothing_stops_the_edit(song):
    song.fake.on_save = lambda: None  # a dialog waits, or another file of this name is open
    refused(song, "did not write .*Night drive.flp within 30 s.*Nothing was edited")
    assert song.fake.log == ["save"] and song.backups() == []


def test_a_file_fl_has_not_finished_is_waited_for(song):
    whole = song.fake.memory

    def slow():
        song.path.write_bytes(whole[:200])
        song.time.due.append((song.time.now + 5, song.fake.write))

    song.fake.on_save = slow
    out = song.edit(MOVE)
    assert out["loaded"] and song.backups()[0].read_bytes() == whole


def test_a_file_written_by_somebody_else_meanwhile_is_not_replaced(song, monkeypatch):
    changed = Flp.parse(project())
    changed.set_tempo(77)
    real = roundtrip.back_up

    def meanwhile(path, raw, now):
        kept = real(path, raw, now)
        path.write_bytes(changed.dumps())
        return kept

    monkeypatch.setattr(roundtrip, "back_up", meanwhile)
    with pytest.raises(ValueError, match="written by somebody else"):
        song.edit(MOVE)
    assert Flp.parse(song.path.read_bytes()).tempo == 77 and song.left() == ["Night drive.flp"]
    assert song.fake.log == ["save"]


def test_a_locked_file_is_tried_again_and_then_left_as_it_is(song, monkeypatch):
    real, tries = os.replace, []

    def locked(src, dst):
        if str(dst) == str(song.path):
            tries.append(dst)
            if len(tries) != 4:
                raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(roundtrip.os, "replace", locked)
    assert song.edit(MOVE)["loaded"] is True and len(tries) == 4
    refused(song, "could not be replaced and is as it was", {**MOVE, "at": 60})
    assert len(tries) == 14 and song.fake.log[-1] == "save"


def test_no_backup_no_edit(song, monkeypatch):
    real = roundtrip._write

    def full(path, raw):
        if path.suffix == ".part" and path.parent == roundtrip.backup_dir():
            raise OSError("disk full")
        real(path, raw)

    monkeypatch.setattr(roundtrip, "_write", full)
    refused(song, "no backup could be written, so nothing was edited: disk full")
    assert "start" not in song.fake.log


def test_a_disk_that_lies_is_noticed(tmp_path, monkeypatch):
    target = tmp_path / "a.flp"
    monkeypatch.setattr(roundtrip.Path, "read_bytes", lambda self: b"other")
    with pytest.raises(OSError, match="does not hold what was written"):
        roundtrip._write(target, b"these")
    assert not target.exists()


def test_an_edit_that_does_not_read_back_is_not_written(song, monkeypatch):
    unchanged = song.path.read_bytes()
    monkeypatch.setattr(Flp, "dumps", lambda self: unchanged)
    refused(song, "does not read back as it was made: nothing written")
    assert song.backups() == [] and "start" not in song.fake.log


def test_when_fl_cannot_be_given_the_file_the_original_is_put_back(song, monkeypatch):
    def broken(file, program):
        raise ValueError("FL64.exe is gone")

    monkeypatch.setattr(song.studio, "start", broken)
    said = refused(song, r"could not be given the edited project \(FL64.exe is gone\)")
    assert "The backup is" in said and len(song.backups()) == 1


def test_a_load_fl_does_not_report_is_not_called_done(song):
    song.fake.loads_files = False
    out = song.edit(MOVE)
    assert out["loaded"] is False and "verified" not in out
    assert "did not report the project as loaded within 120 s" in out["note"]
    assert "restore:" in out["undo"] and song.fake.log == ["save", "start"]
    assert row(Flp.parse(song.path.read_bytes()), 1)["start"] == 40


def test_a_load_of_some_other_project_is_not_ours(song):
    other = song.path.with_name("Demo.flp")
    other.write_bytes(project())
    song.fake.loads_files = False
    song.time.due.append((song.time.now + 3, lambda: song.fake.load(other)))
    assert song.edit(MOVE)["loaded"] is False


def test_an_edit_fl_does_not_keep_is_taken_back(song):
    before = content(song.path)
    lost = []

    def load(raw):  # FL drops the moved clip on the first load
        if lost:
            return raw
        lost.append(1)
        p = Flp.parse(raw)
        clips.edit(p, [{"op": "remove", "clip": 1}])
        return p.dumps()

    song.fake.on_load = load
    with pytest.raises(ValueError, match=r"did not keep the edit .*: clips\).*loaded again"):
        song.edit(MOVE)
    assert content(song.path) == before == content(song.fake.memory)
    assert song.fake.log == ["save", "start", "load", "save", "start", "load"]


def test_a_second_save_that_does_not_come_leaves_the_check_open(song):
    def once():
        song.fake.write()
        song.fake.on_save = lambda: None

    song.fake.on_save = once
    out = song.edit(MOVE)
    assert out["loaded"] is True and out["verified"] is False and "did not write" in out["why"]


def test_two_edits_do_not_run_at_once(song):
    roundtrip._BUSY.acquire()
    try:
        refused(song, "still running")
    finally:
        roundtrip._BUSY.release()


def test_two_ai_clients_do_not_edit_at_once(song):
    lock = Path.home() / ".fl-mcp" / "edit.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a+b") as other:  # a lock belongs to the open file: this is another process
        assert locks.take(other, 0)
        refused(song, "in another AI client")
        locks.give(other)
    assert song.edit(MOVE)["loaded"] is True


def test_old_backups_go_and_other_projects_keep_theirs(song, monkeypatch):
    monkeypatch.setattr(roundtrip, "KEEP", 3)
    twin = song.path.parent / "b" / song.path.name  # the same name in another folder
    for k in range(5):
        roundtrip.back_up(song.path, b"%d" % k, 1e9 + k)
        roundtrip.back_up(twin, b"twin", 1e9)
    assert [f.read_bytes() for f in song.backups()] == [b"2", b"3", b"4"]
    assert len(roundtrip.backups(twin)) == 3


# ---- the tool

pytestmark = pytest.mark.anyio


@pytest.fixture
def served(song, monkeypatch):
    monkeypatch.setattr(server, "bridge", song.bridge)
    return song


async def test_the_tool_lists_and_edits(served, monkeypatch):
    monkeypatch.setitem(server._FEED, "epoch", 5)
    out = await tool("fl_produce", {"action": "edit", "template": str(served.path)})
    assert out["clips"]["cols"][0] == "clip" and out["next_clip"] == 8 and "unsaved" not in out
    assert out["clips"]["rows"][0] == [1, 1, 0, 4, "pattern", 1, "Seed", 0, None]
    assert out["automation"][0]["name"] == "Ramp" and "op:move" in out["edits"]
    assert served.fake.log == []
    served.fake.changed = 1
    named = await tool(
        "fl_produce", {"action": "edit", "template": str(served.path), "pattern": "ramp"}
    )
    assert [r[0] for r in named["clips"]["rows"]] == [2] and "an edit saves first" in named[
        "unsaved"
    ]
    done = await tool(
        "fl_produce",
        {"action": "edit", "template": str(served.path), "plan": json.dumps([MOVE, POINT])},
    )
    assert done["loaded"] is True and server._FEED["epoch"] is None


async def test_a_plan_can_be_a_file(served, tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(MOVE), encoding="utf-8")
    done = await tool(
        "fl_produce", {"action": "edit", "template": str(served.path), "plan": str(plan)}
    )
    assert done["done"] == ["move: clip 1: pattern 1 on track 1, beat 40 to 44"]


async def test_read_only_and_draft_mode_keep_the_project(served, monkeypatch):
    args = {"action": "edit", "template": str(served.path), "plan": json.dumps([MOVE])}
    look = {k: args[k] for k in ("action", "template")}
    before = served.path.read_bytes()
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "read-only mode active" in await tool("fl_produce", args, expect_error=True)
    assert (await tool("fl_produce", look))["next_clip"] == 8
    monkeypatch.delenv("FL_MCP_READONLY")
    monkeypatch.setattr(draft, "on", lambda: True)
    assert "cannot be staged" in await tool("fl_produce", args, expect_error=True)
    assert (await tool("fl_produce", look))["next_clip"] == 8
    assert served.fake.log == [] and served.path.read_bytes() == before


async def test_a_long_list_is_cut_and_says_so(served, monkeypatch):
    monkeypatch.setattr(roundtrip, "ROWS", 2)
    out = await tool("fl_produce", {"action": "edit", "template": str(served.path)})
    assert len(out["clips"]["rows"]) == 2 and out["more"].startswith("3 more clips")


def test_event_automation_in_patterns_is_listed(song):
    p = Flp.parse(song.path.read_bytes())
    p.set_automation({0x70401FC0: [(0, 12800), (96, 6400)]})
    song.path.write_bytes(p.dumps())
    (lane,) = roundtrip.show(song.call, str(song.path))["pattern_automation"]
    assert lane["target"] == "insert:1:vol" and lane["points"] == 2


def test_a_window_without_a_readable_title_is_not_taken_for_the_project(song):
    song.windows[0][0] = ""
    refused(song, "it is not known which project is open")
    assert song.fake.log == []


def test_on_a_mac_the_title_comes_from_the_window_list(monkeypatch):
    from fl_mcp import desk, desk_mac, install

    monkeypatch.setattr(roundtrip, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(desk, "make_backend", desk_mac.MacBackend)
    monkeypatch.setattr(install, "is_fl_running", lambda: True)
    app = "FL Studio 2025"
    seen = [
        [9, 7, "Safari", "Night drive.flp - FL Studio 2025 review", 0, 0, 0, 900, 600],
        [4, 5, app, "Mixer", 0, 0, 0, 10, 10],
        [3, 5, app, "Night drive.flp - FL Studio 2025", 0, 0, 0, 900, 600],
    ]
    monkeypatch.setattr(desk_mac, "_jxa", lambda *a: {"front": None, "windows": seen})
    assert roundtrip.fl_windows() == [("Night drive.flp - FL Studio 2025", "")]

    def denied(*script):
        raise desk.DeskError("not allowed")

    monkeypatch.setattr(desk_mac, "_jxa", denied)
    assert roundtrip.fl_windows() == [("", "")]
    monkeypatch.setattr(install, "is_fl_running", lambda: False)
    assert roundtrip.fl_windows() == []


def test_the_title_names_the_file():
    here = roundtrip.Path("x/Night drive.flp")
    for title in ("Night drive.flp - FL Studio 2025", "night drive.FLP", "Night drive - FL Studio"):
        assert roundtrip._shows(title, here)
    others = ["Night drive 2.flp - FL Studio", "FL Studio 2025", "", "My Night drive.flp"]
    for title in [*others, "Night drive - remix.flp - FL Studio 2025", "Night drive - remix.flp"]:
        assert not roundtrip._shows(title, here)
    assert roundtrip._shows(
        "A - FL Studio tune.flp - FL Studio 2025", Path("A - FL Studio tune.flp")
    )


def test_a_song_whose_name_begins_like_the_open_one_is_not_saved(song):
    song.fake.title = "Night drive - remix.flp - FL Studio 2025"
    with pytest.raises(ValueError, match="FL Studio shows 'Night drive - remix.flp"):
        song.edit(MOVE)
    assert song.fake.log == []


def test_after_a_restore_the_clips_have_the_numbers_of_that_time(song):
    before = listed(song)
    song.edit(MOVE, {"op": "remove", "clip": 3})
    assert listed(song) != before
    song.edit(plan="restore")
    assert listed(song) == before
    song.edit({"op": "mute", "clip": 3})
    after = {r[0]: r[7] for r in roundtrip.show(song.call, str(song.path))["clips"]["rows"]}
    assert after == {1: 0, 2: 0, 3: 1, 6: 1, 7: 0}


def test_a_change_made_while_fl_saved_is_saved_as_well(song):
    once = iter([True])

    def save():
        song.fake.write()
        if next(once, False):  # the user moves a fader at that moment
            p = Flp.parse(song.fake.memory)
            p.set_tempo(77)
            song.fake.memory, song.fake.changed = p.dumps(), 1

    song.fake.on_save = save
    assert song.edit(MOVE)["verified"]
    assert Flp.parse(song.path.read_bytes()).tempo == 77
