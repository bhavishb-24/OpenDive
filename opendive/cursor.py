"""OpenDive's own cursor (v0.3): an X11 MPX second master pointer, so YOUR mouse stays where it is.

    xinput create-master opendive   ->  "opendive pointer" (+ "opendive keyboard", "opendive XTEST pointer")

Our injection connection makes that master its ClientPointer (XI2 XISetClientPointer), so XTest motion/button
events from it drive the second pointer and QueryPointer returns its position; keys still go through a normal
connection (the real keyboard focus). The second pointer's own X sprite is made blank (XIDefineCursor on the
windows it visits) and the overlay paints the Ember cursor instead, fading in only while a task runs.
Between tasks it is parked in the bottom-right corner (invisible).

Fallbacks:
  * apps that read the core pointer (Wine, some Java/Steam windows: cursor_fallback_apps, or learned when a
    click visibly did nothing): "snap-back" - save your pointer, act with the core pointer, restore instantly.
  * no XInput 2 / xinput: cursor_mode = snapback for everything.
The master is removed on exit (atexit + signal handlers) and stale ones from a crash are removed at start.
"""
from __future__ import annotations

import atexit
import logging
import re
import shutil
import signal
import subprocess
import threading
import time

from . import host
from .input import XTestBackend

log = logging.getLogger("opendive.cursor")

MASTER = "opendive"
POINTER = f"{MASTER} pointer"

# --------------------------------------------------------------------------- xinput CLI helpers


def _xinput(*args, timeout: float = 3.0) -> str:
    return subprocess.run(["xinput", *args], capture_output=True, text=True, timeout=timeout, check=True).stdout


_LINE = re.compile(r"^[\W_]*(?P<name>.+?)\s+id=(?P<id>\d+)\s+\[(?P<kind>master pointer|master keyboard|slave\s+pointer|"
                   r"slave\s+keyboard|floating slave)\s*(?:\((?P<pair>\d+)\))?\]")


def parse_devices(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        m = _LINE.match(line.strip())
        if m:
            out.append({"name": m.group("name").strip(), "id": int(m.group("id")), "kind": " ".join(m.group("kind").split()),
                        "pair": int(m.group("pair")) if m.group("pair") else None})
    return out


def find_master(devices: list[dict], name: str = POINTER) -> dict | None:
    return next((d for d in devices if d["name"] == name and d["kind"] == "master pointer"), None)


def remove_stale_masters(runner=_xinput) -> int:
    """Remove 'opendive pointer' masters left behind by a crash. Returns how many were removed."""
    if not shutil.which("xinput") and runner is _xinput:
        return 0
    n = 0
    try:
        for d in parse_devices(runner("list", "--short")):
            if d["name"] == POINTER and d["kind"] == "master pointer":
                runner("remove-master", str(d["id"]))
                n += 1
    except Exception as e:
        log.debug("stale master cleanup failed: %s", e)
    return n


# --------------------------------------------------------------------------- raw XI2 requests (python-xlib has no wrappers)

def _xi_requests():
    from Xlib.protocol import rq

    class XISetClientPointer(rq.Request):
        _request = rq.Struct(rq.Card8("opcode"), rq.Opcode(44), rq.RequestLength(), rq.Window("window"),
                             rq.Card16("deviceid"), rq.Pad(2))

    class XIDefineCursor(rq.Request):
        _request = rq.Struct(rq.Card8("opcode"), rq.Opcode(46), rq.RequestLength(), rq.Window("window"),
                             rq.Cursor("cursor"), rq.Card16("deviceid"), rq.Pad(2))
    return XISetClientPointer, XIDefineCursor


class MPXBackend(XTestBackend):
    """XTest backend whose POINTER is OpenDive's own MPX master; keyboard stays on the core keyboard."""

    name = "mpx"

    def __init__(self, display_name: str | None = None, fallback_apps: list | None = None, runner=_xinput):
        if not shutil.which("xinput") and runner is _xinput:
            raise RuntimeError("xinput not installed (sudo apt install xinput)")
        super().__init__(display_name)                 # keyboard / core connection
        from Xlib import X, display

        if not self.d.has_extension("XInputExtension"):
            raise RuntimeError("X server lacks XInput 2")
        self._run = runner
        remove_stale_masters(runner)
        runner("create-master", MASTER)
        self._removed = False
        _register_cleanup(self)
        try:
            master = None
            for _ in range(20):
                master = find_master(parse_devices(runner("list", "--short")))
                if master:
                    break
                time.sleep(0.05)
            if master is None:
                raise RuntimeError("MPX master did not appear")
            self.master_id = master["id"]
            self.pd = display.Display(display_name)    # pointer connection
            self._plock = threading.Lock()
            set_cp, define = _xi_requests()
            self._define = define
            self._xi_op = self.pd.display.get_extension_major("XInputExtension")
            set_cp(display=self.pd.display, opcode=self._xi_op, window=0, deviceid=self.master_id)
            self.pd.sync()
            self.proot = self.pd.screen().root
            pix = self.proot.create_pixmap(1, 1, 1)
            self._blank = pix.create_cursor(pix, (0, 0, 0), (0, 0, 0), 0, 0)
            self._blanked: set[int] = set()
            g = self.proot.get_geometry()
            self.W, self.H = int(g.width), int(g.height)
            self.fallback_apps = {a.lower() for a in (fallback_apps or [])}
            self.learned_fallback: set[str] = set()
            self._X = X
            self.park()
            self._verify_independent()
        except Exception:
            self.remove()
            raise
        log.info("own cursor: MPX master %s (id %d)", POINTER, self.master_id)

    # -- lifecycle
    def remove(self) -> None:
        if getattr(self, "_removed", True):
            return
        self._removed = True
        try:
            remove_stale_masters(self._run)
        except Exception:
            pass
        for d in (getattr(self, "pd", None),):
            try:
                d.close()
            except Exception:
                pass

    close = remove

    def _verify_independent(self) -> None:
        """Our pointer must move without moving the user's (otherwise the client pointer did not take)."""
        core = super().pointer()
        tx, ty = (self.W // 3, self.H // 3) if core != (self.W // 3, self.H // 3) else (self.W // 4, self.H // 4)
        self.move(tx, ty)
        mine = self.pointer()
        core2 = super().pointer()
        self.park()
        if mine != (tx, ty) or core2 != core:
            raise RuntimeError(f"second pointer not independent (ours {mine}, core {core}->{core2})")

    # -- pointer ops on the MPX master
    def pointer(self) -> tuple[int, int]:
        with self._plock:
            p = self.proot.query_pointer()
        return int(p.root_x), int(p.root_y)

    def core_pointer(self) -> tuple[int, int]:
        return super().pointer()

    def move(self, x: int, y: int) -> None:
        with self._plock:
            self.xtest.fake_input(self.pd, self.X.MotionNotify, x=int(x), y=int(y))
            self.pd.sync()

    def button(self, button: int, down: bool) -> None:
        with self._plock:
            self._blank_under()
            self.xtest.fake_input(self.pd, self.X.ButtonPress if down else self.X.ButtonRelease, int(button))
            self.pd.sync()

    def _blank_under(self) -> None:
        """Hide the second pointer's X sprite on the window it is over (the overlay draws the Ember one)."""
        try:
            w = self.proot
            chain = [w.id]
            for _ in range(8):
                child = w.query_pointer().child
                if not child:
                    break
                w = child
                chain.append(w.id)
            for wid in chain:
                if wid not in self._blanked:
                    self._define(display=self.pd.display, opcode=self._xi_op, window=wid, cursor=self._blank,
                                 deviceid=self.master_id)
                    self._blanked.add(wid)
                    if len(self._blanked) > 4000:
                        self._blanked.clear()
        except Exception as e:
            log.debug("blank cursor failed: %s", e)

    def park(self) -> None:
        self.move(self.W - 1, self.H - 1)
        with self._plock:
            self._blank_under()

    # -- task hooks (InputController)
    def task_begin(self) -> None:
        cx, cy = self.core_pointer()          # emerge from where the user's mouse is
        self.move(cx, cy)
        with self._plock:
            self._blank_under()

    def task_end(self) -> None:
        self.park()

    # -- per-app fallback (snap-back with the core pointer)
    def wm_class_at(self, x: int, y: int) -> str:
        """WM_CLASS of the application window at screen point (x, y) ('' if unknown)."""
        try:
            with self._lock:
                w = self.root
                for _ in range(10):
                    child = w.translate_coords(self.root, int(x), int(y)).child
                    if not child:
                        return ""
                    cls = child.get_wm_class()
                    if cls:
                        return cls[1] or cls[0] or ""
                    w = child
        except Exception:
            pass
        return ""

    def use_core_for(self, x: int, y: int) -> bool:
        cls = self.wm_class_at(x, y).lower()
        return bool(cls) and (cls in self.fallback_apps or cls in self.learned_fallback)

    def click_had_no_effect(self, x: int, y: int) -> None:
        cls = self.wm_class_at(x, y).lower()
        if cls and cls not in self.learned_fallback:
            log.info("clicks in %r had no visible effect with the second pointer: using snap-back there", cls)
            self.learned_fallback.add(cls)

    def core_move(self, x: int, y: int) -> None:
        XTestBackend.move(self, x, y)

    def core_button(self, button: int, down: bool) -> None:
        XTestBackend.button(self, button, down)


# --------------------------------------------------------------------------- cleanup on exit / crash

_LIVE: list = []
_HOOKED = False


def _cleanup_all(*_a) -> None:
    for b in list(_LIVE):
        try:
            b.remove()
        except Exception:
            pass
    _LIVE.clear()


def _register_cleanup(b) -> None:
    global _HOOKED
    _LIVE.append(b)
    if _HOOKED:
        return
    _HOOKED = True
    atexit.register(_cleanup_all)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            prev = signal.getsignal(sig)

            def handler(signum, frame, prev=prev):
                _cleanup_all()
                if callable(prev) and prev not in (signal.SIG_DFL, signal.SIG_IGN):
                    prev(signum, frame)
                else:
                    # SystemExit raised inside a GLib callback is swallowed by PyGObject; the master is gone now
                    import os

                    os._exit(128 + signum)
            signal.signal(sig, handler)
        except (ValueError, OSError):      # not in the main thread
            pass


def make_cursor_backend(mode: str = "auto", fallback_apps: list | None = None, wayland_input: str = "auto"):
    """Returns (backend, snapback: bool). mode: auto | mpx | snapback | shared."""
    if host.IS_MAC:
        from .platforms import macos

        return macos.make_cursor_backend(mode)
    if host.IS_WINDOWS:
        from .platforms import windows

        return windows.make_cursor_backend(mode, fallback_apps)
    from .platforms.linux.wayland import is_wayland

    if is_wayland():
        # v0.4: Wayland has no second pointer and the real pointer position can't be read back for a snap-back,
        # so the portal / uinput pointer is shared (the Ember cursor is still drawn by the overlay)
        from .input import make_backend

        return make_backend("auto" if wayland_input == "auto" else wayland_input), False
    if mode in ("auto", "mpx"):
        try:
            return MPXBackend(fallback_apps=fallback_apps), False
        except Exception as e:
            if mode == "mpx":
                raise
            log.warning("own cursor (MPX) unavailable: %s; using snap-back (your pointer returns after each action)", e)
            return XTestBackend(), True
    if mode == "snapback":
        return XTestBackend(), True
    return XTestBackend(), False
