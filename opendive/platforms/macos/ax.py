"""Clickable elements from the macOS Accessibility API (same interface as atspi.AccessibilitySnapper)."""
from __future__ import annotations

import logging
import os
import time
from collections import deque

from ...atspi import Element, snap_point
from .frameworks import load_frameworks

log = logging.getLogger("opendive.macos.ax")

ROLES = {
    "AXButton": "button", "AXMenuButton": "menu button", "AXPopUpButton": "pop-up menu", "AXCheckBox": "check box",
    "AXRadioButton": "radio button", "AXLink": "link", "AXTextField": "text field", "AXTextArea": "text area",
    "AXSearchField": "search field", "AXComboBox": "combo box", "AXSlider": "slider", "AXMenuItem": "menu item",
    "AXMenuBarItem": "menu bar item", "AXDisclosureTriangle": "disclosure", "AXIncrementor": "stepper",
    "AXSwitch": "switch", "AXColorWell": "color", "AXCell": "cell", "AXRow": "row", "AXImage": "image",
    "AXStaticText": "text", "AXDockItem": "dock item",
}
_NEEDS_NAME = {"AXImage", "AXStaticText", "AXCell", "AXRow"}
_SKIP_CHILDREN = {"AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXStaticText", "AXImage",
                  "AXTextArea", "AXTextField", "AXSlider"}
_ATTRS = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXPosition", "AXSize", "AXChildren", "AXVisibleChildren",
          "AXValue", "AXHidden", "AXPlaceholderValue"]


def label_of(role: str, subrole: str, title, desc, value, placeholder="") -> str:
    """Short human name. Never returns what is inside a password field."""
    for v in (title, desc):
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:60]
    if subrole == "AXSecureTextField":
        return "password"
    for v in (value, placeholder):
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:60]
    return ""


def _embeds_chromium(pid: int) -> bool:
    from AppKit import NSRunningApplication

    a = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    url = a.bundleURL() if a is not None else None
    return url is not None and os.path.isdir(os.path.join(str(url.path()), "Contents/Frameworks/Chromium Embedded Framework.framework"))


class MacAccessibilitySnapper:
    def __init__(self, budget_ms: float = 250.0):
        load_frameworks()
        import ApplicationServices as A

        self.A = A
        self.budget_ms = budget_ms
        self._sys = A.AXUIElementCreateSystemWide()
        A.AXUIElementSetMessagingTimeout(self._sys, 0.4)      # one hung app must not block a click
        self._woken: set[int] = set()

    @property
    def available(self) -> bool:
        return bool(self.A.AXIsProcessTrusted())              # the user may grant it while we run

    def _get(self, el, attr):
        err, v = self.A.AXUIElementCopyAttributeValue(el, attr, None)
        return v if err == 0 else None

    def _many(self, el) -> dict:
        err, vals = self.A.AXUIElementCopyMultipleAttributeValues(el, _ATTRS, 0, None)
        if err != 0 or vals is None:
            return {}
        out = {}
        for k, v in zip(_ATTRS, vals):
            if v is None or (self.A.CFGetTypeID(v) == self.A.AXValueGetTypeID()
                             and self.A.AXValueGetType(v) == self.A.kAXValueAXErrorType):
                continue
            out[k] = v
        return out

    def _frame(self, a: dict):
        try:
            ok1, p = self.A.AXValueGetValue(a["AXPosition"], self.A.kAXValueCGPointType, None)
            ok2, s = self.A.AXValueGetValue(a["AXSize"], self.A.kAXValueCGSizeType, None)
            return (int(p.x), int(p.y), int(s.width), int(s.height)) if ok1 and ok2 else None
        except (KeyError, TypeError, ValueError):
            return None

    def frontmost(self):
        """(application element, pid) of the app with keyboard focus, or None."""
        app = self._get(self._sys, "AXFocusedApplication")
        if app is None:
            from .apps import frontmost_pid

            pid = frontmost_pid()
            return (self.A.AXUIElementCreateApplication(pid), pid) if pid else None
        err, pid = self.A.AXUIElementGetPid(app, None)
        return (app, int(pid)) if err == 0 else None

    def _wake(self, app, pid: int) -> None:
        """Electron and Chromium only build their accessibility tree once someone asks for it, each in its own way."""
        self._woken.add(pid)
        self.A.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
        if _embeds_chromium(pid):                             # Spotify
            self.A.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", True)

    def buttons(self, pid: int, budget_ms: float = 900.0, max_nodes: int = 6000) -> list:
        """[(full name, element)] of the buttons in an app's window, in reading order. Works when it is not in front too."""
        if not self.available:
            return []
        app = self.A.AXUIElementCreateApplication(pid)
        if pid not in self._woken:
            self._wake(app, pid)
        win = self._get(app, "AXFocusedWindow") or self._get(app, "AXMainWindow")
        t_end, seen, out = time.monotonic() + budget_ms / 1000.0, 0, []
        queue: deque = deque([win] if win is not None else [])
        while queue and seen < max_nodes and time.monotonic() < t_end:
            el = queue.popleft()
            seen += 1
            a = self._many(el)
            if a.get("AXRole") == "AXButton":
                name = a.get("AXTitle") or a.get("AXDescription")
                box = self._frame(a)
                if isinstance(name, str) and name.strip() and box:
                    out.append((box[1], box[0], " ".join(name.split()), el))
                continue
            queue.extend(list(a.get("AXChildren") or [])[:400])
        return [(n, el) for _, _, n, el in sorted(out, key=lambda b: b[:2])]

    def press(self, el) -> bool:
        """Press a button without moving the mouse."""
        return self.A.AXUIElementPerformAction(el, "AXPress") == 0

    def window_rect(self):
        """Focused window as (x, y, w, h), for scrolling in the middle of it."""
        f = self.frontmost()
        win = self._get(f[0], "AXFocusedWindow") if f else None
        return self._frame(self._many(win)) if win is not None else None

    def collect(self, budget_ms: float | None = None, max_nodes: int = 2500) -> list:
        """Visible, named or actionable elements of the focused window and the menu bar as grounding.UIElement."""
        from ...grounding import UIElement

        if not self.available:
            return []
        f = self.frontmost()
        if f is None or f[1] == os.getpid():
            return []
        app, pid = f
        if pid not in self._woken:
            self._wake(app, pid)
        t_end = time.monotonic() + (self.budget_ms if budget_ms is None else budget_ms) / 1000.0
        win = self._get(app, "AXFocusedWindow") or self._get(app, "AXMainWindow")
        bar = self._get(app, "AXMenuBar")
        wa = self._many(win) if win is not None else {}
        clip = self._frame(wa)
        queue: deque = deque()
        if win is not None:
            queue.append((win, clip))
        if bar is not None:
            queue.append((bar, None))
        out, seen = [], 0
        while queue and seen < max_nodes and time.monotonic() < t_end:
            el, clip = queue.popleft()
            seen += 1
            a = self._many(el)
            role = a.get("AXRole")
            if not role or a.get("AXHidden"):
                continue
            box = self._frame(a)
            if box and clip and not (box[0] < clip[0] + clip[2] and clip[0] < box[0] + box[2]
                                     and box[1] < clip[1] + clip[3] and clip[1] < box[1] + box[3]):
                continue                                     # scrolled out of view
            sub = a.get("AXSubrole") or ""
            name = label_of(role, sub, a.get("AXTitle"), a.get("AXDescription"), a.get("AXValue"),
                            a.get("AXPlaceholderValue"))
            if role in ROLES and box and box[2] > 2 and box[3] > 2 and (name or role not in _NEEDS_NAME):
                out.append(UIElement(*box, ROLES[role], name, "atspi"))
            if role in _SKIP_CHILDREN and name:
                continue
            kids = a.get("AXVisibleChildren") or a.get("AXChildren") or []
            inner = box if box and role in ("AXScrollArea", "AXWebArea") else clip
            for k in list(kids)[:400]:
                queue.append((k, inner))
        return out

    def elements_near(self, px: int, py: int) -> list[Element]:
        """The element under a point, its ancestors and its siblings."""
        if not self.available:
            return []
        out: list[Element] = []
        try:
            err, el = self.A.AXUIElementCopyElementAtPosition(self._sys, float(px), float(py), None)
            if err != 0 or el is None:
                return []
            for depth in range(4):
                a = self._many(el)
                self._add(out, a)
                parent = self._get(el, "AXParent")
                if parent is None:
                    break
                if depth == 0:
                    for k in list(self._many(parent).get("AXChildren") or [])[:60]:
                        self._add(out, self._many(k))
                el = parent
        except Exception as e:
            log.debug("accessibility query failed: %s", e)
        return out

    def _add(self, out: list, a: dict) -> None:
        role, box = a.get("AXRole"), self._frame(a)
        if role in ROLES and role not in ("AXStaticText", "AXImage", "AXRow") and box and box[2] > 0 and box[3] > 0:
            out.append(Element(ROLES[role], label_of(role, a.get("AXSubrole") or "", a.get("AXTitle"),
                                                     a.get("AXDescription"), a.get("AXValue")), *box))

    def snap(self, px: int, py: int):
        els = self.elements_near(px, py)
        return snap_point(px, py, els) if els else (px, py, None)

    def _web_area(self):
        """The web page in the focused window, or None."""
        if not self.available:
            return None
        f = self.frontmost()
        win = self._get(f[0], "AXFocusedWindow") if f else None
        queue, seen = deque([win] if win is not None else []), 0
        while queue and seen < 80:                       # the page sits near the top of the tree
            el = queue.popleft()
            seen += 1
            if self._get(el, "AXRole") == "AXWebArea":
                return el
            queue.extend(list(self._get(el, "AXChildren") or [])[:20])
        return None

    def loading(self) -> bool:
        """Is the web page in the focused window still loading? (False when there is none.)"""
        el = self._web_area()
        return el is not None and (self._get(el, "AXLoaded") is False or
                                   0 < (self._get(el, "AXLoadingProgress") or 0) < 1)

    def page_has_content(self, enough: int = 12) -> bool:
        """Does the page already show real text or links, not just a blank sheet or a spinner?"""
        el = self._web_area()
        queue, seen, found = deque([el] if el is not None else []), 0, 0
        while queue and seen < 250:
            el = queue.popleft()
            seen += 1
            if self._get(el, "AXRole") in ("AXLink", "AXStaticText", "AXButton", "AXTextField"):
                found += 1
                if found >= enough:
                    return True
                continue
            queue.extend(list(self._get(el, "AXChildren") or [])[:60])
        return False

    def click_point(self, e) -> tuple[int, int]:
        """A point where a click really reaches the element. The middle of a tall link can be empty space."""
        if e.source != "atspi" or not self.available:
            return e.center
        for fx, fy in ((.5, .5), (.15, .5), (.15, .25), (.15, .75), (.4, .25), (.4, .75), (.85, .5)):
            x, y = int(e.x + e.w * fx), int(e.y + e.h * fy)
            err, el = self.A.AXUIElementCopyElementAtPosition(self._sys, float(x), float(y), None)
            for _ in range(5):
                if err != 0 or el is None:
                    break
                a = self._many(el)
                box = self._frame(a)
                if ROLES.get(a.get("AXRole")) == e.role and box and all(abs(p - q) <= 3 for p, q in zip(box, e.box())):
                    return x, y
                el = self._get(el, "AXParent")
        return e.center

    def typing(self) -> bool:
        """Does a text field have the keyboard?"""
        f = self.frontmost() if self.available else None
        foc = self._get(f[0], "AXFocusedUIElement") if f and f[1] != os.getpid() else None
        return foc is not None and self._get(foc, "AXRole") in ("AXTextField", "AXTextArea", "AXComboBox", "AXSearchField")

    def describe(self) -> str:
        """One line about where the user is: app, window title and focused field."""
        if not self.available:
            return ""
        f = self.frontmost()
        if f is None:
            return ""
        app = f[0]
        parts = [f"app {self._get(app, 'AXTitle') or 'unknown'}"]
        win = self._get(app, "AXFocusedWindow")
        title = self._get(win, "AXTitle") if win is not None else None
        parts.append(f'window "{" ".join(str(title).split())[:80]}"' if title else "no window title" if win is not None
                     else "no open window")
        foc = self._get(app, "AXFocusedUIElement")
        if foc is not None:
            a = self._many(foc)
            role = ROLES.get(a.get("AXRole"))
            if role:
                name = label_of(a["AXRole"], a.get("AXSubrole") or "", a.get("AXTitle"), a.get("AXDescription"), None)
                val = a.get("AXValue") if a.get("AXSubrole") != "AXSecureTextField" else None
                parts.append(f"keyboard focus in {role}" + (f' "{name}"' if name else "") +
                             (f" containing {' '.join(val.split())[:120]!r}" if isinstance(val, str) and val.strip() else ""))
        return ", ".join(parts)
