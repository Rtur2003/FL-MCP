"""A preset bred toward a sound. FL is played by a stand-in that reads the state of the synth."""

import json
import random
import struct
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")

from fl_mcp import audition, breed, flp, library, render, server  # noqa: E402
from tests.flpgen import template  # noqa: E402
from tests.test_flp import _make_fst  # noqa: E402

FS = 48000
KNOBS = "<iifffi"  # version, overtones, seconds a note takes to die, brightness, side, octave


def play(state, note):
    _, partials, dies, bright, side, octave = struct.unpack(KNOBS, state)
    t = np.arange(FS) / FS
    hz = 440 * 2 ** ((note + 12 * octave - 69) / 12)
    x = sum(np.sin(2 * np.pi * hz * k * t) * k ** (bright - 1.5) for k in range(1, partials + 1))
    x = 0.2 * x / np.abs(x).max() * np.exp(-t / dies)
    s = side * 0.2 * np.sin(2 * np.pi * hz * 1.01 * t)
    return np.stack([x + s, x - s], 1)


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    empty = tmp_path / "Empty.flp"
    empty.write_bytes(template(version="25.2.5.5319", sampler=True, inserts=4, clips=0))
    monkeypatch.setattr(audition, "stage", lambda: empty)
    rng, rows = random.Random(4), []
    for n in range(24):
        state = struct.pack(
            KNOBS, 7, rng.choice((1, 2, 4, 9, 16)), rng.uniform(0.05, 3), rng.uniform(0, 1),
            rng.uniform(0, 0.5), rng.choice((0, 0, -1)),
        )  # fmt: skip
        path = tmp_path / f"Sound {n}.fst"
        path.write_bytes(_make_fst("Kepler", f"Sound {n}", params=state))
        rows.append({"name": path.stem, "plugin": "Kepler", "path": str(path)})

    def fl(project, fmt, *, beside=(), out_dir, **_):
        files = []
        for p in (project, *beside):
            song = flp.Flp.open(p)
            state = [e.data for e in song.events if e.id == flp.PLUGIN_PARAMS][-1]
            sound = song.channels()[-1].iid
            notes = [e.data for e in song.events if e.id == flp.NOTES]
            _, note = min(
                (n[0], n[4]) for d in notes for n in flp.NOTE.iter_unpack(d) if n[2] == sound
            )
            x = np.zeros((4 * FS, 2))
            x[:FS] = play(state, note)
            files.append(Path(out_dir) / f"{p.stem}.{fmt}")
            sf.write(files[-1], x, FS)
        return {"audio": str(files[0]), "stems": [str(f) for f in files[1:]]}

    monkeypatch.setattr(render, "render", fl)
    return rows


def test_children_come_nearer_to_a_sound_than_any_stock_preset(studio, tmp_path):
    seed = tmp_path / "wanted.wav"
    sf.write(seed, play(struct.pack(KNOBS, 7, 9, 0.35, 0.3, 0.12, 0), 57), FS)
    out = breed.design(studio, seed)
    rounds = out["scores_by_round"]
    assert rounds == sorted(rounds) and len(rounds) == breed.ROUNDS + 1
    assert out["note"] == 57 and out["plugin"] == "Kepler" and out["knobs"] == 5
    far = [1 / s - 1 for s in (out["score"], out["nearest_stock"]["score"])]
    assert far[0] < 0.7 * far[1]
    made = flp.read_fst(out["preset"])
    assert made["plugin"] == "Kepler" and made["name"] == "Kepler like wanted"
    version, partials, dies, *_ = struct.unpack(KNOBS, made["params"])
    assert version == 7 and partials in range(1, 17) and 0.05 <= dies <= 3
    assert Path(out["audio"]).is_file()
    assert Path(breed.design(studio, seed, rounds=1)["preset"]).stem == "Kepler like wanted 2"


def test_a_round_that_fl_fails_does_not_take_the_sounds_of_the_last(studio, tmp_path, monkeypatch):
    seed = tmp_path / "wanted.wav"
    sf.write(seed, play(struct.pack(KNOBS, 7, 9, 0.35, 0.3, 0.12, 0), 57), FS)
    whole, calls = render.render, []

    def once(project, *args, **how):
        calls.append(project)
        if len(calls) > 1:
            raise ValueError("FL Studio crashed on all 3 starts")
        return whole(project, *args, **how)

    monkeypatch.setattr(render, "render", once)
    scores = breed.design(studio, seed, rounds=1)["scores_by_round"]
    assert len(calls) > 1 and scores[0] == scores[-1]


def test_what_cannot_be_bred_is_said(studio, tmp_path):
    seed = tmp_path / "wanted.wav"
    sf.write(seed, play(struct.pack(KNOBS, 7, 9, 0.35, 0.3, 0.12, 0), 57), FS)
    with pytest.raises(ValueError, match="only 3 presets alike"):
        breed.design(studio[:3], seed)
    with pytest.raises(ValueError, match="no preset of an instrument"):
        breed.design([], seed)
    rng = random.Random(1)
    for n, row in enumerate(studio):
        noise = bytes(rng.randrange(256) for _ in range(40))
        Path(row["path"]).write_bytes(_make_fst("Sytrus", f"{n}", params=noise))
    with pytest.raises(ValueError, match="Sytrus: its presets have no layout"):
        breed.design(studio, seed)
    sf.write(seed, np.zeros(FS), FS)
    with pytest.raises(ValueError, match="silent at its start"):
        breed.design(studio, seed)


@pytest.mark.anyio
async def test_the_tool_designs_a_preset(studio, tmp_path, monkeypatch):
    monkeypatch.setattr(library, "list_presets", lambda *a, **k: studio)
    monkeypatch.setattr(breed, "ROUNDS", 1)
    seed = tmp_path / "wanted.wav"
    sf.write(seed, play(struct.pack(KNOBS, 7, 4, 1.0, 0.5, 0.1, 0), 60), FS)
    out = json.loads(
        await server.fl_library("similar", role="preset", path=str(seed), query="kepler: design")
    )
    assert out["preset"].endswith(".fst") and out["score"] >= out["nearest_stock"]["score"]
