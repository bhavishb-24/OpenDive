"""The Windows app: overlay, tray icon, shortcuts and the backend, wired together on the main thread."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from pathlib import Path

from ... import bus
from ...config import Config, config_path, has_key, load_config
from . import privacy, process, quick
from . import win32 as w

log = logging.getLogger("opendive.windows")
QUIET = "Your microphone is very quiet. Turn it up in the Windows sound settings, or move closer"
SEARCH_USD = 0.01                                  # per web search, on top of the tokens

# config keys that can change while OpenDive runs; anything else restarts it (takes about two seconds)
LIVE_KEYS = {"close_to_tray", "settings_theme", "daily_spend_cap_usd", "daily_token_cap", "live_plan", "allow_commands", "speech_pause", "speech_language", "reply_language", "speech_words", "mic_cleanup", "input_device", "private_apps", "speed", "action_model", "gemini_action_model", "models", "gemini_models", "settings_first_run_done"}


def _shortcuts() -> None:
    from . import shortcuts

    try:
        shortcuts.refresh()
    except Exception as e:
        log.warning("shortcuts: %s", e)


def icon_path() -> Path | None:
    p = Path(__file__).with_name("opendive.ico")
    return p if p.exists() else None


def ensure_setup(cfg: Config) -> Config | None:
    """First run: open the setup window (its own process) and wait. None = closed without finishing."""
    def missing(c: Config) -> bool:
        return not has_key(c)
    if not missing(cfg) and cfg.settings_first_run_done:
        return cfg
    if process.spawn("settings", "--onboarding", wait=True).wait() != 0:
        process.error_box("The setup window could not be opened. Please run \"Install OpenDive.cmd\" again.\n\n"
                          f"Details: {process.log_path()}")
        return None
    new = load_config()
    new.debug = cfg.debug
    return None if missing(new) or not new.settings_first_run_done else new


def apply_cost_mode(cfg: Config) -> Config:
    """Windows starts out economical. Anything set by hand in config.toml wins."""
    mode = cfg.cost_mode if cfg.cost_mode in ("best", "balanced", "saver") else "balanced"
    want = {"best": {"live_end_idle_s": 600},
            "balanced": {"live_video": False, "live_idle_timeout_s": 10, "live_end_idle_s": 120}}.get(mode, {})
    if mode == "saver":                            # voice goes through dictation.py; this is for the case it cannot
        want = {"live_video": False, "live_idle_timeout_s": 5, "live_end_idle_s": 60}
    return cfg.merged(cost_mode=mode, **{k: v for k, v in want.items() if k not in cfg.explicit})


def changed_keys(old: Config, new: Config) -> set[str]:
    import dataclasses

    skip = {"explicit", "prices_for", "load_warnings", "debug"}
    return {f.name for f in dataclasses.fields(Config) if f.name not in skip and getattr(old, f.name) != getattr(new, f.name)}


class App:
    def __init__(self, cfg: Config, text_only: bool, dry_run: bool, window: bool = False):
        from ...main import Backend
        from .hotkeys import HotkeyManager, pretty_accel
        from .link import AppLink
        from .overlay import CalibrationBoard, UiLoop, WindowsOverlay, WindowsOverlayUi
        from .tray import TrayIcon

        class Ui(WindowsOverlayUi):
            """The overlay, and the same news for the window."""

            def set_sticky_status(ui, status):
                ui.sticky = status
                ui.set_status(status or (bus.LISTENING if self.backend.live else bus.PAUSED))
                self.link.update(recording=bool(status))

            def set_status(ui, status):
                status = ui.sticky or status             # "Recording…" stays until the user is done
                super().set_status(status)
                self.link.update(status=status)

            def set_cost(ui, text):
                super().set_cost(text)
                self.link.update(cost=text)

            def caption(ui, who, text):
                super().caption(who, text)
                if who == "you":
                    self.link.say("you", text, more=True, append=True)

            def reply(ui, text, final=True):
                super().reply(text, final)
                if final and not self.backend.active and self.backend.cfg.reply_mode in ("voice", "both"):
                    self.speak(text)
                self.link.say("opendive", text, more=not final)

            def toast(ui, text):
                super().toast(text)
                self.link.say("note", text)

        from .speech import teach_other_languages

        teach_other_languages()                    # yes, no and stop
        privacy.names = list(cfg.private_apps)     # before the first picture is taken
        self.cfg = cfg
        self.dictation = self._test = None
        self._ears = self._voice = None                 # client of the service that listens; the voice of Windows
        self._no_voice: set[str] = set()                # languages the user was told Windows cannot speak yet
        self._waiting: dict[str, tuple[float, dict]] = {}
        self._window_env: dict[str, str] = {}
        self._settings = None
        self._history: list[str] | None = None
        self._skills: list[dict] = []
        self._skills_at = 0
        self.backend = None
        self.link = AppLink(self.on_window)
        if window:
            self.open_window()               # first, so something is on screen while the rest loads
        self.loop = UiLoop()
        w.user32.SetPropW(self.loop.hwnd, process.VERSION_PROP, process.VERSION)
        self.overlay = WindowsOverlay(
            cfg.accent, on_stop=self.stop, on_text=self.submit,
            on_confirm=lambda ok: self.backend.confirm(ok), show_cost=cfg.show_cost_pill, on_menu=lambda _e: self.menu(),
            renderer=cfg.overlay_renderer, max_fps=cfg.overlay_max_fps, idle_fps=cfg.overlay_idle_fps,
            ui_scale=cfg.overlay_scale, idle_animation=cfg.overlay_idle_animation, loop=self.loop, monitor=cfg.monitor)
        self.ui = Ui(self.overlay)
        self.backend = Backend(cfg, self.ui, text_only=text_only, dry_run=dry_run).start()
        self.overlay.annotations = self.backend.annotations
        self.overlay.suggest = self.suggest
        self.backend.on_quit = self.loop.quit
        self.make_tools()
        self.board = CalibrationBoard()
        self._restart = False
        self._changed_at = 0.0
        self._disk = load_config()
        self._mtime = self._config_mtime()
        self._monitors = w.monitors()
        self.hotkeys = HotkeyManager(
            {cfg.hotkey: self.toggle, cfg.text_hotkey: self.ui.open_text_input}, on_double_esc=self.stop,
            injected_recently=self.backend.inp.injected_recently, on_problem=self.ui.toast)
        self.hotkeys.start()
        self.hotkeys.ready.wait(3)
        used = self.hotkeys.active
        self.keys = {"listen": pretty_accel(used.get(cfg.hotkey, "")), "text": pretty_accel(used.get(cfg.text_hotkey, ""))}
        self.tray = TrayIcon(self.loop, icon_path(), self.open_window, self.menu)
        if self.keys["listen"]:
            self.tray.set_tip(f"OpenDive · {self.keys['listen']} to talk")
        self.loop.listeners[w.WM_DISPLAYCHANGE] = lambda *_: self.loop.later(0.3, self.check_monitors)
        self.loop.listeners[process.WM_SHOW] = lambda *_: self.loop.post(self.show)
        self.loop.every(2.0, self.check_monitors)
        self.loop.every(1.0, self.check_config)
        self.loop.every(0.1, self.publish)
        self.loop.every(1.0, self.check_plans)
        self.loop.every(1.0, self.check_window)
        self.loop.every(1.0, self.check_cost)
        self.loop.every(1.0, self.check_skills)
        self.publish()
        self.loop.later(3.0, self.log_state)

    # -- actions (main thread or hotkey thread)
    def toggle(self) -> None:
        if not (self.backend.active or self.dictation is not None and self.dictation.active) and self.over_limit():
            return
        if self.dictation is not None and not self.backend.active:
            c = self.recorder(self.on_dictation, self.on_speech)       # with the settings as they are now
            if not self.dictation.active:
                self.dictation = c
            self.dictation.toggle()
        elif not self.backend.active and not self.backend.text_only and not self.backend.voice_provider:
            self.ui.toast(self.no_ears())
        else:
            self.backend.toggle_session()

    def no_ears(self) -> str:
        from .providers import LABELS

        return f"{LABELS.get(self.backend.provider)} cannot hear you. Type your request, or add a key for the voice under AI in the window"

    def stop(self) -> None:
        if self.backend.recorder.active:             # nothing of what was shown gets lost
            src = self.backend._rec_source
            if src is not None:
                src.by_escape = True
            return self.finish_teaching()
        if self.dictation is not None and self.dictation.active:
            self.dictation.cancel()
        elif self._waiting:                          # a scheduled routine that is about to start
            self._waiting.clear()
            self.ui.toast("Skipped")
        else:
            self.backend.stop_or_end()

    # -- teach mode and the text box
    def finish_teaching(self) -> None:
        threading.Thread(target=lambda: self.ui.reply(self.backend.stop_teaching(), True), daemon=True).start()

    def suggest(self, query: str) -> list[tuple[str, str, str]]:
        """Rows under the text box."""
        from ...palette import build_rows, load_history, row_command

        if self.backend.recorder.active:
            return [r for r in (("Save it", "Done", "done"), ("Forget it", "Cancel the recording", "cancel the recording"))
                    if query.lower() in r[1].lower()]
        if self.backend._pending_skill is not None:
            return [("Save as", query, f"call it {query}")] if query and not query.lower().startswith("call it") else []
        if self._history is None:
            self._history = load_history()
        return [("Learned" if k == "skill" else "Recent", t, row_command(k, t))
                for k, t in build_rows(query, self._history, [s["name"] for s in self._skills], 6)]

    def check_skills(self) -> None:
        """Tell the window when a task was added or deleted."""
        store = self.backend.skills
        try:
            stamp = store.root.stat().st_mtime_ns
        except OSError:
            stamp = 0
        if stamp != self._skills_at:
            self._skills_at = stamp
            self._skills = [{"name": s["name"], "steps": s["steps"]} for s in store.list()]
            self.link.update(skills=self._skills)

    # -- "saver": one request per press instead of a live conversation
    def make_dictation(self):
        from .voices import ears

        b = self.backend
        if b.text_only or not ears(b.cfg) or b.voice_provider and b.cfg.cost_mode != "saver":
            return None
        return self.recorder(self.on_dictation, self.on_speech)

    def recorder(self, on_state, on_wav):
        from .dictation import Dictation
        from .speech import PAUSES

        c = self.backend.cfg
        return Dictation(c.input_device, self.ui.set_level, on_state, on_wav, pause_s=PAUSES.get(c.speech_pause, 1.3),
                         cleanup=c.mic_cleanup)

    def names(self) -> list[str]:
        """What this user is likely to mention by name: their own list, routines, connected apps."""
        from .speech import clean_words

        return clean_words([*self.backend.cfg.speech_words, *(r["name"] for r in self.planner.routines),
                            *(a["name"] for a in self.connections.apps.values())])

    def transcribe(self, wav: bytes, seconds: float):
        from . import speech, voices
        from .launcher import INDEX

        b = self.backend
        who = voices.ears(b.cfg)
        words = speech.clean_words([*self.names(), *speech.app_names(INDEX)])

        async def hear():
            if self._ears is None:                       # made on the thread that uses it
                self._ears = b.client if who == "openai" or not b.other else voices.client_for(b.cfg, who)
            return await voices.hear(who, self._ears, wav, seconds, b.costs, speech.languages(b.cfg), words, b.cfg)
        return b.call(hear())

    def why(self, e: BaseException) -> str:
        """What to tell the user when listening failed."""
        from ...live import friendly_error
        from . import providers, voices

        who = voices.ears(self.backend.cfg)
        return friendly_error(e) if who in ("openai", "") else providers.explain(who, e)

    def hear_test(self) -> None:
        """The Test button on the Voice page: what would OpenDive understand?"""
        b = self.backend
        tell = lambda text: self.link.update(heard=text)                   # noqa: E731
        if self._test is not None and self._test.active:
            return self._test.toggle()
        from .voices import ears

        if not ears(b.cfg):
            return tell(self.no_ears() + ".")
        if b.active or self.working() or self.dictation is not None and self.dictation.active:
            return tell("OpenDive is busy. Try again when it is done.")
        if self.over_limit():
            return tell("Today's limit is reached.")

        def state(s: str) -> None:
            tell({"listening": "Listening… say one sentence.", "sending": "One moment…",
                  "no_mic": "No microphone. Choose one above, or allow it in the Windows settings."}.get(s, "I didn't hear anything."))

        def wav(data: bytes, seconds: float, loud: float) -> None:
            def done(f):
                try:
                    text = f.result()
                except Exception as e:
                    return tell(self.why(e))
                tell((f"I heard: “{text}”" if text else "I didn't hear any words.") + (f" {QUIET}." if loud < speech.QUIET_MIC else ""))
            self.transcribe(data, seconds).add_done_callback(done)
        from . import speech

        self._test = self.recorder(state, wav)
        self._test.toggle()

    def on_dictation(self, state: str) -> None:
        if state == "listening":
            return self.ui.set_status(bus.LISTENING)
        if state == "sending":
            return self.ui.set_status(bus.THINKING)
        b = self.backend
        self.ui.set_status(bus.CONFIRM if b.gate.waiting else bus.WORKING if self.working() else bus.PAUSED)
        if state == "nothing":
            self.ui.toast("I didn't hear anything")
        elif state == "no_mic":
            self.ui.toast("No microphone. Check it under Voice in the OpenDive window")

    def on_speech(self, wav: bytes, seconds: float, loud: float = 1.0) -> None:
        from .speech import QUIET_MIC

        if loud < QUIET_MIC:
            self.ui.toast(QUIET)

        def done(f):
            try:
                text = f.result()
            except Exception as e:
                log.warning("transcription failed: %s", e)
                self.on_dictation("failed")
                return self.ui.toast(self.why(e))
            self.submit(text) if text else self.on_dictation("nothing")
        self.transcribe(wav, seconds).add_done_callback(done)

    def speak(self, text: str) -> None:
        from concurrent.futures import ThreadPoolExecutor

        from . import speech, voices

        b = self.backend
        lang = speech.guess(text, [x for x in (b.cfg.reply_language, *speech.languages(b.cfg)) if x])

        def say():
            try:
                if self._voice is None:
                    self._voice = voices.WindowsVoice()
                if self._voice.say(text, lang):
                    return
            except Exception as e:
                log.warning("the voice of Windows: %s", e)
            if b.cfg.api_key and b.client is not None and b.voice_provider != "gemini" and b.provider != "gemini":
                try:
                    return b.call(voices.openai_says(b.client, text, b.cfg.voice, b.costs)).result(60)
                except Exception as e:
                    log.warning("the voice of OpenAI: %s", e)
            if lang and lang not in self._no_voice:
                self._no_voice.add(lang)
                self.ui.toast(f"Windows has no voice for {speech.LANGUAGES.get(lang, 'this language')} yet. Add one in the Windows "
                              "settings: Time & language, Speech, Add voices")
        if self._speaker is None:
            self._speaker = ThreadPoolExecutor(1, "speech")
        self._speaker.submit(say)

    # -- cost
    def over_limit(self) -> bool:
        b = self.backend
        if not b.spend.blocked():
            return False
        self.ui.toast(b.spend.refusal())
        return True

    def spend_state(self, st) -> None:
        """80% of the daily limit is used, or all of it (opendive/spend.py keeps count)."""
        self.backend._on_spend_state(st)
        if st.state == "over":
            self._waiting.clear()
            if self.working() or self.backend.gate.waiting:
                self.backend.stop_or_end()

    def check_cost(self) -> None:
        b = self.backend
        self.spend.meter(b.costs.usd)
        self._cost_ticks += 1
        if self._cost_ticks % 15 == 0:
            self.spend.save()
        self.link.update(spent=[round(self.spend.today(), 2), round(self.spend.month(), 2)])

    def search(self):
        """Claude and OpenAI can look things up on the web; the others get along with the browser."""
        b = self.backend
        if b.provider == "anthropic":
            return self.claude_search
        return self.web_search if b.provider == "openai" or b.other and b.cfg.api_key and b.voice_provider != "gemini" else None

    async def claude_search(self, question: str) -> str:
        from . import providers

        b = self.backend
        try:
            await b.engine.client.ready()
            r = await b.engine.client.client.messages.create(
                model=b.active_model(), max_tokens=4000, messages=[{"role": "user", "content": question}],
                tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": 3}],
                system="Look this up. Answer in at most 150 words, with dates where they matter, and the source links.")
        except Exception as e:
            log.warning("web search failed: %s", e)
            return "error: web search is not available; use the browser"
        u, p = r.usage, providers.prices(b.cfg) or (0.0, 0.0, 0.0)
        calls = getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0
        b.costs.add_extra(calls * SEARCH_USD + (u.input_tokens * p[0] + u.output_tokens * p[2]) / 1e6)
        return "".join(x.text for x in r.content if x.type == "text").strip() or "nothing found"

    async def web_search(self, question: str) -> str:
        """Its own small request, so a key without this tool only loses the search."""
        from ...config import action_prices
        from ...tiers import LIGHT_MODEL

        b, last = self.backend, None
        for model in dict.fromkeys((LIGHT_MODEL, b.cfg.action_model)):
            try:
                r = await b.client.responses.create(
                    model=model, tools=[{"type": "web_search"}], input=question, store=False,
                    instructions="Look this up. Answer in at most 150 words, with dates where they matter, and the source links.")
            except Exception as e:
                last = e
                continue
            u, (pin, pcached, pout) = r.usage, action_prices(b.cfg, model)
            cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
            calls = sum(1 for x in r.output if getattr(x, "type", "") == "web_search_call")
            tokens = ((u.input_tokens - cached) * pin + cached * pcached + u.output_tokens * pout) / 1e6 if u else 0.0
            b.costs.add_extra(calls * SEARCH_USD + tokens)
            return r.output_text or "nothing found"
        log.warning("web search failed: %s", last)
        return "error: web search is not available; use the browser"

    def confirm_command(self, command: str, purpose: str) -> bool:
        from . import desktop

        self.ui.set_status(bus.CONFIRM)
        self.ui.toast("Please answer the question on your screen")
        try:
            return desktop.ask_command(command, purpose)
        finally:
            self.ui.set_status(bus.WORKING)

    def costs_nothing(self, text: str) -> bool:
        """Only instant commands: they still work when the daily limit is used up."""
        from ...intents import split_clauses

        fast = self.backend.runner.fast if self.backend.runner is not None else None
        found = [fast.parse(c.text) if c.text else None for c in split_clauses(text, final=True)] if fast is not None else []
        return bool(found) and all(fa is not None and not fa.follow_up and fa.steps[0][0] != "type" for fa in found)

    def quick(self, text: str) -> str | None:
        fast = self.backend.runner.fast if self.backend.runner is not None else None
        fa = fast.parse(text) if fast is not None else None
        if fa is None or fa.steps[0][0] == "type":       # the model has to look where it types
            return None
        return fast.execute(fa)

    # -- routines, reminders, connected apps
    def make_tools(self) -> None:
        from .connections import Connections
        from .launcher import _start, open_target
        from .planner import Planner
        from .spend import Spend
        from . import speech
        from .toolbox import Toolbox

        async def open_url(url: str) -> None:
            open_target(url)
        folder = config_path().parent
        self._started: dict[str, float] = {}
        self.planner = Planner(folder / "planner.json", on_change=self.publish_plans)
        self.connections = Connections(folder, on_change=lambda: self.link.update(apps=self.connections.public()), open_url=open_url)
        b = self.backend
        b.engine.toolbox = Toolbox(self.planner, self.connections, _start,                 # files.check_open comes first
                                   quick=self.quick, search=self.search(),
                                   commands=lambda: b.cfg.allow_commands, confirm=self.confirm_command, words=self.names,
                                   speech_hint=lambda: speech.hint(b.cfg, self.names()), reply_rule=lambda: speech.reply_rule(b.cfg))
        if b.runner is not None and b.runner.fast is not None:
            b.runner.fast.planner = self.planner
        self.spend = Spend(folder / "spending.json")
        b.spend.on_state = self.spend_state
        self._cost_ticks, self._speaker = 0, None
        self.dictation = self.make_dictation()
        from .providers import LABELS
        from .voices import ears

        self.link.update(voice="press" if self.dictation is not None else "live" if b.voice_provider else "none",
                         listens=LABELS.get(ears(b.cfg), ""), does=LABELS.get(b.provider, ""))
        self.backend.quiet_typing = True
        self.backend.extra_command = self.said
        self.publish_plans()
        self.link.update(apps=self.connections.public())

    def publish_plans(self) -> None:
        self.link.update(routines=[dict(r) for r in self.planner.routines], reminders=[dict(r) for r in self.planner.reminders],
                         notes=[dict(n) for n in self.planner.notes])

    def said(self, text: str) -> str | None:
        """Every request passes here first: is it the name of a routine? (backend thread)"""
        r = self.planner.find(text) if len(text) < 120 else None
        if r is None or time.monotonic() - self._started.get(r["id"], -99) < 10:      # or a routine could call itself
            return None
        self._started[r["id"]] = time.monotonic()
        self.backend.loop.call_later(0.2, self.backend.submit_text, r["steps"])
        return f"Starting “{r['name']}”"

    def run_routine(self, r: dict) -> None:
        if self.over_limit():
            return
        self._started[r["id"]] = time.monotonic()
        self.ui.toast(f"Starting “{r['name']}”")
        self.backend.submit_text(r["steps"])

    def check_plans(self) -> None:
        for kind, it in self.planner.due():
            name = it.get("name") or it["text"]
            if kind == "late":
                self.tell("Missed", f"{name} (OpenDive was not running)")
            elif kind == "reminder" and not it.get("run"):
                self.tell("Timer" if it.get("timer") else "Reminder", name)
                if it.get("timer"):
                    quick.ring()
            else:
                task = it if kind == "routine" else {"id": it["id"], "name": name, "steps": name}
                self._waiting[task["id"]] = (time.monotonic() + 10, task)
                self.tell("OpenDive starts in 10 seconds", f"{name}. Press Esc twice to skip it.")
        for key, (at, task) in list(self._waiting.items()):
            now = time.monotonic()
            if now < at or self.busy() and now < at + 600:
                continue
            self._waiting.pop(key, None)
            if w.locked():
                self.tell("Skipped", f"{task['name']} (your PC was locked)")
            elif not self.busy():
                self.run_routine(task)
            else:
                self.tell("Skipped", f"{task['name']} (OpenDive was busy)")
            break                                  # one at a time

    def tell(self, title: str, text: str) -> None:
        self.tray.notify(title, text)
        self.ui.toast(f"{title}: {text}"[:160])

    def on_tools(self, do: str, value) -> None:
        """Buttons on the Apps and Routines pages (link thread)."""
        v = value if isinstance(value, dict) else {}
        c = self.connections
        if do == "app_connect":
            async def connect():
                if not await c.connect(*(str(v.get(k) or "") for k in ("service", "name", "url", "key"))):
                    self.link.send({"show": "apps"})             # back from the browser
            self.backend.call(connect())
        elif do == "app_remove":
            self.backend.call(c.remove(str(value)))
        elif do == "app_ask":
            c.set_ask(str(v.get("id")), bool(v.get("ask")))
        elif do == "routine_save":
            try:
                self.planner.save_routine(*(str(v.get(k) or "") for k in ("name", "steps", "at", "days", "id")))
            except ValueError as e:
                self.ui.toast(str(e).capitalize())
        elif do == "routine_run":
            r = self.planner.find(str(value))
            if r is not None:
                time.sleep(0.25)
                self.run_routine(r)
        elif do == "plan_delete":
            self.planner.delete(str(value))

    def on_skill(self, do: str, name: str) -> None:
        b = self.backend
        if do == "skill_delete":
            b.skills.delete(name)
        elif do == "skill_done":
            if b.recorder.active:
                self.finish_teaching()
        elif self.busy() or b.recorder.active:
            self.ui.toast("One moment, OpenDive is still busy")
        elif do == "skill_teach":
            time.sleep(0.4)                          # the window is getting out of the way
            self.ui.reply(b.start_teaching(" ".join(name.split())[:60]), True)
        elif do == "skill_run":
            time.sleep(0.25)
            b._replay_task = b.call(b._replay(name))

    def show(self) -> None:
        """OpenDive was launched again while it runs."""
        self.open_window()

    def submit(self, text: str) -> None:
        from ...palette import add_history

        self.link.say("you", text)
        b = self.backend
        if b.recorder.active or b._pending_skill is not None:        # "done", "call it ...": free, and nothing to repeat later
            return b.submit_text(text)
        from ...safety import is_stop_command

        if is_stop_command(text) and self.working() and not b.gate.waiting:      # "stop", "stopp", "para", ...
            return b.stop_or_end()
        self._history = add_history(text)
        if self.costs_nothing(text) or not self.over_limit():
            self.backend.submit_text(text)
        elif self.dictation is not None:
            self.on_dictation("cancel")

    def on_window(self, do: str, value) -> None:
        """A button in the window (link thread)."""
        b = self.backend
        if do == "quit":
            self.loop.quit() if hasattr(self, "loop") else process.exit_now()
        elif b is None:
            return
        elif do == "hear_test":
            if b.quiet_typing:
                self.hear_test()
        elif do == "toggle":
            if b.quiet_typing:                         # make_tools has run
                self.toggle()
        elif do == "stop":
            self.stop()
        elif do.startswith("skill_"):
            if b.quiet_typing and isinstance(value, str):
                self.on_skill(do, value)
        elif do == "history_clear":
            from ...palette import history_path

            history_path().unlink(missing_ok=True)
            self._history = []
            self.ui.toast("Recent requests cleared")
        elif do.startswith(("app_", "routine_", "plan_")):
            if self.backend.quiet_typing:              # make_tools has run
                self.on_tools(do, value)
        elif do == "text" and isinstance(value, str) and value.strip():
            time.sleep(0.25)                 # the window is minimizing: let the one behind it become active
            self.submit(value.strip()[:4000])

    def publish(self) -> None:
        b = self.backend
        self.link.update(active=b.active or self.dictation is not None and self.dictation.active, busy=self.working(),
                         listen_key=self.keys["listen"], text_key=self.keys["text"])

    def menu(self) -> None:
        from .tray import menu_items, popup

        self.overlay.menu_open = True
        try:
            popup(self.loop, menu_items(self.backend, self.ui.open_text_input, self.calibrate, self.open_settings,
                                        self.loop.quit, self.keys, self.open_window))
        finally:
            self.overlay.menu_open = False

    def open_settings(self) -> None:
        self.open_window("general")

    def open_window(self, page: str = "home") -> None:
        if self.link.connected:
            w.user32.AllowSetForegroundWindow(0xFFFFFFFF)
            self.link.send({"show": page})
        elif self._settings is None or self._settings.poll() is not None:
            w.user32.AllowSetForegroundWindow(0xFFFFFFFF)
            self._settings = process.spawn("settings", env={**self.link.env, "OPENDIVE_PAGE": page, **self._window_env})

    def check_window(self) -> None:
        """The window is what people look for when they open OpenDive: if it could not start, try once more, then say so."""
        p = self._settings
        if p is None or self.link.connected or p.poll() in (None, 0):
            return
        self._settings = None
        log.warning("the window ended with code %s", p.returncode)
        if not self._window_env:
            self._window_env = {"QT_OPENGL": "software", "QT_QUICK_BACKEND": "software"}
            return self.open_window()
        self._window_env = {}
        threading.Thread(target=process.error_box, daemon=True, args=(
            "OpenDive is running (see the orb at the top of your screen), but its window could not be opened.\n\n"
            "Please run \"Install OpenDive.cmd\" again. If that does not help, send this file along:\n"
            f"{process.log_path().with_name('window.log')}",)).start()

    def calibrate(self, then=None) -> None:
        r = self.backend.capture.region

        def on_main(fn, *a):
            done = threading.Event()
            self.loop.post(lambda: (fn(*a), done.set()))
            done.wait(5)
        fut = self.backend.call(self.backend.calibrate(show=lambda b: on_main(self.board.show, b, (r.x, r.y)),
                                                       hide=lambda: on_main(self.board.hide)))

        def finished(f):
            try:
                f.result()
            except Exception as e:
                self.ui.toast(f"Calibration failed: {str(e)[:100]}")
            if then is not None:
                self.loop.post(then)
        fut.add_done_callback(finished)

    # -- housekeeping
    @staticmethod
    def _config_mtime() -> float:
        try:
            return config_path().stat().st_mtime
        except OSError:
            return 0.0

    def check_config(self) -> None:
        """Settings are saved by the settings window (another process): pick them up without asking the user to restart."""
        m = self._config_mtime()
        if m != self._mtime:
            self._mtime = m
            new = load_config()
            diff = changed_keys(self._disk, new)
            self._disk = new
            b = self.backend
            if "speed" in diff and new.speed != b.cfg.speed:
                b.set_speed(new.speed, persist=False)
            if "providers" in diff:
                rest = lambda c: {n: {k: v for k, v in t.items() if k not in ("model", "models")} for n, t in c.items()}      # noqa: E731
                if rest(b.cfg.providers) == rest(new.providers):
                    diff.discard("providers")                      # only another model: no need to start again
                if b.other and b.provider == new.provider:
                    from .providers import model as chosen

                    wanted = chosen(new)
                    if "providers" not in diff and wanted != b.active_model():
                        b.set_model(wanted, persist=False)
                    if "providers" not in diff:
                        b.cfg.providers = new.providers
            model = new.gemini_action_model if b.provider == "gemini" else new.action_model
            if not b.other and model != b.active_model() and diff & {"action_model", "gemini_action_model"}:
                b.set_model(model, persist=False)
            privacy.names = list(new.private_apps)
            for k in ("allow_commands", "live_plan", "speech_pause", "speech_language", "reply_language", "speech_words", "mic_cleanup", "input_device"):
                setattr(b.cfg, k, getattr(new, k))                 # used from the next time it listens
            b.cfg.models, b.cfg.gemini_models = new.models, new.gemini_models
            if diff - LIVE_KEYS:
                log.info("settings changed (%s): restarting when idle", ", ".join(sorted(diff - LIVE_KEYS)))
                self._restart, self._changed_at = True, time.monotonic()
        if self._restart and time.monotonic() - self._changed_at > 2.5 and not self.busy():
            self.loop.quit()

    def working(self) -> bool:
        b = self.backend
        return bool(b.engine.busy or b.runner is not None and b.runner.busy
                    or b._replay_task is not None and not b._replay_task.done())

    def busy(self) -> bool:
        return (self.working() or self.backend.gate.waiting or self.backend.recorder.active or self.overlay._text_win is not None
                or self.dictation is not None and self.dictation.active)

    def check_monitors(self) -> None:
        now = w.monitors()
        if now == self._monitors or not now:
            return
        log.info("monitor layout changed: %s", now)
        self._monitors = now
        self.overlay.refresh_monitor()
        refresh = getattr(self.backend.capture.backend, "refresh", None)
        if refresh is not None:
            self.backend.capture.region = refresh()

    def log_state(self) -> None:
        hidden = [x.excluded for x in self.overlay._windows.values()]
        log.info("shortcuts %s; overlay hidden from screenshots: %s", self.hotkeys.active, bool(hidden) and all(hidden))

    def run(self) -> bool:
        """Blocks until quit. True = start again with the new settings."""
        try:
            self.loop.run()
        finally:
            self.hotkeys.stop()
            self.tray.remove()
            self.resume = self.backend.active
            self.link.close(restarting=self._restart)
            self.spend.meter(self.backend.costs.usd)
            self.spend.save()
            self.backend.shutdown()
            self.overlay.close()
        return self._restart


def doctor_provider(cfg: Config, check, info) -> None:
    """`opendive doctor` for the providers besides OpenAI and Gemini."""
    import asyncio

    from . import providers, voices

    name = cfg.provider
    who, s = providers.LABELS[name], providers.settings(cfg)
    check(f"{who} is set up", providers.ready(cfg), "open the OpenDive window, page AI")
    if name == "anthropic":
        try:
            import anthropic  # noqa: F401

            check("python module anthropic", True)
        except ImportError:
            return check("python module anthropic", False, "run Install OpenDive.cmd again")
    if providers.ready(cfg):
        ok, text, _found, _m = asyncio.run(providers.check(name, str(s.get("api_key") or ""), str(s.get("base_url") or ""), providers.model(cfg)))
        check(f"{who}: {providers.model(cfg)}", ok, text)
    info("your voice is understood by", providers.LABELS.get(voices.ears(cfg), "nobody (no key for it), type your requests"))


def run_gui(cfg: Config, text_only: bool, dry_run: bool, calibrate_only: bool = False, background: bool = False) -> int:
    from .link import ENV

    log.info("OpenDive for Windows, version %s", process.VERSION)
    process.adopt_autostart()
    threading.Thread(target=_shortcuts, daemon=True, name="shortcuts").start()
    cfg = apply_cost_mode(cfg)
    restarted = ENV in os.environ                 # the window is still open and waits for us
    resume = os.environ.pop("OPENDIVE_RESUME", "") == "1"
    try:
        app = App(cfg, text_only, dry_run, window=not (background or restarted or calibrate_only))
    except Exception as e:
        log.exception("start-up failed")
        process.error_box(f"OpenDive could not start:\n{str(e)[:300]}\n\nDetails: {process.log_path()}")
        return 1
    signal.signal(signal.SIGINT, lambda *_: app.loop.quit())
    if calibrate_only:
        app.calibrate(then=app.loop.quit)
    elif resume:
        app.backend.start_session()
    else:                                         # never listens before the user asks for it
        app.ui.set_status(bus.PAUSED)
        if app.keys["listen"] and not restarted:
            app.ui.toast(f"OpenDive is ready. Press {app.keys['listen']} to talk")
    if app.run():
        process.restart({**app.link.env, "OPENDIVE_RESUME": "1" if app.resume else "0"})
    return 0


# --------------------------------------------------------------------------- doctor

def run_doctor(cfg: Config, check, info) -> None:
    """The Windows part of `opendive doctor`."""
    import platform

    from .capture import make_capture_backend
    from .hotkeys import HotkeyManager, pretty_accel
    from .inputs import SendInputBackend

    build = int((platform.version().split(".") + ["0"] * 3)[2] or 0)
    check(f"Windows 10 (2004) or later, build {build}", build >= 19041, "update Windows: older versions show the overlay to the model")
    for i, m in enumerate(w.monitors(), 1):
        info(f"monitor {i}", f"{m.w}x{m.h} at {m.x},{m.y}, scale {m.scale:.0%}" + (" (primary)" if m.primary else ""))
    try:
        t0 = time.perf_counter()
        b = make_capture_backend(cfg.capture_backend, cfg.monitor)
        b.grab()
        t1 = time.perf_counter()
        img = b.grab()
        check(f"screen capture ({b.name}, {(time.perf_counter() - t1) * 1000:.0f} ms per frame)", True)
        info("captured area", f"{img.shape[1]}x{img.shape[0]} (ready in {(t1 - t0) * 1000:.0f} ms)")
        b.close()
    except Exception as e:
        check("screen capture", False, str(e)[:120])
    try:
        inp = SendInputBackend()
        inp.move(*inp.pointer())
        check("mouse and keyboard control", True)
    except Exception as e:
        check("mouse and keyboard control", False, str(e)[:120])
    info("running as administrator", "yes" if w.integrity_level() >= w.SECURITY_MANDATORY_HIGH_RID else
         "no (OpenDive cannot click in programs that run as administrator)")
    problems: list[str] = []
    hk = HotkeyManager({cfg.hotkey: lambda: None, cfg.text_hotkey: lambda: None}, on_problem=problems.append)
    hk.start()
    hk.ready.wait(3)
    hk.stop()
    for a, name in ((cfg.hotkey, "talk"), (cfg.text_hotkey, "type")):
        used = hk.active.get(a)
        check(f"shortcut to {name}: {pretty_accel(used or a)}", used is not None, "used by another app (or OpenDive is running)")
    try:
        from .accessibility import AccessibilitySnapper

        s = AccessibilitySnapper()
        check("UI Automation (exact button positions)", s.available, s._worker.error or "pip install comtypes")
    except Exception as e:
        check("UI Automation (exact button positions)", False, str(e)[:120])
    try:
        import sounddevice as sd

        check(f"microphone: {sd.query_devices(kind='input')['name']}", True)
    except Exception:
        check("microphone", False, "plug one in and allow it under Settings > Privacy > Microphone (or use --text)")
    info("log file", str(process.log_path()))
