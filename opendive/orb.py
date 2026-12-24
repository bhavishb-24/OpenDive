"""Procedural orb: frosted-glass scalloped cloud (7 soft lobes), glowing gradient core, light rim,
dark rounded cursor glyph. Pure numpy so it renders identically in the overlay, the app icon and
tests. The overlay pre-renders one seamless animation loop per state and just blits frames.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

LOBES = 7
LOOP_SECONDS = 3.0


def hex_rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float32) / 255.0


def _smin(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
    return b * (1 - h) + a * h - k * h * (1 - h)


def _smooth(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


@lru_cache(maxsize=8)
def _grid(size: int):
    c = (size - 1) / 2.0
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float32)
    return (xs - c) / c, (ys - c) / c  # [-1, 1]


def _sd_segment(px, py, ax, ay, bx, by):
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    h = np.clip((pax * bax + pay * bay) / (bax * bax + bay * bay), 0, 1)
    return np.hypot(pax - bax * h, pay - bay * h)


def _sd_triangle(px, py, a, b, c):
    """Signed distance to triangle abc (negative inside)."""
    d = np.minimum(np.minimum(_sd_segment(px, py, *a, *b), _sd_segment(px, py, *b, *c)), _sd_segment(px, py, *c, *a))

    def side(p0, p1):
        return (p1[0] - p0[0]) * (py - p0[1]) - (p1[1] - p0[1]) * (px - p0[0])

    s1, s2, s3 = side(a, b), side(b, c), side(c, a)
    inside = ((s1 >= 0) & (s2 >= 0) & (s3 >= 0)) | ((s1 <= 0) & (s2 <= 0) & (s3 <= 0))
    return np.where(inside, -d, d)


def glyph_sdf(px, py, R: float):
    """Rounded cursor glyph: a soft triangle with its tip at the top-left (as in the reference)."""
    a = (-0.215 * R, -0.245 * R)   # tip (top-left)
    b = (0.265 * R, -0.045 * R)    # right corner
    c = (0.012 * R, 0.285 * R)     # bottom corner
    return _sd_triangle(px, py, a, b, c) - 0.07 * R


def render_orb(size: int, t: float = 0.0, state: str = "listening", accent: str = "#FF6B4A",
               level: float = 0.0, glow: bool = True, glyph: bool = True) -> np.ndarray:
    """Return straight-alpha RGBA float32 image (size x size x 4) in [0, 1]."""
    x, y = _grid(size)
    acc = hex_rgb(accent)
    R = 0.60 if glow else 0.92                       # leave room for the halo
    w = 2 * math.pi / LOOP_SECONDS                    # loop-safe angular speed
    breathe = {"listening": 0.022, "thinking": 0.030, "working": 0.045, "paused": 0.0}.get(state, 0.02)
    scale = 1.0 + breathe * math.sin(w * t) + 0.05 * min(1.0, level * 4)
    Rs = R * scale
    rot = (w * t / LOBES) * (2 if state == "thinking" else 1) if state != "paused" else 0.0

    # --- scalloped cloud SDF: smooth union of a core disc and 7 lobes
    d = np.hypot(x, y) - 0.60 * Rs
    for i in range(LOBES):
        ang = rot + i * 2 * math.pi / LOBES - math.pi / 2
        wob = 0.025 * math.sin(w * t * (1 + (i % 3)) + i * 1.7) if state != "paused" else 0.0
        dist = (0.56 + wob) * Rs
        cx, cy = dist * math.cos(ang), dist * math.sin(ang)
        d = _smin(d, np.hypot(x - cx, y - cy) - 0.40 * Rs, 0.10 * Rs)

    aa = 1.5 / (size / 2.0)
    inside = 1.0 - _smooth(-aa, aa, d)
    depth = np.clip(-d / Rs, 0.0, 1.0)               # 0 at the edge, ~1 at the centre
    r = np.hypot(x, y) / Rs

    # --- colours: frosted pale rim band -> saturated glowing core (radial, so lobes stay smooth)
    frost = np.array([1.0, 0.94, 0.92], dtype=np.float32)
    core = np.clip(acc * np.array([1.0, 0.72, 0.62], dtype=np.float32), 0, 1)       # deeper ember
    mid = np.clip(acc * 0.75 + 0.25 * np.array([1.0, 0.80, 0.74], dtype=np.float32), 0, 1)
    ang = np.arctan2(y, x)
    shimmer = 0.0 if state == "paused" else 0.05 * np.sin(3 * ang + w * t * 2) * np.sin(4 * r - w * t)
    rr = np.clip(r / 1.05 + shimmer, 0, 1.2)
    col = core[None, None, :] * (1 - _smooth(0.0, 0.75, rr))[..., None] + mid[None, None, :] * _smooth(0.0, 0.75, rr)[..., None]
    band = 1.0 - _smooth(0.0, 0.24, depth)            # frosted edge band follows the scalloped outline
    col = col * (1 - 0.70 * band[..., None]) + frost * 0.70 * band[..., None]
    pulse = (0.5 + 0.5 * math.sin(w * t * 3)) if state == "working" else 0.0
    col = np.clip(col + pulse * 0.12 * (1 - _smooth(0.0, 0.8, rr))[..., None], 0, 1)
    # soft specular highlight (top-left)
    hl = np.exp(-(((x + 0.30 * Rs) / (0.34 * Rs)) ** 2 + ((y + 0.46 * Rs) / (0.16 * Rs)) ** 2))
    col = col + (1 - col) * (0.45 * hl)[..., None]
    # light rim + faint accent outline for definition on white backgrounds
    rim = np.exp(-((d + 0.016 * Rs) / (0.011 * Rs)) ** 2)
    col = col + (1 - col) * (0.80 * rim)[..., None]
    outline = np.exp(-((d - 0.003 * Rs) / (0.007 * Rs)) ** 2)
    col = col * (1 - 0.25 * outline[..., None]) + acc * 0.25 * outline[..., None]

    alpha = inside * (0.90 + 0.10 * _smooth(0.0, 0.3, depth))

    # --- outer glow halo
    if glow:
        intensity = {"listening": 0.50, "thinking": 0.60, "working": 0.75 + 0.25 * pulse, "paused": 0.22}.get(state, 0.5)
        halo = intensity * np.exp(-np.clip(d, 0, None) / (0.11 * Rs)) * (1 - inside)
        halo_col = np.clip(acc * 1.0 + 0.05, 0, 1)
        out_a = alpha + halo * (1 - alpha)
        col = (col * alpha[..., None] + halo_col * (halo * (1 - alpha))[..., None]) / np.maximum(out_a[..., None], 1e-6)
        alpha = out_a

    # --- glyph
    if glyph:
        g = glyph_sdf(x, y, Rs)
        gm = 1.0 - _smooth(-aa, aa, g)
        charcoal = np.array([0.17, 0.17, 0.19], dtype=np.float32)
        col = col * (1 - gm[..., None]) + charcoal * gm[..., None]
        alpha = np.maximum(alpha, gm)

    if state == "paused":
        grey = col.mean(axis=2, keepdims=True)
        col = col * 0.45 + grey * 0.55
    return np.dstack([np.clip(col, 0, 1), np.clip(alpha, 0, 1)]).astype(np.float32)


def to_rgba8(img: np.ndarray) -> np.ndarray:
    return (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)


def to_cairo_argb32(img: np.ndarray) -> np.ndarray:
    """Straight RGBA float -> premultiplied BGRA uint8 (cairo FORMAT_ARGB32 on little-endian)."""
    a = img[..., 3:4]
    pm = img[..., :3] * a
    bgra = np.dstack([pm[..., 2], pm[..., 1], pm[..., 0], a[..., 0]])
    return np.ascontiguousarray((np.clip(bgra, 0, 1) * 255 + 0.5).astype(np.uint8))


def render_loop(size: int, state: str, accent: str, fps: int = 30) -> list[np.ndarray]:
    """One seamless LOOP_SECONDS animation as cairo-ready BGRA frames."""
    n = int(LOOP_SECONDS * fps)
    return [to_cairo_argb32(render_orb(size, i / fps, state, accent)) for i in range(n)]


def app_icon_rgba(size: int = 512, accent: str = "#FF6B4A") -> np.ndarray:
    """The orb inside a white rounded-square tile (macOS-dock style, as in the Skydive icon)."""
    ss = 2
    S = size * ss
    x, y = _grid(S)
    half = 0.86
    rad = 0.36
    qx, qy = np.abs(x) - (half - rad), np.abs(y) - (half - rad)
    sd = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - rad
    aa = 2.0 / S
    tile_a = 1 - _smooth(-aa, aa, sd)
    tile = np.dstack([np.full_like(x, 0.975), np.full_like(x, 0.965), np.full_like(x, 0.975)])
    tile = tile - 0.03 * _smooth(-0.8, 0.9, y)[..., None]            # subtle vertical shading
    shadow = 0.22 * np.exp(-np.clip(sd - 0.01, 0, None) / 0.03) * (1 - tile_a)
    inner = int(S * 0.80)
    orb = render_orb(inner, 0.6, "listening", accent, glow=True)
    o = (S - inner) // 2
    canvas_rgb = tile * tile_a[..., None]
    canvas_a = tile_a + shadow * (1 - tile_a)
    oa = orb[..., 3]
    sl = (slice(o, o + inner), slice(o, o + inner))
    canvas_rgb[sl] = orb[..., :3] * oa[..., None] + canvas_rgb[sl] * (1 - oa[..., None])
    canvas_a[sl] = np.maximum(canvas_a[sl], oa)
    rgb = canvas_rgb / np.maximum(canvas_a[..., None], 1e-6)
    img = np.dstack([np.clip(rgb, 0, 1), np.clip(canvas_a, 0, 1)])
    # downsample (supersampling AA)
    img = img.reshape(size, ss, size, ss, 4).mean(axis=(1, 3))
    return to_rgba8(img)
