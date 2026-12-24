"""Command palette (v0.4): a Spotlight-style typed box, centred on screen, in the Ember glass style.

* Opens on a global hotkey (palette_hotkey, default Super+Space) or from the tray / pill menu.
* Shows recent commands and saved teach-mode skills; Up/Down choose, Enter sends, Esc closes.
* Focus: it takes keyboard focus only while open. Before showing it remembers the active window; after Enter or
  Esc it destroys itself and re-activates that window (X11 _NET_ACTIVE_WINDOW, like a pager would), so typing
  continues where it was. If the user clicks somewhere else (focus-out) it just closes and never steals focus back.
* Replies are the usual silent bubbles: the palette only hands the text to Backend.submit_text.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Callable

log = logging.getLogger("opendive.palette")

MAX_HISTORY = 30
MAX_ROWS = 7


def history_path() -> Path:
    from .config import config_dir

    return config_dir() / "history.json"


def load_history(path: Path | None = None) -> list[str]:
    try:
        d = json.loads((path or history_path()).read_text())
        return [str(x) for x in d if str(x).strip()][:MAX_HISTORY]
    except (OSError, ValueError, TypeError):
        return []


def add_history(text: str, path: Path | None = None) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return load_history(path)
    h = [text] + [x for x in load_history(path) if x.lower() != text.lower()]
    h = h[:MAX_HISTORY]
    p = path or history_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".history-")
        with os.fdopen(fd, "w") as fh:
            json.dump(h, fh)
        os.replace(tmp, p)
    except OSError as e:
        log.debug("could not save palette history: %s", e)
    return h


def build_rows(query: str, history: list[str], skills: list[str], limit: int = MAX_ROWS) -> list[tuple[str, str]]:
    """[(kind, text)] shown under the entry: saved skills first (as "do <name>"), then recent commands,
    filtered by the typed text (case-insensitive substring)."""
    q = query.strip().lower()
    rows: list[tuple[str, str]] = []
    for s in skills:
        if not q or q in s.lower() or q in f"do {s}".lower():
            rows.append(("skill", s))
    for h in history:
        if not q or q in h.lower():
            rows.append(("recent", h))
    return rows[:limit]


def row_command(kind: str, text: str) -> str:
    return f"do {text}" if kind == "skill" else text


# --------------------------------------------------------------------------- focus handling

class FocusKeeper:
    """Remembers the window that had focus before the palette opened and gives focus back to it.

    get_active() -> window id | None, activate(id) -> None. X11 implementations below; on Wayland both are
    no-ops because the compositor returns focus to the previous surface when ours is destroyed."""

    def __init__(self, get_active: Callable[[], int | None] | None = None, activate: Callable[[int], None] | None = None,
                 own: Callable[[], set] | None = None):
        self.get_active = get_active or (lambda: None)
        self.activate = activate or (lambda wid: None)
        self.own = own or (lambda: set())
        self.saved: int | None = None

    def remember(self) -> None:
        try:
            wid = self.get_active()
        except Exception:
            wid = None
        self.saved = wid if wid and wid not in self.own() else None

    def restore(self) -> bool:
        wid, self.saved = self.saved, None
        if not wid:
            return False
        try:
            self.activate(wid)
            return True
        except Exception as e:
            log.debug("focus restore failed: %s", e)
            return False

    def forget(self) -> None:
        self.saved = None


def x11_active_window() -> int | None:
    from Xlib import X, display

    d = display.Display()
    try:
        prop = d.screen().root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
        return int(prop.value[0]) if prop and len(prop.value) and prop.value[0] else None
    finally:
        d.close()


def x11_activate(wid: int, timestamp: int = 0) -> None:
    """EWMH activation request with source = pager (2): xfwm4's focus-stealing prevention honours it."""
    from Xlib import X, display, protocol

    d = display.Display()
    try:
        root = d.screen().root
        win = d.create_resource_object("window", wid)
        ev = protocol.event.ClientMessage(window=win, client_type=d.intern_atom("_NET_ACTIVE_WINDOW"),
                                          data=(32, [2, timestamp or X.CurrentTime, 0, 0, 0]))
        root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()
    finally:
        d.close()


def default_focus_keeper() -> FocusKeeper:
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return FocusKeeper()          # even under XWayland: X11 only knows X clients, the compositor restores focus
    return FocusKeeper(x11_active_window, x11_activate)


# --------------------------------------------------------------------------- GTK window

PALETTE_CSS = b"""
#od-palette { background: transparent; }
#od-palette .od-pal-card { background-color: rgba(252, 251, 250, 0.96); border-radius: 18px;
    border: 1px solid rgba(255, 107, 74, 0.28);
    box-shadow: 0 10px 22px rgba(0,0,0,0.22), 0 1px 4px rgba(0,0,0,0.12), inset 0 1px 0 rgba(255,255,255,0.9); }
#od-palette entry { font-family: Inter, Cantarell, sans-serif; font-size: 19px; color: #1D1D1F;
    background: transparent; border: none; box-shadow: none; padding: 4px 2px; caret-color: #FF6B4A; min-height: 30px; }
#od-palette entry placeholder, #od-palette entry .placeholder { color: #6E6E73; }
#od-palette .od-pal-orb { color: #FF6B4A; font-size: 20px; }
#od-palette .od-pal-sep { background-color: rgba(0,0,0,0.07); min-height: 1px; }
#od-palette list, #od-palette row { background: transparent; }
#od-palette row { border-radius: 10px; padding: 0; margin: 0 6px; }
#od-palette row:selected { background-color: rgba(255, 107, 74, 0.13); }
#od-palette .od-pal-text { font-family: Inter, Cantarell, sans-serif; font-size: 13.5px; color: #1D1D1F; }
#od-palette .od-pal-kind { font-family: Inter, Cantarell, sans-serif; font-size: 11px; font-weight: 600; color: #6E6E73; }
#od-palette .od-pal-kind-skill { color: #B93A1F; }
#od-palette .od-pal-hint { font-family: Inter, Cantarell, sans-serif; font-size: 11px; color: #6E6E73; }
#od-palette .od-pal-icon { font-family: "DejaVu Sans", sans-serif; font-size: 13px; color: #8A8A90; min-width: 18px; }
#od-palette .od-pal-icon-skill { color: #FF6B4A; }
"""


class CommandPalette:
    """GTK main-thread object. open() shows it; on_submit(text) is called after it closed and focus went back."""

    WIDTH = 620

    def __init__(self, on_submit: Callable[[str], None], skills: Callable[[], list[str]] | None = None,
                 focus: FocusKeeper | None = None, offscreen: bool = False, history_file: Path | None = None,
                 submit_delay_ms: int = 120):
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk

        self.Gtk, self.Gdk, self.GLib = Gtk, Gdk, GLib
        try:
            from .settings_app import register_fonts

            register_fonts()                               # bundled Inter
        except Exception:
            pass
        self.on_submit = on_submit
        self.skills = skills or (lambda: [])
        self.focus = focus if focus is not None else (FocusKeeper() if offscreen else default_focus_keeper())
        self.offscreen = offscreen
        self.history_file = history_file
        # the window manager needs a moment to re-focus the previous window: instant fast-path commands
        # ("press enter") must not land before it does
        self.submit_delay_ms = submit_delay_ms
        self.win = None
        self.entry = None
        self.listbox = None
        self._rows: list[tuple[str, str]] = []
        self.closed_reason = ""
        css = Gtk.CssProvider()
        css.load_from_data(PALETTE_CSS)
        self._css = css
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    @property
    def is_open(self) -> bool:
        return self.win is not None

    def toggle(self) -> None:
        if self.is_open:
            self.close("toggle")
        else:
            self.open()

    def open(self) -> None:
        Gtk, Gdk = self.Gtk, self.Gdk
        if self.win is not None:
            self.win.present()
            return
        if not self.offscreen:
            self.focus.remember()
        w = Gtk.OffscreenWindow() if self.offscreen else Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        w.set_name("od-palette")
        if not self.offscreen:
            w.set_title("OpenDive")
            w.set_decorated(False)
            w.set_keep_above(True)
            w.set_skip_taskbar_hint(True)
            w.set_skip_pager_hint(True)
            w.set_resizable(False)
            w.set_type_hint(Gdk.WindowTypeHint.DIALOG)
            screen = w.get_screen()
            visual = screen.get_rgba_visual()
            if visual is not None and screen.is_composited():
                w.set_visual(visual)
                w.set_app_paintable(True)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.set_border_width(34)                     # room for the card's shadow
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class("od-pal-card")
        card.set_size_request(self.WIDTH, -1)
        head = Gtk.Box(spacing=12)
        head.set_margin_start(18)
        head.set_margin_end(18)
        head.set_margin_top(14)
        head.set_margin_bottom(12)
        orb = Gtk.Label(label="●")
        orb.get_style_context().add_class("od-pal-orb")
        entry = Gtk.Entry()
        entry.set_placeholder_text("Ask OpenDive…  or “do <skill>”, “watch me”")
        entry.set_hexpand(True)
        head.pack_start(orb, False, False, 0)
        head.pack_start(entry, True, True, 0)
        card.pack_start(head, False, False, 0)
        sep = Gtk.Box()
        sep.get_style_context().add_class("od-pal-sep")
        card.pack_start(sep, False, False, 0)
        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        lb.set_margin_top(6)
        lb.set_margin_bottom(4)
        card.pack_start(lb, False, False, 0)
        hint = Gtk.Label(label="↵ send   ↑↓ choose   esc close")
        hint.get_style_context().add_class("od-pal-hint")
        hint.set_xalign(1.0)
        hint.set_margin_end(18)
        hint.set_margin_bottom(10)
        hint.set_margin_top(2)
        card.pack_start(hint, False, False, 0)
        outer.pack_start(card, False, False, 0)
        w.add(outer)
        self.win, self.entry, self.listbox = w, entry, lb
        self._refill("")
        entry.connect("changed", lambda e: self._refill(e.get_text()))
        entry.connect("activate", lambda e: self._activate())
        lb.connect("row-activated", lambda _l, r: self._activate(r.get_index()))
        w.connect("key-press-event", self._on_key)
        if not self.offscreen:
            w.connect("focus-out-event", self._on_focus_out)
        w.show_all()
        if not self.offscreen:
            self._place()
            self._present()
        entry.grab_focus()

    def _place(self) -> None:
        w = self.win
        display = self.Gdk.Display.get_default()
        mon = display.get_primary_monitor() or display.get_monitor(0)
        g = mon.get_geometry()
        ww, _ = w.get_size()
        w.move(int(g.x + (g.width - ww) / 2), int(g.y + g.height * 0.22))

    def _present(self) -> None:
        w = self.win
        try:                                            # xfwm4 focus-stealing prevention: use the X server time
            import gi

            gi.require_version("GdkX11", "3.0")
            from gi.repository import GdkX11

            gw = w.get_window()
            if isinstance(gw, GdkX11.X11Window):
                w.present_with_time(GdkX11.x11_get_server_time(gw))
                return
        except Exception:
            pass
        w.present()

    def _refill(self, query: str) -> None:
        Gtk = self.Gtk
        lb = self.listbox
        for ch in lb.get_children():
            lb.remove(ch)
        try:
            skills = list(self.skills())
        except Exception:
            skills = []
        self._rows = build_rows(query, load_history(self.history_file), skills)
        for kind, text in self._rows:
            row = Gtk.ListBoxRow()
            hb = Gtk.Box(spacing=10)
            hb.set_margin_start(12)
            hb.set_margin_end(12)
            hb.set_margin_top(7)
            hb.set_margin_bottom(7)
            icon = Gtk.Label(label="▶" if kind == "skill" else "↺")
            icon.get_style_context().add_class("od-pal-icon")
            if kind == "skill":
                icon.get_style_context().add_class("od-pal-icon-skill")
            lab = Gtk.Label(label=row_command(kind, text))
            lab.set_xalign(0.0)
            lab.set_ellipsize(3)                       # Pango.EllipsizeMode.END
            lab.get_style_context().add_class("od-pal-text")
            k = Gtk.Label(label="Skill" if kind == "skill" else "Recent")
            k.get_style_context().add_class("od-pal-kind")
            if kind == "skill":
                k.get_style_context().add_class("od-pal-kind-skill")
            hb.pack_start(icon, False, False, 0)
            hb.pack_start(lab, True, True, 0)
            hb.pack_end(k, False, False, 0)
            row.add(hb)
            lb.add(row)
        lb.show_all()
        lb.set_visible(bool(self._rows))
        if self.win is not None and not self.offscreen:
            self.win.resize(1, 1)                       # shrink to content as rows disappear

    def _on_key(self, _w, ev) -> bool:
        Gdk = self.Gdk
        if ev.keyval == Gdk.KEY_Escape:
            self.close("escape")
            return True
        if ev.keyval in (Gdk.KEY_Down, Gdk.KEY_Up) and self._rows:
            cur = self.listbox.get_selected_row()
            i = cur.get_index() if cur is not None else -1
            i = min(len(self._rows) - 1, i + 1) if ev.keyval == Gdk.KEY_Down else max(-1, i - 1)
            if i < 0:
                self.listbox.unselect_all()
            else:
                self.listbox.select_row(self.listbox.get_row_at_index(i))
            self.entry.grab_focus_without_selecting()
            return True
        return False

    def _on_focus_out(self, *_a) -> bool:
        # the user clicked another window: close, and do NOT pull focus back (they chose where to go)
        self.GLib.idle_add(lambda: (self.close("focus-out", restore=False), False)[1])
        return False

    def _activate(self, index: int | None = None) -> None:
        text = self.entry.get_text().strip() if self.entry is not None else ""
        if index is None:                          # Enter in the entry: a row chosen with the arrows wins
            sel = self.listbox.get_selected_row()
            index = sel.get_index() if sel is not None else None
        if index is not None and 0 <= index < len(self._rows):
            text = row_command(*self._rows[index])
        if not text:
            return
        self.close("submit")
        add_history(text, self.history_file)

        def send():
            try:
                self.on_submit(text)
            except Exception:
                log.exception("palette submit failed")
            return False
        if self.submit_delay_ms > 0 and not self.offscreen:
            self.GLib.timeout_add(self.submit_delay_ms, send)
        else:
            send()

    def close(self, reason: str = "", restore: bool = True) -> None:
        w, self.win = self.win, None
        self.closed_reason = reason
        if w is None:
            return
        w.hide()
        w.destroy()
        if restore and not self.offscreen:
            self.focus.restore()
        else:
            self.focus.forget()


def render_palette_preview(path: Path, history: list[str] | None = None, skills: list[str] | None = None,
                           query: str = "") -> Path:
    """Offscreen render of the palette over a soft desktop backdrop (for README / previews)."""
    import time as _t

    import gi

    gi.require_version("Gtk", "3.0")
    import cairo
    from gi.repository import Gtk

    tmp = Path(tempfile.mkdtemp()) / "history.json"
    tmp.write_text(json.dumps(history or []))
    pal = CommandPalette(lambda t: None, (lambda: skills or []), offscreen=True, history_file=tmp)
    pal.open()
    if query:
        pal.entry.set_text(query)
    if pal._rows:
        pal.listbox.select_row(pal.listbox.get_row_at_index(0))
    for _ in range(30):
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        _t.sleep(0.01)
    a = pal.win.get_allocation()
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, a.width, a.height)
    pal.win.draw(cairo.Context(surf))
    pal.close("preview")
    W, H = a.width + 260, a.height + 180
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(out)
    g = cairo.LinearGradient(0, 0, W, H)
    g.add_color_stop_rgb(0, 0.20, 0.24, 0.32)
    g.add_color_stop_rgb(1, 0.42, 0.33, 0.36)
    cr.set_source(g)
    cr.paint()
    cr.set_source_surface(surf, 130, 90)
    cr.paint()
    path.parent.mkdir(parents=True, exist_ok=True)
    out.write_to_png(str(path))
    return path
