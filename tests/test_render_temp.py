"""A render that fails before FL starts leaves no folder of its own behind."""

import pytest

from fl_mcp import flp, render
from fl_mcp.flp import Flp
from tests.flpgen import template

NEW = "25.2.5.5319"


def never(cmd):
    raise AssertionError("FL must not start in these tests")


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "empty.flp"
    path.write_bytes(template(version=NEW, channels=(), inserts=4, clips=0))
    exe = tmp_path / "FL64.exe"
    exe.write_bytes(b"")
    return path, exe


def test_a_split_render_with_no_stems_leaves_no_folder(project, tmp_path):
    path, exe = project
    root = tmp_path / "renders"
    with pytest.raises(ValueError, match="no stems"):
        render.render(
            path, "wav", exe=exe, popen=never, workdir=root, keep=False,
            split_mixer=True, out_dir=tmp_path / "out",
        )  # fmt: skip
    assert list(root.iterdir()) == []


def test_a_copy_that_fails_leaves_no_folder(project, tmp_path, monkeypatch):
    path, exe = project
    root = tmp_path / "renders"

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(render, "_copy", full)
    with pytest.raises(OSError):
        render.render(
            path, "wav", exe=exe, popen=never, workdir=root, keep=False,
            always_copy=True, out_dir=tmp_path / "out",
        )  # fmt: skip
    assert list(root.iterdir()) == []


def test_a_render_that_is_kept_keeps_its_folder_when_it_fails(project, tmp_path):
    path, exe = project
    root = tmp_path / "renders"
    with pytest.raises(ValueError, match="no stems"):
        render.render(
            path, "wav", exe=exe, popen=never, workdir=root, split_mixer=True,
            out_dir=tmp_path / "out",
        )  # fmt: skip
    assert len(list(root.iterdir())) == 1


def test_a_render_stopped_while_it_waits_for_its_turn_gives_the_lock_back(tmp_path, monkeypatch):
    from fl_mcp import jobs, locks

    closed = []

    class File:
        def close(self):
            closed.append(True)

    monkeypatch.setattr(render, "open", lambda *args: File(), raising=False)
    monkeypatch.setattr(locks, "take", lambda file, wait: False)

    def stopped(doing, share=None):
        raise jobs.Stopped("cancelled")

    monkeypatch.setattr(jobs, "say", stopped)
    with pytest.raises(jobs.Stopped):
        render._wait_for_turn(tmp_path, lambda seconds: None)
    assert closed == [True]


def test_only_the_named_inserts_get_a_stem_project(tmp_path):
    sf = pytest.importorskip("soundfile")
    np = pytest.importorskip("numpy")
    base = tmp_path / "base.flp"
    base.write_bytes(template(version=NEW, sampler=True, inserts=6, clips=0))
    sf.write(tmp_path / "s.wav", np.zeros((441, 2)), 44100)
    channel = {"kind": "sampler", "sample": str(tmp_path / "s.wav"), "events": [[0, 4, 60, 100]]}
    channels = [{"name": f"Part {n}", "insert": n, **channel} for n in (1, 2, 3)]
    score = {"tempo": 120, "time_unit": "beats", "channels": channels}
    song = tmp_path / "song.flp"
    flp.build_from_score(base, score, song)
    expect = render.stem_names(Flp.open(song), song.stem)
    assert len(expect) == 3
    folder = tmp_path / "folder"
    folder.mkdir()
    assert render._write_stem_projects(song, folder, {}, only=set()) == []
    names = render._write_stem_projects(song, folder, {}, only={2})
    assert names == [expect[2]]
    assert [p.name for p in folder.iterdir()] == [f"{expect[2]}.flp"]


def test_each_insert_has_a_stem_name_of_its_own(tmp_path):
    class Song:
        def insert_names(self):
            names = {1: "Drum 3", 2: "Drum", 3: "Drum"}
            return {n: flp.Event(flp.INSERT_NAME, flp._utf16(name)) for n, name in names.items()}

        def sounding_inserts(self):
            return [1, 2, 3]

    assert list(render.stem_names(Song(), "s").values()) == ["s_Drum 3", "s_Drum", "s_Drum 3 3"]


def test_only_needs_split_mixer(project, tmp_path):
    path, exe = project
    with pytest.raises(ValueError, match="needs split_mixer"):
        render.render(path, "wav", exe=exe, popen=never, only={1}, out_dir=tmp_path / "out")
