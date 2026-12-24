"""Claude, Grok, Mistral, Groq, DeepSeek, OpenRouter and local models: asking them, working with them, settings, voice."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

import numpy as np
import pytest

from opendive import bus, config
from opendive.capture import Frame
from opendive.config import Config, has_key, load_config
from opendive.costs import CostMeter
from opendive.geometry import Region
from opendive.platforms.windows import launcher, providers, voices
from opendive.platforms.windows.more_engine import ProviderEngine
from test_elements import ELS, FakeGrounder, RateLimited, reply, user_text


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


class Bad(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status_code = status


@pytest.fixture
def server():
    """A server that answers POSTs from a script and remembers what it was asked."""
    class H(BaseHTTPRequestHandler):
        asked, answers, listed = [], [], {"data": []}

        def log_message(self, *a):
            pass

        def out(self, code, body):
            b = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            H.asked.append((self.path, dict(self.headers), None))
            self.out(200, H.listed)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["content-length"]))
            H.asked.append((self.path, {k.lower(): v for k, v in self.headers.items()}, raw if b"form-data" in raw[:300] else json.loads(raw)))
            a = H.answers.pop(0)
            self.out(*(a if isinstance(a, tuple) else (200, a)))
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    H.url = f"http://127.0.0.1:{s.server_port}"
    yield H
    s.shutdown()


# ---- OpenAI's format, with differences

class Picky:
    """Refuses parameters it does not know, one at a time, like the real servers."""

    def __init__(self, *refused, answer=None):
        self.refused, self.calls, self.answer = refused, [], answer or reply(("report_color", {"color": "Red"}))
        self.chat = NS(completions=NS(create=self.create))
        self.models = NS(list=self.list)
        self.found = []

    async def list(self):
        return NS(data=self.found)

    async def create(self, **kw):
        self.calls.append(kw)
        for name, text in self.refused:
            if name in kw and (name != "tool_choice" or kw[name] == "required"):
                raise Bad(400, text)
        return self.answer


def test_what_a_server_does_not_know_is_left_out_and_remembered():
    c = Picky(("temperature", "Unsupported parameter: 'temperature'"), ("reasoning_effort", "reasoning is not supported by this model"),
              ("tool_choice", "bad request"))
    chat = providers.Chat("groq", "k", client=c)
    run(chat.complete("m", [], []))
    n = len(c.calls)
    assert "temperature" not in c.calls[-1] and "reasoning_effort" not in c.calls[-1] and c.calls[-1]["tool_choice"] == "auto"
    run(chat.complete("m", [], []))
    assert len(c.calls) == n + 1                                       # no second round of trying
    run(chat.complete("other", [], []))
    assert "temperature" in c.calls[n + 1]


def test_errors_about_something_else_are_not_tried_again():
    for status, text in ((401, "bad key"), (400, "Your credit balance is too low"), (400, "this model does not support image input")):
        c = Picky(("temperature", ""))
        c.chat.completions.create = lambda **kw: (c.calls.append(kw), fail(status, text))[1]

        async def fail(status, text):
            raise Bad(status, text)
        with pytest.raises(Bad):
            run(providers.Chat("groq", "k", client=c).complete("m", [], []))
        assert len(c.calls) == 1


def test_only_models_that_see_and_use_tools_are_offered():
    c = Picky()
    c.found = [{"id": "a", "architecture": {"input_modalities": ["text", "image"]}, "supported_parameters": ["tools"]},
               {"id": "b", "architecture": {"input_modalities": ["text"]}, "supported_parameters": ["tools"]},
               {"id": "c", "architecture": {"input_modalities": ["text", "image"]}, "supported_parameters": ["seed"]},
               {"id": "d", "capabilities": {"vision": False}}, {"id": "e", "capabilities": {"vision": True, "function_calling": True}},
               {"id": "whisper-large-v3"}, {"id": "qwen/qwen3.6-27b"}, {"id": "grok-imagine-image"}]
    assert run(providers.Chat("groq", "k", client=c).models()) == ["a", "e", "qwen/qwen3.6-27b"]


def test_the_newest_model_is_tried_first():
    assert providers.pick("xai", ["grok-3", "grok-4.6", "grok-4.7", "grok-4.7-fast"])[:2] == ["grok-4.7", "grok-4.6"]
    assert providers.pick("anthropic", ["claude-haiku-5-5", "claude-opus-5-5", "claude-opus-5-6"])[0] == "claude-opus-5-6"
    assert providers.pick("groq", ["llama-3.3-70b", "qwen/qwen3.6-27b"])[0] == "qwen/qwen3.6-27b"
    assert providers.pick("mistral", ["mistral-medium-latest", "mistral-large-latest"])[0] == "mistral-large-latest"
    assert providers.pick("custom", []) == []


@pytest.mark.parametrize("answer, ok, say", [
    (reply(("report_color", {"color": "red"})), True, "Works with grok-4.7"),
    (reply(("report_color", {"color": "blue"})), False, "cannot look"),
    (reply(text="It is red"), False, "cannot use tools")])
def test_check_really_shows_the_model_a_picture(answer, ok, say):
    c = Picky(answer=answer)
    c.found = [{"id": "grok-4.7"}]
    got = run(providers.check("xai", "k", chat=providers.Chat("xai", "k", client=c)))
    assert got[0] is ok and say in got[1] and got[2:] == (["grok-4.7"], "grok-4.7")
    assert c.calls[0]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png")


def test_a_wrong_key_is_said_plainly(server):
    server.answers = [(401, {"error": {"message": "nope"}})]
    c = Picky()

    async def no():
        raise Bad(401, "nope")
    c.models.list = no
    assert run(providers.check("xai", "k", chat=providers.Chat("xai", "k", client=c)))[:2] == (False, "Grok did not accept the API key.")


def test_the_whole_way_over_http(server):
    server.listed = {"data": [{"id": "mistral-large-latest", "object": "model", "capabilities": {"vision": True, "function_calling": True}}]}
    server.answers = [(422, {"message": "extra field reasoning_effort"}), {
        "id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [{"id": "x", "type": "function", "function": {
                "name": "report_color", "arguments": '{"color": "red"}'}}]}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}]
    assert run(providers.check("mistral", "secret", server.url + "/v1"))[0]
    path, headers, body = server.asked[-1]
    assert path == "/v1/chat/completions" and headers["authorization"] == "Bearer secret"
    assert "max_tokens" in body and "max_completion_tokens" not in body and "reasoning_effort" not in body


# ---- Claude

def claude(server, stop="tool_use", content=None):
    server.answers.append({"id": "msg", "type": "message", "role": "assistant", "model": "m", "stop_reason": stop, "stop_sequence": None,
                           "content": content if content is not None else [
                               {"type": "text", "text": "Saving."},
                               {"type": "tool_use", "id": "t", "name": "report_color", "input": {"color": "red"}}],
                           "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50}})


def test_claude_is_asked_the_way_it_wants(server):
    pytest.importorskip("anthropic")
    claude(server)
    chat = providers.make_chat("anthropic", "sk-ant", server.url)
    r = run(chat.complete("claude-opus-5-6", [{"role": "system", "content": "Rules"}, {"role": "user", "content": [
        {"type": "text", "text": "Hi"}, {"type": "image_url", "image_url": {"url": providers._test_picture()}}]}], [providers.TEST_TOOL], "medium"))
    path, headers, body = server.asked[-1]
    assert path.startswith("/v1/messages") and headers["authorization"] == "Bearer sk-ant"
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"] and body["fallbacks"] == "default"
    assert not {"temperature", "tool_choice", "thinking"} & set(body) and body["output_config"] == {"effort": "medium"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"} and body["tools"][0]["name"] == "report_color"
    img = body["messages"][0]["content"][1]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/png" and not img["source"]["data"].startswith("data:")
    call = r.choices[0].message.tool_calls[0]
    assert call.function.name == "report_color" and json.loads(call.function.arguments) == {"color": "red"}
    assert (r.usage.prompt_tokens, r.usage.prompt_tokens_details.cached_tokens, r.usage.completion_tokens) == (1050, 900, 20)


def test_claude_haiku_has_no_fallback_and_refusals_are_words(server):
    pytest.importorskip("anthropic")
    chat = providers.make_chat("anthropic", "k", server.url)
    claude(server)
    run(chat.complete("claude-haiku-5-5", [{"role": "user", "content": "x"}], []))
    assert "fallbacks" not in server.asked[-1][2] and "anthropic-beta" not in server.asked[-1][1]
    claude(server, "refusal", [])
    with pytest.raises(providers.Refused, match="declined"):
        run(chat.complete("claude-opus-5-6", [{"role": "user", "content": "x"}], []))
    claude(server, "max_tokens")                                         # half a tool call must not run
    with pytest.raises(providers.Refused, match="cut off"):
        run(chat.complete("claude-opus-5-6", [{"role": "user", "content": "x"}], []))


def test_the_list_of_claude_models(server):
    pytest.importorskip("anthropic")
    server.listed = {"data": [{"type": "model", "id": i, "display_name": i, "created_at": "2026-01-01T00:00:00Z"} for i in
                              ("claude-opus-5-6", "claude-sonnet-5-6")], "has_more": False, "first_id": None, "last_id": None}
    claude(server)
    ok, _t, found, model = run(providers.check("anthropic", "k", server.url))
    assert ok and found == ["claude-opus-5-6", "claude-sonnet-5-6"] and model == "claude-opus-5-6"


def test_plain_words_for_errors():
    say = providers.explain
    assert "no credits" in say("anthropic", Bad(400, "Your credit balance is too low to access the Anthropic API"))
    assert "no credits" in say("deepseek", Bad(402, "Insufficient Balance"))
    assert "Choose another" in say("groq", Bad(404, "model_not_found"))
    assert "cannot look" in say("deepseek", Bad(400, "unknown variant `image_url`"))
    assert "not running" in say("ollama", type("APIConnectionError", (Exception,), {})("x"))
    assert "Try again" in say("anthropic", Bad(529, "Overloaded"))


# ---- working with them

class FakeChat:
    timeout = 20

    def __init__(self, *script):
        self.script, self.calls = list(script), []

    async def complete(self, model, messages, tools, effort="low"):
        self.calls.append({"model": model, "messages": messages, "tools": tools, "effort": effort})
        r = self.script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Box:
    """A toolbox with one tool."""
    quick = None

    def __init__(self, out="ok"):
        self.out, self.did = out, []

    def tools(self):
        from opendive.platforms.windows.toolbox import FIND
        return [FIND]

    def prompt(self):
        return "\nBOX RULES"

    def owns(self, name):
        return name == "find_files"

    async def call(self, name, args, ask, guide=False):
        self.did.append((name, args, guide))
        return self.out, False


def engine(capture, dry_input, *script, provider="xai", model="grok-4.7", box=None, els=ELS, **cfg):
    c = Config(provider=provider, providers={provider: {"api_key": "k", "model": model}}, use_atspi=False, **cfg)
    ui = bus.RecordingUi()
    chat = FakeChat(*script)
    e = ProviderEngine(c, chat, capture, dry_input, ui=ui, costs=CostMeter.from_config(c, provider), grounder=FakeGrounder(els))
    e.toolbox = box
    return e, chat, ui


def test_a_task_with_the_mouse(capture, dry_input):
    e, chat, _ = engine(capture, dry_input, reply(("click", {"element": 1})), reply(("finish", {"message": "Gespeichert."})), box=Box())
    res = run(e.run_task("speichern"))
    assert (res.status, res.summary) == ("done", "Gespeichert.")
    assert ("button", 1, True) in dry_input.b.events
    system = chat.calls[0]["messages"][0]["content"]
    assert "Windows PC" in system and "Linux" not in system and "BOX RULES" in system and "cmd+" not in json.dumps(chat.calls[0]["tools"])
    assert {"point_to", "ask_to_send", "find_files", "click"} <= {t["function"]["name"] for t in chat.calls[0]["tools"]}
    assert e.costs.usd == pytest.approx((2000 * 2 + 200 * 6) / 1e6)


def test_claude_counts_in_pixels(capture, dry_input):
    e, chat, _ = engine(capture, dry_input, reply(("click", {"x": 640, "y": 400})), reply(("finish", {"message": "ok"})),
                        provider="anthropic", model="claude-opus-5-6")
    run(e.run_task("save"))
    f = capture.latest
    mw = min(f.width, e._image_width(f))
    x, y = [v for v in dry_input.b.events if v[0] == "move"][-1][1:]
    assert abs(x - 640 * f.width / mw) < 3 and abs(y - 400 * f.width / mw) < 3
    assert "pixels of the picture" in chat.calls[0]["messages"][0]["content"] and "0-1000" not in json.dumps(chat.calls[0])
    assert chat.calls[0]["effort"] == "medium"


@pytest.mark.parametrize("w, h", [(1920, 1080), (2560, 1600), (3840, 1080), (1080, 1920), (1280, 1024), (800, 600)])
def test_pictures_are_never_shrunk_by_the_model(w, h):
    f = Frame(1, 0.0, 0.0, Region(0, 0, w, h), np.zeros((h, w, 4), np.uint8))
    e = ProviderEngine.__new__(ProviderEngine)
    mw = min(w, e._image_width(f))
    mh = mw * h / w
    assert max(mw, mh) <= 1568 and -(-mw // 28) * -(-mh // 28) <= 1568


def test_what_a_tool_found_reaches_the_model(capture, dry_input):
    ask = ("find_files", {"words": "invoice"})
    e, chat, _ = engine(capture, dry_input, *[reply(ask)] * 4, reply(("finish", {"message": "Found it."})), box=Box("C:\\invoice.pdf " + "x" * 2000))
    assert run(e.run_task("find my invoice")).status == "done"
    assert "C:\\\\invoice.pdf" in user_text(chat.calls[1]) or "C:\\invoice.pdf" in user_text(chat.calls[1])
    assert len(e.toolbox.did) == 3 and "already have its result" in user_text(chat.calls[4])
    assert len(e._history(["1. " + "y" * 3000, "2. a", "3. b", "4. c"])[0]) < 700


def test_nothing_is_sent_without_a_yes_in_any_language(capture, dry_input):
    from opendive.grounding import UIElement

    els = [UIElement(100, 100, 80, 24, "button", "Senden", "atspi")]
    e, chat, ui = engine(capture, dry_input, reply(("click", {"element": 1})), reply(("ask_to_send", {"to": "Anna", "text": "Hallo"})),
                         els=els)

    async def go():
        t = asyncio.ensure_future(e.run_task("schreib Anna Hallo"))
        while not e.gate.waiting:
            await asyncio.sleep(0.01)
        e.gate.answer(False)
        return await t
    res = run(go())
    assert res.status == "done" and "didn't send" in res.summary and ("button", 1, True) not in dry_input.b.events
    assert "call ask_to_send first" in user_text(chat.calls[1])


def test_trouble_is_explained(capture, dry_input):
    e, _, _ = engine(capture, dry_input, Bad(401, "nope"))
    assert run(e.run_task("x")).summary == "Grok did not accept the API key."
    e, _, _ = engine(capture, dry_input, RateLimited(600))
    assert "Grok is busy" in run(e.run_task("x")).summary
    e, _, _ = engine(capture, dry_input, Bad(429, "insufficient_quota"))
    assert "no credits" in run(e.run_task("x")).summary


def test_apps_and_pages_are_opened_the_windows_way(monkeypatch, capture, dry_input):
    did = []
    monkeypatch.setattr(launcher, "_start", lambda what, args=None: did.append(what))
    monkeypatch.setattr(launcher, "INDEX", launcher.AppIndex([], {"spotify": r"C:\Spotify.exe"}))
    e, _, _ = engine(capture, dry_input)
    e._open("Spotify"), e._open("https://a.example/x"), e._open("example.org")
    assert did == [r"C:\Spotify.exe", "https://a.example/x", "https://example.org"]
    with pytest.raises(ValueError):
        e._open("No Such Thing")
    with pytest.raises(ValueError):
        e._open("file:///C:/x.exe")


def test_openrouter_says_what_it_cost(capture, dry_input):
    r = reply(("finish", {"message": "ok"}))
    r.usage.cost = 0.0123
    e, _, _ = engine(capture, dry_input, r, provider="openrouter", model="x/y")
    assert e.costs.unpriced
    run(e.run_task("x"))
    assert not e.costs.unpriced and e.costs.usd == pytest.approx(0.0123)


# ---- settings

def test_the_config_file(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text('[opendive]\nprovider = "anthropic"\n[anthropic]\napi_key = "k"\nmodel = "claude-sonnet-5-6"\nmodels = ["claude-sonnet-5-6"]\n')
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    c = load_config(p, env={"GROQ_API_KEY": "g"})
    assert c.provider == "anthropic" and has_key(c) and providers.model(c) == "claude-sonnet-5-6" and not c.load_warnings
    assert voices.key(c, "groq") == "g" and providers.prices(c) == (2, 0.1, 10)
    config.persist_settings({"model": "claude-opus-5-6"}, p, table="anthropic")
    assert providers.model(load_config(p, env={})) == "claude-opus-5-6"
    monkeypatch.setattr(config, "IS_WINDOWS", False)                     # the others do not know them
    assert load_config(p, env={}).provider == "openai"


def test_what_is_ready_and_what_it_costs():
    C = lambda name, **s: Config(provider=name, providers={name: s})      # noqa: E731
    assert not providers.ready(C("xai")) and providers.ready(C("xai", api_key="k"))
    assert not providers.ready(C("ollama")) and providers.ready(C("ollama", model="qwen3-vl:8b"))
    assert providers.prices(C("ollama", model="x")) == (0, 0, 0) and providers.prices(C("custom", model="x")) == (0, 0, 0)
    assert providers.prices(C("groq", model="x")) is None and providers.prices(C("groq", model="x", price_in=1, price_out=2)) == (1, 1, 2)
    assert providers.prices(C("custom", model="x", base_url="https://ai.example/v1")) is None


def test_switching_the_model_from_the_tray(monkeypatch):
    from opendive import main

    saved = []
    monkeypatch.setattr(main, "persist_settings", lambda u, table="opendive": saved.append((table, u)))
    b = main.Backend.__new__(main.Backend)
    b.cfg = Config(provider="anthropic", providers={"anthropic": {"api_key": "k", "models": ["claude-opus-5-6", "claude-haiku-5-5"]}})
    b.other, b.provider, b.ui, b.on_settings_changed = True, "anthropic", bus.RecordingUi(), None
    b.costs = CostMeter.from_config(b.cfg, "anthropic")
    assert b.active_model() == "claude-opus-5-6" and b.model_list() == ["claude-opus-5-6", "claude-haiku-5-5"]
    b.set_model("claude-haiku-5-5")
    assert b.active_model() == "claude-haiku-5-5" and saved == [("anthropic", {"model": "claude-haiku-5-5"})]
    assert b.costs.in_per_m == 0.1 and not b.costs.unpriced


def test_the_daily_limit_also_counts_the_voice(tmp_path):
    from opendive.spend import SpendTracker

    m = CostMeter.from_config(Config(provider="groq", api_key="k", providers={"groq": {"api_key": "g", "model": "m"}}, voice_service="openai"), "groq")
    t = SpendTracker(m, cap_usd=1.0, cap_tokens=1000, path=tmp_path / "u.json")
    assert m.unpriced and m.audio_per_min > 0 if hasattr(m, "audio_per_min") else m.unpriced
    m.add_extra(1.5)
    assert t.tick().state == "over" and t.blocked()


# ---- who listens

@pytest.mark.parametrize("provider, keys, mode, hears, talks", [
    ("openai", ("openai",), "balanced", "openai", "openai"), ("gemini", ("gemini",), "best", "gemini", "gemini"),
    ("anthropic", (), "balanced", "", ""), ("anthropic", ("openai",), "balanced", "openai", "openai"),
    ("anthropic", ("openai",), "saver", "openai", ""), ("anthropic", ("groq",), "best", "groq", ""),
    ("groq", ("groq", "openai"), "best", "groq", ""), ("mistral", ("mistral",), "best", "mistral", ""),
    ("ollama", ("gemini",), "balanced", "gemini", "gemini"), ("xai", ("mistral", "groq"), "best", "groq", "")])
def test_who_listens(provider, keys, mode, hears, talks):
    c = Config(provider=provider, cost_mode=mode, api_key="k" if "openai" in keys else "", gemini_api_key="k" if "gemini" in keys else "",
               providers={n: {"api_key": "k"} for n in keys if n in ("groq", "mistral")})
    assert (voices.ears(c), voices.talker(c)) == (hears, talks)
    assert (voices.live_prices(c)[0] > 0) is (talks == "openai")


def test_the_choice_of_the_user_counts():
    c = Config(provider="anthropic", api_key="k", providers={"groq": {"api_key": "g"}}, voice_service="groq")
    assert voices.ears(c) == "groq" and voices.talker(c) == ""
    c.voice_service = "mistral"                                           # no key for it
    assert voices.ears(c) == "openai"


def test_other_ears_do_not_push_towards_english(server):
    from opendive.main import Backend

    server.answers = [{"text": " Öffne Spotify "}] * 3
    costs = CostMeter.from_config(Config(provider="groq", providers={}), "groq")
    client = lambda: Backend._openai_client("k", server.url)              # noqa: E731
    hear = lambda n, langs: run(voices.hear(n, client(), b"RIFF", 6.0, costs, langs, ["Siobhan"], Config()))      # noqa: E731
    assert hear("groq", ["de", "en"]) == "Öffne Spotify"
    sent = server.asked[-1][2]
    assert b"whisper-large-v3-turbo" in sent and b"Siobhan" in sent and b'name="language"' not in sent and b"assistant" not in sent
    hear("groq", ["de"])
    assert b'name="language"\r\n\r\nde' in server.asked[-1][2]
    hear("mistral", ["de"])
    assert b"voxtral-mini-latest" in server.asked[-1][2]
    assert costs.usd == pytest.approx(2 * 10 / 3600 * 0.04 + 6 / 60 * 0.003)


# ---- reading aloud

class Token:
    def __init__(self, lang):
        self.lang = lang

    def GetAttribute(self, _n):
        return self.lang


class Sapi:
    Voice = Token("409;9")

    def __init__(self):
        self.said = []

    def GetVoices(self):
        return [Token("409"), Token("407")]

    def Speak(self, text, flags):
        self.said.append((self.Voice.lang, text))


def test_a_voice_that_fits_the_language():
    s = Sapi()
    cat = NS(SetId=lambda *a: None, EnumerateTokens=lambda: [Token("40C")])
    v = voices.WindowsVoice(lambda name: s if "SpVoice" in name else cat)
    assert v.say("Hello", "en") and v.say("Guten Tag 🎹", "de") and v.say("Bonjour", "fr") and v.say("Ok", "")
    assert not v.say("こんにちは", "ja") and not v.say("x", "ka")
    assert s.said == [("409;9", "Hello"), ("407", "Guten Tag "), ("40C", "Bonjour"), ("409;9", "Ok")]
    assert voices.clean("नमस्ते, https://x.example/a?b ठीक है!") == "नमस्ते,  ठीक है!"
