"""Who listens and who speaks. Claude, Grok, DeepSeek, OpenRouter and local models have no ears, so another key does it.

    talker(cfg)   the service that holds a live conversation: OpenAI or Gemini
    ears(cfg)     the service that writes down one recorded request: OpenAI, Groq, Mistral or Gemini
    speak(...)    reads a reply aloud: a voice of Windows in the right language (free), else OpenAI's
"""
from __future__ import annotations

import logging
import re

from . import providers, speech

log = logging.getLogger("opendive.windows.voices")

LIVE = ("openai", "gemini")
HEARS = ("openai", "groq", "mistral", "gemini")                      # best first
WHISPER = (("whisper-large-v3-turbo", 0.04), ("whisper-large-v3", 0.111))      # (model, USD per hour)
VOXTRAL, VOXTRAL_PER_MIN = "voxtral-mini-latest", 0.003
SPEECH_MODEL, SPEECH_PER_MIN = "gpt-4o-mini-tts", 0.015


def key(cfg, name: str) -> str:
    return cfg.api_key if name == "openai" else cfg.gemini_api_key if name == "gemini" else str(providers.settings(cfg, name).get("api_key") or "")


def ears(cfg) -> str:
    """"" = nobody can listen: requests have to be typed."""
    if cfg.provider in LIVE:
        return cfg.provider
    usable = [n for n in HEARS if key(cfg, n)]
    if cfg.voice_service in usable:
        return cfg.voice_service
    return cfg.provider if cfg.provider in usable else next(iter(usable), "")


def talker(cfg) -> str:
    """"" = press the shortcut and say one request instead of a conversation."""
    if cfg.provider in LIVE:
        return cfg.provider
    e = ears(cfg)
    return e if e in LIVE and cfg.cost_mode != "saver" else ""


def live_prices(cfg) -> tuple[float, float, float]:
    if talker(cfg) != "openai":
        return 0.0, 0.0, 0.0
    return cfg.price_live_audio_per_min, cfg.price_live_video_per_min, cfg.price_live_standby_per_min


def client_for(cfg, name: str):
    """A client for the voice service; the caller keeps it."""
    if name == "gemini":
        from ...gemini import make_client

        return make_client(cfg.gemini_api_key)
    from ...main import Backend

    url = cfg.base_url if name == "openai" else providers.base_url(cfg, name)
    return Backend._openai_client(key(cfg, name), url)


async def hear(name: str, client, wav: bytes, seconds: float, costs, languages: list[str], words: list[str], cfg) -> str:
    """What was said, in the language it was said in."""
    if name == "openai":
        from .dictation import transcribe

        return await transcribe(client, wav, seconds, costs, languages, words)
    if name == "gemini":
        return await _gemini(client, wav, languages, words, cfg)
    one = {"language": languages[0]} if len(languages) == 1 else {}      # with several, the model finds out which
    if name == "mistral":
        r = await client.audio.transcriptions.create(model=VOXTRAL, file=("speech.wav", wav, "audio/wav"), **one)
        costs.add_extra(seconds / 60 * VOXTRAL_PER_MIN)
        return (r.text or "").strip()
    last = None
    for model, per_hour in WHISPER:
        try:
            # only names in the prompt: an English sentence there would pull the result towards English
            r = await client.audio.transcriptions.create(model=model, file=("speech.wav", wav, "audio/wav"), temperature=0,
                                                         **({"prompt": ", ".join(words[:30])} if words else {}), **one)
        except Exception as e:
            if getattr(e, "status_code", 0) not in (400, 403, 404, 422):
                raise
            last = e
            continue
        costs.add_extra(max(10.0, seconds) / 3600 * per_hour)            # ten seconds are the least they charge
        text = (r.text or "").strip()
        return "" if words and text.rstrip(".") == ", ".join(words[:30]) else text
    raise last


async def _gemini(client, wav: bytes, languages: list[str], words: list[str], cfg) -> str:
    from google.genai import types

    langs = " or ".join(speech.LANGUAGES[c] for c in languages if c in speech.LANGUAGES)
    ask = ("Write down exactly what is said, in the language it is said in. Do not translate or answer it. If nobody speaks, "
           "answer with nothing at all." + (f" It is probably {langs}." if langs else "") + (f" Names: {', '.join(words[:30])}." if words else ""))
    r = await client.aio.models.generate_content(model=cfg.gemini_elements_model, contents=[
        types.Part.from_bytes(data=wav, mime_type="audio/wav"), ask])
    return (r.text or "").strip().strip('"“”')


# --------------------------------------------------------------------------- reading replies aloud

# the primary part of Windows' language numbers
_LCID = {"en": 0x09, "de": 0x07, "fr": 0x0C, "es": 0x0A, "it": 0x10, "pt": 0x16, "nl": 0x13, "pl": 0x15, "tr": 0x1F, "ru": 0x19, "uk": 0x22,
         "ar": 0x01, "he": 0x0D, "fa": 0x29, "ur": 0x20, "hi": 0x39, "bn": 0x45, "ta": 0x49, "te": 0x4A, "mr": 0x4E, "gu": 0x47, "kn": 0x4B,
         "ml": 0x4C, "pa": 0x46, "zh": 0x04, "ja": 0x11, "ko": 0x12, "vi": 0x2A, "th": 0x1E, "id": 0x21, "ms": 0x3E, "sv": 0x1D, "no": 0x14,
         "da": 0x06, "fi": 0x0B, "cs": 0x05, "sk": 0x1B, "hu": 0x0E, "ro": 0x18, "bg": 0x02, "el": 0x08, "hr": 0x1A, "sl": 0x24, "lt": 0x27,
         "lv": 0x26, "et": 0x25, "is": 0x0F, "ca": 0x03, "gl": 0x56, "eu": 0x2D, "cy": 0x52, "sw": 0x41, "af": 0x36, "tl": 0x64}
_ONECORE = r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices"      # the ones added in the Windows settings


def voice_language(token) -> int:
    """The primary language of an installed voice ("409;9" -> 9), 0 if it does not say."""
    try:
        return int(str(token.GetAttribute("Language")).split(";")[0], 16) & 0x3FF
    except Exception:
        return 0


class WindowsVoice:
    """SAPI, free. One thread only."""

    def __init__(self, create=None):
        self._create, self._sapi, self._tokens = create, None, None

    def _start(self):
        if self._create is None:
            import comtypes.client

            from . import win32 as w

            w.com_init()
            self._create = lambda name: comtypes.client.CreateObject(name, dynamic=True)
        self._sapi = self._create("SAPI.SpVoice")
        self._default = self._sapi.Voice
        self._tokens = list(self._sapi.GetVoices())
        try:
            cat = self._create("SAPI.SpObjectTokenCategory")
            cat.SetId(_ONECORE, False)
            self._tokens += list(cat.EnumerateTokens())
        except Exception as e:
            log.info("more voices of Windows: %s", e)

    def say(self, text: str, lang: str = "") -> bool:
        """False: there is no voice for this language."""
        if self._sapi is None:
            self._start()
        want = _LCID.get(lang, 0)
        if lang and not want:
            return False
        token = self._default if not want or voice_language(self._default) == want else \
            next((t for t in self._tokens if voice_language(t) == want), None)
        if token is None:
            return False
        self._sapi.Voice = token
        self._sapi.Speak(clean(text), 1 | 2 | 16)                    # don't wait, stop the last sentence, plain text
        return True


def clean(text: str) -> str:
    """Without the signs nobody wants to hear. Letters of every language stay."""
    import unicodedata

    text = re.sub(r"https?://\S+", "", text)
    return "".join(c for c in text if c in " .,;:!?'’\"()%$€£/+-¿¡…।、。！？،؟\n" or unicodedata.category(c)[0] in "LMN")[:600]


async def openai_says(client, text: str, voice: str, costs) -> None:
    """OpenAI reads it aloud, for languages Windows has no voice for."""
    import asyncio

    import numpy as np
    import sounddevice as sd

    r = await client.audio.speech.create(model=SPEECH_MODEL, voice=voice, input=clean(text), response_format="pcm")
    data = np.frombuffer(r.content[:len(r.content) // 2 * 2], np.int16)
    costs.add_extra(len(data) / 24000 / 60 * SPEECH_PER_MIN)
    await asyncio.to_thread(sd.play, data, 24000)
