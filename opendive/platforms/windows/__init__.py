"""Windows 10/11 platform. Same contracts as platforms/linux (see platforms/base.py); overview in README.md.

Everything is imported lazily: `import opendive.platforms.windows` works on any OS and costs nothing.
"""
from __future__ import annotations

import importlib

_EXPORTS = {
    # REQUIRED
    "make_capture_backend": "capture", "make_input_backend": "inputs", "make_cursor_backend": "inputs",
    "AccessibilitySnapper": "accessibility", "HotkeyManager": "hotkeys", "make_video_encoder": "video",
    "open_target": "launcher", "OverlayHost": ("overlay", "WindowsOverlay"),
    # OPTIONAL
    "run_gui": "app", "ensure_setup": "app", "run_doctor": "app", "prepare_process": "process",
    "make_fast_executor": ("launcher", "WindowsFastExecutor"), "parse_fast": ("launcher", "parse_fast_windows"),
    "localize_prompt": "prompts", "open_microphone": "speech",
}


def detect_desktop():
    """What `opendive doctor` prints about the desktop: the monitor list."""
    from . import win32

    win32.set_dpi_awareness()
    return win32.monitors()


def new_event_loop():
    """WebRTC lives on UDP sockets; the selector loop handles their Windows quirks (a peer's ICMP 'unreachable' shows
    up as ConnectionResetError on the next receive) more gracefully than the default Proactor loop."""
    import asyncio

    return asyncio.SelectorEventLoop()


def run_settings(onboarding: bool = False) -> int:
    from .settings_ui import run_settings as run

    return run(onboarding)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod, attr = target if isinstance(target, tuple) else (target, name)
    return getattr(importlib.import_module(f"{__name__}.{mod}"), attr)
