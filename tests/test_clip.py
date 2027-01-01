"""A few seconds of a file for a model that hears."""

import base64
import io
import json

import pytest

from fl_mcp import audio, clip, server

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

FS = 44100


@pytest.fixture
def song(tmp_path):
    """Half a minute that is loud from 12 s to 24 s, there with another pitch."""

    def make(name="song.wav", level=0.4, rate=FS):
        t = np.arange(30 * rate) / rate
        loud = (t >= 12) & (t < 24)
        x = np.where(loud, level * np.sin(2 * np.pi * 880 * t), 0.02 * np.sin(2 * np.pi * 220 * t))
        sf.write(tmp_path / name, np.stack([x, x], 1), rate, subtype="FLOAT")
        return tmp_path / name

    return make


def heard(mp3):
    x, fs = sf.read(io.BytesIO(mp3), dtype="float32", always_2d=True)
    return x, fs


def pitch(x, fs):
    return float(np.argmax(np.abs(np.fft.rfft(x[:fs, 0]))))


def test_the_loudest_place_or_the_one_that_is_named(song):
    (mp3,), about = clip.cut(song())
    x, fs = heard(mp3)
    assert len(mp3) < 300_000 and len(x) / fs == pytest.approx(clip.SECONDS, abs=0.1)
    assert 12 <= about["clips"][0]["from_s"] <= 14 and pitch(x[fs:], fs) == pytest.approx(880, 0.01)
    for words in ("hear@25", "picture hear@0:25"):
        (mp3,), about = clip.cut(song(), ops=words)
        assert about["clips"][0] == {"file": "song.wav", "from_s": 25.0, "seconds": 5.0}
        assert pitch(heard(mp3)[0][fs:], fs) == pytest.approx(220, 0.01)
    with pytest.raises(ValueError, match="song.wav ends at 30 s"):
        clip.cut(song(), ops="hear@1:00")


def test_two_files_are_equally_loud_and_none_is_turned_up(song):
    made, about = clip.cut(song(), song("other.wav", 0.1, 96000))
    a, b = (audio.loudness(*heard(m))["lufs_i"] for m in made)
    assert a == pytest.approx(b, abs=0.3)
    assert about["clips"][0]["turned_db"] == pytest.approx(-12, abs=0.2)
    assert "turned_db" not in about["clips"][1]


def test_only_the_word_itself_asks_for_a_sound():
    assert clip.wanted("ab hear") and clip.wanted("HEAR@1:05, picture") and clip.wanted("hear;ab")
    assert not clip.wanted(None) and not clip.wanted("heart") and not clip.wanted("shear hear@x")


def test_a_short_or_silent_file_is_no_problem(tmp_path):
    for name, x in (("short.wav", np.ones(FS // 5) * 0.1), ("silent.wav", np.zeros(FS))):
        sf.write(tmp_path / name, x, FS)
        (mp3,), _ = clip.cut(tmp_path / name)
        assert mp3


@pytest.mark.anyio
async def test_the_tool_sends_the_sound_beside_the_numbers_and_the_picture(song):
    from mcp import Client

    async with Client(server.mcp) as client:
        plain = await client.call_tool("fl_audio", {"action": "analyze", "path": str(song())})
        both = await client.call_tool(
            "fl_audio", {"action": "analyze", "path": str(song()), "ops": "picture hear"}
        )
        pair = await client.call_tool(
            "fl_audio",
            {
                "action": "compare",
                "path": str(song()),
                "reference": str(song("b.wav", 0.2)),
                "ops": "hear@13",
            },
        )
    assert [c.type for c in plain.content] == ["text"]
    assert [c.type for c in both.content] == ["text", "image", "audio"]
    assert json.loads(both.content[0].text)["sound"]["clips"][0]["file"] == "song.wav"
    assert [c.type for c in pair.content] == ["text", "audio", "audio"]
    assert pair.content[1].mime_type in ("audio/mpeg", "audio/mp3")
    assert heard(base64.b64decode(pair.content[1].data))[1] == FS
