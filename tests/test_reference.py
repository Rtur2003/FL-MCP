"""Reference scores: MIDI import, the detail report and the shipped example."""

import json
from importlib import resources

import mido
import pytest
from mcp import Client

from fl_mcp import flp, produce, server
from fl_mcp.music import reference
from tests.test_workflows_v3 import _make_sf_template


def write_midi(path):
    mid = mido.MidiFile(ticks_per_beat=480)
    lead = mido.MidiTrack()
    lead.append(mido.MetaMessage("track_name", name="Lead", time=0))
    lead.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(100), time=0))
    lead.append(mido.MetaMessage("time_signature", numerator=3, denominator=4, time=0))
    lead.append(mido.Message("program_change", channel=0, program=80, time=0))
    lead.append(mido.Message("note_on", channel=0, note=72, velocity=90, time=0))
    lead.append(mido.Message("note_off", channel=0, note=72, velocity=0, time=240))
    lead.append(mido.Message("note_on", channel=0, note=74, velocity=60, time=250))
    lead.append(mido.Message("note_on", channel=0, note=74, velocity=0, time=470))
    lead.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(80), time=0))
    drums = mido.MidiTrack()
    drums.append(mido.Message("note_on", channel=9, note=36, velocity=110, time=0))
    drums.append(mido.Message("note_off", channel=9, note=36, velocity=0, time=120))
    mid.tracks += [lead, drums]
    mid.save(str(path))


def test_a_note_that_is_never_let_go_sounds_to_the_end_of_its_track(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    track.append(mido.Message("note_on", note=60, velocity=90, time=480))
    track.append(mido.MetaMessage("end_of_track", time=960))
    mid.tracks.append(track)
    mid.save(tmp_path / "held.mid")
    score = reference.score_from_midi(tmp_path / "held.mid")
    assert score["channels"][0]["events"] == [[1, 2, 60, 90]]


def test_a_midi_file_becomes_a_score_in_beats(tmp_path):
    write_midi(tmp_path / "song.mid")
    score = reference.score_from_midi(tmp_path / "song.mid")
    assert score["tempo"] == 100.0 and score["time_unit"] == "beats"
    assert score["tempo_map"] == [[0.0, 100.0], [2.0, 80.0]]
    assert score["time_signatures"] == [[0.0, 3, 4]]
    lead, drums = score["channels"]
    assert (lead["id"], lead["name"], lead["program"], lead["drums"]) == ("t1c1", "Lead", 80, False)
    assert lead["events"] == [[0.0, 0.5, 72, 90], [1.0208, 0.9792, 74, 60]]
    assert (drums["name"], drums["drums"]) == ("Track 2", True)
    assert drums["events"] == [[0.0, 0.25, 36, 110]]


def test_a_damaged_midi_file_is_named_as_such(tmp_path):
    whole, broken = tmp_path / "song.mid", tmp_path / "broken.mid"
    write_midi(whole)
    raw = whole.read_bytes()
    for data, why in (
        (raw[:60], "ends too early"),
        (b"", "ends too early"),
        (b"RIFF" + raw, "MThd not found"),
        (raw[:12] + b"\xe7\x28" + raw[14:], "film frames"),
    ):
        broken.write_bytes(data)
        with pytest.raises(ValueError, match=f"broken.mid .*{why}"):
            reference.score_from_midi(broken)
    with pytest.raises(ValueError, match="no such file"):
        reference.score_from_midi(tmp_path / "gone.mid")


def test_a_midi_track_name_in_utf8_and_a_tempo_of_zero(tmp_path):
    mid = mido.MidiFile(charset="utf-8")
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("track_name", name="Şarkı"))
    track.append(mido.MetaMessage("set_tempo", tempo=0))
    track.append(mido.Message("note_on", note=60, velocity=90))
    track.append(mido.Message("note_off", note=60, time=480))
    mid.tracks.append(track)
    mid.save(tmp_path / "s.mid")
    score = reference.score_from_midi(tmp_path / "s.mid")
    assert score["channels"][0]["name"] == "Şarkı" and score["tempo"] == 120.0
    assert reference._track_name("Caf\xe9") == "Café"


def test_the_report_names_what_is_still_schematic():
    flat = {
        "tempo": 120.0,
        "time_unit": "beats",
        "channels": [
            {"name": "Keys", "events": [[b * 0.5, 0.5, 60 + b % 3, 100] for b in range(128)]},
            {"name": "Bass", "events": [[b * 4.0, 4.0, 36, 100] for b in range(16)]},
        ],
    }
    report = reference.describe_score(flat)
    keys = report["parts"][0]
    assert report["bars"] == 16 and keys["notes"] == 128 and keys["range"] == [60, 62]
    assert keys["velocity"] == [100, 100, 100] and keys["velocity_spread"] == 0.0
    assert keys["off_grid"] == 0.0 and keys["polyphony"] == 1 and keys["bars"] == 16
    text = " | ".join(report["detail"])
    for expected in (
        "Keys: velocity is flat",
        "1/16 grid",
        "one section",
        "no automation",
        "mixer",
    ):
        assert expected in text
    assert "Bass: velocity is flat" in text

    seconds = {"tempo": 60.0, "channels": [{"name": "A", "events": [[4.0, 2.0, 60, 80]]}]}
    assert reference.describe_score(seconds)["bars"] == 2


def test_the_shipped_example_is_detailed_and_builds(tmp_path):
    text = resources.files("fl_mcp").joinpath("data/examples/lofi_detailed.json").read_text("utf-8")
    score = json.loads(text)
    report = reference.describe_score(score)
    assert report["detail"] == [] and report["bars"] == 16
    assert report["sections"] == ["Intro", "Verse", "Lift", "Outro"]
    assert {p["name"]: p["polyphony"] for p in report["parts"]}["Sub Bass"] == 1
    assert all(p["velocity_spread"] >= 4 for p in report["parts"])

    for ch in score["channels"]:  # the test template has a SoundFont channel and no Sampler
        ch.pop("wav", None)
        ch.update(kind="sf2", sf2=r"C:\sf\gm.sf2")
    res = flp.build_from_score(_make_sf_template(tmp_path / "tpl.flp"), score, tmp_path / "x.flp")
    built = flp.Flp.open(res["file"])
    assert res["sections"] == 4 and res["automation"]["lanes"] == 6 and built.song_mode
    targets = {row["target"] for row in built.automation()}
    assert {"tempo", "master:vol", "insert:1:vol", "insert:6:pan"} <= targets


def test_inspect_reads_midi_and_score_files(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    write_midi(tmp_path / "song.mid")
    report = produce.inspect_flp(str(tmp_path / "song.mid"))
    saved = json.loads(open(report["score"], encoding="utf-8").read())
    assert saved["channels"][0]["name"] == "Lead" and report["parts"][0]["notes"] == 2
    again = produce.inspect_flp(report["score"])
    assert again["parts"] == report["parts"] and "score" not in again
    with pytest.raises(ValueError, match="no such score or MIDI file"):
        produce.inspect_flp(str(tmp_path / "missing.mid"))


@pytest.mark.anyio
async def test_the_example_score_is_a_resource():
    async with Client(server.mcp) as client:
        read = await client.read_resource("fl://example/score")
    assert json.loads(read.contents[0].text)["title"] == "Graphite Hours"


def test_the_sustain_pedal_makes_notes_longer(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=100)
    track = mido.MidiTrack()

    def add(kind, time, channel=0, **values):
        track.append(mido.Message(kind, time=time, channel=channel, **values))

    add("control_change", 0, control=64, value=127)
    add("note_on", 0, note=60, velocity=90)
    add("note_on", 0, channel=9, note=36, velocity=90)
    add("note_off", 50, note=60)
    add("note_off", 0, channel=9, note=36)
    add("note_on", 50, note=60, velocity=80)  # struck again: the first ends here
    add("note_off", 50, note=60)
    add("control_change", 150, control=64, value=0)
    add("note_on", 0, note=64, velocity=70)
    add("note_off", 50, note=64)
    mid.tracks.append(track)
    mid.save(tmp_path / "pedal.mid")
    keys, drums = reference.score_from_midi(tmp_path / "pedal.mid")["channels"]
    assert keys["events"] == [[0.0, 1.0, 60, 90], [1.0, 2.0, 60, 80], [3.0, 0.5, 64, 70]]
    assert drums["events"] == [[0.0, 0.5, 36, 90]]
