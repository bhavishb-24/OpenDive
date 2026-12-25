"""The small "Ask OpenDive…" box under the pill: a native edit control, so paste, undo and IMEs just work.

Below it: what fits from the recent requests and the tasks the user has shown (Up / Down and Enter, or a click)."""
from __future__ import annotations

import ctypes
import logging
from typing import Callable

from . import win32 as w

log = logging.getLogger("opendive.windows.entry")

# the last box: opened and closed (GetTickCount; None = still open) and its (x, y, w, h). The Enter or click that closes it is
# seen by teach mode a moment later, when the box is gone already, and must not become a step of the recording.
span: list = [0, 0, (0, 0, 0, 0)]


def was_open(ms: int, at: tuple[int, int] | None = None) -> bool:
    """Was the text box there when this input happened (and under this point)?"""
    start, end, (x, y, wd, ht) = span
    after = lambda a, b: (a - b) & 0xFFFFFFFF < 0x80000000                                    # noqa: E731 - the clock wraps
    if not wd or not after(ms, start) or end is not None and not after(end + 60, ms):
        return False
    return at is None or x <= at[0] < x + wd and y <= at[1] < y + ht


ENTER_TAKES = ("Save it", "Save as")          # rows that are meant without choosing them first
Row = tuple[str, str, str]                     # (small label at the right, text, what is sent)
PLACEHOLDER = "Ask OpenDive…   Enter to send · Esc to close"
ES_AUTOHSCROLL, EM_SETLIMITTEXT, WM_PAINT, DT_SINGLELINE_VCENTER = 0x80, 0xC5, 0xF, 0x24
ONE_LINE = DT_SINGLELINE_VCENTER | 0x800 | 0x8000            # no "&" shortcuts, "…" when too long
CLIP_CHILDREN = 0x02000000
CORNER_PREFERENCE, ROUND, BORDER_COLOR = 33, 2, 34
WHITE, INK, GREY, EMBER, TINT = 0xFFFFFF, 0x1F1D1D, 0x7E7676, 0x4A6BFF, 0xEBEFFF          # COLORREF is 0x00BBGGRR


class TextEntry:
    WIDTH, HEIGHT, ROW, PAD = 460, 46, 34, 7     # logical px

    def __init__(self, center_x: int, top: int, scale: float, on_done: Callable[[str | None], None],
                 rows: Callable[[str], list[Row]] | None = None):
        from .overlay import create_window

        self.on_done, self.find = on_done, rows or (lambda _q: [])
        self.scale, self.pos = scale, (center_x - int(self.WIDTH * scale) // 2, top)
        self.rows: list[Row] = []
        self.chosen, self._asked = -1, None
        self._mouse = w.cursor_pos()
        self._closed = False
        self.previous = w.user32.GetForegroundWindow()
        wd, ht = int(self.WIDTH * scale), int(self.HEIGHT * scale)
        self._brush, self._tint = w.gdi32.CreateSolidBrush(WHITE), w.gdi32.CreateSolidBrush(TINT)
        self._font = w.gdi32.CreateFontW(-int(round(15 * scale)), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
        self.hwnd = create_window(self._on_message, w.WS_EX_TOPMOST | w.WS_EX_TOOLWINDOW, w.WS_POPUP | CLIP_CHILDREN,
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
        self._refresh()
        span[:2] = w.kernel32.GetTickCount(), None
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

    # -- the list
    def _refresh(self) -> None:
        q = self.text()
        if q == self._asked:
            return
        self._asked = q
        try:
            self.rows = self.find(q)
        except Exception:
            log.exception("suggestions failed")
            self.rows = []
        self.chosen = 0 if self.rows and self.rows[0][0] in ENTER_TAKES else -1
        h = self.HEIGHT + (len(self.rows) * self.ROW + self.PAD if self.rows else 0)
        w.user32.SetWindowPos(self.hwnd, None, *self.pos, int(self.WIDTH * self.scale), int(h * self.scale),
                              0x4 | 0x10)                    # keep the z-order, don't activate
        span[2] = (*self.pos, int(self.WIDTH * self.scale), int(h * self.scale))
        self._redraw()

    def _redraw(self) -> None:
        w.user32.InvalidateRect(self.hwnd, None, False)

    def _choose(self, i: int) -> None:
        if i != self.chosen:
            self.chosen = i
            self._redraw()

    def _row_at(self, lp: int) -> int:
        i = int((ctypes.c_short(lp >> 16).value / self.scale - self.HEIGHT) // self.ROW)
        return i if 0 <= i < len(self.rows) else -1

    def _paint(self, hwnd) -> None:
        ps, r, s = w.PAINTSTRUCT(), w.wt.RECT(), self.scale
        dc = w.user32.BeginPaint(hwnd, ctypes.byref(ps))
        w.user32.GetClientRect(hwnd, ctypes.byref(r))
        w.user32.FillRect(dc, ctypes.byref(r), self._brush)
        old = w.gdi32.SelectObject(dc, self._font)
        right = r.right
        for i, (note, text, _send) in enumerate(self.rows):
            y0, y1 = int((self.HEIGHT + i * self.ROW) * s), int((self.HEIGHT + (i + 1) * self.ROW) * s)
            on = i == self.chosen
            if on:
                w.user32.FillRect(dc, ctypes.byref(w.wt.RECT(int(7 * s), y0, right - int(7 * s), y1)), self._tint)
            w.gdi32.SetBkColor(dc, TINT if on else WHITE)
            w.gdi32.SetTextColor(dc, INK)
            w.user32.DrawTextW(dc, text, -1, ctypes.byref(w.wt.RECT(int(20 * s), y0, right - int(130 * s), y1)), ONE_LINE)
            w.gdi32.SetTextColor(dc, GREY)
            w.user32.DrawTextW(dc, note, -1, ctypes.byref(w.wt.RECT(right - int(125 * s), y0, right - int(20 * s), y1)), ONE_LINE | 2)
        w.gdi32.SelectObject(dc, old)
        w.user32.EndPaint(hwnd, ctypes.byref(ps))

    def _on_message(self, hwnd, msg, wp, lp):
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == 0x111 and (wp >> 16) & 0xFFFF == 0x300 and not self._closed:      # WM_COMMAND, EN_CHANGE: typed, pasted, undone
            self._refresh()
            return 0
        if msg == w.WM_MOUSEMOVE:
            if w.cursor_pos() != self._mouse:                # a box that opens under a resting pointer chooses nothing
                self._mouse = None
                self._choose(self._row_at(lp))
            return 0
        if msg == w.WM_LBUTTONUP:
            i = self._row_at(lp)
            if i >= 0:
                self.close(self.rows[i][2])
            return 0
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
                self.close(self.rows[self.chosen][2] if self.chosen >= 0 else self.text() or None)
                return 0
            if msg == w.WM_KEYDOWN and wp in (0x26, 0x28) and self.rows:     # Up, Down
                n = len(self.rows) + 1                                   # one more place: back in the text
                self._choose((self.chosen + 1 + (1 if wp == 0x28 else -1)) % n - 1)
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
        span[1] = w.kernel32.GetTickCount()
        if refocus and self.previous and w.user32.IsWindow(self.previous):
            # back to the app the user was in: "type hello" must land there, not in our closing box
            w.user32.SetForegroundWindow(self.previous)
        destroy_window(self.hwnd)
        w.gdi32.DeleteObject(self._font)
        w.gdi32.DeleteObject(self._brush)
        w.gdi32.DeleteObject(self._tint)
        self.on_done(text)
