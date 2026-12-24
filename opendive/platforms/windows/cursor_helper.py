"""Hides the system mouse pointer while OpenDive drives it. Runs as its own small process (standard library only).

Why a process: a hidden pointer must come back whatever happens. This one shows it again when its input closes, and
that happens when OpenDive quits, crashes or is ended in Task Manager. It also shows it when OpenDive goes silent.

Protocol on stdin: b"h" = hide (repeat it to keep the pointer hidden), b"s" = show.
"""
import ctypes
import os
import queue
import sys
import threading

SILENCE_S = 6.0                   # hidden and nothing heard for this long: show it, OpenDive hangs
SPI_SETCURSORS = 0x57
CURSOR_IDS = (32512, 32513, 32514, 32515, 32516, 32642, 32643, 32644, 32645, 32646, 32648, 32649, 32650, 32651)


class Magnifier:
    """Switches the pointer itself off, and leaves the user's cursor theme and size alone."""

    def __init__(self):
        self.dll = ctypes.WinDLL("magnification")
        if not self.dll.MagInitialize():
            raise OSError("MagInitialize failed")
        if not self.dll.MagShowSystemCursor(1):
            raise OSError("MagShowSystemCursor failed")

    def show(self, on):
        self.dll.MagShowSystemCursor(1 if on else 0)


class BlankCursors:
    """Where the magnifier is not available: empty pictures for the standard cursors, reloaded afterwards."""

    def __init__(self):
        self.user32 = ctypes.WinDLL("user32")
        self.user32.CreateCursor.restype = ctypes.c_void_p
        self.user32.SetSystemCursor.argtypes = [ctypes.c_void_p, ctypes.c_uint]

    def show(self, on):
        if on:
            self.user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)
            return
        for i in CURSOR_IDS:          # SetSystemCursor takes ownership, so every one needs its own
            c = self.user32.CreateCursor(None, 0, 0, 32, 32, b"\xff" * 128, b"\x00" * 128)
            if c:
                self.user32.SetSystemCursor(c, i)


def make(plan_b=False):
    for cls in ((BlankCursors,) if plan_b else (Magnifier, BlankCursors)):
        try:
            return cls()
        except (OSError, AttributeError):
            pass
    return None


def serve(read, pointer, silence_s=SILENCE_S):
    """read() -> bytes, b"" at the end. Always leaves with the pointer visible."""
    q = queue.Queue()

    def reader():
        while True:
            try:
                data = read()
            except OSError:
                data = b""
            q.put(data)
            if not data:
                return
    threading.Thread(target=reader, daemon=True).start()
    hidden = False
    try:
        while True:
            try:
                data = q.get(timeout=silence_s if hidden else None)
            except queue.Empty:
                data = b"s"
            if not data:
                return
            want = data[-1:] == b"h"
            if want != hidden:
                hidden = want
                pointer.show(not hidden)
    finally:
        pointer.show(True)


if __name__ == "__main__":
    p = make("--plan-b" in sys.argv)
    if p is not None:
        serve(lambda: os.read(0, 256), p)
