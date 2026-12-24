"""Press the shortcut, speak, done: records one request and has it transcribed. Costs about a tenth of a live conversation."""
from __future__ import annotations

import io
import logging
import queue
import threading
import time
import wave

import numpy as np

log = logging.getLogger("opendive.windows.dictation")

RATE = 48000                                      # what every microphone can do; sent at a third of it
BLOCK_S = 0.05
MODELS = (("gpt-transcribe", 0.0045), ("gpt-4o-mini-transcribe", 0.003))      # (model, USD per minute)


class Endpointer:
    """Decides when someone has finished speaking, from the loudness of each block."""

    def __init__(self, pause_s: float = 1.3, give_up_s: float = 8.0, max_s: float = 90.0):
        self.pause_s, self.give_up_s, self.max_s = pause_s, give_up_s, max_s
        self.noise = 0.01
        self.t = self.quiet = self.speech = 0.0

    def feed(self, level: float, dt: float) -> str:
        """'' (go on) | 'done' | 'nothing'"""
        self.t += dt
        loud = level > max(0.006, self.noise * 3)
        if loud:
            self.speech += dt
            self.quiet = 0.0
        else:
            self.quiet += dt
            self.noise = min(0.05, self.noise * 0.95 + level * 0.05)
        if self.speech < 0.15:                     # a click or a cough is not a request
            if self.quiet > 1.0:
                self.speech = 0.0
            return "nothing" if self.t > self.give_up_s else ""
        return "done" if self.quiet > self.pause_s or self.t > self.max_s else ""


def to_wav(blocks: list[np.ndarray]) -> tuple[bytes, float]:
    """(16 kHz mono WAV, seconds)"""
    pcm = np.concatenate(blocks) if blocks else np.zeros(0, np.int16)
    pcm = pcm[:len(pcm) // 3 * 3].reshape(-1, 3).astype(np.int32).mean(axis=1).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE // 3)
        f.writeframes(pcm.tobytes())
    return buf.getvalue(), len(pcm) / (RATE / 3)


async def transcribe(client, wav: bytes, seconds: float, costs) -> str:
    last = None
    for model, per_min in MODELS:
        try:
            r = await client.audio.transcriptions.create(model=model, file=("speech.wav", wav, "audio/wav"))
        except Exception as e:                     # a key without access to the newest model
            if getattr(e, "status_code", 0) not in (400, 403, 404):
                raise
            last = e
            continue
        costs.add_extra(seconds / 60 * per_min)
        return (getattr(r, "text", "") or "").strip()
    raise last


class Dictation:
    """toggle(): start listening, or send what was said so far. cancel(): forget it."""

    def __init__(self, device, on_level, on_state, on_wav, open_stream=None):
        self.device, self.on_level, self.on_state, self.on_wav = device, on_level, on_state, on_wav
        self._open = open_stream or self._sounddevice
        self._lock = threading.Lock()
        self._stop = ""                            # "send" | "cancel"
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def toggle(self) -> None:
        with self._lock:
            if self.active:
                self._stop = "send"
                return
            self._stop = ""
            self._thread = threading.Thread(target=self._run, name="dictation", daemon=True)
            self._thread.start()

    def cancel(self) -> None:
        self._stop = "cancel"

    def _sounddevice(self, cb):
        import sounddevice as sd

        s = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=int(RATE * BLOCK_S), device=self.device,
                           callback=lambda data, _n, _t, _s: cb(data[:, 0].copy()))
        s.start()
        return s

    def _run(self) -> None:
        q: queue.Queue = queue.Queue()
        blocks: list[np.ndarray] = []
        ends, why = Endpointer(), ""
        try:
            stream = self._open(q.put)
        except Exception as e:
            log.info("microphone: %s", e)
            return self.on_state("no_mic")
        self.on_state("listening")
        last = time.monotonic()
        try:
            while not why:
                why = self._stop
                try:
                    b = q.get(timeout=0.2)
                except queue.Empty:
                    if time.monotonic() - last > 3:      # unplugged
                        why = "no_mic"
                    continue
                last = time.monotonic()
                blocks.append(b)
                level = float(np.sqrt(np.mean((b.astype(np.float32) / 32768) ** 2)))
                self.on_level(level)
                why = why or ends.feed(level, len(b) / RATE)
        finally:
            stream.close()
            self.on_level(0.0)
        if why == "send" and ends.speech < 0.15:
            why = "nothing"
        if why in ("done", "send"):
            self.on_state("sending")
            self.on_wav(*to_wav(blocks))
        else:
            self.on_state(why)
