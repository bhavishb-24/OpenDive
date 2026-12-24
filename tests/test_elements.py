"""Element engine: step loop, tools, and moving on when a model is slow or out of quota."""
import asyncio
import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from opendive import bus
from opendive.config import Config, has_key, load_config
from opendive.costs import CostMeter
from opendive.grounding import ElementSet, UIElement
from opendive.elements import ElementEngine, retry_after_s, split_keys

ONE, TWO, THREE = Config().gemini_elements_models


class RateLimited(Exception):
    status_code = 429

    def __init__(self, after):
        super().__init__("Rate limit reached")
        self.response = NS(headers={"retry-after": str(after)})


def reply(*calls, text=None):
    tc = [NS(id=f"c{i}", function=NS(name=n, arguments=a if isinstance(a, str) else json.dumps(a)))
          for i, (n, a) in enumerate(calls)]
    return NS(choices=[NS(message=NS(content=text, tool_calls=tc or None))],
              usage=NS(prompt_tokens=1000, completion_tokens=100, prompt_tokens_details=None))


class FakeModels:
    def __init__(self, *script):
        self.script, self.calls = list(script), []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        r = self.script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeGrounder:
    enabled = True

    def __init__(self, els):
        self.els = els

    def get(self, frame, timeout=0, need_full=False):
        return ElementSet(frame.id, self.els, "full")

    def cached(self, frame_id):
        return None

    def submit(self, frame):
        pass


ELS = [UIElement(100, 100, 80, 24, "button", "Save", "atspi"), UIElement(300, 200, 200, 24, "text field", "Name", "atspi")]


@pytest.fixture
def gcfg():
    c = Config(provider="gemini", gemini_api_key="test", speed="fastest", use_atspi=False)
    return c


def engine(cfg, capture, dry_input, *script, els=ELS):
    ui = bus.RecordingUi()
    client = FakeModels(*script)
    e = ElementEngine(cfg, client, capture, dry_input, ui=ui, costs=CostMeter.from_config(cfg, "gemini"),
                         grounder=FakeGrounder(els))
    return e, client, ui


def user_text(call):
    return call["messages"][1]["content"][0]["text"]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


def test_click_then_finish(gcfg, capture, dry_input):
    e, client, ui = engine(gcfg, capture, dry_input, reply(("click", {"element": 1})), reply(("finish", {"message": "Saved."})))
    res = run(e.run_task("save it"))
    assert (res.status, res.summary) == ("done", "Saved.")
    ev = dry_input.b.events
    down = ev.index(("button", 1, True))
    assert [x for x in ev[:down] if x[0] == "move"][-1] == ("move", 140, 112)
    assert '[1] button "Save"' in user_text(client.calls[0])
    assert 'clicked button "Save"' in user_text(client.calls[1])
    assert len(client.calls[1]["messages"]) == 2                          # self-contained: no growing history
    assert client.calls[0]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg")
    assert ("set_status", bus.LISTENING) == [c for c in ui.calls if c[0] == "set_status"][-1]



def test_rate_limit_moves_to_the_next_model_and_stays_there(gcfg, capture, dry_input):
    e, client, _ = engine(gcfg, capture, dry_input, RateLimited(600), reply(("press_keys", {"keys": "ctrl+s"})),
                          reply(("finish", {"message": "ok"})))
    assert run(e.run_task("save")).status == "done"
    assert [c["model"] for c in client.calls] == [ONE, TWO, TWO]


def test_all_models_out_of_quota_says_when_it_resets(gcfg, capture, dry_input):
    e, _, _ = engine(gcfg, capture, dry_input, *[RateLimited(7200)] * 3)
    res = run(e.run_task("save"))
    assert res.status == "failed" and "2.0 hours" in res.summary




def test_other_api_errors_are_not_swallowed(gcfg, capture, dry_input):
    err = Exception("bad key")
    err.status_code = 401
    e, client, _ = engine(gcfg, capture, dry_input, err)
    res = run(e.run_task("save"))
    assert res.status == "failed" and "bad key" in res.summary and len(client.calls) == 1


def test_stale_numbers_after_a_click_are_not_clicked(gcfg, capture, dry_input):
    e, client, _ = engine(gcfg, capture, dry_input, reply(("click", {"element": 1}), ("click", {"element": 2})),
                          reply(("finish", {"message": "ok"})))
    run(e.run_task("x"))
    assert dry_input.b.events.count(("button", 1, True)) == 1
    assert "not run, the screen changed" in user_text(client.calls[1])


def test_a_repeated_click_that_did_nothing_is_not_sent_twice(gcfg, capture, dry_input):
    again = ("click", {"element": 1})
    e, client, _ = engine(gcfg, capture, dry_input, *[reply(again)] * 4)
    res = run(e.run_task("send it"))
    assert dry_input.b.events.count(("button", 1, True)) == 1
    assert "already did that" in user_text(client.calls[2])
    assert res.status == "failed" and "nothing seemed to happen" in res.summary


def reacting(dry_input):
    """A screen that changes with every click."""
    from opendive.capture import ScreenCapture, StaticBackend

    def shot():
        n = dry_input.b.events.count(("button", 1, True))
        return np.full((400, 600, 3), 20 + 40 * n, np.uint8)
    c = ScreenCapture(backend=StaticBackend(shot), fps=20)
    c.grab_now()
    return c


def test_asking_again_for_a_click_that_worked_means_done(gcfg, dry_input):
    click = ("click", {"element": 1})
    e, client, _ = engine(gcfg, reacting(dry_input), dry_input, reply(click), reply(click))
    res = run(e.run_task("send it"))
    assert dry_input.b.events.count(("button", 1, True)) == 1
    assert (res.status, res.summary) == ("done", 'I clicked button "Save".')


def test_a_tiny_change_is_not_success(gcfg, dry_input):
    """Seen live: a dead click plus a flickering page was reported as done."""
    from opendive.capture import ScreenCapture, StaticBackend

    def shot():
        a = np.full((400, 600, 3), 60, np.uint8)
        a[:20, :40] += 30 * (dry_input.b.events.count(("button", 1, True)) > 0)
        return a
    c = ScreenCapture(backend=StaticBackend(shot), fps=20)
    click = ("click", {"element": 1})
    e, client, _ = engine(gcfg, c, dry_input, reply(click), reply(click), reply(("finish", {"message": "It did not open."})))
    assert run(e.run_task("open it")).summary == "It did not open."
    assert "already did that" in user_text(client.calls[2])


def test_a_task_that_needs_the_same_click_twice_can_say_so(gcfg, dry_input):
    e, _, _ = engine(gcfg, reacting(dry_input), dry_input, reply(("click", {"element": 1})),
                     reply(("click", {"element": 1, "again": True})), reply(("finish", {"message": "Page 3."})))
    assert run(e.run_task("go two pages on")).summary == "Page 3."
    assert dry_input.b.events.count(("button", 1, True)) == 2


def test_the_same_action_is_allowed_again_after_something_else(gcfg, capture, dry_input):
    click, key = ("click", {"element": 1}), ("press_keys", {"keys": "down"})
    e, _, _ = engine(gcfg, capture, dry_input, reply(click), reply(key), reply(key), reply(click), reply(("finish", {"message": "ok"})))
    assert run(e.run_task("x")).status == "done"
    assert dry_input.b.events.count(("button", 1, True)) == 2
    assert dry_input.b.events.count(("key", "Down", True)) == 2


def test_an_empty_answer_is_not_reported_as_done(gcfg, capture, dry_input):
    e, _, _ = engine(gcfg, capture, dry_input, reply(text=""))
    assert run(e.run_task("x")).status == "failed"


def test_type_into_field_and_enter(gcfg, capture, dry_input):
    e, _, _ = engine(gcfg, capture, dry_input,
                     reply(("type_text", {"element": 2, "text": "hi", "replace": True, "press_enter": True})),
                     reply(("finish", {"message": "ok"})))
    run(e.run_task("x"))
    ev = [x for x in dry_input.b.events if x[0] != "move"]
    assert ev[0] == ("button", 1, True)
    assert ("key", "Control_L", True) in ev and ("char", "h") in ev and ev[-1] == ("key", "Return", False)


@pytest.mark.parametrize("call", [("click", {"element": 99}), ("click", {}), ("click", "{broken"), ("nope", {}),
                                  ("open", {"target": "file:///etc/passwd"}), ("scroll", {"direction": "sideways"}),
                                  ("click", "[1]")])
def test_bad_tool_calls_are_reported_not_executed(gcfg, capture, dry_input, call):
    e, client, _ = engine(gcfg, capture, dry_input, reply(call), reply(("finish", {"message": "ok"})))
    assert run(e.run_task("x")).status == "done"
    assert not [x for x in dry_input.b.events if x[0] in ("button", "key", "char")]
    assert "STEPS DONE:\n1. " in user_text(client.calls[1])


def test_guide_mode_can_only_point(gcfg, capture, dry_input):
    e, client, _ = engine(gcfg, capture, dry_input, reply(("click", {"element": 1})),
                          reply(("point_to", {"element": 1, "label": "Here"})), reply(("finish", {"message": "There."})))
    run(e.run_task("where is the save button?"))
    assert {t["function"]["name"] for t in client.calls[0]["tools"]} == {"point_to", "scroll", "finish"}
    assert not [x for x in dry_input.b.events if x[0] == "button"]
    (a,) = e.annotations.snapshot()
    assert a.kind == "pointer" and a.bounds == (100, 100, 80, 24)



def test_retry_after_and_keys():
    assert retry_after_s(RateLimited(3)) == 3
    e = Exception("Please try again in 14m24s.")
    e.status_code = 429
    assert retry_after_s(e) == 864
    e2 = Exception("try again in 850ms")
    e2.status_code = 429
    assert retry_after_s(e2) is not None and retry_after_s(e2) < 10
    assert retry_after_s(ValueError("x")) is None
    e3 = Exception("429 [{'details': [{'retryDelay': '31s'}]}]")
    e3.status_code = 429
    assert retry_after_s(e3) == 31
    assert retry_after_s(asyncio.TimeoutError()) == 45
    assert split_keys("cmd+shift+t") == ["cmd", "shift", "t"]
    assert split_keys("cmd++") == ["cmd", "+"] and split_keys("+") == ["+"] and split_keys(" ") == []


def test_a_slow_model_is_replaced_after_the_time_limit(gcfg, capture, dry_input, monkeypatch):
    monkeypatch.setattr("opendive.elements.CALL_TIMEOUT_S", 0.05)
    e, client, _ = engine(gcfg, capture, dry_input, reply(("finish", {"message": "ok"})))
    create = client.chat.completions.create

    async def slow_first(**kw):
        if kw["model"] == ONE:
            client.calls.append(kw)
            await asyncio.sleep(5)
        return await create(**kw)
    client.chat.completions.create = slow_first
    assert run(e.run_task("x")).status == "done"
    assert [c["model"] for c in client.calls] == [ONE, TWO]


def test_pointing_twice_at_the_same_thing_ends_the_guide(gcfg, capture, dry_input):
    p = ("point_to", {"element": 1, "label": "Save is here"})
    e, client, _ = engine(gcfg, capture, dry_input, reply(p), reply(p))
    res = run(e.run_task("where is the save button?"))
    assert (res.status, res.summary) == ("done", "Save is here") and len(e.annotations.snapshot()) == 1


def test_the_task_limit_and_bad_config_value(gcfg, tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[opendive]\nprovider = "gemini"\ngemini_actions = "magic"\n[gemini]\napi_key = "k"\n')
    c = load_config(p, env={})
    assert has_key(c) and c.gemini_actions == Config.gemini_actions and "magic" in c.load_warnings[0]


def test_clicking_around_without_any_effect_stops_early(gcfg, capture, dry_input):
    """Seen live: with the wrong app in front it clicked 17 different things there."""
    calls = [reply(("click", {"x": 100 * i, "y": 500})) for i in range(1, 10)]
    e, client, _ = engine(gcfg, capture, dry_input, *calls, els=[])
    res = run(e.run_task("open the history"))
    assert res.status == "failed" and "nothing on the screen changed" in res.summary
    assert len(client.calls) == 5


def test_small_changes_count_as_progress(gcfg, dry_input):
    """Seen live: seven clicks on a calculator were given up after five, because one digit is a tiny part of a screen."""
    from PIL import Image, ImageDraw, ImageFont

    from opendive.capture import ScreenCapture, StaticBackend, changed_pixels
    from opendive.skin import FONT_DIR

    font = ImageFont.truetype(str(FONT_DIR / "Inter-Medium.ttf"), 26)

    def shot():
        im = Image.new("RGB", (1470, 956), (40, 40, 40))
        n = dry_input.b.events.count(("button", 1, True))
        ImageDraw.Draw(im).text((900, 300), "1" * n, fill="white", font=font)
        return np.asarray(im)
    c = ScreenCapture(backend=StaticBackend(shot), fps=20)
    a = c.grab_now()
    calls = [reply(("click", {"x": 100 * i, "y": 500})) for i in range(1, 9)] + [reply(("finish", {"message": "576"}))]
    e, _, _ = engine(gcfg, c, dry_input, *calls, els=[])
    assert run(e.run_task("work it out")).summary == "576"
    caret = np.array(a.bgra)
    caret[300:322, 900:902, :3] = 255                      # a blinking text cursor is not progress
    b = c.grab_now()
    b.bgra = caret
    assert changed_pixels(a, b) <= 50


def test_live_plan_follows_the_task(gcfg, capture, dry_input):
    def plan(*st):
        return ("update_plan", {"steps": [{"label": n, "status": s} for n, s in zip(("Open it", "Fill it in", "Save"), st)]})
    e, client, ui = engine(gcfg, capture, dry_input,
                           reply(plan("active", "pending", "pending"), ("click", {"element": 1})),
                           reply(plan("done", "active", "pending"), ("press_keys", {"keys": "down"})),
                           reply(("finish", {"message": "Saved."})))
    assert run(e.run_task("do three things")).status == "done"
    first, second, last = [c[1] for c in ui.calls if c[0] == "set_plan"]
    assert [x.status for x in first.steps] == ["active", "pending", "pending"]
    assert second is last and [x.status for x in last.steps] == ["done", "done", "done"] and last.outcome == "done"
    assert dry_input.b.events.count(("button", 1, True)) == 1                  # the plan did not swallow the action
    assert "update_plan" not in user_text(client.calls[1])
    gcfg.live_plan = False
    assert "update_plan" not in {t["function"]["name"] for t in e._new_ctx("x").tools}


def test_the_daily_cap_stops_a_task_before_it_costs_anything(gcfg, capture, dry_input):
    e, client, _ = engine(gcfg, capture, dry_input)
    e.spend_guard = NS(blocked=lambda: True, refusal=lambda: "Daily cap reached")
    res = run(e.run_task("x"))
    assert (res.status, res.summary) == ("refused", "Daily cap reached") and client.calls == []
