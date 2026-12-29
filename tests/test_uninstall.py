"""`fl-mcp uninstall` takes back what the setup wrote, and nothing else."""

import json
from pathlib import Path

import pytest

from fl_mcp import app, cli, clients, install, paths, service_daemon, uninstall


@pytest.fixture
def home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    fl = tmp_path / "FL Studio"
    (fl / "Settings").mkdir(parents=True)
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(fl))
    monkeypatch.setenv("FL_MCP_DIR", str(home / "data"))
    monkeypatch.setattr(service_daemon, "service_status", lambda: {"running": False})
    on = {"enabled": True, "backend": "registry"}
    monkeypatch.setattr(service_daemon, "autostart_status", lambda: dict(on))
    monkeypatch.setattr(service_daemon, "disable_autostart", lambda: on.update(enabled=False))
    monkeypatch.setattr(clients.shutil, "which", lambda name: None)
    monkeypatch.setattr(install, "is_fl_running", lambda: False)
    monkeypatch.setattr(install, "find_loopmidi", lambda: None)
    return home


def files(root: Path) -> dict[str, bytes]:
    return {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()}


def test_only_what_the_setup_wrote_goes(home, tmp_path, capsys):
    settings = tmp_path / "FL Studio" / "Settings"
    (settings / "Piano roll scripts").mkdir()
    (settings / "Piano roll scripts" / "Mine.pyscript").write_text("mine", encoding="utf-8")
    install.install()
    (settings / "Hardware" / "FLMCP" / "flmcp_out.json").write_text("{}", encoding="utf-8")
    cursor, codex = home / ".cursor" / "mcp.json", home / ".codex" / "config.toml"
    other = {"mcpServers": {"notes": {"command": "x"}}, "theme": "dark"}
    for file, text in ((cursor, json.dumps(other)), (codex, 'model = "a"\n[tui]\nx = 1\n')):
        file.parent.mkdir()
        file.write_text(text, encoding="utf-8")
    clients.install_client("cursor", source="local")
    clients.install_client("codex", source="local")
    for file in app.shortcut_files():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("link", encoding="utf-8")

    before = files(tmp_path)
    with pytest.raises(SystemExit) as end:
        cli.main(["uninstall"])
    out = capsys.readouterr().out
    assert end.value.code == 0 and files(tmp_path) == before  # it only lists
    assert "Cursor" in out and "Codex" in out and "device_FLMCP.py" in out and "login" in out

    with pytest.raises(SystemExit) as end:
        cli.main(["uninstall", "--yes"])
    assert end.value.code == 0
    assert json.loads(cursor.read_text(encoding="utf-8")) == other
    assert clients._tomllib().loads(codex.read_text(encoding="utf-8")) == {
        "model": "a",
        "tui": {"x": 1},
    }
    assert not (settings / "Hardware" / "FLMCP").exists()
    assert [f.name for f in (settings / "Piano roll scripts").iterdir()] == ["Mine.pyscript"]
    assert not any(file.exists() for file in app.shortcut_files())
    capsys.readouterr()
    assert uninstall.run() == 0
    assert capsys.readouterr().out.startswith("Nothing of FL-MCP is set up")


def test_the_other_entries_come_back_byte_for_byte(home):
    """With the letters and the line ends that they had."""
    file = home / ".cursor" / "mcp.json"
    file.parent.mkdir()
    other = {"mcpServers": {"m\u00fczik \U0001f3b9": {"command": "D:\\\u015eark\u0131lar\\x.exe"}}}
    text = json.dumps(other, indent=2, ensure_ascii=False) + "\n"
    before = text.replace("\n", "\r\n").encode()
    file.write_bytes(before)
    clients.install_client("cursor", source="local")
    assert clients.NAME.encode() in file.read_bytes()
    clients.remove_client("cursor")
    assert file.read_bytes() == before


def test_comments_about_other_codex_servers_stay(home, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    file = home / ".codex" / "config.toml"
    file.parent.mkdir()
    ours = '[mcp_servers.fl-studio]\n# old\ncommand = "fl-mcp"\n\n'
    theirs = '# prod db: read only\n\n# ask first\n[mcp_servers.db]\ncommand = "db"\n'
    file.write_text(f'model = "a"\n\n{ours}{theirs}', encoding="utf-8")
    clients.install_client("codex", source="local")
    assert file.read_text(encoding="utf-8").startswith(f'model = "a"\n\n{theirs}')
    with open(file, "a", encoding="utf-8") as config:
        config.write("\n# [mcp_servers.later]\n")
    clients.remove_client("codex")
    left = f'model = "a"\n\n{theirs}\n# [mcp_servers.later]\n'
    assert file.read_text(encoding="utf-8") == left


def test_another_server_of_the_same_name_stays(home):
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir()
    theirs = {"command": "python", "args": ["C:/mcp/fl-studio-mcp/server.py"]}
    cfg.write_text(json.dumps({"mcpServers": {"fl-studio": theirs}}), encoding="utf-8")
    assert clients.remove_client("cursor") is None
    assert not [item for item in uninstall.found() if item.kind == "client"]


def test_a_config_that_cannot_be_changed_is_named(home, capsys):
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir()
    text = '{"mcpServers": {"fl-studio": {"command": "fl-mcp"}}} // mine'
    cfg.write_text(text, encoding="utf-8")
    assert uninstall.run(yes=True) == 1
    out = capsys.readouterr().out
    assert "[!!] client" in out and "by hand" in out and "[ok] autostart" in out
    assert cfg.read_text(encoding="utf-8") == text


def test_claude_code_removes_its_entry_itself(home, monkeypatch):
    (home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"fl-studio": {"command": "uvx", "args": ["fl-mcp"]}}}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="claude mcp remove"):
        clients.remove_client("claude-code")
    ran = []
    monkeypatch.setattr(clients.shutil, "which", lambda name: name)
    monkeypatch.setattr(clients, "_claude", lambda *args: ran.append(args))
    assert clients.remove_client("claude-code", dry_run=True) and not ran
    assert clients.remove_client("claude-code") == str(paths.Path.home() / ".claude.json")
    assert ran == [("claude", "remove", "--scope", "user", "fl-studio")]
