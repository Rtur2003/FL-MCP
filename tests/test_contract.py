"""The contracts: FL's API as the script uses it (against the official stubs), and the frozen tool
schemas and bridge protocol that clients and older installs rely on."""

import ast
import asyncio
import copy
import inspect
import json
import re
from pathlib import Path

import midi
import pytest

from fl_mcp import bridge, contract, server
from fl_mcp.bridge import FLError
from tests.fakefl import MODULES, SCRIPT
from tests.names import NAMES

STUBS = {module.__name__: module for module in MODULES}
TREE = ast.parse(SCRIPT.read_text(encoding="utf-8"))


def fl_attribute(node):
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in STUBS | {"midi": midi}
    )


def test_calls_match_stub_signatures():
    checked, problems = 0, []
    for node in ast.walk(TREE):
        if not (isinstance(node, ast.Call) and fl_attribute(node.func)):
            continue
        module, name = STUBS.get(node.func.value.id), node.func.attr
        if module is None:
            continue
        fn = getattr(module, name, None)
        if fn is None:
            problems.append(f"{node.func.value.id}.{name} does not exist")
            continue
        args = [object()] * len(node.args)
        kwargs = {k.arg: object() for k in node.keywords}
        try:
            inspect.signature(fn).bind(*args, **kwargs)
        except TypeError as exc:
            problems.append(f"{node.func.value.id}.{name}: {exc} (line {node.lineno})")
        checked += 1
    assert not problems, "\n".join(problems)
    assert checked > 70  # guards against a vacuous pass


def test_every_referenced_attribute_exists():
    missing = [
        f"{node.value.id}.{node.attr}"
        for node in ast.walk(TREE)
        if fl_attribute(node) and not hasattr({**STUBS, "midi": midi}[node.value.id], node.attr)
    ]
    assert not missing, missing


def test_midi_output_is_called_with_a_single_packed_message():
    bound = inspect.signature(STUBS["device"].midiOutMsg).bind(0xBF | (102 << 8) | (5 << 16))
    assert bound.arguments


def test_call_allowlist_only_names_real_modules():
    import importlib.util

    spec = importlib.util.spec_from_file_location("allow", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert set(script._MODS) <= set(STUBS) - {"device"}
    for name, module in script._MODS.items():
        assert module is STUBS[name]


def test_script_header_is_what_fl_expects():
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# name=FL MCP"
    assert lines[1] == "# supportedDevices=FL MCP"


def test_script_stays_compatible_with_older_embedded_pythons():
    names = ("Match", "NamedExpr", "TypeAlias")  # TypeAlias exists only in ast of Python 3.12+
    banned = tuple(getattr(ast, name) for name in names if hasattr(ast, name))
    for node in ast.walk(TREE):
        assert not isinstance(node, banned), f"line {node.lineno}"
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            # `a | b` on types is 3.10+; on ints it is fine
            assert not isinstance(node.left, ast.Name) or node.left.id != "None"
    assert "removeprefix" not in SCRIPT.read_text(encoding="utf-8")


# ---- the frozen contract is what the code does

LIVE = contract.live_contract()
ROOT = Path(__file__).resolve().parent.parent


def test_the_code_keeps_the_frozen_contract():
    frozen = contract.frozen_contract()
    diff = contract.diff_contract(frozen, LIVE)
    assert not diff.changes, "python -m fl_mcp.contract --update\n" + "\n".join(map(str, diff[0]))
    assert frozen == LIVE and contract.contract_problems(frozen, LIVE) == []


def test_it_covers_every_tool_as_a_client_sees_it():
    tools = LIVE["schema"]["tools"]
    assert list(tools) == [*NAMES, "fl_desk"] and len(NAMES) == 14
    assert [n for n, t in tools.items() if t.get("optional")] == ["fl_desk"]
    seen = asyncio.run(server.mcp.list_tools())
    seen = [t.model_dump(by_alias=True, exclude_none=True) for t in seen if t.name in NAMES]
    assert [{"name": n, **tools[n]} for n in NAMES] == seen
    assert contract.schema_chars(LIVE) == len(json.dumps(seen)) <= 16250
    assert LIVE["schema"]["max_chars"] == 16250


def test_a_profile_or_the_desktop_switch_does_not_change_the_contract(monkeypatch):
    monkeypatch.setenv("FL_MCP_PROFILE", "read-only")
    monkeypatch.setenv("FL_MCP_DESKTOP", "stealth")
    assert contract.live_contract() == LIVE


def test_it_covers_the_link_as_the_script_speaks_it(fl):
    link = LIVE["protocol"]
    assert set(link["ops"]) == {*fl.script._OPS, "box", "again"}
    assert link["modules"] == sorted(fl.script._MODS)
    assert {k: set(v) for k, v in link["ops"]["set"]["sets"].items()} == {
        k: set(v) | ({"send", "level"} if k == "mixer" else set())
        for k, v in fl.script._SETTERS.items()
    }
    assert link["ops"]["ui"]["sets"]["key"] == sorted(fl.script._KEYS)
    answer = fl.call({"o": "ping"})
    assert set(link["handshake"]) == {*answer, "box", "sum"}  # files are off in the tests
    frame = link["frame"]
    assert (frame["request_channel"], frame["answer_channel"]) == (15, 16)
    assert [frame[k] for k in ("begin", "data", "sum_a", "sum_b")] == [102, 103, 104, 105]
    assert tuple(frame["sums_of_FL_MCP"]) == fl.script._sums(b"FL MCP")
    assert link["files"]["crc_of_FL_MCP"] == fl.script._digest(b"FL MCP")
    assert link["request"] == ["fb", "o"] and link["answer"] == ["box", "e", "ok", "r"]


@pytest.mark.parametrize(
    "op", sorted(k for k, v in LIVE["protocol"]["ops"].items() if "needs" in v)
)
def test_a_field_listed_as_needed_is_needed(fl, op):
    if op == "box":
        pytest.skip("the frame of a file, not a command")
    fields = LIVE["protocol"]["ops"][op]["needs"]
    with pytest.raises(FLError, match="KeyError: '(" + "|".join(fields) + ")'"):
        fl.call({"o": op, "k": "mixer"})


def test_only_fields_read_on_every_call_count_as_needed():
    source = """
def _op_x(r):
    a = r["a"]
    b = r["b"] if r.get("b") else r.get("c") or r["d"]
    if a == "q":
        print(r["e"])
    for n in r["f"]:
        print(r["g"])
    if a == "z":
        return b
    return r["h"]
"""
    got = contract._Script(source).request("_op_x")
    assert got == {"needs": ["a", "f"], "reads": list("abcdefgh"), "words": {"a": ["q", "z"]}}


def test_words_are_read_from_the_commands_that_tell_them_apart():
    ops = LIVE["protocol"]["ops"]
    assert {"play", "tempo", "savenew", "undo", "redo"} <= set(ops["tr"]["words"]["a"])
    assert {"many", "io", "enum"} <= set(ops["param"]["words"]["a"])
    assert ops["list"]["words"]["k"] == ["channels", "mixer", "patterns", "playlist", "plugins"]
    assert {"p", "r", "u", "v"} <= set(ops["param"]["reads"])  # one of a `set` list has them
    assert ops["steps"]["needs"] == ["c"] and "vel" in ops["steps"]["reads"]
    assert ops["eq"]["needs"] == ["b", "i"] and ops["gain"].get("needs") is None


def test_the_server_and_its_script_speak_the_same_protocol(monkeypatch):
    assert contract.sides_differ() == []
    for name, value in (
        ("PROTO", 2),
        ("SCRIPT_VERSION", 1),
        ("REQ_CH", 3),
        ("DATA", 99),
        ("BOX_IN", "other.json"),
        ("BOX_MAX", 5),
        ("MAX_REQ", 20001),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(bridge, name, value)
            assert len(contract.sides_differ()) == 1, name
            assert contract.contract_problems(LIVE, LIVE) == contract.sides_differ()


# ---- every difference gets the version step it needs


def prop(tool, name):
    return lambda c: c["schema"]["tools"][tool]["inputSchema"]["properties"][name]


def edited(change):
    new = copy.deepcopy(LIVE)
    change(new)
    return new


def schema(tool):
    return lambda c: c["schema"]["tools"][tool]["inputSchema"]


def hints(tool):
    return lambda c: c["schema"]["tools"][tool]["annotations"]


SCHEMA_CASES = {
    "tool removed": ("major", lambda c: c["schema"]["tools"].pop("fl_mix")),
    "tool added": ("minor", lambda c: c["schema"]["tools"].update(fl_new=LIVE_TOOL)),
    "tool made optional": ("major", lambda c: c["schema"]["tools"]["fl_ui"].update(optional=True)),
    "tool always on": ("minor", lambda c: c["schema"]["tools"]["fl_desk"].pop("optional")),
    "tool text": ("patch", lambda c: c["schema"]["tools"]["fl_ui"].update(description="other")),
    "answer schema": ("minor", lambda c: c["schema"]["tools"]["fl_ui"].update(outputSchema={})),
    "parameter removed": ("major", lambda c: schema("fl_set")(c)["properties"].pop("pan")),
    "parameter added": (
        "minor",
        lambda c: schema("fl_set")(c)["properties"].update(width={"type": "number"}),
    ),
    "required parameter added": (
        "major",
        lambda c: (
            schema("fl_set")(c)["properties"].update(width={"type": "number"}),
            schema("fl_set")(c)["required"].append("width"),
        ),
    ),
    "parameter now required": ("major", lambda c: schema("fl_set")(c)["required"].append("pan")),
    "parameter now optional": ("minor", lambda c: schema("fl_set")(c)["required"].remove("index")),
    "first required parameter": ("major", lambda c: schema("fl_mix")(c).update(required=["bar"])),
    "unknown parameters": (
        "major",
        lambda c: schema("fl_set")(c).update(additionalProperties=False),
    ),
    "value removed": ("major", lambda c: prop("fl_audio", "fmt")(c)["enum"].remove("ogg")),
    "value added": ("minor", lambda c: prop("fl_audio", "fmt")(c)["enum"].append("aiff")),
    "values listed": ("major", lambda c: prop("fl_set", "name")(c).update(enum=["a"])),
    "values open": ("minor", lambda c: prop("fl_audio", "fmt")(c).pop("enum")),
    "values in another order": ("none", lambda c: prop("fl_audio", "fmt")(c)["enum"].reverse()),
    "whole numbers only": ("major", lambda c: prop("fl_set", "pan")(c).update(type="integer")),
    "fractions too": ("minor", lambda c: prop("fl_set", "index")(c).update(type="number")),
    "other type": ("major", lambda c: prop("fl_set", "index")(c).update(type="string")),
    "any type": ("minor", lambda c: prop("fl_set", "index")(c).pop("type")),
    "type of a list's items": (
        "major",
        lambda c: prop("fl_steps", "on")(c).update(items={"type": "string"}),
    ),
    "a list's items open": ("minor", lambda c: prop("fl_steps", "on")(c).update(items={})),
    "items no longer said": ("major", lambda c: prop("fl_steps", "on")(c).pop("items")),
    "higher minimum": ("major", lambda c: prop("fl_steps", "channel")(c).update(minimum=1)),
    "lower minimum": ("minor", lambda c: prop("fl_steps", "length")(c).update(minimum=0)),
    "no minimum": ("minor", lambda c: prop("fl_steps", "channel")(c).pop("minimum")),
    "new minimum": ("major", lambda c: prop("fl_set", "pan")(c).update(minimum=-1)),
    "lower maximum": ("major", lambda c: prop("fl_list", "count")(c).update(maximum=100)),
    "higher maximum": ("minor", lambda c: prop("fl_list", "count")(c).update(maximum=300)),
    "new maximum": ("major", lambda c: prop("fl_set", "pan")(c).update(maximum=1)),
    "other default": ("major", lambda c: prop("fl_list", "count")(c).update(default=20)),
    "new default": ("major", lambda c: prop("fl_mix", "track")(c).update(default=0)),
    "a rule not known here": ("major", lambda c: prop("fl_set", "name")(c).update(pattern="a")),
    "parameter text": ("patch", lambda c: prop("fl_set", "pan")(c).update(description="other")),
    "parameter text gone": ("patch", lambda c: prop("fl_set", "pan")(c).pop("description")),
    "deprecated": ("minor", lambda c: prop("fl_set", "pan")(c).update(deprecated=True)),
    "no longer read only": ("major", lambda c: hints("fl_list")(c).update(readOnlyHint=False)),
    "read only": ("minor", lambda c: hints("fl_set")(c).update(readOnlyHint=True)),
    "destructive": ("major", lambda c: hints("fl_set")(c).update(destructiveHint=True)),
    "not destructive": ("minor", lambda c: hints("fl_call")(c).update(destructiveHint=False)),
    "no longer repeatable": ("major", lambda c: hints("fl_set")(c).pop("idempotentHint")),
    "a hint that says the default": (
        "none",
        lambda c: hints("fl_set")(c).update(readOnlyHint=False),
    ),
    "reaches the network": ("major", lambda c: hints("fl_set")(c).update(openWorldHint=True)),
    "all hints gone": ("major", lambda c: c["schema"]["tools"]["fl_list"].pop("annotations")),
    "tool title": ("patch", lambda c: hints("fl_set")(c).update(title="Set")),
    "larger budget": ("minor", lambda c: c["schema"].update(max_chars=16500)),
    "smaller budget": ("patch", lambda c: c["schema"].update(max_chars=16240)),
}
LIVE_TOOL = LIVE["schema"]["tools"]["fl_list"]


def op(name):
    return lambda c: c["protocol"]["ops"][name]


PROTOCOL_CASES = {
    "command removed": ("major", lambda c: c["protocol"]["ops"].pop("peaks")),
    "command added": ("minor", lambda c: c["protocol"]["ops"].update(tap={"reads": ["n"]})),
    "field removed": ("major", lambda c: op("steps")(c)["reads"].remove("vel")),
    "field added": ("minor", lambda c: op("steps")(c)["reads"].append("rep")),
    "field of a command without any": ("minor", lambda c: op("diag")(c).update(reads=["n"])),
    "field now required": ("major", lambda c: op("steps")(c)["needs"].append("p")),
    "field now optional": ("minor", lambda c: op("eq")(c)["needs"].remove("b")),
    "word removed": ("major", lambda c: op("tr")(c)["words"]["a"].remove("savenew")),
    "word added": ("minor", lambda c: op("tr")(c)["words"]["a"].append("tap")),
    "property removed": ("major", lambda c: op("set")(c)["sets"]["mixer"].remove("arm")),
    "property added": ("minor", lambda c: op("set")(c)["sets"]["channel"].append("pitch")),
    "module removed": ("major", lambda c: c["protocol"]["modules"].remove("ui")),
    "module added": ("minor", lambda c: c["protocol"]["modules"].append("device")),
    "controller number": ("major", lambda c: c["protocol"]["frame"].update(begin=90)),
    "channel": ("major", lambda c: c["protocol"]["frame"].update(request_channel=1)),
    "checksum": ("major", lambda c: c["protocol"]["frame"].update(sums_of_FL_MCP=[1, 2])),
    "file name": ("major", lambda c: c["protocol"]["files"].update(request="in.json")),
    "shorter requests": ("major", lambda c: c["protocol"]["limits"].update(request=8192)),
    "longer requests": ("minor", lambda c: c["protocol"]["limits"].update(request=20000)),
    "answer field removed": ("major", lambda c: c["protocol"]["answer"].remove("e")),
    "handshake field removed": ("major", lambda c: c["protocol"]["handshake"].remove("proto")),
    "handshake field added": ("minor", lambda c: c["protocol"]["handshake"].append("os")),
}


@pytest.mark.parametrize("name", SCHEMA_CASES)
def test_a_schema_change_asks_for_the_right_version(name):
    level, change = SCHEMA_CASES[name]
    diff = contract.diff_contract(LIVE, edited(change))
    assert (diff.level(), diff.level("schema"), diff.level("protocol")) == (level, level, "none")
    assert len(diff.changes) == (level != "none") or name in ("all hints gone",), diff


@pytest.mark.parametrize("name", PROTOCOL_CASES)
def test_a_protocol_change_asks_for_the_right_version(name):
    level, change = PROTOCOL_CASES[name]
    diff = contract.diff_contract(LIVE, edited(change))
    assert (diff.level(), diff.level("protocol"), diff.level("schema")) == (level, level, "none")
    assert len(diff.changes) == 1, diff


def test_the_largest_change_decides():
    new = edited(lambda c: [case[1](c) for case in list(SCHEMA_CASES.values())[3:7]])
    assert {c.level for c in contract.diff_contract(LIVE, new).changes} == {
        "major",
        "minor",
        "patch",
    }
    assert contract.diff_contract(LIVE, new).level() == "major"


def test_a_change_of_the_script_shows(monkeypatch):
    source = SCRIPT.read_text(encoding="utf-8")

    def after(old, new):
        assert source.count(old) >= 1, old
        script = contract._Script(source.replace(old, new))
        monkeypatch.setattr(contract, "_read_script", lambda: script)
        return contract.diff_contract(LIVE, contract.live_contract())

    assert after("VERSION = 12", "VERSION = 12").changes == []
    for old, new, level, where in (
        ('    "peaks": _op_peaks,\n', "", "major", "ops"),
        (
            '    "peaks": _op_peaks,\n',
            '    "peaks": _op_peaks,\n    "p2": _op_peaks,\n',
            "minor",
            "ops",
        ),
        ('    "ui": ui,\n', "", "major", "modules"),
        ('elif a == "savenew":', 'elif a == "save_as":', "major", "ops.tr.a"),
        ('tracks = r["t"]', 'tracks = r["tracks"]', "major", "ops.peaks"),
        ('r.get("sw") or 0', 'r["sw"]', "major", "ops.grid"),
        (
            "_MAX_IN, _MAX_OUT = 20000, 8192",
            "_MAX_IN, _MAX_OUT = 20000, 4096",
            "major",
            "limits.answer",
        ),
    ):
        diff = after(old, new)
        assert diff.level() == level and where in {c.where for c in diff.changes}, old


# ---- versions


def test_versions_step_up_by_the_largest_change():
    assert contract.next_version("1.9.3", "major") == "2.0.0"
    assert contract.next_version("1.9.3", "minor") == "1.10.0"
    assert contract.next_version("1.9.3", "patch") == "1.9.4"
    assert contract.next_version("1.9.3", "none") == "1.9.3"
    link = contract.parse_version(contract.PROTOCOL_VERSION)
    assert link == (bridge.PROTO, bridge.SCRIPT_VERSION, 0)


def test_a_change_without_its_version_is_refused():
    now = contract.SCHEMA_VERSION
    patch, minor, major = (contract.next_version(now, step) for step in contract.LEVELS[1:])
    cases = (
        ("patch", "tool text", {patch, minor, major}),
        ("minor", "value added", {minor, major}),
        ("major", "value removed", {major}),
    )
    for level, name, enough in cases:
        new = edited(SCHEMA_CASES[name][1])
        for version in (now, patch, minor, major):
            new["schema"]["version"] = version
            problems = contract.version_problems(LIVE, new)
            assert (problems == []) == (version in enough), (level, version)
        assert contract.version_problems(new, LIVE)  # and it never goes back
    new = edited(PROTOCOL_CASES["command added"][1])
    assert contract.version_problems(LIVE, new) == [
        f"PROTOCOL_VERSION is {contract.PROTOCOL_VERSION}: a minor change needs "
        f"{bridge.PROTO}.{bridge.SCRIPT_VERSION + 1}.0 or higher"
    ]


def test_the_budget_is_part_of_the_contract():
    new = edited(lambda c: c["schema"].update(max_chars=contract.schema_chars(LIVE) - 1))
    assert any("at most" in p for p in contract.contract_problems(LIVE, new))


def test_what_works_with_what():
    ok = contract.compatible
    assert ok("1.9.0", "1.9.0") and ok("1.10.0", "1.9.0") and ok("1.9.1", "1.9.0")
    assert not ok("1.8.9", "1.9.0") and not ok("2.0.0", "1.9.0") and not ok("1.9.0", "2.0.0")
    for text in ("1.9", "None.9.0", "v1.9.0", "1.9.0-rc1", ""):
        with pytest.raises(ValueError, match="not a version"):
            ok(text, "1.9.0")


def test_a_later_script_still_serves_this_server(fl):
    fl.script.VERSION = bridge.SCRIPT_VERSION + 5
    assert fl.call({"o": "status"})["bpm"] == 140.0


def test_a_script_of_another_protocol_is_refused_with_what_to_update(fl):
    fl.script.PROTO = bridge.PROTO + 1
    fl.script.VERSION = bridge.SCRIPT_VERSION + 5
    with pytest.raises(
        FLError, match=r"server is outdated.*protocol 2, the server 1\. Update fl-mcp"
    ):
        fl.call({"o": "status"})
    fl.script.PROTO = bridge.PROTO - 1
    with pytest.raises(FLError, match="script in FL Studio is outdated.*fl-mcp install"):
        fl.call({"o": "status"})
    fl.script.PROTO = "one"
    with pytest.raises(FLError, match="script in FL Studio is outdated"):
        fl.call({"o": "status"})
    assert fl.bridge.info is None
    fl.script.PROTO = bridge.PROTO
    assert fl.call({"o": "status"})["bpm"] == 140.0


# ---- the command


@pytest.fixture
def copy_of_it(monkeypatch, tmp_path):
    path = tmp_path / "contract.json"
    monkeypatch.setattr(contract, "_path", lambda: path)
    return path


def test_the_file_is_written_only_with_the_version_it_needs(copy_of_it, monkeypatch, capsys):
    assert contract.main(["--update"]) == 0  # the first one
    text = copy_of_it.read_bytes()
    assert json.loads(text) == LIVE and b"\r" not in text and text.endswith(b"}\n")
    assert max(map(len, text.decode().splitlines())) < 700
    assert contract.main([]) == 0
    assert "no change" in capsys.readouterr().out

    old = edited(lambda c: prop("fl_audio", "fmt")(c)["enum"].remove("zip"))
    copy_of_it.write_text(contract.as_text(old), encoding="utf-8")
    assert contract.main([]) == 1 and contract.main(["--update"]) == 1
    out = capsys.readouterr()
    assert "minor  schema    fl_audio.fmt: value 'zip' added" in out.out
    now = contract.SCHEMA_VERSION
    needed = contract.next_version(now, "minor")
    assert f"SCHEMA_VERSION is {now}: a minor change needs {needed} or higher" in out.err
    assert json.loads(copy_of_it.read_text(encoding="utf-8")) == old
    monkeypatch.setattr(contract, "SCHEMA_VERSION", needed)
    assert contract.main([]) == 1 and "run with --update" in capsys.readouterr().err
    assert contract.main(["--update"]) == 0 and contract.main([]) == 0


def test_a_release_is_compared_with_the_one_before(copy_of_it, tmp_path, monkeypatch, capsys):
    release = tmp_path / "release.json"
    release.write_text(contract.as_text(edited(SCHEMA_CASES["value removed"][1])), "utf-8")
    assert contract.main(["--against", str(release)]) == 1 and not copy_of_it.exists()
    needed = contract.next_version(contract.SCHEMA_VERSION, "minor")
    monkeypatch.setattr(contract, "SCHEMA_VERSION", needed)
    assert contract.main(["--against", str(release)]) == 0 and not copy_of_it.exists()
    assert "minor change" in capsys.readouterr().out
    assert contract.main(["--against", str(release), "--update"]) == 0 and copy_of_it.exists()


def test_the_frozen_file_is_what_the_command_writes():
    text = contract._path().read_text(encoding="utf-8")
    assert text == contract.as_text(json.loads(text)) + "\n"


# ---- the documents


@pytest.mark.parametrize("name", ["CONTRACT", "MIGRATION"])
def test_the_documents_name_only_what_exists(name):
    text = (ROOT / "docs" / f"{name}.md").read_text(encoding="utf-8")
    code = {p: p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py")}
    tools = LIVE["schema"]["tools"]
    assert set(re.findall(r"\bfl_[a-z]+\b", text)) - {"fl_mcp"} <= set(tools)
    calls = re.findall(r"\b(fl_[a-z]+)\(([^)]*)\)", text)
    assert calls or name == "CONTRACT"
    for tool, args in calls:
        known = tools[tool]["inputSchema"]["properties"]
        for key, value in re.findall(r"(\w+)=(\"[^\"]*\"|[^,]+)", args):
            assert key in known, f"{tool}({key}=)"
            if "enum" in known[key]:
                for word in re.findall(r"[a-z_]+", value):
                    assert word in known[key]["enum"], f"{tool}({key}={value})"
    every = "\n".join(code.values())
    for env in set(re.findall(r"\bFL_MCP_[A-Z_]+\b", text)):
        assert env in every, env
    cli = (ROOT / "src/fl_mcp/cli.py").read_text(encoding="utf-8")
    for command in set(re.findall(r"`fl-mcp ([a-z]+)", text)):
        assert f'"{command}"' in cli, command
    for link in re.findall(r"\]\(([^)#]+)[^)]*\)", text):
        assert link.startswith("https://") or (ROOT / "docs" / link).exists(), link
