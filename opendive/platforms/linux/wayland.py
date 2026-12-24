"""Wayland support (v0.4): session detection, backend selection and the doctor probes.

Selected automatically when XDG_SESSION_TYPE=wayland (X11 sessions never touch this code path):

    piece       first choice                                   fallback
    capture     xdg-desktop-portal ScreenCast + PipeWire       -
                (GStreamer pipewiresrc; restore token saved, so you're asked once)
    input       xdg-desktop-portal RemoteDesktop               /dev/uinput (python-evdev; needs permission)
    overlay     gtk-layer-shell (wlroots: sway/Hyprland/...,   XWayland (GDK_BACKEND=x11): always-on-top
                KDE Plasma)                                    over normal windows, click-through
    hotkeys     GlobalShortcuts portal (KDE, GNOME 48+, ...)   `opendive ctl toggle|palette|text` bound
                                                                as a custom shortcut in your desktop
    AT-SPI      works unchanged (accessibility bus is D-Bus)

GNOME has no layer-shell protocol, so the overlay runs under XWayland there. Limits are listed in README
("Wayland") and printed by `opendive doctor`.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

WLROOTS_DESKTOPS = ("sway", "hyprland", "river", "wayfire", "labwc", "niri", "qtile", "dwl", "cosmic")


def session_type(env: dict | None = None) -> str:
    env = os.environ if env is None else env
    st = (env.get("XDG_SESSION_TYPE") or "").lower()
    if st in ("wayland", "x11"):
        return st
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return st or "unknown"


def is_wayland(env: dict | None = None) -> bool:
    return session_type(env) == "wayland"


def compositor_family(env: dict | None = None) -> str:
    """gnome | kde | wlroots | other (wlroots = layer-shell capable tiling/stacking compositors)."""
    env = os.environ if env is None else env
    desk = ((env.get("XDG_CURRENT_DESKTOP") or "") + ":" + (env.get("XDG_SESSION_DESKTOP") or "") + ":" +
            (env.get("DESKTOP_SESSION") or "")).lower()
    if "gnome" in desk or "ubuntu" in desk or "unity" in desk or "pop" in desk:
        return "gnome"
    if "kde" in desk or "plasma" in desk:
        return "kde"
    if env.get("SWAYSOCK") or env.get("HYPRLAND_INSTANCE_SIGNATURE") or any(w in desk for w in WLROOTS_DESKTOPS):
        return "wlroots"
    return "other"


@dataclass
class Caps:
    """What this machine offers (probed by `probe_caps`, faked in tests)."""

    portal: bool = False                 # org.freedesktop.portal.Desktop on the session bus
    screencast: int = 0                  # interface versions (0 = missing)
    remote_desktop: int = 0
    global_shortcuts: int = 0
    pipewiresrc: bool = False            # GStreamer PipeWire plugin
    layer_shell: bool = False            # gir1.2-gtklayershell typelib present
    uinput_writable: bool = False
    evdev: bool = False                  # python-evdev
    xwayland: bool = False               # DISPLAY set inside the Wayland session


@dataclass
class WaylandPlan:
    capture: str = "none"                # portal | none
    input: str = "none"                  # portal | uinput | none
    overlay: str = "none"                # layer-shell | xwayland | none
    hotkeys: str = "command"             # portal | command
    family: str = "other"
    missing: list = field(default_factory=list)   # (what, fix) tuples for doctor

    @property
    def usable(self) -> bool:
        return self.capture != "none" and self.input != "none" and self.overlay != "none"


def plan_backends(caps: Caps, env: dict | None = None, input_pref: str = "auto", overlay_pref: str = "auto") -> WaylandPlan:
    """Pure selection logic (unit-tested)."""
    fam = compositor_family(env)
    p = WaylandPlan(family=fam)
    # capture
    if caps.portal and caps.screencast and caps.pipewiresrc:
        p.capture = "portal"
    else:
        if not (caps.portal and caps.screencast):
            p.missing.append(("screen capture portal", "sudo apt install xdg-desktop-portal " + _portal_pkg(fam)))
        if not caps.pipewiresrc:
            p.missing.append(("GStreamer PipeWire plugin", "sudo apt install gstreamer1.0-pipewire gir1.2-gstreamer-1.0 "
                                                           "gstreamer1.0-plugins-base"))
    # input
    portal_in = caps.portal and caps.remote_desktop > 0
    uinput_ok = caps.uinput_writable and caps.evdev
    if input_pref == "uinput":
        p.input = "uinput" if uinput_ok else "none"
    elif input_pref == "portal":
        p.input = "portal" if portal_in else "none"
    else:
        p.input = "portal" if portal_in else "uinput" if uinput_ok else "none"
    if p.input == "none":
        if not portal_in:
            p.missing.append(("RemoteDesktop portal (mouse/keyboard)", f"sudo apt install {_portal_pkg(fam)}"
                              + ("  (wlroots has no RemoteDesktop portal yet: use the uinput fallback)" if fam == "wlroots" else "")))
        if not caps.evdev:
            p.missing.append(("python-evdev (uinput fallback)", ".venv/bin/pip install evdev"))
        if not caps.uinput_writable:
            p.missing.append(("/dev/uinput access (uinput fallback)",
                              "echo 'KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\", OPTIONS+=\"static_node=uinput\"' | "
                              "sudo tee /etc/udev/rules.d/60-opendive-uinput.rules && sudo usermod -aG input $USER "
                              "&& sudo udevadm control --reload && sudo udevadm trigger  (then log out and in)"))
    # overlay
    layer_ok = caps.layer_shell and fam in ("wlroots", "kde", "other")
    if overlay_pref == "xwayland" or (overlay_pref == "auto" and not layer_ok):
        p.overlay = "xwayland" if caps.xwayland else "none"
        if not caps.xwayland:
            p.missing.append(("XWayland (overlay fallback)", "sudo apt install xwayland"))
    else:
        p.overlay = "layer-shell" if caps.layer_shell else ("xwayland" if caps.xwayland else "none")
        if not caps.layer_shell:
            p.missing.append(("gtk-layer-shell", "sudo apt install gir1.2-gtklayershell-0.1"))
    # hotkeys
    p.hotkeys = "portal" if (caps.portal and caps.global_shortcuts) else "command"
    return p


def _portal_pkg(fam: str) -> str:
    return {"gnome": "xdg-desktop-portal-gnome", "kde": "xdg-desktop-portal-kde",
            "wlroots": "xdg-desktop-portal-wlr"}.get(fam, "xdg-desktop-portal-gtk")


def overlay_mode(env: dict | None = None, pref: str = "auto") -> str:
    """'x11' on X11 sessions (unchanged behaviour), else the Wayland overlay mode."""
    if not is_wayland(env):
        return "x11"
    return plan_backends(probe_caps(light=True), env, overlay_pref=pref).overlay


# --------------------------------------------------------------------------- probes (host dependent)

def portal_versions() -> dict:
    """{'ScreenCast': 5, 'RemoteDesktop': 2, 'GlobalShortcuts': 1} from the portal's version properties."""
    out: dict = {}
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for iface in ("ScreenCast", "RemoteDesktop", "GlobalShortcuts"):
            try:
                v = bus.call_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                                  "org.freedesktop.DBus.Properties", "Get",
                                  GLib.Variant("(ss)", (f"org.freedesktop.portal.{iface}", "version")),
                                  GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 1500, None)
                out[iface] = int(v.unpack()[0])
            except Exception:
                out[iface] = 0
    except Exception:
        pass
    return out


def has_pipewiresrc() -> bool:
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        return Gst.ElementFactory.find("pipewiresrc") is not None
    except Exception:
        return False


def has_layer_shell() -> bool:
    try:
        import gi

        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell  # noqa: F401

        return True
    except Exception:
        return False


def probe_caps(light: bool = False) -> Caps:
    """light=True skips the D-Bus / GStreamer probes (overlay decision at start-up only needs layer-shell)."""
    c = Caps()
    c.layer_shell = has_layer_shell()
    c.xwayland = bool(os.environ.get("DISPLAY"))
    if light:
        return c
    v = portal_versions()
    c.portal = any(v.values()) if v else False
    c.screencast, c.remote_desktop, c.global_shortcuts = v.get("ScreenCast", 0), v.get("RemoteDesktop", 0), v.get("GlobalShortcuts", 0)
    c.pipewiresrc = has_pipewiresrc()
    c.uinput_writable = os.access("/dev/uinput", os.W_OK)
    try:
        import evdev  # noqa: F401

        c.evdev = True
    except Exception:
        c.evdev = False
    return c


def doctor_lines(cfg=None, env: dict | None = None, caps: Caps | None = None) -> list[tuple[str, bool | None, str]]:
    """[(label, ok|None(info), hint)] for `opendive doctor` on a Wayland session."""
    caps = caps or probe_caps()
    ip = getattr(cfg, "wayland_input", "auto") if cfg else "auto"
    op = getattr(cfg, "wayland_overlay", "auto") if cfg else "auto"
    p = plan_backends(caps, env, ip, op)
    lines: list[tuple[str, bool | None, str]] = [
        (f"Wayland session (compositor family: {p.family})", None, ""),
        ("screen capture: ScreenCast portal + PipeWire", p.capture == "portal", "see the missing pieces below"),
        (f"input: {p.input}", p.input != "none", "needs the RemoteDesktop portal or /dev/uinput access"),
        (f"overlay: {p.overlay}" + ("  (GNOME has no layer-shell; runs under XWayland)" if p.overlay == "xwayland" and p.family == "gnome" else ""),
         p.overlay != "none", "install gtk-layer-shell or XWayland"),
        (f"global hotkeys: {'GlobalShortcuts portal' if p.hotkeys == 'portal' else 'bind `opendive ctl toggle` / `opendive ctl palette` as custom shortcuts in your desktop settings'}",
         None, ""),
        ("double-Esc stop", None, "not available on Wayland (no global key monitoring): say \"stop\" or use the pill's stop button"),
        ("teach mode recording", None, "X11 only for now (replaying skills works on Wayland)"),
    ]
    for what, fix in p.missing:
        lines.append((f"missing: {what}", False, fix))
    from .portal import TokenStore

    lines.append(("portal permission remembered (restore token)", None,
                  "yes" if TokenStore().get() else "not yet - you'll be asked once on first start"))
    return lines


# --------------------------------------------------------------------------- overlay (gtk-layer-shell)

def layer_shell_usable() -> bool:
    """True only inside a native Wayland GDK session whose compositor speaks wlr-layer-shell."""
    if not is_wayland():
        return False
    try:
        import gi

        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk

        disp = Gdk.Display.get_default()
        if disp is None or "Wayland" not in type(disp).__name__:
            return False
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell

        return bool(GtkLayerShell.is_supported()) if hasattr(GtkLayerShell, "is_supported") else True
    except Exception:
        return False


def apply_layer_shell(win) -> bool:
    """Make `win` (a not-yet-realized toplevel) a full-screen, click-through overlay-layer surface."""
    try:
        import gi

        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell as L

        L.init_for_window(win)
        L.set_layer(win, L.Layer.OVERLAY)
        L.set_namespace(win, "opendive")
        for edge in (L.Edge.TOP, L.Edge.BOTTOM, L.Edge.LEFT, L.Edge.RIGHT):
            L.set_anchor(win, edge, True)
        L.set_exclusive_zone(win, -1)
        if hasattr(L, "set_keyboard_mode"):
            L.set_keyboard_mode(win, L.KeyboardMode.NONE)
        else:  # gtk-layer-shell < 0.6
            L.set_keyboard_interactivity(win, False)
        return True
    except Exception as e:  # pragma: no cover - host dependent
        import logging

        logging.getLogger("opendive.wayland").warning("layer-shell setup failed: %s", e)
        return False


def wants_xwayland_overlay(env: dict | None = None, pref: str = "auto") -> bool:
    """Decide before GTK starts whether to run the GUI under XWayland (GNOME, or no layer-shell)."""
    if not is_wayland(env):
        return False
    if pref == "xwayland":
        return True
    if pref == "layer-shell":
        return False
    return compositor_family(env) == "gnome" or not has_layer_shell()
