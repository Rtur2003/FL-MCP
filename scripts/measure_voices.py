"""Measure FL Studio's own instrument presets and write `data/voices.json`.

`fl_produce action=flp sounds=auto` gives the melodic parts of a plan an instrument. A name says
little about a sound, so each preset of the candidates below is played by a hidden FL Studio: a
middle C, a low C and a triad. What is written is what was heard: the level, the attack, how long
the note holds, its brightness, how far the preset is from the pitch it is asked for, and whether
it plays chords. No audio is kept unless asked, and the presets themselves are not in the package.

    python scripts/measure_voices.py --out src/fl_mcp/data/voices.json [--most 24] [--jobs 2]
"""

import argparse
import math
import os
import re
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from fl_mcp import audio, audition, flp, paths, render, voices

BATCH = 24
HELD, SECOND, CHORD = 1.0, 2.5, 5.0  # s: how long, when the low note comes, when the triad
FS = 44100


def candidates(most: int) -> dict[str, tuple[str, Path]]:
    """`plugin/…/name` -> (role, file): the presets of each plugin and role, spread evenly."""
    found: dict[tuple[str, str], list[tuple[str, Path]]] = {}
    for folder in voices.folders():
        for file in sorted(folder.rglob("*.fst")):
            name = file.relative_to(folder).with_suffix("").as_posix()
            role = voices.role_of(name)
            if role:
                found.setdefault((name.split("/")[0], role), []).append((name, file))
    out: dict[str, tuple[str, Path]] = {}
    for (_, role), rows in sorted(found.items()):
        step = max(1.0, len(rows) / most)
        for k in range(min(most, len(rows))):
            name, file = rows[int(k * step)]
            out[name] = (role, file)
    return out


def score(preset: Path) -> dict[str, Any]:
    events = [[0, HELD, 60, 100], [SECOND, HELD, 36, 100]]
    events += [[CHORD, HELD, p, 100] for p in (60, 64, 67)]
    return {
        "tempo": 120,
        "channels": [{"name": "Voice", "preset": str(preset), "insert": 1, "events": events}],
        "sections": [[0, "Voice"]],
    }


def _peak(np: Any, x: Any) -> float:
    return 20 * math.log10(float(np.abs(x).max()) + 1e-6)


def heard(file: Path, family: str) -> list[Any] | None:
    """[peak dB, low peak, attack ms, held dB, tail s, bright Hz, width dB, semitones off,
    chord, changes, loudness LUFS] of a recording, None when it is silent or mostly hiss."""
    np, _, _ = audio._libs()
    x, fs = audio.load(file)
    f = audition.measure(x[: int(CHORD * fs)], fs, SECOND)
    if f is None:
        return None
    one = x[: int(SECOND * fs)]
    low = x[int(SECOND * fs) : int(CHORD * fs)]
    many = x[int(CHORD * fs) : int((CHORD + HELD) * fs)].mean(axis=1)
    bass = family == "bass"  # what counts for a bass is the low note
    note = low if bass else one
    if audio.hisses(note[: int(HELD * fs)], fs):
        return None
    held = note[: int(HELD * fs)].mean(axis=1)
    off = voices.semitones_off(held, fs, 36 if bass else 60)
    return [
        round(_peak(np, one), 1),
        round(_peak(np, low), 1),
        f["attack"],
        f["held"],
        f["tail"],
        f["bright"],
        f["width"],
        off,
        round(voices.triad(many, fs, 60 + (off or 0)), 2),
        voices.changes(held, fs),
        audio.loudness(note, fs)["lufs_m_max"],
    ]


def work(job: tuple[int, list[tuple[str, str, str]], str, str]) -> dict[str, list[Any]]:
    number, rows, root, kept = job
    os.environ["FL_MCP_DIR"] = root
    base = audition.stage()
    out: dict[str, list[Any]] = {}
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp) / "audio"
        folder.mkdir()
        names: dict[str, tuple[str, str]] = {}
        projects = []
        for k, (name, role, file) in enumerate(rows):
            project = Path(tmp) / f"v{number}-{k}.flp"
            try:
                flp.build_from_score(base, score(Path(file)), project)
            except (OSError, ValueError) as exc:
                print(f"{name}: {exc}", flush=True)
                continue
            names[project.stem] = (name, role)
            projects.append(project)

        def run(batch: list[Path]) -> None:
            if not batch:
                return
            slow = ""
            try:
                render.render(
                    batch[0], "flac", beside=batch[1:], out_dir=folder, per_file=40, keep=False
                )
                return
            except render.TooSlow as exc:
                slow = exc.name
            except ValueError as exc:
                print(f"{number}: {str(exc)[:160]}", flush=True)
            left = [
                p
                for p in batch
                if p.stem != slow
                and not ((w := folder / f"{p.stem}.flac").is_file() and render.whole(w, p))
            ]
            if slow or len(left) < len(batch):
                run(left)
            elif len(batch) > 1:
                run(left[: len(left) // 2])
                run(left[len(left) // 2 :])

        run(projects)
        for project in projects:
            file = folder / f"{project.stem}.flac"
            name, role = names[project.stem]
            try:
                row = heard(file, role) if file.is_file() else None
            except ValueError:  # a file that FL never finished
                row = None
            if row:
                out[name] = [role, *row]
                if kept:
                    shutil.copy(file, Path(kept) / f"{name.replace('/', '~')}.flac")
            else:
                print(f"{name}: not heard", flush=True)
    print(f"batch {number}: {len(out)} of {len(rows)}", flush=True)
    return out


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ask.add_argument("--out", required=True)
    ask.add_argument("--most", type=int, default=1000, help="presets of one plugin and role")
    ask.add_argument("--jobs", type=int, default=2, help="FL Studios at a time")
    ask.add_argument("--only", default="", help="regular expression for the names")
    ask.add_argument("--keep", default="", help="a folder for the recordings")
    a = ask.parse_args()
    found = {n: v for n, v in candidates(a.most).items() if re.search(a.only, n, re.I)}
    rows = [(n, role, str(file)) for n, (role, file) in found.items()]
    print(f"{len(rows)} presets", flush=True)
    batches = [rows[i : i + BATCH] for i in range(0, len(rows), BATCH)]
    made: dict[str, list[Any]] = {}
    with tempfile.TemporaryDirectory() as root, ProcessPoolExecutor(a.jobs) as pool:
        # A folder of its own for each: the renderer lets one FL at a time work in a folder.
        jobs = []
        for number, batch in enumerate(batches):
            home = Path(root) / str(number)
            home.mkdir()
            jobs.append((number, batch, str(home), a.keep))
        for part in pool.map(work, jobs):
            made.update(part)
            paths.write_whole(Path(a.out), voices.dumps(made))
    print(f"{len(made)} of {len(rows)} heard")


if __name__ == "__main__":
    sys.exit(main())
