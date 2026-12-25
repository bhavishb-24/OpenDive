"""Global shortcuts on Windows.

* Start/stop and "type a request": RegisterHotKey on a small dedicated thread. If another program already owns a
  shortcut (ChatGPT's Skydive also uses Ctrl+Shift+Space) the next free fallback is used and the user is told.
* Esc twice within 0.6 s: read through Raw Input, which only listens. Escape keeps working in every app and, unlike
  a keyboard hook, typing can never lag because of us. Escapes pressed by the agent itself are ignored.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable

from ...hotkeys import DoubleTap, parse_accel
from . import win32 as w
from .inputs import resolve_key

log = logging.getLogger("opendive.windows.hotkeys")

_MODS = {"Control": w.MOD_CONTROL, "Ctrl": w.MOD_CONTROL, "Primary": w.MOD_CONTROL, "Shift": w.MOD_SHIFT, "Alt": w.MOD_ALT,
         "Super": w.MOD_WIN, "Win": w.MOD_WIN, "Meta": w.MOD_WIN, "Mod4": w.MOD_WIN}
_PRETTY = {"Control": "Ctrl", "Primary": "Ctrl", "Super": "Win", "Meta": "Win", "Mod4": "Win"}
FALLBACKS = ("<Control><Alt><Shift>{key}", "<Super><Alt>{key}", "<Control><Super>{key}")
VK_ESCAPE = 0x1B

# for teach mode (teach_source.py): Windows gives a program its raw keyboard input in one place only, which is here
raw_keyboard = False
key_listeners: list[Callable[[int, int, bool, bool, bool], None]] = []      # (vk, scan code, extended, down, from a device)
event_ms = 0                                  # when the input being handled happened (GetTickCount)
_HELD = {"ctrl": w.MOD_CONTROL, "alt": w.MOD_ALT, "shift": w.MOD_SHIFT, "super": w.MOD_WIN}
own: set[tuple[frozenset, int]] = set()                                      # OpenDive's shortcuts: (modifiers, vk)


def pretty_accel(accel: str) -> str:
    """'<Control><Shift>space' -> 'Ctrl+Shift+Space'."""
    try:
        mods, key = parse_accel(accel)
    except ValueError:
        return accel
    return "+".join([_PRETTY.get(m, m) for m in mods] + [key.upper() if len(key) == 1 else key.capitalize()])


def accel_to_win(accel: str) -> tuple[int, int]:
    """Accelerator -> (MOD_* flags, virtual key). Raises ValueError for anything unusable."""
    mods, key = parse_accel(accel)
    flags = 0
    for m in mods:
        if m not in _MODS:
            raise ValueError(f"unknown modifier {m!r} in {accel!r}")
        flags |= _MODS[m]
    return flags, resolve_key(key)[0]


class EscWatcher:
    """Pure logic: physical Escape events -> 'pressed twice quickly' (key repeat while held does not count)."""

    def __init__(self, injected_recently: Callable[[], bool]):
        self.tap = DoubleTap()
        self.injected_recently = injected_recently
        self._down = False

    def event(self, down: bool, from_device: bool, t: float) -> bool:
        if not from_device and self.injected_recently():
            return False
        if not down:
            self._down = False
            return False
        if self._down:
            return False
        self._down = True
        return self.tap.press(t)


class HotkeyManager:
    def __init__(self, bindings: dict[str, Callable[[], None]], on_double_esc: Callable[[], None] | None = None,
                 injected_recently: Callable[[], bool] | None = None,
                 on_problem: Callable[[str], None] | None = None):
        self.bindings = bindings
        self.on_double_esc = on_double_esc
        self.on_problem = on_problem or (lambda msg: log.warning("%s", msg))
        self.active: dict[str, str] = {}               # configured accelerator -> the one really in use
        self.ready = threading.Event()
        self._esc = EscWatcher(injected_recently or (lambda: False))
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._hwnd = None
        self._stopping = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="opendive-hotkeys", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping = True
        if self._tid:
            w.user32.PostThreadMessageW(self._tid, w.WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=2)

    # -- hotkey thread
    def _register(self) -> dict[int, Callable[[], None]]:
        table: dict[int, Callable[[], None]] = {}
        own.clear()
        for i, (accel, cb) in enumerate(self.bindings.items(), 1):
            if not accel:
                continue
            try:
                tries = [accel] + [f.format(key=parse_accel(accel)[1]) for f in FALLBACKS]
                for j, acc in enumerate(tries):
                    mods, vk = accel_to_win(acc)
                    if acc in self.bindings and j:
                        continue
                    if w.user32.RegisterHotKey(self._hwnd, i, mods | w.MOD_NOREPEAT, vk):
                        table[i] = cb
                        own.add((frozenset(n for n, f in _HELD.items() if mods & f), vk))
                        self.active[accel] = acc
                        if j:
                            self.on_problem(f"{pretty_accel(accel)} is used by another app: "
                                            f"press {pretty_accel(acc)} instead")
                        break
                else:
                    self.on_problem(f"{pretty_accel(accel)} is used by another app: pick another one in Settings")
            except ValueError as e:
                self.on_problem(f"Shortcut {accel} cannot be used: {e}")
        return table

    def _raw_keyboard(self) -> bool:
        dev = w.RAWINPUTDEVICE(1, 6, w.RIDEV_INPUTSINK, self._hwnd)
        if not w.user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev)):
            log.warning("raw input unavailable (error %s): double-Esc is off, use the stop button or the shortcut",
                        ctypes.get_last_error())
            return False
        global raw_keyboard
        raw_keyboard = True
        return True

    def _on_raw(self, handle: int) -> None:
        ri = w.RAWINPUT_KB()
        size = w.wt.UINT(ctypes.sizeof(ri))
        got = w.user32.GetRawInputData(handle, w.RID_INPUT, ctypes.byref(ri), ctypes.byref(size),
                                       ctypes.sizeof(w.RAWINPUTHEADER))
        if got in (0, 0xFFFFFFFF) or ri.header.dwType != w.RIM_TYPEKEYBOARD:
            return
        k = ri.keyboard
        down = not (k.Flags & w.RI_KEY_BREAK)
        for cb in list(key_listeners):
            self._fire(lambda: cb(k.VKey, k.MakeCode, bool(k.Flags & 2), down, bool(ri.header.hDevice)))
        if k.VKey == VK_ESCAPE and self._esc.event(down, bool(ri.header.hDevice), time.monotonic()):
            self._fire(self.on_double_esc)

    @staticmethod
    def _fire(cb) -> None:
        try:
            cb()
        except Exception:
            log.exception("shortcut callback failed")

    def _run(self) -> None:
        self._tid = w.kernel32.GetCurrentThreadId()
        # a message-only window owned by this thread receives both the shortcuts and the raw keyboard input
        self._hwnd = w.user32.CreateWindowExW(0, "Static", None, 0, 0, 0, 0, 0, w.wt.HWND(w.HWND_MESSAGE), None, None, None)
        table = self._register()
        if self.on_double_esc:
            self._raw_keyboard()
        self.ready.set()
        msg = w.wt.MSG()
        while not self._stopping and w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == w.WM_HOTKEY and msg.wParam in table:
                self._fire(table[msg.wParam])
            elif msg.message == w.WM_INPUT:
                global event_ms
                event_ms = msg.time
                self._on_raw(msg.lParam)
            w.user32.DispatchMessageW(ctypes.byref(msg))        # WM_INPUT needs DefWindowProc for clean-up
        for i in table:
            w.user32.UnregisterHotKey(self._hwnd, i)
        w.user32.DestroyWindow(self._hwnd)
