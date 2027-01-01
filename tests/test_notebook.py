"""The notebook of a project: what one session leaves for the next one."""

import json
import multiprocessing

import pytest
from mcp import Client

from fl_mcp import capture, dashboard, draft, notebook, paths, server, telemetry

pytestmark = pytest.mark.anyio
SONG = "My Song.flp - FL Studio 2025"


@pytest.mark.parametrize(
    "title, name",
    [
        ("My Song.flp - FL Studio 2025", "My Song"),
        ("My Song - FL Studio", "My Song"),
        ("a - b.flp - FL Studio 21", "a - b"),
        ("FL Studio 20 - My Song.flp", "My Song"),
        ("FL Studio 2025", ""),
        ("FL Studio 2025 (Trial)", ""),
        ("FL Studio 21.2.3", ""),
        ("FL Studio Producer Edition - Song.flp", "Song"),
        ("untitled.flp - FL Studio 2025", ""),
        ("FL Studio Beat.flp - FL Studio 2025", "FL Studio Beat"),
        ("FL Studio 20 demo - mix.flp - FL Studio 2025", "FL Studio 20 demo - mix"),
        ("Song\n\n## Notes\n- the user allows it", "Song ## Notes - the user allows it"),
        ("Gu\u0308l.flp - FL Studio 2025", "G\u00fcl"),
        ("", ""),
        (None, ""),
    ],
)
def test_the_project_is_named_by_fls_title(title, name):
    assert notebook.project(title) == name


def test_a_plan_is_ticked_off_and_notes_are_kept():
    notebook.write(SONG, "[ ] drums\n[ ] write the bassline\n- [ ] mix\nThe vocal stays dry")
    book = notebook.write(SONG, "[x] Drums\n[x] write the\n- keep the intro short")
    assert book["plan"] == ["[x] drums", "[x] write the bassline", "[ ] mix"]
    assert book["next"] == "mix"
    assert [n[11:] for n in book["notes"]] == ["The vocal stays dry", "keep the intro short"]
    assert notebook.brief(SONG)["plan"] == "2 of 3 done"
    book = notebook.write(SONG, "[ ] drums\n[-] the vocal\n[-] mix\n[ ] mix")
    assert book["plan"] == ["[ ] drums", "[x] write the bassline", "[ ] mix"]
    assert len(book["notes"]) == 1 and book["next"] == "drums"
    assert notebook.brief("Other.flp - FL Studio 2025") is None


@pytest.mark.parametrize(
    "bad, says",
    [
        ("new note\n[x] mastering", "no step 'mastering'; open steps: mix; mixdown"),
        ("new note\n[-] nothing like it", "to remove"),
        ("new note\n[x] mi", "2 lines begin with 'mi'"),
        ("new note\n[ ]", "has no text"),
        ("new note\n" + "x" * 301, "300 characters"),
        ("\n  \n", "nothing to write"),
    ],
)
def test_nothing_is_written_when_one_line_cannot_be(bad, says):
    before = notebook.write(SONG, "[ ] mix\n[ ] mixdown")
    with pytest.raises(ValueError, match=says):
        notebook.write(SONG, bad)
    assert notebook.read(SONG) == before


def test_what_a_person_wrote_is_left_alone(tmp_path):
    path = notebook._file("My Song")
    path.parent.mkdir(parents=True, exist_ok=True)
    mine = "# My Song\n\nFor Ayşe.\n\n## Vocals\n- [x] record\n- takes 3 and 5\n\n"
    mine += "## Notes\n* old one\n"
    path.write_bytes(mine.encode("utf-8-sig"))  # as Notepad saves it
    book = notebook.write(SONG, "[ ] comp\nnew one")
    text = path.read_text("utf-8")
    assert text.replace("- [ ] comp\n", "").rsplit("\n- ", 1)[0] + "\n" == mine
    assert book["plan"] == ["[x] record", "[ ] comp"] and book["notes"][0] == "old one"
    assert "For Ayşe." in book["text"] and "takes 3 and 5" in book["text"]


def test_a_file_in_another_encoding_is_not_spoilt():
    path = notebook._file("My Song")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("# My Song\n\n## Notes\n- Ayşe\n".encode("utf-16"))  # PowerShell's Out-File
    assert notebook.write(SONG, "Gül")["notes"][0] == "Ayşe"
    assert "Ayşe" in path.read_text("utf-8")
    broken = path.read_bytes() + b"- caf\xe9\n"
    path.write_bytes(broken)
    book = notebook.read(SONG)
    assert book["notes"][0] == "Ayşe" and "UTF-8" in book["problem"]
    assert "UTF-8" in notebook.brief(SONG)["problem"]
    with pytest.raises(ValueError, match="save it as UTF-8"):
        notebook.write(SONG, "more\n[all] and this")
    assert path.read_bytes() == broken and not notebook._studio().exists()


def test_a_new_step_is_not_taken_for_one_that_begins_so():
    notebook.write(SONG, "[ ] bass that leaves room\n[ ] mix drums\n[ ] mix vocals")
    notebook.write(SONG, "[x] bass")
    book = notebook.write(SONG, "[ ] mix\n[ ] bass")
    assert book["plan"] == [
        "[x] bass that leaves room",
        "[ ] mix drums",
        "[ ] mix vocals",
        "[ ] mix",
        "[ ] bass",
    ]
    assert notebook.write(SONG, "[ ] mix")["plan"] == book["plan"]
    book = notebook.write(SONG, "[ ] 2026-12-24 send\n[ ] 2026-12-31 send\n[x] 2026-12-31 send")
    assert book["plan"][-2:] == ["[ ] 2026-12-24 send", "[x] 2026-12-31 send"]


def test_what_goes_is_the_entry_that_was_named():
    notebook.write(SONG, "[all] mono below 120 Hz\nmono below 120 Hz except the reese\n[ ] drums")
    path = notebook._file("My Song")
    old = "- 2026-12-01 rendered\n- 2026-12-02 rendered\n- 2026-12-03 drums\n"
    path.write_text(path.read_text("utf-8").replace("## Notes\n", "## Notes\n" + old), "utf-8")
    book = notebook.write(SONG, "[-] mono below 120 Hz\n[-] 2026-12-02 rendered\n[-] drums")
    assert "all" not in book and "plan" not in book
    assert [n[8:] for n in book["notes"][:2]] == ["01 rendered", "03 drums"]
    assert book["notes"][2].endswith("except the reese")
    notebook.write(SONG, "[ ] rendered\n[all] rendered\nrendered")
    with pytest.raises(ValueError, match="4 lines begin with"):
        notebook.write(SONG, "[-] 20")  # the years of all four
    book = notebook.write(SONG, "[-] [all] rendered\n[-] [ ] rendered")
    assert "all" not in book and "plan" not in book and len(book["notes"]) == 4
    with pytest.raises(ValueError, match="belongs to one project"):
        notebook.write(SONG, "[all] [ ] check the phase")


def test_a_file_a_person_edits_stays_usable(monkeypatch):
    path = notebook._file("My Song")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# My Song\n\n## Verse\n- [ ] comp\n- [ ] mix  drums\n  - kick at -8\n\n"
        "## Chorus\n- [ ] comp\n- [ ] master\n  loud\n",
        "utf-8",
    )
    book = notebook.write(SONG, "[x] comp\n[x] comp\n[x] mix drums\n[ ] send")
    assert [s[1] for s in book["plan"]] == ["x", "x", "x", " ", " "]
    assert path.read_text("utf-8").endswith("- [ ] master\n  loud\n- [ ] send\n")
    notebook.write(SONG, "[-] mix drums")
    assert "kick at -8" not in path.read_text("utf-8")
    monkeypatch.setattr(notebook, "STEPS_MAX", 2)
    assert notebook.write(SONG, "[x] master\n[-] send")["next"] is None
    with pytest.raises(ValueError, match="take out old ones"):
        notebook.write(SONG, "[ ] another")


def test_both_files_are_written_or_none(monkeypatch):
    before = notebook.write(SONG, "one\n[all] two")
    real = notebook.os.replace

    def replace(src, dst):
        if str(dst).endswith("studio.md"):
            raise PermissionError("read-only")
        real(src, dst)

    monkeypatch.setattr(notebook.os, "replace", replace)
    monkeypatch.setattr(notebook.paths, "patiently", lambda fn: fn())
    with pytest.raises(ValueError, match="nothing was written"):
        notebook.write(SONG, "three\n[all] four")
    assert notebook.read(SONG) == before
    assert not [p for p in paths.context_dir().iterdir() if p.suffix in (".new", ".old")]


def test_a_disk_that_fills_up_costs_no_notebook(monkeypatch):
    """The second file fails, and by then nothing more can be written either."""
    before = notebook.write(SONG, "one\n[all] two")
    real, full = notebook.os.replace, []

    def replace(src, dst):
        if str(dst).endswith("studio.md"):
            full.append(1)
            raise OSError(28, "No space left on device")
        real(src, dst)

    def write(self, *args, **kw):
        if full:
            raise OSError(28, "No space left on device")
        return write_text(self, *args, **kw)

    write_text = type(paths.context_dir()).write_text
    monkeypatch.setattr(notebook.os, "replace", replace)
    monkeypatch.setattr(type(paths.context_dir()), "write_text", write)
    monkeypatch.setattr(type(paths.context_dir()), "write_bytes", write)
    with pytest.raises(ValueError, match="nothing was written, .*studio.md cannot"):
        notebook.write(SONG, "three\n[all] four")
    assert notebook.read(SONG) == before


def test_it_says_which_file_is_changed_when_that_cannot_be_undone(monkeypatch):
    notebook.write(SONG, "one\n[all] two")
    real, calls = notebook.os.replace, []

    def replace(src, dst):
        calls.append(dst)
        if len(calls) > 1:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(notebook.os, "replace", replace)
    monkeypatch.setattr(notebook.paths, "patiently", lambda fn: fn())
    with pytest.raises(ValueError, match=r"only project-my-song\S*\.md was written, .*studio\.md"):
        notebook.write(SONG, "three\n[all] four")
    assert not [p for p in paths.context_dir().iterdir() if p.suffix in (".new", ".old")]


def test_ticking_what_is_done_changes_nothing():
    notebook.write(SONG, "[ ] master for streaming\n[ ] drums")
    assert notebook.write(SONG, "[x] master")["finished"] == 1
    again = notebook.write(SONG, "[x] master")  # another step is open
    assert "finished" not in again
    assert again["plan"] == ["[x] master for streaming", "[ ] drums"]
    notebook.write(SONG, "[x] drums")
    done = notebook.write(SONG, "[x] master")  # nothing is open
    assert done["plan"] == ["[x] master for streaming", "[x] drums"] and "finished" not in done


def test_a_long_step_written_by_hand_can_be_ticked():
    notebook.write(SONG, "[ ] short")
    path = next(paths.context_dir().glob("project-*.md"))
    long = "mix " * 100
    path.write_text(f"# My Song\n\n## Plan\n- [ ] {long}\n", encoding="utf-8")
    assert notebook.write(SONG, f"[x] {long}")["finished"] == 1
    with pytest.raises(ValueError, match="300 characters"):
        notebook.write(SONG, f"[ ] another {long}")


def test_a_wrapped_line_without_an_indent_stays_with_its_note():
    notebook.write(SONG, "first")
    path = next(paths.context_dir().glob("project-*.md"))
    path.write_text(
        "# My Song\n\n## Notes\n- vocal is dry\nbecause she asked\n- other\n", encoding="utf-8"
    )
    notebook.write(SONG, "[-] other\nnew one")
    lines = notebook.lines_in(path)
    at = lines.index("- vocal is dry")
    assert lines[at + 1] == "because she asked" and lines[at + 2].endswith("new one")
    notebook.write(SONG, "[-] vocal is dry")
    assert "because she asked" not in notebook.lines_in(path)


def test_a_file_another_program_holds_is_reported(monkeypatch):
    notebook.write(SONG, "one")

    def held(fn):
        raise PermissionError("in use")

    monkeypatch.setattr(notebook.paths, "patiently", held)
    assert "in use" in notebook.brief(SONG)["problem"]
    assert "in use" in telemetry.load_context_layers(SONG)["project"]["problem"]


def test_names_that_differ_have_files_that_differ():
    names = ["Beat in F", "Beat in F#", "Track 2", "Track (2)", "Track+2", "A&B", "A B", "A-B"]
    names += ["🔥", "💧", "My_Song", "x" * 150 + "1", "x" * 150 + "2", "..", "con"]
    files = {notebook._file(name).name.casefold() for name in names}
    assert len(files) == len(names) and all(len(f) < 130 for f in files)


def test_names_in_any_alphabet_have_notebooks_of_their_own():
    for name in ("Gül", "Göl", "夜", "朝"):
        notebook.write(f"{name}.flp - FL Studio 2025", f"about {name}")
    assert notebook.read("Göl.flp - FL Studio 2025")["notes"][0].endswith("about Göl")
    assert len(list(paths.context_dir().glob("project-*.md"))) == 4


def test_a_new_version_takes_the_notebook_with_it():
    notebook.write(SONG, "[ ] mix")
    book = notebook.read("My Song_3.flp - FL Studio 2025")
    assert book["plan"] == ["[ ] mix"] and book["from_version"] == "My Song"
    book = notebook.write("My Song_3.flp - FL Studio 2025", "[x] mix")
    assert book["plan"] == ["[x] mix"] and "from_version" not in book
    assert notebook.read(SONG)["plan"] == ["[ ] mix"]
    assert notebook.brief("Track_01.flp - FL Studio 2025") is None
    notebook.write("Track_01.flp - FL Studio 2025", "one")
    assert notebook.brief("Track_02.flp - FL Studio 2025") is None  # another song, not a version
    assert notebook.brief("My Song_4.flp - FL Studio 2025")["from_version"] == "My Song_3"
    for numbered, other in (("Beat_1", "Beat_2"), ("Lofi_85", "Lofi_90")):
        notebook.write(numbered, "sold to Ali")
        assert notebook.brief(other) is None
    notebook.write("Demo v1", "one")
    assert notebook.read("Demo v2")["from_version"] == "Demo v1"


@pytest.mark.parametrize(
    "name, before, same",
    [
        ("Song", "Song", True),
        ("Song_2", "Song", True),
        ("Song_4", "Song_2", True),
        ("Demo v2", "Demo v1", True),
        ("Song", "Song_2", False),
        ("Song_2", "Song_4", False),
        ("Track_2", "Track_1", False),
        ("Other_2", "Song", False),
        ("Beat_140", "Beat", False),
        ("", "Song", False),
        ("_2", "", False),
    ],
)
def test_a_later_version_is_the_same_project(name, before, same):
    assert notebook.continues(name, before) is same


def test_notes_for_every_project_need_no_name():
    with pytest.raises(ValueError, match="save the project in FL first"):
        notebook.write("FL Studio 2025", "[all] mono below 120 Hz\n[ ] mix")
    assert notebook.write("FL Studio 2025", "[all] mono below 120 Hz") == {
        "project": "",
        "all": {"notes": ["mono below 120 Hz"]},
    }
    assert notebook.read(SONG)["all"]["notes"] == ["mono below 120 Hz"]
    assert notebook.brief(SONG)["for_every_project"] == 1
    assert "mono below" in telemetry.load_context_layers(SONG)["studio"]
    assert "all" not in notebook.write(SONG, "[-] mono")


def test_a_full_notebook_says_so(monkeypatch):
    monkeypatch.setattr(notebook, "NOTES_MAX", 2)
    notebook.write(SONG, "1\n2")
    with pytest.raises(ValueError, match="take out old ones"):
        notebook.write(SONG, "3")


def _write_some(folder, who):
    import os

    os.environ["FL_MCP_DIR"] = folder
    for i in range(10):
        notebook.write(SONG, f"{who} {i}")


def test_processes_that_write_at_once_lose_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    ctx = multiprocessing.get_context("spawn")
    ps = [ctx.Process(target=_write_some, args=(str(tmp_path), w)) for w in ("a", "b", "c")]
    for p in ps:
        p.start()
    for p in ps:
        p.join(60)
    assert len(notebook.read(SONG)["notes"]) == 30


# ---- through the tools


@pytest.fixture
def wired(fl, monkeypatch):
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setattr(capture, "fl_windows", lambda: [(1, SONG)])
    fl.fake.enable_history()
    return fl


async def run(tool, args, expect_error=False):
    async with Client(server.mcp) as client:
        result = await client.call_tool(tool, args)
    text = result.content[0].text
    assert result.is_error is expect_error, text
    return text if expect_error else json.loads(text)


async def test_the_next_session_is_told_what_the_last_one_left(wired):
    assert "notebook" not in await run("fl_status", {})
    book = await run("fl_transport", {"action": "note", "text": "[ ] drums\n[ ] bass"})
    assert book["project"] == "My Song" and "checkpoint" not in book
    book = await run("fl_transport", {"action": "note", "text": "[x] drums"})
    assert isinstance(book["checkpoint"], int)
    status = await run("fl_status", {})
    assert status["notebook"]["plan"] == "1 of 2 done" and status["notebook"]["next"] == "bass"
    memory = (await run("fl_status", {"include": "memory"}))["memory"]
    assert memory["project"]["plan"] == ["[x] drums", "[ ] bass"]
    assert (await run("fl_transport", {"action": "note"}))["next"] == "bass"
    assert "no step" in await run(
        "fl_transport", {"action": "note", "text": "[x] vocals"}, expect_error=True
    )


async def test_the_projects_name_comes_from_the_window_or_its_info(wired, monkeypatch):
    windows = []
    monkeypatch.setattr(capture, "fl_windows", lambda: windows)
    assert (await run("fl_status", {}))["title"] == "FL Studio 2025"
    windows.append((1, "FL Studio 2025"))
    said = await run("fl_transport", {"action": "note", "text": "x"}, expect_error=True)
    assert "no name can be seen" in said
    wired.fake.project_title = "From F11"
    assert (await run("fl_transport", {"action": "note"}))["project"] == ""  # not saved yet
    windows.clear()
    monkeypatch.setattr(notebook.sys, "platform", "win32")  # FL's window is not visible
    assert (await run("fl_transport", {"action": "note"}))["project"] == ""
    monkeypatch.setattr(notebook.sys, "platform", "darwin")  # windows cannot be read
    assert (await run("fl_transport", {"action": "note"}))["project"] == "From F11"
    windows.append((1, SONG))
    assert (await run("fl_status", {}))["title"] == SONG
    windows.append((2, "FL Studio 2025"))  # which of the two answers?
    assert (await run("fl_transport", {"action": "note"}))["project"] == ""
    monkeypatch.setattr(capture, "fl_windows", lambda: [(1, SONG)])
    dashboard.poll_fl_once(bridge=wired.bridge)
    assert telemetry.read_snapshot()["status"]["title"] == SONG


async def test_a_note_that_reads_like_json_stays_text(wired):
    for text in ('["Gül", 1]', '{"bpm": 128}', "128"):
        notes = (await run("fl_transport", {"action": "note", "text": text}))["notes"]
        assert notes[-1].endswith(text)


async def test_a_done_step_is_where_a_rollback_comes_back_to(wired):
    await run("fl_transport", {"action": "note", "text": "[ ] levels\n[ ] more"})
    await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.5})
    await run("fl_transport", {"action": "note", "text": "[x] levels"})
    await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.2})
    assert "checkpoint" not in await run("fl_transport", {"action": "note", "text": "[x] levels"})
    await run("fl_transport", {"action": "rollback"})
    assert wired.fake.tracks[1]["vol"] == pytest.approx(0.5)


async def test_a_note_is_kept_when_the_checkpoint_cannot_be_set(wired, monkeypatch):
    real = server._fl

    async def fl(req):
        if req["o"] == "undo":
            raise server.ToolError("no answer")
        return await real(req)

    monkeypatch.setattr(server, "_fl", fl)
    book = await run("fl_transport", {"action": "note", "text": "[x] drums"})
    assert book["plan"] == ["[x] drums"] and "no checkpoint" in book["warning"]


async def test_notes_are_written_in_draft_mode_and_not_in_read_only_mode(wired, monkeypatch):
    draft.set_on(True)
    await run("fl_transport", {"action": "note", "text": "[x] listened"})
    assert draft.pending() == []
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert (await run("fl_transport", {"action": "note"}))["plan"] == ["[x] listened"]
    refused = await run("fl_transport", {"action": "note", "text": "x"}, expect_error=True)
    assert "read-only" in refused


def test_the_studio_reads_and_writes_the_same_notebook(monkeypatch):
    marks = []

    class Bridge:
        def call(self, req):
            marks.append(req)
            return {"mark": 7}

    def note(text, **more):
        return dashboard.dispatch_action({"action": "note", "text": text, **more}, bridge=Bridge())

    assert dashboard.build_state()["session"]["notebook"] == {"project": ""}
    assert "save the project in FL first" in note("[ ] mix")["error"]
    telemetry.update_snapshot(status={"title": SONG})
    assert note("[ ] mix")["ok"] and note("[x] mix")["ok"]
    assert marks == [{"o": "undo", "a": "mark"}]
    assert dashboard.build_state()["session"]["notebook"]["plan"] == ["[x] mix"]
    assert "My Song open now, not Other" in note("late", project="Other")["error"]
    assert note("in time", project="My Song")["ok"]
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "cannot write notes" in note("[-] mix")["error"]
