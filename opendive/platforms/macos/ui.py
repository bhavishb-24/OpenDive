"""Small set of native controls shared by onboarding and settings, so both look like one app.

Playful on purpose: rounded heavy type, thick borders, buttons with a lip that press down, and a character that reacts.
Text is at least 4.5:1 against its background in light and dark (3:1 for the large bold text on coloured buttons).
"""
from __future__ import annotations

import logging
import math
import threading

import objc
from AppKit import (NSAccessibilityRadioButtonRole, NSAffineTransform, NSAttributedString, NSBezierPath, NSButton, NSColor,
                    NSCursor, NSEvent, NSFocusRingTypeNone, NSFont, NSFontAttributeName, NSFontDescriptorSystemDesignRounded,
                    NSForegroundColorAttributeName,
                    NSGraphicsContext, NSImage, NSImageSymbolConfiguration, NSLineBreakByTruncatingTail, NSMakeRect,
                    NSPasteboard, NSPasteboardTypeString, NSSecureTextField, NSTextAlignmentCenter, NSTextField, NSURL,
                    NSView, NSWorkspace)
from Foundation import NSObject, NSTimer
from PyObjCTools import AppHelper

from ...config import persist_settings
from ...settings_app import validate_key
from . import permissions

# provider, name, one-line description, config key, where to get a key, link text, how its keys start
PROVIDERS = (
    ("gemini", "Gemini", "Free to start", "gemini_api_key", "https://aistudio.google.com/apikey", "Get a free key",
     ("AIza", "AQ.")),
    ("openai", "OpenAI", "Pay as you go", "api_key", "https://platform.openai.com/api-keys", "Get a key", ("sk-",)),
)


log = logging.getLogger("opendive.macos.ui")


def _color(light: int, dark: int, la: float = 1.0, da: float = 1.0):
    def pick(appearance):
        name = str(appearance.bestMatchFromAppearancesWithNames_(["NSAppearanceNameAqua", "NSAppearanceNameDarkAqua"]))
        c, a = (dark, da) if "Dark" in name else (light, la)
        return NSColor.colorWithSRGBRed_green_blue_alpha_((c >> 16) / 255, (c >> 8 & 255) / 255, (c & 255) / 255, a)
    return NSColor.colorWithName_dynamicProvider_(None, pick)


BG = _color(0xFFFFFF, 0x17181C)
CARD = _color(0xFFFFFF, 0x1F2126)
LINE = _color(0xE2E2E4, 0x3A3D45)
TEXT = _color(0x3C3C42, 0xF4F4F6)
DIM = _color(0x6B6B73, 0xA9ABB4)
LINK = _color(0xC23B15, 0xFF9478)
EMBER = _color(0xFF6B4A, 0xFF6B4A)
GOOD = _color(0x2C7600, 0x7FE03A)
BAD = _color(0xBC1D26, 0xFF8A8A)
WHITE = _color(0xFFFFFF, 0xFFFFFF)
MAIN, MAIN_LIP = _color(0xEE4F2A, 0xEE4F2A), _color(0xB93514, 0xB93514)          # main button and its lower edge
WIN, WIN_LIP = _color(0x3E9A00, 0x3E9A00), _color(0x2C6F00, 0x2C6F00)
OFF, ON_OFF = _color(0xE5E5E7, 0x34373F), _color(0x8A8A92, 0x7D808A)
PICK, PICK_LINE = _color(0xFFF0EC, 0x3A2620), _color(0xFF8F74, 0xE0613F)          # selected card
WIN_BG, BAD_BG = _color(0xDDF7C8, 0x1E2F14), _color(0xFFE1E1, 0x3A1E20)           # feedback at the bottom
EYE, INK = _color(0xFFFFFF, 0xFFFFFF), _color(0x3A1A12, 0x3A1A12)
LIP = 4


def font(size: float, weight: str = "regular"):
    f = NSFont.systemFontOfSize_weight_(size, {"regular": 0.23, "medium": 0.3, "semibold": 0.4, "bold": 0.56}[weight])
    d = f.fontDescriptor().fontDescriptorWithDesign_(NSFontDescriptorSystemDesignRounded)
    return NSFont.fontWithDescriptor_size_(d, size) if d is not None else f


def spring(t: float, dur: float = 0.6) -> float:
    """0 -> 1 with one soft overshoot."""
    if t <= 0:
        return 0.0
    x = t / dur
    return 1.0 if x >= 1 else 1 - math.exp(-6.5 * x) * math.cos(8.5 * x)


def slab(b, face, lip, down: bool = False, radius: float = 15, line=None):
    """A raised block: the face sits LIP points above its darker edge, or on it while pressed."""
    w, h = b.size.width, b.size.height
    lip.setFill()
    rounded(NSMakeRect(0, LIP, w, h - LIP), radius).fill()
    y = LIP if down else 0
    top = NSMakeRect(0, y, w, h - LIP)
    if line is not None:
        line.setFill()
        rounded(top, radius).fill()
        face.setFill()
        rounded(_inset(top, 2), radius - 2).fill()
    else:
        face.setFill()
        rounded(top, radius).fill()
    return top


def safe(draw):
    """Cocoa ends the whole app when drawing raises. A missing decoration is better than that."""
    def drawRect_(self, rect):
        try:
            draw(self, rect)
        except Exception:
            log.exception("could not draw %s", type(self).__name__)
    return drawRect_


def rounded(rect, radius: float):
    return NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)


def _inset(r, d: float):
    return NSMakeRect(r.origin.x + d, r.origin.y + d, r.size.width - 2 * d, r.size.height - 2 * d)


def draw_text(text: str, rect, f, color, center: bool = False) -> None:
    s = NSAttributedString.alloc().initWithString_attributes_(text, {NSFontAttributeName: f,
                                                                    NSForegroundColorAttributeName: color})
    z = s.size()
    x = rect.origin.x + (rect.size.width - z.width) / 2 if center else rect.origin.x
    s.drawAtPoint_((x, rect.origin.y + (rect.size.height - z.height) / 2))


def label(text: str, size: float = 13, weight: str = "regular", color=None, width: float = 0, center: bool = False):
    f = NSTextField.wrappingLabelWithString_(text) if width else NSTextField.labelWithString_(text)
    f.setFont_(font(size, weight))
    f.setTextColor_(color or TEXT)
    f.setSelectable_(False)
    if center:
        f.setAlignment_(NSTextAlignmentCenter)
    if width:
        f.setPreferredMaxLayoutWidth_(width)
    return f


def put(parent, view, x: float, y: float, w: float | None = None, h: float | None = None) -> float:
    """Place a view in a top-left coordinate system; returns the y below it."""
    if isinstance(view, NSTextField) and (w is None or h is None):
        fit = view.cell().cellSizeForBounds_(NSMakeRect(0, 0, w or 2000, 2000))
        w, h = w or math.ceil(fit.width) + 2, h or math.ceil(fit.height)
    view.setFrame_(NSMakeRect(x, y, w, h))
    parent.addSubview_(view)
    return y + h


class Panel(NSView):
    """Top-left origin, optionally filled."""

    fill = None

    def isFlipped(self):
        return True

    @safe
    def drawRect_(self, r):
        if self.fill is not None:
            self.fill.setFill()
            NSBezierPath.fillRect_(self.bounds())


class Pill(NSButton):
    """kind: main, win (green), plain (outlined), link."""

    kind = "plain"
    call = None

    def fire_(self, sender):
        if self.call is not None:
            self.call()

    def isFlipped(self):
        return True

    @safe
    def drawRect_(self, r):
        b, down, on = self.bounds(), self.cell().isHighlighted(), self.isEnabled()
        text = self.title().upper()
        if self.kind == "link":
            draw_text(text, b, font(13, "bold"), LINK.colorWithAlphaComponent_(0.6) if down else LINK)
            return
        if self.kind == "plain":
            top, color = slab(b, CARD, LINE, down, 12, LINE), TEXT
        elif not on:
            OFF.setFill()
            top = NSMakeRect(0, LIP, b.size.width, b.size.height - LIP)
            rounded(top, 15).fill()
            color = ON_OFF
        else:
            top = slab(b, *((WIN, WIN_LIP) if self.kind == "win" else (MAIN, MAIN_LIP)), down)
            color = WHITE
        draw_text(text, top, font(12.5 if self.kind == "plain" else 16, "bold"), color, center=True)

    def focusRingMaskBounds(self):
        return self.bounds()

    def drawFocusRingMask(self):
        rounded(self.bounds(), 6 if self.kind == "link" else 15).fill()

    def resetCursorRects(self):
        if self.kind == "link":
            self.addCursorRect_cursor_(self.bounds(), NSCursor.pointingHandCursor())


def pill(title: str, call, kind: str = "plain", hint: str = ""):
    b = Pill.alloc().initWithFrame_(NSMakeRect(0, 0, 80, 30))
    b.setTitle_(title)
    b.kind, b.call = kind, call
    b.setBordered_(False)
    b.setTarget_(b)
    b.setAction_("fire:")
    b.setAccessibilityLabel_(hint or title)
    return b


def icon(name: str, rect, size: float, color) -> None:
    """Draw an SF Symbol centred in a rect of a flipped view."""
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    if img is None:
        return
    conf = NSImageSymbolConfiguration.configurationWithPointSize_weight_scale_(size, 0.4, 2)
    img = img.imageWithSymbolConfiguration_(conf.configurationByApplyingConfiguration_(
        NSImageSymbolConfiguration.configurationWithHierarchicalColor_(color)))
    if img is None:
        return
    z = img.size()
    img.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
        NSMakeRect(rect.origin.x + (rect.size.width - z.width) / 2, rect.origin.y + (rect.size.height - z.height) / 2,
                   z.width, z.height), NSMakeRect(0, 0, 0, 0), 2, 1.0, True, None)


class Choice(NSButton):
    """One of a few options, shown as a card."""

    sub = ""
    symbol = ""
    on = False
    call = None

    def fire_(self, sender):
        self.call()

    def isFlipped(self):
        return True

    @safe
    def drawRect_(self, r):
        line = PICK_LINE if self.on else LINE
        top = slab(self.bounds(), PICK if self.on else CARD, line, self.cell().isHighlighted(), 16, line)
        y, h = top.origin.y, top.size.height
        icon(self.symbol, NSMakeRect(16, y + h / 2 - 15, 30, 30), 24, EMBER if self.on else DIM)
        draw_text(self.title(), NSMakeRect(58, y + h / 2 - 22, 200, 22), font(17, "bold"), LINK if self.on else TEXT)
        draw_text(self.sub, NSMakeRect(58, y + h / 2 + 1, 260, 18), font(13), DIM)
        if self.on:                                       # a tick as well, not colour alone
            icon("checkmark.circle.fill", NSMakeRect(top.size.width - 40, y + h / 2 - 12, 24, 24), 20, EMBER)

    def focusRingMaskBounds(self):
        return self.bounds()

    def drawFocusRingMask(self):
        rounded(self.bounds(), 14).fill()

    def accessibilityRole(self):
        return NSAccessibilityRadioButtonRole

    def accessibilityValue(self):
        return 1 if self.on else 0


class Field(NSView):
    """Rounded frame around the key field; ember while it is being edited."""

    active = False

    @safe
    def drawRect_(self, r):
        p = rounded(_inset(self.bounds(), 1), 15)
        (BG if self.active else CARD).setFill()
        p.fill()
        (PICK_LINE if self.active else LINE).setStroke()
        p.setLineWidth_(2)
        p.stroke()


class KeySecureField(NSSecureTextField):
    def becomeFirstResponder(self):
        ok = objc.super(KeySecureField, self).becomeFirstResponder()
        if ok:
            self.superview().active = True
            self.superview().setNeedsDisplay_(True)
        return ok


def friendly(msg: str, name: str) -> str:
    """validate_key's message in words that say what to do."""
    low = msg.lower()
    if "rejected" in low:
        return f"{name} doesn't know this key. Copy it again, all of it."
    if "lacks the model" in low:
        return f"This key works, but your {name} account can't use the model OpenDive needs."
    if "quota" in low or "429" in low:
        return f"This key has used up its {name} limit. Try again later or use another key."
    return f"Couldn't reach {name}. Check your internet and paste the key again."


class KeyPicker(NSObject):
    """Choose an AI, paste its key. The key is checked as soon as it is there and saved only if it works."""

    HEIGHT = 178
    SYMBOLS = {"gemini": "sparkles", "openai": "brain.head.profile"}

    @objc.python_method
    def build(self, cfg, width: float, changed, check=validate_key, split=False):
        """split: the cards and the key field become two views, `cards_view` and `key_view`, for two separate screens;
        whoever shows them also says how it went."""
        self.cfg, self.changed, self.check = cfg, changed, check
        self.busy, self.error, self.turn = False, "", 0
        self.timer = None
        v = self.view = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, width, self.HEIGHT))
        if split:
            self.cards_view = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, width, 92 * len(PROVIDERS)))
            v = self.key_view = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, width, 92))
        top = self.top = 0 if split else 92
        gap = 12
        cw = (width - gap) / 2
        self.cards = {}
        for i, (key, name, sub, *_rest) in enumerate(PROVIDERS):
            c = Choice.alloc().initWithFrame_(NSMakeRect(0, 0, cw, 78))
            c.setTitle_(name)
            c.sub, c.call = sub, (lambda key=key: self.choose(key))
            c.setBordered_(False)
            c.setTarget_(c)
            c.setAction_("fire:")
            c.setAccessibilityLabel_(f"{name}, {sub}")
            c.symbol = self.SYMBOLS[key]
            if split:
                put(self.cards_view, c, 0, i * 92, width, 80)
            else:
                put(v, c, i * (cw + gap), 0, cw, 78)
            self.cards[key] = c
        box = Field.alloc().initWithFrame_(NSMakeRect(0, 0, width, 54))
        put(v, box, 0, top, width, 54)
        f = self.field = KeySecureField.alloc().initWithFrame_(NSMakeRect(18, 16, width - 120, 22))
        f.setBezeled_(False)
        f.setDrawsBackground_(False)
        f.setFocusRingType_(NSFocusRingTypeNone)
        f.setFont_(font(15, "medium"))
        f.setTextColor_(TEXT)
        f.cell().setUsesSingleLineMode_(True)
        f.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
        f.setDelegate_(self)
        f.setAccessibilityLabel_("API key")
        box.addSubview_(f)
        self.box = box
        self.paste = pill("Paste", self.paste_clipboard, hint="Paste the key from the clipboard")
        self.paste.setFrame_(NSMakeRect(width - 90, 9, 78, 36))
        box.addSubview_(self.paste)
        self.note = label("", 12.5, color=DIM, width=width - 130)
        put(v, self.note, 4, 153, width - 150, 34)
        self.note.setHidden_(split)
        self.link = pill("", self.open_link, "link")
        v.addSubview_(self.link)
        self.width = width
        self.refresh()
        return self

    @objc.python_method
    def entry(self):
        return next(p for p in PROVIDERS if p[0] == self.cfg.provider)

    @property
    def typing(self) -> bool:
        """Is there a secret in the field right now?"""
        return bool(self.field.stringValue())

    @property
    def ready(self) -> bool:
        return not self.busy and not self.error and bool(getattr(self.cfg, self.entry()[3]))

    @objc.python_method
    def choose(self, provider: str):
        if provider == self.cfg.provider:
            return
        self.turn += 1                                   # an answer for the other provider no longer counts
        self.busy, self.error = False, ""
        self.cfg.provider = provider
        persist_settings({"provider": provider})
        self.field.setStringValue_("")
        self.refresh()

    @objc.python_method
    def refresh(self):
        key, name, _, attr, _, link, _ = self.entry()
        for k, c in self.cards.items():
            c.on = k == key
            c.setNeedsDisplay_(True)
        saved = bool(getattr(self.cfg, attr))
        self.field.setPlaceholderString_("Saved. Paste a new one to replace it" if saved else f"Paste your {name} key")
        text, color = (f"Checking with {name}…", DIM) if self.busy else (self.error, BAD) if self.error else \
            (f"✓  Connected to {name}", GOOD) if saved else (f"Saved on this Mac, sent only to {name}.", DIM)
        self.note.setStringValue_(text)
        self.note.setTextColor_(color)
        self.link.setTitle_(link + " ↗")
        w = math.ceil(NSAttributedString.alloc().initWithString_attributes_(
            (link + " ↗").upper(), {NSFontAttributeName: font(13, "bold")}).size().width) + 2
        self.link.setFrame_(NSMakeRect(self.width - w - 4, self.top + 59, w, 22))
        self.link.setNeedsDisplay_(True)
        self.changed()

    @objc.python_method
    def open_link(self):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(self.entry()[4]))

    @objc.python_method
    def paste_clipboard(self):
        s = NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
        self.field.setStringValue_((s or "").strip()[:400])
        self.field.window().makeFirstResponder_(self.field)
        self.look(pasted=True)

    def controlTextDidChange_(self, note):
        if self.timer is not None:
            self.timer.invalidate()
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.35, self, "typed:", None, False)

    def controlTextDidEndEditing_(self, note):
        self.box.active = False
        self.box.setNeedsDisplay_(True)

    def typed_(self, timer):
        self.timer = None
        self.look()

    @objc.python_method
    def look(self, pasted: bool = False):
        """Something is in the field: work out whose key it is and try it. Nobody is told off while still typing."""
        key = str(self.field.stringValue()).strip()
        self.turn += 1
        self.error = ""
        self.busy = False
        for p in PROVIDERS:
            if key.startswith(p[6]) and p[0] != self.cfg.provider:
                self.cfg.provider = p[0]                 # an OpenAI key pasted under Gemini: just switch
                persist_settings({"provider": p[0]})
        if len(key) < 20:
            if key and pasted:
                self.error = "That looks too short. Copy the whole key."
            self.refresh()
            return
        provider, name, _, attr, *_ = self.entry()
        turn, self.busy = self.turn, True
        self.refresh()

        def work():
            ok, msg = self.check(provider, key, self.cfg.base_url)
            AppHelper.callAfter(done, ok, msg)

        def done(ok, msg):
            if turn != self.turn:
                return
            self.busy = False
            if ok:
                persist_settings({"api_key": key}, table=provider)
                setattr(self.cfg, attr, key)
                self.field.setStringValue_("")
            else:
                self.error = friendly(msg, name)
            self.refresh()
        threading.Thread(target=work, daemon=True).start()


class Row(Panel):
    """A thick-bordered card with an icon; green with a tick once it is done."""

    symbol = ""
    on = False

    @safe
    def drawRect_(self, r):
        line = GOOD.colorWithAlphaComponent_(0.45) if self.on else LINE
        slab(self.bounds(), CARD, line if self.on else LINE, False, 16, line)
        tile = NSMakeRect(16, self.bounds().size.height / 2 - 23, 42, 42)
        (WIN_BG if self.on else PICK).setFill()
        rounded(tile, 12).fill()
        icon("checkmark" if self.on else self.symbol, tile, 20, GOOD if self.on else EMBER)


class PermissionList(NSObject):
    """What macOS has to allow, each with its reason and one button."""

    ROW, GAP = 74, 10
    HEIGHT = 3 * ROW + 2 * GAP
    TEXT = {
        "screen": ("eye.fill", "See your screen", "So I can find the right button."),
        "accessibility": ("cursorarrow.rays", "Click and type", "I only send, buy or delete if you ask for it."),
        "microphone": ("mic.fill", "Hear you", "Optional. You can type to me instead."),
    }

    @objc.python_method
    def build(self, width: float, changed, granted=permissions.granted):
        self.changed, self.granted, self.asked, self.state = changed, granted, set(), {}
        narrow = width < 450
        row_h = 86 if narrow else self.ROW
        self.height = 3 * row_h + 2 * self.GAP
        v = self.view = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, width, self.height))
        self.rows, self.cards = {}, {}
        for i, p in enumerate(permissions.ALL):
            symbol, title, why = self.TEXT[p.key]
            row = Row.alloc().initWithFrame_(NSMakeRect(0, 0, width, self.ROW))
            row.symbol = symbol
            put(v, row, 0, i * (row_h + self.GAP), width, row_h)
            put(row, label(title, 16, "bold"), 72, 12 if narrow else 14)
            put(row, label(why, 13, color=DIM, width=width - 184), 72, 34 if narrow else 37, width - 184)
            b = pill("Allow", lambda key=p.key: self.ask(key), hint=f"Allow: {title}")
            put(row, b, width - 104, row_h / 2 - 20, 88, 38)
            done = label("Allowed", 14, "bold", GOOD)
            put(row, done, width - 82, row_h / 2 - 11)
            self.rows[p.key], self.cards[p.key] = (b, done), row
        self.refresh()
        return self

    @objc.python_method
    def ask(self, key: str):
        self.asked.add(key)
        permissions.request(key)
        self.changed()

    @objc.python_method
    def refresh(self):
        now = {k: bool(self.granted(k)) for k in self.rows}
        for k, (b, done) in self.rows.items():
            b.setHidden_(now[k])
            done.setHidden_(not now[k])
            self.cards[k].on = now[k]
            self.cards[k].setNeedsDisplay_(True)
        if now != self.state:
            self.state = now
            self.changed()

    @property
    def ready(self) -> bool:
        return self.state.get("screen", False) and self.state.get("accessibility", False)

    @property
    def needs_restart(self) -> bool:
        """macOS only tells a new process that Screen Recording was switched on."""
        return "screen" in self.asked and not self.state.get("screen", False)


class Confetti(Panel):
    """One burst, then gone. Never in the way of a click."""

    born = None
    now = 0.0

    def hitTest_(self, point):
        return None

    @objc.python_method
    def burst(self) -> None:
        import random

        rnd = random.Random(7)
        w = self.bounds().size.width
        colors = [_color(c, c) for c in (0xFF6B4A, 0xFFC93C, 0x58C322, 0x35B6F2, 0xC77DFF, 0xFF8FA8)]
        self.bits = [(w * (0.08 if i % 2 else 0.92), rnd.uniform(60, 430) * (1 if i % 2 else -1), rnd.uniform(-720, -330),
                      rnd.uniform(-9, 9), rnd.uniform(6, 11), colors[i % 6], i % 3) for i in range(90)]
        self.born = self.now

    @objc.python_method
    def step(self, now: float) -> None:
        self.now = now
        if self.born is not None:
            if now - self.born > 3:
                self.born = None
            self.setNeedsDisplay_(True)

    @safe
    def drawRect_(self, r):
        if self.born is None:
            return
        t = self.now - self.born
        for x, vx, vy, spin, size, color, kind in self.bits:
            px = x + vx * (1 - math.exp(-1.6 * t)) / 1.6
            py = 400 + vy * (1 - math.exp(-1.6 * t)) / 1.6 + 190 * t * t
            NSGraphicsContext.saveGraphicsState()
            tr = NSAffineTransform.transform()
            tr.translateXBy_yBy_(px, py)
            tr.rotateByRadians_(spin * t)
            tr.concat()
            color.colorWithAlphaComponent_(max(0.0, min(1.0, 3 - t))).setFill()
            box = NSMakeRect(-size / 2, -size / 2 * abs(math.cos(spin * t)), size, size * abs(math.cos(spin * t)) + 1)
            (NSBezierPath.bezierPathWithOvalInRect_(box) if kind == 0 else rounded(box, 2)).fill()
            NSGraphicsContext.restoreGraphicsState()


SYMBOLS = {"control": "⌃", "option": "⌥", "command": "⌘", "shift": "⇧"}


def cap(word: str) -> str:
    """What is printed on a key: modifiers by their symbol, like in every Mac menu."""
    return SYMBOLS.get(word, word)


def cap_font(word: str, size: float):
    return font(size * 1.35 if word in SYMBOLS else size, "bold")


class Keys(Panel):
    """Key caps for a shortcut. Read aloud as words."""

    def initWithKeys_(self, keys):
        self = objc.super(Keys, self).initWithFrame_(NSMakeRect(0, 0, 10, 40))
        self.keys = list(keys)
        self.setFrameSize_((sum(self.w(k) + 7 for k in self.keys) - 7, 40))
        self.setAccessibilityElement_(True)
        self.setAccessibilityLabel_(" ".join(self.keys))
        return self

    @objc.python_method
    def w(self, k):
        s = NSAttributedString.alloc().initWithString_attributes_(cap(k), {NSFontAttributeName: cap_font(k, 14)})
        return max(40, math.ceil(s.size().width) + 24)

    @safe
    def drawRect_(self, r):
        x = 0
        for k in self.keys:
            w = self.w(k)
            NSGraphicsContext.saveGraphicsState()
            t = NSAffineTransform.transform()
            t.translateXBy_yBy_(x, 0)
            t.concat()
            draw_text(cap(k), slab(NSMakeRect(0, 0, w, 40), CARD, LINE, False, 11, LINE), cap_font(k, 14), TEXT,
                      center=True)
            NSGraphicsContext.restoreGraphicsState()
            x += w + 7
