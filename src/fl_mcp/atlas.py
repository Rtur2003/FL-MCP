"""The plugins that are installed, searched by what they do: "warm tape", "de-esser", "808".

FL Studio keeps a database of the plugins its plugin manager found (`Presets/Plugin database`,
one `.nfo` file each). What a plugin does comes, in this order, from the table in
`data/atlas.json` (curated), from the category a VST3 plugin gives itself (nfo), from the folder
the user or FL sorted it into (folder), from the names of the parameters `fl_param` has learned
(knobs) and from its own name (name); each row says which. When none of them says it, the plugin
is unknown. Nothing here talks to FL Studio, and FL's folders are only read.

The list is kept in the data folder and read again when one of the folders has changed."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sys
import threading
import unicodedata
from collections.abc import Iterable
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

from fl_mcp import knobs, library, paths, plugins_kb, wine

INSTRUMENTS = frozenset({"synth", "bass", "drums", "sampler", "piano", "strings", "guitar"})
# job: other words people use for it
JOBS: dict[str, str] = {
    "limiter": "limiting maximizer",
    "comp": "compressor compression dynamics",
    "gate": "expander",
    "transient": "transients",
    "eq": "equalizer equaliser",
    "filter": "filtering",
    "reverb": "reverberation",
    "delay": "echo",
    "drive": "distortion saturation overdrive",
    "mod": "modulation movement",
    "stereo": "width wide image",
    "pitch": "tuning",
    "vocoder": "",
    "time": "",
    "meter": "analyzer analyser visualizer metering",
    "edit": "editor",
    "utility": "tool",
    "control": "controller automation",
    "video": "visuals",
    "synth": "synthesizer synthesiser instrument",
    "bass": "",
    "drums": "drum percussion",
    "sampler": "samples",
    "piano": "keys keyboard",
    "strings": "string",
    "guitar": "",
}
# one part of a VST3 category ("Fx|Pitch Shift"): the job
_CATEGORY = {
    "analyzer": "meter",
    "delay": "delay",
    "distortion": "drive",
    "dynamics": "comp",
    "eq": "eq",
    "filter": "filter",
    "mastering": "limiter",
    "modulation": "mod",
    "pitch shift": "pitch",
    "restoration": "edit",
    "reverb": "reverb",
    "spatial": "stereo",
    "tools": "utility",
    "drum": "drums",
    "piano": "piano",
    "sampler": "sampler",
    "synth": "synth",
}
_FOLDER = {
    "delay reverb": "delay",
    "distortion": "drive",
    "drum": "drums",
    "dynamics": "comp",
    "filter": "filter",
    "flanger": "mod",
    "gain": "utility",
    "sampler": "sampler",
    "synth classic": "synth",
    "synth special": "synth",
    "visual": "meter",
}
_SAME = {
    "ambience": "ambient",
    "equalizer": "eq",
    "equaliser": "eq",
    "loudness": "loud",
    "maximiser": "maximizer",
    "muddy": "mud",
    "roomy": "room",
    "vocals": "vocal",
    "voice": "vocal",
    "warmth": "warm",
    "widen": "wide",
    "widener": "wide",
    "width": "wide",
}
_FILLER = frozenset(
    "a an and any as at best by do effect for from give good in into is it kind like make makes me "
    "more my need of on or plugin plugins please something sound sounds that the to use vst want "
    "which with".split()
)


DETAIL = 10  # up to this many rows say why they matched and where the plugin's .fst is
MAX_UNKNOWN = 20
_FIELDS = ("name", "job", "tags", "does", "vendor")


class Plugin(NamedTuple):
    name: str
    kind: str  # effect or generator
    format: str  # Fruity, VST, VST3, ...
    vendor: str
    jobs: tuple[str, ...]
    does: str
    source: str  # curated, nfo, folder, knobs, name or unknown
    flag: str  # trial, old or ""
    words: str
    path: str  # its .fst under the plugin database, "" when there is none


def _fold(text: str) -> str:
    """Lower case without accents, so 'Kompresör' and 'kompresor' are one word."""
    low = unicodedata.normalize("NFKD", text.casefold().replace("\u0131", "i"))
    return "".join(ch for ch in low if not unicodedata.combining(ch))


def _key(name: str) -> str:
    return "".join(ch for ch in _fold(name) if ch.isalnum())


def _pieces(name: str) -> tuple[str, ...]:
    """'FabFilter Pro-Q 4' as ('fabfilter', 'pro', 'q', '4'); 'Zebra2' as ('zebra', '2')."""
    return tuple(re.findall(r"[^\W\d_]+|\d+", _fold(name)))


@cache
def _data() -> dict[str, Any]:
    text = resources.files("fl_mcp").joinpath("data/atlas.json").read_text(encoding="utf-8")
    return json.loads(text)


@cache
def _table() -> tuple[dict[str, list[Any]], list[tuple[tuple[str, ...], list[Any]]]]:
    data = _data()
    others = [(_pieces(row[0]), row) for row in data["others"]]
    # the vendor is often left out: "Pro-Q 3"
    others += [(p[1:], row) for p, row in others if p[0] == "fabfilter"]
    others.sort(key=lambda pair: -len(pair[0]))
    return {_key(row[0]): row for row in data["stock"]}, others


def known(name: str, kind: str) -> list[Any] | None:
    """The table's row for a plugin. Other makers' plugins are known by the start of their name,
    so 'Serum 2' is Serum; 'Serum 2 FX' is not, because an effect is no synthesizer."""
    stock, others = _table()
    row = stock.get(_key(name))
    if row is None:
        pieces, key = _pieces(name), _key(name)
        row = next((r for p, r in others if pieces[: len(p)] == p or key == "".join(p)), None)
    if row is not None and kind == "effect" and INSTRUMENTS.issuperset(row[1]):
        return None
    return row


def _nfo(path: Path) -> dict[str, str]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _gone(info: dict[str, str]) -> bool:
    """Whether every file of the plugin has been removed since FL listed it."""
    files = [v for k, v in info.items() if k.startswith("ps_file_filename_")]
    real = [wine.from_fl(f) for f in files if "%" not in f]
    return (
        bool(real)
        and len(real) == len(files)
        and all(p.is_absolute() for p in real)
        and not (any(p.exists() for p in real))
    )


def _from_knobs(names: list[str], kind: str) -> list[str]:
    """The jobs that parameter names leave no doubt about, such as a threshold with a ratio."""
    words = [set(_tokens(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name))) for name in names]

    def has(*stems: str) -> int:
        return sum(any(w.startswith(stems) for w in name) for name in words)

    if kind == "generator":
        return ["synth"] if has("osc") else []
    jobs = []
    if has("thresh") and has("ratio"):
        jobs.append("comp")
    elif has("ceiling") and has("thresh", "lookahead"):
        jobs.append("limiter")
    elif has("freq") > 1 and has("gain") > 1:
        jobs.append("eq")
    if has("cutoff") and has("reso"):
        jobs.append("filter")
    if has("predelay", "damp", "diffusion") and has("decay", "size", "room"):
        jobs.append("reverb")
    elif has("feedback") and has("delay", "time") and not has("rate", "depth"):
        jobs.append("delay")
    elif has("rate") and has("depth") and not has("feedback"):
        jobs.append("mod")
    return jobs or (["drive"] if has("drive", "distort", "saturat") else [])


def _describe(found: dict[str, Any]) -> Plugin:
    name, kind = found["name"], found["kind"]
    category, folders = found["category"], found["folders"]
    jobs: list[str] = []
    does = flag = words = ""
    source = "curated"
    row = known(name, kind)
    if row is not None:
        jobs, does, words = list(row[1]), row[2], row[3]
        flag = row[4] if len(row) > 4 else ""
    else:
        parts = [p.strip().casefold() for p in re.split(r"[|\s]*\|[|\s]*", category)]
        guess = plugins_kb.classify(name)
        clues = {
            "nfo": [_CATEGORY[p] for p in parts if p in _CATEGORY],
            "folder": [_FOLDER[f.casefold()] for f in folders if f.casefold() in _FOLDER],
            "knobs": _from_knobs(knobs.learned(name), kind),
            "name": [guess] if guess in JOBS and kind == "effect" else [],
        }
        source = next((clue for clue, found in clues.items() if found), "unknown")
        jobs = list(dict.fromkeys(clues.get(source, [])))
    return Plugin(
        name=name,
        kind=kind,
        format="+".join(found["formats"]),
        vendor=found["vendor"],
        jobs=tuple(jobs),
        does=does,
        source=source,
        flag=flag,
        words=f"{words} {category} {' '.join(folders)}",
        path=found["path"],
    )


# ---- what is on the disk


def _formats(text: str) -> set[str]:
    return set(re.findall(r"VST3|VST|AU|CLAP", text.upper()))


def database() -> Path:
    return paths.fl_user_dir() / "Presets" / "Plugin database"


def plugin_folders() -> list[Path]:
    """Where the system keeps VST3 and CLAP files. VST2 has no such place, and its .dll files
    cannot be told from others by name."""
    if sys.platform == "darwin":
        bases = [Path("/Library/Audio/Plug-Ins"), Path.home() / "Library/Audio/Plug-Ins"]
    elif wine.active():
        base = wine.prefix()
        drive = base / "drive_c" if base else Path("/nonexistent")
        bases = [drive / "Program Files" / "Common Files"]
        bases += sorted(drive.glob("users/*/AppData/Local/Programs/Common"))
    else:
        own = os.environ.get("LOCALAPPDATA")
        roots = [os.environ.get("CommonProgramFiles"), own and str(Path(own, "Programs/Common"))]
        bases = [Path(root) for root in roots if root]
    more = [Path(p) for p in os.environ.get("CLAP_PATH", "").split(os.pathsep) if p]
    return [base / kind for base in bases for kind in ("VST3", "CLAP")] + more


def own_folders() -> dict[str, Path]:
    """Where FL Studio keeps the plugins that come with it, by kind of plugin."""
    data = (d / rel for d in paths.fl_install_dirs() for rel in library._PATCHES)
    own = next((p.parents[1] / "Plugins" / "Fruity" for p in data if p.is_dir()), None)
    return {kind: own / kind for kind in ("Effects", "Generators")} if own else {}


def _walk(root: Path, stamps: dict[str, Any], depth: int = 6) -> list[Path]:
    """The files below a folder, plugin bundles as one; each folder's state goes into `stamps`."""
    out: list[Path] = []
    below: list[Path] = []
    count, newest = 0, 0
    try:
        with os.scandir(root) as entries:
            for e in entries:
                count += 1
                path = Path(e.path)
                bundle = path.suffix.lower() in (".vst3", ".clap")
                if e.is_dir() and not bundle:
                    below.append(path)
                else:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime_ns)
                    out.append(path)
        stamps[str(root)] = [root.stat().st_mtime_ns, count, newest]
    except OSError:
        stamps[str(root)] = None
    for path in sorted(below) if depth else []:
        out += _walk(path, stamps, depth - 1)
    return sorted(out)


def _look() -> tuple[dict[str, Any], list[Path], list[Path]]:
    stamps: dict[str, Any] = {}
    listed = _walk(database(), stamps)
    for root in own_folders().values():
        _walk(root, stamps, 0)
    return stamps, listed, [f for root in plugin_folders() for f in _walk(root, stamps, 3)]


def _parents(folders: Iterable[str], stamps: dict[str, Any]) -> dict[str, Any]:
    """The state of the folders with the plugin files themselves: a plugin that is removed, or a
    drive with plugins that comes back, changes them."""
    out: dict[str, Any] = {}
    for folder in sorted(set(folders) - set(stamps)):
        try:
            out[folder] = os.stat(folder).st_mtime_ns
        except OSError:
            out[folder] = None
    return out


def _infos(listed: list[Path]) -> dict[Path, dict[str, str]]:
    out = {}
    for f in listed:
        if f.suffix.lower() == ".nfo":
            with contextlib.suppress(OSError):
                out[f] = _nfo(f)
    return out


def _not_scanned(own: Path | None, presets: set[Path], base: Path) -> list[Path]:
    """The presets of FL's own plugins. An update brings a plugin and its preset; the list of
    installed plugins gets it only with the next scan of the plugin manager."""
    try:
        names = {_key(d.name) for d in own.iterdir()} if own else set()
    except OSError:
        return []
    return sorted(f for f in presets if f.is_relative_to(base) and _key(f.stem) in names)


def _collect(listed: list[Path], infos: dict[Path, dict[str, str]]) -> list[dict[str, Any]]:
    base, own = database(), own_folders()
    presets = {f for f in listed if f.suffix.lower() == ".fst"}
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for folder, kind in (("Effects", "effect"), ("Generators", "generator")):
        sorted_into: dict[str, list[str]] = {}
        for f in presets:
            if f.is_relative_to(base / folder):
                into = f.relative_to(base / folder).parts[:-1]
                sorted_into.setdefault(_key(f.stem), []).extend(into)
        for f, info in infos.items():
            if not f.is_relative_to(base / "Installed" / folder):
                continue
            if _gone(info) or f.stem == "Fruity Wrapper":
                continue
            where = f.relative_to(base / "Installed" / folder).parts[0]
            key = _key(f.stem)
            formats = (
                {"Fruity"} if where == "Fruity" else _formats(f"{where} {info.get('tip', '')}")
            )
            fst = f.with_suffix(".fst")
            path = fst.relative_to(base).as_posix() if fst in presets else ""
            row = out.setdefault(
                (key, kind),
                {
                    "name": f.stem,
                    "kind": kind,
                    "formats": [],
                    "vendor": next(
                        (v for k, v in info.items() if k.startswith("ps_file_vendorname_")), ""
                    ),
                    "category": " ".join(
                        v for k, v in info.items() if k.startswith("ps_file_category_")
                    ),
                    "folders": [p for p in dict.fromkeys(sorted_into.get(key, [])) if p != "New"],
                    "path": path,
                },
            )
            row["formats"] = sorted({*row["formats"], *formats})
            if path and (not row["path"] or "/New/" in row["path"]):
                row["path"] = path
        for f in _not_scanned(own.get(folder), presets, base / folder):
            row = {"name": f.stem, "kind": kind, "formats": ["Fruity"], "vendor": "Image-Line"}
            row |= {"category": "", "folders": [p for p in sorted_into[_key(f.stem)] if p != "New"]}
            row["path"] = f.relative_to(base).as_posix()
            out.setdefault((_key(f.stem), kind), row)
    return sorted(out.values(), key=lambda p: p["name"].casefold())


def _files(infos: dict[Path, dict[str, str]]) -> list[str]:
    return [
        str(wine.from_fl(v))
        for info in infos.values()
        for k, v in info.items()
        if k.startswith("ps_file_filename_") and "%" not in v
    ]


def _unlisted(infos: dict[Path, dict[str, str]], on_disk: list[Path]) -> list[list[str]]:
    """Plugin files that no .nfo file of FL's names, as [name, format]."""
    named = set()
    for file in _files(infos):
        named |= {os.path.normcase(p) for p in (file, *Path(file).parents)}
    return [
        [f.stem, f.suffix[1:].upper()]
        for f in on_disk
        if f.suffix.lower() in (".vst3", ".clap") and os.path.normcase(f) not in named
    ]


def _cache_file() -> Path:
    return paths.cache_dir() / "plugins.json"


def scan(refresh: bool = False) -> dict[str, Any]:
    """The installed plugins as FL listed them, and the plugin files it has not listed. Read
    from the cache as long as no folder has changed since."""
    stamps, listed, on_disk = _look()
    base = str(database())
    if not refresh:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            kept = json.loads(_cache_file().read_text(encoding="utf-8"))
            same = (kept["v"], kept["base"], kept["stamps"]) == (1, base, stamps)
            if same and kept["parents"] == _parents(kept["parents"], stamps):
                return kept
    infos = _infos(listed)
    out = {
        "v": 1,
        "base": base,
        "stamps": stamps,
        "parents": _parents((str(Path(f).parent) for f in _files(infos)), stamps),
        "plugins": _collect(listed, infos),
        "unlisted": _unlisted(infos, on_disk),
    }
    path = _cache_file()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with contextlib.suppress(OSError):  # without the file the folders are read again
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            tmp.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return out


def installed(refresh: bool = False) -> list[Plugin]:
    """Every plugin in FL Studio's database whose files are still there, by name."""
    return [_describe(found) for found in scan(refresh)["plugins"]]


# ---- the search


def _tokens(text: str) -> list[str]:
    """Words, with hyphens closed up as well: 'lo-fi tape' gives lofi, lo, fi, tape."""
    out: list[str] = []
    for word in re.findall(r"[^\W_]+(?:-[^\W_]+)*", _fold(text)):
        if "-" in word:
            out.append(word.replace("-", ""))
        out += word.split("-")
    return [_SAME.get(w, w) for w in out]


def _alike(asked: str, word: str) -> bool:
    """The same word or another form of it: louder and loud, saturate and saturation."""
    if asked == word or asked == word + "s" or word == asked + "s":
        return True
    short, long = sorted((asked, word), key=len)
    if len(short) >= 4 and long.startswith(short):
        return len(long) - len(short) <= 5
    same = next((i for i, (a, b) in enumerate(zip(short, long, strict=False)) if a != b), 0)
    return len(short) >= 7 and same >= len(short) - 1


def _weights(p: Plugin) -> list[tuple[float, frozenset[str]]]:
    jobs = " ".join(f"{job} {JOBS.get(job, '')}" for job in p.jobs)
    return [
        (4.0, frozenset(_tokens(p.name))),
        (4.0, frozenset(_tokens(jobs))),
        (2.5, frozenset(_tokens(p.words))),
        (2.0, frozenset(_tokens(p.does))),
        (1.5, frozenset(_tokens(p.vendor))),
    ]


def _fit(asked: str, fields: list[tuple[float, frozenset[str]]]) -> tuple[float, str]:
    """How well a plugin answers a word, and where the word was found."""
    hits = [
        (weight, field)
        for (weight, words), field in zip(fields, _FIELDS, strict=True)
        if any(_alike(asked, word) for word in words)
    ]
    return max(hits, key=lambda hit: hit[0], default=(0.0, ""))


@cache
def _foreign() -> dict[str, str]:
    """Words of other languages: the start of the word and the English one, "" for a filler."""
    return {k: v for words in _data()["languages"].values() for k, v in words.items()}


def _english(word: str) -> str:
    """A Turkish word with any of its endings as the English one: 'kompresoru' is compressor."""
    word = _SAME.get(word, word)
    foreign = _foreign()
    if word in foreign:
        return foreign[word]
    for n in range(len(word) - 1, 2, -1):
        stem, ending = word[:n], word[n:]
        if stem not in foreign and stem.endswith("g"):
            stem = stem[:-1] + "k"  # doygunluk, doygunlugu
        if stem in foreign and (
            len(ending) <= 6
            if n > 3
            else re.fullmatch(r"(l[ae]r|l[iu])?(s?[iu]n?|[dt][ae]n?)?", ending)
        ):
            return foreign[stem]
    return word


def _asked(query: str) -> dict[str, str]:
    """The words that say something, as {the English word: the word as it was asked}."""
    out: dict[str, str] = {}
    for word in re.findall(r"[^\W_]+(?:-[^\W_]+)*", unicodedata.normalize("NFC", query)):
        english = _english(_fold(word).replace("-", ""))
        if english and english not in _FILLER:
            out.setdefault(english, word.lower())
    return out


def _jobs_in(asked: Iterable[str]) -> set[str]:
    """The jobs a question names. In 'piano reverb' the piano is what the reverb is for."""
    found = {
        word: {job for job, also in JOBS.items() if word in (job, job + "s", *also.split())}
        for word in asked
    }
    jobs = set().union(*(v for word, v in found.items() if word not in ("wide", "movement")))
    if jobs & {"synth", "sampler"}:
        return jobs & INSTRUMENTS
    return jobs - INSTRUMENTS or jobs


def _role(role: str) -> str:
    """effect, generator or the job a role means; ValueError when it is none of them."""
    wanted = _english(_fold(role.strip()))
    if wanted in ("effect", "generator"):
        return wanted
    job = next((j for j, also in JOBS.items() if wanted == j or wanted in also.split()), None)
    if job is None:
        raise ValueError(f"role is effect, generator or one of {', '.join(JOBS)}")
    return job


def search(query: str | None = None, role: str | None = None, limit: int = 12) -> dict[str, Any]:
    """The installed plugins that do what `query` says, best first. `role` is effect, generator
    or a job such as reverb."""
    kept = scan()
    every = [_describe(found) for found in kept["plugins"]]
    if not every:
        raise ValueError(
            "FL Studio has no plugin database here yet: in FL open Options > Manage plugins and "
            "press Find installed plugins"
        )
    wanted = _role(role) if role and role.strip() else ""
    pool = [p for p in every if not wanted or wanted == p.kind or wanted in p.jobs]
    words = _asked(query or "")
    asked = list(words)
    named = _jobs_in(asked)
    # a part of the name counts from the start of one of its words: 'eq' is not in 'frequency'
    name = _key(query or "")
    stock = " or ".join(plugins_kb.kb()["stock"].values())
    usual = {_key(re.sub(r"\(.*", "", choice)) for choice in stock.split(" or ")}
    fits = [[_fit(word, fields) for word in asked] for fields in map(_weights, pool)]
    # a word that few plugins answer to says more than one that many do: mud against low
    counts = [sum(1 for row in fits if row[i][0]) for i in range(len(asked))]
    rare = [math.log(1 + len(pool) / n) if n else 0.0 for n in counts]
    scored: list[tuple[tuple[Any, ...], Plugin, str]] = []
    for p, row in zip(pool, fits, strict=True):
        pieces = _pieces(p.name)
        by_name = bool(name) and any(
            "".join(pieces[i:]).startswith(name) for i in range(len(pieces))
        )
        if by_name or any(fit for fit, _ in row) or not asked:
            score = sum(fit * weight for (fit, _), weight in zip(row, rare, strict=True))
            where = zip(asked, row, strict=True)
            why = ", ".join(f"{words[word]}: {field}" for word, (_, field) in where if field)
            order = (
                not by_name,
                p.flag == "old",
                -len(named & set(p.jobs)),
                -score,
                p.flag == "trial",
                _key(p.name) not in usual,
                p.name.casefold(),
            )
            scored.append((order, p, why or ("name" if by_name else "")))
    scored.sort(key=lambda row: row[0])
    best = scored[:limit]
    detail = bool(asked) and len(best) <= DETAIL
    rows = [
        [
            p.name,
            p.kind,
            p.format,
            ",".join(p.jobs),
            _text(p),
            p.source,
            p.vendor,
            bool(knobs.learned(p.name)),
            *((why, p.path) if detail else ()),
        ]
        for _, p, why in best
    ]
    cols = ["name", "kind", "format", "jobs", "does", "source", "vendor", "calibrated"]
    out: dict[str, Any] = {
        "cols": cols + (["why", "fst"] if detail else []),
        "rows": rows,
        "found": len(scored),
    }
    if detail and rows:
        out["fst_folder"] = kept["base"]
    unmet = [words[word] for word, n in zip(asked, counts, strict=True) if not n]
    if unmet and scored:
        out["no_plugin_for"] = unmet
    if not scored:
        out["note"] = f"nothing installed is known for that; jobs: {', '.join(JOBS)}"
    elif len(asked) > 1 and not unmet and not any(all(f for f, _ in row) for row in fits):
        out["note"] = "no plugin answers every word"
    unknown = [p.name for p in pool if not p.jobs]
    if unknown and (asked or not wanted):
        # it may be one of these: nothing says what they do
        more = len(unknown) - MAX_UNKNOWN
        out["unknown"] = unknown[:MAX_UNKNOWN] + ([f"and {more} more"] if more > 0 else [])
    if kept["unlisted"] and (asked or not wanted):
        out["on_disk_not_scanned_by_fl"] = [
            f"{name} ({kind})" for name, kind in kept["unlisted"][:MAX_UNKNOWN]
        ]
    return out


def _text(p: Plugin) -> str:
    notes = {"trial": "a trial in editions that do not include it", "old": "kept for old projects"}
    return "; ".join(part for part in (p.does, notes.get(p.flag, "")) if part)
