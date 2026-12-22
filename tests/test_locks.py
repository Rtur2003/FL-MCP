"""Several server processes share one MIDI port and one FL Studio."""

import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from fl_mcp import bridge, locks

SRC = str(Path(bridge.__file__).resolve().parents[1])


def python(code, *args):
    return subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(code), SRC, *map(str, args)],
        stdout=subprocess.PIPE,
        text=True,
    )


def test_no_two_processes_hold_the_port_together(tmp_path):
    log = tmp_path / "log"
    log.touch()
    code = """
        import os, sys, time
        sys.path.insert(0, sys.argv[1])
        from fl_mcp import locks
        turn = locks.PortTurn("FL MCP")
        print("ready", flush=True)
        for _ in range(25):
            with turn(120) as state:
                state["frame"] = state["frame"] % 127 + 1
                with open(sys.argv[2], "a") as fh:
                    fh.write(f"in {os.getpid()} {state['frame']}\\n")
                    fh.flush()
                    time.sleep(0.002)
                    fh.write(f"out {os.getpid()} {state['frame']}\\n")
    """
    running = [python(code, log) for _ in range(3)]
    for p in running:
        p.communicate(timeout=240)
        assert p.returncode == 0
    lines = log.read_text().splitlines()
    assert len(lines) == 150
    pairs = list(zip(lines[::2], lines[1::2], strict=True))
    assert all(a.split()[1:] == b.split()[1:] for a, b in pairs)
    assert [int(a.split()[2]) for a, _ in pairs] == list(range(1, 76))  # one count for all


def test_who_waits_comes_before_who_had_its_turn():
    code = """
        import sys, time
        sys.path.insert(0, sys.argv[1])
        from fl_mcp import locks
        turn = locks.PortTurn("FL MCP")
        print("ready", flush=True)
        end = time.monotonic() + 60
        while time.monotonic() < end:  # asks again at once, always
            with turn(60) as state:
                if state["frame"] == 100:
                    break
                time.sleep(0.02)
    """
    greedy = python(code)
    assert greedy.stdout.readline() == "ready\n"
    turn = locks.PortTurn("FL MCP")
    time.sleep(0.2)
    for frame in (1, 2, 3, 4, 100):
        with turn(30) as state:
            state["frame"] = frame
    greedy.communicate(timeout=90)
    assert greedy.returncode == 0


def test_a_process_that_dies_lets_go_and_one_that_hangs_is_named(monkeypatch):
    code = """
        import sys, time
        sys.path.insert(0, sys.argv[1])
        from fl_mcp import locks
        with locks.PortTurn("FL MCP")(5):
            print("ready", flush=True)
            time.sleep(120)
    """
    other = python(code)
    try:
        assert other.stdout.readline() == "ready\n"
        turn = locks.PortTurn("FL MCP")
        with pytest.raises(locks.Held) as err, turn(0.2):
            pass
        assert int(str(err.value)) > 0
    finally:
        other.kill()
        other.wait(30)
    with turn(10) as state:
        assert state is not None


class Wire(bridge.Bridge):
    """A bridge whose far end answers with the frame's number."""

    def _open(self):
        self._out = self._out or object()
        self._turn = self._turn or locks.PortTurn(self.port)

    def _send(self, pairs):
        self.sent = time.perf_counter()
        fid = pairs[0][1]
        body = bridge.dumps({"ok": 1, "r": {"proto": 1, "ver": 99, "fid": fid}})
        for cc, value in bridge.encode(fid, body):
            self._on_cc(cc, value)


def test_a_second_client_goes_on_from_the_first_ones_frame():
    one, two = Wire(port="FL MCP"), Wire(port="FL MCP")
    one._fid = two._fid = 50
    seen = [c.call({"o": "ping"})["fid"] for c in (one, two, two, one, two)]
    assert seen == [51, 52, 53, 54, 55]  # FL answers a repeated number from memory


def test_a_second_client_waits_for_the_echo_of_the_first_ones_answer(monkeypatch):
    monkeypatch.setattr(bridge, "ECHO_GAP_MIN", 0.05)
    one, two = Wire(port="FL MCP"), Wire(port="FL MCP")
    one.call({"o": "ping"})
    two.call({"o": "ping"})
    assert two.sent - one.sent > 0.045


def test_a_port_that_stays_busy_is_an_error_with_a_way_out(monkeypatch):
    monkeypatch.setattr(bridge, "TURN_S", 0.1)
    turn = locks.PortTurn("FL MCP")
    with (
        turn(5),
        pytest.raises(bridge.FLError, match=r"is busy: another FL-MCP process \(id \d+\)"),
    ):
        Wire(port="FL MCP").call({"o": "ping"})
    assert Wire(port="FL MCP").call({"o": "ping"})["proto"] == 1


def test_without_a_home_folder_the_port_still_works(monkeypatch, tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text(json.dumps({}))
    monkeypatch.setattr(Path, "home", lambda: blocked)
    assert Wire(port="FL MCP").call({"o": "ping"})["proto"] == 1
