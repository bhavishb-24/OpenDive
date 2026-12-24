"""Global hotkeys (Carbon RegisterEventHotKey: no permission needed) and the double-Esc stop (Accessibility)."""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import time
from typing import Callable

from ...hotkeys import DoubleTap, parse_accel
from .input import KEYCODES, MAGIC

log = logging.getLogger("opendive.macos.hotkeys")

_CARBON_MOD = {"Super": 0x100, "Cmd": 0x100, "Command": 0x100, "Meta": 0x100, "Shift": 0x200, "Alt": 0x800,
               "Option": 0x800, "Control": 0x1000, "Ctrl": 0x1000}
_SYMBOL = {0x1000: "⌃", 0x800: "⌥", 0x200: "⇧", 0x100: "⌘"}
_ESC = 53


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


def carbon_hotkey(accel: str) -> tuple[int, int]:
    """'<Ctrl><Alt>space' -> (virtual key code, Carbon modifier mask)."""
    mods, key = parse_accel(accel)
    mask = 0
    for m in mods:
        if m not in _CARBON_MOD:
            raise ValueError(f"unknown modifier {m}")
        mask |= _CARBON_MOD[m]
    code = KEYCODES.get(key, KEYCODES.get(key.lower()))
    if code is None:
        raise ValueError(f"unknown key {key}")
    return code, mask


def pretty(accel: str) -> str:
    """'<Ctrl><Alt>space' -> '⌃⌥Space'."""
    try:
        _, mask = carbon_hotkey(accel)
    except ValueError:
        return accel
    key = parse_accel(accel)[1]
    return "".join(s for bit, s in _SYMBOL.items() if mask & bit) + (key.upper() if len(key) == 1 else key.capitalize())


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _HotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


class MacHotkeys:
    """Create, start and stop on the main thread; callbacks run there too."""

    def __init__(self, bindings: dict[str, Callable[[], None]], on_double_esc: Callable[[], None] | None = None,
                 injected_recently: Callable[[], bool] | None = None):
        """injected_recently is part of the contract but not needed: our own key events are marked (input.MAGIC)."""
        self.bindings = bindings
        self.on_double_esc = on_double_esc
        self._refs: list = []
        self._monitor = None
        self._tap = DoubleTap()

    def start(self) -> None:
        c = ctypes.CDLL(ctypes.util.find_library("Carbon"))
        c.GetEventDispatcherTarget.restype = ctypes.c_void_p
        c.InstallEventHandler.argtypes = [ctypes.c_void_p, _HANDLER, ctypes.c_uint32, ctypes.POINTER(_EventTypeSpec),
                                          ctypes.c_void_p, ctypes.c_void_p]
        c.GetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                        ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        c.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _HotKeyID, ctypes.c_void_p, ctypes.c_uint32,
                                          ctypes.POINTER(ctypes.c_void_p)]
        c.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        self._c = c
        calls = list(self.bindings.values())

        def handler(_next, event, _data):
            hk = _HotKeyID()
            c.GetEventParameter(event, _fourcc("----"), _fourcc("hkid"), None, ctypes.sizeof(hk), None, ctypes.byref(hk))
            if 0 <= hk.id < len(calls):
                try:
                    calls[hk.id]()
                except Exception:
                    log.exception("hotkey callback failed")
            return 0

        self._handler = _HANDLER(handler)                  # keep alive: C holds a bare pointer to it
        spec = _EventTypeSpec(_fourcc("keyb"), 5)           # kEventHotKeyPressed
        target = c.GetEventDispatcherTarget()
        c.InstallEventHandler(target, self._handler, 1, ctypes.byref(spec), None, None)
        for i, accel in enumerate(self.bindings):
            try:
                code, mask = carbon_hotkey(accel)
            except ValueError as e:
                log.warning("could not bind %s: %s", accel, e)
                continue
            ref = ctypes.c_void_p()
            err = c.RegisterEventHotKey(code, mask, _HotKeyID(_fourcc("ODiv"), i), target, 0, ctypes.byref(ref))
            if err:
                log.warning("could not bind %s: another app uses it (error %d)", accel, err)
            else:
                self._refs.append(ref)
        if self.on_double_esc:
            self.watch_escape()

    def watch_escape(self) -> None:
        """(Re)install the Esc watcher. macOS only delivers keys once Accessibility is granted."""
        from AppKit import NSEvent, NSEventMaskKeyDown

        if self._monitor is not None:
            NSEvent.removeMonitor_(self._monitor)
        self._monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(NSEventMaskKeyDown, self._on_key)

    def _on_key(self, event) -> None:
        import Quartz

        if event.keyCode() != _ESC or event.isARepeat():
            return
        cg = event.CGEvent()
        if cg is not None and Quartz.CGEventGetIntegerValueField(cg, Quartz.kCGEventSourceUserData) == MAGIC:
            return                                          # the agent pressed Escape, not the user
        if self._tap.press(time.monotonic()):
            self.on_double_esc()

    def stop(self) -> None:
        for r in self._refs:
            self._c.UnregisterEventHotKey(r)
        self._refs.clear()
        if self._monitor is not None:
            from AppKit import NSEvent

            NSEvent.removeMonitor_(self._monitor)
            self._monitor = None
