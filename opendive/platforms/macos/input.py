"""Mouse and keyboard through Quartz events (needs the Accessibility permission).

Speaks the same language as the X11 backends in opendive/input.py: X keysym names ("Return", "Super_L", "a") and
X button numbers (1/2/3, 4-7 = wheel), so InputController works unchanged. Super is the Command key.
"""
from __future__ import annotations

import threading
import time

from .frameworks import load_frameworks

# our events carry this in their user-data field, so hotkeys and the overlay can tell them from the user's
MAGIC = 0x0D1FE

KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "equal": 24, "9": 25, "7": 26,
    "minus": 27, "8": 28, "0": 29, "bracketright": 30, "o": 31, "u": 32, "bracketleft": 33, "i": 34, "p": 35,
    "Return": 36, "l": 37, "j": 38, "apostrophe": 39, "k": 40, "semicolon": 41, "backslash": 42, "comma": 43,
    "slash": 44, "n": 45, "m": 46, "period": 47, "Tab": 48, "space": 49, "grave": 50, "BackSpace": 51, "Escape": 53,
    "Super_R": 54, "Super_L": 55, "Shift_L": 56, "Caps_Lock": 57, "Alt_L": 58, "Control_L": 59, "Shift_R": 60,
    "Alt_R": 61, "Control_R": 62, "Delete": 117, "Home": 115, "End": 119, "Page_Up": 116, "Page_Down": 121,
    "Left": 123, "Right": 124, "Down": 125, "Up": 126, "Insert": 114, "Menu": 110,
    "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97, "F7": 98, "F8": 100, "F9": 101, "F10": 109,
    "F11": 103, "F12": 111, "F13": 105, "F14": 107, "F15": 113, "F16": 106, "F17": 64, "F18": 79, "F19": 80, "F20": 90,
}
_SHIFTED = {"plus": "equal", "+": "equal", "_": "minus", "?": "slash", ":": "semicolon", "\"": "apostrophe", "<": "comma",
            ">": "period", "~": "grave", "|": "backslash", "{": "bracketleft", "}": "bracketright", "!": "1", "@": "2",
            "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9", ")": "0"}
_FLAG = {"Shift": 1 << 17, "Control": 1 << 18, "Alt": 1 << 19, "Super": 1 << 20}
_FN = 1 << 23
_NUMPAD = 1 << 21
_ARROWS = {"Left", "Right", "Up", "Down"}
_FN_KEYS = _ARROWS | {"Home", "End", "Page_Up", "Page_Down", "Delete", "Insert"} | {f"F{i}" for i in range(1, 21)}
_MULTI_CLICK_S = 0.25


def key_event(name: str, held: frozenset | set = frozenset()) -> tuple[int, int]:
    """X keysym name + held modifiers -> (virtual key code, event flags). Raises ValueError for unknown keys."""
    flags = 0
    for m in held:
        flags |= _FLAG.get(m.split("_")[0], 0)
    if name in _SHIFTED:
        name = _SHIFTED[name]
        flags |= _FLAG["Shift"]
    code = KEYCODES.get(name)
    if code is None:
        raise ValueError(f"unknown key {name!r}")
    if name in _FN_KEYS:
        flags |= _FN
    if name in _ARROWS:
        flags |= _NUMPAD
    return code, flags


class QuartzBackend:
    name = "quartz"

    def __init__(self):
        load_frameworks()
        import Quartz

        self.Q = Quartz
        self._lock = threading.Lock()
        self._src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        # by default macOS ignores the real mouse for 0.25 s after a synthetic event: never freeze the user
        Quartz.CGEventSourceSetLocalEventsSuppressionInterval(self._src, 0.0)
        self._held: set[str] = set()
        self._down: int | None = None
        self._pos: tuple[int, int] | None = None
        self._last_click = (0.0, 0, (0, 0), 0)       # time, button, position, count

    def _post(self, ev, flags: int | None = None) -> None:
        Q = self.Q
        if flags is None:
            flags = 0
            for m in self._held:
                flags |= _FLAG.get(m.split("_")[0], 0)
        Q.CGEventSetFlags(ev, flags)
        Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, MAGIC)
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    # -- pointer
    def pointer(self) -> tuple[int, int]:
        p = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return int(p.x), int(p.y)

    def move(self, x: int, y: int) -> None:
        Q = self.Q
        with self._lock:
            kind, btn = {None: (Q.kCGEventMouseMoved, 0), 1: (Q.kCGEventLeftMouseDragged, 0),
                         3: (Q.kCGEventRightMouseDragged, 1)}.get(self._down, (Q.kCGEventOtherMouseDragged, 2))
            self._pos = (int(x), int(y))
            self._post(Q.CGEventCreateMouseEvent(self._src, kind, self._pos, btn))

    def button(self, button: int, down: bool) -> None:
        Q = self.Q
        with self._lock:
            pos = self._pos or self.pointer()
            if button in (4, 5, 6, 7):
                if down:
                    dy, dx = {4: (3, 0), 5: (-3, 0), 6: (0, 3), 7: (0, -3)}[button]
                    ev = Q.CGEventCreateScrollWheelEvent(self._src, Q.kCGScrollEventUnitLine, 2, dy, dx)
                    Q.CGEventSetLocation(ev, pos)
                    self._post(ev)
                return
            if button == 1:
                kind, num = (Q.kCGEventLeftMouseDown if down else Q.kCGEventLeftMouseUp), 0
            elif button == 3:
                kind, num = (Q.kCGEventRightMouseDown if down else Q.kCGEventRightMouseUp), 1
            else:
                kind, num = (Q.kCGEventOtherMouseDown if down else Q.kCGEventOtherMouseUp), {2: 2, 8: 3, 9: 4}.get(button, 2)
            if down:
                t, b, p, n = self._last_click
                again = b == button and p == pos and time.monotonic() - t < _MULTI_CLICK_S
                self._last_click = (time.monotonic(), button, pos, n + 1 if again else 1)
            ev = Q.CGEventCreateMouseEvent(self._src, kind, pos, num)
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventButtonNumber, num)
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, self._last_click[3])
            self._post(ev)
            self._down = button if down else None

    # -- keyboard
    def key(self, ks_name: str, down: bool) -> None:
        with self._lock:
            is_mod = ks_name.split("_")[0] in _FLAG
            if is_mod:
                (self._held.add if down else self._held.discard)(ks_name)
            code, flags = key_event(ks_name, self._held)
            self._post(self.Q.CGEventCreateKeyboardEvent(self._src, code, down), flags)

    def type_char(self, ch: str) -> None:
        if ch in ("\n", "\t"):
            name = "Return" if ch == "\n" else "Tab"
            self.key(name, True)
            self.key(name, False)
            return
        Q = self.Q
        with self._lock:
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(self._src, 0, down)
                # the text itself travels with the event, so any language or emoji works on any layout
                Q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
                self._post(ev, 0)
