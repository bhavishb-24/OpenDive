#!/usr/bin/env bash
# OpenDive installer for Ubuntu / Xubuntu 22.04 / 24.04 (X11 session). Safe to re-run (upgrades in place).
#   ./install.sh               install system deps (sudo), venv, launcher, icon, menu entry
#   ./install.sh --autostart   also start OpenDive at login
#   ./install.sh --wayland     also install the Wayland pieces (automatic when run from a Wayland session)
set -euo pipefail
AUTOSTART=0; WAYLAND=0
for a in "$@"; do
  case "$a" in
    --autostart) AUTOSTART=1 ;;
    --wayland) WAYLAND=1 ;;
  esac
done
[[ "${XDG_SESSION_TYPE:-}" == "wayland" ]] && WAYLAND=1
cd "$(dirname "$0")"
APP_DIR="$(pwd)"
VENV="$APP_DIR/.venv"

warn() { echo "WARNING: $*" >&2; }
opt_apt() {  # optional apt package: warn and continue
  for pkg in "$@"; do
    sudo apt-get install -y "$pkg" >/dev/null 2>&1 && echo "    + $pkg" || warn "could not install $pkg; OpenDive falls back (see 'opendive doctor')."
  done
}

echo "==> System packages (sudo)"
sudo apt-get update
sudo apt-get install -y \
  python3 python3-venv python3-pip python3-dev \
  python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-atspi-2.0 at-spi2-core \
  libportaudio2 pulseaudio-utils ffmpeg xdotool x11-utils xdg-utils \
  libavdevice-dev libavfilter-dev libopus-dev libvpx-dev pkg-config
# Tray icon (optional; package name differs by release)
sudo apt-get install -y gir1.2-ayatanaappindicator3-0.1 2>/dev/null || true

echo "==> v0.2 optional system packages (OCR for set-of-marks, EGL for the skia overlay, colour emoji)"
opt_apt tesseract-ocr libegl1 fonts-noto-color-emoji

echo "==> v0.3 system packages (own cursor, instant commands, hardware video encoding)"
#   xinput  -> OpenDive's own MPX cursor (fallback: snap-back cursor)
#   wmctrl  -> instant window commands ("maximize", "switch to firefox")
#   vainfo + VA drivers -> Intel iGPU H.264 encoding (fallback: light software encoding)
opt_apt xinput wmctrl vainfo
# Intel VA-API drivers: iHD (Broadwell and newer, intel-media-va-driver) and i965 (older / Kaby Lake fallback)
opt_apt intel-media-va-driver i965-va-driver
if command -v vainfo >/dev/null 2>&1; then
  if vainfo 2>/dev/null | grep -q "VAEntrypointEncSlice"; then echo "    VAAPI H.264 encoding available"
  else echo "    (VAAPI encoding not reported by vainfo; OpenDive will use software H.264)"; fi
fi
# xfconf (xfconf-query) lets 'opendive doctor --fix' turn on xfwm4 compositing. Only useful on XFCE.
if [[ "${XDG_CURRENT_DESKTOP:-}${DESKTOP_SESSION:-}" == *[Xx][Ff][Cc][Ee]* ]] || pgrep -x xfwm4 >/dev/null 2>&1; then
  opt_apt xfconf
else
  echo "    (not an XFCE session: skipping xfconf)"
fi

echo "==> v0.4 Wayland packages (optional)"
if [[ "$WAYLAND" == "1" ]]; then
  #   xdg-desktop-portal + the desktop's backend -> screen capture (ScreenCast) and input (RemoteDesktop)
  #   gstreamer1.0-pipewire + GStreamer GI       -> PipeWire frames into OpenDive
  #   gir1.2-gtklayershell-0.1                    -> overlay on wlroots / KDE (GNOME uses XWayland instead)
  opt_apt xdg-desktop-portal gstreamer1.0-pipewire gstreamer1.0-plugins-base gir1.2-gstreamer-1.0 \
          gir1.2-gst-plugins-base-1.0 gir1.2-gtklayershell-0.1 xwayland
  case "${XDG_CURRENT_DESKTOP:-}" in
    *GNOME*|*ubuntu*) opt_apt xdg-desktop-portal-gnome ;;
    *KDE*) opt_apt xdg-desktop-portal-kde ;;
    *sway*|*Hyprland*|*wlroots*|*river*|*wayfire*|*labwc*) opt_apt xdg-desktop-portal-wlr ;;
    *) opt_apt xdg-desktop-portal-gtk ;;
  esac
else
  echo "    (X11 session: skipping the Wayland pieces; run ./install.sh --wayland to add them)"
fi

echo "==> Python virtualenv (uses system PyGObject/pycairo via --system-site-packages)"
python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/pip" install --upgrade pip wheel
"$VENV/bin/pip" install -r requirements.txt
"$VENV/bin/pip" install -e . --no-deps

echo "==> Optional Python packages (each one may fail; OpenDive falls back without it)"
#   skia-python            -> Skydive-size overlay, animations, app icon (fallback: basic cairo overlay)
#   opencv-python-headless -> set-of-marks boxes + fast video scaling (fallback: OCR/AT-SPI only, PIL scaling)
#   pytesseract            -> text boxes for set-of-marks (fallback: no OCR marks)
#   google-genai           -> Gemini provider (only needed with provider = "gemini")
for opt in skia-python opencv-python-headless pytesseract google-genai; do
  "$VENV/bin/pip" install -U "$opt" || warn "optional package $opt failed to install; continuing (OpenDive falls back)."
done
#   evdev -> v0.4 Wayland input fallback through /dev/uinput (only when the RemoteDesktop portal is missing)
if [[ "$WAYLAND" == "1" ]]; then
  "$VENV/bin/pip" install -U evdev || warn "optional package evdev failed to install; the RemoteDesktop portal is used instead."
fi

echo "==> Launcher, icons, menu entry"
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/opendive" <<LAUNCH
#!/usr/bin/env bash
exec "$VENV/bin/python" -m opendive "\$@"
LAUNCH
chmod +x "$HOME/.local/bin/opendive"
# The shipped icons are rendered from the real overlay orb (skia). Only regenerate when they are missing.
if [[ ! -f assets/opendive-256.png ]]; then
  "$VENV/bin/python" -m opendive.icon "$APP_DIR/assets" >/dev/null || warn "icon render failed"
fi
for s in 16 22 24 32 48 64 128 256 512; do
  [[ -f "assets/opendive-$s.png" ]] && install -Dm644 "assets/opendive-$s.png" "$HOME/.local/share/icons/hicolor/${s}x${s}/apps/opendive.png"
done
install -Dm644 assets/opendive.svg "$HOME/.local/share/icons/hicolor/scalable/apps/opendive.svg"
install -Dm644 assets/opendive-256.png "$HOME/.local/share/pixmaps/opendive.png"
install -Dm644 packaging/opendive.desktop "$HOME/.local/share/applications/opendive.desktop"
# refresh caches so docks (Plank), the panel and menus pick up the new icon
[[ -f "$HOME/.local/share/icons/hicolor/index.theme" ]] || cp /usr/share/icons/hicolor/index.theme "$HOME/.local/share/icons/hicolor/" 2>/dev/null || true
gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
touch "$HOME/.local/share/icons/hicolor" "$HOME/.local/share/applications"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
if [[ "$AUTOSTART" == "1" ]] || [[ -f "$HOME/.config/autostart/opendive.desktop" ]]; then
  install -Dm644 packaging/opendive.desktop "$HOME/.config/autostart/opendive.desktop"
fi

echo "==> Accessibility bus (enables AT-SPI click snapping)"
gsettings set org.gnome.desktop.interface toolkit-accessibility true 2>/dev/null || true

# Config: never overwrite; on upgrade only ADD the new v0.3 / v0.4 keys (with defaults), never change your values
if [[ -f "$HOME/.config/opendive/config.toml" ]]; then
  cp -p "$HOME/.config/opendive/config.toml" "$HOME/.config/opendive/config.toml.bak-$(date +%Y%m%d-%H%M%S)"
  echo "==> Keeping your ~/.config/opendive/config.toml (backup saved next to it)"
  "$VENV/bin/python" -m opendive migrate-config || warn "could not add the new keys (defaults apply anyway)"
else
  "$VENV/bin/python" -m opendive init-config >/dev/null
fi
# a crash could leave OpenDive's second cursor behind
"$VENV/bin/python" -m opendive cleanup >/dev/null 2>&1 || true
echo
echo "Done. OpenDive $("$VENV/bin/python" -m opendive version)"
echo "  1. opendive settings      (keys, provider, voice, speed - or put your key in ~/.config/opendive/config.toml)"
echo "  2. opendive doctor        (on XFCE: opendive doctor --fix turns on the compositor; --cpu measures CPU)"
echo "  3. opendive               (first run calibrates clicks, ~20 s; don't touch the mouse)"
echo "  New in 0.4: Super+Space command palette, \"watch me\" teach mode, daily spend cap (Settings -> General)"
echo "  New dock/tray icon not showing? Run: xfce4-panel -r ; killall plank 2>/dev/null; plank &   (or log out/in)"
[[ ":$PATH:" == *":$HOME/.local/bin:"* ]] || echo "  (add ~/.local/bin to your PATH, or log out and back in)"
