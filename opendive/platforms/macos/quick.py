"""Everyday Mac commands that need no model: music, quitting apps, folders, settings pages, brightness, the time.

parse_mac() only reads words and runs anywhere. The rest needs a Mac and is called by MacFastExecutor."""
from __future__ import annotations

import ctypes
import datetime as dt
import os
import re
import subprocess

from ...fastpath import FastAction, NeedsModel, music_query

FOLDERS = {"downloads": "~/Downloads", "documents": "~/Documents", "desktop": "~/Desktop", "pictures": "~/Pictures",
           "movies": "~/Movies", "home": "~", "applications": "/Applications", "screenshots": "~/Desktop"}
_PANES = {
    "wifi": "wifi-settings-extension", "bluetooth": "BluetoothSettings", "sound": "Sound-Settings.extension",
    "display": "Displays-Settings.extension", "battery": "Battery-Settings.extension",
    "notification": "Notifications-Settings.extension", "keyboard": "Keyboard-Settings.extension",
    "trackpad": "Trackpad-Settings.extension", "mouse": "Mouse-Settings.extension",
    "privacy": "settings.PrivacySecurity.extension", "network": "Network-Settings.extension",
    "appearance": "Appearance-Settings.extension", "wallpaper": "Wallpaper-Settings.extension",
    "software update": "Software-Update-Settings.extension", "printer": "Print-Scan-Settings.extension",
    "focus": "Focus-Settings.extension", "accessibility": "Accessibility-Settings.extension",
    "storage": "settings.Storage", "lock screen": "Lock-Screen-Settings.extension",
}
_MEDIA = {"play": 16, "next": 17, "previous": 18}
_WHAT = r"(?: (?:the |this |that |my )?(?:music|song|track|video|audio|spotify|playback|it|this|that))?"
# something else has to be worked out first: what "it" is, or where the words should go
_NOT_LITERAL = re.compile(r"(?:in|into|on|my|your|the|an?|his|her|their|something|it|this|that|out|up)\b", re.I)
_PLACE = re.compile(r"\b(?:in|into|on) (?:the|my|this|that) (?:\w+ ){0,3}\w+$", re.I)


def parse_mac(t: str, words: str) -> FastAction | None:
    """t: normalized lower-case clause. words: the same with its capitals and punctuation."""
    from .later import parse_later
    from .people import parse_message

    fa = parse_message(words) or parse_later(words)
    if fa is not None:
        return fa
    m = re.fullmatch(r"type (?P<x>.+)", words, re.I | re.S)
    if m and not _NOT_LITERAL.match(m["x"]) and not _PLACE.search(m["x"]):
        return FastAction("Typed it", "key", [("type", m["x"].strip().strip('"“”'))], open_ended=True)
    if re.fullmatch(rf"(?:pause|stop){_WHAT}", t) and t != "stop" and not re.fullmatch(r"stop (?:it|this|that)", t):
        return FastAction("Paused", "media", [("media", "pause")])
    if re.fullmatch(rf"(?:resume|unpause|keep playing|continue playing){_WHAT}|play it again", t) or \
            (m := re.fullmatch(r"(?:play|put on) (.+)", t)) and music_query(m[1]) == "":
        return FastAction("Playing", "media", [("media", "play")], open_ended=True)      # "play some music | by drake"
    if re.fullmatch(r"(?:next|skip)(?: (?:the |this |to the next )?(?:song|track))|(?:play|go to) the next (?:song|track)", t):
        return FastAction("Next song", "media", [("media", "next")])
    if re.fullmatch(r"(?:(?:play |go to )?the )?(?:previous|last) (?:song|track)|(?:play|go to) the (?:previous|last) (?:song|track)", t):
        return FastAction("Previous song", "media", [("media", "previous")])
    m = re.fullmatch(r"(?:quit|close|exit|shut down)(?: the)? (?P<a>.+?)(?: app)?", t)
    if m:
        from .apps import find_app

        path = find_app(m["a"])
        name = os.path.basename(path or "").removesuffix(".app")
        if path and name.lower() not in ("finder", "opendive"):
            return FastAction(f"Closed {name}", "window", [("quit", path)])
        return None
    m = re.fullmatch(r"(?:open|show|show me|go to)(?: up)? (?:my |the )?(?P<f>\w+)(?P<w> folder)?", t)
    if m and m["f"].removesuffix("s") in {k.removesuffix("s") for k in FOLDERS} or m and m["f"] == "music" and m["w"]:
        key = next((k for k in FOLDERS if k.removesuffix("s") == m["f"].removesuffix("s")), "")
        return FastAction(f"Opened {m['f']}", "open", [("app", ["open", os.path.expanduser(FOLDERS.get(key, "~/Music"))])], True)
    m = re.fullmatch(r"(?:open|show|show me|go to)(?: up)? (?:my |the )?(?P<p>.+?) (?:settings|preferences)", t)
    if m:
        p = m["p"].replace("wi-fi", "wifi").replace("wi fi", "wifi")
        pane = _PANES.get(p) or _PANES.get(p.removesuffix("s"))
        if pane:
            return FastAction(f"Opened {p} settings", "open",
                              [("app", ["open", f"x-apple.systempreferences:com.apple.{pane}"])], True)
        return None
    if re.fullmatch(r"(?:take|grab|get) (?:a |me a )?(?:screenshot|screen shot)(?: of (?:my|the) (?:whole |entire )?screen)?|screenshot(?: this)?", t):
        return FastAction("Took a screenshot", "key", [("keys", ["cmd", "shift", "3"])])
    if re.fullmatch(r"lock (?:my |the )?(?:mac|computer|screen|laptop)|lock it", t):
        return FastAction("Locked", "key", [("keys", ["ctrl", "cmd", "q"])])
    if re.fullmatch(r"put (?:my |the )?(?:mac|computer|laptop) to sleep|sleep (?:my |the )?(?:mac|computer|laptop)", t):
        return FastAction("Going to sleep", "window", [("app", ["pmset", "sleepnow"])])
    m = re.fullmatch(r"(?:turn (?P<a>on|off) |turn (?=.* (?:on|off)$)|(?P<b>enable|disable) |(?:switch|change|go) to )?(?P<m>dark|light) mode(?: (?P<c>on|off))?", t)
    if m:
        dark = (m["m"] == "dark") != ("off" in (m["a"], m["c"]) or m["b"] == "disable")
        return FastAction(f"{'Dark' if dark else 'Light'} mode is on", "window", [("dark", dark)])
    m = re.fullmatch(r"(?:turn |make )?(?:the |my )?(?:screen |display )?brightness (?P<d>up|down)(?P<l> a lot)?(?: a (?:bit|little))?"
                     r"|turn (?P<d2>up|down) (?:the |my )?(?:screen |display )?brightness"
                     r"|(?:make )?(?:the |my )?(?:screen |display )(?P<d3>brighter|dimmer|darker)", t)
    if m:
        up = (m["d"] or m["d2"] or m["d3"]) in ("up", "brighter")
        return FastAction(f"Brightness {'up' if up else 'down'}", "window", [("brightness", (.3 if m["l"] else .12) * (1 if up else -1))])
    m = re.fullmatch(r"(?:set|put|turn) (?:the |my )?(?:screen |display )?brightness (?:to|at) (?P<v>\d{1,3})(?: ?%| percent)?", t)
    if m:
        v = min(100, int(m["v"]))
        return FastAction(f"Brightness {v}%", "window", [("brightness", f"{v}")])
    if re.fullmatch(r"what(?:'s| is)? (?:the )?time(?: is it)?|what time it is|(?:tell me|check) the time", t):
        return FastAction("The time", "say", [("say", "time")])
    if re.fullmatch(r"what(?:'s| is)? (?:the |today's )?(?:date|day)(?: is it)?(?: today)?|what(?:'s| is) today", t):
        return FastAction("The date", "say", [("say", "date")])
    if re.fullmatch(r"(?:how much battery (?:do i have|is|have i got)(?: left)?|what(?:'s| is) (?:my |the )?battery(?: (?:level|percentage|at))?)", t):
        return FastAction("The battery", "say", [("say", "battery")])
    if re.fullmatch(r"(?:reopen|bring back|restore|undo closing) (?:the |that |my )?(?:last )?(?:closed )?tab(?: i just closed| i closed)?", t):
        return FastAction("Reopened the tab", "key", [("keys", ["cmd", "shift", "t"])])
    return None


# --------------------------------------------------------------------------- doing it

def clock(when: dt.datetime) -> str:
    return when.strftime("%I:%M %p").lstrip("0").lower()


def say(what: str) -> str:
    now = dt.datetime.now()
    if what == "time":
        return f"it's {clock(now)}"
    if what == "date":
        return f"it's {now:%A}, {now:%B} {now.day}"
    out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3).stdout
    m = re.search(r"(\d+)%; ([\w ]+)", out)
    if not m:
        return "this mac has no battery"
    state = {"charging": ", charging", "charged": ", full", "discharging": ""}.get(m[2].strip(), ", plugged in")
    return f"your battery is at {m[1]}%{state}"


def media(what: str) -> str:
    """Press a media key, which reaches whatever is playing. Returns words to show instead of the label."""
    if what == "pause" and not sound_is_running():        # it is one key for both: it would start the music
        return "nothing is playing"
    from AppKit import NSEvent
    from Quartz import CGEventPost, kCGHIDEventTap

    code = _MEDIA["play" if what == "pause" else what]
    for state in (0xA, 0xB):                              # down, up
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), state << 8, 0, 0, None, 8, code << 16 | state << 8, -1)
        CGEventPost(kCGHIDEventTap, ev.CGEvent())
    return ""


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _four(code: str) -> int:
    return int.from_bytes(code.encode(), "big")


def sound_is_running() -> bool:
    """Is any app using the sound output? True when that cannot be found out."""
    try:
        ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")

        def read(obj: int, selector: str) -> int:
            out, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
            err = ca.AudioObjectGetPropertyData(ctypes.c_uint32(obj), ctypes.byref(_Address(_four(selector), _four("glob"), 0)),
                                                0, None, ctypes.byref(size), ctypes.byref(out))
            if err:
                raise OSError(err)
            return out.value
        return bool(read(read(1, "dOut"), "gone"))
    except (OSError, AttributeError):
        return True


def quit_app(path: str) -> str:
    """Quit the normal way, so the app still asks about unsaved work."""
    from AppKit import NSWorkspace

    name = os.path.basename(path).removesuffix(".app")
    running = [a for a in NSWorkspace.sharedWorkspace().runningApplications()
               if a.bundleURL() is not None and os.path.basename(str(a.bundleURL().path())) == os.path.basename(path)]
    if not running:
        return f"{name} isn't open"
    for a in running:
        a.terminate()
    return ""


def dark_mode(on: bool) -> None:
    try:
        ctypes.CDLL("/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight").SLSSetAppearanceThemeLegacy(ctypes.c_bool(on))
    except (OSError, AttributeError):                     # not a public call: open the page if a macOS drops it
        raise NeedsModel("no quick way to change the appearance") from None


def brightness(change) -> str:
    """change: +0.12 / -0.12, or "40" for 40%."""
    import Quartz

    try:
        ds = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
        now, screen = ctypes.c_float(), ctypes.c_uint32(Quartz.CGMainDisplayID())
        if ds.DisplayServicesGetBrightness(screen, ctypes.byref(now)) == 0:
            to = float(change) / 100 if isinstance(change, str) else now.value + change
            if ds.DisplayServicesSetBrightness(screen, ctypes.c_float(max(0.02, min(1.0, to)))) == 0:
                return ""
    except (OSError, AttributeError):
        pass
    return "i can't change the brightness of this screen"
