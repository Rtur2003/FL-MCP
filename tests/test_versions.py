"""The earlier versions of a project: found, told apart, and brought back as a new file."""

import json
import os

import pytest

from fl_mcp import flp, paths, roundtrip, server, versions
from fl_mcp.flp import Flp
from tests.flpgen import template


def project(path, tempo=130, at=1000.0, change=None):
    p = Flp.parse(template(sampler=True, inserts=3))
    p.set_tempo(tempo)
    if change:
        change(p)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(p.dumps())
    os.utime(path, (at, at))
    return path


@pytest.fixture
def song(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "fl_user_dir", lambda: tmp_path / "FL Studio")
    projects = tmp_path / "FL Studio" / "Projects"
    kept = projects / "Backup"
    file = project(projects / "Album" / "Song_3.flp", 130, 9000)
    project(kept / "Song_3 (overwritten at 9h05).flp", 120, 5000)
    project(kept / "Song_3 (autosaved at 10h15)_2.flp", 130, 7000)
    project(kept / "Other (autosaved at 10h15).flp", 99, 8000)
    project(file.with_name("Song_2.flp"), 130, 3000, lambda p: p.rename_insert(2, "Vox"))
    project(file.with_name("Songbird.flp"), 99, 4000)
    return file


def test_every_kind_of_copy_is_listed_newest_first(song):
    (song.parent / "Song_3.flp.bak").write_bytes(song.read_bytes())
    os.utime(song.parent / "Song_3.flp.bak", (6000, 6000))
    copy = roundtrip.back_up(song.resolve(), song.read_bytes(), 1.0)
    os.utime(copy, (6500, 6500))
    found = [(v["kind"], v["file"].name) for v in versions.find(song)]
    assert found == [
        ("autosaved", "Song_3 (autosaved at 10h15)_2.flp"),
        ("before an edit", copy.name),
        ("bak", "Song_3.flp.bak"),
        ("overwritten", "Song_3 (overwritten at 9h05).flp"),
        ("saved", "Song_2.flp"),
    ]


def test_each_says_what_was_changed_after_it(song):
    rows = versions.show(song)["rows"]
    assert [r[0] for r in rows] == [1, 2, 3]
    assert rows[0][3] == "nothing" and rows[1][3] == "tempo 120.0 to 130.0"
    assert rows[2][3] == "mixer: 1 changed (Vox)"


def test_a_version_comes_back_as_a_new_file(song):
    before = song.read_bytes()
    out = versions.restore(song, "2")
    made = song.parent / next(f.name for f in song.parent.iterdir() if "(from " in f.name)
    assert str(made) == out["restored"] and Flp.open(made).tempo == 120
    assert song.read_bytes() == before
    with pytest.raises(ValueError, match="there are 3, 1 is the newest"):
        versions.restore(song, "9")


def test_a_copy_that_runs_out_of_disk_leaves_no_half_file(song, monkeypatch):
    def full_disk(src, dst, *args, **kwargs):
        with open(dst, "wb") as fh:
            fh.write(b"half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(versions.shutil, "copy2", full_disk)
    with pytest.raises(OSError):
        versions.restore(song, "2")
    assert [f.name for f in song.parent.iterdir() if "(from " in f.name or ".part" in f.name] == []


def test_a_damaged_copy_is_named_and_not_restored(song):
    bad = song.with_name("Song_4.flp")
    bad.write_bytes(b"FLhd nothing")
    rows = versions.show(song)["rows"]
    assert rows[0][3].startswith("cannot be read")
    with pytest.raises(flp.FlpError):
        versions.restore(song, "1")


def test_a_version_comes_back_when_the_present_project_is_damaged(song):
    song.write_bytes(song.read_bytes()[:40])
    made = versions.restore(song, "1")["restored"]
    assert Flp.open(made).tempo == 130


@pytest.mark.anyio
async def test_the_tool_lists_compares_and_restores(song):
    async def diff(plan=None):
        return json.loads(await server.fl_produce("diff", template=str(song), plan=plan))

    assert (await diff())["versions"] == 3
    assert (await diff("2"))["tempo"] == [120.0, 130.0]
    assert "(from " in (await diff("restore 2"))["restored"]
