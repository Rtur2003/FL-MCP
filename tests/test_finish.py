"""Loops, mastering of a project file, the files of a delivery and the copies FL renders."""

import json
import struct
import zipfile
from pathlib import Path

import mido
import pytest

from fl_mcp import audio, deliver, finish, flp, graft, paths, render, server, sidechain
from fl_mcp.flp import Event, Flp, FlpError
from tests.flpgen import template

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
signal = pytest.importorskip("scipy.signal")

FS = 44100
NEW = "25.2.5.5319"


def save(path, x, subtype="PCM_24", rate=FS):
    path.parent.mkdir(parents=True, exist_ok=True)
    x = np.asarray(x, "float32")
    sf.write(path, x if x.ndim == 2 else np.stack([x, x], 1), rate, subtype=subtype)
    return path


def noise(seconds, level=0.1, seed=1):
    return np.random.default_rng(seed).normal(0, level, (int(seconds * FS), 2)).astype("float32")


@pytest.fixture
def song(tmp_path):
    """Two bars of two samplers at 120 BPM: a kick on each beat and three long keys."""
    base = tmp_path / "base.flp"
    base.write_bytes(template(version=NEW, sampler=True, inserts=4, clips=0))
    for name in ("kick", "keys"):
        save(tmp_path / f"{name}.wav", noise(0.2))
    out = tmp_path / "song.flp"
    flp.build_from_score(
        base,
        {
            "tempo": 120,
            "time_unit": "beats",
            "channels": [
                {
                    "name": "Kick",
                    "kind": "sampler",
                    "sample": str(tmp_path / "kick.wav"),
                    "insert": 1,
                    "events": [[i, 1, 36, 110] for i in range(8)],
                },
                {
                    "name": "Keys",
                    "kind": "sampler",
                    "sample": str(tmp_path / "keys.wav"),
                    "insert": 2,
                    "events": [[4, 1.5, 60 + p, 85] for p in (0, 4, 7)],
                },
            ],
        },
        out,
    )
    return out


# ---- loops


def test_a_loop_is_the_second_time_round(tmp_path):
    """The song played twice sounds, from its second start on, like its loop."""
    bar, ring = noise(1.0, seed=2), noise(1.7, 0.05, seed=3)  # it rings for longer than it plays
    played = np.zeros((FS * 5, 2), "float32")
    for start in range(3):
        played[start * FS : start * FS + FS] += bar
        end = (start + 1) * FS
        played[end : end + len(ring)] += ring[: len(played) - end]
    once = save(tmp_path / "song.wav", np.concatenate([bar, ring]), "FLOAT")
    (made,) = finish.fold([once], 1.0, tmp_path / "out")
    loop, rate = sf.read(made["audio"], dtype="float32")
    assert (len(loop), rate, made["samples"]) == (FS, FS, FS) and "gain_db" not in made
    assert np.abs(loop - played[2 * FS : 3 * FS]).max() < 1e-6
    assert made["folded_s"] == 1.7 and sf.info(made["audio"]).subtype == "FLOAT"


def test_loops_of_stems_are_turned_down_together(tmp_path):
    a = save(tmp_path / "mix.wav", np.full(FS + 100, 0.6))
    b = save(tmp_path / "stem.wav", np.full(FS + 100, 0.2))
    mix, stem = finish.fold([a, b], 1.0, tmp_path / "out")
    assert mix["gain_db"] == stem["gain_db"] == pytest.approx(20 * np.log10(0.999 / 1.2), abs=0.01)
    got = sf.read(stem["audio"])[0]
    assert got[50, 0] == pytest.approx(0.4 * 0.999 / 1.2, abs=1e-4)


def test_a_file_that_ends_early_is_filled_up(tmp_path):
    short = save(tmp_path / "s.wav", noise(0.5))
    (made,) = finish.fold([short], 1.25, tmp_path)
    assert made["samples"] == sf.info(made["audio"]).frames == round(1.25 * FS)
    assert made["folded_s"] == 0


def test_a_song_repeats_at_its_bar_line_or_its_end_marker(song):
    p = Flp.open(song)
    assert p.loop_end() == 8 * p.ppq and p.song_seconds() == pytest.approx(4.0, abs=0.01)
    p.set_end_marker(6 * p.ppq, create=True)
    assert p.loop_end() == 6 * p.ppq
    p.set_song_mode(False)
    assert p.loop_end() == 0


def fake_fl(monkeypatch, sound, seen=None):
    """`render.render` that plays `sound` through the limiter of the project's master."""

    def rendered(project, fmt="wav", *, out_dir=None, split_mixer=False, **how):
        p = Flp.open(project)
        chain = graft.slots(p, 0)
        x = sound.astype("float64")
        for _, block in chain:
            state = next(e.data for e in block if e.id == flp.PLUGIN_PARAMS)
            if graft.plugin_name(block) == flp.EQ2_NAME:
                v = struct.unpack_from("<36i", state)
                for n in range(7):
                    if v[1 + n]:
                        hz = 20 * 1000 ** (v[8 + n] / 65536)
                        kind = {5: "low_shelf", 7: "high_shelf"}.get(v[22 + n])
                        band = {"hz": hz, "octaves": 0.1 + 4.9 * v[15 + n] / 65536}
                        band |= {"type": kind} if kind else {}
                        x = signal.sosfilt([finish._filter(band, v[1 + n] / 100, FS)], x, axis=0)
            if graft.plugin_name(block) == flp.LIMITER_NAME:
                knobs = flp.EFFECT_KNOBS["limiter"][1]
                raw = struct.unpack_from("<4i", state)
                gain = 10 ** (knobs["gain_db"].natural(raw[1]) / 20)
                top = 10 ** (knobs["ceiling_db"].natural(raw[3]) / 20)
                x = np.clip(x * gain, -top, top)
                bend, size = 10 ** (knobs["soft_db"].natural(raw[2]) / 20), np.abs(x)
                if bend < 0.999:  # as measured: toward 0 dBFS, after the limiting
                    bent = bend + (1 - bend) * (1 - np.exp((bend - size) / (1 - bend)))
                    x = np.where(size > bend, np.sign(x) * bent, x)
        if seen is not None:
            seen.append([graft.plugin_name(b) for _, b in chain])
        folder = Path(out_dir or Path(project).parent / "render")
        name = Path(project).stem
        made = {"audio": str(save(folder / f"{name}.wav", x, "FLOAT")), "fmt": fmt}
        if split_mixer:
            made["stems"] = [str(save(folder / f"{name}_{s}.wav", x / 2)) for s in ("Kick", "Keys")]
        return made

    monkeypatch.setattr(render, "render", rendered)


# ---- mastering


@pytest.mark.parametrize("target", [-20.0, -9.0])
def test_a_project_is_mastered_to_its_target(song, monkeypatch, tmp_path, target):
    before, seen = song.read_bytes(), []
    fake_fl(monkeypatch, noise(4, 0.08), seen)
    out = finish.master(song, target, -1.0, out_dir=tmp_path / "out")
    assert out["reached"] and abs(out["final"]["lufs_i"] - target) <= 0.6
    assert out["final"]["true_peak_db"] <= -0.9 and len(out["passes"]) <= 4
    assert seen[-1] == [flp.LIMITER_NAME] and song.read_bytes() == before
    assert sorted(f.name for f in (tmp_path / "out").iterdir()) == [
        "song master.flp",
        "song master.wav",
    ]
    assert audio.report(out["audio"])["lufs_i"] == out["final"]["lufs_i"]


def test_a_mix_with_high_peaks_gets_its_peaks_rounded_off(song, monkeypatch, tmp_path):
    spiky = noise(4, 0.05)
    spiky[:: FS // 8] = 0.7
    fake_fl(monkeypatch, spiky)
    calm = finish.master(song, -20.0, out_dir=tmp_path / "calm")
    assert calm["reached"] and not any("soft_db" in p for p in calm["passes"])
    loud = finish.master(song, -9.0, out_dir=tmp_path / "loud")
    assert loud["reached"] and loud["final"]["true_peak_db"] <= -0.9
    assert ["soft_db" in p for p in loud["passes"][:2]] == [False, True]
    assert any("saturation" in n for n in loud["notes"])
    state = next(e.data for e in graft.slots(Flp.open(loud["project"]), 0)[-1][1]
                 if e.id == flp.PLUGIN_PARAMS)  # fmt: skip
    for bank in (4, 76):
        raw = struct.unpack_from("<i", state, bank + 4)[0]
        assert raw == round(flp.limiter_ceiling(loud["passes"][-1]["soft_db"])) < 601


def test_no_render_is_made_twice_when_the_limiters_gain_ends(song, monkeypatch, tmp_path):
    x = noise(6, 0.004)
    x[::FS] = 0.5  # a peak a second, far over the rest
    fake_fl(monkeypatch, x)
    out = finish.master(song, -8, out_dir=tmp_path / "out")
    made = [(p["gain_db"], p["ceiling_db"], p.get("soft_db")) for p in out["passes"]]
    assert made[-1][0] == 18 and len(set(made)) == len(made) and not out["reached"]
    assert any("ends at 18 dB" in n for n in out["notes"])


def test_a_mix_that_is_too_hot_for_a_limiter_is_named(song, monkeypatch, tmp_path):
    fake_fl(monkeypatch, noise(4, 0.3))
    out = finish.master(song, -4.0, out_dir=tmp_path / "hot")
    assert any("over the ceiling before any gain" in n for n in out["notes"])
    # none of its passes is what was asked for, but the quiet one is not the best of them
    assert out["final"]["lufs_i"] >= max(p["lufs"] for p in out["passes"]) - 1.5


def test_the_ceiling_before_the_saturation_is_what_fl_renders():
    # (soft, ceiling before it, highest sample of a render), the limiter lets 0.22 dB less through
    for soft, before, heard in ((600, 1.0, -1.56), (800, -0.2, -1.23), (400, 2.0, -1.88)):
        soft_db = flp.EFFECT_KNOBS["limiter"][1]["soft_db"].natural(soft)
        got = flp.limiter_ceiling_before(heard, soft_db) + 0.22
        assert got == pytest.approx(before, abs=0.1)
    assert flp.limiter_ceiling_before(-12, -6.6) == pytest.approx(-12)


def test_the_projects_own_limiter_is_used(song, monkeypatch, tmp_path):
    p = Flp.open(song)
    p.set_insert_compressor(0, threshold_db=-10, ratio=2)
    bank = bytearray(sidechain.state())
    struct.pack_into("<i", bank, 4, round(flp.limiter_gain(5)))
    p.set_insert_effect(0, flp.LIMITER_NAME, bytes(bank))
    song.write_bytes(p.dumps())
    seen = []
    fake_fl(monkeypatch, noise(4, 0.08), seen)
    out = finish.master(song, -14.0, out_dir=tmp_path / "out")
    assert out["passes"][0]["gain_db"] == pytest.approx(5, abs=0.02) and out["reached"]
    assert {tuple(s) for s in seen} == {(flp.COMP_NAME, flp.LIMITER_NAME)}


def test_an_eq_brings_the_tone_near_the_reference(song, monkeypatch, tmp_path):
    """The EQ goes before the project's own limiter, which moves on by one slot."""
    p = Flp.open(song)
    p.set_insert_effect(0, flp.LIMITER_NAME, sidechain.state())
    p.patch_init_events({(0, flp.SLOT_MIX): 9600}, slot=0)
    song.write_bytes(p.dumps())
    dull = noise(6, 0.05)
    bright = signal.sosfilt(
        [finish._filter({"hz": 9000, "type": "high_shelf"}, 4, FS)], dull, axis=0
    )
    ref = save(tmp_path / "ref.wav", bright * 2)
    seen = []
    fake_fl(monkeypatch, dull, seen)
    out = finish.master(song, -16.0, reference=ref, out_dir=tmp_path / "out")
    apart = [turn["tone_apart_db"] for turn in out["passes"]]
    assert apart[0] > 1.0 and apart[-1] < 0.5 and out["reached"]
    top = max(out["eq"], key=lambda b: b["db"])
    assert top["hz"] == 10000 and 2.5 <= top["db"] <= 4
    assert seen[0] == [flp.LIMITER_NAME] and seen[-1] == [flp.EQ2_NAME, flp.LIMITER_NAME]
    levels = graft._slot_levels(Flp.open(out["project"]))
    assert levels[0, 0, flp.SLOT_MIX] == 12800 and levels[0, 1, flp.SLOT_MIX] == 9600


def test_a_master_without_room_for_a_limiter_says_so(song, monkeypatch):
    p = Flp.open(song)
    slots = len(p.free_slots(0))
    for n in range(slots):
        p.set_insert_effect(0, f"Effect {n}", b"x")
    song.write_bytes(p.dumps())
    fake_fl(monkeypatch, noise(2))
    with pytest.raises(FlpError, match=f"last effect slot of the master holds Effect {slots - 1}"):
        finish.master(song, -14.0)


def test_a_silent_project_is_no_master(song, monkeypatch, tmp_path):
    fake_fl(monkeypatch, np.zeros((FS, 2)))
    with pytest.raises(ValueError, match="the render is silent"):
        finish.master(song, -14.0, out_dir=tmp_path / "out")
    assert not list((tmp_path / "out").iterdir())


def test_the_eq_sections_are_the_bells_and_shelves_they_should_be():
    def at(band, db, *hz):
        _, h = signal.sosfreqz([finish._filter(band, db, 48000)], np.array(hz), fs=48000)
        return [round(float(v), 1) for v in 20 * np.log10(np.abs(h))]

    assert at({"hz": 1000, "octaves": 2}, 6, 20, 500, 1000, 2000) == [0, 3.0, 6.0, 3.0]
    assert at({"hz": 100, "type": "low_shelf"}, -4, 20, 100, 5000) == [-4.0, -2.0, 0.0]
    assert at({"hz": 5000, "type": "high_shelf"}, 4, 100, 5000, 20000) == [0.0, 2.0, 4.0]


# ---- the files of a delivery


def test_a_song_whose_clips_are_all_muted_says_so(song, tmp_path):
    p = Flp.open(song)
    clips = next(e for e in p.events if e.id == flp.PLAYLIST)
    data, size = bytearray(clips.data), p._record_size(clips.data)
    for at in range(flp.CLIP_FLAGS_AT, len(data), size):
        struct.pack_into("<H", data, at, flp.CLIP_MUTED | flp.CLIP_PLAYS)
    clips.data, clips.raw = bytes(data), None
    song.write_bytes(p.dumps())
    with pytest.raises(ValueError, match="playlist clips are muted and stay silent"):
        deliver.song_midi(song, tmp_path / "song.mid")


def test_a_song_becomes_midi_without_fl(song, tmp_path):
    p = Flp.open(song)
    p.set_tempo_map([(0, 120.0), (4 * p.ppq, 90.0)])
    p.add_marker(4 * p.ppq, "Drop")
    song.write_bytes(p.dumps())
    out = deliver.song_midi(song, tmp_path / "song.mid")
    assert out["tracks"] == {"Kick": 8, "Keys": 3}
    mid = mido.MidiFile(out["midi"])
    assert [t.name for t in mid.tracks[1:]] == ["Kick", "Keys"] and mid.ticks_per_beat == p.ppq
    kinds = [m.type for m in mid.tracks[0]]
    assert kinds.count("set_tempo") == 2 and "time_signature" in kinds and "marker" in kinds
    at, hits = 0, []
    for m in mid.tracks[2]:
        at += m.time
        if m.type == "note_on":
            hits.append((at, m.note, m.velocity))
    assert hits == [(4 * p.ppq, k, 85) for k in (60, 64, 67)]
    assert mid.length == pytest.approx(2 + 4 * 60 / 90, abs=0.01)


def test_midi_has_what_the_playlist_plays(song):
    """A clip that is cut plays part of its pattern, a muted one and an off channel nothing."""
    p = Flp.open(song)
    both = p.song_notes()
    assert sorted(map(len, both.values())) == [3, 8]
    data = next(e for e in p.events if e.id == flp.PLAYLIST)
    cut = bytearray(data.data)
    size = p._record_size(data.data)
    for at in range(0, len(cut), size):  # three beats of each, from the second on
        struct.pack_into("<I", cut, at + 8, 3 * p.ppq)
        struct.pack_into("<i", cut, at + 24, p.ppq)
    data.data, data.raw = bytes(cut), None
    kick = next(iid for iid, rows in both.items() if len(rows) == 8)
    assert [note[:2] for note in p.song_notes()[kick]] == [(n * p.ppq, p.ppq) for n in range(3)]
    p.set_channel_enabled(kick, False)
    assert kick not in p.song_notes()
    flags = struct.unpack_from("<H", cut, flp.CLIP_FLAGS_AT)[0]
    for at in range(0, len(cut), size):
        struct.pack_into("<H", cut, at + flp.CLIP_FLAGS_AT, flags | flp.CLIP_MUTED)
    data.data = bytes(cut)
    assert p.song_notes() == {}


def test_a_package_holds_the_samples_under_names_of_their_own(song, tmp_path):
    p = Flp.open(song)
    other = save(tmp_path / "b" / "KICK.wav", noise(0.3, seed=9))
    events = [ev for _, ev, file in p._files() if file.endswith("keys.wav")]
    p._set_file(events[0], str(other))
    song.write_bytes(p.dumps())
    out = deliver.project_zip(song, tmp_path / "song.zip")
    assert out["files"] == 2 and "missing" not in out
    with zipfile.ZipFile(out["zip"]) as package:
        names = package.namelist()
        assert sorted(names) == ["kick-2.wav", "kick.wav", "song.flp"]
        assert package.read("kick-2.wav") == other.read_bytes()
        inside = Flp.parse(package.read("song.flp"))
    assert {file for _, _, file in inside._files()} == {"kick.wav", "KICK-2.wav"}
    (tmp_path / "kick.wav").unlink()
    other.unlink()
    gone = deliver.project_zip(song, tmp_path / "song2.zip")
    assert gone["files"] == 0 and gone["missing"] == [str(tmp_path / "kick.wav"), str(other)]


def test_a_delivery_has_everything_and_its_checksums(song, monkeypatch, tmp_path):
    fake_fl(monkeypatch, noise(4.5, 0.05))
    out = deliver.pack(song, tmp_path / "out", deliver.PARTS, target=-16.0)
    folder = Path(out["dir"])
    there = {f.relative_to(folder).as_posix() for f in folder.rglob("*") if f.is_file()}
    assert there == {*out["contents"], "SHA256SUMS.txt"}
    assert {"song.wav", "song.flac", "song.mp3", "song.mid", "song project.zip"} <= there
    assert {"Stems/song_Kick.wav", "Loop/song loop.wav", "Loop/song_Kick loop.wav"} <= there
    assert "Master/song master.flp" in there and "Stems/song.wav" not in there
    assert out["master"]["reached"] and out["loop"]["bars"] == 2
    assert out["files"]["flac"]["lufs_i"] == out["files"]["wav"]["lufs_i"]
    for line in (folder / "SHA256SUMS.txt").read_text().splitlines():
        digest, name = line.split("  ", 1)
        assert len(digest) == 64 and (folder / name).is_file()
    assert json.loads((folder / "measurements.json").read_text())["files"]["mp3"]["dur_s"] > 4


# ---- the copy FL renders


def test_a_render_finds_the_samples_that_moved_with_the_project(song, tmp_path):
    moved = tmp_path / "moved"
    save(moved / "Samples" / "kick.wav", noise(0.1))
    p = Flp.open(song)
    for _, ev, file in list(p._files()):
        p._set_file(ev, "Q:\\gone\\" + Path(file).name)
    (moved / "song.flp").write_bytes(p.dumps())
    assert render._copy(moved / "song.flp", tmp_path / "copy", False)
    files = {file for _, _, file in Flp.open(tmp_path / "copy" / "song.flp")._files()}
    assert files == {str(moved / "Samples" / "kick.wav"), "Q:\\gone\\keys.wav"}
    assert not render._copy(song, tmp_path / "none", False)  # nothing to change


def test_a_bank_that_is_not_heard_is_not_loaded(song, tmp_path):
    p = Flp.open(song)
    s, e = p._channel_spans()[next(c.iid for c in p.channels() if c.name == "Keys")]
    path = b"C:\\banks\\grand.sf2"
    blob = bytes(flp._SF2_HEADER_BYTES) + bytes([len(path)]) + path + b"tail"
    p.events[s:e] = [
        *(ev for ev in p.events[s:e] if ev.id != flp.PLUGIN_NAME),
        Event(flp.PLUGIN_NAME, flp._utf16("SoundFont Player")),
        Event(flp.PLUGIN_PARAMS, blob),
    ]
    assert p.drop_unheard_banks() == 0
    p.set_channel_enabled(next(c.iid for c in p.channels() if c.name == "Keys"), False)
    song.write_bytes(p.dumps())
    assert render._copy(song, tmp_path / "copy", False)
    lean = Flp.open(tmp_path / "copy" / "song.flp")
    assert not any(file.endswith(".sf2") for _, _, file in lean._files())
    assert any(ev.data.endswith(b"\x00tail") for ev in lean.events if ev.id == flp.PLUGIN_PARAMS)


@pytest.mark.parametrize(("ends", "split"), [("well", True), ("slow", False)])
def test_a_plugin_that_loads_late_gets_a_lead_in(song, tmp_path, ends, split):
    p = Flp.open(song)
    s, _ = p._channel_spans()[next(c.iid for c in p.channels() if c.name == "Keys")]
    p.events.insert(s + 1, Event(flp.PLUGIN_NAME, flp._utf16("FL Keys")))
    p.set_end_marker(8 * p.ppq)
    song.write_bytes(p.dumps())
    clock = iter(range(10_000))

    class Done:
        def poll(self):
            if ends == "slow":
                raise render.TooSlow("other", 30)
            return 0

    def fl(cmd):  # plays each project: silence up to the first clip, then a tone
        source, out = (Path(cmd.split(f'/{x}"')[1].split('"')[0]) for x in "FO")
        for file in source.glob("*.flp"):
            made = Flp.open(file)
            begins = min(i["position"] for i in made.playlist_items()) / made.ppq / 2
            assert (begins, made.song_seconds()) == (60.0, 64.0)
            assert flp._end_marker(made.markers())["position"] == 128 * made.ppq
            x = np.concatenate([np.zeros((int(begins * FS), 2)), np.full((4 * FS + 9, 2), 0.25)])
            save(out / f"{file.stem}.flac", x)
        return Done()

    def go():
        return render.render(
            song, "flac", exe=Path("FL64.exe"), popen=fl, sleep=lambda s: None,
            clock=lambda: next(clock), workdir=tmp_path / "w", out_dir=tmp_path / "out",
            split_mixer=split,
        )  # fmt: skip

    if ends == "well":
        assert go()["start_offset_s"] == 0
        assert len(list((tmp_path / "out").glob("*.flac"))) == 3
    else:
        with pytest.raises(render.TooSlow):
            go()
    for file in (tmp_path / "out").glob("*.flac"):
        x, info = sf.read(file), sf.info(file)
        assert len(x[0]) == 4 * FS + 9 and info.subtype == "PCM_24"
        assert np.abs(x[0] - 0.25).max() < 1e-6
    assert min(i["position"] for i in Flp.open(song).playlist_items()) == 0  # the user's own


# ---- the tool


@pytest.mark.anyio
async def test_the_audio_tool_finishes_a_project(song, monkeypatch, tmp_path):
    fake_fl(monkeypatch, noise(4.5, 0.05))
    monkeypatch.setattr(server, "bridge", server.Bridge("__offline__"))
    monkeypatch.setattr(render, "find_fl", lambda: Path("FL64.exe"))
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    call = {"action": "render", "project": str(song), "out_dir": str(tmp_path / "out")}
    out = json.loads(await server.fl_audio(**call, ops="loop"))
    assert out["file"].endswith("song loop.wav") and out["render"]["loop"]["bars"] == 2
    out = json.loads(await server.fl_audio(**call, ops="pack midi", target=-16))
    assert "song.mid" in out["pack"]["contents"]
    mid = json.loads(await server.fl_audio(**call, fmt="mid"))["render"]
    zipped = json.loads(await server.fl_audio(**call, fmt="zip"))["render"]
    assert Path(mid["midi"]).is_file() and Path(zipped["zip"]).is_file()
    done = json.loads(await server.fl_audio("master", project=str(song), target=-18))
    assert done["reached"] and Path(done["project"]).is_file()
    mine = tmp_path / "mine" / "song.wav"
    save(mine, noise(1))
    was = mine.read_bytes()
    with pytest.raises(server.ToolError, match="is there already and stays"):
        await server.fl_audio("render", project=str(song), out_dir=str(mine.parent))
    assert mine.read_bytes() == was
    for ops, said in (("lop", "not lop"), ("loop midi", "ops='pack loop midi'")):
        with pytest.raises(server.ToolError, match=said):
            await server.fl_audio(**call, ops=ops)
    with pytest.raises(server.ToolError, match="an MP3 has silence at both ends"):
        await server.fl_audio(**call, ops="loop", fmt="mp3")


def test_a_delivery_of_a_high_rate_has_an_mp3_without_ffmpeg(song, monkeypatch, tmp_path):
    import shutil

    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a: None if name == "ffmpeg" else which(name))
    sf.write(tmp_path / "high.wav", noise(4, 0.05), 88200)

    def rendered(project, fmt="wav", *, out_dir=None, **how):
        made = Path(out_dir) / "song.wav"
        made.write_bytes((tmp_path / "high.wav").read_bytes())
        return {"audio": str(made), "fmt": fmt}

    monkeypatch.setattr(render, "render", rendered)
    out = deliver.pack(song, tmp_path / "out")
    assert "song.mp3" in out["contents"]
    assert sf.info(Path(out["dir"]) / "song.mp3").samplerate == 44100


def test_a_delivery_that_fails_leaves_no_half_folder(song, monkeypatch, tmp_path):
    fake_fl(monkeypatch, noise(4, 0.08))

    def full(*args, **kwargs):
        raise ValueError("No space left on device")

    monkeypatch.setattr(audio, "report", full)
    with pytest.raises(ValueError, match="No space"):
        deliver.pack(song, tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []


def test_a_loop_part_without_a_loop_is_refused_before_the_render(song, monkeypatch, tmp_path):
    pattern = tmp_path / "pattern.flp"
    project = Flp.open(song)
    project.set_song_mode(False)
    pattern.write_bytes(project.dumps())

    def started(*args, **kwargs):
        raise AssertionError("no render may start for a loop that cannot be made")

    monkeypatch.setattr(render, "render", started)
    with pytest.raises(ValueError, match="no loop"):
        deliver.pack(pattern, tmp_path / "out", ("loop",))
    assert not (tmp_path / "out").exists() or list((tmp_path / "out").iterdir()) == []


def test_only_the_best_pass_is_kept_on_disk_while_mastering(song, monkeypatch, tmp_path):
    fake_fl(monkeypatch, noise(4, 0.3))
    rendered, counts = render.render, []

    def counted(project, fmt="wav", *, out_dir=None, **how):
        counts.append(len(list(Path(out_dir).glob("*.wav"))) if out_dir else 0)
        return rendered(project, fmt, out_dir=out_dir, **how)

    monkeypatch.setattr(render, "render", counted)
    out = finish.master(song, -12.0, out_dir=tmp_path / "out")
    assert len(out["passes"]) >= 2 and max(counts) <= 1
    assert Path(out["audio"]).is_file() and out["final"]["lufs_i"] is not None
