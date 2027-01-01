"""What the knobs of a plugin mean, learned from the plugin's own value texts.

FL knows a plugin parameter as a position from 0 to 1 and as the text the plugin shows for it.
The first value in real units on a parameter reads a table of positions and texts, and keeps it
in ~/.fl-mcp/knobs. From then on "-18 dB" is one write and at most a few small corrections.

A sweep ends where it began: each request that moves the knob also puts it back, and the value is
read again at the end, also when something fails on the way. Some plugins show a new value only
from the next request on. Their tables are read one position at a time."""

import bisect
import contextlib
import json
import math
import os
import re
import threading
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from fl_mcp import locks
from fl_mcp.paths import data_dir
from fl_mcp.units import UNITS, point

Call = Callable[[dict[str, Any]], Any]

MAX_POINTS, MAX_LATE, BATCH = 300, 49, 64
WATCHED = 1024  # parameters whose value is compared before and after a sweep
LEARN_S = 40.0  # many clients give up on a call after a minute
_LOCK = threading.Lock()

# ---- reading a value text

_ALIAS = {
    **UNITS,
    "dbfs": ("db", 1.0),
    "dbtp": ("db", 1.0),
    "msec": ("ms", 1.0),
    "msecs": ("ms", 1.0),
    "secs": ("ms", 1000.0),
    "second": ("ms", 1000.0),
    "seconds": ("ms", 1000.0),
    "hertz": ("hz", 1.0),
    "k": ("", 1000.0),
    "percent": ("%", 1.0),
    "semi": ("st", 1.0),
    "semis": ("st", 1.0),
    "octave": ("oct", 1.0),
    "octaves": ("oct", 1.0),
}
_NAMES = {"db": "dB", "hz": "Hz", "ratio": ":1"}
_TOL = {"db": 0.15, "hz": 1.0, "ms": 0.5, "%": 0.6, "st": 0.2, "ct": 1.0, "ratio": 0.1, "x": 0.05}
_INF = re.compile(r"([-+]?) ?(?:inf(?:inity|inite)?|\u221e)(?![a-z]) ?(.*)")
_NUMBER = re.compile(r"([lrx\u00d7]?) ?([-+]?) ?(\d+\.?\d*|\.\d+) ?(.*)")
_SILENT = {"silence", "silent", "mute", "muted", "off"}
_ON = {"on", "yes", "true", "enable", "enabled"}
_OFF = {"off", "no", "false", "disable", "disabled"}


class Value(NamedTuple):
    at: float  # in dB, Hz, ms, %, semitones, cents
    unit: str
    step: float  # what one more in the last digit would be


def _tidy(text: Any) -> str:
    return " ".join(point(str(text or "").lower().replace("\u2212", "-")).split())


def read(text: Any) -> Value | None:
    """'2.5 kHz' and '2.5k' -> 2500, '4:1' -> 4, '1:4' -> 0.25, 'L 30' -> -30. None for words
    and for what only looks like a number, as the note length 1/8."""
    s = re.sub(r"^%\s*([-+]?\.?\d[\d.]*)$", r"\1%", _tidy(text))  # '%50' is '50%'
    if m := _INF.fullmatch(s):
        sign, rest = m.groups()
        unit = "ratio" if rest.startswith(":") else _ALIAS.get(rest, ("db", 0))[0]
        return Value(-math.inf if sign == "-" else math.inf, unit, 0.0)
    m = _NUMBER.fullmatch(s)
    if m is None:
        return None
    head, sign, digits, rest = m.groups()
    rest = rest.replace(" ", "")
    at = float(sign + digits)
    step = 10.0 ** -len(digits.partition(".")[2])
    if rest.startswith(":"):
        other = re.fullmatch(r":(\d+\.?\d*)", rest)
        below = float(other[1]) if other else 0.0
        if not below or 1.0 not in (at, below):
            return None
        if below != 1:
            step = 10.0 ** -len(other[1].partition(".")[2]) / below**2  # type: ignore[index]
        return Value(at / below, "ratio", step)
    if rest.startswith("/") or re.search(r"\d", rest):
        return None
    word = re.split(r"[^a-z%\u00b0]", rest.replace("%", "% "), maxsplit=1)[0]
    if side := re.fullmatch(r"%\s*(l|r|left|right)", rest):  # '30% L' is a pan with a unit
        return Value(-at if side[1][0] == "l" else at, "%", step)
    if head in ("l", "r") or word in ("l", "r", "left", "right"):
        left = "l" in (head, word[:1])
        return Value(-abs(at) if left else abs(at), "%" if word == "%" else "", step)
    unit, scale = _ALIAS.get(word, (word, 1.0))
    return Value(at * scale, "x" if head else unit, step * scale)


def _say(number: float, unit: str) -> str:
    return f"{number:.4g}{'' if unit in ('%', 'ratio') else ' '}{_NAMES.get(unit, unit)}".strip()


def _between(a: float, b: float, va: float, vb: float, v: float) -> float:
    """Where from a to b the value passes v: along a logarithm for what doubles, else a line."""
    if min(va, vb, v) > 0 and max(va, vb) > 1.2 * min(va, vb):
        va, vb, v = math.log(va), math.log(vb), math.log(v)
    return a + (b - a) * (v - va) / (vb - va)


# ---- one parameter's table


class Aim(NamedTuple):
    x: float
    want: float | None  # None: a word
    label: str
    span: tuple[tuple[float, float], tuple[float, float]] | None  # (position, value) around it


class Scale:
    """The texts of a parameter over its positions, as numbers where they are numbers."""

    def __init__(self, points: list[list[Any]], late: bool = False) -> None:
        self.points = sorted((float(x), str(t)) for x, t in points)
        self.late = late
        self.runs: list[list[Any]] = []  # [first position, last position, text]
        for x, text in self.points:
            if self.runs and self.runs[-1][2] == text:
                self.runs[-1][1] = x
            else:
                self.runs.append([x, x, text])
        seen = [(x, v) for x, t in self.points if (v := read(t)) and math.isfinite(v.at)]
        units = Counter(v.unit for _, v in seen if v.unit)
        self.unit = units.most_common(1)[0][0] if units else ""
        kept = [(x, v) for x, v in seen if v.unit in (self.unit, "")]
        if len({v.at for _, v in kept}) < 2 or 2 * len(kept) <= len(seen):
            kept = []  # 808 Kick, 909 Snare: names that start with a number
        # A compressor may write its ratios as 1:4 throughout; next to 4:1 they mean expansion.
        self.turned = self.unit == "ratio" and all(v.at <= 1 for _, v in kept)
        self.curve = [
            (x, 1 / v.at if self.turned else v.at) for x, v in kept if v.at or not self.turned
        ]

    def value(self, text: str) -> float | None:
        v = read(text) if self.curve else None
        if v is None or not math.isfinite(v.at) or v.unit not in (self.unit, ""):
            return None
        return 1 / v.at if self.turned and v.at else v.at

    def digit(self, text: str) -> float:
        """What one more in the last digit of `text` is worth."""
        v = read(text)
        return 0.0 if v is None else v.step / v.at**2 if self.turned and v.at else v.step

    def fits(self, x: float, text: str) -> bool:
        """Whether this table can be the one of a plugin that shows `text` at x."""
        k = bisect.bisect_right(self.points, (x, "\uffff"))
        near = [t for _, t in self.points[max(0, k - 2) : k + 2]]
        if _tidy(text) in map(_tidy, near):
            return True
        got, around = self.value(text), [v for t in near if (v := self.value(t)) is not None]
        return got is not None and bool(around) and min(around) <= got <= max(around)

    def shows(self) -> str:
        """'off, 10 ms to 2.0 s', 'Drive A, Drive B, Drive C'"""
        parts: list[list[str]] = []
        number = False
        for _, _, text in self.runs:
            was, number = number, self.value(text) is not None
            if number and was:
                parts[-1][1:] = [text]
            else:
                parts.append([text])
        said = [" to ".join(p) for p in parts]
        return ", ".join(said[:24]) + (f" and {len(said) - 24} more" if len(said) > 24 else "")

    @staticmethod
    def _middle(run: list[Any]) -> float:
        lo, hi = run[:2]
        return lo if lo == 0 else hi if hi == 1 else (lo + hi) / 2

    def _named(self, text: str) -> list[list[Any]]:
        """The runs that show `text`, or the one word it can stand for."""
        want = _tidy(text)
        if same := [r for r in self.runs if _tidy(r[2]) == want]:
            return same
        for state, pick in ((_ON, max), (_OFF, min)):
            if want in state:
                if same := [r for r in self.runs if _tidy(r[2]) in state]:
                    return same
                numbers = {v for r in self.runs if (v := self.value(r[2])) is not None}
                if len(numbers) == 2:
                    return [r for r in self.runs if self.value(r[2]) == pick(numbers)]
        asked = read(text)
        if asked and not math.isfinite(asked.at):
            quiet = _SILENT if asked.at < 0 else set()
            return [
                r
                for r in self.runs
                if _tidy(r[2]) in quiet or (v := read(r[2])) and v.at == asked.at
            ]
        if asked and self.curve:
            return []
        words = [r for r in self.runs if self.value(r[2]) is None]
        key = re.sub(r"[\W_]", "", want)
        if not key:
            return []
        for fits in (str.__eq__, str.startswith, str.__contains__):
            hits = [r for r in words if fits(re.sub(r"[\W_]", "", _tidy(r[2])), key)]
            if len({r[2] for r in hits}) > 1:
                raise ValueError(f"'{text}' could be {', '.join(sorted({r[2] for r in hits}))}")
            if hits:
                return hits
        return []

    def aim(self, text: str, near: float) -> Aim:
        """The position that should show `text`; `near` decides where several do."""

        def far(run: Any) -> float:
            return max(run[0] - near, near - run[1], 0.0)

        want = read(text)
        if want and want.unit and self.unit and self.curve and want.unit != self.unit:
            raise ValueError(f"the parameter is in {self.unit}, not {want.unit}")
        if named := self._named(text):
            run = min(named, key=far)
            return Aim(self._middle(run), self.value(run[2]), run[2], None)
        if want is None or not self.curve:
            raise ValueError(f"cannot read '{text}' as one of its values: {self.shows()}")
        goal = want.at
        low, high = min(v for _, v in self.curve), max(v for _, v in self.curve)
        if want.unit == "ratio" and goal and not low < 1 < high:
            goal = max(goal, 1 / goal)
        if want.unit and not self.unit:
            if want.unit == "%" and 0 <= low < high <= 1:
                goal /= 100
            elif not low <= goal <= high or high <= 1 and low >= 0:
                raise ValueError(
                    f"it shows plain numbers ({self.shows()}), so '{text}' has no place on it: "
                    "give a number in that range, or value 0-1"
                )
        numbers = [(v, r) for r in self.runs if (v := self.value(r[2])) is not None]
        if flat := [r for v, r in numbers if math.isclose(v, goal, abs_tol=1e-9)]:
            return Aim(self._middle(min(flat, key=far)), goal, text, None)
        spans = [
            (a, b)
            for a, b in zip(self.curve, self.curve[1:], strict=False)
            if (a[1] - goal) * (b[1] - goal) < 0
        ]
        if spans:
            a, b = min(spans, key=lambda s: far((s[0][0], s[1][0])))
            return Aim(_between(a[0], b[0], a[1], b[1], goal), goal, text, (a, b))
        end = low if goal < low else high
        return Aim(
            self._middle(min((r for v, r in numbers if v == end), key=far)), goal, text, None
        )


# ---- the tables on disk: raw texts, so that a better reader also reads the old ones


def _slug(plugin: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", plugin.lower()).strip("-")[:48] or "plugin"


def _file(plugin: str) -> Path:
    name = f"{_slug(plugin)}-{zlib.crc32(plugin.encode()):08x}.json"
    return data_dir() / "knobs" / name


def _tables(plugin: str) -> dict[str, Any]:
    try:
        found = json.loads(_file(plugin).read_text(encoding="utf-8"))["knobs"]
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def recall(plugin: str, p: int, name: str) -> Scale | None:
    """The table of a parameter, or None when it was never read or the file is damaged."""
    try:
        row = _tables(plugin)[f"{p}:{name}"]
        scale = Scale(row["points"], bool(row.get("late")))
        return scale if len(scale.runs) > 1 else None
    except (KeyError, TypeError, ValueError):
        return None


def learned(plugin: str) -> list[str]:
    """The names of the parameters of a plugin that have a table, whatever the case of its name:
    FL's plugin list and the plugin itself can differ in that."""
    out: list[str] = []
    for path in sorted((data_dir() / "knobs").glob(f"{_slug(plugin)}-????????.json")):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["plugin"].casefold() == plugin.casefold():
                rows = data["knobs"].items()
                out += [key.partition(":")[2] for key, row in rows if len(row["points"]) > 1]
    return out


@contextlib.contextmanager
def _alone(folder: Path) -> Iterator[None]:
    """Every AI client has a server of its own, and one plugin's tables are one file."""
    with _LOCK, (folder / ".lock").open("a+b") as fh:
        held = locks.take(fh, 5)
        try:
            yield
        finally:
            if held:
                locks.give(fh)


def _keep(plugin: str, p: int, name: str, scale: Scale) -> None:
    path = _file(plugin)
    with contextlib.suppress(OSError):  # without the file the table is read again
        path.parent.mkdir(parents=True, exist_ok=True)
        with _alone(path.parent):
            _merge(path, plugin, p, name, scale)


def _merge(path: Path, plugin: str, p: int, name: str, scale: Scale) -> None:
    points = [[round(x, 6), t] for x, t in scale.points]
    row = {"points": points, **({"late": 1} if scale.late else {})}
    data = {"plugin": plugin, "knobs": {**_tables(plugin), f"{p}:{name}": row}}
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(
            json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
        )
        for attempt in range(3):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: someone is reading it
                time.sleep(0.02 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


# ---- the plugin in FL


class _Knob:
    """One parameter of the open project, through the API calls the bridge allows."""

    def __init__(self, plug: "_Plugin", p: int, name: str) -> None:
        self.plug, self.p, self.name = plug, p, name
        self.where = [plug.index, plug.slot, plug.slot < 0]
        self.text = ["plugins.getParamValueString", p, *self.where]
        self.value = ["plugins.getParamValue", p, *self.where]
        self.late: bool | None = None

    def to(self, x: float) -> list[Any]:
        index, slot, is_channel = self.where
        return ["plugins.setParamValue", x, self.p, index, slot, 0, is_channel]

    def put(self, x: float, late: bool) -> tuple[float, str]:
        """Write a position; what the plugin then has and shows."""
        if late:
            self.plug.ask(self.to(x))
            return tuple(self.plug.ask(self.value, self.text))  # type: ignore[return-value]
        return tuple(self.plug.ask(self.to(x), self.value, self.text)[1:])  # type: ignore[return-value]

    def learn(self) -> Scale:
        """Read the table. The knob is back where it was when this returns or raises."""
        self.home, playing, recording = self.plug.ask(
            self.value, ["transport.isPlaying"], ["transport.isRecording"]
        )
        if recording:
            raise ValueError(
                f"FL Studio is recording and would record the sweep that finds out what "
                f"'{self.name}' shows: stop recording first, or give value 0-1"
            )
        try:
            points = self._sweep()
        finally:
            self._back(bool(playing))
        if len(set(points.values())) < 2:
            shown = next(iter(points.values()))
            raise ValueError(
                f"'{self.name}' shows '{shown}' at every position: use value 0-1"
                if shown
                else "this plugin does not show the value as text; use value 0-1"
            )
        return Scale([[x, t] for x, t in points.items()], bool(self.late))

    def _back(self, playing: bool) -> None:
        now = math.nan
        for _ in range(3):
            self.plug.ask(self.to(self.home))
            now = self.plug.ask(self.value)[0]
            if abs(now - self.home) <= 1e-4 or playing:  # automation may move it meanwhile
                return
        raise ValueError(
            f"'{self.name}' did not go back to {self.home:.4f}, it is at {now:.4f}: "
            f"set value={self.home:.4f}"
        )

    def _look(self, xs: list[float]) -> list[str]:
        if self.late:
            return self._look_late(xs)
        texts: list[str] = []
        for k in range(0, len(xs), BATCH):
            part = xs[k : k + BATCH]
            asked = [c for x in [*part, part[0]] for c in (self.to(x), self.text)]
            got = self.plug.ask(*asked, self.to(self.home))[1::2]
            texts += got[: len(part)]
            if got[len(part)] != got[0]:  # the same position shows another text: it lags
                self.late = True
        if self.late is None:
            self.late = len(set(texts)) == 1 and self._lags(texts[0])
        return self._look_late(xs) if self.late else texts

    def _lags(self, shown: str) -> bool:
        return any(text != shown for text in self._look_late([0.0, 1.0, 0.5, 0.25, 0.75]))

    def _look_late(self, xs: list[float]) -> list[str]:
        self.plug.ask(self.to(xs[0]))
        return [self.plug.ask(self.text, self.to(x))[0] for x in [*xs[1:], self.home]]

    def _sweep(self) -> dict[float, str]:
        """17 positions, then halves of every interval the ones around it do not explain."""
        xs = [k / 16 for k in range(17)]
        points = dict(zip(xs, self._look(xs), strict=True))
        if len(set(points.values())) == 1:
            return points
        spans = list(zip(xs, xs[1:], strict=False))
        for depth in range(1, 8):
            spans = spans[: (MAX_LATE if self.late else MAX_POINTS) - len(points)]
            if not spans:
                break
            mids = [(a + b) / 2 for a, b in spans]
            points.update(zip(mids, self._look(mids), strict=True))
            missed = [
                (_miss(points[a], points[m], points[b], depth), a, m, b)
                for (a, b), m in zip(spans, mids, strict=True)
            ]
            spans = [
                (lo, hi)
                for miss, a, m, b in sorted(missed, reverse=True)
                for lo, hi in ((a, m), (m, b))
                if miss > 1 and points[lo] != points[hi]
            ]
        return points


def _miss(ta: str, tm: str, tb: str, depth: int) -> float:
    """How badly the texts at two positions foretell the one between them; up to 1 is well."""
    a, m, b = read(ta), read(tm), read(tb)
    if a and m and b and all(math.isfinite(v.at) for v in (a, m, b)):
        if m.at in (a.at, b.at):  # steps, unless the text has too few digits to tell
            return 0 if depth >= 4 or abs(a.at - b.at) <= 1.01 * m.step else 2
        rising = min(a.at, b.at) > 0 and max(a.at, b.at) > 1.2 * min(a.at, b.at)
        guess = math.sqrt(a.at * b.at) if rising else (a.at + b.at) / 2
        return abs(guess - m.at) / max(m.step, 0.005 * abs(m.at))
    if a or m or b:  # where a number turns into "off"
        return 3 if depth < 6 else 0
    return 3 if depth < 3 or depth < 4 and tm not in (ta, tb) else 0


class _Plugin:
    def __init__(self, call: Call, ref: dict[str, Any]) -> None:
        self.call, self.ref = call, ref
        self.index = int(ref["i"])
        self.slot = -1 if ref["t"] == "channel" else int(ref["s"])
        self.names: dict[str, list[list[Any]]] = {}
        self.plugin, self.count = "", 0

    def ask(self, *calls: list[Any]) -> list[Any]:
        return self.call({"o": "call", "x": 1, "c": list(calls)})

    def rows(self, find: str = "", start: int = 0, limit: int = 120) -> dict[str, Any]:
        req = {"o": "param", **self.ref, "a": "list", "f": find, "st": start, "n": limit}
        out = self.call(req)
        self.plugin, self.count = str(out["plugin"]), int(out["count"])
        return out

    def row(self, p: int) -> list[Any]:
        return self.rows("", p, 1)["rows"][0]

    def find(self, ref: Any) -> list[Any] | None:
        """The row of a parameter by index or name, chosen as the FL script does; None when it
        would complain, so that it can."""
        hits = self._hits(ref)
        return hits[0] if len(hits) == 1 else None

    def check(self, ref: Any) -> None:
        """Complain about a name before anything is written."""
        hits = self._hits(ref)
        if len(hits) > 1:
            names = ", ".join(f"{r[0]} {r[1]}" for r in hits[:8])
            raise ValueError(f"'{ref}' matches several parameters: {names}")
        if not hits:
            raise ValueError(f"no parameter '{ref}' on {self.plugin}: list them with find")

    def _hits(self, ref: Any) -> list[list[Any]]:
        if str(ref).strip().isdigit():
            p = int(ref)
            return [r for r in self.rows("", p, 1)["rows"] if r[0] == p]
        tokens = re.findall(r"[^\W_]+", str(ref).lower())
        if not tokens:
            return []
        longest = max(tokens, key=len)
        if longest not in self.names:
            found, at = [], 0
            while at is not None:
                page = self.rows(longest, at)
                found += page["rows"]
                at = page["next"]
            self.names[longest] = found
        want = "".join(tokens)
        keyed = [(re.sub(r"[\W_]", "", r[1].lower()), r) for r in self.names[longest]]
        for fits in (str.__eq__, str.startswith, str.__contains__):
            if hits := [r for key, r in keyed if fits(key, want)]:
                return hits
        return [r for key, r in keyed if len(tokens) > 1 and all(t in key for t in tokens)]

    def _values(self) -> list[float]:
        out: list[float] = []
        for k in range(0, min(self.count, WATCHED), 256):
            part = range(k, min(self.count, k + 256, WATCHED))
            where = [self.index, self.slot, self.slot < 0]
            out += self.ask(*(["plugins.getParamValue", p, *where] for p in part))
        return out

    @contextlib.contextmanager
    def watched(self) -> Iterator[list[str]]:
        """A knob can move others (a link, a macro, a sync switch): they go back too. Yields the
        names of those that moved, filled in at the end."""
        moved: list[str] = []
        first, again = self._values(), self._values()
        steady = {p: v for p, v in enumerate(first) if v == again[p]}  # meters move by themselves
        try:
            yield moved
        finally:
            for attempt in range(3):
                off = [p for p, v in enumerate(self._values()) if abs(steady.get(p, v) - v) > 1e-4]
                if not off or self.ask(["transport.isPlaying"])[0]:
                    break  # while playing it can be the song's automation, which is not undone
                if attempt == 0:
                    moved += [self.row(p)[1] for p in off[:8]]
                self.ask(*(_Knob(self, p, "").to(steady[p]) for p in off))

    def scale(self, row: list[Any], notes: dict[str, Any]) -> Scale:
        """Read the table of a parameter and keep it."""
        with self.watched() as moved:
            made = _Knob(self, row[0], row[1]).learn()
        _keep(self.plugin, row[0], row[1], made)
        notes["learned"].append(row[1])
        notes["moved"] += moved
        return made


@contextlib.contextmanager
def alone() -> Iterator[None]:
    """One call at a time turns the knobs of a plugin, whichever client it is from: a sweep puts
    back what the knobs were when it began."""
    file = data_dir() / "knobs.lock"
    file.parent.mkdir(parents=True, exist_ok=True)
    with open(file, "a+b") as held:
        if locks.take(held, LEARN_S) is False:
            raise ValueError("another call is still reading a plugin's knobs: try again later")
        try:
            yield
        finally:
            locks.give(held)


# ---- writing


@alone()
def write(call: Call, ref: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    """Settings as units.parse_settings gives them, in order; the answer of the bridge's `many`.

    `off` says how far a real value is from the one asked for, `range` what a parameter shows
    where that is too far, `learned` whose table was read for it, and `moved` what moved along
    and was put back."""
    plug = _Plugin(call, ref)
    out: dict[str, Any] = {}
    rows: list[Any] = [None] * len(items)
    waiting: list[tuple[int, dict[str, Any], tuple[list[Any], Scale, Aim] | None]] = []
    notes: dict[str, Any] = {"off": {}, "range": {}, "learned": [], "moved": []}
    until = time.monotonic() + LEARN_S

    def send() -> None:
        if not waiting:
            return
        batch, goals = [sent for _, sent, _ in waiting], [g for _, _, g in waiting]
        homes = iter(
            plug.ask(*(_Knob(plug, g[0][0], "").value for g in goals if g)) if any(goals) else ()
        )
        if len(items) == 1:
            got = call({"o": "param", **ref, "a": "set", **batch[0]})
            got["params"] = [got.pop("param")]
        else:
            got = call({"o": "param", **ref, "a": "many", "set": batch})
        out.update({k: v for k, v in got.items() if k != "params"})
        for (k, sent, goal), row in zip(waiting, got["params"], strict=True):
            if goal:
                row = _settle(plug, goal, row, next(homes), notes)
            elif "v" in sent and row[0] >= 0 and abs(row[2] - sent["v"]) > 0.002:
                row[2:4] = plug.row(row[0])[2:4]  # it shows a new value one request late
            rows[k] = row
        waiting.clear()

    def wrapper(item: dict[str, Any]) -> bool:
        return str(item.get("p")).strip().lower().startswith("fl:")

    for k, item in enumerate(items):
        if len(items) > 1 and not wrapper(item):
            try:
                plug.check(item["p"])
            except ValueError as exc:
                raise ValueError(f"item {k}: {exc}. Nothing was changed") from None
    for k, item in enumerate(items):
        row = None if wrapper(item) or item.get("r") is None else plug.find(item["p"])
        if row is None:
            waiting.append((k, item, None))
            continue
        text, scale = str(item["r"]), recall(plug.plugin, row[0], row[1])
        try:
            try:
                aim = scale.aim(text, row[2]) if scale else None
            except ValueError:
                aim = None
            if scale is None or aim is None:
                if waiting:  # what comes first can change what this one shows
                    send()
                    row = plug.row(row[0])
                if time.monotonic() > until:
                    raise ValueError(
                        f"{k} of {len(items)} settings are made; reading the scales of the others "
                        "takes longer than one call: send the rest again"
                    )
                if scale is None or not scale.fits(row[2], row[3]):
                    scale = plug.scale(row, notes)
                aim = scale.aim(text, row[2])
        except ValueError as exc:
            where = f"item {k} ({row[1]})" if len(items) > 1 else row[1]
            made = [r[1] for r in rows if r]
            left = f". Already set: {', '.join(made)}" if made else ""
            raise ValueError(f"{where}: {exc}{left}") from None
        waiting.append((k, {"p": row[0], "v": aim.x}, (row, scale, aim)))
    send()
    out["params"] = rows
    out.update({k: v for k, v in notes.items() if v})
    return out


def _settle(
    plug: _Plugin,
    goal: tuple[list[Any], Scale, Aim],
    row: list[Any],
    home: float,
    notes: dict[str, Any],
) -> list[Any]:
    """Compare what the plugin shows with what was asked for, and close the gap."""
    (p, name, *_), scale, aim = goal
    knob = _Knob(plug, p, name)
    x, value, text = aim.x, row[2], row[3]

    def told() -> bool:
        return _tidy(text) == _tidy(aim.label) if aim.want is None else scale.fits(x, text)

    if scale.late or not told():
        _, _, value, text = plug.row(p)
    if not told():  # the plugin shows something else than when its table was read
        try:
            scale = plug.scale(row, notes)
            aim = scale.aim(aim.label, x)
        except ValueError:
            knob.put(home, False)
            raise
        x = aim.x
        value, text = knob.put(x, scale.late)
    if aim.want is None:
        return [p, name, round(value, 3), text, int(_tidy(text) == _tidy(aim.label))]

    want, unit = aim.want, scale.unit
    best = (_gap(scale, text, want), x, value, text)
    if aim.span:
        a, b = aim.span
        for _ in range(4):
            got = scale.value(text)
            if got is None or abs(got - want) <= 0.5001 * scale.digit(text):
                break  # as close as the text can tell
            a, b = ((x, got), b) if (got < want) == (a[1] < b[1]) else (a, (x, got))
            if (a[1] - want) * (b[1] - want) >= 0 or b[0] - a[0] < 1e-6:
                break
            x = _between(a[0], b[0], a[1], b[1], want)
            value, text = knob.put(x, scale.late)
            best = min(best, (_gap(scale, text, want), x, value, text))
        if best[1] != x:
            knob.put(best[1], scale.late)
    gap, _, value, text = best
    ok = math.isfinite(gap) and gap <= 2 * max(abs(want) * 0.02, _TOL.get(unit, 0.01))
    if math.isfinite(gap) and gap > 1e-9:
        notes["off"][name] = _say(gap, unit)
    if not ok:
        notes["range"][name] = scale.shows()
    return [p, name, round(value, 3), text, int(ok)]


def _gap(scale: Scale, text: str, want: float) -> float:
    got = scale.value(text)
    return math.inf if got is None else abs(got - want)


# ---- learning on request

_LEAVE = re.compile(
    r"\b(random\w*|reset|init\w*|panic|clear|program|preset)\b|^midi cc|^reserved", re.I
)


@alone()
def learn(
    call: Call,
    ref: dict[str, Any],
    param: str | None = None,
    find: str = "",
    start: int = 0,
    limit: int = 40,
) -> dict[str, Any]:
    """Read the tables of a plugin's parameters ahead of use. A parameter named in `param` is read
    again also when its table is known."""
    plug = _Plugin(call, ref)
    if plug.ask(["transport.isPlaying"])[0]:
        raise ValueError("stop playback first: every knob is swept once, and that can be heard")
    if param is not None:
        row = plug.find(param)
        if row is None:
            raise ValueError(f"no single parameter fits '{param}': list them with find")
        page: dict[str, Any] = {"rows": [row], "next": None}
    else:
        page = plug.rows(find, start, limit)
    out: dict[str, Any] = {
        "plugin": plug.plugin,
        "count": plug.count,
        "cols": ["i", "name", "shows"],
    }
    done, skipped, following = [], [], page["next"]
    until = time.monotonic() + LEARN_S
    with plug.watched() as moved:
        for row in page["rows"]:
            if time.monotonic() > until:
                following = row[0]
                break
            scale = None if param is not None else recall(plug.plugin, row[0], row[1])
            if scale is None and param is None and _LEAVE.search(row[1]):
                skipped.append(row[1])  # a button: pressing it is not a look
                continue
            try:
                if scale is None:
                    scale = _Knob(plug, row[0], row[1]).learn()
                    _keep(plug.plugin, row[0], row[1], scale)
            except ValueError as exc:
                if param is not None or "did not go back" in str(exc) or "recording" in str(exc):
                    raise
                skipped.append(row[1])
                continue
            done.append([row[0], row[1], scale.shows()])
    out["rows"] = done
    out.update({k: v for k, v in (("skipped", skipped), ("moved", moved)) if v})
    out["next"] = following
    return out
