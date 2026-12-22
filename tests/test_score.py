"""What a score may hold, and what happens to one that is wrong or odd."""

import copy
import json

import mido
import pytest

from fl_mcp import deliver, flp, server
from fl_mcp.music import reference
from fl_mcp.music import score as scores
from tests.test_workflows_v2 import _make_sf_template

BASE = {
    "tempo": 120,
    "time_unit": "beats",
    "tempo_map": [[4, 100]],
    "sections": [[0, "Intro"], [8, "Drop"]],
    "time_signatures": [[0, 4, 4]],
    "inserts": {"1": {"gain_db": -6, "sends": {"3": 0.5}}},
    "automation": [{"target": "insert:1:vol", "points": [[0, -6], [8, 0]]}],
    "channels": [
        {"id": "a", "name": "Keys", "sf2": "C:/x.sf2", "insert": 1, "events": [[0, 1, 60, 90]]}
    ],
}


def changed(value, *path):
    score = copy.deepcopy(BASE)
    place = score
    for step in path[:-1]:
        place = place[step]
    place[path[-1]] = value
    return score


@pytest.mark.parametrize(
    ("value", "path", "message"),
    [
        ("fast", ("tempo",), "tempo must be a number, got 'fast'"),
        (True, ("tempo",), "tempo must be a number"),
        ("bars", ("time_unit",), "time_unit must be 'seconds' or 'beats'"),
        (100, ("tempo_map",), r"tempo_map must be a list of \[time, bpm\]"),
        ([4], ("tempo_map", 0), r"tempo_map\[0\] must be \[time, bpm\]"),
        ([float("nan"), "A"], ("sections", 0), r"sections\[0\] time must be a number"),
        ([0, 4, 3], ("time_signatures", 0), "denominator must be 1, 2, 4, 8 or 16"),
        ([0, 4], ("time_signatures", 0), r"\[time, numerator, denominator\]"),
        ("Keys", ("channels", 0), r"channels\[0\] must be an object"),
        (200, ("channels", 0, "insert"), r"channels\[0\] \(Keys\)\.insert must be 0 to 126"),
        ("red", ("channels", 0, "color"), r'\[red, green, blue\] or "#rrggbb"'),
        ([0, 1], ("channels", 0, "events", 0), r"events\[0\] must be \[start, length, note, vel"),
        ([0, 1, 60.5, 90], ("channels", 0, "events", 0), "note must be a whole number, got 60.5"),
        ([0, 1, "60.5", 90], ("channels", 0, "events", 0), "note must be a whole number"),
        ([0, 1, 200, 90], ("channels", 0, "events", 0), "note must be 0 to 131, got 200"),
        ([0, 1, 60, 999], ("channels", 0, "events", 0), "velocity must be 0 to 128, got 999"),
        ([1e12, 1, 60, 90], ("channels", 0, "events", 0), r"events\[0\] start must be"),
        ([0, None], ("automation", 0, "points", 0), r"automation\[0\]\.points\[0\] value"),
        (7, ("inserts", "1", "sends"), "inserts.1.sends must be an object"),
        (2, ("inserts", "1", "sends", "3"), r"inserts\.1\.sends\.3 must be 0 to 1"),
        ([], ("hall",), "hall must be an object"),
    ],
)
def test_a_wrong_value_is_named_by_its_place(tmp_path, value, path, message):
    score = changed(value, *path)
    with pytest.raises(ValueError, match=message):
        scores.check(score)
    with pytest.raises(flp.FlpError, match=message):
        flp.build_from_score(_make_sf_template(tmp_path / "t.flp"), score, tmp_path / "o.flp")
    assert not (tmp_path / "o.flp").exists()


def test_the_reference_score_has_only_fields_that_are_read():
    assert scores.check(json.loads(server._example_score())) == []


def test_fields_nothing_reads_are_listed(tmp_path):
    score = changed(0.7, "channels", 0, "volume")
    score["bpm"] = 90
    built = flp.build_from_score(_make_sf_template(tmp_path / "t.flp"), score, tmp_path / "o.flp")
    assert built["ignored"] == ["bpm", "channels[0].volume"]
    path = tmp_path / "s.json"
    path.write_text(json.dumps(score), encoding="utf-8")
    assert reference.inspect_score(path)["ignored"] == ["bpm", "channels[0].volume"]


def test_channels_of_one_name_keep_their_own_notes(tmp_path):
    part = {"name": "Keys", "sf2": "C:/x.sf2"}
    score = {
        "time_unit": "beats",
        "channels": [
            {**part, "events": [[0, 1, 60, 90]]},
            {**part, "events": [[1, 1, 72, 90]], "color": "#ff8800"},
        ],
    }
    built = flp.build_from_score(_make_sf_template(tmp_path / "t.flp"), score, tmp_path / "o.flp")
    assert list(built["channels"]) == ["Keys", "Keys 2"]
    first, second = built["channels"].values()
    raw = b"".join(e.data for e in flp.Flp.open(built["file"]).events if e.id == flp.NOTES)
    notes = {(n[2], n[4]) for n in flp.NOTE.iter_unpack(raw)}
    assert {n for n in notes if n[0] in (first, second)} == {(first, 60), (second, 72)}
    with pytest.raises(ValueError, match="two channels have the id 'k'"):
        scores.channel_keys([{"id": "k"}, {"id": "k"}])
    assert scores.channel_keys([{"name": "k"}, {"id": "k"}, {}]) == ["k 1", "k", "ch2"]


def test_a_score_in_beats_is_delivered_in_its_own_tempo(tmp_path):
    score = {
        "tempo": 60,
        "time_unit": "beats",
        "tempo_map": [[16, 120]],
        "sections": [[0, "A"], [16, "B"], [48, "C"]],
        "channels": [{"id": "k", "events": [[0, 1, 60], [16, 2, 64, 90], [80, 1, 65, 90]]}],
    }
    out = deliver.package(score, tmp_path)
    assert (tmp_path / "chapters.txt").read_text(encoding="utf-8") == "00:00 A\n00:16 B\n00:32 C\n"
    mid = mido.MidiFile(out["midi"]["k"])
    at, notes, tempi = 0, [], []
    for msg in mid.tracks[0]:
        at += msg.time
        if msg.type == "note_on":
            notes.append((at / mid.ticks_per_beat, msg.note))
        if msg.type == "set_tempo":
            tempi.append((at / mid.ticks_per_beat, round(mido.tempo2bpm(msg.tempo))))
    assert notes == [(0, 60), (16, 64), (80, 65)]
    assert tempi == [(0, 60), (16, 120)]
