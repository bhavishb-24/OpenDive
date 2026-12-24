"""Backup voice: this Mac turns speech into text itself when the AI's live voice is out of free requests or offline.

Only on-device recognition is used, so no sound leaves the Mac. Quick commands need nothing else; bigger tasks still go
to the action model, which has its own limit."""
from __future__ import annotations

import asyncio
import logging
import time

from ... import bus
from ...live import LiveSession
from ...safety import is_stop_command

log = logging.getLogger("opendive.macos.voice")
PAUSE_S = 1.0                 # this much silence ends a request


def is_lost(err: BaseException | None) -> bool:
    """Is this about a used-up limit or no connection, where the backup helps? (A wrong key is not.)"""
    while err is not None:
        low = str(err).lower()
        if "quota" in low or "resource_exhausted" in low or getattr(err, "code", None) == 429 or \
                isinstance(err, (ConnectionError, TimeoutError)) or type(err).__name__ == "gaierror":
            return True
        err = err.__cause__
    return False


class Recognizer:
    """Microphone -> partial texts. heard(text) and failed(words) are called from any thread."""

    def __init__(self, heard, failed, level):
        self.heard, self.failed, self.level = heard, failed, level
        self.engine = self.request = self.task = None
        self._turn, self._errors = 0, []

    def start(self) -> str:
        """'' when it listens, else what to tell the user. Blocks while macOS asks for permission."""
        import AVFoundation as AV
        import Speech as S

        from .later import may_ask
        from .permissions import wait_for

        if not may_ask("NSSpeechRecognitionUsageDescription"):
            return "the backup voice only works in the opendive app"
        if not wait_for(lambda done: S.SFSpeechRecognizer.requestAuthorization_(lambda status: done(status == 3))):
            return "to talk to me without the ai's voice, allow speech recognition under privacy in system settings"
        self.rec = S.SFSpeechRecognizer.alloc().init()
        if self.rec is None or not self.rec.supportsOnDeviceRecognition():
            return "this mac can't understand your language on its own"
        self.S = S
        self.engine = AV.AVAudioEngine.alloc().init()
        mic = self.engine.inputNode()

        def sound(buf, at):
            req = self.request
            if req is not None:
                req.appendAudioPCMBuffer_(buf)
            try:
                n = min(256, int(buf.frameLength()))
                part = buf.floatChannelData()[0].as_tuple(n)
                self.level((sum(x * x for x in part) / max(1, n)) ** 0.5)
            except Exception:                            # only moves the orb
                pass
        self.next()
        mic.installTapOnBus_bufferSize_format_block_(0, 2048, mic.outputFormatForBus_(0), sound)
        self.engine.prepare()
        ok, err = self.engine.startAndReturnError_(None)
        if not ok:
            log.error("microphone: %s", err)
            self.stop()
            return "i couldn't open the microphone"
        return ""

    def next(self) -> None:
        """Forget what was said and listen for the next request."""
        self._turn += 1
        turn, old = self._turn, self.task
        req = self.S.SFSpeechAudioBufferRecognitionRequest.alloc().init()
        req.setRequiresOnDeviceRecognition_(True)
        req.setShouldReportPartialResults_(True)

        def result(res, err):
            if turn != self._turn:
                return
            if res is not None:
                self.heard(str(res.bestTranscription().formattedString()))
            elif err is not None:                        # also "no speech detected" after a long silence
                now = time.monotonic()
                self._errors = [t for t in self._errors if now - t < 10] + [now]
                if len(self._errors) > 4:
                    log.error("speech recognition: %s", err)
                    self._turn += 1
                    self.failed("i can't hear you here. turn on dictation under keyboard in system settings")
                else:
                    self.next()
        self.request = req
        self.task = self.rec.recognitionTaskWithRequest_resultHandler_(req, result)
        if old is not None:
            old.cancel()

    def stop(self) -> None:
        self._turn += 1
        req, self.request = self.request, None
        if self.engine is not None:
            self.engine.inputNode().removeTapOnBus_(0)
            self.engine.stop()
        if req is not None:
            req.endAudio()
        if self.task is not None:
            self.task.cancel()


class LocalVoiceSession(LiveSession):
    """A voice session without a voice model: a finished sentence goes straight to the request queue."""

    def __init__(self, cfg, engine, capture, ui=None, runner=None, recognizer=Recognizer):
        super().__init__(cfg, engine, capture, ui, runner=runner)
        self._ear = recognizer(lambda t: self._on_loop(self._heard, t), lambda t: self._on_loop(self._failed, t), self.ui.set_level)
        self._said, self._end_timer = "", None

    def _on_loop(self, fn, *a) -> None:
        if not self.closed.is_set():
            self.loop.call_soon_threadsafe(fn, *a)

    async def connect(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.engine.gate.bind(self.loop)
        self.ui.set_status(bus.CONNECTING)
        problem = await asyncio.to_thread(self._ear.start)
        if problem:
            raise RuntimeError(problem)
        self.started.set()
        self._governor = asyncio.ensure_future(self._auto_off())
        self.ui.set_status(bus.LISTENING)

    async def _auto_off(self) -> None:
        while not self.closed.is_set():
            await asyncio.sleep(0.5)
            if self.engine.busy or self.engine.gate.waiting:
                self._last_activity = time.monotonic()
            if 0 < self.cfg.live_auto_off_s < time.monotonic() - self._last_activity and self.on_idle is not None:
                self.ui.toast("Stopped listening (nothing said for a while)")
                self.on_idle()
                return

    def _heard(self, text: str) -> None:
        """Everything said since the last request, again and again while it grows."""
        if self.paused or not text.strip() or text == self._said:
            return
        self._said, self._last_activity = text, time.monotonic()
        busy = self.engine.busy or (self.voice is not None and self.voice.runner.busy)
        if busy and not self.engine.gate.waiting and is_stop_command(text):
            self._reset()
            self.stop_task(spoken=True)
            return
        self._schedule(self._finish, "_end_timer", PAUSE_S)

    def _reset(self) -> None:
        if self._end_timer is not None:
            self._end_timer.cancel()
        self._said = ""
        self._ear.next()

    def _finish(self) -> None:
        text = self._said.strip()
        self._reset()
        if not text:
            return
        if self.engine.gate.offer_text(text):            # the yes or no to a question
            return
        self.transcript.add("user", text + " ")
        self.transcript.take_request()
        self._start_task(None, text)

    def _failed(self, words: str) -> None:
        self.ui.toast(words)
        if self.on_idle is not None:
            self.on_idle()

    def commentary(self, content: str, delegation_id: str | None = None) -> None:
        self.ui.reply(content, True)

    async def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.ui.set_status(bus.PAUSED if paused else bus.LISTENING)

    async def close(self) -> None:
        self.closed.set()
        if self._end_timer is not None:
            self._end_timer.cancel()
        self._ear.stop()
        await super().close()
