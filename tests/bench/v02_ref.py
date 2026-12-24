"""Frozen copy of the v0.2 snap_click policy (reference for the v0.3 accuracy gate). Do not edit."""
from __future__ import annotations

from opendive.grounding import SMALL_PX, SNAP_PX, SnapResult, UIElement, _children  # noqa: F401


def snap_click_v02(px: int, py: int, elements: list[UIElement], open_bg: object = None,
               path_ok: object = None) -> SnapResult:
    """Policy that never turns a correct click into a wrong one:

    * point inside an element: stay inside it (centre only for small targets, which keeps it in the same box)
    * point outside every element: move to the nearest element within SNAP_PX ONLY if
        - the point is on open background (an empty area: clicking there does nothing, so it was a miss),
        - that element is the only candidate nearby (no guessing between neighbours), and
        - nothing visible lies between the point and the element (same container, e.g. not across a divider)
    * otherwise: leave the point alone
    """
    inside = [e for e in elements if e.contains(px, py) and e.target_like()]
    if inside:
        e = min(inside, key=lambda e: e.area)
        if e.w <= SMALL_PX and e.h <= SMALL_PX and len(_children(e, elements)) < 2:
            # keep inside every other element that contained the point too (nested boxes)
            cx, cy = e.center
            if all(o.contains(cx, cy) for o in inside):
                return SnapResult(cx, cy, e, "center-small")
        return SnapResult(px, py, e, "inside")
    near = [e for e in elements if e.target_like() and e.contains(px, py, pad=SNAP_PX)]
    if not near:
        return SnapResult(px, py, None, "none")
    e = min(near, key=lambda e: e.dist2(px, py))
    # any other (non-nested) candidate within 2*SNAP_PX makes the near miss ambiguous: don't guess
    rivals = [o for o in elements if o is not e and o.target_like() and o.contains(px, py, pad=2 * SNAP_PX)
              and not (o.contains(*e.center) or e.contains(*o.center))]
    if rivals:
        return SnapResult(px, py, None, "ambiguous")
    # a box that holds several other boxes is a group (toolbar strip, row): its centre is not "the" target
    if len(_children(e, elements)) >= 2:
        return SnapResult(px, py, None, "group")
    if open_bg is not None and not open_bg(px, py):
        return SnapResult(px, py, None, "not-background")
    ex = int(min(max(px, e.x), e.x + e.w - 1))
    ey = int(min(max(py, e.y), e.y + e.h - 1))
    if path_ok is not None and not path_ok(px, py, ex, ey):
        return SnapResult(px, py, None, "blocked")
    if path_ok is not None and (ex, ey) != (px, py):
        # look the other way too: an (undetected) control right behind the point means we can't tell
        # which of the two was meant
        dx, dy = px - ex, py - ey
        L = max(1.0, (dx * dx + dy * dy) ** 0.5)
        bx, by = int(round(px + dx / L * 2 * SNAP_PX)), int(round(py + dy / L * 2 * SNAP_PX))
        if not path_ok(px, py, bx, by):
            return SnapResult(px, py, None, "squeezed")
    cx, cy = e.center
    return SnapResult(cx, cy, e, "near-miss")


