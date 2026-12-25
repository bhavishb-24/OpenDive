"""Hearing better: the microphone signal, and the hints about languages and names."""
import asyncio
import io
import types
import wave

import numpy as np
import pytest

from opendive.config import Config
from opendive.platforms.windows import dictation, speech
from opendive.platforms.windows.launcher import AppIndex, parse_fast_windows

RATE, N = 48000, 960


def voice(level, seconds=3.0, noise=0.0002, seed=1):
    """Speech-like: a buzz in syllables, with pauses, over steady noise. Returns int16."""
    t = np.arange(int(RATE * seconds)) / RATE
    x = sum(np.sin(2 * np.pi * 140 * k * t) / k for k in range(1, 12))
    x *= np.clip(np.sin(2 * np.pi * 2.5 * t), 0, 1)
    x = x / np.sqrt(np.mean(x * x)) * level + np.random.default_rng(seed).normal(0, noise, len(t))
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


def rms(x):
    return float(np.sqrt(np.mean((x.astype(float) / 32768) ** 2)))


# ---- volume

def test_a_quiet_voice_is_turned_up_and_silence_is_not():
    lv = speech.Leveler()
    x = voice(0.006, 8)
    out = np.concatenate([lv(x[i:i + N]) for i in range(0, len(x), N)])
    assert rms(out[-3 * RATE:]) > 5 * rms(x[-3 * RATE:]) and np.abs(out.astype(int)).max() < 32700
    lv = speech.Leveler()
    hiss = (np.random.default_rng(1).normal(0, 0.002, RATE * 5) * 32767).astype(np.int16)
    assert rms(np.concatenate([lv(hiss[i:i + N]) for i in range(0, len(hiss), N)])) < 0.01


def test_a_good_microphone_is_left_alone_and_nothing_clips():
    lv = speech.Leveler()
    x = voice(0.12, 4)
    out = np.concatenate([lv(x[i:i + N]) for i in range(0, len(x), N)])
    assert np.abs(out.astype(int) - x).max() < 400
    lv = speech.Leveler()
    parts = [lv(b) for b in np.split(voice(0.006, 6), 300)] + [lv(b) for b in np.split(voice(0.2, 1), 50)]      # leans in suddenly
    assert max(np.abs(p.astype(int)).max() for p in parts) <= 32767
    assert np.mean(np.abs(np.concatenate(parts[-50:]).astype(int)) > 32700) < 0.001


def read(wav):
    with wave.open(io.BytesIO(wav)) as f:
        return f.getframerate(), np.frombuffer(f.readframes(f.getnframes()), np.int16)


def test_the_recording_is_cut_and_turned_up():
    pad = np.zeros(RATE * 2, np.int16)
    x = np.concatenate([pad, voice(0.01, 2), pad])
    wav, seconds, loud = dictation.prepare(np.array_split(x, 50))
    rate, y = read(wav)
    assert rate == 24000 and 1.5 < seconds < 2.7 and rms(y) > 0.04 and loud < 0.03
    assert dictation.prepare([])[1] == 0


def test_what_24_khz_cannot_carry_does_not_fold_back():
    t = np.arange(RATE) / RATE
    for f, keeps in ((1000, True), (6000, True), (15000, False), (20000, False)):
        _, y = read(dictation.prepare([(np.sin(2 * np.pi * f * t) * 6000).astype(np.int16)])[0])
        assert (rms(y[2000:-2000]) > 0.08) == keeps and (keeps or rms(y[2000:-2000]) < 0.002), f


# ---- the microphone

class FakeSd:
    """MME cuts names at 31 characters; WASAPI has them whole."""

    def __init__(self, refuse=0):
        self.refuse, self.opened, self.closed = refuse, [], 0
        self.devices = [{"name": "Microphone (Very Long Headset N", "max_input_channels": 1},
                        {"name": "Speakers", "max_input_channels": 0}, {"name": "Microphone (Realtek)", "max_input_channels": 2},
                        {"name": "Microphone (Very Long Headset Name)", "max_input_channels": 1}]
        sd = self

        class WasapiSettings:
            def __init__(self, auto_convert=False):
                self.auto_convert, self._streaminfo = auto_convert, types.SimpleNamespace(streamCategory=0)

        class InputStream:
            def __init__(self, device, extra_settings, callback, **kw):
                sd.opened.append((device, extra_settings and extra_settings._streaminfo.streamCategory))
                self.callback = callback

            def start(self):
                if len(sd.opened) <= sd.refuse:
                    raise OSError("no")
                self.callback(np.full((N, 1), 1000, np.int16), N, None, None)

            def close(self):
                sd.closed += 1
        self.WasapiSettings, self.InputStream = WasapiSettings, InputStream

    def query_hostapis(self):
        return [{"name": "MME", "devices": [0], "default_input_device": 0},
                {"name": "Windows WASAPI", "devices": [1, 2, 3], "default_input_device": 2}]

    def query_devices(self, i):
        return self.devices[i]


@pytest.mark.parametrize("device,cleanup,refuse,opened", [
    (None, True, 0, [(2, 3)]), ("Microphone (Very Long Headset N", True, 0, [(3, 3)]),
    ("Gone", True, 0, [("Gone", None)]), (None, False, 0, [(None, None)]),
    (None, True, 2, [(2, 3), (2, 0), (None, None)])])
def test_the_voice_mode_of_the_right_microphone_with_a_way_back(monkeypatch, device, cleanup, refuse, opened):
    import sys

    from opendive.platforms.windows import win32

    sd, got = FakeSd(refuse), []
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    monkeypatch.setattr(win32, "com_init", lambda: None)
    speech.open_microphone(device, RATE, N, got.append, cleanup=cleanup)
    assert sd.opened == opened and sd.closed == refuse and got[0].shape == (N,)


def test_the_real_library_takes_the_voice_mode():
    try:
        import sounddevice as sd
    except Exception as e:                    # not installed, or a machine without any sound (PortAudioError)
        pytest.skip(f"no PortAudio: {e}")
    s = speech._voice_settings(sd)
    assert int(s._streaminfo.streamCategory) == sd._lib.eAudioCategoryCommunications == 3


# ---- hints

def test_words_openai_accepts():
    got = speech.clean_words(["Siobhan", "siobhan", "a\nb", "<x>yz", "", "x", *(f"w{i}" for i in range(99))])
    assert got[:3] == ["Siobhan", "a b", "x yz"] and len(got) == speech.MAX_WORDS


def test_languages(monkeypatch):
    monkeypatch.setattr(speech, "windows_languages", lambda: ["de"])
    assert speech.languages(Config()) == ["de", "en"] and speech.languages(Config(speech_language="fr")) == ["fr"]
    text = speech.hint(Config(), ["Siobhan"])
    assert "German or English" in text and "Siobhan" in text
    monkeypatch.setattr(speech, "windows_languages", lambda: [])
    assert speech.languages(Config()) == [] and "speaks" not in speech.hint(Config(), [])


def test_the_hints_reach_openai():
    from opendive.costs import CostMeter

    seen = []

    async def create(**kw):
        seen.append(kw)
        return types.SimpleNamespace(text="Call Siobhan")
    client = types.SimpleNamespace(audio=types.SimpleNamespace(transcriptions=types.SimpleNamespace(create=create)))
    assert asyncio.run(dictation.transcribe(client, b"x", 6, CostMeter(), ["de", "en"], ["Siobhan"])) == "Call Siobhan"
    assert seen[0]["extra_body"] == {"keywords": ["Siobhan"], "languages": ["de", "en"]} and len(seen) == 1


def test_the_voice_session_gets_the_hints(cfg):
    from opendive.live import LiveSession

    s = LiveSession.__new__(LiveSession)
    s.cfg, s.reply_mode = cfg, "bubbles"
    s.engine = types.SimpleNamespace(toolbox=types.SimpleNamespace(speech_hint=lambda: "HINT"))
    c = s.session_config()
    assert c["instructions"].endswith("HINT") and "speech_eagerness" not in c
    cfg.speech_pause = "long"
    assert s.session_config()["speech_eagerness"] == "low"
    s.engine.toolbox = None
    assert "HINT" not in s.session_config()["instructions"]


# ---- app names that came out nearly right

@pytest.mark.parametrize("said,app", [("open whats app", "whatsapp"), ("open excell", "excel"), ("open powerpont", "powerpoint"),
                                      ("open discourse", None), ("open teems", None), ("open sheets", None)])
def test_nearly_right_app_names(said, app):
    idx = AppIndex(app_paths={n: n for n in ("whatsapp", "excel", "powerpoint", "spotify", "discord", "teams", "steam", "sketch")})
    fa = parse_fast_windows(said, index=idx)
    assert (fa.steps[0][1][0] if fa else None) == app


# ---- several languages

def test_several_languages_and_the_language_of_the_answer():
    c = Config(speech_language="de, hi,xx,de")
    assert speech.languages(c) == ["de", "hi"]
    text = speech.hint(c, [])
    assert "German or Hindi" in text and "switch between languages" in text and "language of the user's latest request" in text
    c.reply_language = "fr"
    assert "Always answer the user in French" in speech.reply_rule(c)


@pytest.mark.parametrize("text, lang", [
    ("I opened Spotify for you.", "en"), ("Ich habe die Datei geöffnet und gespeichert.", "de"), ("J'ai ouvert le fichier pour vous.", "fr"),
    ("He abierto el archivo para ti.", "es"), ("Ho aperto il file per te.", "it"), ("Abri o arquivo para você, está pronto.", "pt"),
    ("Dosya şimdi açıldı ve hazır.", "tr"), ("Файл открыт.", "ru"), ("फ़ाइल खुल गई है।", "hi"), ("ファイルを開きました。", "ja"), ("文件已经打开。", "zh"),
    ("파일을 열었습니다.", "ko"), ("تم فتح الملف.", "ar"), ("הקובץ נפתח.", "he"), ("เปิดไฟล์แล้ว", "th"), ("கோப்பு திறக்கப்பட்டது", "ta"),
    ("Spotify", ""), ("Tệp đã được mở, bạn có thể xem.", "vi")])
def test_the_language_of_a_text(text, lang):
    assert speech.guess(text) == lang


def test_the_languages_of_the_user_win_a_tie():
    assert speech.guess("फ़ाइल", ["mr"]) == "mr" and speech.guess("Файл", ["uk"]) == "uk" and speech.guess("漢字", ["ja"]) == "ja"


@pytest.fixture
def other_languages(monkeypatch):
    from opendive import safety, wording

    monkeypatch.setattr(safety, "other_answer", None)
    monkeypatch.setattr(safety, "other_stop", None)
    monkeypatch.setattr(wording, "keeps_case", None)
    speech.teach_other_languages()


def test_yes_no_and_stop_in_other_languages(other_languages):
    from opendive.safety import is_stop_command, parse_confirmation, parse_send_ok

    for yes in ("Ja, bitte", "Oui !", "sí", "va bene", "да", "हाँ", "हाँ जी", "はい", "是的", "네", "نعم", "tak", "evet", "Ja, mach es", "yes"):
        assert parse_confirmation(yes) is True, yes
        assert parse_send_ok(yes) is True, yes
    for no in ("Nein", "nein, warte", "non merci", "нет", "नहीं", "いいえ", "不要", "아니요", "لا", "nie", "hayır", "abbrechen", "no"):
        assert parse_confirmation(no) is False, no
        assert parse_send_ok(no) is False, no
    for neither in ("ja aber schreib noch Grüße dazu", "si puedes cambia el título", "wie spät ist es", ""):
        assert parse_send_ok(neither) is not True, neither
    for stop in ("Stopp!", "hör auf", "arrête", "para", "стоп", "रुको", "止めて", "停", "그만", "توقف", "dur", "stop"):
        assert is_stop_command(stop), stop
    for not_stop in ("para mañana abre el calendario", "zeig mir, wo ich anhalten kann", "öffne Spotify"):
        assert not is_stop_command(not_stop), not_stop


def test_capital_letters_stay_in_other_languages(other_languages):
    from opendive.wording import casual

    assert casual("Ich habe die Datei geöffnet.") == "Ich habe die Datei geöffnet."
    assert casual("Файл открыт") == "Файл открыт"
    assert casual("I opened the file.").startswith("i opened")
