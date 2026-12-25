"""Continuous X11 desktop capture into a latest-frame slot.

One capture thread feeds two consumers:
  * the WebRTC desktop video track (live.py) - downscaled, ~5-15 fps
  * the action engine (engine.py) - reads the newest frame instantly, no screenshot round-trip

Backends: mss (XGetImage/XShm via ctypes, default) or an `ffmpeg -f x11grab` pipe.
"""
from __future__ import annotations

import base64
import io
import logging
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from . import host
from .geometry import Region, model_size_for

log = logging.getLogger("opendive.capture")


@dataclass
class Frame:
    id: int
    t_mono: float            # time.monotonic() at capture
    t_wall: float            # time.time() at capture
    region: Region           # screen region this frame covers
    bgra: np.ndarray         # H x W x 4, uint8, BGRA (X11 native order)
    content_id: int = 0      # id of the first frame with exactly these pixels (= id when the backend cannot tell)

    def __post_init__(self):
        self.content_id = self.content_id or self.id

    @property
    def width(self) -> int:
        return int(self.bgra.shape[1])

    @property
    def height(self) -> int:
        return int(self.bgra.shape[0])

    def rgb(self) -> np.ndarray:
        return self.bgra[:, :, 2::-1]

    def age_ms(self) -> float:
        return (time.monotonic() - self.t_mono) * 1000.0


# --------------------------------------------------------------------------- encode helpers

def encode_image(rgb: np.ndarray, jpeg_quality: int = 0) -> tuple[bytes, str]:
    from PIL import Image

    im = Image.fromarray(np.ascontiguousarray(rgb))
    buf = io.BytesIO()
    if jpeg_quality and jpeg_quality > 0:
        im.save(buf, format="JPEG", quality=int(jpeg_quality), optimize=False)
        return buf.getvalue(), "image/jpeg"
    im.save(buf, format="PNG", compress_level=1)
    return buf.getvalue(), "image/png"


def data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def resize_rgb(rgb: np.ndarray, w: int, h: int) -> np.ndarray:
    if rgb.shape[1] == w and rgb.shape[0] == h:
        return rgb
    from PIL import Image

    return np.asarray(Image.fromarray(np.ascontiguousarray(rgb)).resize((w, h), Image.LANCZOS))


@dataclass
class ModelImage:
    url: str          # data: URL
    width: int        # model-space width
    height: int
    scale: float      # model = frame * scale
    frame_id: int
    nbytes: int


def frame_to_model_image(frame: Frame, max_width: int, jpeg_quality: int = 0) -> ModelImage:
    mw, mh, scale = model_size_for(frame.width, frame.height, max_width)
    rgb = resize_rgb(frame.rgb(), mw, mh)
    data, mime = encode_image(rgb, jpeg_quality)
    return ModelImage(data_url(data, mime), mw, mh, scale, frame.id, len(data))


def crop_native(frame: Frame, cx: float, cy: float, size: int = 256) -> tuple[np.ndarray, int, int]:
    """Crop a size x size native-resolution window centred on frame point (cx, cy).

    Returns (rgb_crop, x0, y0) where (x0, y0) is the crop's top-left in frame pixels.
    """
    half = size // 2
    x0 = int(round(cx)) - half
    y0 = int(round(cy)) - half
    x0 = max(0, min(x0, frame.width - size))
    y0 = max(0, min(y0, frame.height - size))
    w = min(size, frame.width)
    h = min(size, frame.height)
    x0, y0 = max(0, x0), max(0, y0)
    return np.ascontiguousarray(frame.rgb()[y0:y0 + h, x0:x0 + w]), x0, y0


def frame_difference(a: Frame, b: Frame, box: tuple[int, int, int, int] | None = None) -> float:
    """Mean absolute grey-level difference (0..255) between two frames, optionally in a box."""
    if a.bgra.shape != b.bgra.shape:
        return 255.0
    if box:
        x0, y0, x1, y1 = box
        A, B = a.bgra[y0:y1, x0:x1, :3], b.bgra[y0:y1, x0:x1, :3]
    else:
        A, B = a.bgra[::4, ::4, :3], b.bgra[::4, ::4, :3]
    if A.size == 0:
        return 0.0
    return float(np.abs(A.astype(np.int16) - B.astype(np.int16)).mean())


def changed_pixels(a: Frame, b: Frame) -> int:
    """How many pixels clearly differ. Unlike an average over the screen this notices one new digit."""
    if a.bgra.shape != b.bgra.shape:
        return a.width * a.height
    d = np.abs(a.bgra[::2, ::2, :3].astype(np.int16) - b.bgra[::2, ::2, :3].astype(np.int16)).max(axis=2)
    return int((d > 24).sum()) * 4


def draw_pointer(rgb: np.ndarray, px: int, py: int, scale: float = 1.0) -> np.ndarray:
    """Draw a small arrow at (px, py) into an RGB copy (for the video sent to GPT-Live)."""
    out = rgb.copy()
    h, w = out.shape[:2]
    size = max(8, int(16 * scale))
    for i in range(size):
        y = py + i
        if y < 0 or y >= h:
            continue
        x0, x1 = px, px + max(1, i // 2)
        x0, x1 = max(0, x0), min(w, x1 + 1)
        if x0 < x1:
            out[y, x0:x1] = (255, 255, 255)
            out[y, max(0, x1 - 1):x1] = (0, 0, 0)
            out[y, x0:x0 + 1] = (0, 0, 0)
    return out


# --------------------------------------------------------------------------- backends

class _MssBackend:
    name = "mss"

    def __init__(self, monitor: int):
        import mss  # noqa: F401  (import check)

        self._monitor_index = monitor
        self._local = threading.local()
        mons = self._sct().monitors
        idx = monitor if 0 <= monitor < len(mons) else 0
        m = mons[idx]
        self.region = Region(int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"]))
        self.monitors = [Region(int(x["left"]), int(x["top"]), int(x["width"]), int(x["height"])) for x in mons[1:]]

    def _sct(self):
        import mss

        s = getattr(self._local, "sct", None)
        if s is None:
            s = getattr(mss, "MSS", None)() if hasattr(mss, "MSS") else mss.mss()
            self._local.sct = s
        return s

    def grab(self) -> np.ndarray:
        r = self.region
        shot = self._sct().grab({"left": r.x, "top": r.y, "width": r.width, "height": r.height})
        arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return arr

    def close(self) -> None:
        s = getattr(self._local, "sct", None)
        if s is not None:
            s.close()


class _FfmpegBackend:
    name = "ffmpeg"

    def __init__(self, region: Region, fps: int, display: str | None = None):
        if not shutil.which("ffmpeg"):
            raise RuntimeError("ffmpeg not found")
        self.region = region
        self.monitors = [region]
        disp = display or os.environ.get("DISPLAY", ":0")
        self._frame_bytes = region.width * region.height * 4
        cmd = [
            "ffmpeg", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0",
            "-framerate", str(fps), "-video_size", f"{region.width}x{region.height}",
            "-i", f"{disp}+{region.x},{region.y}", "-f", "rawvideo", "-pix_fmt", "bgra", "-",
        ]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=self._frame_bytes)

    def grab(self) -> np.ndarray:
        assert self._proc.stdout is not None
        buf = self._proc.stdout.read(self._frame_bytes)
        if len(buf) != self._frame_bytes:
            raise RuntimeError("ffmpeg x11grab stream ended")
        return np.frombuffer(buf, dtype=np.uint8).reshape(self.region.height, self.region.width, 4)

    def close(self) -> None:
        try:
            self._proc.kill()
        except Exception:
            pass


class StaticBackend:
    """Test / demo backend: serves frames produced by a callable or a fixed array."""

    name = "static"

    def __init__(self, source: np.ndarray | Callable[[], np.ndarray], region: Region | None = None):
        self._source = source
        arr = source() if callable(source) else source
        h, w = arr.shape[:2]
        self.region = region or Region(0, 0, w, h)
        self.monitors = [self.region]

    def grab(self) -> np.ndarray:
        arr = self._source() if callable(self._source) else self._source
        if arr.shape[2] == 3:  # RGB -> BGRA
            a = np.empty((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
            a[:, :, 0] = arr[:, :, 2]
            a[:, :, 1] = arr[:, :, 1]
            a[:, :, 2] = arr[:, :, 0]
            a[:, :, 3] = 255
            return a
        return arr

    def close(self) -> None:
        pass


def _xlib_root_region() -> Region:
    from Xlib import display as xdisplay

    d = xdisplay.Display()
    g = d.screen().root.get_geometry()
    d.close()
    return Region(0, 0, int(g.width), int(g.height))


def make_backend(kind: str = "auto", monitor: int = 0, fps: int = 10):
    if host.IS_MAC:
        from .platforms.macos import make_capture_backend

        return make_capture_backend(kind, monitor, fps)
    from .platforms.linux.wayland import is_wayland

    if kind in ("auto", "portal", "pipewire") and (kind != "auto" or is_wayland()):
        # v0.4 Wayland: ScreenCast portal + PipeWire (X11 sessions never take this branch)
        from .platforms.linux.portal import PortalCapture

        return PortalCapture()
    if kind in ("auto", "mss"):
        try:
            return _MssBackend(monitor)
        except Exception as e:  # pragma: no cover - depends on host
            if kind == "mss":
                raise
            log.warning("mss capture unavailable (%s); trying ffmpeg x11grab", e)
    return _FfmpegBackend(_xlib_root_region(), fps)


# --------------------------------------------------------------------------- XDamage (v0.3)

class DamageWatcher:
    """Tells the capture loop whether anything on screen changed since the last grab (XDamage on the root).

    Damage inside `exclude()` rects (OpenDive's own orb/pill animating) is ignored. With some compositors root
    damage is not reported for window updates, so the capture loop still grabs every `verify_s` and turns
    damage gating off for good if it sees changes that damage did not report."""

    def __init__(self, display_name: str | None = None, exclude=None):
        from Xlib import display
        from Xlib.ext import damage

        self.d = display.Display(display_name)
        if not self.d.has_extension("DAMAGE"):
            raise RuntimeError("X server lacks DAMAGE")
        self.d.damage_query_version()
        self.root = self.d.screen().root
        self.damage = self.root.damage_create(damage.DamageReportBoundingBox)
        self._ev = self.d.extension_event.DamageNotify
        self.exclude = exclude or (lambda: [])
        self.dirty = threading.Event()
        self.dirty.set()
        self.events = 0
        self.ignored = 0
        self._subtract = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="opendive-damage", daemon=True)
        self._thread.start()

    def _ours(self, a) -> bool:
        try:
            for (x, y, w, h) in self.exclude() or []:
                if a.x >= x and a.y >= y and a.x + a.width <= x + w and a.y + a.height <= y + h:
                    return True
        except Exception:
            pass
        return False

    def _run(self) -> None:
        import select

        fd = self.d.fileno()
        while not self._stop.is_set():
            try:
                if self._subtract.is_set():
                    self._subtract.clear()
                    self.d.damage_subtract(self.damage, 0, 0)     # reset the bounding box
                    self.d.flush()
                if not self.d.pending_events():
                    select.select([fd], [], [], 0.1)
                while self.d.pending_events():
                    ev = self.d.next_event()
                    if ev.type == self._ev:
                        self.events += 1
                        if self._ours(ev.area):
                            self.ignored += 1
                            self._subtract.set()
                        else:
                            self.dirty.set()
            except Exception as e:  # pragma: no cover - X connection lost
                log.debug("damage watcher stopped: %s", e)
                self.dirty.set()
                return

    def take(self) -> bool:
        """True if something changed since the last take()."""
        if self.dirty.is_set():
            self.dirty.clear()
            self._subtract.set()
            return True
        return False

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        try:
            self.d.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- capture loop

class ScreenCapture:
    """Background thread keeping `latest` fresh at `fps`. Thread-safe readers."""

    def __init__(self, backend=None, fps: int = 10, kind: str = "auto", monitor: int = 0, damage: bool = False,
                 idle_fps: int = 2, verify_s: float = 2.0, exclude=None):
        self.backend = backend or make_backend(kind, monitor, fps)
        self.fps = max(1, int(fps))
        self.active_fps = self.fps
        self.idle_fps = max(1, int(idle_fps))
        self.verify_s = verify_s
        self.damage: DamageWatcher | None = None
        self.damage_reliable = True
        self.stats = {"grabs": 0, "skipped": 0, "damage_misses": 0}
        self._last_verify = 0.0
        if damage and getattr(self.backend, "name", "") == "mss":     # ffmpeg pipes must be read continuously
            try:
                self.damage = DamageWatcher(exclude=exclude)
            except Exception as e:  # pragma: no cover - host dependent
                log.info("XDamage unavailable (%s): capturing at a fixed rate", e)
        self.region: Region = self.backend.region
        self._lock = threading.Condition()
        self._latest: Frame | None = None
        self._next_id = 1
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._boost_until = 0.0
        self.sleep_when_idle = False           # take no screenshots at all between tasks (macOS, nobody listening)
        self._active = False

    # -- lifecycle
    def start(self) -> "ScreenCapture":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="opendive-capture", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self.damage is not None:
            self.damage.close()
        self.backend.close()

    def set_active(self, active: bool) -> None:
        """Full capture rate while the user talks or a task runs, idle rate otherwise (v0.3 CPU)."""
        self._active = bool(active)
        self.fps = self.active_fps if active else min(self.active_fps, self.idle_fps)

    def boost(self, seconds: float = 1.5) -> None:
        """Capture at up to 30 fps for a moment (right after actions) for fast verification."""
        self._boost_until = time.monotonic() + seconds

    @property
    def asleep(self) -> bool:
        return self.sleep_when_idle and not self._active and time.monotonic() >= self._boost_until

    def _should_grab(self, now: float) -> tuple[bool, bool]:
        """(grab, is_verification_grab)."""
        dmg = self.damage
        if dmg is None or not self.damage_reliable or self._latest is None or now < self._boost_until:
            return True, False
        if dmg.take():
            return True, False
        if now - self._last_verify >= self.verify_s:
            return True, True
        return False, False

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.asleep:
                self._stop.wait(0.1)
                continue
            t0 = time.monotonic()
            grab, verify = self._should_grab(t0)
            if grab:
                try:
                    prev = self._latest
                    f = self.grab_now()
                    self.stats["grabs"] += 1
                    if verify:
                        self._last_verify = t0
                        if prev is not None and frame_difference(prev, f) > 0.5:
                            self.stats["damage_misses"] += 1
                            if self.stats["damage_misses"] >= 2:
                                log.info("XDamage misses screen changes here (compositor); using a fixed capture rate")
                                self.damage_reliable = False
                except Exception as e:  # pragma: no cover - host dependent
                    log.error("capture failed: %s", e)
                    self._stop.wait(0.5)
                    continue
            else:
                self.stats["skipped"] += 1
            fps = 30 if time.monotonic() < self._boost_until else self.fps
            dt = (1.0 / fps) - (time.monotonic() - t0)
            if dt > 0:
                self._stop.wait(dt)

    # -- access
    def grab_now(self) -> Frame:
        arr = self.backend.grab()
        with self._lock:
            prev = self._latest            # a backend that saw no change returns the very same array
            same = prev.content_id if prev is not None and prev.bgra is arr else 0
            f = Frame(self._next_id, time.monotonic(), time.time(), self.region, arr, same)
            self._next_id += 1
            self._latest = f
            self._lock.notify_all()
        return f

    @property
    def latest(self) -> Frame | None:
        with self._lock:
            return self._latest

    def latest_or_grab(self) -> Frame:
        f = None if self.asleep else self.latest          # the last frame may be hours old after a sleep
        return f if f is not None else self.grab_now()

    def wait_newer(self, frame_id: int, timeout: float = 1.0) -> Frame | None:
        deadline = time.monotonic() + timeout
        with self._lock:
            while self._latest is None or self._latest.id <= frame_id:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._latest
                self._lock.wait(remaining)
            return self._latest

    def fresh_frame(self, after_mono: float, timeout: float = 1.0) -> Frame:
        """A frame captured strictly after `after_mono` (grabs synchronously if the thread lags)."""
        f = self.latest
        if f is not None and f.t_mono > after_mono:
            return f
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            f = self.wait_newer(f.id if f else 0, timeout=max(0.01, deadline - time.monotonic()))
            if f is not None and f.t_mono > after_mono:
                return f
        return self.grab_now()

    def wait_settled(self, after_mono: float, threshold: float = 0.6, max_wait: float = 1.2, min_wait: float = 0.05) -> Frame:
        """Wait until two consecutive frames after `after_mono` barely differ (UI finished reacting)."""
        time.sleep(min_wait)
        prev = self.fresh_frame(after_mono, timeout=0.5)
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            cur = self.wait_newer(prev.id, timeout=0.25) or prev
            if cur.id == prev.id:
                cur = self.grab_now()
            if frame_difference(prev, cur) < threshold:
                return cur
            prev = cur
        return prev
