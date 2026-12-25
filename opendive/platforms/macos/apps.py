"""Mac versions of the instant fast path: apps, windows, volume and shortcuts."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from ...fastpath import SITES, FastExecutor, NeedsModel, play_task

_DIRS = ("/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
         "~/Applications", "/System/Library/CoreServices/Applications")
_ALIAS = {
    "settings": "system settings", "system preferences": "system settings", "preferences": "system settings",
    "files": "finder", "file manager": "finder", "chrome": "google chrome", "vs code": "visual studio code",
    "vscode": "visual studio code", "code": "visual studio code", "word": "microsoft word", "excel": "microsoft excel",
    "powerpoint": "microsoft powerpoint", "teams": "microsoft teams", "text editor": "textedit",
    "task manager": "activity monitor", "system monitor": "activity monitor", "the terminal": "terminal",
    "imessage": "messages", "zoom": "zoom.us", "outlook": "microsoft outlook", "onenote": "microsoft onenote",
    "edge": "microsoft edge", "brave": "brave browser", "apple music": "music", "apple maps": "maps", "apple tv": "tv",
    "keynote": "keynote creator studio", "pages": "pages creator studio", "numbers": "numbers creator studio",
}
_FINDER = "/System/Library/CoreServices/Finder.app"

# spoken command -> keys (Mac conventions; everything else in fastpath.SHORTCUTS maps ctrl -> cmd)
SHORTCUTS = {
    "go back": ["cmd", "["], "back": ["cmd", "["], "go forward": ["cmd", "]"], "forward": ["cmd", "]"],
    "next tab": ["ctrl", "Tab"], "previous tab": ["ctrl", "shift", "Tab"],
    "close this": ["cmd", "w"], "close it": ["cmd", "w"], "close the window": ["cmd", "w"], "close window": ["cmd", "w"],
    "close this window": ["cmd", "w"], "close this app": ["cmd", "q"], "quit this app": ["cmd", "q"],
    "show desktop": ["F11"],
    **{k: ["cmd", "r"] for k in ("reload", "refresh", "reload the page", "refresh the page", "reload page", "refresh page")},
    **{k: ["ctrl", "cmd", "f"] for k in ("fullscreen", "full screen", "go full screen", "exit full screen")},
}

_cache: tuple[float, dict[str, str]] = (0.0, {})


def installed() -> dict[str, str]:
    """lower-case app name -> bundle path (rescanned every minute)."""
    global _cache
    if _cache[1] and time.monotonic() - _cache[0] < 60:
        return _cache[1]
    apps = {"finder": _FINDER}
    for d in _DIRS:
        p = Path(d).expanduser()
        try:
            for a in p.iterdir():
                if a.suffix == ".app":
                    apps.setdefault(a.stem.lower(), str(a))
                elif a.is_dir() and not d.startswith("/System"):
                    for b in a.glob("*.app"):            # e.g. /Applications/Setapp/...
                        apps.setdefault(b.stem.lower(), str(b))
        except OSError:
            continue
    _cache = (time.monotonic(), apps)
    return apps


def find_app(name: str) -> str | None:
    """Bundle path for a spoken app name. Exact names and known aliases only: no guessing."""
    n = " ".join(name.lower().split()).removeprefix("the ").removesuffix(" app").removesuffix(".app").strip()
    if n in ("browser", "web browser"):
        return default_browser()
    apps = installed()
    if n in apps or _ALIAS.get(n) in apps:
        return apps.get(n) or apps[_ALIAS[n]]
    joined = {p for k, p in apps.items() if k.replace(" ", "") == n.replace(" ", "")}    # "roblox studio", "voice memos"
    return joined.pop() if len(joined) == 1 else None


def apps_with_sites() -> list[str]:
    """Installed apps that also have a well-known website, where a model tends to pick the website."""
    return sorted({os.path.basename(p).removesuffix(".app") for p in map(find_app, SITES) if p})


def default_browser() -> str | None:
    from AppKit import NSURL, NSWorkspace

    u = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_("https://example.com"))
    return str(u.path()) if u is not None else None


def app_command(name: str) -> list[str] | None:
    p = find_app(name)
    return ["open", "-a", p] if p else None


def url_command(url: str, browser: str = "") -> list[str]:
    return ["open", "-a", browser, url] if browser else ["open", url]


def frontmost_pid() -> int | None:
    from AppKit import NSWorkspace

    a = NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(a.processIdentifier()) if a is not None else None


def wait_front(path: str | None, timeout: float = 4.0) -> bool:
    """Wait until an app is in front. Without this the next keys would go to whatever was in front before."""
    from AppKit import NSRunningApplication

    if not path:
        return False
    want, end = os.path.basename(path.rstrip("/")), time.monotonic() + timeout
    while time.monotonic() < end:
        pid = frontmost_pid()
        a = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid else None
        if a is not None and a.bundleURL() is not None and os.path.basename(str(a.bundleURL().path())) == want:
            time.sleep(0.15)                             # its window needs a moment to take the keyboard
            return True
        time.sleep(0.05)
    return False


def wait_opened(target: str, browser: str = "", timeout: float = 3.0) -> bool:
    """Wait until what open_target() started is in front: an app, or the browser for an address."""
    if target.startswith("http"):
        return wait_front(find_app(browser) if browser else default_browser(), timeout)
    cmd = app_command(target)
    return wait_front(cmd[-1], timeout) if cmd else False


def frontmost_name() -> str:
    from AppKit import NSWorkspace

    a = NSWorkspace.sharedWorkspace().frontmostApplication()
    return str(a.localizedName() or "") if a is not None else ""


def shortcut(phrase: str, linux_keys: list[str]) -> list[str]:
    return SHORTCUTS.get(phrase) or ["cmd" if k == "ctrl" else k for k in linux_keys]


class MacFastExecutor(FastExecutor):
    def __init__(self, inp, browser: str = "", snapper=None, **kw):
        super().__init__(inp, browser, active_window_rect=lambda: snapper.window_rect() if snapper is not None and
                         snapper.available else None, **kw)
        self.snapper = snapper
        self.timers = None                                # app.py gives it one that can send notifications

    def front_app(self) -> str:
        return frontmost_name().lower()

    def _host_op(self, op: str, arg) -> bool:
        if op == "url":
            self._popen(url_command(arg, self.browser))
            wait_front(find_app(self.browser) if self.browser else default_browser())
        elif op == "app":
            self._popen(list(arg))
            wait_front(arg[-1])
        elif op == "applink":                            # a place inside an app, e.g. Spotify's search results
            self._popen(["open", "-a", *arg])
            wait_front(arg[0])
        elif op == "spotify_play":                       # press play on the best result, no model needed
            from .spotify import play

            q, link = arg
            stop = getattr(self.inp, "cancel_event", None)
            try:
                self._said = play(q, self.snapper, stopped=stop.is_set if stop is not None else lambda: False,
                                  again=lambda: self._popen(["open", "-a", *link]) if link else None)
            except NeedsModel as e:
                e.task = play_task(q) if q else "Start playback in Spotify with its big play button. Finish once it is playing."
                raise
        elif op == "volume":
            self._osa(volume_script(arg))
        elif op == "activate":
            cmd = app_command(arg)
            if cmd is None:
                raise RuntimeError(f"no app called {arg}")
            self._popen(cmd)
            wait_front(cmd[-1])
        elif op in ("media", "quit", "dark", "brightness", "say"):
            from . import quick

            do = {"media": quick.media, "quit": quick.quit_app, "dark": quick.dark_mode, "brightness": quick.brightness, "say": quick.say}
            self._said = do[op](arg) or ""
        elif op == "type":
            if self.snapper is None or not self.snapper.typing():
                raise NeedsModel("no text field has the keyboard")
            self.inp.type_text(arg)
        elif op in ("timer", "timer_off", "timer_left"):
            from .later import Timers

            self.timers = self.timers or Timers()
            self._said = self.timers.start(*arg) if op == "timer" else self.timers.cancel() if op == "timer_off" else self.timers.left()
        elif op == "reminder":
            from .later import add_reminder

            self._said = add_reminder(*arg)
        elif op == "email":
            from . import people

            d = people.find(arg, mail=True)
            if isinstance(d, str):
                self._said = d
            else:
                self._popen(["open", people.mail_link(d)])
                self._said = f"the email to {d.to} is ready. check it, then hit send"
        elif op == "xdotool":
            self._minimize()
        elif op == "wmctrl":
            self._maximize()
        else:
            return False
        return True

    def draft(self, fa):
        """Who a message goes to and its words, or something to tell the user instead."""
        from .people import find

        return find(fa.steps[0][1])

    def send(self, draft) -> str:
        from .people import send

        return send(draft)

    def _osa(self, script: str) -> None:
        r = self._run(["osascript", "-e", script])
        if getattr(r, "returncode", 0):
            raise RuntimeError((r.stderr or "osascript failed").strip()[:120])

    def _window(self):
        f = self.snapper.frontmost() if self.snapper is not None and self.snapper.available else None
        win = self.snapper._get(f[0], "AXFocusedWindow") if f else None
        if win is None:
            raise RuntimeError("no window to control (is Accessibility allowed?)")
        return win

    def _minimize(self) -> None:
        self.snapper.A.AXUIElementSetAttributeValue(self._window(), "AXMinimized", True)

    def _maximize(self) -> None:
        import Quartz
        from AppKit import NSScreen

        A, win = self.snapper.A, self._window()
        s = NSScreen.screens()[0]
        v, f = s.visibleFrame(), s.frame()
        pos = Quartz.CGPoint(v.origin.x, f.size.height - v.origin.y - v.size.height)
        for attr, kind, val in (("AXPosition", A.kAXValueCGPointType, pos),
                                ("AXSize", A.kAXValueCGSizeType, Quartz.CGSize(v.size.width, v.size.height))):
            A.AXUIElementSetAttributeValue(win, attr, A.AXValueCreate(kind, val))


def volume_script(arg: str) -> str:
    """'+10%' | '-10%' | '40%' | 'mute' | 'unmute' -> AppleScript (numbers only, nothing from speech)."""
    if arg in ("mute", "unmute"):
        return f"set volume output muted {'true' if arg == 'mute' else 'false'}"
    n = int(arg.strip("+-%"))
    if arg[0] in "+-":
        return f"set volume output volume ((output volume of (get volume settings)) {arg[0]} {n}) without output muted"
    return f"set volume output volume {min(100, n)}"
