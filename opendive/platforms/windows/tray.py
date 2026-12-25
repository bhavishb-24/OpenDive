"""Notification-area icon and the native popup menu (tray icon, right-click on the pill)."""
from __future__ import annotations

import ctypes
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import win32 as w

log = logging.getLogger("opendive.windows.tray")

WM_TRAY = w.WM_APP + 1


@dataclass
class Item:
    label: str = ""                            # "" = separator
    action: Callable[[], object] | None = None   # None = greyed-out heading
    checked: bool = False
    radio: bool = False


def menu_items(backend, open_text: Callable, calibrate: Callable, settings: Callable, quit_: Callable,
               hotkeys: dict[str, str], show: Callable | None = None) -> list[Item]:
    """The same menu as on Linux: action model, speed, start/stop, type, calibrate, settings, quit."""
    from ...config import model_info, model_label

    from .providers import LABELS

    who = getattr(backend, "provider", "openai")
    out = [Item("Open OpenDive", show), Item()] if show is not None else []
    out += [Item("Action model" + (f" ({LABELS.get(who, who)})" if who != "openai" else ""))]
    for m in backend.model_list():
        info = model_info(m)
        out.append(Item(f"{info.label}  ({m})" if info else m, lambda m=m: backend.set_model(m),
                        m == backend.active_model(), True))
    out += [Item(), Item("Speed")]
    for sp, label in (("default", "Default (most accurate)"), ("fastest", "Fastest")):
        out.append(Item(label, lambda sp=sp: backend.set_speed(sp), sp == backend.cfg.speed, True))
    out.append(Item())

    def key(name):
        return f"\t{hotkeys[name]}" if hotkeys.get(name) else ""
    out.append(Item(("Stop listening" if backend.active else "Start listening") + key("listen"), backend.toggle_session))
    out.append(Item("Type a request…" + key("text"), open_text))
    if not getattr(backend, "other", False):                 # those click on known elements: nothing to calibrate
        out.append(Item(f"Calibrate clicks for {model_label(backend.active_model())}", calibrate))
    out.append(Item("Settings…", settings))
    out += [Item(), Item("Quit OpenDive", quit_)]
    return out


def popup(loop, items: list[Item], at: tuple[int, int] | None = None) -> None:
    """Show the menu at the pointer and run the chosen action (after the menu has closed)."""
    x, y = at or w.cursor_pos()
    menu = w.user32.CreatePopupMenu()
    for i, it in enumerate(items, 1):
        flags = w.MF_SEPARATOR if not it.label else w.MF_STRING
        if it.label and it.action is None:
            flags |= w.MF_GRAYED
        flags |= (w.MF_CHECKED if it.checked else 0) | (w.MFT_RADIOCHECK if it.radio else 0)
        w.user32.AppendMenuW(menu, flags, i, it.label.replace("&", "&&") or None)
    w.user32.SetForegroundWindow(loop.hwnd)              # or the menu would not close on a click outside
    loop.nested(True)
    try:
        cmd = w.user32.TrackPopupMenu(menu, w.TPM_RETURNCMD | w.TPM_RIGHTBUTTON | w.TPM_NONOTIFY, x, y, 0, loop.hwnd, None)
    finally:
        loop.nested(False)
        w.user32.PostMessageW(loop.hwnd, w.WM_NULL, 0, 0)
        w.user32.DestroyMenu(menu)
    if 1 <= cmd <= len(items) and items[cmd - 1].action is not None:
        loop.post(items[cmd - 1].action)


class TrayIcon:
    def __init__(self, loop, icon: Path | None, on_click: Callable[[], None], on_menu: Callable[[], None]):
        self.loop, self.on_click, self.on_menu = loop, on_click, on_menu
        self.hicon = None
        if icon is not None:
            n = w.user32.GetSystemMetrics(49)                    # SM_CXSMICON: the drawing made for this size, not a shrunk one
            self.hicon = w.user32.LoadImageW(None, str(icon), w.IMAGE_ICON, n, n, w.LR_LOADFROMFILE)
        if not self.hicon:
            self.hicon = w.user32.LoadIconW(None, w.IDI_APPLICATION)
        self.tip = "OpenDive"
        loop.listeners[WM_TRAY] = self._event
        loop.listeners[w.user32.RegisterWindowMessageW("TaskbarCreated")] = self._explorer_restarted
        self.shown = self._notify(w.NIM_ADD)

    def _notify(self, op: int) -> bool:
        d = w.NOTIFYICONDATAW(cbSize=ctypes.sizeof(w.NOTIFYICONDATAW), hWnd=self.loop.hwnd, uID=1,
                              uFlags=w.NIF_MESSAGE | w.NIF_ICON | w.NIF_TIP, uCallbackMessage=WM_TRAY, hIcon=self.hicon)
        d.szTip = self.tip[:127]
        return bool(w.shell32.Shell_NotifyIconW(op, ctypes.byref(d)))

    def notify(self, title: str, text: str) -> bool:
        """A Windows notification (it also stays in the notification centre)."""
        d = w.NOTIFYICONDATAW(cbSize=ctypes.sizeof(w.NOTIFYICONDATAW), hWnd=self.loop.hwnd, uID=1, uFlags=w.NIF_INFO)
        d.szInfoTitle, d.szInfo = title[:63], text[:255]
        return bool(w.shell32.Shell_NotifyIconW(w.NIM_MODIFY, ctypes.byref(d)))

    def set_tip(self, tip: str) -> None:
        if tip != self.tip:
            self.tip = tip
            self._notify(w.NIM_MODIFY)

    def _explorer_restarted(self, _wp, _lp):
        self.shown = self._notify(w.NIM_ADD)
        return 0

    def _event(self, _wp, lp):
        ev = lp & 0xFFFF
        if ev == w.WM_LBUTTONUP:
            self.loop.post(self.on_click)
        elif ev in (w.WM_RBUTTONUP, w.WM_CONTEXTMENU):
            self.loop.post(self.on_menu)
        return 0

    def remove(self) -> None:
        self._notify(w.NIM_DELETE)
