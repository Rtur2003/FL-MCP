"""Sounds and a first mix for a plan: a song that can be played as soon as it is written.

A plan is notes, levels in words and numbers, and a wish for every sound. This finds each part a
sound (a kit of the user's samples, FL Studio's own instruments by how they were heard, risers,
impacts and an 808 made here), gives it a mixer insert of its own at the level the plan asks for,
and writes the EQ, the shared reverb and echo, the ducking under the kick and the sections.
"""

import copy
import itertools
import math
import re
from pathlib import Path
from typing import Any

from fl_mcp import audio, flp, graft, library, oneshot, paths, samplefile, vocal, voices
from fl_mcp.music.genres import CREST, GENRES, UNSUNG, peak_shift
from fl_mcp.music.plan import Part, Plan

SAMPLER_DB = -8.2  # what a Sampler takes off a file at its default level, rendered and measured
TRIAD_DB = 5.0  # a chord against one of its notes
# where all notes start at one phase; rendered, two presets of each: 8.8, 9.2, 8.2 and 8.0
_TRIAD_DB = {"Fruity DX10": 8.5, "SimSynth": 8.5}
DUCKED = ("bass", "chords", "pad", "lead", "arp")
_EQ = {0: "low_shelf", 1: "peak", 2: "high_shelf"}
# dB that the EQ, the pan, the sends and notes that overlap add to the peak of a part: the medians
# of the stems of ten rendered songs against one note with nothing on it
_ADDS = {"kick": 0.3, "snare": 0.7, "clap": 0.5, "hat": 3.0, "ohat": 1.6, "perc": 2.0,
         "bass": 3.2, "chords": 0.3, "lead": 3.4, "arp": 1.9}  # fmt: skip
_NEW = 10000 / 12800  # the volume a new channel has, and how far that is under its end
_NEW_DB = 20 * math.log10((11**_NEW - 1) / 10)
# how spiky a whole part of these is, whatever one held note of its sound is
_CRESTS = {"bass": 8.0, "chords": 10.0, "pad": 9.0, "arp": 9.5}
_CLAP_CREST = 15.0  # the most a clap keeps in its reverb
_ROOM = 2.0  # dB that all parts stay under their level, so that the sum does not clip
_MADE_DB = -1.0  # the peak of every sound of `oneshot`
_PRESET_DB = -13.0  # a preset nobody measured: about what most of FL's own peak at
_HIGHEST, _GIVES = 5.0, 6.0  # dB: a fader's end, and what the others give for a quiet sound
_ROOT = 29  # F1: in the middle of what an 808 plays
_CUT_GROUP = 90
_DRUMS = {"ohat": "open", "perc": "shaker"} | {r: r for r in ("kick", "snare", "clap", "hat")}
_LONG_REVERB = ("ambient", "cinematic", "trance", "melodic_techno")


def fx_parts(plan: Plan) -> tuple[Plan, dict[str, str]]:
    """The plan with its `fx` part taken apart, a role for every sound it needs, and a file for
    each: a riser as long as its note that ends with it, an impact and a downlifter."""
    out, sounds = copy.deepcopy(plan), {}
    beat = 60 / plan.bpm
    folder = paths.data_dir() / "samples" / "made"
    for pat in out.patterns:
        part = pat.parts.pop("fx", None)
        for e in part.events if part else ():
            if e.t + e.d >= pat.bars * 4 - 0.01 and e.d > 2:
                role, make = f"riser {e.d:g}", f"riser seconds={e.d * beat:.3f}"
            elif e.d <= 2:
                role, make = "impact", "impact"
            else:
                role, make = "downlifter", f"downlifter seconds={e.d * beat:.3f}"
            if role not in sounds:
                sounds[role] = _made(f"{make} seed={plan.seed}", folder)
                out.mix[role] = copy.deepcopy(plan.mix["fx"])
            pat.parts.setdefault(role, Part(role, False)).events.append(e)
    out.roles = [r for r in out.roles if r != "fx"] + list(sounds)
    return out, sounds


def _made(what: str, folder: Path) -> str:
    """A sound of `oneshot`, once: the same settings are the same sound."""
    file = folder / f"{re.sub(r'[ =]+', '-', what)}.wav"
    if not file.is_file():
        Path(oneshot.run(f"make {what}", None, folder)["file"]).replace(file)
    return str(file)


def _wants_808(plan: Plan) -> bool:
    text = GENRES[plan.genre].sounds.get("bass", "") if plan.genre in GENRES else ""
    first = re.split(r",| or ", text)[0]
    return re.search(r"\b808\b|\bsub\b|sine|log drum", first) is not None


def choose(plan: Plan, missing: list[str]) -> dict[str, dict[str, Any]]:
    """role -> `{"path", "from", "peak_db"}` for the parts that have no channel yet. `peak_db` is
    that of one note at velocity 100 with nothing on it, `crest` how far that is over its
    loudness."""
    out: dict[str, dict[str, Any]] = {}
    drums = [r for r in missing if r in library.DRUMS]
    try:
        kit = library.pick_kit(plan.genre, drums, seed=plan.seed) if drums else {}
    except ValueError:  # nobody has looked for samples on this computer yet
        kit = {}
    made = paths.data_dir() / "samples" / "made"
    for role in drums:
        if role in kit:
            out[role] = {"path": kit[role]["p"], "from": Path(kit[role]["p"]).stem}
        else:
            out[role] = {"path": _made(f"{_DRUMS[role]} seed={plan.seed}", made),
                         "from": "made here", "peak_db": _MADE_DB + SAMPLER_DB}  # fmt: skip
    if "bass" in missing and _wants_808(plan):
        file = _made(f"808 hz={440 * 2 ** ((_ROOT - 69) / 12):.2f} decay=1.1", made)
        out["bass"] = {
            "path": file,
            "from": "808 made here",
            "root": _ROOT,
        }
    tonal = [r for r in missing if r in voices.TONAL and r not in out]
    for role, voice in voices.pick(plan.genre, tonal, plan.seed).items():
        out[role] = {"path": voice["path"], "from": voice["name"], **_heard(role, voice)}
    for role, row in out.items():
        if "peak_db" not in row:
            row["peak_db"] = _peak_db(row["path"]) + SAMPLER_DB
        if role in library.DRUMS:
            row["crest"] = _crest(row["path"])
    return out


def _heard(role: str, voice: dict[str, Any]) -> dict[str, Any]:
    """What the table of presets says about one, for this part."""
    peak = voice["low_peak"] if role == "bass" else voice["peak"]
    return {
        "peak_db": peak,
        "crest": peak - voice["loud"],
        "tail": voice["tail"],
        "shift": -(voice["off"] or 0),
    }


def _named(role: str, path: str) -> dict[str, Any]:
    """The same for a sound that the user named."""
    row = {"path": path, "from": Path(path).stem}
    if Path(path).suffix.lower() in library.SAMPLE_EXT:
        crest = _crest(path) if role in library.DRUMS else None
        return row | {"peak_db": _peak_db(path) + SAMPLER_DB, "crest": crest}
    voice = voices.known(path)
    return row | ({"peak_db": _PRESET_DB} if voice is None else _heard(role, voice))


def _echo() -> Path | None:
    """FL Studio's own echo for a send: only the repeats, in time with the song."""
    at = Path("Plugin presets") / "Effects" / "Fruity Delay 2" / "Default (send).fst"
    files = [d / rel / at for d in paths.fl_install_dirs() for rel in library._PATCHES]
    return next((f for f in files if f.is_file()), None)


def _crest(file: str) -> float | None:
    """How far the peak of a drum is over its loudness, None for what cannot be read."""
    try:
        x, fs = samplefile.load(file, 1.0)
        return audio.crest(audio._libs()[0].pad(x, ((0, max(0, fs - len(x))), (0, 0))), fs)
    except (ImportError, OSError, RuntimeError, ValueError):
        return None


def _peak_db(file: str) -> float:
    return (library.analyze(file) or {"peak_db": -1.0})["peak_db"]


def shifted(plan: Plan, chosen: dict[str, dict[str, Any]]) -> Plan:
    """A preset that sounds an octave away from the key gets its notes an octave the other way."""
    out = copy.deepcopy(plan)
    for role, row in chosen.items():
        for pat in out.patterns if row.get("shift") else ():
            for e in pat.parts[role].events if role in pat.parts else ():
                e.p = max(0, min(127, e.p + row["shift"]))
    return out


def _loudest(plan: Plan, role: str) -> tuple[int, int]:
    """(highest velocity, most notes at a time) of a part."""
    events = [e for p in plan.patterns if role in p.parts for e in p.parts[role].events]
    starts: dict[tuple[int, float], int] = {}
    for n, p in enumerate(plan.patterns):
        for e in p.parts[role].events if role in p.parts else ():
            starts[n, round(e.t, 2)] = starts.get((n, round(e.t, 2)), 0) + 1
    return max((e.v for e in events), default=100), max(starts.values(), default=1)


def _gain(plan: Plan, role: str, sound: dict[str, Any], sung: bool) -> float:
    """dB that bring a part with this sound to the level of its role."""
    velocity, voices_ = _loudest(plan, role)
    peak = sound["peak_db"] + flp.velocity_gain_db(velocity) + _ADDS.get(role, 0.0)
    if voices_ > 1 and role not in library.DRUMS:
        plugin = _TRIAD_DB.keys() & set(Path(sound.get("path") or "").parts)
        peak += _TRIAD_DB[plugin.pop()] if plugin else TRIAD_DB
    if role == "arp":  # notes that ring on add up, more or less
        peak += 5 * math.log10(1 + sound.get("tail", 0.0) / 0.12)
    crest = _CRESTS.get(role, sound.get("crest"))
    if crest is not None:
        if role == "clap":
            crest = min(crest, _CLAP_CREST)
        peak -= peak_shift(crest - CREST[role])
    return plan.mix[role].peak_db + (0.0 if sung else UNSUNG.get(role, 0.0)) - _ROOM - peak


def dress(
    song: flp.Flp,
    plan: Plan,
    created: dict[str, dict[str, Any]],
    chosen: dict[str, dict[str, Any]],
    sung: bool = False,
    begins: float = 0.0,
) -> dict[str, Any]:
    """Levels, EQ, sends and ducking for the channels that `flp.build` made; with a voice in the
    song (`sung`) the chords leave room for it. The plan `begins` at that beat of the project."""
    last, taken = max(row["insert"] for row in created.values()), song._taken_inserts()
    buses: dict[str, int] = {}
    echo = _echo()
    for name, what in (("Reverb", "reverb_db"), ("Echo", "delay_db")):
        wanted = any(getattr(plan.mix[r], what) is not None for r in created if r in plan.mix)
        if wanted and (echo or what != "delay_db"):
            last = next(n for n in itertools.count(last + 1) if n not in taken)
            song.add_inserts(last)
            song.rename_insert(last, name)
            buses[what] = last
    if "reverb_db" in buses:
        song.patch_fruity_reeverb2(
            insert=buses["reverb_db"],
            lowcut_hz=250,
            highcut_hz=9000,
            decay_s=3.2 if plan.genre in _LONG_REVERB else 1.6,
            predelay_ms=20,
            send_bus=True,
        )
    if "delay_db" in buses:
        graft.effects(song, buses["delay_db"], str(echo), graft.Donors())
    levels = {}
    wanted = {r: _gain(plan, r, chosen[r], sung) for r in created if r in plan.mix}
    # a sound too quiet for its fader gets the rest of its channel's volume first
    knobs = {}
    for role in wanted:
        if (more := min(-_NEW_DB, wanted[role] - _HIGHEST)) > 0:
            wanted[role] -= more
            knobs[role] = flp.fader_position(_NEW_DB + more)
            song.set_channel_level(created[role]["iid"], knobs[role])
    # a sound too quiet for its fader takes the others down with it, so that the balance stays
    short = max(0.0, min(_GIVES, max(wanted.values(), default=0.0) - _HIGHEST))
    for role, row in created.items():
        mix = plan.mix.get(role)
        if mix is None:
            continue
        gain = max(-30.0, min(_HIGHEST, wanted[role] - short))
        levels[role] = round(gain, 1)
        sends = {
            bus: flp.fader_position(getattr(mix, what))
            for what, bus in buses.items()
            if getattr(mix, what) is not None
        }
        song.set_insert(row["insert"], gain_db=gain, sends=sends)
        bands: list[dict[str, Any]] = []
        if mix.hpf_hz:
            bands.append({"hz": mix.hpf_hz, "type": "high_pass"})
        bands += [{"hz": hz, "db": db, "type": _EQ[int(band)]} for band, hz, db in mix.eq if db]
        if sung and role in ("chords", "pad", "arp"):
            bands.append(vocal.ROOM)
        if bands:
            song.set_insert_eq(row["insert"], bands[: flp.EQ2_BANDS])
        if "root" in chosen[role]:
            song.tune_sampler(row["iid"], chosen[role]["root"], _CUT_GROUP)
    out: dict[str, Any] = {"gain_db": levels}
    if buses:
        out["buses"] = {"Reverb" if k == "reverb_db" else "Echo": n for k, n in buses.items()}
    if ducked := duck(song, plan, created, knobs, begins):
        out["ducked"] = ducked
    return out


def kicks(plan: Plan) -> list[float]:
    """The beat of every kick of the song."""
    out = set()
    for clip in plan.clips:
        pat = plan.patterns[clip.pattern]
        length = pat.bars * 4.0
        for e in pat.parts["kick"].events if "kick" in pat.parts else ():
            at = e.t
            while at < clip.bars * 4 - 1e-6:
                out.add(round(clip.bar * 4 + at, 4))
                at += length
    return sorted(out)


def duck(
    song: flp.Flp,
    plan: Plan,
    created: dict[str, dict[str, Any]],
    knobs: dict[str, float] | None = None,
    begins: float = 0.0,
) -> dict[str, float]:
    """Turn a part down at every kick, by the plan's depth, and let it back up in half a beat, or
    in a quarter where it only gives way. It moves the channel, so that the mixer fader stays free
    for the mix. `knobs` are the channel volumes that are not at the one of a new channel."""
    at = [begins + beat for beat in kicks(plan)]
    lanes: dict[int, list[tuple[int, int]]] = {}
    out = {}
    pumps = min((plan.mix[r].sidechain_db for r in DUCKED if r in plan.mix), default=0.0) <= -3
    for role in DUCKED:
        depth = plan.mix[role].sidechain_db if role in plan.mix else 0.0
        if role not in created or not depth or not at or "kick" not in created:
            continue
        rid, raw = flp.automation_target(f"channel:{created[role]['iid']}:vol")
        full = (knobs or {}).get(role, _NEW)
        base = 20 * math.log10((11**full - 1) / 10)
        long = 0.5 if pumps else 0.25
        points: dict[int, int] = {0: raw(full)}
        for n, beat in enumerate(at):
            end = at[n + 1] if n + 1 < len(at) else math.inf
            for share, part in ((1.0, 0.0), (0.72, 0.25), (0.4, 0.5), (0.15, 0.75), (0.0, 1.0)):
                step = part * long
                if beat + step < end - 1e-6:
                    level = flp.fader_position(base + depth * share)
                    points[round((beat + step) * song.ppq)] = raw(level)
        lanes[rid] = sorted(points.items())
        out[role] = depth
    if lanes:
        song.set_automation(lanes)
    return out


def _begins(song: flp.Flp, plan: Plan, clips: int) -> float:
    """The beat of the project at which the plan starts: after what its template had. The clips
    of the plan are the last ones of the playlist."""
    new = song.playlist_items()[-clips:] if clips else []
    if not new:
        return 0.0
    return min(it["position"] for it in new) / song.ppq - 4 * min(c.bar for c in plan.clips)


def export(
    plan: Plan,
    out: Path,
    given: dict[str, str] | None = None,
    template: Path | None = None,
    override: dict[str, int] | None = None,
    playlist: str = "append",
    voice: str | None = None,
) -> dict[str, Any]:
    """A project for the plan: on FL's empty one with every part, or on `template` with the parts
    that it has no channel for. `given` are the sounds the user named, `voice` a recording that
    the song goes around."""
    from fl_mcp import audition
    from fl_mcp.produce import detect_roles

    given, have = given or {}, dict(override or {})
    base = template or audition.stage()
    if template:
        have = {**detect_roles([c.name for c in flp.Flp.open(template).channels()])[0], **have}
    parts, sounds = (plan, {}) if "fx" in have or "fx" in given else fx_parts(plan)
    chosen = choose(
        parts, [r for r in parts.roles if r not in given and r not in sounds and r not in have]
    )
    for role, path in {**sounds, **given}.items():
        if role in sounds:
            chosen[role] = {"path": path, "from": "made here", "peak_db": _MADE_DB + SAMPLER_DB}
        else:
            chosen[role] = _named(role, path)
    parts = shifted(parts, chosen)
    files = {r: row["path"] for r, row in chosen.items()}
    report = flp.build(
        base,
        parts,
        out,
        override,
        playlist if template else "replace",
        files or None,
        blank=template is None,
    )
    song = flp.Flp.parse(Path(out).read_bytes())
    begins = _begins(song, parts, report["clips"])
    if report["created"]:
        report["mix"] = dress(song, parts, report["created"], chosen, voice is not None, begins)
        report["instruments"] = {r: row["from"] for r, row in chosen.items()}
    if voice:
        buses = report.get("mix", {}).get("buses", {})
        report["vocal"] = vocal.place(song, plan, voice, buses, begins)
    if not template:
        song.set_end_marker(round(plan.bars * 4 * song.ppq), create=True)
        for section in plan.sections:
            song.add_marker(round(section.bar * 4 * song.ppq), section.name)
        report.pop("unmatched_channels")
    Path(out).write_bytes(song.dumps())
    plugins = {row["from"].split("/")[0] for row in chosen.values()}
    if larger := sorted(p for p in plugins if voices.PLUGINS.get(p, "every edition")[0] == "P"):
        report["edition"] = f"{' and '.join(larger)} came with the Producer Edition and up"
    return report
