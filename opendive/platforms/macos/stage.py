"""The right half of the onboarding: one animated scene per step, drawn in code.

Every scene is a function of time, so it can be tested and previewed frame by frame.
"""
from __future__ import annotations

import math

from AppKit import (NSAffineTransform, NSAttributedString, NSBezierPath, NSEvent, NSFontAttributeName,
                    NSForegroundColorAttributeName, NSGradient, NSGraphicsContext, NSMakeRect, NSShadow)
import objc

from . import mascot
from .ui import (CARD, DIM, EMBER, GOOD, LINE, LINK, OFF, PICK, PICK_LINE, TEXT, WHITE, WIN_BG, Panel, _color, cap, cap_font, draw_text,
                 font, icon, rounded, safe, slab, spring)

TINT = (_color(0xFFE4D9, 0x2A1B18), _color(0xFFF6F1, 0x1C1D23))


def ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def ramp(t: float, a: float, b: float) -> float:
    return ease((t - a) / (b - a))


class Stage(Panel):
    scene = ""
    now = 0.0
    born = -9.0
    mood, since = "idle", -9.0
    look = (0.0, 0.0)
    level = 0.0
    words = ""                       # what the character says
    said = -9.0
    lit: tuple = ()                  # keys that are down (indexes)
    keys: tuple = ()
    on = 0                           # permissions already allowed
    pill = "Ready"

    @objc.python_method
    def show(self, scene: str) -> None:
        if scene != self.scene:
            self.scene, self.born = scene, self.now
            self.setNeedsDisplay_(True)

    @objc.python_method
    def feel(self, mood: str) -> None:
        if mood != self.mood:
            self.mood, self.since = mood, self.now
            self.setNeedsDisplay_(True)

    @objc.python_method
    def say(self, words: str) -> None:
        if words != self.words:
            self.words, self.said = words, self.now
            self.setAccessibilityElement_(bool(words))
            self.setAccessibilityRole_("AXStaticText")
            self.setAccessibilityValue_(words)
            self.setNeedsDisplay_(True)

    @objc.python_method
    def step(self, now: float) -> None:
        self.now = now
        tx = ty = 0.0
        if self.window() is not None and self.mood != "sad":
            m = NSEvent.mouseLocation()
            f = self.window().convertRectToScreen_(self.convertRect_toView_(self.bounds(), None))
            dx = m.x - f.origin.x - f.size.width / 2
            dy = f.origin.y + f.size.height * 0.55 - m.y
            d = max(1.0, math.hypot(dx, dy))
            k = min(1.0, d / 220)
            tx, ty = dx / d * k, dy / d * k
        elif self.mood == "sad":
            ty = 0.8
        self.look = (self.look[0] + (tx - self.look[0]) * 0.15, self.look[1] + (ty - self.look[1]) * 0.15)
        self.setNeedsDisplay_(True)

    @property
    def dark(self) -> bool:
        return "Dark" in str(self.effectiveAppearance().bestMatchFromAppearancesWithNames_(
            ["NSAppearanceNameAqua", "NSAppearanceNameDarkAqua"]))

    # ------------------------------------------------------------------ drawing
    @safe
    def drawRect_(self, r):
        b = self.bounds()
        w, h = b.size.width, b.size.height
        card = rounded(b, 28)
        NSGradient.alloc().initWithStartingColor_endingColor_(*TINT).drawInBezierPath_angle_(card, 90)
        NSGraphicsContext.saveGraphicsState()
        card.addClip()
        t = max(0.0, self.now - self.born)
        self._bubbles(w, h)
        k = 0.94 + 0.06 * spring(t, 0.7)                     # each scene settles in
        tr = NSAffineTransform.transform()
        tr.translateXBy_yBy_(w / 2, h / 2)
        tr.scaleBy_(k)
        tr.translateXBy_yBy_(-w / 2, -h / 2)
        tr.concat()
        fn = getattr(self, "scene_" + self.scene, None)
        if fn is not None:
            fn(w, h, t)
        NSGraphicsContext.restoreGraphicsState()

    @objc.python_method
    def _bubbles(self, w, h):
        for i in range(9):                                    # it is a diver, after all
            v = 14 + i * 5 % 17
            y = h + 20 - (self.now * v + i * 97) % (h + 60)
            x = w * (0.08 + 0.84 * ((i * 0.377) % 1)) + 7 * math.sin(self.now * 0.9 + i)
            r = 3 + (i * 7) % 9
            EMBER.colorWithAlphaComponent_(0.16).setStroke()
            p = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(x - r, y - r, 2 * r, 2 * r))
            p.setLineWidth_(1.5)
            p.stroke()

    @objc.python_method
    def _mascot(self, x, y, R, mood=None, look=None):
        mascot.draw(x, y, R, mood or self.mood, self.now, self.now - self.since, look or self.look, self.dark, self.level)

    @objc.python_method
    def _card(self, x, y, w, h, radius=18.0):
        NSGraphicsContext.saveGraphicsState()
        s = NSShadow.alloc().init()
        s.setShadowBlurRadius_(24)
        s.setShadowOffset_((0, -8))
        s.setShadowColor_(_color(0x7A2A12, 0x000000, 0.16, 0.45))
        s.set()
        CARD.setFill()
        rounded(NSMakeRect(x, y, w, h), radius).fill()
        NSGraphicsContext.restoreGraphicsState()

    @objc.python_method
    def _speech(self, text, cx, y, width, since, size=15.5):
        if not text:
            return
        a = NSAttributedString.alloc().initWithString_attributes_(
            text, {NSFontAttributeName: font(size, "semibold"), NSForegroundColorAttributeName: TEXT})
        fit = a.boundingRectWithSize_options_((width - 40, 300), 1).size
        w, h = math.ceil(fit.width) + 40, math.ceil(fit.height) + 26
        k = spring(self.now - since, 0.55)
        NSGraphicsContext.saveGraphicsState()
        tr = NSAffineTransform.transform()
        tr.translateXBy_yBy_(cx, y)
        tr.scaleBy_(0.8 + 0.2 * k)
        tr.concat()
        self._card(-w / 2, 0, w, h, 16)
        tail = NSBezierPath.bezierPath()
        tail.moveToPoint_((-9, 1))
        tail.lineToPoint_((0, -9))
        tail.lineToPoint_((9, 1))
        tail.closePath()
        CARD.setFill()
        tail.fill()
        a.drawWithRect_options_(NSMakeRect(-fit.width / 2, 13, fit.width + 2, fit.height + 4), 1)
        NSGraphicsContext.restoreGraphicsState()

    # ------------------------------------------------------------------ scenes
    @objc.python_method
    def scene_hello(self, w, h, t):
        self._mascot(w / 2, h * 0.46, 106)
        a = self.now * 0.7
        mascot.draw_cursor(w / 2 + 112 + 10 * math.sin(a), h * 0.46 + 78 + 8 * math.cos(a * 1.3), 42)

    @objc.python_method
    def scene_buddy(self, w, h, t):
        self._mascot(w / 2, h * 0.38, 84)
        self._speech(self.words, w / 2, h * 0.70, w - 48, self.said)

    @objc.python_method
    def scene_update(self, w, h, t):
        self._mascot(w / 2, h * 0.39, 68)
        self._speech(self.words, w / 2, h * 0.76, w - 48, self.said)

    @objc.python_method
    def scene_allow(self, w, h, t):
        """A little System Settings: shows which switch to look for, and flips along with the real ones."""
        x, y, cw, ch = 30, 54, w - 60, 232
        self._card(x, y, cw, ch)
        for i, c in enumerate((0xFF5F57, 0xFEBC2E, 0x28C840)):
            _color(c, c).setFill()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(x + 16 + i * 16, y + 15, 10, 10)).fill()
        draw_text("Privacy & Security", NSMakeRect(x, y + 8, cw, 24), font(12.5, "bold"), TEXT, center=True)
        names = (("eye.fill", "Screen Recording"), ("cursorarrow.rays", "Accessibility"), ("mic.fill", "Microphone"))
        for i, (sym, name) in enumerate(names):
            ry = y + 48 + i * 58
            here = i == min(self.on, 2) and self.on < 3
            if here:
                PICK.setFill()
                rounded(NSMakeRect(x + 10, ry, cw - 20, 50), 12).fill()
            icon(sym, NSMakeRect(x + 20, ry + 11, 28, 28), 16, EMBER)
            draw_text(name, NSMakeRect(x + 58, ry + 5, 200, 20), font(13.5, "bold"), TEXT)
            draw_text("OpenDive", NSMakeRect(x + 58, ry + 24, 200, 18), font(12), DIM)
            cycle = t % 3.2
            on = 1.0 if i < self.on else ramp(cycle, 1.1, 1.4) * (1 - ramp(cycle, 2.9, 3.2)) if here else 0.0
            sx, sy = x + cw - 62, ry + 13
            (_color(0x34C759, 0x34C759) if on > 0.5 else OFF).setFill()
            rounded(NSMakeRect(sx, sy, 42, 25), 12.5).fill()
            WHITE.setFill()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(sx + 2 + 17 * on, sy + 2, 21, 21)).fill()
            if here:
                go = ramp(cycle, 0.2, 0.95)
                press = ramp(cycle, 0.95, 1.1) * (1 - ramp(cycle, 1.2, 1.4))
                mascot.draw_cursor(sx + 24 + 40 * (1 - go), sy + 14 + 60 * (1 - go), 26, press)
        self._mascot(w / 2, h - 104, 50)

    @objc.python_method
    def scene_demo(self, w, h, t):
        """One request from start to finish: heard, done, answered."""
        c = t % 8.0
        said = "“Reply yes, Friday works.”"
        x, y, cw, ch = 30, 28, w - 60, 236
        self._card(x, y, cw, ch)
        PICK.setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(x + 18, y + 18, 34, 34)).fill()
        draw_text("M", NSMakeRect(x + 18, y + 18, 34, 34), font(15, "bold"), LINK, center=True)
        draw_text("Maya", NSMakeRect(x + 62, y + 17, 200, 18), font(13.5, "bold"), TEXT)
        draw_text("Lunch on Friday?", NSMakeRect(x + 62, y + 35, 220, 18), font(12.5), DIM)
        LINE.setFill()
        NSBezierPath.fillRect_(NSMakeRect(x + 18, y + 66, cw - 36, 1.5))
        fx, fy, fw = x + 18, y + 82, cw - 36
        active = c > 3.1
        p = rounded(NSMakeRect(fx, fy, fw, 80), 12)
        (PICK_LINE if active else LINE).setStroke()
        p.setLineWidth_(2)
        p.stroke()
        text = "Yes, Friday works! See you then."
        shown = text[:int(len(text) * ramp(c, 3.3, 5.0))]
        draw_text(shown + ("|" if active and c < 5.4 and int(c * 3) % 2 else ""), NSMakeRect(fx + 14, fy + 10, fw, 20),
                  font(13.5, "medium"), TEXT)
        sent = ramp(c, 6.0, 6.25)
        bx, by = x + cw - 104, y + 180
        down = ramp(c, 5.85, 5.95) * (1 - ramp(c, 6.05, 6.2))
        NSGraphicsContext.saveGraphicsState()
        tr = NSAffineTransform.transform()
        tr.translateXBy_yBy_(bx, by)
        tr.concat()
        green, lip = _color(0x3E9A00, 0x3E9A00), _color(0x2C6F00, 0x2C6F00)
        top = slab(NSMakeRect(0, 0, 86, 40), green if sent > 0.5 else _color(0xEE4F2A, 0xEE4F2A),
                   lip if sent > 0.5 else _color(0xB93514, 0xB93514), down > 0.5, 11)
        draw_text("SENT" if sent > 0.5 else "SEND", top, font(13, "bold"), WHITE, center=True)
        NSGraphicsContext.restoreGraphicsState()
        a = ramp(c, 2.3, 3.0)
        b = ramp(c, 5.1, 5.8)
        px = (w * 0.5) + (fx + 70 - w * 0.5) * a + (bx + 46 - fx - 70) * b
        py = (h - 96) + (fy + 26 - h + 96) * a + (by + 20 - fy - 26) * b
        mood = "listen" if c < 2.0 else "happy" if c > 6.1 else "idle"
        self.level = abs(math.sin(self.now * 9)) * 0.9 if c < 2.0 else 0.0
        if c > 6.1:
            mascot.draw(w / 2, h - 92, 46, "happy", self.now, c - 6.1, (0, 0), self.dark)
        else:
            self._mascot(w / 2, h - 92, 46, mood, (0.0, -0.8) if c > 2.3 else None)
        if c > 2.2:
            mascot.draw_cursor(px, py, 28, down)
        if 0.25 < c < 2.4:
            self._speech(said, w / 2, h - 194, w - 60, self.now - (c - 0.25), 14.5)

    @objc.python_method
    def scene_keys(self, w, h, t):
        self._mascot(w / 2, h * 0.30, 66)
        size = [max(74, 26 + 11 * len(cap(k))) for k in self.keys]
        total = sum(size) + 12 * (len(size) - 1)
        x, y = (w - total) / 2, h * 0.58
        for i, (k, kw) in enumerate(zip(self.keys, size)):
            on = i in self.lit
            NSGraphicsContext.saveGraphicsState()
            tr = NSAffineTransform.transform()
            tr.translateXBy_yBy_(x, y)
            if not on and not self.lit:                       # they nudge you, one after the other
                n = max(0.0, math.sin(t * 3.2 - i * 0.7)) ** 6
                tr.translateXBy_yBy_(0, -5 * n)
            tr.concat()
            top = slab(NSMakeRect(0, 0, kw, 78), EMBER if on else CARD, _color(0xB93514, 0xB93514) if on else LINE, on, 16,
                       None if on else LINE)
            draw_text(cap(k), top, cap_font(k, 17), WHITE if on else TEXT, center=True)
            NSGraphicsContext.restoreGraphicsState()
            x += kw + 12

    @objc.python_method
    def scene_try(self, w, h, t):
        self._mascot(w / 2, h * 0.36, 82)
        text = self.pill
        f = font(15, "bold")
        tw = NSAttributedString.alloc().initWithString_attributes_(text, {NSFontAttributeName: f}).size().width + 44
        good = self.mood == "happy"
        self._card((w - tw) / 2, h * 0.64, tw, 40, 20)
        if good:
            WIN_BG.setFill()
            rounded(NSMakeRect((w - tw) / 2, h * 0.64, tw, 40), 20).fill()
        draw_text(text, NSMakeRect((w - tw) / 2, h * 0.64, tw, 40), f, GOOD if good else TEXT, center=True)
        self._speech(self.words, w / 2, h * 0.64 + 60, w - 48, self.said, 14)

    @objc.python_method
    def scene_where(self, w, h, t):
        """Asked where something is, it points and does not click."""
        c = t % 6.0
        x, y, cw = 30, 52, w - 60
        self._card(x, y, cw, 236)
        draw_text("Appearance", NSMakeRect(x, y + 12, cw, 22), font(13.5, "bold"), TEXT, center=True)
        tw = (cw - 60) / 3
        for i, (name, a, b) in enumerate((("Light", 0xF2F2F5, 0xFFFFFF), ("Dark", 0x2A2C34, 0x3B3E49),
                                          ("Auto", 0x8D90A0, 0xF2F2F5))):
            bx = x + 18 + i * (tw + 12)
            _color(a, a).setFill()
            rounded(NSMakeRect(bx, y + 56, tw, 84), 12).fill()
            _color(b, b).setFill()
            rounded(NSMakeRect(bx + 12, y + 76, tw - 24, 64), 6).fill()
            draw_text(name, NSMakeRect(bx, y + 148, tw, 20), font(12.5, "semibold"), TEXT, center=True)
        k = ramp(c, 1.6, 2.4)
        dx = x + 18 + tw + 12
        if c > 2.3:
            pulse = 0.5 + 0.5 * math.sin(self.now * 6)
            ring = rounded(NSMakeRect(dx - 6 - 3 * pulse, y + 50 - 3 * pulse, tw + 12 + 6 * pulse, 124 + 6 * pulse), 18)
            EMBER.colorWithAlphaComponent_(ramp(c, 2.3, 2.6)).setStroke()
            ring.setLineWidth_(3.5)
            ring.stroke()
        self._mascot(w / 2, h - 92, 46, "idle", (0.0, -0.8))
        if 0.2 < c < 1.8:
            self._speech("“Where do I turn on dark mode?”", w / 2, h - 194, w - 60, self.now - (c - 0.2), 14.5)
        if c > 1.5:
            sx, sy, ex, ey = w / 2 + 40, h - 110, dx + tw * 0.62, y + 122
            mascot.draw_cursor(sx + (ex - sx) * k, sy + (ey - sy) * k, 30)
