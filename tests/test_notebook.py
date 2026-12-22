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
        ("untitled.flp - FL Studio 2025", ""),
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
    path.write_bytes("# x\nDüz".encode("cp1254"))
    assert notebook.read(SONG)["text"].startswith("D")  # another code page is no crash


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


def test_notes_for_every_project_need_no_name():
    with pytest.raises(ValueError, match="save the project in FL first"):
        notebook.write("FL Studio 2025", "[all] mono below 120 Hz\n[ ] mix")
    assert notebook.write("FL Studio 2025", "[all] mono below 120 Hz") == {
        "project": "",
        "all": {"notes": ["mono below 120 Hz"]},
    }
    assert notebook.read(SONG)["all"]["notes"] == ["mono below 120 Hz"]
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
    assert (await run("fl_transport", {"action": "note"}))["project"] == "From F11"
    windows[0] = (1, SONG)
    assert (await run("fl_status", {}))["title"] == SONG
    windows.append((2, "Other.flp - FL Studio 2025"))  # which of the two answers?
    assert (await run("fl_transport", {"action": "note"}))["project"] == "From F11"
    monkeypatch.setattr(capture, "fl_windows", lambda: [(1, SONG)])
    dashboard.poll_fl_once(bridge=wired.bridge)
    assert telemetry.read_snapshot()["status"]["title"] == SONG


async def test_a_note_that_reads_like_json_stays_text(wired):
    for text in ('["a", 1]', '{"bpm": 128}', "128"):
        notes = (await run("fl_transport", {"action": "note", "text": text}))["notes"]
        assert notes[-1].endswith(text)


async def test_a_done_step_is_where_a_rollback_comes_back_to(wired):
    await run("fl_transport", {"action": "note", "text": "[ ] levels\n[ ] more"})
    await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.5})
    await run("fl_transport", {"action": "note", "text": "[x] levels"})
    await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.2})
    await run("fl_transport", {"action": "rollback"})
    assert wired.fake.tracks[1]["vol"] == pytest.approx(0.5)


async def test_notes_are_written_in_draft_mode_and_not_in_read_only_mode(wired, monkeypatch):
    draft.set_on(True)
    await run("fl_transport", {"action": "note", "text": "[x] listened"})
    assert draft.pending() == []
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert (await run("fl_transport", {"action": "note"}))["plan"] == ["[x] listened"]
    refused = await run("fl_transport", {"action": "note", "text": "x"}, expect_error=True)
    assert "read-only" in refused


def test_the_studio_reads_and_writes_the_same_notebook(monkeypatch):
    def note(text):
        return dashboard.dispatch_action({"action": "note", "text": text})

    assert dashboard.build_state()["session"]["notebook"] == {"project": ""}
    assert "save the project in FL first" in note("[ ] mix")["error"]
    telemetry.update_snapshot(status={"title": SONG})
    assert note("[ ] mix")["ok"] and note("[x] mix")["ok"]
    assert dashboard.build_state()["session"]["notebook"]["plan"] == ["[x] mix"]
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "cannot write notes" in note("[-] mix")["error"]
