"""The Home page of OpenDive's window: what it is doing, start / stop, type a request, recent activity, quit."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget)

from ... import bus

NAMES = {"you": "You", "opendive": "OpenDive", "note": ""}


def headline(state: dict) -> tuple[str, str, bool]:
    """(title, explanation, is a conversation on)"""
    talk = state.get("listen_key") or ""
    hint = f"Press {talk} anywhere, or click the button." if talk else "Click the button to start."
    if not state:
        return "Starting…", "This takes a few seconds.", False
    if state.get("recording"):
        return "Watching you", f"Show the task, then press {state.get('text_key') or 'Esc twice'} and choose Done.", bool(state.get("active"))
    if state.get("busy"):
        return "Working on it", "Move your mouse to take over, or press Esc twice to stop.", bool(state.get("active"))
    status = state.get("status")
    if state.get("active") and status == bus.CONNECTING:
        return "Connecting…", "This can take up to 15 seconds.", True
    if state.get("active") and state.get("voice") == "press":
        return "Listening", "Say what you want done. OpenDive starts when you pause.", True
    if state.get("active"):
        return "Listening", f"Say what you want done. Everything you say goes to {state.get('listens') or 'OpenAI'} until you stop.", True
    if state.get("voice") == "none":
        return "Ready to type", f"{state.get('does')} cannot hear. To talk as well, add a key for the voice under AI, on the left.", False
    return "Ready", hint, False


class Home(QWidget):
    MAX_LINES = 60

    def __init__(self, do, minimize):
        """do(name, value=None) sends a command to the app; minimize() gets the window out of the way."""
        super().__init__()
        from .settings_ui import button, card, label, orb

        self.setObjectName("page")
        self._label = label
        self.do, self.minimize = do, minimize
        self.state: dict = {}
        self.lines: dict[int, QLabel] = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 20)
        v.setSpacing(16)

        top = QHBoxLayout()
        top.setSpacing(16)
        pic = QLabel()
        pic.setPixmap(orb(64))
        top.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.title = label("Starting…", "hero")
        self.sub = label("", "text")
        texts.addWidget(self.title)
        texts.addWidget(self.sub)
        top.addLayout(texts, 1)
        v.addLayout(top)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.talk = button("Start talking", lambda: self.do("toggle"), "primary")
        self.stop = button("Stop this task", lambda: self.do("stop"))
        buttons.addWidget(self.talk)
        buttons.addWidget(self.stop)
        buttons.addStretch(1)
        v.addLayout(buttons)

        typed = QHBoxLayout()
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Or type what you want done")
        self.edit.setAccessibleName("Type a request")
        self.edit.setMaxLength(4000)
        self.edit.returnPressed.connect(self.send)
        self.edit.textChanged.connect(lambda _t: self._update())
        self.send_btn = button("Send", self.send)
        typed.addWidget(self.edit, 1)
        typed.addWidget(self.send_btn)
        v.addLayout(typed)

        box = QWidget()
        box.setObjectName("list")
        self.list = QVBoxLayout(box)
        self.list.setContentsMargins(18, 14, 18, 14)
        self.list.setSpacing(10)
        self.empty = label("What you say and what OpenDive does shows up here.\n\nTry: “Open Spotify and play something relaxing”\n"
                           "“Remind me in 20 minutes to check the oven”\n“When I say start work, open Outlook and Slack”\n\nMore ideas: What to say, on the left.",
                           "info")
        self.list.addWidget(self.empty)
        self.list.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(box)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda _a, b: self.scroll.verticalScrollBar().setValue(b))
        f: QFrame = card(self.scroll)
        v.addWidget(f, 1)

        foot = QHBoxLayout()
        self.cost = label("", "desc")
        self.quit = button("Quit OpenDive", lambda: self.do("quit"))
        foot.addWidget(self.cost, 1)
        foot.addWidget(self.quit)
        v.addLayout(foot)
        self._update()

    # -- user
    def send(self) -> None:
        text = self.edit.text().strip()
        if not text or not self.state:
            return
        self.edit.clear()
        self.minimize()                      # the request is about the windows behind this one
        self.do("text", text)

    # -- app
    def set_state(self, state: dict) -> None:
        self.state.update(state)
        self._update()

    def add_line(self, entry: dict) -> None:
        who, text = NAMES.get(entry["who"], ""), " ".join(entry["text"].split())
        lab = self.lines.get(entry["id"])
        if lab is None:
            self.empty.hide()
            lab = self._label("", "text" if who else "info")
            lab.setTextFormat(Qt.TextFormat.RichText)
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.lines[entry["id"]] = lab
            self.list.insertWidget(self.list.count() - 1, lab)
            while len(self.lines) > self.MAX_LINES:
                self.lines.pop(next(iter(self.lines))).deleteLater()
        lab.setText((f"<b>{who}</b>&nbsp; " if who else "") + html.escape(text))

    def _update(self) -> None:
        title, sub, on = headline(self.state)
        self.title.setText(title)
        self.sub.setText(sub)
        self.talk.setText(("Done talking" if self.state.get("voice") == "press" else "Stop listening") if on else "Start talking")
        self.talk.setEnabled(bool(self.state))
        self.stop.setVisible(bool(self.state.get("busy")))
        self.send_btn.setEnabled(bool(self.state) and bool(self.edit.text().strip()))
        today, month = self.state.get("spent") or (0, 0)
        self.cost.setText(f"Today ${today:.2f} · this month ${month:.2f}" if self.state.get("spent") else "")
