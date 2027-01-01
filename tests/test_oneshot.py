"""Drums, 808s and effects made from nothing."""

import json

import pytest

from fl_mcp import audio, oneshot, server

np = pytest.importorskip("numpy")
pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")


def pitch(x, first=0.15, seconds=0.4):
    a = int(first * oneshot.FS)
    piece = x[a : a + int(seconds * oneshot.FS)].mean(axis=1)
    power = np.abs(np.fft.rfft(piece * np.hanning(len(piece)), 1 << 18))
    return power.argmax() * oneshot.FS / (1 << 18)


def share_above(x, hz):
    power = np.abs(np.fft.rfft(x.mean(axis=1))) ** 2
    return float(power[int(hz * len(x) / oneshot.FS) :].sum() / power.sum())


@pytest.mark.parametrize("kind", list(oneshot.KINDS))
def test_every_kind_starts_and_ends_at_zero_with_its_peak_at_minus_one(kind):
    x = oneshot.make(kind)
    assert x.ndim == 2 and x.shape[1] in (1, 2)
    assert float(np.abs(x).max()) == pytest.approx(10 ** (-1 / 20))
    assert not x[0].any() and not x[-1].any()
    assert np.isfinite(x).all() and abs(float(x.mean())) < 0.02


def test_an_808_has_the_pitch_that_was_asked_for():
    x = oneshot.make("808", hz=43.65, decay=1.5, drive=0.0)
    assert pitch(x) == pytest.approx(43.65, rel=0.02)


def test_an_808_can_be_heard_on_a_small_speaker():
    clean, plain = (share_above(oneshot.make("808", drive=d), 120) for d in (0.0, 0.6))
    assert clean < 0.01 < 0.05 < plain
    assert np.array_equal(oneshot.make("808"), oneshot.make("808", drive=0.6))


def test_a_file_with_one_channel_is_as_loud_as_fl_plays_it():
    x = oneshot.make("808")
    assert x.shape[1] == 1
    assert audio.crest(x, oneshot.FS) == audio.crest(np.repeat(x, 2, axis=1), oneshot.FS)


def test_the_kinds_sound_like_what_they_are_called():
    top = {k: share_above(oneshot.make(k), 5000) for k in ("kick", "808", "snare", "hat", "tom")}
    assert top["hat"] > 0.9 and max(top["kick"], top["808"], top["tom"]) < 0.02
    assert 0.02 < top["snare"] < 0.9


def test_a_riser_rises_and_a_downlifter_falls():
    for kind, louder_at_the_end in (("riser", True), ("downlifter", False)):
        x = oneshot.make(kind, seconds=2.0)
        assert len(x) == 2 * oneshot.FS
        half = len(x) // 2
        first, second = (float(np.square(p).mean()) for p in (x[:half], x[half:]))
        assert (second > 4 * first) == louder_at_the_end


def test_the_same_seed_is_the_same_sound():
    assert np.array_equal(oneshot.make("snare", seed=3), oneshot.make("snare", seed=3))
    assert not np.array_equal(oneshot.make("snare", seed=3), oneshot.make("snare", seed=4))


@pytest.mark.parametrize(
    "ops, says",
    [
        ("make", "make what"),
        ("make gong", "make what"),
        ("make kick loud", "is no setting"),
        ("make kick note=H1", "a note is a MIDI number"),
        ("make kick decay=99", "between 0.01 and 8"),
        ("make kick tone=0.5", "kick has no tone"),
        ("make riser beats=8", "beats needs bpm"),
    ],
)
def test_what_cannot_be_made_is_said(ops, says, tmp_path):
    with pytest.raises(ValueError, match=says):
        oneshot.run(ops, None, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.anyio
async def test_the_tool_writes_the_file(tmp_path):
    out = json.loads(
        await server.fl_audio("chop", ops="make 808 note=F1 decay=0.8", out_dir=str(tmp_path))
    )
    x, rate = sf.read(out["file"])
    assert rate == 44100 and out["root"] == 29 and out["shape"]["hz"] == pytest.approx(43.654)
    assert len(x) / rate == pytest.approx(out["dur_s"], abs=0.001)
    riser = json.loads(
        await server.fl_audio("chop", ops="make riser beats=8", bpm=120, out_dir=str(tmp_path))
    )
    assert riser["dur_s"] == 4.0
