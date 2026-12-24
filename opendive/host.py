"""Which desktop are we on? Checked at call time (tests flip IS_MAC)."""
from __future__ import annotations

import sys

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform == "win32"

_MAC_WORDS = (
    ("the user's real Ubuntu Linux desktop (X11)", "the user's real Mac (macOS)"),
    ("the user's whole Linux desktop", "the user's whole Mac screen"),
    ("ctrl+l for the browser address bar, ctrl+t new tab, super to open the app launcher then type the app name and Enter",
     "cmd+l for the browser address bar, cmd+t new tab, cmd+space to open Spotlight then type the app name and Enter"),
    ("This is a full Linux desktop (XFCE), not only a browser: use hotkey / press_key for shortcuts (ctrl+l, ctrl+t,\n"
     "  alt+left), and the app launcher (super) to open apps.",
     "This is a full Mac, not only a browser: use hotkey / press_key for shortcuts (cmd+l, cmd+t, cmd+left), and\n"
     "  Spotlight (cmd+space) to open apps."),
)


def localize_prompt(text: str) -> str:
    """The prompts are written for Linux; name the right desktop and shortcuts elsewhere."""
    if IS_WINDOWS:
        from .platforms.windows.prompts import localize_prompt as windows_words

        return windows_words(text)
    if IS_MAC:
        for linux, mac in _MAC_WORDS:
            text = text.replace(linux, mac)
    return text
