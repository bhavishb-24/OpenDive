"""Screen capture through ScreenCaptureKit.

Frames are captured in POINTS, the unit Quartz events and Accessibility use, so one frame pixel is one screen
unit and the shared CoordinateMapper needs no Retina factor. OpenDive's own windows are filtered out: the model
never sees the orb, and an animating orb never looks like "the screen changed".
"""
from __future__ import annotations

import logging
import os
import threading
import time

import numpy as np

from ...geometry import Region
from .frameworks import load_frameworks

log = logging.getLogger("opendive.macos.capture")
_BGRA = 0x42475241          # 'BGRA'
_TIMEOUT_S = 5.0


def displays() -> list[tuple[int, Region]]:
    """[(display id, region in points)], main display first."""
    import Quartz

    _, ids, n = Quartz.CGGetActiveDisplayList(16, None, None)
    out = []
    for d in list(ids or [])[:n]:
        b = Quartz.CGDisplayBounds(d)
        out.append((int(d), Region(int(b.origin.x), int(b.origin.y), int(b.size.width), int(b.size.height))))
    main = int(Quartz.CGMainDisplayID())
    out.sort(key=lambda e: e[0] != main)
    return out


def cgimage_to_bgra(img) -> np.ndarray:
    """CGImage (32-bit BGRA) -> H x W x 4 array, dropping any row padding."""
    import Quartz

    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    stride = Quartz.CGImageGetBytesPerRow(img)
    data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(img))
    return np.frombuffer(data, dtype=np.uint8)[:stride * h].reshape(h, stride // 4, 4)[:, :w]


class SCKBackend:
    name = "sck"

    def __init__(self, monitor: int = 0):
        """monitor: 0 or 1 = main display, N = Nth display."""
        load_frameworks()
        ds = displays()
        if not ds:
            raise RuntimeError("no active display")
        self.display_id, self.region = ds[monitor - 1] if 1 <= monitor <= len(ds) else ds[0]
        self.monitors = [r for _, r in ds]
        self.exclude_self = True              # off only while the calibration board has to be captured
        self._filter = None
        self._filter_key = None
        self._filter_t = 0.0
        self._lock = threading.Lock()

    def _content_filter(self):
        import ScreenCaptureKit as SCK

        now = time.monotonic()
        # an app is only listed while it has a window, so look again until our overlay shows up
        fresh = self._filter_key == (self.exclude_self, True) or now - self._filter_t < 1.0
        if self._filter is not None and self._filter_key[0] == self.exclude_self and fresh:
            return self._filter
        done, box = threading.Event(), {}

        def got(content, error):
            box["content"], box["error"] = content, error
            done.set()

        SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            False, True, got)
        if not done.wait(_TIMEOUT_S) or box.get("content") is None:
            raise RuntimeError(f"screen capture not available: {box.get('error') or 'timed out'} "
                               "(System Settings > Privacy & Security > Screen Recording)")
        content = box["content"]
        disp = next((d for d in content.displays() if int(d.displayID()) == self.display_id), None)
        if disp is None:
            raise RuntimeError("the captured display is gone")
        me = os.getpid()
        mine = [a for a in content.applications() if int(a.processID()) == me] if self.exclude_self else []
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(disp, mine, [])
        self._filter_key = (self.exclude_self, bool(mine) or not self.exclude_self)
        self._filter_t = now
        return self._filter

    def grab(self) -> np.ndarray:
        import objc
        import ScreenCaptureKit as SCK

        with self._lock, objc.autorelease_pool():
            conf = SCK.SCStreamConfiguration.alloc().init()
            conf.setWidth_(self.region.width)
            conf.setHeight_(self.region.height)
            conf.setPixelFormat_(_BGRA)
            conf.setShowsCursor_(False)
            done, box = threading.Event(), {}

            def got(image, error):
                if image is not None:
                    box["arr"] = cgimage_to_bgra(image).copy()
                box["error"] = error
                done.set()

            SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                self._content_filter(), conf, got)
            if not done.wait(_TIMEOUT_S) or "arr" not in box:
                self._filter = None
                raise RuntimeError(f"screenshot failed: {box.get('error') or 'timed out'}")
            return box["arr"]

    def close(self) -> None:
        self._filter = None
