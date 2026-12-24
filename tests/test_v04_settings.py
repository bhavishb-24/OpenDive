"""v0.4 settings: light/dark themes, WCAG AA contrast, Recommended badge, config migration."""
import os
import re

import pytest

from opendive.config import Config, is_recommended, migrate_config, picker_label
from opendive.settings_app import CONTRAST_PAIRS, PALETTES, blend, contrast, css_for, resolve_theme


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_wcag_aa_contrast(theme):
    pal = PALETTES[theme]
    bad = [(fg, bg, round(contrast(pal[fg], pal[bg]), 2), need) for fg, bg, need, _ in CONTRAST_PAIRS
           if contrast(pal[fg], pal[bg]) < need]
    assert bad == []
    # the badge sits on a tinted pill: check against the blended colour too
    assert contrast(pal["badge_rec_text"], blend(pal["badge_rec_bg"], pal["card"])) >= 4.5


def test_contrast_math():
    assert contrast("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert contrast("#FF6B4A", "#FFFFFF") < 3.0          # why Ember itself is never used for small text


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_css_fully_resolved(theme):
    css = css_for(theme)
    assert not re.search(r"@[a-z_]+", css)
    assert PALETTES[theme]["bg"] in css


def test_theme_resolution():
    assert resolve_theme("light", True, "Adwaita-dark") == "light"
    assert resolve_theme("dark") == "dark"
    assert resolve_theme("system", False, "Greybird") == "light"
    assert resolve_theme("system", False, "Greybird-dark") == "dark"
    assert resolve_theme("system", True, "Greybird") == "dark"
    assert resolve_theme("system", False, "Yaru", "'prefer-dark'") == "dark"


def test_recommended_model_labels():
    assert is_recommended("gpt-6.1-terra") and not is_recommended("gpt-6-luna")
    assert picker_label("gpt-6.1-terra").endswith("Recommended")
    assert "Recommended" not in picker_label("gpt-6-luna")
    assert Config().action_model == "gpt-6.1-terra" and Config().cursor_mode == "snapback"


def test_migration_adds_v04_keys_only(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[opendive]\nspeed = "fastest"\ndaily_spend_cap_usd = 5.0\n')
    added = migrate_config(p)
    assert "daily_spend_cap_usd" not in added and "settings_theme" in added and "palette_hotkey" in added
    text = p.read_text()
    assert 'speed = "fastest"' in text and "daily_spend_cap_usd = 5.0" in text
    assert migrate_config(p) == []


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs a display (xvfb-run)")
def test_settings_window_switches_theme_live(tmp_path):
    from opendive.settings_app import SettingsWindow, Store

    cfgp = tmp_path / "c.toml"
    cfgp.write_text('[opendive]\nsettings_theme = "light"\n')
    sw = SettingsWindow(Store(cfgp), offscreen=True)
    assert sw.current_theme == "light"
    assert sw.apply_theme("dark") == "dark"
    sw.show_section("skills")
    sw.show_section("general")
    sw.win.destroy()
