"""Finish a saved project without an open FL Studio: a loop without a seam, and a master at a
target loudness, with the tone of a reference track when there is one.

The project itself is never changed. What FL has to play is rendered hidden (render.py) from a
copy, measured, corrected and rendered again."""

from __future__ import annotations

import math
import struct
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fl_mcp import audio, flp, graft, jobs, paths, render, samplefile
from fl_mcp.flp import Flp, FlpError

PASSES = 5  # renders at most
CLOSE = 0.3  # LU
HARD = 5.0  # dB that a limiter takes off the peaks alone; more, and they are rounded off as well
SOFT_DB = (-6.6, -11.2)  # where that begins, for a little too much and for 2.3 dB more
SPILL = 0.5  # dB: how far the true peak of such a mix goes over what the limiter holds
STEP = 15.0  # dB of gain at once
MOST = 18.0  # dB, the end of the limiter's gain
TONE_CLOSE = 1.0  # dB: a tone nearer to its reference than this is left as it is
LOSSLESS = ("wav", "flac", "ogg")  # an MP3 adds silence of its own at both ends


# ---- loops


def fold(files: Sequence[str | Path], seconds: float, folder: str | Path) -> list[dict[str, Any]]:
    """Write each file as a loop of `seconds`, to the sample: what still rings after that is mixed
    into the start, where it sounds when the loop comes round. The loops of stems still add up to
    the loop of the mix, so all of them are turned down together when one would clip."""
    np, _, sf = audio._libs()
    out = Path(folder).expanduser()
    out.mkdir(parents=True, exist_ok=True)

    def folded(file: str | Path) -> tuple[Any, int, float]:
        sound, rate = samplefile.load(file)
        length = round(seconds * rate)
        rings = np.flatnonzero(np.abs(sound[length:]).max(axis=1) > 1e-4)
        loop = np.zeros((length, sound.shape[1]), "float32")
        for at in range(0, len(sound), length):
            piece = sound[at : at + length]
            loop[: len(piece)] += piece
        return loop, rate, float(rings[-1] + 1) / rate if len(rings) else 0.0

    peak = max(float(np.abs(folded(file)[0]).max(initial=0.0)) for file in files)
    turn = 0.999 / peak if peak > 0.999 else 1.0
    made = []
    for file in map(Path, files):
        loop, rate, rings = folded(file)
        path = paths.unused(out / f"{file.stem} loop{file.suffix}")
        kind = sf.info(str(file))
        with sf.SoundFile(
            str(path), "w", rate, loop.shape[1], subtype=kind.subtype, format=kind.format
        ) as sink:
            for at in range(0, len(loop), 1 << 16):  # Vorbis takes no long block
                sink.write(loop[at : at + (1 << 16)] * turn)
        made.append({"audio": str(path), "samples": len(loop), "folded_s": round(rings, 2)})
        if turn < 1:
            made[-1]["gain_db"] = round(20 * math.log10(turn), 2)
    return made


def loop_of(project: str | Path, files: Sequence[str | Path], folder: str | Path) -> dict[str, Any]:
    """The loops of a project's rendered mix and stems, from its start to the bar line after its
    last sound or to its end marker."""
    song = Flp.open(Path(project).expanduser())
    at, end = song.current_arrangement(), song.loop_end()
    if not end:
        raise ValueError("no loop: the project is in pattern mode or its playlist is empty")
    seconds = flp._seconds_at(song.tempo_steps(at), end, song.ppq)
    mix, *stems = fold(files, seconds, folder)
    out = {**mix, "seconds": round(seconds, 4), "bars": round(song.bars_at(end, at), 2)}
    if stems:
        out["stems"] = [one["audio"] for one in stems]
    return out


def loop(
    project: str | Path, fmt: str = "wav", out_dir: str | Path | None = None, **how: Any
) -> dict[str, Any]:
    """Render a project as a loop that repeats without a seam."""
    if fmt not in LOSSLESS:
        raise ValueError(f"a loop is {', '.join(LOSSLESS)}: an MP3 has silence at both ends")
    if not Flp.open(Path(project).expanduser()).loop_end():
        raise ValueError("no loop: the project is in pattern mode or its playlist is empty")
    made = render.render(project, fmt, out_dir=out_dir, **how)
    whole = Path(made["audio"])
    return {**made, "loop": loop_of(project, [whole, *made.get("stems", [])], whole.parent)}


# ---- tone

_CENTRES = [1000 * 2 ** (n / 3) for n in range(-15, 13)]  # a third of an octave, 31 Hz to 16 kHz
_BANDS = (  # what the EQ of a master is made of: gentle shelves and wide bells
    {"hz": 60, "type": "low_shelf"},
    {"hz": 120, "octaves": 1.5},
    {"hz": 300, "octaves": 1.5},
    {"hz": 800, "octaves": 1.5},
    {"hz": 2200, "octaves": 1.5},
    {"hz": 5500, "octaves": 1.5},
    {"hz": 10000, "type": "high_shelf"},
)
_MOST = 4.0  # dB: a master that needs more EQ than this has a problem in its mix


def tone(x: Any, fs: int) -> Any:
    """The level in dB of each third of an octave, averaged over the file; NaN above its rate."""
    np, signal, _ = audio._libs()
    size = min(16384, len(x))
    power = sum(
        signal.welch(x[:, c].astype("float64"), fs, nperseg=size)[1] for c in range(x.shape[1])
    )
    freqs = np.fft.rfftfreq(size, 1 / fs)
    level = []
    for hz in _CENTRES:
        inside = (freqs >= hz * 2 ** (-1 / 6)) & (freqs < hz * 2 ** (1 / 6))
        whole = hz * 2 ** (1 / 6) < 0.46 * fs
        level.append(
            10 * math.log10(power[inside].mean() + 1e-20) if whole and inside.any() else np.nan
        )
    return np.array(level)


def _filter(band: dict[str, Any], db: float, fs: int) -> list[float]:
    """The second-order section of one band (the audio EQ cookbook's bell and shelves)."""
    a, w = 10 ** (db / 40), 2 * math.pi * min(band["hz"], 0.45 * fs) / fs
    cos, sin = math.cos(w), math.sin(w)
    if "type" not in band:
        q = math.sinh(math.log(2) / 2 * band["octaves"] * w / sin) * sin
        b, c = (1 + q * a, -2 * cos, 1 - q * a), (1 + q / a, -2 * cos, 1 - q / a)
    else:
        q, up = sin / 2 * math.sqrt(2), 1 if band["type"] == "high_shelf" else -1
        root = 2 * math.sqrt(a) * q
        b = (
            a * ((a + 1) + up * (a - 1) * cos + root),
            -2 * up * a * ((a - 1) + up * (a + 1) * cos),
            a * ((a + 1) + up * (a - 1) * cos - root),
        )
        c = (
            (a + 1) - up * (a - 1) * cos + root,
            2 * up * ((a - 1) - up * (a + 1) * cos),
            (a + 1) - up * (a - 1) * cos - root,
        )
    return [*(v / c[0] for v in b), *(v / c[0] for v in c)]


def _apart(wanted: Any) -> float:
    """How far two tones are apart, in dB, whatever their loudness."""
    np, _, _ = audio._libs()
    known = wanted[np.isfinite(wanted)]
    return float(np.sqrt(np.mean((known - known.mean()) ** 2))) if len(known) else 0.0


def fit(wanted: Any, before: Sequence[float] = (0.0,) * len(_BANDS)) -> list[float]:
    """The gain of each band that comes nearest to `wanted`, a change in dB for each third of an
    octave, on top of the gains `before`."""
    np, signal, _ = audio._libs()
    known = np.isfinite(wanted)
    if known.sum() < 10:
        return list(before)
    freqs = np.array(_CENTRES)
    shapes = [
        20 * np.log10(np.abs(signal.sosfreqz([_filter(b, 3.0, 96000)], freqs, fs=96000)[1])) / 3
        for b in _BANDS
    ]
    n = len(_BANDS)
    # the last column is the loudness, which is no matter of tone; the rows below keep gains small
    rows = np.vstack(
        [np.column_stack([*shapes, np.ones(len(freqs))])[known], 0.3 * np.eye(n, n + 1)]
    )
    gains = np.linalg.lstsq(rows, np.concatenate([wanted[known], np.zeros(n)]), rcond=None)[0][:n]
    sums = [a + float(g) for a, g in zip(before, gains, strict=True)]
    turn = min(1.0, _MOST / max(1e-9, *map(abs, sums)))
    return [round(g * turn, 1) for g in sums]


def _with_eq(x: Any, fs: int, gains: Sequence[float]) -> Any:
    _, signal, _ = audio._libs()
    sections = [_filter(b, g, fs) for b, g in zip(_BANDS, gains, strict=True) if g]
    return signal.sosfilt(sections, x, axis=0) if sections else x


# ---- mastering


class _Chain:
    """The master insert of a project with a Fruity Limiter as its last effect, and an EQ before
    it when there is a tone to change."""

    def __init__(self, project: Path) -> None:
        self.project = project
        self.raw = paths.read_whole(project)
        song = self._open()
        if not song._insert_blocks():
            raise FlpError(f"{project.name} has no mixer")
        flags = struct.unpack_from("<I", song.events[song._insert_blocks()[0]].data, 4)[0]
        if not flags & flp.INSERT_EFFECTS_ON:
            raise FlpError("the effects of the master are switched off in this project")
        used = graft.slots(song, 0)
        self.free = [slot for _, slot in song.free_slots(0)]
        self.last, block = used[-1] if used else (-1, [])
        state = next((e.data for e in block if e.id == flp.PLUGIN_PARAMS), b"")
        known = len(state) >= 148 and struct.unpack_from("<i", state)[0] == 7
        self.own = graft.plugin_name(block) == flp.LIMITER_NAME and known  # the project's limiter
        self.gain_db = 0.0
        if self.own:
            raw = struct.unpack_from("<i", state, 4)[0]
            self.gain_db = flp.EFFECT_KNOBS["limiter"][1]["gain_db"].natural(raw)
        behind = [s for s in self.free if s > self.last]
        moves = struct.pack("<H", song.mixer_ids() + self.last)  # in the number of its automation
        held = any(e.id in (223, 227) and moves in e.data for e in song.events)
        self.takes_eq = len(behind) >= (1 if self.own else 2) and not (self.own and held)
        if not (self.own or behind):
            name = graft.plugin_name(block)
            raise FlpError(
                f"the last effect slot of the master holds {name}, so no limiter fits behind it: "
                "put Fruity Limiter there as the last effect, or free a slot"
            )

    def _open(self) -> Flp:
        song = Flp.parse(self.raw)
        song.use_files_beside(self.project.parent)
        return song

    def write(
        self,
        path: Path,
        gain_db: float,
        ceiling_db: float,
        eq: Sequence[float] | None,
        soft_db: float | None = None,
    ) -> Path:
        from fl_mcp import sidechain

        song, slot = self._open(), self.last
        behind = [s for s in self.free if s > self.last]
        bands = [{**b, "db": g} for b, g in zip(_BANDS, eq or (), strict=False) if abs(g) >= 0.1]
        state = b""
        if self.own:
            block = dict(graft.slots(song, 0))[slot]
            state = next(e.data for e in block if e.id == flp.PLUGIN_PARAMS)
            if bands:  # the EQ takes the place of the limiter, which moves on by one
                levels = {k[1:]: v for k, v in graft._slot_levels(song).items() if k[0] == 0}
                kept = [(slot, [flp.Event(e.id, e.data) for e in block])]
                song.events = [e for e in song.events if not any(e is x for x in block)]
                song.fill_slot(0, slot, flp.EQ2_NAME, flp.eq2_state(bands))
                song.patch_init_events({(0, graft.SLOT_ON): 1, (0, flp.SLOT_MIX): 12800}, slot=slot)
                graft._put_chain(song, 0, kept, levels, after=slot)
                slot = behind[0]
        else:
            if bands:
                song.fill_slot(0, behind.pop(0), flp.EQ2_NAME, flp.eq2_state(bands))
            slot = behind[0]
            state = sidechain.state()
            song.fill_slot(0, slot, flp.LIMITER_NAME, state)
        data = bytearray(state)
        if soft_db is not None:
            ceiling_db = flp.limiter_ceiling_before(ceiling_db, soft_db)
        for bank in (4, 4 + 72):  # the two banks of 18 values behind the layout number
            struct.pack_into("<i", data, bank, round(flp.limiter_gain(gain_db)))
            if soft_db is not None:
                struct.pack_into("<i", data, bank + 4, round(flp.limiter_ceiling(soft_db)))
            struct.pack_into("<i", data, bank + 8, round(flp.limiter_ceiling(ceiling_db)))
        block = dict(graft.slots(song, 0))[slot]
        for e in block:
            if e.id == flp.PLUGIN_PARAMS:
                e.data, e.raw = bytes(data), None
        path.write_bytes(song.dumps())
        return path


def master(
    project: str | Path,
    target: float,
    ceiling: float = -1.0,
    reference: str | Path | None = None,
    out_dir: str | Path | None = None,
    popen: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Master a copy of a project with FL's own limiter: render, measure, set, render again, until
    its loudness and its true peak are where they should be. With `reference` an EQ in front of
    the limiter brings the tone near that track."""
    source = Path(project).expanduser().resolve()
    if source.suffix.lower() != ".flp" or not source.is_file():
        raise ValueError(f"not an existing .flp project: {source}")
    chain = _Chain(source)
    notes: list[str] = []
    want = tone(*audio.load(reference)) if reference else None
    if want is not None and not chain.takes_eq:
        notes.append("no free effect slot on the master for an EQ: the tone was left as it is")
        want = None
    gain, top, gains = chain.gain_db, ceiling, [0.0] * len(_BANDS)
    soft: float | None = None
    history: list[dict[str, Any]] = []
    tones: list[float] = []
    best: tuple[float, Path, dict[str, Any]] | None = None
    folder = Path(out_dir).expanduser() if out_dir else paths.data_dir() / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    with paths.scratch(folder) as scratch:
        for turn in range(PASSES):
            jobs.part(turn, PASSES, f"master, render {turn + 1}")
            name = Path(scratch) / f"{source.stem} master {turn + 1}.flp"
            chain.write(name, gain, top, gains if any(gains) else None, soft)
            made = render.render(
                name, "wav", popen=popen, always_copy=True, out_dir=scratch, keep=False
            )
            report = audio.report(made["audio"], target, ceiling)
            lufs, peak = report.get("lufs_i"), report["true_peak_db"]
            if lufs is None:
                raise ValueError(
                    "the render is silent: is the project empty, or everything muted? "
                    "fl_produce action=audit says what is"
                )
            history.append(
                {
                    "gain_db": round(gain, 2),
                    "ceiling_db": round(top, 2),
                    "lufs": lufs,
                    "true_peak": peak,
                }
            )
            if soft is not None:
                history[-1]["soft_db"] = round(soft, 1)
            off, over = target - lufs, peak - ceiling
            wanted = None
            if want is not None:
                sound, fs = audio.load(made["audio"])
                wanted = want - tone(sound, fs)
                tones.append(round(_apart(wanted), 2))
                history[-1]["tone_apart_db"] = tones[-1]
            # a peak over the ceiling costs more than loudness, but no master is worse than both
            ranked = abs(off) + 10 * max(0.0, over - 0.05) + (tones[-1] if tones else 0.0)
            if best is None or ranked < best[0]:
                if best is not None:  # a long render is big: only the best pass stays on disk
                    Path(best[2]["audio"]).unlink(missing_ok=True)
                best = (ranked, name, {**made, "report": report, "eq": list(gains), "soft": soft})
            else:
                Path(made["audio"]).unlink(missing_ok=True)
            if len(history) > 1 and tones[-1:] != [] and tones[-1] > tones[-2] + 0.2:
                wanted = None  # the EQ made it worse: it stays with what came before
            again = (
                fit(wanted, gains)
                if wanted is not None and len(tones) < 3 and tones[-1] > TONE_CLOSE
                else gains
            )
            close = CLOSE if turn < 2 else 2 * CLOSE  # a third of a dB is not worth more renders
            if abs(off) <= close and over <= 0.05 and again == gains:
                break
            if turn == 0 and not chain.own and peak > ceiling - 0.6 and off > CLOSE:
                notes.append(
                    "the mix is over the ceiling before any gain, so the limiter pumps: lower its "
                    "channels first, or let ops='mix master' balance it"
                )
            was_soft, squeeze = soft, off + peak - ceiling
            was = gain, top, gains, soft
            if over > 0.05:
                off += over  # the ceiling comes down by that, and what is limited with it
            rise = 0.0
            if turn and over < -0.2 and off > CLOSE:  # the ceiling came down too far
                rise = max(0.0, min(ceiling - top, -over - 0.1))
                off -= rise
            if turn == 0 and squeeze > HARD:
                soft = max(SOFT_DB[1], SOFT_DB[0] - 2 * (squeeze - HARD))
                rise = -SPILL
                off += 0.3 * squeeze  # a limiter takes back a part of what goes into it
            elif len(history) > 1 and history[-2].get("soft_db") == history[-1].get("soft_db"):
                last = history[-2]
                moved, won = gain - last["gain_db"], lufs - last["lufs"] + last["ceiling_db"] - top
                heard = won / moved if abs(moved) >= 0.5 else 1.0
                if moved >= 1 and heard < 0.25 and again == gains and soft is None:
                    soft = SOFT_DB[0]
                elif moved >= 1 and heard < 0.25 and again == gains and over <= 0.05 and not rise:
                    notes.append(
                        "more gain into the limiter only adds distortion, not loudness: stopped"
                    )
                    break
                off /= max(0.35 if off > 0 else 0.7, min(1.0, heard)) if again == gains else 1.0
            if turn and over > 0.05 and abs(target - lufs) <= 1 and again == gains:
                off = 0.0  # loud enough: more gain only makes higher peaks
            if again != gains:  # what the new EQ does to the loudness is known beforehand
                off -= _loud(sound, fs, gains, again) - _loud(sound, fs, gains, gains)
                gains = again
            if over > 0.05 and soft == was_soft:
                top -= over + 0.05
            top += rise
            gain = max(-24.0, min(MOST, gain + max(-12.0, min(STEP, off))))
            if (gain, top, gains, soft) == was:  # the next render would be this one again
                if gain == MOST:
                    notes.append(
                        f"the limiter's gain ends at {MOST:g} dB: for more loudness turn the "
                        "channels up, or take the highest peaks off the drums"
                    )
                break
        assert best is not None
        _, name, made = best
        project_out = paths.unused(folder / f"{source.stem} master.flp", ".wav")
        audio_out = project_out.with_suffix(".wav")
        paths.replace_whole(name, project_out)
        paths.replace_whole(Path(made["audio"]), audio_out)
    final = made["report"]
    final["file"] = str(audio_out)
    reached = abs(target - final["lufs_i"]) <= 2 * CLOSE and final["true_peak_db"] <= ceiling + 0.1
    if made["soft"] is not None:
        notes.append(
            f"{target:g} LUFS asks for much limiting in this mix, so the limiter's saturation "
            f"(SAT) rounds off what is over {made['soft']:.0f} dB; a lower target is cleaner"
        )
    if not reached:
        notes.append("the target was not reached: see passes, and the advice in final")
    out: dict[str, Any] = {
        "project": str(project_out),
        "audio": str(audio_out),
        "target_lufs": target,
        "ceiling_db": ceiling,
        "reached": reached,
        "passes": history,
        "final": {
            k: final.get(k) for k in ("lufs_i", "true_peak_db", "crest_db", "advice", "gates")
        },
    }
    if made.get("warnings"):
        out["warnings"] = made["warnings"]
    if tones:
        out["eq"] = [
            {**b, "db": g} for b, g in zip(_BANDS, made["eq"], strict=True) if abs(g) >= 0.1
        ]
        if max(map(abs, made["eq"])) >= _MOST:
            notes.append(
                "the mix is far from the tone of the reference: change its balance first, "
                "fl_audio action=compare says where"
            )
    if notes:
        out["notes"] = notes
    return out


def _loud(x: Any, fs: int, now: Sequence[float], then: Sequence[float]) -> float:
    """The loudness of a sound whose EQ goes from the gains `now` to `then`."""
    change = [b - a for a, b in zip(now, then, strict=True)]
    return float(audio.loudness(_with_eq(x, fs, change), fs).get("lufs_i") or -70.0)
