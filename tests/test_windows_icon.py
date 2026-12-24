"""The icon, the shortcuts that show it, and the dark look of the window."""
import io
import re
import struct
import sys
from pathlib import Path

import pytest

from opendive.platforms.windows import process, shortcuts, theme

ICO = Path(shortcuts.__file__).with_name("opendive.ico")
on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def entries():
    d = ICO.read_bytes()
    for i in range(struct.unpack("<HHH", d[:6])[2]):
        n, _, _, _, _, bits, size, at = struct.unpack("<BBBBHHII", d[6 + 16 * i:22 + 16 * i])
        yield n or 256, bits, d[at:at + size]


def test_every_size_is_there_and_the_small_ones_are_uncompressed():
    got = {n: data for n, bits, data in entries() if bits == 32}
    assert sorted(got) == [16, 20, 24, 32, 40, 48, 64, 128, 256]
    for n, data in got.items():
        assert data.startswith(b"\x89PNG") == (n > 64)
        if n <= 64:
            assert struct.unpack("<Iii", data[:12]) == (40, n, 2 * n) and len(data) == 40 + n * n * 4 + -(-n // 32) * 4 * n


def test_it_fills_its_space_and_is_not_faint():
    from PIL import Image

    im = Image.open(io.BytesIO(ICO.read_bytes()))
    for n in (16, 32, 48, 256):
        im.size = (n, n)
        a = im.convert("RGBA").getchannel("A")
        solid = sum(a.histogram()[250:]) / n / n
        assert solid > 0.7, n


def test_the_icon_survives_the_program_folder_and_replaces_older_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(process, "log_path", lambda: tmp_path / "OpenDive" / "opendive.log")
    p = shortcuts.icon_file()
    assert p.parent == tmp_path / "OpenDive" and p.read_bytes() == ICO.read_bytes()
    old = p.with_name("OpenDive-00000000.ico")
    old.write_bytes(b"x")
    assert shortcuts.icon_file() == p and not old.exists()
    monkeypatch.setattr(process, "log_path", lambda: ICO / "no" / "x.log")            # cannot be written
    assert shortcuts.icon_file() == ICO


def test_every_colour_has_a_dark_one(monkeypatch):
    pytest.importorskip("PySide6.QtCore", exc_type=ImportError)
    from opendive.platforms.windows import settings_ui

    same = {"#FF6B4A", "#17171A", "#EDEDED"}
    assert set(re.findall("#[0-9A-F]{6}", settings_ui.QSS)) <= set(theme.DARK) | same
    assert theme.paint("#FFFFFF") == "#FFFFFF"
    monkeypatch.setattr(theme, "dark", True)
    assert theme.paint("a: #FFFFFF; b: #FF6B4A") == "a: #2A2A2E; b: #FF6B4A"


@on_windows
def test_shortcuts(tmp_path, monkeypatch):
    monkeypatch.setattr(process, "log_path", lambda: tmp_path / "local" / "opendive.log")
    links = [tmp_path / "Start" / "OpenDive.lnk", tmp_path / "Desktop" / "OpenDive.lnk"]
    pin, other = tmp_path / "Python.lnk", tmp_path / "Other.lnk"
    monkeypatch.setattr(shortcuts, "places", lambda: links)
    monkeypatch.setattr(shortcuts, "pinned", lambda: [p for p in (pin, other) if p.exists()])
    assert shortcuts.refresh() == 0 and not links[0].exists()                          # start-up adds nothing
    assert shortcuts.refresh(create=True) == 2 and shortcuts.refresh() == 0
    got = shortcuts.Link(links[1]).read()
    assert Path(got["target"]) == Path(process.pythonw()) and got["args"] == "-m opendive"
    assert Path(got["icon"]) == shortcuts.icon_file() and got["id"] == process.APP_ID
    assert (Path(got["folder"]) / "opendive" / "main.py").exists()

    # an older one without a proper icon, whose program folder is gone
    links[1].unlink()
    gone = shortcuts.Link(pin)
    gone.write(str(tmp_path / "gone" / "pythonw.exe"), str(tmp_path / "gone"), str(tmp_path / "gone" / "opendive.ico"))
    o = shortcuts.Link(other)
    o.link.SetPath(sys.executable)
    o.link.SetArguments("-m something")
    o.file.Save(str(other), True)
    assert shortcuts.refresh() == 1 and not links[1].exists()
    assert Path(shortcuts.Link(pin).read()["target"]) == Path(process.pythonw())
    assert shortcuts.Link(other).read()["args"] == "-m something"


@on_windows
def test_the_identity_is_written_and_read_back():
    import ctypes

    from opendive.platforms.windows import win32

    win32.com_init()
    kind = shortcuts._store_type()[0]
    store = ctypes.POINTER(kind)()
    assert ctypes.windll.propsys.PSCreateMemoryPropertyStore(ctypes.byref(kind._iid_), ctypes.byref(store)) == 0
    shortcuts._set(store, shortcuts.MODEL_ID, "Ä.b")
    assert shortcuts._get(store, shortcuts.MODEL_ID) == "Ä.b" and shortcuts._get(store, shortcuts.RELAUNCH_NAME) == ""


@on_windows
def test_real_folders():
    assert len(shortcuts.places()) == 2 and all(p.parent.is_dir() for p in shortcuts.places())
