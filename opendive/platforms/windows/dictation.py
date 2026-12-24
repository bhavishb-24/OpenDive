"""Press the shortcut, speak, done: records one request and has it transcribed. Costs about a tenth of a live conversation."""
from __future__ import annotations

import collections
import io
import logging
import queue
import threading
import time
import wave

import numpy as np

log = logging.getLogger("opendive.windows.dictation")

RATE = 48000                                      # what every microphone can do; sent at half of it
BLOCK_S = 0.05
MODELS = (("gpt-transcribe", 0.0045), ("gpt-4o-mini-transcribe", 0.003))      # (model, USD per minute)


class Endpointer:
    """Decides when someone has finished speaking, from the loudness of each block."""

    def __init__(self, pause_s: float = 1.3, give_up_s: float = 8.0, max_s: float = 90.0):
        self.pause_s, self.give_up_s, self.max_s = pause_s, give_up_s, max_s
        self.recent: collections.deque[float] = collections.deque(maxlen=60)      # 3 s
        self.peak = self.t = self.quiet = self.speech = 0.0

    def threshold(self) -> float:
        """Above the noise of the room, but always reachable for a quiet voice."""
        if len(self.recent) < 10:
            return 0.012
        noise = sorted(self.recent)[len(self.recent) // 10]
        return max(0.0015, min(noise * 3, max(self.peak * 0.35, noise * 1.6)))

    def feed(self, level: float, dt: float) -> str:
        """'' (go on) | 'done' | 'nothing'"""
        self.t += dt
        self.recent.append(level)
        self.peak = max(self.peak * 0.995, level)
        if level > self.threshold():
            self.speech += dt
            self.quiet = 0.0
        else:
            self.quiet += dt
        if self.speech < 0.2:                      # a click or a cough is not a request
            if self.quiet > 1.0:
                self.speech = 0.0
            return "nothing" if self.t > self.give_up_s else ""
        return "done" if self.quiet > self.pause_s or self.t > self.max_s else ""


def _half_rate(x: np.ndarray) -> np.ndarray:
    """48 -> 24 kHz with a proper filter: without it, hiss folds back into the speech."""
    n = np.arange(-31, 32)
    taps = np.sinc(n * 0.46) * np.hamming(63)
    return np.convolve(x, taps / taps.sum(), "same")[::2]


def prepare(blocks: list[np.ndarray]) -> tuple[bytes, float, float]:
    """(24 kHz mono WAV, seconds, how loud the speech was). Cuts silence at both ends, turns quiet recordings up."""
    x = (np.concatenate(blocks) if blocks else np.zeros(0, np.int16)).astype(np.float32) / 32768
    n = int(RATE * 0.02)
    loud = 0.0
    if len(x) >= n * 10:
        x = x - x.mean()
        rms = np.sqrt((x[:len(x) // n * n].reshape(-1, n) ** 2).mean(axis=1))
        loud = float(np.percentile(rms, 90))
        speech = np.flatnonzero(rms > max(loud * 0.12, 0.0008))
        if len(speech):
            pad = 15                                # 0.3 s: soft first and last sounds stay in
            x = x[max(0, speech[0] - pad) * n:(speech[-1] + 1 + pad) * n]
        peak = float(np.abs(x).max()) or 1.0
        x = x * min(20.0, max(1.0, 0.1 / max(loud, 1e-6)), 0.95 / peak)
        x = _half_rate(x)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE // 2)
        f.writeframes((np.clip(x, -1, 0.99997) * 32768).astype(np.int16).tobytes())
    return buf.getvalue(), len(x) / (RATE / 2), loud


async def transcribe(client, wav: bytes, seconds: float, costs, languages: list[str] = (), words: list[str] = ()) -> str:
    """With hints about languages and names; without them if this key or model does not take them."""
    prompt = "A short spoken request to an assistant that operates a Windows PC."
    new, old = MODELS
    one = {"language": languages[0]} if len(languages) == 1 else {}
    names = f" Names: {', '.join(words[:30])}." if words else ""
    ways = [(new, {"prompt": prompt, "extra_body": {**({"keywords": list(words)} if words else {}),
                                                    **({"languages": list(languages)} if languages else {})}}),
            (new, {}), (old, {"prompt": prompt + names, **one})]
    last = None
    for (model, per_min), extra in ways:
        try:
            r = await client.audio.transcriptions.create(model=model, file=("speech.wav", wav, "audio/wav"), **extra)
        except Exception as e:                     # a key without access to the newest model, or hints it does not know
            if getattr(e, "status_code", 0) not in (400, 403, 404, 422):
                raise
            log.info("%s: %s", model, str(e)[:150])
            last = e
            continue
        costs.add_extra(seconds / 60 * per_min)
        text = (getattr(r, "text", "") or "").strip()
        return "" if text.rstrip(".") == prompt.rstrip(".") else text      # silence can come back as the prompt
    raise last


class Dictation:
    """toggle(): start listening, or send what was said so far. cancel(): forget it."""

    def __init__(self, device, on_level, on_state, on_wav, open_stream=None, pause_s: float = 1.3, cleanup: bool = True):
        """on_wav(wav bytes, seconds, loudness of the speech)"""
        self.pause_s, self.cleanup = pause_s, cleanup
        self.device, self.on_level, self.on_state, self.on_wav = device, on_level, on_state, on_wav
        self._open = open_stream or self._microphone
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

    def _microphone(self, cb):
        from .speech import open_microphone

        return open_microphone(self.device, RATE, int(RATE * BLOCK_S), cb, cleanup=self.cleanup, boost=False)      # prepare() does it

    def _run(self) -> None:
        q: queue.Queue = queue.Queue()
        blocks: list[np.ndarray] = []
        ends, why = Endpointer(self.pause_s), ""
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
        if why == "send" and ends.speech < 0.2:
            why = "nothing"
        if why in ("done", "send"):
            self.on_state("sending")
            self.on_wav(*prepare(blocks))
        else:
            self.on_state(why)
