"""Exact button / field rectangles from UI Automation, to snap clicks and to number the marks.

All COM work happens on one worker thread with its own time limit: an app that answers slowly (or hangs) can only cost
us the accuracy bonus, never a click. Results use the role names of the Linux (AT-SPI) backend.
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
import time

from ...atspi import Element, snap_point
from . import privacy
from . import win32 as w

log = logging.getLogger("opendive.windows.uia")
logging.getLogger("comtypes").setLevel(logging.WARNING)      # reports its code cache at every start

# UIA control type id -> role name used by the shared code
ROLES = {
    50000: "push button", 50002: "check box", 50003: "combo box", 50004: "entry", 50005: "link", 50007: "list item",
    50011: "menu item", 50013: "radio button", 50015: "slider", 50016: "spin button", 50019: "page tab",
    50024: "tree item", 50029: "table cell", 50031: "push button", 50035: "table cell",
}
PID, RECT, NAME, CONTROL_TYPE, ENABLED, OFFSCREEN = 30002, 30001, 30005, 30003, 30010, 30022
SCOPE = 4                       # descendants


class _Worker:
    """Runs jobs one at a time on a COM thread. While a job hangs, new ones are refused instead of queued."""

    def __init__(self, init):
        self._init = init
        self._jobs: queue.Queue = queue.Queue()
        self._busy = threading.Event()
        self.ctx = None
        self.error = ""
        self.ready = threading.Event()
        threading.Thread(target=self._run, name="opendive-uia", daemon=True).start()

    def _run(self) -> None:
        try:
            self.ctx = self._init()
        except Exception as e:
            self.error = str(e)[:160] or type(e).__name__
        self.ready.set()
        if self.ctx is None:
            return
        while True:
            fn, box, done = self._jobs.get()
            try:
                box.append(fn(self.ctx))
            except Exception as e:
                log.debug("UI Automation query failed: %s", e)
            finally:
                self._busy.clear()
                done.set()

    def call(self, fn, timeout: float):
        if self.ctx is None or self._busy.is_set():
            return None
        self._busy.set()
        box: list = []
        done = threading.Event()
        self._jobs.put((fn, box, done))
        return box[0] if done.wait(timeout) and box else None


def _connect():
    import comtypes.client

    w.com_init()
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U

    try:
        uia = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=U.IUIAutomation2)
        uia.ConnectionTimeout, uia.TransactionTimeout = 500, 700      # default is 20 s for a hung app
    except Exception:
        uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=U.IUIAutomation)
    cache = uia.CreateCacheRequest()
    for p in (RECT, NAME, CONTROL_TYPE):
        cache.AddProperty(p)
    try:
        cache.AutomationElementMode = 0       # properties only, no live references: much faster
    except Exception:
        pass
    try:
        cond = uia.CreateOrConditionFromArray([uia.CreatePropertyCondition(CONTROL_TYPE, t) for t in ROLES])
        cond = uia.CreateAndCondition(cond, uia.CreatePropertyCondition(OFFSCREEN, False))
        cond = uia.CreateAndCondition(cond, uia.CreatePropertyCondition(ENABLED, True))
    except Exception as e:
        log.debug("filtering on our side: %s", e)
        cond = uia.CreateTrueCondition()
    return uia, cond, cache


class AccessibilitySnapper:
    def __init__(self, budget_ms: float = 120.0, wait_s: float = 5.0):
        self.budget_ms = budget_ms
        self._me = os.getpid()
        self._cache: tuple[float, int, list] = (0.0, 0, [])
        self._worker = _Worker(_connect)
        self._worker.ready.wait(wait_s)
        self.available = self._worker.ctx is not None
        if not self.available:
            log.info("UI Automation not available: %s", self._worker.error or "timeout")

    def _elements(self, hwnd: int, max_nodes: int, timeout: float) -> list:
        """Actionable elements of one window as (role, name, x, y, w, h)."""
        def job(ctx):
            uia, cond, cache = ctx
            root = uia.ElementFromHandle(ctypes.c_void_p(hwnd))
            found = root.FindAllBuildCache(SCOPE, cond, cache)
            out = []
            for i in range(min(found.Length, max_nodes) if found else 0):
                e = found.GetElement(i)
                r = e.CachedBoundingRectangle
                wd, ht = r.right - r.left, r.bottom - r.top
                role = ROLES.get(e.CachedControlType)
                if role and wd > 0 and ht > 0:
                    out.append((role, e.CachedName or "", r.left, r.top, wd, ht))
            self._cache = (time.monotonic(), hwnd, out)      # useful to the next caller even if this one gave up
            return out
        t0 = time.monotonic()
        got = self._worker.call(job, timeout)
        if got is not None:
            return got
        t, h, els = self._cache
        return els if h == hwnd and t > t0 - 1.0 else []

    def collect(self, budget_ms: float = 180.0, max_nodes: int = 1500) -> list:
        """All visible actionable elements of the active window (for set-of-marks / snapping)."""
        from ...grounding import UIElement

        hwnd = w.user32.GetForegroundWindow() if self.available else 0
        if not hwnd or w.window_pid(hwnd) == self._me or privacy.is_private(hwnd):
            return []
        clip = w.window_rect(hwnd)
        out = []
        for role, name, x, y, wd, ht in self._elements(hwnd, max_nodes, max(0.02, budget_ms / 1000)):
            if clip is None or (clip[0] <= x + wd // 2 < clip[0] + clip[2] and clip[1] <= y + ht // 2 < clip[1] + clip[3]):
                out.append(UIElement(x, y, wd, ht, role, name, "atspi"))
        return out

    def snap(self, px: int, py: int) -> tuple[int, int, Element | None]:
        if not self.available:
            return px, py, None
        hwnd = w.user32.GetAncestor(w.user32.WindowFromPoint(w.wt.POINT(px, py)), 2)
        if not hwnd or w.window_pid(hwnd) == self._me or privacy.is_private(hwnd):
            return px, py, None
        els = [Element(*e) for e in self._elements(hwnd, 1500, self.budget_ms / 1000)]
        return snap_point(px, py, els) if els else (px, py, None)
