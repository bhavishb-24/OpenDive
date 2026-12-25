"""OpenDive entry point: wires capture, input, engine, live session, overlay, hotkeys, tray.

Threads:
  * GTK main loop (main thread): overlay, calibration board, tray, text entry
  * backend thread: one asyncio loop running the Live session (aiortc) and the action engine
  * capture thread, hotkey threads, audio callbacks
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import signal
import sys
import threading
from pathlib import Path

from . import __version__, bus, host
from .config import (SPEED_PROFILES, Config, action_prices, calibration_path, config_dir, config_path, grounding_mode,
                     has_key, load_config, model_info, model_label, persist_settings, picker_label, write_sample_config)

log = logging.getLogger("opendive")


# --------------------------------------------------------------------------- backend (asyncio thread)

class Backend:
    quiet_typing = False                         # GUI hook: typing while paused runs the task without opening the microphone
    extra_command = None                         # GUI hook: (text) -> reply when the platform handled it (routines)
    _quiet = None
    _talk: list = []                             # requests and answers of the last minutes, for follow-ups
    other = False
    provider = "openai"        # class defaults keep partially constructed Backends (tests, tools) consistent
    runner = None
    recorder = None
    _replay_task = None
    _pending_skill = None
    _rec_source = None
    _last_teach = ("", 0.0)
    def __init__(self, cfg: Config, ui: bus.NullUi, text_only: bool = False, dry_run: bool = False):
        from .annotations import AnnotationLayer
        from .capture import ScreenCapture
        from .costs import CostMeter
        from .input import InputController
        from .platforms import current
        from .safety import ConfirmationGate

        plat = current()

        self.cfg, self.ui, self.text_only = cfg, ui, text_only
        self.other = host.IS_WINDOWS and cfg.provider not in ("openai", "gemini")     # Claude, Grok, ... (platforms/windows/providers.py)
        self.provider = cfg.provider if self.other or cfg.provider in ("openai", "gemini") else "openai"
        self.loop = getattr(plat, "new_event_loop", asyncio.new_event_loop)()
        self.thread = threading.Thread(target=self._run_loop, name="opendive-backend", daemon=True)
        self.capture = ScreenCapture(plat.make_capture_backend(cfg.capture_backend, cfg.monitor, cfg.capture_fps),
                                     fps=cfg.capture_fps, damage=cfg.capture_damage, idle_fps=2,
                                     exclude=ui.exclusion_rects).start()
        self.capture.sleep_when_idle = host.IS_MAC
        p = cfg.profile
        snapback = False
        if dry_run:
            ib = plat.make_input_backend("dry-run")
        else:
            try:
                from .cursor import make_cursor_backend

                ib, snapback = make_cursor_backend(cfg.cursor_mode, cfg.cursor_fallback_apps, cfg.wayland_input)
            except Exception as e:
                log.warning("cursor backend failed (%s); using the shared pointer", e)
                ib = plat.make_input_backend("auto")
        if hasattr(ib, "on_blocked"):
            ib.on_notice = ui.toast
            ib.on_blocked = lambda title: ui.toast(f"“{title[:40]}” runs as administrator, so Windows blocks OpenDive there")
        self.inp = InputController(ib, p.glide_ms, p.type_delay_ms, on_cursor=ui.agent_cursor, on_action=ui.action_pulse,
                                   snapback=snapback)
        self.annotations = AnnotationLayer(on_change=ui.redraw)
        self.gate = ConfirmationGate()
        self.costs = CostMeter.from_config(cfg, self.provider)
        cal = self._load_cal()
        snapper = None
        if cfg.use_atspi:
            try:
                if host.IS_MAC or host.IS_WINDOWS:
                    AccessibilitySnapper = plat.AccessibilitySnapper
                else:
                    from .atspi import AccessibilitySnapper

                snapper = AccessibilitySnapper()
            except Exception:
                snapper = None
        self.grounder = None
        try:
            from .grounding import Grounder

            collect = (lambda: snapper.collect()) if (snapper is not None and getattr(snapper, "available", False)) else None
            self.grounder = Grounder(cfg.use_ocr, cfg.use_cv, collect, exclude=ui.exclusion_rects)
            log.info("grounding: ocr=%s cv=%s atspi=%s; mode for %s = %s", self.grounder.use_ocr, self.grounder.use_cv,
                     collect is not None, self.active_model(), grounding_mode(cfg, self.active_model()))
        except Exception as e:  # pragma: no cover - host dependent
            log.info("grounding unavailable: %s", e)
        self.client = self._make_client()
        action_client = self.client
        if self.other:
            from .platforms.windows.more_engine import ProviderEngine as engine_cls
            from .platforms.windows.providers import chat_for

            action_client = chat_for(cfg)
        elif self.fast_elements:
            from .elements import BASE_URL, ElementEngine as engine_cls

            if host.IS_WINDOWS:
                from .platforms.windows.more_engine import WindowsElements as engine_cls

            action_client = self._openai_client(cfg.gemini_api_key, BASE_URL, max_retries=0)    # it does its own failover
        elif self.provider == "gemini":
            from .gemini import GeminiActionEngine as engine_cls
        else:
            from .engine import ActionEngine as engine_cls
        self.engine = engine_cls(cfg, action_client, self.capture, self.inp, self.annotations, ui, self.gate,
                                 cal, snapper, self.costs, grounder=self.grounder)
        # v0.3: instant fast-path + early start / multi-intent queue
        self.runner = None
        if cfg.fast_path or cfg.early_start:
            from .fastpath import FastExecutor
            from .intents import IntentRunner

            if host.IS_MAC:
                from .platforms.macos.apps import MacFastExecutor

                fast = MacFastExecutor(self.inp, cfg.browser, snapper) if cfg.fast_path else None
            else:
                make_fast = getattr(plat, "make_fast_executor", FastExecutor)
                fast = make_fast(self.inp, cfg.browser) if cfg.fast_path else None
            self.runner = IntentRunner(self.engine, fast, self.capture, ui)
        self._talk = []
        self.on_quit = None                      # GUI hook: "quit OpenDive", said or typed
        self.on_settings_changed = None          # GUI hook (tray radio items)
        ui.set_model(self.model_status())
        self.session = None
        self.speaker = None
        # v0.4: daily spend cap, teach mode
        from .spend import SpendTracker
        from .teach import Recorder, SkillStore

        self.spend = SpendTracker(self.costs, cfg.daily_spend_cap_usd, cfg.daily_token_cap, on_state=self._on_spend_state)
        self.snapper = snapper
        self.skills = SkillStore()
        ocr = None
        if cfg.use_ocr:
            try:
                from .grounding import ocr_available
                from .teach import ocr_text

                ocr = ocr_text if ocr_available() else None
            except Exception:
                ocr = None
        self.recorder = Recorder(self.capture, snapper, window_title=_active_window_title, ocr=ocr,
                                 exclude=ui.exclusion_rects, screenshot_every=cfg.teach_screenshot_interval_s)
        self.recorder.ignore_combos = {_combo(cfg.hotkey), _combo(cfg.text_hotkey), _combo(cfg.palette_hotkey)}
        self._rec_source = None
        self._pending_skill = None
        self._replay_task = None
        self._last_teach = ("", 0.0)
        self.engine.spend_guard = _TaskGuard(self)
        if self.runner is not None:
            self.runner.intercept = self._intercept
        self._cfg_mtime = _mtime(config_path())

    def active_model(self) -> str:
        if self.other:
            from .platforms.windows import providers

            return providers.model(self.cfg)
        return getattr(self.cfg, self._model_key)

    @property
    def fast_elements(self) -> bool:
        return self.provider == "gemini" and self.cfg.gemini_actions == "elements"

    @property
    def _model_key(self) -> str:
        """Config key of the action model in use."""
        return "gemini_elements_model" if self.fast_elements else \
            "gemini_action_model" if self.provider == "gemini" else "action_model"

    def model_list(self) -> list:
        if self.other:
            from .platforms.windows import providers

            return providers.models(self.cfg)
        return list(self.cfg.gemini_elements_models if self.fast_elements else
                    self.cfg.gemini_models if self.provider == "gemini" else self.cfg.models)

    @property
    def voice_provider(self) -> str:
        """Who holds the live conversation: "openai", "gemini", or "" when nobody can."""
        if not self.other:
            return self.provider
        from .platforms.windows.voices import talker

        return talker(self.cfg)

    def _make_client(self):
        if self.other:                           # for the voice and for looking things up; the engine has its own
            if not (self.cfg.api_key or self.voice_provider):
                return None
            if self.voice_provider != "gemini":
                return self._openai_client(self.cfg.api_key, self.cfg.base_url)
        if self.provider == "gemini" or self.other:
            from .gemini import make_client

            return make_client(self.cfg.gemini_api_key)
        return self._openai_client(self.cfg.api_key, self.cfg.base_url)

    @staticmethod
    def _openai_client(api_key: str, base_url: str, max_retries: int = 1):
        import httpx
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient

        # v0.3: keep TLS connections alive between tasks (httpx default keep-alive is 5 s: every new task paid
        # a fresh TCP+TLS handshake, ~150-400 ms on this hardware)
        http = DefaultAsyncHttpxClient(limits=httpx.Limits(max_connections=20, max_keepalive_connections=8,
                                                           keepalive_expiry=300.0))
        return AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=max_retries, http_client=http)

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.gate.bind(self.loop)
        self.loop.run_forever()

    def start(self):
        self.thread.start()
        self.call(self._housekeeping())
        return self

    # -- v0.4 daily spend cap ---------------------------------------------------------------
    async def _housekeeping(self):
        """Every second: teach-mode screenshots; every 5 s: add the session's spend to today's total, pick up a
        cap changed in the settings app."""
        n = 0
        while True:
            await asyncio.sleep(1.0)
            n += 1
            if self.recorder.active:
                await asyncio.to_thread(self.recorder.maybe_screenshot)
            if n % 5:
                continue
            try:
                m = _mtime(config_path())
                if m != self._cfg_mtime:
                    self._cfg_mtime = m
                    fresh = load_config()
                    if (fresh.daily_spend_cap_usd, fresh.daily_token_cap) != (self.cfg.daily_spend_cap_usd,
                                                                               self.cfg.daily_token_cap):
                        self.cfg.daily_spend_cap_usd, self.cfg.daily_token_cap = fresh.daily_spend_cap_usd, fresh.daily_token_cap
                        self.spend.set_caps(fresh.daily_spend_cap_usd, fresh.daily_token_cap)
                await asyncio.to_thread(self.spend.tick)
            except Exception:
                log.debug("spend tick failed", exc_info=True)

    def _on_spend_state(self, st):
        if st.state == "warn":
            self.ui.toast(f"Heads-up: {st.text} - 80% of your daily cap.")
        elif st.state == "over":
            self.ui.toast(self.spend.refusal())
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is self.loop:
                asyncio.ensure_future(self._spend_stop())
            else:
                self.call(self._spend_stop())

    async def _spend_stop(self):
        if self.session is not None:
            self.session.stop_task()
        if self._replay_task is not None and not self._replay_task.done():
            self.inp.cancel_event.set()
        await self._end_session()

    # -- v0.4 teach mode ------------------------------------------------------------------------
    def _intercept(self, text: str):
        """IntentRunner hook: teach commands never reach the fast-path or the model."""
        return self.teach_command(text, from_runner=True)

    def teach_command(self, text: str, from_runner: bool = False):
        import time as _t

        from .teach import parse_teach_command

        if self.recorder is None:
            return None
        t = (text or "").strip()
        m = re.match(r"^\s*(?:call|name|save)\s+(?:it|this)\s+(?:as\s+)?(.+?)[.!?]*$", t, re.I)
        if self._pending_skill is not None and m:
            return self._save_skill(m.group(1).strip(" \"'"))
        cmd = parse_teach_command(t, self.recorder.active, self.skills.find)
        if cmd is None:
            return None
        last, at = self._last_teach
        if (cmd.kind, cmd.name) == last and _t.monotonic() - at < 4.0:
            return "" if from_runner else None     # the same words arrived twice (early start + transcript check)
        self._last_teach = ((cmd.kind, cmd.name), _t.monotonic())
        if cmd.kind == "start":
            return self.start_teaching(cmd.name)
        if cmd.kind == "cancel":
            self._stop_source()
            self.recorder.cancel()
            self.ui.set_sticky_status(None)
            return "Recording discarded."
        if cmd.kind == "stop":
            return self.stop_teaching(cmd.name)
        if cmd.kind == "list":
            names = self.skills.names()
            return ("Saved skills: " + ", ".join(names)) if names else "No saved skills yet. Say “watch me” to teach one."
        if cmd.kind == "delete":
            return f"Deleted “{cmd.name}”." if self.skills.delete(cmd.name) else f"No skill called “{cmd.name}”."
        if cmd.kind == "run":
            coro = self._replay(cmd.name)
            if from_runner:
                return coro
            self._replay_task = asyncio.run_coroutine_threadsafe(coro, self.loop)
            return f"Running “{cmd.name}”…"
        return None

    def start_teaching(self, name: str = "") -> str:
        if os.environ.get("XDG_SESSION_TYPE") == "wayland":
            return "Teach mode can't record on Wayland yet (no global input monitoring there). Log in to an X11 session to record; replaying works everywhere."
        if self.engine.busy:
            self.stop_or_end()
        if host.IS_MAC:
            from .platforms.macos.teach_source import MacRecordSource as Source
        elif host.IS_WINDOWS:
            from .platforms.windows.teach_source import WindowsRecordSource as Source
        else:
            from .teach import X11RecordSource as Source

        if host.IS_MAC:
            self.capture.sleep_when_idle = False       # each click is remembered with a picture of what was there
            self.capture.set_active(True)
        elif host.IS_WINDOWS:
            self.capture.set_active(True)
        self.recorder.start(name)
        self._rec_source = Source(self.recorder, self.inp.injected_recently)
        if not self._rec_source.start():
            self._stop_source()
            self.recorder.cancel()
            return "Teach mode needs the Accessibility permission. Allow it in Settings." if host.IS_MAC else \
                "I can't follow your mouse and keyboard right now. Restart OpenDive and try again." if host.IS_WINDOWS else \
                "Teach mode needs python-xlib and the X RECORD extension."
        self.ui.set_sticky_status(bus.RECORDING)
        if host.IS_WINDOWS:
            from .platforms.windows.hotkeys import pretty_accel

            return f"Show me{f' “{name}”' if name else ''}. When you're finished, press {pretty_accel(self.cfg.text_hotkey)} and choose Done."
        return "Recording - show me the task, then say “done, call it …”." if not name else \
            f"Recording “{name}” - show me, then say “done”."

    def stop_teaching(self, name: str = "") -> str:
        note = self._stop_source()
        skill = self.recorder.stop(name)
        self.ui.set_sticky_status(None)
        if note:
            self.ui.toast(note)
        if skill is None or not skill.steps:
            return "Nothing was recorded."
        if not (name or self.recorder.name):
            self._pending_skill = skill
            return f"Got {len(skill.steps)} steps. What should I call it? Say “call it …”."
        return self._save_skill(skill.name, skill)

    def _save_skill(self, name: str, skill=None) -> str:
        skill = skill or self._pending_skill
        self._pending_skill = None
        if skill is None:
            return ""
        skill.name = name or skill.name
        try:
            self.skills.save(skill)
        except OSError as e:
            return f"Couldn't save the skill: {e}"
        return f"Saved “{skill.name}” ({len(skill.steps)} steps). Say “do {skill.name}” any time."

    def _stop_source(self) -> str:
        """Returns what the user should know about the recording ("" = nothing)."""
        note = ""
        if self._rec_source is not None:
            self._rec_source.stop()
            note, self._rec_source = getattr(self._rec_source, "note", ""), None
            if host.IS_WINDOWS and self.session is None:
                self.capture.set_active(False)
            if host.IS_MAC:
                self.capture.set_active(False)
                self.capture.sleep_when_idle = not self.live
        return note

    async def _replay(self, name: str):
        from .teach import Replayer

        skill = self.skills.load(name)
        if skill is None:
            return "failed", f"No skill called “{name}”."
        if self.spend.blocked():
            msg = self.spend.refusal()
            self.ui.toast(msg)
            return "refused", msg
        self.ui.set_status(bus.WORKING)
        self.ui.task_cursor(True)
        self.capture.set_active(True)
        if host.IS_WINDOWS:                       # one mouse for two: hide the user's pointer, wait while they move it
            self.inp.task_begin()
        try:
            rp = Replayer(self.engine, self.inp, self.capture, self.snapper, self.grounder, self.ui)
            status, summary = await rp.run(skill)
            log.info("replay %s: %s via %s", name, status, [x["via"] for x in rp.log])
        finally:
            if host.IS_WINDOWS:
                self.inp.task_end()
            self.ui.task_cursor(False)
            self.capture.set_active(False)
            self.ui.set_status(self.engine.idle_status if host.IS_MAC else bus.LISTENING if self.session else bus.PAUSED)
        if status != "cancelled":
            self.ui.reply(summary, True)
        return status, summary

    def call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    # -- session control (thread-safe wrappers)
    @property
    def active(self) -> bool:
        return self.session is not None

    @property
    def live(self) -> bool:
        """Is the microphone open?"""
        from .live import TextSession

        return self.session is not None and not isinstance(self.session, TextSession)

    def start_session(self):
        return self.call(self._start_session())

    async def _start_session(self, typed: bool = False):
        """typed: a session for typed requests only, which never opens the microphone or streams the screen."""
        if self.session is not None:
            return
        if self.spend.blocked():
            self.ui.toast(self.spend.refusal())
            self.ui.set_status(bus.READY if host.IS_MAC else bus.PAUSED)
            return
        from .live import LiveSession, TextSession, friendly_error

        self.engine.calibration = self._load_cal()
        typed = typed or self.text_only
        if host.IS_MAC:
            self.engine.idle_status = bus.READY if typed else bus.LISTENING
            self.capture.sleep_when_idle = typed
        if typed:
            self.session = TextSession(self.engine, self.ui, runner=self.runner)
        else:
            from .media import Speaker

            # silent bubbles (default): the voice model's audio is received but never played, so no output stream
            self.speaker = (Speaker(self.cfg.output_device, level_cb=None)
                            if self.cfg.reply_mode in ("voice", "both") else None)
            if self.voice_provider == "gemini":
                from .gemini import GeminiLiveSession

                self.session = GeminiLiveSession(self.cfg, self.engine, self.capture, self.ui, client=self.client,
                                                 runner=self.runner, speaker=self.speaker)
            else:
                self.session = LiveSession(self.cfg, self.engine, self.capture, self.ui, sdk_client=self.client,
                                           speaker=self.speaker, runner=self.runner)
        self.session.on_command = self.handle_command
        self.session.on_idle = self.end_session
        s = self.session
        s.on_lost = (lambda e: self.call(self._voice_lost(e))) if host.IS_MAC else \
            (lambda why: asyncio.ensure_future(self._session_lost(s, why)))
        try:
            await self.session.connect()
        except Exception as e:
            log.exception("could not start session")
            await self._drop_session()
            if not typed and await self._backup_voice(e):
                return
            self.ui.toast(friendly_error(e))
            self.ui.set_status(bus.PAUSED)
            self.capture.sleep_when_idle = host.IS_MAC

    async def _drop_session(self):
        s, self.session = self.session, None
        self.speaker = None
        if s is not None:
            try:
                await s.close()
            except Exception:
                pass

    async def _session_lost(self, s, why: str):
        """The session ended by itself (connection lost, idle): show it, instead of an orb that seems to listen."""
        if self.session is s:
            await self._end_session()
            self.ui.toast(why)

    async def _voice_lost(self, err):
        """The live voice stopped in the middle of a session."""
        if self.live:
            await self._drop_session()
            if not await self._backup_voice(err):
                self.ui.toast(f"Disconnected: {str(err)[:80]}")
                self.ui.set_status(bus.READY)
                self.capture.sleep_when_idle = True

    async def _backup_voice(self, err) -> bool:
        """Listen with the Mac's own speech recognition when the AI's voice is out of requests. True: handled."""
        if not host.IS_MAC:
            return False
        from .platforms.macos.voice import LocalVoiceSession, is_lost

        if not is_lost(err):
            return False
        self.session = LocalVoiceSession(self.cfg, self.engine, self.capture, self.ui, runner=self.runner)
        self.session.on_command, self.session.on_idle = self.handle_command, self.end_session
        self.ui.toast("the ai's voice is out of reach, so your mac is listening instead. quick commands still work")
        try:
            await self.session.connect()
            log.info("listening with the Mac's own speech recognition")
        except Exception as e:
            log.warning("backup voice: %s", e)
            await self._drop_session()
            self.ui.toast(str(e)[:120])
            self.ui.set_status(bus.READY)
            self.capture.sleep_when_idle = True
        return True

    def end_session(self):
        return self.call(self._end_session())

    async def _end_session(self):
        s, self.session = self.session, None
        if s is not None:
            await s.close()
        if host.IS_MAC:
            self.capture.set_active(False)
            self.capture.sleep_when_idle = True
        self.ui.set_status(bus.READY if host.IS_MAC else bus.PAUSED)

    def toggle_session(self):
        if self.session is None:
            self.start_session()
        elif not self.live and not self.text_only:       # typing so far: now open the microphone
            async def switch():
                await self._end_session()
                await self._start_session()
            self.call(switch())
        else:
            self.end_session()

    def stop_or_end(self):
        """Stop button / double Esc: stop the running task; if idle, end the session."""
        busy = self.engine.busy or (self.runner is not None and self.runner.busy)
        rt = self._replay_task
        if rt is not None and not rt.done():
            self.inp.cancel_event.set()            # replay stops between (or inside) steps
            self.engine.cancel()
            return
        if self.session is not None and (busy or self.gate.waiting):
            if self.gate.waiting:
                self.gate.answer(False)
            self.loop.call_soon_threadsafe(self.session.stop_task)
        elif self.session is not None:
            self.end_session()
        elif self._quiet is not None and (busy or self.gate.waiting):
            if self.gate.waiting:
                self.gate.answer(False)
            self.loop.call_soon_threadsafe(self._quiet.stop_task)

    async def _submit_quiet(self, text: str):
        """One typed request with no voice session: no microphone, no session cost."""
        from .live import TextSession

        if self._quiet is not None:              # replaces the running request, or answers its question
            return self._quiet.submit_text(text)
        self.engine.calibration = self._load_cal()
        s = self._quiet = TextSession(self.engine, self.ui, runner=self.runner)
        s.history = self._talk
        s.on_command, s.loop = self.handle_command, asyncio.get_running_loop()
        self.gate.bind(s.loop)
        s.submit_text(text)
        await asyncio.sleep(0)
        while self.engine.busy or (self.runner is not None and self.runner.busy) or (s._task is not None and not s._task.done()):
            await asyncio.sleep(0.05)
        if self._quiet is s:
            self._quiet = None
            if self.session is None:
                self.ui.set_status(bus.PAUSED)

    def submit_text(self, text: str):
        async def go():
            if self.session is None and self.quiet_typing:
                return await self._submit_quiet(text)
            if self.session is None:
                await self._start_session(typed=host.IS_MAC)
            if self.session is not None:
                self.session.submit_text(text)
        return self.call(go())

    def confirm(self, approved: bool):
        self.gate.answer(approved)

    # -- settings (tray, right-click pill menu, voice/typed commands); persisted to config.toml
    def model_status(self) -> str:
        speed = "fastest" if self.cfg.speed == "fastest" else "default speed"
        return f"{self.active_model()} · {speed}"

    def _persist(self, updates: dict) -> None:
        try:
            persist_settings(updates)
        except Exception as e:
            log.warning("could not save %s to %s: %s", updates, config_path(), e)

    def set_speed(self, speed: str, persist: bool = True):
        if speed not in SPEED_PROFILES:
            return f"Unknown speed {speed}."
        self.cfg.speed = speed
        p = self.cfg.profile
        self.inp.glide_ms, self.inp.type_delay_ms = p.glide_ms, p.type_delay_ms
        msg = f"Speed: {speed}"
        self.ui.toast(msg)
        self.ui.set_model(self.model_status())
        if persist:
            self._persist({"speed": speed})
        if self.on_settings_changed:
            self.on_settings_changed()
        return msg

    def set_model(self, model: str, persist: bool = True) -> str:
        """Switch the action model; the running task picks it up on its next step (no restart)."""
        model = model.strip()
        if not model:
            return ""
        if model == self.active_model():
            msg = f"Already using {model_label(model)}."
            self.ui.toast(msg)
            return msg
        if self.other:
            from .platforms.windows import providers

            mine = self.cfg.providers.setdefault(self.provider, {})
            mine["model"] = model
            p = providers.prices(self.cfg)
            self.costs.set_prices(*(p or (0.0, 0.0, 0.0)))
            self.costs.unpriced = p is None
            if persist:
                persist_settings({"model": model}, table=self.provider)
            msg = f"Switched to {model_label(model)}"
            self.ui.toast(msg)
            self.ui.set_model(self.model_status())
            if self.on_settings_changed:
                self.on_settings_changed()
            return msg
        if self.provider == "gemini":
            choices = self.model_list()
            setattr(self.cfg, self._model_key, model)
            if model not in choices:
                setattr(self.cfg, "gemini_elements_models" if self.fast_elements else "gemini_models", choices + [model])
            self.engine.calibration = self._load_cal(model)
            if persist:
                self._persist({self._model_key: model})
            msg = f"Switched to {model_label(model)}"
            self.ui.toast(msg)
            self.ui.set_model(self.model_status())
            if self.on_settings_changed:
                self.on_settings_changed()
            return msg
        self.cfg.action_model = model
        if model not in self.cfg.models:
            self.cfg.models = list(self.cfg.models) + [model]
        self.engine.calibration = self._load_cal(model)
        self.costs.set_prices(*action_prices(self.cfg, model))
        updates: dict = {"action_model": model}
        info = model_info(model)
        if info is not None and any(k.startswith("price_action_") for k in self.cfg.explicit):
            # keep explicit price lines in config.toml consistent with the model they now describe
            updates.update({"price_action_in_per_m": info.price_in, "price_action_cached_in_per_m": info.price_cached,
                            "price_action_out_per_m": info.price_out})
            self.cfg.price_action_in_per_m, self.cfg.price_action_cached_in_per_m, self.cfg.price_action_out_per_m = (
                info.price_in, info.price_cached, info.price_out)
            self.cfg.prices_for = model
        if persist:
            self._persist(updates)
        msg = f"Switched to {model_label(model)}"
        if self.engine.calibration is None:
            msg += " · calibrate it from the menu for best clicks"
        self.ui.toast(msg)
        self.ui.set_model(self.model_status())
        self.ui.set_cost(self.costs.label())
        log.info("%s; grounding=%s", msg, grounding_mode(self.cfg, model))
        if self.on_settings_changed:
            self.on_settings_changed()
        return msg

    def handle_command(self, text: str) -> str | None:
        """Local commands ("switch to luna", "fastest mode"). Returns the reply when handled."""
        from .commands import parse_command

        if self.extra_command is not None:
            reply = self.extra_command(text)
            if reply:
                return reply
        tc = self.teach_command(text)
        if tc is not None:
            return tc or None
        cmd = parse_command(text, self.model_list(), include_known=self.provider == "openai")
        if cmd is not None and cmd.kind == "quit" and self.on_quit is not None:
            self.loop.call_later(1.2, self.on_quit)
            return "Closing OpenDive. Bye!"
        if cmd is None:
            return None
        if cmd.kind == "model":
            return self.set_model(cmd.value)
        if cmd.kind == "speed":
            return self.set_speed(cmd.value)
        if cmd.kind == "faster":
            return self.set_model(Config().gemini_elements_model) if self.fast_elements else self.set_speed("fastest")
        return None

    def _load_cal(self, model: str | None = None):
        from .geometry import Calibration

        model = model or self.active_model()
        cal = Calibration.load(_cal_path_for(model))
        if cal is None:
            legacy = Calibration.load(calibration_path())          # v0.1 file (one model)
            if legacy is not None and legacy.model in ("", model):
                cal = legacy
                try:
                    legacy.save(_cal_path_for(model))              # migrate to the per-model file
                except OSError:
                    pass
        return cal

    async def calibrate(self, show=None, hide=None):
        from .calibration import run_calibration

        self.ui.set_status(bus.THINKING)
        self.ui.set_overlay_hidden(True)          # the orb/pill must not cover the top-centre ring
        await asyncio.sleep(0.15)
        try:
            cal = await run_calibration(self.capture, self.engine.locate, self.cfg.profile.model_max_width,
                                        self.active_model(), show, hide, progress=None)
        finally:
            self.ui.set_overlay_hidden(False)
        from .geometry import Calibration

        model = self.active_model()
        cal.save(_cal_path_for(model))
        legacy = Calibration.load(calibration_path())
        if self.provider == "openai" and (legacy is None or legacy.model in ("", model)):
            cal.save(calibration_path())          # v0.1 location, only for the same model (never clobber another's)
        self.engine.calibration = cal
        msg = (f"Calibrated {model}: raw error {getattr(cal, 'raw_mean_px', 0):.1f} px → "
               f"{cal.rms_px:.1f} px rms after correction ({cal.points} points)")
        log.info(msg)
        print(msg, file=sys.stderr)
        self.ui.toast(msg)
        self.ui.set_status(bus.LISTENING if self.session else bus.PAUSED)
        return cal

    def shutdown(self):
        self._stop_source()
        try:
            self.call(self._end_session()).result(timeout=20)
        except Exception:
            pass
        self.capture.stop()
        if hasattr(self.inp.b, "close"):
            self.inp.b.close()
        remove = getattr(self.inp.b, "remove", None)       # MPX master: never leave it behind
        if remove is not None:
            try:
                remove()
            except Exception:
                pass
        self.loop.call_soon_threadsafe(self.loop.stop)


class _TaskGuard:
    """engine.spend_guard: refuses model tasks while recording a demonstration or over the daily cap."""

    def __init__(self, backend: "Backend"):
        self.b = backend

    def blocked(self) -> bool:
        return self.b.recorder.active or self.b.spend.blocked()

    def refusal(self) -> str:
        if self.b.recorder.active:
            return "Recording your demonstration - say “done, call it …” when you're finished."
        return self.b.spend.refusal()


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _combo(accel: str) -> str:
    """'<Super><Shift>space' -> 'super+space' (the recorder's key names; Shift is folded into the keysym)."""
    try:
        from .hotkeys import parse_accel

        mods, key = parse_accel(accel)
    except Exception:
        return ""
    names = {"Control": "ctrl", "Ctrl": "ctrl", "Alt": "alt", "Super": "super", "Meta": "super", "Mod4": "super"}
    return "+".join([names[m] for m in mods if m in names] + [key]).lower()


def _active_window_title() -> str:
    if host.IS_MAC:
        from .platforms.macos.apps import frontmost_name

        return frontmost_name()[:60]
    if host.IS_WINDOWS:
        from .platforms.windows.teach_source import front_title

        return front_title()
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return ""
    try:
        from Xlib import X, display

        d = display.Display()
        try:
            root = d.screen().root
            prop = root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
            if not prop or not prop.value[0]:
                return ""
            w = d.create_resource_object("window", int(prop.value[0]))
            cls = w.get_wm_class()
            name = w.get_full_property(d.intern_atom("_NET_WM_NAME"), d.intern_atom("UTF8_STRING"))
            title = name.value.decode("utf-8", "replace") if name and isinstance(name.value, bytes) else ""
            app = cls[1] if cls else ""
            return (app or title)[:60]
        finally:
            d.close()
    except Exception:
        return ""


def _cal_path_for(model: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-._" else "_" for c in model)
    return config_dir() / f"calibration-{safe}.json"


# --------------------------------------------------------------------------- GTK app

def run_gui(cfg: Config, text_only: bool, dry_run: bool, calibrate_only: bool = False) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    GLib.set_prgname("opendive")             # WM_CLASS -> matches the .desktop file (dock icon)
    GLib.set_application_name("OpenDive")

    from .calibration import CalibrationWindow
    from .hotkeys import HotkeyManager
    from .overlay import Overlay, OverlayUi

    holder: dict = {}

    def pill_menu(event):
        menu = build_menu(holder["b"], holder["ui"], holder["cal"], compact=True)
        holder["pill_menu"] = menu           # keep a reference while it is shown
        overlay.menu_open = True             # don't raise the overlay above the menu while it is open
        menu.connect("deactivate", lambda *_: setattr(overlay, "menu_open", False))
        menu.popup_at_pointer(event)

    overlay = Overlay(cfg.accent, on_stop=lambda: holder["b"].stop_or_end(),
                      on_text=lambda t: holder["b"].submit_text(t),
                      on_confirm=lambda ok: holder["b"].confirm(ok), show_cost=cfg.show_cost_pill,
                      on_menu=pill_menu, renderer=cfg.overlay_renderer, max_fps=cfg.overlay_max_fps,
                      idle_fps=cfg.overlay_idle_fps, ui_scale=cfg.overlay_scale,
                      idle_animation=cfg.overlay_idle_animation)
    ui = OverlayUi(overlay)
    holder["ui"] = ui
    backend = Backend(cfg, ui, text_only=text_only, dry_run=dry_run).start()
    holder["b"] = backend
    overlay.annotations = backend.annotations
    calwin = CalibrationWindow()

    def gtk_sync(fn, *a):
        done = threading.Event()

        def run():
            fn(*a)
            done.set()
            return False
        GLib.idle_add(run)
        done.wait(5)

    def do_calibrate(then=None):
        region = backend.capture.region
        fut = backend.call(backend.calibrate(show=lambda board: gtk_sync(calwin.show, board, (region.x, region.y)),
                                             hide=lambda: gtk_sync(calwin.hide)))

        def done(f):
            try:
                f.result()
            except Exception as e:
                ui.toast(f"Calibration failed: {e}")
            if calibrate_only:
                GLib.idle_add(Gtk.main_quit)
            if then is not None:
                then()
        fut.add_done_callback(done)

    holder["cal"] = do_calibrate
    # v0.4 command palette (focus is taken only while open and handed back on close)
    from .palette import CommandPalette

    palette = CommandPalette(on_submit=backend.submit_text, skills=backend.skills.names)
    ui.palette_opener = palette.toggle
    backend.recorder.paused = lambda: palette.is_open or overlay._text_win is not None
    bindings = {cfg.hotkey: backend.toggle_session, cfg.text_hotkey: ui.open_text_input}
    if cfg.palette_hotkey and cfg.palette_hotkey not in bindings:
        bindings[cfg.palette_hotkey] = ui.open_palette
    from .platforms.linux.wayland import is_wayland

    hk = None
    if is_wayland():
        # v0.4: XGrabKey/RECORD can't see native Wayland keys -> GlobalShortcuts portal, else `opendive ctl ...`
        try:
            from .platforms.linux.portal import PortalHotkeys
            from .platforms.linux.wayland import portal_versions

            if portal_versions().get("GlobalShortcuts", 0):
                hk = PortalHotkeys(bindings)
                threading.Thread(target=hk.start, name="opendive-shortcuts", daemon=True).start()
        except Exception as e:
            log.info("GlobalShortcuts portal unavailable (%s); bind `opendive ctl toggle|palette` in your desktop", e)
    else:
        hk = HotkeyManager(
            bindings,
            on_double_esc=backend.stop_or_end, injected_recently=backend.inp.injected_recently)
        hk.start()
    from .ctl import CtlServer

    ctl = CtlServer({"toggle": backend.toggle_session, "palette": palette.toggle, "text": overlay.open_text_input,
                     "stop": backend.stop_or_end}, dispatch=lambda fn: GLib.idle_add(lambda: (fn(), False)[1]))
    ctl.start()
    _make_tray(backend, ui, do_calibrate)

    if calibrate_only:
        ui.set_status(bus.THINKING)
        do_calibrate()
    else:
        cal = backend._load_cal()
        if cal is None or not cal.matches(backend.capture.region.width, backend.capture.region.height):
            ui.toast("First run: calibrating click accuracy (about 20 s)…")
            do_calibrate(then=backend.start_session)
        else:
            backend.start_session()

    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())
    GLib.timeout_add(250, lambda: True)   # let Python see SIGINT
    Gtk.main()
    if hk is not None:
        hk.stop()
    ctl.stop()
    backend.shutdown()
    return 0


def build_menu(backend: Backend, ui, do_calibrate, compact: bool = False):
    """Menu with model + speed radio groups (tray and right-click on the pill)."""
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    menu = Gtk.Menu()

    def item(label, cb):
        mi = Gtk.MenuItem(label=label)
        mi.connect("activate", lambda *_: cb())
        menu.append(mi)
        return mi

    def header(label):
        mi = Gtk.MenuItem(label=label)
        mi.set_sensitive(False)
        menu.append(mi)

    radios: dict = {}
    header("Action model" + ("  (Gemini)" if getattr(backend, "provider", "openai") == "gemini" else ""))
    group = None
    for m in backend.model_list():
        r = Gtk.RadioMenuItem.new_with_label_from_widget(group, picker_label(m))
        group = r
        r.set_active(m == backend.active_model())
        r.connect("toggled", lambda w, m=m: w.get_active() and m != backend.active_model() and backend.set_model(m))
        menu.append(r)
        radios[("model", m)] = r
    menu.append(Gtk.SeparatorMenuItem())
    header("Speed")
    group = None
    for sp, label in (("default", "Default (most accurate)"), ("fastest", "Fastest")):
        r = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
        group = r
        r.set_active(sp == backend.cfg.speed)
        r.connect("toggled", lambda w, sp=sp: w.get_active() and sp != backend.cfg.speed and backend.set_speed(sp))
        menu.append(r)
        radios[("speed", sp)] = r
    menu.append(Gtk.SeparatorMenuItem())
    if not compact:
        item("Start / stop listening  (Super+Shift+Space)", backend.toggle_session)
    item("Type a request…  (Super+Shift+T)", ui.open_text_input)
    item(f"Command palette…  ({_accel_label(backend.cfg.palette_hotkey)})",
         getattr(ui, "open_palette", lambda: None))
    rec = getattr(backend, "recorder", None)
    if rec is not None:
        item("Stop teaching and save" if rec.active else "Teach a skill  (\"watch me\")",
             lambda: ui.toast((backend.stop_teaching() if backend.recorder.active else backend.start_teaching()) or ""))
    item(f"Calibrate clicks for {model_label(backend.active_model())}", do_calibrate)
    item("Settings…", open_settings_window)
    if not compact:
        item("Quit OpenDive", Gtk.main_quit)
    menu.show_all()

    def sync():
        for (kind, val), r in radios.items():
            want = val == (backend.active_model() if kind == "model" else backend.cfg.speed)
            if r.get_active() != want and want:
                r.set_active(True)
    menu._opendive_sync = sync
    return menu


def _accel_label(accel: str) -> str:
    """'<Super>space' -> 'Super+Space'."""
    try:
        from .hotkeys import parse_accel

        mods, key = parse_accel(accel or "")
        return "+".join([*mods, key.capitalize() if len(key) > 1 else key.upper()])
    except Exception:
        return accel or "no hotkey"


def open_settings_window():
    """Settings window from the tray / pill menu: a separate process, so a settings crash can't take the
    overlay down and GTK state stays independent."""
    import subprocess

    try:
        subprocess.Popen([sys.executable, "-m", "opendive", "settings"], start_new_session=True)
    except Exception as e:
        log.warning("could not open settings: %s", e)


def tray_host() -> str:
    """'sni' when a StatusNotifier host is running (AppIndicator works), else 'xembed' / 'none'."""
    try:
        from gi.repository import Gio, GLib

        bus_ = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus_.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                             GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)), GLib.VariantType("(b)"),
                             Gio.DBusCallFlags.NONE, 500, None)
        if res.unpack()[0]:
            return "sni"
    except Exception:
        pass
    try:
        from Xlib import display

        d = display.Display()
        owner = d.get_selection_owner(d.intern_atom(f"_NET_SYSTEM_TRAY_S{d.get_default_screen()}"))
        d.close()
        if owner:
            return "xembed"
    except Exception:
        pass
    return "none"


def _make_tray(backend: Backend, ui, do_calibrate):
    """Tray menu: AppIndicator when a StatusNotifier host runs (GNOME ext., XFCE statusnotifier plugin,
    KDE), else a classic Gtk.StatusIcon (XFCE/Xubuntu systray). Optional: everything is also on hotkeys / the pill."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk

        menu = build_menu(backend, ui, do_calibrate)
        backend.on_settings_changed = lambda: GLib.idle_add(lambda: (menu._opendive_sync(), False)[1])
        icon = _icon_path()
        host = tray_host()
        ind = None
        if host in ("sni", "none"):
            for name in ("AyatanaAppIndicator3", "AppIndicator3"):
                try:
                    gi.require_version(name, "0.1")
                    mod = __import__("gi.repository", fromlist=[name]).__dict__[name]
                    ind = mod.Indicator.new("opendive", str(icon) if icon else "input-mouse", mod.IndicatorCategory.APPLICATION_STATUS)
                    ind.set_status(mod.IndicatorStatus.ACTIVE)
                    ind.set_menu(menu)
                    ind.set_title("OpenDive")
                    break
                except Exception:
                    ind = None
        if ind is None:
            si = Gtk.StatusIcon.new_from_file(str(icon)) if icon else Gtk.StatusIcon.new_from_icon_name("input-mouse")
            si.set_tooltip_text("OpenDive")
            si.connect("popup-menu", lambda s, b, t: menu.popup(None, None, None, None, b, t))
            si.connect("activate", lambda *_: backend.toggle_session())
            ind = si
        log.info("tray: %s (host: %s)", type(ind).__name__, host)
        backend._tray = (ind, menu)  # keep references alive
    except Exception as e:
        log.info("tray unavailable: %s", e)


def _icon_path() -> Path | None:
    for p in (Path(__file__).resolve().parent.parent / "assets" / "opendive-64.png",
              Path.home() / ".local/share/icons/hicolor/64x64/apps/opendive.png"):
        if p.exists():
            return p
    return None


# --------------------------------------------------------------------------- headless / console

def run_console(cfg: Config, text_only: bool, dry_run: bool) -> int:
    ui = bus.ConsoleUi()
    backend = Backend(cfg, ui, text_only=True, dry_run=dry_run).start()
    backend.start_session().result(timeout=30)
    print("OpenDive (console, text mode). Type a request; 'stop' cancels; Ctrl+D quits.", file=sys.stderr)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            if line.lower() in ("stop", "cancel"):
                backend.stop_or_end()
                continue
            backend.submit_text(line)
    except KeyboardInterrupt:
        pass
    backend.shutdown()
    return 0


# --------------------------------------------------------------------------- doctor

def doctor(cfg: Config, fix: bool = False, overlay_test: bool = False) -> int:
    if host.IS_MAC:
        from .platforms.macos.doctor import run

        return run(cfg)
    from .platforms import current

    ok = True
    platform_part = getattr(current(), "run_doctor", None)       # None: Linux, below

    def check(name, cond, hint=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'ok' if cond else '!!'}] {name}" + ("" if cond else f"  -> {hint}"))

    def info(name, value):
        print(f"  [..] {name}: {value}")

    print(f"OpenDive {__version__} doctor")
    check("Python >= 3.10", sys.version_info >= (3, 10), "install python3.10+")
    if platform_part is not None:
        platform_part(cfg, check, info)
    else:
        _doctor_linux_desktop(cfg, check, info, fix)
    if cfg.provider == "gemini":
        check("Gemini API key configured", bool(cfg.gemini_api_key), "export GEMINI_API_KEY=... or `opendive settings`")
    elif cfg.provider != "openai":
        from .platforms.windows.app import doctor_provider

        doctor_provider(cfg, check, info)
    else:
        check("API key configured", bool(cfg.api_key), f"set it with `opendive settings` or edit {config_path()}")
    modules = [("mss", "pip install mss"), ("aiortc", "pip install aiortc"), ("av", "pip install av"),
               ("openai", "pip install -U openai"),
               ("sounddevice", "pip install sounddevice" + ("" if platform_part else "; sudo apt install libportaudio2"))]
    if platform_part is None:
        modules = [("gi", "sudo apt install python3-gi gir1.2-gtk-3.0 (and create the venv with --system-site-packages)"),
                   ("cairo", "sudo apt install python3-gi-cairo"), ("Xlib", "pip install python-xlib")] + modules
    else:
        modules += [("comtypes", "pip install comtypes"), ("PySide6", "pip install PySide6-Essentials")]
    for mod, hint in modules:
        try:
            __import__(mod)
            check(f"python module {mod}", True)
        except Exception:
            check(f"python module {mod}", False, hint)
    # ---- v0.2 optional pieces (missing ones degrade gracefully)
    from . import skin
    from .grounding import cv2_module, ocr_available

    check("skia-python (overlay renderer)", skin.available(),
          "pip install skia-python" + ("" if platform_part else " (needs libegl1); basic cairo overlay is used meanwhile")
          + f" ({skin.unavailable_reason()[:80]})")
    if skin.available():
        tf = skin.typeface("medium")
        info("overlay font", tf.getFamilyName())
        emoji = skin._fallback_for(0x1F600, "bold")
        info("emoji font", emoji.getFamilyName() if emoji else "none (sudo apt install fonts-noto-color-emoji)")
    check("OpenCV (icon/button detection)", cv2_module() is not None, "pip install opencv-python-headless")
    if platform_part is not None:
        info("text recognition (tesseract, optional)", "found" if ocr_available() else
             "not installed; button positions come from UI Automation (winget install UB-Mannheim.TesseractOCR)")
    else:
        check("tesseract OCR (text marks)", ocr_available(), "sudo apt install tesseract-ocr && pip install pytesseract")
    info("grounding", ", ".join(f"{m}: {grounding_mode(cfg, m)}" for m in cfg.models))
    if platform_part is None:
        _doctor_linux_input(cfg, check, info)
    elif cfg.provider in ("openai", "gemini"):
        info("provider", cfg.provider + (f" (actions: {cfg.gemini_action_model}, live: {cfg.gemini_live_model})"
                                         if cfg.provider == "gemini" else f" (actions: {cfg.action_model}, live: {cfg.live_model})"))
    for w in getattr(cfg, "load_warnings", []):
        check(f"config: {w}", False, f"fix it in {config_path()} or with `opendive settings`")
    if cfg.video_fps > 6 or cfg.capture_fps > 8:
        info("CPU tip", f"video_fps = {cfg.video_fps}, capture_fps = {cfg.capture_fps} in config.toml (v0.2 defaults); "
             "v0.3 defaults are 5 / 8 and use less CPU (Settings -> Speed & Accuracy -> Use low-CPU defaults)")
    try:
        import openai

        check("openai SDK has Live support", hasattr(openai.OpenAI(api_key="x"), "live"),
              "pip install -U openai (raw HTTP fallback is used otherwise)")
    except Exception:
        pass
    if cfg.provider == "gemini" and cfg.gemini_api_key:
        try:
            from .gemini import make_client

            gc = make_client(cfg.gemini_api_key)
            for m in dict.fromkeys([cfg.gemini_live_model, cfg.gemini_action_model]):
                try:
                    gc.models.get(model=m)
                    check(f"Gemini model access: {m}", True)
                except Exception as e:
                    check(f"Gemini model access: {m}", False, str(e)[:120])
        except ImportError:
            check("google-genai SDK", False, ".venv/bin/pip install google-genai")
    if cfg.provider == "openai" and cfg.api_key:
        try:
            from openai import OpenAI

            c = OpenAI(api_key=cfg.api_key, base_url=cfg.base_url)
            for m in dict.fromkeys([cfg.live_model, cfg.action_model, *cfg.models]):
                try:
                    c.models.retrieve(m)
                    check(f"model access: {m}", True)
                except Exception as e:
                    check(f"model access: {m}", False, str(e)[:120])
            from .livews import check_connection

            check_connection(cfg, check, info)
        except Exception as e:
            check("OpenAI API reachable", False, str(e)[:120])
    for m in cfg.models:
        p = _cal_path_for(m)
        legacy_ok = False
        if not p.exists() and calibration_path().exists():
            from .geometry import Calibration

            lc = Calibration.load(calibration_path())
            legacy_ok = lc is not None and lc.model in ("", m)
        if platform_part is not None:
            info(f"click calibration for {m}", "done" if p.exists() or legacy_ok else "not needed (optional, tray menu)")
            continue
        check(f"calibration for {m}", p.exists() or legacy_ok,
              f"runs automatically the first time you use it, or: opendive calibrate --action-model {m}")
    if overlay_test:
        res = overlay_selftest()
        check(f"overlay animates ({res.get('fps', 0):.0f} fps, driver: {res.get('mode')}, renderer: {res.get('renderer')})",
              res.get("fps", 0) >= 20, res.get("error") or "the overlay is not redrawing: see the log above")
    print("All good." if ok else "Some checks failed (see hints).")
    return 0 if ok else 1


def _doctor_linux_desktop(cfg: Config, check, info, fix: bool) -> None:
    from .platforms.linux.wayland import doctor_lines, is_wayland

    st = os.environ.get("XDG_SESSION_TYPE", "")
    if is_wayland():
        print("  -- Wayland")
        for label, good, hint in doctor_lines(cfg):
            if good is None:
                info(label, hint) if hint else print(f"  [..] {label}")
            else:
                check(label, good, hint)
        print("  -- general")
    else:
        check("DISPLAY set", bool(os.environ.get("DISPLAY")), "run inside a desktop session")
        info("session", f"X11 (XDG_SESSION_TYPE={st or '?'})")
    # ---- desktop / window manager / compositor
    from .desktop import compositor_advice, detect, enable_xfwm4_compositing

    di = detect()
    info("desktop", f"{di.desktop or '?'} (session {di.session or '?'}, window manager {di.wm or '?'})")
    if di.is_xfce and di.xfwm4:
        info("xfwm4 settings", ", ".join(f"{k}={v}" for k, v in di.xfwm4.items()))
    if fix and not di.compositor and di.is_xfce:
        done, msg = enable_xfwm4_compositing()
        print(f"  [{'ok' if done else '!!'}] enable xfwm4 compositing: {msg}")
        if done:
            import time as _t

            _t.sleep(1.0)
            di = detect()
    check(f"compositor running (transparent overlay){' - ' + di.compositor_name if di.compositor_name else ''}",
          bool(di.compositor), compositor_advice(di) or "run a compositor")
    if di.is_xfce and di.xfwm4.get("vblank_mode") not in (None, "auto", "off", "xpresent", "glx"):
        info("xfwm4 vblank_mode", di.xfwm4.get("vblank_mode"))
    info("tray", {"sni": "StatusNotifier host found -> AppIndicator icon",
                  "xembed": "classic system tray (XFCE Status Tray / Notification Area) -> Gtk.StatusIcon",
                  "none": "no tray found (add the Status Tray Plugin to your panel; everything is also on the pill "
                          "right-click menu and hotkeys)"}.get(di.tray, di.tray or "?"))


def _doctor_linux_input(cfg: Config, check, info) -> None:
    try:
        from Xlib import display

        d = display.Display()
        check("XTEST extension", d.has_extension("XTEST"), "X server without XTEST; xdotool fallback will be used")
        check("RECORD extension (double-Esc stop)", d.has_extension("RECORD"), "double-Esc unavailable; use the stop button / hotkey")
        d.close()
    except Exception as e:
        check("connect to X server", False, str(e))
    check("ffmpeg (capture fallback, VAAPI video)", shutil.which("ffmpeg") is not None, "sudo apt install ffmpeg")
    # ---- v0.3
    info("provider", cfg.provider + (f" (actions: {cfg.gemini_action_model}, live: {cfg.gemini_live_model})"
                                    if cfg.provider == "gemini" else f" (actions: {cfg.action_model}, live: {cfg.live_model})"))
    for tool, why in (("xinput", "OpenDive's own cursor (MPX)"), ("wmctrl", "fast-path window commands"),
                      ("xdotool", "fast-path / input fallback"), ("xdg-open", "fast-path open URL"),
                      ("pactl", "fast-path volume")):
        check(f"{tool} ({why})", shutil.which(tool) is not None, f"sudo apt install {'pulseaudio-utils' if tool == 'pactl' else 'xdg-utils' if tool == 'xdg-open' else tool}")
    from .videoenc import vaapi_available

    ok_va, why_va = vaapi_available(cfg.vaapi_device)
    info("video encoder", f"VAAPI hardware H.264 available" if ok_va else
         f"software x264 (VAAPI: {why_va}; Intel: sudo apt install intel-media-va-driver i965-va-driver vainfo)")
    if shutil.which("xinput"):
        from .cursor import remove_stale_masters

        n = remove_stale_masters()
        if n:
            info("own cursor", f"removed {n} stale OpenDive pointer(s) left by a crash")
        if cfg.cursor_mode in ("auto", "mpx") and os.environ.get("DISPLAY"):
            try:
                from .cursor import MPXBackend

                b = MPXBackend()
                b.remove()
                check("own cursor (MPX second pointer)", True)
            except Exception as e:
                check("own cursor (MPX second pointer)", False, f"{str(e)[:100]} -> snap-back mode is used instead")


def overlay_selftest(seconds: float = 3.0) -> dict:
    """Show the overlay for a few seconds and measure how many frames it really paints."""
    from .platforms import platform_name

    if platform_name() == "windows":
        return _overlay_selftest_windows(seconds)
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk

        from .overlay import Overlay, OverlayUi

        o = Overlay()
        ui = OverlayUi(o)
        ui.set_status(bus.LISTENING)
        ui.toast("OpenDive overlay test")
        res: dict = {}

        def measure():
            res.update(fps=o.stats["draws"] / max(0.5, seconds - 0.5), mode=o.stats["mode"],
                       renderer="skia" if o.use_skia else "cairo", composited=o.composited)
            Gtk.main_quit()
            return False

        GLib.timeout_add(int(seconds * 1000), measure)
        Gtk.main()
        o.win.destroy()
        return res
    except Exception as e:
        return {"fps": 0, "mode": "?", "renderer": "?", "error": str(e)[:160]}


def _overlay_selftest_windows(seconds: float) -> dict:
    try:
        from .platforms.windows.overlay import WindowsOverlay, WindowsOverlayUi

        o = WindowsOverlay()
        ui = WindowsOverlayUi(o)
        ui.set_status(bus.THINKING)
        ui.toast("OpenDive overlay test")
        o.loop.later(seconds, o.loop.quit)
        o.loop.run()
        res = {"fps": o.stats["draws"] / max(0.5, seconds - 0.5), "mode": o.stats["mode"], "renderer": "skia"}
        o.close()
        return res
    except Exception as e:
        return {"fps": 0, "mode": "?", "renderer": "?", "error": str(e)[:160]}


# --------------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    from .platforms import current

    plat = current()
    getattr(plat, "prepare_process", lambda: None)()
    ap = argparse.ArgumentParser(prog="opendive", description="OpenDive - voice/text computer use for Windows, Ubuntu and macOS")
    ap.add_argument("command", nargs="?", default="run",
                    choices=["run", "calibrate", "doctor", "icon", "init-config", "version", "preview", "settings",
                             "migrate-config", "cleanup", "ctl"])
    ap.add_argument("target", nargs="?", help="output dir for `icon` / `preview`")
    ap.add_argument("--text", action="store_true", help="text-only mode (no microphone, no GPT-Live)")
    ap.add_argument("--console", action="store_true", help="no overlay; read requests from stdin (implies --text)")
    ap.add_argument("--speed", choices=sorted(SPEED_PROFILES), help="fastest | default")
    ap.add_argument("--action-model", help="override action_model (e.g. gpt-6-luna) for this run / calibration")
    ap.add_argument("--dry-run", action="store_true", help="log actions instead of moving the real mouse/keyboard")
    ap.add_argument("--fix", action="store_true", help="doctor: enable the xfwm4 compositor if it is off")
    ap.add_argument("--overlay", action="store_true", help="doctor: open the overlay for 3 s and measure its frame rate")
    ap.add_argument("--cpu", action="store_true", help="doctor: measure CPU use over 10 s")
    ap.add_argument("--onboarding", action="store_true", help="settings: start with the first-run setup")
    ap.add_argument("--background", action="store_true", help="Windows: start quietly in the tray, listen on the shortcut")
    ap.add_argument("--ask", default="", metavar="REQUEST", help="run this request right after starting (macOS app)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = load_config()
    if args.speed:
        cfg.speed = args.speed
    if args.action_model:
        cfg.action_model = args.action_model
    cfg.debug = args.debug

    gui = getattr(plat, "run_gui", None)          # None: Linux, whose GTK app loop lives in this file
    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "init-config":
        print(write_sample_config())
        return 0
    if args.command == "icon":
        from .icon import write_icons

        for p in write_icons(Path(args.target or "assets"), cfg.accent):
            print(p)
        return 0
    if args.command == "doctor":
        if args.cpu and gui is not None:
            print("`--cpu` reads /proc and is Linux only; on Windows look at pythonw.exe in Task Manager.")
            return 0
        if args.cpu:
            from .cpu import cpu_report

            return cpu_report(10.0)
        return doctor(cfg, fix=args.fix, overlay_test=args.overlay)
    if args.command == "migrate-config":
        from .config import migrate_config

        added = migrate_config()
        print("added: " + (", ".join(added) if added else "nothing (config already has the current keys)"))
        return 0
    if args.command == "ctl":
        from .ctl import COMMANDS, send

        cmd = args.target or "toggle"
        if cmd not in COMMANDS:
            print(f"usage: opendive ctl {{{'|'.join(COMMANDS)}}}", file=sys.stderr)
            return 2
        if not send(cmd):
            print("OpenDive is not running", file=sys.stderr)
            return 1
        return 0
    if args.command == "cleanup":
        from .cursor import remove_stale_masters

        print(f"removed {remove_stale_masters()} stale OpenDive cursor(s)")
        return 0
    if args.command == "settings" and host.IS_MAC:
        from .platforms.macos.app import run_gui as run_mac

        return run_mac(cfg, setup_only=True, replay=args.onboarding)
    if args.command == "settings":
        run_settings = getattr(plat, "run_settings", None)
        if run_settings is None:
            from .settings_app import run_settings
        return run_settings(onboarding=args.onboarding)
    if args.command == "preview":
        from .preview import render_previews

        out = Path(args.target or "assets/previews")
        for p in render_previews(out):
            print(p)
        from .preview import render_v04_previews

        for p in render_v04_previews(out):
            print(p)
        if os.environ.get("DISPLAY"):
            try:
                from .settings_app import render_settings_previews

                for p in render_settings_previews(out):
                    print(p)
                from .palette import render_palette_preview

                print(render_palette_preview(out / "command-palette.png", ["open youtube and search lofi",
                                             "switch to luna", "summarize this page"], ["morning routine"]))
            except Exception as e:
                print(f"(settings previews skipped: {e})", file=sys.stderr)
        return 0
    if gui is not None and not args.console:
        return _run_platform_gui(plat, gui, cfg, args)
    if host.IS_MAC and not args.console:                 # shows its own setup window when something is missing
        from .platforms.macos.app import run_gui as run_mac

        return run_mac(cfg, args.text, args.dry_run, args.ask, calibrate=args.command == "calibrate")
    missing_key = not has_key(cfg)
    if missing_key and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and not args.console:
        try:                                     # first run without a key: open the setup window instead of failing
            from .settings_app import run_settings

            print("No API key yet: opening OpenDive setup…", file=sys.stderr)
            run_settings(onboarding=True)
            cfg = load_config()
            missing_key = not has_key(cfg)
        except Exception as e:
            log.debug("settings app unavailable: %s", e)
    if cfg.provider == "gemini" and not cfg.gemini_api_key:
        print("provider = \"gemini\" but no Gemini key: export GEMINI_API_KEY=... or run `opendive settings`",
              file=sys.stderr)
        return 2
    if cfg.provider == "openai" and not cfg.api_key:
        print(f"No OpenAI API key. export OPENAI_API_KEY=sk-..., run `opendive settings`, or edit {config_path()}",
              file=sys.stderr)
        return 2
    if gui is None and not host.IS_MAC and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("No desktop session found (DISPLAY / WAYLAND_DISPLAY unset).", file=sys.stderr)
        return 2
    from .platforms.linux.wayland import wants_xwayland_overlay

    if wants_xwayland_overlay(pref=cfg.wayland_overlay) and os.environ.get("DISPLAY"):
        # v0.4: GNOME Wayland has no layer-shell: the overlay windows run under XWayland (capture, input and
        # hotkeys still go through the portals, chosen by XDG_SESSION_TYPE)
        os.environ["GDK_BACKEND"] = "x11"
    if args.console:
        return run_console(cfg, True, args.dry_run)
    try:
        import gi  # noqa: F401
    except ImportError:
        print("PyGObject (python3-gi) not found; falling back to console text mode.", file=sys.stderr)
        return run_console(cfg, True, args.dry_run)
    return run_gui(cfg, args.text, args.dry_run, calibrate_only=args.command == "calibrate")


def _run_platform_gui(plat, gui, cfg: Config, args) -> int:
    """Platforms with their own app module (Windows): one instance, first-run setup, then the overlay."""
    from .platforms.windows.process import acquire_single_instance

    if not acquire_single_instance():
        print("OpenDive is already running (look for the orb next to the clock).", file=sys.stderr)
        return 0
    ready = plat.ensure_setup(cfg)
    if ready is None:
        print("Setup was closed before it was finished. Start OpenDive again whenever you like.", file=sys.stderr)
        return 0
    if ready is not cfg:                          # re-apply the command line on top of the new settings
        ready.speed = args.speed or ready.speed
        ready.action_model = args.action_model or ready.action_model
    return gui(ready, args.text, args.dry_run, calibrate_only=args.command == "calibrate", background=args.background)


if __name__ == "__main__":
    sys.exit(main())
