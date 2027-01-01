"""Sample files that neither libsndfile nor `wave` read."""

import shutil
import struct
import subprocess

import pytest

from fl_mcp import library, samplefile


def block(frames, flags, magic=b"wvpk"):
    return struct.pack("<4sIHBBIIIII", magic, 24, 0x410, 0, 0, frames, 0, frames, flags, 0)


def test_a_wavpack_file_states_its_length_and_rate(tmp_path):
    path = tmp_path / "hit.wv"
    path.write_bytes(block(22050, 9 << 23))
    assert samplefile.length(path) == (22050, 44100)
    path.write_bytes(block(48000, 10 << 23 | 0x7F))
    assert samplefile.length(path) == (48000, 48000)


@pytest.mark.parametrize("frames, flags", [(0xFFFFFFFF, 9 << 23), (100, 15 << 23)])
def test_a_wavpack_file_without_length_or_rate_is_refused(tmp_path, frames, flags):
    path = tmp_path / "hit.wv"
    path.write_bytes(block(frames, flags))
    with pytest.raises(ValueError, match="does not state its length"):
        samplefile.length(path)


def test_without_ffmpeg_the_reason_is_given(tmp_path, monkeypatch):
    pytest.importorskip("soundfile")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    path = tmp_path / "hit.wv"
    path.write_bytes(block(100, 9 << 23))
    with pytest.raises(ValueError, match="needs ffmpeg"):
        samplefile.load(path)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg writes the file")
def test_a_wavpack_file_is_read_as_it_was_written(tmp_path):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    wave = 0.5 * np.sin(2 * np.pi * 440 * np.arange(8820) / 44100).astype("float32")
    sf.write(tmp_path / "a.wav", np.stack([wave, -wave], axis=1), 44100, subtype="PCM_24")
    made = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", tmp_path / "a.wav", tmp_path / "a.wv"], check=False
    )
    if made.returncode:
        pytest.skip("this ffmpeg writes no WavPack")
    x, rate = samplefile.load(tmp_path / "a.wv")
    assert rate == 44100 and x.shape == (8820, 2)
    assert np.abs(x[:, 0] - wave).max() < 1e-6
    assert samplefile.length(tmp_path / "a.wv") == (8820, 44100)
    assert len(samplefile.load(tmp_path / "a.wv", 0.1)[0]) == 4410


def test_the_library_lists_wavpack_samples():
    assert ".wv" in library.SAMPLE_EXT
