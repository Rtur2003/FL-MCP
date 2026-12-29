"""Render a project to audio with FL Studio's own command line (FL64.exe /R /E<format>), on
Windows or through Wine.

FL is started with the project, renders it to a file next to it, and the file is waited for. If
FL is already running it may hand the project to that instance; the answer then comes later or
not at all, which is reported rather than hidden."""

import contextlib
import ctypes
import itertools
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Sequence
from ctypes import wintypes
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from fl_mcp import flp as flpfile
from fl_mcp import jobs, locks, paths, samplefile, wine

FORMATS = ("wav", "mp3", "ogg", "flac")
_RENDER_DIR_LOCK = threading.Lock()
_RENDER_SEQ = itertools.count(1)
_DESK_SEQ = itertools.count(1)
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0
_SW_SHOWNORMAL = 1
_CREATE_NO_WINDOW = 0x08000000
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_PRIORITIES = {"idle": 0x00000040, "below": _BELOW_NORMAL_PRIORITY_CLASS, "normal": 0x00000020}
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
_TIMEOUT_S = 900.0  # without a file, or without a byte more in it
_LOADS_S = 60.0  # what the start of FL may add to the first file
_STARVED = 0.6  # of one core: a render that gets less waits for other programs
_BARS = re.compile(r"(\d+)/(\d+)\s*$")  # FL's title while it renders: "Rendering: 42/400"
_SILENT = 10 ** (-70 / 20)
_GAP_S = 4  # a silence this long inside a song is no pause any more
# Plugins that load their samples while the song already plays. A render is faster than real time,
# so without a lead-in the first 5 to 47 s of FL Keys were silent (FL 25.2.5). The cut needs a
# format that loses nothing when it is written again.
_LATE = {"fl keys"}
_LEAD_S = 60.0
_EXACT = ("wav", "flac")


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

    def bars(self, windows: list[tuple[int, str, str, bool]]) -> tuple[int, int] | None:
        """(bar, bars of the song) that FL's main window shows while it renders."""
        titles = (title for _, name, title, _ in windows if name == _FL_MAIN)
        hit = next((m for t in titles if (m := _BARS.search(t))), None)
        return (int(hit[1]), int(hit[2])) if hit and int(hit[2]) else None

    def cpu_seconds(self) -> float:
        """The processor time FL has used so far."""
        spent = [wintypes.FILETIME() for _ in range(4)]
        if self._closed or not ctypes.windll.kernel32.GetProcessTimes(
            wintypes.HANDLE(self.hproc), *map(ctypes.byref, spent)
        ):
            return 0.0
        return sum((t.dwHighDateTime << 32 | t.dwLowDateTime) / 1e7 for t in spent[2:])

    def close_dialogs(
        self, found: list[tuple[int, str, str, bool]] | None = None
    ) -> list[tuple[int, str]]:
        """Close the message boxes FL waits on, where nobody can see them; (handle, title) each.

        FL's main window is disabled while one is open. A dialog window that shows while it is
        enabled belongs to a plugin and is left alone. Closing answers "cancel"."""
        found = self.windows() if found is None else found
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


def _priority() -> int:
    """Below normal, so that a render leaves the computer to its user. On a busy one that can
    take many times as long; FL_MCP_RENDER_PRIORITY=normal gives FL its full share."""
    name = os.environ.get("FL_MCP_RENDER_PRIORITY", "").strip().lower() or "below"
    if name not in _PRIORITIES:
        raise ValueError(f"FL_MCP_RENDER_PRIORITY must be one of {', '.join(_PRIORITIES)}")
    return _PRIORITIES[name]


def hidden_popen(cmd: str, *, isolated_desktop: bool = True) -> Any:
    """Spawn `cmd` without showing a window or flashing on the user's active desktop."""
    if sys.platform != "win32":
        return subprocess.Popen(shlex.split(cmd))
    flags = _CREATE_NO_WINDOW | _priority()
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
                flags,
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
        creationflags=flags,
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
        "kept": _kept(paths.data_dir() / "renders"),
    }


def _kept(folder: Path) -> dict[str, Any]:
    """What the renders that nobody deleted take up."""
    sizes = [f.stat().st_size for f in folder.rglob("*") if f.is_file()]
    return {"folder": str(folder), "files": len(sizes), "mb": round(sum(sizes) / 1e6)}


def _alone(project: Path) -> bool:
    """Whether FL's folder render finds only this project (it skips Backup folders). A folder
    with more than a thousand others in it, such as a home or a drive, is not walked to its end."""
    walked = 0
    for folder, inner, files in os.walk(project.parent):
        inner[:] = [d for d in inner if d.lower() != "backup"]
        others = {f.lower() for f in files if f.lower().endswith(".flp")}
        if Path(folder) == project.parent:
            others.discard(project.name.lower())
        walked += len(inner)
        if others or walked > 1000:
            return False
    return True


def command_line(exe: Path, fmt: str, source: Path, out: Path) -> str:
    """FL's documented batch render. Its /M (MIDI) and /Z (zipped package) write a WAV with /R and
    nothing without it (FL 24.2), so those two files are made in deliver.py."""
    return f'"{exe}" /R /E{fmt} /F"{source}" /O"{out}"'


def wine_render(
    exe: Path, fmt: str, source: Path, out: Path, *, hidden: bool = True
) -> _WineProcess:
    """The same through Wine. Wine quotes each argument as a whole, which FL reads the same way."""
    folders = [f"/F{wine.for_fl(source)}", f"/O{wine.for_fl(out)}"]
    return _WineProcess(*wine.command(exe, "/R", f"/E{fmt}", *folders, hidden=hidden))


def _alloc_render_dir(root: Path, ts: int) -> tuple[Path, Path]:
    with _RENDER_DIR_LOCK:
        base = root / str(ts)
        while base.exists():
            base = root / f"{ts}-{next(_RENDER_SEQ)}"
        out = base / "audio"
        out.mkdir(parents=True, exist_ok=True)
        return base, out


def _wait_for_turn(root: Path, sleep: Callable[[float], None]) -> Any:
    """One hidden FL Studio at a time on a computer, whichever AI client asked for it: two of them
    take longer than one after the other, and twice the memory. The turn ends when the file that
    comes back is closed, or its process ends."""
    file = open(root / "turn.lock", "ab+")  # noqa: SIM115
    try:
        while locks.take(file, 0) is False:
            jobs.say("waits for another render to end")
            sleep(1.0)
    except BaseException:  # stopped while it waits: the lock is not kept
        file.close()
        raise
    return file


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
            "length_s": round(frames / float(fs), 2),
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


def _ready(song: flpfile.Flp, folder: Path) -> int:
    """Change a copy of a project for a render: files that only its own `folder` has are named in
    full, and SoundFonts that are not heard are not loaded. Returns how many it changed."""
    return song.use_files_beside(folder) + song.drop_unheard_banks()


def _copy(project: Path, folder: Path, always: bool, leads: dict[str, float] | None = None) -> bool:
    """Put the copy of a project that FL renders into `folder`, if it needs one. With `leads` it
    may get a lead-in, whose seconds are noted there under the name of the project."""
    try:
        song = flpfile.Flp.open(project)
        changed = _ready(song, project.parent)
        if leads is not None and _late(song):
            leads[project.stem] = song.start_later(_LEAD_S)
            changed += 1
    except Exception:  # FL may read what this parser does not
        changed = 0
    if not (changed or always):
        return False
    folder.mkdir(parents=True, exist_ok=True)
    if changed:
        (folder / project.name).write_bytes(song.dumps())
    else:
        shutil.copy2(project, folder / project.name)
    return True


def _late(song: flpfile.Flp) -> bool:
    """Whether a plugin of the song would be silent at its start."""
    return bool(song.generators_on() & _LATE) and song.song_seconds() is not None


def _cut(files: list[Path], leads: dict[str, float]) -> None:
    """Take the lead-in off the start of the files that have one."""
    for file in files:
        if file.stem not in leads:
            continue
        import soundfile

        short = file.with_name(f"{file.stem}.cut{file.suffix}")
        try:
            with soundfile.SoundFile(str(file)) as long:
                long.seek(round(leads[file.stem] * long.samplerate))
                with soundfile.SoundFile(
                    str(short), "w", long.samplerate, long.channels, long.subtype,
                    format=long.format,
                ) as out:  # fmt: skip
                    for block in long.blocks(1 << 16, dtype="float64"):
                        out.write(block)
            os.replace(short, file)
        finally:
            short.unlink(missing_ok=True)
        del leads[file.stem]


def stem_names(song: flpfile.Flp, title: str) -> dict[int, str]:
    """What the stem of each mixer insert that sounds is called."""
    names = {n: flpfile._text(e.data) for n, e in song.insert_names().items()}
    out: dict[int, str] = {}
    for insert in song.sounding_inserts():
        name = names.get(insert) or ("Master" if insert == 0 else f"Insert {insert}")
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name).strip(" .") or f"Insert {insert}"
        name = f"{title}_{name}"
        while name.lower() in (o.lower() for o in out.values()):
            name += f" {insert}"
        out[insert] = name
    return out


def _write_stem_projects(
    project: Path, folder: Path, leads: dict[str, float], only: Collection[int] | None = None
) -> list[str]:
    """One copy of a project for each mixer insert that sounds, in which nothing else plays. With
    `only`, a copy only for those inserts.

    FL's command line renders the master only. It does not read "Split mixer tracks" from the
    export settings (FL 25.2.5), but it renders every project of a folder in one start."""
    out = stem_names(flpfile.Flp.open(project), project.stem)
    if not out:
        raise ValueError(f"no stems: no channel of {project.name} is on and has notes or clips")
    chosen = {insert: name for insert, name in out.items() if only is None or insert in only}
    for insert, name in chosen.items():
        solo = flpfile.Flp.open(project)
        solo.solo_insert(insert)
        _ready(solo, project.parent)
        if project.stem in leads:  # all of them, so that they stay together to the sample
            leads[name] = solo.start_later(_LEAD_S)
        (folder / f"{name}.flp").write_bytes(solo.dumps())
    return list(chosen.values())


def _whole(path: Path) -> bool:
    """Whether FL is done with a file: it locks the one it writes, and a WAV states its own size
    only at the end. The lock is not seen from outside Wine."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
        size = path.stat().st_size
    except OSError:
        return False
    stated = int.from_bytes(head[4:], "little") + 8
    return head[:4] != b"RIFF" or size >= 1 << 32 or stated >= size - 1


def _too_short(files: list[Path], song: float | None, leads: dict[str, float]) -> str:
    """Which file ends before the song does, '' when none is known to."""
    for file in files:
        if not _whole(file):
            return f"{file.name} was not finished"
        try:
            frames, rate = samplefile.length(file)
        except Exception:
            continue  # no soundfile, or a format it cannot read
        seconds = frames / rate - leads.get(file.stem, 0.0)
        if song and seconds < song - max(1.0, song / 50):
            return f"{file.name} is {seconds:.0f} s long, the song {song:.0f} s"
    return ""


def whole(file: Path, project: Path) -> bool:
    """Whether a file has all of a project's song."""
    return not _too_short([file], _facts(project)[0], {})


def _tell(bars: tuple[int, int] | None, files: int, of: int) -> None:
    """How far a render is, for the client that waits. FL writes `files` files of `of`."""
    if bars is None:
        jobs.say("FL Studio loads the project" if not files else "FL Studio renders")
        return
    which = f", file {max(1, files)} of {of}" if of > 1 else ""
    share = (max(0, files - 1) + min(1.0, bars[0] / bars[1])) / of
    jobs.say(f"FL Studio renders bar {bars[0]} of {bars[1]}{which}", share)


def _list(names: list[str], most: int = 8) -> str:
    more = f" and {len(names) - most} more" if len(names) > most else ""
    return ", ".join(names[:most]) + more


def _env_seconds(name: str, default: float) -> float:
    given = os.environ.get(name, "").strip()
    try:
        seconds = float(given or default)
    except ValueError:
        seconds = -1.0
    if not 1 <= seconds < math.inf:
        raise ValueError(f"{name} must be a number of seconds, not {given!r}")
    return seconds


def _facts(project: Path) -> tuple[float | None, list[str], bool]:
    """The length of a project's song, the files it needs that are not there, and whether one of
    its plugins loads too late for a render."""
    try:
        song = flpfile.Flp.open(project)
        song.use_files_beside(project.parent)
        return song.song_seconds(), song.missing_files(), _late(song)
    except Exception:  # FL may read what this parser does not
        return None, [], False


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


class TooSlow(ValueError):
    """One file of a render took longer than `per_file`; `name` is the stem of it."""

    def __init__(self, name: str, seconds: float) -> None:
        super().__init__(f"{name} was not rendered within {seconds:.0f} s")
        self.name = name


def render(
    flp: str | Path,
    fmt: str = "wav",
    timeout: float | None = None,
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
    beside: Sequence[Path] = (),
    per_file: float | None = None,
    only: Collection[int] | None = None,
) -> dict[str, Any]:
    """Render one saved project with FL's command line (on a hidden desktop, or under Wine on a
    screen of its own when xvfb-run is there).

    `timeout` (900 s, or FL_MCP_RENDER_TIMEOUT) is for each file, `split_mixer` adds one for each
    mixer insert that sounds, and it starts again whenever a file grows. A file that ends before
    the song does is rendered once more. The projects `beside` it, each with a name of its own,
    are rendered in the same start of FL; their files come back as `stems`. With `per_file` a
    file that takes more seconds than that, though it grows, ends the render with `TooSlow`.

    With `split_mixer` and `only` (mixer inserts) the whole song is rendered as always, but the
    stems only of those inserts: a stem costs as much as a render of the song."""
    if timeout is None:
        timeout = _env_seconds("FL_MCP_RENDER_TIMEOUT", _TIMEOUT_S)
    if only is not None and not split_mixer:
        raise ValueError("only= picks mixer stems, so it needs split_mixer")
    project = Path(flp).expanduser().resolve()
    if project.suffix.lower() != ".flp" or not project.is_file():
        raise ValueError(f"not an existing .flp project: {project}")
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}")
    exe = exe or find_fl()
    if exe is None:
        why = (
            "it is only supported on Windows and through Wine"
            if sys.platform != "win32" and not wine.active()
            else f"FL Studio's FL64.exe was not found: {_no_exe()}"
        )
        raise ValueError(f"cannot render from the command line: {why}")
    under_wine = popen is None and wine.active()
    if under_wine and wine.running():
        raise ValueError(
            "FL Studio is open, and its command-line renderer starts its own copy: save and "
            "close it, then render again"
        )
    root = workdir or paths.data_dir() / "renders"
    base, temp_out = _alloc_render_dir(root, int(wall()))
    out = Path(out_dir).expanduser().resolve() if out_dir is not None else temp_out
    try:
        out.mkdir(parents=True, exist_ok=True)
        alone = not (always_copy or split_mixer or beside) and _alone(project)
        # The seconds of silence before the song, by the name of the file that has them
        leads: dict[str, float] = {}
        exact = fmt in _EXACT and find_spec("soundfile") is not None
        copied = _copy(project, base / "project", not alone, leads if exact else None)
        source = base / "project" if copied else project.parent
        started = wall()
        cmd = command_line(exe, fmt, source, out)
        for other in beside:
            _copy(other, source, True, leads if exact else None)
        if split_mixer:
            names = _write_stem_projects(project, source, leads, only)
        else:
            names = [b.stem for b in beside]
        parts = [out / f"{n}.{fmt}" for n in names]
        song, missing, late = _facts(project)
        turn = _wait_for_turn(root, sleep)
    except BaseException:  # the copies of a render that never starts are not kept
        if not keep:
            shutil.rmtree(base, ignore_errors=True)
        raise

    def launch() -> Any:
        if popen is not None:
            return popen(cmd)
        if sys.platform == "win32":
            return hidden_popen(cmd, isolated_desktop=isolate)
        if under_wine:
            return wine_render(exe, fmt, source, out, hidden=isolate)
        return subprocess.Popen(shlex.split(cmd))

    try:
        proc = launch()
    except BaseException:
        turn.close()
        raise
    starts = 1
    wanted = [out / f"{project.stem}.{fmt}"]  # /O, or beside it
    if not copied:  # beside a project that was copied lies what the user exported
        wanted.append(project.with_suffix(f".{fmt}"))
    began, last_size, stable = clock(), -1, 0
    deadline = began + timeout * (1 + len(parts))
    finished = False
    code: int | None = None
    exited_grace = 0
    short = ""  # what was wrong with the length of the first try
    used = 0.0  # processor time
    dialogs: list[str] = []
    looks: dict[int, int] = {}
    seen, since = 0, began  # files that FL has begun, and when the last one was
    left: dict[Path, tuple[int, int]] = {}  # what a start that crashed wrote

    def state(f: Path) -> tuple[int, int]:
        return f.stat().st_mtime_ns, f.stat().st_size

    def answer(found: Path, stems: list[Path], wrong: str) -> dict[str, Any]:
        took = clock() - began
        res: dict[str, Any] = {
            "audio": str(found),
            "fmt": fmt,
            "seconds": round(took, 1),
            "copied": copied,
            "isolated_desktop": isinstance(proc, _DesktopProcess) or getattr(proc, "hidden", False),
        }
        if starts > 1:
            res["starts"] = starts
        if stems:
            res["stems"] = [str(s) for s in stems]
        res.update(_examine(found))
        warnings: list[str] = res.pop("warnings", [])
        if wrong:
            warnings.append(
                f"{wrong}, in two tries: listen to its end. A song whose tempo an "
                "automation clip changes can be shorter than counted here"
            )
        if late and not exact:
            warnings.append(
                "FL Keys loads its samples while the song plays, so its first seconds can be "
                "missing here: render wav or flac, which get a lead-in that is cut off again"
            )
        if len(stems) < len(parts):
            warnings.append(f"FL Studio wrote {len(stems)} of {len(parts)} stems")
        warnings += [
            f"the stem {s.name} is silent, though its channels have notes or clips: "
            "look at their level, sample or plugin"
            for s in stems
            if _examine(s).get("peak_db", 0.0) < 20 * math.log10(_SILENT)
        ]
        if code:
            warnings.append(f"FL Studio exited with code {code}: the end may be missing")
        if dialogs:
            res["dialogs"] = list(dict.fromkeys(dialogs)) if parts else dialogs
        if missing:
            warnings.append(f"not on this computer, so not heard: {_list(missing)}")
        elif _MISSING in dialogs:
            warnings.append(
                "FL did not find files or plugins of the project, so they are not "
                "heard: fl_produce action=audit names the samples"
            )
        if warnings:
            res["warnings"] = warnings
        if 0 < used < _STARVED * took and _priority() != _PRIORITIES["normal"]:
            share = round(100 * used / took)
            res["slow"] = (
                f"the audio is right, it only took longer: other programs left FL {share} % of one "
                "core. Render when they are done, or set FL_MCP_RENDER_PRIORITY=normal (then they "
                "wait for FL)"
            )
        return res

    try:
        while clock() < deadline:
            sleep(1.0)
            bars = None
            if isinstance(proc, _DesktopProcess):
                windows = proc.windows()
                bars = proc.bars(windows)
                shown = proc.close_dialogs(windows)
                looks = {hwnd: looks.get(hwnd, 0) + 1 for hwnd, _ in shown}
                for hwnd, title in shown:
                    if looks[hwnd] == 1:
                        dialogs.append(title)
                    elif looks[hwnd] >= _DIALOG_TRIES:
                        raise ValueError(
                            f"FL Studio waits on a dialog that does not close: '{title}'. "
                            "Open the project in FL Studio, answer it there, save and render "
                            "again"
                        )
                if clock() - began > 60:
                    used = proc.cpu_seconds() or used
            found = next(
                (
                    f
                    for f in wanted
                    if f.is_file() and f.stat().st_mtime >= started - 1 and left.get(f) != state(f)
                ),
                None,
            )
            stems = [
                p
                for p in parts
                if p.is_file() and p.stat().st_mtime >= started - 1 and left.get(p) != state(p)
            ]
            files = [*([found] if found else []), *stems]
            _tell(bars, len(files), 1 + len(parts))
            if len(files) != seen:
                seen, since = len(files), clock()
            waited = clock() - since - (0 if files else _LOADS_S)
            if per_file and waited > per_file and (seen <= len(parts) or stable < 1):
                last = max(files, key=lambda f: f.stat().st_mtime_ns, default=None)
                raise TooSlow(last.stem if last else project.stem, per_file)
            code = proc.poll()
            if code == (_FL_CRASHED & 0xFF if under_wine else _FL_CRASHED):
                if starts >= _STARTS:
                    raise ValueError(
                        f"FL Studio crashed on all {starts} starts (code {code}) and wrote no "
                        "whole file: open the project in FL Studio to see what it fails on"
                    )
                left.update((f, state(f)) for f in files)
                starts, last_size, stable = starts + 1, -1, 0
                proc = launch()
                continue
            if found is not None:
                size = sum(f.stat().st_size for f in files)
                stable = stable + 1 if size == last_size else 0
                if size > last_size:
                    deadline = max(deadline, clock() + timeout)
                last_size = size
                if code is not None and stable >= _DIALOG_TRIES and not size:
                    raise ValueError(f"FL Studio exited (code {code}) and left an empty file")
                done = code is not None or len(stems) == len(parts) and all(map(_whole, files))
                if size and done and stable >= (_STILL_LOOKS if code is None else 1):
                    _wait_readable(found, sleep)
                    wrong = _too_short(files, song, leads)
                    if wrong and not short:
                        short = wrong
                        if code is None and hasattr(proc, "terminate"):
                            proc.terminate()
                        left.update((f, state(f)) for f in files)
                        starts, last_size, stable = starts + 1, -1, 0
                        deadline = clock() + timeout * (1 + len(parts))
                        proc = launch()
                        continue
                    if wrong and not all(map(_whole, files)):
                        raise ValueError(
                            f"FL Studio ended twice before its render was done (exit code {code}): "
                            f"{wrong}. Open the project in FL Studio to see what it fails on"
                        )
                    _cut(files, leads)
                    finished = True
                    res = answer(found, stems, wrong)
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
        if found is not None:
            raise ValueError(
                f"FL Studio wrote {len(files)} of {1 + len(parts)} files in "
                f"{clock() - began:.0f} s and did not finish: they are in {out}"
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
        turn.close()
        if not finished and leads:  # the caller may use the files that FL did finish
            for file in wanted[:1] + parts:
                with contextlib.suppress(Exception):
                    if file.stat().st_mtime >= started - 1 and _whole(file):
                        _cut([file], leads)
        if not finished and not keep:
            shutil.rmtree(base, ignore_errors=True)
