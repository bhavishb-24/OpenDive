"""v0.3 platform: own cursor (MPX / snap-back), low-CPU video + capture, config migration."""
import asyncio
import os
import shutil
import time

import numpy as np
import pytest

from opendive.config import Config, load_config, migrate_config, persist_settings
from opendive.input import DryRunBackend, InputController

XINPUT_LIST = """\
⎡ Virtual core pointer                    \tid=2\t[master pointer  (3)]
⎜   ↳ Virtual core XTEST pointer              \tid=4\t[slave  pointer  (2)]
⎜   ↳ SynPS/2 Synaptics TouchPad              \tid=12\t[slave  pointer  (2)]
⎣ Virtual core keyboard                   \tid=3\t[master keyboard (2)]
    ↳ Virtual core XTEST keyboard             \tid=5\t[slave  keyboard (3)]
⎡ opendive pointer                        \tid=8\t[master pointer  (9)]
⎜   ↳ opendive XTEST pointer                  \tid=10\t[slave  pointer  (8)]
⎣ opendive keyboard                       \tid=9\t[master keyboard (8)]
∼ Some floating thing                     \tid=14\t[floating slave]
"""


def test_parse_xinput_and_remove_stale_masters():
    from opendive.cursor import find_master, parse_devices, remove_stale_masters

    devs = parse_devices(XINPUT_LIST)
    assert find_master(devs)["id"] == 8 and find_master(devs, "Virtual core pointer")["id"] == 2
    calls = []

    def runner(*args):
        calls.append(args)
        return XINPUT_LIST if args[0] == "list" else ""
    assert remove_stale_masters(runner) == 1 and ("remove-master", "8") in calls


class CoreFake(DryRunBackend):
    """A backend with a separate core (user) pointer, like MPXBackend."""

    def __init__(self, fallback=False):
        super().__init__(start=(1900, 1000))           # OpenDive's pointer parked in the corner
        self.core = (300, 200)                          # the user's pointer
        self.fallback = fallback
        self.begun = self.ended = 0

    def core_pointer(self):
        return self.core

    def core_move(self, x, y):
        self.core = (x, y)
        self.events.append(("core_move", x, y))

    def core_button(self, b, down):
        self.events.append(("core_button", b, down))

    def use_core_for(self, x, y):
        return self.fallback

    def task_begin(self):
        self.begun += 1

    def task_end(self):
        self.ended += 1


def test_own_cursor_leaves_user_pointer_alone():
    b = CoreFake()
    inp = InputController(b, glide_ms=0, type_delay_ms=0)
    inp.task_begin()
    inp.click(640, 360)
    inp.task_end()
    assert b.core == (300, 200) and ("button", 1, True) in b.events and b.begun == b.ended == 1
    assert not [e for e in b.events if e[0].startswith("core_")]


def test_snapback_restores_the_user_pointer_instantly():
    b = CoreFake(fallback=True)                     # e.g. a Wine window that ignores the second pointer
    seen = []
    inp = InputController(b, glide_ms=30, type_delay_ms=0, on_cursor=lambda x, y: seen.append((x, y)))
    inp.click(640, 360)
    inp.drag([(10, 10), (50, 60)])
    inp.scroll(100, 100, 0, 200)
    assert b.core == (300, 200)                     # put back after every action
    assert ("core_button", 1, True) in b.events and ("core_move", 640, 360) in b.events
    assert seen and seen[-1] == (100, 100)          # the drawn cursor still glided
    assert not [e for e in b.events if e[0] == "move"]   # OpenDive's own pointer was not used


def test_snapback_mode_hover_only_moves_the_drawn_cursor():
    b = DryRunBackend(start=(5, 5))
    inp = InputController(b, glide_ms=0, type_delay_ms=0, snapback=True)
    inp.move(100, 100)
    assert b.events == []


@pytest.mark.skipif(not (os.environ.get("DISPLAY") and shutil.which("xinput")), reason="needs X + xinput (xvfb-run)")
def test_real_mpx_second_pointer_is_independent_and_cleaned_up():
    from opendive.cursor import POINTER, MPXBackend, _xinput, parse_devices

    try:
        b = MPXBackend()
    except Exception as e:
        pytest.skip(f"MPX unavailable here: {e}")
    core0 = b.core_pointer()
    b.move(123, 77)
    assert b.pointer() == (123, 77) and b.core_pointer() == core0
    b.task_end()
    assert b.pointer() == (b.W - 1, b.H - 1)        # parked = invisible
    b.remove()
    assert not [d for d in parse_devices(_xinput("list", "--short")) if d["name"] == POINTER]


# --------------------------------------------------------------------------- video / CPU

def test_i420_conversion_and_pointer():
    from opendive.videoenc import bgra_to_i420, draw_pointer_i420, target_size

    bgra = np.zeros((768, 1366, 4), np.uint8)
    bgra[..., 2] = 255                               # red
    w, h = target_size(1366, 768, 1024)
    assert (w, h) == (1024, 576)
    yuv = bgra_to_i420(bgra, w, h)
    assert yuv.shape == (h * 3 // 2, w)
    assert 70 < yuv[0, 0] < 90                       # BT.601 luma of pure red ~ 82
    draw_pointer_i420(yuv, w, h, 10, 10)
    assert yuv[12, 10] in (16, 235)


def test_software_encoder_produces_h264_packets():
    from opendive.videoenc import SoftwareH264

    enc = SoftwareH264(320, 180, 5)
    yuv = np.full((270, 320), 128, np.uint8)
    pkts = enc.encode(yuv, 0, True)
    data = b"".join(bytes(p) for p in pkts)
    assert data.startswith(b"\x00\x00\x00\x01") or data.startswith(b"\x00\x00\x01")
    assert pkts[0].pts == 0


class FakeProc:
    """Stands in for `ffmpeg -c:v h264_vaapi`: echoes one AUD-delimited access unit per frame."""

    def __init__(self, *a, **kw):
        r, w = os.pipe()
        self.stdout = os.fdopen(r, "rb", buffering=0)
        self._w = w
        self.args = a[0]

        class In:
            def write(s, data):
                os.write(w, b"\x00\x00\x00\x01\x09\xf0" + b"\x00\x00\x00\x01\x65" + b"x" * 10)

            def close(s):
                pass
        self.stdin = In()
        self.stderr = None

    def poll(self):
        return None

    def kill(self):
        pass


def test_vaapi_encoder_splits_access_units():
    from opendive.videoenc import VaapiH264

    enc = VaapiH264(64, 36, 5, popen=FakeProc)
    assert "h264_vaapi" in enc.args and "-aud" in enc.args and "-bf" in enc.args
    yuv = np.zeros((54, 64), np.uint8)
    p1 = enc.encode(yuv, 0, True)
    p2 = enc.encode(yuv, 3000)
    assert (p1 or p2) and all(bytes(p).startswith(b"\x00\x00\x00\x01\x09") for p in p1 + p2)


def test_make_encoder_falls_back_to_software(monkeypatch):
    from opendive import videoenc

    monkeypatch.setattr(videoenc, "vaapi_available", lambda d: (False, "no GPU"))
    assert videoenc.make_encoder("auto", 64, 36, 5).name == "software"


def test_screen_track_sends_unchanged_screens_rarely():
    from opendive.capture import ScreenCapture, StaticBackend
    from opendive.media import make_screen_track

    cap = ScreenCapture(backend=StaticBackend(np.full((360, 640, 3), 90, np.uint8)), fps=10)
    cap.grab_now()

    async def go():
        tr = make_screen_track(cap, fps=10, max_width=320, encoder="software", keepalive_s=0.5)
        t0 = time.monotonic()
        n = 0
        while time.monotonic() - t0 < 1.6:
            await tr.recv()
            n += 1
        cap.grab_now()                               # the screen changed: sent at full rate again
        tr.stop()
        return n, tr.stats
    n, stats = asyncio.run(go())
    assert n <= 5 and stats["skipped"] > 0           # 10 fps unchanged -> ~2 keep-alive frames/s


def test_capture_damage_gating_skips_grabs_and_verifies():
    from opendive.capture import ScreenCapture, StaticBackend

    class FakeDamage:
        def __init__(self):
            self.flag = False

        def take(self):
            f, self.flag = self.flag, False
            return f

        def close(self):
            pass
    grabs = {"n": 0}

    def src():
        grabs["n"] += 1
        return np.zeros((10, 10, 3), np.uint8)
    cap = ScreenCapture(backend=StaticBackend(src), fps=50, verify_s=10)
    cap.damage = FakeDamage()
    cap.grab_now()
    cap._last_verify = time.monotonic()
    cap.start()
    time.sleep(0.4)
    idle = grabs["n"]
    cap.damage.flag = True
    time.sleep(0.1)
    cap.stop()
    assert idle <= 4 and grabs["n"] > idle and cap.stats["skipped"] > 5


def test_cpu_bench_runs():
    from opendive.cpu import bench_pipeline

    r = bench_pipeline("v03", seconds=0.6, w=640, h=360)
    assert r["frames_encoded"] >= 1 and r["cpu_percent"] >= 0


# --------------------------------------------------------------------------- config

def test_v03_defaults_and_bad_values_never_crash(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[opendive]\nvideo_fps = "lots"\nprovider = "claude"\ncapture_fps = 0\nearly_start = "no"\n')
    c = load_config(p, env={})
    assert c.video_fps == Config().video_fps and c.provider == "openai" and c.capture_fps == 1
    assert c.early_start is False and any("video_fps" in w for w in c.load_warnings)
    p.write_text("[opendive\nbroken = \n")
    c = load_config(p, env={"OPENAI_API_KEY": "sk-env"})          # broken TOML: defaults + env, no crash
    assert c.api_key == "sk-env" and c.load_warnings


def test_gemini_key_sources(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[opendive]\nprovider = "gemini"\n[gemini]\napi_key = "AIza-file"\nlive_model = "gemini-4-live"\n')
    c = load_config(p, env={})
    assert c.provider == "gemini" and c.gemini_api_key == "AIza-file" and c.gemini_live_model == "gemini-4-live"
    assert load_config(p, env={"GEMINI_API_KEY": "AIza-env"}).gemini_api_key == "AIza-env"


def test_migrate_config_adds_keys_and_keeps_everything(tmp_path):
    p = tmp_path / "c.toml"
    original = ('# my notes\n[openai]\napi_key = "sk-mine"\n\n[opendive]\nvideo_fps = 8   # I like 8\n'
                'early_start = false\n')
    p.write_text(original)
    os.chmod(p, 0o600)
    added = migrate_config(p)
    text = p.read_text()
    assert "early_start" not in added and "provider" in added and "cursor_mode" in added
    assert '# my notes' in text and 'api_key = "sk-mine"' in text and "video_fps = 8   # I like 8" in text
    assert "early_start = false" in text
    if os.name == "posix":
        assert (os.stat(p).st_mode & 0o777) == 0o600
    assert migrate_config(p) == []                  # idempotent
    c = load_config(p, env={})
    assert c.api_key == "sk-mine" and c.video_fps == 8 and c.early_start is False


def test_persist_keys_into_their_tables(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[openai]\napi_key = "old"\n[opendive]\nspeed = "default"\n')
    persist_settings({"api_key": "sk-new"}, p, table="openai")
    persist_settings({"api_key": "AIza-new"}, p, table="gemini")
    c = load_config(p, env={})
    assert c.api_key == "sk-new" and c.gemini_api_key == "AIza-new" and c.speed == "default"


def test_no_screenshots_are_taken_while_nobody_uses_the_app():
    import time

    import numpy as np

    from opendive.capture import ScreenCapture, StaticBackend

    shots = []
    cap = ScreenCapture(backend=StaticBackend(lambda: (shots.append(1), np.zeros((40, 60, 3), np.uint8))[1]), fps=20)
    cap.sleep_when_idle = True
    n0 = len(shots)
    cap.start()
    try:
        time.sleep(0.4)
        assert len(shots) == n0
        first = cap.latest_or_grab()                       # asked for a frame: always a fresh one
        assert cap.latest_or_grab().id > first.id
        cap.set_active(True)
        time.sleep(0.4)
        n = len(shots)
        assert n >= n0 + 5
        cap.set_active(False)
        time.sleep(0.3)
        n = len(shots)
        time.sleep(0.4)
        assert len(shots) == n
    finally:
        cap.stop()
