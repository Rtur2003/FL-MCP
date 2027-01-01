"""Sounds and effect chains taken from other projects and from presets."""

import json
import struct

import pytest

from fl_mcp import flp, graft, library, paths, produce, render, server
from fl_mcp.flp import Event, Flp, FlpError
from tests.flpgen import template, txt
from tests.test_flp import _make_fst

NEW = "25.2.5.5319"


def preset(path, fmt, *events):
    body = b"".join(Event(i, data).encode() for i, data in events)
    head = b"FLhd" + struct.pack("<IHHH", 6, fmt, 1, 96)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + b"FLdt" + struct.pack("<I", len(body)) + body)
    return path


@pytest.fixture
def donor(tmp_path):
    """Kick, 808 Bass and Lead are plugins, 3 is a Sampler; insert 2, "Vox", has three effects."""
    p = Flp.parse(template(version=NEW, sampler=True, inserts=4))
    at = p._channel_spans()[2]
    p.events[at[1] : at[1]] = [
        Event(flp.PLUGIN_PARAMS, b"tuned by ear"),
        Event(flp.CHAN_ROUTE, b"\x02"),
        Event(flp.CHAN_LEVELS, struct.pack("<IIiIII", 6400, 7000, 0, 256, 256, 0)),
        Event(145, struct.pack("<I", 5)),
    ]
    p.rename_insert(2, "Vox")
    p.set_insert_eq(2, [{"hz": 200, "db": -3}])
    p.set_insert_compressor(2, threshold_db=-20, ratio=4)
    p.set_insert_effect(2, "Fruity Reeverb 2", flp.REEVERB2_DEFAULTS)
    p.patch_init_events({(2, flp.SLOT_MIX): 6400}, slot=2)
    p.patch_init_events({(2, graft.SLOT_ON): 0}, slot=1)
    path = tmp_path / "old song.flp"
    path.write_bytes(p.dumps())
    return path


@pytest.fixture
def base(tmp_path):
    path = tmp_path / "base.flp"
    path.write_bytes(template(version=NEW, sampler=True, inserts=4, clips=0))
    return path


def build(base, tmp_path, **score):
    out = tmp_path / "out.flp"
    report = flp.build_from_score(base, {"time_unit": "beats", **score}, out)
    return Flp.open(out), report


def block(p, iid):
    return p.events[slice(*p._channel_spans()[iid])]


def test_a_channel_comes_with_its_plugin_state_and_level(base, donor, tmp_path):
    notes = [[0, 1, 60, 100]]
    p, report = build(
        base,
        tmp_path,
        channels=[
            {"name": "New lead", "preset": f"{donor}#lead", "insert": 3, "events": notes},
            {"name": "Loud", "preset": f"{donor}#2", "insert": 4, "level_db": 0, "events": notes},
        ],
    )
    held = {e.id: e.data for e in block(p, report["channels"]["New lead"])}
    assert held[flp.PLUGIN_PARAMS] == b"tuned by ear" and held[flp.PLUGIN_NAME] == txt("Lead")
    assert held[flp.CHAN_NAME] == txt("New lead") and held[flp.CHAN_ROUTE] == b"\x03"
    assert struct.unpack_from("<II", held[flp.CHAN_LEVELS])[1] == 7000  # as in the old song
    loud = {e.id: e.data for e in block(p, report["channels"]["Loud"])}
    assert struct.unpack_from("<II", loud[flp.CHAN_LEVELS])[1] == 10000


def test_an_insert_comes_with_its_whole_chain_mixes_and_switches(base, donor, tmp_path):
    p, report = build(
        base,
        tmp_path,
        channels=[{"name": "A", "preset": f"{donor}#Lead", "events": [[0, 1, 60]]}],
        inserts={"1": {"fx": [f"{donor}#vox"], "eq": [{"hz": 200, "db": -6}]}},
    )
    names = ["Fruity Parametric EQ 2", "Fruity Compressor", "Fruity Reeverb 2"]
    assert report["effects"] == {"1": names}
    chain = graft.slots(p, 1)
    assert [graft.plugin_name(b) for _, b in chain] == names and [s for s, _ in chain] == [0, 1, 2]
    for slot, held in chain:
        flags = next(e.data for e in held if e.id == flp.PLUGIN_FLAGS)
        assert struct.unpack_from("<II", flags) == (1, slot)
    levels = graft._slot_levels(p)
    assert levels[1, 2, flp.SLOT_MIX] == 6400 and levels[1, 1, graft.SLOT_ON] == 0
    old = graft.slots(Flp.open(donor), 2)
    state = [next(e.data for e in b if e.id == flp.PLUGIN_PARAMS) for _, b in chain]
    assert state[1:] == [
        next(e.data for e in b if e.id == flp.PLUGIN_PARAMS) for _, b in old[1:]
    ]  # and `eq` changes the band of the EQ that came along
    assert struct.unpack_from("<2i", state[0]) == (8, -600)


def test_a_sample_beside_the_old_project_is_named_by_its_full_path(base, donor, tmp_path):
    p = Flp.open(donor)
    iid = p.add_sampler("Hit", "hit.wav")
    donor.write_bytes(p.dumps())
    (tmp_path / "hit.wav").write_bytes(b"RIFF")
    q, report = build(
        base, tmp_path, channels=[{"name": "H", "preset": f"{donor}#Hit", "events": [[0, 1, 60]]}]
    )
    held = {e.id: e.data for e in block(q, report["channels"]["H"])}
    assert flp._text(held[flp.SAMPLE_PATH]) == str(tmp_path / "hit.wav") and iid


def test_presets_of_effects_and_mixer_tracks(base, tmp_path):
    one = tmp_path / "Hall.fst"
    one.write_bytes(_make_fst("Fruity Reeverb 2", "Hall"))
    slot = lambda n: struct.pack("<5I", 0, n, 2, 0, 1) + bytes(32)  # noqa: E731
    level = lambda n, what, v: struct.pack("<IIi", 0, (0x2000 + n) << 16 | what, v)  # noqa: E731
    track = preset(
        tmp_path / "Tape.fst",
        flp.MIXER_FST,
        (199, b"5.3.3\0"),
        (201, b"Fruity WaveShaper\0"),
        (212, slot(0)),
        (213, b"shape"),
        (201, b"Fruity Vocoder\0"),
        (212, slot(4)),
        (213, b"voice"),
        (204, b"\0"),
        (225, level(0, 0x1F01, 128) + level(4, 0x1F01, 51) + level(4, 0x1F00, 1)),
    )
    p = Flp.open(base)
    donors = graft.Donors()
    assert graft.effects(p, 2, str(one), donors) == ["Fruity Reeverb 2"]
    assert graft.effects(p, 2, str(track), donors) == ["Fruity WaveShaper", "Fruity Vocoder"]
    p = Flp.parse(p.dumps())
    chain = graft.slots(p, 2)
    assert [s for s, _ in chain] == [0, 1, 2]
    assert next(e.data for e in chain[2][1] if e.id == flp.PLUGIN_NAME) == txt("Fruity Vocoder")
    assert graft._slot_levels(p)[2, 2, flp.SLOT_MIX] == 5100  # FL counted to 128 then
    with pytest.raises(FlpError, match="mixer track preset"):
        flp.read_fst(track)


def test_a_channel_preset_gives_its_plugin(tmp_path):
    path = preset(
        tmp_path / "Accordeon.fst",
        flp.CHANNEL_FST,
        (64, b"\0\0"),
        (21, b"\x02"),
        (201, b"3x Osc\0"),
        (212, bytes(52)),
        (213, b"osc"),
        (192, b"Accordeon\0"),
    )
    assert (flp.read_fst(path)["plugin"], flp.read_fst(path)["params"]) == ("3x Osc", b"osc")
    clip = preset(tmp_path / "Clip.fst", flp.CHANNEL_FST, (64, b"\0\0"), (21, b"\x05"))
    with pytest.raises(FlpError, match="a Sampler or an automation clip"):
        flp.read_fst(clip)


@pytest.mark.parametrize(
    "part, why",
    [
        ("", "say what to take from"),
        ("#Violin", "no channel with a sound 'Violin'. It has: 0 Kick, 1 808 Bass, 2 Lead"),
        ("#9", "no channel with a sound '9'"),
    ],
)
def test_a_wrong_source_says_what_there_is(donor, base, part, why):
    with pytest.raises(FlpError, match=why):
        graft.channel(Flp.open(base), f"{donor}{part}", graft.Donors(), "X", 1)


def test_wrong_files_and_empty_inserts(donor, base, tmp_path):
    p, donors = Flp.open(base), graft.Donors()
    for source, why in (
        (f"{donor}#1", "has no effects. These have: 2 Vox"),
        (str(tmp_path / "none.fst"), "no such file"),
        ("Serum", "is no source of a sound"),
    ):
        with pytest.raises(FlpError, match=why):
            graft.effects(p, 1, source, donors)
    for _ in range(3):
        graft.effects(p, 1, f"{donor}#Vox", graft.Donors())
    with pytest.raises(FlpError, match="no free effect slot left"):
        graft.effects(p, 1, f"{donor}#Vox", graft.Donors())


def test_two_channels_of_one_name_are_told_apart_by_number(donor, base):
    q = Flp.open(donor)
    name = next(e for e in block(q, 0) if e.id == flp.CHAN_NAME)
    name.data, name.raw = txt("Lead"), None
    donor.write_bytes(q.dumps())
    with pytest.raises(FlpError, match=r"are called 'Lead'.*\(0, 2\)"):
        graft.channel(Flp.open(base), f"{donor}#Lead", graft.Donors(), "X", 1)


def test_inspect_lists_what_can_be_taken(donor):
    parts = produce.inspect_flp(donor)["parts"]
    assert parts["channels"][2] == [2, "Lead", "Lead", 2]
    assert parts["channels"][3] == [3, "Sampler", "Sampler", 0]
    names = ["Fruity Parametric EQ 2", "Fruity Compressor", "Fruity Reeverb 2"]
    assert parts["inserts"] == [[2, "Vox", names]]


@pytest.mark.anyio
async def test_the_library_finds_presets_and_the_sounds_of_projects(donor, tmp_path, monkeypatch):
    user = tmp_path / "FL Studio"
    own = user / "Presets" / "Plugin presets" / "Generators" / "Sytrus" / "Basses" / "Deep.fst"
    own.parent.mkdir(parents=True)
    own.write_bytes(_make_fst("Sytrus", "Deep"))
    install = tmp_path / "app"
    kit = install / "Data" / "Patches" / "Mixer presets" / "Tape.fst"
    kit.parent.mkdir(parents=True)
    kit.write_bytes(b"x")
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "fl_user_dir", lambda: user)
    monkeypatch.setattr(paths, "fl_install_dirs", lambda: [install])
    monkeypatch.setattr(render, "project_dirs", lambda: [donor.parent])
    seen = library.scan()
    assert seen["presets"] == 2 and seen["sounds_in_projects"] == 5
    found = json.loads(await server.fl_library(action="find", role="preset", query="sytrus bass"))
    assert found["rows"] == [["Deep", "Sytrus", "generator", str(own)]]
    found = json.loads(await server.fl_library(action="find", role="preset", query="compressor"))
    ((name, plugin, kind, path),) = found["rows"]
    assert (name, kind, path) == ("Vox", "effect", f"{donor}#Vox") and "Reeverb" in plugin
    found = json.loads(await server.fl_library(action="find", role="preset", query="tape"))
    assert found["rows"][0][:3] == ["Tape", "mixer track", "effect"]
