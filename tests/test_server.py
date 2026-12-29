"""MCP surface: schemas every model can read, and the tools end to end against the FL fake."""

import json
import math
import re

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from fl_mcp import server
from fl_mcp.bridge import FLError
from tests.names import NAMES, NtOs

pytestmark = pytest.mark.anyio

BANNED = {
    "$ref",
    "$defs",
    "anyOf",
    "oneOf",
    "allOf",
    "not",
    "title",
    "pattern",
    "format",
    "additionalProperties",
    "examples",
    "const",
}


@pytest.fixture
def wired(fl, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    fl.dir = tmp_path
    return fl


async def run(tool, args=None, expect_error=False):
    async with Client(server.mcp) as client:
        result = await client.call_tool(tool, args or {})
    assert result.is_error is expect_error, result.content[0].text
    assert result.structured_content is None
    text = result.content[0].text
    return text if expect_error or tool == "fl_api" else json.loads(text)


def walk(node, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield path, key, value
            if key != "properties":
                yield from walk(value, f"{path}/{key}")
            else:
                for name, sub in value.items():
                    yield from walk(sub, f"{path}/{name}")
    elif isinstance(node, list):
        for item in node:
            yield from walk(item, path)


async def test_tool_list_is_small_flat_and_portable():
    async with Client(server.mcp) as client:
        tools = (await client.list_tools()).tools
        assert client.instructions and "fl_produce" in client.instructions
    assert [t.name for t in tools] == NAMES
    for tool in tools:
        assert re.fullmatch(r"[a-z][a-z0-9_]{2,40}", tool.name)
        assert 30 < len(tool.description) < 650 and tool.output_schema is None
        schema = tool.input_schema
        assert schema["type"] == "object" and "properties" in schema
        assert set(schema.get("required", [])) <= set(schema["properties"])
        for path, key, value in walk(schema):
            assert key not in BANNED, f"{tool.name}{path}: {key}"
            assert not (key == "default" and value is None)
        for name, prop in schema["properties"].items():
            assert "type" in prop or "enum" in prop, f"{tool.name}.{name}"
            assert prop.get("type") != "array" or "items" in prop, f"{tool.name}.{name}"
            assert prop.get("type") != "array" or "type" in prop["items"]
    size = len(json.dumps([t.model_dump(by_alias=True, exclude_none=True) for t in tools]))
    assert size < 16500, size  # about 4k tokens for the always-on tools


async def test_annotations_tell_clients_what_is_safe():
    async with Client(server.mcp) as client:
        tools = {t.name: t.annotations for t in (await client.list_tools()).tools}
    assert all(a.open_world_hint is False for a in tools.values())
    for name in ("fl_status", "fl_list", "fl_api"):
        assert tools[name].read_only_hint is True
    assert tools["fl_call"].destructive_hint is True and tools["fl_set"].destructive_hint is False


async def test_status_and_list(wired):
    status = await run("fl_status")
    assert status["bpm"] == 140.0 and status["n_ch"] == 3
    rows = (await run("fl_list", {"kind": "channels"}))["rows"]
    assert [r[1] for r in rows] == ["Kick", "Snare", "Lead"]
    mixer = await run("fl_list", {"kind": "mixer", "count": 1, "include_unused": True})
    assert len(mixer["rows"]) == 1 and mixer["next"] == 1


async def test_transport(wired):
    assert (await run("fl_transport", {"action": "play"}))["play"] is True
    assert (await run("fl_transport", {"action": "tempo", "value": 150}))["bpm"] == 150.0
    assert "needs a value" in await run("fl_transport", {"action": "tempo"}, expect_error=True)
    assert "needs a value" in await run("fl_transport", {"action": "loop"}, expect_error=True)
    assert "validation error" in await run("fl_transport", {"action": "jump"}, expect_error=True)


async def test_set_accepts_nulls_and_reports_problems(wired):
    row = await run(
        "fl_set",
        {
            "kind": "mixer",
            "index": 3,
            "name": "Bus",
            "volume": 0.5,
            "color": None,
            "mute": None,
            "pan": None,
        },
    )
    assert row["name"] == "Bus" and row["vol"] == 0.5
    assert "nothing to change" in await run(
        "fl_set", {"kind": "mixer", "index": 3}, expect_error=True
    )
    error = await run("fl_set", {"kind": "channel", "index": 9, "name": "x"}, expect_error=True)
    assert "channel 9 out of range 0..2" in error
    error = await run("fl_set", {"kind": "channel", "index": 0, "send": 1}, expect_error=True)
    assert "not settable on channel: send" in error


async def test_steps(wired):
    r = await run("fl_steps", {"channel": 0, "on": [0, 4, 8, 12], "velocity": 110, "pitch": 36})
    assert r["on"] == [0, 4, 8, 12]
    assert wired.fake.chans[0]["sp"][(1, 4, 1)] == 110
    r = await run("fl_steps", {"channel": 0, "clear": True, "on": [2], "off": None})
    assert r["on"] == [2]
    assert (await run("fl_steps", {"channel": 0}))["on"] == [2]


async def test_param(wired):
    r = await run("fl_param", {"target": "channel", "index": 2, "find": "cut"})
    assert r["rows"] == [[0, "Cutoff", 0.5, "0.50"]]
    r = await run("fl_param", {"target": "mixer", "index": 10, "slot": 0, "param": "0", "value": 1})
    assert r["param"][2] == 1.0
    assert "need param" in await run(
        "fl_param", {"target": "channel", "index": 2, "value": 1}, expect_error=True
    )
    assert "needs slot" in await run(
        "fl_param", {"target": "mixer", "index": 10}, expect_error=True
    )


async def test_param_by_name_real_units_settings_and_presets(wired):
    f = wired.fake
    f.tracks[12]["slots"] = {0: "Fruity Limiter"}
    f.params[("m", 12, 0)] = [
        ["Gain", 0.5, "db"],
        ["Threshold", 0.7, "db"],
        ["Attack", 0.1, "ms"],
        ["Ratio", 0.2, "ratio"],
    ]
    f.presets[("m", 12, 0)] = ["Default", "Gentle", "Hard"]
    f.preset_at[("m", 12, 0)] = 0
    base = {"target": "mixer", "index": 12, "slot": 0}

    r = await run("fl_param", {**base, "param": "thresh", "real": "-18 dB"})
    assert r["param"][1] == "Threshold" and r["param"][4] == 1
    assert abs(float(r["param"][3].split()[0]) + 18) < 0.2

    r = await run("fl_param", {**base, "settings": "Attack=5 ms, Ratio=8:1, Gain=0.6"})
    assert [row[3] for row in r["params"]] == ["5 ms", "8.0:1", "-24.0 dB"]
    r = await run("fl_param", {**base, "settings": "Gain=~0.25"})
    assert r["params"][0][1] == "Gain"

    assert (await run("fl_param", {**base, "view": "info"}))["presets"] == 3
    assert (await run("fl_param", {**base, "view": "presets"}))["cur"] == "Default"
    assert (await run("fl_param", {**base, "preset": "hard"}))["preset"] == "Hard"
    assert (await run("fl_param", {**base, "preset": "-1"}))["preset"] == "Gentle"
    assert (await run("fl_param", {**base, "preset": "+2"}))["preset"] == "Default"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("fl_param", {"target": "mixer", "index": 10, "slot": 0, "param": "0", "value": math.nan}),
        ("fl_set", {"kind": "mixer", "index": 1, "volume": math.inf}),
        ("fl_notes", {"delete": [[60, math.nan]]}),
    ],
)
async def test_what_is_no_number_is_refused(tool, args):
    """JSON has no NaN, but Python's reader takes one, and a client can send it."""
    model = server._tool(getattr(server, tool)).fn_metadata.arg_model
    with pytest.raises(ValueError, match="finite number"):
        model.model_validate(args)
    for note in ([60, math.nan, 1], [60, 0, math.inf]):
        with pytest.raises(ToolError, match="start must be"):
            server._note(note)
    with pytest.raises(ToolError, match="velocity must be"):
        server._note([60, 0, 1, math.nan])


async def run_call(name):
    return await server.fl_call(json.dumps([[name, 0]]))


async def test_a_change_whose_answer_is_too_long_is_said_to_be_made(wired, monkeypatch):
    def too_long(req):
        raise FLError("result too large, narrow the request")

    monkeypatch.setattr(server.bridge, "call", too_long)
    with pytest.raises(ToolError, match="the change itself was made"):
        await server._fl({"o": "set", "k": "mixer", "i": 7, "p": {"vol": 0.5}})
    with pytest.raises(ToolError) as read:
        await server._fl({"o": "list", "k": "mixer"})
    assert "was made" not in str(read.value)
    with pytest.raises(ToolError) as read:
        await run_call("plugins.getPluginName")
    assert "was made" not in str(read.value)


async def test_a_plugin_that_shows_a_new_value_late_is_read_again(wired, monkeypatch):
    """Seen in FL: the call that writes a parameter still answers with the value before it."""
    f, waiting = wired.fake, []
    f.tracks[12]["slots"] = {0: "Slow"}
    f.params[("m", 12, 0)] = [["Size", 0.5, "pct"], ["Mix", 0.2, "pct"]]
    plugins = wired.script.plugins
    write, call, sent = plugins.setParamValue, server.bridge.call, []

    def next_request(req, *a, **kw):
        while waiting:
            write(*waiting.pop(0))
        sent.append(req)
        return call(req, *a, **kw)

    monkeypatch.setattr(plugins, "setParamValue", lambda *a: waiting.append(a))
    monkeypatch.setattr(server.bridge, "call", next_request)
    base = {"target": "mixer", "index": 12, "slot": 0}
    r = await run("fl_param", {**base, "param": "Size", "value": 0.8})
    assert r["param"] == [0, "Size", 0.8, "80%", 1] and "note" not in r
    r = await run("fl_param", {**base, "settings": "Size=0.4, Mix=0.9"})
    assert [row[2:4] for row in r["params"]] == [[0.4, "40%"], [0.9, "90%"]]
    r = await run("fl_param", {**base, "param": "Size", "real": "70%"})
    assert r["param"][3:] == ["70%", 1] and r["learned"] == ["Size"]

    monkeypatch.setattr(plugins, "setParamValue", write)
    sent.clear()
    await run("fl_param", {**base, "param": "Size", "value": 0.8})
    assert len(sent) == 1  # a plugin that answers at once costs no second request


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"settings": "Gain"}, "should look like Name=value"),
        ({"settings": " , "}, "settings is empty"),
        ({"param": "Gain", "value": 0.5, "real": "3 dB"}, "not both"),
        ({"real": "3 dB"}, "need param"),
        ({"param": "nope", "value": 0.5}, "no parameter named"),
    ],
)
async def test_param_errors(wired, args, message):
    wired.fake.tracks[12]["slots"] = {0: "Fruity Limiter"}
    wired.fake.params[("m", 12, 0)] = [["Gain", 0.5, "db"]]
    error = await run(
        "fl_param", {"target": "mixer", "index": 12, "slot": 0, **args}, expect_error=True
    )
    assert message in error


async def test_plugin_inventory_through_fl_list(wired):
    out = await run("fl_list", {"kind": "plugins"})
    assert out["cols"][:2] == ["i", "at"]
    assert {row[4] for row in out["rows"]} == {"Sytrus", "Fruity Reeverb 2"}


async def test_status_can_probe_and_show_the_script_log(wired):
    out = await run("fl_status", {"probe": True, "log": True})
    assert out["probe"]["has"]["ui.navigateBrowser"] is True
    assert out["log"] == {
        "n": out["log"]["n"],
        "failed": 0,
        "errors": [],
        "files": "off: switched off",
    }
    await run("fl_call", {"calls": '[["os.system", "x"]]'}, expect_error=True)
    assert (await run("fl_status", {"log": True}))["log"]["failed"] == 1


async def test_fl_ui_windows_keys_and_browser(wired):
    state = await run("fl_ui", {"action": "window", "window": "mixer", "mode": "show"})
    assert state["visible"] is True
    out = await run("fl_ui", {"action": "key", "keys": "down, down ,enter,f8"})
    assert out["n"] == 4
    scan = await run("fl_ui", {"action": "browser", "browse": "scan", "count": 5})
    assert scan["rows"][0][0] == "Generators"
    wired.fake.browser_at = 0
    found = await run("fl_ui", {"action": "browser", "browse": "goto", "query": "sytrus"})
    assert found["found"] is True
    await run("fl_ui", {"action": "browser", "browse": "select"})
    assert ("select", "Sytrus") in wired.fake.browser_log
    assert (await run("fl_ui", {"action": "form"}))["plugin"] == "Fruity Limiter"
    for args, message in [
        ({"action": "window"}, "needs which"),
        ({"action": "key"}, "needs keys"),
        ({"action": "browser", "browse": "goto"}, "needs query"),
        ({"action": "key", "keys": "launch"}, "unknown key"),
    ]:
        assert message in await run("fl_ui", args, expect_error=True)


async def test_call(wired):
    out = await run("fl_call", {"calls": '[["mixer.getTrackName", 10], ["ui.getProgTitle"]]'})
    assert out == ["Drums", "FL Studio 2025"]
    assert await run("fl_call", {"calls": '["transport.isPlaying"]'}) == [False]
    for bad in ("nope", "[]", "[[1]]", "{}", json.dumps([["transport.stop"]] * 101)):
        assert "calls must be" in await run("fl_call", {"calls": bad}, expect_error=True)
    error = await run("fl_call", {"calls": '[["os.system", "x"]]'}, expect_error=True)
    assert "not allowed" in error


async def test_notes_are_queued_for_the_piano_roll_script(wired):
    notes = [[60, 0, 1], [64, 1, 1, 90], [67.0, 2, 0.5, 127.0]]
    r = await run("fl_notes", {"notes": notes, "replace": True, "channel": 2, "pattern": 3})
    assert r["queued"] == 3 and r["channel"] == 2 and r["pattern"] == 3
    assert "Tools > Scripting > FL MCP" in r["next"]
    queue = json.loads((wired.dir / "inbox.json").read_text())
    assert queue["notes"] == [[60, 0.0, 1.0, 100], [64, 1.0, 1.0, 90], [67, 2.0, 0.5, 127]]
    assert queue["replace"] is True and isinstance(queue["serial"], int)
    assert wired.fake.windows == [3] and wired.fake.pat == 3


@pytest.mark.parametrize(
    ("notes", "message"),
    [
        ([[60, 0]], "each note is"),
        ([[128, 0, 1]], "midi_note"),
        ([[60.5, 0, 1]], "midi_note"),
        ([[60, -1, 1]], "start must be"),
        ([[60, None, 1]], "each note is"),
        ([["C4", 0, 1]], "each note is"),
        ([[60, 0, 0]], "length > 0"),
        ([[60, 0, 1, 0]], "velocity"),
        ([], "pass notes"),
        ([[60, 0, 1]] * 1001, "at most 1000"),
    ],
)
async def test_notes_validation(wired, notes, message):
    assert message in await run("fl_notes", {"notes": notes}, expect_error=True)
    assert not (wired.dir / "inbox.json").exists()


async def test_notes_that_wait_for_another_roll_are_not_written_over(wired):
    first = {"notes": [[60, 0, 1]], "channel": 2, "pattern": 3}
    await run("fl_notes", first)
    state = {"ts": 0, "count": 0, "serial": None, "notes": []}
    (wired.dir / "state.json").write_text(json.dumps(state))
    other = {"notes": [[36, 0, 1]], "channel": 1, "pattern": 3}
    error = await run("fl_notes", other, expect_error=True)
    assert "1 notes still wait for channel 2, pattern 3" in error and "clear=queue" in error
    queue = json.loads((wired.dir / "inbox.json").read_text())
    assert queue["notes"] == [[60, 0.0, 1.0, 100]]
    await run("fl_notes", {**first, "notes": [[61, 0, 1]]})  # the same roll: a correction
    state["serial"] = json.loads((wired.dir / "inbox.json").read_text())["serial"]
    (wired.dir / "state.json").write_text(json.dumps(state))
    assert (await run("fl_notes", other))["queued"] == 1


async def test_a_transform_says_when_the_roll_of_the_export_is_not_known(wired):
    state = {"ts": 0, "count": 1, "serial": None, "notes": [[60, 0, 1, 100]]}
    (wired.dir / "state.json").write_text(json.dumps(state))
    out = await run("fl_notes", {"transform": "transpose=2", "channel": 2, "pattern": 3})
    assert "does not say which roll" in out["note"] and "channel 2, pattern 3" in out["note"]


async def test_notes_read_back(wired):
    assert "No export yet" in await run("fl_notes", {"read": True}, expect_error=True)
    await run("fl_notes", {"notes": [[60, 0, 1]]})
    serial = json.loads((wired.dir / "inbox.json").read_text())["serial"]
    state = {
        "ts": __import__("time").time() - 5,
        "count": 1,
        "serial": serial,
        "notes": [[60, 0, 1, 100]],
    }
    (wired.dir / "state.json").write_text(json.dumps(state))
    r = await run("fl_notes", {"read": True})
    assert r["applied"] is True and r["count"] == 1 and r["notes"] == [[60, 0, 1, 100]]
    assert 4 <= r["age_s"] <= 8 and r["truncated"] is False
    state["serial"] = serial + 1
    (wired.dir / "state.json").write_text(json.dumps(state))
    assert (await run("fl_notes", {"read": True}))["applied"] is False
    (wired.dir / "inbox.json").write_text("[1, 2, 3]")
    assert (await run("fl_notes", {"read": True}))["applied"] is False
    (wired.dir / "inbox.json").write_text("{bad json")
    assert (await run("fl_notes", {"read": True}))["applied"] is False


async def test_set_settles_deferred_mixer_readback(wired, monkeypatch):
    orig = wired.call
    stale = {"done": False}

    def deferred_call(req):
        out = orig(req)
        if req.get("o") == "set" and req.get("k") == "mixer" and not stale["done"]:
            stale["done"] = True
            return {**out, "vol": 0.8}
        return out

    monkeypatch.setattr(wired, "call", deferred_call)
    row = await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.55})
    assert row["vol"] == pytest.approx(0.55, abs=0.01)


async def test_fl_errors_reach_the_model_with_guidance(wired):
    wired.bridge.drop_next = 99
    error = await run("fl_status", expect_error=True)
    assert "No answer from FL Studio" in error and "fl-mcp doctor" in error


async def test_api_reference_needs_no_fl():
    assert (await run("fl_api")).startswith("modules: transport(20), mixer(")
    text = await run("fl_api", {"module": "mixer", "query": "settrackvolume"})
    assert text == "setTrackVolume(index:int, volume:float, pickupMode:int=midi.PIM_None)"
    assert "REC_Tempo=" in await run("fl_api", {"module": "midi", "query": "rec_tempo"})
    assert "more; narrow" in await run("fl_api", {"module": "midi"})
    assert await run("fl_api", {"module": "mixer", "query": "zzz"}) == "no match"
    assert "unknown module" in await run("fl_api", {"module": "os"}, expect_error=True)


# ---- fl_audio


@pytest.fixture
def mixdown(tmp_path):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    pytest.importorskip("scipy")
    t = np.arange(48000 * 12) / 48000
    tone = (10 ** (-23 / 20) * np.sin(2 * np.pi * 997 * t)).astype("float32")
    path = tmp_path / "mix.wav"
    sf.write(str(path), np.stack([tone, tone], axis=1), 48000, subtype="FLOAT")
    return path


async def test_audio_analysis_is_judged_against_the_genre_loudness(mixdown):
    out = await run("fl_audio", {"path": str(mixdown), "genre": "house"})
    assert out["lufs_i"] == pytest.approx(-23.0, abs=0.2) and out["target_lufs"] == -8.0
    assert any("quieter than the -8.0 target" in tip for tip in out["advice"])
    plain = await run("fl_audio", {"path": str(mixdown)})
    assert plain["target_lufs"] == -14.0
    custom = await run("fl_audio", {"path": str(mixdown), "target": -23.0})
    assert not [t for t in custom["advice"] if "louder" in t or "quieter" in t]


async def test_audio_without_a_path_takes_the_latest_export(mixdown, monkeypatch, tmp_path):
    monkeypatch.setenv("FL_MCP_PROJECTS", str(mixdown.parent))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert (await run("fl_audio", {}))["file"] == str(mixdown)
    monkeypatch.setenv("FL_MCP_PROJECTS", str(tmp_path / "empty"))
    assert "no audio file" in await run("fl_audio", {}, expect_error=True)


async def test_audio_render_exports_with_fl_then_analyzes(mixdown, monkeypatch, tmp_path):
    from fl_mcp.bridge import Bridge

    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    calls = []

    def fake_render(project, fmt, **how):
        calls.append((str(project), fmt))
        return {"audio": str(mixdown), "fmt": fmt, "seconds": 12.0}

    monkeypatch.setattr(server, "bridge", Bridge("__offline__"))
    monkeypatch.setattr(server.render, "render", fake_render)
    monkeypatch.setenv("FL_MCP_DESKTOP", "0")
    out = await run("fl_audio", {"action": "render", "project": str(flp), "fmt": "flac"})
    assert calls == [(str(project), fmt) for project, fmt in [(flp, "flac")]]
    assert out["render"]["seconds"] == 12.0 and out["lufs_i"] == pytest.approx(-23.0, abs=0.2)
    monkeypatch.setenv("FL_MCP_PROJECTS", str(tmp_path / "empty"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    error = await run("fl_audio", {"action": "render"}, expect_error=True)
    assert "save it in FL" in error


async def test_audio_compare_needs_a_reference(mixdown, tmp_path):
    error = await run("fl_audio", {"action": "compare", "path": str(mixdown)}, expect_error=True)
    assert "needs reference" in error
    out = await run(
        "fl_audio", {"action": "compare", "path": str(mixdown), "reference": str(mixdown)}
    )
    assert out["loudness_diff_lu"] == 0 and out["tonal"] == []


async def test_audio_status_and_missing_libraries_are_explained(mixdown, monkeypatch, tmp_path):
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("FL_MCP_PROJECTS", str(tmp_path / "empty"))
    status = await run("fl_audio", {"action": "status"})
    assert status["analysis"] is True and status["fl_exe"] is None

    def missing():
        raise ValueError("audio analysis needs numpy, scipy and soundfile: install the audio extra")

    monkeypatch.setattr(server.audio, "_libs", missing)
    assert (await run("fl_audio", {"action": "status"}))["analysis"] is False
    error = await run("fl_audio", {"path": str(mixdown)}, expect_error=True)
    assert "audio extra" in error


def test_a_section_needs_a_time_that_is_a_number():
    assert server._parse_sections("0:Intro,Verse@30") == [(0.0, "Intro"), (30.0, "Verse")]
    for bad in ("nan:Chorus", "Chorus@inf", "x:Chorus"):
        with pytest.raises(ToolError, match="bad section"):
            server._parse_sections(f"30:Verse,{bad}")


# ---- fl_desk (opt-in)

import base64  # noqa: E402
from pathlib import Path  # noqa: E402

from mcp.server import MCPServer  # noqa: E402

from fl_mcp import desk  # noqa: E402
from fl_mcp.desk import Desk  # noqa: E402
from tests.fakedesk import FL, FakeDesk  # noqa: E402


@pytest.fixture
def screen(monkeypatch, tmp_path):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setenv("FL_MCP_DESKTOP", "1")
    fake = FakeDesk(front=FL)
    desk.use(Desk(fake, sleep=lambda s: None, platform="win32"))
    yield fake
    desk.use(None)


async def desk_call(args, expect_error=False):
    srv = MCPServer("t", tools=server._tools(True))
    async with Client(srv) as client:
        result = await client.call_tool("fl_desk", args)
    assert result.is_error is expect_error, result.content[0].text
    return result


async def test_the_desk_tool_exists_only_when_asked_for():
    assert "fl_desk" not in [t.name for t in server._tools(False) and server._tools(False)]
    assert "fl_desk" in [t.name for t in server._tools(True)]
    async with Client(server.mcp) as client:
        names = [t.name for t in (await client.list_tools()).tools]
    assert ("fl_desk" in names) is desk.enabled()


async def test_switching_the_desk_off_stops_a_running_server(screen, monkeypatch):
    monkeypatch.delenv("FL_MCP_DESKTOP")
    desk.set_enabled("off")
    for args in ({"action": "shot"}, {"action": "key", "keys": "enter"}):
        said = await desk_call(args, expect_error=True)
        assert "desktop control is off" in said.content[0].text
    assert screen.log == [] and screen.captured == []
    desk.set_enabled("polite")
    await desk_call({"action": "key", "keys": "enter"})
    assert screen.log == [("key", "enter")]


async def test_the_desk_schema_is_as_plain_as_the_others():
    srv = MCPServer("t", tools=server._tools(True))
    async with Client(srv) as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "fl_desk")
    schema = tool.input_schema
    assert set(schema["required"]) == {"action"} and 100 < len(tool.description) < 700
    for path, key, value in walk(schema):
        assert key not in BANNED, f"{path}: {key}"
        assert not (key == "default" and value is None)
    for name, prop in schema["properties"].items():
        assert "type" in prop or "enum" in prop, name
    assert tool.annotations.destructive_hint is True


async def test_a_shot_returns_text_and_a_picture(screen):
    result = await desk_call({"action": "shot"})
    kinds = [c.type for c in result.content]
    assert kinds == ["text", "image"]
    assert json.loads(result.content[0].text)["size"] == [1568, 882]
    assert base64.b64decode(result.content[1].data).startswith(b"\x89PNG")
    assert result.content[1].mime_type == "image/png"


async def test_clicks_keys_and_text_reach_fl_and_come_back_with_a_picture(screen):
    await desk_call({"action": "shot"})
    out = await desk_call({"action": "click", "x": 784, "y": 441})
    assert json.loads(out.content[0].text) == {"did": "click", "at": [784, 441]}
    assert [c.type for c in out.content] == ["text", "image"]
    assert screen.log[-1][:4] == ("mouse", "click", 900, 500)
    keyed = await desk_call({"action": "key", "keys": "mod+s", "look": False})
    assert [c.type for c in keyed.content] == ["text"] and screen.log[-1] == ("key", "ctrl+s")
    typed = await desk_call({"action": "type", "text": "Lead 2", "look": False})
    assert json.loads(typed.content[0].text)["typed"] == 6 and screen.log[-1] == ("type", "Lead 2")


async def test_desk_errors_are_explained_to_the_model(screen):
    assert (
        "take a screenshot first"
        in (await desk_call({"action": "click", "x": 1, "y": 1}, True)).content[0].text
    )
    assert "needs x and y" in (await desk_call({"action": "double"}, True)).content[0].text
    assert "blocked" in (await desk_call({"action": "key", "keys": "alt+f4"}, True)).content[0].text
    assert "macro needs" in (await desk_call({"action": "macro"}, True)).content[0].text
    screen.front, screen.can_focus = server_browser(), False
    assert (
        "could not bring FL Studio"
        in (await desk_call({"action": "key", "keys": "space"}, True)).content[0].text
    )


def server_browser():
    from tests.fakedesk import BROWSER

    return BROWSER


async def test_status_and_wait_need_no_picture(screen):
    status = await desk_call({"action": "status"})
    assert [c.type for c in status.content] == ["text"]
    assert json.loads(status.content[0].text)["backend"] == "fake"
    waited = await desk_call({"action": "wait", "ms": 20})
    assert json.loads(waited.content[0].text) == {"waited_ms": 20}


async def test_the_script_macro_focuses_the_piano_roll_then_runs_it(screen, wired, tmp_path):
    (tmp_path / "inbox.json").write_text(json.dumps({"serial": 9, "notes": []}))

    def fl_runs(combo):
        (tmp_path / "state.json").write_text(json.dumps({"ts": 1, "serial": 9}))

    screen.on_key = fl_runs
    out = await desk_call({"action": "macro", "macro": "script", "look": False})
    assert json.loads(out.content[0].text)["applied"] is True
    assert screen.log == [("key", "ctrl+alt+y")]


async def test_the_export_macro_names_its_own_file(screen, tmp_path):
    def fl_renders(combo):
        typed = [e for e in screen.log if e[0] == "type"]
        if sum(1 for e in screen.log if e == ("key", "enter")) == 2 and typed:
            Path(typed[0][1]).write_bytes(b"x" * 64)

    screen.on_key = fl_renders
    out = await desk_call({"action": "macro", "macro": "export", "look": False})
    info = json.loads(out.content[0].text)
    assert info["audio"].startswith(str(tmp_path / "exports")) and info["fmt"] == "wav"


async def test_fl_audio_render_uses_the_open_project_when_the_desk_is_on(
    screen, tmp_path, monkeypatch
):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    pytest.importorskip("scipy")
    t = np.arange(48000 * 12) / 48000
    tone = (10 ** (-20 / 20) * np.sin(2 * np.pi * 997 * t)).astype("float32")

    def watch(combo):
        typed = [e for e in screen.log if e[0] == "type"]
        if (
            combo.key == "enter"
            and typed
            and sum(1 for e in screen.log if e == ("key", "enter")) == 2
        ):
            sf.write(typed[0][1], np.stack([tone, tone], axis=1), 48000, subtype="FLOAT")

    screen.on_key = watch
    out = await run("fl_audio", {"action": "render", "fmt": "wav"})
    assert out["render"]["fmt"] == "wav" and out["lufs_i"] == pytest.approx(-20.0, abs=0.2)
    assert ("key", "ctrl+r") in screen.log


async def test_notes_point_at_the_macro_when_the_desk_is_on(screen, wired):
    out = await run("fl_notes", {"notes": [[60, 0, 1]]})
    assert out["next"] == "Call fl_desk macro=script to apply them."


async def test_without_a_supported_system_the_tool_explains(monkeypatch, tmp_path):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    desk.use(None)
    monkeypatch.setattr(desk.sys, "platform", "freebsd14")
    error = (await desk_call({"action": "status"}, True)).content[0].text
    assert "Windows, macOS and Linux" in error


async def test_fl_audio_master_needs_the_desk_and_a_limiter(wired, monkeypatch, tmp_path):
    monkeypatch.setenv("FL_MCP_DESKTOP", "0")
    assert "needs fl_desk" in await run("fl_audio", {"action": "master"}, expect_error=True)


async def test_fl_audio_master_judges_its_file_against_the_loudness_it_aimed_for(
    screen, wired, monkeypatch
):
    """Without a target the run aims for streaming loudness, and its gates must use the same."""
    seen = {}

    class Exporter:
        def export(self, path, fmt):
            return {"audio": str(path)}

    def report(path, goal, ceiling):
        seen["goal"] = goal
        return {}

    monkeypatch.setattr(server.desk, "get", lambda: Exporter())
    monkeypatch.setattr(server.audio, "report", report)
    monkeypatch.setattr(
        server.mastering, "run", lambda call, measure, aim, ceiling: {"aim": aim, "m": measure()}
    )
    out = await run("fl_audio", {"action": "master"})
    assert out["aim"] == seen["goal"] == server.audio.STREAMING_LUFS


async def test_fl_audio_master_brings_the_mix_to_the_target(screen, wired, tmp_path):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    pytest.importorskip("scipy")
    wired.fake.add_master_limiter(gain=0.5)  # Gain shows -30 dB
    t = np.arange(48000 * 10) / 48000

    def fl_exports(combo):
        typed = [e for e in screen.log if e[0] == "type"]
        if (
            combo.key == "enter"
            and typed
            and sum(1 for e in screen.log if e == ("key", "enter")) % 2 == 0
        ):
            gain_db = -60 + 60 * wired.fake.params[("m", 0, 9)][0][1]
            level = 10 ** ((gain_db - 5) / 20)  # louder limiter gain, louder file
            tone = (level * np.sin(2 * np.pi * 997 * t)).astype("float32")
            sf.write(typed[-1][1], np.stack([tone, tone], axis=1), 48000, subtype="FLOAT")

    screen.on_key = fl_exports
    out = await run("fl_audio", {"action": "master", "target": -23.0})
    assert out["reached"] is True and abs(out["passes"][-1]["lufs"] + 23.0) <= 0.5
    assert (
        out["limiter"]["plugin"] == "Fruity Limiter" and out["limiter"]["original_gain_db"] == -30.0
    )
    assert out["limiter"]["final_gain_db"] == pytest.approx(-18.0, abs=1.0)


async def test_parallel_hidden_render_works_while_fl_is_open(wired, mixdown, monkeypatch, tmp_path):
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    seen: list[tuple[str, str, bool]] = []

    def fake_render(project, fmt, *, always_copy=False, **how):
        seen.append((str(project), fmt, always_copy))
        return {
            "audio": str(mixdown),
            "fmt": fmt,
            "seconds": 1.0,
            "copied": True,
            "isolated_desktop": True,
        }

    monkeypatch.setattr(server, "os", NtOs())
    monkeypatch.setattr(server.render, "find_fl", lambda: Path("C:/FL/FL64.exe"))
    monkeypatch.setattr(server.render, "render", fake_render)
    out = await run("fl_audio", {"action": "render", "project": str(flp), "fmt": "wav"})
    assert seen == [(str(flp), "wav", True)]
    assert out["render"]["parallel"] is True and out["render"]["isolated_desktop"] is True


async def test_command_line_render_refuses_when_parallel_unavailable(wired, monkeypatch, tmp_path):
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    monkeypatch.setattr(server.render, "find_fl", lambda: None)
    error = await run("fl_audio", {"action": "render", "project": str(flp)}, expect_error=True)
    assert "FL Studio is open" in error and "fl_desk" in error


async def test_status_include_bar_beat_transform_steps_param_cat_and_profiles(wired, monkeypatch):
    from fl_mcp import paths

    # 1. 3-layer Producer Context & 1-call fl_status(include="summary,probe,log,memory")
    for path, text in (
        (paths.context_dir() / "studio.md", "Prefer 128 BPM house in F#m."),
        (paths.memory_dir() / "arrangement.md", "Keep verse chords sparse."),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    st = await run("fl_status", {"include": "summary,probe,log,memory"})
    assert "summary" in st and "channels" in st["summary"]
    assert st["probe"]["has"]["ui.navigateBrowser"] is True
    assert "log" in st and "traffic" in st
    assert (
        "128 BPM club" not in st["memory"]["studio"] and "128 BPM house" in st["memory"]["studio"]
    )
    assert any(m["name"] == "arrangement" for m in st["memory"]["memory_index"])

    async with Client(server.mcp) as client:
        studio_res = json.loads((await client.read_resource("fl://live/studio")).contents[0].text)
    assert "context" in studio_res and "studio" in studio_res["context"]

    # 2. fl_notes bar|beat timing + transform DSL + readback summary
    n_res = await run(
        "fl_notes",
        {
            "chords": "Am7@1|1:n/8, G7@1|2:1/4@90",
            "transform": "transpose=+2,swing=60,humanize=5,legato=0.95,ramp=60..110,ratchet=2@0.5",
            "replace": True,
        },
    )
    assert n_res["queued"] > 0
    inbox = json.loads((wired.dir / "inbox.json").read_text(encoding="utf-8"))
    assert len(inbox["notes"]) > 6
    (wired.dir / "state.json").write_text(
        json.dumps(
            {
                "ts": __import__("time").time(),
                "serial": inbox["serial"],
                "count": len(inbox["notes"]),
                "notes": inbox["notes"],
            }
        ),
        encoding="utf-8",
    )
    rd = await run("fl_notes", {"read": True})
    assert rd["applied"] is True and rd["summary"]["count"] == len(inbox["notes"])

    # 3. fl_steps grid tiling (*2) & short-grid warning
    s_res = await run("fl_steps", {"channel": 0, "grid": "x...x...x...x...*2"})
    for swing, ticks in ((62.4, 6), (49, None), (6, 6)):
        await run("fl_steps", {"channel": 0, "grid": "xx..", "swing": swing})
        steps = wired.fake.chans[0]["sp"]
        assert {v for k, v in steps.items() if k[2] == 7} == ({ticks} if ticks else set()), swing
    assert len(s_res["on"]) == 8 and s_res["on"][-1] == 28
    short_res = await run("fl_steps", {"channel": 0, "grid": "x...", "length": 32})
    assert "warning" in short_res

    # 4. fl_param semantic category filter (cat:Filter)
    wired.fake.params[("c", 2, -1)] = [
        ["Filter Cutoff Frequency", 0.5, "hz"],
        ["LFO Rate", 0.3, "hz"],
        ["Filter Resonance", 0.2, "%"],
    ]
    cat_res = await run("fl_param", {"target": "channel", "index": 2, "find": "cat:Filter"})
    assert [r[1] for r in cat_res["rows"]] == ["Filter Cutoff Frequency", "Filter Resonance"]

    # 5. Tool profiles & FL_MCP_READONLY guard
    compact = [t.name for t in server._tools(False, profile="compact")]
    ro_tools = [t.name for t in server._tools(True, profile="read-only")]
    assert len(compact) == 7 and "fl_desk" not in ro_tools and "fl_set" not in ro_tools
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    err = await run("fl_set", {"kind": "mixer", "index": 1, "volume": 0.4}, expect_error=True)
    assert "read-only mode active" in err
    assert (await run("fl_status"))["bpm"] > 0
    monkeypatch.delenv("FL_MCP_READONLY", raising=False)


async def test_a_parameter_the_tool_does_not_have_is_refused_by_name(wired):
    """The SDK drops unknown arguments: `set=` in place of `settings=` then listed parameters
    and changed nothing, with no sign of it."""
    text = await run(
        "fl_param",
        {"target": "channel", "index": 0, "set": "Volume=0.5", "valeu": 1},
        expect_error=True,
    )
    assert "fl_param has no parameter 'set', 'valeu'. Did you mean settings, value?" in text
    assert "Its parameters: target, index, slot, view, find, param, value, real, settings" in text
    assert "errors.pydantic.dev" not in text
    # a client's own bookkeeping field is let through
    assert "bpm" in await run("fl_status", {"_note": "x"})
    assert server._near("vol", ["volume", "pan"]) == "volume"
    assert server._near("trck", ["track", "index"]) == "track"
    assert server._near("zz", ["track", "index"]) is None
    unknown = await run("fl_status", {"colour": 1}, expect_error=True)
    assert "has no parameter 'colour'. Its parameters:" in unknown  # nothing near: no guess


def export(folder, notes, **more):
    state = {"ts": 1, "serial": 1, "count": len(notes), "notes": notes, **more}
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")


async def test_a_transform_of_the_roll_keeps_all_the_notes_have(wired):
    export(wired.dir, [[60, 0, 1, 100], [62, 1, 1, 0]], extras={"0": {"slide": True, "c": 3}})
    out = await run("fl_notes", {"transform": "transpose=12"})
    assert out["queued"] == 2 and out["cleared"] is True
    inbox = json.loads((wired.dir / "inbox.json").read_text(encoding="utf-8"))
    assert inbox["notes"] == [[72, 0, 1, 100, {"slide": True, "c": 3}], [74, 1, 1, 1]]


async def test_a_transform_with_replace_does_not_empty_the_roll(wired):
    export(wired.dir, [[60, 0, 1, 100]])
    out = await run("fl_notes", {"transform": "transpose=12", "replace": True})
    assert out["queued"] == 1 and out["cleared"] is True
    for other in ({"delete": [[60]]}, {"clear": "roll"}):
        args = {"transform": "transpose=12", **other}
        assert "send it alone" in await run("fl_notes", args, expect_error=True)


@pytest.mark.parametrize(
    "state, message",
    [
        ({"notes": []}, "No export to transform"),
        ({"notes": [[60, k / 4, 0.2, 90] for k in range(1001)]}, "has 1001 notes"),
        ({"notes": [[60, 0, 1, 90]], "count": 2500}, "has 2500 notes"),
        ({"notes": [[60, 0, 1, 90]], "at": [5, 9]}, "is of channel 5, pattern 9, not of"),
        ({"notes": [[120, 0, 1, 90]]}, "takes note 120 out of 0-127"),
    ],
)
async def test_a_transform_that_would_lose_notes_is_refused(wired, state, message):
    export(wired.dir, **state)
    text = await run("fl_notes", {"transform": "transpose=12", "channel": 0}, expect_error=True)
    assert message in text and not (wired.dir / "inbox.json").exists()


async def test_notes_on_one_place_are_counted_once(wired):
    notes = [[60, 0, 1, 90], [60, 0, 2, 100], [60, 0, 1, 90, {"color": 4}], [64, 0, 1]]
    out = await run("fl_notes", {"notes": notes})
    assert (out["queued"], out["joined"]) == (3, 1)
    inbox = json.loads((wired.dir / "inbox.json").read_text(encoding="utf-8"))
    assert inbox["notes"][0] == [60, 0, 2, 100]


async def test_clearing_the_queue_also_clears_the_copy_in_the_script(wired, monkeypatch, tmp_path):
    from fl_mcp import install

    script = tmp_path / "FL MCP.pyscript"
    script.write_text('DIR = "x"\n_BAKED = None  # @BAKED@\n', encoding="utf-8")
    monkeypatch.setattr(install, "targets", lambda _dir=None: (tmp_path / "device.py", script))
    await run("fl_notes", {"notes": [[61, 0, 1]]})
    assert "[61, 0.0, 1.0, 100]" in script.read_text(encoding="utf-8")
    assert await run("fl_notes", {"clear": "queue"}) == {"cleared_queue": True}
    assert "_BAKED = {}  # @BAKED@" in script.read_text(encoding="utf-8")


async def test_an_error_nobody_foresaw_is_told_to_the_client(wired, monkeypatch):
    def broken(*_):
        return {}["gone"]

    monkeypatch.setattr(server.library, "classify_name", broken)
    monkeypatch.setattr(server.library, "measure", lambda path: {})
    said = await run("fl_library", {"action": "info", "path": "a.wav"}, expect_error=True)
    assert "a fault in FL-MCP" in said and "KeyError 'gone' (test_server.py:" in said
    monkeypatch.setattr(server.library, "measure", lambda path: open(path))
    said = await run("fl_library", {"action": "info", "path": "gone.wav"}, expect_error=True)
    assert "gone.wav" in said and "a fault" not in said
