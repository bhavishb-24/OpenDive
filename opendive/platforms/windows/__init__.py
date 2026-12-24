"""Windows 10/11 platform (port in progress). See README.md in this folder for the checklist.

Every function here raises PlatformNotReady until it is implemented. Implement the same contracts
as platforms/linux (see platforms/base.py). Keep all Windows 10/11-only code inside this folder.
"""
from __future__ import annotations

from ..base import PlatformNotReady

_MSG = "Windows 10/11 support is not finished yet (opendive/platforms/windows)"


def make_capture_backend(kind: str = "auto", monitor: int = 0, fps: int = 10):
    raise PlatformNotReady(_MSG + ": screen capture")


def make_input_backend(prefer: str = "auto"):
    raise PlatformNotReady(_MSG + ": mouse/keyboard input")


def make_cursor_backend(mode: str = "auto", fallback_apps: list | None = None):
    raise PlatformNotReady(_MSG + ": OpenDive cursor")


def make_video_encoder(mode: str, w: int, h: int, fps: int, **kw):
    raise PlatformNotReady(_MSG + ": video encoder")


def open_target(target: str) -> None:
    raise PlatformNotReady(_MSG + ": launcher")


def detect_desktop():
    raise PlatformNotReady(_MSG + ": doctor")


class AccessibilitySnapper:
    def __init__(self, *a, **kw):
        raise PlatformNotReady(_MSG + ": accessibility snapping")


class HotkeyManager:
    def __init__(self, *a, **kw):
        raise PlatformNotReady(_MSG + ": hotkeys")


class OverlayHost:
    def __init__(self, *a, **kw):
        raise PlatformNotReady(_MSG + ": overlay window")
