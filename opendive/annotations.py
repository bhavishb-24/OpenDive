"""On-screen annotations (Skydive-style): text bubbles, circles, underlines, arrows, ink.

The action model calls these as function tools. Coordinates arrive in MODEL space and
are converted to SCREEN space by the engine before they are stored here. The overlay
(overlay.py) renders the list on its click-through layer every frame, in the accent colour.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

# --------------------------------------------------------------------------- tool schemas

_PT = {"type": "integer"}


def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": desc,
        "parameters": {"type": "object", "properties": props, "required": required, "additionalProperties": False},
        "strict": True,
    }


ANNOTATION_TOOLS: list[dict] = [
    _fn("show_text", "Show a short text bubble on the user's screen near (x, y) in screenshot coordinates. "
        "Use it to point things out or answer visually. Keep text under 120 characters.",
        {"text": {"type": "string"}, "x": _PT, "y": _PT, "seconds": {"type": "number", "description": "How long to show it; 0 = until cleared"}},
        ["text", "x", "y", "seconds"]),
    _fn("draw_circle", "Draw a hand-drawn style circle around something on screen (screenshot coordinates).",
        {"x": _PT, "y": _PT, "radius": _PT, "seconds": {"type": "number"}}, ["x", "y", "radius", "seconds"]),
    _fn("draw_underline", "Underline something on screen from (x1, y) to (x2, y) in screenshot coordinates.",
        {"x1": _PT, "x2": _PT, "y": _PT, "seconds": {"type": "number"}}, ["x1", "x2", "y", "seconds"]),
    _fn("draw_arrow", "Draw an arrow from (x1, y1) pointing at (x2, y2) in screenshot coordinates.",
        {"x1": _PT, "y1": _PT, "x2": _PT, "y2": _PT, "seconds": {"type": "number"}}, ["x1", "y1", "x2", "y2", "seconds"]),
    _fn("draw_freehand", "Draw a freehand ink stroke through the given points (screenshot coordinates).",
        {"points": {"type": "array", "items": {"type": "array", "items": _PT, "description": "[x, y]"}},
         "seconds": {"type": "number"}}, ["points", "seconds"]),
    _fn("clear_annotations", "Remove all text bubbles and drawings from the screen.", {}, []),
]
ANNOTATION_TOOL_NAMES = {t["name"] for t in ANNOTATION_TOOLS}


# --------------------------------------------------------------------------- model

_ids = iter(range(1, 1 << 30))


@dataclass
class Annotation:
    # v0.1 kinds: text | circle | underline | arrow | ink
    # v0.2 guide kinds: pointer | bubble | rect | check | strike | hand
    kind: str
    points: list[tuple[float, float]]  # screen coordinates
    text: str = ""
    radius: float = 0.0
    created: float = field(default_factory=time.monotonic)
    duration: float = 6.0             # seconds; 0 = sticky
    draw_ms: float = 380.0            # stroke "drawing on" animation time
    id: str = field(default_factory=lambda: f"a{next(_ids)}")
    pinned: bool = False              # stays until cleared (or Stop)
    bounds: tuple[float, float, float, float] | None = None   # target element box (x, y, w, h), screen px
    placement: str = "near"           # bubbles: near | center | top

    def alive(self, now: float) -> bool:
        return self.pinned or self.duration <= 0 or now - self.created < self.duration + 0.35

    def progress(self, now: float) -> float:
        return max(0.0, min(1.0, (now - self.created) * 1000.0 / self.draw_ms))

    def opacity(self, now: float) -> float:
        if self.pinned or self.duration <= 0:
            return 1.0
        left = self.created + self.duration - now
        return 1.0 if left > 0 else max(0.0, 1.0 + left / 0.35)


class AnnotationLayer:
    """Thread-safe list the engine writes and the overlay reads."""

    def __init__(self, on_change: Callable[[], None] | None = None):
        self._items: list[Annotation] = []
        self._lock = threading.Lock()
        self.on_change = on_change

    def add(self, a: Annotation) -> None:
        with self._lock:
            self._items.append(a)
            if len(self._items) > 64:
                self._items = self._items[-64:]
        if self.on_change:
            self.on_change()

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
        if self.on_change:
            self.on_change()

    def remove(self, ann_id: str) -> bool:
        with self._lock:
            n = len(self._items)
            self._items = [a for a in self._items if a.id != ann_id]
            changed = len(self._items) != n
        if changed and self.on_change:
            self.on_change()
        return changed

    def get(self, ann_id: str) -> Annotation | None:
        with self._lock:
            for a in self._items:
                if a.id == ann_id:
                    return a
        return None

    def move(self, ann_id: str, dx: float, dy: float) -> bool:
        """Shift an annotation (and its anchor box) by (dx, dy) screen px."""
        with self._lock:
            for a in self._items:
                if a.id == ann_id:
                    a.points = [(x + dx, y + dy) for x, y in a.points]
                    if a.bounds:
                        bx, by, bw, bh = a.bounds
                        a.bounds = (bx + dx, by + dy, bw, bh)
                    a.created = min(a.created, time.monotonic() - a.draw_ms / 1000.0)   # no re-draw-on
                    break
            else:
                return False
        if self.on_change:
            self.on_change()
        return True

    def snapshot(self) -> list[Annotation]:
        now = time.monotonic()
        with self._lock:
            self._items = [a for a in self._items if a.alive(now)]
            return list(self._items)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


def annotation_from_call(name: str, args: dict, to_screen: Callable[[float, float], tuple[int, int]]) -> Annotation | None:
    """Build an Annotation from a tool call. Returns None for clear_annotations."""
    secs = float(args.get("seconds", 6) or 0)
    if name == "show_text":
        return Annotation("text", [to_screen(args["x"], args["y"])], text=str(args["text"])[:280], duration=secs)
    if name == "draw_circle":
        cx, cy = to_screen(args["x"], args["y"])
        ex, _ = to_screen(args["x"] + args["radius"], args["y"])
        return Annotation("circle", [(cx, cy)], radius=max(6.0, abs(ex - cx)), duration=secs)
    if name == "draw_underline":
        return Annotation("underline", [to_screen(args["x1"], args["y"]), to_screen(args["x2"], args["y"])], duration=secs)
    if name == "draw_arrow":
        return Annotation("arrow", [to_screen(args["x1"], args["y1"]), to_screen(args["x2"], args["y2"])], duration=secs)
    if name == "draw_freehand":
        pts = [to_screen(p[0], p[1]) for p in args.get("points", []) if len(p) >= 2]
        if len(pts) < 2:
            return None
        return Annotation("ink", pts, duration=secs, draw_ms=min(1500.0, 40.0 * len(pts) + 300))
    if name == "clear_annotations":
        return None
    raise ValueError(f"unknown annotation tool {name}")


# --------------------------------------------------------------------------- rendering (cairo)

def hex_to_rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


def _partial_polyline(pts, t):
    """Return the prefix of a polyline covering fraction t of its length."""
    if t >= 1 or len(pts) < 2:
        return list(pts)
    segs = [math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    total = sum(segs) or 1.0
    want = total * t
    out = [pts[0]]
    for i, s in enumerate(segs):
        if want <= s:
            f = want / s if s else 0
            a, b = pts[i], pts[i + 1]
            out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
            return out
        out.append(pts[i + 1])
        want -= s
    return out


def _circle_points(cx, cy, r, n=72):
    # slightly hand-drawn: overshoot 8% and wobble the radius
    pts = []
    for i in range(n + 1):
        a = -math.pi * 0.6 + (2 * math.pi * 1.08) * i / n
        rr = r * (1.0 + 0.035 * math.sin(a * 3.0 + 0.7))
        pts.append((cx + rr * math.cos(a) * 1.08, cy + rr * math.sin(a)))
    return pts


def render_annotations(cr, items: list[Annotation], accent: str, now: float | None = None) -> None:
    """Draw annotations with a cairo context (screen coordinates, overlay origin = 0,0)."""
    import cairo  # imported lazily: tests that never draw do not need pycairo

    now = time.monotonic() if now is None else now
    r, g, b = hex_to_rgb(accent)
    for a in items:
        alpha = a.opacity(now)
        if alpha <= 0:
            continue
        t = a.progress(now)
        cr.save()
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        if a.kind in ("text", "bubble", "hand") and a.points:
            _draw_bubble(cr, a, alpha, (r, g, b))
        elif a.kind in ("bubble",):
            pass
        else:
            if a.kind == "circle":
                pts = _partial_polyline(_circle_points(a.points[0][0], a.points[0][1], a.radius), t)
            elif a.kind == "rect" and a.bounds:
                bx, by, bw, bh = a.bounds
                pts = _partial_polyline([(bx - 4, by - 4), (bx + bw + 4, by - 4), (bx + bw + 4, by + bh + 4),
                                         (bx - 4, by + bh + 4), (bx - 4, by - 4)], t)
            elif a.kind == "pointer":
                cx, cy = a.points[0]
                pts = _partial_polyline(_circle_points(cx, cy, 20), t)
            elif a.kind == "check":
                cx, cy = a.points[0]
                rr = a.radius
                pts = _partial_polyline([(cx - rr * 0.5, cy), (cx - rr * 0.1, cy + rr * 0.4), (cx + rr * 0.6, cy - rr * 0.5)], t)
            elif a.kind in ("underline", "arrow", "ink", "strike"):
                pts = _partial_polyline(a.points, t)
            else:
                pts = a.points
            # soft glow pass, then the stroke
            for width, a_mul in ((11.0, 0.18), (4.5, 1.0)):
                cr.set_source_rgba(r, g, b, alpha * a_mul)
                cr.set_line_width(width)
                cr.move_to(*pts[0])
                for p in pts[1:]:
                    cr.line_to(*p)
                cr.stroke()
            if a.kind == "arrow" and t >= 1.0:
                (x1, y1), (x2, y2) = a.points[0], a.points[-1]
                ang = math.atan2(y2 - y1, x2 - x1)
                L = 18
                cr.set_source_rgba(r, g, b, alpha)
                cr.set_line_width(4.5)
                for s in (-1, 1):
                    cr.move_to(x2, y2)
                    cr.line_to(x2 - L * math.cos(ang + s * 0.5), y2 - L * math.sin(ang + s * 0.5))
                cr.stroke()
        cr.restore()


def _draw_bubble(cr, a: Annotation, alpha: float, rgb) -> None:
    x, y = a.points[0]
    cr.select_font_face("Sans", 0, 1)
    cr.set_font_size(17)
    lines = _wrap(a.text, 38)
    widths = [cr.text_extents(line).x_advance for line in lines]
    w = max(widths or [0]) + 28
    h = 24 * len(lines) + 18
    bx, by = x + 14, y - h - 10
    # keep on screen-ish (overlay will clip anyway)
    bx, by = max(8, bx), max(8, by)
    rad = 14
    cr.new_sub_path()
    cr.arc(bx + w - rad, by + rad, rad, -math.pi / 2, 0)
    cr.arc(bx + w - rad, by + h - rad, rad, 0, math.pi / 2)
    cr.arc(bx + rad, by + h - rad, rad, math.pi / 2, math.pi)
    cr.arc(bx + rad, by + rad, rad, math.pi, 1.5 * math.pi)
    cr.close_path()
    cr.set_source_rgba(*rgb, 0.96 * alpha)
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.35 * alpha)
    cr.set_line_width(1.2)
    cr.stroke()
    # little tail toward the point
    cr.move_to(bx + 10, by + h - 2)
    cr.line_to(x, y)
    cr.line_to(bx + 26, by + h - 2)
    cr.close_path()
    cr.set_source_rgba(*rgb, 0.96 * alpha)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, alpha)
    for i, line in enumerate(lines):
        cr.move_to(bx + 14, by + 28 + 24 * i)
        cr.show_text(line)


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return lines[:6] or [""]
