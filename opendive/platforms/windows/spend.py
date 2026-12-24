"""What OpenDive cost per day (its own estimate), and the daily limit."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("opendive.windows.spend")


class Spend:
    def __init__(self, path: Path):
        self.path = path
        self.days: dict[str, float] = {}
        self._seen = 0.0                           # the session meter when we last looked
        self._dirty = False
        try:
            self.days = {str(k): max(0.0, float(v)) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError) as e:
            log.warning("cost history cannot be read: %s", e)

    def meter(self, usd: float, today: dt.date | None = None) -> None:
        """usd: the running total of this program run."""
        new = usd - self._seen
        self._seen = usd
        if new > 0:
            k = (today or dt.date.today()).isoformat()
            self.days[k] = self.days.get(k, 0.0) + new
            self._dirty = True

    def today(self, today: dt.date | None = None) -> float:
        return self.days.get((today or dt.date.today()).isoformat(), 0.0)

    def month(self, today: dt.date | None = None) -> float:
        m = (today or dt.date.today()).isoformat()[:7]
        return sum(v for k, v in self.days.items() if k.startswith(m))

    def save(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        tmp = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(dict(sorted(self.days.items())[-400:])), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("cost history cannot be saved: %s", e)
