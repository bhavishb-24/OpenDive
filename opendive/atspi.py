"""Optional AT-SPI accessibility snapping.

If the accessibility bus is available (GNOME enables it; elsewhere set
`gsettings set org.gnome.desktop.interface toolkit-accessibility true`), a predicted
click is checked against the accessible element under it:
  * inside a small actionable element -> snap to its centre (protects tiny targets)
  * just outside one (<= SNAP_PX)      -> snap onto it
Anything slow or failing is skipped silently: this is an accuracy bonus, never a dependency.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

log = logging.getLogger("opendive.atspi")

SNAP_PX = 14
SMALL_TARGET_PX = 56
_ACTIONABLE_ROLES = {
    "push button", "toggle button", "check box", "radio button", "link", "menu item", "check menu item",
    "radio menu item", "page tab", "combo box", "entry", "password text", "spin button", "list item",
    "tree item", "table cell", "icon", "slider", "button", "text",
}


@dataclass
class Element:
    role: str
    name: str
    x: int
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def contains(self, px: int, py: int, pad: int = 0) -> bool:
        return self.x - pad <= px < self.x + self.w + pad and self.y - pad <= py < self.y + self.h + pad


def snap_point(px: int, py: int, elements: list[Element]) -> tuple[int, int, Element | None]:
    """Pure snapping policy (unit-tested)."""
    inside = [e for e in elements if e.contains(px, py) and e.w > 0 and e.h > 0]
    if inside:
        e = min(inside, key=lambda e: e.w * e.h)
        if e.w <= SMALL_TARGET_PX and e.h <= SMALL_TARGET_PX:
            return (*e.center, e)
        return px, py, e
    near = [e for e in elements if e.contains(px, py, pad=SNAP_PX) and 0 < e.w <= 400 and 0 < e.h <= 120]
    if near:
        def dist(e):
            cx = min(max(px, e.x), e.x + e.w - 1)
            cy = min(max(py, e.y), e.y + e.h - 1)
            return (cx - px) ** 2 + (cy - py) ** 2
        e = min(near, key=dist)
        return (*e.center, e)
    return px, py, None


class AccessibilitySnapper:
    def __init__(self, budget_ms: float = 60.0):
        self.budget_ms = budget_ms
        self.available = False
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi  # type: ignore

            self.Atspi = Atspi
            self.available = Atspi.get_desktop_count() > 0
            try:
                # never let one unresponsive application block a click for DBus's default 25 s
                Atspi.set_timeout(400, 2000)
            except Exception:
                pass
        except Exception as e:  # pragma: no cover - host dependent
            log.info("AT-SPI not available: %s", e)

    def elements_near(self, px: int, py: int) -> list[Element]:
        if not self.available:
            return []
        Atspi = self.Atspi
        t0 = time.monotonic()
        out: list[Element] = []
        try:
            desktop = Atspi.get_desktop(0)
            for i in range(desktop.get_child_count()):
                if (time.monotonic() - t0) * 1000 > self.budget_ms:
                    break
                app = desktop.get_child_at_index(i)
                if app is None:
                    continue
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if win is None:
                        continue
                    states = win.get_state_set()
                    if not states.contains(Atspi.StateType.SHOWING):
                        continue
                    comp = win.get_component_iface()
                    if comp is None:
                        continue
                    hit = comp.get_accessible_at_point(px, py, Atspi.CoordType.SCREEN)
                    # descend to the deepest element at the point
                    depth = 0
                    while hit is not None and depth < 30:
                        el = self._element(hit)
                        if el and el.role in _ACTIONABLE_ROLES:
                            out.append(el)
                        c = hit.get_component_iface()
                        nxt = c.get_accessible_at_point(px, py, Atspi.CoordType.SCREEN) if c else None
                        if nxt is None or nxt == hit:
                            break
                        hit, depth = nxt, depth + 1
                    # also collect actionable siblings around the point for "near miss" snapping
                    if hit is not None:
                        parent = hit.get_parent()
                        if parent is not None:
                            for k in range(min(parent.get_child_count(), 80)):
                                el = self._element(parent.get_child_at_index(k))
                                if el and el.role in _ACTIONABLE_ROLES:
                                    out.append(el)
        except Exception as e:  # pragma: no cover
            log.debug("AT-SPI query failed: %s", e)
        return out

    def _element(self, acc) -> Element | None:
        try:
            comp = acc.get_component_iface()
            if comp is None:
                return None
            ext = comp.get_extents(self.Atspi.CoordType.SCREEN)
            return Element(acc.get_role_name() or "", acc.get_name() or "", ext.x, ext.y, ext.width, ext.height)
        except Exception:
            return None

    def collect(self, budget_ms: float = 180.0, max_nodes: int = 1500) -> list:
        """All visible actionable elements of the ACTIVE window (for set-of-marks / snapping).

        Breadth-first over the accessibility tree with a time budget; returns grounding.UIElement items.
        """
        from .grounding import UIElement

        if not self.available:
            return []
        Atspi = self.Atspi
        t0 = time.monotonic()
        out: list = []
        try:
            desktop = Atspi.get_desktop(0)
            roots = []
            me = os.getpid()
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if app is None:
                    continue
                try:
                    if app.get_process_id() == me:      # our own overlay/text entry
                        continue
                except Exception:
                    pass
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if win is not None and win.get_state_set().contains(Atspi.StateType.ACTIVE):
                        roots.append(win)
            queue = list(roots)
            seen = 0
            while queue and seen < max_nodes and (time.monotonic() - t0) * 1000 < budget_ms:
                acc = queue.pop(0)
                seen += 1
                try:
                    st = acc.get_state_set()
                    if not st.contains(Atspi.StateType.SHOWING):
                        continue
                    el = self._element(acc)
                    if el and el.role in _ACTIONABLE_ROLES and el.w > 0 and el.h > 0 and el.role != "text":
                        out.append(UIElement(el.x, el.y, el.w, el.h, el.role, el.name, "atspi"))
                    n = acc.get_child_count()
                    if n > 400:      # huge tables/lists: only the first visible chunk
                        n = 400
                    for k in range(n):
                        ch = acc.get_child_at_index(k)
                        if ch is not None:
                            queue.append(ch)
                except Exception:
                    continue
        except Exception as e:  # pragma: no cover
            log.debug("AT-SPI collect failed: %s", e)
        return out

    def snap(self, px: int, py: int) -> tuple[int, int, Element | None]:
        els = self.elements_near(px, py)
        return snap_point(px, py, els) if els else (px, py, None)
