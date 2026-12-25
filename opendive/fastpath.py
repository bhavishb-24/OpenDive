"""Instant local fast-path: simple commands run with no model round trip (v0.3).

  "open firefox" / "open youtube" / "open github.com" / "search youtube for lofi"  -> xdg-open / app launch
  "scroll down" / "scroll up a lot"                                              -> wheel on the active window
  "press enter" / "press ctrl+c" / "go back" / "new tab" / "close this tab"       -> keyboard
  "volume up" / "mute" / "set volume to 40"                                       -> pactl (amixer fallback)
  "maximize" / "minimize" / "switch to firefox"                                   -> wmctrl / xdotool

Matching is deliberately strict: the WHOLE clause (after fillers/politeness are removed) must match one
pattern, so "open the settings for my printer" or "close the cookie banner" still go to the model.
Guide requests ("where is ...") never take the fast path.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import host

log = logging.getLogger("opendive.fastpath")

_FILL = r"u+m+|u+h+|e+r+m+|e+h+|hmm+|ah+|you know"
_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|please|now|so|and|then|also|alright|well|opendive|open dive|" + _FILL +
                   r")(?:[\s,]+|$)|(?:can|could|would|will) you (?:please )?|i want (?:you )?to |i'd like (?:you )?to |"
                   r"let'?s |go ahead and |quickly )+", re.I)
_TAIL = re.compile(r"(?:[\s,]+(?:please|for me|thanks|thank you|now|right now|real quick|quickly|" + _FILL + r"))+$", re.I)

# "open uh spotify": sounds people make while they think, anywhere in the sentence ("uh huh" is a word)
_UM = re.compile(r"(?:^|(?<=\s))[,.]?(?:u+m+|u+h+|e+r+m+|hmm+)\b[,.]*(?!\s+huh)(?:\s+|$)", re.I)

SITES = {
    "youtube": ("https://www.youtube.com/", "https://www.youtube.com/results?search_query={q}"),
    "you tube": ("https://www.youtube.com/", "https://www.youtube.com/results?search_query={q}"),
    "google": ("https://www.google.com/", "https://www.google.com/search?q={q}"),
    "gmail": ("https://mail.google.com/", "https://mail.google.com/mail/u/0/#search/{q}"),
    "google drive": ("https://drive.google.com/", None), "drive": ("https://drive.google.com/", None),
    "google docs": ("https://docs.google.com/", None), "google maps": ("https://maps.google.com/", "https://www.google.com/maps/search/{q}"),
    "maps": ("https://maps.google.com/", "https://www.google.com/maps/search/{q}"),
    "github": ("https://github.com/", "https://github.com/search?q={q}"),
    "reddit": ("https://www.reddit.com/", "https://www.reddit.com/search/?q={q}"),
    "wikipedia": ("https://en.wikipedia.org/", "https://en.wikipedia.org/w/index.php?search={q}"),
    "amazon": ("https://www.amazon.com/", "https://www.amazon.com/s?k={q}"),
    "netflix": ("https://www.netflix.com/", None), "twitter": ("https://x.com/", None), "x": ("https://x.com/", None),
    "facebook": ("https://www.facebook.com/", None), "instagram": ("https://www.instagram.com/", None),
    "linkedin": ("https://www.linkedin.com/", None), "chatgpt": ("https://chatgpt.com/", None),
    "spotify": ("https://open.spotify.com/", "https://open.spotify.com/search/{q}"),
    "outlook": ("https://outlook.live.com/", None), "whatsapp": ("https://web.whatsapp.com/", None),
    "stack overflow": ("https://stackoverflow.com/", "https://stackoverflow.com/search?q={q}"),
    "duckduckgo": ("https://duckduckgo.com/", "https://duckduckgo.com/?q={q}"),
}
# apps that can be sent straight to their search results (used only when the app is installed)
APP_SEARCH = {"spotify": "spotify:search:{q}", "maps": "maps://?q={q}"}
BROWSERS = {"safari", "google chrome", "google-chrome", "google-chrome-stable", "chrome", "chromium", "chromium-browser", "firefox",
            "x-www-browser", "arc", "brave browser", "microsoft edge", "opera", "vivaldi", "duckduckgo", "zen", "orion"}
# spoken name -> candidate executables (first found wins)
APPS = {
    "firefox": ["firefox"], "chrome": ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"],
    "google chrome": ["google-chrome", "google-chrome-stable"], "chromium": ["chromium", "chromium-browser"],
    "browser": ["x-www-browser", "firefox", "chromium"], "web browser": ["x-www-browser", "firefox", "chromium"],
    "terminal": ["xfce4-terminal", "x-terminal-emulator", "gnome-terminal", "konsole", "xterm"],
    "the terminal": ["xfce4-terminal", "x-terminal-emulator", "gnome-terminal", "konsole", "xterm"],
    "files": ["thunar", "nautilus", "nemo", "pcmanfm"], "file manager": ["thunar", "nautilus", "nemo", "pcmanfm"],
    "thunar": ["thunar"], "text editor": ["mousepad", "gedit", "gnome-text-editor", "xed"],
    "mousepad": ["mousepad"], "gedit": ["gedit"], "calculator": ["galculator", "gnome-calculator", "mate-calc", "xcalc"],
    "settings": ["xfce4-settings-manager", "gnome-control-center"], "vlc": ["vlc"], "gimp": ["gimp"],
    "libreoffice": ["libreoffice"], "writer": ["lowriter", "libreoffice"], "spreadsheet": ["localc", "libreoffice"],
    "code": ["code"], "vs code": ["code"], "vscode": ["code"], "thunderbird": ["thunderbird"],
    "task manager": ["xfce4-taskmanager", "gnome-system-monitor"], "system monitor": ["xfce4-taskmanager", "gnome-system-monitor"],
}
KEYS = {
    "enter": ["Return"], "return": ["Return"], "escape": ["Escape"], "esc": ["Escape"], "tab": ["Tab"],
    "space": ["space"], "spacebar": ["space"], "backspace": ["BackSpace"], "delete": ["Delete"],
    "left": ["Left"], "right": ["Right"], "up": ["Up"], "down": ["Down"], "home": ["Home"], "end": ["End"],
    "page down": ["Page_Down"], "page up": ["Page_Up"], "f5": ["F5"], "f11": ["F11"],
    "left arrow": ["Left"], "right arrow": ["Right"], "up arrow": ["Up"], "down arrow": ["Down"],
}
SHORTCUTS = {
    "go back": ["alt", "Left"], "back": ["alt", "Left"], "go forward": ["alt", "Right"], "forward": ["alt", "Right"],
    "new tab": ["ctrl", "t"], "open a new tab": ["ctrl", "t"], "open new tab": ["ctrl", "t"],
    "new window": ["ctrl", "n"], "close tab": ["ctrl", "w"], "close the tab": ["ctrl", "w"], "close this tab": ["ctrl", "w"],
    "next tab": ["ctrl", "Tab"], "previous tab": ["ctrl", "shift", "Tab"], "reopen tab": ["ctrl", "shift", "t"],
    "reopen closed tab": ["ctrl", "shift", "t"], "reload": ["F5"], "refresh": ["F5"], "reload the page": ["F5"],
    "refresh the page": ["F5"], "reload page": ["F5"], "refresh page": ["F5"],
    "copy": ["ctrl", "c"], "copy that": ["ctrl", "c"], "copy this": ["ctrl", "c"], "paste": ["ctrl", "v"],
    "paste it": ["ctrl", "v"], "cut": ["ctrl", "x"], "undo": ["ctrl", "z"], "undo that": ["ctrl", "z"],
    "redo": ["ctrl", "shift", "z"], "select all": ["ctrl", "a"], "save": ["ctrl", "s"], "save this": ["ctrl", "s"],
    "zoom in": ["ctrl", "plus"], "zoom out": ["ctrl", "minus"], "reset zoom": ["ctrl", "0"],
    "fullscreen": ["F11"], "full screen": ["F11"], "go full screen": ["F11"], "exit full screen": ["F11"],
    "close this": ["alt", "F4"], "close it": ["alt", "F4"], "close the window": ["alt", "F4"], "close window": ["alt", "F4"],
    "close this window": ["alt", "F4"], "close this app": ["alt", "F4"], "quit this app": ["alt", "F4"],
    "focus the address bar": ["ctrl", "l"], "address bar": ["ctrl", "l"], "find on page": ["ctrl", "f"],
    "show desktop": ["ctrl", "alt", "d"],
}
_URL = re.compile(r"^(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|ai|edu|gov|co|uk|de|fr|"
                  r"app|me|tv|info|us|ca|au|in|nl|es|it|jp|ly|gg|so)(?:/\S*)?$", re.I)
_DOT_WORDS = re.compile(r"\s+dot\s+", re.I)


def tidy(text: str) -> str:
    """The words without um and uh, with their capitals."""
    t = " ".join((text or "").replace("\u2019", "'").split())
    return re.sub(r",\s*$", "", _UM.sub("", t)).strip()


def normalize(text: str) -> str:
    t = tidy(text)
    t = t.strip(" .!?,;:")
    for _ in range(3):
        t2 = _TAIL.sub("", _LEAD.sub("", t)).strip(" .!?,;:")
        if t2 == t:
            break
        t = t2
    return t.lower()


class NeedsModel(Exception):
    """Raised while running a quick command that turns out to need a look at the screen: the model does it instead."""


@dataclass
class FastAction:
    """A locally executable command. `steps` run in order with a FastContext."""

    label: str                                   # shown on the pill / reported to the voice model
    kind: str                                    # open | key | scroll | volume | window
    steps: list = field(default_factory=list)    # [(op, arg)] ; ops: url, app, keys, scroll, volume, wmctrl, xdotool
    opens_window: bool = False                   # wait for the screen to change before the next queued intent
    follow_up: str = ""                          # engine task to run after (e.g. "click the first video")
    site: str = ""                               # site key when a known site was opened (contextual search)
    app: str = ""                                # lower-case name of the app that was opened (contextual search)
    open_ended: bool = False                     # free words at the end: more may follow ("search for drake | in spotify")

    def __repr__(self):
        return f"FastAction({self.label!r}, {self.steps!r})"


_DET = r"(?:some|any|a few|a couple(?: of)?|an?|one|random|more|other|another|me)"
_SONG = r"(?:songs?|music|tracks?|tunes?|stuff)"
_KIND = {"love", "sad", "happy", "slow", "party", "workout", "christmas", "study", "sleep", "dance", "gym", "chill", "relaxing"}
_REAL_TITLE = re.compile(r"some (?:nights$|kind of|like it hot|people|velvet)|something from nothing|any (?:colou?r you like|way you want|man of mine)")


def music_query(q: str) -> str:
    """What to look for: "some drake" -> "drake", "any song by sabrina carpenter" -> "sabrina carpenter".

    "" when any music will do ("some music", "any song")."""
    q = q.strip()
    if _REAL_TITLE.match(q):
        return q
    if re.fullmatch(rf"(?:(?:{_DET}|the|good|nice) )*(?:{_SONG}|something|anything|whatever)(?: on shuffle)?", q):
        return ""
    m = re.fullmatch(rf"(?:{_DET} )*(?:(?:good|nice) )?(?:{_SONG}|something|anything) (?:by|from) (?P<x>.+)", q) or \
        re.fullmatch(rf"(?:{_DET} )+{_SONG} of (?P<x>.+)", q)
    if m:
        return m["x"]
    m = re.fullmatch(rf"(?:{_DET} )+(?P<x>.+?) (?P<s>{_SONG})", q)
    if m:
        return f"{m['x']} {m['s']}" if m["x"].split()[-1] in _KIND else m["x"]
    m = re.fullmatch(r"(?:me )?(?:some|any)(?: more| good)? (?P<x>.+)", q)
    return m["x"] if m else q


def play_task(q: str) -> str:
    return (f'Spotify shows the search results for "{q}". Play the first song in the list of songs by double-clicking '
            "it. Finish once it is playing.")


def _site(name: str):
    return SITES.get(name.strip().lower().removeprefix("the ").strip())


def _app_name(cmd: list[str]) -> str:
    return os.path.basename(cmd[-1].rstrip("/")).removesuffix(".app").lower()


def search_in(name: str, q: str, play: bool = False, which: Callable[[str], str | None] | None = None,
              web: bool = False, app_cmd: Callable[[str], list[str] | None] | None = None) -> FastAction | None:
    """Search inside a known app or site; the installed app wins over its website, unless `web`."""
    name, q = name.strip().lower().removeprefix("the ").strip(), q.strip()
    if play or name == "spotify":
        q = music_query(q) or (q if not play or name != "spotify" else "")
    label = f"Searching {name.title()} for {q}"
    links = host.IS_MAC and name in APP_SEARCH or (host.IS_WINDOWS or app_cmd) and name == "spotify"      # maps: is macOS only
    cmd = (app_cmd(name) if app_cmd else _app_cmd(name, which)) if links and not web else None
    if cmd:
        link = (cmd[-1], APP_SEARCH[name].format(q=urllib.parse.quote(q, safe="")))
        if play and host.IS_MAC and name == "spotify":           # the button can be pressed right away
            steps = [("applink", link), ("spotify_play", (q, link))] if q else [("activate", name), ("spotify_play", ("", None))]
            return FastAction(f"Playing {q or 'music'}", "open", steps, True, site=name, app=_app_name(cmd), open_ended=True)
        return FastAction(label, "open", [("applink", link)], True, play_task(q) if play else "", site=name, app=_app_name(cmd),
                          open_ended=True)
    s = _site(name)
    if not s or not s[1]:
        return None
    follow = f"Click the first {'video' if 'tube' in name else 'track'} result for \"{q}\" to play it." if play else ""
    return FastAction(label, "open", [("url", s[1].format(q=urllib.parse.quote_plus(q)))], True, follow, site=name, open_ended=True)


def _url_for(word: str) -> str | None:
    w = _DOT_WORDS.sub(".", word.strip().lower())
    if " " in w:
        return None
    if _URL.match(w):
        return w if w.startswith("http") else "https://" + w
    return None


def _app_cmd(name: str, which: Callable[[str], str | None] | None = None) -> list[str] | None:
    if host.IS_MAC and which is None:
        from .platforms.macos.apps import app_command

        return app_command(name)
    if host.IS_WINDOWS and which is None:
        from .platforms.windows.launcher import app_command

        return app_command(name)
    which = which or shutil.which
    n = name.strip().lower().removeprefix("the ").removesuffix(" app").strip()
    for cand in APPS.get(n, APPS.get("the " + n, [])):
        if which(cand):
            return [cand]
    return None


def _shortcut(phrase: str) -> list[str]:
    keys = SHORTCUTS[phrase]
    if host.IS_MAC:
        from .platforms.macos.apps import shortcut

        return shortcut(phrase, keys)
    return keys


def open_target(target: str, browser: str = "") -> str:
    """Open an installed app or an http(s) address (used by the element engine's `open` tool). Returns its name.

    The target comes from a model, so nothing else is accepted: no files, no other URL schemes, no arguments."""
    t = target.strip()
    if re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I) and not re.match(r"^https?://", t, re.I):
        raise ValueError(f"only apps and http(s) addresses can be opened, not {t[:60]!r}")
    url = t if re.match(r"^https?://\S+$", t, re.I) else _url_for(t)
    site = _site(t) if not url else None
    cmd = None if url else _app_cmd(t)
    if cmd is None:
        url = url or (site[0] if site else None)
        if url is None:
            raise ValueError(f"no app called {t[:60]!r} is installed")
        if host.IS_MAC:
            from .platforms.macos.apps import url_command

            cmd = url_command(url, browser)
        else:
            cmd = [*browser.split(), url] if browser else ["xdg-open", url]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return url or t


def parse_fast(text: str, models: list | None = None, which: Callable[[str], str | None] | None = None) -> FastAction | None:
    """Clause -> FastAction, or None when the model is needed. Pure (no side effects)."""
    from .commands import classify_intent, parse_command

    raw = " ".join((text or "").split())
    if not raw or classify_intent(raw) == "guide" or parse_command(raw, models or []) is not None:
        return None
    t = normalize(raw)
    if t and host.IS_MAC and which is None:
        from .platforms.macos.quick import parse_mac

        fa = parse_mac(t, _LEAD.sub("", tidy(raw)))
        if fa is not None:
            return fa
    if not t or len(t.split()) > 9:
        return None
    # ---- search / play
    m = re.fullmatch(r"(?:search up|search|look up|find)(?: on)? (?P<site>[a-z .]+?) for (?P<q>.+)"
                     r"|(?:search up|search|look up|find)(?: for)? (?P<q2>.+?) (?:on|in) (?:the )?(?P<site2>[a-z .]+?)(?: app)?"
                     r"|(?:play|put on) (?P<q3>.+?) (?:on|in) (?:the )?(?P<site3>youtube|you tube|spotify)(?: app)?", t)
    if m:
        site = m.group("site") or m.group("site2") or m.group("site3")
        q = m.group("q") or m.group("q2") or m.group("q3")
        fa = search_in(site or "", q, bool(m.group("q3")), which)
        if fa is not None:
            return fa
        if site and _app_cmd(site, which):                # "search for milk in notes": not a web search
            return None
    m = re.fullmatch(r"(?:google|search up|search for|search the web for|search google for) (?P<q>.+)", t)
    if m and len(m.group("q").split()) <= 7:
        return FastAction(f"Searching for {m.group('q')}", "open",
                          [("url", "https://www.google.com/search?q=" + urllib.parse.quote_plus(m.group("q")))], True, open_ended=True)
    # ---- open / launch / go to
    m = re.fullmatch(r"(?:open|open up|launch|start|go to|goto|visit|bring up|pull up|take me to|navigate to)(?: the)? (?P<x>.+?)"
                     r"(?P<web> website| site| page| (?:in|on) (?:the |my )?browser)?(?P<app> app| application)?", t)
    if m:
        x = m.group("x").strip()
        url = _url_for(x)
        if url:
            return FastAction(f"Opening {x}", "open", [("url", url)], True)
        s = _site(x)
        cmd = None if m.group("web") and s else _app_cmd(x, which)
        if s and not cmd:                                  # the installed app wins, unless the browser was asked for
            return FastAction(f"Opening {x.title()}", "open", [("url", s[0])], True,
                              site=x.removeprefix("the ").strip())
        if x in ("new tab", "a new tab"):
            return FastAction("New tab", "key", [("keys", _shortcut("new tab"))])
        if cmd:
            return FastAction(f"Opening {x.title()}", "open", [("app", cmd)], True,
                              site=x.removeprefix("the ").strip() if s else "", app=_app_name(cmd))
        return None
    # ---- scrolling
    m = re.fullmatch(r"scroll (?P<d>down|up|left|right)(?: (?P<amt>a (?:little )?bit|a little|a lot|more|all the way|to the (?:top|bottom)))?"
                     r"|(?P<d2>scroll|page) (?P<e>down|up)", t)
    if m:
        d = m.group("d") or m.group("e")
        amt = m.group("amt") or ""
        clicks = 3
        if "bit" in amt or "little" in amt:
            clicks = 2
        elif "lot" in amt or "more" in amt:
            clicks = 8
        if "all the way" in amt or "top" in amt or "bottom" in amt:
            key = "Home" if d == "up" else "End"
            return FastAction(f"Scrolling {d}", "key", [("keys", [key])])
        if m.group("d2") == "page":
            return FastAction(f"Page {d}", "key", [("keys", ["Page_Down" if d == "down" else "Page_Up"])])
        return FastAction(f"Scrolling {d}", "scroll", [("scroll", (d, clicks))])
    if t in ("scroll to the top", "go to the top", "back to top", "top of the page"):
        return FastAction("Top of page", "key", [("keys", ["Home"])])
    if t in ("scroll to the bottom", "go to the bottom", "bottom of the page"):
        return FastAction("Bottom of page", "key", [("keys", ["End"])])
    # ---- keys
    m = re.fullmatch(r"(?:press|hit|tap|push)(?: the)? (?P<k>.+?)(?: key| button)?(?: (?P<n>twice|two times|three times))?", t)
    if m:
        k = m.group("k").strip()
        n = {"twice": 2, "two times": 2, "three times": 3}.get(m.group("n") or "", 1)
        if k in KEYS:
            return FastAction(f"Pressed {k}", "key", [("keys", KEYS[k])] * n)
        combo = re.fullmatch(r"((?:ctrl|control|alt|shift|super|cmd|command|option)(?:\s*(?:\+|plus|-)\s*|\s+))+([a-z0-9]|f\d{1,2}|enter|tab|delete|escape|"
                             r"left|right|up|down|home|end|space)", k)
        if combo:
            parts = [p for p in re.split(r"\s*(?:\+|plus|-)\s*|\s+", k) if p]
            parts = ["ctrl" if p == "control" else p for p in parts]
            return FastAction(f"Pressed {'+'.join(parts)}", "key", [("keys", parts)])
        return None
    if t in SHORTCUTS:
        return FastAction(t.capitalize(), "key", [("keys", _shortcut(t))])
    # ---- volume
    m = re.fullmatch(r"(?:turn (?:the )?(?:volume|sound) (?P<a>up|down)|(?:volume|sound) (?P<b>up|down)|turn it (?P<c>up|down)|"
                     r"(?P<lo>louder)|(?P<qu>quieter|softer))(?: a (?:bit|little)| a lot)?", t)
    if m:
        up = (m.group("a") or m.group("b") or m.group("c")) == "up" or bool(m.group("lo"))
        step = 20 if "a lot" in t else 10
        return FastAction(f"Volume {'up' if up else 'down'}", "volume", [("volume", f"{'+' if up else '-'}{step}%")])
    m = re.fullmatch(r"(?:set|change|put) (?:the )?(?:volume|sound) (?:to|at) (?P<v>\d{1,3})(?: ?%| percent)?", t)
    if m:
        v = max(0, min(150, int(m.group("v"))))
        return FastAction(f"Volume {v}%", "volume", [("volume", f"{v}%")])
    if t in ("mute", "mute the sound", "mute the volume", "mute audio", "mute it"):
        return FastAction("Muted", "volume", [("volume", "mute")])
    if t in ("unmute", "unmute the sound", "unmute audio", "unmute it"):
        return FastAction("Unmuted", "volume", [("volume", "unmute")])
    # ---- windows
    if t in ("maximize", "maximize this", "maximize the window", "maximize it", "make it bigger", "make this full size"):
        return FastAction("Maximized", "window", [("wmctrl", ["-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"])])
    if t in ("minimize", "minimize this", "minimize the window", "minimize it", "hide this window"):
        return FastAction("Minimized", "window", [("xdotool", ["getactivewindow", "windowminimize"])])
    m = re.fullmatch(r"(?:switch|go back|change) to (?P<w>[a-z0-9 ]{2,30})", t)
    if m:
        w = m.group("w").strip().removeprefix("the ").removesuffix(" app")
        if host.IS_MAC and which is None:                  # any installed app; everything else is for the model
            return FastAction(f"Switching to {w.title()}", "window", [("activate", w)],
                              site=w if _site(w) else "", app=_app_name(_app_cmd(w))) \
                if _app_cmd(w) else None
        if w in APPS or _site(w) is None and len(w.split()) == 1:
            return FastAction(f"Switching to {w.title()}", "window", [("activate", w)])
    return None


def parse_here(text: str, models: list | None = None) -> FastAction | None:
    """parse_fast for the running platform (its own app names and window tools)."""
    from .platforms import current

    fn = getattr(current(), "parse_fast", None)
    return fn(text, models) if fn is not None else parse_fast(text, models)


# --------------------------------------------------------------------------- execution

class FastExecutor:
    """Runs FastActions. Keyboard/mouse go through the InputController (OpenDive's cursor), the rest via tools."""

    def __init__(self, inp, browser: str = "", run: Callable[..., subprocess.CompletedProcess] | None = None,
                 popen: Callable[..., object] | None = None, active_window_rect: Callable[[], tuple] | None = None):
        self.inp = inp
        self.browser = browser
        self._run = run or (lambda args, **kw: subprocess.run(args, capture_output=True, text=True, timeout=3, **kw))
        self._popen = popen or (lambda args: subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                              start_new_session=True))
        self._active_rect = active_window_rect or self._xdotool_active_rect
        self.history: list[tuple[float, str]] = []
        self._said = ""                          # what a step found out, shown instead of the label

    def _xdotool_active_rect(self):
        if not shutil.which("xdotool"):
            return None
        try:
            out = self._run(["xdotool", "getactivewindow", "getwindowgeometry", "--shell"]).stdout
            v = dict(l.split("=", 1) for l in out.split() if "=" in l)
            return int(v["X"]), int(v["Y"]), int(v["WIDTH"]), int(v["HEIGHT"])
        except Exception:
            return None

    def _host_op(self, op: str, arg) -> bool:
        """Platform hook: True when the step was handled (macos/apps.py, windows/launcher.py)."""
        return False

    def execute(self, fa: FastAction) -> str:
        """Blocking (run it in a thread). Returns a short result; raises on failure."""
        t0 = time.monotonic()
        self._said = ""
        ev = getattr(self.inp, "cancel_event", None)
        if ev is not None:
            ev.clear()               # a new command: an earlier Stop must not abort it
        for op, arg in fa.steps:
            if self._host_op(op, arg):
                continue
            if op == "url":
                cmd = (self.browser.split() + [arg]) if self.browser else ["xdg-open", arg]
                self._popen(cmd)
            elif op == "app":
                self._popen(list(arg))
            elif op == "keys":
                self.inp.keypress(list(arg))
            elif op == "scroll":
                d, clicks = arg
                r = self._active_rect()
                if r:
                    x, y = r[0] + r[2] // 2, r[1] + r[3] // 2
                else:
                    x, y = self.inp.pointer()
                dy = {"down": 1, "up": -1}.get(d, 0) * clicks * 100
                dx = {"right": 1, "left": -1}.get(d, 0) * clicks * 100
                begin, end = getattr(self.inp, "task_begin", None), getattr(self.inp, "task_end", None)
                if begin:
                    begin()
                try:
                    self.inp.scroll(x, y, dx, dy)
                finally:
                    if end:
                        end()                # park OpenDive's cursor again
            elif op == "volume":
                self._volume(arg)
            elif op == "wmctrl":
                if not shutil.which("wmctrl"):
                    raise RuntimeError("wmctrl not installed (sudo apt install wmctrl)")
                self._run(["wmctrl", *arg])
            elif op == "xdotool":
                if not shutil.which("xdotool"):
                    raise RuntimeError("xdotool not installed")
                self._run(["xdotool", *arg])
            elif op == "activate":
                if not self._activate(arg):
                    cmd = _app_cmd(arg)
                    if not cmd:
                        raise RuntimeError(f"no window called {arg}")
                    self._popen(cmd)
            else:
                raise ValueError(f"unknown fast op {op}")
        ms = (time.monotonic() - t0) * 1000
        self.history.append((ms, fa.label))
        del self.history[:-50]
        log.info("fast-path: %s (%.0f ms)", fa.label, ms)
        return self._said or fa.label

    def _activate(self, name: str) -> bool:
        if not shutil.which("wmctrl"):
            return False
        try:
            out = self._run(["wmctrl", "-lx"]).stdout
        except Exception:
            return False
        for line in out.splitlines():
            parts = line.split(None, 4)
            if len(parts) >= 3 and (name in parts[2].lower() or (len(parts) > 4 and name in parts[4].lower())):
                self._run(["wmctrl", "-i", "-a", parts[0]])
                return True
        return False

    def _volume(self, arg: str) -> None:
        if shutil.which("pactl"):
            if arg in ("mute", "unmute"):
                self._run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if arg == "mute" else "0"])
            else:
                if arg.startswith("+"):
                    self._run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
                self._run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", arg])
            return
        if shutil.which("amixer"):
            a = {"mute": "mute", "unmute": "unmute"}.get(arg)
            if a is None:
                a = (arg[1:] + arg[0]) if arg[0] in "+-" else arg
            self._run(["amixer", "-q", "-D", "pulse", "sset", "Master", a])
            return
        raise RuntimeError("no volume tool (sudo apt install pulseaudio-utils)")
