"""Confirm or dismiss the context menu FL opens for a browser item (Windows).

FL's scripting API opens that menu (`ui.selectBrowserMenuItem`) but its keys never reach it, so
the menu window is addressed directly: selecting its first entry ("Send to selected channel or
focused plugin" for an effect, "Open in new channel" for an instrument) via Home, Return and a
click. The entries below the first ones (favourite, delete file) are never reached.
"""

import ctypes
import sys
import threading
import time
from typing import Any

WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
WM_CANCELMODE = 0x001F
VK_RETURN, VK_ESCAPE, VK_HOME = 0x0D, 0x1B, 0x24
# FL keeps the menu on screen until the plugin it loads is ready (1.3 s for a stock effect)
# and does not answer window messages meanwhile; a large instrument can take much longer
LOAD_WAIT, LOAD_MAX = 4.0, 45.0
SMTO_ABORTIFHUNG = 0x0002
MK_LBUTTON = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
CLASS = "TQuickPopupMenuWindow"


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _lparam_xy(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


_DESKTOP_TLS = threading.local()


def _user32():
    windll = getattr(__import__("ctypes"), "windll", None) if sys.platform == "win32" else None
    if windll is None:
        return None
    u32 = windll.user32
    if not getattr(_DESKTOP_TLS, "attached", False):
        _DESKTOP_TLS.attached = True
        try:
            ws = u32.OpenWindowStationW("winsta0", False, 0x037F)
            if ws:
                u32.SetProcessWindowStation(ws)
            dt = u32.OpenDesktopW("default", 0, False, 0x01FF)
            if dt:
                u32.SetThreadDesktop(dt)
                if hasattr(u32, "CloseDesktop"):
                    u32.CloseDesktop(dt)
            if ws and hasattr(u32, "CloseWindowStation"):
                u32.CloseWindowStation(ws)
        except Exception:
            pass
    return u32


def _program(u32: Any, hwnd: int) -> int:
    pid = ctypes.c_ulong(0)
    u32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _menu_of(u32: Any, mains: list[int]) -> int:
    """The menu window of the program one of `mains` belongs to. Other programs made with Delphi
    have menus of the same class."""
    hwnd, ours = 0, None
    while hwnd := int(u32.FindWindowExW(None, ctypes.c_void_p(hwnd), CLASS, None) or 0):
        ours = ours or {_program(u32, main) for main in mains}
        if _program(u32, hwnd) in ours:
            return hwnd
    return 0


def window() -> int:
    """The window handle of FL's open context menu, or 0 (also 0 away from Windows)."""
    from fl_mcp import capture

    u32 = _user32()
    return _menu_of(u32, [h for h, _ in capture.fl_windows()]) if u32 is not None else 0


def wait_window(timeout: float = 0.6) -> int:
    """Wait for the context menu window to appear; 0 if it does not appear within timeout."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        w = window()
        if w:
            return w
        time.sleep(0.04)
    return 0


def _rect(hwnd: int) -> tuple[int, int, int, int] | None:
    u32 = _user32()
    if u32 is None or not hwnd or not hasattr(u32, "GetWindowRect"):
        return None
    r = _RECT()
    try:
        if u32.GetWindowRect(hwnd, ctypes.byref(r)):
            return r.left, r.top, r.right, r.bottom
    except Exception:
        pass
    return None


def _post_client_click(u32: Any, hwnd: int, rel_x: int, rel_y: int) -> None:
    """Deliver a click in client coordinates via PostMessage without touching the cursor."""
    lp = _lparam_xy(rel_x, rel_y)
    try:
        u32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
        time.sleep(0.02)
        u32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
        time.sleep(0.02)
        u32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)
    except Exception:
        pass


def _click(x: int, y: int) -> None:
    u32 = _user32()
    if u32 is None or not hasattr(u32, "SetCursorPos") or not hasattr(u32, "mouse_event"):
        return
    saved = _POINT()
    had_pos = bool(hasattr(u32, "GetCursorPos") and u32.GetCursorPos(ctypes.byref(saved)))
    try:
        u32.SetCursorPos(x, y)
        time.sleep(0.02)
        u32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.02)
        u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    except Exception:
        pass
    finally:
        if had_pos:
            try:
                u32.SetCursorPos(saved.x, saved.y)
            except Exception:
                pass


def _closed(timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not window():
            return True
        time.sleep(0.05)
    return not window()


def _busy(u32: Any, hwnd: int) -> bool:
    """True while the window's thread does not answer: FL is loading what it was told to."""
    out = ctypes.c_size_t(0)
    try:
        sent = u32.SendMessageTimeoutW(hwnd, 0, 0, 0, SMTO_ABORTIFHUNG, 150, ctypes.byref(out))
    except Exception:
        return False
    return not sent


def _accepted(u32: Any, hwnd: int) -> bool | None:
    """Wait for the menu to go: True gone, None still there and FL was busy, False untouched."""
    end = time.monotonic() + LOAD_WAIT
    loading = False
    while window():
        loading = loading or _busy(u32, hwnd)
        now = time.monotonic()
        if now > end and (not loading or now > end + LOAD_MAX):
            break
        time.sleep(0.05)
    if not window():
        return True
    return None if loading else False


def confirm(allow_cursor_fallback: bool = False) -> bool:
    """Accept Item 1 of the open menu via Return / cursor-less click before touching the cursor."""
    u32 = _user32()
    if u32 is None and sys.platform.startswith("linux"):
        from fl_mcp import desk_linux

        return desk_linux.answer_menu(accept=True)
    hwnd = wait_window()
    if u32 is None or not hwnd:
        return False
    # FL 2025 opens the menu with nothing highlighted, and Return alone then closes it without
    # choosing anything. Home puts the highlight on Item 1; unlike an arrow it cannot go past it.
    for key in (VK_HOME, VK_RETURN):
        u32.PostMessageW(hwnd, WM_KEYDOWN, key, 0)
        u32.PostMessageW(hwnd, WM_KEYUP, key, 0)
    taken = _accepted(u32, hwnd)
    if taken is not False:  # still loading after Return: a click now would load it twice
        return bool(taken)
    r = _rect(hwnd)
    if r:
        rel_x = min(50, max(8, (r[2] - r[0]) // 2))
        rel_y = min(16, max(4, (r[3] - r[1]) // 2))
        _post_client_click(u32, hwnd, rel_x, rel_y)
        if _closed(0.35):
            return True
        if allow_cursor_fallback:
            cx = min(r[0] + 50, (r[0] + r[2]) // 2)
            cy = r[1] + 16
            _click(cx, cy)
            return _closed(0.9)
    return not window()


def dismiss(allow_cursor_fallback: bool = False) -> bool:
    """Close the open menu without choosing anything; avoids stealing the cursor by default."""
    u32 = _user32()
    if u32 is None and sys.platform.startswith("linux"):
        from fl_mcp import desk_linux

        return desk_linux.answer_menu(accept=False)
    hwnd = window()
    if u32 is None or not hwnd:
        return True
    u32.PostMessageW(hwnd, WM_KEYDOWN, VK_ESCAPE, 0)
    u32.PostMessageW(hwnd, WM_KEYUP, VK_ESCAPE, 0)
    if _closed(0.30):
        return True
    try:
        u32.PostMessageW(hwnd, WM_CANCELMODE, 0, 0)
    except Exception:
        pass
    if _closed(0.30):
        return True
    r = _rect(hwnd)
    if r and allow_cursor_fallback:
        _click(max(0, r[0] - 20), max(0, r[1] - 20))
        return _closed(0.6)
    return not window()
