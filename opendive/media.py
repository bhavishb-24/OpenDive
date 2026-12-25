"""aiortc media tracks: live desktop video, microphone in, speaker out."""
from __future__ import annotations

import asyncio
import fractions
import logging
import queue
import shutil
import subprocess
import threading
import time

import numpy as np

log = logging.getLogger("opendive.media")

AUDIO_RATE = 48000
AUDIO_PTIME = 0.020
AUDIO_SAMPLES = int(AUDIO_RATE * AUDIO_PTIME)


def _even(n: int) -> int:
    return n - (n % 2)


# --------------------------------------------------------------------------- video

def make_screen_track(capture, fps: int = 5, max_width: int = 1024, pointer_fn=None, encoder: str = "auto",
                      device: str = "/dev/dri/renderD128", on_change: bool = True, sw_max_width: int = 960,
                      sw_fps: int = 4, keepalive_s: float = 0.5):
    """A video track streaming the X11 screen from the shared capture slot (v0.3: low CPU).

    recv() returns ready H.264 packets (VAAPI or x264 ultrafast, see videoenc.py); aiortc only packetizes them.
    With on_change, an unchanged screen is re-sent only every `keepalive_s` (an almost empty P-frame) instead of
    at `fps`. encoder = "legacy" returns raw frames to aiortc's own encoder (v0.2 behaviour)."""
    import av
    from aiortc import VideoStreamTrack

    from . import videoenc
    from .platforms import current

    make_encoder = current().make_video_encoder

    class ScreenTrack(VideoStreamTrack):
        kind = "video"

        def __init__(self):
            super().__init__()
            self.fps = max(1, fps)
            self.max_width = max_width
            self.enabled = True
            self.encoder_mode = encoder
            self.enc = None
            self.enc_name = ""
            self._enc_key = None
            self._t0 = None
            self._last_sent = 0.0
            self._last_key = None
            self._yuv_cache = (None, None)
            self._sent = 0
            self._last_kf = 0.0
            self.stats = {"frames": 0, "skipped": 0, "encode_ms": 0.0}

        def _limits(self):
            if self.enc_name == "software":
                return min(self.fps, sw_fps), min(self.max_width, sw_max_width)
            return self.fps, self.max_width

        async def recv(self):
            while True:
                fps_now, mw = self._limits()
                now = time.monotonic()
                if self._t0 is None:
                    self._t0 = now
                delay = (self._last_sent + 1.0 / max(1, fps_now)) - now if self._sent else 0
                if delay > 0:
                    await asyncio.sleep(delay)
                frame = capture.latest
                if frame is None:
                    frame = await asyncio.to_thread(capture.grab_now)
                ptr = None
                if pointer_fn is not None:
                    try:
                        ptr = tuple(pointer_fn())
                    except Exception:
                        ptr = None
                key = (frame.content_id, ptr, mw)
                if (on_change and self._sent and key == self._last_key
                        and time.monotonic() - self._last_sent < keepalive_s):
                    self.stats["skipped"] += 1
                    self._last_sent_probe = time.monotonic()
                    await asyncio.sleep(min(0.1, 1.0 / max(1, fps_now)))
                    continue
                break
            self._last_sent = time.monotonic()
            self._last_key = key
            self._sent += 1
            pts = int((self._last_sent - self._t0) * 90000)
            w, h = videoenc.target_size(frame.width, frame.height, mw)
            if self.encoder_mode == "legacy":
                from .capture import draw_pointer, resize_rgb

                rgb = resize_rgb(frame.rgb(), w, h) if (w, h) != (frame.width, frame.height) else np.ascontiguousarray(frame.rgb())
                if ptr is not None:
                    sc = w / frame.width
                    rgb = draw_pointer(rgb, int((ptr[0] - frame.region.x) * sc), int((ptr[1] - frame.region.y) * sc), max(0.6, sc))
                vf = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb), format="rgb24")
                vf.pts = pts
                vf.time_base = fractions.Fraction(1, 90000)
                return vf
            return await asyncio.to_thread(self._encode, frame, w, h, ptr, pts)

        def _encode(self, frame, w, h, ptr, pts):
            t0 = time.monotonic()
            ck = (frame.content_id, w, h)
            if self._yuv_cache[0] == ck:
                yuv = self._yuv_cache[1].copy() if ptr is not None else self._yuv_cache[1]
            else:
                base = videoenc.bgra_to_i420(frame.bgra, w, h)
                self._yuv_cache = (ck, base)
                yuv = base.copy() if ptr is not None else base
            if ptr is not None:
                sc = w / frame.width
                videoenc.draw_pointer_i420(yuv, w, h, int((ptr[0] - frame.region.x) * sc),
                                           int((ptr[1] - frame.region.y) * sc), max(0.6, sc))
            if self.enc is None or self._enc_key != (w, h):
                if self.enc is not None:
                    self.enc.close()
                self.enc = make_encoder(self.encoder_mode if self.enc_name != "software" else "software",
                                                 w, h, self.fps, device=device)
                self.enc_name = self.enc.name
                self._enc_key = (w, h)
                self._last_kf = 0.0
            kf = self._last_kf == 0.0
            try:
                pkts = self.enc.encode(yuv, pts, kf)
            except Exception as e:
                log.warning("%s encoder failed (%s); switching to software H.264 at lower fps/size", self.enc_name, e)
                self.enc.close()
                self.enc = videoenc.SoftwareH264(w, h, self.fps)
                self.enc_name = "software"
                pkts = self.enc.encode(yuv, pts, True)
            if kf:
                self._last_kf = time.monotonic()
            self.stats["frames"] += 1
            self.stats["encode_ms"] = (time.monotonic() - t0) * 1000
            if not pkts:
                return av.Packet(b"\x00\x00\x00\x01\x09\xf0")    # empty access unit (AUD only) keeps timing
            if len(pkts) == 1:
                return pkts[0]
            p = av.Packet(b"".join(bytes(x) for x in pkts))
            p.pts = pts
            p.time_base = fractions.Fraction(1, 90000)
            return p

        def stop(self):
            if self.enc is not None:
                try:
                    self.enc.close()
                except Exception:
                    pass
                self.enc = None
            super().stop()

    return ScreenTrack()


# --------------------------------------------------------------------------- microphone

def make_mic_track(device=None, level_cb=None, cleanup=True):
    """Microphone as an aiortc AudioStreamTrack (sounddevice/PortAudio, 48 kHz mono s16)."""
    import av
    from aiortc import MediaStreamTrack

    try:
        import sounddevice as sd
    except Exception as e:  # pragma: no cover - host dependent
        log.warning("sounddevice unavailable (%s); using PulseAudio via ffmpeg", e)
        from aiortc.contrib.media import MediaPlayer

        return MediaPlayer("default", format="pulse").audio

    class MicTrack(MediaStreamTrack):
        kind = "audio"

        def __init__(self):
            super().__init__()
            self._q: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=250)      # 5 s: a short hang must not cut words
            self._pts = 0
            self.muted = False

            def on_block(block):
                if level_cb:
                    level_cb(float(np.sqrt(np.mean((block.astype(np.float32) / 32768.0) ** 2))))
                try:
                    self._q.put_nowait(block)
                except queue.Full:
                    pass

            from .platforms import current

            opener = getattr(current(), "open_microphone", None)       # the platform's own way, with its noise filters
            if opener is not None:
                self._stream = opener(device, AUDIO_RATE, AUDIO_SAMPLES, on_block, cleanup=cleanup)
                return
            self._stream = sd.InputStream(samplerate=AUDIO_RATE, channels=1, dtype="int16", blocksize=AUDIO_SAMPLES,
                                          device=device, callback=lambda data, _n, _t, _s: on_block(data[:, 0].copy()))
            self._stream.start()

        async def recv(self):
            if self._pts == 0:          # drop what was recorded while connecting, or speech lags behind for good
                while not self._q.empty():
                    self._q.get_nowait()
            try:
                block = await asyncio.to_thread(self._q.get, True, 0.5)
            except queue.Empty:
                block = np.zeros(AUDIO_SAMPLES, dtype=np.int16)
            if self.muted:
                block = np.zeros_like(block)
            frame = av.AudioFrame.from_ndarray(block.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = AUDIO_RATE
            frame.pts = self._pts
            frame.time_base = fractions.Fraction(1, AUDIO_RATE)
            self._pts += block.shape[0]
            return frame

        def stop(self):
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            super().stop()

    return MicTrack()


# --------------------------------------------------------------------------- speaker

class Speaker:
    """Plays the remote GPT-Live audio track (sounddevice, else `pacat`)."""

    def __init__(self, device=None, level_cb=None):
        self.level_cb = level_cb
        self._q: "queue.Queue[bytes | None]" = queue.Queue(maxsize=2000)
        self._sd_stream = None
        self._proc = None
        self._buf = b""
        self._lock = threading.Lock()
        try:
            import sounddevice as sd

            def cb(outdata, frames, t, status):
                need = frames * 2
                with self._lock:
                    while len(self._buf) < need:
                        try:
                            chunk = self._q.get_nowait()
                        except queue.Empty:
                            break
                        if chunk:
                            self._buf += chunk
                    data, self._buf = self._buf[:need], self._buf[need:]
                outdata[:] = np.frombuffer(data.ljust(need, b"\0"), dtype=np.int16).reshape(-1, 1)

            self._sd_stream = sd.OutputStream(samplerate=AUDIO_RATE, channels=1, dtype="int16",
                                              blocksize=AUDIO_SAMPLES, device=device, callback=cb)
            self._sd_stream.start()
        except Exception as e:  # pragma: no cover
            if shutil.which("pacat"):
                log.info("sounddevice output unavailable (%s); using pacat", e)
                self._proc = subprocess.Popen(["pacat", "--raw", "--format=s16le", f"--rate={AUDIO_RATE}", "--channels=1",
                                               "--latency-msec=60"], stdin=subprocess.PIPE)
            else:
                log.error("no audio output available (install python3-sounddevice or pulseaudio-utils)")

    def clear(self) -> None:
        """Drop buffered speech (used when the user interrupts)."""
        with self._lock:
            self._buf = b""
            while not self._q.empty():
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break

    def write(self, pcm: bytes) -> None:
        if self.level_cb and pcm:
            a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            self.level_cb(float(np.sqrt(np.mean(a * a))) if a.size else 0.0)
        if self._proc is not None and self._proc.stdin:
            try:
                self._proc.stdin.write(pcm)
            except BrokenPipeError:
                pass
        else:
            try:
                self._q.put_nowait(pcm)
            except queue.Full:
                pass

    async def consume(self, track) -> None:
        import av

        resampler = av.AudioResampler(format="s16", layout="mono", rate=AUDIO_RATE)
        while True:
            try:
                frame = await track.recv()
            except Exception:
                return
            for f in resampler.resample(frame):
                self.write(bytes(f.planes[0])[: f.samples * 2])

    def close(self) -> None:
        if self._sd_stream is not None:
            try:
                self._sd_stream.stop()
                self._sd_stream.close()
            except Exception:
                pass
        if self._proc is not None:
            self._proc.kill()
