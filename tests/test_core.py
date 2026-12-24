import asyncio
import json
import math
import time

import numpy as np
import pytest

from opendive.annotations import AnnotationLayer, annotation_from_call, ANNOTATION_TOOLS
from opendive.atspi import Element, snap_point
from opendive.capture import crop_native, frame_to_model_image, frame_difference, Frame
from opendive.config import load_config, SPEED_PROFILES
from opendive.costs import CostMeter
from opendive.geometry import (Affine, Calibration, CoordinateMapper, Region, calibration_targets, fit_affine,
                               fit_affine_robust, iter_bezier, model_size_for)
from opendive.hotkeys import DoubleTap, parse_accel
from opendive.input import Cancelled, keysym_name, scroll_clicks
from opendive.safety import ConfirmationGate, Risk, is_stop_command, parse_confirmation


# ---------------------------------------------------------------- geometry

def test_model_size():
    assert model_size_for(2560, 1440, 1600) == (1600, 900, 0.625)
    assert model_size_for(1280, 800, 1600) == (1280, 800, 1.0)


def test_fit_affine_recovers_transform():
    true = Affine([[1.02, 0.01, 7.0], [-0.005, 0.99, -4.0]])
    src = [(x, y) for x in (50, 500, 1500) for y in (40, 600, 1000)]
    dst = [true.apply(*p) for p in src]
    fit = fit_affine(src, dst)
    for p in src:
        a, b = fit.apply(*p), true.apply(*p)
        assert math.dist(a, b) < 1e-6


def test_fit_affine_robust_drops_outlier():
    true = Affine([[1.0, 0, 5], [0, 1.0, -3]])
    src = [(x, y) for x in (100, 800, 1600) for y in (100, 500, 900)]
    dst = [true.apply(*p) for p in src]
    dst[4] = (dst[4][0] + 300, dst[4][1] - 200)      # model clicked the wrong ring
    aff, kept = fit_affine_robust(src, dst)
    assert 4 not in kept
    assert math.dist(aff.apply(100, 100), true.apply(100, 100)) < 0.5


def test_mapper_with_offset_scale_and_calibration(tmp_path):
    region = Region(1920, 0, 2560, 1440)                 # second monitor
    cal = Calibration(Affine([[1, 0, 3], [0, 1, -2]]), 2560, 1440)
    p = tmp_path / "cal.json"
    cal.save(p)
    cal2 = Calibration.load(p)
    m = CoordinateMapper(region, 0.625, cal2)
    sx, sy = m.model_to_screen(800, 450)                # centre of the model image
    assert (sx, sy) == (1920 + 1280 + 3, 720 - 2)
    # calibration for another resolution is ignored
    m2 = CoordinateMapper(Region(0, 0, 1920, 1080), 1.0, cal2)
    assert m2.calibration is None
    # clamped to the region
    assert m.model_to_screen(-50, 99999)[1] == 1439


def test_calibration_targets_inside():
    pts = calibration_targets(1920, 1080)
    assert len(pts) == 20
    assert all(0 < x < 1920 and 0 < y < 1080 for x, y in pts)


def test_bezier_glide_ends_on_target():
    pts = list(iter_bezier((0, 0), (500, 300), 30, seed=3))
    assert pts[-1] == pytest.approx((500, 300))
    assert len(pts) == 30


# ---------------------------------------------------------------- capture

def test_model_image_and_crop(capture):
    f = capture.latest_or_grab()
    img = frame_to_model_image(f, 1280, 0)
    assert (img.width, img.height) == (1280, 720)
    assert img.url.startswith("data:image/png;base64,")
    crop, x0, y0 = crop_native(f, 5, 1075, 224)
    assert crop.shape == (224, 224, 3) and x0 == 0 and y0 == 1080 - 224
    assert frame_difference(f, f) == 0.0


# ---------------------------------------------------------------- input

def test_keysyms_and_scroll():
    assert keysym_name("ENTER") == "Return"
    assert keysym_name("ctrl") == "Control_L"
    assert keysym_name("CMD") == "Super_L"
    assert keysym_name("A") == "a"
    assert keysym_name("f5") == "F5"
    assert scroll_clicks(0, 300) == [5, 5, 5]
    assert scroll_clicks(-120, -50) == [4, 6]


def test_click_drag_keypress(dry_input):
    inp = dry_input
    inp.click(200, 100, "right", keys=["SHIFT"])
    ev = inp.b.events
    assert ("move", 200, 100) in ev
    assert ev[-4:] == [("key", "Shift_L", True), ("button", 3, True), ("button", 3, False), ("key", "Shift_L", False)]
    inp.b.events.clear()
    inp.keypress(["CTRL", "SHIFT", "T"])
    assert inp.b.events == [("key", "Control_L", True), ("key", "Shift_L", True), ("key", "t", True),
                            ("key", "t", False), ("key", "Shift_L", False), ("key", "Control_L", False)]
    inp.b.events.clear()
    inp.drag([(10, 10), (50, 60), (90, 90)])
    kinds = [e[0] for e in inp.b.events]
    assert kinds.count("button") == 2 and inp.b.events[-1] == ("button", 1, False)
    inp.b.events.clear()
    inp.type_text("hi!")
    assert [e for e in inp.b.events if e[0] == "char"] == [("char", "h"), ("char", "i"), ("char", "!")]


def test_cancel_releases(dry_input):
    inp = dry_input
    inp.glide_ms = 300
    inp.cancel_event.set()
    with pytest.raises(Cancelled):
        inp.click(900, 900)
    inp.cancel_event.clear()


def test_glide_is_smooth():
    from opendive.input import DryRunBackend, InputController
    b = DryRunBackend(start=(0, 0))
    seen = []
    inp = InputController(b, glide_ms=60, on_cursor=lambda x, y: seen.append((x, y)))
    inp.glide_to(600, 400)
    assert len(seen) > 8 and seen[-1] == (600, 400)


# ---------------------------------------------------------------- safety

def test_confirmation_parsing():
    assert parse_confirmation("yes send it") is True
    assert parse_confirmation("No, wait") is False
    assert parse_confirmation("what's the weather") is None
    assert is_stop_command("stop")
    assert is_stop_command("okay cancel that")
    assert not is_stop_command("open the stop watch app and time my run for me please right now ok")


def test_gate_roundtrip():
    async def go():
        gate = ConfirmationGate()
        task = asyncio.ensure_future(gate.ask(Risk("send_message", "Send?"), timeout=2))
        await asyncio.sleep(0.01)
        assert gate.waiting
        assert gate.offer_text("yes please")
        return await task
    assert asyncio.run(go()) is True


# ---------------------------------------------------------------- annotations / misc

def test_annotations():
    to_screen = lambda x, y: (int(x * 2), int(y * 2))
    a = annotation_from_call("draw_circle", {"x": 10, "y": 20, "radius": 5, "seconds": 2}, to_screen)
    assert a.points == [(20, 40)] and a.radius == 10
    layer = AnnotationLayer()
    layer.add(a)
    layer.add(annotation_from_call("show_text", {"text": "Here", "x": 1, "y": 1, "seconds": 0}, to_screen))
    assert len(layer.snapshot()) == 2
    a.created -= 10
    assert len(layer.snapshot()) == 1
    assert annotation_from_call("clear_annotations", {}, to_screen) is None
    names = {t["name"] for t in ANNOTATION_TOOLS}
    assert {"show_text", "draw_circle", "draw_underline", "draw_arrow", "draw_freehand", "clear_annotations"} == names


def test_atspi_snapping_policy():
    els = [Element("push button", "OK", 100, 100, 40, 24), Element("text", "doc", 0, 0, 1000, 800)]
    assert snap_point(105, 103, els)[:2] == (120, 112)          # small target -> centre
    assert snap_point(500, 500, els)[:2] == (500, 500)          # large target -> keep
    assert snap_point(146, 110, [els[0]])[:2] == (120, 112)     # near miss -> snap


def test_hotkey_helpers():
    assert parse_accel("<Super><Shift>space") == (["Super", "Shift"], "space")
    t = DoubleTap(0.6)
    assert not t.press(1.0) and t.press(1.4) and not t.press(1.5)


def test_costs():
    c = CostMeter()
    c.set_live_seconds(60)
    c.set_live_seconds(30)            # snapshots never decrease the total
    c.add_usage({"input_tokens": 1_000_000, "input_tokens_details": {"cached_tokens": 500_000}, "output_tokens": 100_000})
    assert c.usd == pytest.approx(0.05 + 0.5 + 0.025 + 0.5)
    c.set_live_seconds(120, active=60, paused=60)     # 1 min active + 1 min standby
    assert c.usd == pytest.approx(0.05 + 0.02 + 1.025)
    c.video_seconds = 60
    assert c.usd == pytest.approx(0.05 + 0.02 + 0.02 + 1.025)
    assert c.label().startswith("Session cost · $")


def test_config_env_and_toml(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[openai]\napi_key = "sk-file"\n[opendive]\nspeed = "fastest"\nvideo_fps = 12\n')
    c = load_config(p, env={})
    assert c.api_key == "sk-file" and c.speed == "fastest" and c.video_fps == 12
    c2 = load_config(p, env={"OPENAI_API_KEY": "sk-env", "OPENDIVE_ACTION_MODEL": "gpt-6-luna", "OPENDIVE_USE_ATSPI": "false"})
    assert c2.api_key == "sk-env" and c2.action_model == "gpt-6-luna" and c2.use_atspi is False
    d = load_config(tmp_path / "missing.toml", env={})
    assert d.action_model == "gpt-6.1-terra" and d.speed == "default"
    # accuracy features on by default
    assert d.profile.zoom_refine and d.profile.verify_after_action and d.use_atspi
    assert set(SPEED_PROFILES) == {"fastest", "default"}


def test_overlay_layout_and_click_through_regions():
    from opendive.overlay import compute_layout
    L = compute_layout(0, 0, 1920, pill_text_w=80, cost_text_w=150)
    assert abs((L.pill.x + L.pill.w / 2) - 960) < 1 and abs((L.orb.x + L.orb.w / 2) - 960) < 1
    assert L.pill.y > L.orb.y and L.cost.y > L.pill.y
    assert L.stop.x > L.pill.x and L.stop.x + L.stop.w <= L.pill.x + L.pill.w
    hits = L.hit_rects()
    assert L.orb not in hits and all(r.w * r.h < 40000 for r in hits)   # everything else is click-through
    L2 = compute_layout(1920, 0, 2560, 80, None)                       # primary on the right monitor
    assert abs((L2.orb.x + L2.orb.w / 2) - (1920 + 1280)) < 1 and L2.cost is None
