"""Release packaging helpers: per-channel MIDI, YouTube chapters and MP3 with embedded cover.

Ported from the D:\\FL `senses_deliver.py` delivery packager so any score JSON (the same shape
`flp.build_from_score` reads) can be shipped with one call.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import zipfile
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

import mido

from fl_mcp import jobs, paths, wine
from fl_mcp.flp import Flp, _score_tempo, _seconds_at, _ticks
from fl_mcp.music import score as scores

_MIN_CHAPTER_S = 10.0  # YouTube ignores chapters shorter than 10 s
_MIN_CHAPTERS = 3
TICKS = 480  # to the beat, in the MIDI files


def write_midi(
    events: Sequence[Sequence[Any]],
    out_mid: str | Path,
    *,
    bpm: float = 120.0,
    tempo: Sequence[tuple[int, float]] = (),
) -> Path:
    """Write `[start_sec, dur_sec, pitch, vel]` events as a single-track Standard MIDI File.

    `tempo` adds (tick, bpm) changes, 480 ticks to the beat; they do not move the notes, which
    are placed by `bpm`."""
    return _save([_track([*_tempo(bpm, tempo), *_notes(events, bpm)])], out_mid)


def _tempo(bpm: float, changes: Sequence[tuple[int, float]]) -> list[tuple[int, int, Any]]:
    if not (math.isfinite(bpm) and bpm > 0):
        raise ValueError(f"bpm must be above 0, not {bpm}")
    return [
        (tick, -1, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(new)))
        for tick, new in [(0, bpm), *(c for c in changes if c[0] > 0)]
    ]


def _notes(
    events: Sequence[Sequence[Any]], bpm: float, channel: int = 0
) -> list[tuple[int, int, Any]]:
    ticks_per_sec = TICKS * bpm / 60.0
    msgs: list[tuple[int, int, Any]] = []
    for row in events:
        t, d, p, v = (*row[:3], row[3] if len(row) > 3 else 100)
        if not all(math.isfinite(float(x)) for x in (t, d, p, v)):
            raise ValueError(f"not an event of start, length, pitch and velocity: {row!r}")
        t0 = max(0, round(float(t) * ticks_per_sec))
        t1 = max(t0 + 20, round((float(t) + float(d)) * ticks_per_sec))
        note = max(0, min(127, int(float(p))))
        vel = max(1, min(127, round(float(v))))
        msgs.append((t0, 1, mido.Message("note_on", note=note, velocity=vel, channel=channel)))
        msgs.append((t1, 0, mido.Message("note_off", note=note, velocity=0, channel=channel)))
    return msgs


def _track(msgs: list[tuple[int, int, Any]], name: str = "") -> mido.MidiTrack:
    track = mido.MidiTrack([mido.MetaMessage("track_name", name=name)] if name else [])
    prev = 0
    for tick, _order, msg in sorted(msgs, key=lambda x: (x[0], x[1])):
        track.append(msg.copy(time=tick - prev))
        prev = tick
    return track


def _save(tracks: list[mido.MidiTrack], out_mid: str | Path) -> Path:
    out = Path(out_mid).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    mido.MidiFile(ticks_per_beat=TICKS, tracks=tracks, charset="utf-8").save(out)
    return out


def song_midi(project: str | Path, out_mid: str | Path) -> dict[str, Any]:
    """The arrangement of a `.flp` as one MIDI file with a track for every channel that plays,
    with its tempo, its time signatures and its markers. FL Studio is not needed."""
    song = Flp.open(Path(project).expanduser())
    if not song.song_mode or not any(it.get("pattern") for it in song.playlist_items()):
        raise ValueError(f"{Path(project).name} has no pattern in its playlist: nothing to write")
    at, names = song.current_arrangement(), {c.iid: c.name for c in song.channels()}
    head: list[tuple[int, int, Any]] = [
        (tick, 0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm)))
        for tick, bpm in song.tempo_steps(at)
    ]
    head += [
        (tick, 1, mido.MetaMessage("time_signature", numerator=beats, denominator=unit))
        for tick, beats, unit in song.signatures(at)
    ]
    head += [
        (m["position"], 2, mido.MetaMessage("marker", text=m["name"]))
        for m in song.markers(at)
        if m["name"] and m["flags"] != 8
    ]
    tracks, counts = [_track(head)], {}
    for iid, rows in song.song_notes().items():
        k = (len(tracks) - 1) % 15  # MIDI channels 1 to 16 without 10, which is for drums
        kind = {"channel": k + (k > 8)}
        msgs: list[tuple[int, int, Any]] = []
        for tick, length, key, velocity in rows:
            note = {**kind, "note": min(127, key)}
            hit = mido.Message("note_on", velocity=max(1, min(127, velocity)), **note)
            msgs += [(tick, 1, hit), (tick + length, 0, mido.Message("note_off", **note))]
        name = names.get(iid) or f"Channel {iid}"
        tracks.append(_track(msgs, name))
        counts[name if name not in counts else f"{name} ({iid})"] = len(rows)
    if not counts:
        why = "; ".join(song.silence_causes()) or "its patterns have no notes"
        raise ValueError(f"nothing that {Path(project).name} plays has notes: {why}")
    out = Path(out_mid).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    mido.MidiFile(ticks_per_beat=song.ppq, tracks=tracks, charset="utf-8").save(out)
    return {"midi": str(out), "tracks": counts}


def project_zip(project: str | Path, out_zip: str | Path) -> dict[str, Any]:
    """A `.flp` with the samples and SoundFonts it uses in one `.zip`, which FL Studio opens like
    a project on any computer. Files of FL's own library are named, not copied."""
    source = Path(project).expanduser()
    song = Flp.open(source)
    song.use_files_beside(source.parent)
    out = Path(out_zip).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    taken: dict[str, Path] = {}  # the name in the package -> the file
    missing: list[str] = []
    for _, ev, file in list(song._files()):
        here = wine.from_fl(file)
        if file.startswith("%"):
            continue
        if not here.is_file():
            missing.append(file)
            continue
        name, n = here.name, 1
        while taken.get(name.lower(), here) != here:
            n += 1
            name = f"{here.stem}-{n}{here.suffix}"
        taken[name.lower()] = here
        song._set_file(ev, name)  # FL looks for a bare name in the folder of the project
    names = {}
    part = out.with_name(f"{out.name}.part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr(f"{source.stem}.flp", song.dumps())
        for low, here in taken.items():
            names[low] = here.name if here.name.lower() == low else low
            package.write(here, names[low])
    paths.replace_whole(part, out)
    res: dict[str, Any] = {"zip": str(out), "files": len(taken), "bytes": out.stat().st_size}
    if missing:
        res["missing"] = list(dict.fromkeys(missing))
    return res


def export_channel_midis(
    channels: Mapping[str, Sequence[Sequence[Any]]],
    out_dir: str | Path,
    *,
    skip: Sequence[str] = (),
    combined: str | None = "FULL_SUITE",
    bpm: float = 120.0,
    tempo: Sequence[tuple[int, float]] = (),
) -> dict[str, str]:
    """One `.mid` per non-empty channel, and one with a track for each; returns name -> path.

    Channels whose names make the same file name get a number: Lead_1.mid, Lead_1_2.mid."""
    folder = Path(out_dir).expanduser()
    skipped = {s.lower() for s in skip}
    written: dict[str, str] = {}
    everything: list[mido.MidiTrack] = []
    taken = {combined.lower()} if combined else set()
    for name, events in channels.items():
        if not events or name.lower() in skipped:
            continue
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name) or "channel"
        stem, n = safe, 1
        while stem.lower() in taken:
            n += 1
            stem = f"{safe}_{n}"
        taken.add(stem.lower())
        written[name] = str(write_midi(events, folder / f"{stem}.mid", bpm=bpm, tempo=tempo))
        k = len(everything) % 15  # MIDI channels 1 to 16 without 10, which is for drums
        everything.append(_track(_notes(events, bpm, k + (k > 8)), name))
    if combined and everything:
        written[combined if combined not in written else f"{combined} (all channels)"] = str(
            _save([_track(_tempo(bpm, tempo)), *everything], folder / f"{combined}.mid")
        )
    return written


def _stamp(seconds: float) -> str:
    total = int(round(max(0.0, seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def youtube_chapters(
    sections: Sequence[Sequence[Any]], total_sec: float | None = None
) -> dict[str, Any]:
    """YouTube chapter list from `[[start_sec, title], ...]` that satisfies YouTube's rules.

    The first chapter is forced to 00:00, chapters shorter than 10 s merge into the previous
    one, and at least three chapters are needed (otherwise `valid` is false with `issues`).
    """
    if not all(math.isfinite(float(t)) for t, _ in sections):
        raise ValueError("a section starts at a time in seconds")
    ordered = sorted((max(0.0, float(t)), str(name)) for t, name in sections)
    issues: list[str] = []
    if not ordered:
        return {"text": "", "chapters": [], "valid": False, "issues": ["no sections"]}
    if ordered[0][0] > 0.5:
        if ordered[0][0] < _MIN_CHAPTER_S:
            issues.append(f"first chapter '{ordered[0][1]}' moved to 00:00")
            ordered[0] = (0.0, ordered[0][1])
        else:
            ordered.insert(0, (0.0, "Intro"))
            issues.append("first chapter moved to 00:00 (inserted 'Intro')")
    else:
        ordered[0] = (0.0, ordered[0][1])
    kept: list[tuple[float, str]] = []
    for idx, (t0, name) in enumerate(ordered):
        end = ordered[idx + 1][0] if idx + 1 < len(ordered) else total_sec
        if kept and end is not None and end - t0 < _MIN_CHAPTER_S:
            issues.append(f"'{name}' is shorter than 10 s: merged into '{kept[-1][1]}'")
            continue
        kept.append((t0, name))
    while len(kept) > 1 and kept[1][0] - kept[0][0] < _MIN_CHAPTER_S:
        issues.append(f"'{kept[0][1]}' is shorter than 10 s: '{kept[1][1]}' merged into it")
        kept.pop(1)
    if len(kept) < _MIN_CHAPTERS:
        issues.append(f"YouTube needs at least {_MIN_CHAPTERS} chapters (have {len(kept)})")
    text = "\n".join(f"{_stamp(t)} {name}" for t, name in kept)
    return {
        "text": text,
        "chapters": [[round(t, 2), name] for t, name in kept],
        "valid": len(kept) >= _MIN_CHAPTERS,
        "issues": issues,
    }


def build_mp3_cmd(
    ffmpeg: str,
    wav: str | Path,
    mp3: str | Path,
    *,
    cover: str | Path | None = None,
    title: str = "",
    artist: str = "",
    album: str = "",
    bitrate: str = "320k",
) -> list[str]:
    """ffmpeg argv: CBR MP3 with ID3v2.3 tags and (optionally) an attached cover picture."""
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav)]
    if cover is not None:
        cmd += ["-i", str(cover), "-map", "0:a:0", "-map", "1:v:0"]
    cmd += ["-c:a", "libmp3lame", "-b:a", bitrate]
    if cover is not None:
        cmd += ["-c:v", "mjpeg", "-disposition:v:0", "attached_pic"]
    cmd += ["-id3v2_version", "3"]
    for key, val in (("title", title), ("artist", artist), ("album", album)):
        if val:
            cmd += ["-metadata", f"{key}={val}"]
    cmd.append(str(mp3))
    return cmd


def encode_mp3(
    wav: str | Path,
    mp3: str | Path,
    *,
    cover: str | Path | None = None,
    title: str = "",
    artist: str = "",
    album: str = "",
    bitrate: str = "320k",
    ffmpeg: str | None = None,
) -> dict[str, Any]:
    """Encode `wav` to a tagged MP3 (cover art embedded when `cover` exists)."""
    ff = ffmpeg or shutil.which("ffmpeg")
    if not ff:
        raise ValueError("ffmpeg not found on PATH (required for MP3 encoding)")
    src = Path(wav).expanduser()
    if not src.is_file():
        raise ValueError(f"wav not found: {src}")
    art = Path(cover).expanduser() if cover else None
    if art is not None and not art.is_file():
        raise ValueError(f"cover image not found: {art}")
    out = Path(mp3).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f"{out.stem}.part.mp3")
    cmd = build_mp3_cmd(
        ff, src, part, cover=art, title=title, artist=artist, album=album, bitrate=bitrate
    )
    res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", check=False)
    if res.returncode != 0 or not part.is_file():
        part.unlink(missing_ok=True)  # an MP3 made before stays
        raise ValueError(f"ffmpeg MP3 encode failed (code {res.returncode}): {res.stderr[-300:]}")
    paths.replace_whole(part, out)
    return {"mp3": str(out), "bytes": out.stat().st_size, "cover": bool(art)}


def _placed(event: Sequence[Any], to_tick: Callable[[float], float], tick: float) -> list[Any]:
    start = float(event[0])
    begin, end = to_tick(start), to_tick(start + float(event[1]))
    return [begin * tick, (end - begin) * tick, *event[2:]]


def package(
    score: Mapping[str, Any],
    out_dir: str | Path,
    *,
    wav: str | Path | None = None,
    cover: str | Path | None = None,
    title: str = "",
    artist: str = "",
    album: str = "",
) -> dict[str, Any]:
    """Ship a score: per-channel MIDI, `chapters.txt`, and (with `wav`) a tagged MP3."""
    score = scores.written(score)
    scores.check(score)
    folder = Path(out_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    channels: dict[str, list[Any]] = {}
    skip: list[str] = []
    specs = score.get("channels") or []
    for key, spec in zip(scores.channel_keys(specs), specs, strict=True):
        channels[key] = list(spec.get("events") or [])
        if spec.get("kind") in ("wav", "sampler"):
            skip.append(key)
    bpm = 120.0 if score.get("tempo") is None else float(score["tempo"])
    total = max((float(e[0]) + float(e[1]) for evs in channels.values() for e in evs), default=None)
    sections = [[float(s[0]), s[1]] for s in score.get("sections") or []]
    seconds = scores.time_unit(score) == "seconds"
    tempo = _score_tempo(dict(score), bpm, TICKS, seconds)

    def in_beats(at: float) -> float:
        return at * TICKS

    to_tick = _ticks(tempo, TICKS) if seconds else in_beats
    if not seconds:
        sections = [[_seconds_at(tempo, at * TICKS, TICKS), name] for at, name in sections]
        if total is not None:
            total = _seconds_at(tempo, total * TICKS, TICKS)
    first = 60.0 / tempo[0][1] / TICKS  # write_midi counts in seconds of the first tempo
    placed = {key: [_placed(e, to_tick, first) for e in events] for key, events in channels.items()}
    midis = export_channel_midis(
        placed, folder / "MIDI", skip=skip, bpm=tempo[0][1], tempo=tempo[1:]
    )
    chapters = youtube_chapters(sections, total)
    chapters_file = folder / "chapters.txt"
    chapters_file.write_text(chapters["text"] + "\n", encoding="utf-8")
    result: dict[str, Any] = {
        "dir": str(folder),
        "tempo": bpm,
        "midi": midis,
        "chapters_file": str(chapters_file),
        "chapters_valid": chapters["valid"],
        "chapter_issues": chapters["issues"],
    }
    if wav is not None:
        result["mp3"] = encode_mp3(
            wav,
            folder / f"{Path(wav).stem}.mp3",
            cover=cover,
            title=title,
            artist=artist,
            album=album,
        )
    return result


PARTS = ("master", "stems", "loop", "midi", "project")


def pack(
    project: str | Path,
    out_dir: str | Path,
    parts: Collection[str] = (),
    *,
    target: float | None = None,
    ceiling: float = -1.0,
    popen: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Everything a release needs from a saved project, in one new folder: the mix as WAV, FLAC
    and MP3, what was measured on each, and a checksum of every file. `parts` adds stems, a loop,
    the MIDI, the project with its samples, and `master` brings the mix to `target` first."""
    source = Path(project).expanduser().resolve()
    folder = paths.unused(Path(out_dir).expanduser() / f"{source.stem} delivery")
    folder.mkdir(parents=True)
    try:
        return _fill(source, folder, parts, target=target, ceiling=ceiling, popen=popen)
    except BaseException:  # a half-made folder would be copied by the next try under a new name
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _fill(
    source: Path,
    folder: Path,
    parts: Collection[str],
    *,
    target: float | None,
    ceiling: float,
    popen: Callable[..., Any] | None,
) -> dict[str, Any]:
    from fl_mcp import audio, finish, render

    if "loop" in parts and not Flp.open(source).loop_end():
        raise ValueError("no loop: the project is in pattern mode or its playlist is empty")
    out: dict[str, Any] = {"dir": str(folder)}
    mix = folder / f"{source.stem}.wav"
    stems: list[str] = []
    if "master" in parts:
        goal = audio.STREAMING_LUFS if target is None else target
        done = finish.master(source, goal, ceiling, out_dir=folder / "Master", popen=popen)
        out["master"] = {k: done[k] for k in ("reached", "passes", "notes") if k in done}
        paths.replace_whole(Path(done["audio"]), mix)
    if "master" not in parts or "stems" in parts:
        jobs.part(0, 1, "mix and stems" if "stems" in parts else "")
        made = render.render(
            source,
            "wav",
            out_dir=folder / "Stems" if "stems" in parts else folder,
            split_mixer="stems" in parts,
            always_copy=True,
            popen=popen,
        )
        out["warnings"] = made.get("warnings", [])
        stems, whole = made.get("stems", []), Path(made["audio"])
        if "master" in parts:
            whole.unlink()
        elif whole != mix:
            paths.replace_whole(whole, mix)
    if "loop" in parts:
        looped = finish.loop_of(source, [mix, *stems], folder / "Loop")
        out["loop"] = {k: v for k, v in looped.items() if k not in ("audio", "stems")}
    jobs.part(0, 1)
    jobs.say("measuring and encoding", 0.95)
    out["files"] = {"wav": audio.report(mix, target, ceiling)}
    sound, rate = audio.load(mix)
    _, signal, sf = audio._libs()
    flac, mp3 = mix.with_suffix(".flac"), mix.with_suffix(".mp3")
    peak = float(abs(sound).max())
    if peak > 1:  # a WAV of 32-bit float holds what the others would clip
        out["warnings"] = [
            *out.get("warnings", []),
            f"the mix is {20 * math.log10(peak):.1f} dB over full scale: it clips in the FLAC and "
            "the MP3, so master it first",
        ]
    sf.write(str(flac), sound, rate, subtype="PCM_24")
    if shutil.which("ffmpeg"):
        encode_mp3(mix, mp3, title=source.stem)
    else:
        if rate > 48000:  # more than an MP3 can hold
            fits = 48000 if rate % 44100 else 44100
            g = math.gcd(rate, fits)
            sound, rate = signal.resample_poly(sound, fits // g, rate // g, axis=0), fits
        sf.write(str(mp3), sound, rate, format="MP3", subtype="MPEG_LAYER_III")
    for kind, file in (("flac", flac), ("mp3", mp3)):
        whole_report = audio.report(file, target, ceiling)
        out["files"][kind] = {k: whole_report[k] for k in ("lufs_i", "true_peak_db", "dur_s")}
    song = Flp.open(source)
    if "midi" in parts:
        try:
            out["midi"] = song_midi(source, folder / f"{source.stem}.mid")["tracks"]
        except ValueError as exc:  # a song of audio clips has none
            out["midi"] = str(exc)
    if "project" in parts:
        out["project"] = project_zip(source, folder / f"{source.stem} project.zip")
    at = song.current_arrangement()
    steps = song.tempo_steps(at)
    marks = [
        [_seconds_at(steps, m["position"], song.ppq), m["name"]]
        for m in song.markers(at)
        if m["name"] and m["flags"] != 8
    ]
    chapters = youtube_chapters(marks, len(sound) / rate)
    if chapters["valid"]:
        (folder / "chapters.txt").write_text(chapters["text"] + "\n", encoding="utf-8")
    report = {k: v for k, v in out.items() if k != "dir"}
    (folder / "measurements.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    sums = []
    for file in sorted(f for f in folder.rglob("*") if f.is_file()):
        with open(file, "rb") as fh:
            digest = hashlib.sha256()
            while block := fh.read(1 << 20):
                digest.update(block)
        sums.append(f"{digest.hexdigest()}  {file.relative_to(folder).as_posix()}")
    (folder / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    first = out["files"]["wav"]
    out["files"]["wav"] = {
        k: first.get(k) for k in ("lufs_i", "true_peak_db", "crest_db", "dur_s", "advice", "gates")
    }
    out["contents"] = [line.split("  ", 1)[1] for line in sums]
    if not out.get("warnings"):
        out.pop("warnings", None)
    return out
