"""v0.2 config: model table, per-model grounding/prices, persisting settings, commands, costs."""
import os

import pytest

from opendive.commands import classify_intent, parse_command
from opendive.config import (Config, action_prices, grounding_mode, load_config, persist_settings,
                             write_sample_config)
from opendive.costs import CostMeter

MODELS = ["gpt-6.1-terra", "gpt-6-luna"]


def test_defaults_keep_v01_behaviour():
    c = Config()
    assert c.action_model == "gpt-6.1-terra" and c.speed == "default"
    assert grounding_mode(c) == "off"                 # Terra: exactly the v0.1 click path
    assert grounding_mode(c, "gpt-6-luna") == "marks"  # auto-on for Luna
    assert grounding_mode(c, "some-new-model") == "snap"
    assert c.reply_mode == "bubbles" and c.api_safety_checks == "ask"
    assert action_prices(c) == (1.0, 0.05, 5.0)
    assert action_prices(c, "gpt-6-luna") == (0.10, 0.01, 0.50)


def test_grounding_per_model_and_global(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[opendive]\ngrounding = "snap"\n[opendive.grounding_per_model]\n"gpt-6-luna" = "off"\n')
    c = load_config(p, env={})
    assert grounding_mode(c, "gpt-6.1-terra") == "snap" and grounding_mode(c, "gpt-6-luna") == "off"
    c2 = load_config(p, env={"OPENDIVE_GROUNDING_PER_MODEL": '{"gpt-6.1-terra": "marks"}', "OPENDIVE_MODELS": "a, b"})
    assert grounding_mode(c2, "gpt-6.1-terra") == "marks" and c2.models[:2] == ["a", "b"]


def test_explicit_prices_belong_to_their_model(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[opendive]\naction_model = "my-model"\nprice_action_in_per_m = 2.0\n'
                 'price_action_cached_in_per_m = 0.2\nprice_action_out_per_m = 8.0\n')
    c = load_config(p, env={})
    assert action_prices(c) == (2.0, 0.2, 8.0)
    assert action_prices(c, "gpt-6-luna") == (0.10, 0.01, 0.50)   # switching to a known model uses its prices
    assert "my-model" in c.models


def test_persist_settings_preserves_everything(tmp_path):
    p = tmp_path / "config.toml"
    original = ('# my settings\n[openai]\napi_key = "sk-secret"   # do not lose\n\n[opendive]\n'
                'speed = "default"      # keep this comment\naction_model = "gpt-6.1-terra"\nvideo_fps = 8\n')
    p.write_text(original)
    os.chmod(p, 0o600)
    persist_settings({"action_model": "gpt-6-luna", "speed": "fastest", "grounding": "marks"}, p)
    text = p.read_text()
    assert 'api_key = "sk-secret"   # do not lose' in text and "# my settings" in text
    assert 'speed = "fastest"      # keep this comment' in text
    assert 'action_model = "gpt-6-luna"' in text and 'grounding = "marks"' in text and "video_fps = 8" in text
    if os.name == "posix":              # Windows: %APPDATA% is private through its ACL
        assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    c = load_config(p, env={})
    assert (c.api_key, c.action_model, c.speed, c.grounding) == ("sk-secret", "gpt-6-luna", "fastest", "marks")


def test_persist_settings_flat_and_missing_files(tmp_path):
    flat = tmp_path / "flat.toml"
    flat.write_text('action_model = "gpt-6.1-terra"\n[openai]\napi_key = "k"\n')
    persist_settings({"action_model": "gpt-6-luna"}, flat)
    assert load_config(flat, env={}).action_model == "gpt-6-luna"
    assert flat.read_text().count("action_model") == 1
    new = tmp_path / "sub" / "new.toml"
    persist_settings({"speed": "fastest"}, new)
    assert load_config(new, env={}).speed == "fastest"
    # sample config written by v0.2 is valid and has the new keys
    s = write_sample_config(tmp_path / "sample.toml")
    c = load_config(s, env={})
    assert c.models == ["gpt-6.1-terra", "gpt-6-luna"] and c.grounding == "auto"


def test_persist_never_writes_broken_toml(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[opendive]\nspeed = "default"\n')
    persist_settings({"weird": 'a "quoted" \\ value'}, p)
    assert load_config(p, env={}).speed == "default"


@pytest.mark.parametrize("text,expect", [
    ("switch to luna", ("model", "gpt-6-luna")), ("Switch to Luna.", ("model", "gpt-6-luna")),
    ("use terra", ("model", "gpt-6.1-terra")), ("use gpt-6-luna", ("model", "gpt-6-luna")),
    ("hey opendive, switch to luna", ("model", "gpt-6-luna")), ("switch back to terra", ("model", "gpt-6.1-terra")),
    ("change model to terra please", ("model", "gpt-6.1-terra")), ("switch to gpt 6.1 terra", ("model", "gpt-6.1-terra")),
    ("fastest mode", ("speed", "fastest")), ("switch to fast mode", ("speed", "fastest")),
    ("default speed", ("speed", "default")),
    ("switch to the luna tab in firefox", None), ("switch to firefox", None), ("open the luna app", None),
    ("use terra to search for flights to Tokyo next week please now", None),
])
def test_commands(text, expect):
    c = parse_command(text, MODELS)
    assert (None if c is None else (c.kind, c.value)) == expect


def test_custom_models_from_config():
    c = parse_command("switch to gpt-6.2-sol", MODELS + ["gpt-6.2-sol"])
    assert c is not None and c.value == "gpt-6.2-sol"
    assert parse_command("switch to sol", MODELS + ["gpt-6.2-sol"]).value == "gpt-6.2-sol"


@pytest.mark.parametrize("text,intent", [
    ("where is the save button?", "guide"), ("show me where the wifi settings are", "guide"),
    ("how do I change my wallpaper", "guide"), ("which button exports this?", "guide"),
    ("I can't find the bluetooth toggle", "guide"), ("open firefox", "act"), ("show me my emails", "act"),
    ("where is the save button? click it", "act"), ("how do I mute this, and then do it for me", "act"),
    ("close this window and open excalidraw", "act"), ("", "act"),
])
def test_intent(text, intent):
    assert classify_intent(text) == intent


def test_costs_model_switch_and_cache_writes():
    c = CostMeter()                                     # terra prices
    c.add_usage({"input_tokens": 1_000_000, "output_tokens": 0})
    assert c.usd == pytest.approx(1.0)
    c.set_prices(0.10, 0.01, 0.50)                      # luna
    c.add_usage({"input_tokens": 1_000_000, "output_tokens": 1_000_000})
    assert c.usd == pytest.approx(1.0 + 0.10 + 0.50)    # earlier tokens keep their old price
    c.set_prices(0.10, 0.01, 0.50)                      # no-op
    c.add_usage({"input_tokens": 1_000_000, "input_tokens_details": {"cache_write_tokens": 1_000_000}})
    assert c.usd == pytest.approx(1.6 + 0.10 * 1.25)    # cache writes billed at 1.25x input
    assert c.input_tokens == 3_000_000


def test_cost_meter_from_config_uses_model_prices():
    m = CostMeter.from_config(Config(action_model="gpt-6-luna"))
    assert (m.in_per_m, m.cached_in_per_m, m.out_per_m) == (0.10, 0.01, 0.50)
