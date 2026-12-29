"""Live studio visualizer and incoming/outgoing traffic monitor (HTTP + stdlib).

Serves a dark DAW-styled local web UI on 127.0.0.1 that displays:
- Real-time incoming/outgoing MCP tool calls and MIDI bridge TX/RX frames, bytes & latencies
- Studio overview: FL connection, transport, Channel Rack, Mixer strips, Peak meters & FX slots
- HTML5 Canvas Piano Roll showing queued (inbox.json) vs applied (state.json) notes
- Latest audio loudness (LUFS / true peak / crest) and 7-band spectrum + actionable mix advice
- Production plan timeline, auto-discovered .flp templates, and layer-by-layer doctor checks
- Session: the undo journal with rollback, the staged draft queue, edits made by hand, playbooks
"""

from __future__ import annotations

import contextlib
import importlib.resources
import importlib.util
import json
import math
import os
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from fl_mcp import (
    __version__,
    desk,
    draft,
    guides,
    localonly,
    mixing,
    notebook,
    paths,
    produce,
    telemetry,
)
from fl_mcp.bridge import DEFAULT_PORT, Bridge, FLError, match_port
from fl_mcp.install import targets

_TEMPLATE_CACHE: dict[str, Any] = {"ts": 0.0, "items": []}
_CACHE_LOCK = threading.Lock()


def load_html() -> str:
    """Return the bundled dark-DAW dashboard HTML UI."""
    local = Path(__file__).with_name("data") / "dashboard.html"
    if local.is_file():
        return local.read_text(encoding="utf-8")
    return importlib.resources.files("fl_mcp").joinpath("data", "dashboard.html").read_text("utf-8")


DASHBOARD_HTML = load_html()


def cached_templates(force: bool = False) -> list[dict[str, Any]]:
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force and _TEMPLATE_CACHE["items"] and now - _TEMPLATE_CACHE["ts"] < 30.0:
            return list(_TEMPLATE_CACHE["items"])
    try:
        items = produce.discover_templates(limit=30)
    except Exception:
        items = []
    with _CACHE_LOCK:
        _TEMPLATE_CACHE["items"] = items
        _TEMPLATE_CACHE["ts"] = now
    return items


_KEPT: dict[Any, tuple[float, Any]] = {}  # replaced, not emptied, when an action has run


def _lately(name: Any, seconds: float, make: Callable[[], Any], reuse: bool) -> Any:
    """What `make` gave within the last `seconds`, or its answer now."""
    memory = _KEPT
    if reuse and name in memory and time.monotonic() - memory[name][0] < seconds:
        return memory[name][1]
    value = make()
    memory[name] = (time.monotonic(), value)
    return value


def _active_port() -> str:
    return os.environ.get("FL_MCP_PORT") or DEFAULT_PORT


def doctor_info() -> dict[str, Any]:
    """Quick non-destructive host layer check (no MIDI ping side-effects)."""
    from fl_mcp.install import diagnose_fl_midi, find_loopmidi, is_loopmidi_running

    port = _active_port()
    info: dict[str, Any] = {
        "version": __version__,
        "port_name": port,
        "midi_inputs": [],
        "midi_outputs": [],
        "midi_port_found": False,
        "midi_error": "",
        "desktop_enabled": desk.enabled(),
        "desktop_mode": desk.mode(),
        "data_dir": str(paths.data_dir()),
        "notes_dir": str(paths.notes_dir()),
    }
    try:
        import mido

        ins = list(mido.get_input_names())
        outs = list(mido.get_output_names())
        info["midi_inputs"] = ins
        info["midi_outputs"] = outs
        has_in = bool(
            match_port(ins, port) or (sys.platform == "darwin" and match_port(ins, "iac"))
        )
        has_out = bool(
            match_port(outs, port) or (sys.platform == "darwin" and match_port(outs, "iac"))
        )
        info["midi_port_found"] = has_in and has_out
    except Exception as exc:
        info["midi_error"] = str(exc)

    fl_user = paths.fl_user_dir()
    dev, scr = targets(fl_user)
    info["fl_script_installed"] = dev.is_file()
    info["piano_roll_script_installed"] = scr.is_file()
    from fl_mcp.bridge import SCRIPT_VERSION, _disk_script_version

    disk_ver = _disk_script_version() if dev.is_file() else None
    info["fl_script_version"] = disk_ver
    info["expected_script_version"] = SCRIPT_VERSION
    info["script_outdated"] = bool(disk_ver is not None and disk_ver < SCRIPT_VERSION)
    info["fl_user_dir"] = str(fl_user)
    info["paths"] = paths.diagnostics()
    info["loopmidi"] = {
        "installed": find_loopmidi() is not None if sys.platform == "win32" else None,
        "running": is_loopmidi_running() if sys.platform == "win32" else None,
    }
    info["fl_midi"] = diagnose_fl_midi(port)
    try:
        info["audio_analysis"] = all(
            sys.modules.get(mod, False) is not None and importlib.util.find_spec(mod) is not None
            for mod in ("numpy", "scipy", "soundfile")
        )
    except Exception:
        info["audio_analysis"] = False
    return info


HAND_EDITS_KEPT = 40


def _journal(b: Any) -> dict[str, Any] | None:
    """The script's undo journal, or None where FL does not report its undo history."""
    try:
        res = b.call({"o": "undo"})
    except FLError:
        return None
    return res if isinstance(res, dict) else None


def _hand_edits(b: Any, status: dict[str, Any]) -> dict[str, Any]:
    """Add what was edited by hand in FL since the last poll to the log kept in the snapshot."""
    snap = telemetry.read_snapshot()
    log = [e for e in (snap.get("hand_edits") or []) if isinstance(e, dict)]
    last, epoch = snap.get("feed_epoch"), status.get("ce")
    if not isinstance(epoch, int):
        return {"hand_edits": log}  # an older controller script
    if isinstance(last, int) and epoch > last:
        try:
            found = b.call({"o": "changes", "since": last})
        except FLError:
            found = {}
        found.pop("e", None)
        if found:
            log.append({"ts": round(time.time(), 3), **found})
    return {"hand_edits": log[-HAND_EDITS_KEPT:], "feed_epoch": epoch}


def session_info(title: str | None = None) -> dict[str, Any]:
    """Draft mode with its queue, the project's notebook, and the playbooks a client can open."""
    return {
        **draft.brief(),
        "notebook": notebook.read(title),
        "playbooks": [
            {"key": t.key, "title": t.title, "when": t.when} for t in guides.TOPICS.values()
        ],
    }


def guide_payload(key: str) -> dict[str, Any] | None:
    """One playbook as the AI reads it, for the Studio's reader."""
    topic = guides.TOPICS.get(key)
    if topic is None:
        return None
    return {"key": topic.key, "title": topic.title, "when": topic.when, "body": guides.body(key)}


def poll_fl_once(bridge_factory: Any = Bridge, *, bridge: Any | None = None) -> dict[str, Any]:
    """Connect or reuse a shared bridge, snapshot live FL Studio state, and update snapshot.json."""
    owns = bridge is None
    b = bridge_factory() if owns else bridge
    try:
        status = b.call({"o": "status"})
        status["title"] = notebook.find_title(status)
        channels = b.call({"o": "list", "k": "channels", "s": 0, "n": 100, "a": 0})
        mixer = b.call({"o": "list", "k": "mixer", "s": 0, "n": 100, "a": 0})
        patterns = b.call({"o": "list", "k": "patterns", "s": 0, "n": 100, "a": 0})
        plugins = b.call({"o": "list", "k": "plugins", "s": 0, "n": 120, "a": 0})
        tracks = [int(r[0]) for r in mixer.get("rows", [])[:32]] or [0]
        raw_peaks = b.call({"o": "peaks", "t": tracks})
        vals = raw_peaks.get("p", []) if isinstance(raw_peaks, dict) else list(raw_peaks)
        peaks_rows = []
        names = {int(r[0]): r[1] for r in mixer.get("rows", [])}
        for idx, t in enumerate(tracks):
            val = mixing.amplitude(vals[idx]) if idx < len(vals) else 0.0
            if t == 0 and isinstance(raw_peaks, dict) and raw_peaks.get("m") is not None:
                val = max(val, float(raw_peaks["m"]))
            db = round(20 * math.log10(val), 1) if val > 1e-6 else -99.0
            peaks_rows.append([t, names.get(t, f"Insert {t}"), db, int(val > 1e-4)])
        peaks = {
            "cols": ["track", "name", "peak_db", "active"],
            "rows": peaks_rows,
            "clipping": [r[0] for r in peaks_rows if r[2] >= 0.0],
        }
        steps_rows = []
        for ch_row in (channels.get("rows") or [])[:12]:
            ch_idx = int(ch_row[0])
            try:
                st_res = b.call(
                    {"o": "steps", "c": ch_idx, "p": 0, "n": 16, "clear": 0, "on": [], "off": []}
                )
                on_set = set(st_res.get("on") or [])
                bits = "".join("1" if s in on_set else "0" for s in range(16))
                steps_rows.append([ch_idx, bits])
            except Exception:
                pass
        telemetry.update_snapshot(
            status=status,
            channels=channels,
            mixer=mixer,
            patterns=patterns,
            plugins=plugins,
            peaks=peaks,
            steps={"cols": ["channel", "bits"], "rows": steps_rows},
            journal=_journal(b),
            **_hand_edits(b, status),
        )
        return {"ok": True, "status": status}
    except (FLError, OSError, Exception) as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if owns:
            try:
                b.close()
            except Exception:
                pass


def build_state(
    *,
    limit: int = 120,
    kind: str | None = None,
    only_errors: bool = False,
    refresh_templates: bool = False,
    reuse: bool = False,
) -> dict[str, Any]:
    """Combined payload for `/api/state` and CLI JSON diagnostics. With `reuse` the parts that
    seldom change and take long are up to 20 s old: the page asks every two seconds."""
    from fl_mcp import app, clients, server, service_daemon, vault

    rt = app.detect_runtime()
    snap = telemetry.read_snapshot()
    proj_title = (snap.get("status") or {}).get("title")
    return {
        "meta": {
            "version": __version__,
            "ts": round(time.time(), 3),
            "port": _active_port(),
            "platform": rt["os"],
            "arch": rt["arch"],
            "app_runtime": rt["default_backend"],
            "desktop_enabled": desk.enabled(),
            "desktop_mode": desk.mode(),
            "profile": os.environ.get("FL_MCP_PROFILE", "full"),
            "readonly": server._is_readonly(),
            "tools_count": _lately(
                ("tools", desk.enabled()), 60, lambda: len(server._tools(desk.enabled())), reuse
            ),
            "data_dir": str(paths.data_dir()),
            "notes_dir": str(paths.notes_dir()),
        },
        "traffic": telemetry.read_traffic(limit=limit, kind=kind, only_errors=only_errors),
        "studio": snap,
        "session": session_info(proj_title),
        "context": telemetry.load_context_layers(proj_title),
        "doctor": _lately("doctor", 6, doctor_info, reuse),
        "paths": paths.diagnostics(),
        "clients": _lately("clients", 20, clients.client_statuses, reuse),
        "service": service_daemon.service_status(),
        "templates": cached_templates(force=refresh_templates),
        "vault": _lately("vault", 20, vault.status, reuse),
    }


def _act_install_scripts(_body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import install

    (paths.fl_user_dir() / "Settings").mkdir(parents=True, exist_ok=True)
    installed = install.install()
    return {
        "ok": True,
        "action": "install_scripts",
        "installed": [str(p) for p in installed],
        "doctor": doctor_info(),
    }


def _act_install_client(body: dict[str, Any], http_port: int) -> dict[str, Any]:
    from fl_mcp import clients, service_daemon

    target = str(body.get("client") or "all").strip()
    transport = str(body.get("transport") or "http").strip()
    source = str(body.get("source") or "auto").strip()
    proj = Path(str(body["project"])) if body.get("project") else None
    endpoint = str(body.get("url") or body.get("http_url") or "")
    if transport == "http" and not endpoint:
        svc = service_daemon.service_status()
        if body.get("start_service") and not svc["running"]:
            try:
                svc = service_daemon.start_daemon()
            except Exception as exc:
                if http_port != service_daemon.DEFAULT_PORT:  # else this window answers there
                    raise ValueError(f"the background service did not start: {exc}") from exc
        # the service's address: this window may run on a port that is gone when it closes
        endpoint = str(svc["mcp_url"])
    if target == "all":
        res: Any = clients.install_all(
            source=source,
            project=proj,
            transport=transport,
            url=endpoint,
            only_installed=bool(body.get("only_installed", False)),
        )
        error = clients.failures(res)
    else:
        res = clients.install_client(
            target, source=source, project=proj, transport=transport, url=endpoint
        )
        error = ""
    return {
        "ok": not error,
        **({"error": error} if error else {}),
        "action": "install_client",
        "result": res,
        "clients": clients.client_statuses(project=proj),
    }


def _act_onboard(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import clients, install

    res = install.onboard(
        fl_dir=body.get("fl_dir") or None,
        notes_dir=body.get("notes_dir") or None,
        auto_install_midi=bool(body.get("install_midi", False)),
        configure_midi=bool(body.get("configure_midi", True)),
        client=str(body.get("client") or "all"),
        transport=str(body.get("transport") or "http"),
        source=str(body.get("source") or "auto"),
        start_service=bool(body.get("start_service", True)),
        autostart_service=bool(body.get("autostart", False)),
        desktop_mode=body.get("desktop_mode") or None,
        prewarm=bool(body.get("prewarm", False)),
    )
    return {
        "action": "onboard",
        **res,
        "doctor": doctor_info(),
        "clients": clients.client_statuses(),
    }


def _act_desktop_mode(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    mode = body.get("mode", "stealth")
    flag_path = desk.set_enabled(mode)
    asked = "on" if mode is True else "off" if mode is False else str(mode).strip().lower()
    want = desk.DEFAULT_ON_MODE if asked == "on" else asked
    if desk.mode() != want:  # FL_MCP_DESKTOP in the environment outranks the saved mode
        return {
            "ok": False,
            "action": "desktop_mode",
            "error": f"saved as '{want}', but FL_MCP_DESKTOP is set in the environment and "
            f"keeps the mode at '{desk.mode()}': unset it to change the mode here",
        }
    return {
        "ok": True,
        "action": "desktop_mode",
        "desktop_enabled": desk.enabled(),
        "desktop_mode": desk.mode(),
        "path": str(flag_path),
    }


def _act_autostart(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import service_daemon

    enable = bool(body.get("enable", True))
    res = (
        service_daemon.enable_autostart(port=service_daemon.service_status()["port"])
        if enable
        else service_daemon.disable_autostart()
    )
    return {"ok": True, "action": "autostart", "autostart": res}


def _act_app_shortcut(_body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import app as studio_app

    return {"ok": True, "action": "app_shortcut", "shortcut": studio_app.install_app_shortcut()}


def _act_vault_download(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import vault

    target = str(body.get("target") or "all").strip()
    if target.lower() not in (*vault.TARGETS, "stems"):  # download() would quietly fetch nothing
        raise ValueError(f"unknown download: {target!r}; choose one of {', '.join(vault.TARGETS)}")
    res = vault.download(target=target, force=bool(body.get("force", False)))
    return {"ok": res["ok"], "action": "vault_download", "result": res, "vault": vault.status()}


def _act_vault_rules(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import vault

    folder = str(body.get("workspace") or "").strip().strip('"')
    if not folder:  # the service runs in a folder of its own, which is nobody's project
        raise ValueError("name the folder of the project that gets the rules")
    res = vault.install_rules(workspace=folder)
    return {"ok": res["ok"], "action": "vault_rules", "result": res}


def _act_cleanup_renders(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import render

    max_keep = int(body.get("max_keep", 10))
    max_age_h = float(body.get("max_age_hours", 24.0))
    res = render.cleanup_renders(max_keep=max_keep, max_age_hours=max_age_h)
    return {"ok": True, "action": "cleanup_renders", **res}


def _act_launch_fl(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp import render

    proj = body.get("project") or None
    res = render.launch_fl(proj)
    return {"ok": True, "action": "launch_fl", **res}


def _act_produce_plan(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    from fl_mcp.music import compose

    genre = str(body.get("genre") or "house").strip()
    key = str(body.get("key") or "Am").strip()
    raw_bpm = body.get("bpm")
    bpm = int(float(raw_bpm)) if raw_bpm not in (None, "") else None
    raw_len = body.get("length") or "short"
    length: str | int = (
        int(raw_len)
        if str(raw_len).isdigit()
        else (str(raw_len) if str(raw_len) in ("sketch", "short", "full") else "short")
    )
    built = compose(genre, key=key, bpm=bpm, length=length)
    saved = produce.save_plan(built)
    summary = built.summary()
    telemetry.update_snapshot(latest_plan=summary)
    return {"ok": True, "action": "produce_plan", "plan": summary, "path": str(saved)}


def _act_notes(body: dict[str, Any], get_bridge: Any) -> dict[str, Any]:
    from fl_mcp import server
    from fl_mcp.music import theory

    clear_mode = body.get("clear")
    if clear_mode == "queue":
        server._drop_notes(paths.notes_dir())
        telemetry.update_snapshot(piano_inbox={"notes": [], "clear": False})
        return {"ok": True, "action": "notes", "cleared_queue": True}

    raw_notes = list(body.get("notes") or [])
    chords = str(body.get("chords") or "").strip()
    if chords:
        raw_notes.extend(theory.chords_to_notes(chords))
    clean = [server._note(n) for n in raw_notes]

    if bool(body.get("preview")):
        if not clean:
            return {"ok": False, "action": "notes", "error": "enter chords or notes first"}
        b = get_bridge()
        ch_arg = body.get("channel")
        ch = (
            int(ch_arg)
            if ch_arg not in (None, "")
            else int((b.call({"o": "status"}) or {}).get("ch") or 0)
        )
        seen: dict[int, int] = {}
        for r in clean:
            seen.setdefault(int(r[0]), int(r[3]))
        pitches = list(seen.items())[:16]
        for p, v in pitches:
            b.call({"o": "note", "c": ch, "n": p, "v": v})
        time.sleep(0.22)
        for p, _ in pitches:
            b.call({"o": "note", "c": ch, "n": p, "v": 0})
        return {"ok": True, "action": "notes", "previewed": len(pitches), "channel": ch}

    clear_roll = clear_mode in (True, "roll", "all")
    if not clean and not clear_roll:
        return {"ok": False, "action": "notes", "error": "enter chords or notes to queue"}
    payload = {
        "serial": secrets.randbelow(2**31),
        "replace": clear_roll,
        "notes": clean,
        "ts": round(time.time(), 3),
    }
    server._queue_notes(paths.notes_dir(), payload)
    telemetry.update_snapshot(piano_inbox={**payload, "clear": clear_roll})
    return {"ok": True, "action": "notes", "queued": len(clean), "cleared": bool(clear_roll)}


def _act_bridge(
    action: str, body: dict[str, Any], get_bridge: Any, bridge_factory: Any
) -> dict[str, Any]:
    b = get_bridge()
    if action == "transport":
        act = str(body.get("transport_action") or body.get("a") or "").strip()
        res = b.call({"o": "tr", "a": act, "v": body.get("value")})
    elif action == "set":
        kind = str(body.get("kind") or "mixer").strip()
        idx = int(body.get("index", 0))
        res = b.call({"o": "set", "k": kind, "i": idx, "p": dict(body.get("props") or {})})
    else:
        ch = int(body.get("channel", 0))
        step_idx = max(0, min(63, int(body.get("step", 0))))
        turn_on = bool(body.get("on", True))
        res = b.call(
            {
                "o": "steps",
                "c": ch,
                "p": 0,
                "n": 16,
                "clear": 0,
                "on": [step_idx] if turn_on else [],
                "off": [] if turn_on else [step_idx],
            }
        )
    poll_fl_once(bridge_factory, bridge=b)
    return {"ok": True, "action": action, "result": res}


def _act_draft(body: dict[str, Any], _http_port: int) -> dict[str, Any]:
    """Turn draft mode on or off, or drop staged edits (one by number, or all)."""
    if body.get("action") == "draft_mode":
        return {"ok": True, "action": "draft_mode", **draft.set_on(bool(body.get("on")))}
    n = body.get("n")
    dropped = draft.drop(None if n in (None, "") else [int(n)])
    return {"ok": True, "action": "draft_discard", "dropped": dropped, **draft.brief()}


_APPLY_LOCK = threading.Lock()  # two applies at once would swap the bridge under each other


def _act_session(
    action: str, body: dict[str, Any], get_bridge: Any, bridge_factory: Any
) -> dict[str, Any]:
    """Apply the staged edits, set a checkpoint, or roll the project back to a journal entry."""
    from fl_mcp import server

    b = get_bridge()
    out: dict[str, Any] = {"ok": True, "action": action}
    if action == "draft_apply":
        import anyio

        # The tools talk to FL through server.bridge; this thread has no event loop of its own.
        if not _APPLY_LOCK.acquire(blocking=False):
            return {"ok": False, "action": action, "error": "an apply is already running"}
        try:
            prev, server.bridge = server.bridge, b
            try:
                res = anyio.run(server._apply_staged, body.get("anyway") is True)
            except server.OtherProject as exc:
                error = f"{exc.what}. Press again to run them here"
                return {"ok": False, "action": action, "error": error, "other_project": True}
            finally:
                server.bridge = prev
        finally:
            _APPLY_LOCK.release()
        if res.get("failed"):
            out["ok"] = False
            out["error"] = f"{res['failed']['call']}: {res['failed']['error']}"
    elif action == "checkpoint":
        res = b.call({"o": "undo", "a": "mark"})
    else:
        req: dict[str, Any] = {"o": "undo", "a": "to"}
        if body.get("n") not in (None, ""):
            req["n"] = int(body["n"])
        res = b.call(req)
    poll_fl_once(bridge_factory, bridge=b)
    return {**out, "result": res}


def _act_note(body: dict[str, Any], get_bridge: Any) -> dict[str, Any]:
    """Write to the notebook of the project the page shows; a ticked step sets a checkpoint."""
    title = (telemetry.read_snapshot().get("status") or {}).get("title")
    shown, name = body.get("project"), notebook.project(title)
    if shown not in (None, name):
        raise ValueError(f"FL Studio has {name or 'an unsaved project'} open now, not {shown}")
    text = str(body.get("text") or "")
    res = notebook.write(title, text)
    if res.get("finished") and not draft.on():
        try:
            res["checkpoint"] = get_bridge().call({"o": "undo", "a": "mark"}).get("mark")
        except Exception as exc:
            res["warning"] = f"written, but no checkpoint was set: {exc}"
    return {"ok": True, "action": "note", "result": res}


def _act_listen(body: dict[str, Any], get_bridge: Any) -> dict[str, Any]:
    """Play the project for a few seconds and measure what reaches the output device. With
    `tracks`, hear those one at a time; with `cut` as well, cut the bands they crowd."""
    from fl_mcp import listen

    seconds = min(max(float(body.get("seconds") or 4), 1.0), 30.0)
    if body.get("tracks"):
        tracks = [int(t) for t in body["tracks"]]
        each = listen.apart(get_bridge().call, tracks, seconds, cut=bool(body.get("cut")))
        return {"ok": True, "action": "listen", "result": each}
    heard = listen.hear(get_bridge().call, seconds)
    if heard.get("silent"):
        return {
            "ok": False,
            "action": "listen",
            "error": str(heard.get("why") or "nothing was heard"),
            "result": heard,
        }
    telemetry.update_snapshot(audio={**heard, "live": True})
    return {"ok": True, "action": "listen", "result": heard}


def _act_sidechain(body: dict[str, Any], get_bridge: Any, bridge_factory: Any) -> dict[str, Any]:
    """Key the ducked track's Fruity Limiter from the trigger track; source 0 takes it away.
    With `measure`, play the bars and say how far the ducked track dips."""
    from fl_mcp import sidechain, uiload

    b = get_bridge()
    source, target = int(body.get("source") or 0), int(body.get("target") or 0)
    if body.get("measure"):
        seconds = min(max(float(body.get("seconds") or 4), 1.0), 30.0)
        return {
            "ok": True,
            "action": "sidechain",
            "result": sidechain.depth(b.call, source, target, seconds),
        }
    res = sidechain.key(
        b.call,
        source,
        target,
        duck=bool(body.get("apply")),
        load=lambda track: uiload.load(b.call, sidechain.LIMITER, track),
    )
    poll_fl_once(bridge_factory, bridge=b)
    return {"ok": True, "action": "sidechain", "result": res}


def _act_mix(body: dict[str, Any], get_bridge: Any, bridge_factory: Any) -> dict[str, Any]:
    """Check the mix as `fl_mix action=doctor` does; with `fix`, make its safe corrections."""
    import re

    from fl_mcp import chain, mixing

    b = get_bridge()
    seconds = min(max(float(body.get("seconds") or 4), 1.0), 30.0)
    if body.get("fix"):
        res = mixing.fix_mix(b.call, seconds)
        poll_fl_once(bridge_factory, bridge=b)
        return {"ok": True, "action": "mix", "result": res}
    doc = chain.doctor(b.call, seconds)
    loud = re.search(r"targets='([\d,]+)'", str(doc.get("next") or ""))
    doc["loudest"] = [int(t) for t in loud.group(1).split(",")] if loud else []
    telemetry.update_snapshot(doctor=doc)
    return {"ok": True, "action": "mix", "result": doc}


_HOST_ACTIONS = {
    "draft_mode": _act_draft,
    "draft_discard": _act_draft,
    "install_scripts": _act_install_scripts,
    "install_client": _act_install_client,
    "desktop_mode": _act_desktop_mode,
    "autostart": _act_autostart,
    "app_shortcut": _act_app_shortcut,
    "produce_plan": _act_produce_plan,
    "onboard": _act_onboard,
    "vault_download": _act_vault_download,
    "vault_rules": _act_vault_rules,
    "cleanup_renders": _act_cleanup_renders,
    "launch_fl": _act_launch_fl,
}


_LIVE = ("play", "pause", "stop", "record", "loop", "metronome", "position")
_PATH_FIELDS = ("project", "workspace", "notes_dir", "fl_dir", "path", "out_dir", "reference")
_WRITES = {  # host actions that write or delete files
    "install_scripts": "install the scripts into FL",
    "install_client": "write the AI client settings",
    "desktop_mode": "change the desktop mode",
    "autostart": "change autostart",
    "app_shortcut": "create a shortcut",
    "produce_plan": "save a plan file",
    "onboard": "set FL Studio up",
    "vault_download": "download files",
    "vault_rules": "write rule files into a project",
    "cleanup_renders": "delete renders",
    "draft_discard": "discard staged edits",
}


def _edits(action: str, body: dict[str, Any]) -> str | None:
    """What a Studio action would change in the open project; None when it only looks or plays.

    It draws the line where the tools draw it, so read-only mode holds for the buttons too."""
    if action in ("set", "step"):
        return "edit the project"
    if action == "transport":
        act = str(body.get("transport_action") or body.get("a") or "").strip()
        return None if act in _LIVE else f"set the {act or 'transport'}"
    if action == "notes":
        return None if body.get("preview") else "change the piano roll queue"
    if action == "draft_apply":
        return "apply staged edits"
    if action == "rollback":
        return "roll the project back"
    if action == "listen" and body.get("tracks"):
        return "cut bands" if body.get("cut") else "mute the other tracks while listening"
    if action == "sidechain":
        return "mute the trigger while measuring" if body.get("measure") else "set a sidechain"
    if action == "mix" and body.get("fix"):
        return "fix the mix"
    if action == "note":
        return "write notes"
    if action in _WRITES:
        return _WRITES[action]
    return None


def dispatch_action(
    body: dict[str, Any],
    *,
    bridge_factory: Any = Bridge,
    bridge: Any | None = None,
    http_port: int = 8765,
) -> dict[str, Any]:
    """Execute an interactive Studio Desktop App action and return structured status."""
    action = str(body.get("action") or "").strip()
    if not action:
        return {"ok": False, "action": "", "error": "missing action"}

    owns = bridge is None
    b: Any | None = None

    def get_bridge() -> Any:
        nonlocal b
        if b is None:
            b = bridge_factory() if owns else bridge
        return b

    try:
        for key in _PATH_FIELDS:
            if body.get(key):
                paths.allowed(str(body[key]))  # FL_MCP_ALLOWED_DIRS, as for the tools
        what = _edits(action, body)
        if what:
            from fl_mcp import server

            if server._is_readonly():
                return {
                    "ok": False,
                    "action": action,
                    "error": f"read-only mode is on (FL_MCP_READONLY=1): the Studio cannot {what}",
                }
        host_fn = _HOST_ACTIONS.get(action)
        if host_fn is not None:
            return host_fn(body, http_port)
        if action == "notes":
            return _act_notes(body, get_bridge)
        if action in ("transport", "set", "step"):
            return _act_bridge(action, body, get_bridge, bridge_factory)
        if action in ("draft_apply", "checkpoint", "rollback"):
            return _act_session(action, body, get_bridge, bridge_factory)
        if action == "note":
            return _act_note(body, get_bridge)
        if action == "listen":
            return _act_listen(body, get_bridge)
        if action == "sidechain":
            return _act_sidechain(body, get_bridge, bridge_factory)
        if action == "mix":
            return _act_mix(body, get_bridge, bridge_factory)
        return {"ok": False, "action": action, "error": f"unknown action: {action}"}
    except (Exception, SystemExit) as exc:
        return {"ok": False, "action": action, "error": str(exc)}
    finally:
        global _KEPT
        _KEPT = {}
        if owns and b is not None:
            try:
                b.close()
            except Exception:
                pass


def make_handler(bridge_factory: Any = Bridge) -> type[BaseHTTPRequestHandler]:
    from fl_mcp import live

    meters = live.Tracks(lambda: contextlib.closing(bridge_factory()))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, body: bytes, content_type: str, cache: str = "no-store") -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            for name, value in localonly.PAGE_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _stream(self, events: Iterator[str]) -> None:
            self.close_connection = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with contextlib.suppress(OSError):  # the page was closed
                for event in events:
                    self.wfile.write(event.encode("utf-8"))

        def _refused(self) -> bool:
            bound = str(self.server.server_address[0])
            refused = localonly.refusal(urlparse(self.path).path, self.headers, bound)
            if refused is not None:
                size = self.headers.get("Content-Length") or ""
                if size.isdigit() and int(size) <= 65536:
                    self.rfile.read(int(size))  # unread, it would reset the connection
                self._send_json({"error": refused[1]}, refused[0])
            return refused is not None

        def do_GET(self) -> None:
            from fl_mcp import clients, service_daemon
            from fl_mcp.assets import load_asset

            if self._refused():
                return
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self._send_bytes(
                    load_html().encode("utf-8"), "text/html; charset=utf-8", "no-cache"
                )
                return
            if parsed.path in ("/favicon.ico", "/favicon.png"):
                loaded = load_asset("favicon.png")
                if loaded:
                    self._send_bytes(loaded[0], loaded[1], "public, max-age=3600")
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            if parsed.path == "/manifest.webmanifest":
                from fl_mcp import app as studio_app

                body = json.dumps(studio_app.app_manifest(), ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/manifest+json", "public, max-age=3600")
                return
            if parsed.path.startswith("/assets/"):
                loaded = load_asset(parsed.path[len("/assets/") :])
                if loaded:
                    self._send_bytes(loaded[0], loaded[1], "public, max-age=3600")
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            if parsed.path == "/api/state":
                refresh = "refresh_templates=1" in parsed.query
                self._send_json(build_state(refresh_templates=refresh, reuse=not refresh))
                return
            if parsed.path == "/api/doctor":
                self._send_json(doctor_info())
                return
            if parsed.path == "/api/paths":
                self._send_json(paths.diagnostics())
                return
            if parsed.path == "/api/clients":
                self._send_json(
                    {
                        "clients": clients.client_statuses(),
                        "service": service_daemon.service_status(),
                    }
                )
                return
            if parsed.path == "/api/service":
                self._send_json(service_daemon.service_status())
                return
            if parsed.path == "/api/vault":
                from fl_mcp import vault

                self._send_json(vault.status())
                return
            if parsed.path == "/api/live":
                fresh = "fresh" in parse_qs(parsed.query, keep_blank_values=True)
                self._stream(live.stream(fresh=fresh))
                return
            if parsed.path == "/api/meters":
                self._stream(live.stream(meters))
                return
            if parsed.path == "/api/guide":
                found = guide_payload(parse_qs(parsed.query).get("key", [""])[0])
                if found:
                    self._send_json(found)
                    return
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 65536:  # no action needs more than 64 KB
                    return {}
                raw = json.loads(self.rfile.read(length).decode("utf-8"))
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

        def do_POST(self) -> None:
            if self._refused():
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/poll":
                self._send_json(poll_fl_once(bridge_factory))
                return
            if parsed.path == "/api/action":
                port_num = int(getattr(self.server, "server_port", 8765))
                self._send_json(
                    dispatch_action(
                        self._read_json_body(),
                        bridge_factory=bridge_factory,
                        http_port=port_num,
                    )
                )
                return
            if parsed.path == "/api/traffic/clear":
                cleared = telemetry.clear_traffic()
                self._send_json({"cleared": cleared})
                return
            if parsed.path == "/api/templates/refresh":
                items = cached_templates(force=True)
                self._send_json({"count": len(items), "templates": items})
                return
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def start_server(
    host: str = "127.0.0.1", port: int = 8765, bridge_factory: Any = Bridge
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(bridge_factory))


def serve_dashboard(
    port: int = 8765,
    open_browser: bool = True,
    poll_first: bool = False,
    *,
    backend: str = "auto",
) -> int:
    """Start the local Studio server and open it inside a native desktop app window."""
    from fl_mcp import app, service_daemon

    st = service_daemon.service_status()
    if st["running"] and st.get("port") == port:
        if poll_first:
            poll_fl_once()
        url = str(st["url"])
        print(f"FL-MCP Background Service already hosts Studio at {url}", flush=True)
        if open_browser:
            app.open_studio_window(url, backend=backend, host="127.0.0.1", port=port)
        return 0
    if poll_first:
        poll_fl_once()
    srv = start_server("127.0.0.1", port)
    actual_port = srv.server_port
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"FL-MCP Studio running at {url} (Ctrl+C to stop)", flush=True)
    rt = app.detect_runtime()
    chosen = rt["default_backend"] if backend == "auto" else backend
    if open_browser and chosen in ("webview", "native"):
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            app.open_studio_window(url, backend=chosen, host="127.0.0.1", port=actual_port)
        finally:
            srv.shutdown()
            srv.server_close()
        return 0
    if open_browser:
        threading.Timer(
            0.3,
            lambda: app.open_studio_window(url, backend=chosen, host="127.0.0.1", port=actual_port),
        ).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped FL-MCP Studio.")
    finally:
        srv.server_close()
    return 0
