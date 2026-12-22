"""The macOS desktop backend against a pretend CoreGraphics and pretend command line programs."""

import ctypes
import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fl_mcp import desk, desk_mac, imaging, paths, render
from fl_mcp.desk import Combo, Desk, DeskError, Win
from fl_mcp.desk_mac import MacBackend
from tests.fakesystem import pretend

DOWN, UP, RIGHT_DOWN, RIGHT_UP, MOVED, DRAGGED = 1, 2, 3, 4, 5, 6
TITLE = "Night drive.flp - FL Studio 2025"


class Quartz:
    """CoreGraphics: an event is a dict here, and what is posted is kept."""

    def __init__(self):
        self.trusted = self.screen = True
        self.posted, self.made, self.freed = [], 0, 0
        self.idle = 4.256
        self.displays = [(0, 0, 1440, 900), (-1920, -100, 1920, 1080)]

    def event(self, **what):
        self.made += 1
        return what

    def AXIsProcessTrusted(self):
        return self.trusted

    def CGPreflightScreenCaptureAccess(self):
        return self.screen

    def CGEventCreate(self, source):
        return self.event()

    def CGEventGetLocation(self, event):
        return desk_mac.CGPoint(639.6, -12.2)

    def CGEventCreateMouseEvent(self, source, kind, at, button):
        return self.event(kind=kind, at=(at.x, at.y), button=button)

    def CGEventCreateScrollWheelEvent2(self, source, units, wheels, a, b, c):
        return self.event(kind="scroll", units=units, wheels=wheels, by=(a, b, c))

    def CGEventCreateKeyboardEvent(self, source, code, down):
        return self.event(kind="key", code=code, down=down)

    def CGEventKeyboardSetUnicodeString(self, event, count, chars):
        event["text"] = bytes(chars).decode("utf-16-le")
        assert count == len(chars)

    def CGEventSetIntegerValueField(self, event, field, value):
        event[f"field {field}"] = value

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventPost(self, tap, event):
        self.posted.append((None, event))

    def CGEventPostToPid(self, pid, event):
        self.posted.append((pid, event))

    def CGEventSourceSecondsSinceLastEventType(self, state, kind):
        assert (state, kind) == (1, 0xFFFFFFFF)
        return self.idle

    def CGGetActiveDisplayList(self, most, ids, count):
        for i in range(len(self.displays)):
            ids[i] = i
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = len(self.displays)
        return 0

    def CGDisplayBounds(self, i):
        x, y, w, h = self.displays[i]
        return desk_mac.CGRect(desk_mac.CGPoint(x, y), w, h)

    def CFRelease(self, event):
        self.freed += 1


@pytest.fixture
def mac(monkeypatch):
    cg, asked = Quartz(), []
    state = SimpleNamespace(
        cg=cg,
        asked=asked,
        front=[9, "Safari"],
        windows=[
            [40, 9, "Safari", "FL Studio 2025 review", 0, 0, 25, 1440, 875],
            [32, 55, "FL Studio 2025", "Piano roll - Kick", 3, 60, 80, 700, 500],
            [31, 55, "FL Studio 2025", TITLE, 0, 10, 30.5, 1200, 800],
            [2, 1, "Window Server", "Menubar", 24, 0, 0, 1440, 25],
        ],
        listed="",
        layout="com.apple.keylayout.US",
        size=(2400, 1600),
        fail={},
    )

    def run(cmd, timeout=15.0):
        asked.append(cmd)
        tool = cmd[0]
        if tool in state.fail:
            raise DeskError(state.fail[tool])
        if tool == "osascript" and cmd[1] == "-l":
            if desk_mac.LOOK in cmd:
                return json.dumps({"front": state.front, "windows": state.windows})
            assert cmd[4] == desk_mac.READ and Path(cmd[5]).read_bytes()[:4] == b"\x89PNG"
            return json.dumps([["FL MCP", 0.1, 0.5, 0.2, 0.05]])
        if tool == "osascript":
            return state.listed if desk_mac.LIST_WINDOWS in cmd else ""
        if tool == "screencapture":
            if state.size:
                w, h = state.size
                Path(cmd[-1]).write_bytes(imaging.encode_png(bytes(w * h * 3), w, h))
        if tool == "sips":
            w, h = state.size
            most = int(cmd[2])
            w, h = min(w, most), h * min(w, most) // w
            Path(cmd[-1]).write_bytes(imaging.encode_png(bytes(w * h * 3), w, h))
        if tool == "defaults":
            return state.layout
        if tool == "ioreg":
            return '    "HIDIdleTime" = 2500000000\n    "HIDIdleTimeDelta" = 5'
        return ""

    pretend(monkeypatch, "darwin")
    monkeypatch.setattr(desk_mac, "_quartz", lambda: cg)
    monkeypatch.setattr(desk_mac, "_run", run)
    monkeypatch.setattr(desk_mac.time, "sleep", lambda s: None)
    return state


def fl_window(backend):
    return next(w for w in backend.windows() if w.title == TITLE)


# ---- permissions


def test_a_missing_permission_is_named_with_its_settings_page(mac):
    backend = desk.make_backend()
    assert isinstance(backend, MacBackend) and backend.problems() == []
    mac.cg.trusted = mac.cg.screen = False
    keys, pictures = backend.problems()
    assert "Privacy & Security > Accessibility" in keys and "?Privacy_Accessibility" in keys
    assert "Privacy & Security > Screen Recording" in pictures
    assert "?Privacy_ScreenCapture" in pictures
    status = Desk(backend, lambda s: None, platform="darwin").status()
    assert status["problems"] == [keys, pictures]


def test_nothing_is_pretended_without_permission(mac):
    """macOS drops the input and hands out pictures without windows, and reports no error."""
    backend = MacBackend()
    fl = fl_window(backend)
    mac.cg.trusted = mac.cg.screen = False
    mac.asked.clear()
    for act in (
        lambda: backend.key(Combo((), "enter")),
        lambda: backend.type("x"),
        lambda: backend.mouse("click", 1, 2),
        lambda: backend.focus(fl),
    ):
        with pytest.raises(DeskError, match="Accessibility"):
            act()
    for look in (
        lambda: backend.capture((0, 0, 10, 10), 100),
        lambda: backend.capture_window(fl, 100),
        lambda: backend.ocr_window(fl),
    ):
        with pytest.raises(DeskError, match="Screen Recording"):
            look()
    assert not backend.post_key(fl, Combo((), "enter")) and not backend.restore_window(fl)
    assert mac.cg.posted == [] and mac.asked == []


def test_before_macos_10_15_no_permission_is_needed_to_see(mac, monkeypatch):
    monkeypatch.delattr(Quartz, "CGPreflightScreenCaptureAccess")
    assert MacBackend().problems() == [] and MacBackend().capture((0, 0, 9, 9), 100)


def test_a_refusal_by_osascript_names_the_permission(monkeypatch):
    def run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="osascript is not allowed (-1743)")

    monkeypatch.setattr(desk_mac.subprocess, "run", run)
    with pytest.raises(DeskError, match="Accessibility.*Automation"):
        desk_mac._osa("x")
    monkeypatch.undo()
    with pytest.raises(DeskError, match="no-such-program failed"):
        desk_mac._run(["no-such-program"])
    assert desk_mac._run([sys.executable, "-c", "print('ok')"]) == "ok"
    monkeypatch.setattr(desk_mac, "_run", lambda *a, **kw: "not json")
    with pytest.raises(DeskError, match="no answer"):
        desk_mac._jxa("x")


# ---- windows


def test_windows_come_front_first_and_fl_goes_by_one_name(mac):
    browser, roll, fl = MacBackend().windows()  # the menu bar is no window
    assert browser == Win(40, "FL Studio 2025 review", (0, 25, 1440, 875), "Safari")
    assert fl == Win(31, TITLE, (10, 30, 1200, 800), "FL Studio")
    assert roll.title == "Piano roll - Kick" and roll.process == "FL Studio"
    d = Desk(MacBackend(), lambda s: None, platform="darwin")
    assert d.find_fl().handle == 31


@pytest.mark.parametrize(
    "owner,fl",
    [("FL Studio", True), ("OsxFL", True), ("FL Studio 24", True), ("FL Studio Helper", False)],
)
def test_which_programs_are_fl(owner, fl):
    assert (desk_mac._app(owner) == "FL Studio") is fl


def test_the_window_in_front(mac):
    backend = MacBackend()
    assert backend.foreground().title == "FL Studio 2025 review"
    mac.front = [55, "FL Studio 2025"]
    assert backend.foreground().handle == 31  # not the roll, which floats above it
    mac.windows = []
    assert backend.foreground() == Win(0, "FL Studio 2025", (0, 0, 0, 0), "FL Studio")
    mac.front = None
    assert backend.foreground() is None


def test_minimized_and_untitled_windows_are_taken_from_system_events(mac):
    row = f"{TITLE}|10|30|1200|800|55"
    mac.listed = f"{row}\nnot a row\nA | B|x|1|2|3|4"
    del mac.windows[1:3]
    backend = MacBackend()
    browser, fl = backend.windows()
    assert fl == Win(-1, TITLE, (10, 30, 1200, 800), "FL Studio") and browser.process == "Safari"
    assert backend.capture_window(fl, 800) is None  # there is no picture of it
    backend.focus(fl)
    assert mac.asked[-1] == ["osascript", "-e", desk_mac.RAISE, "55", TITLE]
    mac.windows = [[31, 55, "FL Studio 2025", "", 0, 10, 30, 1200, 800]]
    assert backend.windows() == [Win(31, TITLE, (10, 30, 1200, 800), "FL Studio")]
    mac.fail["osascript"] = "no"
    with pytest.raises(DeskError):
        backend.windows()


def test_titles_are_data_and_never_become_part_of_a_script(mac):
    evil = 'x" & (do shell script "rm -rf ~") & "'
    mac.windows[1][3] = evil
    backend = MacBackend()
    fl = next(w for w in backend.windows() if w.title == evil)
    backend.focus(fl)
    backend.key(Combo((), '"'))
    backend.arm_piano_roll_script(evil, fl)
    scripts = [cmd[cmd.index("-e") + 1] for cmd in mac.asked if "-e" in cmd]
    assert len(scripts) == 4 and not any("rm -rf" in script for script in scripts)
    assert [cmd[-1] for cmd in mac.asked[-3:]] == [evil, '"', evil]


def test_the_users_window_comes_back(mac):
    backend = MacBackend()
    was = backend.foreground()
    assert backend.restore_window(was) and mac.asked[-1][-2:] == ["9", "FL Studio 2025 review"]
    assert backend.restore_window(Win(77, "?", (0, 0, 1, 1), "Notes"))
    assert mac.asked[-1][-1] == "Notes" and "activate" in mac.asked[-1][2]
    mac.fail["osascript"] = "gone"
    assert not backend.restore_window(was) and not backend.restore_window(None)


# ---- seeing


def test_the_screens_the_mouse_and_the_time_without_input(mac):
    backend = MacBackend()
    assert backend.screen() == (-1920, -100, 3360, 1080)
    assert backend.cursor() == (640, -12)
    assert backend.idle_seconds() == 4.26
    mac.cg.idle = -1.0
    assert backend.idle_seconds() == 2.5
    mac.fail["ioreg"] = "no"
    assert backend.idle_seconds() is None
    assert mac.cg.made == mac.cg.freed
    mac.cg.displays = []
    with pytest.raises(DeskError, match="no display"):
        backend.screen()


def test_a_picture_of_a_place_and_of_a_window_behind_others(mac):
    backend = MacBackend()
    png, w, h = backend.capture((-10, 20, 1200, 800), 1200)
    assert (w, h) == (1200, 800) and struct.unpack(">II", png[16:24]) == (1200, 800)
    assert mac.asked[0][:-1] == ["screencapture", "-x", "-t", "png", "-R", "-10,20,1200,800"]
    assert backend.capture_window(fl_window(backend), 600)[1:] == (600, 400)
    assert mac.asked[-2][:-1] == ["screencapture", "-x", "-t", "png", "-o", "-l", "31"]
    mac.size = None
    assert backend.capture_window(fl_window(backend), 600) is None
    with pytest.raises(DeskError, match="no picture"):
        backend.capture((0, 0, 9, 9), 100)
    mac.fail["screencapture"] = "could not create image from window"
    assert backend.capture_window(fl_window(backend), 600) is None


def test_words_are_placed_in_window_points_whatever_the_screens_density(mac):
    backend = MacBackend()
    (word,) = backend.ocr_window(fl_window(backend))  # 1200x800 points, 2400x1600 pixels
    assert word == {"text": "FL MCP", "line": "FL MCP", "x": 120, "y": 360, "w": 240, "h": 40}
    assert desk.find_text([word], "fl mcp") == (240, 380)
    assert not any(cmd[0] == "sips" for cmd in mac.asked)  # small text is read at full size


# ---- acting


def test_a_click_a_double_click_and_a_right_click(mac):
    backend = MacBackend()

    def events(*what):
        mac.cg.posted.clear()
        backend.mouse(*what)
        return [(e["kind"], e["button"], e.get("field 1")) for _, e in mac.cg.posted]

    assert events("move", 5, 6) == [(MOVED, 0, None)]
    assert events("click", 5, 6) == [(MOVED, 0, None), (DOWN, 0, 1), (UP, 0, 1)]
    assert events("double", 5, 6)[1:] == [(DOWN, 0, 1), (UP, 0, 1), (DOWN, 0, 2), (UP, 0, 2)]
    assert events("right", 5, 6)[1:] == [(RIGHT_DOWN, 1, 1), (RIGHT_UP, 1, 1)]
    assert all(e["at"] == (5, 6) for _, e in mac.cg.posted)
    assert mac.cg.made == mac.cg.freed
    with pytest.raises(DeskError, match="unknown mouse action 'fly'"):
        backend.mouse("fly", 1, 2)


def test_a_drag_goes_step_by_step(mac):
    MacBackend().mouse("drag", 0, 0, 100, -50)
    kinds = [e["kind"] for _, e in mac.cg.posted]
    assert kinds == [MOVED, DOWN, *[DRAGGED] * 10, UP]
    assert mac.cg.posted[2][1]["at"] == (10, -5) and mac.cg.posted[-1][1]["at"] == (100, -50)


def test_scrolling_counts_lines_and_up_is_positive(mac):
    MacBackend().mouse("scroll", 5, 6, amount=-3)
    assert mac.cg.posted[-1][1] == {"kind": "scroll", "units": 1, "wheels": 1, "by": (-3, 0, 0)}


def test_shortcuts_follow_the_keyboard_layout(mac):
    backend = MacBackend()
    backend.key(Combo(("cmd", "shift"), "s"))
    script, key = mac.asked[-1][-2:]
    assert key == "s" and "keystroke (item 1 of argv) using {command down, shift down}" in script
    backend.key(Combo(("alt",), "f9"))
    assert mac.asked[-1][-1].endswith("key code 101 using {option down}")
    backend.key(Combo((), "insert"))
    assert mac.asked[-1][-1].endswith("key code 114")


def test_every_named_key_has_a_code():
    assert desk.NAMED == set(desk_mac.KEYCODES)


def test_any_text_can_be_typed(mac):
    MacBackend().type("ş🎹\n")
    down = [e for _, e in mac.cg.posted if e["down"]]
    assert [e.get("text") for e in down] == ["ş", "🎹", None] and down[2]["code"] == 36
    assert all(pid is None and e["flags"] == 0 for pid, e in mac.cg.posted)
    assert len(mac.cg.posted) == 6


def test_keys_reach_fl_in_the_background(mac):
    backend = MacBackend()
    fl = fl_window(backend)
    assert backend.post_key(fl, Combo(("cmd", "alt"), "y"))
    assert [pid for pid, _ in mac.cg.posted] == [55, 55]
    down, up = (e for _, e in mac.cg.posted)
    assert down == {"kind": "key", "code": 16, "down": True, "flags": 0x180000}
    assert up["down"] is False
    assert backend.post_key(fl, Combo((), "escape"))


def test_a_letter_goes_to_the_background_only_on_a_layout_it_is_known_for(mac):
    backend = MacBackend()
    fl = fl_window(backend)
    mac.layout = "com.apple.keylayout.French"
    assert not backend.post_key(fl, Combo(("cmd",), "a"))
    mac.layout = "com.apple.keylayout.USExtended"
    assert not backend.post_key(fl, Combo(("cmd",), "a"))
    mac.layout = "com.apple.keylayout.US"
    assert not backend.post_key(fl, Combo(("cmd",), "+"))
    mac.fail["defaults"] = "does not exist"
    assert not backend.post_key(fl, Combo(("cmd",), "a"))
    assert not backend.post_key(Win(999, "", (0, 0, 1, 1), ""), Combo((), "enter"))
    assert mac.cg.posted == []


# ---- FL Studio's menus


def test_the_script_starts_from_the_menu_bar(mac, monkeypatch):
    backend = MacBackend()
    fl = fl_window(backend)
    said = []
    monkeypatch.setattr(desk_mac, "_osa", lambda *a: said.append(a) or "ok")
    assert backend.arm_piano_roll_script("FL MCP", fl)
    assert said == [(desk_mac.RUN_FROM_MENU_BAR, "55", "FL MCP")]
    assert not backend.arm_piano_roll_script("FL MCP", None)


def test_the_script_starts_from_the_piano_rolls_own_menu(mac, monkeypatch):
    backend = MacBackend()
    roll = next(w for w in backend.windows() if w.title.startswith("Piano roll"))
    menu = [90, 55, "FL Studio 2025", "", 101, 82, 130, 200, 400]
    clicks = []
    post = mac.cg.CGEventPost

    def on_post(tap, event):
        post(tap, event)
        if event["kind"] == DOWN:
            clicks.append(event["at"])
            if event["at"] == (82, 124):
                mac.windows.insert(0, menu)
            elif menu in mac.windows:
                mac.windows.remove(menu)

    mac.cg.CGEventPost = on_post
    assert backend.arm_piano_roll_script("FL MCP", roll)
    # the words lie at (120, 360) in a window of 1200x800, so at (20, 180) in one of 200x400
    assert clicks == [(82, 124), (82 + 40, 130 + 190)]
    assert menu not in mac.windows


def test_the_main_window_is_not_clicked_for_a_menu(mac):
    backend = MacBackend()
    assert not backend.arm_piano_roll_script("FL MCP", fl_window(backend))
    assert mac.cg.posted == []


def test_no_menu_spot_lies_on_the_window_buttons():
    assert all(y > 30 for _, y in desk_mac.SPOTS)


# ---- opening a project


@pytest.fixture
def opened(monkeypatch, tmp_path):
    app = tmp_path / "FL Studio 2025.app"
    app.mkdir()
    log = []
    answer = SimpleNamespace(returncode=0, stderr="")
    pretend(monkeypatch, "darwin")
    monkeypatch.setattr(paths, "fl_install_dirs", lambda: [tmp_path / "Data", app])
    monkeypatch.setattr(render.subprocess, "run", lambda cmd, **kw: log.append(cmd) or answer)
    return SimpleNamespace(app=str(app), log=log, answer=answer, song=tmp_path / "-a; rm x.flp")


def test_a_project_opens_in_the_installed_fl(opened):
    opened.song.write_bytes(b"FLhd")
    assert render.launch_fl(opened.song)["launched"]
    render.open_on_mac(opened.song, behind=True)
    song = str(opened.song)
    assert opened.log == [
        ["open", "-a", opened.app, song],
        ["open", "-g", "-a", opened.app, song],
    ]
    opened.answer.returncode, opened.answer.stderr = 1, "Unable to find application"
    with pytest.raises(ValueError, match="Unable to find application.*FL_MCP_FL_DIR"):
        render.open_on_mac()


@pytest.mark.parametrize("mode,flag", [("polite", True), ("stealth", True), ("foreground", False)])
def test_the_desk_opens_a_project_behind_the_users_window(mac, opened, monkeypatch, mode, flag):
    monkeypatch.setenv("FL_MCP_DESKTOP", mode)
    opened.song.write_bytes(b"FLhd")
    d = Desk(MacBackend(), lambda s: None, platform="darwin")
    try:
        d.open_project(opened.song)
    except DeskError:  # the pretend window list never shows the new title
        pass
    assert ("-g" in opened.log[0]) is flag and opened.log[0][-1] == str(opened.song)
