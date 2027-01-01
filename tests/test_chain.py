"""Plugin knowledge, chain analysis and the mix doctor."""

import json

import pytest
from mcp import Client

from fl_mcp import chain, mixing, plugins_kb, server, units
from tests.test_produce import NAMES, TRACKS

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Fruity Parametric EQ 2", "eq"),
        ("Fruity Limiter", "limiter"),
        ("Fruity Compressor", "comp"),
        ("Maximus", "comp"),
        ("Fruity Reeverb 2", "reverb"),
        ("LuxeVerb", "reverb"),
        ("Fruity Delay 3", "delay"),
        ("Fruity Fast Dist", "drive"),
        ("Fruity Chorus", "mod"),
        ("Fruity Stereo Shaper", "stereo"),
        ("Fruity Love Philter", "filter"),
        ("Fruity Filter", "filter"),
        ("Wave Candy", "meter"),
        ("FabFilter Pro-Q 3", "eq"),
        ("FabFilter Pro-L 2", "limiter"),
        ("FabFilter Pro-C 2", "comp"),
        ("FabFilter Saturn 2", "drive"),
        ("FabFilter Timeless 3", "delay"),
        ("FabFilter Pro-DS", "comp"),
        ("Valhalla VintageVerb", "reverb"),
        ("OTT", "comp"),
        ("Gross Beat", "mod"),
        ("Mystery FX", "other"),
        ("Emphasis", "limiter"),
        ("Pressure", "comp"),
        ("Soundgoodizer", "comp"),
        ("Transmitter", "comp"),
        ("PitchHiker", "pitch"),
    ],
)
def test_plugins_are_classified_by_what_they_do(name, kind):
    assert plugins_kb.classify(name) == kind


def test_the_host_and_the_script_read_value_text_the_same_way(fl):
    texts = [
        "-6.0 dB", "+3.5dB", "2.50 kHz", "440 Hz", "120 ms", "0.50 s", ".5 s", "35%", "4.0:1",
        "L 50%", "R 30%", "-inf dB", "12 st", "0.50", "Off", "", "1.5 oct", "-0.5", "x2", "120 BPM",
        "Info", "Infinite", "+Infinity", "\u221e", "Reinforced 3", "Gain -INF",
        "3:12", "3:20", "1:02:00",
    ]  # fmt: skip
    for text in texts:
        assert units.parse_value(text) == fl.script._parse_text(text), text
    assert units.parse_value("Infinite") is None and units.parse_value("-inf dB") == (-120.0, "db")


def test_instruments_are_recognised_by_name():
    assert plugins_kb.instrument("Sytrus")["name"] == "sytrus"
    assert "bass" in plugins_kb.instrument("Transistor Bass")["role"]
    assert plugins_kb.instrument("Unknown Synth 9000") is None


def test_a_chain_is_compared_with_what_its_role_wants():
    rep = plugins_kb.analyze_chain("bass", [(0, "Fruity Parametric EQ 2")])
    assert rep["missing"] == ["comp"] and rep["order_ok"] and rep["free"] == 9
    assert "Maximus" in rep["add"][0] and rep["why"]
    ok = plugins_kb.analyze_chain("bass", [(0, "Fruity Parametric EQ 2"), (1, "Fruity Compressor")])
    assert ok["missing"] == [] and ok["add"] == []
    backwards = plugins_kb.analyze_chain(
        "master", [(0, "Fruity Limiter"), (1, "Fruity Parametric EQ 2")]
    )
    assert backwards["order_ok"] is False and backwards["missing"] == []
    assert plugins_kb.analyze_chain("master", [])["missing"] == ["limiter"]
    assert plugins_kb.analyze_chain("hat", [])["missing"] == []
    assert plugins_kb.analyze_chain("unheard-of", [])["why"] == ""


def test_settings_find_the_parameter_that_means_it():
    rows = [
        [0, "Gain", 0.5, "3.0 dB"],
        [1, "Comp threshold", 0.6, "-12.0 dB"],
        [2, "Comp ratio", 0.2, "2.0:1"],
        [3, "Attack", 0.1, "10 ms"],
        [4, "Release", 0.3, "100 ms"],
        [5, "Sidechain", 0.0, "Off"],
        [6, "Threshold freq", 0.5, "1.0 kHz"],
    ]
    wants = {"threshold": "-18 dB", "ratio": "4:1", "attack": "20 ms", "release": "150 ms"}
    items, missing = plugins_kb.match_intents(rows, wants)
    assert {(i["p"], i["r"]) for i in items} == {
        (1, "-18 dB"),
        (2, "4:1"),
        (3, "20 ms"),
        (4, "150 ms"),
    }
    assert missing == {}
    items, missing = plugins_kb.match_intents(
        rows, {"ceiling": "-1 dB", "width": "50%", "bogus": "1"}
    )
    assert items == [] and set(missing) == {"ceiling", "width", "bogus"}
    assert missing["bogus"] == "unknown setting"


def test_a_parameter_is_used_once_and_units_must_agree():
    rows = [[0, "Level", 0.5, "-6.0 dB"], [1, "Output level", 0.5, "0.0 dB"]]
    items, _ = plugins_kb.match_intents(rows, {"makeup": "2 dB", "ceiling": "-1 dB"})
    assert [i["p"] for i in items] == [0] or len(items) == 1
    freq = [[0, "Release", 0.5, "2.0 kHz"]]
    assert plugins_kb.match_intents(freq, {"release": "100 ms"})[0] == []


@pytest.fixture
def studio(fl, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setattr(mixing.time, "sleep", lambda _: None)
    f = fl.fake
    f.chans = [f._chan(n, 0) for n in NAMES]
    for c in f.chans:
        c["fx"] = TRACKS.get(c["name"], 0)
    f.tracks[3]["name"] = "Bass"
    f.tracks[3]["slots"] = {0: "Fruity Parametric EQ 2", 1: "Fruity Compressor"}
    f.params[("m", 3, 1)] = [
        ["Gain", 0.5, "db"],
        ["Threshold", 0.7, "db"],
        ["Ratio", 0.2, "ratio"],
        ["Attack", 0.1, "ms"],
        ["Release", 0.3, "ms"],
    ]
    f.tracks[0]["slots"] = {0: "Fruity Limiter"}
    f.params[("m", 0, 0)] = [["Ceiling", 0.9, "db"], ["Gain", 0.5, "db"]]
    f.tracks[1]["name"] = "Kick"
    fl.dir = tmp_path
    return fl


def test_the_inventory_and_targets_follow_the_routing(studio):
    have = chain.inventory(studio.call)
    assert have[3] == [(0, "Fruity Parametric EQ 2"), (1, "Fruity Compressor")]
    assert have[0] == [(0, "Fruity Limiter")]
    pairs = chain.targets(studio.call, None, None, None)
    assert (0, "master") in pairs and (3, "bass") in pairs and (1, "kick") in pairs
    assert chain.targets(studio.call, None, 3, None) == [(3, "bass")]
    assert chain.targets(studio.call, None, 0, None) == [(0, "master")]
    assert chain.targets(studio.call, None, None, "bass") == [(3, "bass")]
    with pytest.raises(ValueError, match="does not exist"):
        chain.targets(studio.call, None, 400, None)


def test_the_role_values_are_applied_to_the_plugins_that_are_there(studio):
    reports = chain.analyze(studio.call, [(3, "bass"), (0, "master")])
    assert reports[0]["missing"] == [] and reports[1]["missing"] == []
    done = chain.apply(studio.call, reports)
    bass = next(d for d in done if d["track"] == 3)
    shown = {name: text for name, text, _ in bass["set"]}
    assert shown["Ratio"] == "4.0:1" and shown["Attack"] == "20 ms" and shown["Release"] == "150 ms"
    assert abs(float(shown["Threshold"].split()[0]) + 18) < 0.3
    master = next(d for d in done if d["track"] == 0)
    assert master["set"][0][0] == "Ceiling" and master["set"][0][1].startswith("-1.0")
    assert "not_found" not in bass


async def run(args):
    async with Client(server.mcp) as client:
        result = await client.call_tool("fl_mix", args)
    assert result.is_error is False, result.content[0].text
    return json.loads(result.content[0].text)


async def test_fl_mix_chain_reports_and_applies(studio):
    out = await run({"action": "chain", "track": 3})
    assert out["tracks"][0]["role"] == "bass" and "applied" not in out
    out = await run({"action": "chain", "role": "bass", "apply": True})
    assert out["applied"][0]["plugin"] == "Fruity Compressor"
    out = await run({"action": "chain"})
    assert {t["role"] for t in out["tracks"]} >= {"master", "bass", "kick"}


async def test_the_doctor_lists_problems_worst_first(studio):
    f = studio.fake
    f.peaks = {0: 0.9, 1: 1.2, 3: 0.05, 4: 0.001}
    out = await run({"action": "doctor", "seconds": 1})
    sev = [x["sev"] for x in out["findings"]]
    assert sev == sorted(sev, key=["high", "med", "low", "info"].index)
    whats = " | ".join(x["what"] for x in out["findings"])
    assert "Kick clips" in whats and "master peaks at" in whats
    assert "channels go straight to the master" in whats
    assert any("no compressor" in x["what"] or "no comp" in x["what"] for x in out["findings"])
    assert out["playing"] is True


async def test_the_fixer_leaves_what_was_set_by_hand(studio):
    """A pan or an EQ band somebody set stays; kick, bass and snare go back to the centre."""
    f = studio.fake
    f.tracks[1]["pan"] = 0.3  # the kick, off centre
    f.tracks[2]["pan"] = 0.4  # the clap, placed by hand
    f.mixer_setEqGain(4, 1, 0.5 + 3.0 / 36)  # the hat's peak band holds +3 dB
    out = await run({"action": "fix", "seconds": 1})
    assert [1, "kick", 0.0] in out["panned"] and f.tracks[1]["pan"] == 0.0
    assert [4, "hat", -0.18] in out["panned"]
    kept = [[2, "clap", "already panned +0.40"], [4, "hat", "its peak already holds +3.0 dB"]]
    assert out["kept"] == kept and f.tracks[2]["pan"] == 0.4
    assert f.mixer_getEqGain(4, 1, 1) == pytest.approx(3.0)
    assert [4, "hat", "low-shelf 200Hz -4dB"] in out["eq"]
    assert [2, "clap", "low-shelf 110Hz -4dB, mud 320Hz -1.5dB"] in out["eq"]
    assert [3, "bass", "mud 260Hz -1.5dB"] in out["eq"]
    assert "peaks_db" not in out  # no fader moved, so nothing to read again
    # inserts nobody named take the name of the channel they carry; Kick and Bass keep theirs
    # (insert 4 carries three channels, so no one name is right for it)
    assert out["named"] == [[2, "Clap"]] and f.tracks[2]["name"] == "Clap"
    assert f.tracks[3]["name"] == "Bass" and f.tracks[4]["name"] == "Insert 4"

    again = await run({"action": "fix", "seconds": 1})  # everything is in place already
    assert again["applied_ops"] == 0 and again["panned"] == [] and again["eq"] == []
    assert again["kept"] == kept and again["named"] == []


async def test_the_fixer_reads_a_peak_again_after_pulling_its_fader_down(studio):
    f = studio.fake

    def peak(i):  # track 2 follows its fader
        return 1.2 * 10 ** (f.mixer_getTrackVolume(2, 1) / 20) if i == 2 else 0.3 * (i == 0)

    f.peak_fn = peak
    out = await run({"action": "fix", "seconds": 1})
    part = next(c["name"] for c in f.chans if c["fx"] == 2)
    assert out["attenuated"] == [[2, part, -3.1]] and [2, part] in out["named"]
    assert out["peaks_db"]["2"] == pytest.approx(-1.5, abs=0.2) and out["clipping"] == []

    f.peak_fn = lambda i: 1.2 if i == 2 else 0.0  # a clip the fader does not reach
    out = await run({"action": "fix", "seconds": 1})
    assert out["clipping"] == [2] and out["peaks_db"]["2"] == 1.6


async def test_the_doctor_measures_an_insert_that_is_still_at_its_defaults(studio):
    """A channel plays into insert 2, which nobody renamed or moved: it is measured, it is
    asked for a name, and its chain finding calls it by its part."""
    f = studio.fake
    part = next(c["name"] for c in f.chans if c["fx"] == 2)
    assert f.tracks[2]["name"] == "Insert 2"
    f.peaks = {0: 0.3, 2: 1.2}
    out = await run({"action": "doctor", "seconds": 1})
    by_track = [x["what"] for x in out["findings"] if x["track"] == 2]
    assert "Insert 2 clips (peak 1.6 dB)" in by_track
    assert "Insert 2 carries signal but has the default name" in by_track
    assert any(w.startswith(f"{part.lower()} has no") for w in by_track), by_track
    assert out["tracks"] >= 3 and "next" not in out  # one track playing: nothing to compare

    meter = await run({"action": "meter", "seconds": 1})
    assert [2, "Insert 2", 1.6, 1.0] in meter["rows"] and meter["clipping"] == [2]

    f.peaks = {0: 0.3, 1: 0.2, 2: 0.25, 3: 0.0005}
    out = await run({"action": "doctor", "seconds": 1})
    assert out["next"].startswith("fl_mix action=listen targets='1,2' hears")


async def test_the_doctor_says_when_there_is_nothing_to_hear(studio):
    studio.fake.peaks = {}
    out = await run({"action": "doctor", "seconds": 1})
    assert out["playing"] is False and out["findings"][0]["sev"] == "high"
    assert "no signal at the master" in out["findings"][0]["what"]
