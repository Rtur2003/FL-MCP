"""Locks between the processes of one user: every AI client starts a server process of its own."""

import contextlib
import os
import re
import struct
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class Held(Exception):
    """Another process kept the lock for too long; the argument is its process id."""


def take(fh: Any, wait: float, pause: float = 0.01) -> bool | None:
    """Lock an open file. False when somebody else had it for all of `wait`, None when the file
    system knows no locks. A process that ends lets its locks go, so only one that hangs can
    keep a lock for long."""
    deadline = time.monotonic() + wait
    while True:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (PermissionError, BlockingIOError):
            if time.monotonic() >= deadline:
                return False
            time.sleep(pause)
        except OSError:
            return None


def give(fh: Any) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


class PortTurn:
    """One request at a time on a MIDI port, whichever process it comes from.

    A second file is the queue: who waits holds it, so a process that has just had its turn
    cannot take the next one past somebody who is waiting. The first file also carries what the
    next process has to know: the number of the last frame, because FL answers a repeated one
    from memory, and until when FL is still reading the echo of the last answer.
    """

    _STATE = struct.Struct("<dIB")  # perf_counter (one clock for all processes), pid, frame
    _AT = 8  # past the locked byte: Windows lets nobody read that one

    def __init__(self, port: str) -> None:
        # not under FL_MCP_DIR: clients with different data folders still share the port
        name = "midi-" + (re.sub(r"[^a-z0-9]+", "-", port.lower()).strip("-") or "port")
        folder = Path.home() / ".fl-mcp"
        self._main = self._next = None
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
            self._next = self._open(folder / f"{name}.next")
            self._main = self._open(folder / f"{name}.lock")

    @staticmethod
    def _open(path: Path) -> Any:
        return os.fdopen(
            os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)), "r+b", 0
        )

    def _read(self) -> tuple[float, int, int]:
        self._main.seek(self._AT)
        raw = self._main.read(self._STATE.size)
        return self._STATE.unpack(raw) if len(raw) == self._STATE.size else (0.0, 0, 0)

    def _write(self, quiet_until: float, frame: int) -> None:
        self._main.seek(self._AT)
        self._main.write(self._STATE.pack(quiet_until, os.getpid(), frame))

    @contextlib.contextmanager
    def __call__(self, wait: float) -> Iterator[dict[str, Any] | None]:
        """Hold the port. Yields {"quiet_until", "frame"} as the last holder left them; what is in
        it at the end is what the next one gets. None where files cannot be locked."""
        if self._main is None:
            yield None
            return
        end = time.monotonic() + wait
        queued = take(self._next, wait, 0.001)
        held = queued and take(self._main, max(0.0, end - time.monotonic()), 0.001)
        if queued:
            give(self._next)
        if held is None:
            yield None
            return
        if not held:
            raise Held(self._read()[1])
        quiet_until, _, frame = self._read()
        state = {"quiet_until": quiet_until, "frame": frame}
        try:
            self._write(quiet_until, frame)  # so that who waits can name this process
            yield state
        finally:
            with contextlib.suppress(OSError):
                self._write(state["quiet_until"], state["frame"])
            give(self._main)
