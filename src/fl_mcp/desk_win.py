"""Windows desktop backend: windows, screenshots, keys and mouse through user32/gdi32 (ctypes).

Fixed-width field types are used on purpose so the structure sizes can be checked on any
64-bit platform (LONG is 4 bytes on Windows but 8 on Linux, so wintypes would differ)."""

import ctypes
import sys
import threading
import time
from typing import Any

from fl_mcp import imaging
from fl_mcp.desk import Backend, Combo, DeskError, Win

_DESKTOP_TLS = threading.local()


def _ensure_default_desktop(user32: Any) -> None:
    """Attach the current worker thread to Winsta0\\Default once (sandbox-safe)."""
    if getattr(_DESKTOP_TLS, "attached", False):
        return
    _DESKTOP_TLS.attached = True
    ws = dt = None
    H, B, DWORD = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32  # noqa: N806

    def opt_bind(name: str, restype: Any, *argtypes: Any) -> Any:
        fn = getattr(user32, name)
        try:
            fn.restype, fn.argtypes = restype, list(argtypes)
        except AttributeError:
            pass
        return fn

    try:
        open_ws = opt_bind("OpenWindowStationW", H, ctypes.c_wchar_p, B, DWORD)
        set_ws = opt_bind("SetProcessWindowStation", B, H)
        open_dt = opt_bind("OpenDesktopW", H, ctypes.c_wchar_p, DWORD, B, DWORD)
        set_dt = opt_bind("SetThreadDesktop", B, H)
        ws = open_ws("winsta0", False, 0x037F)
        if ws:
            set_ws(ws)
        dt = open_dt("default", 0, False, 0x01FF)
        if dt:
            set_dt(dt)
    except Exception:
        pass
    finally:
        for val, fn_name in ((dt, "CloseDesktop"), (ws, "CloseWindowStation")):
            if val:
                try:
                    opt_bind(fn_name, B, H)(val)
                except Exception:
                    pass


LONG, DWORD, WORD = ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint16
ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
MOUSEEVENTF = {
    "left": (0x0002, 0x0004),
    "right": (0x0008, 0x0010),
    "middle": (0x0020, 0x0040),
}
MOUSEEVENTF_WHEEL = 0x0800
_WM_KEYDOWN, _WM_KEYUP = 0x0100, 0x0101
_WM_SYSKEYDOWN, _WM_SYSKEYUP = 0x0104, 0x0105
_PW_RENDERFULLCONTENT = 0x00000002
_SW_SHOWNOACTIVATE = 4
_HWND_BOTTOM = 1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010

VK = {
    "enter": 0x0D, "escape": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21,
    "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "ctrl": 0x11, "alt": 0x12, "shift": 0x10,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}  # fmt: skip
EXTENDED = {"delete", "insert", "home", "end", "pageup", "pagedown", "left", "up", "right", "down"}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD))


class _Union(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", DWORD), ("u", _Union))


class RECT(ctypes.Structure):
    _fields_ = (("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG))


class POINT(ctypes.Structure):
    _fields_ = (("x", LONG), ("y", LONG))


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = (
        ("biSize", DWORD),
        ("biWidth", LONG),
        ("biHeight", LONG),
        ("biPlanes", WORD),
        ("biBitCount", WORD),
        ("biCompression", DWORD),
        ("biSizeImage", DWORD),
        ("biXPelsPerMeter", LONG),
        ("biYPelsPerMeter", LONG),
        ("biClrUsed", DWORD),
        ("biClrImportant", DWORD),
    )


class BITMAPINFO(ctypes.Structure):
    _fields_ = (("bmiHeader", BITMAPINFOHEADER), ("bmiColors", DWORD * 3))


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = (("cbSize", DWORD), ("dwTime", DWORD))


class GUITHREADINFO(ctypes.Structure):
    _fields_ = (
        ("cbSize", DWORD),
        ("flags", DWORD),
        ("hwndActive", ctypes.c_void_p),
        ("hwndFocus", ctypes.c_void_p),
        ("hwndCapture", ctypes.c_void_p),
        ("hwndMenuOwner", ctypes.c_void_p),
        ("hwndMoveSize", ctypes.c_void_p),
        ("hwndCaret", ctypes.c_void_p),
        ("rcCaret", RECT),
    )


def _bind(dll: Any, name: str, restype: Any, *argtypes: Any) -> Any:
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, list(argtypes)
    return fn


class WindowsBackend(Backend):
    name = "windows"

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise DeskError("the Windows backend only runs on Windows")
        user32, gdi32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32")
        kernel32, dwm = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("dwmapi")
        self._dpi_aware(user32)
        H, B, I = ctypes.c_void_p, ctypes.c_int, ctypes.c_int  # noqa: E741
        P = ctypes.POINTER
        enum_proc = ctypes.WINFUNCTYPE(B, H, ctypes.c_ssize_t)
        self._enum_proc = enum_proc
        self.EnumWindows = _bind(user32, "EnumWindows", B, enum_proc, ctypes.c_ssize_t)
        self.IsWindowVisible = _bind(user32, "IsWindowVisible", B, H)
        self.IsIconic = _bind(user32, "IsIconic", B, H)
        self.GetWindowTextW = _bind(user32, "GetWindowTextW", B, H, ctypes.c_wchar_p, B)
        self.GetWindowRect = _bind(user32, "GetWindowRect", B, H, P(RECT))
        self.GetWindowThreadProcessId = _bind(
            user32, "GetWindowThreadProcessId", DWORD, H, P(DWORD)
        )
        self.GetForegroundWindow = _bind(user32, "GetForegroundWindow", H)
        self.SetForegroundWindow = _bind(user32, "SetForegroundWindow", B, H)
        self.BringWindowToTop = _bind(user32, "BringWindowToTop", B, H)
        self.ShowWindow = _bind(user32, "ShowWindow", B, H, I)
        self.SendInput = _bind(user32, "SendInput", DWORD, DWORD, P(INPUT), I)
        self.SetCursorPos = _bind(user32, "SetCursorPos", B, I, I)
        self.GetCursorPos = _bind(user32, "GetCursorPos", B, P(POINT))
        self.GetSystemMetrics = _bind(user32, "GetSystemMetrics", I, I)
        self.MapVirtualKeyW = _bind(user32, "MapVirtualKeyW", DWORD, DWORD, DWORD)
        self.VkKeyScanW = _bind(user32, "VkKeyScanW", ctypes.c_short, ctypes.c_wchar)
        self.keybd_event = _bind(user32, "keybd_event", None, ctypes.c_ubyte, ctypes.c_ubyte,
                                 DWORD, ULONG_PTR)  # fmt: skip
        self.GetDC = _bind(user32, "GetDC", H, H)
        self.ReleaseDC = _bind(user32, "ReleaseDC", I, H, H)
        self.CreateCompatibleDC = _bind(gdi32, "CreateCompatibleDC", H, H)
        self.CreateCompatibleBitmap = _bind(gdi32, "CreateCompatibleBitmap", H, H, I, I)
        self.SelectObject = _bind(gdi32, "SelectObject", H, H, H)
        self.BitBlt = _bind(gdi32, "BitBlt", B, H, I, I, I, I, H, I, I, DWORD)
        self.GetDIBits = _bind(gdi32, "GetDIBits", I, H, H, ctypes.c_uint, ctypes.c_uint,
                               ctypes.c_void_p, P(BITMAPINFO), ctypes.c_uint)  # fmt: skip
        self.DeleteObject = _bind(gdi32, "DeleteObject", B, H)
        self.DeleteDC = _bind(gdi32, "DeleteDC", B, H)
        self.OpenProcess = _bind(kernel32, "OpenProcess", H, DWORD, B, DWORD)
        self.CloseHandle = _bind(kernel32, "CloseHandle", B, H)
        self.QueryFullProcessImageNameW = _bind(
            kernel32, "QueryFullProcessImageNameW", B, H, DWORD, ctypes.c_wchar_p, P(DWORD)
        )
        self.DwmGetWindowAttribute = _bind(dwm, "DwmGetWindowAttribute", I, H, DWORD,
                                           ctypes.c_void_p, DWORD)  # fmt: skip
        self.GetLastInputInfo = _bind(user32, "GetLastInputInfo", B, P(LASTINPUTINFO))
        self.AttachThreadInput = _bind(user32, "AttachThreadInput", B, DWORD, DWORD, B)
        self.GetKeyboardState = _bind(user32, "GetKeyboardState", B, ctypes.c_void_p)
        self.SetKeyboardState = _bind(user32, "SetKeyboardState", B, ctypes.c_void_p)
        self.GetGUIThreadInfo = _bind(user32, "GetGUIThreadInfo", B, DWORD, P(GUITHREADINFO))
        self.PostMessageW = _bind(user32, "PostMessageW", B, H, DWORD, ULONG_PTR, ctypes.c_ssize_t)
        self.SetWindowPos = _bind(user32, "SetWindowPos", B, H, H, I, I, I, I, DWORD)
        self.PrintWindow = _bind(user32, "PrintWindow", B, H, H, DWORD)
        self.GetCurrentThreadId = _bind(kernel32, "GetCurrentThreadId", DWORD)
        self.GetTickCount = _bind(kernel32, "GetTickCount", DWORD)
        self._user32 = user32

    def _attach_desktop(self) -> None:
        user32 = getattr(self, "_user32", None)
        if user32 is not None:
            _ensure_default_desktop(user32)

    @staticmethod
    def _dpi_aware(user32: Any) -> None:
        _ensure_default_desktop(user32)
        # physical pixels everywhere, so screenshots and click coordinates are the same space
        for attempt in (
            lambda: user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)),
            lambda: user32.SetProcessDPIAware(),
        ):
            try:
                if attempt():
                    return
            except (AttributeError, OSError):
                continue

    def _process(self, hwnd: int) -> str:
        pid = DWORD()
        self.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = self.OpenProcess(0x1000, 0, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(520)
            size = DWORD(520)
            if self.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value.replace("/", "\\").rsplit("\\", 1)[-1]
            return ""
        finally:
            self.CloseHandle(handle)

    def _rect(self, hwnd: int) -> tuple[int, int, int, int]:
        box = RECT()
        # the frame you see, without the invisible resize border Windows 10/11 adds
        if self.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(box), ctypes.sizeof(box)) != 0:
            self.GetWindowRect(hwnd, ctypes.byref(box))
        return box.left, box.top, box.right - box.left, box.bottom - box.top

    def _win(self, hwnd: int) -> Win:
        buf = ctypes.create_unicode_buffer(512)
        self.GetWindowTextW(hwnd, buf, 512)
        return Win(int(hwnd), buf.value, self._rect(hwnd), self._process(hwnd))

    def windows(self) -> list[Win]:
        self._attach_desktop()
        found: list[Win] = []

        def visit(hwnd: int, _: int) -> int:
            if self.IsWindowVisible(hwnd):
                win = self._win(hwnd)
                if win.title and win.rect[2] > 1 and win.rect[3] > 1:
                    found.append(win)
            return 1

        self.EnumWindows(self._enum_proc(visit), 0)
        return found

    def foreground(self) -> Win | None:
        self._attach_desktop()
        hwnd = self.GetForegroundWindow()
        return self._win(hwnd) if hwnd else None

    def focus(self, win: Win) -> bool:
        self._attach_desktop()
        if self.IsIconic(win.handle):
            self.ShowWindow(win.handle, 9)  # SW_RESTORE
        # a tap on Alt lifts Windows' rule that only the foreground process may take focus
        self.keybd_event(0x12, 0, 0, 0)
        self.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
        self.BringWindowToTop(win.handle)
        self.SetForegroundWindow(win.handle)
        time.sleep(0.15)
        now = self.GetForegroundWindow()
        return bool(now) and int(now) == win.handle

    def cursor(self) -> tuple[int, int]:
        point = POINT()
        self.GetCursorPos(ctypes.byref(point))
        return point.x, point.y

    def screen(self) -> tuple[int, int, int, int]:
        """The virtual desktop: left, top, width, height."""
        return (
            self.GetSystemMetrics(76),
            self.GetSystemMetrics(77),
            self.GetSystemMetrics(78),
            self.GetSystemMetrics(79),
        )

    def idle_seconds(self) -> float | None:
        lii = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
        if not self.GetLastInputInfo(ctypes.byref(lii)):
            return None
        elapsed_ms = (self.GetTickCount() - lii.dwTime) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 2)

    def send_to_back(self, win: Win) -> None:
        self.SetWindowPos(
            win.handle,
            ctypes.c_void_p(_HWND_BOTTOM),
            0,
            0,
            0,
            0,
            _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE,
        )

    def restore_window(self, win: Win) -> bool:
        if (
            not win
            or not win.handle
            or not self.IsWindowVisible(win.handle)
            or self.IsIconic(win.handle)
        ):
            return False
        self.SetForegroundWindow(win.handle)
        now = self.GetForegroundWindow()
        return bool(now) and int(now) == win.handle

    def _bitmap_to_png(
        self,
        mem_dc: Any,
        bitmap: Any,
        w: int,
        h: int,
        max_width: int,
        *,
        crop: tuple[int, int, int, int] | None = None,
        require_content: bool = False,
    ) -> tuple[bytes, int, int] | None:
        info = BITMAPINFO()
        head = info.bmiHeader
        head.biSize, head.biWidth, head.biHeight = ctypes.sizeof(head), w, -h
        head.biPlanes, head.biBitCount, head.biCompression = 1, 32, 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if self.GetDIBits(mem_dc, bitmap, 0, h, buf, ctypes.byref(info), 0) != h:
            raise DeskError("could not read the captured bitmap")
        rgb = imaging.bgra_to_rgb(buf.raw, w, h)
        if crop is not None:
            cx, cy, cw, ch = crop
            if cx >= 0 and cy >= 0 and cx + cw <= w and cy + ch <= h and (cw != w or ch != h):
                stride, row_b = w * 3, cw * 3
                off = cx * 3
                rows = [
                    rgb[(cy + r) * stride + off : (cy + r) * stride + off + row_b]
                    for r in range(ch)
                ]
                rgb = b"".join(rows)
                w, h = cw, ch
        if require_content:
            step = max(1, len(rgb) // 256)
            if not any(rgb[::step]):
                return None
        rgb2, w2, h2 = imaging.resize(rgb, w, h, max_width)
        return imaging.encode_png(rgb2, w2, h2), w2, h2

    def _capture_bitmap(
        self,
        w: int,
        h: int,
        paint: Any,
        max_width: int,
        *,
        crop: tuple[int, int, int, int] | None = None,
        require_content: bool = False,
    ) -> tuple[bytes, int, int] | None:
        screen_dc = self.GetDC(None)
        if not screen_dc:
            return None
        mem_dc = bitmap = old = None
        try:
            mem_dc = self.CreateCompatibleDC(screen_dc)
            bitmap = self.CreateCompatibleBitmap(screen_dc, w, h)
            if not mem_dc or not bitmap:
                return None
            old = self.SelectObject(mem_dc, bitmap)
            if not paint(screen_dc, mem_dc):
                return None
            return self._bitmap_to_png(
                mem_dc, bitmap, w, h, max_width, crop=crop, require_content=require_content
            )
        finally:
            if mem_dc and old:
                self.SelectObject(mem_dc, old)
            if bitmap:
                self.DeleteObject(bitmap)
            if mem_dc:
                self.DeleteDC(mem_dc)
            self.ReleaseDC(None, screen_dc)

    def capture(self, rect: tuple[int, int, int, int], max_width: int) -> tuple[bytes, int, int]:
        x, y, w, h = rect
        if w < 1 or h < 1:
            raise DeskError("nothing to capture: the area is empty")
        out = self._capture_bitmap(
            w,
            h,
            # SRCCOPY | CAPTUREBLT: includes layered windows (plugin windows draw that way)
            lambda sdc, mdc: bool(self.BitBlt(mdc, 0, 0, w, h, sdc, x, y, 0x00CC0020 | 0x40000000)),
            max_width,
        )
        if out is None:
            raise DeskError("Windows refused the screen capture (is the screen locked?)")
        return out

    def capture_window(
        self, win: Win, max_width: int, *, allow_unminimize: bool = False
    ) -> tuple[bytes, int, int] | None:
        if not win or not win.handle:
            return None
        if self.IsIconic(win.handle):
            if not allow_unminimize:
                return None
            self.ShowWindow(win.handle, _SW_SHOWNOACTIVATE)
            self.send_to_back(win)
            time.sleep(0.12)
        wr = RECT()
        if not self.GetWindowRect(win.handle, ctypes.byref(wr)):
            return None
        rw, rh = wr.right - wr.left, wr.bottom - wr.top
        if rw < 10 or rh < 10:
            return None
        frame = self._rect(win.handle)
        crop = None
        if frame[2] > 0 and frame[3] > 0:
            crop = (frame[0] - wr.left, frame[1] - wr.top, frame[2], frame[3])
        return self._capture_bitmap(
            rw,
            rh,
            lambda _sdc, mdc: bool(self.PrintWindow(win.handle, mdc, _PW_RENDERFULLCONTENT)),
            max_width,
            crop=crop,
            require_content=True,
        )

    def _send(self, *events: INPUT) -> None:
        arr = (INPUT * len(events))(*events)
        if self.SendInput(len(events), arr, ctypes.sizeof(INPUT)) != len(events):
            raise DeskError(
                "Windows blocked the input (FL Studio may be running as administrator: "
                "start Claude as administrator too, or run FL normally)"
            )

    def _key_event(self, vk: int, up: bool, extended: bool) -> INPUT:
        flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
        scan = self.MapVirtualKeyW(vk, 0)
        return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, scan, flags, 0, 0))

    def _vk(self, key: str) -> tuple[int, bool, bool]:
        """(virtual key, needs shift, extended) for a key name or a single character."""
        if key in VK:
            return VK[key], False, key in EXTENDED
        if len(key) == 1:
            scan = self.VkKeyScanW(key)
            if scan == -1:
                raise DeskError(f"this keyboard layout has no key for '{key}'")
            return scan & 0xFF, bool(scan & 0x100), False
        raise DeskError(f"unknown key '{key}'")

    def post_key(self, win: Win, combo: Combo) -> bool:
        """Deliver a shortcut directly to `win` without foreground activation when permitted."""
        if not win or not win.handle or any(m not in VK for m in combo.mods):
            return False
        try:
            vk, shift, ext = self._vk(combo.key)
        except DeskError:
            return False
        mods = list(combo.mods)
        if shift and "shift" not in mods:
            mods.append("shift")
        target_tid = self.GetWindowThreadProcessId(win.handle, None)
        cur_tid = self.GetCurrentThreadId()
        if not target_tid:
            return False
        target_hwnd = win.handle
        gui = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if self.GetGUIThreadInfo(target_tid, ctypes.byref(gui)) and gui.hwndFocus:
            target_hwnd = int(gui.hwndFocus)
        self._attach_desktop()
        need_attach = target_tid != cur_tid
        attached = False
        if need_attach:
            attached = bool(self.AttachThreadInput(cur_tid, target_tid, True))
            if not attached and mods:
                return False
        prev_state = (ctypes.c_ubyte * 256)()
        saved = False
        try:
            if attached or not need_attach:
                saved = bool(self.GetKeyboardState(prev_state))
                if mods:
                    new_state = (ctypes.c_ubyte * 256)(*prev_state)
                    for m in mods:
                        new_state[VK[m]] = 0x80
                    new_state[vk] = 0x80
                    self.SetKeyboardState(new_state)
            scan = self.MapVirtualKeyW(vk, 0) & 0xFF
            has_alt = "alt" in mods
            down_msg = _WM_SYSKEYDOWN if has_alt and "ctrl" not in mods else _WM_KEYDOWN
            up_msg = _WM_SYSKEYUP if has_alt and "ctrl" not in mods else _WM_KEYUP
            lp_base = 1 | (scan << 16) | ((1 << 24) if ext else 0) | ((1 << 29) if has_alt else 0)
            lp_up = ctypes.c_ssize_t(lp_base | (1 << 30) | (1 << 31)).value
            ok1 = bool(self.PostMessageW(target_hwnd, down_msg, vk, lp_base))
            ok2 = bool(self.PostMessageW(target_hwnd, up_msg, vk, lp_up))
            if ok1 or ok2:
                # Let target message queue read modifier state before restoring/detaching.
                time.sleep(0.035)
            return ok1 and ok2
        finally:
            if saved and mods:
                self.SetKeyboardState(prev_state)
            if attached:
                self.AttachThreadInput(cur_tid, target_tid, False)

    def key(self, combo: Combo) -> None:
        if any(m not in VK for m in combo.mods):
            raise DeskError(f"modifier not available here: {combo.mods}")
        keys = [(m, VK[m], False) for m in combo.mods]
        vk, shift, ext = self._vk(combo.key)
        if shift and "shift" not in combo.mods:
            keys.append(("shift", VK["shift"], False))
        keys.append((combo.key, vk, ext))
        for _, code, e in keys:
            self._send(self._key_event(code, False, e))
            time.sleep(0.012)
        for _, code, e in reversed(keys):
            self._send(self._key_event(code, True, e))
            time.sleep(0.012)

    def type(self, text: str) -> None:
        for ch in text:
            if ch in "\n\t":
                self.key(Combo((), "enter" if ch == "\n" else "tab"))
                continue
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                code = int.from_bytes(units[i : i + 2], "little")
                down = KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)
                up = KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
                self._send(INPUT(type=INPUT_KEYBOARD, ki=down), INPUT(type=INPUT_KEYBOARD, ki=up))
            time.sleep(0.006)

    def _button(self, button: str, up: bool) -> INPUT:
        flag = MOUSEEVENTF[button][1 if up else 0]
        return INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(0, 0, 0, flag, 0, 0))

    def mouse(
        self,
        kind: str,
        x: int,
        y: int,
        x2: int | None = None,
        y2: int | None = None,
        amount: int = 0,
    ) -> None:
        self.SetCursorPos(x, y)
        time.sleep(0.04)
        if kind in ("click", "double", "right"):
            button = "right" if kind == "right" else "left"
            for _ in range(2 if kind == "double" else 1):
                self._send(self._button(button, False))
                time.sleep(0.03)
                self._send(self._button(button, True))
                time.sleep(0.06)
        elif kind == "drag" and x2 is not None and y2 is not None:
            self._send(self._button("left", False))
            for i in range(1, 11):
                self.SetCursorPos(x + (x2 - x) * i // 10, y + (y2 - y) * i // 10)
                time.sleep(0.015)
            self._send(self._button("left", True))
        elif kind == "scroll":
            wheel = MOUSEINPUT(0, 0, ctypes.c_uint32(amount * 120).value, MOUSEEVENTF_WHEEL, 0, 0)
            self._send(INPUT(type=INPUT_MOUSE, mi=wheel))
        elif kind != "move":
            raise DeskError(f"unknown mouse action '{kind}'")

    def ocr_window(self, win: Win, max_width: int = 1600) -> list[dict[str, Any]]:
        """Run built-in Windows WinRT OCR on a window's PrintWindow capture."""
        if not win or not win.handle:
            return []
        cap = self.capture_window(win, max_width, allow_unminimize=False)
        if cap is None:
            return []
        png_bytes, cap_w, _cap_h = cap
        scale = (cap_w / win.rect[2]) if win.rect[2] > 0 else 1.0
        inv = (1.0 / scale) if scale > 0 else 1.0
        words = ocr_png(png_bytes)
        out: list[dict[str, Any]] = []
        for item in words:
            out.append(
                {
                    **item,
                    "x": round(item["x"] * inv),
                    "y": round(item["y"] * inv),
                    "w": round(item["w"] * inv),
                    "h": round(item["h"] * inv),
                }
            )
        return out

    def arm_piano_roll_script(self, script_name: str = "FL MCP", win: Win | None = None) -> bool:
        """Open Piano Roll popup menu and use WinRT OCR to trigger Scripting > FL MCP."""
        from fl_mcp import popupkeys

        target = win
        if target is None:
            fl_wins = [
                w
                for w in self.windows()
                if "FL" in (w.process or w.title) and "piano roll" in w.title.lower()
            ]
            target = fl_wins[0] if fl_wins else None
        if target is None or not target.handle:
            return False
        self.focus(target)
        time.sleep(0.08)

        # Probe the Piano Roll top toolbar menu icons ([▼] and wrench [🔧]) right under titlebar.
        x0, y0, width, height = target.rect
        if width < 200 or height < 120:
            return False
        probes = [
            (x0 + 22, y0 + 44),
            (x0 + 48, y0 + 44),
            (x0 + 20, y0 + 54),
            (x0 + 46, y0 + 54),
        ]
        for px, py in probes:
            popupkeys.dismiss()
            self.mouse("click", px, py)
            hwnd = popupkeys.wait_window(0.55)
            if not hwnd:
                continue
            menu_win = self._win(hwnd)
            words = self.ocr_window(menu_win)
            lines_low = [w.get("line", w["text"]).lower() for w in words]
            hit_direct = _find_ocr_target(words, script_name)
            if hit_direct is not None:
                self.mouse(
                    "click", menu_win.rect[0] + hit_direct[0], menu_win.rect[1] + hit_direct[1]
                )
                time.sleep(0.12)
                popupkeys.dismiss()
                return True
            if not any(
                k in line for line in lines_low for k in ("scripting", "tools", "file", "edit")
            ):
                popupkeys.dismiss()
                continue
            hit_tools = _find_ocr_target(words, "tools")
            if hit_tools is not None and _find_ocr_target(words, "scripting") is None:
                self.mouse("move", menu_win.rect[0] + hit_tools[0], menu_win.rect[1] + hit_tools[1])
                time.sleep(0.35)
                hwnd = popupkeys.window() or hwnd
                menu_win = self._win(hwnd)
                words = self.ocr_window(menu_win)
            hit_script = _find_ocr_target(words, "scripting")
            if hit_script is None:
                popupkeys.dismiss()
                continue
            self.mouse("move", menu_win.rect[0] + hit_script[0], menu_win.rect[1] + hit_script[1])
            time.sleep(0.35)
            sub_hwnd = popupkeys.window()
            if sub_hwnd:
                sub_win = self._win(sub_hwnd)
                sub_words = self.ocr_window(sub_win)
                hit_target = _find_ocr_target(sub_words, script_name)
                if hit_target is not None:
                    self.mouse(
                        "click",
                        sub_win.rect[0] + hit_target[0],
                        sub_win.rect[1] + hit_target[1],
                    )
                    time.sleep(0.15)
                    popupkeys.dismiss()
                    return True
            popupkeys.dismiss()
        return False


_WINRT_OCR_PS = r"""
param([string]$ImgPath)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, $t) {
    $m = $asTask.MakeGenericMethod($t)
    $task = $m.Invoke($null, @($op))
    $task.Wait() | Out-Null
    $task.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { '[]'; exit 0 }
$st = [Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)
$file = Await $st ([Windows.Storage.StorageFile])
$acc = [Windows.Storage.FileAccessMode]::Read
$stream = Await ($file.OpenAsync($acc)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = [Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)
$decoder = Await $dec ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
$items = foreach ($line in $res.Lines) {
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        [PSCustomObject]@{
            text = $w.Text
            line = $line.Text
            x = [int][Math]::Round($r.X)
            y = [int][Math]::Round($r.Y)
            w = [int][Math]::Round($r.Width)
            h = [int][Math]::Round($r.Height)
        }
    }
}
@($items) | ConvertTo-Json -Compress
""".strip()


def _find_ocr_target(words: list[dict[str, Any]], needle: str) -> tuple[int, int] | None:
    """Return window-relative center (cx, cy) for the OCR word or line matching `needle`."""
    q = needle.strip().lower()
    if not q or not words:
        return None
    for w in words:
        if w.get("text", "").strip().lower() == q:
            return w["x"] + w["w"] // 2, w["y"] + w["h"] // 2
    for w in words:
        if q in w.get("line", "").strip().lower():
            return w["x"] + w["w"] // 2, w["y"] + w["h"] // 2
    return None


def ocr_png(png_bytes: bytes, *, timeout: float = 8.0) -> list[dict[str, Any]]:
    """Recognize text boxes in PNG bytes using built-in Windows WinRT OCR (no external deps)."""
    if sys.platform != "win32" or not png_bytes:
        return []
    import json
    import subprocess
    import tempfile
    from pathlib import Path

    try:
        with tempfile.TemporaryDirectory(prefix="flmcp_ocr_") as tmp:
            root = Path(tmp)
            img = root / "cap.png"
            ps1 = root / "ocr.ps1"
            img.write_bytes(png_bytes)
            ps1.write_text(_WINRT_OCR_PS, encoding="utf-8")
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                    str(img),
                ],
                capture_output=True,  # bytes: the console code page cannot decode every word
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        out = proc.stdout.decode("utf-8", "replace").strip()
        if proc.returncode != 0 or not out:
            return []
        raw = json.loads(out)
        if isinstance(raw, dict):
            return [raw]
        return [r for r in raw if isinstance(r, dict) and "text" in r]
    except Exception:
        return []
