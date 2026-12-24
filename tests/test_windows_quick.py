"""Everyday requests on Windows: read right, and done without a model. Runs anywhere; Windows itself is faked."""
import datetime as dt
from types import SimpleNamespace as NS

import pytest

from opendive.fastpath import NeedsModel
from opendive.intents import split_clauses
from opendive.platforms.windows import launcher, quick
from opendive.platforms.windows.planner import Planner

NOW = dt.datetime(2026, 12, 24, 14, 30)
APPS = {"google chrome": r"C:\x\chrome.exe", "spotify": "shell:AppsFolder\\Spotify", "slack": "s.lnk", "notepad": "notepad.exe",
        "microsoft word": r"C:\x\WINWORD.EXE", "music": "m.lnk"}
IDX = launcher.AppIndex(app_paths=APPS)


def parse(text):
    return launcher.parse_fast_windows(text, None, IDX)


@pytest.mark.parametrize("text, step", [
    ("pause the music", ("media", "pause")), ("pause", ("media", "pause")), ("resume the music", ("media", "play")),
    ("skip this song", ("media", "next")), ("play the previous song", ("media", "previous")),
    ("close spotify", ("quit", "spotify")), ("please quit the slack app", ("quit", "slack")), ("minimize chrome", ("size", ("chrome", False))),
    ("maximise spotify", ("size", ("spotify", True))), ("put this window on the left", ("snap", ("", "left"))),
    ("snap chrome to the right side", ("snap", ("chrome", "right"))), ("move it to the left half of the screen", ("snap", ("", "left"))),
    ("move this to the other monitor", ("keys", ["super", "shift", "Right"])),
    ("show me my downloads", ("folder", "shell:Downloads")), ("open the pictures folder", ("folder", "shell:My Pictures")),
    ("open the recycle bin", ("folder", "shell:RecycleBinFolder")), ("open bluetooth settings", ("page", "bluetooth")),
    ("open wi-fi settings", ("page", "network-wifi")), ("take a screenshot", ("keys", ["super", "Print"])),
    ("turn on dark mode", ("dark", True)), ("turn dark mode off", ("dark", False)), ("set brightness to 40%", ("brightness", (None, 40))),
    ("turn the brightness down a lot", ("brightness", (False, 30))), ("what time is it?", ("say", "time")),
    ("how much battery do I have left", ("say", "battery")), ("set a 10 minute timer for the pasta", ("timer", (600, "pasta"))),
    ("brightness 40%", ("brightness", (None, 40))), ("minimize window", ("showwindow", 6)), ("maximise this window", ("showwindow", 3)),
    ("turn off the music", ("media", "pause")), ("stop the music", ("media", "pause")), ("pause it", ("media", "pause")),
    ("turn the volume down to 20", ("volume", "20%")), ("cancel the timer", ("timer_off", None)), ("reopen the tab I just closed", ("keys", ["ctrl", "shift", "t"])),
    ("um, type Hello World", ("type", "Hello World")), ("minimize everything", ("keys", ["super", "m"])),
])
def test_everyday_requests_need_no_model(text, step):
    assert parse(text).steps == [step]


@pytest.mark.parametrize("text", [
    "stop", "stop it", "turn off that", "turn off", "minimize the ribbon", "close the cookie banner", "quit opendive", "type my password", "type hello in the search box", "close the email",
    "put the text on the left", "move the file to the right", "put milk and eggs side by side", "open the settings for my printer",
    "remind me to buy milk", "remind me to pay rent every month", "turn off wifi", "empty the recycle bin", "shut down my pc",
    "show me how to turn on dark mode", "put chrome on the left and spotify on the left",
])
def test_unclear_or_risky_requests_still_go_to_the_model(text):
    fa = parse(text)
    assert fa is None or fa.steps[0][0] == "keys" and text == "close the email", fa


def test_apps_win_over_folders_of_the_same_name():
    assert parse("open music").steps[0][0] == "app" and parse("open the music folder").steps[0][0] == "folder"


def test_two_windows_in_one_sentence():
    for t in ("put chrome on the left and spotify on the right", "put chrome and spotify side by side"):
        assert parse(t).steps == [("snap", ("chrome", "left")), ("snap", ("spotify", "right"))]
        assert [c.text for c in split_clauses(t, final=True)] == [t]
    assert parse("put chrome on the left").open_ended                                     # "... and spotify on the right"


# ---------------------------------------------------------------- doing it
class Win:
    SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE, wt = 3, 6, 9, quick.w.wt

    def __init__(self, windows):
        self.windows, self.did = windows, []                                              # hwnd -> (program, title, class)
        self.user32 = NS(PostMessageW=lambda h, m, a, b: self.did.append(("post", h, m)), ShowWindow=lambda h, c: self.did.append(("show", h, c)),
                         IsIconic=lambda h: False, IsZoomed=lambda h: h == 1, GetWindowRect=self.rect,
                         SetWindowPos=lambda h, z, *a: self.did.append(("pos", h, *a)) or True)

    def rect(self, h, ref):
        r = ref._obj
        r.left, r.top, r.right, r.bottom = 93, 100, 507, 407                             # 7 px of invisible border left, right, below
        return True

    top_windows = lambda self: list(self.windows)                                         # noqa: E731
    window_pid = lambda self, h: h                                                        # noqa: E731
    process_exe = lambda self, h: self.windows[h][0]                                      # noqa: E731
    window_text = lambda self, h: self.windows[h][1]                                      # noqa: E731
    window_class = lambda self, h: self.windows[h][2]                                     # noqa: E731
    window_rect = lambda self, h: (100, 100, 400, 300)                                    # noqa: E731
    work_area = lambda self, h: (0, 0, 1921, 1040)                                        # noqa: E731
    bring_to_front = lambda self, h: self.did.append(("front", h))                        # noqa: E731


WINDOWS = {1: ("chrome", "How to use Notepad - Google Chrome", ""), 2: ("winword", "Budget - Word", ""), 3: ("explorer", "Downloads", "CabinetWClass"),
           4: ("explorer", "Program Manager", "Progman"), 5: ("applicationframehost", "Calculator", ""), 6: ("spotify", "Drake - Hotline Bling", ""),
           7: ("ms-teams", "Chat | Microsoft Teams", ""), 8: ("chrome", "Mail - Google Chrome", "")}


@pytest.fixture
def win(monkeypatch):
    fake = Win(WINDOWS)
    monkeypatch.setattr(quick, "w", fake)
    return fake


@pytest.mark.parametrize("name, found", [("notepad", []), ("chrome", [1, 8]), ("word", [2]), ("file explorer", [3]), ("calculator", [5]),
                                         ("spotify", [6]), ("teams", [7])])
def test_the_right_windows_are_found(win, name, found):
    assert quick.windows_of(name, IDX) == found


def test_closing_asks_the_program(win):
    assert quick.close("chrome", IDX) == "" and win.did == [("post", 1, 0x10), ("post", 8, 0x10)]
    assert quick.close("notepad", IDX) == "Notepad isn't open"


def test_halves_have_no_gaps(win):
    quick.place(1, "right")
    assert win.did == [("show", 1, 9), ("pos", 1, 960 - 7, 0, 961 + 14, 1040 + 7, 0x14), ("front", 1)]
    win.did.clear()
    quick.snap("", "left", IDX, None, lambda: 2)
    assert win.did[0] == ("pos", 2, -7, 0, 960 + 14, 1047, 0x14)


def test_snap_opens_the_app_first(win, monkeypatch):
    monkeypatch.setattr(quick.time, "sleep", lambda s: None)
    started = []
    quick.snap("notepad", "left", IDX, lambda c: started.append(c) or win.windows.update({9: ("notepad", "Untitled - Notepad", "")}), None)
    win.windows.pop(9)
    assert started == ["notepad.exe"] and win.did[-1] == ("front", 9)
    with pytest.raises(RuntimeError, match="did not open"):
        quick.snap("slack", "left", IDX, lambda c: None, None, wait=0)


def test_pause_never_starts_the_music():
    keys = []
    assert quick.media("pause", keys.append, lambda: False) == "nothing is playing" and keys == []
    assert quick.media("play", keys.append, lambda: True) == "it's already playing" and keys == []
    for on in (True, None):
        quick.media("pause", keys.append, lambda: on)
    quick.media("next", keys.append, None)
    assert keys == [["XF86AudioPlay"], ["XF86AudioPlay"], ["XF86AudioNext"]]


def test_brightness():
    ran = []
    assert quick.brightness(True, 15, 0, lambda s, t: ran.append(s) or "done") == "" and "$b+15" in ran[0] and "{" in ran[0]
    assert quick.brightness(None, 40, 0, lambda s, t: ran.append(s) or "done") == "" and "[math]::Min(100,40)" in ran[1]
    assert quick.new_level(0, 50, 100, False, 15) == 35 and quick.new_level(20, 30, 120, None, 40) == 60 and quick.new_level(0, 95, 100, True, 15) == 100


def test_timers_and_reminders(tmp_path):
    p = Planner(tmp_path / "p.json")
    assert quick.later("timer", (600, "pasta"), p, NOW) == "10 minute timer set for pasta"
    assert quick.later("reminder", ("call mom", NOW + dt.timedelta(hours=1)), p, NOW) == "okay, i'll remind you today at 3:30 pm: call mom"
    again = Planner(tmp_path / "p.json")                                                  # after a restart
    assert quick.later("timer_left", None, again, NOW) == "10 minutes left"
    [(kind, item)] = again.due(NOW + dt.timedelta(seconds=601))
    assert (kind, item["timer"], item["text"]) == ("reminder", True, "your 10 minute timer is done: pasta")
    assert quick.later("timer_off", None, p, NOW) == "timer cancelled" and [r["text"] for r in p.reminders] == ["call mom"]
    assert quick.later("timer_off", None, p, NOW) == quick.later("timer_left", None, p, NOW) == "no timer is running"


def field(kind, password=False, readonly=None):
    return NS(CurrentControlType=kind, CurrentIsPassword=password, CurrentIsEnabled=True,
              GetCurrentPropertyValue=lambda i: readonly is not None if i == 30043 else readonly)


def test_typing_only_into_a_text_field():
    ok = quick.TextField.check
    assert ok(field(50004)) and ok(field(50030)) and ok(field(50004, readonly=False))
    assert not ok(field(50000)) and not ok(field(50004, password=True)) and not ok(field(50030, readonly=True))


def test_words_without_a_text_field_go_to_the_model(monkeypatch):
    typed = []
    ex = launcher.WindowsFastExecutor(NS(type_text=typed.append), index=IDX)
    monkeypatch.setattr(launcher.w, "user32", NS(GetForegroundWindow=lambda: 5), raising=False)
    monkeypatch.setattr(launcher.privacy, "is_private", lambda h: h == 6)
    ex.text_field = lambda: False
    with pytest.raises(NeedsModel):
        ex.execute(parse("type hello"))
    ex.text_field = lambda: True
    assert ex.execute(parse("type hello")) == "Typed it" and typed == ["hello"]
    monkeypatch.setattr(launcher.w, "user32", NS(GetForegroundWindow=lambda: 6), raising=False)
    with pytest.raises(NeedsModel):
        ex.execute(parse("type hello"))


def test_the_ideas_page(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from PySide6.QtWidgets import QApplication

    from opendive.platforms.windows import pages

    app = QApplication.instance() or QApplication([])
    used = []
    p = pages.Ideas(used.append)
    p.buttons["Close Spotify"].click()
    assert used == ["Close Spotify"] and app
    for text in pages.IDEAS[0][2]:                                                        # they are promised to be instant
        assert parse(text) is not None, text


def test_instant_commands_ignore_the_daily_limit():
    from opendive.platforms.windows.app import App

    app = NS(backend=NS(runner=NS(fast=NS(parse=parse))))
    free = lambda t: App.costs_nothing(app, t)                                            # noqa: E731
    assert free("set a timer for 10 minutes") and free("close spotify and open chrome")
    assert not free("reply to this email") and not free("close spotify and reply to ana") and not free("type hello") and not free("")
    assert not free("play drake on spotify")                                              # picks the song with the model


def test_an_answer_is_listed_once():
    from opendive.platforms.windows.link import AppLink

    for first, second in (("opendive", "note"), ("note", "opendive")):
        link = AppLink(lambda *a: None)
        link.say(first, "it's 5:00 pm")
        link.say(second, "it's 5:00 pm")
        link.say("note", "Timer: your 10 minute timer is done")
        assert [(e["who"], e["text"]) for e in link.log] == [("opendive", "it's 5:00 pm"), ("note", "Timer: your 10 minute timer is done")]
        link.close()
