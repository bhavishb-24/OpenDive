"""Timers and reminders. Reading the words is plain Python; reminders go into Apple's Reminders app."""
from __future__ import annotations

import datetime as dt
import logging
import re
import subprocess
import threading
import time

from ...fastpath import FastAction, NeedsModel

log = logging.getLogger("opendive.macos.later")

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
         "eighteen nineteen").split()
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90}
_NUM = r"(?:\d+(?:\.\d+)?|an?|" + "|".join([*_TENS, *sorted(_ONES, key=len, reverse=True)]) + r")(?:[ -](?:" + "|".join(_ONES[1:10]) + r")\b)?"
_UNIT = r"(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)"
_SPAN = rf"(?:half an hour|(?:{_NUM}[ -]?{_UNIT})(?: and a half)?(?:(?:,| and|)\s*{_NUM} {_UNIT})*)"
_DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_CLOCK = r"(?:noon|midnight|(?P<h>\d{1,2}|" + "|".join(_ONES[1:13]) + r")(?::(?P<m>\d\d)| (?P<w>thirty|fifteen|forty[ -]five))?(?: ?o'?clock)?\s*(?P<ap>[ap]\.?m\b\.?)?)"
_DAY = r"(?:today|tonight|tomorrow(?: (?:morning|afternoon|evening|night))?|this (?:morning|afternoon|evening)|(?:on |this )?(?:" + "|".join(_DAYS) + r"))"
_WHEN = re.compile(rf"\b(?:(?P<day>{_DAY})(?:,? (?:at|by) (?P<c1>{_CLOCK}))?|(?:at|by) (?P<c2>{_CLOCK.replace('?P<h>', '?:').replace('?P<m>', '?:').replace('?P<w>', '?:').replace('?P<ap>', '?:')})"
                   rf"(?:,? (?P<day2>{_DAY}))?|in (?P<span>{_SPAN}))(?=$|[\s,.!?])", re.I)
# dates and repeats this does not understand: better the model than a wrong day
_OTHER_DATES = re.compile(r"\b(?:every|each|daily|weekly|monthly|next|weekend|noonish|in (?:a |an |\w+ )?(?:days?|weeks?|months?|years?)|"
                          r"on the \d+\w*|(?:january|february|april|june|july|august|september|october|november|december) \d|"
                          r"(?:march|may) \d|when i)\b", re.I)


def number(word: str) -> float:
    w = word.lower().replace("-", " ").split()
    if w[0][0].isdigit():
        return float(w[0])
    return sum(1 if x in ("a", "an") else _TENS.get(x) or _ONES.index(x) for x in w)


def seconds(span: str) -> int:
    s = span.lower()
    if s == "half an hour":
        return 1800
    total = unit = 0.0
    for n, u in re.findall(rf"({_NUM})[ -]?({_UNIT})", s):
        unit = {"h": 3600, "m": 60, "s": 1}[u[0]]
        total += number(n) * unit
    if "and a half" in s:
        total += unit / 2
    return int(total)


def spoken(secs: float) -> str:
    s = max(1, round(secs))
    parts = [(s // 3600, "hour"), (s % 3600 // 60, "minute"), (s % 60 if s < 600 else 0, "second")]
    return " ".join(f"{n} {u}{'s' if n != 1 else ''}" for n, u in parts if n) or "a moment"


def parse_later(words: str) -> FastAction | None:
    t = words.strip().rstrip(".!?")
    m = re.fullmatch(rf"(?:set|start|give me|make)(?: me)?(?: up)? (?:a |an |the )?(?:timer (?:for|of) (?P<a>{_SPAN})|(?P<b>{_SPAN}) timer)"
                     rf"(?: (?:for|called|named) (?:the |my )?(?P<x>.+))?|timer (?:for )?(?P<c>{_SPAN})", t, re.I)
    if m:
        secs = seconds(m["a"] or m["b"] or m["c"])
        return FastAction("Timer set", "later", [("timer", (secs, m["x"] or ""))], open_ended=True) if 0 < secs <= 86400 else None
    if re.fullmatch(r"(?:cancel|stop|delete|turn off) (?:the |my |all (?:the |my )?)?timers?", t, re.I):
        return FastAction("Timer cancelled", "later", [("timer_off", None)])
    if re.fullmatch(r"how (?:much time|long) (?:is |do i have )?(?:left|to go)(?: on (?:the|my) timer)?|(?:check|show) (?:the|my) timer", t, re.I):
        return FastAction("Timer", "later", [("timer_left", None)])
    m = re.fullmatch(r"(?:remind me|set (?:a |me a )?reminder)(?P<x> .+)", t, re.I)
    if m:
        got = split_reminder(m["x"].strip(), dt.datetime.now())
        return FastAction("Reminder set", "later", [("reminder", got)], open_ended=True) if got else None
    return None


def split_reminder(rest: str, now: dt.datetime) -> tuple[str, dt.datetime | None] | None:
    """'to call mom at 5' / 'at 5 to call mom' -> ('call mom', when). None: words about time it is not sure of."""
    if _OTHER_DATES.search(rest):
        return None
    found = list(_WHEN.finditer(rest))
    # the time stands at the very start or the very end; anything else belongs to what to remember
    hit = next((m for m in found if m.start() == 0 or not rest[m.end():].strip(" ,.")), None)
    if hit is None and found:
        return None
    what = (rest[:hit.start()] + " " + rest[hit.end():]) if hit else rest
    what = re.sub(r"^[\s,]*(?:to|that|about|for)\s+", "", " ".join(what.split()), flags=re.I).strip(" ,.")
    if not what or _WHEN.search(what):
        return None
    return what, when(hit, now) if hit else None


def when(m: re.Match, now: dt.datetime) -> dt.datetime:
    if m["span"]:
        return (now + dt.timedelta(seconds=seconds(m["span"]))).replace(microsecond=0)
    day = (m["day"] or m["day2"] or "").lower().removeprefix("on ")
    part = next((p for p in ("morning", "afternoon", "evening", "night") if p in day), "")
    date = now.date()
    if day.startswith("tomorrow"):
        date += dt.timedelta(days=1)
    name = next((d for d in _DAYS if day.endswith(d)), "")
    if name:
        date += dt.timedelta(days=(_DAYS.index(name) - date.weekday()) % 7 or 7)
    c = re.fullmatch(_CLOCK, m["c1"] or m["c2"] or "", re.I)
    if c is None:                                       # "tomorrow", "tonight"
        h, mi = {"morning": 9, "afternoon": 14, "evening": 18, "night": 20}.get(part, 9), 0
        if day == "today":
            return (now + dt.timedelta(hours=1)).replace(second=0, microsecond=0)
    elif c["h"] is None:
        h, mi = (12, 0) if c.group().lower().startswith("noon") else (0, 0)
        if h == 0 and not name:
            date += dt.timedelta(days=1)                # midnight is the end of that day
    else:
        h = int(number(c["h"]))
        mi = int(c["m"] or {"thirty": 30, "fifteen": 15, "": 0}.get((c["w"] or "").lower(), 45))
        ap = (c["ap"] or "").lower()[:1]
        if ap:
            h = h % 12 + (12 if ap == "p" else 0)
        elif h <= 12:
            late = part in ("afternoon", "evening", "night") and h != 12
            h = h % 12 + 12 if late or (h < 7 or h == 12) and part != "morning" else h     # nobody means 5 in the morning
            if not day and h < 12 and now >= dt.datetime.combine(date, dt.time(h, mi)):
                h += 12                                 # "at 9", said at noon
    at = dt.datetime.combine(date, dt.time(h % 24, mi))
    return at + dt.timedelta(days=1) if at <= now and not name and not day.startswith("tomorrow") else at


def day_words(at: dt.datetime, now: dt.datetime) -> str:
    from .quick import clock

    days = (at.date() - now.date()).days
    return f"{'today' if days == 0 else 'tomorrow' if days == 1 else at.strftime('%A')} at {clock(at)}"


class Timers:
    """macOS delivers the timer, even if OpenDive is closed by then. Without notifications OpenDive does it itself."""

    def __init__(self, notifier=None, toast=lambda text: None, ring=None):
        self.notifier, self.toast = notifier, toast
        self.ring = ring or (lambda: subprocess.Popen(["afplay", "/System/Library/Sounds/Glass.aiff"]))
        self.running: list[tuple[float, str, threading.Timer | None]] = []
        self._n = int(time.time())

    def _live(self) -> list:
        self.running = [r for r in self.running if r[0] > time.time()]
        return self.running

    def start(self, secs: int, name: str) -> str:
        self._n += 1
        tag, words = f"timer-{self._n}", f"your {spoken(secs)} timer is done" + (f": {name}" if name else "")
        at = time.time() + secs

        def here():
            local = threading.Timer(max(0.0, at - time.time()), lambda: (self.toast(words), self.ring()))
            local.daemon = True
            local.start()
            self.running = [(a, g, local if g == tag else t) for a, g, t in self.running]
        self._live().append((at, tag, None))
        if self.notifier is None:
            here()
        else:
            self.notifier.send("Timer", words, tag, here, secs)
        return f"{spoken(secs)} timer set" + (f" for {name}" if name else "")

    def cancel(self) -> str:
        live, self.running = self._live(), []
        for _, tag, local in live:
            if local is not None:
                local.cancel()
            elif self.notifier is not None:
                self.notifier.clear(tag)
        return "no timer is running" if not live else "timer cancelled" if len(live) == 1 else f"cancelled {len(live)} timers"

    def left(self) -> str:
        live = sorted(r[0] for r in self._live())
        return " and ".join(f"{spoken(a - time.time())} left" for a in live) if live else "no timer is running"


def add_reminder(what: str, at: dt.datetime | None) -> str:
    from .permissions import wait_for

    if not may_ask("NSRemindersFullAccessUsageDescription"):
        raise NeedsModel("not running as the app")
    import EventKit as EK
    from Foundation import NSDateComponents

    store = EK.EKEventStore.alloc().init()
    if not wait_for(lambda done: store.requestFullAccessToRemindersWithCompletion_(lambda ok, err: done(ok))):
        return "i can't add reminders yet. turn on opendive under privacy, reminders in system settings"
    r = EK.EKReminder.reminderWithEventStore_(store)
    r.setTitle_(what[0].upper() + what[1:])
    r.setCalendar_(store.defaultCalendarForNewReminders())
    if at is not None:
        c = NSDateComponents.alloc().init()
        for part, n in (("Year", at.year), ("Month", at.month), ("Day", at.day), ("Hour", at.hour), ("Minute", at.minute)):
            getattr(c, f"set{part}_")(n)
        r.setDueDateComponents_(c)
        from Foundation import NSDate

        r.addAlarm_(EK.EKAlarm.alarmWithAbsoluteDate_(NSDate.dateWithTimeIntervalSince1970_(at.timestamp())))
    ok, err = store.saveReminder_commit_error_(r, True, None)
    if not ok:
        raise RuntimeError(f"Reminders said no: {err}")
    return f"okay, i'll remind you to {what} {day_words(at, dt.datetime.now())}" if at else f'added "{what}" to your reminders'


def may_ask(key: str) -> bool:
    """macOS ends a program that asks for private data without saying why; only the app has those words."""
    from Foundation import NSBundle

    return NSBundle.mainBundle().objectForInfoDictionaryKey_(key) is not None
