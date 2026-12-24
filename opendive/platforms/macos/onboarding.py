"""First run: four short chapters with one job per screen, words on the left and a live scene on the right.

  Set up       hello, choose an AI, paste its key, how it should answer
  Allow        the three macOS permissions
  Talk         what a request looks like, check the shortcut, do one for real
  Go further   ask where things are, how to stop it, done

The structure follows VoiceOS's own first run (chapters along the top, "do the keys light up?", then a real try), because
doing it once teaches more than reading about it: https://www.nngroup.com/articles/mobile-app-onboarding/. Everything that
is not needed for the app to work can be skipped. One timer drives all motion while the window is open; none of it runs
when the user prefers less motion.
"""
from __future__ import annotations

import logging
import time

import objc
from AppKit import (NSApplication, NSBackingStoreBuffered, NSEvent, NSEventMaskFlagsChanged, NSEventMaskKeyDown,
                    NSEventMaskKeyUp, NSEventTypeFlagsChanged, NSEventTypeKeyDown, NSMakeRect, NSWindow,
                    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorMoveToActiveSpace,
                    NSWindowStyleMaskClosable, NSWindowStyleMaskFullSizeContentView, NSWindowStyleMaskTitled, NSWorkspace)
from Foundation import NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer

from ...config import has_key, persist_settings
from ...hotkeys import DoubleTap, parse_accel
from . import permissions
from .input import _FLAG, KEYCODES
from .stage import Stage
from .ui import (BAD, BG, CARD, DIM, EMBER, GOOD, LINK, OFF, PICK, Choice, Confetti, KeyPicker, Keys, Panel, PermissionList, cap,
                 draw_text, font, label, pill, put, rounded, safe, spring)

log = logging.getLogger("opendive.macos.onboarding")

W, H = 940, 620
X, LW = 60, 372                                # left column
CHAPTERS = ("Set up", "Allow", "Talk", "Go further")
STEPS = (("hello", 0), ("brain", 0), ("key", 0), ("reply", 0), ("allow", 1), ("demo", 2), ("keys", 2), ("try", 2),
         ("where", 3), ("stop", 3), ("done", 3))
NAMES = [s for s, _ in STEPS]
REPLIES = (("bubbles", "On screen", "Quiet, short captions", "text.bubble.fill"),
           ("voice", "Out loud", "It talks back to you", "speaker.wave.2.fill"),
           ("both", "Both", "Captions and voice", "person.wave.2.fill"))
_WORDS = {"Ctrl": "control", "Control": "control", "Alt": "option", "Option": "option", "Super": "command", "Cmd": "command",
          "Shift": "shift"}
_BITS = {"control": _FLAG["Control"], "option": _FLAG["Alt"], "command": _FLAG["Super"], "shift": _FLAG["Shift"]}


def key_words(accel: str) -> list[str]:
    mods, key = parse_accel(accel)
    return [_WORDS.get(m, m.lower()) for m in mods] + [key.upper() if len(key) == 1 else key.lower()]


class Chapters(Panel):
    """The four chapters; the current one fills up as you go."""

    at = 0
    a = b = 0.0
    born = -9.0
    now = 0.0

    @objc.python_method
    def to(self, chapter: int, part: float) -> None:
        if (chapter, part) != (self.at, self.b):
            self.a = self.part if chapter == self.at else 0.0
            self.at, self.b, self.born = chapter, part, self.now
            self.setAccessibilityElement_(True)
            self.setAccessibilityLabel_(f"{CHAPTERS[chapter]}, part {chapter + 1} of {len(CHAPTERS)}")
            self.setNeedsDisplay_(True)

    @property
    def part(self) -> float:
        return self.a + (self.b - self.a) * spring(self.now - self.born, 0.7)

    @objc.python_method
    def step(self, now: float) -> None:
        self.now = now
        if now - self.born < 0.8:
            self.setNeedsDisplay_(True)

    @safe
    def drawRect_(self, r):
        n = len(CHAPTERS)
        w = (self.bounds().size.width - 14 * (n - 1)) / n
        for i, name in enumerate(CHAPTERS):
            x = i * (w + 14)
            draw_text(name, NSMakeRect(x, 0, w, 16), font(12.5, "bold"), LINK if i == self.at else DIM)
            OFF.setFill()
            rounded(NSMakeRect(x, 22, w, 7), 3.5).fill()
            part = 1.0 if i < self.at else self.part if i == self.at else 0.0
            if part > 0.01:
                EMBER.setFill()
                rounded(NSMakeRect(x, 22, max(7, w * min(1.0, part)), 7), 3.5).fill()


class Todo(Panel):
    """A numbered instruction that gets a tick."""

    number = 1
    text = ""
    on = False

    def initWithNumber_text_(self, number, text):
        self = objc.super(Todo, self).initWithFrame_(NSMakeRect(0, 0, LW, 34))
        self.number, self.text = number, text
        self.setAccessibilityElement_(True)
        self.setAccessibilityLabel_(f"{number}. {text}")
        return self

    @safe
    def drawRect_(self, r):
        (GOOD if self.on else PICK).setFill()
        rounded(NSMakeRect(0, 2, 28, 28), 14).fill()
        draw_text("✓" if self.on else str(self.number), NSMakeRect(0, 2, 28, 28), font(14, "bold"),
                  CARD if self.on else LINK, center=True)
        draw_text(self.text, NSMakeRect(42, 2, LW - 42, 28), font(15.5, "medium"), DIM)


class Onboarding(NSObject):
    @objc.python_method
    def build(self, app, check=None, granted=permissions.granted):
        self.app, self.cfg = app, app.cfg
        style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskFullSizeContentView
        w = self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), style, NSBackingStoreBuffered, False)
        w.setTitle_("Welcome to OpenDive")
        w.setTitleVisibility_(1)
        w.setTitlebarAppearsTransparent_(True)
        w.setMovableByWindowBackground_(True)
        w.setReleasedWhenClosed_(False)
        w.setBackgroundColor_(BG)
        w.setCollectionBehavior_(NSWindowCollectionBehaviorMoveToActiveSpace | NSWindowCollectionBehaviorFullScreenAuxiliary)
        w.setDelegate_(self)
        root = self.root = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        root.fill = BG
        w.setContentView_(root)
        self.step, self.pages, self.timer, self.monitor = -1, {}, None, None
        self.now, self.ticks, self.polled, self.moved = 0.0, 0, 0.0, -9.0
        self.keys_ok = self.stop_ok = self.try_ok = False
        self.try_from, self.try_error = 0, ""
        self.tap = DoubleTap(0.8)
        self.bar = Chapters.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self.stage = Stage.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self.confetti = Confetti.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self.next = pill("Continue", self.forward, "main")
        self.next.setKeyEquivalent_("\r")
        self.skip = pill("Skip", self.skip_step, "link")
        self.back = pill("←", self.backward, "link", hint="Back")
        self.note = label("", 14.5, "semibold", width=LW)
        kw = {"check": check} if check else {}
        self.keys = KeyPicker.alloc().init().build(self.cfg, LW, self.update, split=True, **kw)
        self.perms = PermissionList.alloc().init().build(LW, self.update, granted)
        for name in NAMES:
            self.pages[name] = getattr(self, "_page_" + name)()
        put(root, self.bar, 124, 20, W - 124 - 60, 32)
        put(root, self.back, 90, 26, 26, 26)
        put(root, self.stage, 480, 84, 400, 476)
        put(root, self.note, X, H - 172, LW, 40)
        put(root, self.next, X, H - 114, 190, 52)
        put(root, self.skip, X + 212, H - 101, 130, 26)
        put(root, self.confetti, 0, 0, W, H)
        self.go(NAMES.index("brain" if self.cfg.settings_first_run_done else "hello") if not has_key(self.cfg)
                else NAMES.index("allow") if not self.perms.ready else NAMES.index("demo"))
        return self

    # ------------------------------------------------------------------ pages: [(view, x, y, w, h)], springing in in order
    @objc.python_method
    def _page(self, title: str, sub: str, items=(), top: float = 104):
        p = Panel.alloc().initWithFrame_(NSMakeRect(0, 0, X + LW + 20, H - 172))
        head = label(title, 33, "bold", width=LW)
        y = put(p, head, X, top, LW)
        text = label(sub, 16, "medium", DIM, width=LW)
        p.items = [(head, top), (text, y + 10)]
        y = put(p, text, X, y + 10, LW) + 24
        for view, dy, w, h in items:
            put(p, view, X, y + dy, w, h)
            p.items.append((view, y + dy))
        return p

    @objc.python_method
    def _page_hello(self):
        return self._page("Your computer,\nby voice", "Say what you want done. OpenDive looks at your screen, then clicks and "
                          "types it for you.", top=168)

    @objc.python_method
    def _page_brain(self):
        return self._page("Pick a brain", "This is the AI that does the thinking. You can switch any time.",
                          [(self.keys.cards_view, 0, LW, 184)])

    @objc.python_method
    def _page_key(self):
        self.key_steps = [Todo.alloc().initWithNumber_text_(i + 1, t) for i, t in enumerate(
            ("Open the key page and sign in", "Create a key and copy it", "Paste it here"))]
        return self._page("Plug it in", "A key connects OpenDive to your own account.",
                          [(v, i * 40, LW, 34) for i, v in enumerate(self.key_steps)] + [(self.keys.key_view, 132, LW, 92)])

    @objc.python_method
    def _page_reply(self):
        self.replies = {}
        items = []
        for i, (key, title, sub, symbol) in enumerate(REPLIES):
            c = Choice.alloc().initWithFrame_(NSMakeRect(0, 0, LW, 70))
            c.setTitle_(title)
            c.sub, c.symbol, c.call = sub, symbol, (lambda key=key: self.choose_reply(key))
            c.setBordered_(False)
            c.setTarget_(c)
            c.setAction_("fire:")
            c.setAccessibilityLabel_(f"{title}, {sub}")
            self.replies[key] = c
            items.append((c, i * 80, LW, 70))
        return self._page("How should it answer?", "Pick what feels right for you.", items)

    @objc.python_method
    def _page_allow(self):
        return self._page("Eyes, hands, ears", "macOS asks you about each one.", [(self.perms.view, -6, LW, self.perms.height)],
                          top=84)

    @objc.python_method
    def _page_demo(self):
        return self._page("You say it,\nit does it", "No commands to learn. Talk like you would to a friend sitting next to you.",
                          top=168)

    @objc.python_method
    def _page_keys(self):
        k = Keys.alloc().initWithKeys_(key_words(self.cfg.hotkey))
        return self._page("Your shortcut", "Press all of these together. Do they light up?",
                          [(k, 4, k.frame().size.width, 40)], top=150)

    @objc.python_method
    def _page_try(self):
        keys = " ".join(cap(k) for k in key_words(self.cfg.hotkey))
        self.try_steps = [Todo.alloc().initWithNumber_text_(i + 1, t) for i, t in enumerate(
            (f"Press {keys}", "Say “Open the calculator”", "Watch it happen"))]
        self.type_link = pill("Type it instead", self.type_instead, "link")
        return self._page("Now for real", "Your first request. Nothing can go wrong with this one.",
                          [(v, i * 42, LW, 34) for i, v in enumerate(self.try_steps)] + [(self.type_link, 138, 160, 24)], top=130)

    @objc.python_method
    def _page_where(self):
        return self._page("Lost? Just ask", "Ask where something is or how it works, and it points at it instead of clicking.",
                          top=168)

    @objc.python_method
    def _page_stop(self):
        k = Keys.alloc().initWithKeys_(["esc", "esc"])
        return self._page("You're the boss", "Press escape twice and it stops at once, whatever it is doing. Try it.",
                          [(k, 4, k.frame().size.width, 40)], top=150)

    @objc.python_method
    def _page_done(self):
        items = [(label(t, 15.5, "semibold", width=LW), i * 32, LW, 24) for i, t in enumerate(
            ("“Open Notes and write down milk and eggs”", "“Search YouTube for lofi”", "“What does this error mean?”"))]
        return self._page("You're ready", f"OpenDive lives in your menu bar. Press {' '.join(cap(k) for k in key_words(self.cfg.hotkey))} and "
                          "try one of these:", items, top=130)

    # ------------------------------------------------------------------ moving between them
    @property
    def name(self) -> str:
        return NAMES[self.step]

    @objc.python_method
    def go(self, step: int):
        old = self.pages[self.name] if self.step >= 0 else None
        self.step = step
        page = self.pages[self.name]
        if old is not None and old is not page:
            old.removeFromSuperview()
        self.root.addSubview_positioned_relativeTo_(page, -1, None)
        self.moved = self.now
        self._place(page)
        self.stage.lit = ()
        if self.name == "keys":
            self.stage.keys = tuple(key_words(self.cfg.hotkey))
        elif self.name == "stop":
            self.stage.keys = ("esc", "esc")
        self.win.makeFirstResponder_(self.keys.field if self.name == "key" else None)
        if self.name == "try":
            self._begin_try()
        if self.name == "done":
            self.confetti.burst()
        self.update()

    @objc.python_method
    def forward(self):
        if self.name == "allow" and self.perms.needs_restart and not self.perms.ready:
            self.app.restart()
        elif self.name == "done":
            persist_settings({"settings_first_run_done": True})
            self.cfg.settings_first_run_done = True
            self.win.close()
            self.app.finish_setup()
        elif self.next.isEnabled():
            self.go(self.step + 1)

    @objc.python_method
    def skip_step(self):
        self.go(self.step + 1)

    @objc.python_method
    def backward(self):
        self.go(self.step - 1)

    @objc.python_method
    def choose_reply(self, key: str):
        self.cfg.reply_mode = key
        persist_settings({"reply_mode": key})
        self.update()

    # ------------------------------------------------------------------ the real try
    @objc.python_method
    def _begin_try(self):
        self.try_error = ""
        try:
            self.app.start_backend()
        except Exception as e:
            log.exception("could not start")
            self.try_error = f"OpenDive could not start: {str(e)[:80]}"
        self.try_from = len(self._history())

    @objc.python_method
    def _history(self) -> list:
        r = getattr(self.app.backend, "runner", None)
        return list(r.history) if r is not None else []

    @objc.python_method
    def type_instead(self):
        if self.app.backend is not None:
            self.app.open_text()

    @objc.python_method
    def _watch_try(self):
        """Follow the running app: listening, heard, done, or the reason it did not work."""
        b = self.app.backend
        if b is None or self.try_ok:
            return
        o = getattr(self.app, "overlay", None)
        status = getattr(o, "status", "Ready")
        done = [i for i in self._history()[self.try_from:] if i.status == "done"]
        self.try_steps[0].on = self.try_steps[0].on or bool(b.live) or bool(done)
        self.try_steps[1].on = self.try_steps[1].on or status in ("Thinking", "Working…") or bool(done)
        toast = str(getattr(o, "toast_text", "") or "")
        if "could not connect" in toast.lower() or "can't hear" in toast.lower():
            self.try_error = "The AI is out of free requests right now. Skip this and try it later." if "quota" in toast.lower() \
                else "Allow the microphone first, or type it instead." if "hear" in toast.lower() else \
                "Couldn't connect. Check your internet, or skip this for now."
        elif b.live or done:
            self.try_error = ""
        self.stage.level = float(getattr(o, "level", 0.0) or 0.0) * 4 if b.live else 0.0
        if done:
            self.try_ok = self.try_steps[2].on = True
            self.stage.pill = "Done"
        else:
            self.stage.pill = status
        for v in self.try_steps:
            v.setNeedsDisplay_(True)
        self.update()

    # ------------------------------------------------------------------ key checks
    @objc.python_method
    def on_key(self, kind: str, code: int, flags: int) -> bool:
        """kind: down | up | flags. Returns True when the press was meant for this screen."""
        if self.name == "keys":
            words = key_words(self.cfg.hotkey)
            key = parse_accel(self.cfg.hotkey)[1]
            want = KEYCODES.get(key, KEYCODES.get(key.lower()))
            held = {i for i, w in enumerate(words[:-1]) if flags & _BITS.get(w, 0)}
            if kind == "down" and code == want:
                held.add(len(words) - 1)
            if not self.keys_ok:
                self.stage.lit = tuple(sorted(held))
                if len(held) == len(words):
                    self.keys_ok = True
                    self.stage.lit = tuple(range(len(words)))
            self.update()
            return kind == "down" and code == want
        if self.name == "stop" and kind == "down" and code == KEYCODES["Escape"]:
            if self.stop_ok:
                return True
            self.stop_ok = self.tap.press(time.monotonic())
            self.stage.lit = (0, 1) if self.stop_ok else (0,)
            self.update()
            return True
        return False

    @objc.python_method
    def _event(self, e):
        kind = {NSEventTypeFlagsChanged: "flags", NSEventTypeKeyDown: "down"}.get(e.type(), "up")
        return None if self.on_key(kind, e.keyCode(), e.modifierFlags()) else e

    # ------------------------------------------------------------------ what everything shows
    @objc.python_method
    def _state(self) -> tuple:
        """(scene, mood, words, note, note is good, may continue, button, can skip)"""
        k, p, name = self.keys, self.perms, self.keys.entry()[1]
        n = self.name
        if n == "hello":
            return "hello", "idle", "", "", True, True, "Dive in", False
        if n == "brain":
            words = "Gemini is free to start. Good pick if you're not sure." if name == "Gemini" else \
                "OpenAI bills your account for what you use."
            return "buddy", "idle", words, "", True, True, "Continue", False
        if n == "key":
            if k.busy:
                return "buddy", "think", f"Checking with {name}…", "", True, False, "Continue", False
            if k.error:
                return "buddy", "sad", "Hmm. That one doesn't fit.", k.error, False, False, "Continue", False
            if k.ready:
                return "buddy", "happy", "We're connected!", f"{name} is connected.", True, True, "Continue", False
            if k.typing:
                return "buddy", "shy", "Not looking.", "", True, False, "Continue", False
            return "buddy", "idle", f"It's saved on this Mac and sent only to {name}.", "", True, False, "Continue", False
        if n == "reply":
            words = {"bubbles": "I'll keep it quiet.", "voice": "I'll talk to you.", "both": "You'll see it and hear it."}
            return "buddy", "idle", words.get(self.cfg.reply_mode, ""), "", True, True, "Continue", False
        if n == "allow":
            if p.ready:
                return "allow", "happy", "", "That's all it needs." if p.state.get("microphone") else \
                    "Good to go. The mic is up to you.", True, True, "Continue", False
            if p.needs_restart:
                return "allow", "idle", "", "Switched it on? Reopen OpenDive and you'll carry on right here.", True, True, \
                    "Reopen", False
            return "allow", "idle", "", "", True, False, "Continue", False
        if n == "demo":
            return "demo", "idle", "", "", True, True, "Continue", False
        if n == "keys":
            ok = self.keys_ok
            return "keys", "happy" if ok else "idle", "", "That's the one." if ok else "", True, ok, "Continue", not ok
        if n == "try":
            mood = "happy" if self.try_ok else "sad" if self.try_error else "listen" if self.stage.pill == "Listening" else \
                "think" if self.stage.pill in ("Thinking", "Working…", "Connecting…") else "idle"
            return "try", mood, "You just used your computer by voice." if self.try_ok else "", self.try_error, False, \
                self.try_ok, "Continue", not self.try_ok
        if n == "where":
            return "where", "idle", "", "", True, True, "Continue", False
        if n == "stop":
            ok = self.stop_ok
            return "keys", "happy" if ok else "idle", "", "Stopped. Easy." if ok else "", True, ok, "Continue", not ok
        return "hello", "happy", "", "", True, True, "Start using it", False

    @objc.python_method
    def update(self):
        if not self.pages or self.step < 0:
            return
        scene, mood, words, note, good, may, button, can_skip = self._state()
        self.stage.show(scene)
        self.stage.feel(mood)
        self.stage.say(words)
        self.stage.on = sum(1 for q in permissions.ALL if self.perms.state.get(q.key))
        self.note.setStringValue_(("✓  " if good and note and may and button != "Reopen" else "") + note)
        self.note.setTextColor_(DIM if button == "Reopen" else GOOD if good else BAD)
        self.next.setTitle_(button)
        self.next.setAccessibilityLabel_({"Reopen": "Reopen OpenDive"}.get(button, button))
        self.next.setEnabled_(may)
        self.next.setNeedsDisplay_(True)
        self.skip.setHidden_(not can_skip)
        self.back.setHidden_(self.step == 0)
        chapter = STEPS[self.step][1]
        mine = [i for i, (_, c) in enumerate(STEPS) if c == chapter]
        self.bar.to(chapter, (mine.index(self.step) + (1.0 if may else 0.55)) / len(mine))
        for key, c in self.replies.items():
            c.on = key == self.cfg.reply_mode
            c.setNeedsDisplay_(True)
        for v, on in zip(self.key_steps, (self.keys.typing or self.keys.ready,) * 2 + (self.keys.ready,)):
            v.on = on
            v.setNeedsDisplay_(True)

    # ------------------------------------------------------------------ animation
    @objc.python_method
    def _place(self, page):
        for i, (v, y) in enumerate(page.items):
            t = self.now - self.moved - i * 0.055 if self.timer is not None else 9
            k = spring(t, 0.65)
            v.setFrameOrigin_((v.frame().origin.x, y + 34 * (1 - k)))
            v.setAlphaValue_(max(0.0, min(1.0, t / 0.18)))

    @objc.python_method
    def animate(self, now: float):
        self.now = now
        if now - self.moved < 1.6:
            self._place(self.pages[self.name])
        for v in (self.bar, self.stage, self.confetti):
            v.step(now)

    def tick_(self, timer):
        now = time.monotonic()
        self.ticks += 1
        if not NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion():
            self.animate(now)
        if self.name == "key" and (self.stage.mood == "shy") != (self.keys.typing and not self.keys.busy and not self.keys.error):
            self.update()
        if self.name == "try" and self.ticks % 10 == 0:
            self._watch_try()
        if now - self.polled > 1:
            self.polled = now
            self.perms.refresh()

    # ------------------------------------------------------------------ window
    @objc.python_method
    def show(self):
        if not self.win.isVisible():
            self.win.center()
        if self.timer is None:
            self.timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(1 / 60, self, "tick:", None, True)
            NSRunLoop.currentRunLoop().addTimer_forMode_(self.timer, NSRunLoopCommonModes)
            self.monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                NSEventMaskKeyDown | NSEventMaskKeyUp | NSEventMaskFlagsChanged, self._event)
            if not NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion():
                self.moved = self.now = time.monotonic() + 0.15              # once the window is really there
                for v in (self.bar, self.stage, self.confetti):
                    v.now = self.now
                self.stage.born = self.stage.since = self.stage.said = self.bar.born = self.now
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.win.makeKeyAndOrderFront_(None)
        self.win.orderFrontRegardless()

    def windowWillClose_(self, note):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        if self.monitor is not None:
            NSEvent.removeMonitor_(self.monitor)
            self.monitor = None
