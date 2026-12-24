"""Skia painters for the OpenDive overlay (v0.2 visual layer).

Everything visible on the overlay is painted here into small premultiplied-BGRA sprites
(numpy arrays) with skia-python: real gaussian blur, soft shadows, gradients, high-quality
anti-aliasing and font shaping with emoji fallback. The GTK overlay (overlay.py) blits the
sprites with cairo; the headless previewer (preview.py) composites the very same sprites into
PNGs, so what the previews show is exactly what the overlay draws.

All geometry is in LOGICAL pixels; each sprite is rendered at `scale` device pixels per logical
pixel (HiDPI) and remembers its logical origin.

If skia-python is not installed, `available()` is False and the overlay falls back to the
v0.1 cairo renderer.
"""
from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

log = logging.getLogger("opendive.skin")

try:  # pragma: no cover - import guard
    import skia  # type: ignore
    _SKIA_ERR = None
except Exception as _e:  # pragma: no cover - host dependent
    skia = None  # type: ignore
    _SKIA_ERR = _e

FONT_DIR = Path(__file__).resolve().parent / "data" / "fonts"

EMBER = "#FF6B4A"
INK = (0x2A, 0x2C, 0x30)          # glyph charcoal
PILL_TEXT = (0x4A, 0x4A, 0x50)    # SF-like grey on the white pill


def available() -> bool:
    return skia is not None


def unavailable_reason() -> str:
    return str(_SKIA_ERR) if _SKIA_ERR else ""


# --------------------------------------------------------------------------- colour helpers

def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mix(a, b, t: float):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def C(rgb, a: float = 1.0):
    """skia colour from an (r, g, b) tuple and alpha 0..1."""
    return skia.Color(int(rgb[0]), int(rgb[1]), int(rgb[2]), int(max(0.0, min(1.0, a)) * 255 + 0.5))


# --------------------------------------------------------------------------- sprites

@dataclass
class Sprite:
    """A premultiplied BGRA image placed at a logical position."""

    x: float                # logical top-left
    y: float
    w: float                # logical size
    h: float
    scale: float            # device px per logical px
    data: np.ndarray        # (H, W, 4) uint8 BGRA premultiplied

    @property
    def rect(self) -> tuple[float, float, float, float]:
        return self.x, self.y, self.w, self.h


def new_canvas(w: float, h: float, scale: float):
    """Return (surface, canvas, array) for a logical w x h sprite at `scale`."""
    W = max(1, int(math.ceil(w * scale)))
    H = max(1, int(math.ceil(h * scale)))
    arr = np.zeros((H, W, 4), np.uint8)
    surf = skia.Surface(arr, colorType=skia.kBGRA_8888_ColorType, alphaType=skia.kPremul_AlphaType)
    cv = surf.getCanvas()
    cv.scale(scale, scale)
    return surf, cv, arr


def render_sprite(x: float, y: float, w: float, h: float, scale: float, draw) -> Sprite:
    """Run `draw(canvas)` with the canvas origin at logical (x, y)."""
    surf, cv, arr = new_canvas(w, h, scale)
    cv.translate(-x, -y)
    draw(cv)
    del cv, surf
    return Sprite(x, y, w, h, scale, arr)


def composite(dst_rgb: np.ndarray, sprite: Sprite, origin=(0.0, 0.0), opacity: float = 1.0) -> None:
    """Alpha-composite a sprite onto an RGB float/uint8 image in place (preview / tests).

    dst is in device pixels of the same scale as the sprite; origin is the logical point that maps
    to dst pixel (0, 0).
    """
    s = sprite.scale
    x0 = int(round((sprite.x - origin[0]) * s))
    y0 = int(round((sprite.y - origin[1]) * s))
    src = sprite.data
    H, W = dst_rgb.shape[:2]
    sx0, sy0 = max(0, -x0), max(0, -y0)
    dx0, dy0 = max(0, x0), max(0, y0)
    w = min(src.shape[1] - sx0, W - dx0)
    h = min(src.shape[0] - sy0, H - dy0)
    if w <= 0 or h <= 0:
        return
    s_bgra = src[sy0:sy0 + h, sx0:sx0 + w].astype(np.float32) / 255.0 * opacity
    rgb = s_bgra[..., 2::-1]
    a = s_bgra[..., 3:4]
    d = dst_rgb[dy0:dy0 + h, dx0:dx0 + w].astype(np.float32) / 255.0
    out = rgb + d * (1.0 - a)
    dst_rgb[dy0:dy0 + h, dx0:dx0 + w] = np.clip(out * 255.0 + 0.5, 0, 255).astype(dst_rgb.dtype)


# --------------------------------------------------------------------------- fonts

_WEIGHT_FILES = {"medium": "Inter-Medium.ttf", "semibold": "Inter-SemiBold.ttf", "bold": "Inter-Bold.ttf",
                 "hand": "Caveat.ttf"}
_WEIGHT_NUM = {"medium": 500, "semibold": 600, "bold": 700, "hand": 500}


@lru_cache(maxsize=16)
def typeface(weight: str = "medium"):
    """Bundled Inter (OFL) -> system Inter -> Segoe UI -> Cantarell -> Ubuntu/Noto/DejaVu Sans."""
    f = FONT_DIR / _WEIGHT_FILES.get(weight, "Inter-Medium.ttf")
    if f.exists():
        tf = skia.Typeface.MakeFromFile(str(f))
        if tf is not None:
            return tf
    style = skia.FontStyle(_WEIGHT_NUM.get(weight, 500), 5, skia.FontStyle.kUpright_Slant)
    for fam in (("Caveat", "Comic Neue") if weight == "hand" else ()) + ("Inter", "Segoe UI", "Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans"):
        tf = skia.FontMgr().matchFamilyStyle(fam, style)
        if tf is not None:
            return tf
    return skia.Typeface.MakeDefault()


@lru_cache(maxsize=512)
def _fallback_for(cp: int, weight: str):
    style = skia.FontStyle(_WEIGHT_NUM.get(weight, 500), 5, skia.FontStyle.kUpright_Slant)
    mgr = skia.FontMgr()
    langs = ["und-Zsye"] if _is_emojiish(cp) else []
    tf = mgr.matchFamilyStyleCharacter("", style, langs, cp)
    return tf


def _is_emojiish(cp: int) -> bool:
    return cp >= 0x2190 and (0x2190 <= cp <= 0x2BFF or 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF
                             or cp in (0x200D, 0xFE0F, 0x20E3))


def _runs(text: str, weight: str):
    """Split text into (typeface, substring) runs, falling back per character (emoji etc.)."""
    base = typeface(weight)
    runs: list[list] = []
    i = 0
    chars = list(text)
    while i < len(chars):
        ch = chars[i]
        cp = ord(ch)
        tf = base
        if cp in (0x200D, 0xFE0F) and runs:
            runs[-1][1] += ch          # joiners/selectors stay with the previous run
            i += 1
            continue
        if base.unicharToGlyph(cp) == 0 and not ch.isspace():
            tf = _fallback_for(cp, weight) or base
        if runs and runs[-1][0] is tf:
            runs[-1][1] += ch
        else:
            runs.append([tf, ch])
        i += 1
    return [(tf, s) for tf, s in runs]


def font(tf, size: float):
    f = skia.Font(tf, size)
    f.setSubpixel(True)
    f.setEdging(skia.Font.Edging.kAntiAlias)
    f.setHinting(skia.FontHinting.kSlight)
    return f


def measure(text: str, size: float, weight: str = "medium") -> float:
    """Advance width of `text` in logical px."""
    if not text:
        return 0.0
    return float(sum(font(tf, size).measureText(s) for tf, s in _runs(text, weight)))


def draw_text(cv, text: str, x: float, baseline: float, size: float, weight: str, color, alpha: float = 1.0) -> float:
    paint = skia.Paint(AntiAlias=True, Color=C(color, alpha))
    for tf, s in _runs(text, weight):
        f = font(tf, size)
        cv.drawString(s, x, baseline, f, paint)
        x += f.measureText(s)
    return x


def text_metrics(size: float, weight: str = "medium") -> tuple[float, float]:
    """(ascent, descent) as positive numbers."""
    m = font(typeface(weight), size).getMetrics()
    return -m.fAscent, m.fDescent


def wrap(text: str, size: float, weight: str, max_w: float, max_lines: int = 6) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        cand = (cur + " " + w).strip()
        if cur and measure(cand, size, weight) > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = cand
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,; ") + "…"
    return lines or [""]


# --------------------------------------------------------------------------- shared shapes

def blur(sigma: float):
    return skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, max(0.01, sigma))


def soft_shadow(cv, rrect, layers=((5.0, 2.0, 0.13), (1.0, 0.5, 0.10))):
    """macOS-like two-layer shadow under a rounded rect (ambient + contact)."""
    for sigma, dy, a in layers:
        p = skia.Paint(AntiAlias=True, Color=skia.Color(0, 0, 0, int(a * 255)), MaskFilter=blur(sigma))
        r = skia.RRect(rrect)
        r.offset(0, dy)
        cv.drawRRect(r, p)


def rrect(x, y, w, h, r):
    return skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(x, y, w, h), r, r)


# --------------------------------------------------------------------------- the orb

LOBES = 7
# slight per-lobe irregularity (as in the reference: organic, not a perfect flower)
_LOBE_SIZE = (1.00, 0.96, 1.03, 0.98, 1.02, 0.95, 1.01)
_LOBE_PHASE = (0.0, 1.7, 3.1, 4.4, 0.9, 2.6, 5.3)
_LOBE_FREQ = (1.00, 1.31, 0.87, 1.17, 0.93, 1.23, 1.07)


def orb_outline(cx: float, cy: float, R: float, t: float = 0.0, rot: float = 0.0, wobble: float = 0.0,
                n: int = 240) -> list[tuple[float, float]]:
    """Scalloped 7-lobe cloud outline (visual radius ~R) as a closed polyline.

    Union of a core disc and 7 lobe discs, smoothed with a soft-max so the dips are rounded.
    `wobble` (in units of R) moves each lobe in and out on its own phase (audio-reactive).
    """
    core_r = 0.58 * R
    k = 0.032 * R
    lobes = []
    for i in range(LOBES):
        ang = rot + i * 2 * math.pi / LOBES - math.pi / 2 + math.pi / LOBES
        w = wobble * math.sin(t * 2 * math.pi * 0.9 * _LOBE_FREQ[i] + _LOBE_PHASE[i])
        d = (0.585 + w) * R
        lobes.append((d * math.cos(ang), d * math.sin(ang), 0.385 * R * _LOBE_SIZE[i] * (1 + 0.5 * w)))
    pts = []
    for j in range(n):
        th = 2 * math.pi * j / n
        ux, uy = math.cos(th), math.sin(th)
        rs = [core_r]
        for (lx, ly, lr) in lobes:
            b = lx * ux + ly * uy
            disc = lr * lr - (lx * lx + ly * ly - b * b)
            if disc > 0:
                rs.append(b + math.sqrt(disc))
        m = max(rs)
        r = m + k * math.log(sum(math.exp((v - m) / k) for v in rs))   # soft max -> rounded dips
        r -= k * 0.35
        pts.append((cx + r * ux, cy + r * uy))
    return pts


def poly_path(pts, closed=True):
    p = skia.Path()
    p.moveTo(*pts[0])
    for q in pts[1:]:
        p.lineTo(*q)
    if closed:
        p.close()
    return p


def scaled_path(path, cx, cy, s):
    m = skia.Matrix()
    m.setScale(s, s, cx, cy)
    out = skia.Path(path)
    out.transform(m)
    return out


def glyph_path(cx: float, cy: float, R: float, rot: float = 0.0):
    """Rounded cursor/play glyph: tip at the top-left, as in the reference."""
    pts = [(-0.225, -0.240), (0.280, -0.060), (-0.040, 0.295)]
    c, s = math.cos(rot), math.sin(rot)
    p = skia.Path()
    for i, (x, y) in enumerate(pts):
        X, Y = cx + (x * c - y * s) * R, cy + (x * s + y * c) * R
        (p.moveTo if i == 0 else p.lineTo)(X, Y)
    p.close()
    return p


@dataclass
class OrbStyle:
    breathe: float = 1.0      # scale multiplier
    glow: float = 0.55        # 0..1 outer glow intensity
    core_heat: float = 0.0    # 0..1 extra brightness in the core (working pulse)
    rot: float = 0.0          # lobe rotation (rad)
    wobble: float = 0.012     # lobe wobble amplitude (units of R)
    shimmer: float = 0.0      # 0..1 rotating sheen (thinking/working)
    shimmer_angle: float = 0.0
    hot_angle: float = 0.0    # where the core hotspot sits (rotates while busy)
    hot_offset: float = 0.0   # 0..1 how far the hotspot leaves the centre
    saturation: float = 1.0   # 0 = grey (paused)
    opacity: float = 1.0      # appear fade
    t: float = 0.0


def paint_orb(cv, cx: float, cy: float, R: float, accent: str = EMBER, st: OrbStyle | None = None) -> None:
    """Frosted-glass 7-lobe cloud: blurred ember core, pale translucent lobes, light rim, charcoal glyph."""
    st = st or OrbStyle()
    acc = hex_rgb(accent)
    grey = (178, 178, 184)
    sat = max(0.0, min(1.0, st.saturation))
    accent_c = mix(grey, acc, sat)
    Rb = R * st.breathe
    outline = poly_path(orb_outline(cx, cy, Rb, st.t, st.rot, st.wobble))

    layer_paint = skia.Paint(Alphaf=max(0.0, min(1.0, st.opacity)))
    cv.saveLayer(None, layer_paint)

    # 1. outer glow (coloured, slightly below) + faint neutral contact shadow
    g = st.glow * sat
    if g > 0.01:
        cv.save()
        cv.translate(0, 0.10 * Rb)
        cv.drawPath(outline, skia.Paint(AntiAlias=True, Color=C(accent_c, 0.55 * g), MaskFilter=blur(0.30 * Rb)))
        cv.restore()
        cv.drawPath(outline, skia.Paint(AntiAlias=True, Color=C(accent_c, 0.30 * g), MaskFilter=blur(0.16 * Rb)))
    cv.save()
    cv.translate(0, 0.06 * Rb)
    cv.drawPath(outline, skia.Paint(AntiAlias=True, Color=skia.Color(60, 20, 10, 40), MaskFilter=blur(0.10 * Rb)))
    cv.restore()

    # 2. frosted glass body (pale, warm-tinted, vertical sheen)
    pale_top = mix((255, 250, 248), accent_c, 0.10)
    pale_bot = mix((255, 240, 235), accent_c, 0.22)
    body = skia.Paint(AntiAlias=True)
    body.setShader(skia.GradientShader.MakeLinear(
        [skia.Point(cx, cy - Rb), skia.Point(cx, cy + Rb)], [C(pale_top, 0.96), C(pale_bot, 0.94)]))
    cv.drawPath(outline, body)

    # 3. blurred ember core, clipped to the glass (soft glow fading to the pale lobes)
    cv.save()
    cv.clipPath(outline, skia.ClipOp.kIntersect, True)
    hot = mix(grey, mix(acc, (255, 60, 30), 0.35), sat)
    warm = mix(grey, mix(acc, (255, 150, 110), 0.45), sat)
    hx = cx + math.cos(st.hot_angle) * st.hot_offset * 0.22 * Rb
    hy = cy + 0.04 * Rb + math.sin(st.hot_angle) * st.hot_offset * 0.22 * Rb
    core = skia.Paint(AntiAlias=True, MaskFilter=blur(0.13 * Rb))
    core.setShader(skia.GradientShader.MakeRadial(
        skia.Point(hx, hy), 1.0 * Rb,
        [C(mix(hot, (255, 120, 80), st.core_heat * 0.5), 1.0), C(accent_c, 1.0), C(warm, 0.92), C(warm, 0.55)],
        [0.0, 0.45, 0.80, 1.0]))
    cv.drawPath(scaled_path(outline, cx, cy + 0.02 * Rb, 0.90), core)
    if st.core_heat > 0.01:
        cv.drawCircle(hx, hy, 0.42 * Rb, skia.Paint(AntiAlias=True, Color=C((255, 210, 170), 0.35 * st.core_heat),
                                                     MaskFilter=blur(0.18 * Rb)))
    # moving light inside the glass (thinking / working): a soft highlight orbiting the core
    if st.shimmer > 0.01:
        a0 = st.shimmer_angle
        sx, sy = cx + math.cos(a0) * 0.42 * Rb, cy + math.sin(a0) * 0.42 * Rb
        sh = skia.Paint(AntiAlias=True, MaskFilter=blur(0.16 * Rb))
        sh.setShader(skia.GradientShader.MakeRadial(skia.Point(sx, sy), 0.42 * Rb,
                                                    [C((255, 236, 220), 0.50 * st.shimmer), C((255, 236, 220), 0.0)]))
        sh.setBlendMode(skia.BlendMode.kScreen)
        cv.drawCircle(sx, sy, 0.42 * Rb, sh)
    # pale translucent band hugging the lobes (frosted edge)
    band = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=0.22 * Rb,
                      Color=C((255, 244, 240), 0.70), MaskFilter=blur(0.06 * Rb))
    cv.drawPath(outline, band)
    # specular highlight (top-left)
    spec = skia.Paint(AntiAlias=True, MaskFilter=blur(0.10 * Rb))
    spec.setShader(skia.GradientShader.MakeRadial(
        skia.Point(cx - 0.34 * Rb, cy - 0.52 * Rb), 0.42 * Rb, [C((255, 255, 255), 0.55), C((255, 255, 255), 0.0)]))
    cv.drawOval(skia.Rect.MakeXYWH(cx - 0.78 * Rb, cy - 0.80 * Rb, 0.80 * Rb, 0.48 * Rb), spec)
    cv.restore()

    # 4. thin light rim + delicate darker outline (definition on white backgrounds)
    cv.drawPath(outline, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=max(0.6, 0.045 * Rb),
                                    Color=C((255, 255, 255), 0.85)))
    cv.drawPath(outline, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=max(0.45, 0.022 * Rb),
                                    Color=C(mix(accent_c, (150, 60, 50), 0.45), 0.60)))

    # 5. charcoal rounded glyph with a whisper of shadow
    gp = glyph_path(cx, cy, Rb)
    gw = 0.15 * Rb
    shadow = skia.Paint(AntiAlias=True, Style=skia.Paint.kStrokeAndFill_Style, StrokeWidth=gw,
                        StrokeJoin=skia.Paint.kRound_Join, Color=skia.Color(80, 20, 10, 55), MaskFilter=blur(0.05 * Rb))
    cv.save()
    cv.translate(0, 0.035 * Rb)
    cv.drawPath(gp, shadow)
    cv.restore()
    cv.drawPath(gp, skia.Paint(AntiAlias=True, Style=skia.Paint.kStrokeAndFill_Style, StrokeWidth=gw,
                               StrokeJoin=skia.Paint.kRound_Join, Color=C(mix((120, 120, 124), INK, 0.5 + 0.5 * sat))))
    cv.restore()   # layer


# --------------------------------------------------------------------------- pills

PILL_H = 27.0
PILL_TEXT_SIZE = 13.0
STOP_D = 18.0
PILL_PAD_L = 12.0
PILL_GAP = 8.0
COST_H = 24.0
COST_TEXT_SIZE = 12.0


REC_DOT_W = 12.0
REC_TEXT = (0xB9, 0x3A, 0x1F)


def status_text_w(text: str) -> float:
    return measure(text, PILL_TEXT_SIZE, "medium") + (REC_DOT_W if text.startswith("Recording") else 0.0)


def pill_width(text_w: float) -> float:
    return PILL_PAD_L + text_w + PILL_GAP + STOP_D + (PILL_H - STOP_D) / 2


def paint_status_pill(cv, x: float, y: float, w: float, texts: list[tuple[str, float]], stop_hover: float = 0.0,
                      stop_press: float = 0.0, opacity: float = 1.0, h: float = PILL_H) -> None:
    """White capsule, grey text (cross-faded list of (text, alpha)), black stop button."""
    cv.saveLayer(None, skia.Paint(Alphaf=max(0.0, min(1.0, opacity))))
    rr = rrect(x, y, w, h, h / 2)
    soft_shadow(cv, rr, ((6.0, 2.5, 0.14), (1.2, 0.6, 0.10)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=skia.Color(255, 255, 255, 250)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=0.6,
                                Color=skia.Color(0, 0, 0, 16)))
    asc, desc = text_metrics(PILL_TEXT_SIZE, "medium")
    base = y + h / 2 + (asc - desc) / 2 - 0.5
    cv.save()
    cv.clipRect(skia.Rect.MakeXYWH(x + 4, y, max(0.0, w - STOP_D - 10), h), True)
    for text, a in texts:
        if a > 0.01:
            if text.startswith("Recording"):          # v0.4 teach mode: Ember dot + deep-Ember text (5.3:1 on white)
                cv.drawCircle(x + PILL_PAD_L + 3.5, y + h / 2, 3.5,
                              skia.Paint(AntiAlias=True, Color=C(hex_rgb(EMBER), a)))
                draw_text(cv, text, x + PILL_PAD_L + REC_DOT_W, base, PILL_TEXT_SIZE, "medium", REC_TEXT, a)
            else:
                draw_text(cv, text, x + PILL_PAD_L, base, PILL_TEXT_SIZE, "medium", PILL_TEXT, a)
    cv.restore()
    # stop button
    inset = (h - STOP_D) / 2
    sx, sy = x + w - inset - STOP_D / 2, y + h / 2
    s = 1.0 + 0.07 * stop_hover - 0.10 * stop_press
    r = STOP_D / 2 * s
    cv.drawCircle(sx, sy, r, skia.Paint(AntiAlias=True, Color=C(mix((10, 10, 11), (52, 52, 56), stop_hover * 0.8))))
    q = 7.0 * s
    cv.drawRRect(rrect(sx - q / 2, sy - q / 2, q, q, 1.7 * s), skia.Paint(AntiAlias=True, Color=skia.Color(255, 255, 255, 255)))
    cv.restore()


def cost_width(text_w: float) -> float:
    return 10 + 12 + 8 + text_w + 13


def paint_cost_pill(cv, x: float, y: float, w: float, text: str, opacity: float = 1.0, x_hover: float = 0.0,
                    h: float = COST_H) -> None:
    cv.saveLayer(None, skia.Paint(Alphaf=max(0.0, min(1.0, opacity))))
    rr = rrect(x, y, w, h, h / 2)
    soft_shadow(cv, rr, ((5.0, 2.0, 0.11), (1.0, 0.5, 0.08)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=skia.Color(255, 255, 255, 246)))
    cx, cy = x + 10 + 6, y + h / 2
    xp = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.4, StrokeCap=skia.Paint.kRound_Cap,
                    Color=C(mix((120, 120, 126), (40, 40, 44), x_hover)))
    d = 3.6
    cv.drawLine(cx - d, cy - d, cx + d, cy + d, xp)
    cv.drawLine(cx + d, cy - d, cx - d, cy + d, xp)
    asc, desc = text_metrics(COST_TEXT_SIZE, "medium")
    draw_text(cv, text, x + 30, y + h / 2 + (asc - desc) / 2 - 0.5, COST_TEXT_SIZE, "medium", (40, 40, 44), 0.92)
    cv.restore()


def paint_tooltip(cv, x: float, y: float, text: str, opacity: float = 1.0) -> tuple[float, float]:
    size = 11.5
    w = measure(text, size, "medium") + 16
    h = 22.0
    cv.saveLayer(None, skia.Paint(Alphaf=max(0.0, min(1.0, opacity))))
    rr = rrect(x - w / 2, y, w, h, 7)
    soft_shadow(cv, rr, ((4.0, 1.5, 0.18),))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=skia.Color(28, 28, 30, 235)))
    asc, desc = text_metrics(size, "medium")
    draw_text(cv, text, x - w / 2 + 8, y + h / 2 + (asc - desc) / 2 - 0.5, size, "medium", (245, 245, 247))
    cv.restore()
    return w, h


# --------------------------------------------------------------------------- Skydive-style bubbles

BUBBLE_TEXT = 18.0
BUBBLE_PAD_X = 20.0
BUBBLE_PAD_Y = 12.0
BUBBLE_MAX_W = 560.0


def bubble_size(text: str, size: float = BUBBLE_TEXT, weight: str = "bold", max_w: float = BUBBLE_MAX_W):
    lines = wrap(text, size, weight, max_w - 2 * BUBBLE_PAD_X)
    lh = size * 1.32
    w = max(measure(l, size, weight) for l in lines) + 2 * BUBBLE_PAD_X
    h = lh * len(lines) + 2 * BUBBLE_PAD_Y - (lh - size * 1.18)
    return lines, w, h, lh


def paint_bubble(cv, x: float, y: float, text: str, size: float = BUBBLE_TEXT, weight: str = "bold",
                 opacity: float = 1.0, scale: float = 1.0, max_w: float = BUBBLE_MAX_W,
                 fill=(10, 10, 11), fill_a: float = 0.94, text_rgb=(255, 255, 255)) -> tuple[float, float]:
    """Large black rounded pill with white bold text (emoji OK). (x, y) = top-left. Returns (w, h)."""
    lines, w, h, lh = bubble_size(text, size, weight, max_w)
    rad = h / 2 if len(lines) == 1 else min(22.0, h / 2)
    cv.save()
    if scale != 1.0:
        m = skia.Matrix()
        m.setScale(scale, scale, x + w / 2, y + h / 2)
        cv.concat(m)
    cv.saveLayer(None, skia.Paint(Alphaf=max(0.0, min(1.0, opacity))))
    rr = rrect(x, y, w, h, rad)
    soft_shadow(cv, rr, ((10.0, 4.0, 0.22), (2.0, 1.0, 0.12)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=C(fill, fill_a)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=0.8,
                                Color=skia.Color(255, 255, 255, 22)))
    asc, desc = text_metrics(size, weight)
    for i, line in enumerate(lines):
        base = y + BUBBLE_PAD_Y + asc - 1 + i * lh
        draw_text(cv, line, x + BUBBLE_PAD_X, base, size, weight, text_rgb)
    cv.restore()
    cv.restore()
    return w, h


# --------------------------------------------------------------------------- annotation strokes

STROKE_W = 3.4


def partial_path(path, t: float):
    if t >= 0.999:
        return path
    pm = skia.PathMeasure(path, False)
    out = skia.Path()
    total = 0.0
    lengths = []
    while True:
        L = pm.getLength()
        lengths.append(L)
        total += L
        if not pm.nextContour():
            break
    want = total * max(0.0, t)
    pm = skia.PathMeasure(path, False)
    for L in lengths:
        if want <= 0:
            break
        pm.getSegment(0, min(L, want), out, True)
        want -= L
        if not pm.nextContour():
            break
    return out


def ember_stroke(cv, path, accent: str, alpha: float = 1.0, width: float = STROKE_W, progress: float = 1.0) -> None:
    """Ember ink: soft glow underlay + crisp stroke, round caps, drawn on by `progress`."""
    acc = hex_rgb(accent)
    p = partial_path(path, progress)
    glow = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=width * 2.6,
                      StrokeCap=skia.Paint.kRound_Cap, StrokeJoin=skia.Paint.kRound_Join,
                      Color=C(acc, 0.26 * alpha), MaskFilter=blur(width * 0.9))
    cv.drawPath(p, glow)
    ink = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=width,
                     StrokeCap=skia.Paint.kRound_Cap, StrokeJoin=skia.Paint.kRound_Join, Color=C(acc, alpha))
    cv.drawPath(p, ink)


def smooth_path(pts, closed=False):
    """Catmull-Rom through points -> cubic path (hand-drawn smoothness)."""
    p = skia.Path()
    if not pts:
        return p
    p.moveTo(*pts[0])
    if len(pts) == 2:
        p.lineTo(*pts[1])
        return p
    P = list(pts)
    n = len(P)
    for i in range(n - 1):
        p0 = P[i - 1] if i > 0 else P[i]
        p1, p2 = P[i], P[i + 1]
        p3 = P[i + 2] if i + 2 < n else P[i + 1]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        p.cubicTo(c1[0], c1[1], c2[0], c2[1], p2[0], p2[1])
    if closed:
        p.close()
    return p


def hand_ellipse(cx, cy, rx, ry, seed: int = 0):
    """Slightly irregular ellipse that overshoots its start (hand-drawn circle)."""
    pts = []
    n = 40
    for i in range(n + 1):
        a = -math.pi * 0.62 + 2 * math.pi * 1.06 * i / n
        wob = 1.0 + 0.035 * math.sin(a * 3.0 + 0.7 + seed) + 0.02 * math.sin(a * 5 + seed * 2)
        grow = 1.0 + 0.06 * (i / n)          # spiral out a touch on the overshoot
        pts.append((cx + rx * wob * grow * math.cos(a), cy + ry * wob * grow * math.sin(a)))
    return smooth_path(pts)


def hand_line(x1, y1, x2, y2, wave: float = 1.2, seed: int = 0):
    n = max(3, int(math.hypot(x2 - x1, y2 - y1) / 24))
    pts = []
    L = math.hypot(x2 - x1, y2 - y1) or 1
    nx, ny = -(y2 - y1) / L, (x2 - x1) / L
    for i in range(n + 1):
        t = i / n
        o = wave * math.sin(t * math.pi * 2.2 + seed) * (1 - abs(2 * t - 1) * 0.4)
        pts.append((x1 + (x2 - x1) * t + nx * o, y1 + (y2 - y1) * t + ny * o))
    return smooth_path(pts)


def hand_arrow(x1, y1, x2, y2, head: float = 15.0):
    """Gently curved arrow shaft + open head (two separate contours)."""
    L = math.hypot(x2 - x1, y2 - y1) or 1
    nx, ny = -(y2 - y1) / L, (x2 - x1) / L
    bend = min(40.0, L * 0.12)
    mx, my = (x1 + x2) / 2 + nx * bend, (y1 + y2) / 2 + ny * bend
    shaft = skia.Path()
    shaft.moveTo(x1, y1)
    shaft.quadTo(mx, my, x2, y2)
    ang = math.atan2(y2 - my, x2 - mx)
    for s in (-1, 1):
        shaft.moveTo(x2, y2)
        shaft.lineTo(x2 - head * math.cos(ang + s * 0.48), y2 - head * math.sin(ang + s * 0.48))
    return shaft


def check_path(x, y, size):
    p = skia.Path()
    p.moveTo(x - 0.45 * size, y + 0.02 * size)
    p.quadTo(x - 0.25 * size, y + 0.18 * size, x - 0.12 * size, y + 0.38 * size)
    p.quadTo(x + 0.12 * size, y - 0.10 * size, x + 0.50 * size, y - 0.42 * size)
    return p


def pointer_glyph(tx: float, ty: float, size: float = 26.0, angle: float = -0.62):
    """Ember arrow whose tip sits at (tx, ty); angle = direction it points (rad, 0 = right)."""
    # arrow drawn pointing to +x with tip at origin
    pts = [(0, 0), (-1.0, -0.52), (-0.78, 0), (-1.0, 0.52)]
    c, s = math.cos(angle), math.sin(angle)
    p = skia.Path()
    for i, (x, y) in enumerate(pts):
        X = tx + (x * c - y * s) * size
        Y = ty + (x * s + y * c) * size
        (p.moveTo if i == 0 else p.lineTo)(X, Y)
    p.close()
    return p


def paint_pointer(cv, tx, ty, accent: str, alpha: float = 1.0, size: float = 26.0, angle: float = -0.62) -> None:
    acc = hex_rgb(accent)
    gp = pointer_glyph(tx, ty, size, angle)
    corner = skia.CornerPathEffect.Make(size * 0.12)
    cv.save()
    cv.translate(0, 2)
    cv.drawPath(gp, skia.Paint(AntiAlias=True, PathEffect=corner, Color=skia.Color(0, 0, 0, int(70 * alpha)), MaskFilter=blur(3)))
    cv.restore()
    cv.drawPath(gp, skia.Paint(AntiAlias=True, PathEffect=corner, Color=C(acc, alpha)))
    hl = skia.Paint(AntiAlias=True, PathEffect=corner, MaskFilter=blur(1.2))
    hl.setShader(skia.GradientShader.MakeLinear([skia.Point(tx, ty - size), skia.Point(tx, ty + size * 0.4)],
                                                [C((255, 255, 255), 0.35 * alpha), C((255, 255, 255), 0.0)]))
    cv.drawPath(gp, hl)
    cv.drawPath(gp, skia.Paint(AntiAlias=True, PathEffect=corner, Style=skia.Paint.kStroke_Style, StrokeWidth=1.6,
                               StrokeJoin=skia.Paint.kRound_Join, Color=C((255, 255, 255), 0.95 * alpha)))


def paint_ring(cv, x, y, w, h, accent: str, alpha: float = 1.0, pulse: float = 0.0, ripple: float = -1.0) -> None:
    """Pulsing ember ring around a target box; `ripple` 0..1 draws an expanding echo."""
    acc = hex_rgb(accent)
    pad = 5 + 2.0 * pulse
    r = min(14.0, (min(w, h) + 2 * pad) / 2)
    rr = rrect(x - pad, y - pad, w + 2 * pad, h + 2 * pad, r)
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=C(acc, 0.10 * alpha)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=6,
                                Color=C(acc, 0.22 * alpha * (0.6 + 0.4 * pulse)), MaskFilter=blur(3)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=2.4,
                                Color=C(acc, alpha * (0.75 + 0.25 * pulse))))
    if 0.0 <= ripple <= 1.0:
        e = 1 - (1 - ripple) ** 2
        g = pad + 14 * e
        r2 = min(20.0, (min(w, h) + 2 * g) / 2)
        cv.drawRRect(rrect(x - g, y - g, w + 2 * g, h + 2 * g, r2),
                     skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=2.0,
                                Color=C(acc, 0.55 * alpha * (1 - ripple))))


def paint_handwriting(cv, x, y, text: str, accent: str, size: float = 30.0, alpha: float = 1.0, progress: float = 1.0) -> tuple[float, float]:
    """Caveat (OFL) handwriting in ember, revealed left-to-right with a soft pen edge. (x, y) = baseline start."""
    w = measure(text, size, "hand")
    asc, desc = text_metrics(size, "hand")
    cv.save()
    m = skia.Matrix()
    m.setRotate(-2.0, x, y)
    cv.concat(m)
    reveal = w * max(0.0, min(1.0, progress))
    if progress < 0.999:
        cv.saveLayer(None, None)
    draw_text(cv, text, x, y, size, "hand", hex_rgb(accent), alpha)
    if progress < 0.999:
        # mask out the unrevealed part with a soft edge
        edge = 14.0
        mp = skia.Paint(AntiAlias=True)
        mp.setShader(skia.GradientShader.MakeLinear([skia.Point(x + reveal, 0), skia.Point(x + reveal + edge, 0)],
                                                    [skia.Color(0, 0, 0, 0), skia.Color(0, 0, 0, 255)]))
        mp.setBlendMode(skia.BlendMode.kDstOut)
        cv.drawRect(skia.Rect.MakeLTRB(x + reveal, y - asc - 4, x + w + edge + 8, y + desc + 6), mp)
        cv.restore()
    cv.restore()
    return w, asc + desc


# --------------------------------------------------------------------------- v0.4 live plan under the pill

PLAN_ROW_H = 19.0
PLAN_PAD_Y = 7.0
PLAN_PAD_X = 11.0
PLAN_TEXT = 11.5
PLAN_FAIL = (0xD9, 0x30, 0x25)
PLAN_PENDING_TEXT = (0x6E, 0x6E, 0x73)     # 5.1:1 on white


def plan_size(labels: list[str]) -> tuple[float, float]:
    w = max([measure(t, PLAN_TEXT, "medium") for t in labels] or [60.0]) + PLAN_PAD_X * 2 + 18
    return min(270.0, max(150.0, w)), PLAN_PAD_Y * 2 + PLAN_ROW_H * len(labels)


def paint_plan(cv, x: float, y: float, w: float, rows: list[tuple[str, str, float]], open_k: float,
               accent: str = EMBER, phase: float = 0.0, more_above: bool = False, more_below: bool = False) -> None:
    """Small white card under the pill. rows = [(label, status, label_alpha)]; open_k 0..1 expands it downward."""
    if open_k <= 0.01 or not rows:
        return
    full_h = PLAN_PAD_Y * 2 + PLAN_ROW_H * len(rows)
    h = max(10.0, full_h * open_k)
    cv.saveLayer(None, skia.Paint(Alphaf=max(0.0, min(1.0, open_k * 1.4))))
    rr = rrect(x, y, w, h, 10)
    soft_shadow(cv, rr, ((6.0, 2.5, 0.12), (1.2, 0.6, 0.08)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=skia.Color(255, 255, 255, 250)))
    cv.drawRRect(rr, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=0.6,
                                Color=skia.Color(0, 0, 0, 16)))
    cv.save()
    cv.clipRRect(rr, True)
    acc = hex_rgb(accent)
    asc, desc = text_metrics(PLAN_TEXT, "medium")
    for i, (label, status, la) in enumerate(rows):
        cy = y + PLAN_PAD_Y + PLAN_ROW_H * (i + 0.5)
        ix = x + PLAN_PAD_X + 5
        if status == "done":
            cv.drawCircle(ix, cy, 5.5, skia.Paint(AntiAlias=True, Color=C(acc)))
            chk = poly_path([(ix - 2.6, cy + 0.1), (ix - 0.6, cy + 2.1), (ix + 2.8, cy - 1.9)], closed=False)
            cv.drawPath(chk, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.5,
                                        StrokeCap=skia.Paint.kRound_Cap, StrokeJoin=skia.Paint.kRound_Join,
                                        Color=skia.Color(255, 255, 255, 255)))
        elif status == "failed":
            cv.drawCircle(ix, cy, 5.5, skia.Paint(AntiAlias=True, Color=C(PLAN_FAIL)))
            p = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.5,
                           StrokeCap=skia.Paint.kRound_Cap, Color=skia.Color(255, 255, 255, 255))
            cv.drawLine(ix - 2, cy - 2, ix + 2, cy + 2, p)
            cv.drawLine(ix + 2, cy - 2, ix - 2, cy + 2, p)
        elif status == "active":
            pulse = 0.5 + 0.5 * math.sin(phase * 2 * math.pi)
            cv.drawCircle(ix, cy, 5.0 + 1.6 * pulse, skia.Paint(AntiAlias=True, Color=C(acc, 0.16 + 0.10 * pulse)))
            cv.drawCircle(ix, cy, 3.2, skia.Paint(AntiAlias=True, Color=C(acc)))
        else:
            cv.drawCircle(ix, cy, 4.8, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.2,
                                                  Color=skia.Color(0, 0, 0, 70)))
        col = PLAN_FAIL if status == "failed" else PILL_TEXT if status in ("active", "done") else PLAN_PENDING_TEXT
        weight = "semibold" if status == "active" else "medium"
        draw_text(cv, label, ix + 11, cy + (asc - desc) / 2 - 0.5, PLAN_TEXT, weight, col, la)
    for flag, yy in ((more_above, y + 2.5), (more_below, y + full_h - 4.5)):
        if flag:
            for d in (-4, 0, 4):
                cv.drawCircle(x + w / 2 + d, yy, 1.0, skia.Paint(AntiAlias=True, Color=skia.Color(0, 0, 0, 80)))
    cv.restore()
    cv.restore()
