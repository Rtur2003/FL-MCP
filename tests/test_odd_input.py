"""Every tool against input nobody plans for: the answer is a result or a sentence, never a bare
Python error. FL_MCP_ODD_ROUNDS=5000 looks longer than the few calls of a normal run."""

import os
import random
import re

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from fl_mcp import atlas, desk, library, mixing, render, server
from tests import flpgen

pytestmark = pytest.mark.anyio

ROUNDS = int(os.environ.get("FL_MCP_ODD_ROUNDS", "12"))
FIRST = int(os.environ.get("FL_MCP_ODD_SEED", "0"))
TOOLS = sorted(tool.name for tool in server.mcp._tool_manager.list_tools())
WORDS = [
    "", " ", "0", "-1", "99999999999999999999", "1.5", "nan", "a", "ü™🎹", "a=b", "=", ":", ";",
    ",", "|", "->", "[", "{}", "[]", "[[1,2]]", '{"tempo": "fast"}',
    '{"channels": [{"notes": [[]]}]}', "null", "x" * 3000, "../..", "C:", "*", "*0", "z...*9999",
    "0-", "1-0", "1,2,x", "kick=",
    "master", "all", "slice grid=1/0; order", "make 808 note=H9", "drums", "mix", "picture", "ab",
    "loop", "auto", "0:A,0:B", "5:A,1:B", "\x00", "\n\n", "%s %d", "transpose:x", "swing=x",
    "arp:up 1/0", "strum:", "euclid 5/0", "mutate=x", "blend=0.5:", "back=", "keep=", "eq 1 2 3",
]  # fmt: skip
# what each parameter is meant to hold: most calls get one of these, half of them with a mistake
USUAL = {
    "genre": ["house", "drum and bass", "trap"],
    "key": ["Am", "F# minor", "C hicaz"],
    "role": ["kick", "bass", "preset", "soundfont", "vocal", "kick,snare"],
    "roles": ["kick,bass", "drums"],
    "query": ["short dark", "kick: short dark", "bell: dark short", "warm tape"],
    "calls": ['channels.channelCount()', '[["mixer.trackCount", []]]', 'transport.start'],
    "module": ["mixer", "channels"],
    "sections": ["auto", "0:Verse,1:Chorus", "auto | 0:A", "0:Verse,0.5"],
    "chords": ["Am F C G", "i bVI bIII bVII", "Am7@0.5 F/A", "Dm9 | G13 | Cmaj7", "C7b9 *2"],
    "transform": ["quantize:1/16", "swing=62", "transpose:12", "humanize", "ratchet:3", "legato",
                  "strum:0.03", "arp:up 1/16", "euclid 5/16>2", "scale=Am", "reverse=3", "echo:1/8",
                  "invert", "groove=C:/x.wav", "every:2 transpose:12"],
    "grid": ["z...z...z...z...", "q.h.*4", "z..z|..z."],
    "settings": ["Cutoff=0.5; Reso=20%", "mutate=0.1 seed=3", "keep=a", "back=a", "blend=0.5:a"],
    "find": ["cut", "cat:filter"],
    "real": ["-6 dB", "440 Hz", "1.5 kHz", "20%"],
    "targets": ["1=-8 2=-9", "0->3", "1,2->5", "kick=-8"],
    "style": ["warm", "vocal", "drum bus", "punchy"],
    "sounds": ["kick=loop.wav; snare=gone.wav", "bass=song.flp"],
    "channels": ["Kick=0,Snare=1", "0,1"],
    "pattern": ["1", "Drums"],
    "text": ["bar 3: fix the bass", "x"],
    "keys": ["ctrl+s", "enter", "f5 f6"],
    "color": ["#ff0000", "red"],
    "ops": ["slice grid=1/8; order 0 0 3 2r", "make 808 note=F1", "make kick decay=0.2 seed=3",
            "drums", "groove", "chords", "bass", "hum", "loop", "pack", "ab", "picture", "mix",
            "mix nocuts 1=-8", "trim; fade in=5 out=20; pitch 3; stretch 1.5", "slice hits; keep 0",
            "reverse; loop 0.2 0.5", "stems", "midi", "project", "normalize -1; speed 2"],
    "plan": ['{"tempo": 120, "time_unit": "beats", "channels": [{"name": "Kick", "grid": "z...*4",'
             ' "note": 60}, {"name": "Keys", "chords": "Am F", "transform": "arp:up 1/8"}]}',
             '{"tempo": 90, "channels": [{"name": "A", "notes": [[0, 1, 60, 100]]}],'
             ' "tempo_map": [[0, 90], [4, 120]], "sections": [[0, "A"]], "automation": [],'
             ' "inserts": [{"name": "Bus"}], "time_signatures": [[0, 3, 4]]}', "latest"],
}  # fmt: skip
NUMBERS = [0, 1, -1, 2, 3.7, 16, 127, 128, 1000, 1e9, 1e-9, -40]
RAW = re.compile(
    r"a fault in FL-MCP|object (is not|has no|of type|cannot)|unpack|not subscriptable"
    r"|could not convert|invalid lit|index out of range|unsupported operand|NoneType"
    r"|must be real number|division by zero|unexpected keyword|argument must be"
    r"|cannot reshape|object at 0x|codec can't|(min|max)\(\) (arg|iter)|substring not found"
    r"|not in list|requires a buffer|embedded null"
)


@pytest.fixture
def places(fl, monkeypatch, tmp_path):
    """The fake FL, no real one, and files of all kinds to name."""

    def refuse(*_, **__):
        raise ValueError("no FL Studio here")

    monkeypatch.setattr(server, "bridge", fl.bridge)
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    for module, name in (
        (render, "hidden_popen"),
        (render, "launch_fl"),
        (desk.Desk, "launch"),
    ):
        monkeypatch.setattr(module, name, refuse)
    monkeypatch.setattr(render, "find_fl", lambda: None)
    meter = mixing.meter
    monkeypatch.setattr(
        mixing,
        "meter",
        lambda call, tracks, seconds=0, bar=None, **k: meter(call, tracks, 0.05, bar),
    )
    monkeypatch.setattr(library, "scan", lambda *_, **__: {"samples": 0})
    monkeypatch.setattr(atlas, "scan", lambda *_, **__: {"plugins": []})
    fs = 22050
    t = np.arange(fs * 2) / fs
    tone = 0.3 * np.sin(2 * np.pi * 220 * t) * (t % 0.5 < 0.2)
    sf.write(tmp_path / "loop.wav", np.stack([tone, tone], 1), fs)
    sf.write(tmp_path / "tiny.wav", np.zeros(3), fs)
    sf.write(tmp_path / "none.wav", np.zeros(0), fs)
    (tmp_path / "song.flp").write_bytes(flpgen.template(version="25.2.5.5319", sampler=True))
    (tmp_path / "broken.flp").write_bytes((tmp_path / "song.flp").read_bytes()[:90])
    (tmp_path / "text.wav").write_text("hello")
    (tmp_path / "empty.mid").write_bytes(b"")
    (tmp_path / "score.json").write_text('{"tempo": 120, "channels": [{"name": "Kick"}]}')
    return [str(p) for p in tmp_path.iterdir()] + [str(tmp_path / "gone.wav"), str(tmp_path)]


def value(rng, name, schema, files):
    if "enum" in schema:
        return rng.choice(schema["enum"])
    kind = schema.get("type")
    kind = rng.choice(kind) if isinstance(kind, list) else kind
    if kind == "boolean":
        return rng.random() < 0.5
    if kind in ("integer", "number"):
        low, high = schema.get("minimum", -1e9), schema.get("maximum", 1e9)
        fit = [n for n in [*NUMBERS, low, high] if low <= n <= high]
        n = min(rng.choice(fit), 200) if name == "ms" else rng.choice(fit)
        return int(n) if kind == "integer" else n
    if kind == "array":
        inner = schema.get("items", {}) or {"type": "integer"}
        return [value(rng, name, inner, files) for _ in range(rng.choice([0, 1, 2, 5]))]
    if kind == "object":
        return {rng.choice(WORDS): rng.choice([*WORDS, *NUMBERS]) for _ in range(rng.randrange(3))}
    if name in ("path", "project", "template", "reference") and rng.random() < 0.8:
        return rng.choice(files)
    if name in USUAL and rng.random() < 0.8:
        usual = rng.choice(USUAL[name])
        return usual if rng.random() < 0.5 else slip(rng, usual)
    return rng.choice([*WORDS, *files[:3]])


def slip(rng, text):
    """The text with a slip of the pen: something left out, doubled, swapped or put in."""
    at = rng.randrange(len(text) + 1)
    end = min(len(text), at + rng.choice([1, 1, 2, 5]))
    middle = rng.choice(["", text[at:end] * 2, rng.choice(WORDS), rng.choice("0-;:=,.|[]{}/x")])
    return text[:at] + middle + text[end:]


@pytest.mark.parametrize("name", TOOLS)
async def test_odd_input_gets_an_answer_in_words(name, places):
    tool = server.mcp._tool_manager.get_tool(name)
    props = tool.parameters["properties"]
    wrong = []
    rounds = ROUNDS * (1 + len(props.get("action", {}).get("enum", [])))
    if name == "fl_mix":  # the fake FL takes half a second to list its mixer
        rounds //= 4
    for seed in range(FIRST, FIRST + rounds):
        rng = random.Random(f"{name}{seed}")
        given = {
            k: value(rng, k, s, places)
            for k, s in props.items()
            if k in tool.parameters.get("required", []) or rng.random() < 0.4
        }
        try:
            await tool.run(given, None)
        except ToolError as exc:
            if RAW.search(str(exc)):
                wrong.append(f"{given!r}: {str(exc)[:200]}")
    assert not wrong, f"{len(wrong)} bare errors\n" + "\n".join(wrong[:25])
