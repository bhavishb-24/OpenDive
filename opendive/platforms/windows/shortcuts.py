"""The shortcuts on the desktop, in the Start menu and on the taskbar, and their icon.

    python -m opendive.platforms.windows.shortcuts        adds them (install.ps1)

The icon is kept outside the program folder, so it survives when that folder is moved. Its name changes with its
content, because Windows remembers icons by file name and would go on showing the old one."""
from __future__ import annotations

import ctypes
import functools
import hashlib
import logging
import os
import sys
from ctypes import wintypes as wt
from pathlib import Path

from . import process
from . import win32 as w

log = logging.getLogger("opendive.windows.shortcuts")

ARGS = "-m opendive"
PROGRAMS, DESKTOP = 0x02, 0x10                                    # CSIDL
APP_MODEL = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"              # property set of the taskbar identity
RELAUNCH_COMMAND, RELAUNCH_ICON, RELAUNCH_NAME, MODEL_ID = 2, 3, 4, 5


def icon_file() -> Path:
    src = Path(__file__).with_name("opendive.ico")
    try:
        data = src.read_bytes()
        folder = process.log_path().parent
        dst = folder / f"OpenDive-{hashlib.sha256(data).hexdigest()[:8]}.ico"
        if not dst.exists() or dst.stat().st_size != len(data):
            folder.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
    except OSError as e:
        log.warning("icon: %s", e)
        return src
    for old in folder.glob("OpenDive-????????.ico"):
        if old != dst:
            old.unlink(missing_ok=True)
    return dst


def _folder(csidl: int) -> Path | None:
    buf = ctypes.create_unicode_buffer(260)
    f = w.shell32.SHGetFolderPathW
    f.argtypes = [wt.HWND, ctypes.c_int, wt.HANDLE, wt.DWORD, wt.LPWSTR]
    return Path(buf.value) if f(None, csidl, None, 0, buf) == 0 and buf.value else None


def places() -> list[Path]:
    return [d / "OpenDive.lnk" for d in (_folder(PROGRAMS), _folder(DESKTOP)) if d]


def pinned() -> list[Path]:
    d = Path(os.environ.get("APPDATA") or ".") / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
    return sorted(d.glob("*.lnk"))


# --------------------------------------------------------------------------- Windows interfaces

@functools.cache
def _store_type():
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class PropertyKey(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]

    class PropVariant(ctypes.Structure):
        _fields_ = [("vt", wt.USHORT), ("r1", wt.USHORT), ("r2", wt.USHORT), ("r3", wt.USHORT), ("text", wt.LPWSTR),
                    ("more", ctypes.c_void_p)]

    class IPropertyStore(IUnknown):
        _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
        _methods_ = [COMMETHOD([], HRESULT, "GetCount", (["out"], ctypes.POINTER(wt.DWORD), "n")),
                     COMMETHOD([], HRESULT, "GetAt", (["in"], wt.DWORD, "i"), (["out"], ctypes.POINTER(PropertyKey), "key")),
                     COMMETHOD([], HRESULT, "GetValue", (["in"], ctypes.POINTER(PropertyKey), "key"),
                               (["in"], ctypes.POINTER(PropVariant), "value")),
                     COMMETHOD([], HRESULT, "SetValue", (["in"], ctypes.POINTER(PropertyKey), "key"),
                               (["in"], ctypes.POINTER(PropVariant), "value")),
                     COMMETHOD([], HRESULT, "Commit")]
    return IPropertyStore, PropertyKey, PropVariant


def _set(store, pid: int, text: str) -> None:
    from comtypes import GUID

    _, Key, Value = _store_type()
    store.SetValue(Key(GUID(APP_MODEL), pid), Value(vt=31, text=text))          # VT_LPWSTR


def _get(store, pid: int) -> str:
    from comtypes import GUID

    _, Key, Value = _store_type()
    v = Value()
    store.GetValue(Key(GUID(APP_MODEL), pid), v)
    text = v.text if v.vt == 31 else ""
    ctypes.windll.ole32.PropVariantClear(ctypes.byref(v))
    return text or ""


class Link:
    """One .lnk file."""

    def __init__(self, path: Path):
        from comtypes import client
        from comtypes.persist import IPersistFile
        from comtypes.shelllink import ShellLink

        w.com_init()
        self.path = path
        self.link = client.CreateObject(ShellLink)
        self.file = self.link.QueryInterface(IPersistFile)
        if path.exists():
            self.file.Load(str(path), 0)

    @property
    def store(self):
        return self.link.QueryInterface(_store_type()[0])

    def read(self) -> dict:
        icon, index = self.link.GetIconLocation()
        try:
            model = _get(self.store, MODEL_ID)
        except Exception:                                        # cannot be read: do not write it again at every start
            model = process.APP_ID
        return {"target": self.link.GetPath(0), "args": self.link.GetArguments(), "folder": self.link.GetWorkingDirectory(),
                "icon": icon, "index": index, "id": model}

    def write(self, target: str, folder: str, icon: str) -> None:
        self.link.SetPath(target)
        self.link.SetArguments(ARGS)
        self.link.SetWorkingDirectory(folder)
        self.link.SetIconLocation(icon, 0)
        self.link.SetDescription("Your computer, by voice")
        try:
            store = self.store
            _set(store, MODEL_ID, process.APP_ID)                # one icon on the taskbar, and it can be pinned
            store.Commit()
        except Exception as e:                                   # the shortcut itself matters more
            log.info("shortcut identity: %s", e)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file.Save(str(self.path), True)


# --------------------------------------------------------------------------- what the app and the installer use

def refresh(create: bool = False) -> int:
    """Repairs the shortcuts that are there; create=True (installer) adds missing ones and points all to this copy.
    Returns how many were written."""
    icon, target = str(icon_file()), process.pythonw()
    folder = str(Path(__file__).resolve().parents[3])
    done = 0
    for path in [*places(), *pinned()]:
        try:
            new = not path.exists()
            if new and not create:
                continue                                         # deleted on purpose
            link = Link(path)
            now = {} if new else link.read()
            if not new and path not in places() and not now["args"].startswith(ARGS):
                continue                                         # another program on the taskbar
            keep = not new and not create and Path(now["target"]).exists()
            t, f = (now["target"], now["folder"]) if keep else (target, folder)
            if now == {"target": t, "args": ARGS, "folder": f, "icon": icon, "index": 0, "id": process.APP_ID}:
                continue
            link.write(t, f, icon)
            done += 1
            w.shell32.SHChangeNotify(0x00002000, 0x0005, ctypes.c_wchar_p(str(path)), None)        # UPDATEITEM, PATHW
        except Exception as e:                                   # a locked or odd shortcut must not stop anything
            if create and path in places():
                raise
            log.warning("shortcut %s: %s", path.name, e)
    if done:
        w.shell32.SHChangeNotify(0x08000000, 0, None, None)      # ASSOCCHANGED: draw all icons again
    return done


def name_window(hwnd: int) -> None:
    """What "Pin to taskbar" on the open window should start: OpenDive, not Python."""
    try:
        w.com_init()
        store_type = _store_type()[0]
        store = ctypes.POINTER(store_type)()
        f = w.shell32.SHGetPropertyStoreForWindow
        f.argtypes, f.restype = [wt.HWND, ctypes.c_void_p, ctypes.c_void_p], ctypes.c_long
        if f(hwnd, ctypes.byref(store_type._iid_), ctypes.byref(store)) != 0:
            return
        _set(store, RELAUNCH_COMMAND, f'"{process.pythonw()}" {ARGS}')
        _set(store, RELAUNCH_NAME, "OpenDive")
        _set(store, RELAUNCH_ICON, f"{icon_file()},0")
        _set(store, MODEL_ID, process.APP_ID)
    except Exception as e:
        log.info("window identity: %s", e)


if __name__ == "__main__":
    print(f"    {refresh(create=True)} shortcuts")
    sys.exit(0)
