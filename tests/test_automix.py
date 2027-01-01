"""The mix of a saved project: levels by role, cuts, and what the answer says about them."""

import json
import math
import re
from pathlib import Path

import pytest

from fl_mcp import audio, automix, flp, graft, render, server
from fl_mcp.flp import Flp
from fl_mcp.music.genres import CREST, peak_shift
from tests.flpgen import template

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
signal = pytest.importorskip("scipy.signal")

FS = 44100
PARTS = {  # name, insert, what it plays, its peak
    "Kick": (1, lambda t: np.sin(2 * np.pi * 55 * t) * np.exp(-8 * (t % 0.5)), 0.05),
    "Lead": (2, lambda t: signal.sawtooth(2 * np.pi * 440 * t), 0.4),
    "Pad": (3, lambda t: signal.sawtooth(2 * np.pi * 220 * t, 0.5), 0.25),
    "Zzz": (4, lambda t: np.sin(2 * np.pi * 1000 * t), 0.02),
}


@pytest.fixture
def song(tmp_path):
    base = tmp_path / "base.flp"
    base.write_bytes(template(version="25.2.5.5319", sampler=True, inserts=6, clips=0))
    sf.write(tmp_path / "s.wav", np.zeros((FS, 2)), FS)
    channel = {"kind": "sampler", "sample": str(tmp_path / "s.wav"), "events": [[0, 4, 60, 100]]}
    channels = [{"name": name, "insert": n, **channel} for name, (n, *_) in PARTS.items()]
    out = tmp_path / "song.flp"
    score = {"tempo": 120, "time_unit": "beats", "channels": channels}
    flp.build_from_score(base, {**score, "inserts": {"2": {"gain_db": -3}}}, out)
    return out


@pytest.fixture
def renders(monkeypatch):
    """Renders that follow the faders and the EQ of the project they are given."""
    seen = []

    def rendered(project, fmt="wav", *, out_dir=None, split_mixer=False, only=None, **how):
        song = Flp.open(project)
        t = np.arange(4 * FS) / FS
        folder = Path(out_dir)
        folder.mkdir(parents=True, exist_ok=True)
        stems, whole = [], np.zeros(len(t))
        faders = {}
        for insert, name in render.stem_names(song, Path(project).stem).items():
            _, sound, peak = PARTS[name.rpartition("_")[2]]
            fader = automix._fader_db(song, insert)
            x = sound(t) * peak * 10 ** (fader / 20)
            for _, block in graft.slots(song, insert):
                if graft.plugin_name(block) == flp.EQ2_NAME:
                    x = x * 0.8
            whole += x  # the whole song is rendered whatever `only` is
            if only is not None and insert not in only:
                continue
            faders[insert] = fader
            stems.append(folder / f"{name}.wav")
            sf.write(stems[-1], np.stack([x, x], 1), FS, subtype="FLOAT")
        sf.write(folder / f"{Path(project).stem}.wav", np.stack([whole] * 2, 1), FS, "FLOAT")
        seen.append(faders)
        made = {"audio": str(folder / f"{Path(project).stem}.wav"), "fmt": fmt}
        return {**made, "stems": [str(s) for s in stems]}

    monkeypatch.setattr(render, "render", rendered)
    return seen


def _goal(role, name):
    """The level of a role for a part that is as spiky as the one of that name here, lowered for
    the kick, which is too quiet for its fader."""
    t = np.arange(4 * FS) / FS
    x = PARTS[name][1](t).astype("float32")
    crest = audio.crest(np.stack([x, x], 1), FS)
    return automix.levels()[role] + peak_shift(crest - CREST[role]) - automix.GIVES


def test_every_track_comes_to_the_level_of_its_role(song, renders, tmp_path):
    before = song.read_bytes()
    out = automix.mix(song, wishes="nocuts", out_dir=tmp_path / "out")
    rows = {row[1]: dict(zip(out["cols"], row, strict=True)) for row in out["rows"]}
    assert song.read_bytes() == before and len(renders) == 3
    for name, role in (("Lead", "lead"), ("Pad", "pad")):
        goal = _goal(role, name)  # a saw wave has no peaks: it is loud at a low level
        assert goal < automix.levels()[role] - automix.GIVES - 2
        assert rows[name]["role"] == role
        assert rows[name]["target_db"] == pytest.approx(goal, abs=0.1)
        assert rows[name]["after_db"] == pytest.approx(goal, abs=automix.CLOSE)
    assert rows["Lead"]["before_db"] == pytest.approx(20 * math.log10(0.4) - 3, abs=0.2)
    # the kick is too quiet for its fader, the last one says nothing about its role
    assert rows["Kick"]["fader_db"] == automix.HIGHEST
    assert any(n.startswith("Kick is too quiet") and "6 dB lower" in n for n in out["notes"])
    assert rows["Zzz"]["fader_db"] == -6 and rows["Zzz"]["target_db"] is None
    assert any(re.match(r"Kick is \d+ dB under its level", n) for n in out["notes"])
    assert any("ops='mix 4=-14'" in n for n in out["notes"])
    made = Flp.open(out["project"])
    assert automix._fader_db(made, 3) == pytest.approx(rows["Pad"]["fader_db"], abs=0.1)
    assert Path(out["audio"]).is_file() and out["mix"]["lufs_i"] < 0
    assert sorted(f.name for f in (tmp_path / "out").iterdir()) == [
        "song mixed.flp",
        "song mixed.wav",
    ]


def test_a_tune_that_is_mostly_hiss_is_named(song, renders, tmp_path, monkeypatch):
    quiet = automix.mix(song, wishes="nocuts", out_dir=tmp_path / "out")
    assert not any("over 12 kHz" in n for n in quiet["notes"])
    saw = PARTS["Lead"][1]
    monkeypatch.setitem(
        PARTS, "Lead", (2, lambda t: 0.4 * saw(t) + 0.6 * np.sin(2 * np.pi * 14500 * t), 0.4)
    )
    out = automix.mix(song, wishes="nocuts", out_dir=tmp_path / "out")
    assert [n for n in out["notes"] if n.startswith("Lead: ") and "over 12 kHz" in n]


def test_the_tune_steps_back_for_a_voice():
    alone, sung = automix.levels("drill"), automix.levels("drill", sung=True)
    assert alone["lead"] == sung["lead"] + 3 and alone["chords"] == sung["chords"] + 3
    assert sung["vocal"] == sung["kick"] == alone["kick"] > sung["lead"]


def test_levels_can_be_given_and_headroom_is_kept(song, renders, tmp_path):
    out = automix.mix(song, wishes="nocuts 2=-1 3=-1 4=-30", out_dir=tmp_path)
    rows = {row[1]: row for row in out["rows"]}
    after = out["cols"].index("after_db")
    assert rows["Lead"][after] < -5 and rows["Lead"][after] == pytest.approx(rows["Pad"][after], 1)
    assert automix._peak_db(out["audio"]) <= automix.HEADROOM + 0.1
    lowered = [n for n in out["notes"] if "wished -1.0 dB, reached" in n and "Lead" in n]
    assert lowered and "headroom lowered it" in lowered[0]
    with pytest.raises(ValueError, match="no channel that plays goes to mixer track 9"):
        automix.mix(song, wishes="9=-6", out_dir=tmp_path)


def test_what_fills_makes_room_for_what_leads(song, renders, tmp_path, monkeypatch):
    def matrix(stems):
        names = [Path(s).stem for s in stems]
        lead, pad = (next(n for n in names if n.endswith(k)) for k in ("Lead", "Pad"))
        cut = {"hz": 900, "db": -3, "q": 1, "octaves": 1.0}
        moves = [{"stem": pad, "for": lead, **cut}, {"stem": lead, "for": pad, **cut}]
        return {"masking_index": 30.0, "moves": moves}

    left = iter([26.0, 26.5, 29.0])
    monkeypatch.setattr(automix.masking, "matrix", matrix)
    monkeypatch.setattr(automix.masking, "index", lambda files: next(left))
    out = automix.mix(song, out_dir=tmp_path)
    assert out["cuts"] == [
        {"track": 3, "name": "Pad", "bands": [{"hz": 900, "db": -3, "octaves": 1.0}]}
    ]
    made = Flp.open(out["project"])
    assert [graft.plugin_name(b) for _, b in graft.slots(made, 3)] == [flp.EQ2_NAME]
    assert not graft.slots(made, 2)
    assert out["masking_index"] == {"balanced": 30, "with_cuts": 26.5, "basis": "predicted"}
    rows = {row[1]: row for row in out["rows"]}
    assert rows["Pad"][5] == pytest.approx(_goal("pad", "Pad"), abs=automix.CLOSE)
    out = automix.mix(song, out_dir=tmp_path / "again")  # a cut that wins one point is not made
    assert "cuts" not in out and any("none were made" in n for n in out["notes"])


def test_a_fader_that_moves_by_itself_is_left(song, renders, tmp_path):
    lanes = [{"target": "insert:3:vol", "points": [[0, -6], [4, 0]]}]
    base = tmp_path / "base.flp"
    channel = {"kind": "sampler", "sample": str(tmp_path / "s.wav"), "events": [[0, 4, 60, 100]]}
    flp.build_from_score(
        base,
        {
            "tempo": 120,
            "time_unit": "beats",
            "channels": [{"name": "Pad", "insert": 3, **channel}],
            "automation": lanes,
        },
        tmp_path / "moving.flp",
    )
    out = automix.mix(tmp_path / "moving.flp", out_dir=tmp_path)
    assert out["rows"][0][6] == 0 and any("fader is automated" in n for n in out["notes"])


@pytest.mark.anyio
async def test_the_master_action_mixes(song, renders, tmp_path):
    made = await server.fl_audio(
        "master", project=str(song), ops="mix nocuts 2=-12", out_dir=str(tmp_path / "out")
    )
    out = json.loads(made)
    assert out["project"].endswith("song mixed.flp") and "master" not in out
    assert out["rows"][1][3] == -12
    with pytest.raises(server.ToolError, match="master knows ops='mix'"):
        await server.fl_audio("master", project=str(song), ops="balance")


def test_a_mix_renders_only_the_stems_that_change(song, renders, tmp_path):
    out = automix.mix(song, out_dir=tmp_path / "out")
    counts = [len(faders) for faders in renders]  # stems that the fake FL rendered in each start
    assert counts[0] == 4 and out["stem_renders"] == counts
    assert all(n < 4 for n in counts[1:]) and sum(counts) < 4 * len(counts)
    assert "all stems rendered again" not in out["prediction"]
    assert [row[-1] for row in out["rows"]] == [False, False, False, True]  # Zzz: the canary


def test_a_canary_that_is_off_renders_all_stems_again(song, renders, tmp_path, monkeypatch):
    rendered = render.render
    only_calls = []

    def loud_canary(project, fmt="wav", **how):
        made = rendered(project, fmt, **how)
        only_calls.append(how.get("only"))
        if how.get("only"):  # the stems asked for come out 6 dB louder than their faders say
            for path in made["stems"]:
                x, fs = audio.load(path)
                sf.write(path, x * 2, fs, subtype="FLOAT")
        return made

    monkeypatch.setattr(render, "render", loud_canary)
    out = automix.mix(song, out_dir=tmp_path / "out")
    assert "all stems rendered again" in out["prediction"]
    assert only_calls[-1] is None and any(n.startswith("Lead is") or "prediction is off" in n
                                         for n in out["notes"])  # fmt: skip


def test_the_level_of_a_stem_at_full_scale_is_read(tmp_path):
    sf.write(tmp_path / "x.wav", np.ones((FS, 2)), FS, subtype="FLOAT")
    assert automix._peak_db(tmp_path / "x.wav") == 0


def test_a_stem_that_fl_did_not_write_is_named(song, renders, tmp_path, monkeypatch):
    rendered = render.render

    def without(project, fmt="wav", **how):
        made = rendered(project, fmt, **how)
        lost = "_Pad" if how.get("only") is None else "_Zzz"  # Zzz is the canary
        return {**made, "stems": [s for s in made["stems"] if lost not in s]}

    monkeypatch.setattr(render, "render", without)
    out = automix.mix(song, out_dir=tmp_path / "out")
    notes = " ".join(out["notes"])
    assert "wrote no stem for Pad: its level was left" in notes
    assert "wrote no stem for Zzz: its last one was used" in notes


def test_a_recording_with_the_name_of_the_mix_is_not_replaced(song, renders, tmp_path):
    (tmp_path / "out").mkdir()
    mine = tmp_path / "out" / "song mixed.wav"
    mine.write_bytes(b"mine")
    out = automix.mix(song, out_dir=tmp_path / "out")
    assert mine.read_bytes() == b"mine" and Path(out["audio"]).name == "song mixed-2.wav"
    assert Path(out["project"]).name == "song mixed-2.flp"


def test_a_send_bus_is_named_and_its_share_is_in_the_whole_mix(song, renders, tmp_path):
    bussed = Flp.open(song)
    bussed._route(3, 5)  # the Pad sends into insert 5, which plays no channel
    (tmp_path / "bus.flp").write_bytes(bussed.dumps())
    out = automix.mix(tmp_path / "bus.flp", out_dir=tmp_path / "out")
    assert out["buses"][0]["insert"] == 5
    text = " ".join(out["notes"])
    assert "their share is in the whole mix, not in the track levels" in text


def test_headroom_is_kept_when_every_track_already_sits_at_its_level(tmp_path, monkeypatch):
    t = np.arange(4 * FS) / FS
    wave = np.sin(2 * np.pi * 110 * t)
    parts = {"Kick": (1, 0.40), "Bass": (2, 0.30), "Lead": (3, 0.25), "Pad": (4, 0.20)}
    roles = {"Kick": "kick", "Bass": "bass", "Lead": "lead", "Pad": "pad"}

    def rendered(project, fmt="wav", *, out_dir=None, split_mixer=False, only=None, **how):
        song = Flp.open(project)
        folder = Path(out_dir)
        folder.mkdir(parents=True, exist_ok=True)
        stems, whole = [], np.zeros(len(t))
        for insert, name in render.stem_names(song, Path(project).stem).items():
            _, amp = parts[name.rpartition("_")[2]]
            fader = automix._fader_db(song, insert)
            x = wave * amp * 10 ** (fader / 20)
            whole += x
            if only is not None and insert not in only:
                continue
            stems.append(folder / f"{name}.wav")
            sf.write(stems[-1], np.stack([x, x], 1), FS, subtype="FLOAT")
        sf.write(folder / f"{Path(project).stem}.wav", np.stack([whole] * 2, 1), FS, "FLOAT")
        made = {"audio": str(folder / f"{Path(project).stem}.wav"), "fmt": fmt}
        return {**made, "stems": [str(s) for s in stems]}

    monkeypatch.setattr(render, "render", rendered)
    base = tmp_path / "base.flp"
    base.write_bytes(template(version="25.2.5.5319", sampler=True, inserts=6, clips=0))
    sf.write(tmp_path / "s.wav", np.zeros((FS, 2)), FS)
    channel = {"kind": "sampler", "sample": str(tmp_path / "s.wav"), "events": [[0, 4, 60, 100]]}
    channels = [{"name": name, "insert": n, **channel} for name, (n, _) in parts.items()]
    song = tmp_path / "song.flp"
    flp.build_from_score(base, {"tempo": 120, "time_unit": "beats", "channels": channels}, song)
    crest = audio.crest(np.stack([wave, wave], 1).astype("float32"), FS)
    levels = {
        roles[name]: 20 * math.log10(amp) - peak_shift(crest - CREST[roles[name]])
        for name, (_, amp) in parts.items()
    }
    monkeypatch.setattr(automix, "levels", lambda genre=None, sung=False: dict(levels))
    out = automix.mix(song, wishes="nocuts", out_dir=tmp_path / "out")
    assert automix._peak_db(out["audio"]) <= automix.HEADROOM + 0.1


def test_a_wish_with_a_plus_sign_is_read(song, renders, tmp_path):
    out = automix.mix(song, wishes="nocuts 3=+2", out_dir=tmp_path / "out")
    rows = {row[1]: dict(zip(out["cols"], row, strict=True)) for row in out["rows"]}
    assert rows["Pad"]["target_db"] == pytest.approx(2.0, abs=0.1)
