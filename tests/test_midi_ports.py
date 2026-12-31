"""Tests for serialized, reused MIDI port discovery and macOS CoreMIDI abort guard."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from fl_mcp import bridge, cli, dashboard, install, service_daemon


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
        return [self.API_MACOSX_CORE, self.API_LINUX_ALSA, self.API_WINDOWS_MM]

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
            raise AssertionError("rtmidi.MidiIn must not be constructed when CoreMIDI fails")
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
            raise AssertionError("rtmidi.MidiOut must not be constructed when CoreMIDI fails")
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
        raise AssertionError("unpatched rtmidi path should reuse probe client, not call mido")

    def _backend_out(self) -> list[str]:
        raise AssertionError("unpatched rtmidi path should reuse probe client, not call mido")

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
    if hasattr(bridge, "_reset_port_probe"):
        bridge._reset_port_probe()
    return stub


def test_repeated_polling_reuses_one_rtmidi_client_pair_and_sees_new_ports(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["Synth 0"], outs=["Synth 0"])
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    poller = service_daemon._BackgroundPoller(enabled=True)
    assert poller._port_present() is False
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1

    # Port appears later; reused clients must observe it without recreating MidiIn/MidiOut.
    fake_rt.ins.append("FL MCP")
    fake_rt.outs.append("FL MCP")
    assert poller._port_present() is True
    ins, outs = bridge.list_ports()
    assert "FL MCP" in ins and "FL MCP" in outs
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1
    assert fake_rt.deleted_in == 0 and fake_rt.deleted_out == 0


def test_concurrent_poller_bridge_and_dashboard_enumerations_are_serialized(monkeypatch):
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


def test_macos_coremidi_error_50_aborts_are_prevented_and_recovers(monkeypatch, capsys):
    fake_rt = _FakeRtMidi(
        ins=["IAC Driver Bus 1"], outs=["IAC Driver Bus 1"], forbid_construct=True
    )
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "darwin")

    state = {"status": -50, "creates": 0, "disposes": 0, "releases": 0}

    class _FakeCF:
        def __init__(self) -> None:
            self.CFStringCreateWithCString = SimpleNamespace(argtypes=None, restype=None)
            self.CFRelease = SimpleNamespace(argtypes=None, restype=None)

            def _create(_alloc, raw: bytes, _enc: int) -> int:
                assert raw
                return 0x1234

            def _release(ptr: int) -> None:
                if ptr:
                    state["releases"] += 1

            self.CFStringCreateWithCString = _create
            self.CFRelease = _release

    class _FakeCM:
        def __init__(self) -> None:
            def _create(name_ptr, _notify, _refcon, out_ptr) -> int:
                assert name_ptr == 0x1234
                state["creates"] += 1
                if state["status"] == 0:
                    out_ptr._obj.value = 77
                return state["status"]

            def _dispose(client_ref: int) -> int:
                if client_ref:
                    state["disposes"] += 1
                return 0

            self.MIDIClientCreate = _create
            self.MIDIClientDispose = _dispose

    fake_cf, fake_cm = _FakeCF(), _FakeCM()

    def fake_cdll(path: str):
        if "CoreMIDI" in path:
            return fake_cm
        if "CoreFoundation" in path:
            return fake_cf
        raise OSError(f"unexpected library: {path}")

    monkeypatch.setattr(ctypes, "CDLL", fake_cdll)

    # While MIDIClientCreate returns -50, rtmidi.MidiIn/MidiOut are never constructed.
    with pytest.raises(OSError, match="-50"):
        bridge.list_ports()
    assert service_daemon._BackgroundPoller()._port_present() is False
    with pytest.raises(bridge.FLError, match="-50"):
        bridge.Bridge()._open()
    doc = dashboard.doctor_info()
    assert "-50" in doc["midi_error"] and doc["midi_port_found"] is False
    ok, ins, outs = install._mido_port_present()
    assert (ok, ins, outs) == (False, [], [])
    assert cli._doctor() == 1
    assert "-50" in capsys.readouterr().out
    assert fake_rt.created_in == 0 and fake_rt.created_out == 0
    assert state["creates"] >= 6 and state["releases"] == state["creates"]
    assert state["disposes"] == 0

    # Once CoreMIDI recovers, preflight succeeds once, disposes its probe client, and caches rtmidi.
    state["status"] = 0
    fake_rt.forbid_construct = False
    ins, outs = bridge.list_ports()
    assert ins == ["IAC Driver Bus 1"] and outs == ["IAC Driver Bus 1"]
    assert state["disposes"] == 1
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1

    # Subsequent calls skip preflight and reuse the cached rtmidi probe clients.
    creates_before = state["creates"]
    ins2, outs2 = bridge.list_ports()
    assert ins2 == ["IAC Driver Bus 1"] and outs2 == ["IAC Driver Bus 1"]
    assert state["creates"] == creates_before
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1


def test_shutdown_closes_probe_clients_and_blocks_late_daemon_polls(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["FL MCP"], outs=["FL MCP"])
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])
    assert fake_rt.created_in == 1 and fake_rt.created_out == 1

    bridge._close_port_probe()
    assert fake_rt.deleted_in == 1 and fake_rt.deleted_out == 1

    # A daemon thread waking during interpreter exit gets empty lists without touching rtmidi.
    fake_rt.forbid_construct = True
    assert bridge.list_ports() == ([], [])
    assert service_daemon._BackgroundPoller()._port_present() is False


def test_probe_recovers_after_transient_get_ports_error(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["FL MCP"], outs=["FL MCP"], fail_get_ports_once=True)
    _install_fake_rtmidi(monkeypatch, fake_rt)
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(RuntimeError, match="transient backend reset"):
        bridge.list_ports()
    assert fake_rt.deleted_in == 1 and fake_rt.deleted_out == 1

    assert bridge.list_ports() == (["FL MCP"], ["FL MCP"])
    assert fake_rt.created_in == 2 and fake_rt.created_out == 2


def test_macos_explicit_non_coremidi_api_skips_coremidi_preflight(monkeypatch):
    fake_rt = _FakeRtMidi(ins=["JACK In"], outs=["JACK Out"])
    fake_rt.get_compiled_api = lambda: [fake_rt.API_MACOSX_CORE, fake_rt.API_UNIX_JACK]
    _install_fake_rtmidi(monkeypatch, fake_rt, api="UNIX_JACK")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        ctypes, "CDLL", lambda path: pytest.fail(f"CoreMIDI preflight should not run: {path}")
    )

    assert bridge.list_ports() == (["JACK In"], ["JACK Out"])
    assert fake_rt.apis == [fake_rt.API_UNIX_JACK, fake_rt.API_UNIX_JACK]


def test_all_product_port_listing_routes_through_bridge_list_ports():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "fl_mcp"
    direct: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "bridge.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "get_output_names" in text or "get_input_names" in text:
            direct.append(path.relative_to(root).as_posix())
    assert direct == []
