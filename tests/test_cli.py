import argparse
import json
import os
import re
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from fl_mcp import cli, paths
from fl_mcp.bridge import Bridge, FLError
from fl_mcp.install import DEVICE, PYSCRIPT, install, targets
from tests.names import NAMES

pytestmark = pytest.mark.anyio


@pytest.fixture
def fl_home(tmp_path):
    root = tmp_path / "Image-Line" / "FL Studio"
    (root / "Settings").mkdir(parents=True)
    return root


def test_install_copies_both_scripts(fl_home, tmp_path):
    notes = tmp_path / "shared notes"
    written = install(fl_home, notes)
    device, script = targets(fl_home)
    assert written == [device, script] and notes.is_dir()
    assert device.parent == fl_home / "Settings" / "Hardware" / "FLMCP"
    assert script.parent == fl_home / "Settings" / "Piano roll scripts"
    source = os.path.join(os.path.dirname(cli.__file__), "fl")
    assert (
        device.read_text(encoding="utf-8")
        == open(os.path.join(source, DEVICE), encoding="utf-8").read()
    )
    text = script.read_text(encoding="utf-8")
    assert f"DIR = {json.dumps(str(notes))}" in text and '"@DIR@"' not in text
    assert script.name == PYSCRIPT
    compile(text, "FL MCP.pyscript", "exec")


def test_relative_notes_dir_is_stored_as_an_absolute_path(fl_home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    install(fl_home, "rel/notes")
    text = targets(fl_home)[1].read_text(encoding="utf-8")
    assert f"DIR = {json.dumps(str(tmp_path / 'rel' / 'notes'))}" in text


def test_data_dir_is_absolute_and_overridable(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FL_MCP_DIR", "shared")
    assert paths.data_dir() == tmp_path / "shared"
    monkeypatch.delenv("FL_MCP_DIR")
    assert paths.data_dir().name == ".fl-mcp" and paths.data_dir().is_absolute()


def test_install_is_repeatable_and_requires_fl_user_data(fl_home, tmp_path):
    install(fl_home, tmp_path / "n")
    install(fl_home, tmp_path / "n")
    with pytest.raises(SystemExit, match="not found"):
        install(tmp_path / "nowhere", tmp_path / "n")


def test_cli_install(fl_home, tmp_path, capsys):
    cli.main(["install", "--fl-dir", str(fl_home), "--notes-dir", str(tmp_path / "n")])
    out = capsys.readouterr().out
    assert out.count("installed") == 2 and "Restart FL Studio" in out
    assert out.rstrip().endswith(cli.SUPPORT)


def test_cli_help_lists_commands(capsys):
    with pytest.raises(SystemExit) as info:
        cli.main(["--help"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert all(word in out for word in ("serve", "install", "doctor"))
    assert "https://github.com/sponsors/Rtur2003" in " ".join(out.split())


def test_cli_says_its_version(capsys):
    with pytest.raises(SystemExit) as done:
        cli.main(["--version"])
    assert done.value.code == 0 and capsys.readouterr().out.strip() == f"fl-mcp {cli.__version__}"


def test_doctor_reports_each_layer(monkeypatch, fl_home, capsys):
    from fl_mcp.bridge import SCRIPT_VERSION
    from tests.test_bridge import FakeMido

    monkeypatch.setitem(sys.modules, "mido", FakeMido(["FL MCP 1"], ["FL MCP 1"]))
    monkeypatch.setattr(paths, "fl_user_dir", lambda: fl_home)
    monkeypatch.setattr(
        Bridge,
        "call",
        lambda self, req: {"fl": "Producer v25", "api": 37, "ver": SCRIPT_VERSION, "proto": 1},
    )
    assert cli._doctor() == 0
    out = capsys.readouterr().out
    assert "port 'FL MCP': found" in out and "FL script   : missing" in out
    assert "piano roll  : missing" in out
    assert f"FL Studio   : ok, Producer v25 (API 37, script v{SCRIPT_VERSION})" in out
    assert "listen      : " in out and "draft mode" not in out
    install(fl_home, fl_home / "n")
    from fl_mcp import draft, listen

    draft.set_on(True)
    draft.add("fl_set", {"kind": "mixer", "index": 1, "volume": 0.5}, "edit")
    monkeypatch.setattr(listen, "missing", lambda: "listening needs the soundcard package")
    cli._doctor()
    out = capsys.readouterr().out
    assert "FL script   : ok" in out
    assert "listen      : listening needs the soundcard package" in out
    assert "draft mode  : ON, 1 staged: edits wait for fl_transport action=apply" in out
    draft.set_on(False)

    from fl_mcp.install import targets

    targets(fl_home)[0].write_text("VERSION = 1\n", encoding="utf-8")
    cli._doctor()
    assert f"FL script   : OUTDATED v1 (need v{SCRIPT_VERSION})" in capsys.readouterr().out

    def silent(self, req):
        raise FLError("No answer from FL Studio")

    monkeypatch.setattr(Bridge, "call", silent)
    assert cli._doctor() == 1
    assert "FL Studio   : No answer" in capsys.readouterr().out


def test_doctor_without_midi_backend(monkeypatch, capsys):
    class Broken:
        def get_output_names(self):
            raise RuntimeError("no ALSA")

    monkeypatch.setitem(sys.modules, "mido", Broken())
    assert cli._doctor() == 1 and "MIDI backend: FAILED (no ALSA)" in capsys.readouterr().out


async def test_real_stdio_server_speaks_mcp():
    env = {**os.environ, "FL_MCP_TIMEOUT": "0.2", "FL_MCP_PORT": "no such port"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "fl_mcp"], env=env)
    async with Client(params) as client:
        assert len((await client.list_tools()).tools) == len(NAMES)
        api = await client.call_tool("fl_api", {"module": "transport", "query": "isplaying"})
        assert api.content[0].text == "isPlaying()->bool"
        status = await client.call_tool("fl_status", {})
    assert (
        status.is_error
        and "MIDI" in status.content[0].text
        or "FL Studio" in status.content[0].text
    )


# ---- selftest, desktop, config, setup


ARCHIVE = "https://github.com/Rtur2003/FL-MCP/archive/main.zip"


def test_no_text_sends_anyone_to_a_package_name_that_is_not_ours():
    """fl-mcp is not on PyPI: `uvx fl-mcp` fails today and runs a stranger's code tomorrow. And
    python-rtmidi has to be compiled on a Python later than 3.12."""
    root = Path(__file__).resolve().parents[1]
    files = [root / "README.md", *root.glob("docs/*.md"), *root.glob("packaging/*.py")]
    for folder in ("src/fl_mcp", "plugin", "scripts"):
        files += [
            p for p in (root / folder).rglob("*") if p.suffix in (".py", ".md", ".html", ".json")
        ]
    commands = 0
    for path in files:
        for line in path.read_text("utf-8").splitlines():
            for said in re.findall(
                r"(?:uvx|uv tool install|pip install) [^`]*?fl-mcp\b[^`]*", line
            ):
                commands += 1
                assert "--python" in said and (ARCHIVE in said or "{" in said), (path, said)
    assert commands >= 5


def test_what_runs_now_is_what_a_client_is_given(monkeypatch, tmp_path):
    from fl_mcp import clients

    installed = str(tmp_path / "bin" / "fl-mcp")
    monkeypatch.setattr(clients.shutil, "which", lambda name: installed)
    assert clients.command() == (installed, [])
    # `uvx ... fl-mcp setup --write`: uv empties its cache without asking
    cached = tmp_path / "uv" / "cache" / "archive-v0" / "ahVH_FgH" / "bin"
    monkeypatch.setattr(
        clients.shutil, "which", lambda name: str(cached / name) if name == "fl-mcp" else name
    )
    monkeypatch.setattr(clients.sys, "executable", str(cached / "python"))
    assert clients.command() == (
        "uvx",
        ["--python", "3.12", "--from", f"fl-mcp[audio] @ {ARCHIVE}", "fl-mcp"],
    )
    monkeypatch.setattr(clients.shutil, "which", lambda name: None)
    monkeypatch.setattr(clients.sys, "executable", str(tmp_path / "venv" / "python"))
    assert clients.command() == (str(tmp_path / "venv" / "python"), ["-m", "fl_mcp"])


def test_a_free_build_does_not_offer_to_sign_in(monkeypatch, capsys):
    monkeypatch.setenv("FL_MCP_SERVICE", "")
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    assert "doctor" in text and "licence" not in text and "credits" not in text
    monkeypatch.setenv("FL_MCP_SERVICE", "https://licence.example.com")
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "licence key" in capsys.readouterr().out


def test_config_prints_ready_text_for_every_client(capsys):
    from fl_mcp import clients

    args = ["--python", "3.12", "--from", f"fl-mcp[audio] @ {ARCHIVE}", "fl-mcp"]
    for name in clients.CLIENTS:
        where, text = clients.snippet(name, "git")
        if name == "claude-code":
            assert text.startswith("claude mcp add --scope user fl-studio -- ") and "fl-mcp" in text
        elif name == "codex":
            assert text.startswith("[mcp_servers.fl-studio]") and 'args = ["--python"' in text
            if sys.version_info >= (3, 11):
                import tomllib

                assert tomllib.loads(text)["mcp_servers"]["fl-studio"]["args"][-1] == "fl-mcp"
        elif name == "opencode":
            doc = json.loads(text)
            server = doc["mcp"]["fl-studio"]
            assert server["type"] == "local"
            assert server["command"][1:] == args
        else:
            doc = json.loads(text)
            section = doc.get("mcpServers") or doc.get("servers") or doc["context_servers"]
            server = section["fl-studio"]
            assert server["args"] == args
            assert ("type" in server) is (name == "vscode")
    plain = json.loads(clients.snippet("cursor", "git", audio=False)[1])
    assert plain["mcpServers"]["fl-studio"]["args"][3].startswith("fl-mcp @ https://")
    local = json.loads(clients.snippet("cursor", "local")[1])["mcpServers"]["fl-studio"]
    assert local["command"] == sys.executable and local["args"] == ["-m", "fl_mcp"]
    with pytest.raises(ValueError, match="source must"):
        clients.snippet("cursor", "ftp")
    with pytest.raises(ValueError, match="client must"):
        clients.snippet("emacs")
    with pytest.raises(SystemExit) as info:
        cli.main(["config", "codex", "--source", "git"])
    assert info.value.code == 0 and "[mcp_servers.fl-studio]" in capsys.readouterr().out


def test_desktop_control_is_switched_with_one_command(monkeypatch, tmp_path, capsys):
    from fl_mcp import desk
    from tests.fakedesk import FakeDesk

    monkeypatch.setattr(desk, "make_backend", FakeDesk)  # the real one joins the user's desktop
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.delenv("FL_MCP_DESKTOP", raising=False)
    with pytest.raises(SystemExit) as info:
        cli.main(["desktop", "on"])
    assert info.value.code == 0 and (tmp_path / "desktop.on").is_file()
    assert "top-left corner" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["desktop", "off"])
    assert not (tmp_path / "desktop.on").exists()


def test_desktop_test_explains_an_unsupported_system(monkeypatch, tmp_path, capsys):
    from fl_mcp import desk

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setattr(desk.sys, "platform", "freebsd14")
    with pytest.raises(SystemExit) as info:
        cli.main(["desktop", "test"])
    assert info.value.code == 1 and "Windows, macOS and Linux" in capsys.readouterr().err


def test_desktop_test_takes_a_screenshot_when_fl_is_there(monkeypatch, tmp_path, capsys):
    from fl_mcp import desk
    from tests.fakedesk import FL, FakeDesk

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setattr(desk, "make_backend", lambda: FakeDesk(front=FL))
    with pytest.raises(SystemExit) as info:
        cli.main(["desktop", "test"])
    out = capsys.readouterr().out
    assert info.value.code == 0 and "saved to" in out
    assert (tmp_path / "desk-test.png").read_bytes().startswith(b"\x89PNG")


def test_selftest_prints_a_report_and_saves_it(monkeypatch, fl, tmp_path, capsys):
    import fl_mcp.bridge

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setattr(fl_mcp.bridge, "Bridge", lambda: fl.bridge)
    with pytest.raises(SystemExit) as info:
        cli.main(["selftest"])
    out = capsys.readouterr().out
    assert info.value.code == 0 and "[ ok ] link" in out and "report saved to" in out
    assert (tmp_path / "data" / "selftest.json").is_file()
    with pytest.raises(SystemExit):
        cli.main(["selftest", "--json"])
    assert json.loads(capsys.readouterr().out)["summary"]["fail"] == 0


def test_selftest_exit_code_follows_failures(monkeypatch, tmp_path, capsys):
    import fl_mcp.bridge

    class Dead:
        def call(self, req):
            raise FLError("No answer from FL Studio")

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setattr(fl_mcp.bridge, "Bridge", Dead)
    with pytest.raises(SystemExit) as info:
        cli.main(["selftest"])
    assert info.value.code == 1 and "[FAIL] link" in capsys.readouterr().out


def test_setup_installs_checks_and_shows_what_is_left(monkeypatch, fl_home, tmp_path, capsys):
    from tests.test_bridge import FakeMido

    monkeypatch.setitem(sys.modules, "mido", FakeMido([], []))
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        Bridge, "call", lambda self, req: (_ for _ in ()).throw(FLError("No answer"))
    )
    with pytest.raises(SystemExit) as info:
        cli.main(["setup", "--fl-dir", str(fl_home), "--desktop"])
    out = capsys.readouterr().out
    assert info.value.code == 1
    assert "[ok] scripts" in out and "[!!] midi port" in out and "[ok] desktop" in out
    assert "Options > MIDI Settings" in out and "mcpServers" in out and "No answer" in out
    assert (tmp_path / "data" / "desktop.on").is_file()


def test_setup_takes_all_clients(monkeypatch, fl_home, tmp_path, capsys):
    from fl_mcp import clients
    from tests.test_bridge import FakeMido

    monkeypatch.setitem(sys.modules, "mido", FakeMido([], []))
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        Bridge, "call", lambda self, req: (_ for _ in ()).throw(FLError("No answer"))
    )
    rows = [
        {"client": "cursor", "label": "Cursor", "ok": True, "skipped": False, "path": "c.json"},
        {"client": "zed", "label": "Zed", "ok": False, "skipped": False, "error": "not plain"},
        {"client": "codex", "label": "Codex CLI", "ok": True, "skipped": True, "path": None},
    ]
    monkeypatch.setattr(clients, "install_all", lambda *a, **kw: rows)

    def setup(*more):
        with pytest.raises(SystemExit):
            cli.main(["setup", "--fl-dir", str(fl_home), "--client", "all", *more])
        said = capsys.readouterr()
        assert "could not finish" not in said.err and "No answer" in said.out
        return said.out

    out = setup()
    assert all(f"Register with {label} " in out for label, _ in clients.CLIENTS.values())
    out = setup("--write")
    assert (
        "[ok] client     registered Cursor (c.json)" in out and "[!!] client     not plain" in out
    )
    assert out.count("Register with") == 1 and "Register with Zed " in out
    rows.clear()
    assert "[!!] client     no AI client was found" in setup("--write")


def test_doctor_names_the_command_that_adds_the_audio_extra(monkeypatch, tmp_path, capsys):
    from fl_mcp import audio

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(audio, "available", lambda: False)
    cli._extras()
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("audio "))
    assert "uv tool install --python" in line and ARCHIVE in line


def test_setup_without_fl_data_says_so(monkeypatch, tmp_path, capsys):
    from tests.test_bridge import FakeMido

    monkeypatch.setitem(sys.modules, "mido", FakeMido(["FL MCP 1"], ["FL MCP 1"]))
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.setattr(Bridge, "call", lambda self, req: {"ver": 3})
    with pytest.raises(SystemExit) as info:
        cli.main(["setup", "--fl-dir", str(tmp_path / "nothing")])
    out = capsys.readouterr().out
    assert info.value.code == 1 and "[!!] scripts" in out and "[ok] midi port" in out
    assert "FL Studio answers, but this step failed: scripts" in out


def test_desktop_cli_supports_stealth_polite_foreground(tmp_path, monkeypatch, capsys):
    from fl_mcp import desk

    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.delenv("FL_MCP_DESKTOP", raising=False)
    for target in ("stealth", "polite", "foreground"):
        with pytest.raises(SystemExit) as e:
            cli.main(["desktop", target])
        assert e.value.code == 0
        out = capsys.readouterr().out
        assert f"Desktop control is on (mode={target})" in out
        assert desk.mode() == target
    with pytest.raises(SystemExit) as e_off:
        cli.main(["desktop", "off"])
    assert e_off.value.code == 0
    assert desk.mode() == "off"


def test_onboard_config_all_and_serve_profile_cli(monkeypatch, fl_home, tmp_path, capsys):
    from fl_mcp import clients, install, server

    seen = {}
    monkeypatch.setattr(
        install,
        "onboard",
        lambda **kw: (
            seen.update(onboard=kw)
            or {
                "ok": True,
                "steps": {"scripts": {"ok": True, "files": ["a", "b"]}},
                "fl_diagnostics": {"issues": []},
            }
        ),
    )
    with pytest.raises(SystemExit) as info:
        cli.main(["onboard", "--fl-dir", str(fl_home), "--no-service", "--no-fl-midi", "--json"])
    assert info.value.code == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert seen["onboard"]["configure_midi"] is False

    monkeypatch.setattr(
        clients,
        "install_all",
        lambda *a, **kw: [{"id": "cursor", "label": "Cursor", "ok": True, "path": "c.json"}],
    )
    with pytest.raises(SystemExit) as cfg_exit:
        cli.main(["config", "all", "--write", "--source", "auto"])
    assert cfg_exit.value.code == 0 and "Cursor" in capsys.readouterr().out

    with pytest.raises(SystemExit) as auto_exit:
        cli.main(["setup", "--auto", "--json"])
    assert auto_exit.value.code == 0 and json.loads(capsys.readouterr().out)["ok"] is True

    prev_prof = os.environ.pop("FL_MCP_PROFILE", None)
    try:
        monkeypatch.setattr(
            server, "serve", lambda: seen.setdefault("served", os.environ.get("FL_MCP_PROFILE"))
        )
        cli.main(["serve", "--profile", "compact"])
        assert seen["served"] == "compact"
    finally:
        if prev_prof is None:
            os.environ.pop("FL_MCP_PROFILE", None)
        else:
            os.environ["FL_MCP_PROFILE"] = prev_prof


def test_a_slow_process_listing_reads_as_not_running(monkeypatch):
    import subprocess

    from fl_mcp import install

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 5))

    monkeypatch.setattr(install.subprocess, "run", slow)
    monkeypatch.setattr(install, "_process_names_win", lambda: None)
    monkeypatch.setattr(install.sys, "platform", "win32")
    assert install.is_fl_running() is False
    assert install.is_loopmidi_running() is False
    monkeypatch.setattr(install.sys, "platform", "darwin")
    assert install.is_fl_running() is False


def test_the_process_snapshot_decides_before_tasklist(monkeypatch):
    import sys

    from fl_mcp import install

    on_windows = sys.platform == "win32"

    def no_tasklist(*a, **kw):
        raise AssertionError("tasklist must not run when the snapshot answers")

    monkeypatch.setattr(install.subprocess, "run", no_tasklist)
    monkeypatch.setattr(install.sys, "platform", "win32")
    monkeypatch.setattr(install, "_process_names_win", lambda: {"fl64.exe", "explorer.exe"})
    assert install.is_fl_running() is True
    assert install.is_loopmidi_running() is False
    if on_windows:
        monkeypatch.undo()
        names = install._process_names_win()
        assert names and "python.exe" in names


class LoopMidiRegistry:
    HKEY_CURRENT_USER = KEY_SET_VALUE = REG_DWORD = REG_SZ = 0

    def __init__(self, *ports):
        self.ports, self.written = list(ports), []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def OpenKey(self, *_):
        return self

    CreateKeyEx = OpenKey

    def EnumValue(self, _key, n):
        if n >= len(self.ports):
            raise OSError("no more data")
        return self.ports[n], 1, 4

    def SetValueEx(self, _key, name, *_):
        self.written.append(name)


@pytest.mark.parametrize("ports, closed", [(["FL MCP"], True), (["FL MCP", "Live Set"], False)])
def test_setup_closes_loopmidi_only_when_nothing_else_uses_it(monkeypatch, ports, closed):
    from fl_mcp import install

    ran = []
    monkeypatch.setattr(install.sys, "platform", "win32")
    monkeypatch.setattr(install, "_winreg", lambda: LoopMidiRegistry(*ports))
    monkeypatch.setattr(install, "find_loopmidi", lambda: Path("loopMIDI.exe"))
    monkeypatch.setattr(install, "is_loopmidi_running", lambda: True)
    monkeypatch.setattr(install, "_mido_port_present", lambda _port: (bool(ran), [], []))
    monkeypatch.setattr(install.time, "sleep", lambda _s: None)
    monkeypatch.setattr(install.subprocess, "run", lambda argv, **_: ran.append(argv[0]))
    monkeypatch.setattr(install.subprocess, "Popen", lambda argv, **_: ran.append(argv[0]))
    res = install.ensure_loopmidi()
    assert ran == (["taskkill", "loopMIDI.exe"] if closed else [])
    assert res["ok"] is closed and res["restarted"] is closed
    assert ("other ports (Live Set): add the port 'FL MCP'" in res["error"]) is not closed


def test_install_only_copies(monkeypatch, tmp_path):
    from fl_mcp import install

    registry = LoopMidiRegistry()
    monkeypatch.setattr(install.sys, "platform", "win32")
    monkeypatch.setattr(install, "_winreg", lambda: registry)
    (tmp_path / "Settings").mkdir()
    assert all(p.is_file() for p in install.install(tmp_path, tmp_path / "notes"))
    assert not registry.written


def test_every_command_and_flag_a_text_names_exists(monkeypatch):
    built = {}

    def stop(parser, *args, **kwargs):
        built["parser"] = parser
        raise SystemExit(0)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", stop)
    with pytest.raises(SystemExit):
        cli.main()
    commands = next(
        a.choices for a in built["parser"]._actions if isinstance(a, argparse._SubParsersAction)
    )
    root = Path(__file__).parents[1]
    texts = [root / "README.md", *(root / "docs").glob("*.md")]
    texts += (root / "src" / "fl_mcp" / "data").rglob("*.md")
    wrong = []
    for path in texts:
        for call in re.findall(r"(?<![\w/-])fl-mcp ([a-z][^`\n;|#]*)", path.read_text("utf-8")):
            name, *rest = call.split()
            if name not in commands:
                continue  # prose: "fl-mcp is ..."
            known = {flag for action in commands[name]._actions for flag in action.option_strings}
            flags = re.findall(r"(?<![\w-])--[a-z][\w-]*", " ".join(rest))
            wrong += [f"{path.name}: {name} {flag}" for flag in flags if flag not in known]
        for name in re.findall(r"`fl-mcp ([a-z][\w-]*)[^`]*`", path.read_text("utf-8")):
            wrong += [] if name in commands else [f"{path.name}: {name}"]
    assert wrong == []


def test_an_unforeseen_error_is_one_plain_sentence_with_the_next_step(monkeypatch, capsys):
    from fl_mcp import cli

    def broken(argv=None):
        return {}["gone"]

    monkeypatch.setattr(cli, "_run", broken)
    monkeypatch.delenv("FL_MCP_DEBUG", raising=False)
    with pytest.raises(SystemExit) as stop:
        cli.main(["doctor"])
    err = capsys.readouterr().err
    assert stop.value.code == 1 and "Traceback" not in err
    assert "fl-mcp doctor" in err and "FL_MCP_DEBUG=1" in err and "KeyError" in err


def test_ctrl_c_ends_quietly_with_130(monkeypatch, capsys):
    from fl_mcp import cli

    def interrupted(argv=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", interrupted)
    with pytest.raises(SystemExit) as stop:
        cli.main(["serve"])
    assert stop.value.code == 130 and capsys.readouterr().err == ""


def test_doctor_prints_extras_even_when_fl_does_not_answer(monkeypatch, fl_home, tmp_path, capsys):
    from tests.test_bridge import FakeMido

    monkeypatch.setitem(sys.modules, "mido", FakeMido([], []))
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "fl_user_dir", lambda: fl_home)
    monkeypatch.setattr(
        Bridge,
        "call",
        lambda self, req: (_ for _ in ()).throw(FLError("No answer from FL Studio")),
    )
    assert cli._doctor() == 1
    out = capsys.readouterr().out
    assert "FL Studio   : No answer from FL Studio" in out
    assert f"user data   : {fl_home}" in out
    assert "audio       :" in out and "render      :" in out


def test_setup_write_omits_dangling_then_and_uses_configured_port(
    monkeypatch, fl_home, tmp_path, capsys
):
    from tests.test_bridge import FakeMido

    monkeypatch.setitem(sys.modules, "mido", FakeMido([], []))
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("FL_MCP_PORT", "Custom Port")
    monkeypatch.setattr(
        Bridge, "call", lambda self, req: (_ for _ in ()).throw(FLError("No answer"))
    )
    with pytest.raises(SystemExit) as info:
        cli.main(["setup", "--fl-dir", str(fl_home), "--client", "claude-desktop", "--write"])
    out = capsys.readouterr().out
    assert info.value.code == 1
    assert "select the Custom Port port" in out
    assert "same port number. Then:" not in out
