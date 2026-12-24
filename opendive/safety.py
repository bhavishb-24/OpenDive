"""Control: stop words and the (rarely used) yes/no gate.

Per the project owner's choice, OpenDive does NOT pause before sending, paying or deleting.
The user's controls are the Stop button, Esc twice, the start/stop hotkey and spoken "stop"/"cancel".
The only remaining gate is OpenAI's own `pending_safety_checks` on a computer_call (the API's
prompt-injection guard); `api_safety_checks = "acknowledge"` in config.toml turns that off too.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|confirm(ed)?|go ahead|do it|send it|approved?|ok(ay)?|proceed|affirmative)\b", re.I)
_NO = re.compile(r"\b(no|nope|don'?t|do not|cancel|stop|wait|hold on|deny|denied|abort|never ?mind)\b", re.I)
_STOP = re.compile(r"\b(stop|cancel|abort|halt|never ?mind|that'?s enough|quit it)\b", re.I)

def parse_confirmation(text: str) -> bool | None:
    """'yes, send it' -> True; 'no wait' -> False; unrelated -> None. 'No' wins ties."""
    t = (text or "").strip()
    if not t:
        return None
    if _NO.search(t):
        return False
    if _YES.search(t):
        return True
    return None


def is_stop_command(text: str) -> bool:
    t = (text or "").strip().lower()
    return bool(t) and len(t) <= 40 and bool(_STOP.search(t))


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
        verdict = parse_confirmation(text)
        if verdict is None:
            return False
        return self.answer(verdict)
