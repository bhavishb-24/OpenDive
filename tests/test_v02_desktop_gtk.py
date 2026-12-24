"""Desktop detection + the real GTK overlay (the latter only runs inside an X session, e.g. xvfb-run)."""
import os
import time

import pytest

from opendive.desktop import DesktopInfo, compositor_advice


def test_xfce_compositor_advice():
    x = DesktopInfo(desktop="XFCE", wm="Xfwm4", compositor=False)
    assert x.is_xfce and "use_compositing -s true" in compositor_advice(x)
    assert compositor_advice(DesktopInfo(desktop="XFCE", compositor=True)) == ""
    g = DesktopInfo(desktop="ubuntu:GNOME", wm="GNOME Shell", compositor=False)
    assert g.is_gnome and "GNOME" in compositor_advice(g)
    assert "picom" in compositor_advice(DesktopInfo(desktop="i3", compositor=False))


def _gtk():
    if not os.environ.get("DISPLAY"):
        pytest.skip("no X display (run under xvfb-run to exercise the real overlay)")
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
    except Exception:
        pytest.skip("PyGObject not available")
    from opendive import skin
    if not skin.available():
        pytest.skip("skia not available")
    return GLib, Gtk


def _run(Gtk, GLib, seconds):
    GLib.timeout_add(int(seconds * 1000), lambda: (Gtk.main_quit(), False)[1])
    Gtk.main()


def test_overlay_animates_and_stays_click_through():
    GLib, Gtk = _gtk()
    from opendive import bus
    from opendive.annotations import Annotation
    from opendive.overlay import Overlay, OverlayUi

    o = Overlay(show_cost=True)
    ui = OverlayUi(o)
    ui.set_status(bus.LISTENING)
    _run(Gtk, GLib, 1.5)
    assert o.stats["draws"] > 20 and o.stats["frames"] > 20          # it really animates
    hits = o._layout.hit_rects()
    assert o._input_shape_key == tuple(r.int_tuple() for r in hits)   # input region = pill buttons only (v0.1)
    assert o._layout.orb not in hits
    # paused: frames stop (idle cap)
    ui.set_status(bus.PAUSED)
    _run(Gtk, GLib, 1.0)
    n = o.stats["frames"]
    _run(Gtk, GLib, 0.6)
    assert o.stats["frames"] - n <= 2
    # bubbles, annotations, hide/show
    ui.reply("Hello 👋", True)
    o.annotations.add(Annotation("pointer", [(500, 500)], text="here", bounds=(480, 490, 40, 20), duration=2))
    ui.redraw()
    _run(Gtk, GLib, 0.6)
    keys = [i.key for i in o._items]
    assert any(k.startswith("bubble") for k in keys) and any(k.startswith("ann-") for k in keys)
    ui.set_overlay_hidden(True)
    _run(Gtk, GLib, 0.3)
    assert o._items == [] and o._input_shape_key is None
    ui.set_overlay_hidden(False)
    _run(Gtk, GLib, 0.3)
    assert o._items
    o.win.destroy()


def test_overlay_watchdog_switches_to_timer_when_frame_clock_stalls():
    GLib, Gtk = _gtk()
    from opendive import bus
    from opendive.overlay import Overlay, OverlayUi

    o = Overlay(show_cost=False)
    ui = OverlayUi(o)
    ui.set_status(bus.LISTENING)
    _run(Gtk, GLib, 0.3)
    # simulate a frozen frame clock: remove the tick callback behind the overlay's back
    o.win.remove_tick_callback(o._tick_id)
    o._last_tick = time.monotonic() - 5
    _run(Gtk, GLib, 1.3)
    assert o.stats["mode"] == "timer"
    n = o.stats["frames"]
    _run(Gtk, GLib, 0.5)
    assert o.stats["frames"] - n > 8
    o.win.destroy()
