"""Platform layer: everything that touches the operating system lives behind these folders.

    platforms/linux    Ubuntu / X11 (working, maintained by the OpenDive core team)
    platforms/windows  Windows 10/11 (working)
    platforms/macos    macOS (port in progress)

The shared brain (models, early start, fast-path parsing, grounding, calibration maths, guide mode,
skia overlay rendering, settings) stays in the `opendive` package and must not import OS-specific code
directly. It asks for the current platform here instead:

    from opendive.platforms import current
    plat = current()
    cap = plat.make_capture(monitor=0, fps=8)

Each platform package exposes the names listed in `base.REQUIRED` (see base.py for the contracts).
"""
from __future__ import annotations

import importlib
import sys
from types import ModuleType

from .base import REQUIRED, PlatformNotReady  # noqa: F401

_NAMES = {"linux": "linux", "win32": "windows", "darwin": "macos"}


def platform_name(sys_platform: str | None = None) -> str:
    sp = sys_platform or sys.platform
    for prefix, name in _NAMES.items():
        if sp.startswith(prefix):
            return name
    raise PlatformNotReady(f"unsupported platform {sp!r}")


def load(name: str) -> ModuleType:
    """Import one platform package by name ('linux', 'windows', 'macos')."""
    return importlib.import_module(f"{__name__}.{name}")


def current() -> ModuleType:
    return load(platform_name())


def missing(mod: ModuleType) -> list[str]:
    """Names from base.REQUIRED that a platform package does not provide yet."""
    return [n for n in REQUIRED if not hasattr(mod, n)]


def localize(text: str) -> str:
    """Prompt text written for the Linux reference platform, in the running platform's words."""
    try:
        fn = getattr(current(), "localize_prompt", None)
    except PlatformNotReady:
        return text
    return fn(text) if fn is not None else text
