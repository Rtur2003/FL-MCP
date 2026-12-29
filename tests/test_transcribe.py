"""Drums, chords and groove read from sounds whose score is known."""

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from fl_mcp import oneshot, server, transcribe
from fl_mcp.music.theory import chords_to_notes, transform_notes

np = pytest.importorskip("numpy")
pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")
mido = pytest.importorskip("mido")

FS = 44100
BEAT = {"kick": "x...x...x...x...", "snare": "....x.......x...", "hat": "x.x.x.x.x.x.x.x."}
FILL = {"kick": "x.....x...x.....", "snare": "....x.......x.x.", "hat": "x.x.x.x.x.x.x.x."}


def loop(bars, bpm=124, swing=0.0, late=0.0, start=0.0):
    """Bars of step grids played on made drums; `late` seconds for the snare."""
    step = 15 / bpm
    y = np.zeros(int((start + 16 * step * len(bars)) * FS) + 4 * FS)
    level = {"kick": 0.9, "snare": 0.7, "hat": 0.3}
    sound = {k: oneshot.make(k, seed=1).mean(axis=1) for k in level}
    for bar, grid in enumerate(bars):
        for lane, steps in grid.items():
            for k, sign in enumerate(steps):
                if sign == ".":
                    continue
                at = start + (16 * bar + k + (swing if k % 2 else 0)) * step
                at = int((at + (late if lane == "snare" else 0)) * FS)
                y[at : at + len(sound[lane])] += level[lane] * sound[lane]
    y = y[: int((start + 16 * step * len(bars)) * FS)]
    return 0.8 * y / np.abs(y).max()


@pytest.fixture
def file(tmp_path):
    def write(y, name="a.wav"):
        sf.write(tmp_path / name, y, FS)
        return str(tmp_path / name)

    return write


def hits(grid):
    return "".join("." if s == "." else "x" for s in grid)


def test_a_beat_comes_back_as_its_grids(file):
    out = transcribe.run(file(loop([BEAT, BEAT, BEAT, FILL] * 2)), "drums")
    assert out["bpm"] == 124 and out["bars_count"] == 8 and abs(out["starts_at_s"]) < 0.01
    assert out["order"] == "A*3 B A*3 B"
    for name, bar in (("A", BEAT), ("B", FILL)):
        found = out["patterns"][name]
        assert {lane: hits(found[lane]) for lane in BEAT} == bar


def test_a_beat_that_starts_late_and_in_the_middle_of_a_bar_keeps_its_bars(file):
    y = loop([BEAT, FILL] * 4, bpm=96, start=0.7)
    out = transcribe.run(file(y[int((0.7 + 4 * 15 / 96 - 0.02) * FS) :]), "drums")
    assert out["bpm"] == 96
    assert out["starts_at_s"] == pytest.approx(0.02 - 4 * 15 / 96, abs=0.01)
    assert "A" in out["order"] and hits(out["patterns"]["B"]["snare"]) == FILL["snare"]


def test_the_groove_has_the_swing_and_the_late_snare(file):
    grid = {"kick": "x.......x.x.....", "snare": "....x.......x...", "hat": ".xxx.xxx.xxx.xxx"}
    out = transcribe.run(file(loop([grid] * 6, bpm=100, swing=0.24, late=0.012)), "groove")
    groove = out["groove"]
    assert "patterns" not in out and groove["swing_pct"] == pytest.approx(62, abs=1.5)
    assert groove["late_ms"]["snare"] - groove["late_ms"]["kick"] == pytest.approx(12, abs=4)
    assert groove["tightness_ms"] < 3


def test_off_beats_that_come_early_mean_the_tempo_is_a_guess(file):
    """60 BPM with 66 % swing: read as 120 the off-beats fall early, so the tempo is not trusted."""
    grid = {"kick": "x.......x.x.....", "snare": "....x.......x...", "hat": ".xxx.xxx.xxx.xxx"}
    out = transcribe.run(file(loop([grid] * 6, bpm=60, swing=0.32)), "groove")
    assert out["bpm_confidence"] <= 0.5 and any("give bpm" in r for r in out["remarks"])


def test_the_tempo_that_is_given_is_taken(file):
    out = transcribe.run(file(loop([BEAT] * 4, bpm=160)), "drums", bpm=80)
    assert out["bpm"] == 80 and "bpm_confidence" not in out


def test_a_slow_beat_is_not_told_at_twice_its_tempo(file):
    boom_bap = {"kick": "x..x...x..x.....", "snare": "....x.......x...", "hat": "x.x.x.xxx.x.x.x."}
    out = transcribe.run(file(loop([boom_bap] * 4, bpm=86)), "drums")
    assert out["bpm"] == 86 and "172 BPM" in out["remarks"][0]
    assert out["bpm_confidence"] <= 0.5
    assert hits(out["patterns"]["A"]["snare"]) == boom_bap["snare"]
    drum_and_bass = {"kick": "x.........x.....", "snare": "....x.......x...", "hat": BEAT["hat"]}
    out = transcribe.run(file(loop([drum_and_bass] * 8, bpm=174)), "drums")
    assert out["bpm"] == 174 and "remarks" not in out


def test_noise_is_not_told_as_a_beat(file):
    noise = np.random.default_rng(5).standard_normal(4 * FS) * 0.2
    out = transcribe.run(file(noise), "drums")
    assert out["bpm_confidence"] < 0.5
    assert any("do not stand on one grid" in remark for remark in out["remarks"])


def test_the_midi_file_has_the_drums_where_they_were_played(file, tmp_path):
    out = transcribe.run(file(loop([BEAT] * 2)), "drums", midi=True, out_dir=tmp_path / "m")
    notes = [m.note for m in mido.MidiFile(out["midi"]) if m.type == "note_on" and m.velocity]
    assert notes.count(36) == 8 and notes.count(38) == 4 and notes.count(42) == 16


def played(spec, bpm=120):
    """Chords on a plain organ with a bass under them."""
    beat = 60 / bpm
    rows = chords_to_notes(spec)
    y = np.zeros(int((max(s + n for _, s, n, _ in rows) * beat + 0.2) * FS))
    lowest: dict = {}
    for p, s, n, _ in rows:
        lowest[s] = min(p, lowest.get(s, (999, 0))[0]), n
    voices = [(*r[:3], 1.0) for r in rows] + [(p - 24, s, n, 0.7) for s, (p, n) in lowest.items()]
    for p, s, n, level in voices:
        t = np.arange(int(n * beat * FS)) / FS
        hz = 440 * 2 ** ((p - 69) / 12)
        wave = sum(np.sin(2 * np.pi * hz * k * t) / k**1.5 for k in range(1, 7))
        a = int(s * beat * FS)
        wave *= np.minimum(1, t / 0.01) * np.minimum(1, (t[-1] - t) / 0.02) * np.exp(-0.4 * t)
        y[a : a + len(t)] += level * wave
    return 0.7 * y / np.abs(y).max()


def test_chords_come_back_by_name_as_the_tool_takes_them(file):
    said = "Am@0:4, F@4:4, C@8:4, G@12:2, Em@14:2, Am7@16:4, Fmaj7@20:4, Dm@24:4, E@28:4"
    out = transcribe.run(file(played(said)), "chords")
    assert out["bpm"] == 120 and out["chords"] == said and out["key"] in ("A minor", "C major")
    assert chords_to_notes(out["chords"]) == chords_to_notes(said)


def test_what_cannot_be_read_is_said(file):
    with pytest.raises(ValueError, match="silent"):
        transcribe.run(file(np.zeros(FS)), "drums")
    t = np.arange(4 * FS) / FS
    with pytest.raises(ValueError, match="no drums"):
        transcribe.run(file(0.3 * np.sin(2 * np.pi * 440 * t) * np.minimum(1, t)), "drums")
    with pytest.raises(ValueError, match="between 30 and 300"):
        transcribe.run(file(loop([BEAT])), "drums", bpm=900)


def test_a_faint_hit_at_the_very_start_does_not_set_the_bar_line():
    bpm, lead = 172, 0.4
    step = 15 / bpm
    found = [(0.0034, "cymbal", 0.007), (0.0037, "open", 0.005)]  # what the network says of noise
    for bar in range(8):
        for lane, steps in {"kick": [0, 10], "snare": [4, 12], "hat": [0, 2, 4, 6]}.items():
            for k in steps:
                strength = {"kick": 1.0, "snare": 0.8, "hat": 0.5}[lane]
                found.append((lead + (16 * bar + k) * step, lane, strength))
    found.sort()
    bars = transcribe.Bars(found, bpm, 8 * 16 * step + lead)
    assert abs(bars.zero - lead) < 0.01 and bars.count == 8


def test_chords_that_change_only_on_the_bar_do_not_claim_their_tempo(file):
    bar_only = "Am@0:4, F@4:4, C@8:4, G@12:4, Am@16:4, F@20:4, C@24:4, G@28:4"
    out = transcribe.run(file(played(bar_only, bpm=150)), "chords")
    assert out["bpm_confidence"] < 0.4 and "give bpm" in out["remarks"][0]
    assert "BPM fits as well" in out["remarks"][0]
    names = ("Am Am F F C C G G " * 2).split()
    on_each_beat = ", ".join(f"{name}@{k}:1" for k, name in enumerate(names))
    out = transcribe.run(file(played(on_each_beat, bpm=150)), "chords")
    assert out["bpm_confidence"] >= 0.4 and "remarks" not in out


@pytest.mark.anyio
async def test_the_tool_reads_drums_chords_and_groove(file):
    path = file(loop([BEAT] * 4))
    out = json.loads(await server.fl_audio("transcribe", path=path, ops="drums"))
    assert out["patterns"]["A"]["bars"] == 4
    out = json.loads(await server.fl_audio("transcribe", path=path, ops="groove"))
    assert out["groove"]["swing_pct"] == pytest.approx(50, abs=1)
    with pytest.raises(ToolError, match="transcribe knows ops=drums"):
        await server.fl_audio("transcribe", path=path, ops="violin")


def test_notes_are_played_with_the_feel_of_a_recording(file):
    grid = {"kick": "x.......x.......", "snare": "....x.......x...", "hat": ".xxx.xxx.xxx.xxx"}
    path = file(loop([grid] * 6, bpm=100, swing=0.24))
    rows = [[60, k / 4, 0.2, 100] for k in range(16)] + [[72, 0.6, 0.2, 100]]
    felt = transform_notes(rows, f"groove={path}")
    assert felt[2][1] == pytest.approx(0.5, abs=0.01) and felt[16] == rows[16]
    assert felt[3][1] - 0.75 == pytest.approx(0.06, abs=0.01)
    half = transform_notes(rows, f"groove={path}@0.5")
    assert half[3][1] - 0.75 == pytest.approx((felt[3][1] - 0.75) / 2, abs=0.001)
    with pytest.raises(ValueError, match="no such audio file"):
        transform_notes(rows, "groove=C:/nowhere/loop.wav")
