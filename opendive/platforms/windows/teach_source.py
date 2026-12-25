"""Teach mode's eyes on Windows: the user's clicks, wheel and keys while they show a task.

Uses raw input, which only listens (a hook would put Python between the mouse and every program). Left out: what OpenDive
does itself, its own windows, private apps, and everything typed into a password field. When it cannot be told whether a field
is a password field, the text is left out too.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
import unicodedata

from . import hotkeys, privacy
from . import win32 as w
from .entry import was_open
from .inputs import _VK

log = logging.getLogger("opendive.windows.teach")

SHIFT, CTRL, ALT, CAPS, WIN = 0x10, 0x11, 0x12, 0x14, (0x5B, 0x5C)
HELD = {SHIFT: "shift", CTRL: "ctrl", ALT: "alt", 0x5B: "super", 0x5C: "super", CAPS: ""}
LEFT, RIGHT, MIDDLE, WHEEL = 0x1, 0x4, 0x10, 0x400
MOVES_FOCUS = {"Return", "KP_Enter", "Tab"}
DEAD = {"`": "\u0300", "´": "\u0301", "'": "\u0301", "^": "\u0302", "~": "\u0303", "¨": "\u0308", '"': "\u0308", "°": "\u030a",
        "¸": "\u0327", "ˇ": "\u030c"}
LEFT_OUT = "I left out typing I wasn't sure was safe to keep, like passwords."
_NAMES: dict = {}
for _n, _k in _VK.items():
    _NAMES.setdefault(_k, _n)


def key_name(vk: int, ext: bool) -> str:
    """The recorder's name of a key that types nothing (or is part of a shortcut)."""
    n = _NAMES.get((vk, ext)) or _NAMES.get((vk, not ext))
    if n:
        return n
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    if 0x60 <= vk <= 0x69:
        return str(vk - 0x60)
    return chr(vk).lower() if 0x30 <= vk <= 0x5A else ""


def accent(dead: str, ch: str) -> str:
    """´ then e -> é"""
    return unicodedata.normalize("NFC", ch + DEAD[dead]) if dead in DEAD and ch.isalpha() else dead + ch


def typed(vk: int, scan: int, held: set[str], caps: bool, layout) -> tuple[str, bool]:
    """(character, is it a dead key) on the user's keyboard layout."""
    state = (ctypes.c_ubyte * 256)()
    for k, n in ((SHIFT, "shift"), (CTRL, "ctrl"), (ALT, "alt")):
        state[k] = 0x80 if n in held else 0
    state[CAPS] = 1 if caps else 0
    buf = ctypes.create_unicode_buffer(8)
    n = w.user32.ToUnicodeEx(vk, scan, state, buf, 8, 4, layout)       # 4: leave the user's own dead key alone
    return buf.value[:1] if n < 0 else buf.value[:n], n < 0


def is_ours(hwnd) -> bool:
    if not hwnd:
        return False
    pid = w.window_pid(hwnd)
    if pid == ctypes.windll.kernel32.GetCurrentProcessId():
        return True
    return w.process_exe(pid).lower().startswith("python") and w.window_text(hwnd).startswith("OpenDive")


def front_title() -> str:
    """'Letter - Notepad' -> 'Notepad'"""
    return w.window_text(w.user32.GetForegroundWindow()).split(" - ")[-1].strip()[:60]


class PasswordCheck:
    """Asks Windows whether the field with the keyboard is a password field; None = no answer."""

    def __init__(self):
        from .accessibility import _connect, _Worker

        self._worker = _Worker(_connect)
        self._worker.ready.wait(5)

    def __call__(self) -> bool | None:
        def job(ctx):
            return bool(ctx[0].GetFocusedElement().CurrentIsPassword)
        return self._worker.call(job, 0.3)


class KeyReader:
    """Raw key events -> what the recorder understands. No Windows calls, so it can be tested anywhere."""

    def __init__(self, emit, caps: bool = False, own=frozenset()):
        self.emit, self.caps, self.own = emit, caps, own
        self.down: set[int] = set()
        self._win_alone = False

    def held(self) -> set[str]:
        return {HELD[k] for k in self.down if HELD.get(k)}

    def event(self, vk: int, scan: int, ext: bool, down: bool) -> None:
        if vk == 0xFF:
            return
        if vk in HELD:
            if vk == CAPS and down and vk not in self.down:
                self.caps = not self.caps
            if vk in WIN and down and vk not in self.down:
                self._win_alone = not self.down
            elif vk not in WIN:
                self._win_alone = False
            (self.down.add if down else self.down.discard)(vk)
            if vk in WIN and not down and self._win_alone:
                self._win_alone = False
                self.emit(0, 0, False, {"win"}, self.caps)              # the Start menu
            return
        if not down:
            return
        self._win_alone = False
        held = self.held()
        if (frozenset(held), vk) not in self.own:
            self.emit(vk, scan, ext, held, self.caps)


class WindowsRecordSource:
    def __init__(self, recorder, injected_recently=None, secret=None):
        self.rec, self.injected_recently = recorder, injected_recently or (lambda: False)
        self.secret = secret
        self.note, self.by_escape = "", False
        self._q: queue.Queue = queue.Queue()
        self._moves = 0                              # how often the keyboard may have gone to another field
        self._known: tuple[int, bool] = (-1, True)   # (moves, was it a password field)
        self._dead = ""
        self._notch = 0
        self._tid = 0
        self._ready = threading.Event()
        self._ok = False

    # -- lifecycle
    def start(self) -> bool:
        if not hotkeys.raw_keyboard:
            return False
        if self.secret is None:
            self.secret = PasswordCheck()
        threading.Thread(target=self._mouse, name="opendive-teach-mouse", daemon=True).start()
        self._ready.wait(3)
        if not self._ok:
            return False
        self.keys = KeyReader(self._key, bool(w.user32.GetKeyState(CAPS) & 1), frozenset(hotkeys.own))
        threading.Thread(target=self._work, name="opendive-teach", daemon=True).start()
        hotkeys.key_listeners.append(self._raw_key)
        return True

    def stop(self) -> None:
        if self._raw_key in hotkeys.key_listeners:
            hotkeys.key_listeners.remove(self._raw_key)
        if self._tid:
            w.user32.PostThreadMessageW(self._tid, w.WM_QUIT, 0, 0)
        end = time.monotonic() + 2.0                 # let the last click be understood before the recording is closed
        while self._ok and self._q.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.02)
        self._q.put(None)
        steps = self.rec.steps
        while self.by_escape and steps and steps[-1].keys == ["Escape"]:      # "Esc Esc" ended it, that is not a step
            steps.pop()

    # -- listening threads: only note what happened, understanding it comes later
    def _raw_key(self, vk: int, scan: int, ext: bool, down: bool, from_device: bool) -> None:
        if from_device or not self.injected_recently():
            self.keys.event(vk, scan, ext, down)

    def _key(self, vk, scan, ext, held, caps) -> None:
        hwnd = w.user32.GetForegroundWindow()
        if vk and (was_open(hotkeys.event_ms) or is_ours(hwnd) or privacy.is_private(hwnd)):
            return
        layout = w.user32.GetKeyboardLayout(w.user32.GetWindowThreadProcessId(hwnd, None))
        self._q.put((self.key, (vk, scan, ext, held, caps, layout, self._moves)))
        if not vk or key_name(vk, ext) in MOVES_FOCUS or held - {"shift"}:
            self._moves += 1

    def _buttons(self, flags: int, data: int, ms: int) -> None:
        x, y = w.cursor_pos()
        hwnd = w.user32.GetAncestor(w.user32.WindowFromPoint(w.wt.POINT(x, y)), 2)
        if was_open(ms, (x, y)) or is_ours(hwnd) or privacy.is_private(hwnd):
            return
        if flags & WHEEL:
            self._notch -= ctypes.c_short(data).value
            n = int(self._notch / 120)
            if n:
                self._notch -= n * 120
                self._q.put((self.rec.on_scroll, (x, y, n)))
        swap = bool(w.user32.GetSystemMetrics(w.SM_SWAPBUTTON))
        for bit, name in ((LEFT, "right" if swap else "left"), (RIGHT, "left" if swap else "right"), (MIDDLE, "middle")):
            if flags & bit:
                self._moves += 1
                self._q.put((self.rec.on_click, (x, y, name)))

    def _mouse(self) -> None:
        self._tid = w.kernel32.GetCurrentThreadId()
        hwnd = w.user32.CreateWindowExW(0, "Static", None, 0, 0, 0, 0, 0, w.wt.HWND(w.HWND_MESSAGE), None, None, None)
        size = ctypes.sizeof(w.RAWINPUTDEVICE)
        dev = w.RAWINPUTDEVICE(1, 2, w.RIDEV_INPUTSINK, hwnd)
        self._ok = bool(w.user32.RegisterRawInputDevices(ctypes.byref(dev), 1, size))
        self._ready.set()
        msg, ri = w.wt.MSG(), w.RAWINPUT_MS()
        while self._ok and w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == w.WM_INPUT:
                n = w.wt.UINT(ctypes.sizeof(ri))
                got = w.user32.GetRawInputData(msg.lParam, w.RID_INPUT, ctypes.byref(ri), ctypes.byref(n),
                                               ctypes.sizeof(w.RAWINPUTHEADER))
                if got not in (0, 0xFFFFFFFF) and ri.header.dwType == 0 and ri.mouse.usButtonFlags:
                    try:
                        if ri.header.hDevice or not self.injected_recently():
                            self._buttons(ri.mouse.usButtonFlags, ri.mouse.usButtonData, msg.time)
                    except Exception:
                        log.debug("teach click failed", exc_info=True)
            w.user32.DispatchMessageW(ctypes.byref(msg))
        dev = w.RAWINPUTDEVICE(1, 2, w.RIDEV_REMOVE, None)
        w.user32.RegisterRawInputDevices(ctypes.byref(dev), 1, size)
        w.user32.DestroyWindow(hwnd)

    # -- worker thread
    def _work(self) -> None:
        while True:
            job = self._q.get()
            try:
                if job is None:
                    return
                job[0](*job[1])
            except Exception:
                log.debug("teach event failed", exc_info=True)
            finally:
                self._q.task_done()

    def _safe(self, moves: int) -> bool:
        """Did this key go to a field that is not a password field?"""
        secret = self.secret() if self.rec.active else True
        if moves == self._moves:                     # still the same field, so the answer is about it
            self._known = (moves, secret is not False)
        return self._known == (moves, False)

    def key(self, vk, scan, ext, held, caps, layout, moves) -> None:
        if not vk:
            self._dead = ""
            return self.rec.on_key("super", "", ())
        ch, dead = typed(vk, scan, held, caps, layout) if "super" not in held else ("", False)
        types = bool(ch) and ch.isprintable() and (held & {"ctrl", "alt"} in (set(), {"ctrl", "alt"}))    # both = AltGr
        name = key_name(vk, ext)
        if (types or name in ("BackSpace", "Delete") and not held) and not self._safe(moves):
            self.note, self._dead = LEFT_OUT, ""
            return
        if types and dead:
            self._dead = ch
            return
        if types:
            for c in accent(self._dead, ch) if self._dead else ch:
                self.rec.on_key(c, c, ())
        elif name or ch:
            self.rec.on_key(name or ch, "", tuple(m for m in ("ctrl", "alt", "shift", "super") if m in held))
        self._dead = ""
