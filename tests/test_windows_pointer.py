"""One mouse for two: OpenDive's pointer rules, the helper that hides the pointer, and the app <-> window connection."""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from opendive.input import Cancelled, InputController
from opendive.platforms.windows import cursor_helper
from opendive.platforms.windows.link import AppLink, WindowLink
from opendive.platforms.windows.pointer import PointerGuard


class Desk:
    """A fake mouse and a fake clock; `script` moves the user's hand at given times."""

    def __init__(self, script=()):
        self.t, self.pos, self.hidden, self.script, self.said = 0.0, (10, 10), False, list(script), []
        self.guard = PointerGuard(lambda: self.pos, self.move, self.hide, clock=lambda: self.t, sleep=self.sleep)
        self.guard.notice = self.said.append
        self.guard._watch = lambda stop: None            # the test polls itself

    def move(self, x, y):
        self.pos = (x, y)

    def hide(self, on):
        self.hidden = on

    def sleep(self, s):
        self.t += s
        while self.script and self.script[0][0] <= self.t:
            self.pos = self.script.pop(0)[1]

    def pause(self, s):
        for _ in range(int(s / 0.02)):
            self.sleep(0.02)
            self.guard.poll()

    def act(self, x, y):
        self.guard.before_move()
        self.move(x, y)
        self.guard.moved()


def test_pointer_is_hidden_and_put_back():
    d = Desk()
    d.guard.begin()
    assert not d.hidden                                  # nothing happens to the pointer before it is needed
    d.act(500, 400)
    d.pause(1)
    assert d.hidden and not d.said                       # OpenDive's own move is not mistaken for the user's
    d.act(700, 100)
    d.pause(0.3)
    d.guard.end()
    assert d.pos == (10, 10) and not d.hidden


def test_clamped_move_is_not_the_user():
    d = Desk()
    d.guard.begin()
    d.act(5000, 400)
    d.pos = (1919, 400)                                  # Windows stops at the screen edge
    d.pause(1)
    assert d.hidden and not d.said


def test_user_takes_over_and_gets_the_pointer():
    d = Desk()
    d.guard.begin()
    d.act(500, 400)
    d.pause(0.2)
    d.pos = (540, 420)                                   # a push
    d.guard.poll()
    assert not d.hidden and "You have the mouse" in d.said[0]
    d.script = [(d.t + 0.1 * i, (540 + 20 * i, 420)) for i in range(1, 11)]     # one second of movement
    t0 = d.t
    d.act(100, 100)
    assert d.t - t0 > 1.8 and d.hidden                   # waited until the hand was still
    d.pause(0.2)
    d.t += 1
    d.guard.end()
    assert d.pos == (740, 420) and len(d.said) == 1      # back to where the user left it, not to the start


def test_user_who_keeps_the_mouse_stops_the_task():
    d = Desk([(0.05 * i, (10 + 9 * i, 10)) for i in range(1, 1000)])
    d.guard.begin()
    d.pause(0.1)
    with pytest.raises(Cancelled):
        d.act(1, 1)
    assert 14 < d.t < 17 and "so I stopped" in d.said[-1]
    pos = d.pos
    d.guard.end()
    assert d.pos == pos and not d.hidden                 # never pull the mouse out of a moving hand


def test_stop_ends_the_wait():
    d = Desk([(0.05 * i, (10 + 9 * i, 10)) for i in range(1, 1000)])
    d.guard.begin()
    d.pause(0.1)
    with pytest.raises(Cancelled):
        d.guard.before_move(lambda: True)
    assert d.t < 1


def test_nested_tasks_and_outside_a_task():
    d = Desk()
    d.guard.end()
    d.act(5, 5)
    assert not d.hidden                                  # no task: plain moves (doctor, calibration)
    d.guard.begin()
    d.guard.begin()
    d.act(300, 300)
    d.guard.end()
    assert d.hidden
    d.t += 1
    d.guard.end()
    assert not d.hidden and d.pos == (5, 5)


def test_controller_hands_its_cancel_event_to_the_backend():
    class B:
        cancel_event = None
    b = B()
    assert InputController(b).cancel_event is b.cancel_event


# ---- helper process

class Pointer:
    def __init__(self):
        self.calls = []

    def show(self, on):
        self.calls.append(on)


@pytest.mark.parametrize("chunks,calls", [([b"h", b"h", b"s", b""], [False, True, True]), ([b"hhsh", b""], [False, True]),
                                          ([b""], [True])])
def test_helper_always_ends_visible(chunks, calls):
    p, it = Pointer(), iter(chunks)
    cursor_helper.serve(lambda: next(it), p)
    assert p.calls == calls


def test_helper_shows_the_pointer_when_opendive_hangs():
    p, gate = Pointer(), threading.Event()
    it = iter([b"h"])
    threading.Thread(target=cursor_helper.serve, daemon=True, kwargs=dict(
        read=lambda: next(it, None) or (gate.wait(5), b"")[1], pointer=p, silence_s=0.1)).start()
    time.sleep(0.4)
    assert p.calls == [False, True]
    gate.set()


def test_helper_ends_when_opendive_is_killed(tmp_path):
    """Kill the parent the hard way (as Task Manager does): the helper must notice, show the pointer and leave."""
    out = tmp_path / "calls"
    helper = ("import os,sys;sys.path.insert(0,%r);import cursor_helper as c\n"
              "class P:\n def show(s,on):\n  open(%r,'a').write('s' if on else 'h')\n"
              "c.serve(lambda: os.read(0,64), P())" % (str(Path(cursor_helper.__file__).parent), str(out)))
    parent = subprocess.Popen([sys.executable, "-c", "import subprocess,sys,time\n"
                               "p=subprocess.Popen([sys.executable,'-c',%r],stdin=subprocess.PIPE)\n"
                               "p.stdin.write(b'h');p.stdin.flush();time.sleep(60)" % helper])
    end = time.monotonic() + 15
    while time.monotonic() < end and not (out.exists() and out.read_text() == "h"):
        time.sleep(0.05)
    parent.kill()
    parent.wait()
    while time.monotonic() < end and out.read_text() != "hs":
        time.sleep(0.05)
    assert out.read_text() == "hs"


# ---- app <-> window

def wait(cond, s=10):
    end = time.monotonic() + s
    while time.monotonic() < end and not cond():
        time.sleep(0.01)
    assert cond()


def test_window_link():
    done, got = [], []
    app = AppLink(lambda do, v: done.append((do, v)))
    app.update(status="Paused", active=False)
    app.say("you", "Open ", more=True, append=True)
    app.say("you", "Notepad", more=True, append=True)
    win = WindowLink(app.env["OPENDIVE_LINK"], got.append)
    win.start()
    wait(lambda: any("log" in m for m in got))
    assert got[0] == {"state": {"status": "Paused", "active": False}} and got[1]["log"]["text"] == "Open Notepad"
    n = len(got)
    app.update(status="Paused")                          # nothing new: nothing sent
    app.say("opendive", "On", more=True)
    app.say("opendive", "On it", more=False)
    app.say("opendive", "Done")
    wait(lambda: len(got) == n + 3)
    ids = [m["log"]["id"] for m in got[n:]]
    assert ids[0] == ids[1] != ids[2]
    assert win.do("text", "héllo")
    wait(lambda: done == [("text", "héllo")])
    app.close()
    wait(lambda: {"lost": True} in got)
    assert {"bye": True} in got


def test_window_survives_a_restart():
    """A settings change restarts OpenDive: the open window finds the new one, even if the old one exits slowly."""
    code = ("import sys,time;sys.path.insert(0,%r)\nfrom opendive.platforms.windows.link import *\n"
            "a=AppLink(lambda *x:None);a.update(n=sys.argv[1]);print(a.env[ENV],flush=True)\n"
            "end=time.monotonic()+20\nwhile not a.connected and time.monotonic()<end: time.sleep(.02)\n"
            "time.sleep(.3);a.close(restarting=sys.argv[1]=='1');time.sleep(1.6 if sys.argv[1]=='1' else 0)"
            % str(Path(__file__).parents[1]))

    def start(n, env=None):
        return subprocess.Popen([sys.executable, "-c", code, n], stdout=subprocess.PIPE, text=True,
                                env={**os.environ, **(env or {})})
    got = []
    first = start("1")
    spec = first.stdout.readline().strip()
    WindowLink(spec, got.append).start()
    wait(lambda: {"restarting": True} in got)
    second = start("2", {"OPENDIVE_LINK": spec})          # like process.restart(): the first one is still there
    wait(lambda: {"lost": True} in got, 25)
    assert [m for m in got if "state" in m or "bye" in m] == [{"state": {"n": "1"}}, {"state": {"n": "2"}}, {"bye": True}]
    assert first.wait(10) == second.wait(10) == 0


def test_window_link_needs_the_key():
    app = AppLink(lambda *_: None)
    address = app.address
    got = []
    WindowLink(f"{address}|{'00' * 24}", got.append, retry_s=0.6).start()
    wait(lambda: got)
    assert got == [{"lost": True}] and not app.connected
    app.close()


def test_quit_command():
    from opendive.commands import parse_command

    for t in ("Quit OpenDive", "please close open dive.", "OpenDive, shut down opendive now"):
        assert parse_command(t).kind == "quit"
    for t in ("close the window", "quit Spotify", "close the OpenDive folder in Explorer"):
        assert parse_command(t) is None


@pytest.mark.parametrize("keep_running", [False, True])
def test_window_and_app(tmp_path, monkeypatch, keep_running):
    """The real window on the real connection: shows the state, steps aside for work, and its X quits the app."""
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from opendive.platforms.windows import settings_ui as u
    from opendive.settings_app import Store

    qt = u.make_app()

    def until(cond):
        wait(lambda: (qt.processEvents(), cond())[1])
    cfg = tmp_path / "c.toml"
    cfg.write_text(f"[opendive]\nclose_to_tray = {str(keep_running).lower()}\n", encoding="utf-8")
    done = []
    app = AppLink(lambda do, v: done.append((do, v)))
    win = u.Window(Store(cfg), link=app.env["OPENDIVE_LINK"])
    win.show()
    assert win.home.title.text() == "Starting…"
    app.update(status="Paused", active=False, busy=False, listen_key="Ctrl+Shift+Space")
    until(lambda: win.home.title.text() == "Ready")
    win.home.talk.click()
    until(lambda: done == [("toggle", None)])
    app.update(active=True, busy=True)
    until(win.isMinimized)
    app.send({"show": "voice"})
    until(lambda: not win.isMinimized() and win.settings.nav.currentItem().text() == "Voice")
    win.close()
    if keep_running:
        time.sleep(0.3)
        assert ("quit", None) not in done
    else:
        until(lambda: done[-1] == ("quit", None))
    app.close()
