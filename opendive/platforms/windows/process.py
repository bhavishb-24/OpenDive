"""Process-level things: log file, single instance, start at sign-in, restart. No UI here."""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from . import win32 as w

log = logging.getLogger("opendive.windows")

APP_ID = "OpenDive.OpenDive"
MAIN_TITLE = "OpenDiveMain"                    # title of the hidden main window (see overlay.UiLoop)
WM_SHOW = w.WM_APP + 2                         # posted by a second launch: "wake up and listen"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RESTART_ENV = "OPENDIVE_RESTARTED"
_mutex = None


def log_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "OpenDive" / "opendive.log"


def prepare_process() -> None:
    """Called before anything is printed. Under pythonw there is no console: log to a file instead."""
    if sys.stdout is None or sys.stderr is None:
        p = log_path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists() and p.stat().st_size > 2_000_000:
                os.replace(p, p.with_suffix(".old.log"))
            fh = open(p, "a", encoding="utf-8", errors="replace", buffering=1)
        except OSError:                          # e.g. the settings window has the file open
            fh = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or fh
        sys.stderr = sys.stderr or fh
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")     # emoji in a cp1252 console would raise
        except (AttributeError, ValueError):
            pass
    if w.IS_WINDOWS:
        w.set_dpi_awareness()
        try:
            w.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(APP_ID))
        except (AttributeError, OSError):
            pass


def error_box(text: str) -> None:
    w.user32.MessageBoxW(None, text, "OpenDive", 0x10 | 0x10000)


# ---- one OpenDive per user session

def acquire_single_instance() -> bool:
    """False if OpenDive already runs (it has been asked to show itself then)."""
    global _mutex
    deadline = time.monotonic() + (12 if os.environ.pop(RESTART_ENV, "") else 0)
    while True:
        h = w.kernel32.CreateMutexW(None, False, "Local\\OpenDive")
        if ctypes.get_last_error() != w.ERROR_ALREADY_EXISTS:
            _mutex = h
            return True
        w.kernel32.CloseHandle(h)
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    from .overlay import CLASS_NAME

    hwnd = w.user32.FindWindowExW(None, None, CLASS_NAME, MAIN_TITLE)
    if hwnd:
        w.user32.PostMessageW(hwnd, WM_SHOW, 0, 0)
    else:                                        # still in the first-run setup: show that window
        hwnd = w.user32.FindWindowExW(None, None, None, "OpenDive")
        if hwnd:
            w.bring_to_front(hwnd)
    return False


def release_single_instance() -> None:
    global _mutex
    if _mutex:
        w.kernel32.CloseHandle(_mutex)
        _mutex = None


# ---- commands

def pythonw() -> str:
    """The interpreter without a console window, next to the running one."""
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def spawn(*args: str, env: dict | None = None, wait: bool = False) -> subprocess.Popen:
    """Start `opendive <args>` as its own process, without a console window."""
    cmd = [pythonw(), "-m", "opendive", *args]
    return subprocess.Popen(cmd, env={**os.environ, **(env or {})}, creationflags=0x08000000 | (0 if wait else 0x00000200),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def restart(env: dict | None = None) -> None:
    release_single_instance()
    spawn(env={RESTART_ENV: "1", **(env or {})})


def exit_now() -> None:
    """Quit was clicked before there is anything to shut down."""
    os._exit(0)


# ---- start at sign-in (per user, no administrator rights)

def autostart_command() -> str:
    return subprocess.list2cmdline([pythonw(), "-m", "opendive", "--background"])


def get_autostart() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return bool(winreg.QueryValueEx(k, "OpenDive")[0])
    except (ImportError, OSError):
        return False


def set_autostart(on: bool) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "OpenDive", 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, "OpenDive")
            except FileNotFoundError:
                pass
