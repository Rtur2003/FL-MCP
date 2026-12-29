"""Section by section against a reference (fl_audio action=compare sections=...): finding the
sections, naming and pairing them, and moves that belong to one section only."""

import json

import pytest

np = pytest.importorskip("numpy")
signal = pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")


from fl_mcp import audio, sections, server  # noqa: E402
from fl_mcp.music import GENRES  # noqa: E402
from tests.flpgen import parse, template  # noqa: E402

FS = 24000  # enough for every band but the last two, and quick


def band(lo, hi, db, seconds, seed, side=0.1, fs=FS):
    rng = np.random.default_rng(seed)
    sos = signal.butter(4, [lo, min(hi, fs * 0.49)], "band", fs=fs, output="sos")
    mid, wide = (signal.sosfilt(sos, rng.standard_normal(int(seconds * fs))) for _ in "ms")
    mid, wide = mid / mid.std(), side * wide / wide.std()
    return 10 ** (db / 20) * np.stack([mid + wide, mid - wide], axis=1)


def beat(seconds, db, fs=FS):
    t = np.arange(int(seconds * fs)) / fs % 0.5
    return 10 ** (db / 20) * (np.sin(2 * np.pi * 55 * t) * np.exp(-t * 12))[:, None] * [1, 1]


def verse(seconds, seed, fs=FS):
    return band(100, 2500, -26, seconds, seed, 0.15, fs) + beat(seconds, -16, fs)


def chorus(seconds, seed, side=0.5, fs=FS):
    return band(60, 14000, -21, seconds, seed, side, fs) + beat(seconds, -14, fs)


def song(*parts, fs=FS):
    """('v', 16) and so on, one after the other."""
    make = {"v": verse, "c": chorus}
    return np.concatenate([make[k](sec, n, fs=fs) for n, (k, sec) in enumerate(parts)])


@pytest.fixture
def wav(tmp_path):
    def write(name, x, fs=FS):
        sf.write(tmp_path / name, np.asarray(x, "float32"), fs, subtype="FLOAT")
        return tmp_path / name

    return write


def found(x, fs=FS):
    return [(round(s.start, 1), s.name) for s in sections.detect(x, fs)]


def row(out, name):
    return next(r for r in out["sections"] if r["section"] == name)


def test_sections_are_found_where_the_sound_changes_not_in_equal_parts():
    got = sections.detect(song(("v", 16), ("c", 10), ("v", 21), ("c", 13)), FS)
    assert [s.name for s in got] == ["verse", "chorus", "verse", "chorus"]
    assert [s.start for s in got] == pytest.approx([0, 16, 26, 47], abs=0.15)
    assert got[-1].end == pytest.approx(60, abs=0.15)


def test_intro_outro_silence_and_ring_out():
    quiet = [band(300, 2000, -45, 8, seed) for seed in (31, 32)]
    whole = np.concatenate([quiet[0], song(("v", 12), ("c", 12), ("v", 12)), quiet[1]])
    assert [n for _, n in found(whole)] == ["intro", "verse", "chorus", "verse", "outro"]

    gap = np.zeros((2 * FS, 2))
    got = sections.detect(np.concatenate([gap, verse(10, 1), gap, chorus(10, 2), gap]), FS)
    assert [s.name for s in got] == ["verse", "chorus"]
    assert [x for s in got for x in s[:2]] == pytest.approx([2, 12, 14, 24], abs=0.15)

    tail = chorus(8, 5) * np.exp(-np.arange(8 * FS) / FS * 0.8)[:, None]
    got = sections.detect(np.concatenate([verse(12, 1), chorus(12, 2), tail]), FS)
    assert [s.name for s in got] == ["verse", "chorus"]


def test_one_level_is_one_section():
    assert [s.name for s in sections.detect(chorus(30, 1), FS)] == ["whole"]
    assert [s.name for s in sections.detect(chorus(3, 1), FS)] == ["whole"]
    with pytest.raises(ValueError, match="silent"):
        sections.detect(np.zeros((8 * FS, 2)), FS)


@pytest.mark.parametrize(
    ("energy", "names"),
    [
        ([-20, -10], "verse chorus"),
        ([-20, -10, -20, -10], "verse chorus verse chorus"),
        ([-25, -14, -10], "intro verse chorus"),
        ([-24, -14, -10, -14, -9.5, -22], "intro verse chorus verse chorus outro"),
        ([-14, -10, -20, -14, -10], "verse chorus break verse chorus"),
        ([-13, -10, -13], "verse chorus verse"),
        ([-18, -10, -8.4], "verse chorus chorus"),
        (
            ([-26] + [-17.7] * 2 + [-16] * 3) * 2,
            "intro verse verse chorus chorus chorus break verse verse chorus chorus chorus",
        ),
        ([-16.8] + [-22, -15, -14] * 4, "chorus" + " verse chorus chorus" * 4),
        ([-10, -10.5, -11], "whole whole whole"),
        ([-12], "whole"),
    ],
)
def test_names_follow_the_energy(energy, names):
    assert " ".join(sections._names(energy, [10.0] * len(energy))) == names


def test_section_names_are_read_by_meaning():
    same = {"drop": "chorus", "hook": "chorus", "bridge": "break"}
    for genre in GENRES.values():
        for sec in genre.sections:
            if sec.name[0] != "[":
                assert sections.kind_of(sec.name) == same.get(sec.kind, sec.kind), sec.name
    for name, kind in {
        "Pre-Chorus 2": "build",
        "final chorus": "chorus",
        "NAKARAT": "chorus",
        "Kıta 1": "verse",
        "V2": "verse",
        "Mid 8": "break",
        "Giriş": "intro",
        "ÇIKIŞ": "outro",
        "Solo 2": "solo",
    }.items():
        assert sections.kind_of(name) == kind, name


@pytest.fixture
def pair(wav):
    """A mix with a harsh verse that is too loud and a muddy, narrow chorus; the reference has
    the same parts at other times."""

    def bad_verse(seconds, seed):
        return 1.4 * (verse(seconds, seed) + band(2200, 5500, -26, seconds, seed + 50))

    def bad_chorus(seconds, seed):
        return chorus(seconds, seed, 0.08) + band(260, 480, -20, seconds, seed + 60, 0.05)

    mix = [bad_verse(14, 21), bad_chorus(12, 22), bad_verse(10, 23), bad_chorus(12, 24)]
    ref = song(("v", 10), ("c", 16), ("v", 18), ("c", 8))
    return wav("mix.wav", np.concatenate(mix) / 3), wav("ref.wav", ref)


def test_the_chorus_gets_other_moves_than_the_verse(pair):
    out = sections.compare(*pair)
    assert [n for _, n in out["structure"]["mix"]] == ["verse", "chorus"] * 2
    assert [t for t, _ in out["structure"]["mix"]] == pytest.approx([0, 14, 26, 36], abs=0.2)
    assert [t for t, _ in out["structure"]["reference"]] == pytest.approx([0, 10, 26, 44], abs=0.2)
    low, high = row(out, "verse"), row(out, "chorus")
    assert len(low["mix"]["at"]) == len(high["reference"]["at"]) == 2

    todo = {r["section"]: [m["about"] for m in r["moves"]] for r in out["sections"]}
    assert "high_mid" in todo["verse"] and "low_mid" not in todo["verse"]
    assert todo["chorus"][0] == "low_mid" and "high_mid" not in todo["chorus"]
    assert "width" in todo["chorus"] and "width" not in todo["verse"]
    assert todo["chorus"][-1] == "loudness" and todo["verse"][-1] == "level"
    assert low["bands_diff_db"]["high_mid"] > 5 and high["bands_diff_db"]["low_mid"] > 5
    assert abs(high["bands_diff_db"]["high_mid"]) < 1.5  # the mud does not make the rest look weak
    where = {m["about"]: m["where"] for r in out["sections"] for m in r["moves"]}
    assert where["low_mid"] == where["width"] == where["level"] == "this section"
    assert where["loudness"] == "every section"


def test_the_step_into_the_chorus_is_compared(pair):
    out = sections.compare(*pair)
    low, high, step = row(out, "verse"), row(out, "chorus"), out["contrast"]
    assert (step["from"], step["to"]) == ("verse", "chorus")
    for side in ("mix", "reference"):
        assert step[side]["loudness_lu"] == pytest.approx(
            high[side]["lufs_i"] - low[side]["lufs_i"], abs=0.11
        )
    miss = step["mix"]["loudness_lu"] - step["reference"]["loudness_lu"]
    assert miss < -1
    assert f"the reference goes {step['reference']['loudness_lu']:+.1f} LU" in step["notes"][0]
    assert f"mix {step['mix']['loudness_lu']:+.1f}. Lower the verse" in step["notes"][0]
    level = low["moves"][-1]
    assert level["diff"] == pytest.approx(-miss, abs=0.11) and "not the limiter" in level["do"]
    assert any(n.startswith("width") and "In the chorus, widen" in n for n in step["notes"])


def test_doing_the_moves_closes_the_gap(pair, wav):
    """In the order they are given: the mud out of the chorus, then the level of the verse."""

    def miss(out):
        return out["contrast"]["mix"]["loudness_lu"] - out["contrast"]["reference"]["loudness_lu"]

    mix, ref = pair
    out = first = sections.compare(mix, ref)
    x = audio.load(mix)[0].astype("float64")
    parts = [(name, slice(round(a * FS), round(b * FS))) for a, b, name in sections.detect(x, FS)]
    cut = row(out, "chorus")["bands_diff_db"]["low_mid"]
    for name, part in parts:
        if name == "chorus":
            spec = np.fft.rfft(x[part], axis=0)
            hz = np.fft.rfftfreq(len(x[part]), 1 / FS)
            spec[(hz >= 250) & (hz < 500)] *= 10 ** (-cut / 20)
            x[part] = np.fft.irfft(spec, len(x[part]), axis=0)
    times = [(0, "Verse"), (14, "Chorus"), (26, "Verse"), (36, "Chorus")]
    out = sections.compare(wav("tone.wav", x), ref, times)
    assert abs(row(out, "chorus")["bands_diff_db"]["low_mid"]) < 3 < cut
    level = row(out, "verse")["moves"][-1]
    assert level["about"] == "level"
    for name, part in parts:
        if name == "verse":
            x[part] *= 10 ** (-level["diff"] / 20)
    out = sections.compare(wav("level.wav", x), ref, times)
    assert abs(miss(out)) < 0.5 < 1 < abs(miss(first))
    assert "level" not in [m["about"] for m in row(out, "verse")["moves"]]


def test_the_same_fault_everywhere_is_one_move_for_the_whole_song(wav):
    ref = np.concatenate([0.4 * chorus(12, 1), chorus(12, 2)])
    sos = signal.butter(2, 2500, "high", fs=FS, output="sos")
    dull = ref - 0.8 * signal.sosfiltfilt(sos, ref, axis=0)
    out = sections.compare(wav("mix.wav", dull), wav("ref.wav", ref))
    moves = [m for r in out["sections"] for m in r["moves"] if m["about"] == "high_mid"]
    assert moves and {m["where"] for m in moves} == {"every section"}
    assert out["contrast"]["notes"] == ["the step from verse to chorus is like the reference's"]


def test_given_sections_are_paired_by_name_and_then_by_meaning(wav):
    x = song(("v", 6), ("c", 6), ("v", 6), ("c", 6))
    mix, ref = wav("mix.wav", x), wav("ref.wav", x[: 18 * FS])
    mine = [(0, "Verse 1"), (6, "Drop"), (12, "Solo"), (18, "Drop 2")]
    out = sections.compare(mix, ref, mine, [(0, "Kıta"), (6, "Nakarat"), (12, "Outro")])
    assert [r["section"] for r in out["sections"]] == ["verse", "chorus"]
    assert row(out, "chorus")["mix"]["at"] == [[6.0, 12.0], [18.0, 24.0]]
    assert out["unmatched"] == {"mix": ["solo"], "reference": ["outro"]}
    assert not any("named by energy" in n for n in out["notes"])  # nothing was guessed

    # both tracks tell a drop from a chorus, so they stay apart
    both = [(0, "Verse"), (6, "Chorus"), (12, "Drop")]
    out = sections.compare(mix, ref, both, both)
    assert [r["section"] for r in out["sections"]] == ["verse", "chorus", "drop"]
    # an end marker closes the song
    out = sections.compare(mix, ref, [(0, "Verse"), (6, "Chorus"), (12, "end")], both)
    assert row(out, "chorus")["mix"]["at"] == [[6.0, 12.0]]


def test_wrong_sections_are_explained(wav):
    mix = wav("mix.wav", song(("v", 6), ("c", 6)))
    good = [(0, "Verse"), (6, "Chorus")]
    with pytest.raises(ValueError, match=r"the mix lasts 12.0 s, but .* Chorus at 60 s"):
        sections.compare(mix, mix, [(0, "Verse"), (60, "Chorus")], good)
    with pytest.raises(ValueError, match="no section in common: the mix has solo, the ref"):
        sections.compare(mix, mix, [(0, "Solo")], good)
    with pytest.raises(ValueError, match="no section of the reference"):
        sections.compare(mix, mix, good, [(0, "end")])


def test_a_loop_against_a_song_and_a_song_against_a_loop(wav):
    loop, whole = wav("loop.wav", chorus(8, 3)), wav("song.wav", song(("v", 12), ("c", 12)))
    out = sections.compare(loop, whole)
    assert [r["section"] for r in out["sections"]] == ["whole"] and "contrast" not in out
    assert row(out, "whole")["reference"]["at"][0][0] == pytest.approx(12, abs=0.2)
    assert any("compared with the reference's chorus" in n for n in out["notes"])
    assert abs(row(out, "whole")["loudness_diff_lu"]) < 0.5

    out = sections.compare(whole, loop)
    assert [r["section"] for r in out["sections"]] == ["verse", "chorus"]
    assert "contrast" not in out and any("reference has one section" in n for n in out["notes"])

    out = sections.compare(loop, loop)
    assert row(out, "whole")["moves"] == [] and out["structure"]["mix"] == [[0.0, "whole"]]


def test_mono_other_rates_and_a_silent_part(wav):
    ref = wav("ref.wav", song(("v", 10), ("c", 10), fs=44100), 44100)
    mono = song(("v", 10), ("c", 10))[:, :1]
    out = sections.compare(wav("mono.wav", mono), ref)
    assert row(out, "chorus")["mix"]["side_db"] == sections.MONO_DB
    assert "width" in [m["about"] for m in row(out, "chorus")["moves"]]
    assert "air" not in row(out, "chorus")["bands_diff_db"]
    assert any("nothing above 12000 Hz" in n for n in out["notes"])

    x = song(("v", 6), ("c", 6), ("v", 6))
    x[12 * FS :] = 0
    marks = [(0, "Verse"), (6, "Chorus"), (12, "Outro")]
    out = sections.compare(wav("gap.wav", x), wav("full.wav", x + 1e-3), marks, marks)
    assert [r["section"] for r in out["sections"]] == ["verse", "chorus"]
    assert any("outro is silent" in n for n in out["notes"])


def test_markers_of_a_project_give_the_times(tmp_path):
    project = parse(template())
    project.set_tempo(120.0)
    bar = project.ppq * 4
    project.set_time_signature(3, 4, ticks=bar)
    for at, name in ((0, "Intro"), (4, "Verse"), (12, "Drop")):
        project.add_marker(at * bar, name)
    (tmp_path / "song.flp").write_bytes(project.dumps())
    marks = sections.project_marks(tmp_path / "song.flp")
    assert marks == [(0.0, "Intro"), (8.0, "Verse"), (24.0, "Drop")]

    project.set_playlist([(0, 1, 16 * bar, 1)])
    project.set_tempo_map([(0, 120.0), (8 * bar, 60.0)])
    (tmp_path / "ritardando.flp").write_bytes(project.dumps())
    marks = sections.project_marks(tmp_path / "ritardando.flp")
    assert marks == [(0.0, "Intro"), (8.0, "Verse"), (pytest.approx(32.0, abs=0.01), "Drop")]


def test_arc_says_what_changes_and_what_does_not(wav):
    path = wav("song.wav", song(("v", 12), ("c", 12), ("v", 12)))
    out = sections.arc(path)
    assert [s["name"] for s in out["sections"]] == ["verse", "chorus", "verse"]
    up, down = out["steps"]
    assert up["from"] == "verse" and up["to"] == "chorus" and up["at_s"] == pytest.approx(12, abs=1)
    assert any(c.startswith("louder by") for c in up["changes"])
    assert any(c.startswith("wider by") for c in up["changes"])
    assert any(c.startswith("quieter by") for c in down["changes"])
    assert not any("does not lift" in n for n in out["notes"])
    assert out["sections"][1]["width_db"] > out["sections"][0]["width_db"]


def test_arc_names_a_flat_chorus_and_a_verse_that_comes_twice(wav):
    one = verse(12, 1)
    marks = [(0, "Verse 1"), (12, "Chorus"), (24, "Verse 2")]
    out = sections.arc(wav("flat.wav", np.concatenate([one, verse(12, 2), one])), marks)
    assert out["steps"][0]["changes"] == ["nothing that is heard"]
    flat, again = out["notes"]
    assert "Chorus at 12 s does not lift off Verse 1: take 2-3 dB off" in flat
    assert "Verse 2 at 24 s sounds the same as Verse 1 at 0 s" in again


def test_a_chorus_that_is_only_much_louder_lifts(wav):
    marks = [(0, "Verse"), (12, "Chorus")]
    part = verse(12, 1)
    for db, lifts in ((2, False), (4, True)):
        x = np.concatenate([part, verse(12, 2) * 10 ** (db / 20)])
        notes = sections.arc(wav(f"{db}.wav", x), marks).get("notes", [])
        assert lifts != any("does not lift" in n for n in notes)


def test_a_build_that_empties_out_at_its_end_makes_the_drop_lift(wav):
    full = verse(24, 1)
    spectrum = np.fft.rfft(full[: 8 * FS], axis=0)
    spectrum[: 8 * 200] = 0  # its last eight seconds have nothing under 200 Hz
    thin = np.fft.irfft(spectrum, axis=0)
    build = np.concatenate([full[: 20 * FS], thin])
    marks = [(0, "Build"), (28, "Drop")]
    out = sections.arc(wav("build.wav", np.concatenate([build, verse(12, 2)])), marks)
    assert any(c.startswith("more low end by") for c in out["steps"][0]["changes"])
    assert not [n for n in out.get("notes", []) if "does not lift" in n]


@pytest.mark.anyio
async def test_the_tool_compares_sections_only_when_asked(pair):
    from mcp import Client

    mix, ref = pair

    async def ask(**args):
        async with Client(server.mcp) as client:
            answer = await client.call_tool(
                "fl_audio", {"action": "compare", "path": str(mix), "reference": str(ref), **args}
            )
        text = answer.content[0].text
        return text if answer.is_error else json.loads(text)

    plain = await ask()
    assert plain == json.loads(json.dumps(audio.compare(mix, ref)))
    auto = await ask(sections="auto")
    assert {k: auto[k] for k in plain} == plain
    assert [r["section"] for r in auto["sections"]] == ["verse", "chorus"]
    given = await ask(sections="0:Verse,14:Chorus,26:Verse,36:Chorus | auto")
    assert [r["loudness_diff_lu"] for r in given["sections"]] == pytest.approx(
        [r["loudness_diff_lu"] for r in auto["sections"]], abs=0.2
    )
    assert "bad section" in await ask(sections="verse then chorus")


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Intro (kısa)", "intro"),
        ("INTRO ŞARKI", "intro"),
        ("Interlude şarkı", "break"),
        ("KITA 2", "verse"),
        ("Kıta", "verse"),
        ("ÇIKIŞ", "outro"),
        ("BİTİŞ", "outro"),
        ("Giriş", "intro"),
    ],
)
def test_section_names_with_both_letters_i(name, kind):
    assert sections.kind_of(name) == kind
