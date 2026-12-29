"""MCP server for FL Studio. Tool schemas are kept flat and small so every model can use them."""

import contextlib
import contextvars
import difflib
import functools
import inspect
import json
import math
import os
import re
import secrets
import threading
import time
import traceback
from collections.abc import AsyncIterator
from importlib import resources
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from mcp.server import MCPServer
from mcp.server.mcpserver import Audio, Context, Image
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.shared.exceptions import MCPError
from mcp.types import ToolAnnotations
from pydantic import BeforeValidator, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from fl_mcp import (
    __version__,
    abtest,
    atlas,
    audio,
    audition,
    automix,
    breed,
    chain,
    chop,
    clip,
    desk,
    draft,
    finish,
    flp,
    flpdiff,
    guides,
    hum,
    jobs,
    knobs,
    library,
    listen,
    masking,
    mastering,
    mixing,
    notebook,
    oneshot,
    patches,
    picture,
    popupkeys,
    produce,
    render,
    roundtrip,
    separate,
    sidechain,
    telemetry,
    transcribe,
    uiload,
    units,
    versions,
    vocal,
)
from fl_mcp import deliver as delivery
from fl_mcp import sections as sectioned
from fl_mcp.bridge import Bridge, FLError
from fl_mcp.commerce import Gate, LicenseError, Spend
from fl_mcp.music import GENRES, compose, moves, theory
from fl_mcp.music.genres import BASE_MIX
from fl_mcp.paths import (
    allowed,
    allowed_dirs,
    data_dir,
    fl_folder,
    notes_dir,
    read_json,
    unused,
)

INSTRUCTIONS = (
    "Controls the FL Studio running on this computer through the FL MCP controller script "
    "(if calls time out, the user should run `fl-mcp doctor`). Indices: channels and mixer tracks "
    "0-based (mixer 0 = Master, 1-125 inserts), patterns and playlist tracks 1-based. Volume 0-1 "
    "(0.8 = 0 dB), pan -1..1, colors #RRGGBB. MIDI note 60 is C4 (FL's piano roll labels it C5). "
    "FL's API cannot create channels or plugins or place playlist clips; fl_produce action=edit "
    "changes clips and automation points in the project file and loads it again. To make music "
    "fast use "
    "fl_produce: one call builds a genre-aware song plan, writes drums into the Channel Rack and "
    "exports a MIDI file with everything; action=flp writes a ready .flp with sounds. fl_mix "
    "measures while the project plays (peaks, loudness, each track alone, how far a sidechain "
    "ducks) and balances levels. Melodies and chords reach the piano "
    "roll through fl_notes (the user runs Tools > Scripting > FL MCP once). Inspect with "
    "fl_status/fl_list, change with fl_set; use fl_api + fl_call only for anything else. Before "
    "a set of edits call fl_transport action=checkpoint: action=rollback takes the project back "
    "to it; action=draft queues edits for the user to read first; action=note keeps a plan and "
    "notes with the project for the next session. After a change to the sound, measure again. "
    "Before a task read its playbook: fl_api module=guide lists them (drums, bass, arrange, sound, "
    "vocal, mix, master, reference, deliver, review, safe, handoff)."
)
DESK_NOTE = (
    " fl_desk is on: in stealth/polite mode screenshots use PrintWindow and shortcuts use "
    "background PostMessage before touching focus (and polite restores your previous window). Use "
    "it for what the API cannot do: macro=script applies queued piano roll notes, macro=export "
    "bakes audio, macro=open loads a project. Take a shot first; clicks read off the shot."
)
CREDITS_NOTE = (
    " fl_produce (new plans, .flp projects) and fl_mix balance use licence credits; fl_status "
    "shows the balance and prices. If credits run out, tell the user instead of retrying."
)

bridge = Bridge()
gate = Gate()
Beats = Annotated[float, Field(ge=0)]
Index = Annotated[int, Field(ge=0)]
Genre = Literal[tuple(GENRES)]  # type: ignore[valid-type]
AnyGenre = Annotated[str | None, Field(description="as in fl_produce")]
_PROBE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_FEED: dict[str, int | None] = {"epoch": None}  # the last change epoch this process has read
_FEED_SILENT = {"until": 0.0}


def _genre(name: str | None) -> str | None:
    """The key of a genre from its key or its name, as in `Drum & bass`."""
    if not name:
        return None

    def plain(text: str) -> str:
        return re.sub(r"[\W_]+", "", text.lower().replace("&", "and"))

    if plain(name) in (exact := {plain(key): key for key in GENRES}):
        return exact[plain(name)]
    named = [key for key, g in GENRES.items() if plain(name) and plain(name) in plain(g.name)]
    if len(named) == 1:
        return named[0]
    raise ToolError(f"unknown genre {name!r}; one of {', '.join(GENRES)}")


def _spelled(name: Any) -> Any:
    """What `_genre` finds for it; what is no genre stays, for the error that lists them all."""
    try:
        return _genre(name) if isinstance(name, str) else name
    except ToolError:
        return name


def _is_readonly() -> bool:
    if os.environ.get("FL_MCP_READONLY", "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    return os.environ.get("FL_MCP_PROFILE", "").strip().lower() == "read-only"


_APPLYING: contextvars.ContextVar[bool] = contextvars.ContextVar("fl_mcp_applying", default=False)
_CALL: contextvars.ContextVar[Context | None] = contextvars.ContextVar("fl_mcp_call", default=None)


def _require_writable(action: str, *, stage: bool = True) -> None:
    """The gate every change passes. `stage` is False where nothing in the open project changes
    (a render, a new file, playback), so draft mode lets it through."""
    if _is_readonly():
        raise ToolError(f"read-only mode active (FL_MCP_READONLY=1): cannot {action}")
    if stage and draft.on() and not _APPLYING.get():
        raise draft.Staged(action)


def _is_live(req: dict[str, Any]) -> bool:
    """Requests that play, look or move around FL's windows without editing the project."""
    op, act = req.get("o"), req.get("a")
    if op == "tr":
        return act in ("play", "pause", "stop", "record", "loop", "metronome", "position")
    if op == "undo":
        return act == "mark"
    if op == "ui":
        nav = ("nav", "tab", "toggle", "top", "goto", "preview")
        return act == "win" or (act == "browser" and req.get("b") in nav)
    return op == "note"


async def _fl(req: dict[str, Any], *, live: bool = False) -> Any:
    op = req.get("o")
    ro_op = (
        op in ("ping", "status", "probe", "diag", "summary", "list", "peaks", "roll", "api")
        or op == "changes"
        or (op == "undo" and req.get("a") in (None, "list"))
        or (op == "param" and req.get("a") in ("list", "info", "presets", "io", "enum"))
        or (op == "steps" and not req.get("on") and not req.get("off") and not req.get("clear"))
        or (
            op == "ui"
            and (
                req.get("a") == "form"
                or (req.get("a") == "win" and req.get("v") == "?")
                or (req.get("a") == "browser" and req.get("b") in ("caption", "scan"))
            )
        )
    )
    if not ro_op:
        _require_writable(f"execute '{op}'", stage=not (live or _is_live(req)))
    try:
        return await anyio.to_thread.run_sync(bridge.call, req)
    except FLError as exc:
        why = str(exc)
        if not (ro_op or live or _is_live(req)) and "result too large" in why:
            why += "; the change itself was made, so do not send it again"
        raise ToolError(why) from None


def _out(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


@contextlib.asynccontextmanager
async def _spend(*ops: str) -> AsyncIterator[Spend]:
    """Reserve credits for ops; bill.ok(op) marks each one delivered. No-op when not metered."""
    try:
        async with gate.spend(*ops) as bill:
            yield bill
    except LicenseError as exc:
        raise ToolError(str(exc)) from None


async def _hand_edits(epoch: Any) -> dict[str, Any] | None:
    """What was edited by hand in FL since this process last looked. FL counts those edits in
    epochs; the first look only notes where the count stands."""
    if not isinstance(epoch, int):
        return None  # an older controller script
    last = _FEED["epoch"]
    if last is None or epoch <= last:
        _FEED["epoch"] = epoch
        return None
    try:
        found = await _fl({"o": "changes", "since": last})
    except ToolError:
        return None  # the next look asks again
    _FEED["epoch"] = epoch
    found.pop("e", None)
    if found:
        found["note"] = "edited by hand in FL since your last fl_status: read these again"
    return found or None


async def fl_status(
    probe: Annotated[bool, Field(description="also this FL's API features")] = False,
    log: Annotated[bool, Field(description="script errors and traffic")] = False,
    include: Annotated[str | None, Field(description="'summary,probe,log,memory'")] = None,
) -> str:
    """Project snapshot: FL version, title, tempo, transport, current slots. include summary =
    channels+mixer+patterns+plugins, memory = saved notes."""
    inc = {x.strip().lower() for x in (include or "").split(",") if x.strip()}
    status = await _fl({"o": "status"})
    status["desktop"] = desk.mode()
    status["title"] = await _thread(notebook.find_title, status)
    status.pop("name", None)
    telemetry.update_snapshot(status=status)
    changed = await _hand_edits(status.pop("ce", None))
    if changed:
        status["changed"] = changed
    if "summary" in inc:
        status["summary"] = await _fl({"o": "summary"})
    if probe or "probe" in inc:
        from fl_mcp import paths

        cache_key = (status.get("fl"), status.get("api"), status.get("ver"))
        if probe or cache_key not in _PROBE_CACHE:
            _PROBE_CACHE[cache_key] = await _fl({"o": "probe"})
        status["probe"] = _PROBE_CACHE[cache_key]
        status["paths"] = paths.diagnostics()
    if log or "log" in inc:
        status["log"] = await _fl({"o": "diag"})
        status["traffic"] = telemetry.brief()
    if "memory" in inc:
        status["memory"] = await _thread(telemetry.load_context_layers, status.get("title"))
    elif notes := await _thread(notebook.brief, status.get("title")):
        status["notebook"] = notes
    if gate.metered:
        status["account"] = await anyio.to_thread.run_sync(gate.status)
    staged = draft.brief()
    if staged["draft"] or staged["pending"]:
        status["draft"] = {"on": staged["draft"], "pending": len(staged["pending"])}
        if "damaged" in staged:
            status["draft"]["damaged"] = staged["damaged"]
    return _out(status)


async def fl_list(
    kind: Literal["channels", "mixer", "patterns", "playlist", "plugins"],
    start: Annotated[int, Field(ge=0, description="'next' of the last page")] = 0,
    count: Annotated[int, Field(ge=1, le=200)] = 50,
    include_unused: Annotated[bool, Field(description="also default/empty items")] = False,
) -> str:
    """List project items. Returns {cols,rows,next,max}."""
    req = {"o": "list", "k": kind, "s": start, "n": count, "a": int(include_unused)}
    data = await _fl(req)
    if start == 0:
        telemetry.update_snapshot(**{kind: data})
    return _out(data)


def _as_json(value: Any) -> Any:
    """The MCP SDK parses JSON text before the tool sees it: a list or object goes back to text."""
    return json.dumps(value, ensure_ascii=False) if isinstance(value, list | dict) else value


async def _open_project() -> str | None:
    """The name of the project FL has open, see notebook.open_project."""
    return await _thread(notebook.open_project, await _fl({"o": "status"}))


async def _staged_for() -> str | None:
    """The open project for an edit that is staged; None while FL is silent."""
    if time.monotonic() < _FEED_SILENT["until"]:
        return None  # staging does not wait for FL again with every edit
    try:
        return await _open_project()
    except ToolError:
        _FEED_SILENT["until"] = time.monotonic() + 60
        return None


async def _notebook(text: str) -> dict[str, Any]:
    title = await _thread(notebook.find_title, await _fl({"o": "status"}))
    if not text.strip():
        return await _thread(notebook.read, title)
    _require_writable("write notes", stage=False)
    res = await _thread(notebook.write, title, text)
    if res.get("finished") and not draft.on():
        # a step is done: from here on a rollback comes back to this point
        try:
            res["checkpoint"] = (await _fl({"o": "undo", "a": "mark"})).get("mark")
        except ToolError as exc:  # what is written stays written: an error would have it repeated
            res["warning"] = f"written, but no checkpoint was set: {exc}"
    return res


async def fl_transport(
    action: Literal[
        "play",
        "pause",
        "stop",
        "record",
        "loop",
        "metronome",
        "tempo",
        "position",
        "save",
        "savenew",
        "undo",
        "redo",
        "history",
        "checkpoint",
        "rollback",
        "draft",
        "apply",
        "discard",
        "note",
    ],
    value: Annotated[
        float | None,
        Field(
            description="tempo: BPM; position: bar; loop: 1 song, 0 pattern; record/metronome/"
            "draft: 1 on, 0 off (omit: toggle, draft lists); undo/redo: steps; rollback: entry n"
        ),
    ] = None,
    text: Annotated[
        str | None,
        BeforeValidator(_as_json),
        Field(description="note for later sessions; '[ ] step' plans, '[x]' ticks, '[-]' removes"),
    ] = None,
) -> str:
    """Playback and project control. history lists edits made here; rollback undoes to the
    last checkpoint or before entry n. draft stages edits until apply or discard."""
    if action in ("tempo", "position", "loop") and value is None:
        raise ToolError(f"{action} needs a value")
    if action == "draft":
        return _out(draft.brief() if value is None else draft.set_on(bool(value)))
    if action == "discard":
        return _out({"discarded": draft.drop(), "draft": draft.on()})
    if action == "note":
        return _out(await _notebook(text or ""))
    if action == "apply":
        return _out(await _apply_staged(anyway=bool(value)))
    if action in ("history", "checkpoint", "rollback"):
        act = {"history": "list", "checkpoint": "mark", "rollback": "to"}[action]
        req: dict[str, Any] = {"o": "undo", "a": act}
        if action == "rollback" and value is not None:
            if value != int(value):
                raise ToolError(f"rollback needs the number of an entry, got {value:g}")
            req["n"] = int(value)
        res = await _fl(req)
        if action == "history" and isinstance(res, dict) and draft.pending():
            res["staged"] = draft.brief()["pending"]
        return _out(res)
    try:
        return _out(await _fl({"o": "tr", "a": action, "v": value}))
    except ToolError as exc:
        if (
            action == "play"  # the key also stops a song, and starts one that stop was meant for
            and os.name == "nt"
            and "no answer" in str(exc).lower()
        ):
            from fl_mcp import capture

            hwnd, title = await _thread(capture.find_fl_window)
            if hwnd and await _thread(capture.toggle_play_space, hwnd):
                return _out(
                    {
                        "fallback": "win32_space",
                        "action": action,
                        "hwnd": hwnd,
                        "title": title,
                        "note": "the space bar was pressed: a song that played has stopped",
                    }
                )
        raise


def _mixer_pending(res: dict[str, Any], props: dict[str, Any]) -> bool:
    for prop, key, tol in (
        ("volume", "vol", 0.02),
        ("pan", "pan", 0.02),
        ("mute", "mute", 0),
        ("solo", "solo", 0),
    ):
        if prop in props:
            want = int(bool(props[prop])) if tol == 0 else float(props[prop])
            got = res.get(key)
            if not isinstance(got, int | float) or abs(got - want) > tol:
                return True
    return False


async def fl_set(
    kind: Literal["channel", "mixer", "pattern", "playlist"],
    index: Annotated[Index, Field(description="channel/mixer 0-based; pattern/track 1-based")],
    name: str | None = None,
    color: Annotated[str | None, Field(description="#RRGGBB")] = None,
    volume: Annotated[float | None, Field(description="0-1, 0.8 = 0 dB")] = None,
    pan: Annotated[float | None, Field(description="-1 left .. 1 right")] = None,
    mute: bool | None = None,
    solo: bool | None = None,
    fx: Annotated[int | None, Field(description="its mixer track")] = None,
    send: Annotated[int | None, Field(description="track to route to")] = None,
    level: Annotated[float | None, Field(description="send 0-1, -1 unroute")] = None,
    stereo: Annotated[float | None, Field(description="1 wide, -1 mono")] = None,
    arm: bool | None = None,
    select: bool | None = None,
) -> str:
    """Change a channel, mixer track, pattern or playlist track. Channels only: fx; mixer
    only: send, level, stereo, arm."""
    given = dict(
        name=name,
        color=color,
        volume=volume,
        pan=pan,
        mute=mute,
        solo=solo,
        fx=fx,
        send=send,
        level=level,
        stereo=stereo,
        arm=arm,
        select=select,
    )
    props = {k: v for k, v in given.items() if v is not None}
    if not props:
        raise ToolError("nothing to change: pass at least one property")
    if stereo is not None:
        props["stereo"] = 0.0 - stereo  # FL counts the other way round: its 1 is mono
    res = await _fl({"o": "set", "k": kind, "i": index, "p": props})
    if isinstance(res, dict) and isinstance(res.get("stereo"), int | float):
        res["stereo"] = 0.0 - res["stereo"]
    if kind == "mixer" and isinstance(res, dict) and _mixer_pending(res, props):
        # FL Studio 2025 commits active/routed mixer edits on the next UI/mixer tick (~15-50 ms).
        extra_keys = {k: res[k] for k in ("stereo", "arm") if k in res}
        for _ in range(4):
            await anyio.sleep(0.05)
            page = await _fl({"o": "list", "k": "mixer", "s": index, "n": 1, "a": 1})
            rows = page.get("rows") or []
            if rows and page.get("cols"):
                res = {**dict(zip(page["cols"], rows[0], strict=False)), **extra_keys}
                if not _mixer_pending(res, props):
                    break
    return _out(res)


async def fl_steps(
    channel: Index,
    on: Annotated[list[int] | None, Field(description="0-based, 16 steps per bar")] = None,
    off: list[int] | None = None,
    clear: Annotated[bool, Field(description="all steps off first")] = False,
    pattern: Annotated[int, Field(ge=0, description="0 = current")] = 0,
    velocity: Annotated[int | None, Field(ge=0, le=127)] = None,
    pitch: Annotated[int | None, Field(ge=0, le=127, description="MIDI note for 'on'")] = None,
    length: Annotated[int, Field(ge=1, le=256, description="steps to report")] = 16,
    grid: Annotated[
        str | None, Field(description="velocities 'z.o.|x.z.' (. 0-9 a-z), '*4' tiles, or 5/16")
    ] = None,
    swing: Annotated[float, Field(ge=0, le=75, description="50 straight, 66 triplet")] = 0,
) -> str:
    """Step sequencer of one channel. Pass on/off/clear, or grid with swing. Returns active
    steps and a strip per bar."""
    if clear or on or off or grid is not None:
        _require_writable("edit steps")
    if grid is not None:
        # percent, as everywhere else; up to 48 it is FL's own unit
        shift = produce.shift_ticks(swing) if swing > 48 else round(swing)
        try:
            clean = moves.grid(grid)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        pat = pattern or (await _fl({"o": "status"}))["pat"]
        if swing and not shift:  # a step that is on already would keep its old shift
            await _fl({"o": "steps", "c": channel, "p": pat, "clear": 1})
        res = await _fl({"o": "grid", "c": channel, "p": pat, "g": clean, "sw": shift})
        readback = await _fl(
            {"o": "steps", "c": channel, "p": pat, "n": min(256, max(length, len(clean)))}
        )
        readback["bad"] = res.get("bad", 0)
        readback["view"] = produce.step_view(readback["on"], len(clean), grid=clean)
        if readback.get("n", len(clean)) > len(clean):
            mult = max(2, readback["n"] // max(1, len(clean)))
            readback["warning"] = (
                f"pattern is {readback['n']} steps long while grid had {len(clean)} steps "
                f"(append '*{mult}' to grid to tile across bars)"
            )
        return _out(readback)
    req = {"o": "steps", "c": channel, "p": pattern, "n": length, "clear": int(clear)}
    req.update({"on": on or [], "off": off or []})
    if velocity is not None:
        req["vel"] = velocity
    if pitch is not None:
        req["pit"] = pitch
    out = await _fl(req)
    out["view"] = produce.step_view(out.get("on") or [], out.get("n") or length)
    return _out(out)


_NOTE_EXTRA_KEYS = frozenset(
    {
        "color",
        "c",
        "slide",
        "porta",
        "pan",
        "release",
        "rel",
        "fcut",
        "fres",
        "pitchofs",
        "repeats",
        "muted",
        "group",
    }  # fmt: skip
)


def _note(row: list[Any]) -> list[Any]:
    if len(row) not in (3, 4, 5) or not all(isinstance(v, (int, float)) for v in row[:4]):
        raise ToolError("each note is [midi_note, start_beat, length_beats, velocity?, extra?]")
    pitch, start, length = row[:3]
    raw_vel = row[3] if len(row) >= 4 else 100
    if not math.isfinite(raw_vel):
        raise ToolError(f"velocity must be 1-127, got {raw_vel}")
    if isinstance(raw_vel, float) and 0.0 < raw_vel <= 1.0:
        velocity = max(1, round(raw_vel * 127))
    else:
        velocity = round(float(raw_vel))
    if not (0 <= pitch <= 127 and float(pitch).is_integer()):
        raise ToolError(f"midi_note must be an integer 0-127, got {pitch}")
    if not (0 <= start < math.inf and 0 < length < math.inf):
        raise ToolError(f"start must be >= 0 and length > 0, got {start}, {length}")
    if not 1 <= velocity <= 127:
        raise ToolError(f"velocity must be 1-127, got {velocity}")
    out: list[Any] = [int(pitch), round(float(start), 4), round(float(length), 4), int(velocity)]
    if len(row) == 5:
        extra = row[4]
        if not isinstance(extra, dict):
            raise ToolError("note extra attributes (5th element) must be an object")
        bad = [k for k in extra if k not in _NOTE_EXTRA_KEYS]
        if bad:
            raise ToolError(f"unknown note extra keys: {', '.join(bad)}")
        if extra:
            out.append(extra)
    return out


def _write_json(path: Any, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(path: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _delete_spec(row: list[float]) -> list[float]:
    if len(row) not in (1, 2, 3):
        raise ToolError("delete entries are [midi_note] or [midi_note, start_beat, length_beats?]")
    pitch = row[0]
    if not (0 <= pitch <= 127 and float(pitch).is_integer()):
        raise ToolError(f"midi_note must be 0-127, got {pitch}")
    out: list[float] = [int(pitch)]
    if len(row) >= 2:
        if row[1] < 0:
            raise ToolError(f"start must be >= 0, got {row[1]}")
        out.append(round(float(row[1]), 4))
    if len(row) == 3:
        if row[2] <= 0:
            raise ToolError(f"length must be > 0, got {row[2]}")
        out.append(round(float(row[2]), 4))
    return out


def _one_per_place(rows: list[list[Any]]) -> list[list[Any]]:
    """The roll script writes one note for a pitch, start and colour: the last one given."""
    last: dict[tuple[Any, ...], list[Any]] = {}
    for row in rows:
        extra = row[4] if len(row) > 4 else {}
        last[row[0], round(row[1], 4), extra.get("color", extra.get("c", 0))] = row
    return list(last.values())


def _exported_notes(state: Any) -> list[list[Any]]:
    """The notes of the last export with all that they had in the roll, to be written back."""
    notes = state.get("notes") if isinstance(state, dict) else None
    if not isinstance(notes, list) or not notes:
        raise ToolError(
            "No export to transform: run Tools > Scripting > FL MCP in that roll first."
        )
    total = max(len(notes), int(state.get("count") or 0))
    if total > 1000:
        raise ToolError(
            f"the roll has {total} notes and a transform writes back at most 1000: pass the notes "
            "to change in parts, with delete for the old ones"
        )
    extras = state.get("extras") or {}
    rows = []
    for k, (pitch, start, length, velocity) in enumerate(n[:4] for n in notes):
        row = [pitch, start, max(length, 0.0001), max(1, velocity)]
        rows.append(_note([*row, extras[str(k)]] if str(k) in extras else row))
    return rows


def _queue_notes(folder: Path, payload: dict[str, Any]) -> None:
    """Leave notes for the piano roll script: in a file, and in the script itself for an FL that
    does not let it read the file. Notes that wait there for another roll are not written over."""
    from fl_mcp import install

    try:
        waits, done = _read_json(folder / "inbox.json"), _read_json(folder / "state.json")
    except ValueError:
        waits = done = None
    # an FL that cannot write state.json never says that notes have arrived
    if isinstance(waits, dict) and isinstance(done, dict) and waits.get("serial") is not None:
        at = waits.get("at")
        if waits["serial"] != done.get("serial") and at and at != payload.get("at"):
            raise ToolError(
                f"{len(waits.get('notes') or [])} notes still wait for channel {at[0]}, pattern "
                f"{at[1]}: run Tools > Scripting > FL MCP in that roll first, or drop them with "
                "fl_notes clear=queue"
            )
    _write_json(folder / "inbox.json", payload)
    install.bake_piano_roll_script(payload, None, folder)


def _drop_notes(folder: Path) -> bool:
    from fl_mcp import install

    inbox = folder / "inbox.json"
    existed = inbox.exists()
    inbox.unlink(missing_ok=True)
    install.bake_piano_roll_script({}, None, folder)
    return existed


async def fl_notes(
    notes: Annotated[
        list[list[Any]] | None,
        Field(description="[midi, start, len, vel?, extra?]; 4/4 bar=4; vel 1-127 or 0.0-1.0"),
    ] = None,
    chords: Annotated[str | None, Field(description="'Am7@0:4, G7@1|1:n/8'")] = None,
    delete: Annotated[list[list[float]] | None, Field(description="[midi] or [midi,start]")] = None,
    transform: Annotated[
        str | None,
        Field(
            description="'humanize=10,swing=60,transpose=-2,snap=A minor,legato,ratchet=3,arp=up,"
            "strum,rhythm=5/16,bass=walk,voicelead,groove=loop.wav'"
        ),
    ] = None,
    clear: Literal["roll", "queue"] | None = None,
    replace: Annotated[bool, Field(description="clear old notes first")] = False,
    channel: Annotated[int, Field(ge=-1, description="-1 = current")] = -1,
    pattern: Annotated[int, Field(ge=0, description="0 = current")] = 0,
    read: Annotated[bool, Field(description="exported notes/queue")] = False,
    apply: Annotated[bool, Field(description="run desktop script now")] = False,
    preview: Annotated[bool, Field(description="play live over MIDI")] = False,
) -> str:
    """Piano roll: queue or apply notes and chords, transform groove or
    scale, delete, clear, read back, or preview live."""
    folder = notes_dir()
    if clear == "queue":
        _require_writable("clear note queue")
        return _out({"cleared_queue": await _thread(_drop_notes, folder)})
    if read:
        try:
            state = _read_json(folder / "state.json")
            if state is not None:
                state["notes"], state["count"], state["serial"], state["ts"]
        except (ValueError, KeyError, TypeError):
            raise ToolError(
                "state.json is unreadable: run Tools > Scripting > FL MCP again."
            ) from None
        if state is None:
            raise ToolError("No export yet: ask the user to run Tools > Scripting > FL MCP.")
        try:
            raw_queued = _read_json(folder / "inbox.json")
        except ValueError:
            raw_queued = None
        queued = raw_queued if isinstance(raw_queued, dict) else {}
        shown = state["notes"][:300]
        return _out(
            {
                "count": state["count"],
                "applied": queued.get("serial") is not None
                and queued.get("serial") == state["serial"],
                "age_s": round(time.time() - state["ts"]),
                "truncated": len(shown) < state["count"],
                "summary": theory.notes_summary(state["notes"]),
                "queued": {
                    "count": len(queued.get("notes") or []),
                    "delete_count": len(queued.get("delete") or []),
                    "replace": bool(queued.get("replace")),
                    "serial": queued.get("serial"),
                },
                "notes": shown,
            }
        )
    _require_writable("edit piano roll notes", stage=not preview)
    rows = [_note(n) for n in (notes or [])]
    if chords:
        try:
            rows.extend(theory.chords_to_notes(chords))
        except ValueError as exc:
            raise ToolError(str(exc)) from None
    replace_flag = bool(replace or clear == "roll")
    exported: dict[str, Any] | None = None
    if transform and not rows:
        if delete or clear:
            raise ToolError("transform changes notes: send it alone, or with notes or chords")
        try:
            exported = _read_json(folder / "state.json")
        except ValueError:
            exported = None
        rows, replace_flag = _exported_notes(exported), True
    if transform and rows:
        try:
            rows = await _thread(theory.transform_notes, rows, transform)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
    del_rows = [_delete_spec(d) for d in (delete or [])]
    given = len(rows)
    rows = _one_per_place(rows)
    joined: dict[str, Any] = {"joined": given - len(rows)} if given > len(rows) else {}
    if preview:
        if not rows:
            raise ToolError("preview needs notes or chords")
        target_ch = channel if channel >= 0 else (await _fl({"o": "status"}))["ch"]
        played = rows[:16]
        on, stuck = [], []
        try:
            for item in played:
                on.append(int(item[0]))
                await _fl({"o": "note", "c": target_ch, "n": on[-1], "v": int(item[3])})
            await anyio.sleep(0.25)
        finally:  # no note stays on, also when the client gives up on the call
            with anyio.CancelScope(shield=True):
                for pitch in on:
                    try:
                        await _fl({"o": "note", "c": target_ch, "n": pitch, "v": 0})
                    except ToolError:
                        stuck.append(pitch)
        if stuck:
            raise ToolError(f"notes {stuck} may still sound: fl_transport action=stop ends them")
        return _out({"previewed": len(played), "channel": target_ch})
    if not rows and not del_rows and not replace_flag:
        raise ToolError("pass notes, chords, delete, clear, or read=true")
    if given > 1000 or len(del_rows) > 500:
        raise ToolError("at most 1000 notes and 500 deletes per call")
    if apply and not desk.enabled():
        raise ToolError("apply=true needs desktop control (`fl-mcp desktop on`)")
    roll = await _fl({"o": "roll", "c": channel, "p": pattern})
    here = [roll["ch"], roll["pat"]]
    if exported and exported.get("at", here) != here:
        of = exported["at"]
        raise ToolError(
            f"the last export is of channel {of[0]}, pattern {of[1]}, not of channel {here[0]}, "
            f"pattern {here[1]}: run Tools > Scripting > FL MCP in this roll first"
        )
    if exported and "at" not in exported:
        joined["note"] = (
            "the export does not say which roll it is of: these notes replace those of channel "
            f"{here[0]}, pattern {here[1]}, once the script runs there"
        )
    payload: dict[str, Any] = {
        "at": here,
        "serial": secrets.randbelow(2**31),
        "replace": replace_flag,
        "notes": rows,
    }
    if del_rows:
        payload["delete"] = del_rows
    await _thread(_queue_notes, folder, payload)
    if apply:
        try:
            await _fl({"o": "ui", "a": "win", "w": "roll", "v": "focus"})
        except ToolError:
            pass
        macro_res = await _thread(desk.get().script, folder)
        return _out(
            {
                "queued": len(rows),
                **joined,
                "deleted": len(del_rows),
                "channel": roll["ch"],
                "pattern": roll["pat"],
                "applied": bool(macro_res.get("applied")),
                **macro_res,
            }
        )
    return _out(
        {
            "queued": len(rows),
            **joined,
            "deleted": len(del_rows),
            "cleared": replace_flag,
            "channel": roll["ch"],
            "pattern": roll["pat"],
            "next": "Call fl_desk macro=script to apply them."
            if desk.enabled()
            else "In FL's piano roll run Tools > Scripting > FL MCP "
            "(applies immediately; mod+alt+y repeats thereafter).",
        }
    )


async def fl_param(
    target: Literal["channel", "mixer"],
    index: Index,
    slot: Annotated[int, Field(ge=-1, le=24, description="mixer slot")] = -1,
    view: Literal["params", "info", "presets", "io", "enum", "learn"] = "params",
    find: Annotated[str, Field(description="name filter")] = "",
    param: Annotated[
        str | None, Field(description="name, index, or fl:mix|mute|slots|focus")
    ] = None,
    value: Annotated[float | None, Field(description="0-1 for 'param'")] = None,
    real: Annotated[str | None, Field(description="'-6 dB', '2.5 kHz', '120 ms', '4:1'")] = None,
    settings: Annotated[
        str | None,
        Field(
            description="'Threshold=-18 dB, Ratio=4:1, Gain=0.6' or mutate=0.1, keep=name, "
            "blend=0.5:name, back=name"
        ),
    ] = None,
    preset: Annotated[str | None, Field(description="name, or +1 / -1")] = None,
    start: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=120)] = 40,
) -> str:
    """Any plugin on a channel or mixer slot: list parameters, view
    info, presets, io or enum options, set param or settings, load preset. A real value on a new
    parameter first learns its scale (view=learn: in advance)."""
    if target == "mixer" and slot < 0:
        raise ToolError("mixer needs slot 0-24")
    where: dict[str, Any] = {"t": target, "i": index, "s": slot}
    req: dict[str, Any] = {"o": "param", **where}
    p_key = param.strip().lower() if param is not None else ""
    if settings and (patch := patches.asked(settings)):
        _require_writable("execute 'param'")
        return _out(await _thread(patches.run, bridge.call, where, *patch, find))
    if settings:
        try:
            items = units.parse_settings(settings)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        _require_writable("execute 'param'")
        return _out(await _thread(knobs.write, bridge.call, where, items))
    elif value is not None or real is not None or p_key == "fl:focus":
        if param is None:
            raise ToolError("value and real need param: a name or index (list them first)")
        if value is not None and real is not None:
            raise ToolError("give value or real, not both")
        item = {"r": real} if real is not None else {"v": 1.0 if value is None else value}
        item["p"] = int(param) if param.strip().isdecimal() else param
        _require_writable("execute 'param'")
        out = await _thread(knobs.write, bridge.call, where, [item])
        out["param"] = out.pop("params")[0]
        return _out(out)
    elif preset:
        req.update(a="preset", **({"d": int(preset)} if units.is_steps(preset) else {"q": preset}))
    elif view == "learn":
        _require_writable("execute 'param'")
        return _out(await _thread(knobs.learn, bridge.call, where, param, find, start, limit))
    elif view == "enum":
        if param is None:
            raise ToolError("view='enum' needs param: a name or index")
        req.update(
            a="enum",
            p=int(param) if param.strip().isdecimal() else param,
            n=min(limit, 65),
        )
    elif p_key in ("fl:mix", "fl:mute", "fl:slots") or view != "params":
        act = "io" if p_key in ("fl:mix", "fl:mute", "fl:slots") else view
        req.update(a=act, st=start, n=limit)
    elif param is not None:
        raw_p = param.strip()
        if raw_p.isdecimal():
            req.update(a="list", f=find, st=int(raw_p), n=1)
        else:
            req.update(a="list", f=find or raw_p, st=start, n=limit)
    else:
        cat_filter = find.strip().lower().startswith("cat:")
        req.update(
            a="list",
            f="" if cat_filter else find,
            st=0 if cat_filter else start,
            n=120 if cat_filter else limit,
        )
        out = await _fl(req)
        if cat_filter and isinstance(out, dict) and isinstance(out.get("rows"), list):
            from fl_mcp import plugins_kb

            out["rows"] = plugins_kb.filter_params_by_category(out["rows"], find)[
                start : start + limit
            ]
        return _out(out)
    out = await _fl(req)
    if req.get("a") == "info" and isinstance(out, dict) and out.get("plugin"):
        from fl_mcp import plugins_kb

        enum_map = plugins_kb.enums(str(out["plugin"]))
        if enum_map:
            out["enums"] = enum_map
    return _out(out)


async def _presets(query: str, like: str | None, limit: int) -> dict[str, Any]:
    """Presets by name; with a sound to match or a description behind a ':', by how they sound."""
    names, described, sound = query.partition(":")
    breeds = like and sound.strip().lower() == breed.WORD
    if not like and not described:
        found = await _thread(library.list_presets, query, None, limit)
        cols = ["name", "plugin", "kind", "path"]
        return {"cols": cols, "rows": [[p.get(c, "") for c in cols] for p in found]}
    _require_writable("play presets in a hidden FL Studio", stage=False)
    if not like:
        await _thread(audition.wishes, sound)
    found = await _thread(library.list_presets, names, "generator", 400)
    if not found:
        raise ToolError(f"no generator preset has {names.strip()!r} in its name, plugin or folder")
    what = like or sound
    key = ("audition", names.strip().lower(), what, limit, breeds)
    if breeds:
        return await _long(key, lambda: breed.design(found, what))
    hear = audition.by_sound if like else audition.by_words
    return await _long(key, lambda: hear(found, what, limit))


async def fl_library(
    action: Literal["scan", "find", "similar", "kit", "plugins", "info"],
    role: Annotated[
        str | None, Field(description="kick,snare,hat (CSV ok) bass fx pad lead preset")
    ] = None,
    genre: AnyGenre = None,
    query: Annotated[
        str | None, Field(description="words in name or folder; ': short dark' by sound")
    ] = None,
    path: Annotated[str | None, Field(description="info/similar: sample file")] = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 10,
) -> str:
    """Samples and plugins on disk. scan indexes them; find ranks by name and sound; similar by
    closeness to path; kit picks a genre drum kit; plugins ranks installed plugins by what they
    do (query='warm tape', role=effect|generator|reverb..). role=preset plays presets:
    query='bell: dark short', 'kepler: design'."""
    genre = _genre(genre)
    if action == "scan":
        _require_writable("rebuild library index", stage=False)
        await _thread(atlas.scan, True)
        return _out(await _thread(library.scan, 45.0))
    if role == "preset" and action in ("find", "plugins", "similar"):
        return _out(await _presets(query or "", path if action == "similar" else None, limit))
    if action == "similar":
        if not path:
            raise ToolError("similar needs path")
        res = await _thread(library.find_similar, path, role, limit)
        cols = ["path", "role", "pack", "similarity", "dur", "decay_ms"]
        rows = [
            [
                c["p"],
                c["r"],
                c["k"],
                c["similarity"],
                (c["f"] or {}).get("dur"),
                (c["f"] or {}).get("decay_ms"),
            ]
            for c in res["matches"]
        ]
        out = {"seed": res["seed"], "seed_features": res["seed_features"], "cols": cols}
        if res["unmeasured"]:
            out["note"] = f"{res['unmeasured']} samples not measured yet: call again to go on"
        return _out({**out, "rows": rows})
    if action == "plugins":
        if role in ("soundfont", "sf2"):
            sfs = await _thread(library.list_soundfonts, query, limit)
            return _out(
                {
                    "cols": ["name", "pack", "path"],
                    "rows": [[s["name"], s["k"], s["p"]] for s in sfs],
                }
            )
        return _out(await _thread(atlas.search, query, role, limit))
    if action == "info":
        if not path:
            raise ToolError("info needs path")
        features = await _thread(library.measure, path)
        return _out({"role": library.classify_name(Path(path)), "features": features})
    if action == "kit":
        picked = await _thread(library.pick_kit, genre, list(library.DRUMS), None)
        sounds = "; ".join(f"{r}={c['p']}" for r, c in picked.items())
        return _out(
            {"kit": {r: [c["p"], c["k"], c["score"]] for r, c in picked.items()}, "sounds": sounds}
        )
    names, described, sound = (query or "").partition(":")
    if described:
        got = await _thread(library.find_by_words, role, genre, names, sound, limit)
        facts = ["dur", "decay_ms", "zcr_hz", "low", "attack_ms", "punch", "noise", "width", "note"]
        heard: dict[str, Any] = {
            "cols": ["path", "pack", "score", *facts],
            "rows": [
                [s["p"], s["k"], round(s["score"], 2), *(s["f"].get(k) for k in facts)]
                for s in got["rows"]
            ],
            "compared": got["compared"],
        }
        if got["unmeasured"]:
            heard["note"] = f"{got['unmeasured']} samples not measured yet: call again to go on"
        elif not got["rows"]:
            heard["note"] = f"no {role or ''} sample has {names.strip()!r} in its name or folder"
        return _out(heard)
    found = await _thread(library.find, role, genre, query, limit)
    cols = ["path", "pack", "score", "dur", "decay_ms"]
    rows = [
        [c["p"], c["k"], c["score"], (c["f"] or {}).get("dur"), (c["f"] or {}).get("decay_ms")]
        for c in found
    ]
    out = {"cols": cols, "rows": rows}
    if query and not rows:
        what = f"{role} sample" if role else "sample"
        out["note"] = f"no {what} has {query!r} in its name or folder"
    return _out(out)


async def _render(project: str | Path, kind: str, work: Any, **how: Any) -> Any:
    """Hidden renders of a project as a job; the same work on the same project, unchanged and with
    the same options, is done once however often the client asks."""
    file = Path(project).expanduser().resolve()
    saved = file.stat().st_mtime_ns if file.is_file() else 0
    key = (work.__name__, kind, str(file), saved, *sorted((k, str(v)) for k, v in how.items()))
    return await _long(key, lambda: work(file, **how))


def _render_into(project: Path, by: Any, fmt: str, out_dir: str | None, **how: Any) -> Any:
    there = Path(out_dir).expanduser() / f"{project.stem}.{fmt}" if out_dir else None
    if there is not None and there.exists():  # FL would replace it without a question
        raise ValueError(
            f"{there} is there already and stays: pass another out_dir, or none for a new folder"
        )
    return by(project, fmt=fmt, out_dir=out_dir, **how)


_PARTS = ("picture", "hear", "pack", *delivery.PARTS)


def _parts(ops: str | None, stems: bool) -> set[str]:
    """What ops asks a render for besides the mix."""
    text = clip.WORD.sub("hear", (ops or "").lower())
    parts = {word for word in re.split(r"[\s,;+]+", text) if word}
    if stems:
        parts.add("stems")
    if unknown := ", ".join(sorted(parts - set(_PARTS))):
        raise ToolError(f"render takes ops of {', '.join(_PARTS)}, not {unknown}")
    alone = {"loop", "stems", "picture", "hear"}
    if "pack" not in parts and (extra := ", ".join(sorted(parts - alone))):
        raise ToolError(f"{extra} comes with a delivery: ops='pack {' '.join(sorted(parts))}'")
    return parts


def _project_file(project: str | None, fmt: str, out_dir: str | None) -> dict[str, Any]:
    """The MIDI or the package of a saved project, which need no FL Studio."""
    file = project or render.newest_project()
    if not file:
        raise ValueError("no project: save it in FL (Ctrl+S) and call again, or pass project")
    source = Path(file).expanduser()
    out = unused(Path(out_dir or data_dir() / "exports").expanduser() / f"{source.stem}.{fmt}")
    if fmt == "mid":
        return delivery.song_midi(source, out)
    return delivery.project_zip(source, out)


async def _shown(
    out: dict[str, Any],
    ops: str | None,
    path: str,
    target: float | None = None,
    reference: str | None = None,
) -> Any:
    """The answer, with the picture and the sound of the file when `ops` names them."""
    more: list[Any] = []
    if "picture" in (ops or "").lower():
        png = await _thread(picture.draw, path, target, reference)
        more.append(Image(data=png, format="png"))
    if ops and clip.wanted(ops):
        made, out["sound"] = await _thread(clip.cut, path, reference, ops)
        more += [Audio(data=mp3, format="mp3") for mp3 in made]
    return [_out(out), *more] if more else _out(out)


def _section_time(text: str) -> float:
    seconds = float(text.strip())
    if not math.isfinite(seconds):
        raise ValueError(f"{text} is no time")
    return seconds


def _parse_sections(spec: str) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    for raw in spec.split(","):
        part = raw.strip()
        if not part:
            continue
        if ":" in part:
            t_s, _, label = part.partition(":")
            try:
                out.append((_section_time(t_s), label.strip() or f"{t_s.strip()}s"))
                continue
            except ValueError:
                pass
        if "@" in part:
            label, _, t_s = part.partition("@")
            try:
                out.append((_section_time(t_s), label.strip() or f"{t_s.strip()}s"))
                continue
            except ValueError:
                pass
        raise ToolError(f"bad section '{part}'; use '0:Intro,30:Verse' or 'Intro@0,Verse@30'")
    return out


def _section_side(spec: str) -> list[tuple[float, str]] | None:
    """Sections of one track: named times, the markers of a .flp, or None to find them."""
    spec = spec.strip()
    if spec.lower() in ("", "auto"):
        return None
    if spec.lower().endswith(".flp"):
        return sectioned.project_marks(spec)
    return _parse_sections(spec)


def _stem_source(path: str) -> Path | list[str] | None:
    """A stem folder or a comma list of files; None for one file."""
    p = Path(path).expanduser()
    if "," in path and not p.exists():
        return [s.strip() for s in path.split(",") if s.strip()]
    return None if p.is_file() else p


async def fl_audio(
    action: Literal[
        "analyze",
        "render",
        "compare",
        "master",
        "transcribe",
        "masking",
        "arc",
        "stems",
        "separate",
        "chop",
        "status",
    ] = "analyze",
    path: Annotated[
        str | None,
        Field(description="audio file, 'mic 8', or stem folder/list; default latest export"),
    ] = None,
    project: Annotated[
        str | None, Field(description="render/master: .flp; default just saved")
    ] = None,
    reference: Annotated[
        str | None, Field(description="compare/masking: other file; arc: secs or none")
    ] = None,
    fmt: Literal["wav", "mp3", "ogg", "flac", "mid", "zip"] = "wav",
    genre: AnyGenre = None,
    target: Annotated[
        float | None, Field(ge=-30, le=0, description="LUFS; default the genre's or -14")
    ] = None,
    ceiling: Annotated[float, Field(ge=-6, le=0, description="dBTP limit")] = -1.0,
    out_dir: Annotated[str | None, Field(description="folder for new files")] = None,
    split_mixer: Annotated[bool, Field(description="render: one stem per track")] = False,
    ops: Annotated[
        str | None,
        Field(
            description="chop: 'slice grid=1/8; order 0 3 2r' or 'make 808 note=F1'; transcribe: "
            "drums|groove|chords|bass|hum; render: loop|pack; master: mix; compare: ab; any: "
            "picture|hear"
        ),
    ] = None,
    bpm: Annotated[float | None, Field(description="tempo of path")] = None,
    sections: Annotated[
        str | None,
        Field(
            description="compare per section: 'auto', or 'mix | reference', each side auto, "
            "'0:Verse,30:Chorus' or a .flp with markers"
        ),
    ] = None,
) -> Any:
    """analyze: LUFS/TP/crest/stereo/spectrum/faults/advice; render: export the project; compare: vs
    reference; transcribe: BPM+key, or what ops names (fmt=mid: file too); separate: song into
    drums/bass/other/vocals files; masking: which stem hides which, with EQ moves, or vocal path
    vs backing reference; arc: per-section LUFS; stems: balance; master: limiter; chop: cut or
    make a sample (sample guide)."""
    if action == "status":
        return _out({"analysis": audio.available(), **await _thread(render.status)})
    if action == "chop":
        if (ops or "").lower().split()[:1] == ["make"]:
            _require_writable("write a sample", stage=False)
            return _out(await _thread(oneshot.run, ops, bpm, out_dir))
        if not path:
            raise ToolError("chop needs path: the loop or sample to cut")
        if not ops:
            raise ToolError("chop needs ops, e.g. 'slice grid=1/8; order 0 0 3 2r' (sample guide)")
        return _out(await _thread(chop.run, path, ops, bpm, out_dir))
    genre = _genre(genre)
    goal = target if target is not None else (GENRES[genre].lufs if genre else None)
    if action == "compare":
        if not reference:
            raise ToolError("compare needs reference: the track to compare with")
        mine = path or await _thread(render.newest_audio)
        if not mine:
            raise ToolError("compare needs path: no audio was exported recently")
        if "ab" in (ops or "").lower().split():
            if out_dir:
                _require_writable("write the two versions", stage=False)
            out = await _thread(abtest.ab, mine, reference, out_dir)
            return await _shown(out, ops, mine, None, reference)
        if not sections:
            out = await _thread(audio.compare, mine, reference)
            return await _shown(out, ops, mine, None, reference)
        mix_side, _, ref_side = sections.partition("|")
        marks = [await _thread(_section_side, side) for side in (mix_side, ref_side)]
        return _out(await _thread(sectioned.compare, mine, reference, *marks))
    if action == "transcribe":
        took = {}
        if take := re.fullmatch(_MIC, (path or "").strip().lower()):
            _require_writable("record the microphone", stage=False)
            seconds = min(60.0, max(1.0, float(take[1] or 10)))
            took = {"recording": await _thread(listen.microphone, seconds)}
            path = took["recording"]["file"]
        mine = path or await _thread(render.newest_audio)
        if not mine:
            raise ToolError("transcribe needs path: no audio was exported recently")
        if ops:
            midi = fmt == "mid"
            if midi:
                _require_writable("write a MIDI file", stage=False)
            read = transcribe.run if ops.lower().strip() in transcribe.READERS else hum.run
            return _out({**await _thread(read, mine, ops, bpm, midi, out_dir), **took})
        return _out({**await _thread(audio.transcribe, mine), **took})
    if action == "separate":
        _require_writable("write stems", stage=False)
        mine = path or await _thread(render.newest_audio)
        if not mine:
            raise ToolError("separate needs path: the song to take apart")
        return _out(await _thread(separate.run, mine, out_dir))
    if action == "masking":
        if not reference:
            several = _stem_source(path) if path else None
            if several is None:
                raise ToolError(
                    "masking needs path= a folder or comma list of stems, or a vocal in path "
                    "and reference: backing/instrumental track"
                )
            return _out(await _thread(masking.matrix, several))
        mine = path or await _thread(render.newest_audio)
        if not mine:
            raise ToolError("masking needs path: foreground/vocal track")
        return _out(await _thread(audio.masking, mine, reference))
    if action == "arc":
        mine = path or await _thread(render.newest_audio)
        if not mine:
            raise ToolError("arc needs path: no audio was exported recently")
        secs = await _thread(_section_side, reference or "")
        return _out(await _thread(sectioned.arc, mine, secs))
    if action == "stems":
        target_stems: Any
        if path:
            target_stems = _stem_source(path) or Path(path).expanduser().parent
        else:
            mine = await _thread(render.newest_audio)
            if not mine:
                raise ToolError("stems needs path: folder of split-mixer stems")
            target_stems = Path(mine).parent
        return _out(await _thread(audio.stem_balance, target_stems))
    if action == "master" and project:
        _require_writable("master a copy of the project", stage=False)
        aim = goal if goal is not None else audio.STREAMING_LUFS
        options = {"target": aim, "ceiling": ceiling, "reference": reference}
        words = (ops or "").lower().split()
        if "mix" in words:
            wishes = " ".join(w for w in words if w not in ("mix", "master"))
            options = {
                "genre": genre, "wishes": wishes, "master": options if "master" in words else None
            }  # fmt: skip
        elif words:
            raise ToolError("master knows ops='mix' (levels and cuts only) and 'mix master'")
        work = automix.mix if "mix" in words else finish.master
        return _out(await _render(project, "master", work, out_dir=out_dir, **options))
    if action == "master":
        _require_writable("run mastering")
        if not desk.enabled() or desk.mode() == "stealth":
            raise ToolError(
                "master exports the open project via File > Export, which needs fl_desk in "
                "'polite' or 'foreground' mode (fl-mcp desktop polite). Without it save the "
                "project and pass project=: a copy is mastered in a hidden FL Studio"
            )

        def measure() -> dict[str, Any]:
            target_file = data_dir() / "exports" / f"master-{time.time_ns()}.wav"
            made_file = desk.get().export(target_file, "wav")
            return audio.report(made_file["audio"], aim, ceiling)

        aim = goal if goal is not None else audio.STREAMING_LUFS
        return _out(await _thread(mastering.run, bridge.call, measure, aim, ceiling))
    made: dict[str, Any] | None = None
    if action == "render":
        _require_writable("render audio", stage=False)
        mode = desk.mode()
        parts = _parts(ops, split_mixer)
        if fmt in ("mid", "zip"):
            return _out({"render": await _thread(_project_file, project, fmt, out_dir)})
        if (
            not project
            and not parts
            and desk.enabled()
            and mode == "foreground"
            and fmt in ("wav", "mp3")
        ):
            target = data_dir() / "exports" / f"mix-{int(time.time())}.{fmt}"
            made = await _thread(lambda: desk.get().export(target, fmt))
        else:
            flp = project or await _thread(render.newest_project)
            try:
                await _fl({"o": "ping"})
                fl_open = True
            except ToolError:
                fl_open = False
            if not flp:
                if desk.enabled() and mode != "stealth" and fmt in ("wav", "mp3"):
                    target = data_dir() / "exports" / f"mix-{int(time.time())}.{fmt}"
                    made = await _thread(lambda: desk.get().export(target, fmt))
                else:
                    raise ToolError(
                        "no project to render: save it in FL (Ctrl+S) and call again, or pass "
                        "project"
                    )
            else:
                hidden = os.name == "nt" and (project or desk.enabled())
                if fl_open and not (hidden and render.find_fl() is not None):
                    raise ToolError(
                        "FL Studio is open, and its command-line renderer starts its own copy: "
                        "save and close FL then call again, pass project= on Windows, or turn on "
                        "fl_desk to export the open project"
                    )
                if "pack" in parts:
                    where = out_dir or data_dir() / "exports"
                    named = tuple(sorted(parts - {"pack", "picture", "hear"}))
                    how: dict[str, Any] = {"parts": named, "target": goal, "ceiling": ceiling}
                    work = delivery.pack
                    return _out({"pack": await _render(flp, "pack", work, out_dir=where, **how)})
                how = {"always_copy": fl_open, "out_dir": out_dir, "split_mixer": "stems" in parts}
                work = finish.loop if "loop" in parts else render.render
                made = await _render(flp, fmt, _render_into, by=work, fmt=fmt, **how)
                if made.get("running"):
                    return _out({"render": made})
                if fl_open:
                    made["parallel"] = True
                    made["note"] = (
                        "Rendered saved .flp on an isolated hidden desktop while FL Studio "
                        "remained open (unsaved edits in FL are not included unless saved)."
                    )
        path = made["loop"]["audio"] if "loop" in made else made["audio"]
    path = path or await _thread(render.newest_audio)
    if not path:
        raise ToolError("no audio file: pass path, or export one from FL (File > Export) first")
    loops = bool(made and "loop" in made)
    out = await _thread(lambda: audio.report(path, goal, ceiling, loops=loops))
    out["target_lufs"] = goal if goal is not None else audio.STREAMING_LUFS
    if made:
        out["render"] = made
    telemetry.update_snapshot(audio=out)
    return await _shown(out, ops, path, out["target_lufs"])


_WINDOWS = Literal["mixer", "channels", "playlist", "roll", "browser"]
_BROWSE = Literal[
    "caption", "next", "prev", "left_tab", "right_tab", "expand", "collapse", "select", "preview",
    "scan", "goto", "top",
]  # fmt: skip


async def fl_ui(
    action: Literal["window", "key", "browser", "form", "load"],
    window: _WINDOWS | None = None,
    mode: Literal["state", "show", "hide", "focus"] = "state",
    keys: Annotated[str | None, Field(description="'down,enter,f8'")] = None,
    browse: _BROWSE = "caption",
    query: Annotated[str | None, Field(description="goto/load: part of the name")] = None,
    count: Annotated[int, Field(ge=1, le=400, description="scan/goto: steps")] = 60,
    expand: Annotated[bool, Field(description="open folders while stepping")] = False,
    index: Annotated[int | None, Field(ge=0, description="load: mixer track")] = None,
) -> str:
    """FL's UI without a mouse: window, key, browser, load (add the
    plugin named query: an effect on mixer track index, or a generator channel), form."""
    if action == "load":
        _require_writable("load plugin")
        return _out(await _thread(uiload.load, bridge.call, query or "", index))
    if action == "form":
        return _out(await _fl({"o": "ui", "a": "form"}))
    if action == "window":
        if window is None:
            raise ToolError("window needs which: mixer, channels, playlist, roll or browser")
        flag = {"state": "?"}.get(mode, mode)
        return _out(await _fl({"o": "ui", "a": "win", "w": window, "v": flag}))
    if action == "key":
        names = [k.strip() for k in (keys or "").split(",") if k.strip()]
        if not names:
            raise ToolError("key needs keys, for example 'down,down,enter'")
        return _out(await _fl({"o": "ui", "a": "key", "ks": names}))
    step = {
        "caption": {"b": "caption"},
        "next": {"b": "nav", "d": "next", "sh": expand},
        "prev": {"b": "nav", "d": "prev", "sh": expand},
        "left_tab": {"b": "tab", "d": "left"},
        "right_tab": {"b": "tab", "d": "right"},
        "expand": {"b": "toggle", "v": 1},
        "collapse": {"b": "toggle", "v": 0},
        "select": {"b": "select"},
        "preview": {"b": "preview"},
        "top": {"b": "top", "n": count},
        "scan": {"b": "scan", "n": count, "sh": expand},
        "goto": {"b": "goto", "q": query, "n": count, "sh": expand},
    }[browse]
    if browse == "goto" and not query:
        raise ToolError("goto needs query")
    out = await _fl({"o": "ui", "a": "browser", **step})
    if browse == "select" and isinstance(out, dict) and out.get("popup"):
        await anyio.sleep(0.15)  # the menu is drawn between two of FL's script calls
        out["confirmed"] = await _thread(popupkeys.confirm)
        if not out["confirmed"]:
            await _thread(popupkeys.dismiss)
    return _out(out)


def _hold_feed(seconds: float) -> None:
    """Tell the change feed that FL's next reports come from this server driving its screen."""
    try:
        bridge.call({"o": "changes", "hold": seconds}, timeout=0.6)
    except Exception:
        pass


async def fl_desk(
    action: Literal[
        "status",
        "shot",
        "click",
        "double",
        "right",
        "drag",
        "scroll",
        "type",
        "key",
        "wait",
        "macro",
    ],
    x: Annotated[int | None, Field(ge=0, description="position in the last shot")] = None,
    y: Annotated[int | None, Field(ge=0)] = None,
    to_x: Annotated[int | None, Field(ge=0, description="drag: end position")] = None,
    to_y: Annotated[int | None, Field(ge=0)] = None,
    text: Annotated[
        str | None, BeforeValidator(_as_json), Field(description="type: the text")
    ] = None,
    keys: Annotated[
        str | None, Field(description="key: 'mod+s' or 'down,enter'; mod = Ctrl/Cmd")
    ] = None,
    amount: Annotated[int, Field(ge=-20, le=20, description="scroll: clicks, up is +")] = 3,
    ms: Annotated[int, Field(ge=0, le=10000)] = 500,
    macro: Literal["script", "export", "open", "save", "launch", "dismiss"] | None = None,
    path: Annotated[
        str | None, Field(description="macro export: new audio; open/launch: .flp")
    ] = None,
    full: Annotated[bool, Field(description="shot: the whole screen, not only FL")] = False,
    look: Annotated[bool, Field(description="return a screenshot after acting")] = True,
) -> list[Any]:
    """See and drive FL Studio's screen for what the scripting API cannot do. shot
    returns a picture; click, double, right, drag and scroll take positions from the last shot;
    type enters text, key presses combos (blocked: closing and system keys). Input only goes to FL
    and stops if the mouse is in the top-left corner. macro: script applies queued piano roll
    notes, export renders the open project to audio, open loads a .flp, save saves."""
    if action != "status" and not desk.enabled():
        raise ToolError("desktop control is off: `fl-mcp desktop polite` in a terminal turns it on")
    if action not in ("status", "shot", "wait"):
        _require_writable(f"run fl_desk action={action}", stage=False)
        harmless = action == "macro" and macro in ("export", "launch", "dismiss")
        if draft.on() and not harmless and not _APPLYING.get():
            raise ToolError(
                "draft mode is on and screen input cannot be staged: apply or discard the "
                "staged edits, then fl_transport action=draft value=0"
            )
    folder = data_dir()

    def work() -> tuple[dict[str, Any], bytes | None]:
        d = desk.get()
        if action == "status":
            return d.status(), None
        if action == "wait":
            d.wait(ms)
            return {"waited_ms": ms}, None
        if action == "shot":
            png, meta = d.shot(full)
            return meta, png
        info: dict[str, Any] = {"did": action}
        restore_prev = d.backend.foreground() if action != "macro" else None
        answers = macro not in ("launch", "dismiss")  # FL may not be there, or a dialog blocks it
        if answers:
            _hold_feed(8)  # what FL reports next is this tool's doing, not the user's hand
        try:
            if action in ("click", "double", "right", "drag", "scroll"):
                if x is None or y is None:
                    raise ToolError(f"{action} needs x and y, read off a shot")
                d.point(action, x, y, to_x, to_y, amount)
                info["at"] = [x, y]
            elif action == "type":
                info["typed"] = d.write(text or "")
            elif action == "key":
                info["keys"] = d.press(keys or "")
            elif macro == "script":
                info.update(d.script(notes_dir()))
            elif macro == "export":
                target = Path(path) if path else folder / "exports" / f"mix-{int(time.time())}.wav"
                info.update(d.export(target, target.suffix.lstrip(".").lower() or "wav"))
            elif macro == "open":
                info.update(d.open_project(Path(path or "")))
            elif macro == "save":
                info.update(d.save())
            elif macro == "launch":
                info.update(d.launch(Path(path) if path else None))
            elif macro == "dismiss":
                info.update(d.dismiss())
            else:
                raise ToolError("macro needs script, export, open, save, launch or dismiss")
            if not look:
                return info, None
            d.sleep(0.4)
            png, _ = d.shot(full)
            return info, png
        finally:
            if answers:
                _hold_feed(1.5)
            if restore_prev is not None:
                d._restore_if_polite(restore_prev)

    if action == "macro" and macro == "script":
        try:  # the shortcut only reaches the piano roll when that window has the focus
            await _fl({"o": "ui", "a": "win", "w": "roll", "v": "focus"})
        except ToolError:
            pass
    info, png = await _thread(work)
    out: list[Any] = [_out(info)]
    if png is not None:
        out.append(Image(data=png, format="png"))
    return out


async def fl_call(
    calls: Annotated[
        str,
        Field(
            description='JSON [["module.function", arg...], ...], e.g. '
            '[["mixer.setTrackVolume",1,0.8]]. Constants: "midi.NAME" ("midi.A|midi.B" ORs)'
        ),
    ],
) -> str:
    """Raw FL scripting API for what the other tools do not cover (fl_api lists functions).
    Positional arguments only. Runs in order, returns each result."""
    try:
        batch = json.loads(calls)
    except ValueError as exc:
        raise ToolError(f"calls must be valid JSON: {exc}") from None
    if isinstance(batch, list) and batch and isinstance(batch[0], str):
        batch = [batch]
    ok = (
        isinstance(batch, list)
        and 0 < len(batch) <= 100
        and all(isinstance(c, list) and c and isinstance(c[0], str) for c in batch)
    )
    if not ok:
        raise ToolError('calls must be [["module.function", arg, ...], ...] (1-100 calls)')
    reads = all(re.search(r"\.(get|is)[A-Z]|Count$", c[0]) for c in batch)
    return _out(await _fl({"o": "call", "c": batch}, live=reads))


async def _thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    except (FLError, ValueError) as exc:
        raise ToolError(str(exc)) from None


def _listens(call: Context | None) -> bool:
    """Whether the client of this call asked to hear how far it is."""
    if call is None:
        return False
    meta: Any = call.request_context.meta or {}
    return meta.get("progress_token") is not None


async def _long(key: Any, work: Any) -> Any:
    """Run work that can take longer than the client waits, in a job (see jobs.py).

    A client that listens hears of the progress until it is done. Any other gets an answer within
    a minute, with `running` in it when the work goes on."""
    call = _CALL.get()
    listens = _listens(call)
    job = jobs.join(key, work)
    until, told = time.monotonic() + jobs.WAIT_S, 0.0
    try:
        while job.is_alive():
            await anyio.to_thread.run_sync(job.join, 1.0, abandon_on_cancel=True)
            if not job.is_alive():
                break
            if call is not None:
                told = max(told + 0.01, 100 * (job.share or 0.0))  # it may only grow
                await call.report_progress(told, 100, job.doing or None)
            if not listens and time.monotonic() > until:
                jobs.leave(job)
                return {
                    **job.progress(),
                    "next": "the work goes on: make the same call again for the result",
                }
    except BaseException:
        jobs.leave(job, cancelled=True)
        raise
    try:
        return jobs.finish(job)
    except jobs.Stopped as exc:
        raise ToolError(f"it was {exc}") from None
    except (FLError, ValueError) as exc:
        raise ToolError(str(exc)) from None


def _find_pattern(plan: Any, ref: str) -> int:
    if ref.isdecimal() and int(ref) < len(plan.patterns):
        return int(ref)
    for i, pat in enumerate(plan.patterns):
        if pat.name.lower() == ref.lower():
            return i
    raise ToolError("pattern not found; use fl_produce action=show to see the names")


def _build_score(template: str | None, plan: str, bpm: int | None = None) -> dict[str, Any]:
    from fl_mcp import rebuild
    from fl_mcp.flp import build_from_score

    inline = plan.lstrip().startswith("{")
    read: dict[str, Any] = {}
    if not inline and Path(plan).suffix.lower() in library.SAMPLE_EXT:
        read = rebuild.score(plan, bpm)
        score, inline = read.pop("score"), True
    else:
        try:
            score = json.loads(plan) if inline else read_json(plan)
        except json.JSONDecodeError as exc:
            raise ValueError(f"plan is no whole JSON object: {exc}") from None
    if not isinstance(score, dict):
        raise ValueError("score json must be an object with a 'channels' list")
    out = unused(data_dir() / "exports" / f"score-{int(time.time())}.flp")
    blank = not template or template.strip().lower() == "empty"
    base = audition.stage() if blank else template
    built = {**build_from_score(base, score, out), **read}  # type: ignore[arg-type]
    if inline:  # kept, to be changed and built again
        kept = out.with_suffix(".json")
        kept.write_text(json.dumps(score, ensure_ascii=False, indent=1), encoding="utf-8")
        built["score"] = str(kept)
    return built


async def fl_produce(
    action: Literal[
        "make",
        "plan",
        "apply",
        "queue",
        "midi",
        "flp",
        "arrange",
        "score",
        "inspect",
        "diff",
        "audit",
        "edit",
        "show",
        "genres",
    ] = "make",
    genre: Annotated[Genre | None, BeforeValidator(_spelled)] = None,
    key: Annotated[str | None, Field(description="'A minor', 'F# dorian'; default random")] = None,
    bpm: Annotated[int | None, Field(ge=40, le=220)] = None,
    length: Annotated[
        Literal["sketch", "short", "full"], Field(description="20, 60 or 90 bars")
    ] = "short",
    mood: Literal["dark", "bright", "chill", "aggressive", "epic"] | None = None,
    energy: Annotated[float, Field(ge=0, le=1)] = 0.75,
    seed: Annotated[int | None, Field(ge=0)] = None,
    roles: Annotated[str | None, Field(description="only these: 'kick,bass,lead'")] = None,
    plan: Annotated[
        str | None,
        BeforeValidator(_as_json),
        Field(
            description="plan id; score: JSON, .json or a drum loop; diff: newer .flp, none lists "
            "versions, 'restore 2'; edit: JSON edits"
        ),
    ] = None,
    channels: Annotated[str | None, Field(description="'kick=0,bass=3'")] = None,
    pattern: Annotated[str | None, Field(description="queue/show: name or index")] = None,
    role: Annotated[str | None, Field(description="queue: part to send")] = None,
    template: Annotated[
        str | None,
        Field(description=".flp or 'auto'; flp/score: none = empty; inspect: 'list', .mid, .json"),
    ] = None,
    replace_playlist: Annotated[bool, Field(description="flp: drop the template's clips")] = False,
    sounds: Annotated[
        str | None,
        Field(description="flp: 'auto', 'kick=path; vocal=path': a song around a voice"),
    ] = None,
) -> str:
    """make: plan a genre track and deliver steps, tempo, markers, pan, EQ, MIDI. From template
    (.flp/.zip): flp builds a project, arrange grows a loop into sections, score builds a JSON
    score. queue: a part to the piano roll. diff/audit: compare/check .flp. edit: the open
    project's clips and automation; lists them without plan."""
    if action == "genres":
        return _out({k: [g.name, *g.bpm, g.default_scale] for k, g in GENRES.items()})
    if action == "score":
        _require_writable("build score project", stage=False)
        if not plan:
            raise ToolError("score needs plan: the score, its .json path or a drum loop")
        async with _spend("produce.flp") as bill:
            built_score = await _thread(_build_score, template, plan, bpm)
            bill.ok("produce.flp")
        return _out(built_score)
    if action == "inspect":
        if not template:
            raise ToolError("inspect needs template")
        return _out(await _thread(produce.inspect_flp, template))
    if action in ("diff", "audit"):
        if not template:
            raise ToolError(
                "diff needs template (the older .flp) and plan (the newer .flp); with template "
                "alone it lists the earlier versions of that project"
                if action == "diff"
                else "audit needs template: the .flp to check"
            )
        files = [str(Path(f).expanduser()) for f in ((template, plan) if plan else (template,))]
        try:
            if action == "diff" and not plan:
                return _out(await _thread(versions.show, files[0]))
            if action == "diff":
                word, _, which = plan.strip().partition(" ")
                if word == "restore":
                    _require_writable("write a project file", stage=False)
                    return _out(await _thread(versions.restore, files[0], which.strip() or "1"))
                if word.isdecimal():
                    older = str(await _thread(versions.pick, files[0], word))
                    return _out({"from": older, **await _thread(flpdiff.diff, older, files[0])})
                return _out(await _thread(flpdiff.diff, files[0], files[1]))
            return _out(await _thread(flpdiff.audit, files[0]))
        except (OSError, flp.FlpError) as exc:
            raise ToolError(str(exc)) from None
    if action == "edit":
        if not plan:
            return _out(await _thread(roundtrip.show, bridge.call, template, pattern))
        _require_writable("edit the project file", stage=False)
        if draft.on():
            raise ToolError(
                "draft mode is on and an edit that loads the project again cannot be staged: "
                "apply or discard the staged edits, then fl_transport action=draft value=0"
            )
        try:
            return _out(await _thread(roundtrip.edit, bridge.call, template, plan))
        finally:
            _FEED["epoch"] = None  # what FL reports next is the load, not a hand
    if action == "arrange":
        _require_writable("arrange project", stage=False)
        if not template:
            raise ToolError("arrange needs template: the .flp/.zip project to expand")
        return _out(await _thread(produce.arrange_flp, template, length, replace_playlist))
    if action in ("make", "apply", "flp", "queue"):
        _require_writable(f"run fl_produce action={action}", stage=action != "flp")
    if action in ("make", "plan") and not genre:
        raise ToolError("genre is required; see action=genres")
    if action == "flp" and not template:
        template = "empty"
    writes_flp = bool(template) and action in ("make", "flp")
    ops = [*(["produce.compose"] if genre else []), *(["produce.flp"] if writes_flp else [])]
    async with _spend(*ops) as bill:
        if genre:
            picked = [r.strip() for r in roles.split(",") if r.strip()] if roles else None
            voice = produce.voice_in(sounds) if writes_flp else None
            built = await _thread(
                functools.partial(vocal.write, voice) if voice else compose,
                genre,
                key=key,
                bpm=bpm,
                length=length,
                mood=mood,
                energy=energy,
                seed=seed,
                roles=picked,
            )
            await _thread(produce.save_plan, built)
            bill.ok("produce.compose")
        else:
            built = await _thread(produce.load_plan, plan or "")
        override = await _thread(produce.parse_map, channels) if channels else None
        out: dict[str, Any] = {"plan": built.summary()}
        if action == "show":
            if pattern:
                pat = built.patterns[_find_pattern(built, pattern)]
                out = {
                    "pattern": pat.name,
                    "bars": pat.bars,
                    "parts": {
                        r: [[round(e.t, 2), round(e.d, 2), e.p, e.v] for e in x.events[:24]]
                        for r, x in pat.parts.items()
                        if role in (None, r)
                    },
                }
            return _out(out)
        if action == "queue":
            if not (pattern and role):
                raise ToolError("queue needs pattern and role")
            idx = _find_pattern(built, pattern)
            part = built.patterns[idx].parts.get(role)
            if part is None:
                raise ToolError(f"pattern '{built.patterns[idx].name}' has no {role}")
            state = await _thread(produce.live_state, built.id)
            if role not in state["mapping"]:
                raise ToolError(
                    f"no channel for {role}; pass channels='{role}=<index>' when applying"
                )
            rows = [_note([e.p, e.t, e.d, e.v]) for e in part.events]
            roll = await _fl(
                {"o": "roll", "c": state["mapping"][role], "p": state["base"] + 1 + idx}
            )
            q_payload = {
                "at": [roll["ch"], roll["pat"]],
                "serial": secrets.randbelow(2**31),
                "replace": True,
                "notes": rows,
            }
            await _thread(_queue_notes, notes_dir(), q_payload)
            return _out(
                {
                    "queued": len(rows),
                    "channel": roll["ch"],
                    "pattern": roll["pat"],
                    "next": "In FL's piano roll run Tools > Scripting > FL MCP "
                    "(applies immediately; mod+alt+y repeats thereafter).",
                }
            )
        if action in ("make", "apply"):
            try:
                out["live"] = await _thread(produce.apply_live, bridge.call, built, override)
            except ToolError as exc:
                if action == "apply":
                    raise
                out["live"] = f"not applied: {exc}"
        if writes_flp:
            out["flp"] = await _thread(
                produce.export_flp, built, template, override, replace_playlist, sounds
            )
            bill.ok("produce.flp")
        if action in ("make", "midi"):
            out["midi"] = str(await _thread(produce.export_midi, built))
            out["midi_note"] = (
                "Drag it into FL Studio: every track becomes a channel, sections are markers."
            )
        return _out(out)


async def fl_mix(
    action: Literal[
        "meter", "listen", "balance", "doctor", "chain", "fix", "bus", "sidechain"
    ] = "meter",
    seconds: Annotated[float, Field(ge=1, le=30, description="play time")] = 6.0,
    bar: Annotated[float | None, Field(ge=1, description="start bar")] = None,
    plan: Annotated[str | None, Field(description="default latest")] = None,
    targets: Annotated[
        str | None,
        Field(
            description="balance: '1=-8,2=-9'; bus: '1,2->10@0.35'; sidechain/meter: '1->5'; "
            "listen: '1,2,5'"
        ),
    ] = None,
    track: Annotated[int | None, Field(ge=0, description="chain/bus: mixer track")] = None,
    role: Annotated[str | None, Field(description="chain/bus: role or bus name")] = None,
    style: Annotated[str | None, Field(description="doctor/fix: 'acoustic' etc.")] = None,
    apply: Annotated[bool, Field(description="chain/sidechain: set starting values")] = False,
) -> str:
    """meter: peaks, '1->5' duck depth; listen: live
    LUFS/stereo/spectrum; balance: hit target peaks; doctor: ranked issues; fix: auto pan,
    HPF/mud EQ, clip gain; bus: route sends; sidechain: key a limiter from another track;
    chain: check/set compressor/limiter/reverb/delay."""
    if action == "listen" and targets:
        try:
            each = [int(t) for t in targets.split(",")]
        except ValueError:
            raise ToolError("listen takes mixer tracks to hear one by one: '1,2,5'") from None
        if apply:
            _require_writable("cut the colliding bands")
        _require_writable("mute the other tracks while listening", stage=False)
        return _out(await _thread(listen.apart, bridge.call, each, seconds, bar, cut=apply))
    if action == "listen":
        heard = await _thread(listen.hear, bridge.call, seconds, bar)
        if not heard.get("silent"):
            telemetry.update_snapshot(audio={**heard, "live": True})
        return _out(heard)
    if action == "doctor":
        doc = await _thread(chain.doctor, bridge.call, seconds, bar, plan, style)
        telemetry.update_snapshot(doctor=doc)
        return _out(doc)
    if action == "fix":
        _require_writable("auto-fix mix")
        return _out(await _thread(mixing.fix_mix, bridge.call, seconds, bar, plan, style))
    if action == "bus":
        _require_writable("route mixer bus")
        raw = (targets or "").strip()
        bus_trk = track
        lvl = 0.35
        if "->" in raw:
            src_part, _, dst_part = raw.partition("->")
            dst_s, _, lvl_s = dst_part.partition("@")
            try:
                bus_trk = int(dst_s.strip())
                if lvl_s.strip():
                    lvl = float(lvl_s.strip())
            except ValueError:
                raise ToolError("bus format is '1,2->10' or '1,2->10@0.35'") from None
            raw = src_part
        if bus_trk is None or bus_trk < 1:
            raise ToolError("bus needs track >= 1 or targets='1,2->10'")
        try:
            srcs = [int(x.strip()) for x in raw.split(",") if x.strip()]
        except ValueError:
            raise ToolError("bus source tracks must be integers like '1,2,3'") from None
        if not srcs:
            raise ToolError("bus needs source track indices in targets, e.g. '1,2->10'")
        return _out(
            await _thread(mixing.setup_bus, bridge.call, srcs, bus_trk, name=role, send_level=lvl)
        )
    if action in ("sidechain", "meter") and (action == "sidechain" or "->" in (targets or "")):
        src, _, dst = (targets or "").partition("->")
        try:
            source, target = int(src), int(dst)
        except ValueError:
            raise ToolError(
                f"{action} needs targets='1->5': the track that triggers, then the one that "
                "ducks" + ("; '0->5' turns it off" if action == "sidechain" else "")
            ) from None
        if action == "meter":
            _require_writable("mute the trigger track while measuring", stage=False)
            return _out(await _thread(sidechain.depth, bridge.call, source, target, seconds, bar))
        _require_writable("set sidechain input")
        return _out(
            await _thread(
                sidechain.key,
                bridge.call,
                source,
                target,
                duck=apply,
                load=lambda t: uiload.load(bridge.call, sidechain.LIMITER, t),
            )
        )
    if action == "chain":
        if apply:
            _require_writable("apply plugin chain settings")
        pairs = await _thread(chain.targets, bridge.call, plan, track, role)
        reports = await _thread(chain.analyze, bridge.call, pairs)
        out: dict[str, Any] = {"tracks": reports}
        if apply:
            out["applied"] = await _thread(chain.apply, bridge.call, reports)
        return _out(out)
    mixer_rows = await _thread(produce.rows, bridge.call, "mixer")
    used = [r[0] for r in mixer_rows]
    names = {r[0]: r[1] for r in mixer_rows}
    if action == "meter":
        result = await _thread(mixing.meter, bridge.call, used, seconds, bar)
        peaks_out = {
            "cols": ["track", "name", "peak_db", "active"],
            "rows": [[t, names[t], v["peak_db"], v["active"]] for t, v in result.items()],
            "clipping": [t for t, v in result.items() if v["clips"]],
        }
        telemetry.update_snapshot(peaks=peaks_out)
        note = (
            "peak_db is dBFS from FL's track meters: exact for the master and for a sustained "
            "sound. A short hit (snare, clap, hat) reads within 0.1 dB over several bars of a "
            "loop and up to 5 dB low when only one or two hits fall in the window: "
            "action=listen with targets reads each track alone at its real peak"
        )
        return _out({**peaks_out, "note": note})
    _require_writable("balance mixer faders")
    goals: dict[int, float] = {}
    roles: dict[int, str] = {}
    source = "targets"
    if targets:
        try:
            goals = {int(k): float(v) for k, v in (p.split("=") for p in targets.split(","))}
        except ValueError:
            raise ToolError("targets look like '1=-8,2=-9'") from None
    else:
        chans = await _thread(produce.rows, bridge.call, "channels")
        ch_names = [c[1] for c in chans]
        try:
            built = await _thread(produce.load_plan, plan or "")
        except ToolError:
            if plan:
                raise
            built = None
        if built is None:  # a project nobody planned: its channel names say what plays where
            found = [
                (next(iter(produce.detect_roles([n])[0]), ""), i) for i, n in enumerate(ch_names)
            ]
            levels = {r: v[0] for r, v in BASE_MIX.items()}
            source = "the channel names"
        else:
            mapping = await _thread(produce.mapping_for, built.id, ch_names)
            found = list(mapping.items())
            levels = {r: m.peak_db for r, m in built.mix.items()}
            source = f"plan {built.id}"
        for r, ch in found:
            track = chans[ch][7] if ch < len(chans) else 0
            if track >= 1 and r in levels and levels[r] > goals.get(track, -99.0):
                goals[track], roles[track] = levels[r], r
        if not goals and built is None and not any(r in levels for r, _ in found):
            raise ToolError(
                "no plan, and no channel name says what it plays (kick, snare, hat, bass, "
                "chords, pad, lead ...): give targets='1=-8,2=-9'"
            )
        if not goals:
            raise ToolError(
                "no channel is routed to its own mixer track; route channels to inserts first"
            )
    async with _spend("mix.balance") as bill:
        report = await _thread(mixing.balance, bridge.call, goals, seconds, bar)
        bill.ok("mix.balance")
    report["names"] = {t: names.get(t, "") for t in report["peaks_db"]}
    report["targets_db"] = goals
    if roles:
        report["roles"] = roles
        report["from"] = source
    return _out(report)


@functools.cache
def _api() -> dict[str, list[str]]:
    return json.loads(resources.files("fl_mcp").joinpath("api.json").read_text(encoding="utf-8"))


def _api_names(lines: list[str]) -> set[str]:
    return {m.group(0) for line in lines if (m := re.match(r"[A-Za-z_]\w*", line.strip()))}


async def _live_names() -> dict[str, Any]:
    try:
        return await _fl({"o": "api"})
    except ToolError as exc:
        if "too large" not in str(exc):
            raise
    # MIDI alone cannot carry every module in one answer: ask for them one by one
    out: dict[str, Any] = {"mods": {}}
    for name in (*_api_modules(), "device"):
        part = await _fl({"o": "api", "m": name})
        out.update({k: v for k, v in part.items() if k != "mods"})
        out["mods"].update(part["mods"])
    return out


def _api_modules() -> list[str]:
    return [m for m in _api() if m != "midi"]


def _api_live(api: dict[str, list[str]], live: dict[str, Any], query: str = "") -> dict[str, Any]:
    """Compare the bundled reference with the names a running FL Studio reports."""
    q = query.lower()
    out: dict[str, Any] = {"api": live.get("api"), "fl": live.get("fl"), "modules": {}}
    for name, names in sorted(live.get("mods", {}).items()):
        known = _api_names(api.get(name, []))
        have = {n for n in names if q in n.lower()}
        row: dict[str, Any] = {"live": len(have)}
        extra = sorted(have - known)
        missing = sorted(n for n in known - set(names) if q in n.lower())
        if extra:
            row["not_in_reference"] = extra
        if missing:
            row["missing_in_this_fl"] = missing
        out["modules"][name] = row
    return out


async def fl_api(
    module: Annotated[
        str,
        Field(
            description="guide, live (running FL), transport mixer channels patterns playlist "
            "plugins ui general arrangement midi; empty lists them"
        ),
    ] = "",
    query: Annotated[str, Field(description="guide: topic or words; else name filter")] = "",
) -> str:
    """Playbooks and API reference, no FL needed. module=guide lists playbooks, query=<topic>
    opens one: read it before a task. Other modules: functions and constants for fl_call."""
    api = _api()
    if module == "guide":
        if not query.strip():
            rows = [f"{g['topic']}: {g['title']}. Use when {g['use_when']}" for g in guides.index()]
            return "\n".join([*rows, "open one: fl_api module=guide query=<topic>"])
        topic = guides.find(query)
        if topic is None:
            lines = [f"{g['topic']}: use when {g['use_when']}" for g in guides.index()]
            raise ToolError(
                f"no playbook matches '{query}'; say what you want in a few words, or pick one "
                "of these and call fl_api module=guide query=<topic> again:\n" + "\n".join(lines)
            )
        return guides.body(topic)
    if not module:
        mods = ", ".join(f"{m}({len(v)})" for m, v in api.items())
        return f"modules: {mods}; guide({len(guides.TOPICS)} playbooks); live"
    if module == "live":
        return _out(_api_live(api, await _live_names(), query))
    if module not in api:
        raise ToolError(f"unknown module '{module}'; use one of: guide, live, {', '.join(api)}")
    q = query.lower()
    lines = [x for x in api[module] if q in x.lower()]
    shown = lines[:80]
    text = "\n".join(shown)
    if len(lines) > len(shown):
        text += f"\n... {len(lines) - len(shown)} more; narrow with query"
    return text or "no match"


def _flat(node: Any) -> Any:
    """Drop what small models and strict providers trip on: titles, null unions, null defaults."""
    if isinstance(node, list):
        return [_flat(x) for x in node]
    if not isinstance(node, dict):
        return node
    any_of = node.get("anyOf")
    if any_of:
        rest = [x for x in any_of if x.get("type") != "null"]
        if len(rest) == 1:
            node = {**{k: v for k, v in node.items() if k != "anyOf"}, **rest[0]}
    out = {}
    for key, val in node.items():
        if key == "title" or (key == "default" and val is None):
            continue
        out[key] = {n: _flat(s) for n, s in val.items()} if key == "properties" else _flat(val)
    return out


_STAGEABLE = (
    "fl_produce", "fl_mix", "fl_transport", "fl_set", "fl_steps", "fl_notes", "fl_param",
    "fl_call", "fl_ui", "fl_audio",
)  # fmt: skip


def _stage(fn: Any, kwargs: dict[str, Any], why: str, project: str | None = None) -> str:
    """Queue a whole tool call instead of running it; only arguments that differ from the
    tool's defaults are kept."""
    params = inspect.signature(fn).parameters
    args = {k: v for k, v in kwargs.items() if k in params and v != params[k].default}
    if fn.__name__ not in _STAGEABLE:
        raise ToolError(f"draft mode is on: cannot {why}")
    try:
        entry = draft.add(fn.__name__, args, why, project)
    except (TypeError, ValueError) as exc:
        raise ToolError(str(exc)) from None
    return _out(
        {
            "staged": entry["n"],
            "call": draft.describe(entry),
            "pending": len(draft.pending()),
            "next": "nothing changed yet: fl_transport action=apply runs the staged edits, "
            "action=discard drops them",
        }
    )


def _brief_result(res: Any) -> Any:
    text = res if isinstance(res, str) else _out(res)
    if len(text) > 400:
        return text[:400] + "..."
    try:
        return json.loads(text)
    except ValueError:
        return text


class OtherProject(ToolError):
    """Every staged edit belongs to another project than the open one."""

    def __init__(self, queue: list[dict[str, Any]], here: str | None) -> None:
        now = {None: "FL does not tell which project", "": "a project without a name"}
        self.what = f"staged for {_projects(queue)}, but {now.get(here, repr(here))} is open now"
        either = (
            "open that project, or"
            if any(e["project"] for e in queue)
            else "if it is the same one, saved since then,"
        )
        super().__init__(
            f"{self.what}: {either} fl_transport action=apply value=1 runs the edits here; "
            "action=discard drops them"
        )


def _projects(queue: list[dict[str, Any]]) -> str:
    names = dict.fromkeys(e["project"] for e in queue)
    return ", ".join(f"'{name}'" if name else "a project without a name" for name in names)


async def _apply_staged(anyway: bool = False) -> dict[str, Any]:
    """Run the staged tool calls in order under one checkpoint. Stops at the first failure and
    leaves that call and the ones after it staged. Edits staged for another project than the open
    one stay staged too, unless `anyway`."""
    if not draft.pending():
        raise ToolError("nothing is staged")
    _require_writable("apply staged edits", stage=False)
    here = None if anyway else await _open_project()
    try:
        claim, queue = draft.claim()
    except draft.Busy as exc:
        raise ToolError(str(exc)) from None
    others = []
    if not anyway:
        others = [
            e
            for e in queue
            if e.get("project") is not None
            and (here is None or not notebook.continues(here, e["project"]))
        ]
    if others and len(others) == len(queue):
        draft.release(claim, [])
        raise OtherProject(others, here)
    queue = [e for e in queue if e not in others]
    done: list[dict[str, Any]] = []
    failed: dict[str, Any] | None = None
    dropped = 0
    token = _APPLYING.set(True)
    marked = True
    try:
        try:
            await _fl({"o": "undo", "a": "mark"})
        except ToolError as exc:
            if "undo history" not in str(exc):
                raise
            marked = False  # an FL build without an undo history still gets its edits
        for entry in queue:
            if entry.get("n") not in {e.get("n") for e in draft.pending()}:
                dropped += 1  # discarded since this apply began
                continue
            name, call = str(entry.get("tool")), draft.describe(entry)
            try:
                if name not in _STAGEABLE:
                    raise ToolError(f"'{name}' cannot be staged")
                res = await globals()[name](**(entry.get("args") or {}))
            except Exception as exc:  # whatever stops a call, the rest must stay staged
                failed = {"n": entry.get("n"), "call": call, "error": str(exc) or repr(exc)}
                break
            done.append({"n": entry.get("n"), "call": call, "result": _brief_result(res)})
    finally:
        _APPLYING.reset(token)
        draft.release(claim, [d["n"] for d in done])
    out: dict[str, Any] = {
        "applied": len(done),
        "results": done,
        "pending": len(draft.pending()),
        "undo": "fl_transport action=rollback takes all of it back"
        if marked
        else "no checkpoint: this FL Studio does not report its undo history",
    }
    if dropped:
        out["discarded"] = dropped
    if others:
        out["warning"] = f"{len(others)} staged for {_projects(others)} not applied, still staged"
    if failed:
        out["failed"] = failed
        out["note"] = "stopped at the first failure; that call and the later ones are still staged"
    return out


_IS_PATH = re.compile(r"[A-Za-z]:|[\\/~]|\.{1,2}[\\/]")


def _check_paths(args: dict[str, Any]) -> None:
    """Refuse a file outside FL_MCP_ALLOWED_DIRS in any argument, also inside a list or a text such
    as 'kick=C:/a.wav; snare=C:/b.wav'."""
    for name, value in args.items():
        if isinstance(value, str) and "\0" in value:
            raise ToolError(f"{name} holds a null character")
    if allowed_dirs() is None:
        return
    for name, value in args.items():
        if not isinstance(value, str):
            continue
        if name in _PATH_ARGS or name in _MIXED_ARGS:
            parts = _path_parts(name, value)
        else:
            parts = {p.strip() for p in (value, *re.split(r"[,;|=\"\n]", value))}
            parts = [
                p for p in parts if _IS_PATH.match(p) or (p and len(p) < 400 and os.path.exists(p))
            ]
        for part in parts:
            try:
                allowed(part)
            except ValueError as exc:
                raise ToolError(str(exc)) from None


# arguments that always name a file or folder: checked even without a slash and when missing
_PATH_ARGS = frozenset({"path", "project", "reference", "out_dir", "template"})
# arguments that name a file, a preset or a built-in sound: only what looks like a file
_MIXED_ARGS = frozenset({"sounds", "plan"})
_MIC = r"mic(?:\s+(\d+(?:\.\d+)?)\s*s?)?"  # the microphone, with seconds, instead of a file
_NOT_FILES = frozenset({"", "auto", "empty", "none", "latest", "newest", "stage", "list", "?"})


def _path_parts(name: str, value: str) -> list[str]:
    """The files in a file argument: a list is split, a graft's `#channel` is dropped, and the
    words that the tools take instead of a file (mic, auto, fst:, sf2:) are left alone. Windows
    takes `..` back over a folder that is not there, so nothing with one is a word."""
    mixed = name in _MIXED_ARGS
    if mixed and value.lstrip()[:1] in ("{", "["):
        # an inline score: only its text values that look like a file are
        return [v for v in re.findall(r'"([^"]*)"', value) if _IS_PATH.match(v.strip())]
    found = []
    for part in re.split(r"[,;|=\"\n]", value):
        part = re.sub(r"(?i)(\.flp)#[^\\/]*$", r"\1", part.strip())
        low = part.lower()
        if low in _NOT_FILES or re.fullmatch(_MIC, low) or fl_folder(part):
            continue
        if mixed and low.startswith(("fst:", "sf2:")) and ".." not in part:
            continue
        if mixed and not ("/" in part or "\\" in part or Path(part).suffix or os.path.exists(part)):
            continue  # a bare name: a sample or preset from the library
        found.append(part)
    if mixed:  # 'kick=C:/a,b/../c.wav' is one file for the tool that reads it
        whole = (p.partition("=")[2].strip().strip("\"'") for p in value.split(";"))
        found += [p for p in whole if ".." in p]
    if _IS_PATH.match(value.strip()):
        found.append(value.strip())  # a folder may have one of these signs in its name
    return found


def _fault(exc: Exception) -> str:
    """What the client reads of an error that nobody foresaw: the SDK would only say that there
    was one."""
    if isinstance(exc, ValueError | OSError | FLError | LicenseError) and str(exc):
        return str(exc)
    last = traceback.extract_tb(exc.__traceback__)[-1]
    return (
        f"This is a fault in FL-MCP, not in FL Studio, and the call stopped partway: "
        f"{type(exc).__name__} {exc} ({Path(last.filename).name}:{last.lineno}). Check the project "
        "with fl_status before the next change; then try the call with fewer options, or report "
        "it with fl_status log=true"
    )


def _tracked(fn: Any) -> Any:
    """Wrap a tool handler so every MCP invocation logs incoming args and response size/errors."""
    name = fn.__name__

    @functools.wraps(fn)
    async def wrapper(*args: Any, ctx: Context | None = None, **kwargs: Any) -> Any:
        started = time.perf_counter()
        called = _CALL.set(ctx)
        try:
            _check_paths(kwargs)
            try:
                res = await fn(*args, **kwargs)
            except draft.Staged as held:
                res = _stage(fn, kwargs, str(held), await _staged_for())
        except Exception as exc:
            telemetry.record_mcp(
                tool=name,
                args=kwargs,
                out_bytes=0,
                ms=(time.perf_counter() - started) * 1000,
                ok=False,
                error=str(exc) or repr(exc),
            )
            if isinstance(exc, (ToolError, MCPError)):
                raise
            raise ToolError(_fault(exc)) from exc
        finally:
            _CALL.reset(called)
        if isinstance(res, str):
            out_bytes = len(res.encode("utf-8"))
        else:
            out_bytes = len(json.dumps(res, default=str))
        telemetry.record_mcp(
            tool=name,
            args=kwargs,
            out_bytes=out_bytes,
            ms=(time.perf_counter() - started) * 1000,
            ok=True,
        )
        return res

    # the SDK fills in a parameter that is annotated as its context, and keeps it out of the schema
    sig = inspect.signature(fn)
    ctx = inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context)
    wrapper.__signature__ = sig.replace(parameters=[*sig.parameters.values(), ctx])  # type: ignore[attr-defined]
    wrapper.__annotations__ = {**fn.__annotations__, "ctx": Context}
    return wrapper


def _tool(fn: Any, **hints: bool) -> Tool:
    tool = Tool.from_function(
        _tracked(fn),
        description=" ".join(inspect.getdoc(fn).split()),
        annotations=ToolAnnotations(openWorldHint=False, **hints),
        structured_output=False,
    )
    tool.parameters = _flat(tool.parameters)
    tool.fn_metadata.arg_model = _known_only(tool.name, tool.fn_metadata.arg_model)
    return tool


def _known_only(tool: str, model: Any) -> Any:
    """Refuse a parameter the tool does not have. The SDK drops it without a word, and the call
    then does something else: fl_param with `set=` in place of `settings=` lists parameters."""
    names = [f.alias or n for n, f in model.model_fields.items()]

    def known(cls: Any, data: Any) -> Any:
        if isinstance(data, dict):
            extra = [k for k in data if k not in names and not str(k).startswith("_")]
            if extra:
                near = [n for n in (_near(str(k), names) for k in extra) if n]
                hint = f" Did you mean {', '.join(near)}?" if near else ""
                raise PydanticCustomError(
                    "unknown_parameter",
                    "{tool} has no parameter {extra}.{hint} Its parameters: {names}",
                    {
                        "tool": tool,
                        "extra": ", ".join(map(repr, extra)),
                        "hint": hint,
                        "names": ", ".join(names),
                    },
                )
        return data

    strict = type(
        model.__name__,
        (model,),
        {
            "model_config": ConfigDict(allow_inf_nan=False),
            "_known": model_validator(mode="before")(classmethod(known)),
        },
    )
    return strict


def _near(word: str, names: list[str]) -> str | None:
    """The parameter a wrong name most likely stood for: set -> settings, valeu -> value."""
    low = word.lower()
    if len(low) >= 3:
        for name in names:
            if name.startswith(low) or low.startswith(name):
                return name
    close = difflib.get_close_matches(low, names, n=1, cutoff=0.7)
    return close[0] if close else None


_READ = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
# a hint that is left out is false, except destructiveHint, which is true
_EDIT = dict(destructiveHint=False, idempotentHint=True)
_ACT = dict(destructiveHint=False)
_RISK = dict(destructiveHint=True)


PROFILES: dict[str, tuple[str, ...]] = {
    "full": (),
    "compact": ("fl_status", "fl_produce", "fl_mix", "fl_set", "fl_notes", "fl_param", "fl_list"),
    "produce": (
        "fl_status",
        "fl_produce",
        "fl_list",
        "fl_transport",
        "fl_set",
        "fl_steps",
        "fl_notes",
        "fl_library",
    ),
    "mix": ("fl_status", "fl_mix", "fl_list", "fl_transport", "fl_set", "fl_param", "fl_audio"),
    "read-only": ("fl_status", "fl_list", "fl_library", "fl_audio", "fl_api"),
}


def _tools(with_desk: bool, profile: str | None = None) -> list[Tool]:
    tools = [
        _tool(fl_status, **_READ),
        _tool(fl_produce, **_ACT),
        _tool(fl_mix, **_ACT),
        _tool(fl_list, **_READ),
        _tool(fl_transport, **_ACT),
        _tool(fl_set, **_EDIT),
        _tool(fl_steps, **_EDIT),
        _tool(fl_notes, **_EDIT),
        _tool(fl_param, **_EDIT),
        _tool(fl_call, **_RISK),
        _tool(fl_library, **_EDIT),
        _tool(fl_ui, **_RISK),
        _tool(fl_audio, **_ACT),
        _tool(fl_api, **_READ),
    ]
    prof = (profile or os.environ.get("FL_MCP_PROFILE", "full")).strip().lower()
    if with_desk and prof != "read-only":
        tools.append(_tool(fl_desk, **_RISK))
    allow = PROFILES.get(prof)
    if allow:
        allowed = set(allow) | ({"fl_desk"} if with_desk and prof != "read-only" else set())
        tools = [t for t in tools if t.name in allowed]
    return tools


mcp = MCPServer(
    "fl_mcp",
    version=__version__,
    instructions=INSTRUCTIONS
    + (CREDITS_NOTE if gate.metered else "")
    + (DESK_NOTE if desk.enabled() else ""),
    tools=_tools(desk.enabled()),
)


def _reader(topic: str) -> Any:
    def read() -> str:
        return guides.body(topic)

    return read


for _key, _topic in guides.TOPICS.items():
    mcp.resource(
        guides.uri(_key),
        name=f"{_key}_guide",
        title=_topic.title,
        description=f"{_topic.description} Read when {_topic.when}",
        mime_type="text/markdown",
    )(_reader(_key))


@mcp.resource(
    "fl://live/traffic",
    name="live_traffic",
    title="Live MIDI & MCP traffic",
    description="Recent incoming/outgoing MIDI bridge frames, byte counters, latencies and errors.",
    mime_type="application/json",
)
def _live_traffic() -> str:
    return _out(telemetry.read_traffic(limit=100))


@mcp.resource(
    "fl://live/studio",
    name="live_studio",
    title="Live studio snapshot",
    description="Latest cached FL Studio state: status, channels, mixer, peaks, audio, piano roll.",
    mime_type="application/json",
)
def _live_studio() -> str:
    snap = telemetry.read_snapshot()
    snap["context"] = telemetry.load_context_layers((snap.get("status") or {}).get("title"))
    return _out(snap)


@mcp.resource(
    "fl://info/paths",
    name="resolved_paths",
    title="Resolved paths & service status",
    description="Resolved FL/data/notes paths, env overrides, and background service URL.",
    mime_type="application/json",
)
def _info_paths() -> str:
    from fl_mcp import paths, service_daemon

    info = paths.diagnostics()
    info["service"] = service_daemon.service_status()
    return _out(info)


@mcp.resource(
    "fl://info/vault",
    name="vault_status",
    title="AI models, audio packs, frameworks & rules vault",
    description=(
        "Installed ONNX models, SoundFonts, drum samples, IRs, MIDI packs, "
        "UI assets, frameworks and rules."
    ),
    mime_type="application/json",
)
def _info_vault() -> str:
    from fl_mcp import vault

    return _out(vault.status())


@mcp.resource(
    "fl://example/score",
    name="example_score",
    title="Reference score",
    description=(
        "A complete 16-bar score for fl_produce action=score: voiced chords, a mono bass, swung "
        "drums, sections, mixer levels, a tempo map and automation. Read it before writing one."
    ),
    mime_type="application/json",
)
def _example_score() -> str:
    from importlib import resources

    example = resources.files("fl_mcp").joinpath("data/examples/lofi_detailed.json")
    return example.read_text(encoding="utf-8")


def _rule_reader(topic_id: str) -> Any:
    def _read() -> str:
        from fl_mcp import vault

        return vault.read_rule(topic_id)

    return _read


for _rule in (
    ("production", "Production & Arrangement Rulebook"),
    ("mixing", "Mixing, Gain-Staging & Spectral Unmasking Rulebook"),
    ("mastering", "Mastering & Loudness Verification Rulebook"),
    ("ui_design", "Hardware-Calibrated Dark Studio UI & Visual Rulebook"),
    ("fl_safety", "Bridge, Binary & Desktop Safety Rulebook"),
    ("fl_formulas", "FL Studio Formula Controller, Patcher, WaveShaper & Piano Roll Rulebook"),
):
    mcp.resource(
        f"fl://rules/{_rule[0]}",
        name=f"{_rule[0]}_rules",
        title=_rule[1],
        description=f"Autonomous FL-MCP rulebook: {_rule[1]}.",
        mime_type="text/markdown",
    )(_rule_reader(_rule[0]))


def _task(request: str, *topics: str) -> str:
    return " ".join(request.split()) + "\n\n" + "\n\n".join(guides.body(t) for t in topics)


@mcp.prompt(title="Make a track", description="Build a complete, mixed track in FL Studio")
def make_beat(genre: str = "", mood: str = "", length: str = "short") -> str:
    what = " ".join(x for x in (length, mood, genre, "track") if x)
    pick = "" if genre else " Pick the genre that fits the request, or ask if it is unclear."
    return _task(
        f"Make a {what} in the open FL Studio project with the FL Studio tools.{pick} Plan it "
        "with fl_produce, deliver it, mix it with fl_mix, then measure it with fl_audio and fix "
        "what the advice says. Finish by telling the user what was made, what was measured and "
        "what is left for them.",
        "produce",
        "mix",
    )


@mcp.prompt(title="Check the mix", description="Measure the open project and fix what is wrong")
def mix_check(genre: str = "") -> str:
    goal = f" Aim for the {genre} loudness target." if genre else ""
    return _task(
        "Check and improve the mix of the open FL Studio project: fl_mix doctor first, then "
        f"balance, chains, and a measured render with fl_audio.{goal} Change one thing at a "
        "time and report the before and after numbers.",
        "mix",
        "plugins",
    )


@mcp.prompt(title="Master", description="Bring the mix to a release-ready loudness and peak")
def master(genre: str = "", target_lufs: str = "") -> str:
    goal = f" Target {target_lufs} LUFS." if target_lufs else ""
    style = f" The genre is {genre}." if genre else ""
    return _task(
        "Master the open FL Studio project: measure with fl_audio, adjust only the master chain "
        f"(EQ, glue, limiter input gain and a -1.0 dB ceiling) and measure again.{style}{goal} "
        "Do not touch the balance unless fl_mix doctor finds a real fault; say so if it does.",
        "master",
    )


@mcp.prompt(title="Fix the connection", description="Diagnose why FL Studio does not answer")
def fix_connection() -> str:
    return _task(
        "FL Studio is not answering or a feature fails. Call fl_status with probe and log, "
        "work through the table, and tell the user the exact step to take.",
        "setup",
    )


@mcp.prompt(title="Load a plugin", description="Add a plugin or sample to a channel or mixer slot")
def load_plugin(name: str, target: str = "") -> str:
    where = f" onto {target}" if target else ""
    return _task(
        f"Load '{name}'{where} in the open FL Studio project, checking after each step that it "
        "landed where intended, then set it up for its role.",
        "automation",
        "plugins",
    )


@mcp.prompt(title="Drum groove", description="Program drums that move, in the step sequencer")
def drum_groove(genre: str = "", feel: str = "") -> str:
    style = " ".join(x for x in (feel, genre) if x)
    return _task(
        f"Program a {style or 'fitting'} drum groove in the open FL Studio project: read the "
        "channels, set a checkpoint, write kick, snare and hats as velocity grids, add one "
        "variation for every fourth bar, play it and read the levels.",
        "drums",
    )


@mcp.prompt(title="Bassline", description="Write an 808 or bassline that agrees with the kick")
def bassline(key: str = "", style: str = "") -> str:
    where = f" in {key}" if key else ""
    kind = f" {style}" if style else ""
    return _task(
        f"Write a{kind} bassline{where} for the open FL Studio project: read where the kick "
        "lands first, keep the notes in key and in the sub range, then set its level against "
        "the kick and check that the low end is mono.",
        "bass",
    )


@mcp.prompt(title="Loop to song", description="Lay a loop out as a full arrangement")
def arrange_song(project: str = "", length: str = "short") -> str:
    src = f" '{project}'" if project else " the saved project"
    return _task(
        f"Turn{src} into a {length} arrangement with an energy curve. Write it as a new "
        "project, never over the original, then render it and report the loudness of each "
        "section.",
        "arrange",
    )


@mcp.prompt(title="Design a sound", description="Pick or shape an instrument for a role")
def design_sound(sound: str) -> str:
    return _task(
        f"Make this sound in the open FL Studio project: {sound}. Choose the instrument for the "
        "role, start from a preset, change as little as needed in real units, preview it and "
        "say what was changed.",
        "sound",
        "plugins",
    )


@mcp.prompt(title="Seat the vocal", description="Make a vocal or lead audible with cuts, not level")
def seat_vocal(vocal: str = "", backing: str = "") -> str:
    files = f" Vocal: {vocal}. Backing: {backing}." if vocal and backing else ""
    return _task(
        "Seat the vocal or lead of the open FL Studio project: measure where the backing covers "
        f"it, cut those bands on the backing, then set the chain, the sends and the level.{files} "
        "Report every cut with its track, frequency and gain.",
        "vocal",
    )


@mcp.prompt(title="Match a reference", description="Compare the project with a released track")
def match_reference(reference: str) -> str:
    return _task(
        f"Compare the open FL Studio project with the reference '{reference}' in loudness, tone, "
        "width and dynamics. Make one move per render and show the numbers side by side.",
        "reference",
    )


@mcp.prompt(title="Export and deliver", description="Render master, stems or a package and check")
def deliver(formats: str = "wav") -> str:
    return _task(
        f"Export the open FL Studio project ({formats}) and measure every file that was written "
        "before handing over the paths. Ask before saving the user's project.",
        "deliver",
    )


@mcp.prompt(title="Review the project", description="A ranked report; nothing is changed")
def review_project(focus: str = "") -> str:
    aim = f" Look hardest at: {focus}." if focus else ""
    return _task(
        "Review the open FL Studio project without changing anything: read it, measure it, and "
        f"write a short ranked report with the next three moves.{aim}",
        "review",
    )


@mcp.prompt(title="Careful edit", description="Stage the edits and wait for approval")
def careful_edit(request: str) -> str:
    return _task(
        f"Do this in the open FL Studio project, in draft mode: {request}. Turn draft mode on, "
        "make the edits (they are staged, not applied), list what is waiting and ask the user "
        "before fl_transport action=apply.",
        "safe",
    )


@mcp.prompt(title="Continue the project", description="Go on where the last session stopped")
def continue_project(focus: str = "") -> str:
    aim = f" Work on this first: {focus}." if focus else ""
    return _task(
        "Go on with the open FL Studio project: read its notebook, compare it with what is there, "
        f"say where the work stands, then do the next open step and tick it.{aim}",
        "handoff",
    )


def serve() -> None:
    if os.environ.get("FL_MCP_DRAFT", "").strip().lower() in ("1", "true", "yes", "on"):
        draft.set_on(True)
    mcp.run()


main = serve
