"""New sounds from the one a plugin has: change some of its knobs a little, keep a state under a
name, go back to it, or go part of the way there. Only what the plugin shows as a parameter is
kept, in ~/.fl-mcp/patches; a preset it loaded from its own browser is more than that."""

from __future__ import annotations

import json
import random
import re
import time
from typing import Any

from fl_mcp import knobs, paths, plugins_kb
from fl_mcp.knobs import Call, _Plugin, read

MOST = 960  # parameters that are read
BATCH = 40  # that the script sets in one request
KEEP = 24  # states of one plugin
BEFORE = "before"  # where the state before a change goes
_OP = re.compile(r"\s*(mutate|keep|back|blend)\s*=\s*(.+?)\s*", re.I)
# Not for chance: what changes the level, the pitch or what the plugin listens to.
_LEFT_ALONE = re.compile(
    r"volume|level|gain|master|output|main|bypass|enable|mute|solo|on/off|program|preset|tempo|"
    r"sync|tune|tuning|pitch|octave|coarse|semi|cent|transpose|key|midi|\bcc\b|poly|voices?\b|"
    r"porta|glide|quality|oversampl",
    re.I,
)

Row = list[Any]  # [index, name, value 0-1, what the plugin shows]


def asked(settings: str) -> tuple[str, str] | None:
    """(what, how) when `settings` is one of these words and not a parameter's name."""
    m = _OP.fullmatch(settings)
    if m is None:
        return None
    what, how = m[1].lower(), m[2]
    if what == "blend" and ":" not in how:
        return None  # a knob of that name
    return what, how


def _rows(plug: _Plugin, find: str = "") -> list[Row]:
    cat = find.strip().lower().startswith("cat:")
    out: list[Row] = []
    at: int | None = 0
    while at is not None and len(out) < MOST:
        page = plug.rows("" if cat else find, at)
        out += page["rows"]
        at = page["next"]
    return plugins_kb.filter_params_by_category(out, find) if cat else out


def _file(plugin: str) -> Any:
    return paths.data_dir() / "patches" / knobs._file(plugin).name


def _states(plugin: str) -> dict[str, dict[str, Any]]:
    file = _file(plugin)
    if not file.exists():
        return {}
    try:
        held = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"the kept states in {file} cannot be read, so none is written: {exc}"
        ) from exc
    if not isinstance(held, dict):
        raise ValueError(f"the kept states in {file} are not a set of states: none is written")
    return held


def _before(ref: dict[str, Any]) -> str:
    """The state before a change is of one plugin, not of all with its name."""
    return ":".join([BEFORE, *(f"{k}{ref[k]}" for k in sorted(ref))])


def _names(states: dict[str, Any], before: str) -> list[str]:
    return sorted(BEFORE if k == before else k for k in states if ":" not in k or k == before)


def _keep(plugin: str, name: str, rows: list[Row]) -> None:
    states = _states(plugin)
    states.pop(name, None)
    named = [k for k in states if not k.startswith(BEFORE)]
    if not name.startswith(BEFORE) and len(named) >= KEEP:
        raise ValueError(
            f"{KEEP} states of this plugin are kept already: keep it under one of their names, "
            f"such as {named[0]}, which it then replaces"
        )
    states[name] = {"at": int(time.time()), "values": {str(r[0]): [r[1], r[2]] for r in rows}}
    file = _file(plugin)
    file.parent.mkdir(parents=True, exist_ok=True)
    paths.write_whole(file, json.dumps(states, separators=(",", ":")))


def _set(call: Call, ref: dict[str, Any], values: dict[int, float]) -> None:
    items = [{"p": p, "v": round(v, 5)} for p, v in values.items()]
    for k in range(0, len(items), BATCH):
        call({"o": "param", **ref, "a": "many", "set": items[k : k + BATCH]})


@knobs.alone()
def run(call: Call, ref: dict[str, Any], what: str, how: str, find: str = "") -> dict[str, Any]:
    plug = _Plugin(call, ref)
    rows = _rows(plug)
    if not rows:
        raise ValueError("this plugin shows no parameters")
    name = how.lower()
    out: dict[str, Any] = {"plugin": plug.plugin}
    if what == "keep":
        if not re.fullmatch(r"[\w -]{1,40}", name) or name == BEFORE:
            raise ValueError("keep needs a name of letters and digits, as in keep=dark one")
        _keep(plug.plugin, name, rows)
        names = _names(_states(plug.plugin), _before(ref))
        return {**out, "kept": name, "params": len(rows), "names": names}
    if what == "mutate":
        wanted = _mutated(_rows(plug, find) if find else rows, name, bool(find))
    else:
        share, _, name = name.rpartition(":") if what == "blend" else ("1", "", name)
        wanted = _toward(plug.plugin, rows, name.strip(), share, _before(ref))
    if not wanted:
        return {**out, "changed": 0, "note": "nothing to change"}
    _keep(plug.plugin, _before(ref), rows)
    _set(call, ref, wanted)
    old = {r[0]: r for r in rows}
    now = [r for r in _rows(plug) if r[0] in wanted]
    now.sort(key=lambda r: -abs(r[2] - old[r[0]][2]))
    out["changed"] = len(wanted)
    out["cols"] = ["i", "name", "before", "after"]
    out["rows"] = [[r[0], r[1], old[r[0]][3], r[3]] for r in now[:16]]
    if missed := [r[1] for r in now if abs(r[2] - wanted[r[0]]) > 0.02]:
        out["elsewhere"] = missed[:8]  # steps, or a knob that something else holds
    out["undo"] = f"settings='back={BEFORE}'"
    return out


def _mutated(rows: list[Row], how: str, chosen: bool) -> dict[int, float]:
    m = re.fullmatch(r"(0?\.\d+|1|1\.0)(?:\s+seed\s*=\s*(\d+))?", how)
    if m is None or not 0.01 <= float(m[1]) <= 0.5:
        raise ValueError(
            "mutate needs how far, 0.01 to 0.5, and may have a seed: mutate=0.1 seed=3"
        )
    far, rng = float(m[1]), random.Random(int(m[2]) if m[2] else None)
    loose = [r for r in rows if read(r[3]) is not None and (chosen or not _LEFT_ALONE.search(r[1]))]
    if not loose:
        raise ValueError("no knob here can be changed by chance: name some with find")
    picked = loose if len(loose) <= BATCH else rng.sample(loose, BATCH)
    return {r[0]: min(1.0, max(0.0, r[2] + rng.gauss(0, far))) for r in picked}


def _toward(plugin: str, rows: list[Row], name: str, share: str, before: str) -> dict[int, float]:
    states = _states(plugin)
    if (before if name == BEFORE else name) not in states:
        known = ", ".join(_names(states, before)) or "none is kept yet: settings='keep=<name>'"
        raise ValueError(f"no state '{name}' of {plugin}: {known}")
    try:
        far = float(share)
    except ValueError:
        far = -1.0
    if not 0 < far <= 1:
        raise ValueError("blend needs a share of 0 to 1 and a name, as in blend=0.5:dark one")
    values = states[before if name == BEFORE else name]["values"]
    out = {}
    for p, title, now, text in rows:
        kept = values.get(str(p))
        if kept is None or kept[0] != title or abs(kept[1] - now) < 1e-4:
            continue
        if read(text) is None:  # a word: there is nothing between Saw and Sine
            if far >= 0.5:
                out[p] = kept[1]
        else:
            out[p] = now + far * (kept[1] - now)
    return out
