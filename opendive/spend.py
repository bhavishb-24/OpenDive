"""Daily spend cap (v0.4).

Today's spend is kept across sessions and app restarts in ~/.config/opendive/usage.json and resets at local
midnight. It is fed by the existing session CostMeter: every tick adds what the meter grew by since the last
tick, so nothing is billed twice and restarting the app keeps the day's total.

    daily_spend_cap_usd = 2.00   # 0 = off
    daily_token_cap = 2000000    # Gemini without configured prices (the meter counts tokens, not dollars)

States: "ok" -> "warn" (>= 80 %: one subtle bubble) -> "over" (>= 100 %: live session stopped, new tasks refused
until midnight or until the cap is raised).
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import host

log = logging.getLogger("opendive.spend")

WARN_AT = 0.80


def usage_path() -> Path:
    from .config import config_dir

    return config_dir() / "usage.json"


def today(now: _dt.datetime | None = None) -> str:
    return (now or _dt.datetime.now()).date().isoformat()        # local date: resets at local midnight


def read_usage(path: Path | None = None, day: str | None = None) -> dict:
    """{'date', 'usd', 'tokens'} for `day` (today); a file from another day counts as zero."""
    p = path or usage_path()
    day = day or today()
    try:
        d = json.loads(p.read_text())
        if d.get("date") == day:
            return {"date": day, "usd": float(d.get("usd", 0.0)), "tokens": int(d.get("tokens", 0))}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {"date": day, "usd": 0.0, "tokens": 0}


def write_usage(data: dict, path: Path | None = None) -> None:
    p = path or usage_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".usage-")
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, p)


@dataclass
class SpendStatus:
    state: str              # ok | warn | over | off
    fraction: float         # 0..1+ of the cap
    used_label: str         # "$1.62" or "1.6M tokens"
    cap_label: str

    @property
    def text(self) -> str:
        return f"{self.used_label} of {self.cap_label} today"


def status_for(usage: dict, cap_usd: float, cap_tokens: int, by_tokens: bool) -> SpendStatus:
    if by_tokens:
        cap, used = float(cap_tokens or 0), float(usage.get("tokens", 0))
        ul, cl = _tok(used), _tok(cap)
    else:
        cap, used = float(cap_usd or 0.0), float(usage.get("usd", 0.0))
        ul, cl = f"${used:.2f}", f"${cap:.2f}"
    if cap <= 0:
        return SpendStatus("off", 0.0, ul, "no cap")
    f = used / cap
    return SpendStatus("over" if f >= 1.0 else "warn" if f >= WARN_AT else "ok", f, ul, cl)


def _tok(n: float) -> str:
    return f"{n / 1e6:.1f}M tokens" if n >= 1e6 else f"{n / 1e3:.0f}k tokens"


class SpendTracker:
    """Adds the session meter's growth to today's total. Thread-safe; call tick() every few seconds."""

    def __init__(self, meter, cap_usd: float = 2.0, cap_tokens: int = 2_000_000, path: Path | None = None,
                 clock: Callable[[], _dt.datetime] | None = None, on_state: Callable[[SpendStatus], None] | None = None):
        self.meter = meter
        self.cap_usd, self.cap_tokens = float(cap_usd or 0.0), int(cap_tokens or 0)
        self.path = path
        self.clock = clock or _dt.datetime.now
        self.on_state = on_state
        self._lock = threading.Lock()
        self._seen_usd, self._seen_tok = self._meter_values()
        self._state = None
        self._warned_day = ""

    @property
    def by_tokens(self) -> bool:
        return bool(getattr(self.meter, "unpriced", False))

    def _meter_values(self) -> tuple[float, int]:
        m = self.meter
        tok = int(getattr(m, "input_tokens", 0) or 0) + int(getattr(m, "output_tokens", 0) or 0)
        try:
            usd = float(m.usd)
        except Exception:
            usd = 0.0
        return usd, tok

    def set_caps(self, cap_usd: float | None = None, cap_tokens: int | None = None) -> SpendStatus:
        with self._lock:
            if cap_usd is not None:
                self.cap_usd = float(cap_usd)
            if cap_tokens is not None:
                self.cap_tokens = int(cap_tokens)
        return self.tick()

    def status(self) -> SpendStatus:
        day = today(self.clock())
        return self._judge(read_usage(self.path, day))

    def _judge(self, usage: dict) -> SpendStatus:
        st = status_for(usage, self.cap_usd, self.cap_tokens, self.by_tokens)
        if self.by_tokens and usage.get("usd"):        # Windows: the model has no known price, but the voice does
            usd = status_for(usage, self.cap_usd, self.cap_tokens, False)
            return usd if usd.fraction > st.fraction else st
        return st

    def tick(self) -> SpendStatus:
        with self._lock:
            usd, tok = self._meter_values()
            d_usd, d_tok = max(0.0, usd - self._seen_usd), max(0, tok - self._seen_tok)
            self._seen_usd, self._seen_tok = usd, tok
            day = today(self.clock())
            u = read_usage(self.path, day)            # re-read: the settings app may have reset it
            if d_usd or d_tok:
                u["usd"] = round(u["usd"] + d_usd, 6)
                u["tokens"] = u["tokens"] + d_tok
                try:
                    write_usage(u, self.path)
                except OSError as e:
                    log.warning("could not save daily usage: %s", e)
            st = self._judge(u)
            changed = st.state != self._state
            self._state = st.state
            if st.state == "warn" and self._warned_day == day:
                changed = False                       # one warning per day, not one per restart of the state machine
            if st.state == "warn":
                self._warned_day = day
        if changed and self.on_state is not None:
            try:
                self.on_state(st)
            except Exception:
                log.exception("spend state callback failed")
        return st

    def blocked(self) -> bool:
        return self.status().state == "over"

    def refusal(self) -> str:
        st = self.status()
        where = "the OpenDive window, under Cost" if host.IS_WINDOWS else "Settings → General"
        return f"Daily cap reached ({st.used_label} of {st.cap_label}). Paused until midnight - raise it in {where}."
