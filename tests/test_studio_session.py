"""The Studio window's Session tab: the journal, staged edits, hand edits and playbooks."""

import json
import re
import threading
import urllib.error
import urllib.request

import anyio
import pytest

from fl_mcp import capture, dashboard, draft, guides, sidechain
from tests.test_sidechain import add_limiter, playing_loop, steady_clock


@pytest.fixture
def studio(fl, tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    fl.fake.enable_history()
    now = [1000.0]
    monkeypatch.setattr(fl.script, "_clock", lambda: now[0])
    fl.now = now
    fl.act = lambda **body: dashboard.dispatch_action(
        body, bridge_factory=lambda: fl.bridge, bridge=fl.bridge
    )
    fl.poll = lambda: dashboard.poll_fl_once(bridge=fl.bridge)
    return fl


def test_a_poll_keeps_the_journal_and_what_was_edited_by_hand(studio):
    studio.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    assert studio.poll()["ok"]
    state = dashboard.build_state()
    journal = state["studio"]["journal"]
    assert journal["cols"] == ["n", "what", "before", "after", "undone"]
    assert [r[1] for r in journal["rows"]] == ["set mixer 3"]
    assert state["studio"]["hand_edits"] == []  # the bridge's own write is not one

    studio.now[0] += 5
    studio.script.OnDirtyMixerTrack(7)
    studio.poll()
    studio.poll()  # the same edit is not logged twice
    edits = dashboard.build_state()["studio"]["hand_edits"]
    assert [e["mixer"] for e in edits] == [[7]]
    assert edits[0]["ts"] > 0 and "e" not in edits[0]


def test_the_hand_edit_log_is_bounded_and_survives_a_restarted_script(studio):
    studio.poll()
    for i in range(dashboard.HAND_EDITS_KEPT + 5):
        studio.now[0] += 5
        studio.script.OnDirtyMixerTrack(i % 9)
        studio.poll()
    assert len(dashboard.build_state()["studio"]["hand_edits"]) == dashboard.HAND_EDITS_KEPT
    studio.script._feed["e"] = 0  # FL was restarted: its count starts again
    studio.script._feed["at"] = {}
    assert studio.poll()["ok"]
    studio.now[0] += 5
    studio.script.OnDirtyMixerTrack(4)
    studio.poll()
    assert dashboard.build_state()["studio"]["hand_edits"][-1]["mixer"] == [4]


def test_a_poll_works_where_fl_reports_no_undo_history(fl, tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    assert dashboard.poll_fl_once(bridge=fl.bridge)["ok"]
    assert dashboard.build_state()["studio"]["journal"] is None


def test_the_state_lists_draft_mode_its_queue_and_the_playbooks(studio):
    session = dashboard.build_state()["session"]
    assert session["draft"] is False and session["pending"] == []
    assert [p["key"] for p in session["playbooks"]] == list(guides.TOPICS)
    assert all(p["title"] and p["when"] for p in session["playbooks"])

    assert studio.act(action="draft_mode", on=True)["draft"] is True
    draft.add("fl_set", {"kind": "mixer", "index": 3, "volume": 0.6}, "set")
    session = dashboard.build_state()["session"]
    assert session["draft"] is True
    assert session["pending"] == [{"n": 1, "call": "fl_set kind=mixer index=3 volume=0.6"}]


def test_staged_edits_are_applied_dropped_and_discarded_from_the_studio(studio):
    draft.set_on(True)
    draft.add("fl_set", {"kind": "mixer", "index": 3, "volume": 0.6}, "set")
    draft.add("fl_set", {"kind": "mixer", "index": 4, "volume": 0.4}, "set")
    draft.add("fl_transport", {"action": "tempo", "value": 128.0}, "tempo")

    dropped = studio.act(action="draft_discard", n=2)
    assert dropped["ok"] and dropped["dropped"] == 1
    assert [e["n"] for e in dropped["pending"]] == [1, 3]

    done = studio.act(action="draft_apply")
    assert done["ok"], done
    assert done["result"]["applied"] == 2 and done["result"]["pending"] == 0
    assert studio.fake.tracks[3]["vol"] == pytest.approx(0.6)
    assert studio.fake.tracks[4]["vol"] != pytest.approx(0.4)  # the dropped one never ran
    assert draft.on()  # applying leaves the mode as it was
    labels = [r[1] for r in dashboard.build_state()["studio"]["journal"]["rows"]]
    assert labels[0] == "mark" and "set mixer 3" in labels

    draft.add("fl_set", {"kind": "mixer", "index": 5, "volume": 0.3}, "set")
    gone = studio.act(action="draft_discard")
    assert gone["dropped"] == 1 and gone["pending"] == []
    assert studio.act(action="draft_apply") == {
        "ok": False,
        "action": "draft_apply",
        "error": "nothing is staged",
    }


def test_edits_of_another_project_run_after_a_second_press(studio, monkeypatch):
    monkeypatch.setattr(capture, "fl_windows", lambda: [(1, "Second - FL Studio 2025")])
    args = {"kind": "mixer", "index": 3, "volume": 0.6}
    draft.add("fl_set", args, "set", "First")
    held = studio.act(action="draft_apply")
    assert held["ok"] is False and held["other_project"] is True
    assert held["error"].startswith("staged for 'First', but 'Second' is open now. Press")
    draft.add("fl_set", {**args, "index": 4}, "set", "Second")
    done = studio.act(action="draft_apply")
    assert done["ok"] and "1 staged for 'First'" in done["result"]["warning"]
    assert studio.act(action="draft_apply", anyway=True)["result"]["applied"] == 1
    assert studio.fake.tracks[3]["vol"] == pytest.approx(0.6) and draft.pending() == []


def test_a_failed_staged_edit_is_reported_and_stays_in_the_queue(studio):
    draft.add("fl_set", {"kind": "mixer", "index": 3, "volume": 0.6}, "set")
    draft.add("fl_set", {"kind": "mixer", "index": 9999, "volume": 0.5}, "set")
    done = studio.act(action="draft_apply")
    assert done["ok"] is False
    assert done["error"].startswith("fl_set kind=mixer index=9999")
    assert done["result"]["applied"] == 1
    assert [e["n"] for e in draft.pending()] == [2]


def test_staged_edits_apply_from_a_worker_thread_of_a_running_loop(studio):
    """The service runs Studio actions in a worker thread while its own event loop is busy."""
    draft.add("fl_set", {"kind": "mixer", "index": 2, "volume": 0.25}, "set")

    async def main():
        return await anyio.to_thread.run_sync(lambda: studio.act(action="draft_apply"))

    assert anyio.run(main)["ok"]
    assert studio.fake.tracks[2]["vol"] == pytest.approx(0.25)


def test_a_checkpoint_and_a_rollback_from_the_studio(studio):
    assert studio.act(action="checkpoint")["result"]["mark"] == 1
    studio.call({"o": "set", "k": "mixer", "i": 3, "p": {"volume": 0.5}})
    studio.call({"o": "set", "k": "mixer", "i": 4, "p": {"volume": 0.4}})
    one = studio.act(action="rollback", n=3)  # the second edit only
    assert one["ok"] and one["result"]["to"] == 3
    assert studio.fake.tracks[3]["vol"] == pytest.approx(0.5)
    assert studio.fake.tracks[4]["vol"] != pytest.approx(0.4)
    back = studio.act(action="rollback")  # to the checkpoint
    assert back["ok"] and back["result"]["to"] == 1
    assert studio.fake.tracks[3]["vol"] != pytest.approx(0.5)
    rows = dashboard.build_state()["studio"]["journal"]["rows"]
    assert [r[4] for r in rows] == [0, 1, 1]
    missing = studio.act(action="rollback", n=77)
    assert missing["ok"] is False and "no such journal entry" in missing["error"]


def test_a_playbook_is_served_as_the_ai_reads_it(studio):
    srv = dashboard.start_server("127.0.0.1", 0, bridge_factory=lambda: studio.bridge)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        with urllib.request.urlopen(f"{base}/api/guide?key=drums", timeout=60) as r:
            got = json.loads(r.read().decode("utf-8"))
        assert got["key"] == "drums" and got["body"] == guides.body("drums")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}/api/guide?key=nope", timeout=60)
        assert err.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_page_has_a_session_tab_wired_like_the_others():
    html = dashboard.load_html()
    tabs = re.findall(r'role="tab" id="(tab-[a-z]+)" aria-selected="(true|false)"\s+'
                      r'aria-controls="(panel-[a-z]+)"\s+tabindex="(-?\d)"', html)  # fmt: skip
    assert [t[0] for t in tabs][:2] == ["tab-session", "tab-traffic"] and len(tabs) == 6
    assert [(t[1], t[3]) for t in tabs] == [("true", "0")] + [("false", "-1")] * 5
    for tab, _, panel, _ in tabs:
        section = re.search(rf'<section class="panel-section" id="{panel}"[^>]*>', html)
        assert section and f'aria-labelledby="{tab}"' in section.group(0)
        assert ("hidden" in section.group(0)) == (tab != "tab-session")
    for wanted in ("journalBox", "draftList", "draftApplyBtn", "handBox", "pbList"):
        assert f'id="{wanted}"' in html
    for action in ("draft_mode", "draft_apply", "draft_discard", "checkpoint", "rollback"):
        assert f'action: "{action}"' in html


def test_the_studio_listens_and_shows_what_it_heard(studio, monkeypatch):
    """The Audio tab's Listen button: play, measure the output, stop again."""
    import numpy as np

    from fl_mcp import listen

    level = [0.25]
    heard = []

    def record(seconds, device=None):
        heard.append((seconds, studio.fake.playing))
        t = np.arange(int(seconds * listen.RATE)) / listen.RATE
        mono = level[0] * np.sin(2 * np.pi * 220.0 * t)
        return np.stack([mono, mono], axis=1).astype("float32"), listen.RATE, "Speakers"

    monkeypatch.setattr(listen, "missing", lambda: None)
    monkeypatch.setattr(listen.hear, "__kwdefaults__", {"record": record, "sleep": lambda s: None})
    out = studio.act(action="listen", seconds=2)
    assert out["ok"] and out["result"]["device"] == "Speakers" and heard == [(2.0, True)]
    assert studio.fake.playing is False  # it started playback, so it stopped it
    audio = dashboard.build_state()["studio"]["audio"]
    assert audio["live"] is True and audio["heard_s"] == 2.0 and audio["lufs_i"] < 0

    level[0] = 0.0
    studio.fake.peaks[0] = 0.4  # FL makes sound; the device hears none of it
    quiet = studio.act(action="listen", seconds=99)  # capped at 30 s
    assert quiet["ok"] is False and "nothing reached the output device" in quiet["error"]
    assert "-8.0 dBFS" in quiet["error"] and heard[-1][0] == 30.0
    assert dashboard.build_state()["studio"]["audio"]["heard_s"] == 2.0  # the last real one

    monkeypatch.setattr(listen, "missing", lambda: "listening needs the soundcard package")
    assert "soundcard" in studio.act(action="listen")["error"]


def test_the_audio_tab_has_a_listen_button():
    html = dashboard.load_html()
    panel = html[html.index('id="panel-audio"') : html.index('id="panel-setup"')]
    assert 'id="listenBtn"' in panel and 'aria-describedby="listenNote"' in panel
    assert 'action: "listen"' in html and "au.live" in html


def test_the_studio_sets_and_removes_a_sidechain(studio, tmp_path, monkeypatch):
    monkeypatch.setattr(sidechain, "folder", lambda: tmp_path / "Fruity Limiter")
    monkeypatch.setattr(sidechain.time, "sleep", lambda s: None)
    key = add_limiter(studio.fake)
    out = studio.act(action="sidechain", source=1, target=5, apply=True)
    assert out["ok"] and out["result"]["sidechain"]["input"] == 1
    assert out["result"]["comp"]["ratio"] == "4.0:1" and studio.fake.keyed[key] == 1
    off = studio.act(action="sidechain", source=0, target=5)
    assert off["ok"] and studio.fake.keyed[key] == 0
    same = studio.act(action="sidechain", source=5, target=5)
    assert same["ok"] is False and "two different insert tracks" in same["error"]

    playing_loop(studio.fake)
    steady_clock(monkeypatch)
    dip = studio.act(action="sidechain", source=1, target=5, measure=True, seconds=1)
    assert dip["ok"] and dip["result"]["duck"]["depth_db"] == 6.0
    assert studio.fake.tracks[1]["mute"] == 0 and studio.fake.keyed[key] == 0  # only measured


def test_the_studio_hears_tracks_one_at_a_time(studio, monkeypatch):
    import numpy as np

    from fl_mcp import listen

    fake = studio.fake
    for chan, track in zip(fake.chans, (1, 2, 3), strict=True):
        chan["fx"] = track
    spans = []

    def record(seconds, device=None):
        spans.append(seconds)
        t = np.arange(int(seconds * listen.RATE)) / listen.RATE
        hz = 50.0 if fake.tracks[2]["mute"] else 1000.0  # track 1 and 3 are low, track 2 is not
        mono = 0.2 * np.sin(2 * np.pi * hz * t)
        return np.stack([mono, mono], axis=1).astype("float32"), listen.RATE, "Speakers"

    monkeypatch.setattr(listen, "missing", lambda: None)
    monkeypatch.setattr(listen.apart, "__kwdefaults__", {"record": record, "sleep": lambda s: None})
    out = studio.act(action="listen", tracks=[1, 2, 3], seconds=2)
    assert out["ok"] and spans == [2.0, 2.0, 2.0]
    assert [(r[0], r[1]) for r in out["result"]["rows"]] == [(1, "Kick"), (2, "Snare"), (3, "Lead")]
    assert [(c["tracks"], c["band"]) for c in out["result"]["collisions"]] == [([1, 3], "sub")]
    assert not any(fake.tracks[t]["mute"] for t in (1, 2, 3, 10)) and fake.playing is False
    assert "audio" not in dashboard.build_state()["studio"]  # the whole mix was not measured

    assert "in use: 1 Kick" in studio.act(action="listen", tracks=[77])["error"]

    spans.clear()
    cut = studio.act(action="listen", tracks=[1, 3], seconds=2, cut=True)["result"]
    assert "cuts" not in cut and spans == [2.0, 2.0]  # two low ends: a sidechain's job
    assert cut["skipped"][0]["track"] in (1, 3) and "sidechain" in cut["skipped"][0]["why"]


def test_the_studio_checks_the_mix_and_fixes_what_is_safe(studio, monkeypatch):
    from fl_mcp import mixing

    monkeypatch.setattr(mixing.time, "sleep", lambda _: None)
    f = studio.fake
    f.chans = [f._chan("Kick", 0), f._chan("Hat", 0), f._chan("Clap", 0)]
    for track, chan in enumerate(f.chans, start=1):
        chan["fx"] = track
    f.tracks[3]["pan"] = 0.4  # the clap, placed by hand
    f.peaks = {0: 0.9, 1: 0.5, 2: 0.4, 3: 0.3}

    out = studio.act(action="mix")
    assert out["ok"] and out["result"]["loudest"] == [1, 2, 3]
    assert any(x["what"].startswith("master peaks at") for x in out["result"]["findings"])
    assert dashboard.build_state()["studio"]["doctor"]["loudest"] == [1, 2, 3]

    fixed = studio.act(action="mix", fix=True)["result"]
    assert [2, "hat", -0.18] in fixed["panned"]
    assert fixed["kept"] == [[3, "clap", "already panned +0.40"]]
    assert f.tracks[2]["pan"] == -0.18 and f.tracks[3]["pan"] == 0.4
    assert studio.act(action="mix", fix=True)["result"]["applied_ops"] == 0  # nothing left to do


def test_read_only_mode_holds_for_the_studio_buttons(studio, monkeypatch):
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    fake = studio.fake
    before = (fake.tracks[1]["vol"], fake.tracks[1]["pan"], dict(fake.eq))
    refused = [
        {"action": "set", "kind": "mixer", "index": 1, "props": {"volume": 0.4}},
        {"action": "step", "channel": 0, "step": 3},
        {"action": "transport", "transport_action": "tempo", "value": 99},
        {"action": "notes", "chords": "Am7@0:4"},
        {"action": "rollback"},
        {"action": "draft_apply"},
        {"action": "listen", "tracks": [1, 2]},
        {"action": "listen", "tracks": [1, 2], "cut": True},
        {"action": "sidechain", "source": 1, "target": 2},
        {"action": "mix", "fix": True},
    ]
    for body in refused:
        out = studio.act(**body)
        assert out["ok"] is False and out["error"].startswith(
            "read-only mode is on (FL_MCP_READONLY=1): the Studio cannot "
        ), body
    assert (fake.tracks[1]["vol"], fake.tracks[1]["pan"], dict(fake.eq)) == before
    assert fake.bpm != 99 and not any(c["steps"] for c in fake.chans)

    # looking and playing stay open
    assert studio.act(action="transport", transport_action="play")["ok"]
    assert studio.act(action="transport", transport_action="stop")["ok"]
    assert studio.act(action="checkpoint")["ok"]
    assert studio.act(action="notes", chords="Am7@0:4", preview=True)["ok"]


def test_the_mixer_tab_has_a_mix_check():
    html = dashboard.load_html()
    panel = html[html.index('id="panel-mixer"') : html.index('id="panel-roll"')]
    for control in ("mixCheckBtn", "mixFixBtn", "mixHearBtn", "checkList", "checkNote"):
        assert f'id="{control}"' in panel
    assert 'id="mixFixBtn" data-arm data-mixfix' in panel  # asks twice before it writes
    assert "renderCheck(studio.doctor)" in html  # a check a model ran shows up too
    assert "fixForPeople(f.fix)" in html  # tool names are taken out of the advice


def test_the_audio_tab_shows_the_release_gates():
    html = dashboard.load_html()
    panel = html[html.index('id="panel-audio"') : html.index('id="panel-setup"')]
    assert (
        'id="gatesHead" hidden' in panel and 'id="gatesList" aria-labelledby="gatesHead"' in panel
    )
    assert "renderGates(au.gates)" in html
    for gate in ("loudness", "true_peak", "crest", "mono", "mono_loss", "low_end", "clipping"):
        assert (
            f"{gate}:" in html[html.index("const GATE_NAME") : html.index("function renderGates")]
        )


def test_the_audio_tab_hears_tracks_one_at_a_time():
    html = dashboard.load_html()
    panel = html[html.index('id="panel-audio"') : html.index('id="panel-setup"')]
    for control in ("apartForm", "apartTracks", "apartSeconds", "apartBtn", "apartBox"):
        assert f'id="{control}"' in panel
    assert "<legend>Tracks to hear</legend>" in panel and '<label for="apartSeconds">' in panel
    assert 'action: "listen", tracks' in html and "fillPicks(tracks)" in html
    assert 'id="apartCutBtn"' in panel and "listenApart(true)" in html


def test_the_mixer_tab_has_a_sidechain_form():
    html = dashboard.load_html()
    panel = html[html.index('id="panel-mixer"') : html.index('id="panel-roll"')]
    for control in ("sidechainForm", "scSource", "scTarget", "scMode", "scKeyBtn", "scOffBtn"):
        assert f'id="{control}"' in panel
    assert 'id="scMeasureBtn"' in panel and "measure }" in html
    assert '<label for="scSource">' in panel and '<label for="scTarget">' in panel
    assert 'action: "sidechain"' in html and "insertTracks(studio)" in html


def test_dashboard_responsive_contrast_keyboard_and_vault_guards():
    html = dashboard.load_html()
    assert "const vlt = latest?.vault || {};" in html
    assert "const vlt = data.vault" not in html
    assert ".ch > :nth-child(3),\n      .ch > :nth-child(4) {\n        grid-column: 1 / -1;" in html
    assert ".findings .sev-high .sev {\n      color: #ff8b8e;" in html
    assert (
        ".mono {\n      font-family: var(--mono);\n      font-size: 0.72rem;\n"
        "      font-variant-numeric: tabular-nums;" in html
    )
    assert len(re.findall(r'class="table-wrap[^"]*"\s+tabindex="0"', html)) == 4
