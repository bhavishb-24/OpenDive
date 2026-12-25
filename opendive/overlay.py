"""Always-on-top, click-through overlay (GTK3 window, skia-rendered sprites; cairo fallback).

One transparent ARGB POPUP window (override-redirect on X11) covers the virtual screen:
  * top-centre: the breathing orb, the status pill ("Listening" + black stop button), the optional
    "x  Session cost · $0.42" pill, reply bubbles and toasts
  * the agent cursor halo, click ripples and the guide/annotation layer
The X input shape is limited to the pill buttons (same set as v0.1), so every other pixel is
click-through. A compositor is required for transparency (xfwm4 compositing, GNOME, or picom).

v0.2 rendering: every element is a small skia sprite (scene.py / skin.py / guide.py), only dirty
regions are redrawn, static sprites are cached, and the frame rate adapts: up to 60 fps during
transitions, 30 fps for the breathing orb, 0 when paused. A watchdog falls back to a GLib timer if
the GDK frame clock ever stops ticking, and GDK frame-sync is disabled for this override-redirect
window so no compositor can stall it.
"""
from __future__ import annotations

import dataclasses
import logging
import math
import threading
import time
from typing import Callable

from . import bus
from .annotations import AnnotationLayer, hex_to_rgb, render_annotations
from .orb import render_loop, render_orb, to_cairo_argb32
from .scene import (COST_H, ORB_SURFACE, PILL_H, STOP_D, DrawItem, Layout, OverlayScene, Rect,  # noqa: F401
                    compute_layout)

log = logging.getLogger("opendive.overlay")


def _rounded(cr, r: Rect, rad: float) -> None:
    x, y, w, h = r.x, r.y, r.w, r.h
    rad = min(rad, h / 2, w / 2)
    cr.new_sub_path()
    cr.arc(x + w - rad, y + rad, rad, -math.pi / 2, 0)
    cr.arc(x + w - rad, y + h - rad, rad, 0, math.pi / 2)
    cr.arc(x + rad, y + h - rad, rad, math.pi / 2, math.pi)
    cr.arc(x + rad, y + rad, rad, math.pi, 1.5 * math.pi)
    cr.close_path()


class OrbFrames:
    """Legacy (no skia) renderer: pre-renders one animation loop per state in a background thread."""

    def __init__(self, accent: str, size: int = int(ORB_SURFACE), fps: int = 30):
        self.accent, self.size, self.fps = accent, size, fps
        self._loops: dict[str, list] = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._prerender, daemon=True).start()

    def _prerender(self):
        for st in ("listening", "working", "thinking", "paused"):
            frames = render_loop(self.size, st, self.accent, self.fps)
            with self._lock:
                self._loops[st] = frames

    def frame(self, state: str, t: float):
        with self._lock:
            loop = self._loops.get(state) or self._loops.get("listening")
        if loop:
            return loop[int(t * self.fps) % len(loop)]
        return to_cairo_argb32(render_orb(self.size, t, state, self.accent))


class Overlay:
    """Owns the GTK window. Create and use only on the GTK main thread."""

    def __init__(self, accent: str = "#FF6B4A", annotations: AnnotationLayer | None = None,
                 on_stop: Callable[[], None] | None = None, on_text: Callable[[str], None] | None = None,
                 on_confirm: Callable[[bool], None] | None = None, show_cost: bool = True,
                 on_menu: Callable[[object], None] | None = None, renderer: str = "auto",
                 max_fps: int = 60, idle_fps: int = 30, ui_scale: float = 1.0, idle_animation: bool = True):
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import Gdk, GLib, Gtk  # noqa: F401

        from . import skin

        self.Gtk, self.Gdk, self.GLib = Gtk, Gdk, GLib
        self.accent = accent
        self.annotations = annotations if annotations is not None else AnnotationLayer()   # v0.1: an EMPTY layer is falsy -> engine drew into a private layer the overlay never showed
        self.on_stop, self.on_text, self.on_confirm, self.on_menu = on_stop, on_text, on_confirm, on_menu
        self.max_fps, self.idle_fps = max(1, int(max_fps)), max(1, int(idle_fps))
        self.use_skia = skin.available() and renderer != "cairo"
        if not self.use_skia:
            log.warning("skia-python not available (%s): using the basic cairo renderer. "
                        "Install it with: ~/Downloads/opendive/.venv/bin/pip install skia-python",
                        skin.unavailable_reason() or renderer)
        self.status = bus.CONNECTING
        self.cost_label: str | None = "Session cost · $0.00" if show_cost else None
        self.confirm_text: str | None = None
        self.toast_text: str | None = None
        self.toast_until = 0.0
        self.level = 0.0
        self.cursor_pos: tuple[int, int] | None = None
        self.cursor_seen = 0.0
        self.ripples: list[tuple[float, int, int]] = []
        self.hidden = False
        self.t0 = time.monotonic()
        self._layout: Layout | None = None
        self._input_shape_key = None
        self._bounding_key = None
        self._text_win = None
        self.scene = OverlayScene(accent, show_cost=show_cost, ui_scale=ui_scale) if self.use_skia else None
        if self.scene is not None:
            self.scene.idle_animation = idle_animation
            self.scene.cursor_task = False         # v0.3: cursor visibility follows the running task
        self.orbs = None if self.use_skia else OrbFrames(accent)
        self._items: list[DrawItem] = []
        self._ann_cache: dict[str, tuple] = {}
        self._ticking = False
        self._tick_id = None
        self._timer_id = None
        self._timer_mode = False
        self._last_frame = 0.0
        self._last_tick = 0.0
        self.stats = {"frames": 0, "draws": 0, "ticks": 0, "fps": 0.0, "mode": "frame-clock"}
        self._fps_window = (time.monotonic(), 0)

        screen = Gdk.Screen.get_default()
        self.screen = screen
        from .platforms.linux.wayland import apply_layer_shell, layer_shell_usable

        self.layer_shell = layer_shell_usable()            # v0.4: native Wayland (wlroots / KDE); False on X11
        # X11: override-redirect POPUP above normal windows, no WM frame/shadow. Layer-shell needs a toplevel.
        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL if self.layer_shell else Gtk.WindowType.POPUP)
        if self.layer_shell:
            self.layer_shell = apply_layer_shell(self.win)
        self.win.set_app_paintable(True)
        visual = screen.get_rgba_visual()
        self.composited = bool(visual is not None and screen.is_composited())
        if not self.composited:
            log.warning("No compositor / RGBA visual: the overlay cannot be transparent. On XFCE enable it with "
                        "`xfconf-query -c xfwm4 -p /general/use_compositing -s true` (or run `opendive doctor --fix`); "
                        "on other window managers run `picom &`.")
        if visual is not None:
            self.win.set_visual(visual)
        self.win.set_keep_above(True)
        self.win.stick()
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_accept_focus(False)
        self.win.set_decorated(False)
        self.win.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.win.move(0, 0)
        self.win.resize(screen.get_width(), screen.get_height())
        self.win.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                            | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.win.connect("draw", self._on_draw)
        self.win.connect("button-press-event", self._on_click)
        self.win.connect("button-release-event", self._on_release)
        self.win.connect("motion-notify-event", self._on_motion)
        self.win.connect("leave-notify-event", self._on_leave)
        self.win.connect("realize", self._on_realize)
        screen.connect("size-changed", self._on_screen_changed)
        screen.connect("monitors-changed", self._on_screen_changed)
        screen.connect("composited-changed", self._on_composited_changed)
        self.win.show_all()
        if self.scene is not None:
            self.scene.scale = float(self.win.get_scale_factor() or 1)
            self.scene.appear(time.monotonic())
        self.kick()
        GLib.timeout_add(1000, self._keep_on_top)          # v0.3: 1 Hz (was 2 Hz)
        GLib.timeout_add(1000, self._watchdog)
        if show_cost:
            GLib.timeout_add(200, self._poll_pointer)       # v0.3: 5 Hz, and only when the cost pill exists

    # ------------------------------------------------------------------ setup / geometry
    def _on_realize(self, *_):
        gw = self.win.get_window()
        # GDK frame-sync waits for _NET_WM_FRAME_DRAWN from the compositor; some compositors never send it
        # for override-redirect windows, which freezes animation after the first frame. Turn it off.
        try:
            import gi

            gi.require_version("GdkX11", "3.0")
            from gi.repository import GdkX11

            if isinstance(gw, GdkX11.X11Window):
                gw.set_frame_sync_enabled(False)
        except Exception as e:  # pragma: no cover - host dependent
            log.debug("frame sync toggle unavailable: %s", e)
        self._apply_input_shape(force=True)

    def _primary(self):
        disp = self.Gdk.Display.get_default()
        mon = disp.get_primary_monitor() or disp.get_monitor(0)
        return mon.get_geometry()

    def _on_screen_changed(self, screen):
        self.win.resize(screen.get_width(), screen.get_height())
        if self.scene is not None:
            self.scene.scale = float(self.win.get_scale_factor() or 1)
            self.scene._cache.clear()
        self._ann_cache.clear()
        self._apply_input_shape(force=True)
        self.win.queue_draw()
        self.kick()

    def _on_composited_changed(self, screen):
        was = self.composited
        self.composited = bool(screen.get_rgba_visual() is not None and screen.is_composited())
        if was != self.composited:
            log.info("compositing %s", "enabled" if self.composited else "disabled")
            if self.composited:
                self.win.shape_combine_region(None)
                self._bounding_key = None
            self.win.queue_draw()
            self.kick()

    def _text_width(self, cr, text: str, size: float = 13.0, weight: str = "Medium") -> float:
        from gi.repository import Pango, PangoCairo

        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription(f"Sans {weight} {size}"))
        layout.set_text(text, -1)
        return layout.get_pixel_size()[0]

    def _apply_input_shape(self, force: bool = False):
        import cairo

        gw = self.win.get_window()
        if gw is None or self._layout is None or self.hidden:
            if gw is not None and (force or self.hidden):
                self.win.input_shape_combine_region(cairo.Region())   # fully click-through until laid out
                self._input_shape_key = None
            return
        rects = [r.int_tuple() for r in self._layout.hit_rects()]
        key = tuple(rects)
        if key == self._input_shape_key and not force:
            return
        self._input_shape_key = key
        region = cairo.Region([cairo.RectangleInt(*r) for r in rects])
        self.win.input_shape_combine_region(region)

    def _apply_bounding_shape(self, items: list[DrawItem]):
        """Without a compositor, cut the window to the opaque pixels we draw (no black full-screen box).

        Pixel-accurate per row (alpha > 50%); soft shadows/glows are lost, which is the best X11 can do
        without compositing. Enable the compositor for the real look (`opendive doctor --fix`)."""
        import cairo

        key = tuple(id(i.sprite) for i in items)
        if key == self._bounding_key:
            return
        self._bounding_key = key
        rects = []
        for it in items:
            rects += _opaque_rects(it.sprite)
        self.win.shape_combine_region(cairo.Region([cairo.RectangleInt(*r) for r in rects]) if rects else cairo.Region())

    menu_open = False

    def _keep_on_top(self):
        gw = self.win.get_window()
        if gw is not None and not self.menu_open:
            gw.raise_()
        return True

    # ------------------------------------------------------------------ animation driver
    def kick(self):
        """Something changed: make sure frames are being produced (GTK thread)."""
        if self._timer_mode:
            return
        if not self._ticking:
            self._ticking = True
            self._last_tick = time.monotonic()
            self._tick_id = self.win.add_tick_callback(self._tick)

    def _tick(self, widget, clock):
        self._last_tick = time.monotonic()
        self.stats["ticks"] += 1
        keep = self._frame()
        if not keep:
            self._ticking = False
            self._tick_id = None
        return keep

    def _timer_frame(self):
        keep = self._frame()
        # keep the timer alive even when idle (cheap at the idle rate); it is the fallback driver
        return True if keep or self._timer_mode else False

    def _watchdog(self):
        now = time.monotonic()
        t0, n = self._fps_window
        if now - t0 >= 1.0:
            self.stats["fps"] = (self.stats["frames"] - n) / (now - t0)
            self._fps_window = (now, self.stats["frames"])
        if self._ticking and not self._timer_mode and now - self._last_tick > 1.5:
            log.warning("GDK frame clock stalled (no tick for %.1fs); switching to timer-driven animation",
                        now - self._last_tick)
            self._timer_mode = True
            self.stats["mode"] = "timer"
            if self._tick_id is not None:
                try:
                    self.win.remove_tick_callback(self._tick_id)
                except Exception:
                    pass
            self._timer_id = self.GLib.timeout_add(max(8, int(1000 / self.max_fps)), self._timer_frame)
        return True

    def _wants_frames(self, now: float) -> int:
        if self.hidden:
            return 0
        anns = self.annotations.snapshot()
        if self.scene is None:
            busy = bool(anns) or (self.cursor_pos and now - self.cursor_seen < 1.6) or self.ripples
            return self.max_fps if busy else self.idle_fps
        from . import guide

        fps = self.scene.desired_fps(now, self.max_fps, self.idle_fps)
        for a in anns:
            if not guide.is_static(a, now):
                fps = max(fps, self.max_fps if a.progress(now) < 1 or a.kind == "pointer" and now - a.created < 0.8
                          else self.idle_fps)
        return fps

    def _frame(self) -> bool:
        """Produce one frame if due. Returns False when nothing animates (driver may sleep)."""
        now = time.monotonic()
        fps = self._wants_frames(now)
        if self.scene is None:
            return self._legacy_frame(now, fps)
        if fps <= 0 and self._items and not self._dirty_pending:
            return False
        if fps > 0 and now - self._last_frame < 1.0 / fps - 0.004:
            return True
        self._last_frame = now
        self._dirty_pending = False
        self.stats["frames"] += 1
        self._build_items(now)
        return fps > 0

    _dirty_pending = True

    def _scene_items(self, now: float, mon: tuple[float, float, float, float], s: float) -> list[DrawItem]:
        """Everything to draw, bottom to top. `mon` = the overlay's monitor in logical px, `s` = device px per
        logical px. Toolkit-independent (the Windows overlay uses it too)."""
        from . import guide

        sc = self.scene
        sc.mon = mon[:3]
        if self.hidden:
            return []
        items: list[DrawItem] = sc.frame(now)
        ann_items = []
        for a in self.annotations.snapshot():
            la = _to_logical(a, s)
            static = guide.is_static(a, now)
            key = "ann-" + a.id
            hit = self._ann_cache.get(key)
            sig = (round(a.opacity(now), 2), la.points[0] if la.points else None, la.bounds, la.text)
            if static and hit is not None and hit[0] == sig:
                sp = hit[1]
            else:
                sp = guide.annotation_sprite(la, self.accent, now, sc.scale, mon)
                if static:
                    self._ann_cache[key] = (sig, sp)
            ann_items.append(DrawItem(key, sp, Rect(sp.x, sp.y, sp.w, sp.h), not static))
        live = {i.key for i in ann_items}
        for k in [k for k in self._ann_cache if k not in live]:
            del self._ann_cache[k]
        return ann_items + items               # annotations under the orb/pill

    def _build_items(self, now: float) -> None:
        sc = self.scene
        g = self._primary()
        items = self._scene_items(now, (g.x, g.y, g.width, g.height), float(self.win.get_scale_factor() or 1))
        self._layout = sc.layout if not self.hidden else self._layout
        self._apply_input_shape()
        # damage: union of old and new rects of every item whose sprite changed
        old = {i.key: i for i in self._items}
        new = {i.key: i for i in items}
        damage: list[Rect] = []
        for k, it in new.items():
            o = old.get(k)
            if o is None or o.sprite is not it.sprite:
                damage.append(it.rect if o is None else it.rect.union(o.rect))
        for k, o in old.items():
            if k not in new:
                damage.append(o.rect)
        self._items = items
        if not self.composited:
            self._apply_bounding_shape(items)
        for r in damage:
            x, y, w, h = r.inflate(1).int_tuple()
            self.win.queue_draw_area(x, y, w, h)

    # ------------------------------------------------------------------ drawing
    def _on_draw(self, widget, cr):
        import cairo

        self.stats["draws"] += 1
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        if self.scene is None:
            return self._legacy_draw(cr)
        x1, y1, x2, y2 = cr.clip_extents()
        clip = Rect(x1, y1, x2 - x1, y2 - y1)
        for it in self._items:
            if not it.rect.intersects(clip):
                continue
            sp = it.sprite
            arr = sp.data
            h, w = arr.shape[:2]
            surf = cairo.ImageSurface.create_for_data(memoryview(arr), cairo.FORMAT_ARGB32, w, h, w * 4)
            try:
                surf.set_device_scale(sp.scale, sp.scale)
            except AttributeError:  # pragma: no cover - very old pycairo
                pass
            cr.set_source_surface(surf, sp.x, sp.y)
            cr.paint()
        return True

    # ------------------------------------------------------------------ input
    def _on_click(self, widget, event):
        L = self._layout
        if L is None or self.hidden:
            return False
        x, y = event.x, event.y
        now = time.monotonic()
        if getattr(event, "button", 1) == 3 and (L.pill.contains(x, y) or (L.cost and L.cost.contains(x, y))):
            if self.on_menu:
                self.on_menu(event)
            return True
        if L.stop.contains(x, y):
            if self.scene is not None:
                self.scene.stop_press.set(1.0, now)
                self.kick()
            if self.on_stop:
                self.on_stop()
        elif L.yes and L.yes.contains(x, y):
            if self.on_confirm:
                self.on_confirm(True)
        elif L.no and L.no.contains(x, y):
            if self.on_confirm:
                self.on_confirm(False)
        elif L.cost_x and L.cost_x.contains(x, y):
            self.cost_label = None
            if self.scene is not None:
                self.scene.cost_label = None
            self._apply_input_shape(force=True)
            self.kick()
        elif L.pill.contains(x, y):
            self.open_text_input()
        return True

    def _on_release(self, widget, event):
        if self.scene is not None:
            self.scene.stop_press.set(0.0, time.monotonic())
            self.kick()
        return True

    def _set_hover(self, x: float | None, y: float | None):
        if self.scene is None or self._layout is None:
            return
        L, now = self._layout, time.monotonic()
        inside_stop = x is not None and L.stop.inflate(2).contains(x, y)
        inside_cost = x is not None and L.cost is not None and L.cost.contains(x, y)
        inside_x = x is not None and L.cost_x is not None and L.cost_x.contains(x, y)
        sc = self.scene
        changed = (sc.stop_hover.b != float(inside_stop) or sc.cost_hover.b != float(inside_cost)
                   or sc.cost_x_hover.b != float(inside_x))
        sc.stop_hover.set(1.0 if inside_stop else 0.0, now)
        if inside_cost and sc.cost_hover.b < 0.5:
            sc.cost_hover.set(1.0, now)
        elif not inside_cost:
            sc.cost_hover.set(0.0, now)
        sc.cost_x_hover.set(1.0 if inside_x else 0.0, now)
        if changed:
            self.kick()

    def _on_motion(self, widget, event):
        self._set_hover(event.x, event.y)
        return False

    def _on_leave(self, widget, event):
        self._set_hover(None, None)
        return False

    def _poll_pointer(self):
        """Hover for the (click-through) cost pill tooltip: poll the pointer at 10 Hz, no input region needed."""
        if self.scene is None or self._layout is None or self.hidden:
            return True
        try:
            gw = self.win.get_window()
            dev = self.Gdk.Display.get_default().get_default_seat().get_pointer()
            _, x, y, _ = gw.get_device_position(dev)
            self._set_hover(x, y)
        except Exception:
            pass
        return True

    def set_hidden(self, hidden: bool):
        self.hidden = hidden
        self._dirty_pending = True
        self._apply_input_shape(force=True)
        self.win.queue_draw()
        self.kick()

    def open_text_input(self):
        """Small focused entry under the pill for typed requests (Enter to send, Esc to close)."""
        Gtk, Gdk = self.Gtk, self.Gdk
        if self._text_win is not None:
            self._text_win.present()
            return
        w = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        w.set_decorated(False)
        w.set_keep_above(True)
        w.set_skip_taskbar_hint(True)
        w.set_skip_pager_hint(True)
        w.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        w.set_name("opendive-entry")
        visual = w.get_screen().get_rgba_visual()
        if visual is not None and self.composited:
            w.set_visual(visual)
            w.set_app_paintable(True)
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            #opendive-entry { background: transparent; }
            #opendive-entry entry { font-family: Inter, Cantarell, sans-serif; font-size: 14px; color: #1d1d1f;
                background: rgba(255,255,255,0.98); border-radius: 15px; border: 1px solid rgba(0,0,0,0.08);
                padding: 8px 14px; min-height: 18px; box-shadow: none; caret-color: #FF6B4A; }
            #opendive-entry entry:focus { border-color: rgba(255,107,74,0.55); }
        """)
        w.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        entry = Gtk.Entry()
        entry.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        entry.set_placeholder_text("Ask OpenDive…  (Enter to send, Esc to close)")
        entry.set_width_chars(48)
        box = Gtk.Box()
        box.set_border_width(6)
        box.add(entry)
        w.add(box)
        g = self._primary()
        L = self._layout
        y = int((L.bottom() + 10) if L else 120)
        w.move(int(g.x + g.width / 2 - 230), y)

        def close(*_):
            self._text_win = None
            w.destroy()

        def on_key(_w, ev):
            if ev.keyval == Gdk.KEY_Escape:
                close()
                return True
            return False

        def on_activate(e):
            text = e.get_text().strip()
            close()
            if text and self.on_text:
                self.on_text(text)

        entry.connect("activate", on_activate)
        w.connect("key-press-event", on_key)
        w.connect("focus-out-event", lambda *_: (close(), False)[1])
        w.show_all()
        # xfwm4 focus-stealing prevention: present with the X server time of "now"
        try:
            import gi

            gi.require_version("GdkX11", "3.0")
            from gi.repository import GdkX11

            w.present_with_time(GdkX11.x11_get_server_time(w.get_window()))
        except Exception:
            w.present()
        entry.grab_focus()
        self._text_win = w

    # ------------------------------------------------------------------ legacy cairo renderer (no skia)
    def _legacy_frame(self, now: float, fps: int) -> bool:
        if now - self._last_frame < 1.0 / max(1, fps) - 0.004:
            return True
        self._last_frame = now
        self.stats["frames"] += 1
        busy = bool(self.annotations.snapshot()) or (self.cursor_pos and now - self.cursor_seen < 1.6) or self.ripples
        if busy or self._layout is None:
            self.win.queue_draw()
        else:
            L = self._layout
            top = 0
            bottom = int(L.bottom() + 60)
            left = int(min(L.orb.x, (L.cost or L.pill).x) - 20)
            right = int(max(L.orb.x + L.orb.w, (L.cost or L.pill).x + (L.cost or L.pill).w) + 20)
            self.win.queue_draw_area(left, top, right - left, bottom - top)
        return True

    def _state_key(self) -> str:
        s = self.status
        if s == bus.WORKING:
            return "working"
        if s in (bus.THINKING, bus.CONNECTING, bus.CONFIRM):
            return "thinking"
        if s == bus.PAUSED:
            return "paused"
        return "listening"

    def _legacy_draw(self, cr):
        import cairo

        if self.hidden:
            return True
        now = time.monotonic()
        t = now - self.t0
        render_annotations(cr, self.annotations.snapshot(), self.accent, now)
        self._draw_cursor(cr, now)
        g = self._primary()
        pill_text = self.status
        pw = self._text_width(cr, pill_text)
        cw = self._text_width(cr, self.cost_label, 12, "Medium") if self.cost_label else None
        self._layout = compute_layout(g.x, g.y, g.width, pw, cw, confirm=self.confirm_text is not None)
        L = self._layout
        self._apply_input_shape()
        data = self.orbs.frame(self._state_key(), t)
        surf = cairo.ImageSurface.create_for_data(memoryview(data), cairo.FORMAT_ARGB32, data.shape[1], data.shape[0], data.shape[1] * 4)
        cr.save()
        s = 1.0 + min(0.04, self.level * 0.2)
        cx, cy = L.orb.x + L.orb.w / 2, L.orb.y + L.orb.h / 2
        cr.translate(cx, cy)
        cr.scale(s * L.orb.w / data.shape[1], s * L.orb.h / data.shape[0])
        cr.translate(-data.shape[1] / 2, -data.shape[0] / 2)
        cr.set_source_surface(surf, 0, 0)
        cr.paint()
        cr.restore()
        self._draw_pill(cr, L, pill_text)
        if self.confirm_text is not None:
            self._draw_confirm(cr, L)
        if self.cost_label and L.cost:
            self._draw_cost(cr, L)
        if self.toast_text and now < self.toast_until:
            self._draw_toast(cr, L, self.toast_text)
        return True

    def _shadow(self, cr, r: Rect, rad: float):
        for i, a in enumerate((0.05, 0.04, 0.03, 0.02)):
            grow = 1.5 + i * 2
            _rounded(cr, Rect(r.x - grow, r.y - grow + 2, r.w + 2 * grow, r.h + 2 * grow), rad + grow)
            cr.set_source_rgba(0, 0, 0, a)
            cr.fill()

    def _draw_text(self, cr, text, x, y_center, size=13.0, rgba=(0.29, 0.29, 0.31, 1), weight="Medium"):
        from gi.repository import Pango, PangoCairo

        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription(f"Sans {weight} {size}"))
        layout.set_text(text, -1)
        _, h = layout.get_pixel_size()
        cr.set_source_rgba(*rgba)
        cr.move_to(x, y_center - h / 2)
        PangoCairo.show_layout(cr, layout)

    def _draw_pill(self, cr, L: Layout, text: str):
        p = L.pill
        self._shadow(cr, p, p.h / 2)
        _rounded(cr, p, p.h / 2)
        cr.set_source_rgba(1, 1, 1, 0.98)
        cr.fill()
        self._draw_text(cr, text, p.x + 12, p.y + p.h / 2)
        s = L.stop
        cr.arc(s.x + s.w / 2, s.y + s.h / 2, s.w / 2, 0, 2 * math.pi)
        cr.set_source_rgba(0.04, 0.04, 0.045, 1)
        cr.fill()
        sq = 7
        _rounded(cr, Rect(s.x + (s.w - sq) / 2, s.y + (s.h - sq) / 2, sq, sq), 1.7)
        cr.set_source_rgba(1, 1, 1, 1)
        cr.fill()

    def _draw_cost(self, cr, L: Layout):
        c = L.cost
        self._shadow(cr, c, c.h / 2)
        _rounded(cr, c, c.h / 2)
        cr.set_source_rgba(1, 1, 1, 0.96)
        cr.fill()
        x0, y0 = c.x + 16, c.y + c.h / 2
        cr.set_source_rgba(0.47, 0.47, 0.49, 1)
        cr.set_line_width(1.4)
        cr.move_to(x0 - 3.6, y0 - 3.6); cr.line_to(x0 + 3.6, y0 + 3.6)
        cr.move_to(x0 + 3.6, y0 - 3.6); cr.line_to(x0 - 3.6, y0 + 3.6)
        cr.stroke()
        self._draw_text(cr, self.cost_label, c.x + 30, y0, 12, (0.16, 0.16, 0.17, 1))

    def _draw_confirm(self, cr, L: Layout):
        r, g, b = hex_to_rgb(self.accent)
        for rect, label, fill in ((L.yes, "Yes", (r, g, b, 1)), (L.no, "No", (1, 1, 1, 0.97))):
            self._shadow(cr, rect, rect.h / 2)
            _rounded(cr, rect, rect.h / 2)
            cr.set_source_rgba(*fill)
            cr.fill()
            tw = self._text_width(cr, label, 12, "Bold")
            col = (1, 1, 1, 1) if label == "Yes" else (0.13, 0.13, 0.14, 1)
            self._draw_text(cr, label, rect.x + (rect.w - tw) / 2, rect.y + rect.h / 2, 12, col, "Bold")
        if self.confirm_text:
            self._draw_toast(cr, L, self.confirm_text, y=L.bottom() + 8)

    def _draw_toast(self, cr, L: Layout, text: str, y: float | None = None):
        text = text if len(text) < 110 else text[:107] + "…"
        tw = self._text_width(cr, text, 13, "Bold")
        cx = L.pill.x + L.pill.w / 2
        y = y if y is not None else L.bottom() + 10
        r = Rect(cx - tw / 2 - 16, y, tw + 32, 34)
        _rounded(cr, r, 17)
        cr.set_source_rgba(0.04, 0.04, 0.045, 0.92)
        cr.fill()
        self._draw_text(cr, text, r.x + 16, r.y + 17, 13, (1, 1, 1, 1), "Bold")

    def _draw_cursor(self, cr, now: float):
        import cairo

        r, g, b = hex_to_rgb(self.accent)
        self.ripples = [(t0, x, y) for (t0, x, y) in self.ripples if now - t0 < 0.6]
        for t0, x, y in self.ripples:
            k = (now - t0) / 0.6
            cr.arc(x, y, 6 + 22 * k, 0, 2 * math.pi)
            cr.set_source_rgba(r, g, b, 0.55 * (1 - k))
            cr.set_line_width(2.4)
            cr.stroke()
        if not self.cursor_pos:
            return
        age = now - self.cursor_seen
        if age > 1.6:
            return
        a = 1.0 if age < 1.0 else max(0.0, 1 - (age - 1.0) / 0.6)
        x, y = self.cursor_pos
        pat = cairo.RadialGradient(x, y, 0, x, y, 20)
        pat.add_color_stop_rgba(0, r, g, b, 0.30 * a)
        pat.add_color_stop_rgba(1, r, g, b, 0)
        cr.arc(x, y, 20, 0, 2 * math.pi)
        cr.set_source(pat)
        cr.fill()
        cr.save()
        cr.translate(x + 2, y + 2)
        cr.move_to(0, 0); cr.line_to(0, 15); cr.line_to(4, 11.5); cr.line_to(7, 17.5)
        cr.line_to(9.2, 16.6); cr.line_to(6.4, 10.7); cr.line_to(11.4, 10.5); cr.close_path()
        cr.set_source_rgba(r, g, b, a)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.9 * a)
        cr.set_line_width(1.2)
        cr.stroke()
        cr.restore()


_OPAQUE_CACHE: dict = {}


def _opaque_rects(sp) -> list[tuple[int, int, int, int]]:
    """Logical-pixel rectangles (row runs) covering the sprite's pixels with alpha > 50%."""
    hit = _OPAQUE_CACHE.get(id(sp))
    if hit is not None and hit[0] is sp:
        return hit[1]
    import numpy as np

    a = sp.data[..., 3] > 128
    s = sp.scale
    out = []
    step = max(1, int(round(s)))
    for y in range(0, a.shape[0], step):
        row = a[y]
        if not row.any():
            continue
        d = np.diff(np.concatenate(([0], row.view(np.int8), [0])))
        starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
        for x0, x1 in zip(starts, ends):
            out.append((int(sp.x + x0 / s), int(sp.y + y / s), max(1, int((x1 - x0) / s)), 1))
    if len(_OPAQUE_CACHE) > 64:
        _OPAQUE_CACHE.clear()
    _OPAQUE_CACHE[id(sp)] = (sp, out)
    return out


def _to_logical(a, s: float):
    """Annotations are stored in X screen pixels; the GTK window works in logical px (GDK_SCALE)."""
    if s == 1.0:
        return a
    return dataclasses.replace(a, points=[(x / s, y / s) for x, y in a.points],
                               bounds=tuple(v / s for v in a.bounds) if a.bounds else None, radius=a.radius / s)


class OverlayUi(bus.NullUi):
    """Thread-safe bus.NullUi implementation that forwards to the GTK overlay."""

    def __init__(self, overlay: Overlay):
        self.o = overlay
        from gi.repository import GLib

        self.GLib = GLib

    def _idle(self, fn, *args):
        def run():
            fn(*args)
            self.o._dirty_pending = True
            self.o.kick()
            return False
        self.GLib.idle_add(run)

    _scale_cache = 1.0

    def _scale(self) -> float:
        """Window scale factor. GTK may only be touched on its own thread: other threads get the cached value
        (v0.2 called get_scale_factor() from the grounding/capture threads)."""
        import threading

        if threading.current_thread() is not threading.main_thread():
            return self._scale_cache
        try:
            self._scale_cache = float(self.o.win.get_scale_factor() or 1)
        except Exception:
            pass
        return self._scale_cache

    sticky = None

    def set_sticky_status(self, status):
        self.sticky = status
        self.set_status(status or bus.LISTENING)

    def set_status(self, status):
        if self.sticky and status != bus.PAUSED:
            status = self.sticky                 # v0.4: "Recording…" stays up while you demonstrate

        def f():
            self.o.status = status
            if self.o.scene is not None:
                self.o.scene.set_status(status, time.monotonic())
        self._idle(f)

    def set_cost(self, label):
        def f():
            if self.o.cost_label is not None:
                self.o.cost_label = label
                if self.o.scene is not None:
                    self.o.scene.cost_label = label
        self._idle(f)

    def set_model(self, label):
        def f():
            if self.o.scene is not None:
                self.o.scene.model_label = label
        self._idle(f)

    _cursor_pending = None

    def agent_cursor(self, x, y):
        # called at ~240 Hz during glides: keep only the newest position, one idle callback at a time
        first = self._cursor_pending is None
        self._cursor_pending = (x, y)
        if not first:
            return

        def f():
            pos, self._cursor_pending = self._cursor_pending, None
            if pos is None:
                return
            x, y = pos
            s = self._scale()
            self.o.cursor_pos = (x, y)
            self.o.cursor_seen = time.monotonic()
            if self.o.scene is not None:
                self.o.scene.cursor = (x / s, y / s)
                self.o.scene.cursor_seen = self.o.cursor_seen
        self._idle(f)

    def task_cursor(self, on: bool):
        """v0.3: fade OpenDive's Ember cursor in while a task runs, out when it is done."""
        def f():
            if self.o.scene is not None:
                self.o.scene.set_task_cursor(on, time.monotonic())
                if on:
                    self.o.scene.cursor = None          # appears at the first move of this task
        self._idle(f)

    def action_pulse(self, kind, x, y):
        def f():
            now = time.monotonic()
            s = self._scale()
            if kind in ("click", "double_click", "drag"):
                self.o.ripples.append((now, x, y))
                if self.o.scene is not None:
                    self.o.scene.ripples.append((now, x / s, y / s))
            if self.o.status not in (bus.CONFIRM,) and not self.sticky:
                self.o.status = bus.WORKING
                if self.o.scene is not None:
                    self.o.scene.set_status(bus.WORKING, now)
        self._idle(f)

    def ask_confirmation(self, summary):
        def f():
            self.o.confirm_text = summary
            if self.o.scene is not None:
                self.o.scene.confirm_text = summary
                for b in self.o.scene.bubbles:           # its own kind: what the voice model says meanwhile must not cover it
                    if b.kind == "question":
                        b.until = min(b.until, time.monotonic())
                if summary:
                    self.o.scene.add_bubble(summary, time.monotonic(), "question", final=True, seconds=90)
        self._idle(f)

    def toast(self, text):
        def f():
            self.o.toast_text = text
            self.o.toast_until = time.monotonic() + 5
            if self.o.scene is not None:
                self.o.scene.add_bubble(text, time.monotonic(), "toast", final=True)
        self._idle(f)

    def reply(self, text, final=True):
        def f():
            if self.o.scene is not None:
                self.o.scene.add_bubble(text, time.monotonic(), "reply", final=final)
            elif final:
                self.o.toast_text = text
                self.o.toast_until = time.monotonic() + min(12.0, 2.6 + 0.055 * len(text))
        self._idle(f)

    def set_plan(self, plan):
        """v0.4 live plan under the pill (None collapses it). Copied here: the engine keeps mutating its plan."""
        import copy

        plan = copy.deepcopy(plan)

        def f():
            sc = self.o.scene
            if sc is None:
                return
            now = time.monotonic()
            sc.set_plan(plan, now)
            if sc.plan_close_at != float("inf"):      # wake the frame loop for the collapse even at 0 idle fps
                self._later(sc.plan_close_at - now + 0.02, self.o.kick)
        self._idle(f)

    def _later(self, seconds, fn):
        self.GLib.timeout_add(int(seconds * 1000), lambda: (fn(), False)[1])

    palette_opener = None              # set by main.run_gui (command palette lives in palette.py)

    def open_palette(self):
        if self.palette_opener is not None:
            self._idle(self.palette_opener)

    def set_level(self, level):
        self.o.level = 0.8 * self.o.level + 0.2 * float(level)
        if self.o.scene is not None:
            self.o.scene.set_level(self.o.level)

    def redraw(self):
        self._idle(lambda: None)

    def open_text_input(self):
        self._idle(self.o.open_text_input)

    def set_overlay_hidden(self, hidden):
        self._idle(self.o.set_hidden, hidden)

    def exclusion_rects(self):
        """Everything OpenDive draws (cluster, bubbles, toasts, annotations), in screen px."""
        s = self._scale()
        out = []
        L = self.o._layout
        if L is not None:
            r = L.orb.union(L.pill)
            if L.cost is not None:
                r = r.union(L.cost)
            out.append((r.x * s, r.y * s, r.w * s, r.h * s))
        for it in list(self.o._items):
            r = it.rect
            out.append((r.x * s, r.y * s, r.w * s, r.h * s))
        return out
