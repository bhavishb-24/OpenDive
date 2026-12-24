"""OpenDive's character: the orb from the logo, wearing a dark glass visor with two lit eyes.

The body is a lit object (one key light top left, a warm rim light bottom right) and is rendered once per size with
skia. Only the eyes and the movement are drawn per frame, so animating it costs next to nothing.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from AppKit import (NSAffineTransform, NSBezierPath, NSColor, NSGraphicsContext, NSImage, NSMakeRect, NSShadow)

MOODS = ("idle", "shy", "think", "happy", "sad", "listen")
_BOX = 1.75                      # half the picture, in body radii: leaves room for the shadow


def _rgb(h: int, a: float = 1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_((h >> 16) / 255, (h >> 8 & 255) / 255, (h & 255) / 255, a)


@lru_cache(maxsize=12)
def _body(radius: int, dark: bool) -> tuple:
    """(NSImage of the body, NSImage of its shadow), 2 pixels per point."""
    import skia

    from ...skin import orb_outline
    from .overlay import sprite_image

    R = radius * 2.0
    side = int(R * _BOX * 2)
    c = side / 2

    def C(h, a=1.0):
        return skia.Color(h >> 16, h >> 8 & 255, h & 255, int(a * 255))

    def P(**k):
        return skia.Paint(AntiAlias=True, **k)

    def blur(s):
        return skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, s)

    def lin(a, b, colors, pos=None):
        return skia.GradientShader.MakeLinear([skia.Point(*a), skia.Point(*b)], colors, pos)

    def squircle(cx, cy, rx, ry, n):
        p = skia.Path()
        for i in range(181):
            a = i / 180 * 2 * math.pi
            u, v = math.cos(a), math.sin(a)
            x = cx + rx * math.copysign(abs(u) ** (2 / n), u)
            y = cy + ry * math.copysign(abs(v) ** (2 / n), v)
            p.lineTo(x, y) if i else p.moveTo(x, y)
        p.close()
        return p

    def canvas():
        arr = np.zeros((side, side, 4), np.uint8)
        s = skia.Surface(arr, colorType=skia.kBGRA_8888_ColorType, alphaType=skia.kPremul_AlphaType)
        return arr, s, s.getCanvas()

    def picture(arr):
        class Sprite:
            data = arr
        return NSImage.alloc().initWithCGImage_size_(sprite_image(Sprite), (side / 2, side / 2))

    line, ring = skia.Paint.kStroke_Style, dict(Style=skia.Paint.kStroke_Style)
    arr, surf, cv = canvas()
    shell = skia.Path()
    for i, (x, y) in enumerate(orb_outline(c, c, R * 1.12)):
        shell.lineTo(x, y) if i else shell.moveTo(x, y)
    shell.close()
    if dark:
        cv.drawPath(shell, P(Color=C(0xFF6B4A, 0.35), MaskFilter=blur(R * 0.16)))
    cv.drawPath(shell, P(Shader=skia.GradientShader.MakeRadial(
        skia.Point(c - R * 0.41, c - R * 0.6), R * 2.1, [C(0xFFC09A), C(0xFF7A50), C(0xE1431F), C(0x8F1F0A)],
        [0, 0.36, 0.74, 1])))
    cv.save()
    cv.clipPath(shell, doAntiAlias=True)
    cv.drawPath(shell, P(Style=line, StrokeWidth=R * 0.32, Color=C(0x8F1F0A, 0.55), MaskFilter=blur(R * 0.14)))
    cv.save()
    cv.translate(-R * 0.054, -R * 0.076)
    cv.drawPath(shell, P(StrokeWidth=R * 0.054, MaskFilter=blur(R * 0.024), Shader=lin(
        (c + R * 0.2, c), (c + R, c + R), [C(0xFFC9A8, 0), C(0xFFC9A8, 0.95)]), **ring))
    cv.restore()
    cv.save()
    cv.translate(R * 0.032, R * 0.048)
    cv.drawPath(shell, P(StrokeWidth=R * 0.048, MaskFilter=blur(R * 0.022), Shader=lin(
        (c - R, c - R), (c + R * 0.1, c + R * 0.1), [C(0xFFFFFF, 0.85), C(0xFFFFFF, 0)]), **ring))
    cv.restore()
    cv.restore()
    cv.save()                                                                     # window reflection
    cv.translate(c - R * 0.36, c - R * 0.80)
    cv.rotate(-14)
    cv.drawOval(skia.Rect.MakeXYWH(-R * 0.17, -R * 0.065, R * 0.34, R * 0.13), P(
        Shader=lin((0, -R * 0.065), (0, R * 0.065), [C(0xFFFFFF, 0.8), C(0xFFFFFF, 0.1)]), MaskFilter=blur(R * 0.012)))
    cv.restore()

    vy, rx, ry = c + R * 0.03, R * 0.70, R * 0.46                                   # visor: frame, glass, glow, sheen
    cv.drawPath(squircle(c, vy, rx + R * 0.065, ry + R * 0.065, 2.9), P(Shader=lin(
        (c - rx, vy - ry), (c + rx, vy + ry), [C(0x6E2413), C(0x2A0D08), C(0x8A2F18)])))
    glass = squircle(c, vy, rx, ry, 2.9)
    cv.drawPath(glass, P(Shader=lin((c, vy - ry), (c, vy + ry), [C(0x05060A), C(0x10121B), C(0x262A3A)])))
    cv.save()
    cv.clipPath(glass, doAntiAlias=True)
    cv.drawOval(skia.Rect.MakeXYWH(c - rx * 0.9, vy + ry * 0.35, rx * 1.8, ry * 1.3),
                P(Color=C(0xFF6B4A, 0.42), MaskFilter=blur(ry * 0.32)))
    sheen = skia.Path()
    sheen.moveTo(c - rx * 1.1, vy - ry * 1.1)
    sheen.lineTo(c + rx * 0.05, vy - ry * 1.1)
    sheen.cubicTo(c - rx * 0.35, vy - ry * 0.3, c - rx * 0.62, vy + ry * 0.2, c - rx * 1.1, vy + ry * 0.42)
    sheen.close()
    cv.drawPath(sheen, P(Shader=lin((c - rx, vy - ry), (c - rx * 0.25, vy + ry * 0.1), [C(0xFFFFFF, 0.32), C(0xFFFFFF, 0.02)])))
    cv.drawPath(glass, P(StrokeWidth=ry * 0.05, MaskFilter=blur(ry * 0.018), Shader=lin(
        (c, vy - ry), (c, vy + ry), [C(0xFFFFFF, 0.05), C(0xFFB59D, 0.55)]), **ring))
    cv.restore()
    del cv, surf
    body = picture(arr)

    arr, surf, cv = canvas()
    w = R * 1.5
    cv.drawOval(skia.Rect.MakeXYWH(c - w / 2, c - w * 0.05, w, w * 0.1),
                P(Color=C(0xFF6B4A if dark else 0x5A1D0C, 0.32 if dark else 0.24), MaskFilter=blur(w * 0.05)))
    del cv, surf
    return body, picture(arr)


def draw(cx: float, cy: float, R: float, mood: str, t: float, age: float, look=(0.0, 0.0), dark: bool = False,
         level: float = 0.0) -> None:
    """Draw into the current flipped view. t: seconds; age: seconds since the mood began; look: -1..1; level: voice 0..1."""
    age = max(0.0, age)
    img, shadow = _body(max(8, int(round(R))), dark)
    half = R * _BOX
    rise = 0.035 * R * math.sin(t * 1.7)
    tilt, sx, sy, dx = 2.2 * math.sin(t * 0.9), 1.0, 1.0, 0.0
    if mood == "happy":
        hop = abs(math.sin(age * 5.4)) * math.exp(-age * 1.5)
        rise += 0.34 * R * hop
        tilt += 9 * math.sin(age * 10.8) * math.exp(-age * 1.5)
        q = 0.07 * math.exp(-age * 2) * math.cos(age * 10.8)
        sx, sy = 1 + q, 1 - q
    elif mood == "sad":
        dx = 0.06 * R * math.sin(age * 34) * math.exp(-age * 5)
        tilt = -5 * (1 - math.exp(-age * 5))
        rise -= 0.05 * R
    elif mood == "think":
        tilt = 6 * math.sin(t * 1.8)
    elif mood == "listen":
        sx = sy = 1 + 0.05 * level + 0.012 * math.sin(t * 5)
    fade = max(0.35, 1 - rise / (R * 0.6))
    shadow.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
        NSMakeRect(cx - half * fade, cy + R * 1.32 - half * fade, 2 * half * fade, 2 * half * fade), NSMakeRect(0, 0, 0, 0),
        2, fade, True, None)
    NSGraphicsContext.saveGraphicsState()
    tr = NSAffineTransform.transform()
    tr.translateXBy_yBy_(cx + dx, cy - rise)
    tr.rotateByDegrees_(tilt)
    tr.scaleXBy_yBy_(sx, sy)
    tr.concat()
    img.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
        NSMakeRect(-half, -half, 2 * half, 2 * half), NSMakeRect(0, 0, 0, 0), 2, 1.0, True, None)
    _eyes(R, mood, t, age, look, level)
    NSGraphicsContext.restoreGraphicsState()


def _eyes(R: float, mood: str, t: float, age: float, look, level: float) -> None:
    h, gap = R * 0.33, R * 0.25
    lx, ly = look
    if mood == "think":
        lx, ly = math.sin(t * 2.4), -0.8
    glow = NSShadow.alloc().init()
    glow.setShadowOffset_((0, 0))
    glow.setShadowBlurRadius_(h * (0.9 + 0.8 * level))
    glow.setShadowColor_(_rgb(0xFF7A48, 1.0))
    beat = t % 4.3
    blink = 1.0 if mood in ("happy", "shy") else max(0.08, abs(beat - 0.09) / 0.09) if beat < 0.18 else 1.0
    for s in (-1, 1):
        x = s * gap + lx * R * 0.12
        y = R * 0.04 + ly * R * 0.09
        w = h * 0.56
        NSGraphicsContext.saveGraphicsState()
        p = NSBezierPath.bezierPath()
        stroke = False
        if mood == "happy":
            p.moveToPoint_((x - w * 0.85, y + h * 0.16))
            p.curveToPoint_controlPoint1_controlPoint2_((x + w * 0.85, y + h * 0.16), (x - w * 0.3, y - h * 0.42),
                                                       (x + w * 0.3, y - h * 0.42))
            stroke = True
        elif mood == "shy":
            p.moveToPoint_((x - w * 0.8, y))
            p.lineToPoint_((x + w * 0.8, y))
            stroke = True
        else:
            eh = h * (1.14 + 0.25 * level if mood == "listen" else 0.72 if mood == "sad" else 0.8 if mood == "think" and s > 0
                      else 1.0) * blink
            r = min(w, eh) / 2
            p.appendBezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(x - w / 2, y - eh / 2, w, eh), r, r)
            if mood == "sad":                                                   # inner corners up, outer corners down
                q = NSBezierPath.bezierPath()
                q.moveToPoint_((x - w * 2, y + h))
                q.lineToPoint_((x + w * 2, y + h))
                q.lineToPoint_((x + w * 2, y - h * (0.62 if s < 0 else -0.10)))
                q.lineToPoint_((x - w * 2, y - h * (0.62 if s > 0 else -0.10)))
                q.closePath()
                q.addClip()
        glow.set()
        if stroke:
            p.setLineWidth_(h * 0.25)
            p.setLineCapStyle_(1)
            _rgb(0xFFF1E8).setStroke()
            p.stroke()
        else:
            _rgb(0xFFF1E8).setFill()
            p.fill()
        NSGraphicsContext.restoreGraphicsState()


def draw_cursor(x: float, y: float, s: float, press: float = 0.0) -> None:
    """OpenDive's own pointer; (x, y) is its tip, press 0..1 squeezes it."""
    from AppKit import NSGradient

    k = s * (1 - 0.16 * press)
    p = NSBezierPath.bezierPath()
    p.moveToPoint_((x, y))
    for u, v in ((0.95, 0.38), (0.48, 0.52), (0.34, 0.98)):
        p.lineToPoint_((x + u * k, y + v * k))
    p.closePath()
    p.setLineJoinStyle_(1)
    NSGraphicsContext.saveGraphicsState()
    sh = NSShadow.alloc().init()
    sh.setShadowBlurRadius_(s * 0.3)
    sh.setShadowOffset_((0, -s * 0.08))
    sh.setShadowColor_(_rgb(0x000000, 0.35))
    sh.set()
    p.setLineWidth_(s * 0.22)
    _rgb(0xFFFFFF).set()
    p.stroke()
    NSGraphicsContext.restoreGraphicsState()
    NSGradient.alloc().initWithStartingColor_endingColor_(_rgb(0xFF9A6E), _rgb(0xE1431F)).drawInBezierPath_angle_(p, 60)
