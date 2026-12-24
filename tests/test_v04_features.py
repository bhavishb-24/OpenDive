"""v0.4: daily spend cap, live plan, teach mode, command palette, ctl socket."""
import asyncio
import datetime as dt
import json
import os
import time

import numpy as np
import pytest

from opendive import bus
from opendive.engine import ActionEngine
from opendive.plan import MAX_VISIBLE, PLAN_TOOL, Plan, clean_label
from opendive.safety import ConfirmationGate
from opendive.spend import SpendTracker, read_usage, status_for

from conftest import FakeClient, stream_events


# --------------------------------------------------------------------------- spend cap

class Meter:
    def __init__(self, unpriced=False):
        self.usd, self.input_tokens, self.output_tokens, self.unpriced = 0.0, 0, 0, unpriced


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def test_spend_accumulates_across_sessions_and_resets_at_midnight(tmp_path):
    p = tmp_path / "usage.json"
    clock = Clock(dt.datetime(2026, 12, 23, 22, 0))
    m = Meter()
    tr = SpendTracker(m, 2.0, path=p, clock=clock)
    m.usd = 0.50
    assert tr.tick().state == "ok"
    m.usd = 0.90
    tr.tick()
    assert read_usage(p, "2026-12-23")["usd"] == pytest.approx(0.90)
    # app restart: a new meter starts at 0, the day's total is kept
    m2 = Meter()
    tr2 = SpendTracker(m2, 2.0, path=p, clock=clock)
    m2.usd = 0.30
    tr2.tick()
    assert read_usage(p, "2026-12-23")["usd"] == pytest.approx(1.20)
    # past midnight: yesterday no longer counts
    clock.t = dt.datetime(2026, 12, 24, 0, 1)
    m2.usd = 0.35
    st = tr2.tick()
    assert read_usage(p, "2026-12-24")["usd"] == pytest.approx(0.05)
    assert st.state == "ok" and st.used_label == "$0.05"


def test_spend_warns_once_then_blocks_and_raising_cap_unblocks(tmp_path):
    states = []
    m = Meter()
    tr = SpendTracker(m, 1.0, path=tmp_path / "u.json", on_state=lambda s: states.append(s.state))
    m.usd = 0.85
    tr.tick()
    m.usd = 0.90
    tr.tick()
    assert states == ["warn"]                         # one subtle warning, not one per tick
    m.usd = 1.01
    tr.tick()
    assert states[-1] == "over" and tr.blocked()
    assert "Daily cap reached" in tr.refusal() and "Settings" in tr.refusal()
    tr.set_caps(cap_usd=3.0)
    assert not tr.blocked() and states[-1] == "ok"
    tr.set_caps(cap_usd=0.0)
    assert tr.status().state == "off" and not tr.blocked()


def test_spend_token_cap_for_unpriced_gemini(tmp_path):
    m = Meter(unpriced=True)
    tr = SpendTracker(m, 2.0, cap_tokens=1000, path=tmp_path / "u.json")
    m.input_tokens, m.output_tokens = 700, 350
    st = tr.tick()
    assert st.state == "over" and "tokens" in st.used_label
    assert status_for({"usd": 0, "tokens": 500}, 2.0, 1000, True).state == "ok"


def test_engine_refuses_tasks_when_guard_blocks(cfg, capture, dry_input):
    class Guard:
        def blocked(self):
            return True

        def refusal(self):
            return "cap reached"
    client = FakeClient([])
    ui = bus.RecordingUi()
    eng = ActionEngine(cfg, client, capture, dry_input, ui=ui, gate=ConfirmationGate())
    eng.spend_guard = Guard()
    res = asyncio.run(eng.run_task("open firefox"))
    assert res.status == "refused" and res.summary == "cap reached"
    assert client.responses.calls == []                # no model request, no spend
    assert ("toast", "cap reached") in ui.calls


# --------------------------------------------------------------------------- live plan

def test_plan_parsing_and_window():
    p = Plan.from_args({"steps": [{"label": "Open the settings app right now please", "status": "done"},
                                  {"label": "Find Wi-Fi", "status": "pending"}, {"label": "Pick network", "status": "pending"},
                                  {"label": "Type password", "status": "pending"}, {"label": "Connect", "status": "pending"},
                                  {"label": "Check", "status": "pending"}, {"label": "extra", "status": "pending"}]})
    assert len(p.steps) == 6                           # at most 6 steps
    assert p.steps[0].label == "Open the settings app right now"   # <= 6 words
    assert p.steps[1].status == "active"               # model forgot: first unfinished step becomes active
    assert clean_label("") == "Step"
    p.advance(1)
    p.advance(2)
    p.advance(3)
    win = p.window(MAX_VISIBLE)
    assert len(win) == MAX_VISIBLE and any(s.status == "active" for _, s in win)
    p.finish("done")
    assert all(s.status in ("done", "pending") for s in p.steps) and p.outcome == "done"
    assert not Plan.from_labels(["only one"]).visible  # one step: no checklist


def test_engine_update_plan_tool_reaches_ui_and_finishes(cfg, capture, dry_input):
    s1 = stream_events("r1", [{"type": "function_call", "call_id": "p1", "name": "update_plan",
                               "arguments": json.dumps({"steps": [{"label": "Open Firefox", "status": "active"},
                                                                  {"label": "Search lofi", "status": "pending"}]})}])
    s2 = stream_events("r2", [{"type": "message", "content": [{"type": "output_text", "text": "Done."}]}])
    client = FakeClient([s1, s2])
    ui = bus.RecordingUi()
    eng = ActionEngine(cfg, client, capture, dry_input, ui=ui, gate=ConfirmationGate())
    res = asyncio.run(eng.run_task("open firefox and search lofi"))
    assert res.status == "done"
    assert any(t.get("name") == "update_plan" for t in client.responses.calls[0]["tools"])
    plans = [c[1] for c in ui.calls if c[0] == "set_plan"]
    assert plans and plans[0].steps[0].label == "Open Firefox"
    assert plans[-1].outcome == "done" and all(s.status != "active" for s in plans[-1].steps)
    assert PLAN_TOOL["strict"] is True


def test_live_plan_off_removes_tool(cfg, capture, dry_input):
    cfg.live_plan = False
    s1 = stream_events("r1", [{"type": "message", "content": [{"type": "output_text", "text": "Done."}]}])
    client = FakeClient([s1])
    eng = ActionEngine(cfg, client, capture, dry_input, gate=ConfirmationGate())
    asyncio.run(eng.run_task("hi"))
    assert not any(t.get("name") == "update_plan" for t in client.responses.calls[0]["tools"])
    assert "update_plan" not in client.responses.calls[0]["instructions"]


def test_fast_path_shows_no_plan(cfg, capture, dry_input):
    from opendive.intents import IntentRunner

    class Fast:
        def execute(self, fa):
            return "Opened Firefox"
    ui = bus.RecordingUi()
    eng = ActionEngine(cfg, FakeClient([]), capture, dry_input, ui=ui, gate=ConfirmationGate())
    r = IntentRunner(eng, Fast(), None, ui)

    async def go():
        r.submit("open firefox", models=[])
        await r.wait_idle()
    asyncio.run(go())
    assert not [c for c in ui.calls if c[0] == "set_plan"]


def test_scene_plan_expands_and_collapses_cheaply():
    pytest.importorskip("skia")
    from opendive.scene import OverlayScene

    sc = OverlayScene()
    sc.mon = (0, 0, 1366)
    sc.idle_animation = False
    sc.set_status(bus.WORKING, time.monotonic())
    t0 = time.monotonic()
    sc.frame(t0)
    base_bottom = sc.layout.bottom()
    p = Plan.from_labels(["Open Firefox", "Search lofi", "Play first video"])
    sc.set_plan(p, t0)
    assert sc.transitions_active(t0 + 0.05)            # expanding
    items = sc.frame(t0 + 1.0)
    assert sc.layout.plan is not None and sc.layout.bottom() > base_bottom
    assert any(i.key == "plan" for i in items)
    assert sc.desired_fps(t0 + 1.0, 60, 15) == 10      # only the active dot pulses, even with idle animation off
    p.finish("done")
    sc.set_plan(p, t0 + 1.0)
    assert sc.desired_fps(t0 + 1.5, 60, 15) == 0       # finished: nothing animates while it holds
    sc.frame(t0 + 1.0 + sc.PLAN_HOLD + 0.01)           # hold elapsed -> collapse starts
    sc.frame(t0 + 1.0 + sc.PLAN_HOLD + 1.0)
    sc.frame(t0 + 1.0 + sc.PLAN_HOLD + 1.1)
    assert sc.plan is None and sc.layout.plan is None


# --------------------------------------------------------------------------- teach mode

from opendive.teach import (Recorder, Replayer, Skill, SkillStore, Step, Target, crop_around, describe,  # noqa: E402
                            encode_png, ground_by_image, ground_in_elements, parse_teach_command)


def test_parse_teach_commands():
    known = {"morning routine": "morning routine"}.get
    find = lambda s: known(s.lower().replace("my ", ""))  # noqa: E731
    assert parse_teach_command("watch me", False).kind == "start"
    c = parse_teach_command("teach: export invoice", False)
    assert (c.kind, c.name) == ("start", "export invoice")
    c = parse_teach_command("done, call it morning routine", True)
    assert (c.kind, c.name) == ("stop", "morning routine")
    assert parse_teach_command("done", True).kind == "stop"
    assert parse_teach_command("cancel the recording", True).kind == "cancel"
    assert parse_teach_command("now I click save", True) is None       # narration while recording
    assert parse_teach_command("do my morning routine", False, find).name == "morning routine"
    assert parse_teach_command("do the dishes", False, find) is None   # not a skill -> normal request
    assert parse_teach_command("list my skills", False).kind == "list"
    assert parse_teach_command("delete skill morning routine", False, find).kind == "delete"


def test_palette_submit_waits_for_focus_handback(tmp_path):
    pytest.importorskip("gi")
    if not os.environ.get("DISPLAY"):
        pytest.skip("needs a display")
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    from opendive.palette import CommandPalette

    got = []
    pal = CommandPalette(got.append, focus=FocusKeeper(), history_file=tmp_path / "h.json", submit_delay_ms=60)
    pal.open()
    pal.entry.set_text("press enter")
    pal.entry.emit("activate")
    assert got == []                                   # not yet: the previous window is being re-focused
    t0 = time.monotonic()
    while not got and time.monotonic() - t0 < 2:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.01)
    assert got == ["press enter"]


class Frame:
    def __init__(self, rgb):
        from opendive.geometry import Region

        self._rgb = rgb
        self.region = Region(0, 0, rgb.shape[1], rgb.shape[0])
        self.width, self.height = rgb.shape[1], rgb.shape[0]

    def rgb(self):
        return self._rgb


class Cap:
    def __init__(self, rgb):
        self.f = Frame(rgb)

    def latest(self):
        return self.f

    def grab_now(self):
        return self.f

    def wait_settled(self, *a, **k):
        return self.f


class El:
    def __init__(self, name, role, x, y, w=80, h=30, source="atspi"):
        self.name, self.role, self.x, self.y, self.w, self.h, self.source = name, role, x, y, w, h, source

    @property
    def center(self):
        return self.x + self.w // 2, self.y + self.h // 2


class Snapper:
    available = True

    def __init__(self, at=None, collect=None):
        self.at, self._collect = at, collect or []

    def snap(self, x, y):
        return x, y, self.at

    def collect(self):
        return list(self._collect)


def _desk(seed=1):
    rng = np.random.default_rng(seed)
    return (rng.integers(0, 255, (400, 600, 3))).astype(np.uint8)


def test_recorder_captures_targets_not_just_coordinates():
    rec = Recorder(Cap(_desk()), Snapper(El("Save", "push button", 100, 50)), window_title=lambda: "Text Editor",
                   clock=Clock(0.0))
    rec.ignore_combos = {"super+space"}
    rec.start()
    rec.on_click(120, 60)
    rec.clock.t = 0.2
    rec.on_click(121, 61)                               # double click
    for ch in "hellp":
        rec.on_key(ch, ch)
    rec.on_key("BackSpace", "")
    rec.on_key("o", "o")
    rec.on_key("space", "super+space" and "", ("super",))   # OpenDive's own palette hotkey
    rec.on_key("l", "l", ("ctrl",))
    rec.on_key("Shift_L", "")
    rec.paused = lambda: True
    rec.on_key("x", "x")                                # typed into OpenDive's palette: ignored
    rec.paused = lambda: False
    sk = rec.stop("save doc")
    kinds = [s.kind for s in sk.steps]
    assert kinds == ["click", "type", "key"]
    c = sk.steps[0]
    assert c.count == 2 and c.target.name == "Save" and c.target.role == "push button" and c.target.crop
    assert c.target.window == "Text Editor" and c.label == "Double-click Save"
    assert 'double-click the "Save" push button in Text Editor' == c.desc
    assert sk.steps[1].text == "hello" and sk.steps[2].keys == ["ctrl", "l"]


def test_recorder_ignores_clicks_on_opendive_overlay():
    rec = Recorder(Cap(_desk()), None, exclude=lambda: [(500, 0, 100, 60)])
    rec.start()
    rec.on_click(550, 20)
    assert rec.stop("x") is not None and rec.steps == []


def test_skill_store_roundtrip(tmp_path):
    st = SkillStore(tmp_path)
    sk = Skill("Morning Routine", [Step("click", target=Target(name="Inbox", role="link"))], created=1.0)
    st.save(sk)
    assert st.names() == ["Morning Routine"]
    back = st.load("morning routine")
    assert back.steps[0].target.name == "Inbox"
    assert st.find("my morning routine") == "Morning Routine"
    assert st.list()[0]["steps"] == 1
    assert st.delete("Morning Routine") and st.names() == []


def test_grounding_prefers_name_over_recorded_position():
    step = Step("click", x=100, y=100, screen=(600, 400), target=Target(name="Send", role="push button"))
    els = [El("Cancel", "push button", 80, 90), El("Send", "push button", 400, 300), El("Send", "label", 380, 290)]
    g = ground_in_elements(step, els)
    assert (g.x, g.y) == (440, 315) and g.via == "atspi"   # moved button found by name+role, not the old spot
    assert ground_in_elements(Step("click", target=Target(name="Archive")), els) is None


def test_grounding_by_image_finds_moved_target():
    pytest.importorskip("cv2")
    desk = _desk(3)
    crop, x0, y0 = crop_around(desk, 200, 150, with_origin=True)
    step = Step("click", x=200, y=150, target=Target(crop=encode_png(crop), cx=200 - x0, cy=150 - y0))
    moved = np.roll(desk, (40, 90), axis=(0, 1))
    g = ground_by_image(step, moved)
    assert (g.x, g.y) == (290, 190) and g.via == "image"
    assert ground_by_image(step, _desk(9)) is None        # different screen: no blind click


class DryInp:
    def __init__(self):
        import threading

        self.events, self.cancel_event = [], threading.Event()

    def click(self, x, y, button="left", keys=None):
        self.events.append(("click", x, y))

    def double_click(self, x, y, keys=None):
        self.events.append(("double", x, y))

    def keypress(self, keys):
        self.events.append(("keys", tuple(keys)))

    def type_text(self, text):
        self.events.append(("type", text))

    def scroll(self, x, y, sx, sy):
        self.events.append(("scroll", sy))

    def pointer(self):
        return (0, 0)


class FakeEngine:
    def __init__(self, status="done"):
        self.tasks, self.status = [], status

    async def run_task(self, task, context="", progress=None, confirm_clicks=False):
        from opendive.engine import TaskResult

        self.tasks.append((task, confirm_clicks))
        return TaskResult(self.status, "ok")


def test_replay_regrounds_and_falls_back_to_model_never_blind():
    skill = Skill("demo", [
        Step("click", label="Click Send", x=100, y=100, target=Target(name="Send", role="push button")),
        Step("type", label="Type hi", text="hi"),
        Step("click", label="Click Archive", desc='click the "Archive" button in Mail', x=50, y=50,
             target=Target(name="Archive", role="push button")),
        Step("key", label="Press Return", keys=["Return"]),
    ])
    ui = bus.RecordingUi()
    inp, eng = DryInp(), FakeEngine()
    rp = Replayer(eng, inp, Cap(_desk()), Snapper(collect=[El("Send", "push button", 400, 300)]), None, ui,
                  retries=1, retry_wait=0)
    status, summary = asyncio.run(rp.run(skill))
    assert status == "done", summary
    assert inp.events[0] == ("click", 440, 315)
    assert ("click", 50, 50) not in inp.events            # the unfindable step was NOT clicked at its old spot
    assert eng.tasks and "Archive" in eng.tasks[0][0] and eng.tasks[0][1] is True
    assert [v["via"] for v in rp.log] == ["atspi", "model"]
    plans = [c[1] for c in ui.calls if c[0] == "set_plan"]
    assert plans[0].steps[0].label == "Click Send" and plans[-1].outcome == "done"


def test_replay_stops_when_fallback_fails():
    skill = Skill("demo", [Step("click", label="Click Gone", target=Target(name="Gone")), Step("key", keys=["a"])])
    inp = DryInp()
    status, summary = asyncio.run(Replayer(FakeEngine("failed"), inp, Cap(_desk()), Snapper(), None, None,
                                           retries=1, retry_wait=0).run(skill))
    assert status == "failed" and "step 1" in summary and inp.events == []


def test_describe_labels_are_short():
    lab, desc = describe(Step("type", text="a very long sentence that keeps going on and on"))
    assert len(lab.split()) <= 6 and desc.startswith('type "a very long')


def test_backend_teach_commands_and_recording_guard(tmp_path, monkeypatch):
    from opendive.main import Backend, _TaskGuard

    monkeypatch.setattr("opendive.teach.skills_dir", lambda: tmp_path)
    b = Backend.__new__(Backend)
    b.ui = bus.RecordingUi()
    b.recorder = Recorder(Cap(_desk()), None, clock=Clock(0.0))
    b.skills = SkillStore(tmp_path)
    b.engine = type("E", (), {"busy": False})()
    b.inp = type("I", (), {"injected_recently": lambda self: False})()

    class Spend:
        def blocked(self):
            return False

    b.spend = Spend()
    monkeypatch.setattr("opendive.teach.X11RecordSource.start", lambda self: True)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    assert "Recording" in b.handle_command("watch me")
    assert ("set_sticky_status", bus.RECORDING) in b.ui.calls
    assert _TaskGuard(b).blocked() and "Recording" in _TaskGuard(b).refusal()
    b.recorder.on_key("Return", "")
    reply = b.handle_command("done")
    assert "What should I call it" in reply
    assert "Saved" in b.handle_command("call it enter key")
    assert b.skills.names() == ["enter key"]
    assert not _TaskGuard(b).blocked()
    assert "enter key" in b.handle_command("list my skills")


# --------------------------------------------------------------------------- palette

from opendive.palette import FocusKeeper, add_history, build_rows, load_history, row_command  # noqa: E402


def test_palette_rows_and_history(tmp_path):
    p = tmp_path / "h.json"
    add_history("open youtube", p)
    add_history("switch to luna", p)
    add_history("Open YouTube", p)                       # dedupe, newest first
    assert load_history(p) == ["Open YouTube", "switch to luna"]
    rows = build_rows("", load_history(p), ["morning routine"])
    assert rows[0] == ("skill", "morning routine") and row_command(*rows[0]) == "do morning routine"
    assert build_rows("luna", load_history(p), ["morning routine"]) == [("recent", "switch to luna")]


def test_focus_keeper_restores_previous_window_only():
    activated = []
    fk = FocusKeeper(lambda: 0x42, activated.append, own=lambda: {0x99})
    fk.remember()
    assert fk.restore() and activated == [0x42]
    assert not fk.restore()                              # one restore per open
    fk = FocusKeeper(lambda: 0x99, activated.append, own=lambda: {0x99})
    fk.remember()                                        # our own window was active: nothing to give back
    assert not fk.restore()


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs a display (xvfb-run)")
def test_palette_focus_lifecycle_gtk(tmp_path):
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    from opendive.palette import CommandPalette

    order = []
    fk = FocusKeeper(lambda: 0x1234, lambda wid: order.append(("restore", wid)))
    pal = CommandPalette(lambda t: order.append(("submit", t)), lambda: ["morning routine"], focus=fk,
                         history_file=tmp_path / "h.json", submit_delay_ms=0)

    def pump():
        for _ in range(20):
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
            time.sleep(0.005)

    def key(keyval):
        ev = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
        ev.keyval = keyval
        return pal._on_key(pal.win, ev)

    # Esc: closes, destroys the window and gives focus back
    pal.open()
    pump()
    assert pal.is_open and pal.entry.has_focus() or pal.entry.is_focus()
    assert key(Gdk.KEY_Escape)
    pump()
    assert not pal.is_open and order == [("restore", 0x1234)]
    # Enter: focus goes back BEFORE the text is sent (the task may type into that window)
    order.clear()
    pal.open()
    pal.entry.set_text("open youtube")
    pal.entry.emit("activate")
    pump()
    assert order == [("restore", 0x1234), ("submit", "open youtube")]
    # arrow to a skill row then Enter
    order.clear()
    pal.open()
    pump()
    key(Gdk.KEY_Down)
    pal.entry.emit("activate")
    assert order == [("restore", 0x1234), ("submit", "do morning routine")]
    # clicking elsewhere: closes without stealing focus back
    order.clear()
    pal.open()
    pal._on_focus_out()
    pump()
    assert not pal.is_open and order == []


# --------------------------------------------------------------------------- ctl socket

@pytest.mark.skipif(__import__("sys").platform == "darwin", reason="Linux-only (Wayland / opendive ctl)")
def test_ctl_roundtrip(tmp_path):
    from opendive.ctl import CtlServer, send

    got = []
    path = tmp_path / "s.sock"
    srv = CtlServer({"palette": lambda: got.append("palette")}, path=path)
    assert srv.start()
    assert send("palette", path)
    for _ in range(50):
        if got:
            break
        time.sleep(0.02)
    srv.stop()
    assert got == ["palette"] and not path.exists()
    with pytest.raises(ValueError):
        send("rm -rf", path)
