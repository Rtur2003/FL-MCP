"""The Linux desktop backend against a pretend X server that answers xdotool, xprop, import and
tesseract the way their manuals say."""

import struct
import sys
from types import SimpleNamespace

import pytest

from fl_mcp import desk, desk_linux, imaging, popupkeys, uiload, wine
from fl_mcp.desk import Combo, Desk, DeskError, Win
from fl_mcp.desk_linux import X11Backend
from tests.fakesystem import pretend

TOOLS = ("xdotool", "xprop", "import", "tesseract", "xprintidle")
MAIN, ROLL, OTHER = 0x3A00001, 0x3A00002, 0x1200007


class X:
    """Windows as [title, class, rect, state]; `order` is the stack, the front one last."""

    def __init__(self):
        self.wins = {
            OTHER: ["Docs | Browser", "Firefox", (0, 0, 1920, 1040), ""],
            MAIN: ["Night drive.flp - FL Studio 2025", "fl64.exe", (100, 50, 1600, 900), ""],
        }
        self.order = [MAIN, OTHER]
        self.menus = {}
        self.active = OTHER
        self.sent = []
        self.fail = set()
        self.on_click = self.on_key = lambda *a: None
        self.words = ""

    def look(self, handle):
        if handle in self.wins:
            return self.wins[handle]
        return ["", "fl64.exe", self.menus[handle], ""]

    def run(self, *cmd, timeout=10.0):
        tool, args = cmd[0], list(cmd[1:])
        if tool in self.fail or any(a in self.fail for a in args):
            raise DeskError(f"{tool}: it failed")
        return getattr(self, tool)(args)

    def xprop(self, args):
        if args[0] == "-root":
            ids = ", ".join(hex(h) for h in self.order)
            return f"_NET_CLIENT_LIST_STACKING(WINDOW): window id # {ids}\n".encode()
        handle = int(args[1])
        if handle not in self.wins and handle not in self.menus:
            raise DeskError("xprop: no such window")
        _, name, _, state = self.look(handle)
        return (f'WM_CLASS(STRING) = "{name}", "{name}"\n_NET_WM_STATE(ATOM) = {state}\n').encode()

    def import_(self, args):
        w = h = 0
        if args[args.index("-window") + 1] == "root":
            w, h = map(int, args[args.index("-crop") + 1].split("+")[0].split("x"))
        else:
            w, h = self.look(int(args[args.index("-window") + 1]))[2][2:]
        size = args[args.index("-resize") + 1]
        if size.endswith("x>"):
            most = int(size[:-2])
            w, h = min(w, most), h * min(w, most) // w
        self.sent.append(("import", *args))
        return imaging.encode_png(bytes(w * h * 3), w, h)

    def xprintidle(self, args):
        return b"4250\n"

    def xdotool(self, args):
        what = args[0]
        if what == "getwindowname":
            handle = int(args[1])
            title, _, (x, y, w, h), _ = self.look(handle)
            return (
                f"{title}\nWINDOW={handle}\nX={x}\nY={y}\nWIDTH={w}\nHEIGHT={h}\nSCREEN=0\n"
            ).encode()
        if what in ("getactivewindow", "getwindowfocus"):
            return f"{self.active}\n".encode()
        if what == "getmouselocation":
            return b"X=640\nY=-12\nSCREEN=0\nWINDOW=1\n"
        if what == "getdisplaygeometry":
            return b"3840 1080\n"
        if what == "search":
            found = [*self.wins, *self.menus] if "--class" in args else list(self.wins)
            return "".join(f"{h}\n" for h in found).encode()
        self.sent.append(tuple(args))
        if what == "windowactivate" and int(args[-1]) in self.wins:
            self.active = int(args[-1])
        if what == "mousemove" and "click" in args:
            self.on_click(int(args[1]), int(args[2]))
        if what == "key":
            self.on_key(args[-1])
        return b""


setattr(X, "import", X.import_)


@pytest.fixture
def x(monkeypatch):
    screen, bin_ = X(), {tool: f"/usr/bin/{tool}" for tool in TOOLS}
    screen.bin = bin_
    for name in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    pretend(monkeypatch, "linux")
    monkeypatch.setattr(desk_linux.shutil, "which", bin_.get)
    monkeypatch.setattr(desk_linux, "_run", screen.run)
    monkeypatch.setattr(desk_linux, "_ask_x", lambda question: None)
    monkeypatch.setattr(desk_linux.time, "sleep", lambda s: None)
    return screen


# ---- whether it can work here


@pytest.mark.parametrize(
    "env,drop,said",
    [
        ({"XDG_SESSION_TYPE": "wayland"}, (), "choose the X11"),
        ({"WAYLAND_DISPLAY": "wayland-0"}, (), "choose the X11"),
        ({"DISPLAY": ""}, (), "DISPLAY is not set"),
        ({}, ("xdotool", "xprop"), "xdotool and xprop not found: sudo apt-get install"),
    ],
)
def test_what_stops_it_is_said_with_the_way_out(x, monkeypatch, env, drop, said):
    x.bin["apt-get"] = "/usr/bin/apt-get"
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    for tool in drop:
        del x.bin[tool]
    with pytest.raises(DeskError, match="desktop control is not available") as info:
        desk.make_backend()
    assert said in str(info.value)


def test_an_x11_session_with_a_wayland_socket_is_fine(x, monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    assert isinstance(desk.make_backend(), X11Backend)


def test_programs_that_add_something_are_named_by_what_is_lost(x):
    assert X11Backend().problems() == []
    x.bin["pacman"] = "/usr/bin/pacman"
    for tool in ("import", "tesseract", "xprintidle"):
        del x.bin[tool]
    pictures, script, idle = X11Backend().problems()
    assert "no pictures" in pictures and "sudo pacman -S imagemagick" in pictures
    assert "by hand" in script and "tesseract-data-eng" in script
    assert "polite mode" in idle and "xprintidle" in idle
    status = Desk(X11Backend(), lambda s: None, platform="linux").status()
    assert len(status["problems"]) == 3


def test_a_program_that_fails_or_is_missing_is_named(monkeypatch):
    with pytest.raises(DeskError, match="no-such-program not found: install no-such-program"):
        desk_linux._run("no-such-program")
    with pytest.raises(DeskError, match="bad luck"):
        desk_linux._run(sys.executable, "-c", "import sys; sys.exit('bad luck')")
    with pytest.raises(DeskError, match="exit code 3"):
        desk_linux._run(sys.executable, "-c", "raise SystemExit(3)")
    with pytest.raises(DeskError, match="failed: .*timed out"):
        desk_linux._run(sys.executable, "-c", "import time; time.sleep(9)", timeout=0.3)
    assert desk_linux._text(sys.executable, "-c", "print('ok')").strip() == "ok"


# ---- windows


def test_windows_are_listed_front_first_with_title_place_and_program(x):
    front, fl = X11Backend().windows()
    assert front == Win(OTHER, "Docs | Browser", (0, 0, 1920, 1040), "Firefox")
    assert fl == Win(MAIN, "Night drive.flp - FL Studio 2025", (100, 50, 1600, 900), "fl64.exe")
    d = Desk(X11Backend(), lambda s: None, platform="linux")
    assert d.find_fl() == fl


def test_a_window_that_has_gone_is_left_out(x):
    x.order.insert(0, 0x999)
    assert len(X11Backend().windows()) == 2


def test_without_a_window_manager_the_visible_windows_are_searched(x):
    x.order.clear()
    assert {w.handle for w in X11Backend().windows()} == {MAIN, OTHER}
    x.fail.add("search")
    assert X11Backend().windows() == []


def test_a_browser_tab_about_fl_is_not_fl(x):
    x.wins[OTHER][0] = "FL Studio 2025 - Firefox"
    d = Desk(X11Backend(), lambda s: None, platform="linux")
    assert d.find_fl().handle == MAIN
    del x.wins[MAIN]
    x.order.remove(MAIN)
    assert d.find_fl() is None


def test_focus_is_checked_and_falls_back(x):
    backend = X11Backend()
    fl = backend.windows()[1]
    assert backend.focus(fl) and x.sent == [("windowactivate", "--sync", str(MAIN))]
    x.active = OTHER
    x.fail.add("windowactivate")
    x.sent.clear()
    assert not backend.focus(fl)
    assert x.sent == [("windowraise", str(MAIN), "windowfocus", str(MAIN))]
    x.bin["wmctrl"] = "/usr/bin/wmctrl"

    def wmctrl(args):
        x.active = int(args[-1], 16)
        return b""

    x.wmctrl = wmctrl
    assert backend.focus(fl)
    backend.send_to_back(fl)
    assert x.sent[-1] == ("windowlower", str(MAIN))


# ---- seeing


def test_the_screen_the_mouse_and_the_time_without_input(x, monkeypatch):
    backend = X11Backend()
    assert backend.screen() == (0, 0, 3840, 1080)
    assert backend.cursor() == (640, -12)
    assert backend.idle_seconds() == 4.25
    del x.bin["xprintidle"]
    assert backend.idle_seconds() is None
    monkeypatch.setattr(desk_linux, "_ask_x", lambda q: 900 if q is desk_linux._idle_ms else None)
    assert backend.idle_seconds() == 0.9


def test_a_picture_of_a_place_on_the_screen(x):
    png, w, h = X11Backend().capture((10, 20, 800, 400), 400)
    assert (w, h) == (400, 200) and struct.unpack(">II", png[16:24]) == (400, 200)
    assert x.sent == [
        ("import", "-silent", "-window", "root", "-crop", "800x400+10+20", "+repage", "-resize",
         "400x>", "png24:-")
    ]  # fmt: skip


def test_a_window_is_pictured_only_when_its_own_pixels_are_there(x, monkeypatch):
    backend = X11Backend()
    browser, fl = backend.windows()
    assert backend.capture_window(browser, 1000)[1] == 1000
    assert backend.capture_window(fl, 1000) is None  # the browser covers it
    x.wins[OTHER][3] = "_NET_WM_STATE_HIDDEN"
    assert backend.capture_window(fl, 1000)[1] == 1000
    assert backend.capture_window(browser, 1000) is None  # minimized
    x.wins[OTHER][3] = ""
    monkeypatch.setattr(desk_linux, "_ask_x", lambda q: q is desk_linux._composited)
    assert backend.capture_window(fl, 1000)[1] == 1000
    del x.bin["import"]
    assert backend.capture_window(fl, 1000) is None


def test_the_words_in_a_window_come_with_their_places(x, monkeypatch):
    head = "level page_num block_num par_num line_num word_num left top width height conf text"
    rows = [
        "1 1 0 0 0 0 0 0 600 300 -1 ",
        "5 1 1 1 1 1 30 60 90 30 96 Riff",
        "5 1 1 1 1 2 150 60 120 30 95 machine",
        "5 1 2 1 1 1 30 120 60 30 90 FL",
    ]
    tsv = "\n".join("\t".join(r.split(" ", 11)) for r in (head, *rows))
    asked = []

    def run(cmd, **kw):
        asked.append((cmd, kw["input"][:4]))
        return SimpleNamespace(stdout=tsv.encode(), returncode=0)

    monkeypatch.setattr(desk_linux.subprocess, "run", run)
    backend = X11Backend()
    words = backend.ocr_window(backend.windows()[1])
    assert asked == [(["tesseract", "stdin", "stdout", "--psm", "11", "tsv"], b"\x89PNG")]
    assert words[1] == {
        "text": "machine",
        "line": "Riff machine",
        "x": 50,
        "y": 20,
        "w": 40,
        "h": 10,
    }
    assert desk.find_text(words, "fl") == (20, 45)


# ---- acting


@pytest.mark.parametrize(
    "combo,sent",
    [
        (Combo(("ctrl", "shift"), "r"), "ctrl+shift+r"),
        (Combo((), "pagedown"), "Next"),
        (Combo(("alt",), "+"), "alt+U002B"),
        (Combo((), "ş"), "U015F"),
        (Combo((), "f9"), "F9"),
    ],
)
def test_keys_go_out_by_their_x11_names(x, combo, sent):
    X11Backend().key(combo)
    assert x.sent == [("key", "--delay", "20", sent)]


def test_every_named_key_has_an_x11_name():
    assert desk.NAMED <= set(desk_linux.KEYS)


def test_text_is_never_read_as_an_option_or_by_a_shell(x):
    X11Backend().type("--file /etc/passwd; $(rm)")
    assert x.sent == [("type", "--delay", "12", "--", "--file /etc/passwd; $(rm)")]


def test_the_mouse(x):
    backend = X11Backend()
    move = ("mousemove", "5", "6", "sleep", "0.04")
    backend.mouse("move", 5, 6)
    backend.mouse("click", 5, 6)
    backend.mouse("right", 5, 6)
    backend.mouse("double", 5, 6)
    backend.mouse("scroll", 5, 6, amount=3)
    backend.mouse("scroll", 5, 6, amount=-2)
    backend.mouse("scroll", 5, 6, amount=0)
    assert x.sent == [
        move,
        (*move, "click", "1"),
        (*move, "click", "3"),
        (*move, "click", "--repeat", "2", "--delay", "60", "1"),
        (*move, "click", "--repeat", "3", "--delay", "20", "4"),
        (*move, "click", "--repeat", "2", "--delay", "20", "5"),
        move,
    ]
    with pytest.raises(DeskError, match="unknown mouse action 'fly'"):
        backend.mouse("fly", 1, 2)


def test_a_drag_goes_step_by_step_and_never_leaves_the_button_down(x):
    backend = X11Backend()
    backend.mouse("drag", 0, 0, 100, -50)
    sent = x.sent[0]
    assert sent[5:7] == ("mousedown", "1") and sent[-2:] == ("mouseup", "1")
    assert sent[-5:-2] == ("mousemove", "100", "-50") and sent.count("mousemove") == 11
    x.sent.clear()
    x.fail.add("mousedown")
    with pytest.raises(DeskError, match="it failed"):
        backend.mouse("drag", 0, 0, 100, 50)
    assert x.sent == [("mouseup", "1")]


# ---- FL Studio's menus


def roll_with_menus(x, monkeypatch):
    """The piano roll's menu: arrow > Tools > Scripting > the script."""
    x.wins[ROLL] = ["Piano roll - Kick", "fl64.exe", (300, 200, 700, 500), ""]
    x.order.append(ROLL)
    text = {901: "Tools", 902: "Scripting", 903: "FL MCP"}

    def ocr(self, win):
        return [
            {"text": text[win.handle], "line": text[win.handle], "x": 8, "y": 40, "w": 60, "h": 12}
        ]

    monkeypatch.setattr(X11Backend, "ocr_window", ocr)
    return Win(ROLL, "Piano roll - Kick", (300, 200, 700, 500), "fl64.exe")


def test_the_script_starts_from_the_piano_rolls_menu(x, monkeypatch):
    roll = roll_with_menus(x, monkeypatch)
    started = []

    def click(px, py):
        if (px, py) == (317, 215):
            x.menus[901] = (317, 230, 200, 400)
        elif 903 in x.menus:
            started.append((px, py))
            x.menus.clear()

    plain = x.xdotool

    def xdotool(args):
        out = plain(args)
        if args[0] == "mousemove" and "click" not in args:
            x.menus[902 if 902 not in x.menus else 903] = (500, 260, 180, 300)
        return out

    x.on_click, x.xdotool = click, xdotool
    assert X11Backend().arm_piano_roll_script("FL MCP", roll)
    assert started == [(538, 306)] and not x.menus


def test_a_menu_without_the_script_is_closed_again(x, monkeypatch):
    roll = roll_with_menus(x, monkeypatch)
    monkeypatch.setattr(X11Backend, "ocr_window", lambda self, win: [])
    x.on_click = lambda px, py: x.menus.update({901: (px, py, 200, 400)})
    x.on_key = lambda key: x.menus.clear() if key == "Escape" else None
    assert not X11Backend().arm_piano_roll_script("FL MCP", roll)
    assert not x.menus and sum(s[0] == "key" for s in x.sent) == 3


def test_no_menu_is_opened_in_the_main_window_or_without_tesseract(x, monkeypatch):
    roll = roll_with_menus(x, monkeypatch)
    main = X11Backend().windows()[-1]
    assert main.handle == MAIN and not X11Backend().arm_piano_roll_script("FL MCP", main)
    del x.bin["tesseract"]
    assert not X11Backend().arm_piano_roll_script("FL MCP", roll)
    assert x.sent == []


def test_menus_are_what_the_window_manager_does_not_know(x):
    x.menus = {901: (10, 10, 200, 300), 902: (0, 0, 1, 1)}
    assert [w.handle for w in X11Backend().popups("fl64.exe")] == [901]
    x.fail.add("search")
    assert X11Backend().popups("fl64.exe") == []


@pytest.fixture
def shared(x, monkeypatch):
    monkeypatch.setenv("FL_MCP_DESKTOP", "polite")
    monkeypatch.setattr(popupkeys, "_user32", lambda: None)
    desk.use(Desk(X11Backend(), lambda s: None, platform="linux"))
    yield x
    desk.use(None)


def test_fls_menu_is_answered_with_keys_while_fl_is_in_front(shared):
    x = shared
    x.active, x.menus = MAIN, {901: (10, 10, 200, 300)}
    x.on_key = lambda key: x.menus.clear() if key == "Return" else None
    assert popupkeys.confirm()
    assert [s[-1] for s in x.sent] == ["Home", "Return"]
    x.sent.clear()
    x.menus = {901: (10, 10, 200, 300)}
    x.on_key = lambda key: x.menus.clear() if key == "Escape" else None
    assert popupkeys.dismiss() and [s[-1] for s in x.sent] == ["Escape"]


def test_no_key_goes_to_another_program(shared, monkeypatch):
    x = shared
    x.menus = {901: (10, 10, 200, 300)}
    assert not popupkeys.confirm() and not popupkeys.dismiss()  # the browser is in front
    x.menus = {}
    assert not popupkeys.confirm() and popupkeys.dismiss()  # nothing is open
    monkeypatch.setenv("FL_MCP_DESKTOP", "stealth")
    x.active, x.menus = MAIN, {901: (10, 10, 200, 300)}
    assert not popupkeys.confirm()
    assert x.sent == []


def test_a_plugin_loads_through_the_menu_and_the_users_window_comes_back(shared, fl):
    x = shared
    fl.fake.popup_mode = True

    def key(name):
        if name == "Return" and fl.fake.confirm_menu():
            x.menus.clear()
        elif name == "Escape":
            x.menus.clear()

    def call(req):
        out = fl.call(req)
        if req.get("b") == "enter" or req.get("a") == "browser":
            x.menus = {901: (10, 10, 200, 300)}
        return out

    x.on_key = key
    got = uiload.load(call, "Fruity Limiter", track=3)
    assert got["loaded"][0]["plugin"] == "Fruity Limiter"
    assert [s for s in x.sent if s[0] == "windowactivate"][0][-1] == str(MAIN)
    assert x.active == OTHER


def test_the_x_server_is_asked_nothing_when_it_cannot_be_reached(monkeypatch):
    def gone(name):
        raise OSError(name)

    monkeypatch.setattr(desk_linux.ctypes, "CDLL", gone)
    assert desk_linux._ask_x(lambda x, display: 1) is None


def test_the_hint_for_a_program_no_package_is_known_for(monkeypatch):
    monkeypatch.setattr(wine.shutil, "which", lambda name: None)
    assert wine.install_hint("xdotool", "xprop") == "install xdotool, xprop"
