"""Chop engine: every operation checked on audio whose right answer is known."""

import json

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy")

from fl_mcp import audio, chop, oneshot, server  # noqa: E402

FS = 44100
BPM = 120.0
BEAT = int(FS * 60 / BPM)


def tone(freq, beats, level=0.5):
    t = np.arange(int(beats * BEAT)) / FS
    return (level * np.sin(2 * np.pi * freq * t)).astype("float32")


def write(path, mono):
    sf.write(str(path), np.stack([mono, mono], axis=1), FS, subtype="FLOAT")
    return path


@pytest.fixture
def steps(tmp_path):
    """Two bars: eight one-beat tones, each a different pitch, so a slice names itself."""
    parts = [tone(220.0 * (k + 1), 1.0) for k in range(8)]
    return write(tmp_path / "steps.wav", np.concatenate(parts))


@pytest.fixture
def clicks(tmp_path):
    """Two bars with a short burst every half beat, the first of each beat a low thump."""
    x = np.zeros(BEAT * 8, dtype="float32")
    rng = np.random.default_rng(5)
    for k in range(16):
        at = k * BEAT // 2
        n = np.arange(int(0.06 * FS))
        hit = (
            np.sin(2 * np.pi * 70 * n / FS) * np.exp(-n / 400)
            if k % 2 == 0
            else rng.normal(0, 0.4, len(n)) * np.exp(-n / 300)
        )
        x[at : at + len(hit)] += hit.astype("float32")
    return write(tmp_path / "clicks.wav", 0.8 * x)


def load(result):
    data, fs = sf.read(result["audio"], always_2d=True, dtype="float32")
    assert fs == FS
    return data[:, 0]


def pitch_of(mono):
    spec = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
    return float(np.fft.rfftfreq(len(mono), 1 / FS)[int(np.argmax(spec))])


def beat_slice(mono, at, size=1.0, pad=0.1):
    a, b = int((at + pad) * BEAT), int((at + size - pad) * BEAT)
    return mono[a:b]


def run(path, recipe, tmp_path, **kw):
    return chop.run(path, recipe, bpm=kw.pop("bpm", BPM), out_dir=tmp_path / "out", **kw)


def test_note_values_are_beats():
    assert chop.grid_beats("1/4") == 1.0
    assert chop.grid_beats("1/16") == 0.25
    assert chop.grid_beats("1/8t") == pytest.approx(1 / 3)
    assert chop.grid_beats("1/8d") == 0.75
    assert chop.grid_beats(2) == 2.0 and chop.grid_beats("0.5") == 0.5
    with pytest.raises(ValueError, match="bad grid"):
        chop.grid_beats("sixteenth")


def test_a_recipe_reads_the_same_as_text_and_as_json():
    text = chop.parse_recipe("slice grid=1/8; order 0 0 3 2r swing=58\nstutter at=3 n=4")
    as_json = chop.parse_recipe(
        json.dumps(
            [
                {"op": "slice", "grid": "1/8"},
                {"op": "order", "args": ["0", "0", "3", "2r"], "swing": "58"},
                {"op": "stutter", "at": "3", "n": "4"},
            ]
        )
    )
    assert text == as_json
    with pytest.raises(ValueError, match="unknown chop operation 'wobble'"):
        chop.parse_recipe("wobble at=1")
    with pytest.raises(ValueError, match="empty"):
        chop.parse_recipe("  ")
    with pytest.raises(ValueError, match="not valid JSON"):
        chop.parse_recipe("[{")


def test_order_steps_carry_their_modifiers():
    assert chop.parse_token("_") is None
    assert chop.parse_token("7") == {"i": 7, "r": False, "x": 1, "st": 0.0, "gate": 1, "db": 0.0}
    tok = chop.parse_token("3rx4^-5/2@-6")
    assert tok == {"i": 3, "r": True, "x": 4, "st": -5.0, "gate": 2, "db": -6.0}
    with pytest.raises(ValueError, match="bad order step"):
        chop.parse_token("3q")


def test_transients_are_found_within_three_milliseconds(clicks, tmp_path):
    mono = audio.load(clicks)[0].mean(axis=1)
    found = chop.find_onsets(mono, FS, "low")
    expect = [k * BEAT // 2 for k in range(1, 16)]
    assert len(found) == len(expect)
    assert max(abs(a - b) for a, b in zip(found, expect, strict=True)) <= int(0.003 * FS)
    out = run(clicks, "slice transient low", tmp_path)
    table = out["slices"]
    assert table["count"] == 16 and table["cols"] == ["i", "beat", "ms", "peak_db", "band"]
    assert [row[1] for row in table["rows"]] == pytest.approx([k / 2 for k in range(16)], abs=0.01)
    assert [row[4] for row in table["rows"][:4]] == ["low", "high", "low", "high"]


def test_a_kick_train_has_no_tail_hits_and_is_cut_where_it_rises(tmp_path):
    """Kicks every half second: each one's ringing tail is not a hit, and the cut is on the rise."""
    kick = oneshot.make("kick", seed=2)[:, 0]
    x = np.zeros(int(6.0 * FS), dtype="float32")
    starts = [int(k * 0.5 * FS) for k in range(1, 9)]
    for at in starts:
        x[at : at + len(kick)] += kick
    found = chop.find_onsets(x, FS, "medium")
    assert len(found) == len(starts)
    assert max(abs(f - s) for f, s in zip(found, starts, strict=True)) <= int(0.003 * FS)


def test_the_identity_order_gives_the_loop_back(steps, tmp_path):
    src = audio.load(steps)[0][:, 0]
    out = load(run(steps, "slice grid=1/4; order 0 1 2 3 4 5 6 7", tmp_path))
    assert len(out) == len(src)
    for k in range(8):
        assert np.allclose(beat_slice(out, k), beat_slice(src, k), atol=1e-4)


def test_an_order_moves_reverses_rests_pitches_and_gates(steps, tmp_path):
    out = load(run(steps, "slice grid=1/4; order 3 _ 0^12 5/2 2r 1@-6", tmp_path))
    assert len(out) == 6 * BEAT
    assert pitch_of(beat_slice(out, 0)) == pytest.approx(880, abs=3)
    assert float(np.abs(beat_slice(out, 1)).max()) == 0.0
    assert pitch_of(beat_slice(out, 2, 0.5)) == pytest.approx(440, abs=4)
    assert float(np.abs(beat_slice(out, 2.5, 0.5)).max()) == 0.0
    assert pitch_of(beat_slice(out, 3, 0.5)) == pytest.approx(1320, abs=4)
    assert float(np.abs(beat_slice(out, 3.5, 0.5)).max()) == 0.0
    assert pitch_of(beat_slice(out, 4)) == pytest.approx(660, abs=3)
    quiet, loud = np.abs(beat_slice(out, 5)).max(), np.abs(beat_slice(out, 0)).max()
    assert 20 * np.log10(quiet / loud) == pytest.approx(-6.0, abs=0.1)


def test_a_slice_stutter_repeats_its_first_part(steps, tmp_path):
    out = load(run(steps, "slice grid=1/4; order 2x4", tmp_path))
    cell = BEAT // 4
    edge = int(0.01 * FS)
    first = out[edge : cell - edge]
    for k in range(1, 4):
        assert np.allclose(out[k * cell + edge : (k + 1) * cell - edge], first, atol=1e-4)


def test_swing_delays_every_second_step(clicks, tmp_path):
    straight = load(run(clicks, "slice grid=1/8; order 0 1 0 1", tmp_path))
    swung = load(run(clicks, "slice grid=1/8; order 0 1 0 1 swing=66", tmp_path))
    step = BEAT // 2

    def start(mono, k):
        return int(np.argmax(np.abs(mono[k * step : (k + 1) * step]) > 0.05))

    late = start(swung, 1) - start(straight, 1)
    assert late == pytest.approx(0.32 * step, abs=0.01 * step)
    assert start(swung, 2) == start(straight, 2)
    with pytest.raises(ValueError, match="swing"):
        run(clicks, "slice grid=1/8; order 0 1 swing=20", tmp_path)


def test_a_shuffle_keeps_the_named_slices_and_is_repeatable(steps, tmp_path):
    one = run(steps, "slice grid=1/4; shuffle seed=4 keep=0,4", tmp_path)
    two = run(steps, "slice grid=1/4; shuffle seed=4 keep=0,4", tmp_path)
    order = one["notes"][0].split(": ")[1].split()
    assert order == two["notes"][0].split(": ")[1].split()
    assert order[0] == "0" and order[4] == "4" and sorted(order) == [str(k) for k in range(8)]
    assert order != [str(k) for k in range(8)]


def test_stutter_repeats_one_cell_and_fades_it(steps, tmp_path):
    out = load(run(steps, "stutter at=2 grid=1/16 n=4 decay=0.5", tmp_path))
    cell = BEAT // 4
    edge = int(0.004 * FS)
    a = 2 * BEAT
    first = out[a + edge : a + cell - edge]
    for k in range(1, 4):
        rep = out[a + k * cell + edge : a + (k + 1) * cell - edge]
        assert np.allclose(rep, first * 0.5**k, atol=1e-4)
    assert pitch_of(beat_slice(out, 3)) == pytest.approx(880, abs=3)
    with pytest.raises(ValueError, match="does not fit"):
        run(steps, "stutter at=99", tmp_path)


def test_gate_closes_the_steps_marked_closed(steps, tmp_path):
    out = load(run(steps, "gate pattern=x.x. grid=1/8", tmp_path))
    half = BEAT // 2
    edge = int(0.01 * FS)
    for k in range(16):
        level = float(np.abs(out[k * half + edge : (k + 1) * half - edge]).max())
        assert (level > 0.4) if k % 2 == 0 else (level == 0.0)
    with pytest.raises(ValueError, match="gate needs pattern"):
        run(steps, "gate pattern=abc", tmp_path)


def test_tape_stop_falls_in_pitch_and_keeps_the_length(steps, tmp_path):
    src = audio.load(steps)[0][:, 0]
    out = load(run(steps, "tapestop at=-1 len=1", tmp_path))
    assert len(out) == len(src)
    assert np.allclose(out[: 7 * BEAT], src[: 7 * BEAT], atol=1e-6)
    a = 7 * BEAT
    early = pitch_of(out[a : a + BEAT // 4])
    late = pitch_of(out[a + BEAT // 2 : a + 3 * BEAT // 4])
    assert early < 1760 and late < early * 0.5
    assert float(np.abs(out[-16:]).max()) < 0.01


def test_halftime_plays_the_range_an_octave_down(steps, tmp_path):
    out = load(run(steps, "halftime at=4 len=2", tmp_path))
    assert len(out) == 8 * BEAT
    assert pitch_of(beat_slice(out, 4)) == pytest.approx(550, abs=3)
    assert pitch_of(beat_slice(out, 5)) == pytest.approx(550, abs=3)
    assert pitch_of(beat_slice(out, 6)) == pytest.approx(1540, abs=3)


def test_reverse_flips_only_its_range(steps, tmp_path):
    src = audio.load(steps)[0][:, 0]
    out = load(run(steps, "reverse at=2 len=2", tmp_path))
    assert pitch_of(beat_slice(out, 2)) == pytest.approx(880, abs=3)
    assert pitch_of(beat_slice(out, 3)) == pytest.approx(660, abs=3)
    assert np.allclose(out[4 * BEAT :], src[4 * BEAT :], atol=1e-6)


def test_tape_speed_pitch_changes_length_and_tempo(steps, tmp_path):
    res = run(steps, "pitch st=12 mode=resample", tmp_path)
    out = load(res)
    assert len(out) == pytest.approx(4 * BEAT, abs=8)
    assert res["bpm"] == pytest.approx(240.0) and res["bars"] == pytest.approx(2.0, abs=0.01)
    assert pitch_of(out[: BEAT // 2][2000:-2000]) == pytest.approx(440, abs=8)


@pytest.mark.parametrize("engine", ["pedalboard", "wsola"])
def test_stretch_changes_tempo_and_keeps_pitch(steps, tmp_path, monkeypatch, engine):
    if engine == "wsola":
        import builtins

        real = builtins.__import__

        def no_pedalboard(name, *a, **kw):
            if name == "pedalboard":
                raise ImportError(name)
            return real(name, *a, **kw)

        monkeypatch.setattr(builtins, "__import__", no_pedalboard)
    else:
        pytest.importorskip("pedalboard")
    res = run(steps, "stretch to=90", tmp_path)
    out = load(res)
    assert res["bpm"] == pytest.approx(90.0) and res["bars"] == pytest.approx(2.0, abs=0.02)
    assert len(out) == pytest.approx(8 * BEAT * 120 / 90, rel=0.01)
    slow_beat = len(out) / 8
    seg = out[int(0.2 * slow_beat) : int(0.8 * slow_beat)]
    assert pitch_of(seg) == pytest.approx(220, abs=6)
    kept = load(run(steps, "pitch st=12", tmp_path))
    assert len(kept) == 8 * BEAT
    assert pitch_of(beat_slice(kept, 0, pad=0.25)) == pytest.approx(440, abs=12)


def test_crush_leaves_few_levels_and_holds_samples(steps, tmp_path):
    out = load(run(steps, "crush bits=4 rate=8", tmp_path))
    assert len(np.unique(np.round(out * 8))) <= 17
    held = out[: 8 * 100].reshape(100, 8)
    assert np.all(held == held[:, :1])
    with pytest.raises(ValueError, match="crush"):
        run(steps, "crush bits=40", tmp_path)


def test_a_high_pass_sweep_takes_the_low_tone_out(tmp_path):
    low = write(tmp_path / "low.wav", tone(100.0, 8.0))
    out = load(run(low, "sweep hp from=20 to=2000", tmp_path))
    first, last = np.abs(beat_slice(out, 0)).max(), np.abs(beat_slice(out, 7)).max()
    assert first > 0.45 and last < 0.02
    with pytest.raises(ValueError, match="sweep needs from"):
        run(low, "sweep hp to=200", tmp_path)


def test_pump_ducks_on_every_beat_and_recovers(tmp_path):
    flat = write(tmp_path / "flat.wav", tone(440.0, 4.0))
    out = load(run(flat, "pump depth=12 release=150", tmp_path))
    for k in range(4):
        at = k * BEAT
        ducked = float(np.abs(out[at + 200 : at + 500]).max())
        back = float(np.abs(out[at + BEAT - 2000 : at + BEAT - 200]).max())
        assert 20 * np.log10(ducked / 0.5) == pytest.approx(-12.0, abs=0.5)
        assert back == pytest.approx(0.5, abs=0.01)


def test_swell_rises_into_the_hit_and_throw_rings_after_the_end(tmp_path):
    x = np.zeros(8 * BEAT, dtype="float32")
    n = np.arange(int(0.2 * FS))
    x[4 * BEAT : 4 * BEAT + len(n)] = 0.8 * np.sin(2 * np.pi * 300 * n / FS) * np.exp(-n / 2000)
    hit = write(tmp_path / "hit.wav", x)
    out = load(run(hit, "swell at=4 len=2 decay=1.2", tmp_path))
    quiet = float(np.sqrt(np.mean(out[2 * BEAT : 2 * BEAT + BEAT // 2] ** 2)))
    loud = float(np.sqrt(np.mean(out[4 * BEAT - BEAT // 2 : 4 * BEAT] ** 2)))
    assert float(np.abs(out[: 2 * BEAT - 10]).max()) == 0.0
    assert loud > 4 * quiet > 0
    res = run(hit, "throw at=4 len=0.5 time=1/2 n=3 fb=0.5 gain=0 lp=0", tmp_path)
    thrown = load(res)
    assert res["beats"] == pytest.approx(10.5, abs=0.01)
    peaks = [float(np.abs(thrown[at * BEAT : at * BEAT + 2000]).max()) for at in (6, 8, 10)]
    assert 0.6 < peaks[0] <= 0.8
    assert peaks[1] / peaks[0] == pytest.approx(0.5, abs=0.01)
    assert peaks[2] / peaks[1] == pytest.approx(0.5, abs=0.01)
    assert float(np.abs(thrown[5 * BEAT : 6 * BEAT - 10]).max()) == 0.0


def test_granular_lofi_and_levels(steps, tmp_path):
    grains = run(steps, "granular grain=60 spacing=0.5 rand=0.1 seed=2", tmp_path)
    assert grains["seconds"] == pytest.approx(8.0, abs=0.01)
    back = run(steps, "granular grain=60 spacing=-1", tmp_path)
    assert pitch_of(beat_slice(load(back), 0.2, 0.5)) == pytest.approx(1760, abs=40)
    one, two = (load(run(steps, "lofi seed=3", tmp_path)) for _ in range(2))
    assert np.array_equal(one, two) and float(np.abs(one).max()) <= 1.0
    assert run(steps, "normalize peak=-6", tmp_path)["peak_db"] == pytest.approx(-6.0, abs=0.1)
    assert run(steps, "gain db=-6", tmp_path)["peak_db"] == pytest.approx(-12.0, abs=0.1)
    hot = run(steps, "gain db=12", tmp_path)
    assert hot["peak_db"] == pytest.approx(-0.3, abs=0.1) and "scaled down" in hot["notes"][0]
    doubled = run(steps, "repeat 2; fade in=1 out=1; dropout at=4 len=1; trim at=2 len=8", tmp_path)
    assert doubled["beats"] == pytest.approx(8.0, abs=0.01)
    assert float(np.abs(beat_slice(load(doubled), 2)).max()) == 0.0


def test_a_loop_pins_its_own_tempo():
    assert chop.loop_tempo(4.0, 120.3) == (120.0, "loop length")
    assert chop.loop_tempo(4.0, 60.1) == (120.0, "loop length")
    assert chop.loop_tempo(8.0, 172.0)[1] == "estimated"
    assert chop.loop_tempo(2.0, None) == (120.0, "loop length (assumed)")
    assert chop.loop_tempo(0.3, None) == (120.0, "default")


def test_a_syncopated_loop_is_no_slower_than_it_is_long():
    """Four FL loops of 4 and 8 seconds: beat tracking follows every sixth 1/16."""
    for seconds, heard in ((4.0, 80.0), (4.0, 79.7), (8.0, 82.2), (8.0, 80.7), (4.0, 160.0)):
        assert chop.loop_tempo(seconds, heard) == (120.0, "loop length")
    assert chop.loop_tempo(11.0, 80.0) == (80.0, "estimated")


@pytest.mark.parametrize(("bpm", "beats"), [(100, 32 / 3), (128, 64 / 3)])
def test_a_take_that_is_no_whole_number_of_bars_keeps_its_tempo(bpm, beats, tmp_path):
    """Its length is 4 bars at 150 or 96 BPM as well, but its hits are not on their 1/16 notes."""
    x = np.zeros(round(beats * 60 / bpm * FS), dtype="float32")
    hit = np.random.default_rng(5).normal(0, 0.4, 2000) * np.exp(-np.arange(2000) / 300)
    for k in range(int(beats * 4)):
        at = round(k * 15 / bpm * FS)
        part = hit[: len(x) - at] * (1.0 if k % 4 == 0 else 0.3)
        x[at : at + len(part)] += part.astype("float32")
    res = chop.run(write(tmp_path / "take.wav", x), "slice grid=1/4", out_dir=tmp_path)
    assert res["bpm"] == pytest.approx(bpm, abs=0.5) and res["bpm_source"] == "estimated"


def test_a_stretched_file_does_not_keep_the_tempo_in_its_name(clicks, tmp_path):
    named = tmp_path / "Break 12_120bpm.wav"
    named.write_bytes(clicks.read_bytes())
    made = chop.run(named, "stretch to=140", out_dir=tmp_path)
    assert "Break 12_140bpm-" in made["audio"]
    again = chop.run(made["audio"], "stretch to=140", out_dir=tmp_path)
    assert again["bpm"] == 140.0 and again["seconds"] == made["seconds"]


@pytest.mark.parametrize(
    ("name", "bpm"),
    [
        ("Amen_174bpm", 174.0),
        ("Drum_Loop_45_BPM120", 120.0),
        ("SO_100_bpm90", 90.0),
        ("Loop 98 BPM 120", 98.0),
        ("Loop 98 BPM-92abcdef", 98.0),
        ("Break_140_bpm-44k", 140.0),
        ("Loop 98 BPM 02", 98.0),
        ("Loop 92.5 BPM", 92.5),
        ("BPM128 Top", 128.0),
        ("Funk-100-bpm-Am", 100.0),
        ("Break 12", None),
        ("Kick 909 bpm", None),
        ("1120bpm", None),
    ],
)
def test_the_tempo_in_a_file_name_counts(name, bpm):
    assert chop.named_tempo(name) == bpm


def test_a_named_tempo_beats_a_guess(clicks, tmp_path):
    named = tmp_path / "Clicks 60 bpm.wav"
    named.write_bytes(clicks.read_bytes())
    res = chop.run(named, "reverse", out_dir=tmp_path / "o")
    assert (res["bpm"], res["bpm_source"]) == (60.0, "file name")


def test_the_audio_chooses_between_two_tempos_in_a_name(clicks, tmp_path):
    named = tmp_path / "Loop 98 BPM 120.wav"
    named.write_bytes(clicks.read_bytes())
    assert chop.run(named, "reverse", out_dir=tmp_path / "o")["bpm"] == 120.0


def test_the_tempo_is_found_when_it_is_not_given(clicks, tmp_path):
    res = chop.run(clicks, "slice grid=1/8", out_dir=tmp_path / "out")
    assert res["bpm"] == 120.0 and res["bpm_source"] == "loop length"
    assert res["slices"]["count"] == 16


def test_export_gives_a_score_that_rebuilds_the_audio(steps, tmp_path):
    before = steps.read_bytes()
    res = run(steps, "slice grid=1/4; order 0 2r 2r _ 5x2 0 swing=58; export", tmp_path)
    score = json.loads(open(res["score"], encoding="utf-8").read())
    assert score["tempo"] == 120.0 and score["time_unit"] == "beats"
    # A swung step is shorter than a straight one, so the same slice appears once per length.
    names = [c["name"] for c in score["channels"]]
    assert names == ["Chop 0", "Chop 2r", "Chop 2r", "Chop 5x2", "Chop 0"]
    assert res["score_channels"] == 5 and res["score_notes"] == 5
    out = load(res)
    rebuilt = np.zeros(len(out) + FS, dtype="float32")
    for channel in score["channels"]:
        assert channel["kind"] == "wav" and channel["wav"].startswith(res["slice_dir"])
        data = sf.read(channel["wav"], always_2d=True, dtype="float32")[0][:, 0]
        for beat, _length, note, velocity in channel["events"]:
            at = int(round(beat * BEAT))
            assert note == 60 and velocity == 100
            rebuilt[at : at + len(data)] += data
    assert np.allclose(rebuilt[: len(out)], out, atol=2e-4)
    assert steps.read_bytes() == before
    with pytest.raises(ValueError, match="export needs slices"):
        run(steps, "export", tmp_path)


def test_an_export_at_another_tempo_or_of_another_file_is_a_file_of_its_own(steps, tmp_path):
    other = tmp_path / "other pack" / steps.name
    other.parent.mkdir()
    other.write_bytes(steps.read_bytes())
    made = [
        chop.run(path, "slice n=4; export", bpm=bpm, out_dir=tmp_path / "out")
        for path, bpm in ((steps, 100), (steps, 140), (other, 140), (steps, 100))
    ]
    assert len({m["audio"] for m in made}) == 3 and made[0]["audio"] == made[3]["audio"]
    tempos = [json.loads(open(m["score"], encoding="utf-8").read())["tempo"] for m in made]
    assert tempos == [100, 140, 140, 100]


def test_errors_say_what_to_write_instead(steps, tmp_path):
    for recipe, message in [
        ("order 0 1", "slice the audio first"),
        ("slice n=4; order 9", "only 4"),
        ("slice transient; order 0 _", "a rest needs a step size"),
        ("reverse at=40", "empty or past the end"),
        ("pitch st=90", "between -36 and 36"),
        ("stretch", "stretch needs to"),
        ("slice grid=1/512", "over the limit|shorter than"),
    ]:
        with pytest.raises(ValueError, match=message):
            run(steps, recipe, tmp_path)
    for recipe, message in (
        ("gain db=nan", "gain: db must be a number"),
        ("gain loud", "gain: db must be a number"),
        ("gain 500", "between -120 and 120"),
        ("repeat n=inf", "repeat: n must be a number"),
        ("throw n=1000", "n 1 to 64"),
        ("throw time=1e9", "bad grid"),
        ("fade out=1e9", "fade: out must be a number"),
        ("stutter pitch=-900", "between -36 and 36"),
        ("stutter decay=900", "decay must be 0.01 to 4"),
        ("swell at=0.5 decay=900", "decay must be 0.05 to 30"),
        ("slice n=4; order 0@999", "@ is in dB, between -120 and 120"),
        ("slice n=4; order 0^999", r"\^ is in semitones, between -48 and 48"),
        ("slice n=4; order 0 1 repeat=99999", "over the limit of 20000"),
        ("slice n=4; order 0 1 step=1/1 repeat=9999", "chop makes up to 600 s"),
        ("throw time=8/1 n=64", "throw with its echoes would be"),
    ):
        with pytest.raises(ValueError, match=message):
            chop.run(steps, recipe, 120, tmp_path)
    with pytest.raises(ValueError, match="bpm must be"):
        chop.run(steps, "reverse", bpm=900, out_dir=tmp_path)
    with pytest.raises(ValueError, match="not found"):
        chop.run(tmp_path / "missing.wav", "reverse")


@pytest.mark.anyio
async def test_chop_is_an_fl_audio_action(steps, tmp_path, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    out = json.loads(
        await server.fl_audio(
            action="chop", path=str(steps), ops="slice grid=1/4; order 0 0 3 2r", bpm=120.0
        )
    )
    assert out["beats"] == 4.0 and out["ops"] == ["slice", "order"]
    assert str(tmp_path / "data") in out["audio"] and "chops" in out["audio"]
    with pytest.raises(ToolError, match="chop needs ops"):
        await server.fl_audio(action="chop", path=str(steps))
    with pytest.raises(ToolError, match="chop needs path"):
        await server.fl_audio(action="chop", ops="reverse")
    with pytest.raises(ToolError, match="unknown chop operation"):
        await server.fl_audio(action="chop", path=str(steps), ops="wobble")


def test_every_recipe_in_the_guide_runs(clicks, tmp_path):
    import re

    from fl_mcp import guides, oneshot

    text = guides.body("sample")
    recipes = re.findall(r"```recipe\n(.*?)```", text, flags=re.S)
    assert len(recipes) >= 9
    for recipe in recipes:
        res = run(clicks, recipe, tmp_path)
        assert res["seconds"] > 1.0 and res["peak_db"] > -60.0, recipe
    named = set(re.findall(r"^\| `([a-z]+)`", text, flags=re.M)) | {"slice", "order", "shuffle"}
    named -= set(oneshot.KINDS)  # the table above it
    assert named - {"gain"} <= set(chop._OPS), named - set(chop._OPS)
    assert set(chop._OPS) - named <= {"normalize", "trim", "export"}


@pytest.mark.parametrize("order", ["", "order 7 2 0 5; "])
def test_an_export_after_a_change_of_tempo_cuts_what_is_heard(order, steps, tmp_path):
    res = run(steps, f"slice grid=1/4; {order}stretch to=150 mode=resample; export", tmp_path)
    channels = json.loads(open(res["score"], encoding="utf-8").read())["channels"]
    assert len(channels) == (4 if order else 8)
    for channel in channels:
        data = sf.read(channel["wav"], always_2d=True)[0][:, 0]
        k = int(channel["name"].split()[1])
        assert len(data) / FS == pytest.approx(0.4, abs=0.002)  # a beat at 150
        assert pitch_of(data) == pytest.approx(220 * (k + 1) * 1.25, rel=0.02)


def test_a_shuffle_takes_the_slices_to_keep_as_a_json_list(steps, tmp_path):
    ops = [{"op": "slice", "grid": "1/4"}, {"op": "shuffle", "seed": 3}]
    ops[1]["keep"] = [0, 4]
    listed = run(steps, ops, tmp_path)
    ops[1]["keep"] = "0,4"
    assert listed["notes"] == run(steps, ops, tmp_path)["notes"]
