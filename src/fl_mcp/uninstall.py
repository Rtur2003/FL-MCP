"""Take back what `fl-mcp setup`, `onboard`, `service` and `app --install-shortcut` put on this
computer. `found` lists only what is there and is this server's own; nothing changes until `act`
of a row is called."""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from fl_mcp import app, bridge, clients, install, paths, service_daemon


class Item(NamedTuple):
    kind: str
    text: str
    act: Callable[[], Any]


def _drop(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _raises(problem: Exception) -> Callable[[], None]:
    def act() -> None:
        raise problem

    return act


def _stop_service() -> None:
    done = service_daemon.stop_daemon()
    if not done["stopped"]:
        raise RuntimeError(f"process {done['pid']} did not stop")


def _drop_scripts(files: list[Path], folder: Path) -> None:
    for file in files:
        _drop(file)
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def found() -> list[Item]:
    out = []
    for client, (label, _) in clients.CLIENTS.items():
        try:
            where = clients.remove_client(client, dry_run=True)
        except (OSError, ValueError, RuntimeError) as exc:
            out.append(Item("client", f"{label}: {exc}", _raises(exc)))
            continue
        if where:
            text = f"{label}: the entry {clients.NAME} in {where}"
            out.append(Item("client", text, lambda c=client: clients.remove_client(c)))
    if service_daemon.service_status()["running"]:
        out.append(Item("service", "the background service that runs now", _stop_service))
    auto = service_daemon.autostart_status()
    if auto["enabled"]:
        text = f"the start of the service at login ({auto['backend']})"
        out.append(Item("autostart", text, service_daemon.disable_autostart))
    out += [
        Item("shortcut", str(file), lambda f=file: _drop(f))
        for file in app.shortcut_files()
        if file.exists()
    ]
    device, script = install.targets()
    own = [device, *(device.with_name(n) for n in (bridge.BOX_IN, bridge.BOX_OUT, "__pycache__"))]
    own += [script, *(script.with_name(n) for n in ("inbox.json", "state.json"))]
    own = [file for file in own if file.exists()]
    if own:
        names = ", ".join(file.name for file in own)
        text = f"{names} in {device.parents[2]}"
        out.append(Item("scripts", text, lambda: _drop_scripts(own, device.parent)))
    return out


def stays() -> list[str]:
    """What is left on purpose, with the way to remove it."""
    out = []
    data = paths.data_dir()
    if data.is_dir():
        out.append(f"{data}: backups, exports, learned parameters and downloads. Delete it by hand")
    scores = paths.fl_user_dir() / "Presets" / "Scores" / "FL-MCP"
    if scores.is_dir():
        out.append(f"{scores}: score files you can use in FL without this program")
    if install.find_loopmidi():
        out.append(
            "loopMIDI and its port: other programs may use them. Windows removes it as an app"
        )
    out.append("in FL Studio, Options > MIDI Settings: the controller type of the port")
    out.append("the package: `uv tool uninstall fl-mcp` or `pip uninstall fl-mcp`, as you got it")
    return out


def run(yes: bool = False) -> int:
    items = found()
    if not items:
        print("Nothing of FL-MCP is set up on this computer.")
    elif not yes:
        print("These would be removed:")
    failed = False
    for item in items:
        mark = "    "
        if yes:
            try:
                item.act()
                mark = "[ok]"
            except (OSError, ValueError, RuntimeError) as exc:
                failed, mark = True, "[!!]"
                item = item._replace(
                    text=item.text if str(exc) in item.text else f"{item.text}: {exc}"
                )
        print(f"{mark} {item.kind:<10} {item.text}")
    print("\nThese stay:")
    for line in stays():
        print(f"     {line}")
    if items and not yes:
        print("\nNothing has changed. `fl-mcp uninstall --yes` removes the first list.")
        if install.is_fl_running():
            print("Close FL Studio before that: it uses the scripts now.")
    return int(failed)
