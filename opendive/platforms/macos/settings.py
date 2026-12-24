"""Setup and settings in one native window: permissions, provider key, behaviour."""
from __future__ import annotations

import threading

import objc
from AppKit import (NSApplication, NSBackingStoreBuffered, NSButton, NSColor, NSFont, NSLayoutAttributeLeading,
                    NSLayoutAttributeCenterY, NSPopUpButton, NSSecureTextField,
                    NSStackView, NSStackViewDistributionEqualSpacing, NSTextField, NSUserInterfaceLayoutOrientationHorizontal,
                    NSUserInterfaceLayoutOrientationVertical, NSWindow, NSWindowCollectionBehaviorFullScreenAuxiliary,
                    NSWindowCollectionBehaviorMoveToActiveSpace, NSWindowStyleMaskClosable, NSWindowStyleMaskTitled)
from Foundation import NSMakeRect, NSObject, NSTimer
from PyObjCTools import AppHelper

from ...config import has_key, persist_settings
from ...settings_app import validate_key
from . import permissions
from .hotkeys import pretty

W = 500
PROVIDERS = (("gemini", "Gemini", "gemini_api_key", "aistudio.google.com/apikey"),
             ("openai", "OpenAI", "api_key", "platform.openai.com/api-keys"))
REPLIES = (("bubbles", "On screen"), ("voice", "Spoken"), ("both", "On screen and spoken"))


def _label(text: str, size: float = 13, bold: bool = False, dim: bool = False, wrap: float = 0):
    f = NSTextField.wrappingLabelWithString_(text) if wrap else NSTextField.labelWithString_(text)
    f.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
    if dim:
        f.setTextColor_(NSColor.secondaryLabelColor())
    if wrap:
        f.setPreferredMaxLayoutWidth_(wrap)
    return f


def _stack(views, vertical: bool, gap: float, width: float | None = None):
    s = NSStackView.stackViewWithViews_(views)
    s.setOrientation_(NSUserInterfaceLayoutOrientationVertical if vertical else NSUserInterfaceLayoutOrientationHorizontal)
    s.setAlignment_(NSLayoutAttributeLeading if vertical else NSLayoutAttributeCenterY)
    s.setSpacing_(gap)
    if width:
        s.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
    return s


def _row(left, right):
    """left ............ right"""
    s = _stack([left, right], False, 12, W)
    s.setDistribution_(NSStackViewDistributionEqualSpacing)
    return s


class SettingsWindow(NSObject):
    @objc.python_method
    def build(self, app):
        self.app, self.cfg = app, app.cfg
        self.rows = {}
        views = [_label("Permissions", 13, bold=True),
                 _label("macOS asks you to allow these. Screen Recording takes effect after a restart of OpenDive.",
                        11.5, dim=True, wrap=W)]
        for i, p in enumerate(permissions.ALL):
            state = _label("", 12)
            btn = NSButton.buttonWithTitle_target_action_("Allow…", self, "allow:")
            btn.setTag_(i)
            btn.setAccessibilityLabel_(f"Allow {p.title}")
            text = _stack([_label(p.title), _label(f"To {p.why}", 11.5, dim=True)], True, 1)
            right = _stack([state, btn], False, 8)
            views.append(_row(text, right))
            self.rows[p.key] = (state, btn)

        self.provider = self._popup([t for _, t, _, _ in PROVIDERS], "providerChanged:", "AI provider")
        self.provider.selectItemAtIndex_([p[0] for p in PROVIDERS].index(self.cfg.provider))
        self.key = NSSecureTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 300, 24))
        self.key.setAccessibilityLabel_("API key")
        self.key.widthAnchor().constraintEqualToConstant_(W - 90).setActive_(True)
        self.save = NSButton.buttonWithTitle_target_action_("Save key", self, "saveKey:")
        self.key_note = _label("", 11.5, dim=True, wrap=W)
        last_permission = views[-1]
        views += [_label("AI provider", 13, bold=True), _row(_label("Provider"), self.provider),
                  _stack([self.key, self.save], False, 8), self.key_note]

        self.reply = self._popup([t for _, t in REPLIES], "replyChanged:", "Replies")
        self.reply.selectItemAtIndex_(max(0, [r[0] for r in REPLIES].index(self.cfg.reply_mode)
                                          if self.cfg.reply_mode in dict(REPLIES) else 0))
        views += [_label("Behaviour", 13, bold=True), _row(_label("Replies"), self.reply),
                  _label(f"Talk: {pretty(self.cfg.hotkey)}    Type: {pretty(self.cfg.text_hotkey)}    "
                         "Stop: press Esc twice", 11.5, dim=True)]

        self.go = NSButton.buttonWithTitle_target_action_("Restart OpenDive", self, "restart:")
        self.go.setKeyEquivalent_("\r")
        self.todo = _label("", 11.5, dim=True)
        views.append(_row(self.todo, self.go))

        col = _stack(views, True, 9)
        for v in (last_permission, self.key_note):       # gaps between the sections
            col.setCustomSpacing_afterView_(18, v)
        col.setEdgeInsets_((20, 24, 20, 24))
        self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W + 48, 400), NSWindowStyleMaskTitled | NSWindowStyleMaskClosable, NSBackingStoreBuffered, False)
        self.win.setTitle_("OpenDive")
        self.win.setReleasedWhenClosed_(False)
        self.win.setCollectionBehavior_(NSWindowCollectionBehaviorMoveToActiveSpace
                                        | NSWindowCollectionBehaviorFullScreenAuxiliary)   # come to the user, not vice versa
        self.win.setContentView_(col)
        self.win.setContentSize_(col.fittingSize())
        self.win.setDelegate_(self)
        self.timer = None
        self._show_provider()
        self.refresh_(None)

    @objc.python_method
    def _popup(self, titles, action, name):
        p = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(0, 0, 200, 25), False)
        p.addItemsWithTitles_(titles)
        p.setTarget_(self)
        p.setAction_(action)
        p.setAccessibilityLabel_(name)
        return p

    @objc.python_method
    def show(self):
        self.refresh_(None)
        if self.timer is None:
            self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0, self, "refresh:", None, True)
        if not self.win.isVisible():
            self.win.center()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.win.makeKeyAndOrderFront_(None)
        self.win.orderFrontRegardless()

    def windowWillClose_(self, note):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None

    # ------------------------------------------------------------------ state
    def refresh_(self, timer):
        left = []
        for p in permissions.ALL:
            ok = permissions.granted(p.key)
            state, btn = self.rows[p.key]
            state.setStringValue_("Allowed" if ok else "")
            state.setTextColor_(NSColor.systemGreenColor() if ok else NSColor.secondaryLabelColor())
            btn.setHidden_(ok)
            if not ok and p.key != "microphone":
                left.append(p.title)
        if not has_key(self.cfg):
            left.append("an API key")
        self.todo.setStringValue_("Still needed: " + ", ".join(left) if left else "Ready to go.")
        self.go.setTitle_("Restart OpenDive" if self.app.backend is not None or left else "Start OpenDive")

    @objc.python_method
    def _entry(self):
        return PROVIDERS[self.provider.indexOfSelectedItem()]

    @objc.python_method
    def _show_provider(self):
        name, title, field, where = self._entry()
        have = bool(getattr(self.cfg, field))
        self.key.setStringValue_("")
        self.key.setPlaceholderString_("Key saved. Paste a new one to replace it" if have else f"Paste your {title} key")
        self.key_note.setStringValue_(f"Get a key at {where}. It is stored only on this Mac, in ~/.config/opendive.")

    # ------------------------------------------------------------------ actions
    def allow_(self, sender):
        permissions.request(permissions.ALL[sender.tag()].key)

    def providerChanged_(self, sender):
        name = self._entry()[0]
        persist_settings({"provider": name})
        self.cfg.provider = name if self.app.backend is None else self.cfg.provider    # a running session keeps its own
        self._show_provider()
        if self.app.backend is not None:
            self.key_note.setStringValue_("Restart OpenDive to switch provider.")

    def saveKey_(self, sender):
        name, title, field, _ = self._entry()
        key = str(self.key.stringValue()).strip()
        if not key:
            return
        self.save.setEnabled_(False)
        self.key_note.setStringValue_("Checking the key…")

        def check():
            ok, msg = validate_key(name, key, self.cfg.base_url)
            AppHelper.callAfter(done, ok, msg)

        def done(ok, msg):
            self.save.setEnabled_(True)
            if ok:
                persist_settings({"api_key": key}, table=name)
                setattr(self.cfg, field, key)
                self._show_provider()
                self.refresh_(None)
            self.key_note.setStringValue_(msg + (". Saved." if ok else ". Not saved."))
        threading.Thread(target=check, daemon=True).start()

    def replyChanged_(self, sender):
        self._set("reply_mode", REPLIES[sender.indexOfSelectedItem()][0])

    @objc.python_method
    def _set(self, key, value):
        persist_settings({key: value})
        setattr(self.cfg, key, value)
        s = self.app.backend.session if self.app.backend is not None else None
        if s is not None and key == "reply_mode":
            s.reply_mode = value

    def restart_(self, sender):
        from .app import relaunch

        relaunch()
