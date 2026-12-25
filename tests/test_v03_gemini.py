"""v0.3 Gemini provider: Computer Use engine (normalized 0-999 coords, streaming, safety, rate limits, history)
and the Gemini Live session glue. The google-genai client is faked; request objects are real SDK types."""
import asyncio

import numpy as np
import pytest

genai_types = pytest.importorskip("google.genai.types")

from opendive.capture import ScreenCapture, StaticBackend
from opendive.config import Config
from opendive.gemini import (COMPUTER_TASK_TOOL, GeminiActionEngine, GeminiLiveSession, _trim_history, retry_delay_s)
from opendive.input import DryRunBackend, InputController
from opendive.safety import ConfirmationGate

T = genai_types


def fc_part(name, args, cid="c1"):
    return T.Part(function_call=T.FunctionCall(id=cid, name=name, args=args))


def chunk(parts, usage=None):
    return T.GenerateContentResponse(candidates=[T.Candidate(content=T.Content(role="model", parts=parts))],
                                     usage_metadata=usage)


class FakeErr(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class FakeModels:
    def __init__(self, turns, fail_first=0):
        self.turns = list(turns)
        self.calls = []
        self.fail = fail_first

    async def generate_content_stream(self, model, contents, config):
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        if self.fail:
            self.fail -= 1
            raise FakeErr(429, "RESOURCE_EXHAUSTED: Please retry in 0.01s.")
        parts = self.turns.pop(0)

        async def gen():
            for p in parts:
                await asyncio.sleep(0)
                yield chunk([p], T.GenerateContentResponseUsageMetadata(prompt_token_count=1000, candidates_token_count=20))
        return gen()

    async def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        return chunk([fc_part("click", {"x": 250, "y": 750})])

    async def get(self, model):
        return {"name": model}


class FakeClient:
    def __init__(self, models):
        class Aio:
            pass
        self.aio = Aio()
        self.aio.models = models


def make_engine(turns, fail_first=0, cfg=None, start=(10, 10)):
    cfg = cfg or Config(api_key="", provider="gemini", gemini_api_key="k", speed="fastest", use_atspi=False)
    cap = ScreenCapture(backend=StaticBackend(np.full((800, 1280, 3), 230, np.uint8)), fps=20)
    cap.grab_now()
    inp = InputController(DryRunBackend(start=start), glide_ms=0, type_delay_ms=0)
    models = FakeModels(turns, fail_first)
    eng = GeminiActionEngine(cfg, FakeClient(models), cap, inp, gate=ConfirmationGate())
    return eng, inp, models


def test_normalized_click_lands_on_the_right_pixel():
    eng, inp, models = make_engine([[fc_part("click", {"x": 500, "y": 500, "intent": "click the middle"})],
                                    [T.Part(text="Clicked the middle.")]])
    res = asyncio.run(eng.run_task("click the middle"))
    assert res.status == "done" and res.summary == "Clicked the middle."
    assert ("move", 640, 400) in inp.b.events and ("button", 1, True) in inp.b.events
    cfg = models.calls[0]["config"]
    assert cfg.tools[0].computer_use.environment == T.Environment.ENVIRONMENT_DESKTOP
    names = [d.name for d in cfg.tools[1].function_declarations]
    assert "point_to" in names and "show_bubble" in names
    # the screenshot goes back inside the function response (normalised grid, one image)
    second = models.calls[1]["contents"]
    fr = [p.function_response for p in second[-1].parts if p.function_response is not None][0]
    assert fr.id == "c1" and fr.name == "click" and fr.parts and fr.parts[0].inline_data.data


def test_desktop_actions_map_to_input():
    eng, inp, models = make_engine([[
        fc_part("type", {"text": "hi", "press_enter": True}, "a"),
        fc_part("hotkey", {"keys": ["control", "l"]}, "b"),
        fc_part("scroll", {"x": 500, "y": 500, "direction": "down", "magnitude_in_pixels": 500}, "c"),
        fc_part("drag_and_drop", {"start_x": 100, "start_y": 100, "end_x": 900, "end_y": 900}, "d"),
        fc_part("triple_click", {"x": 10, "y": 10}, "e")], [T.Part(text="ok")]])
    asyncio.run(eng.run_task("do things"))
    ev = inp.b.events
    assert ("char", "h") in ev and ("key", "Return", True) in ev
    assert ("key", "Control_L", True) in ev and ("key", "l", True) in ev
    assert [e for e in ev if e[0] == "button" and e[1] == 5]
    assert ("move", 128, 80) in ev and ("move", 1152, 720) in ev
    assert sum(1 for e in ev if e == ("button", 1, True)) >= 4        # drag + triple click


def test_safety_decision_is_acknowledged_without_a_prompt_when_configured():
    cfg = Config(api_key="", provider="gemini", gemini_api_key="k", speed="fastest", use_atspi=False,
                 api_safety_checks="acknowledge")
    eng, inp, models = make_engine([[fc_part("click", {"x": 1, "y": 1, "safety_decision": {
        "decision": "require_confirmation", "explanation": "checkout"}})], [T.Part(text="done")]], cfg=cfg)
    asyncio.run(eng.run_task("buy"))
    fr = [p.function_response for p in models.calls[1]["contents"][-1].parts if p.function_response][0]
    assert fr.response["safety_acknowledgement"] == "true"


def test_rate_limit_is_retried(monkeypatch):
    eng, inp, models = make_engine([[T.Part(text="hello")]], fail_first=2)
    msgs = []
    eng.ui.toast = msgs.append
    res = asyncio.run(eng.run_task("hi"))
    assert res.status == "done" and len(models.calls) == 3 and msgs and "rate limit" in msgs[0]
    assert retry_delay_s(FakeErr(400, "bad request"), 0) is None
    assert retry_delay_s(FakeErr(429, "retryDelay: '17s'"), 0) == 17.0


def test_guide_mode_blocks_clicks_and_points_with_normalized_coords():
    eng, inp, models = make_engine([[fc_part("click", {"x": 500, "y": 500}, "a"),
                                     fc_part("point_to", {"x": 500, "y": 500, "label": "here", "element": None,
                                                          "pinned": None}, "b")],
                                    [T.Part(text="It's there.")]])
    asyncio.run(eng.run_task("where is the save button?"))
    assert not [e for e in inp.b.events if e[0] == "button"]
    anns = eng.annotations.snapshot()
    assert anns and abs(anns[0].points[0][0] - 640) < 3 and abs(anns[0].points[0][1] - 400) < 3


def test_locate_returns_model_image_pixels():
    from opendive.capture import data_url, encode_image

    eng, inp, models = make_engine([])
    data, mime = encode_image(np.zeros((400, 640, 3), np.uint8), 0)
    assert asyncio.run(eng.locate(data_url(data, mime), "click ring 1")) == (160, 300)


def test_history_keeps_only_recent_screenshots():
    contents = []
    for i in range(6):
        fr = T.FunctionResponse(id=str(i), name="click", response={}, parts=[T.FunctionResponsePart(
            inline_data=T.FunctionResponseBlob(mime_type="image/png", data=b"x"))])
        contents.append(T.Content(role="user", parts=[T.Part(function_response=fr)]))
    _trim_history(contents, keep_images=3)
    kept = [c.parts[0].function_response.parts is not None for c in contents]
    assert kept == [False, False, False, True, True, True]


def test_gemini_command_aliases_do_not_switch_to_openai_models():
    from opendive.commands import parse_command

    assert parse_command("switch to luna", ["gemini-helium"], include_known=False) is None
    assert parse_command("switch to gemini helium", ["gemini-helium"], include_known=False).value == "gemini-helium"


# --------------------------------------------------------------------------- live glue

class LiveEngine:
    def __init__(self):
        self.gate = ConfirmationGate()
        self.busy = False
        self.calls = []

        class A:
            def clear(self):
                pass
        self.annotations = A()
        from opendive.costs import CostMeter
        self.costs = CostMeter(unpriced=True)

    async def run_task(self, task, context="", progress=None, **kw):
        from opendive.engine import TaskResult
        self.calls.append(task)
        return TaskResult("done", f"Did: {task}")

    def cancel(self):
        pass


class FakeLive:
    def __init__(self):
        self.tool_responses = []

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)


def test_live_tool_call_runs_task_and_answers_with_tool_response():
    async def go():
        eng = LiveEngine()
        s = GeminiLiveSession(Config(provider="gemini", gemini_api_key="k"), eng, capture=None, client=None)
        s.loop = asyncio.get_running_loop()
        s.session = FakeLive()
        msg = T.LiveServerMessage(server_content=T.LiveServerContent(
            input_transcription=T.Transcription(text="open the downloads folder")))
        s._on_msg(msg)
        tc = T.LiveServerMessage(tool_call=T.LiveServerToolCall(function_calls=[T.FunctionCall(
            id="t1", name="computer_task", args={"request": "open the downloads folder"})]))
        s._on_msg(tc)
        await asyncio.sleep(0.2)
        return eng, s
    eng, s = asyncio.run(go())
    assert eng.calls == ["open the downloads folder"]
    fr = s.session.tool_responses[-1]
    assert fr.id == "t1" and fr.name == "computer_task" and "Did: open the downloads folder" in fr.response["result"]
    cfg = s.live_config()
    assert cfg.tools[0].function_declarations[0].behavior == T.Behavior.NON_BLOCKING
    assert cfg.input_audio_transcription is not None and cfg.context_window_compression is not None
    assert COMPUTER_TASK_TOOL["name"] == "computer_task"


def test_live_resumption_handle_and_usage():
    eng = LiveEngine()
    s = GeminiLiveSession(Config(provider="gemini", gemini_api_key="k"), eng, capture=None, client=None)
    s._on_msg(T.LiveServerMessage(session_resumption_update=T.LiveServerSessionResumptionUpdate(
        new_handle="h1", resumable=True), usage_metadata=T.UsageMetadata(prompt_token_count=1200,
                                                                          response_token_count=300)))
    assert s._resume_handle == "h1" and s.live_config().session_resumption.handle == "h1"
    assert eng.costs.label() == "Session · 1.5k tokens"


def test_platform_tools_reach_the_toolbox():
    class Box:
        got = []

        def tools(self):
            return [{"type": "function", "name": "open_file", "description": "", "parameters": {
                "type": "object", "properties": {"path": {"type": "string"}, "x": {"type": "number"}}}}]

        def prompt(self):
            return "\nTOOLBOX"

        def owns(self, name):
            return name == "open_file"

        async def call(self, name, args, ask, guide=False):
            self.got.append((name, args, guide))
            return "ok", False
    eng, _, models = make_engine([[fc_part("open_file", {"path": "a", "x": 500})], [T.Part(text="Done.")]])
    eng.toolbox = Box()
    assert asyncio.run(eng.run_task("open a")).status == "done"
    assert Box.got == [("open_file", {"path": "a", "x": 500}, False)]        # x is not a screen position


def test_client_asks_for_the_api_version_that_has_live():
    from opendive.gemini import make_client

    assert make_client("k")._api_client._http_options.api_version == "v1beta"


def test_a_finished_reply_is_not_a_lost_connection():
    """receive() ends after every turn; that used to count as a disconnect and killed the session after five."""
    import asyncio

    from opendive.gemini import GeminiLiveSession

    async def go():
        s = GeminiLiveSession.__new__(GeminiLiveSession)
        s._closing, s.reconnects, seen = False, 0, []

        class Conn:
            turns = 0

            async def receive(self):
                self.turns += 1
                if self.turns > 8:
                    s._closing = True
                yield self.turns
        s.session = Conn()
        s._on_msg = seen.append

        async def lost():
            raise AssertionError("reconnected")
        s._reconnect = lost
        await asyncio.wait_for(s._recv_loop(), 5)
        assert seen == list(range(1, 10))
    asyncio.run(go())


def test_the_live_model_cannot_repeat_a_request_on_its_own():
    import asyncio

    from opendive.gemini import GeminiLiveSession
    from opendive.live import Transcript

    async def go():
        s = GeminiLiveSession.__new__(GeminiLiveSession)
        s.loop, s.transcript, s._last_request, s._pending_calls = asyncio.get_running_loop(), Transcript(), "", {}
        ran, answers = [], []
        s._start_task = lambda cid, req: ran.append((cid, req))
        s._tool_response = lambda cid, name, r: answers.append((cid, r["result"]))
        s.transcript.add("user", "Send the mail. ")
        s._delegated("1", "Send the mail.")
        s._delegated("2", "send the mail")                    # the model retries by itself
        await asyncio.sleep(1)
        assert ran == [("1", "Send the mail.")] and answers[0][0] == "2" and "Not done again" in answers[0][1]
        s._delegated("3", "Send the mail.")                   # the user says it again, the words arrive a bit later
        s.transcript.add("user", "Send the mail. ")
        await asyncio.sleep(1)
        assert [c for c, _ in ran] == ["1", "3"]
        s._delegated("4", "Open notes")                       # something new is never held back
        assert ran[-1] == ("4", "Open notes")
    asyncio.run(go())
