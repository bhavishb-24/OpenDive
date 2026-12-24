import asyncio

from opendive.config import Config
from opendive.live import LIVE_INSTRUCTIONS, LiveSession, Transcript
from opendive.engine import TaskResult
from opendive.safety import ConfirmationGate


class FakeEngine:
    def __init__(self):
        self.gate = ConfirmationGate()
        self.busy = False
        self.calls = []
        self.cancelled = 0

        class A:
            def clear(self):
                pass
        self.annotations = A()

        class C:
            def set_live_seconds(self, s, active=None, paused=None):
                self.s = s

            def video_on(self, on):
                self.video = on

            def label(self):
                return "x"
        self.costs = C()

    async def run_task(self, task, context="", progress=None):
        self.busy = True
        self.calls.append((task, context))
        if progress:
            await progress("working on it", False)
        await asyncio.sleep(0.05)
        self.busy = False
        return TaskResult("done", f"Finished: {task}")

    def cancel(self):
        self.cancelled += 1


def test_transcript_request_extraction():
    t = Transcript()
    t.add("user", "Hey can you ")
    t.add("user", "open the terminal")
    t.add("assistant", "Sure.")
    assert t.take_request() == "Hey can you open the terminal"
    t.add("user", " and make the font bigger")
    assert t.take_request() == "and make the font bigger"
    assert "User:" in t.context() and "Assistant: Sure." in t.context()


def test_session_config_matches_docs():
    s = LiveSession(Config(api_key="k"), FakeEngine(), capture=None)
    c = s.session_config()
    assert c["model"] == "gpt-live-1.2"
    assert c["delegation"]["type"] == "client"
    assert c["instructions"] == LIVE_INSTRUCTIONS
    assert "format" not in c.get("audio", {})          # WebRTC negotiates audio format via SDP
    assert c["wake_policy"] == {"type": "speech"} and c["idle_timeout_s"] == 30
    c2 = LiveSession(Config(api_key="k", live_idle_timeout_s=0), FakeEngine(), capture=None).session_config()
    assert "wake_policy" not in c2


def test_delegation_flow_sends_commentary():
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        sent = []
        s.send = sent.append
        s.loop = asyncio.get_running_loop()
        s.handle_event({"type": "session.started", "session": {"id": "live_1"}})
        s.handle_event({"type": "session.input_transcript.delta", "delta": "open firefox", "start_ms": 0, "end_ms": 900})
        s.handle_event({"type": "session.delegation.created", "offset_ms": 950,
                        "delegation": {"id": "item_abc", "type": "delegation", "target": "client"}})
        await asyncio.sleep(0.2)
        return eng, sent

    eng, sent = asyncio.run(go())
    assert eng.calls[0][0] == "open firefox"
    kinds = [(e["type"], e.get("delegation_id")) for e in sent]
    assert ("session.thinking.append", "item_abc") in kinds
    final = [e for e in sent if e["type"] == "session.commentary.append"][-1]
    assert final["delegation_id"] == "item_abc" and final["content"] == "Finished: open firefox"
    assert all("event_id" in e for e in sent)


def test_spoken_stop_cancels_and_yes_confirms():
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        s.send = lambda e: None
        s.loop = asyncio.get_running_loop()
        eng.busy = True
        s.handle_event({"type": "session.input_transcript.delta", "delta": "stop", "start_ms": 0, "end_ms": 1})
        assert eng.cancelled == 1
        eng.busy = False
        from opendive.safety import Risk
        fut = asyncio.ensure_future(eng.gate.ask(Risk("payment", "Pay $20?"), timeout=2))
        await asyncio.sleep(0.01)
        s.handle_event({"type": "session.input_transcript.delta", "delta": " yes do it", "start_ms": 2, "end_ms": 3})
        return await fut

    assert asyncio.run(go()) is True


def test_typed_text_goes_to_backend():
    async def go():
        eng = FakeEngine()
        s = LiveSession(Config(api_key="k"), eng, capture=None)
        sent = []
        s.send = sent.append
        s.loop = asyncio.get_running_loop()
        s.submit_text("rename file to A0042.txt")
        await asyncio.sleep(0.2)
        return eng, sent

    eng, sent = asyncio.run(go())
    assert eng.calls[0][0] == "rename file to A0042.txt"
    assert sent[0]["type"] == "session.thinking.append" and sent[0]["delegation_id"] is None


def test_video_governor_idles_and_resumes():
    async def go():
        cfg = Config(api_key="k", video_pause_after_idle_s=1, video_fps=8, video_fps_idle=2, video_idle_width=960)
        eng = FakeEngine()
        s = LiveSession(cfg, eng, capture=None)
        s.send = lambda e: None
        s.loop = asyncio.get_running_loop()
        swaps = []

        class Sender:
            async def replaceTrack(self, t):
                swaps.append(t)

        class Track:
            fps = 8
            max_width = 1280
        s._video_sender, s._video_track, s._video_on = Sender(), Track(), True
        s._last_activity -= 20                              # long idle
        gov = asyncio.ensure_future(s._video_governor())
        await asyncio.sleep(0.7)
        assert s._video_track.fps == 2 and s._video_track.max_width == 960 and s._video_on is False
        s.handle_event({"type": "session.input_transcript.delta", "delta": "hey", "start_ms": 0, "end_ms": 1})
        await asyncio.sleep(0.7)
        assert s._video_on is True and s._video_track.fps == 8
        s.closed.set()
        gov.cancel()
        return swaps

    swaps = asyncio.run(go())
    assert swaps[0] is None and swaps[1] is not None
