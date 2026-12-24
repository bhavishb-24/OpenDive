"""Control: stop words and the (rarely used) yes/no gate.

Per the project owner's choice, OpenDive does NOT pause before paying or deleting, nor before sending on Linux.
On a Mac it shows a text or email and waits for a yes (Risk "send"): only a plain yes counts, "yes but ..." does not.
The user's controls are the Stop button, Esc twice, the start/stop hotkey and spoken "stop"/"cancel".
The only other gate is OpenAI's own `pending_safety_checks` on a computer_call (the API's
prompt-injection guard); `api_safety_checks = "acknowledge"` in config.toml turns that off too.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|confirm(ed)?|go ahead|do it|send it|approved?|ok(ay)?|proceed|affirmative)\b", re.I)
_NO = re.compile(r"\b(no|nope|don'?t|do not|cancel|stop|wait|hold on|deny|denied|abort|never ?mind)\b", re.I)
_PLAIN_YES = re.compile(r"(?:(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|do it|send it|send|confirm|perfect|looks good|now|to (?:him|her|them))"
                        r"[\s,.!]*)+", re.I)
_STOP = re.compile(r"\b(stop|cancel|abort|halt|never ?mind|that'?s enough|quit it)\b", re.I)

other_answer = None        # Windows: yes / no in more languages, see platforms/windows/speech.py: text -> True | False | None
other_stop = None          # ... and stop: text -> bool


def _elsewhere(t: str) -> bool | None:
    return other_answer(t) if other_answer is not None else None


def parse_confirmation(text: str) -> bool | None:
    """'yes, send it' -> True; 'no wait' -> False; unrelated -> None. 'No' wins ties."""
    t = (text or "").strip()
    if not t:
        return None
    other = _elsewhere(t)
    if _NO.search(t) or other is False:
        return False
    if _YES.search(t) or other:
        return True
    return None


def parse_send_ok(text: str) -> bool | None:
    """Stricter than parse_confirmation: 'yes but say i'm late' and 'send it to dad' are not a yes to what is shown."""
    t = (text or "").strip()
    other = _elsewhere(t)
    if _NO.search(t) or other is False:
        return False
    return True if _PLAIN_YES.fullmatch(t) or other else None


def is_stop_command(text: str, whole: bool = True) -> bool:
    """whole: the text is a finished sentence; other languages are only looked at then."""
    t = (text or "").strip().lower()
    return bool(t) and len(t) <= 40 and bool(_STOP.search(t) or whole and other_stop is not None and other_stop(t))


@dataclass
class Risk:
    category: str
    summary: str


class ConfirmationGate:
    """One pending question at a time. answer() may be called from any thread via the loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None):
        self._loop = loop
        self._fut: asyncio.Future | None = None
        self.pending: Risk | None = None
        self.answered_at = 0.0  # monotonic time of the last answer
        self.epoch = 0          # increments per question, so callers can reset their answer buffers

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def waiting(self) -> bool:
        return self._fut is not None and not self._fut.done()

    async def ask(self, risk: Risk, timeout: float = 90.0) -> bool:
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._fut = loop.create_future()
        self.pending = risk
        self.epoch += 1
        try:
            return bool(await asyncio.wait_for(self._fut, timeout))
        except asyncio.TimeoutError:
            return False
        finally:
            self.answered_at = time.monotonic()
            self.pending = None
            self._fut = None

    def answer(self, approved: bool) -> bool:
        """Resolve the pending question. Thread-safe. Returns True if something was waiting."""
        fut, loop = self._fut, self._loop
        if fut is None or loop is None or fut.done():
            return False

        def _set():
            if not fut.done():
                fut.set_result(approved)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _set()
        else:
            loop.call_soon_threadsafe(_set)
        return True

    def offer_text(self, text: str) -> bool:
        """Feed user speech/typing. Returns True if it answered the pending question."""
        if not self.waiting:
            return False
        send = self.pending is not None and self.pending.category == "send"
        verdict = parse_send_ok(text) if send else parse_confirmation(text)
        if verdict is None:
            return False
        return self.answer(verdict)
