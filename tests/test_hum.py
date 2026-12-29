"""Humming to notes, on a synthetic voice whose notes are known."""

import contextlib
import json

import pytest

np = pytest.importorskip("numpy")
signal = pytest.importorskip("scipy.signal")
sf = pytest.importorskip("soundfile")

import mido  # noqa: E402
from mcp import Client  # noqa: E402

from fl_mcp import audio, hum, listen, paths, server  # noqa: E402

MODELS = paths.models_dir()  # the user's, also where a test gets a home of its own
FS = 22050
BPM = 100.0
# [midi, beat, beats]: steps, leaps, a repeated note, an octave and two rests.
TUNE = [
    (57, 0, 1), (59, 1, 0.5), (60, 1.5, 0.5), (64, 2, 1.5), (64, 4, 0.5), (62, 4.5, 0.5),
    (60, 5, 1), (57, 6, 1), (69, 7, 1), (67, 8, 0.5), (64, 8.5, 1), (60, 10, 0.5),
    (59, 10.5, 0.5), (57, 11, 2),
]  # fmt: skip


def sing(tune=TUNE, bpm=BPM, vibrato=0.4, seed=1, pad=0.0):
    """A voice with formants that slides into its notes, breathes between them and is up to
    25 ms off the beat. `pad` is the level of a chord under it."""
    rng, beat = np.random.default_rng(seed), 60 / bpm
    t = np.arange(int((0.6 + (tune[-1][1] + tune[-1][2]) * beat + 0.6) * FS)) / FS
    pitch, level, before = np.full(len(t), 60.0), np.zeros(len(t)), None
    for midi, at, beats in tune:
        start = 0.6 + at * beat + rng.uniform(-0.025, 0.025)
        end = 0.6 + (at + beats) * beat - 0.05
        on = slice(int(start * FS), int(end * FS))
        u = t[on] - start
        pitch[on] = midi
        pitch[on] += vibrato * np.sin(2 * np.pi * 5.5 * u) * np.clip((u - 0.15) / 0.2, 0, 1)
        if before is not None:
            pitch[on] += 0.8 * (before - midi) * np.exp(-u / 0.02)
        level[on] = np.minimum(1, np.minimum(u / 0.04, (end - start - u) / 0.05))
        before = midi
    hz = 440 * 2 ** ((pitch - 69) / 12)
    turn = 2 * np.pi * np.cumsum(hz) / FS
    x = sum(np.sin(k * turn) / k * (k * hz < FS * 0.45) for k in range(1, 20)) * level
    for formant, width in ((500, 90), (1100, 120), (2600, 200)):
        x = x + 2.5 * signal.lfilter(*signal.iirpeak(formant, formant / width, fs=FS), x)
    air = signal.lfilter(*signal.butter(2, [800, 6000], "band", fs=FS), rng.standard_normal(len(t)))
    chord = sum(np.sin(2 * np.pi * 440 * 2 ** ((p - 69) / 12) * t) for p in (48, 52, 55, 60))
    return 0.5 * x / np.abs(x).max() + air * np.where(level > 0, 0.003, 0.02) + pad * chord / 4


@pytest.fixture
def no_models(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_MODELS_DIR", str(tmp_path / "none"))


def wav(tmp_path, x, name="hum.wav"):
    sf.write(tmp_path / name, x, FS)
    return tmp_path / name


def rows(out):
    return [tuple(n[:3]) for n in out["notes"]]


def close(tune, got, late=0.25):
    """Same pitches in the same order, each start within `late` beats."""
    assert [n[0] for n in got] == [n[0] for n in tune]
    assert max(abs(g[1] - n[1]) for g, n in zip(got, tune, strict=True)) <= late


@pytest.mark.parametrize("vibrato", [0.0, 0.4, 1.0])
def test_a_sung_melody_comes_back_on_the_grid(tmp_path, no_models, vibrato):
    out = hum.run(wav(tmp_path, sing(vibrato=vibrato)), "hum grid=1/8", bpm=BPM)
    assert [n[:2] for n in rows(out)] == [n[:2] for n in TUNE]
    assert all(n[1] % 0.5 == n[2] % 0.5 == 0 and n[2] >= 0.5 for n in out["notes"])
    assert all(30 <= n[3] <= 127 and isinstance(n[3], int) for n in out["notes"])
    assert out["models"] == [] and "vault download --target models" in str(out["remarks"])


def test_a_chord_under_the_voice_does_not_add_notes_an_octave_down(tmp_path, no_models):
    out = hum.run(wav(tmp_path, sing(pad=0.06)), "hum grid=1/8", bpm=BPM)
    close(TUNE, rows(out))


def test_the_tempo_and_a_voice_between_the_keys_are_found(tmp_path, no_models):
    # A third to over half a semitone sharp: rounding alone would split the melody over two keys.
    sharp = [(midi + (0.34, 0.54)[i % 2], *when) for i, (midi, *when) in enumerate(TUNE)]
    out = hum.run(wav(tmp_path, sing(sharp)), "hum")
    assert out["bpm"] == pytest.approx(BPM, abs=1)
    assert out["tuning_cents"] == pytest.approx(44, abs=6)
    close(TUNE, rows(out))
    assert out["key"] in ("A minor", "C major")
    assert out["starts_at_s"] == pytest.approx(0.6, abs=0.04)


def test_without_a_grid_the_timing_stays_as_it_was_sung(tmp_path, no_models):
    out = hum.run(wav(tmp_path, sing()), "hum grid=off", bpm=BPM)
    close(TUNE, rows(out), late=0.12)
    assert any(n[1] % 0.25 for n in out["notes"])


def test_the_midi_file_holds_the_same_notes(tmp_path, no_models):
    out = hum.run(wav(tmp_path, sing()), "hum", BPM, True, tmp_path / "mid")
    assert out["midi"] == str(tmp_path / "mid" / "hum.mid")
    song, beat, got = mido.MidiFile(out["midi"]), 0.0, []
    for msg in song.tracks[0]:
        beat += msg.time / song.ticks_per_beat
        if msg.type == "note_on" and msg.velocity:
            got.append((msg.note, round(beat, 2), msg.velocity))
    assert got == [(n[0], n[1], n[3]) for n in out["notes"]]


def test_two_short_notes_never_share_a_step():
    late = [[60, 0.0, 0.9, 90], [62, 1.02, 0.1, 80], [64, 1.1, 0.8, 100], [65, 1.6, 0.2, 70]]
    assert hum._on_grid(late, 0.5) == [[60, 0, 1, 90], [64, 1, 0.5, 100], [65, 1.5, 0.5, 70]]


def test_a_voice_among_others_is_named_as_unsure(tmp_path, no_models):
    alone = sing()
    others = sum(sing([(m, 0, 13)], vibrato=0, seed=m) for m in (48, 55, 63))[: len(alone)]
    drums = np.random.default_rng(0).standard_normal(len(alone)) * (
        np.arange(len(alone)) % 6615 < 900
    )
    crowd = alone[: len(others)] + others + 0.5 * drums[: len(others)]
    assert "action=separate" not in str(hum.run(wav(tmp_path, alone), "hum").get("remarks"))
    assert "action=separate" in str(hum.run(wav(tmp_path, crowd), "hum")["remarks"])


def test_notes_that_are_no_voice_are_left_out_only_where_the_voice_is_heard():
    found = [(k * 50, k * 50 + 40, 60.0) for k in range(5)]
    windows = int(250 * hum.STEP_S / 0.032) + 1
    heard = np.full(windows, 0.95)
    heard[int(100 * hum.STEP_S / 0.032) : int(145 * hum.STEP_S / 0.032)] = 0.02
    assert hum._is_voice(found, heard) == [True, True, False, True, True]
    assert hum._is_voice(found, heard * 0.3) == [True] * 5


def test_silence_is_no_note_and_one_note_is_no_tempo(tmp_path, no_models):
    with pytest.raises(ValueError, match="silent"):
        hum.run(wav(tmp_path, np.zeros(FS * 2)), "hum")
    assert hum._tempo(np, np.array([0.5]))[1] == 0
    even = np.arange(12) * 0.5
    assert hum._tempo(np, even[:4])[1] < 0.5 < hum._tempo(np, even)[1]


def test_nothing_sung_and_wrong_options_are_errors(tmp_path, no_models):
    quiet = wav(tmp_path, np.random.default_rng(0).standard_normal(FS * 2) * 0.05)
    with pytest.raises(ValueError, match="no hummed or sung pitch"):
        hum.run(quiet, "hum")
    for ops, bpm, says in (
        ("whistle", None, "transcribe knows"),
        (" ", None, "transcribe knows"),
        ("hum key=C", None, "transcribe knows"),
        ("hum grid=1/7x", None, "grid"),
        ("hum grid=1/0", None, "grid"),
        ("hum grid=-1", None, "grid"),
        ("hum", 900, "bpm"),
    ):
        with pytest.raises(ValueError, match=says):
            hum.run(quiet, ops, bpm)


def test_each_voice_window_goes_in_behind_the_end_of_the_last(monkeypatch):
    """Silero VAD answers 0 for any voice without the 64 samples before a window."""
    seen = []

    class Model:
        def run(self, _, given):
            seen.append(given["input"][0])
            return np.array([[0.5]], "float32"), given["state"]

    monkeypatch.setattr(audio, "_ort_session", lambda path: Model())
    x = np.arange(16000, dtype="float64") / 16000
    assert len(audio._vad_probabilities(np, signal, x, 16000)) == 31
    assert {len(w) for w in seen} == {576}
    assert (seen[1][:64] == seen[0][-64:]).all() and not seen[0][:64].any()


@pytest.mark.skipif(
    not all((MODELS / f).is_file() for f in ("basic_pitch.onnx", "silero_vad.onnx")),
    reason="the models are not in the vault",
)
def test_the_real_models_hear_the_melody_and_the_voice(tmp_path, monkeypatch):
    pytest.importorskip("onnxruntime")
    monkeypatch.setenv("FL_MCP_MODELS_DIR", str(MODELS))
    out = hum.run(wav(tmp_path, sing(vibrato=1.0)), "hum grid=1/8", bpm=BPM)
    assert [n[:2] for n in rows(out)] == [n[:2] for n in TUNE]
    assert out["models"] == ["basic_pitch", "silero_vad"]


@pytest.mark.anyio
async def test_transcribe_hums_only_when_asked(tmp_path, no_models, monkeypatch):
    file = str(wav(tmp_path, sing()))

    async def ask(**more):
        async with Client(server.mcp) as c:
            r = await c.call_tool("fl_audio", {"action": "transcribe", "path": file, **more})
            return r.content[0].text

    assert json.loads(await ask()).get("engine") != "hum"
    out = json.loads(await ask(ops="hum grid=1/8", bpm=BPM))
    assert out["engine"] == "hum" and [n[0] for n in out["notes"]] == [n[0] for n in TUNE]
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "read-only" in (await ask(ops="hum", fmt="mid")).lower()


class Microphone:
    """What the soundcard package gives, with a voice in front of it."""

    name = "Desk mic"

    def __init__(self, sound):
        self.sound, self.asked = sound, []

    def default_microphone(self):
        return self

    def get_microphone(self, name, include_loopback):
        self.asked.append((name, include_loopback))
        return self

    @contextlib.contextmanager
    def recorder(self, samplerate, channels):
        yield self

    def record(self, numframes):
        x = np.zeros((numframes, 2))
        x[: len(self.sound)] = self.sound[:numframes, None]
        return x


@pytest.mark.anyio
async def test_a_melody_is_hummed_into_the_microphone_when_the_user_allows_it(
    tmp_path, no_models, monkeypatch
):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    monkeypatch.delenv("FL_MCP_MIC", raising=False)
    voice = signal.resample_poly(sing(), listen.RATE, FS)
    mic = Microphone(voice)
    monkeypatch.setattr(listen, "_soundcard", lambda: mic)

    async def ask(path):
        async with Client(server.mcp) as c:
            given = {"action": "transcribe", "path": path, "ops": "hum grid=1/8", "bpm": BPM}
            return (await c.call_tool("fl_audio", given)).content[0].text

    assert "FL_MCP_MIC=1" in await ask("mic 9")
    assert not (tmp_path / "recordings").exists()
    monkeypatch.setenv("FL_MCP_MIC", "1")
    out = json.loads(await ask("mic 9"))
    assert [n[0] for n in out["notes"]] == [n[0] for n in TUNE] and mic.asked == []
    assert out["recording"]["from"] == "Desk mic" and out["recording"]["seconds"] == 9
    assert sf.info(out["recording"]["file"]).duration == 9
    monkeypatch.setenv("FL_MCP_MIC", "Desk")
    await ask("mic 9")
    assert mic.asked == [("Desk", False)]  # a microphone, never what the speakers play
    mic.sound = voice * 0
    assert "gave silence" in await ask("mic 2")
