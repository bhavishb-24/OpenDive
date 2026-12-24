"""The Mac setup flow, with a pretend key check and pretend permissions. Nothing is shown on screen."""
import sys
import time
from types import SimpleNamespace as NS

import pytest

if sys.platform != "darwin":
    pytest.skip("needs macOS", allow_module_level=True)

from AppKit import NSApplication
from Foundation import NSDate, NSRunLoop

from opendive.config import Config, load_config

GEMINI, OPENAI = "AIza" + "x" * 30, "sk-" + "y" * 30


def spin(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.02))


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDIVE_CONFIG", str(tmp_path / "c.toml"))
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    NSApplication.sharedApplication()
    from opendive.platforms.macos import permissions
    from opendive.platforms.macos.onboarding import NAMES, Onboarding

    asked = []
    monkeypatch.setattr(permissions, "request", asked.append)

    def build(at=None, check=lambda *a: (True, "Key works"), allowed=(), **cfg):
        ok, calls = set(allowed), []
        app = NS(cfg=Config(**{"provider": "gemini", **cfg}), backend=None, restart=lambda: calls.append("restart"),
                 finish_setup=lambda: calls.append("finish"), start_backend=lambda: calls.append("start"),
                 open_text=lambda: calls.append("type"))
        o = Onboarding.alloc().init().build(app, check=check, granted=lambda k: k in ok)
        if at:
            o.go(NAMES.index(at))
        return NS(o=o, app=app, ok=ok, calls=calls, asked=asked)
    return build


def enter(o, key):
    o.keys.field.setStringValue_(key)
    o.keys.look()


def note(o):
    return str(o.note.stringValue())


CTRL, OPT, SPACE, ESC = 1 << 18, 1 << 19, 49, 53


def test_the_whole_way_through(make):
    t = make()
    o = t.o
    assert o.name == "hello" and o.back.isHidden()
    o.forward()
    assert o.name == "brain"
    o.forward()
    assert o.name == "key" and not o.next.isEnabled()
    o.forward()                                            # Return does nothing while the step is not finished
    assert o.name == "key"
    enter(o, GEMINI)
    assert o.stage.mood == "think" and not o.next.isEnabled()
    spin(lambda: o.next.isEnabled())
    assert o.stage.mood == "happy" and "Gemini is connected" in note(o)
    assert str(o.keys.field.stringValue()) == "" and load_config().gemini_api_key == GEMINI
    o.forward()
    o.choose_reply("both")
    assert o.name == "reply" and load_config().reply_mode == "both"
    o.forward()
    assert o.name == "allow" and not o.next.isEnabled()
    o.perms.ask("screen")
    assert t.asked == ["screen"] and o.next.title() == "Reopen" and o.next.isEnabled()
    o.forward()
    assert t.calls == ["restart"] and o.name == "allow"
    t.ok.update(("screen", "accessibility"))               # the microphone stays optional
    o.perms.refresh()
    assert o.next.title() == "Continue"
    o.forward()
    o.forward()
    assert o.name == "keys" and not o.next.isEnabled()
    o.on_key("flags", 59, CTRL)
    assert o.stage.lit == (0,) and not o.next.isEnabled()
    assert o.on_key("down", SPACE, CTRL | OPT) and o.stage.lit == (0, 1, 2) and o.next.isEnabled()
    o.forward()
    assert o.name == "try" and t.calls == ["restart", "start"] and not o.next.isEnabled()
    job = NS(status="running")
    t.app.backend = NS(live=True, runner=NS(history=[job]))
    o._watch_try()
    assert o.try_steps[0].on and not o.try_ok
    job.status = "done"
    o._watch_try()
    assert o.try_ok and o.next.isEnabled() and o.stage.mood == "happy"
    o.forward()
    o.forward()
    assert o.name == "stop" and not o.next.isEnabled()
    o.on_key("down", ESC, 0)
    assert not o.stop_ok
    o.on_key("down", ESC, 0)
    assert o.stop_ok and o.next.isEnabled()
    o.forward()
    assert o.name == "done" and not load_config().settings_first_run_done
    o.forward()
    assert t.calls[-1] == "finish" and load_config().settings_first_run_done


@pytest.mark.parametrize("message, says", [
    ("Key rejected (check for typos)", "doesn't know this key"), ("Connection error.", "Check your internet"),
    ("Key works, but this project lacks the model", "can't use the model"), ("429 exceeded your quota", "used up")])
def test_a_key_that_does_not_work_is_not_saved_and_says_why(make, message, says):
    o = make("key", check=lambda *a: (False, message)).o
    enter(o, GEMINI)
    spin(lambda: not o.keys.busy)
    assert says in note(o) and o.stage.mood == "sad" and not o.next.isEnabled()
    assert load_config().gemini_api_key == "" and str(o.keys.field.stringValue()) == GEMINI


def test_the_key_decides_the_provider(make):
    seen = []
    o = make("key", check=lambda p, k, b: (seen.append(p), (True, "ok"))[1]).o
    enter(o, OPENAI)
    spin(lambda: o.keys.ready)
    assert seen == ["openai"] and o.cfg.provider == "openai" and load_config().api_key == OPENAI
    assert o.keys.cards["openai"].on and not o.keys.cards["gemini"].on


def test_a_late_answer_for_the_other_provider_is_ignored(make):
    o = make("key", check=lambda *a: (time.sleep(0.2), (True, "ok"))[1]).o
    enter(o, GEMINI)
    o.keys.choose("openai")
    end = time.monotonic() + 0.5
    spin(lambda: time.monotonic() > end)
    assert not o.next.isEnabled() and load_config().gemini_api_key == "" and load_config().api_key == ""


def test_it_opens_where_you_left_off(make):
    assert make(gemini_api_key="k").o.name == "allow"
    assert make(gemini_api_key="k", allowed=("screen", "accessibility")).o.name == "demo"


@pytest.mark.parametrize("toast, says", [
    ("Could not connect: 1011 You exceeded your current quota", "out of free requests"),
    ("Could not connect: timed out", "Check your internet"),
    ("I can't hear you: allow the microphone in Settings", "Allow the microphone")])
def test_a_try_that_fails_says_why_and_can_be_skipped(make, toast, says):
    t = make("try", gemini_api_key="k")
    t.app.backend = NS(live=False, runner=NS(history=[]))
    t.app.overlay = NS(status="Ready", toast_text=toast, level=0.0)
    t.o._watch_try()
    assert says in note(t.o) and not t.o.next.isEnabled() and not t.o.skip.isHidden()
    t.o.skip_step()
    assert t.o.name == "where"


def test_paste_shortcut_exists():
    from opendive.platforms.macos.app import _edit_menu

    _edit_menu()
    menu = NSApplication.sharedApplication().mainMenu()
    items = [i for m in range(menu.numberOfItems()) for i in menu.itemAtIndex_(m).submenu().itemArray()]
    assert any(i.action() in ("paste:", b"paste:") and i.keyEquivalent() == "v" for i in items)


def test_text_is_readable_in_light_and_dark():
    from AppKit import NSAppearance, NSColorSpace

    from opendive.platforms.macos import ui

    def lum(color):
        c = color.colorUsingColorSpace_(NSColorSpace.sRGBColorSpace())
        v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
             for x in (c.redComponent(), c.greenComponent(), c.blueComponent())]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    for mode in ("NSAppearanceNameAqua", "NSAppearanceNameDarkAqua"):
        worst = []

        def measure():
            pairs = [(f, b, 4.5) for f in (ui.TEXT, ui.DIM, ui.LINK, ui.GOOD) for b in (ui.BG, ui.CARD)]
            pairs += [(ui.GOOD, ui.WIN_BG, 4.5), (ui.BAD, ui.BAD_BG, 4.5), (ui.LINK, ui.PICK, 4.5), (ui.DIM, ui.PICK, 4.5)]
            pairs += [(ui.WHITE, ui.MAIN, 3), (ui.WHITE, ui.WIN, 3)]                # large bold text
            for fg, bg, need in pairs:
                a, b = sorted((lum(fg), lum(bg)), reverse=True)
                worst.append((a + 0.05) / (b + 0.05) / need)
        NSAppearance.appearanceNamed_(mode).performAsCurrentDrawingAppearance_(measure)
        assert min(worst) >= 1, (mode, worst)


def test_the_character_shuts_its_eyes_while_a_key_is_visible(make):
    o = make("key").o
    o.keys.field.setStringValue_("AIza-something")
    o.update()
    assert o.stage.mood == "shy"
    o.keys.field.setStringValue_("")
    o.update()
    assert o.stage.mood == "idle"


def test_nobody_is_told_off_while_still_typing(make):
    o = make("key").o
    enter(o, "A")
    assert note(o) == "" and not o.next.isEnabled()
    o.keys.look(pasted=True)
    assert "too short" in note(o)


def picture(v):
    rep = v.bitmapImageRepForCachingDisplayInRect_(v.bounds())
    v.cacheDisplayInRect_toBitmapImageRep_(v.bounds(), rep)


def test_every_frame_can_be_drawn_and_everything_ends_in_place(make, caplog):
    """The first frame is the odd one: a character drawn before its clock started once crashed the app."""
    from opendive.platforms.macos.onboarding import NAMES

    for cfg in ({}, dict(gemini_api_key="k", allowed=("screen", "accessibility"))):
        o = make(**cfg).o
        o.timer = object()                                 # as if the window were open
        try:
            for step, name in enumerate(NAMES):
                o.go(step)
                page = o.pages[name]
                for dt in (0, 0.001, 0.05, 0.4, 1.2, 2.5, 4.0, 6.05, 7.5):
                    o.animate(o.moved + dt)
                    picture(o.win.contentView())
                assert all(round(v.frame().origin.y - y) == 0 and v.alphaValue() == 1 for v, y in page.items), name
            assert o.confetti.born is None
        finally:
            o.timer = None
    for mood in ("idle", "shy", "think", "happy", "sad", "listen"):
        o.stage.mood, o.stage.now, o.stage.since = mood, 0.0, 1e6
        picture(o.stage)
    assert "could not draw" not in caplog.text


def test_nothing_overlaps_the_buttons(make):
    o = make("allow", gemini_api_key="k").o
    for name, page in o.pages.items():
        for v, y in page.items:
            assert y + v.frame().size.height <= 620 - 172, (name, y + v.frame().size.height)


def test_modifier_keys_show_their_symbol_and_are_read_as_words():
    from opendive.platforms.macos.onboarding import key_words
    from opendive.platforms.macos.ui import Keys, cap

    words = key_words("<Ctrl><Alt>space")
    assert [cap(k) for k in words] == ["⌃", "⌥", "space"] and [cap(k) for k in key_words("<Super><Shift>t")] == ["⌘", "⇧", "T"]
    assert str(Keys.alloc().initWithKeys_(words).accessibilityLabel()) == "control option space"
