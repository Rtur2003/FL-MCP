"""Draft mode: edits to the open project wait in a queue until someone applies them.

The queue is a file, so the Studio window and every server process see the same one. An entry
is a whole tool call (name and arguments): applying it runs the tool again, for real.
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fl_mcp.paths import data_dir

MAX_PENDING = 200
_LOCK = threading.Lock()
_CACHE: tuple[int, dict[str, Any]] | None = None


class Staged(Exception):
    """Raised where a tool would change the project while draft mode is on."""


def _path() -> Path:
    return data_dir() / "draft.json"


def _load() -> dict[str, Any]:
    global _CACHE
    path = _path()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return {"on": False, "queue": [], "serial": 0}
    if _CACHE and _CACHE[0] == stamp:
        return _CACHE[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    queue = raw.get("queue") if isinstance(raw, dict) else None
    state = {
        "on": bool(isinstance(raw, dict) and raw.get("on")),
        "queue": [e for e in queue if isinstance(e, dict)] if isinstance(queue, list) else [],
        "serial": int(raw.get("serial") or 0) if isinstance(raw, dict) else 0,
    }
    _CACHE = (stamp, state)
    return state


def _save(state: dict[str, Any]) -> None:
    global _CACHE
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    _CACHE = None


def on() -> bool:
    return bool(_load()["on"])


def pending() -> list[dict[str, Any]]:
    return list(_load()["queue"])


def set_on(flag: bool) -> dict[str, Any]:
    with _LOCK:
        state = dict(_load())
        state["on"] = bool(flag)
        _save(state)
    return brief()


def add(tool: str, args: dict[str, Any], why: str) -> dict[str, Any]:
    """Queue one tool call; returns the entry with its number."""
    with _LOCK:
        state = dict(_load())
        queue = list(state["queue"])
        if len(queue) >= MAX_PENDING:
            raise ValueError(
                f"{MAX_PENDING} edits are already staged: apply or discard them first "
                "(fl_transport action=apply | discard)"
            )
        state["serial"] = int(state["serial"]) + 1
        entry = {"n": state["serial"], "tool": tool, "args": args, "why": why, "t": time.time()}
        json.dumps(entry)  # an argument that cannot be stored must fail here, not at apply
        state["queue"] = [*queue, entry]
        _save(state)
    return entry


def drop(numbers: list[int] | None = None) -> int:
    """Remove the given entries, or all of them. Returns how many went."""
    with _LOCK:
        state = dict(_load())
        queue = list(state["queue"])
        keep = [] if numbers is None else [e for e in queue if e.get("n") not in set(numbers)]
        state["queue"] = keep
        _save(state)
    return len(queue) - len(keep)


def describe(entry: dict[str, Any]) -> str:
    """The call as a person would type it: 'fl_set kind=mixer index=3 volume=0.6'."""
    parts = [str(entry.get("tool", "?"))]
    for key, value in (entry.get("args") or {}).items():
        text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
        if len(text) > 60:
            text = text[:57] + "..."
        parts.append(f"{key}={text}")
    return " ".join(parts)


def brief() -> dict[str, Any]:
    state = _load()
    return {
        "draft": bool(state["on"]),
        "pending": [{"n": e.get("n"), "call": describe(e)} for e in state["queue"]],
    }
