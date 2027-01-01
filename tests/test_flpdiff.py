"""Offline project diff and audit in fl_mcp.flpdiff, on generated projects."""

from pathlib import Path

import pytest

from fl_mcp import flp, flpdiff
from fl_mcp.music import reference
from tests.flpgen import note, template, txt


def _write(tmp_path: Path, name: str, raw: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(raw)
    return path


def _edit(raw: bytes, change) -> bytes:
    project = flp.Flp.parse(raw)
    change(project)
    return project.dumps()


def _rename_channel(project: flp.Flp, iid: int, name: str) -> None:
    s, e = project._channel_spans()[iid]
    for ev in project.events[s:e]:
        if ev.id == flp.CHAN_NAME:
            ev.data, ev.raw = txt(name), None


def _found(result: dict, what: str) -> list[dict]:
    return [f for f in result["findings"] if f["what"] == what]


def test_identical_projects_report_same(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    b = _write(tmp_path, "b.flp", template())
    assert flpdiff.diff(a, b) == {"same": True}


def test_tempo_change_is_the_only_difference(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    b = _write(tmp_path, "b.flp", _edit(template(), lambda p: p.set_tempo(128)))
    assert flpdiff.diff(a, b) == {"same": False, "tempo": [120.0, 128.0]}


def test_renamed_channel_is_a_change_not_remove_and_add(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    b = _write(tmp_path, "b.flp", _edit(template(), lambda p: _rename_channel(p, 1, "Bass")))
    assert flpdiff.diff(a, b) == {
        "same": False,
        "channels": {"changed": [{"i": 1, "name": "Bass", "what": {"name": ["808 Bass", "Bass"]}}]},
    }


def test_added_notes_show_as_a_pattern_note_count(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    notes = [note(0, 24, 60, 0), note(24, 24, 64, 0), note(48, 24, 67, 0)]
    b = _write(tmp_path, "b.flp", _edit(template(), lambda p: p.put_pattern(1, notes, "Seed")))
    assert flpdiff.diff(a, b) == {
        "same": False,
        "patterns": {"changed": [{"i": 1, "name": "Seed", "what": {"notes": [1, 3]}}]},
    }


def test_added_pattern_is_listed_as_added(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    b = _write(
        tmp_path,
        "b.flp",
        _edit(template(), lambda p: p.put_pattern(2, [note(0, 16, 60, 0)], "Bass")),
    )
    assert flpdiff.diff(a, b) == {
        "same": False,
        "patterns": {"added": [{"i": 2, "name": "Bass", "notes": 1}]},
    }


def _with_inserts(names: dict[int, str], count: int = 6):
    """A mixer as FL saves it: one block per insert, a name event only where a name was set."""

    def change(project: flp.Flp) -> None:
        for ins in range(count):
            if ins in names:
                project.events.append(flp.Event(flp.INSERT_NAME, txt(names[ins])))
            project.events.append(flp.Event(flp.INSERT_FLAGS, bytes(12)))
            project.events.append(flp.Event(flp.INSERT_OUTPUT, bytes(4)))

    return change


def test_a_named_insert_keeps_its_number_when_the_ones_before_it_have_no_name(tmp_path):
    """FL writes no name event for an unnamed insert: counting names would shift every bus."""
    a = _write(tmp_path, "a.flp", _edit(template(), _with_inserts({1: "Piano", 4: "Room"})))
    b = _write(
        tmp_path, "b.flp", _edit(template(), _with_inserts({1: "Lead", 2: "Runs", 4: "Room"}))
    )
    assert flpdiff.diff(a, b)["mixer"] == {
        "changed": [
            {"i": 1, "name": "Lead", "what": {"name": ["Piano", "Lead"]}},
            {"i": 2, "name": "Runs", "what": {"name": ["", "Runs"]}},
        ]
    }


def test_renaming_an_insert_offline_reaches_the_insert_that_was_asked_for():
    project = flp.Flp.parse(_edit(template(), _with_inserts({0: "Out", 4: "Room"})))
    assert project.rename_insert(4, "Verb") and project.rename_insert(2, "Keys")
    assert not project.rename_insert(6, "past the last insert")
    saved = flp.Flp.parse(project.dumps())
    assert {i: flp._text(ev.data) for i, ev in saved.insert_names().items()} == {
        0: "Out",
        2: "Keys",
        4: "Verb",
    }
    ids = [ev.id for ev in saved.events if ev.id in (flp.INSERT_NAME, flp.INSERT_FLAGS)]
    assert (
        ids[:6]
        == [flp.INSERT_NAME, flp.INSERT_FLAGS, flp.INSERT_FLAGS, flp.INSERT_NAME]
        + [flp.INSERT_FLAGS] * 2
    )  # the new name sits just before its own block, where FL puts it


def test_audit_names_clips_fl_plays_as_silence(tmp_path):
    def mute_first_track(p):
        at = next(i for i, e in enumerate(p.events) if e.id == flp.PLAYLIST) + 1
        p.events.insert(at, flp.Event(flp.TRACK_DATA, b"\x01" + bytes(65)))

    path = _write(tmp_path, "a.flp", _edit(template(), mute_first_track))
    found = [f["what"] for f in flpdiff.audit(path)["findings"] if f["level"] == "warn"]
    assert "clips on muted playlist tracks stay silent: 1" in found


def test_stereo_separation_reads_as_it_was_set(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    b = _write(tmp_path, "b.flp", _edit(template(), lambda p: p.set_mixer_stereo(2, -0.5)))
    assert flpdiff.diff(a, b)["mixer"] == {"changed": [{"i": 2, "what": {"stereo": [0.0, -0.5]}}]}


def test_mixer_level_change_is_reported_per_insert(tmp_path):
    a = _write(tmp_path, "a.flp", template())
    b = _write(tmp_path, "b.flp", _edit(template(), lambda p: p.set_mixer_fader(2, raw=6400)))
    assert flpdiff.diff(a, b) == {
        "same": False,
        "mixer": {"changed": [{"i": 2, "what": {"volume": [1.0, 0.5]}}]},
    }


def test_file_that_is_not_a_project_is_refused(tmp_path):
    good = _write(tmp_path, "good.flp", template())
    bad = _write(tmp_path, "bad.flp", b"not a project")
    with pytest.raises(flp.FlpError, match="not an FL Studio project"):
        flpdiff.diff(good, bad)


def test_diff_and_audit_never_write_the_inputs(tmp_path):
    path = _write(tmp_path, "p.flp", template(sampler=True))
    before = path.read_bytes()
    flpdiff.audit(path)
    flpdiff.diff(path, path)
    assert path.read_bytes() == before


def test_missing_sample_file_is_a_warning(tmp_path):
    missing = tmp_path / "gone.wav"
    raw = _edit(template(sampler=True), lambda p: p.add_sampler("Snare", str(missing)))
    result = flpdiff.audit(_write(tmp_path, "p.flp", raw))
    [finding] = _found(result, "sample file not found on disk")
    assert finding["level"] == "warn"
    assert str(missing) in finding["where"]


def test_empty_pattern_not_placed_is_info(tmp_path):
    raw = _edit(template(), lambda p: p.put_pattern(2, [], "Empty"))
    result = flpdiff.audit(_write(tmp_path, "p.flp", raw))
    assert [f["where"] for f in _found(result, "pattern holds no notes")] == ["pattern 2 'Empty'"]
    assert [f["where"] for f in _found(result, "pattern is not placed in the playlist")] == [
        "pattern 2 'Empty'"
    ]


def test_channel_without_notes_or_clip_is_info(tmp_path):
    result = flpdiff.audit(_write(tmp_path, "p.flp", template()))
    where = [f["where"] for f in _found(result, "channel has no notes and no playlist clip")]
    assert where == ["channel 1 '808 Bass'", "channel 2 'Lead'"]
    assert result["project"]["channels"] == 3
    assert result["project"]["tempo"] == 120.0


def test_default_channel_name_is_info(tmp_path):
    result = flpdiff.audit(_write(tmp_path, "p.flp", template(channels=("Kick", "Sampler"))))
    assert [f["where"] for f in _found(result, "channel left on its default name")] == [
        "channel 1 'Sampler'"
    ]


def test_duplicate_channel_names_are_info(tmp_path):
    result = flpdiff.audit(_write(tmp_path, "p.flp", template(channels=("Lead", "Lead"))))
    [finding] = _found(result, "2 channels share the name 'Lead'")
    assert finding["level"] == "info"
    assert finding["where"] == "channels 0, 1"


def test_four_channels_all_on_master_is_a_warning(tmp_path):
    four = flpdiff.audit(_write(tmp_path, "4.flp", template(channels=("A", "B", "C", "D"))))
    [finding] = _found(four, "every channel routes to mixer track 0 (Master)")
    assert finding == {
        "level": "warn",
        "what": "every channel routes to mixer track 0 (Master)",
        "where": "4 channels",
    }
    three = flpdiff.audit(_write(tmp_path, "3.flp", template()))
    assert _found(three, "every channel routes to mixer track 0 (Master)") == []


def test_playlist_without_clips_is_a_warning_and_sorts_first(tmp_path):
    result = flpdiff.audit(_write(tmp_path, "p.flp", template(clips=0)))
    [finding] = _found(result, "playlist has no clips; Song mode would render silence")
    assert finding["level"] == "warn"
    assert result["ok"] is False
    levels = [f["level"] for f in result["findings"]]
    assert levels == sorted(levels, key=lambda lvl: lvl != "warn")


def test_a_file_that_is_none_is_named_in_words(tmp_path):
    good = tmp_path / "good.flp"
    good.write_bytes(template())
    broken = tmp_path / "loop.zip"
    broken.write_bytes(b"PK\x03\x04 and nothing more")
    for wrong, says in (
        (tmp_path / "none.flp", "no such file"),
        (tmp_path, "is a folder"),
        (broken, "loop.zip is not a whole zip file"),
    ):
        with pytest.raises(flp.FlpError, match=says):
            flpdiff.audit(wrong)
        with pytest.raises(flp.FlpError, match=says):
            flpdiff.diff(good, wrong)


def test_a_score_file_that_is_none_is_named_in_words(tmp_path):
    for data, says in ((b"", "not valid JSON"), (bytes(range(256)), "not a JSON text file")):
        file = tmp_path / "song.json"
        file.write_bytes(data)
        with pytest.raises(ValueError, match=f"song.json is {says}"):
            reference.inspect_score(file)


def test_effects_and_plugin_settings_are_differences(tmp_path):
    def with_reverb(p, wet=0.2):
        p.patch_fruity_reeverb2(insert=2, wet=wet)

    base = template(sampler=True, inserts=3)
    a = _write(tmp_path, "a.flp", base)
    b = _write(tmp_path, "b.flp", _edit(base, with_reverb))
    c = _write(tmp_path, "c.flp", _edit(base, lambda p: with_reverb(p, 0.5)))
    added = flpdiff.diff(a, b)["mixer"]["changed"][0]
    assert added["i"] == 2 and added["what"]["effects"] == [[], ["Fruity Reeverb 2"]]
    turned = flpdiff.diff(b, c)["mixer"]["changed"][0]
    assert turned["what"]["settings"] == ["Fruity Reeverb 2"]


def test_what_is_not_compared_is_counted_and_a_plain_save_is_the_same(tmp_path):
    a = _write(tmp_path, "a.flp", template())

    def saved_again(p):
        p.events.append(flp.Event(237, b"later"))

    def other(p):
        p.events.append(flp.Event(199, b"?"))

    assert flpdiff.diff(a, _write(tmp_path, "b.flp", _edit(template(), saved_again))) == {
        "same": True
    }
    assert flpdiff.diff(a, _write(tmp_path, "c.flp", _edit(template(), other))) == {
        "same": True,
        "other_events": 1,
    }
