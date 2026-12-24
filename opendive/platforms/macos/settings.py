"""Settings: the same controls as onboarding, on one page."""
from __future__ import annotations

import objc
from AppKit import (NSApplication, NSBackingStoreBuffered, NSMakeRect, NSSegmentedControl, NSWindow,
                    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorMoveToActiveSpace,
                    NSWindowStyleMaskClosable, NSWindowStyleMaskFullSizeContentView, NSWindowStyleMaskTitled)
from Foundation import NSObject, NSTimer

from ...config import has_key, persist_settings
from . import permissions
from .hotkeys import pretty
from .ui import BG, DIM, KeyPicker, Panel, PermissionList, label, pill, put

W, H, M = 600, 716, 40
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
        put(root, self.todo, M + 2, 662, cw - 196, 34)
        put(root, self.restart, W - M - 190, 645, 190, 50)
        self.update()
        return self

    @objc.python_method
    def update(self):
        if self.keys is None or self.perms is None:
            return
        changed = (self.cfg.provider, self.cfg.gemini_api_key, self.cfg.api_key) != self.started_with
        need = changed or self.perms.needs_restart
        self.restart.setHidden_(not need)
        self.restart.setEnabled_(has_key(self.cfg) and not self.keys.busy)
        self.restart.setNeedsDisplay_(True)
        self.todo.setStringValue_(
            "Restart to use the change." if need else
            f"Talk {pretty(self.cfg.hotkey)}     Type {pretty(self.cfg.text_hotkey)}     Stop esc esc")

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

    def windowWillClose_(self, note):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
