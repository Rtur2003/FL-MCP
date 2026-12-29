"""FL_MCP_ALLOWED_DIRS: the folders this server may read from and write to."""

import json
import os
import time
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from fl_mcp import flp, graft, library, paths, produce, server


@pytest.fixture
def box(tmp_path, monkeypatch):
    inside, outside = tmp_path / "music", tmp_path / "private"
    inside.mkdir()
    outside.mkdir()
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "fl"))
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(tmp_path / "user"))
    monkeypatch.setenv("FL_MCP_ALLOWED_DIRS", str(inside))
    return inside, outside


def test_without_the_setting_every_folder_is_allowed(tmp_path, monkeypatch):
    monkeypatch.delenv("FL_MCP_ALLOWED_DIRS", raising=False)
    assert paths.allowed_dirs() is None and paths.allowed(tmp_path / "a") == tmp_path / "a"


def test_named_folders_and_the_own_ones_are_allowed(box, tmp_path):
    inside, outside = box
    for path in (inside / "a.wav", tmp_path / "data" / "x.wav", tmp_path / "user" / "Projects"):
        assert paths.allowed(path) == path
    for path in (outside / "a.wav", inside / ".." / "private" / "a.wav", f"{inside}x/a.wav"):
        with pytest.raises(ValueError, match="none of the folders"):
            paths.allowed(path)


def test_a_link_counts_as_what_it_leads_to(box):
    inside, outside = box
    try:
        (inside / "door").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("no right to make links here")
    with pytest.raises(ValueError, match="none of the folders"):
        paths.allowed(inside / "door" / "a.wav")


@pytest.mark.parametrize(
    "args",
    [
        {"path": "{out}/a.wav"},
        {"path": "{in}/a.wav, {out}/b.wav"},
        {"sounds": "kick={in}/a.wav; snare={out}/b.wav"},
        {"plan": '[{{"op": "x", "sample": "{out}/b.wav"}}]'},
        {"out_dir": "{in}/../private"},
    ],
)
def test_a_path_in_any_argument_is_checked(box, args):
    inside, outside = (p.as_posix() for p in box)
    filled = {k: v.replace("{out}", outside).replace("{in}", inside) for k, v in args.items()}
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths(filled)


def test_words_and_allowed_files_pass(box, monkeypatch):
    inside, outside = box
    server._check_paths(
        {"path": f"{inside}/a.wav", "genre": "house", "ops": "slice grid=1/8; order 0 1", "n": 3}
    )
    (outside / "song.flp").write_bytes(b"")
    monkeypatch.chdir(outside)
    with pytest.raises(ToolError):  # a name alone, found in the working folder
        server._check_paths({"template": "song.flp"})


def test_a_score_cannot_reach_out(box):
    inside, outside = box
    with pytest.raises(ValueError, match="none of the folders"):
        flp._full_path(str(outside / "a.wav"))
    with pytest.raises(ValueError, match="none of the folders"):
        graft.split(f"{outside / 'a.flp'}#Lead")


@pytest.mark.anyio
async def test_the_tool_call_is_refused(box):
    _, outside = box
    tool = next(t for t in server._tools(False) if t.name == "fl_audio")
    with pytest.raises(ToolError, match="none of the folders"):
        await tool.fn(action="analyze", path=str(outside / "a.wav"))
    assert os.environ["FL_MCP_ALLOWED_DIRS"] and json.dumps(paths.diagnostics())


def test_a_working_folder_goes_away_and_takes_old_ones_of_a_crash_with_it(tmp_path):
    old, new, other = (tmp_path / n for n in ("fl-mcp-scratch-a", "fl-mcp-scratch-b", "songs"))
    for folder in (old, new, other):
        folder.mkdir()
        (folder / "x.wav").write_bytes(b"x")
    long_ago = time.time() - 90_000
    for folder in (old, other):
        os.utime(folder, (long_ago, long_ago))
    with paths.scratch(tmp_path) as made:
        assert Path(made).parent == tmp_path
    assert sorted(p.name for p in tmp_path.iterdir()) == [new.name, other.name]


@pytest.mark.skipif(os.name != "nt", reason="only Windows has them")
@pytest.mark.parametrize("name", ["CON", "nul.txt", "COM1.wav", "lpt9.flp", "AUX:stream", "PRN.x"])
def test_a_device_name_is_no_file_even_inside_a_named_folder(box, name):
    inside, _ = box
    with pytest.raises(ValueError, match="device name"):
        paths.allowed(inside / name)
    with pytest.raises(ValueError, match="device name"):
        paths.read_whole(inside / name)


@pytest.mark.skipif(os.name != "nt", reason="only Windows has them")
def test_a_drive_relative_path_is_checked_in_any_argument(box, monkeypatch):
    _, outside = box
    monkeypatch.chdir(outside)  # "C:new.wav" is relative to the folder last used on drive C
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths({"out_dir": f"{outside.drive}new.wav"})


def test_a_folder_too_broad_to_name_is_not_allowed(box, monkeypatch):
    inside, _ = box
    monkeypatch.setattr(paths, "fl_install_dirs", lambda: [Path.home(), inside / "fl"])
    with pytest.raises(ValueError, match="none of the folders"):
        paths.allowed(Path.home() / "Music" / "a.wav")
    assert paths.allowed(inside / "fl" / "FL64.exe") == inside / "fl" / "FL64.exe"


def test_a_path_argument_is_checked_even_without_a_slash_or_a_file(box, monkeypatch):
    inside, outside = box
    monkeypatch.chdir(outside)
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths({"out_dir": "exports"})
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths({"project": "song.flp#Lead"})
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths({"path": "mic x/../secret.wav"})  # no "mic 5s"
    monkeypatch.chdir(inside)
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths({"path": f"{inside}/a=b/../../secret.wav"})


def test_words_the_file_fields_take_still_pass(box, monkeypatch):
    inside, outside = box
    monkeypatch.chdir(outside)
    server._check_paths({"path": "mic 5s"})
    server._check_paths({"path": "latest", "template": "auto", "out_dir": ""})
    server._check_paths({"plan": '{"tempo": 120, "channels": []}'})
    server._check_paths({"sounds": "kick=fst:Fruity Balance; snare=sf2:drums.sf2; hat"})
    server._check_paths({"path": f"{inside}/song.flp#Lead, {inside}/b.wav"})


@pytest.mark.parametrize(
    "args",
    [
        {"path": "%x/../{up}"},
        {"path": "fst:x/../{up}"},
        {"sounds": "kick=fst:x/../{up}"},
        {"sounds": "kick=%x%/../{up}"},
        {"sounds": "kick={in}/a.flp#/../../private/s.wav"},
        {"sounds": "auto; vocal={in}/a,b/../../private/s.wav"},
    ],
)
def test_a_step_back_over_a_folder_that_is_not_there_is_seen(box, monkeypatch, args):
    """Windows opens `fst:x/../a.wav` as `a.wav`."""
    inside, _ = box
    monkeypatch.chdir(inside)
    filled = {
        k: v.replace("{up}", "../private/s.wav").replace("{in}", inside.as_posix())
        for k, v in args.items()
    }
    with pytest.raises(ToolError, match="none of the folders"):
        server._check_paths(filled)


def test_what_reads_a_named_file_checks_it_once_more(box, monkeypatch):
    inside, outside = box
    (outside / "s.wav").write_bytes(b"RIFF")
    monkeypatch.chdir(inside)
    with pytest.raises(ValueError, match="none of the folders"):
        flp._full_path("%x/../../private/s.wav")
    with pytest.raises(ValueError, match="none of the folders"):
        produce._resolve_sound_spec((outside / "s.wav").as_posix(), library)
    with pytest.raises(ValueError, match="none of the folders"):
        produce.voice_in(f"auto; vocal={(outside / 's.wav').as_posix()}")
    own = "%FLStudioFactoryData%/Data/Patches/Packs/Drums/Kick.wav"
    assert flp._full_path(own) == own == produce._resolve_sound_spec(own, library)
    server._check_paths({"sounds": f"kick={own}"})
