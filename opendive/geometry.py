"""Coordinate spaces and the calibration math.

Three spaces:
  * screen  - X11 root-window pixels (the whole virtual screen, all monitors).
  * frame   - pixels of the captured region (1:1 with screen, offset by region.x/y).
  * model   - the frame downscaled to the width we send to the action model.

model -> frame : divide by the downscale factor, then apply the calibration affine
frame -> screen: add the capture-region origin
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np


@dataclass(frozen=True)
class Region:
    x: int
    y: int
    width: int
    height: int

    def contains(self, sx: float, sy: float) -> bool:
        return self.x <= sx < self.x + self.width and self.y <= sy < self.y + self.height

    def clamp(self, sx: float, sy: float) -> tuple[int, int]:
        cx = min(max(int(round(sx)), self.x), self.x + self.width - 1)
        cy = min(max(int(round(sy)), self.y), self.y + self.height - 1)
        return cx, cy


def model_size_for(frame_w: int, frame_h: int, max_width: int) -> tuple[int, int, float]:
    """Return (model_w, model_h, scale) where model = frame * scale (scale <= 1)."""
    if frame_w <= max_width:
        return frame_w, frame_h, 1.0
    scale = max_width / float(frame_w)
    return max_width, max(1, int(round(frame_h * scale))), scale


@dataclass
class Affine:
    """2x3 affine: [x', y'] = M @ [x, y, 1]."""

    m: list[list[float]] = field(default_factory=lambda: [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])

    @classmethod
    def identity(cls) -> "Affine":
        return cls()

    def apply(self, x: float, y: float) -> tuple[float, float]:
        a, b, c = self.m[0]
        d, e, f = self.m[1]
        return a * x + b * y + c, d * x + e * y + f

    def is_identity(self, tol: float = 1e-9) -> bool:
        ident = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        return all(abs(self.m[i][j] - ident[i][j]) < tol for i in range(2) for j in range(3))


def fit_affine(src: Sequence[tuple[float, float]], dst: Sequence[tuple[float, float]]) -> Affine:
    """Least-squares affine mapping src points onto dst points (needs >= 3 non-collinear)."""
    if len(src) != len(dst) or len(src) < 3:
        raise ValueError("need at least 3 point pairs")
    A = np.array([[x, y, 1.0] for x, y in src], dtype=np.float64)
    B = np.array(dst, dtype=np.float64)
    sol, *_ = np.linalg.lstsq(A, B, rcond=None)  # (3,2)
    m = sol.T.tolist()
    return Affine(m=[[float(v) for v in m[0]], [float(v) for v in m[1]]])


def fit_affine_robust(src, dst, iters: int = 3, k: float = 2.5) -> tuple[Affine, list[int]]:
    """Fit, drop outliers (> k * median residual), refit. Returns (affine, kept indices)."""
    idx = list(range(len(src)))
    aff = fit_affine(src, dst)
    for _ in range(iters):
        res = residuals(aff, [src[i] for i in idx], [dst[i] for i in idx])
        med = float(np.median(res)) if res else 0.0
        thr = max(k * med, 3.0)
        keep = [i for i, r in zip(idx, res) if r <= thr]
        if len(keep) == len(idx) or len(keep) < 3:
            break
        idx = keep
        aff = fit_affine([src[i] for i in idx], [dst[i] for i in idx])
    return aff, idx


def residuals(aff: Affine, src, dst) -> list[float]:
    out = []
    for (x, y), (tx, ty) in zip(src, dst):
        px, py = aff.apply(x, y)
        out.append(math.hypot(px - tx, py - ty))
    return out


@dataclass
class Calibration:
    """Correction from (unscaled) model predictions to true frame pixels."""

    affine: Affine = field(default_factory=Affine.identity)
    screen_w: int = 0
    screen_h: int = 0
    model: str = ""
    model_width: int = 0
    rms_px: float = 0.0
    max_px: float = 0.0
    points: int = 0
    created: float = 0.0

    def matches(self, screen_w: int, screen_h: int, model_width: int | None = None) -> bool:
        if (self.screen_w, self.screen_h) != (screen_w, screen_h):
            return False
        return model_width is None or self.model_width in (0, model_width)

    def to_json(self) -> dict:
        d = asdict(self)
        d["affine"] = self.affine.m
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Calibration":
        d = dict(d)
        d["affine"] = Affine(m=d.get("affine", Affine().m))
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.created = self.created or time.time()
        path.write_text(json.dumps(self.to_json(), indent=2))

    @classmethod
    def load(cls, path: Path) -> "Calibration | None":
        try:
            return cls.from_json(json.loads(path.read_text()))
        except (OSError, ValueError, KeyError, TypeError):
            return None


class CoordinateMapper:
    """Maps model-space points to screen points for one captured frame geometry."""

    def __init__(self, region: Region, scale: float, calibration: Calibration | None = None):
        self.region = region
        self.scale = scale
        self.calibration = calibration if (calibration and calibration.matches(region.width, region.height)) else None

    def model_to_frame(self, mx: float, my: float) -> tuple[float, float]:
        fx, fy = mx / self.scale, my / self.scale
        if self.calibration is not None:
            fx, fy = self.calibration.affine.apply(fx, fy)
        return fx, fy

    def frame_to_screen(self, fx: float, fy: float) -> tuple[int, int]:
        return self.region.clamp(self.region.x + fx, self.region.y + fy)

    def model_to_screen(self, mx: float, my: float) -> tuple[int, int]:
        return self.frame_to_screen(*self.model_to_frame(mx, my))

    def screen_to_model(self, sx: float, sy: float) -> tuple[float, float]:
        """Inverse mapping ignoring calibration (used for prompts, overlays, tests)."""
        return (sx - self.region.x) * self.scale, (sy - self.region.y) * self.scale


def calibration_targets(width: int, height: int, cols: int = 5, rows: int = 4, margin: float = 0.06) -> list[tuple[int, int]]:
    """Grid of target centers in frame pixels, inset from the edges."""
    pts = []
    for r in range(rows):
        for c in range(cols):
            fx = margin + (1 - 2 * margin) * (c / (cols - 1) if cols > 1 else 0.5)
            fy = margin + (1 - 2 * margin) * (r / (rows - 1) if rows > 1 else 0.5)
            pts.append((int(round(fx * width)), int(round(fy * height))))
    return pts


def iter_bezier(p0, p3, steps: int, curvature: float = 0.18, seed: int = 0) -> Iterable[tuple[float, float]]:
    """Points along a gentle cubic bezier from p0 to p3 with ease-in-out timing.

    Used for the human-ish agent-cursor glide. Deterministic for a given seed.
    """
    (x0, y0), (x3, y3) = p0, p3
    dx, dy = x3 - x0, y3 - y0
    dist = math.hypot(dx, dy)
    if dist < 1 or steps <= 1:
        yield (x3, y3)
        return
    # perpendicular offset for a slight arc; sign alternates with seed
    nx, ny = -dy / dist, dx / dist
    sign = 1 if (seed % 2 == 0) else -1
    off = min(dist * curvature, 120) * sign
    x1, y1 = x0 + dx * 0.3 + nx * off, y0 + dy * 0.3 + ny * off
    x2, y2 = x0 + dx * 0.75 + nx * off * 0.6, y0 + dy * 0.75 + ny * off * 0.6
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)  # smoothstep easing
        mt = 1 - t
        x = mt ** 3 * x0 + 3 * mt * mt * t * x1 + 3 * mt * t * t * x2 + t ** 3 * x3
        y = mt ** 3 * y0 + 3 * mt * mt * t * y1 + 3 * mt * t * t * y2 + t ** 3 * y3
        yield (x, y)
