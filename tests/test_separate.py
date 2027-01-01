"""Songs taken apart by an ONNX model: a tiny real one here, the big one where it is installed."""

import json
import struct
import time

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("onnxruntime")

from mcp import Client  # noqa: E402

from fl_mcp import paths, separate, server, vault  # noqa: E402

MODELS = paths.models_dir()  # the user's, also where a test gets a home of its own
SHARES = (0.1, 0.2, 0.3, 0.4)
STEMS = ["drums", "bass", "other", "vocals"]
SEGMENT = 8192


def field(number, value):
    """One protobuf field: an int as varint, anything else with its length."""

    def varint(n):
        out = bytearray()
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        return bytes([*out, n])

    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def tiny_model():
    """ONNX file, written by hand: each stem is its share of the mix, (1, 2, n) to (1, 4, 2, n)."""

    def tensor(name, dims, kind, raw):
        return b"".join(field(1, d) for d in dims) + field(2, kind) + field(8, name) + field(9, raw)

    def value(name, dims):
        shape = b"".join(field(1, field(1, d) if d else field(2, "samples")) for d in dims)
        return field(1, name) + field(2, field(1, field(1, 1) + field(2, shape)))

    def node(op, takes, gives):
        return b"".join(field(1, t) for t in takes) + field(2, gives) + field(4, op)

    graph = (
        field(1, node("Unsqueeze", ["mix", "axis"], "one"))
        + field(1, node("Mul", ["one", "shares"], "sources"))
        + field(2, "tiny")
        + field(5, tensor("axis", [1], 7, struct.pack("<q", 1)))
        + field(5, tensor("shares", [1, 4, 1, 1], 1, struct.pack("<4f", *SHARES)))
        + field(11, value("mix", [1, 2, 0]))
        + field(12, value("sources", [1, 4, 2, 0]))
    )
    return field(1, 8) + field(8, field(1, "") + field(2, 17)) + field(7, graph)


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    """The tiny model as the vault's separation model."""
    spec = {
        **next(m for m in vault.load_catalog()["models"] if m.get("stems")),
        "filename": "tiny.onnx",
        "segment": SEGMENT,
    }
    monkeypatch.setattr(vault, "load_catalog", lambda: {"models": [spec]})
    monkeypatch.setenv("FL_MCP_MODELS_DIR", str(tmp_path / "models"))
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "tiny.onnx").write_bytes(tiny_model())
    return tmp_path


def song(folder, seconds=1.0, fs=44100, channels=2, name="song.wav"):
    n = int(seconds * fs)
    t = np.arange(n) / fs
    x = np.stack([np.sin(2 * np.pi * 220 * t), np.sin(2 * np.pi * 331 * t)], 1)[:, :channels]
    sf.write(folder / name, 0.5 * x, fs, "FLOAT")
    return folder / name


@pytest.mark.parametrize("samples", [5000, SEGMENT, SEGMENT // 4 * 15 + 1, 44100])
def test_the_pieces_join_without_a_seam(tiny, samples):
    path = song(tiny, samples / 44100)
    out = separate.run(path, tiny / "out")
    mix = sf.read(path, dtype="float32")[0]
    assert out["folder"] == str(tiny / "out" / "song") and list(out["stems"]) == STEMS
    for (name, stem), share in zip(out["stems"].items(), SHARES, strict=True):
        got, fs = sf.read(stem["file"], dtype="float32")
        assert fs == 44100 and got.shape == mix.shape
        assert stem["file"].endswith(f"{name}.wav")
        assert np.abs(got - share * mix).max() < 1e-3  # the mean of the piece is shared evenly
        assert stem["peak_db"] == pytest.approx(20 * np.log10(share * 0.5), abs=0.2)
    assert out["rest_db"] < -90
    assert not list((tiny / "out" / "song").glob("*.part"))


def test_another_rate_and_one_channel_are_taken_too(tiny):
    out = separate.run(song(tiny, 1.0, 48000, 1), tiny / "out")
    got, fs = sf.read(out["stems"]["vocals"]["file"])
    assert fs == 44100 and got.shape == (44100, 2) and np.allclose(got[:, 0], got[:, 1], atol=1e-6)
    assert out["seconds"] == 1.0


def test_a_long_song_answers_with_its_progress_and_is_done_once(tiny):
    path = song(tiny)
    with separate._Job.turn:  # another song is on its way
        first = separate.run(path, tiny / "out", wait_s=0.05)
        assert first["running"] is True and first["percent"] == 0
        assert "same path" in first["next"] and "stems" not in first
    done = separate.run(path, tiny / "out")
    file = tiny / "out" / "song" / "bass.wav"
    made = file.stat().st_mtime_ns
    assert separate.run(path, tiny / "out") is done and file.stat().st_mtime_ns == made
    file.unlink()
    assert separate.run(path, tiny / "out") is not done and file.is_file()


def test_another_song_of_the_same_name_is_not_taken_for_the_first(tiny):
    (tiny / "b").mkdir()
    long, short = song(tiny, 1.0), song(tiny / "b", 0.5)
    for path, folder, seconds in ((long, "song", 1.0), (short, "song-2", 0.5), (long, "song", 1.0)):
        out = separate.run(path, tiny / "out")
        assert out["folder"] == str(tiny / "out" / folder)
        assert sf.info(out["stems"]["drums"]["file"]).frames == int(seconds * 44100)
        separate._JOBS.clear()  # as after a restart


def test_a_folder_of_the_users_own_is_not_written_over(tiny):
    own = tiny / "out" / "song"
    own.mkdir(parents=True)
    (own / "bass.wav").write_bytes(b"mine")
    assert separate._folder(tiny / "out", song(tiny)) == (tiny / "out" / "song-2").resolve()
    assert (own / "bass.wav").read_bytes() == b"mine"


def test_a_catalog_without_a_stems_model_is_named(tiny, monkeypatch):
    monkeypatch.setattr(vault, "load_catalog", lambda: {"models": []})
    with pytest.raises(ValueError, match="no separation model"):
        separate.run(song(tiny), tiny / "out")


def test_without_the_model_nothing_is_made_up(tiny):
    (tiny / "models" / "tiny.onnx").unlink()
    out = separate.run(song(tiny), tiny / "out")
    assert out["ok"] is False and out["next"] == "fl-mcp vault download --target stems"
    assert "304 MB" in out["model"] and "stems" not in out and not (tiny / "out").exists()


def test_a_broken_model_a_silent_and_a_missing_file_are_named(tiny):
    path = song(tiny)
    sf.write(tiny / "silent.wav", np.zeros((4410, 2)), 44100)
    with pytest.raises(ValueError, match="silent"):
        separate.run(tiny / "silent.wav", tiny / "out")
    with pytest.raises(ValueError, match="file not found"):
        separate.run(tiny / "none.wav", tiny / "out")
    (tiny / "models" / "tiny.onnx").write_bytes(b"no model")
    with pytest.raises(ValueError, match="--target stems --force"):
        separate.run(path, tiny / "out")
    assert not list(tiny.rglob("*.part"))


@pytest.mark.anyio
async def test_the_folder_goes_straight_into_masking(tiny, monkeypatch):
    path = song(tiny, 2.0)

    async def ask(**args):
        async with Client(server.mcp) as c:
            return (await c.call_tool("fl_audio", args)).content[0].text

    out = json.loads(await ask(action="separate", path=str(path), out_dir=str(tiny / "out")))
    assert out["next"] == f"fl_audio action=masking path={out['folder']}"
    hidden = json.loads(await ask(action="masking", path=out["folder"]))
    assert {s["name"] for s in hidden["stems"]} == set(STEMS)
    monkeypatch.setenv("FL_MCP_READONLY", "1")
    assert "read-only" in (await ask(action="separate", path=str(path))).lower()


@pytest.mark.skipif(
    not (MODELS / "htdemucs.onnx").is_file(),
    reason="the separation model is not in the vault",
)
def test_the_real_model_tells_drums_from_a_bass(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_MODELS_DIR", str(MODELS))
    fs, rng = 44100, np.random.default_rng(0)
    t = np.arange(fs * 6) / fs
    hit = t % 0.5
    kick = np.sin(2 * np.pi * (50 * hit + 8 * (1 - np.exp(-hit * 30)))) * np.exp(-hit * 9)
    snare = rng.standard_normal(len(t)) * np.exp(-((t + 0.5) % 1.0) * 22) * ((t + 0.5) % 1.0 < 0.3)
    note = 55 * 2 ** (np.array([0, 0, 3, 5, 7, 5])[(t // 1).astype(int)] / 12)
    turn = 2 * np.pi * np.cumsum(note) / fs
    bass = sum(np.sin(k * turn) / k**1.5 for k in range(1, 8)) * (1 - 0.6 * (t % 1.0))
    parts = {"drums": 0.4 * kick + 0.15 * snare, "bass": 0.2 * bass}
    sf.write(tmp_path / "loop.wav", np.stack([sum(parts.values())] * 2, 1), fs, "FLOAT")
    out, until = separate.run(tmp_path / "loop.wav", tmp_path, 50), time.monotonic() + 300
    while out.get("running") and time.monotonic() < until:
        out = separate.run(tmp_path / "loop.wav", tmp_path, 50)
    for name, true in parts.items():
        got = sf.read(out["stems"][name]["file"])[0][:, 0]
        assert 10 * np.log10((true**2).sum() / ((got - true) ** 2).sum()) > 6, name
    assert out["rest_db"] < -20
