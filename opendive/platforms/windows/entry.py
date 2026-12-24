"""The small "Ask OpenDive…" box under the pill: a native edit control, so paste, undo and IMEs just work."""
from __future__ import annotations

import ctypes
import logging
from typing import Callable

from . import win32 as w

log = logging.getLogger("opendive.windows.entry")

PLACEHOLDER = "Ask OpenDive…   Enter to send · Esc to close"
ES_AUTOHSCROLL, EM_SETLIMITTEXT, WM_PAINT, DT_SINGLELINE_VCENTER = 0x80, 0xC5, 0xF, 0x24
CORNER_PREFERENCE, ROUND, BORDER_COLOR = 33, 2, 34
WHITE, INK, GREY, EMBER = 0xFFFFFF, 0x1F1D1D, 0xA09A9A, 0x4A6BFF          # COLORREF is 0x00BBGGRR


class TextEntry:
    WIDTH, HEIGHT = 460, 46                      # logical px

    def __init__(self, center_x: int, top: int, scale: float, on_done: Callable[[str | None], None]):
        from .overlay import create_window

        self.on_done = on_done
        self._closed = False
        self.previous = w.user32.GetForegroundWindow()
        wd, ht = int(self.WIDTH * scale), int(self.HEIGHT * scale)
        self._brush = w.gdi32.CreateSolidBrush(WHITE)
        self._font = w.gdi32.CreateFontW(-int(round(15 * scale)), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
        self.hwnd = create_window(self._on_message, w.WS_EX_TOPMOST | w.WS_EX_TOOLWINDOW, w.WS_POPUP,
                                  (center_x - wd // 2, top, wd, ht), "OpenDive")
        self._decorate()
        w.exclude_from_capture(self.hwnd)
        padx, eh = int(18 * scale), int(22 * scale)
        self.edit = w.user32.CreateWindowExW(0, "Edit", "", w.WS_CHILD | w.WS_VISIBLE | ES_AUTOHSCROLL, padx,
                                             (ht - eh) // 2, wd - 2 * padx, eh, self.hwnd, None, None, None)
        w.user32.SendMessageW(self.edit, w.WM_SETFONT, self._font or 0, 1)
        w.user32.SendMessageW(self.edit, EM_SETLIMITTEXT, 4000, 0)
        self._proc = w.WNDPROC(self._edit_proc)
        self._edit_default = w.user32.SetWindowLongPtrW(self.edit, -4, ctypes.cast(self._proc, ctypes.c_void_p))
        w.user32.ShowWindow(self.hwnd, w.SW_SHOWNORMAL)
        self.focus()

    def _decorate(self) -> None:
        if w.dwmapi is None:
            return
        for attr, value in ((CORNER_PREFERENCE, ROUND), (BORDER_COLOR, EMBER)):     # Windows 11; ignored on 10
            v = w.wt.DWORD(value)
            w.dwmapi.DwmSetWindowAttribute(w.wt.HWND(self.hwnd), w.wt.DWORD(attr), ctypes.byref(v), 4)

    def focus(self) -> None:
        w.bring_to_front(self.hwnd)
        w.user32.SetFocus(self.edit)

    def text(self) -> str:
        n = 4096
        buf = ctypes.create_unicode_buffer(n)
        w.user32.GetWindowTextW(self.edit, buf, n)
        return buf.value.strip()

    def _on_message(self, hwnd, msg, wp, lp):
        if msg == w.WM_CTLCOLOREDIT:
            w.gdi32.SetTextColor(wp, INK)
            w.gdi32.SetBkColor(wp, WHITE)
            return self._brush
        if msg == 0x14:                                      # WM_ERASEBKGND
            r = w.wt.RECT()
            w.user32.GetClientRect(hwnd, ctypes.byref(r))
            w.user32.FillRect(w.wt.HDC(wp), ctypes.byref(r), w.wt.HANDLE(self._brush))
            return 1
        if msg == w.WM_ACTIVATE and (wp & 0xFFFF) == 0:      # clicked elsewhere: the user moved on
            self.close(refocus=False)
            return 0
        if msg == w.WM_CLOSE:
            self.close()
            return 0
        return None

    def _edit_proc(self, hwnd, msg, wp, lp):
        try:
            if msg == w.WM_KEYDOWN and wp == 0x0D:
                self.close(self.text() or None)
                return 0
            if msg == w.WM_KEYDOWN and wp == 0x1B:
                self.close()
                return 0
            if msg == w.WM_CHAR and wp in (0x0D, 0x1B):      # no beep
                return 0
            r = w.user32.CallWindowProcW(self._edit_default, hwnd, msg, wp, lp)
            if msg == WM_PAINT and not self.text():
                self._placeholder(hwnd)
            elif msg in (w.WM_CHAR, w.WM_KEYDOWN) and not self._closed:
                w.user32.InvalidateRect(w.wt.HWND(hwnd), None, True)
            return r
        except Exception:
            log.exception("text entry failed")
            return 0

    def _placeholder(self, hwnd) -> None:
        dc = w.user32.GetDC(hwnd)
        old = w.gdi32.SelectObject(dc, self._font)
        w.gdi32.SetTextColor(dc, GREY)
        w.gdi32.SetBkColor(dc, WHITE)
        r = w.wt.RECT()
        w.user32.GetClientRect(hwnd, ctypes.byref(r))
        r.left += 2
        w.user32.DrawTextW(w.wt.HDC(dc), PLACEHOLDER, -1, ctypes.byref(r), DT_SINGLELINE_VCENTER)
        w.gdi32.SelectObject(dc, old)
        w.user32.ReleaseDC(hwnd, dc)

    def close(self, text: str | None = None, refocus: bool = True) -> None:
        from .overlay import destroy_window

        if self._closed:
            return
        self._closed = True
        if refocus and self.previous and w.user32.IsWindow(self.previous):
            # back to the app the user was in: "type hello" must land there, not in our closing box
            w.user32.SetForegroundWindow(self.previous)
        destroy_window(self.hwnd)
        w.gdi32.DeleteObject(self._font)
        w.gdi32.DeleteObject(self._brush)
        self.on_done(text)
