"""A drum loop becomes a project: the hits as notes, the drums as cuts of the loop."""

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from fl_mcp import audition, flp, rebuild, server, transcribe
from tests.flpgen import template

np = pytest.importorskip("numpy")
pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")

from tests.test_transcribe import BEAT, loop  # noqa: E402

# a kick that starts nothing: read as a beat it would begin half a bar later
LATE = {"kick": "x.......x.......", "snare": "............x...", "hat": "..x...x...x...x."}


@pytest.fixture
def beat(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))

    def write(grid, bars=4):
        path = tmp_path / "beat.wav"
        sf.write(path, loop([grid] * bars, bpm=120), transcribe.FS)
        return path

    return write


def test_the_hits_become_notes_and_the_drums_samples_of_the_loop(beat):
    made = rebuild.score(beat(BEAT))
    score, by_name = made["score"], {c["name"]: c for c in made["score"]["channels"]}
    assert score["tempo"] == 120 and made["bars"] == 4 and abs(made["starts_at_s"]) < 0.01
    assert [round(e[0]) for e in by_name["Kick"]["events"]] == list(range(0, 16, 2))
    assert [round(e[0] - 1) % 2 for e in by_name["Snare"]["events"]] == [0] * 8
    x, fs = sf.read(by_name["Kick"]["wav"])
    assert 0.1 < len(x) / fs <= 0.61 and np.abs(x).max() == pytest.approx(0.98, abs=0.01)
    assert x[0].max() == 0 and abs(x[-1]).max() < 1e-6
    assert max(c["level_db"] for c in score["channels"]) == 0

    def loud(name, at):  # as it plays: the level of the channel and the velocity of the note
        vel = next(e[3] for e in by_name[name]["events"] if round(e[0], 1) == at)
        return by_name[name]["level_db"] + 20 * np.log10(vel / 127)

    assert 10 < loud("Kick", 0) - loud("Hat", 0.5) < 20
    assert any("the kick never plays alone: its cut has hat in it" in r for r in made["remarks"])
    # so the hat plays only where neither the kick nor the snare brings it along
    assert [round(e[0] % 1, 1) for e in by_name["Hat"]["events"]] == [0.5] * 16


def test_a_file_of_whole_bars_starts_on_its_first_beat(beat):
    made = rebuild.score(beat(LATE))
    kick = next(c for c in made["score"]["channels"] if c["name"] == "Kick")
    assert [round(e[0]) for e in kick["events"]] == [0, 2, 4, 6, 8, 10, 12, 14]
    read = transcribe.drums(beat(LATE))
    assert abs(read["starts_at_s"]) < 0.01 and read["bars_count"] == 4


def test_a_second_tempo_that_fits_is_told(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    grid = {"kick": "x.......x.......", "snare": "....x.......x...", "hat": "x.x.x.x.x.x.x.x."}
    path = tmp_path / "slow.wav"
    sf.write(path, loop([grid] * 4, bpm=75), transcribe.FS)
    made = rebuild.score(path)
    assert made["score"]["tempo"] == 150
    assert any("bpm=75" in remark for remark in made["remarks"])
    assert not any("bpm=" in remark for remark in rebuild.score(path, 75).get("remarks", []))


@pytest.mark.anyio
async def test_score_takes_a_loop_and_needs_no_template(beat, tmp_path, monkeypatch):
    blank = tmp_path / "Empty.flp"
    blank.write_bytes(template(sampler=True))
    monkeypatch.setattr(audition, "stage", lambda: blank)
    made = json.loads(await server.fl_produce("score", plan=str(beat(BEAT))))
    project = flp.Flp.open(made["file"])
    assert made["bars"] == 4 and project.tempo == 120
    names = [c.name for c in project.channels()]
    assert {"Kick", "Snare", "Hat"} <= set(names)
    with open(made["score"], encoding="utf-8") as kept:
        again = json.load(kept)
    built = json.loads(await server.fl_produce("score", plan=json.dumps(again), template="empty"))
    assert flp.Flp.open(built["file"]).song_notes() == project.song_notes()
    silent = tmp_path / "hum.wav"
    sf.write(silent, 0.3 * np.sin(np.arange(3 * 44100) / 40), 44100)
    with pytest.raises(ToolError, match="no drums in hum.wav"):
        await server.fl_produce("score", plan=str(silent))
