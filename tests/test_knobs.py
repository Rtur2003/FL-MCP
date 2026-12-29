"""Real values on plugins nobody described: tables read from the plugin's own value texts."""

import json
import math
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from fl_mcp import knobs, units
from fl_mcp.bridge import FLError
from fl_mcp.knobs import read
from tests.test_server import run

REF = {"t": "mixer", "i": 12, "s": 0}
AT = ("m", 12, 0)


@pytest.fixture
def alien(fl, monkeypatch, tmp_path):
    """A plugin on insert 12 whose parameters a test gives as name=(position, text of x)."""
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    fl.dir = tmp_path / "knobs"

    def plugin(**params):
        fl.fake.tracks[12]["slots"] = {0: "Alien Comp"}
        rows = [[name.replace("_", " "), x, show] for name, (x, show) in params.items()]
        fl.fake.params[AT] = rows
        return fl

    fl.plugin = plugin
    return fl


def put(fl, settings, call=None):
    return knobs.write(call or fl.call, REF, units.parse_settings(settings))


def positions(fl):
    return [row[1] for row in fl.fake.params[AT]]


def later(fl, monkeypatch):
    """What some plugins do in FL: a value written in one request holds from the next one on."""
    plugins, waiting = fl.script.plugins, []
    write = plugins.setParamValue
    monkeypatch.setattr(plugins, "setParamValue", lambda *a: waiting.append(a))

    def call(req):
        while waiting:
            write(*waiting.pop(0))
        return fl.call(req)

    return call


def gain(x):
    return "-inf dB" if x == 0 else f"{60 * math.log10(x):.1f} dB"


def cutoff(x):  # Combustor and Heat 2 write no Hz
    hz = 20 * 1000**x
    return f"{hz / 1000:.1f}k" if hz >= 1000 else f"{hz:.0f}"


def attack(x):
    ms = 0.1 * 20000 ** (x**1.5)
    return f"{ms / 1000:.2f} s" if ms >= 1000 else f"{ms:.2f} ms"


def ratio(x):
    return "inf:1" if x > 0.98 else f"{1 / (1 - x):.1f}:1"


def words(*names):
    return lambda x: names[min(len(names) - 1, int(x * len(names)))]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("-18.0 dB", (-18, "db", 0.1)),
        ("\u221218,5\u00a0dB", (-18.5, "db", 0.1)),
        ("2.50 kHz", (2500, "hz", 10)),
        ("3.6k", (3600, "", 100)),
        ("2,500 Hz", (2500, "hz", 1)),
        ("10,000 Hz", (10000, "hz", 1)),
        ("0,25 s", (250, "ms", 10)),
        ("120 Msec", (120, "ms", 1)),
        ("4:1", (4, "ratio", 1)),
        ("1:4.0", (0.25, "ratio", 0.1 / 16)),
        ("L 30", (-30, "", 1)),
        ("30% R", (30, "%", 1)),
        ("30% L", (-30, "%", 1)),
        ("30% Left", (-30, "%", 1)),
        ("%50", (50, "%", 1)),
        ("50L", (-50, "", 1)),
        ("x2", (2, "x", 1)),
        ("7 semi", (7, "st", 1)),
        ("-inf", (-math.inf, "db", 0)),
        ("\u221e:1", (math.inf, "ratio", 0)),
        (".5", (0.5, "", 0.1)),
    ],
)
def test_a_value_text_is_read_as_a_number(text, value):
    got = read(text)
    assert got.unit == value[1] and got.at == pytest.approx(value[0])
    assert got.step == pytest.approx(value[2])


@pytest.mark.parametrize(
    "text",
    ["", None, "Off", "Info", "1/4", "1/8 T", "C4", "Low Pass 12", "NaN", "nan dB", "--", "3:2"]
    + ["+1 st 50 ct", "1 / 16"],
)
def test_words_and_what_only_looks_like_a_number_are_not_read_as_one(text):
    assert read(text) is None


@pytest.mark.parametrize(
    ("show", "asked", "within"),
    [
        (gain, "-18 dB", 0.05),
        (gain, "-0.5 dB", 0.05),
        (cutoff, "440 Hz", 1),
        (cutoff, "2.5 kHz", 50),
        (attack, "15 ms", 0.05),
        (attack, "1.2 s", 5),
        (ratio, "4:1", 0.05),
        (lambda x: f"1:{1 / (1 - 0.95 * x):.2f}", "4:1", 0.005),
        (lambda x: f"{100 - 100 * x**3:.0f}%", "35%", 0.5),
        (lambda x: f"{20000 * 0.001**x:.0f} Hz", "1 kHz", 5),
        (lambda x: f"{x * 2 - 1:.2f}".replace("-", "\u2212"), "~-0.3", 0.005),
        (lambda x: f"{x:.2f}", "35%", 0.5),
        (lambda x: f"{'L' if x < 0.5 else 'R'} {abs(x - 0.5) * 200:.0f}", "L 30", 0.5),
        (lambda x: f"{1 + int(x * 15.99)} voices", "6 voices", 0),
    ],
)
def test_a_real_value_lands_on_a_curve_never_seen_before(alien, show, asked, within):
    fl = alien.plugin(Mix=(0.3, "pct"), Knob=(0.37, show))
    out = put(fl, f"Knob={asked}")
    p, name, val, text, ok = out["params"][0]
    assert (p, name, ok) == (1, "Knob", 1) and out["learned"] == ["Knob"]
    want = read(asked.lstrip("~")).at
    got = read(text).at
    if text.startswith("1:"):
        got = 1 / got
    if show(0) == "0.00":
        got *= 100
    assert abs(got - want) <= within * 1.001
    assert text == show(positions(fl)[1]) and val == round(positions(fl)[1], 3)
    assert positions(fl)[0] == 0.3 and "moved" not in out


def test_a_known_parameter_takes_a_few_requests(alien):
    fl = alien.plugin(Threshold=(0.9, gain), Attack=(0.2, attack), Ratio=(0.1, ratio))
    settings = "Threshold=-18 dB, Attack=15 ms, Ratio=4:1"
    put(fl, settings)
    fl.fake.params[AT][0][1] = 0.8
    before, writes = fl.bridge.sent, []
    plain = fl.fake.plugins_setParamValue
    fl.script.plugins.setParamValue = lambda *a: writes.append(a[1]) or plain(*a)
    out = put(fl, settings)
    assert [row[3] for row in out["params"]] == ["-18.0 dB", "15.00 ms", "4.0:1"]
    assert "learned" not in out and "off" not in out
    assert len(writes) <= 9 and fl.bridge.sent - before <= 12


def test_expansion_and_compression_on_one_knob_are_told_apart(alien):
    fl = alien.plugin(Ratio=(0.5, "biratio"))
    assert put(fl, "Ratio=4:1")["params"][0][3] == "4.0:1"
    assert put(fl, "Ratio=1:2")["params"][0][3] == "1:2.0"


def test_words_are_found_by_name_and_by_their_beginning(alien):
    mode = words("Low Pass 12", "Low Pass 24", "High Pass", "Band Pass", "808 Kick")
    fl = alien.plugin(Mode=(0.0, mode), Bypass=(0.0, words("Off", "On")), HQ=(0.1, "%.2f".__mod__))
    fl.fake.params[AT][2][2] = lambda x: "1.00" if x >= 0.5 else "0.00"
    for asked, text in (("high", "High Pass"), ("low pass 24", "Low Pass 24"), ("808", "808 Kick")):
        assert put(fl, f"Mode={asked}")["params"][0][3:] == [text, 1]
    out = put(fl, "Bypass=enabled, HQ=on")
    assert [row[3] for row in out["params"]] == ["On", "1.00"] and positions(fl)[1:] == [1, 1]
    with pytest.raises(ValueError, match="could be Low Pass 12, Low Pass 24"):
        put(fl, "Mode=Low")
    with pytest.raises(ValueError, match="Mode: cannot read 'Comb'.*Band Pass"):
        put(fl, "Mode=Comb")


def test_steps_are_hit_in_their_middle_and_their_edge_is_known(alien):
    fl = alien.plugin(Sync=(0.0, words("1/4", "1/8", "1/16", "1/32")), Time=(0.4, "ms"))
    put(fl, "Sync=1/16")
    assert positions(fl)[0] == pytest.approx(0.625, abs=0.01)
    put(fl, "Sync=1/4")
    assert positions(fl)[0] == 0


@pytest.mark.parametrize("asked", ["-inf dB", "silence", "off"])
def test_silence_goes_by_several_names(alien, asked):
    fl = alien.plugin(Level=(0.7, lambda x: "silence" if x < 0.01 else gain(x)))
    if asked == "off":
        with pytest.raises(ValueError, match="cannot read 'off'"):
            put(fl, "Level=off")
        assert positions(fl) == [0.7]
    else:
        assert put(fl, f"Level={asked}")["params"][0][3:] == ["silence", 1]


def test_out_of_range_goes_to_the_end_and_says_what_is_possible(alien):
    fl = alien.plugin(Attack=(0.5, attack))
    out = put(fl, "Attack=9 s")
    assert out["params"][0][3:] == ["2.00 s", 0] and positions(fl) == [1]
    assert out["off"] == {"Attack": "7000 ms"} and out["range"]["Attack"] == "0.10 ms to 2.00 s"


def test_a_wrong_unit_is_refused_and_a_known_table_is_not_read_again(alien):
    fl = alien.plugin(Attack=(0.43210987, attack), Amount=(0.5, lambda x: f"{x:.2f}"))
    with pytest.raises(ValueError, match="Attack: the parameter is in ms, not db"):
        put(fl, "Attack=-6 dB")
    before = fl.bridge.sent
    with pytest.raises(ValueError, match="in ms, not db"):
        put(fl, "Attack=-6 dB")
    assert fl.bridge.sent - before == 1
    with pytest.raises(ValueError, match="plain numbers .0.00 to 1.00."):
        put(fl, "Amount=0.5 s")
    assert positions(fl) == [0.43210987, 0.5]


@pytest.mark.parametrize(
    ("show", "message"),
    [
        (lambda x: "", "does not show the value as text"),
        (lambda x: "NaN", "shows 'NaN' at every position"),
        (lambda x: "12 dB", "shows '12 dB' at every position"),
    ],
)
def test_a_parameter_without_a_scale_is_refused_and_left_alone(alien, show, message):
    fl = alien.plugin(Knob=(0.123456789, show))
    with pytest.raises(ValueError, match=message):
        put(fl, "Knob=-6 dB")
    assert positions(fl) == [0.123456789] and not fl.dir.exists()


def test_a_broken_text_here_and_there_does_not_spoil_the_table(alien):
    fl = alien.plugin(Gain=(0.5, lambda x: "nan dB" if 0.4 < x < 0.45 else gain(x)))
    assert put(fl, "Gain=-18 dB")["params"][0][3:] == ["-18.0 dB", 1]


def test_the_knob_goes_back_when_the_plugin_fails_on_the_way(alien, monkeypatch):
    fl = alien.plugin(Gain=(0.123456789, gain))
    plugins, asked = fl.script.plugins, []
    shown = plugins.getParamValueString

    def breaks(*args):
        asked.append(args)
        if len(asked) > 25:
            raise RuntimeError("plugin crashed")
        return shown(*args)

    monkeypatch.setattr(plugins, "getParamValueString", breaks)
    with pytest.raises(FLError, match="plugin crashed"):
        put(fl, "Gain=-18 dB")
    assert positions(fl) == [0.123456789] and not fl.dir.exists()


def test_the_knob_is_home_after_every_request_of_a_sweep(alien):
    fl, seen = alien.plugin(Gain=(0.123456789, gain)), []

    def call(req):
        out = fl.call(req)
        seen.append(positions(fl)[0])
        return out

    assert knobs.learn(call, REF, param="Gain")["rows"][0][1] == "Gain"
    assert len(seen) > 8 and set(seen) == {0.123456789}


def test_a_knob_that_does_not_go_back_is_named(alien, monkeypatch):
    fl = alien.plugin(Gain=(0.25, gain))
    plugins = fl.script.plugins
    write = plugins.setParamValue
    monkeypatch.setattr(plugins, "setParamValue", lambda x, *a: write(max(x, 0.5), *a))
    with pytest.raises(ValueError, match="'Gain' did not go back to 0.2500, it is at 0.5000"):
        put(fl, "Gain=-18 dB")


def test_what_a_knob_moves_along_is_put_back(alien, monkeypatch):
    fl = alien.plugin(
        Link=(0.0, words("Off", "On")), Left=(0.3, "pct"), Meter=(0.0, "pct"), Right=(0.7, "pct")
    )
    plugins, rows, reads = fl.script.plugins, fl.fake.params[AT], []
    write, value = plugins.setParamValue, plugins.getParamValue

    def linked(x, p, *rest):
        write(x, p, *rest)
        if p == 0 and x >= 0.5:
            rows[3][1] = rows[1][1]

    def moving(p, *rest):
        reads.append(p)
        return len(reads) % 97 / 97 if p == 2 else value(p, *rest)

    monkeypatch.setattr(plugins, "setParamValue", linked)
    monkeypatch.setattr(plugins, "getParamValue", moving)
    out = knobs.learn(fl.call, REF, param="Link")
    assert out["rows"] == [[0, "Link", "Off, On"]] and out["moved"] == ["Right"]
    assert positions(fl) == [0.0, 0.3, 0.0, 0.7]


def test_nothing_is_swept_while_fl_records(alien):
    fl = alien.plugin(Gain=(0.5, gain))
    fl.fake.recording = True
    with pytest.raises(ValueError, match="is recording .*stop recording first"):
        put(fl, "Gain=-18 dB")
    assert positions(fl) == [0.5]
    fl.fake.recording = False
    put(fl, "Gain=-18 dB")
    fl.fake.recording = True  # a known table needs no sweep
    assert put(fl, "Gain=-6 dB")["params"][0][3] == "-6.0 dB"


def test_a_plugin_that_shows_values_one_request_late_is_learned_too(alien, monkeypatch):
    fl = alien.plugin(Size=(0.5, attack), Mode=(0.0, words("Room", "Hall")), Same=(0.5, "silent"))
    call = later(fl, monkeypatch)
    before = fl.bridge.sent
    out = put(fl, "Size=15 ms, Mode=Hall", call)
    assert [row[3:] for row in out["params"]] == [["15.00 ms", 1], ["Hall", 1]]
    assert fl.bridge.sent - before < 160
    assert (
        json.loads(next(fl.dir.glob("*.json")).read_text("utf-8"))["knobs"]["0:Size"]["late"] == 1
    )
    before = fl.bridge.sent
    assert put(fl, "Size=1 s", call)["params"][0][3] == "1.00 s"
    assert fl.bridge.sent - before < 14
    with pytest.raises(ValueError, match="does not show the value as text"):
        put(fl, "Same=1 s", call)
    call({"o": "ping"})
    assert positions(fl)[2] == 0.5


def test_tables_outlive_the_server_and_damage(alien):
    fl = alien.plugin(Gain=(0.5, gain), Attack=(0.5, attack))
    put(fl, "Gain=-18 dB")
    put(fl, "Attack=15 ms")
    file = next(fl.dir.glob("*.json"))
    data = json.loads(file.read_text("utf-8"))
    assert data["plugin"] == "Alien Comp" and set(data["knobs"]) == {"0:Gain", "1:Attack"}
    assert "learned" not in put(fl, "Gain=-12 dB")
    for damage in (
        "{",
        '{"knobs": []}',
        '{"knobs": {"0:Gain": {"points": [1, 2]}}}',
        '{"knobs":3}',
    ):
        file.write_text(damage, "utf-8")
        assert put(fl, "Gain=-12 dB")["learned"] == ["Gain"]
        assert "learned" not in put(fl, "Gain=-12 dB")
    assert {f.name for f in fl.dir.iterdir()} == {".lock", file.name}


def test_a_folder_that_cannot_be_written_only_costs_time(alien):
    fl = alien.plugin(Gain=(0.5, gain))
    fl.dir.write_text("a file where the folder should be", "utf-8")
    for _ in range(2):
        out = put(fl, "Gain=-18 dB")
        assert out["params"][0][3] == "-18.0 dB" and out["learned"] == ["Gain"]


def test_a_table_that_no_longer_holds_is_read_again(alien):
    fl = alien.plugin(Time=(0.5, attack))
    put(fl, "Time=15 ms")
    fl.fake.params[AT][0][2] = lambda x: f"{1 + 4999 * x:.0f} ms"  # an update of the plugin
    out = put(fl, "Time=2 s")
    assert out["params"][0][3:] == ["2000 ms", 1] and out["learned"] == ["Time"]
    assert "learned" not in put(fl, "Time=300 ms")


def test_a_setting_counts_for_the_ones_after_it(alien, monkeypatch):
    synced = {"on": True}

    def shown(x):
        return words("1/4", "1/8", "1/16")(x) if synced["on"] else f"{10 + 990 * x:.0f} ms"

    fl = alien.plugin(Sync=(1.0, words("Off", "On")), Time=(0.5, shown))
    write = fl.script.plugins.setParamValue

    def switch(x, p, *rest):
        write(x, p, *rest)
        synced["on"] = fl.fake.params[AT][0][1] >= 0.5

    monkeypatch.setattr(fl.script.plugins, "setParamValue", switch)
    put(fl, "Time=1/16")
    out = put(fl, "Sync=Off, Time=250 ms")
    assert [row[3:] for row in out["params"]] == [["Off", 1], ["250 ms", 1]]
    out = put(fl, "Sync=On, Time=1/8")
    assert [row[3:] for row in out["params"]] == [["On", 1], ["1/8", 1]]


def test_a_batch_names_the_item_that_fails_and_keeps_the_order_of_the_rows(alien):
    fl = alien.plugin(Gain=(0.5, gain), Attack=(0.5, attack), Mix=(0.5, "pct"))
    with pytest.raises(ValueError, match=r"item 1 \(Attack\): the parameter is in ms"):
        put(fl, "Gain=-18 dB, Attack=5 dB")
    out = put(fl, "Mix=0.25, Attack=15 ms, 0=-6 dB, fl:mix=40%")
    assert [row[1] for row in out["params"]] == ["Mix", "Attack", "Gain", "fl:mix"]
    assert out["plugin"] == "Alien Comp" and out["cols"][-1] == "ok"
    with pytest.raises(FLError, match="Release"):
        put(fl, "Release=15 ms")


def test_a_batch_with_a_wrong_name_changes_nothing(alien):
    fl = alien.plugin(Gain=(0.5, gain), Low_cut=(0.5, cutoff), Low_gain=(0.5, gain))
    with pytest.raises(ValueError, match=r"item 1: no parameter 'Nope'.*Nothing was changed"):
        put(fl, "Gain=-6 dB, Nope=-3 dB, Low cut=2 kHz")
    with pytest.raises(ValueError, match=r"'Low' matches several parameters: 1 Low cut, 2 Low g"):
        put(fl, "0=0.1, Low=0.2")
    with pytest.raises(ValueError, match=r"item 1: no parameter '9'"):
        put(fl, "0=0.1, 9=0.2")
    assert positions(fl) == [0.5, 0.5, 0.5]
    with pytest.raises(ValueError, match=r"item 1 \(Low cut\): .*\. Already set: Gain"):
        put(fl, "Gain=-6 dB, Low cut=3 dB of it")
    assert gain(positions(fl)[0]) == "-6.0 dB"


def test_a_level_is_a_level_whatever_the_plugin_calls_it(alien):
    fl = alien.plugin(Threshold=(0.5, lambda x: f"{60 * x - 60:.1f} dBFS"))
    assert put(fl, "Threshold=-30 dB")["params"][0][3] == "-30.0 dBFS"
    assert put(fl, "Threshold=-20,5 dBFS")["params"][0][3] == "-20.5 dBFS"


@pytest.mark.parametrize(
    ("text", "items"),
    [
        ("Gain=-1,5 dB, Mix=0,25", [("Gain", "r", "-1,5 dB"), ("Mix", "v", 0.25)]),
        ("Gain=-1,5,Cut=2,500 Hz", [("Gain", "r", "-1,5"), ("Cut", "r", "2,500 Hz")]),
        ("Mix=1,2nd gain=0.5", [("Mix", "v", 1.0), ("2nd gain", "v", 0.5)]),
        ("0=0.1,1=0.2,Mix=50%", [("0", "v", 0.1), ("1", "v", 0.2), ("Mix", "r", "50%")]),
    ],
)
def test_a_comma_can_be_a_decimal_point(text, items):
    parsed = units.parse_settings(text)
    assert [(i["p"], *next(p for p in i.items() if p[0] != "p")) for i in parsed] == items


def test_automation_that_plays_meanwhile_is_not_undone(alien, monkeypatch):
    fl = alien.plugin(Gain=(0.5, gain), Swept=(0.1, "pct"))
    plugins, rows = fl.script.plugins, fl.fake.params[AT]
    write = plugins.setParamValue
    monkeypatch.setattr(
        plugins, "setParamValue", lambda *a: write(*a) or rows[1].__setitem__(1, 0.9)
    )
    monkeypatch.setattr(fl.fake, "playing", True)
    out = put(fl, "Gain=-18 dB")
    assert out["params"][0][3] == "-18.0 dB" and rows[1][1] == 0.9 and "moved" not in out


def test_a_long_first_time_is_cut_into_calls(alien, monkeypatch):
    fl = alien.plugin(Gain=(0.5, gain), Attack=(0.5, attack), Ratio=(0.5, ratio))
    clock = iter([0.0, 1.0, 99.0])
    slow = SimpleNamespace(monotonic=lambda: next(clock, 99.0), sleep=lambda s: None)
    monkeypatch.setattr(knobs, "time", slow)
    settings = "Gain=-18 dB, Attack=15 ms, Ratio=4:1"
    with pytest.raises(ValueError, match=r"item 1 .* 1 of 3 settings are made; .* send the rest"):
        put(fl, settings)
    monkeypatch.undo()
    assert fl.fake.params[AT][0][2](positions(fl)[0]) == "-18.0 dB" and positions(fl)[1] == 0.5


@pytest.mark.anyio
async def test_the_tool_learns_ahead_and_leaves_buttons_alone(alien, monkeypatch):
    from fl_mcp import server

    monkeypatch.setattr(server, "bridge", alien.bridge)
    pressed = []
    alien.plugin(
        Gain=(0.5, gain),
        Randomize_All=(0.0, lambda x: pressed.append(x) or f"{x:.1f}"),
        Meter=(0.5, lambda x: "-3 dB"),
        Attack=(0.25, attack),
    )
    base = {"target": "mixer", "index": 12, "slot": 0}
    out = await run("fl_param", {**base, "view": "learn", "limit": 3})
    assert (
        out["rows"] == [[0, "Gain", "-inf dB, -108.4 dB to 0.0 dB"]] or out["rows"][0][1] == "Gain"
    )
    assert out["skipped"] == ["Randomize All", "Meter"] and out["next"] == 3
    assert set(pressed) == {0.0} and positions(alien) == [0.5, 0.0, 0.5, 0.25]
    out = await run("fl_param", {**base, "view": "learn", "param": "attack"})
    assert out["rows"] == [[3, "Attack", "0.10 ms to 2.00 s"]]
    out = await run("fl_param", {**base, "param": "Attack", "real": "15 ms"})
    assert out["param"][3:] == ["15.00 ms", 1] and "params" not in out and "learned" not in out

    alien.fake.playing = True
    text = await run("fl_param", {**base, "view": "learn"}, expect_error=True)
    assert "stop playback first" in text
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    before = alien.bridge.sent
    for args in ({"view": "learn"}, {"param": "Gain", "real": "-6 dB"}, {"settings": "Gain=0.1"}):
        assert "read-only" in await run("fl_param", {**base, **args}, expect_error=True)
    assert alien.bridge.sent == before


def test_tables_of_two_servers_do_not_push_each_other_out(alien):
    """Each AI client has its own server process, and one plugin's tables are one file."""
    code = (
        "import sys; from fl_mcp import knobs\n"
        "for n in range(15):\n"
        "    knobs._keep('Alien Comp', n, sys.argv[1], knobs.Scale([[0, 'a'], [1, 'b']]))"
    )
    env = {**os.environ, "FL_MCP_DIR": str(alien.dir.parent)}
    both = [subprocess.Popen([sys.executable, "-c", code, name], env=env) for name in "AB"]
    assert [p.wait(60) for p in both] == [0, 0]
    assert len(knobs.learned("Alien Comp")) == 30
