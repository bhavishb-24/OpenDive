"""v0.2 visual layer: skia painters, scene animation/layout, guide annotations, headless previews."""
import math

import numpy as np
import pytest

skin = pytest.importorskip("opendive.skin")
if not skin.available():
    pytest.skip("skia-python not installed", allow_module_level=True)

from opendive import bus  # noqa: E402
from opendive.annotations import Annotation  # noqa: E402
from opendive.scene import (ORB_R, OverlayScene, Tween, compute_layout, ease_out_cubic, state_key)  # noqa: E402


def _alpha(sprite):
    return sprite.data[..., 3]


def test_layout_matches_skydive_size():
    L = compute_layout(0, 0, 1920, pill_text_w=56, cost_text_w=None)
    orb_vis_top = L.orb.y + L.orb.h / 2 - ORB_R
    assert abs(orb_vis_top - 8) < 0.5                         # ~8 px from the top edge
    assert 2 * ORB_R == 44                                     # ~44 px orb
    assert 26 <= L.pill.h <= 28 and L.stop.w == 18             # pill 27 px, stop 18 px
    assert L.pill.y < L.orb.y + L.orb.h / 2 + ORB_R            # orb overlaps the pill a bit
    cluster_w = max(L.pill.w, 2 * ORB_R)
    cluster_h = (L.pill.y + L.pill.h) - orb_vis_top
    assert 90 <= cluster_w <= 140 and 60 <= cluster_h <= 85
    # ui_scale enlarges everything proportionally, centre preserved
    L2 = compute_layout(0, 0, 1920, 56 * 1.5, None, ui_scale=1.5)
    assert abs(L2.pill.h - 1.5 * L.pill.h) < 0.01 and abs(L2.pill.x + L2.pill.w / 2 - 960) < 0.01


def test_orb_sprite_premultiplied_and_soft():
    sp = skin.render_sprite(0, 0, 84, 84, 2.0, lambda cv: skin.paint_orb(cv, 42, 42, 22))
    a = _alpha(sp).astype(int)
    assert sp.data.shape == (168, 168, 4)
    rgb = sp.data[..., :3].astype(int)
    assert (rgb <= a[..., None] + 1).all()                     # premultiplied (cairo ARGB32 compatible)
    assert a[84, 84] == 255                                     # opaque body/glyph in the middle
    glow = a[84, 84 + int(2 * 27)]                              # just outside the lobes: soft glow, not empty
    assert 3 < glow < 200
    assert a[0, 0] == 0


def test_orb_states_differ_and_paused_is_grey():
    out = {}
    for status in (bus.LISTENING, bus.THINKING, bus.WORKING, bus.PAUSED):
        sc = OverlayScene(show_cost=False, scale=1.0)
        sc.status = status
        sc.frame(100.0)
        sc.frame(100.5)
        st = sc._orb_style(101.0)
        sp = skin.render_sprite(0, 0, 84, 84, 1.0, lambda cv: skin.paint_orb(cv, 42, 42, 22, st=st))
        out[status] = sp.data.astype(int)
    p = out[bus.PAUSED]
    b, g, r = p[42, 30, 0], p[42, 30, 1], p[42, 30, 2]
    assert abs(r - b) < 25                                      # desaturated
    e = out[bus.LISTENING]
    assert e[42, 30, 2] - e[42, 30, 0] > 60                     # ember is red-dominant
    assert np.abs(out[bus.THINKING] - out[bus.LISTENING]).mean() > 0.5


def test_breathing_amplitude_and_period():
    sc = OverlayScene(show_cost=False)
    sc.status = bus.LISTENING
    sc.frame(0.0)
    vals = [sc._orb_style(t / 20).breathe for t in range(1, 60)]
    assert 0.995 <= min(vals) and max(vals) <= 1.045           # 1.00 .. 1.04
    assert max(vals) - min(vals) > 0.03                        # noticeable
    # period ~2.5 s
    assert abs(sc._orb_style(10.0).breathe - sc._orb_style(12.5).breathe) < 0.01


def test_audio_level_wobbles_lobes():
    sc = OverlayScene(show_cost=False)
    sc.status = bus.LISTENING
    sc.frame(0.0)
    quiet = sc._orb_style(0.1).wobble
    sc.set_level(0.3)
    for i in range(20):
        loud = sc._orb_style(0.1 + i * 0.03).wobble
    assert loud > quiet * 3
    a = skin.orb_outline(0, 0, 22, 0.3, 0, quiet)
    b = skin.orb_outline(0, 0, 22, 0.3, 0, loud)
    shift = max(math.dist(p, q) for p, q in zip(a, b))
    assert 0.5 < shift < 5                                      # "a few px", never wild


def test_appear_fade_scale_in():
    sc = OverlayScene(show_cost=False)
    sc.status = bus.LISTENING
    sc.frame(0.0)
    sc.appear(10.0)
    s0 = sc._orb_style(10.0)
    s1 = sc._orb_style(10.1)
    s2 = sc._orb_style(10.3)
    assert s0.opacity < 0.05 and s0.breathe < 0.7
    assert 0.3 < s1.opacity < 1.0
    assert s2.opacity == pytest.approx(1.0) and 0.99 < s2.breathe < 1.05


def test_pill_text_crossfade_and_width_animation():
    sc = OverlayScene(show_cost=False)
    sc.status = bus.LISTENING
    sc.frame(0.0)
    w0 = sc.layout.pill.w
    sc.set_status(bus.WORKING, 1.0)
    sc.frame(1.1)
    texts = {t[0]: t[1].value(1.1) for t in sc._texts}
    assert 0 < texts[bus.LISTENING] < 1 and 0 < texts[bus.WORKING] < 1   # both visible mid-transition
    mid = sc.layout.pill.w
    sc.frame(1.5)
    end = sc.layout.pill.w
    assert w0 < mid < end or end < mid < w0
    assert sc.transitions_active(1.1) and not sc.transitions_active(3.0)
    assert sc.desired_fps(1.1) == 60 and sc.desired_fps(3.0) == 30


def test_paused_idles_at_zero_fps():
    sc = OverlayScene(show_cost=False)
    sc.status = bus.PAUSED
    sc.frame(0.0)
    assert sc.desired_fps(5.0) == 0


def test_static_sprites_are_cached():
    sc = OverlayScene(show_cost=True)
    sc.status = bus.LISTENING
    a = {i.key: i.sprite for i in sc.frame(0.0)}
    b = {i.key: i.sprite for i in sc.frame(5.0)}
    assert a["pill"] is b["pill"] and a["cost"] is b["cost"]   # unchanged -> reused, not repainted
    assert a["orb"] is not b["orb"]                             # the orb animates


def test_bubbles_stream_then_fade():
    sc = OverlayScene(show_cost=False)
    sc.status = bus.LISTENING
    sc.frame(0.0)
    sc.add_bubble("On it", 1.0, "reply", final=False)
    sc.add_bubble("On it — opening Settings", 1.2, "reply", final=False)
    assert len(sc.bubbles) == 1 and sc.bubbles[0].text == "on it, opening settings"
    sc.add_bubble("On it — opening Settings", 1.4, "reply", final=True)
    keys = [i.key for i in sc.frame(2.0)]
    assert any(k.startswith("bubble") for k in keys)
    keys = [i.key for i in sc.frame(60.0)]
    assert not any(k.startswith("bubble") for k in keys)


def test_emoji_text_renders():
    w = skin.measure("Saved ✅", 18, "bold")
    assert w > skin.measure("Saved", 18, "bold") + 8
    sp = skin.render_sprite(0, 0, 300, 60, 1.0, lambda cv: skin.paint_bubble(cv, 0, 0, "Saved ✅"))
    assert (_alpha(sp) > 0).sum() > 1000


def test_guide_annotations_paint_all_kinds():
    from opendive import guide
    screen = (0, 0, 1280, 720)
    kinds = [Annotation("pointer", [(600, 400)], text="Here", bounds=(560, 385, 80, 30)),
             Annotation("bubble", [(600, 400)], text="Tip 😄", bounds=(560, 385, 80, 30)),
             Annotation("bubble", [], text="Centered", placement="center"),
             Annotation("circle", [(300, 300)], radius=30), Annotation("rect", [(0, 0)], bounds=(100, 100, 80, 30)),
             Annotation("underline", [(100, 200), (300, 200)]), Annotation("strike", [(100, 220), (300, 220)]),
             Annotation("arrow", [(500, 500), (600, 400)]), Annotation("check", [(700, 300)], radius=20),
             Annotation("hand", [(800, 500)], text="note"), Annotation("ink", [(10, 10), (50, 40), (90, 10)]),
             Annotation("text", [(400, 400)], text="v0.1 show_text")]
    for a in kinds:
        a.created -= 1.0
        sp = guide.annotation_sprite(a, "#FF6B4A", a.created + 1.0, 1.0, screen)
        assert (_alpha(sp) > 0).sum() > 50, a.kind
        x, y, w, h = guide.annotation_bounds(a, screen)
        assert w > 0 and h > 0


def test_draw_on_progress_grows():
    from opendive import guide
    a = Annotation("circle", [(100, 100)], radius=40, created=0.0, draw_ms=400)
    early = guide.annotation_sprite(a, "#FF6B4A", 0.08, 1.0, (0, 0, 400, 400))
    late = guide.annotation_sprite(a, "#FF6B4A", 0.6, 1.0, (0, 0, 400, 400))
    assert (_alpha(early) > 40).sum() < (_alpha(late) > 40).sum() * 0.6


def test_bubble_stays_on_screen():
    from opendive import guide
    a = Annotation("bubble", [(1270, 715)], text="A long bubble near the corner of the screen", bounds=(1250, 700, 25, 15))
    x, y, w, h = guide.bubble_rect(a, (0, 0, 1280, 720))
    assert x >= 8 and y >= 8 and x + w <= 1272 and y + h <= 712


def test_pointer_is_animated_and_static_cache_rules():
    from opendive import guide
    p = Annotation("pointer", [(10, 10)], created=0.0)
    c = Annotation("circle", [(10, 10)], radius=5, created=0.0, duration=6)
    assert not guide.is_static(p, 5.0)
    assert guide.is_static(c, 2.0) and not guide.is_static(c, 0.1) and not guide.is_static(c, 6.1)


def test_previews_render(tmp_path):
    from opendive.preview import render_previews
    paths = render_previews(tmp_path)
    assert len(paths) >= 12 and all(p.exists() and p.stat().st_size > 2000 for p in paths)


def test_tween_and_state_keys():
    t = Tween(0.0, 0.2)
    t.set(1.0, 0.0)
    assert t.value(0.1) == pytest.approx(ease_out_cubic(0.5)) and t.value(1.0) == 1.0
    assert state_key(bus.WORKING) == "working" and state_key(bus.CONFIRM) == "thinking"
    assert state_key(bus.PAUSED) == "paused" and state_key(bus.LISTENING) == "listening"
