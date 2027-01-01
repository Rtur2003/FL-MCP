"""Tests for serialized MIDI port discovery and isolated macOS worker abort containment."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fl_mcp import _midi_probe, app, bridge, cli, dashboard, install, service_daemon


class _FakeRtMidi:
    """In-memory fake python-rtmidi module that tracks client creations and concurrency."""

    API_UNSPECIFIED = 0
    API_MACOSX_CORE = 1
    API_LINUX_ALSA = 2
    API_UNIX_JACK = 3
    API_WINDOWS_MM = 4

    def __init__(
        self,
        ins: list[str] | None = None,
        outs: list[str] | None = None,
        *,
        delay_s: float = 0.0,
        forbid_construct: bool = False,
        fail_get_ports_once: bool = False,
    ) -> None:
        self.ins = list(ins or [])
        self.outs = list(outs or [])
        self.delay_s = delay_s
        self.forbid_construct = forbid_construct
        self.fail_get_ports_once = fail_get_ports_once
        self.created_in = 0
        self.created_out = 0
        self.deleted_in = 0
        self.deleted_out = 0
        self.active = 0
        self.max_active = 0
        self._guard = threading.Lock()
        self.apis: list[int] = []

    def get_compiled_api(self) -> list[int]:
        return [self.API_MACOSX_CORE, self.API_LINUX_ALSA, self.API_UNIX_JACK, self.API_WINDOWS_MM]

    def _enter(self) -> None:
        with self._guard:
            self.active += 1
            if self.active > self.max_active:
                self.max_active = self.active

    def _leave(self) -> None:
        with self._guard:
            self.active -= 1

    def MidiIn(self, rtapi: int = 0, name: str | None = None):  # noqa: N802
        if self.forbid_construct:
            raise AssertionError("rtmidi.MidiIn must not be constructed in parent process")
        self.created_in += 1
        self.apis.append(rtapi)
        parent = self

        class _In:
            def __init__(self) -> None:
                self.deleted = False

            def get_ports(self) -> list[str]:
                parent._enter()
                try:
                    if parent.delay_s:
                        time.sleep(parent.delay_s)
                    if parent.fail_get_ports_once:
                        parent.fail_get_ports_once = False
                        raise RuntimeError("transient backend reset")
                    return list(parent.ins)
                finally:
                    parent._leave()

            def delete(self) -> None:
                if not self.deleted:
                    self.deleted = True
                    parent.deleted_in += 1

        return _In()

    def MidiOut(self, rtapi: int = 0, name: str | None = None):  # noqa: N802
        if self.forbid_construct:
            raise AssertionError("rtmidi.MidiOut must not be constructed in parent process")
        self.created_out += 1
        self.apis.append(rtapi)
        parent = self

        class _Out:
            def __init__(self) -> None:
                self.deleted = False

            def get_ports(self) -> list[str]:
                parent._enter()
                try:
                    if parent.delay_s:
                        time.sleep(parent.delay_s)
                    return list(parent.outs)
                finally:
                    parent._leave()

            def delete(self) -> None:
                if not self.deleted:
                    self.deleted = True
                    parent.deleted_out += 1

        return _Out()


class _UnpatchedMidoStub:
    """Mimics real mido with mido.backends.rtmidi bound methods without touching real MIDI."""

    def __init__(self, api: str | None = None) -> None:
        self.backend = SimpleNamespace(
            name="mido.backends.rtmidi",
            api=api,
            get_input_names=self._backend_in,
            get_output_names=self._backend_out,
        )
        self.get_input_names = self.backend.get_input_names
        self.get_output_names = self.backend.get_output_names
        self.opened: list[tuple[str, str, bool]] = []

    def _backend_in(self) -> list[str]:
        raise AssertionError("unpatched rtmidi path should use bridge probe, not mido.get_devices")

    def _backend_out(self) -> list[str]:
        raise AssertionError("unpatched rtmidi path should use bridge probe, not mido.get_devices")

    def open_output(self, name: str, virtual: bool = False):
        self.opened.append(("out", name, virtual))
        return SimpleNamespace(close=lambda: None)

    def open_input(self, name: str, callback=None, virtual: bool = False):
        self.opened.append(("in", name, virtual))
        return SimpleNamespace(close=lambda: None, callback=callback)


def _install_fake_rtmidi(monkeypatch, fake_rt: _FakeRtMidi, *, api: str | None = None):
    stub = _UnpatchedMidoStub(api=api)
    monkeypatch.setitem(sys.modules, "rtmidi", fake_rt)
    monkeypatch.setitem(sys.modules, "mido", stub)
    bridge._reset_port_probe()
    return stub


class _FakePipeIn:
    def __init__(self, proc: _FakePopen) -> None:
        self._proc = proc
        self.closed = False

    def write(self, data: bytes) -> int:
        if self.closed or self._proc.returncode is not None:
            raise BrokenPipeError("stdin closed")
        return self._proc._handle_write(data)

    def flush(self) -> None:
        if self.closed or self._proc.returncode is not None:
            raise BrokenPipeError("stdin closed")
        self._proc._handle_flush()

    def close(self) -> None:
        self.closed = True
        self._proc._on_stdin_closed()


class _FakePipeOut:
    def __init__(self, proc: _FakePopen) -> None:
        self._proc = proc
        self.closed = False

    def readline(self, limit: int = -1) -> bytes:
        if self.closed:
            return b""
        return self._proc._handle_readline(limit)

    def close(self) -> None:
        self.closed = True
        self._proc._wake_readers()


class _FakePipeErr:
    def __init__(self, proc: _FakePopen) -> None:
        self._proc = proc
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            return b""
        return self._proc._handle_read_err(size)

    def close(self) -> None:
        self.closed = True


class _FakePopen:
    """In-memory subprocess.Popen double exercising _ProbeWorker without spawning OS processes."""

    def __init__(
        self,
        cmd: list[str],
        *,
        handler: Any,
        block_write: bool = False,
        ignore_terminate: bool = False,
        exit_on_stdin_eof: bool = True,
        initial_stderr: bytes = b"",
    ) -> None:
        self.cmd = list(cmd)
        self._handler = handler
        self._block_write = block_write
        self._ignore_terminate = ignore_terminate
        self._exit_on_stdin_eof = exit_on_stdin_eof
        self._cond = threading.Condition()
        self._out_buf = bytearray()
        self._err_buf = bytearray(initial_stderr)
        self._exited = threading.Event()
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self.waited = False
        self.requests: list[dict[str, Any]] = []
        self.stdin = _FakePipeIn(self)
        self.stdout = _FakePipeOut(self)
        self.stderr = _FakePipeErr(self)

    def emit_stderr(self, data: bytes) -> None:
        with self._cond:
            self._err_buf.extend(data)
            self._cond.notify_all()

    def finish(self, rc: int) -> None:
        with self._cond:
            if self.returncode is None:
                self.returncode = rc
            self._exited.set()
            self._cond.notify_all()

    def _wake_readers(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _on_stdin_closed(self) -> None:
        if self._exit_on_stdin_eof:
            self.finish(0)
        else:
            self._wake_readers()

    def _handle_write(self, data: bytes) -> int:
        if self._block_write:
            self._exited.wait(timeout=5.0)
            raise BrokenPipeError("write interrupted")
        text = data.decode("utf-8").strip()
        req = json.loads(text)
        self.requests.append(req)
        reply = self._handler(self, req)
        if reply is not None:
            with self._cond:
                self._out_buf.extend(reply)
                self._cond.notify_all()
        return len(data)

    def _handle_flush(self) -> None:
        pass

    def _handle_readline(self, limit: int) -> bytes:
        with self._cond:
            while not self._out_buf and self.returncode is None and not self.stdout.closed:
                self._cond.wait(timeout=0.05)
            if not self._out_buf:
                return b""
            nl = self._out_buf.find(b"\n")
            end = (nl + 1) if nl != -1 else len(self._out_buf)
            if limit > 0:
                end = min(end, limit)
            out = bytes(self._out_buf[:end])
            del self._out_buf[:end]
            return out

    def _handle_read_err(self, size: int) -> bytes:
        with self._cond:
            while not self._err_buf and self.returncode is None and not self.stderr.closed:
                self._cond.wait(timeout=0.05)
            if not self._err_buf:
                return b""
            take = len(self._err_buf) if size < 0 else min(size, len(self._err_buf))
            out = bytes(self._err_buf[:take])
            del self._err_buf[:take]
            return out

    def poll(self) -> int | None:
        if self.returncode is not None:
            self.waited = True
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        if not self._ignore_terminate:
            self.finish(-15)

    def kill(self) -> None:
        self.killed = True
        self.finish(-9)

    def wait(self, timeout: float | None = None) -> int:
        if not self._exited.wait(timeout=timeout):
            raise subprocess.TimeoutExpired(self.cmd, timeout or 0)
        self.waited = True
        return int(self.returncode or 0)


# ---- Non-macOS in-process reused probe tests (Windows/Linux)


def test_non_macos_reuses_one_rtmidi_client_pair_and_sees_new_ports(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["Synth 0"], outs=["Synth 0"])
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    poller = service_daemon._BackgroundPoller(enabled=True)
    assert poller._port_present() is False
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1

    fake_rt.ins.append("FL MCP")
    fake_rt.outs.append("FL MCP")
    assert poller._port_present() is True
    ins, outs = bridge.list_ports()
    assert "FL MCP" in ins and "FL MCP" in outs
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1
    assert fake_rt.deleted_in == 0 and fake_rt.deleted_out == 0


def test_non_macos_concurrent_enumerations_are_serialized(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["FL MCP"], outs=["FL MCP"], delay_s=0.02)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def worker(kind: int) -> None:
        try:
            barrier.wait(timeout=5)
            for _ in range(3):
                if kind == 0:
                    assert service_daemon._BackgroundPoller()._port_present() is True
                elif kind == 1:
                    ins, outs = bridge.list_ports()
                    assert ins == ["FL MCP"] and outs == ["FL MCP"]
                elif kind == 2:
                    ok, ins, outs = install._mido_port_present("FL MCP")
                    assert ok and ins == ["FL MCP"] and outs == ["FL MCP"]
                else:
                    info = dashboard.doctor_info()
                    assert info["midi_port_found"] is True
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert fake_rt.max_active == 1
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1


def test_non_macos_probe_recovers_after_transient_get_ports_error(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["FL MCP"], outs=["FL MCP"], fail_get_ports_once=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(RuntimeError, match="transient backend reset"):
        bridge.list_ports()
    assert fake_rt.deleted_in == 1 and fake_rt.deleted_out == 1

    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])
    assert fake_rt.created_in == 2 and fake_rt.created_out == 2


def test_non_macos_shutdown_closes_probe_clients_and_blocks_late_polls(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["FL MCP"], outs=["FL MCP"])
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1

    bridge._close_port_probe()
    assert fake_rt.deleted_in == 1 and fake_rt.deleted_out == 1

    fake_rt.forbid_construct = True
    assert bridge.list_ports() == ([], [])
    assert service_daemon._BackgroundPoller()._port_present() is False


# ---- Isolated helper module & frozen dispatch tests


def test_midi_probe_serve_reuses_clients_resolves_api_recovers_and_exits_on_eof():
    fake_rt = _FakeRtMidi(ins=["IAC Driver Bus 1"], outs=["IAC Driver Bus 1"])
    stdin = io.StringIO(
        json.dumps({"api": None})
        + "\n"
        + json.dumps({"api": "MACOSX_CORE"})
        + "\n"
        + json.dumps({"api": "NO_SUCH_API"})
        + "\n"
        + json.dumps({"api": "MACOSX_CORE"})
        + "\n"
    )
    stdout = io.StringIO()
    rc = _midi_probe.serve(stdin, stdout, rtmidi_mod=fake_rt)
    assert rc == 0
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert replies[0] == {
        "ok": True,
        "inputs": ["IAC Driver Bus 1"],
        "outputs": ["IAC Driver Bus 1"],
    }
    assert replies[1] == {
        "ok": True,
        "inputs": ["IAC Driver Bus 1"],
        "outputs": ["IAC Driver Bus 1"],
    }
    assert replies[2]["ok"] is False and "unknown API" in replies[2]["error"]
    assert replies[3] == {
        "ok": True,
        "inputs": ["IAC Driver Bus 1"],
        "outputs": ["IAC Driver Bus 1"],
    }
    # First call used UNSPECIFIED, second switched to MACOSX_CORE, fourth reused MACOSX_CORE.
    assert fake_rt.created_in == 2 and fake_rt.created_out == 2
    assert fake_rt.deleted_in == 2 and fake_rt.deleted_out == 2
    assert fake_rt.apis == [
        fake_rt.API_UNSPECIFIED,
        fake_rt.API_UNSPECIFIED,
        fake_rt.API_MACOSX_CORE,
        fake_rt.API_MACOSX_CORE,
    ]


def test_frozen_probe_command_and_app_dispatch_do_not_enter_ui_or_cli(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert bridge._probe_command() == [sys.executable, "-m", "fl_mcp._midi_probe"]

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert bridge._probe_command() == [sys.executable, "--midi-probe"]

    called: list[list[str]] = []
    monkeypatch.setattr(
        _midi_probe, "main", lambda argv=None: (called.append(list(argv or [])), 0)[1]
    )
    monkeypatch.setattr(
        app, "launch_app", lambda **kwargs: pytest.fail("probe must not launch Studio UI")
    )
    monkeypatch.setattr(cli, "main", lambda argv=None: pytest.fail("probe must not enter CLI"))
    with pytest.raises(SystemExit) as exc:
        app.main(["--midi-probe"])
    assert exc.value.code == 0 and called == [[]]


# ---- macOS isolated worker unit tests (fake Popen, zero OS subprocesses)


def test_macos_isolated_worker_reuses_one_worker_and_serializes_callers(monkeypatch):
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt, api="MACOSX_CORE")
    monkeypatch.setattr(sys, "platform", "darwin")

    state = {"ports": ["Synth"], "active": 0, "max_active": 0}
    guard = threading.Lock()
    spawned: list[_FakePopen] = []

    def handler(_proc: _FakePopen, req: dict[str, Any]) -> bytes:
        assert req == {"api": "MACOSX_CORE"}
        with guard:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        try:
            time.sleep(0.015)
            ports = list(state["ports"])
            return (json.dumps({"ok": True, "inputs": ports, "outputs": ports}) + "\n").encode()
        finally:
            with guard:
                state["active"] -= 1

    def factory(cmd: list[str], **_kwargs: Any) -> _FakePopen:
        proc = _FakePopen(cmd, handler=handler)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", factory)

    poller = service_daemon._BackgroundPoller(enabled=True)
    assert poller._port_present() is False
    state["ports"].append("IAC Driver Bus 1")

    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def run_caller(kind: int) -> None:
        try:
            barrier.wait(timeout=5)
            for _ in range(2):
                if kind == 0:
                    assert poller._port_present() is True
                elif kind == 1:
                    ins, outs = bridge.list_ports()
                    assert "IAC Driver Bus 1" in ins and "IAC Driver Bus 1" in outs
                elif kind == 2:
                    ok, ins, outs = install._mido_port_present("FL MCP")
                    assert ok and "IAC Driver Bus 1" in ins and "IAC Driver Bus 1" in outs
                else:
                    doc = dashboard.doctor_info()
                    assert doc["midi_port_found"] is True
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=run_caller, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert len(spawned) == 1
    assert state["max_active"] == 1
    assert fake_rt.created_in == 0 and fake_rt.created_out == 0


def test_macos_isolated_worker_initial_abort_and_success_then_abort_with_recovery(
    monkeypatch, capsys
):
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")

    crash_msg = (
        b"libc++abi: terminating due to unexpected exception of type RtMidiError:\n"
        b"MidiInCore::initialize: error creating OS-X MIDI client object (-50).\n"
    )
    spawned: list[_FakePopen] = []
    # Explicit phase control (avoids coupling to internal doctor_info sub-calls):
    # - abort_first: immediate native abort on first request (covers all 5 discovery callers)
    # - ok_then_abort: first request succeeds, second aborts (proves prior success != safety)
    # - healthy: recovery worker
    phase = {"mode": "abort_first"}

    def factory(cmd: list[str], **_kwargs: Any) -> _FakePopen:
        mode = phase["mode"]
        calls = {"n": 0}

        def handler(proc: _FakePopen, _req: dict[str, Any]) -> bytes | None:
            calls["n"] += 1
            if mode == "abort_first" or (mode == "ok_then_abort" and calls["n"] >= 2):
                proc.emit_stderr(crash_msg)
                proc.finish(-6)
                return None
            return (
                json.dumps(
                    {"ok": True, "inputs": ["IAC Driver Bus 1"], "outputs": ["IAC Driver Bus 1"]}
                )
                + "\n"
            ).encode()

        proc = _FakePopen(cmd, handler=handler)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", factory)

    # 1) Initial abort across all 5 discovery callers: parent survives, meaningful error, reaped.
    with pytest.raises(OSError, match=r"(?s)signal 6.*-50"):
        bridge.list_ports()
    assert service_daemon._BackgroundPoller()._port_present() is False
    with pytest.raises(bridge.FLError, match=r"(?s)signal 6.*-50"):
        bridge.Bridge()._open()
    assert install._mido_port_present("FL MCP") == (False, [], [])
    doc = dashboard.doctor_info()
    assert "signal 6" in doc["midi_error"] and "-50" in doc["midi_error"]
    assert doc["midi_port_found"] is False
    assert cli._doctor() == 1
    assert "-50" in capsys.readouterr().out
    assert len(spawned) >= 6 and all(p.waited for p in spawned)

    # 2) Prior healthy probe succeeds, then actual native abort happens on next call -> contained.
    phase["mode"] = "ok_then_abort"
    assert bridge.list_ports() == (["IAC Driver Bus 1"], ["IAC Driver Bus 1"])
    with pytest.raises(OSError, match=r"(?s)signal 6.*-50"):
        bridge.list_ports()
    assert spawned[-1].waited is True

    # 3) Recovery: next call spawns a fresh healthy worker and succeeds.
    phase["mode"] = "healthy"
    assert bridge.list_ports() == (["IAC Driver Bus 1"], ["IAC Driver Bus 1"])
    assert fake_rt.created_in == 0 and fake_rt.created_out == 0


def test_macos_isolated_worker_timeout_on_hung_read_and_blocked_write(monkeypatch):
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 0.15)
    monkeypatch.setattr(bridge, "_TERMINATE_WAIT_S", 0.05)
    monkeypatch.setattr(bridge, "_KILL_WAIT_S", 0.5)

    spawned: list[_FakePopen] = []

    def factory(cmd: list[str], **_kwargs: Any) -> _FakePopen:
        idx = len(spawned)
        if idx == 0:
            # Hangs during response read AND ignores SIGTERM -> must escalate to kill() + wait().
            proc = _FakePopen(
                cmd,
                handler=lambda _p, _r: None,
                ignore_terminate=True,
                exit_on_stdin_eof=False,
            )
        elif idx == 1:
            # Blocks during stdin write/flush -> must still time out and clean up.
            proc = _FakePopen(
                cmd,
                handler=lambda _p, _r: None,
                block_write=True,
                exit_on_stdin_eof=False,
            )
        else:
            proc = _FakePopen(
                cmd,
                handler=lambda _p, _r: (
                    b'{"ok": true, "inputs": ["FL MCP"], "outputs": ["FL MCP"]}\n'
                ),
            )
        spawned.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", factory)

    with pytest.raises(OSError, match="timed out"):
        bridge.list_ports()
    assert spawned[0].terminated and spawned[0].killed and spawned[0].waited

    with pytest.raises(OSError, match="timed out"):
        bridge.list_ports()
    assert spawned[1].terminated and spawned[1].waited

    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])


def test_macos_buffered_writer_blocked_write_timeout_and_shutdown_do_not_deadlock(monkeypatch):
    """Real io.BufferedWriter holds an internal lock during a blocked raw write; close() must
    terminate/reap the child before closing stdin so neither timeout nor shutdown deadlocks."""
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 0.18)
    monkeypatch.setattr(bridge, "_GRACEFUL_EOF_WAIT_S", 0.05)
    monkeypatch.setattr(bridge, "_TERMINATE_WAIT_S", 0.2)

    class _BlockingRawPipe(io.RawIOBase):
        def __init__(self, unblock: threading.Event, entered: threading.Event, events: list[str]):
            self._unblock = unblock
            self._entered = entered
            self._events = events

        def writable(self) -> bool:
            return True

        def write(self, b: bytes | bytearray | memoryview) -> int:
            self._events.append("raw_write_enter")
            self._entered.set()
            self._unblock.wait(timeout=5.0)
            raise BrokenPipeError("child terminated")

        def close(self) -> None:
            self._events.append("stdin_close")
            super().close()

    class _BufferedWritePopen:
        def __init__(self, cmd: list[str]) -> None:
            self.cmd = cmd
            self.events: list[str] = []
            self.write_entered = threading.Event()
            self._exited = threading.Event()
            self.returncode: int | None = None
            self.terminated = False
            self.waited = False
            # Real CPython BufferedWriter with small buffer forces raw write + internal lock hold.
            self.stdin = io.BufferedWriter(
                _BlockingRawPipe(self._exited, self.write_entered, self.events), buffer_size=8
            )
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.events.append("terminate")
            self.terminated = True
            self.returncode = -15
            self._exited.set()

        def kill(self) -> None:
            self.events.append("kill")
            self.returncode = -9
            self._exited.set()

        def wait(self, timeout: float | None = None) -> int:
            if not self._exited.wait(timeout=timeout):
                raise subprocess.TimeoutExpired(self.cmd, timeout or 0)
            self.waited = True
            return int(self.returncode or 0)

    spawned: list[Any] = []

    def factory(cmd: list[str], **_kwargs: Any) -> Any:
        if len(spawned) < 2:
            proc: Any = _BufferedWritePopen(cmd)
        else:
            proc = _FakePopen(
                cmd,
                handler=lambda _p, _r: (
                    b'{"ok": true, "inputs": ["FL MCP"], "outputs": ["FL MCP"]}\n'
                ),
            )
        spawned.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", factory)

    # 1) Timeout while real BufferedWriter.write/flush holds its lock: terminate precedes close.
    t0 = time.monotonic()
    with pytest.raises(OSError, match="timed out"):
        bridge.list_ports()
    assert time.monotonic() - t0 < 1.5
    p0 = spawned[0]
    assert p0.terminated and p0.waited and p0.stdin.closed
    assert p0.events.index("terminate") < p0.events.index("stdin_close")

    # 2) Concurrent shutdown while real BufferedWriter.write/flush is blocked: no deadlock.
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 5.0)
    out: list[Any] = []
    t = threading.Thread(target=lambda: out.append(bridge.list_ports()))
    t.start()
    deadline = time.monotonic() + 2.0
    while len(spawned) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(spawned) == 2 and spawned[1].write_entered.wait(timeout=2.0)

    t1 = time.monotonic()
    bridge._close_port_probe()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert time.monotonic() - t1 < 1.5
    assert out == [([], [])]
    p1 = spawned[1]
    assert p1.terminated and p1.waited and p1.stdin.closed
    assert p1.events.index("terminate") < p1.events.index("stdin_close")

    # 3) Recovery after reset: subsequent healthy call succeeds.
    bridge._reset_port_probe()
    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])


def test_macos_isolated_worker_drains_noisy_stderr_and_rejects_bad_protocol(monkeypatch):
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bridge, "_MAX_PROBE_LINE", 64)

    spawned: list[_FakePopen] = []

    def factory(cmd: list[str], **_kwargs: Any) -> _FakePopen:
        idx = len(spawned)
        if idx == 0:
            # 128 KB noisy stderr + oversized stdout line
            noisy = (b"X" * 131_072) + b"TAIL-MARKER-50\n"
            proc = _FakePopen(
                cmd,
                handler=lambda _p, _r: b"{" + b"a" * 200 + b"}\n",
                initial_stderr=noisy,
            )
        elif idx == 1:
            proc = _FakePopen(cmd, handler=lambda _p, _r: b"not-json\n")
        else:
            proc = _FakePopen(
                cmd,
                handler=lambda _p, _r: (
                    b'{"ok": true, "inputs": ["FL MCP"], "outputs": ["FL MCP"]}\n'
                ),
            )
        spawned.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", factory)

    with pytest.raises(OSError, match="exceeded 64 bytes"):
        bridge.list_ports()
    assert spawned[0].waited

    with pytest.raises(OSError, match="malformed JSON"):
        bridge.list_ports()
    assert spawned[1].waited

    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])


def test_macos_isolated_worker_shutdown_while_probing_and_spawn_race(monkeypatch):
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 5.0)
    monkeypatch.setattr(bridge, "_GRACEFUL_EOF_WAIT_S", 0.05)
    monkeypatch.setattr(bridge, "_TERMINATE_WAIT_S", 0.2)

    # Part A: shutdown while a probe is actively blocked in flight must not deadlock on _PORT_LOCK.
    started_read = threading.Event()
    spawned: list[_FakePopen] = []

    def blocking_factory(cmd: list[str], **_kwargs: Any) -> _FakePopen:
        def handler(_p: _FakePopen, _r: dict[str, Any]) -> None:
            started_read.set()
            return None

        proc = _FakePopen(cmd, handler=handler, exit_on_stdin_eof=False)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", blocking_factory)

    out: list[Any] = []
    t = threading.Thread(target=lambda: out.append(bridge.list_ports()))
    t.start()
    assert started_read.wait(timeout=2.0)

    t0 = time.monotonic()
    bridge._close_port_probe()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert time.monotonic() - t0 < 1.5
    assert out == [([], [])]
    assert spawned[0].terminated and spawned[0].waited

    # Late daemon polls after shutdown never respawn a worker.
    assert bridge.list_ports() == ([], [])
    assert len(spawned) == 1

    # Part B: concurrent shutdown racing with worker spawn must discard the new worker immediately.
    bridge._reset_port_probe()
    spawn_entered = threading.Event()
    allow_spawn_return = threading.Event()
    raced: list[_FakePopen] = []

    def racing_factory(cmd: list[str], **_kwargs: Any) -> _FakePopen:
        spawn_entered.set()
        allow_spawn_return.wait(timeout=2.0)
        proc = _FakePopen(
            cmd,
            handler=lambda _p, _r: b'{"ok": true, "inputs": ["FL MCP"], "outputs": ["FL MCP"]}\n',
        )
        raced.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", racing_factory)
    raced_out: list[Any] = []
    t2 = threading.Thread(target=lambda: raced_out.append(bridge.list_ports()))
    t2.start()
    assert spawn_entered.wait(timeout=2.0)
    bridge._close_port_probe()
    allow_spawn_return.set()
    t2.join(timeout=2.0)
    assert not t2.is_alive()
    assert raced_out == [([], [])]
    assert len(raced) == 1 and raced[0].waited
    assert bridge._PORT_WORKER is None


# ---- Real fake-child subprocess smoke tests (harmless os._exit(134), zero MIDI/FL)


def test_macos_real_fake_child_initial_exit_success_then_exit_and_recovery(monkeypatch, tmp_path):
    """Exercise OS pipes, stderr draining, reaping, and recovery with harmless os._exit(134)."""
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 5.0)

    script = tmp_path / "fake_probe_child.py"
    script.write_text(
        "import json, os, sys\n"
        "mode = sys.argv[1]\n"
        "count = 0\n"
        "err = 'MidiInCore::initialize: error creating OS-X MIDI client object (-50).\\n'\n"
        "ok = {'ok': True, 'inputs': ['IAC Driver Bus 1'], 'outputs': ['IAC Driver Bus 1']}\n"
        "for line in sys.stdin:\n"
        "    if not line.strip():\n"
        "        continue\n"
        "    count += 1\n"
        "    if mode == 'abort_first' or (mode == 'ok_then_abort' and count >= 2):\n"
        "        sys.stderr.write(err)\n"
        "        sys.stderr.flush()\n"
        "        os._exit(134)\n"
        "    sys.stdout.write(json.dumps(ok) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )

    modes = ["abort_first", "ok_then_abort", "healthy"]
    procs: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def smoke_popen(_cmd: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        mode = modes[min(len(procs), len(modes) - 1)]
        proc = real_popen([sys.executable, str(script), mode], **kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", smoke_popen)

    # 1) Initial os._exit(134) is contained; parent survives with exit code & stderr, child reaped.
    with pytest.raises(OSError, match=r"exit 134.*-50"):
        bridge.list_ports()
    assert procs[0].poll() == 134

    # 2) First lookup succeeds, second lookup exits 134 -> contained & reaped.
    assert bridge.list_ports() == (["IAC Driver Bus 1"], ["IAC Driver Bus 1"])
    with pytest.raises(OSError, match=r"exit 134.*-50"):
        bridge.list_ports()
    assert procs[1].poll() == 134

    # 3) Recovery with fresh healthy child, then clean shutdown reaps it with exit 0.
    assert bridge.list_ports() == (["IAC Driver Bus 1"], ["IAC Driver Bus 1"])
    assert service_daemon._BackgroundPoller()._port_present() is True
    bridge._close_port_probe()
    assert procs[2].poll() == 0
    assert fake_rt.created_in == 0 and fake_rt.created_out == 0


def test_macos_real_fake_child_timeout_and_shutdown_while_probing(monkeypatch, tmp_path):
    """Verify bounded timeout and concurrent shutdown kill+reap a hung real child process."""
    fake_rt = _FakeRtMidi(forbid_construct=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 0.35)
    monkeypatch.setattr(bridge, "_GRACEFUL_EOF_WAIT_S", 0.05)
    monkeypatch.setattr(bridge, "_TERMINATE_WAIT_S", 0.3)

    hung = tmp_path / "hung_probe_child.py"
    hung.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

    procs: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def hung_popen(_cmd: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen([sys.executable, str(hung)], **kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(bridge, "_POPEN_FACTORY", hung_popen)

    # 1) Hung child hits bounded timeout and is killed & reaped.
    t0 = time.monotonic()
    with pytest.raises(OSError, match="timed out"):
        bridge.list_ports()
    assert time.monotonic() - t0 < 3.0
    assert len(procs) == 1 and procs[0].poll() is not None

    # 2) Shutdown while probing a hung child unblocks promptly and kills & reaps it.
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 5.0)
    out: list[Any] = []
    t = threading.Thread(target=lambda: out.append(bridge.list_ports()))
    t.start()
    deadline = time.monotonic() + 2.0
    while len(procs) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(procs) == 2

    t1 = time.monotonic()
    bridge._close_port_probe()
    t.join(timeout=3.0)
    assert not t.is_alive()
    assert time.monotonic() - t1 < 2.0
    assert out == [([], [])]
    assert procs[1].poll() is not None

    # 3) Real non-reading child + oversized request filling OS pipe buffer (blocked BufferedWriter).
    bridge._reset_port_probe()
    _install_fake_rtmidi(monkeypatch, fake_rt, api="A" * 262_144)
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 0.35)
    t2 = time.monotonic()
    with pytest.raises(OSError, match="timed out"):
        bridge.list_ports()
    assert time.monotonic() - t2 < 3.0
    assert len(procs) == 3 and procs[2].poll() is not None

    # 4) Concurrent shutdown while real OS pipe write is blocked on non-reading child.
    monkeypatch.setattr(bridge, "PROBE_TIMEOUT_S", 5.0)
    out2: list[Any] = []
    t_wr = threading.Thread(target=lambda: out2.append(bridge.list_ports()))
    t_wr.start()
    deadline2 = time.monotonic() + 2.0
    while len(procs) < 4 and time.monotonic() < deadline2:
        time.sleep(0.02)
    assert len(procs) == 4
    time.sleep(0.05)

    t3 = time.monotonic()
    bridge._close_port_probe()
    t_wr.join(timeout=3.0)
    assert not t_wr.is_alive()
    assert time.monotonic() - t3 < 2.0
    assert out2 == [([], [])]
    assert procs[3].poll() is not None


def test_all_product_port_listing_routes_through_bridge_list_ports():
    root = Path(__file__).resolve().parents[1] / "src" / "fl_mcp"
    direct: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "bridge.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "get_output_names" in text or "get_input_names" in text:
            direct.append(path.relative_to(root).as_posix())
    assert direct == []
