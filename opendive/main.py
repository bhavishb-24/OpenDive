"""OpenDive entry point: wires capture, input, engine, live session, overlay, hotkeys, tray.

Threads:
  * GTK main loop (main thread): overlay, calibration board, tray, text entry
  * backend thread: one asyncio loop running the Live session (aiortc) and the action engine
  * capture thread, hotkey threads, audio callbacks
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import signal
import sys
import threading
from pathlib import Path

from . import __version__, bus
from .config import (SPEED_PROFILES, Config, action_prices, calibration_path, config_dir, config_path, grounding_mode,
                     load_config, model_info, model_label, persist_settings, write_sample_config)

log = logging.getLogger("opendive")


# --------------------------------------------------------------------------- backend (asyncio thread)

class Backend:
    quiet_typing = False                         # GUI hook: typing while paused runs the task without opening the microphone
    extra_command = None                         # GUI hook: (text) -> reply when the platform handled it (routines)
    _quiet = None
    _talk: list = []                             # requests and answers of the last minutes, for follow-ups
    provider = "openai"        # class defaults keep partially constructed Backends (tests, tools) consistent
    runner = None
    def __init__(self, cfg: Config, ui: bus.NullUi, text_only: bool = False, dry_run: bool = False):
        from .annotations import AnnotationLayer
        from .capture import ScreenCapture
        from .costs import CostMeter
        from .input import InputController
        from .platforms import current
        from .safety import ConfirmationGate

        plat = current()

        self.cfg, self.ui, self.text_only = cfg, ui, text_only
        self.provider = cfg.provider if cfg.provider in ("openai", "gemini") else "openai"
        self.loop = getattr(plat, "new_event_loop", asyncio.new_event_loop)()
        self.thread = threading.Thread(target=self._run_loop, name="opendive-backend", daemon=True)
        self.capture = ScreenCapture(plat.make_capture_backend(cfg.capture_backend, cfg.monitor, cfg.capture_fps),
                                     fps=cfg.capture_fps, damage=cfg.capture_damage, idle_fps=2,
                                     exclude=ui.exclusion_rects).start()
        p = cfg.profile
        snapback = False
        if dry_run:
            ib = plat.make_input_backend("dry-run")
        else:
            try:
                ib, snapback = plat.make_cursor_backend(cfg.cursor_mode, cfg.cursor_fallback_apps)
            except Exception as e:
                log.warning("cursor backend failed (%s); using the shared pointer", e)
                ib = plat.make_input_backend("auto")
        if hasattr(ib, "on_blocked"):
            ib.on_notice = ui.toast
            ib.on_blocked = lambda title: ui.toast(f"“{title[:40]}” runs as administrator, so Windows blocks OpenDive there")
        self.inp = InputController(ib, p.glide_ms, p.type_delay_ms, on_cursor=ui.agent_cursor, on_action=ui.action_pulse,
                                   snapback=snapback)
        self.annotations = AnnotationLayer(on_change=ui.redraw)
        self.gate = ConfirmationGate()
        self.costs = CostMeter.from_config(cfg, self.provider)
        cal = self._load_cal()
        snapper = None
        if cfg.use_atspi:
            try:
                snapper = plat.AccessibilitySnapper()
            except Exception:
                snapper = None
        self.grounder = None
        try:
            from .grounding import Grounder

            collect = (lambda: snapper.collect()) if (snapper is not None and getattr(snapper, "available", False)) else None
            self.grounder = Grounder(cfg.use_ocr, cfg.use_cv, collect, exclude=ui.exclusion_rects)
            log.info("grounding: ocr=%s cv=%s atspi=%s; mode for %s = %s", self.grounder.use_ocr, self.grounder.use_cv,
                     collect is not None, self.active_model(), grounding_mode(cfg, self.active_model()))
        except Exception as e:  # pragma: no cover - host dependent
            log.info("grounding unavailable: %s", e)
        self.client = self._make_client()
        if self.provider == "gemini":
            from .gemini import GeminiActionEngine

            engine_cls = GeminiActionEngine
        else:
            from .engine import ActionEngine as engine_cls
        self.engine = engine_cls(cfg, self.client, self.capture, self.inp, self.annotations, ui, self.gate,
                                 cal, snapper, self.costs, grounder=self.grounder)
        # v0.3: instant fast-path + early start / multi-intent queue
        self.runner = None
        if cfg.fast_path or cfg.early_start:
            from .fastpath import FastExecutor
            from .intents import IntentRunner

            make_fast = getattr(plat, "make_fast_executor", FastExecutor)
            fast = make_fast(self.inp, cfg.browser) if cfg.fast_path else None
            self.runner = IntentRunner(self.engine, fast, self.capture, ui)
        self._talk = []
        self.on_quit = None                      # GUI hook: "quit OpenDive", said or typed
        self.on_settings_changed = None          # GUI hook (tray radio items)
        ui.set_model(self.model_status())
        self.session = None
        self.speaker = None

    def active_model(self) -> str:
        return self.cfg.gemini_action_model if self.provider == "gemini" else self.cfg.action_model

    def model_list(self) -> list:
        return list(self.cfg.gemini_models if self.provider == "gemini" else self.cfg.models)

    def _make_client(self):
        if self.provider == "gemini":
            from google import genai

            return genai.Client(api_key=self.cfg.gemini_api_key)
        import httpx
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient

        # v0.3: keep TLS connections alive between tasks (httpx default keep-alive is 5 s: every new task paid
        # a fresh TCP+TLS handshake, ~150-400 ms on this hardware)
        http = DefaultAsyncHttpxClient(limits=httpx.Limits(max_connections=20, max_keepalive_connections=8,
                                                           keepalive_expiry=300.0))
        return AsyncOpenAI(api_key=self.cfg.api_key, base_url=self.cfg.base_url, max_retries=1, http_client=http)

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.gate.bind(self.loop)
        self.loop.run_forever()

    def start(self):
        self.thread.start()
        return self

    def call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    # -- session control (thread-safe wrappers)
    @property
    def active(self) -> bool:
        return self.session is not None

    def start_session(self):
        return self.call(self._start_session())

    async def _start_session(self):
        if self.session is not None:
            return
        from .live import LiveSession, TextSession, friendly_error

        self.engine.calibration = self._load_cal()
        if self.text_only:
            self.session = TextSession(self.engine, self.ui, runner=self.runner)
        else:
            from .media import Speaker

            # silent bubbles (default): the voice model's audio is received but never played, so no output stream
            self.speaker = (Speaker(self.cfg.output_device, level_cb=None)
                            if self.cfg.reply_mode in ("voice", "both") else None)
            if self.provider == "gemini":
                from .gemini import GeminiLiveSession

                self.session = GeminiLiveSession(self.cfg, self.engine, self.capture, self.ui, client=self.client,
                                                 runner=self.runner, speaker=self.speaker)
            else:
                self.session = LiveSession(self.cfg, self.engine, self.capture, self.ui, sdk_client=self.client,
                                           speaker=self.speaker, runner=self.runner)
        self.session.on_command = self.handle_command
        s = self.session
        s.on_lost = lambda why: asyncio.ensure_future(self._session_lost(s, why))
        try:
            await self.session.connect()
        except Exception as e:
            log.exception("could not start session")
            self.ui.toast(friendly_error(e))
            self.ui.set_status(bus.PAUSED)
            s, self.session = self.session, None
            try:
                await s.close()
            except Exception:
                pass

    async def _session_lost(self, s, why: str):
        """The session ended by itself (connection lost, idle): show it, instead of an orb that seems to listen."""
        if self.session is s:
            await self._end_session()
            self.ui.toast(why)

    def end_session(self):
        return self.call(self._end_session())

    async def _end_session(self):
        s, self.session = self.session, None
        if s is not None:
            await s.close()
        self.ui.set_status(bus.PAUSED)

    def toggle_session(self):
        if self.session is None:
            self.start_session()
        else:
            self.end_session()

    def stop_or_end(self):
        """Stop button / double Esc: stop the running task; if idle, end the session."""
        busy = self.engine.busy or (self.runner is not None and self.runner.busy)
        if self.session is not None and (busy or self.gate.waiting):
            if self.gate.waiting:
                self.gate.answer(False)
            self.loop.call_soon_threadsafe(self.session.stop_task)
        elif self.session is not None:
            self.end_session()
        elif self._quiet is not None and (busy or self.gate.waiting):
            if self.gate.waiting:
                self.gate.answer(False)
            self.loop.call_soon_threadsafe(self._quiet.stop_task)

    async def _submit_quiet(self, text: str):
        """One typed request with no voice session: no microphone, no session cost."""
        from .live import TextSession

        if self._quiet is not None:              # replaces the running request, or answers its question
            return self._quiet.submit_text(text)
        self.engine.calibration = self._load_cal()
        s = self._quiet = TextSession(self.engine, self.ui, runner=self.runner)
        s.history = self._talk
        s.on_command, s.loop = self.handle_command, asyncio.get_running_loop()
        self.gate.bind(s.loop)
        s.submit_text(text)
        await asyncio.sleep(0)
        while self.engine.busy or (self.runner is not None and self.runner.busy) or (s._task is not None and not s._task.done()):
            await asyncio.sleep(0.05)
        if self._quiet is s:
            self._quiet = None
            if self.session is None:
                self.ui.set_status(bus.PAUSED)

    def submit_text(self, text: str):
        async def go():
            if self.session is None and self.quiet_typing:
                return await self._submit_quiet(text)
            if self.session is None:
                await self._start_session()
            if self.session is not None:
                self.session.submit_text(text)
        return self.call(go())

    def confirm(self, approved: bool):
        self.gate.answer(approved)

    # -- settings (tray, right-click pill menu, voice/typed commands); persisted to config.toml
    def model_status(self) -> str:
        speed = "fastest" if self.cfg.speed == "fastest" else "default speed"
        return f"{self.active_model()} · {speed}"

    def _persist(self, updates: dict) -> None:
        try:
            persist_settings(updates)
        except Exception as e:
            log.warning("could not save %s to %s: %s", updates, config_path(), e)

    def set_speed(self, speed: str, persist: bool = True):
        if speed not in SPEED_PROFILES:
            return f"Unknown speed {speed}."
        self.cfg.speed = speed
        p = self.cfg.profile
        self.inp.glide_ms, self.inp.type_delay_ms = p.glide_ms, p.type_delay_ms
        msg = f"Speed: {speed}"
        self.ui.toast(msg)
        self.ui.set_model(self.model_status())
        if persist:
            self._persist({"speed": speed})
        if self.on_settings_changed:
            self.on_settings_changed()
        return msg

    def set_model(self, model: str, persist: bool = True) -> str:
        """Switch the action model; the running task picks it up on its next step (no restart)."""
        model = model.strip()
        if not model:
            return ""
        if model == self.active_model():
            msg = f"Already using {model_label(model)}."
            self.ui.toast(msg)
            return msg
        if self.provider == "gemini":
            self.cfg.gemini_action_model = model
            if model not in self.cfg.gemini_models:
                self.cfg.gemini_models = list(self.cfg.gemini_models) + [model]
            self.engine.calibration = self._load_cal(model)
            if persist:
                self._persist({"gemini_action_model": model})
            msg = f"Switched to {model}"
            self.ui.toast(msg)
            self.ui.set_model(self.model_status())
            if self.on_settings_changed:
                self.on_settings_changed()
            return msg
        self.cfg.action_model = model
        if model not in self.cfg.models:
            self.cfg.models = list(self.cfg.models) + [model]
        self.engine.calibration = self._load_cal(model)
        self.costs.set_prices(*action_prices(self.cfg, model))
        updates: dict = {"action_model": model}
        info = model_info(model)
        if info is not None and any(k.startswith("price_action_") for k in self.cfg.explicit):
            # keep explicit price lines in config.toml consistent with the model they now describe
            updates.update({"price_action_in_per_m": info.price_in, "price_action_cached_in_per_m": info.price_cached,
                            "price_action_out_per_m": info.price_out})
            self.cfg.price_action_in_per_m, self.cfg.price_action_cached_in_per_m, self.cfg.price_action_out_per_m = (
                info.price_in, info.price_cached, info.price_out)
            self.cfg.prices_for = model
        if persist:
            self._persist(updates)
        msg = f"Switched to {model_label(model)}"
        if self.engine.calibration is None:
            msg += " · calibrate it from the menu for best clicks"
        self.ui.toast(msg)
        self.ui.set_model(self.model_status())
        self.ui.set_cost(self.costs.label())
        log.info("%s; grounding=%s", msg, grounding_mode(self.cfg, model))
        if self.on_settings_changed:
            self.on_settings_changed()
        return msg

    def handle_command(self, text: str) -> str | None:
        """Local commands ("switch to luna", "fastest mode"). Returns the reply when handled."""
        from .commands import parse_command

        if self.extra_command is not None:
            reply = self.extra_command(text)
            if reply:
                return reply
        cmd = parse_command(text, self.model_list(), include_known=self.provider != "gemini")
        if cmd is not None and cmd.kind == "quit" and self.on_quit is not None:
            self.loop.call_later(1.2, self.on_quit)
            return "Closing OpenDive. Bye!"
        if cmd is None:
            return None
        if cmd.kind == "model":
            return self.set_model(cmd.value)
        if cmd.kind == "speed":
            return self.set_speed(cmd.value)
        return None

    def _load_cal(self, model: str | None = None):
        from .geometry import Calibration

        model = model or self.active_model()
        cal = Calibration.load(_cal_path_for(model))
        if cal is None:
            legacy = Calibration.load(calibration_path())          # v0.1 file (one model)
            if legacy is not None and legacy.model in ("", model):
                cal = legacy
                try:
                    legacy.save(_cal_path_for(model))              # migrate to the per-model file
                except OSError:
                    pass
        return cal

    async def calibrate(self, show=None, hide=None):
        from .calibration import run_calibration

        self.ui.set_status(bus.THINKING)
        self.ui.set_overlay_hidden(True)          # the orb/pill must not cover the top-centre ring
        await asyncio.sleep(0.15)
        try:
            cal = await run_calibration(self.capture, self.engine.locate, self.cfg.profile.model_max_width,
                                        self.active_model(), show, hide, progress=None)
        finally:
            self.ui.set_overlay_hidden(False)
        from .geometry import Calibration

        model = self.active_model()
        cal.save(_cal_path_for(model))
        legacy = Calibration.load(calibration_path())
        if self.provider == "openai" and (legacy is None or legacy.model in ("", model)):
            cal.save(calibration_path())          # v0.1 location, only for the same model (never clobber another's)
        self.engine.calibration = cal
        msg = (f"Calibrated {model}: raw error {getattr(cal, 'raw_mean_px', 0):.1f} px → "
               f"{cal.rms_px:.1f} px rms after correction ({cal.points} points)")
        log.info(msg)
        print(msg, file=sys.stderr)
        self.ui.toast(msg)
        self.ui.set_status(bus.LISTENING if self.session else bus.PAUSED)
        return cal

    def shutdown(self):
        try:
            self.call(self._end_session()).result(timeout=20)
        except Exception:
            pass
        self.capture.stop()
        if hasattr(self.inp.b, "close"):
            self.inp.b.close()
        remove = getattr(self.inp.b, "remove", None)       # MPX master: never leave it behind
        if remove is not None:
            try:
                remove()
            except Exception:
                pass
        self.loop.call_soon_threadsafe(self.loop.stop)


def _cal_path_for(model: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-._" else "_" for c in model)
    return config_dir() / f"calibration-{safe}.json"


# --------------------------------------------------------------------------- GTK app

def run_gui(cfg: Config, text_only: bool, dry_run: bool, calibrate_only: bool = False) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    GLib.set_prgname("opendive")             # WM_CLASS -> matches the .desktop file (dock icon)
    GLib.set_application_name("OpenDive")

    from .calibration import CalibrationWindow
    from .hotkeys import HotkeyManager
    from .overlay import Overlay, OverlayUi

    holder: dict = {}

    def pill_menu(event):
        menu = build_menu(holder["b"], holder["ui"], holder["cal"], compact=True)
        holder["pill_menu"] = menu           # keep a reference while it is shown
        overlay.menu_open = True             # don't raise the overlay above the menu while it is open
        menu.connect("deactivate", lambda *_: setattr(overlay, "menu_open", False))
        menu.popup_at_pointer(event)

    overlay = Overlay(cfg.accent, on_stop=lambda: holder["b"].stop_or_end(),
                      on_text=lambda t: holder["b"].submit_text(t),
                      on_confirm=lambda ok: holder["b"].confirm(ok), show_cost=cfg.show_cost_pill,
                      on_menu=pill_menu, renderer=cfg.overlay_renderer, max_fps=cfg.overlay_max_fps,
                      idle_fps=cfg.overlay_idle_fps, ui_scale=cfg.overlay_scale,
                      idle_animation=cfg.overlay_idle_animation)
    ui = OverlayUi(overlay)
    holder["ui"] = ui
    backend = Backend(cfg, ui, text_only=text_only, dry_run=dry_run).start()
    holder["b"] = backend
    overlay.annotations = backend.annotations
    calwin = CalibrationWindow()

    def gtk_sync(fn, *a):
        done = threading.Event()

        def run():
            fn(*a)
            done.set()
            return False
        GLib.idle_add(run)
        done.wait(5)

    def do_calibrate(then=None):
        region = backend.capture.region
        fut = backend.call(backend.calibrate(show=lambda board: gtk_sync(calwin.show, board, (region.x, region.y)),
                                             hide=lambda: gtk_sync(calwin.hide)))

        def done(f):
            try:
                f.result()
            except Exception as e:
                ui.toast(f"Calibration failed: {e}")
            if calibrate_only:
                GLib.idle_add(Gtk.main_quit)
            if then is not None:
                then()
        fut.add_done_callback(done)

    holder["cal"] = do_calibrate
    hk = HotkeyManager(
        {cfg.hotkey: backend.toggle_session, cfg.text_hotkey: ui.open_text_input},
        on_double_esc=backend.stop_or_end, injected_recently=backend.inp.injected_recently)
    hk.start()
    _make_tray(backend, ui, do_calibrate)

    if calibrate_only:
        ui.set_status(bus.THINKING)
        do_calibrate()
    else:
        cal = backend._load_cal()
        if cal is None or not cal.matches(backend.capture.region.width, backend.capture.region.height):
            ui.toast("First run: calibrating click accuracy (about 20 s)…")
            do_calibrate(then=backend.start_session)
        else:
            backend.start_session()

    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())
    GLib.timeout_add(250, lambda: True)   # let Python see SIGINT
    Gtk.main()
    hk.stop()
    backend.shutdown()
    return 0


def build_menu(backend: Backend, ui, do_calibrate, compact: bool = False):
    """Menu with model + speed radio groups (tray and right-click on the pill)."""
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    menu = Gtk.Menu()

    def item(label, cb):
        mi = Gtk.MenuItem(label=label)
        mi.connect("activate", lambda *_: cb())
        menu.append(mi)
        return mi

    def header(label):
        mi = Gtk.MenuItem(label=label)
        mi.set_sensitive(False)
        menu.append(mi)

    radios: dict = {}
    header("Action model" + ("  (Gemini)" if getattr(backend, "provider", "openai") == "gemini" else ""))
    group = None
    for m in backend.model_list():
        info = model_info(m)
        label = f"{info.label}  ({m})" if info else m
        r = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
        group = r
        r.set_active(m == backend.active_model())
        r.connect("toggled", lambda w, m=m: w.get_active() and m != backend.active_model() and backend.set_model(m))
        menu.append(r)
        radios[("model", m)] = r
    menu.append(Gtk.SeparatorMenuItem())
    header("Speed")
    group = None
    for sp, label in (("default", "Default (most accurate)"), ("fastest", "Fastest")):
        r = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
        group = r
        r.set_active(sp == backend.cfg.speed)
        r.connect("toggled", lambda w, sp=sp: w.get_active() and sp != backend.cfg.speed and backend.set_speed(sp))
        menu.append(r)
        radios[("speed", sp)] = r
    menu.append(Gtk.SeparatorMenuItem())
    if not compact:
        item("Start / stop listening  (Super+Shift+Space)", backend.toggle_session)
    item("Type a request…  (Super+Shift+T)", ui.open_text_input)
    item(f"Calibrate clicks for {model_label(backend.active_model())}", do_calibrate)
    item("Settings…", open_settings_window)
    if not compact:
        item("Quit OpenDive", Gtk.main_quit)
    menu.show_all()

    def sync():
        for (kind, val), r in radios.items():
            want = val == (backend.active_model() if kind == "model" else backend.cfg.speed)
            if r.get_active() != want and want:
                r.set_active(True)
    menu._opendive_sync = sync
    return menu


def open_settings_window():
    """Settings window from the tray / pill menu: a separate process, so a settings crash can't take the
    overlay down and GTK state stays independent."""
    import subprocess

    try:
        subprocess.Popen([sys.executable, "-m", "opendive", "settings"], start_new_session=True)
    except Exception as e:
        log.warning("could not open settings: %s", e)


def tray_host() -> str:
    """'sni' when a StatusNotifier host is running (AppIndicator works), else 'xembed' / 'none'."""
    try:
        from gi.repository import Gio, GLib

        bus_ = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus_.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                             GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)), GLib.VariantType("(b)"),
                             Gio.DBusCallFlags.NONE, 500, None)
        if res.unpack()[0]:
            return "sni"
    except Exception:
        pass
    try:
        from Xlib import display

        d = display.Display()
        owner = d.get_selection_owner(d.intern_atom(f"_NET_SYSTEM_TRAY_S{d.get_default_screen()}"))
        d.close()
        if owner:
            return "xembed"
    except Exception:
        pass
    return "none"


def _make_tray(backend: Backend, ui, do_calibrate):
    """Tray menu: AppIndicator when a StatusNotifier host runs (GNOME ext., XFCE statusnotifier plugin,
    KDE), else a classic Gtk.StatusIcon (XFCE/Xubuntu systray). Optional: everything is also on hotkeys / the pill."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk

        menu = build_menu(backend, ui, do_calibrate)
        backend.on_settings_changed = lambda: GLib.idle_add(lambda: (menu._opendive_sync(), False)[1])
        icon = _icon_path()
        host = tray_host()
        ind = None
        if host in ("sni", "none"):
            for name in ("AyatanaAppIndicator3", "AppIndicator3"):
                try:
                    gi.require_version(name, "0.1")
                    mod = __import__("gi.repository", fromlist=[name]).__dict__[name]
                    ind = mod.Indicator.new("opendive", str(icon) if icon else "input-mouse", mod.IndicatorCategory.APPLICATION_STATUS)
                    ind.set_status(mod.IndicatorStatus.ACTIVE)
                    ind.set_menu(menu)
                    ind.set_title("OpenDive")
                    break
                except Exception:
                    ind = None
        if ind is None:
            si = Gtk.StatusIcon.new_from_file(str(icon)) if icon else Gtk.StatusIcon.new_from_icon_name("input-mouse")
            si.set_tooltip_text("OpenDive")
            si.connect("popup-menu", lambda s, b, t: menu.popup(None, None, None, None, b, t))
            si.connect("activate", lambda *_: backend.toggle_session())
            ind = si
        log.info("tray: %s (host: %s)", type(ind).__name__, host)
        backend._tray = (ind, menu)  # keep references alive
    except Exception as e:
        log.info("tray unavailable: %s", e)


def _icon_path() -> Path | None:
    for p in (Path(__file__).resolve().parent.parent / "assets" / "opendive-64.png",
              Path.home() / ".local/share/icons/hicolor/64x64/apps/opendive.png"):
        if p.exists():
            return p
    return None


# --------------------------------------------------------------------------- headless / console

def run_console(cfg: Config, text_only: bool, dry_run: bool) -> int:
    ui = bus.ConsoleUi()
    backend = Backend(cfg, ui, text_only=True, dry_run=dry_run).start()
    backend.start_session().result(timeout=30)
    print("OpenDive (console, text mode). Type a request; 'stop' cancels; Ctrl+D quits.", file=sys.stderr)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            if line.lower() in ("stop", "cancel"):
                backend.stop_or_end()
                continue
            backend.submit_text(line)
    except KeyboardInterrupt:
        pass
    backend.shutdown()
    return 0


# --------------------------------------------------------------------------- doctor

def doctor(cfg: Config, fix: bool = False, overlay_test: bool = False) -> int:
    from .platforms import current

    ok = True
    platform_part = getattr(current(), "run_doctor", None)       # None: Linux, below

    def check(name, cond, hint=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'ok' if cond else '!!'}] {name}" + ("" if cond else f"  -> {hint}"))

    def info(name, value):
        print(f"  [..] {name}: {value}")

    print(f"OpenDive {__version__} doctor")
    check("Python >= 3.10", sys.version_info >= (3, 10), "install python3.10+")
    if platform_part is not None:
        platform_part(cfg, check, info)
    else:
        _doctor_linux_desktop(check, info, fix)
    if cfg.provider == "gemini":
        check("Gemini API key configured", bool(cfg.gemini_api_key), "export GEMINI_API_KEY=... or `opendive settings`")
    else:
        check("API key configured", bool(cfg.api_key), f"set it with `opendive settings` or edit {config_path()}")
    modules = [("mss", "pip install mss"), ("aiortc", "pip install aiortc"), ("av", "pip install av"),
               ("openai", "pip install -U openai"),
               ("sounddevice", "pip install sounddevice" + ("" if platform_part else "; sudo apt install libportaudio2"))]
    if platform_part is None:
        modules = [("gi", "sudo apt install python3-gi gir1.2-gtk-3.0 (and create the venv with --system-site-packages)"),
                   ("cairo", "sudo apt install python3-gi-cairo"), ("Xlib", "pip install python-xlib")] + modules
    else:
        modules += [("comtypes", "pip install comtypes"), ("PySide6", "pip install PySide6-Essentials")]
    for mod, hint in modules:
        try:
            __import__(mod)
            check(f"python module {mod}", True)
        except Exception:
            check(f"python module {mod}", False, hint)
    # ---- v0.2 optional pieces (missing ones degrade gracefully)
    from . import skin
    from .grounding import cv2_module, ocr_available

    check("skia-python (overlay renderer)", skin.available(),
          "pip install skia-python" + ("" if platform_part else " (needs libegl1); basic cairo overlay is used meanwhile")
          + f" ({skin.unavailable_reason()[:80]})")
    if skin.available():
        tf = skin.typeface("medium")
        info("overlay font", tf.getFamilyName())
        emoji = skin._fallback_for(0x1F600, "bold")
        info("emoji font", emoji.getFamilyName() if emoji else "none (sudo apt install fonts-noto-color-emoji)")
    check("OpenCV (icon/button detection)", cv2_module() is not None, "pip install opencv-python-headless")
    if platform_part is not None:
        info("text recognition (tesseract, optional)", "found" if ocr_available() else
             "not installed; button positions come from UI Automation (winget install UB-Mannheim.TesseractOCR)")
    else:
        check("tesseract OCR (text marks)", ocr_available(), "sudo apt install tesseract-ocr && pip install pytesseract")
    info("grounding", ", ".join(f"{m}: {grounding_mode(cfg, m)}" for m in cfg.models))
    if platform_part is None:
        _doctor_linux_input(cfg, check, info)
    else:
        info("provider", cfg.provider + (f" (actions: {cfg.gemini_action_model}, live: {cfg.gemini_live_model})"
                                         if cfg.provider == "gemini" else f" (actions: {cfg.action_model}, live: {cfg.live_model})"))
    for w in getattr(cfg, "load_warnings", []):
        check(f"config: {w}", False, f"fix it in {config_path()} or with `opendive settings`")
    if cfg.video_fps > 6 or cfg.capture_fps > 8:
        info("CPU tip", f"video_fps = {cfg.video_fps}, capture_fps = {cfg.capture_fps} in config.toml (v0.2 defaults); "
             "v0.3 defaults are 5 / 8 and use less CPU (Settings -> Speed & Accuracy -> Use low-CPU defaults)")
    try:
        import openai

        check("openai SDK has Live support", hasattr(openai.OpenAI(api_key="x"), "live"),
              "pip install -U openai (raw HTTP fallback is used otherwise)")
    except Exception:
        pass
    if cfg.provider == "gemini" and cfg.gemini_api_key:
        try:
            from google import genai

            gc = genai.Client(api_key=cfg.gemini_api_key)
            for m in dict.fromkeys([cfg.gemini_live_model, cfg.gemini_action_model]):
                try:
                    gc.models.get(model=m)
                    check(f"Gemini model access: {m}", True)
                except Exception as e:
                    check(f"Gemini model access: {m}", False, str(e)[:120])
        except ImportError:
            check("google-genai SDK", False, ".venv/bin/pip install google-genai")
    if cfg.provider == "openai" and cfg.api_key:
        try:
            from openai import OpenAI

            c = OpenAI(api_key=cfg.api_key, base_url=cfg.base_url)
            for m in dict.fromkeys([cfg.live_model, cfg.action_model, *cfg.models]):
                try:
                    c.models.retrieve(m)
                    check(f"model access: {m}", True)
                except Exception as e:
                    check(f"model access: {m}", False, str(e)[:120])
            from .livews import check_connection

            check_connection(cfg, check, info)
        except Exception as e:
            check("OpenAI API reachable", False, str(e)[:120])
    for m in cfg.models:
        p = _cal_path_for(m)
        legacy_ok = False
        if not p.exists() and calibration_path().exists():
            from .geometry import Calibration

            lc = Calibration.load(calibration_path())
            legacy_ok = lc is not None and lc.model in ("", m)
        if platform_part is not None:
            info(f"click calibration for {m}", "done" if p.exists() or legacy_ok else "not needed (optional, tray menu)")
            continue
        check(f"calibration for {m}", p.exists() or legacy_ok,
              f"runs automatically the first time you use it, or: opendive calibrate --action-model {m}")
    if overlay_test:
        res = overlay_selftest()
        check(f"overlay animates ({res.get('fps', 0):.0f} fps, driver: {res.get('mode')}, renderer: {res.get('renderer')})",
              res.get("fps", 0) >= 20, res.get("error") or "the overlay is not redrawing: see the log above")
    print("All good." if ok else "Some checks failed (see hints).")
    return 0 if ok else 1


def _doctor_linux_desktop(check, info, fix: bool) -> None:
    check("DISPLAY set", bool(os.environ.get("DISPLAY")), "run inside an X11 desktop session")
    st = os.environ.get("XDG_SESSION_TYPE", "")
    check(f"X11 session (XDG_SESSION_TYPE={st or '?'})", st in ("x11", ""),
          "log out and pick an Xorg session at the login screen (Xubuntu/XFCE is X11 by default)")
    # ---- desktop / window manager / compositor
    from .desktop import compositor_advice, detect, enable_xfwm4_compositing

    di = detect()
    info("desktop", f"{di.desktop or '?'} (session {di.session or '?'}, window manager {di.wm or '?'})")
    if di.is_xfce and di.xfwm4:
        info("xfwm4 settings", ", ".join(f"{k}={v}" for k, v in di.xfwm4.items()))
    if fix and not di.compositor and di.is_xfce:
        done, msg = enable_xfwm4_compositing()
        print(f"  [{'ok' if done else '!!'}] enable xfwm4 compositing: {msg}")
        if done:
            import time as _t

            _t.sleep(1.0)
            di = detect()
    check(f"compositor running (transparent overlay){' - ' + di.compositor_name if di.compositor_name else ''}",
          bool(di.compositor), compositor_advice(di) or "run a compositor")
    if di.is_xfce and di.xfwm4.get("vblank_mode") not in (None, "auto", "off", "xpresent", "glx"):
        info("xfwm4 vblank_mode", di.xfwm4.get("vblank_mode"))
    info("tray", {"sni": "StatusNotifier host found -> AppIndicator icon",
                  "xembed": "classic system tray (XFCE Status Tray / Notification Area) -> Gtk.StatusIcon",
                  "none": "no tray found (add the Status Tray Plugin to your panel; everything is also on the pill "
                          "right-click menu and hotkeys)"}.get(di.tray, di.tray or "?"))


def _doctor_linux_input(cfg: Config, check, info) -> None:
    try:
        from Xlib import display

        d = display.Display()
        check("XTEST extension", d.has_extension("XTEST"), "X server without XTEST; xdotool fallback will be used")
        check("RECORD extension (double-Esc stop)", d.has_extension("RECORD"), "double-Esc unavailable; use the stop button / hotkey")
        d.close()
    except Exception as e:
        check("connect to X server", False, str(e))
    check("ffmpeg (capture fallback, VAAPI video)", shutil.which("ffmpeg") is not None, "sudo apt install ffmpeg")
    # ---- v0.3
    info("provider", cfg.provider + (f" (actions: {cfg.gemini_action_model}, live: {cfg.gemini_live_model})"
                                    if cfg.provider == "gemini" else f" (actions: {cfg.action_model}, live: {cfg.live_model})"))
    for tool, why in (("xinput", "OpenDive's own cursor (MPX)"), ("wmctrl", "fast-path window commands"),
                      ("xdotool", "fast-path / input fallback"), ("xdg-open", "fast-path open URL"),
                      ("pactl", "fast-path volume")):
        check(f"{tool} ({why})", shutil.which(tool) is not None, f"sudo apt install {'pulseaudio-utils' if tool == 'pactl' else 'xdg-utils' if tool == 'xdg-open' else tool}")
    from .videoenc import vaapi_available

    ok_va, why_va = vaapi_available(cfg.vaapi_device)
    info("video encoder", f"VAAPI hardware H.264 available" if ok_va else
         f"software x264 (VAAPI: {why_va}; Intel: sudo apt install intel-media-va-driver i965-va-driver vainfo)")
    if shutil.which("xinput"):
        from .cursor import remove_stale_masters

        n = remove_stale_masters()
        if n:
            info("own cursor", f"removed {n} stale OpenDive pointer(s) left by a crash")
        if cfg.cursor_mode in ("auto", "mpx") and os.environ.get("DISPLAY"):
            try:
                from .cursor import MPXBackend

                b = MPXBackend()
                b.remove()
                check("own cursor (MPX second pointer)", True)
            except Exception as e:
                check("own cursor (MPX second pointer)", False, f"{str(e)[:100]} -> snap-back mode is used instead")


def overlay_selftest(seconds: float = 3.0) -> dict:
    """Show the overlay for a few seconds and measure how many frames it really paints."""
    from .platforms import platform_name

    if platform_name() == "windows":
        return _overlay_selftest_windows(seconds)
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk

        from .overlay import Overlay, OverlayUi

        o = Overlay()
        ui = OverlayUi(o)
        ui.set_status(bus.LISTENING)
        ui.toast("OpenDive overlay test")
        res: dict = {}

        def measure():
            res.update(fps=o.stats["draws"] / max(0.5, seconds - 0.5), mode=o.stats["mode"],
                       renderer="skia" if o.use_skia else "cairo", composited=o.composited)
            Gtk.main_quit()
            return False

        GLib.timeout_add(int(seconds * 1000), measure)
        Gtk.main()
        o.win.destroy()
        return res
    except Exception as e:
        return {"fps": 0, "mode": "?", "renderer": "?", "error": str(e)[:160]}


def _overlay_selftest_windows(seconds: float) -> dict:
    try:
        from .platforms.windows.overlay import WindowsOverlay, WindowsOverlayUi

        o = WindowsOverlay()
        ui = WindowsOverlayUi(o)
        ui.set_status(bus.THINKING)
        ui.toast("OpenDive overlay test")
        o.loop.later(seconds, o.loop.quit)
        o.loop.run()
        res = {"fps": o.stats["draws"] / max(0.5, seconds - 0.5), "mode": o.stats["mode"], "renderer": "skia"}
        o.close()
        return res
    except Exception as e:
        return {"fps": 0, "mode": "?", "renderer": "?", "error": str(e)[:160]}


# --------------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    from .platforms import current

    plat = current()
    getattr(plat, "prepare_process", lambda: None)()
    ap = argparse.ArgumentParser(prog="opendive", description="OpenDive - voice/text computer use for Windows and Ubuntu X11")
    ap.add_argument("command", nargs="?", default="run",
                    choices=["run", "calibrate", "doctor", "icon", "init-config", "version", "preview", "settings",
                             "migrate-config", "cleanup"])
    ap.add_argument("target", nargs="?", help="output dir for `icon` / `preview`")
    ap.add_argument("--text", action="store_true", help="text-only mode (no microphone, no GPT-Live)")
    ap.add_argument("--console", action="store_true", help="no overlay; read requests from stdin (implies --text)")
    ap.add_argument("--speed", choices=sorted(SPEED_PROFILES), help="fastest | default")
    ap.add_argument("--action-model", help="override action_model (e.g. gpt-6-luna) for this run / calibration")
    ap.add_argument("--dry-run", action="store_true", help="log actions instead of moving the real mouse/keyboard")
    ap.add_argument("--fix", action="store_true", help="doctor: enable the xfwm4 compositor if it is off")
    ap.add_argument("--overlay", action="store_true", help="doctor: open the overlay for 3 s and measure its frame rate")
    ap.add_argument("--cpu", action="store_true", help="doctor: measure CPU use over 10 s")
    ap.add_argument("--onboarding", action="store_true", help="settings: start with the first-run setup")
    ap.add_argument("--background", action="store_true", help="Windows: start quietly in the tray, listen on the shortcut")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = load_config()
    if args.speed:
        cfg.speed = args.speed
    if args.action_model:
        cfg.action_model = args.action_model
    cfg.debug = args.debug

    gui = getattr(plat, "run_gui", None)          # None: Linux, whose GTK app loop lives in this file
    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "init-config":
        print(write_sample_config())
        return 0
    if args.command == "icon":
        from .icon import write_icons

        for p in write_icons(Path(args.target or "assets"), cfg.accent):
            print(p)
        return 0
    if args.command == "doctor":
        if args.cpu and gui is not None:
            print("`--cpu` reads /proc and is Linux only; on Windows look at pythonw.exe in Task Manager.")
            return 0
        if args.cpu:
            from .cpu import cpu_report

            return cpu_report(10.0)
        return doctor(cfg, fix=args.fix, overlay_test=args.overlay)
    if args.command == "migrate-config":
        from .config import migrate_config

        added = migrate_config()
        print("added: " + (", ".join(added) if added else "nothing (config already has the v0.3 keys)"))
        return 0
    if args.command == "cleanup":
        from .cursor import remove_stale_masters

        print(f"removed {remove_stale_masters()} stale OpenDive cursor(s)")
        return 0
    if args.command == "settings":
        run_settings = getattr(plat, "run_settings", None)
        if run_settings is None:
            from .settings_app import run_settings
        return run_settings(onboarding=args.onboarding)
    if args.command == "preview":
        from .preview import render_previews

        out = Path(args.target or "assets/previews")
        for p in render_previews(out):
            print(p)
        if os.environ.get("DISPLAY"):
            try:
                from .settings_app import render_settings_previews

                for p in render_settings_previews(out):
                    print(p)
            except Exception as e:
                print(f"(settings previews skipped: {e})", file=sys.stderr)
        return 0
    if gui is not None and not args.console:
        return _run_platform_gui(plat, gui, cfg, args)
    missing_key = (cfg.provider == "gemini" and not cfg.gemini_api_key) or (cfg.provider == "openai" and not cfg.api_key)
    if missing_key and os.environ.get("DISPLAY") and not args.console:
        try:                                     # first run without a key: open the setup window instead of failing
            from .settings_app import run_settings

            print("No API key yet: opening OpenDive setup…", file=sys.stderr)
            run_settings(onboarding=True)
            cfg = load_config()
            missing_key = (cfg.provider == "gemini" and not cfg.gemini_api_key) or (cfg.provider == "openai" and not cfg.api_key)
        except Exception as e:
            log.debug("settings app unavailable: %s", e)
    if cfg.provider == "gemini" and not cfg.gemini_api_key:
        print("provider = \"gemini\" but no Gemini key: export GEMINI_API_KEY=... or run `opendive settings`",
              file=sys.stderr)
        return 2
    if cfg.provider == "openai" and not cfg.api_key:
        print(f"No OpenAI API key. export OPENAI_API_KEY=sk-..., run `opendive settings`, or edit {config_path()}",
              file=sys.stderr)
        return 2
    if gui is None and not os.environ.get("DISPLAY"):
        print("DISPLAY is not set: OpenDive needs an X11 desktop session.", file=sys.stderr)
        return 2
    if args.console:
        return run_console(cfg, True, args.dry_run)
    try:
        import gi  # noqa: F401
    except ImportError:
        print("PyGObject (python3-gi) not found; falling back to console text mode.", file=sys.stderr)
        return run_console(cfg, True, args.dry_run)
    return run_gui(cfg, args.text, args.dry_run, calibrate_only=args.command == "calibrate")


def _run_platform_gui(plat, gui, cfg: Config, args) -> int:
    """Platforms with their own app module (Windows): one instance, first-run setup, then the overlay."""
    from .platforms.windows.process import acquire_single_instance

    if not acquire_single_instance():
        print("OpenDive is already running (look for the orb next to the clock).", file=sys.stderr)
        return 0
    ready = plat.ensure_setup(cfg)
    if ready is None:
        print("Setup was closed before it was finished. Start OpenDive again whenever you like.", file=sys.stderr)
        return 0
    if ready is not cfg:                          # re-apply the command line on top of the new settings
        ready.speed = args.speed or ready.speed
        ready.action_model = args.action_model or ready.action_model
    return gui(ready, args.text, args.dry_run, calibrate_only=args.command == "calibrate", background=args.background)


if __name__ == "__main__":
    sys.exit(main())
