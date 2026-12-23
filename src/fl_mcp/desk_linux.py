"""Linux desktop backend for FL Studio under Wine: an X11 session, through xdotool and xprop.

Under Wine every window of FL Studio, its dialogs and its menus too, is an X window whose class is
the program's name (fl64.exe). ImageMagick's `import` takes the pictures. Wayland lets no program
see or steer the window of another, so there the reason is given instead."""

import contextlib
import ctypes
import os
import re
import shutil
import struct
import subprocess
import time
from collections.abc import Callable
from typing import Any

from fl_mcp import wine
from fl_mcp.desk import Backend, Combo, DeskError, Win, run_from_menu

KEYS = {
    "enter": "Return", "escape": "Escape", "tab": "Tab", "space": "space",
    "backspace": "BackSpace", "delete": "Delete", "insert": "Insert", "home": "Home",
    "end": "End", "pageup": "Prior", "pagedown": "Next", "left": "Left", "right": "Right",
    "up": "Up", "down": "Down", **{f"f{i}": f"F{i}" for i in range(1, 13)},
}  # fmt: skip
WHEEL_UP, WHEEL_DOWN = "4", "5"
ENLARGE = 3  # menu text is too small for tesseract as it is
# the arrow and the wrench in the piano roll's own window; FL Studio draws no title bar in it
SPOTS = ((17, 15), (22, 44), (48, 44))


def blockers() -> list[str]:
    """Why the desktop cannot be used at all, with what to do about it."""
    kind = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if kind == "wayland" or (os.environ.get("WAYLAND_DISPLAY") and kind != "x11"):
        return [
            "this is a Wayland session, and Wayland lets no program see, click or type in the "
            "window of another. Log out and choose the X11 (Xorg) session on the login screen"
        ]
    if not os.environ.get("DISPLAY"):
        return [
            "DISPLAY is not set, so there is no X11 screen: start the server from the desktop "
            "session, or give it DISPLAY=:0"
        ]
    missing = [name for name in ("xdotool", "xprop") if not shutil.which(name)]
    if missing:
        return [f"{' and '.join(missing)} not found: {wine.install_hint(*missing)}"]
    return []


def _run(*cmd: str, timeout: float = 10.0) -> bytes:
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise DeskError(f"{cmd[0]} not found: {wine.install_hint(cmd[0])}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeskError(f"{cmd[0]} failed: {exc}") from None
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", "replace").strip()
        raise DeskError(f"{' '.join(cmd[:2])}: {said or f'exit code {done.returncode}'}")
    return done.stdout


def _text(*cmd: str, timeout: float = 10.0) -> str:
    return _run(*cmd, timeout=timeout).decode("utf-8", "replace")


def _shell(text: str) -> dict[str, int]:
    """The X=10 lines that xdotool prints with --shell."""
    return {k: int(v) for k, v in re.findall(r"^([A-Z]+)=(-?\d+)$", text, re.MULTILINE)}


def _ask_x(question: Callable[[Any, Any], Any]) -> Any:
    """Ask the X server what no command line tool tells; None when that is not possible."""
    try:
        x = ctypes.CDLL("libX11.so.6")
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = x.XOpenDisplay(None)
    except (OSError, AttributeError):
        return None
    if not display:
        return None
    try:
        return question(x, display)
    except (OSError, AttributeError):
        return None
    finally:
        x.XCloseDisplay(display)


def _composited(x: Any, display: Any) -> bool:
    """Whether windows are drawn apart from each other, so a covered one is still whole."""
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x.XGetSelectionOwner.restype = ctypes.c_ulong
    return bool(x.XGetSelectionOwner(display, x.XInternAtom(display, b"_NET_WM_CM_S0", 0)))


class _ScreenSaverInfo(ctypes.Structure):
    _fields_ = [
        ("window", ctypes.c_ulong),
        ("state", ctypes.c_int),
        ("kind", ctypes.c_int),
        ("til_or_since", ctypes.c_ulong),
        ("idle", ctypes.c_ulong),
        ("event_mask", ctypes.c_ulong),
    ]


def _idle_ms(x: Any, display: Any) -> int | None:
    xss = ctypes.CDLL("libXss.so.1")
    xss.XScreenSaverQueryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_ScreenSaverInfo),
    ]
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    info = _ScreenSaverInfo()
    root = x.XDefaultRootWindow(display)
    return info.idle if xss.XScreenSaverQueryInfo(display, root, ctypes.byref(info)) else None


def _keysym(key: str) -> str:
    if key in KEYS:
        return KEYS[key]
    return key if key.isascii() and key.isalnum() else f"U{ord(key):04X}"


class X11Backend(Backend):
    name = "x11"

    def __init__(self) -> None:
        if why := blockers():
            raise DeskError(f"desktop control is not available: {why[0]}")

    def problems(self) -> list[str]:
        out = []
        for tool, what in (
            ("import", "no pictures of the screen"),
            ("tesseract", "the piano roll script has to be started by hand once"),
        ):
            if not shutil.which(tool):
                out.append(f"{tool} not found, so {what}: {wine.install_hint(tool)}")
        if self.idle_seconds() is None:
            hint = wine.install_hint("xprintidle")
            out.append(f"polite mode cannot tell whether you are at the keyboard: {hint}")
        return out

    # -- windows

    def _ids(self) -> list[int]:
        """The windows of the window manager, the front one first."""
        text = _text("xprop", "-root", "_NET_CLIENT_LIST_STACKING")
        found = [int(n, 16) for n in re.findall(r"0x[0-9a-f]+", text)]
        if found:
            return found[::-1]
        with contextlib.suppress(DeskError):  # without a window manager; it fails on no match
            text = _text("xdotool", "search", "--onlyvisible", "--name", ".+")
            return [int(n) for n in text.split()]
        return []

    def _look(self, handle: int) -> tuple[Win, bool] | None:
        """(window, whether it is minimized); None when it has gone."""
        try:
            about = _text("xprop", "-id", str(handle), "WM_CLASS", "_NET_WM_STATE")
            ask = ("getwindowname", str(handle), "getwindowgeometry", "--shell", str(handle))
            text = _text("xdotool", *ask)
        except DeskError:
            return None
        title, _, shape = text.partition("\nWINDOW=")
        at = _shell(shape)
        if not {"X", "Y", "WIDTH", "HEIGHT"} <= at.keys():
            return None
        m = re.search(r'^WM_CLASS\(\w+\) = "(?:[^"\\]|\\.)*", "((?:[^"\\]|\\.)*)"', about, re.M)
        rect = (at["X"], at["Y"], at["WIDTH"], at["HEIGHT"])
        return Win(handle, title, rect, m[1] if m else ""), "_NET_WM_STATE_HIDDEN" in about

    def windows(self) -> list[Win]:
        return [seen[0] for handle in self._ids() if (seen := self._look(handle))]

    def popups(self, program: str) -> list[Win]:
        """The program's menus and other windows the window manager does not handle, top first."""
        managed = set(self._ids())
        try:
            text = _text("xdotool", "search", "--onlyvisible", "--class", f"^{re.escape(program)}$")
        except DeskError:
            return []
        fresh = [self._look(int(n)) for n in reversed(text.split()) if int(n) not in managed]
        return [seen[0] for seen in fresh if seen and min(seen[0].rect[2:]) >= 20]

    def menus(self, fl: Win) -> list[Win]:
        return self.popups(fl.process)

    def foreground(self) -> Win | None:
        for ask in ("getactivewindow", "getwindowfocus"):  # the second without a window manager
            with contextlib.suppress(DeskError, ValueError):
                seen = self._look(int(_text("xdotool", ask)))
                if seen:
                    return seen[0]
        return None

    def focus(self, win: Win) -> bool:
        ways = [["xdotool", "windowactivate", "--sync", str(win.handle)]]
        if shutil.which("wmctrl"):
            ways.append(["wmctrl", "-i", "-a", hex(win.handle)])
        ways.append(["xdotool", "windowraise", str(win.handle), "windowfocus", str(win.handle)])
        for way in ways:
            with contextlib.suppress(DeskError):  # --sync waits for good when it is refused
                _run(*way, timeout=3.0)
            front = self.foreground()
            if front is not None and front.handle == win.handle:
                return True
        return False

    def send_to_back(self, win: Win) -> None:
        with contextlib.suppress(DeskError):
            _run("xdotool", "windowlower", str(win.handle))

    # -- seeing

    def cursor(self) -> tuple[int, int]:
        at = _shell(_text("xdotool", "getmouselocation", "--shell"))
        return at["X"], at["Y"]

    def screen(self) -> tuple[int, int, int, int]:
        width, height = _text("xdotool", "getdisplaygeometry").split()
        return 0, 0, int(width), int(height)

    def idle_seconds(self) -> float | None:
        ms: int | None = None
        if shutil.which("xprintidle"):
            with contextlib.suppress(DeskError, ValueError):
                ms = int(_text("xprintidle"))
        if ms is None:
            ms = _ask_x(_idle_ms)
        return None if ms is None else round(ms / 1000.0, 2)

    def _grab(self, *where: str, resize: str) -> tuple[bytes, int, int]:
        data = _run("import", "-silent", *where, "-resize", resize, "png24:-", timeout=20.0)
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise DeskError("import gave no picture of the screen")
        width, height = struct.unpack(">II", data[16:24])
        return data, width, height

    def capture(self, rect: tuple[int, int, int, int], max_width: int) -> tuple[bytes, int, int]:
        x, y, w, h = rect
        part = ("-window", "root", "-crop", f"{w}x{h}+{x}+{y}", "+repage")
        return self._grab(*part, resize=f"{max_width}x>")

    def _covered(self, win: Win) -> bool:
        x, y, w, h = win.rect
        for handle in self._ids():
            if handle == win.handle:
                return False
            seen = self._look(handle)
            if seen and not seen[1]:
                x2, y2, w2, h2 = seen[0].rect
                if x < x2 + w2 and x2 < x + w and y < y2 + h2 and y2 < y + h:
                    return True
        return True

    def capture_window(
        self, win: Win, max_width: int, *, allow_unminimize: bool = False
    ) -> tuple[bytes, int, int] | None:
        seen = self._look(win.handle)
        if seen is None or seen[1] or not shutil.which("import"):
            return None
        if not _ask_x(_composited) and self._covered(win):
            return None
        return self._grab("-window", str(win.handle), resize=f"{max_width}x>")

    def ocr_window(self, win: Win) -> list[dict[str, Any]]:
        """The words in a window, with their places in it."""
        png, _, _ = self._grab("-window", str(win.handle), resize=f"{ENLARGE * 100}%")
        try:
            done = subprocess.run(
                ["tesseract", "stdin", "stdout", "--psm", "11", "tsv"],
                input=png,
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        words, lines = [], {}
        for row in done.stdout.decode("utf-8", "replace").splitlines()[1:]:
            cells = row.split("\t")
            if len(cells) == 12 and cells[0] == "5" and cells[11].strip():
                line = tuple(cells[2:5])  # block, paragraph, line
                lines[line] = f"{lines.get(line, '')} {cells[11]}".strip()
                x, y, w, h = (int(c) // ENLARGE for c in cells[6:10])
                words.append({"text": cells[11], "line": line, "x": x, "y": y, "w": w, "h": h})
        return [{**word, "line": lines[word["line"]]} for word in words]

    # -- acting

    def key(self, combo: Combo) -> None:
        _run("xdotool", "key", "--delay", "20", "+".join((*combo.mods, _keysym(combo.key))))

    def type(self, text: str) -> None:
        _run("xdotool", "type", "--delay", "12", "--", text, timeout=30.0)

    def mouse(
        self,
        kind: str,
        x: int,
        y: int,
        x2: int | None = None,
        y2: int | None = None,
        amount: int = 0,
    ) -> None:
        there = ["mousemove", str(x), str(y)]
        if kind == "move":
            act = []
        elif kind in ("click", "right"):
            act = ["click", "3" if kind == "right" else "1"]
        elif kind == "double":
            act = ["click", "--repeat", "2", "--delay", "60", "1"]
        elif kind == "scroll":
            wheel = WHEEL_UP if amount > 0 else WHEEL_DOWN
            act = ["click", "--repeat", str(abs(amount)), "--delay", "20", wheel] if amount else []
        elif kind == "drag" and x2 is not None and y2 is not None:
            act = ["mousedown", "1"]
            for i in range(1, 11):
                act += ["sleep", "0.015", "mousemove"]
                act += [str(x + (x2 - x) * i // 10), str(y + (y2 - y) * i // 10)]
            act += ["mouseup", "1"]
        else:
            raise DeskError(f"unknown mouse action '{kind}'")
        try:
            _run("xdotool", *there, "sleep", "0.04", *act)
        except DeskError:
            if kind == "drag":
                with contextlib.suppress(DeskError):
                    _run("xdotool", "mouseup", "1")
            raise

    def arm_piano_roll_script(self, script_name: str = "FL MCP", win: Win | None = None) -> bool:
        """Start the script from the menu of the piano roll, which has to be a window of its own:
        inside FL Studio's main window the place of its menu is not known."""
        if win is None or not win.title.startswith("Piano roll") or not shutil.which("tesseract"):
            return False
        return run_from_menu(
            self, win, script_name, SPOTS, lambda: self.popups(win.process), self.ocr_window
        )


def answer_menu(*, accept: bool) -> bool:
    """Take the first entry of the menu FL Studio has open, or close the menu. Keys reach it only
    while FL Studio is in front, so stealth mode has no way to do this."""
    from fl_mcp import desk

    if desk.mode() not in ("polite", "foreground"):
        return not accept
    screen = desk.get()
    fl = screen.find_fl()
    backend = screen.backend
    if fl is None or not isinstance(backend, X11Backend):
        return not accept
    menus: list[Win] = []
    for _ in range(10 if accept else 1):
        if menus := backend.popups(fl.process):
            break
        time.sleep(0.06)
    if not menus:
        return not accept
    front = backend.foreground()
    if front is None or not screen.is_fl(front):
        return False
    for key in ("home", "enter") if accept else ("escape",):
        backend.key(Combo((), key))
        time.sleep(0.05)
    for _ in range(90 if accept else 6):  # FL Studio keeps the menu until the plugin has loaded
        time.sleep(0.5 if accept else 0.05)
        if menus[0].handle not in {w.handle for w in backend.popups(fl.process)}:
            return True
    return False
