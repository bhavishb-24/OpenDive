"""Mouse / keyboard injection on X11.

Primary backend: XTest via python-xlib (in-process, ~0.1 ms per event).
Fallback backend: the `xdotool` CLI.
A DryRun backend records events for tests.

All coordinates here are SCREEN pixels (root window). Mapping from the model's
coordinate space happens in engine.py via geometry.CoordinateMapper.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from typing import Callable, Iterable, Sequence

from . import host
from .geometry import iter_bezier

log = logging.getLogger("opendive.input")

# Model key names (computer tool) -> X keysym names. Based on the xdotool mapping in
# developers.openai.com/api/docs/guides/tools-computer-use-integration (normalize_xdotool_key),
# extended with left/right-specific keysyms XTest needs.
_KEYMAP = {
    "ENTER": "Return", "RETURN": "Return", "ESC": "Escape", "ESCAPE": "Escape", "TAB": "Tab",
    "SPACE": "space", "BACKSPACE": "BackSpace", "DELETE": "Delete", "DEL": "Delete", "INSERT": "Insert",
    "HOME": "Home", "END": "End", "PAGEUP": "Page_Up", "PAGEDOWN": "Page_Down", "PGUP": "Page_Up", "PGDN": "Page_Down",
    "UP": "Up", "DOWN": "Down", "LEFT": "Left", "RIGHT": "Right",
    "ARROWUP": "Up", "ARROWDOWN": "Down", "ARROWLEFT": "Left", "ARROWRIGHT": "Right",
    "CTRL": "Control_L", "CONTROL": "Control_L", "SHIFT": "Shift_L", "OPTION": "Alt_L", "ALT": "Alt_L",
    "META": "Super_L", "CMD": "Super_L", "COMMAND": "Super_L", "SUPER": "Super_L", "WIN": "Super_L", "WINDOWS": "Super_L",
    "CAPSLOCK": "Caps_Lock", "PRINTSCREEN": "Print", "MENU": "Menu",
    "-": "minus", "=": "equal", "+": "plus", "[": "bracketleft", "]": "bracketright", ";": "semicolon",
    "'": "apostrophe", ",": "comma", ".": "period", "/": "slash", "\\": "backslash", "`": "grave",
}
_MODIFIERS = {"Control_L", "Shift_L", "Alt_L", "Super_L", "Control_R", "Shift_R", "Alt_R", "Super_R"}
_BUTTONS = {"left": 1, "wheel": 2, "middle": 2, "right": 3, "back": 8, "forward": 9}


def keysym_name(key: str) -> str:
    k = str(key).strip()
    up = k.upper()
    if up in _KEYMAP:
        return _KEYMAP[up]
    if len(up) >= 2 and up[0] == "F" and up[1:].isdigit():
        return "F" + up[1:]
    if len(k) == 1:
        return k.lower() if k.isalpha() else _KEYMAP.get(k, k)
    return k


def scroll_clicks(scroll_x: int, scroll_y: int, px_per_click: int = 100) -> list[int]:
    """API scroll deltas (pixels) -> X11 wheel button clicks (4 up, 5 down, 6 left, 7 right)."""
    buttons: list[int] = []
    for delta, neg, pos in ((scroll_y, 4, 5), (scroll_x, 6, 7)):
        if not delta:
            continue
        b = neg if delta < 0 else pos
        buttons.extend([b] * max(1, abs(round(delta / px_per_click))))
    return buttons


def _dense_path(path: Sequence[tuple[int, int]], step: float = 40.0, max_points: int = 40) -> list[tuple[int, int]]:
    """Points after path[0], with intermediate stops: drag and drop only starts after real pointer movement."""
    total = sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(path, path[1:]))
    step = max(step, total / max_points)
    out: list[tuple[int, int]] = []
    for a, b in zip(path, path[1:]):
        n = max(1, int(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 / step))
        out += [(int(round(a[0] + (b[0] - a[0]) * i / n)), int(round(a[1] + (b[1] - a[1]) * i / n))) for i in range(1, n + 1)]
    return out


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------- backends

class XTestBackend:
    name = "xtest"

    def __init__(self, display_name: str | None = None):
        from Xlib import X, XK, display
        from Xlib.ext import xtest

        self.X, self.XK, self.xtest = X, XK, xtest
        self.d = display.Display(display_name)
        if not self.d.has_extension("XTEST"):
            raise RuntimeError("X server lacks the XTEST extension")
        self.root = self.d.screen().root
        self._lock = threading.Lock()
        self._scratch = self._find_scratch_keycode()

    def _find_scratch_keycode(self) -> int:
        mn, mx = self.d.display.info.min_keycode, self.d.display.info.max_keycode
        mapping = self.d.get_keyboard_mapping(mn, mx - mn + 1)
        for i in range(len(mapping) - 1, -1, -1):
            if all(ks == 0 for ks in mapping[i]):
                return mn + i
        return mx - 1

    def pointer(self) -> tuple[int, int]:
        # python-xlib Display objects are not thread-safe; v0.1 queried the pointer (video track, engine header)
        # concurrently with injection from the input thread without the lock
        with self._lock:
            p = self.root.query_pointer()
        return int(p.root_x), int(p.root_y)

    def move(self, x: int, y: int) -> None:
        with self._lock:
            self.xtest.fake_input(self.d, self.X.MotionNotify, x=int(x), y=int(y))
            self.d.sync()

    def button(self, button: int, down: bool) -> None:
        with self._lock:
            self.xtest.fake_input(self.d, self.X.ButtonPress if down else self.X.ButtonRelease, int(button))
            self.d.sync()

    def _keycode_for(self, ks_name: str) -> tuple[int, bool]:
        ks = self.XK.string_to_keysym(ks_name)
        if ks == 0 and len(ks_name) == 1:
            ks = ord(ks_name) if ord(ks_name) < 0x100 else 0x01000000 | ord(ks_name)
        if ks == 0:
            raise ValueError(f"unknown key {ks_name!r}")
        kc = self.d.keysym_to_keycode(ks)
        if kc:
            needs_shift = self.d.keycode_to_keysym(kc, 0) != ks and self.d.keycode_to_keysym(kc, 1) == ks
            return kc, needs_shift
        return 0, False

    def key(self, ks_name: str, down: bool) -> None:
        kc, _ = self._keycode_for(ks_name)
        if not kc:
            raise ValueError(f"key {ks_name!r} is not on the current keyboard map")
        with self._lock:
            self.xtest.fake_input(self.d, self.X.KeyPress if down else self.X.KeyRelease, kc)
            self.d.sync()

    def type_char(self, ch: str) -> None:
        if ch == "\n":
            self.key("Return", True); self.key("Return", False); return
        if ch == "\t":
            self.key("Tab", True); self.key("Tab", False); return
        name = ch
        ks = self.XK.string_to_keysym(name)
        if ks == 0:
            # punctuation has named keysyms; Xlib has a lookup table for chars
            ks = ord(ch) if ord(ch) < 0x100 else 0x01000000 | ord(ch)
        kc = self.d.keysym_to_keycode(ks)
        with self._lock:
            if kc:
                shift = self.d.keycode_to_keysym(kc, 0) != ks and self.d.keycode_to_keysym(kc, 1) == ks
                shift_kc = self.d.keysym_to_keycode(self.XK.string_to_keysym("Shift_L"))
                if shift:
                    self.xtest.fake_input(self.d, self.X.KeyPress, shift_kc)
                self.xtest.fake_input(self.d, self.X.KeyPress, kc)
                self.xtest.fake_input(self.d, self.X.KeyRelease, kc)
                if shift:
                    self.xtest.fake_input(self.d, self.X.KeyRelease, shift_kc)
                self.d.sync()
                return
            # Not on the keymap (emoji, CJK, ...): temporarily bind it to a spare keycode.
            sc = self._scratch
            self.d.change_keyboard_mapping(sc, [(ks, ks)])
            self.d.sync()
            time.sleep(0.01)
            self.xtest.fake_input(self.d, self.X.KeyPress, sc)
            self.xtest.fake_input(self.d, self.X.KeyRelease, sc)
            self.d.sync()
            time.sleep(0.01)
            self.d.change_keyboard_mapping(sc, [(0, 0)])
            self.d.sync()


class XdotoolBackend:
    name = "xdotool"

    def __init__(self):
        if not shutil.which("xdotool"):
            raise RuntimeError("xdotool not installed")

    def _run(self, *args) -> str:
        return subprocess.run(["xdotool", *map(str, args)], check=True, capture_output=True, text=True).stdout

    def pointer(self) -> tuple[int, int]:
        out = self._run("getmouselocation", "--shell")
        vals = dict(line.split("=", 1) for line in out.split() if "=" in line)
        return int(vals.get("X", 0)), int(vals.get("Y", 0))

    def move(self, x, y):
        self._run("mousemove", "--sync", int(x), int(y))

    def button(self, button, down):
        self._run("mousedown" if down else "mouseup", int(button))

    def key(self, ks_name, down):
        self._run("keydown" if down else "keyup", ks_name)

    def type_char(self, ch):
        self._run("type", "--delay", "0", "--", ch)


class DryRunBackend:
    """Records events; used by tests and --dry-run."""

    name = "dry-run"

    def __init__(self, start=(0, 0)):
        self.events: list[tuple] = []
        self._pos = tuple(start)

    def pointer(self):
        return self._pos

    def move(self, x, y):
        self._pos = (int(x), int(y))
        self.events.append(("move", int(x), int(y)))

    def button(self, button, down):
        self.events.append(("button", int(button), bool(down)))

    def key(self, ks_name, down):
        self.events.append(("key", ks_name, bool(down)))

    def type_char(self, ch):
        self.events.append(("char", ch))


def make_backend(prefer: str = "auto"):
    if prefer == "dry-run":
        return DryRunBackend()
    if host.IS_MAC:
        from .platforms.macos import make_input_backend

        return make_input_backend()
    from .platforms.linux.wayland import is_wayland

    if prefer in ("portal", "uinput") or (prefer == "auto" and is_wayland()):
        # v0.4 Wayland: RemoteDesktop portal, else /dev/uinput (X11 sessions never take this branch)
        from .platforms.linux.portal import make_wayland_input

        return make_wayland_input("auto" if prefer == "auto" else prefer)
    if prefer in ("auto", "xtest"):
        try:
            return XTestBackend()
        except Exception as e:
            if prefer == "xtest":
                raise
            log.warning("XTest unavailable (%s); falling back to xdotool", e)
    return XdotoolBackend()


# --------------------------------------------------------------------------- controller

class InputController:
    """High-level actions with human-ish cursor glides and cancellation."""

    def __init__(self, backend=None, glide_ms: int = 200, type_delay_ms: int = 6,
                 on_cursor: Callable[[int, int], None] | None = None,
                 on_action: Callable[[str, int, int], None] | None = None, snapback: bool = False):
        self.b = backend or make_backend()
        self.snapback = snapback               # v0.3: act with the core pointer, then put the user's pointer back
        self._vpos: tuple[int, int] | None = None
        self.glide_ms = glide_ms
        self.type_delay_ms = type_delay_ms
        self.on_cursor = on_cursor
        self.on_action = on_action
        self.cancel_event = threading.Event()
        if hasattr(self.b, "cancel_event"):
            self.b.cancel_event = self.cancel_event
        self._held_keys: list[str] = []
        self._held_buttons: list[int] = []
        self._seed = 0
        self.last_injected_key = 0.0

    def injected_recently(self, window: float = 0.3) -> bool:
        """True right after the agent pressed keys (so hotkey watchers can ignore our own Escapes)."""
        return time.monotonic() - self.last_injected_key < window

    # -- safety
    def _check(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def release_all(self) -> None:
        for b in reversed(self._held_buttons):
            try:
                self.b.button(b, False)
            except Exception:
                pass
        for k in reversed(self._held_keys):
            try:
                self.b.key(k, False)
            except Exception:
                pass
        self._held_buttons.clear()
        self._held_keys.clear()

    # -- v0.3 cursor hooks (MPX own cursor / snap-back)
    def task_begin(self) -> None:
        self._vpos = None
        fn = getattr(self.b, "task_begin", None)
        if fn is not None:
            fn()

    def task_end(self) -> None:
        fn = getattr(self.b, "task_end", None)
        if fn is not None:
            fn()

    def click_had_no_effect(self, x: int, y: int) -> None:
        fn = getattr(self.b, "click_had_no_effect", None)
        if fn is not None:
            fn(x, y)

    def _core_for(self, x: int, y: int) -> bool:
        if self.snapback:
            return True
        fn = getattr(self.b, "use_core_for", None)
        try:
            return bool(fn(x, y)) if fn is not None else False
        except Exception:
            return False

    def _core_ops(self):
        b = self.b
        return getattr(b, "core_pointer", b.pointer), getattr(b, "core_move", b.move), getattr(b, "core_button", b.button)

    def _snapback(self, x: int, y: int, fn: Callable[[Callable, Callable], None]) -> None:
        """Glide only the drawn cursor, then act with the core pointer and put the user's pointer back."""
        self.glide_to(x, y, virtual=True)
        cpointer, cmove, cbutton = self._core_ops()
        settle = float(getattr(self.b, "settle_s", 0.0))    # Windows apps read the pointer position asynchronously
        p0 = cpointer()
        try:
            cmove(x, y)
            if settle:
                time.sleep(settle)
            fn(cmove, cbutton)
            if settle:
                time.sleep(settle)
        finally:
            cmove(*p0)

    # -- pointer
    def pointer(self) -> tuple[int, int]:
        return self.b.pointer()

    def glide_to(self, x: int, y: int, ms: int | None = None, virtual: bool = False) -> None:
        """Smooth cursor glide. virtual=True animates only the drawn (overlay) cursor."""
        ms = self.glide_ms if ms is None else ms
        if virtual:
            start = self._vpos or self.b.pointer()
            mover = lambda px, py: None  # noqa: E731
        else:
            start = self.b.pointer()
            mover = self.b.move
        self._vpos = (int(x), int(y))
        dist = ((x - start[0]) ** 2 + (y - start[1]) ** 2) ** 0.5
        if ms <= 0 or dist < 3:
            self._check()
            mover(x, y)
            if self.on_cursor:
                self.on_cursor(x, y)
            return
        # duration grows gently with distance (Fitts-like), capped
        dur = min(ms * (0.6 + 0.4 * min(dist / 800.0, 1.5)), ms * 1.4) / 1000.0
        steps = max(4, int(dur * 240))
        self._seed += 1
        t0 = time.monotonic()
        for i, (px, py) in enumerate(iter_bezier(start, (x, y), steps, seed=self._seed), 1):
            self._check()
            mover(int(round(px)), int(round(py)))
            if self.on_cursor:
                self.on_cursor(int(round(px)), int(round(py)))
            target = t0 + dur * i / steps
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        mover(x, y)
        if self.on_cursor:
            self.on_cursor(x, y)

    def _with_modifiers(self, keys: Sequence[str] | None, fn: Callable[[], None]) -> None:
        mods = [keysym_name(k) for k in (keys or [])]
        try:
            for m in mods:
                self.b.key(m, True)
                self._held_keys.append(m)
            fn()
        finally:
            for m in reversed(mods):
                try:
                    self.b.key(m, False)
                finally:
                    if m in self._held_keys:
                        self._held_keys.remove(m)

    def click(self, x: int, y: int, button: str = "left", keys: Sequence[str] | None = None, count: int = 1) -> None:
        btn = _BUTTONS.get(button, 1)
        core = self._core_for(x, y)

        def presses(press):
            for i in range(count):
                self._check()
                press(btn, True)
                self._held_buttons.append(btn)
                time.sleep(0.012)
                press(btn, False)
                self._held_buttons.remove(btn)
                if i + 1 < count:
                    time.sleep(0.05)

        if core:
            self._snapback(x, y, lambda cmove, cbutton: (self.on_action and self.on_action(
                "double_click" if count == 2 else "click", x, y), self._with_modifiers(keys, lambda: presses(cbutton))))
            return
        self.glide_to(x, y)
        if self.on_action:
            self.on_action("double_click" if count == 2 else "click", x, y)
        self._with_modifiers(keys, lambda: presses(self.b.button))

    def double_click(self, x, y, keys=None):
        self.click(x, y, "left", keys, count=2)

    def move(self, x, y, keys=None):
        if self.snapback:
            # hover in snap-back mode would steal the user's pointer; only the drawn cursor moves
            self._with_modifiers(keys, lambda: self.glide_to(x, y, virtual=True))
            return
        self._with_modifiers(keys, lambda: self.glide_to(x, y))

    def drag(self, path: Sequence[tuple[int, int]], keys=None) -> None:
        if len(path) < 2:
            raise ValueError("drag requires at least two points")
        if self._core_for(*path[0]):
            def core_drag(cmove, cbutton):
                cbutton(1, True)
                self._held_buttons.append(1)
                try:
                    time.sleep(0.04)
                    for (px, py) in (_dense_path(path) if getattr(self.b, "dense_drag", False) else path[1:]):
                        cmove(px, py)
                        if self.on_cursor:
                            self.on_cursor(px, py)
                        time.sleep(0.03)
                    time.sleep(0.04)
                finally:
                    cbutton(1, False)
                    if 1 in self._held_buttons:
                        self._held_buttons.remove(1)
            self._snapback(path[0][0], path[0][1], lambda cm, cb: self._with_modifiers(keys, lambda: core_drag(cm, cb)))
            return
        self.glide_to(*path[0])
        if self.on_action:
            self.on_action("drag", *path[0])

        def do():
            self.b.button(1, True)
            self._held_buttons.append(1)
            try:
                time.sleep(0.04)
                for (px, py) in path[1:]:
                    self.glide_to(px, py, ms=max(60, self.glide_ms // 2))
                time.sleep(0.04)
            finally:
                self.b.button(1, False)
                if 1 in self._held_buttons:
                    self._held_buttons.remove(1)

        self._with_modifiers(keys, do)

    def scroll(self, x, y, scroll_x: int, scroll_y: int, keys=None) -> None:
        if self._core_for(x, y):
            def core_scroll(cmove, cbutton):
                for b in scroll_clicks(scroll_x, scroll_y):
                    self._check()
                    cbutton(b, True)
                    cbutton(b, False)
                    time.sleep(0.008)
            self._snapback(x, y, lambda cm, cb: self._with_modifiers(keys, lambda: core_scroll(cm, cb)))
            return
        self.glide_to(x, y)
        if self.on_action:
            self.on_action("scroll", x, y)

        def do():
            for b in scroll_clicks(scroll_x, scroll_y):
                self._check()
                self.b.button(b, True)
                self.b.button(b, False)
                time.sleep(0.008)

        self._with_modifiers(keys, do)

    def keypress(self, keys: Sequence[str]) -> None:
        """Press a chord (all keys down in order, then up in reverse)."""
        names = [keysym_name(k) for k in keys]
        if self.on_action:
            x, y = self.b.pointer()
            self.on_action("keypress", x, y)
        down: list[str] = []
        self.last_injected_key = time.monotonic()
        try:
            for n in names:
                self._check()
                self.last_injected_key = time.monotonic()
                self.b.key(n, True)
                down.append(n)
                self._held_keys.append(n)
            time.sleep(0.015)
        finally:
            for n in reversed(down):
                self.b.key(n, False)
                if n in self._held_keys:
                    self._held_keys.remove(n)
            self.last_injected_key = time.monotonic()

    def hotkey(self, combo: str) -> None:
        """'ctrl+shift+t' style convenience."""
        self.keypress([p for p in combo.replace(" ", "").split("+") if p])

    def type_text(self, text: str, on_progress: Callable[[str], None] | None = None) -> None:
        if self.on_action:
            x, y = self.b.pointer()
            self.on_action("type", x, y)
        typed = []
        for ch in text:
            self._check()
            self.last_injected_key = time.monotonic()
            self.b.type_char(ch)
            typed.append(ch)
            if on_progress:
                on_progress("".join(typed))
            if self.type_delay_ms:
                time.sleep(self.type_delay_ms / 1000.0)

    def wait(self, seconds: float = 1.0) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._check()
            time.sleep(0.02)
