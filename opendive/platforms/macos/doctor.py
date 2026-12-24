"""`opendive doctor` on a Mac."""
from __future__ import annotations

import platform
import sys
import time

from ... import __version__
from ...config import Config, config_path, has_key


def desktop_info() -> dict:
    from . import permissions
    from .capture import displays

    return {"macos": platform.mac_ver()[0], "machine": platform.machine(), "displays": [r for _, r in displays()],
            "permissions": {p.key: permissions.granted(p.key) for p in permissions.ALL}}


def run(cfg: Config) -> int:
    ok = True

    def check(name, cond, hint=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'ok' if cond else '!!'}] {name}" + ("" if cond else f"  -> {hint}"))

    print(f"OpenDive {__version__} doctor (macOS {platform.mac_ver()[0]}, {platform.machine()})")
    check("macOS 14 or newer", int(platform.mac_ver()[0].split(".")[0]) >= 14, "ScreenCaptureKit screenshots need macOS 14")
    check("Python 3.10 or newer", sys.version_info >= (3, 10))
    for mod, hint in (("Quartz", "pyobjc-framework-Quartz"), ("ScreenCaptureKit", "pyobjc-framework-ScreenCaptureKit"),
                      ("ApplicationServices", "pyobjc-framework-ApplicationServices"), ("Vision", "pyobjc-framework-Vision"),
                      ("AVFoundation", "pyobjc-framework-AVFoundation"), ("skia", "skia-python"),
                      ("cv2", "opencv-python-headless"), ("sounddevice", "sounddevice"), ("openai", "openai")):
        try:
            __import__(mod)
            check(f"python module {mod}", True)
        except Exception as e:
            check(f"python module {mod}", False, f"pip install {hint} ({str(e)[:60]})")
    from . import permissions

    print("  Permissions of the program running this check (the app has its own, see Settings in its menu):")
    for p in permissions.ALL:
        check(p.title, permissions.granted(p.key), "System Settings > Privacy & Security > " + p.title)
    if permissions.granted("screen"):
        from .capture import SCKBackend

        try:
            b = SCKBackend(cfg.monitor)
            b.grab()
            t = time.monotonic()
            a = b.grab()
            check(f"screen capture ({a.shape[1]}x{a.shape[0]}, {(time.monotonic() - t) * 1000:.0f} ms)", a.any(), "black frame")
        except Exception as e:
            check("screen capture", False, str(e))
    print(f"  [..] provider: {cfg.provider}")
    check("API key configured", has_key(cfg), f"open Settings in the menu, or edit {config_path()}")
    if has_key(cfg):
        from ...settings_app import validate_key

        key = cfg.gemini_api_key if cfg.provider == "gemini" else cfg.api_key
        good, msg = validate_key(cfg.provider, key, cfg.base_url)
        check(f"{cfg.provider} API", good, msg)
    for w in cfg.load_warnings:
        check(f"config: {w}", False, f"fix it in {config_path()}")
    print("All good." if ok else "Some checks failed (see hints).")
    return 0 if ok else 1
