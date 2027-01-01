"""FLP reader/patcher: structure-faithful synthetic projects, plus real FL files when available."""

import json
import os
import struct
import subprocess
from pathlib import Path

import pytest

from fl_mcp import flp, flpdiff, graft
from fl_mcp.flp import Event, Flp, FlpError, build, note_record
from fl_mcp.music import compose
from fl_mcp.music import theory as th
from tests.flpgen import item, template, txt


def test_round_trip_is_byte_exact_including_unknown_events():
    raw = template()
    parsed = Flp.parse(raw)
    assert parsed.dumps() == raw
    assert any(e.id == 250 and len(e.data) == 512 for e in parsed.events)


@pytest.mark.parametrize("size", [0, 1, 127, 128, 300, 16383, 16384, 70000])
def test_event_lengths_of_every_width(size):
    e = Event(210, bytes(size))
    raw = template()
    parsed = Flp.parse(raw)
    parsed.events.append(e)
    again = Flp.parse(parsed.dumps())
    assert again.events[-1].data == bytes(size) and again.events[-1].encode() == e.encode()


def test_fixed_size_events_are_checked():
    for bad in (Event(21, b"ab"), Event(64, b"a"), Event(156, b"abc")):
        with pytest.raises(FlpError, match="data bytes"):
            bad.encode()


def test_bad_files_are_refused_with_a_reason():
    raw = template()
    cases = {
        "missing FLhd": b"NoFL" + raw[4:],
        "header size": raw[:4] + struct.pack("<I", 8) + raw[8:],
        "scores or states": raw[:8] + struct.pack("<H", 256) + raw[10:],
        "timebase 0": raw[:12] + struct.pack("<H", 0) + raw[14:],
        "missing FLdt": raw[:14] + b"NoFL" + raw[18:],
        "does not match": raw[:18] + struct.pack("<I", 1) + raw[22:],
        "does not match ": raw[:-3],
        "": b"",
    }
    for message, data in cases.items():
        with pytest.raises(FlpError, match=message or "FLhd"):
            Flp.parse(data)


def test_event_overrunning_the_file_is_refused():
    body = bytes([210, 0x85, 0x01]) + b"abc"  # claims 133 bytes, has 3
    raw = (
        b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96) + b"FLdt" + struct.pack("<I", len(body)) + body
    )
    with pytest.raises(FlpError, match="runs past the end"):
        Flp.parse(raw)
    body = bytes([210, 0x85])  # length varint cut off
    raw = (
        b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96) + b"FLdt" + struct.pack("<I", len(body)) + body
    )
    with pytest.raises(FlpError, match="truncated"):
        Flp.parse(raw)


def test_every_truncation_fails_cleanly():
    raw = template()
    for cut in range(0, len(raw) - 1, 17):
        with pytest.raises(FlpError):
            Flp.parse(raw[:cut])


def test_reading_the_project():
    p = Flp.parse(template())
    assert p.version == "20.8.4.2576" and p.ppq == 96 and p.tempo == 120.0
    assert [(c.iid, c.name, c.kind) for c in p.channels()] == [
        (0, "Kick", "plugin"),
        (1, "808 Bass", "plugin"),
        (2, "Lead", "plugin"),
    ]
    assert p.patterns() == {1: {"name": "Seed", "notes": 1}}
    assert p.playlist_items() == [{"position": 0, "pattern": 1, "length": 384, "track": 1}]
    s = p.summary()
    assert s["named_pattern_with_notes"] and s["playlist_items"] == 1 and s["tempo"] == 120.0


def test_extra_name_events_after_the_arrangement_do_not_rename_channels():
    assert Flp.parse(template()).channels()[-1].name == "Lead"  # a later mixer-slot 203 is ignored


def test_sampler_channels_without_a_name_use_the_sample_file():
    p = Flp.parse(template())
    i = next(k for k, e in enumerate(p.events) if e.id == 203)
    p.events[i : i + 1] = [
        Event(196, txt("%FLStudioFactoryData%\\Data\\Packs\\Drums\\Kicks\\22in Kick.wav"))
    ]
    assert p.channels()[0].name == "22in Kick"


def test_tempo():
    p = Flp.parse(template())
    p.set_tempo(128.5)
    assert Flp.parse(p.dumps()).tempo == 128.5
    for bad in (9, 523):
        with pytest.raises(FlpError, match="10-522"):
            p.set_tempo(bad)


def test_untouched_events_stay_byte_identical():
    raw = template()
    p = Flp.parse(raw)
    before = {i: e.encode() for i, e in enumerate(p.events)}
    p.set_tempo(99)
    p.put_pattern(1, [note_record(0, 24, 60, 0, 90)], "Renamed")
    changed = {
        i for i, e in enumerate(p.events[: len(before)]) if i in before and e.encode() != before[i]
    }
    assert {p.events[i].id for i in changed} <= {156, 224, 193}


def test_notes_replace_in_place_and_are_sorted():
    p = Flp.parse(template())
    notes = [note_record(96, 48, 64, 1, 80), note_record(0, 24, 60, 0, 100, slide=True)]
    p.put_pattern(1, notes, "Verse", (10, 20, 30))
    out = Flp.parse(p.dumps())
    assert out.patterns() == {1: {"name": "Verse", "notes": 2}}
    blob = next(e.data for e in out.events if e.id == 224)
    first = struct.unpack("<IHHIHH8B", blob[:24])
    assert first[0] == 0 and first[1] == 0x4008 and first[4] == 60 and first[5] == 0
    assert next(e.data for e in out.events if e.id == 150) == bytes([10, 20, 30, 0])
    assert next(e.data for e in out.events if e.id == 193) == txt("Verse")


def test_new_patterns_clone_the_structure_flp_wrote():
    p = Flp.parse(template())
    p.put_pattern(2, [note_record(0, 24, 60, 0, 90)], "Chorus")
    p.put_pattern(3, [], "Empty")
    chan0 = next(i for i, e in enumerate(p.events) if e.id == 64)
    first_pat = next(i for i, e in enumerate(p.events) if e.id == 65)
    early = p.events[first_pat:chan0]
    assert [e.id for e in early] == [
        65,
        224,
        226,
        226,
        226,
    ] * 3  # notes blocks sit before channel 0
    assert [struct.unpack("<H", e.data)[0] for e in early if e.id == 65] == [1, 2, 3]
    consts = [e.data for e in early if e.id == 226]
    assert consts == consts[:3] * 3  # the constant defaults are cloned verbatim
    later = [struct.unpack("<H", e.data)[0] for e in p.events[chan0:] if e.id == 65]
    assert later == [1, 2, 3]  # and the pattern list grows after the existing entry
    again = Flp.parse(p.dumps())
    assert again.patterns() == {
        1: {"name": "Seed", "notes": 1},
        2: {"name": "Chorus", "notes": 1},
        3: {"name": "Empty", "notes": 0},
    }


def test_patterns_go_into_a_project_with_none_to_copy():
    """The Empty template of FL has no pattern, most of its demos only ones without a name."""
    p = Flp.parse(template(seed=False))
    had = p.patterns()
    p.put_pattern(2, [note_record(0, 24, 60, 0, 90)], "Verse", (10, 20, 30))
    p.put_pattern(3, [note_record(0, 24, 62, 0, 90)] * 2, "Chorus")
    back = Flp.parse(p.dumps())
    assert back.patterns() == {
        **had,
        2: {"name": "Verse", "notes": 1},
        3: {"name": "Chorus", "notes": 2},
    }
    assert [c.name for c in back.channels()] == [c.name for c in p.channels()]


def test_playlist_modes():
    p = Flp.parse(template(clips=2))
    n = p.set_playlist([(0, 2, 384, 3), (384, 3, 768, 1)], "append")
    items = Flp.parse(p.dumps()).playlist_items()
    assert n == 2 and len(items) == 4
    assert items[2:] == [
        {"position": 768, "pattern": 2, "length": 384, "track": 3},
        {"position": 1152, "pattern": 3, "length": 768, "track": 1},
    ]
    p.set_playlist([(0, 2, 384, 7)], "replace")
    assert Flp.parse(p.dumps()).playlist_items() == [
        {"position": 0, "pattern": 2, "length": 384, "track": 7}
    ]
    with pytest.raises(FlpError, match="append, merge or replace"):
        p.set_playlist([(0, 1, 96, 1)], "oops")
    with pytest.raises(FlpError, match="1-500"):
        p.set_playlist([(0, 1, 96, 501)], "append")


def test_playlist_new_format_keeps_the_unknown_tail():
    tail = bytes(range(28))
    raw = template(version="2025.1.0.1", wide=True)
    p = Flp.parse(raw)
    p.events[next(i for i, e in enumerate(p.events) if e.id == 233)].data = item(0, 1, 384, 1, tail)
    p.set_playlist([(384, 2, 384, 2)], "append")
    data = next(e.data for e in p.events if e.id == 233)
    assert len(data) == 120 and data[:60] == item(0, 1, 384, 1, tail)
    assert data[60 + 36 :] == tail[4:]  # its first four bytes are the clip's number
    assert Flp.parse(p.dumps()).playlist_items()[1]["pattern"] == 2


def test_playlist_sizes_that_fit_both_layouts_follow_the_project_version():
    old = Flp.parse(template(clips=15))  # 15 x 32 bytes is also 8 x 60
    assert len(old.playlist_items()) == 15
    old.set_playlist([(0, 2, 384, 3)], "append")
    assert len(Flp.parse(old.dumps()).playlist_items()) == 16
    new = Flp.parse(template(version="2025.1.0.1", clips=8, wide=True))  # 8 x 60 = 15 x 32
    assert len(new.playlist_items()) == 8
    new.set_playlist([(0, 2, 384, 3)], "append")
    assert len(Flp.parse(new.dumps()).playlist_items()) == 9


def test_a_playlist_that_fits_no_layout_is_refused():
    p = Flp.parse(template())
    p.events[next(i for i, e in enumerate(p.events) if e.id == 233)].data = bytes(50)
    with pytest.raises(FlpError, match="unrecognised playlist"):
        p.playlist_items()


def test_empty_playlists():
    old = Flp.parse(template(clips=0))  # FL 20: the 32-byte record can be written from known fields
    assert old.set_playlist([(0, 1, 384, 1)], "replace") == 1
    assert Flp.parse(old.dumps()).playlist_items()[0]["length"] == 384
    new = Flp.parse(template(version="21.0.3.3517", clips=0))
    with pytest.raises(FlpError, match="needs one clip"):
        new.set_playlist([(0, 1, 384, 1)])


def test_note_record_layout():
    rec = note_record(480, 96, 62, 5, 77)
    assert len(rec) == 24
    assert struct.unpack("<IHHIHH8B", rec) == (
        480,
        0x4000,
        5,
        96,
        62,
        0,
        120,
        0,
        64,
        0,
        64,
        77,
        128,
        128,
    )
    assert note_record(0, 1, 60, 0, 100, slide=True)[4:6] == struct.pack("<H", 0x4008)


# ---- plan -> project


def test_build_from_a_plan(tmp_path):
    src = tmp_path / "template.flp"
    src.write_bytes(template(channels=("Kick", "Sub Bass", "Lead", "Whatever")))
    before = src.read_bytes()
    plan = compose("trap", seed=3, length="sketch")
    out = tmp_path / "songs" / "x.flp"
    report = build(src, plan, out)
    assert src.read_bytes() == before, "the template must never change"
    assert report["patterns"] == [2, 1 + len(plan.patterns)] and report["tempo"] == plan.bpm
    assert report["channels"] == {"kick": 0, "bass": 1, "lead": 2}
    assert (
        set(report["no_channel"]) >= {"clap", "hat", "ohat", "perc"}
        and "Whatever" in report["unmatched_channels"]
    )
    result = Flp.parse(out.read_bytes())
    assert result.tempo == plan.bpm and len(result.patterns()) == 1 + len(plan.patterns)
    for i, pat in enumerate(plan.patterns):
        got = result.patterns()[2 + i]
        expected = sum(len(x.events) for r, x in pat.parts.items() if r in report["channels"])
        assert got == {"name": pat.name, "notes": expected}
    assert len(result.playlist_items()) == 1 + len(plan.clips)
    assert {i["track"] for i in result.playlist_items()[1:]} <= {1, 2, 3, 4, 5}
    blob = b"".join(e.data for e in result.events if e.id == 224)
    keys = {struct.unpack_from("<H", blob, k + 12)[0] for k in range(0, len(blob), 24)}
    assert 60 in keys and all(0 <= k <= 127 for k in keys)


def test_build_override_and_errors(tmp_path):
    src = tmp_path / "t.flp"
    src.write_bytes(template(channels=("A", "B", "C")))
    plan = compose("house", seed=1, length="sketch")
    report = build(src, plan, tmp_path / "o.flp", {"kick": 2, "bass": 0})
    assert report["channels"] == {"kick": 2, "bass": 0}
    with pytest.raises(FlpError, match="out of range"):
        build(src, plan, tmp_path / "o2.flp", {"kick": 9})
    assert not (tmp_path / "o2.flp").exists()
    src.write_bytes(template(seed=False, clips=0))
    had = len(Flp.open(src).patterns())
    build(src, plan, tmp_path / "o3.flp")
    assert len(Flp.open(tmp_path / "o3.flp").patterns()) == had + len(plan.patterns)


def test_build_replace_mode_drops_the_templates_demo_clips(tmp_path):
    src = tmp_path / "t.flp"
    src.write_bytes(template(clips=3, channels=("Kick", "808 Bass")))
    plan = compose("lofi", seed=2, length="sketch")
    build(src, plan, tmp_path / "o.flp", playlist="replace")
    items = Flp.parse((tmp_path / "o.flp").read_bytes()).playlist_items()
    assert len(items) == len(plan.clips) and items[0]["position"] == 0


# ---- real FL Studio files: set FL_MCP_FLP_FIXTURES (fl2084.flp, multi.flp, corrupted/)

FIXTURES = os.environ.get("FL_MCP_FLP_FIXTURES")
ORACLE = os.environ.get("FL_MCP_ORACLE_PYTHON")
real = pytest.mark.skipif(not FIXTURES, reason="no real FL projects available")


@real
def test_real_projects_round_trip_losslessly():
    for name in ("fl2084.flp", "multi.flp"):
        raw = (Path(FIXTURES) / name).read_bytes()
        assert Flp.parse(raw).dumps() == raw
        assert Flp.parse(raw).mend() == []


@real
def test_real_corrupted_files_are_rejected():
    files = sorted((Path(FIXTURES) / "corrupted").glob("*.flp"))
    assert len(files) >= 6
    for f in files:
        with pytest.raises(FlpError):
            Flp.parse(f.read_bytes())


@real
def test_real_project_is_understood():
    p = Flp.parse((Path(FIXTURES) / "fl2084.flp").read_bytes())
    s = p.summary()
    assert s["version"].startswith("20.8.4") and s["tempo"] == 69.42 and len(s["channels"]) == 19
    assert s["named_pattern_with_notes"] and s["playlist_items"] == 22
    assert p.channels()[0].name == "BooBass" and p.channels()[9].name == "Fruit Kick"


@real
@pytest.mark.skipif(not ORACLE, reason="needs FL_MCP_ORACLE_PYTHON: Python <= 3.10 with pyflp")
def test_real_project_patch_is_read_back_identically_by_an_independent_parser(tmp_path):
    plan = compose("house", seed=5, length="sketch")
    out = tmp_path / "out.flp"
    report = build(Path(FIXTURES) / "fl2084.flp", plan, out)
    dump = Path(__file__).parent / "oracle_dump.py"

    def oracle(path):
        return json.loads(
            subprocess.run(
                [ORACLE, str(dump), str(path)], check=True, capture_output=True, text=True
            ).stdout
        )

    got, orig = oracle(out), oracle(Path(FIXTURES) / "fl2084.flp")
    assert got["tempo"] == plan.bpm and got["ppq"] == 96
    iid = report["channels"]
    base = report["patterns"][0] - 1
    for i, pat in enumerate(plan.patterns):
        p = got["patterns"][str(base + 1 + i)]
        expected = sorted(
            [
                round(e.t * 96),
                max(1, round(e.d * 96)),
                th.note_name(e.p, fl_style=True),
                e.v,
                iid[r],
            ]
            for r, x in pat.parts.items()
            if r in iid
            for e in x.events
        )
        assert p["name"] == pat.name and p["notes"] == expected
        assert p["color"] is not None
    assert all(got["patterns"][k] == v for k, v in orig["patterns"].items())
    added = [x for x in got["playlist"] if x not in orig["playlist"]]
    start = -(-max(p + n for p, n, *_ in orig["playlist"]) // 384) * 384
    assert added == sorted(
        [start + round(c.bar * 384), round(c.bars * 384), base + 1 + c.pattern, c.track]
        for c in plan.clips
    )
    assert all(x in got["playlist"] for x in orig["playlist"])


@real
@pytest.mark.skipif(not ORACLE, reason="needs FL_MCP_ORACLE_PYTHON: Python <= 3.10 with pyflp")
def test_real_project_with_sample_channels_is_read_back_by_an_independent_parser(tmp_path):
    plan = compose("house", seed=5, length="sketch")
    out = tmp_path / "samples.flp"
    sounds = {"kick": r"C:\Samples\My Kick.wav", "clap": r"C:\Samples\My Clap.wav"}
    report = build(Path(FIXTURES) / "fl2084.flp", plan, out, sounds=sounds)
    dump = Path(__file__).parent / "oracle_dump.py"
    got = json.loads(
        subprocess.run(
            [ORACLE, str(dump), str(out)], check=True, capture_output=True, text=True
        ).stdout
    )
    orig = json.loads(
        subprocess.run(
            [ORACLE, str(dump), str(Path(FIXTURES) / "fl2084.flp")],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    assert len(got["channels"]) == len(orig["channels"]) + 2
    for role, made in report["created"].items():
        detail = got["detail"][str(made["iid"])]
        assert detail["name"] == role.capitalize()
        assert detail["insert"] == made["insert"] and detail["sample"] == sounds[role]
        assert detail["volume"] == 10000 and isinstance(detail["pan"], int)
    assert all(got["detail"][k] == v for k, v in orig["detail"].items()), "old channels unchanged"
    notes = [n for p in got["patterns"].values() for n in p["notes"]]
    owners = {n[4] for n in notes}
    assert {m["iid"] for m in report["created"].values()} <= owners


def test_module_constants_match_the_observed_format():
    assert flp.NOTE.size == 24 and flp.PL_BASE == 20480


# ---- sample channels cloned from a Sampler channel FL wrote


def test_a_sampler_channel_is_cloned_with_its_own_sample_insert_colour_and_levels():
    raw = template(sampler=True)
    p = Flp.parse(raw)
    before = [e.encode() for e in p.events]
    iid = p.add_sampler(
        "Kick", r"C:\Samples\Kick 01.wav", insert=3, color=(1, 2, 3), volume=0.5, pan=-1.0
    )
    assert iid == 4
    out = Flp.parse(p.dumps())
    by = {c.iid: c for c in out.channels()}
    assert (by[4].name, by[4].kind) == ("Kick", "sampler") and len(by) == 5
    assert struct.unpack("<H", p.dumps()[10:12])[0] == 5, "the header counts the channels"
    start, stop = out._channel_spans()[4]
    block = {e.id: e.data for e in out.events[start:stop]}
    assert block[196].decode("utf-16le").rstrip("\x00") == r"C:\Samples\Kick 01.wav"
    assert block[22] == b"\x03" and block[128] == bytes([1, 2, 3, 0])
    assert struct.unpack("<II", block[219][:8]) == (0, 6400)
    assert out.events[stop].id == flp.NEW_ARR, "inserted before the arrangement"
    rest = [e.encode() for e in out.events[:start]] + [e.encode() for e in out.events[stop:]]
    assert rest == before, "everything that was there is untouched"
    assert out.inserts_in_use() == {0, 3}


def test_sampler_clones_get_distinct_ids_and_keep_the_pattern_list_intact():
    p = Flp.parse(template(sampler=True))
    ids = [p.add_sampler(n, f"/s/{n}.wav", insert=i + 1) for i, n in enumerate(["a", "b", "c"])]
    assert ids == [4, 5, 6]
    out = Flp.parse(p.dumps())
    assert [c.name for c in out.channels()][-3:] == ["a", "b", "c"]
    assert out.patterns() == Flp.parse(template(sampler=True)).patterns()


def test_sample_channels_need_a_sampler_in_the_template_and_a_valid_insert():
    with pytest.raises(FlpError, match="needs one Sampler channel"):
        Flp.parse(template()).add_sampler("Kick", "/s/k.wav")
    with pytest.raises(FlpError, match="insert must be 0-125"):
        Flp.parse(template(sampler=True)).add_sampler("Kick", "/s/k.wav", insert=126)


def test_build_with_sounds_makes_a_channel_per_role_on_its_own_insert(tmp_path):
    src = tmp_path / "template.flp"
    src.write_bytes(template(channels=("Lead", "Sub Bass"), sampler=True))
    plan = compose("house", seed=3, length="sketch")
    sounds = {"kick": "/s/kick.wav", "clap": "/s/clap.wav", "hat": "/s/hat.wav"}
    report = build(src, plan, tmp_path / "x.flp", sounds=sounds)
    made = report["created"]
    assert set(made) == {"kick", "clap", "hat"}
    assert report["channels"]["kick"] == made["kick"]["iid"]
    assert [made[r]["insert"] for r in ("kick", "clap", "hat")] == [1, 2, 3]
    assert "kick" not in report["no_channel"] and "perc" in report["no_channel"]
    result = Flp.parse((tmp_path / "x.flp").read_bytes())
    assert {c.name for c in result.channels()} >= {"Kick", "Clap", "Hat"}
    blob = b"".join(e.data for e in result.events if e.id == 224)
    owners = {struct.unpack_from("<H", blob, k + 6)[0] for k in range(0, len(blob), 24)}
    assert made["kick"]["iid"] in owners and made["clap"]["iid"] in owners


def test_new_sounds_leave_the_buses_of_a_project_alone(tmp_path):
    """16 inserts as in FL 25: 1 to 13 play, 14 is a send target, 15 has a name, 16 an effect."""
    p = Flp.parse(template(version="25.2.5.5319", sampler=True, inserts=17))
    p.add_sampler("Pad", "/s/pad.wav", 13)
    p.set_insert(13, sends={14: 0.5})
    p.set_insert(15, name="Hall")
    p.set_insert_eq(16, [{"hz": 100, "db": 1}])
    src = tmp_path / "t.flp"
    src.write_bytes(p.dumps())
    plan = compose("house", seed=3, length="sketch")
    sounds = {"kick": "/s/kick.wav", "clap": "/s/clap.wav"}
    made = build(src, plan, tmp_path / "x.flp", sounds=sounds)["created"]
    assert [made[role]["insert"] for role in ("kick", "clap")] == [17, 18]
    names = {n: flp._text(e.data) for n, e in Flp.open(tmp_path / "x.flp").insert_names().items()}
    assert names == {15: "Hall", 17: "Kick", 18: "Clap"}


def test_an_end_marker_is_reported_when_it_cuts_music_or_stands_far_behind():
    """The clip of a pattern goes to the end of a bar, its last note to beat 3."""

    def said(p):
        return [w for w in p.verify()["warnings"] if "'end' marker" in w]

    p = Flp.parse(template(version="25.2.5.5319", clips=0))
    p.put_pattern(2, [flp.note_record(at, 96, 60, 0, 100) for at in (0, 192)], "A")
    p.set_playlist([(384, 2, 384, 1)], mode="replace", synthesize=True)
    for tick, fault in ((384 + 276, False), (384 + 275, True), (768 + 30 * 192, False)):
        p.set_end_marker(tick)
        assert bool(said(p)) is fault, tick
    p.set_end_marker(768 + 30 * 192 + 1)
    assert "extends past" in said(p)[0]
    data = p._playlist_event(0)
    cut = bytearray(data.data)
    struct.pack_into("<i", cut, 24, 192)  # the clip starts at the second note
    data.data, data.raw = bytes(cut), None
    assert p._last_sound() == 384 + 96


def test_sounds_can_share_the_master_and_a_missing_sampler_is_reported(tmp_path):
    src = tmp_path / "t.flp"
    src.write_bytes(template(sampler=True))
    plan = compose("house", seed=3, length="sketch")
    report = build(src, plan, tmp_path / "x.flp", sounds={"kick": "/s/k.wav"}, inserts=False)
    assert report["created"]["kick"]["insert"] == 0
    src.write_bytes(template())
    with pytest.raises(FlpError, match="needs one Sampler channel"):
        build(src, plan, tmp_path / "y.flp", sounds={"kick": "/s/k.wav"})


def test_fl2025_event_172_80_byte_playlist_and_16bit_routing(tmp_path):
    """FL Studio 2025 writes a 3-byte event 172, 80-byte clips, and 2-byte route 104."""
    raw = template(version="25.2.5.5319", clips=2, sampler=True)
    p = Flp.parse(raw)
    # Insert FL 25 header event 172 (3 bytes), 80-byte clips, and 2-byte route 104
    p.events.insert(1, Event(172, b"\x01\x01\x00"))
    for k, e in enumerate(p.events):
        if e.id == 22:
            p.events[k] = Event(104, struct.pack("<H", 3))
        elif e.id == 233 and e.data:
            p.events[k] = Event(
                233, item(0, 1, 384, 1, bytes(48)) + item(384, 1, 384, 2, bytes(48))
            )
    fl25_bytes = p.dumps()
    parsed = Flp.parse(fl25_bytes)
    assert parsed.dumps() == fl25_bytes
    assert parsed.inserts_in_use() == {3}
    assert len(parsed.playlist_items()) == 2
    src = tmp_path / "fl25.flp"
    src.write_bytes(fl25_bytes)
    plan = compose("house", seed=3, length="sketch")
    out = tmp_path / "out25.flp"
    report = build(src, plan, out, sounds={"kick": "/s/kick.wav", "clap": "/s/clap.wav"})
    assert report["created"]["kick"]["insert"] == 4 and report["created"]["clap"]["insert"] == 5
    built = Flp.parse(out.read_bytes())
    assert len(built.playlist_items()) == 2 + len(plan.clips)
    assert built.inserts_in_use() == {3, 4, 5}


def _make_fst(
    plugin: str = "3x Osc",
    name: str = "Warm Lead",
    sf2_path: str | None = None,
    params: bytes = b"\x01\x02\x03\x04",
) -> bytes:
    ev = [
        Event(201, txt(plugin)),
        Event(212, bytes(52)),
        Event(203, txt(name)),
        Event(128, bytes([0x10, 0x80, 0xFF, 0x00])),
    ]
    if sf2_path is not None:
        raw_path = sf2_path.encode("utf-8")
        blob = bytes(56) + flp._encode_varint(len(raw_path)) + raw_path + b"\x00\x00\x01\x02"
        ev.append(Event(213, blob))
    else:
        ev.append(Event(213, params))
    body = b"".join(e.encode() for e in ev)
    return (
        b"FLhd"
        + struct.pack("<IHHH", 6, flp.FST_FORMAT, 1, 96)
        + b"FLdt"
        + struct.pack("<I", len(body))
        + body
    )


def test_read_fst_add_plugin_and_soundfont_patching(tmp_path):
    fst_osc = tmp_path / "3x Osc.fst"
    fst_osc.write_bytes(_make_fst("3x Osc", "Lead Patch"))
    fst_sf2 = tmp_path / "SoundFont Player.fst"
    fst_sf2.write_bytes(_make_fst("SoundFont Player", "SF2 Patch", "/old/piano.sf2"))

    info_osc = flp.read_fst(fst_osc)
    assert info_osc["plugin"] == "3x Osc" and info_osc["name"] == "Lead Patch"
    info_sf2 = flp.read_fst(fst_sf2)
    assert info_sf2["sf2"] == "/old/piano.sf2"

    patched = flp.patch_soundfont_blob(info_sf2["params"], "/libs/strings_new.sf2")
    assert flp.read_soundfont_blob_path(patched) == "/libs/strings_new.sf2"
    assert patched.endswith(b"\x00\x00\x01\x02")

    bad_file = tmp_path / "song.flp"
    bad_file.write_bytes(template())
    with pytest.raises(FlpError, match="no preset of a plugin or a channel"):
        flp.read_fst(bad_file)

    proj = Flp.parse(template())
    osc_iid = proj.add_plugin_from_fst(fst_osc, name="Synth", insert=4, color=(20, 40, 200))
    sf_iid = proj.add_plugin_from_fst(fst_sf2, name="Strings", insert=5, sf2_path="/libs/pad.sf2")
    proj.set_soundfont(sf_iid, "/libs/cello.sf2", name="Cello")

    reparsed = Flp.parse(proj.dumps())
    ver = reparsed.verify()
    by_iid = {p["iid"]: p for p in ver["plugins"]}
    assert by_iid[osc_iid]["plugin"] == "3x Osc" and by_iid[osc_iid]["insert"] == 4
    assert by_iid[sf_iid]["plugin"] == "SoundFont Player"
    assert by_iid[sf_iid]["sf2"] == "/libs/cello.sf2" and by_iid[sf_iid]["name"] == "Cello"


def test_a_section_called_end_is_not_the_end_of_the_song():
    proj = Flp.parse(template(clips=4))
    proj.set_end_marker(3 * 384, create=True)
    proj.add_marker(0, "Intro")
    proj.add_marker(384, "End")
    proj.set_end_marker(4 * 384, create=True)
    marks = [(m["name"], m["position"]) for m in proj.markers()]
    assert marks == [("Intro", 0), ("End", 384), ("end", 4 * 384)]
    assert not any("cuts off" in w for w in proj.verify()["warnings"])


def test_markers_verify_and_build_with_fst_and_sf2(tmp_path, monkeypatch):
    from fl_mcp import produce

    fst_osc = tmp_path / "3x Osc.fst"
    fst_osc.write_bytes(_make_fst("3x Osc", "Lead"))
    fst_sf2 = tmp_path / "SoundFont Player.fst"
    fst_sf2.write_bytes(_make_fst("SoundFont Player", "SF2", "/old/bass.sf2"))
    monkeypatch.setattr(flp, "_find_soundfont_fst", lambda: fst_sf2)

    proj = Flp.parse(template(clips=1, sampler=True))
    proj.set_end_marker(11, create=True)
    # Truncated 'end' marker + unrouted channel triggers verify warnings
    bad_ver = proj.verify()
    assert bad_ver["ok"] is False
    assert any("'end' marker at tick 11 cuts off" in w for w in bad_ver["warnings"])
    assert any("route to Master" in w for w in bad_ver["warnings"])

    src = tmp_path / "template.flp"
    src.write_bytes(proj.dumps())
    plan = compose("house", seed=3, length="sketch", roles=("kick", "bass", "lead"))
    out = tmp_path / "built.flp"
    report = build(
        src,
        plan,
        out,
        sounds={"kick": "/s/kick.wav", "bass": "/sf2/sub.sf2", "lead": str(fst_osc)},
    )
    assert set(report["created"]) == {"kick", "bass", "lead"}

    inspected = produce.inspect_flp(out)
    ver = inspected["verify"]
    assert ver["ok"] is True and ver["warnings"] == []
    items = Flp.parse(out.read_bytes()).playlist_items()
    end_needed = max(it["position"] + it["length"] for it in items)
    assert ver["end_marker_ticks"] == end_needed
    assert any(p.get("sf2") == "/sf2/sub.sf2" for p in ver["plugins"])

    # Empty playlist & empty patterns report clear warnings
    empty_proj = Flp.parse(template(clips=0))
    empty_proj.put_pattern(1, [], "Empty")
    empty_ver = empty_proj.verify()
    assert any("no arrangement clips" in w for w in empty_ver["warnings"])
    assert any("0 notes" in w for w in empty_ver["warnings"])


def test_fsc_zip_fl26_88b_and_registry_version_sorting(tmp_path, monkeypatch):
    import zipfile

    from fl_mcp import paths

    # 1. .fsc roundtrip
    fsc_path = tmp_path / "melody.fsc"
    flp.write_fsc(fsc_path, [[60, 0.0, 1.0, 100], [64, 1.0, 0.5, 90]], ppq=96)
    score = flp.read_fsc(fsc_path)
    assert score["ppq"] == 96 and len(score["notes"]) == 2
    assert score["notes"][0][:3] == [60, 0.0, 1.0]

    # 2. .zip Zipped Loop Package via Flp.open
    zip_path = tmp_path / "loop.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("project.flp", template(clips=1))
    opened = Flp.open(zip_path)
    assert len(opened.playlist_items()) == 1

    # 3. _text() ASCII vs UTF-16LE heuristic
    assert flp._text(b"Lead\x00") == "Lead"
    assert flp._text("Bass".encode("utf-16-le") + b"\x00\x00") == "Bass"

    # 4. FL 26 88-byte playlist & dynamic 500-insert cap
    raw88 = template(version="26.0.0", clips=0)
    p26 = Flp.parse(raw88)
    assert p26._max_insert() == 500
    assert p26._record_size(b"\x00" * 88) == 88
    p26.set_playlist([(0, 1, 96, 1)], mode="replace", synthesize=True)
    assert len(p26.playlist_items()) == 1
    assert len(p26._playlist_event(0).data) == 88

    # 5. Registry version sorting: FL Studio 26 > FL Studio 25 > FL Studio 9
    assert sorted(
        ["FL Studio 9", "FL Studio 25", "FL Studio 26"],
        key=paths.fl_version_sort_key,
        reverse=True,
    ) == ["FL Studio 26", "FL Studio 25", "FL Studio 9"]


def _hand_written():
    """The faults of the starter templates of earlier versions, which FL opens as silence."""
    p = Flp.parse(template(sampler=True))
    first = next(i for i, e in enumerate(p.events) if e.id == flp.NEW_ARR)
    p.events[first] = Event(flp.NEW_ARR, struct.pack("<H", 1))
    p.events[first + 1 : first + 1] = [Event(flp.CHAN_NAME, txt("Arrangement"))]
    second = next(i for i, e in enumerate(p.events) if e.id == flp.NEW_ARR and i > first)
    p.events[second] = Event(flp.NEW_ARR, struct.pack("<H", 2))
    for e in p.events:
        if e.id == flp.CHAN_PARAMS:
            e.data, e.raw = bytes(158), None
    return Flp.parse(p.dumps())


def test_a_template_fl_would_open_as_silence_is_mended():
    p = _hand_written()
    said = " ".join(p.verify()["warnings"])
    assert "FL opens an empty playlist" in said and "1 Sampler channels have blank" in said
    done = p.mend()
    assert len(done) == 4 and p.mend() == []
    again = Flp.parse(p.dumps())
    arrs = [i for i, e in enumerate(again.events) if e.id == flp.NEW_ARR]
    assert [struct.unpack("<H", again.events[i].data)[0] for i in arrs] == [0, 2]
    assert again.events[arrs[0] + 1].id == flp.ARR_NAME
    assert [e.data for e in again.events if e.id == flp.CHAN_PARAMS] == [flp.SAMPLER_DEFAULTS]
    said = " ".join(again.verify()["warnings"])
    assert "empty playlist" not in said and "blank" not in said


def test_a_project_without_those_faults_is_not_touched():
    raw = template(sampler=True, inserts=2)
    p = Flp.parse(raw)
    assert p.mend() == [] and p.dumps() == raw
    named = _hand_written()  # a file that says which arrangement is open is FL's own business
    named.events.append(Event(flp.CURRENT_ARR, struct.pack("<H", 1)))
    assert not any("arrangement" in line for line in named.mend())


@pytest.mark.parametrize("version", ["24.2.99.4720", "25.2.5.5319"])
def test_a_channel_on_an_insert_the_mixer_lacks_is_named_and_mended(version):
    p = Flp.parse(template(version=version, sampler=True, inserts=17))
    p.add_sampler("Cymbals", "C:/c.wav", 16)
    route = next(e for e in reversed(p.events) if e.id in (flp.CHAN_ROUTE, flp.CHAN_ROUTE_16))
    route.data, route.raw = (b"\x11" if route.id == flp.CHAN_ROUTE else b"\x11\0"), None
    at = [k for k, e in enumerate(p.events) if e.id == flp.INSERT_FLAGS][17]
    p.events.insert(at, Event(flp.INSERT_NAME, flp._utf16("Cymbals")))
    shape = {n: [e.id for e in _insert_events(p, n)] for n in (16, 17)}
    said = "channels play into mixer inserts the project does not have (0..16): 17"
    assert said in p.verify()["warnings"]
    assert p.mend() == ["the mixer got its inserts after 16, which channels play into"]
    p = Flp.parse(p.dumps())
    assert p.last_insert() == 17 and p.mend() == [] and said not in p.verify()["warnings"]
    names = {n: flp._text(e.data) for n, e in p.insert_names().items()}
    assert names == {17: "Cymbals"}, "what the file says of the insert stays with it"
    for n, flags, plays in ((17, 0x4C, 1), (18, 0x0C, 0)):
        own = {e.id: e.data for e in _insert_events(p, n)}
        assert [e.id for e in _insert_events(p, n)] == shape[n - 1], "as FL writes these two"
        assert own[flp.INSERT_FLAGS][4] == flags and own.get(flp.INSERT_ROUTES, b"\0")[0] == plays
    old = Flp.parse(template(inserts=126))
    assert old.last_insert() == 125 and old.add_inserts(200) is False
    only = Flp.parse(template(version=version, inserts=1))
    first, *_, end = [k for k, e in enumerate(only.events) if e.id == flp.INSERT_OUTPUT]
    del only.events[first + 1 : end + 1]
    assert only.last_insert() == 0 and only.add_inserts(5) is False, "nothing but the master"


def test_names_and_colours_of_a_hand_written_project_reach_fl():
    """Measured on FL 25.2.5: a channel without the generator bit is called after its sample, and a
    project without insert blocks has no mixer names."""
    p = Flp.parse(template(sampler=True))
    start, _ = p._channel_spans()[0]
    p.events.insert(start + 3, Event(flp.PLUGIN_FLAGS, bytes(52)))
    assert p.rename_insert(3, "Bass") is False
    assert len(p.mend()) == 3 and p.mend() == []
    # FL reads a name that stands after the arrangements as the last channel's
    assert flp.CHAN_NAME not in [e.id for e in p.events[p._first_arrangement() :]]
    p.set_insert(3, name="Bass", gain_db=-6, sends={4: 1.0})
    p.set_insert_eq(3, [{"hz": 200, "db": -3}])
    again = Flp.parse(p.dumps())
    flags = next(e for e in again.events if e.id == flp.PLUGIN_FLAGS).data
    assert flags[16] & 0x10 and len(flags) == 52
    assert {n: flp._text(e.data) for n, e in again.insert_names().items()} == {3: "Bass"}
    order = [e.id for e in again.events]
    assert order.count(flp.INSERT_FLAGS) == order.count(flp.INSERT_OUTPUT) == 127
    last = max(k for k, i in enumerate(order) if i == flp.INSERT_OUTPUT)
    assert last < order.index(flp.INIT_EVENTS) < order.index(flp.NEW_ARR)
    # the master is the only one with an audio output, or FL asks for one when it opens the file
    outputs = [e.data for e in again.events if e.id == flp.INSERT_OUTPUT]
    assert outputs[0] == bytes(4) and set(outputs[1:]) == {b"\xff" * 4}


def test_building_on_a_faulty_template_mends_the_copy_and_says_so(tmp_path):
    src = tmp_path / "t.flp"
    raw = _hand_written().dumps()
    src.write_bytes(raw)
    plan = compose("house", seed=3, length="sketch", roles=("kick", "bass"))
    out = build(src, plan, tmp_path / "o.flp")
    assert len(out["mended"]) == 4 and src.read_bytes() == raw
    assert Flp.open(tmp_path / "o.flp").mend() == []
    src.write_bytes(template(sampler=True, inserts=2))
    assert "mended" not in build(src, plan, tmp_path / "o.flp")


def test_clips_on_a_muted_playlist_track_are_reported():
    p = Flp.parse(template(clips=2))
    at = next(i for i, e in enumerate(p.events) if e.id == flp.PLAYLIST) + 1
    tracks = [struct.pack("<I", n) + bytes(8) + bytes([n != 1]) + bytes(53) for n in (1, 2)]
    p.events[at:at] = [Event(flp.TRACK_DATA, data) for data in tracks]
    assert p.muted_tracks() == {1}
    assert any("muted playlist tracks stay silent: 1" in w for w in p.verify()["warnings"])
    p.events[at].data, p.events[at].raw = tracks[1], None
    assert not any("muted" in w for w in p.verify()["warnings"])


def test_stereo_separation_is_written_the_way_fl_counts_it():
    """Rendered by FL Studio 25.2.5: 64 is mono, -64 doubles the side, -512 makes it 9 times."""
    raws = [flp.stereo_raw(v) for v in (-1, -0.5, 0, 0.08, 0.5, 1, 3, -3)]
    assert raws == [64, 32, 0, -5, -32, -64, -64, 64]
    p = Flp.parse(template(version="25.2.5.5319"))
    p.set_mixer_stereo(1, 0.5)
    p.set_insert(3, stereo=-1.0)
    records = {k: v for _, k, v in struct.iter_unpack("<IIi", p.first(flp.INIT_EVENTS).data)}
    assert records == {0x70401FC2: -32, 0x70C01FC2: 64}


def test_an_older_project_gets_the_mixer_ids_of_its_version():
    """FL moved them from 0x2000 to 0x7000 in 24.2.99; under the other ones it finds no level."""
    lane = {0x7040 << 16 | 0x1FC0: [(0, 12800)], flp.REC_TEMPO: [(0, 120000)]}
    for version, first in (("21.0.3.3517", 0x2040), ("24.2.99.1", 0x7040), ("26.0.0.1", 0x7040)):
        p = Flp.parse(template(version=version, wide=True, sampler=True, inserts=3))
        p.set_insert(1, gain_db=-6.0, pan=0.5)
        p = Flp.parse(p.dumps())
        ids = {k >> 16 for _, k, _ in struct.iter_unpack("<IIi", p.first(flp.INIT_EVENTS).data)}
        assert ids == {first}
        assert flpdiff._mixer(p)[1]["pan"] == 0.5
        p.set_automation(lane)
        assert {row["id"] >> 16 for row in p.automation()} == {first, flp.REC_TEMPO >> 16}
        assert {row["target"] for row in p.automation()} == {"insert:1:vol", "tempo"}


def test_an_insert_the_mixer_does_not_have_is_refused():
    p = Flp.parse(template(version="25.2.5.5319", inserts=3))
    with pytest.raises(FlpError, match=r"insert 9 is not in the project \(0\.\.\d+\)"):
        p.set_insert(9, gain_db=-3.0)
    assert flp.automation_target("insert:1:stereo")[1](1.0) == -64


def _clips(p, kind="<IHHIHH"):
    data = p._playlist_event(0).data
    size = p._record_size(data)
    return [data[k : k + size] for k in range(0, len(data), size)]


def test_audio_clips_are_placed_cut_and_audible():
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    p.events[next(i for i, e in enumerate(p.events) if e.id == flp.PLAYLIST)].data = b""
    p.set_tempo(90)
    iid = p.add_audio_clip("C:/s/Vocal take.wav", 144, 216, 2, insert=4, gain_db=-6, offset_s=1.0)
    again = Flp.parse(p.dumps())
    made = next(c for c in again.channels() if c.iid == iid)
    assert (made.name, made.kind) == ("Vocal take", "audio") and again.song_mode is True
    assert again.playlist_items()[-1] == {
        "position": 144, "channel": iid, "kind": "channel", "length": 216, "track": 2,
    }  # fmt: skip
    [rec] = _clips(again)
    assert len(rec) == 80 and struct.unpack_from("<ff", rec, 24) == (1000.0, 2500.0)
    assert struct.unpack_from("<f", rec, flp.CLIP_GAIN_AT)[0] == pytest.approx(0.501, abs=1e-3)
    assert again.silence_causes() == []
    s, e = again._channel_spans()[iid]
    params = next(x.data for x in again.events[s:e] if x.id == flp.CHAN_PARAMS)
    assert params == flp.AUDIO_CLIP_DEFAULTS

    dead = bytearray(rec)
    struct.pack_into("<f", dead, flp.CLIP_GAIN_AT, 0.0)
    ev = again._playlist_event(0)
    ev.data, ev.raw = bytes(dead), None
    assert again.silence_causes() == ["1 audio clips have a gain of 0 and play silence"]


def test_audio_clips_say_what_they_cannot_do():
    p = Flp.parse(template(sampler=True))
    before = p.dumps()
    with pytest.raises(FlpError, match="FL Studio 21 or newer"):
        p.add_audio_clip("a.wav", 0, 96, 1, gain_db=-3)
    for bad in ((-1, 96, 1), (0, 0, 1), (0, 96, 0), (0, 96, 501)):
        with pytest.raises(FlpError):
            p.add_audio_clip("a.wav", *bad)
    assert p.dumps() == before
    assert p.add_audio_clip("a.wav", 0, 96, 1) == 4 and len(_clips(p)[0]) == 32
    with pytest.raises(FlpError, match="needs one Sampler channel"):
        Flp.parse(template()).add_audio_clip("a.wav", 0, 96, 1)


def test_new_pattern_clips_do_not_inherit_from_the_first_clip():
    """In 33 of 50 real projects the first record is an audio or automation clip, often cut."""
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    cut = p._playlist_event(0)
    cut.data, cut.raw = flp._clip_record(80, 0, 3, 96, 1, 7, 0.25, (500.0, 900.0)), None
    p.set_playlist([(0, 1, 384, 2), (384, 1, 384, 2)], mode="merge")
    old, *new = _clips(p)
    assert struct.unpack_from("<ff", old, 24) == (500.0, 900.0)
    assert [r[24:32] for r in new] == [b"\xff" * 8] * 2
    assert [struct.unpack_from("<I16xf", r, 32) for r in new] == [(8, 1.0), (9, 1.0)]


def test_a_score_takes_audio_files_beside_or_instead_of_notes(tmp_path):
    import wave

    with wave.open(str(tmp_path / "take.wav"), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(8000)
        fh.writeframes(bytes(2 * 8000 * 3))
    src = tmp_path / "t.flp"
    src.write_bytes(template(sampler=True))
    take = str(tmp_path / "take.wav")
    score = {
        "tempo": 120,
        "time_unit": "beats",
        "audio": [
            {"wav": take, "start": 4, "insert": 2},
            {"wav": take, "start": 12, "length": 2, "insert": 2, "name": "Tail"},
            {"wav": take, "start": 0, "length": 4, "insert": 3, "offset_s": 0.5},
        ],
    }
    out = flp.build_from_score(src, score, tmp_path / "o.flp")
    ticks = [c["ticks"] for c in out["audio"]]
    assert ticks == [[384, 960], [1152, 1344], [0, 384]] and out["end_ticks"] == 1344
    assert [c["track"] for c in out["audio"]] == [2, 2, 3]
    made = Flp.open(tmp_path / "o.flp")
    assert len(made.playlist_items()) == 3 and made.verify()["end_marker_ticks"] == 1344
    (tmp_path / "odd.wav").write_bytes(b"not a wave file")
    for spec, says in (
        ({"wav": str(tmp_path / "none.wav"), "length": 4}, "no audio file at"),
        ({"wav": str(tmp_path / "odd.wav")}, "pass length"),
        ({"wav": take, "offset_s": 3.0}, r"offset_s 3 is past the end .*3\.00 s"),
        ({"wav": take, "offset_s": 5.0, "length": 4}, "past the end"),
    ):
        with pytest.raises(FlpError, match=says):
            flp.build_from_score(src, {"audio": [spec]}, tmp_path / "o.flp")
    with pytest.raises(FlpError, match="one file in 'audio'"):
        flp.build_from_score(src, {}, tmp_path / "o.flp")


def test_sample_paths_are_written_in_full(tmp_path, monkeypatch):
    """FL looks for a relative path elsewhere, and the audit skips it."""
    import wave

    with wave.open(str(tmp_path / "take.wav"), "wb") as fh:
        fh.setparams((1, 2, 8000, 8000, "NONE", ""))
        fh.writeframes(bytes(2 * 8000))
    src = tmp_path / "t.flp"
    src.write_bytes(template(sampler=True))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    factory = "%FLStudioFactoryData%/Data/Patches/Packs/Kick.wav"
    score = {
        "channels": [
            {"id": "a", "kind": "wav", "wav": "take.wav", "events": [[0, 1, 60]]},
            {"id": "b", "kind": "wav", "wav": factory, "events": [[0, 1, 60]]},
        ],
        "audio": [{"wav": "take.wav"}, {"wav": "~/take.wav", "length": 1}],
    }
    flp.build_from_score(src, score, tmp_path / "o.flp")
    events = Flp.open(tmp_path / "o.flp").events
    made = [flp._text(e.data) for e in events if e.id == flp.SAMPLE_PATH][-4:]
    full = str(tmp_path / "take.wav")
    assert made == [full, factory, full, full]


def test_an_audio_clip_leaves_the_sound_of_its_seed_channel_behind():
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    seed = next(c.iid for c in p.channels() if c.kind == "sampler")
    s, e = p._channel_spans()[seed]
    block = [x for x in p.events[s:e] if x.id not in flp._NEW_CHANNEL]
    odd = [
        Event(eid, bytes([7]) * len(data))
        for eid, values in flp._NEW_CHANNEL.items()
        for data in values
    ]
    p.events[s:e] = [*block, *odd, Event(209, b"another size")]
    p.set_channel_enabled(seed, False)
    p = Flp.parse(p.dumps())
    plain = p.add_audio_clip("a.wav", 0, 96, 1)
    loud = p.add_audio_clip("a.wav", 96, 96, 1, volume=1.0, pan=-1.0)

    def values(iid):
        s, e = p._channel_spans()[iid]
        return [(x.id, x.data) for x in p.events[s:e] if x.id in flp._NEW_CHANNEL]

    fresh = [(eid, data) for eid, row in flp._NEW_CHANNEL.items() for data in row]
    assert values(plain) == [*fresh, (209, b"another size")]
    assert dict(values(loud))[flp.CHAN_LEVELS][:8] == struct.pack("<II", 0, 12800)
    assert dict(values(seed))[flp.CHAN_ENABLED] == b"\x00"


def test_a_muted_clip_is_named_and_does_not_mute_new_ones():
    """Rendered in FL 25.2.5: of ten flag values, those with 0x2000 were silent."""
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    ev = p._playlist_event(0)
    first = bytearray(ev.data)
    for flags, muted in ((0x3040, True), (0x2040, True), (0x8040, False), (0x40, False)):
        struct.pack_into("<H", first, flp.CLIP_FLAGS_AT, flags)
        ev.data, ev.raw = bytes(first), None
        causes = ["1 playlist clips are muted and stay silent"] if muted else []
        assert p.silence_causes() == causes
    struct.pack_into("<H", first, flp.CLIP_FLAGS_AT, 0x3040)
    ev.data, ev.raw = bytes(first), None
    p.set_playlist([(0, 1, 384, 2), (384, 1, 384, 2)], mode="replace")
    assert [r[18:20] for r in _clips(p)] == [b"\x40\x00"] * 2 and p.silence_causes() == []


def test_every_clip_has_its_own_number():
    """FL gives each clip its own: so in 63 of 80 projects, the others were written by FL-MCP."""
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    p.set_playlist([(0, 1, 384, 2), (384, 1, 384, 2)])
    p.add_audio_clip("a.wav", 0, 96, 3)
    p.set_playlist([(0, 1, 384, 4)], mode="merge")
    numbers = [struct.unpack_from("<I", r, 32)[0] for r in _clips(p)]
    assert len(numbers) == 5 and len(set(numbers)) == 5


def test_an_audio_clip_can_be_silent():
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    p.add_audio_clip("a.wav", 0, 96, 3, gain_db=float("-inf"))
    assert struct.unpack_from("<f", _clips(p)[-1], flp.CLIP_GAIN_AT) == (0.0,)
    assert p.silence_causes() == ["1 audio clips have a gain of 0 and play silence"]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"gain_db": float("nan")}, "gain of an audio clip must be a number"),
        ({"offset_s": float("nan")}, "offset_s >= 0"),
        ({"offset_s": float("inf")}, "offset_s >= 0"),
        ({"seconds": -2}, "must be above 0"),
        ({"seconds": 0}, "must be above 0"),
        ({"seconds": float("nan")}, "must be above 0"),
    ],
)
def test_an_audio_clip_refuses_what_is_no_length_or_gain(values, message):
    p = Flp.parse(template(version="25.2.5.5319", wide=True, sampler=True))
    before = p.dumps()
    with pytest.raises(FlpError, match=message):
        p.add_audio_clip("a.wav", 0, 96, 1, **values)
    assert p.dumps() == before


def test_audio_clips_follow_a_tempo_change(tmp_path):
    """FL cuts an audio clip by its span in milliseconds, whatever the tempo does."""
    import wave

    take = str(tmp_path / "take.wav")
    with wave.open(take, "wb") as fh:
        fh.setparams((1, 2, 8000, 8000 * 3, "NONE", ""))
        fh.writeframes(bytes(2 * 8000 * 3))
    src = tmp_path / "t.flp"
    src.write_bytes(template(version="25.2.5.5319", wide=True, sampler=True))
    audio = [{"wav": take, "start": 2}, {"wav": take, "start": 2, "length": 4}]
    steps = [[0, 120], [4, 60]]
    ways = (
        {"tempo_map": steps},
        {"automation": [{"target": "tempo", "points": steps, "curve": "hold"}]},
    )
    for way in ways:
        score = {"tempo": 120, "time_unit": "beats", "audio": audio, **way}
        out = flp.build_from_score(src, score, tmp_path / "o.flp")
        # beats 2 to 4 last one second, each beat after that lasts another
        assert [c["ticks"] for c in out["audio"]] == [[192, 576], [192, 576]]
        spans = [struct.unpack_from("<ff", r, 24) for r in _clips(Flp.open(tmp_path / "o.flp"))]
        assert spans.count((0.0, 3000.0)) == 2


def _insert_events(p, insert):
    at = [i for i, e in enumerate(p.events) if e.id == flp.INSERT_FLAGS]
    end = next(i for i in range(at[insert], len(p.events)) if p.events[i].id == flp.INSERT_OUTPUT)
    return p.events[at[insert] : end]


def test_an_eq_and_a_compressor_say_what_was_measured_in_fl():
    """Rendered in FL 25: gains, corners and slopes within 0.1 dB, reduction within 0.1 dB."""
    state = flp.eq2_state(
        [
            {"hz": 80, "type": "high_pass", "slope": 24},
            {"hz": 632.46, "db": -4.5, "octaves": 2},
            {"hz": 9000, "db": 3, "type": "high_shelf"},
        ]
    )
    v = struct.unpack("<88i", state[:352])
    assert len(state) == 354 and v[0] == 8 and v[1:37] == v[37:73]
    assert v[1:4] == (0, -450, 300) and v[4:8] == (0, 0, 0, 0)
    assert v[8] == 13152 and v[9] == 32768  # 632 Hz is the middle of 20 Hz to 20 kHz
    assert v[16] == 25412  # two octaves: what FL gives a new band
    assert v[22:25] == (3, 6, 7) and v[29:32] == (-1, 0, 0)
    comp = flp.compressor_state(threshold_db=-20, ratio=4, attack_ms=1, release_ms=50, knee="hard")
    assert struct.unpack("<9i", comp) == (3, -200, 40, 0, 10, 50, 0, 1, 0)

    for bands, message in (
        ([], "1 to 7 bands"),
        ([{"hz": 100}] * 8, "1 to 7 bands"),
        ([{"freq": 100, "db": 3}], "needs 'hz' and takes only db, hz, octaves, slope, type"),
        ([{"hz": 100, "type": "bell"}], "must be one of low_pass, high_pass"),
        ([{"hz": 5, "db": 3}], "EQ hz must be a number from 20 to 20000"),
        ([{"hz": 100}], r"EQ band 1 \(peak\) needs 'db'"),
        ([{"hz": 100, "db": "loud"}], "EQ db must be a number"),
        ([{"hz": 100, "type": "low_pass", "slope": 18}], "slope must be 12, 24, 36 or 48"),
        ([{"hz": 100, "type": "low_pass", "db": 3}], "has no db"),
    ):
        with pytest.raises(FlpError, match=message):
            flp.eq2_state(bands)
    with pytest.raises(FlpError, match="ratio must be a number from 1 to 30"):
        flp.compressor_state(threshold_db=-20, ratio=0.5)


def one_slot():
    """A project as FL 26.2 writes it, with inserts that have a single effect slot."""
    p = Flp.parse(template(version="26.1.99.5772", inserts=4, sampler=True))
    for k in reversed(range(len(p.events))):
        e = p.events[k]
        if e.id == flp.INSERT_FLAGS:
            p.events.insert(k + 1, Event(flp.INSERT_SLOTS, b"\x01"))
        elif e.id == flp.SLOT_END and e.data != b"\0\0":
            del p.events[k]
    return Flp.parse(p.dumps())


def slots_of(p, insert):
    """How many slots an insert says it has, and the numbers of those it has."""
    block = _insert_events(p, insert)
    said = [e.data[0] for e in block if e.id == flp.INSERT_SLOTS]
    return said, [struct.unpack("<H", e.data)[0] for e in block if e.id == flp.SLOT_END]


def test_an_insert_of_fl_26_with_one_slot_gets_ten_when_an_effect_needs_them():
    p = one_slot()
    assert slots_of(p, 2) == ([1], [0])
    for n in range(3):
        assert p.set_insert_effect(2, f"Effect {n}", b"x") == n
    back = Flp.parse(p.dumps())
    assert slots_of(back, 2) == ([10], list(range(10)))
    assert slots_of(back, 1) == ([1], [0])  # the others stay as they were
    assert [s for _, s in back.free_slots(2)] == list(range(3, 10))


def test_looking_for_free_slots_changes_nothing():
    p = one_slot()
    before = p.dumps()
    assert [s for _, s in p.free_slots(2)] == list(range(10))
    assert p.dumps() == before
    p.fill_slot(2, 4, "Effect", b"x")
    back = Flp.parse(p.dumps())
    assert slots_of(back, 2) == ([10], list(range(10)))
    assert [s for _, s in back.free_slots(2)] == [0, 1, 2, 3, 5, 6, 7, 8, 9]


@pytest.mark.parametrize(
    "version, spell",
    [("11.1.1", "cp1252"), ("12.5.0.59", "utf-16le"), ("26.1.99.5772", "utf-16le")],
)
def test_names_and_paths_are_spelled_as_the_version_of_the_project_does(version, spell):
    p = Flp.parse(template(version=version, sampler=True))
    p.add_sampler("Hit", "C:/x/hit.wav", 0, (1, 2, 3))
    p.put_pattern(9, [note_record(0, 24, 60, 0, 90)], "Verse")
    p.add_marker(384, "Drop")
    back = Flp.parse(p.dumps())
    texts = {e.data for e in back.events if e.id >= 192}
    for name in ("Hit", "Verse", "Drop"):
        assert f"{name}\0".encode(spell) in texts
    path = next(e.data for e in reversed(back.events) if e.id == flp.SAMPLE_PATH)
    assert path.decode(spell).rstrip("\0").endswith("hit.wav")
    assert back.version == version and back.dumps() == p.dumps()


def test_a_path_an_old_project_cannot_spell_is_refused():
    p = Flp.parse(template(version="11.1.1", sampler=True))
    p.add_sampler("Hit", "C:/\u015fark\u0131/hit.wav", 0, (1, 2, 3))
    with pytest.raises(FlpError, match="save it once in a newer FL Studio"):
        p.dumps()


def test_a_sound_of_an_old_project_is_spelled_anew_in_a_new_one(tmp_path):
    old = Flp.parse(template(version="11.1.1", channels=("Harmor", "Bass")))
    for e in old.events:
        e.raw = None
    (tmp_path / "old.flp").write_bytes(old.dumps())
    assert b"Harmor\0" in old.dumps()
    p = Flp.parse(template(version="26.1.99.5772", inserts=3))
    graft.channel(p, f"{tmp_path / 'old.flp'}#0", graft.Donors(), "Lead", 1)
    assert b"Harmor\0" not in p.dumps() and "Harmor\0".encode("utf-16le") in p.dumps()


def second_shown(**kw):
    """A project that FL opens with its second arrangement, which is empty."""
    p = Flp.parse(template(version="25.2.5.5319", inserts=3, sampler=True, **kw))
    p.events.append(Event(flp.CURRENT_ARR, b"\x01\x00"))
    p = Flp.parse(p.dumps())
    assert p.current_arrangement() == 1
    return p


def test_clips_and_markers_go_into_the_arrangement_fl_opens():
    p = second_shown()
    first = p.playlist_items(0)
    pattern = next(iter(p.patterns()))
    p.set_playlist([(0, pattern, 768, 3)], mode="replace", synthesize=True)
    p.add_audio_clip("C:/a.wav", 384, 384, 4)
    p.add_marker(384, "Drop")
    p.set_end_marker(1152)
    back = Flp.parse(p.dumps())
    assert back.playlist_items(0) == first and back.markers(0) == []
    assert [c["position"] for c in back.playlist_items(1)] == [0, 384]
    assert [m["name"] for m in back.markers(1)] == ["Drop", "end"]


def test_a_check_looks_at_the_arrangement_fl_opens():
    p = second_shown()
    assert p.playlist_items(0) and p.verify()["playlist_items"] == 0
    assert p.summary()["playlist_items"] == 0
    pattern = next(iter(p.patterns()))
    p.set_playlist([(0, pattern, 4 * 4 * p.ppq, 3)], mode="replace", synthesize=True)
    assert p.verify()["bars"] == 4.0 and p.summary()["playlist_items"] == 1


def before_arrangements(version, slots=True):
    """A project as FL 12 and older wrote it: no arrangements, so the playlist, its tracks and
    the mixer follow the last channel. FL 11 has no events for empty effect slots either."""
    p = Flp.parse(template(version=version, inserts=3, sampler=True))
    gone = {flp.NEW_ARR, 241} | (set() if slots else {flp.SLOT_END})
    p.events = [e for e in p.events if e.id not in gone]
    second = [k for k, e in enumerate(p.events) if e.id == flp.PLAYLIST][1:]
    p.events = [e for k, e in enumerate(p.events) if k not in second]
    return Flp.parse(p.dumps())


def test_a_copy_of_the_last_channel_of_an_old_project_leaves_the_mixer_out():
    p = before_arrangements("12.3.0.72")
    last = max(c.iid for c in p.channels())
    start, stop = p._channel_spans()[last]
    held = {e.id for e in p.events[start:stop]}
    assert not held & {flp.PLAYLIST, flp.TRACK_DATA, flp.INSERT_FLAGS, flp.INIT_EVENTS}
    inserts = p.last_insert()
    p.add_sampler("New", "C:/new.wav", 1)
    back = Flp.parse(p.dumps())
    assert back.last_insert() == inserts
    assert sum(e.id == flp.PLAYLIST for e in back.events) == 1
    assert "New" in {c.name for c in back.channels()}


def test_an_effect_in_a_project_of_fl_11_says_why_it_cannot_be_written():
    p = before_arrangements("11.0.3", slots=False)
    with pytest.raises(FlpError, match="saved by FL Studio 11.0.3.*save it once in a newer"):
        p.set_insert_eq(1, [{"hz": 300, "db": -2}])


def test_an_old_project_with_an_empty_playlist_has_no_event_for_it():
    """FL 11.1.1 wrote its 53 render tests without event 233; where there are clips, the event
    stands right before the tracks."""
    p = Flp.parse(template(version="11.1.1", sampler=True))
    p.events = [e for e in p.events if e.id not in (flp.PLAYLIST, flp.NEW_ARR, 241)]
    if p.first(flp.TRACK_DATA) is None:
        p.events.append(Event(flp.TRACK_DATA, struct.pack("<I", 1) + bytes(62)))
    raw = p.dumps()
    p = Flp.parse(raw)
    assert p.dumps() == raw
    assert p.playlist_items() == [] and p.markers() == [] and p.muted_tracks() is not None
    assert p.verify()["bars"] == 0
    pattern = next(iter(p.patterns()))
    assert p.set_playlist([(0, pattern, 384, 1)], mode="replace") == 1
    back = Flp.parse(p.dumps())
    assert [c["pattern"] for c in back.playlist_items()] == [pattern]
    ids = [e.id for e in back.events]
    assert ids.index(flp.TRACK_DATA) == ids.index(flp.PLAYLIST) + 1


def test_new_inserts_of_an_fl_26_project_say_how_many_slots_they_have():
    p = one_slot()
    have = p.last_insert()
    assert p.add_inserts(have + 3)
    for insert in range(have + 4):
        said, slots = slots_of(p, insert)
        assert said == [len(slots)], insert


def test_an_effect_takes_the_first_free_slot_and_is_changed_after_that():
    p = Flp.parse(template(version="25.2.5.5319", inserts=3))
    before = [e.encode() for e in _insert_events(p, 1)]
    assert p.set_insert_eq(2, [{"hz": 100, "db": 1}]) == 0
    assert p.set_insert_compressor(2, threshold_db=-10, ratio=2) == 1
    assert p.set_insert_eq(2, [{"hz": 100, "db": 2}]) == 0
    p = Flp.parse(p.dumps())
    assert [e.encode() for e in _insert_events(p, 1)] == before
    own = _insert_events(p, 2)
    assert [e.id for e in own[1:16]] == [*(201, 212, 155, 128, 41, 213, 98) * 2, 98]
    assert struct.unpack_from("<3I", own[9].data) == (2, 1, 2)  # insert, slot, effect
    assert struct.unpack_from("<2i", own[6].data) == (8, 200)
    for n in range(8):
        p.set_insert_effect(2, f"Effect {n}", b"")
    with pytest.raises(FlpError, match="no free effect slot"):
        p.set_insert_effect(2, "One more", b"")
    with pytest.raises(FlpError, match="insert 3 is not in the project"):
        p.set_insert_eq(3, [{"hz": 100, "db": 1}])


def test_a_send_opens_its_route():
    """A level without the route is silence in FL; 1 plays the target at 0 dB (+6.0 dB in all)."""
    p = Flp.parse(template(inserts=6))
    p.set_insert(1, sends={5: 0.5})
    p.set_mixer_send(1, 3, 1.0)
    p.events.remove(next(e for e in _insert_events(p, 2) if e.id == flp.INSERT_ROUTES))
    p.set_mixer_send(2, 4, 1.0)
    routes = [
        next((e.data for e in _insert_events(p, n) if e.id == flp.INSERT_ROUTES), None)
        for n in range(4)
    ]
    assert routes == [None, b"\x01\0\0\x01\0\x01", b"\x01\0\0\0\x01", b"\x01"]
    for source, target in ((0, 2), (2, 2), (2, 6)):
        with pytest.raises(FlpError, match="cannot send mixer insert"):
            p.set_mixer_send(source, target, 1.0)


def test_a_score_sets_up_eq_compressor_send_and_reverb(tmp_path):
    src = tmp_path / "t.flp"
    src.write_bytes(template(version="25.2.5.5319", sampler=True, inserts=6))
    comp = {"threshold_db": -18, "ratio": 3}
    score = {
        "channels": [
            {"id": "a", "kind": "wav", "wav": "a.wav", "insert": 1, "events": [[0, 1, 60]]}
        ],
        "inserts": {"1": {"eq": [{"hz": 300, "db": -3}], "comp": comp, "sends": {"5": 0.6}}},
        "hall": {
            "insert": 5,
            "decay_s": 2.4,
            "lowcut_hz": 180,
            "predelay_ms": 25,
            "damping_hz": 6000,
        },
    }
    flp.build_from_score(src, score, tmp_path / "o.flp")
    made = Flp.open(tmp_path / "o.flp")
    names = [flp._text(e.data) for e in _insert_events(made, 1) if e.id == flp.PLUGIN_NAME]
    assert names == [flp.EQ2_NAME, flp.COMP_NAME]
    hall = next(e.data for e in _insert_events(made, 5) if e.id == flp.PLUGIN_PARAMS)
    v = struct.unpack("<16i", hall[:64])
    assert (v[1], v[3], v[6], v[7], v[11], v[13]) == (180, 10, 24, 60, 0, 147)

    del score["hall"]["insert"]
    with pytest.raises(FlpError, match="no Fruity Reeverb 2 for 'hall': add 'insert'"):
        flp.build_from_score(src, score, tmp_path / "o.flp")
    score["inserts"]["1"]["comp"] = {"thresh": -18}
    with pytest.raises(FlpError, match="comp of insert 1 needs threshold_db and ratio"):
        flp.build_from_score(src, score, tmp_path / "o.flp")


def test_a_channel_can_be_switched_off(tmp_path):
    p = Flp.parse(template(sampler=True))
    p.set_channel_enabled(3, False)
    s, e = Flp.parse(p.dumps())._channel_spans()[3]
    assert [x.data for x in p.events[s:e] if x.id == flp.CHAN_ENABLED] == [b"\x00"]
    with pytest.raises(FlpError, match="not found"):
        p.set_channel_enabled(99, True)


def test_a_new_channel_is_on_though_the_one_it_is_made_after_is_off(tmp_path):
    """A template keeps its Sampler switched off, so that it does not click. Every channel made
    after it was off as well: the render was silent, without a word about it."""
    donor = Flp.parse(template(version="25.2.5.5319", sampler=True))
    donor.set_channel_enabled(3, False)
    p = Flp.parse(donor.dumps())
    made = [
        p.add_sampler("Kick", "/s/k.wav", insert=1),
        p.add_sampler_from_donor(donor, "Snare", "/s/s.wav", insert=2),
        p.add_audio_clip("a.wav", 0, 96, 1),
    ]
    p = Flp.parse(p.dumps())
    spans = p._channel_spans()
    assert [p._is_on(*spans[iid]) for iid in [3, *made]] == [False, True, True, True]


def test_a_new_sampler_leaves_the_arpeggio_and_the_root_note_of_its_seed_behind():
    raw = template(version="25.2.5.5319", sampler=True)
    for size in (125, 168):  # FL 20 writes a shorter event
        p = Flp.parse(raw)
        start, end = p._channel_spans()[3]
        p.events[start:end] = [
            Event(flp.CHAN_PARAMS, bytes([9]) * size) if e.id == flp.CHAN_PARAMS else e
            for e in p.events[start:end]
        ]
        if not any(e.id == flp.CHAN_PARAMS for e in p.events[start:end]):
            p.events.insert(end, Event(flp.CHAN_PARAMS, bytes([9]) * size))
        made = p.add_sampler("Kick", "/s/k.wav")
        states = [e.data for e in p.events[slice(*p._channel_spans()[made])] if e.id == 215]
        assert states == [flp.SAMPLER_DEFAULTS[:size]]


def test_a_channel_that_is_off_but_has_notes_is_named():
    p = Flp.parse(template(sampler=True))
    p.set_channel_enabled(3, False)
    assert p.silence_causes() == []  # it has no notes
    p.set_channel_enabled(0, False)
    assert p.silence_causes() == ["switched-off channels stay silent: Kick"]


def test_bars_and_seconds_follow_the_time_signature_and_the_tempo():
    p = Flp.parse(template(clips=0))
    bar = 4 * p.ppq
    p.set_playlist([(k * bar, 1, bar, 1) for k in range(8)])
    assert p.next_bar(bar + 1) == 2 * bar and p.next_bar(2 * bar) == 2 * bar
    assert p.verify()["bars"] == 8 and p.verify()["duration_s"] == 16.0
    p.add_marker(4 * bar, "waltz", mode=8, ts_num=3, ts_den=4)
    three = 3 * p.ppq
    assert p.next_bar(4 * bar + 1) == 4 * bar + three
    assert p.next_bar(3 * bar + 1) == 4 * bar
    assert p.bars_at(4 * bar + 2 * three) == 6
    assert p.verify()["bars"] == round(4 + 16 / 3, 2)
    p.set_tempo_map([(0, 120.0), (4 * bar, 60.0)])
    assert p.tempo_steps()[-1] == (4 * bar, 60.0)
    # the last note ends one beat into the last bar: 4 bars of 2 s, then 13 beats of 1 s
    assert p.song_seconds() == pytest.approx(8 + 12 + 0.25, abs=0.01)


def test_a_time_signature_fl_cannot_hold_is_refused():
    p = Flp.parse(template(clips=0))
    for num, den in ((17, 8), (0, 4), (4, 3), (4, 32)):
        with pytest.raises(FlpError, match=f"invalid time signature {num}/{den}"):
            p.add_marker(0, "odd", mode=8, ts_num=num, ts_den=den)
    assert p.signatures() == [(0, 4, 4)]


def test_the_length_of_a_song_stops_at_its_end_marker_and_needs_a_playlist():
    p = Flp.parse(template(clips=4))
    p.set_song_mode(True)
    whole = p.song_seconds()
    assert whole == pytest.approx(6 + 0.125)  # three bars and the 24 ticks of the last note
    p.set_end_marker(2 * 4 * p.ppq)
    assert p.song_seconds() == 4.0
    p.set_song_mode(False)
    assert p.song_seconds() is None


def test_the_soundfont_preset_is_looked_for_in_fl_folders_only(monkeypatch, tmp_path):
    """The install folder can be the user's home; walking it took minutes."""
    user, home = tmp_path / "Image-Line" / "FL Studio", tmp_path / "home"
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(user))
    monkeypatch.setattr(flp.paths, "fl_install_dirs", lambda: [home])
    stray = home / "Downloads" / "SoundFont Player.fst"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"")
    assert flp._find_soundfont_fst() is None
    factory = home / "Data" / "Patches" / "Plugin database" / "Generators" / "Misc"
    factory.mkdir(parents=True)
    (factory / "SoundFont Player.fst").write_bytes(b"")
    assert flp._find_soundfont_fst() == factory / "SoundFont Player.fst"
    own = user / "Presets" / "Plugin database" / "Installed" / "Generators"
    own.mkdir(parents=True)
    (own / "Fruity soundfont player.fst").write_bytes(b"")
    assert flp._find_soundfont_fst() == own / "Fruity soundfont player.fst"


def test_a_write_that_fails_keeps_the_old_file(tmp_path, monkeypatch):
    target = tmp_path / "melody.fsc"
    flp.write_fsc(target, [[60, 0.0, 1.0, 100]])
    before = target.read_bytes()

    def refuse(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError):
        flp.write_fsc(target, [[72, 0.0, 2.0, 50]])
    assert target.read_bytes() == before
    assert list(tmp_path.iterdir()) == [target]


def test_zipped_loop_package_is_capped_and_stays_in_its_folder(tmp_path, monkeypatch):
    import zipfile

    project = template(clips=1)
    escape = tmp_path / "escape.zip"
    with zipfile.ZipFile(escape, "w") as zf:
        zf.writestr("../project.flp", project)
    with pytest.raises(FlpError, match="contains no .flp project"):
        Flp.open(escape)

    loop = tmp_path / "loop.zip"
    with zipfile.ZipFile(loop, "w") as zf:
        zf.writestr("project.flp", project)
    monkeypatch.setattr(flp, "MAX_PACKED_PROJECT", len(project) - 1)
    with pytest.raises(FlpError, match="larger than"):
        Flp.open(loop)
    monkeypatch.setattr(flp, "MAX_PACKED_PROJECT", len(project))
    assert len(Flp.open(loop).playlist_items()) == 1
