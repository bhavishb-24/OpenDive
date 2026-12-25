"""The menu bar app: overlay + hotkeys + menus around the shared Backend."""
from __future__ import annotations

import fcntl
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import objc
from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSBezierPath, NSBundle, NSColor,
                    NSImage, NSMenu, NSMenuItem, NSStatusBar, NSVariableStatusItemLength)
from Foundation import NSObject, NSTimer
from PyObjCTools import AppHelper, MachSignals

from ... import bus
from ... import __version__
from ...config import Config, config_dir, has_key, is_recommended, model_label
from . import notify, permissions, updates
from .hotkeys import MacHotkeys, pretty

log = logging.getLogger("opendive.macos")

LOG_DIR = Path.home() / "Library/Logs/OpenDive"
REQUIRED = ("screen", "accessibility")            # the microphone is asked for on first use


def log_to_file() -> None:
    """An app started from Finder has no terminal, so keep a small log file (no request text, no keys)."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG_DIR / "opendive.log", maxBytes=1_000_000, backupCount=1)
    h.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(h)


def single_instance():
    """Lock held for the life of the process; None when OpenDive already runs."""
    config_dir().mkdir(parents=True, exist_ok=True)
    fh = open(config_dir() / "app.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def ready(cfg: Config) -> bool:
    return has_key(cfg) and all(permissions.granted(k) for k in REQUIRED)


def bundle_path() -> str | None:
    p = str(NSBundle.mainBundle().bundlePath())
    return p if p.endswith("OpenDive.app") else None


def relaunch() -> None:
    """macOS applies a new Screen Recording grant only to a new process."""
    app = bundle_path()
    cmd = ["open", app] if app else [sys.executable, "-m", "opendive", *sys.argv[1:]]
    # wait for this process (and its single-instance lock) to be gone
    subprocess.Popen(["/bin/sh", "-c", 'while kill -0 "$1" 2>/dev/null; do sleep 0.1; done; shift; exec "$@"', "sh",
                      str(os.getpid()), *cmd], start_new_session=True)
    NSApplication.sharedApplication().terminate_(None)


class _Target(NSObject):
    """Cocoa target for menu items and buttons that just call a Python function."""

    def initWithCall_(self, fn):
        self = objc.super(_Target, self).init()
        self.fn = fn
        return self

    def fire_(self, sender):
        try:
            self.fn()
        except Exception:
            log.exception("menu action failed")


class _MenuFiller(NSObject):
    """Rebuilds the status menu each time it opens, so check marks are always right."""

    def initWithFill_(self, fill):
        self = objc.super(_MenuFiller, self).init()
        self.fill = fill
        return self

    def menuNeedsUpdate_(self, menu):
        menu.removeAllItems()
        self.fill(menu)


def _add(menu, title: str, fn=None, checked: bool = False) -> None:
    it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "fire:" if fn else None, "")
    if fn:
        t = _Target.alloc().initWithCall_(fn)
        it.setTarget_(t)
        it.setRepresentedObject_(t)                 # items do not retain their target
        it.setState_(1 if checked else 0)
    menu.addItem_(it)


def _edit_menu() -> None:
    """Cmd+V and friends are menu shortcuts: without an Edit menu they do nothing, even in a menu bar app."""
    bar = NSMenu.alloc().init()
    for title, items in (("OpenDive", (("Close Window", "performClose:", "w"), ("Quit OpenDive", "terminate:", "q"))),
                         ("Edit", (("Undo", "undo:", "z"), ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                                   ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")))):
        m = NSMenu.alloc().initWithTitle_(title)
        for name, action, key in items:
            m.addItem_(NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(name, action, key))
        top = NSMenuItem.alloc().init()
        top.setSubmenu_(m)
        bar.addItem_(top)
    NSApplication.sharedApplication().setMainMenu_(bar)


def _status_image(dot: bool = False):
    for p in (NSBundle.mainBundle().pathForResource_ofType_("menubar", "png"),
              Path(__file__).resolve().parents[3] / "assets/opendive-64.png"):
        if p and Path(str(p)).exists():
            img = NSImage.alloc().initWithContentsOfFile_(str(p))
            img.setSize_((18, 18))
            if not dot:
                return img
            both = NSImage.alloc().initWithSize_((21, 18))
            both.lockFocus()
            img.drawInRect_(((0, 0), (18, 18)))
            NSColor.systemRedColor().setFill()
            NSBezierPath.bezierPathWithOvalInRect_(((13, 10), (8, 8))).fill()
            both.unlockFocus()
            return both
    return None


class App(NSObject):
    """Application delegate; owns everything."""

    @objc.python_method
    def setup(self, cfg: Config, text_only: bool, dry_run: bool, ask: str, setup_only: bool, calibrate: bool):
        self.cfg, self.text_only, self.dry_run, self.ask = cfg, text_only, dry_run, ask
        first_run = not (cfg.settings_first_run_done or ask or text_only or calibrate)
        self.setup_only = setup_only or not (ready(cfg) or dry_run and has_key(cfg)) or first_run and not dry_run
        self.calibrate_only = calibrate
        self.backend = self.ui = self.hotkeys = self.settings = self.board = None
        self.updates = self.update_window = self.notifier = None

    def applicationDidFinishLaunching_(self, note):
        try:
            self._status_item()
            _edit_menu()
            self._updates()
            if self.setup_only:
                self.open_settings()
            else:
                self._start()
            self._after_update()
        except Exception:
            log.exception("startup failed")
            raise

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        self.open_settings()                        # "nothing happens when I open it": there is no Dock icon
        return False

    def applicationWillTerminate_(self, note):
        if self.hotkeys is not None:
            self.hotkeys.stop()
        if self.backend is not None:
            self.backend.shutdown()

    # ------------------------------------------------------------------ updates
    @objc.python_method
    def _updates(self):
        app = bundle_path()
        self.updates = updates.Updater(app, self._update_changed, AppHelper.callAfter)
        self.updated = self.updates.after_start()
        before = self.updates.memory.read().get("ran")
        self.updates.memory.write(ran=__version__)
        if app and before != __version__ and self.cfg.settings_first_run_done and not all(map(permissions.granted, REQUIRED)):
            permissions.forget()
        if self.dry_run or not app:
            return
        self.notifier = notify.make(self.open_updates)
        self.update_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1800, self, "lookForUpdates:", None, True)
        AppHelper.callLater(15, self.lookForUpdates_, None)

    def lookForUpdates_(self, timer):
        seen = self.update_window is not None and self.update_window.win.isVisible()
        if self.cfg.check_updates and self.updates.due() and not seen:
            self.updates.check()

    @objc.python_method
    def _after_update(self):
        if self.updated == "updated" and self.ui is not None:
            self.ui.toast(f"Updated to {__version__}")
        elif self.updated == "failed":
            self.updates.error = "macOS didn't let me replace the app. You still have the old version, and it works."
            self.updates.state = "error"
            self._update_view().show()

    @objc.python_method
    def _update_view(self):
        if self.update_window is None:
            from .update_window import UpdateWindow

            self.update_window = UpdateWindow.alloc().init().build(self.updates)
        return self.update_window

    @objc.python_method
    def open_updates(self):
        self._update_view().show()

    @objc.python_method
    def _update_changed(self):
        u = self.updates
        if u.state == "available" and u.news() and not (self.update_window and self.update_window.win.isVisible()):
            title = f"OpenDive {u.release.version} is here"

            def pill():
                if self.ui is not None:
                    self.ui.toast(title + " · right click me to update")
            if self.notifier is not None:
                self.notifier.send(title, u.release.notes[0] if u.release.notes else "Click to see what's new.", "update", pill)
            else:
                pill()
        self._badge(u.release is not None)
        if self.update_window is not None:
            self.update_window.refresh()
        if u.state == "ready":
            AppHelper.callLater(1.2, NSApplication.sharedApplication().terminate_, None)

    @objc.python_method
    def _badge(self, on: bool):
        img = _status_image(on)
        if img is not None:
            self.item.button().setImage_(img)
        self.item.button().setAccessibilityLabel_("OpenDive, update available" if on else "OpenDive")

    # ------------------------------------------------------------------ running
    @objc.python_method
    def _start(self):
        from ...main import Backend
        from .overlay import MacOverlay, MacOverlayUi
        from .palette import MacPalette

        cfg = self.cfg
        ov = MacOverlay(cfg, on_stop=lambda: self.backend.stop_or_end(), on_text=lambda t: self.backend.submit_text(t),
                        on_confirm=lambda ok: self.backend.confirm(ok), on_pill=self.open_text, menu=self._pill_menu)
        self.overlay, self.ui = ov, MacOverlayUi(ov)
        self.backend = Backend(cfg, self.ui, text_only=self.text_only, dry_run=self.dry_run).start()
        self.backend.on_quit = lambda: AppHelper.callAfter(NSApplication.sharedApplication().terminate_, None)
        ov.annotations = self.backend.annotations
        fast = self.backend.runner.fast if self.backend.runner is not None else None
        if fast is not None:
            from .later import Timers

            fast.timers = Timers(self.notifier, self.ui.toast)
        self.hotkeys = MacHotkeys({cfg.hotkey: self.toggle_listening, cfg.text_hotkey: self.open_text},
                                  on_double_esc=self.backend.stop_or_end)
        self.palette = MacPalette.alloc().init().build(self.backend.submit_text, self.backend.skills.names)
        self.ui.palette_opener = self.palette.toggle
        self.ui.idle = lambda: self.backend.engine.idle_status
        if cfg.palette_hotkey and cfg.palette_hotkey not in self.hotkeys.bindings:
            self.hotkeys.bindings[cfg.palette_hotkey] = self.palette.toggle
        self.hotkeys.start()
        cal = self.backend._load_cal()
        r = self.backend.capture.region
        if not self.backend.fast_elements and (self.calibrate_only or cal is None or not cal.matches(r.width, r.height)):
            self.ui.toast("Calibrating click accuracy (about 20 s)…")
            self.calibrate(then=self._begin)
        else:
            self._begin()

    @objc.python_method
    def _begin(self):
        """Nothing listens or streams until the user asks for it."""
        self.ui.set_status(bus.READY)
        if self.ask:
            self.backend.submit_text(self.ask)
        elif self.text_only:
            self.ui.toast("Click the pill to type")
        else:
            self.ui.toast(f"{pretty(self.cfg.hotkey)} to talk · click the pill to type")

    @objc.python_method
    def toggle_listening(self):
        b = self.backend
        if b.live or self.text_only:
            b.toggle_session()
            return

        def answered(ok):
            if ok:
                b.toggle_session()
            else:
                self.ui.toast("I can't hear you: allow the microphone in Settings")
                AppHelper.callAfter(self.open_settings)
        permissions.microphone(answered)

    @objc.python_method
    def teach(self):
        """Menu item: start showing it something, or finish. Naming happens in the palette ("call it …")."""
        b = self.backend

        def work():
            stopping = b.recorder.active
            words = b.stop_teaching() if stopping else b.start_teaching()
            if words:
                self.ui.toast(words)
            if stopping and b._pending_skill is not None:
                AppHelper.callAfter(self.palette.ask, "call it ")
        threading.Thread(target=work, name="opendive-teach-menu", daemon=True).start()

    @objc.python_method
    def open_text(self):
        self.overlay.open_text_input()

    @objc.python_method
    def calibrate(self, then=None):
        from .calibration import Board

        b = self.backend
        self.board = self.board or Board()

        def on_main(fn, *a):
            done = threading.Event()
            AppHelper.callAfter(lambda: (fn(*a), done.set()))
            done.wait(5)

        def show(img):
            b.capture.backend.exclude_self = False       # the board is our own window and must be in the picture
            on_main(self.board.show, img)

        def hide():
            on_main(self.board.hide)
            b.capture.backend.exclude_self = True

        def finished(f):
            if f.exception() is not None:
                self.ui.toast(f"Calibration failed: {f.exception()}")
            if then is not None:
                then()
        b.call(b.calibrate(show, hide)).add_done_callback(finished)

    # ------------------------------------------------------------------ menus
    @objc.python_method
    def _status_item(self):
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        btn = self.item.button()
        img = _status_image()
        if img is not None:
            btn.setImage_(img)
        else:
            btn.setTitle_("OpenDive")
        btn.setToolTip_("OpenDive")
        btn.setAccessibilityLabel_("OpenDive")
        self._filler = _MenuFiller.alloc().initWithFill_(self._fill_menu)
        menu = NSMenu.alloc().init()
        menu.setDelegate_(self._filler)
        self.item.setMenu_(menu)

    @objc.python_method
    def _pill_menu(self):
        m = NSMenu.alloc().init()
        self._fill_menu(m)
        return m

    @objc.python_method
    def _fill_menu(self, m):
        b = self.backend
        new = self.updates.release if self.updates is not None else None
        if new is not None:
            _add(m, f"Update to {new.version}…", self.open_updates)
            m.addItem_(NSMenuItem.separatorItem())
        if b is not None:
            if not self.text_only:
                _add(m, f"{'Stop listening' if b.live else 'Listen'}  {pretty(self.cfg.hotkey)}", self.toggle_listening)
            _add(m, f"Type a request…  {pretty(self.cfg.text_hotkey)}", self.open_text)
            _add(m, f"Command palette…  {pretty(self.cfg.palette_hotkey)}", self.palette.toggle)
            _add(m, "Stop teaching and save" if b.recorder.active else "Teach a skill", self.teach)
            m.addItem_(NSMenuItem.separatorItem())
            _add(m, "Model")
            for name in b.model_list():
                _add(m, model_label(name) + ("  · Recommended" if is_recommended(name) else ""), lambda name=name: b.set_model(name), name == b.active_model())
            if not b.fast_elements:                     # it has no slower, more accurate mode and needs no calibration
                m.addItem_(NSMenuItem.separatorItem())
                _add(m, "Speed")
                for sp, title in (("default", "Most accurate"), ("fastest", "Fastest")):
                    _add(m, title, lambda sp=sp: b.set_speed(sp), sp == self.cfg.speed)
                m.addItem_(NSMenuItem.separatorItem())
                _add(m, "Calibrate clicks", self.calibrate)
            m.addItem_(NSMenuItem.separatorItem())
        if new is None and self.updates is not None:
            _add(m, "Check for updates…", self.open_updates)
        _add(m, "Settings…", self.open_settings)
        _add(m, "Quit OpenDive", lambda: NSApplication.sharedApplication().terminate_(None))

    @objc.python_method
    def open_settings(self):
        """Setup until it is finished once, then the settings page."""
        if self.settings is None:
            if self.backend is None and (
                    self.replay or not (self.cfg.settings_first_run_done and ready(self.cfg))):
                from .onboarding import Onboarding

                self.settings = Onboarding.alloc().init().build(self)
                if self.replay:
                    self.settings.go(0)
            else:
                from .settings import SettingsWindow

                self.settings = SettingsWindow.alloc().init().build(self)
        self.settings.show()

    @objc.python_method
    def finish_setup(self):
        """Last button of the onboarding: start right away, everything is in place."""
        self.settings = None
        self.start_backend()

    @objc.python_method
    def start_backend(self):
        if self.backend is None:
            self._start()

    @objc.python_method
    def restart(self):
        relaunch()


def run_gui(cfg: Config, text_only: bool = False, dry_run: bool = False, ask: str = "", setup_only: bool = False,
            calibrate: bool = False, replay: bool = False) -> int:
    """replay: show the onboarding from its first screen even if it was finished before."""
    lock = single_instance()
    if lock is None:
        app = bundle_path()
        print("OpenDive is already running (look in the menu bar).", file=sys.stderr)
        if app:
            subprocess.Popen(["open", app])
        return 1
    log_to_file()
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    delegate = App.alloc().init()
    delegate.setup(cfg, text_only, dry_run, ask, setup_only, calibrate)
    delegate.replay = replay
    app.setDelegate_(delegate)
    # plain Python signal handlers never run while Cocoa waits for events
    for sig in (signal.SIGTERM, signal.SIGINT):
        MachSignals.signal(sig, lambda *_: app.terminate_(None))
    app.run()
    lock.close()
    return 0
