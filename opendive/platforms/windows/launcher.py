"""Instant commands on Windows: open apps and sites, switch / maximize windows, volume. No model round trip.

"open spotify" starts the installed app when there is one (Start menu, App Paths, built-in Windows apps) and the
website otherwise. Only apps found on this PC and http(s) links are ever started; nothing spoken or written on the
screen is passed to a shell.
"""
from __future__ import annotations

import ctypes
import dataclasses
import difflib
import logging
import os
import re
import threading
import time
import urllib.parse
from pathlib import Path

from ...fastpath import FastAction, FastExecutor, NeedsModel, _site, normalize, parse_fast, search_in
from . import privacy, quick
from . import win32 as w

log = logging.getLogger("opendive.windows.launcher")

# spoken name -> what Windows can always start (Store apps and system pages through their URI)
BUILTIN = {
    "settings": "ms-settings:", "wifi settings": "ms-settings:network-wifi", "bluetooth settings": "ms-settings:bluetooth",
    "sound settings": "ms-settings:sound", "display settings": "ms-settings:display", "windows update": "ms-settings:windowsupdate",
    "store": "ms-windows-store:", "microsoft store": "ms-windows-store:", "calculator": "calc.exe", "notepad": "notepad.exe",
    "text editor": "notepad.exe", "paint": "mspaint.exe", "file explorer": "explorer.exe", "explorer": "explorer.exe",
    "files": "explorer.exe", "file manager": "explorer.exe", "my files": "explorer.exe", "task manager": "taskmgr.exe",
    "control panel": "control.exe", "command prompt": "cmd.exe", "cmd": "cmd.exe", "powershell": "powershell.exe",
    "terminal": "wt.exe", "windows terminal": "wt.exe", "snipping tool": "ms-screenclip:", "camera": "microsoft.windows.camera:",
    "clock": "ms-clock:", "photos": "ms-photos:", "registry editor": "regedit.exe",
    "device manager": "devmgmt.msc", "magnifier": "magnify.exe", "on screen keyboard": "osk.exe",
}
FALLBACK = {"wt.exe": "powershell.exe"}
# spoken name -> names to look for in the Start menu / App Paths
ALIASES = {
    "chrome": ["google chrome"], "edge": ["microsoft edge"], "word": ["microsoft word"], "excel": ["microsoft excel"],
    "powerpoint": ["microsoft powerpoint"], "outlook": ["outlook (classic)", "microsoft outlook"], "teams": ["microsoft teams"],
    "code": ["visual studio code"], "vs code": ["visual studio code"], "vscode": ["visual studio code"],
    "onenote": ["microsoft onenote"], "vlc": ["vlc media player"], "obs": ["obs studio"], "mail": ["mail", "outlook"],
    "browser": ["microsoft edge", "google chrome", "firefox"], "web browser": ["microsoft edge", "google chrome", "firefox"],
}
_SKIP = re.compile(r"\b(uninstall|readme|help|manual|documentation|website|release notes|repair|safe mode|license)\b", re.I)


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+.()&-]+", " ", name.lower()).split())


def open_target(target: str) -> None:
    """Open a link in the default browser. Anything that is not http(s)/mailto is refused: the address can come from
    a model that has just read a web page, and Windows would happily run a file or a custom protocol."""
    t = (target or "").strip()
    if not re.match(r"(?:https?://|mailto:)", t, re.I):
        t = "https://" + t
    try:
        u = urllib.parse.urlsplit(t)
        ok = u.scheme == "mailto" or re.fullmatch(r"[\w-]+(?:\.[\w-]+)+|localhost", u.hostname or "") and (u.port or 1)
    except ValueError:                               # e.g. "ms-settings:" has no valid port
        ok = False
    if not ok or '"' in t or any(c.isspace() for c in t):
        raise ValueError(f"refusing to open {target!r}: not a web address")
    _start(t)


APPS_FOLDER = "shell:AppsFolder\\"


def _start(what: str, args: str | None = None) -> None:
    if what.startswith(APPS_FOLDER):                 # Store app: only Explorer can start those by their id
        what, args = "explorer.exe", what
    w.com_init()
    code = w.shell32.ShellExecuteW(None, "open", what, args, None, w.SW_SHOWNORMAL) or 0
    if code <= 32:
        if what in FALLBACK:
            return _start(FALLBACK[what])
        raise RuntimeError(f"Windows could not open {what} (error {code})")


class AppIndex:
    """Installed apps by name: App Paths registry key, everything in the Start menu (Store apps included), shortcuts.

    Tests pass their own folders / app_paths; then nothing is read from the system."""

    def __init__(self, folders: list[Path] | None = None, app_paths: dict[str, str] | None = None):
        self._system = folders is None and app_paths is None
        self._folders = self.start_menu() if self._system else (folders or [])
        self._app_paths = app_paths or {}
        self._apps: dict[str, str] = {}
        self._loaded_at = -1e9
        self._lock = threading.Lock()
        if not self._system:
            self.load()

    @staticmethod
    def start_menu() -> list[Path]:
        out = []
        for var in ("PROGRAMDATA", "APPDATA"):
            base = os.environ.get(var)
            if base:
                out.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        return out

    @staticmethod
    def registry() -> dict[str, str]:
        out: dict[str, str] = {}
        try:
            import winreg
        except ImportError:
            return out
        key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, key) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        name = winreg.EnumKey(k, i)
                        try:
                            path = winreg.QueryValue(k, name).strip('" ')
                        except OSError:
                            continue
                        if path and name.lower().endswith(".exe"):
                            out[_norm(name[:-4])] = path
            except OSError:
                continue
        return out

    @staticmethod
    def apps_folder() -> dict[str, str]:
        """Name -> 'shell:AppsFolder\\<app id>' for all Start menu entries."""
        out: dict[str, str] = {}
        try:
            import comtypes.client

            w.com_init()
            items = comtypes.client.CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder").Items()
            for i in range(items.Count):
                it = items.Item(i)
                if "_crx_" not in it.Path and not _SKIP.search(it.Name) and "://" not in it.Path:
                    out[_norm(it.Name)] = APPS_FOLDER + it.Path
        except Exception as e:
            log.debug("AppsFolder not readable: %s", e)
        return out

    def load(self) -> None:
        """(Re)build the index. Takes up to a second on a full PC: never call it on the asyncio or UI thread."""
        found = {**self.registry(), **self.apps_folder()} if self._system else dict(self._app_paths)
        for folder in self._folders:
            for p in folder.rglob("*.lnk") if folder.is_dir() else ():
                # Chrome's web-app shortcuts would shadow real sites and apps of the same name
                if not _SKIP.search(p.stem) and "Chrome Apps" not in p.parts:
                    found[_norm(p.stem)] = str(p)
        self._apps = found

    def refresh(self, max_age: float = 60.0) -> None:
        """Rebuild in the background if the index is older than max_age (new apps show up without a restart)."""
        with self._lock:
            if not self._system or time.monotonic() - self._loaded_at < max_age:
                return
            self._loaded_at = time.monotonic()
        threading.Thread(target=self.load, name="opendive-apps", daemon=True).start()

    def find(self, name: str, prefix: bool = True) -> str | None:
        """What to start for a spoken app name: exact name, known alias, then (`prefix`) a unique 'starts with' match.
        Instant: called on every partial transcript."""
        n = _norm(name).removeprefix("the ").removesuffix(" app").strip()
        apps = self._apps
        for cand in [n, *ALIASES.get(n, [])]:
            if cand in apps:
                return apps[cand]
        if n in BUILTIN:
            return BUILTIN[n]
        hits = [k for k in apps if k.startswith(n + " ")] if prefix and len(n) >= 4 else []
        if len(hits) == 1:
            return apps[hits[0]]
        if prefix and len(n) >= 5:                         # transcribed in pieces ("whats app") or nearly right ("excell")
            tight = n.replace(" ", "")
            for k in apps:
                if k.replace(" ", "") in (tight, tight + "app"):
                    return apps[k]
            near = sorted(((difflib.SequenceMatcher(None, n, k).ratio(), k) for k in apps if abs(len(k) - len(n)) < 3), reverse=True)[:2]
            if near and near[0][0] >= 0.88 and (len(near) == 1 or near[0][0] - near[1][0] > 0.05):
                return apps[near[0][1]]
        self.refresh()
        return None


INDEX = AppIndex()
_REDO = ["ctrl", "y"]
_WINDOW_OPS = {"maximized_vert": w.SW_MAXIMIZE, "windowminimize": w.SW_MINIMIZE}


_LOCK = re.compile(r"lock (?:my |the |this )?(?:pc|computer|screen|laptop)")


_IN_APP = re.compile(r"(?:search|look up|find)(?: on)? (?P<a>[a-z .]+?) for (?P<q>.+)|"
                     r"(?P<play>play|(?:search|look up|find)(?: for)?) (?P<q2>.+?) (?:on|in) (?:the )?(?P<a2>[a-z0-9 .]+?)(?: app)?")


def app_command(name: str) -> list[str] | None:
    """fastpath._app_cmd: how to start an installed app."""
    cmd = INDEX.find(name.strip().removeprefix("the ").removesuffix(" app").strip())
    return [cmd] if cmd else None


def parse_fast_windows(text: str, models: list | None = None, index: AppIndex | None = None) -> FastAction | None:
    """parse_fast with Windows meanings: installed apps first, Windows shortcuts, no X11 tools."""
    from ...commands import classify_intent, parse_command

    idx = index or INDEX
    if text and parse_command(text, models or []) is None:
        guide = classify_intent(text) == "guide"         # "show me how to ...", but "show me my downloads" just opens them
        fa = quick.places(normalize(text)) if guide else quick.parse_quick(text, idx)
        if fa is not None:
            return fa
    if _LOCK.fullmatch(normalize(text)):
        return FastAction("Locking your PC", "window", [("lock", None)])
    m = _IN_APP.fullmatch(normalize(text))
    if m:
        app, q = (m["a"] or m["a2"]).strip(), m["q"] or m["q2"]
        if idx.find(app):
            if app == "spotify":                  # inside the app, not on its website
                return dataclasses.replace(search_in(app, q, m["play"] == "play", app_cmd=lambda n: [idx.find(n)]), app=app)
            if not _site(app):                        # "search for milk in notes": not a web search
                return None
    m = re.fullmatch(r"(?:switch|go back|change) to (?:the )?(?P<w>[a-z0-9 .+&-]{2,30}?)(?: app| window)?", normalize(text))
    if m and idx.find(m["w"], prefix=False):
        return FastAction(f"Switching to {m['w'].title()}", "window", [("activate", m["w"])],
                          site=m["w"] if _site(m["w"]) else "", app=m["w"])
    fa = parse_fast(text, models, which=lambda _c: None)
    name = _spoken_app(text)
    if name and (fa is None or fa.site):
        cmd = idx.find(name, prefix=fa is None)      # "open github" is the site, not GitHub Desktop
        if cmd:
            return FastAction(f"Opening {name.title()}", "open", [("app", [cmd])], True,
                              site=name if _site(name) else "", app={"edge": "microsoft edge", "brave": "brave browser"}.get(name, name))
    if fa is None:
        return None
    steps = []
    for op, arg in fa.steps:
        if op in ("wmctrl", "xdotool"):
            show = next((v for k, v in _WINDOW_OPS.items() if any(k in a for a in arg)), None)
            if show is None:
                return None
            steps.append(("showwindow", show))
        elif op == "keys" and arg == ["ctrl", "shift", "z"]:
            steps.append((op, _REDO))
        elif op == "keys" and arg == ["ctrl", "alt", "d"]:
            steps.append((op, ["super", "d"]))
        else:
            steps.append((op, arg))
    return dataclasses.replace(fa, steps=steps)


def _spoken_app(text: str) -> str | None:
    from ...commands import classify_intent

    if classify_intent(text or "") == "guide":
        return None
    m = re.fullmatch(r"(?:open|open up|launch|start|bring up|pull up)(?: the)? (?P<x>[a-z0-9 .+&-]{2,40}?)(?: app| application| program)?",
                     normalize(text))
    return m.group("x").strip() if m else None


class WindowsFastExecutor(FastExecutor):
    def __init__(self, inp, browser: str = "", index: AppIndex | None = None):
        super().__init__(inp, browser, popen=self._launch, active_window_rect=self._foreground_rect)
        self.index = index or INDEX
        self.index.refresh()
        self.planner = None                      # app.py: where timers and reminders are kept
        self.text_field = quick.TextField()

    def parse(self, text: str, models: list | None = None) -> FastAction | None:
        return parse_fast_windows(text, models, self.index)

    def _launch(self, cmd: list[str]) -> None:
        if cmd and cmd[0] == "xdg-open":
            return open_target(cmd[1])
        if self.browser and cmd[-1].startswith(("http://", "https://")):
            return _start(self.index.find(self.browser) or self.browser, f'"{cmd[-1]}"')
        _start(cmd[0])

    @staticmethod
    def _foreground_rect():
        return w.window_rect(w.user32.GetForegroundWindow())

    def front_app(self) -> str:
        return w.process_exe(w.window_pid(w.user32.GetForegroundWindow()))

    def _host_op(self, op: str, arg) -> bool:
        if op == "applink":                       # an address the installed app opens, made here (fastpath.APP_SEARCH)
            _start(arg[1])
            return True
        if op == "lock":
            if not w.user32.LockWorkStation():
                raise RuntimeError("Windows did not lock")
            return True
        if op == "showwindow":
            w.user32.ShowWindow(self._front(), arg)
        elif op == "quit":
            self._said = quick.close(arg, self.index)
        elif op == "size":
            self._said = quick.resize(*arg, self.index)
        elif op == "snap":
            quick.snap(*arg, self.index, _start, self._front)
        elif op == "folder":
            _start("explorer.exe", arg)
        elif op == "page":
            _start("ms-settings:" + arg)
        elif op == "media":
            self._said = quick.media(arg, self.inp.keypress, sound_is_playing)
        elif op == "say":
            self._said = quick.say(arg)
        elif op == "dark":
            quick.dark_mode(arg)
        elif op == "brightness":
            self._said = quick.brightness(*arg, w.user32.GetForegroundWindow())
        elif op == "sleep":
            quick.sleep()
        elif op in ("timer", "timer_off", "timer_left", "reminder"):
            self._said = quick.later(op, arg, self.planner)
        elif op == "type":
            if privacy.is_private(w.user32.GetForegroundWindow()) or not self.text_field():
                raise NeedsModel("no text field has the keyboard")
            self.inp.type_text(arg)
        else:
            return False
        return True

    @staticmethod
    def _front() -> int:
        hwnd = w.user32.GetForegroundWindow()
        if not hwnd or w.window_class(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd") or w.window_pid(hwnd) == os.getpid():
            raise RuntimeError("no window is active")
        return hwnd

    def _activate(self, name: str) -> bool:
        n = _norm(name)
        wanted = {n, *ALIASES.get(n, [])}
        for hwnd in quick.windows_of(name, self.index)[:1]:
            return w.bring_to_front(hwnd)
        for hwnd in w.top_windows():
            exe, title = w.process_exe(w.window_pid(hwnd)), _norm(w.window_text(hwnd))
            if exe in wanted or any(t in title for t in wanted):
                return w.bring_to_front(hwnd)
        cmd = self.index.find(name)
        if not cmd:
            return False
        _start(cmd)
        return True

    def _volume(self, arg: str) -> None:
        set_volume(arg)


# --------------------------------------------------------------------------- volume (Core Audio)

def new_volume(current: float, arg: str) -> float:
    """'+10%', '-10%' or '40%' applied to a 0..1 level."""
    v = float(arg.strip("+-%")) / 100.0
    level = current + v if arg[0] == "+" else current - v if arg[0] == "-" else v
    return min(1.0, max(0.0, level))


def _endpoint(which: str):
    """The default speaker's "volume" or "meter" interface."""
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    P, f, d, b = ctypes.POINTER, ctypes.c_float, w.wt.DWORD, w.wt.BOOL

    def skip(name):                              # vtable slots we never call
        return COMMETHOD([], HRESULT, name)

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            skip("RegisterControlChangeNotify"), skip("UnregisterControlChangeNotify"), skip("GetChannelCount"),
            skip("SetMasterVolumeLevel"),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], f, "level"), (["in"], P(GUID), "ctx")),
            skip("GetMasterVolumeLevel"),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out", "retval"], P(f), "level")),
            skip("SetChannelVolumeLevel"), skip("SetChannelVolumeLevelScalar"), skip("GetChannelVolumeLevel"),
            skip("GetChannelVolumeLevelScalar"),
            COMMETHOD([], HRESULT, "SetMute", (["in"], b, "mute"), (["in"], P(GUID), "ctx")),
        ]

    class IAudioMeterInformation(IUnknown):
        _iid_ = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
        _methods_ = [COMMETHOD([], HRESULT, "GetPeakValue", (["out", "retval"], P(f), "peak"))]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], HRESULT, "Activate", (["in"], P(GUID), "iid"), (["in"], d, "clsctx"),
                               (["in"], ctypes.c_void_p, "params"), (["out", "retval"], P(P(IUnknown)), "obj"))]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [skip("EnumAudioEndpoints"),
                     COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], d, "flow"), (["in"], d, "role"),
                               (["out", "retval"], P(P(IMMDevice)), "device"))]

    w.com_init()
    enum = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), IMMDeviceEnumerator,
                                     comtypes.CLSCTX_INPROC_SERVER)
    dev = enum.GetDefaultAudioEndpoint(0, 1)      # render, multimedia
    face = IAudioEndpointVolume if which == "volume" else IAudioMeterInformation
    return dev.Activate(ctypes.byref(face._iid_), comtypes.CLSCTX_ALL, None).QueryInterface(face)


def sound_is_playing() -> bool | None:
    """Does anything come out of the speakers? None = cannot be found out."""
    try:
        meter = _endpoint("meter")
        for _ in range(8):                       # a quiet moment in a song is not the end of it
            if meter.GetPeakValue() > 0.0001:
                return True
            time.sleep(0.05)
        return False
    except Exception as e:                       # no sound card, or a driver that does not say
        log.debug("no sound meter: %s", e)
        return None


def set_volume(arg: str) -> None:
    """'mute' | 'unmute' | '+10%' | '-10%' | '40%' on the default output device."""
    vol = _endpoint("volume")
    if arg in ("mute", "unmute"):
        vol.SetMute(arg == "mute", None)
        return
    level = new_volume(vol.GetMasterVolumeLevelScalar(), arg)
    vol.SetMasterVolumeLevelScalar(level, None)
    if arg[0] != "-" and level > 0:
        vol.SetMute(False, None)
