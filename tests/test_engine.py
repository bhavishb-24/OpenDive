import asyncio
import json

import pytest

from opendive.engine import ActionEngine, BACKEND_PROMPT
from opendive.safety import ConfirmationGate

from conftest import FakeClient, stream_events


def make_engine(cfg, capture, dry_input, client, gate=None):
    return ActionEngine(cfg, client, capture, dry_input, gate=gate or ConfirmationGate())


def test_computer_loop_executes_streamed_actions(cfg, capture, dry_input):
    # frame 1920x1080 -> fastest profile sends 1280x720 (scale 2/3)
    s1 = stream_events("resp_1", [
        {"type": "message", "phase": "commentary", "content": [{"type": "output_text", "text": "Opening the menu."}]},
        {"type": "computer_call", "call_id": "call_1", "status": "completed", "pending_safety_checks": [],
         "actions": [{"type": "click", "button": "left", "x": 640, "y": 360},
                     {"type": "type", "text": "hello"},
                     {"type": "keypress", "keys": ["ENTER"]}]},
        {"type": "function_call", "call_id": "fc_1", "name": "draw_circle",
         "arguments": json.dumps({"x": 100, "y": 100, "radius": 20, "seconds": 3})},
    ])
    s2 = stream_events("resp_2", [
        {"type": "message", "content": [{"type": "output_text", "text": "Done, I typed hello."}]}])
    client = FakeClient([s1, s2])
    eng = make_engine(cfg, capture, dry_input, client)
    said = []
    res = asyncio.run(eng.run_task("type hello", "", lambda t, speak: said.append((t, speak))))
    assert res.status == "done" and "hello" in res.summary
    ev = dry_input.b.events
    assert ("move", 960, 540) in ev                         # 640/0.6667 = 960
    assert ("button", 1, True) in ev
    assert [e[1] for e in ev if e[0] == "char"] == list("hello")
    assert ("key", "Return", True) in ev
    assert len(eng.annotations) == 1
    assert ("Opening the menu.", False) in said
    first, second = client.responses.calls
    assert first["model"] == "gpt-6.1-terra" and first["tools"][0] == {"type": "computer"}
    assert first["instructions"].startswith(BACKEND_PROMPT)
    assert first["reasoning"] == {"effort": "none"}
    img = first["input"][0]["content"][1]
    assert img["type"] == "input_image" and img["detail"] == "original"
    assert second["previous_response_id"] == "resp_1"
    outs = {i.get("type"): i for i in second["input"] if "type" in i}
    co = outs["computer_call_output"]
    assert co["call_id"] == "call_1" and co["output"]["type"] == "computer_screenshot"
    assert co["output"]["detail"] == "original" and co["output"]["image_url"].startswith("data:image/")
    assert outs["function_call_output"]["call_id"] == "fc_1"
    assert eng.costs.input_tokens == 2000


def test_no_confirmation_step(cfg, capture, dry_input):
    """Owner's choice: sends/pays/deletes are never paused; no confirmation tool is offered."""
    s1 = stream_events("r1", [{"type": "computer_call", "call_id": "c1", "pending_safety_checks": [],
                               "actions": [{"type": "type", "text": "rm -rf build/"}, {"type": "keypress", "keys": ["ENTER"]}]}])
    s2 = stream_events("r2", [{"type": "message", "content": [{"type": "output_text", "text": "Deleted."}]}])
    client = FakeClient([s1, s2])
    eng = make_engine(cfg, capture, dry_input, client)
    res = asyncio.run(eng.run_task("delete the build folder"))
    assert res.status == "done"
    names = {t.get("name") for t in client.responses.calls[0]["tools"]}
    assert "request_confirmation" not in names
    assert "confirm" not in client.responses.calls[0]["instructions"].lower().split("## finishing")[0].replace("confirmed", "")
    assert ("key", "Return", True) in dry_input.b.events


def test_safety_checks_denied_stops(cfg, capture, dry_input):
    s1 = stream_events("r1", [{"type": "computer_call", "call_id": "c1", "actions": [{"type": "click", "button": "left", "x": 1, "y": 1}],
                               "pending_safety_checks": [{"id": "sc_1", "code": "malicious_instructions", "message": "Suspicious"}]}])
    client = FakeClient([s1])
    gate = ConfirmationGate()
    eng = make_engine(cfg, capture, dry_input, client, gate)

    async def go():
        t = asyncio.ensure_future(eng.run_task("x"))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if gate.waiting:
                break
        gate.answer(False)
        return await t

    res = asyncio.run(go())
    assert res.status == "denied"
    assert not any(e[0] == "button" for e in dry_input.b.events)


def test_zoom_refine_moves_click(cfg, capture, dry_input):
    cfg.speed = "default"     # zoom refine on, verify on
    s1 = stream_events("r1", [{"type": "computer_call", "call_id": "c1", "pending_safety_checks": [],
                               "actions": [{"type": "click", "button": "left", "x": 800, "y": 450}]}])
    s2 = stream_events("r2", [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}])

    def refine(kw):
        txt = kw["input"][0]["content"][0]["text"]       # "Crop is WxH. Crosshair at (cx, cy)."
        cx, cy = [int(v) for v in txt.split("(")[1].rstrip(").").split(",")]
        assert kw["text"]["format"]["type"] == "json_schema"
        return {"output_text": json.dumps({"x": cx + 30, "y": cy - 15, "found": True}), "usage": {}}

    client = FakeClient([s1, s2], plain=[refine])
    eng = make_engine(cfg, capture, dry_input, client)
    res = asyncio.run(eng.run_task("click it"))
    assert res.status == "done"
    # default profile: 1920 -> 1600 (scale 0.8333): model (800,450) -> frame (960,540); refine +10/-5 frame px (zoom 3)
    assert ("move", 970, 535) in dry_input.b.events


def test_cancel(cfg, capture, dry_input):
    async def slow_stream():
        yield {"type": "response.created", "response": {"id": "r"}}
        await asyncio.sleep(5)

    class C:
        class responses:
            @staticmethod
            async def create(stream=False, **kw):
                return slow_stream()

    eng = make_engine(cfg, capture, dry_input, C())

    async def go():
        t = asyncio.ensure_future(eng.run_task("long"))
        await asyncio.sleep(0.05)
        eng.cancel()
        return await t

    res = asyncio.run(go())
    assert res.status == "cancelled"


def test_locate_for_calibration(cfg, capture, dry_input):
    resp = {"output": [{"type": "computer_call", "call_id": "c", "actions": [{"type": "click", "button": "left", "x": 12, "y": 34}]}]}
    eng = make_engine(cfg, capture, dry_input, FakeClient(plain=[resp]))
    assert asyncio.run(eng.locate("data:image/png;base64,AA", "click 1")) == (12, 34)
