"""The network blocks WebRTC (UDP): OpenAI accepts the key and creates the session, but the direct link stays dead.
OpenDive must continue over a WebSocket, and say what is wrong when that fails too."""
import asyncio
import base64
import json
import re

import pytest

pytest.importorskip("aiortc")
websockets = pytest.importorskip("websockets")
from websockets.asyncio.server import serve  # noqa: E402

from opendive import live as L  # noqa: E402
from opendive.capture import ScreenCapture, StaticBackend  # noqa: E402
from opendive.config import Config  # noqa: E402
from test_live import FakeEngine  # noqa: E402
from test_webrtc_mock import MockLiveServer, SilenceMic  # noqa: E402
from conftest import gradient_frame  # noqa: E402


class BlockedServer(MockLiveServer):
    """POST = WebRTC answer with a dead address; GET = WebSocket (main session, or the sideband of an old one)."""

    def __init__(self, start_error=None, drop=False):
        super().__init__()
        self.start_error, self.drop = start_error, drop
        self.start = None
        self.audio = b""
        self.ws_paths, self.ended = [], []

    async def _answer(self, offer):
        sdp = await super()._answer(offer)
        for pc in self.pcs:
            await pc.close()
        return re.sub(r"(a=candidate:\S+ \d \w+ \d+) \S+ \d+", r"\1 192.0.2.1 9", sdp)

    async def ws(self, c):
        path = c.request.path
        self.ws_paths.append(path)
        assert c.request.headers["Authorization"] == "Bearer sk-test"
        if "live_mock_1" in path:
            self.ended.append(json.loads(await c.recv())["type"])
            await c.send(json.dumps({"type": "session.closed", "event_id": "x", "usage": {"seconds": 0}}))
            return
        self.start = json.loads(await c.recv())
        if self.start_error:
            await c.send(json.dumps({"type": "error", "event_id": "e", "error": self.start_error}))
            await asyncio.sleep(5)
            return
        for ev in ({"type": "session.started", "event_id": "e1", "session": {"id": "live_ws"}},
                   {"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x10\x27" * 2400).decode()},
                   {"type": "session.input_transcript.delta", "event_id": "e2", "delta": "Open the settings app"},
                   {"type": "session.delegation.created", "event_id": "e3",
                    "delegation": {"id": "item_del_1", "type": "delegation", "target": "client"}}):
            await c.send(json.dumps(ev))
        async for m in c:
            ev = json.loads(m)
            if ev["type"] == "session.input_audio.append":
                self.audio += base64.b64decode(ev["audio"])
                continue
            self.client_events.append(ev)
            if ev["type"] == "session.commentary.append" and ev.get("delegation_id") == "item_del_1":
                self.done.set()
                if self.drop:
                    return
            if ev["type"] == "session.close":
                await c.send(json.dumps({"type": "session.closed", "event_id": "e9", "usage": {"seconds": 3.2}}))

    async def route(self, reader, writer):
        first = await reader.readexactly(4)
        if first == b"POST":
            r = asyncio.StreamReader()
            r.feed_data(first)

            async def feed():
                while data := await reader.read(65536):
                    r.feed_data(data)
            t = asyncio.ensure_future(feed())
            await self.handle(r, writer)
            t.cancel()
            return
        r2, w2 = await asyncio.open_connection("127.0.0.1", self.ws_port)
        w2.write(first)

        async def pipe(a, b):
            try:
                while data := await a.read(65536):
                    b.write(data)
                    await b.drain()
            except OSError:
                pass
            b.close()
        await asyncio.gather(pipe(reader, w2), pipe(r2, writer))


class FakeSpeaker:
    pcm = b""

    def write(self, pcm):
        self.pcm += pcm

    def clear(self):
        pass

    def close(self):
        pass


@pytest.fixture
def run(monkeypatch):
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(L, "WEBRTC_CONNECT_S", 1)
    monkeypatch.setattr(L, "_webrtc_blocked", False)

    def go(server, body, **cfg):
        async def main():
            from openai import AsyncOpenAI

            wss = await serve(server.ws, "127.0.0.1", 0)
            server.ws_port = wss.sockets[0].getsockname()[1]
            srv = await asyncio.start_server(server.route, "127.0.0.1", 0)
            url = f"http://127.0.0.1:{srv.sockets[0].getsockname()[1]}/v1"
            c = Config(api_key="sk-test", base_url=url, **cfg)
            sdk = AsyncOpenAI(api_key="sk-test", base_url=url, max_retries=0)

            def session():
                cap = ScreenCapture(backend=StaticBackend(gradient_frame(640, 360)), fps=5)
                cap.grab_now()
                eng = FakeEngine()
                eng.inp = type("Inp", (), {"pointer": lambda self: (1, 1)})()
                s = L.LiveSession(c, eng, cap, sdk_client=sdk, mic_track=SilenceMic(), speaker=FakeSpeaker())
                s._make_mic = SilenceMic
                return s
            try:
                return await asyncio.wait_for(body(session), 40)
            finally:
                srv.close()
                wss.close()
        return asyncio.run(main())
    return go


def test_blocked_webrtc_continues_over_websocket(run):
    server = BlockedServer()

    async def body(session):
        s = session()
        await s.connect()
        await asyncio.wait_for(server.done.wait(), 10)
        await asyncio.sleep(0.6)
        await s._orphan
        await s.close()
        again = session()                    # remembered: no second WebRTC attempt
        await again.connect()
        await again.close()
        return s

    s = run(server, body, reply_mode="both")
    assert len(server.requests) == 1
    assert server.ended == ["session.close"]             # the dead WebRTC session does not keep running
    cfg = server.start["session"]
    assert server.start["type"] == "session.start" and cfg["model"] == "gpt-live-1.2"
    assert cfg["audio"]["format"] == {"type": "audio/pcm", "rate": 24000}
    assert "wake_policy" not in cfg and "idle_timeout_s" not in cfg and "no live video" in cfg["instructions"]
    assert s.engine.calls[0][0] == "Open the settings app"
    assert 0.2 < len(server.audio) / 48000 < 4             # seconds of 24 kHz PCM16 that arrived
    assert abs(len(s._speaker.pcm) - 9600) < 400           # 0.1 s at 48 kHz
    assert "session.close" in [e["type"] for e in server.client_events] and s.engine.costs.s == 3.2


def test_openai_error_is_reported_instead_of_a_timeout(run):
    async def body(session):
        s = session()
        with pytest.raises(RuntimeError) as e:
            await s.connect()
        await s.close()
        return e.value
    err = run(BlockedServer(start_error={"type": "x", "code": "insufficient_quota", "message": "You exceeded your quota"}),
              body, live_transport="websocket")
    assert "no credits left" in L.friendly_error(err)


def test_lost_connection_is_noticed(run):
    async def body(session):
        s, lost = session(), asyncio.Event()
        s.on_lost = lambda why: lost.set()
        await s.connect()
        await asyncio.wait_for(lost.wait(), 10)
        await s.close()
    run(BlockedServer(drop=True), body, live_transport="websocket")


def test_webrtc_only_names_the_network(run):
    async def body(session):
        s = session()
        with pytest.raises(L.LinkError, match="network blocks"):
            await s.connect()
        await s.close()
    run(BlockedServer(), body, live_transport="webrtc")


@pytest.mark.parametrize("status,text,expect", [
    (401, "Incorrect API key", "did not accept the API key"), (429, "insufficient_quota", "no credits"),
    (429, "slow down", "limiting requests"), (404, "model_not_found", "no access"), (None, "boom", "Could not connect: boom")])
def test_friendly_errors(status, text, expect):
    e = RuntimeError(text)
    e.status_code = status
    assert expect in L.friendly_error(e)


def test_doctor_checks_credits_and_a_real_session(run, monkeypatch):
    from opendive import livews

    monkeypatch.setattr(livews, "udp_works", lambda: False)
    got = {}

    async def body(session):
        c = session().cfg
        await asyncio.to_thread(livews.check_connection, c, lambda n, ok, hint="": got.update({n: (ok, hint)}),
                                lambda n, v: got.update({n: v}))

    run(BlockedServer(), body)
    assert got["voice session starts"][0] is True and "blocked" in got["direct voice link (UDP)"]
    assert got["OpenAI credits"][0] is False               # the mock has no /responses: must be reported, not raised
