import os
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("FL_MCP_DESKTOP", "0")
# the FL script would otherwise exchange files in the source tree it is loaded from
os.environ.setdefault("FL_MCP_BOX", "0")

from tests.fakefl import FakeFL, LoopbackBridge, load_script  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_menu(monkeypatch):
    from fl_mcp import popupkeys

    monkeypatch.setattr(popupkeys, "window", lambda: 0)


@pytest.fixture(autouse=True)
def no_real_window(monkeypatch):
    # an open FL Studio would give its project's name to the fake one
    monkeypatch.setattr("fl_mcp.capture.fl_windows", lambda: [])
    monkeypatch.setattr("fl_mcp.tap.program", lambda: None)


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path_factory):
    # the traffic log, the snapshot the Studio shows and plans go to ~/.fl-mcp unless a test says
    # otherwise. Path.home() reads USERPROFILE on Windows and HOME elsewhere.
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    for name in ("FL_MCP_DIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def no_real_midi(monkeypatch):
    # with FL Studio open, a test that gets to the port reads and writes the user's project
    import mido

    def refuse(*args, **kwargs):
        raise OSError("tests do not open MIDI ports")

    for name in ("open_output", "open_input", "open_ioport"):
        monkeypatch.setattr(mido, name, refuse)
    for name in ("get_output_names", "get_input_names", "get_ioport_names"):
        monkeypatch.setattr(mido, name, lambda: [])
    if "fl_mcp.bridge" in sys.modules:
        sys.modules["fl_mcp.bridge"]._reset_port_probe()
    yield
    if "fl_mcp.bridge" in sys.modules:
        sys.modules["fl_mcp.bridge"]._reset_port_probe()


@pytest.fixture(autouse=True)
def isolated_fl_user_dir(monkeypatch, tmp_path_factory):
    # install.targets() resolves the real FL Studio user folder; a test that writes there
    # replaces the controller script FL loads.
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(tmp_path_factory.mktemp("fl") / "FL Studio"))


@pytest.fixture(autouse=True)
def nothing_kept_for_the_page(monkeypatch):
    if "fl_mcp.dashboard" in sys.modules:
        monkeypatch.setattr("fl_mcp.dashboard._KEPT", {})


@pytest.fixture(autouse=True)
def isolated_draft(monkeypatch, tmp_path_factory):
    # draft mode is a file under the data folder: a test must never read or flip the user's own
    from fl_mcp import draft

    path = tmp_path_factory.mktemp("draft") / "draft.json"
    monkeypatch.setattr(draft, "_path", lambda: path)
    monkeypatch.setattr(draft, "_CACHE", None)


@pytest.fixture
def fl(monkeypatch):
    fake = FakeFL()
    fake.install(monkeypatch)
    script = load_script()
    bridge = LoopbackBridge(script, fake)
    return SimpleNamespace(fake=fake, script=script, bridge=bridge, call=bridge.call)


@pytest.fixture
def anyio_backend():
    return "asyncio"
