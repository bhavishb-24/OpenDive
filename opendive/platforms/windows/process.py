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
VERSION = 10                                   # goes up with every download; shown in the window
VERSION_PROP = "OpenDiveVersion"               # on the hidden main window; versions before 5 have none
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

def main_window():
    from .overlay import CLASS_NAME

    return w.user32.FindWindowExW(None, None, CLASS_NAME, MAIN_TITLE)


def replace_old(hwnd) -> bool:
    """An older OpenDive is running, maybe from another folder. It would answer instead of this one: end it."""
    pid = w.window_pid(hwnd)
    if not pid or pid == os.getpid():
        return False
    h = w.kernel32.OpenProcess(0x1, False, pid)               # PROCESS_TERMINATE
    if not h:
        error_box("An older OpenDive is still running and cannot be closed. Please end it in the Task Manager, then start "
                  "OpenDive again.")
        return True
    log.info("ending the older OpenDive (process %s)", pid)
    w.kernel32.TerminateProcess(h, 0)
    w.kernel32.CloseHandle(h)
    return True


def acquire_single_instance() -> bool:
    """False if OpenDive already runs (it has been asked to show itself then)."""
    global _mutex
    replaced = False
    deadline = time.monotonic() + (12 if os.environ.pop(RESTART_ENV, "") else 0)
    while True:
        h = w.kernel32.CreateMutexW(None, False, "Local\\OpenDive")
        if ctypes.get_last_error() != w.ERROR_ALREADY_EXISTS:
            _mutex = h
            return True
        w.kernel32.CloseHandle(h)
        hwnd = main_window()
        if hwnd and (w.user32.GetPropW(hwnd, VERSION_PROP) or 0) < VERSION and not replaced:
            replaced = replace_old(hwnd)
            deadline = time.monotonic() + 8
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    hwnd = main_window()
    if hwnd and replaced and (w.user32.GetPropW(hwnd, VERSION_PROP) or 0) < VERSION:
        return False                             # could not be ended, the user has been told; it would only start listening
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
    try:                                         # what a window says when it cannot start must not get lost
        out = open(log_path().with_name("window.log"), "wb") if args[:1] == ("settings",) else subprocess.DEVNULL
    except OSError:
        out = subprocess.DEVNULL
    try:
        return subprocess.Popen(cmd, env={**os.environ, **(env or {})},
                                creationflags=0x08000000 | (0 if wait else 0x00000200),
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True)
    finally:
        if out is not subprocess.DEVNULL:
            out.close()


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


def adopt_autostart() -> None:
    """Start with Windows is on, but would start an older copy in another folder: point it here."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            now = winreg.QueryValueEx(k, "OpenDive")[0]
        if now.lower() != autostart_command().lower():
            set_autostart(True)
    except (ImportError, OSError):
        pass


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
