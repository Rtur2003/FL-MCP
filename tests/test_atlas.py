"""The plugin atlas: which of the installed plugins does what somebody asks for."""

import json
import re
import time

import pytest

from fl_mcp import atlas, knobs, plugins_kb


def add(base, rel, sorted_into=None, **info):
    f = base / "Installed" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    lines = ["fileversion=2", f"ps_name={f.stem}", *(f"{k}={v}" for k, v in info.items())]
    f.with_name(f.name + ".nfo").write_text("\r\n".join(lines), encoding="utf-8")
    if sorted_into:
        (base / sorted_into).mkdir(parents=True, exist_ok=True)
        (base / sorted_into / f"{f.name}.fst").write_bytes(b"x")


def learn(plugin, *names):
    """Tables as fl_param leaves them behind."""
    path = knobs._file(plugin)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = {f"{i}:{name}": {"points": [[0, "0 %"], [1, "100 %"]]} for i, name in enumerate(names)}
    path.write_text(json.dumps({"plugin": plugin, "knobs": rows}), encoding="utf-8")


def rows(*args, **kw):
    out = atlas.search(*args, **kw)
    return {row[0]: dict(zip(out["cols"], row, strict=True)) for row in out["rows"]}


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(tmp_path / "FL Studio"))
    monkeypatch.setenv("FL_MCP_FL_DIR", str(tmp_path / "program"))
    monkeypatch.setattr(atlas, "plugin_folders", lambda: [tmp_path / "VST3", tmp_path / "CLAP"])
    out = tmp_path / "FL Studio" / "Presets" / "Plugin database"
    for name in ("Fruity Limiter", "Fruity Parametric EQ 2", "Fruity Reeverb", "Fruity Reeverb 2"):
        add(out, f"Effects/Fruity/{name}")
    for name in ("Kepler", "Sytrus", "Transistor Bass"):
        add(out, f"Generators/Fruity/{name}")
    return out


def names(*args, **kw):
    return [row[0] for row in atlas.search(*args, **kw)["rows"]]


def test_a_question_finds_the_plugin_that_does_it(base):
    add(base, "Effects/New/Super VHS", ps_file_vendorname_0="BABY Audio")
    add(base, "Generators/VST3/Serum 2", tip="VST3 / 64 bit")
    assert names("lo-fi tape")[0] == "Super VHS"
    assert names("a warm juno pad")[0] == "Kepler"
    assert names("sidechain pumping") == ["Fruity Limiter"]
    assert names("wavetable") == ["Serum 2"]
    assert names("acid bassline")[0] == "Transistor Bass"


def test_words_match_in_their_other_forms_only():
    assert atlas._alike("louder", "loud") and atlas._alike("saturate", "saturation")
    assert atlas._alike("drum", "drums") and atlas._alike("pumping", "pump")
    assert not atlas._alike("reverse", "reverb")
    assert not atlas._alike("sub", "subtractive")


def test_a_rare_word_counts_for_more_than_a_common_one(base):
    for name in ("Fruity Bass Boost", "Fruity Filter", "Fruity Free Filter", "Low Lifter"):
        add(base, f"Effects/Fruity/{name}")
    assert names("muddy low end")[0] == "Fruity Parametric EQ 2"
    assert atlas.search("muddy low end")["no_plugin_for"] == ["end"]


def test_role_is_a_kind_or_a_job(base):
    assert names(role="reverb") == ["Fruity Reeverb 2", "Fruity Reeverb"]  # the old one last
    assert names(role="compressor") == ["Fruity Limiter"]
    assert set(names(role="generator")) == {"Kepler", "Sytrus", "Transistor Bass"}
    with pytest.raises(ValueError, match="effect, generator or one of limiter, comp"):
        atlas.search(role="sandwich")


def test_a_part_of_the_name_still_finds_it(base):
    add(base, "Effects/VST3/FabFilter Pro-Q 4")
    assert names("pro-q")[0] == "FabFilter Pro-Q 4"
    assert names("param")[0] == "Fruity Parametric EQ 2"


def test_an_unknown_plugin_is_placed_by_category_then_folder_then_name(base):
    add(base, "Effects/VST3/Zorp", ps_file_category_0="Fx|Pitch Shift", ps_file_vendorname_0="Q")
    add(base, "Effects/VST3/Blarg", sorted_into="Effects/Distortion", ps_file_category_0="Fx")
    add(base, "Effects/VST/Acme Tape Delay")
    add(base, "Effects/VST/Mystery", sorted_into="Effects/My vocal chain")
    add(base, "Effects/VST/Qwerty")
    found = rows(role="effect", limit=50)
    assert (found["Zorp"]["jobs"], found["Zorp"]["source"]) == ("pitch", "nfo")
    assert found["Zorp"]["vendor"] == "Q"
    assert (found["Blarg"]["jobs"], found["Blarg"]["source"]) == ("drive", "folder")
    tape = found["Acme Tape Delay"]
    assert (tape["jobs"], tape["source"]) == ("delay", "name")
    mystery = found["Mystery"]
    assert (mystery["jobs"], mystery["does"], mystery["source"]) == ("", "", "unknown")
    assert names("vocal chain") == ["Mystery"]  # the user's own folder says it
    assert atlas.search("reverb")["unknown"] == ["Mystery", "Qwerty"]


def test_an_effect_is_not_taken_for_the_synth_of_the_same_name(base):
    add(base, "Effects/VST3/Serum 2 FX", ps_file_category_0="Fx")
    add(base, "Generators/VST3/Zebra2")
    found = rows(limit=50)
    assert found["Serum 2 FX"]["jobs"] == "" and found["Zebra2"]["jobs"] == "synth"


def test_a_removed_plugin_is_left_out(base, tmp_path):
    here = tmp_path / "Here.vst3"
    here.write_bytes(b"x")
    add(base, "Effects/VST3/Here", ps_file_filename_0=str(here))
    add(base, "Effects/VST3/Gone", ps_file_filename_0=str(tmp_path / "Gone.vst3"))
    add(base, "Effects/Fruity/Fruity Chorus", ps_file_filename_0="%FLPath%\\Plugins\\x.dll")
    every = {p.name for p in atlas.installed()}
    assert {"Here", "Fruity Chorus"} <= every and "Gone" not in every


@pytest.mark.parametrize("inside", ["", "Contents/Resources/FL"])
def test_a_plugin_an_update_brought_is_found_before_fl_lists_it(base, tmp_path, inside):
    """Measured on FL 26.2.3: the update puts a new plugin into the program folder and its preset
    into Effects/New; Installed gets it with the next scan of the plugin manager."""
    assert "Pressure" not in names("compressor")
    program = tmp_path / "program" / inside
    (program / "Data/Patches").mkdir(parents=True)
    for plugin in ("Pressure", "Fruity Limiter", "Left Over"):
        (program / "Plugins/Fruity/Effects" / plugin).mkdir(parents=True)
    (base / "Effects/New").mkdir(parents=True)
    (base / "Effects/New/Pressure.FST").write_bytes(b"x")
    (base / "Effects/New/Not Mine.fst").write_bytes(b"x")
    assert "Pressure" in names("compressor")
    every = [p.name for p in atlas.installed()]
    found = next(p for p in atlas.installed() if p.name == "Pressure")
    assert (found.path, found.vendor) == ("Effects/New/Pressure.FST", "Image-Line")
    assert every.count("Fruity Limiter") == 1
    assert "Left Over" not in every, "FL offers no plugin without a preset"
    assert "Not Mine" not in every


def test_one_plugin_in_two_formats_is_one_row(base):
    add(base, "Effects/VST/ValhallaSupermassive", tip="VST / 64 bit")
    add(base, "Effects/New/ValhallaSupermassive", tip="VST3 / 64 bit")
    found = [r for r in atlas.search("ambient")["rows"] if r[0] == "ValhallaSupermassive"]
    assert [r[2] for r in found] == ["VST+VST3"]


def test_nothing_found_and_no_database_are_said(base, tmp_path, monkeypatch):
    out = atlas.search("kazoo")
    assert out["rows"] == [] and "jobs: limiter, comp" in out["note"]
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(tmp_path / "empty"))
    with pytest.raises(ValueError, match="Find installed plugins"):
        atlas.search("reverb")


def test_the_table_knows_what_fl_26_brought():
    stock, _ = atlas._table()
    jobs = {"PitchHiker": "pitch", "Pressure": "comp", "Transmitter": "transient"}
    for name, job in jobs.items():
        assert job in stock[atlas._key(name)][1], name


def test_the_table_is_sound():
    stock, others = atlas._table()
    for row in [*stock.values(), *(row for _, row in others)]:
        assert len(row) in (4, 5) and row[2] and set(row[1]) <= set(atlas.JOBS), row[0]
        assert len(row) == 4 or row[4] in ("trial", "old"), row[0]
    data = json.loads(
        (atlas.resources.files("fl_mcp") / "data/atlas.json").read_text(encoding="utf-8")
    )
    keys = [atlas._key(row[0]) for row in data["stock"] + data["others"]]
    assert len(keys) == len(set(keys))


def test_a_line_that_is_not_utf8_does_not_stop_the_list(base):
    f = base / "Installed/Effects/VST3/Caf\u00e9.nfo"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes("ps_file_vendorname_0=Universit\u00e9".encode("cp1252"))
    assert any(p.vendor == "Universit\u00e9" for p in atlas.installed())


def test_a_row_says_where_the_preset_is_and_why_it_matched(base):
    add(base, "Effects/New/Super VHS", ps_file_vendorname_0="BABY Audio", tip="VST3 / 64 bit")
    add(base, "Effects/VST3/Super VHS", ps_file_vendorname_0="BABY Audio")
    for folder in ("New", "VST3"):
        (base / f"Installed/Effects/{folder}/Super VHS.fst").write_bytes(b"x")
    out = atlas.search("Tape saturation")
    row = dict(zip(out["cols"], out["rows"][0], strict=True))
    assert row["name"] == "Super VHS" and row["vendor"] == "BABY Audio"
    assert row["fst"] == "Installed/Effects/VST3/Super VHS.fst"  # not the one under New
    assert out["fst_folder"] == str(base)
    assert row["why"] == "tape: tags, saturation: job"


def test_long_lists_stay_short(base):
    for i in range(12):
        add(base, f"Effects/VST3/Acme Reverb {i}")
    assert "why" in atlas.search("reverb", limit=10)["cols"]
    long = atlas.search("reverb", limit=11)
    assert "why" not in long["cols"] and "fst_folder" not in long and len(long["rows"]) == 11
    for i in range(30):
        add(base, f"Effects/VST3/Qwerty {i}")
    assert atlas.search("reverb")["unknown"][-1] == "and 10 more"


def test_the_job_that_is_asked_for_comes_before_a_word_in_the_name(base):
    add(base, "Effects/Fruity/Fruity Bass Boost")
    add(base, "Effects/Fruity/Frequency Shifter")
    add(base, "Effects/Fruity/Fruity 7 Band EQ")
    add(base, "Generators/Fruity/FL Keys")
    assert set(names("bass synth")[:2]) == {"Sytrus", "Transistor Bass"}
    assert names("bass eq")[0] == "Fruity Bass Boost"
    assert names("piano reverb")[0] == "Fruity Reeverb 2"  # the piano is what it is for
    assert names("eq")[0] == "Fruity Parametric EQ 2"  # the one the guides start with
    assert "Frequency Shifter" not in names("eq")  # 'eq' is only inside its name


def test_autotune_is_no_tuner(base):
    for name in ("Newtone", "Pitcher", "Tuner"):
        add(base, f"Effects/Fruity/{name}")
    for asked in ("autotune", "Auto-Tune"):
        assert names(asked) == ["Newtone", "Pitcher"]
    assert names("tuner")[0] == "Tuner"


def test_words_no_plugin_answers_are_named_as_they_were_asked(base):
    assert atlas.search("transparent mastering limiter")["no_plugin_for"] == ["transparent"]
    out = atlas.search("dynamic eq")
    assert out["note"] == "no plugin answers every word"
    assert "note" not in atlas.search("mastering limiter")


@pytest.mark.parametrize(
    ("turkish", "english"),
    [
        ("yankı", "echo"),
        ("plaka yankılanma", "plate reverb"),
        ("vokal için ekolayzer", "vocal eq"),
        ("KOMPRESÖRÜ", "compressor"),
        ("kompresor", "compressor"),
        ("sıcak bas", "warm bass"),
        ("bant doygunluğu", "tape saturation"),
        ("davul makineleri", "drum"),
        ("İyi bir limitleyici istiyorum", "limiter"),
        ("çamurlu", "mud"),
    ],
)
def test_turkish_asks_the_same_as_english(base, turkish, english):
    for name in ("Fruity Delay 3", "Fruity Bass Boost", "Fruity WaveShaper", "Super VHS"):
        add(base, f"Effects/Fruity/{name}")
    add(base, "Generators/Fruity/FPC")
    assert list(atlas._asked(turkish)) == list(atlas._asked(english))
    assert names(turkish) == names(english) != []


def test_turkish_works_as_role_and_in_the_answer(base):
    assert names(role="kompresör") == ["Fruity Limiter"]
    assert set(names(role="efekt")) == set(names(role="effect"))
    assert atlas.search("şeffaf limiter")["no_plugin_for"] == ["şeffaf"]


@pytest.mark.parametrize("word", ["insane", "base", "alternative", "organic", "kicker", "vocals"])
def test_an_english_word_is_not_read_as_turkish(word):
    assert atlas._english(word) == atlas._SAME.get(word, word)


def test_the_words_of_other_languages_are_sound():
    data = atlas._data()
    told = " ".join(f"{row[0]} {row[2]} {row[3]}" for row in data["stock"] + data["others"])
    jobs = " ".join(f"{job} {also}" for job, also in atlas.JOBS.items())
    words = set(atlas._tokens(f"{told} {jobs}"))
    for stem, english in atlas._foreign().items():
        assert re.fullmatch("[a-z]{2,}", stem), stem
        known = atlas._FILLER | {"transparent"}  # nothing in the table claims to be that
        assert english in known or any(atlas._alike(english, w) for w in words), english
        assert stem not in words or atlas._alike(stem, english), stem
    # an English word is not taken for a Turkish one with an ending
    taken = {w: atlas._english(w) for w in words if atlas._english(w) != atlas._SAME.get(w, w)}
    assert taken == {}


def test_parameter_names_place_a_plugin_nothing_else_describes(base):
    for name in ("Qwerty", "Asdf", "Hazy", "Mute"):
        add(base, f"Effects/VST3/{name}", ps_file_category_0="Fx")
    add(base, "Generators/VST3/Zxcv")
    learn("qwerty", "Threshold", "Ratio", "Mix")  # FL's list and the plugin may differ in case
    learn("Asdf", "Feedback", "DelayTime")
    learn("Hazy", "Threshold")  # a gate, a limiter or a compressor: not clear
    learn("Zxcv", "Osc 1 Wave")
    found = rows(limit=50)
    assert (found["Qwerty"]["jobs"], found["Qwerty"]["source"]) == ("comp", "knobs")
    assert (found["Asdf"]["jobs"], found["Zxcv"]["jobs"]) == ("delay", "synth")
    assert (found["Hazy"]["jobs"], found["Hazy"]["source"]) == ("", "unknown")
    calibrated = {name for name, row in found.items() if row["calibrated"] is True}
    assert calibrated == {"Qwerty", "Asdf", "Hazy", "Zxcv"}
    assert names("compressor")[-1] == "Qwerty"


@pytest.mark.parametrize("text", ["", "[]", '{"plugin": "Hazy"}', '{"plugin": 3, "knobs": {}}'])
def test_a_damaged_table_file_counts_as_none(base, text):
    add(base, "Effects/VST3/Hazy")
    learn("Hazy", "Threshold")
    knobs._file("Hazy").write_text(text, encoding="utf-8")
    assert rows(limit=50)["Hazy"]["calibrated"] is False


def test_parameter_names_that_could_mean_two_things_mean_nothing():
    def jobs(*names):
        return atlas._from_knobs(list(names), "effect")

    assert jobs("Band 1 Freq", "Band 1 Gain", "Band 2 Freq", "Band 2 Gain") == ["eq"]
    assert jobs("Ceiling", "Lookahead") == ["limiter"]
    assert jobs("Decay", "PreDelay", "Damping") == ["reverb"]
    assert jobs("Rate", "Depth") == ["mod"]
    assert jobs("Feedback", "Delay", "Rate", "Depth") == []  # a flanger or a modulated delay
    assert jobs("Param 1", "Param 2") == [] and jobs() == []


def test_the_list_is_kept_until_a_folder_changes(base, tmp_path, monkeypatch):
    plugin = tmp_path / "VST2" / "Here.dll"
    plugin.parent.mkdir()
    plugin.write_bytes(b"x")
    add(base, "Effects/VST/Here", ps_file_filename_0=str(plugin))
    before = {p: p.stat().st_mtime_ns for p in base.rglob("*")}
    first = atlas.scan()
    read = []
    real = atlas._nfo
    monkeypatch.setattr(atlas, "_nfo", lambda f: read.append(f) or real(f))
    assert atlas.scan() == first and read == []
    assert "Here" in {p.name for p in atlas.installed()} and read == []

    time.sleep(0.05)  # the clock of some systems moves in steps of 16 ms
    plugin.unlink()  # the plugin itself is gone, FL's list has not changed
    assert "Here" not in {p.name for p in atlas.installed()} and read
    assert before == {p: p.stat().st_mtime_ns for p in base.rglob("*")}  # FL's folders stay as is

    time.sleep(0.05)
    plugin.write_bytes(b"x")  # and comes back, as from a drive that was unplugged
    assert "Here" in {p.name for p in atlas.installed()}

    add(base, "Effects/VST3/Later")
    assert "Later" in {p.name for p in atlas.installed()}
    time.sleep(0.05)
    nfo = base / "Installed/Effects/VST3/Later.nfo"
    nfo.write_text("ps_file_vendorname_0=Somebody", encoding="utf-8")  # changed in its place
    assert next(p for p in atlas.installed() if p.name == "Later").vendor == "Somebody"

    read.clear()
    atlas.scan(refresh=True)
    assert read


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"v": 1, "base": 1}'])
def test_a_damaged_list_is_read_again(base, text):
    first = atlas.scan()
    atlas._cache_file().write_text(text, encoding="utf-8")
    assert atlas.scan() == first
    assert json.loads(atlas._cache_file().read_text(encoding="utf-8")) == first
    assert [p.name for p in atlas._cache_file().parent.iterdir()] == ["plugins.json"]


def test_the_list_belongs_to_one_fl_folder(base, tmp_path, monkeypatch):
    atlas.scan()
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(tmp_path / "Other"))
    add(tmp_path / "Other/Presets/Plugin database", "Effects/VST3/Elsewhere")
    assert [p.name for p in atlas.installed()] == ["Elsewhere"]


def test_without_a_place_for_the_list_the_search_still_works(base, tmp_path, monkeypatch):
    (tmp_path / "file").write_bytes(b"x")
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "file"))
    assert names("reverb")[0] == "Fruity Reeverb 2"


def test_files_fl_has_not_listed_are_not_called_installed(base, tmp_path):
    inner = tmp_path / "VST3/Known.vst3/Contents/x86_64-win/Known.vst3"
    inner.parent.mkdir(parents=True)
    inner.write_bytes(b"x")
    add(base, "Effects/VST3/Known", ps_file_filename_0=str(inner))
    (tmp_path / "VST3/Maker").mkdir()
    (tmp_path / "VST3/Maker/Acme Reverb.vst3").write_bytes(b"x")
    (tmp_path / "VST3/Maker/readme.txt").write_bytes(b"x")
    (tmp_path / "CLAP").mkdir()
    (tmp_path / "CLAP/Bundle.clap").mkdir()
    out = atlas.search("reverb", limit=50)
    assert "Acme Reverb" not in [row[0] for row in out["rows"]]
    assert out["on_disk_not_scanned_by_fl"] == ["Acme Reverb (VST3)", "Bundle (CLAP)"]


def test_a_clap_plugin_is_one_of_them(base):
    add(base, "Effects/CLAP/Acme Chorus", tip="CLAP / 64 bit")
    assert rows("chorus")["Acme Chorus"]["format"] == "CLAP"


def test_the_plugins_the_guides_start_with_do_that_job_here_too():
    for job, choice in plugins_kb.kb()["stock"].items():
        for name in re.sub(r"\(.*?\)", "", choice).split(" or "):
            row = atlas.known(name.strip(), "effect")
            assert row is not None and job in row[1], name
