"""Cost modes: the cheap model starts, the precise one takes over when something has to be clicked."""
import asyncio
import json

import pytest

from opendive.costs import CostMeter
from opendive.engine import ActionEngine
from opendive.tiers import LIGHT_MODEL, is_light, start_light

from conftest import FakeClient, stream_events

MAIN = "gpt-6.1-terra"


@pytest.fixture(autouse=True)
def openai(cfg):
    cfg.provider = "openai"          # macOS starts with Gemini


def say(text):
    return [{"type": "message", "content": [{"type": "output_text", "text": text}]}]


def call(cid, name="lookup", **args):
    return {"type": "function_call", "call_id": cid, "name": name, "arguments": json.dumps(args)}


CLICK = {"type": "computer_call", "call_id": "c1", "status": "completed", "pending_safety_checks": [],
         "actions": [{"type": "click", "button": "left", "x": 50, "y": 50}]}


class Box:
    """Stands in for a platform's tools."""

    def __init__(self):
        self.calls = []

    def tools(self):
        return [{"type": "function", "name": "lookup", "parameters": {"type": "object", "properties": {}}}]

    def owns(self, name):
        return name == "lookup"

    def prompt(self):
        return ""

    def words(self):
        return ("Todo",)

    async def call(self, name, args, ask, guide=False):
        self.calls.append(args)
        return "the answer is 42", False


def run(cfg, capture, inp, events, task, mode="balanced"):
    cfg.cost_mode, cfg.action_model = mode, MAIN
    client = FakeClient(events)
    eng = ActionEngine(cfg, client, capture, inp)
    eng.toolbox = Box()
    res = asyncio.run(eng.run_task(task))
    return eng, res, client.responses.calls


@pytest.mark.parametrize("task,light", [
    ("what is a good reply to this?", True), ("what does this error mean?", False), ("summarize this page", True), ("remind me in 10 minutes to call Mom", True),
    ("hey, can you translate the selected text to German", True), ("add milk to my todo", True),
    ("click the save button", False), ("open Spotify and play jazz", False), ("read the mail and click reply", False),
    ("send Anna an email", False), ("show me how to export this", False)])
def test_which_tasks_start_on_the_cheap_model(task, light):
    assert is_light(task, ("Todo",)) == light


def test_only_when_chosen_and_only_with_models_we_know(cfg):
    cfg.action_model = MAIN
    assert not start_light(cfg, "what is this?")                  # the default everywhere but on Windows
    cfg.cost_mode = "balanced"
    assert start_light(cfg, "what is this?") and not start_light(cfg, "send Anna an email")
    cfg.cost_mode = "saver"
    assert start_light(cfg, "send Anna an email")
    for model in (LIGHT_MODEL, "my-own-model"):
        cfg.action_model = model
        assert not start_light(cfg, "what is this?")
    cfg.action_model, cfg.provider = MAIN, "gemini"
    assert not start_light(cfg, "what is this?")


def test_a_question_stays_on_the_cheap_model(cfg, capture, dry_input):
    _, res, calls = run(cfg, capture, dry_input, [stream_events("r1", say("It is a clock."))], "what is this?")
    assert res.summary == "It is a clock." and [c["model"] for c in calls] == [LIGHT_MODEL]


def test_clicking_is_left_to_the_precise_model(cfg, capture, dry_input):
    eng, res, calls = run(cfg, capture, dry_input, [
        stream_events("r1", [call("f1")]), stream_events("r2", [CLICK]), stream_events("r3", say("Done."))], "what is in my todo?")
    assert [c["model"] for c in calls] == [LIGHT_MODEL, LIGHT_MODEL, MAIN]
    assert "previous_response_id" not in calls[2] or not calls[2]["previous_response_id"]
    text = json.dumps(calls[2]["input"])
    assert "the answer is 42" in text and "computer_call_output" not in text       # knows what was found; the click never ran
    assert len(eng.toolbox.calls) == 1 and res.status == "done"


def test_the_cheap_model_is_not_available(cfg, capture, dry_input):
    cfg.cost_mode, cfg.action_model = "balanced", MAIN
    client = FakeClient([stream_events("r1", say("It is a clock."))])
    real, seen = client.responses.create, []

    async def create(**kw):
        seen.append(kw["model"])
        if kw["model"] == LIGHT_MODEL:
            raise RuntimeError("model_not_found")
        return await real(**kw)
    client.responses.create = create
    eng = ActionEngine(cfg, client, capture, dry_input)
    res = asyncio.run(eng.run_task("what is this?"))
    assert res.summary == "It is a clock." and seen[-1] == MAIN and LIGHT_MODEL in seen


def test_saver_clicks_with_the_cheap_model_until_it_is_stuck(cfg, capture, dry_input):
    n = 16
    ev = [stream_events(f"r{i}", [call(f"f{i}")]) for i in range(n)] + [stream_events("end", say("Done."))]
    _, res, calls = run(cfg, capture, dry_input, ev, "send Anna an email", "saver")
    models = [c["model"] for c in calls]
    assert res.status == "done" and models[:14] == [LIGHT_MODEL] * 14 and set(models[14:]) == {MAIN}


def test_extra_costs_are_counted():
    m = CostMeter()
    before = m.usd
    m.add_extra(0.01)
    assert m.usd == pytest.approx(before + 0.01)
