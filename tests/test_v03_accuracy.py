"""v0.3 accuracy: benchmark gate vs the v0.2 path (Terra, Luna, Gemini), early-start click confirmation,
engine fixes found in the audit."""
import asyncio

import numpy as np
import pytest

from opendive.capture import ScreenCapture, StaticBackend
from opendive.config import Config
from opendive.engine import ActionEngine
from opendive.input import DryRunBackend, InputController
from opendive.safety import ConfirmationGate

from conftest import FakeClient, stream_events
from test_v02_engine import ccall, msg


def test_accuracy_gate_v03_not_worse_than_v02(capsys):
    from tests.bench.gate import run_gate

    res = run_gate(seeds=range(4))
    for m, r in res.items():
        print(f"\n[gate] {m}: v0.2 {r.rate_v02:.1%} -> v0.3 {r.rate_v03:.1%} (fixed {r.fixed_v03}, broken {r.broken_v03})")
        assert r.broken_v03 == 0, r.examples[:5]              # never turns a correct click into a wrong one
        assert r.hits_v03 >= r.hits_v02
    assert res["terra"].hits_v03 == res["terra"].hits_v02     # Terra's proven path is untouched


def test_terra_path_ignores_grounding_and_snap_ratio(cfg, capture, dry_input):
    """Terra: grounding stays off in v0.3, so _precise_point is exactly the v0.1/v0.2 raw mapping."""
    from opendive.engine import _StepState
    from opendive.geometry import CoordinateMapper

    class Boom:
        enabled = True

        def get(self, *a, **k):
            raise AssertionError("grounder must not be used for terra")

        submit = cached = get
    eng = ActionEngine(cfg, None, capture, dry_input, grounder=Boom())
    eng._ctx = eng._new_ctx("click save")
    f = capture.latest_or_grab()
    st = _StepState(frame=f, mapper=CoordinateMapper(f.region, 1.0, None))
    assert asyncio.run(eng._precise_point(500, 400, st)) == (500, 400)


def _flat(color=200):
    return np.full((600, 800, 3), color, np.uint8)


class Changing:
    """Frames: the first grab is what the model saw; later grabs show a different screen near the target."""

    def __init__(self, change: bool):
        self.n = 0
        self.change = change

    def __call__(self):
        self.n += 1
        img = _flat()
        if self.change and self.n > 2:        # call 1: StaticBackend probes the size; call 2: the frame the model sees
            img[250:350, 350:450] = 30            # e.g. a page finished loading under the target
        return img


@pytest.mark.parametrize("changed", [True, False])
def test_early_task_never_clicks_on_a_changed_target(changed):
    src = Changing(changed)
    cap = ScreenCapture(backend=StaticBackend(src), fps=20)
    cap.grab_now()
    inp = InputController(DryRunBackend(), glide_ms=0, type_delay_ms=0)
    cfg = Config(api_key="t", speed="fastest", use_atspi=False)
    s1 = stream_events("r1", [ccall([{"type": "click", "x": 400, "y": 300, "button": "left"}])])
    s2 = stream_events("r2", [msg("Done.")])
    client = FakeClient([s1, s2])
    eng = ActionEngine(cfg, client, cap, inp, gate=ConfirmationGate())
    res = asyncio.run(eng.run_task("click the button", confirm_clicks=True))
    clicks = [e for e in inp.b.events if e[0] == "button" and e[2]]
    note = client.responses.calls[1]["input"][-1]["content"][0]["text"]
    if changed:
        assert clicks == [] and "NOT clicked" in note
    else:
        assert len(clicks) == 1 and "NOT clicked" not in note
    assert res.status == "done"


def test_normal_tasks_do_not_pay_for_confirmation():
    src = Changing(True)
    cap = ScreenCapture(backend=StaticBackend(src), fps=20)
    cap.grab_now()
    inp = InputController(DryRunBackend(), glide_ms=0, type_delay_ms=0)
    cfg = Config(api_key="t", speed="fastest", use_atspi=False)
    client = FakeClient([stream_events("r1", [ccall([{"type": "click", "x": 400, "y": 300, "button": "left"}])]),
                         stream_events("r2", [msg("Done.")])])
    asyncio.run(ActionEngine(cfg, client, cap, inp, gate=ConfirmationGate()).run_task("click it"))
    assert [e for e in inp.b.events if e[0] == "button" and e[2]]          # v0.2 behaviour kept


def test_scroll_without_coordinates_scrolls_at_the_pointer(cfg, capture):
    """Audit bug: v0.2 moved to (0, 0) (top-left panel) when a scroll action had no x/y."""
    inp = InputController(DryRunBackend(start=(700, 500)), glide_ms=0, type_delay_ms=0)
    client = FakeClient([stream_events("r1", [ccall([{"type": "scroll", "scroll_x": 0, "scroll_y": 300}])]),
                         stream_events("r2", [msg("Scrolled.")])])
    asyncio.run(ActionEngine(cfg, client, capture, inp, gate=ConfirmationGate()).run_task("scroll"))
    moves = [e for e in inp.b.events if e[0] == "move"]
    assert all(m[1:] == (700, 500) for m in moves)
    assert [e for e in inp.b.events if e[0] == "button" and e[1] == 5]


def test_stream_stops_when_executor_dies(cfg, capture, dry_input):
    """Audit: a cancelled/failed executor no longer lets the stream run to the end before stopping."""
    from opendive.input import Cancelled

    items = [ccall([{"type": "keypress", "keys": ["enter"]}], cid=f"c{i}") for i in range(30)]
    client = FakeClient([stream_events("r1", items)])
    eng = ActionEngine(cfg, client, capture, dry_input, gate=ConfirmationGate())
    calls = {"n": 0}

    async def boom(item, st):
        calls["n"] += 1
        raise Cancelled()
    eng._do_computer_call = boom
    res = asyncio.run(eng.run_task("x"))
    assert res.status == "cancelled" and calls["n"] == 1


def test_luna_snapping_measured_improvement():
    """The v0.3 rival-ratio rule fixes more near misses than v0.2 without new wrong targets (tests/bench)."""
    from tests.bench import harness
    import opendive.grounding as g
    from tests.bench.v02_ref import snap_click_v02

    orig = harness.snap_click
    try:
        harness.snap_click = lambda *a: snap_click_v02(*a)
        old = harness.run(seeds=range(4))
        harness.snap_click = lambda px, py, els, ob=None, po=None: g.snap_click(px, py, els, ob, po, rival_ratio=3.0)
        new = harness.run(seeds=range(4))
    finally:
        harness.snap_click = orig
    assert new.correct_broken == 0 and old.correct_broken == 0
    assert new.near_fixed >= old.near_fixed and new.near_made_wrong <= old.near_made_wrong
    print(f"\n[gate] near-miss fixes {old.near_fixed}/{old.near_total} -> {new.near_fixed}/{new.near_total}")
