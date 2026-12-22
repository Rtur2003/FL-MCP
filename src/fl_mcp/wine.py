"""FL Studio under Wine on Linux: its prefix, its names for files, and how it is started.

The server is a Linux program and FL Studio a Windows one, so a file has two names:
`/home/me/song.flp` here and `Z:\\home\\me\\song.flp` in FL Studio. `for_fl` gives FL's name for a
file, `from_fl` the other way round. On Windows and macOS, and without a prefix, both return
what they were given."""

import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from fl_mcp import paths

EXES = ("fl64.exe", "fl.exe", "fl64 (scaled).exe")
PROC = Path("/proc")
_DRIVE = re.compile(r"(?:\\\\\?\\)?([A-Za-z]):[\\/]*(.*)", re.DOTALL)
_UNIX = re.compile(r"\\\\[?.]\\unix(\\.*)", re.DOTALL)
_QUOTED = r'"((?:[^"\\]|\\.)*)"'
_VALUE = re.compile(rf"{_QUOTED}=(?:str\(\w+\):)?(?:{_QUOTED}|dword:([0-9a-f]+))")
_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{1,4}|[0-7]{1,3}|.)")
_CONTROL = {"n": "\n", "r": "\r", "t": "\t"}


# the package that brings a program, by package manager
_PACKAGES = {
    "apt-get": {
        "xdotool": "xdotool", "xprop": "x11-utils", "import": "imagemagick",
        "xprintidle": "xprintidle", "tesseract": "tesseract-ocr", "xvfb-run": "xvfb xauth",
    },
    "dnf": {
        "xdotool": "xdotool", "xprop": "xprop", "import": "ImageMagick",
        "tesseract": "tesseract", "xvfb-run": "xorg-x11-server-Xvfb",
    },
    "pacman": {
        "xdotool": "xdotool", "xprop": "xorg-xprop", "import": "imagemagick",
        "xprintidle": "xprintidle", "tesseract": "tesseract tesseract-data-eng",
        "xvfb-run": "xorg-server-xvfb",
    },
}  # fmt: skip
_INSTALL = {
    "apt-get": "sudo apt-get install",
    "dnf": "sudo dnf install",
    "pacman": "sudo pacman -S",
}


class WineError(ValueError):
    pass


def install_hint(*programs: str) -> str:
    """How to get programs that are missing, with this system's package manager."""
    for manager, packages in _PACKAGES.items():
        if shutil.which(manager):
            names = [packages[p] for p in programs if p in packages]
            if len(names) == len(programs):
                return f"{_INSTALL[manager]} {' '.join(names)}"
    return f"install {', '.join(programs)}"


def active() -> bool:
    return sys.platform.startswith("linux")


def _home() -> Path:
    return Path(os.environ["HOME"]) if os.environ.get("HOME") else Path.home()


def _folder(variable: str, default: str) -> Path:
    value = os.environ.get(variable, "")
    return Path(value) if value else _home() / default


# ---- prefixes


def _lutris() -> dict[Path, str]:
    """The prefix of every Wine game Lutris knows, and the Wine version it runs with."""
    out = {}
    for base in (_folder("XDG_CONFIG_HOME", ".config"), _folder("XDG_DATA_HOME", ".local/share")):
        for file in sorted((base / "lutris" / "games").glob("*.yml")):
            try:
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            where = re.search(r"^\s+prefix:\s*(.+?)\s*$", text, re.MULTILINE)
            version = re.search(r"^\s+version:\s*(.+?)\s*$", text, re.MULTILINE)
            if where:
                folder = Path(where[1].strip("'\"")).expanduser()
                out[folder] = version[1].strip("'\"") if version else ""
    return out


def _inside(path: str) -> Path | None:
    """The prefix a path lies in: the folder above `drive_c`."""
    here = Path(path).expanduser()
    return next((p.parent for p in (here, *here.parents) if p.name == "drive_c"), None)


def prefixes() -> list[Path]:
    """Every Wine prefix found, the likeliest first. FL_MCP_WINEPREFIX allows no other."""
    own = os.environ.get("FL_MCP_WINEPREFIX", "").strip()
    if own:
        found = [Path(own).expanduser()]
    else:
        named = [os.environ.get(v, "") for v in ("FL_MCP_FL_USER_DIR", "FL_MCP_FL_DIR")]
        found = [p for value in named if value and (p := _inside(value))]
        if os.environ.get("WINEPREFIX"):
            found.append(Path(os.environ["WINEPREFIX"]).expanduser())
        found.append(_home() / ".wine")
        found += _lutris()
        for base in (
            _folder("XDG_DATA_HOME", ".local/share") / "bottles" / "bottles",
            _home() / ".var/app/com.usebottles.bottles/data/bottles/bottles",
            _home() / "Games",
        ):
            found += sorted(base.glob("*"))
    return [p for p in dict.fromkeys(found) if (p / "drive_c").is_dir()]


def prefix() -> Path | None:
    """The prefix with FL Studio in it. With more than one, the one FL Studio runs in now."""
    every = prefixes()
    with_fl = [p for p in every if installs(p) or user_dirs(p)]
    if len(with_fl) > 1:
        busy = {p["prefix"].resolve() for p in running()}
        with_fl = [p for p in with_fl if p.resolve() in busy] or with_fl
    return next(iter(with_fl or every), None)


# ---- the registry, which Wine keeps as text


def _plain(text: str) -> str:
    def one(m: re.Match[str]) -> str:
        code = m[1]
        if code[0] == "x" and len(code) > 1:
            return chr(int(code[1:], 16))
        if code[0] in "01234567":
            return chr(int(code, 8))
        return _CONTROL.get(code, code)

    return _ESCAPE.sub(one, text)


@lru_cache(maxsize=8)
def _registry(file: Path, _stamp: tuple[int, int]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    values: dict[str, str] | None = None
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("["):
            key = _plain(line[1 : line.rfind("]")])
            values = out.setdefault(key, {}) if "\\image-line" in key.lower() else None
        elif values is not None and (m := _VALUE.match(line)):
            values[_plain(m[1])] = str(int(m[3], 16)) if m[3] else _plain(m[2] or "")
    return out


def registry(base: Path) -> dict[str, dict[str, str]]:
    """Image-Line's keys and their values. Wine writes them to disk about every half minute."""
    out: dict[str, dict[str, str]] = {}
    for name in ("system.reg", "user.reg"):
        try:
            state = (base / name).stat()
            found = _registry(base / name, (state.st_mtime_ns, state.st_size))
        except OSError:
            continue
        for key, values in found.items():
            out[key] = {**out.get(key, {}), **values}
    return out


def fl_keys(base: Path) -> list[str]:
    """The FL Studio versions that have settings in this prefix, newest first."""
    found = {
        m[1]
        for key in registry(base)
        if (m := re.match(r"Software\\Image-Line\\(FL Studio \d+)(?:\\|$)", key, re.IGNORECASE))
    }
    return sorted(found, key=paths.fl_version_sort_key, reverse=True)


# ---- FL Studio's folders


def user_dirs(base: Path) -> list[Path]:
    """FL Studio's user data folders in a prefix: the one its settings name, then the usual."""
    known = registry(base)
    named = [
        known.get(rf"Software\Image-Line\{key}\General", {}).get("User data folder", "")
        for key in fl_keys(base)
    ]
    found = [from_fl(folder, base) for folder in named if folder]
    for user in sorted((base / "drive_c" / "users").glob("*")):
        if user.name.lower() != "public":
            for documents in ("Documents", "My Documents"):
                found.append(user / documents / "Image-Line" / "FL Studio")
    return [p for p in dict.fromkeys(found) if p.is_dir()]


def installs(base: Path) -> list[Path]:
    """The folders with FL Studio's program, newest version first."""
    shared = registry(base).get(r"Software\Image-Line\Shared\Paths", {}).get("FL Studio", "")
    found = []
    for programs in ("Program Files", "Program Files (x86)"):
        folders = (base / "drive_c" / programs / "Image-Line").glob("FL Studio*")
        found += sorted(folders, key=lambda p: paths.fl_version_sort_key(p.name), reverse=True)
    if shared:
        found.append(from_fl(shared, base).parent)
    names = ("FL64.exe", "FL.exe")
    return [p for p in dict.fromkeys(found) if any((p / name).is_file() for name in names)]


# ---- paths


def drives(base: Path) -> dict[str, Path]:
    """Drive letters and their folders, as the links in `dosdevices` give them."""
    links = base / "dosdevices"
    out = {"c": base / "drive_c"}
    try:
        for name in os.listdir(links):
            if re.fullmatch(r"[A-Za-z]:", name):
                out[name[0].lower()] = Path(os.path.realpath(f"{links}/{name}"))
    except OSError:
        out["z"] = Path("/")  # what Wine sets up in a new prefix
    return out


def _winepath(flag: str, name: str, base: Path) -> str:
    """Ask Wine itself; "" when it cannot tell. It starts Wine, so the links come first."""
    try:
        done = subprocess.run(
            [program(base), "winepath.exe", flag, name],
            capture_output=True,
            timeout=30,
            env=environment(base),
            check=False,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""


def for_fl(path: str | Path, base: Path | None = None) -> str:
    """The name FL Studio knows a file by. Relative names and FL's own %folders% stay."""
    text = str(path)
    if not active() or not Path(text).is_absolute():
        return text
    base = base or prefix()
    if base is None:
        return text
    letters = drives(base)
    roots = [("c", base / "drive_c"), *letters.items()]
    for here in dict.fromkeys((Path(text), Path(text).resolve())):
        inside = [(letter, root) for letter, root in roots if here.is_relative_to(root)]
        if inside:
            letter, root = max(inside, key=lambda hit: len(hit[1].parts))
            return f"{letter.upper()}:\\" + "\\".join(here.relative_to(root).parts)
    if asked := _winepath("-w", text, base):
        return asked
    raise WineError(
        f"FL Studio cannot see {text}: no drive of the Wine prefix {base} leads there. Put the "
        "file under its drive_c, or add a drive in winecfg"
    )


def _find(root: Path, parts: list[str]) -> Path:
    """A file below `root` by a name in any case, as Windows takes it."""
    here = root
    for k, part in enumerate(parts):
        if not (here / part).exists():
            try:
                same = next((n for n in os.listdir(here) if n.lower() == part.lower()), None)
            except OSError:
                same = None
            if same is None:
                return here.joinpath(*parts[k:])
            part = same
        here = here / part
    return here


def from_fl(name: str | Path, base: Path | None = None) -> Path:
    """The file behind a name FL Studio uses."""
    text = str(name)
    if not active():
        return Path(text)
    if m := _UNIX.fullmatch(text):
        return Path(m[1].replace("\\", "/"))
    m = _DRIVE.fullmatch(text)
    base = base or prefix()
    if m is None or base is None:
        return Path(text)
    root = drives(base).get(m[1].lower())
    if root is None:
        return Path(_winepath("-u", text, base) or text)
    return _find(root, [part for part in re.split(r"[\\/]+", m[2]) if part])


# ---- programs


def running() -> list[dict[str, Any]]:
    """Every FL Studio process: {pid, name, prefix}."""
    out = []
    short = {name[:15] for name in EXES}  # the kernel keeps 15 characters
    try:
        entries = [e for e in PROC.iterdir() if e.name.isdigit()]
    except OSError:
        return []
    for entry in entries:
        try:
            command = (entry / "cmdline").read_bytes().split(b"\0")[0].decode("utf-8", "replace")
            comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        name = re.split(r"[\\/]", command)[-1]
        if not command or not (name.lower() in EXES or comm.lower() in short):
            continue  # a process that has ended and is still listed has no command line
        try:
            raw = (entry / "environ").read_bytes().split(b"\0")
            env = dict(v.decode("utf-8", "replace").split("=", 1) for v in raw if b"=" in v)
        except OSError:
            env = {}
        home = Path(env.get("HOME") or _home())
        where = Path(env["WINEPREFIX"]) if env.get("WINEPREFIX") else home / ".wine"
        out.append({"pid": int(entry.name), "name": name, "prefix": where})
    return out


def program(base: Path) -> str:
    """The `wine` a prefix belongs to. Another version would convert the prefix to its own."""
    own = os.environ.get("FL_MCP_WINE") or os.environ.get("WINELOADER")
    if own:
        found = shutil.which(os.path.expanduser(own))
        if found is None:
            raise WineError(f"FL_MCP_WINE names no program: {own}")
        return found
    kind, version, folders = "", "", []
    if (base / "bottle.yml").is_file():
        text = (base / "bottle.yml").read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^Runner:\s*(.+?)\s*$", text, re.MULTILINE)
        kind, version = "Bottles", m[1].strip("'\"") if m else ""
        folders = [base.parent.parent / "runners" / version]
    elif base in (games := _lutris()):
        kind, version = "Lutris", games[base]
        folders = [_folder("XDG_DATA_HOME", ".local/share") / "lutris/runners/wine" / version]
    if kind and not version.startswith("sys"):
        for folder in folders:
            for inner in ("bin/wine", "files/bin/wine"):
                if version and (folder / inner).is_file():
                    return str(folder / inner)
        raise WineError(
            f"{kind} runs this prefix with '{version or 'an unknown Wine'}', which was not found: "
            "set FL_MCP_WINE to that version's `wine` program"
        )
    found = shutil.which("wine") or shutil.which("wine64")
    if found is None:
        raise WineError("Wine was not found: install it, or set FL_MCP_WINE to its `wine` program")
    return found


def environment(base: Path) -> dict[str, str]:
    return {"WINEDEBUG": "-all", **os.environ, "WINEPREFIX": str(base)}


def command(exe: Path, *args: str, hidden: bool = False) -> tuple[list[str], dict[str, str]]:
    """(command line, environment) that starts a Windows program in the prefix it lies in.
    `hidden` puts it on a screen of its own that nobody sees, with xvfb-run."""
    base = _inside(str(exe)) or prefix()
    if base is None:
        raise WineError("no Wine prefix was found: set FL_MCP_WINEPREFIX to its folder")
    argv, env = [program(base), for_fl(exe, base), *args], environment(base)
    if hidden:
        screen = shutil.which("xvfb-run")
        if screen:
            env.pop("WAYLAND_DISPLAY", None)
            return [screen, "-a", *argv], env
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        raise WineError(f"there is no screen for FL Studio: {install_hint('xvfb-run')}")
    return argv, env


def status() -> dict[str, Any]:
    """What was found, for the doctor."""
    base = prefix()
    if base is None:
        own = os.environ.get("FL_MCP_WINEPREFIX", "").strip()
        return {
            "prefix": None,
            "problem": f"FL_MCP_WINEPREFIX has no drive_c: {own}"
            if own
            else "no Wine prefix was found: set FL_MCP_WINEPREFIX to its folder",
        }
    out: dict[str, Any] = {"prefix": str(base), "fl_running": bool(running())}
    try:
        out["wine"] = program(base)
    except WineError as exc:
        out["problem"] = str(exc)
    return out
