"""An instrument for every melodic part, out of the presets that FL Studio brings.

`data/voices.json` holds what a hidden FL Studio played of them (`scripts/measure_voices.py`):
level, attack, how long a note holds, brightness, whether the pitch is the one that was asked for
and whether a triad comes out as one. A genre says in words what its parts sound like, "warm
Rhodes or soft piano"; the nouns choose the kind of instrument here and the adjectives rank it.
"""

import json
import math
import random
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from fl_mcp import audio, library, paths
from fl_mcp.music.genres import GENRES

# The instruments of FL Studio's smaller editions. A plugin an edition does not have opens as an
# empty channel once the project is saved in it, so the ones that only the larger have stay out.
PLUGINS = {
    "FL Keys": "every edition",
    "Fruity DX10": "every edition",
    "SimSynth": "every edition",
    "3x Osc": "every edition",
    "Sytrus": "Producer Edition and up",
    "Kepler": "Producer Edition and up",
}
TONAL = ("bass", "chords", "pad", "lead", "arp")
COLS = ("family", "peak", "low_peak", "attack", "held", "tail", "bright", "width", "off",
        "chord", "changes", "loud")  # fmt: skip

# The kind of instrument, by the words of a preset's folder and name. The first that fits counts.
_LEFT_OUT = re.compile(
    r"\barps?\b|arpegg|sequen|drum(?!\.)|percuss|\bs?fx\b|vocoder|chromatic|experiment|kick|snare|"
    r"\bhat|hihat|clap|\btom|default|blank|scratch|laser|sci-?fi|glitch|major|minor|chord|fifth|"
    r"7th|stutt|gate|wobbl|warble|robot|shoot|effect|spaceship|ufo|wip|zzz|template|tutorial|"
    r"random|\bfaieries|gill frog|sweep|swell|tracked",
)
_FAMILIES = (
    ("bass", r"bass|\bsub\b|303"),
    ("guitar", r"guitar"),
    ("organ", r"organ|accordeon"),
    ("keys", r"piano|\bkeys?\b|keyboard|clav|harpsichord|e\.?p\b|rhod"),
    ("pluck", r"pluck|koto|\bharp\b|sitar|tinkle|plink|marimba|kalimba|steel"),
    ("bell", r"bell|chime|glass|music box|celest"),
    ("choir", r"choir|voice|vocal|\bvox"),
    ("strings", r"string|violin|orch|cello"),
    ("brass", r"brass|trumpet|\bhorn"),
    ("wind", r"flute|reed|whistle|\bwind\b|clarinet"),
    ("pad", r"\bpads?|atmo"),
    ("stab", r"\bshort\b"),
    ("lead", r"\bleads?\b|synth|square|moog|phat|trance|rave|hoover|\bsaw"),
)
# What a genre calls for, in the words of its sound list.
_NOUNS = {
    **dict.fromkeys(("piano", "rhodes", "keys", "clavinet"), "keys"),
    "organ": "organ",
    **dict.fromkeys(("guitar", "guitars", "wah"), "guitar"),
    **dict.fromkeys(("pluck", "plucked", "plucky", "kalimba", "marimba", "oud", "saz", "kanun",
                     "baglama", "santur", "harp"), "pluck"),
    **dict.fromkeys(("bell", "bells", "glass", "glassy", "cowbell"), "bell"),
    **dict.fromkeys(("strings", "string", "violin", "violins", "cello", "celli", "orchestral",
                     "bowed"), "strings"),
    **dict.fromkeys(("saw", "supersaw", "synth", "analog", "acid", "line", "metallic",
                     "talkbox", "chiptune", "square"), "lead"),
    **dict.fromkeys(("dub", "stack"), "stab"),
    **dict.fromkeys(("horn", "horns", "brass", "trumpet"), "brass"),
    **dict.fromkeys(("flute", "ney", "zurna", "clarinet"), "wind"),
    "choir": "choir",
    "pad": "pad",
}  # fmt: skip
_USUAL = {
    "bass": ("bass",),
    "chords": ("keys", "stab", "organ"),
    "pad": ("pad", "strings", "choir"),
    "lead": ("lead", "pluck"),
    "arp": ("pluck", "bell"),
}
_BRIGHT = {
    **dict.fromkeys(("dark", "warm", "mellow", "soft", "softly", "deep", "round", "muted",
                     "felt", "clean", "rumble", "sub"), -1),
    **dict.fromkeys(("bright", "supersaw", "screaming", "distorted", "metallic", "acid",
                     "saw", "airy", "glassy", "reese", "neuro", "wobble"), 1),
}  # fmt: skip


# What presets are called that sound like a word of a genre
_ALIKE = {
    "rhodes": ("e.piano", "e piano", "epiano"),
    "electric": ("guitar",),
    "fingered": ("guitar", "acoustic"),
    "picked": ("guitar", "overdrive"),
    "upright": ("acoustic",),
}


def folders() -> list[Path]:
    """Where FL Studio keeps the presets of its own instruments."""
    kinds = (Path("Plugin presets") / "Generators", Path("Channel presets"))
    roots = [d / rel / kind for d in paths.fl_install_dirs() for rel in library._PATCHES
             for kind in kinds]  # fmt: skip
    return [d for d in roots if d.is_dir()]


def role_of(name: str) -> str | None:
    """The kind of instrument that `Plugin/Folder/Preset` is, None for one to leave out."""
    plugin, _, rest = name.partition("/")
    words = re.sub(r"[_\d]+", " ", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", rest)).lower()
    if plugin not in PLUGINS or _LEFT_OUT.search(words):
        return None
    if plugin == "FL Keys":
        return "keys"
    return next((family for family, words_ in _FAMILIES if re.search(words_, words)), None)


# ---------------------------------------------------------------- what is measured


def semitones_off(note: Any, fs: int, asked: int) -> int | None:
    """How far a held note is from the MIDI pitch it was played at, None without a clear pitch."""
    from fl_mcp import audition

    found = audition._pitch(note, fs)
    if found == asked - 12 and _under(note, fs, 440 * 2 ** ((asked - 69) / 12)) < 0.2:
        return 0  # every second period a little different is not an octave down
    return None if found is None else found - asked


def _under(note: Any, fs: int, hz: float) -> float:
    """How strong a note is between the overtones of `hz`, next to the overtones."""
    np, _, _ = audio._libs()
    power = np.abs(np.fft.rfft(note * np.hanning(len(note)), 4 * len(note)))
    at = np.fft.rfftfreq(4 * len(note), 1 / fs)

    def near(f: float) -> float:
        return float(power[(at > f * 0.97) & (at < f * 1.03)].max())

    return max(near(k * hz) for k in (0.5, 1.5, 2.5)) / max(near(k * hz) for k in (1, 2, 3))


def triad(mono: Any, fs: int, root: int) -> float:
    """How strong the weakest note of a major triad is next to the strongest, 0 to 1."""
    np, _, _ = audio._libs()
    part = mono[int(0.03 * fs) : int(0.5 * fs)]
    if len(part) < fs // 8:
        return 0.0
    power = np.abs(np.fft.rfft(part * np.hanning(len(part)), 4 * len(part)))
    hz = np.fft.rfftfreq(4 * len(part), 1 / fs)

    def near(at: float) -> float:
        band = (hz > at * 2 ** (-0.4 / 12)) & (hz < at * 2 ** (0.4 / 12))
        return float(power[band].max()) if band.any() else 0.0

    notes = [440 * 2 ** ((root + step - 69) / 12) for step in (0, 4, 7)]
    found = [max(near(f), near(2 * f)) for f in notes]
    return min(found) / max(max(found), 1e-9)


def changes(mono: Any, fs: int) -> int:
    """How often a held note starts again: a preset that plays a rhythm of its own."""
    np, _, _ = audio._libs()
    step = int(0.01 * fs)
    n = len(mono) // step
    level = 10 * np.log10((mono[: n * step].reshape(n, step) ** 2).mean(axis=1) + 1e-9)
    low, count = level.max() - 40, -1
    for value in np.maximum(level, low):
        low = min(low, float(value))
        if value - low > 9:
            count, low = count + 1, float("inf")
    return max(0, count)


def dumps(rows: dict[str, list[Any]]) -> str:
    """The file, with a preset to a line."""
    lines = [
        f"{json.dumps(k)}: {json.dumps(v, separators=(',', ':'))}" for k, v in sorted(rows.items())
    ]
    return "{\n" + ",\n".join(lines) + "\n}\n"


# ---------------------------------------------------------------- what is chosen


@lru_cache(maxsize=1)
def table() -> dict[str, dict[str, Any]]:
    raw = json.loads((Path(__file__).parent / "data" / "voices.json").read_text(encoding="utf-8"))
    return {name: dict(zip(COLS, row, strict=True)) for name, row in raw.items()}


def known(path: str | Path) -> dict[str, Any] | None:
    """What was measured of a preset that comes with FL Studio, None for any other file."""
    parts = Path(path).with_suffix("").parts
    names = ("/".join(parts[k:]) for k in range(max(0, len(parts) - 6), len(parts) - 1))
    return next((table()[name] for name in names if name in table()), None)


def _asked(genre: str, role: str) -> tuple[list[str], list[str]]:
    """(kinds of instrument, words) a genre has for a part, the first wish first."""
    text = GENRES[genre].sounds.get(role, "") if genre in GENRES else ""
    words = re.findall(r"[a-z0-9]+", text.lower())
    kinds = [_NOUNS[w] for w in words if w in _NOUNS]
    if role == "bass":  # low strings are a bass, but the bass of a "saw bass" is not a lead
        kinds = [k for k in kinds if k in ("strings", "brass")]
    if role == "pad":  # "dark analog strings" are strings, but "analog pad" is a pad
        kinds = [k for k in kinds if k in ("pad", "strings", "choir", "brass")]
    if role == "chords" and any(w.startswith("stab") for w in words) and not kinds:
        kinds = ["stab"]
    words += [other for w in words for other in _ALIKE.get(w, ())]
    return list(dict.fromkeys(kinds)) or list(_USUAL[role]), words


def _fits(role: str, v: dict[str, Any]) -> bool:
    """Whether a preset can play the part at all: in tune or an octave away (`band` moves the
    notes then), at once, and all the notes."""
    if v["off"] not in (0, 12, -12) or v["changes"] > 1:
        return False
    if role == "bass":
        return v["low_peak"] > -26 and v["attack"] <= 60
    if v["peak"] < -34:
        return False
    if role == "pad":
        return v["chord"] >= 0.15 and v["held"] > -14
    if role == "chords":
        return v["chord"] >= 0.15 and v["attack"] <= 120
    if role == "arp":
        return v["attack"] <= 25 and v["tail"] < 1.4
    return v["attack"] <= 90


def _wanted(role: str, words: list[str], pool: list[dict[str, Any]]) -> float:
    """The brightness in Hz that the words ask for, as far as nine in ten of the pool go: with
    a wish beyond that, the most extreme sound would win over the ones that fit."""
    lean = sum(_BRIGHT.get(w, 0) for w in words)
    wanted = (350 if role == "bass" else 900) * 2 ** (0.8 * max(-1.5, min(1.5, lean)))
    return min(wanted, sorted(v["bright"] for v in pool)[int(0.9 * len(pool))])


def _score(role: str, v: dict[str, Any], wanted: float, words: list[str], name: str) -> float:
    score = -abs(math.log2(max(60.0, v["bright"]) / wanted)) / 2
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.rsplit("/", 1)[-1]).lower()
    score += 0.6 * any(len(w) > 2 and w in stem for w in words if w not in ("bass", "the"))
    score += 0.05 * min(0.0, v["loud"] + 28)  # too quiet for its fader
    if role in ("pad", "chords"):
        score += v["chord"] / 2 + (0.02 * max(-20.0, v["width"]) if role == "pad" else 0)
    if role == "bass":
        score += 0.03 * min(0.0, v["low_peak"] - v["peak"]) + 0.02 * min(0.0, -20.0 - v["width"])
    if role == "arp":  # its notes pile up on each other, across the chords
        score -= 0.6 * max(0.0, v["tail"] - 0.35)
    return score


def pick(genre: str, roles: list[str], seed: int | None = None) -> dict[str, dict[str, Any]]:
    """role -> `{"path", "name", "plugin", …measures}` for the melodic parts of a plan, among the
    presets this computer has. The same seed gives the same instruments; a part that nothing
    fits is left out."""
    have = {}
    for folder in folders():
        for name in table():
            file = folder / f"{name}.fst"
            if name not in have and file.is_file():
                have[name] = file
    rng = random.Random(seed if seed is not None else 0)
    out: dict[str, dict[str, Any]] = {}
    for role in roles:
        if role not in TONAL:
            continue
        kinds, words = _asked(genre, role)
        used = {v["name"] for v in out.values()}
        fit = {n: v for n, v in table().items() if n in have and _fits(role, v)}
        wished = kinds[: 1 + (rng.random() < 0.4)][-1:] + kinds + list(_USUAL[role])
        for kind in dict.fromkeys(wished):
            pool = [n for n in fit if fit[n]["family"] == kind]
            pool = [n for n in pool if n not in used] or pool
            if pool:
                wanted = _wanted(role, words, [fit[n] for n in pool])
                scored = sorted((-_score(role, fit[n], wanted, words, n), n) for n in pool)
                name = rng.choice([n for s, n in scored if s < scored[0][0] + 0.5][:8])
                out[role] = {"path": str(have[name]), "name": name,
                             "plugin": name.split("/")[0], **fit[name]}  # fmt: skip
                break
    return out
