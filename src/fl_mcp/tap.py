"""The sound of one program alone, from Windows (10 version 2004 and later): what a process and
its children play, without the browser, the calls and the system sounds that share the device.

This is the process loopback of WASAPI, called through ctypes. It hears what the program gives to
Windows, so an ASIO driver that goes past Windows is not in it."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

RATE = 48000
_BUFFER = 5_000_000  # 0.5 s in units of 100 ns: a busy computer reads late
_LATE_S = 0.35  # how long after its time a packet is still waited for


class TapError(RuntimeError):
    pass


def available() -> bool:
    return sys.platform == "win32" and sys.getwindowsversion().build >= 19041


def program() -> int | None:
    """The process of the open FL Studio; None when it is not open, or open twice. An FL that
    renders on a desktop of its own has no window here."""
    if not available():
        return None
    from ctypes import wintypes

    u32 = ctypes.WinDLL("user32")
    u32.FindWindowExW.restype = wintypes.HWND
    u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    found, hwnd = set(), None
    while hwnd := u32.FindWindowExW(None, hwnd, "TFruityLoopsMainForm", None):
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.add(pid.value)
    return found.pop() if len(found) == 1 else None


class _Guid(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                ("d", ctypes.c_ubyte * 8)]  # fmt: skip

    @classmethod
    def of(cls, text: str) -> _Guid:
        import uuid

        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _Target(ctypes.Structure):  # AUDIOCLIENT_ACTIVATION_PARAMS
    _fields_ = [("kind", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("mode", ctypes.c_uint32)]


class _Variant(ctypes.Structure):  # a PROPVARIANT that holds a blob
    _fields_ = [("vt", ctypes.c_uint16), ("pad", ctypes.c_uint16 * 3), ("size", ctypes.c_uint32),
                ("data", ctypes.c_void_p)]  # fmt: skip


class _Format(ctypes.Structure):  # WAVEFORMATEX
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_uint16), ("channels", ctypes.c_uint16), ("rate", ctypes.c_uint32),
                ("bytes_s", ctypes.c_uint32), ("frame", ctypes.c_uint16), ("bits", ctypes.c_uint16),
                ("extra", ctypes.c_uint16)]  # fmt: skip


_CLIENT = "1cb9ad4c-dbfa-4c32-b178-c2f568a703b2"
_CAPTURE = "c8adbd64-e71e-48a0-a4de-185c395cd317"
_UNKNOWN = "00000000-0000-0000-c000-000000000046"
_DONE = "41d949ab-9862-444a-80f6-c261334da5eb"
_AGILE = "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90"


def _call(this: Any, index: int, *args: Any, types: tuple[Any, ...] = ()) -> int:
    """Call a method of a COM object by its place in the table; a failure becomes a TapError."""
    table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    kind = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)
    got = kind(table[index])(this, *args)
    if got < 0:
        raise TapError(
            f"Windows refused to give the sound of this program (0x{got & 0xFFFFFFFF:08x})"
        )
    return got


class _Handler:
    """The object Windows calls when the capture is ready. It has no apartment (IAgileObject)."""

    def __init__(self) -> None:
        self.ready = threading.Event()
        known = {bytes(_Guid.of(g)) for g in (_UNKNOWN, _DONE, _AGILE)}
        query = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p)
        )
        count = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        done = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)

        def ask(this: int, guid: Any, out: Any) -> int:
            if bytes(guid.contents) in known:
                out[0] = this
                return 0
            out[0] = None
            return -2147467262  # E_NOINTERFACE

        def completed(this: int, operation: int) -> int:
            self.ready.set()
            return 0

        # Python holds the object, so nobody has to count who else does.
        self._methods = (query(ask), count(lambda this: 1), count(lambda this: 1), done(completed))
        self._table = (ctypes.c_void_p * 4)(
            *(ctypes.cast(m, ctypes.c_void_p).value for m in self._methods)
        )
        self._object = ctypes.pointer(ctypes.c_void_p(ctypes.addressof(self._table)))
        self.pointer = ctypes.cast(self._object, ctypes.c_void_p)


class Tap:
    """A recorder of one process: `with Tap(pid) as rec: x = rec.record(numframes=48000)`."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._client = self._capture = None
        self._rest: list[Any] = []
        self._held = False
        self._handler: _Handler | None = None

    def __enter__(self) -> Tap:
        # COM is per thread, and each tool call runs in another one
        self._held = ctypes.windll.ole32.CoInitializeEx(None, 0) in (0, 1)
        try:
            self._open()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _open(self) -> None:
        handler = self._handler = _Handler()
        target = _Target(1, self.pid, 0)  # this process and its children
        variant = _Variant(65, (0, 0, 0), ctypes.sizeof(target), ctypes.addressof(target))
        operation = ctypes.c_void_p()
        start = ctypes.WinDLL("mmdevapi").ActivateAudioInterfaceAsync
        start.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_Guid), ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]  # fmt: skip
        start.restype = ctypes.c_long
        got = start(
            "VAD\\Process_Loopback",
            ctypes.byref(_Guid.of(_CLIENT)),
            ctypes.byref(variant),
            handler.pointer,
            ctypes.byref(operation),
        )
        if got < 0 or not handler.ready.wait(5.0):
            raise TapError(f"Windows cannot record one program (0x{got & 0xFFFFFFFF:08x})")
        try:
            state, client = ctypes.c_long(), ctypes.c_void_p()
            _call(
                operation, 3, ctypes.byref(state), ctypes.byref(client),
                types=(ctypes.c_void_p, ctypes.c_void_p),
            )  # fmt: skip
        finally:
            self._release(operation)
        if state.value < 0 or not client:
            raise TapError(f"Windows cannot record it (0x{state.value & 0xFFFFFFFF:08x})")
        self._client = client
        wanted = _Format(3, 2, RATE, RATE * 8, 8, 32, 0)  # 32-bit float, stereo
        # shared, loopback, converted to that format by Windows
        flags = 0x00020000 | 0x80000000 | 0x08000000
        _call(
            client, 3, 0, flags, _BUFFER, 0, ctypes.byref(wanted), None,
            types=(ctypes.c_int, ctypes.c_uint32, ctypes.c_int64, ctypes.c_int64,
                   ctypes.c_void_p, ctypes.c_void_p),
        )  # fmt: skip
        capture = ctypes.c_void_p()
        _call(
            client, 14, ctypes.byref(_Guid.of(_CAPTURE)), ctypes.byref(capture),
            types=(ctypes.c_void_p, ctypes.c_void_p),
        )  # fmt: skip
        self._capture = capture
        _call(client, 10)

    def __exit__(self, *_: Any) -> None:
        if self._client:
            try:
                _call(self._client, 11)
            except TapError:
                pass
        for held in (self._capture, self._client):
            if held:
                self._release(held)
        self._client = self._capture = None
        if self._held:
            ctypes.windll.ole32.CoUninitialize()
            self._held = False

    @staticmethod
    def _release(this: Any) -> None:
        table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(this)

    def _packet(self, np: Any) -> Any | None:
        """The next piece Windows has ready, None when there is none."""
        size = ctypes.c_uint32()
        _call(self._capture, 5, ctypes.byref(size), types=(ctypes.c_void_p,))
        if not size.value:
            return None
        data, frames, flags = ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_uint32()
        _call(
            self._capture, 3, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags),
            None, None, types=(ctypes.c_void_p,) * 5,
        )  # fmt: skip
        n = frames.value
        if flags.value & 2 or not data:  # AUDCLNT_BUFFERFLAGS_SILENT
            x = np.zeros((n, 2), "float32")
        else:
            raw = (ctypes.c_float * (2 * n)).from_address(data.value)
            x = np.frombuffer(raw, "float32").reshape(n, 2).copy()
        _call(self._capture, 4, n, types=(ctypes.c_uint32,))
        return x

    def record(
        self,
        numframes: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> Any:
        """The next `numframes` frames. Where the program gives Windows nothing there is silence."""
        import numpy as np

        have = sum(map(len, self._rest))
        end = clock() + (numframes - have) / RATE + _LATE_S
        while have < numframes:
            piece = self._packet(np)
            if piece is not None:
                self._rest.append(piece)
                have += len(piece)
            elif clock() > end:
                self._rest.append(np.zeros((numframes - have, 2), "float32"))
                have = numframes
            else:
                sleep(0.01)
        x = np.concatenate(self._rest)
        self._rest = [x[numframes:]]
        return x[:numframes]
