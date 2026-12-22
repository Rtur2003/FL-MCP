"""Edit the open project where FL's scripting API cannot: save, change the file, load it again.

The order is what makes it safe. FL saves first and the file on disk must really have been written;
that file goes into a backup; the edits are made in memory, written beside the project and read
back; only then the new file takes the place of the old one in a single step. FL loads it, says so
through the change feed, and saves it once more: what FL wrote must hold the clips and points that
were asked for. Wherever this stops, the answer says what is on disk and how to go back.

A project is loaded by starting FL Studio with it: FL hands the file to the window that is already
open (FL 25.2.5 took 2 to 4 seconds) and reads it from disk even when it has that file open.
"""

import contextlib
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fl_mcp import clips, flp, locks
from fl_mcp.bridge import FLError
from fl_mcp.paths import data_dir

SAVE_S = 30.0  # a project of 40 MB on a busy disk
LOAD_S = 120.0  # plugins and samples load with the project
KEEP = 30  # backups of one project
ROWS = 200  # clips in one listing

EDITS = (
    "plan is a JSON list, run in order; times are beats; clip is the number in the list and a new "
    "clip gets next_clip, the one after it the next. {op:move,clip,at,track} "
    "{op:trim,clip,start,length} {op:split,clip,at} {op:mute,clip,on} {op:remove,clip} "
    "{op:copy,clip,at,track} {op:place,pattern,at,length,track} "
    "{op:points,channel,set:[[beat,value,tension,curve]],remove:[beat],replace:[...]} "
    "{op:automate,target,points,at,track,name}. plan=restore puts the last backup back"
)

Call = Callable[..., Any]


@dataclass
class Studio:
    """What this needs from the computer, apart from the bridge. The tests pass their own."""

    windows: Callable[[], list[tuple[str, str]]]  # (title, path of the program) of each open FL
    start: Callable[[Path, str], Any]  # hand a project to the FL Studio at that path
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], float] = time.time


def fl_windows() -> list[tuple[str, str]]:
    """Title and program of every FL Studio main window; a hidden render has none here."""
    if sys.platform != "win32":
        from fl_mcp import desk, install

        if not install.is_fl_running():
            return []
        titles: list[str] = []
        with contextlib.suppress(desk.DeskError):  # no permission to read the screen
            screen = desk.Desk(desk.make_backend())
            titles = [w.title for w in screen.backend.windows() if screen.is_fl(w)]
        return [(next((t for t in titles if "FL Studio" in t), ""), "")]
    import ctypes
    from ctypes import wintypes

    u32, k32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    u32.FindWindowExW.restype = wintypes.HWND
    u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    out: dict[int, tuple[str, str]] = {}
    hwnd = None
    while hwnd := u32.FindWindowExW(None, hwnd, "TFruityLoopsMainForm", None):
        title = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, title, 512)
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        program = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        handle = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            if not k32.QueryFullProcessImageNameW(handle, 0, program, ctypes.byref(size)):
                program.value = ""
            k32.CloseHandle(handle)
        out[pid.value] = (title.value, program.value)
    return list(out.values())


def start_fl(project: Path, program: str) -> Any:
    from fl_mcp import render

    return render.launch_fl(project, exe=Path(program) if program else None)


STUDIO = Studio(fl_windows, start_fl)
_BUSY = threading.Lock()
_LISTED: dict[str, clips.Listing] = {}  # project -> its clips under the numbers the client knows
_KEPT: dict[str, clips.Listing] = {}  # the same for each backup, for when it is put back


@contextlib.contextmanager
def _alone() -> Iterator[None]:
    """One edit at a time: every AI client starts a server process of its own, and the second edit
    would replace the project while FL loads the first."""
    busy = "another edit of the open project is still running"
    if not _BUSY.acquire(blocking=False):
        raise ValueError(busy)
    try:
        # not under FL_MCP_DIR: clients with different data folders share one FL Studio
        folder = Path.home() / ".fl-mcp"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "edit.lock", "a+b") as fh:
            held = locks.take(fh, 0)
            if held is False:
                raise ValueError(f"{busy}, in another AI client")
            try:
                yield
            finally:
                if held:
                    locks.give(fh)
    finally:
        _BUSY.release()


# ---- files


def backup_dir() -> Path:
    return data_dir() / "backups"


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write(path: Path, raw: bytes) -> None:
    """Write a new file completely or not at all, and check that the disk holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if _digest(path.read_bytes()) != _digest(raw):
            raise OSError(f"{path} does not hold what was written")
    except BaseException:
        with contextlib.suppress(OSError):
            path.unlink()
        raise


def _swap(new: Path, target: Path, studio: Studio) -> None:
    """Put `new` in the place of `target` in one step; FL or a virus scanner may hold it shortly."""
    for left in range(9, -1, -1):
        try:
            os.replace(new, target)
            return
        except PermissionError:
            if not left:
                raise
            studio.sleep(0.3)


def _key(project: Path) -> str:
    """The first part of a project's backup names: two projects may share a file name."""
    stem = re.sub(r"[^\w .()-]", "_", project.stem)[:80]
    return f"{stem}-{_digest(os.path.normcase(str(project)).encode())[:8]}-"


def backups(project: Path) -> list[Path]:
    """The backups of a project, oldest first."""
    folder = backup_dir()
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir() if f.name.startswith(_key(project)))


def back_up(project: Path, raw: bytes, now: float) -> Path:
    folder, stamp = backup_dir(), time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    folder.mkdir(parents=True, exist_ok=True)
    k = 0
    while (path := folder / f"{_key(project)}{stamp}-{k:02d}.flp").exists():
        k += 1
    part = path.with_suffix(".part")
    _write(part, raw)
    os.replace(part, path)
    for old in [f for f in backups(project) if f.suffix == ".flp"][:-KEEP]:
        with contextlib.suppress(OSError):
            old.unlink()
    return path


# ---- the open project


def _locate(given: str | None, titles: list[str]) -> Path:
    if given and given.strip().lower() != "auto":
        path = Path(given.strip().strip('"')).expanduser().resolve()
        if path.suffix.lower() != ".flp" or not path.is_file():
            raise ValueError(f"not an existing .flp project: {path}")
        return path
    from fl_mcp import render

    name = next((m[1] for t in titles if (m := re.match(r"\s*(.+?\.flp)\b", t, re.I))), None)
    if name is None:
        raise ValueError(
            "which project? Pass template=<path of the .flp>. A project that was never saved has "
            "no file yet: save it in FL Studio first"
        )
    found = {
        f.resolve()
        for base in render.project_dirs()
        if base.is_dir()
        for f in base.rglob("*.flp")
        if f.name.lower() == name.lower()
    }
    if len(found) != 1:
        why = "is in several project folders" if found else "is not in FL's project folders"
        raise ValueError(f"'{name}' {why}: pass template=<its path>")
    return found.pop()


def _shows(title: str, project: Path) -> bool:
    """FL's title starts with the name of the file, as in 'song.flp - FL Studio 2025'."""
    program = re.match(r"(.*)\s-\s+FL Studio\b", title, re.IGNORECASE)
    name = (program[1] if program else title).strip(" *").lower()
    return name in (project.name.lower(), project.stem.lower())


def _open_here(call: Call, project: Path, windows: list[tuple[str, str]]) -> None:
    """Raise unless FL has `project` open and can be asked to save it."""
    if len(windows) > 1:
        raise ValueError(
            f"{len(windows)} FL Studio windows are open and either could take the project: close "
            "all but one"
        )
    title = windows[0][0]  # the script's ui.getProgTitle says "FL Studio 2025" and no more
    if not title:
        raise ValueError(
            "the title of FL Studio's window cannot be read, so it is not known which project is "
            "open: close FL to edit the file alone, or allow Accessibility for this app on a Mac"
        )
    if not _shows(title, project):
        raise ValueError(
            f"FL Studio shows '{title}', not {project.name}: open that project first, or close FL "
            "to edit the file alone. A project that was never saved has to be saved once"
        )
    if call({"o": "status"}).get("rec"):
        raise ValueError("FL Studio is recording: stop it first")


def _save(call: Call, project: Path, studio: Studio) -> bytes:
    """Let FL save, and return the file it wrote. Raises when the file did not change."""

    def look() -> tuple[int, int]:
        st = project.stat()
        return st.st_mtime_ns, st.st_size

    before, last = look(), None
    call({"o": "tr", "a": "save"})
    end = studio.clock() + SAVE_S
    while studio.clock() < end:
        studio.sleep(0.3)
        try:
            now = look()
        except OSError:  # FL is replacing the file
            continue
        if now != before and now == last:
            with contextlib.suppress(OSError, flp.FlpError):
                raw = project.read_bytes()
                flp.Flp.parse(raw)
                return raw
        last = now
    raise ValueError(
        f"FL Studio did not write {project} within {SAVE_S:.0f} s. A dialog may be waiting in FL, "
        "or it has another project of the same name open. Nothing was edited"
    )


def _changed(call: Call) -> bool:
    """Whether FL holds something that is not in the file."""
    return bool(call({"o": "call", "c": [["general.getChangedFlag"]]})[0])


def _load(
    call: Call, project: Path, program: str, studio: Studio, settled: bool = False
) -> str | None:
    """Hand the file to FL. None once FL reports the load, else what is known instead.

    With `settled` FL held nothing but the file after its save. A change made since then would be
    lost, or FL would ask to save it and write the old project over the edited one."""
    since = call({"o": "changes"})["e"]
    if settled and _changed(call):
        raise ValueError("something was changed in FL while the edit was made: run it again")
    studio.start(project, program)
    end = studio.clock() + LOAD_S
    while studio.clock() < end:
        studio.sleep(0.5)
        try:
            feed = call({"o": "changes", "since": since})
            loaded = "project" in feed.get("areas", ()) or feed.get("e", since) < since
            if loaded and any(_shows(w[0], project) for w in studio.windows()):
                return None
        except FLError:  # FL does not answer while it loads
            continue
    return f"FL Studio did not report the project as loaded within {LOAD_S:.0f} s"


# ---- the tool


def show(
    call: Call, template: str | None, only: str | None = None, studio: Studio | None = None
) -> dict[str, Any]:
    """The clips and automation of a project as its file has them. Changes nothing."""
    windows = (studio or STUDIO).windows()
    project = _locate(template, [w[0] for w in windows])
    parsed = _numbered(project, clips.load(project)[1])
    _LISTED[os.path.normcase(project)] = clips.listing(parsed)
    names = {("channel", c.iid): c.name for c in parsed.channels()}
    names |= {("pattern", i): p["name"] for i, p in parsed.patterns().items()}
    rows = [
        [
            r["number"],
            r["track"],
            round(r["start"], 3),
            round(r["length"], 3),
            r["kind"],
            r["item"],
            names.get(("pattern" if r["kind"] == "pattern" else "channel", r["item"]), ""),
            int(r["muted"]),
            None if r["from"] is None else round(r["from"], 3),
        ]
        for r in clips.clips(parsed)
    ]
    automation = clips.automation_clips(parsed)
    if only:
        want = only.lower()
        rows = [r for r in rows if want in (str(r[6]).lower(), str(r[5])) or want in r[6].lower()]
        automation = [a for a in automation if want == str(a["channel"]) or want in _words(a)]
    out: dict[str, Any] = {
        "project": str(project),
        "clips": {
            "cols": ["clip", "track", "beat", "length", "kind", "id", "name", "muted", "from"],
            "rows": rows[:ROWS],
        },
        "next_clip": clips.next_number(parsed),
        "automation": automation,
        "edits": EDITS,
    }
    if len(rows) > ROWS:
        out["more"] = f"{len(rows) - ROWS} more clips: pass pattern=<part of a name>"
    if lanes := parsed.automation():
        out["pattern_automation"] = lanes
    if windows and _shows(windows[0][0], project):
        with contextlib.suppress(FLError):
            if _changed(call):
                out["unsaved"] = "FL has changes that are not in the file yet; an edit saves first"
    return out


def _numbered(
    project: Path, parsed: flp.Flp, ops: list[Any] | None = None, backup: str = ""
) -> flp.Flp:
    """`parsed` with the clip numbers that were given out for this project before, if any were."""
    known = _KEPT.get(backup) or _LISTED.get(os.path.normcase(project))
    if known is not None:
        clips.keep_numbers(parsed, known, ops)
    return parsed


def _words(row: dict[str, Any]) -> str:
    return " ".join([row["name"], *row["targets"]]).lower()


def _plan(text: str) -> list[dict[str, Any]]:
    raw = text.strip()
    if not raw.startswith(("[", "{")):
        try:
            raw = Path(raw).expanduser().read_text(encoding="utf-8")
        except (OSError, ValueError):
            raise ValueError(
                "plan is a JSON list of edits, the path of a .json file with them, or 'restore'"
            ) from None
    try:
        ops = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"plan is not valid JSON: {exc}") from None
    return [ops] if isinstance(ops, dict) else ops


def _backup_named(project: Path, name: str) -> tuple[bytes, str]:
    have = [f for f in backups(project) if f.suffix == ".flp"]
    if not have:
        raise ValueError(f"there is no backup of {project}")
    pick = have[-1] if not name else next((f for f in have if name in (f.name, str(f))), None)
    if pick is None:
        raise ValueError(
            f"no backup of this project is called {name!r}; the last is {have[-1].name}"
        )
    raw = pick.read_bytes()
    flp.Flp.parse(raw)
    return raw, pick.name


def edit(
    call: Call, template: str | None, plan: str, studio: Studio | None = None
) -> dict[str, Any]:
    """Make the edits of `plan` in a project and load it again. `restore` puts a backup back."""
    with _alone():
        return _edit(call, template, plan, studio or STUDIO)


def _edit(call: Call, template: str | None, plan: str, studio: Studio) -> dict[str, Any]:
    word, _, name = plan.strip().partition(":")
    restore = word.strip().lower() == "restore"
    ops = [] if restore else _plan(plan)
    windows = studio.windows()
    project = _locate(template, [w[0] for w in windows])
    live, settled, key = bool(windows), False, os.path.normcase(project)
    # before FL is asked to save
    wanted, came_from = _backup_named(project, name.strip()) if restore else (b"", "")
    if live:
        _open_here(call, project, windows)
        if not restore:
            before = _numbered(project, clips.load(project)[1], ops)
            _LISTED.setdefault(key, clips.listing(before))
            clips.edit(before, ops)  # a plan that cannot work stops here
        call({"o": "tr", "a": "stop"})
        raw = _save(call, project, studio)
        if _changed(call):  # an edit by hand while FL saved
            raw = _save(call, project, studio)
        settled = not _changed(call)
    else:
        raw = project.read_bytes()
    parsed = flp.Flp.parse(raw)
    held = clips.listing(_numbered(project, flp.Flp.parse(raw)))
    report: dict[str, Any]
    if restore:
        new, report = wanted, {"done": ["restored the backup"]}
        parsed = _numbered(project, flp.Flp.parse(new), backup=came_from)
        same = new == raw
    else:
        as_listed = _numbered(project, parsed, ops).dumps()
        report = clips.edit(parsed, ops)
        new = parsed.dumps()
        same = new == as_listed
        clips.untouched(raw, new)
        report["checked"] = clips.untouched(as_listed, new)
        if clips.state(flp.Flp.parse(new)) != clips.state(parsed):
            raise ValueError(
                "the edited project does not read back as it was made: nothing written"
            )
    out: dict[str, Any] = {"project": str(project), **report}
    if same:
        return {**out, "note": "nothing differs from the project as it is"}
    listed = clips.listing(parsed)
    try:
        kept = back_up(project, raw, studio.now())
    except OSError as exc:
        raise ValueError(f"no backup could be written, so nothing was edited: {exc}") from None
    _KEPT[kept.name] = held
    out |= {"backup": str(kept), "undo": f"fl_produce action=edit plan=restore:{kept.name}"}
    if not windows or not windows[0][1]:
        out["undo"] += f" template={project}"
    _put(project, raw, new, studio)
    if live:
        out = _reload(call, project, windows[0][1], raw, new, out, studio, settled)
    else:
        out |= {"loaded": False, "note": "FL Studio is not running: the file is edited"}
    _LISTED[key] = listed
    return out


def _put(project: Path, old: bytes, new: bytes, studio: Studio) -> None:
    """Replace the project, which must still hold `old`, with `new`. All of it or nothing."""
    part = project.with_name(f"{project.stem}.flmcp-{os.getpid()}.part")
    try:
        _write(part, new)
        if project.read_bytes() != old:
            raise ValueError(f"{project.name} was written by somebody else meanwhile: not replaced")
        _swap(part, project, studio)
    except BaseException as exc:
        with contextlib.suppress(OSError):
            part.unlink()
        if isinstance(exc, OSError):
            raise ValueError(f"{project} could not be replaced and is as it was: {exc}") from None
        raise


def _reload(
    call: Call,
    project: Path,
    program: str,
    old: bytes,
    new: bytes,
    out: dict[str, Any],
    studio: Studio,
    settled: bool,
) -> dict[str, Any]:
    kept = f"The backup is {out['backup']}"
    try:
        trouble = _load(call, project, program, studio, settled)
    except (FLError, OSError, ValueError) as exc:  # the file never reached FL
        _put(project, new, old, studio)
        raise ValueError(
            f"FL Studio could not be given the edited project ({exc}). The project on disk is as "
            f"FL saved it, and FL still has it open. {kept}"
        ) from None
    if trouble:
        return {
            **out,
            "loaded": False,
            "note": f"{trouble}: look at its window, a dialog may be waiting. The edited project "
            "is on disk; do not save in FL before it shows the edit, or run the undo",
        }
    out |= {
        "loaded": True,
        "note": "FL's undo history starts again after a load: go back with the undo above",
    }
    want = clips.state(flp.Flp.parse(new))
    try:
        saved = _save(call, project, studio)
    except (FLError, ValueError) as exc:
        return {**out, "verified": False, "why": f"FL loaded it but did not save it again: {exc}"}
    got = clips.state(flp.Flp.parse(saved))
    lost = [part for part in want if want[part] != got[part]]
    if not lost:
        return {**out, "verified": "FL saved the project again with exactly these clips and points"}
    _put(project, saved, old, studio)
    try:
        back = _load(call, project, program, studio)
    except (FLError, OSError, ValueError) as exc:
        back = str(exc)
    raise ValueError(
        f"FL Studio did not keep the edit (different after its own save: {', '.join(lost)}). The "
        "project from before the edit is back on disk"
        + (" and loaded again. " if back is None else f", but {back}: open it by hand. ")
        + kept
    )
