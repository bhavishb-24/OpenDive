"""Teach mode, the text box's suggestions and requests for installed apps on Windows (the parts without Windows calls)."""
import json
import types

import pytest

from opendive import fastpath, host, palette, teach
from opendive.config import load_config
from opendive.platforms.windows import launcher, teach_source as T


class Fields:
    """What the keyboard goes to: the answer of UI Automation at this moment."""

    def __init__(self):
        self.answers = []

    def __call__(self):
        return self.answers.pop(0) if self.answers else False


@pytest.fixture
def rec(monkeypatch):
    monkeypatch.setattr(T, "typed", lambda vk, scan, held, caps, layout: (
        ("´", True) if vk == 0xDD else ("€", False) if held == {"ctrl", "alt"} and vk == 0x45 else
        ("\r", False) if vk == 0x0D else ("\b", False) if vk == 8 else ("\x03", False) if "ctrl" in held else
        (chr(vk) if caps != ("shift" in held) else chr(vk).lower(), False) if 0x20 <= vk <= 0x5A else ("", False)))
    r = teach.Recorder()
    r.start("x")
    src = T.WindowsRecordSource(r, secret=Fields())
    src.keys = T.KeyReader(lambda vk, scan, ext, held, caps: src.key(vk, scan, ext, held, caps, None, src._moves),
                           own=frozenset({(frozenset({"ctrl", "alt"}), 0x20)}))
    return types.SimpleNamespace(r=r, src=src, tap=lambda *ks: [src.keys.event(k, 0, False, d) for d in (True, False)
                                                                for k in (ks if d else reversed(ks))])


def got(rec):
    return [s.text or "+".join(s.keys) for s in rec.r.steps]


def test_typing_and_shortcuts(rec):
    for k in ((0x10, 0x48), (0x49,), (0x20,), (0xDD,), (0x45,), (0x11, 0x12, 0x45), (0x0D,), (0x11, 0x43), (0x11, 0x10, 0x54), (0x74,)):
        rec.tap(*k)
    assert got(rec) == ["Hi é€", "Return", "ctrl+c", "ctrl+shift+t", "F5"]


def test_caps_lock_and_backspace(rec):
    rec.tap(0x14)
    for k in (0x41, 0x42, 0x08):
        rec.tap(k)
    rec.tap(0x14)
    rec.tap(0x43)
    assert got(rec) == ["Ac"]


def test_the_start_menu_but_not_our_own_shortcut(rec):
    rec.tap(0x5B)                          # Windows key alone
    rec.tap(0x5B, 0x44)                    # Win+D
    rec.tap(0x11, 0x12, 0x20)              # Ctrl+Alt+Space opens OpenDive's box
    assert got(rec) == ["super", "super+d"]


def test_passwords_are_never_kept(rec):
    rec.src.secret.answers = [False, True, True, None]
    for ch in "ASDF":
        rec.tap(ord(ch))                   # one normal field, then a password field, then no answer
    assert got(rec) == ["a"] and rec.src.note == T.LEFT_OUT
    rec.tap(0x0D)
    assert got(rec) == ["a", "Return"]


def test_a_late_answer_about_the_next_field_does_not_count(rec):
    src = rec.src
    src._moves = 5
    src.key(0x41, 0, False, set(), False, None, 4)          # typed before the last Tab, "not a password" is about the field after it
    assert got(rec) == [] and src.note
    src._known = (4, False)                                  # but an earlier key told us what field 4 was
    src.key(0x42, 0, False, set(), False, None, 4)
    assert got(rec) == ["b"]


def test_accents():
    assert T.accent("^", "o") == "ô" and T.accent("´", " ") == "´ " and T.accent("¨", "u") == "ü"


def test_the_enter_that_ends_it_is_not_a_step(monkeypatch):
    from opendive.platforms.windows import entry

    monkeypatch.setattr(entry, "span", [1000, None, (100, 50, 400, 80)])
    assert entry.was_open(1500) and not entry.was_open(900)
    assert entry.was_open(1500, (120, 60)) and not entry.was_open(1500, (10, 10))
    entry.span[1] = 2000
    assert entry.was_open(2000) and entry.was_open(2050) and not entry.was_open(2500)
    entry.span[:2] = [0xFFFFFF00, 0x20]                      # the clock of Windows starts over every 49 days
    assert entry.was_open(0xFFFFFFF0) and entry.was_open(0x10) and not entry.was_open(0x400)
    entry.span[2] = (0, 0, 0, 0)
    assert not entry.was_open(0x10)


# ---- the text box

def app(tmp_path, monkeypatch, recording=False, pending=None):
    from opendive.platforms.windows import app as A

    monkeypatch.setattr(palette, "history_path", lambda: tmp_path / "history.json")
    a = object.__new__(A.App)
    a._history, a._skills, a.sent = None, [{"name": "weekly report", "steps": 3}], []
    a.link = types.SimpleNamespace(say=lambda *_: None)
    a.over_limit = lambda: False
    a.backend = types.SimpleNamespace(recorder=types.SimpleNamespace(active=recording), _pending_skill=pending,
                                      submit_text=a.sent.append)
    return a


def test_suggestions(tmp_path, monkeypatch):
    a = app(tmp_path, monkeypatch)
    a.backend.runner = None
    a.submit("open spotify"), a.submit("What is new?")
    assert a.suggest("") == [("Learned", "weekly report", "do weekly report"), ("Recent", "What is new?", "What is new?"),
                             ("Recent", "open spotify", "open spotify")]
    assert [r[1] for r in a.suggest("SPOT")] == ["open spotify"]


def test_the_box_while_recording(tmp_path, monkeypatch):
    a = app(tmp_path, monkeypatch, recording=True)
    assert [r[2] for r in a.suggest("")] == ["done", "cancel the recording"]
    assert all(teach.parse_teach_command(r[2], True) for r in a.suggest(""))
    a.submit("done")
    assert a.sent == ["done"] and not (tmp_path / "history.json").exists()
    b = app(tmp_path, monkeypatch, pending=object())
    assert b.suggest("morning mail")[0][2] == "call it morning mail" and b.suggest("") == []


def test_stop_said_or_typed_in_any_language(tmp_path, monkeypatch):
    from opendive import safety, wording
    from opendive.platforms.windows import speech

    for m, n in ((safety, "other_answer"), (safety, "other_stop"), (wording, "keeps_case")):
        monkeypatch.setattr(m, n, None)
    speech.teach_other_languages()
    a = app(tmp_path, monkeypatch)
    busy, stops = [True], []
    a.working, a.backend.runner = (lambda: busy[0]), None
    a.backend.gate = types.SimpleNamespace(waiting=False)
    a.backend.stop_or_end = lambda: stops.append(1)
    for word in ("stop", "Stopp!", "para", "стоп", "रुको"):
        a.submit(word)
    assert len(stops) == 5 and a.sent == [] and not (tmp_path / "history.json").exists()
    a.submit("open the para folder")
    a.backend.gate.waiting = True                   # then it answers the question
    a.submit("stop")
    busy[0] = False
    a.submit("stop")
    assert len(stops) == 5 and a.sent == ["open the para folder", "stop", "stop"]


# ---- requests

class Apps:
    A = {"spotify": "Spotify.lnk", "notes": "Notes.lnk", "slack": "Slack.lnk"}

    def find(self, name, prefix=True):
        return self.A.get(name)


@pytest.mark.parametrize("text,op,arg", [
    ("play drake on spotify", "applink", ("Spotify.lnk", "spotify:search:drake")),
    ("search for daft punk in spotify", "applink", ("Spotify.lnk", "spotify:search:daft%20punk")),
    ("open spotify", "app", ["Spotify.lnk"]),
    ("open the spotify website", "url", "https://open.spotify.com/"),
    ("switch to slack", "activate", "slack"),
    ("search youtube for lofi", "url", "https://www.youtube.com/results?search_query=lofi")])
def test_apps_win_over_websites(monkeypatch, text, op, arg):
    monkeypatch.setattr(host, "IS_WINDOWS", True)
    monkeypatch.setattr(host, "IS_MAC", False)
    assert launcher.parse_fast_windows(text, None, Apps()).steps == [(op, arg)]


def test_searching_inside_an_app_is_not_a_web_search(monkeypatch):
    from opendive.intents import contextual_fast

    monkeypatch.setattr(host, "IS_WINDOWS", True)
    monkeypatch.setattr(host, "IS_MAC", False)
    monkeypatch.setattr(launcher, "INDEX", Apps())
    p = lambda t: launcher.parse_fast_windows(t, None, Apps())                                     # noqa: E731
    assert p("search for milk in notes") is None
    first = p("open spotify")
    assert contextual_fast("play drake", p("play drake"), first.site, first.app).steps[0][0] == "applink"
    first = p("open notes")
    assert contextual_fast("search for milk", p("search for milk"), first.site, first.app) is None


def test_the_old_daily_limit_is_kept(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text("[opendive]\ndaily_limit_usd = 5.0\n")
    assert load_config(f).daily_spend_cap_usd == 5.0
    f.write_text("[opendive]\ndaily_limit_usd = 5.0\ndaily_spend_cap_usd = 1.0\n")
    assert load_config(f).daily_spend_cap_usd == 1.0


def test_skills_page(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton

    from opendive.platforms.windows.pages import WatchMe

    QApplication.instance() or QApplication([])
    did = []
    p = WatchMe(lambda *a: did.append(a))
    p.set_skills([{"name": "weekly report", "steps": 1}])
    next(b for b in p.findChildren(QPushButton) if b.text() == "Run").click()
    p._teach()
    p.skill.setText("invoice")
    p.teach.click()
    p.set_recording(True)
    assert p.teach.text() == "Done" and not p.skill.isEnabled()
    p.teach.click()
    assert did == [("skill_run", "weekly report"), ("skill_teach", "invoice"), ("skill_done", "")]
