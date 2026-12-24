"""Low-CPU H.264 for the live screen video (v0.3).

v0.2 handed RGB frames to aiortc, which converted them with swscale and encoded with libx264 at its default
preset (+ a PIL LANCZOS resize of the full screen per frame): most of the 80% CPU on a 2017 dual-core.

Now:
  * BGRA -> small I420 in one cv2 pass (INTER_AREA resize + colour conversion), cached per captured frame
  * encode ourselves and hand aiortc ready packets (aiortc calls Encoder.pack() for av.Packet, no re-encode):
      - VaapiH264: Intel iGPU via `ffmpeg -c:v h264_vaapi` (subprocess, Annex-B with AUD delimiters)
      - SoftwareH264: PyAV libx264 preset=ultrafast tune=zerolatency, 2 threads (fallback; lower fps/size)
  * constrained baseline, no B-frames, keyframe every ~2 s (GPT-Live cannot ask us for one over RTCP here)
"""
from __future__ import annotations

import fractions
import logging
import os
import queue
import shutil
import subprocess
import threading
import time

import numpy as np

log = logging.getLogger("opendive.videoenc")

TIME_BASE = fractions.Fraction(1, 90000)


def _even(n: int) -> int:
    return max(2, n - (n % 2))


def target_size(w: int, h: int, max_width: int) -> tuple[int, int]:
    if w > max_width:
        h = int(round(h * max_width / w))
        w = max_width
    return _even(w), _even(h)


def bgra_to_i420(bgra: np.ndarray, w: int, h: int) -> np.ndarray:
    """(H*3/2, W) uint8 I420 planes. cv2 when available (fast), numpy/PIL otherwise."""
    try:
        import cv2

        small = bgra if (bgra.shape[1], bgra.shape[0]) == (w, h) else cv2.resize(bgra, (w, h), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_BGRA2YUV_I420)
    except ImportError:
        from PIL import Image

        rgb = np.ascontiguousarray(bgra[:, :, 2::-1])
        if (rgb.shape[1], rgb.shape[0]) != (w, h):
            rgb = np.asarray(Image.fromarray(rgb).resize((w, h), Image.BILINEAR))
        r, g, b = (rgb[:, :, i].astype(np.float32) for i in range(3))
        y = 0.257 * r + 0.504 * g + 0.098 * b + 16
        u = -0.148 * r - 0.291 * g + 0.439 * b + 128
        v = 0.439 * r - 0.368 * g - 0.071 * b + 128
        us = u.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3))
        vs = v.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3))
        out = np.empty((h * 3 // 2, w), np.uint8)
        out[:h] = np.clip(y, 0, 255)
        out[h:h + h // 4] = np.clip(us, 0, 255).reshape(h // 4, w)
        out[h + h // 4:] = np.clip(vs, 0, 255).reshape(h // 4, w)
        return out


def draw_pointer_i420(yuv: np.ndarray, w: int, h: int, px: int, py: int, scale: float = 1.0) -> None:
    """Small white arrow with dark outline on the Y plane (luma only is enough to be visible)."""
    size = max(8, int(16 * scale))
    for i in range(size):
        y = py + i
        if y < 0 or y >= h:
            continue
        x0, x1 = max(0, px), min(w, px + max(1, i // 2) + 1)
        if x0 < x1:
            yuv[y, x0:x1] = 235
            yuv[y, x0:x0 + 1] = 16
            yuv[y, max(0, x1 - 1):x1] = 16


# --------------------------------------------------------------------------- encoders

class SoftwareH264:
    name = "software"

    def __init__(self, w: int, h: int, fps: int = 5, bitrate: int = 700_000, gop_s: float = 2.0):
        import av

        self.av = av
        self.w, self.h = w, h
        c = av.CodecContext.create("libx264", "w")
        c.width, c.height = w, h
        c.pix_fmt = "yuv420p"
        c.bit_rate = bitrate
        c.framerate = fractions.Fraction(max(1, int(fps)), 1)
        c.time_base = TIME_BASE
        c.gop_size = max(1, int(gop_s * max(1, fps)))
        c.max_b_frames = 0
        c.thread_count = 2
        c.options = {"preset": "ultrafast", "tune": "zerolatency", "profile": "baseline", "level": "31",
                     "x264-params": "keyint=%d:min-keyint=%d:scenecut=0:repeat-headers=1" % (c.gop_size, c.gop_size)}
        self.c = c

    def encode(self, yuv: np.ndarray, pts: int, keyframe: bool = False) -> list:
        f = self.av.VideoFrame.from_ndarray(yuv, format="yuv420p")
        f.pts = pts
        f.time_base = TIME_BASE
        f.pict_type = self.av.video.frame.PictureType.I if keyframe else self.av.video.frame.PictureType.NONE
        out = []
        for p in self.c.encode(f):
            p.pts = pts
            p.time_base = TIME_BASE
            out.append(p)
        return out

    def close(self) -> None:
        self.c = None


def vaapi_available(device: str = "/dev/dri/renderD128") -> tuple[bool, str]:
    if not os.path.exists(device):
        return False, f"{device} missing (no Intel/AMD GPU render node)"
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg not installed"
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=5).stdout
    except Exception as e:
        return False, str(e)
    if "h264_vaapi" not in out:
        return False, "this ffmpeg has no h264_vaapi encoder"
    return True, "ok"


class VaapiH264:
    """Hardware H.264 through an ffmpeg subprocess. Frames in (I420 on stdin), Annex-B access units out."""

    name = "vaapi"

    def __init__(self, w: int, h: int, fps: int = 5, bitrate: int = 800_000, gop_s: float = 2.0,
                 device: str = "/dev/dri/renderD128", popen=subprocess.Popen, async_depth: bool = True):
        import av

        self.av = av
        self.w, self.h = w, h
        gop = max(1, int(gop_s * max(1, fps)))
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-vaapi_device", device,
                "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-r", str(max(1, int(fps))), "-i", "-",
                "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-profile:v", "constrained_baseline",
                "-bf", "0", "-g", str(gop), "-aud", "1", "-b:v", str(bitrate), "-maxrate", str(int(bitrate * 1.5))]
        if async_depth:
            args += ["-async_depth", "1"]          # 1-frame pipeline (default 2 adds a frame of latency)
        args += ["-flush_packets", "1", "-f", "h264", "-"]
        self.args = args
        self.proc = popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self._q: "queue.Queue[bytes | None]" = queue.Queue()
        self._buf = b""
        self._reader = threading.Thread(target=self._read, name="opendive-vaapi", daemon=True)
        self._reader.start()
        self.failed = False

    def _read(self) -> None:
        aud = b"\x00\x00\x00\x01\x09"
        out = self.proc.stdout
        while True:
            try:
                chunk = os.read(out.fileno(), 65536)
            except Exception:
                chunk = b""
            if not chunk:
                if self._buf:
                    self._q.put(self._buf)
                self._q.put(None)
                return
            self._buf += chunk
            # an access unit ends where the next AUD starts
            while True:
                i = self._buf.find(aud, 1)
                if i < 0:
                    break
                self._q.put(self._buf[:i])
                self._buf = self._buf[i:]

    def encode(self, yuv: np.ndarray, pts: int, keyframe: bool = False, timeout: float = 0.6) -> list:
        if self.failed or self.proc.poll() is not None:
            self.failed = True
            raise RuntimeError("VAAPI encoder exited: " + (self._stderr()[:200] or "unknown error"))
        try:
            self.proc.stdin.write(np.ascontiguousarray(yuv).tobytes())
        except (BrokenPipeError, OSError) as e:
            self.failed = True
            raise RuntimeError(f"VAAPI encoder pipe closed: {e}")
        packets = []
        deadline = time.monotonic() + timeout
        while True:
            try:
                au = self._q.get(timeout=max(0.0, deadline - time.monotonic()) if not packets else 0.0)
            except queue.Empty:
                break
            if au is None:
                self.failed = True
                break
            p = self.av.Packet(au)
            p.pts = pts
            p.time_base = TIME_BASE
            packets.append(p)
        return packets

    def _stderr(self) -> str:
        try:
            return (self.proc.stderr.read(2000) or b"").decode(errors="replace") if self.proc.poll() is not None else ""
        except Exception:
            return ""

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.kill()
        except Exception:
            pass


def make_encoder(mode: str, w: int, h: int, fps: int, device: str = "/dev/dri/renderD128"):
    """mode: auto | vaapi | software. Returns an encoder; auto falls back to software."""
    if mode in ("auto", "vaapi"):
        ok, why = vaapi_available(device)
        if ok:
            for depth in (True, False):              # older ffmpeg lacks -async_depth
                try:
                    enc = VaapiH264(w, h, fps, device=device, async_depth=depth)
                    # smoke test: a grey frame must come back as an access unit
                    yuv = np.full((h * 3 // 2, w), 128, np.uint8)
                    if enc.encode(yuv, 0, True, timeout=2.0) or enc.encode(yuv, 3000, False, timeout=1.0):
                        log.info("video encoder: VAAPI h264 (%dx%d @ %d fps)", w, h, fps)
                        return enc
                    enc.close()
                    why = ("no output from h264_vaapi (driver missing? sudo apt install intel-media-va-driver "
                           "i965-va-driver)")
                except Exception as e:
                    why = str(e)
        if mode == "vaapi":
            log.warning("VAAPI requested but unavailable (%s); using software", why)
        else:
            log.info("VAAPI unavailable (%s); using software H.264", why)
    enc = SoftwareH264(w, h, fps)
    log.info("video encoder: software x264 ultrafast (%dx%d @ %d fps)", w, h, fps)
    return enc
