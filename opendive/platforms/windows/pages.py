"""The Apps, Routines and Privacy pages of OpenDive's window."""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QTime
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QTimeEdit, QVBoxLayout, QWidget

from .connections import CATALOG, Service

WHEN = [("", "Only when I ask"), ("daily", "Every day at"), ("weekdays", "Monday to Friday at")]


def _box(*items) -> QWidget:
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(18, 14, 18, 14)
    v.setSpacing(10)
    for it in items:
        v.addLayout(it) if isinstance(it, QHBoxLayout) else v.addWidget(it)
    return w


def _line(*items, stretch: bool = True) -> QHBoxLayout:
    h = QHBoxLayout()
    h.setSpacing(10)
    for it in items:
        h.addWidget(it, 1 if isinstance(it, QLineEdit) else 0)
    if stretch:
        h.addStretch(1)
    return h


def _edit(placeholder: str, secret: bool = False) -> QLineEdit:
    e = QLineEdit()
    e.setPlaceholderText(placeholder)
    e.setAccessibleName(placeholder)
    if secret:
        e.setEchoMode(QLineEdit.EchoMode.Password)
    return e


def _clear(layout) -> None:
    while layout.count():
        w = layout.takeAt(0).widget()
        if w is not None:
            w.hide()
            w.deleteLater()


class AppRow(QWidget):
    def __init__(self, page: "Apps", s: Service):
        super().__init__()
        from .settings_ui import Switch, button, label

        self.page, self.s = page, s
        self.on = False
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 13, 18, 13)
        v.setSpacing(8)
        h = QHBoxLayout()
        h.setSpacing(12)
        t = QVBoxLayout()
        t.setSpacing(2)
        t.addWidget(label(s.name, "rowtitle"))
        self.info = label(s.about, "desc")
        t.addWidget(self.info)
        h.addLayout(t, 1)
        self.btn = button("Connect", self.click)
        self.btn.setAccessibleName(f"Connect {s.name}")
        h.addWidget(self.btn)
        v.addLayout(h)
        self.key = _edit(s.key_help, secret=True)
        self.key.hide()
        self.key.returnPressed.connect(self.click)
        v.addWidget(self.key)
        self.ask_row = QWidget()
        a = QHBoxLayout(self.ask_row)
        a.setContentsMargins(0, 0, 0, 0)
        self.ask = Switch(True, lambda on: page.do("app_ask", {"id": s.id, "ask": on}))
        self.ask.setAccessibleName(f"{s.name}: ask me before it changes something")
        a.addWidget(label("Ask me before it changes something", "desc"), 1)
        a.addWidget(self.ask)
        self.ask_row.hide()
        v.addWidget(self.ask_row)

    def click(self) -> None:
        if self.on:
            self.page.do("app_remove", self.s.id)
        elif self.s.key_help and not self.key.text().strip():
            self.key.show()
            self.key.setFocus()
        else:
            self.page.do("app_connect", {"service": self.s.id, "key": self.key.text().strip()})
            self.key.clear()

    def set_state(self, a: dict | None) -> None:
        from .settings_ui import set_state

        status = (a or {}).get("status", "")
        self.on = bool(a and a["tools"])
        if status == "connecting":
            self.info.setText("Finish signing in in your browser. This page updates by itself.")
        elif status:
            self.info.setText(status)
        elif self.on:
            self.info.setText(f"Connected. OpenDive can use {a['tools']} of its tools.")
            self.key.hide()
        else:
            self.info.setText(self.s.about)
        set_state(self.info, "bad" if status and status != "connecting" else "desc")
        self.btn.setText("Disconnect" if self.on else "Try again" if status else "Connect")
        self.ask_row.setVisible(self.on)
        if self.on and self.ask.isChecked() != a["ask"]:
            self.ask.blockSignals(True)
            self.ask.setChecked(a["ask"])
            self.ask.blockSignals(False)
            self.ask.update()


class Apps(QWidget):
    def __init__(self, do):
        super().__init__()
        from .settings_ui import button, card, label

        self.do = do
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        v.addWidget(label("Connect an app and OpenDive works in it directly, without clicking through its window. "
                          "Try: “Add milk to my Todoist”.", "text"))
        self.rows = {s.id: AppRow(self, s) for s in CATALOG}
        v.addWidget(card(*self.rows.values()))
        self.more = QVBoxLayout()
        self.more.setSpacing(14)
        v.addLayout(self.more)
        self.name, self.url = _edit("Name"), _edit("Address (https://…/mcp)")
        self.key = _edit("Access key (leave empty to sign in)", secret=True)
        self.add = button("Connect", self._add)
        self.name.setMaximumWidth(180)
        v.addWidget(card(_box(label("Another app", "rowtitle"),
                              label("Any service with an MCP address, for example Home Assistant. Only add ones you trust.", "desc"),
                              _line(self.name, self.url, stretch=False), _line(self.key, self.add, stretch=False))))
        v.addWidget(label("Sign-ins stay on this PC, encrypted. What OpenDive reads from an app goes to the AI model you use.",
                          "desc"))

    def _add(self) -> None:
        name, url = self.name.text().strip(), self.url.text().strip()
        if name and url:
            self.do("app_connect", {"name": name, "url": url, "key": self.key.text().strip()})
            for e in (self.name, self.url, self.key):
                e.clear()

    def set_state(self, apps: list[dict]) -> None:
        by_id = {a["id"]: a for a in apps}
        for i, r in self.rows.items():
            r.set_state(by_id.get(i))
        _clear(self.more)
        others = [a for a in apps if a["id"] not in self.rows]
        if others:
            from .settings_ui import card

            made = []
            for a in others:
                r = AppRow(self, Service(a["id"], a["name"] or a["id"], "", ""))
                r.set_state(a)
                r.btn.setVisible(True)
                if not r.on:                       # its address is typed below; here it can only be taken away
                    r.on = True
                    r.btn.setText("Remove")
                made.append(r)
            self.more.addWidget(card(*made))


class Routines(QWidget):
    def __init__(self, do):
        super().__init__()
        from .settings_ui import Combo, button, card, label

        self.do = do
        self.editing = ""
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        v.addWidget(label("Several steps under one name. Say “when I say start work, open Outlook and Slack”, "
                          "or write one here. Then just say its name.", "text"))
        self.saved = QVBoxLayout()
        self.saved.setSpacing(14)
        v.addLayout(self.saved)
        self.name, self.steps = _edit("Name, for example: start work"), _edit("What to do, for example: open Outlook, then open Slack")
        self.when = Combo()
        for val, text in WHEN:
            self.when.addItem(text, val)
        self.when.setAccessibleName("When")
        self.time = QTimeEdit(QTime(9, 0))
        self.time.setDisplayFormat("HH:mm")
        self.time.setAccessibleName("Time")
        self.time.hide()
        self.when.currentIndexChanged.connect(lambda i: self.time.setVisible(bool(self.when.itemData(i))))
        self.save = button("Save", self._save)
        self.head = label("New routine", "rowtitle")
        v.addWidget(card(_box(self.head, self.name, self.steps, _line(self.when, self.time, self.save))))
        self.reminders = QVBoxLayout()
        self.reminders.setSpacing(14)
        v.addWidget(label("Reminders", "title"))
        v.addLayout(self.reminders)
        v.addWidget(label("Routines with a time and reminders work while OpenDive is running. Before a routine starts by "
                          "itself you get 10 seconds to stop it with Esc Esc.", "desc"))
        self.set_routines([])
        self.set_reminders([])

    def _save(self) -> None:
        if not self.name.text().strip() or not self.steps.text().strip():
            return
        self.do("routine_save", {"id": self.editing, "name": self.name.text(), "steps": self.steps.text(),
                                 "days": self.when.currentData(), "at": self.time.time().toString("HH:mm")})
        self._edit({})

    def _edit(self, r: dict) -> None:
        self.editing = r.get("id", "")
        self.head.setText(f"Change “{r['name']}”" if r else "New routine")
        self.name.setText(r.get("name", ""))
        self.steps.setText(r.get("steps", ""))
        self.when.setCurrentIndex([x[0] for x in WHEN].index(r.get("days", "")))
        if r.get("at"):
            self.time.setTime(QTime.fromString(r["at"], "HH:mm"))
        if r:
            self.name.setFocus()

    def set_routines(self, items: list[dict]) -> None:
        from .settings_ui import button, card, row

        _clear(self.saved)
        rows = []
        for r in items:
            when = f"{dict(WHEN)[r['days']]} {r['at']}: " if r["at"] else ""
            rows.append(row(r["name"], when + r["steps"], button("Run", lambda i=r["id"]: self.do("routine_run", i)),
                            button("Change", lambda r=r: self._edit(r)),
                            button("Delete", lambda i=r["id"]: self.do("plan_delete", i))))
        if rows:
            self.saved.addWidget(card(*rows))

    def set_reminders(self, items: list[dict]) -> None:
        from .settings_ui import button, card, label, row

        _clear(self.reminders)
        rows = []
        for r in items:
            at = dt.datetime.fromisoformat(r["at"])
            day = "Today" if at.date() == dt.date.today() else f"{at:%a} {at.day} {at:%b}"
            rows.append(row(r["text"], f"{day}, {at:%H:%M}" + (" · OpenDive does this then" if r["run"] else ""),
                            button("Delete", lambda i=r["id"]: self.do("plan_delete", i))))
        self.reminders.addWidget(card(*rows) if rows else
                                 label("None. Say “remind me in 20 minutes to check the oven”.", "info"))


class WatchMe(QWidget):
    """Tasks the user has shown once (teach mode)."""

    def __init__(self, do):
        super().__init__()
        from .settings_ui import button, card, label

        self.do = do
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        v.addWidget(label("Do a task once and OpenDive learns it. It finds the buttons again by their name or picture, also when "
                          "they moved. Later say “do” and the name.", "text"))
        self.skills = QVBoxLayout()
        self.skills.setSpacing(14)
        v.addLayout(self.skills)
        self.skill = _edit("Name, for example: weekly report")
        self.skill.returnPressed.connect(self._teach)
        self.teach = button("Show it", self._teach)
        self.skill_info = label("", "desc")
        v.addWidget(card(_box(label("Show me something new", "rowtitle"), _line(self.skill, self.teach, stretch=False),
                              self.skill_info)))
        self.recording = False
        self.set_recording(False)
        self.set_skills([])

    def _teach(self) -> None:
        name = self.skill.text().strip()
        if self.recording:
            self.do("skill_done", "")
        elif name:
            self.skill.clear()
            self.window().showMinimized()
            self.do("skill_teach", name)
        else:
            self.skill.setFocus()

    def set_recording(self, on: bool) -> None:
        self.recording = on
        self.teach.setText("Done" if on else "Show it")
        self.skill.setEnabled(not on)
        self.skill_info.setText(
            "OpenDive is watching. Click Done when you are finished." if on else
            "Your clicks, typing and small pictures of the screen are saved on this PC only. If a button cannot be found "
            "later, your AI provider gets a picture of the screen to look for it. Password fields and private apps are "
            "left out, but don't type anything secret elsewhere.")

    def set_skills(self, items: list[dict]) -> None:
        from .settings_ui import button, card, row

        _clear(self.skills)
        rows = [row(s["name"], f"{s['steps']} step{'s' * (s['steps'] != 1)}",
                    button("Run", lambda n=s["name"]: (self.window().showMinimized(), self.do("skill_run", n))),
                    button("Delete", lambda n=s["name"]: self.do("skill_delete", n))) for s in items]
        if rows:
            self.skills.addWidget(card(*rows))


IDEAS = [
    ("Instant", "Your PC does these by itself. Typed, they cost nothing.", [
        "Set a timer for 10 minutes", "Remind me to call mom at 5", "Put Chrome on the left and Spotify on the right", "Close Spotify",
        "Take a screenshot", "Turn on dark mode", "Set the brightness to 40%", "Volume 30%", "Pause the music", "Open my downloads",
        "Open Bluetooth settings", "What time is it?"]),
    ("Let OpenDive do it", "It looks at the screen and uses the mouse and keyboard, or does it behind the scenes.", [
        "Play something relaxing on Spotify", "Reply to this email and say Thursday works", "What does this error mean?",
        "Find my resume and open it", "Summarize the page I have open", "What will the weather be tomorrow?"]),
    ("Teach it once", "It keeps these for later.", [
        "When I say start work, open Outlook and Slack", "Remember that my sister is called Ana"]),
]


class Ideas(QWidget):
    """What can be said. A click puts the words into the box on the Home page, where they can still be changed."""

    def __init__(self, use):
        super().__init__()
        from .settings_ui import button, card, label, row

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        v.addWidget(label("Say these in your own words, or press Try and send them from the Home page.", "text"))
        self.buttons: dict[str, QWidget] = {}
        for title, about, examples in IDEAS:
            rows = []
            for text in examples:
                b = self.buttons[text] = button("Try", lambda t=text: use(t))
                rows.append(row(text, "", b))
            v.addWidget(label(title, "title"))
            v.addWidget(label(about, "desc"))
            v.addWidget(card(*rows))


MODES = [("saver", "Lowest cost", "Press, say one request, done. About half a cent per minute of speech. The cheap model tries "
          "first and hands over when it gets stuck."),
         ("balanced", "Balanced", "Live conversation, $0.05 per minute while you talk, and it stops by itself after two quiet "
          "minutes. The cheap model answers questions and works in connected apps; the precise one clicks."),
         ("best", "Best quality", "Live conversation that also watches your screen, $0.07 per minute. The model you chose "
          "under AI does everything.")]


class Cost(QWidget):
    LIMITS = [(0.0, "No limit"), (0.5, "$0.50"), (1.0, "$1"), (2.0, "$2"), (5.0, "$5"), (10.0, "$10"), (25.0, "$25")]

    def __init__(self, settings):
        super().__init__()
        from .settings_ui import button, card, label, row

        self.store = settings.store
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        self.spent = label("", "text")
        self.spent.hide()
        v.addWidget(self.spent)
        self.buttons = {m: button("Use", lambda m=m: self.choose(m)) for m, _n, _d in MODES}
        v.addWidget(card(*(row(n, d, self.buttons[m]) for m, n, d in MODES)))
        v.addWidget(card(row("Stop for today at", "OpenDive stops when its own estimate reaches this.",
                             settings._combo("daily_spend_cap_usd", self.LIMITS))))
        v.addWidget(label("What OpenDive does costs extra: roughly 2 to 8 cents for a task with clicking, usually less than one for a "
                          "question. Instant commands like “open Spotify” cost nothing but the voice. All of this is "
                          "OpenDive's own estimate; the bill of your AI provider counts. With Claude and the others, these modes only change "
                          "how you talk: the model you chose does all the work.",
                          "desc"))
        self._show()

    def choose(self, mode: str) -> None:
        self.store.set("cost_mode", mode)
        self._show()

    def _show(self) -> None:
        from .settings_ui import set_state

        now = self.store.get("cost_mode") or "balanced"
        for m, b in self.buttons.items():
            set_state(b, "on" if m == now else "", "✓ In use" if m == now else "Use")

    def set_spent(self, today: float, month: float) -> None:
        self.spent.setText(f"Today ${today:.2f} · this month ${month:.2f}")
        self.spent.show()


class Privacy(QWidget):
    """Works without the running app too: it is an ordinary setting."""

    def __init__(self, settings, do=None):
        super().__init__()
        from .settings_ui import button, card, label, row

        self.store = settings.store
        self.do = do
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        v.addWidget(label("OpenDive never sees the windows of these apps. They are blacked out before a picture leaves your PC.",
                          "text"))
        self.list = QVBoxLayout()
        v.addLayout(self.list)
        self.name = _edit("App name, or words from the window title, for example: My Bank")
        self.name.returnPressed.connect(self._add)
        v.addWidget(card(_box(label("Hide another app", "rowtitle"), _line(self.name, button("Add", self._add), stretch=False))))
        v.addWidget(label("Small previews that Windows shows, like the ones over the taskbar, are not covered.", "desc"))
        v.addWidget(card(row("Windows commands", "OpenDive may suggest a PowerShell command when nothing else helps. You see it and "
                             "say yes or no, every time.", settings._check("allow_commands"))))
        self.memory = QVBoxLayout()
        self.memory.setSpacing(10)
        if do is not None:
            v.addWidget(card(row("Recent requests", "The text box offers what you asked for lately. This list stays on your PC.",
                                 button("Clear", lambda: do("history_clear")))))
            v.addWidget(label("What OpenDive remembers", "title"))
            v.addLayout(self.memory)
            self.set_notes([])
        self._show()

    def set_notes(self, notes: list[dict]) -> None:
        from .settings_ui import button, card, label, row

        if self.do is None:
            return
        _clear(self.memory)
        rows = [row(n["text"], "", button("Forget", lambda i=n["id"]: self.do("plan_delete", i))) for n in notes]
        self.memory.addWidget(card(*rows) if rows else label("Nothing yet. Say “remember that my sister is called Anna”.", "info"))

    def _set(self, names: list[str]) -> None:
        self.store.set("private_apps", names)
        self._show()

    def _add(self) -> None:
        n = " ".join(self.name.text().split())
        names = list(self.store.get("private_apps") or [])
        if n and n.lower() not in [x.lower() for x in names]:
            self._set([n, *names])
        self.name.clear()

    def _show(self) -> None:
        from .settings_ui import button, card, label, row

        _clear(self.list)
        names = list(self.store.get("private_apps") or [])
        rows = [row(n, "", button("Remove", lambda n=n: self._set([x for x in names if x != n]))) for n in names]
        self.list.addWidget(card(*rows) if rows else label("None.", "info"))

