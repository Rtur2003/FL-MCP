"""The live self-test, run against the FL fake: every check ends in ok, skip or a clear failure."""

import json

import pytest

from fl_mcp import selftest
from fl_mcp.bridge import SCRIPT_VERSION, FLError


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
