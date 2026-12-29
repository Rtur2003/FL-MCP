"""Reference scores: turn a MIDI file into a score, and measure how detailed a score is.

A score is the dict `flp.build_from_score` takes. `describe_score` reports, per part, what a
reader of sheet music would look at (range, dynamics, rhythm, texture) and lists where the
score is still schematic, so a written score can be held against a reference piece.
"""

import io
import statistics
from pathlib import Path
from typing import Any

from fl_mcp import paths
from fl_mcp.music import score as scores

GRID = 0.25  # a 1/16 note in beats
ON_GRID = 1 / 96  # starts closer than this to the grid count as quantized


def _read_midi(path: str | Path) -> Any:
    import mido

    raw = paths.read_whole(path)
    try:
        mid = mido.MidiFile(file=io.BytesIO(raw), clip=True)
    except (OSError, EOFError, ValueError, LookupError, mido.KeySignatureError) as exc:
        why = "it ends too early" if isinstance(exc, EOFError) else exc
        raise ValueError(f"{Path(path).name} is damaged or no MIDI file: {why}") from None
    if mid.ticks_per_beat <= 0:
        raise ValueError(f"{Path(path).name} counts in film frames, not in beats")
    return mid


def _track_name(name: str) -> str:
    """mido reads names as Latin-1, and most programs write UTF-8."""
    try:
        return name.encode("latin-1").decode("utf-8").strip()
    except UnicodeError:
        return name.strip()


def score_from_midi(path: str | Path) -> dict[str, Any]:
    """Read a Standard MIDI File as a score in beats, one channel per track and MIDI channel. FL's
    instruments know no pedal, so a note under a held one (CC 64) lasts until it is let go or
    the key is struck again.

    The channels carry notes, the General MIDI program and a drums flag, but no sound source:
    add `sf2` or `wav` to each before building a project."""
    import mido

    mid = _read_midi(path)
    tpb = mid.ticks_per_beat
    tempos: list[tuple[float, float]] = []
    sigs: list[list[float]] = []
    parts: dict[tuple[int, int], dict[str, Any]] = {}
    names: dict[int, str] = {}
    for ti, track in enumerate(mid.tracks):
        tick = 0
        held: dict[tuple[int, int], list[tuple[int, int]]] = {}
        rings: dict[tuple[int, int], list[tuple[int, int]]] = {}  # let go, but the pedal is down
        pedals: set[int] = set()

        def end(key: tuple[int, int], start: int, vel: int, at: int, ti: int = ti) -> None:
            parts.setdefault((ti, key[0]), {"events": []})["events"].append(
                [round(start / tpb, 4), round(max(1, at - start) / tpb, 4), key[1], vel]
            )

        for msg in track:
            tick += msg.time
            if msg.type == "track_name":
                names.setdefault(ti, _track_name(msg.name))
            elif msg.type == "set_tempo" and msg.tempo:
                tempos.append((tick / tpb, round(mido.tempo2bpm(msg.tempo), 3)))
            elif msg.type == "time_signature" and msg.numerator:
                sigs.append([round(tick / tpb, 4), msg.numerator, msg.denominator])
            elif msg.type == "program_change":
                parts.setdefault((ti, msg.channel), {"events": []})["program"] = msg.program
            elif msg.type == "control_change" and msg.control == 64:
                if msg.value >= 64:
                    pedals.add(msg.channel)
                    continue
                pedals.discard(msg.channel)
                for key in [k for k in rings if k[0] == msg.channel]:
                    for start, vel in rings.pop(key):
                        end(key, start, vel, tick)
            elif msg.type == "note_on" and msg.velocity > 0:
                key = (msg.channel, msg.note)
                for start, vel in rings.pop(key, ()):
                    end(key, start, vel, tick)
                held.setdefault(key, []).append((tick, msg.velocity))
            elif msg.type in ("note_on", "note_off") and held.get((msg.channel, msg.note)):
                key = (msg.channel, msg.note)
                note = held[key].pop(0)
                if msg.channel in pedals and msg.channel != 9:
                    rings.setdefault(key, []).append(note)
                else:
                    end(key, *note, tick)
        for left in (held, rings):  # never let go: they sound to the track's end
            for key, starts in left.items():
                for start, vel in starts:
                    end(key, start, vel, tick)
    channels = []
    for (ti, ch), part in sorted(parts.items()):
        if not part["events"]:
            continue
        shared = sum(1 for key in parts if key[0] == ti and parts[key]["events"]) > 1
        name = names.get(ti) or f"Track {ti + 1}"
        channels.append(
            {
                "id": f"t{ti + 1}c{ch + 1}",
                "name": f"{name} ch{ch + 1}" if shared else name,
                "program": part.get("program", 0),
                "drums": ch == 9,
                "events": sorted(part["events"]),
            }
        )
    tempos.sort()
    score: dict[str, Any] = {
        "source": Path(path).name,
        "tempo": tempos[0][1] if tempos else 120.0,
        "time_unit": "beats",
        "channels": channels,
    }
    if len({bpm for _, bpm in tempos}) > 1:
        score["tempo_map"] = [[round(t, 4), bpm] for t, bpm in tempos]
    if sigs:
        score["time_signatures"] = sorted(sigs)
    return score


def _polyphony(events: list[list[float]]) -> int:
    edges = sorted(
        [(e[0], 1) for e in events] + [(e[0] + e[1], -1) for e in events],
        key=lambda x: (x[0], x[1]),
    )
    now = peak = 0
    for _, step in edges:
        now += step
        peak = max(peak, now)
    return peak


def describe_score(score: dict[str, Any]) -> dict[str, Any]:
    """Measure a score part by part and list what keeps it from being a detailed arrangement."""
    bpm = float(score.get("tempo") or 120.0)
    per_beat = bpm / 60.0 if scores.time_unit(score) == "seconds" else 1.0
    sig = (score.get("time_signatures") or [[0, 4, 4]])[0]
    bar = 4.0 * float(sig[1]) / float(sig[2])
    parts, notes_on, end = [], [], 0.0
    for idx, ch in enumerate(score.get("channels") or []):
        events = [
            [
                float(e[0]) * per_beat,
                float(e[1]) * per_beat,
                int(e[2]),
                int(float(e[3])) if len(e) > 3 else 100,
            ]
            for e in ch.get("events") or []
        ]
        name = str(ch.get("name") or ch.get("id") or f"ch{idx}")
        if not events:
            parts.append({"name": name, "notes": 0})
            continue
        vels = [e[3] for e in events]
        off = sum(1 for e in events if abs(e[0] / GRID - round(e[0] / GRID)) * GRID > ON_GRID)
        end = max(end, max(e[0] + e[1] for e in events))
        part = {
            "name": name,
            "notes": len(events),
            "range": [min(e[2] for e in events), max(e[2] for e in events)],
            "velocity": [min(vels), round(statistics.fmean(vels)), max(vels)],
            "velocity_spread": round(statistics.pstdev(vels), 1),
            "off_grid": round(off / len(events), 2),
            "polyphony": _polyphony(events),
            "bars": len({int(e[0] // bar) for e in events}),
        }
        parts.append(part)
        if part["notes"] >= 8 and part["velocity_spread"] < 4:
            notes_on.append(
                f"{name}: velocity is flat (spread {part['velocity_spread']}); "
                "write accents and ghost notes"
            )
    bars = int(-(-end // bar)) if end else 0
    sections = score.get("sections") or []
    automation = [str(a.get("target")) for a in score.get("automation") or []]
    timed = [p for p in parts if p["notes"] >= 16]
    if timed and all(p["off_grid"] == 0 for p in timed):
        notes_on.append("every part sits on the 1/16 grid; add swing or micro-timing where it fits")
    if bars >= 16 and len(sections) < 2:
        notes_on.append(f"one section over {bars} bars; mark the form with `sections`")
    if bars >= 8 and not automation:
        notes_on.append("no automation; move a level, pan, filter or tempo at the section changes")
    if len(parts) > 1 and not score.get("inserts"):
        notes_on.append("no mixer levels; set `inserts` so the balance is part of the score")
    return {
        "tempo": bpm,
        "bars": bars,
        "sections": [s[1] for s in sections],
        "tempo_points": len(score.get("tempo_map") or []),
        "automation": automation,
        "parts": parts,
        "detail": notes_on,
    }


def inspect_score(path: str | Path, out_dir: Path | None = None) -> dict[str, Any]:
    """Describe a score `.json` or a MIDI file; a MIDI file is also saved as a score `.json`."""
    import json

    src = Path(path).expanduser()
    if src.suffix.lower() in (".mid", ".midi"):
        score = score_from_midi(src)
        report = describe_score(score)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            saved = out_dir / f"{src.stem}.score.json"
            saved.write_text(json.dumps(score), encoding="utf-8")
            report["score"] = str(saved)
        return report
    score = paths.read_json(src)
    if not isinstance(score, dict):
        raise ValueError("score json must be an object with a 'channels' list")
    score = scores.written(score)
    ignored = scores.check(score)
    return {**describe_score(score), **({"ignored": ignored} if ignored else {})}
