"""Things OpenDive can do directly instead of clicking: windows, clipboard, documents, web pages, PowerShell, speech."""
from __future__ import annotations

import base64
import ctypes
import html
import ipaddress
import logging
import os
import re
import socket
import subprocess
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from . import privacy
from . import win32 as w

log = logging.getLogger("opendive.windows.desktop")

MAX_TEXT = 20000                                  # characters per answer to the model
MAX_FILE = 40_000_000
MAX_COMMAND = 400                                 # what still fits on the screen when the user is asked


# --------------------------------------------------------------------------- windows

def list_windows() -> str:
    out = []
    for h in w.top_windows():
        if not privacy.is_private(h):
            out.append(f"{w.window_text(h)[:90]} [{w.process_exe(w.window_pid(h))}]")
    return "\n".join(out) or "no windows are open"


def window_action(name: str, action: str) -> str:
    want = name.lower().strip()
    found = [h for h in w.top_windows() if want and not privacy.is_private(h)
             and (want in w.window_text(h).lower() or want == w.process_exe(w.window_pid(h)))]
    if not found:
        return "error: no such window"
    h = found[0]
    if action == "close":
        w.user32.PostMessageW(h, 0x10, 0, 0)       # WM_CLOSE: the program can still ask whether to save
    elif action in ("minimize", "maximize"):
        w.user32.ShowWindow(h, 6 if action == "minimize" else 3)
    elif action in ("left", "right"):
        a = w.work_area(h)
        w.user32.ShowWindow(h, 9)
        half = a[2] // 2
        w.user32.SetWindowPos(h, None, a[0] + (half if action == "right" else 0), a[1], half, a[3], 0x14)
        w.bring_to_front(h)
    else:
        w.bring_to_front(h)
    return "ok"


# --------------------------------------------------------------------------- clipboard

def get_clipboard() -> str:
    u, k = w.user32, w.kernel32
    if u.IsClipboardFormatAvailable(u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")):
        return "error: the clipboard holds something a password manager marked as private"
    if not u.OpenClipboard(None):
        return "error: another app is using the clipboard"
    try:
        h = u.GetClipboardData(13)                 # CF_UNICODETEXT
        p = k.GlobalLock(h) if h else None
        if not p:
            return "(no text in the clipboard)"
        try:
            return ctypes.wstring_at(p)[:MAX_TEXT]
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


def set_clipboard(text: str) -> str:
    u, k = w.user32, w.kernel32
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le", "surrogatepass") + b"\0\0"
    h = k.GlobalAlloc(2, len(data))
    p = k.GlobalLock(h) if h else None
    if not p:
        return "error: no memory"
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(h)
    if not u.OpenClipboard(None):
        k.GlobalFree(h)
        return "error: another app is using the clipboard"
    try:
        u.EmptyClipboard()
        if not u.SetClipboardData(13, h):          # on success the memory belongs to Windows
            k.GlobalFree(h)
            return "error: Windows refused the text"
    finally:
        u.CloseClipboard()
    return "ok"


# --------------------------------------------------------------------------- documents

TEXT_TYPES = {".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".html", ".htm", ".srt", ".rtf", ".ics", ".yaml", ".yml", ".ini"}
SECRET_FOLDERS = {"appdata", ".ssh", ".aws", ".gnupg", ".kube", ".azure", ".docker", "opendive"}


def _may_read(path: str) -> str:
    if path.startswith(("\\\\", "//")) or not os.path.isabs(path) or ":" in path[2:]:
        return "only files on this PC can be read, with their full path"
    p = Path(os.path.realpath(path))
    if not p.is_file():
        return "there is no such file"
    if {x.lower() for x in p.parts[:-1]} & SECRET_FOLDERS or p.name.startswith("."):
        return "that folder holds settings and passwords; OpenDive does not read it"
    if p.stat().st_size > MAX_FILE:
        return "the file is too large"
    return ""


def _xml(z: zipfile.ZipFile, name: str):
    if z.getinfo(name).file_size > 100_000_000:
        raise ValueError("the file is too large")
    return ElementTree.fromstring(z.read(name))


def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1]


def _paragraphs(root) -> str:
    out = []
    for p in root.iter():
        if _tag(p) == "p":
            out.append("".join(t.text or "" if _tag(t) == "t" else "\t" if _tag(t) == "tab" else "" for t in p.iter()))
    return "\n".join(out)


def _sheets(z: zipfile.ZipFile) -> str:
    names, shared = z.namelist(), []
    if "xl/sharedStrings.xml" in names:
        for si in _xml(z, "xl/sharedStrings.xml"):
            shared.append("".join(t.text or "" for t in si.iter() if _tag(t) == "t"))
    titles = [s.get("name") for s in _xml(z, "xl/workbook.xml").iter() if _tag(s) == "sheet"]
    out, size = [], 0
    files = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
    for i, n in enumerate(files):
        out.append(f"# {titles[i] if i < len(titles) else n}")
        for r in _xml(z, n).iter():
            if _tag(r) != "row":
                continue
            cells = []
            for c in r:
                v = next((x.text or "" for x in c.iter() if _tag(x) == "v"), None)
                if c.get("t") == "s" and v:
                    v = shared[int(v)]
                elif v is None:
                    v = "".join(x.text or "" for x in c.iter() if _tag(x) == "t")
                if v:
                    cells.append(f"{c.get('r', '')}={v}")
            if cells:
                out.append(" | ".join(cells))
                size += len(out[-1])
            if size > 400_000:
                return "\n".join(out)
    return "\n".join(out)


def document_text(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        r, out = PdfReader(path), []
        for i, page in enumerate(r.pages[:300], 1):
            out.append(f"[page {i} of {len(r.pages)}]\n{page.extract_text() or ''}")
        text = "\n".join(out)
        return text if re.sub(r"\[page \d+ of \d+\]|\s", "", text) else "(this PDF only holds pictures of text: open it and look at the screen)"
    if ext in (".docx", ".pptx", ".xlsx"):
        with zipfile.ZipFile(path) as z:
            if ext == ".docx":
                return _paragraphs(_xml(z, "word/document.xml"))
            if ext == ".xlsx":
                return _sheets(z)
            slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
            return "\n".join(f"[slide {i}]\n{_paragraphs(_xml(z, n))}" for i, n in enumerate(slides, 1))
    if ext not in TEXT_TYPES:
        raise ValueError("this kind of file cannot be read directly; open it and look at the screen")
    raw = Path(path).read_bytes()
    enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return raw.decode(enc)
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def read_file(path: str, start: int = 0) -> str:
    why = _may_read(path)
    if why:
        return f"error: {why}"
    try:
        text = document_text(os.path.realpath(path))
    except Exception as e:
        return f"error: {str(e)[:150] or type(e).__name__}"
    return cut(text, start)


def cut(text: str, start: int = 0) -> str:
    start = max(0, int(start or 0))
    part = text[start:start + MAX_TEXT]
    left = len(text) - start - len(part)
    return (part or "(empty)") + (f"\n[{left} more characters: read on with start={start + len(part)}]" if left > 0 else "")


def docx(text: str) -> dict[str, str]:
    """A plain Word document: '# ' and '## ' become headings, '- ' bullets."""
    body = []
    for line in text.replace("\r", "").split("\n"):
        m = re.match(r"(#{1,3}) +(.*)", line)
        size, line = (0, line) if not m else ({1: 36, 2: 30, 3: 26}[len(m[1])], m[2])
        line = re.sub(r"^[-*] +", "•  ", line)
        line = "".join(c for c in line if c >= " " or c == "\t")
        rpr = f'<w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr>' if size else ""
        body.append(f'<w:p><w:r>{rpr}<w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>')
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    ns = "http://schemas.openxmlformats.org/"
    return {
        "[Content_Types].xml": f'{head}<Types xmlns="{ns}package/2006/content-types"><Default Extension="rels" ContentType="'
                               'application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" '
                               'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": f'{head}<Relationships xmlns="{ns}package/2006/relationships"><Relationship Id="rId1" Type="'
                       f'{ns}officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'{head}<w:document xmlns:w="{ns}wordprocessingml/2006/main"><w:body>{"".join(body)}</w:body></w:document>'}


def write_file(name: str, text: str, folder: str = "Documents", home: Path | None = None) -> str:
    """Always a new file: nothing of the user's is overwritten."""
    base = (home or Path.home()) / (folder if folder in ("Desktop", "Documents", "Downloads") else "Documents")
    clean = " ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name).split()).strip(" .")[:100]
    stem, ext = os.path.splitext(clean)
    stem = stem.strip(" .")
    if ext.lower() not in (".txt", ".md", ".csv", ".docx", ".html", ".json", ".ics", ".srt"):
        stem, ext = clean, ".docx"
    if not stem or re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem):
        return "error: that is not a usable file name"
    base.mkdir(parents=True, exist_ok=True)
    for i in range(1, 100):
        p = base / (f"{stem}{ext}" if i == 1 else f"{stem} ({i}){ext}")
        try:
            with open(p, "xb") as f:
                if ext.lower() == ".docx":
                    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                        for part, xml in docx(text).items():
                            z.writestr(part, xml)
                else:                              # Excel needs the mark at the start to read accents in a .csv
                    f.write(text.encode("utf-8-sig" if ext.lower() == ".csv" else "utf-8"))
            return f"saved as {p}"
        except FileExistsError:
            continue
    return "error: that name is taken"


# --------------------------------------------------------------------------- web pages

class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template", "iframe"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section", "article", "table", "ul", "ol", "pre"}

    def __init__(self):
        super().__init__()
        self.out, self.skip, self.title, self._in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        self._in_title = tag == "title"
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        self._in_title = False
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def html_text(page: str) -> str:
    p = _Text()
    p.feed(page)
    text = re.sub(r"[ \t\xa0]+", " ", "".join(p.out))
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    return f"{html.unescape(p.title).strip()}\n\n{text}".strip()


def public_host(host: str) -> bool:
    """Not this PC and not a device in the home or office network."""
    try:
        return all(ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in socket.getaddrinfo(host, None))
    except (OSError, ValueError):
        return False


def read_webpage(url: str, start: int = 0, get=None) -> str:
    import httpx

    url = url if re.match(r"https?://", url, re.I) else "https://" + url
    try:
        with httpx.Client(timeout=15, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) OpenDive"}, transport=get) as c:
            for _ in range(6):
                u = urlsplit(url)
                if u.scheme not in ("http", "https") or not u.hostname or u.username or not public_host(u.hostname):
                    return "error: only public web addresses can be read"
                with c.stream("GET", url) as r:
                    if r.is_redirect:
                        url = urljoin(url, r.headers.get("location", ""))
                        continue
                    if r.status_code >= 400:
                        return f"error: the page answered {r.status_code}; open it in the browser instead"
                    kind = r.headers.get("content-type", "")
                    if not re.search(r"html|text|json|xml", kind):
                        return f"error: that is not a page but {kind[:60] or 'a file'}"
                    raw = b""
                    for part in r.iter_bytes():
                        raw += part
                        if len(raw) > 3_000_000:
                            break
                    text = raw.decode(r.encoding or "utf-8", "replace")
                    return cut(html_text(text) if "html" in kind else text, start)
    except Exception as e:
        return f"error: the page cannot be read ({type(e).__name__}); open it in the browser instead"
    return "error: too many redirects"


# --------------------------------------------------------------------------- PowerShell

def check_command(command: str) -> str:
    """'' if it can be shown to the user exactly as it will run, else why not."""
    if not command.strip():
        return "empty command"
    if len(command) > MAX_COMMAND:
        return f"too long to show the user: at most {MAX_COMMAND} characters, split it up"
    if any(c not in "\n\t" and unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" for c in command):
        return "it contains invisible characters"
    return ""


QUESTION = "OpenDive wants to run a command"


def ask_command(command: str, purpose: str = "", timeout: float = 90) -> bool:
    """A real Windows dialog with the whole command, line by line. Blocks. 'No' is the default, also after the timeout."""
    import threading

    timer = threading.Timer(timeout, close_question)
    timer.daemon = True
    timer.start()
    try:
        text = (f"{purpose}\n\n" if purpose else "") + f"{command}\n\nRun this command?"
        # yes/no, warning sign, "No" preselected, in front of everything
        return w.user32.MessageBoxW(None, text, QUESTION, 0x4 | 0x30 | 0x100 | 0x40000 | 0x10000) == 6
    finally:
        timer.cancel()


def close_question() -> None:
    """Answers the open question with no (stopped, or nobody there)."""
    h = w.user32.FindWindowExW(None, None, "#32770", QUESTION)
    if h and w.window_pid(h) == os.getpid():
        w.user32.PostMessageW(h, 0x111, 7, 0)         # WM_COMMAND, IDNO


def run_command(command: str, timeout: float = 60) -> str:
    script = "$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;\n" + command
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD|OPENDIVE", k, re.I)}
    try:
        r = subprocess.run([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(script.encode("utf-16-le")).decode()],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                           cwd=Path.home(), env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return f"error: stopped after {timeout:.0f} seconds"
    except OSError as e:
        return f"error: PowerShell did not start ({e})"
    out = r.stdout.decode("utf-8", "replace").strip()
    return (f"error (exit code {r.returncode}): " if r.returncode else "") + cut(out or "ok")


# --------------------------------------------------------------------------- speech

_voice = None


def speak(text: str) -> None:
    """The voice that comes with Windows: free. Call from one thread only."""
    global _voice
    import comtypes.client

    if _voice is None:
        w.com_init()
        _voice = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
    _voice.Speak(re.sub(r"[^\w\s.,;:!?'’\"()%$€£/+-]", "", text)[:600], 1 | 2)      # don't wait, stop the last sentence
