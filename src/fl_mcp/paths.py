import errno
import filecmp
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")
_SCRATCH = "fl-mcp-scratch-"


def patiently(action: Callable[[], T], wait: float = 1.0) -> T:
    """Run a file operation, again while Windows refuses it because another program (a second
    server, the Studio, a virus scanner) has the file open at that moment."""
    deadline = time.monotonic() + wait
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def context_dir() -> Path:
    """Folder for global, per-project, and sparse producer memory files."""
    return data_dir() / "context"


def memory_dir() -> Path:
    """Folder for sparse producer memories (<name>.md)."""
    return data_dir() / "memory"


def data_dir() -> Path:
    """Folder for plans, exports, the library index and desktop state."""
    return Path(os.environ.get("FL_MCP_DIR") or Path.home() / ".fl-mcp").expanduser().resolve()


def scratch(folder: Path | None = None) -> tempfile.TemporaryDirectory[str]:
    """A working folder in `folder` or among the computer's own. It goes away with its `with`
    block; one that a crash left behind goes when the next is made, a day later."""
    root = folder or Path(tempfile.gettempdir())
    for old in root.glob(f"{_SCRATCH}*"):
        try:
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            continue
    return tempfile.TemporaryDirectory(prefix=_SCRATCH, dir=root, ignore_cleanup_errors=True)


def allowed_dirs() -> list[Path] | None:
    """The folders that files may be read from and written to: FL_MCP_ALLOWED_DIRS, FL-MCP's own
    and FL Studio's. None while FL_MCP_ALLOWED_DIRS is not set: any folder."""
    named = os.environ.get("FL_MCP_ALLOWED_DIRS", "").strip()
    if not named:
        return None
    more = [
        os.environ.get(k, "") for k in ("FL_MCP_SAMPLES", "FL_MCP_PROJECTS", "FL_MCP_TEMPLATES")
    ]
    given = [p for text in (named, *more) for p in text.split(os.pathsep) if p.strip()]
    installs = [d for d in fl_install_dirs() if not _too_broad(d)]
    own = [data_dir(), models_dir(), assets_dir(), fl_user_dir(), *installs]
    return [Path(os.path.realpath(Path(p).expanduser())) for p in (*given, *own)]


_DEVICES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"{n}{i}" for n in ("COM", "LPT") for i in range(1, 10))}
)


def device_name(path: str | Path) -> bool:
    """True for a Windows device name, also with an extension or a stream: CON, nul.txt, COM1.wav.
    Reading one waits on the console or a port, so it is never a file. Elsewhere it is one."""
    return os.name == "nt" and any(
        re.split(r"[.:]", part, maxsplit=1)[0].rstrip(" ").upper() in _DEVICES
        for part in Path(path).parts
    )


def _too_broad(folder: Path) -> bool:
    """A folder that holds the user's home, such as a drive root or the Users folder: allowing it
    would allow everything in it."""
    home = Path(os.path.realpath(Path.home()))
    return home.is_relative_to(os.path.realpath(folder))


def allowed(path: str | Path) -> Path:
    """`path`, when FL_MCP_ALLOWED_DIRS lets this server use it. A link counts as its target."""
    file = Path(path).expanduser()
    if device_name(file):
        raise ValueError(f"{file} is a Windows device name, not a file")
    folders = allowed_dirs()
    if folders is not None:
        real = Path(os.path.realpath(file))
        if not any(real.is_relative_to(folder) for folder in folders):
            raise ValueError(
                f"{file} is in none of the folders this server may use. Its owner sets them with "
                "FL_MCP_ALLOWED_DIRS"
            )
    return file


def fl_folder(path: str) -> bool:
    """Whether a path starts at one of FL's own folders (`%FLStudioFactoryData%/...`), which only
    FL knows, and stays in it."""
    return bool(re.match(r"%\w+%[\\/]", path)) and ".." not in re.split(r"[\\/]", path)


def unused(path: Path, *also: str) -> Path:
    """`path`, or `path` with a number when a file of that name is already there. `also` are
    suffixes of files that get the same name and must not be there either."""
    found, k = path, 1
    while found.exists() or any(found.with_suffix(suffix).exists() for suffix in also):
        k += 1
        found = path.with_name(f"{path.stem}-{k}{path.suffix}")
    return found


def back_up(target: Path) -> Path:
    """Copy a file beside itself without replacing an earlier copy: .bak, .bak2, .bak3."""
    for n in range(1, 1000):
        bak = Path(f"{target}.bak{n if n > 1 else ''}")
        if not bak.exists():
            shutil.copy2(target, bak)
            return bak
        if filecmp.cmp(bak, target, shallow=False):
            return bak
    raise ValueError(f"too many backups beside {target}")


def read_whole(path: str | Path) -> bytes:
    """A file the user named. A ValueError says in words why it cannot be read."""
    try:
        file = Path(path).expanduser()
        if device_name(file):
            raise ValueError(f"{path} is a Windows device name, not a file")
        if file.is_dir():
            raise ValueError(f"{file} is a folder, not a file")
        return file.read_bytes()
    except FileNotFoundError:
        raise ValueError(f"no such file: {path}") from None
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc.strerror or exc}") from None


def read_json(path: str | Path) -> Any:
    raw = read_whole(path)
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise ValueError(f"{Path(path).name} is not a JSON text file") from None
    except ValueError as exc:
        raise ValueError(f"{Path(path).name} is not valid JSON: {exc}") from None


def write_whole(target: Path, text: str) -> None:
    """Replace a text file in one step, so that a crash or a full disk leaves the old one. A link
    stays a link, and the file keeps its line ends and its rights."""
    real = Path(os.path.realpath(target))
    if device_name(real):
        raise ValueError(f"{target} is a Windows device name, not a file")
    real.parent.mkdir(parents=True, exist_ok=True)
    newline = None
    if real.exists():
        newline = "\r\n" if b"\r\n" in real.read_bytes() else "\n"
    part = real.with_name(f"{real.name}.part-{os.getpid()}-{threading.get_ident()}")
    try:
        part.write_text(text, encoding="utf-8", newline=newline)
        if real.exists():
            shutil.copymode(real, part)
        patiently(lambda: os.replace(part, real))
    finally:
        part.unlink(missing_ok=True)


def replace_whole(part: Path, target: Path) -> None:
    """Put the finished file `part` in the place of `target`. While another program holds the
    target open, Windows lets nobody replace it, but often write into it. One that is mapped into
    memory gives EINVAL then."""
    try:
        patiently(lambda: os.replace(part, target))
    except PermissionError:
        try:
            shutil.copyfile(part, target)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM, errno.EINVAL):
                raise
            raise ValueError(
                f"{target} is open in another program, so it was left as it is: close it there "
                "and run this again"
            ) from None
        finally:
            part.unlink(missing_ok=True)


def logs_dir() -> Path:
    """Folder for persistent daemon logs."""
    return data_dir() / "logs"


def cache_dir() -> Path:
    """Folder for cached indexes and scratch state."""
    return data_dir() / "cache"


def models_dir() -> Path:
    """Folder for offline ONNX / AI models (Basic Pitch, Silero VAD, etc.)."""
    env = os.environ.get("FL_MCP_MODELS_DIR")
    return Path(env).expanduser().resolve() if env else data_dir() / "models"


def assets_dir() -> Path:
    """Folder for downloadable audio assets (soundfonts, samples, irs, midi)."""
    env = os.environ.get("FL_MCP_ASSETS_DIR")
    return Path(env).expanduser().resolve() if env else data_dir() / "assets"


def notes_dir(fl_dir: str | Path | None = None) -> Path:
    """Folder where the server and the piano roll script exchange inbox.json and state.json.

    FL Studio 2025 sandboxes piano roll scripts to 'Settings/Piano roll scripts', so when
    FL_MCP_DIR is not explicitly set we store the exchange files there if that folder exists."""
    if os.environ.get("FL_MCP_DIR"):
        return data_dir()
    root = Path(fl_dir).expanduser() if fl_dir else fl_user_dir()
    scripts = root / "Settings" / "Piano roll scripts"
    return scripts.resolve() if scripts.is_dir() else data_dir()


def _win_real_profile() -> Path | None:
    """Real Windows user profile folder (CSIDL_PROFILE), independent of env overrides."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 40, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return None


def _is_isolated_home(home: Path) -> bool:
    """Return True when HOME/USERPROFILE was overridden for sandboxed isolation."""
    if sys.platform == "win32":
        real_profile = _win_real_profile()
        if real_profile is not None:
            try:
                if home.expanduser().resolve() != real_profile.resolve():
                    return True
            except OSError:
                return True
    if "HOME" in os.environ and sys.platform == "win32":
        try:
            if Path(os.environ["HOME"]).expanduser().resolve() != Path.home().resolve():
                return True
        except OSError:
            return True
    if sys.platform == "win32" and "LOCALAPPDATA" in os.environ:
        try:
            local_app = Path(os.environ["LOCALAPPDATA"]).expanduser().resolve()
            if not local_app.is_relative_to(home.resolve()):
                return True
        except OSError:
            return True
    return False


def fl_version_sort_key(name: str) -> tuple[int, str]:
    """Sort 'FL Studio 26' > 'FL Studio 25' > 'FL Studio 2024' > 'FL Studio 9' by release.

    FL named its releases by number (20, 21), then by year (2024), and from FL 26 on the
    registry key is 'FL Studio 26' beside the folder 'FL Studio 2026'. A number under 100 is
    that year of this century, so it sorts with the year names."""
    match = re.search(r"(\d+)", name)
    number = int(match.group(1)) if match else 0
    if 0 < number < 100:
        number += 2000
    return (number, name)


def fl_registry_version_keys() -> list[str]:
    """Installed HKCU\\Software\\Image-Line\\FL Studio <N> registry key names, newest first."""
    if sys.platform != "win32":
        return []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line") as root:
            sub_count = winreg.QueryInfoKey(root)[0]
            fl_keys = [
                winreg.EnumKey(root, idx)
                for idx in range(sub_count)
                if winreg.EnumKey(root, idx).startswith("FL Studio")
            ]
            return sorted(fl_keys, key=fl_version_sort_key, reverse=True)
    except OSError:
        return []


def _win_user_data_candidates() -> tuple[list[Path], Path | None]:
    """Query Image-Line Registry settings and Windows Shell Documents folder."""
    candidates: list[Path] = []
    shell_docs: Path | None = None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line") as root:
            for key_name in fl_registry_version_keys():
                try:
                    with winreg.OpenKey(root, rf"{key_name}\General") as gen:
                        val, _ = winreg.QueryValueEx(gen, "User data folder")
                        if isinstance(val, str) and val.strip():
                            p = Path(val.strip()).expanduser()
                            candidates.append(p)
                except OSError:
                    continue
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Image-Line\Shared\Paths") as key:
                    val, _ = winreg.QueryValueEx(key, "Shared data")
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip()).expanduser()
                        candidates.append(p / "FL Studio")
            except OSError:
                continue
    except OSError:
        pass
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            shell_docs = Path(buf.value)
            candidates.append(shell_docs / "Image-Line" / "FL Studio")
    except Exception:
        pass
    return candidates, shell_docs


def fl_user_dir() -> Path:
    """FL Studio user data folder (contains Settings/).

    Supports FL_MCP_FL_USER_DIR, Windows Image-Line Registry overrides, redirected
    Documents (OneDrive / custom drive), macOS Application Support, and Linux Wine."""
    env_user = os.environ.get("FL_MCP_FL_USER_DIR", "").strip()
    if env_user:
        return Path(env_user).expanduser().resolve()
    if sys.platform.startswith("linux"):
        from fl_mcp import wine

        base = wine.prefix()
        found = wine.user_dirs(base) if base else []
        if found:
            return next((p for p in found if (p / "Settings").is_dir()), found[0])
    home = Path(os.environ["HOME"]).expanduser() if "HOME" in os.environ else Path.home()
    default = home / "Documents" / "Image-Line" / "FL Studio"
    if (default / "Settings").is_dir() or default.is_dir() or _is_isolated_home(home):
        return default
    candidates: list[Path] = []
    shell_docs: Path | None = None
    if sys.platform == "win32":
        reg_cands, shell_docs = _win_user_data_candidates()
        candidates.extend(reg_cands)
    candidates.append(home / "OneDrive" / "Documents" / "Image-Line" / "FL Studio")
    if sys.platform == "darwin":
        candidates.append(home / "Library" / "Application Support" / "Image-Line" / "FL Studio")
    for cand in candidates:
        if (cand / "Settings").is_dir():
            return cand
    for cand in candidates:
        if cand.is_dir():
            return cand
    if shell_docs is not None and shell_docs.is_dir():
        return shell_docs / "Image-Line" / "FL Studio"
    return default


def diagnostics() -> dict[str, object]:
    """Return resolved universal paths and active non-secret FL_MCP_* environment overrides."""
    env_keys = (
        "FL_MCP_DIR",
        "FL_MCP_FL_DIR",
        "FL_MCP_FL_USER_DIR",
        "FL_MCP_WINEPREFIX",
        "FL_MCP_WINE",
        "FL_MCP_PORT",
        "FL_MCP_SAMPLES",
        "FL_MCP_TEMPLATES",
        "FL_MCP_PROJECTS",
        "FL_MCP_DESKTOP",
        "FL_MCP_ALLOWED_DIRS",
        "FL_MCP_MIC",
    )
    user_dir = fl_user_dir()
    installs = fl_install_dirs()
    return {
        "platform": sys.platform,
        "data_dir": str(data_dir()),
        "models_dir": str(models_dir()),
        "assets_dir": str(assets_dir()),
        "logs_dir": str(logs_dir()),
        "notes_dir": str(notes_dir(user_dir)),
        "fl_user_dir": str(user_dir),
        "fl_user_dir_exists": user_dir.is_dir(),
        "fl_settings_exists": (user_dir / "Settings").is_dir(),
        "fl_install_dirs": [str(p) for p in installs[:8]],
        "env": {k: v for k in env_keys if (v := os.environ.get(k))},
    }


def _win_registry_install_dirs() -> list[Path]:
    """Read FL Studio install folders from Image-Line's Windows Registry keys."""
    out: list[Path] = []
    if sys.platform != "win32":
        return out
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Image-Line\Shared\Paths") as key:
                    for name in ("FL Studio", "Install path"):
                        try:
                            val, _ = winreg.QueryValueEx(key, name)
                            if val:
                                p = Path(str(val))
                                folder = p.parent if p.suffix.lower() == ".exe" else p
                                if folder.is_dir() and folder not in out:
                                    out.append(folder)
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:
        pass
    return out


def fl_install_dirs() -> list[Path]:
    """FL Studio installations on this computer (FL_MCP_FL_DIR overrides the search)."""
    env = os.environ.get("FL_MCP_FL_DIR")
    if env is not None:
        return [Path(p).expanduser() for p in env.split(os.pathsep) if p]
    found: list[Path] = []
    if sys.platform == "win32":
        found += _win_registry_install_dirs()
        for var, default in (
            ("ProgramFiles", r"C:\Program Files"),
            ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ):
            base = Path(os.environ.get(var, default)) / "Image-Line"
            if base.is_dir():
                for p in sorted(base.glob("FL Studio*"), reverse=True):
                    if p not in found:
                        found.append(p)
        found.sort(key=lambda d: not ((d / "FL64.exe").is_file() or (d / "FL.exe").is_file()))
    elif sys.platform == "darwin":
        apps = Path("/Applications").glob("FL Studio*.app")
        found += sorted(apps, key=lambda p: fl_version_sort_key(p.name), reverse=True)
    elif sys.platform.startswith("linux"):
        from fl_mcp import wine

        base = wine.prefix()
        found += wine.installs(base) if base else []
    return found
