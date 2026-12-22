"""The notebook of a project: the plan with what is done, and notes, for the next chat, client or
model that works on it. Plain markdown under `~/.fl-mcp/context` that a person can edit as well."""

from __future__ import annotations

import contextlib
import locale
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fl_mcp import locks, paths

LINE_MAX = 300
STEPS_MAX = 80
NOTES_MAX = 200
NOTES_SHOWN = 30
TEXT_SHOWN = 1600

_STEP = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.*\S)\s*$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
_HEADING = re.compile(r"^#+\s+(.*\S)\s*$")
_DATE = re.compile(r"^\d{4}-\d\d-\d\d\s+")
_GIVEN = re.compile(r"^\s*(?:[-*]\s+)?\[(\s?|x|-|all)\]\s*(.*)$", re.IGNORECASE)
_VERSION = re.compile(r"(?:_|[ _-]v)([1-9]\d{0,2})$", re.IGNORECASE)


def project(title: str | None) -> str:
    """The project's name in the title of FL's window, "" while it was never saved."""
    name = re.sub(r"\s*-\s*FL Studio\b[^-]*$", "", (title or "").strip(), flags=re.IGNORECASE)
    name = re.sub(r"^FL Studio\b[^-]*(-\s*|$)", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\.flp\s*\*?$", "", name.strip(" *"), flags=re.IGNORECASE).strip()
    return "" if name.lower() == "untitled" else name


def find_title(status: dict[str, Any]) -> str | None:
    """A title that names the open project. FL's API only names the program ('FL Studio 2025'):
    the file's name is in the title of FL's window, and where that cannot be read there is the
    title the user gave the project in its info (F11)."""
    given, own = status.get("title"), str(status.get("name") or "").strip()
    if project(given):
        return given
    from fl_mcp import capture

    names = {title for _, title in capture.fl_windows() if project(title)}
    if len(names) == 1:  # with two projects open nothing says which one answers
        return names.pop()
    return own or given


def _file(name: str) -> Path:
    slug = re.sub(r"[^\w-]+", "-", name.lower()).strip("-")[:120] or "untitled"
    return paths.context_dir() / f"project-{slug}.md"


def _studio() -> Path:
    return paths.context_dir() / "studio.md"


def _lines(path: Path) -> list[str]:
    try:
        raw = paths.patiently(path.read_bytes)
    except FileNotFoundError:
        return []
    try:
        return raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:  # saved by an editor that writes the system's code page
        return raw.decode(locale.getpreferredencoding(False), errors="replace").splitlines()


def _save(path: Path, lines: list[str]) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    paths.patiently(lambda: os.replace(tmp, path))


def _earlier(name: str) -> str:
    """The version a project was saved from: 'Save new version' in FL counts its name up."""
    match = _VERSION.search(name)
    if match is None:
        return ""
    stem, mark = name[: match.start()], name[match.start() : match.start(1)]
    older = [f"{stem}{mark}{n}" for n in range(int(match[1]) - 1, 0, -1)]
    return next((n for n in [*older, stem] if n and _file(n).is_file()), "")


def _book(name: str) -> tuple[list[str], str]:
    """The lines of a project's notebook, and the version they come from if it has none yet."""
    if _file(name).is_file():
        return _lines(_file(name)), ""
    before = _earlier(name)
    return (_lines(_file(before)) if before else [f"# {name}"]), before


def _items(lines: list[str]) -> list[tuple[int, str, str]]:
    """(line, kind, text): kind is " " or "x" for a step, "note" for a note, "text" for whatever
    a person wrote around them."""
    items, section = [], ""
    for i, line in enumerate(lines):
        if step := _STEP.match(line):
            items.append((i, step[1].lower(), step[2]))
        elif heading := _HEADING.match(line):
            section = heading[1].lower()
            if section not in ("plan", "notes") and i:
                items.append((i, "text", line))
        elif section == "notes" and (bullet := _BULLET.match(line)):
            items.append((i, "note", bullet[1]))
        elif line.strip():
            items.append((i, "text", line.rstrip()))
    return items


def _find(lines: list[str], text: str, kinds: tuple[str, ...]) -> int | None:
    """The line that holds a step or note: its whole text, or the one text that begins so."""
    want = _DATE.sub("", text).casefold()
    have = [(i, _DATE.sub("", t).casefold()) for i, kind, t in _items(lines) if kind in kinds]
    for i, t in have:
        if t == want:
            return i
    begins = [i for i, t in have if t.startswith(want)]
    if len(begins) > 1:
        raise ValueError(f"{len(begins)} lines begin with {text!r}: give the whole line")
    return begins[0] if begins else None


def _add(lines: list[str], section: str, line: str) -> None:
    kinds = ("note",) if section == "Notes" else (" ", "x")
    at = [i for i, kind, _ in _items(lines) if kind in kinds]
    if not at:
        at = [i for i, text in enumerate(lines) if text.strip().lower() == f"## {section.lower()}"]
    if not at:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"## {section}", line]
    else:
        lines.insert(at[-1] + 1, line)


def _tick(lines: list[str], text: str, done: bool) -> None:
    mark = "x" if done else " "
    at = _find(lines, text, (" ", "x"))
    if at is not None:
        lines[at] = re.sub(r"\[[ xX]\]", f"[{mark}]", lines[at], count=1)
        return
    steps = [t for _, kind, t in _items(lines) if kind == " "]
    if done and steps:
        raise ValueError(f"the plan has no step {text!r}; open steps: {'; '.join(steps)}")
    _add(lines, "Plan", f"- [{mark}] {text}")


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    folder = paths.context_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".notebook.lock").open("a+b") as fh:
        held = locks.take(fh, 10)
        if held is False:
            raise ValueError("another FL-MCP process is writing a notebook; try again")
        try:
            yield
        finally:
            if held:
                locks.give(fh)


def write(title: str | None, text: str) -> dict[str, Any]:
    """Take in one entry per line and return the notebook: `[ ] step` plans, `[x] step` ticks,
    `[-] text` removes a step or a note, `[all] text` is a note for every project, and any other
    line is a note. Nothing is written when one of the lines cannot be taken in."""
    given = []
    for line in filter(str.strip, text.splitlines()):
        match = _GIVEN.match(line)
        mark, body = (match[1].strip().lower(), match[2]) if match else ("note", line)
        body = " ".join(re.sub(r"^\s*[-*]\s+", "", body).split())
        if not body:
            raise ValueError(f"{line.strip()!r} has no text")
        if len(body) > LINE_MAX:
            raise ValueError(f"a line holds {LINE_MAX} characters at most: {body[:40]!r}...")
        given.append((mark, body))
    if not given:
        raise ValueError("nothing to write")
    name = project(title)
    if not name and any(mark not in ("all", "-") for mark, _ in given):
        raise ValueError(
            "a notebook is kept under the project's name, and no name can be seen: save the "
            "project in FL first, close a second FL Studio, or give it a title in its info (F11). "
            "'[all] text' is a note for every project"
        )
    today = time.strftime("%Y-%m-%d")
    with _locked():
        lines, _ = _book(name) if name else ([], "")
        studio = _lines(_studio()) or ["# Every project"]
        before = list(lines), list(studio)
        for mark, body in given:
            if mark == "all":
                _add(studio, "Notes", f"- {body}")
            elif mark == "note":
                _add(lines, "Notes", f"- {today} {body}")
            elif mark == "-":
                book = lines
                at = _find(book, body, (" ", "x", "note"))
                if at is None:
                    book, at = studio, _find(studio, body, ("note",))
                if at is None:
                    raise ValueError(f"no step or note {body!r} to remove")
                del book[at]
            else:
                _tick(lines, body, mark == "x")
        for book in (lines, studio):
            kinds = [kind for _, kind, _ in _items(book)]
            if kinds.count("note") > NOTES_MAX or kinds.count(" ") + kinds.count("x") > STEPS_MAX:
                raise ValueError(
                    f"a notebook holds {STEPS_MAX} steps and {NOTES_MAX} notes: take out old ones "
                    "with '[-] text'"
                )
        if lines != before[0]:
            _save(_file(name), lines)
        if studio != before[1]:
            _save(_studio(), studio)
    return read(title)


def _shown(items: list[tuple[int, str, str]]) -> dict[str, Any]:
    notes = [text for _, kind, text in items if kind == "note"]
    text = "\n".join(text for _, kind, text in items if kind == "text")
    return {
        **({"notes": notes[-NOTES_SHOWN:]} if notes else {}),
        **({"older_notes": len(notes) - NOTES_SHOWN} if len(notes) > NOTES_SHOWN else {}),
        **({"text": text[:TEXT_SHOWN]} if text else {}),
    }


def read(title: str | None) -> dict[str, Any]:
    """The project's notebook, and the notes for every project under `all`."""
    name = project(title)
    out: dict[str, Any] = {"project": name}
    if name:
        lines, before = _book(name)
        items = _items(lines)
        steps = [(kind, text) for _, kind, text in items if kind in (" ", "x")]
        out["file"] = str(_file(name))
        if before:
            out["from_version"] = before
        if steps:
            out["plan"] = [f"[{kind}] {text}" for kind, text in steps]
            out["next"] = next((text for kind, text in steps if kind == " "), None)
        out.update(_shown(items))
    every = _shown(_items(_lines(_studio())))
    if every:
        out["all"] = every
    return out


def brief(title: str | None) -> dict[str, Any] | None:
    """What a status says about the notebook; None when there is nothing in it."""
    name = project(title)
    kinds = [(kind, text) for _, kind, text in _items(_book(name)[0])] if name else []
    done, still = ([t for k, t in kinds if k == mark] for mark in ("x", " "))
    notes = sum(k in ("note", "text") for k, _ in kinds)
    if not (done or still or notes):
        return None
    return {
        **({"plan": f"{len(done)} of {len(done) + len(still)} done"} if done or still else {}),
        **({"next": still[0]} if still else {}),
        **({"notes": notes} if notes else {}),
        "read": "fl_transport action=note",
    }
