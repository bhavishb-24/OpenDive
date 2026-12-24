"""The overlay window on macOS.

A borderless, non-activating panel covers the main display above everything else, on every Space. Each scene item
(orb, pill, bubbles, cursor, annotations) is one Core Animation layer showing the same skia sprite the Linux
overlay draws, so compositing is done by the GPU and nothing runs while nothing moves.

The panel ignores the mouse, except while the USER's pointer is over one of the pill buttons. Synthetic events from
the agent are recognised (input.MAGIC) and never make it clickable.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

import objc
import Quartz
from AppKit import (NSApp, NSBackingStoreBuffered, NSBezierPath, NSColor, NSEvent, NSEventMaskLeftMouseDragged,
                    NSEventMaskMouseMoved, NSFont, NSFocusRingTypeNone, NSMakeRect, NSPanel, NSScreen, NSTextField,
                    NSView, NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorFullScreenAuxiliary,
                    NSWindowCollectionBehaviorIgnoresCycle, NSWindowCollectionBehaviorStationary,
                    NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel)
from Foundation import NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer
from PyObjCTools import AppHelper

from ... import bus, guide
from ...annotations import AnnotationLayer
from ...overlay import OverlayUi
from ...scene import DrawItem, Layout, OverlayScene, Rect
from .input import MAGIC

log = logging.getLogger("opendive.macos.overlay")

_STYLE = NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
_BEHAVIOR = (NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary
             | NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorIgnoresCycle)


def sprite_image(sp):
    """skin.Sprite (premultiplied BGRA) -> CGImage."""
    h, w = sp.data.shape[:2]
    prov = Quartz.CGDataProviderCreateWithCFData(sp.data.tobytes())
    return Quartz.CGImageCreate(w, h, 8, 32, w * 4, Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
                                Quartz.kCGImageAlphaPremultipliedFirst | Quartz.kCGBitmapByteOrder32Little, prov, None,
                                False, Quartz.kCGRenderingIntentDefault)


class _KeyPanel(NSPanel):
    """Takes the keyboard without activating OpenDive, so the user's app stays in front."""

    def canBecomeKeyWindow(self):
        return True


class _OverlayView(NSView):
    owner = None

    def acceptsFirstMouse_(self, event):
        return True

    @objc.python_method
    def _xy(self, event):
        p = event.locationInWindow()
        return p.x, self.bounds().size.height - p.y

    def mouseDown_(self, event):
        self.owner.clicked(*self._xy(event))

    def mouseUp_(self, event):
        self.owner.released()

    def rightMouseDown_(self, event):
        self.owner.right_clicked(event, self)


class _Ticker(NSObject):
    owner = None

    def tick_(self, timer):
        self.owner._tick()

    def screensChanged_(self, note):
        self.owner.fit_screen()


class MacOverlay:
    """Create and use on the main thread only. Attribute names match overlay.Overlay, which OverlayUi drives."""

    def __init__(self, cfg, on_stop: Callable, on_text: Callable, on_confirm: Callable, on_pill: Callable,
                 menu: Callable[[], object]):
        self.accent = cfg.accent
        self.annotations = AnnotationLayer()
        self.on_stop, self.on_text, self.on_confirm, self.on_pill, self.menu = on_stop, on_text, on_confirm, on_pill, menu
        self.max_fps, self.idle_fps = cfg.overlay_max_fps, cfg.overlay_idle_fps
        self.status = bus.CONNECTING
        self.cost_label = "Session cost · $0.00" if cfg.show_cost_pill else None
        self.confirm_text = None
        self.toast_text, self.toast_until = None, 0.0
        self.level = 0.0
        self.cursor_pos, self.cursor_seen, self.ripples = None, 0.0, []
        self.hidden = False
        self._dirty_pending = True
        self._layout: Layout | None = None
        self._items: list[DrawItem] = []
        self._layers: dict[str, tuple] = {}
        self._ann_cache: dict[str, tuple] = {}
        self._timer = None
        self._timer_fps = 0
        self._entry = None
        self.stats = {"frames": 0}

        self.scene = OverlayScene(cfg.accent, show_cost=cfg.show_cost_pill, ui_scale=cfg.overlay_scale)
        self.scene.idle_animation = cfg.overlay_idle_animation
        self.scene.cursor_task = False

        self.win = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 100, 100), _STYLE, NSBackingStoreBuffered, False)
        self.win.setOpaque_(False)
        self.win.setBackgroundColor_(NSColor.clearColor())
        self.win.setHasShadow_(False)
        self.win.setIgnoresMouseEvents_(True)
        self.win.setHidesOnDeactivate_(False)
        self.win.setCollectionBehavior_(_BEHAVIOR)
        self.win.setLevel_(Quartz.CGWindowLevelForKey(Quartz.kCGScreenSaverWindowLevelKey))
        self.win.setReleasedWhenClosed_(False)
        self.view = _OverlayView.alloc().initWithFrame_(NSMakeRect(0, 0, 100, 100))
        self.view.owner = self
        self.view.setLayer_(Quartz.CALayer.layer())
        self.view.setWantsLayer_(True)
        self.win.setContentView_(self.view)
        self._ticker = _Ticker.alloc().init()
        self._ticker.owner = self
        from Foundation import NSNotificationCenter

        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self._ticker, "screensChanged:", "NSApplicationDidChangeScreenParametersNotification", None)
        self.fit_screen()
        mask = NSEventMaskMouseMoved | NSEventMaskLeftMouseDragged
        self._monitors = [
            NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, self._mouse_moved),
            NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, lambda e: (self._mouse_moved(e), e)[1])]
        self.win.orderFrontRegardless()
        self.scene.appear(time.monotonic())
        self.kick()

    # ------------------------------------------------------------------ geometry
    def fit_screen(self) -> None:
        s = NSScreen.screens()[0]                         # the display with the menu bar, origin (0, 0)
        f, v = s.frame(), s.visibleFrame()
        self.size = (f.size.width, f.size.height)
        top = f.size.height - v.origin.y - v.size.height  # menu bar height, which also clears the notch
        self.scene.mon = (0, top, f.size.width)
        self.scene.scale = float(s.backingScaleFactor())
        self.scene._cache.clear()
        self._ann_cache.clear()
        self.win.setFrame_display_(f, True)
        self._dirty_pending = True
        self.kick()

    # ------------------------------------------------------------------ animation
    def kick(self) -> None:
        self._run_at(self.max_fps)

    def _run_at(self, fps: int) -> None:
        if fps == self._timer_fps:
            return
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None
        self._timer_fps = fps
        if fps > 0:
            self._timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0 / fps, self._ticker, "tick:", None, True)
            self._timer.setTolerance_(0.2 / fps)
            NSRunLoop.currentRunLoop().addTimer_forMode_(self._timer, NSRunLoopCommonModes)

    def _tick(self) -> None:
        try:
            now = time.monotonic()
            self._dirty_pending = False
            self._draw(now)
            fps = 0 if self.hidden else self.scene.desired_fps(now, self.max_fps, self.idle_fps)
            if not self.hidden and self.scene.bubbles:
                fps = max(fps, 10)                       # notice when a bubble's reading time is over
            for a in self.annotations.snapshot():
                fps = max(fps, 10 if guide.is_static(a, now) else self.max_fps if a.progress(now) < 1 else 30)
            self._run_at(fps)
        except Exception:
            log.exception("overlay frame failed")
            self._run_at(1)

    def _draw(self, now: float) -> None:
        self.stats["frames"] += 1
        items = [] if self.hidden else self._annotation_items(now) + self.scene.frame(now)
        if not self.hidden:
            self._layout = self.scene.layout
        root, H = self.view.layer(), self.size[1]
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        for z, it in enumerate(items):
            sp = it.sprite
            layer, shown = self._layers.get(it.key, (None, None))
            if layer is None:
                layer = Quartz.CALayer.layer()
                root.addSublayer_(layer)
            if shown is not sp:
                layer.setContents_(sprite_image(sp))
                layer.setContentsScale_(sp.scale)
                w, h = sp.data.shape[1] / sp.scale, sp.data.shape[0] / sp.scale
                layer.setFrame_(Quartz.CGRectMake(sp.x, H - sp.y - h, w, h))
                self._layers[it.key] = (layer, sp)
            layer.setZPosition_(z)
        live = {i.key for i in items}
        for k in [k for k in self._layers if k not in live]:
            self._layers.pop(k)[0].removeFromSuperlayer()
        Quartz.CATransaction.commit()
        self._items = items

    def _annotation_items(self, now: float) -> list[DrawItem]:
        out = []
        screen = (0, 0, *self.size)
        for a in self.annotations.snapshot():
            key = "ann-" + a.id
            sig = (round(a.opacity(now), 2), a.points[0] if a.points else None, a.bounds, a.text)
            hit = self._ann_cache.get(key)
            static = guide.is_static(a, now)
            sp = hit[1] if static and hit is not None and hit[0] == sig else \
                guide.annotation_sprite(a, self.accent, now, self.scene.scale, screen)
            self._ann_cache[key] = (sig, sp) if static else (None, sp)
            out.append(DrawItem(key, sp, Rect(sp.x, sp.y, sp.w, sp.h), not static))
        live = {i.key for i in out}
        for k in [k for k in self._ann_cache if k not in live]:
            del self._ann_cache[k]
        return out

    # ------------------------------------------------------------------ mouse
    def _mouse_moved(self, event) -> None:
        cg = event.CGEvent()
        if cg is not None and Quartz.CGEventGetIntegerValueField(cg, Quartz.kCGEventSourceUserData) == MAGIC:
            return
        p = NSEvent.mouseLocation()
        x, y = p.x, self.size[1] - p.y
        L = self._layout
        over = not self.hidden and L is not None and any(r.contains(x, y) for r in L.hit_rects())
        if self.win.ignoresMouseEvents() == over:
            self.win.setIgnoresMouseEvents_(not over)
        if L is None:
            return
        now, sc = time.monotonic(), self.scene
        changed = False
        for tw, r in ((sc.stop_hover, L.stop), (sc.cost_hover, L.cost), (sc.cost_x_hover, L.cost_x)):
            want = float(not self.hidden and r is not None and r.contains(x, y))
            changed = changed or tw.b != want
            tw.set(want, now)
        if changed:
            self.kick()

    def clicked(self, x: float, y: float) -> None:
        L = self._layout
        if L is None or self.hidden:
            return
        if L.stop.contains(x, y):
            self.scene.stop_press.set(1.0, time.monotonic())
            self.on_stop()
        elif L.yes and L.yes.contains(x, y):
            self.on_confirm(True)
        elif L.no and L.no.contains(x, y):
            self.on_confirm(False)
        elif L.cost_x and L.cost_x.contains(x, y):
            self.cost_label = self.scene.cost_label = None
        elif L.pill.contains(x, y):
            self.on_pill()
        self.kick()

    def released(self) -> None:
        self.scene.stop_press.set(0.0, time.monotonic())
        self.kick()

    def right_clicked(self, event, view) -> None:
        from AppKit import NSMenu

        NSMenu.popUpContextMenu_withEvent_forView_(self.menu(), event, view)

    def set_hidden(self, hidden: bool) -> None:
        self.hidden = hidden
        if hidden:
            self.win.setIgnoresMouseEvents_(True)
        self.kick()

    # ------------------------------------------------------------------ typed requests
    def open_text_input(self) -> None:
        if self._entry is None:
            self._entry = _TextEntry.alloc().init()
            self._entry.build(self.on_text)
        y = self._layout.bottom() + 10 if self._layout else 130
        self._entry.show(self.size[0] / 2, self.size[1] - y)


class _EntryView(NSView):
    def drawRect_(self, rect):
        NSColor.colorWithSRGBRed_green_blue_alpha_(1, 1, 1, 0.98).setFill()
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(self.bounds(), 20, 20)
        path.fill()


class _TextEntry(NSObject):
    """The small white field under the pill: Enter sends, Esc closes."""

    W, H = 480.0, 40.0

    @objc.python_method
    def build(self, on_text):
        self.on_text = on_text
        p = _KeyPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, self.W, self.H), _STYLE, NSBackingStoreBuffered, False)
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(True)
        p.setHidesOnDeactivate_(False)
        p.setCollectionBehavior_(_BEHAVIOR)
        p.setLevel_(Quartz.CGWindowLevelForKey(Quartz.kCGScreenSaverWindowLevelKey))
        p.setReleasedWhenClosed_(False)
        p.setDelegate_(self)
        view = _EntryView.alloc().initWithFrame_(NSMakeRect(0, 0, self.W, self.H))
        f = NSTextField.alloc().initWithFrame_(NSMakeRect(18, 9, self.W - 36, 22))
        f.setBezeled_(False)
        f.setDrawsBackground_(False)
        f.setFocusRingType_(NSFocusRingTypeNone)
        f.setFont_(NSFont.systemFontOfSize_(15))
        f.setTextColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(0.11, 0.11, 0.12, 1))
        from AppKit import NSAttributedString, NSFontAttributeName, NSForegroundColorAttributeName

        f.setPlaceholderAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
            "Ask OpenDive…", {NSFontAttributeName: NSFont.systemFontOfSize_(15), NSForegroundColorAttributeName:
                              NSColor.colorWithSRGBRed_green_blue_alpha_(0.45, 0.45, 0.47, 1)}))
        f.setAccessibilityLabel_("Ask OpenDive")
        f.cell().setUsesSingleLineMode_(True)
        f.cell().setScrollable_(True)
        f.setDelegate_(self)
        view.addSubview_(f)
        p.setContentView_(view)
        self.panel, self.field = p, f

    @objc.python_method
    def show(self, cx, top):
        self.field.setStringValue_("")
        self.panel.setFrameOrigin_((cx - self.W / 2, top - self.H))
        self.panel.makeKeyAndOrderFront_(None)
        self.panel.makeFirstResponder_(self.field)

    def control_textView_doCommandBySelector_(self, control, view, sel):
        name = sel if isinstance(sel, str) else sel.decode()
        if name == "insertNewline:":
            text = str(self.field.stringValue()).strip()
            self.panel.orderOut_(None)                   # keyboard goes back to the user's app first
            if text:
                self.on_text(text)
            return True
        if name == "cancelOperation:":
            self.panel.orderOut_(None)
            return True
        return False

    def windowDidResignKey_(self, note):
        self.panel.orderOut_(None)


class MacOverlayUi(OverlayUi):
    """Thread-safe front of the overlay: the Linux implementation, marshalled onto the Cocoa main thread."""

    def __init__(self, overlay: MacOverlay):
        self.o = overlay

    def _idle(self, fn, *args):
        def run():
            fn(*args)
            self.o._dirty_pending = True
            self.o.kick()
        AppHelper.callAfter(run)

    def _scale(self) -> float:
        return 1.0                                       # screen coordinates are already logical points

    def set_level(self, level):
        self._idle(super().set_level, level)

    def set_sticky_status(self, status):
        """"Recording…" stays up while the user demonstrates something; None goes back to normal."""
        self.sticky = status
        self.set_status(status or self.idle())

    @staticmethod
    def idle() -> str:                                   # app.py: what the pill says when nothing runs
        return bus.READY

    def set_plan(self, plan):
        import copy

        plan = copy.deepcopy(plan)                       # the engine keeps changing its own

        def f():
            now = time.monotonic()
            self.o.scene.set_plan(plan, now)
            if self.o.scene.plan_close_at != float("inf"):
                AppHelper.callLater(max(0.0, self.o.scene.plan_close_at - now) + 0.02, self.o.kick)
        self._idle(f)

    def exclusion_rects(self):
        return []                                        # our windows are not in the captured frames at all
