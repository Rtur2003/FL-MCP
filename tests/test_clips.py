"""Clips and automation points in a project file: what an edit changes and what it leaves."""

import struct
import wave

import pytest

from fl_mcp import clips, flp
from fl_mcp.flp import PL_BASE, Event, Flp, FlpError
from tests.flpgen import template, txt

BEAT = 96
VOL_1 = 0x7040 << 16 | 0x1FC0  # the volume of insert 1


def record(number, start, item, length, track, part=None, *, muted=False, group=0):
    """A clip as FL 25 writes it, times in beats; `part` is packed as the kind needs it."""
    out = bytearray(
        flp._clip_record(80, round(start * BEAT), item, round(length * BEAT), track, number)
    )
    if part is not None:
        out[24:32] = part
    struct.pack_into("<H", out, 14, group)
    struct.pack_into("<H", out, 18, 0x40 | (0x2000 if muted else 0))
    return bytes(out)


def points(*rows):
    """Event 234 with (beats since the last point, value, tension, mode)."""
    body = b"".join(struct.pack("<ddfI", *row) for row in rows)
    return clips._POINTS_HEAD + struct.pack("<I", len(rows)) + body + clips._POINTS_TAIL


def project(tmp_path=None, *, version="25.2.5.5319", reach=(0, 12800), extra=()):
    """Channels 0-2 plugins, 3 a Sampler, 4 an automation clip on insert 1, 5 an audio clip."""
    p = Flp.parse(template(version=version, sampler=True, clips=0, inserts=4))
    sample = "C:/none.wav"
    if tmp_path is not None:
        sample = str(tmp_path / "four.wav")
        with wave.open(sample, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(bytes(2 * 8000 * 4))
    ramp = points((0.0, 0.0, 0.0, 0), (8.0, 0.8, 0.25, 0x01000000), (8.0, 0.4, 0.0, 0x02000001))
    at = next(k for k, e in enumerate(p.events) if e.id == flp.NEW_ARR)
    p.events[at:at] = [
        Event(flp.NEW_CHAN, struct.pack("<H", 4)),
        Event(flp.CHAN_TYPE, b"\x05"),
        Event(flp.CHAN_NAME, txt("Ramp")),
        Event(flp.CHAN_LEVELS, struct.pack("<ii", *reach) + bytes(16)),
        Event(clips.POINTS, ramp),
        Event(flp.NEW_CHAN, struct.pack("<H", 5)),
        Event(flp.CHAN_TYPE, b"\x04"),
        Event(flp.CHAN_NAME, txt("Vocal")),
        Event(flp.SAMPLE_PATH, txt(sample)),
    ]
    first = next(k for k, e in enumerate(p.events) if e.id == flp.NEW_CHAN)
    p.events.insert(first, Event(clips.LINK, struct.pack("<HHIIII", 0, 4, 0, VOL_1, 8, 0x1D5)))
    playlist = next(e for e in p.events if e.id == flp.PLAYLIST)
    playlist.data = b"".join(
        [
            record(3, 8, PL_BASE + 1, 4, 1, struct.pack("<ii", 96, 480), group=7),
            record(1, 0, PL_BASE + 1, 4, 1),
            record(2, 0, 4, 16, 2),
            record(6, 4, 5, 4, 3, struct.pack("<ff", 500.0, 2500.0), muted=True),
            record(7, 20, 5, 8, 3),
            *extra,
        ]
    )
    playlist.raw = None
    p.header = p.header[:10] + struct.pack("<H", 6) + p.header[12:]
    return p.dumps()


def run(raw, *ops):
    p = Flp.parse(raw)
    report = clips.edit(p, list(ops))
    out = p.dumps()
    clips.untouched(raw, out)
    assert clips.state(Flp.parse(out)) == clips.state(p)
    return Flp.parse(out), report


def row(p, number):
    return next(r for r in clips.clips(p) if r["number"] == number)


def raw_records(p):
    data = next(e for e in p.events if e.id == flp.PLAYLIST).data
    return {clips.number(data[k : k + 80]): data[k : k + 80] for k in range(0, len(data), 80)}


def curve(p, channel=4):
    return next(a for a in clips.automation_clips(p) if a["channel"] == channel)


# ---- reading


def test_clips_are_listed_in_song_order_with_their_part_and_mute():
    rows = clips.clips(Flp.parse(project()))
    assert [r["number"] for r in rows] == [1, 2, 6, 3, 7]
    assert rows[0] == {
        "number": 1, "track": 1, "start": 0, "length": 4, "kind": "pattern", "item": 1,
        "muted": False, "from": None,
    }  # fmt: skip
    assert (rows[1]["kind"], rows[1]["item"], rows[1]["length"]) == ("automation", 4, 16)
    assert (rows[2]["kind"], rows[2]["muted"], rows[2]["from"]) == ("audio", True, 0.5)
    assert rows[3]["from"] == 1  # beats into the pattern


def test_automation_reads_in_the_unit_of_its_target():
    ramp = curve(Flp.parse(project()))
    assert ramp["targets"] == ["insert:1:vol"] and ramp["unit"] == "dB"
    assert ramp["points"] == [
        [0, -120, 0, "single"],
        [8, 0, 0.25, "single"],
        [16, pytest.approx(-12.7, abs=0.01), 0, "double"],
    ]


def test_the_range_of_an_automation_clip_scales_its_points():
    ramp = curve(Flp.parse(project(reach=(6400, 12800))))
    assert ramp["points"][0][1] == pytest.approx(-9.18, abs=0.01)  # half of the fader's travel
    p, _ = run(project(reach=(6400, 12800)), {"op": "points", "channel": 4, "set": [[8, 0]]})
    data = next(e.data for e in p.events if e.id == clips.POINTS)
    assert clips.read_points(data)[1][1] == pytest.approx(0.6)
    with pytest.raises(FlpError, match="outside this clip's range, -9.18 to 5.59"):
        run(project(reach=(6400, 12800)), {"op": "points", "channel": 4, "set": [[8, -30]]})


def test_the_arrangement_fl_shows_is_the_one_that_counts():
    p = Flp.parse(project())
    lists = [e for e in p.events if e.id == flp.PLAYLIST]
    lists[1].data, lists[1].raw = record(40, 2, PL_BASE + 1, 4, 9), None
    p.events.insert(1, Event(flp.CURRENT_ARR, struct.pack("<H", 1)))
    raw = p.dumps()
    assert [r["number"] for r in clips.clips(Flp.parse(raw))] == [40]
    out, _ = run(raw, {"op": "copy", "clip": 40, "at": 12})
    assert [r["number"] for r in clips.clips(out)] == [40, 41]
    assert raw_records(out) == raw_records(Flp.parse(raw))  # the first arrangement is as it was


def test_projects_of_fl_20_and_older_are_refused():
    raw = template()
    with pytest.raises(FlpError, match="saved by FL Studio 20.8.4.2576.*FL Studio 21 or newer"):
        clips.clips(Flp.parse(raw))


@pytest.mark.parametrize("version", ["25.2.5.5319", "24.1.0.4212"])
@pytest.mark.parametrize(
    "target",
    ["insert:3:vol", "master:pan", "insert:2:stereo", "tempo", "channel:2:cutoff",
     "insert:1:slot:9:param:130", "insert:0:slot:2:mix", "channel:1:param:7"],
)  # fmt: skip
def test_target_names_and_ids_go_both_ways(target, version):
    p = Flp.parse(project(version=version))
    assert clips.describe(clips.target_id(p, target)) == target


def test_a_mixer_target_uses_the_ids_of_the_version_that_saved_the_project():
    new, old = (Flp.parse(project(version=v)) for v in ("25.2.5.5319", "24.1.0.4212"))
    assert clips.target_id(new, "insert:3:vol") == 0x70C01FC0
    assert clips.target_id(old, "insert:3:vol") == 0x20C01FC0
    assert clips.target_id(new, "channel:808 Bass:vol") == 1 << 16


def test_an_insert_the_project_does_not_have_gets_no_automation():
    """The old numbers of inserts 64 to 125 are above 0x2FFF, which was once taken for another
    range; insert 200 would have been a number that belongs to something else."""
    old = Flp.parse(template(version="24.1.0.4212"))
    assert clips.target_id(old, "insert:100:vol") == (0x2000 + 100 * 0x40) << 16 | 0x1FC0
    assert clips.target_id(old, "insert:100:slot:2:mix") >> 16 == 0x2000 + 100 * 0x40 + 2
    for target in ("insert:200:vol", "insert:200:slot:0:mix"):
        with pytest.raises(FlpError, match=r"mixer insert 200 is not in the project \(0..125\)"):
            clips.target_id(old, target)
    with pytest.raises(FlpError, match=r"insert 9 is not in the project \(0..3\)"):
        clips.target_id(Flp.parse(project()), "insert:9:pan")


@pytest.mark.parametrize(
    "bad", ["", "insert:1", "insert:900:vol", "insert:1:slot:25:mix", "insert:1:slot:0:param:-1",
            "channel:Nobody:vol", "channel:1:param:x", "insert:1:slot:0:mix:3", "channel"],
)  # fmt: skip
def test_unknown_targets_are_refused(bad):
    with pytest.raises(FlpError, match="unknown automation target"):
        clips.target_id(Flp.parse(project()), bad)


# ---- playlist clips


def test_a_moved_clip_changes_its_place_and_nothing_else():
    raw = project()
    p, report = run(raw, {"op": "move", "clip": 3, "at": 24.5, "track": 11})
    before, after = raw_records(Flp.parse(raw)), raw_records(p)
    assert row(p, 3)["start"] == 24.5 and row(p, 3)["track"] == 11
    assert after[3][4:12] == before[3][4:12] and after[3][14:] == before[3][14:]
    assert {k: v for k, v in after.items() if k != 3} == {k: v for k, v in before.items() if k != 3}
    assert list(after) == list(before)  # FL's own order in the file stays
    assert report["done"] == ["move: clip 3: pattern 1 on track 11, beat 24.5 to 28.5"]


@pytest.mark.parametrize(
    "op, start, length, part",
    [
        ({"clip": 1, "length": 2}, 0, 2, (0, 192)),
        ({"clip": 1, "start": 1}, 1, 3, (96, 384)),
        ({"clip": 3, "start": 7}, 7, 5, (0, 480)),  # out to the left, to the pattern's start
        ({"clip": 3, "start": 9, "length": 1}, 9, 1, (192, 288)),
        ({"clip": 2, "start": 4, "length": 6}, 4, 6, (4.0, 10.0)),
        ({"clip": 6, "start": 5}, 5, 3, (1000.0, 2500.0)),
        ({"clip": 6, "length": 2}, 4, 2, (500.0, 1500.0)),
    ],
)
def test_trim_keeps_the_content_where_it_was_in_the_song(op, start, length, part):
    p, _ = run(project(), {"op": "trim", **op})
    now = row(p, op["clip"])
    assert (now["start"], now["length"]) == (start, length)
    kind = "<ii" if now["kind"] == "pattern" else "<ff"
    assert struct.unpack(kind, raw_records(p)[op["clip"]][24:32]) == part


@pytest.mark.parametrize("clip, start", [(3, 6), (6, 2)])
def test_a_clip_cannot_start_before_its_content(clip, start):
    with pytest.raises(FlpError, match="nothing before the start"):
        run(project(), {"op": "trim", "clip": clip, "start": start})


@pytest.mark.parametrize(
    "clip, at, left, right",
    [
        (1, 1.5, (0, 144), (144, 384)),
        (3, 10, (96, 288), (288, 480)),
        (2, 10, (0.0, 10.0), (10.0, 16.0)),
        (6, 5, (500.0, 1000.0), (1000.0, 2500.0)),
    ],
)
def test_split_makes_two_clips_that_play_on(clip, at, left, right):
    raw = project()
    p, _ = run(raw, {"op": "split", "clip": clip, "at": at})
    was, a, b = row(Flp.parse(raw), clip), row(p, clip), row(p, 8)
    assert a["start"] == was["start"] and a["start"] + a["length"] == at == b["start"]
    assert b["start"] + b["length"] == was["start"] + was["length"]
    assert (a["track"], b["track"], b["muted"]) == (was["track"], was["track"], was["muted"])
    kind = "<ii" if a["kind"] == "pattern" else "<ff"
    assert struct.unpack(kind, raw_records(p)[clip][24:32]) == left
    assert struct.unpack(kind, raw_records(p)[8][24:32]) == right


def test_a_cut_automation_clip_is_cut_again_where_it_plays():
    p, _ = run(project(), {"op": "split", "clip": 2, "at": 4}, {"op": "split", "clip": 8, "at": 9})
    part = {
        n: struct.unpack_from("<ff", r, 24) for n, r in raw_records(p).items() if n in (2, 8, 9)
    }
    assert part == {2: (0, 4), 8: (4, 9), 9: (9, 16)}


@pytest.mark.parametrize("at", [0, 4, 30, -1])
def test_split_needs_a_place_inside_the_clip(at):
    with pytest.raises(FlpError, match="split"):
        run(project(), {"op": "split", "clip": 1, "at": at})


def test_an_uncut_audio_clip_is_split_when_its_file_says_how_long_it_is(tmp_path):
    p, _ = run(project(tmp_path), {"op": "split", "clip": 7, "at": 23})
    assert struct.unpack("<ff", raw_records(p)[7][24:32]) == (0.0, 1500.0)
    assert struct.unpack("<ff", raw_records(p)[8][24:32]) == (1500.0, 4000.0)


def test_audio_whose_place_in_the_file_is_unknown_is_not_cut(tmp_path):
    with pytest.raises(FlpError, match="stretched, or its file cannot be read"):
        run(project(), {"op": "split", "clip": 7, "at": 23})
    with pytest.raises(FlpError, match="stretched"):  # 4 s of audio over 5 s of song
        long = record(9, 40, 5, 10, 4)
        run(project(tmp_path, extra=[long]), {"op": "split", "clip": 9, "at": 43})
    with pytest.raises(FlpError, match="tempo of this project moves"):
        run(
            project(tmp_path),
            {"op": "automate", "target": "tempo", "points": [[0, 120], [8, 90]]},
            {"op": "split", "clip": 7, "at": 23},
        )


def test_mute_changes_one_bit():
    raw = project()
    before = raw_records(Flp.parse(raw))
    p, _ = run(raw, {"op": "mute", "clip": 1}, {"op": "mute", "clip": 6, "on": False})
    after = raw_records(p)
    assert row(p, 1)["muted"] and not row(p, 6)["muted"]
    for k in (1, 6):
        flags = [struct.unpack_from("<H", r[k], 18)[0] for r in (before, after)]
        assert flags[0] ^ flags[1] == 0x2000
        assert before[k][:18] + before[k][20:] == after[k][:18] + after[k][20:]


def test_remove_copy_and_place():
    p, report = run(
        project(),
        {"op": "remove", "clip": 1},
        {"op": "copy", "clip": 3, "at": 40, "track": 5},
        {"op": "place", "pattern": "Seed", "at": 48, "track": 6},
        {"op": "place", "pattern": 1, "at": 60, "length": 2},
    )
    assert [r["number"] for r in clips.clips(p)] == [2, 6, 3, 7, 8, 9, 10]
    copy, placed, short = (raw_records(p)[k] for k in (8, 9, 10))
    assert row(p, 8)["from"] == 1 and struct.unpack_from("<H", copy, 14)[0] == 0  # not grouped
    assert row(p, 9)["length"] == 4 and clips._part(placed, "pattern") is None
    # a clip that shows a whole pattern plays all of it, however short the clip is
    assert struct.unpack("<ii", short[24:32]) == (0, 192)
    assert report["done"][0] == "remove: removed clip 1: pattern 1 on track 1, beat 0 to 4"


def test_a_new_number_is_free_in_every_arrangement():
    p = Flp.parse(project())
    second = [e for e in p.events if e.id == flp.PLAYLIST][1]
    second.data, second.raw = record(90, 0, PL_BASE + 1, 4, 1), None
    out, _ = run(p.dumps(), {"op": "copy", "clip": 1, "at": 80})
    assert row(out, 91)["start"] == 80


# ---- automation points


def test_points_are_set_removed_and_added():
    raw = project()
    p, report = run(
        raw,
        {"op": "points", "channel": "Ramp", "remove": [16],
         "set": [[8, -6], [12, -3, -0.5, "smooth"], [2.5, 0, 0, "hold"]]},
    )  # fmt: skip
    ramp = curve(p)["points"]
    assert ramp == [
        [0, -120, 0, "single"],
        [2.5, 0, 0, "hold"],
        [8, -6, 0.25, "single"],  # what is not given stays
        [12, -3, -0.5, "smooth"],
    ]
    data = next(e.data for e in p.events if e.id == clips.POINTS)
    rows = [struct.unpack_from("<ddfI", data, 21 + 24 * k) for k in range(4)]
    assert [r[0] for r in rows] == [0, 2.5, 5.5, 4]  # beats since the point before
    assert [r[3] for r in rows] == [0, 0x02000002, 0x01000000, 0xFF00000A]
    assert report["done"] == ["points: automation 4: 4 points, beat 0 to 12"]
    assert row(p, 2)["length"] == 12  # the clip shows all of it, as before


def test_points_that_stay_keep_their_bytes():
    odd = points((0.0, 0.1, 0.0, 0), (0.1, 0.2, 0.3, 0x7700000B), (0.7, 0.3, 0.0, 0x00000003))
    whole = clips.read_points(odd)
    assert clips._write_points(odd, whole) == odd
    more = clips._write_points(odd, [*whole, [4.0, 1.0, 0.0, 0]])
    assert more[21 : 21 + 72] == odd[21 : 21 + 72] and more.endswith(clips._POINTS_TAIL)


def test_replace_and_the_first_point():
    p, _ = run(project(), {"op": "points", "channel": 4, "replace": [[4, -10], [6, -20]]})
    assert [x[:2] for x in curve(p)["points"]] == [[0, -10], [4, -10], [6, -20]]
    p, _ = run(project(), {"op": "points", "channel": 4, "remove": [0]})
    assert curve(p)["points"][0] == [0, 0, 0, "single"]  # FL needs one at the start
    p, _ = run(project(), {"op": "points", "channel": 4, "replace": [[0, -10]]})
    assert [x[:2] for x in curve(p)["points"]] == [[0, -10], [4, -10]]


def test_a_cut_automation_clip_keeps_its_cut_and_the_answer_says_what_it_shows():
    p, report = run(
        project(),
        {"op": "trim", "clip": 2, "length": 6},
        {"op": "points", "channel": 4, "set": [[24, -3]]},
    )
    assert row(p, 2)["length"] == 6
    assert report["notes"] == ["clip 2 shows beat 0 to 6 of it: trim the clip to hear the rest"]


@pytest.mark.parametrize(
    "op, why",
    [
        ({"channel": 3, "set": [[0, 1]]}, "no automation clip has the name or channel 3"),
        ({"channel": 4}, "set, remove or replace"),
        ({"channel": 4, "remove": [3]}, "no automation point at beat 3"),
        ({"channel": 4, "set": [[1]]}, r"\[beat, value, tension, curve\]"),
        ({"channel": 4, "set": [[-1, 0]]}, "not a beat"),
        ({"channel": 4, "set": [[1, 20]]}, "outside this clip's range, -120.0 to 5.59"),
        ({"channel": 4, "set": [[1, "loud"]]}, "not a value"),
        ({"channel": 4, "set": [[1, float("nan")]]}, "outside|not a value"),
        ({"channel": 4, "set": [[1, 0, 2]]}, "tension must be a number from -1 to 1"),
        ({"channel": 4, "set": [[1, 0, 0, "bouncy"]]}, "unknown curve 'bouncy': use single"),
    ],
)
def test_points_that_cannot_be_are_refused(op, why):
    with pytest.raises(FlpError, match=why):
        run(project(), {"op": "points", **op})


# ---- new automation clips


def test_a_new_automation_clip_is_a_channel_a_link_and_a_clip():
    raw = project()
    p, report = run(
        raw,
        {"op": "automate", "target": "insert:2:pan", "at": 8, "track": 12, "name": "Sweep",
         "points": [[0, -1], [4, 1, 0.5], [8, 0]]},
    )  # fmt: skip
    made = curve(p, 6)
    assert made["name"] == "Sweep" and made["targets"] == ["insert:2:pan"]
    assert made["points"] == [[0, -1, 0, "single"], [4, 1, 0.5, "single"], [8, 0, 0, "single"]]
    assert row(p, 8) | {"number": 0} == {
        "number": 0, "track": 12, "start": 8, "length": 8, "kind": "automation", "item": 6,
        "muted": False, "from": None,
    }  # fmt: skip
    assert struct.unpack("<H", p.header[10:12])[0] == 7
    where = [k for k, e in enumerate(p.events) if e.id == clips.LINK]
    first = next(k for k, e in enumerate(p.events) if e.id == flp.NEW_CHAN)
    assert where == [first - 2, first - 1]  # after the link FL wrote, before the channels
    assert report["done"][0].endswith("beat 8 to 16, moves insert:2:pan")


def test_a_project_with_nothing_but_plugins_gets_an_automation_clip_too():
    raw = template(version="25.2.5.5319", clips=0)
    p, _ = run(raw, {"op": "automate", "target": "master:vol", "points": [[0, 0], [4, -12]]})
    events = clips._channel_events(p, 3)
    kinds = {e.id: e.data for e in events}
    assert kinds[flp.CHAN_TYPE] == b"\x05" and kinds[flp.PLUGIN_NAME] == b"\0\0"
    assert flp.PLUGIN_PARAMS not in kinds and p.channels()[3].kind == "automation"
    assert curve(p, 3)["points"][1][:2] == [4, -12]


@pytest.mark.parametrize(
    "target, given, knob",
    [
        ("insert:2:vol", 0, 0.8),  # FL's fader stands at 0.8 for 0 dB
        ("tempo", 138, 0.25),  # 10 + 512 * knob
        ("insert:2:pan", -0.5, 0.25),
        ("insert:2:stereo", 1, 0),
        ("channel:Kick:cutoff", 0.3, 0.3),
        ("insert:2:slot:1:param:4", 0.3, 0.3),
    ],
)
def test_a_value_is_written_as_the_knob_position_fl_reads(target, given, knob):
    p, _ = run(project(), {"op": "automate", "target": target, "points": [[0, given], [4, given]]})
    data = [e.data for e in p.events if e.id == clips.POINTS][-1]
    assert [q[1] for q in clips.read_points(data)] == [pytest.approx(knob, abs=1e-6)] * 2


def test_the_song_is_as_long_as_the_tempo_clips_make_it():
    p = Flp.parse(project())
    p.set_playlist([(0, 1, 16 * p.ppq, 1)])
    plain = p.song_seconds()
    slow = {"op": "automate", "target": "tempo", "at": 4, "points": [[0, 60], [4, 60, 0, "hold"]]}
    clips.edit(p, [slow])
    p = Flp.parse(p.dumps())
    assert p.tempo_steps() == [(0, p.tempo), (4 * p.ppq, 60.0)]
    beats = plain * p.tempo / 60
    assert p.song_seconds() == pytest.approx(4 * 60 / p.tempo + beats - 4)
    ramp = {"op": "automate", "target": "tempo", "at": 4, "points": [[0, 60], [4, 120]]}
    p = Flp.parse(project())
    clips.edit(p, [ramp])
    steps = [s for s in p.tempo_steps() if s[0] >= 4 * p.ppq]
    assert steps[-1] == (8 * p.ppq, 120.0) and len(steps) == 33
    assert steps[16][1] == pytest.approx(90, abs=1.1)


def test_a_clip_that_moves_the_tempo_and_a_volume_is_read_as_tempo():
    raw, _ = run(project(), {"op": "automate", "target": "tempo", "at": 4, "points": [[0, 60]]})
    tempo = [e for e in raw.events if e.id == clips.LINK and
             clips._LINK.unpack(e.data)[3] == flp.REC_TEMPO]  # fmt: skip
    link = tempo[0]
    alone = raw.tempo_steps()
    fields = list(clips._LINK.unpack(link.data))
    fields[3] = VOL_1
    raw.events.insert(raw.events.index(link), Event(clips.LINK, clips._LINK.pack(*fields)))
    assert raw.tempo_steps() == alone and (4 * raw.ppq, 60.0) in alone


def test_the_tempo_clips_of_fl_20_count():
    p, _ = run(project(), {"op": "automate", "target": "tempo", "at": 4, "points": [[0, 60]]})
    steps = p.tempo_steps()
    for ev in p.events:
        if ev.id == flp.PLAYLIST:
            ev.data = b"".join(ev.data[k : k + 32] for k in range(0, len(ev.data), 80))
            ev.raw = None
        elif ev.id == flp.VERSION:
            ev.data, ev.raw = b"20.8.4.2576\0", None
    old = Flp.parse(p.dumps())
    assert old._record_size(old._playlist_event(0).data) == 32
    assert old.tempo_steps() == steps and len(steps) > 1


def test_a_new_clip_is_as_long_as_the_bars_of_the_project_not_of_a_marker():
    p = Flp.parse(project())
    whole = clips._Edit(p).pattern_length(1)
    p.set_time_signature(7, 8)
    assert clips._Edit(p).pattern_length(1) == whole and whole % (4 * p.ppq) == 0


def test_a_project_without_a_playlist_has_its_own_tempo():
    p = Flp.parse(project())
    p.events = [e for e in p.events if e.id != flp.PLAYLIST]
    assert p.tempo_steps() == [(0, p.tempo)]


def test_a_knob_of_fls_own_effect_is_named_and_written_in_its_own_unit():
    p = Flp.parse(project())
    slot = p.set_insert_eq(2, [{"hz": 1000, "db": 0}, {"hz": 9000, "type": "low_pass"}])
    p.set_insert_compressor(2, threshold_db=-20, ratio=4)
    raw = p.dumps()
    p, report = run(
        raw,
        {"op": "automate", "target": "insert:2:eq:2:hz", "points": [[0, 200], [8, 20000]]},
        {"op": "automate", "target": "insert:2:comp:threshold_db", "points": [[0, 0], [8, -30]]},
    )
    sweep, squeeze = clips.automation_clips(p)[-2:]
    assert sweep["targets"] == ["insert:2:eq:2:hz"] and sweep["unit"] == "hz, 20 to 20000"
    assert [q[:2] for q in sweep["points"]] == [[0, 200], [8, 20000]]
    assert [q[:2] for q in squeeze["points"]] == [[0, 0], [8, -30]]
    data = [e.data for e in p.events if e.id == clips.POINTS][-2:]
    assert [q[1] for q in clips.read_points(data[0])] == pytest.approx([1 / 3, 1], abs=1e-4)
    assert [q[1] for q in clips.read_points(data[1])] == pytest.approx([1, 0.5])
    assert clips.links(p)[sweep["channel"]] == [(0x7000 + 2 * 0x40 + slot) << 16 | 0x8008]
    assert "moves insert:2:eq:2:hz" in str(report)
    with pytest.raises(FlpError, match="hz, 20 to 20000"):
        run(raw, {"op": "automate", "target": "insert:2:eq:2:hz", "points": [[0, 5], [8, 9]]})
    with pytest.raises(FlpError, match="insert 1 has no Fruity Compressor"):
        run(raw, {"op": "automate", "target": "insert:1:comp:ratio", "points": [[0, 2], [8, 9]]})


def test_two_automations_of_one_thing_are_pointed_out():
    _, report = run(
        project(), {"op": "automate", "target": "insert:1:vol", "points": [[0, 0], [4, -12]]}
    )
    assert "other automation moves insert:1:vol too" in report["notes"][0]


# ---- the run


@pytest.mark.parametrize(
    "ops, why",
    [
        ([], "a list of edits"),
        ({"op": "mute", "clip": 1}, "a list of edits"),
        (["mute"], "edit 1: op must be one of move, trim"),
        ([{"op": "explode"}], "op must be one of"),
        ([{"op": ["mute"], "clip": 1}], "op must be one of"),
        ([{"op": "automate", "target": "tempo", "points": 120}], "points must be a list, not 120"),
        ([{"op": "points", "channel": 4, "remove": 8}], "remove must be a list, not 8"),
        ([{"op": "points", "channel": 4, "set": {"0": -6}}], "set must be a list"),
        ([{"op": "mute", "clip": 1, "speed": 2}], r"edit 1 \(mute\) does not take speed"),
        ([{"op": "mute", "clip": 1}, {"op": "move", "clip": 99, "at": 1}], r"edit 2 \(move\): no"),
        ([{"op": "mute", "clip": True}], "no playlist clip has the number True"),
        ([{"op": "mute", "clip": 1, "on": "no"}], "on must be true"),
        ([{"op": "move", "clip": 1}], "needs at"),
        ([{"op": "move", "clip": 1, "at": -4}], "out of range"),
        ([{"op": "move", "clip": 1, "at": "soon"}], "number of beats"),
        ([{"op": "move", "clip": 1, "at": 1, "track": 501}], "track must be 1-500"),
        ([{"op": "trim", "clip": 1}], "needs start"),
        ([{"op": "trim", "clip": 1, "start": 9}], "behind the end"),
        ([{"op": "trim", "clip": 1, "length": 0}], "out of range"),
        ([{"op": "place", "pattern": 7, "at": 0}], "no pattern has the number or name 7"),
        ([{"op": "automate", "target": "tempo", "points": []}], "at least one point"),
        ([{"op": "automate", "target": "tempo", "points": [[0, 900]]}], "10.0 to 522.0"),
    ],
)
def test_a_plan_that_cannot_work_names_the_edit(ops, why):
    with pytest.raises(FlpError, match=why):
        clips.edit(Flp.parse(project()), ops)


def test_a_change_outside_clips_and_automation_is_caught():
    raw = project()
    for spoil in (
        lambda p: p.set_tempo(99),
        lambda p: p.events.append(Event(203, txt("one more"))),
        lambda p: p.events.pop(3),
        lambda p: setattr(p, "header", p.header[:12] + struct.pack("<H", 192)),
    ):
        p = Flp.parse(raw)
        clips.edit(p, [{"op": "mute", "clip": 1}])
        spoil(p)
        with pytest.raises(FlpError, match="the edit changed"):
            clips.untouched(raw, p.dumps())


def test_two_channels_of_one_name_have_to_be_told_apart():
    p = Flp.parse(project())
    names = [e for e in p.events if e.id == flp.CHAN_NAME]
    names[0].data = names[1].data = txt("Sampler")
    names[0].raw = names[1].raw = None
    raw = p.dumps()  # its Sampler channel, 3, is the third
    for target, instead in (
        ("channel:Sampler:param:12", "channel:0:param:12"),
        ("channel:sampler:vol", "channel:0:vol"),
    ):
        with pytest.raises(FlpError, match=rf"3 channels .* as in {instead} \(they are 0, 1, 3\)"):
            clips.target_id(Flp.parse(raw), target)
    assert clips.target_id(Flp.parse(raw), "channel:1:param:12") == 0x1800C


def test_points_are_replaced_then_removed_then_set():
    p, report = run(
        project(),
        {"op": "points", "channel": 4, "replace": [[0, -6], [4, 0]], "set": [[2, -3]]},
    )
    assert [round(b) for b, *_ in curve(p)["points"]] == [0, 2, 4] and "notes" not in report


def test_what_fl_does_at_beat_0_is_said():
    p, report = run(project(), {"op": "points", "channel": 4, "remove": [0]})
    first, second, _ = curve(p)["points"]
    assert first[0] == 0 and first[1] == second[1]
    assert "holds the value of its first point, at beat 8, from there" in str(report["notes"])
    _, report = run(project(), {"op": "points", "channel": 4, "set": [[0, -6, 0, "hold"]]})
    assert "the one at beat 0 does nothing" in str(report["notes"])


def test_a_clip_of_another_arrangement_is_named_as_such():
    p = Flp.parse(project())
    p.events += [
        Event(flp.NEW_ARR, b"\x01\x00"),
        Event(flp.PLAYLIST, record(9, 0, PL_BASE + 1, 4, 1)),
    ]
    with pytest.raises(FlpError, match="clip 9 is in arrangement 3, and FL shows arrangement 1"):
        clips.edit(p, [{"op": "mute", "clip": 9}])
