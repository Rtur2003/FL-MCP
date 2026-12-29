"""Mix a saved project without an open FL Studio: every mixer track is rendered alone, brought to
the level its role has in a mix, and cut where it hides another one. Then all of it is rendered
again and measured, so that what the answer says is what the file has.

The project itself is never changed; the mix is a copy."""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fl_mcp import audio, finish, flp, graft, jobs, masking, paths, produce, render, units
from fl_mcp.flp import Flp
from fl_mcp.music import GENRES
from fl_mcp.music.genres import BASE_MIX, CREST, UNSUNG, peak_shift

PASSES = 3
CLOSE = 0.5  # dB beside its target that is not worth another render
FARTHEST = 18.0  # dB that a fader is moved at most
HEADROOM = -3.0  # dBFS peak of all tracks together, before the effects on the master
HIGHEST = 5.5  # dB, the end of a mixer fader
GIVES = 6.0  # dB that all others go down at most for a track whose fader ends too soon
DEEPEST = -4.0  # dB of one cut that nobody asked for
WORTH = 1.5  # points of the masking index that the cuts of a mix have to win together
PREDICTION_CHECK = 0.5  # dB that a re-rendered stem may be off its prediction, else all are
_FADER = 0x1FC0
# Who keeps a place in the spectrum when two want it: what carries the song before what fills it
_FRONT = ("vocal", "lead", "kick", "snare", "bass", "clap")
_TUNES = ("vocal", "lead", "bass", "chords", "pad", "arp")
# Names of tracks that no plan has a part for, and the part they stand beside in a mix
_BESIDE = (
    ("vocal", r"vocal|\b(vox|voice|vokal|voc|ses|soz|sozler)\b|adlib|falsetto|\bdoubles?\b|"
              r"\bverse\b"),
    ("clap", r"\bsnaps?\b"),
    ("perc", r"crash|cymbal|splash|\bride\b|tombak|darbuka|timbal|agogo|cowbell|clave?\b|"
             r"\bsticks?\b"),
    ("fx", r"\bs?v?fx|\bhit\b|\bhit \d|boom|scratch|foley|\brise\b|drone|\bimp\b"),
    ("pad", r"choir|ambience|woodwind|orchestra"),
    ("lead", r"\bsax|violin|cello|trumpet|brass|\bharp\b|\bplk\b|\bled\b|setar|kanun|\boud\b|"
             r"clarinet|zurna|whistle"),
    ("chords", r"\bkey\b|synth|e ?piano|\bgrand\b|clavinet|\bstrat\b"),
)  # fmt: skip


def levels(genre: str | None = None, sung: bool = False) -> dict[str, float]:
    """The peak in dBFS that each role has in a mix, with a voice in the song (`sung`) or not."""
    out = {role: row[0] for role, row in BASE_MIX.items()}
    for role, over in (GENRES[genre].mix_over if genre else {}).items():
        out[role] = over.get("peak_db", out[role])
    tune = {} if sung else UNSUNG
    # a lead voice peaks as high as the kick: 1 dB over it in the FL demo song measured by stems
    return {role: db + tune.get(role, 0) for role, db in out.items()} | {"vocal": out["kick"]}


def _role(names: list[str]) -> str:
    """What an insert plays, from its own name, which comes last, or those of its channels."""
    for name in reversed(names):
        words = units.plain(name)
        beside = [role for role, text in _BESIDE if re.search(text, words)]
        found = ["vocal"] if "vocal" in beside else [*produce.detect_roles([name])[0], *beside]
        if found:
            return found[0]
    return ""


def _fader_db(song: Flp, insert: int) -> float:
    raw = 12800
    ev = song.first(flp.INIT_EVENTS)
    rid = (song.mixer_ids() + insert * 0x40) << 16 | _FADER
    for _, key, value in (
        struct.iter_unpack("<IIi", ev.data[: len(ev.data) // 12 * 12]) if ev else ()
    ):
        raw = value if key == rid else raw
    gain = (11 ** (raw / 12800) - 1) / 10
    return 20 * math.log10(gain) if gain > 1e-6 else -120.0


def _automated(song: Flp, insert: int) -> bool:
    rid = struct.pack("<I", (song.mixer_ids() + insert * 0x40) << 16 | _FADER)
    return any(e.id in (223, 227) and rid in e.data for e in song.events)


class _Track:
    def __init__(self, song: Flp, insert: int, names: list[str], stem: str) -> None:
        self.insert, self.stem = insert, stem
        self.name = names[-1] if names else f"Insert {insert}"
        self.role = _role(names)
        self.was_db = self.now_db = _fader_db(song, insert)
        self.fixed = "its fader is automated" if _automated(song, insert) else ""
        self.target: float | None = None
        self.peaks: list[float] = []
        self.cuts: list[dict[str, Any]] = []
        self.ref: Path | None = None  # the last stem rendered for it, at the fader ref_db
        self.ref_db, self.ref_peak = self.was_db, -120.0
        self.cut_pending = False  # its EQ cuts are not in ref yet
        self.measured = False  # ref was rendered in the last render


def _tracks(song: Flp, title: str) -> list[_Track]:
    given = {n: flp._text(e.data) for n, e in song.insert_names().items()}
    channels: dict[int, list[str]] = {}
    spans = song._channel_spans()
    played = song._played()
    for c in song.channels():
        if c.iid in played:
            channels.setdefault(song._channel_insert(*spans[c.iid]), []).append(c.name)
    out = []
    for insert, stem in render.stem_names(song, title).items():
        own = [given[insert]] if given.get(insert) else []
        out.append(_Track(song, insert, [*channels.get(insert, []), *own], stem))
    return out


def _write(source: Path, tracks: list[_Track], path: Path) -> list[str]:
    """The project with the faders and the cuts of `tracks`. Returns what found no place."""
    song = Flp.open(source)
    song.use_files_beside(source.parent)
    full = []
    for t in tracks:
        if abs(t.now_db - t.was_db) >= 0.05:
            song.set_mixer_fader(t.insert, t.now_db)
        if t.cuts:
            last = max((slot for slot, _ in graft.slots(song, t.insert)), default=-1)
            free = [slot for _, slot in song.free_slots(t.insert) if slot > last]
            if free:
                song.fill_slot(t.insert, free[0], flp.EQ2_NAME, flp.eq2_state(t.cuts))
            else:
                full.append(t.name)
                t.cuts, t.cut_pending = [], False
    path.write_bytes(song.dumps())
    return full


def _peak_db(file: str | Path) -> float:
    return float(audio.peaks(audio.load(file)[0])["peak_db"])


def _together(files: Mapping[str, tuple[Path, float]], folder: Path) -> tuple[float, list[Path]]:
    """The peak of all stems at their new levels, and those stems as files."""
    np, _, sf = audio._libs()
    whole = None
    made = []
    for name, (file, db) in files.items():
        x, fs = audio.load(file)
        x = x * np.float32(10 ** (db / 20))
        made.append(folder / f"{name}.wav")
        sf.write(made[-1], x, fs, subtype="FLOAT")
        if whole is None:
            whole = np.zeros((0, x.shape[1]), "float32")
        n = max(len(whole), len(x))
        whole = np.pad(whole, ((0, n - len(whole)), (0, 0)))
        whole[: len(x)] += x
    return 20 * math.log10(max(1e-6, float(np.abs(whole).max()))), made


def _predicted(t: _Track) -> float:
    """The peak of the stem at its fader now, from ref: a fader is linear, so the peak moves by
    the change in dB. A stem that was silent stays silent."""
    if t.ref_peak <= -70:
        return -120.0
    return t.ref_peak + (t.now_db - t.ref_db)


def _redo(tracks: list[_Track]) -> tuple[set[int], _Track | None]:
    """The inserts whose stems are rendered again: those with EQ cuts not in their stem yet, and
    one canary, the audible track whose fader moved most, to check the prediction of the others."""
    need = {t.insert for t in tracks if t.ref is not None and t.cut_pending}
    moved = [
        t
        for t in tracks
        if t.ref is not None and t.insert not in need and t.ref_peak > -70
        and abs(t.now_db - t.ref_db) >= 0.05
    ]  # fmt: skip
    canary = max(moved, key=lambda t: abs(t.now_db - t.ref_db), default=None)
    if canary is not None:
        need.add(canary.insert)
    return need, canary


def _stems_of(
    made: Mapping[str, Any], source: Path, name: Path, tracks: list[_Track]
) -> dict[int, Path]:
    files = {Path(s).stem: Path(s) for s in made.get("stems", [])}
    stems = {}
    for t in tracks:
        key = f"{name.stem}{t.stem[len(source.stem) :]}"
        if key in files:
            stems[t.insert] = files[key]
    return stems


def _at(file: Path, db: float, folder: Path) -> Path:
    """The stem at `db` more: the file itself when that is no change."""
    if abs(db) < 0.05:
        return file
    np, _, sf = audio._libs()
    x, fs = audio.load(file)
    out = folder / f"{file.stem} {db:+.2f}.wav"
    sf.write(out, x * np.float32(10 ** (db / 20)), fs, subtype="FLOAT")
    return out


def _buses(song: Flp, tracks: list[_Track]) -> list[int]:
    """The inserts that other inserts send to and that play no channel: their sound is in the
    whole mix, not in the level of any track."""
    fed: set[int] = set()
    for i, start in enumerate(song._insert_blocks()):
        for ev in song.events[start:]:
            if ev.id == flp.INSERT_OUTPUT:
                break
            if ev.id == flp.INSERT_ROUTES:
                fed |= {to for to, on in enumerate(ev.data) if on and to not in (0, i)}
    named = {t.insert for t in tracks}
    return sorted(n for n in fed if n not in named)


def _targets(text: str) -> dict[int, float]:
    """`1=-8 2=-9`: insert and peak."""
    return {int(n): float(db) for n, db in re.findall(r"(\d+)\s*=\s*(-?\d+(?:\.\d+)?)", text) if db}


def mix(
    project: str | Path,
    genre: str | None = None,
    wishes: str = "",
    out_dir: str | Path | None = None,
    master: Mapping[str, Any] | None = None,
    popen: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Balance a copy of a project by role, and cut what hides what. `wishes` may hold levels for
    inserts (`1=-8 2=-9`), and `nocuts`; `master` are the options of `finish.master`, for a
    master of the mix after it.

    Measured: the whole song of every turn, and the stems rendered in it (`stem_renders` counts
    them). Predicted: a stem that is not rendered in a turn is its last render at its new fader,
    scaled by the change in dB (a fader is linear); its row says `after_measured` false. Only the
    stems with a pending EQ cut and one canary are rendered again; if the canary's peak is more
    than 0.5 dB off its prediction, all stems are rendered again (`prediction` says so). The
    answer's audio and peak are the last whole render. `masking_index.balanced` is always from
    scaled first-turn stems; `with_cuts` is measured unless `basis` says predicted."""
    source = Path(project).expanduser().resolve()
    if source.suffix.lower() != ".flp" or not source.is_file():
        raise ValueError(f"not an existing .flp project: {source}")
    song = Flp.open(source)
    own = _targets(wishes)
    notes: list[str] = []
    folder = Path(out_dir).expanduser() if out_dir else paths.data_dir() / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    title = f"{source.stem} mixed"
    index: list[float] = []
    with paths.scratch(folder) as scratch:
        tracks = _tracks(song, source.stem)
        if wrong := sorted(set(own) - {t.insert for t in tracks}):
            raise ValueError(f"no channel that plays goes to mixer track {wrong[0]}")
        usual = levels(genre, any(t.role == "vocal" for t in tracks))
        for t in tracks:
            t.target = own.get(t.insert, usual.get(t.role))
            if t.insert == 0:
                t.fixed, t.target = "it plays straight into the master", None
        name, made = source, {}
        stem_renders: list[int] = []
        unheard: set[str] = set()
        check = ""
        for turn in range(PASSES):
            jobs.part(turn, PASSES, f"mix, render {turn + 1}")
            only, canary = _redo(tracks) if turn else (None, None)
            made = render.render(
                name, "wav", popen=popen, split_mixer=True, only=only,
                out_dir=Path(scratch) / f"{turn}", keep=False,
            )  # fmt: skip
            stems = _stems_of(made, source, name, tracks)
            asked = [t for t in tracks if only is None or t.insert in only]
            if lost := [t.name for t in asked if t.insert not in stems and t.name not in unheard]:
                unheard.update(lost)
                notes.append(
                    f"FL Studio wrote no stem for {', '.join(lost)}: "
                    + ("its level was left" if only is None else "its last one was used")
                )
            if canary is not None and canary.insert in stems:
                predicted, measured = _predicted(canary), _peak_db(stems[canary.insert])
                check = f"{canary.name}: measured {measured:.1f} dB, predicted {predicted:.1f} dB"
                if abs(measured - predicted) > PREDICTION_CHECK:
                    notes.append(f"{check}: the prediction is off, so all stems were rendered")
                    made = render.render(
                        name, "wav", popen=popen, split_mixer=True,
                        out_dir=Path(scratch) / f"{turn}-all", keep=False,
                    )  # fmt: skip
                    stems = _stems_of(made, source, name, tracks)
                    check += ", all stems rendered again"
            stem_renders.append(len(stems))
            for t in tracks:
                t.measured = t.insert in stems
                if t.measured:
                    t.ref, t.ref_db = stems[t.insert], t.now_db
                    t.ref_peak, t.cut_pending = _peak_db(t.ref), False
                t.peaks.append(t.ref_peak if t.measured else _predicted(t))
            heard = [t for t in tracks if t.peaks[-1] > -70 and t.insert]
            if not heard:
                raise ValueError("no mixer track makes a sound: fl_produce action=audit says why")
            for t in heard if not turn else ():
                sound = audio.load(stems[t.insert])
                if t.role in _TUNES and audio.hisses(*sound):
                    notes.append(
                        f"{t.name}: more than a quarter of it is over 12 kHz, heard as hiss and "
                        "not as a tune, and the master cannot get loud with it: another sound, "
                        "or a low-pass"
                    )
                if t.target is not None and t.insert not in own:
                    crest = audio.crest(*sound)
                    if crest is not None and t.role in CREST:
                        t.target += peak_shift(crest - CREST[t.role])
            moves = _moves(heard)
            if turn and max(map(abs, moves.values()), default=0) <= CLOSE:
                break
            if turn == PASSES - 1:
                break
            shifted = {
                t.stem: (t.ref, t.now_db - t.ref_db + moves.get(t.insert, 0.0)) for t in heard
            }
            with paths.scratch(Path(scratch)) as loud:
                peak, scaled = _together(shifted, Path(loud))
                over = max(0.0, peak - HEADROOM, _short(heard, notes) if not (turn or own) else 0.0)
                over = over if moves else 0.0
                if not turn and "nocuts" not in wishes:
                    index += _cut(heard, scaled, notes)
                    for t in heard:
                        t.cut_pending = bool(t.cuts)
            for t in heard:
                if not t.fixed and (t.insert in moves or over):
                    t.now_db = min(HIGHEST, t.now_db + moves.get(t.insert, 0.0) - over)
                    if t.target is not None:
                        t.target -= over
            name = Path(scratch) / f"{title} {turn + 1}.flp"
            if full := _write(source, tracks, name):
                notes.append(f"no free effect slot for an EQ on {', '.join(sorted(set(full)))}")
        index_basis = "measured"
        if index and any(t.cuts for t in tracks):
            index_basis = "measured" if all(t.measured for t in heard) else "predicted"
            scaled = [_at(t.ref, t.now_db - t.ref_db, Path(scratch)) for t in heard]
            index.append(masking.index(scaled))
        for t in tracks:
            if t.insert in own and t.target is not None and own[t.insert] - t.target >= 0.05:
                reached = "" if t.measured else " (predicted)"
                notes.append(
                    f"{t.name}: wished {own[t.insert]:.1f} dB, reached {t.peaks[-1]:.1f} dB"
                    f"{reached}: the mix's headroom lowered it"
                )
        project_out = paths.unused(folder / f"{title}.flp", ".wav")
        audio_out = project_out.with_suffix(".wav")
        if name == source:
            _write(source, [], project_out)
        else:
            paths.replace_whole(name, project_out)
        paths.replace_whole(Path(made["audio"]), audio_out)
    out = _answer(project_out, audio_out, tracks, index, notes, made)
    if "masking_index" in out:
        out["masking_index"]["basis"] = index_basis
    out["stem_renders"] = stem_renders
    if check:
        out["prediction"] = check
    if buses := _buses(song, tracks):
        given = {n: flp._text(e.data) for n, e in song.insert_names().items()}
        out["buses"] = [{"insert": n, "name": given.get(n, "")} for n in buses]
        out.setdefault("notes", []).append(
            "buses "
            + ", ".join(f"{n} {given.get(n, '')}".strip() for n in buses)
            + " get sends and play no channel: their share is in the whole mix, not in the "
            "track levels"
        )
    if master is not None:
        out["master"] = finish.master(project_out, out_dir=out_dir, popen=popen, **master)
    return out


def _moves(heard: list[_Track]) -> dict[int, float]:
    out = {}
    for t in heard:
        if t.target is None or t.fixed:
            continue
        by = t.target - t.peaks[-1]
        by = max(-FARTHEST, min(FARTHEST, t.now_db + by - t.was_db)) + t.was_db - t.now_db
        by = min(by, HIGHEST - t.now_db)
        if abs(by) > CLOSE:
            out[t.insert] = by
    return out


def _short(heard: list[_Track], notes: list[str]) -> float:
    """dB that the whole mix goes down because a track cannot come up to it."""
    least, name = 0.0, ""
    for t in heard:
        if t.target is not None and not t.fixed:
            least, name = max((least, name), (t.now_db + t.target - t.peaks[-1] - HIGHEST, t.name))
    if least > CLOSE:
        least = min(GIVES, least)
        notes.append(f"{name} is too quiet for its fader: all others are {least:.0f} dB lower")
    return least


def _cut(heard: list[_Track], stems: list[Path], notes: list[str]) -> list[float]:
    """Give each track the EQ cuts that let the others through. Returns the masking index."""
    if not 2 <= len(heard) <= masking.MAX_STEMS:
        return []
    try:
        found = masking.matrix(list(stems))
    except ValueError as exc:
        notes.append(f"no EQ cuts: {exc}")
        return []
    by_stem = {t.stem: t for t in heard}
    for move in found["moves"]:
        gives, keeps = by_stem[move["stem"]], by_stem[move["for"]]
        if gives.role in _FRONT and keeps.role not in _FRONT:
            continue  # the lead does not make room for the pad
        band = {"hz": move["hz"], "db": max(DEEPEST, move["db"]), "octaves": move["octaves"]}
        gives.cuts.append(band)
    if any(t.cuts for t in heard):
        for t, file in zip(heard, stems, strict=True):
            _try(t, file)
        if found["masking_index"] - masking.index(stems) < WORTH:
            for t in heard:
                t.cuts = []
            notes.append("EQ cuts would free next to nothing at these levels: none were made")
    return [found["masking_index"]]


def _try(track: _Track, file: Path) -> None:
    """The stem as it will be with its cuts, at the same peak as before."""
    np, signal, sf = audio._libs()
    x, fs = audio.load(file)
    rows = [finish._filter(band, band["db"], fs) for band in track.cuts]
    if rows:
        y = signal.sosfilt(np.array(rows), x, axis=0)
        y *= float(np.abs(x).max()) / max(1e-9, float(np.abs(y).max()))
        sf.write(file, y.astype("float32"), fs, subtype="FLOAT")


def _answer(
    project: Path,
    sound: Path,
    tracks: list[_Track],
    index: list[float],
    notes: list[str],
    made: Mapping[str, Any],
) -> dict[str, Any]:
    out: dict[str, Any] = {"project": str(project), "audio": str(sound)}
    out["cols"] = [
        "track", "name", "role", "target_db", "before_db", "after_db", "fader_db", "after_measured",
    ]  # fmt: skip
    out["rows"] = [
        [
            t.insert,
            t.name,
            t.role,
            None if t.target is None else round(t.target, 1),
            round(t.peaks[0], 1),
            round(t.peaks[-1], 1),
            round(t.now_db, 1),
            t.measured,
        ]
        for t in tracks
    ]
    if cuts := [{"track": t.insert, "name": t.name, "bands": t.cuts} for t in tracks if t.cuts]:
        out["cuts"] = cuts
    if len(index) == 2:
        out["masking_index"] = {"balanced": index[0], "with_cuts": index[1]}
    for t in tracks:
        if t.fixed:
            notes.append(f"{t.name}: {t.fixed}, so its level was left")
        elif t.target is None and t.peaks[-1] > -70:
            notes.append(
                f"{t.name}: its name says no role (kick, bass, lead ...), so its level was left; "
                f"ops='mix {t.insert}=-14' sets one"
            )
        elif t.target is not None and t.peaks[-1] < t.target - 1.5 and t.peaks[-1] > -70:
            notes.append(
                f"{t.name} is {t.target - t.peaks[-1]:.0f} dB under its level with the fader as "
                "far as it goes here: raise the channel or its sample"
            )
    report = audio.report(sound)
    out["mix"] = {k: report.get(k) for k in ("lufs_i", "true_peak_db", "crest_db", "advice")}
    if made.get("warnings"):
        out["warnings"] = made["warnings"]
    if notes:
        out["notes"] = notes
    return out
