"""v0.3 UI: cursor fade (no blinking), cached idle orb, 0 fps idle option, settings window, skia app icon,
backend wiring for both providers."""
import os
import time

import numpy as np
import pytest

from opendive import skin

needs_skia = pytest.mark.skipif(not skin.available(), reason="skia not installed")
needs_x = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs X (xvfb-run)")


def _scene():
    from opendive import bus
    from opendive.scene import OverlayScene

    sc = OverlayScene("#FF6B4A", show_cost=True)
    sc.cursor_task = False
    sc.set_status(bus.LISTENING, 0.0)
    return sc


@needs_skia
def test_cursor_stays_visible_for_the_whole_task_and_fades_out():
    """v0.2 hid the cursor 1.6 s after the last move: it blinked off between model steps."""
    sc = _scene()
    sc.set_task_cursor(True, 10.0)
    sc.cursor, sc.cursor_seen = (300, 300), 10.0
    keys = lambda now: [i.key for i in sc.frame(now)]  # noqa: E731
    assert "cursor" in keys(10.5) and "cursor" in keys(15.0)      # 5 s without moving: still there
    sc.set_task_cursor(False, 15.0)
    assert "cursor" in keys(15.1)                                  # fading out
    assert "cursor" not in keys(16.0)
    # damage box is big enough for halo + glyph + shadow
    sc.set_task_cursor(True, 20.0)
    it = [i for i in sc.frame(20.5) if i.key == "cursor"][0]
    assert it.rect.w >= 80 and it.rect.h >= 80


@needs_skia
def test_steady_orb_is_drawn_from_cached_sprites():
    sc = _scene()
    sc.appear_t0 = None
    for t in np.arange(100.0, 112.0, 1 / 15):
        sc.frame(float(t))
    n1 = len(sc._orb_cache)
    for t in np.arange(112.0, 124.0, 1 / 15):
        sc.frame(float(t))
    assert 0 < n1 == len(sc._orb_cache) <= 2 * 120      # a second loop renders nothing new


@needs_skia
def test_idle_animation_off_means_zero_fps():
    sc = _scene()
    sc.appear_t0 = None
    sc.frame(50.0)
    assert sc.desired_fps(50.0, 60, 15) == 15
    sc.idle_animation = False
    assert sc.desired_fps(50.0, 60, 15) == 0


def test_unpriced_cost_label():
    from opendive.costs import CostMeter

    m = CostMeter(unpriced=True)
    m.add_usage({"input_tokens": 2500, "output_tokens": 500})
    assert m.label() == "Session · 3.0k tokens"
    assert CostMeter().label().startswith("Session cost · $")


@needs_skia
def test_app_icon_is_the_skia_orb(tmp_path):
    from PIL import Image

    from opendive.icon import write_icons

    paths = write_icons(tmp_path)
    names = {p.name for p in paths}
    assert {"opendive-256.png", "opendive-32.png", "opendive-16.png", "opendive.svg"} <= names
    im = np.asarray(Image.open(tmp_path / "opendive-256.png").convert("RGBA"))
    assert im[0, 0, 3] == 0                                     # transparent corner (no flat tile)
    r, g, b, a = im[128, 100]
    assert a > 200 and r > 200 and g < 170                       # Ember glass body
    assert "data:image/png;base64," in (tmp_path / "opendive.svg").read_text()


@needs_x
def test_settings_window_renders_and_saves(tmp_path):
    pytest.importorskip("gi")
    from opendive.settings_app import SettingsWindow, Store, render_settings_previews

    cfg = tmp_path / "config.toml"
    cfg.write_text('[openai]\napi_key = "sk-x"\n[opendive]\nspeed = "default"  # keep\n')
    store = Store(cfg)
    sw = SettingsWindow(store, offscreen=True)
    for sid in ("general", "provider", "keys", "voice", "speed", "overlay", "calibration", "shortcuts", "about"):
        sw.show_section(sid)
    store.set("early_start", False)
    store.set("gemini_api_key", "AIza-test")
    text = cfg.read_text()
    assert 'speed = "default"  # keep' in text and "early_start = false" in text and 'api_key = "AIza-test"' in text
    sw.win.destroy()
    shots = render_settings_previews(tmp_path / "prev", tmp_config=tmp_path / "p.toml")
    from PIL import Image

    for p in shots:
        im = Image.open(p)
        assert im.size == (900, 720)
        assert np.asarray(im.convert("RGB")).std() > 5          # not blank


@needs_x
@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_backend_wires_provider_runner_and_cursor(provider, monkeypatch, tmp_path):
    pytest.importorskip("mss")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from opendive import bus
    from opendive.config import Config
    from opendive.main import Backend

    cfg = Config(api_key="sk-test", gemini_api_key="AIza-test", provider=provider, use_atspi=False, use_ocr=False,
                 capture_damage=False)
    b = Backend(cfg, bus.NullUi(), text_only=True, dry_run=True)
    try:
        assert b.runner is not None and b.runner.fast is not None
        if provider == "gemini":
            from opendive.gemini import GeminiActionEngine
            assert isinstance(b.engine, GeminiActionEngine) and b.active_model() == cfg.gemini_action_model
            assert "luna" not in " ".join(b.model_list())
        else:
            assert type(b.engine).__name__ == "ActionEngine" and b.active_model() == "gpt-6.1-terra"
    finally:
        b.capture.stop()
