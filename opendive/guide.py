"""Guide mode: point, explain and draw without clicking (Skydive-style).

Function tools offered to the action model next to the computer tool:
  point_to        animated Ember pointer + pulsing ring around the target
  show_bubble     Skydive-style black rounded pill with white bold text (emoji OK)
  draw_shape      circle | rectangle | underline | arrow | freehand | check | strike
  write_text      handwriting-style text (Caveat, OFL)
  move_annotation / remove_annotation   edit what is on screen (clear_annotations clears all)

Targets can be a numbered element mark (`element`, from the set-of-marks grounding layer) or
screenshot coordinates. Either way the annotation is anchored to the element's real bounds
(AT-SPI / OCR / contour box) when one is known. Annotations are drawn on the click-through
overlay, animate in (stroke draw-on, fade/scale) and fade out after `guide_timeout_s` unless pinned.
"""
from __future__ import annotations

import math
import time
from typing import Callable

from .annotations import Annotation
from .wording import casual

_INT_OR_NULL = {"type": ["integer", "null"]}
_STR_OR_NULL = {"type": ["string", "null"]}


def _fn(name: str, desc: str, props: dict) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": desc,
        "parameters": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False},
        "strict": True,
    }


_TARGET = {
    "element": {"type": ["integer", "null"], "description": "Number of a marked element on the latest screenshot, or null"},
    "x": {"type": ["integer", "null"], "description": "Screenshot x (used when element is null)"},
    "y": {"type": ["integer", "null"], "description": "Screenshot y (used when element is null)"},
}
_PIN = {"pinned": {"type": "boolean", "description": "true = keep until cleared; false = fade out after a few seconds"}}

GUIDE_TOOLS: list[dict] = [
    _fn("point_to", "GUIDE: point at something on the user's screen WITHOUT clicking it: an animated pointer and a "
        "pulsing ring around the target, with an optional short label bubble. Use for 'where is X' / 'show me X'.",
        {**_TARGET, "label": {"type": ["string", "null"], "description": "Optional short caption (<= 60 chars)"}, **_PIN}),
    _fn("show_bubble", "GUIDE: show a large black rounded text bubble with white bold text (casual, lowercase, no emoji) near a target or "
        "at the top centre of the screen. Keep it under 90 characters.",
        {"text": {"type": "string"}, **_TARGET,
         "placement": {"type": "string", "enum": ["near", "center", "top"]}, **_PIN}),
    _fn("draw_shape", "GUIDE: draw on the screen without clicking. shape: circle/rectangle (around element or box "
        "x1,y1-x2,y2), underline (under element or x1..x2 at y1), strike (through element or x1..x2 at y1), arrow (from "
        "x1,y1 to element or x2,y2), check (checkmark at element or x1,y1), freehand (points).",
        {"shape": {"type": "string", "enum": ["circle", "rectangle", "underline", "arrow", "freehand", "check", "strike"]},
         "element": _TARGET["element"], "x1": _INT_OR_NULL, "y1": _INT_OR_NULL, "x2": _INT_OR_NULL, "y2": _INT_OR_NULL,
         "points": {"type": ["array", "null"], "items": {"type": "array", "items": {"type": "integer"}}},
         **_PIN}),
    _fn("write_text", "GUIDE: write short handwriting-style text on the screen at (x, y) (baseline start, screenshot "
        "coordinates), e.g. a note next to a field.",
        {"text": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"}, **_PIN}),
    _fn("move_annotation", "Move an annotation you created (by its id) so it is centred on a new target.",
        {"id": {"type": "string"}, **_TARGET}),
    _fn("remove_annotation", "Remove one annotation you created, by its id.", {"id": {"type": "string"}}),
]
GUIDE_TOOL_NAMES = {t["name"] for t in GUIDE_TOOLS}

ToScreen = Callable[[float, float], tuple[int, int]]
Box = tuple[float, float, float, float]


class GuideError(ValueError):
    pass


def resolve_target(args: dict, to_screen: ToScreen, element_box: Callable[[int], Box | None],
                   box_at: Callable[[int, int], Box | None] | None = None,
                   xk: str = "x", yk: str = "y") -> tuple[tuple[float, float], Box | None]:
    """element id or model x,y -> (screen point, anchor box or None)."""
    el = args.get("element")
    if el is not None:
        b = element_box(int(el))
        if b is None:
            raise GuideError(f"element {el} is not marked on the latest screenshot; use x,y instead")
        return (b[0] + b[2] / 2, b[1] + b[3] / 2), b
    x, y = args.get(xk), args.get(yk)
    if x is None or y is None:
        raise GuideError("give an element number or x and y")
    sx, sy = to_screen(x, y)
    b = box_at(sx, sy) if box_at else None
    return (sx, sy), b


def annotation_from_guide_call(name: str, args: dict, to_screen: ToScreen, element_box: Callable[[int], Box | None],
                               box_at: Callable[[int, int], Box | None] | None = None,
                               timeout_s: float = 8.0) -> Annotation:
    pinned = bool(args.get("pinned"))
    dur = 0.0 if pinned else float(timeout_s)
    if name == "point_to":
        pt, box = resolve_target(args, to_screen, element_box, box_at)
        return Annotation("pointer", [pt], text=casual(str(args.get("label") or ""))[:80], duration=dur, pinned=pinned,
                          bounds=box, draw_ms=520)
    if name == "show_bubble":
        placement = args.get("placement") or "near"
        pt, box = (None, None)
        if placement == "near":
            try:
                pt, box = resolve_target(args, to_screen, element_box, box_at)
            except GuideError:
                placement = "top"
        return Annotation("bubble", [pt] if pt else [], text=casual(str(args.get("text", "")))[:200], duration=dur,
                          pinned=pinned, bounds=box, placement=placement, draw_ms=220)
    if name == "write_text":
        sx, sy = to_screen(args["x"], args["y"])
        text = str(args.get("text", ""))[:80]
        return Annotation("hand", [(sx, sy)], text=text, duration=dur, pinned=pinned,
                          draw_ms=min(2200.0, 260 + 70.0 * len(text)))
    if name == "draw_shape":
        shape = args.get("shape")
        box = None
        if args.get("element") is not None:
            box = element_box(int(args["element"]))
            if box is None:
                raise GuideError(f"element {args['element']} is not marked on the latest screenshot")

        def p(xk, yk):
            if args.get(xk) is None or args.get(yk) is None:
                raise GuideError(f"{shape} needs {xk},{yk} (or an element)")
            return to_screen(args[xk], args[yk])

        if shape in ("circle", "rectangle"):
            if box is None:
                (x1, y1), (x2, y2) = p("x1", "y1"), p("x2", "y2")
                box = (min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
            kind = "circle" if shape == "circle" else "rect"
            cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
            return Annotation(kind, [(cx, cy)], radius=max(box[2], box[3]) / 2, duration=dur, pinned=pinned,
                              bounds=box, draw_ms=480)
        if shape in ("underline", "strike"):
            if box is not None:
                y = box[1] + box[3] + 3 if shape == "underline" else box[1] + box[3] / 2
                a, b = (box[0] - 2, y), (box[0] + box[2] + 2, y)
            else:
                (x1, y1) = p("x1", "y1")
                x2 = to_screen(args["x2"], args["y1"])[0] if args.get("x2") is not None else x1 + 80
                a, b = (x1, y1), (x2, y1)
            return Annotation("underline" if shape == "underline" else "strike", [a, b], duration=dur, pinned=pinned,
                              bounds=box, draw_ms=360)
        if shape == "arrow":
            start = p("x1", "y1")
            if box is not None:
                end = _edge_point(start, box)
            else:
                end = p("x2", "y2")
            return Annotation("arrow", [start, end], duration=dur, pinned=pinned, bounds=box, draw_ms=420)
        if shape == "check":
            pt = (box[0] + box[2] / 2, box[1] + box[3] / 2) if box else p("x1", "y1")
            return Annotation("check", [pt], radius=max(14.0, min(28.0, (box[3] if box else 24) * 0.8)), duration=dur,
                              pinned=pinned, bounds=box, draw_ms=320)
        if shape == "freehand":
            pts = [to_screen(q[0], q[1]) for q in (args.get("points") or []) if len(q) >= 2]
            if len(pts) < 2:
                raise GuideError("freehand needs at least two points")
            return Annotation("ink", pts, duration=dur, pinned=pinned, draw_ms=min(1500.0, 40.0 * len(pts) + 300))
        raise GuideError(f"unknown shape {shape}")
    raise GuideError(f"unknown guide tool {name}")


def _edge_point(start, box, gap: float = 6.0):
    """Point just outside the box edge on the line from start to the box centre."""
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    dx, dy = start[0] - cx, start[1] - cy
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    tx = (box[2] / 2 + gap) / abs(ux) if abs(ux) > 1e-6 else 1e9
    ty = (box[3] / 2 + gap) / abs(uy) if abs(uy) > 1e-6 else 1e9
    t = min(tx, ty, L)
    return cx + ux * t, cy + uy * t


# --------------------------------------------------------------------------- painting (skia)

def bubble_rect(a: Annotation, screen: tuple[float, float, float, float], size: float = 18.0):
    """Top-left + size of a guide bubble, kept on screen."""
    from . import skin

    lines, w, h, _ = skin.bubble_size(a.text, size, "bold")
    sx, sy, sw, sh = screen
    if a.placement == "center" or (a.placement != "top" and not a.points):
        x, y = sx + (sw - w) / 2, sy + sh * 0.40 - h / 2
    elif a.placement == "top":
        x, y = sx + (sw - w) / 2, sy + 200       # below the cluster and its reply bubbles
    else:
        px, py = a.points[0]
        bx, by, bw, bh = a.bounds if a.bounds else (px - 12, py - 12, 24, 24)
        x = px - w / 2
        y = by + bh + 14                          # below the target ...
        if y + h > sy + sh - 8:
            y = by - h - 14                      # ... or above when there is no room
    x = max(sx + 8, min(x, sx + sw - w - 8))
    y = max(sy + 8, min(y, sy + sh - h - 8))
    return x, y, w, h


def annotation_bounds(a: Annotation, screen) -> tuple[float, float, float, float]:
    """Logical rect an annotation's sprite covers (generous, includes glow/animation)."""
    from . import skin

    if a.kind in ("bubble", "text"):
        x, y, w, h = bubble_rect(a, screen) if a.kind == "bubble" else _text_bubble_rect(a, screen)
        return x - 26, y - 26, w + 52, h + 52
    if a.kind == "hand":
        x, y = a.points[0]
        w = skin.measure(a.text, 30.0, "hand")
        return x - 16, y - 46, w + 40, 70
    pts = list(a.points)
    if a.bounds:
        bx, by, bw, bh = a.bounds
        pts += [(bx, by), (bx + bw, by + bh)]
    if a.kind in ("circle",):
        cx, cy = a.points[0]
        rx, ry = _ellipse_radii(a)
        pts += [(cx - rx * 1.2, cy - ry * 1.2), (cx + rx * 1.2, cy + ry * 1.2)]
    if a.kind == "check":
        cx, cy = a.points[0]
        r = a.radius
        pts += [(cx - r, cy - r), (cx + r, cy + r)]
    pad = 30.0
    if a.kind == "pointer":
        pad = 70.0
        if a.text:
            x, y, w, h = _pointer_label_rect(a, screen)
            pts += [(x, y), (x + w, y + h)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs) - pad, min(ys) - pad, max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad


def _ellipse_radii(a: Annotation):
    if a.bounds:
        return max(14.0, a.bounds[2] / 2 * 1.22 + 6), max(12.0, a.bounds[3] / 2 * 1.35 + 6)
    return a.radius * 1.08, a.radius


def _text_bubble_rect(a: Annotation, screen):
    from . import skin

    lines, w, h, _ = skin.bubble_size(a.text, 16.0, "bold", 460)
    px, py = a.points[0]
    x, y = px + 14, py - h - 12
    sx, sy, sw, sh = screen
    return max(sx + 8, min(x, sx + sw - w - 8)), max(sy + 8, y), w, h


def _pointer_label_rect(a: Annotation, screen):
    from . import skin

    lines, w, h, _ = skin.bubble_size(a.text, 15.0, "bold", 360)
    px, py = a.points[0]
    bx, by, bw, bh = a.bounds if a.bounds else (px - 14, py - 14, 28, 28)
    x, y = px - w / 2, by + bh + 34
    sx, sy, sw, sh = screen
    if y + h > sy + sh - 8:
        y = by - h - 40
    return max(sx + 8, min(x, sx + sw - w - 8)), y, w, h


def is_static(a: Annotation, now: float) -> bool:
    """True when nothing about the annotation changes over time (sprite can be cached)."""
    if a.kind == "pointer":
        return False
    if a.progress(now) < 1.0:
        return False
    if not (a.pinned or a.duration <= 0) and now > a.created + a.duration - 0.05:
        return False
    return now - a.created > 0.3


def paint_annotation(cv, a: Annotation, accent: str, now: float, screen) -> None:
    from . import skin

    alpha = a.opacity(now)
    if alpha <= 0:
        return
    t = a.progress(now)
    e = 1 - (1 - t) ** 3
    if a.kind == "bubble":
        x, y, w, h = bubble_rect(a, screen)
        fin = min(1.0, (now - a.created) / 0.2)
        skin.paint_bubble(cv, x, y - 6 * (1 - fin), a.text, 18.0, "bold", alpha * (1 - (1 - fin) ** 3),
                          0.93 + 0.07 * (1 - (1 - fin) ** 3))
        return
    if a.kind == "text":                       # v0.1 show_text -> compact Skydive bubble near the point
        x, y, w, h = _text_bubble_rect(a, screen)
        fin = min(1.0, (now - a.created) / 0.2)
        skin.paint_bubble(cv, x, y, a.text, 16.0, "bold", alpha * fin, 0.94 + 0.06 * fin, 460)
        return
    if a.kind == "hand":
        x, y = a.points[0]
        skin.paint_handwriting(cv, x, y, a.text, accent, 30.0, alpha, t)
        return
    if a.kind == "pointer":
        _paint_pointer_ann(cv, a, accent, now, alpha, screen)
        return
    if a.kind == "circle":
        cx, cy = a.points[0]
        rx, ry = _ellipse_radii(a)
        skin.ember_stroke(cv, skin.hand_ellipse(cx, cy, rx, ry, seed=hash(a.id) % 7), accent, alpha, progress=e)
        return
    if a.kind == "rect":
        bx, by, bw, bh = a.bounds
        import skia

        pad = 5
        rr = skin.rrect(bx - pad, by - pad, bw + 2 * pad, bh + 2 * pad, 8)
        cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=skin.C(skin.hex_rgb(accent), 0.12 * alpha * e)))
        path = skia.Path()
        path.addRRect(rr)
        skin.ember_stroke(cv, path, accent, alpha, width=2.8, progress=e)
        return
    if a.kind in ("underline", "strike"):
        (x1, y1), (x2, y2) = a.points[0], a.points[-1]
        skin.ember_stroke(cv, skin.hand_line(x1, y1, x2, y2, wave=1.0 if a.kind == "underline" else 0.6), accent,
                          alpha, progress=e)
        return
    if a.kind == "arrow":
        (x1, y1), (x2, y2) = a.points[0], a.points[-1]
        skin.ember_stroke(cv, skin.hand_arrow(x1, y1, x2, y2), accent, alpha, progress=e)
        return
    if a.kind == "check":
        cx, cy = a.points[0]
        skin.ember_stroke(cv, skin.check_path(cx, cy, a.radius * 1.6), accent, alpha, width=4.0, progress=e)
        return
    if a.kind == "ink":
        skin.ember_stroke(cv, skin.smooth_path(a.points), accent, alpha, progress=e)
        return


def _paint_pointer_ann(cv, a: Annotation, accent: str, now: float, alpha: float, screen) -> None:
    from . import skin

    px, py = a.points[0]
    box = a.bounds if a.bounds else (px - 16, py - 16, 32, 32)
    age = now - a.created
    # glide in from below-right with a soft spring, then hover gently
    k = min(1.0, age / 0.52)
    sp = 1 - (1 - k) ** 3 if k < 1 else 1.0
    bob = 2.5 * math.sin(age * 2 * math.pi / 1.4) if k >= 1 else 0.0
    bx, by, bw, bh = box
    tip_x = bx + bw * 0.62 + 4
    tip_y = by + bh + 2
    off = (1 - sp) * 70
    tx, ty = tip_x + off * 0.7 + bob * 0.5, tip_y + off * 0.7 + bob
    ring_in = min(1.0, max(0.0, (age - 0.25) / 0.3))
    pulse = 0.5 + 0.5 * math.sin(age * 2 * math.pi / 1.4)
    ripple = ((age - 0.4) % 1.6) / 1.0 if age > 0.4 else -1.0
    if ripple > 1.0:
        ripple = -1.0
    skin.paint_ring(cv, bx, by, bw, bh, accent, alpha * ring_in, pulse, ripple)
    skin.paint_pointer(cv, tx, ty, accent, alpha * min(1.0, age / 0.15), size=26, angle=-2.25)
    if a.text:
        x, y, w, h = _pointer_label_rect(a, screen)
        fin = min(1.0, max(0.0, (age - 0.3) / 0.2))
        skin.paint_bubble(cv, x, y, a.text, 15.0, "bold", alpha * fin, 0.94 + 0.06 * fin, 360)


def annotation_sprite(a: Annotation, accent: str, now: float, scale: float, screen):
    from . import skin

    x, y, w, h = annotation_bounds(a, screen)
    return skin.render_sprite(x, y, w, h, scale, lambda cv: paint_annotation(cv, a, accent, now, screen))
