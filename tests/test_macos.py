"""macOS platform layer. The pure parts run anywhere; the rest needs a Mac (no permissions, nothing is clicked)."""
import sys

import numpy as np
import pytest

from opendive import host
from opendive.engine import BACKEND_PROMPT
from opendive.fastpath import open_target, parse_fast
from opendive.gemini import GEMINI_LIVE_INSTRUCTIONS, GEMINI_PROMPT
from opendive.live import LIVE_INSTRUCTIONS, LIVE_INSTRUCTIONS_VOICE
from opendive.platforms.macos.apps import volume_script
from opendive.platforms.macos.ax import label_of
from opendive.platforms.macos.hotkeys import carbon_hotkey, pretty
from opendive.platforms.macos.input import key_event

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")


@pytest.mark.parametrize("prompt", [BACKEND_PROMPT, GEMINI_PROMPT, GEMINI_LIVE_INSTRUCTIONS, LIVE_INSTRUCTIONS,
                                    LIVE_INSTRUCTIONS_VOICE])
def test_prompts_name_the_right_desktop(prompt, monkeypatch):
    assert host.localize_prompt(prompt) == prompt
    monkeypatch.setattr(host, "IS_MAC", True)
    out = host.localize_prompt(prompt)
    assert "Mac" in out and not any(w in out for w in ("Linux", "Ubuntu", "XFCE", "X11", "ctrl+l"))


def test_key_events():
    cmd, shift = 1 << 20, 1 << 17
    assert key_event("c", {"Super_L"}) == (8, cmd)
    assert key_event("plus", {"Super_L"}) == (24, cmd | shift)
    assert key_event("Left", set())[0] == 123 and key_event("Left", set())[1] & (1 << 23)
    with pytest.raises(ValueError):
        key_event("Hyper_X")


def test_hotkey_parsing():
    assert carbon_hotkey("<Ctrl><Alt>space") == (49, 0x1800)
    assert pretty("<Ctrl><Alt>space") == "⌃⌥Space" and pretty("<Super><Shift>t") == "⇧⌘T"
    with pytest.raises(ValueError):
        carbon_hotkey("<Hyper>x")


def test_password_fields_never_leak_their_content():
    assert label_of("AXTextField", "AXSecureTextField", None, None, "hunter2") == "password"
    assert label_of("AXTextField", "", None, None, "some  text") == "some text"


def test_volume_script():
    assert volume_script("40%") == "set volume output volume 40"
    assert "+ 10" in volume_script("+10%") and "- 20" in volume_script("-20%")
    assert volume_script("mute").endswith("true")
    with pytest.raises(ValueError):
        volume_script("40%\" & do shell script")


def test_mac_shortcuts(mac_host):
    def keys(t):
        return parse_fast(t).steps[0][1]
    assert keys("new tab") == ["cmd", "t"] and keys("copy that") == ["cmd", "c"]
    assert keys("close this window") == ["cmd", "w"] and keys("next tab") == ["ctrl", "Tab"]
    assert keys("press cmd+shift+4") == ["cmd", "shift", "4"]


@mac_only
def test_apps_are_found_by_name(mac_host):
    from opendive.platforms.macos.apps import find_app

    assert find_app("the calculator app").endswith("Calculator.app")
    assert find_app("settings").endswith("System Settings.app")
    assert find_app("finder") and find_app("no such app at all") is None
    assert parse_fast("open calculator").steps[0][1][:2] == ["open", "-a"]


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "javascript:alert(1)", "ssh://host", "x-apple.systempreferences:x",
                                 "--args", "/bin/sh", "no such app at all", ""])
def test_open_refuses_everything_but_apps_and_web_addresses(bad, monkeypatch):
    monkeypatch.setattr("opendive.fastpath.subprocess.Popen", lambda *a, **k: pytest.fail("started something"))
    for mac in (False, sys.platform == "darwin"):
        monkeypatch.setattr(host, "IS_MAC", mac)
        with pytest.raises(ValueError):
            open_target(bad)


@mac_only
def test_text_recognition():
    from PIL import Image, ImageDraw, ImageFont

    from opendive.platforms.macos.ocr import detect_text
    from opendive.skin import FONT_DIR

    im = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(im).text((100, 80), "Save changes", fill="black", font=ImageFont.truetype(str(FONT_DIR / "Inter-Medium.ttf"), 24))
    ((x, y, w, h, t),) = detect_text(np.asarray(im))
    assert t == "Save changes" and abs(x - 100) < 8 and 70 < y < 95 and 120 < w < 190


@mac_only
def test_sprites_reach_core_animation_unchanged():
    from opendive import skin
    from opendive.platforms.macos.capture import cgimage_to_bgra
    from opendive.platforms.macos.overlay import sprite_image

    sp = skin.render_sprite(0, 0, 20, 10, 2.0, lambda cv: cv.drawColor(skin.C((255, 107, 74), 0.5)))
    assert np.array_equal(cgimage_to_bgra(sprite_image(sp)), sp.data)


def test_all_framework_symbols_used_off_the_main_thread_are_preloaded():
    import re
    from pathlib import Path

    from opendive.platforms.macos import frameworks

    used = set()
    for f in ("capture", "input", "ax", "ocr", "apps"):
        src = (Path(frameworks.__file__).parent / f"{f}.py").read_text()
        used |= set(re.findall(r"\b(?:Quartz|Vision|SCK|A|Q)\.((?:CG|kCG|AX|kAX|VN|SC|CF)\w+)", src))
        used |= {n for line in re.findall(r"from AppKit import (.+)", src) for n in line.split(", ")}
    known = set(" ".join(frameworks._SYMBOLS.values()).split())
    assert used - known == set()


@mac_only
def test_threads_can_use_the_frameworks_at_the_same_time():
    import subprocess

    code = ("import threading, numpy as np\nfrom opendive.platforms.macos.ocr import detect_text\nerr = []\n"
            "def f():\n    try: detect_text(np.zeros((40, 40, 3), np.uint8))\n    except Exception as e: err.append(repr(e))\n"
            "ts = [threading.Thread(target=f) for _ in range(8)]\n[t.start() for t in ts]; [t.join() for t in ts]\n"
            "print(err); raise SystemExit(bool(err))")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_platform_contract_is_complete():
    from opendive.platforms import load, missing

    mod = load("macos")
    assert missing(mod) == [] and all(callable(getattr(mod, n)) for n in ("make_input_backend", "open_target", "OverlayHost"))


@mac_only
def test_platform_pieces_are_real():
    from opendive.platforms import current
    from opendive.platforms.base import Accessibility, CaptureBackend, Hotkeys, InputBackend

    import Quartz

    if not Quartz.CGGetActiveDisplayList(1, None, None)[2]:
        pytest.skip("the display is asleep")
    p = current()
    inp, snapback = p.make_cursor_backend("snapback")
    assert isinstance(inp, InputBackend) and snapback and len(inp.pointer()) == 2
    assert isinstance(p.make_capture_backend(), CaptureBackend)
    assert isinstance(p.AccessibilitySnapper(), Accessibility) and isinstance(p.HotkeyManager({}), Hotkeys)
    assert p.detect_desktop()["displays"]


# ---------------------------------------------------------------- the installed app or its website

@pytest.fixture
def apps(monkeypatch):
    """A Mac with these apps, whatever is installed here."""
    from opendive import host
    from opendive.platforms.macos import apps as m

    names = ("Spotify", "Maps", "ChatGPT", "Notes", "Safari", "RobloxStudio", "VoiceMemos")
    monkeypatch.setattr(host, "IS_MAC", True)
    monkeypatch.setattr(m, "installed", lambda: {n.lower(): f"/Applications/{n}.app" for n in names})
    return m


def requests(text, front=""):
    from types import SimpleNamespace

    from opendive.intents import IntentRunner, split_clauses
    r = IntentRunner(None, SimpleNamespace(front_app=lambda: front))
    r._kick = lambda: None
    r.new_group()
    for c in split_clauses(text, final=True):
        r.submit(c.text)
    return [i.fast.steps[0] if i.fast else None for i in r.queue]


APP = ("app", ["open", "-a", "/Applications/Spotify.app"])
DRAKE = ("applink", ("/Applications/Spotify.app", "spotify:search:drake"))
WEB = ("url", "https://open.spotify.com/")


@pytest.mark.parametrize("text,want", [
    ("open spotify", [APP]), ("open the spotify app", [APP]), ("go to spotify", [APP]),
    ("open spotify in the browser", [WEB]), ("open the spotify website", [WEB]),
    ("open netflix", [("url", "https://www.netflix.com/")]),                       # no such app here
    ("open spotify and play drake", [APP, DRAKE]), ("open spotify and search for drake", [APP, DRAKE]),
    ("play drake on spotify", [DRAKE]), ("search for drake in spotify", [DRAKE]), ("find drake on the spotify app", [DRAKE]),
    ("switch to spotify and play drake", [("activate", "spotify"), DRAKE]),
    ("open spotify in the browser and play drake", [WEB, ("url", "https://open.spotify.com/search/drake")]),
    ("open youtube and play lofi", [("url", "https://www.youtube.com/"),
                                    ("url", "https://www.youtube.com/results?search_query=lofi")]),
    ("open notes and search for milk", [("app", ["open", "-a", "/Applications/Notes.app"]), None]),
    ("search for milk in notes", [None]), ("switch to photoshop", [None]),
    ("open safari and search for cats", [("app", ["open", "-a", "/Applications/Safari.app"]),
                                         ("url", "https://www.google.com/search?q=cats")]),
    ("open roblox studio", [("app", ["open", "-a", "/Applications/RobloxStudio.app"])]),
    ("open voice memos", [("app", ["open", "-a", "/Applications/VoiceMemos.app"])]),
])
def test_the_installed_app_wins_over_its_website(apps, text, want):
    assert requests(text) == want


def test_play_means_spotify_when_it_is_in_front(apps):
    assert requests("play drake", "spotify") == [DRAKE] and requests("play drake", "safari") == [None]


def test_searched_words_cannot_leave_the_search(apps):
    (op, (_, uri)), = requests("search spotify for a:b/c&d")
    assert op == "applink" and uri == "spotify:search:a%3Ab%2Fc%26d"


def test_the_model_is_told_which_apps_are_installed(apps):
    assert apps.apps_with_sites() == ["ChatGPT", "Maps", "Spotify"]


def test_a_search_waits_for_the_end_of_the_sentence(apps):
    from opendive.intents import EarlyStarter

    s = EarlyStarter()
    assert s.feed("search for drake", now=1.0) == [] and s.feed("search for drake", now=9.0) == []
    assert [c.text for c in s.feed("search for drake in spotify", final=True, now=9.5)] == ["search for drake in spotify"]
