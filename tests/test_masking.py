"""Masking matrix (fl_audio action=masking on stems): the loudness model against its own scale,
then stems with a known collision, a clean separation and the awkward cases."""

import json
import math

import pytest

np = pytest.importorskip("numpy")
signal = pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")

from fl_mcp import masking, server  # noqa: E402

FS = 48000


def noise(lo, hi, db, seconds=3.0, seed=0, fs=FS, side=0):
    """Band-limited noise at an RMS level; `side` -1 or 1 puts it in one ear."""
    x = np.random.default_rng(seed).standard_normal(int(seconds * fs))
    x = signal.sosfiltfilt(signal.butter(4, [lo, hi], "band", fs=fs, output="sos"), x)
    x *= 10 ** (db / 20) / math.sqrt(float((x**2).mean()))
    return np.stack([x * (side <= 0), x * (side >= 0)], axis=1)


@pytest.fixture
def folder(tmp_path):
    def write(name="stems", fs=FS, **stems):
        place = tmp_path / name
        place.mkdir()
        for stem, x in stems.items():
            sf.write(place / f"{stem}.wav", x.astype("float32"), fs, subtype="FLOAT")
        return place

    return write


def cell(result, row, column):
    names = [s["name"] for s in result["stems"]]
    return result["matrix"][names.index(row)][names.index(column)]


def stem(result, name):
    return next(s for s in result["stems"] if s["name"] == name)


def tone(ear, f, hz, db):
    """Excitation of a steady tone, given as sound level at the listener."""
    power = np.zeros((1, 2, len(f)), dtype="float32")
    at = abs(f - hz).argmin()
    power[0, :, at] = 10 ** (db / 10) * masking._to_inner_ear(np, f)[at]
    return power


def test_loudness_model_reads_the_sone_scale_and_the_masked_threshold():
    ear = masking._ear(np)
    f = masking.erb_hz(np.arange(1, 40, 0.25))
    assert len(ear.fc) == 2 * masking.BANDS and 45 < ear.fc[0] < 50

    def sones(hz, db):
        power = tone(ear, f, hz, db)
        e = masking._excite(power, masking._filters(np, power, f, ear.fc))
        return float(masking._alone(np, e, ear).sum())

    # one sone is a 1 kHz tone at 40 dB, and every 10 dB doubles it; 20 % is under 3 phons
    for db, want in ((40, 1), (50, 2), (60, 4), (70, 8), (80, 16)):
        assert sones(1000, db) == pytest.approx(want, rel=0.2)
    assert sones(1000, 0) < 0.02 and sones(50, 40) < 0.05  # below or at the threshold of hearing
    assert sones(3000, 60) > sones(1000, 60) > sones(100, 60)

    e, quiet = np.array([1e6]), ear.quiet[40:41]
    one = masking._Ear(*(x[40:41] for x in ear))
    alone = float(masking._alone(np, e, one)[0])
    left = {db: float(masking._beside(np, e, e * 10 ** (db / 10), one)[0]) for db in (-60, 0, 20)}
    assert left[-60] == pytest.approx(alone, rel=0.03)
    assert 0 < left[0] < 0.5 * alone
    assert left[20] < 0.01 * alone
    # both forms of the equation meet at the masked threshold, where a sound is only just heard
    edge = one.k * 1e6 + quiet
    near = [float(masking._beside(np, edge * x, np.array([1e6]), one)[0]) for x in (0.999, 1.001)]
    assert near[0] == pytest.approx(near[1], rel=0.05)
    assert near[1] == pytest.approx(float(masking._alone(np, quiet, one)[0]), rel=0.1)


def test_equal_bands_hide_each_other_and_far_bands_do_not(folder):
    both = masking.matrix(
        folder("same", a=noise(800, 1200, -20, seed=1), b=noise(800, 1200, -20, seed=2))
    )
    assert cell(both, "a", "b") > 60 and abs(cell(both, "a", "b") - cell(both, "b", "a")) <= 3
    assert both["matrix"][0][0] == both["matrix"][1][1] == 0
    top = both["collisions"][0]
    assert top["stems"] == ["a", "b"] and top["hz"][0] <= 900 and top["hz"][1] >= 1100
    # two copies of one part: a cut only moves the problem from one to the other
    assert both["moves"] == [] and "sidechain" in both["notes"][-1]
    assert both["after_moves"] == both["masking_index"] > 60

    apart = masking.matrix(
        folder("apart", a=noise(100, 200, -20, seed=1), b=noise(3000, 5000, -20, seed=2))
    )
    assert cell(apart, "a", "b") <= 1 and cell(apart, "b", "a") <= 1
    assert apart["collisions"] == [] and apart["moves"] == [] and "notes" not in apart
    assert apart["masking_index"] < 1


def test_bands_are_critical_bands_and_the_answer_is_json(folder):
    out = masking.matrix(folder(a=noise(300, 900, -20, seed=1), b=noise(500, 2000, -22, seed=2)))
    edges = out["bands_hz"]
    assert len(edges) == masking.BANDS + 1 and edges == sorted(edges)
    assert edges[0] == 20 and 15000 < edges[-1] < 16000
    for lo, hi in zip(edges[1:], edges[2:], strict=False):  # each is one ERB wide at its middle
        mid = math.sqrt(lo * hi)
        assert hi - lo == pytest.approx(24.7 * (0.00437 * mid + 1), rel=0.06)
    row = stem(out, "a")["by_band"]
    assert len(row) == masking.BANDS and row[-1] is None  # nothing of it up there
    assert all(0 <= x <= 100 for x in row if x is not None)
    json.dumps(out)


def test_a_loud_low_sound_hides_what_is_above_it_more_than_below(folder):
    up = masking.matrix(
        folder("up", low=noise(150, 300, -14, seed=1), high=noise(600, 1000, -34, seed=2))
    )
    down = masking.matrix(
        folder("down", low=noise(150, 300, -34, seed=1), high=noise(600, 1000, -14, seed=2))
    )
    assert cell(up, "high", "low") >= 1.5 * cell(down, "low", "high") > 0


def test_panned_stems_do_not_collide(folder):
    a, b = noise(800, 1200, -20, seed=1, side=-1), noise(800, 1200, -20, seed=2, side=1)
    out = masking.matrix(folder(a=a, b=b))
    assert cell(out, "a", "b") == cell(out, "b", "a") == 0 and out["collisions"] == []


def test_silence_and_quiet_parts_do_not_change_the_score(folder):
    a, b = noise(500, 1500, -20, 2, seed=1), noise(700, 2500, -20, 2, seed=2)
    full = masking.matrix(folder("full", a=a, b=b))
    gap = np.zeros((4 * FS, 2))
    hiss = noise(700, 2500, -75, 4, seed=3)
    out = masking.matrix(folder("gaps", a=np.concatenate([a, gap]), b=np.concatenate([b, hiss])))
    for pair in (("a", "b"), ("b", "a")):
        assert cell(out, *pair) == pytest.approx(cell(full, *pair), abs=2)
    assert stem(full, "a")["plays_pct"] == 100 and 30 <= stem(out, "b")["plays_pct"] <= 36
    assert out["masking_index"] == pytest.approx(full["masking_index"], abs=2)

    # they never play at the same time
    turns = masking.matrix(folder("turns", a=np.concatenate([a, gap]), b=np.concatenate([gap, b])))
    assert turns["matrix"] == [[0, 0], [0, 0]] and turns["collisions"] == []


def test_playback_level_rate_length_and_mono_do_not_matter(folder, tmp_path):
    a, b = noise(300, 900, -20, 3, seed=1), noise(500, 2000, -24, 2, seed=2)
    want = masking.matrix(folder("plain", a=a, b=b))["matrix"]
    assert masking.matrix(folder("soft", a=a / 30, b=b / 30))["matrix"] == want

    mixed = tmp_path / "mixed"
    mixed.mkdir()
    slow = signal.resample_poly(b[:, 0], 147, 160)
    sf.write(mixed / "a.wav", a.astype("float32"), FS, subtype="FLOAT")
    sf.write(mixed / "b.flac", slow.astype("float32"), 44100, subtype="PCM_24")
    out = masking.matrix(mixed)
    assert np.allclose(out["matrix"], want, atol=2) and out["dur_s"] == 3.0
    assert stem(out, "b")["plays_pct"] == pytest.approx(67, abs=3)


def peaking(x, hz, db, q, fs=FS):
    """The textbook digital peaking filter, which Fruity Parametric EQ 2 matches."""
    a, w = 10 ** (db / 40), 2 * math.pi * hz / fs
    alpha = math.sin(w) / (2 * q)
    top = [1 + alpha * a, -2 * math.cos(w), 1 - alpha * a]
    return signal.lfilter(top, [1 + alpha / a, -2 * math.cos(w), 1 - alpha / a], x, axis=0)


def test_the_suggested_cuts_do_what_they_promise(folder):
    lead = noise(1000, 3000, -20, seed=1)
    pad = noise(200, 900, -18, seed=2) + noise(900, 6000, -26, seed=3)
    out = masking.matrix(folder("before", lead=lead, pad=pad))
    move = out["moves"][0]
    assert move["stem"] == "pad" and move["for"] == "lead"
    hit = out["collisions"][move["collision"]]
    assert set(hit["stems"]) == {"lead", "pad"} and hit["hz"][0] < move["hz"] < hit["hz"][1]
    assert -6 <= move["db"] <= -1 and 0.6 < move["q"] < 5
    octaves = move["octaves"]
    assert move["q"] == pytest.approx(math.sqrt(2**octaves) / (2**octaves - 1), abs=0.01)
    assert out["after_moves"] < out["masking_index"]

    stems = {"lead": lead, "pad": pad}
    for m in out["moves"]:
        stems[m["stem"]] = peaking(stems[m["stem"]], m["hz"], m["db"], m["q"])
    after = masking.matrix(folder("after", **stems))
    assert cell(after, "lead", "pad") < cell(out, "lead", "pad") - 3
    for name in stems:
        if all(m["stem"] != name for m in out["moves"]):
            assert stem(after, name)["hidden_pct"] == pytest.approx(
                stem(out, name)["after_moves_pct"], abs=2
            )


def test_the_most_hidden_stem_is_helped_and_a_stem_that_is_too_loud_is_named(folder):
    bass = noise(60, 400, -24, seed=1)
    strings = noise(200, 3000, -16, seed=2)
    out = masking.matrix(folder("fair", bass=bass, strings=strings))
    assert stem(out, "bass")["hidden_pct"] > stem(out, "strings")["hidden_pct"]
    assert out["moves"][0]["stem"] == "strings" and out["moves"][0]["for"] == "bass"
    assert stem(out, "bass")["after_moves_pct"] < stem(out, "bass")["hidden_pct"]

    others = {f"s{n}": noise(400 * 1.5**n, 1600 * 1.5**n, -34, seed=n) for n in range(3)}
    loud = masking.matrix(folder("loud", wall=noise(200, 8000, -10, seed=8), **others))
    assert loud["notes"][0].startswith("wall hides") and "lower its level" in loud["notes"][0]
    assert not any("lower its level" in n for n in out.get("notes", []))


def test_cuts_on_one_stem_stay_within_six_db(folder):
    stems = {f"s{n}": noise(400 * 1.3**n, 1600 * 1.3**n, -24, seed=n) for n in range(4)}
    stems["wide"] = noise(200, 6000, -12, seed=9)
    out = masking.matrix(folder(**stems))
    assert out["moves"] and len(out["moves"]) <= masking.MAX_MOVES
    f = np.geomspace(100, 10000, 400)
    for name in stems:
        cuts = [m for m in out["moves"] if m["stem"] == name]
        assert len(cuts) <= masking.MAX_PER_STEM
        total = np.ones(len(f))
        for m in cuts:
            total *= masking.peak_gain(f, m["hz"], m["db"], m["q"])
        assert 10 * math.log10(total.min()) > -9  # neighbouring skirts add a little


def test_a_cut_that_only_helps_the_frames_it_was_tried_on_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(masking, "PLAN_FRAMES", 6)  # six frames of 45 say little about the mix
    rng, fs = np.random.default_rng(3), 22050
    t = np.arange(2 * fs) / fs
    for k in range(3):
        level = np.repeat(rng.uniform(0, 1, 16) ** 2, len(t) // 16 + 1)[: len(t)]
        hz = rng.uniform(150, 3000)
        tone = np.sin(2 * np.pi * hz * t) + 0.5 * np.sin(2 * np.pi * hz * rng.uniform(1, 2) * t)
        sf.write(tmp_path / f"{k}.wav", 0.2 * level * tone, fs)
    out = masking.matrix(tmp_path)
    assert out["after_moves"] <= out["masking_index"]


def test_long_files_are_sampled_the_same_way_every_time(folder, monkeypatch):
    a, b = noise(300, 900, -20, 12, seed=1), noise(500, 2000, -24, 12, seed=2)
    place = folder(a=a, b=b)
    whole = masking.matrix(place)
    monkeypatch.setattr(masking, "MAX_FRAMES", 60)
    first = masking.matrix(place)
    assert first == masking.matrix(place)
    assert np.allclose(first["matrix"], whole["matrix"], atol=3)


def test_master_and_silent_stems_are_left_out_and_errors_say_what_is_wrong(folder, monkeypatch):
    a, b = noise(500, 1500, -20, 1, seed=1), noise(700, 2500, -20, 1, seed=2)
    place = folder("song", song_Master=a + b, a=a, b=b, empty=a * 0)
    out = masking.matrix(place)
    assert [s["name"] for s in out["stems"]] == ["a", "b"] and out["silent"] == ["empty"]
    assert len(out["matrix"]) == 2

    with pytest.raises(ValueError, match="two or more stems besides the master"):
        masking.matrix([place / "a.wav", place / "song_Master.wav"])
    with pytest.raises(ValueError, match="only a makes a sound"):
        masking.matrix([place / "a.wav", place / "empty.wav"])
    with pytest.raises(ValueError, match="every stem is silent"):
        masking.matrix(folder("none", x=a * 0, y=a * 0))
    with pytest.raises(ValueError, match="audio file not found"):
        masking.matrix([place / "a.wav", place / "gone.wav"])
    with pytest.raises(ValueError, match="stem folder not found"):
        masking.matrix(place / "gone")
    with pytest.raises(ValueError, match="a.wav is shorter"):
        masking.matrix(folder("cut", a=a[:100], b=b))
    (place / "text.wav").write_text("no audio")
    with pytest.raises(ValueError, match="cannot read text.wav"):
        masking.matrix(place)
    monkeypatch.setattr(masking, "MAX_STEMS", 1)
    with pytest.raises(ValueError, match="at most 1"):
        masking.matrix([place / "a.wav", place / "b.wav"])

    other = folder("other", a=b)
    monkeypatch.setattr(masking, "MAX_STEMS", 40)
    assert [s["name"] for s in masking.matrix([place / "a.wav", other / "a.wav"])["stems"]] == [
        "song/a.wav",
        "other/a.wav",
    ]


@pytest.mark.anyio
async def test_masking_tool_takes_stems_or_a_pair(folder):
    from mcp import Client

    a, b = noise(500, 1500, -20, 1, seed=1), noise(700, 2500, -20, 1, seed=2)
    place = folder(a=a, b=b, master=a + b)

    async def ask(**args):
        async with Client(server.mcp) as client:
            answer = await client.call_tool("fl_audio", {"action": "masking", **args})
        return answer.is_error, answer.content[0].text

    failed, text = await ask(path=str(place))
    assert not failed
    by_folder = json.loads(text)
    assert [s["name"] for s in by_folder["stems"]] == ["a", "b"]
    failed, text = await ask(path=f"{place / 'a.wav'}, {place / 'b.wav'}")
    assert not failed and json.loads(text) == by_folder

    failed, text = await ask(path=str(place / "a.wav"), reference=str(place / "b.wav"))
    pair = json.loads(text)
    assert not failed and set(pair) >= {"masking_index", "colliding_bands", "eq_moves"}
    for args in ({}, {"path": str(place / "a.wav")}):
        failed, text = await ask(**args)
        assert failed and "folder or comma list of stems" in text and "reference" in text
