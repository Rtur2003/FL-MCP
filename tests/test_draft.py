"""Draft mode, playbooks through a tool call, and the .flp diff and audit actions."""

import json
import os
import time

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from fl_mcp import capture, draft, guides, locks, server
from tests.flpgen import template

pytestmark = pytest.mark.anyio


@pytest.fixture
def wired(fl, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    fl.dir = tmp_path
    fl.fake.enable_history()
    return fl


async def run(tool, args=None, expect_error=False):
    async with Client(server.mcp) as client:
        result = await client.call_tool(tool, args or {})
    assert result.is_error is expect_error, result.content[0].text
    text = result.content[0].text
    return text if expect_error or tool == "fl_api" else json.loads(text)


# ---- draft mode


async def test_an_edit_is_staged_and_fl_is_untouched(wired):
    before = wired.fake.tracks[3]["vol"]
    assert await run("fl_transport", {"action": "draft", "value": 1}) == {
        "draft": True,
        "pending": [],
    }
    held = await run("fl_set", {"kind": "mixer", "index": 3, "name": "Bus", "volume": 0.5})
    assert held["staged"] == 1 and held["pending"] == 1 and "nothing changed yet" in held["next"]
    assert held["call"] == "fl_set kind=mixer index=3 name=Bus volume=0.5"
    assert wired.fake.tracks[3]["vol"] == before and wired.fake.tracks[3]["name"] != "Bus"
    status = await run("fl_status")
    assert status["draft"] == {"on": True, "pending": 1}
    listed = await run("fl_transport", {"action": "draft"})
    assert listed["pending"] == [{"n": 1, "call": held["call"]}]


async def test_reading_and_playing_still_work_in_draft_mode(wired):
    draft.set_on(True)
    assert (await run("fl_list", {"kind": "channels"}))["rows"]
    assert (await run("fl_transport", {"action": "play"}))["play"] is True
    assert (await run("fl_transport", {"action": "stop"}))["play"] is False
    assert "mark" in await run("fl_transport", {"action": "checkpoint"})
    assert (await run("fl_steps", {"channel": 0}))["on"] == []
    assert await run("fl_call", {"calls": '[["mixer.getTrackName", 10]]'}) == ["Drums"]
    assert await run("fl_ui", {"action": "window", "window": "mixer", "mode": "show"})
    assert draft.pending() == []


async def test_every_kind_of_edit_is_held(wired):
    draft.set_on(True)
    bpm = wired.fake.bpm
    calls = [
        ("fl_transport", {"action": "tempo", "value": 150}),
        ("fl_steps", {"channel": 0, "on": [0, 4]}),
        ("fl_notes", {"notes": [[60, 0, 1]]}),
        ("fl_call", {"calls": '[["mixer.setTrackVolume", 1, 0.5]]'}),
        ("fl_ui", {"action": "key", "keys": "delete"}),
        ("fl_mix", {"action": "bus", "targets": "1->10@0"}),
        ("fl_transport", {"action": "save"}),
        ("fl_transport", {"action": "rollback"}),
    ]
    for tool, args in calls:
        assert "staged" in await run(tool, args), (tool, args)
    assert len(draft.pending()) == len(calls)
    assert wired.fake.bpm == bpm and not (wired.dir / "inbox.json").exists()
    assert [e["tool"] for e in draft.pending()][:3] == ["fl_transport", "fl_steps", "fl_notes"]
    assert draft.pending()[0]["args"] == {"action": "tempo", "value": 150}


async def test_apply_runs_the_queue_in_order_and_rollback_takes_it_back(wired):
    name, vol = wired.fake.tracks[3]["name"], wired.fake.tracks[3]["vol"]
    draft.set_on(True)
    await run("fl_set", {"kind": "mixer", "index": 3, "name": "Bus", "volume": 0.5})
    await run("fl_transport", {"action": "tempo", "value": 150})
    done = await run("fl_transport", {"action": "apply"})
    assert done["applied"] == 2 and done["pending"] == 0 and "failed" not in done
    assert [r["n"] for r in done["results"]] == [1, 2]
    assert done["results"][0]["result"]["name"] == "Bus"
    assert wired.fake.tracks[3]["name"] == "Bus" and wired.fake.bpm == 150.0
    assert draft.on() and draft.pending() == []
    assert "nothing is staged" in await run("fl_transport", {"action": "apply"}, expect_error=True)
    draft.set_on(False)
    await run("fl_transport", {"action": "rollback"})
    # an empty name is FL's way of saying "the default one"
    assert wired.fake.tracks[3]["name"] in ("", name) and wired.fake.tracks[3]["vol"] == vol


async def test_apply_stops_at_the_first_failure_and_keeps_the_rest(wired):
    draft.set_on(True)
    await run("fl_set", {"kind": "mixer", "index": 3, "name": "Bus"})
    await run("fl_set", {"kind": "channel", "index": 9, "name": "x"})
    await run("fl_transport", {"action": "tempo", "value": 150})
    done = await run("fl_transport", {"action": "apply"})
    assert done["applied"] == 1 and done["pending"] == 2
    assert done["failed"]["n"] == 2 and "channel 9 out of range" in done["failed"]["error"]
    assert "still staged" in done["note"] and wired.fake.bpm != 150.0
    assert [e["n"] for e in draft.pending()] == [2, 3]


async def test_a_second_apply_is_refused_while_one_runs(wired):
    """Two clients share the queue: the same staged call must not reach FL twice."""
    draft.set_on(True)
    await run("fl_transport", {"action": "tempo", "value": 150})
    theirs, _ = draft.claim()  # another client is in the middle of applying
    text = await run("fl_transport", {"action": "apply"}, expect_error=True)
    assert "another client started applying" in text and wired.fake.bpm != 150.0
    assert len(draft.pending()) == 1
    draft.release(theirs, [])
    assert (await run("fl_transport", {"action": "apply"}))["applied"] == 1
    assert wired.fake.bpm == 150.0 and draft.pending() == []


async def test_a_claim_left_by_a_crash_ends_on_discard_or_with_time(wired, monkeypatch):
    draft.set_on(True)
    await run("fl_transport", {"action": "tempo", "value": 150})
    draft.claim()
    with pytest.raises(draft.Busy):
        draft.claim()
    real = draft.time.time
    monkeypatch.setattr(draft.time, "time", lambda: real() + draft.CLAIM_S + 1)
    assert len(draft.claim()[1]) == 1  # the old claim is too old to be alive
    monkeypatch.setattr(draft.time, "time", real)
    assert await run("fl_transport", {"action": "discard"}) == {"discarded": 1, "draft": True}
    assert draft.claim()[1] == []


async def test_a_claim_made_before_the_clock_went_back_still_holds(wired, monkeypatch):
    draft.set_on(True)
    await run("fl_transport", {"action": "tempo", "value": 150})
    draft.claim()
    real = draft.time.time
    monkeypatch.setattr(draft.time, "time", lambda: real() - 3600)
    with pytest.raises(draft.Busy):
        draft.claim()
    monkeypatch.setattr(draft.time, "time", real)


async def test_a_discard_during_an_apply_stops_it_and_its_end_frees_nobody_else(wired, monkeypatch):
    draft.set_on(True)
    for bpm in (150, 160):
        await run("fl_transport", {"action": "tempo", "value": bpm})
    theirs, real = [], server.fl_transport

    async def discarded(**args):
        out = await real(**args)
        draft.drop()
        draft.add("fl_transport", {"action": "tempo", "value": 170}, "edit")
        theirs.append(draft.claim())
        return out

    monkeypatch.setitem(server.__dict__, "fl_transport", discarded)
    done = await server._apply_staged()
    assert (done["applied"], done["discarded"]) == (1, 1) and wired.fake.bpm == 150.0
    assert [e["n"] for e in theirs[0][1]] == [3]
    with pytest.raises(draft.Busy):
        draft.claim()
    draft.release(theirs[0][0], [3])
    assert draft.claim()[1] == []


async def test_edits_staged_for_another_project_wait_for_it(wired, monkeypatch):
    names = ["First - FL Studio 2025"]
    monkeypatch.setitem(server._FEED_SILENT, "until", 0.0)
    monkeypatch.setattr(server.notebook, "find_title", lambda status: names[0])
    draft.set_on(True)
    await run("fl_transport", {"action": "tempo", "value": 150})
    names[0] = "Second - FL Studio 2025"
    said = await run("fl_transport", {"action": "apply"}, expect_error=True)
    assert "staged for 'First', but 'Second' is open" in said and wired.fake.bpm != 150.0
    assert len(draft.pending()) == 1
    assert (await run("fl_transport", {"action": "apply", "value": 1}))["applied"] == 1
    assert wired.fake.bpm == 150.0


async def test_the_edits_of_the_open_project_run_and_the_others_wait(wired, monkeypatch):
    titles = ["First - FL Studio 2025"]
    monkeypatch.setitem(server._FEED_SILENT, "until", 0.0)
    monkeypatch.setattr(capture, "fl_windows", lambda: [(1, titles[0])])
    draft.set_on(True)
    await run("fl_transport", {"action": "tempo", "value": 150})
    titles[0] = "Second - FL Studio 2025"
    await run("fl_transport", {"action": "tempo", "value": 160})
    done = await run("fl_transport", {"action": "apply"})
    assert (done["applied"], done["pending"], wired.fake.bpm) == (1, 1, 160.0)
    assert done["warning"] == "1 staged for 'First' not applied, still staged"
    # FL answers again: that it was silent a moment ago must not let the edit through
    monkeypatch.setitem(server._FEED_SILENT, "until", server.time.monotonic() + 60)
    said = await run("fl_transport", {"action": "apply"}, expect_error=True)
    assert "staged for 'First', but 'Second' is open" in said
    titles[0] = "FL Studio 2025"
    said = await run("fl_transport", {"action": "apply"}, expect_error=True)
    assert "but a project without a name is open" in said and wired.fake.bpm == 160.0
    titles[0] = "First_2 - FL Studio 2025"  # saved as a new version since
    assert (await run("fl_transport", {"action": "apply"}))["applied"] == 1
    assert wired.fake.bpm == 150.0


async def test_an_edit_of_a_project_without_a_name_is_asked_about(wired, monkeypatch):
    titles = ["FL Studio 2025"]
    monkeypatch.setitem(server._FEED_SILENT, "until", 0.0)
    monkeypatch.setattr(capture, "fl_windows", lambda: [(1, titles[0])])
    draft.set_on(True)
    for bpm in (150, 160):
        await run("fl_transport", {"action": "tempo", "value": bpm})
    draft.drop([2])
    assert (await run("fl_transport", {"action": "apply"}))["applied"] == 1
    await run("fl_transport", {"action": "tempo", "value": 170})
    titles[0] = "Song - FL Studio 2025"
    said = await run("fl_transport", {"action": "apply"}, expect_error=True)
    assert "if it is the same one, saved since then" in said and wired.fake.bpm == 150.0
    assert (await run("fl_transport", {"action": "apply", "value": 1}))["applied"] == 1


async def test_staging_does_not_wait_for_a_silent_fl_twice(wired, monkeypatch):
    asked = []

    def silent(req, *args, **kwargs):
        asked.append(req)
        raise server.FLError("no answer")

    monkeypatch.setitem(server._FEED_SILENT, "until", 0.0)
    monkeypatch.setattr(server.bridge, "call", silent)
    draft.set_on(True)
    for bpm in (150, 160):
        assert "staged" in await run("fl_transport", {"action": "tempo", "value": bpm})
    assert len(asked) == 1 and "project" not in draft.pending()[0]


async def test_apply_reports_a_call_that_fails_in_an_unexpected_way(wired, monkeypatch):
    draft.set_on(True)
    await run("fl_set", {"kind": "mixer", "index": 3, "name": "Bus"})
    await run("fl_transport", {"action": "tempo", "value": 150})

    async def broken(**_):
        raise OSError("disk went away")

    monkeypatch.setitem(server.__dict__, "fl_set", broken)
    done = await run("fl_transport", {"action": "apply"})
    assert done["applied"] == 0 and done["failed"]["error"] == "disk went away"
    assert [e["n"] for e in draft.pending()] == [1, 2]
    assert len(draft.claim()[1]) == 2  # the failed apply gave its claim back


def test_processes_that_stage_at_once_lose_nothing(tmp_path):
    """The queue is one file for every server process and the Studio window."""
    import os
    import subprocess
    import sys

    code = (
        "from fl_mcp import draft\n"
        "for k in range(25):\n"
        "    draft.add('fl_set', {'kind': 'mixer', 'index': k}, 'edit')\n"
    )
    env = {**os.environ, "FL_MCP_DIR": str(tmp_path)}
    procs = [subprocess.Popen([sys.executable, "-c", code], env=env) for _ in range(4)]
    assert [p.wait(timeout=240) for p in procs] == [0, 0, 0, 0]
    queue = json.loads((tmp_path / "draft.json").read_text(encoding="utf-8"))["queue"]
    assert sorted(e["n"] for e in queue) == list(range(1, 101))


@pytest.mark.parametrize("damage", [b"", b"\0" * 40, b'{"on": tr', b"[]", b'{"queue": 5}'])
async def test_a_damaged_queue_lets_no_edit_through_until_a_new_one_is_begun(wired, damage):
    draft.set_on(True)
    draft.add("fl_set", {"kind": "mixer", "index": 1}, "edit")
    draft._path().write_bytes(damage)
    before = wired.fake.tracks[1]["vol"]
    for _ in range(2):  # reading it, as the Studio does all the time, does not hide it
        assert "is damaged" in draft.brief()["damaged"]
        said = await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.31}, expect_error=True)
        assert "is damaged" in said
    assert wired.fake.tracks[1]["vol"] == before and draft._path().read_bytes() == damage
    await run("fl_transport", {"action": "discard"})
    assert draft.brief() == {"draft": False, "pending": []}
    assert draft._path().with_suffix(".bad").read_bytes() == damage


def test_a_second_damaged_queue_does_not_replace_the_first_kept_copy(wired):
    draft.set_on(True)
    draft._path().write_bytes(b"[]")
    draft.set_on(True)  # the damaged copy is moved aside
    draft._path().write_bytes(b'{"on": tr')
    draft.set_on(True)
    assert draft._path().with_suffix(".bad").read_bytes() == b"[]"
    assert draft._path().with_name("draft-2.bad").read_bytes() == b'{"on": tr'


def test_an_apply_ends_even_when_the_file_is_held_for_a_while(wired, monkeypatch):
    draft.add("fl_set", {"kind": "mixer", "index": 1}, "edit")
    mine, _ = draft.claim()
    begin, real = time.monotonic(), os.replace

    def held(a, b):
        if time.monotonic() - begin < 1.5:  # longer than an ordinary save waits
            raise PermissionError(13, "in use")
        real(a, b)

    monkeypatch.setattr(draft.os, "replace", held)
    draft.release(mine, [1])
    assert draft.pending() == [] and draft.claim()[1] == []


def test_a_queue_somebody_holds_is_not_written_over(wired, monkeypatch):
    draft.add("fl_set", {"kind": "mixer", "index": 1}, "edit")
    monkeypatch.setattr(draft, "LOCK_S", 0.1)
    with open(draft._path().with_suffix(".lock"), "a+b") as other:
        assert locks.take(other, 5)
        with pytest.raises(draft.Busy, match="nothing was changed"):
            draft.add("fl_set", {"kind": "mixer", "index": 2}, "edit")
        assert [e["n"] for e in draft.pending()] == [1]
        locks.give(other)
    draft.add("fl_set", {"kind": "mixer", "index": 2}, "edit")
    assert [e["n"] for e in draft.pending()] == [1, 2]


def test_a_queue_that_cannot_be_read_for_a_moment_is_not_an_empty_one(wired, monkeypatch):
    draft.add("fl_set", {"kind": "mixer", "index": 1}, "edit")
    monkeypatch.setattr(draft, "_CACHE", None)
    real, refusals = {n: getattr(draft.Path, n) for n in ("stat", "read_text")}, []

    def refusing(name, times):
        def call(self, *args, **kw):
            if self.name == "draft.json" and refusals.count(name) < times:
                refusals.append(name)
                raise PermissionError(13, "in use by another program")
            return real[name](self, *args, **kw)

        return call

    for name in real:
        monkeypatch.setattr(draft.Path, name, refusing(name, 2))
    draft.add("fl_set", {"kind": "mixer", "index": 2}, "edit")
    assert sorted(set(refusals)) == ["read_text", "stat"]
    assert [e["n"] for e in draft.pending()] == [1, 2]
    # still refused: an error, and nothing on the disk has changed
    monkeypatch.setattr(draft, "patiently", lambda action: action())
    monkeypatch.setattr(draft, "_CACHE", None)
    refusals.clear()
    with pytest.raises(PermissionError):
        draft.add("fl_set", {"kind": "mixer", "index": 3}, "edit")
    refusals.extend(["stat"] * 2 + ["read_text"] * 2)
    assert [e["n"] for e in draft.pending()] == [1, 2]


async def test_discard_drops_the_queue_and_history_shows_it(wired):
    draft.set_on(True)
    await run("fl_set", {"kind": "mixer", "index": 3, "name": "Bus"})
    assert (await run("fl_transport", {"action": "history"}))["staged"][0]["n"] == 1
    assert await run("fl_transport", {"action": "discard"}) == {"discarded": 1, "draft": True}
    assert await run("fl_transport", {"action": "draft", "value": 0}) == {
        "draft": False,
        "pending": [],
    }
    assert (await run("fl_set", {"kind": "mixer", "index": 3, "name": "Bus"}))["name"] == "Bus"
    assert "draft" not in await run("fl_status")


async def test_a_preview_is_not_an_edit_but_writing_notes_is(wired):
    draft.set_on(True)
    played = await run("fl_notes", {"notes": [[60, 0, 1]], "preview": True, "channel": 0})
    assert played["previewed"] == 1 and draft.pending() == []


async def test_a_preview_that_breaks_off_leaves_no_note_sounding(wired, monkeypatch):
    f, plain = wired.fake, wired.script.channels.midiNoteOn

    def breaks(ch, note, velocity, *rest):
        if velocity and note == 67:
            raise RuntimeError("no more voices")
        plain(ch, note, velocity, *rest)

    monkeypatch.setattr(wired.script.channels, "midiNoteOn", breaks)
    notes = [[60, 0, 1], [64, 0, 1], [67, 0, 1], [71, 0, 1]]
    args = {"notes": notes, "preview": True, "channel": 0}
    assert "no more voices" in await run("fl_notes", args, expect_error=True)
    assert f.auditioned == [(0, 60, 100), (0, 64, 100), (0, 60, 0), (0, 64, 0), (0, 67, 0)]


async def test_screen_input_is_refused_not_staged(wired, monkeypatch):
    monkeypatch.setattr(server.desk, "enabled", lambda: True)
    monkeypatch.setattr(server.desk, "get", lambda: pytest.fail("the screen was touched"))
    draft.set_on(True)
    with pytest.raises(ToolError, match="screen input cannot be staged"):
        await server.fl_desk("click", x=10, y=10)
    assert draft.pending() == []


def test_what_does_not_touch_the_project_passes_the_gate(monkeypatch):
    draft.set_on(True)
    server._require_writable("render audio", stage=False)
    with pytest.raises(draft.Staged, match="edit steps"):
        server._require_writable("edit steps")
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    with pytest.raises(ToolError, match="read-only"):
        server._require_writable("render audio", stage=False)


def test_live_requests_are_told_apart_from_edits():
    live = [
        {"o": "tr", "a": "play"},
        {"o": "tr", "a": "position", "v": 5},
        {"o": "undo", "a": "mark"},
        {"o": "ui", "a": "win", "w": "mixer", "v": "show"},
        {"o": "ui", "a": "browser", "b": "goto", "q": "x"},
        {"o": "note", "c": 0, "n": 60, "v": 100},
    ]
    edits = [
        {"o": "tr", "a": "tempo", "v": 150},
        {"o": "tr", "a": "save"},
        {"o": "undo", "a": "to"},
        {"o": "ui", "a": "key", "ks": ["delete"]},
        {"o": "ui", "a": "browser", "b": "select"},
        {"o": "set", "k": "mixer", "i": 1, "p": {"volume": 0.5}},
    ]
    assert all(server._is_live(r) for r in live) and not any(server._is_live(r) for r in edits)


def test_the_queue_is_a_file_that_survives_and_is_bounded(monkeypatch):
    draft.set_on(True)
    entry = draft.add("fl_set", {"kind": "mixer", "index": 1, "volume": 0.5}, "edit")
    assert entry["n"] == 1 and draft.describe(entry) == "fl_set kind=mixer index=1 volume=0.5"
    monkeypatch.setattr(draft, "_CACHE", None)  # as another process would read it
    assert draft.on() and [e["n"] for e in draft.pending()] == [1]
    long = draft.add("fl_notes", {"notes": [[60, i, 1, 100] for i in range(40)]}, "edit")
    assert draft.describe(long).endswith("...") and len(draft.describe(long)) < 90
    assert draft.drop([1]) == 1 and [e["n"] for e in draft.pending()] == [2]
    with pytest.raises(TypeError):
        draft.add("fl_set", {"bad": object()}, "edit")
    monkeypatch.setattr(draft, "MAX_PENDING", 2)
    draft.add("fl_set", {}, "edit")
    with pytest.raises(ValueError, match="already staged"):
        draft.add("fl_set", {}, "edit")
    assert draft.drop() == 2 and draft.pending() == []


# ---- playbooks through a tool call


async def test_playbooks_are_listed_and_opened_with_one_tool():
    index = await run("fl_api", {"module": "guide"})
    lines = index.splitlines()
    assert len(lines) == len(guides.TOPICS) + 1 and lines[-1].startswith("open one: fl_api")
    assert lines[0].startswith("setup: Set up and fix") and "Use when" in lines[0]
    assert any(line.startswith("safe: Edit a real project safely") for line in lines)
    assert await run("fl_api", {"module": "guide", "query": "master"}) == guides.body("master")
    assert (await run("fl_api", {"module": "guide", "query": "808 slides"})).startswith("# 808s")
    error = await run("fl_api", {"module": "guide", "query": "xyzzy"}, expect_error=True)
    assert "no playbook matches" in error and "drums" in error
    assert "guide(19 playbooks)" in await run("fl_api")


async def test_the_instructions_point_at_the_playbooks():
    async with Client(server.mcp) as client:
        assert "fl_api module=guide" in client.instructions
        assert "action=draft queues edits" in client.instructions
        assert "each track alone" in client.instructions and "measure again" in client.instructions
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert "module=guide" in tools["fl_api"].description
    assert {"draft", "apply", "discard"} <= set(
        tools["fl_transport"].input_schema["properties"]["action"]["enum"]
    )


# ---- .flp diff and audit


async def test_diff_and_audit_read_project_files(tmp_path):
    from fl_mcp import flp

    a = tmp_path / "a.flp"
    a.write_bytes(template())
    project = flp.Flp.parse(template())
    project.set_tempo(128.0)
    b = tmp_path / "b.flp"
    b.write_bytes(project.dumps())
    same = await run("fl_produce", {"action": "diff", "template": str(a), "plan": str(a)})
    assert same == {"same": True}
    changed = await run("fl_produce", {"action": "diff", "template": str(a), "plan": str(b)})
    assert changed["same"] is False and changed["tempo"][1] == 128.0
    report = await run("fl_produce", {"action": "audit", "template": str(a)})
    assert report["project"]["channels"] >= 1 and isinstance(report["findings"], list)
    assert all({"level", "what", "where"} <= set(f) for f in report["findings"])


async def test_diff_and_audit_explain_what_they_need(tmp_path):
    error = await run("fl_produce", {"action": "diff"}, expect_error=True)
    assert "diff needs template" in error
    assert "audit needs template" in await run("fl_produce", {"action": "audit"}, expect_error=True)
    junk = tmp_path / "junk.flp"
    junk.write_bytes(b"not a project")
    error = await run("fl_produce", {"action": "audit", "template": str(junk)}, expect_error=True)
    assert "junk.flp" in error and "not an FL Studio project" in error
    missing = await run(
        "fl_produce", {"action": "audit", "template": str(tmp_path / "no.flp")}, expect_error=True
    )
    assert "no.flp" in missing


async def test_apply_still_works_on_an_fl_without_an_undo_history(fl, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    draft.set_on(True)
    await run("fl_transport", {"action": "tempo", "value": 150})
    done = await run("fl_transport", {"action": "apply"})
    assert done["applied"] == 1 and "no checkpoint" in done["undo"] and fl.fake.bpm == 150.0
