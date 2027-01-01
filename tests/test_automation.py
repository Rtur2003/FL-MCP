"""Event automation and song mode in written projects."""

import struct
import time

import pytest

from fl_mcp import flp
from fl_mcp.flp import AUTOMATION_DATA, REC_TEMPO, Flp, FlpError
from tests.flpgen import template
from tests.test_workflows_v3 import _make_sf_template

FADER_1 = 0x70401FC0


def test_targets_resolve_to_rec_ids_and_raw_units():
    rid, raw = flp.automation_target("insert:1:vol")
    assert rid == FADER_1 and (raw(0.0), raw(-6.0), raw(-200)) == (12800, 9575, 0)
    rid, raw = flp.automation_target("master:pan")
    assert rid == 0x70001FC1 and (raw(-1), raw(0), raw(2)) == (-6400, 0, 6400)
    rid, raw = flp.automation_target("channel:Lead:cutoff", {"lead": 3})
    assert rid == 0x00030002 and (raw(0), raw(0.5), raw(1)) == (0, 128, 256)
    rid, raw = flp.automation_target("channel:2:pan")
    assert rid == 0x00020001 and (raw(-1), raw(0), raw(1)) == (0, 6400, 12800)
    assert flp.automation_target("tempo")[0] == REC_TEMPO
    assert flp.automation_target("raw:0x70401FD0")[0] == 0x70401FD0
    for bad in ("insert:1:width", "channel:Nope:vol", "send:1", "insert:x:vol", ""):
        with pytest.raises(FlpError, match="unknown automation target"):
            flp.automation_target(bad, {"lead": 3})
    for target in (
        "master:vol",
        "insert:7:stereo",
        "channel:5:res",
        "tempo",
        "insert:2:slot:9:mix",
        "insert:2:slot:3:param:12",
        "channel:4:param:7",
    ):
        assert flp.describe_automation_id(flp.automation_target(target)[0]) == target
    assert flp.describe_automation_id(0x70411F02) == "raw:0x70411f02"


def test_effect_settings_take_their_own_units():
    asked = []

    def slot_of(insert, effect):
        asked.append((insert, effect))
        return 2

    def raws(target, *values):
        rid, raw = flp.automation_target(target, None, slot_of)
        return rid & 0xFFFF, *(raw(v) for v in values)

    # raw values that FL Studio 2025 renders as the setting named (hidden renders, Dec 2026)
    assert raws("insert:3:eq:1:db", -18, 0, 12) == (0x8000, -1800, 0, 1200)
    assert raws("insert:3:eq:2:hz", 20, 632.4555, 20000) == (0x8008, 0, 32768, 65536)
    assert raws("insert:3:eq:7:octaves", 0.1, 5) == (0x8014, 0, 65536)
    assert raws("insert:3:comp:threshold_db", -30) == (0x8000, -300)
    assert raws("insert:3:comp:ratio", 4) == (0x8001, 40)
    assert raws("insert:3:reverb:wet", 100) == (0x800C, 128)
    assert raws("insert:3:reverb:decay_s", 2.5) == (0x8005, 25)
    assert raws("master:limiter:gain_db", 0, 9.31, 18) == (0x8000, 1000, 1500, 1996)
    assert raws("master:limiter:ceiling_db", 0, -8.73) == (0x8002, 1000, 500)
    assert asked[0] == (3, "Fruity Parametric EQ 2") and asked[-1] == (0, "Fruity Limiter")
    rid, _ = flp.automation_target("insert:3:eq:1:db", None, slot_of)
    assert rid >> 16 == 0x7000 + 3 * 0x40 + 2
    with pytest.raises(FlpError, match="eq hz must be a number from 20 to 20000"):
        raws("insert:3:eq:1:hz", 5)
    for bad in ("insert:3:eq:8:hz", "insert:3:eq:hz", "insert:3:comp:knee", "insert:3:flanger:mix"):
        with pytest.raises(FlpError, match="unknown automation target"):
            flp.automation_target(bad, None, slot_of)


def test_a_frequency_sweep_is_even_in_octaves():
    spec = [{"target": "insert:1:eq:1:hz", "points": [[0, 200], [4, 3200]]}]
    ((_, lane),) = flp.automation_lanes(spec, lambda b: b * 96, 96, None, lambda *_: 0).items()
    values = dict(lane)
    assert values[192] == flp.automation_target("insert:1:eq:1:hz", None, lambda *_: 0)[1](800)
    steps = {round(b[1] - a[1], -1) for a, b in zip(lane, lane[1:], strict=False)}
    assert len(steps) == 1


def test_a_score_automates_the_eq_it_puts_on_an_insert(tmp_path):
    score = {
        "tempo": 120,
        "channels": [
            {
                "name": "Lead",
                "kind": "sf2",
                "sf2": "C:/a.sf2",
                "insert": 1,
                "events": [[0, 4, 60, 90]],
            }
        ],
        "inserts": {"1": {"eq": [{"hz": 9000, "type": "low_pass", "slope": 24}]}},
        "automation": [{"target": "insert:1:eq:1:hz", "points": [[0, 300], [4, 9000]]}],
    }
    base, built = _make_sf_template(tmp_path / "t.flp"), tmp_path / "o.flp"
    flp.build_from_score(base, score, built)
    (row,) = Flp.open(built).automation()
    assert row["target"] == "insert:1:slot:0:param:7" and row["points"] > 20
    score["automation"][0]["target"] = "insert:1:comp:ratio"
    with pytest.raises(FlpError, match="insert 1 has no Fruity Compressor to automate"):
        flp.build_from_score(base, score, built)


def test_linear_lanes_are_written_as_steps_and_hold_keeps_the_points():
    lanes = flp.automation_lanes(
        [
            {"target": "insert:1:vol", "points": [[0, 0.0], [4, -60.0]]},
            {"target": "master:pan", "points": [[0, -1], [2, 1], [4, 0]], "curve": "hold"},
        ],
        to_tick=lambda beat: beat * 96,
        ppq=96,
    )
    fade = lanes[FADER_1]
    assert fade[0] == (0, 12800) and fade[-1] == (384, 53) and len(fade) == 33
    assert all(a[0] < b[0] and a[1] > b[1] for a, b in zip(fade, fade[1:], strict=False))
    assert lanes[0x70001FC1] == [(0, -6400), (192, 6400), (384, 0)]
    with pytest.raises(FlpError, match="curve"):
        flp.automation_lanes(
            [{"target": "tempo", "points": [[0, 120]], "curve": "bezier"}], float, 96
        )
    with pytest.raises(FlpError, match="needs points"):
        flp.automation_lanes([{"target": "tempo", "points": []}], float, 96)


def test_automation_gets_its_own_pattern_a_clip_and_song_mode():
    p = Flp.parse(template(clips=2))
    assert p.song_mode is False and p.automation() == []
    out = p.set_automation({FADER_1: [(0, 12800), (384, 0)]})
    assert out == {"pattern": 2, "events": 2, "lanes": 1, "track": 2}

    again = Flp.parse(p.dumps())
    assert again.song_mode is True
    assert again.patterns()[2] == {"name": "Automation", "notes": 0}
    assert {"position": 0, "pattern": 2, "length": 768, "track": 2} in again.playlist_items()
    assert again.automation() == [
        {
            "pattern": 2,
            "target": "insert:1:vol",
            "id": FADER_1 - (0x5000 << 16),  # as a project of FL 20 counts them
            "points": 2,
            "ticks": [0, 384],
            "range": [0, 12800],
        }
    ]

    out = again.set_automation({FADER_1: [(0, 6400)], REC_TEMPO: [(0, 120000), (384, 90000)]})
    assert out == {"pattern": 2, "events": 3, "lanes": 2, "track": 2}
    assert len([it for it in again.playlist_items() if it.get("pattern") == 2]) == 1
    blob = next(e for e in again.events if e.id == AUTOMATION_DATA).data
    assert [struct.unpack_from("<IIi", blob, k) for k in range(0, 36, 12)] == [
        (0, FADER_1 - (0x5000 << 16), 6400),
        (0, REC_TEMPO, 120000),
        (384, REC_TEMPO, 90000),
    ]
    with pytest.raises(FlpError, match="at least one point"):
        again.set_automation({})
    with pytest.raises(FlpError, match="ticks >= 0"):
        again.set_automation({1: [(-1, 0)]})


def test_writing_playlist_clips_switches_the_project_to_song_mode():
    p = Flp.parse(template())
    p.set_playlist([(0, 1, 384, 1)], "replace")
    ids = [e.id for e in p.events]
    assert p.song_mode and ids.index(flp.SONG_MODE) == ids.index(flp.TEMPO) + 1
    p.set_song_mode(False)
    assert Flp.parse(p.dumps()).song_mode is False


def test_merge_keeps_existing_clips_at_their_positions():
    p = Flp.parse(template(clips=2))
    p.set_playlist([(0, 1, 96, 4)], "merge")
    assert Flp.parse(p.dumps()).playlist_items() == [
        {"position": 0, "pattern": 1, "length": 384, "track": 1},
        {"position": 0, "pattern": 1, "length": 96, "track": 4},
        {"position": 384, "pattern": 1, "length": 384, "track": 1},
    ]


def test_a_score_can_carry_automation(tmp_path):
    tpl = _make_sf_template(tmp_path / "tpl.flp")
    score = {
        "tempo": 120.0,
        "time_unit": "beats",
        "tempo_map": [[0, 120.0], [8, 100.0]],
        "channels": [
            {
                "id": "piano",
                "name": "Piano",
                "sf2": r"C:\sf\p.sf2",
                "insert": 1,
                "events": [[0.0, 4.0, 60, 90]],
            }
        ],
        "automation": [
            {"target": "channel:piano:vol", "points": [[0, 1.0], [4, 0.25]]},
            {"target": "insert:1:pan", "points": [[0, -0.5], [4, 0.5]], "curve": "hold"},
        ],
    }
    res = flp.build_from_score(tpl, score, tmp_path / "out.flp")
    assert res["automation"]["lanes"] == 3
    built = Flp.open(res["file"])
    assert built.song_mode
    rows = {row["target"]: row for row in built.automation()}
    piano = res["channels"]["piano"]
    assert set(rows) == {"tempo", f"channel:{piano}:vol", "insert:1:pan"}
    assert rows[f"channel:{piano}:vol"]["range"] == [3200, 12800]
    assert rows["insert:1:pan"]["points"] == 2
    assert built.summary()["automation"] == built.automation()


def test_fader_positions_follow_the_measured_volume_curve():
    raw = [round(12800 * flp.fader_position(db)) for db in (3, 0, -6, -12, -24, -200)]
    assert raw == [14500, 12800, 9575, 6705, 2611, 0]


def test_note_velocity_follows_the_fader_curve():
    # Measured on FL Studio 2025 renders of one sample at eight velocities.
    measured = {127: 6.03, 112: 2.71, 100: 0.0, 80: -4.72, 64: -8.78, 48: -13.31, 32: -18.76}
    for velocity, db in measured.items():
        assert flp.velocity_gain_db(velocity) == pytest.approx(db, abs=0.03)
        assert flp.velocity_for_db(db) == velocity
    assert flp.velocity_for_db(12.0) == 127 and flp.velocity_for_db(-200.0) == 1


# ---- scores: where the times of a score land


def built(tmp_path, **score):
    """(what build_from_score answers, the project, every note as (beat, length, pitch))."""
    tpl = _make_sf_template(tmp_path / "tpl.flp")
    part = {"id": "k", "name": "Keys", "sf2": r"C:\sf\p.sf2", "insert": 1}
    score = {"tempo": 120, **score, "channels": [{**part, **score.pop("part", {})}]}
    res = flp.build_from_score(tpl, score, tmp_path / "out.flp")
    p = Flp.open(res["file"])
    at = {c["pattern"]: c["position"] for c in p.playlist_items() if "pattern" in c}
    notes = []
    for iid, blk in p._pattern_blocks().items():
        for s, e in blk["notes"]:
            for ev in p.events[s:e]:
                for off in range(0, len(ev.data) if ev.id == flp.NOTES else 0, flp.NOTE.size):
                    pos, _, _, length, key, *_ = flp.NOTE.unpack_from(ev.data, off)
                    if iid in at:
                        beat = (at[iid] + pos) / p.ppq
                        notes.append((round(beat, 2), round(length / p.ppq, 2), key))
    return res, p, sorted(notes)


def marks(p):
    return [(m["name"], round(m["position"] / p.ppq, 2)) for m in p.markers()]


def test_seconds_follow_the_tempo_map(tmp_path):
    """20 beats in the first ten seconds, then one a second."""
    _, p, notes = built(
        tmp_path,
        tempo_map=[[10, 60]],
        sections=[[0, "A"], [12, "B"]],
        time_signatures=[[14, 3, 4]],
        automation=[
            {"target": "insert:1:pan", "points": [[0, 0], [12, 1], [16, 0]], "curve": "hold"}
        ],
        part={"events": [[1, 1, 60, 90], [9, 2, 62, 90], [15, 0.5, 64, 90]]},
    )
    assert notes == [(2, 2, 60), (18, 3, 62), (25, 0.5, 64)]
    assert marks(p) == [("A", 0), ("B", 22), ("3/4", 24), ("end", 25.5)]
    lanes = {row["target"]: row for row in p.automation()}
    assert lanes["tempo"]["ticks"] == [0, 20 * p.ppq] and lanes["tempo"]["range"] == [60000, 120000]
    pan = lanes["insert:1:pan"]  # what comes after the end does not change its last tick
    assert (pan["points"], pan["ticks"][1]) == (2, 22 * p.ppq)


def test_seconds_follow_a_tempo_ramp(tmp_path):
    """From 60 to 120 BPM in ten seconds: the mean is 60 / ln 2 = 86.6 BPM, so 14.43 beats."""
    ramp = {"target": "tempo", "points": [[0, 60], [10, 120]]}
    events = [[10, 1, 60, 90], [12, 1, 62, 90]]
    _, _, notes = built(tmp_path, tempo=60, automation=[ramp], part={"events": events})
    assert [n[0] for n in notes] == pytest.approx([14.43, 18.43], abs=0.15)


def test_a_long_tempo_ramp_does_not_slow_the_build_down():
    """Every note once walked the whole map: minutes for a long song."""
    tempo = [(k * 12, 60.0 + k / 500) for k in range(20_000)]
    tick = flp._ticks(tempo, 96)
    for at in (0.0, 0.001, 77.7, 1234.5, 5000.0):
        assert flp._seconds_at(tempo, tick(at), 96) == pytest.approx(at, abs=1e-6)
    assert tick(flp._seconds_at(tempo, 12 * 777, 96)) == pytest.approx(12 * 777)
    began = time.perf_counter()
    for k in range(20_000):
        tick(k / 4)
    assert time.perf_counter() - began < 5


def test_tempo_automation_replaces_the_map_only_where_it_plays(tmp_path):
    """8 beats at 120, 4 at 60 (the map), then 100 (automation) from second 8, 50 from 14."""
    held = {"target": "tempo", "points": [[8, 100]], "curve": "hold"}
    _, p, notes = built(
        tmp_path,
        tempo_map=[[4, 60], [14, 50]],
        automation=[held],
        part={"events": [[6, 1, 60, 90], [11, 1, 60, 90], [20, 1, 60, 90]]},
    )
    assert [n[0] for n in notes] == [10, 17, 27]
    tempo = next(row for row in p.automation() if row["target"] == "tempo")
    assert (tempo["points"], tempo["range"]) == (4, [50000, 120000])


def test_a_score_with_a_tempo_fl_cannot_have_is_refused(tmp_path):
    for bad in ({"tempo": 0}, {"tempo_map": [[0, 900]]}, {"tempo_map": [[-1, 90]]}):
        with pytest.raises(FlpError, match="10"):
            built(tmp_path, **bad, part={"events": [[0, 1, 60, 90]]})


def test_a_score_keeps_its_notes_unless_the_solver_is_asked_for(tmp_path):
    events = [[k / 4, 0.2, 60, 90] for k in range(4)] + [[2, 1, 71, 90], [2, 1, 72, 90]]
    res, _, notes = built(tmp_path, part={"events": events})
    assert notes == sorted((t * 2, round(d * 2, 2), p) for t, d, p, _ in events)
    assert "changed" not in res["harmony_audit"]
    res, _, solved = built(tmp_path, resolve_harmony=True, part={"events": events})
    change = res["harmony_audit"]["changed"]["k"]
    assert len(solved) == len(notes) - change["joined"] < len(notes)
    assert change["moved"] == len(change["first"]) >= 1 and change["resized"] >= 1


def test_notes_before_the_first_section_are_kept(tmp_path):
    _, p, notes = built(
        tmp_path,
        time_unit="beats",
        sections=[[4, "Drop"]],
        part={"events": [[0, 1, 60, 90], [2, 1, 60, 90], [5, 1, 60, 90]]},
    )
    assert [n[0] for n in notes] == [0, 2, 5]
    assert marks(p) == [("Main", 0), ("Drop", 4), ("end", 6)]


def test_a_section_called_end_stays_where_it_starts(tmp_path):
    _, p, _ = built(
        tmp_path,
        time_unit="beats",
        sections=[[0, "Intro"], [2, "End"]],
        part={"events": [[0, 1, 60, 90], [3, 1, 60, 90]]},
    )
    assert marks(p) == [("Intro", 0), ("End", 2), ("end", 4)]
