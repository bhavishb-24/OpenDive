"""The AI companies OpenDive can work with on Windows besides OpenAI and Gemini, and how to talk to each of them.

Claude is called with Anthropic's own library. The others (and programs on this PC, like Ollama) speak the format of
OpenAI's chat completions, each with small differences: `Chat` leaves out what a server refuses and remembers it.
Model names change every few weeks, so the list comes from the provider; the names here are only what is tried first.

    [opendive]
    provider = "anthropic"
    [anthropic]
    api_key = "..."          # or the environment variable named below
    model = "claude-opus-5-6"
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import threading
from dataclasses import dataclass
from types import SimpleNamespace as NS
from typing import Any

log = logging.getLogger("opendive.windows.providers")


@dataclass(frozen=True)
class Provider:
    name: str
    label: str                                     # what the user calls it
    env: str                                       # environment variable with the key
    keys_url: str = ""
    base_url: str = ""
    prefer: tuple[str, ...] = ()                   # patterns, best first; the newest match is taken
    fallback: str = ""                             # when the list cannot be read
    local: bool = False                            # runs on this PC: no key, no cost
    old_limit: bool = False                        # calls it max_tokens
    note: str = ""


PROVIDERS = {p.name: p for p in (
    Provider("anthropic", "Claude (Anthropic)", "ANTHROPIC_API_KEY", "https://platform.claude.com/settings/keys",
             prefer=(r"claude-opus-5-6$", r"claude-opus-", r"claude-"), fallback="claude-opus-5-6",
             note="Opus is the most careful. Sonnet costs half of it, Haiku a small part. Opus 5.6 needs an Anthropic account that "
                  "keeps data for 30 days, which is the normal setting."),
    Provider("xai", "Grok (xAI)", "XAI_API_KEY", "https://console.x.ai", "https://api.x.ai/v1",
             (r"grok-4\.[6-9]$", r"grok-[5-9][\d.]*$", r"grok-4"), "grok-4.7"),
    Provider("mistral", "Mistral", "MISTRAL_API_KEY", "https://console.mistral.ai/api-keys", "https://api.mistral.ai/v1",
             (r"mistral-large-latest$", r"mistral-medium-latest$", r"mistral-(?:large|medium)"), "mistral-large-latest",
             old_limit=True, note="Its key also understands your voice."),
    Provider("groq", "Groq", "GROQ_API_KEY", "https://console.groq.com/keys", "https://api.groq.com/openai/v1",
             (r"qwen/qwen3\.\d+-27b", r"vision|-vl|scout|maverick|muse", r"qwen/"), "qwen/qwen3.8-27b",
             note="Very fast, open models. Its key also understands your voice, for very little money."),
    Provider("deepseek", "DeepSeek", "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys", "https://api.deepseek.com/v1",
             (r"deepseek-flash$", r"vision", r"flash"), "deepseek-flash", old_limit=True),
    Provider("openrouter", "OpenRouter (hundreds of models)", "OPENROUTER_API_KEY", "https://openrouter.ai/settings/keys",
             "https://openrouter.ai/api/v1", (r"^anthropic/claude-opus-5", r"^openai/gpt-6", r"^google/gemini", r"^x-ai/grok-4"),
             "openrouter/auto", note="One key for the models of nearly every company."),
    Provider("ollama", "Ollama (on this PC, free)", "", "https://ollama.com/download", "http://localhost:11434/v1",
             (r"qwen3\.\d.*", r"qwen3-vl", r"gemma|mistral-small|llava|vl\b"), "qwen3-vl:8b", local=True, old_limit=True,
             note="Nothing leaves your PC. It needs a good graphics card, and a model that sees pictures and uses tools, "
                  "for example: ollama pull qwen3-vl:8b"),
    Provider("custom", "Another one (own address)", "", "", "http://localhost:1234/v1", (r"vl\b|vision",), "", old_limit=True,
             note="Anything that speaks OpenAI's format, for example LM Studio on this PC. The address usually ends in /v1."),
)}
LABELS = {"openai": "OpenAI", "gemini": "Gemini", **{n: p.label.split(" (")[0] for n, p in PROVIDERS.items()}, "custom": "The AI server"}

# USD per 1M tokens: input, input from the cache, output. Without a price OpenDive counts tokens instead of dollars.
PRICES = (("claude-fable-5-2", (8, 0.2, 40)), ("claude-opus-5-6", (4, 0.2, 20)), ("claude-opus-5-5", (4, 0.2, 20)),
          ("claude-sonnet-5-6", (2, 0.1, 10)), ("claude-sonnet-5-5", (2, 0.1, 10)), ("claude-haiku-5-5", (0.1, 0.01, 0.5)),
          ("grok-4.7", (2, 2, 6)), ("grok-4.6", (2, 2, 6)))
# in lists of models: what makes pictures, sound or numbers instead of answers
_NOT_CHAT = re.compile(r"embed|whisper|tts|speech|transcri|voxtral|moderat|guard|rerank|\bocr\b|imagine|image|video|orpheus|realtime|audio|"
                       r"codestral|devstral|safety", re.I)


def is_more(name: str) -> bool:
    return name in PROVIDERS


def settings(cfg, name: str | None = None) -> dict:
    return (cfg.providers or {}).get(name or cfg.provider) or {}


def base_url(cfg, name: str) -> str:
    return str(settings(cfg, name).get("base_url") or PROVIDERS[name].base_url)


def on_this_pc(name: str, url: str) -> bool:
    return PROVIDERS[name].local or bool(re.match(r"https?://(?:localhost|127\.|\[::1\])", url))


def ready(cfg, name: str | None = None) -> bool:
    """Is everything there to use it?"""
    name = name or cfg.provider
    s = settings(cfg, name)
    if name == "custom" or PROVIDERS[name].local:
        return bool(s.get("model") or s.get("api_key"))
    return bool(s.get("api_key"))


def model(cfg, name: str | None = None) -> str:
    name = name or cfg.provider
    return str(settings(cfg, name).get("model") or PROVIDERS[name].fallback)


def models(cfg, name: str | None = None) -> list[str]:
    """For the menus: the list of the last check, the one in use always included."""
    return list(dict.fromkeys(m for m in (model(cfg, name), *(settings(cfg, name).get("models") or [])) if m))


def prices(cfg) -> tuple[float, float, float] | None:
    s, m = settings(cfg), model(cfg)
    try:
        if s.get("price_in") or s.get("price_out"):
            return float(s.get("price_in") or 0), float(s.get("price_cached") or s.get("price_in") or 0), float(s.get("price_out") or 0)
    except (TypeError, ValueError):
        pass
    if on_this_pc(cfg.provider, base_url(cfg, cfg.provider)):
        return 0.0, 0.0, 0.0
    if cfg.provider in ("anthropic", "xai"):
        return next((p for name, p in PRICES if m.startswith(name)), None)
    return None


# --------------------------------------------------------------------------- one question, one answer

class Refused(RuntimeError):
    """The answer is an explanation for the user, not a technical error."""


class Chat:
    """complete(model, messages, tools) in OpenAI's format, for one provider."""

    def __init__(self, name: str, key: str, url: str = "", client: Any = None):
        """client: for tests"""
        self.p = PROVIDERS[name]
        self.url = (url or self.p.base_url).strip().rstrip("/")
        self.local = on_this_pc(name, self.url)
        self.timeout = 180.0 if self.local else 45.0            # a local model may have to be loaded first
        self.client = client if client is not None else self._make(key)
        self._without: dict[str, set[str]] = {}                 # model -> parameters its server refused

    def _make(self, key: str) -> Any:
        import httpx
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient

        http = DefaultAsyncHttpxClient(limits=httpx.Limits(max_connections=20, max_keepalive_connections=8, keepalive_expiry=300.0))
        return AsyncOpenAI(api_key=key or "none", base_url=self.url, max_retries=0, http_client=http, timeout=self.timeout)

    def _params(self, model: str, effort: str) -> dict:
        without = self._without.get(model, set())
        kw = {"tool_choice": "auto" if "tool_choice" in without else "required", "temperature": 0.2, "reasoning_effort": effort,
              "max_tokens" if self.p.old_limit or "max_completion_tokens" in without else "max_completion_tokens": 4000}
        return {k: v for k, v in kw.items() if k not in without or k == "tool_choice"}

    async def complete(self, model: str, messages: list, tools: list, effort: str = "low") -> Any:
        while True:
            kw = self._params(model, effort)
            try:
                return await self._send(model, messages, tools, kw)
            except Exception as e:
                if not self._drop_one(model, kw, e):
                    raise

    async def _send(self, model: str, messages: list, tools: list, kw: dict) -> Any:
        return await self.client.chat.completions.create(model=model, messages=messages, tools=tools, **kw)

    ORDER = ("reasoning_effort", "temperature", "tool_choice", "max_completion_tokens", "max_tokens")

    def _drop_one(self, model: str, kw: dict, e: Exception) -> bool:
        """After "I don't know this parameter": leave it out from now on. False = the error is about something else."""
        text = str(e).lower()
        if getattr(e, "status_code", None) not in (400, 422) or re.search(r"credit|billing|context.length|too long", text):
            return False
        gone = self._without.setdefault(model, set())
        left = [k for k in self.ORDER if k in kw and k not in gone]
        named = [k for k in left if k in text or k.replace("_", " ") in text or k == "reasoning_effort" and "reasoning" in text
                 or k == "reasoning_effort" and "thinking" in text]
        if not named and _no_pictures(text):
            return False
        if not (named or left):
            return False
        gone.add((named or left)[0])
        log.info("%s: without %s (%s)", model, (named or left)[0], text[:120])
        return True

    async def ready(self) -> None:
        pass

    async def models(self) -> list[str]:
        """What can be chosen: models that see pictures and use tools, as far as the provider says so."""
        page = await self.client.models.list()
        out = []
        for m in getattr(page, "data", None) or []:
            d = m if isinstance(m, dict) else m.model_dump() if hasattr(m, "model_dump") else vars(m)
            sees = (d.get("architecture") or {}).get("input_modalities")                                    # OpenRouter
            does = d.get("supported_parameters")
            can = d.get("capabilities") if isinstance(d.get("capabilities"), dict) else {}                  # Mistral
            if sees and "image" not in sees or does and "tools" not in does or can.get("vision") is False \
                    or can.get("function_calling") is False or d.get("active") is False or not d.get("id"):
                continue
            if sees or can or not _NOT_CHAT.search(d["id"]):
                out.append(str(d["id"]))
        return sorted(dict.fromkeys(out))


class Claude(Chat):
    """The same for Claude, with Anthropic's library."""

    ORDER = ("fallbacks", "output_config")
    _client = None

    @property
    def client(self) -> Any:
        """Made on first use: loading the library takes seconds on a slow PC."""
        if self._client is None:
            self._client = self._build()
        return self._client

    @client.setter
    def client(self, c: Any) -> None:
        self._client = c

    async def ready(self) -> None:
        if self._client is None:
            await asyncio.to_thread(__import__, "anthropic")

    FALLBACK_BETA = "server-side-fallback-2026-07-01"
    HAS_FALLBACK = re.compile(r"claude-(?:opus|sonnet|fable)-5-[56]|claude-opus-5$|claude-fable-5-[12]")

    def _make(self, key: str) -> Any:
        self._key = key
        threading.Thread(target=self._load, name="opendive-anthropic", daemon=True).start()

    @staticmethod
    def _load() -> None:
        try:
            import anthropic  # noqa: F401
        except ImportError as e:
            log.error("Claude needs the anthropic package: %s", e)

    def _build(self) -> Any:
        from anthropic import AsyncAnthropic

        # the environment may hold the sign-in of another tool; only the key the user gave OpenDive is used
        return AsyncAnthropic(api_key=self._key, max_retries=0, timeout=self.timeout, **({"base_url": self.url} if self.url else {}))

    def _params(self, model: str, effort: str) -> dict:
        without = self._without.get(model, set())
        kw: dict[str, Any] = {} if "haiku-4" in model else {"output_config": {"effort": effort}}
        if self.HAS_FALLBACK.search(model):                      # a request it declines by mistake goes to another Claude model
            kw["fallbacks"] = "default"
        return {k: v for k, v in kw.items() if k not in without}

    async def _send(self, model: str, messages: list, tools: list, kw: dict) -> Any:
        await self.ready()
        system, said = "", []
        for m in messages:
            if m["role"] == "system":
                system += m["content"]
                continue
            said.append({"role": m["role"], "content": m["content"] if isinstance(m["content"], str) else [_block(c) for c in m["content"]]})
        kw = dict(kw)
        if "fallbacks" in kw:
            kw["betas"] = [self.FALLBACK_BETA]
        r = await self.client.beta.messages.create(
            model=model, max_tokens=8000, messages=said,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}] if system else [],
            tools=[{"name": t["function"]["name"], "description": t["function"]["description"],
                    "input_schema": t["function"]["parameters"]} for t in tools], **kw)
        if r.stop_reason == "refusal":
            raise Refused("Claude declined this request.")
        text = " ".join(b.text for b in r.content if b.type == "text").strip()
        calls = [NS(id=b.id, function=NS(name=b.name, arguments=json.dumps(b.input))) for b in r.content if b.type == "tool_use"]
        if calls and r.stop_reason != "tool_use":                # cut off: the last call may be incomplete
            raise Refused("Claude's answer was cut off. Please try again.")
        u = r.usage
        read, wrote = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
        usage = NS(prompt_tokens=u.input_tokens + read + wrote, completion_tokens=u.output_tokens,
                   prompt_tokens_details=NS(cached_tokens=read, cache_write_tokens=wrote))
        return NS(choices=[NS(message=NS(content=text, tool_calls=calls or None))], usage=usage)

    async def models(self) -> list[str]:
        await self.ready()
        out = []
        async for m in self.client.models.list(limit=100):
            caps = m.capabilities
            if caps is None or caps.image_input.supported:
                out.append(m.id)
        return out                                               # newest first


def _block(c: dict) -> dict:
    if c["type"] != "image_url":
        return {"type": "text", "text": c["text"]}
    head, data = c["image_url"]["url"].split(",", 1)
    return {"type": "image", "source": {"type": "base64", "media_type": head[5:].split(";")[0], "data": data}}


def make_chat(name: str, key: str, url: str = "", client: Any = None) -> Chat:
    return (Claude if name == "anthropic" else Chat)(name, key, url, client)


def chat_for(cfg) -> Chat:
    s = settings(cfg)
    return make_chat(cfg.provider, str(s.get("api_key") or ""), str(s.get("base_url") or ""))


# --------------------------------------------------------------------------- what went wrong, in plain words

def _no_pictures(text: str) -> bool:
    return bool(re.search(r"image|vision|multimodal|modalit|picture", text, re.I))


def explain(name: str, e: BaseException) -> str:
    who = LABELS.get(name, name)
    if isinstance(e, Refused):
        return str(e)
    status, text = getattr(e, "status_code", None), str(e)
    low = text.lower()
    if type(e).__name__ in ("APIConnectionError", "ConnectError") and name in PROVIDERS and (PROVIDERS[name].local or name == "custom"):
        return f"{who} is not running on this PC, or its address is wrong."
    if type(e).__name__ in ("APITimeoutError", "TimeoutError"):
        return f"{who} took too long to answer. Please try again."
    if type(e).__name__ == "APIConnectionError":
        return f"{who} could not be reached. Check your internet connection."
    if status == 402 or re.search(r"credit|insufficient.(?:quota|balance|funds)|billing", low):
        return f"Your {who} account has no credits left."
    if status == 401 or "api key" in low and status in (400, 403):
        return f"{who} did not accept the API key."
    if status in (400, 404, 422) and _no_pictures(low):
        return "This model cannot look at the screen. Choose another one."
    if status in (400, 404, 422) and "tool" in low:
        return "This model cannot use tools, so it cannot click or type. Choose another one."
    if status == 404 or "model_not_found" in low:
        return f"{who} does not have this model (any more). Choose another one."
    if status == 403:
        return f"Your {who} account may not use this model."
    if status == 429:
        return f"{who} is limiting requests right now. Try again in a minute."
    if status and status >= 500:
        return f"{who} has a problem right now. Try again in a minute."
    return f"{who}: {text[:140] or type(e).__name__}"


# --------------------------------------------------------------------------- the Check button

def pick(name: str, found: list[str]) -> list[str]:
    """Models to try, best first."""
    out: list[str] = []
    for rx in PROVIDERS[name].prefer:
        hits = [m for m in found if re.search(rx, m)]
        # newest first: compare the numbers in the names; shorter names are the plain versions
        out += sorted(hits, key=lambda m: ([-float(x) for x in re.findall(r"\d+(?:\.\d+)?", m)[:3]], len(m)))
    last = PROVIDERS[name].fallback
    return list(dict.fromkeys(out + ([last] if last and (last in found or not found) else []) + found))


def _test_picture() -> str:
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (96, 96), (220, 20, 20)).save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


TEST_TOOL = {"type": "function", "function": {"name": "report_color", "description": "Report the colour of the picture.", "parameters": {
    "type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"]}}}


async def _try_model(chat: Chat, m: str) -> str:
    """"" if this model sees pictures and uses tools; else what it cannot do."""
    r = await chat.complete(m, [
        {"role": "system", "content": "You check that everything works. Answer by calling the tool."},
        {"role": "user", "content": [{"type": "text", "text": "Which colour is this picture, in one English word? Call report_color."},
                                     {"type": "image_url", "image_url": {"url": _test_picture()}}]}], [TEST_TOOL])
    calls = r.choices[0].message.tool_calls if r.choices else None
    if not calls:
        return "This model cannot use tools, so it cannot click or type. Choose another one."
    return "" if "red" in str(calls[0].function.arguments).lower() else "This model cannot look at the screen. Choose another one."


def check_key(name: str, key: str) -> tuple[bool, str]:
    """For a key that only has to understand speech."""
    try:
        asyncio.run(make_chat(name, key).models())
    except Exception as e:
        return False, explain(name, e)
    return True, "Key works"


async def check(name: str, key: str, url: str = "", wanted: str = "", chat: Chat | None = None) -> tuple[bool, str, list[str], str]:
    """(works, what to tell the user, models to choose from, the model). Costs a fraction of a cent."""
    chat = chat or make_chat(name, key, url)
    try:
        found = await chat.models()
    except Exception as e:
        if getattr(e, "status_code", None) not in (404, 405):    # some servers have no list
            return False, explain(name, e), [], wanted
        found = []
    if chat.p.name == "anthropic":
        found = [m for m in found if m.startswith("claude-")]
    tries = [wanted] if wanted else pick(name, found)[:4]
    if not tries:
        return False, "No model found. Load one first, or type its name.", found, ""
    why = ""
    for m in tries:
        try:
            why = await _try_model(chat, m)
        except Exception as e:
            why = explain(name, e)
            if getattr(e, "status_code", None) in (401, 402, 429) or getattr(e, "status_code", None) is None:
                return False, why, found, m
        if not why:
            return True, f"Works with {m}", found, m
    return False, why, found, tries[0]
