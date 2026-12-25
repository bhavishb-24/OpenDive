"""Private apps: their windows are painted black in every picture before anything else sees it (video, screenshots, OCR)."""
from __future__ import annotations

import ctypes
import os
import re

import numpy as np

from . import win32 as w

Rect = tuple[int, int, int, int]                 # left, top, right, bottom

names: list[str] = []                            # set by the app from config `private_apps`


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower()).strip()


def matches(exe: str, title: str, wanted: list[str]) -> bool:
    """An entry fits the program name, or whole words of the window title (so a bank's website can be listed too)."""
    exe, title = _norm(exe), f" {_norm(title)} "
    for n in wanted:
        n = _norm(n).removesuffix(" exe")
        if n and (exe == n or exe.replace(" ", "") == n.replace(" ", "") or f" {n} " in title):
            return True
    return False


def subtract(r: Rect, cut: Rect) -> list[Rect]:
    """What is left of r without cut."""
    x0, y0, x1, y1 = max(r[0], cut[0]), max(r[1], cut[1]), min(r[2], cut[2]), min(r[3], cut[3])
    if x0 >= x1 or y0 >= y1:
        return [r]
    parts = [(r[0], r[1], r[2], y0), (r[0], y1, r[2], r[3]), (r[0], y0, x0, y1), (x1, y0, r[2], y1)]
    return [p for p in parts if p[0] < p[2] and p[1] < p[3]]


def visible(windows: list[tuple[Rect, bool, bool]]) -> list[Rect]:
    """windows: front to back (rect, is private, hides what is behind it). Returns the visible private areas."""
    out: list[Rect] = []
    above: list[Rect] = []
    for rect, private, solid in windows:
        if private:
            parts = [rect]
            for a in above:
                parts = [q for p in parts for q in subtract(p, a)]
            out += parts
        if solid:
            above.append(rect)
    return out


def _solid(hwnd) -> bool:
    """Surely hides what is behind it. In doubt no: rather too much black than a gap in it."""
    see_through = w.WS_EX_LAYERED | w.WS_EX_TRANSPARENT | 0x00200000        # NOREDIRECTIONBITMAP: draws its own transparency
    box = w.wt.RECT()
    return (bool(w.window_text(hwnd)) and not w.user32.GetWindowLongW(hwnd, w.GWL_EXSTYLE) & see_through
            and not w.user32.GetWindowRgnBox(hwnd, ctypes.byref(box)))      # 0: a plain rectangle


def _inside(r: Rect, m: int = 9) -> Rect:
    """Without shadow, invisible resize border and round corners."""
    return (r[0] + m, r[1] + m, max(r[0] + m, r[2] - m), max(r[1] + m, r[3] - m))


def areas() -> list[Rect]:
    """Screen areas that show a private window right now."""
    if not names or w.user32 is None:
        return []
    found: list[tuple[Rect, bool, bool]] = []
    exes: dict[int, str] = {}
    any_private, me = False, os.getpid()

    def cb(hwnd, _lp):
        nonlocal any_private
        pid = w.window_pid(hwnd)
        if pid == me:                              # asking our own window for its title waits for the main thread
            return True
        if not w.user32.IsWindowVisible(hwnd) or w.user32.IsIconic(hwnd) or w.is_cloaked(hwnd):
            return True
        r = w.window_rect(hwnd)
        if r is None or r[2] <= 0 or r[3] <= 0:
            return True
        if pid not in exes:
            exes[pid] = w.process_exe(pid)
        private = matches(exes[pid], w.window_text(hwnd), names)
        any_private = any_private or private
        rect = (r[0], r[1], r[0] + r[2], r[1] + r[3])
        found.append((rect if private else _inside(rect), private, not private and _solid(hwnd)))
        return True
    w.user32.EnumWindows(w.WNDENUMPROC(cb), 0)
    return visible(found) if any_private else []


def paint(img: np.ndarray, origin: tuple[int, int], rects: list[Rect]) -> None:
    h, wd = img.shape[:2]
    for x0, y0, x1, y1 in rects:
        x0, x1 = max(0, x0 - origin[0]), min(wd, x1 - origin[0])
        y0, y1 = max(0, y0 - origin[1]), min(h, y1 - origin[1])
        if x0 < x1 and y0 < y1:
            img[y0:y1, x0:x1, :3] = 0


def is_private(hwnd) -> bool:
    return bool(names) and matches(w.process_exe(w.window_pid(hwnd)), w.window_text(hwnd), names)


class Painted:
    """Wraps a capture backend that has no hook of its own (mss)."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def grab(self):
        before = areas()
        img = self._inner.grab()
        rects = before + areas()
        if rects:
            img = np.array(img)
            paint(img, (self._inner.region.x, self._inner.region.y), rects)
        return img
