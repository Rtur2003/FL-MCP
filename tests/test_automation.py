"""Event automation and song mode in written projects."""

import struct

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
    for target in ("master:vol", "insert:7:stereo", "channel:5:res", "tempo"):
        assert flp.describe_automation_id(flp.automation_target(target)[0]) == target
    assert flp.describe_automation_id(0x70411F01) == "raw:0x70411f01"


def test_linear_lanes_are_written_as_steps_and_hold_keeps_the_points():
    lanes = flp.automation_lanes(
        [
            {"target": "insert:1:vol", "points": [[0, 0.0], [4, -60.0]]},
            {"target": "master:pan", "points": [[0, -1], [2, 1], [4, 0]], "curve": "hold"},
        ],
        ticks_per_unit=96,
        ppq=96,
    )
    fade = lanes[FADER_1]
    assert fade[0] == (0, 12800) and fade[-1] == (384, 53) and len(fade) == 33
    assert all(a[0] < b[0] and a[1] > b[1] for a, b in zip(fade, fade[1:], strict=False))
    assert lanes[0x70001FC1] == [(0, -6400), (192, 6400), (384, 0)]
    with pytest.raises(FlpError, match="curve"):
        flp.automation_lanes([{"target": "tempo", "points": [[0, 120]], "curve": "bezier"}], 96, 96)
    with pytest.raises(FlpError, match="needs points"):
        flp.automation_lanes([{"target": "tempo", "points": []}], 96, 96)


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
            "id": FADER_1,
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
        (0, REC_TEMPO, 120000),
        (0, FADER_1, 6400),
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
