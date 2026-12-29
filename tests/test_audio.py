"""Loudness, peaks, stereo and spectrum, checked against signals whose answers are known."""

import math
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
sf = pytest.importorskip("soundfile")

from fl_mcp import audio, locks, render  # noqa: E402
from fl_mcp import flp as flpfile  # noqa: E402
from tests.flpgen import template  # noqa: E402

FS = 48000


def sine(db, seconds=20.0, hz=997.0, fs=FS, phase=0.0):
    t = np.arange(int(fs * seconds)) / fs
    return (10 ** (db / 20) * np.sin(2 * np.pi * hz * t + phase)).astype("float32")


def stereo_of(x, y=None):
    return np.stack([x, x if y is None else y], axis=1)


def wav(tmp_path, data, name="x.wav", fs=FS, subtype="FLOAT"):
    path = tmp_path / name
    sf.write(str(path), data, fs, subtype=subtype)
    return path


def test_the_k_weighting_filters_match_the_standard_at_48_khz():
    (b1, a1), (b2, a2) = audio.k_filters(48000)
    assert b1 == pytest.approx([1.53512485958697, -2.69169618940638, 1.19839281085285], abs=1e-9)
    assert a1[1:] == pytest.approx([-1.69065929318241, 0.73248077421585], abs=1e-9)
    assert b2 == pytest.approx([1.0, -2.0, 1.0], abs=1e-9)
    assert a2[1:] == pytest.approx([-1.99004745483398, 0.99007225036621], abs=1e-6)


@pytest.mark.parametrize("db", [-23.0, -33.0, -14.0, -6.0])
def test_a_997_hz_stereo_sine_reads_its_own_level_in_lufs(db):
    got = audio.loudness(stereo_of(sine(db)), FS)
    assert got["lufs_i"] == pytest.approx(db, abs=0.1)
    assert got["lufs_m_max"] == pytest.approx(db, abs=0.1)
    assert got["lufs_s_max"] == pytest.approx(db, abs=0.1)
    assert got["lra"] == pytest.approx(0.0, abs=0.1)


def test_one_channel_of_a_stereo_pair_is_three_db_quieter():
    mono = stereo_of(sine(-20), np.zeros(FS * 20, dtype="float32"))
    assert audio.loudness(mono, FS)["lufs_i"] == pytest.approx(-23.0, abs=0.1)


def test_other_sample_rates_give_the_same_loudness():
    for fs in (44100, 96000):
        x = stereo_of(sine(-23, fs=fs))
        assert audio.loudness(x, fs)["lufs_i"] == pytest.approx(-23.0, abs=0.15)


def test_quiet_passages_are_gated_out_of_the_integrated_loudness():
    x = np.concatenate([sine(-23, 10), sine(-60, 10)])
    got = audio.loudness(stereo_of(x), FS)
    assert got["lufs_i"] == pytest.approx(-23.0, abs=0.15)
    assert got["lufs_s_max"] == pytest.approx(-23.0, abs=0.15)


def test_loudness_range_is_the_spread_of_short_term_loudness():
    x = np.concatenate([sine(-20, 30), sine(-30, 30)])
    assert audio.loudness(stereo_of(x), FS)["lra"] == pytest.approx(10.0, abs=0.6)


def test_silence_has_no_loudness():
    got = audio.loudness(np.zeros((FS * 5, 2), dtype="float32"), FS)
    assert got["lufs_i"] is None and got["lra"] is None


def test_true_peak_finds_what_sits_between_the_samples():
    x = sine(0, 2.0, hz=FS / 4, phase=math.pi / 4)  # every sample is +-0.7071, the wave peaks at 1
    data = stereo_of(x)
    assert audio.peaks(data)["peak_db"] == pytest.approx(-3.0, abs=0.1)
    assert audio.true_peak(data) == pytest.approx(0.0, abs=0.25)


def test_the_spectrum_puts_a_tone_in_its_band_and_noise_spread_by_width():
    s = audio.spectrum(stereo_of(sine(-12, 5, hz=100)), FS)
    assert s["bass"] > -0.5 and all(v < -25 for k, v in s.items() if k != "bass")
    noise = np.random.default_rng(1).uniform(-0.5, 0.5, (FS * 8, 2)).astype("float32")
    n = audio.spectrum(noise, FS)
    assert n["air"] > n["sub"] + 15 and n["high_mid"] > n["mid"]
    assert sum(10 ** (v / 10) for v in n.values()) == pytest.approx(1.0, abs=0.12)


def test_stereo_correlation_width_and_mono_compatibility():
    rng = np.random.default_rng(2)
    a, b = (
        rng.uniform(-0.5, 0.5, FS * 5).astype("float32"),
        rng.uniform(-0.5, 0.5, FS * 5).astype("float32"),
    )
    same = audio.stereo(stereo_of(a), FS)
    assert (
        same["corr"] == 1.0
        and same["side_db"] < -60
        and same["mono_loss_db"] == pytest.approx(0, abs=0.01)
    )
    flipped = audio.stereo(stereo_of(a, -a), FS)
    assert flipped["corr"] == -1.0 and flipped["mono_loss_db"] < -30
    apart = audio.stereo(stereo_of(a, b), FS)
    assert abs(apart["corr"]) < 0.05 and apart["side_db"] == pytest.approx(0.0, abs=0.5)
    assert audio.stereo(a.reshape(-1, 1), FS) is None


def test_a_wide_low_end_is_visible_in_the_side_signal():
    rng = np.random.default_rng(3)
    low = sine(-10, 5, hz=60)
    wide = audio.stereo(stereo_of(low, -low), FS)
    centred = audio.stereo(stereo_of(low), FS)
    assert wide["low_side_db"] > -3 and centred["low_side_db"] < -40
    assert rng is not None


def test_clipping_dc_and_silence_are_counted():
    x = np.clip(sine(6, 6.0, hz=200), -1, 1)
    lead, tail = np.zeros(FS * 2, dtype="float32"), np.zeros(FS * 4, dtype="float32")
    data = stereo_of(np.concatenate([lead, x + 0.02, tail]))
    p = audio.peaks(data)
    assert p["clipped"] > 100 and p["dc"] == pytest.approx(0.02, abs=0.003)
    assert p["lead"] == pytest.approx(FS * 2, abs=50) and p["trail"] == pytest.approx(
        FS * 4, abs=50
    )


def test_clipping_is_counted_in_each_channel_alone():
    x = np.zeros((FS, 2), "float32")
    x[[10, 12, 14], 0] = x[[11, 13], 1] = 1.0
    assert audio.peaks(x)["clipped"] == 0
    x[100:105, 0] = 1.0
    assert audio.peaks(x)["clipped"] == 3


def test_surround_channels_count_more_and_the_lfe_not_at_all():
    def level(channels, at):
        x = np.zeros((FS * 4, channels), "float32")
        x[:, at] = sine(-20, 4)
        return audio.loudness(x, FS)["lufs_i"]

    front = level(6, 0)
    assert front == level(5, 0) == level(2, 0) == pytest.approx(-23.0, abs=0.1)
    assert level(6, 4) == level(5, 3) == pytest.approx(front + 1.5, abs=0.1)
    assert level(6, 3) is None
    # 7.1: the pair in the back is outside the 60 to 120 degrees that count more
    assert level(8, 4) == level(8, 5) == front
    assert level(8, 6) == level(8, 7) == pytest.approx(front + 1.5, abs=0.1)


def test_the_true_peak_of_a_long_file_is_that_of_its_parts():
    x = stereo_of(sine(-20, 45, hz=100))
    spot = 1 << 20  # where one piece ends and the next begins
    x[spot - 40 : spot + 40] = stereo_of(sine(-1, 1, hz=FS / 4, phase=math.pi / 4))[:80]
    assert audio.true_peak(x) == audio.true_peak(x[spot - 1000 : spot + 1000]) > -1.5


def test_broken_samples_are_named_with_their_place(tmp_path):
    x = stereo_of(sine(-12, 2))
    x[FS] = np.nan, 0.1
    x[FS + 5, 1] = np.inf
    with pytest.raises(ValueError, match=r"2 samples of x.wav are not numbers .* first at 1.00 s"):
        audio.report(wav(tmp_path, x))


def test_a_file_too_short_for_a_loudness_is_not_called_silent(tmp_path):
    assert (
        "shorter than the 0.4 s"
        in audio.report(wav(tmp_path, stereo_of(sine(-12, 0.2))))["advice"][0]
    )


def test_a_reference_at_a_lower_rate_is_compared_over_what_it_can_hold(tmp_path):
    from scipy import signal

    noise = np.random.default_rng(5).uniform(-0.3, 0.3, (FS * 8, 2)).astype("float32")
    low = signal.resample_poly(noise, 147, 320, axis=0).astype("float32")
    mix, ref = wav(tmp_path, noise), wav(tmp_path, low, "ref.wav", 22050)
    assert audio.compare(mix, ref)["tonal"] == audio.compare(ref, mix)["tonal"] == []


def test_the_report_gives_measurements_and_plain_advice(tmp_path):
    loud = stereo_of(np.clip(sine(8, 10, hz=150), -1, 1))  # hard clipped and loud
    out = audio.report(wav(tmp_path, loud), target_lufs=-14.0)
    assert out["channels"] == 2 and out["rate"] == FS and out["dur_s"] == 10.0
    text = " | ".join(out["advice"])
    assert "louder than the -14.0 target" in text and "true peak" in text and "clipped" in text
    assert "crest factor" in text


def test_a_balanced_file_has_no_complaints(tmp_path):
    rng = np.random.default_rng(4)
    music = (0.07 * rng.standard_normal((FS * 12, 2))).astype("float32")
    out = audio.report(wav(tmp_path, music), target_lufs=out_lufs(music))
    assert [t for t in out["advice"] if "louder" in t or "quieter" in t or "peak" in t] == []


def out_lufs(x):
    return audio.loudness(x, FS)["lufs_i"]


def test_quieter_than_the_target_says_to_raise_the_limiter_input(tmp_path):
    rng = np.random.default_rng(5)
    quiet = (0.02 * rng.standard_normal((FS * 8, 2))).astype("float32")
    advice = audio.report(wav(tmp_path, quiet), target_lufs=-9.0)["advice"]
    assert any("quieter than the -9.0 target" in t and "limiter" in t for t in advice)


def test_a_clean_file_at_its_target_passes_every_gate(tmp_path):
    rng = np.random.default_rng(11)
    n = FS * 10
    mid, side = rng.standard_normal(n), rng.standard_normal(n)
    x = np.stack([mid + 0.2 * side, mid - 0.2 * side], axis=1)  # mostly centred, even level
    x = (x / np.abs(x).max() * 0.5).astype("float32")
    path = wav(tmp_path, x)
    target = audio.loudness(x, FS)["lufs_i"]
    out = audio.report(path, target_lufs=target)["gates"]
    assert out == {
        "ready": True,
        "failed": [],
        "passed": [
            "loudness",
            "true_peak",
            "crest",
            "mono",
            "mono_loss",
            "low_end",
            "clipping",
            "dc",
            "integrity",
        ],
    }
    # with no target chosen, loudness is not a gate; the rest still decide
    free = audio.report(path)["gates"]
    assert free["ready"] and free["not_checked"] == ["loudness: give target or genre"]
    assert "loudness" not in free["passed"]


def test_gates_name_what_fails_with_its_value_and_its_limit(tmp_path):
    rng = np.random.default_rng(12)
    n = FS * 8
    left = rng.standard_normal(n)
    x = np.stack([left, -left], axis=1) * 0.5  # out of phase, and over full scale
    x = np.clip(x, -1.0, 1.0).astype("float32")
    out = audio.report(wav(tmp_path, x), target_lufs=-14.0, ceiling_db=-1.0)["gates"]
    failed = {f["gate"]: f for f in out["failed"]}
    assert out["ready"] is False
    assert set(failed) == {"loudness", "true_peak", "mono", "mono_loss", "low_end", "clipping"}
    assert (
        failed["true_peak"]["needs"] == "at or under -1.0 dBTP" and failed["true_peak"]["is"] > -1
    )
    assert failed["loudness"]["needs"] == "-14.0 LUFS, give or take 1"
    assert failed["mono"]["is"] < 0 and failed["clipping"]["is"] > 0
    assert out["passed"] == ["crest", "dc", "integrity"]


def test_a_quiet_target_lets_dynamics_through_and_a_mono_file_skips_the_stereo_gates(tmp_path):
    n = FS * 8
    t = np.arange(n) / FS
    hit = np.sin(2 * np.pi * 220 * t) * np.exp(-((t % 2.0) * 9))  # a pluck every two seconds
    path = wav(tmp_path, (0.5 * hit).astype("float32").reshape(-1, 1), "pluck.wav")
    got = audio.report(path)
    assert got["crest_db"] > 16
    crest = next(f for f in got["gates"]["failed"] if f["gate"] == "crest")
    assert crest["needs"] == "6 to 16 dB"
    quiet = audio.report(path, target_lufs=-18.0)["gates"]
    assert "crest" in quiet["passed"]
    assert "mono, mono_loss, low_end: the file is mono" in quiet["not_checked"]


def test_comparing_with_a_reference_points_at_the_bands_that_differ(tmp_path):
    rng = np.random.default_rng(6)
    white = rng.standard_normal(FS * 10).astype("float64")
    dark = np.copy(white)
    for i in range(1, len(dark)):  # one-pole low-pass: dull
        dark[i] = dark[i - 1] + 0.15 * (white[i] - dark[i - 1])
    mix = wav(tmp_path, stereo_of((0.1 * dark / dark.std()).astype("float32")), "mix.wav")
    ref = wav(tmp_path, stereo_of((0.1 * white / white.std()).astype("float32")), "ref.wav")
    out = audio.compare(mix, ref)
    bands = {m["band"]: m["delta_db"] for m in out["tonal"]}
    assert bands["bass"] > 1.5 and bands["air"] < -1.5 and bands["high"] < -1.5
    assert any("lift it" in m["advice"] for m in out["tonal"])
    assert any("cut it" in m["advice"] for m in out["tonal"])
    assert out["loudness_diff_lu"] is not None and abs(out["width_diff_db"]) < 1
    # the differences come back as things to do, the largest tonal ones first
    moves = {m["about"]: m for m in out["moves"]}
    assert len([m for m in out["moves"] if m["about"] in bands]) == 3
    assert out["moves"][0]["diff"] == max(bands.values(), key=abs)
    assert moves["air"]["do"] == "shelf up above 10 kHz on the drum bus"
    assert "width" not in moves and out["crest_diff_db"] == pytest.approx(0, abs=2)


def test_a_reference_that_is_louder_wider_and_more_squashed_gives_three_more_moves(tmp_path):
    rng = np.random.default_rng(8)
    n = FS * 10
    mid, side = rng.standard_normal(n), rng.standard_normal(n)
    beat = 1.0 + 6.0 * (np.arange(n) % (FS // 2) < FS // 40)  # a hit every half second
    mix = np.stack([mid * beat, mid * beat], axis=1) * 0.01  # mono, dynamic and quiet
    ref = np.stack([mid + 0.6 * side, mid - 0.6 * side], axis=1) * 0.1  # wide, even and loud
    out = audio.compare(
        wav(tmp_path, mix.astype("float32"), "mix.wav"),
        wav(tmp_path, ref.astype("float32"), "ref.wav"),
    )
    about = [m["about"] for m in out["moves"]]
    assert about[-3:] == ["width", "crest", "loudness"]  # loudness last
    moves = {m["about"]: m for m in out["moves"]}
    assert moves["width"]["diff"] < -2 and "widen pads" in moves["width"]["do"]
    assert moves["crest"]["diff"] > 2 and "bus compression" in moves["crest"]["do"]
    quieter = abs(out["loudness_diff_lu"])
    assert moves["loudness"]["do"] == (
        f"raise the master limiter's input by about {quieter} dB, last of all"
    )
    assert out["tonal"] == [] or all(m["about"] != "loudness" for m in out["moves"][:-1])

    same = audio.compare(tmp_path / "ref.wav", tmp_path / "ref.wav")
    assert same["moves"] == [] and same["tonal"] == [] and same["loudness_diff_lu"] == 0


def test_unreadable_audio_is_explained(tmp_path):
    with pytest.raises(ValueError, match="not found"):
        audio.load(tmp_path / "missing.wav")
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not audio at all")
    with pytest.raises(ValueError, match="cannot read bad.wav"):
        audio.load(bad)
    with pytest.raises(ValueError, match="shorter than"):
        audio.load(wav(tmp_path, np.zeros((100, 2), dtype="float32"), "tiny.wav"))


def test_other_formats_load_too(tmp_path):
    x = stereo_of(sine(-12, 2.0))
    flac = tmp_path / "x.flac"
    sf.write(str(flac), x, FS)
    data, fs = audio.load(flac)
    assert fs == FS and data.shape == x.shape
    pcm = wav(tmp_path, x, "pcm24.wav", subtype="PCM_24")
    assert audio.loudness(audio.load(pcm)[0], FS)["lufs_i"] == pytest.approx(-12.0, abs=0.15)


# ---- rendering through FL's command line


class FakeProc:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run_render(tmp_path, flp, fmt="wav", writes=None, timeout=60, proc=None, **kw):
    """Render with a fake FL: `writes(cmd, clock)` plays the part of FL writing files."""
    clock, calls = Clock(), []
    work = tmp_path / "work"

    def popen(cmd):
        calls.append(cmd)
        return proc.pop(0) if isinstance(proc, list) else proc or FakeProc()

    def sleep(s):
        clock.sleep(s)
        if writes:
            writes(calls[-1], clock)

    out = render.render(
        flp, fmt, timeout, Path("C:/FL/FL64.exe"), popen, sleep, clock.now, lambda: 1000.0,
        workdir=work, **kw,
    )  # fmt: skip
    return out, calls


def test_a_lone_project_is_rendered_where_it_is_with_flps_own_switches(tmp_path):
    folder = tmp_path / "My Song"
    folder.mkdir()
    flp = folder / "song.flp"
    flp.write_bytes(b"FLhd")

    def fl_writes(cmd, clock):
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.wav").write_bytes(b"x" * min(int(clock.t) * 1000, 3000))
        os.utime(out / "song.wav", (1001, 1001))

    out, calls = run_render(tmp_path, flp, writes=fl_writes)
    assert calls == [
        f'"{Path("C:/FL/FL64.exe")}" /R /Ewav /F"{folder.resolve()}" '
        f'/O"{tmp_path / "work" / "1000" / "audio"}"'
    ]
    assert out["audio"].endswith("song.wav") and out["copied"] is False and out["seconds"] >= 3


def test_hidden_renders_take_turns(tmp_path):
    flp = tmp_path / "s" / "song.flp"
    flp.parent.mkdir()
    flp.write_bytes(b"FLhd")
    (tmp_path / "work").mkdir()
    other, slept = open(tmp_path / "work" / "turn.lock", "ab+"), []
    assert locks.take(other, 0)

    def fl_writes(cmd, clock):
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.wav").write_bytes(b"x" * 3000)
        os.utime(out / "song.wav", (1001, 1001))

    def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            other.close()

    assert render._wait_for_turn(tmp_path / "work", sleep).close() is None and len(slept) == 3
    assert run_render(tmp_path, flp, writes=fl_writes)[0]["audio"]  # it gave its turn back
    assert run_render(tmp_path, flp, writes=fl_writes)[0]["audio"]


def test_a_file_of_a_batch_that_grows_for_ever_ends_the_render(tmp_path):
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.flp").write_bytes(b"FLhd" + name.encode())
    beside = [tmp_path / "b.flp", tmp_path / "c.flp"]

    def fl_writes(cmd, clock):
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        for n, name in enumerate("abc"):
            begins = (50, 60, 70)[n]  # the start of FL is no fault of the first file
            if clock.t >= begins and (crawls or n == 0 or clock.t < 80):
                size = int(clock.t - begins) + 1 if name == "b" and crawls else 9
                if name != "c" or not crawls:  # FL plays one after the other
                    (out / f"{name}.flac").write_bytes(b"x" * size)
                    os.utime(out / f"{name}.flac", (1001 + n, 1001 + n))

    how = {"fmt": "flac", "writes": fl_writes, "beside": beside, "per_file": 30.0}
    crawls = True
    with pytest.raises(render.TooSlow, match="b was not rendered within 30 s") as found:
        run_render(tmp_path, tmp_path / "a.flp", timeout=900, **how)
    assert found.value.name == "b"
    crawls = False
    assert len(run_render(tmp_path, tmp_path / "a.flp", timeout=900, **how)[0]["stems"]) == 2


def test_a_project_among_others_is_copied_to_a_folder_of_its_own(tmp_path):
    for name in ("a", "b", "song"):
        (tmp_path / f"{name}.flp").write_bytes(b"FLhd" + name.encode())
    (tmp_path / "Backup").mkdir()
    (tmp_path / "Backup" / "song.flp").write_bytes(b"old")  # FL skips backups, so do we

    def fl_writes(cmd, clock):
        source = Path(cmd.split('/F"')[1].split('"')[0])
        assert [f.name for f in source.glob("*.flp")] == ["song.flp"]
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.wav").write_bytes(b"y" * 100)
        os.utime(out / "song.wav", (1001, 1001))

    out, calls = run_render(tmp_path, tmp_path / "song.flp", writes=fl_writes)
    assert out["copied"] is True and "/F" in calls[0]
    assert (tmp_path / "song.flp").read_bytes() == b"FLhdsong"  # the original is untouched


def test_a_lone_backup_does_not_count_as_another_project(tmp_path):
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    (tmp_path / "Backup").mkdir()
    (tmp_path / "Backup" / "song.flp").write_bytes(b"old")

    def fl_writes(cmd, clock):
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.mp3").write_bytes(b"z" * 10)
        os.utime(out / "song.mp3", (1001, 1001))

    out, calls = run_render(tmp_path, flp, "mp3", writes=fl_writes)
    assert out["copied"] is False and "/Emp3" in calls[0]


def test_an_older_fl_without_the_output_folder_switch_writes_beside_the_project(tmp_path):
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")

    def fl_writes(cmd, clock):
        (tmp_path / "song.wav").write_bytes(b"w" * 50)
        os.utime(tmp_path / "song.wav", (1001, 1001))

    out, _ = run_render(tmp_path, flp, writes=fl_writes)
    assert out["audio"] == str(tmp_path / "song.wav")


def test_render_failures_say_what_happened(tmp_path):
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    with pytest.raises(ValueError, match="exited with code 3 and wrote no audio"):
        run_render(tmp_path, flp, proc=FakeProc(3))
    with pytest.raises(ValueError, match="no audio appeared within 5 s.*close FL first"):
        run_render(tmp_path, flp, timeout=5)
    with pytest.raises(ValueError, match="not an existing .flp"):
        render.render(tmp_path / "nope.flp", "wav", 5, Path("FL64.exe"))
    with pytest.raises(ValueError, match="format must be one of"):
        render.render(flp, "aac", 5, Path("FL64.exe"))


def test_a_crash_at_the_start_is_tried_again(tmp_path):
    """Several copies of FL that start together: one can die within a second, code 0x0EEDFADE."""
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")

    def fl_writes(cmd, clock):  # the copy that dies leaves the start of a file behind
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.wav").write_bytes(b"x" * (76 if clock.t < 2 else 3000))
        os.utime(out / "song.wav", (1001, 1001))

    crash = FakeProc(render._FL_CRASHED)
    out, calls = run_render(tmp_path, flp, writes=fl_writes, proc=[crash, FakeProc(0)])
    assert out["starts"] == 2 and len(calls) == 2 and calls[0] == calls[1]
    assert Path(out["audio"]).stat().st_size == 3000
    with pytest.raises(ValueError, match="crashed on all 3 starts"):
        run_render(tmp_path, flp, proc=crash)


def song_with_stems(tmp_path):
    """Three parts on the inserts 1 to 3, two of them with one name."""
    tone = tmp_path / "tone.wav"
    sf.write(str(tone), sine(-12, 0.1), FS)
    part = {"kind": "wav", "wav": str(tone), "events": [[0, 1, 60, 90]]}
    names = ("Kick: 808", "Bass", "bass")
    score = {"time_unit": "beats", "channels": [{**part, "name": n} for n in names]}
    base = tmp_path / "base.flp"
    base.write_bytes(template(sampler=True, version="25.2.5.5319", inserts=5))
    folder = tmp_path / "Beat [v2]"
    folder.mkdir()
    flpfile.build_from_score(base, score, folder / "song.flp")
    return folder / "song.flp"


def fl_renders_the_folder(cmd, done, size=3000):
    """What FL does with /F: the projects one after the other, each to a file of its name."""
    source, out = (Path(cmd.split(f'/{k}"')[1].split('"')[0]) for k in "FO")
    for project in sorted(source.glob("*.flp"))[:done]:
        wav = out / f"{project.stem}.wav"
        wav.write_bytes(b"x" * size)
        os.utime(wav, (1001, 1001))


def test_stems_are_copies_of_the_project_with_one_insert_each(tmp_path):
    """FL 25.2.5 does not read "Split mixer tracks" when it renders from the command line."""
    song, before = song_with_stems(tmp_path), None
    before = song.read_bytes()
    out, calls = run_render(
        tmp_path,
        song,
        writes=lambda cmd, clock: fl_renders_the_folder(cmd, int(clock.t // 20)),
        split_mixer=True,
    )
    assert out["seconds"] > 60, "each file has the time of a render of its own"
    assert Path(out["audio"]).name == "song.wav" and len(calls) == 1
    stems = [Path(p).name for p in out["stems"]]
    assert stems == ["song_Kick  808.wav", "song_Bass.wav", "song_bass 3.wav"]
    assert song.read_bytes() == before and [p.name for p in song.parent.iterdir()] == ["song.flp"]

    work = Path(calls[0].split('/F"')[1].split('"')[0])
    for n, name in enumerate(stems, 1):
        solo = flpfile.Flp.open(work / name.replace(".wav", ".flp"))
        assert solo.sounding_inserts() == [n]
        flags = [e.data[4] for e in solo.events if e.id == flpfile.INSERT_FLAGS]
        assert flags[0] == 0x08 and set(flags[1:-1]) == {0x4C}, "only the master's effects are off"
    whole = flpfile.Flp.open(work / "song.flp")
    assert whole.sounding_inserts() == [1, 2, 3]


def test_stems_that_are_missing_are_counted(tmp_path):
    song, proc = song_with_stems(tmp_path), FakeProc()

    def fl_writes(cmd, clock):
        fl_renders_the_folder(cmd, 2)
        proc.code = 0 if clock.t > 5 else None

    out, _ = run_render(tmp_path, song, writes=fl_writes, proc=proc, split_mixer=True)
    assert len(out["stems"]) == 1 and "wrote 1 of 3 stems" in " ".join(out["warnings"])
    with pytest.raises(ValueError, match="wrote 2 of 4 files in 240 s and did not finish"):
        run_render(
            tmp_path, song, writes=lambda c, _: fl_renders_the_folder(c, 2), split_mixer=True
        )


def test_stems_of_a_start_that_crashed_are_not_taken_for_the_render(tmp_path):
    def fl_writes(cmd, clock):  # the second start takes 40 s to its first file
        if clock.t < 2 or clock.t > 40:
            fl_renders_the_folder(cmd, 4, 76 if clock.t < 2 else 3000)

    procs = [FakeProc(render._FL_CRASHED), FakeProc()]
    song = song_with_stems(tmp_path)
    out, _ = run_render(tmp_path, song, writes=fl_writes, proc=procs, timeout=200, split_mixer=True)
    assert out["starts"] == 2 and out["seconds"] > 40
    assert {Path(p).stat().st_size for p in (out["audio"], *out["stems"])} == {3000}


def test_a_render_without_stems_to_make_says_why(tmp_path):
    empty = tmp_path / "empty.flp"
    project = flpfile.Flp.parse(template(version="25.2.5.5319", inserts=5, clips=0))
    project.set_song_mode()  # the notes of its pattern are in no clip
    empty.write_bytes(project.dumps())
    with pytest.raises(ValueError, match="no channel of empty.flp is on and has notes or clips"):
        run_render(tmp_path, empty, split_mixer=True)
    with pytest.raises(ValueError, match="format must be one of wav, mp3, ogg, flac"):
        run_render(tmp_path, empty, fmt="mid")


def test_a_file_is_whole_when_fl_has_exited_not_when_it_pauses(tmp_path):
    """FL writes the 76-byte head of a WAV first, and can think for a while before the rest."""
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    proc = FakeProc()

    def fl_writes(cmd, clock, whole=20, exits=True):
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.wav").write_bytes(b"x" * (76 if clock.t < whole else 3000))
        os.utime(out / "song.wav", (1001, 1001))
        proc.code = 0 if exits and clock.t >= whole + 2 else None

    out, _ = run_render(tmp_path, flp, writes=fl_writes, proc=proc)
    assert Path(out["audio"]).stat().st_size == 3000 and out["seconds"] == 22

    out, _ = run_render(  # a copy that stays open is given half a minute
        tmp_path, flp, writes=lambda cmd, clock: fl_writes(cmd, clock, 20, False), proc=proc
    )
    assert Path(out["audio"]).stat().st_size == 3000 and out["seconds"] == 50

    def nothing(cmd, clock):
        (Path(cmd.split('/O"')[1].rstrip('"')) / "song.wav").write_bytes(b"")
        os.utime(Path(cmd.split('/O"')[1].rstrip('"')) / "song.wav", (1001, 1001))

    with pytest.raises(ValueError, match="left an empty file"):
        run_render(tmp_path, flp, writes=nothing, proc=FakeProc(0))


def four_bars(tmp_path, sample="tone.wav", **score):
    """A project of 8 seconds: a note on every beat at 120 BPM."""
    tone = tmp_path / "tone.wav"
    sf.write(str(tone), sine(-12, 0.1), FS)
    base = tmp_path / "base.flp"
    base.write_bytes(template(sampler=True, version="25.2.5.5319", inserts=5))
    events = [[beat, 1, 60, 90] for beat in range(16)]
    part = {"kind": "wav", "wav": str(tmp_path / sample), "name": "Tone", "events": events}
    folder = tmp_path / "song"
    folder.mkdir(exist_ok=True)
    flpfile.build_from_score(
        base, {"time_unit": "beats", "channels": [part], **score}, folder / "song.flp"
    )
    return folder / "song.flp"


def fl_writes_a_wav(cmd, seconds, finished=True, amp_db=-12):
    """The render as FL leaves it. Its WAV says that it holds nothing until the last moment."""
    source, out = (Path(cmd.split(f'/{k}"')[1].split('"')[0]) for k in "FO")
    for project in source.glob("*.flp"):
        wav = out / f"{project.stem}.wav"
        sf.write(str(wav), sine(amp_db, seconds), FS)
        if not finished:
            raw = bytearray(wav.read_bytes())
            raw[4:8] = (68).to_bytes(4, "little")
            wav.write_bytes(raw)
        os.utime(wav, (1001 + seconds, 1001 + seconds))


def test_a_pause_of_fl_does_not_end_a_render_that_is_not_done(tmp_path):
    """On a busy computer FL wrote nothing for more than 30 s; the render was cut there and
    reported as done."""
    proc = FakeProc()

    def fl_writes(cmd, clock):
        fl_writes_a_wav(cmd, 3 if clock.t < 300 else 9, finished=clock.t >= 300)
        proc.code = 0 if clock.t > 302 else None

    out, calls = run_render(tmp_path, four_bars(tmp_path), writes=fl_writes, proc=proc, timeout=900)
    assert out["length_s"] == 9 and "warnings" not in out and len(calls) == 1


def test_a_render_that_grows_has_all_the_time_it_needs(tmp_path):
    proc = FakeProc()

    def fl_writes(cmd, clock):
        fl_writes_a_wav(cmd, 1 + clock.t // 20, finished=clock.t >= 200)
        proc.code = 0 if clock.t > 200 else None

    out, _ = run_render(tmp_path, four_bars(tmp_path), writes=fl_writes, proc=proc, timeout=60)
    assert out["seconds"] > 180
    with pytest.raises(ValueError, match="wrote 1 of 1 files in 61 s and did not finish"):
        run_render(tmp_path, four_bars(tmp_path), writes=lambda c, _: fl_writes_a_wav(c, 3, False))


def test_a_render_that_ends_before_its_song_is_made_again(tmp_path):
    """FL can leave in the middle with exit code 0. The second start was whole."""
    song, starts = four_bars(tmp_path), []

    def render_with(*tries):
        starts.clear()

        def fl_writes(cmd, clock):
            starts.append(clock.t)
            fl_writes_a_wav(cmd, *tries[0 if clock.t < 3 else 1])

        return run_render(tmp_path, song, writes=fl_writes, proc=FakeProc(0))

    out, calls = render_with((3, False), (9, True))
    assert out["starts"] == 2 == len(calls) and out["length_s"] == 9 and "warnings" not in out
    out, _ = render_with((3, True), (9, True))
    assert out["starts"] == 2 and out["length_s"] == 9
    out, _ = render_with((3, True), (4, True))
    assert "song.wav is 4 s long, the song 8 s, in two tries" in out["warnings"][0]
    with pytest.raises(ValueError, match="ended twice before its render was done .exit code 0"):
        render_with((3, False), (4, False))


def test_a_render_names_the_files_it_did_not_find(tmp_path):
    song = four_bars(tmp_path)
    (tmp_path / "tone.wav").unlink()
    out, _ = run_render(
        tmp_path, song, writes=lambda cmd, _: fl_writes_a_wav(cmd, 9), proc=FakeProc(0)
    )
    assert out["warnings"] == [f"not on this computer, so not heard: {tmp_path / 'tone.wav'}"]


def test_a_stem_that_is_silent_is_named(tmp_path):
    def fl_writes(cmd, clock):
        fl_writes_a_wav(cmd, 9, amp_db=-90)

    out, _ = run_render(
        tmp_path, four_bars(tmp_path), writes=fl_writes, proc=FakeProc(0), split_mixer=True
    )
    assert "the stem song_Tone.wav is silent, though its channels" in out["warnings"][1]


def test_fl_says_how_far_a_render_is(tmp_path, monkeypatch):
    told = []
    monkeypatch.setattr(render.jobs, "say", lambda text, share=None: told.append((text, share)))

    def looks(t):
        title = "FL Studio 2025" if t < 3 else f"Rendering: {int(t)}/400"
        return [(1, "TFruityLoopsMainForm", title, True)]

    desktop_render(tmp_path, monkeypatch, looks, writes_at=4)[0]()
    assert told[0] == ("FL Studio loads the project", None)
    assert ("FL Studio renders bar 100 of 400", 0.25) not in told
    assert told[9] == ("FL Studio renders bar 10 of 400", 0.025)
    told.clear()
    render._tell((100, 400), 2, 4)
    assert told == [("FL Studio renders bar 100 of 400, file 2 of 4", 0.3125)]


def test_the_priority_and_the_time_of_a_render_can_be_set(tmp_path, monkeypatch):
    assert render._priority() == render._BELOW_NORMAL_PRIORITY_CLASS
    monkeypatch.setenv("FL_MCP_RENDER_PRIORITY", "Normal")
    assert render._priority() == 0x20
    monkeypatch.setenv("FL_MCP_RENDER_PRIORITY", "fast")
    with pytest.raises(ValueError, match="must be one of idle, below, normal"):
        render._priority()
    monkeypatch.setenv("FL_MCP_RENDER_TIMEOUT", "7")
    with pytest.raises(ValueError, match="no audio appeared within 7 s"):
        run_render(tmp_path, four_bars(tmp_path), timeout=None)
    monkeypatch.setenv("FL_MCP_RENDER_TIMEOUT", "soon")
    with pytest.raises(ValueError, match="FL_MCP_RENDER_TIMEOUT must be a number of seconds"):
        run_render(tmp_path, four_bars(tmp_path), timeout=None)


def test_a_folder_with_a_thousand_others_is_not_walked_to_its_end(tmp_path, monkeypatch):
    """A project in a home folder: the look for others in it took minutes."""
    song, seen = tmp_path / "song.flp", []
    song.write_bytes(b"FLhd")
    assert render._alone(song)

    def walk(top):
        for n in range(100_000):
            seen.append(n)
            yield str(top) if n == 0 else f"{top}/{n}", [f"d{k}" for k in range(50)], []

    monkeypatch.setattr(render.os, "walk", walk)
    assert not render._alone(song) and len(seen) < 30


def test_without_fl_the_reason_is_given(tmp_path, monkeypatch):
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "nowhere"))
    with pytest.raises(ValueError, match="cannot render from the command line"):
        render.render(flp)


def test_the_installed_fl_is_found_by_its_executable(tmp_path, monkeypatch):
    (tmp_path / "FL64.exe").write_bytes(b"")
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path))
    assert render.find_fl() == tmp_path / "FL64.exe"


def test_the_current_project_is_the_flp_saved_a_moment_ago(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_PROJECTS", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    old, new = tmp_path / "old.flp", tmp_path / "sub" / "new.flp"
    new.parent.mkdir()
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    now = time.time()
    os.utime(old, (now - 3600, now - 3600))
    os.utime(new, (now - 5, now - 5))
    assert render.newest_project(now=now) == new
    os.utime(new, (now - 600, now - 600))
    assert render.newest_project(now=now) is None


def test_always_copy_isolates_a_lone_project_for_parallel_render(tmp_path):
    folder = tmp_path / "Solo"
    folder.mkdir()
    flp = folder / "song.flp"
    flp.write_bytes(b"FLhd-orig")

    def fl_writes(cmd, clock):
        source = Path(cmd.split('/F"')[1].split('"')[0])
        assert source != folder.resolve()
        assert (source / "song.flp").read_bytes() == b"FLhd-orig"
        out = Path(cmd.split('/O"')[1].rstrip('"'))
        (out / "song.wav").write_bytes(b"z" * 100)
        os.utime(out / "song.wav", (1001, 1001))

    out, calls = run_render(tmp_path, flp, writes=fl_writes, always_copy=True)
    assert out["copied"] is True and "/F" in calls[0]
    assert flp.read_bytes() == b"FLhd-orig"


def test_hidden_popen_creates_isolated_desktop_and_cleans_handles(monkeypatch):
    import ctypes
    import subprocess
    import sys

    created = {}
    closed_handles = []
    closed_desktops = []

    class User32:
        def CreateDesktopW(self, name, dev, devmode, flags, access, sa):  # noqa: N802
            created["desktop"] = name
            return 9001

        def CloseDesktop(self, hdesk):  # noqa: N802
            closed_desktops.append(hdesk)
            return 1

    class Kernel32:
        def CreateProcessW(  # noqa: N802
            self, app, cmd, pa, ta, inherit, flags, env, cwd, si_ptr, pi_ptr
        ):
            si = ctypes.cast(si_ptr, ctypes.POINTER(render._STARTUPINFOW)).contents
            pi = ctypes.cast(pi_ptr, ctypes.POINTER(render._PROCESS_INFORMATION)).contents
            created["flags"] = flags
            created["dwFlags"] = si.dwFlags
            created["show"] = si.wShowWindow
            created["lpDesktop"] = si.lpDesktop
            pi.hProcess = 7001
            pi.hThread = 7002
            return 1

        def WaitForSingleObject(self, handle, ms):  # noqa: N802
            return 0

        def GetExitCodeProcess(self, handle, code_ptr):  # noqa: N802
            code_ptr._obj.value = 0
            return 1

        def CloseHandle(self, handle):  # noqa: N802
            closed_handles.append(handle)
            return 1

    class FakeWindll:
        user32 = User32()
        kernel32 = Kernel32()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", FakeWindll(), raising=False)
    proc = render.hidden_popen('"C:/FL/FL64.exe" /R', isolated_desktop=True)
    assert isinstance(proc, render._DesktopProcess)
    assert created["desktop"].startswith("FLMCP_Render_")
    assert created["lpDesktop"] == created["desktop"]
    assert created["show"] == render._SW_HIDE
    assert created["dwFlags"] == render._STARTF_USESHOWWINDOW
    assert proc.poll() == 0
    assert 7002 in closed_handles and 7001 in closed_handles
    assert closed_desktops == [9001]

    # Fallback when CreateDesktopW fails returns hidden subprocess.Popen args cleanly
    monkeypatch.setattr(FakeWindll.user32, "CreateDesktopW", lambda *a: 0)
    popen_args = {}

    def fake_popen(cmd, **kw):
        popen_args["cmd"] = cmd
        popen_args.update(kw)
        return "subproc"

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subprocess, "STARTUPINFO", lambda: type("SI", (), {})(), raising=False)
    assert render.hidden_popen("cmd", isolated_desktop=True) == "subproc"
    assert popen_args["creationflags"] == (
        render._CREATE_NO_WINDOW | render._BELOW_NORMAL_PRIORITY_CLASS
    )
    assert popen_args["startupinfo"].wShowWindow == render._SW_HIDE


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_an_unseen_program_ends_with_the_one_that_started_it():
    """FL stayed for hours, without a window, after the server that rendered was ended."""
    import ctypes

    code = (
        "import subprocess, sys, time; from fl_mcp import render; "
        "cmd = subprocess.list2cmdline([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "p = render.hidden_popen(cmd); "
        "import ctypes; print(ctypes.windll.kernel32.GetProcessId(p.hproc), p.job, flush=True); "
        "time.sleep(60)"
    )
    owner = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        pid, job = map(int, owner.stdout.readline().split())
        if not job:
            pytest.skip("this Windows allows no job")
        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(k32.OpenProcess(0x00100000, False, pid))  # SYNCHRONIZE
        assert handle.value and k32.WaitForSingleObject(handle, 200) != 0, "it runs"
        owner.kill()
        assert k32.WaitForSingleObject(handle, 15000) == 0, "it ended with its owner"
        k32.CloseHandle(handle)
    finally:
        owner.kill()
        owner.communicate()


def desktop_render(tmp_path, monkeypatch, looks, writes_at=None, timeout=60):
    """Render on a fake private desktop; `looks` gives the windows FL shows at each second."""
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    clock, sent, made = Clock(), [], []
    proc = render._DesktopProcess(1, 2, 3, "FLMCP_Render_test")
    monkeypatch.setattr(proc, "poll", lambda: None)
    monkeypatch.setattr(proc, "terminate", lambda: sent.append("terminated"))
    monkeypatch.setattr(proc, "close", lambda **kw: None)
    monkeypatch.setattr(proc, "windows", lambda: looks(clock.t))

    class User32:
        def PostMessageW(self, hwnd, message, w, p):  # noqa: N802
            sent.append((hwnd.value, message))

    kernel32 = type("Kernel32", (), {"GetProcessTimes": lambda self, *a: 0})()
    fake = type("Windll", (), {"user32": User32(), "kernel32": kernel32})()
    monkeypatch.setattr(render.ctypes, "windll", fake, raising=False)

    def sleep(s):
        clock.sleep(s)
        if writes_at is not None and clock.t >= writes_at:
            out = made[0] / "song.wav"
            out.write_bytes(b"x" * 100)
            os.utime(out, (1001, 1001))

    def popen(cmd):
        made.append(Path(cmd.split('/O"')[1].rstrip('"')))
        return proc

    args = (flp, "wav", timeout, Path("C:/FL/FL64.exe"), popen, sleep, clock.now, lambda: 1000.0)
    return lambda: render.render(*args, workdir=tmp_path / "work"), sent


MAIN_OPEN = (10, "TFruityLoopsMainForm", "FL Studio 2025", True)
MAIN_BLOCKED = (10, "TFruityLoopsMainForm", "FL Studio 2025", False)


def test_a_dialog_nobody_can_see_is_closed_and_reported(tmp_path, monkeypatch):
    def looks(t):
        if t < 3:
            return [(20, "TMsgForm", "Invalid project data folder", True), MAIN_BLOCKED]
        if t < 5:
            return [(21, "TMsgForm", "Warning", True), MAIN_BLOCKED]
        return [(30, "#32770", "A plugin's own window", True), MAIN_OPEN]

    run, sent = desktop_render(tmp_path, monkeypatch, looks, writes_at=6)
    out = run()
    assert out["dialogs"] == ["Invalid project data folder", "Warning"]
    assert sent.pop() == "terminated"  # this copy never exits by itself
    assert {hwnd for hwnd, _ in sent} == {20, 21}  # the plugin's window was left alone
    assert {message for _, message in sent} == {0x0010}


def test_the_list_of_missing_files_is_closed_and_the_progress_window_is_not(tmp_path, monkeypatch):
    """Seen in FL 25.2.5: a missing sample held an unseen render until its time was up."""

    def looks(t):
        if t < 3:
            return [(20, "TMissingPluginsForm", render._MISSING, True), MAIN_BLOCKED]
        return [(21, "TWAVRenderForm", "Rendering to song.wav", True), MAIN_BLOCKED]

    run, sent = desktop_render(tmp_path, monkeypatch, looks, writes_at=6)
    out = run()
    assert out["dialogs"] == [render._MISSING]
    assert "action=audit names the samples" in " ".join(out["warnings"])
    assert {hwnd for hwnd, _ in sent[:-1]} == {20}


def test_one_window_that_opens_for_each_project_is_no_stuck_dialog(tmp_path, monkeypatch):
    def looks(t):  # FL uses the same window again for the next project of the folder
        shown = t <= 40 and t % 2
        return [(20, "TMissingPluginsForm", render._MISSING, True), MAIN_BLOCKED] if shown else []

    run, _ = desktop_render(tmp_path, monkeypatch, looks, writes_at=42, timeout=120)
    assert run()["dialogs"] == [render._MISSING] * 20


def test_a_dialog_that_stays_ends_the_wait_with_its_name(tmp_path, monkeypatch):
    stuck = [(20, "TMsgForm", "Trial version", True), MAIN_BLOCKED]
    run, sent = desktop_render(tmp_path, monkeypatch, lambda t: stuck, timeout=900)
    with pytest.raises(ValueError, match="does not close: 'Trial version'"):
        run()
    assert sent[-1] == "terminated" and len(sent) == render._DIALOG_TRIES + 1


def test_many_different_dialogs_with_one_title_are_not_a_stuck_one(tmp_path, monkeypatch):
    def looks(t):
        return [(100 + int(t), "TMsgForm", "Warning", True), MAIN_BLOCKED] if t <= 20 else []

    run, _ = desktop_render(tmp_path, monkeypatch, looks, writes_at=22)
    assert run()["dialogs"] == ["Warning"] * 20


def test_a_timeout_says_which_dialogs_were_seen(tmp_path, monkeypatch):
    run, _ = desktop_render(
        tmp_path,
        monkeypatch,
        lambda t: [(20, "TMsgForm", "Warning", True)] if t < 3 else [MAIN_OPEN],
        timeout=10,
    )
    with pytest.raises(ValueError, match="within 10 s. FL Studio showed: Warning."):
        run()


def test_a_render_is_checked_for_silence_gaps_clipping_and_mono(tmp_path):
    def look(x, name):
        out = render._examine(wav(tmp_path, x, name))
        return out, " ".join(out.get("warnings", []))

    lead = np.zeros(FS // 2, dtype="float32")
    good, said = look(stereo_of(np.concatenate([lead, sine(-12, 2.0)])), "good.wav")
    assert said == "" and good["start_offset_s"] == pytest.approx(0.5, abs=0.01)
    assert good["peak_db"] == pytest.approx(-12, abs=0.1)

    silent, said = look(np.zeros((FS, 2), "float32"), "silent.wav")
    assert "the render is silent" in said and silent["start_offset_s"] == 1.0

    tone = sine(-12, 1.0)
    hole = np.concatenate([tone, np.zeros(FS * 44, "float32"), tone])
    assert "silent inside the song at 1-45 s" in look(stereo_of(hole), "hole.wav")[1]
    for silence, heard in ((5, "silent inside the song at 1-6 s"), (3, "")):
        cut = np.concatenate([tone, np.zeros(FS * silence, "float32"), tone])
        assert look(stereo_of(cut), "cut.wav")[1] == heard

    assert "cancel in mono (correlation -1.00)" in look(np.stack([tone, -tone], 1), "anti.wav")[1]
    assert "clips" in look(stereo_of(np.clip(tone * 8, -1, 1)), "hot.wav")[1]
    assert look(np.stack([tone, tone * 0], 1), "left.wav")[1] == ""  # one side only is no fault

    (tmp_path / "broken.wav").write_bytes(b"xxxx")
    assert render._examine(tmp_path / "broken.wav") == {}


def test_transcribe_masking_active_rms(tmp_path):
    # 1. Active-region RMS ignores leading/trailing silence
    sil = np.zeros(FS * 2, dtype="float32")
    body = sine(-12, 2.0)
    padded = stereo_of(np.concatenate([sil, body, sil]))
    pk = audio.peaks(padded)
    assert pk["active_rms_db"] > pk["rms_db"] + 3.0

    # 2. Transcribe BPM + C major melody (C5-E5-G5-C5 on quarter-note 120 BPM pulses)
    n_beat = int(FS * 0.5)
    t_b = np.arange(n_beat) / FS
    env = np.minimum(1.0, t_b / 0.01) * np.exp(-t_b * 3.5)
    hz_seq = [523.25, 659.25, 783.99, 523.25, 659.25, 783.99, 523.25, 659.25]
    mel = np.concatenate(
        [(0.5 * env * np.sin(2 * np.pi * f * t_b)).astype("float32") for f in hz_seq]
    )
    mel_wav = wav(tmp_path, stereo_of(mel), "melody.wav")
    tr = audio.transcribe(mel_wav)
    assert tr["bpm"] == pytest.approx(120.0, abs=4.0)
    assert tr["key"] == "C major"
    assert tr["notes_count"] >= 4
    pitches = {n[0] for n in tr["notes"]}
    assert {72, 76, 79} & pitches

    # 4. Vocal vs backing masking detection
    t = np.arange(FS * 3) / FS
    bed = (0.4 * np.sin(2 * np.pi * 350 * t) + 0.3 * np.sin(2 * np.pi * 1800 * t)).astype("float32")
    vox = (0.08 * np.sin(2 * np.pi * 350 * t) + 0.08 * np.sin(2 * np.pi * 1800 * t)).astype(
        "float32"
    )
    m = audio.masking(
        wav(tmp_path, stereo_of(vox), "vox.wav"), wav(tmp_path, stereo_of(bed), "bed.wav")
    )
    assert m["masking_index"] > 20.0
    assert any(mv["gain_db"] < 0 for mv in m["eq_moves"])


def test_render_waits_for_a_file_fl_still_holds(tmp_path, monkeypatch):
    import builtins

    from fl_mcp import render

    wav = tmp_path / "mix.wav"
    wav.write_bytes(b"RIFF" + bytes(64))
    real, calls, naps = builtins.open, [], []

    def held(path, *a, **kw):
        if str(path) == str(wav):
            calls.append(1)
            if len(calls) <= 3:
                raise PermissionError(13, "sharing violation")
        return real(path, *a, **kw)

    monkeypatch.setattr(builtins, "open", held)
    assert render._wait_readable(wav, naps.append) is True
    assert len(calls) == 4 and naps == [0.5, 0.5, 0.5]
    calls.clear()
    assert render._wait_readable(wav, naps.append, tries=2) is False


def _two_channels(seconds=3.3, seed=7):
    from scipy import signal

    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * 44100)) / 44100
    left = np.sin(2 * np.pi * 220 * t) + 0.1 * rng.normal(size=len(t))
    right = 0.8 * np.sin(2 * np.pi * 220 * t + 0.3) + 0.05 * rng.normal(size=len(t))
    return np.stack([left, right], 1).astype("float32"), signal


def test_the_block_welch_is_scipys_welch():
    x, signal = _two_channels()
    freqs, power = audio._psd(x, 44100, 8192)
    ref_f, ref_p = signal.welch(x.mean(axis=1, dtype="float64"), 44100, nperseg=8192)
    assert np.allclose(freqs, ref_f) and np.allclose(power, ref_p, rtol=1e-5, atol=0)
    _, short = audio._psd(x[:3000], 44100, 4096)
    _, short_ref = signal.welch(x[:3000].mean(axis=1, dtype="float64"), 44100, nperseg=3000)
    assert np.allclose(short, short_ref, rtol=1e-5, atol=0)


def test_the_block_stereo_is_the_whole_file_formula():
    x, signal = _two_channels()
    left, right = x[:, 0].astype("float64"), x[:, 1].astype("float64")
    mid, side = (left + right) / 2, (left - right) / 2
    sos = signal.butter(4, 120, "lowpass", fs=44100, output="sos")
    low_mid, low_side = signal.sosfilt(sos, mid), signal.sosfilt(sos, side)
    db = lambda a, b: 10 * math.log10(a / b)  # noqa: E731
    got = audio.stereo(x, 44100)
    assert got["side_db"] == pytest.approx(db((side**2).sum(), (mid**2).sum()), abs=0.05)
    assert got["low_side_db"] == pytest.approx(
        db((low_side**2).sum(), (low_mid**2).sum()), abs=0.05
    )
    loss = db((mid**2).mean(), ((left**2).mean() + (right**2).mean()) / 2)
    assert got["mono_loss_db"] == pytest.approx(loss, abs=0.05)
    assert got["corr"] == pytest.approx(np.corrcoef(left, right)[0, 1], abs=0.01)


def test_a_master_is_the_one_named_master_of_its_set(tmp_path):
    names = ["Song_Master", "Song_Sub_Master", "Song_Drum Master", "Song_Kick"]
    files = [tmp_path / f"{name}.wav" for name in names]
    assert [f.stem for f in files if audio.is_master(f, files)] == ["Song_Master"]
    assert audio.is_master(tmp_path / "master.wav")
    assert not audio.is_master(tmp_path / "Sub_Master.wav")
