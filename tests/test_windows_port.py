"""Windows port. The first part is plain logic and runs on every OS; the second part drives a real Windows desktop."""
import ctypes
import os
import sys
import threading
import time

import numpy as np
import pytest

from opendive.capture import Frame, ScreenCapture
from opendive.geometry import Region
from opendive.input import DryRunBackend, InputController, _dense_path
from opendive.platforms.windows import hotkeys, launcher, prompts, process
from opendive.platforms.windows.inputs import resolve_key, to_absolute, utf16_units

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows desktop")

APPS = {"spotify": "spotify.lnk", "google chrome": "chrome.lnk", "github desktop": "ghd.lnk", "steam": "steam.lnk",
        "visual studio code": "code.lnk", "slack": "slack.lnk"}


@pytest.fixture
def index():
    return launcher.AppIndex(app_paths=APPS)


# --------------------------------------------------------------------------- instant commands

@pytest.mark.parametrize("text, step", [
    ("open spotify", ("app", ["spotify.lnk"])),
    ("open the slack app", ("app", ["slack.lnk"])),
    ("launch chrome", ("app", ["chrome.lnk"])),
    ("open vs code", ("app", ["code.lnk"])),
    ("open notepad", ("app", ["notepad.exe"])),
    ("open settings", ("app", ["ms-settings:"])),
    ("open youtube", ("url", "https://www.youtube.com/")),
    ("open github.com", ("url", "https://github.com")),
    ("maximize", ("showwindow", 3)),
    ("minimize", ("showwindow", 6)),
    ("redo", ("keys", ["ctrl", "y"])),
])
def test_instant_commands(index, text, step):
    assert launcher.parse_fast_windows(text, index=index).steps[0] == step


def test_site_beats_a_longer_app_name(index):
    assert launcher.parse_fast_windows("open github", index=index).steps[0][0] == "url"
    assert index.find("github") == "ghd.lnk" and index.find("github", prefix=False) is None


def test_unclear_or_guide_requests_go_to_the_model(index):
    for t in ("open the third email from the top", "where is the spotify icon", "open nosuchprogram"):
        assert launcher.parse_fast_windows(t, index=index) is None


def test_start_menu_index(tmp_path):
    for rel in ("Tool.lnk", "Vendor/Big App.lnk", "Vendor/Uninstall Big App.lnk", "Chrome Apps/YouTube.lnk"):
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).touch()
    assert set(launcher.AppIndex(folders=[tmp_path])._apps) == {"tool", "big app"}


@pytest.mark.parametrize("bad", [r"C:\Windows\System32\calc.exe", "file:///C:/x.exe", "ms-settings:", "javascript:alert(1)",
                                 r"\\server\share\x.exe", "https://", "", 'https://a.com/" --flag'])
def test_only_web_links_are_opened(monkeypatch, bad):
    monkeypatch.setattr(launcher, "_start", lambda *a: pytest.fail(f"started {a}"))
    with pytest.raises(ValueError):
        launcher.open_target(bad)


def test_web_links_are_opened(monkeypatch):
    got = []
    monkeypatch.setattr(launcher, "_start", lambda what, *a: got.append(what))
    for t in ("github.com", "https://x.com/a?b=c#d", "mailto:a@b.co"):
        launcher.open_target(t)
    assert got == ["https://github.com", "https://x.com/a?b=c#d", "mailto:a@b.co"]


def test_volume_steps():
    assert launcher.new_volume(0.5, "+10%") == pytest.approx(0.6)
    assert launcher.new_volume(0.05, "-10%") == 0 and launcher.new_volume(0.95, "+10%") == 1
    assert launcher.new_volume(0.9, "40%") == pytest.approx(0.4)


# --------------------------------------------------------------------------- keys, coordinates

def test_accelerators():
    assert hotkeys.pretty_accel("<Control><Shift>space") == "Ctrl+Shift+Space"
    assert hotkeys.accel_to_win("<Control><Shift>space") == (0x2 | 0x4, 0x20)
    assert hotkeys.accel_to_win("<Super><Shift>t") == (0x8 | 0x4, ord("T"))


def test_double_escape_counts_physical_presses_only():
    injected = [False]
    w = hotkeys.EscWatcher(lambda: injected[0])
    assert not w.event(True, True, 0.0)
    assert not w.event(True, True, 0.05)                 # key repeat
    assert not w.event(False, True, 0.1)
    assert w.event(True, True, 0.2)
    injected[0] = True
    w = hotkeys.EscWatcher(lambda: injected[0])
    assert not any(w.event(d, False, t) for d, t in ((True, 1.0), (False, 1.05), (True, 1.1)))   # OpenDive's own Esc


def test_keys_and_text_units():
    assert resolve_key("Return")[0] == 0x0D and resolve_key("super")[0] == 0x5B
    assert utf16_units("a") == [0x61] and utf16_units("✨") == [0x2728] and len(utf16_units("🚀")) == 2


@pytest.mark.parametrize("vs", [(0, 0, 1920, 1080), (-1920, -200, 4480, 1440), (0, 0, 3840, 2160)])
def test_absolute_coordinates_hit_the_pixel(vs):
    """Windows converts back with a truncating division: every pixel must survive the round trip."""
    x0, y0, w, h = vs
    for x in range(x0, x0 + w, 7):
        ax, _ = to_absolute(x, y0, vs)
        assert (ax * w) // 65536 + x0 == x
    for y in range(y0, y0 + h, 7):
        _, ay = to_absolute(x0, y, vs)
        assert (ay * h) // 65536 + y0 == y


def test_dense_drag_path_keeps_corners():
    p = _dense_path([(0, 0), (200, 0), (200, 90)])
    assert p[-1] == (200, 90) and (200, 0) in p and len(p) >= 6
    steps = [abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip([(0, 0)] + p, p)]
    assert max(steps) <= 46


def test_settle_and_dense_drag_are_opt_in():
    def drag(**attrs):
        b = DryRunBackend(start=(10, 10))
        for k, v in attrs.items():
            setattr(b, k, v)
        c = InputController(b, glide_ms=0, type_delay_ms=0, snapback=True)
        c.drag([(100, 100), (500, 100)])
        return [e for e in b.events if e[0] == "move"]
    assert len(drag(dense_drag=True)) > len(drag()) + 5


# --------------------------------------------------------------------------- frames, config, prompts, process

def test_unchanged_screen_keeps_its_content_id():
    img = [np.zeros((4, 4, 4), np.uint8)]

    class Backend:
        region = Region(0, 0, 4, 4)
        name = "t"

        def grab(self):
            return img[0]

        def close(self):
            pass
    cap = ScreenCapture(Backend())
    a, b = cap.grab_now(), cap.grab_now()
    assert a.id != b.id and a.content_id == b.content_id == a.id
    img[0] = np.ones((4, 4, 4), np.uint8)
    c = cap.grab_now()
    assert c.content_id == c.id
    assert Frame(7, 0, 0, Region(0, 0, 4, 4), img[0]).content_id == 7


def test_placeholder_key_is_no_key(tmp_path, monkeypatch):
    from opendive import config

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    p = tmp_path / "c.toml"
    p.write_text(config.SAMPLE_CONFIG, encoding="utf-8")
    assert config.load_config(p).api_key == ""
    config.persist_settings({"api_key": "sk-real"}, p, table="openai")
    assert config.load_config(p).api_key == "sk-real"


def test_prompts_talk_about_windows():
    from opendive import gemini
    from opendive import host

    if sys.platform.startswith("linux"):
        assert host.localize_prompt("the user's real Ubuntu Linux desktop (X11)") == "the user's real Ubuntu Linux desktop (X11)"
    for t in (gemini.BACKEND_PROMPT, gemini.LIVE_INSTRUCTIONS, gemini.GEMINI_PROMPT):
        w = prompts.localize_prompt(t)
        assert "Linux" not in w and "X11" not in w and "XFCE" not in w and "super" not in w.lower().split()


def test_autostart_command_is_quoted(monkeypatch, tmp_path):
    exe = tmp_path / "My Apps" / "python.exe"
    exe.parent.mkdir()
    exe.touch()
    exe.with_name("pythonw.exe").touch()
    monkeypatch.setattr(sys, "executable", str(exe))
    assert process.autostart_command() == f'"{exe.with_name("pythonw.exe")}" -m opendive --background'


# --------------------------------------------------------------------------- setup window

@pytest.fixture
def setup_window(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from opendive.platforms.windows import settings_ui as ui
    from opendive.settings_app import Store

    monkeypatch.setattr(ui.MicMeter, "start", lambda self: None)
    p = tmp_path / "config.toml"
    p.write_text('[openai]\napi_key = "sk-..."   # mine\n[opendive]\n', encoding="utf-8")
    app = ui.make_app()
    win = ui.Window(Store(p), onboarding=True)

    def pump(cond, timeout=5.0):
        t = time.monotonic() + timeout
        while not cond() and time.monotonic() < t:
            app.processEvents()
            time.sleep(0.01)
        assert cond()
    yield ui, win, p, pump
    win.close()


def test_first_run_setup(setup_window, monkeypatch):
    from opendive.config import load_config

    ui, win, path, pump = setup_window
    ob = win.setup
    monkeypatch.setattr(ui, "validate_key", lambda prov, key, url: (key == "sk-good", "Key works" if key == "sk-good" else "Key rejected"))
    assert ob.step == "welcome"
    ob.go(1)
    assert ob.step == "key" and not ob.next.isEnabled()
    ob.key.edit.setText("sk-bad")
    ob.go(1)
    pump(lambda: "rejected" in ob.key.result.text())
    assert ob.step == "key" and load_config(path).api_key == ""          # a rejected key is never saved
    ob.key.edit.setText("  sk-good\n")
    ob.go(1)
    pump(lambda: ob.step == "permissions")
    assert load_config(path).api_key == "sk-good" and "# mine" in path.read_text(encoding="utf-8")
    assert not ob.next.isEnabled()                                       # both permissions are needed
    for b in ob.pages.currentWidget().findChildren(ui.QPushButton):
        if b.text() == "Allow":
            b.click()
    assert ob.next.isEnabled()
    ob.go(1)
    assert ob.step == "try" and not load_config(path).settings_first_run_done
    ob.go(1)
    assert load_config(path).settings_first_run_done


@pytest.fixture
def windows_config(monkeypatch):
    from opendive import config

    monkeypatch.setattr(config, "IS_WINDOWS", True)
    for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)


def pick(combo, value):
    combo.setCurrentIndex(combo.findData(value))


def test_setup_with_claude(windows_config, setup_window, monkeypatch):
    from opendive.config import load_config

    ui, win, path, pump = setup_window
    ob = win.setup
    ob.show_step("key")
    pick(ob.picker.combo, "anthropic")
    assert load_config(path).provider == "openai" and "cannot hear" in ob.deaf.text() and not ob.next.isEnabled()

    async def check(name, key, url, model):
        return (key == "good", "Works" if key == "good" else "Claude did not accept the API key.", ["claude-opus-5-6", "claude-haiku-5-5"], "claude-opus-5-6")
    monkeypatch.setattr(ui.providers, "check", check)
    ob.key.edit.setText("bad")
    ob.go(1)
    pump(lambda: "did not accept" in ob.key.result.text())
    assert ob.step == "key" and load_config(path).provider == "openai" and "anthropic" not in path.read_text(encoding="utf-8")
    ob.key.edit.setText("good")
    ob.go(1)
    pump(lambda: ob.step == "permissions")
    c = load_config(path)
    assert c.provider == "anthropic" and c.providers["anthropic"] == {
        "api_key": "good", "model": "claude-opus-5-6", "models": ["claude-opus-5-6", "claude-haiku-5-5"]}


def test_the_ai_page(windows_config, setup_window, monkeypatch):
    from opendive.config import load_config

    ui, win, path, pump = setup_window
    ui.save_provider(win.store, "anthropic", {"api_key": "k", "model": "claude-opus-5-6", "models": ["claude-haiku-5-5"]})
    win.show_settings()
    st = win.settings
    st.open("ai")
    assert st.ears.isHidden() and not st.own_models["openai"].isHidden()
    pick(st.picker.combo, "anthropic")                                   # it has worked before: used at once
    assert load_config(path).provider == "anthropic" and not st.ears.isHidden() and st.own_models["openai"].isHidden()
    assert "needs a key of its own" in st.hears_note.text() and st.hears_box.isHidden()
    pick(st.hears, "groq")
    monkeypatch.setattr(ui.providers, "check_key", lambda name, key: (key == "g", "Key works"))
    st.hears_field.edit.setText("g")
    st.hears_field.check()
    pump(lambda: load_config(path).providers.get("groq") == {"api_key": "g"})
    pump(lambda: st.hears_note.text().startswith("Groq."))
    tried = []

    async def check(name, key, url, model):
        tried.append(model)
        return False, "This model cannot look at the screen. Choose another one.", ["claude-opus-5-6", "claude-haiku-5-5"], model
    monkeypatch.setattr(ui.providers, "check", check)
    f = st.picker.field
    f.models.setCurrentIndex(1)
    f.models.activated.emit(1)
    pump(lambda: "cannot look" in f.result.text())
    assert tried == ["claude-haiku-5-5"] and load_config(path).providers["anthropic"]["model"] == "claude-opus-5-6"
    pick(st.picker.combo, "xai")                                         # no key yet: nothing changes
    assert load_config(path).provider == "anthropic" and "as soon as" in st.picker.field.result.text()


def test_several_languages(windows_config, setup_window):
    from opendive.config import load_config

    ui, win, path, _ = setup_window
    win.show_settings()
    ll = win.settings.findChild(ui.LanguageList)
    for code in ("de", "hi", "de"):
        ll._add(code)
    assert load_config(path).speech_language == "de,hi"
    next(b for b in ll.findChildren(ui.QPushButton) if b.text().startswith("German") and not b.isHidden()).click()
    assert load_config(path).speech_language == "hi" and ll.chips.isVisibleTo(ll)
    combos = {c.accessibleName(): c for c in win.settings.findChildren(ui.QComboBox)}
    pick(combos["OpenDive answers in"], "fr")
    assert load_config(path).reply_language == "fr"


def test_settings_are_saved(setup_window):
    from opendive.config import load_config

    ui, win, path, _ = setup_window
    win.show_settings()
    combos = {c.accessibleName(): c for c in win.settings.findChildren(ui.QComboBox)}
    combos["Mode"].setCurrentIndex(1)
    combos["Replies"].setCurrentIndex(2)
    c = load_config(path)
    assert c.speed == "fastest" and c.reply_mode == "both"


# --------------------------------------------------------------------------- real desktop

def _wait(cond, timeout=5.0):
    t = time.monotonic() + timeout
    while not cond() and time.monotonic() < t:
        time.sleep(0.02)
    return cond()


@windows_only
def test_capture_sees_the_screen():
    from opendive.platforms.windows.capture import make_capture_backend

    b = make_capture_backend()
    a = b.grab()
    assert a.shape == (b.region.height, b.region.width, 4)
    b.close()


@windows_only
def test_pointer_is_exact():
    from opendive.platforms.windows import win32 as w
    from opendive.platforms.windows.inputs import SendInputBackend

    b = SendInputBackend()
    m = w.primary_monitor()
    for x, y in ((m.x + 5, m.y + 7), (m.x + m.w // 2, m.y + m.h // 3), (m.x + m.w - 9, m.y + m.h - 60)):
        b.move(x, y)
        assert _wait(lambda: b.pointer() == (x, y)), (b.pointer(), (x, y))


@windows_only
def test_shortcuts_and_double_escape_with_an_app_window():
    from opendive.platforms.windows.inputs import SendInputBackend
    from opendive.platforms.windows.overlay import UiLoop

    UiLoop()
    hits = []
    hk = hotkeys.HotkeyManager({"<Control><Alt><Shift>F9": lambda: hits.append("listen")}, on_double_esc=lambda: hits.append("esc"))
    hk.start()
    try:
        assert hk.ready.wait(3) and hk.active
        b = SendInputBackend()
        keys = ("ctrl", "alt", "shift", "F9")
        for k in keys:
            b.key(k, True)
        for k in reversed(keys):
            b.key(k, False)
        assert _wait(lambda: hits == ["listen"])
        for _ in range(2):
            b.key("Escape", True)
            b.key("Escape", False)
            time.sleep(0.08)
        assert _wait(lambda: hits == ["listen", "esc"])
    finally:
        hk.stop()


@windows_only
def test_overlay_draws_and_takes_text():
    from opendive import bus
    from opendive.platforms.windows import win32 as w
    from opendive.platforms.windows.inputs import SendInputBackend
    from opendive.platforms.windows.overlay import WindowsOverlay, WindowsOverlayUi

    got = []
    o = WindowsOverlay(on_text=got.append)
    ui = WindowsOverlayUi(o)
    ui.set_status(bus.LISTENING)
    b = SendInputBackend()
    o.loop.later(0.6, ui.open_text_input)

    def drive():
        if _wait(lambda: o._text_win is not None and w.user32.GetForegroundWindow() == o._text_win.hwnd, 4):
            for ch in "héllo ✨\n":
                b.type_char(ch)
        _wait(lambda: got, 4)
        o.loop.post(o.loop.quit)
    threading.Thread(target=drive, daemon=True).start()
    o.loop.later(10, o.loop.quit)
    o.loop.run()
    draws = o.stats["draws"]
    o.close()
    assert draws > 0 and got == ["héllo ✨"]


@windows_only
@pytest.mark.skipif(os.environ.get("WINEPREFIX") is not None, reason="not supported by Wine")
def test_overlay_is_hidden_from_the_model():
    from opendive.platforms.windows import win32 as w
    from opendive.platforms.windows.capture import make_capture_backend
    from opendive.platforms.windows.overlay import LayerWindow

    m = w.primary_monitor()
    b = make_capture_backend()
    px, py = m.x - b.region.x + 330, m.y - b.region.y + 330
    pink = np.zeros((80, 80, 4), np.uint8)
    pink[:] = (180, 20, 255, 255)
    win = LayerWindow()
    win.show(pink, m.x + 300, m.y + 300)
    try:
        time.sleep(0.4)
        assert win.excluded
        assert tuple(b.grab()[py, px, :3]) != (180, 20, 255)
    finally:
        win.close()
        b.close()


@windows_only
def test_one_instance_only():
    import subprocess

    assert process.acquire_single_instance()
    try:
        # without main_window it would take a hidden window of an earlier test for an old version, and end this process
        code = ("from opendive.platforms.windows import process as p; p.main_window = lambda: 0; "
                "raise SystemExit(0 if p.acquire_single_instance() else 7)")
        assert subprocess.run([sys.executable, "-c", code], timeout=30).returncode == 7
    finally:
        process.release_single_instance()


@windows_only
@pytest.mark.skipif(os.environ.get("WINEPREFIX") is not None, reason="Wine has no UI Automation tree")
def test_ui_automation_finds_a_button():
    import subprocess

    from opendive.platforms.windows import win32 as w
    from opendive.platforms.windows.accessibility import AccessibilitySnapper

    # in its own process: OpenDive leaves out the windows of the process it runs in
    child = subprocess.Popen([sys.executable, "-c", OTHER_APP], stdout=subprocess.PIPE, text=True)
    try:
        hwnd = int(child.stdout.readline())
        s = AccessibilitySnapper(wait_s=20)
        assert s.available, s._worker.error
        found = []

        def look():
            found[:] = [e for e in s._elements(hwnd, 1500, 2.0) if "Press me" in e[1]]
            return bool(found)
        assert _wait(look, 10), s._elements(hwnd, 1500, 2.0)[:5]
        role, _, x, y, wd, ht = found[0]
        assert abs(wd - 160) < 60 and abs(ht - 48) < 30            # DPI scaling may enlarge it
        w.bring_to_front(hwnd)
        if _wait(lambda: w.user32.GetForegroundWindow() == hwnd, 3):          # Windows may refuse this to a background process
            assert any("Press me" in e.name for e in s.collect(budget_ms=2000))
    finally:
        child.kill()


OTHER_APP = """
import ctypes
from opendive.platforms.windows import win32 as w
top = w.user32.CreateWindowExW(0x8, "Static", "OpenDive test", 0x10CF0000, 100, 100, 420, 260, None, None, None, None)
w.user32.CreateWindowExW(0, "Button", "Press me", 0x50000000, 60, 60, 160, 48, top, None, None, None)
w.bring_to_front(top)
print(int(top), flush=True)
msg = w.wt.MSG()
while w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    w.user32.DispatchMessageW(ctypes.byref(msg))
"""


def test_home_page(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from opendive.platforms.windows import settings_ui as u

    u.make_app()
    from opendive.platforms.windows.home import Home

    did = []
    h = Home(lambda *a: did.append(a), lambda: did.append("aside"))
    h.edit.setText("hi")
    h.send()
    assert not did                                       # the app is still starting
    h.set_state({"status": "Paused", "active": False, "busy": False, "listen_key": "Ctrl+Shift+Space"})
    assert h.title.text() == "Ready" and "Ctrl+Shift+Space" in h.sub.text() and h.stop.isHidden()
    h.send()
    assert did == ["aside", ("text", "hi")] and h.edit.text() == ""
    h.set_state({"active": True, "status": "Connecting…"})
    assert h.title.text() == "Connecting…"
    h.set_state({"busy": True})
    assert not h.stop.isHidden()
    h.add_line({"id": 1, "who": "you", "text": "<b>x"})
    h.add_line({"id": 1, "who": "you", "text": "<b>x y"})
    assert len(h.lines) == 1 and "&lt;b&gt;x y" in h.lines[1].text()
