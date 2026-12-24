"""Offline grounding benchmark: synthetic UIs + scripted fake model outputs.

Proves the grounding layer's contract:
  * a CORRECT raw click (inside its target) is never moved outside that target by snapping
  * a click_element(id) chosen by a model that reads the marks lands inside the target
  * near-misses on empty background get fixed (reported as a rate)
Run:  python -m tests.bench.harness        (prints a table; writes tests/bench/out/marks-*.png)
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from opendive.grounding import (detect_cv, detect_ocr, draw_marks, frame_snapper, mark_candidates, merge_elements,
                                snap_click)

from .synthui import make_ui


@dataclass
class Stats:
    correct_total: int = 0
    correct_broken: int = 0          # MUST stay 0
    broken_examples: list = field(default_factory=list)
    near_total: int = 0
    near_fixed: int = 0
    near_made_wrong: int = 0         # near-miss moved onto a DIFFERENT target (should stay ~0)
    wrong_examples: list = field(default_factory=list)
    marks_total: int = 0
    marks_hit: int = 0
    marks_fallback: int = 0
    far_total: int = 0
    far_moved: int = 0


def _target_at(targets, x, y):
    hits = [t for t in targets if t.contains(x, y)]
    return min(hits, key=lambda t: t.box[2] * t.box[3]) if hits else None


def run(seeds=range(12), themes=("light", "dark"), use_ocr=True, save_dir: Path | None = None, rng_seed=7) -> Stats:
    st = Stats()
    rnd = random.Random(rng_seed)
    for theme in themes:
        for seed in seeds:
            rgb, targets = make_ui(seed, theme)
            els = merge_elements([], detect_ocr(rgb) if use_ocr else [], detect_cv(rgb))
            open_bg, path_ok = frame_snapper(rgb)
            for t in targets:
                bx, by, bw, bh = t.box
                # correct clicks: random interior points incl. 1-2 px from the edges
                pts = [(bx + 1, by + 1), (bx + bw - 2, by + bh - 2), (bx + bw // 2, by + bh // 2)]
                pts += [(rnd.randint(bx, bx + bw - 1), rnd.randint(by, by + bh - 1)) for _ in range(6)]
                for (x, y) in pts:
                    own = _target_at(targets, x, y)
                    if own is None:
                        continue
                    st.correct_total += 1
                    r = snap_click(x, y, els, open_bg, path_ok)
                    if not own.contains(r.x, r.y):
                        st.correct_broken += 1
                        st.broken_examples.append((theme, seed, own.label, (x, y), (r.x, r.y), r.reason))
                # near misses: 2..12 px outside an edge
                for _ in range(4):
                    side = rnd.choice("lrtb")
                    d = rnd.randint(2, 12)
                    if side == "l":
                        x, y = bx - d, rnd.randint(by, by + bh - 1)
                    elif side == "r":
                        x, y = bx + bw - 1 + d, rnd.randint(by, by + bh - 1)
                    elif side == "t":
                        x, y = rnd.randint(bx, bx + bw - 1), by - d
                    else:
                        x, y = rnd.randint(bx, bx + bw - 1), by + bh - 1 + d
                    if _target_at(targets, x, y) is not None or not (0 <= x < rgb.shape[1] and 0 <= y < rgb.shape[0]):
                        continue                      # that point is a correct click on something else
                    st.near_total += 1
                    r = snap_click(x, y, els, open_bg, path_ok)
                    landed = _target_at(targets, r.x, r.y)
                    if landed is t:
                        st.near_fixed += 1
                    elif landed is not None:
                        st.near_made_wrong += 1
                        st.wrong_examples.append((theme, seed, t.label, landed.label, (x, y), (r.x, r.y), r.reason))
            # far misses in empty panel space should not jump anywhere
            for _ in range(10):
                x, y = rnd.randint(60, rgb.shape[1] - 60), rnd.randint(110, rgb.shape[0] - 120)
                if any(t.contains(x, y) or (t.box[0] - 40 <= x < t.box[0] + t.box[2] + 40 and
                                            t.box[1] - 40 <= y < t.box[1] + t.box[3] + 40) for t in targets):
                    continue
                st.far_total += 1
                r = snap_click(x, y, els, open_bg, path_ok)
                if (r.x, r.y) != (x, y):
                    st.far_moved += 1
            # set-of-marks: a model that reads the marks picks the mark that best overlaps the target;
            # if no mark fits it falls back to the raw centre (which snapping must keep correct)
            marks = mark_candidates(els, 80)
            for t in targets:
                st.marks_total += 1
                best, best_cov = None, 0.0
                for m in marks:
                    ix0, iy0 = max(m.x, t.box[0]), max(m.y, t.box[1])
                    ix1, iy1 = min(m.x + m.w, t.box[0] + t.box[2]), min(m.y + m.h, t.box[1] + t.box[3])
                    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
                    cov = inter / (m.w * m.h) if m.w * m.h else 0     # how much of the mark is on the target
                    if cov > best_cov:
                        best, best_cov = m, cov
                if best is not None and best_cov >= 0.9:
                    x, y = best.center
                else:
                    st.marks_fallback += 1
                    x, y = t.box[0] + t.box[2] // 2, t.box[1] + t.box[3] // 2
                    r = snap_click(x, y, els, open_bg, path_ok)
                    x, y = r.x, r.y
                if t.contains(x, y):
                    st.marks_hit += 1
            if save_dir is not None and seed == 0:
                save_dir.mkdir(parents=True, exist_ok=True)
                from PIL import Image

                Image.fromarray(draw_marks(rgb, marks, lambda a, b: (a, b))).save(save_dir / f"marks-{theme}.png")
    return st


if __name__ == "__main__":  # pragma: no cover
    s = run(save_dir=Path(__file__).resolve().parent / "out")
    print(f"correct clicks kept correct : {s.correct_total - s.correct_broken}/{s.correct_total}  (broken: {s.correct_broken})")
    print(f"near-misses fixed           : {s.near_fixed}/{s.near_total}  (moved onto another target: {s.near_made_wrong})")
    print(f"far misses left alone       : {s.far_total - s.far_moved}/{s.far_total}")
    print(f"click_element via marks hit : {s.marks_hit}/{s.marks_total}  (raw fallback {s.marks_fallback})")
    for ex in s.wrong_examples[:10]:
        print("NEAR->OTHER", ex)
    for ex in s.broken_examples[:10]:
        print("BROKEN", ex)
