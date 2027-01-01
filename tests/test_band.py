"""A sound, a level and a place in the mix for every part of a plan."""

import copy
import json
import math
import struct

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")

from mcp import Client  # noqa: E402

from fl_mcp import audition, band, flp, library, produce, server, voices  # noqa: E402
from fl_mcp.music.compose import compose  # noqa: E402
from fl_mcp.music.genres import GENRES, peak_shift  # noqa: E402
from tests.flpgen import template  # noqa: E402
from tests.test_flp import _make_fst  # noqa: E402

FS = 44100
# name -> what a preset was heard to do, in the order of voices.COLS
HEARD = {
    "SimSynth/BassMoog": ["bass", -12, -12, 5, -5, 0.1, 300, -60, 0, 0.8, 0, -22.4],
    "FL Keys/Plain Piano": ["keys", -14, -14, 0, -8, 0.3, 900, -20, 0, 0.9, 0, -22],
    "Sytrus/Pad/Slow": ["pad", -10, -12, 200, -1, 0.8, 800, -3, 12, 0.8, 0, -17.8],
    "SimSynth/PolySynthBright": ["lead", -9, -9, 5, -2, 0.2, 2400, -9, -12, 0.7, 0, -17],
    "Kepler/Plucks/Zap": ["pluck", -11, -11, 0, -40, 0.1, 1800, -9, 0, 0.8, 0, -22],
}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    """A computer with an empty project, five presets and a sample for every drum."""
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    empty = tmp_path / "Empty.flp"
    empty.write_bytes(
        template(version="25.2.5.5319", sampler=True, seed=False, inserts=30, clips=0)
    )
    monkeypatch.setattr(audition, "stage", lambda: empty)
    root = tmp_path / "Generators"
    for name in HEARD:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / f"{name}.fst").write_bytes(_make_fst(name.split("/")[0], name.split("/")[-1]))
    monkeypatch.setattr(voices, "folders", lambda: [root])
    rows = {k: dict(zip(voices.COLS, v, strict=True)) for k, v in HEARD.items()}
    monkeypatch.setattr(voices, "table", lambda: rows)
    monkeypatch.setattr(band, "_echo", lambda: None)
    drum = tmp_path / "drum.wav"
    t = np.arange(FS // 4) / FS
    sf.write(drum, 0.5 * np.sin(2 * np.pi * 100 * t) * np.exp(-t * 20), FS)
    monkeypatch.setattr(
        library, "pick_kit", lambda genre, roles, seed=None: {r: {"p": str(drum)} for r in roles}
    )
    return tmp_path


def _faders(song):
    """insert -> gain in dB of its fader."""
    out = {}
    for e in song.events:
        if e.id == flp.INIT_EVENTS:
            for off in range(0, len(e.data) - 11, 12):
                rid = int.from_bytes(e.data[off + 4 : off + 8], "little")
                raw = int.from_bytes(e.data[off + 8 : off + 12], "little")
                if rid & 0xFFFF == 0x1FC0 and raw:
                    out[((rid >> 16) - song.mixer_ids()) // 0x40] = 20 * math.log10(
                        (11 ** (raw / 12800) - 1) / 10
                    )
    return out


def test_every_part_of_a_house_track_gets_a_sound_and_the_level_of_the_plan(studio):
    plan = compose("house", seed=3, length="short")
    made = produce.export_flp(plan)
    assert made["no_channel"] == [] and made["verify"]["ok"], made["verify"]
    assert made["instruments"]["bass"] == "SimSynth/BassMoog"
    assert made["instruments"]["chords"] == "FL Keys/Plain Piano"
    assert "Kepler" in made["edition"]
    song = flp.Flp.open(made["file"])
    names = [m["name"] for m in song.markers()]
    assert [n for n in names if n] and len(names) >= len(plan.sections)
    kick = made["mix"]["gain_db"]["kick"]
    # the file peaks near -6.5 dBFS, the sampler takes 8.2 off, the plan asks for -8
    assert -1 < kick <= 5
    assert _faders(song)[1] == pytest.approx(kick, abs=0.1)
    assert made["mix"]["buses"].keys() == {"Reverb"}  # there is no echo preset on this computer
    assert made["mix"]["ducked"]["bass"] < 0


def test_a_spiky_sound_gets_more_level_than_a_held_one(studio, monkeypatch):
    plan = compose("house", seed=3, length="short")
    usual = produce.export_flp(plan)
    rows = copy.deepcopy(voices.table())
    monkeypatch.setattr(voices, "table", lambda: rows)
    lead, chords = (usual["instruments"][role] for role in ("lead", "chords"))
    usual = usual["mix"]["gain_db"]
    levels = rows[lead]["loud"], rows[chords]["loud"]
    # 5 dB more and 5 dB less between peak and loudness
    for by, more in ((-5, 4), (5, -4)):
        rows[lead]["loud"], rows[chords]["loud"] = (loud + by for loud in levels)
        got = produce.export_flp(plan)["mix"]["gain_db"]
        assert got["lead"] == pytest.approx(usual["lead"] + more, abs=0.2)
        assert got["chords"] == usual["chords"]  # what one held note has says little of a part
    assert peak_shift(40) == -peak_shift(-40) < 10


def test_chords_of_a_synth_whose_notes_start_at_one_phase_are_turned_down_more():
    plan = compose("house", seed=3, length="short")
    sound = {"peak_db": -10.0, "tail": 0.0}
    usual, dx10 = (
        band._gain(plan, "chords", sound | {"path": f"C:/Generators/{name}/Keys.fst"}, False)
        for name in ("Sytrus", "Fruity DX10")
    )
    assert usual - dx10 == pytest.approx(3.5)


def test_a_short_spiky_kick_gets_more_level_than_a_long_one_of_the_same_peak(studio, monkeypatch):
    plan = compose("house", seed=3, length="short")
    gains = []
    for name, decay in (("long", 6), ("spiky", 60)):
        file = studio / f"{name}.wav"
        t = np.arange(FS // 2) / FS
        sf.write(file, 0.9 * np.cos(2 * np.pi * 60 * t) * np.exp(-t * decay), FS)
        kit = {"p": str(file)}
        monkeypatch.setattr(
            library, "pick_kit", lambda g, roles, seed=None, k=kit: {r: k for r in roles}
        )
        gains.append(produce.export_flp(plan)["mix"]["gain_db"]["kick"])
    assert gains[1] > gains[0] + 3
    monkeypatch.setattr(band.samplefile, "load", lambda *a: (_ for _ in ()).throw(ValueError()))
    assert band._crest("damaged.wav") is None  # then only the peak counts


def test_a_sound_too_quiet_for_its_fader_gets_more_of_its_channel(studio, monkeypatch):
    plan = compose("house", seed=3, length="short")
    usual = produce.export_flp(plan)
    file = studio / "quiet.wav"
    t = np.arange(FS // 4) / FS
    sf.write(file, 0.02 * np.sin(2 * np.pi * 100 * t) * np.exp(-t * 20), FS)
    kit = library.pick_kit
    monkeypatch.setattr(
        library, "pick_kit", lambda *a, **k: {**kit(*a, **k), "kick": {"p": str(file)}}
    )
    made = produce.export_flp(plan)
    song = flp.Flp.open(made["file"])
    start, stop = song._channel_spans()[made["channels"]["kick"]]
    level = next(e.data for e in song.events[start:stop] if e.id == flp.CHAN_LEVELS)
    assert struct.unpack_from("<I", level, 4)[0] == 12800  # its volume knob is at the end
    lower = usual["mix"]["gain_db"]["bass"] - made["mix"]["gain_db"]["bass"]
    assert 0 <= lower <= band._GIVES


def test_where_nothing_pumps_the_bass_only_gives_way_for_a_quarter_beat(studio):
    plan = compose("lofi", seed=3, length="sketch")
    made = produce.export_flp(plan)
    assert -3 < made["mix"]["ducked"]["bass"] < 0
    song = flp.Flp.open(made["file"])
    rid, _ = flp.automation_target(f"channel:{made['channels']['bass']}:vol")
    points = {
        tick: value
        for _, ev in song._automation_events()
        for tick, target, value in struct.iter_unpack("<IIi", ev.data)
        if target == rid
    }
    first = round(band.kicks(plan)[0] * song.ppq)
    assert points[first] < 10000 == points[first + song.ppq // 4]


def test_a_preset_that_sounds_an_octave_away_is_played_an_octave_the_other_way(studio):
    plan = compose("house", seed=3, length="short")
    parts, _ = band.fx_parts(plan)
    moved = band.shifted(parts, {"pad": {"shift": -12}, "bass": {"shift": 0}})
    for was, now in zip(plan.patterns, moved.patterns, strict=True):
        if "pad" in was.parts:
            before, after = was.parts["pad"].events, now.parts["pad"].events
            assert [e.p - 12 for e in before] == [e.p for e in after]
        if "bass" in was.parts:
            assert [e.p for e in was.parts["bass"].events] == [
                e.p for e in now.parts["bass"].events
            ]


def test_the_effects_of_a_plan_are_a_riser_an_impact_and_a_downlifter(studio):
    plan = compose("techno", seed=1, length="full")
    parts, sounds = band.fx_parts(plan)
    assert "fx" not in parts.roles and "impact" in sounds
    riser = next(r for r in sounds if r.startswith("riser"))
    beats = float(riser.split()[1])
    assert sf.info(sounds[riser]).duration == pytest.approx(beats * 60 / plan.bpm, abs=0.02)
    before = sum(len(p.parts["fx"].events) for p in plan.patterns if "fx" in p.parts)
    assert before == sum(len(p.parts[r].events) for p in parts.patterns for r in sounds
                         if r in p.parts)  # fmt: skip
    again = band.fx_parts(plan)[1]
    assert again == sounds  # the same files, not new ones
    plan.seed = 2**31 - 1  # as large as a seed that nobody gave
    assert len(band.fx_parts(plan)[1]) == len(sounds)


def test_an_808_is_made_tuned_and_ends_when_the_next_note_comes(studio):
    plan = compose("trap", seed=2, length="sketch")
    made = produce.export_flp(plan)
    assert made["instruments"]["bass"] == "808 made here"
    song = flp.Flp.open(made["file"])
    start, stop = song._channel_spans()[made["channels"]["bass"]]
    held = {e.id: int.from_bytes(e.data, "little") for e in song.events[start:stop]}
    assert held[flp.CHAN_ROOT] == band._ROOT
    assert held[flp.CHAN_CUT] == band._CUT_GROUP | band._CUT_GROUP << 16


def test_a_part_is_turned_down_at_every_kick_and_comes_back(studio):
    plan = compose("house", seed=3, length="sketch")
    made = produce.export_flp(plan)
    song = flp.Flp.open(made["file"])
    rid, _ = flp.automation_target(f"channel:{made['channels']['bass']}:vol")
    points = {
        tick: value
        for _, ev in song._automation_events()
        for tick, target, value in struct.iter_unpack("<IIi", ev.data)
        if target == rid
    }
    at = band.kicks(plan)
    assert len(at) > 40 and at[0] == 4 * next(
        c.bar for c in plan.clips if "kick" in plan.patterns[c.pattern].parts
    )
    full, down = max(points.values()), min(points.values())
    assert full == 10000
    assert all(points[round(beat * song.ppq)] == down for beat in at)
    assert points[round((at[0] + 0.5) * song.ppq)] == full
    depth = 20 * math.log10((11 ** (down / 12800) - 1) / (11 ** (full / 12800) - 1))
    assert depth == pytest.approx(made["mix"]["ducked"]["bass"], abs=0.1)


def test_without_any_sample_the_drums_are_made_here(studio, monkeypatch):
    def nothing(*_, **__):
        raise ValueError("no index yet: run fl_library action=scan first")

    monkeypatch.setattr(library, "pick_kit", nothing)
    made = produce.export_flp(compose("house", seed=3, length="sketch"))
    assert made["no_channel"] == [] and made["instruments"]["kick"] == "made here"


def test_a_project_of_the_user_keeps_its_sounds_and_gets_the_missing_ones(studio):
    own = studio / "mine.flp"
    own.write_bytes(
        template(version="25.2.5.5319", channels=("Kick", "Sub Bass"), sampler=True, inserts=30)
    )
    plan = compose("house", seed=3, length="sketch")
    made = produce.export_flp(plan, str(own), sounds="auto")
    assert made["channels"]["kick"] == 0 and made["channels"]["bass"] == 1
    assert "kick" not in made["instruments"] and "chords" in made["instruments"]
    assert made["no_channel"] == [] and made["template"] == str(own)


def test_a_sound_of_the_user_wins_over_the_chosen_one(studio):
    plan = compose("house", seed=3, length="sketch")
    mine = studio / "drum.wav"
    made = produce.export_flp(plan, None, sounds=f"auto; chords={mine}")
    assert made["instruments"]["chords"] == "drum"
    assert made["instruments"]["bass"] == "SimSynth/BassMoog"


def test_a_sound_that_is_named_gets_the_level_and_octave_it_gets_when_chosen(studio, monkeypatch):
    plan = compose("house", seed=3, length="sketch")
    rows = copy.deepcopy(voices.table())
    monkeypatch.setattr(voices, "table", lambda: rows)
    rows["SimSynth/BassMoog"]["off"] = -12

    def low(made):
        notes = flp.Flp.open(made["file"]).song_notes()[made["channels"]["bass"]]
        return min(key for _, _, key, _ in notes)

    usual = produce.export_flp(plan)
    preset, drum = studio / "Generators" / "SimSynth/BassMoog.fst", studio / "drum.wav"
    named = produce.export_flp(plan, None, sounds=f"auto; bass={preset}; kick={drum}")
    for role in ("bass", "kick"):
        assert named["mix"]["gain_db"][role] == usual["mix"]["gain_db"][role]
    assert low(named) == low(usual)


def test_what_is_added_to_a_project_leaves_its_mixer_and_its_bars_alone(studio):
    own = flp.Flp.parse(
        template(version="25.2.5.5319", channels=("Vox",), sampler=True, inserts=30, clips=2)
    )
    own.add_inserts(12)
    own.rename_insert(12, "My Vocal Bus")
    (studio / "mine.flp").write_bytes(own.dumps())
    ends = max(it["position"] + it["length"] for it in own.playlist_items())
    plan = compose("house", seed=3, length="sketch")
    made = produce.export_flp(plan, str(studio / "mine.flp"), sounds="auto")
    song = flp.Flp.open(made["file"])
    assert 12 not in made["mix"]["buses"].values()
    assert flp._text(song.insert_names()[12].data) == "My Vocal Bus"
    rid, _ = flp.automation_target(f"channel:{made['channels']['bass']}:vol")
    moves = [
        tick
        for _, ev in song._automation_events()
        for tick, target, value in struct.iter_unpack("<IIi", ev.data)
        if target == rid and value < 10000
    ]
    new = song.playlist_items()[-made["clips"] :]
    begins = min(it["position"] for it in new)
    assert begins >= ends > 0
    assert min(moves) == begins + round(band.kicks(plan)[0] * song.ppq)


@pytest.mark.anyio
async def test_the_tool_writes_a_whole_project_without_a_template(studio):
    async with Client(server.mcp) as client:
        args = {"action": "flp", "genre": "house", "length": "sketch", "seed": 3}
        result = await client.call_tool("fl_produce", args)
        assert not result.is_error, result.content[0].text
        made = json.loads(result.content[0].text)["flp"]
    assert made["no_channel"] == [] and made["verify"]["ok"]


# ---------------------------------------------------------------- the instruments


def _tone(pitches, seconds=1.0, partials=6):
    t = np.arange(int(seconds * FS)) / FS
    x = sum(
        np.sin(2 * np.pi * 440 * 2 ** ((p - 69) / 12) * k * t) / k
        for p in pitches
        for k in range(1, partials + 1)
    )
    return 0.3 * x / np.abs(x).max()


def test_what_is_measured_of_a_voice():
    assert voices.semitones_off(_tone([60]), FS, 60) == 0
    assert voices.semitones_off(_tone([48]), FS, 60) == -12
    assert voices.triad(_tone([60, 64, 67]), FS, 60) > 0.5
    assert voices.triad(_tone([60]), FS, 60) < 0.2  # a mono synth plays one note of a chord
    steady = _tone([60])
    beat = steady * (np.arange(len(steady)) % (FS // 4) < FS // 8)
    assert voices.changes(steady, FS) == 0 and voices.changes(beat, FS) >= 3


@pytest.mark.parametrize(
    "name, kind",
    [
        ("Sytrus/Bass/Upright", "bass"),
        ("SimSynth/BassMoog2", "bass"),
        ("3x Osc/Organ 3", "organ"),
        ("3x Osc/Organ 3 (major)", None),
        ("Sytrus/Arp/Acid 2", None),
        ("Fruity DX10/Bright E.Piano", "keys"),
        ("FL Keys/Concert Piano", "keys"),
        ("FL Keys/default", None),
        ("Kepler/Plucks/Quickone", "pluck"),
        ("Harmor/Pad/Anything", None),
    ],
)
def test_a_preset_is_sorted_by_its_folder_and_name(name, kind):
    assert voices.role_of(name) == kind


def test_a_preset_that_is_mostly_hiss_is_not_an_instrument(tmp_path):
    from scripts import measure_voices

    t = np.arange(int(6 * FS)) / FS
    note = np.sign(np.sin(2 * np.pi * 262 * t)) * (t % 2.5 < 1)
    hiss = np.sin(2 * np.pi * 15000 * t) * (t % 2.5 < 1)
    for share, heard in ((0.1, True), (2.0, False)):
        x = 0.2 * (note + share * hiss)
        sf.write(tmp_path / "v.wav", np.stack([x, x], 1), FS)
        assert (measure_voices.heard(tmp_path / "v.wav", "lead") is not None) is heard


def test_the_shipped_table_can_play_every_genre():
    rows = voices.table()
    kinds = {name for name, _ in voices._FAMILIES}
    assert len(rows) > 500
    for name, v in rows.items():
        assert v["family"] in kinds and name.split("/")[0] in voices.PLUGINS, name
        assert v["family"] == voices.role_of(name), name
    for genre in GENRES:
        for role in voices.TONAL:
            asked, words = voices._asked(genre, role)
            fit = [v for v in rows.values() if v["family"] in asked and voices._fits(role, v)]
            assert len(fit) >= 3, (genre, role, asked)


def test_the_same_seed_chooses_the_same_and_parts_do_not_share_a_preset(studio):
    roles = ["bass", "chords", "pad", "lead"]
    one = voices.pick("house", roles, 5)
    assert one == voices.pick("house", roles, 5)
    assert len({v["name"] for v in one.values()}) == len(one)


def test_a_bright_part_gets_a_bright_preset_and_not_the_most_extreme_one(tmp_path, monkeypatch):
    for name in voices.table():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f"{name}.fst").touch()
    monkeypatch.setattr(voices, "folders", lambda: [tmp_path])
    for role in ("lead", "arp"):
        fit = [v for v in voices.table().values() if voices._fits(role, v)]
        for genre in ("dnb", "trance"):
            got = [voices.pick(genre, [role], seed)[role] for seed in range(5)]
            for one in got:
                like = sorted(v["bright"] for v in fit if v["family"] == one["family"])
                assert one["bright"] <= 1.4 * like[int(0.9 * len(like))], (genre, one["name"])
                assert one["bright"] >= 0.9 * like[len(like) // 2], (genre, one["name"])


def test_a_factory_preset_is_known_by_its_place_and_another_file_is_not(tmp_path):
    name = next(n for n in voices.table() if n.count("/") == 2)
    assert (
        voices.known(tmp_path / "Plugin presets" / "Generators" / f"{name}.fst")
        == (voices.table()[name])
    )
    assert voices.known(tmp_path / f"{name.rsplit('/', 1)[-1]}.fst") is None
