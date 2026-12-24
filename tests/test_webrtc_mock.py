"""End-to-end WebRTC test against a local mock GPT-Live server (aiortc on both ends).

Checks the real client code path: SDK POST /v1/live/sessions with {session, transport:{type:webrtc,sdp}},
offer contains audio + H.264 video, data channel "oai-events", session.started handshake, desktop video
frames actually arrive and decode, delegation -> engine -> session.commentary.append back to the server.
"""
import asyncio
import fractions
import json

import numpy as np
import pytest

aiortc = pytest.importorskip("aiortc")
from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription  # noqa: E402

from opendive.capture import ScreenCapture, StaticBackend  # noqa: E402
from opendive.config import Config  # noqa: E402
from opendive.live import LiveSession  # noqa: E402
from test_live import FakeEngine  # noqa: E402
from conftest import gradient_frame  # noqa: E402


class MockLiveServer:
    def __init__(self):
        self.requests = []
        self.client_events = []
        self.video_frames = 0
        self.video_size = None
        self.audio_frames = 0
        self.pcs = []
        self.done = asyncio.Event()

    async def handle(self, reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        method, path, _ = lines[0].split(" ")
        headers = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        req = json.loads(body)
        self.requests.append((method, path, headers, req))
        answer = await self._answer(req["transport"]["sdp"])
        out = json.dumps({"session": {"id": "live_mock_1"}, "transport": {"type": "webrtc", "sdp": answer}}).encode()
        writer.write(b"HTTP/1.1 201 Created\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(out)).encode() + b"\r\nConnection: close\r\n\r\n" + out)
        await writer.drain()
        writer.close()

    async def _answer(self, offer_sdp):
        pc = RTCPeerConnection()
        self.pcs.append(pc)

        @pc.on("track")
        def on_track(track):
            async def pump():
                while True:
                    try:
                        f = await track.recv()
                    except Exception:
                        return
                    if track.kind == "video":
                        self.video_frames += 1
                        self.video_size = (f.width, f.height)
                    else:
                        self.audio_frames += 1
            asyncio.ensure_future(pump())

        @pc.on("datachannel")
        def on_dc(ch):
            assert ch.label == "oai-events"

            def send(ev):
                ch.send(json.dumps(ev))

            @ch.on("open")
            def _open():
                pass

            @ch.on("message")
            def on_msg(m):
                ev = json.loads(m)
                self.client_events.append(ev)
                if ev["type"] == "session.commentary.append" and ev.get("delegation_id") == "item_del_1":
                    self.done.set()
                if ev["type"] == "session.close":
                    send({"type": "session.closed", "event_id": "e9", "usage": {"seconds": 3.2}})

            async def script():
                await asyncio.sleep(0.3)
                send({"type": "session.started", "event_id": "e1", "session": {"id": "live_mock_1"}})
                await asyncio.sleep(0.2)
                send({"type": "session.input_transcript.delta", "event_id": "e2", "delta": "Open the settings app",
                      "start_ms": 0, "end_ms": 1200})
                send({"type": "session.delegation.created", "event_id": "e3", "offset_ms": 1250,
                      "delegation": {"id": "item_del_1", "type": "delegation", "target": "client"}})
                send({"type": "session.usage.updated", "event_id": "e4", "usage": {"seconds": 2.0}})
            asyncio.ensure_future(script())

        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())
        return pc.localDescription.sdp


class SilenceMic(AudioStreamTrack):
    pass


def test_webrtc_end_to_end(monkeypatch):
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    async def go():
        server = MockLiveServer()
        srv = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        from openai import AsyncOpenAI

        cfg = Config(api_key="sk-test", base_url=f"http://127.0.0.1:{port}/v1", video_fps=10, video_max_width=640)
        sdk = AsyncOpenAI(api_key=cfg.api_key, base_url=cfg.base_url, max_retries=0)
        cap = ScreenCapture(backend=StaticBackend(gradient_frame(1280, 720)), fps=10)
        cap.grab_now()
        eng = FakeEngine()

        class Inp:
            def pointer(self):
                return (100, 100)
        eng.inp = Inp()
        live = LiveSession(cfg, eng, cap, sdk_client=sdk, mic_track=SilenceMic(), speaker=None)
        await live.connect()
        await asyncio.wait_for(server.done.wait(), timeout=15)
        for _ in range(50):                      # let some video flow (an unchanged screen is sent twice a second)
            await asyncio.sleep(0.2)
            if server.video_frames >= 3 and server.audio_frames > 10:
                break
        await live.close()
        for pc in server.pcs:
            await pc.close()
        srv.close()
        return server, live, eng

    server, live, eng = asyncio.run(go())
    method, path, headers, req = server.requests[0]
    assert (method, path) == ("POST", "/v1/live/sessions")
    assert headers["authorization"] == "Bearer sk-test"
    assert req["session"]["model"] == "gpt-live-1.2" and req["session"]["delegation"]["type"] == "client"
    assert req["transport"]["type"] == "webrtc"
    sdp = req["transport"]["sdp"]
    assert "m=audio" in sdp and "m=video" in sdp and "H264" in sdp and "webrtc-datachannel" in sdp
    video_section = sdp.split("m=video")[1].split("m=")[0]
    assert "a=sendonly" in video_section
    assert live.session_id == "live_mock_1"
    assert eng.calls and eng.calls[0][0] == "Open the settings app"
    assert server.video_frames >= 3, server.video_frames
    assert server.video_size == (640, 360)
    assert server.audio_frames > 10
    types = [e["type"] for e in server.client_events]
    assert "session.commentary.append" in types and "session.close" in types
    assert eng.costs.s == 3.2
