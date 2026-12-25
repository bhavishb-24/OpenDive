"""Cost page, limit, press-and-speak, and what OpenDive does without clicking on Windows."""
import asyncio
import datetime as dt
import io
import json
import socket
import sys
import time
import types
import wave
import zipfile

import numpy as np
import pytest

from opendive.config import Config, load_config
from opendive.platforms.windows import desktop, dictation
from opendive.platforms.windows.planner import Planner
from opendive.platforms.windows.spend import Spend
from opendive.platforms.windows.toolbox import DESKTOP, NAMES, Toolbox

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


# ---- documents

@pytest.fixture
def temp_is_readable(monkeypatch):
    """On Windows tmp_path is inside AppData, which OpenDive does not read."""
    monkeypatch.setattr(desktop, "SECRET_FOLDERS", desktop.SECRET_FOLDERS - {"appdata"})


@pytest.mark.usefixtures("temp_is_readable")
def test_a_document_is_written_and_read_back(tmp_path):
    out = desktop.write_file("Plan: 2027?.docx", "# Title\nAnna & <Bob>\n- milk é", "Documents", home=tmp_path)
    p = tmp_path / "Documents" / "Plan 2027.docx"
    assert str(p) in out and desktop.read_file(str(p)) == "Title\nAnna & <Bob>\n•  milk é"
    again = desktop.write_file("Plan: 2027?.docx", "other", "Documents", home=tmp_path)
    assert "(2)" in again and "Anna" in desktop.read_file(str(p))                    # never overwrites
    assert desktop.write_file("a.exe", "x", home=tmp_path).endswith("a.exe.docx")
    assert desktop.write_file("..\\..\\evil.txt", "x", "C:\\Windows", home=tmp_path).startswith(f"saved as {tmp_path}")
    assert desktop.write_file("con.txt", "x", home=tmp_path).startswith("error")


@pytest.mark.usefixtures("temp_is_readable")
def test_a_spreadsheet_and_text_are_read(tmp_path):
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    x = tmp_path / "a.xlsx"
    with zipfile.ZipFile(x, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns}><sheets><sheet name="Costs"/></sheets></workbook>')
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}><si><t>Rent</t></si></sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData><row><c r="A1" t="s"><v>0</v></c>'
                                               f'<c r="B1"><v>900</v></c></row></sheetData></worksheet>')
    assert desktop.read_file(str(x)) == "# Costs\nA1=Rent | B1=900"
    t = tmp_path / "a.txt"
    t.write_bytes("Käse".encode("cp1252"))
    assert desktop.read_file(str(t)) == "Käse"
    t.write_text("x" * 45000)
    first = desktop.read_file(str(t))
    assert "start=20000" in first and "more" not in desktop.read_file(str(t), 40000)


@pytest.mark.usefixtures("temp_is_readable")
def test_a_pdf_is_read(tmp_path):
    pypdf = pytest.importorskip("pypdf")
    p = tmp_path / "a.pdf"
    w = pypdf.PdfWriter()
    w.add_blank_page(100, 100)
    w.write(p)
    assert "pictures" in desktop.read_file(str(p))


@pytest.mark.parametrize("path", ["AppData/x.txt", ".ssh/id.txt", "docs/.env", "opendive/config.txt"])
def test_secrets_are_not_read(tmp_path, path):
    f = tmp_path / path
    f.parent.mkdir(exist_ok=True)
    f.write_text("secret")
    assert "secret" not in desktop.read_file(str(f)) and desktop.read_file(str(f)).startswith("error")
    if sys.platform != "win32":
        link = tmp_path / "harmless.txt"
        link.symlink_to(f)
        assert desktop.read_file(str(link)).startswith("error")
    assert desktop.read_file("\\\\server\\x.txt").startswith("error") and desktop.read_file("x.txt").startswith("error")


# ---- web pages

def fake_dns(monkeypatch, **names):
    monkeypatch.setattr(desktop.socket, "getaddrinfo", lambda h, *_a, **_k: [(0, 0, 0, "", (names.get(h.replace(".", "_"), h), 0))])


def test_a_page_is_read_but_nothing_in_the_home_network(monkeypatch):
    httpx = pytest.importorskip("httpx")
    fake_dns(monkeypatch, good_com="93.184.216.34", router_lan="192.168.1.1")
    asked = []

    def answer(req):
        asked.append(req.url.host)
        if req.url.path == "/jump":
            return httpx.Response(302, headers={"location": "http://router.lan/admin"})
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=(
            "<html><head><title>News &amp; more</title><style>x{}</style></head><body><p>Hello <b>world</b></p><script>bad()</script></body></html>"))
    tr = httpx.MockTransport(answer)
    assert desktop.read_webpage("good.com/a", get=tr) == "News & more\n\nHello world"
    for url in ("http://router.lan/", "http://good.com/jump", "http://127.0.0.1:80/", "http://10.0.0.5/", "http://[::1]/", "file:///c:/x"):
        assert desktop.read_webpage(url, get=tr).startswith("error"), url
    assert set(asked) == {"good.com"}


# ---- commands

@pytest.mark.parametrize("cmd,ok", [("Get-Date", True), ("a\nb", True), ("", False), ("x" * 401, False), ("Get-Date\u202e", False),
                                    ("a\u200bb", False), ("a\rb", False)])
def test_only_commands_that_can_be_shown(cmd, ok):
    assert (desktop.check_command(cmd) == "") == ok


@pytest.mark.parametrize("allowed,answer,ran", [(True, True, True), (True, False, False), (False, True, False)])
def test_a_command_runs_only_after_yes(tmp_path, monkeypatch, allowed, answer, ran):
    shown, done = [], []
    monkeypatch.setattr(desktop, "run_command", lambda c: done.append(c) or "ok")
    box = Toolbox(Planner(tmp_path / "p.json"), types.SimpleNamespace(apps={}), None, commands=lambda: allowed,
                  confirm=lambda c, p: shown.append((c, p)) or answer)
    assert ("run_powershell" in [t["name"] for t in box.tools()]) == allowed
    asyncio.run(box.call("run_powershell", {"command": "Get-Date", "purpose": "the  time"}, None, False))
    assert bool(done) == ran and shown == ([("Get-Date", "the time")] if allowed else [])


@on_windows
def test_the_question_is_a_window_and_no_is_the_default():
    import threading

    for timeout, stop in ((0.7, None), (30, 0.7)):
        if stop:
            threading.Timer(stop, desktop.close_question).start()
        t = time.monotonic()
        assert desktop.ask_command("Get-Date\nGet-Item .", "why", timeout=timeout) is False
        assert time.monotonic() - t < 10


# ---- the toolbox

def toolbox(tmp_path, **kw):
    return Toolbox(Planner(tmp_path / "p.json"), types.SimpleNamespace(apps={}), kw.pop("open_path", None), **kw)


def test_all_tools_are_known_and_memory_works(tmp_path):
    opened = []

    async def search(q):
        return "found " + q
    box = toolbox(tmp_path, open_path=opened.append, quick=lambda c: "Opened Spotify" if c == "open Spotify" else None, search=search,
                  commands=lambda: True)
    names = [t["name"] for t in box.tools()]
    assert len(set(names)) == len(names) and set(names) <= NAMES and {t["name"] for t in DESKTOP} <= set(names)

    def go(tool, guide=False, **a):
        return asyncio.run(box.call(tool, a, None, guide))
    assert go("web_search", question="x") == ("found x", False)
    assert go("quick_command", command="open Spotify") == ("Opened Spotify", True) and go("quick_command", command="?")[0].startswith("error")
    assert go("open_settings", page="ms-settings:bluetooth")[0] == "ok" and go("open_settings", page="x&calc")[0].startswith("error")
    assert opened == ["ms-settings:bluetooth"]
    assert go("write_file", guide=True, name="a", text="b")[0].startswith("not executed")
    go("remember", text="My sister is  called Anna")
    go("remember", text="my sister is called anna")
    note, = Planner(tmp_path / "p.json").notes
    assert note["text"] == "My sister is called Anna" and note["text"] in box.prompt()
    assert box.planner.delete(note["id"]) and not Planner(tmp_path / "p.json").notes


@on_windows
def test_clipboard_and_windows():
    text = "zwei\nZeilen é 😀"
    assert desktop.set_clipboard(text) == "ok" and desktop.get_clipboard().replace("\r", "") == text
    assert desktop.window_action("no such window at all", "close").startswith("error")
    assert isinstance(desktop.list_windows(), str)


# ---- press, speak, done

def feed(ends, levels):
    for i, x in enumerate(levels):
        r = ends.feed(x, 0.05)
        if r:
            return r, i
    return "", len(levels)


def test_when_someone_has_finished_speaking():
    quiet, loud = [0.003] * 20, [0.1] * 30
    assert feed(dictation.Endpointer(), quiet + loud + [0.003] * 10 + loud + [0.003] * 60) == ("done", 115)
    assert feed(dictation.Endpointer(), [0.003] * 400)[0] == "nothing"
    assert feed(dictation.Endpointer(), quiet + [0.2] + [0.003] * 400)[0] == "nothing"        # a click
    assert feed(dictation.Endpointer(), [0.02] * 40 + loud + [0.02] * 60)[0] == "done"        # a loud fan
    assert feed(dictation.Endpointer(), [0.0005] * 20 + [0.004] * 30 + [0.0005] * 60)[0] == "done"      # a quiet microphone
    assert feed(dictation.Endpointer(), loud + [0.003] * 60)[0] == "done"                    # speaks at once
    long = [0.1, 0.09, 0.02, 0.11] * 100                                                      # 20 s without a break
    assert feed(dictation.Endpointer(), long + [0.003] * 60)[0] == "done" and feed(dictation.Endpointer(), long)[0] == ""
    assert feed(dictation.Endpointer(2.5), long[:40] + [0.003] * 40 + long[:40])[0] == ""              # "Wait longer"


class Mic:
    def __init__(self, put, blocks):
        import threading

        self.closed = False
        threading.Thread(target=lambda: [(put(b), time.sleep(0.001)) for b in blocks], daemon=True).start()

    def close(self):
        self.closed = True


def test_recording_becomes_one_wav():
    n = int(dictation.RATE * dictation.BLOCK_S)
    tone = (np.sin(np.arange(n) * 0.05) * 8000).astype(np.int16)
    zero = np.zeros(n, np.int16)
    got, states = [], []
    d = dictation.Dictation(None, lambda _x: None, states.append, lambda w, s, _l: got.append((w, s)),
                            open_stream=lambda put: Mic(put, [tone] * 20 + [zero] * 60))
    d.toggle()
    d._thread.join(10)
    assert states == ["listening", "sending"] and not d.active
    with wave.open(io.BytesIO(got[0][0])) as f:
        assert f.getframerate() == 24000 and f.getnchannels() == 1 and f.getnframes() / 24000 == pytest.approx(got[0][1])
    d = dictation.Dictation(None, lambda _x: None, states.append, None, open_stream=lambda put: Mic(put, [tone, tone // 9] * 2500))
    d.toggle()
    time.sleep(0.2)
    d.cancel()
    d._thread.join(10)
    assert states[-1] == "cancel"

    def broken(_put):
        raise OSError("no device")
    d = dictation.Dictation(None, lambda _x: None, states.append, None, open_stream=broken)
    d.toggle()
    d._thread.join(10)
    assert states[-1] == "no_mic"


def test_transcription_falls_back_and_is_counted():
    from opendive.costs import CostMeter

    class No(Exception):
        status_code = 404
    asked = []

    async def create(model, file, **extra):
        asked.append((model, extra))
        if len(asked) < 3:
            raise No()
        return types.SimpleNamespace(text=" open Spotify ")
    client = types.SimpleNamespace(audio=types.SimpleNamespace(transcriptions=types.SimpleNamespace(create=create)))
    costs = CostMeter()
    assert asyncio.run(dictation.transcribe(client, b"x", 60, costs)) == "open Spotify"
    assert [m for m, _ in asked] == ["gpt-transcribe", "gpt-transcribe", "gpt-4o-mini-transcribe"] and costs.extra_usd == pytest.approx(0.003)


# ---- what it cost

def test_spending_per_day(tmp_path):
    f = tmp_path / "s.json"
    a, b = dt.date(2026, 12, 31), dt.date(2027, 1, 1)
    s = Spend(f)
    s.meter(0.5, a), s.meter(0.7, a), s.meter(0.7, b), s.meter(0.1, b), s.meter(0.4, b)      # the meter was reset once
    s.save()
    s = Spend(f)
    assert s.today(a) == pytest.approx(0.7) and s.today(b) == pytest.approx(0.3) and s.month(b) == pytest.approx(0.3)
    f.write_text("broken")
    assert Spend(f).days == {}


def test_windows_is_economical_unless_told_otherwise(tmp_path):
    from opendive.platforms.windows.app import apply_cost_mode

    c = apply_cost_mode(Config())
    assert c.cost_mode == "balanced" and not c.live_video and c.live_end_idle_s == 120
    f = tmp_path / "c.toml"
    f.write_text('[opendive]\ncost_mode = "best"\nlive_end_idle_s = 0\n')
    c = apply_cost_mode(load_config(f))
    assert c.live_video and c.live_end_idle_s == 0
    assert Config().cost_mode == "" and Config().live_video                                   # Linux is as before


def test_the_limit_stops_and_refuses(tmp_path, monkeypatch):
    from opendive import palette, spend
    from opendive.platforms.windows import app as A

    monkeypatch.setattr(palette, "history_path", lambda: tmp_path / "history.json")
    a = object.__new__(A.App)
    said, stopped = [], []
    a.dictation, a._waiting, a._cost_ticks, a.spend = None, {}, 0, Spend(tmp_path / "s.json")
    costs = types.SimpleNamespace(usd=0.4)
    cap = spend.SpendTracker(costs, 1.0, 0, path=tmp_path / "usage.json", on_state=a.spend_state)
    a.ui = types.SimpleNamespace(toast=said.append)
    a.link = types.SimpleNamespace(update=lambda **_k: None, say=lambda *_a: None)
    a.backend = types.SimpleNamespace(cfg=Config(), costs=costs, active=True, runner=None, spend=cap, _replay_task=None, _pending_skill=None,
                                      recorder=types.SimpleNamespace(active=False), _on_spend_state=lambda st: a.ui.toast(cap.refusal()),
                                      engine=types.SimpleNamespace(busy=True), gate=types.SimpleNamespace(waiting=False),
                                      stop_or_end=lambda: stopped.append("task"), end_session=lambda: stopped.append("session"),
                                      submit_text=lambda t: stopped.append(t), toggle_session=lambda: stopped.append("toggle"))
    a.check_cost()
    a.submit("hello")
    assert not said and stopped == ["hello"]
    a.backend.costs.usd = 1.5                        # it counts what was added since the start
    a.check_cost(), cap.tick()                       # the backend ticks it every few seconds
    assert stopped == ["hello", "task"] and "Daily cap reached" in said[0]
    a.backend.active = False
    a.check_cost(), a.submit("more"), a.toggle()
    assert stopped == ["hello", "task"] and len(said) == 3


def test_typed_follow_ups_know_what_was_said():
    from opendive.live import TextSession

    s = TextSession.__new__(TextSession)
    s.history, s._asked = [], "who wrote Faust?"
    s._remember("Goethe")
    assert "Faust" in s.context() and "Goethe" in s.context()
    s.history = [(time.monotonic() - 700, "old", "x")]
    assert s.context() == ""


# ---- an older copy must not answer instead of this one

@on_windows
def test_an_older_copy_is_replaced(tmp_path):
    import subprocess

    from opendive.platforms.windows import process, win32 as w

    old = tmp_path / "old.py"
    old.write_text("import ctypes, sys, time\nfrom opendive.platforms.windows import process, win32 as w, overlay\n"
                   "assert process.acquire_single_instance()\nl = overlay.UiLoop()\n"
                   "if sys.argv[1] == 'new': w.user32.SetPropW(l.hwnd, process.VERSION_PROP, process.VERSION)\nprint('up', flush=True)\nl.run()\n")
    for kind, takes_over in (("old", True), ("new", False)):
        p = subprocess.Popen([sys.executable, str(old), kind], stdout=subprocess.PIPE)
        assert p.stdout.readline().strip() == b"up"
        assert process.main_window()
        assert process.acquire_single_instance() is takes_over
        if takes_over:
            p.wait(5)
            process.release_single_instance()
        else:
            assert p.poll() is None
            p.kill()
            p.wait(5)
