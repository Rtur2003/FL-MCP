"""Render a project to audio with FL Studio's own command line (FL64.exe /R /E<format>), on
Windows or through Wine.

FL is started with the project, renders it to a file next to it, and the file is waited for. If
FL is already running it may hand the project to that instance; the answer then comes later or
not at all, which is reported rather than hidden."""

import contextlib
import ctypes
import glob
import itertools
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from ctypes import wintypes
from pathlib import Path
from typing import Any

from fl_mcp import locks, paths, wine

FORMATS = ("wav", "mp3", "ogg", "flac")
EXPORT_FORMATS = (*FORMATS, "mid", "zip")
_RENDER_DIR_LOCK = threading.Lock()
_RENDER_PREFS_LOCK = threading.Lock()
_RENDER_SEQ = itertools.count(1)
_DESK_SEQ = itertools.count(1)
_TAIL_MODES = {"leave": 0, "remainder": 0, "wrap": 1, "cut": 2}
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0
_SW_SHOWNORMAL = 1
_CREATE_NO_WINDOW = 0x08000000
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_DESKTOP_ALL = 0x000F01FF
_WAIT_OBJECT_0 = 0x00000000
_KILL_ON_JOB_CLOSE = 0x00002000
_EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
_WM_CLOSE = 0x0010
_FL_MAIN = "TFruityLoopsMainForm"
# FL's own message box, its list of missing files and plugins, and the box that Windows draws. No
# pattern: the progress of a render is such a window too (TWAVRenderForm), and closing it stops it
_DIALOGS = ("TMsgForm", "TMissingPluginsForm", "#32770")
_MISSING = "Problems loading the project"  # the title of TMissingPluginsForm
_DIALOG_TRIES = 8  # a dialog that is still there after this many looks does not close
_FL_CRASHED = 0x0EEDFADE  # an unhandled Delphi exception: copies that start together can die of it
_STARTS = 3
_STILL_LOOKS = 30  # FL exits when its file is whole; if it stays open, the file must rest this long
_SILENT = 10 ** (-70 / 20)
_GAP_S = 4  # a silence this long inside a song is no pause any more


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_ubyte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class _JOB_LIMITS(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _ends_with_us(hproc: int) -> int:
    """Put a process into a job that ends it when this program ends, however that happens.

    Returns the job's handle, 0 when Windows does not allow it."""
    try:
        k32 = ctypes.WinDLL("kernel32")
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return 0
        limits = _JOB_LIMITS(LimitFlags=_KILL_ON_JOB_CLOSE)
        if k32.SetInformationJobObject(
            job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
        ) and k32.AssignProcessToJobObject(job, hproc):
            return int(job)
        k32.CloseHandle(job)
    except Exception:
        pass
    return 0


class _DesktopProcess:
    """Handle to a Windows process running inside a private hidden desktop."""

    def __init__(
        self, hproc: int, hthread: int, hdesk: int, desktop_name: str, job: int = 0
    ) -> None:
        self.hproc = hproc
        self.job = job
        self.hthread = hthread
        self.hdesk = hdesk
        self.desktop_name = desktop_name
        self.returncode: int | None = None
        self._closed = False

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        k32 = ctypes.windll.kernel32
        if k32.WaitForSingleObject(self.hproc, 0) == _WAIT_OBJECT_0:
            code = wintypes.DWORD(0)
            if k32.GetExitCodeProcess(self.hproc, ctypes.byref(code)):
                self.returncode = int(code.value)
            else:
                self.returncode = 0
            self.close()
        return self.returncode

    def windows(self) -> list[tuple[int, str, str, bool]]:
        """(handle, class, title, enabled) of every visible window on the private desktop."""
        if self._closed or not self.hdesk:
            return []
        u32 = ctypes.windll.user32
        out: list[tuple[int, str, str, bool]] = []

        def look(hwnd: int, _: int) -> bool:
            handle = wintypes.HWND(hwnd)
            if u32.IsWindowVisible(handle):
                name = ctypes.create_unicode_buffer(128)
                title = ctypes.create_unicode_buffer(256)
                u32.GetClassNameW(handle, name, 128)
                u32.GetWindowTextW(handle, title, 256)
                out.append((hwnd, name.value, title.value, bool(u32.IsWindowEnabled(handle))))
            return True

        kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u32.EnumDesktopWindows(wintypes.HANDLE(self.hdesk), kind(look), wintypes.LPARAM(0))
        return out

    def close_dialogs(self) -> list[tuple[int, str]]:
        """Close the message boxes FL waits on, where nobody can see them; (handle, title) each.

        FL's main window is disabled while one is open. A dialog window that shows while it is
        enabled belongs to a plugin and is left alone. Closing answers "cancel"."""
        found = self.windows()
        if any(name == _FL_MAIN and enabled for _, name, _, enabled in found):
            return []
        closed = []
        for hwnd, name, title, enabled in found:
            if name in _DIALOGS and enabled:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), _WM_CLOSE, 0, 0)
                closed.append((hwnd, title or name))
        return closed

    def terminate(self) -> None:
        if not self._closed and self.returncode is None:
            try:
                ctypes.windll.kernel32.TerminateProcess(self.hproc, 1)
            except Exception:
                pass
        self.close()

    def close(self, *, wait_ms: int = 2000) -> None:
        if self._closed:
            return
        self._closed = True
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        if self.hproc and self.returncode is None and wait_ms > 0:
            try:
                k32.WaitForSingleObject(self.hproc, int(wait_ms))
            except Exception:
                pass
        for h in (self.hthread, self.hproc, self.job):
            if h:
                try:
                    k32.CloseHandle(h)
                except Exception:
                    pass
        if self.hdesk:
            try:
                u32.CloseDesktop(self.hdesk)
            except Exception:
                pass


class _WineProcess:
    """FL Studio under Wine with the processes started for it, such as its own screen."""

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self.hidden = Path(argv[0]).name == "xvfb-run"
        self.proc = subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pid = self.proc.pid

    def poll(self) -> int | None:
        return self.proc.poll()

    def terminate(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(OSError):  # they are gone
                os.killpg(self.pid, sig)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(5)


def _hidden_startupinfo(desktop: str | None = None) -> _STARTUPINFOW:
    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(_STARTUPINFOW)
    si.dwFlags = _STARTF_USESHOWWINDOW
    si.wShowWindow = _SW_HIDE
    if desktop:
        si.lpDesktop = desktop
    return si


def hidden_popen(cmd: str, *, isolated_desktop: bool = True) -> Any:
    """Spawn `cmd` without showing a window or flashing on the user's active desktop."""
    if sys.platform != "win32":
        return subprocess.Popen(shlex.split(cmd))
    if isolated_desktop:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        desk_name = f"FLMCP_Render_{os.getpid()}_{threading.get_ident()}_{next(_DESK_SEQ)}"
        hdesk = u32.CreateDesktopW(desk_name, None, None, 0, _DESKTOP_ALL, None)
        if hdesk:
            si = _hidden_startupinfo(desk_name)
            pi = _PROCESS_INFORMATION()
            buf = ctypes.create_unicode_buffer(cmd)
            ok = k32.CreateProcessW(
                None,
                buf,
                None,
                None,
                False,
                _CREATE_NO_WINDOW | _BELOW_NORMAL_PRIORITY_CLASS,
                None,
                None,
                ctypes.byref(si),
                ctypes.byref(pi),
            )
            if ok:
                hproc = int(pi.hProcess)
                job = _ends_with_us(hproc)
                return _DesktopProcess(hproc, int(pi.hThread), int(hdesk), desk_name, job)
            try:
                u32.CloseDesktop(hdesk)
            except Exception:
                pass
    si_sub = subprocess.STARTUPINFO()
    si_sub.dwFlags = _STARTF_USESHOWWINDOW
    si_sub.wShowWindow = _SW_HIDE
    return subprocess.Popen(
        cmd,
        startupinfo=si_sub,
        creationflags=_CREATE_NO_WINDOW | _BELOW_NORMAL_PRIORITY_CLASS,
    )


def launch_fl(
    project: str | Path | None = None,
    *,
    exe: Path | None = None,
    desktop: str = r"Winsta0\Default",
) -> dict[str, Any]:
    """Launch FL Studio on the interactive desktop (safe from sandboxed exebox-* desktops)."""
    target_flp: Path | None = None
    if project is not None:
        target_flp = Path(project).expanduser().resolve()
        if target_flp.suffix.lower() != ".flp" or not target_flp.is_file():
            raise ValueError(f"not an existing .flp project: {target_flp}")
    if sys.platform == "darwin":
        open_on_mac(target_flp)
        return {
            "launched": True,
            "platform": "darwin",
            "project": str(target_flp) if target_flp else None,
        }
    fl_exe = exe or find_fl()
    if fl_exe is None:
        raise ValueError(f"FL Studio executable not found: {_no_exe()}")
    if wine.active():
        argv, env = wine.command(fl_exe, *([wine.for_fl(target_flp)] if target_flp else []))
        return {
            "launched": True,
            "pid": _WineProcess(argv, env).pid,
            "exe": str(fl_exe),
            "wine": argv[0],
            "project": str(target_flp) if target_flp else None,
        }
    if sys.platform == "win32":
        cmdline = f'"{fl_exe}"' + (f' "{target_flp}"' if target_flp else "")
        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        si.dwFlags = _STARTF_USESHOWWINDOW
        si.wShowWindow = _SW_SHOWNORMAL
        si.lpDesktop = desktop
        pi = _PROCESS_INFORMATION()
        k32 = ctypes.windll.kernel32
        buf = ctypes.create_unicode_buffer(cmdline)
        ok = k32.CreateProcessW(
            None, buf, None, None, False, 0, None, None, ctypes.byref(si), ctypes.byref(pi)
        )
        if not ok:
            err = k32.GetLastError()
            raise ValueError(f"failed to launch FL Studio on {desktop} (Win32 error {err})")
        pid = int(pi.dwProcessId)
        for h in (pi.hThread, pi.hProcess):
            if h:
                try:
                    k32.CloseHandle(h)
                except Exception:
                    pass
        return {
            "launched": True,
            "pid": pid,
            "exe": str(fl_exe),
            "desktop": desktop,
            "project": str(target_flp) if target_flp else None,
        }
    proc = subprocess.Popen([str(fl_exe), *([str(target_flp)] if target_flp else [])])
    return {
        "launched": True,
        "pid": proc.pid,
        "exe": str(fl_exe),
        "project": str(target_flp) if target_flp else None,
    }


def open_on_mac(project: Path | None = None, *, behind: bool = False) -> None:
    """Start FL Studio, or hand a project to the one that runs. `behind` leaves the front app."""
    app = next((p for p in paths.fl_install_dirs() if p.suffix.lower() == ".app"), "FL Studio")
    cmd = ["open", *(["-g"] if behind else []), "-a", str(app)]
    try:
        done = subprocess.run(
            [*cmd, *([str(project)] if project else [])],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"FL Studio could not be opened: {exc}") from None
    if done.returncode != 0:
        raise ValueError(
            f"FL Studio could not be opened: {done.stderr.strip()} (FL_MCP_FL_DIR names the .app)"
        )


def _no_exe() -> str:
    if not wine.active():
        return "set FL_MCP_FL_DIR to its folder"
    base = wine.prefix()
    return (
        f"{base} holds no FL64.exe: set FL_MCP_WINEPREFIX to the prefix that does, or "
        "FL_MCP_FL_DIR to its folder"
        if base
        else str(wine.status()["problem"])
    )


def find_fl() -> Path | None:
    for base in paths.fl_install_dirs():
        for name in ("FL64.exe", "FL.exe"):
            if (base / name).is_file():
                return base / name
    return None


def project_dirs() -> list[Path]:
    extra = [
        Path(p).expanduser() for p in os.environ.get("FL_MCP_PROJECTS", "").split(os.pathsep) if p
    ]
    return [*extra, paths.fl_user_dir() / "Projects", paths.fl_user_dir() / "Backup"]


def newest_project(within_s: float = 120.0, now: float | None = None) -> Path | None:
    """The .flp saved most recently (FL writes it on save), to find the current project."""
    now = time.time() if now is None else now
    best: tuple[float, Path] | None = None
    for base in project_dirs():
        if not base.is_dir():
            continue
        for f in base.rglob("*.flp"):
            try:
                age = now - f.stat().st_mtime
            except OSError:
                continue
            if age <= within_s and (best is None or f.stat().st_mtime > best[0]):
                best = (f.stat().st_mtime, f)
    return best[1] if best else None


AUDIO = (".wav", ".flac", ".mp3", ".ogg")


def newest_audio(within_s: float = 1800.0, now: float | None = None) -> Path | None:
    """The audio file written most recently in FL's project folders (an export just made)."""
    now = time.time() if now is None else now
    best: tuple[float, Path] | None = None
    seen = 0
    for base in project_dirs():
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            seen += 1
            if seen > 50000:
                break
            if f.suffix.lower() not in AUDIO:
                continue
            try:
                stamp = f.stat().st_mtime
            except OSError:
                continue
            if now - stamp <= within_s and (best is None or stamp > best[0]):
                best = (stamp, f)
    return best[1] if best else None


def status() -> dict[str, Any]:
    exe = find_fl()
    project = newest_project()
    return {
        "platform": sys.platform,
        "fl_exe": str(exe) if exe else None,
        "command_line_render": exe is not None,
        "recent_project": str(project) if project else None,
    }


def _siblings(project: Path) -> list[Path]:
    """Other projects FL's folder render would also pick up (its Backup folder is skipped)."""
    out = []
    for f in project.parent.rglob("*.flp"):
        inside = {part.lower() for part in f.relative_to(project.parent).parts[:-1]}
        if f != project and "backup" not in inside:
            out.append(f)
    return out


def _mode(fmt: str) -> str:
    return {"mid": "/M", "zip": "/Z"}.get(fmt, f"/E{fmt}")


def command_line(exe: Path, fmt: str, source: Path, out: Path) -> str:
    """FL's documented batch render: /R renders, /E<fmt> or /M (MIDI) or /Z (zipped package)."""
    return f'"{exe}" /R {_mode(fmt)} /F"{source}" /O"{out}"'


def wine_render(
    exe: Path, fmt: str, source: Path, out: Path, *, hidden: bool = True
) -> _WineProcess:
    """The same through Wine. Wine quotes each argument as a whole, which FL reads the same way."""
    folders = [f"/F{wine.for_fl(source)}", f"/O{wine.for_fl(out)}"]
    return _WineProcess(*wine.command(exe, "/R", _mode(fmt), *folders, hidden=hidden))


def _alloc_render_dir(root: Path, ts: int) -> tuple[Path, Path]:
    with _RENDER_DIR_LOCK:
        base = root / str(ts)
        while base.exists():
            base = root / f"{ts}-{next(_RENDER_SEQ)}"
        out = base / "audio"
        out.mkdir(parents=True, exist_ok=True)
        return base, out


def cleanup_renders(
    *, max_keep: int = 10, max_age_hours: float = 24.0, workdir: Path | None = None
) -> dict[str, Any]:
    """Prune old temporary render directories under ~/.fl-mcp/renders to avoid disk bloat."""
    root = workdir or paths.data_dir() / "renders"
    if not root.is_dir():
        return {"removed": 0, "freed_bytes": 0}
    now = time.time()
    dirs = sorted(
        (d for d in root.iterdir() if d.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = freed = 0
    for idx, d in enumerate(dirs):
        try:
            age_h = (now - d.stat().st_mtime) / 3600.0
            if idx < max_keep and age_h < max_age_hours:
                continue
            size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d, ignore_errors=True)
            if d.exists():  # a file in it is still open
                size -= sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            else:
                removed += 1
            freed += size
        except OSError:
            continue
    return {"removed": removed, "freed_bytes": freed}


def _examine(audio_path: Path, threshold_db: float = -60.0) -> dict[str, Any]:
    """What a finished render holds: leading silence / PDC lag, peak, and `warnings` for a file
    that is silent, has a silent stretch, clips or cancels in mono. Empty without audio libs."""
    try:
        from fl_mcp import audio

        if not audio.available() or audio_path.suffix.lower() not in AUDIO:
            return {}
        np, _, sf = audio._libs()
        thresh = 10.0 ** (threshold_db / 20.0)
        first: int | None = None
        frames, tops = 0, []
        ll = rr = lr = 0.0
        with sf.SoundFile(str(audio_path)) as fh:
            fs = fh.samplerate
            for x in fh.blocks(blocksize=fs, always_2d=True, dtype="float32"):
                level = np.abs(x).max(axis=1)
                if first is None and level.max() >= thresh:
                    first = frames + int(np.argmax(level >= thresh))
                tops.append(float(level.max()))
                frames += len(x)
                if x.shape[1] == 2:
                    left, right = x[:, 0].astype("float64"), x[:, 1].astype("float64")
                    ll, rr = ll + float(left @ left), rr + float(right @ right)
                    lr += float(left @ right)
        if not frames:
            return {}
        peak = max(tops)
        out: dict[str, Any] = {
            "start_offset_s": round((frames if first is None else first) / float(fs), 3),
            "peak_db": audio._db(peak),
        }
        warn = []
        if peak < _SILENT:
            warn.append(
                "the render is silent: check the project with fl_produce action=inspect (muted "
                "tracks, missing samples, an empty playlist, a plugin that did not load)"
            )
        else:
            heard = [i for i, top in enumerate(tops) if top >= _SILENT]
            gaps = [(a + 1, b) for a, b in zip(heard, heard[1:], strict=False) if b - a > _GAP_S]
            if gaps:
                at = ", ".join(f"{a}-{b} s" for a, b in gaps[:6])
                warn.append(f"silent inside the song at {at}")
            if peak >= 0.999:
                warn.append("the master reaches 0 dBFS and clips: lower it before mastering")
            corr = lr / (ll * rr) ** 0.5 if ll > 0 and rr > 0 else 1.0
            if corr < -0.1:
                warn.append(
                    f"left and right cancel in mono (correlation {corr:.2f}): look for a stereo "
                    "separation or a polarity switch that is too far"
                )
        return {**out, "warnings": warn} if warn else out
    except Exception:
        return {}


def _find_stems(folder: Path, stem: str, fmt: str, started: float) -> list[Path]:
    if not folder.is_dir():
        return []
    hits = [
        f
        for f in sorted(folder.glob(f"{glob.escape(stem)}_*.{fmt}"))
        if f.is_file() and f.stat().st_mtime >= started - 1
    ]
    return hits


@contextlib.contextmanager
def _fl_render_prefs(
    *,
    split_mixer: bool | None = None,
    tail: str | None = None,
    trim_pdc: bool | None = None,
    save_markers: bool | None = None,
    save_tempo: bool | None = None,
    wait: float = 900.0,
) -> Iterator[bool]:
    """Temporarily override FL Studio's Windows `General\\Render (master)` registry prefs.

    Enables true headless `split_mixer_tracks=True` (and tail/PDC/marker options) for `FL64.exe /R`
    without GUI clicks, then restores the user's exact prior registry values in `finally:`.
    """
    updates: dict[str, int] = {}
    if split_mixer is not None:
        updates["Split mixer tracks"] = 1 if split_mixer else 0
    if tail is not None:
        key = tail.strip().lower()
        if key not in _TAIL_MODES:
            raise ValueError(f"tail must be one of {', '.join(_TAIL_MODES)}")
        updates["Tail"] = _TAIL_MODES[key]
    if trim_pdc is not None:
        updates["Trim PDC silence"] = 1 if trim_pdc else 0
    if save_markers is not None:
        updates["Save playlist markers"] = 1 if save_markers else 0
    if save_tempo is not None:
        updates["Save tempo"] = 1 if save_tempo else 0

    if not updates or sys.platform != "win32":
        yield False
        return

    try:
        import winreg
    except ImportError:
        yield False
        return

    ver_keys = paths.fl_registry_version_keys()
    if not ver_keys:
        yield False
        return

    subkey = rf"Software\Image-Line\{ver_keys[0]}\General\Render (master)"
    with _RENDER_PREFS_LOCK, _prefs_turn(wait) as turn:
        if turn is False:
            raise ValueError(
                "another FL-MCP process is rendering with export settings of its own: render "
                "again when it is done"
            )
        _undo_note()
        saved: dict[str, Any] = {}
        applied = False
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE
            ) as k:
                for name in updates:
                    try:
                        saved[name] = winreg.QueryValueEx(k, name)
                    except FileNotFoundError:
                        saved[name] = None
                with contextlib.suppress(OSError, TypeError):  # only a crash needs the note
                    note = json.dumps({"key": subkey, "values": saved})
                    paths.write_whole(_prefs_note(), note)
                for name, val in updates.items():
                    before = saved[name]
                    # Preserve FL Studio's existing registry type (REG_SZ vs REG_DWORD)
                    kind = winreg.REG_SZ if before is None else before[1]
                    out_v: Any = str(val) if kind == winreg.REG_SZ else int(val)
                    winreg.SetValueEx(k, name, 0, kind, out_v)
                applied = True
        except OSError:
            _put_back(subkey, saved)
        try:
            yield applied
        finally:
            _put_back(subkey, saved)
            with contextlib.suppress(OSError):
                _prefs_note().unlink(missing_ok=True)


def _prefs_note() -> Path:
    # not under FL_MCP_DIR: FL has one set of export settings for all clients
    try:
        folder = Path.home() / ".fl-mcp"
    except RuntimeError:  # a client that starts the server without any of the user's variables
        folder = paths.data_dir()
    return folder / "render_prefs.json"


@contextlib.contextmanager
def _prefs_turn(wait: float) -> Iterator[bool | None]:
    """One process at a time changes FL's export settings: True, False (another one still does
    after `wait` seconds) or None where files cannot be locked."""
    lock = _prefs_note().with_suffix(".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock, "a+b")  # noqa: SIM115
    except OSError:
        yield None
        return
    with fh:
        held = locks.take(fh, wait, 0.1)
        try:
            yield held
        finally:
            if held:
                locks.give(fh)


def _put_back(key: str, values: dict[str, Any]) -> None:
    import winreg

    with contextlib.suppress(OSError):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_WRITE) as k:
            for name, before in values.items():
                with contextlib.suppress(OSError):
                    if before is None:
                        winreg.DeleteValue(k, name)
                    else:
                        winreg.SetValueEx(k, name, 0, before[1], before[0])


def _undo_note() -> None:
    """Put back the export settings that a render noted and did not live to put back itself."""
    note = _prefs_note()
    if not note.is_file():
        return
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
        kept = json.loads(note.read_text("utf-8"))
        _put_back(kept["key"], kept["values"])
    with contextlib.suppress(OSError):
        note.unlink()


def restore_prefs() -> None:
    """Undo what a render left in FL's export settings when its program was ended half-way."""
    if sys.platform != "win32":
        return
    with contextlib.suppress(OSError, RuntimeError):
        if _prefs_note().is_file():
            with _prefs_turn(0.5) as turn:  # Windows lets the lock of a dead process go late
                if turn is not False:  # else that render still runs
                    _undo_note()


def _wait_readable(path: Path, sleep: Callable[[float], None], tries: int = 20) -> bool:
    """FL can hold its export open for a moment after the size stops changing."""
    for _ in range(tries):
        try:
            with open(path, "rb") as fh:
                fh.read(64)
            return True
        except OSError:
            sleep(0.5)
    return False


def render(
    flp: str | Path,
    fmt: str = "wav",
    timeout: float = 900.0,
    exe: Path | None = None,
    popen: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    workdir: Path | None = None,
    *,
    isolate: bool = True,
    always_copy: bool = False,
    out_dir: str | Path | None = None,
    keep: bool = True,
    split_mixer: bool = False,
    tail: str | None = None,
    trim_pdc: bool | None = None,
) -> dict[str, Any]:
    """Render one saved project with FL's command line (on a hidden desktop, or under Wine on a
    screen of its own when xvfb-run is there)."""
    project = Path(flp).expanduser().resolve()
    if project.suffix.lower() != ".flp" or not project.is_file():
        raise ValueError(f"not an existing .flp project: {project}")
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"format must be one of {', '.join(EXPORT_FORMATS)}")
    exe = exe or find_fl()
    if exe is None:
        why = (
            "it is only supported on Windows and through Wine"
            if sys.platform != "win32" and not wine.active()
            else f"FL Studio's FL64.exe was not found: {_no_exe()}"
        )
        raise ValueError(f"cannot render from the command line: {why}")
    under_wine = popen is None and wine.active()
    if under_wine and (split_mixer or tail is not None or trim_pdc is not None):
        raise ValueError(
            "split_mixer, tail and trim_pdc are not set through Wine: choose them once in FL "
            "Studio's export window, which the renderer follows"
        )
    if under_wine and wine.running():
        raise ValueError(
            "FL Studio is open, and its command-line renderer starts its own copy: save and "
            "close it, then render again"
        )
    base, temp_out = _alloc_render_dir(workdir or paths.data_dir() / "renders", int(wall()))
    out = Path(out_dir).expanduser().resolve() if out_dir is not None else temp_out
    out.mkdir(parents=True, exist_ok=True)
    source, copied = project.parent, False
    if always_copy or _siblings(project):
        source, copied = base / "project", True
        source.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project, source / project.name)
    started = wall()
    cmd = command_line(exe, fmt, source, out)
    # Apply temporary Windows registry overrides only for real FL launches (never mock popen)
    if popen is None:
        restore_prefs()
    want_prefs = popen is None and (split_mixer or tail is not None or trim_pdc is not None)
    prefs_ctx = (
        _fl_render_prefs(
            split_mixer=True if split_mixer else None, tail=tail, trim_pdc=trim_pdc, wait=timeout
        )
        if want_prefs
        else contextlib.nullcontext(False)
    )

    def launch() -> Any:
        if popen is not None:
            return popen(cmd)
        if sys.platform == "win32":
            return hidden_popen(cmd, isolated_desktop=isolate)
        if under_wine:
            return wine_render(exe, fmt, source, out, hidden=isolate)
        return subprocess.Popen(shlex.split(cmd))

    with prefs_ctx as prefs_applied:
        proc = launch()
        starts = 1
        wanted = [
            out / f"{project.stem}.{fmt}",
            project.with_suffix(f".{fmt}"),
        ]  # /O, or beside it
        deadline, last_size, stable = clock() + timeout, -1, 0
        finished = False
        code: int | None = None
        exited_grace = 0
        dialogs: list[str] = []
        looks: dict[int, int] = {}
        left: dict[Path, tuple[int, int]] = {}  # what a start that crashed wrote

        def state(f: Path) -> tuple[int, int]:
            return f.stat().st_mtime_ns, f.stat().st_size

        try:
            while clock() < deadline:
                sleep(1.0)
                if isinstance(proc, _DesktopProcess):
                    for hwnd, title in proc.close_dialogs():
                        looks[hwnd] = looks.get(hwnd, 0) + 1
                        if looks[hwnd] == 1:
                            dialogs.append(title)
                        elif looks[hwnd] >= _DIALOG_TRIES:
                            raise ValueError(
                                f"FL Studio waits on a dialog that does not close: '{title}'. "
                                "Open the project in FL Studio, answer it there, save and render "
                                "again"
                            )
                found = next(
                    (
                        f
                        for f in wanted
                        if f.is_file()
                        and f.stat().st_mtime >= started - 1
                        and left.get(f) != state(f)
                    ),
                    None,
                )
                stems: list[Path] = []
                if found is None or split_mixer:
                    stems = _find_stems(out, project.stem, fmt, started) or _find_stems(
                        project.parent, project.stem, fmt, started
                    )
                    stems = [s for s in stems if left.get(s) != state(s)]
                    if found is None and stems:
                        found = next(
                            (s for s in stems if s.stem.lower().endswith("_master")),
                            stems[0],
                        )
                code = proc.poll()
                if code == (_FL_CRASHED & 0xFF if under_wine else _FL_CRASHED):
                    if starts >= _STARTS:
                        raise ValueError(
                            f"FL Studio crashed on all {starts} starts (code {code}) and wrote no "
                            "whole file: open the project in FL Studio to see what it fails on"
                        )
                    left.update((f, state(f)) for f in {*stems, *([found] if found else [])})
                    starts, last_size, stable = starts + 1, -1, 0
                    proc = launch()
                    continue
                if found is not None:
                    size = found.stat().st_size
                    stable = stable + 1 if size == last_size else 0
                    last_size = size
                    if code is not None and stable >= _DIALOG_TRIES and not size:
                        raise ValueError(f"FL Studio exited (code {code}) and left an empty file")
                    if size and stable >= (_STILL_LOOKS if code is None else 1):
                        finished = True
                        res: dict[str, Any] = {
                            "audio": str(found),
                            "fmt": fmt,
                            "seconds": round(clock() - (deadline - timeout), 1),
                            "copied": copied,
                            "isolated_desktop": isinstance(proc, _DesktopProcess)
                            or getattr(proc, "hidden", False),
                        }
                        if starts > 1:
                            res["starts"] = starts
                        if prefs_applied:
                            res["render_prefs_applied"] = True
                        if stems:
                            res["stems"] = [str(s) for s in stems]
                        _wait_readable(found, sleep)
                        res.update(_examine(found))
                        if want_prefs and sys.platform == "win32" and not prefs_applied:
                            res.setdefault("warnings", []).append(
                                "FL's export settings could not be changed: split_mixer, tail and "
                                "trim_pdc did not apply"
                            )
                        elif split_mixer and not stems:
                            res.setdefault("warnings", []).append(
                                "FL wrote one file, not one for each mixer track"
                            )
                        if code:
                            res.setdefault("warnings", []).append(
                                f"FL Studio exited with code {code}: the end may be missing"
                            )
                        if dialogs:
                            res["dialogs"] = dialogs
                        if _MISSING in dialogs:
                            res.setdefault("warnings", []).append(
                                "FL did not find files or plugins of the project, so they are not "
                                "heard: fl_produce action=audit names the samples"
                            )
                        if not keep and out_dir is not None and base != out:
                            shutil.rmtree(base, ignore_errors=True)
                        return res
                if code is not None and found is None:
                    if code != 0:
                        raise ValueError(f"FL Studio exited with code {code} and wrote no audio")
                    exited_grace += 1
                    if exited_grace >= 2:
                        raise ValueError(
                            "FL Studio exited (code 0) without writing audio — another FL "
                            "instance may have absorbed the launch or export failed"
                        )
            said = f" FL Studio showed: {', '.join(dialogs)}." if dialogs else ""
            raise ValueError(
                f"no audio appeared within {timeout:.0f} s.{said} FL's batch renderer starts its "
                "own copy of FL Studio: close FL first. Otherwise export from its File menu, or "
                "turn on fl_desk"
            )
        finally:
            if isinstance(proc, _DesktopProcess):
                proc.close() if finished and code is not None else proc.terminate()
            elif hasattr(proc, "terminate"):
                try:
                    if proc.poll() is None:
                        proc.terminate()
                except Exception:
                    pass
            if not finished and not keep:
                shutil.rmtree(base, ignore_errors=True)
