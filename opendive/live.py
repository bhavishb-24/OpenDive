"""GPT-Live layer: full-duplex voice + live desktop video over WebRTC, client delegation.
When the network blocks WebRTC, the session runs over a WebSocket without video (livews.py).

Verified against developers.openai.com (Dec 2026):
  * guides/voice-webrtc?api=live - POST /v1/live/sessions with {"session": {...}, "transport":
    {"type": "webrtc", "sdp": offer}} -> 201 {"session": {"id"}, "transport": {"sdp": answer}};
    data channel label "oai-events"; do NOT send session.start; wait for session.started;
    video = send-only transceiver negotiated before the offer, H.264; mic + video on one connection;
    no audio.format for WebRTC; end with session.close -> session.closed.
  * guides/live-delegation (client mode) - delegation {"type": "client", "acknowledgement_delay_ms"};
    session.delegation.created carries metadata only (no task text) -> build the task from
    session.input_transcript.delta; reply with session.commentary.append (spoken) /
    session.thinking.append (silent), plain-string content <= 500 tokens, delegation_id;
    typed input -> session.thinking.append with delegation_id null.
  * openai-python SDK types/live/* - event names, MediaSessionConfigParam, ClientDelegationParam.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import uuid
from typing import Any, Callable

from . import bus, safety
from .config import Config
from .engine import ActionEngine, TaskResult
from .host import localize_prompt
from .safety import is_stop_command, parse_send_ok
from .wording import STYLE

log = logging.getLogger("opendive.live")

_LIVE_RULES = """- For anything that needs the computer to DO something (open, click, type, search, fill, send, move, \
arrange, draw, show, point out), delegate to the backend right away, even while the user is still finishing their \
sentence if the intent is clear. Do not ask for permission to start ordinary tasks. Requests to switch the action \
model or speed (for example "switch to Luna", "fastest mode") are also handled by the backend: delegate them.
- Questions about what is visible on screen you may answer directly from the video, briefly.
- Never claim an action happened until the backend reports it. If the backend says it needs the user's \
OK, ask a clear yes-or-no question and wait.
- If the user changes their mind or corrects you, delegate again with the corrected request.
- If the user says stop or cancel, say "Stopped." and nothing else."""

# Default (reply_mode = "bubbles"): replies are shown as silent on-screen bubbles (Skydive-style); the audio
# track is received but not played, and the output transcript is rendered.
LIVE_INSTRUCTIONS = """You are OpenDive, an assistant that can see the user's whole Linux desktop as live video, \
hears the user, and can operate the computer through your backend.

- Your replies are shown to the user as short captions in a bubble at the top of their screen; they are not \
played aloud. Keep every reply to one short sentence (under 15 words).
- """ + STYLE + "\n" + _LIVE_RULES

LIVE_INSTRUCTIONS_VOICE = """You are OpenDive, a voice assistant that can see the user's whole Linux desktop as \
live video and can operate the computer through your backend.

- Be brief and natural. One short sentence is usually enough. The user is busy watching their screen.
- Sound like a normal person talking to a friend: relaxed, plain words, no hype and no praise.
""" + _LIVE_RULES

# The WebSocket backup carries no video, so Live must not claim to see the screen (the backend still does).
NO_VIDEO_RULE = """

In this session you get no live video. Your backend can see the screen: delegate every question about what is on \
the screen to it, and never guess. Do not mention this to the user."""
WEBRTC_CONNECT_S = 8       # normally 1-3 s; after this the direct link counts as blocked
WS_IDLE_END_S = 180        # the WebSocket has no cheap standby: end a forgotten session

MAX_APPEND_CHARS = 1800   # ~ < 500 tokens per append (docs limit)


def user_pointer_fn(inp):
    """The USER's pointer for the live video (with MPX, inp.pointer() is OpenDive's own cursor)."""
    b = getattr(inp, "b", None)
    fn = getattr(b, "core_pointer", None)
    return fn if fn is not None else inp.pointer


def _eid(prefix: str = "ev") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class Transcript:
    """Keeps user/assistant transcript fragments; extracts the latest request."""

    def __init__(self, max_chars: int = 6000):
        self.max_chars = max_chars
        self.turns: list[list[str]] = []    # [who, text]
        self._task_mark = 0                  # index in user_text where the current request starts
        self.user_text = ""

    def add(self, who: str, delta: str) -> None:
        if not delta:
            return
        if self.turns and self.turns[-1][0] == who:
            self.turns[-1][1] += delta
        else:
            self.turns.append([who, delta])
        if who == "user":
            self.user_text += delta
            if len(self.user_text) > 20000:          # v0.1 grew without bound in long sessions
                cut = len(self.user_text) - 10000
                self.user_text = self.user_text[cut:]
                self._task_mark = max(0, self._task_mark - cut)
        # trim
        total = sum(len(t[1]) for t in self.turns)
        while total > self.max_chars and len(self.turns) > 2:
            total -= len(self.turns.pop(0)[1])

    def pending(self) -> str:
        return self.user_text[self._task_mark:].strip()

    def take_request(self, fallback: bool = True) -> str:
        req = self.user_text[self._task_mark:].strip()
        self._task_mark = len(self.user_text)
        if not req and fallback:
            # Live may delegate on its own (visual trigger) or before the transcript arrives:
            # fall back to the last user turn.
            for who, text in reversed(self.turns):
                if who == "user" and text.strip():
                    return text.strip()
        return req

    def context(self, max_chars: int = 1500) -> str:
        lines, n = [], 0
        for who, text in reversed(self.turns):
            line = f"{'User' if who == 'user' else 'Assistant'}: {text.strip()}"
            n += len(line)
            if n > max_chars:
                break
            lines.append(line)
        return "Recent conversation:\n" + "\n".join(reversed(lines)) if lines else ""


class LinkError(RuntimeError):
    """OpenAI accepted the session, but the direct WebRTC link to it did not come up."""


_webrtc_blocked = False    # remembered until the app restarts, so only the first start waits for the timeout


_PAGE = "AI" if sys.platform == "win32" else "OpenAI"       # where the key is


def friendly_error(e: BaseException) -> str:
    """What to tell the user when a session cannot start."""
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    text = str(e)
    low = text.lower()
    if "insufficient_quota" in low or "billing" in low or "exceeded your current quota" in low:
        return f"Your OpenAI account has no credits left. Add some under Settings > {_PAGE} > Credits."
    if status == 401 or "invalid_api_key" in low:
        return f"OpenAI did not accept the API key. Check it under Settings > {_PAGE}."
    if status in (403, 404) or "model_not_found" in low:
        return "This OpenAI key has no access to the voice model. Check its project and permissions."
    if status == 429:
        return "OpenAI is limiting requests right now. Try again in a minute."
    return f"Could not connect: {text[:160] or type(e).__name__}"


class LiveSession:
    def __init__(self, cfg: Config, engine: ActionEngine, capture, ui: bus.NullUi | None = None,
                 sdk_client: Any = None, mic_track=None, speaker=None, runner=None):
        self.cfg = cfg
        self.engine = engine
        self.capture = capture
        self.ui = ui or bus.NullUi()
        self.sdk = sdk_client
        self.pc = None
        self.dc = None
        self.session_id: str | None = None
        self.started = asyncio.Event()
        self.closed = asyncio.Event()
        self.transcript = Transcript()
        self._mic = mic_track
        self._speaker = speaker
        self._video_sender = None
        self._video_track = None
        self._task: asyncio.Task | None = None
        self._task_delegation: str | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.paused = False
        self.events_seen: list[str] = []
        self._answer_epoch = -1
        self._answer_buf = ""
        self._last_words = 0.0                                       # when the user last said something that is not an answer
        self._last_activity = time.monotonic()
        self._video_on = False
        self._governor: asyncio.Task | None = None
        # v0.2
        self.reply_mode = getattr(cfg, "reply_mode", "bubbles")
        self.on_command: Callable[[str], str | None] | None = None   # local commands ("switch to luna")
        self.on_idle: Callable[[], Any] | None = None                # nobody used the session for live_auto_off_s
        self._reply_buf = ""
        self._reply_last_end = -1
        self._reply_timer = None
        self._cmd_timer = None
        self._answer_timer = None
        self._stop_timer = None
        self._said, self._said_at = "", 0.0                          # the sentence being spoken
        self._sinks: list[asyncio.Task] = []
        self._own_mic = mic_track is None
        self._make_mic: Callable[[], Any] | None = None
        self.ws = None                     # the WebSocket backup, when WebRTC is blocked
        self.on_lost: Callable[[Any], Any] | None = None     # the session ended by itself (error, or a reason for the user)
        self._start_error = ""
        self._closing = False
        self._orphan: asyncio.Task | None = None
        # v0.3: early start + multi-intent queue (None = exact v0.2 behaviour)
        self.voice = VoiceIntents(self, runner, cfg) if runner is not None else None

    # ------------------------------------------------------------------ session config
    def session_config(self, websocket: bool = False) -> dict:
        deleg: dict[str, Any] = {"type": "client"}
        if not self.cfg.acknowledge_delegations:
            deleg["acknowledgement_delay_ms"] = 800
        cfg: dict[str, Any] = {
            "model": self.cfg.live_model,
            "instructions": localize_prompt(LIVE_INSTRUCTIONS_VOICE if self.reply_mode == "voice" else LIVE_INSTRUCTIONS),
            "audio": {"output": {"voice": self.cfg.voice}},
            "delegation": deleg,
        }
        if websocket or not self.cfg.live_video:
            cfg["instructions"] += NO_VIDEO_RULE
        hint = getattr(getattr(self.engine, "toolbox", None), "speech_hint", None)
        if hint is not None:
            cfg["instructions"] += hint()
        if self.cfg.speech_pause in ("short", "long"):       # how soon the model takes its turn; the default is medium
            cfg["speech_eagerness"] = "high" if self.cfg.speech_pause == "short" else "low"
        if websocket:
            cfg["audio"]["format"] = {"type": "audio/pcm", "rate": 24000}
        elif self.cfg.live_idle_timeout_s > 0:
            # Standby when nobody talks (billed at the lower standby rate); microphone speech wakes it.
            # Fields from openai-python types/live/media_session_config_param.py (wake_policy, idle_timeout_s).
            cfg["wake_policy"] = {"type": "speech"}
            cfg["idle_timeout_s"] = int(self.cfg.live_idle_timeout_s)
        return cfg

    # ------------------------------------------------------------------ connect
    async def connect(self) -> None:
        """WebRTC first; if the network blocks it, the same session over a WebSocket (normal HTTPS)."""
        global _webrtc_blocked
        from .media import make_mic_track

        self.loop = asyncio.get_running_loop()
        self.engine.gate.bind(self.loop)
        self.ui.set_status(bus.CONNECTING)
        if self._own_mic:
            self._make_mic = lambda: make_mic_track(self.cfg.input_device, level_cb=self.ui.set_level,
                                                    cleanup=self.cfg.mic_cleanup)
        mode = getattr(self.cfg, "live_transport", "auto")
        can_ws = self.sdk is not None and hasattr(self.sdk, "live")
        if mode == "websocket" and can_ws or mode == "auto" and _webrtc_blocked and can_ws:
            await self._connect_websocket()
        else:
            try:
                await self._connect_webrtc()
            except LinkError as e:
                if mode != "auto" or not can_ws:
                    raise
                log.warning("%s; using the WebSocket connection instead", e)
                await self._drop_webrtc()
                await self._connect_websocket()
                _webrtc_blocked = True
        asyncio.ensure_future(self._watch_end())
        self.ui.set_status(bus.LISTENING)

    async def _drop_webrtc(self) -> None:
        from .livews import end_orphan

        self._orphan = asyncio.ensure_future(end_orphan(self.sdk, self.session_id))
        pc, self.pc, self.dc, self._video_sender, self._video_track = self.pc, None, None, None, None
        for t in self._sinks:
            t.cancel()
        self._sinks = []
        await pc.close()                   # also stops the microphone track: a new one is opened
        if self._make_mic is not None:
            if self._mic is not None:
                self._mic.stop()
            self._mic = None
        self.session_id = None
        self.started, self.closed = asyncio.Event(), asyncio.Event()

    async def _wait_started(self, timeout: float) -> bool:
        """True once session.started arrived, False when it did not. Raises if OpenAI reported an error."""
        waits = [asyncio.ensure_future(self.started.wait()), asyncio.ensure_future(self.closed.wait())]
        end = time.monotonic() + timeout
        try:
            while not self.started.is_set() and not self.closed.is_set() and time.monotonic() < end:
                await asyncio.wait(waits, timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                if self._start_error and not self.started.is_set():
                    raise RuntimeError(self._start_error)
        finally:
            for t in waits:
                t.cancel()
        return self.started.is_set()

    async def _watch_end(self) -> None:
        await self.closed.wait()
        if not self._closing and self.on_lost is not None:
            self.on_lost("The connection to OpenAI ended. Press the shortcut to start again.")

    async def _connect_websocket(self) -> None:
        from .livews import WebSocketLink

        if self._mic is None:
            self._mic = self._make_mic()
        speaker = self._speaker if self.reply_mode in ("voice", "both") else None
        self.ws = WebSocketLink(self.sdk, self.handle_event, self.closed.set, speaker)
        await self.ws.open(self.session_config(websocket=True), self._mic)
        if not await self._wait_started(15):
            raise RuntimeError("OpenAI did not start the voice session"
                               + (f" ({self.ws.close_reason})" if self.ws.close_reason else ""))
        self.ws.streaming = True
        log.info("GPT-Live connected over WebSocket")
        self._governor = asyncio.ensure_future(self._voice_governor())

    def _unused(self, idle_for: float) -> bool:
        """Ends a session nobody uses. The WebSocket has no cheap standby, so it always has a limit."""
        limit = self.cfg.live_end_idle_s or (WS_IDLE_END_S if self.ws is not None and self.cfg.live_idle_timeout_s > 0 else 0)
        if limit <= 0 or idle_for <= limit or self.on_lost is None or self.engine.gate.waiting:
            return False
        self.on_lost("Stopped listening to save credits. Press the shortcut to continue.")
        return True

    async def _voice_governor(self) -> None:
        """No video to steer here: keep the capture rate in step, and end a session nobody uses."""
        while not self.closed.is_set():
            await asyncio.sleep(0.5)
            if getattr(self.engine, "busy", False):
                self._last_activity = time.monotonic()
            idle_for = time.monotonic() - self._last_activity
            if self.capture is not None and hasattr(self.capture, "set_active"):
                self.capture.set_active(idle_for < 8 and not self.paused)
            if self._unused(idle_for):
                return

    async def _connect_webrtc(self) -> None:
        from aiortc import RTCPeerConnection, RTCRtpSender, RTCSessionDescription

        from .media import make_screen_track

        pc = RTCPeerConnection()
        self.pc = pc

        @pc.on("track")
        def on_track(track):
            if track.kind != "audio":
                return
            if self._speaker is not None and self.reply_mode in ("voice", "both"):
                self._sinks.append(asyncio.ensure_future(self._speaker.consume(track)))
            else:
                # silent bubbles: still read the track (an unread aiortc track buffers forever) and drop it
                self._sinks.append(asyncio.ensure_future(_drain(track)))

        @pc.on("connectionstatechange")
        async def on_state():
            log.info("WebRTC state: %s", pc.connectionState)
            if self.pc is pc and pc.connectionState in ("failed", "closed"):
                self.closed.set()

        # microphone
        if self._mic is None:
            self._mic = self._make_mic()
        pc.addTrack(self._mic)
        if self.cfg.live_video:
            # desktop video: send-only transceiver, H.264 preferred (required by GPT-Live video)
            self._video_track = make_screen_track(
                self.capture, self.cfg.video_fps, self.cfg.video_max_width,
                pointer_fn=user_pointer_fn(self.engine.inp) if self.cfg.draw_pointer_in_video else None,
                encoder=getattr(self.cfg, "video_encoder", "auto"), device=getattr(self.cfg, "vaapi_device", "/dev/dri/renderD128"),
                on_change=getattr(self.cfg, "video_on_change", True))
            tr = pc.addTransceiver(self._video_track, direction="sendonly")
            caps = RTCRtpSender.getCapabilities("video")
            h264 = [c for c in caps.codecs if c.mimeType.lower() == "video/h264"]
            rtx = [c for c in caps.codecs if c.mimeType.lower() == "video/rtx"]
            if h264:
                tr.setCodecPreferences(h264 + rtx)
            self._video_sender = tr.sender
        # event channel must exist before the offer
        self.dc = pc.createDataChannel("oai-events")
        self.dc.on("message", self._on_message)
        self.dc.on("close", lambda: self.closed.set() if self.pc is pc else None)

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)        # aiortc gathers ICE here
        answer_sdp, self.session_id = await self._exchange(pc.localDescription.sdp)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type="answer"))
        # no public address found = UDP is most likely blocked: don't make the user wait as long
        end = time.monotonic() + (WEBRTC_CONNECT_S if " typ srflx" in pc.localDescription.sdp else WEBRTC_CONNECT_S / 2)
        while pc.connectionState != "connected" and not self.started.is_set():
            if pc.connectionState in ("failed", "closed") or time.monotonic() > end:
                raise LinkError(f"OpenAI accepted the key, but this network blocks the direct voice link "
                                f"(WebRTC {pc.connectionState}). Try without VPN or on another network")
            await asyncio.sleep(0.05)
        if not await self._wait_started(12):
            raise LinkError("GPT-Live did not send session.started")
        if not self.cfg.live_video:
            self._governor = asyncio.ensure_future(self._voice_governor())
            return
        self._video_on = True
        self.engine.costs.video_on(True)
        self._governor = asyncio.ensure_future(self._video_governor())

    # ------------------------------------------------------------------ cost-aware video
    def touch(self) -> None:
        """Mark user/agent activity (speech, typing, delegation)."""
        self._last_activity = time.monotonic()
        if not self._video_on and not self.paused and self.loop is not None:
            asyncio.ensure_future(self._set_video(True))

    async def _set_video(self, on: bool) -> None:
        if on == self._video_on or self._video_sender is None:
            return
        self._video_on = on
        await self._video_sender.replaceTrack(self._video_track if on else None)
        self.engine.costs.video_on(on)
        self.instructions(
            "Screen sharing resumed; use new frames for the current view. Don't announce this change." if on else
            "Screen sharing paused while idle; treat earlier frames as history. If asked about the screen, the "
            "view resumes as soon as the user speaks. Don't announce this change.")

    async def _video_governor(self) -> None:
        """High fps/res only while acting or talking; low when idle; off after a long idle."""
        while not self.closed.is_set():
            await asyncio.sleep(0.5)
            if self._video_track is None or self.paused:
                continue
            busy = bool(getattr(self.engine, "busy", False))
            if busy:
                self._last_activity = time.monotonic()
            idle_for = time.monotonic() - self._last_activity
            active = busy or idle_for < 8
            if self._unused(idle_for):
                return
            if self.capture is not None and hasattr(self.capture, "set_active"):
                self.capture.set_active(active)
            self._video_track.fps = self.cfg.video_fps if active else self.cfg.video_fps_idle
            self._video_track.max_width = self.cfg.video_max_width if active else self.cfg.video_idle_width
            limit = self.cfg.video_pause_after_idle_s
            if limit > 0 and idle_for > limit and self._video_on:
                await self._set_video(False)
            elif active and not self._video_on:
                await self._set_video(True)

    async def _exchange(self, offer_sdp: str) -> tuple[str, str | None]:
        body = {"session": self.session_config(), "transport": {"type": "webrtc", "sdp": offer_sdp}}
        if self.sdk is not None and hasattr(self.sdk, "live"):
            res = await self.sdk.live.create(**body)
            return res.transport.sdp, res.session.id
        # Raw HTTP fallback for SDKs without Live support (same endpoint as the SDK uses).
        import httpx

        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(self.cfg.base_url.rstrip("/") + "/live/sessions", json=body,
                                headers={"Authorization": f"Bearer {self.cfg.api_key}"})
            if r.status_code >= 300:
                raise RuntimeError(f"Live session creation failed: HTTP {r.status_code} {r.text[:300]}")
            data = r.json()
            return data["transport"]["sdp"], data.get("session", {}).get("id")

    # ------------------------------------------------------------------ sending
    def send(self, event: dict) -> None:
        """Send a client event. Thread-safe."""
        if self.loop is None or (self.dc is None and self.ws is None):
            return
        payload = json.dumps(event)

        def _do():
            if self.ws is not None:
                self.ws.send(event)
            elif self.dc is not None and self.dc.readyState == "open":
                self.dc.send(payload)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            _do()
        else:
            self.loop.call_soon_threadsafe(_do)

    def thinking(self, content: str, delegation_id: str | None = None) -> None:
        self.send({"type": "session.thinking.append", "event_id": _eid("think"),
                   "delegation_id": delegation_id, "content": content[:MAX_APPEND_CHARS]})

    def commentary(self, content: str, delegation_id: str | None = None) -> None:
        self.send({"type": "session.commentary.append", "event_id": _eid("say"),
                   "delegation_id": delegation_id, "content": content[:MAX_APPEND_CHARS]})

    def instructions(self, content: str) -> None:
        self.send({"type": "session.instructions.append", "event_id": _eid("instr"),
                   "delegation_id": None, "content": content[:MAX_APPEND_CHARS]})

    # ------------------------------------------------------------------ receiving
    def _on_message(self, data) -> None:
        try:
            ev = json.loads(data)
        except (TypeError, ValueError):
            return
        self.handle_event(ev)

    def handle_event(self, ev: dict) -> None:
        et = ev.get("type", "")
        self.events_seen.append(et)
        if et == "session.started":
            self.session_id = (ev.get("session") or {}).get("id") or self.session_id
            self.started.set()
        elif et == "session.input_transcript.delta":
            self.touch()
            delta = ev.get("delta", "")
            self.transcript.add("user", delta)
            self.ui.caption("you", delta)
            self._on_user_speech(delta)
        elif et == "session.output_transcript.delta":
            self.transcript.add("assistant", ev.get("delta", ""))
            self.ui.caption("opendive", ev.get("delta", ""))
            if self.reply_mode in ("bubbles", "both"):
                self._on_reply_delta(ev.get("delta", ""), ev.get("start_ms"), ev.get("end_ms"))
        elif et == "session.delegation.created":
            d = ev.get("delegation") or {}
            if d.get("target", "client") == "client":
                self.touch()
                if not self.transcript.pending() and self.loop is not None and not ev.get("_retry"):
                    # the delegation can arrive before the transcript of what was said: wait a moment for it
                    # instead of re-running the previous request (v0.2 did that)
                    retry = dict(ev, _retry=True)
                    self.loop.call_later(0.6, lambda: self.handle_event(retry))
                    return
                req = self.transcript.take_request(fallback=False)
                if not req:
                    last = next((t for w, t in reversed(self.transcript.turns) if w == "user" and t.strip()), "")
                    req = ("(No new words were transcribed. Look at the screen and help with what is visible; the "
                           f"user's last words were: \"{last.strip()[:200]}\" - do not simply repeat that task.)"
                           if last else "")
                self._start_task(d.get("id"), req)
        elif et == "session.usage.updated":
            usage = ev.get("usage") or {}
            if "seconds" in usage:
                self.engine.costs.set_live_seconds(float(usage["seconds"]), usage.get("active_seconds"),
                                                   usage.get("paused_seconds"))
                self.ui.set_cost(self.engine.costs.label())
        elif et == "session.resumed":
            self.touch()                 # standby ended (user spoke): make sure the live view is on
        elif et == "session.closed":
            usage = ev.get("usage") or {}
            if "seconds" in usage:
                self.engine.costs.set_live_seconds(float(usage["seconds"]))
            self.closed.set()
        elif et == "error":
            err = ev.get("error") or {}
            log.error("GPT-Live error: %s", err)
            if not self.started.is_set():      # connect() reports it
                self._start_error = f"{err.get('message', err)} ({err.get('code', 'error')})"
                return
            self.ui.toast(f"Live error: {err.get('message', err)}")

    # ------------------------------------------------------------------ silent reply bubbles
    def _on_reply_delta(self, delta: str, start_ms=None, end_ms=None) -> None:
        if not delta:
            return
        if (self._reply_buf and isinstance(start_ms, (int, float)) and self._reply_last_end >= 0
                and start_ms - self._reply_last_end > 1500):
            self.ui.reply(self._reply_buf.strip(), True)      # a new turn: close the previous bubble
            self._reply_buf = ""
        self._reply_buf += delta
        if isinstance(end_ms, (int, float)):
            self._reply_last_end = end_ms
        self.ui.reply(self._reply_buf.strip(), False)
        self._schedule(lambda: self._finish_reply(), "_reply_timer", 1.2)

    def _finish_reply(self) -> None:
        if self._reply_buf.strip():
            self.ui.reply(self._reply_buf.strip(), True)
        self._reply_buf = ""

    def _schedule(self, fn, attr: str, delay: float) -> None:
        if self.loop is None:
            return
        old = getattr(self, attr)
        if old is not None:
            old.cancel()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            setattr(self, attr, self.loop.call_later(delay, fn))
        else:
            self.loop.call_soon_threadsafe(lambda: setattr(self, attr, self.loop.call_later(delay, fn)))

    # ------------------------------------------------------------------ local commands
    def _try_command(self, text: str, delegation_id: str | None = None) -> bool:
        if not self.on_command or not text:
            return False
        try:
            reply = self.on_command(text)
        except Exception:
            log.exception("command failed")
            return False
        if not reply:
            return False
        if delegation_id:
            self.commentary(reply, delegation_id)
        else:
            self.instructions(f"The app handled the user's request locally: {reply} Don't announce this change.")
        self.ui.toast(reply)
        return True

    def _check_spoken_command(self) -> None:
        """Live may answer "switch to luna" itself instead of delegating: catch it after the user pauses."""
        pending = self.transcript.user_text[self.transcript._task_mark:].strip()
        if pending and self._try_command(pending):
            self.transcript.take_request()

    def _check_other_stop(self) -> None:
        if is_stop_command(self._said) and (self.engine.busy or self.voice is not None and self.voice.runner.busy):
            self.stop_task(spoken=True)

    def _on_user_speech(self, delta: str) -> None:
        if self.on_command is not None:
            self._schedule(self._check_spoken_command, "_cmd_timer", 1.3)
        # stop words act locally and immediately (no round trip)
        recent = self.transcript.user_text[-60:]
        busy = self.engine.busy or (self.voice is not None and self.voice.runner.busy)
        if busy and is_stop_command(delta.strip() or recent, whole=False):
            self.stop_task(spoken=True)
            return
        if busy and safety.other_stop is not None:       # "para" is stop in Spanish, and also "for": wait for the end
            self._said = (self._said if time.monotonic() - self._said_at < 1.5 else "") + delta
            self._said_at = time.monotonic()
            self._schedule(self._check_other_stop, "_stop_timer", 0.6)
        # yes/no for a pending confirmation: only speech since the question was asked counts
        gate = self.engine.gate
        if gate.waiting:
            if self._answer_epoch != gate.epoch:
                self._answer_epoch, self._answer_buf = gate.epoch, ""
            self._answer_buf = (self._answer_buf + delta)[-120:]
            if gate.pending is not None and (gate.pending.category == "send" or safety.other_answer is not None) and parse_send_ok(self._answer_buf) is not False:
                # "yes" may go on with "but say ...": a yes counts once the user has stopped talking
                self._schedule(lambda: gate.offer_text(self._answer_buf), "_answer_timer", 0.9)
            else:
                gate.offer_text(self._answer_buf)
            return
        self._last_words = time.monotonic()
        if self.voice is not None:
            self.voice.on_speech()

    # ------------------------------------------------------------------ tasks
    def _was_an_answer(self) -> bool:
        """The voice model also hears the "yes" and may ask for the message to be sent once more."""
        gate = self.engine.gate
        if gate.waiting:
            if gate.pending is None or gate.pending.category != "send":
                return False
            heard = self._answer_buf.strip() if self._answer_epoch == gate.epoch else ""
            return not heard or parse_send_ok(heard) is not None
        return gate.answered_at > self._last_words and time.monotonic() - gate.answered_at < 15

    def _start_task(self, delegation_id: str | None, request: str) -> None:
        if delegation_id and self._was_an_answer():
            self.commentary("The app is already dealing with this. Nothing else to do.", delegation_id)
            return
        gate = self.engine.gate
        if self.voice is not None and gate.waiting and gate.pending is not None and gate.pending.category == "send":
            self.voice.runner.cancel_all()                 # something else was asked instead of answering
        if self.voice is not None:
            return self.voice.on_delegation(delegation_id, request)
        if request and self._try_command(request, delegation_id):
            return
        if not request:
            request = "(The user did not say anything specific; look at the screen and help with what is visible.)"
        if not self.cfg.acknowledge_delegations and delegation_id:
            self.thinking("", delegation_id)   # cancels the automatic acknowledgement (docs)
        if self._task and not self._task.done():
            # interrupt and redirect: newest request supersedes the running one
            prev = self._task_delegation
            self.engine.cancel()
            if prev:
                self.thinking("The previous task was superseded by the user's newer request.", prev)
        context = self.transcript.context()
        self._task_delegation = delegation_id
        prev_task = self._task
        self._task = asyncio.ensure_future(self._run(delegation_id, request, context, prev_task))

    async def _run(self, delegation_id: str | None, request: str, context: str, prev: asyncio.Task | None = None) -> TaskResult:
        # let a cancelled predecessor unwind (its input thread sees the cancel flag within ~5 ms)
        if prev is not None and not prev.done():
            await asyncio.wait({prev}, timeout=3)
            await asyncio.sleep(0.08)

        async def progress(text: str, speak: bool):
            (self.commentary if speak else self.thinking)(text, delegation_id)

        res = await self.engine.run_task(request, context, progress)
        if res.status == "cancelled":
            if delegation_id:
                self.thinking("The task was stopped by the user. Nothing more is running.", delegation_id)
        else:
            self.commentary(res.summary, delegation_id)
        return res

    def submit_text(self, text: str) -> None:
        """Typed request: mirror into the conversation and send the exact text to the backend."""
        text = text.strip()
        if not text:
            return
        if self.engine.gate.offer_text(text):
            return
        if self._try_command(text):
            return
        self.transcript.add("user", text + " ")
        self.touch()
        self.thinking(f'The caller typed "{text}". It has been sent to the backend; do not repeat it back.')
        self.transcript.take_request()
        if self.voice is not None:
            self.voice.on_typed(text)
            return
        self._task_delegation = None
        prev_task = self._task
        if prev_task and not prev_task.done():
            self.engine.cancel()
        self._task = asyncio.ensure_future(self._run(None, text, self.transcript.context(), prev_task))

    def stop_task(self, spoken: bool = False) -> None:
        if self.voice is not None:
            self.voice.stop()
        self.engine.cancel()
        self.engine.annotations.clear()
        if self._speaker is not None:
            self._speaker.clear()
        self.ui.set_status(bus.LISTENING)
        if not spoken:
            self.instructions("The user pressed stop. All computer actions were cancelled. Don't announce this change.")

    async def set_paused(self, paused: bool) -> None:
        """Pause = mute mic + stop video frames (billing for video stops; session stays)."""
        self.paused = paused
        if self.ws is not None:
            self.ws.muted = paused
        self.send({"type": "session.input_audio.mute" if paused else "session.input_audio.unmute", "event_id": _eid("mute")})
        await self._set_video(not paused)
        self.ui.set_status(bus.PAUSED if paused else bus.LISTENING)

    async def close(self) -> None:
        self._closing = True
        self.engine.cancel()
        if self._governor is not None:
            self._governor.cancel()
        for t in (self._reply_timer, self._cmd_timer, self._answer_timer):
            if t is not None:
                t.cancel()
        for t in self._sinks:
            t.cancel()
        self.engine.costs.video_on(False)
        if self.started.is_set() and not self.closed.is_set() and (
                self.ws is not None or self.dc is not None and self.dc.readyState == "open"):
            self.send({"type": "session.close", "event_id": _eid("close")})
            try:
                await asyncio.wait_for(self.closed.wait(), timeout=15)
            except asyncio.TimeoutError:
                log.warning("Incomplete finalization: no session.closed event")
        if self.voice is not None:
            self.voice.stop()
        if self.ws is not None:
            await self.ws.close()
        if self.pc is not None:
            await self.pc.close()
        if self._own_mic and self._mic is not None:
            try:                       # v0.2 leaked one PortAudio input stream per session (mic stayed open)
                self._mic.stop()
            except Exception:
                pass
        if self._speaker is not None:
            self._speaker.close()


class VoiceIntents:
    """Glue between a voice session (GPT-Live or Gemini Live) and the IntentRunner (v0.3 early start).

    The session must provide: transcript, ui, commentary(text, delegation_id), thinking(text, delegation_id),
    instructions(text), _try_command(text, delegation_id), loop, engine."""

    def __init__(self, session, runner, cfg):
        from .intents import EarlyStarter

        self.s = session
        self.runner = runner
        self.cfg = cfg
        models_fn = lambda: list(getattr(cfg, "models", []) or [])  # noqa: E731
        self.early = EarlyStarter(models_fn, fast_enabled=runner.fast is not None) if getattr(cfg, "early_start", True) else None
        self.models_fn = models_fn
        self.group: int | None = None              # group of the utterance being spoken
        self.deleg: dict[int, str | None] = {}     # group -> delegation id
        self.done: dict[int, tuple[str, str]] = {}  # finished groups not yet reported to a delegation
        self._timer = None
        runner.report = self._report
        runner.progress = None
        self.warmed = 0.0
        self._raw = ""

    def _utt(self) -> str:
        t = self.s.transcript
        return t.user_text[t._task_mark:]

    def _ensure_group(self) -> int:
        if self.group is None:
            self.group = self.runner.new_group()
        return self.group

    # ---- speech (partial transcript)
    def on_speech(self) -> None:
        eng = self.s.engine
        if hasattr(eng, "prewarm"):
            try:
                eng.prewarm()
            except Exception:
                pass
        self.tick()

    def tick(self) -> None:
        if self.early is None:
            return
        utt = self._utt()
        self._raw = utt
        for c in self.early.feed(utt):
            self._apply(c, early=True)
        delay = self.early.poll_after_s()
        if delay and self.s.loop is not None:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = self.s.loop.call_later(delay, self.tick)

    def _apply(self, c, early: bool) -> None:
        g = self._ensure_group()
        if c.correction:
            dropped = self.runner.cancel_last()
            if dropped:
                log.info("correction: dropped %r", dropped)
        if c.text:
            if self.s._try_command(c.text, None):
                self.s.transcript.take_request()       # handled: the pause-timer must not run it again
                if self.early is not None:
                    self.early.reset()
                self.group = None
                return
            self.runner.submit(c.text, early=early, group=g, context=self.s.transcript.context(),
                               models=self.models_fn())

    # ---- delegation from the voice model
    def on_delegation(self, delegation_id: str | None, request: str) -> None:
        from .intents import CORRECTION, split_clauses

        utt = request
        g = self.group
        early_ran = g is not None and self.runner.ran_in(g)
        rest = request
        if self.early is not None and early_ran:
            # the transcript mark has already moved past this utterance: cut what early start consumed
            raw = getattr(self, "_raw", "") or ""
            lead = len(raw) - len(raw.lstrip())
            rest = request[max(0, self.early.consumed - lead):] if request.startswith(raw.strip()[:20]) else \
                self.early.remaining(raw)
        if self.early is not None:
            self.early.reset()
        self._raw = ""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.group = None
        if early_ran:
            self.deleg[g] = delegation_id
            for c in split_clauses(rest, final=True):
                if c.correction or c.text:
                    self.group = g
                    self._apply(c, early=False)
                    self.group = None
            if g in self.done and not self.runner.pending_in(g):
                st, summary = self.done.pop(g)
                self._send_result(delegation_id, st, summary)
            return
        if not utt:
            utt = "(The user did not say anything specific; look at the screen and help with what is visible.)"
        if self.s._try_command(utt, delegation_id):
            return
        if not self.cfg.acknowledge_delegations and delegation_id:
            self.s.thinking("", delegation_id)
        g = self.runner.new_group()
        self.deleg[g] = delegation_id
        if CORRECTION.match(utt.strip()) and self.runner.busy:
            self.runner.cancel_all()
        clauses = [c for c in split_clauses(utt, final=True) if c.text]
        if not clauses:
            clauses_text = [utt]
        else:
            clauses_text = [c.text for c in clauses]
        ctx = self.s.transcript.context()
        for t in clauses_text:
            self.runner.submit(t, group=g, context=ctx, models=self.models_fn())

    def on_typed(self, text: str) -> None:
        from .intents import split_clauses

        if self.runner.busy:
            self.runner.cancel_all()          # typed requests supersede (v0.2 semantics)
        g = self.runner.new_group()
        self.deleg[g] = None
        clauses = [c.text for c in split_clauses(text, final=True) if c.text] or [text]
        ctx = self.s.transcript.context()
        for t in clauses:
            self.runner.submit(t, group=g, context=ctx, models=self.models_fn())

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.runner.cancel_all()
        if self.early is not None:
            self.early.consumed = len(self._utt())

    # ---- results
    def _report(self, group: int, status: str, summary: str) -> None:
        if group in self.deleg:
            prev = self.done.pop(group, None)            # part of this utterance finished before the delegation
            if prev and prev[1] and status != "cancelled":
                summary = (prev[1] + " " + summary).strip()
            self._send_result(self.deleg.pop(group), status, summary)
        else:
            self.done[group] = (status, summary)          # early start finished before the delegation arrived
            while len(self.done) > 20:
                self.done.pop(next(iter(self.done)))
            if status != "cancelled" and summary:
                self.s.thinking(f"The app already did this for the user (no need to delegate it again): {summary}", None)

    def _send_result(self, delegation_id, status: str, summary: str) -> None:
        if status == "cancelled":
            if delegation_id:
                self.s.thinking("The task was stopped by the user. Nothing more is running.", delegation_id)
            return
        self.s.commentary(summary or "Done.", delegation_id)


class TextSession:
    """No voice, no WebRTC: typed requests go straight to the action engine."""

    def __init__(self, engine: ActionEngine, ui: bus.NullUi | None = None, runner=None):
        self.engine = engine
        self.ui = ui or bus.NullUi()
        self.runner = runner
        if runner is not None:
            runner.report = self._report
        self._task: asyncio.Task | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.last_result: TaskResult | None = None
        self.on_command: Callable[[str], str | None] | None = None
        self.history: list[tuple[float, str, str]] = []      # (when, request, answer), so "now make it shorter" works
        self._asked = ""

    def context(self) -> str:
        now = time.monotonic()
        lines = [f"User: {q[:300]}\nYou: {a[:600]}" for t, q, a in self.history[-4:] if now - t < 600]
        return "Earlier in this conversation:\n" + "\n".join(lines) if lines else ""

    def _remember(self, answer: str) -> None:
        if self._asked and answer:
            self.history.append((time.monotonic(), self._asked, answer))
            del self.history[:-8]

    async def connect(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.engine.gate.bind(self.loop)
        self.ui.set_status(getattr(self.engine, "idle_status", bus.LISTENING))

    def submit_text(self, text: str) -> None:
        text = text.strip()
        if not text or self.engine.gate.offer_text(text):
            return
        if self.on_command is not None:
            reply = self.on_command(text)
            if reply:
                self.ui.toast(reply)
                return
        context, self._asked = self.context(), text
        if self.runner is not None:
            from .intents import split_clauses

            if self.runner.busy:
                self.runner.cancel_all()
            g = self.runner.new_group()
            for t in [c.text for c in split_clauses(text, final=True) if c.text] or [text]:
                self.runner.submit(t, group=g, context=context)
            return
        prev = self._task
        if prev and not prev.done():
            self.engine.cancel()

        async def progress(t, speak):
            self.ui.caption("opendive", t)

        async def run():
            # v0.1 started the new task while the cancelled one was still unwinding (its finally reset
            # busy/status and the shared cancel flag); wait for it like LiveSession does
            if prev is not None and not prev.done():
                await asyncio.wait({prev}, timeout=3)
                await asyncio.sleep(0.05)
            res = await self.engine.run_task(text, context, progress)
            self.last_result = res
            if res.status != "cancelled":
                self._remember(res.summary)
            self.ui.caption("opendive", res.summary)
            if res.status != "cancelled":
                self.ui.reply(res.summary, True)
            return res

        self._task = asyncio.ensure_future(run())

    def _report(self, group: int, status: str, summary: str) -> None:
        if status != "cancelled" and summary:
            self._remember(summary)
            self.ui.caption("opendive", summary)
            self.ui.reply(summary, True)

    def stop_task(self, spoken: bool = False) -> None:
        if self.runner is not None:
            self.runner.cancel_all()
        self.engine.cancel()
        self.engine.annotations.clear()

    async def set_paused(self, paused: bool) -> None:
        self.ui.set_status(bus.PAUSED if paused else bus.LISTENING)

    async def close(self) -> None:
        self.engine.cancel()


async def _drain(track) -> None:
    """Consume and discard a remote media track."""
    while True:
        try:
            await track.recv()
        except Exception:
            return
