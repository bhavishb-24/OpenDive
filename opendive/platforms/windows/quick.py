"""Everyday Windows commands that need no model: timers, music, closing and placing windows, folders, settings pages,
brightness, dark mode, the time, the battery.

parse_quick() only reads words and runs anywhere. The rest needs Windows and is called by WindowsFastExecutor."""
from __future__ import annotations

import ctypes
import datetime as dt
import logging
import os
import re
import time

from ...fastpath import _LEAD, FastAction, NeedsModel, normalize, tidy
from ..macos.later import day_words, parse_later, spoken          # plain Python: the same sentences on both
from ..macos.quick import _NOT_LITERAL, _PLACE, clock
from . import win32 as w

log = logging.getLogger("opendive.windows.quick")

FOLDERS = {"downloads": "Downloads", "documents": "Personal", "pictures": "My Pictures", "videos": "My Video", "music": "My Music",
           "desktop": "Desktop", "home": "UsersFilesFolder", "screenshots": "Screenshots", "recycle bin": "RecycleBinFolder",
           "trash": "RecycleBinFolder", "this pc": "MyComputerFolder", "my computer": "MyComputerFolder"}
PROGRAMS = {"terminal": "windowsterminal", "windows terminal": "windowsterminal", "obs": "obs64", "outlook": "olk",
            "teams": "ms-teams", "task manager": "taskmgr"}         # where the program is not called what people say
_SAY_FOLDER = ("music", "desktop", "home")                          # these words mean something else without "folder"
PAGES = {
    "wifi": "network-wifi", "bluetooth": "bluetooth", "sound": "sound", "display": "display", "screen": "display",
    "battery": "batterysaver", "power": "powersleep", "notification": "notifications", "typing": "typing",
    "touchpad": "mousetouchpad", "mouse": "mousetouchpad", "privacy": "privacy", "microphone": "privacy-microphone",
    "camera": "privacy-webcam", "network": "network-status", "internet": "network-status", "vpn": "network-vpn",
    "hotspot": "network-mobilehotspot", "personalization": "personalization", "wallpaper": "personalization-background",
    "background": "personalization-background", "color": "colors", "theme": "themes", "lock screen": "lockscreen",
    "taskbar": "taskbar", "printer": "printers", "storage": "storagesense", "update": "windowsupdate",
    "windows update": "windowsupdate", "default app": "defaultapps", "startup": "startupapps", "startup app": "startupapps",
    "language": "regionlanguage", "date and time": "dateandtime", "time": "dateandtime", "night light": "nightlight",
    "accessibility": "easeofaccess-display", "account": "yourinfo", "sign in": "signinoptions", "about": "about",
    "focus": "quiethours", "do not disturb": "quiethours", "clipboard": "clipboard",
}
_KEYS = {
    "show the desktop": ("Desktop", ["super", "d"]), "go to the desktop": ("Desktop", ["super", "d"]),
    "minimize everything": ("Minimized everything", ["super", "m"]), "minimize all windows": ("Minimized everything", ["super", "m"]),
    "minimize all": ("Minimized everything", ["super", "m"]),
    "show all windows": ("All windows", ["super", "Tab"]), "show my clipboard history": ("Clipboard history", ["super", "v"]),
    "clipboard history": ("Clipboard history", ["super", "v"]), "open clipboard history": ("Clipboard history", ["super", "v"]),
    "open the emoji picker": ("Emojis", ["super", "period"]), "show emojis": ("Emojis", ["super", "period"]),
    "new desktop": ("New desktop", ["super", "ctrl", "d"]), "next desktop": ("Next desktop", ["super", "ctrl", "Right"]),
    "previous desktop": ("Previous desktop", ["super", "ctrl", "Left"]),
}
_THIS = r"(?:this|it|this window|the window|this app|window)"
_PUT = r"(?:snap|put|move|dock|place)"
_SIDE = r"(?:(?:to|on) )?(?:the )?(?P<{0}>left|right)(?: (?:side|half))?(?: of (?:the|my) screen)?"
_WHAT = r"(?: (?:the |this |that |my )?(?:music|song|track|video|audio|spotify|playback|podcast|media|it|this|that))?"


def parse_quick(text: str, index) -> FastAction | None:
    words = _LEAD.sub("", tidy(text))                    # with its capitals and punctuation
    t = normalize(text)
    fa = parse_later(words)
    if fa is not None:                                   # "remind me to buy milk": when? the model asks
        return None if fa.steps[0][0] == "reminder" and fa.steps[0][1][1] is None else fa
    m = re.fullmatch(r"type (?P<x>.+)", words, re.I | re.S)
    if m and not _NOT_LITERAL.match(m["x"]) and not _PLACE.search(m["x"]):
        return FastAction("Typed it", "key", [("type", m["x"].strip().strip('"“”'))], open_ended=True)
    if t in _KEYS:
        return FastAction(_KEYS[t][0], "key", [("keys", _KEYS[t][1])])
    return _media(t) or _windows(t, index) or places(t) or _screen(t) or _answers(t)


def _media(t: str) -> FastAction | None:
    if re.fullmatch(rf"(?:pause|stop|turn off(?= .)){_WHAT}", t) and not re.fullmatch(r"stop|(?:stop|turn off) (?:it|this|that)", t):
        return FastAction("Paused", "media", [("media", "pause")])
    if re.fullmatch(rf"(?:resume|unpause|keep playing|continue playing){_WHAT}|play(?: the| my)? music", t):
        return FastAction("Playing", "media", [("media", "play")])
    if re.fullmatch(r"(?:(?:play |skip to |go to )?(?:the )?next|skip(?: this| the)?) (?:song|track)", t):
        return FastAction("Next song", "media", [("media", "next")])
    if re.fullmatch(r"(?:(?:play|go back to|go to) )?(?:the )?(?:previous|last) (?:song|track)", t):
        return FastAction("Previous song", "media", [("media", "previous")])
    m = re.fullmatch(r"(?:(?:set|put|turn) )?(?:the |my )?(?:volume|sound)(?: (?:up|down))?(?: to| at)? (?P<v>\d{1,3})(?: ?%| percent)?", t)
    if m:
        return FastAction(f"Volume {min(100, int(m['v']))}%", "volume", [("volume", f"{min(100, int(m['v']))}%")])
    return None


def _windows(t: str, index) -> FastAction | None:
    known = lambda name: index.find(name, prefix=False) is not None                                # noqa: E731
    m = re.fullmatch(r"(?:close|quit|exit)(?: the)? (?P<a>.+?)(?: app| window)?", t)
    if m and known(m["a"]) and m["a"] != "opendive":
        return FastAction(f"Closed {m['a'].title()}", "window", [("quit", m["a"])], open_ended=True)     # "close chrome's tab"
    m = re.fullmatch(rf"(?P<d>minimi[sz]e|maximi[sz]e) (?:my |{_THIS} ?)?(?:current |active )?(?:window)?", t)
    if m:
        up = m["d"].startswith("max")
        return FastAction("Maximized" if up else "Minimized", "window", [("showwindow", w.SW_MAXIMIZE if up else w.SW_MINIMIZE)])
    m = re.fullmatch(r"(?P<d>minimi[sz]e|maximi[sz]e|hide)(?: the)? (?P<a>.+?)(?: app| window)?", t)
    if m and known(m["a"]):
        up = m["d"].startswith("max")
        return FastAction(f"{'Maximized' if up else 'Minimized'} {m['a'].title()}", "window", [("size", (m["a"], up))], open_ended=True)
    m = re.fullmatch(rf"{_PUT} (?P<a>.+?) {_SIDE.format('s')}(?: and (?P<b>.+?) {_SIDE.format('s2')})?", t)
    if m:
        both = [(m["a"], m["s"])] + ([(m["b"], m["s2"])] if m["b"] else [])
        names = [("" if re.fullmatch(_THIS, a) else a.removeprefix("the "), s) for a, s in both]
        if any(a and not known(a) for a, _ in names) or len({s for _, s in names}) < len(names):
            return None
        return FastAction("Placed " + " and ".join((a.title() or "it") + f" on the {s}" for a, s in names), "window",
                          [("snap", n) for n in names], open_ended=any(a for a, _ in names))
    m = re.fullmatch(rf"(?:{_PUT}|open|show) (?P<a>.+?) and (?P<b>.+?) (?:side by side|next to each other)", t)
    if m and known(m["a"]) and known(m["b"]):
        return FastAction(f"{m['a'].title()} and {m['b'].title()}, side by side", "window",
                          [("snap", (m["a"], "left")), ("snap", (m["b"], "right"))])
    if re.fullmatch(rf"{_PUT} {_THIS} (?:to|on) (?:the |my )?(?:other|next|second) (?:screen|monitor|display)", t):
        return FastAction("Moved it to the other screen", "key", [("keys", ["super", "shift", "Right"])])
    return None


def places(t: str) -> FastAction | None:
    m = re.fullmatch(r"(?:open|show me|show|go to)(?: up)? (?:my |the )?(?P<f>.+?)(?P<w> folder)?", t)
    key = m and next((k for k in FOLDERS if k == m["f"] or k.removesuffix("s") == m["f"]), None)
    if key and (m["w"] or key not in _SAY_FOLDER):
        return FastAction(f"Opened {key}", "open", [("folder", "shell:" + FOLDERS[key])], True)
    m = re.fullmatch(r"(?:open|show me|show|go to)(?: up)? (?:my |the )?(?P<p>.+?) settings", t)
    if m:
        p = re.sub(r"wi[- ]fi", "wifi", m["p"])
        page = PAGES.get(p) or PAGES.get(p.removesuffix("s"))
        if page:
            return FastAction(f"Opened {p} settings", "open", [("page", page)], True)
    return None


def _screen(t: str) -> FastAction | None:
    if re.fullmatch(r"(?:take|grab|get) (?:a |me a )?(?:screenshot|screen shot)(?: of (?:my|the) (?:whole |entire )?screen)?|screenshot(?: this)?", t):
        return FastAction("Screenshot saved in Pictures, Screenshots", "key", [("keys", ["super", "Print"])])
    if re.fullmatch(r"put (?:my |the |this )?(?:pc|computer|laptop) to sleep|sleep (?:my |the )?(?:pc|computer|laptop)", t):
        return FastAction("Going to sleep", "window", [("sleep", None)])
    m = re.fullmatch(r"(?:turn (?P<a>on|off) |turn (?=.* (?:on|off)$)|(?P<b>enable|disable) |(?:switch|change|go) to )?(?P<m>dark|light) mode"
                     r"(?: (?P<c>on|off))?", t)
    if m:
        dark = (m["m"] == "dark") != ("off" in (m["a"], m["c"]) or m["b"] == "disable")
        return FastAction(f"{'Dark' if dark else 'Light'} mode is on", "window", [("dark", dark)])
    m = re.fullmatch(r"(?:turn |make )?(?:the |my )?(?:screen |display )?brightness (?P<d>up|down)(?P<l> a lot)?(?: a (?:bit|little))?"
                     r"|turn (?P<d2>up|down) (?:the |my )?(?:screen |display )?brightness"
                     r"|(?:make )?(?:the |my )?(?:screen |display )(?P<d3>brighter|dimmer|darker)", t)
    if m:
        up = (m["d"] or m["d2"] or m["d3"]) in ("up", "brighter")
        return FastAction(f"Brightness {'up' if up else 'down'}", "window", [("brightness", (up, 30 if m["l"] else 15))])
    m = re.fullmatch(r"(?:(?:set|put|turn) )?(?:the |my )?(?:screen |display )?brightness (?:to |at )?(?P<v>\d{1,3})(?: ?%| percent)?", t)
    if m:
        v = min(100, int(m["v"]))
        return FastAction(f"Brightness {v}%", "window", [("brightness", (None, v))])
    return None


def _answers(t: str) -> FastAction | None:
    if re.fullmatch(r"what(?:'s| is)? (?:the )?time(?: is it)?|what time it is|(?:tell me|check) the time", t):
        return FastAction("The time", "say", [("say", "time")])
    if re.fullmatch(r"what(?:'s| is)? (?:the |today's )?(?:date|day)(?: is it)?(?: today)?|what(?:'s| is) today", t):
        return FastAction("The date", "say", [("say", "date")])
    if re.fullmatch(r"how much battery (?:do i have|is|have i got)(?: left)?|what(?:'s| is) (?:my |the )?battery(?: (?:level|percentage|at))?", t):
        return FastAction("The battery", "say", [("say", "battery")])
    if re.fullmatch(r"(?:reopen|bring back|restore|undo closing) (?:the |that |my )?(?:last )?(?:closed )?tab(?: i just closed| i closed)?", t):
        return FastAction("Reopened the tab", "key", [("keys", ["ctrl", "shift", "t"])])
    return None


# --------------------------------------------------------------------------- doing it

def say(what: str) -> str:
    now = dt.datetime.now()
    if what == "time":
        return f"it's {clock(now)}"
    if what == "date":
        return f"it's {now:%A}, {now:%B} {now.day}"
    s = w.SYSTEM_POWER_STATUS()
    if not w.kernel32.GetSystemPowerStatus(ctypes.byref(s)) or s.BatteryFlag & 128 or s.BatteryLifePercent > 100:
        return "this pc has no battery"
    left = f", about {spoken(s.BatteryLifeTime)} left" if s.ACLineStatus == 0 and 0 < s.BatteryLifeTime < 200_000 else ""
    return f"your battery is at {s.BatteryLifePercent}%" + (", charging" if s.BatteryFlag & 8 else ", plugged in" if s.ACLineStatus == 1 else left)


def windows_of(name: str, index) -> list[int]:
    """Open windows of an app, front to back: by its program, or by the app name that ends its title ("Budget - Excel")."""
    from .launcher import ALIASES, _norm

    n = _norm(name)
    names = {n, *ALIASES.get(n, []), PROGRAMS.get(n, n)}
    path = index.find(name, prefix=False) or ""
    exe = re.split(r"[\\/]", path)[-1].lower().removesuffix(".exe") if path.lower().endswith(".exe") else ""
    out = []
    for h in w.top_windows():
        prog, title = w.process_exe(w.window_pid(h)), w.window_text(h)
        if prog == "explorer":                           # also the desktop and the taskbar
            hit = exe == "explorer" and w.window_class(h) == "CabinetWClass"
        elif exe and exe != "explorer" and prog == exe or prog in names:
            hit = True
        else:
            hit = _norm(re.split(r" [-–—|] ", title)[-1]) in names
        if hit:
            out.append(h)
    return out


def close(name: str, index) -> str:
    """The normal way: a program with unsaved work still asks."""
    found = windows_of(name, index)
    for h in found:
        w.user32.PostMessageW(h, 0x10, 0, 0)             # WM_CLOSE
    return "" if found else f"{name.title()} isn't open"


def resize(name: str, up: bool, index) -> str:
    found = windows_of(name, index)
    for h in found[:1] if up else found:
        w.user32.ShowWindow(h, w.SW_MAXIMIZE if up else w.SW_MINIMIZE)
    if found and up:
        w.bring_to_front(found[0])
    return "" if found else f"{name.title()} isn't open"


def half(area: tuple[int, int, int, int], side: str) -> tuple[int, int, int, int]:
    x, y, wd, ht = area
    return (x, y, wd // 2, ht) if side == "left" else (x + wd // 2, y, wd - wd // 2, ht)


def place(hwnd: int, side: str) -> None:
    """Fill the left or right half of its screen, without the gaps the invisible window borders would leave."""
    if w.user32.IsIconic(hwnd) or w.user32.IsZoomed(hwnd):
        w.user32.ShowWindow(hwnd, w.SW_RESTORE)
    x, y, wd, ht = half(w.work_area(hwnd), side)
    seen, r = w.window_rect(hwnd), w.wt.RECT()
    if seen and w.user32.GetWindowRect(hwnd, ctypes.byref(r)):
        x, y = x + r.left - seen[0], y + r.top - seen[1]
        wd, ht = wd + (r.right - r.left) - seen[2], ht + (r.bottom - r.top) - seen[3]
    if not w.user32.SetWindowPos(hwnd, None, x, y, wd, ht, 0x14):          # NOZORDER | NOACTIVATE
        raise RuntimeError("Windows doesn't let me move that window")
    w.bring_to_front(hwnd)


def snap(name: str, side: str, index, start, front, wait: float = 8.0) -> None:
    if not name:
        return place(front(), side)
    found = windows_of(name, index)
    if not found:
        start(index.find(name, prefix=False))
        end = time.monotonic() + wait
        while not found and time.monotonic() < end:
            time.sleep(0.2)
            found = windows_of(name, index)
        if not found:
            raise RuntimeError(f"{name.title()} did not open in time")
        time.sleep(0.4)                                  # it puts itself somewhere first
    place(found[0], side)


def media(what: str, press, playing) -> str:
    """Windows has one key for play and pause: look first, or "pause" would start the music."""
    on = playing() if what in ("pause", "play") else None
    if what == "pause" and on is False:
        return "nothing is playing"
    if what == "play" and on:
        return "it's already playing"
    press([{"next": "XF86AudioNext", "previous": "XF86AudioPrev"}.get(what, "XF86AudioPlay")])
    return ""


def dark_mode(on: bool) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, int(not on))
    w.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "ImmersiveColorSet", 2, 100, None)           # WM_SETTINGCHANGE to all windows


_BRIGHTNESS = ("$ErrorActionPreference='Stop';$b=@(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness)[0].CurrentBrightness;"
               "$n=[int][math]::Max(5,[math]::Min(100,{0}));"
               "Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods|%{{[void]$_.WmiSetBrightness(1,$n)}};'done'")


def brightness(up: bool | None, value: int, hwnd: int, run=None) -> str:
    """A laptop screen through Windows, else the monitor itself over its cable."""
    from .desktop import run_command

    want = str(int(value)) if up is None else f"$b{'+' if up else '-'}{int(value)}"
    if (run or run_command)(_BRIGHTNESS.format(want), 15) == "done" or _monitor_brightness(up, value, hwnd):
        return ""
    return "i can't change the brightness of this screen"


def new_level(low: int, now: int, high: int, up: bool | None, value: int) -> int:
    step = (high - low) * value / 100
    return round(min(high, max(low, low + step if up is None else now + step if up else now - step)))


def _monitor_brightness(up: bool | None, value: int, hwnd: int) -> bool:
    class Physical(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("handle", w.wt.HANDLE), ("name", w.wt.WCHAR * 128)]
    try:
        api = ctypes.WinDLL("dxva2")
        mon, n = w.wt.HANDLE(w.user32.MonitorFromWindow(hwnd, 2)), w.wt.DWORD()
        if not api.GetNumberOfPhysicalMonitorsFromHMONITOR(mon, ctypes.byref(n)) or not n.value:
            return False
        all_ = (Physical * n.value)()
        if not api.GetPhysicalMonitorsFromHMONITOR(mon, n, all_):
            return False
        ok = False
        for p in all_:
            low, now, high = w.wt.DWORD(), w.wt.DWORD(), w.wt.DWORD()
            h = w.wt.HANDLE(p.handle)
            if api.GetMonitorBrightness(h, ctypes.byref(low), ctypes.byref(now), ctypes.byref(high)) and high.value > low.value:
                ok = bool(api.SetMonitorBrightness(h, w.wt.DWORD(new_level(low.value, now.value, high.value, up, value)))) or ok
        api.DestroyPhysicalMonitors(n, all_)
        return ok
    except (OSError, AttributeError) as e:
        log.debug("monitor brightness: %s", e)
        return False


def sleep() -> None:
    if not ctypes.WinDLL("powrprof").SetSuspendState(0, 0, 0):
        raise RuntimeError("Windows did not go to sleep")


# -- timers and reminders live in the planner: they survive a restart and show up on the Routines page

def later(op: str, arg, planner, now: dt.datetime | None = None) -> str:
    if planner is None:
        raise NeedsModel("no planner")
    now = now or dt.datetime.now()
    if op == "timer":
        secs, name = arg
        long = re.sub(r"s\b", "", spoken(secs))           # a 10 minute timer
        planner.add_reminder(f"your {long} timer is done" + (f": {name}" if name else ""),
                             now + dt.timedelta(seconds=secs + 0.999), timer=True)
        return f"{long} timer set" + (f" for {name}" if name else "")
    if op == "reminder":
        what, at = arg
        planner.add_reminder(what, at)
        return f"okay, i'll remind you {day_words(at, now)}: {what}"
    live = [r for r in planner.reminders if r.get("timer")]
    if op == "timer_off":
        for r in live:
            planner.delete(r["id"])
        return "no timer is running" if not live else "timer cancelled" if len(live) == 1 else f"cancelled {len(live)} timers"
    return " and ".join(f"{spoken((dt.datetime.fromisoformat(r['at']) - now).total_seconds())} left" for r in live) or "no timer is running"


def ring() -> None:
    """Heard even when Windows hides notifications."""
    try:
        import winsound

        f = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Media", "Alarm01.wav")
        if os.path.exists(f):
            winsound.PlaySound(f, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        else:
            winsound.MessageBeep()
    except (ImportError, RuntimeError) as e:
        log.debug("no sound: %s", e)


class TextField:
    """Can the user's words be typed right where the keyboard is? A password field or a web page itself: no."""

    EDIT, COMBO, DOCUMENT = 50004, 50003, 50030

    def __init__(self):
        self._worker = None

    def __call__(self) -> bool:
        if self._worker is None:
            from .accessibility import _connect, _Worker

            self._worker = _Worker(_connect)
            self._worker.ready.wait(5)
        return bool(self._worker.call(lambda ctx: self.check(ctx[0].GetFocusedElement()), 0.5))

    @classmethod
    def check(cls, el) -> bool:
        kind = el.CurrentControlType
        if kind not in (cls.EDIT, cls.COMBO, cls.DOCUMENT) or el.CurrentIsPassword or not el.CurrentIsEnabled:
            return False
        has_value = el.GetCurrentPropertyValue(30043)    # IsValuePatternAvailable; 30046: ValueIsReadOnly
        return not (has_value and el.GetCurrentPropertyValue(30046))
