"""A song around a voice: tempo, key, chords and place, on a synthetic singer."""

import struct

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from mcp import Client  # noqa: E402

from fl_mcp import flp, produce, server, vocal  # noqa: E402
from fl_mcp.music.compose import compose  # noqa: E402
from tests.test_band import studio  # noqa: E402, F401
from tests.test_hum import FS, sing  # noqa: E402

# Eight bars over A minor, F, C, G: every bar starts on a long note of its chord.
SONG = [
    (57, 0, 2), (60, 2, 1), (64, 3, 1), (65, 4, 2), (60, 6, 1), (57, 7, 1),
    (64, 8, 2), (67, 10, 1), (64, 11, 1), (62, 12, 2), (59, 14, 1), (55, 15, 1),
]  # fmt: skip
SONG = SONG + [(p, t + 16, d) for p, t, d in SONG]


@pytest.fixture
def voice(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_MODELS_DIR", str(tmp_path / "none"))
    path = tmp_path / "take one.wav"
    sf.write(path, sing(SONG, bpm=140), FS)
    return str(path)


def _clips(song):
    """(tick, ticks, offset in ms) of the audio clips."""
    ev = song._playlist_event(0)
    size = song._record_size(ev.data)
    out = []
    for at in range(0, len(ev.data), size):
        pos, base, item, length = struct.unpack_from("<IHHI", ev.data, at)
        if item < base:
            out.append((pos, length, struct.unpack_from("<f", ev.data, at + 24)[0]))
    return out


def test_the_song_takes_tempo_and_key_of_the_voice_and_chords_that_carry_it(voice):
    plan = vocal.write(voice, "trap", seed=4)
    heard = vocal.read(voice, plan.bpm)
    assert plan.bpm == 140 and plan.key in ("A minor", "C major")
    assert "lead" not in plan.roles and "chords" in plan.roles
    at = vocal.places(plan, 8)[0] * 4 + vocal.lead_in(heard["notes"])
    fits = [
        vocal.carries(compose("trap", key=plan.key, bpm=140, seed=plan.seed, sung=True,
                                             progression=p), heard["notes"], at)
        for p in vocal.GENRES["trap"].progressions["minor"]
    ]  # fmt: skip
    assert vocal.carries(plan, heard["notes"], at) == pytest.approx(max(fits), abs=0.02)
    assert max(fits) > min(fits)


def test_the_recording_lies_on_the_beat_in_every_hook(voice, studio):  # noqa: F811
    plan = vocal.write(voice, "trap", seed=4)
    made = produce.export_flp(plan, None, sounds=f"vocal={voice}")
    assert made["verify"]["ok"], made["verify"]
    song = flp.Flp.open(made["file"])
    hooks = [s.bar for s in plan.sections if s.kind in vocal.HOOKS and s.bars >= 8]
    assert made["vocal"]["at_bar"] == [b + 1 for b in hooks] and hooks
    beat = 60 / plan.bpm
    for (tick, _, offset), bar in zip(_clips(song), hooks, strict=True):
        first_note = tick / song.ppq * beat - offset / 1000 + 0.6  # it sings 0.6 s into the file
        assert first_note == pytest.approx(bar * 4 * beat, abs=0.03)
    assert made["no_channel"] == [] and made["vocal"]["on_the_chords"] > 0.4


def test_a_pickup_comes_before_the_bar(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_MODELS_DIR", str(tmp_path / "none"))
    path = tmp_path / "pickup.wav"
    late = [(p, t + 1, d) for p, t, d in SONG]
    sf.write(path, sing([(52, 0, 1), *late], bpm=140), FS)
    assert vocal.lead_in(vocal.read(str(path), 140)["notes"]) == -1


@pytest.mark.parametrize(
    "genre, heard, used", [("trap", 70, 140), ("dnb", 87, 174), ("house", 124.3, 124)]
)
def test_a_tempo_is_folded_into_the_genre(genre, heard, used):
    assert vocal.tempo_for(genre, heard) == used


def test_a_key_without_chords_in_the_genre_becomes_its_relative():
    assert vocal.key_for("trap", "A minor") == "A minor"
    without = next(g for g in vocal.GENRES if "major" not in vocal.GENRES[g].progressions)
    assert vocal.key_for(without, "C major") == "A minor"


def test_a_long_voice_starts_after_the_intro_and_makes_the_song_long_enough():
    plan = compose("pop", seed=1, length="short")
    assert vocal.places(plan, 30) == [plan.sections[0].bars]


@pytest.mark.anyio
async def test_the_tool_writes_a_song_around_the_voice(voice, studio):  # noqa: F811
    async with Client(server.mcp) as client:
        args = {"action": "flp", "genre": "trap", "seed": 4, "sounds": f"vocal={voice}"}
        result = await client.call_tool("fl_produce", args)
        assert not result.is_error, result.content[0].text
        assert '"vocal":{' in result.content[0].text.replace(" ", "")
        args["sounds"] = "vocal=C:/nowhere.wav"
        result = await client.call_tool("fl_produce", args)
        assert result.is_error and "audio file not found" in result.content[0].text
