"""v0.3 accuracy gate: the v0.3 engine click path vs the frozen v0.2 path, on synthetic UIs with mocked models.

Mocked models (deterministic RNG), in screen pixels:
  * terra : centre of the target + N(0, 3 px)          (precise model; grounding off = v0.1/v0.2 path)
  * luna  : centre + N(0, 7 px), 20% near misses 2-12 px outside an edge (cheap model; snapping/marks)
  * gemini: like luna but quantised to the 0-999 grid it answers in
v0.2 path: terra -> raw point; luna/gemini -> tests/bench/v02_ref.snap_click_v02.
v0.3 path: ActionEngine._precise_point / GeminiActionEngine (the real code), zoom-refine off.
Run:  python -m tests.bench.gate
"""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field

from opendive.capture import ScreenCapture, StaticBackend
from opendive.config import Config
from opendive.engine import ActionEngine, _StepState
from opendive.geometry import CoordinateMapper
from opendive.grounding import ElementSet, detect_cv, detect_ocr, frame_snapper, merge_elements
from opendive.input import DryRunBackend, InputController

from .synthui import make_ui
from .v02_ref import snap_click_v02


@dataclass
class GateResult:
    model: str
    total: int = 0
    hits_v02: int = 0
    hits_v03: int = 0
    broken_v03: int = 0            # a click the v0.2 path got right that v0.3 got wrong
    fixed_v03: int = 0             # v0.2 wrong, v0.3 right
    examples: list = field(default_factory=list)

    @property
    def rate_v02(self) -> float:
        return self.hits_v02 / max(1, self.total)

    @property
    def rate_v03(self) -> float:
        return self.hits_v03 / max(1, self.total)


class _Grounder:
    enabled = True

    def __init__(self, els):
        self.els = els

    def submit(self, f):
        pass

    def get(self, f, timeout=0.4, need_full=False):
        return ElementSet(f.id, list(self.els), "full")

    def cached(self, fid):
        return ElementSet(fid, list(self.els), "full")


def _predict(model: str, t, rnd: random.Random, W: int, H: int) -> tuple[int, int]:
    bx, by, bw, bh = t.box
    cx, cy = bx + bw / 2, by + bh / 2
    if model == "terra":
        return int(round(cx + rnd.gauss(0, 3))), int(round(cy + rnd.gauss(0, 3)))
    if rnd.random() < 0.2:
        side = rnd.choice("lrtb")
        d = rnd.randint(2, 12)
        x, y = {"l": (bx - d, cy), "r": (bx + bw - 1 + d, cy), "t": (cx, by - d), "b": (cx, by + bh - 1 + d)}[side]
    else:
        x, y = cx + rnd.gauss(0, 7), cy + rnd.gauss(0, 7)
    if model == "gemini":
        x = round(x / W * 1000) / 1000 * W
        y = round(y / H * 1000) / 1000 * H
    return int(round(min(max(x, 0), W - 1))), int(round(min(max(y, 0), H - 1)))


def run_gate(models=("terra", "luna", "gemini"), seeds=range(6), themes=("light", "dark"), use_ocr=True,
             rng_seed=11) -> dict[str, GateResult]:
    out = {m: GateResult(m) for m in models}
    for theme in themes:
        for seed in seeds:
            rgb, targets = make_ui(seed, theme)
            H, W = rgb.shape[:2]
            els = merge_elements([], detect_ocr(rgb) if use_ocr else [], detect_cv(rgb))
            open_bg, path_ok = frame_snapper(rgb)
            cap = ScreenCapture(backend=StaticBackend(rgb), fps=5)
            frame = cap.grab_now()
            for m in models:
                rnd = random.Random(f"{rng_seed}-{theme}-{seed}-{m}")
                res = out[m]
                cfg = Config(api_key="x", speed="fastest", use_atspi=False)      # fastest = no zoom-refine (mocked out)
                cfg.action_model = {"terra": "gpt-6.1-terra", "luna": "gpt-6-luna", "gemini": "gemini-helium"}[m]
                cfg.gemini_action_model = "gemini-helium"
                inp = InputController(DryRunBackend(), glide_ms=0, type_delay_ms=0)
                if m == "gemini":
                    from opendive.gemini import GeminiActionEngine

                    eng = GeminiActionEngine(cfg, None, cap, inp, grounder=_Grounder(els))
                else:
                    eng = ActionEngine(cfg, None, cap, inp, grounder=_Grounder(els))
                eng._ctx = eng._new_ctx("click it")
                st = _StepState(frame=frame, mapper=CoordinateMapper(frame.region, 1.0, None))
                for t in targets:
                    px, py = _predict(m, t, rnd, W, H)
                    if m == "terra":
                        v2 = (px, py)
                    else:
                        r2 = snap_click_v02(px, py, els, open_bg, path_ok)
                        v2 = (r2.x, r2.y)
                    v3 = asyncio.run(eng._precise_point(px, py, st))
                    ok2, ok3 = t.contains(*v2), t.contains(*v3)
                    res.total += 1
                    res.hits_v02 += ok2
                    res.hits_v03 += ok3
                    if ok2 and not ok3:
                        res.broken_v03 += 1
                        res.examples.append((theme, seed, t.label, (px, py), v2, v3))
                    if ok3 and not ok2:
                        res.fixed_v03 += 1
    return out


if __name__ == "__main__":  # pragma: no cover
    for m, r in run_gate().items():
        print(f"{m:7s} v0.2 {r.rate_v02:6.1%}  v0.3 {r.rate_v03:6.1%}  (fixed {r.fixed_v03}, broken {r.broken_v03}, "
              f"n={r.total})")
