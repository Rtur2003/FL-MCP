"""The sound and plugin library: names, measured features, ranking, kits and the plugin database."""

import io
import json
import math
import os
import random
import shutil
import struct
import sys
import wave
from pathlib import Path

import pytest
from mcp import Client

from fl_mcp import atlas, audio, chop, flp, library, produce, server
from fl_mcp.music import compose

pytestmark = pytest.mark.anyio
SR = 44100


def write(path: Path, samples: list[float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(
            b"".join(struct.pack("<h", max(-32767, min(32767, int(v * 32767)))) for v in samples)
        )
    return path


def kick(seconds=0.45, f0=130, f1=45):
    out, phase = [], 0.0
    for i in range(int(SR * seconds)):
        t = i / SR
        f = f1 + (f0 - f1) * math.exp(-t * 25)
        phase += 2 * math.pi * f / SR
        out.append(0.9 * math.sin(phase) * math.exp(-t * 7))
    return out


def noise(seconds, decay, bright=False, seed=1):
    rng = random.Random(seed)
    last, out = 0.0, []
    for i in range(int(SR * seconds)):
        n = rng.uniform(-1, 1)
        v = (n - last) * 0.5 if bright else n
        last = n
        out.append(0.8 * v * math.exp(-i / SR * decay))
    return out


def tone(seconds, hz=220):
    return [0.5 * math.sin(2 * math.pi * hz * i / SR) for i in range(int(SR * seconds))]


@pytest.fixture
def packs(tmp_path, monkeypatch):
    root = tmp_path / "samples"
    write(root / "Drums" / "Kicks" / "Kick Dark 01.wav", kick())
    write(root / "Drums" / "Kicks" / "Kick Long 02.wav", tone(9.0, 60))
    write(root / "Drums" / "Snares" / "Snare Tight 01.wav", noise(0.25, 14, seed=2))
    write(root / "Drums" / "Hats" / "HiHat Closed 03.wav", noise(0.07, 55, bright=True, seed=3))
    write(root / "Drums" / "Hats" / "OpenHat 01.wav", noise(0.6, 7, bright=True, seed=4))
    write(root / "Drums" / "Claps" / "Clap 01.wav", noise(0.3, 12, seed=5))
    write(root / "Loops" / "Drum Loop 120 bpm.wav", tone(4.0, 100))
    write(root / "House Pack" / "BD House.wav", kick(0.5, 150, 50))
    write(root / "House Pack" / "SD House.wav", noise(0.3, 12, seed=6))
    write(root / "House Pack" / "HH House closed.wav", noise(0.08, 50, bright=True, seed=7))
    write(root / "House Pack" / "CP House.wav", noise(0.28, 14, seed=8))
    (root / "readme.txt").write_text("not audio")
    monkeypatch.setenv("FL_MCP_SAMPLES", str(root))
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    fl_user = tmp_path / "home" / "Documents" / "Image-Line" / "FL Studio"
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(fl_user))
    monkeypatch.setattr(atlas, "plugin_folders", list)
    return root


@pytest.mark.parametrize(
    ("path", "role"),
    [
        ("Packs/Drums/Kicks/22in Kick.wav", "kick"),
        ("x/BD_01.wav", "kick"),
        ("x/Snare Tight 3.wav", "snare"),
        ("x/SD House.wav", "snare"),
        ("x/Clap 01.wav", "clap"),
        ("x/HiHat Closed 03.wav", "hat"),
        ("x/HiHatClosed.wav", "hat"),
        ("x/OpenHat 01.wav", "ohat"),
        ("x/Hat Open.wav", "ohat"),
        ("Drums/Hats/Hat 07.wav", "hat"),
        ("x/Rim Shot.wav", "perc"),
        ("x/808 Sub F#.wav", "bass"),
        ("x/Riser Long.wav", "fx"),
        ("x/Pad Warm.wav", "pad"),
        ("x/Drum Loop 120 bpm.wav", "loop"),
        ("Loops/Anything.wav", "loop"),
        ("x/Random Noise Thing.wav", "fx"),
        ("x/Mystery 12.wav", "other"),
        ("Kits/Rock/snare2_oh 02.wav", "snare"),
        ("Kits/Rock/tom1_oh 20.wav", "perc"),
        ("Kits/Rock/hatpedal 06 soft.wav", "hat"),
        ("Kits/Rock/hatopen2 09 medium.wav", "ohat"),
        ("Hi Hats/FPC_OHH_Gi_03.wav", "ohat"),
        ("Dirt-808bd/BD2500.WAV", "kick"),
        ("Dirt-808cy/CY1000.WAV", "cymbal"),
        ("Dirt-808oh/OH50.WAV", "ohat"),
        ("TR-808-Oramics/05.HC.808.wav", "perc"),
        ("TR-808-Oramics/01.CH.808.wav", "hat"),
        ("TR-808-Oramics/09.CY.808.wav", "cymbal"),
        ("TR-808-Oramics/14.SD5.808.wav", "snare"),
        ("TR-808-Oramics/take 3.wav", "other"),
        ("808s/Spinz.wav", "bass"),
        ("x/Bass Drum 1.wav", "kick"),
        ("x/Bass Pick C1.wav", "bass"),
        ("Drums/Cymbals/707 Ride.wav", "cymbal"),
        ("Kits/Groove Bias/ride 1 v1 rr1.wav", "cymbal"),
        ("Legacy/FX/FLS_Glass Break_02.wav", "fx"),
        ("Packs/Loops/DL_Ride Break.wav", "loop"),
        ("Strings Solo/VRZ Full Strings.wav", "other"),
        ("Packs/Vocals/Laurie Webb Baby.wav", "vocal"),
        ("Roland MC-909/Strings C3.wav", "other"),
        ("909/Vox Oh.wav", "vocal"),
        ("808s/808 Ma Boi.wav", "bass"),
        ("TR-808/07.MA.808.wav", "perc"),
        ("Drums/Cymbals/808 Crash.wav", "fx"),
        ("Drums/Percussion/808 Clav.wav", "perc"),
        ("Drum Kit 04/FPC_CowBell_808.wav", "perc"),
        ("808/808 Congas.wav", "perc"),
        ("Kit/808 OH Long.wav", "ohat"),
    ],
)
def test_samples_get_a_role_from_their_name_and_folders(path, role):
    assert library.classify_name(Path(path)) == role


def test_camel_case_and_separators_split_into_words():
    assert library.tokens("HiHat_Closed-03 OH") == ["hi", "hat", "closed", "03", "oh"]
    assert library.tokens("808s") == ["808s"]


def test_features_describe_how_a_sound_behaves(packs):
    k = library.analyze(packs / "Drums" / "Kicks" / "Kick Dark 01.wav")
    h = library.analyze(packs / "Drums" / "Hats" / "HiHat Closed 03.wav")
    assert k["low"] > 0.5 and k["zcr_hz"] < 400 and 0.4 < k["dur"] < 0.5
    assert h["low"] < 0.3 and h["zcr_hz"] > 3500 and h["dur"] < 0.1 and h["decay_ms"] < 100
    assert k["peak_db"] < 0 and h["rms_db"] < h["peak_db"]


def test_features_decide_whether_a_sound_fits_its_role(packs):
    k = library.analyze(packs / "Drums" / "Kicks" / "Kick Dark 01.wav")
    h = library.analyze(packs / "Drums" / "Hats" / "HiHat Closed 03.wav")
    long = library.analyze(packs / "Drums" / "Kicks" / "Kick Long 02.wav")
    assert library.fit("kick", k) > 0.9 and library.fit("hat", h) > 0.9
    assert library.fit("kick", h) < 0.6 and library.fit("hat", k) < 0.6
    assert library.fit("kick", long) < library.fit("kick", k)
    assert library.fit("kick", None) == 0.5 and library.fit("fx", k) == 0.5


def test_a_rim_shot_is_no_snare_and_a_long_closed_hat_is_no_hat(tmp_path):
    """Same pitch, different ring: the decay tells a rim shot from a snare, a short hat from a
    ringing one."""

    def ringing(hz, decay, seconds=0.6):
        return [
            0.8 * math.sin(2 * math.pi * hz * i / SR) * math.exp(-i / SR * decay)
            for i in range(int(SR * seconds))
        ]

    rim = library.analyze(write(tmp_path / "rim.wav", ringing(1800, 80, 0.3)))
    snare = library.analyze(write(tmp_path / "snare.wav", ringing(1800, 12)))
    assert rim["decay_ms"] < 90 < 180 < snare["decay_ms"]
    assert library.fit("snare", snare) == pytest.approx(1.0)
    assert library.fit("snare", rim) < 0.6 < library.fit("snare", snare)
    short = library.analyze(write(tmp_path / "hat.wav", ringing(6000, 60, 0.3)))
    long = library.analyze(write(tmp_path / "ring.wav", ringing(6000, 10)))
    assert library.fit("hat", short) > library.fit("hat", long)


def test_unreadable_audio_has_no_features(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"RIFFnonsense")
    assert library.analyze(bad) is None
    assert library.analyze(tmp_path / "missing.wav") is None
    assert library.analyze(tmp_path / "x.mp3") is None


def ogg_in_wav(path: Path, samples: list[float], padding: int = 0) -> Path:
    """As FL Studio ships its packs: format tag 0x674F, and an Ogg file as the data."""
    np, sf = pytest.importorskip("numpy"), pytest.importorskip("soundfile")
    ogg = io.BytesIO()
    x = np.append(np.array(samples, "float32"), np.zeros(padding, "float32"))
    sf.write(ogg, x, SR, format="OGG", subtype="VORBIS")
    data = ogg.getvalue()
    fmt = struct.pack("<HHIIHHH", 0x674F, 1, SR, 20000, 1, 16, 8) + bytes(8)
    chunks = [(b"fmt ", fmt), (b"fact", struct.pack("<I", len(samples))), (b"data", data)]
    body = b"".join(n + struct.pack("<I", len(d)) + d + bytes(len(d) & 1) for n, d in chunks)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WAVE" + body)
    return path


def test_the_packs_of_fl_studio_are_read(tmp_path):
    plain = library.analyze(write(tmp_path / "a.wav", kick()))
    packed = ogg_in_wav(tmp_path / "b.wav", kick(), padding=20_000)
    found = library.analyze(packed)
    assert found["dur"] == plain["dur"] == 0.45 and found["low"] == plain["low"]
    assert found["decay_ms"] == pytest.approx(plain["decay_ms"], abs=10)
    data, rate = audio.load(packed)
    assert (len(data), rate) == (int(SR * 0.45), SR), "without the padding"
    assert flp._sample_seconds(str(packed)) == pytest.approx(0.45, abs=1e-4)
    chopped = chop.run(packed, "reverse", out_dir=tmp_path)
    assert Path(chopped["audio"]).is_file()


def test_both_ways_to_measure_agree():
    np = pytest.importorskip("numpy")
    for x in (kick(), noise(0.3, 12), noise(0.08, 50, bright=True), tone(0.01), [0.0] * 500, [0.1]):
        fast, slow = library._measure(np.array(x), SR), library._measure_slowly(x, SR)
        assert fast == pytest.approx(slow, abs=1e-6)


def test_a_plain_wav_is_measured_without_soundfile(tmp_path, monkeypatch):
    file = write(tmp_path / "a.wav", kick())
    before = library.analyze(file)
    monkeypatch.setitem(sys.modules, "soundfile", None)
    alone = library.analyze(file)
    assert alone["dur"] == 0.45 and alone == {k: before[k] for k in alone}


def test_scanning_indexes_audio_and_counts_roles(packs):
    out = library.scan()
    assert out["samples"] == 11 and out["roots"] == [str(packs)]
    assert out["by_role"]["kick"] == 3 and out["by_role"]["loop"] == 1
    assert out["truncated"] is False and out["hint"] == ""
    assert library.index_path().is_file()


def test_an_older_index_is_read_with_the_roles_of_now(packs):
    write(packs / "Drums" / "Kits" / "Rock" / "snare2 01.wav", noise(0.2, 14))
    library.scan()
    file = library.index_path()
    index = json.loads(file.read_text(encoding="utf-8"))
    sample = next(s for s in index["samples"] if s["p"].endswith("snare2 01.wav"))
    assert (sample["r"], sample["k"]) == ("snare", "Rock"), "each kit is a pack of its own"
    index["v"], sample["r"], sample["k"] = 1, "other", "Kits"
    file.write_text(json.dumps(index), encoding="utf-8")
    assert "Rock" in {g["k"] for g in library.find("snare")}
    again = json.loads(file.read_text(encoding="utf-8"))
    assert again["v"] == library.VERSION and again["samples"] == library.load()["samples"]


def test_nothing_to_scan_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_SAMPLES", "")
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("HOME", str(tmp_path))
    out = library.scan()
    assert out["samples"] == 0 and "FL_MCP_SAMPLES" in out["hint"]


def test_find_before_scan_says_what_to_do(packs):
    with pytest.raises(ValueError, match="run fl_library action=scan"):
        library.find("kick")


def test_the_real_kick_beats_the_long_file_with_a_kick_name(packs):
    library.scan()
    got = library.find("kick", limit=5)
    assert [Path(g["p"]).name for g in got][:2] in (
        ["Kick Dark 01.wav", "BD House.wav"],
        ["BD House.wav", "Kick Dark 01.wav"],
    )
    assert Path(got[-1]["p"]).name == "Kick Long 02.wav"
    assert got[0]["f"]["low"] > 0.5
    assert (library.paths.data_dir() / "library_features.json").is_file(), "features are cached"


def test_words_in_the_query_and_genre_lift_matching_files(packs):
    library.scan()
    got = library.find("kick", genre="house", limit=3)
    assert Path(got[0]["p"]).name == "BD House.wav"
    named = library.find(None, query="dark", limit=3)
    assert Path(named[0]["p"]).name == "Kick Dark 01.wav"
    assert all(g["r"] not in ("loop", "other") for g in library.find(None, limit=20))


def test_a_query_finds_only_what_has_its_words(packs):
    write(packs / "LoFi Keys" / "Rhodes C4.wav", tone(1.0))
    write(packs / "LoFi Keys" / "Kick Soft.wav", kick())
    library.scan()

    def names(**kwargs):
        return {Path(g["p"]).name for g in library.find(**kwargs)}

    assert names(query="rhodes") == {"Rhodes C4.wav"}, "a file without a role was left out"
    for spelling in ("lofi", "lo-fi", "LoFi"):
        assert names(query=spelling) == {"Rhodes C4.wav", "Kick Soft.wav"}
    assert names(query="open-hat") == names(query="openhat") == {"OpenHat 01.wav"}
    assert names(query="drum loop") >= {"Drum Loop 120 bpm.wav"}
    assert names(query="zildjian", role="hat") == names(query=packs.parent.name) == set()
    both = library.find(query="kick house")
    assert both[0]["named"] == max(g["named"] for g in both)


def test_the_name_of_the_sample_folder_counts_for_a_query(packs, monkeypatch):
    monkeypatch.setenv("FL_MCP_SAMPLES", str(packs.rename(packs.parent / "Cymatics Samples")))
    library.scan()
    assert [Path(s["p"]).name for s in library.find(role="clap", query="cymatics")] == [
        "Clap 01.wav",
        "CP House.wav",
    ]
    assert library.find(query="a xylophone") == [], "one letter is in every name"


def test_the_index_does_not_follow_the_order_of_the_disk(packs, monkeypatch):
    """Of samples that fit equally well the first ones win, so their order has to be the same
    on every computer. Only NTFS lists a folder by name."""
    library.scan()
    by_name = [s["p"] for s in library.load()["samples"]]
    walk = os.walk

    def backwards(top):
        for folder, dirs, names in walk(top):
            dirs.sort(reverse=True)
            yield folder, dirs, sorted(names, reverse=True)

    monkeypatch.setattr(library.os, "walk", backwards)
    library.scan()
    assert [s["p"] for s in library.load()["samples"]] == by_name


@pytest.mark.parametrize(
    ("path", "pack"),
    [
        ("Legacy/Drums/Kits/Drum Kit 01/Kick.wav", "Legacy/Drum Kit 01"),
        ("Drums/Kits/TR 909/Kick.wav", "TR 909"),
        ("Legacy/Kits/Kicks/Kick 1.wav", "Legacy"),
        ("Drums/Kicks/Kick 1.wav", "Packs"),
    ],
)
def test_a_folder_in_kits_is_a_pack(path, pack):
    assert library.pack_of(Path("/s/Packs") / path, Path("/s/Packs")) == pack


def test_a_damaged_sample_is_no_match(packs):
    """One value that is not a number would make every distance to it one."""
    bad = noise(0.3, 12, seed=9)
    bad[100] = float("nan")
    sf = pytest.importorskip("soundfile")
    sf.write(str(packs / "Drums" / "Claps" / "Clap 02.wav"), bad, 44100, subtype="FLOAT")
    library.scan()
    seed = packs / "Drums" / ".." / "Drums" / "Claps" / "Clap 01.wav"
    names = [Path(m["p"]).name for m in library.find_similar(seed)["matches"]]
    assert names == ["CP House.wav"], "neither the damaged file nor the sample itself"
    with pytest.raises(ValueError, match="it is damaged"):
        library.measure(packs / "Drums" / "Claps" / "Clap 02.wav")


def test_a_cache_that_cannot_be_written_does_not_stop_a_search(packs, monkeypatch):
    library.scan()

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(library.paths.os, "replace", full)
    assert library.find("kick", limit=2)
    assert not list(library.paths.data_dir().glob("*.part*"))


def test_similar_says_how_many_it_did_not_get_to(packs):
    library.scan()
    seed = packs / "Drums" / "Kicks" / "Kick Dark 01.wav"
    first = library.find_similar(seed, seconds=-1)
    assert first["matches"] == [] and first["unmeasured"] == 2
    library.find("kick")
    again = library.find_similar(seed, seconds=-1)
    assert again["unmeasured"] == 0 and len(again["matches"]) == 2


def test_a_kit_comes_from_one_pack_so_it_sounds_like_it_belongs(packs):
    library.scan()
    kit = library.pick_kit("house", ["kick", "snare", "clap", "hat"], seed=1)
    assert set(kit) == {"kick", "snare", "clap", "hat"}
    assert {c["k"] for c in kit.values()} == {"House Pack"}
    again = library.pick_kit("house", ["kick", "snare", "clap", "hat"], seed=1)
    assert {r: c["p"] for r, c in again.items()} == {r: c["p"] for r, c in kit.items()}


def test_thirty_takes_of_one_drum_leave_room_for_the_other_packs(packs, monkeypatch):
    """Of equal names only the first are measured: they were all takes of one rim shot."""
    for take in range(1, 31):
        write(packs / "A Pack" / f"snare 1 rim v{take} rr1.wav", noise(0.2, 14, seed=take))
    library.scan()
    measured = []
    analyze = library.analyze
    monkeypatch.setattr(library, "analyze", lambda p: measured.append(Path(p).name) or analyze(p))
    found = [Path(s["p"]).name for s in library.find("snare", "dnb", limit=4, measure=4)]
    assert sum("rim" in name for name in measured) <= 2
    assert {"Snare Tight 01.wav", "SD House.wav"} == set(found[:2])
    named = library.find("snare", None, "rim", limit=3)  # who asks for it still gets it
    assert len(named) == 3 and all("rim" in Path(s["p"]).name for s in named)


def test_a_kit_falls_back_to_other_packs_for_missing_roles(packs):
    library.scan()
    kit = library.pick_kit("house", ["kick", "ohat"], seed=2)
    assert Path(kit["ohat"]["p"]).name == "OpenHat 01.wav"
    assert library.pick_kit("house", ["vocal"]) == {}


@pytest.fixture
def plugin_db(tmp_path):
    base = (
        tmp_path / "home" / "Documents" / "Image-Line" / "FL Studio" / "Presets" / "Plugin database"
    )
    for rel in (
        "Installed/Effects/VST3/Pro-Q 3.nfo",
        "Installed/Effects/VST3/Pro-L 2.nfo",
        "Installed/Generators/VST/Serum.nfo",
        "Installed/Generators/VST/Serum.fst",
        "Generators/Fruity/Sytrus.fst",
    ):
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_bytes(b"x")
    return base


def test_the_plugin_database_lists_installed_plugins(packs, plugin_db):
    out = library.scan()
    assert out["plugins"] == {"effect": 2, "generator": 2}
    everything = {p["name"]: p for p in library.load()["plugins"]}
    assert list(everything) == ["Pro-L 2", "Pro-Q 3", "Serum", "Sytrus"]
    assert everything["Serum"] == {
        "name": "Serum",
        "kind": "generator",
        "format": "VST",
        "installed": 1,
    }


async def call(tool, args):
    async with Client(server.mcp) as client:
        result = await client.call_tool(tool, args)
    assert result.is_error is False, result.content[0].text
    return json.loads(result.content[0].text)


async def test_fl_library_scan_find_kit_plugins_and_info(packs, plugin_db):
    scan = await call("fl_library", {"action": "scan"})
    assert scan["samples"] == 11 and scan["plugins"]["effect"] == 2
    found = await call("fl_library", {"action": "find", "role": "kick", "limit": 3})
    assert found["cols"] == ["path", "pack", "score", "dur", "decay_ms"]
    assert Path(found["rows"][0][0]).suffix == ".wav"
    kit = await call("fl_library", {"action": "kit", "genre": "house"})
    assert set(kit["kit"]) >= {"kick", "snare", "clap", "hat"}
    assert "kick=" in kit["sounds"] and "; snare=" in kit["sounds"]
    plugins = await call("fl_library", {"action": "plugins", "query": "pro-"})
    assert [row[0] for row in plugins["rows"]] == ["Pro-L 2", "Pro-Q 3"]
    asked = await call("fl_library", {"action": "plugins", "query": "surgical eq"})
    assert [row[:2] + row[3:4] for row in asked["rows"]] == [["Pro-Q 3", "effect", "eq"]]
    (plugin_db / "Installed/Effects/VST3/Pro-Q 3.nfo").unlink()
    await call("fl_library", {"action": "scan"})
    plugins = await call("fl_library", {"action": "plugins", "query": "pro-"})
    assert [row[0] for row in plugins["rows"]] == ["Pro-L 2"]
    info = await call(
        "fl_library", {"action": "info", "path": str(packs / "Drums/Hats/OpenHat 01.wav")}
    )
    assert info["role"] == "ohat" and info["features"]["zcr_hz"] > 3000


async def test_fl_library_errors_are_plain(packs):
    async with Client(server.mcp) as client:
        result = await client.call_tool("fl_library", {"action": "find", "role": "kick"})
        assert result.is_error and "run fl_library action=scan" in result.content[0].text
        for file, why in ((packs / "gone.wav", "no sample at"), (packs / "readme.txt", "cannot")):
            for action in ("info", "similar"):
                args = {"action": action, "path": str(file)}
                result = await client.call_tool("fl_library", args)
                assert result.is_error and why in result.content[0].text
        result = await client.call_tool("fl_library", {"action": "info"})
        assert result.is_error and "info needs path" in result.content[0].text


def test_sounds_are_parsed_from_text_and_checked_against_the_plan(packs, tmp_path):
    plan = compose("house", seed=3, length="sketch")
    kick_path = str(packs / "Drums" / "Kicks" / "Kick Dark 01.wav")
    _, got = produce.parse_sounds(plan, f"kick={kick_path}; clap = {kick_path}")
    assert got == {"kick": kick_path, "clap": kick_path}
    for text, message in [
        ("kick", "should look like role=path"),
        (f"snare={kick_path}", "the plan has no snare part"),
        ("kick=/nope.wav", "sample not found"),
    ]:
        with pytest.raises(ValueError, match=message):
            produce.parse_sounds(plan, text)
    own = {"kick": "%FLStudioFactoryData%\\x.wav"}
    assert produce.parse_sounds(plan, "auto; kick=%FLStudioFactoryData%\\x.wav") == (True, own)


def test_auto_fills_only_the_drum_roles_the_template_lacks(packs, tmp_path):
    from tests.flpgen import template

    library.scan()
    plan = compose("house", seed=3, length="sketch")
    tpl = tmp_path / "t.flp"
    tpl.write_bytes(template(channels=("Kick", "Sub Bass", "Lead"), sampler=True, inserts=20))
    made = produce.export_flp(plan, str(tpl), sounds="auto")
    got = made["instruments"]
    assert {"clap", "hat"} <= set(got)
    assert "kick" not in got and "bass" not in got and "lead" not in got
    files = [file for _, _, file in flp.Flp.open(made["file"])._files()]
    assert files and all(Path(p).is_file() for p in files)


def test_non_dict_features_cache_is_rebuilt_cleanly(packs):
    data_dir = packs.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_file = data_dir / "library_features.json"
    cache_file.write_text("[]", encoding="utf-8")
    library.scan()
    found = library.find(role="kick", limit=2)
    assert len(found) >= 1
    assert isinstance(json.loads(cache_file.read_text(encoding="utf-8")), dict)


async def test_multi_role_find_and_audio_similarity(packs):
    library.scan()
    multi = library.find(role="kick,snare", limit=10)
    assert {r["r"] for r in multi} >= {"kick", "snare"}

    seed_kick = str(packs / "Drums" / "Kicks" / "Kick Dark 01.wav")
    from mcp import Client

    async with Client(server.mcp) as client:
        res = json.loads(
            (
                await client.call_tool(
                    "fl_library",
                    {"action": "similar", "path": seed_kick, "role": "kick", "limit": 5},
                )
            )
            .content[0]
            .text
        )
    assert res["seed"] == seed_kick and len(res["rows"]) >= 1
    assert res["rows"][0][0].endswith("BD House.wav")


async def test_samples_are_found_by_words_about_their_sound(packs, monkeypatch):
    pytest.importorskip("numpy")
    library.scan()
    got = library.find_by_words("kick", None, "", "long deep")
    assert Path(got["rows"][0]["p"]).name.startswith("Kick Long") and not got["unmeasured"]
    assert got["compared"] == len(library.find("kick", limit=50))
    short = library.find_by_words("kick", None, "", "short")["rows"]
    assert not Path(short[0]["p"]).name.startswith("Kick Long")
    assert library.find_by_words("kick", None, "nothing", "short")["rows"] == []
    with pytest.raises(ValueError, match="no measure for 'purple'"):
        library.find_by_words("kick", None, "", "purple")
    late = library.find_by_words("hat", None, "", "bright", seconds=-1)
    assert late["unmeasured"] and not late["rows"] and not late["compared"]


def test_a_file_that_is_cut_short_or_gone_does_not_stop_a_kit(packs):
    library.scan()
    drums = packs / "Drums"
    whole = (drums / "Claps" / "Clap 01.wav").read_bytes()
    at = whole.index(b"data")
    (drums / "Claps" / "Clap 01.wav").write_bytes(
        whole[: at - 8] + b"junk" + (10**6).to_bytes(4, "little") + whole[at:]
    )
    for file in drums.rglob("*Kick*.wav"):
        file.unlink()
    kit = library.pick_kit(None, ["kick", "clap"], seed=1)
    assert all(Path(c["p"]).is_file() for c in kit.values())


def test_a_query_word_is_a_word_of_the_name_not_a_piece_of_one(packs):
    write(packs / "Vox" / "Honey Pluck.wav", tone(0.6, 440))
    write(packs / "Vox" / "Money Loop.wav", tone(1.0, 200))
    library.scan()
    names = {Path(g["p"]).name for g in library.find(query="ney")}
    assert names == set(), "'ney' is inside Honey and Money, not a word of either"
    assert {Path(g["p"]).name for g in library.find(query="money")} == {"Money Loop.wav"}


def test_turkish_letters_are_found_without_them(packs):
    write(packs / "Saz" / "Bağlama Pluck.wav", tone(0.7, 300))
    library.scan()
    assert {Path(g["p"]).name for g in library.find(query="baglama")} == {"Bağlama Pluck.wav"}
    assert {Path(g["p"]).name for g in library.find(query="bağlama")} == {"Bağlama Pluck.wav"}


def test_a_sample_moved_after_the_scan_is_no_hit(packs):
    library.scan()
    moved = packs / "Drums" / "Kicks" / "Kick Dark 01.wav"
    shutil.move(str(moved), str(packs / "Kick Dark 01 moved.wav"))
    got = library.find(role="kick", limit=10)
    assert all(Path(g["p"]).exists() for g in got)
    assert "Kick Dark 01.wav" not in {Path(g["p"]).name for g in got}
