"""Faults in a finished file: what is found, and that a clean one has none."""

import pytest

from fl_mcp import audio, qc

np = pytest.importorskip("numpy")
signal = pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")

FS = 44100


def song(seconds=8.0, seed=1):
    """Decaying chords over noise bursts: nothing in it is a fault."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * FS)) / FS
    beat = t % 0.5
    tone = sum(np.sin(2 * np.pi * hz * t) for hz in (110, 220.5, 331, 444)) / 4
    y = 0.4 * tone * np.exp(-3 * beat) * np.minimum(1, beat / 0.004)
    y += 0.2 * rng.normal(0, 1, len(t)) * np.exp(-60 * beat) * np.minimum(1, beat / 0.002)
    fade = np.minimum(1, (seconds - t) / 0.5)
    return np.stack([y, y], axis=1).astype("float32") * fade[:, None]


def test_a_clean_file_has_no_faults():
    assert qc.check(song(), FS) == ({}, [])


def test_clicks_are_counted_and_placed():
    x = song()
    for at in (1.3, 3.7, 3.7004):  # two jumps in half a millisecond are one click
        x[int(at * FS) :] += 0.15 if at != 3.7004 else -0.15
    faults, tips = qc.check(x, FS, loops=True)
    assert faults["clicks"] == 2 and "1.30, 3.70 s" in tips[0]


def test_mains_hum_is_named_with_its_level():
    x = song()
    x[int(2 * FS) : int(6 * FS)] = 0  # the quiet part in which it is heard
    t = np.arange(len(x)) / FS
    hum = sum(a * np.sin(2 * np.pi * 50 * k * t) for k, a in ((1, 0.004), (2, 0.002), (3, 0.001)))
    faults, tips = qc.check(x + hum[:, None].astype("float32"), FS, loops=True)
    assert faults["hum"]["hz"] == 50 and -56 < faults["hum"]["db"] < -48
    assert any("notch 50, 100 and 150 Hz" in tip for tip in tips)


@pytest.mark.parametrize("key", [31, 32, 34, 35])  # G1 at 49.0 Hz to B1 at 61.7 Hz
def test_a_low_note_that_rings_on_is_no_mains_hum(key):
    x = song()
    x[int(2 * FS) : int(6 * FS)] = 0
    t, hz = np.arange(len(x)) / FS, 440 * 2 ** ((key - 69) / 12)
    note = sum(a * np.sin(2 * np.pi * hz * k * t) for k, a in ((1, 0.01), (2, 0.004), (3, 0.002)))
    faults, _ = qc.check(x + note[:, None].astype("float32"), FS, loops=True)
    assert "hum" not in faults


def test_a_steady_noise_floor_is_measured():
    x = song()
    x[int(2 * FS) : int(6 * FS)] = 0
    noise = np.random.default_rng(3).normal(0, 0.001, x.shape).astype("float32")  # -60 dB
    faults, _ = qc.check(x + noise, FS, loops=True)
    assert faults["noise_floor_db"] == pytest.approx(-60, abs=1)


def test_an_end_that_is_cut_off_is_a_fault_but_not_in_a_loop():
    t = np.arange(4 * FS) / FS
    x = np.stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2, axis=1).astype("float32")
    faults, tips = qc.check(x, FS)
    assert faults["end_db"] == pytest.approx(-13.5, abs=0.5) and "cut off at the end" in tips[0]
    assert "end_db" not in qc.check(x, FS, loops=True)[0]


def test_the_cliff_of_a_lossy_encoder_is_found():
    noise = np.random.default_rng(5).normal(0, 0.1, (6 * FS, 2))
    wall = signal.firwin(801, 16000, fs=FS)
    cut = signal.fftconvolve(noise, wall[:, None], mode="same", axes=0).astype("float32")
    faults, tips = qc.check(cut, FS, loops=True)
    assert faults["cutoff_hz"] == pytest.approx(16000, abs=300) and "MP3 or AAC" in tips[-1]
    assert "cutoff_hz" not in qc.check(noise.astype("float32"), FS, loops=True)[0]
    # samples of 44.1 kHz in a render of 48 kHz are no MP3
    up = signal.resample_poly(noise, 160, 147, axis=0).astype("float32")
    assert "cutoff_hz" not in qc.check(up, 48000, loops=True)[0]


def test_silence_and_a_very_short_file_are_no_error():
    assert qc.check(np.zeros((FS, 2), "float32"), FS) == ({}, [])
    assert qc.check(np.zeros((10, 2), "float32"), FS) == ({}, [])


def test_the_report_carries_the_faults(tmp_path):
    x = song()
    x[int(1.3 * FS) :] += 0.15
    path = tmp_path / "a.wav"
    sf.write(path, x, FS, subtype="FLOAT")
    out = audio.report(path, loops=True)
    assert out["faults"]["clicks"] == 1 and any("click" in tip for tip in out["advice"])


@pytest.mark.parametrize("fs", [8000, 16000])
def test_a_low_rate_file_is_checked_without_a_crash(fs, tmp_path):
    t = np.arange(3 * fs) / fs
    x = np.stack([0.3 * np.sin(2 * np.pi * 110 * t)] * 2, axis=1).astype("float32")
    x[fs:] += 0.5  # one jump between two samples, on a smooth wave
    sf.write(tmp_path / "a.wav", x, fs, subtype="FLOAT")
    out = audio.report(tmp_path / "a.wav", loops=True)
    assert out["rate"] == fs and out["faults"]["clicks"] == 1
