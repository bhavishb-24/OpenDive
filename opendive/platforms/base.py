"""Contracts every platform must implement. Linux is the reference implementation.

Coordinates are always PHYSICAL screen pixels of the virtual desktop (top-left of the left-most
monitor = 0,0). Platforms with display scaling (Windows DPI, macOS Retina) convert at their edge,
so calibration, grounding and the action models never see logical points.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import numpy as np


class PlatformNotReady(NotImplementedError):
    """Raised by a platform package for a piece that is not ported yet."""


@runtime_checkable
class CaptureBackend(Protocol):
    def grab(self) -> np.ndarray: ...          # RGB uint8 (H, W, 3) of the captured region
    def close(self) -> None: ...


@runtime_checkable
class InputBackend(Protocol):
    def pointer(self) -> tuple[int, int]: ...
    def move(self, x: int, y: int) -> None: ...
    def button(self, button: int, down: bool) -> None: ...   # 1 left, 2 middle, 3 right, 4/5 wheel
    def key(self, ks_name: str, down: bool) -> None: ...     # X keysym names ("Return", "ctrl", "a")
    def type_char(self, ch: str) -> None: ...                 # any unicode character


@runtime_checkable
class Accessibility(Protocol):
    def collect(self, budget_ms: float = 180.0, max_nodes: int = 1500) -> list: ...
    def snap(self, px: int, py: int) -> tuple: ...           # (x, y, element|None)


@runtime_checkable
class Hotkeys(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...


# Names every platform package must export (functions/classes). See platforms/linux for the reference.
REQUIRED = (
    "make_capture_backend",   # (kind="auto", monitor=0, fps=10) -> CaptureBackend
    "make_input_backend",     # (prefer="auto") -> InputBackend
    "make_cursor_backend",    # (mode, fallback_apps) -> InputBackend with OpenDive's own cursor / snap-back
    "AccessibilitySnapper",   # class implementing Accessibility (AT-SPI / UI Automation / AXUIElement)
    "HotkeyManager",          # class implementing Hotkeys (global shortcut + double-Esc stop)
    "make_video_encoder",     # (mode, w, h, fps) -> H.264 encoder (hardware first, software fallback)
    "open_target",            # (url_or_app: str) -> None : fast-path launcher (xdg-open / start / open)
    "detect_desktop",         # () -> info used by `opendive doctor`
    "OverlayHost",            # always-on-top, click-through, non-focus-stealing window the skia overlay draws into
)
