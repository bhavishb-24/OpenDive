"""Global hotkeys on X11.

* Start/stop (default Super+Shift+Space) and text input (Super+Shift+T): XGrabKey on the root window.
* Esc pressed twice within 0.6 s: watched passively with the RECORD extension, so Escape keeps
  working normally in every app. Escapes injected by the agent itself are ignored.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable

log = logging.getLogger("opendive.hotkeys")

DOUBLE_ESC_WINDOW = 0.6


def parse_accel(accel: str) -> tuple[list[str], str]:
    """'<Super><Shift>space' -> (['Super', 'Shift'], 'space')."""
    mods = re.findall(r"<([A-Za-z0-9_]+)>", accel)
    key = re.sub(r"<[^>]+>", "", accel).strip()
    if not key:
        raise ValueError(f"no key in accelerator {accel!r}")
    return [m.capitalize() for m in mods], key


class DoubleTap:
    """Pure logic for 'pressed twice quickly' (unit-tested)."""

    def __init__(self, window: float = DOUBLE_ESC_WINDOW):
        self.window = window
        self._last = -1e9

    def press(self, t: float) -> bool:
        hit = (t - self._last) <= self.window
        self._last = -1e9 if hit else t
        return hit


class HotkeyManager:
    def __init__(self, bindings: dict[str, Callable[[], None]], on_double_esc: Callable[[], None] | None = None,
                 injected_recently: Callable[[], bool] | None = None):
        self.bindings = bindings
        self.on_double_esc = on_double_esc
        self.injected_recently = injected_recently or (lambda: False)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        t = threading.Thread(target=self._grab_loop, name="opendive-hotkeys", daemon=True)
        t.start()
        self._threads.append(t)
        if self.on_double_esc:
            t2 = threading.Thread(target=self._record_loop, name="opendive-esc", daemon=True)
            t2.start()
            self._threads.append(t2)

    def stop(self) -> None:
        self._stop.set()

    # ---------------------------------------------------------------- XGrabKey
    def _grab_loop(self) -> None:
        try:
            from Xlib import X, XK, display
            from Xlib.error import BadAccess
        except Exception as e:  # pragma: no cover
            log.warning("python-xlib missing, global hotkeys disabled: %s", e)
            return
        d = display.Display()
        root = d.screen().root
        modmap = {"Shift": X.ShiftMask, "Control": X.ControlMask, "Ctrl": X.ControlMask, "Alt": X.Mod1Mask,
                  "Super": X.Mod4Mask, "Mod4": X.Mod4Mask, "Meta": X.Mod4Mask}
        extra = [0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask]   # CapsLock / NumLock variants
        table: dict[tuple[int, int], Callable[[], None]] = {}
        for accel, cb in self.bindings.items():
            try:
                mods, key = parse_accel(accel)
                mask = 0
                for m in mods:
                    mask |= modmap[m]
                kc = d.keysym_to_keycode(XK.string_to_keysym(key))
                if not kc:
                    raise ValueError(f"unknown key {key}")
                for e in extra:
                    root.grab_key(kc, mask | e, True, X.GrabModeAsync, X.GrabModeAsync)
                table[(kc, mask)] = cb
            except (KeyError, ValueError, BadAccess) as e:
                log.warning("could not bind %s: %s", accel, e)
        d.sync()
        ignore = X.LockMask | X.Mod2Mask
        root.change_attributes(event_mask=X.KeyPressMask)
        import select

        fd = d.fileno()
        while not self._stop.is_set():
            if d.pending_events() == 0:
                # v0.2 polled every 20 ms (50 wake-ups/s forever); now sleep until X sends something
                select.select([fd], [], [], 0.5)
                continue
            ev = d.next_event()
            if ev.type == X.KeyPress:
                cb = table.get((ev.detail, ev.state & ~ignore))
                if cb:
                    try:
                        cb()
                    except Exception:
                        log.exception("hotkey callback failed")

    # ---------------------------------------------------------------- RECORD (double Esc)
    def _record_loop(self) -> None:
        try:
            from Xlib import X, XK, display
            from Xlib.ext import record
            from Xlib.protocol import rq
        except Exception as e:  # pragma: no cover
            log.warning("RECORD unavailable: %s", e)
            return
        ctrl = display.Display()
        data_d = display.Display()
        if not data_d.has_extension("RECORD"):
            log.warning("X server lacks RECORD; double-Esc stop only works via the stop button/hotkey")
            return
        esc = data_d.keysym_to_keycode(XK.string_to_keysym("Escape"))
        tap = DoubleTap()
        ctx = ctrl.record_create_context(0, [record.AllClients], [{
            "core_requests": (0, 0), "core_replies": (0, 0),
            "ext_requests": (0, 0, 0, 0), "ext_replies": (0, 0, 0, 0),
            "delivered_events": (0, 0), "device_events": (X.KeyPress, X.KeyPress),
            "errors": (0, 0), "client_started": False, "client_died": False,
        }])

        def cb(reply):
            if reply.category != record.FromServer or reply.client_swapped or not len(reply.data):
                return
            data = reply.data
            while len(data):
                event, data = rq.EventField(None).parse_binary_value(data, data_d.display, None, None)
                if event.type == X.KeyPress and event.detail == esc and not self.injected_recently():
                    if tap.press(time.monotonic()) and self.on_double_esc:
                        try:
                            self.on_double_esc()
                        except Exception:
                            log.exception("double-esc callback failed")

        try:
            data_d.record_enable_context(ctx, cb)   # blocks
        except Exception as e:                      # v0.1 let this kill the thread with a traceback
            log.warning("RECORD failed (%s); double-Esc stop unavailable, use the stop button / hotkey", e)
        finally:
            try:
                ctrl.record_free_context(ctx)
            except Exception:
                pass
