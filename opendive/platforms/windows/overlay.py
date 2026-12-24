"""The overlay on Windows: the same skia sprites as on Linux, each in its own small layered window.

* Every sprite (orb, pill, bubbles, cursor, annotations) is pushed with UpdateLayeredWindow, so only what moved is
  recomposed; there is no full-screen window that could slow games or video down.
* Sprite windows are click-through and never take focus. The few clickable rectangles of the pill get their own
  invisible hit windows, exactly like the input region of the Linux overlay.
* All of them are hidden from screen capture (Windows 10 2004+), so the model sees what is under the overlay.

Everything here runs on the main thread, inside `UiLoop`. Other threads use `UiLoop.post` (see WindowsOverlayUi).
"""
from __future__ import annotations

import collections
import ctypes
import heapq
import itertools
import logging
import threading
import time
from types import SimpleNamespace
from typing import Callable

import numpy as np

from ... import bus
from ...annotations import AnnotationLayer
from ...overlay import Overlay, OverlayUi
from ...scene import OverlayScene
from . import win32 as w
from .capture import push_layered
from .process import MAIN_TITLE

log = logging.getLogger("opendive.windows.overlay")

CLASS_NAME = "OpenDiveWindow"
_handlers: dict[int, Callable] = {}


def _dispatch(hwnd, msg, wp, lp):
    fn = _handlers.get(hwnd)
    if fn is not None:
        try:
            r = fn(hwnd, msg, wp, lp)
            if r is not None:
                return r
        except Exception:
            log.exception("window message 0x%x failed", msg)
    return w.user32.DefWindowProcW(hwnd, msg, wp, lp)


_wndproc = w.WNDPROC(_dispatch)
_registered = False


def create_window(handler: Callable | None, ex_style: int = 0, style: int = 0, rect=(0, 0, 0, 0), title: str = "",
                  parent=None) -> int:
    """A window of OpenDive's class whose messages go to handler(hwnd, msg, wp, lp) -> result or None (default)."""
    global _registered
    inst = w.kernel32.GetModuleHandleW(None)
    if not _registered:
        wc = w.WNDCLASSEXW(cbSize=ctypes.sizeof(w.WNDCLASSEXW), lpfnWndProc=_wndproc, hInstance=inst,
                           hCursor=w.user32.LoadCursorW(None, w.IDC_ARROW), lpszClassName=CLASS_NAME)
        if not w.user32.RegisterClassExW(ctypes.byref(wc)):
            raise OSError(f"RegisterClassEx failed ({ctypes.get_last_error()})")
        _registered = True
    hwnd = w.user32.CreateWindowExW(ex_style, CLASS_NAME, title, style, *rect, parent, None, inst, None)
    if not hwnd:
        raise OSError(f"CreateWindowEx failed ({ctypes.get_last_error()})")
    if handler is not None:
        _handlers[hwnd] = handler
    return hwnd


def destroy_window(hwnd) -> None:
    _handlers.pop(hwnd, None)
    w.user32.DestroyWindow(hwnd)


# --------------------------------------------------------------------------- main loop

class UiLoop:
    """Win32 message loop + thread-safe callback queue + timers. One per process, on the main thread."""

    TIMER_ID = 1

    def __init__(self):
        self._posts: collections.deque = collections.deque()
        self._event = w.kernel32.CreateEventW(None, False, False, None)
        self._timers: list = []
        self._seq = itertools.count()
        self._quit = False
        self._ticking = False
        self.frame_source = None                 # object with run_due(now) -> seconds until the next frame | None
        self.thread_id = threading.get_ident()
        self.hwnd = create_window(self._on_message, title=MAIN_TITLE)          # hidden: timers, tray, menus
        self.listeners: dict[int, Callable] = {}   # message -> fn(wparam, lparam)

    # -- any thread
    def post(self, fn, *args) -> None:
        self._posts.append((fn, args))
        w.kernel32.SetEvent(self._event)

    def quit(self) -> None:
        self.post(setattr, self, "_quit", True)

    # -- main thread
    def later(self, seconds: float, fn: Callable[[], object], repeat: bool = False) -> None:
        heapq.heappush(self._timers, (time.monotonic() + seconds, next(self._seq), fn, seconds if repeat else 0.0))

    def every(self, seconds: float, fn: Callable[[], object]) -> None:
        self.later(seconds, fn, repeat=True)

    def _call(self, fn, *args) -> None:
        try:
            fn(*args)
        except Exception:
            log.exception("UI callback failed")

    def tick(self) -> int:
        """Run everything that is due. Returns milliseconds until something is due again."""
        if self._ticking:                        # a callback opened a menu: its nested loop ticks us again
            return 50
        self._ticking = True
        try:
            for _ in range(len(self._posts)):
                fn, args = self._posts.popleft()
                self._call(fn, *args)
            now = time.monotonic()
            while self._timers and self._timers[0][0] <= now:
                _, _, fn, period = heapq.heappop(self._timers)
                self._call(fn)
                if period:
                    self.later(period, fn, repeat=True)
            wait = 1.0
            if self.frame_source is not None:
                try:
                    due = self.frame_source.run_due(time.monotonic())
                    wait = wait if due is None else min(wait, due)
                except Exception:
                    log.exception("overlay frame failed")
            if self._timers:
                wait = min(wait, self._timers[0][0] - time.monotonic())
            return 0 if self._posts else max(0, int(wait * 1000 + 0.5))
        finally:
            self._ticking = False

    def nested(self, on: bool) -> None:
        """Keep animating while Windows runs its own modal loop (menus)."""
        if on:
            self._ticking = False
            w.user32.SetTimer(self.hwnd, self.TIMER_ID, 16, None)
        else:
            w.user32.KillTimer(self.hwnd, self.TIMER_ID)

    def _on_message(self, hwnd, msg, wp, lp):
        if msg == w.WM_TIMER and wp == self.TIMER_ID:
            self.tick()
            return 0
        fn = self.listeners.get(msg)
        if fn is not None:
            return fn(wp, lp)
        return None

    def run(self) -> None:
        msg = w.wt.MSG()
        handles = (w.wt.HANDLE * 1)(self._event)
        while not self._quit:
            wait = self.tick()
            if self._quit:
                break
            w.user32.MsgWaitForMultipleObjectsEx(1, handles, wait, w.QS_ALLINPUT, w.MWMO_INPUTAVAILABLE)
            while w.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, w.PM_REMOVE):
                if msg.message == w.WM_QUIT:
                    self._quit = True
                    break
                w.user32.TranslateMessage(ctypes.byref(msg))
                w.user32.DispatchMessageW(ctypes.byref(msg))


# --------------------------------------------------------------------------- windows

class LayerWindow:
    """One always-on-top, non-activating window showing a premultiplied BGRA image."""

    def __init__(self, handler: Callable | None = None, private: bool = True):
        ex = w.WS_EX_LAYERED | w.WS_EX_TOPMOST | w.WS_EX_TOOLWINDOW | w.WS_EX_NOACTIVATE
        if handler is None:
            ex |= w.WS_EX_TRANSPARENT             # click-through
        self.hwnd = create_window(handler, ex, w.WS_POPUP)
        self.private = private
        self.excluded = private and w.exclude_from_capture(self.hwnd)
        self._dib: w.Dib | None = None
        self.visible = False
        self.image: object | None = None
        self.pos: tuple[int, int] | None = None

    def show(self, image: np.ndarray, x: int, y: int) -> bool:
        """Returns True if the window was hidden before (its z-order must be set again)."""
        if self.visible and self.image is image and self.pos == (x, y):
            return False
        h, wd = image.shape[:2]
        if self._dib is None or (self._dib.w, self._dib.h) != (wd, h):
            if self._dib is not None:
                self._dib.close()
            self._dib = w.Dib(wd, h)
            self.image = None
        if self.image is not image:
            self._dib.pixels[:] = image
            self.image = image
        self.pos = (x, y)
        push_layered(self.hwnd, self._dib, x, y)
        if not self.visible:
            self.visible = True
            w.user32.ShowWindow(self.hwnd, w.SW_SHOWNOACTIVATE)
            if self.private and not self.excluded:      # some Windows builds only accept it once there is a picture
                self.excluded = w.exclude_from_capture(self.hwnd)
            return True
        return False

    def hide(self) -> None:
        if self.visible:
            self.visible = False
            w.user32.ShowWindow(self.hwnd, w.SW_HIDE)

    def raise_(self) -> None:
        w.user32.SetWindowPos(self.hwnd, w.wt.HWND(w.HWND_TOPMOST), 0, 0, 0, 0,
                              w.SWP_NOMOVE | w.SWP_NOSIZE | w.SWP_NOACTIVATE | w.SWP_NOOWNERZORDER)

    def close(self) -> None:
        destroy_window(self.hwnd)
        if self._dib is not None:
            self._dib.close()
            self._dib = None


class WindowsOverlay(Overlay):
    """Overlay with Win32 windows instead of a GTK one. Create and use only on the main thread."""

    composited = True
    DOZE_S = 8.0                    # paused and nothing to say for this long: get out of the way until needed

    def __init__(self, accent: str = "#FF6B4A", annotations: AnnotationLayer | None = None, on_stop=None, on_text=None,
                 on_confirm=None, show_cost: bool = True, on_menu=None, renderer: str = "auto", max_fps: int = 60,
                 idle_fps: int = 30, ui_scale: float = 1.0, idle_animation: bool = True, loop: UiLoop | None = None,
                 monitor: int = 0):
        from ... import skin

        w.set_dpi_awareness()
        if not skin.available():
            raise RuntimeError("skia-python is not installed, run install.ps1 again: " + skin.unavailable_reason()[:120])
        self.loop = loop or UiLoop()
        self.accent = accent
        self.annotations = annotations if annotations is not None else AnnotationLayer()
        self.on_stop, self.on_text, self.on_confirm, self.on_menu = on_stop, on_text, on_confirm, on_menu
        self.max_fps, self.idle_fps = max(1, int(max_fps)), max(1, int(idle_fps))
        self.use_skia = True
        self.status = bus.CONNECTING
        self.cost_label = "Session cost · $0.00" if show_cost else None
        self.confirm_text = self.toast_text = None
        self.toast_until = self.level = self.cursor_seen = 0.0
        self.cursor_pos = None
        self.ripples = []
        self.hidden = self._forced_hidden = self._dozing = False
        self._last_activity = time.monotonic()
        self.scene = OverlayScene(accent, show_cost=show_cost, ui_scale=ui_scale)
        self.scene.idle_animation = idle_animation
        self.scene.cursor_task = False
        self.stats = {"frames": 0, "draws": 0, "ticks": 0, "fps": 0.0, "mode": "layered windows"}
        self._layout = None
        self._items = []
        self._ann_cache = {}
        self._text_win = None
        self.suggest = None                   # (typed text) -> rows under the text box, see entry.py
        self._last_frame = 0.0
        self._ticking = False
        self._fast_timer = False
        self._windows: dict[str, LayerWindow] = {}
        self._pool: list[LayerWindow] = []
        self._hits: list[LayerWindow] = []
        self._hit_rects: list[tuple] = []
        self._order: list[str] = []
        self._tracking = False
        self._above_us: set[int] = set()
        self.monitor_index = monitor
        self.scale = 1.0
        self.refresh_monitor()
        self.scene.appear(time.monotonic())
        self.loop.frame_source = self
        self.loop.every(1.0, self._keep_on_top)
        self.loop.every(1.0, self._doze)
        if show_cost:
            self.loop.every(0.2, self._poll_pointer)
        self.kick()

    # -- geometry
    def refresh_monitor(self) -> None:
        """Pick the monitor the orb sits on (the captured one, else the primary) and its scale."""
        mons = w.monitors() or [w.primary_monitor()]
        i = self.monitor_index
        self.mon = mons[i - 1] if 1 <= i <= len(mons) else mons[0]
        self.scale = self.mon.scale
        self.scene.scale = self.scale
        self.scene._cache.clear()
        self._ann_cache.clear()
        self._dirty_pending = True
        self.kick()

    def _px(self, x: float, y: float) -> tuple[int, int]:
        return int(round(x * self.scale)), int(round(y * self.scale))

    # -- animation driver (called by UiLoop)
    def kick(self):
        self._ticking = True

    def run_due(self, now: float) -> float | None:
        if not self._ticking:
            return None
        self.stats["ticks"] += 1
        fps = self._wants_frames(now)
        self._precise_timer(fps > 30)
        if not self._frame():
            self._ticking = False
            return None
        return max(0.0, self._last_frame + 1.0 / max(1, fps) - time.monotonic())

    def _precise_timer(self, on: bool) -> None:
        if on != self._fast_timer:               # 1 ms timers only while something really moves (battery)
            self._fast_timer = on
            (w.winmm.timeBeginPeriod if on else w.winmm.timeEndPeriod)(1)

    # -- drawing
    def _build_items(self, now: float) -> None:
        s, m = self.scale, self.mon
        items = self._scene_items(now, (m.x / s, m.y / s, m.w / s, m.h / s), s)
        if not self.hidden:
            self._layout = self.scene.layout
        self._items = items
        self.stats["draws"] += 1
        order = [it.key for it in items]
        live = set(order)
        for k in [k for k in self._windows if k not in live]:
            lw = self._windows.pop(k)
            lw.hide()
            self._pool.append(lw)
        restack = order != self._order
        for it in items:
            lw = self._windows.get(it.key)
            if lw is None:
                lw = self._windows[it.key] = self._pool.pop() if self._pool else LayerWindow()
            restack |= lw.show(it.sprite.data, *self._px(it.sprite.x, it.sprite.y))
        self._order = order
        self._apply_input_shape()
        if restack:
            self._restack()
        while len(self._pool) > 6:
            self._pool.pop().close()

    def _restack(self) -> None:
        for k in self._order:
            lw = self._windows.get(k)
            if lw is not None:
                lw.raise_()
        for h in self._hits:
            if h.visible:
                h.raise_()

    def _keep_on_top(self) -> None:
        """Only when something really covers us: moving windows around under the pointer makes it flicker."""
        if not self.menu_open and self._text_win is None and self._covered():
            self._restack()
            still = self._covered()              # e.g. another overlay that always wins: don't fight it every second
            if still:
                self._above_us.add(still)

    def _covered(self) -> int:
        mine = {lw.hwnd for lw in (*self._windows.values(), *self._pool, *self._hits)}
        shown = [lw for lw in self._windows.values() if lw.visible]
        if not shown:
            return 0
        ours = [(*lw.pos, lw.image.shape[1], lw.image.shape[0]) for lw in shown]
        hwnd, r = shown[0].hwnd, w.wt.RECT()
        for _ in range(200):                     # walk up the z-order
            hwnd = w.user32.GetWindow(hwnd, 3)
            if not hwnd:
                return 0
            if hwnd in mine or hwnd in self._above_us or w.is_cloaked(hwnd) or not w.user32.IsWindowVisible(hwnd) or not w.user32.GetWindowRect(hwnd, ctypes.byref(r)):
                continue
            if any(r.left < x + wd and r.right > x and r.top < y + h and r.bottom > y for x, y, wd, h in ours):
                return hwnd
        return 0

    def _apply_input_shape(self, force: bool = False) -> None:
        """One nearly invisible window (alpha 1/255) per clickable rectangle; everything else is click-through."""
        rects = []
        if self._layout is not None and not self.hidden:
            for r in self._layout.hit_rects():
                x, y = self._px(r.x, r.y)
                rects.append((x, y, max(1, int(round(r.w * self.scale))), max(1, int(round(r.h * self.scale)))))
        if rects == self._hit_rects and not force:
            return
        self._hit_rects = rects
        while len(self._hits) < len(rects):
            self._hits.append(LayerWindow(self._on_hit_message))
        for h, r in itertools.zip_longest(self._hits, rects):
            if r is None:
                h.hide()
                continue
            img = np.zeros((r[3], r[2], 4), np.uint8)
            img[..., 3] = 1
            if h.show(img, r[0], r[1]):
                h.raise_()

    # -- mouse
    def _on_hit_message(self, hwnd, msg, wp, lp):
        if msg == w.WM_MOUSEACTIVATE:
            return w.MA_NOACTIVATE
        if msg not in (w.WM_MOUSEMOVE, w.WM_MOUSELEAVE, w.WM_LBUTTONDOWN, w.WM_LBUTTONUP, w.WM_RBUTTONUP):
            return None
        px, py = w.cursor_pos()
        ev = SimpleNamespace(x=px / self.scale, y=py / self.scale, button=3 if msg == w.WM_RBUTTONUP else 1,
                             x_root=px, y_root=py)
        if msg == w.WM_MOUSEMOVE:
            if not self._tracking:
                t = w.TRACKMOUSEEVENT(ctypes.sizeof(w.TRACKMOUSEEVENT), w.TME_LEAVE, hwnd, 0)
                self._tracking = bool(w.user32.TrackMouseEvent(ctypes.byref(t)))
            self._set_hover(ev.x, ev.y)
        elif msg == w.WM_MOUSELEAVE:
            self._tracking = False
            self._set_hover(None, None)
        elif msg == w.WM_LBUTTONUP:
            self._on_release(None, ev)
        else:
            self._on_click(None, ev)
        return 0

    def _poll_pointer(self) -> None:
        """Hover for the click-through cost pill."""
        L = self._layout
        if L is not None and L.cost is not None and not self.hidden:
            px, py = w.cursor_pos()
            self._set_hover(px / self.scale, py / self.scale)

    def set_hidden(self, hidden: bool):
        self._forced_hidden = hidden
        self._update_hidden()

    def _update_hidden(self) -> None:
        self.hidden = self._forced_hidden or self._dozing
        self._dirty_pending = True
        self.kick()

    def _doze(self) -> None:
        if (not self._dozing and self.status == bus.PAUSED and time.monotonic() - self._last_activity > self.DOZE_S
                and self._text_win is None and not self.menu_open and not self.annotations.snapshot()):
            self._dozing = True
            self._update_hidden()

    def wake(self) -> None:
        self._last_activity = time.monotonic()
        if self._dozing:
            self._dozing = False
            self.scene.appear(time.monotonic())
            self._update_hidden()

    def open_text_input(self):
        from .entry import TextEntry

        if self._text_win is not None:
            self._text_win.focus()
            return
        L = self._layout
        m, s = self.mon, self.scale
        top = L.bottom() * s if L is not None else m.y + 110 * s

        def closed(text: str | None):
            self._text_win = None
            if text and self.on_text:
                self.on_text(text)
        self._text_win = TextEntry(m.x + m.w // 2, int(top + 10 * s), s, closed, self.suggest)

    def close(self) -> None:
        self._precise_timer(False)
        if self.loop.frame_source is self:
            self.loop.frame_source = None
        if self._text_win is not None:
            self._text_win.close()
        for lw in [*self._windows.values(), *self._pool, *self._hits]:
            lw.close()
        self._windows.clear()
        self._pool.clear()
        self._hits.clear()


class WindowsOverlayUi(OverlayUi):
    """bus.NullUi for the backend threads: forwards every call to the overlay on the main thread."""

    def __init__(self, overlay: WindowsOverlay):
        self.o = overlay

    def _idle(self, fn, *args):
        def run():
            self.o.wake()
            fn(*args)
            self.o._dirty_pending = True
            self.o.kick()
        self.o.loop.post(run)

    def _later(self, seconds, fn):
        self.o.loop.later(seconds, fn)

    def _scale(self) -> float:
        return self.o.scale


class CalibrationBoard:
    """Full-region window for the click calibration. It must be captured, so it is not hidden from capture."""

    def __init__(self):
        self._win: LayerWindow | None = None

    def show(self, board: np.ndarray, region_xy=(0, 0)) -> None:
        self.hide()
        img = np.full((*board.shape[:2], 4), 255, np.uint8)
        img[..., :3] = board[..., ::-1]
        self._win = LayerWindow(private=False)
        self._win.show(img, int(region_xy[0]), int(region_xy[1]))
        self._win.raise_()

    def hide(self) -> None:
        if self._win is not None:
            self._win.close()
            self._win = None


__all__ = ["CalibrationBoard", "LayerWindow", "UiLoop", "WindowsOverlay", "WindowsOverlayUi", "create_window"]
