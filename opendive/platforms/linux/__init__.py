"""Linux (Ubuntu / X11) platform: the reference implementation.

These names re-export the existing, tested Linux modules so nothing in the app changes behaviour.
Wayland support will land here later (PipeWire capture, libei/uinput input, layer-shell overlay).
"""
from __future__ import annotations

import subprocess

from ...atspi import AccessibilitySnapper  # noqa: F401
from ...capture import make_backend as make_capture_backend  # noqa: F401
from ...cursor import make_cursor_backend  # noqa: F401
from ...desktop import detect as detect_desktop  # noqa: F401
from ...hotkeys import HotkeyManager  # noqa: F401
from ...input import make_backend as make_input_backend  # noqa: F401
from ...videoenc import make_encoder as make_video_encoder  # noqa: F401


def open_target(target: str) -> None:
    subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def __getattr__(name: str):
    # GTK is imported lazily so importing the platform layer never needs a display.
    if name == "OverlayHost":
        from ...overlay import Overlay
        return Overlay
    raise AttributeError(name)
