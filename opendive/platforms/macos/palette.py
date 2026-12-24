"""Command palette on macOS: a Spotlight-like box with recent requests and saved skills.

Same content and history as opendive/palette.py. It is a non-activating panel, so the app you were in stays in front
and gets the keyboard back by itself when the palette closes.
"""
from __future__ import annotations

import objc
import Quartz
from AppKit import (NSBackingStoreBuffered, NSColor, NSFocusRingTypeNone, NSMakeRect, NSScreen, NSTextField)
from Foundation import NSObject
from PyObjCTools import AppHelper

from ... import palette as shared
from .overlay import _BEHAVIOR, _STYLE, _KeyPanel
from .ui import CARD, DIM, EMBER, LINE, PICK, TEXT, Panel, draw_text, font, icon, rounded, safe

W, HEAD, ROW, FOOT = 620, 66, 44, 34


class _List(Panel):
    """Everything below and around the text field, drawn in one go."""

    rows: list = []
    at = -1
    owner = None

    @safe
    def drawRect_(self, r):
        b = self.bounds()
        p = rounded(NSMakeRect(1, 1, b.size.width - 2, b.size.height - 2), 20)
        CARD.setFill()
        p.fill()
        LINE.setStroke()
        p.setLineWidth_(2)
        p.stroke()
        icon("sparkle.magnifyingglass", NSMakeRect(20, 18, 30, 30), 21, EMBER)
        LINE.setFill()
        rounded(NSMakeRect(18, HEAD - 1, W - 36, 1.5), 0.7).fill()
        for i, (kind, text) in enumerate(self.rows):
            y = HEAD + 6 + i * ROW
            if i == self.at:
                PICK.setFill()
                rounded(NSMakeRect(10, y, W - 20, ROW - 4), 11).fill()
            skill = kind == "skill"
            icon("graduationcap.fill" if skill else "clock", NSMakeRect(22, y + 6, 28, 28), 14, EMBER if skill else DIM)
            draw_text(text if len(text) < 62 else text[:60] + "…", NSMakeRect(60, y, W - 160, ROW - 4), font(14.5, "medium"), TEXT)
            draw_text("skill" if skill else "recent", NSMakeRect(W - 78, y, 60, ROW - 4), font(12, "semibold"), DIM)
        draw_text("↩ send     ↑↓ choose     esc close", NSMakeRect(22, b.size.height - FOOT, 400, FOOT - 6), font(12), DIM)

    def acceptsFirstMouse_(self, event):
        return True

    def mouseDown_(self, event):
        y = self.convertPoint_fromView_(event.locationInWindow(), None).y
        i = int((y - HEAD - 6) // ROW)
        if 0 <= i < len(self.rows):
            self.at = i
            self.owner.send()


class MacPalette(NSObject):
    @objc.python_method
    def build(self, on_submit, skills=None, history_file=None):
        self.on_submit, self.skills, self.history_file = on_submit, skills or (lambda: []), history_file
        p = self.panel = _KeyPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, 200), _STYLE, NSBackingStoreBuffered, False)
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(True)
        p.setHidesOnDeactivate_(False)
        p.setCollectionBehavior_(_BEHAVIOR)
        p.setLevel_(Quartz.CGWindowLevelForKey(Quartz.kCGScreenSaverWindowLevelKey))
        p.setReleasedWhenClosed_(False)
        p.setDelegate_(self)
        v = self.view = _List.alloc().initWithFrame_(NSMakeRect(0, 0, W, 200))
        v.owner = self
        f = self.field = NSTextField.alloc().initWithFrame_(NSMakeRect(60, 19, W - 84, 28))
        f.setBezeled_(False)
        f.setDrawsBackground_(False)
        f.setFocusRingType_(NSFocusRingTypeNone)
        f.setFont_(font(20, "medium"))
        f.setTextColor_(TEXT)
        f.setPlaceholderString_("Ask OpenDive…")
        f.setAccessibilityLabel_("Ask OpenDive")
        f.cell().setUsesSingleLineMode_(True)
        f.cell().setScrollable_(True)
        f.setDelegate_(self)
        v.addSubview_(f)
        p.setContentView_(v)
        return self

    @property
    def is_open(self) -> bool:
        return bool(self.panel.isVisible())

    @objc.python_method
    def toggle(self):
        self.close() if self.is_open else self.open()

    @objc.python_method
    def open(self):
        self.field.setStringValue_("")
        self.refill()
        self.panel.makeKeyAndOrderFront_(None)
        self.panel.makeFirstResponder_(self.field)

    @objc.python_method
    def ask(self, start: str):
        """Open with the beginning of a sentence for the user to finish."""
        self.open()
        self.field.setStringValue_(start)
        self.refill()
        editor = self.field.currentEditor()
        if editor is not None:
            editor.setSelectedRange_((len(start), 0))

    @objc.python_method
    def close(self):
        self.panel.orderOut_(None)

    @objc.python_method
    def refill(self):
        q = str(self.field.stringValue())
        self.view.rows = shared.build_rows(q, shared.load_history(self.history_file), self.skills())
        self.view.at = -1
        h = HEAD + FOOT + (len(self.view.rows) * ROW + 8 if self.view.rows else 0)
        s = NSScreen.screens()[0].frame().size
        self.panel.setFrame_display_(NSMakeRect((s.width - W) / 2, s.height * 0.76 - h, W, h), True)
        self.view.setFrame_(NSMakeRect(0, 0, W, h))
        self.view.setNeedsDisplay_(True)

    @objc.python_method
    def choose(self, step: int):
        n = len(self.view.rows)
        if n:
            self.view.at = max(-1, min(n - 1, self.view.at + step))
            self.view.setNeedsDisplay_(True)

    @objc.python_method
    def send(self):
        typed = " ".join(str(self.field.stringValue()).split())
        text = shared.row_command(*self.view.rows[self.view.at]) if self.view.at >= 0 else typed
        self.close()                                 # the app behind gets the keyboard back first
        if text:
            shared.add_history(text, self.history_file)
            AppHelper.callLater(0.12, self.on_submit, text)

    def controlTextDidChange_(self, note):
        self.refill()

    def control_textView_doCommandBySelector_(self, control, view, sel):
        name = sel if isinstance(sel, str) else sel.decode()
        act = {"insertNewline:": self.send, "cancelOperation:": self.close, "moveDown:": lambda: self.choose(1),
               "moveUp:": lambda: self.choose(-1)}.get(name)
        if act is None:
            return False
        act()
        return True

    def windowDidResignKey_(self, note):
        self.close()
