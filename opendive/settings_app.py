"""OpenDive Settings & first-run setup (v0.3): a desktop window (GTK3, ~900x720, resizable) in the Ember theme.

    opendive settings               settings window
    opendive settings --onboarding  first-run setup (key -> mic -> compositor -> calibration)

Every change is saved to ~/.config/opendive/config.toml immediately (comments and other keys are kept;
API keys go to the [openai] / [gemini] tables). `render_settings_previews()` renders PNGs headlessly.
"""
from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import (EMBER, KNOWN_MODELS, Config, config_dir, config_path, is_recommended, load_config, model_label,
                     persist_settings)

log = logging.getLogger("opendive.settings")

FONT_DIR = Path(__file__).resolve().parent / "data" / "fonts"

SECTIONS = [
    ("general", "General", "⚙"),
    ("skills", "Skills", "✦"),
    ("provider", "Provider & Models", "◎"),
    ("keys", "API keys", "⚷"),
    ("voice", "Voice & Replies", "◉"),
    ("speed", "Speed & Accuracy", "⚡"),
    ("overlay", "Overlay", "◐"),
    ("calibration", "Calibration", "◈"),
    ("shortcuts", "Shortcuts", "⌘"),
    ("about", "About", "ℹ"),
]

# v0.4: light / dark palettes. Every text token is checked against its background for WCAG AA in
# tests/test_v04_settings.py (>= 4.5:1 body text, >= 3:1 large text and UI component boundaries).
PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#F6F5F4", "text": "#1D1D1F", "sidebar": "#ECEAE8", "sidebar_border": "rgba(0,0,0,0.09)",
        "card": "#FFFFFF", "card_border": "rgba(0,0,0,0.08)", "card_shadow": "rgba(0,0,0,0.05)",
        "muted": "#5E5E64", "card_title": "#636369", "nav_label": "#2A2A2E", "hover": "rgba(0,0,0,0.05)",
        "sel_bg": "#C4401F", "on_accent": "#FFFFFF", "accent_ui": "#E0522D", "accent_text": "#B93A1F",
        "accent_soft": "rgba(224,82,45,0.12)", "ok": "#1A7F37", "bad": "#C5221F",
        "seg_bg": "#E4E2E0", "seg_text": "#2F2F33", "seg_hover": "#D9D7D5",
        "entry_bg": "#FFFFFF", "entry_border": "#8E8E93", "entry_text": "#1D1D1F", "placeholder": "#6B6B70",
        "switch_off": "#8A8A8F", "slider": "#FFFFFF", "sep": "rgba(0,0,0,0.08)",
        "btn_bg": "#FFFFFF", "btn_text": "#1D1D1F", "btn_border": "#8E8E93", "btn_hover": "#F0EFEE",
        "disabled": "#6B6B70", "dot": "#C9C7C5", "log_bg": "#1D1D1F", "log_text": "#EDEDED",
        "trough": "#D6D4D2", "badge_rec_bg": "rgba(224,82,45,0.12)", "badge_rec_text": "#B33A1E",
    },
    "dark": {
        "bg": "#1C1C1E", "text": "#F2F2F7", "sidebar": "#232326", "sidebar_border": "rgba(255,255,255,0.08)",
        "card": "#2C2C2E", "card_border": "rgba(255,255,255,0.07)", "card_shadow": "rgba(0,0,0,0.35)",
        "muted": "#AEAEB2", "card_title": "#A6A6AB", "nav_label": "#E5E5EA", "hover": "rgba(255,255,255,0.07)",
        "sel_bg": "#C4401F", "on_accent": "#FFFFFF", "accent_ui": "#FF7A5C", "accent_text": "#FF9076",
        "accent_soft": "rgba(255,122,92,0.16)", "ok": "#4CC36A", "bad": "#FF7066",
        "seg_bg": "#3A3A3C", "seg_text": "#E5E5EA", "seg_hover": "#454548",
        "entry_bg": "#1F1F21", "entry_border": "#7C7C82", "entry_text": "#F2F2F7", "placeholder": "#9A9AA0",
        "switch_off": "#7C7C82", "slider": "#F2F2F7", "sep": "rgba(255,255,255,0.08)",
        "btn_bg": "#3A3A3C", "btn_text": "#F2F2F7", "btn_border": "#7C7C82", "btn_hover": "#454548",
        "disabled": "#8E8E93", "dot": "#55555A", "log_bg": "#111113", "log_text": "#E5E5EA",
        "trough": "#48484A", "badge_rec_bg": "rgba(255,122,92,0.18)", "badge_rec_text": "#FF9A82",
    },
}

# (foreground token, background token, minimum ratio, what)
CONTRAST_PAIRS = [
    ("text", "bg", 4.5, "page title / body on window"), ("text", "card", 4.5, "row titles on cards"),
    ("muted", "bg", 4.5, "subtitles, footer"), ("muted", "card", 4.5, "row descriptions"),
    ("muted", "sidebar", 4.5, "sidebar footer / version"), ("card_title", "bg", 4.5, "card section titles"),
    ("nav_label", "sidebar", 4.5, "sidebar items"), ("on_accent", "sel_bg", 4.5, "selected sidebar item / seg / primary"),
    ("accent_text", "bg", 4.5, "onboarding step label"), ("accent_text", "card", 4.5, "accent text on cards"),
    ("ok", "card", 4.5, "ok badge"), ("bad", "card", 4.5, "error badge"),
    ("seg_text", "seg_bg", 4.5, "segmented control"), ("entry_text", "entry_bg", 4.5, "entry text"),
    ("placeholder", "entry_bg", 4.5, "placeholder"), ("entry_border", "card", 3.0, "entry boundary"),
    ("btn_text", "btn_bg", 4.5, "secondary button"), ("btn_border", "card", 3.0, "secondary button boundary"),
    ("switch_off", "card", 3.0, "switch track (off)"), ("accent_ui", "card", 3.0, "switch on / focus ring / icons"),
    ("disabled", "card", 3.0, "disabled text (exempt, kept readable)"), ("log_text", "log_bg", 4.5, "doctor log"),
    ("badge_rec_text", "card", 4.5, "Recommended badge"),
]

CSS_TEMPLATE = """
* { font-family: "Inter", "Cantarell", sans-serif; }
window.od { background-color: @bg; color: @text; }
window.od label { color: @text; }
window.od .od-sidebar { background-color: @sidebar; border-right: 1px solid @sidebar_border; }
window.od .od-brand { font-size: 15px; font-weight: 700; color: @text; }
window.od .od-brand-sub { font-size: 11px; color: @muted; }
window.od .od-nav, window.od .od-nav list, window.od list.od-nav { background-color: transparent; background-image: none; }
window.od .od-nav row { border-radius: 8px; padding: 0; margin: 1px 10px; background: transparent; }
window.od .od-nav row:hover { background-color: @hover; }
window.od .od-nav row:selected, .od-nav row:selected:hover { background-color: @sel_bg; }
window.od .od-nav row:selected label { color: @on_accent; }
window.od .od-nav-icon { font-family: "DejaVu Sans", sans-serif; font-size: 14px; color: @accent_ui; min-width: 22px; }
window.od .od-nav row:selected .od-nav-icon { color: @on_accent; }
window.od .od-nav-label { font-size: 13px; font-weight: 500; color: @nav_label; }
window.od .od-title { font-size: 24px; font-weight: 700; color: @text; }
window.od .od-subtitle { font-size: 13px; color: @muted; }
window.od .od-card { background-color: @card; border-radius: 12px; border: 1px solid @card_border;
           box-shadow: 0 1px 2px @card_shadow, 0 4px 14px @card_shadow; }
window.od .od-card-title { font-size: 11px; font-weight: 600; color: @card_title; letter-spacing: 0.6px; }
window.od .od-row-title { font-size: 13px; font-weight: 600; color: @text; }
window.od .od-row-desc { font-size: 12px; color: @muted; }
window.od .od-sep { background-color: @sep; min-height: 1px; }
window.od .od-badge-ok { color: @ok; font-weight: 600; font-size: 12px; }
window.od .od-badge-bad { color: @bad; font-weight: 600; font-size: 12px; }
window.od .od-badge-info { color: @muted; font-size: 12px; }
window.od .od-badge-rec { color: @badge_rec_text; background-color: @badge_rec_bg; border-radius: 9px; padding: 1px 8px;
                font-size: 10.5px; font-weight: 700; letter-spacing: 0.3px; }
button.od-primary { background-image: none; background-color: @sel_bg; color: @on_accent; border: none;
                    border-radius: 8px; padding: 6px 16px; font-weight: 600; box-shadow: 0 1px 2px rgba(196,64,31,0.35); }
button.od-primary:hover { background-color: #B23A1C; }
button.od-primary label { color: @on_accent; }
button.od-primary:disabled { background-color: @seg_bg; }
button.od-primary:disabled label { color: @disabled; }
button.od-secondary, togglebutton.od-secondary, button.od-secondary:checked { background-image: none; background-color: @btn_bg;
                      color: @btn_text; border-radius: 8px; border: 1px solid @btn_border; padding: 5px 14px;
                      font-weight: 500; box-shadow: none; text-shadow: none; }
button.od-secondary label { color: @btn_text; }
button.od-secondary:hover { background-color: @btn_hover; }
button.od-secondary:disabled label { color: @disabled; }
window.od .od-seg button { background-image: none; background-color: @seg_bg; border: none; border-radius: 0; padding: 5px 14px;
                 color: @seg_text; font-weight: 500; box-shadow: none; text-shadow: none; min-height: 20px; }
window.od .od-seg button label { color: @seg_text; }
window.od .od-seg button:hover { background-color: @seg_hover; }
window.od .od-seg button:first-child { border-radius: 8px 0 0 8px; }
window.od .od-seg button:last-child { border-radius: 0 8px 8px 0; }
window.od .od-seg button:checked, .od-seg button:checked:hover { background-color: @sel_bg; color: @on_accent; }
window.od .od-seg button:checked label { color: @on_accent; }
switch { background-image: none; background-color: @switch_off; border: none; border-radius: 14px; color: transparent; }
switch:checked { background-color: @accent_ui; }
switch slider { background-image: none; background-color: @slider; border: none; border-radius: 12px; box-shadow: 0 1px 2px rgba(0,0,0,0.3); }
switch:disabled { opacity: 0.5; }
entry, spinbutton { border-radius: 8px; border: 1px solid @entry_border; background-image: none; background-color: @entry_bg;
        color: @entry_text; min-height: 26px; box-shadow: none; }
entry { padding: 4px 8px; }
spinbutton entry { border: none; background-color: transparent; }
spinbutton button { background-image: none; background-color: transparent; color: @entry_text; border: none; box-shadow: none; }
entry:focus, spinbutton:focus { border-color: @accent_ui; box-shadow: 0 0 0 2px @accent_soft; }
entry placeholder, entry .placeholder { color: @placeholder; }
entry:disabled { color: @disabled; }
combobox button, combobox button.combo { border-radius: 8px; background-image: none; background-color: @entry_bg;
        border: 1px solid @entry_border; color: @entry_text; box-shadow: none; text-shadow: none; }
combobox button label, combobox arrow { color: @entry_text; }
menu, .menu, .context-menu { background-color: @card; color: @text; }
menu menuitem { color: @text; }
menu menuitem:hover { background-color: @sel_bg; color: @on_accent; }
scale trough { background-color: @trough; border: none; min-height: 4px; border-radius: 2px; }
scale highlight { background-color: @accent_ui; border: none; }
scale slider { background-color: @slider; border: 1px solid @entry_border; border-radius: 50%; min-width: 16px; min-height: 16px; }
scale value { color: @muted; }
levelbar trough { background-color: @trough; background-image: none; border: none; border-radius: 4px; min-height: 8px; padding: 0; box-shadow: none; }
levelbar block.filled { background-color: @accent_ui; border-radius: 4px; }
levelbar block.empty { background-color: transparent; }
progressbar trough { background-color: @trough; border: none; border-radius: 5px; min-height: 8px; }
progressbar progress { background-color: @accent_ui; border: none; border-radius: 5px; min-height: 8px; }
progressbar.od-warn progress { background-color: #E8A300; }
progressbar.od-over progress { background-color: @bad; }
scrollbar { background-color: transparent; }
scrollbar slider { background-color: @dot; border-radius: 6px; min-width: 6px; }
window.od .od-step { font-size: 11px; font-weight: 600; color: @accent_text; letter-spacing: 0.8px; }
window.od .od-hero { font-size: 28px; font-weight: 700; color: @text; }
window.od .od-dot { color: @dot; font-size: 10px; }
window.od .od-dot-on { color: @accent_ui; font-size: 10px; }
textview.od-log text { background-color: @log_bg; color: @log_text; font-family: monospace; font-size: 11px; }
"""


def css_for(theme: str) -> str:
    """CSS with the palette substituted (longest token names first so @bg never eats @bg_x)."""
    pal = PALETTES["dark" if theme == "dark" else "light"]
    out = CSS_TEMPLATE
    for k in sorted(pal, key=len, reverse=True):
        out = out.replace("@" + k, pal[k])
    return out


CSS = css_for("light")      # v0.3 name kept for anything importing it


def _rgb(c: str) -> tuple[float, float, float]:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def contrast(fg: str, bg: str) -> float:
    """WCAG 2.x contrast ratio of two #RRGGBB colours."""
    def lum(c):
        def ch(v):
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = (ch(v) for v in _rgb(c))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    a, b = lum(fg), lum(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def blend(fg_rgba: str, bg: str) -> str:
    """'rgba(r,g,b,a)' over an opaque #RRGGBB -> #RRGGBB (for badge backgrounds)."""
    import re as _re

    m = _re.match(r"rgba\(\s*(\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\s*\)", fg_rgba)
    if not m:
        return fg_rgba
    r, g, b, a = int(m.group(1)), int(m.group(2)), int(m.group(3)), float(m.group(4))
    br, bgc, bb = (int(v * 255) for v in _rgb(bg))
    mix = lambda x, y: round(x * a + y * (1 - a))  # noqa: E731
    return "#%02X%02X%02X" % (mix(r, br), mix(g, bgc), mix(b, bb))


def resolve_theme(choice: str, prefer_dark: bool = False, theme_name: str = "", color_scheme: str = "") -> str:
    """'light' | 'dark' for a settings_theme value. System follows GTK's prefer-dark flag, a "*dark*" GTK theme
    name (XFCE sets it through xsettings, e.g. Greybird-dark / Adwaita-dark) or GNOME's color-scheme."""
    if choice in ("light", "dark"):
        return choice
    if prefer_dark or "dark" in (theme_name or "").lower() or (color_scheme or "").strip("'\" ") == "prefer-dark":
        return "dark"
    return "light"


def system_theme_inputs() -> tuple[bool, str, str]:
    prefer, name, scheme = False, "", ""
    try:
        from gi.repository import Gtk

        st = Gtk.Settings.get_default()
        if st is not None:
            prefer = bool(st.props.gtk_application_prefer_dark_theme)
            name = st.props.gtk_theme_name or ""
    except Exception:
        pass
    if not prefer and "dark" not in name.lower() and shutil.which("gsettings"):
        try:
            scheme = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                                    capture_output=True, text=True, timeout=1.5).stdout.strip()
        except Exception:
            scheme = ""
    return prefer, name, scheme


def register_fonts() -> None:
    """Make the bundled Inter available to GTK/Pango (fontconfig app font dir)."""
    try:
        fc = ctypes.CDLL("libfontconfig.so.1")
        fc.FcConfigAppFontAddDir.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        fc.FcConfigAppFontAddDir(None, str(FONT_DIR).encode())
    except Exception as e:  # pragma: no cover - host dependent
        log.debug("font registration failed: %s", e)


# --------------------------------------------------------------------------- persistence

class Store:
    """Live-save helper: values go to config.toml right away (debounced per key)."""

    def __init__(self, path: Path | None = None, on_saved: Callable[[str], None] | None = None):
        self.path = path or config_path()
        self.display_path = str(self.path).replace(str(Path.home()), "~", 1)
        self.cfg = load_config(self.path)
        self.on_saved = on_saved
        self.saved: list[tuple[str, Any]] = []

    def get(self, key: str, default=None):
        return getattr(self.cfg, key, default)

    def set(self, key: str, value: Any) -> None:
        setattr(self.cfg, key, value)
        table = "opendive"
        file_key = key
        if key == "api_key":
            table = "openai"
        elif key == "gemini_api_key":
            table, file_key = "gemini", "api_key"
        elif key == "base_url":
            table = "openai"
        try:
            persist_settings({file_key: value}, self.path, table=table)
            self.saved.append((key, value))
            if self.on_saved:
                self.on_saved(key)
        except Exception as e:
            log.warning("could not save %s: %s", key, e)


def validate_key(provider: str, key: str, base_url: str = "https://api.openai.com/v1") -> tuple[bool, str]:
    """Cheap authenticated call. Returns (ok, message)."""
    if not key.strip():
        return False, "No key entered"
    try:
        if provider == "gemini":
            from .gemini import make_client

            c = make_client(key.strip())
            cfg = load_config()
            fast = cfg.gemini_actions == "elements"
            c.models.get(model=cfg.gemini_elements_model if fast else cfg.gemini_action_model)
            return True, "Key works" if fast else "Key works · Gemini Computer Use model reachable"
        from openai import OpenAI

        c = OpenAI(api_key=key.strip(), base_url=base_url, max_retries=0, timeout=15)
        c.models.retrieve("gpt-live-1.2")
        return True, "Key works · gpt-live-1.2 reachable"
    except Exception as e:
        msg = str(e)
        if "401" in msg or "invalid" in msg.lower() or "API key not valid" in msg:
            return False, "Key rejected (check for typos)"
        if "404" in msg:
            return False, "Key works, but this project lacks the model"
        return False, msg[:90]


# --------------------------------------------------------------------------- UI

class SettingsWindow:
    def __init__(self, store: Store | None = None, onboarding: bool = False, offscreen: bool = False):
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk

        self.Gtk, self.Gdk, self.GLib = Gtk, Gdk, GLib
        register_fonts()
        self.store = store or Store()
        self._sys_inputs = system_theme_inputs()          # read before we touch prefer-dark ourselves
        self._css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self._css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.apply_theme()
        try:
            gs = Gtk.Settings.get_default()
            gs.connect("notify::gtk-theme-name", lambda *_: self._system_changed())
        except Exception:
            pass
        self.win = Gtk.OffscreenWindow() if offscreen else Gtk.Window(title="OpenDive Settings")
        self.win.get_style_context().add_class("od")
        if not offscreen:
            self.win.set_default_size(900, 720)
            self.win.set_size_request(760, 600)
            self.win.set_position(Gtk.WindowPosition.CENTER)
            icon = Path(__file__).resolve().parent.parent / "assets" / "opendive-256.png"
            if icon.exists():
                self.win.set_icon_from_file(str(icon))
        else:
            self.win.set_size_request(900, 720)
        self.status_labels: dict[str, Any] = {}
        self.root = Gtk.Stack()
        self.root.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.root.add_named(self._build_main(), "main")
        self.root.add_named(self._build_onboarding(), "onboarding")
        self.win.add(self.root)
        if offscreen:                      # previews: no animated transitions, capture the final state
            for st in (self.root, self.pages, self.ob):
                st.set_transition_duration(0)
                st.set_transition_type(Gtk.StackTransitionType.NONE)
        self.win.show_all()
        self.root.set_visible_child_name("onboarding" if onboarding else "main")

    # ---------------------------------------------------------------- theme (v0.4)
    def theme(self) -> str:
        return resolve_theme(self.store.get("settings_theme", "system") or "system", *self._sys_inputs)

    def apply_theme(self, choice: str | None = None) -> str:
        if choice is not None:
            self.store.cfg.settings_theme = choice
        t = self.theme()
        self._css.load_from_data(css_for(t).encode())
        try:   # stock widgets we don't style (menus, tooltips, file dialogs) follow along where the theme can
            self.Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", t == "dark")
        except Exception:
            pass
        self.current_theme = t
        return t

    def _system_changed(self) -> None:
        if (self.store.get("settings_theme") or "system") == "system":
            st = self.Gtk.Settings.get_default()
            name = st.props.gtk_theme_name or ""
            self._sys_inputs = (self._sys_inputs[0], name, self._sys_inputs[2])
            self.apply_theme()

    # ---------------------------------------------------------------- helpers
    def _label(self, text, cls=None, xalign=0.0, wrap=False, markup=False):
        Gtk = self.Gtk
        lab = Gtk.Label()
        (lab.set_markup if markup else lab.set_text)(text)
        lab.set_xalign(xalign)
        if wrap:
            lab.set_line_wrap(True)
            lab.set_max_width_chars(60)
        if cls:
            for c in cls.split():
                lab.get_style_context().add_class(c)
        return lab

    def _card(self, title: str | None, rows: list):
        Gtk = self.Gtk
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if title:
            t = self._label(title.upper(), "od-card-title")
            t.set_margin_start(4)
            outer.pack_start(t, False, False, 0)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class("od-card")
        for i, r in enumerate(rows):
            if i:
                sep = Gtk.Box()
                sep.get_style_context().add_class("od-sep")
                sep.set_margin_start(16)
                card.pack_start(sep, False, False, 0)
            card.pack_start(r, False, False, 0)
        outer.pack_start(card, False, False, 0)
        return outer

    def _badge(self, text: str = "Recommended"):
        b = self._label(text, "od-badge-rec", xalign=0.5)
        b.set_valign(self.Gtk.Align.CENTER)
        return b

    def _row(self, title: str, desc: str | None, control=None, badge: str | None = None):
        Gtk = self.Gtk
        row = Gtk.Box(spacing=16)
        row.set_margin_start(16)
        row.set_margin_end(16)
        row.set_margin_top(11)
        row.set_margin_bottom(11)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_valign(Gtk.Align.CENTER)            # v0.4: title-only rows line up with their control
        if badge:
            tb = Gtk.Box(spacing=8)
            tb.pack_start(self._label(title, "od-row-title"), False, False, 0)
            tb.pack_start(self._badge(badge), False, False, 0)
            text.pack_start(tb, False, False, 0)
        else:
            text.pack_start(self._label(title, "od-row-title"), False, False, 0)
        if desc:
            text.pack_start(self._label(desc, "od-row-desc", wrap=True), False, False, 0)
        row.pack_start(text, True, True, 0)
        if control is not None:
            control.set_valign(Gtk.Align.CENTER)
            row.pack_end(control, False, False, 0)
        return row

    def _switch(self, key: str):
        sw = self.Gtk.Switch()
        sw.set_active(bool(self.store.get(key)))
        sw.connect("notify::active", lambda w, _p: self.store.set(key, w.get_active()))
        return sw

    def _combo(self, key: str, options: list[tuple[str, str]], on_change=None):
        c = self.Gtk.ComboBoxText()
        cur = str(self.store.get(key))
        ids = [o[0] for o in options]
        if cur not in ids:
            options = options + [(cur, cur)]
        for oid, label in options:
            c.append(oid, label)
        c.set_active_id(cur)

        def changed(w):
            v = w.get_active_id()
            if v is not None and v != str(self.store.get(key)):
                self.store.set(key, v)
                if on_change:
                    on_change(v)
        c.connect("changed", changed)
        return c

    def _segmented(self, key: str, options: list[tuple[str, str]], on_change=None):
        Gtk = self.Gtk
        box = Gtk.Box()
        box.get_style_context().add_class("od-seg")
        group = None
        cur = str(self.store.get(key))
        for oid, label in options:
            b = Gtk.RadioButton.new_with_label_from_widget(group, label)
            b.set_mode(False)
            group = group or b
            b.set_active(oid == cur)

            def toggled(w, oid=oid):
                if w.get_active() and oid != str(self.store.get(key)):
                    self.store.set(key, oid)
                    if on_change:
                        on_change(oid)
            b.connect("toggled", toggled)
            box.pack_start(b, False, False, 0)
        return box

    def _spin(self, key: str, lo: float, hi: float, step: float, digits: int = 0):
        sp = self.Gtk.SpinButton.new_with_range(lo, hi, step)
        sp.set_digits(digits)
        sp.set_value(float(self.store.get(key)))
        sp.connect("value-changed", lambda w: self.store.set(key, int(w.get_value()) if digits == 0 else round(w.get_value(), digits)))
        return sp

    def _entry(self, key: str, width: int = 26, secret: bool = False, placeholder: str = ""):
        e = self.Gtk.Entry()
        e.set_width_chars(width)
        e.set_text(str(self.store.get(key) or ""))
        e.set_placeholder_text(placeholder)
        if secret:
            e.set_visibility(False)
        e.connect("focus-out-event", lambda w, _e: (w.get_text() != str(self.store.get(key) or "") and
                                                    self.store.set(key, w.get_text().strip()), False)[1])
        e.connect("activate", lambda w: self.store.set(key, w.get_text().strip()))
        return e

    def _button(self, text: str, cb, primary: bool = False):
        b = self.Gtk.Button(label=text)
        b.get_style_context().add_class("od-primary" if primary else "od-secondary")
        b.connect("clicked", lambda *_: cb())
        return b

    def _page(self, title: str, subtitle: str, cards: list):
        Gtk = self.Gtk
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_start(32)
        box.set_margin_end(32)
        box.set_margin_top(28)
        box.set_margin_bottom(28)
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        head.pack_start(self._label(title, "od-title"), False, False, 0)
        head.pack_start(self._label(subtitle, "od-subtitle", wrap=True), False, False, 0)
        box.pack_start(head, False, False, 0)
        for c in cards:
            box.pack_start(c, False, False, 0)
        sc.add(box)
        return sc

    # ---------------------------------------------------------------- main window
    def _build_main(self):
        Gtk = self.Gtk
        paned = Gtk.Box()
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.get_style_context().add_class("od-sidebar")
        side.set_size_request(224, -1)
        brand = Gtk.Box(spacing=10)
        brand.set_margin_start(18)
        brand.set_margin_top(20)
        brand.set_margin_bottom(16)
        icon = Path(__file__).resolve().parent.parent / "assets" / "opendive-64.png"
        if icon.exists():
            from gi.repository import GdkPixbuf

            img = Gtk.Image.new_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(str(icon), 34, 34, True))
            brand.pack_start(img, False, False, 0)
        bt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bt.pack_start(self._label("OpenDive", "od-brand"), False, False, 0)
        bt.pack_start(self._label(f"Settings · v{__version__}", "od-brand-sub"), False, False, 0)
        brand.pack_start(bt, False, False, 0)
        side.pack_start(brand, False, False, 0)
        nav = Gtk.ListBox()
        nav.get_style_context().add_class("od-nav")
        nav.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.pages = Gtk.Stack()
        self.pages.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.pages.set_transition_duration(120)
        builders = {"general": self._p_general, "skills": self._p_skills, "provider": self._p_provider, "keys": self._p_keys,
                    "voice": self._p_voice, "speed": self._p_speed, "overlay": self._p_overlay,
                    "calibration": self._p_calibration, "shortcuts": self._p_shortcuts, "about": self._p_about}
        self._rows = {}
        for sid, label, glyph in SECTIONS:
            row = Gtk.ListBoxRow()
            hb = Gtk.Box(spacing=8)
            hb.set_margin_start(10)
            hb.set_margin_top(7)
            hb.set_margin_bottom(7)
            hb.pack_start(self._label(glyph, "od-nav-icon", xalign=0.5), False, False, 0)
            hb.pack_start(self._label(label, "od-nav-label"), False, False, 0)
            row.add(hb)
            row.sid = sid
            nav.add(row)
            self._rows[sid] = row
            self.pages.add_named(builders[sid](), sid)
        nav.connect("row-selected", lambda _n, r: r is not None and self.pages.set_visible_child_name(r.sid))
        nav.select_row(self._rows["general"])
        side.pack_start(nav, True, True, 0)
        foot = self._label("Changes save automatically", "od-brand-sub")
        foot.set_margin_start(20)
        foot.set_margin_bottom(14)
        side.pack_end(foot, False, False, 0)
        paned.pack_start(side, False, False, 0)
        paned.pack_start(self.pages, True, True, 0)
        self.nav = nav
        return paned

    def show_section(self, sid: str) -> None:
        self.nav.select_row(self._rows[sid])
        self.pages.set_visible_child_name(sid)

    # ---------------------------------------------------------------- pages
    def _p_general(self):
        autostart = Path.home() / ".config" / "autostart" / "opendive.desktop"
        sw = self.Gtk.Switch()
        sw.set_active(autostart.exists())
        sw.connect("notify::active", lambda w, _p: self._set_autostart(w.get_active()))
        setup = self._button("Run setup again", lambda: self.root.set_visible_child_name("onboarding"))
        return self._page("General", "How OpenDive looks, starts, spends and talks back to you.", [
            self._card("Appearance", [
                self._row("Theme", "System follows your desktop theme (dark GTK / XFCE themes switch it to Dark).",
                          self._segmented("settings_theme", [("system", "System"), ("light", "Light"), ("dark", "Dark")],
                                          lambda v: self.apply_theme(v))),
            ]),
            self._spend_card(),
            self._card("Startup", [
                self._row("Start OpenDive at login", "Adds OpenDive to your session's autostart.", sw),
                self._row("First-run setup", "Key, microphone, compositor and calibration, step by step.", setup),
            ]),
            self._card("Replies", [
                self._row("Reply style", "Silent on-screen bubbles (like Skydive), spoken replies, or both.",
                          self._segmented("reply_mode", [("bubbles", "Bubbles"), ("voice", "Voice"), ("both", "Both")])),
                self._row("Session cost pill", "Shows a live cost estimate next to the Listening pill.",
                          self._switch("show_cost_pill")),
            ]),
        ])

    def _spend_card(self):
        """v0.4 daily spend cap: today's spend (from usage.json) with a progress bar, and the cap itself."""
        Gtk = self.Gtk
        from .spend import read_usage, status_for

        bar = Gtk.ProgressBar()
        bar.set_size_request(220, -1)
        bar.set_valign(Gtk.Align.CENTER)
        lab = self._label("", "od-row-desc")
        gem = self.store.get("provider") == "gemini" and not (self.store.get("price_gemini_in_per_m") or
                                                              self.store.get("price_gemini_out_per_m"))

        def refresh():
            st = status_for(read_usage(), self.store.get("daily_spend_cap_usd"), self.store.get("daily_token_cap"), gem)
            bar.set_fraction(min(1.0, st.fraction))
            for c in ("od-warn", "od-over"):
                bar.get_style_context().remove_class(c)
            if st.state in ("warn", "over"):
                bar.get_style_context().add_class("od-" + st.state)
            lab.set_text(("Cap off · " + st.used_label + " today") if st.state == "off" else
                         st.text + (" · paused until midnight" if st.state == "over" else ""))
            return True
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        col.pack_start(bar, False, False, 0)
        col.pack_start(lab, False, False, 0)
        refresh()
        self._spend_refresh = refresh
        if not isinstance(self.win, Gtk.OffscreenWindow):
            self.GLib.timeout_add_seconds(5, refresh)
        cap = self._spin("daily_spend_cap_usd", 0, 100, 0.5, digits=2)
        cap.connect("value-changed", lambda *_: refresh())
        rows = [self._row("Today", "Resets at midnight. At 80% you get a quiet heads-up; at 100% OpenDive pauses.", col),
                self._row("Daily spend cap (USD)", "0 turns the cap off. Raise it any time to keep going today.", cap)]
        if gem:
            tok = self._spin("daily_token_cap", 0, 50_000_000, 100_000)
            tok.connect("value-changed", lambda *_: refresh())
            rows.append(self._row("Daily token cap (Gemini)", "Gemini has no prices configured, so the cap counts tokens.", tok))
        return self._card("Daily spend", rows)

    def _p_skills(self):
        """v0.4 teach mode: saved skills with delete buttons."""
        Gtk = self.Gtk
        from .teach import SkillStore

        store = SkillStore()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._skills_box = box

        def fill():
            for ch in box.get_children():
                box.remove(ch)
            items = store.list()
            if not items:
                box.pack_start(self._wrap_row(self._label("No skills yet. Say or type “watch me”, do the task once, then "
                                                          "say “done, call it morning routine”.", "od-row-desc", wrap=True)),
                               False, False, 0)
            for i, it in enumerate(items):
                if i:
                    sep = Gtk.Box()
                    sep.get_style_context().add_class("od-sep")
                    sep.set_margin_start(16)
                    box.pack_start(sep, False, False, 0)
                import time as _t

                when = _t.strftime("%b %d", _t.localtime(it["created"])) if it["created"] else ""
                box.pack_start(self._row(it["name"], f"{it['steps']} steps · recorded {when} · say “do {it['name']}”",
                                         self._button("Delete", lambda n=it["name"]: (store.delete(n), fill()))),
                               False, False, 0)
            box.show_all()
        fill()
        card = self._card("Saved skills", [box])
        how = self._card("How it works", [self._wrap_row(self._label(
            "Teach: say “watch me” (or “teach: name”), do the task, then “done, call it …”. The pill shows Recording… "
            "in Ember. Replay: “do <name>”, or pick it in the command palette. Every click is found again on the "
            "current screen by its name, text or look; if it can't be found, the action model does that step from its "
            "description. Recorded coordinates are never clicked blind. Recording needs X11.", "od-row-desc", wrap=True))])
        return self._page("Skills", "Things you taught OpenDive by showing it once.", [card, how])

    def _p_provider(self):
        Gtk = self.Gtk
        self._prov_note = self._label("", "od-row-desc", wrap=True)
        openai_models = [(m, f"{model_label(m)}  ·  {m}" + ("  ·  Recommended" if is_recommended(m) else ""))
                         for m in self.store.get("models")]
        gem_models = [(m, m) for m in self.store.get("gemini_models")]

        def prov_changed(v):
            self._prov_note.set_text(self._prov_text())
        self._prov_note.set_text(self._prov_text())
        return self._page("Provider & Models", "Choose who powers OpenDive. Gemini replaces OpenAI completely when "
                          "selected (voice, screen and actions); nothing is mixed.", [
            self._card("Provider", [
                self._row("AI provider", "Takes effect the next time OpenDive starts.",
                          self._segmented("provider", [("openai", "OpenAI"), ("gemini", "Gemini")], prov_changed)),
                self._wrap_row(self._prov_note),
            ]),
            self._card("OpenAI", [
                self._row("Action model", "GPT-6.1 Terra is recommended: the most precise clicks. Luna is 10x cheaper "
                          "with set-of-marks grounding.", self._combo("action_model", openai_models), badge="Terra recommended"),
                self._row("Voice model", "Live voice + screen video over WebRTC.", self._entry("live_model", 16)),
                self._row("Zoom-refine model", "Empty = same as the action model.", self._entry("refine_model", 16, placeholder="same as action")),
            ]),
            self._card("Gemini", [
                self._row("Computer Use model", "Gemini model with the Computer Use tool.",
                          self._combo("gemini_action_model", gem_models)),
                self._row("Live model", "Gemini Live API (voice + screen frames).", self._entry("gemini_live_model", 16)),
            ]),
        ])

    def _prov_text(self) -> str:
        if self.store.get("provider") == "gemini":
            return "Gemini Live hears you and sees your screen (1 frame/s); Gemini Computer Use clicks and types. " \
                   "Needs a Gemini API key. Free-tier rate limits are retried automatically."
        return "GPT-Live-1.2 hears you and sees your screen; GPT-6.1 Terra (or Luna) clicks and types."

    def _wrap_row(self, widget):
        widget.set_margin_start(16)
        widget.set_margin_end(16)
        widget.set_margin_top(4)
        widget.set_margin_bottom(12)
        return widget

    def _key_row(self, title: str, key: str, provider: str, placeholder: str):
        Gtk = self.Gtk
        box = Gtk.Box(spacing=8)
        e = self._entry(key, 30, secret=True, placeholder=placeholder)
        show = Gtk.ToggleButton(label="Show")
        show.get_style_context().add_class("od-secondary")
        show.connect("toggled", lambda w: e.set_visibility(w.get_active()))
        status = self._label("", "od-badge-info")
        self.status_labels[key] = status

        def check():
            self.store.set(key, e.get_text().strip())
            status.set_text("Checking…")
            status.get_style_context().remove_class("od-badge-ok")
            status.get_style_context().remove_class("od-badge-bad")

            def work():
                ok, msg = validate_key(provider, e.get_text(), self.store.get("base_url"))
                self.GLib.idle_add(lambda: (status.set_text(msg), status.get_style_context().add_class(
                    "od-badge-ok" if ok else "od-badge-bad"), False)[-1])
            threading.Thread(target=work, daemon=True).start()
        box.pack_start(e, False, False, 0)
        box.pack_start(show, False, False, 0)
        box.pack_start(self._button("Validate", check, primary=True), False, False, 0)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        col.pack_start(box, False, False, 0)
        col.pack_start(status, False, False, 0)
        has = bool(self.store.get(key))
        status.set_text("Saved key found" if has else "No key saved yet")
        return self._row(title, None, col), check

    def _p_keys(self):
        r1, _ = self._key_row("OpenAI API key", "api_key", "openai", "sk-…")
        r2, _ = self._key_row("Gemini API key", "gemini_api_key", "gemini", "AIza…")
        env = []
        if os.environ.get("OPENAI_API_KEY"):
            env.append("OPENAI_API_KEY")
        if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            env.append("GEMINI_API_KEY")
        note = ("Environment variables override the file: " + ", ".join(env)) if env else \
            f"Stored in {self.store.display_path} (permissions 600)."
        return self._page("API keys", "Keys stay on this computer. Validation makes one tiny request.", [
            self._card("Keys", [r1, r2]),
            self._card("Advanced", [self._row("OpenAI base URL", "Only change this for a proxy or compatible server.",
                                              self._entry("base_url", 26)),
                                    self._wrap_row(self._label(note, "od-row-desc", wrap=True))]),
        ])

    def _p_voice(self):
        Gtk = self.Gtk
        voices = [(v, v.capitalize()) for v in ("marin", "cedar", "alloy", "ash", "coral", "sage", "verse")]
        lvl = Gtk.LevelBar()
        lvl.set_size_request(160, 8)
        lvl.set_valign(Gtk.Align.CENTER)
        lvl.set_min_value(0)
        lvl.set_max_value(1)
        self._mic_level = lvl
        test = self._button("Test microphone", lambda: self._mic_test(lvl))
        mic = Gtk.Box(spacing=10)
        mic.pack_start(lvl, False, False, 0)
        mic.pack_start(test, False, False, 0)
        return self._page("Voice & Replies", "What OpenDive hears and how it answers.", [
            self._card("Microphone", [
                self._row("Input device", "Empty = system default.", self._device_combo()),
                self._row("Level", "Speak for two seconds; the bar should move.", mic),
            ]),
            self._card("Voice", [
                self._row("OpenAI voice", "Used when replies are spoken.", self._combo("voice", voices)),
                self._row("Gemini voice", "Prebuilt Live voice name (empty = default).", self._entry("gemini_voice", 14)),
                self._row("Short acknowledgements", "Let the voice model say a quick \"on it\".",
                          self._switch("acknowledge_delegations")),
            ]),
        ])

    def _device_combo(self):
        opts = [("", "System default")]
        try:
            import sounddevice as sd

            for i, d in enumerate(sd.query_devices()):
                if d.get("max_input_channels", 0) > 0:
                    opts.append((d["name"], d["name"][:40]))
        except Exception:
            pass
        c = self.Gtk.ComboBoxText()
        cur = self.store.get("input_device") or ""
        for oid, label in opts:
            c.append(oid, label)
        c.set_active_id(cur if cur in [o[0] for o in opts] else "")
        c.connect("changed", lambda w: self.store.set("input_device", w.get_active_id() or ""))
        return c

    def _mic_test(self, lvl) -> None:
        def work():
            try:
                import numpy as np
                import sounddevice as sd

                rec = sd.rec(int(2 * 16000), samplerate=16000, channels=1, dtype="int16")
                for i in range(20):
                    sd.sleep(100)
                    seg = rec[max(0, i * 1600 - 1600):i * 1600 + 1]
                    v = float(np.sqrt(np.mean((seg.astype(np.float32) / 32768) ** 2))) * 6 if seg.size else 0.0
                    self.GLib.idle_add(lvl.set_value, min(1.0, v))
                sd.wait()
            except Exception as e:
                log.warning("mic test failed: %s", e)
            self.GLib.idle_add(lvl.set_value, 0.0)
        threading.Thread(target=work, daemon=True).start()

    def _p_speed(self):
        return self._page("Speed & Accuracy", "Faster where it is safe, careful where it matters.", [
            self._card("Speed", [
                self._row("Mode", "Default keeps zoom-refine and full verification; Fastest skips refine.",
                          self._segmented("speed", [("default", "Default"), ("fastest", "Fastest")])),
                self._row("Start while I'm still talking", "\"open youtube, umm…\" opens YouTube during the umm; "
                          "the rest queues up. Early clicks wait until the target is confirmed.", self._switch("early_start")),
                self._row("Instant local commands", "Open apps/sites, scroll, press keys, volume - no AI round trip.",
                          self._switch("fast_path")),
                self._row("Keep connections warm", "Pre-connects to the AI while you speak.", self._switch("warm_connections")),
            ]),
            self._card("Accuracy", [
                self._row("Grounding", "Auto: off for Terra (proven path), marks for Luna, snapping for Gemini.",
                          self._combo("grounding", [("auto", "Auto"), ("off", "Off"), ("snap", "Snap"), ("marks", "Marks")])),
                self._row("Zoom-refine", "Smart: only when the target is small or ambiguous.",
                          self._combo("zoom_refine_policy", [("smart", "Smart"), ("always", "Always")])),
                self._row("Precompute marks", "Find buttons on screen while you speak.", self._switch("precompute_marks")),
            ]),
            self._card("CPU", [
                self._row("Video encoder", "Auto uses your Intel GPU (VAAPI) and falls back to light software encoding.",
                          self._combo("video_encoder", [("auto", "Auto"), ("vaapi", "VAAPI"), ("software", "Software")])),
                self._row("Send video only on change", "Static screens cost almost nothing.", self._switch("video_on_change")),
                self._row("Change-driven capture", "Uses XDamage: no screenshots while nothing changes.",
                          self._switch("capture_damage")),
                self._row("Video frame rate", "While you talk or a task runs.", self._spin("video_fps", 1, 15, 1)),
                self._row("Low-CPU defaults", "Resets video/capture rates to the v0.3 values.",
                          self._button("Apply", self._low_cpu)),
            ]),
        ])

    def _low_cpu(self) -> None:
        d = Config()
        for k in ("capture_fps", "video_fps", "video_fps_idle", "video_max_width", "video_idle_width", "overlay_idle_fps"):
            self.store.set(k, getattr(d, k))

    def _p_overlay(self):
        Gtk = self.Gtk
        sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.8, 1.6, 0.05)
        sc.set_value(float(self.store.get("overlay_scale")))
        sc.set_size_request(180, -1)
        sc.set_draw_value(True)
        sc.set_digits(2)
        sc.connect("value-changed", lambda w: self.store.set("overlay_scale", round(w.get_value(), 2)))
        return self._page("Overlay", "The orb, the pill and OpenDive's own cursor.", [
            self._card("Look", [
                self._row("Size", "Scale of the orb and pill.", sc),
                self._row("Breathing orb while idle", "Off = the overlay draws nothing until something changes.",
                          self._switch("overlay_idle_animation")),
                self._row("Guide annotations fade after", "Seconds (pinned ones stay).", self._spin("guide_timeout_s", 2, 60, 1)),
                self._row("Live plan under the pill", "Multi-step tasks show a tiny checklist that ticks off as it goes.",
                          self._switch("live_plan")),
            ]),
            self._card("Cursor", [
                self._row("OpenDive's cursor", "Snap-back (default): borrows your pointer for a click and returns it "
                          "instantly. Own cursor (experimental): a second Ember pointer; can block typing in some apps.",
                          self._combo("cursor_mode", [("snapback", "Snap-back"), ("auto", "Own cursor (experimental)"),
                                                      ("mpx", "Own cursor only"), ("shared", "Shared (v0.2)")])),
            ]),
        ])

    def _p_calibration(self):
        from .geometry import Calibration
        from .main import _cal_path_for

        rows = []
        models = list(self.store.get("models")) + list(self.store.get("gemini_models"))
        for m in dict.fromkeys(models):
            cal = Calibration.load(_cal_path_for(m))
            desc = (f"{cal.rms_px:.1f} px rms after correction · {cal.points} points · {cal.screen_w}x{cal.screen_h}"
                    if cal else "Not calibrated yet")
            rows.append(self._row(m, desc, self._button("Calibrate", lambda m=m: self._calibrate(m))))
        return self._page("Calibration", "Measures how each model clicks on your screen and corrects it (~20 s, "
                          "don't touch the mouse).", [self._card("Models", rows)])

    def _calibrate(self, model: str) -> None:
        try:
            subprocess.Popen([sys.executable, "-m", "opendive", "calibrate", "--action-model", model],
                             start_new_session=True)
        except Exception as e:
            log.warning("could not start calibration: %s", e)

    def _p_shortcuts(self):
        return self._page("Shortcuts", "Global keys (GTK accelerator syntax, e.g. <Super><Shift>space). "
                          "Changes apply the next time OpenDive starts.", [
            self._card("Keys", [
                self._row("Start / stop listening", None, self._entry("hotkey", 20)),
                self._row("Type a request", None, self._entry("text_hotkey", 20)),
                self._row("Command palette", "Spotlight-style box with recent commands and skills.",
                          self._entry("palette_hotkey", 20)),
                self._row("Stop the running task", "Press Esc twice quickly, say \"stop\", or click the pill's stop button.",
                          None),
            ]),
        ])

    def _p_about(self):
        Gtk = self.Gtk
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.get_style_context().add_class("od-log")
        tv.set_size_request(-1, 180)
        tv.set_left_margin(10)
        tv.set_top_margin(8)
        tv.get_buffer().set_text("Press Run to check microphone, compositor, keys, Wayland pieces and more.")
        sw = Gtk.ScrolledWindow()
        sw.set_size_request(-1, 180)
        sw.add(tv)

        def run_doctor():
            buf = tv.get_buffer()
            buf.set_text("Running opendive doctor…\n")

            def work():
                try:
                    out = subprocess.run([sys.executable, "-m", "opendive", "doctor"], capture_output=True, text=True,
                                         timeout=60).stdout
                except Exception as e:
                    out = str(e)
                self.GLib.idle_add(buf.set_text, out)
            threading.Thread(target=work, daemon=True).start()
        return self._page("About", f"OpenDive {__version__} · open-source voice computer use for Ubuntu (X11 and Wayland) · GPL-3.0", [
            self._card("Check", [self._row("System check", "Runs `opendive doctor`.", self._button("Run", run_doctor)),
                                 self._wrap_row(sw)]),
            self._card("Files", [self._row("Config", str(config_path()).replace(str(Path.home()), "~", 1), None),
                                 self._row("Calibrations, skills, usage", str(config_dir()).replace(str(Path.home()), "~", 1),
                                           None)]),
        ])

    def _set_autostart(self, on: bool) -> None:
        dst = Path.home() / ".config" / "autostart" / "opendive.desktop"
        src = Path(__file__).resolve().parent.parent / "packaging" / "opendive.desktop"
        try:
            if on:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(src.read_text() if src.exists() else
                               "[Desktop Entry]\nType=Application\nName=OpenDive\nExec=opendive\nIcon=opendive\n")
            elif dst.exists():
                dst.unlink()
        except OSError as e:
            log.warning("autostart change failed: %s", e)

    # ---------------------------------------------------------------- onboarding
    def _build_onboarding(self):
        Gtk = self.Gtk
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.ob = Gtk.Stack()
        self.ob.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.ob.set_transition_duration(180)
        self._ob_steps = ["welcome", "key", "mic", "compositor", "calibrate"]
        self.ob.add_named(self._ob_welcome(), "welcome")
        self.ob.add_named(self._ob_key(), "key")
        self.ob.add_named(self._ob_mic(), "mic")
        self.ob.add_named(self._ob_compositor(), "compositor")
        self.ob.add_named(self._ob_calibrate(), "calibrate")
        outer.pack_start(self.ob, True, True, 0)
        bar = Gtk.Box(spacing=10)
        bar.set_margin_start(40)
        bar.set_margin_end(40)
        bar.set_margin_bottom(28)
        self._dots = Gtk.Box(spacing=6)
        for _ in self._ob_steps:
            self._dots.pack_start(self._label("●", "od-dot"), False, False, 0)
        bar.pack_start(self._dots, False, False, 0)
        self._back = self._button("Back", lambda: self._ob_go(-1))
        self._next = self._button("Continue", lambda: self._ob_go(1), primary=True)
        bar.pack_end(self._next, False, False, 0)
        bar.pack_end(self._back, False, False, 0)
        outer.pack_end(bar, False, False, 0)
        self._ob_update()
        return outer

    def _ob_page(self, step: str, title: str, text: str, body=None):
        Gtk = self.Gtk
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_start(80)
        box.set_margin_end(80)
        box.set_margin_top(56)
        box.pack_start(self._label(step.upper(), "od-step"), False, False, 0)
        box.pack_start(self._label(title, "od-hero", wrap=True), False, False, 0)
        box.pack_start(self._label(text, "od-subtitle", wrap=True), False, False, 0)
        if body is not None:
            body.set_margin_top(14)
            box.pack_start(body, False, False, 0)
        return box

    def _ob_welcome(self):
        Gtk = self.Gtk
        hero = Gtk.Box(spacing=18)
        icon = Path(__file__).resolve().parent.parent / "assets" / "opendive-256.png"
        if icon.exists():
            from gi.repository import GdkPixbuf

            hero.pack_start(Gtk.Image.new_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(str(icon), 112, 112, True)),
                            False, False, 0)
        points = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for t in ("Talk to your desktop - OpenDive sees the screen and does the clicking.",
                  "Your mouse stays yours: OpenDive moves its own Ember cursor.",
                  "Stop any time: Esc twice, say \"stop\", or the pill's stop button."):
            points.pack_start(self._label("•  " + t, "od-row-desc", wrap=True), False, False, 0)
        hero.pack_start(points, True, True, 0)
        return self._ob_page("Welcome", "Let's set up OpenDive", "Four quick steps: your API key, the microphone, "
                             "the compositor and a 20-second click calibration.", hero)

    def _ob_key(self):
        Gtk = self.Gtk
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.pack_start(self._segmented("provider", [("openai", "OpenAI"), ("gemini", "Gemini")],
                                        lambda v: self._ob_key_swap()), False, False, 0)
        self._ob_key_stack = Gtk.Stack()
        r1, c1 = self._key_row("OpenAI API key", "api_key", "openai", "sk-…")
        r2, c2 = self._key_row("Gemini API key", "gemini_api_key", "gemini", "AIza…")
        self._ob_key_stack.add_named(self._card(None, [r1]), "openai")
        self._ob_key_stack.add_named(self._card(None, [r2]), "gemini")
        body.pack_start(self._ob_key_stack, False, False, 0)
        self.GLib.idle_add(self._ob_key_swap)
        return self._ob_page("Step 1", "Connect your AI provider", "OpenAI uses GPT-Live + Terra. Gemini uses Gemini "
                             "Live + Computer Use instead. The key is validated with one tiny request.", body)

    def _ob_key_swap(self):
        self._ob_key_stack.set_visible_child_name(self.store.get("provider"))
        return False

    def _ob_mic(self):
        Gtk = self.Gtk
        lvl = Gtk.LevelBar()
        lvl.set_size_request(320, 10)
        lvl.set_min_value(0)
        lvl.set_max_value(1)
        box = Gtk.Box(spacing=12)
        box.pack_start(lvl, False, False, 0)
        box.pack_start(self._button("Test microphone", lambda: self._mic_test(lvl), primary=True), False, False, 0)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        col.pack_start(box, False, False, 0)
        col.pack_start(self._card(None, [self._row("Input device", "Empty = system default.", self._device_combo())]),
                       False, False, 0)
        return self._ob_page("Step 2", "Check your microphone", "Click Test and say a few words. Headphones avoid echo "
                             "if you turn on spoken replies.", col)

    def _ob_compositor(self):
        Gtk = self.Gtk
        status = self._label("", "od-badge-info", wrap=True)

        def refresh():
            try:
                from .desktop import compositor_advice, detect

                di = detect()
                if di.compositor:
                    status.set_text(f"Compositor running ({di.compositor_name or di.wm or 'ok'}) - the overlay will be "
                                    "transparent.")
                    status.get_style_context().add_class("od-badge-ok")
                else:
                    status.set_text("No compositor: " + (compositor_advice(di) or "enable one for a transparent overlay"))
                    status.get_style_context().add_class("od-badge-bad")
            except Exception as e:
                status.set_text(f"Could not check: {e}")
            return False

        def fix():
            try:
                from .desktop import enable_xfwm4_compositing

                ok, msg = enable_xfwm4_compositing()
                status.set_text(msg)
            except Exception as e:
                status.set_text(str(e))
            self.GLib.timeout_add(1200, refresh)
        row = Gtk.Box(spacing=10)
        row.pack_start(self._button("Check again", refresh), False, False, 0)
        row.pack_start(self._button("Turn on (XFCE)", fix, primary=True), False, False, 0)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        col.pack_start(status, False, False, 0)
        col.pack_start(row, False, False, 0)
        self.GLib.idle_add(refresh)
        return self._ob_page("Step 3", "Transparent overlay", "OpenDive's orb and cursor float above your apps. That "
                             "needs a compositor (xfwm4's is built in).", col)

    def _ob_calibrate(self):
        Gtk = self.Gtk
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        col.pack_start(self._label("Numbered targets appear on screen; the AI clicks them and OpenDive learns its "
                                   "offset. Don't touch the mouse for about 20 seconds.", "od-row-desc", wrap=True),
                       False, False, 0)
        b = Gtk.Box(spacing=10)
        b.pack_start(self._button("Calibrate now", lambda: self._calibrate(
            self.store.get("gemini_action_model") if self.store.get("provider") == "gemini" else self.store.get("action_model")),
            primary=True), False, False, 0)
        b.pack_start(self._label("You can also do this later from the tray menu.", "od-badge-info"), False, False, 0)
        col.pack_start(b, False, False, 0)
        return self._ob_page("Step 4", "Calibrate clicks", "A one-time measurement that makes clicks land exactly "
                             "where they should on your screen.", col)

    def _ob_go(self, d: int) -> None:
        i = self._ob_steps.index(self.ob.get_visible_child_name()) + d
        if i < 0:
            return
        if i >= len(self._ob_steps):
            self.store.set("settings_first_run_done", True)
            self.root.set_visible_child_name("main")
            return
        self.ob.set_visible_child_name(self._ob_steps[i])
        self._ob_update()

    def _ob_update(self) -> None:
        cur = self.ob.get_visible_child_name() or "welcome"
        i = self._ob_steps.index(cur)
        for j, dot in enumerate(self._dots.get_children()):
            ctx = dot.get_style_context()
            ctx.remove_class("od-dot-on")
            ctx.remove_class("od-dot")
            ctx.add_class("od-dot-on" if j <= i else "od-dot")
        self._back.set_sensitive(i > 0)
        self._next.set_label("Finish" if i == len(self._ob_steps) - 1 else "Continue")

    def show_onboarding_step(self, step: str) -> None:
        self.root.set_visible_child_name("onboarding")
        self.ob.set_visible_child_name(step)
        self._ob_update()


def run_settings(onboarding: bool = False) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("opendive settings needs a desktop session", file=sys.stderr)
        return 2
    from gi.repository import GLib

    GLib.set_prgname("opendive")
    GLib.set_application_name("OpenDive Settings")
    sw = SettingsWindow(onboarding=onboarding)
    sw.win.connect("destroy", lambda *_: Gtk.main_quit())
    Gtk.main()
    return 0


def render_settings_previews(out_dir: str | Path, tmp_config: Path | None = None, themes=("light", "dark"),
                             sections: list[str] | None = None) -> list[Path]:
    """Render every settings page (and the setup screen) offscreen in each theme to PNGs (needs a display,
    e.g. xvfb-run): settings-<theme>-<page>.png."""
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cfgp = tmp_config or (out / ".preview-config.toml")
    if not cfgp.exists():
        cfgp.write_text('[openai]\napi_key = "sk-preview"\n[opendive]\n')
    shots = []

    import time as _t

    import cairo

    def pump(n=30):
        for _ in range(n):
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
            _t.sleep(0.01)

    def snap(sw, path: Path):
        pump()
        a = sw.win.get_allocation()
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, a.width), max(1, a.height))
        cr = cairo.Context(surf)
        sw.win.draw(cr)
        surf.write_to_png(str(path))
        shots.append(path)

    for theme in themes:
        store = Store(cfgp)
        store.display_path = "~/.config/opendive/config.toml"
        store.cfg.settings_theme = theme
        sw = SettingsWindow(store, offscreen=True)
        pump()
        for sid in sections or [x[0] for x in SECTIONS]:
            sw.show_section(sid)
            snap(sw, out / f"settings-{theme}-{sid}.png")
        sw.show_onboarding_step("key")
        snap(sw, out / f"settings-{theme}-onboarding.png")
        sw.win.destroy()
        pump(5)
    try:
        cfgp.unlink()
    except OSError:
        pass
    return shots
