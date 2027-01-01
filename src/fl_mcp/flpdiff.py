"""Offline diff and audit of FL Studio `.flp` projects. Both only read the files.

The audit cannot see mixer plugin slots (the reader does not parse them), and it does not check
relative sample paths, because FL resolves those against its own sample folders.
"""

import struct
from collections import Counter
from pathlib import Path
from typing import Any

from fl_mcp import flp, graft, wine

DEFAULT_CHANNEL_NAMES = {"", "Sampler", "Audio Clip", "Layer", "Hybrid", "Automation clip"}
CHANNEL_KEYS = ("name", "kind", "mixer", "volume", "pan", "sample")
MIXER_KEYS = ("name", "volume", "pan", "stereo")
_EVERY_SAVE = (212, 237)  # where a plugin's window is, and the time spent: new in every save


def diff(a: str | Path, b: str | Path) -> dict[str, Any]:
    """Compare project `a` (before) with `b` (after) and return only what differs."""
    before, after = _open(a), _open(b)
    out: dict[str, Any] = {}
    tempo_before, tempo_after = _tempo(before), _tempo(after)
    if tempo_before != tempo_after:
        out["tempo"] = [tempo_before, tempo_after]
    if before.version != after.version:
        out["version"] = [before.version, after.version]

    ca, cb = _channels(before), _channels(after)
    channels = _lists(
        added=[_brief(i, cb[i], ("name", "kind")) for i in sorted(cb.keys() - ca.keys())],
        removed=[_brief(i, ca[i], ("name", "kind")) for i in sorted(ca.keys() - cb.keys())],
        changed=_channel_changes(ca, cb),
    )
    if channels:
        out["channels"] = channels

    pa, pb = _patterns(before), _patterns(after)
    patterns = _lists(
        added=[_brief(i, pb[i], ("name", "notes")) for i in sorted(pb.keys() - pa.keys())],
        removed=[_brief(i, pa[i], ("name", "notes")) for i in sorted(pa.keys() - pb.keys())],
        changed=_pattern_changes(pa, pb),
    )
    if patterns:
        out["patterns"] = patterns

    playlist = _playlist_changes(before, after)
    if playlist:
        out["playlist"] = playlist

    mixer = _mixer_changes(_mixer(before), _mixer(after))
    if mixer:
        out["mixer"] = {"changed": mixer}

    ma, mb = Counter(_markers(before)), Counter(_markers(after))
    markers = _lists(
        added=[{"position": p, "name": n} for p, n in sorted((mb - ma).elements())],
        removed=[{"position": p, "name": n} for p, n in sorted((ma - mb).elements())],
    )
    if markers:
        out["markers"] = markers

    if not out:
        sides = [Counter((e.id, e.data) for e in p.events if e.id not in _EVERY_SAVE)
                 for p in (before, after)]  # fmt: skip
        other = sum(((sides[0] - sides[1]) + (sides[1] - sides[0])).values())
        return {"same": True, **({"other_events": other} if other else {})}
    return {"same": False, **out}


def audit(path: str | Path) -> dict[str, Any]:
    """Health check of one project; warnings come first in `findings`.

    Checks: missing absolute sample files (warn), empty patterns and patterns never placed in
    the playlist (info), channels with no notes and no playlist clip (info), default or duplicate
    channel names (info), 4+ channels all routed to Master (warn), empty playlist (warn), clips
    and channels FL plays as silence (warn).
    """
    project = _open(path)
    chans = _channels(project)
    pats = _patterns(project)
    clips = _clips(project)
    note_chans = _note_channels(project)
    placed = {c["pattern"] for c in clips if "pattern" in c}
    clip_chans = {c["channel"] for c in clips if "channel" in c}
    findings: list[dict[str, str]] = []

    def add(level: str, what: str, where: str) -> None:
        findings.append({"level": level, "what": what, "where": where})

    for iid, ch in chans.items():
        where = f"channel {iid} '{ch['name']}'"
        sample = ch["sample"]
        there = wine.from_fl(sample) if sample else None
        if there and there.is_absolute() and not there.is_file():
            add("warn", "sample file not found on disk", f"{where}: {sample}")
        if ch["name"] in DEFAULT_CHANNEL_NAMES:
            add("info", "channel left on its default name", where)
        if (
            ch["kind"] not in ("automation", "layer")
            and iid not in note_chans
            and iid not in clip_chans
        ):
            add("info", "channel has no notes and no playlist clip", where)

    named: dict[str, list[int]] = {}
    for iid, ch in chans.items():
        if ch["name"] not in DEFAULT_CHANNEL_NAMES:
            named.setdefault(ch["name"], []).append(iid)
    for name, iids in named.items():
        if len(iids) > 1:
            ids = ", ".join(str(i) for i in iids)
            add("info", f"{len(iids)} channels share the name '{name}'", f"channels {ids}")

    routable = [c for c in chans.values() if c["kind"] != "automation"]
    if len(routable) >= 4 and all(c["mixer"] == 0 for c in routable):
        add("warn", "every channel routes to mixer track 0 (Master)", f"{len(routable)} channels")

    for iid, pat in pats.items():
        where = f"pattern {iid} '{pat['name']}'"
        if pat["notes"] == 0:
            add("info", "pattern holds no notes", where)
        if placed and iid not in placed:
            add("info", "pattern is not placed in the playlist", where)

    if not clips:
        add("warn", "playlist has no clips; Song mode would render silence", "playlist")
    for cause in project.silence_causes():
        add("warn", cause, "project")

    findings.sort(key=lambda f: f["level"] != "warn")
    return {
        "project": {
            "version": project.version,
            "tempo": _tempo(project),
            "ppq": project.ppq,
            "channels": len(chans),
            "patterns": len(pats),
            "clips": len(clips),
            "song_mode": project.song_mode,
        },
        "findings": findings,
        "ok": not any(f["level"] == "warn" for f in findings),
    }


def _open(path: str | Path) -> flp.Flp:
    try:
        return flp.Flp.open(path)
    except flp.FlpError as exc:
        raise flp.FlpError(f"{Path(path).name}: {exc}") from exc


def _has_playlist(project: flp.Flp) -> bool:
    return any(ev.id == flp.PLAYLIST for ev in project.events)


def _tempo(project: flp.Flp) -> float | None:
    return round(project.tempo, 3) if project.first(flp.TEMPO) else None


def _lists(**parts: list[Any]) -> dict[str, list[Any]]:
    return {key: value for key, value in parts.items() if value}


def _brief(i: int, facts: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {"i": i, **{k: facts[k] for k in keys}}


def _channels(project: flp.Flp) -> dict[int, dict[str, Any]]:
    spans = project._channel_spans()
    out: dict[int, dict[str, Any]] = {}
    for ch in project.channels():
        facts: dict[str, Any] = {
            "name": ch.name,
            "kind": ch.kind,
            "mixer": 0,
            "volume": None,
            "pan": None,
            "sample": "",
            "settings": b"",
        }
        s, e = spans[ch.iid]
        for ev in project.events[s:e]:
            if ev.id == flp.CHAN_ROUTE:
                facts["mixer"] = ev.data[0]
            elif ev.id == flp.CHAN_ROUTE_16:
                facts["mixer"] = struct.unpack("<H", ev.data)[0]
            elif ev.id == flp.CHAN_LEVELS and len(ev.data) >= 8:
                pan, volume = struct.unpack_from("<II", ev.data)
                facts["pan"] = round(pan / 6400 - 1, 3)
                facts["volume"] = round(volume / 12800, 3)
            elif ev.id == flp.SAMPLE_PATH:
                facts["sample"] = flp._text(ev.data)
            elif ev.id == flp.PLUGIN_PARAMS:
                facts["settings"] = ev.data
        out[ch.iid] = facts
    return out


def _channel_changes(before: dict[int, dict], after: dict[int, dict]) -> list[dict[str, Any]]:
    out = []
    for i in sorted(before.keys() & after.keys()):
        what: dict[str, Any] = {
            k: [before[i][k], after[i][k]] for k in CHANNEL_KEYS if before[i][k] != after[i][k]
        }
        if before[i]["settings"] != after[i]["settings"]:
            what["settings"] = "changed"
        if what:
            out.append({"i": i, "name": after[i]["name"], "what": what})
    return out


def _patterns(project: flp.Flp) -> dict[int, dict[str, Any]]:
    blocks = project._pattern_blocks()
    out: dict[int, dict[str, Any]] = {}
    for iid, info in project.patterns().items():
        data = b"".join(
            ev.data
            for s, e in blocks[iid]["notes"]
            for ev in project.events[s:e]
            if ev.id == flp.NOTES
        )
        out[iid] = {**info, "data": data}
    return out


def _pattern_changes(before: dict[int, dict], after: dict[int, dict]) -> list[dict[str, Any]]:
    out = []
    for i in sorted(before.keys() & after.keys()):
        x, y = before[i], after[i]
        what: dict[str, Any] = {}
        if x["name"] != y["name"]:
            what["name"] = [x["name"], y["name"]]
        if x["notes"] != y["notes"]:
            what["notes"] = [x["notes"], y["notes"]]
        elif x["data"] != y["data"]:
            what["edited"] = True
        if what:
            out.append({"i": i, "name": y["name"], "what": what})
    return out


def _note_channels(project: flp.Flp) -> set[int]:
    used: set[int] = set()
    for block in project._pattern_blocks().values():
        for s, e in block["notes"]:
            for ev in project.events[s:e]:
                if ev.id != flp.NOTES:
                    continue
                for k in range(0, len(ev.data) - flp.NOTE.size + 1, flp.NOTE.size):
                    used.add(flp.NOTE.unpack_from(ev.data, k)[2])
    return used


def _clips(project: flp.Flp) -> list[dict[str, int]]:
    return project.playlist_items() if _has_playlist(project) else []


def _clip_key(clip: dict[str, int]) -> tuple[tuple[str, Any], ...]:
    return tuple(sorted(clip.items()))


def _playlist_changes(before: flp.Flp, after: flp.Flp) -> dict[str, Any]:
    la, lb = _clips(before), _clips(after)
    out: dict[str, Any] = {}
    if len(la) != len(lb):
        out["clips"] = [len(la), len(lb)]
    elif Counter(map(_clip_key, la)) != Counter(map(_clip_key, lb)):
        out["edited"] = True
    if before.song_mode != after.song_mode:
        out["song_mode"] = [before.song_mode, after.song_mode]
    return out


def _markers(project: flp.Flp) -> list[tuple[int, str]]:
    if not _has_playlist(project):
        return []
    return [(m["position"], m["name"]) for m in project.markers()]


def _insert_default() -> dict[str, Any]:
    return {"name": "", "volume": 1.0, "pan": 0.0, "stereo": 0.0, "sends": {}, "effects": {}}


def _mixer(project: flp.Flp) -> dict[int, dict[str, Any]]:
    inserts: dict[int, dict[str, Any]] = {}
    for ins, ev in project.insert_names().items():
        inserts[ins] = {**_insert_default(), "name": flp._text(ev.data)}
    init = project.first(flp.INIT_EVENTS)
    data = init.data if init else b""
    base = project.mixer_ids()
    for off in range(0, len(data) - 11, 12):
        _, key, value = struct.unpack_from("<IIi", data, off)
        hi, lo = key >> 16, key & 0xFFFF
        if hi < base or (hi - base) % 0x40:
            continue
        slot = inserts.setdefault((hi - base) // 0x40, _insert_default())
        if lo == 0x1FC0:
            slot["volume"] = round(value / 12800, 3)
        elif lo == 0x1FC1:
            slot["pan"] = round(value / 6400, 3)
        elif lo == 0x1FC2:
            slot["stereo"] = round(-value / 64, 3)
        elif lo >= 0x2000:
            slot["sends"][lo - 0x2000] = round(value / 12800, 3)
    for ins in range(len(project._insert_blocks())):
        for slot_index, held in graft.slots(project, ins):
            name = next(flp._text(e.data) for e in held if e.id == flp.PLUGIN_NAME)
            state = b"".join(e.data for e in held if e.id == flp.PLUGIN_PARAMS)
            insert = inserts.setdefault(ins, _insert_default())
            insert["effects"][slot_index] = (name, state)
    return inserts


def _mixer_changes(before: dict[int, dict], after: dict[int, dict]) -> list[dict[str, Any]]:
    out = []
    for ins in sorted(before.keys() | after.keys()):
        x = before.get(ins, _insert_default())
        y = after.get(ins, _insert_default())
        what: dict[str, Any] = {k: [x[k], y[k]] for k in MIXER_KEYS if x[k] != y[k]}
        sends = {
            dst: [x["sends"].get(dst, 0.0), y["sends"].get(dst, 0.0)]
            for dst in sorted(x["sends"].keys() | y["sends"].keys())
            if x["sends"].get(dst, 0.0) != y["sends"].get(dst, 0.0)
        }
        if sends:
            what["sends"] = sends
        chains = [[name for name, _ in side["effects"].values()] for side in (x, y)]
        if chains[0] != chains[1]:
            what["effects"] = chains
        elif turned := [
            name
            for slot, (name, state) in y["effects"].items()
            if x["effects"].get(slot) != (name, state)
        ]:
            what["settings"] = turned
        if what:
            named = {"name": y["name"] or x["name"]} if y["name"] or x["name"] else {}
            out.append({"i": ins, **named, "what": what})
    return out
