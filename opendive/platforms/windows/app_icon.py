"""The app icon: OpenDive's flower with the pointer, on a coral tile that stays visible on any wallpaper.

    python -m opendive.platforms.windows.app_icon        writes opendive.ico next to this file

Every size is drawn on its own: the small ones get a bigger flower and no fine detail. Sizes up to 64 are stored
uncompressed, because parts of Windows do not draw small compressed ones."""
from __future__ import annotations

import io
import math
import struct
from pathlib import Path

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def draw(size: int):
    """A PIL image. Drawn four to eight times larger, then reduced."""
    import skia
    from PIL import Image

    from ...icon import _orb_outline

    k = 4 if size >= 64 else 8
    n = size * k
    small = size <= 24
    s = skia.Surface(n, n)
    cv = s.getCanvas()
    cv.clear(0)
    cv.scale(n / 256, n / 256)                                   # everything below is in 256ths
    aa = {"AntiAlias": True}

    def gradient(top, bottom, y0, y1):
        return skia.GradientShader.MakeLinear([(0, y0), (0, y1)], [skia.ColorSetRGB(*top), skia.ColorSetRGB(*bottom)])

    def flower(r):
        p = skia.Path()
        pts = [(128 + x, 128 + y) for x, y in _orb_outline(360, r)]
        p.moveTo(*pts[0])
        for q in pts[1:]:
            p.lineTo(*q)
        p.close()
        return p
    m = 0 if small else 8
    tile = skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(m, m, 256 - m, 256 - m), 56, 56)
    cv.drawRRect(tile, skia.Paint(Shader=gradient((255, 138, 96), (232, 58, 34), m, 256 - m), **aa))
    if size >= 40:                                               # light from above, and a fine bright edge
        cv.save()
        cv.clipRRect(tile, True)
        cv.drawCircle(128, -20, 190, skia.Paint(Shader=skia.GradientShader.MakeRadial(
            (128, -20), 190, [skia.Color(255, 226, 190, 130), skia.Color(255, 226, 190, 0)]), **aa))
        cv.restore()
        edge = skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(m + 1.5, m + 1.5, 254.5 - m, 254.5 - m), 54.5, 54.5)
        cv.drawRRect(edge, skia.Paint(Style=skia.Paint.kStroke_Style, StrokeWidth=3, Shader=skia.GradientShader.MakeLinear(
            [(0, m), (0, 150)], [skia.Color(255, 255, 255, 120), skia.Color(255, 255, 255, 0)]), **aa))
    r = 104 if small else 92
    f = flower(r)
    if size >= 40:
        cv.drawPath(f, skia.Paint(Color=skia.Color(120, 16, 0, 110), MaskFilter=skia.MaskFilter.MakeBlur(
            skia.kNormal_BlurStyle, 9), ImageFilter=skia.ImageFilters.Offset(0, 8, None), **aa))
    cv.drawPath(f, skia.Paint(Shader=gradient((255, 255, 255), (255, 232, 222), 128 - r, 128 + r), **aa))
    # the pointer: a rounded triangle that looks up and to the left, like a mouse pointer
    size_p = 0.62 if small else 0.52
    pts = [(-0.52, -0.62), (0.66, -0.12), (0.02, 0.70)]
    cx, cy = sum(x for x, _ in pts) / 3, sum(y for _, y in pts) / 3
    p = skia.Path()
    for i, (x, y) in enumerate(pts):
        q = (128 + (x - cx) * r * size_p, 128 + (y - cy) * r * size_p)
        p.lineTo(*q) if i else p.moveTo(*q)
    p.close()
    ink = skia.Paint(Style=skia.Paint.kStrokeAndFill_Style, StrokeWidth=r * 0.2, StrokeJoin=skia.Paint.kRound_Join,
                     Color=skia.ColorSetRGB(43, 24, 24), **aa)
    cv.drawPath(p, ink)
    a = s.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)
    return Image.fromarray(a, "RGBA").resize((size, size), Image.LANCZOS)


def _bmp(img) -> bytes:
    """An icon image the old way: 32-bit pixels bottom-up, then the 1-bit mask."""
    n = img.width
    px = img.transpose(1).tobytes("raw", "BGRA")
    alpha = img.transpose(1).getchannel("A").tobytes()
    row = math.ceil(n / 32) * 4
    mask = bytearray(row * n)
    for y in range(n):
        for x in range(n):
            if alpha[y * n + x] == 0:
                mask[y * row + x // 8] |= 0x80 >> (x % 8)
    return struct.pack("<IiiHHIIiiII", 40, n, n * 2, 1, 32, 0, len(px) + len(mask), 0, 0, 0, 0) + px + bytes(mask)


def write_ico(path: Path) -> Path:
    parts = []
    for n in SIZES:
        img = draw(n)
        if n <= 64:
            parts.append(_bmp(img))
        else:
            b = io.BytesIO()
            img.save(b, "PNG", optimize=True)
            parts.append(b.getvalue())
    head, at = struct.pack("<HHH", 0, 1, len(parts)), 6 + 16 * len(parts)
    for n, data in zip(SIZES, parts):
        head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), at)
        at += len(data)
    path.write_bytes(head + b"".join(parts))
    return path


if __name__ == "__main__":
    print(write_ico(Path(__file__).with_name("opendive.ico")))
