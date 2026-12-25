"""Mouse and keyboard on Windows: SendInput, in physical pixels of the virtual desktop.

Key names are the X keysym names the shared code uses ("Return", "Control_L", "a"), mapped to virtual keys here.
Text is typed as Unicode, so every language and emoji works whatever the keyboard layout is.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable

from . import win32 as w

log = logging.getLogger("opendive.windows.input")

# keysym name -> (virtual key, extended key)
_VK: dict[str, tuple[int, bool]] = {
    "Return": (0x0D, False), "KP_Enter": (0x0D, True), "Escape": (0x1B, False), "Tab": (0x09, False),
    "ISO_Left_Tab": (0x09, False), "space": (0x20, False), "BackSpace": (0x08, False), "Delete": (0x2E, True),
    "Insert": (0x2D, True), "Home": (0x24, True), "End": (0x23, True), "Page_Up": (0x21, True), "Prior": (0x21, True),
    "Page_Down": (0x22, True), "Next": (0x22, True), "Up": (0x26, True), "Down": (0x28, True), "Left": (0x25, True),
    "Right": (0x27, True), "Control_L": (0xA2, False), "Control_R": (0xA3, True), "Shift_L": (0xA0, False),
    "Shift_R": (0xA1, False), "Alt_L": (0xA4, False), "Alt_R": (0xA5, True), "ISO_Level3_Shift": (0xA5, True),
    "Super_L": (0x5B, True), "Super_R": (0x5C, True), "Menu": (0x5D, True), "Caps_Lock": (0x14, False),
    "Num_Lock": (0x90, True), "Scroll_Lock": (0x91, False), "Print": (0x2C, True), "Pause": (0x13, False),
    "XF86AudioMute": (0xAD, True), "XF86AudioLowerVolume": (0xAE, True), "XF86AudioRaiseVolume": (0xAF, True),
    "XF86AudioNext": (0xB0, True), "XF86AudioPrev": (0xB1, True), "XF86AudioPlay": (0xB3, True),
    # punctuation: the keys Windows shortcuts are defined on (Ctrl+Plus = VK_OEM_PLUS on every layout)
    "plus": (0xBB, False), "equal": (0xBB, False), "comma": (0xBC, False), "minus": (0xBD, False), "period": (0xBE, False),
}
_ALIASES = {
    "ctrl": "Control_L", "control": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "super": "Super_L", "win": "Super_L",
    "meta": "Super_L", "cmd": "Super_L", "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
    "tab": "Tab", "backspace": "BackSpace", "delete": "Delete", "up": "Up", "down": "Down", "left": "Left",
    "right": "Right", "home": "Home", "end": "End",
}
_CHAR_NAMES = {
    "bracketleft": "[", "bracketright": "]", "semicolon": ";", "apostrophe": "'", "slash": "/", "backslash": "\\",
    "grave": "`", "exclam": "!", "at": "@", "numbersign": "#", "dollar": "$", "percent": "%", "asciicircum": "^",
    "ampersand": "&", "asterisk": "*", "parenleft": "(", "parenright": ")", "underscore": "_", "question": "?",
    "colon": ":", "quotedbl": '"', "less": "<", "greater": ">", "bar": "|", "braceleft": "{", "braceright": "}",
    "asciitilde": "~",
}
_US_OEM = {";": 0xBA, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE}


def resolve_key(name: str, scan: Callable[[str], int] | None = None) -> tuple[int, bool, bool]:
    """Key name -> (virtual key, extended, needs shift). `scan(ch)` is VkKeyScanEx for the active layout."""
    name = _ALIASES.get(name.lower(), name) if len(name) > 1 else name
    if name in _VK:
        vk, ext = _VK[name]
        return vk, ext, False
    if len(name) > 1 and name[0] in "Ff" and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
        return 0x6F + int(name[1:]), False, False
    ch = _CHAR_NAMES.get(name, name)
    if len(ch) != 1:
        raise ValueError(f"unknown key {name!r}")
    if ch == " ":
        return 0x20, False, False
    r = scan(ch) if scan is not None else -1
    if r != -1 and (r >> 8) & 6 == 0:                 # reachable with at most Shift on this layout
        return r & 0xFF, False, bool((r >> 8) & 1)
    if ch.isascii() and ch.isalnum():                 # e.g. Ctrl+C while a Cyrillic layout is active
        return ord(ch.upper()), False, False
    if ch in _US_OEM:
        return _US_OEM[ch], False, False
    raise ValueError(f"key {name!r} is not on the current keyboard layout")


def to_absolute(x: int, y: int, vs: tuple[int, int, int, int]) -> tuple[int, int]:
    """Physical pixel -> the 0..65535 grid of MOUSEEVENTF_ABSOLUTE | VIRTUALDESK.

    Windows maps back with floor(n * size / 65536), so rounding up lands exactly on the requested pixel."""
    vx, vy, vw, vh = vs
    x = min(max(int(x), vx), vx + vw - 1)
    y = min(max(int(y), vy), vy + vh - 1)
    return -((vx - x) * 65536 // vw), -((vy - y) * 65536 // vh)


def utf16_units(ch: str) -> list[int]:
    raw = ch.encode("utf-16-le", "surrogatepass")
    return [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]


_BUTTON_FLAGS = {1: (w.MOUSEEVENTF_LEFTDOWN, w.MOUSEEVENTF_LEFTUP, 0), 2: (w.MOUSEEVENTF_MIDDLEDOWN, w.MOUSEEVENTF_MIDDLEUP, 0),
                 3: (w.MOUSEEVENTF_RIGHTDOWN, w.MOUSEEVENTF_RIGHTUP, 0), 8: (w.MOUSEEVENTF_XDOWN, w.MOUSEEVENTF_XUP, 1),
                 9: (w.MOUSEEVENTF_XDOWN, w.MOUSEEVENTF_XUP, 2)}
_WHEEL = {4: (w.MOUSEEVENTF_WHEEL, 1), 5: (w.MOUSEEVENTF_WHEEL, -1), 6: (w.MOUSEEVENTF_HWHEEL, -1), 7: (w.MOUSEEVENTF_HWHEEL, 1)}


class SendInputBackend:
    name = "sendinput"
    settle_s = 0.02             # let the app see the pointer on the target before the click
    dense_drag = True           # drag and drop only starts after real intermediate moves

    def __init__(self, on_blocked: Callable[[str], None] | None = None, hide_pointer: bool = False, share: bool = False):
        w.set_dpi_awareness()
        self.cancel_event: threading.Event | None = None      # set by InputController: Stop ends a wait for the user
        self.guard = self.hider = None
        self._buttons_down = 0
        if share:
            from .pointer import CursorHider, PointerGuard

            if hide_pointer:
                self.hider = CursorHider()
                self.hider.start()                            # ready before the first click
            self.guard = PointerGuard(self.pointer, self._move_now, self.hider.set if self.hider else lambda on: None)
        self._lock = threading.Lock()
        self._target: tuple[int, int, float] | None = None
        self._shifted: set[str] = set()
        self.on_blocked = on_blocked          # called with a window title when Windows will drop our input
        self._blocked_seen: dict[int, float] = {}

    # -- low level
    def _send(self, events: list) -> None:
        arr = (w.INPUT * len(events))(*events)
        n = w.user32.SendInput(len(events), arr, ctypes.sizeof(w.INPUT))
        if n != len(events):
            err = ctypes.get_last_error()
            raise RuntimeError("Windows refused the input (locked screen or administrator prompt?)"
                               + (f" [error {err}]" if err else ""))

    @staticmethod
    def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0):
        return w.INPUT(type=w.INPUT_MOUSE, mi=w.MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0))

    def _move_event(self, x: int, y: int):
        ax, ay = to_absolute(x, y, w.virtual_screen())
        return self._mouse(w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK, ax, ay)

    @staticmethod
    def _key_event(vk: int, ext: bool, down: bool):
        flags = (w.KEYEVENTF_EXTENDEDKEY if ext else 0) | (0 if down else w.KEYEVENTF_KEYUP)
        return w.INPUT(type=w.INPUT_KEYBOARD, ki=w.KEYBDINPUT(vk, w.user32.MapVirtualKeyW(vk, 0) & 0xFF, flags, 0, 0))

    # -- InputBackend
    def pointer(self) -> tuple[int, int]:
        return w.cursor_pos()

    @property
    def on_notice(self):
        return self.guard.notice if self.guard else None

    @on_notice.setter
    def on_notice(self, fn) -> None:
        if self.guard:
            self.guard.notice = fn

    def task_begin(self) -> None:
        if self.guard:
            self.guard.begin()

    def task_end(self) -> None:
        if self.guard:
            self.guard.end()

    def close(self) -> None:
        if self.hider:
            self.hider.close()

    def move(self, x: int, y: int) -> None:
        if self.guard and not self._buttons_down:
            self.guard.before_move(self.cancel_event.is_set if self.cancel_event else lambda: False)
        self._move_now(x, y)
        if self.guard:
            self.guard.moved()

    def _move_now(self, x: int, y: int) -> None:
        with self._lock:
            self._send([self._move_event(x, y)])
            self._target = (int(x), int(y), time.monotonic())

    def button(self, button: int, down: bool) -> None:
        if down and self._target is not None:
            time.sleep(max(0.0, min(self.settle_s, self._target[2] + self.settle_s - time.monotonic())))
        if button in _WHEEL:
            if down:
                flag, sign = _WHEEL[button]
                with self._lock:
                    self._send([self._mouse(flag, data=sign * w.WHEEL_DELTA)])
            return
        if button in (1, 3) and w.user32.GetSystemMetrics(w.SM_SWAPBUTTON):
            button = 4 - button                # SendInput means physical buttons; undo a left-handed setup
        d, u, data = _BUTTON_FLAGS[button]
        if down:
            self._warn_if_blocked()
        with self._lock:
            ev = [self._mouse(d if down else u, data=data)]
            t = self._target
            if t is not None and time.monotonic() - t[2] < 1.0:
                ev.insert(0, self._move_event(t[0], t[1]))     # same batch: a nudge by the user cannot move the click
            self._send(ev)
            self._buttons_down = max(0, self._buttons_down + (1 if down else -1))
        if self.guard:
            self.guard.moved()

    def key(self, ks_name: str, down: bool) -> None:
        vk, ext, shift = resolve_key(ks_name, self._scan)
        with self._lock:
            ev = [self._key_event(vk, ext, down)]
            if shift and down:
                self._shifted.add(ks_name)
                ev.insert(0, self._key_event(0xA0, False, True))
            elif not down and ks_name in self._shifted:
                self._shifted.discard(ks_name)
                ev.append(self._key_event(0xA0, False, False))
            self._send(ev)

    def type_char(self, ch: str) -> None:
        if ch in ("\n", "\t"):
            k = "Return" if ch == "\n" else "Tab"
            self.key(k, True)
            self.key(k, False)
            return
        if ch == "\r":
            return
        ev = []
        for u in utf16_units(ch):
            for flags in (w.KEYEVENTF_UNICODE, w.KEYEVENTF_UNICODE | w.KEYEVENTF_KEYUP):
                ev.append(w.INPUT(type=w.INPUT_KEYBOARD, ki=w.KEYBDINPUT(0, u, flags, 0, 0)))
        with self._lock:
            self._send(ev)

    # -- helpers
    @staticmethod
    def _scan(ch: str) -> int:
        tid = w.user32.GetWindowThreadProcessId(w.user32.GetForegroundWindow(), None)
        return int(w.user32.VkKeyScanExW(ch, w.user32.GetKeyboardLayout(tid)))

    def _warn_if_blocked(self) -> None:
        """Windows silently drops input aimed at programs running as administrator: tell the user why."""
        if self.on_blocked is None:
            return
        try:
            hwnd = w.user32.GetAncestor(w.user32.WindowFromPoint(w.wt.POINT(*w.cursor_pos())), 2)
            now = time.monotonic()
            pid = w.window_pid(hwnd) if hwnd else 0
            if pid and now - self._blocked_seen.get(pid, -1e9) > 20 and w.is_admin_window(hwnd):
                self._blocked_seen[pid] = now
                self.on_blocked(w.window_text(hwnd) or "That window")
        except Exception as e:  # pragma: no cover - never let a diagnostic break a click
            log.debug("admin window check failed: %s", e)


def make_input_backend(prefer: str = "auto"):
    if prefer == "dry-run":
        from ...input import DryRunBackend

        return DryRunBackend()
    return SendInputBackend()


def make_cursor_backend(mode: str = "auto", fallback_apps: list | None = None):
    """(backend, snapback). Windows has one system pointer: OpenDive moves it for real (menus, hover and drag work),
    keeps it hidden while a task runs and puts it back afterwards, see pointer.py. "shared" leaves it visible."""
    return SendInputBackend(share=True, hide_pointer=mode != "shared"), False
