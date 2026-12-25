"""Routines ("when I say start work, open Outlook and Slack") and reminders, kept in planner.json."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import secrets
import threading
from pathlib import Path

log = logging.getLogger("opendive.windows.planner")

DAYS = ("", "daily", "weekdays")
LATE_OK = dt.timedelta(minutes=10)               # a scheduled routine that is later than this is skipped (PC was off)


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def parse_time(s: str) -> str:
    """'9:05' -> '09:05'; '' when it is not a time."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", s or "")
    return f"{int(m[1]):02d}:{m[2]}" if m and int(m[1]) < 24 and int(m[2]) < 60 else ""


class Planner:
    def __init__(self, path: Path, on_change=None):
        self.path, self.on_change = path, on_change
        self._lock = threading.RLock()
        self.routines: list[dict] = []
        self.reminders: list[dict] = []
        self.notes: list[dict] = []              # what the user asked OpenDive to remember
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            self.routines = [r for r in d["routines"] if r["id"] and r["name"] and r["steps"]]
            self.reminders = [r for r in d["reminders"] if r["id"] and dt.datetime.fromisoformat(r["at"])]
            self.notes = [n for n in d.get("notes", []) if n["id"] and n["text"]]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("%s cannot be read (%s); a copy is kept", path, e)
            try:
                os.replace(path, path.with_suffix(".broken.json"))
            except OSError:
                pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"routines": self.routines, "reminders": self.reminders, "notes": self.notes}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.path)
        if self.on_change:
            self.on_change()

    # -- routines
    def save_routine(self, name: str, steps: str, at: str = "", days: str = "", rid: str = "",
                     now: dt.datetime | None = None) -> dict:
        name, steps = " ".join(name.split())[:60], " ".join(steps.split())[:2000]
        at = parse_time(at)
        days = days if days in DAYS else "daily"
        if not _norm(name) or not steps:
            raise ValueError("a routine needs a name and what to do")
        if _norm(steps) == _norm(name):
            raise ValueError("the routine would only start itself")
        if not at or not days:
            at = days = ""
        with self._lock:
            old = next((r for r in self.routines if r["id"] == rid or not rid and _norm(r["name"]) == _norm(name)), None)
            r = old or {"id": secrets.token_hex(4)}
            now = now or dt.datetime.now()
            r.update(name=name, steps=steps, at=at, days=days)
            # saved at 10:00 for 09:00: starts tomorrow
            r["last"] = now.date().isoformat() if at and now.strftime("%H:%M") >= at else ""
            if old is None:
                self.routines.append(r)
            self._save()
            return dict(r)

    def delete(self, item_id: str) -> bool:
        with self._lock:
            n = len(self.routines) + len(self.reminders) + len(self.notes)
            self.notes = [r for r in self.notes if r["id"] != item_id]
            self.routines = [r for r in self.routines if r["id"] != item_id]
            self.reminders = [r for r in self.reminders if r["id"] != item_id]
            gone = len(self.routines) + len(self.reminders) + len(self.notes) < n
            if gone:
                self._save()
            return gone

    def find(self, name: str) -> dict | None:
        """By id, by name, or as said: 'run my start work routine'."""
        t = _norm(name)
        short = re.sub(r"^(?:please |hey |ok |okay |opendive )*(?:(?:run|start|do|begin|launch) )?(?:(?:my|the) )?", "", t)
        short = re.sub(r"(?: routine)?(?: please| now)?$", "", short)
        with self._lock:
            for want in (t, short):
                for r in self.routines:
                    if want and (r["id"] == name or _norm(r["name"]) == want):
                        return dict(r)
        return None

    # -- reminders
    def add_reminder(self, text: str, at: dt.datetime, run: bool = False, timer: bool = False) -> dict:
        text = " ".join(text.split())[:500]
        if not text:
            raise ValueError("what should the reminder say?")
        with self._lock:
            r = {"id": secrets.token_hex(4), "text": text, "at": at.replace(microsecond=0).isoformat(), "run": bool(run)}
            if timer:
                r["timer"] = True
            self.reminders = sorted([*self.reminders, r], key=lambda x: x["at"])[:200]
            self._save()
            return dict(r)

    # -- memory
    def remember(self, text: str) -> dict:
        text = " ".join(text.split())[:300]
        if not text:
            raise ValueError("what should be remembered?")
        with self._lock:
            old = next((n for n in self.notes if _norm(n["text"]) == _norm(text)), None)
            if old is None:
                if len(self.notes) >= 100:
                    raise ValueError("the memory is full; delete something first")
                old = {"id": secrets.token_hex(4), "text": text}
                self.notes.append(old)
                self._save()
            return dict(old)

    # -- clock
    def due(self, now: dt.datetime | None = None) -> list[tuple[str, dict]]:
        """What has to happen now, each once: ("routine" | "reminder" | "late", item)."""
        now = now or dt.datetime.now()
        out: list[tuple[str, dict]] = []
        with self._lock:
            for r in list(self.reminders):
                at = dt.datetime.fromisoformat(r["at"])
                if at <= now:
                    self.reminders.remove(r)
                    out.append(("late" if r.get("run") and now - at > LATE_OK else "reminder", r))
            for r in self.routines:
                if not r.get("at") or r.get("last") == now.date().isoformat():
                    continue
                if r["days"] == "weekdays" and now.weekday() > 4:
                    continue
                at = dt.datetime.combine(now.date(), dt.time.fromisoformat(r["at"]))
                if at <= now:
                    r["last"] = now.date().isoformat()
                    out.append(("routine" if now - at <= LATE_OK else "late", dict(r)))
            if out:
                self._save()
        return out
