"""Presets chosen by how they sound. FL is played by a stand-in that writes a tone per preset."""

import json
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")

from fl_mcp import audition, flp, library, render, server, voices  # noqa: E402
from tests.flpgen import template  # noqa: E402
from tests.test_flp import _make_fst  # noqa: E402

FS = 48000
# name -> (partials, seconds a note takes to die, seconds to rise, noise, side)
SOUNDS = {
    "Dark pad": (1, 30.0, 0.3, 0.0, 0.5),
    "Bright pluck": (30, 0.12, 0.0, 0.0, 0.0),
    "Dark pluck": (2, 0.12, 0.0, 0.0, 0.0),
    "Bright noise lead": (30, 30.0, 0.0, 0.3, 0.0),
}


def tone(name, note, seconds=1.0):
    partials, dies, rises, noise, side = SOUNDS[name]
    t = np.arange(int(seconds * FS)) / FS
    hz = 440 * 2 ** ((note - 69) / 12)
    x = sum(np.sin(2 * np.pi * hz * k * t) / k**0.5 for k in range(1, partials + 1))
    x = x * np.exp(-t / dies) * (np.clip(t / rises, 0, 1) if rises else 1)
    x += noise * np.random.default_rng(1).normal(size=len(t)) * partials**0.5
    x = 0.2 * x / np.abs(x).max()
    s = side * 0.2 * np.sin(2 * np.pi * hz * 1.01 * t)
    return np.stack([x + s, x - s], 1)


@pytest.fixture
def studio(tmp_path, monkeypatch):
    """The presets on disk, and what the stand-in for FL was asked to play."""
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    empty = tmp_path / "Empty.flp"
    empty.write_bytes(template(version="25.2.5.5319", sampler=True, inserts=4, clips=0))
    monkeypatch.setattr(audition, "stage", lambda: empty)
    rows = []
    for name in SOUNDS:
        path = tmp_path / f"{name}.fst"
        path.write_bytes(_make_fst("Sytrus", name))
        rows.append({"name": name, "plugin": "Sytrus", "kind": "generator", "path": str(path)})
    played = []

    def fl(project, fmt, *, beside=(), out_dir, **_):
        files = []
        for p in (project, *beside):
            song = flp.Flp.open(p)
            sound = song.channels()[-1]
            source = sources[p.stem]
            notes = sorted(
                (n[0] / song.ppq / 2, n[4])
                for e in song.events
                if e.id == flp.NOTES
                for n in flp.NOTE.iter_unpack(e.data)
                if n[2] == sound.iid
            )
            x = np.zeros((4 * FS, 2))
            for at, key in notes:
                part = tone(Path(source).stem, key)
                x[int(at * FS) : int(at * FS) + len(part)] += part
            files.append(Path(out_dir) / f"{p.stem}.{fmt}")
            sf.write(files[-1], x, FS)
            played.append((Path(source).stem, notes[0][1]))
        return {"audio": str(files[0]), "stems": [str(f) for f in files[1:]]}

    sources = {}
    real = audition._record

    def record(todo, popen, folder=None):
        sources.update({key: source for key, source, _ in todo})
        return real(todo, popen, folder)

    monkeypatch.setattr(audition, "_record", record)
    monkeypatch.setattr(render, "render", fl)
    return rows, played


def order(found):
    return [row[0] for row in found["rows"]]


def test_words_rank_what_was_heard_and_nothing_is_played_twice(studio):
    rows, played = studio
    assert order(audition.by_words(rows, "dark, short", 4))[0] == "Dark pluck"
    assert order(audition.by_words(rows, "dark and long", 4))[0] == "Dark pad"
    assert order(audition.by_words(rows, "bright sustained noisy", 1)) == ["Bright noise lead"]
    assert order(audition.by_words(rows, "wide, slow", 1)) == ["Dark pad"]
    assert len(played) == 4
    row = dict(zip((r := audition.by_words(rows, "mono", 1))["cols"], r["rows"][0], strict=True))
    assert Path(row["audio"]).is_file() and row["path"].endswith(".fst")


def test_each_question_hears_the_next_ones(studio, monkeypatch):
    rows, played = studio
    monkeypatch.setattr(audition, "BATCH", 3)
    first = audition.by_words(rows, "dark", 4)
    assert len(first["rows"]) == 3 and "1 not heard yet: call again" in first["note"]
    assert len(audition.by_words(rows, "dark", 4)["rows"]) == 4 and len(played) == 4


def test_the_likely_presets_are_heard_first(studio, monkeypatch, tmp_path):
    rows, played = studio
    monkeypatch.setattr(audition, "BATCH", 1)
    shipped = {
        "Bright pluck": {"bright": 5000, "attack": 5, "held": -40, "tail": 0.1, "width": -60},
        "Dark pluck": {"bright": 300, "attack": 5, "held": -40, "tail": 0.1, "width": -60},
        "Bright noise lead": {"bright": 5000, "attack": 5, "held": 0, "tail": 0.1, "width": -60},
    }
    monkeypatch.setattr(voices, "table", lambda: shipped)
    monkeypatch.setattr(voices, "known", lambda path: shipped.get(Path(path).stem))
    assert order(audition.by_words(rows, "dark, short, noisy", 1)) == ["Dark pluck"]
    seed = tmp_path / "lead.wav"
    sf.write(seed, tone("Bright noise lead", 60, 2.4), FS)
    assert order(audition.by_sound(rows, seed, 1)) == ["Bright noise lead"]
    assert len(played) == 2  # the pad, which nothing is known of, was not needed


def test_a_recorded_sound_finds_its_preset_at_another_pitch(studio, tmp_path):
    rows, played = studio
    seed = tmp_path / "hit.wav"
    sf.write(seed, tone("Dark pluck", 51), FS)
    found = audition.by_sound(rows, seed, 2)
    assert found["seed_note"] == 51 and order(found)[0] == "Dark pluck"
    assert found["rows"][0][1] > 0.9 > found["rows"][1][1]
    assert ("Dark pluck", 51) in played  # compared at the pitch of the sound


def test_a_preset_that_takes_fl_down_is_found_and_left_out(studio, monkeypatch):
    rows, _ = studio
    whole = render.render

    def crash(project, fmt, *, beside=(), **how):
        if any("Bright pluck" in keys[p.stem] for p in (project, *beside)):
            raise ValueError("FL Studio crashed on all 3 starts")
        return whole(project, fmt, beside=beside, **how)

    keys = {audition._key(r["path"], audition.NOTE): r["path"] for r in rows}
    monkeypatch.setattr(render, "render", crash)
    found = audition.by_words(rows, "bright", 4)
    assert len(found["rows"]) == 3
    assert found["not_heard"] == {"Bright pluck.fst": "FL Studio crashed on all 3 starts"}


def test_an_error_that_is_not_of_the_presets_is_not_remembered(studio, monkeypatch):
    rows, _ = studio
    whole = render.render

    def absent(*args, **how):
        raise ValueError("no audio appeared within 60 s")

    monkeypatch.setattr(render, "render", absent)
    heard = audition.hear({r["path"]: audition.NOTE for r in rows})
    assert all("no audio" in h["error"] for h in heard.values())
    monkeypatch.setattr(render, "render", whole)
    assert len(audition.by_words(rows, "bright", 4)["rows"]) == 4


def test_a_preset_that_renders_for_ever_is_left_out_and_the_others_are_kept(studio, monkeypatch):
    rows, _ = studio
    whole, tries = render.render, []

    def crawl(project, fmt, *, beside=(), out_dir, per_file, **how):
        batch = [project, *beside]
        tries.append(len(batch))
        slow = next((k for k, p in enumerate(batch) if "Dark pad" in keys[p.stem]), None)
        if slow is None:
            return whole(project, fmt, beside=beside, out_dir=out_dir, **how)
        if slow:
            whole(batch[0], fmt, beside=batch[1:slow], out_dir=out_dir)
        sf.write(Path(out_dir) / f"{batch[slow].stem}.flac", np.zeros((FS, 2)), FS)  # begun
        raise render.TooSlow(batch[slow].stem, per_file)

    keys = {audition._key(r["path"], audition.NOTE): r["path"] for r in rows}
    monkeypatch.setattr(render, "render", crawl)
    found = audition.by_words(rows, "dark", 4)
    assert len(found["rows"]) == 3 and tries[0] == 4 and len(tries) == 2
    assert "too slow" in found["not_heard"]["Dark pad.fst"]


def test_words_without_a_measure_are_named():
    with pytest.raises(ValueError, match="no measure for 'purple'"):
        audition.wishes("dark purple")
    with pytest.raises(ValueError, match="how it should sound"):
        audition.wishes(" ")


def test_turkish_words_are_read_with_their_letters():
    assert [w[0] for w in audition.wishes("sert kalın bas")] == ["hard", "deep"]
    assert audition.wishes("sıcak yumuşak")[0][1:] == ("bright", -1)
    assert audition.wishes("kısa karanlık")[0][1:] == ("held", -1)


def test_words_that_ask_for_opposites_are_named():
    with pytest.raises(ValueError, match="opposite"):
        audition.wishes("dark, bright")
    with pytest.raises(ValueError, match="opposite"):
        audition.wishes("kısa uzun")


def test_pitch_is_read_from_plain_and_rich_tones_and_not_from_noise():
    for note in (36, 48, 60, 72, 84):
        for name in ("Dark pluck", "Bright noise lead"):
            assert audition._pitch(tone(name, note), FS) == note
    noise = np.random.default_rng(3).normal(0, 0.1, (FS, 2))
    assert audition._pitch(noise, FS) is None


@pytest.mark.anyio
async def test_the_library_tool_hears_presets(studio, monkeypatch, tmp_path):
    rows, _ = studio
    monkeypatch.setattr(library, "list_presets", lambda query, kind, limit: rows)
    out = json.loads(await server.fl_library(action="find", role="preset", query="sytrus: dark"))
    assert out["rows"][0][0].startswith("Dark") and "bright Hz" in out["units"]
    seed = tmp_path / "s.wav"
    sf.write(seed, tone("Bright pluck", 60), FS)
    out = json.loads(await server.fl_library(action="similar", role="preset", path=str(seed)))
    assert out["rows"][0][0] == "Bright pluck"
    with pytest.raises(server.ToolError, match="no measure for 'loudish'"):
        await server.fl_library(action="find", role="preset", query="sytrus: loudish")
