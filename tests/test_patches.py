"""Change a plugin's sound by chance, keep it under a name, go back or part of the way."""

import json

import pytest

from fl_mcp import knobs, patches, server
from tests.test_knobs import AT, REF, alien, positions  # noqa: F401


def percent(x):
    return f"{round(100 * x)} %"


@pytest.fixture
def synth(alien):  # noqa: F811
    knobs = {f"Knob_{k}": (0.5, percent) for k in range(6)}
    wave = (0.0, lambda x: ("Saw", "Sine")[x >= 0.5])
    return alien.plugin(**knobs, Filter_cutoff=(0.5, percent), Master_volume=(0.8, percent),
                        Shape=wave)  # fmt: skip


def do(fl, what, how, find=""):
    return patches.run(fl.call, REF, what, how, find)


def test_the_words_are_told_from_the_names_of_knobs():
    assert patches.asked("mutate=0.1 seed=3") == ("mutate", "0.1 seed=3")
    assert patches.asked("blend=0.5:dark one") == ("blend", "0.5:dark one")
    assert patches.asked("Blend=0.5") is None and patches.asked("Ratio=4:1") is None


def test_chance_moves_the_sound_but_not_the_level_or_the_wave(synth):
    before = positions(synth)
    out = do(synth, "mutate", "0.1 seed=1")
    after = positions(synth)
    assert out["changed"] == 7 and out["undo"] == "settings='back=before'"
    assert after[7:] == before[7:]  # the volume and the shape
    assert all(a != 0.5 and abs(a - 0.5) < 0.4 for a in after[:7])
    do(synth, "back", "before")
    assert positions(synth) == pytest.approx(before)
    do(synth, "mutate", "0.1 seed=1")
    assert positions(synth) == pytest.approx(after)  # the same seed, the same sound


def test_find_says_which_knobs(synth):
    do(synth, "mutate", "0.2 seed=2", "cat:filter")
    now = positions(synth)
    assert now[6] != 0.5 and now[:6] == [0.5] * 6
    do(synth, "mutate", "0.05 seed=2", "Master volume")  # asked for by name
    assert positions(synth)[7] != 0.8


def test_a_state_is_kept_and_gone_to_in_part(synth):
    assert do(synth, "keep", "Dark one")["names"] == ["dark one"]
    synth.call({"o": "param", **REF, "a": "many",
                "set": [{"p": 0, "v": 0.9}, {"p": 8, "v": 1.0}]})  # fmt: skip
    do(synth, "blend", "0.25:dark one")
    assert positions(synth)[0] == pytest.approx(0.8) and positions(synth)[8] == 1.0
    do(synth, "blend", "0.5:dark one")  # there is nothing between two words
    assert positions(synth)[0] == pytest.approx(0.65) and positions(synth)[8] == 0.0
    assert do(synth, "back", "dark one")["changed"] == 1
    assert do(synth, "back", "dark one")["changed"] == 0


@pytest.mark.parametrize(
    ("what", "how", "find", "message"),
    [
        ("mutate", "3", "", "0.01 to 0.5"),
        ("mutate", "0.1", "Shape", "no knob here"),
        ("back", "gone", "", "no state 'gone' of Alien Comp: none is kept yet"),
        ("keep", "a/b", "", "letters and digits"),
        ("keep", "before", "", "letters and digits"),
        ("blend", "2:x", "", "no state 'x'"),
    ],
)
def test_what_cannot_be_done_is_said(synth, what, how, find, message):
    with pytest.raises(ValueError, match=message):
        do(synth, what, how, find)


def test_going_back_is_to_the_state_of_the_same_plugin(synth):
    was = positions(synth)
    do(synth, "mutate", "0.1 seed=1")
    patches._keep("Alien Comp", patches._before({"t": "channel", "i": 9, "s": -1}),
                  [[p, f"Knob_{p}", 0.9, "90 %"] for p in range(6)])  # fmt: skip
    do(synth, "back", "before")
    assert positions(synth) == pytest.approx(was)
    assert do(synth, "keep", "one")["names"] == ["before", "one"]


def test_two_calls_do_not_turn_knobs_at_the_same_time(synth, monkeypatch):
    monkeypatch.setattr(knobs, "LEARN_S", 0.05)
    with knobs.alone(), pytest.raises(ValueError, match="another call"):
        do(synth, "mutate", "0.1")
    assert do(synth, "mutate", "0.1 seed=1")["changed"]


def test_a_kept_state_is_never_pushed_out(synth, monkeypatch):
    monkeypatch.setattr(patches, "KEEP", 2)
    do(synth, "keep", "one")
    do(synth, "mutate", "0.1 seed=1")
    do(synth, "keep", "two")
    with pytest.raises(ValueError, match="2 states of this plugin are kept already.*one"):
        do(synth, "keep", "three")
    assert do(synth, "keep", "one")["names"] == ["before", "one", "two"]


@pytest.mark.anyio
async def test_the_tool_takes_them_as_settings(synth, monkeypatch):
    monkeypatch.setattr(server, "bridge", synth.bridge)
    args = {"target": "mixer", "index": 12, "slot": 0}
    out = json.loads(await server.fl_param(**args, settings="mutate=0.1", find="Knob"))
    assert out["changed"] == 6 and out["rows"][0][1].startswith("Knob")
    assert json.loads(await server.fl_param(**args, settings="Knob 1=0.3"))["params"]


def test_a_damaged_file_of_kept_states_is_not_written_over(synth):
    plugin = do(synth, "keep", "dark one")["plugin"]
    file = patches._file(plugin)
    damaged = b'{"dark one": {"at": 1,'
    file.write_bytes(damaged)
    with pytest.raises(ValueError, match="cannot be read"):
        do(synth, "keep", "other")
    assert file.read_bytes() == damaged
