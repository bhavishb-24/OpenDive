"""v0.3 speed: fast-path parsing/execution, clause splitting, early start, multi-intent queue, latency."""
import asyncio
import os
import time

import pytest

from opendive.config import Config
from opendive.engine import TaskResult
from opendive.fastpath import FastAction, FastExecutor, normalize, parse_fast
from opendive.input import DryRunBackend, InputController
from opendive.intents import EarlyStarter, IntentRunner, contextual_fast, split_clauses
from opendive.live import LiveSession, TextSession

from test_live import FakeEngine

WHICH = lambda c: "/usr/bin/" + c  # noqa: E731


@pytest.mark.parametrize("text,kind,first", [
    ("open youtube", "open", ("url", "https://www.youtube.com/")),
    ("Hey, can you open YouTube please", "open", ("url", "https://www.youtube.com/")),
    ("um open youtube uh", "open", ("url", "https://www.youtube.com/")),
    ("open github.com", "open", ("url", "https://github.com")),
    ("go to wikipedia dot org", "open", ("url", "https://wikipedia.org")),
    ("search youtube for lofi beats", "open", ("url", "https://www.youtube.com/results?search_query=lofi+beats")),
    ("scroll down", "scroll", ("scroll", ("down", 3))),
    ("scroll up a lot", "scroll", ("scroll", ("up", 8))),
    ("press enter", "key", ("keys", ["Return"])),
    ("press ctrl+shift+t", "key", ("keys", ["ctrl", "shift", "t"])),
    ("press control plus c", "key", ("keys", ["ctrl", "c"])),
    ("go back", "key", ("keys", ["alt", "Left"])),
    ("new tab", "key", ("keys", ["ctrl", "t"])),
    ("close this tab", "key", ("keys", ["ctrl", "w"])),
    ("close this", "key", ("keys", ["alt", "F4"])),
    ("volume up", "volume", ("volume", "+10%")),
    ("set the volume to 40 percent", "volume", ("volume", "40%")),
    ("mute", "volume", ("volume", "mute")),
    ("maximize", "window", ("wmctrl", ["-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"])),
])
def test_fast_path_matches(text, kind, first):
    fa = parse_fast(text, which=WHICH)
    assert fa is not None and fa.kind == kind and fa.steps[0] == first


def test_fast_path_apps_need_the_binary():
    assert parse_fast("open firefox", which=WHICH).steps[0] == ("app", ["firefox"])
    assert parse_fast("open firefox", which=lambda c: None) is None      # not installed -> the model handles it


@pytest.mark.parametrize("text", [
    "open the settings for my printer", "close the cookie banner", "where is the save button",
    "show me where the wifi settings are", "switch to luna", "fastest mode", "click the blue button",
    "type hello into the search box", "open the second link and summarize it", "scroll down until you see pricing",
    "press the save button in the dialog", "",
])
def test_fast_path_rejects_anything_needing_the_model(text):
    assert parse_fast(text, ["gpt-6.1-terra", "gpt-6-luna"], which=WHICH) is None


def test_play_on_youtube_queues_a_follow_up_click():
    fa = parse_fast("play lofi beats on youtube")
    assert fa.steps[0][1].endswith("search_query=lofi+beats") and "first video" in fa.follow_up


def test_contextual_search_after_opening_a_site():
    fa = contextual_fast("search for lofi", parse_fast("search for lofi"), "youtube")
    assert fa.steps[0][1] == "https://www.youtube.com/results?search_query=lofi"
    assert contextual_fast("search for lofi", None, "") is None


def test_normalize_strips_politeness_and_fillers():
    assert normalize("Hey OpenDive, could you please open YouTube for me, um?") == "open youtube"


class Rec:
    def __init__(self):
        self.calls = []

    def run(self, args, **kw):
        self.calls.append(("run", list(args)))

        class R:
            stdout = "X=10\nY=20\nWIDTH=800\nHEIGHT=600\n"
        return R()

    def popen(self, args):
        self.calls.append(("popen", list(args)))


def _inp():
    return InputController(DryRunBackend(start=(5, 5)), glide_ms=0, type_delay_ms=0)


def test_fast_executor_runs_each_kind(monkeypatch):
    import shutil

    monkeypatch.setattr(shutil, "which", lambda c: "/usr/bin/" + c)
    rec, inp = Rec(), _inp()
    ex = FastExecutor(inp, run=rec.run, popen=rec.popen)
    ex.execute(parse_fast("open youtube"))
    assert ("popen", ["xdg-open", "https://www.youtube.com/"]) in rec.calls
    ex.browser = "firefox --new-tab"
    ex.execute(parse_fast("open github.com"))
    assert ("popen", ["firefox", "--new-tab", "https://github.com"]) in rec.calls
    ex.execute(parse_fast("press ctrl+l"))
    assert ("key", "Control_L", True) in inp.b.events and ("key", "l", True) in inp.b.events
    ex.execute(parse_fast("scroll down"))
    assert ("move", 410, 320) in inp.b.events                    # centre of the active window
    assert [e for e in inp.b.events if e[0] == "button" and e[1] == 5]
    ex.execute(parse_fast("volume up"))
    assert ("run", ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"]) in rec.calls


def test_fast_executor_ignores_an_earlier_stop():
    """Bug found in audit: a Stop leaves inp.cancel_event set; the next instant command must still run."""
    inp = _inp()
    inp.cancel_event.set()
    FastExecutor(inp, run=Rec().run, popen=Rec().popen).execute(parse_fast("press enter"))
    assert ("key", "Return", True) in inp.b.events


# --------------------------------------------------------------------------- clause splitting / early start

def test_split_clauses():
    c = split_clauses("open youtube, ummm, and then search for lofi beats")
    assert [(x.text, x.complete) for x in c] == [("open youtube", True), ("search for lofi beats", False)]
    assert [x.text for x in split_clauses("search for salt and pepper")] == ["search for salt and pepper"]
    assert [x.text for x in split_clauses("open gmail and compose an email to bob")] == ["open gmail", "compose an email to bob"]
    c = split_clauses("open youtube, no, wait, actually open gmail")
    assert c[-1].text == "open gmail" and c[-1].correction


def test_early_start_fires_during_the_um():
    e = EarlyStarter()
    got = []
    utt = ""
    for i, d in enumerate(["open", " youtube", ",", " ummm"]):
        utt += d
        got.append([c.text for c in e.feed(utt, now=i * 0.1)])
    assert got[2] == ["open youtube"]                 # emitted as soon as the comma arrived
    assert e.feed(utt + " and then search for cats", now=1.0) == []   # incomplete: waits
    assert [c.text for c in e.feed(utt + " and then search for cats", final=True, now=1.1)] == ["search for cats"]


def test_early_start_stable_tail_for_fast_commands():
    e = EarlyStarter(stable_s=0.35)
    assert e.feed("press enter", now=0.0) == []
    assert [c.text for c in e.feed("press enter", now=0.4)] == ["press enter"]


def test_early_start_never_guesses_unclear_clauses():
    e = EarlyStarter()
    assert e.feed("the file on my desktop, open it, um", now=0) == []
    e = EarlyStarter()
    assert [c.text for c in e.feed("hey opendive, open youtube, um", now=0)] == ["open youtube"]


class QEngine(FakeEngine):
    def __init__(self):
        super().__init__()
        self.kw = []

    async def run_task(self, task, context="", progress=None, **kw):
        self.kw.append(kw)
        return await super().run_task(task, context, progress)


class FakeFast:
    def __init__(self):
        self.done = []

    def execute(self, fa):
        self.done.append((time.monotonic(), fa.label))
        return fa.label


def test_runner_runs_in_order_fast_first_and_reports():
    async def go():
        eng, fast = QEngine(), FakeFast()
        reports = []
        r = IntentRunner(eng, fast, report=lambda g, st, s: reports.append((g, st, s)))
        g = r.new_group()
        r.submit("open youtube", group=g)
        r.submit("click the first video", early=True, group=g)
        await asyncio.sleep(0.3)
        return eng, fast, reports
    eng, fast, reports = asyncio.run(go())
    assert fast.done[0][1] == "Opening Youtube"
    assert eng.calls[0][0] == "click the first video" and eng.kw[0] == {"confirm_clicks": True}
    assert "Already done just now: Opening Youtube" in eng.calls[0][1]
    assert reports == [(1, "done", "Opening Youtube Finished: click the first video")]


def test_runner_cancel_last_and_all():
    async def go():
        eng = QEngine()
        r = IntentRunner(eng, FakeFast())
        r.submit("click save")
        r.submit("close the window please now")
        await asyncio.sleep(0)
        dropped = r.cancel_last()
        n = r.cancel_all()
        await asyncio.sleep(0.2)
        return dropped, n, eng
    dropped, n, eng = asyncio.run(go())
    assert dropped == "close the window please now" and n >= 1 and eng.cancelled >= 1


# --------------------------------------------------------------------------- voice session with early start

def _voice_session(cfg=None):
    eng, fast = QEngine(), FakeFast()
    r = IntentRunner(eng, fast)
    s = LiveSession(cfg or Config(api_key="k"), eng, capture=None, runner=r)
    sent = []
    s.send = sent.append
    return s, eng, fast, sent


def test_voice_early_start_then_delegation_attaches():
    async def go():
        s, eng, fast, sent = _voice_session()
        s.loop = asyncio.get_running_loop()
        t0 = time.monotonic()
        for d in ["open", " youtube", ",", " ummm"]:
            s.handle_event({"type": "session.input_transcript.delta", "delta": d})
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        early_ms = (fast.done[0][0] - t0) * 1000 if fast.done else None
        for d in [" and then", " click the first video"]:
            s.handle_event({"type": "session.input_transcript.delta", "delta": d})
        s.handle_event({"type": "session.delegation.created", "delegation": {"id": "d1", "target": "client"}})
        await asyncio.sleep(0.3)
        return eng, fast, sent, early_ms
    eng, fast, sent, early_ms = asyncio.run(go())
    assert fast.done and early_ms is not None and early_ms < 100     # YouTube opened during the "ummm"
    assert [c[0] for c in eng.calls] == ["click the first video"]     # rest queued, executed next, not twice
    final = [e for e in sent if e["type"] == "session.commentary.append"]
    assert final and final[-1]["delegation_id"] == "d1"
    assert "Opening Youtube" in final[-1]["content"] and "click the first video" in final[-1]["content"]


def test_voice_correction_cancels_pending():
    async def go():
        s, eng, fast, sent = _voice_session()
        s.loop = asyncio.get_running_loop()
        r = s.voice.runner
        r.submit("compose an email to bob", group=r.new_group())
        s.voice.group = r.group
        for d in ["no wait,", " open gmail,", " um"]:
            s.handle_event({"type": "session.input_transcript.delta", "delta": d})
        await asyncio.sleep(0.2)
        return eng, fast
    eng, fast = asyncio.run(go())
    assert [f[1] for f in fast.done] == ["Opening Gmail"]
    assert eng.cancelled >= 1 or not eng.calls


def test_delegation_before_transcript_waits_instead_of_repeating_old_task():
    """Audit bug: v0.2 re-ran the PREVIOUS request when the delegation beat the transcript."""
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        s.send = lambda e: None
        s.loop = asyncio.get_running_loop()
        s.handle_event({"type": "session.input_transcript.delta", "delta": "delete the old draft"})
        s.handle_event({"type": "session.delegation.created", "delegation": {"id": "a", "target": "client"}})
        await asyncio.sleep(0.15)
        s.handle_event({"type": "session.delegation.created", "delegation": {"id": "b", "target": "client"}})
        await asyncio.sleep(0.2)
        s.handle_event({"type": "session.input_transcript.delta", "delta": " now open the trash folder"})
        await asyncio.sleep(0.6)
        return eng
    eng = asyncio.run(go())
    tasks = [c[0] for c in eng.calls]
    assert tasks[0] == "delete the old draft"
    assert tasks.count("delete the old draft") == 1
    assert any("open the trash folder" in t for t in tasks[1:])


def test_text_session_multi_intent_queue():
    async def go():
        eng, fast = QEngine(), FakeFast()
        from opendive import bus
        ui = bus.RecordingUi()
        r = IntentRunner(eng, fast, ui=ui)
        s = TextSession(eng, ui, runner=r)
        await s.connect()
        s.submit_text("open youtube and then click the first video")
        await asyncio.sleep(0.3)
        return eng, fast, ui
    eng, fast, ui = asyncio.run(go())
    assert fast.done and eng.calls[0][0] == "click the first video"
    assert any(c[0] == "reply" for c in ui.calls)


# --------------------------------------------------------------------------- latency (measured, printed)

def test_latency_fast_path_vs_model_round_trip(capsys):
    """Fast path: parse + execute with the dry-run backend. The v0.2 path needed a model round trip
    (simulated here at a conservative 1.2 s for gpt-6.1-terra's first computer_call)."""
    inp = _inp()
    ex = FastExecutor(inp, run=Rec().run, popen=Rec().popen)
    t0 = time.perf_counter()
    n = 50
    for _ in range(n):
        ex.execute(parse_fast("press enter"))
        ex.execute(parse_fast("open youtube"))
    per = (time.perf_counter() - t0) / (2 * n) * 1000
    print(f"\n[latency] fast-path parse+execute: {per:.2f} ms per command (v0.2: >= 1 model round trip, ~1-3 s)")
    assert per < (100 if os.environ.get("CI") else 25)      # shared CI machines oversleep; still far below a round trip


def test_latency_early_start_vs_end_of_utterance():
    """Early start acts at the first delimiter; v0.2 waited for the end of the sentence + delegation."""
    async def go():
        s, eng, fast, sent = _voice_session()
        s.loop = asyncio.get_running_loop()
        words = ["open", " youtube", ",", " ummm", " and", " then", " search", " for", " cats"]
        t_comma = None
        for w in words:
            s.handle_event({"type": "session.input_transcript.delta", "delta": w})
            if w == "," and t_comma is None:
                t_comma = time.monotonic()
            await asyncio.sleep(0.12)                  # ~ speech pace
        t_end = time.monotonic()
        return fast, t_comma, t_end
    fast, t_comma, t_end = asyncio.run(go())
    started = fast.done[0][0]
    ahead_ms = (t_end - started) * 1000
    print(f"\n[latency] early start: action {((started - t_comma) * 1000):.1f} ms after the comma, "
          f"{ahead_ms:.0f} ms before the sentence ended")
    assert started - t_comma < 0.1 and ahead_ms > 500
