"""The live self-test, run against the FL fake: every check ends in ok, skip or a clear failure."""

import json
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from fl_mcp import oneshot, selftest
from fl_mcp.bridge import SCRIPT_VERSION, FLError
from tests import flpgen
from tests.test_fl26_script import rig


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "nowhere"))
    monkeypatch.delenv("FL_MCP_DESKTOP", raising=False)
    return tmp_path


def by_name(report):
    return {c["check"]: c for c in report["checks"]}


def test_everything_the_fake_offers_passes_and_the_rest_is_skipped_with_a_reason(fl, home):
    report = selftest.run(fl.call)
    checks = by_name(report)
    failed = {k: v["detail"] for k, v in checks.items() if v["status"] == "fail"}
    assert not failed, failed
    for name in ("link", "status", "features", "lists", "mixer write", "tempo write", "windows"):
        assert checks[name]["status"] == "ok", (name, checks[name])
    assert f"script v{SCRIPT_VERSION}" in checks["link"]["detail"]
    assert report["summary"]["fail"] == 0 and report["summary"]["ok"] >= 7
    assert (
        checks["desktop"]["status"] == "skip" and "fl-mcp desktop on" in checks["desktop"]["detail"]
    )
    assert checks["command-line render"]["status"] == "skip"
    assert checks["rollback"]["status"] == "skip" and "undo history" in checks["rollback"]["detail"]
    assert "MIDI only" in checks["link"]["detail"]


def test_the_session_checks_report_playbooks_draft_mode_and_listening(fl, home, monkeypatch):
    checks = by_name(selftest.run(fl.call))
    assert checks["playbooks"]["status"] == "ok" and "playbooks" in checks["playbooks"]["detail"]
    assert checks["draft mode"] == {**checks["draft mode"], "status": "ok"}
    assert "off" in checks["draft mode"]["detail"]
    # the fake sends no change report for a write, as an FL Studio without the callbacks would
    assert checks["change feed"]["status"] == "skip", checks["change feed"]

    monkeypatch.setattr(selftest.listen, "missing", lambda: "listening needs the soundcard package")
    assert by_name(selftest.run(fl.call))["live listening"]["status"] == "skip"
    monkeypatch.setattr(selftest.listen, "missing", lambda: None)
    monkeypatch.setattr(selftest.listen, "capture", lambda s: ([0.0] * 14400, 48000, "Speakers"))
    heard = by_name(selftest.run(fl.call))["live listening"]
    assert heard["status"] == "ok" and "0.3 s recorded from 'Speakers'" in heard["detail"]


def test_change_feed_check_knows_its_own_edit_from_one_made_by_hand(fl, home, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(fl.script, "_clock", lambda: now[0])
    monkeypatch.setattr(selftest.time, "sleep", lambda s: None)
    real = fl.script.mixer.setTrackVolume
    late = [0.05]

    def echoing(index, *args):  # FL reports every write back a moment later
        real(index, *args)
        now[0] += late[0]
        fl.script.OnDirtyMixerTrack(index)

    monkeypatch.setattr(fl.script.mixer, "setTrackVolume", echoing)
    check = by_name(selftest.run(fl.call))["change feed"]
    assert check["status"] == "ok", check
    assert "this server's own edits" in check["detail"] and "50 ms" in check["detail"]

    late[0] = 5.0  # an echo this late would be taken for the user's hand
    check = by_name(selftest.run(fl.call))["change feed"]
    assert check["status"] == "fail" and "edit made by hand" in check["detail"]


def test_rollback_check_changes_a_track_and_brings_it_back(fl, home):
    fl.fake.enable_history()
    check = by_name(selftest.run(fl.call))["rollback"]
    assert check["status"] == "ok", check
    assert "2 restored values brought all three back" in check["detail"]  # the name and the EQ
    assert fl.fake.tracks[10]["name"] == "Drums" and fl.fake.tracks[10]["vol"] == 0.8
    assert fl.fake.mixer_getEqGain(10, 1, 1) == 0.0


def test_rollback_check_names_an_eq_that_did_not_come_back(fl, home, monkeypatch):
    """A controller script from before 0.6.0 does not keep EQ bands."""
    fl.fake.enable_history()
    monkeypatch.setattr(fl.script, "_keep_eq", lambda i, b, keys: None)
    check = by_name(selftest.run(fl.call))["rollback"]
    assert check["status"] == "fail" and "with its EQ at -3.0 dB" in check["detail"]
    assert fl.fake.mixer_getEqGain(10, 1, 1) == pytest.approx(0.0, abs=0.06)  # put back


def test_a_rollback_check_that_fl_leaves_halfway_puts_the_track_back(fl, home):
    fl.fake.enable_history()
    lost = []

    def call(req, *args, **kwargs):
        if req.get("o") == "eq" and fl.fake.tracks[10]["name"] == "FL MCP test" and not lost:
            lost.append(req)
            raise FLError("no answer")
        return fl.call(req, *args, **kwargs)

    check = by_name(selftest.run(call))["rollback"]
    assert check["status"] == "fail" and "no answer" in check["detail"] and lost
    assert fl.fake.tracks[10]["name"] == "Drums" and fl.fake.tracks[10]["vol"] == 0.8


def test_writes_are_put_back(fl, home):
    before = (
        fl.call({"o": "status"})["bpm"],
        fl.call({"o": "list", "k": "mixer", "s": 0, "n": 9, "a": 0}),
    )
    selftest.run(fl.call)
    after = (
        fl.call({"o": "status"})["bpm"],
        fl.call({"o": "list", "k": "mixer", "s": 0, "n": 9, "a": 0}),
    )
    assert before == after


def test_a_plugin_is_exercised_in_real_units_and_restored(fl, home):
    checks = by_name(selftest.run(fl.call))
    assert checks["plugin params"]["status"] == "ok", checks["plugin params"]
    assert "Sytrus (channel 2)" in checks["plugin params"]["detail"]
    assert checks["plugin real units"]["status"] in ("ok", "skip"), checks["plugin real units"]
    assert checks["plugin presets"]["status"] in ("ok", "skip"), checks["plugin presets"]


def test_without_a_link_the_rest_is_skipped_not_failed(home):
    def dead(req):
        raise FLError("No answer from FL Studio")

    report = selftest.run(dead)
    checks = by_name(report)
    assert checks["link"]["status"] == "fail" and "No answer" in checks["link"]["detail"]
    assert checks["status"]["status"] == "skip" and checks["status"]["detail"] == "no link to FL"
    assert report["summary"]["fail"] == 1


def test_an_outdated_script_is_named_with_the_fix(fl, home):
    def old(req):
        out = fl.call(req)
        return {**out, "ver": 1} if req["o"] == "ping" else out

    detail = by_name(selftest.run(old))["link"]["detail"]
    assert "script in FL is v1" in detail and "fl-mcp install" in detail


def test_a_failed_write_still_restores_what_it_touched(fl, home):
    seen = []

    def flaky(req):
        if req["o"] == "set":
            seen.append(req["p"])
            if len(seen) == 1:
                raise FLError("FL refused")
        return fl.call(req)

    checks = by_name(selftest.run(flaky))
    assert (
        checks["mixer write"]["status"] == "fail"
        and "FL refused" in checks["mixer write"]["detail"]
    )
    assert seen[:2] == [{"volume": 0.5}, {"volume": 0.8}]  # the put-back still happened


def test_late_reads_check_the_master_level_and_a_quick_mute(fl, home, monkeypatch):
    """The master's fader reads back a tick late and a mixer mute shows late: both must land."""
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    check = by_name(selftest.run(fl.call))["late reads"]
    assert check["status"] == "ok", check
    assert check["detail"] == (
        "master 0.0 -> -1.0 -> 0.0 dB, track 10 muted and unmuted at once, left as it was"
    )
    assert fl.fake.tracks[0]["vol"] == 0.8 and fl.fake.tracks[10]["mute"] == 0

    # a script that searches the master's fader by reading it back ends at one end
    def search(i, r):
        setter = lambda x: fl.script.mixer.setTrackVolume(i, x)  # noqa: E731
        getter = lambda: fl.script.mixer.getTrackVolume(i, 1)  # noqa: E731
        return fl.script._solve(setter, getter, getter() + r["d"], 0.05) + (getter() + r["d"],)

    with monkeypatch.context() as patched:
        patched.setattr(fl.script, "_gain_track", search)
        check = by_name(selftest.run(fl.call))["late reads"]
    assert check["status"] == "fail" and "asked for the master 1 dB lower" in check["detail"]
    assert fl.fake.tracks[0]["vol"] == 0.8  # set back


def test_late_reads_leave_the_master_on_the_fader_step_it_was_on(fl, home, monkeypatch):
    """FL holds a fader in steps of 1/16000, finer than the four places of a reading."""
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    fl.fake.tracks[0]["vol"] = 0.7124375
    check = by_name(selftest.run(fl.call))["late reads"]
    assert check["status"] == "ok" and "master -2.5 -> -3.5 -> -2.5 dB" in check["detail"]
    assert fl.fake.tracks[0]["vol"] == 0.7124375


def test_the_track_and_the_plugin_get_back_the_values_fl_held(fl, home, monkeypatch):
    """Lists show four places; written back, they left a fader and a knob a step off."""
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    fl.fake.tracks[1]["vol"] = 0.7124375
    knobs = fl.fake.params[("c", 2, -1)] = [["Level", 0.7124375, "db"], ["Attack", 0.2, "ms"]]
    checks = by_name(selftest.run(fl.call))
    assert checks["mixer write"]["status"] == checks["plugin real units"]["status"] == "ok", checks
    assert fl.fake.tracks[1]["vol"] == 0.7124375
    assert [x for _, x, _ in knobs] == [0.7124375, 0.2]


def test_late_reads_move_the_masters_eq_where_a_rollback_is_exact(fl, home, monkeypatch):
    """The master's EQ reads back late too. Without FL's undo history the band is left alone
    (the test above); with it the band is moved, read and rolled back."""
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    middle = {"g": 0.5, "f": 0.5, "w": 0.5}
    fl.fake.eq[(0, 1)] = dict(middle)
    fl.fake.enable_history()
    check = by_name(selftest.run(fl.call))["late reads"]
    assert check["status"] == "ok", check
    assert "master EQ band 2 at 2500 Hz -2.0 dB and back, track 10" in check["detail"]
    assert fl.fake.eq[(0, 1)] == middle

    # a script that searches the band by reading it back ends at one end, and is rolled back
    def search_db(i, b, db):
        setter = lambda x: fl.script.mixer.setEqGain(i, b, x)  # noqa: E731
        getter = lambda: fl.script.mixer.getEqGain(i, b, 1)  # noqa: E731
        return fl.script._solve(setter, getter, db, 0.05)[1]

    with monkeypatch.context() as patched:
        patched.setattr(fl.script, "_eq_db", search_db)
        check = by_name(selftest.run(fl.call))["late reads"]
    assert check["status"] == "fail" and "asked for the master's EQ band 2" in check["detail"]
    assert fl.fake.eq[(0, 1)] == middle

    # an older script does not journal EQ moves: its band is not touched
    monkeypatch.setattr(fl.script, "VERSION", 8)
    monkeypatch.setattr(selftest, "SCRIPT_VERSION", 8)
    check = by_name(selftest.run(fl.call))["late reads"]
    assert check["status"] == "ok" and "EQ" not in check["detail"]


def test_late_reads_put_the_mute_back_when_a_request_fails(fl, home, monkeypatch):
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    mutes = []

    def flaky(req):
        if req["o"] == "set" and "mute" in req.get("p", {}):
            mutes.append(req["p"]["mute"])
            if len(mutes) == 2:
                raise FLError("FL did not answer")
        return fl.call(req)

    check = by_name(selftest.run(flaky))["late reads"]
    assert check["status"] == "fail" and "FL did not answer" in check["detail"]
    assert mutes == [1, 0, 0] and fl.fake.tracks[10]["mute"] == 0


def test_the_report_reads_as_text_and_is_saved_as_json(fl, home):
    report = selftest.run(fl.call)
    text = selftest.render_text(report)
    assert "[ ok ] link" in text and "ok," in text.splitlines()[-1]
    path = selftest.save(report)
    assert json.loads(path.read_text())["summary"] == report["summary"]
    assert path.name == "selftest.json"


def test_default_mixer_and_param_failure_do_not_cascade(fl, home):
    def default_mixer_and_broken_params(req):
        if req["o"] == "list" and req.get("k") == "mixer" and req.get("a") == 1:
            out = fl.call(req)
            return {**out, "rows": out["rows"][:1]}
        if req["o"] == "param" and req.get("a") == "list":
            raise FLError("param error")
        return fl.call(req)

    checks = by_name(selftest.run(default_mixer_and_broken_params))
    assert checks["mixer write"]["status"] == "ok"
    assert checks["plugin params"]["status"] == "fail"
    assert checks["plugin real units"]["status"] == "skip"


def test_deferred_mixer_write_settles_on_reread(fl, home, monkeypatch):
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    returned_stale = False

    def deferred(req):
        nonlocal returned_stale
        out = fl.call(req)
        if req["o"] == "set" and req.get("k") == "mixer" and not returned_stale:
            returned_stale = True
            return {**out, "vol": 0.8}
        return out

    checks = by_name(selftest.run(deferred))
    assert checks["mixer write"]["status"] == "ok"


def test_stuck_mixer_write_reports_automation_and_restores(fl, home, monkeypatch):
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    seen = []

    def stuck(req):
        out = fl.call(req)
        if req["o"] == "set" and req.get("k") == "mixer":
            seen.append(req["p"])
            return {**out, "vol": 0.9}
        if req["o"] == "list" and req.get("k") == "mixer" and req.get("a") == 1 and out.get("rows"):
            rows = [[r[0], r[1], 0.9, *r[3:]] for r in out["rows"]]
            return {**out, "rows": rows}
        return out

    checks = by_name(selftest.run(stuck))
    assert checks["mixer write"]["status"] == "fail"
    assert "automation" in checks["mixer write"]["detail"]
    assert seen[:2] == [{"volume": 0.5}, {"volume": 0.8}]


def test_mixer_laws_are_compared_on_an_insert_nothing_uses(fl, home, monkeypatch):
    last = len(fl.fake.tracks) - 2
    t = selftest.Run(fl.call)
    t.lists()
    assert last not in {r[0] for r in t.ctx["mixer"]["rows"]}
    fl.fake.tracks[last]["vol"] = 0.7124375
    fl.fake.eq[(last, 1)] = {"g": 0.512345678, "f": 0.505752563, "w": 0.5}
    moved = []
    real = fl.script.mixer.setTrackVolume
    monkeypatch.setattr(
        fl.script.mixer, "setTrackVolume", lambda i, v, *a: (moved.append(i), real(i, v, *a))
    )
    assert t.mixer_laws() == (
        f"on insert {last}: fader within 0.000 dB, EQ gain within 0.000 dB, "
        "EQ frequency within 0.000%; put back"
    )
    assert set(moved) == {last} and fl.fake.tracks[last]["vol"] == 0.7124375
    assert fl.fake.eq[(last, 1)] == {"g": 0.512345678, "f": 0.505752563, "w": 0.5}

    t.ctx["mixer"]["rows"] = [[i] for i in range(last + 1)]
    with pytest.raises(selftest.Skip, match="every insert of the mixer is in use"):
        t.mixer_laws()


def test_mixer_laws_name_the_curve_that_is_not_the_one_fl_mcp_writes_with(fl, home, monkeypatch):
    last = len(fl.fake.tracks) - 2
    real = fl.script.mixer.getTrackVolume
    monkeypatch.setattr(
        fl.script.mixer, "getTrackVolume", lambda i, *m: real(i, *m) * (1.1 if m == (1,) else 1)
    )
    check = by_name(selftest.run(fl.call))["mixer laws"]
    assert check["status"] == "fail" and "fader at 0.05 is -39.41 dB, not -35.83" in check["detail"]
    assert "EQ" not in check["detail"].split(". Levels")[0]  # those two hold
    assert fl.fake.tracks[last]["vol"] == 0.8


def test_mixer_laws_put_the_insert_back_when_the_request_fails(fl, home):
    last = len(fl.fake.tracks) - 2

    def flaky(req):
        if req["o"] == "call" and len(req["c"]) > 20:
            fl.call({**req, "c": req["c"][:7]})  # FL did a part of it
            raise FLError("FL did not answer")
        return fl.call(req)

    check = by_name(selftest.run(flaky))["mixer laws"]
    assert check["status"] == "fail" and "FL did not answer" in check["detail"]
    assert fl.fake.tracks[last]["vol"] == 0.8


class Playing:
    """A master with a hit every 0.4 s that decays 30 dB a second, on a clock each request
    moves by 15 ms. The linear peak is new every 85 ms and the meter every 80 ms, each showing
    the peak since its last update; the meter falls no faster than 100 dB a second."""

    def __init__(self, fl, monkeypatch, scale=3.74, level=0.5):
        self.fl, self.scale, self.level, self.now = fl, scale, level, 100.0
        monkeypatch.setattr(selftest, "time", self)

    def monotonic(self):
        return self.now

    perf_counter = monotonic

    def sleep(self, seconds):
        self.now += seconds

    def sound(self, start, end):
        """The highest level between two moments; hits differ, and each lasts 0.2 s."""
        top, n = 0.0, int(start / 0.4)
        for hit in range(n - 1, int(end / 0.4) + 1):
            at = max(hit * 0.4, start)
            if at < min(end, hit * 0.4 + 0.2):
                loud = self.level * (0.4 + 0.15 * (hit % 5))
                top = max(top, loud * 10 ** (-30 * (at - hit * 0.4) / 20))
        return top * (11 ** (self.fl.fake.tracks[0]["vol"] / 0.8) - 1) / 10

    def call(self, req):
        out = self.fl.call(req)
        self.now += 0.015
        if req["o"] != "peaks" or not self.fl.fake.playing:
            return out
        step = int(self.now / 0.085) * 0.085
        self.linear = self.sound(step - 0.085, step)
        step = int((self.now - 0.03) / 0.08) * 0.08 + 0.03
        shown = max(self.sound(step - 0.08 * (k + 1), step - 0.08 * k) * 0.4**k for k in range(4))
        meter = math.log1p(math.expm1(self.scale) * shown) / self.scale
        return {**out, "m": round(self.linear, 5), "p": [round(meter, 4)]}


def meter_check(playing, deep):
    t = selftest.Run(playing.call)
    t.check("meter scale", lambda: t.meter_scale(deep))
    return t.results[0]


def test_meter_scale_agrees_with_the_linear_peak_while_the_project_plays(fl, home, monkeypatch):
    playing = Playing(fl, monkeypatch)
    fl.fake.tracks[0]["vol"], fl.fake.ticks = 0.7124375, 960
    check = meter_check(playing, deep=False)
    assert check["status"] == "skip" and "nothing plays" in check["detail"]

    check = meter_check(playing, deep=True)
    assert check["status"] == "ok" and "none above FL's linear peak" in check["detail"], check
    assert fl.fake.playing is False and fl.fake.ticks == 960
    assert fl.fake.tracks[0]["vol"] == 0.7124375  # it was 12 dB lower while it played

    fl.fake.playing = True  # the user's own playback: only read
    playing.level = 0.15
    check = meter_check(playing, deep=False)
    assert check["status"] == "ok" and fl.fake.playing is True, check
    assert fl.fake.tracks[0]["vol"] == 0.7124375


def test_meter_scale_says_when_this_fl_has_another_one(fl, home, monkeypatch):
    check = meter_check(Playing(fl, monkeypatch, scale=4.4), deep=True)
    assert check["status"] == "fail" and "another meter scale" in check["detail"], check
    # shown lower than expected, it could also be hits the meter missed: no verdict
    check = meter_check(Playing(fl, monkeypatch, scale=3.2), deep=True)
    assert check["status"] == "skip" and "too little to tell" in check["detail"], check
    assert fl.fake.playing is False and fl.fake.tracks[0]["vol"] == 0.8


def test_meter_scale_that_is_off_in_one_take_only_is_no_failure(fl, home, monkeypatch):
    playing = Playing(fl, monkeypatch, scale=4.4)
    takes = []

    def call(req):
        if req["o"] == "tr" and req["a"] == "stop":
            takes.append(playing.scale)
            playing.scale = 3.74
        return playing.call(req)

    t = selftest.Run(call)
    t.check("meter scale", lambda: t.meter_scale(True))
    assert takes == [4.4, 3.74] and t.results[0]["status"] == "ok", t.results[0]
    assert fl.fake.playing is False and fl.fake.tracks[0]["vol"] == 0.8


def test_meter_scale_is_not_measured_while_recording_or_in_silence(fl, home, monkeypatch):
    playing = Playing(fl, monkeypatch, level=0.0)
    check = meter_check(playing, deep=True)
    assert check["status"] == "skip" and "nothing on the master rose" in check["detail"]
    assert check["ms"] < 6000 and fl.fake.playing is False

    fl.fake.recording = True
    check = meter_check(playing, deep=True)
    assert check["status"] == "skip" and "set to record" in check["detail"]
    assert fl.fake.playing is False  # playback would have recorded


def test_meter_scale_puts_the_master_back_when_the_bridge_stops_answering(fl, home, monkeypatch):
    playing = Playing(fl, monkeypatch)
    reads = []

    def flaky(req):
        if req["o"] == "peaks":
            reads.append(req)
            if len(reads) == 5:
                raise FLError("FL did not answer")
        return playing.call(req)

    t = selftest.Run(flaky)
    t.check("meter scale", lambda: t.meter_scale(True))
    assert t.results[0]["status"] == "fail" and "FL did not answer" in t.results[0]["detail"]
    assert fl.fake.playing is False and fl.fake.tracks[0]["vol"] == 0.8


def test_a_stalled_bridge_or_a_falling_meter_gives_no_meter_values():
    steady = [(i * 0.02, 0.1, 0.5) for i in range(10)]
    rows = [*steady, *((0.2 + i * 0.02, 0.1, 0.6) for i in range(4))]
    rows += [(0.28 + i * 0.02, 0.1, 0.55) for i in range(12)]
    assert len(selftest._against_linear(rows)) == 1  # the one that rose; not the one that fell
    late = [(t + 0.07 if t > 0.22 else t, m, p) for t, m, p in rows]
    assert selftest._against_linear(late) == []
    assert selftest._against_linear(rows[8:]) == []  # nothing read before it


def test_a_song_of_its_own_is_written_rendered_and_mastered(fl, monkeypatch, tmp_path):
    empty = tmp_path / "Empty.flp"
    empty.write_bytes(flpgen.template(version="25.2.5.5319", sampler=True, inserts=4, clips=0))
    monkeypatch.setattr(selftest.audition, "stage", lambda: empty)
    monkeypatch.setattr(selftest.render, "find_fl", lambda: None)
    checks = by_name(selftest.run(fl.call, renders=True))
    assert checks["project without FL"]["status"] == "ok", checks["project without FL"]
    assert checks["hidden render"]["status"] == checks["mastering"]["status"] == "skip"
    assert "project without FL" not in by_name(selftest.run(fl.call))

    late = 0.0

    def fake(song, fmt, out_dir, **_):
        x = np.zeros((9 * oneshot.FS, 1))
        kick = oneshot.make("kick", seed=1)[:, :1]
        for k in range(16):
            at = int((k / 2 + late) * oneshot.FS)
            x[at : at + len(kick)] += kick[: len(x) - at]
        sf.write(Path(out_dir) / "song.wav", x, oneshot.FS)
        return {"audio": str(Path(out_dir) / "song.wav"), "stems": ["a", "b"], "seconds": 7.0}

    monkeypatch.setattr(selftest.render, "find_fl", lambda: Path("FL64.exe"))
    monkeypatch.setattr(selftest.render, "render", fake)
    result = {"final": {"lufs_i": -14.2, "true_peak_db": -1.0}}
    monkeypatch.setattr(selftest.finish, "master", lambda *_, **__: result)
    checks = by_name(selftest.run(fl.call, renders=True))
    assert checks["hidden render"]["status"] == checks["mastering"]["status"] == "ok", checks
    late, result["final"]["lufs_i"] = 0.05, -16.0
    checks = by_name(selftest.run(fl.call, renders=True))
    assert checks["hidden render"]["status"] == checks["mastering"]["status"] == "fail"


def slots(monkeypatch, api, was=False, name="Fruity Reeverb 2"):
    r = rig(monkeypatch, api)
    r.fake.tracks[1]["slots"] = {0: name}
    r.fake.params[("m", 1, 0)] = [["Wet", 0.3, "%"]]
    r.fake.slot_ctrl[(1, 0)] = {"muted": was, "mix": 1.0, "auto": True}
    r.run = selftest.Run(r.call)
    r.run.lists()
    return r


@pytest.mark.parametrize("api", (37, 46))
@pytest.mark.parametrize("was", (False, True))
def test_an_effect_is_switched_and_left_as_it_was(monkeypatch, api, was):
    r = slots(monkeypatch, api, was)
    assert "the effect of track 1 slot 0 switched and set back" in r.run.effect_slots()
    assert r.fake.slot_ctrl[(1, 0)]["muted"] is was
    assert ("set", 1, 0, int(was)) in r.fake.mute_calls or api < 46


def test_a_switch_read_the_wrong_way_round_is_named_and_not_used(monkeypatch):
    r = slots(monkeypatch, 46)
    monkeypatch.setattr(r.script, "_slot_sense", bool)
    with pytest.raises(RuntimeError, match="the script reads muted=1, FL muted=0"):
        r.run.effect_slots()
    assert not [c for c in r.fake.mute_calls if c[0] == "set"]


def test_a_switch_that_does_nothing_is_named(monkeypatch):
    r = slots(monkeypatch, 46)
    monkeypatch.setattr(r.script, "_slot_mute_set", lambda *a: None)
    with pytest.raises(RuntimeError, match="switched the effect of track 1 slot 0 off"):
        r.run.effect_slots()


def test_no_effect_is_switched_while_the_song_plays(monkeypatch):
    r = slots(monkeypatch, 46, name="Fruity Limiter")
    r.call({"o": "tr", "a": "play"})
    assert "while the song stands" in r.run.effect_slots()
    assert not [c for c in r.fake.mute_calls if c[0] == "set"]
