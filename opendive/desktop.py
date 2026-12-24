"""Desktop environment detection (XFCE/xfwm4 first, GNOME, others) for `opendive doctor` and runtime hints."""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field


@dataclass
class DesktopInfo:
    desktop: str = ""                 # XDG_CURRENT_DESKTOP (e.g. XFCE, ubuntu:GNOME)
    session: str = ""                 # DESKTOP_SESSION
    session_type: str = ""            # XDG_SESSION_TYPE (x11 / wayland)
    wm: str = ""                      # _NET_WM_NAME of the window manager (xfwm4, GNOME Shell, ...)
    compositor: bool | None = None    # _NET_WM_CM_Sn selection owned
    compositor_name: str = ""
    xfwm4: dict = field(default_factory=dict)   # use_compositing, vblank_mode, unredirect_overlays, ...
    tray: str = ""                    # sni | xembed | none

    @property
    def is_xfce(self) -> bool:
        return "xfce" in self.desktop.lower() or self.wm.lower().startswith("xfwm")

    @property
    def is_gnome(self) -> bool:
        return "gnome" in self.desktop.lower() or "gnome" in self.wm.lower() or "mutter" in self.wm.lower()


def _x_props():
    out = {"wm": "", "compositor": None, "compositor_name": ""}
    try:
        from Xlib import X, display

        d = display.Display()
        root = d.screen().root
        utf8 = d.intern_atom("UTF8_STRING")
        check = root.get_full_property(d.intern_atom("_NET_SUPPORTING_WM_CHECK"), X.AnyPropertyType)
        if check and check.value:
            w = d.create_resource_object("window", int(check.value[0]))
            name = w.get_full_property(d.intern_atom("_NET_WM_NAME"), utf8)
            if name and name.value:
                v = name.value
                out["wm"] = v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
        owner = d.get_selection_owner(d.intern_atom(f"_NET_WM_CM_S{d.get_default_screen()}"))
        out["compositor"] = bool(owner)
        if owner:
            try:
                wc = owner.get_wm_class()
                nm = owner.get_wm_name()
                out["compositor_name"] = (wc[1] if wc else "") or (nm or "")
            except Exception:
                pass
        d.close()
    except Exception:
        pass
    return out


def xfconf_get(channel: str, prop: str) -> str | None:
    if not shutil.which("xfconf-query"):
        return None
    try:
        r = subprocess.run(["xfconf-query", "-c", channel, "-p", prop], capture_output=True, text=True, timeout=3)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def xfwm4_settings() -> dict:
    keys = ("use_compositing", "vblank_mode", "unredirect_overlays", "show_popup_shadow", "frame_opacity")
    return {k: v for k in keys if (v := xfconf_get("xfwm4", f"/general/{k}")) is not None}


def enable_xfwm4_compositing() -> tuple[bool, str]:
    """Turn on xfwm4's compositor (what Settings > Window Manager Tweaks > Compositor does)."""
    if not shutil.which("xfconf-query"):
        return False, "xfconf-query not found (is this XFCE?)"
    if xfconf_get("xfwm4", "/general/use_compositing") == "true":
        # already "on" in the settings but not running: toggling makes xfwm4 start it
        subprocess.run(["xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing", "-s", "false"],
                       capture_output=True, text=True)
        import time

        time.sleep(0.5)
    cmd = ["xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing", "-s", "true"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:      # property missing: create it
        cmd = ["xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing", "-n", "-t", "bool", "-s", "true"]
        r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0, " ".join(cmd) + ((": " + r.stderr.strip()) if r.returncode else "")


def detect() -> DesktopInfo:
    info = DesktopInfo(os.environ.get("XDG_CURRENT_DESKTOP", ""), os.environ.get("DESKTOP_SESSION", ""),
                       os.environ.get("XDG_SESSION_TYPE", ""))
    xp = _x_props()
    info.wm, info.compositor, info.compositor_name = xp["wm"], xp["compositor"], xp["compositor_name"]
    if info.is_xfce:
        info.xfwm4 = xfwm4_settings()
    try:
        from .main import tray_host

        info.tray = tray_host()
    except Exception:
        info.tray = ""
    return info


def compositor_advice(info: DesktopInfo) -> str:
    if info.compositor:
        return ""
    if info.is_xfce:
        return ("xfwm4's compositor is off, so the overlay cannot be transparent. Run `opendive doctor --fix` "
                "(= xfconf-query -c xfwm4 -p /general/use_compositing -s true) or enable Settings > Window Manager "
                "Tweaks > Compositor > Enable display compositing")
    if info.is_gnome:
        return "GNOME on Xorg always composites; if this fails you may be in a fallback session"
    return "run a compositor, e.g. `sudo apt install picom && picom &` (add it to your session autostart)"
