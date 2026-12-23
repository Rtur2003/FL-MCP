"""The piano roll scripts and scores that come with the package, and how they reach FL Studio."""

import hashlib
import json
import re
import sys
import types
from pathlib import Path

import pytest

from fl_mcp import flp, paths, vault

DATA = Path(vault.__file__).with_name("data")
SCRIPTS = sorted((DATA / "pyscripts").glob("*.pyscript"))
SCORES = sorted((DATA / "scores").glob("*.fsc"))
BEAT = 96


class Note:
    def __init__(self, number=60, time=0, length=24, velocity=0.8, selected=False, slide=False):
        self.number, self.time, self.length, self.velocity = number, time, length, velocity
        self.selected, self.slide = selected, slide
        self.pan, self.color = 0.25, 3


class Score:
    """FL's own rules: `clearNotes()` takes the selected notes, or all of them without any."""

    PPQ = BEAT

    def __init__(self):
        self.notes = []

    @property
    def noteCount(self):
        return len(self.notes)

    def getNote(self, index):
        return self.notes[index]

    def addNote(self, note):
        self.notes.append(note)

    def clearNotes(self, all=False):
        chosen = [] if all else [n for n in self.notes if n.selected]
        self.notes = [n for n in self.notes if n not in chosen] if chosen else []


class Form:
    def __init__(self, title, text):
        self.title, self.values = title, {}

    def AddInputKnobInt(self, name, value, low, high):
        assert low <= value <= high and name not in self.values
        self.values[name] = value

    def AddInputCombo(self, name, options, value):
        # FL takes one string with commas in it
        assert isinstance(options, str) and 0 <= value < len(options.split(","))
        self.values[name] = value

    def GetInputValue(self, name):
        # FL gives a float back that can fall just short of the whole number
        return self.values[name] - 1e-6


@pytest.fixture
def run(monkeypatch):
    def play(name, notes, **answers):
        api = types.ModuleType("flpianoroll")
        api.score, api.Note, api.ScriptDialog = Score(), Note, Form
        api.score.notes = list(notes)
        monkeypatch.setitem(sys.modules, "flpianoroll", api)
        source = next(p for p in SCRIPTS if name in p.name)
        module = types.ModuleType("script")
        exec(compile(source.read_text(encoding="utf-8"), source.name, "exec"), module.__dict__)
        form = module.createDialog()
        for key, value in answers.items():
            known = next(k for k in form.values if k.lower().startswith(key.replace("_", " ")))
            form.values[known] = value
        module.apply(form)
        return sorted(api.score.notes, key=lambda n: (n.time, n.number))

    return play


def test_the_rulebook_names_the_files_that_are_there():
    rules = (DATA / "rules" / "fl_formulas.md").read_text(encoding="utf-8")
    assert len(SCRIPTS) == 5 and len(SCORES) == 24
    assert [p.name for p in SCRIPTS + SCORES if f"`{p.name}`" not in rules] == []


@pytest.mark.parametrize("path", SCORES, ids=lambda p: p.stem)
def test_each_score_reads_back(path):
    notes = flp.read_fsc(path)["notes"]
    assert notes and all(0 <= n[0] <= 127 and n[2] > 0 for n in notes)


def test_a_roll_replaces_the_selected_note_and_keeps_the_others_once(run):
    hats = [Note(time=0, length=96, selected=True), Note(number=61, time=96, length=24)]
    got = run("Trap Hat Roll", hats)
    assert [(n.number, n.time, n.length) for n in got] == [
        *((60, i * 12, 12) for i in range(8)),
        (61, 96, 24),
    ]
    assert got[0].velocity == pytest.approx(0.4) and got[7].velocity == pytest.approx(0.8)
    assert {(n.pan, n.color) for n in got} == {(0.25, 3)}


def test_a_roll_without_a_selection_cuts_every_note_and_stays_inside_them(run):
    got = run("Trap Hat Roll", [Note(length=24), Note(time=48, length=30)], subdivision=3)
    assert [n.time for n in got] == [0, 6, 12, 18, 48, 54, 60, 66, 72]
    assert max(n.time + n.length for n in got) == 78
    assert [n.length for n in run("Trap Hat Roll", [Note(length=5)])] == [5]


def test_the_glide_slides_into_the_next_note_only(run):
    got = run("808 Glide", [Note(36, 0, 192), Note(39, 192, 192), Note(60, 384, 24)])
    slides = [(n.number, n.time, n.length) for n in got if n.slide]
    assert slides == [(48, 144, 48), (51, 336, 48)]
    assert [n.pan for n in got if not n.slide] == [0.5, 0.5, 0.25]
    beats = run("808 Glide", [Note(36, 0, 96), Note(39, 96, 96)])  # one beat, the default tail
    assert [(n.number, n.time) for n in beats if n.slide] == [(48, 48)]


def test_the_swing_moves_the_off_beats_and_a_quiet_note_stays_quiet(run):
    got = run("Humanize", [Note(time=t, velocity=0.05) for t in (0, 24, 48, 72)], swing=50)
    assert [n.time for n in got] == [0, 36, 48, 84]
    assert all(0.04 < n.velocity < 0.06 for n in got)


def test_the_voicer_opens_low_thirds_and_leaves_the_rest(run):
    low = run("Chord Voicer", [Note(36), Note(40), Note(43)])
    assert [n.number for n in low] == [36, 43, 52]
    assert [n.number for n in run("Chord Voicer", [Note(36), Note(40), Note(52)])] == [36, 52, 64]
    high = run("Chord Voicer", [Note(60), Note(64), Note(67)])
    assert [n.number for n in high] == [60, 64, 67]


def test_the_euclidean_rhythm_spreads_its_hits(run):
    got = run("Euclidean", [], pulses=3, steps=8)
    assert [n.time // 24 for n in got] == [0, 3, 6]


def test_the_files_reach_fl_studio_and_a_changed_one_stays(tmp_path):
    user = paths.fl_user_dir()
    vault.download("fl-files", rescan_library=False)
    assert not user.exists()  # no FL Studio here, so no folder is made for it

    (user / "Settings").mkdir(parents=True)
    vault.download("fl-files", rescan_library=False)
    scripts = user / "Settings" / "Piano roll scripts"
    assert {p.name for p in scripts.iterdir()} == {p.name for p in SCRIPTS}
    assert len(list((user / "Presets" / "Scores" / "FL-MCP").glob("*.fsc"))) == 24

    old, own = scripts / SCRIPTS[0].name, paths.assets_dir() / "pyscripts" / SCRIPTS[0].name
    for path in (old, own):
        path.write_text("an older version\n", encoding="utf-8")
    edited = scripts / SCRIPTS[1].name
    edited.write_text("mine\n", encoding="utf-8")
    vault.download("fl-files", rescan_library=False)
    assert old.read_bytes() == own.read_bytes() == SCRIPTS[0].read_bytes()
    assert edited.read_text(encoding="utf-8") == "mine\n"
    vault.download("fl-files", force=True, rescan_library=False)
    assert edited.read_bytes() == SCRIPTS[1].read_bytes()


def test_a_soundfont_that_is_not_the_one_we_know_is_refused(monkeypatch):
    good = b"RIFF" + b"\x00" * 1_000_000
    font = {
        "filename": "a.sf2",
        "urls": ["https://one.test/a", "https://two.test/a"],
        "sha256": hashlib.sha256(good).hexdigest(),
    }
    monkeypatch.setattr(vault, "load_catalog", lambda: {"soundfonts": [font]})
    dest = paths.assets_dir() / "soundfonts" / "a.sf2"
    res = vault.download("soundfonts", fetcher=lambda url: good + b"!", rescan_library=False)
    assert not res["ok"] and "SHA-256 mismatch" in res["errors"][0] and not dest.exists()
    res = vault.download(
        "soundfonts", fetcher=lambda u: good if "two" in u else b"RIFF", rescan_library=False
    )
    assert res["ok"] and res["downloaded"] == ["a.sf2"] and dest.is_file()


def test_the_samples_say_their_licence_and_which_of_them_failed():
    asked = []

    def fetch(url):
        asked.append(url)
        if "/contents" in url:
            return json.dumps(
                [
                    {"name": "../a.wav", "download_url": "https://x.test/a"},
                    {"name": "b.wav", "download_url": "https://x.test/b"},
                ]
            ).encode()
        if url.endswith("b"):
            raise OSError("timed out")
        return b"RIFF" + b"\x00" * 300

    res = vault.download("samples", fetcher=fetch, rescan_library=False)
    assert "none stated by the source" in res["notes"][0]
    assert res["errors"][0] == "Dirt-808/b.wav: timed out" and not res["ok"]
    assert (paths.assets_dir() / "samples" / "Dirt-808" / "a.wav").is_file()
    assert all("?ref=" in url for url in asked if "/contents" in url)


def test_the_waveforms_come_from_one_fixed_version():
    asked = []

    def fetch(url):
        asked.append(url)
        return b"RIFF" + b"\x00" * 1300

    res = vault.download("waveforms", fetcher=fetch, rescan_library=False)
    assert res["ok"] and len(asked) == len(res["downloaded"]) == 169
    assert vault.status()["summary"]["waveforms_count"] == 169
    assert any(url.endswith("/AKWF_bw_blended/AKWF_blended_0009.wav") for url in asked)
    again = vault.download("waveforms", fetcher=fetch, rescan_library=False)
    assert again["skipped"] == ["waveforms"] and len(asked) == 169


def test_the_command_offers_every_target(capsys):
    from fl_mcp import cli

    with pytest.raises(SystemExit):
        cli.main(["vault", "download", "--target", "?"])
    offered = re.findall(r"[\w-]+", capsys.readouterr().err)
    assert [t for t in (*vault.TARGETS, "stems") if t not in offered] == []
