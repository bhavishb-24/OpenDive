"""v0.2 engine: grounding marks + click_element, guide mode, in-app model switch, speed/latency details."""
import asyncio
import json

import numpy as np
import pytest

from opendive.capture import ScreenCapture, StaticBackend
from opendive.config import Config
from opendive.engine import ActionEngine, BACKEND_PROMPT, CLICK_ELEMENT_TOOL
from opendive.guide import GUIDE_TOOL_NAMES
from opendive.safety import ConfirmationGate

from conftest import FakeClient, stream_events


def msg(text):
    return {"type": "message", "content": [{"type": "output_text", "text": text}]}


def fcall(name, args, cid="fc"):
    return {"type": "function_call", "call_id": cid, "name": name, "arguments": json.dumps(args)}


def ccall(actions, cid="c1"):
    return {"type": "computer_call", "call_id": cid, "pending_safety_checks": [], "actions": actions}


class StubGrounder:
    """Deterministic grounder: fixed elements for every frame."""

    enabled = True

    def __init__(self, elements):
        from opendive.grounding import ElementSet
        self.ES = ElementSet
        self.elements = elements
        self.submitted = []

    def submit(self, frame):
        self.submitted.append(frame.id)

    def get(self, frame, timeout=0.4, need_full=False):
        return self.ES(frame.id, list(self.elements), "full")

    def cached(self, frame_id):
        return self.ES(frame_id, list(self.elements), "full")


def save_button():
    from opendive.grounding import UIElement
    return [UIElement(1500, 900, 120, 36, "push button", "Save", "atspi"),
            UIElement(1360, 900, 110, 36, "push button", "Cancel", "atspi")]


def engine(cfg, capture, dry_input, client, grounder=None):
    return ActionEngine(cfg, client, capture, dry_input, gate=ConfirmationGate(), grounder=grounder)


def test_terra_default_is_v01_path_no_marks(cfg, capture, dry_input):
    """Terra defaults to grounding 'off': no marks, no click_element tool, same image as v0.1."""
    s1 = stream_events("r1", [msg("Nothing to do.")])
    client = FakeClient([s1])
    g = StubGrounder(save_button())
    eng = engine(cfg, capture, dry_input, client, g)
    res = asyncio.run(eng.run_task("look"))
    assert res.status == "done"
    call = client.responses.calls[0]
    names = [t.get("name") for t in call["tools"]]
    assert "click_element" not in names and GUIDE_TOOL_NAMES <= set(names)
    assert call["instructions"].startswith(BACKEND_PROMPT)
    assert "Marks:" not in call["input"][0]["content"][0]["text"]
    assert g.submitted == []                      # grounding not even computed for terra


def test_luna_marks_and_click_element(cfg, capture, dry_input):
    cfg.action_model = "gpt-6-luna"
    els = save_button()
    s1 = stream_events("r1", [fcall("click_element", {"id": 2, "button": "left", "double": False})])
    s2 = stream_events("r2", [msg("Saved.")])
    client = FakeClient([s1, s2])
    eng = engine(cfg, capture, dry_input, client, StubGrounder(els))
    res = asyncio.run(eng.run_task("click save"))
    assert res.status == "done"
    first = client.responses.calls[0]
    assert first["model"] == "gpt-6-luna"
    assert CLICK_ELEMENT_TOOL in first["tools"]
    text = first["input"][0]["content"][0]["text"]
    assert "Marks:" in text and '"Save"' in text
    # marks are sorted in reading order: Cancel (x=1360) is [1], Save (x=1500) is [2]
    assert ("move", 1560, 918) in dry_input.b.events and ("button", 1, True) in dry_input.b.events
    second = client.responses.calls[1]
    out = [i for i in second["input"] if i.get("type") == "function_call_output"][0]
    assert out["output"].startswith("ok clicked [2]")
    # function-call-only step after a click: a fresh screenshot is attached to the user message
    user = [i for i in second["input"] if i.get("role") == "user"][0]
    assert any(c.get("type") == "input_image" for c in user["content"])
    # luna prices applied to the cost meter
    assert eng.costs.in_per_m == pytest.approx(0.10) and eng.costs.cached_in_per_m == pytest.approx(0.01)


def test_snap_moves_near_miss_but_keeps_correct_click(cfg, capture, dry_input):
    from opendive.grounding import UIElement
    cfg.action_model = "gpt-6-luna"
    cfg.grounding = "snap"
    # flat background frame so the near miss is on open background
    flat = np.full((1080, 1920, 3), 240, np.uint8)
    flat[900:936, 1500:1620] = (10, 132, 255)
    cap = ScreenCapture(backend=StaticBackend(flat), fps=20)
    cap.grab_now()
    els = [UIElement(1500, 900, 120, 36, "push button", "Save", "cv")]
    # fastest profile: 1920 -> 1280, scale 2/3.  (1000+? ) model (1004, 605) -> screen (1506, 907) inside: unchanged
    s1 = stream_events("r1", [ccall([{"type": "click", "button": "left", "x": 1004, "y": 605}])])
    s2 = stream_events("r2", [ccall([{"type": "click", "button": "left", "x": 995, "y": 605}], "c2")])  # 1492.5 -> 8px left
    s3 = stream_events("r3", [msg("ok")])
    eng = engine(cfg, cap, dry_input, FakeClient([s1, s2, s3]), StubGrounder(els))
    asyncio.run(eng.run_task("click save"))
    moves = [e for e in dry_input.b.events if e[0] == "move"]
    assert ("move", 1506, 908) in moves or ("move", 1506, 907) in moves     # correct click untouched
    assert ("move", 1560, 918) in moves                                     # near miss snapped to the centre


def test_guide_mode_points_and_never_clicks(cfg, capture, dry_input):
    s1 = stream_events("r1", [
        ccall([{"type": "click", "button": "left", "x": 100, "y": 100}, {"type": "type", "text": "x"}]),
        fcall("point_to", {"element": None, "x": 640, "y": 360, "label": "Here 👇", "pinned": False}, "fc1"),
        fcall("show_bubble", {"text": "Settings live here", "element": None, "x": 640, "y": 360,
                              "placement": "near", "pinned": True}, "fc2"),
        fcall("draw_shape", {"shape": "rectangle", "element": None, "x1": 600, "y1": 340, "x2": 680, "y2": 380,
                             "points": None, "pinned": False}, "fc3"),
    ])
    s2 = stream_events("r2", [msg("The settings button is highlighted.")])
    client = FakeClient([s1, s2])
    eng = engine(cfg, capture, dry_input, client)
    res = asyncio.run(eng.run_task("where is the settings button?"))
    assert res.status == "done"
    ev = dry_input.b.events
    assert not any(e[0] in ("button", "char") for e in ev)            # nothing clicked or typed
    kinds = sorted(a.kind for a in eng.annotations.snapshot())
    assert kinds == ["bubble", "pointer", "rect"]
    pinned = [a for a in eng.annotations.snapshot() if a.kind == "bubble"][0]
    assert pinned.pinned and pinned.duration == 0
    pt = [a for a in eng.annotations.snapshot() if a.kind == "pointer"][0]
    assert pt.points[0] == (960, 540) and pt.duration == cfg.guide_timeout_s
    first = client.responses.calls[0]
    assert "Mode: GUIDE" in first["input"][0]["content"][0]["text"]
    second = client.responses.calls[1]
    notes = [i for i in second["input"] if i.get("role") == "user"][0]["content"][0]["text"]
    assert "NOT executed" in notes
    outs = [i["output"] for i in second["input"] if i.get("type") == "function_call_output"]
    assert all(o.startswith("ok id=") for o in outs)


def test_act_intent_still_clicks(cfg, capture, dry_input):
    s1 = stream_events("r1", [ccall([{"type": "click", "button": "left", "x": 100, "y": 100}])])
    s2 = stream_events("r2", [msg("done")])
    eng = engine(cfg, capture, dry_input, FakeClient([s1, s2]))
    asyncio.run(eng.run_task("open the settings"))
    assert ("button", 1, True) in dry_input.b.events


def test_guide_errors_are_reported_not_raised(cfg, capture, dry_input):
    s1 = stream_events("r1", [fcall("point_to", {"element": 7, "x": None, "y": None, "label": None, "pinned": False})])
    s2 = stream_events("r2", [msg("ok")])
    client = FakeClient([s1, s2])
    eng = engine(cfg, capture, dry_input, client)
    asyncio.run(eng.run_task("where is it"))
    out = [i for i in client.responses.calls[1]["input"] if i.get("type") == "function_call_output"][0]["output"]
    assert out.startswith("error:") and "element 7" in out


def test_move_and_remove_annotation(cfg, capture, dry_input):
    s1 = stream_events("r1", [fcall("point_to", {"element": None, "x": 100, "y": 100, "label": None, "pinned": True})])
    client = FakeClient([s1])
    eng = engine(cfg, capture, dry_input, client)

    async def go():
        st_holder = {}
        orig = eng._run_step

        async def spy(next_input, prev_id, st, progress, ctx=None):
            st_holder["st"] = st
            return await orig(next_input, prev_id, st, progress, ctx)
        eng._run_step = spy
        client.responses.streams.append(stream_events("r2", [msg("ok")]))
        await eng.run_task("where is it")
        st = st_holder["st"]
        a = eng.annotations.snapshot()[0]
        assert eng._guide_call("move_annotation", {"id": a.id, "element": None, "x": 200, "y": 100}, st).startswith("ok")
        b = eng.annotations.get(a.id)
        assert abs(b.points[0][0] - 300) <= 1          # model 200 -> screen 300 (scale 2/3)
        assert eng._guide_call("remove_annotation", {"id": a.id}, st) == "ok"
        assert len(eng.annotations) == 0
    asyncio.run(go())


def test_model_switch_takes_effect_next_step(cfg, capture, dry_input):
    s1 = stream_events("r1", [ccall([{"type": "click", "button": "left", "x": 10, "y": 10}])])
    s2 = stream_events("r2", [msg("finished with luna")])
    client = FakeClient([s1, s2])
    eng = engine(cfg, capture, dry_input, client)
    orig = eng._do_computer_call

    async def switch_during(item, st):
        await orig(item, st)
        cfg.action_model = "gpt-6-luna"          # user picks Luna in the tray while the task runs
    eng._do_computer_call = switch_during
    res = asyncio.run(eng.run_task("do something"))
    assert res.status == "done"
    first, second = client.responses.calls
    assert first["model"] == "gpt-6.1-terra" and second["model"] == "gpt-6-luna"
    assert "previous_response_id" not in second                # fresh chain for the new model
    text = second["input"][0]["content"][0]["text"]
    assert "Continuing a task" in text and "gpt-6.1-terra" in text and "click at (10, 10)" in text
    assert second["input"][0]["content"][1]["type"] == "input_image"


def test_unchanged_screen_not_resent(cfg, capture, dry_input):
    """A step with only annotation calls and an unchanged frame reuses no new image tokens."""
    s1 = stream_events("r1", [fcall("draw_circle", {"x": 10, "y": 10, "radius": 5, "seconds": 2})])
    s2 = stream_events("r2", [msg("ok")])
    client = FakeClient([s1, s2])
    eng = engine(cfg, capture, dry_input, client)
    asyncio.run(eng.run_task("circle it"))
    user = [i for i in client.responses.calls[1]["input"] if i.get("role") == "user"][0]
    assert not any(c.get("type") == "input_image" for c in user["content"])
    assert "unchanged since the last screenshot" in user["content"][0]["text"]


def test_step_metrics_logged(cfg, capture, dry_input):
    s1 = stream_events("r1", [ccall([{"type": "click", "button": "left", "x": 10, "y": 10}])])
    s2 = stream_events("r2", [msg("ok")])
    eng = engine(cfg, capture, dry_input, FakeClient([s1, s2]))
    asyncio.run(eng.run_task("x"))
    assert len(eng.metrics) == 2
    m = eng.metrics[0]
    assert {"model_ms", "first_item_ms", "act_ms", "settle_ms", "ground_ms", "encode_ms"} <= set(m)
    assert m["model"] == "gpt-6.1-terra" and m["first_item_ms"] >= 0


def test_image_encoding_cached_per_frame(cfg, capture, dry_input):
    from opendive.engine import _TaskCtx
    eng = engine(cfg, capture, dry_input, FakeClient([]))
    f = capture.latest_or_grab()
    ctx = _TaskCtx("gpt-6.1-terra", "off", "act", [])
    a, _, _ = eng._model_image(f, ctx, {})
    b, _, _ = eng._model_image(f, ctx, {})
    assert a is b


def test_engine_uses_the_shared_annotation_layer_even_when_empty(cfg, capture, dry_input):
    """v0.1 bug: `annotations or AnnotationLayer()` replaced the (empty, hence falsy) shared layer, so nothing the
    model drew ever reached the overlay."""
    from opendive.annotations import AnnotationLayer
    layer = AnnotationLayer()
    s1 = stream_events("r1", [fcall("draw_circle", {"x": 10, "y": 10, "radius": 5, "seconds": 0})])
    s2 = stream_events("r2", [msg("ok")])
    eng = ActionEngine(cfg, FakeClient([s1, s2]), capture, dry_input, layer)
    assert eng.annotations is layer
    asyncio.run(eng.run_task("circle it"))
    assert len(layer) == 1
