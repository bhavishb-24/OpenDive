"""App icon (v0.3): the REAL overlay orb rendered with skia (same glassy Ember look, glow and highlights as the
overlay), written as hicolor PNGs plus an SVG that embeds the 512 px render. Without skia, the v0.2 flat
procedural icon is used."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from .orb import LOBES, app_icon_rgba


def _orb_outline(n: int = 180, R: float = 1.0) -> list[tuple[float, float]]:
    """Boundary of the scalloped cloud (same SDF as orb.py, t=0) by bisection along rays."""

    def sdf(x, y):
        d = math.hypot(x, y) - 0.60 * R
        for i in range(LOBES):
            ang = i * 2 * math.pi / LOBES - math.pi / 2
            wob = 0.025 * math.sin(i * 1.7)
            cx, cy = (0.56 + wob) * R * math.cos(ang), (0.56 + wob) * R * math.sin(ang)
            b = math.hypot(x - cx, y - cy) - 0.40 * R
            k = 0.10 * R
            h = min(max(0.5 + 0.5 * (b - d) / k, 0.0), 1.0)
            d = b * (1 - h) + d * h - k * h * (1 - h)
        return d

    pts = []
    for j in range(n):
        th = 2 * math.pi * j / n
        lo, hi = 0.0, 2.0 * R
        for _ in range(40):
            mid = (lo + hi) / 2
            if sdf(mid * math.cos(th), mid * math.sin(th)) < 0:
                lo = mid
            else:
                hi = mid
        pts.append((lo * math.cos(th), lo * math.sin(th)))
    return pts


def make_svg(accent: str = "#FF6B4A") -> str:
    S, C, R = 512, 256.0, 150.0
    outline = _orb_outline(R=R)
    path = "M " + " L ".join(f"{C + x:.1f},{C + y:.1f}" for x, y in outline) + " Z"
    a, b, c = (-0.215, -0.245), (0.265, -0.045), (0.012, 0.285)
    tri = " ".join(f"{C + p[0] * R:.1f},{C + p[1] * R:.1f}" for p in (a, b, c))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{S}" height="{S}" viewBox="0 0 {S} {S}">
  <defs>
    <linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#FBFAFB"/><stop offset="1" stop-color="#EFEDEF"/>
    </linearGradient>
    <radialGradient id="core" cx="50%" cy="52%" r="55%">
      <stop offset="0" stop-color="#FF4E30"/><stop offset="0.55" stop-color="{accent}"/>
      <stop offset="0.85" stop-color="#FFA48F"/><stop offset="1" stop-color="#FFE9E4"/>
    </radialGradient>
    <filter id="glow" x="-40%" y="-40%" width="180%" height="180%"><feGaussianBlur stdDeviation="16"/></filter>
    <filter id="shadow" x="-20%" y="-20%" width="140%" height="140%"><feDropShadow dx="0" dy="6" stdDeviation="10" flood-opacity="0.18"/></filter>
  </defs>
  <rect x="36" y="36" width="440" height="440" rx="100" fill="url(#tile)" filter="url(#shadow)"/>
  <path d="{path}" fill="{accent}" opacity="0.55" filter="url(#glow)"/>
  <path d="{path}" fill="url(#core)"/>
  <path d="{path}" fill="none" stroke="#FFFFFF" stroke-opacity="0.85" stroke-width="3"/>
  <ellipse cx="{C - 0.30 * R:.1f}" cy="{C - 0.46 * R:.1f}" rx="{0.30 * R:.1f}" ry="{0.13 * R:.1f}" fill="#FFFFFF" opacity="0.35"/>
  <polygon points="{tri}" fill="#2B2B30" stroke="#2B2B30" stroke-width="{0.14 * R:.1f}" stroke-linejoin="round"/>
</svg>
"""


def skia_orb_rgba(size: int = 512, accent: str = "#FF6B4A", tight: bool = False) -> np.ndarray:
    """The overlay orb (steady 'Listening' look, incl. its Ember glow) as straight-alpha RGBA."""
    from . import skin
    from .scene import MOTION, ORB_R, ORB_SURFACE

    m = MOTION["listening"]
    st = skin.OrbStyle(breathe=1.0 + m.breathe_amp, glow=m.glow, core_heat=0.0, rot=0.35, wobble=0.0, shimmer=0.0,
                       hot_angle=0.0, hot_offset=m.hot_offset, saturation=1.0, opacity=1.0, t=0.0)
    box = ORB_SURFACE * (0.66 if tight else 0.78)    # fill the icon like a dock icon; small sizes trim more glow
    scale = size / box
    sp = skin.render_sprite(0, 0, box, box, scale, lambda cv: skin.paint_orb(cv, box / 2, box / 2 - 1.0, ORB_R, accent, st))
    bgra = sp.data[:size, :size].astype(np.float32)
    a = bgra[..., 3:4] / 255.0
    rgb = np.where(a > 0, bgra[..., 2::-1] / np.maximum(a, 1e-6), 0)      # un-premultiply
    out = np.concatenate([np.clip(rgb, 0, 255), bgra[..., 3:4]], axis=2).astype(np.uint8)
    if out.shape[0] != size or out.shape[1] != size:
        pad = np.zeros((size, size, 4), np.uint8)
        pad[:out.shape[0], :out.shape[1]] = out
        out = pad
    return out


def write_ico(path: Path, accent: str = "#FF6B4A") -> Path:
    """Windows icon (window, tray, shortcuts) from the real overlay orb."""
    from PIL import Image

    img = Image.fromarray(skia_orb_rgba(256, accent, tight=True), "RGBA")
    img.save(path, format="ICO", sizes=[(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
    return path


def write_icons(out_dir: Path, accent: str = "#FF6B4A") -> list[Path]:
    from PIL import Image

    from . import skin

    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    if skin.available():
        import base64
        import io

        big = Image.fromarray(skia_orb_rgba(512, accent), "RGBA")
        small = Image.fromarray(skia_orb_rgba(256, accent, tight=True), "RGBA")
        for size in (512, 256, 128, 64, 48, 32, 24, 22, 16):
            p = out_dir / f"opendive-{size}.png"
            if size == 512:
                big.save(p)
            elif size >= 128:
                big.resize((size, size), Image.LANCZOS).save(p)
            else:
                small.resize((size, size), Image.LANCZOS).save(p)
            written.append(p)
        buf = io.BytesIO()
        big.save(buf, format="PNG", optimize=True)
        svg = out_dir / "opendive.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                       'width="512" height="512" viewBox="0 0 512 512">\n  <!-- rendered from the overlay orb '
                       '(opendive/skin.py paint_orb) -->\n  <image width="512" height="512" xlink:href="data:image/png;'
                       'base64,' + base64.b64encode(buf.getvalue()).decode() + '"/>\n</svg>\n')
        written.append(svg)
        return written
    big = Image.fromarray(app_icon_rgba(512, accent), "RGBA")
    for size in (512, 256, 128, 64, 48, 32):
        p = out_dir / f"opendive-{size}.png"
        (big if size == 512 else big.resize((size, size), Image.LANCZOS)).save(p)
        written.append(p)
    svg = out_dir / "opendive.svg"
    svg.write_text(make_svg(accent))
    written.append(svg)
    return written


if __name__ == "__main__":  # python -m opendive.icon assets/
    import sys

    for p in write_icons(Path(sys.argv[1] if len(sys.argv) > 1 else "assets")):
        print(p)
