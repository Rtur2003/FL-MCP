"""Two versions of one piece, before and after a change."""

import json

import pytest

from fl_mcp import abtest, server

np = pytest.importorskip("numpy")
signal = pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")

FS = 44100


@pytest.fixture
def music():
    rng = np.random.default_rng(4)
    t = np.arange(12 * FS) / FS
    env = np.exp(-6 * (t % 0.5)) * (0.4 + 0.6 * (np.floor(t * 2) % 4 == 0))
    noise = signal.sosfilt(signal.butter(1, 3000, fs=FS, output="sos"), rng.normal(0, 1, len(t)))
    left = 0.15 * noise * env + 0.15 * np.sin(2 * np.pi * 55 * t) * env
    right = np.roll(left, 40) * 0.9
    return np.stack([left, right], axis=1)


@pytest.fixture
def file(tmp_path):
    def write(name, x):
        sf.write(tmp_path / name, x, FS, subtype="FLOAT")
        return tmp_path / name

    return write


def test_a_version_that_is_only_louder_and_later_is_the_same(music, file):
    late = np.concatenate([np.zeros((3210, 2)), music * 10 ** (3 / 20)])
    out = abtest.ab(file("b.wav", late), file("a.wav", music))
    assert out["late_ms"] == pytest.approx(3210 / FS * 1000, abs=0.01)
    assert out["louder_lu"] == 3.0 and out["rest_db"] < -100
    assert out["changed"] == ["only the level, by +3.0 dB"]
    same = abtest.ab(file("c.wav", music), file("a.wav", music))
    assert same["changed"] == ["nothing"]


def test_files_of_a_few_seconds_are_lined_up_too(music, file):
    part = music[: 5 * FS]
    for late in (3, round(0.01 * FS)):
        later = np.concatenate([np.zeros((late, 2)), part])[: 5 * FS]
        out = abtest.ab(file("b.wav", later), file("a.wav", part))
        assert out["late_ms"] == pytest.approx(late / FS * 1000, abs=0.01)
        assert out["rest_db"] < -60
    assert abtest.ab(file("c.wav", part[: 3 * FS]), file("a.wav", part))["late_ms"] == 0


def test_a_change_of_tone_is_named_at_equal_loudness(music, file):
    b, a = signal.butter(2, 6000, "high", fs=FS)
    bright = 2 * (music + 1.0 * signal.lfilter(b, a, music, axis=0))
    out = abtest.ab(file("b.wav", bright), file("a.wav", music))
    assert out["louder_lu"] > 5 and out["rest_db"] > -40
    assert out["changed"][0].split()[0] in ("air", "presence", "brilliance", "highs", "high")
    assert "+" in out["changed"][0]


def test_the_place_of_a_change_is_found(music, file):
    other = music.copy()
    other[5 * FS : 6 * FS] *= 0.2
    out = abtest.ab(file("b.wav", other), file("a.wav", music))
    first = out["most_changed"][0]
    assert first["from_s"] == 5.0 and first["to_s"] == 6.0


def test_the_versions_are_written_equally_loud(music, file, tmp_path):
    out = abtest.ab(file("b.wav", music * 0.5), file("a.wav", music), tmp_path / "ab")
    (x, _), (y, _) = (sf.read(f) for f in out["listen"])
    assert x.shape == y.shape and np.abs(x - y).max() < 2e-3
    assert np.abs(x).max() <= np.abs(music).max()


def test_another_song_is_refused(music, file):
    other = np.random.default_rng(9).normal(0, 0.1, music.shape)
    with pytest.raises(ValueError, match="not two versions"):
        abtest.ab(file("b.wav", other), file("a.wav", music))


@pytest.mark.anyio
async def test_the_tool_answers_for_ab(music, file):
    a, b = str(file("a.wav", music)), str(file("b.wav", music * 0.5))
    out = json.loads(await server.fl_audio("compare", path=b, reference=a, ops="ab"))
    assert out["changed"] == ["only the level, by -6.0 dB"]
    text, image = await server.fl_audio("compare", path=b, reference=a, ops="ab picture")
    assert json.loads(text)["louder_lu"] == -6.0 and image.data[:4] == b"\x89PNG"


def test_the_place_of_a_change_is_as_loud_relative_to_the_music_whatever_the_level(music, file):
    t = np.arange(len(music)) / FS
    tone = 0.05 * np.sin(2 * np.pi * 1000 * t) * ((t >= 5) & (t < 6))
    louder = abtest.ab(file("b.wav", 2 * music + tone[:, None]), file("a.wav", music))
    same = abtest.ab(file("c.wav", music + tone[:, None] / 2), file("d.wav", music))
    assert louder["louder_lu"] == pytest.approx(6.0, abs=0.5)
    assert louder["most_changed"][0]["from_s"] == 5.0
    assert louder["most_changed"][0]["rest_db"] == pytest.approx(
        same["most_changed"][0]["rest_db"], abs=1.0
    )


def test_a_later_copy_of_a_held_tone_is_lined_up_to_the_sample(file):
    t = np.arange(3 * FS) / FS
    clip = np.stack([0.2 * np.sin(2 * np.pi * 220 * t), np.zeros(len(t))], axis=1)
    later = np.concatenate([np.zeros((2 * FS, 2)), clip])
    out = abtest.ab(file("b.wav", later), file("a.wav", clip))
    assert out["late_ms"] == pytest.approx(2000.0, abs=0.01)
    assert "polarity" not in out and out["rest_db"] < -100
    assert out["changed"] == ["nothing"]


def test_a_short_clip_that_starts_well_into_a_longer_file_is_lined_up(file):
    rng = np.random.default_rng(1)
    t = np.arange(FS) / FS
    sound = 0.2 * np.sin(2 * np.pi * 220 * t) + 0.05 * rng.normal(size=FS)
    clip = np.stack([sound, sound * 0.8], axis=1)
    later = np.concatenate([np.zeros((round(0.6 * FS), 2)), clip])[:FS]
    out = abtest.ab(file("b.wav", later), file("a.wav", clip))
    assert out["late_ms"] == pytest.approx(600.0, abs=0.05)
    assert out["rest_db"] < -60 and out["changed"] == ["nothing"]


def test_an_out_of_phase_stereo_file_compares_with_itself(file):
    t = np.arange(3 * FS) / FS
    tone = 0.2 * np.sin(2 * np.pi * 220 * t)
    clip = np.stack([tone, -tone], axis=1)
    out = abtest.ab(file("b.wav", clip), file("a.wav", clip))
    assert out["late_ms"] == 0 and "polarity" not in out
    assert out["rest_db"] < -100 and out["changed"] == ["nothing"]


def test_a_silent_file_is_named_as_silent(file):
    quiet = np.zeros((2 * FS, 2))
    with pytest.raises(ValueError, match="one of the files is silent"):
        abtest.ab(file("b.wav", quiet), file("a.wav", quiet))


def test_a_change_of_stereo_width_lines_up_the_same_piece():
    fs = 8000
    rng = np.random.default_rng(17)
    m = rng.normal(size=3 * fs) * 0.1
    s = rng.normal(size=3 * fs) * 0.1
    a = np.stack([m + 0.9 * s, m - 0.9 * s], axis=1)
    b = np.stack([m + 1.1 * s, m - 1.1 * s], axis=1)
    late, alike = abtest._shift(np, a.astype("float32"), b.astype("float32"), fs)
    assert late == 0 and alike == pytest.approx(1.0, abs=0.01)
