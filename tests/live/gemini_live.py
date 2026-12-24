"""Live check: talk to Gemini for real and watch it act, without touching your mouse, screen or microphone.

    python -m tests.live.gemini_live                 # prints a timeline, exits 1 if anything failed
    python -m tests.live.gemini_live --gif demo.gif  # also records what the overlay showed

It speaks three sentences with the Mac's own voice and streams them, at normal speed, through the same live session,
intent queue, element engine and overlay the app uses. Only the ends are swapped: the "screen" is a generated test page
that reacts to clicks, the "mouse" just records events, and nothing is opened. Needs a Mac and a Gemini key
(GEMINI_API_KEY or ~/.config/opendive/config.toml); it uses about ten requests.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import subprocess
import sys
import tempfile
import threading
import time
import types
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from opendive import bus
from opendive.capture import ScreenCapture, StaticBackend
from opendive.config import load_config
from opendive.costs import CostMeter
from tests.bench.synthui import _font, make_ui

RATE = 16000
NUMBER = "4817"
NUMBER_WORDS = ("4817", "fourthousandeighthundredseventeen", "fortyeightseventeen", "foureightoneseven")


def speak(text: str) -> np.ndarray:
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["say", "-o", f"{d}/a.wav", f"--data-format=LEI16@{RATE}", text], check=True)
        with wave.open(f"{d}/a.wav") as w:
            return np.frombuffer(w.readframes(w.getnframes()), np.int16)


class SpokenMic:
    """Stands in for sounddevice.InputStream: silence, or the queued sentence, in real time."""

    queue: list[np.ndarray] = []

    def __init__(self, callback=None, blocksize=1600, **_):
        self.cb, self.n, self.on = callback, blocksize, False

    def start(self):
        self.on = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        t = time.monotonic()
        while self.on:
            block = np.zeros(self.n, np.int16)
            if self.queue:
                part = self.queue[0][:self.n]
                block[:len(part)] = part
                self.queue[0] = self.queue[0][self.n:]
                if not len(self.queue[0]):
                    self.queue.pop(0)
            self.cb(block.reshape(-1, 1), self.n, None, None)
            t += self.n / RATE
            time.sleep(max(0.0, t - time.monotonic()))

    def stop(self):
        self.on = False

    close = stop


class TestScreen:
    """A generated page. Clicking its "Learn more" link opens a panel with a number nobody has seen before."""

    def __init__(self, backend):
        img, targets = make_ui(7, "dark")[:2]
        self.base = np.asarray(img)
        self.target = next(t for t in targets if t.label == "Learn more")
        self.backend, self.clicked_at = backend, None

    def click_hit(self) -> bool:
        ev = self.backend.events
        if ("button", 1, True) not in ev:
            return False
        i = ev.index(("button", 1, True))
        self.clicked_at = [e for e in ev[:i] if e[0] == "move"][-1][1:]
        return self.target.contains(*self.clicked_at)

    def __call__(self) -> np.ndarray:
        if not self.click_hit():
            return self.base
        im = Image.fromarray(self.base).copy()
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((330, 400, 950, 620), 18, fill=(24, 110, 70))
        d.text((370, 425), "Learn more", fill=(210, 240, 222), font=_font(24, "Medium"))
        d.text((370, 480), NUMBER, fill="white", font=_font(96, "Bold"))
        return np.asarray(im)


class Recorder:
    """Paints the real overlay scene over the test screen, a few times a second."""

    FPS, WIDTH = 10, 900

    def __init__(self, screen):
        from opendive.scene import OverlayScene

        self.screen, self.scene = screen, OverlayScene(show_cost=False)
        self.scene.mon = (0, 0, screen.base.shape[1])
        self.scene.cursor_task = False
        self.lock, self.frames, self.caption, self.on = threading.Lock(), [], "", False

    def start(self):
        self.on = True
        self.scene.appear(time.monotonic())
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        from opendive import skin

        while self.on:
            t = time.monotonic()
            img = np.array(self.screen())
            with self.lock:
                for item in self.scene.frame(t):
                    skin.composite(img, item.sprite)
                caption = self.caption
            im = Image.fromarray(img)
            if caption:
                d, f = ImageDraw.Draw(im), _font(26, "SemiBold")
                w, y = d.textlength(caption, font=f), im.height - 78
                d.rounded_rectangle(((im.width - w) / 2 - 24, y, (im.width + w) / 2 + 24, y + 54), 27, fill=(250, 250, 250))
                d.text(((im.width - w) / 2, y + 11), caption, fill=(30, 30, 34), font=f)
            self.frames.append(im.resize((self.WIDTH, round(im.height * self.WIDTH / im.width)), Image.LANCZOS))
            time.sleep(max(0.0, 1 / self.FPS - (time.monotonic() - t)))

    def save(self, path: Path):
        self.on = False
        sample = Image.new("RGB", (self.WIDTH, 260 * 3))              # colours from the overlay area of three moments
        for i in range(3):
            f = self.frames[i * (len(self.frames) - 1) // 2]
            sample.paste(f.crop((self.WIDTH // 2 - 60, 0, self.WIDTH // 2 + 60, 60)).resize((self.WIDTH, 90)), (0, i * 260))
            sample.paste(f.resize((self.WIDTH, 170)), (0, i * 260 + 90))
        pal = sample.quantize(200, method=Image.Quantize.MEDIANCUT)
        fs = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in self.frames]
        fs[0].save(path, save_all=True, append_images=fs[1:], duration=int(1000 / self.FPS), loop=0, optimize=True)


class Ui(bus.NullUi):
    def __init__(self, log, rec: Recorder):
        self.log, self.rec, self.replies = log, rec, []

    def _scene(self, fn):
        with self.rec.lock:
            fn(self.rec.scene, time.monotonic())

    def set_status(self, status):
        self._scene(lambda s, t: s.set_status(status, t))

    def set_level(self, level):
        self._scene(lambda s, t: s.set_level(level))

    def reply(self, text, final=True):
        self._scene(lambda s, t: s.add_bubble(text, t, "reply", final=final))
        if final:
            self.replies.append(text)
            self.log("reply", text)

    def toast(self, text):
        self._scene(lambda s, t: s.add_bubble(text, t, "toast"))
        self.log("toast", text)

    def task_cursor(self, on):
        self._scene(lambda s, t: s.set_task_cursor(on, t))

    def agent_cursor(self, x, y):
        def f(s, t):
            s.cursor, s.cursor_seen = (x, y), t
        self._scene(f)

    def action_pulse(self, kind, x, y):
        if "click" in kind:
            self._scene(lambda s, t: s.ripples.append((t, x, y)))
            self.log("click", f"({x}, {y})")


async def run(gif: Path | None) -> bool:
    sys.modules["sounddevice"] = types.SimpleNamespace(InputStream=SpokenMic)    # before the session asks for it
    from openai import AsyncOpenAI

    from opendive.elements import BASE_URL, ElementEngine
    from opendive.gemini import GeminiLiveSession, make_client
    from opendive.grounding import Grounder
    from opendive.input import DryRunBackend, InputController
    from opendive.intents import IntentRunner
    from opendive.platforms.macos.apps import MacFastExecutor

    t0 = time.monotonic()
    log = lambda kind, text="": print(f"{time.monotonic() - t0:6.1f}s  {kind:7} {text}", flush=True)  # noqa: E731
    cfg = load_config()
    if not cfg.gemini_api_key:
        sys.exit("no Gemini key: export GEMINI_API_KEY=...")
    cfg.provider, cfg.reply_mode, cfg.live_auto_off_s = "gemini", "bubbles", 0
    lines = {t: speak(t) for t in ("Open the calculator.", "Click the learn more link.",
                                   "What is the big number on my screen right now?")}
    mouse = DryRunBackend((900, 600))
    screen = TestScreen(mouse)
    rec = Recorder(screen)
    ui = Ui(log, rec)
    cap = ScreenCapture(backend=StaticBackend(screen), fps=8).start()
    inp = InputController(mouse, 350, 0, on_cursor=ui.agent_cursor, on_action=ui.action_pulse)
    engine = ElementEngine(cfg, AsyncOpenAI(api_key=cfg.gemini_api_key, base_url=BASE_URL, max_retries=0), cap, inp, ui=ui,
                           grounder=Grounder(True, True), costs=CostMeter.from_config(cfg, "gemini"))
    opened: list[str] = []
    runner = IntentRunner(engine, MacFastExecutor(inp, popen=lambda cmd: opened.append(cmd[-1])), cap, ui)
    session = GeminiLiveSession(cfg, engine, cap, ui, client=make_client(cfg.gemini_api_key), runner=runner)
    handle = session.handle_event

    def heard(ev):
        if ev["type"] == "session.input_transcript.delta":
            log("heard", ev["delta"].strip())
        return handle(ev)
    session.handle_event = heard
    await session.connect()
    log("live", "connected, microphone and screen are streaming")
    await asyncio.sleep(1)

    async def say(text, done, limit=25.0) -> bool:
        log("say", f'"{text}"')
        rec.caption = f"you: {text.lower()}"
        SpokenMic.queue.append(lines[text])
        end = time.monotonic() + limit
        while not done() and time.monotonic() < end:
            await asyncio.sleep(0.05)
        return done()

    results = {}
    try:
        results["opened the app while the session was live"] = await say("Open the calculator.", lambda: bool(opened))
        await asyncio.sleep(3)
        if gif:
            rec.start()
            await asyncio.sleep(1.2)
        results["clicked the link it was told to"] = await say(
            "Click the learn more link.", lambda: screen.click_hit() and not runner.busy)
        await asyncio.sleep(2.5)
        n = len(ui.replies)
        results["read a number that had just appeared"] = await say(
            "What is the big number on my screen right now?", lambda: any(
                w in "".join(c for c in " ".join(ui.replies[n:]).lower() if c.isalnum()) for w in NUMBER_WORDS))
        results["clicked exactly once"] = mouse.events.count(("button", 1, True)) == 1
        results["stayed connected the whole time"] = session.reconnects == 0
        await asyncio.sleep(3 if gif else 0.5)
    finally:
        await session.close()
        cap.stop()
    if gif:
        rec.save(gif)
        log("gif", f"{gif} ({gif.stat().st_size / 1e6:.1f} MB)")
    print()
    for what, ok in results.items():
        print(f"  [{'ok' if ok else '!!'}] {what}")
    print(f"  {engine.costs.label().lower()}")
    return all(results.values())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gif", type=Path)
    a = ap.parse_args()
    if sys.platform != "darwin":
        sys.exit("this check needs a Mac (it uses the system voice and text recognition)")
    logging.basicConfig(level=logging.ERROR)
    return 0 if asyncio.run(asyncio.wait_for(run(a.gif), 100)) else 1


if __name__ == "__main__":
    sys.exit(main())
