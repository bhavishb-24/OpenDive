"""v0.2 live layer: silent reply bubbles, local commands, text session race fix; backend settings."""
import asyncio

import pytest

from opendive import bus
from opendive.config import Config
from opendive.live import LIVE_INSTRUCTIONS, LIVE_INSTRUCTIONS_VOICE, LiveSession, TextSession
from opendive.engine import TaskResult

from test_live import FakeEngine


def test_bubbles_is_default_and_voice_mode_available():
    s = LiveSession(Config(api_key="k"), FakeEngine(), capture=None)
    c = s.session_config()
    assert c["instructions"] == LIVE_INSTRUCTIONS and "not played aloud" in LIVE_INSTRUCTIONS
    assert c["audio"] == {"output": {"voice": "marin"}}            # only documented fields
    v = LiveSession(Config(api_key="k", reply_mode="voice"), FakeEngine(), capture=None).session_config()
    assert v["instructions"] == LIVE_INSTRUCTIONS_VOICE


def test_output_transcript_becomes_streaming_bubble():
    async def go():
        ui = bus.RecordingUi()
        s = LiveSession(Config(api_key="k"), FakeEngine(), capture=None, ui=ui)
        s.send = lambda e: None
        s.loop = asyncio.get_running_loop()
        s.handle_event({"type": "session.output_transcript.delta", "delta": "On it", "start_ms": 0, "end_ms": 300})
        s.handle_event({"type": "session.output_transcript.delta", "delta": " — opening Settings.", "start_ms": 300, "end_ms": 900})
        await asyncio.sleep(1.4)                       # quiet -> bubble finalised
        s.handle_event({"type": "session.output_transcript.delta", "delta": "Done ✅", "start_ms": 5000, "end_ms": 5400})
        await asyncio.sleep(0.05)
        await s.close()
        return ui.calls

    calls = asyncio.run(go())
    replies = [c for c in calls if c[0] == "reply"]
    assert replies[0] == ("reply", "On it", False)
    assert ("reply", "On it — opening Settings.", True) in replies
    assert replies[-1] == ("reply", "Done ✅", False)


def test_voice_mode_has_no_bubbles():
    async def go():
        ui = bus.RecordingUi()
        s = LiveSession(Config(api_key="k", reply_mode="voice"), FakeEngine(), capture=None, ui=ui)
        s.send = lambda e: None
        s.loop = asyncio.get_running_loop()
        s.handle_event({"type": "session.output_transcript.delta", "delta": "Hi", "start_ms": 0, "end_ms": 1})
        return ui.calls
    assert not [c for c in asyncio.run(go()) if c[0] == "reply"]


def test_delegated_model_switch_is_handled_locally():
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        sent = []
        s.send = sent.append
        s.loop = asyncio.get_running_loop()
        s.on_command = lambda t: "Switched to Luna" if "luna" in t.lower() else None
        s.handle_event({"type": "session.input_transcript.delta", "delta": "switch to luna", "start_ms": 0, "end_ms": 1})
        s.handle_event({"type": "session.delegation.created", "delegation": {"id": "d1", "target": "client"}})
        await asyncio.sleep(0.1)
        return eng, sent

    eng, sent = asyncio.run(go())
    assert eng.calls == []                              # not sent to the action model
    c = [e for e in sent if e["type"] == "session.commentary.append"][0]
    assert c["delegation_id"] == "d1" and c["content"] == "Switched to Luna"


def test_spoken_command_without_delegation_is_caught():
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        sent = []
        s.send = sent.append
        s.loop = asyncio.get_running_loop()
        got = []
        s.on_command = lambda t: (got.append(t), "Switched to Luna")[1] if "luna" in t.lower() else None
        s.handle_event({"type": "session.input_transcript.delta", "delta": "switch to ", "start_ms": 0, "end_ms": 1})
        s.handle_event({"type": "session.input_transcript.delta", "delta": "luna", "start_ms": 1, "end_ms": 2})
        await asyncio.sleep(1.5)
        await s.close()
        return got, sent, s

    got, sent, s = asyncio.run(go())
    assert got == ["switch to luna"]
    assert any(e["type"] == "session.instructions.append" for e in sent)
    assert s.transcript.take_request() == "switch to luna"   # falls back to the last turn, nothing pending


def test_typed_command_and_normal_text():
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        s.send = lambda e: None
        s.loop = asyncio.get_running_loop()
        s.on_command = lambda t: "Speed: fastest" if t == "fastest mode" else None
        s.submit_text("fastest mode")
        s.submit_text("open files")
        await asyncio.sleep(0.2)
        return eng
    assert asyncio.run(go()).calls[0][0] == "open files" and len(asyncio.run(go()).calls) == 1


def test_text_session_waits_for_cancelled_task():
    """v0.1 bug: a new typed task started while the cancelled one was still unwinding."""
    order = []

    class Eng(FakeEngine):
        async def run_task(self, task, context="", progress=None):
            order.append(("start", task))
            try:
                await asyncio.sleep(0.3 if task == "first" else 0.01)
            finally:
                order.append(("end", task))
            return TaskResult("done", task)

        def cancel(self):
            t = s._task
            if t:
                t.cancel()

    async def go():
        global s
        eng = Eng()
        ui = bus.RecordingUi()
        sess = TextSession(eng, ui)
        globals()["s"] = sess
        await sess.connect()
        sess.submit_text("first")
        await asyncio.sleep(0.05)
        sess.submit_text("second")
        await asyncio.sleep(0.4)
        return ui.calls

    calls = asyncio.run(go())
    assert order.index(("end", "first")) < order.index(("start", "second"))
    assert ("reply", "second", True) in calls


def test_drain_consumes_track():
    from opendive.live import _drain

    class T:
        n = 0

        async def recv(self):
            T.n += 1
            if T.n > 5:
                raise RuntimeError("ended")
    asyncio.run(_drain(T()))
    assert T.n == 6


def test_backend_set_model_persists_and_reprices(tmp_path, monkeypatch):
    from opendive import main as M
    from opendive.costs import CostMeter

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("OPENDIVE_CONFIG", raising=False)
    cfgfile = tmp_path / "opendive" / "config.toml"
    cfgfile.parent.mkdir(parents=True)
    cfgfile.write_text('[openai]\napi_key = "sk"\n[opendive]\naction_model = "gpt-6.1-terra"  # mine\n')
    b = M.Backend.__new__(M.Backend)
    b.cfg = M.load_config(cfgfile, env={})
    b.ui = bus.RecordingUi()
    b.costs = CostMeter.from_config(b.cfg)

    class E:
        calibration = None
    b.engine = E()

    class I:
        glide_ms = type_delay_ms = 0
    b.inp = I()
    b.on_settings_changed = None
    assert b.handle_command("switch to luna") == "Switched to Luna · calibrate it from the menu for best clicks"
    assert b.cfg.action_model == "gpt-6-luna" and b.costs.in_per_m == pytest.approx(0.10)
    assert 'action_model = "gpt-6-luna"  # mine' in cfgfile.read_text()
    assert b.handle_command("switch to luna") == "Already using Luna."
    assert b.handle_command("fastest mode") == "Speed: fastest"
    assert M.load_config(cfgfile, env={}).speed == "fastest"
    assert b.handle_command("open firefox") is None
    assert ("set_model", "gpt-6-luna · fastest") in b.ui.calls


def test_per_model_calibration_and_legacy_migration(tmp_path, monkeypatch):
    from opendive import main as M
    from opendive.geometry import Calibration

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    legacy = Calibration(screen_w=1920, screen_h=1080, model="gpt-6.1-terra", points=20)
    legacy.save(M.calibration_path())
    b = M.Backend.__new__(M.Backend)
    b.cfg = Config(api_key="k")
    assert b._load_cal("gpt-6.1-terra").model == "gpt-6.1-terra"          # v0.1 file still used ...
    assert M._cal_path_for("gpt-6.1-terra").exists()                     # ... and migrated
    assert b._load_cal("gpt-6-luna") is None                             # never applied to another model
