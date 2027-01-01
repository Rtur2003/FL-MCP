"""The earlier versions of a project: FL's own backups and autosaves, the copies FL-MCP made
before its edits, `.bak` files, and the numbered saves beside it. Each is told by what changed
after it, and any of them can be brought back as a new file."""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from fl_mcp import flp, flpdiff, paths, render, roundtrip

SHOWN = 12
_KEPT = re.compile(r" \((autosaved|overwritten) at \d+h\d+\)(?:_\d+)?$")
_NUMBERED = re.compile(r"_(\d+)$")


def _family(project: Path) -> str:
    """The name a project shares with the saves that FL numbers: 'Song' for 'Song_12'."""
    return _NUMBERED.sub("", project.stem).lower()


def find(project: str | Path) -> list[dict[str, Any]]:
    """Every version of a project except the file itself, newest first."""
    file = Path(project).expanduser()
    if not file.is_file():
        raise ValueError(f"no project at '{project}'")
    found: dict[Path, str] = {}
    for folder in dict.fromkeys(
        [*(d for d in render.project_dirs() if d.is_dir()), file.parent, file.parent / "Backup"]
    ):
        for backup in {folder, folder / "Backup"}:
            if not backup.is_dir() or backup.name != "Backup":
                continue
            for f in backup.glob("*.flp"):
                kept = _KEPT.search(f.stem)
                if kept and f.stem[: kept.start()].lower() == file.stem.lower():
                    found[f.resolve()] = kept[1]
    for f in file.parent.iterdir():
        if f.suffix.lower() == ".flp" and f.resolve() != file.resolve():
            if _family(f) == _family(file):
                found[f.resolve()] = "saved"
        elif f.name.lower().startswith(f"{file.name.lower()}.bak"):
            found[f.resolve()] = "bak"
    for f in roundtrip.backups(file.resolve()):
        if f.suffix == ".flp":
            found[f.resolve()] = "before an edit"
    rows = []
    for f, kind in found.items():
        st = f.stat()
        rows.append({"file": f, "kind": kind, "at": st.st_mtime, "size": st.st_size})
    return sorted(rows, key=lambda row: -row["at"])


def _said(change: dict[str, Any]) -> str:
    """A diff in a line: 'tempo 120 to 124; channels: 1 added; mixer: 2 changed (Vox, Drums)'."""
    if change["same"]:
        return "details only" if change.get("other_events") else "nothing"
    said = []
    for name, value in change.items():
        if isinstance(value, dict):
            parts = []
            for how, what in value.items():
                if how == "clips":
                    parts.append(f"clips {what[0]} to {what[1]}")
                elif isinstance(what, list) and what and isinstance(what[0], dict):
                    names = [str(w.get("name") or w.get("i", "")) for w in what]
                    shown = ", ".join(n for n in names[:3] if n)
                    parts.append(f"{len(what)} {how}" + (f" ({shown})" if shown else ""))
                else:
                    parts.append(how.replace("_", " "))
            said.append(f"{name}: {', '.join(parts)}")
        elif isinstance(value, list):
            said.append(f"{name} {value[0]} to {value[1]}")
    return "; ".join(said)


def show(project: str | Path, limit: int = SHOWN) -> dict[str, Any]:
    """The versions, newest first, each with what the project has changed since."""
    file = Path(project).expanduser()
    rows = []
    versions = find(file)
    for k, version in enumerate(versions[:limit], 1):
        try:
            since = _said(flpdiff.diff(version["file"], file))
        except (OSError, ValueError) as exc:
            since = f"cannot be read: {exc}"
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(version["at"]))
        rows.append([k, stamp, version["kind"], since, str(version["file"])])
    out: dict[str, Any] = {"project": str(file), "versions": len(versions)}
    out["cols"] = ["n", "saved", "kind", "changed_since", "file"]
    out["rows"] = rows
    if not rows:
        out["note"] = "no earlier version: FL keeps them when Options > File > Backup is on"
    return out


def pick(project: str | Path, which: str) -> Path:
    """A version by its number in the list."""
    versions = find(project)
    if not which.isdecimal() or not 1 <= int(which) <= len(versions):
        raise ValueError(f"no version {which}: there are {len(versions)}, 1 is the newest")
    return versions[int(which) - 1]["file"]


def restore(project: str | Path, which: str) -> dict[str, Any]:
    """Copy a version beside the project under a name of its own. No file is replaced."""
    file, version = Path(project).expanduser(), pick(project, which)
    flp.Flp.open(version)  # it has to be a project that can be read; the present one need not
    stamp = time.strftime("%Y-%m-%d %Hh%M", time.localtime(version.stat().st_mtime))
    made = paths.unused(file.with_name(f"{file.stem} (from {stamp}).flp"))
    part = made.with_name(made.name + ".part")
    try:  # a copy that fails (a full disk) must not leave a half file that looks like a version
        shutil.copy2(version, part)
        os.replace(part, made)
    finally:
        part.unlink(missing_ok=True)
    return {"restored": str(made), "from": str(version), "next": "open it in FL: File > Open"}
