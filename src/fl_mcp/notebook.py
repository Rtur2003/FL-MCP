"""The notebook of a project: the plan with what is done, and notes, for the next chat, client or
model that works on it. Plain markdown under `~/.fl-mcp/context` that a person can edit as well."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import sys
import time
import unicodedata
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
_BLOCK = re.compile(r"^\s*(?:[-*+>#|]|\d+[.)]\s|```|~~~)")
_DATE = re.compile(r"^\d{4}-\d\d-\d\d\s+")
_GIVEN = re.compile(r"^\s*(?:[-*]\s+)?\[(\s?|x|-|all)\]\s*(.*)$", re.IGNORECASE)
# up to 59: 'Beat_140' is a tempo
_VERSION = re.compile(r"(?:_|[ _-]v)([1-9]|[1-5]\d)$", re.IGNORECASE)


def project(title: str | None) -> str:
    """The project's name in the title of FL's window, "" while it was never saved."""
    title = " ".join(unicodedata.normalize("NFC", title or "").split())
    name = re.sub(r"\s*-\s*FL Studio\b[^-]*$", "", title, flags=re.IGNORECASE)
    if name == title:
        # the program alone, with its version or edition, or before the file's name
        name = re.sub(r"^FL Studio\b(?![^-]*\.flp)[^-]*(-\s*|$)", "", title, flags=re.IGNORECASE)
    name = re.sub(r"\.flp\s*\*?$", "", name.strip(" *"), flags=re.IGNORECASE).strip()
    return "" if name.lower() == "untitled" else name


def find_title(status: dict[str, Any]) -> str | None:
    """A title that names the open project. FL's API only names the program ('FL Studio 2025'):
    the file's name is in the title of FL's window. Where windows cannot be read there is the
    title the user gave the project in its info (F11)."""
    given = status.get("title")
    if project(given):
        return given
    from fl_mcp import capture

    titles = [title for _, title in capture.fl_windows()]
    if titles or sys.platform == "win32":  # of two windows nothing says which one answers
        return titles[0] if len(titles) == 1 else given
    return str(status.get("name") or "").strip() or given


def open_project(status: dict[str, Any]) -> str | None:
    """The open project's name, "" while it was never saved, None when nothing tells which one
    is open."""
    from fl_mcp import capture

    if name := project(find_title(status)):
        return name
    return "" if len(capture.fl_windows()) == 1 else None


def _slug(name: str) -> str:
    """The name of a project's file: the project's own, with a hash where that loses something."""
    name = name.lower()
    slug = re.sub(r"[^\w]+", "-", name).strip("-")[:100]
    if len(name) <= 100 and re.fullmatch(r"\w+( \w+)*", name):
        return slug
    return f"{slug}-{hashlib.sha1(name.encode()).hexdigest()[:8]}".strip("-")


def _file(name: str) -> Path:
    return paths.context_dir() / f"project-{_slug(name)}.md"


def _studio() -> Path:
    return paths.context_dir() / "studio.md"


def _text(path: Path) -> tuple[str, bool]:
    """What the file says, and whether all of it could be read."""
    try:
        raw = paths.patiently(path.read_bytes)
    except FileNotFoundError:
        return "", True
    code = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return raw.decode(code), True
    except UnicodeDecodeError:
        return raw.decode(code, errors="replace"), False


def lines_in(path: Path) -> list[str]:
    return _text(path)[0].splitlines()


def _save(books: list[tuple[Path, list[str]]]) -> None:
    """Write all of the files, or leave all of them as they were."""

    def beside(path: Path, kind: str) -> Path:
        return path.with_name(f".{path.name}.{os.getpid()}.{kind}")

    done: list[Path] = []
    at = paths.context_dir()
    try:
        for at, lines in books:  # what needs room on the disk comes before any change
            beside(at, "new").write_text("\n".join(lines) + "\n", encoding="utf-8")
            if at.is_file():
                shutil.copyfile(at, beside(at, "old"))
        for at, _ in books:
            paths.patiently(lambda at=at: os.replace(beside(at, "new"), at))
            done.append(at)
    except OSError as exc:
        changed = []
        for path in done:
            old = beside(path, "old")
            try:
                paths.patiently(
                    lambda p=path, o=old: os.replace(o, p) if o.is_file() else p.unlink()
                )
            except OSError:
                changed.append(path.name)
        what = f"only {', '.join(changed)} was written" if changed else "nothing was written"
        raise ValueError(f"{what}, {at} cannot be changed: {exc}") from None
    finally:
        for path, _ in books:
            for kind in ("new", "old"):
                with contextlib.suppress(OSError):
                    beside(path, kind).unlink(missing_ok=True)


def _version(name: str) -> tuple[str, str, int] | None:
    """('Song', '_', 3) for 'Song_3'."""
    match = _VERSION.search(name)
    if match is None:
        return None
    return name[: match.start()], name[match.start() : match.start(1)], int(match[1])


def continues(name: str, before: str) -> bool:
    """Whether the project `name` is `before`, or a version that was saved from it."""
    now, then = _version(name), _version(before)
    if name == before or now is None:
        return name == before
    if then is None:
        return bool(before) and now[0] == before
    # FL does not count from 1: 'Track_1' and 'Track_2' are two songs
    return now[:2] == then[:2] and then[2] < now[2] and (now[1] != "_" or then[2] > 1)


def _earlier(name: str) -> str:
    """The version a project was saved from: 'Save new version' in FL turns 'Song' into 'Song_2'
    and that into 'Song_3'."""
    version = _version(name)
    if version is None:
        return ""
    stem, mark, number = version
    have = {path.name for path in paths.context_dir().glob("project-*.md")}
    older = [f"{stem}{mark}{n}" for n in range(number - 1, 0, -1)]
    if mark == "_" and older and f"project-{_slug(older[-1])}.md" in have:
        return ""  # FL does not count from 1: somebody numbers songs
    return next((n for n in [*older, stem] if n and f"project-{_slug(n)}.md" in have), "")


def _book(name: str) -> tuple[list[str], str]:
    """The lines of a project's notebook, and the version they come from if it has none yet."""
    if _file(name).is_file():
        return lines_in(_file(name)), ""
    before = _earlier(name)
    return (lines_in(_file(before)) if before else [f"# {name}"]), before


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


def _same(text: str) -> str:
    return " ".join(text.split()).casefold()


def _pick(have: list[tuple[Any, str]], text: str) -> Any:
    """The place of the entry that is `text`, or of the only one that is it but for its date, or
    of the only one that begins so."""
    want = _same(text)
    said = [(at, _same(t), _same(_DATE.sub("", t))) for at, t in have]
    for at, whole, _ in said:
        if whole == want:
            return at
    found = [at for at, _, bare in said if bare == want]
    found = found or [at for at, *both in said if any(t.startswith(want) for t in both)]
    if len(found) > 1:
        raise ValueError(f"{len(found)} lines begin with {text!r}: give the whole line")
    return found[0] if found else None


def _end(lines: list[str], at: int, *, steps: bool = True) -> int:
    """The line after an entry, the lines it is wrapped over and what is indented under it, with
    or without `steps` there."""

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip())

    end = at + 1
    while (
        end < len(lines)
        and lines[end].strip()
        and (indent(lines[end]) > indent(lines[at]) or not _BLOCK.match(lines[end]))
    ):
        if not steps and _STEP.match(lines[end]):
            break
        end += 1
    return end


def _add(lines: list[str], section: str, text: str, before: str = "") -> None:
    if len(text) > LINE_MAX:
        raise ValueError(f"a line holds {LINE_MAX} characters at most: {text[:40]!r}...")
    line = f"- {before}{text}"
    kinds = ("note",) if section == "Notes" else (" ", "x")
    at = [i for i, kind, _ in _items(lines) if kind in kinds]
    if at:
        lines.insert(_end(lines, at[-1]), line)
        return
    for i, text in enumerate(lines):
        if text.strip().lower() == f"## {section.lower()}":
            lines.insert(i + 1, line)
            return
    if lines and lines[-1].strip():
        lines.append("")
    lines += [f"## {section}", line]


def _tick(lines: list[str], text: str, done: bool) -> bool:
    """Tick or open a step, or plan it. True when it is done now and was not before."""
    steps = [(i, kind, t) for i, kind, t in _items(lines) if kind in (" ", "x")]
    still, over = ([(i, t) for i, kind, t in steps if kind == mark] for mark in (" ", "x"))

    def whole(have: list[tuple[int, str]]) -> int | None:
        return next((i for i, t in have if _same(t) == _same(text)), None)

    if whole(over if done else still) is not None and not (done and whole(still) is not None):
        return False
    at = whole(still if done else over)
    if at is None and done:
        at = _pick(still, text)  # the beginning is enough to tick a step, not to plan one
        if at is None and _pick(over, text) is not None:
            return False
        if at is None and still:
            names = "; ".join(t for _, t in still)
            raise ValueError(f"the plan has no step {text!r}; open steps: {names}")
    if at is None:
        _add(lines, "Plan", text, "[x] " if done else "[ ] ")
    else:
        lines[at] = re.sub(r"\[[ xX]\]", f"[{'x' if done else ' '}]", lines[at], count=1)
    return done


def _remove(books: list[list[str]], text: str, kinds: tuple[str, ...]) -> None:
    have = [((book, i), t) for book in books for i, kind, t in _items(book) if kind in kinds]
    at = _pick(have, text)
    if at is None:
        raise ValueError(f"no step or note {text!r} to remove")
    book, i = at
    del book[i : _end(book, i, steps=False)]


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


def _entries(text: str) -> list[tuple[str, str]]:
    """(mark, text) of every line given: "" or "x" for a step, "-", "-step" and "-all" for what
    goes, "all" for a note for every project, else "note"."""
    given = []
    for line in filter(str.strip, text.splitlines()):
        marks, body = [], line
        while len(marks) < 2 and (match := _GIVEN.match(body)):
            marks.append(match[1].strip().lower())
            body = match[2]
        body = " ".join(re.sub(r"^\s*[-*]\s+", "", body).split())
        if not body:
            raise ValueError(f"{line.strip()!r} has no text")
        if marks and marks[0] in ("-", "all") and marks[1:]:
            if sorted(marks) == ["-", "all"]:
                mark = "-all"
            elif marks[0] == "-" and marks[1] in ("", "x"):
                mark = "-step"
            else:
                raise ValueError(
                    f"{line.strip()!r}: these marks do not go together (a step belongs to one "
                    "project, not to all)"
                )
        else:
            mark = marks[0] if marks else "note"
            if marks[1:]:
                body = f"[{marks[1] or ' '}] {body}"
        given.append((mark, body))
    if not given:
        raise ValueError("nothing to write")
    return given


def write(title: str | None, text: str) -> dict[str, Any]:
    """Take in one entry per line and return the notebook: `[ ] step` plans, `[x] step` ticks,
    `[-] text` removes a step or a note, `[all] text` is a note for every project, `[-] [all] text`
    removes one of those, and any other line is a note. All lines are taken in, or none.
    `finished` counts the steps this ticked."""
    given = _entries(text)
    name = project(title)
    if not name and any(mark not in ("all", "-", "-all") for mark, _ in given):
        raise ValueError(
            "a notebook is kept under the project's name, and no name can be seen: save the "
            "project in FL first, or close the second FL Studio when two are open. "
            "'[all] text' is a note for every project"
        )
    today = time.strftime("%Y-%m-%d")
    finished = 0
    with _locked():
        lines, came_from = _book(name) if name else ([], "")
        studio = lines_in(_studio()) or ["# Every project"]
        before = list(lines), list(studio)
        for mark, body in given:
            if mark == "all":
                _add(studio, "Notes", body)
            elif mark == "note":
                _add(lines, "Notes", body, f"{today} ")
            elif mark == "-all":
                _remove([studio], body, ("note",))
            elif mark == "-step":
                _remove([lines], body, (" ", "x"))
            elif mark == "-":
                _remove([lines, studio], body, (" ", "x", "note"))
            else:
                finished += _tick(lines, body, mark == "x")
        source = _file(came_from or name) if name else None
        books = []
        for path, was, now, read_from in (
            (source and _file(name), before[0], lines, source),
            (_studio(), before[1], studio, _studio()),
        ):
            if now == was:
                continue
            if not _text(read_from)[1]:
                raise ValueError(
                    f"{read_from} is not UTF-8 text and writing it would spoil it: open it in an "
                    "editor and save it as UTF-8"
                )
            _check_size(was, now)
            books.append((path, now))
        _save(books)
    return {**read(title), **({"finished": finished} if finished else {})}


def _check_size(was: list[str], now: list[str]) -> None:
    def count(lines: list[str]) -> tuple[int, int]:
        kinds = [kind for _, kind, _ in _items(lines)]
        return kinds.count("note"), kinds.count(" ") + kinds.count("x")

    for old, new, most, what in zip(
        count(was), count(now), (NOTES_MAX, STEPS_MAX), ("notes", "steps"), strict=True
    ):
        if new > max(old, most):
            raise ValueError(f"a notebook holds {most} {what}: take out old ones with '[-] text'")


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
    try:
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
        every = _shown(_items(lines_in(_studio())))
        if every:
            out["all"] = every
        for path in (_file(before or name) if name else None, _studio()):
            if path and not _text(path)[1]:
                out["problem"] = f"{path} is not UTF-8 text: save it as UTF-8 in an editor"
    except OSError as exc:  # another program holds the file
        out["problem"] = f"the notebook cannot be read now: {exc}"
    return out


def brief(title: str | None) -> dict[str, Any] | None:
    """What a status says about the notebook; None when there is nothing in it."""
    book = read(title)
    plan, every = book.get("plan", []), book.get("all", {})
    done = sum(step.startswith("[x]") for step in plan)
    notes, for_all = (
        len(b.get("notes", [])) + b.get("older_notes", 0) + ("text" in b) for b in (book, every)
    )
    if not (plan or notes or for_all or "problem" in book):
        return None
    return {
        **({"plan": f"{done} of {len(plan)} done"} if plan else {}),
        **({"next": book["next"]} if book.get("next") else {}),
        **({"notes": notes} if notes else {}),
        **({"for_every_project": for_all} if for_all else {}),
        **{key: book[key] for key in ("from_version", "problem") if key in book},
        "read": "fl_transport action=note",
    }
