"""Configuration for OpenDive.

Sources, later wins:
  1. built-in defaults (below)
  2. ~/.config/opendive/config.toml   (Windows: %APPDATA%\\opendive\\config.toml; or $OPENDIVE_CONFIG)
  3. environment variables (OPENAI_API_KEY, OPENAI_BASE_URL, OPENDIVE_*)
  4. CLI flags (applied by main.py)
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:  # Python 3.11+
    import tomllib as _toml
except ModuleNotFoundError:  # Python 3.10
    try:
        import tomli as _toml  # type: ignore
    except ModuleNotFoundError:  # pragma: no cover
        _toml = None  # type: ignore

EMBER = "#FF6B4A"
PROVIDERS = ("openai", "gemini")       # Windows has more: platforms/windows/providers.py
CURSOR_MODES = ("auto", "mpx", "snapback", "shared")
IS_WINDOWS = sys.platform == "win32"
# Windows reserves most Win+key shortcuts for itself; Ctrl+Shift+Space is also what ChatGPT's Skydive uses there
DEFAULT_HOTKEY, DEFAULT_TEXT_HOTKEY = (("<Control><Shift>space", "<Control><Alt>space") if IS_WINDOWS else
                                       ("<Ctrl><Alt>space", "<Ctrl><Alt>t") if sys.platform == "darwin" else
                                       ("<Super><Shift>space", "<Super><Shift>t"))

import logging as _logging

_log = _logging.getLogger("opendive.config")


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or (os.environ.get("APPDATA") if IS_WINDOWS else None) \
        or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "opendive"


def config_path() -> Path:
    return Path(os.environ.get("OPENDIVE_CONFIG", str(config_dir() / "config.toml")))


def calibration_path() -> Path:
    return config_dir() / "calibration.json"


@dataclass
class SpeedProfile:
    """Per-mode knobs. 'fastest' trades accuracy checks for latency."""

    reasoning_effort: str          # gpt-6.1-terra: none|low|medium|high|xhigh|max
    model_max_width: int           # screenshots sent to the action model are downscaled to this width
    zoom_refine: bool              # crop-and-refine pass before clicks
    verify_after_action: bool      # look at the next frame and self-correct
    glide_ms: int                  # agent cursor glide duration
    type_delay_ms: int             # per-character delay when typing
    jpeg_quality: int              # 0 = PNG (lossless), otherwise JPEG quality
    settle_ms: int                 # wait after an action batch before grabbing the next frame


SPEED_PROFILES: dict[str, SpeedProfile] = {
    "fastest": SpeedProfile(
        reasoning_effort="none",
        model_max_width=1280,
        zoom_refine=False,
        verify_after_action=True,
        glide_ms=70,
        type_delay_ms=2,
        jpeg_quality=80,
        settle_ms=60,
    ),
    "default": SpeedProfile(
        reasoning_effort="low",
        model_max_width=1600,
        zoom_refine=True,
        verify_after_action=True,
        glide_ms=220,
        type_delay_ms=8,
        jpeg_quality=0,
        settle_ms=180,
    ),
}


@dataclass(frozen=True)
class ModelInfo:
    """Known action models (prices from their developers.openai.com model pages, Dec 2026)."""

    name: str
    label: str
    price_in: float           # USD per 1M input tokens
    price_cached: float       # USD per 1M cached input tokens
    price_out: float          # USD per 1M output tokens
    grounding: str            # default for grounding = "auto": off | snap | marks
    note: str = ""
    recommended: bool = False  # v0.4: "Recommended" badge in the model pickers


KNOWN_MODELS: dict[str, ModelInfo] = {
    "gpt-6.1-terra": ModelInfo("gpt-6.1-terra", "Terra", 1.00, 0.05, 5.00, "off",
                               "precise computer use (default); v0.1 behaviour, no marks", recommended=True),
    "gpt-6-luna": ModelInfo("gpt-6-luna", "Luna", 0.10, 0.01, 0.50, "marks",
                            "10x cheaper; set-of-marks grounding + snapping keep clicks accurate"),
}
GROUNDING_MODES = ("off", "snap", "marks")
CACHE_WRITE_MULTIPLIER = 1.25     # prompt-caching guide: 30-min cache writes cost 1.25x input (GPT-5.6+)




_MAC = sys.platform == "darwin"
GEMINI_ACTIONS = ("elements", "computer_use")


def model_info(name: str) -> ModelInfo | None:
    return KNOWN_MODELS.get((name or "").strip())


def model_label(name: str) -> str:
    mi = model_info(name)
    return mi.label if mi else name


RECOMMENDED_MODEL = "gpt-6.1-terra"


def is_recommended(name: str) -> bool:
    mi = model_info(name)
    return bool(mi and mi.recommended)


def picker_label(name: str) -> str:
    """Model label for menus / pickers: 'Terra  (gpt-6.1-terra)  · Recommended'."""
    mi = model_info(name)
    base = f"{mi.label}  ({name})" if mi else name
    return base + ("  · Recommended" if is_recommended(name) else "")


@dataclass
class Config:
    # --- credentials / endpoints -------------------------------------------------
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"

    # --- models ------------------------------------------------------------------
    live_model: str = "gpt-live-1.2"
    action_model: str = "gpt-6.1-terra"     # cheapest model documented for "precise computer use"
    refine_model: str = ""                  # zoom-refine pass; "" = same as action_model
    voice: str = "marin"
    speed: str = "default"              # "fastest" | "default"
    fast_service_tier: bool = False     # service_tier="priority" (OpenAI "Fast mode", 2x price)

    # --- capture / video ---------------------------------------------------------
    capture_backend: str = "auto"       # auto | mss | ffmpeg
    capture_fps: int = 8               # local capture rate (feeds the engine and the video track)
    # GPT-Live bills video per minute *while shared* (fps does not change the price), so cost is cut by
    # (a) speech-wake standby when nobody talks and (b) pausing the video track when idle.
    video_fps: int = 5                  # fps while the agent is acting / user is talking
    video_fps_idle: int = 1             # fps when idle (bandwidth/CPU)
    video_max_width: int = 1024         # resolution while active
    video_idle_width: int = 768         # resolution when idle
    video_pause_after_idle_s: int = 45  # stop sending video after this long idle (0 = never); resumes on speech
    live_idle_timeout_s: int = 30       # speech wake policy: standby after N s of silence (0 = always active)
    live_transport: str = "auto"        # "auto" (WebRTC, else WebSocket) | "webrtc" | "websocket" (network blocks UDP)
    monitor: int = 0                    # 0 = whole virtual screen (all monitors), N = monitor N only
    draw_pointer_in_video: bool = True

    # --- audio -------------------------------------------------------------------
    input_device: str | None = None     # sounddevice name/index; None = system default
    output_device: str | None = None
    acknowledge_delegations: bool = True  # let GPT-Live say a short "on it"

    # --- behaviour ---------------------------------------------------------------
    max_steps: int = 60                 # action-model turns per task
    max_task_seconds: int = 600
    api_safety_checks: str = "ask"      # OpenAI pending_safety_checks: "ask" (yes/no) | "acknowledge" (never pause)
    use_atspi: bool = True              # snap clicks to accessible element bounds when available
    hotkey: str = DEFAULT_HOTKEY
    text_hotkey: str = DEFAULT_TEXT_HOTKEY
    show_cost_pill: bool = True
    accent: str = EMBER

    # --- prices (USD) for the session-cost pill. From developers.openai.com/api/docs/pricing (Dec 2026)
    price_live_audio_per_min: float = 0.05    # gpt-live-1.2 active audio
    price_live_video_per_min: float = 0.02    # extra while video is shared
    price_live_standby_per_min: float = 0.02  # standby (speech wake policy, nobody talking)
    price_action_in_per_m: float = 1.00       # gpt-6.1-terra input (set these if you change action_model)
    price_action_cached_in_per_m: float = 0.05
    price_action_out_per_m: float = 5.00

    # --- v0.2 ----------------------------------------------------------------------
    # models offered in the tray / pill menu (any model with the Responses `computer` tool works)
    models: list = field(default_factory=lambda: ["gpt-6.1-terra", "gpt-6-luna"])
    # Grounding layer: "auto" (per model: off for terra, marks for luna, snap for others), "off" (v0.1 behaviour),
    # "snap" (snap clicks to detected elements), "marks" (snap + numbered set-of-marks image + click_element tool)
    grounding: str = "auto"
    grounding_per_model: dict = field(default_factory=dict)   # e.g. {"gpt-6-luna" = "marks"}
    use_ocr: bool = True                # tesseract text boxes (apt: tesseract-ocr; pip: pytesseract)
    use_cv: bool = True                 # OpenCV contour boxes for icons/buttons (pip: opencv-python-headless)
    max_marks: int = 60
    grounding_budget_ms: int = 400      # max wait for marks before sending a screenshot
    snap_rival_ratio: float = 3.0       # v0.3: near-miss snapping ignores clearly farther rivals (0 = v0.2 policy)
    zoom_refine_policy: str = "smart"   # "smart": skip when snapped to an element; "always": v0.1 behaviour
    reply_mode: str = "bubbles"         # "bubbles" (silent, on-screen) | "voice" (spoken, v0.1) | "both"
    guide_timeout_s: float = 8.0        # guide annotations fade after this unless pinned
    guide_enforce: bool = True          # "show me where X is" never clicks/types
    overlay_renderer: str = "auto"      # "auto" (skia if installed) | "cairo" (basic v0.1 renderer)
    overlay_max_fps: int = 60
    overlay_idle_fps: int = 15
    overlay_scale: float = 1.0          # make the orb/pill bigger (1.25, 1.5 ...)
    explicit: frozenset = field(default_factory=frozenset, repr=False, compare=False)  # keys set by file/env
    prices_for: str = ""                # model the configured price_action_* values belong to
    load_warnings: list = field(default_factory=list, repr=False, compare=False)

    # --- v0.3 ------------------------------------------------------------------------
    provider: str = "gemini" if _MAC else "openai"      # "openai" | "gemini" (Gemini REPLACES OpenAI entirely when chosen)
    providers: dict = field(default_factory=dict)       # Windows: {"anthropic": {"api_key", "model", ...}} from the [anthropic] ... tables
    gemini_api_key: str = ""            # or [gemini] api_key, or env GEMINI_API_KEY / GOOGLE_API_KEY
    gemini_live_model: str = "gemini-live-1"          # Live API (BidiGenerateContent, google-genai SDK)
    gemini_action_model: str = "gemini-helium"        # Computer Use tool (ENVIRONMENT_DESKTOP)
    gemini_models: list = field(default_factory=lambda: ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"])
    gemini_refine_model: str = ""       # zoom-refine model for Gemini ("" = same as gemini_action_model)
    gemini_voice: str = ""              # Live prebuilt voice ("" = model default)
    gemini_video_fps: float = 1.0       # Live API takes JPEG frames at <= 1 fps
    price_gemini_in_per_m: float = 0.0  # USD per 1M tokens for the cost pill (0 = show tokens instead)
    price_gemini_out_per_m: float = 0.0
    gemini_max_retries: int = 4         # 429 / RESOURCE_EXHAUSTED retries (free tier) with backoff
    # "elements": quick models pick numbered on-screen elements (1-3 s a step); "computer_use": Gemini Computer Use
    gemini_actions: str = "elements" if _MAC else "computer_use"
    gemini_elements_model: str = "gemini-3.5-flash-lite"
    gemini_elements_models: list = field(default_factory=lambda: [      # menu, and fallbacks when one is busy
        "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-4-hydrogen"])
    live_auto_off_s: int = 180 if _MAC else 0     # Gemini: close the microphone after this long without activity (0 = never)
    # speed
    early_start: bool = True            # act on the live partial transcript ("open youtube, ummm...")
    fast_path: bool = True              # instant local commands (open firefox/url, scroll, press enter, volume...)
    browser: str = ""                   # "" = xdg-open default browser; or a command e.g. "firefox"
    warm_connections: bool = True       # keep HTTP connections to the action model warm while you speak
    precompute_marks: bool = True       # compute set-of-marks in the background while you speak
    # cursor
    # cost (see tiers.py): "" / "best" = action_model for everything; "balanced" = Luna for questions and tools, the
    # action model as soon as something has to be clicked; "saver" = Luna first, the action model when it gets stuck
    cost_mode: str = ""
    live_video: bool = True             # stream the screen to GPT-Live (+$0.02/min); the action model looks for itself
    live_end_idle_s: int = 0            # end the voice session after this long without use (0 = stay on standby)
    speech_pause: str = "normal"        # how long you may pause while speaking: "short" | "normal" | "long"
    speech_language: str = ""           # Windows: two-letter codes ("de,en"); "" = the languages set up in Windows
    voice_service: str = ""             # Windows: openai | groq | mistral | gemini listens when the provider cannot; "" = automatic
    reply_language: str = ""            # Windows: two-letter code; "" = the language of the request
    speech_words: list = field(default_factory=list)      # Windows: names and words that are often misheard
    mic_cleanup: bool = True            # Windows: noise and echo filters, and turns a quiet microphone up
    allow_commands: bool = True         # Windows: PowerShell commands; each one is shown and asked for
    close_to_tray: bool = False         # Windows: closing the window keeps OpenDive running next to the clock
    private_apps: list = field(default_factory=lambda: ["1Password", "Bitwarden", "KeePass", "KeePassXC", "Dashlane",
                                                        "LastPass", "Proton Pass"])   # Windows: blacked out in every picture
    cursor_mode: str = "snapback"       # snapback (default since 0.3.1: Ember cursor drawn by the overlay, real pointer borrowed + restored) | auto/mpx (experimental MPX second pointer; can break keyboard focus in GTK apps) | shared
    cursor_fallback_apps: list = field(default_factory=lambda: ["Wine", "steam", "java", "VirtualBox Machine"])
    # cpu
    video_encoder: str = "auto"         # auto (VAAPI h264 on Intel iGPU, else software) | vaapi | software | hardware (Windows: try the GPU)
    vaapi_device: str = "/dev/dri/renderD128"
    video_on_change: bool = True        # send video frames only when the screen changed (+1 keyframe/s)
    capture_damage: bool = True         # XDamage-driven capture: no grabs while nothing on screen changes
    overlay_idle_animation: bool = True  # breathing orb while idle (cached sprites); false = 0 fps when idle
    settings_first_run_done: bool = False

    # --- v0.4 ------------------------------------------------------------------------
    daily_spend_cap_usd: float = 0.0 if IS_WINDOWS else 2.00   # stop + refuse new tasks once today's spend reaches this (0 = off)
    daily_token_cap: int = 2_000_000    # same, in tokens, for Gemini without configured prices (0 = off)
    settings_theme: str = "system"      # settings app: system (GTK prefer-dark / XFCE theme) | light | dark
    palette_hotkey: str = "<Ctrl><Alt>p" if _MAC else "" if IS_WINDOWS else "<Super>space"  # Windows: part of the text box;
    # command palette (typed box); also in the tray menu
    check_updates: bool = True          # Mac download: ask GitHub once a day for a new version
    live_plan: bool = True              # multi-step tasks show a tiny checklist under the pill
    teach_screenshot_interval_s: float = 2.0  # teach mode: periodic screenshots while recording
    wayland_input: str = "auto"         # Wayland: auto (RemoteDesktop portal, else uinput) | portal | uinput
    wayland_overlay: str = "auto"       # Wayland: auto (layer-shell, else XWayland) | layer-shell | xwayland

    debug: bool = False

    @property
    def profile(self) -> SpeedProfile:
        return SPEED_PROFILES.get(self.speed, SPEED_PROFILES["default"])

    def merged(self, **overrides: Any) -> "Config":
        clean = {k: v for k, v in overrides.items() if v is not None}
        return dataclasses.replace(self, **clean)


_FIELDS = {f.name: f for f in dataclasses.fields(Config)}


_DEFAULTS: dict = {}


def _coerce(name: str, raw: Any) -> Any:
    if not _DEFAULTS:
        _DEFAULTS.update({f.name: getattr(Config(), f.name) for f in dataclasses.fields(Config)})
    default = _DEFAULTS[name]
    if isinstance(default, list):
        if isinstance(raw, str):
            return [p.strip() for p in raw.split(",") if p.strip()]
        return [str(p) for p in raw]
    if isinstance(default, dict):
        if isinstance(raw, str):
            return dict(json.loads(raw))
        return dict(raw)
    if isinstance(default, bool):
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return bool(raw)
    if isinstance(default, int) and not isinstance(default, bool):
        if isinstance(raw, bool):
            raise ValueError("bool for int")
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    if isinstance(default, str) and not isinstance(raw, str):
        if isinstance(raw, (dict, list)):
            raise ValueError("table for string")
        return str(raw)
    return raw


def real_key(key: str) -> str:
    """An API key as the user means it: the "sk-..." placeholder of the sample config counts as no key."""
    k = (key or "").strip()
    return "" if k.rstrip(".") in ("sk-", "sk") or k.endswith("...") else k


class ConfigError(Exception):
    pass


def load_config(path: Path | None = None, env: dict[str, str] | None = None, strict: bool = False) -> Config:
    """Load config. A bad value (or a broken file) never crashes the app: it is skipped with a warning
    (collected in cfg.load_warnings) unless strict=True."""
    env = dict(os.environ) if env is None else env
    data: dict[str, Any] = {}
    warnings: list[str] = []
    p = path or config_path()
    raw: dict = {}
    if p.exists() and _toml is not None:
        try:
            with open(p, "rb") as fh:
                raw = _toml.load(fh)
        except (OSError, ValueError) as e:          # tomllib.TOMLDecodeError is a ValueError
            if strict:
                raise ConfigError(f"{p}: {e}") from e
            warnings.append(f"could not read {p} ({e}); using defaults")
            raw = {}
    # allow both flat keys and an [opendive] table; also [openai] api_key / [gemini] api_key
    flat = dict(raw.get("opendive", {})) if isinstance(raw.get("opendive"), dict) else {}
    flat.update({k: v for k, v in raw.items() if not isinstance(v, dict)})
    if isinstance(raw.get("openai"), dict):
        for k in ("api_key", "base_url"):
            if k in raw["openai"]:
                flat[k] = raw["openai"][k]
    if isinstance(raw.get("gemini"), dict):
        g = raw["gemini"]
        if "api_key" in g:
            flat["gemini_api_key"] = g["api_key"]
        for k, v in g.items():
            if k != "api_key" and ("gemini_" + k) in _FIELDS:
                flat.setdefault("gemini_" + k, v)
    more = _more_providers()
    tables = {}
    for name, p in more.items():
        t = dict(raw[name]) if isinstance(raw.get(name), dict) else {}
        if p.env and env.get(p.env):
            t["api_key"] = env[p.env]
        if "api_key" in t:
            t["api_key"] = real_key(str(t["api_key"]))
        if t:
            tables[name] = t
    def put(k, v, src):
        try:
            data[k] = _coerce(k, v)
        except (TypeError, ValueError) as e:
            if strict:
                raise ConfigError(f"{src}: bad value for {k}: {v!r}") from e
            warnings.append(f"ignoring bad value for {k} in {src}: {v!r}")
    if "daily_limit_usd" in flat:                  # what the Windows port called it before 0.5
        flat.setdefault("daily_spend_cap_usd", flat["daily_limit_usd"])
    for k, v in flat.items():
        if k in _FIELDS and k not in ("explicit", "prices_for", "load_warnings", "providers"):
            put(k, v, str(p))
    if env.get("OPENAI_API_KEY"):
        data["api_key"] = env["OPENAI_API_KEY"]
    if env.get("OPENAI_BASE_URL"):
        data["base_url"] = env["OPENAI_BASE_URL"]
    gkey = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
    if gkey:
        data["gemini_api_key"] = gkey
    for name in _FIELDS:
        if name in ("explicit", "prices_for", "load_warnings", "providers"):
            continue
        ev = env.get("OPENDIVE_" + name.upper())
        if ev is not None:
            put(name, ev, "OPENDIVE_" + name.upper())
    for k in ("api_key", "gemini_api_key"):
        if k in data:
            data[k] = real_key(data[k])
    explicit = frozenset(data)
    cfg = Config(**data)
    cfg.providers = tables
    cfg.explicit = explicit
    cfg.load_warnings = warnings
    for w in warnings:
        _log.warning(w)
    if any(k.startswith("price_action_") for k in explicit):
        cfg.prices_for = cfg.action_model
    if cfg.speed not in SPEED_PROFILES:
        cfg.speed = "default"
    if cfg.provider not in PROVIDERS and cfg.provider not in more:
        warnings.append(f"unknown provider {cfg.provider!r}; using openai")
        cfg.provider = "openai"
    if cfg.settings_theme not in ("system", "light", "dark"):
        cfg.settings_theme = "system"
    if cfg.daily_spend_cap_usd < 0:
        cfg.daily_spend_cap_usd = 0.0
    if cfg.cursor_mode not in CURSOR_MODES:
        cfg.cursor_mode = "snapback"
    if cfg.gemini_actions not in GEMINI_ACTIONS:
        warnings.append(f"unknown gemini_actions {cfg.gemini_actions!r}; using the default")
        cfg.gemini_actions = Config.gemini_actions
    if cfg.action_model and cfg.action_model not in cfg.models:
        cfg.models = list(cfg.models) + [cfg.action_model]
    if cfg.gemini_action_model and cfg.gemini_action_model not in cfg.gemini_models:
        cfg.gemini_models = list(cfg.gemini_models) + [cfg.gemini_action_model]
    for k in ("capture_fps", "video_fps", "video_fps_idle", "overlay_max_fps", "max_steps"):
        if getattr(cfg, k) < 1:
            setattr(cfg, k, 1)
    return cfg


def _more_providers() -> dict:
    if not IS_WINDOWS:
        return {}
    from .platforms.windows.providers import PROVIDERS as more

    return more


def has_key(cfg: "Config") -> bool:
    """Is there an API key for the selected provider?"""
    if cfg.provider in _more_providers():
        from .platforms.windows.providers import ready

        return ready(cfg)
    return bool(cfg.gemini_api_key if cfg.provider == "gemini" else cfg.api_key)


def grounding_mode(cfg: "Config", model: str | None = None) -> str:
    """Effective grounding mode for a model: per-model table > global setting > model default."""
    model = model or cfg.action_model
    per = (cfg.grounding_per_model or {}).get(model)
    if per in GROUNDING_MODES:
        return per
    if cfg.grounding in GROUNDING_MODES:
        return cfg.grounding
    mi = model_info(model)
    return mi.grounding if mi else "snap"


def action_prices(cfg: "Config", model: str | None = None) -> tuple[float, float, float]:
    """(input, cached input, output) USD per 1M tokens for the action model.

    Prices you set in config.toml win for the model they were set for (or any unknown model);
    otherwise the known model table is used, so switching Terra <-> Luna keeps the cost pill right.
    """
    model = model or cfg.action_model
    mine = (cfg.price_action_in_per_m, cfg.price_action_cached_in_per_m, cfg.price_action_out_per_m)
    mi = model_info(model)
    if cfg.prices_for and (cfg.prices_for == model or mi is None):
        return mine
    if mi is not None:
        return mi.price_in, mi.price_cached, mi.price_out
    return mine


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(str(v))          # basic TOML string (JSON escaping is TOML-compatible)


def _replace(src: str, dst: Path) -> None:
    """os.replace; on Windows it fails for a moment while another process (settings window) reads the file."""
    for attempt in range(20):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not IS_WINDOWS or attempt == 19:
                raise
            time.sleep(0.05)


def persist_settings(updates: dict[str, Any], path: Path | None = None, table: str = "opendive") -> Path:
    """Write `updates` into config.toml's [opendive] table, keeping every other line and comment.

    Existing keys are replaced in place (trailing comments kept), missing keys are added right after
    the [opendive] header (or a new table is appended). The result is re-parsed before it replaces
    the file, so a write can never leave you with a broken config. Permissions are preserved (600).
    """
    p = path or config_path()
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    lines = text.splitlines()
    header = next((i for i, l in enumerate(lines) if re.match(r"^\s*\[" + re.escape(table) + r"\]\s*(#.*)?$", l)), None)
    if header is None and table != "opendive":
        start = end = len(lines)
    elif header is None:
        # v0.1 also accepted flat top-level keys: update those in place if present, else add a table
        first_table = next((i for i, l in enumerate(lines) if re.match(r"^\s*\[", l)), len(lines))
        start, end = 0, first_table
    else:
        start = header + 1
        end = next((i for i in range(start, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
    missing = []
    for key, val in updates.items():
        rx = re.compile(r"^(\s*)" + re.escape(key) + r"(\s*=\s*)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^#]*?)(\s*#.*)?$")
        for i in range(start, end):
            m = rx.match(lines[i])
            if m:
                lines[i] = f"{m.group(1)}{key}{m.group(2)}{_toml_value(val)}{m.group(4) or ''}"
                break
        else:
            missing.append(f"{key} = {_toml_value(val)}")
    if missing:
        if header is not None:
            lines[header + 1:header + 1] = missing
        else:
            if lines and lines[-1].strip():
                lines.append("")
            lines += [f"[{table}]"] + missing
    new = "\n".join(lines) + "\n"
    if _toml is not None:
        _toml.loads(new)                       # raises on a broken result -> nothing is written
    p.parent.mkdir(parents=True, exist_ok=True)
    mode = (os.stat(p).st_mode & 0o777) if p.exists() else 0o600
    fd, tmp = tempfile.mkstemp(prefix=".config.", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new)
        os.chmod(tmp, mode)
        _replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p


V03_NEW_KEYS = ("provider", "early_start", "fast_path", "warm_connections", "precompute_marks", "cursor_mode",
                "video_encoder", "video_on_change", "capture_damage", "overlay_idle_animation", "gemini_live_model",
                "gemini_action_model")
V04_NEW_KEYS = ("daily_spend_cap_usd", "settings_theme", "palette_hotkey", "live_plan")
THEMES = ("system", "light", "dark")


def migrate_config(path: Path | None = None) -> list[str]:
    """Upgrade helper (install.sh): add the v0.3 / v0.4 keys that are missing, with their defaults.

    Never changes a value that is already in the file and never touches comments or other tables.
    Returns the keys that were added."""
    p = path or config_path()
    if not p.exists() or _toml is None:
        return []
    try:
        raw = _toml.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return []                               # broken file: leave it alone, doctor reports it
    have = set(raw.get("opendive", {}) if isinstance(raw.get("opendive"), dict) else {})
    have |= {k for k, v in raw.items() if not isinstance(v, dict)}
    defaults = Config()
    missing = {k: getattr(defaults, k) for k in (*V03_NEW_KEYS, *V04_NEW_KEYS) if k not in have}
    if missing:
        persist_settings(missing, p)
    return list(missing)


SAMPLE_CONFIG = """# ~/.config/opendive/config.toml
# Your OpenAI API key (or export OPENAI_API_KEY instead). Keep this file private: chmod 600.
[openai]
api_key = "sk-..."

[opendive]
speed = "default"          # "fastest" or "default"
live_model = "gpt-live-1.2"
# Action model. gpt-6.1-terra ($1 in / $5 out per 1M tokens) is the cheapest model OpenAI documents for
# "precise computer use". gpt-6-luna is 10x cheaper ($0.10 / $0.50) and supports the computer tool, but is
# not marketed for precise clicking: try it with `opendive calibrate --action-model gpt-6-luna` and compare
# the reported raw click error before switching. If you switch, also set the price_action_* values.
action_model = "gpt-6.1-terra"
refine_model = ""          # zoom-refine model ("" = same as action_model)
voice = "marin"
capture_fps = 8
video_fps = 5              # while active
video_fps_idle = 1
video_pause_after_idle_s = 45
live_idle_timeout_s = 30   # standby billing ($0.02/min) when nobody speaks
live_transport = "auto"    # auto | webrtc | websocket (for networks that block UDP; Live then gets no video)
monitor = 0                # 0 = all monitors
show_cost_pill = true
hotkey = "{hotkey}"
# --- v0.2 ---
models = ["gpt-6.1-terra", "gpt-6-luna"]   # offered in the tray / right-click pill menu
grounding = "auto"         # auto | off | snap | marks  (auto: off for terra, marks for luna)
reply_mode = "bubbles"     # bubbles (silent, on screen) | voice | both
guide_timeout_s = 8
# --- v0.3 ---
provider = "{provider}"        # "openai" or "gemini" (Gemini replaces OpenAI entirely; key in [gemini] below)
early_start = true         # start acting on the live partial transcript
fast_path = true           # instant local commands: open firefox / youtube / <url>, scroll, press enter, volume...
cursor_mode = "snapback"   # snapback (default) | mpx (experimental, can block typing in some apps) | shared
video_encoder = "auto"     # auto (Intel VAAPI if available) | vaapi | software
video_on_change = true
capture_damage = true
overlay_idle_animation = true
# --- v0.4 ---
daily_spend_cap_usd = {cap} # stop and refuse new tasks once today's spend reaches this (0 = off)
settings_theme = "system"  # system | light | dark  (settings window)
palette_hotkey = "{palette}"   # command palette
check_updates = true       # mac download: ask github once a day for a new version
live_plan = true           # checklist under the pill for multi-step tasks

[gemini]
api_key = ""               # or export GEMINI_API_KEY=...
""".replace("{hotkey}", Config.hotkey).replace("{provider}", Config.provider).replace("{palette}", Config.palette_hotkey).replace(
    "{cap}", f"{Config.daily_spend_cap_usd:.2f}")


def write_sample_config(path: Path | None = None) -> Path:
    p = path or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(SAMPLE_CONFIG, encoding="utf-8")
        os.chmod(p, 0o600)
    return p
