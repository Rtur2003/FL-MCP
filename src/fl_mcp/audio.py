"""Loudness, peaks, stereo and spectrum of a rendered mix (ITU-R BS.1770-4 / EBU R128).

Needs numpy, scipy and soundfile: install the `audio` extra. Everything here is a pure function
of an audio file, so it is the same measurement whatever the DAW or the model."""

import math
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fl_mcp import samplefile

BANDS = (
    ("sub", 20, 60),
    ("bass", 60, 250),
    ("low_mid", 250, 500),
    ("mid", 500, 2000),
    ("high_mid", 2000, 6000),
    ("high", 6000, 12000),
    ("air", 12000, 20000),
)
FLOOR_DB = -120.0
STREAMING_LUFS = -14.0  # what the big streaming services turn a track to
BLOCK = 1 << 18  # frames at a time in the passes over a whole file


def _libs() -> tuple[Any, Any, Any]:
    try:
        import numpy
        import soundfile
        from scipy import signal
    except ImportError:
        from fl_mcp import clients

        raise ValueError(
            "audio analysis needs numpy, scipy and soundfile: install fl-mcp with the audio "
            f"extra ({clients.install_command('audio')})"
        ) from None
    return numpy, signal, soundfile


def available() -> bool:
    try:
        _libs()
    except ValueError:
        return False
    return True


def capabilities() -> dict[str, Any]:
    """Return available audio/AI/DSP engines and downloaded ONNX models."""
    import importlib.util

    from fl_mcp import paths

    mdir = paths.models_dir()
    return {
        "dsp": available(),
        "onnxruntime": importlib.util.find_spec("onnxruntime") is not None,
        "soxr": importlib.util.find_spec("soxr") is not None,
        "pedalboard": importlib.util.find_spec("pedalboard") is not None,
        "pyloudnorm": importlib.util.find_spec("pyloudnorm") is not None,
        "pretty_midi": importlib.util.find_spec("pretty_midi") is not None,
        "basic_pitch_onnx": (mdir / "basic_pitch.onnx").is_file(),
        "silero_vad_onnx": (mdir / "silero_vad.onnx").is_file(),
    }


def _resample_1d(np: Any, signal: Any, mono: Any, src_fs: int, dst_fs: int) -> Any:
    """Resample 1-D mono audio using libsoxr SIMD when installed, falling back to scipy."""
    if src_fs == dst_fs or len(mono) < 16:
        return mono
    try:
        import soxr

        return soxr.resample(mono.astype("float32"), src_fs, dst_fs).astype("float64")
    except Exception:
        new_n = max(16, int(round(len(mono) * dst_fs / src_fs)))
        return signal.resample(mono, new_n)


def load(path: str | Path) -> tuple[Any, int]:
    """Samples as float32 of shape (frames, channels) and the sample rate."""
    np, _, _ = _libs()
    p = Path(path).expanduser()
    if not p.is_file():
        raise ValueError(f"audio file not found: {p}")
    try:
        data, sr = samplefile.load(p)
    except Exception as exc:
        raise ValueError(f"cannot read {p.name} as audio ({exc})") from None
    if data.shape[0] < sr // 10:
        raise ValueError("the file is shorter than a tenth of a second")
    bad = np.flatnonzero(~np.isfinite(data).all(axis=1))
    if len(bad):
        raise ValueError(
            f"{len(bad)} samples of {p.name} are not numbers (NaN or infinite), the first at "
            f"{bad[0] / sr:.2f} s: a plugin sent broken audio there. Mute inserts one after the "
            "other to find it, then render again"
        )
    return data, int(sr)


def _db(x: float) -> float:
    return round(20 * math.log10(max(x, 1e-6)), 2)


def _lufs(energy: float) -> float:
    return FLOOR_DB if energy <= 0 else max(FLOOR_DB, -0.691 + 10 * math.log10(energy))


def k_filters(fs: int) -> list[tuple[list[float], list[float]]]:
    """The two BS.1770 pre-filters (head-related shelf, then the revised low-cut) at any rate."""
    f0, gain, q = 1681.9744509555319, 3.999843853973347, 0.7071752369554196
    k = math.tan(math.pi * f0 / fs)
    vh = 10 ** (gain / 20)
    vb = vh**0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = (
        [(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0],
        [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0],
    )
    f0, q = 38.13547087613982, 0.5003270373253953
    k = math.tan(math.pi * f0 / fs)
    a0 = 1 + k / q + k * k
    low_cut = ([1.0, -2.0, 1.0], [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0])
    return [shelf, low_cut]


def _channel_weights(channels: int) -> list[float]:
    """BS.1770: channels at 60 to 120 degrees count 1.5 dB more, the LFE channel not at all."""
    if channels == 5:
        return [1.0, 1.0, 1.0, 1.41, 1.41]
    if channels == 6:
        return [1.0, 1.0, 1.0, 0.0, 1.41, 1.41]
    if channels == 8:  # the pair in the back comes before the one at the sides
        return [1.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.41, 1.41]
    return [1.0] * channels


def loudness(x: Any, fs: int) -> dict[str, float | None]:
    """Integrated, short-term and momentary loudness (LUFS) and loudness range (LU)."""
    np, signal, _ = _libs()
    spans = [(int(round(s * fs)), int(round(hop * fs))) for s, hop in ((0.4, 0.1), (3.0, 1.0))]
    starts = [np.arange(0, len(x) - size + 1, hop) for size, hop in spans]
    momentary, short = (np.zeros(len(at)) for at in starts)
    for c, weight in enumerate(_channel_weights(x.shape[1])):  # a long file fits one at a time
        v = x[:, c].astype("float64")
        for b, a in k_filters(fs):
            v = signal.lfilter(b, a, v)
        np.square(v, out=v)
        total = np.concatenate([[0.0], np.cumsum(v)])
        for energy, at, (size, _) in zip((momentary, short), starts, spans, strict=True):
            energy += weight * (total[at + size] - total[at]) / size
    out: dict[str, float | None] = {
        "lufs_i": None,
        "lufs_s_max": None,
        "lufs_m_max": None,
        "lra": None,
    }
    if len(momentary):
        block = np.array([_lufs(e) for e in momentary])
        out["lufs_m_max"] = round(float(block.max()), 1)
        above = block > -70.0
        if above.any():
            gate = _lufs(float(momentary[above].mean())) - 10.0
            kept = momentary[block > max(-70.0, gate)]
            out["lufs_i"] = round(_lufs(float(kept.mean())), 1) if len(kept) else None
    if len(short):
        st = np.array([_lufs(e) for e in short])
        out["lufs_s_max"] = round(float(st.max()), 1)
        above = st > -70.0
        if above.sum() >= 2:
            rel = _lufs(float(short[above].mean())) - 20.0
            kept = st[st > max(-70.0, rel)]
            if len(kept) >= 2:
                out["lra"] = round(float(np.percentile(kept, 95) - np.percentile(kept, 10)), 1)
    return out


def crest(x: Any, fs: int) -> float | None:
    """The peak over the loudness of the loudest 0.4 s, dB; None for silence and shorter sounds.
    One channel counts as FL plays it, on both sides."""
    if x.shape[1] == 1:
        x = x.repeat(2, axis=1)
    loud, peak = loudness(x, fs)["lufs_m_max"], peaks(x)["peak_db"]
    return None if loud is None or loud < -70 or peak is None else peak - loud


def true_peak(x: Any) -> float:
    """Highest level between the samples (4x oversampled), in dBTP."""
    np, signal, _ = _libs()
    best, size, around = 0.0, 1 << 20, 64
    for at in range(0, len(x), size):  # in pieces: ten minutes at once take gigabytes
        lead = min(at, around)
        piece = x[at - lead : at + size + around].astype("float64")
        dense = np.abs(signal.resample_poly(piece, 4, 1, axis=0))
        best = max(best, float(dense[4 * lead : 4 * (lead + size)].max()))
    return _db(best)


def stereo(x: Any, fs: int) -> dict[str, float] | None:
    """Correlation, width and mono loss of the first two channels. Read a block at a time, so a
    long file is not copied to float64 whole; the sums are those of the whole file."""
    np, signal, _ = _libs()
    if x.shape[1] < 2:
        return None
    sos = signal.butter(4, 120, "lowpass", fs=fs, output="sos")
    sums = dict.fromkeys(("l", "r", "ll", "rr", "lr", "mid", "side", "lm", "ls"), 0.0)
    zi_mid = zi_side = np.zeros((len(sos), 2))
    for at in range(0, len(x), BLOCK):
        part = x[at : at + BLOCK, :2].astype("float64")
        left, right = part[:, 0], part[:, 1]
        mid, side = (left + right) / 2, (left - right) / 2
        low_mid, zi_mid = signal.sosfilt(sos, mid, zi=zi_mid)
        low_side, zi_side = signal.sosfilt(sos, side, zi=zi_side)
        for key, value in (
            ("l", left), ("r", right), ("ll", left * left), ("rr", right * right),
            ("lr", left * right), ("mid", mid * mid), ("side", side * side),
            ("lm", low_mid * low_mid), ("ls", low_side * low_side),
        ):  # fmt: skip
            sums[key] += float(value.sum())
    n = len(x)
    e_mid, e_side = sums["mid"], sums["side"]
    lm, ls = sums["lm"], sums["ls"]
    mean_l, mean_r = sums["l"] / n, sums["r"] / n
    var_l, var_r = sums["ll"] / n - mean_l**2, sums["rr"] / n - mean_r**2
    std = math.sqrt(max(var_l, 0.0)) * math.sqrt(max(var_r, 0.0))
    cov = sums["lr"] / n - mean_l * mean_r
    corr = cov / std if std > 1e-12 else 1.0
    mono_loss = 10 * math.log10(
        max(e_mid / n, 1e-12) / max((sums["ll"] / n + sums["rr"] / n) / 2, 1e-12)
    )
    return {
        "corr": round(corr, 2),
        "side_db": round(10 * math.log10(max(e_side, 1e-12) / max(e_mid, 1e-12)), 1),
        "low_side_db": round(10 * math.log10(max(ls, 1e-12) / max(lm, 1e-12)), 1),
        "mono_loss_db": round(mono_loss, 1),
    }


def hisses(x: Any, fs: int) -> bool:
    """Whether more than a quarter of a sound is over 12 kHz, where nobody hears a tune. It takes
    the place of louder things, and its true peaks go 2 dB over what a limiter holds."""
    return spectrum(x, fs)["air"] > -6


def _psd(x: Any, fs: int, nperseg: int) -> tuple[Any, Any]:
    """The Welch power spectrum of the mono mix of `x`, the same numbers as scipy.signal.welch
    with its defaults (Hann window, half-overlapping segments, constant detrend, one-sided
    density). The segments are summed a block at a time, so a long file is not copied whole."""
    np, signal, _ = _libs()
    size = min(nperseg, len(x))
    step = size - size // 2
    window = signal.get_window("hann", size)
    frames = np.lib.stride_tricks.sliding_window_view(x, size, axis=0)[::step]  # no copy
    total = np.zeros(size // 2 + 1)
    for first in range(0, len(frames), 512):
        seg = frames[first : first + 512].mean(axis=1, dtype="float64")
        seg -= seg.mean(axis=1, keepdims=True)
        spec = np.fft.rfft(seg * window, axis=1)
        total += (spec.real**2 + spec.imag**2).sum(axis=0)
    scale = 1.0 / (fs * float((window**2).sum()))
    power = total * (scale / len(frames))
    if size % 2:
        power[1:] *= 2
    else:
        power[1:-1] *= 2
    return np.fft.rfftfreq(size, 1 / fs), power


def spectrum(x: Any, fs: int, top: float = 20000.0) -> dict[str, float]:
    """Share of the energy in each band, in dB relative to the total from 20 Hz to `top`."""
    freqs, power = _psd(x, fs, 8192)
    total = float(power[(freqs >= 20) & (freqs <= top)].sum()) or 1e-20
    out = {}
    for name, lo, hi in BANDS:
        share = float(power[(freqs >= lo) & (freqs < min(hi, top))].sum()) / total
        out[name] = round(10 * math.log10(max(share, 1e-9)), 1)
    return out


def _mean_square(np: Any, x: Any) -> float:
    """The mean of the squares, summed in float64 a block at a time: a long file is not copied."""
    block = 1 << 18
    total = sum(
        float(np.square(x[at : at + block], dtype="float64").sum())
        for at in range(0, len(x), block)
    )
    return total / max(1, x.size)


def peaks(x: Any) -> dict[str, Any]:
    np, _, _ = _libs()
    magnitude = np.abs(x)
    peak = float(magnitude.max())
    rms = float(np.sqrt(_mean_square(np, x)))
    hot = magnitude >= 0.999
    flat = int((hot[:-2] & hot[1:-1] & hot[2:]).any(axis=1).sum())
    quiet = magnitude.max(axis=1) < 1e-4
    lead = int(np.argmin(quiet)) if not quiet.all() else len(x)
    trail = int(np.argmin(quiet[::-1])) if not quiet.all() else len(x)
    body = x[lead : len(x) - trail] if lead + trail < len(x) else x
    active_rms = float(np.sqrt(_mean_square(np, body))) if len(body) else 0.0
    return {
        "peak_db": _db(peak),
        "rms_db": _db(rms),
        "crest_db": round(_db(peak) - _db(rms), 1),
        "active_rms_db": _db(active_rms),
        "active_crest_db": round(_db(peak) - _db(active_rms), 1),
        "dc": round(float(np.abs(body.mean(axis=0)).max()), 5),
        "clipped": flat,
        "lead": lead,
        "trail": trail,
    }


def report(
    path: str | Path,
    target_lufs: float | None = None,
    ceiling_db: float = -1.0,
    *,
    loops: bool = False,
) -> dict[str, Any]:
    """Everything measured about a file, plus plain advice."""
    from fl_mcp import qc

    x, fs = load(path)
    p = peaks(x)
    loud = loudness(x, fs)
    tp = true_peak(x)
    wide = stereo(x, fs)
    bands = spectrum(x, fs)
    integrity = _qa_integrity_samples(x, fs)
    out: dict[str, Any] = {
        "file": str(Path(path)),
        "dur_s": round(len(x) / fs, 1),
        "rate": fs,
        "channels": int(x.shape[1]),
        **loud,
        "true_peak_db": tp,
        "peak_db": p["peak_db"],
        "crest_db": p["crest_db"],
        "stereo": wide,
        "bands_db": bands,
        "start_offset_s": integrity["start_offset_s"],
        "integrity": {
            "ok": integrity["ok"],
            "abrupt_cuts": len(integrity["abrupt_cuts"]),
            "dropouts": len(integrity["dropouts"]),
        },
    }
    faults, tips = qc.check(x, fs, loops=loops)
    if faults:
        out["faults"] = faults
    out["advice"] = [*advise(out, p, target_lufs, ceiling_db, fs), *tips]
    out["gates"] = gates(out, p, target_lufs, ceiling_db)
    if integrity["abrupt_cuts"]:
        first_c = integrity["abrupt_cuts"][0]
        out["advice"].append(
            f"{len(integrity['abrupt_cuts'])} abrupt note-off cut(s) detected (first at "
            f"{first_c['time_s']} s, -{first_c['drop_db']} dB in 20 ms): check SF2/synth release"
        )
    if integrity["dropouts"]:
        first_d = integrity["dropouts"][0]
        out["advice"].append(
            f"{len(integrity['dropouts'])} mid-piece dropout(s) below -70 dBFS (first at "
            f"{first_d['start_s']} s for {first_d['dur_s']} s)"
        )
    return out


def advise(
    m: dict[str, Any], p: dict[str, Any], target: float | None, ceiling_db: float, fs: int
) -> list[str]:
    tips: list[str] = []
    lufs = m.get("lufs_i")
    if lufs is None:
        tips.append(
            "the file is shorter than the 0.4 s that loudness is measured over"
            if m["dur_s"] < 0.4
            else "no sound above -70 LUFS: the file is silent or nearly so"
        )
        return tips
    goal = STREAMING_LUFS if target is None else target
    if lufs > goal + 1.5:
        tips.append(
            f"{lufs} LUFS is {lufs - goal:.1f} LU louder than the {goal} target: lower the master "
            "limiter's input by about that much, or ease the loudest parts"
        )
    elif lufs < goal - 1.5:
        tips.append(
            f"{lufs} LUFS is {goal - lufs:.1f} LU quieter than the {goal} target: raise the "
            "limiter's input (gain into it), not the faders, once the balance is right"
        )
    if m["true_peak_db"] > ceiling_db + 0.05:
        tips.append(
            f"true peak {m['true_peak_db']} dBTP is over {ceiling_db}: set the limiter ceiling to "
            f"{ceiling_db} so lossy encoders do not distort"
        )
    if m["crest_db"] < 6:
        tips.append(
            f"crest factor {m['crest_db']} dB is very low: it is over-compressed or over-limited"
        )
    elif m["crest_db"] > 16:
        tips.append(
            f"crest factor {m['crest_db']} dB is very high: some bus compression would glue it"
        )
    if p["clipped"]:
        tips.append(f"{p['clipped']} samples are digitally clipped (flat at full scale)")
    if p["dc"] > 0.002:
        tips.append(
            f"DC offset {p['dc']}: a high-pass at 20 Hz on the master, before its limiter, takes "
            "away what a channel brings; hard limiting makes some too, less at a lower loudness"
        )
    wide = m.get("stereo")
    if wide:
        if wide["corr"] < 0.2:
            tips.append(f"left and right barely correlate ({wide['corr']}): check phase and mono")
        if wide["mono_loss_db"] < -3:
            tips.append(
                f"summed to mono it loses {-wide['mono_loss_db']} dB: something is out of phase"
            )
        if wide["low_side_db"] > -14:
            tips.append(
                "the low end is not centred: keep kick, bass and sub in mono below about 120 Hz"
            )
    bands = m.get("bands_db", {})
    if bands and bands.get("high", 0) < -45 and bands.get("air", 0) < -45:
        tips.append("almost nothing above 6 kHz: it sounds dull or low-passed")
    if p["lead"] > fs:
        tips.append(f"{p['lead'] / fs:.1f} s of silence at the start")
    if p["trail"] > 3 * fs:
        tips.append(f"{p['trail'] / fs:.1f} s of silence at the end")
    return tips


def gates(
    m: dict[str, Any], p: dict[str, Any], target: float | None, ceiling_db: float
) -> dict[str, Any]:
    """Whether a file can be released: every gate of the master playbook, passed or failed.

    Advice says what could be better; a gate says what must hold. Loudness is a gate only
    against a target somebody chose."""
    passed: list[str] = []
    failed: list[dict[str, Any]] = []
    skipped: list[str] = []

    def gate(name: str, ok: bool, now: Any, needs: str) -> None:
        if ok:
            passed.append(name)
        else:
            failed.append({"gate": name, "is": now, "needs": needs})

    lufs = m.get("lufs_i")
    if lufs is None:
        failed.append({"gate": "loudness", "is": None, "needs": "sound above -70 LUFS"})
    elif target is None:
        skipped.append("loudness: give target or genre")
    else:
        gate("loudness", abs(lufs - target) <= 1.0, lufs, f"{target} LUFS, give or take 1")
    gate(
        "true_peak",
        m["true_peak_db"] <= ceiling_db + 0.05,
        m["true_peak_db"],
        f"at or under {ceiling_db} dBTP",
    )
    quiet = target is not None and target <= -15.0  # ambient and cinematic targets keep dynamics
    top = None if quiet else 16.0
    crest = m["crest_db"]
    gate(
        "crest",
        crest >= 6.0 and (top is None or crest <= top),
        crest,
        "6 dB or more" if top is None else "6 to 16 dB",
    )
    wide = m.get("stereo")
    if wide:
        gate("mono", wide["corr"] >= 0.2, wide["corr"], "correlation 0.2 or more")
        gate(
            "mono_loss",
            wide["mono_loss_db"] >= -3.0,
            wide["mono_loss_db"],
            "no more than 3 dB lost in mono",
        )
        gate(
            "low_end",
            wide["low_side_db"] <= -14.0,
            wide["low_side_db"],
            "side under 120 Hz at or under -14 dB",
        )
    else:
        skipped.append("mono, mono_loss, low_end: the file is mono")
    gate("clipping", not p["clipped"], p["clipped"], "no samples flat at full scale")
    gate("dc", p["dc"] <= 0.002, p["dc"], "DC offset 0.002 or less")
    whole = m["integrity"]
    gate(
        "integrity",
        bool(whole["ok"]),
        f"{whole['abrupt_cuts']} cut notes, {whole['dropouts']} dropouts",
        "at most one cut note a minute, and no dropouts",
    )
    out: dict[str, Any] = {"ready": not failed, "failed": failed, "passed": passed}
    if skipped:
        out["not_checked"] = skipped
    return out


# what to do about a band: when the mix has more of it than the reference, when it has less
_TONE_MOVES = {
    "sub": (
        "turn the 808 or the kick's tail down, or high-pass what is not bass",
        "raise the bass or the kick, or lengthen the 808",
    ),
    "bass": (
        "cut 80 to 200 Hz on the bass, or high-pass pads and keys higher",
        "raise the bass, or lift 100 Hz on it",
    ),
    "low_mid": (
        "cut 250 to 500 Hz on pads, keys and guitars",
        "take back a mud cut, or lift 300 Hz on the keys",
    ),
    "mid": (
        "cut 500 Hz to 2 kHz on what sits behind the lead",
        "raise the lead, or lift 1 kHz on it",
    ),
    "high_mid": (
        "cut 2 to 5 kHz on what is harsh, or de-ess the vocal",
        "lift 2 to 5 kHz on the lead, or cut what masks it there",
    ),
    "high": (
        "close the hats, or shelf down above 6 kHz on the drum bus",
        "open the hats, or shelf up above 6 kHz on the drum bus",
    ),
    "air": (
        "shelf down above 10 kHz on the drum bus or the master",
        "shelf up above 10 kHz on the drum bus",
    ),
}


def _moves(
    tonal: list[dict[str, Any]], loud: float | None, width: float | None, crest: float
) -> list[dict[str, Any]]:
    """The differences as things to do, in the order to do them: tone, width, dynamics and
    loudness last, because a louder mix sounds brighter and fuller whatever its tone."""
    out: list[dict[str, Any]] = []
    for m in sorted(tonal, key=lambda m: -abs(m["delta_db"]))[:3]:
        more, less = _TONE_MOVES[m["band"]]
        out.append(
            {"about": m["band"], "diff": m["delta_db"], "do": more if m["delta_db"] > 0 else less}
        )
    if width is not None and abs(width) >= 2.0:
        do = (
            "bring kick, snare, bass and lead back to the centre"
            if width > 0
            else "widen pads and effects above 200 Hz, never the low end"
        )
        out.append({"about": "width", "diff": width, "do": do})
    if abs(crest) >= 2.0:
        do = (
            "glue it: 1.5 to 2.5 dB of bus compression, or more limiter input"
            if crest > 0
            else "less limiting or compression on the master chain"
        )
        out.append({"about": "crest", "diff": crest, "do": do})
    if loud is not None and abs(loud) >= 1.0:
        way = "lower" if loud > 0 else "raise"
        out.append(
            {
                "about": "loudness",
                "diff": loud,
                "do": f"{way} the master limiter's input by about {abs(loud)} dB, last of all",
            }
        )
    return out


def compare(path: str | Path, reference: str | Path) -> dict[str, Any]:
    """The mix against a reference track: loudness, dynamics, width and tonal balance."""
    a, b = report(path), report(reference)
    top = min(a["rate"], b["rate"]) * 0.45
    if a["rate"] != b["rate"] and top < 20000:  # what one file cannot hold is no difference in tone
        for m, file in ((a, path), (b, reference)):
            m["bands_db"] = spectrum(*load(file), top)
    tonal = []
    for band, low, _ in BANDS:
        if low >= top:
            continue
        delta = round(a["bands_db"][band] - b["bands_db"][band], 1)
        if abs(delta) >= 1.5:
            more = "more" if delta > 0 else "less"
            tonal.append(
                {
                    "band": band,
                    "delta_db": delta,
                    "advice": f"{abs(delta)} dB {more} {band} than the reference: "
                    f"{'cut' if delta > 0 else 'lift'} it by about {min(abs(delta), 4.0):.1f} dB",
                }
            )
    loud = (
        None if a["lufs_i"] is None or b["lufs_i"] is None else round(a["lufs_i"] - b["lufs_i"], 1)
    )
    width = (
        None
        if not a["stereo"] or not b["stereo"]
        else round(a["stereo"]["side_db"] - b["stereo"]["side_db"], 1)
    )
    crest = round(a["crest_db"] - b["crest_db"], 1)
    return {
        "mix": {k: a[k] for k in ("lufs_i", "true_peak_db", "crest_db")},
        "reference": {k: b[k] for k in ("lufs_i", "true_peak_db", "crest_db")},
        "loudness_diff_lu": loud,
        "width_diff_db": width,
        "crest_diff_db": crest,
        "tonal": tonal,
        "moves": _moves(tonal, loud, width, crest),
    }


_KRUMHANSL_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_KRUMHANSL_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def _autocorrelation(np: Any, v: Any) -> Any:
    """How alike v is to itself, by lag. By FFT, so that its time does not grow with the square."""
    size = 1 << (2 * len(v) - 1).bit_length()
    turned = np.fft.rfft(v, size)
    return np.fft.irfft(turned.real**2 + turned.imag**2, size)[: len(v)]


def _estimate_bpm(np: Any, mono: Any, fs: int) -> tuple[float, float]:
    """Autocorrelation-based tempo estimator in [60, 190] BPM from onset strength envelope."""
    hop = max(1, int(round(fs * 0.01)))  # 100 Hz envelope
    n_frames = len(mono) // hop
    if n_frames < 120:
        return 120.0, 0.0
    frames = mono[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    onset = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    onset = onset - float(onset.mean())
    env_fs = fs / hop
    ac = _autocorrelation(np, onset)
    lo_lag = max(1, int(round(env_fs * 60.0 / 190.0)))
    hi_lag = min(len(ac) - 1, int(round(env_fs * 60.0 / 60.0)))
    if hi_lag <= lo_lag or ac[0] <= 1e-12:
        return 120.0, 0.0
    window = ac[lo_lag : hi_lag + 1]
    peak_idx = int(np.argmax(window))
    lag = lo_lag + peak_idx
    if 0 < peak_idx < len(window) - 1:
        y0, y1, y2 = (
            float(window[peak_idx - 1]),
            float(window[peak_idx]),
            float(window[peak_idx + 1]),
        )
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-12:
            lag += max(-0.5, min(0.5, 0.5 * (y0 - y2) / denom))
    bpm = round(60.0 * env_fs / max(lag, 1e-6), 1)
    conf = max(0.0, min(1.0, float(window[peak_idx] / max(ac[0], 1e-12))))
    return bpm, round(conf, 3)


def _estimate_key(np: Any, mono: Any, fs: int) -> tuple[str, float, list[float]]:
    """Krumhansl-Schmuckler chroma key/mode classifier."""
    nfft = 8192
    if len(mono) < 512:
        return "C major", 0.0, [0.0] * 12
    step = nfft // 2
    n_win = max(1, (len(mono) - nfft) // step + 1) if len(mono) >= nfft else 1
    chroma = np.zeros(12, dtype="float64")
    hann = np.hanning(min(nfft, len(mono)))
    freqs = np.fft.rfftfreq(len(hann), 1.0 / fs)
    mask = (freqs >= 55.0) & (freqs <= 2500.0)
    f_sel = freqs[mask]
    midi_bins = np.round(69.0 + 12.0 * np.log2(f_sel / 440.0)).astype("int64") % 12
    for i in range(min(n_win, 80)):
        seg = mono[i * step : i * step + len(hann)]
        if len(seg) < len(hann):
            break
        mag = np.abs(np.fft.rfft(seg * hann))[mask]
        np.add.at(chroma, midi_bins, mag * mag)
    return _key_of(np, chroma)


def _key_of(np: Any, chroma: Any) -> tuple[str, float, list[float]]:
    """The key whose profile the twelve pitch classes fit best."""
    total = float(chroma.sum())
    if total <= 1e-12:
        return "C major", 0.0, [0.0] * 12
    chroma = chroma / total
    maj_t = np.array(_KRUMHANSL_MAJOR, dtype="float64")
    min_t = np.array(_KRUMHANSL_MINOR, dtype="float64")
    best_name, best_score = "C major", -2.0
    for root in range(12):
        rot = np.roll(chroma, -root)
        c_maj = float(np.corrcoef(rot, maj_t)[0, 1])
        c_min = float(np.corrcoef(rot, min_t)[0, 1])
        if c_maj > best_score:
            best_name, best_score = f"{_NOTE_NAMES[root]} major", c_maj
        if c_min > best_score:
            best_name, best_score = f"{_NOTE_NAMES[root]} minor", c_min
    return best_name, round(max(0.0, best_score), 3), [round(float(x), 3) for x in chroma]


_ORT_SESSIONS: dict[tuple[str, float], Any] = {}


def _ort_session(model_path: Path) -> Any | None:
    if not model_path.is_file():
        return None
    try:
        import onnxruntime as ort
    except ImportError:
        return None
    key = (str(model_path), model_path.stat().st_mtime)
    sess = _ORT_SESSIONS.get(key)
    if sess is None:
        sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        _ORT_SESSIONS[key] = sess
    return sess


def _basic_pitch_frames(np: Any, signal: Any, mono: Any, fs: int) -> tuple[Any, ...] | None:
    """Spotify Basic Pitch (nmp.onnx) with 30-frame overlap: the time of each frame, and per frame
    the notes and onsets of 88 keys and the pitch in 264 thirds of a semitone."""
    from fl_mcp import paths

    sess = _ort_session(paths.models_dir() / "basic_pitch.onnx")
    if sess is None:
        return None
    try:
        target_sr = 22050
        win_samples = 43844
        hop_samples = 256
        overlap_frames = 30
        overlap_samples = overlap_frames * hop_samples
        step_samples = win_samples - overlap_samples  # 36164 samples = exact 141.2656 frames
        half_overlap = overlap_frames // 2

        y = _resample_1d(np, signal, mono, fs, target_sr).astype("float32")
        orig_len = len(y)
        peak = float(np.max(np.abs(y))) if orig_len else 0.0
        if peak > 1e-6:
            y = y / peak
        # Pad half-overlap at start so frame 0 aligns cleanly to t=0 without edge dropout
        y_pad = np.pad(y, (overlap_samples // 2, win_samples))
        in_name = sess.get_inputs()[0].name
        kept: list[tuple[Any, ...]] = []
        frame_sec = hop_samples / float(target_sr)

        for start in range(0, orig_len + overlap_samples // 2, step_samples):
            chunk = y_pad[start : start + win_samples]
            if len(chunk) < win_samples:
                chunk = np.pad(chunk, (0, win_samples - len(chunk)))
            # onsets (1, 172, 88), notes (1, 172, 88), pitch (1, 172, 264)
            onset_mat, note_mat, contour_mat = (
                out[0] for out in sess.run(None, {in_name: chunk.reshape(1, win_samples, 1)})[:3]
            )
            n_f = note_mat.shape[0]
            lo = half_overlap
            hi = max(lo + 1, n_f - half_overlap)
            # Compute exact wall-clock seconds per kept frame -> zero cumulative timing drift!
            t0_s = (start - overlap_samples // 2) / float(target_sr)
            times = t0_s + (np.arange(lo, hi, dtype="float64") * frame_sec)
            valid = (times >= 0.0) & (times <= orig_len / float(target_sr))
            if valid.any():
                kept.append((times, *(m[lo:hi] for m in (note_mat, onset_mat, contour_mat))))
                kept[-1] = tuple(v[valid] for v in kept[-1])
        if not kept:
            return None
        return tuple(np.concatenate(part, axis=0) for part in zip(*kept, strict=True))
    except Exception:
        return None


def _basic_pitch_notes(
    np: Any, signal: Any, mono: Any, fs: int, bpm: float, max_notes: int = 128
) -> list[list[float]] | None:
    """Notes from Basic Pitch: onset-gated splitting of each key's activity."""
    frames = _basic_pitch_frames(np, signal, mono, fs)
    if frames is None:
        return None
    full_times, full_notes, full_onsets, _ = frames
    frame_sec = 256 / 22050.0
    beats_per_sec = max(0.5, bpm / 60.0)
    notes: list[list[float]] = []
    n_t = len(full_times)
    for p_idx in range(88):
        col = full_notes[:, p_idx]
        ons = full_onsets[:, p_idx]
        active = col >= 0.45
        if not active.any():
            continue
        i = 0
        while i < n_t:
            if not active[i]:
                i += 1
                continue
            j = i + 1
            while j < n_t and active[j]:
                # Split repeated same-pitch notes when a fresh local onset peak arrives
                if (
                    j - i >= 3
                    and ons[j] >= 0.50
                    and ons[j] >= ons[j - 1]
                    and (j + 1 >= n_t or ons[j] >= ons[j + 1])
                ):
                    break
                j += 1
            t_start = float(full_times[i])
            t_end = float(full_times[min(j - 1, n_t - 1)]) + frame_sec
            dur_s = t_end - t_start
            if dur_s >= 0.045:
                midi = 21 + p_idx
                start_b = round((t_start * beats_per_sec) * 4.0) / 4.0
                dur_b = max(0.25, round((dur_s * beats_per_sec) * 4.0) / 4.0)
                pk_prob = float(np.max(col[i:j]))
                vel = max(35, min(127, round(45 + 82 * min(1.0, pk_prob))))
                notes.append([int(midi), float(start_b), float(dur_b), int(vel)])
            i = j
    notes.sort(key=lambda item: (item[1], item[0]))
    return notes[:max_notes]


def _vad_probabilities(np: Any, signal: Any, mono: Any, fs: int) -> Any | None:
    """Silero VAD (silero_vad.onnx) at 16 kHz: how likely each 32 ms are a voice."""
    from fl_mcp import paths

    sess = _ort_session(paths.models_dir() / "silero_vad.onnx")
    if sess is None:
        return None
    try:
        target_sr, win, before = 16000, 512, 64
        y16 = _resample_1d(np, signal, mono, fs, target_sr).astype("float32")
        # Each window goes in behind the last 64 samples of the one before it; without them the
        # model answers 0 for any voice.
        y16 = np.pad(y16[: len(y16) // win * win], (before, 0))
        state = np.zeros((2, 1, 128), dtype="float32")
        sr_arr = np.array(target_sr, dtype="int64")
        probs: list[float] = []
        for at in range(0, len(y16) - before, win):
            chunk = y16[at : at + before + win].reshape(1, before + win)
            out, state = sess.run(None, {"input": chunk, "state": state, "sr": sr_arr})
            probs.append(float(out.squeeze()))
        return np.array(probs, dtype="float32")
    except Exception:
        return None


def _vad_active_mask(np: Any, signal: Any, mono: Any, fs: int) -> tuple[Any | None, float | None]:
    """The voiced parts of `mono` by Silero VAD, and their share of the whole."""
    prob_arr = _vad_probabilities(np, signal, mono, fs)
    if prob_arr is None or len(prob_arr) < 4:
        return None, None
    active_wins = prob_arr >= 0.45
    ratio = round(float(active_wins.mean()), 3)
    if ratio < 0.08:
        return None, ratio
    hop_src = max(1, int(round(512 * fs / 16000)))
    chunks = [
        mono[idx * hop_src : (idx + 1) * hop_src]
        for idx, is_act in enumerate(active_wins)
        if is_act and (idx + 1) * hop_src <= len(mono)
    ]
    if not chunks:
        return None, ratio
    voiced = np.concatenate(chunks)
    return (voiced if len(voiced) >= 1024 else None), ratio


_HELD, _STEADY_DB = 10, 2.0  # frames of 10 ms that a sound stood still before it was cut


def _qa_integrity_samples(
    x: Any,
    fs: int,
    *,
    cut_drop_db: float = 20.0,
    cut_window_ms: float = 20.0,
    cut_floor_db: float = -45.0,
    dropout_db: float = -70.0,
    dropout_ms: float = 350.0,
) -> dict[str, Any]:
    """Core sample-level QA integrity scan (abrupt cuts, dropouts, PDC leading silence).

    A cut is a sound that was held and then stops. A drum falls just as fast, but it was
    falling before; so the level has to stand still for a tenth of a second first, and be one of
    the loud ones of the file. A note that a player ends takes longer than 20 ms to go."""
    np, _, _ = _libs()
    mono = x.mean(axis=1).astype("float64") if getattr(x, "ndim", 1) > 1 else x.astype("float64")
    if len(mono) == 0 or fs <= 0:
        return {"start_offset_s": 0.0, "abrupt_cuts": [], "dropouts": [], "ok": True}
    frame_n = max(64, int(round(fs * 0.01)))  # 10 ms RMS frames
    n_frames = len(mono) // frame_n
    if n_frames < 5:
        return {"start_offset_s": 0.0, "abrupt_cuts": [], "dropouts": [], "ok": True}
    trimmed = mono[: n_frames * frame_n].reshape(n_frames, frame_n)
    rms = np.sqrt(np.mean(trimmed * trimmed, axis=1))
    db = 20.0 * np.log10(np.maximum(rms, 1e-9))

    active_idx = np.flatnonzero(db > -60.0)
    start_offset_s = (
        round(int(active_idx[0]) * 0.01, 3) if len(active_idx) else round(len(mono) / fs, 3)
    )
    if len(active_idx) < 4:
        return {"start_offset_s": start_offset_s, "abrupt_cuts": [], "dropouts": [], "ok": True}
    first_a, last_a = int(active_idx[0]), int(active_idx[-1])
    step_k = max(1, int(round(cut_window_ms / 10.0)))
    cuts: list[dict[str, float]] = []
    floor = max(cut_floor_db, float(np.percentile(db[active_idx], 95)) - 20.0)
    i = first_a + _HELD
    while i + step_k <= last_a:
        before = float(db[i])
        after = float(db[i + step_k])
        drop = before - after
        held = db[i - _HELD : i + 1]
        if before > floor and drop >= cut_drop_db and held.max() - held.min() <= _STEADY_DB:
            cuts.append(
                {
                    "time_s": round(i * 0.01, 2),
                    "drop_db": round(drop, 1),
                    "from_db": round(before, 1),
                }
            )
            i += step_k * 2
            continue
        i += 1

    min_drop_frames = max(1, int(round(dropout_ms / 10.0)))
    dropouts: list[dict[str, float]] = []
    j = first_a
    while j <= last_a:
        if db[j] < dropout_db:
            k = j
            while k <= last_a and db[k] < dropout_db:
                k += 1
            if k - j >= min_drop_frames:
                dropouts.append(
                    {
                        "start_s": round(j * 0.01, 2),
                        "dur_s": round((k - j) * 0.01, 2),
                    }
                )
            j = k
        else:
            j += 1

    return {
        "start_offset_s": start_offset_s,
        "abrupt_cuts": cuts[:24],
        "dropouts": dropouts[:24],
        "ok": len(cuts) <= len(mono) / fs / 60 and not dropouts,  # a song may stop once
    }


def qa_integrity(
    path: str | Path,
    *,
    cut_drop_db: float = 20.0,
    cut_window_ms: float = 20.0,
    cut_floor_db: float = -45.0,
    dropout_db: float = -70.0,
    dropout_ms: float = 350.0,
) -> dict[str, Any]:
    """Detect abrupt note-off cuts (a held sound that drops 20 dB in 20 ms), mid-piece dropouts,
    and PDC lead lag."""
    x, fs = load(path)
    return _qa_integrity_samples(
        x,
        fs,
        cut_drop_db=cut_drop_db,
        cut_window_ms=cut_window_ms,
        cut_floor_db=cut_floor_db,
        dropout_db=dropout_db,
        dropout_ms=dropout_ms,
    )


def transcribe(path: str | Path, max_notes: int = 128) -> dict[str, Any]:
    """Estimate BPM, key/mode, and monophonic F0 melody tuples ([midi, start_beat, len, vel])."""
    np, signal, _ = _libs()
    x, fs = load(path)
    mono = x.mean(axis=1).astype("float64")
    bpm, bpm_conf = _estimate_bpm(np, mono, fs)
    key_str, key_conf, chroma = _estimate_key(np, mono, fs)

    # Frame-wise YIN-like normalized autocorrelation pitch tracking (65 Hz - 1200 Hz)
    win_n = max(256, int(round(fs * 0.04)))
    hop_n = max(128, int(round(fs * 0.01)))
    min_lag = max(2, int(fs / 1200.0))
    max_lag = min(win_n // 2, int(fs / 65.0))
    n_frames = max(0, (len(mono) - win_n) // hop_n + 1)
    pitches: list[int | None] = []
    amps: list[float] = []
    for i in range(n_frames):
        frame = mono[i * hop_n : i * hop_n + win_n]
        rms = float(np.sqrt(np.mean(frame * frame)))
        amps.append(rms)
        if rms < 0.012 or max_lag <= min_lag:
            pitches.append(None)
            continue
        f_win = frame - float(frame.mean())
        ac = _autocorrelation(np, f_win)
        if ac[0] <= 1e-10:
            pitches.append(None)
            continue
        sub = ac[min_lag : max_lag + 1] / ac[0]
        pk = int(np.argmax(sub))
        if float(sub[pk]) < 0.55:
            pitches.append(None)
            continue
        lag = min_lag + pk
        if 0 < pk < len(sub) - 1:
            y0, y1, y2 = float(sub[pk - 1]), float(sub[pk]), float(sub[pk + 1])
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-12:
                lag += max(-0.5, min(0.5, 0.5 * (y0 - y2) / denom))
        hz = fs / max(lag, 1e-6)
        midi = int(round(69.0 + 12.0 * math.log2(hz / 440.0)))
        pitches.append(midi if 24 <= midi <= 108 else None)

    # Smooth isolated single-frame spikes and merge contiguous pitch runs into note events
    if len(pitches) >= 3:
        smoothed = list(pitches)
        for i in range(1, len(pitches) - 1):
            if pitches[i - 1] is not None and pitches[i - 1] == pitches[i + 1]:
                smoothed[i] = pitches[i - 1]
        pitches = smoothed

    notes: list[list[float]] = []
    frame_sec = hop_n / fs
    beats_per_sec = max(0.5, bpm / 60.0)
    peak_rms = max(amps, default=1.0) or 1.0
    i = 0
    while i < len(pitches) and len(notes) < max_notes:
        p = pitches[i]
        if p is None:
            i += 1
            continue
        j = i + 1
        while j < len(pitches) and pitches[j] == p:
            j += 1
        dur_s = (j - i) * frame_sec
        if dur_s >= 0.045:
            start_b = round((i * frame_sec * beats_per_sec) * 4.0) / 4.0
            dur_b = max(0.25, round((dur_s * beats_per_sec) * 4.0) / 4.0)
            seg_rms = max(amps[i:j]) / peak_rms
            vel = max(30, min(127, round(40 + 87 * min(1.0, seg_rms))))
            notes.append([int(p), float(start_b), float(dur_b), int(vel)])
        i = j

    bp_notes = _basic_pitch_notes(np, signal, mono, fs, bpm, max_notes=max_notes)
    engine = "yin"
    if bp_notes is not None:
        engine = "basic_pitch_onnx" if len(bp_notes) >= len(notes) else "hybrid_onnx_yin"
        if len(bp_notes) >= len(notes) and len(bp_notes) > 0:
            notes = bp_notes
    return {
        "file": str(Path(path)),
        "engine": engine,
        "bpm": bpm,
        "bpm_confidence": bpm_conf,
        "key": key_str,
        "key_confidence": key_conf,
        "chroma": chroma,
        "notes_count": len(notes),
        "notes": notes,
    }


def masking(path: str | Path, reference: str | Path) -> dict[str, Any]:
    """Compare spectral overlap (vocal/lead vs backing) and propose EQ cuts."""
    np, signal, _ = _libs()
    x_a, fs_a = load(path)
    x_b, fs_b = load(reference)
    m_a = x_a.mean(axis=1).astype("float64")
    m_b = x_b.mean(axis=1).astype("float64")
    if fs_b != fs_a and len(m_b) > 16:
        m_b = _resample_1d(np, signal, m_b, fs_b, fs_a)
    voiced_a, vad_ratio = _vad_active_mask(np, signal, m_a, fs_a)
    if voiced_a is not None:
        m_a = voiced_a
    nperseg = min(8192, len(m_a), len(m_b))
    freqs, p_a = signal.welch(m_a, fs_a, window="hann", nperseg=nperseg)
    _, p_b = signal.welch(m_b, fs_a, window="hann", nperseg=nperseg)
    p_a = np.maximum(p_a, 1e-18)
    p_b = np.maximum(p_b, 1e-18)

    zones = [
        ("low_warmth", 120, 250, 1.4, "clear mud from backing below vocal fundamentals"),
        ("mud", 250, 500, 1.5, "carve boxy 250-500 Hz overlap on backing track"),
        ("body", 500, 1200, 1.2, "pocket midrange body between foreground and bed"),
        (
            "clarity",
            1200,
            2800,
            1.4,
            "notch 1.2-2.8 kHz on backing so intelligibility cuts through",
        ),
        ("presence", 2800, 5200, 1.5, "dip 3-5 kHz on backing to unmask lead/vocal bite"),
        ("sibilance_air", 5200, 10000, 1.2, "tame backing upper harmonics competing with air"),
    ]
    collisions: list[dict[str, Any]] = []
    eq_moves: list[dict[str, Any]] = []
    overlap_sum = 0.0
    for name, lo, hi, q, why in zones:
        sel = (freqs >= lo) & (freqs < hi)
        if not sel.any():
            continue
        db_a = 10.0 * math.log10(float(p_a[sel].mean()))
        db_b = 10.0 * math.log10(float(p_b[sel].mean()))
        margin = round(db_a - db_b, 1)  # negative means backing is louder than foreground
        severity = max(0.0, min(1.0, (4.0 - margin) / 14.0))
        overlap_sum += severity
        if margin < 3.0:
            center_hz = round(math.sqrt(lo * hi))
            cut_db = round(-max(1.5, min(5.5, (3.0 - margin) * 0.65)), 1)
            collisions.append(
                {
                    "zone": name,
                    "range_hz": [lo, hi],
                    "lead_vs_bed_db": margin,
                    "severity": round(severity, 2),
                }
            )
            eq_moves.append(
                {
                    "target": "backing",
                    "zone": name,
                    "freq_hz": center_hz,
                    "gain_db": cut_db,
                    "q": q,
                    "why": why,
                }
            )
    masking_index = round(100.0 * overlap_sum / len(zones), 1)
    out: dict[str, Any] = {
        "foreground": str(Path(path)),
        "backing": str(Path(reference)),
        "masking_index": masking_index,
        "colliding_bands": collisions,
        "eq_moves": eq_moves,
    }
    if vad_ratio is not None:
        out["vad_engine"] = "silero_vad_onnx"
        out["vad_active_ratio"] = vad_ratio
    return out


def section_arc(
    path: str | Path,
    sections: list[tuple[float, str]] | None = None,
    *,
    num_segments: int = 4,
) -> dict[str, Any]:
    """Measure per-section loudness (LUFS), LRA, crest & spectral balance across a track (D4)."""
    x, fs = load(path)
    dur_s = len(x) / float(fs)
    if sections:
        ordered = sorted((max(0.0, float(t)), str(name)) for t, name in sections)
        bounds: list[tuple[str, float, float]] = []
        for idx, (t0, name) in enumerate(ordered):
            t1 = ordered[idx + 1][0] if idx + 1 < len(ordered) else dur_s
            if t1 > t0 + 0.15:
                bounds.append((name, t0, min(dur_s, t1)))
    else:
        n = max(1, int(num_segments))
        step = dur_s / n
        bounds = [(f"Part {i + 1}", i * step, min(dur_s, (i + 1) * step)) for i in range(n)]

    rows: list[dict[str, Any]] = []
    lufs_vals: list[float] = []
    for name, t0, t1 in bounds:
        a = max(0, int(round(t0 * fs)))
        b = max(a + 1, min(len(x), int(round(t1 * fs))))
        seg = x[a:b]
        if len(seg) < fs // 10:
            continue
        ld = loudness(seg, fs)
        pk = peaks(seg)
        sp = spectrum(seg, fs)
        if ld["lufs_i"] is not None:
            lufs_vals.append(float(ld["lufs_i"]))
        rows.append(
            {
                "name": name,
                "start_s": round(t0, 2),
                "end_s": round(t1, 2),
                "lufs_i": ld["lufs_i"],
                "lufs_s_max": ld["lufs_s_max"],
                "lra": ld["lra"],
                "peak_db": pk["peak_db"],
                "crest_db": pk["crest_db"],
                "bands_db": sp,
            }
        )
    span_lu = round(max(lufs_vals) - min(lufs_vals), 1) if len(lufs_vals) >= 2 else 0.0
    return {
        "file": str(Path(path)),
        "dur_s": round(dur_s, 1),
        "dynamic_span_lu": span_lu,
        "sections": rows,
    }


def stem_files(stems: str | Path | list[str | Path]) -> list[Path]:
    """The stems in a folder, or the files of a list."""
    if isinstance(stems, (str, Path)):
        folder = Path(stems).expanduser()
        if not folder.is_dir():
            raise ValueError(f"stem folder not found: {folder}")
        return sorted(
            f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in (".wav", ".flac")
        )
    return [Path(p).expanduser() for p in stems]


def is_master(file: Path, folder: Sequence[Path] = ()) -> bool:
    """Whether a stem is the master of its set: the one named Master after the title the set
    shares (`Song_Master` among `Song_Drums`, `Song_Sub_Master`), or a file named just master.
    `Sub_Master` and `Drum Master` are tracks of their own."""
    names = [f.stem for f in folder]
    shared = os.path.commonprefix(names)
    title = shared[: shared.rfind("_")] if "_" in shared else ""
    if not title:
        return file.stem.lower() == "master"
    return file.stem.lower() == f"{title.lower()}_master"


def stem_balance(stems: str | Path | list[str | Path]) -> dict[str, Any]:
    """Compute a per-stem loudness & 3-band spectral energy table from split-mixer stems (D4)."""
    files = stem_files(stems)
    if not files:
        raise ValueError("stem_balance found no audio stem files")

    rows: list[dict[str, Any]] = []
    master_lufs: float | None = None
    for f in files:
        x, fs = load(f)
        ld = loudness(x, fs)
        pk = peaks(x)
        sp = spectrum(x, fs)
        # Convert dB band levels into approximate low / mid / high percentage shares
        lin = {k: 10.0 ** (v / 10.0) for k, v in sp.items()}
        tot = sum(lin.values()) or 1e-12
        low_pct = round(100.0 * (lin.get("sub", 0.0) + lin.get("bass", 0.0)) / tot, 1)
        mid_sum = lin.get("low_mid", 0.0) + lin.get("mid", 0.0) + lin.get("high_mid", 0.0)
        mid_pct = round(100.0 * mid_sum / tot, 1)
        high_pct = round(100.0 * (lin.get("high", 0.0) + lin.get("air", 0.0)) / tot, 1)
        master = is_master(f, files)
        if master and ld["lufs_i"] is not None:
            master_lufs = float(ld["lufs_i"])
        rows.append(
            {
                "name": f.stem,
                "file": str(f),
                "lufs_i": ld["lufs_i"],
                "peak_db": pk["peak_db"],
                "crest_db": pk["crest_db"],
                "low_pct": low_pct,
                "mid_pct": mid_pct,
                "high_pct": high_pct,
                "is_master": master,
            }
        )
    for row in rows:
        if master_lufs is not None and row["lufs_i"] is not None and not row["is_master"]:
            row["vs_master_lu"] = round(float(row["lufs_i"]) - master_lufs, 1)
    rows.sort(
        key=lambda r: (not r["is_master"], -(r["lufs_i"] if r["lufs_i"] is not None else -999))
    )
    return {"master_lufs": master_lufs, "count": len(rows), "stems": rows}
