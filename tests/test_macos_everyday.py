"""Everyday Mac requests: read right, done without a model, and nothing sent without a yes. Nothing here touches the Mac."""
import asyncio
import datetime as dt
import sys
import time
from types import SimpleNamespace as NS

import pytest

from opendive import bus, host
from opendive.commands import parse_command
from opendive.config import Config
from opendive.engine import ActionEngine, TaskResult
from opendive.fastpath import FastExecutor, NeedsModel, parse_fast
from opendive.intents import EarlyStarter, IntentRunner, split_clauses
from opendive.platforms.macos import later, people
from opendive.platforms.macos.people import Draft, Person
from opendive.safety import ConfirmationGate, Risk, parse_send_ok

NOW = dt.datetime(2026, 12, 24, 14, 30)                    # a Thursday
MOM = Person(("mom",), "Mom", ("+1 (555) 010-0001",), ("mom@example.com",))
SAMS = [Person(("sam reed", "sam", "reed"), "Sam Reed", ("5550100002",)), Person(("sam holt", "sam", "holt"), "Sam Holt", ("5550100003",))]


@pytest.fixture(autouse=True)
def mac(monkeypatch):
    from opendive.platforms.macos import apps

    monkeypatch.setattr(host, "IS_MAC", True)
    monkeypatch.setattr(apps, "_cache", (time.monotonic(), {n: f"/Applications/{n.title()}.app" for n in
                                                           ("spotify", "notes", "finder", "opendive", "system settings")}))


@pytest.mark.parametrize("text, step", [
    ("pause", ("media", "pause")), ("pause the music", ("media", "pause")), ("skip this song", ("media", "next")),
    ("quit spotify", ("quit", "/Applications/Spotify.app")), ("close spotify", ("quit", "/Applications/Spotify.app")),
    ("take a screenshot", ("keys", ["cmd", "shift", "3"])), ("lock my mac", ("keys", ["ctrl", "cmd", "q"])),
    ("turn on dark mode", ("dark", True)), ("turn off dark mode", ("dark", False)), ("switch to light mode", ("dark", False)),
    ("turn dark mode off", ("dark", False)), ("what time is it?", ("say", "time")), ("set brightness to 40%", ("brightness", "40")),
    ("reopen the tab i just closed", ("keys", ["cmd", "shift", "t"])), ("um, type Hello World", ("type", "Hello World")),
    ("set a timer for an hour and a half", ("timer", (5400, ""))), ("set a 10 minute timer for the pasta", ("timer", (600, "pasta"))),
    ("um open uh spotify", ("app", ["open", "-a", "/Applications/Spotify.app"])),
])
def test_everyday_requests_need_no_model(text, step):
    assert parse_fast(text).steps[0] == step


@pytest.mark.parametrize("text", [
    "stop", "skip", "close the cookie banner", "quit finder", "quit opendive", "type my password", "type hello in the search box",
    "open the settings for my printer", "message bhavish on discord saying hi", "text mom", "send an email to my teacher",
    "text editor please open", "remind me to pay rent every month", "remind me to call mom next week", "empty the trash", "turn off wifi",
])
def test_unclear_or_risky_requests_still_go_to_the_model(text):
    assert parse_fast(text) is None


def test_uh_huh_is_a_word():
    assert "uh huh" in parse_fast("play uh huh on youtube").label


@pytest.mark.parametrize("text, what, at", [
    ("to call mom at 5", "call mom", (24, 17, 0)), ("at 5:30 p.m. to call mom", "call mom", (24, 17, 30)),
    ("to buy milk tomorrow at nine", "buy milk", (25, 9, 0)), ("in 20 minutes to check the oven", "check the oven", (24, 14, 50)),
    ("on friday at 3pm to go out", "go out", (25, 15, 0)), ("tonight to take out the trash", "take out the trash", (24, 20, 0)),
    ("at 9 to sleep", "sleep", (24, 21, 0)), ("to eat at noon", "eat", (25, 12, 0)), ("to go for a run tomorrow morning at 6", "go for a run", (25, 6, 0)),
    ("to call at 1 pm", "call", (25, 13, 0)),
])
def test_reminder_times(text, what, at):
    assert later.split_reminder(text, NOW) == (what, dt.datetime(2026, 12, *at))


@pytest.mark.parametrize("text", ["to look at 5 houses", "to meet sam at 5 at the park", "to call mom next month", "at 5"])
def test_a_time_it_is_not_sure_about_is_not_guessed(text):
    assert later.split_reminder(text, NOW) is None


@pytest.mark.parametrize("text", ["text mom sorry i'm late, open the door and send my love", "remind me to buy milk and send the email at six"])
def test_the_users_own_words_are_never_cut_into_commands(text):
    assert [c.text for c in split_clauses(text, final=True)] == [text]
    assert [c.text for c in split_clauses("open spotify and " + text, final=True)] == ["open spotify", text]
    early = EarlyStarter(stable_s=0.0)
    for i in range(len(text) + 1):                          # while it is still being said
        assert early.feed(text[:i], now=float(i)) == []


def test_nothing_starts_in_the_middle_of_an_uh():
    assert EarlyStarter(stable_s=0.0).feed("search for, um", now=1.0) == [] == EarlyStarter(stable_s=0.0).feed("open the uh", now=1.0)


# ---------------------------------------------------------------- texts
def test_people():
    assert people.pick("mom that i'm on my way", [MOM]) == ([MOM], "i'm on my way")
    assert people.pick("Sam Holt saying Hi Sam", SAMS) == ([SAMS[1]], "Hi Sam")
    assert len(people.pick("sam hi", SAMS)[0]) == 2 and people.pick("bob hi", SAMS)[0] == []
    assert people.pick("+1 555 010 0009 hello", [])[1] == "hello"


def test_the_words_of_a_text_never_become_part_of_the_script():
    seen = []
    evil = '" & (do shell script "x") & "'
    assert people.send(Draft("Mom", "+1 (555) 010-0001", evil), lambda a, **kw: seen.append(a) or NS(returncode=0, stderr="")) == "sent it to Mom"
    assert seen[0][-2:] == ["+15550100001", evil] and evil not in seen[0][2]
    assert "nothing went out" in people.send(Draft("Mom", "1", "x"), lambda a, **kw: NS(returncode=1, stderr="no"))


@pytest.mark.parametrize("text, ok", [("yes", True), ("yeah, send it", True), ("okay", True), ("yes but say i'm late", None),
                                      ("send it to dad", None), ("no", False), ("yes no wait", False), ("what", None)])
def test_only_a_plain_yes_sends(text, ok):
    assert parse_send_ok(text) is ok


class Fast(FastExecutor):
    def __init__(self):
        super().__init__(NS())
        self.sent = []

    def draft(self, fa):
        return Draft("Mom", "1", fa.steps[0][1])

    def send(self, d):
        self.sent.append(d.body)
        return "sent it"

    def _host_op(self, op, arg):
        if op == "type":
            raise NeedsModel("no field")
        self._said = "it's 5" if op == "say" else ""
        return True


class Engine:
    busy, idle_status = False, bus.LISTENING
    ask_user = ActionEngine.ask_user

    def __init__(self):
        self.costs = NS(video_on=lambda on: None)
        self.gate, self.ui, self.tasks = ConfirmationGate(), bus.RecordingUi(), []

    async def run_task(self, text, ctx="", progress=None, **kw):
        self.tasks.append(text)
        return TaskResult("done", "did it")

    def cancel(self):
        pass


def go(text, during):
    async def main():
        e, f, out = Engine(), Fast(), []
        r = IntentRunner(e, f, report=lambda g, st, s: out.append(s))
        r.submit(text, group=r.new_group())
        await asyncio.sleep(0.05)
        during(e, r)
        await r.wait_idle(2)
        return e, f, out
    return asyncio.run(main())


@pytest.mark.parametrize("answer, sent", [("yes", ["mom hi there"]), ("no", []), (None, [])])
def test_a_text_waits_for_a_yes(answer, sent):
    e, f, out = go("text mom hi there", lambda e, r: e.gate.offer_text(answer) if answer else r.cancel_all())
    assert f.sent == sent and e.tasks == [] and len(out) == 1
    assert ("ask_confirmation", 'send this to Mom? "mom hi there"') in e.ui.calls


def test_quick_answers_and_falling_back_to_the_model():
    assert go("what time is it", lambda e, r: None)[2] == ["it's 5"]
    e, _, out = go("type hello", lambda e, r: None)
    assert e.tasks == ["type hello"] and out == ["did it"]


def test_hearing_the_yes_does_not_send_twice(cfg):
    from opendive.live import LiveSession

    async def main():
        e = Engine()
        s = LiveSession(cfg, e, None, runner=IntentRunner(e, Fast()))
        s.loop, said = asyncio.get_running_loop(), []
        s.commentary = lambda t, d=None: said.append((d, t))
        s._start_task("d1", "text mom hi")
        await asyncio.sleep(0.05)
        s._on_user_speech("yes")
        assert e.gate.waiting                                  # "but ..." could still follow
        s._start_task("d2", "text mom hi")                     # the voice model repeats itself, before and after the yes
        await asyncio.sleep(1.1)
        s._start_task("d3", "send the text to mom")
        await s.voice.runner.wait_idle(2)
        return e, s.voice.runner.fast, said
    e, f, said = asyncio.run(main())
    assert f.sent == ["mom hi"] and e.tasks == [] and {d for d, _ in said} == {"d1", "d2", "d3"}


# ---------------------------------------------------------------- timers
def test_timers():
    sent, shown = [], []
    n = NS(send=lambda *a: sent.append(a), clear=lambda tag: sent.append(tag))
    t = later.Timers(n, shown.append, lambda: None)
    assert t.start(300, "pasta") == "5 minutes timer set for pasta" and "left" in t.left()
    assert t.cancel() == "timer cancelled" and sent[-1] == sent[0][2] and t.left() == "no timer is running"
    t = later.Timers(None, shown.append, lambda: None)      # notifications not allowed
    t.start(0, "")
    time.sleep(0.1)
    assert shown and "done" in shown[0]


# ---------------------------------------------------------------- backup voice
class Ear:
    def __init__(self, heard, failed, level):
        self.heard, self.failed, self.turns, self.stopped = heard, failed, 0, False

    def start(self):
        return ""

    def next(self):
        self.turns += 1

    def stop(self):
        self.stopped = True


def test_backup_voice_runs_a_finished_sentence_once(cfg):
    from opendive.platforms.macos.voice import LocalVoiceSession

    async def main():
        e = Engine()
        ui = bus.RecordingUi()
        s = LocalVoiceSession(cfg, e, None, ui, IntentRunner(e, Fast()), Ear)
        await s.connect()
        for t in ("what", "what time", "what time is it"):
            s._ear.heard(t)
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.2)
        await s.close()
        return ui.calls, s._ear
    calls, ear = asyncio.run(main())
    assert [c for c in calls if c[0] == "reply"] == [("reply", "it's 5", True)] and ear.turns == 1 and ear.stopped


def test_backup_voice_is_for_limits_and_no_network_only():
    from opendive.platforms.macos.voice import is_lost

    wrapped = RuntimeError("Gemini Live connection failed")
    wrapped.__cause__ = ConnectionRefusedError()
    assert is_lost(RuntimeError("1011 You exceeded your current quota")) and is_lost(wrapped)
    assert not is_lost(RuntimeError("API key not valid")) and not is_lost(None)


def test_use_the_faster_model():
    assert parse_command("use the faster model").kind == "faster" and parse_command("switch to the faster one").kind == "faster"
    assert parse_command("use the faster route to the airport") is None


@pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")
def test_the_app_says_why_it_asks():
    import plistlib
    from pathlib import Path

    info = plistlib.loads((Path(__file__).parents[1] / "packaging/macos/Info.plist").read_bytes())
    for f in ("later", "people", "voice"):
        src = (Path(later.__file__).parent / f"{f}.py").read_text()
        import re
        assert all(k in info for k in re.findall(r'may_ask\("(\w+)"\)', src))
    import Contacts, EventKit, Speech  # noqa: E401, F401
