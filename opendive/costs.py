"""Session cost meter shown in the second pill ("Session cost · $0.42").

GPT-Live (developers.openai.com/api/docs/pricing, Dec 2026): gpt-live-1.2 $0.05/min active audio,
+$0.02/min while video is shared, $0.02/min standby. Usage events are cumulative snapshots.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class CostMeter:
    audio_per_min: float = 0.05
    video_per_min: float = 0.02
    standby_per_min: float = 0.02
    in_per_m: float = 1.00
    cached_in_per_m: float = 0.05
    out_per_m: float = 5.00
    fast_multiplier: float = 1.0

    def __post_init__(self):
        self._lock = threading.Lock()
        self.live_seconds = 0.0
        self.live_active = None
        self.live_paused = None
        self.video_seconds = 0.0
        self._video_since = None
        self.input_tokens = 0
        self.cached_tokens = 0
        self.output_tokens = 0
        self.cache_write_tokens = 0
        self.extra_usd = 0.0                # priced per call or minute: transcription, web search
        self._frozen_backend = 0.0          # USD of tokens billed at earlier (model) prices
        self._tok_base = (0, 0, 0, 0)       # token counters when the current prices took effect

    unpriced: bool = False          # v0.3 Gemini without configured prices: show tokens instead of dollars

    @classmethod
    def from_config(cls, cfg, provider: str = "openai") -> "CostMeter":
        from .config import action_prices

        if provider == "gemini":
            pin, pout = getattr(cfg, "price_gemini_in_per_m", 0.0), getattr(cfg, "price_gemini_out_per_m", 0.0)
            return cls(0.0, 0.0, 0.0, pin, pin, pout, 1.0, unpriced=not (pin or pout))
        if provider != "openai":                       # Windows: another company clicks, OpenAI may still do the talking
            from .platforms.windows.voices import live_prices
            from .platforms.windows.providers import prices

            p = prices(cfg)
            return cls(*live_prices(cfg), *(p or (0.0, 0.0, 0.0)), 1.0, unpriced=p is None)
        pin, pcached, pout = action_prices(cfg)
        return cls(cfg.price_live_audio_per_min, cfg.price_live_video_per_min, cfg.price_live_standby_per_min,
                   pin, pcached, pout, 2.0 if cfg.fast_service_tier else 1.0)

    def _backend_since_base(self) -> float:
        from .config import CACHE_WRITE_MULTIPLIER

        i0, c0, o0, w0 = self._tok_base
        inp, cached, out, writes = (self.input_tokens - i0, self.cached_tokens - c0, self.output_tokens - o0,
                                    self.cache_write_tokens - w0)
        uncached = max(0, inp - cached)
        extra_write = writes * self.in_per_m * (CACHE_WRITE_MULTIPLIER - 1.0)   # writes cost 1.25x, not 1x
        return (uncached * self.in_per_m + cached * self.cached_in_per_m + out * self.out_per_m
                + extra_write) / 1e6 * self.fast_multiplier

    def set_prices(self, in_per_m: float, cached_in_per_m: float, out_per_m: float) -> None:
        """Switch action-model prices (in-app model switch); tokens so far keep their old prices."""
        with self._lock:
            if (in_per_m, cached_in_per_m, out_per_m) == (self.in_per_m, self.cached_in_per_m, self.out_per_m):
                return
            self._frozen_backend += self._backend_since_base()
            self._tok_base = (self.input_tokens, self.cached_tokens, self.output_tokens, self.cache_write_tokens)
            self.in_per_m, self.cached_in_per_m, self.out_per_m = in_per_m, cached_in_per_m, out_per_m

    def set_live_seconds(self, seconds: float, active: float | None = None, paused: float | None = None) -> None:
        """GPT-Live usage events are cumulative snapshots: replace, never add."""
        with self._lock:
            self.live_seconds = max(self.live_seconds, float(seconds))
            if active is not None:
                self.live_active = float(active)
            if paused is not None:
                self.live_paused = float(paused)

    def add_extra(self, usd: float) -> None:
        with self._lock:
            self.extra_usd += usd

    def video_on(self, on: bool) -> None:
        with self._lock:
            now = time.monotonic()
            if on and self._video_since is None:
                self._video_since = now
            elif not on and self._video_since is not None:
                self.video_seconds += now - self._video_since
                self._video_since = None

    def add_usage(self, usage: dict | None) -> None:
        if not usage:
            return
        details = usage.get("input_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)
        writes = int(details.get("cache_write_tokens") or 0)     # reported "when available" (prompt-caching guide)
        with self._lock:
            self.input_tokens += int(usage.get("input_tokens") or 0)
            self.cached_tokens += cached
            self.cache_write_tokens += writes
            self.output_tokens += int(usage.get("output_tokens") or 0)

    @property
    def usd(self) -> float:
        with self._lock:
            backend = self._frozen_backend + self._backend_since_base()
            if self.live_active is not None and self.live_paused is not None:
                live = self.live_active / 60 * self.audio_per_min + self.live_paused / 60 * self.standby_per_min
            else:
                live = self.live_seconds / 60.0 * self.audio_per_min
            vid = self.video_seconds + ((time.monotonic() - self._video_since) if self._video_since else 0.0)
            return backend + live + vid / 60.0 * self.video_per_min + self.extra_usd

    def label(self) -> str:
        if self.unpriced:
            with self._lock:
                tok = self.input_tokens + self.output_tokens
            return f"Session · {tok / 1000:.1f}k tokens" + (f" + ${self.usd:.2f} for the voice" if not self.in_per_m and self.usd >= 0.005 else "")
        return f"Session cost · ${self.usd:.2f}"
