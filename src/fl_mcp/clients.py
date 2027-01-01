"""How to register this server with each MCP client: inspect or write config files safely."""

import contextlib
import importlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from fl_mcp import paths

NAME = "fl-studio"
REPO = "https://github.com/Rtur2003/FL-MCP"
# GitHub packs this itself, so nobody needs Git. The name fl-mcp on PyPI is not ours: a command
# that names the package alone would run whatever somebody puts there.
ARCHIVE = f"{REPO}/archive/main.zip"
# python-rtmidi has no ready-made files for a later Python, and building it takes a compiler
PYTHON = "3.12"
SOURCES = ("auto", "git", "local")
TRANSPORTS = ("stdio", "http")
DEFAULT_HTTP_URL = "http://127.0.0.1:8765/mcp"
# what says how a server is reached, and settings that only one of the two ways has
_LAUNCH = frozenset({"type", "command", "args", "url", "httpUrl", "serverUrl"})
_LOCAL = frozenset({"env", "environment", "env_vars", "envFile", "cwd"})
_REMOTE = re.compile(r"(env_)?(http_)?headers|bearer|oauth|auth|scopes", re.I)
# Codex gives up after seconds: the first start may download the package, an export may take 900 s
_CODEX_TIMES = {"startup_timeout_sec": 120, "tool_timeout_sec": 960}


def resolve_uvx() -> str:
    """Locate uvx on PATH or common user install locations (for GUI apps with minimal PATH)."""
    found = shutil.which("uvx")
    if found:
        return found
    home = Path.home()
    exe_name = "uvx.exe" if os.name == "nt" else "uvx"
    for cand in (
        home / ".local" / "bin" / exe_name,
        home / ".cargo" / "bin" / exe_name,
        Path(sys.executable).parent / exe_name,
    ):
        if cand.is_file():
            return str(cand)
    return "uvx"


def requirement(extras: str = "audio") -> str:
    """What to give uv for this package with some of its extras."""
    return f"fl-mcp{f'[{extras}]' if extras else ''} @ {ARCHIVE}"


def install_command(extras: str = "audio") -> str:
    """The line that installs, or installs again, FL-MCP with these extras."""
    return f'uv tool install --python {PYTHON} "{requirement(extras)}"'


def _in_uv_cache(exe: str) -> bool:
    """Whether uv made this for one run (`uvx`): its cache is emptied without asking."""
    return any(re.fullmatch(r"(archive|environments|builds)-v\d+", p) for p in Path(exe).parts)


def command(
    source: str = "auto", audio: bool = True, *, resolve: bool = False
) -> tuple[str, list[str]]:
    """The command and arguments that start the server."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)}")
    if source == "auto":
        if getattr(sys, "frozen", False):
            return sys.executable, ["--mcp"]
        exe_cli = shutil.which("fl-mcp")
        if exe_cli and not _in_uv_cache(exe_cli):
            return exe_cli, []
        source = "git" if _in_uv_cache(sys.executable) else "local"
    if source == "local":  # works from venv, uv tool, or standalone frozen app binary
        if getattr(sys, "frozen", False):
            return sys.executable, ["--mcp"]
        return sys.executable, ["-m", "fl_mcp"]
    uvx = resolve_uvx() if resolve else (shutil.which("uvx") or "uvx")
    return uvx, ["--python", PYTHON, "--from", requirement("audio" if audio else ""), "fl-mcp"]


def prewarm_uvx(audio: bool = True, timeout: float = 120.0) -> dict[str, Any]:
    """Pre-install or warm `fl-mcp[audio]` via uv so AI clients never time out on cold start."""
    uv = shutil.which("uv")
    if not uv:
        for cand in (Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv"),):
            if cand.is_file():
                uv = str(cand)
                break
    if not uv:
        return {"ok": False, "skipped": True, "reason": "uv not found on PATH"}
    spec = requirement("audio" if audio else "")
    cmd = [uv, "tool", "install", "--upgrade", "--python", PYTHON, spec]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "ok": res.returncode == 0,
            "method": "uv tool install",
            "command": cmd,
            "output": (res.stdout or res.stderr or "").strip()[:300],
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


CLIENTS = {
    "claude-desktop": (
        "Claude Desktop",
        "Settings > Developer > Edit Config (claude_desktop_config.json). "
        "Or install the .mcpb bundle by double-clicking it.",
    ),
    "claude-code": ("Claude Code", "run this once in a terminal (or ~/.claude.json)"),
    "cursor": ("Cursor", "~/.cursor/mcp.json (or .cursor/mcp.json in a project)"),
    "vscode": ("VS Code (Copilot)", "Code/User/mcp.json (or .vscode/mcp.json in a project)"),
    "windsurf": ("Windsurf", "~/.codeium/windsurf/mcp_config.json"),
    "gemini": ("Gemini CLI", "~/.gemini/settings.json"),
    "antigravity": (
        "Antigravity",
        "~/.gemini/config/mcp_config.json or ~/.gemini/antigravity/mcp_config.json",
    ),
    "codex": ("Codex CLI", "~/.codex/config.toml"),
    "cline": ("Cline", "VS Code globalStorage cline_mcp_settings.json"),
    "roo-code": ("Roo Code", "VS Code globalStorage mcp_settings.json"),
    "zed": ("Zed", "~/.config/zed/settings.json or %APPDATA%\\Zed\\settings.json"),
    "opencode": ("OpenCode", "~/.config/opencode/opencode.json"),
}


def _app_data_base() -> Path:
    home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    if sys.platform == "darwin":
        return home / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))


def _root_key(client: str) -> str:
    if client == "vscode":
        return "servers"
    if client == "zed":
        return "context_servers"
    if client == "opencode":
        return "mcp"
    return "mcpServers"


def _server_entry(
    client: str,
    cmd: str = "",
    args: list[str] | None = None,
    *,
    transport: str = "stdio",
    url: str | None = None,
) -> dict[str, Any]:
    arg_list = args or []
    if transport == "http":
        endpoint = url or DEFAULT_HTTP_URL
        if client == "vscode":
            return {"type": "http", "url": endpoint}
        if client == "gemini":
            return {"httpUrl": endpoint}
        if client in ("windsurf", "antigravity"):
            return {"serverUrl": endpoint}
        if client == "claude-desktop":
            return {"command": "npx", "args": ["-y", "mcp-remote", endpoint, "--allow-http"]}
        if client == "opencode":
            return {"type": "remote", "url": endpoint}
        return {"url": endpoint}
    if client == "opencode":
        return {"type": "local", "command": [cmd, *arg_list]}
    return (
        {"type": "stdio", "command": cmd, "args": arg_list}
        if client == "vscode"
        else {"command": cmd, "args": arg_list}
    )


def _renewed(old: Any, entry: dict[str, Any]) -> dict[str, Any]:
    """The new entry with what the user had set on the old one: variables, timeouts, tools."""
    if not isinstance(old, dict):
        return entry
    local = "command" in entry
    kept = {
        k: v
        for k, v in old.items()
        if k not in _LAUNCH and not (_REMOTE.match(k) if local else k in _LOCAL)
    }
    return {**entry, **kept}


def _claude_json() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"


def config_path(client: str, project: Path | None = None) -> Path | None:
    """Default configuration file path for client (None for CLI-managed clients)."""
    if client not in CLIENTS:
        raise ValueError(f"client must be one of {', '.join(CLIENTS)}")
    if client == "claude-code":
        return None
    home = Path.home()
    base = _app_data_base()
    if client == "claude-desktop":
        return base / "Claude" / "claude_desktop_config.json"
    if client == "cursor":
        return (Path(project) if project else home) / ".cursor" / "mcp.json"
    if client == "vscode":
        if project is not None:
            return Path(project) / ".vscode" / "mcp.json"
        user_dir = base / "Code" / "User"
        if user_dir.is_dir():
            return user_dir / "mcp.json"
        return Path.cwd() / ".vscode" / "mcp.json"
    if client == "windsurf":
        return home / ".codeium" / "windsurf" / "mcp_config.json"
    if client == "gemini":
        return home / ".gemini" / "settings.json"
    if client == "antigravity":
        ide_dir = home / ".gemini" / "antigravity"
        cli_cfg = home / ".gemini" / "config" / "mcp_config.json"
        if not ide_dir.exists() and cli_cfg.parent.exists():
            return cli_cfg
        return ide_dir / "mcp_config.json"
    if client == "cline":
        return (
            base
            / "Code"
            / "User"
            / "globalStorage"
            / "saoudrizwan.claude-dev"
            / "settings"
            / "cline_mcp_settings.json"
        )
    if client == "roo-code":
        return (
            base
            / "Code"
            / "User"
            / "globalStorage"
            / "rooveterinaryinc.roo-cline"
            / "settings"
            / "mcp_settings.json"
        )
    if client == "zed":
        if os.name == "nt":
            return base / "Zed" / "settings.json"
        cfg_base = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        return cfg_base / "zed" / "settings.json"
    if client == "opencode":
        cfg_base = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        return cfg_base / "opencode" / "opencode.json"
    codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex"))
    return codex_home / "config.toml"


def is_client_installed(client: str, project: Path | None = None) -> bool:
    """Return True if the AI client appears to be installed or initialized on this machine."""
    if client == "claude-code":
        return bool(shutil.which("claude") or _claude_json().is_file())
    if client == "vscode":
        if project is not None:
            return True
        return (_app_data_base() / "Code" / "User").is_dir() or bool(shutil.which("code"))
    if client == "cursor":
        return (Path.home() / ".cursor").is_dir() or bool(shutil.which("cursor"))
    if client == "windsurf":
        return (Path.home() / ".codeium" / "windsurf").is_dir() or bool(shutil.which("windsurf"))
    if client == "gemini":
        return (Path.home() / ".gemini" / "settings.json").is_file() or bool(shutil.which("gemini"))
    if client == "antigravity":
        return (
            (Path.home() / ".gemini" / "antigravity").is_dir()
            or (Path.home() / ".gemini" / "config").is_dir()
            or bool(shutil.which("agy"))
        )
    if client == "codex":
        codex_dir = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        return codex_dir.is_dir() or bool(shutil.which("codex"))
    if client == "claude-desktop":
        return (_app_data_base() / "Claude").is_dir()
    if client in ("cline", "roo-code"):
        cfg = config_path(client, project)
        return bool(cfg is not None and cfg.parent.parent.is_dir())
    if client == "zed":
        cfg = config_path(client, project)
        return bool((cfg is not None and cfg.parent.is_dir()) or shutil.which("zed"))
    if client == "opencode":
        cfg = config_path(client, project)
        return bool((cfg is not None and cfg.parent.is_dir()) or shutil.which("opencode"))
    return False


def _validate_transport(transport: str) -> None:
    if transport not in TRANSPORTS:
        raise ValueError(f"transport must be one of {', '.join(TRANSPORTS)}")


def snippet(
    client: str,
    source: str = "auto",
    audio: bool = True,
    *,
    transport: str = "stdio",
    url: str | None = None,
) -> tuple[str, str]:
    """(where it goes, the text) for one client."""
    if client not in CLIENTS:
        raise ValueError(f"client must be one of {', '.join(CLIENTS)}")
    _validate_transport(transport)
    where = CLIENTS[client][1]
    if transport == "http":
        endpoint = url or DEFAULT_HTTP_URL
        if client == "claude-code":
            return where, f"claude mcp add --scope user --transport http {NAME} {endpoint}"
        if client == "codex":
            return where, _codex_block(NAME, _codex_entry("", None, "http", endpoint))
        key = _root_key(client)
        entry = _server_entry(client, transport="http", url=endpoint)
        return where, json.dumps({key: {NAME: entry}}, indent=2)
    cmd, args = command(source, audio)
    if client == "claude-code":
        cmdline = (
            subprocess.list2cmdline([cmd, *args]) if os.name == "nt" else shlex.join([cmd, *args])
        )
        return where, "claude mcp add --scope user " + NAME + " -- " + cmdline
    if client == "codex":
        return where, _codex_block(NAME, _codex_entry(cmd, args))
    key = _root_key(client)
    return where, json.dumps({key: {NAME: _server_entry(client, cmd, args)}}, indent=2)


def _merge_json(existing: str, key: str, name: str, entry: dict[str, Any]) -> str:
    data: Any = json.loads(existing) if existing.strip() else {}
    if not isinstance(data, dict):
        raise ValueError(f"expected JSON object in config, got {type(data).__name__}")
    section = data.get(key)
    if section is None:
        section = {}
        data[key] = section
    elif not isinstance(section, dict):
        raise ValueError(f"expected '{key}' object in config")
    section[name] = _renewed(section.get(name), entry)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


_CODEX_SECTION = re.compile(
    rf'^\s*\[mcp_servers\.(?:{re.escape(NAME)}|"{re.escape(NAME)}")(?:\.[^\]]+)?\]\s*(?:#.*)?$'
)
_KEY = r"""(?:[\w-]+|"[^"]*"|'[^']*')"""
_ANY_TABLE = re.compile(rf"^\s*\[\[?\s*{_KEY}(?:\s*\.\s*{_KEY})*\s*\]\]?\s*(?:#.*)?$")


def _tomllib():
    for name in ("tomllib", "tomli"):  # Python 3.10 has no parser of its own
        with contextlib.suppress(ModuleNotFoundError):
            return importlib.import_module(name)
    return None


def _others(toml: dict[str, Any], name: str) -> dict[str, Any]:
    """Everything in a Codex config but the server `name`."""
    servers = {k: v for k, v in (toml.get("mcp_servers") or {}).items() if k != name}
    return {**toml, "mcp_servers": servers}


def _toml(value: Any) -> str:
    if isinstance(value, dict):
        rows = (f"{_toml(str(k))} = {_toml(v)}" for k, v in value.items())
        return "{ " + ", ".join(rows) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml, value)) + "]"
    if isinstance(value, str | int | float):
        return json.dumps(value, ensure_ascii=False)
    raise ValueError(f"config.toml holds {value!r}, which cannot be written back")


def _codex_entry(
    cmd: str, args: list[str] | None, transport: str = "stdio", url: str | None = None
) -> dict[str, Any]:
    if transport == "http":
        return {"url": url or DEFAULT_HTTP_URL, **_CODEX_TIMES}
    return {"command": cmd, "args": args or [], **_CODEX_TIMES}


def _codex_block(name: str, entry: dict[str, Any]) -> str:
    rows = (
        f"{k if re.fullmatch('[A-Za-z0-9_-]+', k) else _toml(k)} = {_toml(v)}\n"
        for k, v in entry.items()
    )
    return f"[mcp_servers.{name}]\n" + "".join(rows)


def _codex_rest(existing: str) -> str:
    """A Codex config without the lines of this server."""
    kept: list[str] = []
    held: list[str] = []  # comments behind the last setting: they are about what comes next
    skip = False
    for line in existing.splitlines(keepends=True):
        if _CODEX_SECTION.match(line):
            skip, held = True, []
            continue
        if skip and _ANY_TABLE.match(line):
            kept += held
            skip, held = False, []
        if not skip:
            kept.append(line)
        elif line.lstrip().startswith("#") or (held and not line.strip()):
            held.append(line)
        elif line.strip():
            held = []
    return "".join(kept + held).rstrip()


def _merge_codex_toml(
    existing: str,
    name: str,
    cmd: str = "",
    args: list[str] | None = None,
    *,
    transport: str = "stdio",
    url: str | None = None,
) -> str:
    tl = _tomllib()
    before = tl.loads(existing)  # fail early rather than patching corrupt TOML
    old = (before.get("mcp_servers") or {}).get(name)
    wanted = _renewed(old, _codex_entry(cmd, args, transport, url))
    if old == wanted:
        return existing
    body = _codex_rest(existing)
    block = _codex_block(name, wanted)
    merged = (body + "\n\n" + block) if body else block
    parsed = tl.loads(merged)
    if _others(parsed, name) != _others(before, name):
        raise ValueError(
            "config.toml is written in a way that cannot be updated without a change to its "
            "other settings; it was left as it is"
        )
    if (parsed.get("mcp_servers") or {}).get(name) != wanted:
        raise ValueError(f"unable to update [mcp_servers.{name}] cleanly in config.toml")
    return merged


def _in_claude_code() -> dict[str, Any] | None:
    """The entry Claude Code has for every project, or None."""
    try:
        entry = json.loads(_claude_json().read_text(encoding="utf-8-sig"))["mcpServers"][NAME]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return entry if isinstance(entry, dict) else None


def _claude(exe: str, *args: str) -> None:
    res = subprocess.run(
        [exe, "mcp", *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip() or f"exit {res.returncode}"
        raise RuntimeError(f"claude mcp {args[0]} failed: {msg}")


def _json_word(data: dict[str, Any]) -> str:
    """JSON without the characters that cmd.exe acts on: npm installs `claude` as a .cmd file."""
    text = re.sub(r"\\(.)", lambda m: "\\u0022" if m[1] == '"' else m[0], json.dumps(data))
    return re.sub(r"[&|<>^%!]", lambda m: f"\\u{ord(m[0]):04x}", text)


def _replace_in_claude_code(exe: str, old: dict[str, Any], new: dict[str, Any]) -> None:
    """`claude mcp add` refuses a name it has, so the old entry goes first."""
    _claude(exe, "remove", "--scope", "user", NAME)
    try:
        _claude(exe, "add-json", "--scope", "user", NAME, _json_word(new))
    except RuntimeError as exc:
        with contextlib.suppress(RuntimeError):
            _claude(exe, "add-json", "--scope", "user", NAME, _json_word(old))
        raise RuntimeError(f"{exc}. The entry was {json.dumps(old)}") from None


def install_client(
    client: str,
    source: str = "auto",
    audio: bool = True,
    *,
    project: Path | None = None,
    path: Path | None = None,
    dry_run: bool = False,
    transport: str = "stdio",
    url: str | None = None,
) -> dict[str, Any]:
    """Register FL-MCP with one MCP client, writing a .bak backup before editing existing files."""
    if client not in CLIENTS:
        raise ValueError(f"client must be one of {', '.join(CLIENTS)}")
    _validate_transport(transport)
    endpoint = url or DEFAULT_HTTP_URL
    cmd, args = ("", []) if transport == "http" else command(source, audio, resolve=True)
    if client == "claude-code":
        label = CLIENTS[client][0]
        argv = (
            ["claude", "mcp", "add", "--scope", "user", "--transport", "http", NAME, endpoint]
            if transport == "http"
            else ["claude", "mcp", "add", "--scope", "user", NAME, "--", cmd, *args]
        )
        if dry_run:
            return {
                "client": client,
                "label": label,
                "method": "cli",
                "transport": transport,
                "path": None,
                "command": argv,
                "written": False,
            }
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError(
                f"claude CLI not found on PATH; run: "
                f"{snippet(client, source, audio, transport=transport, url=endpoint)[1]}"
            )
        had = _in_claude_code()
        new = (
            {"type": "http", "url": endpoint}
            if transport == "http"
            else {"type": "stdio", "command": cmd, "args": args}
        )
        wanted = _renewed(had, new)
        if had is None:
            _claude(exe, *argv[2:])
        elif had != wanted:
            _replace_in_claude_code(exe, had, wanted)
        return {
            "client": client,
            "label": label,
            "method": "cli",
            "transport": transport,
            "path": str(_claude_json()) if had else None,
            "command": [exe, *argv[1:]],
            "written": had != wanted,
        }
    target = Path(path) if path is not None else config_path(client, project)
    assert target is not None
    # Windows PowerShell and some editors put a byte order mark in front
    existing = target.read_text(encoding="utf-8-sig") if target.exists() else ""
    if client == "codex":
        updated = _merge_codex_toml(existing, NAME, cmd, args, transport=transport, url=endpoint)
    else:
        key = _root_key(client)
        entry = _server_entry(client, cmd, args, transport=transport, url=endpoint)
        try:
            updated = _merge_json(existing, key, NAME, entry)
        except json.JSONDecodeError as exc:
            # comments are allowed there, but writing the file back would lose them
            raise ValueError(
                f"{target} is not plain JSON (line {exc.lineno}: {exc.msg}) and was left as it "
                f"is; add this to it: {json.dumps({key: {NAME: entry}})}"
            ) from exc
    changed = updated != existing
    backup: str | None = None
    if not dry_run and changed:
        if target.exists():
            backup = str(paths.back_up(target))
        paths.write_whole(target, updated)
    return {
        "client": client,
        "label": CLIENTS[client][0],
        "method": "file",
        "transport": transport,
        "path": str(target),
        "backup": backup,
        "changed": changed,
        "written": not dry_run and changed,
        "config": updated,
    }


def _is_this_server(entry: Any) -> bool:
    """Another MCP server for FL Studio may be registered under the same name."""
    return bool(re.search(r"fl[-_]mcp|:\d+/mcp", json.dumps(entry), re.I))


def remove_client(client: str, dry_run: bool = False) -> str | None:
    """Take this server out of a client's config, with a backup. Returns the config, or None when
    there is no entry of this server in it."""
    if client == "claude-code":
        if not _is_this_server(_in_claude_code()):
            return None
        if not dry_run:
            exe = shutil.which("claude")
            if not exe:
                raise RuntimeError(f"run this yourself: claude mcp remove --scope user {NAME}")
            _claude(exe, "remove", "--scope", "user", NAME)
        return str(_claude_json())
    if client == "vscode" and not is_client_installed(client):
        return None
    target = config_path(client)
    if target is None or not target.is_file():
        return None
    existing = target.read_text(encoding="utf-8-sig")
    if NAME not in existing:
        return None
    by_hand = f"take {NAME} out of {target} by hand"
    if client == "codex":
        tl = _tomllib()
        before = tl.loads(existing)
        if not _is_this_server((before.get("mcp_servers") or {}).get(NAME)):
            return None
        updated = _codex_rest(existing) + "\n"
        after = tl.loads(updated)
        if _others(after, NAME) != _others(before, NAME) or NAME in after.get("mcp_servers", {}):
            raise ValueError(f"{by_hand}: its lines cannot be told from the others")
    else:
        try:
            data = json.loads(existing)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{by_hand}: it is not plain JSON (line {exc.lineno})") from None
        section = data.get(_root_key(client)) if isinstance(data, dict) else None
        if not isinstance(section, dict) or not _is_this_server(section.get(NAME)):
            return None
        del section[NAME]
        updated = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if not dry_run:
        paths.back_up(target)
        paths.write_whole(target, updated)
    return str(target)


def install_all(
    source: str = "auto",
    audio: bool = True,
    *,
    project: Path | None = None,
    dry_run: bool = False,
    transport: str = "stdio",
    url: str | None = None,
    only_installed: bool = False,
) -> list[dict[str, Any]]:
    """Register FL-MCP with supported clients, continuing cleanly if optional tools are absent."""
    _validate_transport(transport)
    results: list[dict[str, Any]] = []
    has_npx = bool(shutil.which("npx"))
    for key, (label, _) in CLIENTS.items():
        if (
            key == "vscode"
            and project is None
            and not (_app_data_base() / "Code" / "User").is_dir()
        ):
            results.append(
                {
                    "client": key,
                    "label": label,
                    "method": "file",
                    "transport": transport,
                    "path": None,
                    "ok": True,
                    "skipped": True,
                    "written": False,
                    "reason": "VS Code user dir absent; pass --project for .vscode/mcp.json",
                }
            )
            continue
        if only_installed and not is_client_installed(key, project):
            results.append(
                {
                    "client": key,
                    "label": label,
                    "method": "cli" if key == "claude-code" else "file",
                    "transport": transport,
                    "path": None,
                    "ok": True,
                    "skipped": True,
                    "written": False,
                    "reason": "client not detected on this computer",
                }
            )
            continue
        chosen_transport = (
            "stdio"
            if (key == "claude-desktop" and transport == "http" and not has_npx)
            else transport
        )
        try:
            res = install_client(
                key,
                source,
                audio,
                project=project,
                dry_run=dry_run,
                transport=chosen_transport,
                url=url,
            )
            if chosen_transport != transport:
                res["fallback"] = "npx not on PATH; registered stdio instead of HTTP mcp-remote"
            results.append({"ok": True, "skipped": False, **res})
        except (OSError, ValueError, RuntimeError) as exc:
            cfg = config_path(key, project)
            msg = str(exc)
            missing_cli = key == "claude-code" and "not found on PATH" in msg
            results.append(
                {
                    "client": key,
                    "label": label,
                    "method": "cli" if key == "claude-code" else "file",
                    "transport": chosen_transport,
                    "path": str(cfg) if cfg is not None else None,
                    "ok": missing_cli,
                    "skipped": missing_cli,
                    "written": False,
                    "error": msg,
                }
            )
    return results


def failures(results: list[dict[str, Any]]) -> str:
    """What went wrong in the answer of install_all, "" when nothing did."""
    return "; ".join(
        f"{r['label']}: {r.get('error') or 'failed'}" for r in results if not r.get("ok", True)
    )


def client_statuses(project: Path | None = None) -> list[dict[str, Any]]:
    """Inspect whether FL-MCP is registered in each supported AI client config."""
    out: list[dict[str, Any]] = []
    for key, (label, where) in CLIENTS.items():
        cfg = config_path(key, project)
        inspect_file = _claude_json() if key == "claude-code" else cfg
        configured = False
        transport = ""
        error = ""
        if inspect_file is not None and inspect_file.is_file():
            try:
                raw = inspect_file.read_text(encoding="utf-8-sig")
                if key == "codex":
                    tl = _tomllib()
                    if tl:
                        data = tl.loads(raw)
                        entry = (data.get("mcp_servers") or {}).get(NAME)
                    else:
                        in_sec = False
                        found_sec = False
                        has_url = False
                        for line in raw.splitlines():
                            if _CODEX_SECTION.match(line):
                                in_sec = True
                                found_sec = True
                                continue
                            if in_sec and _ANY_TABLE.match(line):
                                break
                            if in_sec and re.match(r"^\s*url\s*=", line):
                                has_url = True
                                break
                        entry = (
                            ({"url": "http"} if has_url else {"match": True}) if found_sec else None
                        )
                else:
                    data = json.loads(raw)
                    sec_key = _root_key(key)
                    entry = (data.get(sec_key) or {}).get(NAME) if isinstance(data, dict) else None
                    if entry is None and key == "claude-code" and isinstance(data, dict):
                        for proj_cfg in (data.get("projects") or {}).values():
                            if isinstance(proj_cfg, dict):
                                cand = (proj_cfg.get("mcpServers") or {}).get(NAME)
                                if isinstance(cand, dict):
                                    entry = cand
                                    break
                if isinstance(entry, dict):
                    configured = True
                    args_val = entry.get("args")
                    has_remote = isinstance(args_val, list) and any(
                        "mcp-remote" in str(a) for a in args_val
                    )
                    transport = (
                        "http"
                        if (
                            "url" in entry
                            or "httpUrl" in entry
                            or "serverUrl" in entry
                            or entry.get("type") == "remote"
                            or has_remote
                        )
                        else "stdio"
                    )
            except Exception as exc:
                error = str(exc)
        out.append(
            {
                "id": key,
                "name": label,
                "hint": where,
                "installed": is_client_installed(key, project),
                "path": str(cfg) if cfg is not None else None,
                "exists": bool(inspect_file and inspect_file.is_file()),
                "configured": configured,
                "transport": transport,
                "error": error,
            }
        )
    return out
