"""Plan delivery: live into a running FL Studio, or as a MIDI file. Also plan storage."""

import contextlib
import json
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import flp, graft, paths, units
from fl_mcp.music.genres import ROLE_ORDER
from fl_mcp.music.midi import plan_to_midi
from fl_mcp.music.plan import Part, Plan

Call = Callable[[dict[str, Any]], Any]
B36 = "0123456789abcdefghijklmnopqrstuvwxyz"
BATCH_BYTES = 12000  # stays well under the bridge request limit
GROUP_COLORS = {
    "Drums": "#e8573d",
    "Bass": "#8a5cf5",
    "Harmony": "#3da5e8",
    "Melody": "#f2c14e",
    "FX": "#6fcf97",
}
ALIASES = {
    "ohat": (
        "open hat",
        "openhat",
        "ohat",
        "oh",
        "open",
        "open hi hat",
        "hi hat open",
        "open hihat",
        "hihat open",
        "hat open",
    ),  # fmt: skip
    "hat": ("hihat", "hi hat", "hat", "hh", "chh", "closed", "closehat"),
    "kick": ("kick", "bassdrum", "bass drum", "bd", "kck"),
    "snare": ("snare", "snr", "sd"),
    "clap": ("clap", "handclap", "clp"),
    "perc": ("perc", "percussion", "shaker", "rim", "tamb", "conga", "bongo", "tom", "rimshot"),
    "bass": ("bass", "808", "sub", "reese"),
    "chords": ("chord", "keys", "piano", "rhodes", "organ", "stab", "guitar"),
    "pad": ("pad", "strings", "atmos", "ambient"),
    "lead": ("lead", "melody", "hook", "pluck", "bell", "flute", "saz", "ney"),
    "arp": ("arp", "arpeggio", "sequence"),
    "fx": ("fx", "riser", "sweep", "impact", "effect", "noise", "uplifter", "downlifter"),
}
# what a Turkish producer writes on a track; compared without its dots and hooks
_TURKISH = {
    "kick": ("bas davul", "kik"),
    "snare": ("trampet",),
    "clap": ("alkis",),
    "hat": ("zil", "kapali zil"),
    "ohat": ("acik zil",),
    "perc": ("vurmali", "davul", "darbuka", "bendir", "kasik"),
    "bass": ("bas", "bas gitar"),
    "chords": ("akor", "gitar", "piyano"),
    "pad": ("yayli", "yaylilar"),
    "lead": ("melodi", "baglama", "keman", "klarnet", "kaval"),
    "fx": ("efekt",),
}
_ID = re.compile(r"^[a-z_]+-[0-9a-f]{1,16}$")


# ---------------------------------------------------------------- plan storage


def plans_dir() -> Path:
    return paths.data_dir() / "plans"


def save_plan(plan: Plan) -> Path:
    folder = plans_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{plan.id}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(plan.to_json(), encoding="utf-8")
    os.replace(tmp, path)
    others = [p for p in folder.glob("*.json") if p != path]
    newest = max((p.stat().st_mtime_ns for p in others), default=0)
    if path.stat().st_mtime_ns <= newest:  # two saves within one tick of the clock
        with contextlib.suppress(OSError):  # the plan is saved either way
            os.utime(path, ns=(newest + 1_000_000, newest + 1_000_000))
    for old in sorted(others, key=lambda p: p.stat().st_mtime_ns)[:-29]:
        old.unlink(missing_ok=True)
        old.with_suffix(".live").unlink(missing_ok=True)
    return path


def load_plan(plan_id: str = "") -> Plan:
    folder = plans_dir()
    if plan_id:
        if not _ID.match(plan_id):
            raise ValueError(f"bad plan id '{plan_id}'")
        path = folder / f"{plan_id}.json"
    else:
        found = (
            sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
            if folder.is_dir()
            else []
        )
        if not found:
            raise ValueError("no plan yet: create one with fl_produce action=plan or make")
        path = found[-1]
    if not path.is_file():
        raise ValueError(f"unknown plan '{plan_id}'")
    try:
        return Plan.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"plan file {path.name} is damaged ({exc}): make a new plan with fl_produce action=plan"
        ) from None


# ---------------------------------------------------------------- roles


def detect_roles(names: list[str]) -> tuple[dict[str, int], list[str]]:
    """Map instrument roles to channel indices by name. Returns (mapping, unmatched names)."""
    best: dict[str, tuple[int, int]] = {}
    unmatched = []
    for i, name in enumerate(names):
        text = f" {units.plain(name)} "
        hits = [
            (len(a), role)
            for role, aliases in ALIASES.items()
            for a in (*aliases, *_TURKISH.get(role, ()))
            if f" {a} " in text or (len(a) > 2 and f" {a}s " in text) or (len(a) >= 4 and a in text)
        ]
        if not hits:
            unmatched.append(name)
            continue
        score, role = max(hits)
        if role not in best or score > best[role][0]:
            best[role] = (score, i)
    return {r: best[r][1] for r in ROLE_ORDER if r in best}, unmatched


def parse_map(text: str) -> dict[str, int]:
    """'kick=0, bass=3' -> {'kick': 0, 'bass': 3}"""
    out = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        role, _, idx = part.partition("=")
        if role.strip() not in ROLE_ORDER or not idx.strip().isdigit():
            raise ValueError(
                f"channel map entries look like 'kick=0' (roles: {', '.join(ROLE_ORDER)})"
            )
        out[role.strip()] = int(idx)
    return out


# ---------------------------------------------------------------- live delivery


def grid_string(part: Part, bars: int) -> str:
    """One char per 16th step: '.' off, otherwise base-36 velocity (1..35 -> 4..127)."""
    cells = [0] * (bars * 16)
    for e in part.events:
        s = round(e.t * 4)
        if 0 <= s < len(cells):
            cells[s] = max(cells[s], max(1, round(e.v * 35 / 127)))
    return "".join("." if c == 0 else B36[c] for c in cells)


def rows(call: Call, kind: str) -> list[list[Any]]:
    out, start = [], 0
    while start is not None:
        page = call({"o": "list", "k": kind, "s": start, "n": 200})
        out += page["rows"]
        start = page["next"]
    return out


def send(call: Call, ops: list[dict[str, Any]], label: str) -> int:
    """Run ops as size-limited batches; returns the number of steps FL could not keep."""
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    size = 0
    for op in ops:
        n = len(json.dumps(op, separators=(",", ":")))
        if cur and (size + n > BATCH_BYTES or len(cur) >= 250):
            chunks.append(cur)
            cur, size = [], 0
        cur.append(op)
        size += n
    if cur:
        chunks.append(cur)
    bad = 0
    for i, chunk in enumerate(chunks, 1):
        bad += call({"o": "batch", "u": f"{label} {i}/{len(chunks)}", "s": chunk})["bad"]
    return bad


def apply_live(
    call: Call, plan: Plan, override: dict[str, int] | None = None, tidy: bool = False
) -> dict[str, Any]:
    ppq = call({"o": "status"}).get("ppq") or 96
    chans = rows(call, "channels")
    mapping, unmatched = detect_roles([c[1] for c in chans])
    mapping.update(override or {})
    bad_idx = [r for r, c in mapping.items() if not 0 <= c < len(chans)]
    if bad_idx:
        raise ValueError(
            f"channel index out of range for {', '.join(bad_idx)} (0..{len(chans) - 1})"
        )
    used = [p[0] for p in rows(call, "patterns")]
    base = max(used, default=0)
    if base + len(plan.patterns) > 999:
        raise ValueError(
            "FL Studio allows 999 patterns; remove unused ones or pick a shorter length"
        )
    swing = shift_ticks(plan.swing)
    ops: list[dict[str, Any]] = [{"o": "tr", "a": "tempo", "v": plan.bpm}]
    delivered: dict[str, int] = {}
    for i, pat in enumerate(plan.patterns):
        num = base + 1 + i
        group = pat.name.rsplit(" - ", 1)[-1]
        ops.append(
            {
                "o": "set",
                "k": "pattern",
                "i": num,
                "p": {"name": pat.name, "color": GROUP_COLORS.get(group, "#999999")},
            }
        )
        for role, part in pat.parts.items():
            if part.grid and role in mapping:
                ops.append(
                    {
                        "o": "grid",
                        "c": mapping[role],
                        "p": num,
                        "g": grid_string(part, pat.bars),
                        "sw": swing,
                    }
                )
                delivered[role] = delivered.get(role, 0) + 1
    ops.append({"o": "markers", "m": [[s.bar * 4 * ppq, s.name] for s in plan.sections][:64]})
    for role, ch in mapping.items():
        mix = plan.mix.get(role)
        if mix is None or role not in plan.roles:
            continue
        track = chans[ch][7]
        if track >= 1:
            ops.append({"o": "set", "k": "mixer", "i": track, "p": {"pan": mix.pan}})
            ops += [{"o": "eq", "i": track, "b": int(b), "f": f, "g": g} for b, f, g in mix.eq]
            if tidy and re.fullmatch(r"Insert \d+", str(_track_name(call, track))):
                ops.append({"o": "set", "k": "mixer", "i": track, "p": {"name": role.capitalize()}})
        else:
            ops.append({"o": "set", "k": "channel", "i": ch, "p": {"pan": mix.pan}})
    bad = send(call, ops, f"produce {plan.genre}")
    live = {"base": base, "mapping": mapping, "ppq": ppq}
    plans_dir().mkdir(parents=True, exist_ok=True)
    (plans_dir() / f"{plan.id}.live").write_text(json.dumps(live), encoding="utf-8")
    manual = sorted(
        {r for p in plan.patterns for r, x in p.parts.items() if not x.grid and r in mapping}
    )
    return {
        "patterns": [base + 1, base + len(plan.patterns)],
        "bpm": plan.bpm,
        "channels": {r: c for r, c in mapping.items() if r in plan.roles},
        "steps_delivered": delivered,
        "no_channel": [r for r in plan.roles if r not in mapping],
        "needs_notes": manual,
        "unmatched_channels": unmatched,
        "not_kept_by_fl": bad,
    }


def _track_name(call: Call, track: int) -> str:
    page = call({"o": "list", "k": "mixer", "s": track, "n": 1, "a": 1})
    return page["rows"][0][1] if page["rows"] else ""


def mapping_for(plan_id: str, names: list[str]) -> dict[str, int]:
    """Role to channel map used when the plan was applied, else guessed from channel names."""
    try:
        return live_state(plan_id)["mapping"]
    except ValueError:
        return detect_roles(names)[0]


def live_state(plan_id: str) -> dict[str, Any]:
    path = plans_dir() / f"{plan_id}.live"
    if not path.is_file():
        raise ValueError("apply this plan to FL Studio first (fl_produce action=apply)")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- files


def export_midi(plan: Plan, drums: str = "fl") -> Path:
    folder = paths.data_dir() / "out"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{plan.id}{'-gm' if drums == 'gm' else ''}.mid"
    part = path.with_name(f"{path.name}.part-{os.getpid()}-{threading.get_ident()}")
    try:
        part.write_bytes(plan_to_midi(plan, drums))
        paths.replace_whole(part, path)
    finally:
        part.unlink(missing_ok=True)
    return path


def shift_ticks(swing: float) -> int:
    """What a swing in percent (50 straight, 66 triplet) delays an off-16th by, at 96 to a beat."""
    return max(0, round((swing / 100 - 0.5) * 0.5 * 96))


def step_view(on: list[int], length: int, bar_steps: int = 16, grid: str | None = None) -> str:
    """Visual bar-grouped 16th-step strip, e.g. 'x...x...x...x...|....x.......x...'."""
    if grid:
        clean = re.sub(r"[\s|-]+", "", grid).lower()
        chunks = [clean[i : i + bar_steps] for i in range(0, len(clean), bar_steps)]
        return "|".join(chunks)
    active = set(on)
    chars = ["x" if i in active else "." for i in range(length)]
    return "|".join("".join(chars[i : i + bar_steps]) for i in range(0, length, bar_steps))


def _template_dirs() -> list[Path]:
    env = os.environ.get("FL_MCP_TEMPLATES", "").strip()
    dirs: list[Path] = []
    if env:
        dirs.extend(Path(p).expanduser() for p in env.split(os.pathsep) if p)
    else:
        for candidate in [
            paths.data_dir() / "templates",
            paths.fl_user_dir() / "Projects" / "Templates",
            *[d / "Data" / "Templates" for d in paths.fl_install_dirs()],
        ]:
            if candidate not in dirs:
                dirs.append(candidate)
    return [d for d in dirs if d.is_dir()]


def discover_templates(limit: int = 40) -> list[dict[str, Any]]:
    """Find valid .flp templates on disk. A ready one has clips and a named pattern with notes, so
    it is a piece to build on; `flp.build()` takes the others too."""
    found: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for root in _template_dirs():
        if len(found) >= limit:
            break
        for path in sorted(root.rglob("*.flp")):
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                summary = flp.Flp.parse(path.read_bytes()).summary()
            except (OSError, flp.FlpError):
                continue
            ready = bool(summary["named_pattern_with_notes"] and summary["playlist_items"] > 0)
            sampler_ready = bool(ready and summary["sampler_channel"])
            roles = detect_roles([c[1] for c in summary["channels"]])[0]
            found.append(
                {
                    "name": path.stem,
                    "rel": str(path.relative_to(root)),
                    "path": str(path),
                    "ready": ready,
                    "sampler_ready": sampler_ready,
                    "tempo": summary["tempo"],
                    "channels": len(summary["channels"]),
                    "patterns": summary["patterns"],
                    "playlist_items": summary["playlist_items"],
                    "roles": sorted(roles),
                }
            )
            if len(found) >= limit:
                break
    found.sort(
        key=lambda t: (
            not t["sampler_ready"],
            not t["ready"],
            0 if "4x4" in t["name"].lower() else 1,
            t["channels"],
            t["name"].lower(),
        )
    )
    return found


def _template(path: str) -> Path:
    raw = path.strip()
    low = raw.lower()
    if low == "auto":
        candidates = discover_templates()
        best = next((t for t in candidates if t["sampler_ready"]), None) or next(
            (t for t in candidates if t["ready"]), None
        )
        if not best:
            raise ValueError(
                "no ready FL Studio template found for template='auto'; pass an existing .flp "
                "with at least one named pattern containing a note and a playlist clip, or put "
                "one in ~/.fl-mcp/templates"
            )
        return Path(best["path"])
    f = Path(raw).expanduser()
    if f.suffix.lower() == ".flp" or "/" in raw or "\\" in raw:
        if f.suffix.lower() != ".flp" or not f.is_file():
            raise ValueError("template must be the path of an existing .flp project")
        return f
    candidates = discover_templates()
    matches = [t for t in candidates if low in t["name"].lower() or low in t["rel"].lower()]
    ready_match = next((t for t in matches if t["ready"]), None)
    picked = ready_match or (matches[0] if matches else None)
    if picked:
        return Path(picked["path"])
    raise ValueError("template must be the path of an existing .flp project (or 'auto')")


def _resolve_sound_spec(path: str, library: Any) -> str:
    if paths.fl_folder(path):
        return path
    low = path.lower()
    expanded = Path(path).expanduser()
    if not low.startswith(("fst:", "sf2:")) and expanded.is_file():
        return str(paths.allowed(expanded))
    if low.startswith("fst:"):
        preset = library.find_preset(path[4:].strip())
        if preset is None:
            raise ValueError(f"preset not found: {path[4:].strip()}")
        return str(preset)
    if low.startswith("sf2:"):
        sf2 = library.find_soundfont(path[4:].strip())
        if sf2 is None:
            raise ValueError(f"soundfont not found: {path[4:].strip()}")
        return str(sf2)
    if "/" not in path and "\\" not in path and expanded.suffix.lower() not in library.SAMPLE_EXT:
        if low.endswith(".sf2"):
            sf2 = library.find_soundfont(path)
            if sf2 is not None:
                return str(sf2)
        else:
            preset = library.find_preset(path)
            if preset is not None:
                return str(preset)
            if not low.endswith(".fst"):
                sf2 = library.find_soundfont(path)
                if sf2 is not None:
                    return str(sf2)
    raise ValueError(f"sample not found: {path}")


def parse_sounds(plan: Plan, text: str) -> tuple[bool, dict[str, str]]:
    """(whether 'auto' is among them, role -> path) of 'auto; role=path/preset/sf2; ...'."""
    from fl_mcp import library

    out: dict[str, str] = {}
    parts = [p for p in text.split(";") if p.strip()]
    auto = [p for p in parts if p.strip().lower() == "auto"]
    for part in parts:
        if part in auto:
            continue
        role, eq, path = part.partition("=")
        role, path = role.strip().lower(), path.strip().strip("\"'")
        if not eq or not role or not path:
            raise ValueError(f"'{part.strip()}' should look like role=path")
        if role not in (*plan.roles, "vocal"):
            raise ValueError(f"the plan has no {role} part (roles: {', '.join(plan.roles)})")
        out[role] = _resolve_sound_spec(path, library)
    return bool(auto), out


def voice_in(sounds: str | None) -> str | None:
    """The recording that `sounds` wants a song around: 'vocal=<file>'."""
    for part in (sounds or "").split(";"):
        role, eq, path = part.partition("=")
        if eq and role.strip().lower() == "vocal":
            return str(paths.allowed(path.strip().strip("\"'")))
    return None


def export_flp(
    plan: Plan,
    template: str | None = None,
    override: dict[str, int] | None = None,
    replace: bool = False,
    sounds: str | None = None,
) -> dict[str, Any]:
    """Write template + plan (patterns, notes, playlist) as a new project; the template is kept.
    Without a template the project is empty at first and every part gets a sound (see `band`)."""
    from fl_mcp import band

    out = paths.data_dir() / "out" / f"{plan.id}.flp"
    blank = not template or template.strip().lower() == "empty"
    auto, given = parse_sounds(plan, sounds) if sounds else (False, {})
    tpl_path = None if blank else _template(str(template))
    how = "replace" if replace else "append"
    voice = given.pop("vocal", None)
    if tpl_path is None or auto or voice:
        report = band.export(plan, out, given, tpl_path, override, how, voice)
    else:
        report = flp.build(tpl_path, plan, out, override, how, given or None)
    if tpl_path is not None:
        report["template"] = str(tpl_path)
    report["verify"] = flp.Flp.parse(out.read_bytes()).verify()
    return report


def inspect_flp(template: str | Path) -> dict[str, Any]:
    raw = str(template)
    if raw.strip().lower() in ("list", "templates"):
        items = discover_templates()
        return {
            "count": len(items),
            "ready_count": sum(1 for t in items if t["ready"]),
            "templates": items,
        }
    cand = Path(raw).expanduser()
    if cand.suffix.lower() in (".mid", ".midi", ".json"):
        from fl_mcp.music import reference

        if not cand.is_file():
            raise ValueError(f"no such score or MIDI file: {cand}")
        return reference.inspect_score(cand, paths.data_dir() / "exports")
    if cand.suffix.lower() == ".fst":
        if not cand.is_file():
            if "/" not in raw and "\\" not in raw:
                from fl_mcp import library

                found = library.find_preset(cand.stem)
                if found is not None:
                    cand = found
            if not cand.is_file():
                raise ValueError("preset must be an existing .fst file")
        info = flp.read_fst(cand)
        return {
            "kind": "preset",
            "file": info["file"],
            "plugin": info["plugin"],
            "name": info["name"],
            "param_bytes": len(info["params"]),
            "sf2": info["sf2"],
        }
    if cand.suffix.lower() == ".fsc":
        if not cand.is_file():
            raise ValueError("score must be an existing .fsc file")
        score = flp.read_fsc(cand)
        return {
            "kind": "score",
            "file": str(cand),
            "ppq": score["ppq"],
            "count": len(score["notes"]),
            "notes": score["notes"][:80],
        }
    zipped = cand.suffix.lower() == ".zip" and cand.is_file()
    path = cand if zipped else _template(raw)
    project = flp.Flp.open(path)
    summary = project.summary()
    if zipped:
        summary["kind"] = "zip"
    summary["template"] = str(path)
    summary["seconds"] = round(project.song_seconds() or 0.0, 1)
    summary["roles"], summary["unmatched"] = detect_roles([c[1] for c in summary["channels"]])
    summary["verify"] = project.verify()
    summary["parts"] = graft.parts(project)
    return summary


def arrange_flp(
    template: str | Path,
    length: str = "short",
    replace_playlist: bool = False,
) -> dict[str, Any]:
    """Expand an existing .flp/.zip loop into a multi-section arrangement, keeping patterns."""
    import time

    arrangements = {
        "sketch": [("Intro", 4), ("Verse", 4), ("Chorus", 8), ("Outro", 4)],
        "short": [
            ("Intro", 4),
            ("Verse A", 8),
            ("Chorus A", 8),
            ("Breakdown", 4),
            ("Chorus B", 8),
            ("Outro", 4),
        ],
        "full": [
            ("Intro", 8),
            ("Verse A", 8),
            ("Pre", 4),
            ("Chorus A", 8),
            ("Verse B", 8),
            ("Breakdown", 8),
            ("Chorus B", 8),
            ("Outro", 8),
        ],
    }

    src = Path(str(template)).expanduser()
    if not src.is_file():
        src = _template(str(template))
    project = flp.Flp.open(src)
    project.mend()
    bar_ticks = project.next_bar(1)  # as long as the first bar of the project is
    chans = project.channels()
    chan_roles, _ = detect_roles([c.name for c in chans])
    iid_to_role = {chans[idx].iid: role for role, idx in chan_roles.items()}

    pats = project.patterns()
    pat_blocks = project._pattern_blocks()
    non_empty = {pid: info for pid, info in pats.items() if info["notes"] > 0}
    if not non_empty:
        raise ValueError("source project has no pattern notes to arrange")

    pat_roles: dict[int, set[str]] = {}
    pat_lengths: dict[int, int] = {}
    for pid, info in non_empty.items():
        roles_here: set[str] = set()
        max_end = bar_ticks
        for s, e in pat_blocks[pid]["notes"]:
            for ev in project.events[s:e]:
                if ev.id != flp.NOTES:
                    continue
                for off in range(0, len(ev.data) - flp.NOTE.size + 1, flp.NOTE.size):
                    pos, _fl, ch_iid, nlen, _k, _g, *_ = flp.NOTE.unpack_from(ev.data, off)
                    max_end = max(max_end, pos + nlen)
                    if ch_iid in iid_to_role:
                        roles_here.add(iid_to_role[ch_iid])
        if not roles_here and info.get("name"):
            guessed, _ = detect_roles([info["name"]])
            roles_here = set(guessed)
        pat_roles[pid] = roles_here
        pat_lengths[pid] = max_end

    full_pids = sorted(non_empty)
    drum_pids = [
        p for p in full_pids if pat_roles[p] & {"kick", "snare", "clap", "hat", "ohat", "perc"}
    ]
    bass_pids = [p for p in full_pids if "bass" in pat_roles[p]]
    melodic_pids = [
        p
        for p in full_pids
        if (pat_roles[p] & {"chords", "pad", "lead", "arp", "vocal"})
        or (p not in drum_pids and p not in bass_pids)
    ]
    if not melodic_pids:
        melodic_pids = full_pids

    mode_key = length if length in arrangements else "short"
    form = arrangements[mode_key]
    # What the arrangement does not lay out anew stays where it is: audio, automation, and
    # patterns without a note.
    stays = [
        c
        for c in ([] if replace_playlist else project.playlist_items())
        if c.get("pattern") not in non_empty
    ]
    taken = {c["track"] for c in stays} | project.muted_tracks()
    lanes = [t for t in range(1, 501) if t not in taken][:12]
    clips: list[tuple[int, int, int, int]] = []
    markers: list[tuple[int, str]] = []
    bar_cursor = 0

    for sec_name, sec_bars in form:
        markers.append((bar_cursor * bar_ticks, sec_name))
        low = sec_name.lower()
        if "intro" in low or "outro" in low or "break" in low:
            use = melodic_pids
        elif "verse" in low or "pre" in low:
            use = list(dict.fromkeys([*melodic_pids, *bass_pids]))
        else:
            use = full_pids
        for lane, pid in zip(lanes, use, strict=False):
            step_bars = max(1, (pat_lengths[pid] + bar_ticks - 1) // bar_ticks)
            off = 0
            while off < sec_bars:
                span_bars = min(step_bars, sec_bars - off)
                clips.append(((bar_cursor + off) * bar_ticks, pid, span_bars * bar_ticks, lane))
                off += step_bars
        bar_cursor += sec_bars

    placed = {pid for _, pid, _, _ in clips}
    written = project.set_playlist(
        clips,
        "replace" if replace_playlist else "merge",
        synthesize=True,
        instead_of=full_pids,
    )
    starts_named = any(m["position"] == 0 for m in project.markers(0))
    ends = [c["position"] + c["length"] for c in stays]
    project.set_end_marker(max([bar_cursor * bar_ticks, *ends]), create=True)
    for tick, title in markers:  # after the end marker: a section may be called "End" too
        if tick or not starts_named:
            project.add_marker(tick, title)
    slug = re.sub(r"[^a-z0-9_-]+", "-", src.stem.lower()).strip("-") or "project"
    out_path = paths.unused(paths.data_dir() / "out" / f"arranged-{slug}-{int(time.time())}.flp")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(project.dumps())
    ver = flp.Flp.parse(out_path.read_bytes()).verify()
    return {
        "file": str(out_path),
        "source": str(src),
        "bars": bar_cursor,
        "sections": [[name, bars] for name, bars in form],
        "preserved_patterns": full_pids,
        "clips": written,
        **({"kept_clips": len(stays)} if stays else {}),
        **({"not_placed": left} if (left := [p for p in full_pids if p not in placed]) else {}),
        "verify": ver,
    }
