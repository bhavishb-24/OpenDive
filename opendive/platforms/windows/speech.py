"""Hearing better: a cleaner microphone signal, and hints about the languages and names to expect."""
from __future__ import annotations

import logging
import re

import numpy as np

log = logging.getLogger("opendive.windows.speech")

PAUSES = {"short": 0.8, "normal": 1.3, "long": 2.5}            # "Lowest cost": silence that ends a request
QUIET_MIC = 0.004                                              # speech below this (of 1.0) is hard to understand
MAX_WORDS = 60
LANGUAGES = {"en": "English", "de": "German", "fr": "French", "es": "Spanish", "it": "Italian", "pt": "Portuguese",
             "nl": "Dutch", "pl": "Polish", "tr": "Turkish", "ru": "Russian", "uk": "Ukrainian", "ar": "Arabic", "he": "Hebrew",
             "hi": "Hindi", "bn": "Bengali", "te": "Telugu", "ta": "Tamil", "mr": "Marathi", "gu": "Gujarati",
             "kn": "Kannada", "ml": "Malayalam", "pa": "Punjabi", "ur": "Urdu", "zh": "Chinese", "ja": "Japanese",
             "ko": "Korean", "vi": "Vietnamese", "th": "Thai", "id": "Indonesian", "sv": "Swedish", "da": "Danish",
             "no": "Norwegian", "fi": "Finnish", "cs": "Czech", "sk": "Slovak", "hu": "Hungarian", "ro": "Romanian",
             "bg": "Bulgarian", "el": "Greek", "hr": "Croatian", "sr": "Serbian"}


# --------------------------------------------------------------------------- microphone

class Leveler:
    """Turns a quiet microphone up, slowly, and only for speech: silence is not pumped up to a hiss."""

    TARGET, MAX_GAIN = 0.08, 12.0

    def __init__(self):
        self.gain, self.noise, self.level = 1.0, 0.002, self.TARGET      # fine until heard otherwise

    def __call__(self, block: np.ndarray) -> np.ndarray:
        x = block.astype(np.float32) / 32768
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        self.noise = min(rms, self.noise * 1.01 + 1e-6)          # follows the quietest moments
        if rms > max(0.0015, self.noise * 3):
            self.level = 0.95 * self.level + 0.05 * rms
        want = min(self.MAX_GAIN, self.TARGET / self.level, 0.01 / max(self.noise, 1e-5))
        want = max(1.0, want)
        old = self.gain
        self.gain += (want - old) * (0.08 if want > old else 0.4)
        peak = float(np.abs(x).max()) if len(x) else 0.0
        if peak * max(old, self.gain) > 0.95:                    # never clip
            self.gain = max(1.0, 0.95 / peak)
            old = min(old, self.gain)
        if old == self.gain == 1.0:
            return block
        return (np.clip(x * np.linspace(old, self.gain, len(x), dtype=np.float32), -1, 0.99997) * 32768).astype(np.int16)


def _voice_settings(sd):
    """The stream says it is for talking: Windows and the driver then use their echo and noise filters, as in a call."""
    s = sd.WasapiSettings(auto_convert=True)
    s._streaminfo.streamCategory = 3                             # eAudioCategoryCommunications
    return s


def _wasapi_device(sd, name) -> int | None:
    """The same microphone as `name` (from the older MME list, which cuts names off) in the modern audio system."""
    for api in sd.query_hostapis():
        if "WASAPI" not in api["name"]:
            continue
        if not name:
            i = api["default_input_device"]
            return i if i >= 0 else None
        for i in api["devices"]:
            d = sd.query_devices(i)
            if d["max_input_channels"] > 0 and d["name"].startswith(str(name)[:31]):
                return i
    return None


def open_microphone(device, rate: int, blocksize: int, on_block, cleanup: bool = True, boost: bool = True):
    """Starts recording; on_block(int16 mono array) is called on the audio thread. Returns the stream."""
    import sounddevice as sd

    from . import win32 as w

    level = Leveler() if cleanup and boost else (lambda b: b)

    def cb(data, _n, _t, _s):
        on_block(level(data[:, 0].copy()))
    ways = []
    if cleanup:
        try:
            w.com_init()
            i = _wasapi_device(sd, device)
            if i is not None:
                ways += [(i, _voice_settings(sd)), (i, sd.WasapiSettings(auto_convert=True))]
        except Exception as e:                                   # an older sounddevice
            log.info("voice mode of the microphone is not available: %s", e)
    ways.append((device or None, None))
    for n, (dev, extra) in enumerate(ways, 1):
        s = None
        try:
            s = sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=blocksize, device=dev, extra_settings=extra,
                               callback=cb)
            s.start()
            log.info("microphone: %s", ("voice mode", "standard", "compatible")[n - 1 + 3 - len(ways)])
            return s
        except Exception as e:
            if s is not None:
                s.close()
            if n == len(ways):
                raise
            log.info("microphone: %s; trying another way", e)


# --------------------------------------------------------------------------- what to expect

def windows_languages() -> list[str]:
    """The languages set up in Windows, as two-letter codes, first one first."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International\User Profile") as k:
            tags = winreg.QueryValueEx(k, "Languages")[0]
    except (ImportError, OSError):
        return []
    out = [{"nb": "no", "nn": "no"}.get(t.split("-")[0].lower(), t.split("-")[0].lower()) for t in tags]
    return [c for c in dict.fromkeys(out) if c in LANGUAGES]


def languages(cfg) -> list[str]:
    """Chosen in the window, else what Windows knows, plus English for the names of apps and commands."""
    if cfg.speech_language:
        return [cfg.speech_language]
    found = windows_languages()
    return list(dict.fromkeys([*found, "en"])) if found else []


def clean_words(words) -> list[str]:
    """OpenAI refuses the whole request if one of them has line breaks or < >."""
    out: dict[str, str] = {}
    for x in words:
        x = " ".join(re.sub(r"[<>\x00-\x1f]", " ", str(x)).split())[:60]
        if len(x) > 1:
            out.setdefault(x.lower(), x)
    return list(out.values())[:MAX_WORDS]


def app_names(index) -> list[str]:
    names = [n for n in list(index._apps) if 2 < len(n) <= 24 and len(n.split()) <= 3 and not re.search(r"\d{2}|[\\/._]", n)]
    return [n.title() for n in sorted(names, key=len)]


def hint(cfg, names: list[str]) -> str:
    """For the voice model."""
    out = ["\n- Music, a video or other people talking in the background are not requests. If you did not clearly hear what "
           "to do, ask briefly instead of guessing."]
    langs = [LANGUAGES[c] for c in languages(cfg)]
    if langs:
        out.append(f"- The user speaks {' or '.join(langs)}, maybe with an accent.")
    if names:
        out.append(f"- Names and words the user may say: {', '.join(names)}.")
    return "\n".join(out)
