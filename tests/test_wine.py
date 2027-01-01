"""FL Studio under Wine: prefixes, paths, the registry, starting, rendering, MIDI and set-up.

No Wine runs here. The prefix is a folder made for the test, and `drives` stands in for the links
in `dosdevices`, which Windows cannot have."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fl_mcp import atlas, audio, bridge, cli, flp, install, paths, render, roundtrip, wine
from tests.fakesystem import pretend
from tests.flpgen import parse, template

VARIABLES = (
    "FL_MCP_WINEPREFIX", "FL_MCP_WINE", "FL_MCP_FL_USER_DIR", "FL_MCP_FL_DIR", "WINEPREFIX",
    "WINELOADER", "WINEDEBUG", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "WAYLAND_DISPLAY",
    "XDG_SESSION_TYPE",
)  # fmt: skip
REG = r"""WINE REGISTRY Version 2
;; All keys relative to \\User\\S-1-5-21-0-0-0-1000

[Software\\Image-Line\\FL Studio 25\\General] 1700000000
#time=1da0a0a0a0a0a0a
"Enable MIDI input"="1"
"Enable MIDI output"="1"
"User data folder"="C:\\users\\me\\Documents\\Image-Line\\FL Studio\\"

[Software\\Image-Line\\FL Studio 25\\Devices\\MIDI input\\Midi Through Port-0] 1700000000
"Enabled"="1"
"Port"="7"
"ScriptFolder"="FL MCP"
"Type"="-3"

[Software\\Image-Line\\FL Studio 25\\Devices\\MIDI output\\Midi Through Port-0] 1700000000
"Port"=dword:00000007

[Software\\Image-Line\\FL Studio 9\\General] 1600000000
"User data folder"="C:\\old"

[Software\\Wine\\Drivers] 1600000000
"Audio"="alsa"
"""


def make_prefix(base: Path, version: str = "FL Studio 2025", reg: str = REG) -> Path:
    program = base / "drive_c" / "Program Files" / "Image-Line" / version
    program.mkdir(parents=True)
    (program / "FL64.exe").write_bytes(b"")
    data = base / "drive_c" / "users" / "me" / "Documents" / "Image-Line" / "FL Studio"
    (data / "Settings").mkdir(parents=True)
    (base / "user.reg").write_text(reg, encoding="utf-8")
    return base


@pytest.fixture
def linux(monkeypatch, tmp_path):
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    pretend(monkeypatch, "linux")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(wine, "PROC", tmp_path / "proc")
    bin_ = {"wine": "/usr/bin/wine"}
    monkeypatch.setattr(wine.shutil, "which", bin_.get)
    monkeypatch.setattr(
        wine, "drives", lambda base: {"c": base / "drive_c", "z": Path(tmp_path.anchor)}
    )
    return SimpleNamespace(home=tmp_path / "home", tmp=tmp_path, bin=bin_)


@pytest.fixture
def pfx(linux):
    return make_prefix(linux.home / ".wine")


def z(path: Path) -> str:
    return "Z:\\" + "\\".join(path.parts[1:])


# ---- prefixes


def test_every_usual_place_is_searched_and_the_named_ones_come_first(linux, monkeypatch):
    home = linux.home
    places = [
        home / "mine",
        home / ".wine",
        home / "lutris-pfx",
        home / ".local/share/bottles/bottles/FL",
        home / ".var/app/com.usebottles.bottles/data/bottles/bottles/FL",
        home / "Games/fl-studio",
    ]
    for place in places:
        (place / "drive_c").mkdir(parents=True)
    games = home / ".config/lutris/games"
    games.mkdir(parents=True)
    (games / "fl.yml").write_text(f"game:\n  exe: x.exe\n  prefix: '{places[2]}'\n")
    monkeypatch.setenv("WINEPREFIX", str(places[0]))
    assert wine.prefixes() == places
    monkeypatch.setenv("FL_MCP_FL_DIR", str(places[5] / "drive_c" / "FL"))
    assert wine.prefixes()[0] == places[5]


def test_fl_mcp_wineprefix_allows_no_other(linux, pfx, monkeypatch):
    monkeypatch.setenv("FL_MCP_WINEPREFIX", str(linux.home / "nothing"))
    assert wine.prefix() is None
    assert "FL_MCP_WINEPREFIX has no drive_c" in wine.status()["problem"]
    other = make_prefix(linux.home / "other")
    monkeypatch.setenv("FL_MCP_WINEPREFIX", str(other))
    assert wine.prefixes() == [other] and wine.prefix() == other


def test_the_prefix_with_fl_is_taken_and_the_running_one_of_two(linux, monkeypatch):
    (linux.home / ".wine/drive_c").mkdir(parents=True)
    assert wine.prefix() == linux.home / ".wine"  # FL is not there yet, but nowhere else either
    one = make_prefix(linux.home / "Games/a")
    two = make_prefix(linux.home / "Games/b")
    assert wine.prefix() == one
    monkeypatch.setattr(wine, "running", lambda: [{"pid": 5, "name": "FL64.exe", "prefix": two}])
    assert wine.prefix() == two


def test_a_running_fl_is_found_among_the_processes(linux):
    def process(pid, cmdline, comm, environ=b""):
        folder = linux.tmp / "proc" / str(pid)
        folder.mkdir(parents=True)
        (folder / "cmdline").write_bytes(cmdline)
        (folder / "comm").write_text(comm + "\n")
        (folder / "environ").write_bytes(environ)

    mine = str(linux.home / "pfx").encode()
    process(11, b"C:\\Program Files\\Image-Line\\FL Studio 2025\\FL64.exe\0x.flp\0", "FL64.exe",
            b"HOME=/h\0WINEPREFIX=" + mine + b"\0")  # fmt: skip
    process(12, b"/opt/x/FL64.exe\0", "wine64-preloader")
    process(13, b"", "FL64.exe")  # it has ended, and its parent has not asked for it yet
    process(14, b"/usr/bin/vim\0FL64.exe\0", "vim")
    process(15, b"start.exe\0", "FL64 (Scaled).e")
    (linux.tmp / "proc" / "self").mkdir()
    found = {p["pid"]: p for p in wine.running()}
    assert sorted(found) == [11, 12, 15]
    assert found[11]["prefix"] == linux.home / "pfx" and found[11]["name"] == "FL64.exe"
    assert found[12]["prefix"] == linux.home / ".wine"
    assert install.is_fl_running()


# ---- registry and folders


def test_the_registry_of_a_prefix_is_read_as_text(pfx):
    known = wine.registry(pfx)
    assert wine.fl_keys(pfx) == ["FL Studio 25", "FL Studio 9"]
    general = known[r"Software\Image-Line\FL Studio 25\General"]
    assert general["User data folder"] == "C:\\users\\me\\Documents\\Image-Line\\FL Studio\\"
    out = known[r"Software\Image-Line\FL Studio 25\Devices\MIDI output\Midi Through Port-0"]
    assert out == {"Port": "7"}
    assert not any("Drivers" in key for key in known)


def test_a_changed_registry_is_read_again(pfx):
    assert wine.fl_keys(pfx)[0] == "FL Studio 25"
    (pfx / "user.reg").write_text(REG.replace("FL Studio 25", "FL Studio 2026"), encoding="utf-8")
    assert wine.fl_keys(pfx)[0] == "FL Studio 2026"


@pytest.mark.parametrize(
    "written,meant",
    [(r"a\\b", r"a\b"), (r"M\xfczik", "Müzik"), (r"\x015fark\x131", "şarkı"), (r"q\"q", 'q"q')],
)
def test_escapes_in_the_registry(written, meant):
    assert wine._plain(written) == meant


def test_the_folders_of_fl_come_from_the_prefix(linux, pfx, monkeypatch):
    data = pfx / "drive_c/users/me/Documents/Image-Line/FL Studio"
    assert paths.fl_user_dir() == data
    assert paths.fl_install_dirs()[0].name == "FL Studio 2025"
    assert render.find_fl() == paths.fl_install_dirs()[0] / "FL64.exe"
    device, script = install.targets()
    assert device == data / "Settings/Hardware/FLMCP/device_FLMCP.py"
    assert script == data / "Settings/Piano roll scripts/FL MCP.pyscript"
    monkeypatch.setenv("FL_MCP_FL_USER_DIR", str(linux.home / "elsewhere"))
    assert paths.fl_user_dir() == linux.home / "elsewhere"


def test_the_newest_version_comes_first(linux):
    base = make_prefix(linux.home / ".wine", "FL Studio 9")
    for version in ("FL Studio 21", "FL Studio 2025"):
        program = base / "drive_c/Program Files/Image-Line" / version
        program.mkdir()
        (program / "FL64.exe").write_bytes(b"")
    (base / "drive_c/Program Files/Image-Line/FL Studio 2030").mkdir()  # nothing in it
    names = [p.name for p in wine.installs(base)]
    assert names == ["FL Studio 2025", "FL Studio 21", "FL Studio 9"]


# ---- paths


def test_a_file_has_a_name_on_each_side(linux, pfx):
    inside = pfx / "drive_c" / "users" / "me" / "Kick 1.wav"
    inside.write_bytes(b"x")
    outside = linux.home / "Müzik" / "song.flp"
    outside.parent.mkdir()
    outside.write_bytes(b"x")
    assert wine.for_fl(inside) == "C:\\users\\me\\Kick 1.wav"
    assert wine.for_fl(outside) == z(outside)
    for file in (inside, outside):
        assert wine.from_fl(wine.for_fl(file)) == file
    assert wine.from_fl("c:/USERS/Me/kick 1.WAV").samefile(inside)
    assert wine.from_fl("\\\\?\\C:\\users\\me\\Kick 1.wav") == inside
    assert wine.from_fl("\\\\?\\unix\\home\\me\\a.wav") == Path("/home/me/a.wav")
    assert wine.from_fl("C:\\users\\you\\new.wav") == pfx / "drive_c/users/you/new.wav"


def test_case_does_not_count_in_names_from_windows(pfx, monkeypatch):
    """Linux tells `Kick.wav` and `kick.wav` apart, and FL Studio does not."""
    folder = pfx / "drive_c" / "Samples"
    folder.mkdir()
    (folder / "Kick 1.wav").write_bytes(b"x")
    names = {str(p) for p in (folder, folder / "Kick 1.wav")}
    monkeypatch.setattr(wine.Path, "exists", lambda self: str(self) in names)
    assert str(wine.from_fl("C:\\SAMPLES\\kick 1.WAV")) == str(folder / "Kick 1.wav")
    assert str(wine.from_fl("C:\\samples\\no.wav")) == str(folder / "no.wav")


def test_names_without_a_drive_stay_as_they_are(pfx):
    assert wine.for_fl("%FLStudioFactoryData%\\a.wav") == "%FLStudioFactoryData%\\a.wav"
    assert wine.from_fl("a.wav") == Path("a.wav")


def test_a_file_no_drive_leads_to_is_refused_with_the_way_out(linux, pfx, monkeypatch):
    monkeypatch.setattr(wine, "drives", lambda base: {"c": base / "drive_c"})
    asked = []

    def ask(argv, **kw):
        asked.append((argv, kw["env"]["WINEPREFIX"], kw["env"]["WINEDEBUG"]))
        return SimpleNamespace(returncode=code, stdout=b"E:\\x.wav\n")

    monkeypatch.setattr(wine.subprocess, "run", ask)
    lost = linux.home / "x.wav"
    code = 1
    with pytest.raises(wine.WineError, match="add a drive in winecfg"):
        wine.for_fl(lost)
    code = 0
    assert wine.for_fl(lost) == "E:\\x.wav"
    assert asked[0] == (["/usr/bin/wine", "winepath.exe", "-w", str(lost)], str(pfx), "-all")
    assert wine.from_fl("Q:\\x.wav") == Path("E:\\x.wav") and asked[-1][0][2:] == [
        "-u",
        "Q:\\x.wav",
    ]


def test_the_links_in_dosdevices_name_the_drives(pfx, monkeypatch, tmp_path):
    monkeypatch.undo()
    links = pfx / "dosdevices"
    real = os.listdir

    def names(folder="."):
        return ["c:", "d:", "com1", "d::"] if Path(folder) == links else real(folder)

    monkeypatch.setattr(wine.os, "listdir", names)
    monkeypatch.setattr(wine.os.path, "realpath", lambda p, **kw: f"/mnt/{str(p)[-2]}")
    assert wine.drives(pfx) == {"c": Path("/mnt/c"), "d": Path("/mnt/d")}
    monkeypatch.setattr(wine.os, "listdir", real)
    assert wine.drives(pfx) == {"c": pfx / "drive_c", "z": Path("/")}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows allows no colon in a file name")
def test_real_links_lead_there_and_back(linux, pfx, monkeypatch, tmp_path):
    monkeypatch.undo()
    pretend(monkeypatch, "linux")
    music = tmp_path / "music"
    music.mkdir()
    (pfx / "dosdevices").mkdir()
    (pfx / "dosdevices" / "c:").symlink_to("../drive_c")
    (pfx / "dosdevices" / "m:").symlink_to(music)
    assert wine.for_fl(music / "a.wav", pfx) == "M:\\a.wav"
    assert wine.from_fl("m:\\a.wav", pfx) == music.resolve() / "a.wav"


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_other_systems_keep_every_path(pfx, monkeypatch, platform):
    pretend(monkeypatch, platform)
    assert wine.for_fl(pfx) == str(pfx)
    assert wine.from_fl("Z:\\a\\b.wav") == Path("Z:\\a\\b.wav")


def test_projects_name_their_samples_the_way_fl_knows_them(linux, pfx):
    kick = linux.home / "kick.wav"
    kick.write_bytes(b"RIFF")
    project = parse(template(sampler=True))
    project.add_sampler("Kick 2", str(kick))
    again = parse(project.dumps())
    (written,) = [e.data for e in again.events if e.id == flp.SAMPLE_PATH and e.data.strip(b"\0")]
    assert written.decode("utf-16-le").rstrip("\0") == z(kick)
    assert flp._full_path(z(kick)) == str(kick)


# ---- programs


def test_the_wine_of_the_prefix_is_used(linux, monkeypatch):
    plain = make_prefix(linux.home / ".wine")
    assert wine.program(plain) == "/usr/bin/wine"
    linux.bin.clear()
    with pytest.raises(wine.WineError, match="Wine was not found"):
        wine.program(plain)
    linux.bin["wine64"] = "/usr/bin/wine64"
    assert wine.program(plain) == "/usr/bin/wine64"
    monkeypatch.setenv("FL_MCP_WINE", "wine-ge")
    with pytest.raises(wine.WineError, match="names no program: wine-ge"):
        wine.program(plain)
    linux.bin["wine-ge"] = "/opt/ge/wine"
    assert wine.program(plain) == "/opt/ge/wine"


@pytest.mark.parametrize("kind", ["bottles", "lutris"])
def test_a_managed_prefix_is_never_started_with_another_wine(linux, kind):
    if kind == "bottles":
        base = make_prefix(linux.home / ".local/share/bottles/bottles/FL")
        (base / "bottle.yml").write_text("Name: FL\nRunner: soda-9.0-1\n")
        runner = linux.home / ".local/share/bottles/runners/soda-9.0-1/bin/wine"
    else:
        base = make_prefix(linux.home / "Games/fl")
        games = linux.home / ".local/share/lutris/games"
        games.mkdir(parents=True)
        (games / "fl.yml").write_text(f"game:\n  prefix: {base}\nwine:\n  version: ge-8-26\n")
        runner = linux.home / ".local/share/lutris/runners/wine/ge-8-26/bin/wine"
    with pytest.raises(wine.WineError, match="set FL_MCP_WINE"):
        wine.program(base)
    assert "set FL_MCP_WINE" in wine.status()["problem"]
    runner.parent.mkdir(parents=True)
    runner.write_bytes(b"")
    assert wine.program(base) == str(runner)


def test_a_command_runs_in_the_prefix_of_the_program(linux, pfx, monkeypatch):
    exe = wine.installs(pfx)[0] / "FL64.exe"
    argv, env = wine.command(exe, "/R", hidden=True)
    name = "C:\\Program Files\\Image-Line\\FL Studio 2025\\FL64.exe"
    assert argv == ["/usr/bin/wine", name, "/R"]  # no xvfb-run: on the user's screen
    assert env["WINEPREFIX"] == str(pfx) and env["WINEDEBUG"] == "-all"
    linux.bin["xvfb-run"] = "/usr/bin/xvfb-run"
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("WINEDEBUG", "+midi")
    argv, env = wine.command(exe, "/R", hidden=True)
    assert argv[:3] == ["/usr/bin/xvfb-run", "-a", "/usr/bin/wine"]
    assert "WAYLAND_DISPLAY" not in env and env["WINEDEBUG"] == "+midi"
    assert wine.command(exe)[0][0] == "/usr/bin/wine"
    linux.bin.pop("xvfb-run")
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("DISPLAY")
    with pytest.raises(wine.WineError, match="there is no screen for FL Studio"):
        wine.command(exe, hidden=True)


@pytest.mark.parametrize(
    "manager,programs,hint",
    [
        ("apt-get", ("xdotool", "xprop"), "sudo apt-get install xdotool x11-utils"),
        ("dnf", ("import",), "sudo dnf install ImageMagick"),
        ("dnf", ("xprintidle",), "install xprintidle"),  # Fedora has no such package
        ("dnf", ("xprop", "xprintidle"), "install xprop, xprintidle"),
        ("pacman", ("tesseract",), "sudo pacman -S tesseract tesseract-data-eng"),
        ("emerge", ("xdotool",), "install xdotool"),
    ],
)
def test_install_hints_fit_the_package_manager(linux, manager, programs, hint):
    linux.bin[manager] = f"/usr/bin/{manager}"
    assert wine.install_hint(*programs) == hint


# ---- starting and rendering


class Popen:
    """Notes how a program is started, and plays FL: `act` is called at each look."""

    def __init__(self, log, act):
        self.log, self.act = log, act
        self.pid, self.returncode = 4321, None

    def __call__(self, argv, **kw):
        self.log.append((argv, kw))
        self.looks = 0
        return self

    def poll(self):
        self.looks += 1
        self.returncode = self.act(self.looks)
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def started(linux, pfx, monkeypatch):
    log = []
    fake = Popen(log, lambda looks: None)
    monkeypatch.setattr(render.subprocess, "Popen", fake)
    killed = []
    monkeypatch.setattr(render.os, "killpg", lambda pid, sig: killed.append(sig), raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(render.locks, "take", lambda file, wait: True)  # fcntl is not on Windows
    project = linux.home / "Night drive.flp"
    project.write_bytes(template())
    return SimpleNamespace(log=log, fake=fake, killed=killed, project=project, out=linux.home / "o")


def run_render(started, **kw):
    clock = SimpleNamespace(t=0.0)

    def sleep(s):
        clock.t += s

    return render.render(
        str(started.project), out_dir=str(started.out), sleep=sleep, clock=lambda: clock.t, **kw
    )


def test_a_project_opens_through_wine(started):
    out = render.launch_fl(started.project)
    (argv, kw), = started.log  # fmt: skip
    assert argv[0] == "/usr/bin/wine" and argv[1].endswith("\\FL64.exe")
    assert argv[2:] == [z(started.project)]
    assert kw["start_new_session"] and kw["env"]["WINEDEBUG"] == "-all"
    assert out["launched"] and out["pid"] == 4321


def test_a_render_goes_through_wine_on_a_screen_of_its_own(linux, started):
    linux.bin["xvfb-run"] = "/usr/bin/xvfb-run"

    def act(looks):
        (started.out / "Night drive.wav").write_bytes(b"RIFF\x88\x01\0\0" + bytes(392))
        return 0 if looks > 2 else None

    started.fake.act = act
    out = run_render(started)
    argv = started.log[0][0]
    assert argv[:3] == ["/usr/bin/xvfb-run", "-a", "/usr/bin/wine"]
    assert argv[4:6] == ["/R", "/Ewav"]
    assert argv[6] == f"/F{z(started.project.parent)}"
    assert argv[7] == f"/O{z(started.out)}"
    assert out["audio"].endswith("Night drive.wav") and out["isolated_desktop"]
    assert not started.killed


def test_a_crash_under_wine_starts_fl_again(started):
    """Wine cuts the exit code to its last byte."""

    def act(looks):
        if len(started.log) == 1:
            return 0xCE  # 0x0EEDFADE is FL's own crash
        (started.out / "Night drive.wav").write_bytes(b"RIFF\x88\x01\0\0" + bytes(392))
        return 0

    started.fake.act = act
    assert (0x0EEDFADE & 0xFF) == 0xDE
    with pytest.raises(ValueError, match="exited with code 206"):
        run_render(started)
    started.log.clear()

    def crash(looks):
        return 0xDE if len(started.log) == 1 else act(looks)

    started.fake.act = crash
    assert run_render(started)["starts"] == 2


def test_a_render_that_hangs_is_ended_with_everything_it_started(started):
    with pytest.raises(ValueError, match="no audio appeared within 5 s"):
        run_render(started, timeout=5)
    assert started.killed == [signal.SIGTERM, signal.SIGKILL]


def test_what_wine_cannot_do_is_refused_before_anything_starts(linux, pfx, started, monkeypatch):
    monkeypatch.setattr(wine, "running", lambda: [{"pid": 1, "name": "FL64.exe", "prefix": pfx}])
    with pytest.raises(ValueError, match="FL Studio is open"):
        run_render(started)
    (wine.installs(pfx)[0] / "FL64.exe").unlink()
    with pytest.raises(ValueError, match="holds no FL64.exe: set FL_MCP_WINEPREFIX"):
        run_render(started)
    with pytest.raises(ValueError, match="holds no FL64.exe: set FL_MCP_WINEPREFIX"):
        render.launch_fl(started.project)
    assert not started.log


# ---- atlas


def test_the_plugin_list_reads_the_folders_of_the_prefix(linux, pfx):
    vst3 = pfx / "drive_c/Program Files/Common Files/VST3"
    mine = pfx / "drive_c/users/me/AppData/Local/Programs/Common/VST3"
    for folder in (vst3, mine):
        folder.mkdir(parents=True)
    found = [Path(p) for p in atlas.plugin_folders()]
    assert vst3 in found and mine in found
    (vst3 / "Here.vst3").write_bytes(b"")
    row = "C:\\Program Files\\Common Files\\VST3\\{}.vst3"
    assert not atlas._gone({"ps_file_filename_0": row.format("here")})
    assert atlas._gone({"ps_file_filename_0": row.format("Gone")})


# ---- MIDI


@pytest.fixture
def ports(monkeypatch):
    state = SimpleNamespace(names=["Midi Through:Midi Through Port-0 14:0"])
    fake = SimpleNamespace(
        get_input_names=lambda: list(state.names), get_output_names=lambda: list(state.names)
    )
    monkeypatch.setitem(sys.modules, "mido", fake)
    return state


def test_midi_through_links_the_two(linux, ports):
    names = ports.names
    assert bridge.find_port(names, "FL MCP") == names[0]
    assert bridge.find_port([*names, "FL MCP:in 128:0"], "FL MCP") == "FL MCP:in 128:0"
    assert install.ensure_loopmidi()["ok"]


@pytest.mark.parametrize(
    "listed,shown",
    [
        ("Midi Through:Midi Through Port-0 14:0", "Midi Through Port-0"),
        ("Synth:Out 20:0", "Synth - Out"),
        ("plain", "plain"),
    ],
)
def test_the_name_wine_gives_a_port(listed, shown):
    assert install.name_in_wine(listed) == shown


def test_the_midi_diagnosis_reads_the_registry_of_the_prefix(pfx, ports):
    good = install.diagnose_fl_midi()
    assert good["configured"] and good["fl_name"] == "Midi Through Port-0"
    assert good["fl_key"] == "FL Studio 25" and good["issues"] == []
    text = REG.replace('"Port"="7"', '"Port"="3"').replace('MIDI input"="1"', 'MIDI input"="0"')
    time.sleep(0.05)  # the clock of some systems moves in steps of 16 ms
    (pfx / "user.reg").write_text(text, encoding="utf-8")
    bad = install.diagnose_fl_midi()
    assert not bad["configured"]
    assert any("Enable MIDI input" in issue for issue in bad["issues"])
    assert any("input='3', output='7'" in issue for issue in bad["issues"])


def test_a_missing_midi_port_comes_with_the_command_that_makes_it(
    linux, pfx, ports, monkeypatch, tmp_path
):
    ports.names = ["VirMIDI 1-0:VirMIDI 1-0 20:0"]
    monkeypatch.setattr(install, "ALSA_SEQ", tmp_path / "no" / "seq")
    out = install.ensure_loopmidi()
    assert not out["ok"] and "sudo modprobe -a snd-seq snd-seq-dummy" in out["error"]
    assert "VirMIDI" in out["error"] and "do not replace it" in out["error"]
    seq = tmp_path / "seq"
    seq.write_bytes(b"")
    monkeypatch.setattr(install, "ALSA_SEQ", seq)
    assert ": sudo modprobe snd-seq-dummy." in install.ensure_loopmidi()["error"]
    monkeypatch.setattr(install.os, "access", lambda *a: False)
    assert "usermod -aG audio" in install.ensure_loopmidi()["error"]
    assert not install.diagnose_fl_midi()["configured"]


def test_no_prefix_and_no_settings_are_named(linux, ports):
    assert "no Wine prefix was found" in " ".join(install.diagnose_fl_midi()["issues"])
    base = make_prefix(linux.home / ".wine", reg="WINE REGISTRY Version 2\n")
    assert f"no settings in {base} yet" in " ".join(install.diagnose_fl_midi()["issues"])


# ---- install and doctor


def test_the_scripts_go_into_the_prefix_and_know_their_folder_by_its_windows_name(linux, pfx):
    notes = linux.home / "notes"
    device, script = install.install(notes_dir=notes)
    assert device.is_file() and device.is_relative_to(pfx / "drive_c")
    assert f"DIR = {json.dumps(z(notes))}" in script.read_text(encoding="utf-8")
    baked = install.bake_piano_roll_script({"notes": []}, notes_dir=linux.home / "two")
    assert json.dumps(z(linux.home / "two")) in baked.read_text(encoding="utf-8")


def test_install_stops_before_it_writes_when_fl_could_not_see_the_folder(linux, pfx, monkeypatch):
    monkeypatch.setattr(wine, "drives", lambda base: {"c": base / "drive_c"})
    linux.bin.clear()
    with pytest.raises(SystemExit, match="add a drive in winecfg"):
        install.install(notes_dir=linux.home / "notes")
    assert not install.targets()[0].exists()


def test_install_without_a_prefix_says_how_to_name_one(linux):
    with pytest.raises(SystemExit, match="set FL_MCP_WINEPREFIX to its folder"):
        install.install()


def test_the_doctor_names_the_prefix_and_what_is_missing(linux, pfx, ports, monkeypatch, capsys):
    def silent(self, req):
        raise bridge.FLError("no answer")

    monkeypatch.setattr(bridge.Bridge, "call", silent)
    assert cli._doctor() == 1
    out = capsys.readouterr().out
    assert "port 'FL MCP': found (Midi Through:Midi Through Port-0 14:0)" in out
    assert f"Wine        : {pfx} (/usr/bin/wine)" in out
    linux.bin.clear()
    cli._doctor()
    assert "Wine was not found" in capsys.readouterr().out


def test_setup_says_which_name_to_pick_in_fl(linux, pfx, ports, monkeypatch, capsys):
    monkeypatch.setattr(bridge.Bridge, "call", lambda self, req: {"fl": "25", "api": 1, "ver": 1})
    monkeypatch.setenv("FL_MCP_DIR", str(linux.home / "data"))
    with pytest.raises(SystemExit):
        cli.main(["setup", "--client", "cursor"])
    assert "select the Midi Through Port-0 port" in capsys.readouterr().out
    ports.names = []
    with pytest.raises(SystemExit):
        cli.main(["setup", "--client", "cursor"])
    assert "snd-seq-dummy" in capsys.readouterr().out


# ---- what drives an open FL


def test_the_open_project_is_read_from_the_window_titles(linux, monkeypatch):
    from fl_mcp import desk
    from fl_mcp.desk import Win
    from tests.fakedesk import BROWSER, FakeDesk

    box = (0, 0, 900, 600)
    main = Win(5, "Night drive.flp - FL Studio 2025", box, "fl64.exe")
    fake = FakeDesk(windows=[BROWSER, Win(4, "Mixer", box, "fl64.exe"), main])
    monkeypatch.setattr(install, "is_fl_running", lambda: True)
    monkeypatch.setattr(desk, "make_backend", lambda: fake)
    assert roundtrip.fl_windows() == [(main.title, "")]


def test_wine_processes_run_apart_from_the_server(linux, monkeypatch):
    """A real child: what the server is told on stdin and stdout must not reach it."""
    monkeypatch.undo()
    code = "import sys; print('x'); sys.exit(3 if sys.stdin.read() == '' else 4)"
    proc = render._WineProcess([sys.executable, "-c", code], dict(os.environ))
    assert proc.proc.wait(30) == 3 and proc.poll() == 3 and not proc.hidden
    assert proc.proc.stdout is None


@pytest.mark.skipif(not audio.available(), reason="the audio extra is not installed")
def test_pretending_to_be_linux_leaves_the_process_as_it_was():
    """In a process of its own, where nothing is loaded yet."""
    code = (
        "import platform, sys, pytest\n"
        "from tests.fakesystem import pretend\n"
        "real = sys.platform\n"
        "with pytest.MonkeyPatch.context() as patch:\n"
        "    pretend(patch, 'plan9')\n"
        "    assert sys.platform == 'plan9'\n"
        "    from fl_mcp import audio\n"
        "    audio._libs()\n"
        "    platform.platform(), platform.machine()\n"
        "assert sys.platform == real and 'plan9' not in platform.platform()\n"
        "import numpy, scipy.signal\n"
        "assert numpy.zeros(3).sum() == 0\n"
    )
    here = Path(__file__).parents[1]
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=here, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
