"""Work that takes longer than an AI client waits for a call, such as a render.

It runs in a thread of its own under a key. A call waits for it and passes on how far it is; when
the client gives up, or asks for the same again, the work is still there. Work that a client
cancelled, and that nobody asks for again within two minutes, is stopped."""

import contextvars
import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

WAIT_S = 45.0  # many clients give up on a call after a minute
GRACE_S = 120.0  # a client that ran into its own time limit asks again within this
KEEP_S = 900.0  # an answer that nobody asked for is forgotten after this


class Stopped(Exception):
    """The work was cancelled."""


class Job(threading.Thread):
    def __init__(self, key: Hashable, work: Callable[[], Any]) -> None:
        super().__init__(name="fl-mcp-job", daemon=True)
        self.key, self.work = key, work
        self.answer: Any = None
        self.error: BaseException | None = None
        self.share: float | None = None  # done, 0 to 1
        self.doing = ""
        self.part = (0, 1, "")  # which render of how many this is, and its name
        self.began = time.monotonic()
        self.waiting = 0  # calls that wait for it
        self.left: float | None = None  # when the last of them was cancelled
        self.over: float | None = None  # when it ended
        self.turn = contextvars.copy_context()

    def run(self) -> None:
        self.turn.run(self._work)

    def _work(self) -> None:
        _CURRENT.set(self)
        try:
            self.answer = self.work()
        except BaseException as exc:
            self.error = exc
        self.over = time.monotonic()

    def old(self) -> bool:
        return self.over is not None and time.monotonic() - self.over > KEEP_S

    def stopped(self) -> bool:
        return self.left is not None and time.monotonic() - self.left > GRACE_S

    def progress(self) -> dict[str, Any]:
        out: dict[str, Any] = {"running": self.over is None}
        spent = time.monotonic() - self.began
        if self.share is not None:
            out["percent"] = round(100 * self.share)
            if self.share > 0.02:
                out["seconds_left"] = round(spent * (1 - self.share) / self.share)
        if self.doing:
            out["doing"] = self.doing
        return {**out, "seconds": round(spent)}


_CURRENT: contextvars.ContextVar[Job | None] = contextvars.ContextVar("fl_mcp_job", default=None)
_JOBS: dict[Hashable, Job] = {}
_LOCK = threading.Lock()


def say(doing: str, share: float | None = None) -> None:
    """Called by the work itself: what it does now and how far it is. Ends work that nobody waits
    for any more. Outside a job it does nothing."""
    job = _CURRENT.get()
    if job is None:
        return
    if job.stopped():
        raise Stopped("cancelled")
    done, of, name = job.part
    job.doing = f"{name}: {doing}" if name else doing
    job.share = None if share is None else (done + min(1.0, max(0.0, share))) / of


def part(done: int, of: int, name: str = "") -> None:
    """What is said from now on is about one of `of` parts, of which `done` are over."""
    job = _CURRENT.get()
    if job is not None:
        job.part = (done, of, name)


def join(key: Hashable, work: Callable[[], Any]) -> Job:
    """The job under this key, started when there is none."""
    with _LOCK:
        job = _JOBS.get(key)
        if job is None or job.old() or job.over is None and job.stopped():
            job = _JOBS[key] = Job(key, work)
            job.start()
        job.waiting, job.left = job.waiting + 1, None
        return job


def finish(job: Job) -> Any:
    """The answer of a job that is over; the next call with its key starts a new one."""
    with _LOCK:
        if _JOBS.get(job.key) is job:
            del _JOBS[job.key]
    if job.error is not None:
        raise job.error
    return job.answer


def leave(job: Job, *, cancelled: bool = False) -> None:
    """A call no longer waits for it: it was cancelled, or it answered that the work goes on."""
    with _LOCK:
        job.waiting -= 1
        if cancelled and not job.waiting:
            job.left = time.monotonic()
