"""Draft mode: edits to the open project wait in a queue until someone applies them.

The queue is a file, so the Studio window and every server process see the same one. An entry
is a whole tool call (name and arguments): applying it runs the tool again, for real.
"""

import contextlib
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fl_mcp.paths import data_dir, patiently

MAX_PENDING = 200
CLAIM_S = 300.0  # an apply that has not finished after this long is taken for dead
_LOCK = threading.Lock()
_CACHE: tuple[tuple[int, int], dict[str, Any]] | None = None


class Staged(Exception):
    """Raised where a tool would change the project while draft mode is on."""


LOCK_S = 15.0  # a queue held for longer is reported, not written over


class Busy(ValueError):
    """Another client is applying the staged edits, or holds their file."""


def _path() -> Path:
    return data_dir() / "draft.json"


@contextlib.contextmanager
def _locked(wait: float | None = None) -> Iterator[None]:
    """One writer at a time, across threads and across the processes that share the file."""
    with _LOCK:
        lock = _path().with_suffix(".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        with open(lock, "a+b") as fh:
            held = _lock_file(fh, LOCK_S if wait is None else wait)
            try:
                yield
            finally:
                if held:
                    _unlock_file(fh)


def _lock_file(fh: Any, wait: float) -> bool:
    """Lock the first byte; False when the file system knows no locks. A program that ends lets
    its lock go, so only one that hangs can hold it for all of `wait`."""
    deadline = time.monotonic() + wait
    while True:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (PermissionError, BlockingIOError):  # somebody else has it
            if time.monotonic() >= deadline:
                raise Busy(
                    f"another FL-MCP process has held the staged edits for {wait:.0f} s; nothing "
                    "was changed, try again"
                ) from None
            time.sleep(0.01)
        except OSError:
            return False


def _unlock_file(fh: Any) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _load() -> dict[str, Any]:
    global _CACHE
    path = _path()
    try:
        st = patiently(path.stat)
        stamp = (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return {"on": False, "queue": [], "serial": 0, "applying": None}
    if _CACHE and _CACHE[0] == stamp:
        return _CACHE[1]
    try:
        # a file that cannot be read is not an empty queue: the next save would drop every edit
        raw = json.loads(patiently(lambda: path.read_text(encoding="utf-8")))
    except ValueError:
        raw = {}
    queue = raw.get("queue") if isinstance(raw, dict) else None
    state = {
        "on": bool(isinstance(raw, dict) and raw.get("on")),
        "queue": [e for e in queue if isinstance(e, dict)] if isinstance(queue, list) else [],
        "serial": int(raw.get("serial") or 0) if isinstance(raw, dict) else 0,
        "applying": raw.get("applying") if isinstance(raw, dict) else None,
    }
    _CACHE = (stamp, state)
    return state


def _save(state: dict[str, Any]) -> None:
    global _CACHE
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    patiently(lambda: os.replace(tmp, path))
    _CACHE = None


def on() -> bool:
    return bool(_load()["on"])


def pending() -> list[dict[str, Any]]:
    return list(_load()["queue"])


def set_on(flag: bool) -> dict[str, Any]:
    with _locked():
        state = dict(_load())
        state["on"] = bool(flag)
        _save(state)
    return brief()


def add(tool: str, args: dict[str, Any], why: str) -> dict[str, Any]:
    """Queue one tool call; returns the entry with its number."""
    with _locked():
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
    with _locked():
        state = dict(_load())
        queue = list(state["queue"])
        keep = [] if numbers is None else [e for e in queue if e.get("n") not in set(numbers)]
        state["queue"] = keep
        if numbers is None:
            state["applying"] = None  # discarding everything also frees a claim left by a crash
        _save(state)
    return len(queue) - len(keep)


def claim() -> list[dict[str, Any]]:
    """Take the queue for applying. A second client that asks meanwhile gets Busy, so no staged
    call runs twice."""
    with _locked():
        state = dict(_load())
        held = state.get("applying")
        age = time.time() - float(held.get("t") or 0) if isinstance(held, dict) else CLAIM_S
        if 0 <= age < CLAIM_S:
            raise Busy(
                f"another client started applying the staged edits {age:.0f} s ago; wait for "
                "it, or fl_transport action=discard drops the queue and frees it"
            )
        state["applying"] = {"pid": os.getpid(), "t": time.time()}
        _save(state)
        return list(state["queue"])


def release(done: list[int]) -> None:
    """End an apply: the calls that ran leave the queue, the others stay."""
    with _locked(wait=120):  # they would run a second time if they stayed
        state = dict(_load())
        gone = set(done)
        state["queue"] = [e for e in state["queue"] if e.get("n") not in gone]
        state["applying"] = None
        _save(state)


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
