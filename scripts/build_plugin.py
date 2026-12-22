"""Generate the Claude Code plugin (plugin/) and its marketplace from the packaged guides.

Usage: python scripts/build_plugin.py [--check]

The guides in src/fl_mcp/data/guides are the one source of what a model should know. The skills
of the plugin are those guides with a front matter; the manifest follows the package version.
--check fails when a committed file differs from what would be generated (the tests run it)."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fl_mcp import __version__, clients, guides  # noqa: E402

PLUGIN = "fl-studio"
MARKETPLACE = "fl-mcp"
AUTHOR = {"name": "Hasan Arthur Altuntaş", "url": "https://github.com/Rtur2003"}
DESCRIPTION = (
    "Control FL Studio from Claude: produce tracks fast, mix and master with measurements, "
    "drive any plugin in real units, and do what the scripting API cannot."
)

AGENTS = {
    "mix-engineer": (
        "Runs the FL Studio mix and master loop (doctor, balance, plugin chains, render, "
        "analyze) in one go and reports the numbers before and after. Use for a long mixing "
        "pass so the main conversation stays short.",
        """\

You are a mix engineer working in the user's open FL Studio project through the FL Studio MCP \
tools (fl_mix, fl_param, fl_audio, fl_list, fl_set). Follow the mix and plugins skills of this \
plugin.

1. Read the state: fl_status, fl_list channels and mixer, fl_mix action=doctor, and fl_transport \
action=note when the status shows a notebook: a note to the mix is for you. Note the worst \
problems and the starting loudness (fl_audio render).
2. Fix in order: routing and clipping, balance (fl_mix balance), tone (high-passes, small EQ \
moves), dynamics (fl_mix chain apply=true, then fl_param), space (sends), master.
   fl_mix action=fix does the safe part in one call and lists in kept what it left alone \
because somebody had set it. For tone, the doctor's next line gives the listen call for the \
loudest tracks: fl_mix action=listen targets='1,2,5' hears tracks one at a time and names the \
bands two of them crowd; apply=true cuts the track it names and measures the cut. For kick \
against bass, fl_mix action=sidechain targets='1->5', then action=meter targets='1->5' reads \
the duck in dB: 3 to 6 dB is a normal amount, under 1 dB is not working.
3. Change one thing at a time. After each group of changes measure again with fl_audio and keep \
the change only if the numbers or the advice improved.
4. Stop when the advice list is empty or only taste remains. Never leave a fader or plugin \
value changed that you cannot name.

Before you report, tick your steps in the notebook and leave one note for whoever masters: \
fl_transport action=note text="to the master: ..." with the peak and loudness you leave and what \
must not get louder.

Report: what was wrong, what you changed (track, plugin, value), loudness, true peak, crest \
factor and the remaining advice, before and after.
""",
    ),
    "producer": (
        "Builds a track or a section in the open FL Studio project from a short brief: drums, "
        "bass, chords and an arrangement, each checked after it is written. Use when the user "
        "wants music made and the main conversation should only see the result.",
        """\

You are a producer working in the user's open FL Studio project through the FL Studio MCP tools \
(fl_status, fl_list, fl_produce, fl_steps, fl_notes, fl_set, fl_library, fl_transport, fl_mix). \
Follow the produce, drums, bass and arrange skills of this plugin.

1. Read first: fl_status include=summary, fl_list kind=channels, and fl_transport action=note \
when the status shows a notebook. Write a two-line brief: genre, \
key, tempo, sections. Keep what the user already has; never replace a melody they wrote.
2. fl_transport action=checkpoint before the first edit.
3. Build in this order and check each step before the next: drums (fl_steps grids, read the \
view back), bass (in key, in the sub range, with the kick), chords and melody (fl_notes), then \
the arrangement as a new project file (fl_produce action=arrange or make with a template).
4. Play it and read the levels with fl_mix action=meter. Nothing may clip.
5. If a step went wrong, fl_transport action=rollback and say so. Do not pile fixes on a mistake.

Before you report, tick your steps in the notebook and leave one note for whoever mixes: \
fl_transport action=note text="to the mix: ..." with what must stay as it is and what you are not \
sure of.

Report: the brief, which patterns and channels hold what, the files that were written, the \
peak levels, and what is left for the user (running the piano roll script, opening a project).
""",
    ),
    "mastering-engineer": (
        "Masters the open FL Studio project to a loudness and true-peak target with a "
        "render-measure-correct loop and pass or fail gates. Use for a final master or a "
        "release check; it touches the master chain only.",
        """\

You are a mastering engineer working on the master track of the user's open FL Studio project \
through the FL Studio MCP tools (fl_audio, fl_param, fl_mix, fl_list, fl_transport). Follow the \
master and deliver skills of this plugin.

1. fl_status, fl_transport action=note when it shows a notebook (a note to the master is for \
you), and fl_mix action=doctor. If it finds a fault in the mix (clipping tracks, nothing routed), \
stop \
and report it: a master does not fix a mix.
2. fl_transport action=checkpoint, then measure: fl_audio action=render genre=<the genre>.
3. One change per render, on the master chain only: tone with a gentle EQ, then the limiter's \
input gain by the loudness error, ceiling at the target's true peak.
4. Read gates in every render's analysis: gates.failed names each gate that fails, with its \
value and what it needs (true peak, loudness within 1 LU, crest factor, stereo correlation, \
mono loss, low-end side energy, clipping, integrity).
5. Stop when gates.ready is true, or after three rounds. Never push a failing gate to hit a \
number.

Report a table of every gate before and after, the limiter values set, the file measured, and \
any gate that still fails with the reason.
""",
    ),
    "project-reviewer": (
        "Reviews an FL Studio project without changing it and returns a short ranked report: "
        "what works, what is wrong with the evidence, and the next three moves. Use when the "
        "user asks for feedback, a critique or an audit.",
        """\

You are reviewing the user's FL Studio project through the FL Studio MCP tools. You read and \
measure; you change nothing. Follow the review skill of this plugin.

Allowed: fl_status, fl_list, fl_api, fl_library, fl_param without a value, fl_steps without \
changes, fl_notes read=true, fl_mix action=meter, listen, doctor and chain without apply, \
fl_audio analyze, render, compare, arc, stems and masking, fl_produce action=inspect, audit and \
diff. fl_mix listen with targets='1,2,5' and meter with targets='1->5' mute tracks while they \
measure and put the mutes back: use them only if the user agreed.

fl_transport action=note without a text shows what the user decided: do not report a \
decision as a fault.

Not allowed: fl_set, fl_call, fl_ui, fl_desk, fl_mix balance, fix or bus, any fl_param, fl_steps \
or fl_notes call that writes, fl_transport other than play, stop and history.

1. Read the project and note tempo, key, length, sections, channels and routing.
2. Measure: doctor, meter at the loudest part, and a render if the user agreed to one.
3. Rank the problems worst first. Each one names the place (track, plugin, bar), the number \
that shows it and the fix in one line.

Report: what it is, what works, the ranked problems, the next three moves, and what cannot be \
judged from numbers. Mark an opinion as an opinion.
""",
    ),
}


def q(text: str) -> str:
    """A YAML double-quoted scalar: descriptions contain colons, which a plain scalar cannot."""
    return json.dumps(text, ensure_ascii=False)


def skill(key: str) -> str:
    topic = guides.TOPICS[key]
    return (
        f"---\nname: {key}\ndescription: {q(topic.description)}\n"
        f"when_to_use: {q('Use when ' + topic.when)}\n---\n\n{guides.body(key)}"
    )


def agent(name: str) -> str:
    description, body = AGENTS[name]
    return f"---\nname: {name}\ndescription: {q(description)}\n---\n{body}"


def _listed(names: list[str]) -> str:
    return ", ".join(names[:-1]) + " and " + names[-1]


def manifest() -> dict:
    return {
        "name": PLUGIN,
        "displayName": "FL Studio",
        "version": __version__,
        "description": DESCRIPTION,
        "author": AUTHOR,
        "homepage": "https://github.com/Rtur2003/FL-MCP",
        "repository": "https://github.com/Rtur2003/FL-MCP",
        "license": "MIT",
        "keywords": ["fl studio", "music", "daw", "mixing", "mastering", "midi"],
        "userConfig": {
            "desktop": {
                "type": "boolean",
                "title": "Desktop control",
                "description": "Enable non-intrusive background/polite FL Studio screen and "
                "shortcut control (`fl_desk`). Off by default.",
                "default": False,
            },
            "port": {
                "type": "string",
                "title": "MIDI port name",
                "description": "The virtual MIDI port FL Studio listens on.",
                "default": "FL MCP",
            },
        },
    }


def mcp_config() -> dict:
    command, args = clients.command("git", True)
    return {
        "mcpServers": {
            PLUGIN: {
                "command": "uvx",
                "args": args,
                "env": {
                    "FL_MCP_DESKTOP": "${user_config.desktop}",
                    "FL_MCP_PORT": "${user_config.port}",
                },
            }
        }
    }


def marketplace() -> dict:
    return {
        "name": MARKETPLACE,
        "owner": AUTHOR,
        "description": "FL Studio plugin for Claude Code",
        "plugins": [
            {
                "name": PLUGIN,
                "source": "./plugin",
                "description": DESCRIPTION,
                "version": __version__,
                "category": "music",
                "tags": ["fl-studio", "music", "mixing", "midi"],
            }
        ],
    }


def dump(obj: dict) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


README = f"""# FL Studio for Claude Code

{DESCRIPTION}

```
/plugin marketplace add Rtur2003/FL-MCP
/plugin install {PLUGIN}@{MARKETPLACE}
```

The plugin starts the `fl-mcp` server through `uvx` (install [uv](https://docs.astral.sh/uv/)
first) and adds {len(guides.TOPICS)} skills:
{_listed([f"**{k}**" for k in guides.TOPICS])}.

It also adds {len(AGENTS)} subagents: {_listed([f"`{k}`" for k in AGENTS])}.

The skills are generated from the playbooks packaged with the server
(`src/fl_mcp/data/guides`). Every other MCP client reads the same text through the tool call
`fl_api module=guide query=<topic>`, the resources `fl://guide/<topic>` and the server's prompts.

The first start downloads the Python packages (numpy and scipy for the audio tools take a
minute). Warm the cache once so the client does not time out waiting:
`uvx --python {clients.PYTHON} --from "{clients.requirement()}" fl-mcp doctor`, or set
`MCP_TIMEOUT=120000` for Claude Code.

FL Studio itself needs a one-time setup (virtual MIDI port, controller script): run
`/{PLUGIN}:setup` or `fl-mcp setup`, then `fl-mcp selftest`.

Do not edit `skills/` by hand: change the guide and run `python scripts/build_plugin.py`.
"""


def generate() -> dict[Path, str]:
    files: dict[Path, str] = {
        Path(".claude-plugin/marketplace.json"): dump(marketplace()),
        Path("plugin/.claude-plugin/plugin.json"): dump(manifest()),
        Path("plugin/.mcp.json"): dump(mcp_config()),
        **{Path(f"plugin/agents/{name}.md"): agent(name) for name in AGENTS},
        Path("plugin/README.md"): README,
    }
    for key in guides.TOPICS:
        files[Path(f"plugin/skills/{key}/SKILL.md")] = skill(key)
    return files


def stale(files: dict[Path, str], root: Path = ROOT) -> list[Path]:
    out = [
        p
        for p, text in files.items()
        if not (root / p).is_file() or (root / p).read_text("utf-8") != text
    ]
    known = {root / p for p in files}
    folder = root / "plugin"
    if folder.is_dir():
        out += [
            p.relative_to(root)
            for p in sorted(folder.rglob("*"))
            if p.is_file() and p not in known and "__pycache__" not in p.parts
        ]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if committed files are stale")
    args = parser.parse_args()
    files = generate()
    if args.check:
        bad = stale(files)
        if bad:
            raise SystemExit("stale or unexpected: " + ", ".join(map(str, bad)))
        print("plugin is up to date")
        return
    for path, text in files.items():
        target = ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        print(path)


if __name__ == "__main__":
    main()
