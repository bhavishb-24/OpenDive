"""Full-screen calibration board (OpenAI and Gemini providers)."""
from __future__ import annotations

import Quartz
from AppKit import NSBackingStoreBuffered, NSImage, NSImageView, NSPanel, NSScreen, NSWindowStyleMaskBorderless

from .ocr import rgb_to_cgimage


class Board:
    win = None

    def show(self, rgb) -> None:
        f = NSScreen.screens()[0].frame()
        self.win = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            f, NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False)
        self.win.setReleasedWhenClosed_(False)
        self.win.setHidesOnDeactivate_(False)
        self.win.setLevel_(Quartz.CGWindowLevelForKey(Quartz.kCGScreenSaverWindowLevelKey) + 1)
        view = NSImageView.alloc().initWithFrame_(f)
        view.setImage_(NSImage.alloc().initWithCGImage_size_(rgb_to_cgimage(rgb), f.size))
        self.win.setContentView_(view)
        self.win.orderFrontRegardless()

    def hide(self) -> None:
        if self.win is not None:
            self.win.orderOut_(None)
            self.win = None
