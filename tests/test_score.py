"""What a score may hold, and what happens to one that is wrong or odd."""

import copy
import json
import wave
from pathlib import Path

import mido
import pytest

from fl_mcp import deliver, flp, server
from fl_mcp.music import reference
from fl_mcp.music import score as scores
from tests.flpgen import template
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
        (501, ("channels", 0, "insert"), r"channels\[0\] \(Keys\)\.insert must be 0 to 500"),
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
        ([3], ("hall",), "hall must be an object"),
    ],
)
def test_a_wrong_value_is_named_by_its_place(tmp_path, value, path, message):
    score = changed(value, *path)
    with pytest.raises(ValueError, match=message):
        scores.check(score)
    with pytest.raises(flp.FlpError, match=message):
        flp.build_from_score(_make_sf_template(tmp_path / "t.flp"), score, tmp_path / "o.flp")
    assert not (tmp_path / "o.flp").exists()


@pytest.mark.parametrize(
    ("value", "path", "message"),
    [
        ("big", ("hall",), "hall must be an object"),
        ({"size": "x"}, ("hall",), "hall.size must be a number, got 'x'"),
        ({"decay_s": 1e9}, ("hall",), "hall.decay_s must be 0 to 100"),
        ({"insert": "x"}, ("hall",), "hall.insert must be a number"),
        ({"lo": 80, "hi": 60}, ("channels", 0), r"lo \(80\) is above its hi \(60\)"),
        ([[0, 4, "Am"], [4, 8]], ("chords",), r"chords\[1\]"),
        ("1.5", ("channels", 0, "sf2_release"), "sf2_release must be a whole number, got '1.5'"),
    ],
)
def test_the_hall_and_the_chords_are_checked_too(value, path, message):
    if isinstance(value, dict) and path[0] == "channels":
        value = {**BASE["channels"][0], **value}
    with pytest.raises(ValueError, match=message):
        scores.check(changed(value, *path))


def test_a_field_may_be_null_and_a_row_may_hold_a_note_of_its_own(tmp_path):
    """Clients fill every field they know: null is "not given", and a chord row with a fourth
    item, a colour with its opacity and "beat" for "beats" were read before."""
    score = changed([[0, 4, "Am7", "tonic"], [4, 8, "F"]], "chords")
    score["time_unit"] = "Beat"
    score["hall"] = {"size": None, "wet": None}
    channel = score["channels"][0]
    channel.update(lo=None, hi=None, pre_ms=None, min_ring=None, mode="pedal_keys", pan=None)
    channel["color"] = [255, 136, 0, 255]
    built = flp.build_from_score(_make_sf_template(tmp_path / "t.flp"), score, tmp_path / "o.flp")
    assert "ignored" not in built or built["ignored"] == []
    p = flp.Flp.open(built["file"])
    raw = b"".join(e.data for e in p.events if e.id == flp.NOTES)
    assert any(n[4] == 60 for n in flp.NOTE.iter_unpack(raw))
    assert scores.time_unit({"time_unit": "second"}) == scores.time_unit({}) == "seconds"


def test_channel_names_differ_in_more_than_their_capitals():
    """`channel:<name>` does not look at capitals, so "Pad" and "pad" were one channel there."""
    assert scores.channel_keys([{"name": "Pad"}, {"name": "pad"}]) == ["Pad", "pad 2"]


def test_ids_that_differ_in_capitals_are_two_channels():
    assert scores.channel_keys([{"id": "B"}, {"id": "b"}]) == ["B", "b"]
    both = {"Ab": 4, "aB": 5}
    assert flp.automation_target("channel:Ab:vol", both)[0] >> 16 == 4
    assert flp.automation_target("channel:aB:vol", both)[0] >> 16 == 5
    assert flp.automation_target("channel:ab:vol", {"Ab": 4})[0] >> 16 == 4
    with pytest.raises(flp.FlpError, match="unknown automation target 'channel:ab:vol'"):
        flp.automation_target("channel:ab:vol", both)


def test_silence_and_empty_parts_of_a_score_are_read(tmp_path):
    score = changed(float("-inf"), "channels", 0, "level_db")
    score["channels"][0].update(lo=60.5, sf2_release=250.5)
    score["hall"] = False
    score["inserts"] = {"1": {"gain_db": "-inf"}, "2": None}
    assert scores.check(score) == []
    built = flp.build_from_score(_make_sf_template(tmp_path / "t.flp"), score, tmp_path / "o.flp")
    assert Path(built["file"]).is_file()
    for bad in (float("inf"), float("nan"), 25):
        with pytest.raises(ValueError, match=r"level_db must be"):
            scores.check(changed(bad, "channels", 0, "level_db"))


@pytest.mark.parametrize("version", ["24.2.99.4720", "25.2.5.5319"])
def test_the_mixer_grows_to_the_inserts_a_score_plays_into(tmp_path, version):
    """FL 25 saves 16 inserts and its "Current" track, where a channel is heard only through its
    sends. Channel 17 of a score went there, and the ones after it to inserts the file had not."""
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(bytes(16000))
    tpl = tmp_path / "t.flp"
    tpl.write_bytes(template(sampler=True, version=version, inserts=17))
    before = flp.Flp.open(tpl)
    assert before.last_insert() == 16
    part = {"kind": "wav", "wav": str(wav), "events": [[0, 1, 60, 90]]}
    score = {
        "time_unit": "beats",
        "channels": [{**part, "name": f"P{n + 1}"} for n in range(19)],
        "audio": [{"wav": str(wav), "insert": 24}],
        "inserts": {"17": {"eq": [{"hz": 80, "db": -3}], "sends": {"24": 0.5}}, "22": {"pan": 0}},
        "hall": {"insert": 23, "decay_s": 2},
        "automation": [{"target": "insert:19:vol", "points": [[0, -6], [1, 0]]}],
    }
    flp.build_from_score(tpl, score, tmp_path / "o.flp")
    made = flp.Flp.open(tmp_path / "o.flp")
    assert made.last_insert() == max(made.inserts_in_use()) == 24
    assert made.first(flp.MIXER_BLOCKS).data == b"\x1a\0", "24, the master and the current track"
    names = {n: flp._text(e.data) for n, e in made.insert_names().items()}
    assert names == {n: f"P{n}" for n in range(1, 20)}

    def blocks(project):
        out = []
        for e in project.events[project.events.index(project.first(flp.MIXER_BLOCKS)) + 1 :]:
            if e.id == 42:
                out.append([])
            out[-1].append((e.id, e.data))
            if e.id == flp.INSERT_OUTPUT and len(out) == project.last_insert() + 2:
                return out

    was, now = blocks(before), blocks(made)
    assert now[-1] == was[-1], "the current track stays the last one"
    assert now[20] == was[5], "a new insert looks like the empty ones FL saved"
    routes = [dict(now[n]).get(flp.INSERT_ROUTES) for n in (17, 18, 25)]
    none = b"\0" if version.startswith("25") else None
    assert routes == [b"\x01" + bytes(23) + b"\x01", b"\x01", none]

    score["automation"][0]["target"] = "insert:25:vol"
    with pytest.raises(flp.FlpError, match=r"insert 25 is not in the project \(0\.\.24\)"):
        flp.build_from_score(tpl, score, tmp_path / "o.flp")


def test_a_score_takes_the_inserts_fl_has(tmp_path):
    """FL 25 has 500 inserts; 126 was the last one of older versions."""
    score = changed(300, "channels", 0, "insert")
    assert scores.check(score) == []
    with pytest.raises(flp.FlpError, match="insert must be 0-125"):
        tpl = _make_sf_template(tmp_path / "t.flp")
        score["automation"][0]["target"] = "insert:300:vol"
        flp.build_from_score(tpl, score, tmp_path / "o.flp")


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


def _heard(path):
    """The notes of a MIDI file, by track name: start in beats, start in seconds and pitch."""
    mid, found = mido.MidiFile(path, charset="utf-8"), {}
    changes = [(0, 500_000)]
    at = 0
    for msg in mid.tracks[0]:
        at += msg.time
        if msg.type == "set_tempo":
            changes.append((at, msg.tempo))
    for track in mid.tracks:
        at, notes = 0, []
        for msg in track:
            at += msg.time
            if msg.type == "note_on":
                steps = [*changes, (at, 0)]
                spans = zip(steps, steps[1:], strict=False)
                heard = sum(max(0, min(b, at) - a) * t for (a, t), (b, _) in spans) / 480e6
                notes.append((at / 480, round(heard, 3), msg.note, msg.channel))
        found[track.name] = notes
    return found


def test_a_score_in_seconds_is_delivered_on_the_beats_of_its_tempo(tmp_path):
    """At 60 BPM second 3 is beat 4; from second 4 on, at 120 BPM, a second holds two beats."""
    score = {
        "tempo": 60,
        "tempo_map": [[4, 120]],
        "channels": [
            {"id": "Davul ş", "events": [[0, 1, 60, 90], [3, 1, 60, 90], [6, 1, 60, 90]]},
            {"id": "b", "events": [[0.5, 1, 60, 90]]},
        ],
    }
    out = deliver.package(score, tmp_path)
    alone, every = _heard(out["midi"]["Davul ş"]), _heard(out["midi"]["FULL_SUITE"])
    assert alone[""] == [(0.0, 0.0, 60, 0), (3.0, 3.0, 60, 0), (8.0, 6.0, 60, 0)]
    assert every == {"": [], "Davul ş": alone[""], "b": [(0.5, 0.5, 60, 1)]}
    lengths = [m.time for m in mido.MidiFile(out["midi"]["b"]).tracks[0] if m.type == "note_off"]
    assert lengths == [480], "the same note of another channel does not cut it"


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
