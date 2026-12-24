"""v0.4 on the Mac: teach mode's event source, the palette and the settings that go with them."""
import json
import sys
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from opendive.platforms.macos.teach_source import Notches, read_key
from opendive.teach import Recorder, Replayer, Skill, SkillStore

CTRL, ALT, CMD, SHIFT = 1 << 18, 1 << 19, 1 << 20, 1 << 17
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")


def test_keys_are_read_as_text_or_shortcuts():
    assert read_key(0, "a", "a", 0) == ("a", "a", ())
    assert read_key(0, "A", "A", SHIFT) == ("a", "A", ())
    assert read_key(8, "c", "c", CMD) == ("c", "c", ("super",))
    assert read_key(14, "é", "e", ALT) == ("e", "é", ())                     # typing with option is still typing
    assert read_key(36, "\r", "\r", 0) == ("Return", "", ()) and read_key(123, "\uf702", "\uf702", 0) == ("Left", "", ())
    assert read_key(49, " ", " ", CTRL | ALT) == ("space", " ", ("ctrl", "alt"))


def test_scrolling_adds_up_to_whole_steps():
    n = Notches()
    assert [n.add(-10, True) for _ in range(6)] == [0, 0, 1, 0, 0, 1]
    assert Notches().add(3, False) == -1


def screen_with(capture_cls, backend_cls):
    img = np.random.default_rng(1).integers(0, 255, (400, 600, 3), dtype=np.uint8)
    c = capture_cls(backend=backend_cls(img), fps=10)
    c.sleep_when_idle = True
    return c, img


def test_recorded_clicks_keep_their_picture_and_text():
    """v0.4.0 called a property, so every step lost its picture and could not be found again by it."""
    from opendive.capture import ScreenCapture, StaticBackend

    cap, _ = screen_with(ScreenCapture, StaticBackend)
    r = Recorder(cap, None, ocr=lambda rgb: "Save")
    r.start("x")
    r.on_click(200, 150)
    sk = r.stop()
    assert sk.steps[0].target.crop and sk.steps[0].target.text == "Save" and len(sk.screenshots) == 1


def test_teach_and_replay_find_the_target_where_it_moved_to(tmp_path, dry_input):
    import asyncio

    pytest.importorskip("cv2")
    from opendive.capture import ScreenCapture, StaticBackend

    button = np.random.default_rng(5).integers(0, 255, (56, 120, 3), dtype=np.uint8)
    where = {"at": (100, 80)}

    def shot():
        a = np.full((500, 800, 3), 235, np.uint8)
        x, y = where["at"]
        a[y:y + 56, x:x + 120] = button
        return a
    cap = ScreenCapture(backend=StaticBackend(shot), fps=20)
    r = Recorder(cap, None)
    r.start("demo")
    r.on_click(160, 108)
    for ch in "hi":
        r.on_key(ch, ch)
    r.on_key("Return")
    store = SkillStore(tmp_path)
    store.save(r.stop("demo"))
    where["at"] = (500, 300)
    rp = Replayer(None, dry_input, cap, retries=1)
    assert asyncio.run(rp.run(store.load("demo")))[0] == "done"
    ev = dry_input.b.events
    assert [e for e in ev if e[0] == "move"][-1] == ("move", 560, 328) and rp.log[0]["via"] == "image"
    assert ("char", "h") in ev and ("key", "Return", True) in ev


@mac_only
def test_palette_filters_chooses_and_sends(tmp_path, monkeypatch):
    from AppKit import NSApplication
    from Foundation import NSDate, NSRunLoop

    from opendive import palette as shared
    from opendive.platforms.macos.palette import MacPalette

    NSApplication.sharedApplication()
    h = tmp_path / "h.json"
    h.write_text(json.dumps(["open safari", "search youtube for lofi"]))
    sent = []
    p = MacPalette.alloc().init().build(sent.append, lambda: ["morning routine"], h)
    monkeypatch.setattr(p, "close", lambda: None, raising=False)
    p.refill()
    assert p.view.rows == [("skill", "morning routine"), ("recent", "open safari"), ("recent", "search youtube for lofi")]
    p.field.setStringValue_("lofi")
    p.refill()
    assert p.view.rows == [("recent", "search youtube for lofi")]
    p.field.setStringValue_("")
    p.refill()
    p.choose(1)
    p.send()
    end = time.monotonic() + 2
    while not sent and time.monotonic() < end:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.02))
    assert sent == ["do morning routine"] and shared.load_history(h)[0] == "do morning routine"


@mac_only
def test_settings_change_the_daily_limit(tmp_path, monkeypatch):
    from AppKit import NSApplication

    from opendive.config import Config, load_config

    monkeypatch.setenv("OPENDIVE_CONFIG", str(tmp_path / "c.toml"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    NSApplication.sharedApplication()
    from opendive.platforms.macos.settings import SettingsWindow

    caps = []
    app = NS(cfg=Config(provider="gemini", gemini_api_key="k"), restart=lambda: None,
             backend=NS(session=None, spend=NS(set_caps=lambda *a: caps.append(a))))
    s = SettingsWindow.alloc().init().build(app, granted=lambda k: True)
    assert s.limit.selectedSegment() == 2 and "used today" in str(s.used.stringValue())
    s.limit.setSelectedSegment_(0)
    s.limitChanged_(s.limit)
    assert load_config().daily_token_cap == 0 and caps == [(2.0, 0)]
    app.cfg.provider = "openai"
    s.update()
    assert str(s.limit.labelForSegment_(2)) == "$2" and s.limit.selectedSegment() == 2


@mac_only
def test_the_mac_does_not_take_spotlights_shortcut():
    from opendive.config import Config

    assert Config().palette_hotkey == "<Ctrl><Alt>p"


def key_event(monkeypatch, secret):
    from AppKit import NSEventTypeKeyDown

    from opendive.platforms.macos import teach_source as ts

    monkeypatch.setattr(ts, "typing_a_password", lambda: secret)
    rec = Recorder()
    rec.start("x")
    src = ts.MacRecordSource(rec)
    import Quartz

    cg = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
    e = NS(CGEvent=lambda: cg, type=lambda: NSEventTypeKeyDown, keyCode=lambda: 0, characters=lambda: "a",
           charactersIgnoringModifiers=lambda: "a", modifierFlags=lambda: 0)
    src._event(e)
    return src, cg, e


@mac_only
def test_passwords_are_never_recorded(monkeypatch):
    assert key_event(monkeypatch, True)[0]._q.empty()
    src, cg, e = key_event(monkeypatch, False)
    assert src._q.qsize() == 1
    import Quartz

    from opendive.platforms.macos.input import MAGIC

    Quartz.CGEventSetIntegerValueField(cg, Quartz.kCGEventSourceUserData, MAGIC)
    src._event(e)
    assert src._q.qsize() == 1                                               # OpenDive's own keys are not the user's


@mac_only
def test_own_shortcuts_are_left_out_of_a_recording():
    from opendive.main import _combo

    r = Recorder()
    r.ignore_combos = {_combo("<Ctrl><Alt>p")}
    r.start("x")
    r.on_key(*read_key(35, "\x10", "p", CTRL | ALT))
    r.on_key(*read_key(35, "p", "p", CMD))
    assert [s.keys for s in r.steps] == [["super", "p"]]
