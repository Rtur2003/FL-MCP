"""Checks every layer against the FL Studio that is running and says what works and what does not.

Writes are small and always put back (a mixer volume, the tempo, one plugin parameter), so it is
safe to run on a real project. The report is plain JSON: send it when something is off."""

import json
import math
import platform
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fl_mcp import (
    __version__,
    audio,
    audition,
    clients,
    desk,
    draft,
    finish,
    flp,
    guides,
    install,
    library,
    listen,
    mixing,
    oneshot,
    paths,
    render,
    transcribe,
    uiload,
    units,
)
from fl_mcp.bridge import SCRIPT_VERSION

OK, FAIL, SKIP = "ok", "fail", "skip"
WINDOWS = ("mixer", "channels", "playlist", "roll", "browser")
LISTS = ("channels", "mixer", "patterns", "playlist", "plugins")
Call = Callable[[dict[str, Any]], Any]

# positions the mixer's curves are compared at, and how far FL may be from them
FADERS = (0.05, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 1.0)
BANDS = (0.1, 0.3, 0.5, 0.7, 0.9)
# FL updates its track meter and its linear peak about every 80 ms, each at its own moment
SHOWN_S = 0.1
STALL_S = 0.06  # readings further apart than this may have missed one of them
METER_S = (4.0, 12.0)  # listen this long, and on until the answer is clear
METER_TOL_DB = 0.3
METER_FAINT, METER_LOUD = 0.003, 0.316  # -50 and -10 dBFS: near 0 every scale is the same


class Skip(Exception):
    pass


def _near(a: Any, b: float, tol: float) -> bool:
    return isinstance(a, int | float) and abs(a - b) <= tol


class Run:
    def __init__(self, call: Call) -> None:
        self.call = call
        self.results: list[dict[str, Any]] = []
        self.ctx: dict[str, Any] = {}

    def check(self, name: str, fn: Callable[[], str]) -> bool:
        started = time.perf_counter()
        try:
            status, detail = OK, fn()
        except Skip as exc:
            status, detail = SKIP, str(exc)
        except Exception as exc:  # a failing check is a result, not a crash
            status, detail = FAIL, f"{type(exc).__name__}: {exc}"
        self.results.append(
            {
                "check": name,
                "status": status,
                "detail": detail,
                "ms": round((time.perf_counter() - started) * 1000),
            }
        )
        return status != FAIL

    # -- the checks

    def deep_load(self, name: str) -> str:
        """Load a plugin through FL's browser, see it appear, undo it, see it gone."""
        rows = self.ctx.get("mixer", {}).get("rows", [])
        track = next((r[0] for r in rows if r[0] >= 1), 1)
        before = len(uiload.inventory(self.call))
        try:  # a load is several undo entries: mark the place to come back to
            self.call({"o": "undo", "a": "mark"})
            marked = True
        except Exception:
            marked = False
        got = uiload.load(self.call, name, track)
        where = got["loaded"][0]
        self.call({"o": "undo", "a": "to"} if marked else {"o": "tr", "a": "undo"})
        if len(uiload.inventory(self.call)) > before:
            try:
                self.call({"o": "call", "c": [["general.undoUp"]]})
            except Exception:
                pass
        if len(uiload.inventory(self.call)) > before:
            raise RuntimeError(
                f"{where['plugin']} was loaded (mixer {track}, slot {where['slot']}) but undo "
                "did not remove it: delete it by hand"
            )
        return f"{where['plugin']} loaded on mixer {track} through the browser, then undone"

    def link(self) -> str:
        info = self.call({"o": "ping"})
        self.ctx["ping"] = info
        if info.get("ver") != SCRIPT_VERSION:
            raise RuntimeError(
                f"the script in FL is v{info.get('ver')} but this server needs v{SCRIPT_VERSION}: "
                "run `fl-mcp install`, then restart FL Studio"
            )
        how = "long payloads as files" if info.get("box") else "MIDI only"
        return f"FL {info.get('fl')} (API {info.get('api')}), script v{info['ver']}, {how}"

    def status(self) -> str:
        s = self.call({"o": "status"})
        self.ctx["status"] = s
        return (
            f"{s.get('bpm')} BPM, {s.get('n_ch')} channels, {s.get('n_pat')} patterns, "
            f"title '{s.get('title')}'"
        )

    def features(self) -> str:
        probe = self.call({"o": "probe"})
        has = probe.get("has", {})
        missing = sorted(k for k, v in has.items() if not v)
        if not probe.get("linked"):
            self.ctx["unlinked"] = True
        return f"{len(has) - len(missing)}/{len(has)} optional API functions" + (
            f"; missing: {', '.join(missing)}" if missing else ""
        )

    def lists(self) -> str:
        counts = []
        for kind in LISTS:
            out = self.call({"o": "list", "k": kind, "s": 0, "n": 200, "a": 0})
            counts.append(f"{kind} {len(out['rows'])}")
            self.ctx[kind] = out
        return ", ".join(counts)

    def _exact(self, read: list[Any]) -> float:
        """A value as FL holds it, to be written back after a check."""
        return self.call({"o": "call", "x": 1, "c": [read]})[0]

    def mixer_write(self) -> str:
        rows = self.ctx["mixer"]["rows"]
        row = next((r for r in rows if r[0] >= 1), None)
        if row is None:
            all_rows = self.call({"o": "list", "k": "mixer", "s": 1, "n": 1, "a": 1}).get(
                "rows", []
            )
            row = all_rows[0] if all_rows else None
        if row is None:
            raise Skip("no used mixer track besides the master")
        index, before = row[0], row[2]
        exact = self._exact(["mixer.getTrackVolume", index])  # a list has four places
        probe = 0.5 if abs(before - 0.5) > 0.05 else 0.6
        self.ctx["wrote"] = index
        try:
            now = self.call({"o": "set", "k": "mixer", "i": index, "p": {"volume": probe}})
            if not _near(now["vol"], probe, 0.02):
                # FL Studio 2025 commits active/routed mixer edits on the next UI/mixer tick
                # (~15-50 ms); re-read briefly before declaring a write mismatch.
                for _ in range(6):
                    time.sleep(0.05)
                    rows = self.call({"o": "list", "k": "mixer", "s": index, "n": 1, "a": 1}).get(
                        "rows", []
                    )
                    if rows and _near(rows[0][2], probe, 0.02):
                        now = {"vol": rows[0][2]}
                        break
            if not _near(now["vol"], probe, 0.02):
                raise RuntimeError(
                    f"wrote {probe}, FL reports {now['vol']} (track may be bound to automation)"
                )
        finally:
            self.call({"o": "set", "k": "mixer", "i": index, "p": {"volume": exact}})
        return f"track {index} volume {before} -> {probe} -> {before}"

    def tempo_write(self) -> str:
        before = self.call({"o": "status"})["bpm"]
        probe = before + 1 if before < 521 else before - 1
        try:
            now = self.call({"o": "tr", "a": "tempo", "v": probe})
            if not _near(now["bpm"], probe, 0.01):
                raise RuntimeError(f"wrote {probe}, FL reports {now['bpm']}")
        finally:
            self.call({"o": "tr", "a": "tempo", "v": before})
        return f"tempo {before} -> {probe} -> {before}"

    def rollback(self) -> str:
        """A checkpoint, then a level, a name and an EQ change, then back: all must return.

        FL's own undo takes back the level alone; the name and the EQ band are the journal's."""
        index = next((r[0] for r in self.ctx.get("mixer", {}).get("rows", []) if r[0] >= 1), 1)
        read = {
            "o": "call",
            "x": 1,
            "c": [
                ["mixer.getTrackName", index],
                ["mixer.getTrackVolume", index],
                ["mixer.getEqGain", index, 1, 1],
            ],
        }
        try:
            self.call({"o": "undo", "a": "mark"})
        except Exception as exc:
            if "undo history" in str(exc):
                raise Skip("this FL Studio does not report its undo history") from None
            raise
        name, vol, eq = self.call(read)
        probe = 0.5 if abs(vol - 0.5) > 0.05 else 0.6
        change = {"volume": probe, "name": "FL MCP test"}
        returned = False
        try:
            self.call({"o": "set", "k": "mixer", "i": index, "p": change})
            self.call({"o": "eq", "i": index, "b": 1, "g": -3.0 if eq > -2.0 else 0.0})
            back = self.call({"o": "undo", "a": "to"})
            for _ in range(7):  # FL commits a mixer edit on its next tick
                now = self.call(read)
                if now[0] == name and _near(now[1], vol, 0.02) and _near(now[2], eq, 0.1):
                    returned = True
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError(
                    f"rollback left track {index} at {now[1]:.2f} '{now[0]}' with its EQ at "
                    f"{now[2]:.1f} dB (was {vol:.2f} '{name}', {eq:.1f} dB); set back by hand"
                )
        finally:
            if not returned:  # also when FL stopped answering halfway
                was = {"volume": vol, "name": name}
                self.call({"o": "set", "k": "mixer", "i": index, "p": was})
                self.call({"o": "eq", "i": index, "b": 1, "g": eq})
        return (
            f"track {index} level, name and EQ changed, then {back['moved']} undo steps and "
            f"{back['restored']} restored values brought all three back"
        )

    def late_reads(self) -> str:
        """The places where FL shows a write late: the master's fader and EQ, and a mixer mute.

        The master's fader and EQ read back a tick late, so a level in dB or a band there
        cannot be found by reading it back; a mixer mute shows 20 to 70 ms after the write, so
        a mute and its undo in one moment used to leave the track muted (measured on FL Studio
        25.2.5)."""
        index = self.ctx.get("wrote") or 1
        read = {
            "o": "call",
            "x": 1,  # the fader as FL holds it: a reading rounded to four places is a step off
            "c": [
                ["mixer.getTrackVolume", 0],
                ["mixer.getTrackVolume", 0, 1],
                ["mixer.isTrackMuted", index],
            ],
        }
        vol, db, muted = self.call(read)
        muted = int(bool(muted))
        parts = []
        if isinstance(db, (int, float)) and db > -40.0:
            try:
                self.call({"o": "gain", "t": "mixer", "i": 0, "d": -1.0})
                time.sleep(0.1)
                now = self.call(read)[1]
            finally:
                self.call({"o": "set", "k": "mixer", "i": 0, "p": {"volume": vol}})
            if not _near(now, db - 1.0, 0.1):
                raise RuntimeError(
                    f"asked for the master 1 dB lower ({db - 1.0:.1f} dB), FL reports "
                    f"{now:.1f} dB; it is set back to {db:.1f} dB (reinstall the script: "
                    "fl-mcp install)"
                )
            parts.append(f"master {db:.1f} -> {now:.1f} -> {db:.1f} dB")
        band = self.master_band()
        if band:
            parts.append(band)
        back = {"o": "set", "k": "mixer", "i": index, "p": {"mute": muted}}
        try:
            self.call({"o": "set", "k": "mixer", "i": index, "p": {"mute": 1 - muted}})
            self.call(back)
        except Exception:
            time.sleep(0.2)
            self.call(back)  # the track must not stay flipped because a request failed
            raise
        time.sleep(0.4)  # past the time FL takes to show a mute, and the script's second write
        now = int(bool(self.call(read)[2]))
        if now != muted:
            self.call({"o": "set", "k": "mixer", "i": index, "p": {"mute": muted}})
            raise RuntimeError(
                f"a mute and its undo in one moment left track {index} "
                f"{'muted' if now else 'unmuted'}; it is set back (reinstall the script: "
                "fl-mcp install)"
            )
        parts.append(f"track {index} muted and unmuted at once, left as it was")
        return ", ".join(parts)

    def master_band(self) -> str:
        """Move the middle band of the master's EQ, read it a moment later, roll it back.

        Only where the rollback is exact: a script that journals EQ moves (version 9) on an
        FL that reports its undo history. An older script would leave the band where it put
        it."""
        if (self.ctx.get("ping") or {}).get("ver", 0) < 9:
            return ""
        read = {"o": "call", "c": [["mixer.getEqFrequency", 0, 1, 1], ["mixer.getEqGain", 0, 1, 1]]}
        try:
            hz, db = self.call(read)
            mark = self.call({"o": "undo", "a": "mark"})["mark"]
        except Exception:
            return ""
        if not (isinstance(hz, int | float) and isinstance(db, int | float)):
            return ""
        want_hz = 2500.0 if abs(hz - 2500.0) > 250.0 else 1000.0
        want_db = db - 2.0 if db > -15.0 else db + 2.0
        try:
            self.call({"o": "eq", "i": 0, "b": 1, "f": want_hz, "g": want_db})
            time.sleep(0.1)
            now_hz, now_db = self.call(read)
        finally:
            self.call({"o": "undo", "a": "to", "n": mark})
        time.sleep(0.3)
        self.call(read)  # after an undo the master's first read is still the old one
        left_hz, left_db = self.call(read)
        if not (_near(left_hz, hz, 0.01) and _near(left_db, db, 0.01)):
            self.call({"o": "eq", "i": 0, "b": 1, "f": hz, "g": db})
            raise RuntimeError(
                f"the rollback left the master's EQ band 2 at {left_hz} Hz {left_db} dB; it "
                f"is set back to {hz} Hz {db} dB"
            )
        if not (_near(now_hz, want_hz, want_hz * 0.02) and _near(now_db, want_db, 0.2)):
            raise RuntimeError(
                f"asked for the master's EQ band 2 at {want_hz:.0f} Hz {want_db:+.1f} dB, FL "
                f"reports {now_hz} Hz {now_db} dB; it is rolled back (reinstall the script: "
                "fl-mcp install)"
            )
        return f"master EQ band 2 at {want_hz:.0f} Hz {want_db:+.1f} dB and back"

    def feed_mark(self) -> None:
        """Where the change feed stands before this run writes anything."""
        try:
            self.ctx["feed"] = self.call({"o": "changes", "raw": 1})
        except Exception:
            pass

    def change_feed(self) -> str:
        """The writes of the checks above must not come back as edits made by hand."""
        before, index = self.ctx.get("feed"), self.ctx.get("wrote")
        if before is None or index is None:
            raise Skip("needs the mixer write check")
        time.sleep(0.3)  # FL reports a write back within tens of milliseconds
        after = self.call({"o": "changes", "since": before["e"], "raw": 1})
        sent, own, lag = after["reports"]
        if sent == before["reports"][0]:
            raise Skip("this FL Studio sent no report for a mixer edit, so hand edits go unseen")
        by_hand = after.get("mixer")
        if isinstance(by_hand, list) and index in by_hand:
            raise RuntimeError(
                f"this run's own edit of track {index} came back as an edit made by hand"
            )
        return (
            f"{sent} reports from FL, {own} of them this server's own edits "
            f"(FL reported the last one {lag} ms after the write)"
        )

    def mixer_laws(self) -> str:
        """The curves this server writes dB and Hz with, against what this FL shows for them.

        The master cannot be searched by reading it back, and projects are written without FL,
        so both rely on FL's curves as measured on 25.2.5. One request moves the fader and an
        EQ band of an insert nothing uses and puts them back: nothing of it is heard."""
        used = {r[0] for r in self.ctx["mixer"]["rows"]}
        last = self.call({"o": "call", "c": [["mixer.trackCount"]]})[0] - 2
        i = next((n for n in range(last, 0, -1) if n not in used), None)
        if i is None:
            raise Skip("every insert of the mixer is in use")
        laws = (
            ("fader", "TrackVolume", (), FADERS, mixing.fader_db, "dB", lambda want: 0.05),
            ("EQ gain", "EqGain", (1,), BANDS, lambda v: (v - 0.5) * 36, "dB", lambda want: 0.05),
            (
                "EQ frequency",
                "EqFrequency",
                (1,),
                BANDS,
                lambda v: 10 + 159.9 * (101**v - 1),
                "Hz",
                lambda want: want * 0.01,
            ),
        )
        read = [[f"mixer.get{fn}", i, *band] for _, fn, band, *_ in laws]
        was = self.call({"o": "call", "x": 1, "c": read})
        back = [
            [f"mixer.set{fn}", i, *band, v] for (_, fn, band, *_), v in zip(laws, was, strict=True)
        ]
        moves = [
            move
            for _, fn, band, at, *_ in laws
            for v in at
            for move in ([f"mixer.set{fn}", i, *band, v], [f"mixer.get{fn}", i, *band, 1])
        ]
        try:
            shown = self.call({"o": "call", "x": 1, "c": moves + back})[1 : len(moves) : 2]
        except Exception:
            self.call({"o": "call", "c": back})
            raise
        left = self.call({"o": "call", "x": 1, "c": read})
        if any(not _near(a, b, 1e-6) for a, b in zip(left, was, strict=True)):
            raise RuntimeError(f"insert {i} was left at {left} (fader, EQ gain, EQ frequency)")
        parts, off = [], []
        for name, _, _, at, law, unit, tol in laws:
            got, shown = shown[: len(at)], shown[len(at) :]
            diffs = [abs(x - law(v)) for x, v in zip(got, at, strict=True)]
            worst = max(range(len(at)), key=diffs.__getitem__)
            want = law(at[worst])
            if any(d > tol(law(v)) for d, v in zip(diffs, at, strict=True)):
                off.append(f"{name} at {at[worst]} is {got[worst]:.2f} {unit}, not {want:.2f}")
            if unit == "Hz":
                share = max(d / law(v) for d, v in zip(diffs, at, strict=True))
                parts.append(f"{name} within {share:.3%}")
            else:
                parts.append(f"{name} within {max(diffs):.3f} {unit}")
        if off:
            raise RuntimeError(
                f"this FL Studio has other mixer curves than FL-MCP writes with: {'; '.join(off)}. "
                "Levels and EQ moves on the master and in written projects are off by as much"
            )
        return f"on insert {i}: {', '.join(parts)}; put back"

    def meter_scale(self, deep: bool) -> str:
        """FL's track meter, read by the scale of mixing.amplitude, against its linear peak.

        Both show the peak since their last update, each at its own moment. So a meter value
        that rose is never above the highest linear peak shown around it, whatever plays, and
        over enough of them one is equal to it."""
        status = self.call({"o": "status"})
        if status.get("rec"):
            raise Skip("FL Studio is set to record")
        if not status["play"] and not deep:
            raise Skip("nothing plays: start playback, or run it with --deep, and it is measured")
        listen = self._meters if status["play"] else self._meters_of_a_quieter_playback
        found = _against_linear(listen())
        if sum(e > METER_TOL_DB for e in found) > 1:  # said only when a second take shows it too
            found = _against_linear(listen())
        over = [e for e in found if e > METER_TOL_DB]
        if len(over) > 1:
            raise RuntimeError(
                f"by the scale FL-MCP reads it with, FL's track meter shows up to {max(over):.1f} "
                "dB more than its linear peak: this FL Studio has another meter scale, so the "
                "peaks of single tracks are wrong (the master's is not)"
            )
        if not found:
            raise Skip("nothing on the master rose to a peak between -50 and -10 dBFS")
        if over or max(found) < -METER_TOL_DB:
            raise Skip(
                f"{len(found)} meter values were compared and the nearest is {max(found):+.1f} dB "
                "from the linear peak: too little to tell. Stop at a busier part of the song and "
                "run it with --deep, which plays 12 dB lower"
            )
        return (
            f"{len(found)} meter values, none above FL's linear peak and the nearest "
            f"{max(found):+.2f} dB from it"
        )

    def _meters_of_a_quieter_playback(self) -> list[tuple[float, float, float]]:
        """Plays from where the song stands, 12 dB lower: more of it is where the scales differ."""
        read = [["mixer.getTrackVolume", 0], ["transport.getSongPos", 2]]
        fader, position = self.call({"o": "call", "x": 1, "c": read})
        try:
            self.call({"o": "gain", "t": "mixer", "i": 0, "d": -12.0})
            self.call({"o": "tr", "a": "play"})
            time.sleep(0.2)
            return self._meters()
        finally:
            self.call({"o": "tr", "a": "stop"})
            self.call({"o": "set", "k": "mixer", "i": 0, "p": {"volume": fader}})
            self.call({"o": "call", "c": [["transport.setSongPos", position, 2]]})

    def _meters(self) -> list[tuple[float, float, float]]:
        """(time, linear peak, meter value) of the master, as often as the bridge answers."""
        rows: list[tuple[float, float, float]] = []
        start = time.monotonic()
        look, end = start + METER_S[0], start + METER_S[1]
        while (now := time.monotonic()) < end:
            if now >= look:
                found = _against_linear(rows)
                over = sum(e > METER_TOL_DB for e in found)
                clear = over > 1 or (not over and found and max(found) >= -0.05)
                if clear or max(r[1] for r in rows) < METER_FAINT:
                    break
                look = now + 0.5
            got = self.call({"o": "peaks", "t": [0]})
            if not isinstance(got.get("m"), int | float):
                raise Skip("this FL Studio does not report its linear peak")
            rows.append((time.monotonic(), float(got["m"]), float(got["p"][0])))
        return rows

    def staging(self) -> str:
        info = draft.brief()
        if not info["draft"]:
            return "draft mode off: edits go to FL at once"
        return f"draft mode on, {len(info['pending'])} staged edits wait for apply"

    def playbooks(self) -> str:
        empty = [key for key in guides.TOPICS if not guides.body(key).strip()]
        if empty:
            raise RuntimeError(f"playbooks without text: {', '.join(empty)}")
        return f"{len(guides.TOPICS)} playbooks (fl_api module=guide, fl://guide/<key>, prompts)"

    def listening(self) -> str:
        why = listen.missing()
        if why:
            raise Skip(why)
        try:
            x, fs, device = listen.capture(0.3)
        except listen.ListenError as exc:
            raise Skip(str(exc)) from None
        return f"{len(x) / fs:.1f} s recorded from '{device}' (fl_mix action=listen)"

    def plugin_params(self) -> str:
        out = self.ctx["plugins"]
        cols = out["cols"]
        rows = [dict(zip(cols, r, strict=False)) for r in out["rows"]]
        pick = next((r for r in rows if r.get("params")), None)
        if pick is None:
            raise Skip("no plugin with parameters in the project: add one and run again")
        where = "channel" if pick["at"] == "c" else "mixer"
        self.ctx["plugin"] = (where, pick["idx"], pick["slot"])
        listing = self.call(
            {
                "o": "param",
                "t": where,
                "i": pick["idx"],
                "s": pick["slot"],
                "a": "list",
                "f": "",
                "st": 0,
                "n": 60,
            }  # fmt: skip
        )
        self.ctx["params"] = listing
        return f"{pick['plugin']} ({where} {pick['idx']}): {len(listing['rows'])} parameters shown"

    def effect_slots(self) -> str:
        """The slots each mixer track holds, and the switch of one effect there and back.

        From FL 26.2 on FL answers 1 for an effect that is on, where the script says muted: both
        are read, so a switch that works the other way round is seen."""
        tracks = self.call({"o": "call", "c": [["mixer.trackCount"]]})[0] - 1
        ask = [["mixer.getSlotCount", i] for i in range(min(tracks, 64))]
        try:
            held = self.call({"o": "call", "c": ask})
        except Exception:  # before FL 26.2 every track has the same number
            held = []
        told = self.call({"o": "probe"})["n_slots"]
        if held and told > min(held):
            raise RuntimeError(f"a track holds {min(held)} slots, the script counts on {told}")
        count = f"{min(held)} to {max(held)} slots on a track" if held else f"{told} slots"
        cols = self.ctx["plugins"]["cols"]
        rows = [dict(zip(cols, r, strict=False)) for r in self.ctx["plugins"]["rows"]]
        found = sorted((r["idx"] == 0, r["idx"], r["slot"]) for r in rows if r["at"] == "m")
        if not found:
            return f"{count}; no effect in the project to switch"
        if self.call({"o": "status"})["play"]:
            return f"{count}; an effect is switched only while the song stands"
        _, i, slot = found[0]
        at = {"o": "param", "t": "mixer", "i": i, "s": slot}

        def state() -> tuple[int, int]:
            by_slot = {r[0]: r[2] for r in self.call({**at, "a": "io"})["fx_slots"]}
            muted = by_slot[slot]
            own = [["mixer.getPluginMuteState", i, slot]]
            return muted, 1 - self.call({"o": "call", "c": own})[0] if held else muted

        was, own = state()
        if was != own:  # nothing is switched by a script that reads the switch wrongly
            raise RuntimeError(
                f"track {i} slot {slot}: the script reads muted={was}, FL muted={own}"
            )
        try:
            self.call({**at, "p": "fl:mute", "v": 1 - was})
            time.sleep(0.1)
            now = state()
        finally:
            self.call({**at, "p": "fl:mute", "v": was})
        time.sleep(0.1)
        left = state()
        if left != (was, was):
            raise RuntimeError(f"track {i} slot {slot} was left {'muted' if left[1] else 'on'}")
        if now != (1 - was, 1 - was):
            raise RuntimeError(
                f"switched the effect of track {i} slot {slot} {'on' if was else 'off'}: the "
                f"script reads muted={now[0]}, FL muted={now[1]}; it is set back"
            )
        return f"{count}; the effect of track {i} slot {slot} switched and set back"

    def plugin_units(self) -> str:
        where, index, slot = self.ctx.get("plugin", (None, None, None))
        if where is None or "params" not in self.ctx:
            raise Skip("needs a plugin")
        for i, name, _, text, *_ in self.ctx["params"]["rows"]:
            parsed = units.parse_value(text)
            if parsed is None or not parsed[1]:
                continue
            req = {"o": "param", "t": where, "i": index, "s": slot, "a": "set", "p": i}
            at = [index, -1, 1] if where == "channel" else [index, slot, 0]
            exact = self._exact(["plugins.getParamValue", i, *at])
            try:
                got = self.call({**req, "r": text})["param"]  # [i, name, val, text, ok]
            finally:
                self.call({**req, "v": exact})
            if not got[4]:
                raise RuntimeError(f"could not solve '{name}' to its own text '{text}'")
            return f"'{name}' solved to {text} (FL shows {got[3]}) and restored"
        raise Skip("no parameter of this plugin shows a value with a unit (dB, Hz, ms...)")

    def presets(self) -> str:
        where, index, slot = self.ctx.get("plugin", (None, None, None))
        if where is None:
            raise Skip("needs a plugin")
        out = self.call({"o": "param", "t": where, "i": index, "s": slot, "a": "presets",
                         "st": 0, "n": 5})  # fmt: skip
        if not out.get("count"):
            raise Skip("this plugin reports no presets to the scripting API")
        names = ", ".join(str(r[1]) for r in out["rows"][:3])
        return f"{out['count']} presets, e.g. {names}"

    def windows(self) -> str:
        shown = []
        for w in WINDOWS:
            state = self.call({"o": "ui", "a": "win", "w": w, "v": "?"})
            shown.append(f"{w} {'open' if state.get('visible') else 'closed'}")
        return ", ".join(shown)

    def browser(self) -> str:
        out = self.call({"o": "ui", "a": "browser", "b": "caption"})
        return f"focused browser item: {out.get('item')!r}"

    def piano_roll(self) -> str:
        device, script = install.targets()
        if not paths.fl_user_dir().is_dir():
            raise Skip("FL Studio's user data folder was not found")
        if not script.is_file():
            raise RuntimeError(f"{script.name} is not installed: run `fl-mcp install`")
        state = paths.notes_dir() / "state.json"
        if not state.is_file():
            return "installed; never run: in the piano roll use Tools > Scripting > FL MCP once"
        age = (time.time() - state.stat().st_mtime) / 3600
        return f"installed; last run {age:.1f} h ago"

    def fl_midi(self) -> str:
        diag = install.diagnose_fl_midi()
        if not diag.get("configured"):
            issues = "; ".join(diag.get("issues") or []) or "not configured"
            raise Skip(issues)
        key = diag.get("fl_key") or diag.get("platform") or "ok"
        return f"F10 MIDI binding verified ({key})"

    def library_index(self) -> str:
        try:
            index = library.load()
        except ValueError as exc:
            raise Skip(str(exc)) from None
        return f"{len(index['samples'])} samples, {len(index['plugins'])} plugins indexed"

    def audio_tools(self) -> str:
        if not audio.available():
            raise Skip(f"not installed: {clients.install_command('audio')} (analysis and fl_audio)")
        return "numpy, scipy and soundfile are available"

    def renderer(self) -> str:
        info = render.status()
        if not info["command_line_render"]:
            raise Skip(f"FL's command-line render needs FL64.exe on Windows ({info['platform']})")
        return f"{info['fl_exe']}"

    def own_song(self) -> str:
        """Four bars of a kick and a hat on a mixer track each, from two sounds made here."""
        if not audio.available():
            raise Skip(f"not installed: {clients.install_command('audio')}")
        import soundfile

        folder = Path(self.ctx["scratch"])
        channels = []
        for n, (kind, first) in enumerate((("kick", 0.0), ("hat", 0.5))):
            wav = folder / f"{kind}.wav"
            soundfile.write(wav, oneshot.make(kind, seed=1), oneshot.FS)
            beats = [[first + k, 0.5, 60, 100] for k in range(16)]
            channels.append(
                {"name": kind.title(), "kind": "wav", "wav": str(wav), "insert": n + 1,
                 "events": beats}
            )  # fmt: skip
        score = {"tempo": 120, "time_unit": "beats", "channels": channels}
        path = folder / "song.flp"
        stage = audition.stage()
        flp.build_from_score(stage, score, path)
        song = flp.Flp.open(path)
        notes = _notes(song) - _notes(flp.Flp.open(stage))
        if notes != 32 or song.tempo != 120:
            raise RuntimeError(f"wrote 32 notes at 120 BPM, read {notes} at {song.tempo}")
        self.ctx["song"] = path
        return "a project with 2 sounds and 32 notes, written and read back"

    def _song(self) -> Path:
        if "song" not in self.ctx:
            raise Skip("no project to render")
        if render.find_fl() is None:
            raise Skip("needs FL Studio's FL64.exe")
        return self.ctx["song"]

    def hidden_render(self) -> str:
        song = self._song()
        made = render.render(song, "wav", out_dir=self.ctx["scratch"], split_mixer=True)
        heard = transcribe.hits(transcribe._mono(made["audio"]))
        found = [t for t, lane, _ in heard if lane == "kick"]
        late = [min((abs(t - k / 2) for t in found), default=9.0) * 1000 for k in range(16)]
        if max(late) > 15:
            raise RuntimeError(f"the kicks are up to {max(late):.0f} ms from where they were put")
        if len(made.get("stems", [])) != 2:
            raise RuntimeError(f"2 mixer tracks play, {len(made.get('stems', []))} stems came back")
        return (
            f"16 kicks, each within {max(late):.0f} ms, and 2 stems, in {made['seconds']:.0f} s "
            "on a hidden desktop"
        )

    def hidden_master(self) -> str:
        done = finish.master(self._song(), -14.0, -1.0, out_dir=self.ctx["scratch"])
        lufs, peak = done["final"]["lufs_i"], done["final"]["true_peak_db"]
        if abs(lufs + 14) > 0.5 or peak > -0.9:
            raise RuntimeError(f"asked for -14 LUFS under -1 dBTP, got {lufs} under {peak}")
        return f"asked for -14 LUFS under -1 dBTP, measured {lufs} under {peak}"

    def desktop(self) -> str:
        if not desk.enabled():
            raise Skip("off: `fl-mcp desktop on` lets the model see and press FL's screen")
        d = desk.get()
        s = d.status()
        if s["fl"] is None:
            raise RuntimeError(f"{s['backend']} backend works, but no FL window was found")
        return f"{s['backend']} backend; FL window '{s['fl']['title']}'"


def _notes(song: flp.Flp) -> int:
    return sum(len(e.data) // flp.NOTE.size for e in song.events if e.id == flp.NOTES)


def _against_linear(rows: list[tuple[float, float, float]]) -> list[float]:
    """How far, in dB, each meter value is above the highest linear peak shown around it.

    Only values above the one before: the meter falls at its own speed, so after a sound ends it
    shows more than there is. And only those the readings are complete around."""
    found = []
    i, before = 0, math.inf
    while i < len(rows):
        shown = rows[i][2]
        j = i
        while j + 1 < len(rows) and rows[j + 1][2] == shown:
            j += 1
        lo, hi = rows[i][0] - SHOWN_S, rows[j][0] + SHOWN_S
        if shown > before and rows[0][0] <= lo and rows[-1][0] >= hi:
            near = [r for r in rows if lo <= r[0] <= hi]
            top = max(r[1] for r in near)
            whole = all(b[0] - a[0] <= STALL_S for a, b in zip(near, near[1:], strict=False))
            if whole and METER_FAINT < top < METER_LOUD:
                found.append(20 * math.log10(mixing.amplitude(shown) / top))
        i, before = j + 1, shown
    return found


def run(call: Call, deep: str | None = None, renders: bool = False) -> dict[str, Any]:
    """All checks. deep names a plugin to load through the browser and undo again, and lets the
    project play for some seconds (it changes the project for a moment, so it is opt-in). renders
    makes a small song of its own and has a hidden FL Studio play it; no open FL is needed."""
    t = Run(call)
    if not t.check("link", t.link):
        for name in (
            "status",
            "features",
            "lists",
            "mixer write",
            "tempo write",
            "rollback",
            "late reads",
            "change feed",
            "mixer laws",
            "meter scale",
            "plugin params",
            "effect slots",
        ):
            t.results.append({"check": name, "status": SKIP, "detail": "no link to FL", "ms": 0})
    else:
        t.check("status", t.status)
        t.check("features", t.features)
        t.check("lists", t.lists)
        t.feed_mark()
        t.check("mixer write", t.mixer_write if "mixer" in t.ctx else _skip("lists failed"))
        t.check("tempo write", t.tempo_write)
        t.check("rollback", t.rollback)
        t.check("late reads", t.late_reads)
        t.check("change feed", t.change_feed)
        t.check("mixer laws", t.mixer_laws if "mixer" in t.ctx else _skip("lists failed"))
        t.check("meter scale", lambda: t.meter_scale(bool(deep)))
        t.check("plugin params", t.plugin_params if "plugins" in t.ctx else _skip("lists failed"))
        t.check("effect slots", t.effect_slots if "plugins" in t.ctx else _skip("lists failed"))
        t.check("plugin real units", t.plugin_units)
        t.check("plugin presets", t.presets)
        t.check("windows", t.windows)
        t.check("browser", t.browser)
        if deep:
            t.check("browser load + undo", lambda: t.deep_load(deep))
    t.check("piano roll script", t.piano_roll)
    t.check("FL MIDI settings", t.fl_midi)
    t.check("library", t.library_index)
    t.check("draft mode", t.staging)
    t.check("playbooks", t.playbooks)
    t.check("audio analysis", t.audio_tools)
    t.check("live listening", t.listening)
    t.check("command-line render", t.renderer)
    if renders:
        with paths.scratch() as folder:
            t.ctx["scratch"] = folder
            t.check("project without FL", t.own_song)
            t.check("hidden render", t.hidden_render)
            t.check("mastering", t.hidden_master)
    t.check("desktop", t.desktop)
    count = {s: sum(1 for r in t.results if r["status"] == s) for s in (OK, FAIL, SKIP)}
    return {
        "fl_mcp": __version__,
        "script": SCRIPT_VERSION,
        "python": platform.python_version(),
        "platform": sys.platform,
        "fl": t.ctx.get("ping"),
        "summary": count,
        "checks": t.results,
    }


def _skip(why: str) -> Callable[[], str]:
    def raiser() -> str:
        raise Skip(why)

    return raiser


def render_text(report: dict[str, Any]) -> str:
    mark = {OK: " ok ", FAIL: "FAIL", SKIP: "skip"}
    lines = [f"[{mark[c['status']]}] {c['check']:<22} {c['detail']}" for c in report["checks"]]
    s = report["summary"]
    lines.append(f"\n{s[OK]} ok, {s[FAIL]} failed, {s[SKIP]} skipped")
    return "\n".join(lines)


def save(report: dict[str, Any], folder: Path | None = None) -> Path:
    path = (folder or paths.data_dir()) / "selftest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path
