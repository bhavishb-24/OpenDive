"""Teach mode's eyes on macOS: passive monitors for the user's clicks, scrolling and keys.

Needs the Accessibility permission (without it macOS delivers no keys). While a password field is focused macOS turns on
secure input; keys are dropped then, so passwords never reach a recording. What OpenDive does itself is marked (input.MAGIC) and ignored,
and so is everything typed or clicked in OpenDive's own windows.
"""
from __future__ import annotations

import logging
import queue
import threading

from .input import KEYCODES, MAGIC

log = logging.getLogger("opendive.macos.teach")

NAMES = {code: name for name, code in KEYCODES.items()}
_CTRL, _ALT, _CMD = 1 << 18, 1 << 19, 1 << 20
_NOTCH_PX, _NOTCH_LINES = 30.0, 3.0            # one recorded notch is replayed as 3 lines


def read_key(code: int, chars: str, plain: str, flags: int) -> tuple[str, str, tuple]:
    """(key name, typed character, modifiers) in the recorder's terms."""
    mods = tuple(m for m, bit in (("ctrl", _CTRL), ("alt", _ALT), ("super", _CMD)) if flags & bit)
    name = NAMES.get(code, plain or "")
    char = chars if len(chars) == 1 and chars.isprintable() and ord(chars) < 0xF700 else ""
    if mods == ("alt",) and char:
        mods = ()                              # option makes characters (é, @, €): that is typing, not a shortcut
    if name in ("Return", "Tab", "Escape", "BackSpace", "Delete"):
        char = ""
    return name, char, mods


def typing_a_password() -> bool:
    """True while any app has secure input on. If that cannot be asked, assume yes: losing a key beats keeping a password."""
    import ctypes

    try:
        fn = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon").IsSecureEventInputEnabled
        fn.restype = ctypes.c_bool
        return bool(fn())
    except (OSError, AttributeError):
        return True


class Notches:
    """Turns a stream of trackpad pixels or wheel lines into whole scroll steps (+ is down)."""

    def __init__(self):
        self.rest = 0.0

    def add(self, delta_y: float, precise: bool) -> int:
        self.rest -= delta_y / (_NOTCH_PX if precise else _NOTCH_LINES)
        n = int(self.rest)
        self.rest -= n
        return n


class MacRecordSource:
    def __init__(self, recorder, injected_recently=None):
        self.rec = recorder
        self._monitors: list = []
        self._scroll = Notches()
        self._q: queue.Queue = queue.Queue()

    def start(self) -> bool:
        import ApplicationServices as A
        from PyObjCTools import AppHelper

        if not A.AXIsProcessTrusted():
            return False
        # looking up what was clicked takes a moment: in order, but never on the main thread
        threading.Thread(target=self._work, name="opendive-teach", daemon=True).start()
        AppHelper.callAfter(self._install)
        return True

    def _install(self) -> None:
        from AppKit import (NSEvent, NSEventMaskKeyDown, NSEventMaskLeftMouseDown, NSEventMaskOtherMouseDown,
                            NSEventMaskRightMouseDown, NSEventMaskScrollWheel)

        mask = (NSEventMaskKeyDown | NSEventMaskLeftMouseDown | NSEventMaskRightMouseDown | NSEventMaskOtherMouseDown
                | NSEventMaskScrollWheel)
        self._monitors.append(NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, self._event))

    def _event(self, e) -> None:
        import Quartz
        from AppKit import NSEventTypeKeyDown, NSEventTypeScrollWheel

        try:
            cg = e.CGEvent()
            if cg is None or Quartz.CGEventGetIntegerValueField(cg, Quartz.kCGEventSourceUserData) == MAGIC:
                return
            p = Quartz.CGEventGetLocation(cg)
            if e.type() == NSEventTypeKeyDown:
                if typing_a_password():
                    return
                self._q.put((self.rec.on_key, read_key(e.keyCode(), str(e.characters() or ""),
                                                       str(e.charactersIgnoringModifiers() or ""), e.modifierFlags())))
            elif e.type() == NSEventTypeScrollWheel:
                n = self._scroll.add(e.scrollingDeltaY(), e.hasPreciseScrollingDeltas())
                if n:
                    self._q.put((self.rec.on_scroll, (p.x, p.y, n)))
            else:
                button = {0: "left", 1: "right"}.get(e.buttonNumber(), "middle")
                self._q.put((self.rec.on_click, (int(p.x), int(p.y), button)))
        except Exception:
            log.debug("teach event failed", exc_info=True)

    def _work(self) -> None:
        while True:
            job = self._q.get()
            if job is None:
                return
            try:
                job[0](*job[1])
            except Exception:
                log.debug("teach event failed", exc_info=True)
            finally:
                self._q.task_done()

    def stop(self) -> None:
        from PyObjCTools import AppHelper

        for _ in range(40):                    # let the last click be understood before the recording is closed
            if self._q.unfinished_tasks == 0:
                break
            threading.Event().wait(0.05)
        self._q.put(None)

        def remove():
            from AppKit import NSEvent

            for m in self._monitors:
                NSEvent.removeMonitor_(m)
            self._monitors.clear()
        AppHelper.callAfter(remove)
