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
             "bg": "Bulgarian", "el": "Greek", "hr": "Croatian", "sr": "Serbian", "sl": "Slovenian", "bs": "Bosnian",
             "mk": "Macedonian", "sq": "Albanian", "lt": "Lithuanian", "lv": "Latvian", "et": "Estonian", "is": "Icelandic",
             "ca": "Catalan", "gl": "Galician", "eu": "Basque", "cy": "Welsh", "be": "Belarusian", "ka": "Georgian",
             "hy": "Armenian", "az": "Azerbaijani", "kk": "Kazakh", "uz": "Uzbek", "mn": "Mongolian", "fa": "Persian",
             "ne": "Nepali", "si": "Sinhala", "km": "Khmer", "lo": "Lao", "my": "Burmese", "ms": "Malay", "tl": "Filipino",
             "sw": "Swahili", "am": "Amharic", "af": "Afrikaans"}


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
    same = {"nb": "no", "nn": "no", "fil": "tl", "yue": "zh"}
    out = [same.get(t.split("-")[0].lower(), t.split("-")[0].lower()) for t in tags]
    return [c for c in dict.fromkeys(out) if c in LANGUAGES]


def languages(cfg) -> list[str]:
    """Chosen in the window, else what Windows knows, plus English for the names of apps and commands."""
    chosen = [c.strip().lower() for c in str(cfg.speech_language or "").split(",")]
    chosen = [c for c in dict.fromkeys(chosen) if c in LANGUAGES]
    if chosen:
        return chosen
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


def reply_rule(cfg) -> str:
    """For every model that answers the user."""
    lang = LANGUAGES.get(cfg.reply_language)
    if lang:
        rule = f"Always answer the user in {lang}, whatever language the request or the screen is in."
    else:
        rule = ("Answer in the language of the user's latest request: a German request gets a German answer, a Hindi one a Hindi "
                "answer. The language on the screen does not matter.")
    return rule + " Use the correct spelling and capital letters of that language; writing in lowercase is only for English. Keep " \
                  "names of apps, buttons and files as they are."


def hint(cfg, names: list[str]) -> str:
    """For the voice model."""
    out = ["\n- Music, a video or other people talking in the background are not requests. If you did not clearly hear what "
           "to do, ask briefly instead of guessing."]
    langs = [LANGUAGES[c] for c in languages(cfg)]
    if langs:
        out.append(f"- The user speaks {' or '.join(langs)}, maybe with an accent, and may switch between languages at any time."
                   + ("" if cfg.speech_language else " If you clearly hear another language, understand that too."))
    out.append("- " + reply_rule(cfg))
    out.append("- Delegate requests in the user's own words. Do not translate what they want typed, searched or sent.")
    if names:
        out.append(f"- Names and words the user may say: {', '.join(names)}.")
    return "\n".join(out)


# --------------------------------------------------------------------------- which language is this text in?

_SCRIPTS = (("\u3040", "\u30ff", ("ja",)), ("\uac00", "\ud7af", ("ko",)), ("\u4e00", "\u9fff", ("zh", "ja")), ("\u0370", "\u03ff", ("el",)),
            ("\u0590", "\u05ff", ("he",)), ("\u0600", "\u06ff", ("ar", "fa", "ur")), ("\u0900", "\u097f", ("hi", "mr", "ne")),
            ("\u0980", "\u09ff", ("bn",)), ("\u0a00", "\u0a7f", ("pa",)), ("\u0a80", "\u0aff", ("gu",)), ("\u0b80", "\u0bff", ("ta",)),
            ("\u0c00", "\u0c7f", ("te",)), ("\u0c80", "\u0cff", ("kn",)), ("\u0d00", "\u0d7f", ("ml",)), ("\u0d80", "\u0dff", ("si",)),
            ("\u0e00", "\u0e7f", ("th",)), ("\u0e80", "\u0eff", ("lo",)), ("\u1000", "\u109f", ("my",)), ("\u10a0", "\u10ff", ("ka",)),
            ("\u0530", "\u058f", ("hy",)), ("\u1200", "\u137f", ("am",)), ("\u1780", "\u17ff", ("km",)),
            ("\u0400", "\u04ff", ("ru", "uk", "bg", "sr", "mk", "be", "kk", "mn")))
_COMMON = {k: set(v.split()) for k, v in {
    "en": "the you your it is are and to of for that this with i i'm i've it's was have has not done opened clicked can on what",
    "de": "der die das ist und ich nicht ein eine den dem zu mit für auf von habe hat sind wurde du dir sie es im bitte jetzt",
    "fr": "le la les est et je un une des du pour dans vous que pas j'ai il c'est sur avec votre ton ta maintenant ouvert",
    "es": "el la los las es y un una de del que en para no he está tu con por se lo ya al abierto ahora",
    "it": "il lo la gli è e un una di che non ho per sono con del della nel tuo ora aperto si",
    "pt": "o a os as é e um uma de do da que não para com em eu seu sua está foi no na agora aberto",
    "nl": "de het een en is niet ik je van voor met op dat zijn heb er nu geopend te",
    "pl": "jest i nie w na się to z do że już mam dla jak otwarte teraz", "tr": "bir ve bu için ile çok var değil şimdi açtım açıldı mi",
    "sv": "och är det en ett jag inte på för med som har nu av den att öppnade", "da": "og er det en et jeg ikke på for med som har nu af den at åbnede",
    "no": "og er det en et jeg ikke på for med som har nå av den å åpnet", "fi": "on ja ei se että olen nyt avattu ovat tämä",
    "cs": "je a v na se to že jsem není pro teď otevřel už", "sk": "je a v na sa to že som nie pre teraz otvoril už",
    "hu": "a az és egy nem van hogy most megnyitottam ez meg", "ro": "și este un o de la nu în pentru am cu acum deschis să",
    "hr": "je i u na se da nije sam za sada otvorio što", "id": "yang dan di ini itu tidak ada untuk dengan sudah saya sekarang",
    "vi": "là và của không có được cho đã này một tôi bây", "ca": "el la els és i un una de que no per amb he ara obert"}.items()}


def guess(text: str, among: list[str] = ()) -> str:
    """Two-letter code, "" when it cannot be told (a name, two words). `among`: the user's languages win a tie."""
    counts: dict[tuple, int] = {}
    for ch in text:
        for a, b, langs in _SCRIPTS if ch > "\u036f" else ():
            if a <= ch <= b:
                counts[langs] = counts.get(langs, 0) + 1
    if counts:
        langs = ("ja",) if ("ja",) in counts else max(counts, key=counts.get)        # Japanese mixes in Chinese characters
        if sum(counts.values()) * 3 >= sum(ch.isalpha() for ch in text):
            return next((c for c in among if c in langs), langs[0])
    words = re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)*", text.lower().replace("’", "'"))
    score = {c: sum(x in known for x in words) for c, known in _COMMON.items()}
    best = max(score.values())
    if not best:
        return ""
    top = [c for c, n in score.items() if n == best]
    return next((c for c in among if c in top), top[0])


def keeps_case(text: str) -> bool:
    """wording.casual() writes English in lowercase; German nouns, for example, need their capitals."""
    return guess(text) not in ("en", "") or bool(re.search(r"[^\W\d_]", re.sub(r"[a-zA-Z]", "", text)))


# --------------------------------------------------------------------------- yes, no and stop in other languages

_YES = set("""ja jawohl jep genau klar gerne passt mach|es ja|bitte oui ouais|vas-y vas-y d'accord bien|sûr sí si claro vale dale adelante hazlo
    por|supuesto certo va|bene fallo procedi d'accordo sim pode claro|que|sim isso faça doe|maar prima goed tak dobrze jasne zrób|to evet tamam olur
    да хорошо давай конечно так добре гаразд نعم أجل تمام حسنا موافق כן בסדר हाँ हां ठीक ठीक|है हो|कर|दो হ্যাঁ ঠিক|আছে అవును సరే ஆம் ஆமாம் சரி होय
    હા ಹೌದು അതെ ਹਾਂ جی|ہاں ہاں 是 是的 好 好的 可以 对 行 确认 沒問題 没问题 はい うん お願いします いいよ 네 예 응 좋아 그래 vâng có đồng|ý được ใช่ ตกลง ได้ ครับ ค่ะ
    iya ya boleh setuju jo|då absolut gärna gerne|det joo kyllä selvä ano jo jasně áno igen persze rendben da sigur bine да|добре ναι εντάξει
    može naravno ndiyo sawa بله باشه po|opo opo oo""".split())
_NO = set("""nein nee nö non não nao nie hayır hayir нет ні не لا לא नहीं मत না কোরো|না వద్దు కాదు வேண்டாம் இல்லை नको ના ಬೇಡ ಇಲ್ಲ വേണ്ട അല്ല ਨਹੀਂ نہیں
    不 不要 不行 别 取消 いいえ いや だめ やめて 아니 아니요 아니오 하지마 không đừng ไม่ อย่า tidak jangan nej ei älä ne nem όχι hapana نه hindi|po huwag
    abbrechen annuler cancelar annulla annuleren anuluj iptal отмена скасувати avbryt annuller peruuta zrušit mégse anulează ακύρωση""".split())
_STOP = set("""stopp halt anhalten hör|auf aufhören stop|bitte arrête arrêtez arrete para detente alto basta ferma fermati pare parar stopt stoppen zatrzymaj przestań
    dur durdur стоп остановись хватит зупинись стій توقف قف עצור תפסיק रुको रुक|जाओ बंद|करो থামো ఆపు ఆగు நிறுத்து थांब રોકો ನಿಲ್ಲಿಸು നിർത്തൂ ਰੁਕੋ رکو 停 停止 停下 住手 止めて 止まって ストップ
    멈춰 그만 정지 dừng|lại หยุด berhenti stanna sluta seis lopeta zastav přestaň zastavte állj oprește спри σταμάτα stani simama ایست""".split())
# around a yes, but not one by themselves
_POLITE = set("""bitte danke gern s'il|te|plaît s'il|vous|plaît merci por|favor gracias per|favore grazie por|gentileza obrigado obrigada
    alsjeblieft graag proszę dziękuję lütfen teşekkürler пожалуйста спасибо будь|ласка дякую من|فضلك شكرا בבקשה תודה जी कृपया धन्यवाद please
    请 谢谢 お願い ありがとう 부탁해 감사합니다 tack takk tak|tak kiitos prosím díky köszönöm mulțumesc hvala molim terima|kasih cảm|ơn""".split())
_YES, _NO, _STOP, _POLITE = ({x.replace("|", " ") for x in s} for s in (_YES, _NO, _STOP, _POLITE))


def _words(text: str) -> list[str]:
    import unicodedata

    t = "".join(c if unicodedata.category(c)[0] in "LMN" or c in "'’- " else " " for c in text.lower())
    return t.replace("’", "'").split()


def other_answer(text: str) -> bool | None:
    """True: nothing but a yes. False: there is a no in it. None: neither (safety.py knows the English words)."""
    ws = _words(text)
    if not ws:
        return None
    if " ".join(ws) in _NO or any(x in _NO for x in ws):
        return False
    i, yes = 0, False
    while i < len(ws):                                          # "ja, mach es"
        n = next((n for n in (3, 2, 1) if i + n <= len(ws) and " ".join(ws[i:i + n]) in _YES | _POLITE), 0)
        if not n:
            return None
        yes = yes or " ".join(ws[i:i + n]) in _YES
        i += n
    return True if yes else None


def other_stop(text: str) -> bool:
    return " ".join(_words(text)) in _STOP


def teach_other_languages() -> None:
    from ... import safety, wording

    safety.other_answer, safety.other_stop, wording.keeps_case = other_answer, other_stop, keeps_case
