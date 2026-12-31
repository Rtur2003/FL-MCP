"""JSON-over-MIDI bridge to the FL MCP controller script running inside FL Studio.

Messages are framed as 7-bit MIDI CC values (no SysEx, so no buffer limits):
BEGIN(id) DATA(byte)... SUM_A SUM_B, with a Fletcher-style checksum. Requests use MIDI
channel 15, responses channel 16, so a loopback port can be shared by both directions.
"""

import atexit
import contextlib
import json
import logging
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import weakref
import zlib
from collections.abc import Callable, Iterator
from typing import Any

from fl_mcp import _midi_probe, locks, wine

log = logging.getLogger("fl_mcp")

PROTO = 1
SCRIPT_VERSION = 11  # FL script revision (file transfer, undo journal, change feed)
# semantic version of the link: another PROTO breaks it, a later script revision only adds to it
PROTOCOL_VERSION = f"{PROTO}.{SCRIPT_VERSION}.0"
REQ_CH, RES_CH = 14, 15
BEGIN, DATA, SUM_A, SUM_B = 102, 103, 104, 105
MAX_REQ = 16384
# Long requests and answers travel as files in the FL script's folder; MIDI carries the rest.
BOX_OUT, BOX_IN = "flmcp_out.json", "flmcp_in.json"
BOX_MIN, BOX_MAX = 96, 4_000_000
# FL hears its own answer again on the loopback port and drops a request that arrives while it
# is still reading that echo. Measured on FL Studio 2025: the pause it needs grows with the echo.
ECHO_GAP_MIN, ECHO_GAP_PER_CC, ECHO_GAP_MAX = 0.003, 0.00012, 0.06
FRAMES_KEPT = 8  # of the answers that nobody waits for
TURN_S = 20.0  # how long to wait for other processes that use the port
ABSENT_S = 0.5  # without an answer for this long: look whether FL Studio runs at all
DEFAULT_PORT = "FL MCP"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        log.warning("ignoring invalid %s", name)
        return default


class FLError(Exception):
    """Expected failure; the message is meant for the model and the user."""


def parse_version(text: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text)
    if m is None:
        raise ValueError(f"not a version: {text!r}")
    return int(m[1]), int(m[2]), int(m[3])


def compatible(have: str, need: str) -> bool:
    """Whether what was written for version `need` works with version `have`: the same major
    version, and nothing `need` relies on is missing."""
    a, b = parse_version(have), parse_version(need)
    return a[0] == b[0] and a >= b


def dumps(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":")).replace("\x7f", "\\u007f").encode("ascii")


def sums(data: bytes) -> tuple[int, int]:
    a = b = 0
    for x in data:
        a = (a + x + 1) % 127
        b = (b + a) % 127
    return a, b


def digest(data: bytes, kind: str) -> list[Any]:
    """Checksum of a file payload, in the form the FL script announced: CRC-32 or the CC sums."""
    if kind == "c":
        return ["c", zlib.crc32(data) & 0xFFFFFFFF]
    return ["s", *sums(data)]


def encode(fid: int, payload: bytes) -> list[tuple[int, int]]:
    a, b = sums(payload)
    return [(BEGIN, fid), *((DATA, x) for x in payload), (SUM_A, a), (SUM_B, b)]


class Decoder:
    """Rebuilds frames from (cc, value) pairs; feed() returns (id, payload|None) at frame end."""

    def __init__(self) -> None:
        self.fid, self.buf, self.sa = -1, bytearray(), -1

    def feed(self, cc: int, value: int) -> tuple[int, bytes | None] | None:
        if cc == BEGIN:
            self.fid, self.buf, self.sa = value, bytearray(), -1
        elif self.fid < 0:
            pass
        elif cc == DATA:
            self.buf.append(value)
        elif cc == SUM_A:
            self.sa = value
        elif cc == SUM_B:
            fid, data, sa = self.fid, bytes(self.buf), self.sa
            self.fid = -1
            return fid, (data if (sa, value) == sums(data) else None)
        return None


def match_port(names: list[str], wanted: str) -> str | None:
    """Find a MIDI port: exact, then name + OS-appended index ('FL MCP 1'), then substring."""
    w = wanted.lower()
    for n in names:
        if n.lower() == w:
            return n
    indexed = re.compile(rf"^{re.escape(w)}\s+\d+$")
    for n in names:
        if indexed.match(n.lower()):
            return n
    return next((n for n in names if w in n.lower()), None)


# the port with which the system itself lets two programs hear each other
LOOPS = {"darwin": "iac", "linux": "midi through"}


def find_port(names: list[str], wanted: str) -> str | None:
    """The port with the wanted name, else the system's own loop port."""
    loop = LOOPS.get(sys.platform)
    return match_port(names, wanted) or (match_port(names, loop) if loop else None)


def _disk_script_version() -> int | None:
    try:
        from fl_mcp.install import targets

        dev, _ = targets()
        if not dev.is_file():
            return None
        m = re.search(r"^VERSION\s*=\s*(\d+)", dev.read_text(encoding="utf-8"), re.MULTILINE)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def _misfit(info: dict[str, Any]) -> str:
    """Why the script that answered cannot serve this server, or '' when it can."""
    proto, ver = info.get("proto"), info.get("ver", 0)
    try:
        if compatible(f"{proto}.{ver}.0", PROTOCOL_VERSION):
            return ""
    except ValueError:
        pass  # an answer without the two numbers comes from no script this server knows
    if isinstance(proto, int) and proto > PROTO:
        return (
            f"This FL MCP server is outdated: the script in FL Studio speaks protocol {proto}, "
            f"the server {PROTO}. Update fl-mcp, or run `fl-mcp install` to put the server's own "
            "script back, then restart FL Studio."
        )
    disk_ver = _disk_script_version()
    if disk_ver is not None and disk_ver >= SCRIPT_VERSION:
        return (
            f"FL MCP script in FL Studio is outdated (v{ver}, need "
            f"v{SCRIPT_VERSION}); disk already has v{disk_ver} — restart FL "
            "Studio (or run `fl-mcp install` / close stale hidden FL64.exe)."
        )
    return (
        f"FL MCP script in FL Studio is outdated (v{ver}, need "
        f"v{SCRIPT_VERSION}): run `fl-mcp install`, then restart FL Studio."
    )


def _process_of(hwnd: int) -> tuple[int, str]:
    """Number and file name, in lower case, of the program a window belongs to ("" unknown)."""
    import ctypes
    from ctypes import wintypes

    u32, k32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return pid.value, ""
    name, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    k32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
    k32.CloseHandle(handle)
    return pid.value, name.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()


def _titled_windows() -> list[tuple[int, str]]:
    """Every visible window with a title."""
    import ctypes

    u32 = ctypes.windll.user32
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _lp):
        n = u32.GetWindowTextLengthW(hwnd) if u32.IsWindowVisible(hwnd) else 0
        if 0 < n < 256:
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, buf, n + 1)
            found.append((hwnd, buf.value.strip()))
        return 1

    u32.EnumWindows(_cb, 0)
    return found


def _window_state(hwnd: int) -> str:
    """ "busy" while the program does not react, "blocked" while a dialog of it is open."""
    import ctypes

    u32 = ctypes.WinDLL("user32")
    u32.IsWindowEnabled.argtypes = [ctypes.c_void_p]
    u32.SendMessageTimeoutW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    out = ctypes.c_size_t(0)
    # WM_NULL asks for nothing; SMTO_ABORTIFHUNG gives up at once on a window that hangs
    if not u32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, 300, ctypes.byref(out)):
        return "busy"
    return "" if u32.IsWindowEnabled(hwnd) else "blocked"


def _midi_fix() -> str:
    """The next step for a computer without a working MIDI library."""
    if sys.platform == "win32":
        return (
            "Install loopMIDI, or run `fl-mcp onboard --install-midi` to have it installed with "
            "winget; then restart FL Studio and run `fl-mcp doctor`."
        )
    if sys.platform == "darwin":
        return (
            "Open Audio MIDI Setup, choose Window > Show MIDI Studio, double-click IAC Driver and "
            "tick Device is online; then run `fl-mcp doctor`."
        )
    return (
        "The MIDI library needs ALSA: on Debian or Ubuntu run `sudo apt install libasound2-dev`, "
        "then `pip install --force-reinstall python-rtmidi`; then run `fl-mcp doctor`."
    )


def _fl_window_hint() -> str:
    """What FL Studio's windows say about a missing answer: not running, busy or asking."""
    if sys.platform != "win32":
        return ""
    try:
        # a chat, a browser tab or a folder can have FL Studio in its title as well
        found = [(hwnd, title, *_process_of(hwnd)) for hwnd, title in _titled_windows()]
        own = [(hwnd, title, pid) for hwnd, title, pid, exe in found if exe in wine.EXES]
        main = [w for w in own if re.search("fl studio|welcome to fl", w[1], re.IGNORECASE)]
        # a dialog can be called "FL Studio" too; it is the one window that is not disabled then
        states = [(_window_state(hwnd), title, pid) for hwnd, title, pid in main]
        state, title, at = next((s for s in states if s[0]), (states or [("", "", 0)])[0])
        mine = [(h, t) for h, t, pid in own if pid == at] if state == "blocked" else []
        asking = [t for h, t in mine if not _window_state(h)]
    except Exception:
        return ""
    if not main:
        return " (No visible FL Studio window found — launch FL Studio first.)"
    for _, name, _ in main:
        if "welcome" in name.lower():
            return f" (Detected blocking dialog '{name}' — dismiss it to enter the project.)"
    if state == "busy":
        return (
            f" ('{title}' does not react: FL Studio is busy, as while it loads a project or a "
            "large SoundFont. Wait and ask again; do not end it.)"
        )
    if state == "blocked":
        name = f" '{asking[0]}'" if asking else ""
        return f" (The dialog{name} is open in FL Studio and waits for the user.)"
    return f" (Visible FL window: '{title}'.)"


_PORT_LOCK = threading.Lock()
_WORKER_LOCK = threading.Lock()
_PORT_PROBE: tuple[Any, Any, int] | None = None
_PORTS_CLOSED = False

PROBE_TIMEOUT_S = 5.0
_MAX_PROBE_LINE = 262_144
_MAX_PROBE_STDERR = 4096
_EXIT_REAP_WAIT_S = 0.25
_GRACEFUL_EOF_WAIT_S = 0.2
_TERMINATE_WAIT_S = 0.5
_KILL_WAIT_S = 1.0


def _delete_probe(probe: tuple[Any, Any, int] | None) -> None:
    if probe is None:
        return
    mi, mo, _ = probe
    for client in (mi, mo):
        if client is not None:
            with contextlib.suppress(Exception):
                client.delete()


def _probe_command() -> list[str]:
    """Return child argv for macOS MIDI port discovery without entering UI or public CLI."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--midi-probe"]
    return [sys.executable, "-m", "fl_mcp._midi_probe"]


def _format_rc(rc: int | None) -> str:
    if rc is None:
        return "terminated"
    if rc < 0:
        return f"signal {-rc}"
    return f"exit {rc}"


def _readline_capped(stream: Any, limit: int) -> tuple[bytes, bool]:
    line = stream.readline(limit + 1)
    if not line:
        return b"", False
    if len(line) > limit:
        return line[:limit], True
    return line, False


class _ProbeWorker:
    """Persistent bounded subprocess wrapper for isolated macOS CoreMIDI port enumeration."""

    def __init__(
        self,
        cmd: list[str],
        *,
        popen_factory: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        self._proc = popen_factory(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
        )
        self._close_lock = threading.Lock()
        self._closed = False
        self._io_lock = threading.Lock()
        self._io_thread: threading.Thread | None = None
        self._stderr_lock = threading.Lock()
        self._stderr_buf = bytearray()
        self._stderr_thread: threading.Thread | None = None
        if self._proc.stderr is not None:
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr, name="fl-mcp-midi-probe-stderr", daemon=True
            )
            self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(1024)
                if not chunk:
                    break
                with self._stderr_lock:
                    self._stderr_buf.extend(chunk)
                    excess = len(self._stderr_buf) - _MAX_PROBE_STDERR
                    if excess > 0:
                        del self._stderr_buf[:excess]
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                stream.close()

    def stderr_tail(self) -> str:
        with self._stderr_lock:
            raw = bytes(self._stderr_buf)
        return raw.decode("utf-8", errors="replace").strip()

    def is_alive(self) -> bool:
        if self._closed:
            return False
        try:
            return self._proc.poll() is None
        except Exception:
            return False

    def _active_io_thread(self) -> threading.Thread | None:
        with self._io_lock:
            return self._io_thread

    def close(self, *, graceful: bool = False, wait_exit: bool = False) -> tuple[int | None, str]:
        with self._close_lock:
            if self._closed:
                return self._proc.poll(), self.stderr_tail()
            self._closed = True
            proc = self._proc
            io_thread = self._active_io_thread()
            rc = proc.poll()
            # When the worker closed its pipe on its own (e.g. native abort / os._exit), give OS
            # process teardown a brief bounded window before terminate() could overwrite its rc.
            if rc is None and wait_exit and io_thread is None:
                try:
                    rc = proc.wait(timeout=_EXIT_REAP_WAIT_S)
                except subprocess.TimeoutExpired:
                    rc = None
            # Only close stdin for graceful EOF when no I/O thread owns BufferedWriter's lock.
            if rc is None and graceful and io_thread is None:
                if proc.stdin is not None:
                    with contextlib.suppress(Exception):
                        proc.stdin.close()
                try:
                    rc = proc.wait(timeout=_GRACEFUL_EOF_WAIT_S)
                except subprocess.TimeoutExpired:
                    rc = None
            if rc is None:
                with contextlib.suppress(Exception):
                    proc.terminate()
                try:
                    rc = proc.wait(timeout=_TERMINATE_WAIT_S)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(Exception):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        rc = proc.wait(timeout=_KILL_WAIT_S)
            # Child is now stopped/reaped, so any blocked pipe write/read unblocks before close().
            io_thread = self._active_io_thread()
            if (
                io_thread is not None
                and io_thread is not threading.current_thread()
                and io_thread.is_alive()
            ):
                io_thread.join(timeout=0.5)
            io_busy = io_thread is not None and io_thread.is_alive()
            if not io_busy:
                if proc.stdin is not None:
                    with contextlib.suppress(Exception):
                        proc.stdin.close()
                if proc.stdout is not None:
                    with contextlib.suppress(Exception):
                        proc.stdout.close()
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=0.2)
            if proc.stderr is not None:
                with contextlib.suppress(Exception):
                    proc.stderr.close()
            return rc, self.stderr_tail()

    def query(self, api_name: str | None, timeout: float) -> tuple[list[str], list[str]] | None:
        """Send one list request under a bounded deadline; returns None if closed by shutdown."""
        if self._closed or _is_ports_closed():
            return None
        payload = (json.dumps({"api": api_name}) + "\n").encode("utf-8")
        done = threading.Event()
        result: dict[str, Any] = {"line": b"", "too_long": False, "exc": None}

        def _roundtrip() -> None:
            try:
                stdin, stdout = self._proc.stdin, self._proc.stdout
                if stdin is None or stdout is None:
                    raise OSError("MIDI port probe pipes are unavailable")
                stdin.write(payload)
                stdin.flush()
                line, too_long = _readline_capped(stdout, _MAX_PROBE_LINE)
                result["line"] = line
                result["too_long"] = too_long
            except BaseException as exc:
                result["exc"] = exc
            finally:
                with self._io_lock:
                    if self._io_thread is threading.current_thread():
                        self._io_thread = None
                done.set()

        io_thread = threading.Thread(target=_roundtrip, name="fl-mcp-midi-probe-io", daemon=True)
        with self._io_lock:
            self._io_thread = io_thread
        io_thread.start()
        finished = done.wait(timeout=max(0.01, float(timeout)))
        if not finished:
            rc, err = self.close()
            io_thread.join(timeout=0.2)
            if _is_ports_closed():
                return None
            detail = f": {err}" if err else ""
            raise OSError(
                f"MIDI port probe timed out after {timeout:.2f}s ({_format_rc(rc)}){detail}"
            )

        if self._closed or _is_ports_closed():
            self.close()
            return None

        if result["exc"] is not None or not result["line"]:
            rc, err = self.close(wait_exit=True)
            if _is_ports_closed():
                return None
            detail = f": {err}" if err else ""
            if rc is not None:
                raise OSError(f"MIDI port probe worker exited ({_format_rc(rc)}){detail}")
            exc = result["exc"]
            if exc is not None:
                raise OSError(f"MIDI port probe failed ({exc}){detail}") from exc
            raise OSError(f"MIDI port probe closed unexpectedly{detail}")

        if result["too_long"]:
            self.close()
            raise OSError(f"MIDI port probe response exceeded {_MAX_PROBE_LINE} bytes")

        try:
            data = json.loads(result["line"].decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self.close()
            raise OSError("MIDI port probe returned malformed JSON") from exc

        if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
            self.close()
            raise OSError("MIDI port probe returned invalid response envelope")

        if not data["ok"]:
            raise RuntimeError(str(data.get("error") or "MIDI port probe failed"))

        ins, outs = data.get("inputs"), data.get("outputs")
        if (
            not isinstance(ins, list)
            or not isinstance(outs, list)
            or not all(isinstance(x, str) for x in ins)
            or not all(isinstance(x, str) for x in outs)
        ):
            self.close()
            raise OSError("MIDI port probe returned malformed port list")
        return ins, outs


_PORT_WORKER: _ProbeWorker | None = None
_POPEN_FACTORY: Callable[..., Any] = subprocess.Popen


def _is_ports_closed() -> bool:
    with _WORKER_LOCK:
        return _PORTS_CLOSED


def _drop_worker(worker: _ProbeWorker, *, graceful: bool = False) -> None:
    global _PORT_WORKER
    with _WORKER_LOCK:
        if _PORT_WORKER is worker:
            _PORT_WORKER = None
    worker.close(graceful=graceful)


def _get_or_spawn_worker() -> _ProbeWorker | None:
    global _PORT_WORKER
    stale: _ProbeWorker | None = None
    with _WORKER_LOCK:
        if _PORTS_CLOSED:
            return None
        if _PORT_WORKER is not None:
            if _PORT_WORKER.is_alive():
                return _PORT_WORKER
            stale, _PORT_WORKER = _PORT_WORKER, None
    if stale is not None:
        stale.close()

    worker = _ProbeWorker(_probe_command(), popen_factory=_POPEN_FACTORY)
    with _WORKER_LOCK:
        if _PORTS_CLOSED:
            discard = worker
        else:
            _PORT_WORKER = worker
            return worker
    discard.close()
    return None


def _list_ports_isolated(api_name: str | None) -> tuple[list[str], list[str]]:
    # OS process creation (Popen) is synchronous and may not be interruptible inside the kernel,
    # but elapsed spawn time is deducted from PROBE_TIMEOUT_S and late post-shutdown spawns are
    # reaped immediately under _WORKER_LOCK.
    deadline = time.monotonic() + PROBE_TIMEOUT_S
    worker = _get_or_spawn_worker()
    if worker is None:
        return [], []
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        _drop_worker(worker)
        raise OSError(f"MIDI port probe timed out after {PROBE_TIMEOUT_S:.2f}s during startup")
    try:
        res = worker.query(api_name, timeout=remaining)
    except OSError:
        _drop_worker(worker)
        raise
    if res is None:
        _drop_worker(worker)
        return [], []
    return res


def _close_port_probe() -> None:
    global _PORT_PROBE, _PORT_WORKER, _PORTS_CLOSED
    with _WORKER_LOCK:
        _PORTS_CLOSED = True
        worker, _PORT_WORKER = _PORT_WORKER, None
    if worker is not None:
        worker.close(graceful=True)
    if _PORT_LOCK.acquire(timeout=0.5):
        try:
            probe, _PORT_PROBE = _PORT_PROBE, None
            _delete_probe(probe)
        finally:
            _PORT_LOCK.release()


def _reset_port_probe() -> None:
    global _PORT_PROBE, _PORT_WORKER, _PORTS_CLOSED
    with _WORKER_LOCK:
        worker, _PORT_WORKER = _PORT_WORKER, None
        _PORTS_CLOSED = False
    if worker is not None:
        worker.close()
    with _PORT_LOCK:
        probe, _PORT_PROBE = _PORT_PROBE, None
        _delete_probe(probe)


atexit.register(_close_port_probe)


def _use_reused_rtmidi(mido_mod: Any) -> bool:
    backend = getattr(mido_mod, "backend", None)
    if backend is None or getattr(backend, "name", None) != "mido.backends.rtmidi":
        return False
    return getattr(mido_mod, "get_output_names", None) == getattr(
        backend, "get_output_names", None
    ) and getattr(mido_mod, "get_input_names", None) == getattr(backend, "get_input_names", None)


def list_ports() -> tuple[list[str], list[str]]:
    """Return (inputs, outputs) serialized across threads.

    On macOS with the unpatched ``mido.backends.rtmidi`` backend, enumeration runs inside a
    bounded persistent helper subprocess so any native abort in RtMidi 5.0.0's ``throw()``-marked
    CoreMIDI singleton initializer cannot terminate the parent service. On other platforms, one
    ``rtmidi.MidiIn``/``MidiOut`` probe pair is reused in-process under ``_PORT_LOCK``.
    """
    global _PORT_PROBE
    with _PORT_LOCK:
        if _is_ports_closed():
            return [], []
        import mido

        if not _use_reused_rtmidi(mido):
            outs = list(mido.get_output_names())
            ins = list(mido.get_input_names())
            return ins, outs

        api_name = getattr(mido.backend, "api", None)
        if sys.platform == "darwin":
            return _list_ports_isolated(api_name)

        import rtmidi

        rtapi = _midi_probe.resolve_rtapi(rtmidi, api_name)
        if _PORT_PROBE is None or _PORT_PROBE[2] != rtapi:
            old, _PORT_PROBE = _PORT_PROBE, None
            _delete_probe(old)
            mi = rtmidi.MidiIn(rtapi=rtapi)
            try:
                mo = rtmidi.MidiOut(rtapi=rtapi)
            except Exception:
                with contextlib.suppress(Exception):
                    mi.delete()
                raise
            _PORT_PROBE = (mi, mo, rtapi)

        mi, mo, _ = _PORT_PROBE
        try:
            ins = list(mi.get_ports())
            outs = list(mo.get_ports())
            return ins, outs
        except Exception:
            old, _PORT_PROBE = _PORT_PROBE, None
            _delete_probe(old)
            raise


def _close_weak(ref: "weakref.ReferenceType[Bridge]") -> None:
    obj = ref()
    if obj is not None:
        obj.close()


class Bridge:
    """Request/response channel to FL Studio, shared by threads and by other processes: one
    request in flight at a time."""

    echo_gap = True  # False where the answer does not come back to FL (the test loopback)

    @staticmethod
    def _absent() -> bool:
        """No FL Studio runs here, so no answer can come. Only Windows tells for sure."""
        from fl_mcp import install

        return sys.platform == "win32" and not install.is_fl_running()

    def __init__(self, port: str | None = None, timeout: float | None = None) -> None:
        self.port = port or os.environ.get("FL_MCP_PORT") or DEFAULT_PORT
        self.timeout = timeout or _env_float("FL_MCP_TIMEOUT", 2.5)
        self.info: dict[str, Any] | None = None
        self.box: str | None = None  # the FL script's folder, when it can exchange files
        self._sum = "s"
        self._lock = threading.Lock()
        self._turn: locks.PortTurn | None = None
        self._frames: queue.Queue[tuple[int, bytes | None]] = queue.Queue()
        self._dec = Decoder()
        self._fid = random.randint(1, 127)
        self._in: Any = None
        self._out: Any = None
        self._cooldown_until: float = 0.0
        atexit.register(_close_weak, weakref.ref(self))

    # -- MIDI I/O (replaced by an in-memory loopback in tests)

    def _open(self) -> None:
        if self._out is not None:
            return
        self._turn = self._turn or locks.PortTurn(self.port)
        try:
            import mido

            ins, outs = list_ports()
        except Exception as exc:
            raise FLError(f"MIDI backend unavailable: {exc}. {_midi_fix()}") from exc
        out_name, in_name = find_port(outs, self.port), find_port(ins, self.port)
        try:
            if out_name and in_name:
                self._out = mido.open_output(out_name)
                self._in = mido.open_input(in_name, callback=self._on_msg)
            elif sys.platform == "win32":
                raise FLError(
                    f"MIDI port '{self.port}' not found (inputs: {ins}, outputs: {outs}). "
                    f"Create a loopMIDI port named '{self.port}', then restart FL Studio."
                )
            else:
                log.warning("no '%s' port; creating a virtual one (FL must rescan MIDI)", self.port)
                self._out = mido.open_output(self.port, virtual=True)
                self._in = mido.open_input(self.port, virtual=True, callback=self._on_msg)
        except FLError:
            raise
        except Exception as exc:
            self.close()
            raise FLError(f"cannot open MIDI port '{self.port}': {exc}") from exc

    def _send(self, pairs: list[tuple[int, int]]) -> None:
        import mido

        try:
            for cc, value in pairs:
                self._out.send(
                    mido.Message("control_change", channel=REQ_CH, control=cc, value=value)
                )
        except Exception as exc:
            self.close()
            raise FLError(f"MIDI send failed ({exc}); reconnecting on the next call") from exc

    def close(self) -> None:
        for port in (self._in, self._out):
            try:
                if port is not None:
                    port.close()
            except Exception:
                pass
        self._in = self._out = None
        self.info = None
        self.box = None
        self._cooldown_until = 0.0

    def _on_msg(self, msg: Any) -> None:
        if msg.type == "control_change" and msg.channel == RES_CH:
            self._on_cc(msg.control, msg.value)

    def _on_cc(self, cc: int, value: int) -> None:
        done = self._dec.feed(cc, value)
        if done:
            if self._frames.qsize() >= FRAMES_KEPT:  # answers to other processes, heard while idle
                with contextlib.suppress(queue.Empty):
                    self._frames.get_nowait()
            self._frames.put(done)

    # -- requests

    @staticmethod
    def _log_midi(**kwargs: Any) -> None:
        from fl_mcp import telemetry

        telemetry.record_midi(**kwargs)

    def _use_box(self, info: dict[str, Any]) -> None:
        """Exchange files only in a folder that holds the FL script, or one named by FL_MCP_BOX."""
        box, want = info.get("box"), os.environ.get("FL_MCP_BOX", "").strip()
        self.box = None
        self._sum = "c" if info.get("sum") == "c" else "s"
        if not isinstance(box, str) or want == "0":
            return
        box = str(wine.from_fl(box))
        if not os.path.isdir(box):
            return
        box = os.path.abspath(box)
        named = bool(want) and os.path.normcase(os.path.abspath(want)) == os.path.normcase(box)
        if named or os.path.isfile(os.path.join(box, "device_FLMCP.py")):
            self.box = box

    def _pack(self, req: dict[str, Any]) -> bytes:
        """The MIDI payload for a request: the request itself, or a pointer to it as a file."""
        if self.box is None:
            return dumps(req)
        payload = dumps({**req, "fb": 1})
        if BOX_MIN < len(payload) <= BOX_MAX:
            try:
                with open(os.path.join(self.box, BOX_IN), "wb") as fh:
                    fh.write(payload)
                return dumps({"o": "box", "n": len(payload), "d": digest(payload, self._sum)})
            except OSError:
                pass
        return payload

    def _unbox(self, ref: Any) -> tuple[dict[str, Any], int] | None:
        try:
            with open(os.path.join(self.box or "", BOX_OUT), "rb") as fh:
                raw = fh.read(BOX_MAX + 1)
            if [len(raw), *digest(raw, ref[1])] == list(ref):
                return json.loads(raw), len(raw)
        except (OSError, ValueError, IndexError, TypeError):
            pass
        return None

    def call(
        self, req: dict[str, Any], timeout: float | None = None, *, quiet: bool = False
    ) -> Any:
        """FL's answer to a request. A `quiet` one is in the traffic log only when it fails."""
        payload = dumps(req)
        base = {
            "op": str(req.get("o") or "?"),
            "fid": 0,
            "req": req,
            "tx_bytes": len(payload),
            "tx_frames": 0,
            "rx_bytes": 0,
            "rx_frames": 0,
            "attempts": 0,
            "ms": 0.0,
            "ok": False,
        }
        with self._lock:
            self._open()
            with self._port(base):
                if self.info is None and req.get("o") != "ping":
                    self.info = self._roundtrip(dumps({"o": "ping"}), timeout)
                    self._use_box(self.info)
                    if msg := _misfit(self.info):
                        self.info = None
                        self._log_midi(**base, error=msg)
                        raise FLError(msg)
                packed = self._pack(req)
                if len(packed) > MAX_REQ:
                    msg = f"request too large ({len(payload)} bytes, max {MAX_REQ}); split it"
                    self._log_midi(**base, error=msg)
                    raise FLError(msg)
                return self._roundtrip(packed, timeout, quiet)

    @contextlib.contextmanager
    def _port(self, base: dict[str, Any]) -> Iterator[None]:
        """Keep other processes off the port for one call, and go on from where they left it."""
        if self._turn is None:  # the test loopback
            yield
            return
        try:
            with self._turn(TURN_S) as state:
                if state is None:
                    yield
                    return
                self._fid = state["frame"] or self._fid
                quiet = min(state["quiet_until"], time.perf_counter() + ECHO_GAP_MAX)
                self._cooldown_until = max(self._cooldown_until, quiet)
                try:
                    yield
                finally:
                    state.update(quiet_until=self._cooldown_until, frame=self._fid)
        except locks.Held as exc:
            msg = (
                f"MIDI port '{self.port}' is busy: another FL-MCP process (id {exc}) has held it "
                f"for {TURN_S:.0f} s. Try again, or end that process."
            )
            self._log_midi(**base, error=msg)
            raise FLError(msg) from None

    def _roundtrip(self, payload: bytes, timeout: float | None, quiet: bool = False) -> Any:
        wait = timeout or self.timeout
        self._fid = self._fid % 127 + 1
        fid = self._fid
        started = time.perf_counter()
        attempts = tx_frames = rx_bytes = rx_frames = 0
        op = "?"
        req_meta: Any = payload
        try:
            parsed = json.loads(payload)
            req_meta = parsed
            if isinstance(parsed, dict):
                op = str(parsed.get("o") or "?")
        except ValueError:
            pass

        def finish(*, ok: bool, error: str = "", res: Any = None) -> None:
            if ok and quiet:
                return
            self._log_midi(
                op=op,
                fid=fid,
                req=req_meta,
                tx_bytes=len(payload),
                tx_frames=tx_frames,
                rx_bytes=rx_bytes,
                rx_frames=rx_frames,
                attempts=attempts,
                ms=(time.perf_counter() - started) * 1000,
                ok=ok,
                error=error,
                res=res,
            )

        absent = None  # not looked yet
        for _ in range(2):
            if absent:
                break
            attempts += 1
            while not self._frames.empty():
                self._frames.get_nowait()
            # FL Studio emits large replies (e.g. list patterns/plugins) as ~2k CC frames back
            # to back; pausing briefly prevents the next TX burst from colliding on loopback.
            # perf_counter: before Python 3.13 monotonic() moves in 15.6 ms steps on Windows,
            # which is longer than most of these pauses
            gap = self._cooldown_until - time.perf_counter()
            if gap > 0:
                time.sleep(gap)
            self._cooldown_until = 0.0
            pairs = encode(fid, payload)
            tx_frames += len(pairs)
            self._send(pairs)
            end = time.monotonic() + wait
            while (left := end - time.monotonic()) > 0:
                try:
                    got, data = self._frames.get(
                        timeout=min(left, ABSENT_S) if absent is None else left
                    )
                except queue.Empty:
                    if absent is None:
                        absent = self._absent()
                    if absent:
                        break
                    continue
                if got != fid:
                    continue
                if data is None:
                    break
                rx_bytes = len(data)
                rx_frames += rx_bytes + 3
                if self.echo_gap:
                    gap = max(ECHO_GAP_MIN, (rx_bytes + 3) * ECHO_GAP_PER_CC)
                    self._cooldown_until = time.perf_counter() + min(ECHO_GAP_MAX, gap)
                try:
                    res = json.loads(data)
                except ValueError:
                    break  # not an answer: send the frame once more
                if res.get("ok") and "box" in res:
                    boxed = self._unbox(res["box"])
                    if boxed is None:
                        self.box = None  # files stopped working: the rest of the session uses MIDI
                        finish(ok=False, error="file answer unreadable, asking again over MIDI")
                        return self._roundtrip(dumps({"o": "again"}), timeout, quiet)
                    res, rx_bytes = boxed
                if res.get("ok"):
                    result = res.get("r")
                    finish(ok=True, res=result)
                    return result
                if res.get("e") == "bad frame":
                    break
                msg = str(res.get("e") or "unknown FL Studio error")
                finish(ok=False, error=msg)
                raise FLError(msg)
        if absent:
            msg = (
                "No answer from FL Studio: it is not running, so nothing was changed. Start it, "
                "open the project and call again. Files need no FL: fl_produce (make, flp, score, "
                "arrange, midi, diff), fl_audio, fl_library and fl_api."
            )
            finish(ok=False, error=msg)
            raise FLError(msg)
        hint = _fl_window_hint()
        msg = (
            f"No answer from FL Studio on MIDI port '{self.port}'.{hint} Check: FL Studio is "
            "running and not blocked by a dialog; Options > MIDI settings has the port enabled "
            "as input with controller type 'FL MCP' and as output with the same port number; the "
            "script is installed (`fl-mcp install`). Run `fl-mcp doctor` for details."
        )
        finish(ok=False, error=msg)
        raise FLError(msg)
