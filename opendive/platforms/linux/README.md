# OpenDive on Linux (Ubuntu: X11 and Wayland)

Reference implementation, maintained by the OpenDive owner. Re-exports the tested modules
(`capture`, `input`, `cursor`, `atspi`, `hotkeys`, `videoenc`, `desktop`, `overlay`).

## Wayland (v0.4)
`wayland.py` detects the session (`XDG_SESSION_TYPE`), the compositor family (GNOME / KDE / wlroots) and picks a
backend per piece (`plan_backends`, pure and unit-tested). `portal.py` is the xdg-desktop-portal client:
ScreenCast + RemoteDesktop (one session, restore token saved), PipeWire capture via GStreamer, portal input,
a uinput fallback and GlobalShortcuts. Overlay: gtk-layer-shell on wlroots/KDE, XWayland on GNOME.
X11 paths are untouched: every Wayland branch is guarded by `is_wayland()`.
