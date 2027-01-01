"""The picture of a sound: a PNG with a wave, a spectrum over time and the loudness."""

import json
import struct
import zlib

import pytest

from fl_mcp import picture, server

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

FS = 44100


def pixels(png):
    """The image of a PNG that `picture` wrote."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    at, body, size = 8, b"", None
    while at < len(png):
        length, name = struct.unpack_from(">I4s", png, at)
        data = png[at + 8 : at + 8 + length]
        assert struct.unpack_from(">I", png, at + 8 + length)[0] == zlib.crc32(name + data)
        if name == b"IHDR":
            size = struct.unpack(">IIBBBBB", data)
        elif name == b"IDAT":
            body += data
        at += 12 + length
    width, height = size[:2]
    rows = np.frombuffer(zlib.decompress(body), "uint8").reshape(height, 1 + 3 * width)
    assert not rows[:, 0].any()
    return rows[:, 1:].reshape(height, width, 3)


@pytest.fixture
def tone(tmp_path):
    def make(name, hz, level=0.3, seconds=3.0):
        t = np.arange(int(seconds * FS)) / FS
        x = level * np.sin(2 * np.pi * hz * t)
        x[: len(x) // 2] = 0
        path = tmp_path / name
        sf.write(path, np.stack([x, x], axis=1), FS)
        return path

    return make


def spectrum_of(image, top=picture.PAD):
    first = top + picture.WAVE + picture.PAD
    return image[first : first + picture.SPECTRUM, picture.LEFT : -picture.PAD].sum(axis=2)


def test_a_tone_is_one_bright_line_at_its_pitch_and_time(tone):
    heat = spectrum_of(pixels(picture.draw(tone("a.wav", 1000)))).astype(int)
    row = int(heat[:, 700].argmax())
    share = 1 - row / (picture.SPECTRUM - 1)
    hz = picture.LOW_HZ * (picture.HIGH_HZ / picture.LOW_HZ) ** share
    assert hz == pytest.approx(1000, rel=0.04)
    assert heat[row, 700] > 400 and heat[row, 100] < 60  # the first half is silent


def test_two_files_are_shown_below_each_other_as_loud_as_the_first(tone):
    one = pixels(picture.draw(tone("a.wav", 440)))
    both = pixels(picture.draw(tone("a.wav", 440), None, tone("b.wav", 440, level=0.05)))
    half = both.shape[0] // 2
    assert half == one.shape[0]
    a, b = both[:half].astype(int), both[half:].astype(int)
    assert np.abs(a - b).mean() < 0.5


def test_the_target_is_drawn_and_a_short_file_works(tone):
    path = tone("a.wav", 440)
    plain, aimed = pixels(picture.draw(path)), pixels(picture.draw(path, -14.0))
    goal = (aimed == picture._GOAL).all(axis=2).any(axis=1)
    assert goal.sum() == 1 and not (plain == picture._GOAL).all(axis=2).any()
    assert pixels(picture.draw(tone("s.wav", 440, seconds=0.2))).shape == plain.shape


@pytest.mark.anyio
async def test_the_tool_answers_with_the_numbers_and_the_picture(tone):
    a, b = str(tone("a.wav", 440)), str(tone("b.wav", 880))
    text, image = await server.fl_audio("analyze", path=a, ops="picture")
    assert json.loads(text)["file"] == a and pixels(image.data).shape[1] == picture.WIDTH
    text, image = await server.fl_audio("compare", path=a, reference=b, ops="picture")
    assert pixels(image.data).shape[0] > picture.WAVE + picture.SPECTRUM + 300
    assert isinstance(await server.fl_audio("analyze", path=a), str)
