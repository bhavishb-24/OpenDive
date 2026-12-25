"""Sharing one mouse pointer with the user.

Windows has a single pointer. While OpenDive uses it, the real one is hidden and only OpenDive's own drawn cursor is
visible. Afterwards the pointer is back where the user left it. The user always wins: when they move the mouse, their
pointer shows up at once and OpenDive waits until they let go.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from ...input import Cancelled

log = logging.getLogger("opendive.windows.pointer")


class CursorHider:
    """Talks to cursor_helper.py. Everything here may fail quietly: the pointer then simply stays visible."""

    def __init__(self):
        self._p: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._failed = 0
        self.hidden = False
        self._sent = 0.0

    def start(self) -> None:
        with self._lock:
            self._start()

    def _start(self) -> None:
        if self._p is not None:
            if self._p.poll() is None:
                return
            self._failed += 1                    # it died: use the other way of hiding from now on
            self._p.stdin.close()
            self._p = None
        if self._failed > 2:
            return
        exe = Path(sys.executable)
        exe = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
        try:
            self._p = subprocess.Popen([str(exe), "-I", "-S", str(Path(__file__).with_name("cursor_helper.py")),
                                        *(["--plan-b"] if self._failed else [])], bufsize=0,
                                       stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
        except OSError as e:
            self._failed += 1
            log.warning("the pointer cannot be hidden: %s", e)

    def set(self, hidden: bool) -> None:
        now = time.monotonic()
        with self._lock:
            if hidden == self.hidden and (not hidden or now - self._sent < 1.0):
                return
            self.hidden, self._sent = hidden, now
            if hidden:
                self._start()
            if self._p is None:
                return
            try:
                self._p.stdin.write(b"h" if hidden else b"s")
            except (OSError, ValueError):        # start() notices, at the latest one second later
                pass

    def close(self) -> None:
        self.set(False)
        with self._lock:
            p, self._p, self._failed = self._p, None, 99
        if p is not None:
            try:
                p.stdin.close()
            except OSError:
                pass


class PointerGuard:
    STILL_S = 0.35              # before the first move of a task: let the user finish their own movement
    RELEASE_S = 0.9             # after the user took the mouse in the middle of a task
    GIVE_UP_S = 15.0
    OWN_S = 0.06                # a position read this soon after our own move is ours

    def __init__(self, position: Callable[[], tuple[int, int]], move: Callable[[int, int], None],
                 hide: Callable[[bool], None], clock=time.monotonic, sleep=time.sleep):
        self.position, self._move, self.hide = position, move, hide
        self.clock, self.sleep = clock, sleep
        self.notice: Callable[[str], None] | None = None
        self._lock = threading.Lock()
        self._depth = 0
        self._stop: threading.Event | None = None
        self._reset((0, 0))

    def _reset(self, p) -> None:
        self.home = p
        self._expected = p
        self._user_at = self._own_at = -1e9
        self._used = self._told = False

    @property
    def active(self) -> bool:
        return self._depth > 0

    # -- task
    def begin(self) -> None:
        with self._lock:
            self._depth += 1
            if self._depth > 1:
                return
            self._reset(self.position())
            self._stop = threading.Event()
        threading.Thread(target=self._watch, args=(self._stop,), name="opendive-pointer", daemon=True).start()

    def end(self) -> None:
        with self._lock:
            if self._depth == 0:
                return
            self._depth -= 1
            if self._depth:
                return
            self._stop.set()
        self.poll()
        try:
            if self._used and self.clock() - self._user_at > 0.5:
                self._move(*self.home)
        except RuntimeError as e:                # locked screen
            log.info("pointer not put back: %s", e)
        finally:
            self.hide(False)

    # -- called around every move OpenDive makes
    def before_move(self, cancelled: Callable[[], bool] = lambda: False) -> None:
        if not self.active:
            return
        t0 = self.clock()
        while self.clock() - self._user_at < (self.RELEASE_S if self._told else self.STILL_S):
            if cancelled():
                raise Cancelled()
            if self.clock() - t0 > self.GIVE_UP_S:
                self._say("You are using the mouse, so I stopped.")
                raise Cancelled()
            self.sleep(0.02)
            self.poll()
        self._used, self._expected = True, None
        self._own_at = self.clock()
        self.hide(True)

    def moved(self) -> None:
        self._own_at = self.clock()
        self._expected = None

    # -- the user's hand
    def _watch(self, stop: threading.Event) -> None:
        while not stop.wait(0.02):
            try:
                self.poll()
                if self._used and self.clock() - self._user_at > self.RELEASE_S:
                    self.hide(True)              # also tells the helper that OpenDive is alive
            except Exception as e:  # pragma: no cover - e.g. the session is being locked
                log.debug("pointer watch: %s", e)

    def poll(self) -> None:
        if self.clock() - self._own_at < self.OWN_S:
            self._expected = None
            return
        p = self.position()
        e = self._expected
        if e is None:                            # learn where our move really ended (screen edges clamp it)
            self._expected = p
        elif abs(p[0] - e[0]) > 3 or abs(p[1] - e[1]) > 3:
            self._expected = self.home = p
            self._user_at = self.clock()
            self.hide(False)
            if self._used and not self._told:
                self._told = True
                self._say("You have the mouse. I go on when you let go.")

    def _say(self, text: str) -> None:
        if self.notice is not None:
            self.notice(text)
