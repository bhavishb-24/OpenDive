"""The update window: what is new, one button, and a progress bar until OpenDive opens again."""
from __future__ import annotations

import time

import objc
from AppKit import (NSApplication, NSBackingStoreBuffered, NSMakeRect, NSRunLoop, NSRunLoopCommonModes, NSURL, NSWindow,
                    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorMoveToActiveSpace,
                    NSWindowStyleMaskClosable, NSWindowStyleMaskFullSizeContentView, NSWindowStyleMaskTitled, NSWorkspace)
from Foundation import NSObject, NSTimer

from .stage import Stage
from .ui import BG, DIM, EMBER, GOOD, OFF, Panel, TEXT, draw_text, font, icon, label, pill, put, rounded, safe
from .updates import PAGE

W, H, M = 460, 624, 36
MB = 1_000_000


class Progress(Panel):
    part = 0.0
    shown = 0.0

    @safe
    def drawRect_(self, r):
        b = self.bounds()
        OFF.setFill()
        rounded(b, 9).fill()
        EMBER.setFill()
        rounded(NSMakeRect(0, 0, max(18, b.size.width * self.shown), b.size.height), 9).fill()


class Notes(Panel):
    lines: tuple = ()

    @safe
    def drawRect_(self, r):
        w = self.bounds().size.width
        for i, t in enumerate(self.lines):
            icon("checkmark.circle.fill", NSMakeRect(0, i * 28, 22, 24), 14, GOOD)
            f = font(14, "medium")
            while t and _wide(t, f) > w - 32:
                t = t.rstrip("…")[:-2].rstrip() + "…"
            draw_text(t, NSMakeRect(30, i * 28, w - 30, 24), f, TEXT)


def _wide(text, f) -> float:
    from AppKit import NSAttributedString, NSFontAttributeName

    return NSAttributedString.alloc().initWithString_attributes_(text, {NSFontAttributeName: f}).size().width


class UpdateWindow(NSObject):
    @objc.python_method
    def build(self, updater):
        self.up, self.timer = updater, None
        style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskFullSizeContentView
        w = self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), style, NSBackingStoreBuffered, False)
        w.setTitle_("OpenDive Update")
        w.setTitleVisibility_(1)
        w.setTitlebarAppearsTransparent_(True)
        w.setMovableByWindowBackground_(True)
        w.setReleasedWhenClosed_(False)
        w.setBackgroundColor_(BG)
        w.setCollectionBehavior_(NSWindowCollectionBehaviorMoveToActiveSpace | NSWindowCollectionBehaviorFullScreenAuxiliary)
        w.setDelegate_(self)
        root = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        root.fill = BG
        w.setContentView_(root)
        cw = W - 2 * M
        self.stage = Stage.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self.stage.show("update")
        self.title = label("", 26, "bold", width=cw)
        self.sub = label("", 14, color=DIM, width=cw)
        self.notes = Notes.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self.notes.setAccessibilityElement_(True)
        self.notes.setAccessibilityRole_("AXStaticText")
        self.bar = Progress.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self.bar.setAccessibilityElement_(True)
        self.bar.setAccessibilityRole_("AXProgressIndicator")
        self.main = pill("", self.act, "main")
        self.main.setKeyEquivalent_("\r")
        self.other = pill("", self.dismiss, "link")
        put(root, self.stage, M, 48, cw, 246)
        put(root, self.title, M, 314, cw, 34)
        put(root, self.sub, M, 351, cw, 40)
        put(root, self.notes, M, 400, cw, 112)
        put(root, self.bar, M, 440, cw, 18)
        put(root, self.main, M, H - 92, 200, 52)
        put(root, self.other, M + 222, H - 79, 130, 26)
        self.refresh()
        return self

    @objc.python_method
    def refresh(self):
        up, rel = self.up, self.up.release
        s, blocked = up.state, up.blocked
        name = f"OpenDive {rel.version}" if rel else "OpenDive"
        loading = s in ("downloading", "installing", "ready")
        mood, words, title, sub, main, other = {
            "available": ("happy", "I learned some new things!", f"{name} is here",
                          blocked or f"You have {up.version}. It's a {round(rel.size / MB) if rel else 0} MB download.",
                          "Open the page" if blocked else "Update", "Later"),
            "downloading": ("think", "Getting my new brain…", f"Downloading {name}", f"{up.progress:.0%} done", "", "Cancel"),
            "installing": ("think", "Checking it's really me…", "Almost there", "Making sure the new version is safe and works.", "", ""),
            "ready": ("happy", "Be right back!", "Restarting", "I'll close and open again by myself.", "", ""),
            "error": ("sad", "That didn't work.", "No update this time", up.error, "Try again", "Close"),
            "current": ("happy", "I'm all caught up!", "You're up to date", f"OpenDive {up.version} is the newest version.", "Nice", ""),
        }.get(s, ("think", "Let me look…", "Checking for updates", f"You have OpenDive {up.version}.", "", "Close"))
        self.stage.feel(mood)
        self.stage.say(words)
        self.title.setStringValue_(title)
        self.sub.setStringValue_(sub)
        self.notes.lines = rel.notes if rel and s == "available" else ()
        self.notes.setAccessibilityValue_(". ".join(self.notes.lines))
        self.notes.setNeedsDisplay_(True)
        self.bar.part = up.progress
        self.bar.setHidden_(not loading)
        self.bar.setAccessibilityValue_(up.progress)
        for b, text in ((self.main, main), (self.other, other)):
            b.setHidden_(not text)
            b.setTitle_(text)
            b.setAccessibilityLabel_(text)
            b.setNeedsDisplay_(True)
        self.other.setFrameOrigin_((M + 222 if main else M + 2, H - 79))

    @objc.python_method
    def act(self):
        s = self.up.state
        if s == "available" and self.up.blocked:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(PAGE))
        elif s == "available" or s == "error" and self.up.release is not None:
            self.up.install()
        elif s == "error":
            self.up.check()
        else:
            self.win.performClose_(None)

    @objc.python_method
    def dismiss(self):
        if self.up.state == "downloading":
            self.up.cancel()
        else:
            self.win.performClose_(None)

    @objc.python_method
    def show(self):
        if self.up.state in ("idle", "current") or self.up.state == "error" and self.up.release is None:
            self.up.check()
        self.refresh()
        if self.timer is None:
            self.timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(1 / 60, self, "tick:", None, True)
            NSRunLoop.currentRunLoop().addTimer_forMode_(self.timer, NSRunLoopCommonModes)
        if not self.win.isVisible():
            self.win.center()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.win.makeKeyAndOrderFront_(None)
        self.win.orderFrontRegardless()

    def tick_(self, timer):
        self.stage.step(time.monotonic() % 100_000)
        if not self.bar.isHidden():
            self.bar.shown += (self.bar.part - self.bar.shown) * 0.12
            self.bar.setNeedsDisplay_(True)

    def windowWillClose_(self, note):              # a running download goes on; the menu brings the window back
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
