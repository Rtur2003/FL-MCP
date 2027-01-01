"""The Claude Code plugin, the guides it is generated from, and the MCP prompts and resources."""

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from mcp import Client

from fl_mcp import __version__, guides, server
from tests.names import NAMES

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parent.parent


def load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_plugin", ROOT / "scripts" / "build_plugin.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load_builder()


def front_matter(text):
    """(fields, body). Values are plain words or JSON strings, which YAML reads the same way."""
    head, _, rest = text.partition("\n---\n")
    assert head.startswith("---\n")
    fields = {}
    for line in head[4:].splitlines():
        key, _, value = line.partition(": ")
        fields[key] = json.loads(value) if value.startswith('"') else value
    return fields, rest


# ---- the generated files are the committed files


def test_the_committed_plugin_is_what_the_guides_generate():
    assert builder.stale(builder.generate()) == []


def test_a_hand_edited_skill_is_noticed(tmp_path):
    files = builder.generate()
    for path, text in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    assert builder.stale(files, tmp_path) == []
    (tmp_path / "plugin/skills/mix/SKILL.md").write_text("changed", encoding="utf-8")
    (tmp_path / "plugin/skills/extra.md").write_text("stray", encoding="utf-8")
    assert builder.stale(files, tmp_path) == [
        Path("plugin/skills/mix/SKILL.md"),
        Path("plugin/skills/extra.md"),
    ]


# ---- the plugin is well formed


def test_the_manifest_and_marketplace_are_consistent():
    plugin = json.loads((ROOT / "plugin/.claude-plugin/plugin.json").read_text("utf-8"))
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text("utf-8"))
    assert plugin["name"] == "fl-studio" and plugin["version"] == __version__
    assert not re.match(r"(claude|anthropic|cc-plugin)", plugin["name"])
    entry = market["plugins"][0]
    assert market["name"] == "fl-mcp" and entry["name"] == plugin["name"]
    assert entry["source"] == "./plugin" and entry["version"] == plugin["version"]
    assert (ROOT / entry["source"] / ".claude-plugin" / "plugin.json").is_file()
    for key, option in plugin["userConfig"].items():
        assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
        assert {"type", "title", "description"} <= set(option)


def test_the_mcp_config_only_uses_declared_options_and_real_env_names():
    plugin = json.loads((ROOT / "plugin/.claude-plugin/plugin.json").read_text("utf-8"))
    config = json.loads((ROOT / "plugin/.mcp.json").read_text("utf-8"))
    server_config = config["mcpServers"]["fl-studio"]
    used = set()
    for name, value in server_config["env"].items():
        used |= set(re.findall(r"\$\{user_config\.(\w+)\}", value))
        assert name in {"FL_MCP_DESKTOP", "FL_MCP_PORT"}  # free: it asks for no licence
    assert used <= set(plugin["userConfig"]) and server_config["command"] == "uvx"
    assert server_config["args"][-1] == "fl-mcp"


@pytest.mark.parametrize("key", list(guides.TOPICS))
def test_each_skill_has_valid_front_matter_and_a_sane_size(key):
    text = (ROOT / f"plugin/skills/{key}/SKILL.md").read_text("utf-8")
    meta, body = front_matter(text)
    assert meta["name"] == key and re.fullmatch(r"[a-z][a-z0-9-]*", key)
    assert len(meta["description"]) + len(meta["when_to_use"]) <= 1536
    assert meta["when_to_use"].startswith("Use when")
    assert text.count("\n") < 500 and "{{" not in text and body.lstrip().startswith("# ")


@pytest.mark.parametrize("name", list(builder.AGENTS))
def test_each_agent_has_a_description_and_names_real_tools_and_skills(name):
    text = (ROOT / f"plugin/agents/{name}.md").read_text("utf-8")
    meta, body = front_matter(text)
    assert meta["name"] == name and re.fullmatch(r"[a-z][a-z-]*", name)
    assert 40 < len(meta["description"]) < 400 and " Use " in meta["description"]
    assert set(re.findall(r"\bfl_[a-z]+\b", body)) <= {*NAMES, "fl_desk"}
    for tool, value in re.findall(r"\b(fl_[a-z]+) action=([a-z]+)", body):
        assert value in tool_actions()[tool], f"{name}: {tool} has no action {value}"
    skills = re.search(r"Follow the (.+?) skills? of this plugin", body).group(1)
    assert set(re.findall(r"[a-z]+", skills)) - {"and"} <= set(guides.TOPICS)


def test_the_reviewer_agent_is_told_what_it_may_not_touch():
    body = builder.AGENTS["project-reviewer"][1]
    allowed, _, banned = body.partition("Not allowed:")
    assert "you change nothing" in allowed and "fl_set" in banned and "fl_call" in banned


@pytest.mark.skipif(shutil.which("claude") is None, reason="needs the claude CLI")
def test_claude_accepts_the_plugin_and_the_marketplace(tmp_path):
    base = __import__("os").environ
    env = {
        **{
            k: v
            for k, v in base.items()
            if k.upper() in ("SYSTEMROOT", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE")
        },
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "PATH": base["PATH"],
        "HOME": str(tmp_path),
    }
    for target in ("plugin", "."):
        done = subprocess.run(
            ["claude", "plugin", "validate", target, "--strict"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout + done.stderr


# ---- the guides tell the truth about the tools


def tool_parameters():
    params = set()
    for tool in server._tools(True):
        params |= set(tool.parameters.get("properties", {}))
    return params


def tool_actions():
    """What each tool's `action` (or fl_list / fl_set `kind`) accepts."""
    out = {}
    for tool in server._tools(True):
        props = tool.parameters.get("properties", {})
        out[tool.name] = set(props.get("action", {}).get("enum", []))
        out[tool.name + ".kind"] = set(props.get("kind", {}).get("enum", []))
    return out


def code_spans(text):
    return re.findall(r"`([^`\n]+)`", text)


def recipe_arguments():
    """What the small languages take as key=value: chop recipes, moves, patches, sounds."""
    from fl_mcp import chop, oneshot, patches, vocal
    from fl_mcp.music import genres, moves, theory

    source = Path(chop.__file__).read_text(encoding="utf-8")
    found = re.findall(r'(?:_num|_need)\(\s*op, "(\w+)"|op\.get\(\s*"(\w+)"|op\["(\w+)"\]', source)
    words = {name for group in found for name in group if name} | set(moves.MOVES)
    words |= {"note", "beats"}.union(*map(oneshot.shapes, oneshot.KINDS))
    words |= {*genres.ROLE_ORDER, vocal.ROLE}  # of `sounds`
    words |= set(re.findall(r'cmd == "(\w+)"', Path(theory.__file__).read_text(encoding="utf-8")))
    return words | set(re.search(r"\(([a-z|]+)\)", patches._OP.pattern)[1].split("|"))


@pytest.mark.parametrize("key", list(guides.TOPICS))
def test_every_tool_and_argument_a_guide_names_exists(key):
    text = guides.body(key)
    names = {*NAMES, "fl_desk"}
    known = tool_parameters() | recipe_arguments()
    for span in code_spans(text):
        for tool in re.findall(r"\bfl_[a-z]+\b", span):
            assert tool in names, f"{key}: unknown tool {tool} in `{span}`"
        for arg in re.findall(r"(?<![\w-])([a-z][a-z_]*)=", span):
            assert arg in known, f"{key}: unknown argument {arg}= in `{span}`"
    for tool in re.findall(r"\bfl_[a-z]+\b", text):
        assert tool in names, f"{key}: unknown tool {tool}"


@pytest.mark.parametrize("key", list(guides.TOPICS))
def test_every_action_a_guide_names_exists(key):
    actions = tool_actions()
    anywhere = set().union(*(v for k, v in actions.items() if "." not in k))
    kinds = set().union(*(v for k, v in actions.items() if "." in k))
    for span in code_spans(guides.body(key)):
        tools = re.findall(r"\bfl_[a-z]+\b", span)
        for value in re.findall(r"\baction=([a-z]+)", span):
            allowed = actions[tools[0]] if len(tools) == 1 else anywhere
            assert value in allowed, f"{key}: no action {value} in `{span}`"
        for value in re.findall(r"\bkind=([a-z]+)", span):
            allowed = actions[tools[0] + ".kind"] if len(tools) == 1 else kinds
            assert value in allowed, f"{key}: no kind {value} in `{span}`"


def test_the_action_check_notices_an_invented_action():
    assert "rollback" in tool_actions()["fl_transport"]
    assert "teleport" not in tool_actions()["fl_transport"]
    assert tool_actions()["fl_list.kind"] == {
        "channels",
        "mixer",
        "patterns",
        "playlist",
        "plugins",
    }


def test_playbooks_are_short_enough_to_read_in_one_call():
    for key in guides.TOPICS:
        assert len(guides.body(key)) < 12000, key


def test_the_index_and_search_find_the_right_playbook():
    index = guides.index()
    assert [row["topic"] for row in index] == list(guides.TOPICS)
    assert all(row["use_when"] and row["title"] for row in index)
    assert guides.find("bass") == "bass" and guides.find("808 slides") == "bass"
    assert guides.find("stage edits for approval") == "safe"
    assert guides.find("hi-hat roll") == "drums" and guides.find("streaming loudness") == "master"
    assert guides.find("") is None and guides.find("xyzzy") is None
    # a topic is found by any form of its name, and by whole words only
    assert guides.find("mixing") == "mix" and guides.find("samples") == "sample"
    assert guides.find("mastering") == "master" and guides.find("arrangement") == "arrange"
    assert guides.find("a") is None and guides.find("how") is None
    assert guides.find("how do i fix the mix") == "mix"
    assert guides.find("it sounds muddy") == "mix" and guides.find("sound design") == "sound"
    assert guides.find("hear what plays") == "mix" and guides.find("make it louder") == "mix"
    assert guides.find("what did i change by hand") == "safe"
    assert guides.find("compare with a reference track") == "reference"


@pytest.mark.parametrize(
    ("wish", "topic"),
    [
        ("make me a dark drill beat and master it", "produce"),
        ("bana h\u00fcz\u00fcnl\u00fc bir \u015fark\u0131 yap ve masterla", "produce"),
        ("\u015fark\u0131m bo\u011fuk geliyor", "mix"),
        ("make my song louder", "mix"),
        ("make a bassline for my track", "bass"),
        ("delete the last 4 bars", "arrange"),
        ("does it clip on Spotify", "master"),
        ("turn this mp3 into midi", "transcribe"),
        ("reverb send", "mix"),
        ("send stems to a label", "deliver"),
    ],
)
def test_an_everyday_wish_finds_its_playbook(wish, topic):
    assert guides.find(wish) == topic


@pytest.mark.parametrize("key", list(guides.TOPICS))
def test_live_tables_are_filled_in(key):
    text = guides.body(key)
    assert "{{" not in text and text.endswith("\n") and text.startswith("# ")


def test_the_tables_come_from_the_real_data():
    produce = guides.body("produce")
    assert "| house (House) | 120-124-128 | minor |" in produce and "hicaz_trap" in produce
    assert "dubstep -6" in guides.body("mix") and "lofi -13" in guides.body("mix")
    plugins = guides.body("plugins")
    assert "**kick**" in plugins and "Fruit Kick" in plugins and "Sytrus" in plugins


def test_unknown_guides_are_refused():
    with pytest.raises(KeyError, match="unknown guide"):
        guides.body("cooking")


# ---- resources and prompts any MCP client can use


async def test_the_guides_are_mcp_resources():
    async with Client(server.mcp) as client:
        listed = (await client.list_resources()).resources
        guide_res = [r for r in listed if str(r.uri).startswith("fl://guide/")]
        live_res = [r for r in listed if str(r.uri).startswith("fl://live/")]
        assert [str(r.uri) for r in guide_res] == [guides.uri(k) for k in guides.TOPICS]
        assert all(r.mime_type == "text/markdown" for r in guide_res)
        assert {str(r.uri) for r in live_res} == {"fl://live/traffic", "fl://live/studio"}
        assert all(r.mime_type == "application/json" for r in live_res)
        read = await client.read_resource("fl://guide/mix")
    assert read.contents[0].text == guides.body("mix")


async def test_prompts_carry_the_task_and_the_guides():
    async with Client(server.mcp) as client:
        names = [p.name for p in (await client.list_prompts()).prompts]
        assert names == [
            "make_beat", "mix_check", "master", "fix_connection", "load_plugin", "drum_groove",
            "bassline", "arrange_song", "design_sound", "seat_vocal", "match_reference", "deliver",
            "review_project", "careful_edit", "continue_project",
        ]  # fmt: skip
        beat = await client.get_prompt("make_beat", {"genre": "house", "mood": "dark"})
        text = beat.messages[0].content.text
        assert text.startswith("Make a short dark house track")
        assert "# Produce a track fast" in text and "# Mix and master" in text
        anything = await client.get_prompt("make_beat")
        assert "Pick the genre that fits" in anything.messages[0].content.text
        plugin = await client.get_prompt(
            "load_plugin", {"name": "Fruity Limiter", "target": "the master"}
        )
        assert "Load 'Fruity Limiter' onto the master" in plugin.messages[0].content.text
        goal = await client.get_prompt("master", {"genre": "techno", "target_lufs": "-9"})
        assert "Target -9 LUFS" in goal.messages[0].content.text
        mix = await client.get_prompt("mix_check", {})
        assert "fl_mix doctor first" in mix.messages[0].content.text
        fix = await client.get_prompt("fix_connection", {})
        assert "# Set up and fix the FL Studio link" in fix.messages[0].content.text
        assert "# Master to a delivery target" in goal.messages[0].content.text
        for name, args, opening, heading in (
            ("drum_groove", {"genre": "trap"}, "Program a trap drum groove", "# Program drums"),
            ("bassline", {"key": "F minor"}, "Write a bassline in F minor", "# 808s and bass"),
            ("arrange_song", {}, "Turn the saved project into a short", "# Turn a loop"),
            ("design_sound", {"sound": "a warm pad"}, "Make this sound", "# Choose or design"),
            ("seat_vocal", {}, "Seat the vocal", "# Seat a vocal"),
            ("match_reference", {"reference": "ref.wav"}, "Compare the open", "# Match a ref"),
            ("deliver", {"formats": "wav, stems"}, "Export the open", "# Export and deliver"),
            ("review_project", {}, "Review the open FL Studio project", "# Review a project"),
            ("careful_edit", {"request": "rename"}, "Do this in the open", "# Edit a real"),
            ("continue_project", {}, "Go on with the open", "# Go on where"),
        ):  # fmt: skip
            text = (await client.get_prompt(name, args)).messages[0].content.text
            assert text.startswith(opening) and heading in text, name
