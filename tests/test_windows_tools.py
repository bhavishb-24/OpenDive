"""Private apps, routines, reminders, files and the tools the action model gets on Windows."""
import asyncio
import datetime as dt
import json

import numpy as np
import pytest

from opendive.engine import ActionEngine
from opendive.intents import EarlyStarter, split_clauses
from opendive.platforms.windows import files, privacy
from opendive.platforms.windows.launcher import AppIndex, parse_fast_windows
from opendive.platforms.windows.planner import Planner
from opendive.platforms.windows.toolbox import Toolbox
from opendive.safety import ConfirmationGate

from conftest import FakeClient, stream_events

NOW = dt.datetime(2026, 12, 24, 10, 0)            # a Thursday


# ---- what is said about later must not happen now

@pytest.mark.parametrize("text", [
    "remind me in ten minutes to call Mom, and send the report", "Remind me at 5 to open Outlook and then close Slack",
    "when I say start work, open Outlook and open Slack", "in ten minutes, open YouTube",
    "every morning, open the news and scroll down", "at 6 pm, close Slack", "hey, can you set a timer for ten minutes and mute",
    "create a routine called movie, open Netflix and mute"])
def test_later_is_one_request_and_never_starts_early(text):
    assert [c.text for c in split_clauses(text, final=True)] == [text]
    early = EarlyStarter()
    for i in range(1, len(text) + 1):
        assert early.feed(text[:i], now=i * 0.5) == []


def test_other_requests_are_split_as_before():
    assert [c.text for c in split_clauses("open youtube, and then search for lofi", final=True)] == ["open youtube", "search for lofi"]
    got = [c.text for c in split_clauses("open youtube and remind me in 5 minutes to stop and close it", final=True)]
    assert got == ["open youtube", "remind me in 5 minutes to stop and close it"]
    assert len(split_clauses("in Outlook, open the last mail and reply", final=True)) > 1


# ---- private apps

def test_private_app_matching():
    m = privacy.matches
    assert m("bitwarden", "Vault", ["Bitwarden"]) and m("1password", "x", ["1Password.exe"])
    assert m("chrome", "My Bank - Accounts - Google Chrome", ["my bank"])
    assert not m("chrome", "Banking news - Google Chrome", ["Bank"]) and not m("slack", "Slack", [""])


def test_only_the_visible_part_is_hidden():
    bank, front = (0, 0, 100, 100), (50, 0, 200, 60)
    assert privacy.visible([(front, False, True), (bank, True, True)]) == [(0, 60, 100, 100), (0, 0, 50, 60)]
    assert privacy.visible([((0, 0, 200, 200), False, True), (bank, True, True)]) == []       # fully covered: nothing black
    assert privacy.visible([(front, False, False), (bank, True, True)]) == [bank]             # see-through overlay
    img = np.full((80, 120, 4), 9, np.uint8)
    privacy.paint(img, (10, 10), [(0, 0, 20, 20), (125, 85, 999, 999)])
    assert (img[:10, :10, :3] == 0).all() and (img[75:, 115:, :3] == 0).all() and img[40, 40, 0] == 9
    assert (img[..., :3] == 0).all(axis=2).sum() == 100 + 25


# ---- routines and reminders

def test_routines(tmp_path):
    changes = []
    p = Planner(tmp_path / "p.json", on_change=lambda: changes.append(1))
    r = p.save_routine("Start work", "open Outlook, open Slack", now=NOW)
    for said in ("start work", "Start work.", "run my start work routine", "Please start the start work routine now"):
        assert p.find(said)["id"] == r["id"], said
    assert p.find("start work on the report") is None and p.find("work") is None and p.find("") is None
    assert p.save_routine("start  WORK", "open Teams", now=NOW)["id"] == r["id"] and len(p.routines) == 1
    for bad in (("", "x"), ("x", ""), ("start", "Start!")):
        with pytest.raises(ValueError):
            p.save_routine(*bad)
    again = Planner(tmp_path / "p.json")
    assert again.routines == p.routines and changes
    assert again.delete(r["id"]) and not again.delete(r["id"]) and Planner(tmp_path / "p.json").routines == []


def test_schedule(tmp_path):
    p = Planner(tmp_path / "p.json")
    p.save_routine("News", "open the news", "9:00", "daily", now=NOW)             # 9:00 has passed: from tomorrow
    p.save_routine("Lunch", "lock my PC", "12:00", "weekdays", now=NOW)
    names = lambda t: [(k, r["name"]) for k, r in p.due(t)]  # noqa: E731
    assert names(NOW) == [] and names(NOW.replace(hour=11, minute=59)) == []
    assert names(NOW.replace(hour=12)) == [("routine", "Lunch")] and names(NOW.replace(hour=12, minute=1)) == []
    fri, sat = NOW + dt.timedelta(days=1), NOW + dt.timedelta(days=2)
    assert names(fri.replace(hour=9, minute=3)) == [("routine", "News")]
    assert names(fri.replace(hour=15)) == [("late", "Lunch")]                     # the PC was off at noon: not run at three
    assert names(sat.replace(hour=12)) == [("late", "News")]                      # and nothing on a Saturday


def test_reminders(tmp_path):
    p = Planner(tmp_path / "p.json")
    p.add_reminder("oven", NOW + dt.timedelta(minutes=5))
    p.add_reminder("open Zoom", NOW + dt.timedelta(minutes=1), run=True)
    assert p.due(NOW) == []
    p = Planner(tmp_path / "p.json")                                              # survives a restart
    assert [(k, r["text"]) for k, r in p.due(NOW + dt.timedelta(hours=1))] == [("late", "open Zoom"), ("reminder", "oven")]
    assert p.reminders == [] and Planner(tmp_path / "p.json").reminders == []


def test_broken_plan_file_is_kept(tmp_path):
    f = tmp_path / "p.json"
    f.write_text("{oops", encoding="utf-8")
    assert Planner(f).routines == [] and (tmp_path / "p.broken.json").read_text() == "{oops"


# ---- files

def test_find_and_open(tmp_path):
    docs = tmp_path / "Documents" / "Taxes"
    (docs / "node_modules").mkdir(parents=True)
    for n in ("Tax report 2025.pdf", "tax-report-2026.pdf", "report.txt", "run tax report.exe", "node_modules/tax report.js"):
        (docs / n).write_text("x")
    import os
    os.utime(docs / "Tax report 2025.pdf", (1, 1))
    got = [os.path.basename(h["path"]) for h in files.find("tax REPORT", home=tmp_path)]
    assert set(got) == {"Tax report 2025.pdf", "tax-report-2026.pdf", "run tax report.exe"} and got[-1] == "Tax report 2025.pdf"
    assert files.find("' OR 1=1", home=tmp_path) == []
    assert files.check_open(str(docs / "report.txt")) == "" and files.check_open(str(docs)) == ""
    for bad in (str(docs / "run tax report.exe"), "\\\\evil\\share\\a.pdf", "//evil/a.pdf", "report.txt", str(docs / "no.pdf")):
        assert files.check_open(bad), bad


def test_index_query_cannot_be_broken_out_of():
    q = files.index_sql("a' OR System.Size > 0 --", "C:\\Users\\O'Neil")
    assert "file:C:/Users/O''Neil'" in q and q.count("'") == 4 + 2 * 5 and "--" not in q


# ---- instant commands

@pytest.mark.parametrize("text,key", [("pause the music", "XF86AudioPlay"), ("Next song please", "XF86AudioNext"),
                                      ("skip this track", "XF86AudioNext"), ("play the previous song", "XF86AudioPrev")])
def test_media_keys(text, key):
    assert parse_fast_windows(text, index=AppIndex()).steps == [("keys", [key])]


def test_media_and_lock_do_not_overreach():
    idx = AppIndex()
    assert parse_fast_windows("lock my computer", index=idx).steps == [("lock", None)]
    for t in ("pause", "play some music", "lock the file", "pause the download"):
        assert parse_fast_windows(t, index=idx) is None, t


# ---- the tools in the engine

class FakeApps:
    def __init__(self, ask=True):
        self.calls = []
        self.apps = {"todo": {"id": "todo", "name": "Todo", "ask": ask, "tools": [
            {"name": "add", "about": "Add a task", "schema": {"type": "object"}, "reads": False},
            {"name": "list", "about": "List tasks", "schema": {"type": "object"}, "reads": True}]}}

    def find(self, n):
        return self.apps.get(n.lower())

    def tool(self, app, name):
        return next((t for t in app["tools"] if t["name"] == name), None)

    async def call(self, app, tool, args):
        self.calls.append((tool, args))
        return "milk"


def run_tools(cfg, capture, inp, tmp_path, calls, apps=None, answer=None, task="do it"):
    out = [{"type": "function_call", "call_id": f"c{i}", "name": n, "arguments": json.dumps(a)} for i, (n, a) in enumerate(calls)]
    client = FakeClient([stream_events("r1", out),
                         stream_events("r2", [{"type": "message", "content": [{"type": "output_text", "text": "Done."}]}])])
    gate = ConfirmationGate()
    eng = ActionEngine(cfg, client, capture, inp, gate=gate)
    opened = []
    eng.toolbox = Toolbox(Planner(tmp_path / "p.json"), apps or FakeApps(), opened.append)

    async def go():
        t = asyncio.ensure_future(eng.run_task(task))
        asked = None
        while not t.done():
            if gate.waiting:
                asked = gate.pending.summary
                gate.answer(answer)
            await asyncio.sleep(0.01)
        return t.result(), asked
    res, asked = asyncio.run(go())
    assert res.status == "done"
    second = client.responses.calls[1]["input"]
    return eng, client, [i["output"] for i in second if i.get("type") == "function_call_output"], asked, opened


def test_engine_offers_and_runs_the_tools(cfg, capture, dry_input, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    eng, client, out, asked, opened = run_tools(cfg, capture, dry_input, tmp_path, [
        ("set_reminder", {"text": "oven", "in_minutes": 20}), ("save_routine", {"name": "Go", "steps": "open Slack"}),
        ("open_file", {"path": str(f)}), ("connected_app", {"app": "Todo", "tool": "list", "arguments": "{}"}),
        ("connected_app_help", {"app": "todo", "tools": ["add"]}), ("connected_app", {"app": "todo", "tool": "nope", "arguments": "{}"}),
        ("set_reminder", {"text": "x", "at": "2001-01-01T10:00"}), ("open_file", {"path": "\\\\evil\\x.pdf"})])
    first = client.responses.calls[0]
    assert {"computer", "function"} == {t["type"] for t in first["tools"]}
    assert "Todo: add, list" in first["instructions"] and f"{dt.date.today():%Y-%m-%d}" in first["instructions"]
    assert out[0].startswith("ok") and out[1].startswith("saved") and out[2] == "ok" and out[3] == "milk"
    assert json.loads(out[4])[0]["name"] == "add" and all(o.startswith("error") for o in out[5:])
    assert asked is None and opened == [str(f)]
    assert len(eng.toolbox.planner.reminders) == 1 and eng.toolbox.planner.find("go")


@pytest.mark.parametrize("ask,answer,done", [(True, True, True), (True, False, False), (False, None, True)])
def test_changes_in_connected_apps_are_asked_for(cfg, capture, dry_input, tmp_path, ask, answer, done):
    cfg.api_safety_checks = "acknowledge"             # that switch is about something else
    apps = FakeApps(ask)
    _, _, out, asked, _ = run_tools(cfg, capture, dry_input, tmp_path, [
        ("connected_app", {"app": "Todo", "tool": "add", "arguments": '{"text": "milk"}'})], apps, answer)
    assert bool(asked) == ask and (not ask or "Todo: add (text: milk)" in asked)
    assert bool(apps.calls) == done and (out[0] == "milk") == done


def test_nothing_is_changed_when_the_user_only_wants_to_be_shown(cfg, capture, dry_input, tmp_path):
    apps = FakeApps(False)
    _, _, out, _, _ = run_tools(cfg, capture, dry_input, tmp_path, [
        ("connected_app", {"app": "Todo", "tool": "add", "arguments": "{}"})], apps, task="where is the save button?")
    assert not apps.calls and out[0].startswith("not executed")


# ---- typed requests without a voice session, routines, the clock

class Clock:
    def __init__(self):
        self.t = 1000.0


def make_app(tmp_path, monkeypatch, busy=False, locked=False):
    from opendive.platforms.windows import app as A

    clock = Clock()
    monkeypatch.setattr(A.time, "monotonic", lambda: clock.t)
    monkeypatch.setattr(A.w, "locked", lambda: locked)
    a = object.__new__(A.App)
    a.sent, a.told, a._waiting, a._started = [], [], {}, {}
    a.planner = Planner(tmp_path / "p.json")
    a.tell = lambda title, text: a.told.append((title, text))
    a.busy = lambda: busy
    a.over_limit, a.dictation = lambda: False, None
    a.backend = type("B", (), {"submit_text": lambda _s, t: a.sent.append(t), "stop_or_end": lambda _s: a.sent.append("STOP"),
                               "recorder": type("R", (), {"active": False})(),
                               "loop": type("L", (), {"call_later": lambda _s, d, f, *x: f(*x)})()})()
    a.ui = type("U", (), {"toast": lambda _s, t, *x: None})()
    return a, clock


def test_routine_by_name_does_not_call_itself(tmp_path, monkeypatch):
    a, clock = make_app(tmp_path, monkeypatch)
    a.planner.save_routine("Start work", "open Outlook")
    assert a.said("open Slack") is None
    assert "Start work" in a.said("Start work.")
    assert a.sent == ["open Outlook"]
    assert a.said("start work") is None
    clock.t += 11
    assert a.said("run start work") and len(a.sent) == 2


def due_now(a, **kw):
    a.planner.add_reminder("open Zoom", dt.datetime.now() - dt.timedelta(seconds=1), **kw)


def test_scheduled_work_waits_ten_seconds_and_can_be_skipped(tmp_path, monkeypatch):
    a, clock = make_app(tmp_path, monkeypatch)
    due_now(a, run=True)
    a.check_plans()
    assert "10 seconds" in a.told[0][0] and a.sent == []
    clock.t += 10.1
    a.check_plans()
    a.check_plans()
    assert a.sent == ["open Zoom"]
    due_now(a, run=True)
    a.check_plans()
    a.stop()                                       # Esc Esc
    clock.t += 11
    a.check_plans()
    assert a.sent == ["open Zoom"]
    a.stop()
    assert a.sent[-1] == "STOP"


def test_scheduled_work_when_locked_or_busy(tmp_path, monkeypatch):
    for kw, last in (({"locked": True}, "locked"), ({"busy": True}, "busy")):
        a, clock = make_app(tmp_path, monkeypatch, **kw)
        due_now(a, run=True)
        a.check_plans()
        clock.t += 11
        a.check_plans()
        clock.t += 600
        a.check_plans()
        assert a.sent == [] and last in a.told[-1][1] and a._waiting == {}


def test_plain_reminder_only_tells(tmp_path, monkeypatch):
    a, _ = make_app(tmp_path, monkeypatch)
    due_now(a)
    a.check_plans()
    assert a.told == [("Reminder", "open Zoom")] and a.sent == [] and a._waiting == {}


@pytest.mark.parametrize("early", [True, False])
def test_typing_while_paused_opens_no_microphone(cfg, monkeypatch, capture, dry_input, early):
    from opendive import bus
    from opendive import main as M

    b = object.__new__(M.Backend)

    class Ui(bus.NullUi):
        def __init__(self):
            self.log = []

        def set_status(self, s):
            self.log.append(s)

        def reply(self, t, *a, **k):
            self.log.append(("reply", t))
    msg = [{"type": "message", "content": [{"type": "output_text", "text": "All done."}]}]
    b.ui, b.cfg, b.session, b._quiet, b.quiet_typing, b.extra_command = Ui(), cfg, None, None, True, None
    b.gate = ConfirmationGate()
    b.provider, b.on_quit, b._load_cal, b.model_list = "openai", None, lambda: None, lambda: ["gpt-6.1-terra"]
    client = FakeClient([stream_events("r1", msg), stream_events("r2", msg)])
    b.engine = ActionEngine(cfg, client, capture, dry_input, ui=b.ui, gate=b.gate)
    b.runner = None
    if early:
        from opendive.intents import IntentRunner
        b.runner = IntentRunner(b.engine, None, capture, b.ui)

    async def no():
        raise AssertionError("a voice session was started")
    b._start_session = no

    async def go():
        b.loop = asyncio.get_running_loop()
        await asyncio.wait_for(asyncio.wrap_future(b.submit_text("what is on my screen")), 10)
    asyncio.run(go())
    assert ("reply", "All done.") in b.ui.log and b.ui.log[-1] == bus.PAUSED and b._quiet is None


# ---- the pages

@pytest.fixture
def qt(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    W = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    yield W.QApplication.instance() or W.QApplication([])


def test_apps_page(qt):
    from opendive.platforms.windows.pages import Apps

    did = []
    p = Apps(lambda *a: did.append(a))
    p.rows["notion"].click()
    p.rows["github"].click()                       # wants a key first
    assert did == [("app_connect", {"service": "notion", "key": ""})] and not p.rows["github"].key.isHidden()
    p.rows["github"].key.setText("abc")
    p.rows["github"].click()
    assert did[-1] == ("app_connect", {"service": "github", "key": "abc"}) and p.rows["github"].key.text() == ""
    p.set_state([{"id": "notion", "name": "Notion", "tools": 3, "ask": False, "status": ""},
                 {"id": "x", "name": "", "tools": 0, "ask": True, "status": "nope"}])
    n = len(did)
    assert p.rows["notion"].btn.text() == "Disconnect" and not p.rows["notion"].ask.isChecked() and len(did) == n
    p.rows["notion"].ask.setChecked(True)
    assert did[-1] == ("app_ask", {"id": "notion", "ask": True})
    p.rows["notion"].click()
    assert did[-1] == ("app_remove", "notion")
    p.set_state([])
    assert p.rows["notion"].btn.text() == "Connect"


def test_routines_page(qt):
    from opendive.platforms.windows.pages import Routines

    did = []
    p = Routines(lambda *a: did.append(a))
    p._save()
    assert did == []
    r = {"id": "a1", "name": "Go", "steps": "open Slack", "at": "08:30", "days": "weekdays"}
    p.set_routines([r])
    p._edit(r)
    p.steps.setText("open Teams")
    p._save()
    assert did == [("routine_save", {"id": "a1", "name": "Go", "steps": "open Teams", "days": "weekdays", "at": "08:30"})]
    assert p.editing == "" and p.name.text() == ""


def test_privacy_page_saves(qt, tmp_path):
    from opendive.config import load_config
    from PySide6.QtWidgets import QLabel

    from opendive.platforms.windows.pages import Privacy
    from opendive.platforms.windows.settings_ui import Store

    f = tmp_path / "config.toml"
    p = Privacy(type("Settings", (), {"store": Store(f), "_check": lambda _s, _k: QLabel()})())
    p.name.setText("  My   Bank ")
    p._add()
    p.name.setText("my bank")
    p._add()
    names = load_config(f).private_apps
    assert names[0] == "My Bank" and names.count("My Bank") == 1 and "Bitwarden" in names


def test_windows_in_front_only_count_when_they_surely_cover(monkeypatch):
    """hwnd: (exe, title, rect, extended style, has a shape)"""
    wins = {1: ("x", "", (0, 0, 60, 60), 0, 0), 2: ("ov", "Overlay", (0, 0, 100, 100), 0x80000, 0),
            3: ("in", "Input", (0, 0, 100, 100), 0x200000, 0), 4: ("r", "Round", (0, 0, 100, 100), 0, 3),
            5: ("slack", "Slack", (20, 20, 60, 60), 0, 0), 6: ("bitwarden", "", (0, 0, 100, 100), 0, 0),
            7: None}                               # our own window: must not be asked for anything (that can deadlock)

    class U:
        IsWindowVisible = staticmethod(lambda h: True)
        IsIconic = staticmethod(lambda h: False)
        GetWindowLongW = staticmethod(lambda h, i: wins[h][3])
        GetWindowRgnBox = staticmethod(lambda h, b: wins[h][4])
        EnumWindows = staticmethod(lambda cb, _: [cb(h, 0) for h in wins])
    monkeypatch.setattr(privacy, "names", ["Bitwarden"])
    for k, v in {"user32": U, "WNDENUMPROC": lambda f: f, "is_cloaked": lambda h: False,
                 "window_pid": lambda h: privacy.os.getpid() if h == 7 else -h,
                 "process_exe": lambda p: wins[-p][0], "window_text": lambda h: wins[h][1], "window_rect": lambda h: wins[h][2]}.items():
        monkeypatch.setattr(privacy.w, k, v, raising=False)
    img = np.full((100, 100, 4), 9, np.uint8)
    privacy.paint(img, (0, 0), privacy.areas())
    seen = (img[..., 0] == 9)
    assert seen[29:71, 29:71].all() and seen.sum() == 42 * 42          # only the inside of Slack is left
