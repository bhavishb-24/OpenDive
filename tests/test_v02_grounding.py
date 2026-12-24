"""Grounding layer: detectors, snapping contract, marks; plus the offline benchmark (tests/bench)."""
import os
import sys

import numpy as np
import pytest

from opendive.grounding import (ElementSet, Grounder, UIElement, cv2_module, draw_marks, frame_snapper,
                                is_ambiguous, is_open_background, legend, mark_candidates, merge_elements,
                                ocr_available, snap_click)

E = UIElement
sys.path.insert(0, os.path.dirname(__file__))      # tests/bench importable as `bench`


def test_snap_inside_and_small_centre():
    els = [E(100, 100, 30, 24, "button", "OK"), E(0, 0, 1000, 800, "panel")]
    r = snap_click(105, 103, els)
    assert (r.x, r.y, r.reason) == (115, 112, "center-small")
    big = [E(100, 100, 200, 40, "button", "Big")]
    r = snap_click(110, 105, big)
    assert (r.x, r.y, r.reason) == (110, 105, "inside")


def test_near_miss_needs_open_background_and_uniqueness():
    els = [E(100, 100, 30, 24, "button", "OK")]
    assert snap_click(140, 110, els, open_bg=lambda x, y: True).reason == "near-miss"
    assert snap_click(140, 110, els, open_bg=lambda x, y: False).reason == "not-background"
    two = els + [E(150, 100, 30, 24, "button", "Cancel")]
    assert snap_click(140, 110, two, open_bg=lambda x, y: True).reason == "ambiguous"
    assert snap_click(400, 400, els, open_bg=lambda x, y: True).reason == "none"


def test_open_background_rules():
    img = np.full((200, 300, 3), 240, np.uint8)
    img[80:112, 40:260] = (230, 230, 232)               # wide flat button (subtle fill)
    assert is_open_background(img, 150, 40)              # empty area above
    assert not is_open_background(img, 150, 96)          # inside the flat button: bounded top and bottom
    img[0:44, :] = (220, 220, 224)                       # toolbar strip at the top edge
    ob, path_ok = frame_snapper(img)
    assert not ob(150, 60)                               # squeezed between toolbar and button: not "empty"
    assert ob(150, 160)                                  # wide open area below
    assert path_ok(150, 160, 150, 120) and not path_ok(150, 160, 150, 100)   # crossing the button edge


def test_marks_drawn_on_model_image_only():
    img = np.full((100, 200, 3), 255, np.uint8)
    marks = mark_candidates([E(20, 20, 40, 20, "button", "Go", "atspi"), E(100, 50, 30, 30, "control", "", "cv")])
    assert [m.id for m in marks] == [1, 2]
    out = draw_marks(img, marks, lambda x, y: (x, y))
    assert out.shape == img.shape and (out != 255).any() and (img == 255).all()
    lg = legend(marks, lambda x, y: (x / 2, y / 2))
    assert '[1] button "Go" @(20,15)' in lg and "[2] icon/control" in lg


def test_mark_candidates_drop_groups_and_fragments():
    group = E(0, 0, 100, 30, "control", "", "cv")
    a, b = E(2, 2, 40, 26, "control", "", "cv"), E(50, 2, 40, 26, "control", "", "cv")
    glyph = E(10, 8, 10, 10, "control", "", "cv")
    marks = mark_candidates([group, a, b, glyph])
    boxes = {(m.x, m.y, m.w, m.h) for m in marks}
    assert (0, 0, 100, 30) not in boxes and (10, 8, 10, 10) not in boxes and len(boxes) == 2


def test_merge_prefers_accessible_names():
    at = [E(10, 10, 50, 20, "push button", "Save", "atspi")]
    oc = [E(12, 11, 46, 18, "text", "Save", "ocr")]
    cvb = [E(10, 10, 50, 21, "control", "", "cv"), E(300, 300, 20, 20, "control", "", "cv")]
    m = merge_elements(at, oc, cvb)
    assert len(m) == 2 and m[0].source == "atspi"


def test_ambiguity():
    tiny = E(10, 10, 16, 16, "button")
    assert is_ambiguous(tiny, [tiny, E(30, 10, 16, 16, "button")])
    assert not is_ambiguous(tiny, [tiny, E(200, 10, 16, 16, "button")])


@pytest.mark.skipif(cv2_module() is None, reason="opencv not installed")
def test_detect_cv_finds_buttons():
    from opendive.grounding import detect_cv
    from bench.synthui import make_ui
    rgb, targets = make_ui(3, "light")
    els = detect_cv(rgb)
    save = [t for t in targets if t.label == "Save"][0]
    assert any(e.contains(*(save.box[0] + save.box[2] // 2, save.box[1] + save.box[3] // 2)) for e in els)


@pytest.mark.skipif(not ocr_available(), reason="tesseract not installed")
def test_detect_ocr_phrases():
    from opendive.grounding import detect_ocr
    from bench.synthui import make_ui
    rgb, targets = make_ui(1, "light")
    names = " ".join(e.name for e in detect_ocr(rgb))
    assert "Cancel" in names and "Remember" in names


def test_grounder_background_and_partial_results():
    from opendive.capture import ScreenCapture, StaticBackend
    img = np.full((120, 200, 3), 250, np.uint8)
    cap = ScreenCapture(backend=StaticBackend(img), fps=5)
    f = cap.grab_now()
    calls = []

    def collect():
        calls.append(1)
        return [E(10, 10, 40, 20, "push button", "OK", "atspi"), E(150, 5, 40, 40, "push button", "Excluded", "atspi")]
    g = Grounder(use_ocr=False, use_cv=False, atspi_collect=collect, exclude=lambda: [(140, 0, 60, 60)])
    es = g.get(f, timeout=2.0, need_full=True)
    assert isinstance(es, ElementSet) and [e.name for e in es.elements] == ["OK"]
    assert g.get(f, timeout=0.1) is es and len(calls) == 1          # cached per frame
    assert g.cached(f.id) is es


@pytest.mark.skipif(cv2_module() is None, reason="opencv not installed")
def test_benchmark_snapping_never_breaks_a_correct_click():
    """tests/bench: synthetic UIs + scripted model clicks. The contract the grounding layer must keep."""
    from bench.harness import run
    st = run(seeds=range(6), use_ocr=ocr_available())
    assert st.correct_total > 1500
    assert st.correct_broken == 0, st.broken_examples[:5]
    assert st.marks_hit == st.marks_total                    # click_element on a read mark always lands
    assert st.near_fixed > 0
    assert st.near_made_wrong <= max(2, st.near_total // 200)  # a miss on nothing rarely becomes another target
