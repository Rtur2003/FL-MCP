"""macOS desktop backend. CoreGraphics moves the mouse, types and tells which windows there are,
System Events raises them and presses shortcuts, screencapture takes the pictures, and Vision reads
the words in them. All of it comes with macOS.

macOS wants two permissions for the app that runs the server (Claude, or the terminal). Without
Accessibility it drops the input and says nothing, and without Screen Recording it hands out
pictures with no windows in them, so both are looked up first."""

import contextlib
import ctypes
import json
import re
import struct
import subprocess
import tempfile
import time
from functools import cache
from pathlib import Path
from typing import Any

from fl_mcp.desk import Backend, Combo, DeskError, Win, run_from_menu

APP = "FL Studio"
_APP_NAMES = re.compile(r"FL Studio( \d+)?|OsxFL", re.IGNORECASE)
KEYCODES = {
    "enter": 36, "escape": 53, "tab": 48, "space": 49, "backspace": 51, "delete": 117,
    "insert": 114, "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "left": 123,
    "right": 124, "down": 125, "up": 126, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96,
    "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}  # fmt: skip
# the letters by place on the keyboard, right on the QWERTY layouts below only
LETTERS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35,
    "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
}  # fmt: skip
QWERTY = re.compile(r"com\.apple\.keylayout\.(US|ABC|USInternational-PC|British|Australian)")
MODS = {"ctrl": "control down", "alt": "option down", "shift": "shift down", "cmd": "command down"}
FLAGS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000}
MOVED, DRAGGED = 5, 6
BUTTONS = {"left": (1, 2, 0), "right": (3, 4, 1)}  # event for down, for up, button
CLICK_STATE = 1  # the event field that tells a double click from two single ones
# macOS's own three window buttons sit in the corner, so the menu is looked for below them
SPOTS = ((22, 44), (48, 44))

_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_"
NO_INPUT = (
    "macOS does not let this app click or type yet: switch it on in System Settings > Privacy & "
    f'Security > Accessibility (open "{_SETTINGS}Accessibility"), then start it again'
)
NO_PICTURE = (
    "macOS does not let this app see other windows yet: switch it on in System Settings > Privacy "
    f'& Security > Screen Recording (open "{_SETTINGS}ScreenCapture"), then start it again'
)

# windows on screen, the front one first, and the app in front
LOOK = """
ObjC.import('AppKit');
ObjC.import('CoreGraphics');
function run() {
  const raw = $.CGWindowListCopyWindowInfo(17, 0);
  let all;
  try {
    all = ObjC.deepUnwrap(ObjC.castRefToObject(raw));
  } catch (e) {
    all = ObjC.deepUnwrap(raw);
  }
  const front = $.NSWorkspace.sharedWorkspace.frontmostApplication;
  return JSON.stringify({
    front: front.isNil() ? null : [front.processIdentifier, ObjC.unwrap(front.localizedName)],
    windows: (all || []).filter(w => w.kCGWindowBounds).map(w => {
      const b = w.kCGWindowBounds;
      return [w.kCGWindowNumber, w.kCGWindowOwnerPID, w.kCGWindowOwnerName || '',
              w.kCGWindowName || '', w.kCGWindowLayer, b.X, b.Y, b.Width, b.Height];
    })
  });
}
"""
# lines of text in a picture: [text, left, bottom, width, height] in parts of its size
READ = """
ObjC.import('Vision');
function run(argv) {
  const request = $.VNRecognizeTextRequest.alloc.init;
  request.setRecognitionLevel(0);
  request.setUsesLanguageCorrection(false);
  const url = $.NSURL.fileURLWithPath(argv[0]);
  const handler = $.VNImageRequestHandler.alloc.initWithURLOptions(url, $({}));
  handler.performRequestsError($([request]), null);
  const found = request.results;
  return JSON.stringify(found.isNil() ? [] : found.js.map(line => {
    const b = line.boundingBox;
    return [line.topCandidates(1).objectAtIndex(0).string.js,
            b.origin.x, b.origin.y, b.size.width, b.size.height];
  }));
}
"""
# every window FL Studio has, minimized ones too
LIST_WINDOWS = """
on run argv
  set found to ""
  tell application "System Events"
    repeat with p in (application processes whose name is "FL Studio" or name is "OsxFL")
      set thePid to unix id of p
      repeat with w in windows of p
        set {x, y} to position of w
        set {wide, high} to size of w
        set box to "|" & x & "|" & y & "|" & wide & "|" & high
        set found to found & (name of w) & box & "|" & thePid & linefeed
      end repeat
    end repeat
  end tell
  return found
end run
"""
RAISE = """
on run argv
  tell application "System Events"
    set p to first application process whose unix id is ((item 1 of argv) as integer)
    repeat with w in windows of p
      if name of w is (item 2 of argv) then
        try
          set value of attribute "AXMinimized" of w to false
        end try
        perform action "AXRaise" of w
        exit repeat
      end if
    end repeat
    set frontmost of p to true
  end tell
end run
"""
RUN_FROM_MENU_BAR = """
on run argv
  set theScript to item 2 of argv
  tell application "System Events"
    set p to first application process whose unix id is ((item 1 of argv) as integer)
    set frontmost of p to true
    repeat with mb in menu bar items of menu bar 1 of p
      try
        set m1 to menu 1 of mb
        if exists menu item "Scripting" of m1 then
          click menu item theScript of menu 1 of menu item "Scripting" of m1
          return "ok"
        end if
        if exists menu item "Tools" of m1 then
          set tm to menu 1 of menu item "Tools" of m1
          if exists menu item "Scripting" of tm then
            click menu item theScript of menu 1 of menu item "Scripting" of tm
            return "ok"
          end if
        end if
      end try
    end repeat
  end tell
  return "miss"
end run
"""


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("width", ctypes.c_double), ("height", ctypes.c_double)]


@cache
def _quartz() -> Any:
    lib = ctypes.CDLL(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
    )
    ref, u16, u32, i32 = ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int32
    for name, result, args in (
        ("CGEventCreate", ref, [ref]),
        ("CGEventGetLocation", CGPoint, [ref]),
        ("CGEventCreateMouseEvent", ref, [ref, u32, CGPoint, u32]),
        ("CGEventCreateScrollWheelEvent2", ref, [ref, u32, u32, i32, i32, i32]),
        ("CGEventCreateKeyboardEvent", ref, [ref, u16, ctypes.c_bool]),
        ("CGEventKeyboardSetUnicodeString", None, [ref, ctypes.c_ulong, ctypes.POINTER(u16)]),
        ("CGEventSetIntegerValueField", None, [ref, u32, ctypes.c_int64]),
        ("CGEventSetFlags", None, [ref, ctypes.c_uint64]),
        ("CGEventPost", None, [u32, ref]),
        ("CGEventPostToPid", None, [i32, ref]),
        ("CGEventSourceSecondsSinceLastEventType", ctypes.c_double, [i32, u32]),
        ("CGGetActiveDisplayList", i32, [u32, ctypes.POINTER(u32), ctypes.POINTER(u32)]),
        ("CGDisplayBounds", CGRect, [u32]),
        ("CGPreflightScreenCaptureAccess", ctypes.c_bool, []),
        ("AXIsProcessTrusted", ctypes.c_bool, []),
        ("CFRelease", None, [ref]),
    ):
        if fn := getattr(lib, name, None):
            fn.restype, fn.argtypes = result, args
    return lib


def _may_see() -> bool:
    """macOS 10.15 brought the Screen Recording permission, and the question for it."""
    ask = getattr(_quartz(), "CGPreflightScreenCaptureAccess", None)
    return ask is None or ask()


def _run(cmd: list[str], timeout: float = 15.0) -> str:
    try:
        done = subprocess.run(
            cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeskError(f"{cmd[0]} failed: {exc}") from None
    if done.returncode != 0:
        err = done.stderr.strip()
        if "assistive" in err or "not allowed" in err:
            err = f"{NO_INPUT}. The same page has Automation, where it needs System Events"
        raise DeskError(f"{cmd[0]}: {err}")
    return done.stdout.strip()


def _osa(script: str, *args: str) -> str:
    """Run AppleScript. What comes from outside goes in as arguments, never into the text."""
    return _run(["osascript", "-e", script, *args])


def _jxa(script: str, *args: str) -> Any:
    out = _run(["osascript", "-l", "JavaScript", "-e", script, *args], timeout=30.0)
    try:
        return json.loads(out)
    except ValueError:
        raise DeskError("osascript gave no answer") from None


def _app(owner: str) -> str:
    """The bundle's name has a year in it, and System Events may name the program inside it."""
    return APP if _APP_NAMES.fullmatch(owner) else owner


class MacBackend(Backend):
    name = "macos"

    def __init__(self) -> None:
        self._pids: dict[int, int] = {}  # window -> process, from the last look

    # -- permissions

    def _need_input(self) -> None:
        if not _quartz().AXIsProcessTrusted():
            raise DeskError(NO_INPUT)

    def _need_screen(self) -> None:
        if not _may_see():
            raise DeskError(NO_PICTURE)

    def problems(self) -> list[str]:
        asked = ((_quartz().AXIsProcessTrusted, NO_INPUT), (_may_see, NO_PICTURE))
        return [text for allowed, text in asked if not allowed()]

    # -- windows

    def _look(self) -> tuple[list[tuple[int, Win]], Win | None]:
        """([(layer, window)], the window in front), the front one first."""
        seen = _jxa(LOOK)
        rows, front = [], seen["front"]
        for number, pid, owner, title, layer, *box in seen["windows"]:
            x, y, w, h = (round(v) for v in box)
            self._pids[number] = pid
            rows.append((layer, Win(number, title, (x, y, w, h), _app(owner))))
        if front is None:
            return rows, None
        mine = [w for layer, w in rows if self._pids[w.handle] == front[0] and layer == 0]
        return rows, mine[0] if mine else Win(0, front[1], (0, 0, 0, 0), _app(front[1]))

    def _listed(self) -> list[Win]:
        """FL Studio's windows as System Events has them. They have no window number."""
        found = []
        for i, line in enumerate(_osa(LIST_WINDOWS).splitlines()):
            parts = line.rsplit("|", 5)
            if len(parts) != 6:
                continue
            try:
                x, y, w, h, pid = (int(float(p)) for p in parts[1:])
            except ValueError:
                continue
            self._pids[-1 - i] = pid
            found.append(Win(-1 - i, parts[0], (x, y, w, h), APP))
        return found

    def windows(self) -> list[Win]:
        # 0 is a plain window, 3 a floating one, 8 a dialog; the Dock and the menu bar are above
        wins = [w for layer, w in self._look()[0] if 0 <= layer < 20]
        mine = [w for w in wins if w.process == APP]
        if any(w.title for w in mine):
            return wins
        listed = []
        with contextlib.suppress(DeskError):  # minimized, or no permission to read the titles
            listed = self._listed()
        if not mine:
            return [*wins, *listed]
        titles = {w.rect: w.title for w in listed}
        return [
            Win(w.handle, titles.get(w.rect, ""), w.rect, APP) if w.process == APP else w
            for w in wins
        ]

    def popups(self) -> list[Win]:
        """FL Studio's open menus, the newest first."""
        return [w for layer, w in self._look()[0] if layer >= 20 and w.process == APP]

    def menus(self, fl: Win) -> list[Win]:
        return self.popups()

    def foreground(self) -> Win | None:
        return self._look()[1]

    def focus(self, win: Win) -> bool:
        self._need_input()
        pid = self._pids.get(win.handle)
        if pid is None:
            _osa("on run argv\ntell application (item 1 of argv) to activate\nend run", win.process)
        else:
            _osa(RAISE, str(pid), win.title)
        return True

    def restore_window(self, win: Win) -> bool:
        if not win or not win.process:
            return False
        try:
            return self.focus(win)
        except DeskError:
            return False

    # -- seeing

    def idle_seconds(self) -> float | None:
        with contextlib.suppress(OSError, AttributeError):
            val = float(_quartz().CGEventSourceSecondsSinceLastEventType(1, 0xFFFFFFFF))
            if val >= 0:
                return round(val, 2)
        with contextlib.suppress(DeskError):
            m = re.search(r'"HIDIdleTime" = (\d+)', _run(["ioreg", "-c", "IOHIDSystem"]))
            if m:
                return round(int(m[1]) / 1e9, 2)
        return None

    def cursor(self) -> tuple[int, int]:
        cg = _quartz()
        event = cg.CGEventCreate(None)
        at = cg.CGEventGetLocation(event)
        cg.CFRelease(event)
        return round(at.x), round(at.y)

    def screen(self) -> tuple[int, int, int, int]:
        cg = _quartz()
        ids, count = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
        cg.CGGetActiveDisplayList(16, ids, ctypes.byref(count))
        boxes = [cg.CGDisplayBounds(ids[i]) for i in range(count.value)]
        if not boxes:
            raise DeskError("macOS reports no display")
        x0, y0 = min(b.origin.x for b in boxes), min(b.origin.y for b in boxes)
        x1 = max(b.origin.x + b.width for b in boxes)
        y1 = max(b.origin.y + b.height for b in boxes)
        return int(x0), int(y0), int(x1 - x0), int(y1 - y0)

    def _picture(self, *what: str, max_width: int | None) -> tuple[bytes, int, int] | None:
        self._need_screen()
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "shot.png"
            _run(["screencapture", "-x", "-t", "png", *what, str(png)])
            if not png.is_file():
                return None
            if max_width:
                _run(["sips", "-Z", str(max_width), str(png)])  # never grows an image
            data = png.read_bytes()
        width, height = struct.unpack(">II", data[16:24])
        return data, width, height

    def capture(self, rect: tuple[int, int, int, int], max_width: int) -> tuple[bytes, int, int]:
        x, y, w, h = rect
        shot = self._picture("-R", f"{x},{y},{w},{h}", max_width=max_width)
        if shot is None:
            raise DeskError("screencapture gave no picture")
        return shot

    def capture_window(
        self, win: Win, max_width: int, *, allow_unminimize: bool = False
    ) -> tuple[bytes, int, int] | None:
        if win.handle <= 0:  # minimized: there is nothing to take a picture of
            return None
        try:
            return self._picture("-o", "-l", str(win.handle), max_width=max_width)
        except DeskError as exc:
            if str(exc) == NO_PICTURE:
                raise
            return None

    def ocr_window(self, win: Win) -> list[dict[str, Any]]:
        """The lines of text in a window, with their places in it."""
        shot = self._picture("-o", "-l", str(win.handle), max_width=None)
        if shot is None:
            return []
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "window.png"
            png.write_bytes(shot[0])
            lines = _jxa(READ, str(png))
        _, _, w, h = win.rect
        return [
            {
                "text": text,
                "line": text,
                "x": round(left * w),
                "y": round((1 - bottom - high) * h),
                "w": round(wide * w),
                "h": round(high * h),
            }
            for text, left, bottom, wide, high in lines
        ]

    # -- acting

    def key(self, combo: Combo) -> None:
        """System Events finds the key for a letter on any keyboard layout."""
        self._need_input()
        using = ", ".join(MODS[m] for m in combo.mods)
        tail = f" using {{{using}}}" if using else ""
        if combo.key in KEYCODES:
            _osa(f'tell application "System Events" to key code {KEYCODES[combo.key]}{tail}')
            return
        script = f'tell application "System Events" to keystroke (item 1 of argv){tail}'
        _osa(f"on run argv\n{script}\nend run", combo.key)

    def _tap(self, code: int, flags: int = 0, text: str = "", pid: int | None = None) -> None:
        cg = _quartz()
        units = text.encode("utf-16-le")
        chars = (ctypes.c_uint16 * (len(units) // 2)).from_buffer_copy(units)
        for down in (True, False):
            event = cg.CGEventCreateKeyboardEvent(None, code, down)
            cg.CGEventSetFlags(event, flags)
            if text:
                cg.CGEventKeyboardSetUnicodeString(event, len(chars), chars)
            if pid is None:
                cg.CGEventPost(0, event)
            else:
                cg.CGEventPostToPid(pid, event)
            cg.CFRelease(event)
            time.sleep(0.006)

    def post_key(self, win: Win, combo: Combo) -> bool:
        """Send a key to FL Studio while another app is in front."""
        pid = self._pids.get(win.handle)
        if pid is None or not _quartz().AXIsProcessTrusted():
            return False
        code = KEYCODES.get(combo.key)
        if code is None and combo.key in LETTERS:
            layout = ["defaults", "read", "com.apple.HIToolbox"]
            with contextlib.suppress(DeskError):
                now = _run([*layout, "AppleCurrentKeyboardLayoutInputSourceID"])
                if QWERTY.fullmatch(now):  # elsewhere this would be another letter's shortcut
                    code = LETTERS[combo.key]
        if code is None:
            return False
        self._tap(code, sum(FLAGS[m] for m in combo.mods), pid=pid)
        return True

    def type(self, text: str) -> None:
        """Type any text, whatever the keyboard layout has keys for."""
        self._need_input()
        for ch in text:
            if ch in "\n\t":
                self._tap(KEYCODES["enter" if ch == "\n" else "tab"])
            else:
                self._tap(0, text=ch)

    def mouse(
        self,
        kind: str,
        x: int,
        y: int,
        x2: int | None = None,
        y2: int | None = None,
        amount: int = 0,
    ) -> None:
        self._need_input()
        cg = _quartz()

        def post(event: Any) -> None:
            cg.CGEventPost(0, event)
            cg.CFRelease(event)

        def at(event_type: int, px: int, py: int, button: int = 0, clicks: int = 0) -> None:
            event = cg.CGEventCreateMouseEvent(None, event_type, CGPoint(px, py), button)
            if clicks:
                cg.CGEventSetIntegerValueField(event, CLICK_STATE, clicks)
            post(event)

        at(MOVED, x, y)
        time.sleep(0.04)
        if kind in ("click", "double", "right"):
            down, up, button = BUTTONS["right" if kind == "right" else "left"]
            for clicks in (1, 2) if kind == "double" else (1,):
                at(down, x, y, button, clicks)
                time.sleep(0.03)
                at(up, x, y, button, clicks)
                time.sleep(0.06)
        elif kind == "drag" and x2 is not None and y2 is not None:
            down, up, button = BUTTONS["left"]
            at(down, x, y, button, 1)
            for i in range(1, 11):
                at(DRAGGED, x + (x2 - x) * i // 10, y + (y2 - y) * i // 10)
                time.sleep(0.015)
            at(up, x2, y2, button, 1)
        elif kind == "scroll":
            post(cg.CGEventCreateScrollWheelEvent2(None, 1, 1, amount, 0, 0))  # in lines
        elif kind != "move":
            raise DeskError(f"unknown mouse action '{kind}'")

    def arm_piano_roll_script(self, script_name: str = "FL MCP", win: Win | None = None) -> bool:
        """Start the script from the menu bar, or from the menu of the piano roll's own window."""
        pid = self._pids.get(win.handle) if win else None
        if win is None or pid is None:
            return False
        with contextlib.suppress(DeskError):
            if _osa(RUN_FROM_MENU_BAR, str(pid), script_name) == "ok":
                return True
        if win.handle <= 0 or not win.title.startswith("Piano roll"):
            return False
        try:
            return run_from_menu(self, win, script_name, SPOTS, self.popups, self.ocr_window)
        except DeskError:
            return False
