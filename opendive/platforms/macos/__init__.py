"""macOS platform (macOS 14+). Implements the contracts in platforms/base.py; see README.md in this folder.

Importing this package never needs a Mac: the Cocoa modules are loaded when something is used.
"""
from __future__ import annotations

from .ax import MacAccessibilitySnapper as AccessibilitySnapper  # noqa: F401
from .hotkeys import MacHotkeys as HotkeyManager  # noqa: F401


def make_capture_backend(kind: str = "auto", monitor: int = 0, fps: int = 10):
    from .capture import SCKBackend

    return SCKBackend(monitor)


def make_input_backend(prefer: str = "auto"):
    if prefer == "dry-run":
        from ...input import DryRunBackend

        return DryRunBackend()
    from .input import QuartzBackend

    return QuartzBackend()


def make_cursor_backend(mode: str = "auto", fallback_apps: list | None = None):
    """macOS has one pointer: the overlay draws OpenDive's own, the real one is borrowed for a click and put back."""
    return make_input_backend(), mode != "shared"


def make_video_encoder(mode: str, w: int, h: int, fps: int, **kw):
    from ...videoenc import make_encoder          # software H.264; only the OpenAI provider streams video

    return make_encoder("software" if mode == "auto" else mode, w, h, fps, **kw)


def open_target(target: str) -> None:
    from ...fastpath import open_target as open_checked

    open_checked(target)


def detect_desktop() -> dict:
    from .doctor import desktop_info

    return desktop_info()


def OverlayHost(*args, **kw):
    from .overlay import MacOverlay

    return MacOverlay(*args, **kw)
