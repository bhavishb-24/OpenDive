"""Screen capture on Windows: GDI BitBlt into a reused bitmap (mss as a fallback).

* Works on every Windows 10/11 machine, over all monitors, in physical pixels.
* An unchanged screen returns the SAME array object, so the video track and the encoder can skip it.
* While the desktop is locked or a UAC prompt is up Windows refuses to be captured: the last image is kept.
"""
from __future__ import annotations

import ctypes
import logging
import threading

import numpy as np

from ...geometry import Region
from . import win32 as w

log = logging.getLogger("opendive.windows.capture")


def same_pixels(a: np.ndarray, b: np.ndarray, rows: int = 64) -> bool:
    """Fast equality for two BGRX images (stops at the first differing band)."""
    if a.shape != b.shape:
        return False
    for y in range(0, a.shape[0], rows):
        if not np.array_equal(a[y:y + rows], b[y:y + rows]):
            return False
    return True


def regions() -> tuple[Region, list[Region]]:
    """(virtual desktop, [monitor 1, monitor 2, ...]); monitor 1 is the primary one."""
    mons = [Region(m.x, m.y, m.w, m.h) for m in w.monitors()]
    return Region(*w.virtual_screen()), mons


class GdiBackend:
    name = "gdi"

    def __init__(self, monitor: int = 0):
        w.set_dpi_awareness()
        self.monitor = monitor
        self._lock = threading.Lock()
        self._dib: w.Dib | None = None
        self._last: np.ndarray | None = None
        self._failing = False
        self.rop = w.SRCCOPY if _srccopy_sees_layered_windows() else w.SRCCOPY | w.CAPTUREBLT
        self.refresh()
        self.grab()                      # fail here (-> mss) rather than in the capture thread

    def refresh(self) -> Region:
        """Re-read the monitor layout (start-up, resolution / monitor changes)."""
        whole, mons = regions()
        with self._lock:
            self.monitors = mons
            self.region = mons[self.monitor - 1] if 1 <= self.monitor <= len(mons) else whole
            if self._dib is not None:
                self._dib.close()
            self._dib = w.Dib(self.region.width, self.region.height)
            self._last = None
        return self.region

    def grab(self) -> np.ndarray:
        with self._lock:
            r, dib = self.region, self._dib
            if dib is None:
                raise RuntimeError("capture is closed")
            screen = w.user32.GetDC(None)
            try:
                with dib.dc() as dc:
                    ok = screen and w.gdi32.BitBlt(dc, 0, 0, r.width, r.height, screen, r.x, r.y, self.rop)
                    w.gdi32.GdiFlush()
            finally:
                if screen:
                    w.user32.ReleaseDC(None, screen)
            if not ok:
                if self._last is None:
                    raise RuntimeError(f"BitBlt failed (error {ctypes.get_last_error()})")
                if not self._failing:
                    log.info("the screen cannot be captured right now (locked, or an administrator prompt is open)")
                    self._failing = True
                return self._last
            self._failing = False
            if self._last is None or not same_pixels(self._last, dib.pixels):
                self._last = dib.pixels.copy()
            return self._last

    def close(self) -> None:
        with self._lock:
            if self._dib is not None:
                self._dib.close()
                self._dib = None


def _srccopy_sees_layered_windows() -> bool:
    """CAPTUREBLT makes the user's pointer flicker on every grab. It is only needed where a plain copy of the
    screen misses layered windows (menus, tooltips), so ask this machine with a 4x4 px probe window."""
    hwnd = None
    try:
        m = w.primary_monitor()
        x, y, n = m.x + m.w - 4, m.y, 4
        colour = (0x5A, 0xA5, 0x3C, 0xFF)
        hwnd = w.user32.CreateWindowExW(
            w.WS_EX_LAYERED | w.WS_EX_TOPMOST | w.WS_EX_TOOLWINDOW | w.WS_EX_NOACTIVATE | w.WS_EX_TRANSPARENT,
            "Static", None, w.WS_POPUP, x, y, n, n, None, None, None, None)
        if not hwnd:
            return False
        dib = w.Dib(n, n)
        dib.pixels[:] = colour
        push_layered(hwnd, dib, x, y)
        w.user32.ShowWindow(hwnd, w.SW_SHOWNOACTIVATE)
        if w.dwmapi is not None:
            w.dwmapi.DwmFlush()
            w.dwmapi.DwmFlush()
        dib.pixels[:] = 0
        screen = w.user32.GetDC(None)
        with dib.dc() as dc:
            w.gdi32.BitBlt(dc, 0, 0, n, n, screen, x, y, w.SRCCOPY)
            w.gdi32.GdiFlush()
        w.user32.ReleaseDC(None, screen)
        seen = bool((dib.pixels[1:3, 1:3, :3] == np.array(colour[:3], np.uint8)).all())
        dib.close()
        return seen
    except Exception as e:  # pragma: no cover - host dependent
        log.debug("layered window probe failed: %s", e)
        return False
    finally:
        if hwnd:
            w.user32.DestroyWindow(hwnd)


def push_layered(hwnd, dib, x: int, y: int) -> bool:
    """UpdateLayeredWindow with per-pixel alpha (premultiplied BGRA) at screen position (x, y)."""
    pos, size, src = w.wt.POINT(x, y), w.wt.SIZE(dib.w, dib.h), w.wt.POINT(0, 0)
    blend = w.BLENDFUNCTION(0, 0, 255, w.AC_SRC_ALPHA)
    w.gdi32.GdiFlush()
    with dib.dc() as dc:
        return bool(w.user32.UpdateLayeredWindow(hwnd, None, ctypes.byref(pos), ctypes.byref(size), dc,
                                                 ctypes.byref(src), 0, ctypes.byref(blend), w.ULW_ALPHA))


def make_capture_backend(kind: str = "auto", monitor: int = 0, fps: int = 10):
    if kind != "mss":
        try:
            return GdiBackend(monitor)
        except Exception as e:
            log.warning("GDI capture unavailable (%s); trying mss", e)
    from ...capture import _MssBackend

    w.set_dpi_awareness()
    b = _MssBackend(monitor)
    b.name = "mss-windows"             # "mss" would switch on the X11 damage watcher
    return b
