"""Settings: the same controls as onboarding, on one page."""
from __future__ import annotations

import objc
from AppKit import (NSApplication, NSBackingStoreBuffered, NSMakeRect, NSSegmentedControl, NSWindow,
                    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorMoveToActiveSpace,
                    NSWindowStyleMaskClosable, NSWindowStyleMaskFullSizeContentView, NSWindowStyleMaskTitled)
from Foundation import NSObject, NSTimer

from ... import __version__
from ...config import has_key, persist_settings
from . import permissions
from .hotkeys import pretty
from .ui import BG, DIM, KeyPicker, Panel, PermissionList, label, pill, put

W, H, M = 600, 816, 40
REPLIES = (("bubbles", "On screen"), ("voice", "Spoken"), ("both", "Both"))


class SettingsWindow(NSObject):
    @objc.python_method
    def build(self, app, check=None, granted=permissions.granted):
        self.app, self.cfg, self.timer, self.keys, self.perms = app, app.cfg, None, None, None
        self.started_with = (self.cfg.provider, self.cfg.gemini_api_key, self.cfg.api_key)
        style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskFullSizeContentView
        w = self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), style, NSBackingStoreBuffered, False)
        w.setTitle_("OpenDive Settings")
        w.setTitleVisibility_(1)
        w.setTitlebarAppearsTransparent_(True)
        w.setMovableByWindowBackground_(True)
        w.setReleasedWhenClosed_(False)
        w.setBackgroundColor_(BG)
        w.setCollectionBehavior_(NSWindowCollectionBehaviorMoveToActiveSpace     # come to the user, not vice versa
                                 | NSWindowCollectionBehaviorFullScreenAuxiliary)
        w.setDelegate_(self)
        root = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        root.fill = BG
        w.setContentView_(root)
        cw = W - 2 * M
        put(root, label("Settings", 28, "bold"), M, 40)
        put(root, label("My brain", 16, "bold"), M + 2, 90)
        self.todo = label("", 12.5, color=DIM, width=cw - 180)
        self.restart = pill("Restart me", app.restart, "main", hint="Restart OpenDive")
        kw = {"check": check} if check else {}
        self.keys = KeyPicker.alloc().init().build(self.cfg, cw, self.update, **kw)
        put(root, self.keys.view, M, 116, cw, KeyPicker.HEIGHT)
        put(root, label("Permissions", 16, "bold"), M + 2, 310)
        self.perms = PermissionList.alloc().init().build(cw, self.update, granted)
        put(root, self.perms.view, M, 338, cw, PermissionList.HEIGHT)
        put(root, label("Replies", 16, "bold"), M + 2, 604)
        seg = self.reply = NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
            [t for _, t in REPLIES], 0, self, "replyChanged:")
        seg.setSelectedSegment_(next((i for i, r in enumerate(REPLIES) if r[0] == self.cfg.reply_mode), 0))
        seg.setAccessibilityLabel_("Replies")
        size = seg.fittingSize()
        put(root, seg, W - M - size.width, 603, size.width, size.height)
        put(root, label("Daily limit", 16, "bold"), M + 2, 654)
        self.used = label("", 12.5, color=DIM)
        put(root, self.used, M + 104, 657, 200, 18)
        self.limit = NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
            ["Off"] * len(self._limits()), 0, self, "limitChanged:")
        self.limit.setAccessibilityLabel_("Daily limit")
        root.addSubview_(self.limit)
        put(root, label("Updates", 16, "bold"), M + 2, 704)
        put(root, label(f"Version {__version__}", 12.5, color=DIM), M + 104, 707)
        self.look = pill("Check now", lambda: app.open_updates(), "link", hint="Check for updates now")
        put(root, self.look, M + 200, 704, 120, 22)
        self.auto = NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
            ["Every day", "Off"], 0, self, "autoChanged:")
        self.auto.setSelectedSegment_(0 if self.cfg.check_updates else 1)
        self.auto.setAccessibilityLabel_("Look for updates")
        size = self.auto.fittingSize()
        put(root, self.auto, W - M - size.width, 703, size.width, size.height)
        put(root, self.todo, M + 2, 762, cw - 196, 34)
        put(root, self.restart, W - M - 190, 745, 190, 50)
        self.update()
        return self

    @objc.python_method
    def update(self):
        if self.keys is None or self.perms is None:
            return
        changed = (self.cfg.provider, self.cfg.gemini_api_key, self.cfg.api_key) != self.started_with
        need = changed or self.perms.needs_restart
        self._show_limit()
        self.restart.setHidden_(not need)
        self.todo.setFrameSize_((W - 2 * M - (196 if need else 0), 34))
        self.restart.setEnabled_(has_key(self.cfg) and not self.keys.busy)
        self.restart.setNeedsDisplay_(True)
        self.todo.setStringValue_(
            "Restart to use the change." if need else
            f"Talk {pretty(self.cfg.hotkey)}     Type {pretty(self.cfg.text_hotkey)}     Palette {pretty(self.cfg.palette_hotkey)}     Stop esc esc")

    @objc.python_method
    def _limits(self) -> list:
        """(what the button says, value); Gemini has no price here, so it is counted in tokens."""
        if self.cfg.provider == "gemini" and not (self.cfg.price_gemini_in_per_m or self.cfg.price_gemini_out_per_m):
            return [("Off", 0), ("1M", 1_000_000), ("2M", 2_000_000), ("5M", 5_000_000)]
        return [("Off", 0), ("$1", 1.0), ("$2", 2.0), ("$5", 5.0)]

    @objc.python_method
    def _show_limit(self):
        from ...spend import read_usage, status_for

        limits = self._limits()
        tokens = limits[1][0] == "1M"
        now = self.cfg.daily_token_cap if tokens else self.cfg.daily_spend_cap_usd
        for i, (t, _) in enumerate(limits):
            self.limit.setLabel_forSegment_(t, i)
        self.limit.setSelectedSegment_(next((i for i, (_, v) in enumerate(limits) if v == now), -1))
        s = self.limit.fittingSize()
        self.limit.setFrame_(NSMakeRect(W - M - s.width, 653, s.width, s.height))
        used = status_for(read_usage(), self.cfg.daily_spend_cap_usd, self.cfg.daily_token_cap, tokens).used_label
        self.used.setStringValue_(f"{used} used today")

    def limitChanged_(self, sender):
        value = self._limits()[sender.selectedSegment()][1]
        key = "daily_token_cap" if isinstance(value, int) and self._limits()[1][0] == "1M" else "daily_spend_cap_usd"
        persist_settings({key: value})
        setattr(self.cfg, key, value)
        if self.app.backend is not None:
            self.app.backend.spend.set_caps(self.cfg.daily_spend_cap_usd, self.cfg.daily_token_cap)
        self._show_limit()

    def autoChanged_(self, sender):
        self.cfg.check_updates = sender.selectedSegment() == 0
        persist_settings({"check_updates": self.cfg.check_updates})

    def replyChanged_(self, sender):
        value = REPLIES[sender.selectedSegment()][0]
        persist_settings({"reply_mode": value})
        self.cfg.reply_mode = value
        s = self.app.backend.session if self.app.backend is not None else None
        if s is not None:
            s.reply_mode = value

    @objc.python_method
    def show(self):
        self.perms.refresh()
        if self.timer is None:
            self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0, self, "poll:", None, True)
        if not self.win.isVisible():
            self.win.center()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.win.makeKeyAndOrderFront_(None)
        self.win.orderFrontRegardless()

    def poll_(self, timer):
        self.perms.refresh()
        self._show_limit()

    def windowWillClose_(self, note):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
