"""The Windows app: overlay, tray icon, shortcuts and the backend, wired together on the main thread."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from pathlib import Path

from ... import bus
from ...config import Config, config_path, load_config
from . import process
from . import win32 as w

log = logging.getLogger("opendive.windows")

# config keys that can change while OpenDive runs; anything else restarts it (takes about two seconds)
LIVE_KEYS = {"close_to_tray", "speed", "action_model", "gemini_action_model", "models", "gemini_models", "settings_first_run_done"}


def icon_path() -> Path | None:
    p = Path(__file__).with_name("opendive.ico")
    return p if p.exists() else None


def ensure_setup(cfg: Config) -> Config | None:
    """First run: open the setup window (its own process) and wait. None = closed without finishing."""
    def missing(c: Config) -> bool:
        return not (c.gemini_api_key if c.provider == "gemini" else c.api_key)
    if not missing(cfg) and cfg.settings_first_run_done:
        return cfg
    if process.spawn("settings", "--onboarding", wait=True).wait() != 0:
        process.error_box("The setup window could not be opened. Please run \"Install OpenDive.cmd\" again.\n\n"
                          f"Details: {process.log_path()}")
        return None
    new = load_config()
    new.debug = cfg.debug
    return None if missing(new) or not new.settings_first_run_done else new


def changed_keys(old: Config, new: Config) -> set[str]:
    import dataclasses

    skip = {"explicit", "prices_for", "load_warnings", "debug"}
    return {f.name for f in dataclasses.fields(Config) if f.name not in skip and getattr(old, f.name) != getattr(new, f.name)}


class App:
    def __init__(self, cfg: Config, text_only: bool, dry_run: bool, window: bool = False):
        from ...main import Backend
        from .hotkeys import HotkeyManager, pretty_accel
        from .link import AppLink
        from .overlay import CalibrationBoard, UiLoop, WindowsOverlay, WindowsOverlayUi
        from .tray import TrayIcon

        class Ui(WindowsOverlayUi):
            """The overlay, and the same news for the window."""

            def set_status(ui, status):
                super().set_status(status)
                self.link.update(status=status)

            def set_cost(ui, text):
                super().set_cost(text)
                self.link.update(cost=text)

            def caption(ui, who, text):
                super().caption(who, text)
                if who == "you":
                    self.link.say("you", text, more=True, append=True)

            def reply(ui, text, final=True):
                super().reply(text, final)
                self.link.say("opendive", text, more=not final)

            def toast(ui, text):
                super().toast(text)
                self.link.say("note", text)

        self.cfg = cfg
        self._settings = None
        self.backend = None
        self.link = AppLink(self.on_window)
        if window:
            self.open_window()               # first, so something is on screen while the rest loads
        self.loop = UiLoop()
        self.overlay = WindowsOverlay(
            cfg.accent, on_stop=lambda: self.backend.stop_or_end(), on_text=self.submit,
            on_confirm=lambda ok: self.backend.confirm(ok), show_cost=cfg.show_cost_pill, on_menu=lambda _e: self.menu(),
            renderer=cfg.overlay_renderer, max_fps=cfg.overlay_max_fps, idle_fps=cfg.overlay_idle_fps,
            ui_scale=cfg.overlay_scale, idle_animation=cfg.overlay_idle_animation, loop=self.loop, monitor=cfg.monitor)
        self.ui = Ui(self.overlay)
        self.backend = Backend(cfg, self.ui, text_only=text_only, dry_run=dry_run).start()
        self.overlay.annotations = self.backend.annotations
        self.backend.on_quit = self.loop.quit
        self.board = CalibrationBoard()
        self._restart = False
        self._changed_at = 0.0
        self._disk = load_config()
        self._mtime = self._config_mtime()
        self._monitors = w.monitors()
        self.hotkeys = HotkeyManager(
            {cfg.hotkey: self.toggle, cfg.text_hotkey: self.ui.open_text_input}, on_double_esc=self.backend.stop_or_end,
            injected_recently=self.backend.inp.injected_recently, on_problem=self.ui.toast)
        self.hotkeys.start()
        self.hotkeys.ready.wait(3)
        used = self.hotkeys.active
        self.keys = {"listen": pretty_accel(used.get(cfg.hotkey, "")), "text": pretty_accel(used.get(cfg.text_hotkey, ""))}
        self.tray = TrayIcon(self.loop, icon_path(), self.open_window, self.menu)
        if self.keys["listen"]:
            self.tray.set_tip(f"OpenDive · {self.keys['listen']} to talk")
        self.loop.listeners[w.WM_DISPLAYCHANGE] = lambda *_: self.loop.later(0.3, self.check_monitors)
        self.loop.listeners[process.WM_SHOW] = lambda *_: self.loop.post(self.show)
        self.loop.every(2.0, self.check_monitors)
        self.loop.every(1.0, self.check_config)
        self.loop.every(0.1, self.publish)
        self.publish()
        self.loop.later(3.0, self.log_state)

    # -- actions (main thread or hotkey thread)
    def toggle(self) -> None:
        self.backend.toggle_session()

    def show(self) -> None:
        """OpenDive was launched again while it runs."""
        self.open_window()

    def submit(self, text: str) -> None:
        self.link.say("you", text)
        self.backend.submit_text(text)

    def on_window(self, do: str, value) -> None:
        """A button in the window (link thread)."""
        b = self.backend
        if do == "quit":
            self.loop.quit() if hasattr(self, "loop") else process.exit_now()
        elif b is None:
            return
        elif do == "toggle":
            b.toggle_session()
        elif do == "stop":
            b.stop_or_end()
        elif do == "text" and isinstance(value, str) and value.strip():
            time.sleep(0.25)                 # the window is minimizing: let the one behind it become active
            self.submit(value.strip()[:4000])

    def publish(self) -> None:
        b = self.backend
        self.link.update(active=b.active, busy=bool(b.engine.busy or (b.runner is not None and b.runner.busy)),
                         listen_key=self.keys["listen"], text_key=self.keys["text"])

    def menu(self) -> None:
        from .tray import menu_items, popup

        self.overlay.menu_open = True
        try:
            popup(self.loop, menu_items(self.backend, self.ui.open_text_input, self.calibrate, self.open_settings,
                                        self.loop.quit, self.keys, self.open_window))
        finally:
            self.overlay.menu_open = False

    def open_settings(self) -> None:
        self.open_window("general")

    def open_window(self, page: str = "home") -> None:
        if self.link.connected:
            w.user32.AllowSetForegroundWindow(0xFFFFFFFF)
            self.link.send({"show": page})
        elif self._settings is None or self._settings.poll() is not None:
            self._settings = process.spawn("settings", env={**self.link.env, "OPENDIVE_PAGE": page})

    def calibrate(self, then=None) -> None:
        r = self.backend.capture.region

        def on_main(fn, *a):
            done = threading.Event()
            self.loop.post(lambda: (fn(*a), done.set()))
            done.wait(5)
        fut = self.backend.call(self.backend.calibrate(show=lambda b: on_main(self.board.show, b, (r.x, r.y)),
                                                       hide=lambda: on_main(self.board.hide)))

        def finished(f):
            try:
                f.result()
            except Exception as e:
                self.ui.toast(f"Calibration failed: {str(e)[:100]}")
            if then is not None:
                self.loop.post(then)
        fut.add_done_callback(finished)

    # -- housekeeping
    @staticmethod
    def _config_mtime() -> float:
        try:
            return config_path().stat().st_mtime
        except OSError:
            return 0.0

    def check_config(self) -> None:
        """Settings are saved by the settings window (another process): pick them up without asking the user to restart."""
        m = self._config_mtime()
        if m != self._mtime:
            self._mtime = m
            new = load_config()
            diff = changed_keys(self._disk, new)
            self._disk = new
            b = self.backend
            if "speed" in diff and new.speed != b.cfg.speed:
                b.set_speed(new.speed, persist=False)
            model = new.gemini_action_model if b.provider == "gemini" else new.action_model
            if model != b.active_model() and diff & {"action_model", "gemini_action_model"}:
                b.set_model(model, persist=False)
            b.cfg.models, b.cfg.gemini_models = new.models, new.gemini_models
            if diff - LIVE_KEYS:
                log.info("settings changed (%s): restarting when idle", ", ".join(sorted(diff - LIVE_KEYS)))
                self._restart, self._changed_at = True, time.monotonic()
        if self._restart and time.monotonic() - self._changed_at > 2.5 and not self.busy():
            self.loop.quit()

    def busy(self) -> bool:
        b = self.backend
        return b.engine.busy or b.gate.waiting or (b.runner is not None and b.runner.busy) or self.overlay._text_win is not None

    def check_monitors(self) -> None:
        now = w.monitors()
        if now == self._monitors or not now:
            return
        log.info("monitor layout changed: %s", now)
        self._monitors = now
        self.overlay.refresh_monitor()
        refresh = getattr(self.backend.capture.backend, "refresh", None)
        if refresh is not None:
            self.backend.capture.region = refresh()

    def log_state(self) -> None:
        hidden = [x.excluded for x in self.overlay._windows.values()]
        log.info("shortcuts %s; overlay hidden from screenshots: %s", self.hotkeys.active, bool(hidden) and all(hidden))

    def run(self) -> bool:
        """Blocks until quit. True = start again with the new settings."""
        try:
            self.loop.run()
        finally:
            self.hotkeys.stop()
            self.tray.remove()
            self.resume = self.backend.active
            self.link.close(restarting=self._restart)
            self.backend.shutdown()
            self.overlay.close()
        return self._restart


def run_gui(cfg: Config, text_only: bool, dry_run: bool, calibrate_only: bool = False, background: bool = False) -> int:
    from .link import ENV

    restarted = ENV in os.environ                 # the window is still open and waits for us
    resume = os.environ.pop("OPENDIVE_RESUME", "") == "1"
    try:
        app = App(cfg, text_only, dry_run, window=not (background or restarted or calibrate_only))
    except Exception as e:
        log.exception("start-up failed")
        process.error_box(f"OpenDive could not start:\n{str(e)[:300]}\n\nDetails: {process.log_path()}")
        return 1
    signal.signal(signal.SIGINT, lambda *_: app.loop.quit())
    if calibrate_only:
        app.calibrate(then=app.loop.quit)
    elif resume:
        app.backend.start_session()
    else:                                         # never listens before the user asks for it
        app.ui.set_status(bus.PAUSED)
        if app.keys["listen"] and not restarted:
            app.ui.toast(f"OpenDive is ready. Press {app.keys['listen']} to talk")
    if app.run():
        process.restart({**app.link.env, "OPENDIVE_RESUME": "1" if app.resume else "0"})
    return 0


# --------------------------------------------------------------------------- doctor

def run_doctor(cfg: Config, check, info) -> None:
    """The Windows part of `opendive doctor`."""
    import platform

    from .capture import make_capture_backend
    from .hotkeys import HotkeyManager, pretty_accel
    from .inputs import SendInputBackend

    build = int((platform.version().split(".") + ["0"] * 3)[2] or 0)
    check(f"Windows 10 (2004) or later, build {build}", build >= 19041, "update Windows: older versions show the overlay to the model")
    for i, m in enumerate(w.monitors(), 1):
        info(f"monitor {i}", f"{m.w}x{m.h} at {m.x},{m.y}, scale {m.scale:.0%}" + (" (primary)" if m.primary else ""))
    try:
        t0 = time.perf_counter()
        b = make_capture_backend(cfg.capture_backend, cfg.monitor)
        b.grab()
        t1 = time.perf_counter()
        img = b.grab()
        check(f"screen capture ({b.name}, {(time.perf_counter() - t1) * 1000:.0f} ms per frame)", True)
        info("captured area", f"{img.shape[1]}x{img.shape[0]} (ready in {(t1 - t0) * 1000:.0f} ms)")
        b.close()
    except Exception as e:
        check("screen capture", False, str(e)[:120])
    try:
        inp = SendInputBackend()
        inp.move(*inp.pointer())
        check("mouse and keyboard control", True)
    except Exception as e:
        check("mouse and keyboard control", False, str(e)[:120])
    info("running as administrator", "yes" if w.integrity_level() >= w.SECURITY_MANDATORY_HIGH_RID else
         "no (OpenDive cannot click in programs that run as administrator)")
    problems: list[str] = []
    hk = HotkeyManager({cfg.hotkey: lambda: None, cfg.text_hotkey: lambda: None}, on_problem=problems.append)
    hk.start()
    hk.ready.wait(3)
    hk.stop()
    for a, name in ((cfg.hotkey, "talk"), (cfg.text_hotkey, "type")):
        used = hk.active.get(a)
        check(f"shortcut to {name}: {pretty_accel(used or a)}", used is not None, "used by another app (or OpenDive is running)")
    try:
        from .accessibility import AccessibilitySnapper

        s = AccessibilitySnapper()
        check("UI Automation (exact button positions)", s.available, s._worker.error or "pip install comtypes")
    except Exception as e:
        check("UI Automation (exact button positions)", False, str(e)[:120])
    try:
        import sounddevice as sd

        check(f"microphone: {sd.query_devices(kind='input')['name']}", True)
    except Exception:
        check("microphone", False, "plug one in and allow it under Settings > Privacy > Microphone (or use --text)")
    info("log file", str(process.log_path()))
