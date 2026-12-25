"""First-run setup and the settings window for Windows (PySide6), its own process.

Setup is four short screens: Welcome -> your OpenAI key -> Permissions -> Try it. Changes are written to config.toml at
once; the running OpenDive picks them up by itself. Nothing Windows-only runs at import time, so the UI can be
rendered (render_previews) and tested on any OS.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QCompleter, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMainWindow, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QStackedWidget,
                               QVBoxLayout, QWidget)

from ... import __version__
from ...config import model_label, persist_settings
from ...settings_app import FONT_DIR, Store, validate_key
from . import providers, theme, voices
from .hotkeys import accel_to_win, pretty_accel

log = logging.getLogger("opendive.settings")

KEYS_URL = "https://platform.openai.com/api-keys"
GEMINI_URL = "https://aistudio.google.com/apikey"
LABELS = providers.LABELS
ABOUT = {"openai": "The complete one: it holds the conversation, sees the screen, clicks and types.",
         "gemini": "Google's models, for the conversation and for the work."}
UNPRICED = " OpenDive does not know its prices: it counts tokens instead of dollars, and what it really costs is in your account there."
PRICES = {"anthropic": " If Claude declines a harmless request by mistake, another Claude model answers it.", "xai": "",
          "openrouter": " OpenRouter reports what each request costs."}
BILLING_URL = "https://platform.openai.com/settings/organization/billing/overview"
VOICES = ("marin", "cedar", "alloy", "ash", "coral", "sage", "verse")
EXAMPLES = ("“Open Spotify and play something relaxing”", "“Reply to this email and say Thursday works”",
            "“What does this error mean?”")

QSS = """
* { color: #1D1D1F; }
QWidget#page, QMainWindow, QScrollArea, QWidget#scroll { background: #F6F5F4; border: none; }
QFrame#card QScrollArea, QWidget#list { background: transparent; border: none; }
QLabel { background: transparent; }
QLabel#hero { font-size: 30px; font-weight: 700; }
QLabel#title { font-size: 22px; font-weight: 700; }
QLabel#text { font-size: 15px; color: #5F5F65; }
QLabel#rowtitle { font-size: 14px; font-weight: 600; }
QLabel#desc { font-size: 12px; color: #6E6E73; }
QLabel#ok { font-size: 13px; font-weight: 600; color: #1E7E34; }
QLabel#bad { font-size: 13px; font-weight: 600; color: #C5221F; }
QLabel#info { font-size: 13px; color: #6E6E73; }
QLabel#kbd { font-size: 15px; font-weight: 600; background: #FFFFFF; border: 1px solid #D9D7D5; border-bottom-width: 3px;
             border-radius: 8px; padding: 7px 13px; }
QLabel#example { font-size: 14px; background: #FFFFFF; border: 1px solid #E7E5E3; border-radius: 14px; padding: 9px 16px; }
QFrame#card { background: #FFFFFF; border: 1px solid #E7E5E3; border-radius: 14px; }
QFrame#line { background: #ECEAE9; min-height: 1px; max-height: 1px; border: none; margin-left: 18px; }
QPushButton { font-size: 13px; font-weight: 600; background: #FFFFFF; border: 1px solid #D4D2D0; border-radius: 9px;
              padding: 7px 15px; }
QPushButton:hover { background: #F2F1F0; }
QPushButton:focus { border: 2px solid #1D1D1F; padding: 6px 14px; }
QPushButton:disabled { color: #A5A5AA; background: #EFEEED; border-color: #E4E2E0; }
QPushButton#primary { font-size: 15px; color: #FFFFFF; background: #1D1D1F; border: 2px solid #1D1D1F; border-radius: 20px;
                      padding: 9px 26px; }
QPushButton#primary:hover { background: #3A3A3E; border-color: #3A3A3E; }
QPushButton#primary:focus { border-color: #FF6B4A; }
QPushButton#primary:disabled { background: #C9C7C5; border-color: #C9C7C5; color: #FFFFFF; }
QPushButton#link { font-size: 13px; color: #B23A1C; background: transparent; border: none; padding: 4px; text-align: left; }
QPushButton#link:hover, QPushButton#link:focus { text-decoration: underline; }
QPushButton#on { color: #1E7E34; background: #E9F5EC; border-color: #BFE0C7; }
QLineEdit, QComboBox, QTimeEdit { font-size: 14px; background: #FFFFFF; border: 1px solid #CFCDCB; border-radius: 9px; padding: 8px 11px;
                       selection-background-color: #FFB7A5; }
QLineEdit:focus, QComboBox:focus { border: 2px solid #FF6B4A; padding: 7px 10px; }
QComboBox { min-width: 190px; padding: 6px 11px; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #FFFFFF; selection-background-color: #FFE3DB; selection-color: #1D1D1F; }
QProgressBar { background: #E9E7E5; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; }
QProgressBar::chunk { background: #FF6B4A; border-radius: 4px; }
QWidget#side { background: #ECEAE8; border-right: 1px solid #DFDDDB; }
QLabel#version { font-size: 12px; color: #6E6E73; margin-left: 20px; }
QListWidget { background: transparent; border: none; font-size: 14px; padding: 12px 8px; outline: none; }
QListWidget::item { border-radius: 8px; padding: 9px 12px; margin: 1px 0; }
QListWidget::item:hover { background: #E2E0DE; }
QListWidget::item:selected { background: #1D1D1F; color: #FFFFFF; }
QScrollBar:vertical { background: transparent; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: #C9C7C5; border-radius: 3px; min-height: 36px; margin: 3px; }
QScrollBar::handle:vertical:hover { background: #A5A5AA; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { background: transparent; height: 0; }
QPlainTextEdit { background: #17171A; color: #EDEDED; border-radius: 10px; padding: 8px; font-family: Consolas, monospace; font-size: 12px; }
"""


class Bridge(QObject):
    """Results from worker threads, delivered on the UI thread."""

    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(lambda fn: fn())


def in_background(bridge: Bridge, work, done) -> None:
    def run():
        try:
            r = work()
        except Exception as e:
            log.exception("background work failed")
            r = e
        bridge.call.emit(lambda: done(r))
    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- small widgets

def label(text: str, name: str = "", center: bool = False, wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName(name)
    lab.setWordWrap(wrap)
    if center:
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return lab


def button(text: str, fn, name: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setObjectName(name)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.clicked.connect(lambda *_: fn())
    return b


class Switch(QAbstractButton):
    """On/off switch (a check box to keyboard and screen readers)."""

    def __init__(self, on: bool, changed):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(on)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggled.connect(changed)

    def sizeHint(self) -> QSize:
        return QSize(48, 28)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(3, 3, 42, 22)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.paint("#1D1D1F")), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 13, 13)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#E0502F" if self.isChecked() else "#8E8E93"))
        p.drawRoundedRect(track, 11, 11)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(25 if self.isChecked() else 5, 5, 18, 18))


class Combo(QComboBox):
    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(theme.paint("#5F5F65")), 1.6))
        x, y = self.width() - 18, self.height() / 2 - 2
        p.drawPolyline([QPointF(x - 4, y), QPointF(x, y + 4), QPointF(x + 4, y)])

    def wheelEvent(self, e) -> None:               # scrolling the page must not change a setting under the pointer
        e.ignore()


def set_state(widget: QWidget, name: str, text: str | None = None) -> None:
    """Switch the QSS look of a widget."""
    if text is not None:
        widget.setText(text)
    widget.setObjectName(name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def row(title: str, desc: str = "", *widgets: QWidget) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(18, 13, 18, 13)
    h.setSpacing(12)
    v = QVBoxLayout()
    v.setSpacing(2)
    v.addWidget(label(title, "rowtitle"))
    if desc:
        v.addWidget(label(desc, "desc"))
    h.addLayout(v, 1)
    for x in widgets:
        h.addWidget(x, 0, Qt.AlignmentFlag.AlignVCenter)
    for x in widgets:
        x.setAccessibleName(title)
    return w


def card(*rows: QWidget) -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    v = QVBoxLayout(f)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    for i, r in enumerate(rows):
        if i:
            line = QFrame()
            line.setObjectName("line")
            v.addWidget(line)
        v.addWidget(r)
    return f


def orb(size: int, ratio: float = 2.0) -> QPixmap:
    from ...icon import skia_orb_rgba

    try:
        a = skia_orb_rgba(int(size * ratio), tight=True).copy()
        img = QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
    except Exception as e:                        # no skia: the window still has to work
        log.warning("orb not drawn: %s", e)
        img = QImage(1, 1, QImage.Format.Format_RGBA8888)
        img.fill(0)
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(ratio)
    return pm


class KeyField(QWidget):
    """Everything one AI service needs: key (or address), Check, the result, and the model. Saved once it has worked."""

    def __init__(self, store: Store, bridge: Bridge, provider: str = "openai", on_valid=None, voice: bool = False, model: bool = True):
        """voice: the key is only used to understand speech."""
        super().__init__()
        self.store, self.bridge, self.provider, self.on_valid, self.voice = store, bridge, provider, on_valid, voice
        self.p = providers.PROVIDERS.get(provider)
        self.name = "gemini_api_key" if provider == "gemini" else "api_key"
        self.local = self.p is not None and self.p.local
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.url = None
        if provider in ("ollama", "custom"):
            self.url = QLineEdit(providers.base_url(store.cfg, provider))
            self.url.setPlaceholderText("Address, for example http://localhost:1234/v1")
            self.url.setAccessibleName("Address")
            self.url.textChanged.connect(lambda _t: self._changed())
            self.url.returnPressed.connect(self.check)
            v.addWidget(self.url)
        h = QHBoxLayout()
        self.edit = QLineEdit(self._saved().get("api_key") or "")
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit.setPlaceholderText({"openai": "Paste your key here (sk-…)", "custom": "Key, if it needs one"}.get(
            provider, f"Paste your {LABELS.get(provider)} key here"))
        self.edit.setAccessibleName("API key")
        self.edit.textChanged.connect(lambda _t: self._changed())
        self.edit.returnPressed.connect(self.check)
        self.show_btn = button("Show", self._toggle)
        h.addWidget(self.edit, 1)
        h.addWidget(self.show_btn)
        if self.local:
            self.edit.hide()
            self.show_btn.hide()
        v.addLayout(h)
        self.models = None
        if self.p is not None and model and not voice:
            self.models, self.model_row = Combo(), QWidget()
            self.models.setAccessibleName("Model")
            if provider in ("openrouter", "custom"):                      # too many to scroll, or no list at all
                self.models.setEditable(True)
                self.models.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
                self.models.completer().setFilterMode(Qt.MatchFlag.MatchContains)
                self.models.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
                self.models.lineEdit().setPlaceholderText("Model: filled in when you press Check")
            self._list_models()
            self.models.activated.connect(lambda _i: self.check())
            line = QHBoxLayout(self.model_row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(label("Model", "text", wrap=False))
            line.addWidget(self.models, 1)
            v.addWidget(self.model_row)
        self.result = label("", "info")
        v.addWidget(self.result)
        self.valid = False
        self.checking = False

    def _saved(self) -> dict:
        if self.p is None:
            return {"api_key": self.store.get(self.name)}
        return providers.settings(self.store.cfg, self.provider)

    def _list_models(self) -> None:
        known = [m for m in dict.fromkeys([str(self._saved().get("model") or ""), *(self._saved().get("models") or [])]) if m]
        self.models.clear()
        self.models.addItems(known)
        self.models.setCurrentIndex(0 if known else -1)
        self.model_row.setVisible(bool(known) or self.models.isEditable())

    def links(self) -> list[QPushButton]:
        if self.provider == "openai":
            return [button("Create a key at platform.openai.com", lambda: open_uri(KEYS_URL), "link"),
                    button("Add credits", lambda: open_uri(BILLING_URL), "link")]
        url = GEMINI_URL if self.provider == "gemini" else self.p.keys_url
        text = "Get Ollama" if self.local else f"Create a key at {url.split('/')[2]}" if url else ""
        return [button(text, lambda: open_uri(url), "link")] if url else []

    def _toggle(self) -> None:
        hidden = self.edit.echoMode() == QLineEdit.EchoMode.Password
        self.edit.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self.show_btn.setText("Hide" if hidden else "Show")

    def _changed(self) -> None:
        self.valid = False
        set_state(self.result, "info", "")

    def key(self) -> str:
        return "".join(self.edit.text().split()).strip("\"'")

    def filled(self) -> bool:
        return bool(self.key()) or self.url is not None and bool(self.url.text().strip())

    def _asked(self) -> tuple:
        return self.key(), self.url.text().strip() if self.url is not None else "", \
            self.models.currentText().strip() if self.models is not None else ""

    def check(self) -> None:
        if self.checking:
            return
        if not self.filled():
            set_state(self.result, "bad", "Paste your key first.")
            return
        asked = key, url, model = self._asked()
        self.checking = True
        set_state(self.result, "info", "Checking…" if not self.local else "Checking… a model on this PC may need a minute to start.")

        def work():
            if self.p is None:
                return validate_key(self.provider, key, self.store.get("base_url"))
            if self.voice:
                return providers.check_key(self.provider, key)
            import asyncio

            return asyncio.run(providers.check(self.provider, key, url, model))

        def done(r):
            self.checking = False
            if asked != self._asked():            # edited while we were asking
                return set_state(self.result, "info", "")
            ok, msg = (False, str(r)[:90]) if isinstance(r, Exception) else r[:2]
            set_state(self.result, "ok" if ok else "bad", ("✓ " if ok else "") + msg)
            if not ok:
                if not isinstance(r, Exception) and len(r) > 2 and r[2] and self.models is not None:
                    self._offer(r[2])             # the key is fine: let the user pick another model
                return
            self.valid = True
            if self.p is None:
                if key != self.store.get(self.name):
                    self.store.set(self.name, key)
            else:
                self._save(key, url, *r[2:])
            if self.on_valid:
                self.on_valid()
        in_background(self.bridge, work, done)

    def _offer(self, found: list[str]) -> None:
        now = self.models.currentText()
        self.models.clear()
        self.models.addItems(list(dict.fromkeys([*([now] if now else []), *found])))
        self.model_row.show()

    def _save(self, key: str, url: str, found: list[str] = (), model: str = "") -> None:
        new = {"api_key": key} if key else {}
        if url and url != self.p.base_url or "base_url" in self._saved():
            new["base_url"] = url
        if model:
            new.update(model=model, models=list(dict.fromkeys([model, *found]))[:400])
        save_provider(self.store, self.provider, new)
        if self.models is not None:
            self._list_models()


def save_provider(store: Store, name: str, values: dict) -> None:
    now = store.cfg.providers.setdefault(name, {})
    values = {k: v for k, v in values.items() if now.get(k) != v}
    if values:
        now.update(values)
        try:
            persist_settings(values, store.path, table=name)
        except Exception as e:
            log.warning("could not save the settings of %s: %s", name, e)


def usable(store: Store, name: str) -> bool:
    return providers.ready(store.cfg, name) if name in providers.PROVIDERS else bool(
        store.get("gemini_api_key" if name == "gemini" else "api_key"))


class ProviderPicker(QWidget):
    """Which AI does the work, and its key. The choice counts from the moment its key has worked."""

    changed = Signal()                             # something was typed or another provider is shown
    chosen = Signal(str)                           # this one is used now

    def __init__(self, store: Store, bridge: Bridge, on_valid=None):
        super().__init__()
        self.store, self.bridge, self.on_valid = store, bridge, on_valid
        self.fields: dict[str, KeyField] = {}
        self.combo = Combo()
        self.combo.setAccessibleName("AI provider")
        for n, text in (("openai", "OpenAI"), ("gemini", "Gemini"), *((p.name, p.label) for p in providers.PROVIDERS.values())):
            self.combo.addItem(text, n)
        self.about = label("", "desc")
        self.box = QVBoxLayout()
        self.links = QHBoxLayout()
        self.links_box = QWidget()
        self.links_box.setLayout(self.links)
        self.links.setContentsMargins(0, 0, 0, 0)
        self.combo.setCurrentIndex(max(0, self.combo.findData(store.get("provider"))))
        self.combo.currentIndexChanged.connect(lambda _i: self.show_provider(self.combo.currentData()))

    @property
    def name(self) -> str:
        return self.combo.currentData()

    @property
    def field(self) -> KeyField:
        return self.fields[self.name]

    def layout_into(self, v: QVBoxLayout) -> None:
        """The key field and its links; the caller places the combo box and `about`."""
        v.addLayout(self.box)
        v.addWidget(self.links_box)
        self.show_provider(self.name)

    def show_provider(self, name: str) -> None:
        for f in self.fields.values():
            f.hide()
        f = self.fields.get(name)
        if f is None:
            f = self.fields[name] = KeyField(self.store, self.bridge, name, on_valid=lambda n=name: self._works(n))
            f.edit.textChanged.connect(lambda _t: self.changed.emit())
            if f.url is not None:
                f.url.textChanged.connect(lambda _t: self.changed.emit())
            self.box.addWidget(f)
        f.show()
        while self.links.count():
            it = self.links.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().deleteLater()
        for b in f.links():
            self.links.addWidget(b)
        self.links.addStretch(1)
        self.about.setText(ABOUT.get(name) or f.p.note + PRICES.get(name, UNPRICED if not f.local else ""))
        self.about.setVisible(bool(self.about.text()))
        if usable(self.store, name) and self.store.get("provider") != name:
            self._use(name)
        elif self.store.get("provider") != name:
            set_state(f.result, "info", f"{LABELS[name]} is used as soon as this has worked once.")
        self.changed.emit()

    def _use(self, name: str) -> None:
        self.store.set("provider", name)
        self.chosen.emit(name)

    def _works(self, name: str) -> None:
        self._use(name)
        if self.on_valid:
            self.on_valid()


class MicMeter(QObject):
    """Live input level from the chosen microphone; `state(text, ok)` reports what is wrong otherwise."""

    level = Signal(float)
    state = Signal(str, bool)

    def __init__(self, store: Store):
        super().__init__()
        self.store, self.stream, self.running = store, None, False

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._open, daemon=True).start()

    def _open(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd

            def cb(data, _n, _t, _status):
                self.level.emit(min(1.0, float(np.sqrt(np.mean((data.astype(np.float32) / 32768) ** 2))) * 8))
            dev = self.store.get("input_device") or None
            s = sd.InputStream(samplerate=None, channels=1, dtype="int16", blocksize=0, device=dev, callback=cb)
            s.start()
            name = sd.query_devices(dev, "input")["name"]
            if not self.running:                  # stopped while the device was opening
                s.close()
                return
            self.stream = s
            self.state.emit(name, True)
        except Exception as e:
            log.info("microphone: %s", e)
            self.running = False
            self.state.emit("No microphone available. Allow it in Windows settings, or type your requests instead.", False)

    def stop(self) -> None:
        self.running = False
        s, self.stream = self.stream, None
        if s is not None:
            s.close()
        self.level.emit(0.0)


def open_uri(uri: str) -> None:
    QDesktopServices.openUrl(QUrl(uri))


# --------------------------------------------------------------------------- first-run setup

class Onboarding(QWidget):
    done = Signal()
    STEPS = ("welcome", "key", "permissions", "try")

    def __init__(self, store: Store, bridge: Bridge):
        super().__init__()
        self.setObjectName("page")
        self.store, self.bridge = store, bridge
        self.allowed = {"screen": False, "control": False}
        v = QVBoxLayout(self)
        v.setContentsMargins(56, 36, 56, 28)
        self.pages = QStackedWidget()
        self.picker = ProviderPicker(store, bridge, on_valid=lambda: self.show_step("permissions"))
        self.mic = MicMeter(store)
        for s in self.STEPS:
            self.pages.addWidget(getattr(self, f"_{s}")())
        v.addWidget(self.pages, 1)
        foot = QHBoxLayout()
        self.back = button("Back", lambda: self.go(-1))
        self.dots = label("", center=True)
        self.dots.setTextFormat(Qt.TextFormat.RichText)
        self.next = button("Continue", lambda: self.go(1), "primary")
        foot.addWidget(self.back)
        foot.addWidget(self.dots, 1)
        foot.addWidget(self.next)
        v.addLayout(foot)
        self.picker.changed.connect(self._update)
        self.show_step("welcome")

    def _page(self, *items, spacing: int = 14) -> QWidget:
        w = QWidget()
        w.setObjectName("page")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(spacing)
        v.addStretch(1)
        for it in items:
            v.addWidget(it) if isinstance(it, QWidget) else v.addLayout(it)
        v.addStretch(2)
        return w

    def _welcome(self) -> QWidget:
        pic = QLabel()
        pic.setPixmap(orb(132))
        pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return self._page(pic, label("Your computer, by voice", "hero", True),
                          label("Say what you want done. OpenDive sees your screen, clicks and types for you, and shows you "
                                "how when you ask.", "text", True), spacing=18)

    def _key(self) -> QWidget:
        p = self.picker
        who = QHBoxLayout()
        who.addWidget(label("Which AI should do the work?", "text", wrap=False))
        who.addWidget(p.combo, 1)
        fields = QVBoxLayout()
        fields.setSpacing(6)
        p.layout_into(fields)
        self.deaf = label("", "text")
        return self._page(label("Connect your AI", "hero"),
                          label("OpenDive runs on your own account with an AI company. If you are not sure, take OpenAI: one key does "
                                "everything, and what it costs is shown while you use it.", "text"),
                          who, p.about, fields, self.deaf,
                          label(f"The key is stored only on this PC, in {self.store.display_path}, and sent only to the company it is from.", "desc"))

    @property
    def key(self) -> KeyField:
        return self.picker.field

    def _permissions(self) -> QWidget:
        def allow(name):
            b = button("Allow", lambda: None)

            def click():
                self.allowed[name] = not self.allowed[name]
                on = self.allowed[name]
                set_state(b, "on" if on else "", "✓ Allowed" if on else "Allow")
                self._update()
            b.clicked.connect(lambda *_: click())
            return b
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedWidth(110)
        self.mic_btn = button("Windows settings", lambda: open_uri("ms-settings:privacy-microphone"))
        self.mic_btn.hide()
        self.mic_note = label("Optional. You can also type your requests.", "desc")
        self.mic.level.connect(lambda x: self.level.setValue(max(int(x * 100), int(self.level.value() * 0.8))))
        self.mic.state.connect(self._mic_state)
        mic = QWidget()
        h = QHBoxLayout(mic)
        h.setContentsMargins(18, 13, 18, 13)
        t = QVBoxLayout()
        t.setSpacing(2)
        t.addWidget(label("Hear you", "rowtitle"))
        t.addWidget(self.mic_note)
        h.addLayout(t, 1)
        h.addWidget(self.level)
        h.addWidget(self.mic_btn)
        return self._page(
            label("What OpenDive may do", "hero"),
            card(row("See your screen", "While it works, screenshots go to the AI you chose, so it can find what to click.", allow("screen")),
                 row("Use mouse and keyboard", "It acts on what you ask right away. It does not ask again before sending, buying or deleting.",
                     allow("control")), mic),
            label("Nothing is sent while OpenDive is paused. Press Esc twice to stop it at any moment.", "desc"))

    def _mic_state(self, text: str, ok: bool) -> None:
        self.mic_note.setText(f"Say something, the bar should move. ({text})" if ok else text)
        self.mic_btn.setVisible(not ok)
        self.level.setVisible(ok)

    def _try(self) -> QWidget:
        def keys(accel_or_names, text):
            h = QHBoxLayout()
            h.setSpacing(6)
            names = accel_or_names if isinstance(accel_or_names, list) else pretty_accel(accel_or_names).split("+")
            for n in names:
                h.addWidget(label(n, "kbd", wrap=False))
            h.addSpacing(10)
            h.addWidget(label(text, "text"), 1)
            return h
        ex = QVBoxLayout()
        ex.setSpacing(8)
        for e in EXAMPLES:
            h = QHBoxLayout()
            h.addWidget(label(e, "example", wrap=False))
            h.addStretch(1)
            ex.addLayout(h)
        return self._page(label("You’re all set", "hero"), keys(self.store.get("hotkey"), "start or pause listening"),
                          keys(self.store.get("text_hotkey"), "type instead of talking"), keys(["Esc", "Esc"], "stop at once"),
                          label("Then just ask, for example:", "text"), ex)

    # -- navigation
    @property
    def step(self) -> str:
        return self.STEPS[self.pages.currentIndex()]

    def show_step(self, step: str) -> None:
        self.pages.setCurrentIndex(self.STEPS.index(step))
        self.mic.start() if step == "permissions" else self.mic.stop()
        if step == "key":
            self.key.edit.setFocus()
        self._update()

    def go(self, d: int) -> None:
        if d > 0 and self.step == "key" and not self.key.valid:
            self.key.check()                       # continues by itself when the key works
            return
        i = self.pages.currentIndex() + d
        if i >= len(self.STEPS):
            self.store.set("settings_first_run_done", True)
            self.done.emit()
            return
        self.show_step(self.STEPS[max(0, i)])

    def _update(self) -> None:
        i, s = self.pages.currentIndex(), self.step
        self.back.setVisible(i > 0)
        self.next.setText({"welcome": "Get started", "try": "Start OpenDive"}.get(s, "Continue"))
        name = self.picker.name
        self.deaf.setText("" if name in ("openai", "gemini", "groq", "mistral") or voices.ears(self.store.cfg.merged(provider=name)) else
                          f"{LABELS[name]} cannot hear. You can type to it right away; to talk, add a key for the voice later, in the window under AI.")
        self.deaf.setVisible(bool(self.deaf.text()))
        self.next.setEnabled({"key": self.key.filled(), "permissions": all(self.allowed.values())}.get(s, True))
        self.next.setDefault(True)
        self.dots.setText(" ".join(f'<span style="color:{theme.paint(c)}">●</span>'
                                   for c in ("#FF6B4A" if k == i else "#CFCDCB" for k in range(len(self.STEPS)))))


# --------------------------------------------------------------------------- settings

class ShortcutButton(QPushButton):
    """Click, then press the new shortcut."""

    def __init__(self, store: Store, key: str):
        super().__init__()
        self.store, self.key, self.recording = store, key, False
        self.clicked.connect(self._start)
        self._show()

    def _show(self) -> None:
        self.setText(pretty_accel(self.store.get(self.key)))

    def _start(self) -> None:
        self.recording = True
        self.setText("Press the new keys…")

    def event(self, e) -> bool:                    # Tab & co. must not leave the button while recording
        if self.recording and e.type() == QEvent.Type.KeyPress:
            self.keyPressEvent(e)
            return True
        return super().event(e)

    def keyPressEvent(self, e) -> None:
        if not self.recording:
            return super().keyPressEvent(e)
        if e.key() == Qt.Key.Key_Escape:
            self.recording = False
            return self._show()
        accel = accel_from_event(e)
        if accel is None:                          # only modifiers so far
            return
        try:
            accel_to_win(accel)
        except ValueError:
            return self.setText("Add Ctrl, Alt or Win")
        self.recording = False
        self.store.set(self.key, accel)
        self._show()

    def focusOutEvent(self, e) -> None:
        self.recording = False
        self._show()
        super().focusOutEvent(e)


def accel_from_event(e) -> str | None:
    """'<Control><Shift>space' for a key event with at least one of Ctrl/Alt/Win; None while incomplete."""
    k, m = e.key(), e.modifiers()
    if Qt.Key.Key_A <= k <= Qt.Key.Key_Z or Qt.Key.Key_0 <= k <= Qt.Key.Key_9:
        name = chr(k).lower()
    elif Qt.Key.Key_F1 <= k <= Qt.Key.Key_F24:
        name = f"F{int(k) - int(Qt.Key.Key_F1) + 1}"
    elif k == Qt.Key.Key_Space:
        name = "space"
    else:
        return None
    mods = [n for f, n in ((Qt.KeyboardModifier.ControlModifier, "<Control>"), (Qt.KeyboardModifier.AltModifier, "<Alt>"),
                           (Qt.KeyboardModifier.ShiftModifier, "<Shift>"), (Qt.KeyboardModifier.MetaModifier, "<Super>")) if m & f]
    return "".join(mods) + name if set(mods) - {"<Shift>"} else None


class LanguageList(QWidget):
    """The languages the user speaks: add from a list, click one to take it away. None = automatic."""

    def __init__(self, store: Store, about: str):
        super().__init__()
        from .speech import LANGUAGES

        self.store, self.names = store, LANGUAGES
        self.add = Combo()
        self.add.addItem("Add a language…", "")
        for code, name in sorted(LANGUAGES.items(), key=lambda x: x[1]):
            self.add.addItem(name, code)
        self.add.activated.connect(lambda i: self._add(self.add.itemData(i)))
        self.automatic = about
        self.note = label("", "desc")
        w = row("Languages I speak", "", self.add)
        w.layout().itemAt(0).layout().addWidget(self.note)
        self.add.setAccessibleName("Add a language")
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(w)
        self.chips = QWidget()
        self.flow = QGridLayout(self.chips)
        self.flow.setContentsMargins(18, 0, 18, 13)
        self.flow.setSpacing(8)
        v.addWidget(self.chips)
        self._show()

    def codes(self) -> list[str]:
        return [c for c in str(self.store.get("speech_language") or "").split(",") if c in self.names]

    def _add(self, code: str) -> None:
        self.add.setCurrentIndex(0)
        if code and code not in self.codes():
            self._save([*self.codes(), code])

    def _save(self, codes: list[str]) -> None:
        self.store.set("speech_language", ",".join(codes))
        self._show()

    def _show(self) -> None:
        while self.flow.count():
            it = self.flow.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().deleteLater()
        codes = self.codes()
        for i, c in enumerate(codes):
            b = button(f"{self.names[c]}  ×", lambda c=c: self._save([x for x in self.codes() if x != c]))
            b.setAccessibleName(f"Remove {self.names[c]}")
            self.flow.addWidget(b, i // 4, i % 4)
        self.flow.setColumnStretch(4, 1)
        self.chips.setVisible(bool(codes))
        self.note.setText("Mix them as you like, even in one sentence. Click one to remove it." if codes else self.automatic)


class Settings(QWidget):
    def __init__(self, store: Store, bridge: Bridge, run_setup, home: QWidget | None = None):
        super().__init__()
        self.setObjectName("page")
        self.store, self.bridge, self.run_setup = store, bridge, run_setup
        self.mic = MicMeter(store)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setAccessibleName("Settings sections")
        self.stack = QStackedWidget()
        from .pages import Apps, Cost, Ideas, Privacy, Routines, WatchMe

        self.apps = self.routines = self.watch = None
        self.home_do = home.do if home is not None else None
        self.cost, self.privacy = Cost(self), Privacy(self, home.do if home is not None else None)
        pages = [("Cost", lambda: [self.cost]), ("Privacy", lambda: [self.privacy])]
        if home is not None:                       # opened by the running app, see home.py
            self.nav.addItem("Home")
            self.stack.addWidget(home)
            self.apps, self.routines, self.watch = Apps(home.do), Routines(home.do), WatchMe(home.do)
            pages = [("What to say", lambda: [Ideas(self._try)]), ("Apps", lambda: [self.apps]), ("Routines", lambda: [self.routines]),
                     ("Watch me", lambda: [self.watch]), *pages]
        for name, build in (*pages, ("General", self._general), ("AI", self._ai), ("Voice", self._voice),
                            ("Speed", self._speed), ("Help", self._help)):
            self.nav.addItem(name)
            self.stack.addWidget(self._page(name, build()))
        self.nav.currentRowChanged.connect(self._show)
        side = QWidget()
        side.setObjectName("side")
        side.setFixedWidth(180)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 10)
        sv.addWidget(self.nav, 1)
        from .process import VERSION

        self.version = label(f"Version {VERSION}", "version")
        sv.addWidget(self.version)
        h.addWidget(side)
        h.addWidget(self.stack, 1)
        self.nav.setCurrentRow(0)

    def set_state(self, state: dict) -> None:
        if "heard" in state:
            self.heard.setText(state["heard"])
        if "spent" in state:
            self.cost.set_spent(*state["spent"])
        if "notes" in state:
            self.privacy.set_notes(state["notes"])
        if self.apps is not None and "apps" in state:
            self.apps.set_state(state["apps"])
        if self.routines is not None and "routines" in state:
            self.routines.set_routines(state["routines"])
        if self.routines is not None and "reminders" in state:
            self.routines.set_reminders(state["reminders"])
        if self.watch is not None and "skills" in state:
            self.watch.set_skills(state["skills"])
        if self.watch is not None and "recording" in state:
            self.watch.set_recording(state["recording"])

    def _try(self, text: str) -> None:
        self.nav.setCurrentRow(0)
        home = self.stack.widget(0)
        home.edit.setText(text)
        home.edit.setFocus()

    def open(self, page: str) -> None:
        for i in range(self.nav.count()):
            if self.nav.item(i).text().lower() == page:
                self.nav.setCurrentRow(i)

    def _show(self, i: int) -> None:
        self.stack.setCurrentIndex(i)
        self.mic.start() if self.nav.item(i).text() == "Voice" else self.mic.stop()

    def _page(self, title: str, items: list[QWidget]) -> QScrollArea:
        w = QWidget()
        w.setObjectName("scroll")
        v = QVBoxLayout(w)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(14)
        v.addWidget(label(title, "title"))
        for it in items:
            v.addWidget(it)
        v.addStretch(1)
        s = QScrollArea()
        s.setWidgetResizable(True)
        s.setWidget(w)
        return s

    # -- controls bound to config keys
    def _check(self, key: str) -> Switch:
        return Switch(bool(self.store.get(key)), lambda on: self.store.set(key, on))

    def _combo(self, key: str, options: list[tuple[object, str]]) -> QComboBox:
        c = Combo()
        cur = self.store.get(key)
        cur = "" if cur is None else cur
        if cur not in [o[0] for o in options]:
            options = [(cur, str(cur))] + options
        for val, text in options:
            c.addItem(text, val)
        c.setCurrentIndex([o[0] for o in options].index(cur))
        c.currentIndexChanged.connect(lambda i: self.store.set(key, c.itemData(i)))
        return c

    # -- pages
    def _general(self) -> list[QWidget]:
        from . import process

        def set_auto(on: bool) -> None:
            try:
                process.set_autostart(on)
            except Exception as e:
                log.warning("autostart: %s", e)
        auto = Switch(process.get_autostart(), set_auto)
        look = self._combo("settings_theme", [("system", "Like Windows"), ("light", "Light"), ("dark", "Dark")])
        look.currentIndexChanged.connect(lambda i: self.window().restyle())
        return [
            card(row("Start / pause listening", "", ShortcutButton(self.store, "hotkey")),
                 row("Type a request", "", ShortcutButton(self.store, "text_hotkey")),
                 row("Stop at once", "Press Esc twice, say “stop”, or click the stop button.")),
            card(row("Start with Windows", "Waits quietly next to the clock until you press the shortcut.", auto),
                 row("Keep running when I close the window", "Off: closing the window quits OpenDive.",
                     self._check("close_to_tray")),
                 row("Look of this window", "", look),
                 row("Show the session cost", "Estimate next to the orb.", self._check("show_cost_pill")),
                 row("Size of the orb", "", self._combo("overlay_scale", [(0.85, "Small"), (1.0, "Normal"), (1.25, "Large"),
                                                                           (1.5, "Extra large")]))),
        ]

    def _ai(self) -> list[QWidget]:
        self.picker = p = ProviderPicker(self.store, self.bridge)
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(8)
        p.layout_into(v)
        go = QHBoxLayout()
        go.addWidget(button("Check and save", lambda: p.field.check()))
        go.addStretch(1)
        v.addLayout(go)
        who = row("Who does the work", " ", p.combo)
        texts = who.layout().itemAt(0).layout()
        texts.itemAt(1).widget().hide()
        texts.addWidget(p.about)
        self.own_models = {
            "openai": card(row("Model that clicks and types", "Terra is the most accurate. Luna costs about a tenth.",
                               self._combo("action_model", [(m, model_label(m)) for m in self.store.get("models")]))),
            "gemini": card(row("Model that clicks and types", "", self._combo(
                "gemini_action_model", [(m, model_label(m)) for m in self.store.get("gemini_models")])))}
        self.ears = self._ears()
        p.changed.connect(self._show_ai)
        self._show_ai()
        return [card(who, box), *self.own_models.values(), self.ears]

    def _ears(self) -> QWidget:
        """Claude and the others cannot hear: who writes down what the user says?"""
        self.hears = self._combo("voice_service", [("", "Automatic"), *((n, LABELS[n]) for n in voices.HEARS)])
        self.hears_note = label("", "desc")
        w = row("Who understands your voice", "", self.hears)
        w.layout().itemAt(0).layout().addWidget(self.hears_note)
        box = self.hears_box = QWidget()
        self.hears_v = QVBoxLayout(box)
        self.hears_v.setContentsMargins(18, 0, 18, 14)
        self.hears_field = None
        self.hears.currentIndexChanged.connect(lambda _i: self._show_ai())
        both = QWidget()
        v = QVBoxLayout(both)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(w)
        v.addWidget(box)
        return card(both)

    def _show_ai(self) -> None:
        name = self.picker.name
        for n, c in self.own_models.items():
            c.setVisible(n == name)
        self.ears.setVisible(name in providers.PROVIDERS)
        want = self.hears.currentData()
        cfg = self.store.cfg.merged(provider=name)
        who = voices.ears(cfg)
        how = "You talk with it like in a call, and it passes your requests on. $0.05 per minute with OpenAI." \
            if voices.talker(cfg) else "Press the shortcut, say one request, done."
        self.hears_note.setText(f"{LABELS[who]}. {how}" if who else f"{LABELS[name]} cannot hear, so this needs a key of its own: OpenAI "
                                "for a real conversation, Groq for the lowest price. Without one, type your requests.")
        field = want if want and want != name else ""
        if self.hears_field is not None and self.hears_field.provider != field:
            self.hears_field.hide()
            self.hears_v.removeWidget(self.hears_field)
            self.hears_field.deleteLater()
            self.hears_field = None
            self.hears_go.hide()
        if field and self.hears_field is None:
            f = self.hears_field = KeyField(self.store, self.bridge, field, voice=True, on_valid=self._show_ai)
            self.hears_v.addWidget(f)
            self.hears_go = QWidget()
            h = QHBoxLayout(self.hears_go)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(button("Check and save", lambda: self.hears_field.check()))
            for b in f.links():
                h.addWidget(b)
            h.addStretch(1)
            self.hears_v.addWidget(self.hears_go)
        self.hears_box.setVisible(bool(field))

    def _voice(self) -> list[QWidget]:
        devices = [("", "Windows default")]
        try:
            import sounddevice as sd

            api = sd.default.hostapi
            devices += [(d["name"], d["name"]) for d in sd.query_devices()
                        if d["max_input_channels"] > 0 and d["hostapi"] == api]
        except Exception as e:
            log.info("no audio devices: %s", e)
        mic = self._combo("input_device", devices)
        mic.currentIndexChanged.connect(lambda _i: (self.mic.stop(), QTimer.singleShot(300, self.mic.start)))
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedWidth(150)
        note = label("", "desc")
        self.mic.level.connect(lambda x: bar.setValue(max(int(x * 100), int(bar.value() * 0.8))))
        self.mic.state.connect(lambda t, ok: note.setText("" if ok else t))
        from .speech import LANGUAGES, windows_languages

        self.heard = label("Press Test and say a sentence, for example “Open Spotify and play some jazz”.", "desc")
        self.test_btn = button("Test", lambda: self.home_do("hear_test"))
        self.test_btn.setEnabled(self.home_do is not None)
        test = row("What OpenDive understands", "", self.test_btn)
        test.layout().itemAt(0).layout().addWidget(self.heard)
        mine = ", ".join(LANGUAGES[c] for c in windows_languages()) or "any language"
        words = QLineEdit(", ".join(self.store.get("speech_words") or []))
        words.setPlaceholderText("For example: Siobhan, Kubernetes, Projekt Alpha")
        words.editingFinished.connect(
            lambda: self.store.set("speech_words", [x.strip() for x in words.text().split(",") if x.strip()]))
        box = QWidget()
        wv = QVBoxLayout(box)
        wv.setContentsMargins(18, 13, 18, 13)
        wv.addWidget(label("Names and words it gets wrong", "rowtitle"))
        wv.addWidget(label("Separate them with commas. Your apps and routines are known already.", "desc"))
        wv.addWidget(words)
        words.setAccessibleName("Names and words it gets wrong")
        return [card(row("Microphone", "", mic), row("Level", "Say something, the bar should move.", bar), test), note,
                card(LanguageList(self.store, f"Choose one or several and mix them as you like. Now automatic: {mine}, from Windows."),
                     row("OpenDive answers in", "On the screen and aloud.", self._combo("reply_language", [
                         ("", "The language I speak"), *sorted(LANGUAGES.items(), key=lambda x: x[1])])),
                     row("Replies", "Silent bubbles on the screen, spoken, or both.",
                         self._combo("reply_mode", [("bubbles", "Bubbles"), ("voice", "Voice"), ("both", "Both")]))),
                card(row("When I pause", "Choose Wait longer if OpenDive cuts you off.",
                         self._combo("speech_pause", [("short", "Answer sooner"), ("normal", "Normal"), ("long", "Wait longer")])),
                     row("Reduce noise and echo", "Uses the filters of Windows and turns a quiet microphone up.",
                         self._check("mic_cleanup")), box),
                card(row("Voice of OpenAI", "Used when replies are spoken in a conversation.", self._combo("voice", [(v, v.capitalize()) for v in VOICES])),
                     row("Connection", "Choose Backup if connecting fails, for example on a VPN or office network.",
                         self._combo("live_transport", [("auto", "Automatic"), ("websocket", "Backup")])),
                     row("Short acknowledgements", "A quick “on it” before longer tasks.", self._check("acknowledge_delegations")))]

    def _speed(self) -> list[QWidget]:
        return [card(row("Mode", "Default double-checks small targets. Fastest skips that.",
                         self._combo("speed", [("default", "Default"), ("fastest", "Fastest")])),
                     row("Start while I’m still talking", "“Open YouTube, and…” opens YouTube at once.", self._check("early_start")),
                     row("Instant commands", "Apps, sites, scrolling, keys and volume without asking the model.", self._check("fast_path"))),
                card(row("My mouse pointer", "While OpenDive works. It is back where you left it afterwards.",
                         self._combo("cursor_mode", [("snapback", "Hide it"), ("shared", "Show it")])),
                     row("Video encoder", "Graphics card is experimental; it falls back to the processor.",
                         self._combo("video_encoder", [("auto", "Processor"), ("hardware", "Graphics card")])))]

    def _help(self) -> list[QWidget]:
        from . import process

        out = QPlainTextEdit()
        out.setReadOnly(True)
        out.setMinimumHeight(240)
        out.hide()

        def check():
            import subprocess

            out.show()
            out.setPlainText("Checking…")
            go.setEnabled(False)

            def work():
                p = subprocess.run([sys.executable, "-m", "opendive", "doctor"], capture_output=True, timeout=90,
                                   stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                return (p.stdout + p.stderr).decode("utf-8", "replace")

            def done(r):
                go.setEnabled(True)
                out.setPlainText(str(r))
            in_background(self.bridge, work, done)
        go = button("Run check", check)
        return [card(row("Something not working?", "Checks the screen, mouse, microphone, shortcuts, your key and the connection.", go),
                     row("First-run setup", "", button("Run again", self.run_setup)),
                     row("Settings file", self.store.display_path,
                         button("Open", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.path))))),
                     row("Log file", str(process.log_path()),
                         button("Open", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(process.log_path())))))),
                out, label(f"OpenDive {__version__} · open source, GPL-3.0", "desc")]


class Window(QMainWindow):
    def __init__(self, store: Store | None = None, onboarding: bool = False, link: str = "", page: str = "home"):
        super().__init__()
        self.store, self.bridge = store or Store(), Bridge()
        self.link = self.home = None
        self._page, self._busy, self._quitting, self._named = page, False, False, False
        if link:
            from .link import WindowLink

            self.link = WindowLink(link, lambda m: self.bridge.call.emit(lambda: self.on_message(m)))
        self.setWindowTitle("OpenDive")
        ico = Path(__file__).with_name("opendive.ico")
        self.setWindowIcon(QIcon(str(ico)) if ico.exists() else QIcon(orb(64, 1.0)))
        self.closes_after_setup = onboarding
        self.setup = self.settings = None
        self.show_setup() if onboarding else self.show_settings()
        if self.link is not None:
            self.link.start()

    # -- the running app (only when it opened this window)
    def on_message(self, m: dict) -> None:
        if "state" in m and self.home is not None:
            self.home.set_state(m["state"])
            if self.settings is not None:
                self.settings.set_state(m["state"])
            busy = bool(m["state"].get("busy", self._busy))
            if busy and not self._busy:              # never cover, or be clicked by, the work OpenDive is doing
                self.step_aside()
            self._busy = busy
        if "log" in m and self.home is not None:
            self.home.add_line(m["log"])
        if "show" in m:
            self.come_forward(m["show"])
        if m.get("bye") or m.get("lost"):
            self._quitting = True
            self.close()

    def step_aside(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.showMinimized()

    def come_forward(self, page: str = "") -> None:
        if page and self.settings is not None:
            self.settings.open(page)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if sys.platform == "win32" and self.link is not None:
            from . import win32

            win32.exclude_from_capture(int(self.winId()))     # OpenDive looks at your windows, not at its own
        if sys.platform == "win32" and not self._named:
            from . import shortcuts

            self._named = True
            shortcuts.name_window(int(self.winId()))

    def restyle(self) -> None:
        theme.apply(QApplication.instance(), self.store.get("settings_theme"), QSS)
        if self.setup is not None:
            self.setup._update()

    def changeEvent(self, e) -> None:                         # Windows was switched to dark or light
        super().changeEvent(e)
        if e.type() == QEvent.Type.ActivationChange and self.store.get("settings_theme") == "system" \
                and theme.windows_is_dark() != theme.dark:
            self.restyle()

    def show_setup(self) -> None:
        self.setup = Onboarding(self.store, self.bridge)
        self.setup.done.connect(self._setup_done)
        self._stop_mic()
        self.settings = None
        self.setCentralWidget(self.setup)
        self.setMinimumSize(640, 600)
        self.resize(700, 640)

    def show_settings(self) -> None:
        if self.link is not None:
            from .home import Home

            old = self.home
            self.home = Home(self.link.do, self.step_aside)
            if old is not None:
                self.home.set_state(old.state)
        self.settings = Settings(self.store, self.bridge, self.show_setup, self.home)
        if self.home is not None:
            self.settings.set_state(self.home.state)
            self.settings.open(self._page)
        self.setup = None
        self.setCentralWidget(self.settings)
        self.setMinimumSize(700, 520)
        self.resize(820, 640)

    def _setup_done(self) -> None:
        self.close() if self.closes_after_setup else self.show_settings()

    def _stop_mic(self) -> None:
        for w in (self.setup, self.settings):
            if w is not None:
                w.mic.stop()

    def closeEvent(self, e) -> None:
        self._stop_mic()
        if self.link is not None and not self._quitting and not self.store.get("close_to_tray"):
            self._quitting = True
            self.link.do("quit")
        super().closeEvent(e)


def make_app(look: str = "system") -> QApplication:
    app = QApplication.instance() or QApplication(["OpenDive"])
    app.setStyle("Fusion")                         # same look on every Windows version
    for f in FONT_DIR.glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(f))
    font = QFont("Inter" if "Inter" in QFontDatabase.families() else "Segoe UI")
    font.setPixelSize(14)
    app.setFont(font)
    theme.apply(app, look, QSS)
    return app


def run_settings(onboarding: bool = False) -> int:
    from .link import ENV

    store = Store()
    app = make_app(store.get("settings_theme"))

    win = Window(store, onboarding=onboarding, link=os.environ.pop(ENV, "") if not onboarding else "",
                 page=os.environ.get("OPENDIVE_PAGE", "home"))
    win.show()
    win.raise_()
    win.activateWindow()
    return app.exec()


def render_previews(out_dir: str | Path, config: Path) -> list[Path]:
    """PNG of every screen, without a display (QT_QPA_PLATFORM=offscreen)."""
    app = make_app()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    made = []

    def snap(w: Window, name: str) -> None:
        for _ in range(5):
            app.processEvents()
        p = out / f"{name}.png"
        w.grab().save(str(p))
        made.append(p)
    w = Window(Store(config), onboarding=True)
    w.show()
    for i, s in enumerate(Onboarding.STEPS, 1):
        w.setup.show_step(s)
        snap(w, f"setup-{i}-{s}")
    w.show_settings()
    for i in range(w.settings.nav.count()):
        w.settings.nav.setCurrentRow(i)
        snap(w, f"settings-{w.settings.nav.item(i).text().lower()}")
    w.close()
    w = Window(Store(config), link="none|00")
    w.show()
    demo = {"status": "Paused", "active": False, "busy": False, "listen_key": "Ctrl+Shift+Space", "cost": "Session cost · $0.00"}
    w.on_message({"state": demo})
    snap(w, "home-1-ready")
    for i, (who, text) in enumerate((("you", "Open Spotify and play something relaxing"), ("opendive", "Playing “Peaceful Piano” 🎹"),
                                     ("you", "Where do I turn on dark mode?"), ("opendive", "Right here, under Colors.")), 1):
        w.on_message({"log": {"id": i, "who": who, "text": text}})
    w.on_message({"state": {"active": True, "status": "Listening", "cost": "Session cost · $0.04"}})
    snap(w, "home-2-listening")
    soon = dt.datetime.now().replace(microsecond=0) + dt.timedelta(minutes=20)
    w.on_message({"state": {
        "spent": [0.12, 3.4], "voice": "live", "notes": [{"id": "n", "text": "My sister is called Anna"}],
        "apps": [{"id": "todoist", "name": "Todoist", "tools": 28, "ask": True, "status": ""},
                 {"id": "notion", "name": "", "tools": 0, "ask": True, "status": "connecting"},
                 {"id": "home", "name": "Home Assistant", "tools": 21, "ask": False, "status": ""}],
        "routines": [{"id": "a", "name": "Start work", "steps": "open Outlook, open Slack and turn the volume to 30%", "at": "09:00", "days": "weekdays"},
                     {"id": "b", "name": "Movie time", "steps": "open Netflix full screen and mute notifications", "at": "", "days": ""}],
        "skills": [{"name": "Weekly report", "steps": 9}],
        "reminders": [{"id": "c", "text": "Check the oven", "at": soon.isoformat(), "run": False}]}})
    for page in ("what to say", "apps", "routines", "watch me", "cost", "privacy", "voice"):
        w.settings.open(page)
        snap(w, f"home-{page}")
    w._quitting = True
    w.close()
    return made
