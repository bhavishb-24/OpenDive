"""GPT-Live over a WebSocket: the backup for networks that block WebRTC (UDP), e.g. many VPNs and offices.

Same session, same events as the data channel, but everything travels over normal HTTPS (port 443). Differences,
from openai-python types/live/*: the client sends `session.start` itself; audio is base64 PCM in
`session.input_audio.append` / `session.output_audio.delta`; there is no video track and no standby
(`wake_policy`, `idle_timeout_s` exist for WebRTC and SIP only).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging

log = logging.getLogger("opendive.live")

RATE = 24000                       # the WebSocket takes 16 or 24 kHz mono PCM16
CHUNK = RATE // 25 * 2             # send 40 ms at a time


class WebSocketLink:
    """Moves events and audio. LiveSession owns it and handles every event except audio."""

    def __init__(self, sdk, on_event, on_closed, speaker=None):
        self.sdk = sdk
        self.on_event = on_event
        self.on_closed = on_closed
        self.speaker = speaker     # None = replies are shown as text only
        self.muted = False
        self.streaming = False     # audio only after session.started
        self.close_reason = ""
        self._conn = None
        self._out: asyncio.Queue = asyncio.Queue()
        self._tasks: list[asyncio.Task] = []

    async def open(self, session: dict, mic) -> None:
        self._conn = await asyncio.wait_for(self.sdk.live.connect().enter(), timeout=15)
        await self._conn.send({"type": "session.start", "session": session})
        self._tasks = [asyncio.ensure_future(c) for c in (self._receive(), self._send(), self._mic(mic))]

    def send(self, event: dict) -> None:
        self._out.put_nowait(event)

    async def _send(self) -> None:
        try:
            while True:
                await self._conn.send(await self._out.get())
        except Exception as e:
            self._ended(e)

    async def _mic(self, mic) -> None:
        import av

        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        buf = b""
        try:
            while True:
                for f in resampler.resample(await mic.recv()):
                    buf += bytes(f.planes[0])[: f.samples * 2]
                if not self.streaming or self.muted:
                    buf = b""
                    continue
                while len(buf) >= CHUNK:
                    part, buf = buf[:CHUNK], buf[CHUNK:]
                    self.send({"type": "session.input_audio.append", "audio": base64.b64encode(part).decode()})
        except Exception as e:
            log.warning("microphone stopped: %r", e)

    async def _receive(self) -> None:
        import av

        up = av.AudioResampler(format="s16", layout="mono", rate=48000)
        try:
            while True:
                ev = json.loads(await self._conn.recv_bytes())
                if ev.get("type") != "session.output_audio.delta":
                    self.on_event(ev)
                elif self.speaker is not None:
                    self._play(av, up, base64.b64decode(ev.get("delta") or ""))
        except Exception as e:
            self._ended(e)

    def _play(self, av, up, pcm: bytes) -> None:
        import numpy as np

        if len(pcm) < 2:
            return
        f = av.AudioFrame.from_ndarray(np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).reshape(1, -1),
                                       format="s16", layout="mono")
        f.sample_rate = RATE
        for o in up.resample(f):
            self.speaker.write(bytes(o.planes[0])[: o.samples * 2])

    def _ended(self, e: Exception) -> None:
        if not self.close_reason:
            self.close_reason = str(e)[:200] or type(e).__name__
            log.info("Live WebSocket ended: %s", self.close_reason)
        self.on_closed()

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._conn is not None:
            try:
                await asyncio.wait_for(self._conn.close(), timeout=3)
            except Exception:
                pass


async def end_orphan(sdk, session_id: str | None) -> None:
    """A WebRTC session that was created but never connected: ask OpenAI to end it, so it cannot keep running."""
    if not session_id:
        return

    async def end() -> None:
        async with sdk.live.sideband.connect(session_id=session_id) as c:
            await c.send({"type": "session.close"})
            while json.loads(await c.recv_bytes()).get("type") != "session.closed":
                pass

    try:
        await asyncio.wait_for(end(), timeout=6)
    except Exception as e:
        log.info("could not end the unused session (it times out by itself): %s", str(e)[:120])


# --------------------------------------------------------------------------- `opendive doctor`

def udp_works(timeout: float = 3.0) -> bool:
    """Can this network do WebRTC? Asks the public STUN server that aiortc uses anyway for our address over UDP."""
    import os
    import socket
    import struct

    tid = os.urandom(12)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout / 2)
            for _ in range(2):
                s.sendto(struct.pack(">HHI", 1, 0, 0x2112A442) + tid, ("stun.l.google.com", 19302))
                try:
                    return s.recv(1024)[8:20] == tid
                except TimeoutError:
                    pass
    except OSError:
        pass
    return False


async def _try_session(cfg) -> None:
    from openai import AsyncOpenAI

    started = {"type": ""}
    async with AsyncOpenAI(api_key=cfg.api_key, base_url=cfg.base_url, max_retries=0) as sdk:
        async with sdk.live.connect() as c:
            await c.send({"type": "session.start", "session": {"model": cfg.live_model}})
            while started["type"] != "session.started":
                started = json.loads(await c.recv_bytes())
                if started["type"] == "error":
                    raise RuntimeError(f"{started['error'].get('message')} ({started['error'].get('code')})")
            await c.send({"type": "session.close"})


def check_connection(cfg, check, info) -> None:
    """Key, credits and network, with real (tiny) requests: listing models works without credits and proves little."""
    from openai import OpenAI

    from .live import friendly_error

    try:
        OpenAI(api_key=cfg.api_key, base_url=cfg.base_url, max_retries=0, timeout=20).responses.create(
            model=cfg.action_model, input="Say ok.", max_output_tokens=16)
        check("OpenAI credits", True)
    except Exception as e:
        check("OpenAI credits", False, friendly_error(e))
    try:
        asyncio.run(asyncio.wait_for(_try_session(cfg), 20))
        check("voice session starts", True)
    except Exception as e:
        check("voice session starts", False, friendly_error(e))
    info("direct voice link (UDP)", "allowed" if udp_works() else
         "blocked by this network, VPN or firewall: OpenDive uses the backup connection, without live video")
