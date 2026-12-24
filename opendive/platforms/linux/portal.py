"""xdg-desktop-portal client for Wayland (v0.4): ScreenCast + RemoteDesktop + GlobalShortcuts.

The portal API is request/response over D-Bus: each call returns a Request object path and the answer arrives
later as org.freedesktop.portal.Request::Response(u code, a{sv} results) on that path. The path is predictable:
/org/freedesktop/portal/desktop/request/<sender, ':' dropped and '.' -> '_'>/<handle_token>, so we subscribe
before calling (no race). All D-Bus traffic goes through a small `transport` object so the message handling is
unit-tested with a fake portal (tests/test_v04_wayland.py).

Permission is asked once: Start returns a `restore_token` (persist_mode 2 = until revoked) that we keep in
~/.config/opendive/portal.json and pass back next time; tokens are single-use, so every Start saves the new one.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

log = logging.getLogger("opendive.portal")

BUS_NAME = "org.freedesktop.portal.Desktop"
OBJ_PATH = "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal."
SOURCE_MONITOR = 1
DEVICE_KEYBOARD, DEVICE_POINTER = 1, 2
CURSOR_HIDDEN, CURSOR_EMBEDDED, CURSOR_METADATA = 1, 2, 4
PERSIST_UNTIL_REVOKED = 2
BTN = {1: 0x110, 2: 0x112, 3: 0x111}            # evdev BTN_LEFT / BTN_MIDDLE / BTN_RIGHT
RESPONSE_TIMEOUT = 180.0                         # the user may need a while to answer the permission dialog

_tok = itertools.count(1)


class PortalError(RuntimeError):
    pass


def request_path(sender: str, token: str) -> str:
    """':1.42' + 'od3' -> '/org/freedesktop/portal/desktop/request/1_42/od3'."""
    return f"{OBJ_PATH}/request/{sender.lstrip(':').replace('.', '_')}/{token}"


def new_token(prefix: str = "opendive") -> str:
    return f"{prefix}{os.getpid()}_{next(_tok)}"


def check_response(code: int, results: dict, what: str) -> dict:
    """Response codes: 0 success, 1 cancelled by the user, 2 other error."""
    if code == 0:
        return results or {}
    if code == 1:
        raise PortalError(f"{what}: you declined the screen-sharing / remote-control request")
    raise PortalError(f"{what}: the portal reported an error (code {code})")


def parse_streams(results: dict) -> list[dict]:
    """Start results 'streams' a(ua{sv}) -> [{'node_id', 'x', 'y', 'w', 'h', 'source_type'}]."""
    out = []
    for item in results.get("streams") or []:
        node, props = item[0], (item[1] if len(item) > 1 else {}) or {}
        pos = props.get("position") or (0, 0)
        size = props.get("size") or (0, 0)
        out.append({"node_id": int(node), "x": int(pos[0]), "y": int(pos[1]), "w": int(size[0]), "h": int(size[1]),
                    "source_type": int(props.get("source_type", SOURCE_MONITOR))})
    return out


def keysym_for_char(ch: str) -> int:
    """Unicode character -> X keysym (Latin-1 maps directly, the rest uses the 0x01000000 Unicode range)."""
    cp = ord(ch)
    if ch == "\n":
        return 0xFF0D
    if ch == "\t":
        return 0xFF09
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x01000000 | cp


def keysym_for_name(name: str) -> int:
    from Xlib import XK            # pure-Python table, no X connection

    aliases = {"ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L",
               "meta": "Super_L", "cmd": "Super_L", "win": "Super_L", "enter": "Return", "esc": "Escape",
               "del": "Delete", "pgup": "Prior", "pgdn": "Next", "space": "space", "backspace": "BackSpace"}
    n = aliases.get(name.lower(), name)
    ks = XK.string_to_keysym(n)
    if not ks and len(n) == 1:
        ks = keysym_for_char(n)
    if not ks:
        raise ValueError(f"unknown key {name!r}")
    return ks


# --------------------------------------------------------------------------- token store

class TokenStore:
    def __init__(self, path: Path | None = None):
        if path is None:
            from ...config import config_dir

            path = config_dir() / "portal.json"
        self.path = path

    def get(self, key: str = "restore_token") -> str:
        try:
            return str(json.loads(self.path.read_text()).get(key) or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def put(self, token: str, key: str = "restore_token") -> None:
        try:
            d = json.loads(self.path.read_text()) if self.path.exists() else {}
        except (OSError, ValueError):
            d = {}
        d[key] = token
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(d))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass


# --------------------------------------------------------------------------- transport

class GioTransport:
    """Real D-Bus transport: a private GLib main context on its own thread delivers the Response signals."""

    def __init__(self):
        from gi.repository import Gio, GLib

        self.Gio, self.GLib = Gio, GLib
        self.ctx = GLib.MainContext.new()
        self._ready = threading.Event()
        self._loop = None
        self._thread = threading.Thread(target=self._run, name="opendive-portal", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def _run(self):
        GLib = self.GLib
        self.ctx.push_thread_default()
        self.bus = self.Gio.bus_get_sync(self.Gio.BusType.SESSION, None)    # signals dispatch on self.ctx
        self._loop = GLib.MainLoop.new(self.ctx, False)
        self._ready.set()
        self._loop.run()

    @property
    def sender(self) -> str:
        return self.bus.get_unique_name()

    def _on_ctx(self, fn):
        done, box = threading.Event(), {}

        def run():
            try:
                box["v"] = fn()
            except Exception as e:      # pragma: no cover
                box["e"] = e
            done.set()
            return False
        src = self.GLib.idle_source_new()
        src.set_callback(run)
        src.attach(self.ctx)
        done.wait(30)
        if "e" in box:
            raise box["e"]
        return box.get("v")

    def subscribe(self, path: str, member: str, cb: Callable[[tuple], None], iface: str = "org.freedesktop.portal.Request"):
        return self._on_ctx(lambda: self.bus.signal_subscribe(
            BUS_NAME, iface, member, path, None, self.Gio.DBusSignalFlags.NONE,
            lambda *a: cb(a[5].unpack())))

    def unsubscribe(self, sid) -> None:
        self._on_ctx(lambda: self.bus.signal_unsubscribe(sid))

    def call(self, iface: str, method: str, signature: str, args: tuple, want_fd: bool = False):
        GLib, Gio = self.GLib, self.Gio
        params = GLib.Variant(signature, args)
        if want_fd:
            res, fds = self.bus.call_with_unix_fd_list_sync(BUS_NAME, OBJ_PATH, IFACE + iface, method, params, None,
                                                           Gio.DBusCallFlags.NONE, 30000, None, None)
            idx = res.unpack()[0]
            return fds.get(idx)
        res = self.bus.call_sync(BUS_NAME, OBJ_PATH, IFACE + iface, method, params, None, Gio.DBusCallFlags.NONE,
                                 30000, None)
        return res.unpack() if res is not None else ()

    @staticmethod
    def u(v: int):
        from gi.repository import GLib

        return GLib.Variant("u", int(v))

    @staticmethod
    def s(v: str):
        from gi.repository import GLib

        return GLib.Variant("s", str(v))

    @staticmethod
    def b(v: bool):
        from gi.repository import GLib

        return GLib.Variant("b", bool(v))

    @staticmethod
    def o(v: str):
        from gi.repository import GLib

        return GLib.Variant("o", str(v))

    @staticmethod
    def as_(v):
        from gi.repository import GLib

        return GLib.Variant("a(sa{sv})", v)

    def close(self):
        if self._loop is not None:
            self._loop.quit()


# --------------------------------------------------------------------------- session

@dataclass
class PortalSession:
    handle: str = ""
    streams: list = field(default_factory=list)
    devices: int = 0
    pipewire_fd: int = -1
    remote_desktop: bool = False


class PortalClient:
    def __init__(self, transport=None, tokens: TokenStore | None = None, timeout: float = RESPONSE_TIMEOUT):
        self.t = transport or GioTransport()
        self.tokens = tokens or TokenStore()
        self.timeout = timeout

    def request(self, iface: str, method: str, signature: str, build_args: Callable[[str], tuple]) -> dict:
        """Subscribe to the predicted Request path, make the call, wait for Response."""
        token = new_token()
        path = request_path(self.t.sender, token)
        box: dict = {}
        ev = threading.Event()

        def on_response(params):
            box["code"], box["results"] = int(params[0]), dict(params[1] or {})
            ev.set()
        sid = self.t.subscribe(path, "Response", on_response)
        try:
            self.t.call(iface, method, signature, build_args(token))
            if not ev.wait(self.timeout):
                raise PortalError(f"{iface}.{method}: no answer from the portal (is xdg-desktop-portal running?)")
        finally:
            try:
                self.t.unsubscribe(sid)
            except Exception:
                pass
        return check_response(box["code"], box["results"], f"{iface}.{method}")

    def start(self, want_input: bool = True, cursor_mode: int = CURSOR_EMBEDDED) -> PortalSession:
        """CreateSession -> (SelectDevices) -> SelectSources -> Start -> OpenPipeWireRemote."""
        t = self.t
        main_iface = "RemoteDesktop" if want_input else "ScreenCast"
        restore = self.tokens.get()
        res = self.request(main_iface, "CreateSession", "(a{sv})", lambda tok: ({
            "handle_token": t.s(tok), "session_handle_token": t.s(new_token("odsess"))},))
        handle = str(res.get("session_handle", ""))
        if not handle:
            raise PortalError("CreateSession returned no session handle")
        if want_input:
            opts = {"types": t.u(DEVICE_KEYBOARD | DEVICE_POINTER), "persist_mode": t.u(PERSIST_UNTIL_REVOKED)}
            if restore:
                opts["restore_token"] = t.s(restore)
            self.request("RemoteDesktop", "SelectDevices", "(oa{sv})",
                         lambda tok: (handle, {"handle_token": t.s(tok), **opts}))
        src = {"types": t.u(SOURCE_MONITOR), "multiple": t.b(False), "cursor_mode": t.u(cursor_mode)}
        if not want_input:              # with RemoteDesktop, persistence is set on SelectDevices instead
            src["persist_mode"] = t.u(PERSIST_UNTIL_REVOKED)
            if restore:
                src["restore_token"] = t.s(restore)
        self.request("ScreenCast", "SelectSources", "(oa{sv})", lambda tok: (handle, {"handle_token": t.s(tok), **src}))
        res = self.request(main_iface, "Start", "(osa{sv})", lambda tok: (handle, "", {"handle_token": t.s(tok)}))
        token = res.get("restore_token")
        if token:
            self.tokens.put(str(token))
        streams = parse_streams(res)
        if not streams:
            raise PortalError("the portal started but shared no screen")
        fd = t.call("ScreenCast", "OpenPipeWireRemote", "(oa{sv})", (handle, {}), want_fd=True)
        return PortalSession(handle, streams, int(res.get("devices", 0) or 0), int(fd if fd is not None else -1), want_input)

    # -- RemoteDesktop input
    def motion_absolute(self, s: PortalSession, x: float, y: float) -> None:
        st = s.streams[0]
        self.t.call("RemoteDesktop", "NotifyPointerMotionAbsolute", "(oa{sv}udd)",
                    (s.handle, {}, st["node_id"], float(x - st["x"]), float(y - st["y"])))

    def button(self, s: PortalSession, button: int, down: bool) -> None:
        if button in (4, 5, 6, 7):
            if down:
                axis = 0 if button in (4, 5) else 1
                self.t.call("RemoteDesktop", "NotifyPointerAxisDiscrete", "(oa{sv}ui)",
                            (s.handle, {}, axis, 1 if button in (5, 7) else -1))
            return
        self.t.call("RemoteDesktop", "NotifyPointerButton", "(oa{sv}iu)", (s.handle, {}, BTN.get(button, 0x110), 1 if down else 0))

    def keysym(self, s: PortalSession, ks: int, down: bool) -> None:
        self.t.call("RemoteDesktop", "NotifyKeyboardKeysym", "(oa{sv}iu)", (s.handle, {}, int(ks), 1 if down else 0))

    def close(self, s: PortalSession) -> None:
        try:
            from gi.repository import Gio, GLib

            Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
                BUS_NAME, s.handle, "org.freedesktop.portal.Session", "Close", None, None, Gio.DBusCallFlags.NONE, 2000, None)
            del GLib
        except Exception:
            pass


_shared: dict = {}
_shared_lock = threading.Lock()


def shared_session(want_input: bool | None = None) -> tuple[PortalClient, PortalSession]:
    """One portal session (one permission dialog) shared by capture and input. want_input=None: use the
    RemoteDesktop portal when the desktop has one (GNOME, KDE), else screen-cast only (wlroots + uinput)."""
    with _shared_lock:
        if "s" not in _shared:
            if want_input is None:
                from .wayland import portal_versions

                want_input = portal_versions().get("RemoteDesktop", 0) > 0
            c = PortalClient()
            _shared["c"], _shared["s"] = c, c.start(want_input=want_input)
        return _shared["c"], _shared["s"]


# --------------------------------------------------------------------------- capture (PipeWire via GStreamer)

def pipeline_description(fd: int, node_id: int) -> str:
    return (f"pipewiresrc fd={fd} path={node_id} always-copy=true do-timestamp=true keepalive-time=1000 ! "
            "videoconvert ! video/x-raw,format=BGRx ! appsink name=sink max-buffers=1 drop=true sync=false emit-signals=false")


class PortalCapture:
    """CaptureBackend over the ScreenCast portal. grab() returns BGRA like the X11 mss backend. PipeWire only
    delivers frames when the screen changes, so the last frame is kept and returned while nothing moves."""

    name = "pipewire"

    def __init__(self, client: PortalClient | None = None, session: PortalSession | None = None):
        from ...geometry import Region

        if client is None or session is None:
            client, session = shared_session()
        self.client, self.session = client, session
        st = session.streams[0]
        self.region = Region(st["x"], st["y"], st["w"], st["h"])
        self.monitors = [Region(s["x"], s["y"], s["w"], s["h"]) for s in session.streams]
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        self.Gst = Gst
        self.pipe = Gst.parse_launch(pipeline_description(session.pipewire_fd, st["node_id"]))
        self.sink = self.pipe.get_by_name("sink")
        self.pipe.set_state(Gst.State.PLAYING)
        self._last = np.zeros((max(1, st["h"]), max(1, st["w"]), 4), np.uint8)
        self._have = False

    def grab(self) -> np.ndarray:
        # wait for the very first frame; afterwards never block (no new sample = screen unchanged)
        sample = self.sink.emit("try-pull-sample", 0 if self._have else 2 * 1000 * 1000 * 1000)
        if sample is not None:
            arr = sample_to_array(sample, self.Gst)
            if arr is not None:
                self._last, self._have = arr, True
                if (arr.shape[1], arr.shape[0]) != (self.region.width, self.region.height):
                    from ...geometry import Region

                    self.region = Region(self.region.x, self.region.y, arr.shape[1], arr.shape[0])
        return self._last

    def close(self) -> None:
        try:
            self.pipe.set_state(self.Gst.State.NULL)
        except Exception:
            pass


def sample_to_array(sample, Gst) -> np.ndarray | None:
    buf = sample.get_buffer()
    caps = sample.get_caps().get_structure(0)
    w, h = caps.get_value("width"), caps.get_value("height")
    ok, info = buf.map(Gst.MapFlags.READ)
    if not ok:
        return None
    try:
        stride = len(info.data) // h if h else w * 4
        a = np.frombuffer(info.data, np.uint8).reshape(h, stride)[:, : w * 4].reshape(h, w, 4).copy()
    finally:
        buf.unmap(info)
    return a


# --------------------------------------------------------------------------- input

class PortalInput:
    """InputBackend over the RemoteDesktop portal. The pointer position can't be read on Wayland, so pointer()
    returns the last position we moved to."""

    name = "portal"

    def __init__(self, client: PortalClient | None = None, session: PortalSession | None = None):
        if client is None or session is None:
            client, session = shared_session()
        if not session.remote_desktop:
            raise PortalError("screen-cast-only portal session: no input")
        self.c, self.s = client, session
        st = session.streams[0]
        self._pos = (st["x"] + st["w"] // 2, st["y"] + st["h"] // 2)

    def pointer(self) -> tuple[int, int]:
        return self._pos

    def move(self, x: int, y: int) -> None:
        self._pos = (int(x), int(y))
        self.c.motion_absolute(self.s, x, y)

    def button(self, button: int, down: bool) -> None:
        self.c.button(self.s, button, down)

    def key(self, ks_name: str, down: bool) -> None:
        self.c.keysym(self.s, keysym_for_name(ks_name), down)

    def type_char(self, ch: str) -> None:
        ks = keysym_for_char(ch)
        self.c.keysym(self.s, ks, True)
        self.c.keysym(self.s, ks, False)


# US layout for the uinput fallback (uinput sends key codes, so text depends on the active layout)
_US = {**{c: (f"KEY_{c.upper()}", False) for c in "abcdefghijklmnopqrstuvwxyz"},
       **{c: (f"KEY_{c}", True) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
       **{str(d): (f"KEY_{d}", False) for d in range(10)},
       " ": ("KEY_SPACE", False), "\n": ("KEY_ENTER", False), "\t": ("KEY_TAB", False), "-": ("KEY_MINUS", False),
       "=": ("KEY_EQUAL", False), "[": ("KEY_LEFTBRACE", False), "]": ("KEY_RIGHTBRACE", False),
       ";": ("KEY_SEMICOLON", False), "'": ("KEY_APOSTROPHE", False), ",": ("KEY_COMMA", False),
       ".": ("KEY_DOT", False), "/": ("KEY_SLASH", False), "\\": ("KEY_BACKSLASH", False), "`": ("KEY_GRAVE", False),
       "!": ("KEY_1", True), "@": ("KEY_2", True), "#": ("KEY_3", True), "$": ("KEY_4", True), "%": ("KEY_5", True),
       "^": ("KEY_6", True), "&": ("KEY_7", True), "*": ("KEY_8", True), "(": ("KEY_9", True), ")": ("KEY_0", True),
       "_": ("KEY_MINUS", True), "+": ("KEY_EQUAL", True), "{": ("KEY_LEFTBRACE", True), "}": ("KEY_RIGHTBRACE", True),
       ":": ("KEY_SEMICOLON", True), '"': ("KEY_APOSTROPHE", True), "<": ("KEY_COMMA", True), ">": ("KEY_DOT", True),
       "?": ("KEY_SLASH", True), "|": ("KEY_BACKSLASH", True), "~": ("KEY_GRAVE", True)}
_NAMED = {"Return": "KEY_ENTER", "Escape": "KEY_ESC", "BackSpace": "KEY_BACKSPACE", "Tab": "KEY_TAB",
          "Delete": "KEY_DELETE", "Home": "KEY_HOME", "End": "KEY_END", "Prior": "KEY_PAGEUP", "Next": "KEY_PAGEDOWN",
          "Left": "KEY_LEFT", "Right": "KEY_RIGHT", "Up": "KEY_UP", "Down": "KEY_DOWN", "space": "KEY_SPACE",
          "Control_L": "KEY_LEFTCTRL", "Alt_L": "KEY_LEFTALT", "Shift_L": "KEY_LEFTSHIFT", "Super_L": "KEY_LEFTMETA",
          **{f"F{i}": f"KEY_F{i}" for i in range(1, 13)}}


class UInputBackend:
    """Fallback input via /dev/uinput (python-evdev): an absolute pointer + a keyboard. Text uses a US layout map;
    other characters are skipped with a warning (use the portal for full Unicode)."""

    name = "uinput"

    def __init__(self, width: int, height: int, origin=(0, 0)):
        from evdev import AbsInfo, UInput, ecodes as e

        self.e = e
        keys = [getattr(e, k) for k in {*(v[0] for v in _US.values()), *_NAMED.values()} if hasattr(e, k)]
        caps = {e.EV_KEY: keys + [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
                e.EV_ABS: [(e.ABS_X, AbsInfo(0, 0, width - 1, 0, 0, 0)), (e.ABS_Y, AbsInfo(0, 0, height - 1, 0, 0, 0))],
                e.EV_REL: [e.REL_WHEEL, e.REL_HWHEEL]}
        self.ui = UInput(caps, name="OpenDive virtual input")
        self.origin = origin
        self._pos = (origin[0] + width // 2, origin[1] + height // 2)
        time.sleep(0.3)               # let libinput pick the new device up

    def _syn(self):
        self.ui.syn()

    def pointer(self):
        return self._pos

    def move(self, x, y):
        e = self.e
        self._pos = (int(x), int(y))
        self.ui.write(e.EV_ABS, e.ABS_X, int(x - self.origin[0]))
        self.ui.write(e.EV_ABS, e.ABS_Y, int(y - self.origin[1]))
        self._syn()

    def button(self, button, down):
        e = self.e
        if button in (4, 5, 6, 7):
            if down:
                self.ui.write(e.EV_REL, e.REL_WHEEL if button in (4, 5) else e.REL_HWHEEL, -1 if button in (5, 6) else 1)
                self._syn()
            return
        code = {1: e.BTN_LEFT, 2: e.BTN_MIDDLE, 3: e.BTN_RIGHT}.get(button, e.BTN_LEFT)
        self.ui.write(e.EV_KEY, code, 1 if down else 0)
        self._syn()

    def key(self, ks_name, down):
        aliases = {"ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L",
                   "enter": "Return", "esc": "Escape"}
        n = aliases.get(ks_name.lower(), ks_name)
        code = _NAMED.get(n) or (_US.get(n, (None,))[0] if len(n) == 1 else None)
        if not code or not hasattr(self.e, code):
            raise ValueError(f"key {ks_name!r} not available on the uinput fallback")
        self.ui.write(self.e.EV_KEY, getattr(self.e, code), 1 if down else 0)
        self._syn()

    def type_char(self, ch):
        m = _US.get(ch)
        if m is None:
            log.warning("uinput fallback cannot type %r (US layout only)", ch)
            return
        code, shift = m
        e = self.e
        if shift:
            self.ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
        self.ui.write(e.EV_KEY, getattr(e, code), 1)
        self.ui.write(e.EV_KEY, getattr(e, code), 0)
        if shift:
            self.ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
        self._syn()


def make_wayland_input(pref: str = "auto", region=None):
    from .wayland import plan_backends, probe_caps

    p = plan_backends(probe_caps(), input_pref=pref)
    if p.input == "portal":
        return PortalInput()
    if p.input == "uinput":
        if region is None and p.capture == "portal":
            try:
                st = shared_session()[1].streams[0]
                from ...geometry import Region

                region = Region(st["x"], st["y"], st["w"], st["h"])
            except Exception:
                region = None
        w, h = (region.width, region.height) if region is not None else (1920, 1080)
        return UInputBackend(w, h, (region.x, region.y) if region is not None else (0, 0))
    raise PortalError("no Wayland input path: run `opendive doctor` for the missing pieces")


# --------------------------------------------------------------------------- global shortcuts

class PortalHotkeys:
    """Hotkeys contract over the GlobalShortcuts portal. The desktop shows its own dialog to confirm the keys."""

    def __init__(self, bindings: dict[str, Callable[[], None]], client: PortalClient | None = None,
                 on_double_esc=None, injected_recently=None):
        self.bindings = bindings
        self.client = client
        self._ids: dict[str, Callable[[], None]] = {}
        self._sid = None
        self.session = ""

    @staticmethod
    def shortcut_list(bindings: dict[str, Callable]) -> list[tuple[str, dict]]:
        out = []
        for i, accel in enumerate(bindings):
            out.append((f"opendive-{i}", {"description": f"OpenDive {accel}", "preferred_trigger": accel_to_portal(accel)}))
        return out

    def start(self) -> None:
        c = self.client or PortalClient()
        self.client = c
        t = c.t
        res = c.request("GlobalShortcuts", "CreateSession", "(a{sv})", lambda tok: ({
            "handle_token": t.s(tok), "session_handle_token": t.s(new_token("odgs"))},))
        self.session = str(res.get("session_handle", ""))
        sc = self.shortcut_list(self.bindings)
        self._ids = {sid: cb for (sid, _), cb in zip(sc, self.bindings.values())}
        wire = [(sid, {k: t.s(v) for k, v in props.items()}) for sid, props in sc]
        c.request("GlobalShortcuts", "BindShortcuts", "(oa(sa{sv})sa{sv})",
                  lambda tok: (self.session, wire, "", {"handle_token": t.s(tok)}))
        self._sid = t.subscribe(OBJ_PATH, "Activated", self.on_activated, iface=IFACE + "GlobalShortcuts")

    def on_activated(self, params) -> None:
        # (o session_handle, s shortcut_id, t timestamp, a{sv} options)
        if len(params) >= 2 and (not self.session or params[0] == self.session):
            cb = self._ids.get(params[1])
            if cb is not None:
                try:
                    cb()
                except Exception:
                    log.exception("hotkey callback failed")

    def stop(self) -> None:
        if self._sid is not None and self.client is not None:
            try:
                self.client.t.unsubscribe(self._sid)
            except Exception:
                pass


def accel_to_portal(accel: str) -> str:
    """'<Super><Shift>space' -> 'LOGO+SHIFT+space' (XDG shortcuts spec trigger syntax)."""
    from ...hotkeys import parse_accel

    mods, key = parse_accel(accel)
    names = {"Super": "LOGO", "Meta": "LOGO", "Mod4": "LOGO", "Shift": "SHIFT", "Control": "CTRL", "Ctrl": "CTRL",
             "Alt": "ALT"}
    return "+".join([names.get(m, m.upper()) for m in mods] + [key])
