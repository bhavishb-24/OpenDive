"""Finding and opening the user's files without the mouse."""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("opendive.windows.files")

SKIP = {"node_modules", ".git", ".venv", "venv", "__pycache__", "appdata", "$recycle.bin"}
# opening one of these runs a program; that stays a matter of clicks the user can see
PROGRAMS = {".exe", ".com", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi", ".msp", ".scr",
            ".pif", ".hta", ".cpl", ".lnk", ".url", ".reg", ".jar", ".py", ".pyw", ".appref-ms", ".application", ".chm",
            ".msc", ".appx", ".msix", ".appinstaller", ".scf", ".inf", ".settingcontent-ms", ".library-ms", ".search-ms",
            ".iso", ".img", ".vhd", ".vhdx", ".diagcab", ".gadget", ".psm1", ".ws", ".sct", ".website"}


def folders(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    names = ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"]
    roots = [home, *sorted(p for p in home.glob("OneDrive*") if p.is_dir())]
    return [r / n for r in roots for n in names if (r / n).is_dir()] + roots[1:]


def words(query: str) -> list[str]:
    return [x for x in re.split(r"[^\w]+", query.lower()) if x]


def walk(query: str, roots: list[Path], budget_s: float = 3.0) -> list[str]:
    want, out, end, seen = words(query), [], time.monotonic() + budget_s, set()
    for root in roots:
        for folder, dirs, files in os.walk(root):
            if folder in seen:
                dirs[:] = []
                continue
            seen.add(folder)
            dirs[:] = [d for d in dirs if d.lower() not in SKIP and not d.startswith(".")]
            out += [os.path.join(folder, n) for n in files + dirs if all(x in n.lower() for x in want)]
            if time.monotonic() > end or len(out) > 500:
                return out
    return out


def index_sql(query: str, home: str) -> str:
    """Windows Search query. words() leaves only letters, digits and _, so nothing can break out of the quotes."""
    like = " AND ".join(f"System.FileName LIKE '%{x.replace('_', '[_]')}%'" for x in words(query))
    scope = home.replace("'", "''").replace("\\", "/")
    return (f"SELECT TOP 60 System.ItemPathDisplay FROM SystemIndex WHERE SCOPE='file:{scope}' AND {like} "
            "ORDER BY System.DateModified DESC")


def indexed(query: str, home: Path) -> list[str]:
    """The index Windows keeps anyway: instant, and covers the whole profile."""
    import comtypes.client

    from . import win32 as w

    w.com_init()
    rs = comtypes.client.CreateObject("ADODB.Recordset", dynamic=True)
    rs.Open(index_sql(query, str(home)), "Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
    out = []
    while not rs.EOF and len(out) < 60:
        out.append(str(rs.Fields.Item(0).Value))
        rs.MoveNext()
    rs.Close()
    return out


def find(query: str, limit: int = 15, home: Path | None = None) -> list[dict]:
    """Newest first. Blocking (up to about 3 s)."""
    if not words(query):
        return []
    home = home or Path.home()
    hits: list[str] = []
    if os.name == "nt":
        try:
            hits = indexed(query, home)
        except Exception as e:
            log.info("Windows Search not used: %s", str(e)[:120])
    hits += walk(query, folders(home))
    out = []
    for p in dict.fromkeys(os.path.normpath(h) for h in hits):
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append({"path": p, "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                    "folder": os.path.isdir(p), "_t": st.st_mtime})
    out.sort(key=lambda x: -x.pop("_t"))
    return out[:limit]


def check_open(path: str) -> str:
    """'' when the path may be opened, else why not."""
    if path.startswith(("\\\\", "//")) or not os.path.isabs(path):
        return "only files on this PC can be opened, with their full path"
    if ":" in path[2:]:
        return "that is not a normal file"
    if not os.path.exists(path):
        return "there is no such file"
    if not os.path.isdir(path) and os.path.splitext(path.rstrip(". "))[1].lower() in PROGRAMS:
        return "that is a program, not a document; open it on the screen if the user asked for exactly this program"
    return ""
