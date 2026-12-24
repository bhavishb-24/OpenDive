"""Tiny interface between the async back end and whatever UI is attached.

The GTK overlay implements it (thread-safe, marshals onto the GTK main loop with
GLib.idle_add). Tests and headless/--text runs use ConsoleUi or NullUi.
"""
from __future__ import annotations

import logging
import sys

log = logging.getLogger("opendive.ui")

# Pill states (as in Skydive): Listening, Thinking, Working…, Paused
LISTENING, THINKING, WORKING, PAUSED, CONNECTING, CONFIRM = (
    "Listening", "Thinking", "Working…", "Paused", "Connecting…", "Confirm?")
RECORDING = "Recording…"          # v0.4 teach mode ("watch me")
READY = "Ready"          # connected, microphone closed (tap to talk, text mode)


class NullUi:
    def set_status(self, status: str) -> None: ...
    def set_cost(self, label: str) -> None: ...
    def agent_cursor(self, x: int, y: int) -> None: ...
    def action_pulse(self, kind: str, x: int, y: int) -> None: ...
    def ask_confirmation(self, summary: str | None) -> None: ...
    def toast(self, text: str) -> None: ...
    def caption(self, who: str, text: str) -> None: ...
    def redraw(self) -> None: ...
    def set_level(self, level: float) -> None: ...  # mic level 0..1 for the orb
    # v0.2
    def reply(self, text: str, final: bool = True) -> None: ...   # silent assistant reply bubble (Skydive-style)
    def set_model(self, label: str) -> None: ...                  # current model/speed (cost pill tooltip)
    def set_overlay_hidden(self, hidden: bool) -> None: ...       # hide the cluster (e.g. during calibration)
    # v0.3
    def task_cursor(self, on: bool) -> None: ...                  # OpenDive's own cursor fades in/out with tasks
    # v0.4
    def set_plan(self, plan) -> None: ...                         # live checklist under the pill (plan.Plan | None)
    def open_palette(self) -> None: ...                           # command palette (typed box)
    def set_sticky_status(self, status: str | None) -> None: ...  # e.g. "Recording…" wins over Listening/Working

    def exclusion_rects(self) -> list[tuple[float, float, float, float]]:
        """Screen rects covered by OpenDive's own UI (excluded from element detection)."""
        return []


class ConsoleUi(NullUi):
    def __init__(self, stream=None):
        self.stream = stream or sys.stderr
        self._last = None

    def set_status(self, status):
        if status != self._last:
            print(f"[opendive] {status}", file=self.stream, flush=True)
            self._last = status

    def ask_confirmation(self, summary):
        if summary:
            print(f"[opendive] CONFIRM: {summary}  (type yes / no)", file=self.stream, flush=True)

    def toast(self, text):
        print(f"[opendive] {text}", file=self.stream, flush=True)

    def caption(self, who, text):
        print(f"[{who}] {text}", file=self.stream, flush=True)

    def reply(self, text, final=True):
        if final and text:
            print(f"[opendive] {text}", file=self.stream, flush=True)


class RecordingUi(NullUi):
    """For tests."""

    def __init__(self):
        self.calls: list[tuple] = []

    def __getattribute__(self, name):
        if name in ("set_status", "set_cost", "agent_cursor", "action_pulse", "ask_confirmation", "toast", "caption",
                    "reply", "set_model", "set_overlay_hidden", "task_cursor", "set_plan",
                    "set_sticky_status"):
            calls = object.__getattribute__(self, "calls")
            return lambda *a: calls.append((name, *a))
        return object.__getattribute__(self, name)
