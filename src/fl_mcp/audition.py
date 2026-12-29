"""Choose presets by how they sound: play each in a hidden FL, measure it, rank it.

A name says little about a sound. This plays two notes through every candidate, all candidates in
one hidden start of FL, and measures the answer: brightness, attack, how long it holds, its tail,
width, noise and low end. The open FL is not touched. What was heard once is kept, so the next
question about the same presets is answered at once.
"""

import bisect
import hashlib
import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import audio, flp, graft, jobs, paths, produce, render, units, voices

BATCH = 16  # presets for one question: about a minute of FL's time
PATIENCE_S = 60.0  # for one of them: a few presets render a hundred times slower than they play
FINAL = 8  # of them are played again at the pitch of the sound they are compared with
KEEP = 600  # recordings
VERSION = 2  # of the notes and the measures
NOTE, LOW = 60, 36  # what is played: the first for its sound, the second for its low end
HELD_S, NEXT_S = 1.0, 2.5  # how long a note is held, when the second one comes
_HZ = (40.0, 16000.0)
_BANDS = 40

# word -> (measure, +1 for more of it). Every word is read against the other candidates.
WORDS = {
    **dict.fromkeys(("dark", "warm", "mellow", "dull", "soft", "round"), ("bright", -1)),
    **dict.fromkeys(("bright", "sharp", "brilliant", "crisp", "airy"), ("bright", 1)),
    **dict.fromkeys(("short", "pluck", "plucky", "stab", "staccato"), ("held", -1)),
    **dict.fromkeys(("long", "sustained", "pad", "held", "steady"), ("held", 1)),
    **dict.fromkeys(("dry", "tight"), ("tail", -1)),
    **dict.fromkeys(("wet", "tail", "spacious", "ringing"), ("tail", 1)),
    **dict.fromkeys(("punchy", "fast", "hard", "snappy", "percussive"), ("attack", -1)),
    **dict.fromkeys(("slow", "swell", "gentle", "fading"), ("attack", 1)),
    **dict.fromkeys(("wide", "stereo", "big"), ("width", 1)),
    **dict.fromkeys(("mono", "narrow", "centred", "centered"), ("width", -1)),
    **dict.fromkeys(("noisy", "gritty", "dirty", "distorted", "breathy"), ("noise", 1)),
    **dict.fromkeys(("clean", "pure", "smooth", "simple"), ("noise", -1)),
    **dict.fromkeys(("deep", "sub", "heavy", "fat", "low"), ("low", 1)),
    **dict.fromkeys(("thin", "light"), ("low", -1)),
}  # fmt: skip
# Turkish words, with the Turkish letters folded to ASCII, for the same measures as above
TURKISH = {
    "sicak": "warm", "yumusak": "soft", "karanlik": "dark", "parlak": "bright", "keskin": "sharp",
    "kisa": "short", "uzun": "long", "sert": "hard", "yavas": "slow", "kalin": "deep",
    "ince": "thin", "genis": "wide", "dar": "narrow", "temiz": "clean", "gurultulu": "noisy",
    "kirli": "dirty",
}  # fmt: skip


def wishes(text: str) -> list[tuple[str, str, int]]:
    """(word, measure, direction) of a description such as 'dark, short, wide' or 'sert kalın'."""
    out = []
    for word in re.findall(r"[a-z]+", units.plain(text)):
        if word in ("and", "a", "but", "very", "more", "sound", "with", "bas", "ses", "ve", "cok"):
            continue
        word = TURKISH.get(word, word)
        if word not in WORDS:
            known = ", ".join(sorted(w for w in WORDS))
            raise ValueError(f"no measure for {word!r}. After the ':' use words of {known}")
        out.append((word, *WORDS[word]))
    if not out:
        raise ValueError("say after the ':' how it should sound, as in 'sytrus bass: dark, short'")
    asked: dict[str, int] = {}
    for word, what, more in out:
        if asked.setdefault(what, more) != more:
            raise ValueError(f"{word!r} asks for the opposite of another word for {what}")
    return out


def _folder() -> Path:
    return paths.data_dir() / "auditions"


def _index() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads((_folder() / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _key(source: str, note: int) -> str:
    path, part = graft.split(source)
    st = path.stat()
    text = f"{VERSION}|{path}|{part}|{st.st_size}|{st.st_mtime_ns}|{note}"
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def stage() -> Path:
    """A project with nothing in it: FL's own empty one."""
    for folder in produce._template_dirs():
        for f in sorted(folder.rglob("Empty.flp"), key=lambda f: len(f.parts)):
            try:
                if not graft.slots(flp.Flp.open(f), 0):
                    return f
            except flp.FlpError:
                continue
    return produce._template("auto")


def _score(source: str, note: int) -> dict[str, Any]:
    low = note - 24 if note >= 48 else note
    events = [[0, HELD_S, note, 100], [NEXT_S, HELD_S, low, 100]]
    return {
        "tempo": 120,
        "channels": [{"name": "Audition", "preset": source, "insert": 1, "events": events}],
        "sections": [[0, "Audition"]],
    }


def _record(
    todo: list[tuple[str, str, int]],
    popen: Callable[..., Any] | None,
    folder: Path | None = None,
) -> dict[str, Path | str]:
    """Render `(key, source, note)` presets; key -> its recording, or why there is none."""
    out: dict[str, Path | str] = {}
    folder = folder or _folder()
    folder.mkdir(parents=True, exist_ok=True)
    base = stage()
    with paths.scratch() as tmp:
        projects: list[Path] = []
        for key, source, note in todo:
            project = Path(tmp) / f"{key}.flp"
            try:
                flp.build_from_score(base, _score(source, note), project)
                projects.append(project)
            except (OSError, ValueError) as exc:
                out[key] = str(exc)

        def run(batch: list[Path]) -> None:
            if not batch:
                return
            how: dict[str, Any] = {"popen": popen} if popen else {}
            slow = ""
            try:
                made = render.render(
                    batch[0],
                    "flac",
                    beside=batch[1:],
                    out_dir=folder,
                    per_file=PATIENCE_S,
                    keep=False,
                    **how,
                )
                files = [made["audio"], *made.get("stems", [])]
                out.update({Path(f).stem: Path(f) for f in files})
            except ValueError as exc:
                if isinstance(exc, render.TooSlow):
                    slow = exc.name
                    out[slow] = f"too slow: FL needs more than {PATIENCE_S:.0f} s for one note"
                elif len(batch) == 1:
                    out[batch[0].stem] = str(exc)
                left = []
                for p in batch:
                    file = folder / f"{p.stem}.flac"
                    if p.stem not in out and file.is_file() and render.whole(file, p):
                        out[p.stem] = file
                    elif p.stem not in out:
                        left.append(p)
                    else:
                        file.unlink(missing_ok=True)
                if slow:
                    run(left)
                else:  # one preset can take FL down with it: find which
                    run(left[: len(left) // 2])
                    run(left[len(left) // 2 :])

        run(projects)
    return out


def _envelope(np: Any, x: Any, fs: int) -> Any:
    """Level in dB for every 5 ms."""
    step = max(1, int(0.005 * fs))
    n = len(x) // step
    power = (x[: n * step] ** 2).sum(axis=1).reshape(n, step).mean(axis=1)
    return 10 * np.log10(power + 1e-12)


def _bands(np: Any, mono: Any, fs: int) -> Any:
    """Share of the power in each of 40 bands, even in pitch, in dB."""
    window = np.hanning(len(mono))
    power = np.abs(np.fft.rfft(mono * window)) ** 2
    hz = np.fft.rfftfreq(len(mono), 1 / fs)
    edges = np.geomspace(*_HZ, _BANDS + 1)
    total = power.sum() + 1e-18
    rows = [power[(hz >= a) & (hz < b)].sum() for a, b in zip(edges, edges[1:], strict=False)]
    return 10 * np.log10(np.array(rows) / total + 1e-7)


def measure(x: Any, fs: int, low_at: float | None = NEXT_S) -> dict[str, Any] | None:
    """The sound of one held note. `low_at`: when the same sound plays two octaves lower."""
    np, _, _ = audio._libs()
    if x.ndim == 1:
        x = x[:, None]
    first = x[: int((low_at or NEXT_S) * fs)]
    env = _envelope(np, first, fs)
    if not len(env) or env.max() < -70:
        return None
    top = float(env.max())
    start = int(np.argmax(env > top - 40))
    peak = start + int(np.argmax(env[start:] >= top - 3))
    end = min(len(env) - 1, start + int(HELD_S / 0.005) - 10)
    held = float(max(env[end] - top, -60.0))
    after = env[end + 10 :]
    quiet = np.flatnonzero(after < top - 40)
    tail = (int(quiet[0]) if len(quiet) else len(after)) * 0.005
    a, b = int(start * 0.005 * fs), int((start * 0.005 + HELD_S) * fs)
    note = first[a:b]
    mono = note.mean(axis=1)
    bands = _bands(np, mono, fs)
    share = 10 ** (bands / 10)
    centres = np.sqrt(np.geomspace(*_HZ, _BANDS + 1)[:-1] * np.geomspace(*_HZ, _BANDS + 1)[1:])
    side = (note[:, 0] - note[:, 1]) / 2 if note.shape[1] == 2 else np.zeros(len(note))
    size = 2048
    frames = mono[: len(mono) // size * size].reshape(-1, size) * np.hanning(size)
    power = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).mean(axis=0)[4:] + 1e-14
    out = {
        "level_db": round(top, 1),
        "attack": round((peak - start) * 5.0, 0),  # ms
        "held": round(held, 1),  # dB, the end of the note against its peak
        "tail": round(tail, 2),  # s until it is 40 dB down
        "bright": round(float(np.exp((np.log(centres) * share).sum() / share.sum())), 0),  # Hz
        "width": round(
            float(10 * np.log10((side**2).mean() / (mono**2).mean() + 1e-6)), 1
        ),  # dB, side against mid
        "noise": round(float(10 * np.log10(np.exp(np.log(power).mean()) / power.mean())), 1),
        "low": round(float(10 * np.log10(share[centres < 160].sum() + 1e-6)), 1),
        "bands": [round(float(b), 1) for b in bands],
        "pitch": _pitch(first, fs),
    }
    if low_at is not None and len(x) > (low_at + 0.5) * fs:
        deep = x[int(low_at * fs) : int((low_at + HELD_S) * fs)].mean(axis=1)
        spread = 10 ** (_bands(np, deep, fs) / 10)
        level = 10 * math.log10(float((deep**2).mean()) + 1e-12)
        out["low"] = round(level + 10 * math.log10(float(spread[centres < 160].sum()) + 1e-6), 1)
    return out


def hear(
    wanted: dict[str, int], popen: Callable[..., Any] | None = None
) -> dict[str, dict[str, Any]]:
    """source -> `{"audio", "f": measures}` or `{"error"}` for `{source: note}`, from the
    recordings that are kept or from new ones."""
    index = _index()
    out: dict[str, dict[str, Any]] = {}
    keys: dict[str, str] = {}
    for source, note in wanted.items():
        try:
            keys[source] = _key(source, note)
        except (OSError, ValueError) as exc:
            out[source] = {"error": str(exc)}
    todo = [
        (key, source, wanted[source])
        for source, key in keys.items()
        if "error" not in index.get(key, {}) and not _audio(index.get(key))
    ]
    passing: set[str] = set()
    if todo:
        jobs.say(f"FL Studio plays {len(todo)} presets")
        made = _record(todo, popen)
        played = any(not isinstance(got, str) for got in made.values())
        for key, got in made.items():
            if isinstance(got, str):
                index[key] = {"error": got}
                if not (played or got.startswith("too slow") or "crashed" in got):
                    passing.add(key)  # FL played none of them: a full disk, FL not there
                continue
            x, fs = audio.load(got)
            f = measure(x, fs)
            index[key] = {"audio": str(got), "f": f} if f else {"error": "it is silent"}
        _keep({k: v for k, v in index.items() if k not in passing})
    return out | {source: index.get(key, {"error": "not heard"}) for source, key in keys.items()}


def _choose(
    found: list[dict[str, Any]], note: int, likely: Callable[[dict[str, Any]], float]
) -> tuple[dict[str, str], int]:
    """`{source: name}` of the presets to compare, every one that was heard before and the next
    `BATCH` of the others, and how many are left to hear. `likely` says from the measures that
    `voices` ships how well a preset fits: the best go first, one without measures counts as
    the middle one."""
    known = _index()
    old, new = {}, {}
    for p in found:
        try:
            key = _key(p["path"], note)
        except (OSError, ValueError):
            continue
        (old if "error" in known.get(key, {}) or _audio(known.get(key)) else new)[p["path"]] = p[
            "name"
        ]
    if len(new) > BATCH:
        fit = {s: likely(v) for s in new if (v := voices.known(s))}
        middle = sorted(fit.values())[(len(fit) - 1) // 2] if fit else 0.0
        new = dict(sorted(new.items(), key=lambda item: -fit.get(item[0], middle)))
    first = dict(list(new.items())[:BATCH])
    return {**old, **first}, len(new) - len(first)


def _audio(row: dict[str, Any] | None) -> bool:
    return bool(row and row.get("audio") and Path(row["audio"]).is_file())


def _keep(index: dict[str, dict[str, Any]]) -> None:
    files = sorted(_folder().glob("*.flac"), key=lambda f: f.stat().st_mtime, reverse=True)
    for old in files[KEEP:]:
        old.unlink(missing_ok=True)
    kept = {f.stem for f in files[:KEEP]}
    rows = {k: v for k, v in index.items() if k in kept or "error" in v and len(k) == 20}
    paths.write_whole(_folder() / "index.json", json.dumps(rows, separators=(",", ":")))


def _shares(values: list[float]) -> list[float]:
    """Where each value stands among all of them, 0 the lowest and 1 the highest."""
    if len(values) < 2:
        return [0.5] * len(values)
    ordered = sorted(values)
    return [
        (ordered.index(v) + (len(ordered) - 1 - ordered[::-1].index(v))) / 2 / (len(values) - 1)
        for v in values
    ]


def _row(name: str, source: str, score: float, heard: dict[str, Any]) -> dict[str, Any]:
    f = heard["f"]
    facts = {k: v for k, v in f.items() if k not in ("bands", "pitch")}
    return {
        "name": name,
        "path": source,
        "score": round(score, 2),
        **facts,
        "audio": heard["audio"],
    }


def by_words(
    found: list[dict[str, Any]], text: str, limit: int, popen: Callable[..., Any] | None = None
) -> dict[str, Any]:
    """The presets of `found` (rows of `library.list_presets`) that sound most like `text`."""
    wanted = wishes(text)
    shipped = {what: sorted(_plain(what, v[what]) for v in voices.table().values())
               for _, what, _ in wanted if what in voices.COLS}  # fmt: skip

    def likely(v: dict[str, Any]) -> float:
        shares = (
            (bisect.bisect(shipped[what], _plain(what, v[what])) / len(shipped[what]) - 0.5) * more
            for _, what, more in wanted
            if what in shipped
        )
        return sum(shares)

    names, left = _choose(found, NOTE, likely)
    heard = hear(dict.fromkeys(names, NOTE), popen)
    good = {s: h for s, h in heard.items() if h.get("f")}
    score = dict.fromkeys(good, 0.0)
    for _, what, more in wanted:
        values = [_plain(what, h["f"][what]) for h in good.values()]
        for source, share in zip(good, _shares(values), strict=True):
            score[source] += (share if more > 0 else 1 - share) / len(wanted)
    best = sorted(good, key=lambda s: -score[s])[:limit]
    return _answer([_row(names[s], s, score[s], good[s]) for s in best], heard, left)


def _plain(what: str, value: float) -> float:
    return math.log(max(20.0, value)) if what == "bright" else value


def _pitch(x: Any, fs: int) -> int | None:
    """The MIDI note of a sound, None when it has no clear pitch."""
    np, _, _ = audio._libs()
    mono = x.mean(axis=1) if x.ndim > 1 else x
    at = int(np.argmax(np.abs(mono)))
    part = mono[at : at + int(0.35 * fs)]
    if len(part) < int(0.05 * fs):
        return None
    part = part - part.mean()
    n = len(part)
    spec = np.abs(np.fft.rfft(part, 2 * n)) ** 2
    ac = np.fft.irfft(spec)[:n] / (1 - np.arange(n) / n * 0.999)
    ac = ac / (ac[0] + 1e-12)
    dips = np.flatnonzero(ac < 0.3)  # the peak at no lag at all ends here
    lo, hi = max(int(fs / 2100), int(dips[0]) if len(dips) else n), min(n - 1, int(fs / 30))
    if hi <= lo or ac[lo:hi].max() < 0.3:
        return None
    lag = lo + int(np.flatnonzero(ac[lo:hi] >= 0.9 * ac[lo:hi].max())[0])
    while lag + 1 < hi and ac[lag + 1] > ac[lag]:
        lag += 1
    return int(round(69 + 12 * math.log2(fs / lag / 440)))


def by_sound(
    found: list[dict[str, Any]],
    path: str | Path,
    limit: int,
    popen: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """The presets of `found` closest to a recorded sound, each played at the pitch it has."""
    x, fs = audio.load(Path(path).expanduser())
    seed = measure(x[: int(NEXT_S * fs)], fs, None)
    if seed is None:
        raise ValueError(f"{Path(path).name} is silent at its start")
    pitch = seed["pitch"]
    names, left = _choose(
        found,
        NOTE,
        lambda v: -_shape(seed, v) - abs(math.log2(seed["bright"] / max(20, v["bright"]))),
    )
    heard = hear(dict.fromkeys(names, NOTE), popen)
    good = {s: h for s, h in heard.items() if h.get("f")}
    near = sorted(good, key=lambda s: distance(seed, good[s]["f"]))[:FINAL]
    if pitch:  # a bass preset often sounds an octave or two below the note
        notes = {s: pitch + NOTE - (good[s]["f"]["pitch"] or NOTE) for s in near}
        again = hear({s: max(12, min(108, n)) for s, n in notes.items()}, popen)
        good.update({s: h for s, h in again.items() if h.get("f")})
    away = {s: distance(seed, good[s]["f"]) for s in near}
    best = sorted(near, key=lambda s: away[s])[:limit]
    rows = [_row(names[s], s, 1 / (1 + away[s]), good[s]) for s in best]
    return {"seed": str(path), "seed_note": pitch, **_answer(rows, heard, left)}


def distance(a: dict[str, Any], b: dict[str, Any]) -> float:
    """0 for the same sound; about 1 is clearly another one."""
    ones, others = a["bands"], b["bands"]
    if a.get("pitch") and b.get("pitch"):  # the same sound on another note is moved, not changed
        up = round((a["pitch"] - b["pitch"]) * _BANDS / (12 * math.log2(_HZ[1] / _HZ[0])))
        others = [others[k - up] if 0 <= k - up < _BANDS else -70.0 for k in range(_BANDS)]
    apart = ((max(p, -50.0) - max(q, -50.0)) ** 2 for p, q in zip(ones, others, strict=True))
    return math.sqrt(sum(apart) / _BANDS) / 12 + _shape(a, b)


def _shape(a: dict[str, Any], b: dict[str, Any]) -> float:
    attack = abs(math.log2((a["attack"] + 10) / (b["attack"] + 10)))
    held = abs(max(a["held"], -40.0) - max(b["held"], -40.0))
    width = abs(max(a["width"], -30.0) - max(b["width"], -30.0))
    return attack / 8 + held / 40 + width / 60


def _answer(
    rows: list[dict[str, Any]], heard: dict[str, dict[str, Any]], left: int
) -> dict[str, Any]:
    cols = ["name", "score", "bright", "attack", "held", "tail", "width", "noise", "low",
            "path", "audio"]  # fmt: skip
    out: dict[str, Any] = {"cols": cols, "rows": [[r[c] for c in cols] for r in rows]}
    out["units"] = (
        "bright Hz, attack ms, held dB at the end of a 1 s note, tail s, width dB side to mid, "
        "noise and low dB"
    )
    failed = {Path(s.split("#")[0]).name: h["error"] for s, h in heard.items() if "error" in h}
    if failed:
        out["not_heard"] = dict(list(failed.items())[:8])
    if left:
        out["note"] = f"compared {len(heard)}, {left} not heard yet: call again to hear more"
    return out
