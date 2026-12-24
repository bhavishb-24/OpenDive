"""Teach mode (v0.4): "watch me" -> demonstrate -> "done, call it <name>" -> later "do <name>".

Recording keeps, per step, WHAT was targeted (AT-SPI name/role, OCR text near the click, a small image crop of the
target, the window it was in) and only keeps coordinates as a tie-breaker. Replay re-grounds every click on the
current screen:

    1. AT-SPI element with the same name (+ role) in the active window
    2. OCR / set-of-marks text match
    3. image match of the recorded crop (OpenCV, normalised correlation >= 0.85)
    4. the action model with the recorded description ("click the Save button in Text Editor")

It never clicks the recorded coordinates blind. Keys and typed text are replayed as they were recorded.
Skills live in ~/.config/opendive/skills/<name>.json.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import host

log = logging.getLogger("opendive.teach")

SCHEMA = 1
CROP_W, CROP_H = 120, 56
MATCH_MIN = 0.85
DOUBLE_S = 0.40
MODIFIERS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Super_L", "Super_R", "Meta_L",
             "Meta_R", "ISO_Level3_Shift", "Caps_Lock", "Num_Lock", "Hyper_L", "Hyper_R"}


def skills_dir() -> Path:
    from .config import config_dir

    return config_dir() / "skills"


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s[:60] or "skill"


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


# --------------------------------------------------------------------------- data

@dataclass
class Target:
    name: str = ""            # AT-SPI accessible name
    role: str = ""            # AT-SPI role ("push button", "link", ...)
    text: str = ""            # OCR text under / next to the click
    window: str = ""          # active window title / app
    crop: str = ""            # base64 PNG of the target area (CROP_W x CROP_H around the click)
    cx: int = CROP_W // 2     # click position inside the crop (differs from the centre near screen edges)
    cy: int = CROP_H // 2


@dataclass
class Step:
    kind: str                 # click | key | type | scroll
    label: str = ""           # short checklist label (<= 6 words)
    desc: str = ""            # full description for the action-model fallback
    button: str = "left"
    count: int = 1            # 2 = double click
    keys: list = field(default_factory=list)     # key: ["ctrl", "l"]
    text: str = ""            # type
    dy: int = 0               # scroll clicks (+down)
    x: int = 0                # recorded position: tie-breaker only, never clicked directly
    y: int = 0
    screen: tuple = (0, 0)
    t: float = 0.0            # seconds since recording start
    target: Target = field(default_factory=Target)


@dataclass
class Skill:
    name: str
    steps: list = field(default_factory=list)
    created: float = 0.0
    screenshots: list = field(default_factory=list)   # periodic low-res JPEG thumbnails (base64), for review
    schema: int = SCHEMA

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Skill":
        steps = []
        for s in d.get("steps", []):
            s = dict(s)
            tgt = Target(**{k: v for k, v in (s.pop("target", None) or {}).items() if k in Target.__dataclass_fields__})
            s["screen"] = tuple(s.get("screen") or (0, 0))
            steps.append(Step(target=tgt, **{k: v for k, v in s.items() if k in Step.__dataclass_fields__}))
        return cls(d.get("name", "skill"), steps, float(d.get("created", 0.0)), list(d.get("screenshots", [])),
                   int(d.get("schema", SCHEMA)))


class SkillStore:
    def __init__(self, root: Path | None = None):
        self.root = root or skills_dir()

    def path(self, name: str) -> Path:
        return self.root / f"{slug(name)}.json"

    def save(self, skill: Skill) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        p = self.path(skill.name)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(skill.to_json()))
        tmp.replace(p)
        return p

    def load(self, name: str) -> Skill | None:
        p = self.path(name)
        try:
            return Skill.from_json(json.loads(p.read_text()))
        except (OSError, ValueError, TypeError):
            return None

    def names(self) -> list[str]:
        out = []
        for p in sorted(self.root.glob("*.json")) if self.root.exists() else []:
            try:
                out.append(json.loads(p.read_text()).get("name") or p.stem)
            except (OSError, ValueError):
                continue
        return out

    def list(self) -> list[dict]:
        out = []
        for n in self.names():
            sk = self.load(n)
            if sk is not None:
                out.append({"name": sk.name, "steps": len(sk.steps), "created": sk.created})
        return out

    def find(self, spoken: str) -> str | None:
        """Saved skill matching a spoken name ("my morning routine" ~ "morning routine")."""
        want = norm(spoken)
        if not want:
            return None
        names = self.names()
        for n in names:
            if norm(n) == want or slug(n) == slug(spoken):
                return n
        for n in names:
            nn = norm(n)
            if nn and (want.endswith(nn) or nn in want.replace("my ", "").replace("the ", "")):
                return n
        return None

    def delete(self, name: str) -> bool:
        p = self.path(name)
        if p.exists():
            p.unlink()
            return True
        return False


# --------------------------------------------------------------------------- commands

@dataclass
class TeachCommand:
    kind: str                 # start | stop | cancel | run | list | delete
    name: str = ""


_START = re.compile(r"^\s*(?:ok(?:ay)?[, ]+|hey[, ]+)?(?:watch me|watch this|learn this|teach(?: mode)?)\b[\s:,.-]*(?P<name>.*)$", re.I)
_STOP = re.compile(r"^\s*(?:ok(?:ay)?[, ]+)?(?:done|finished|stop recording|that'?s it)\b[\s,.!-]*(?:(?:and\s+)?(?:call|name|save)\s+(?:it|this)(?:\s+as)?\s+(?P<name>.+))?$", re.I)
_CANCEL = re.compile(r"^\s*(?:cancel|discard|scrap)\s+(?:the\s+)?(?:recording|teaching|skill recording)\b", re.I)
_RUN = re.compile(r"^\s*(?:please\s+)?(?:do|run|replay|play)\s+(?:my\s+|the\s+)?(?P<name>.+?)(?:\s+(?:skill|again|routine please))?[.!?]*$", re.I)
_LIST = re.compile(r"^\s*(?:list|show|what are)\s+(?:my\s+|the\s+)?(?:saved\s+)?skills\b|^\s*what skills", re.I)
_DELETE = re.compile(r"^\s*(?:delete|remove|forget)\s+(?:the\s+)?skill\s+(?P<name>.+?)[.!?]*$", re.I)


def parse_teach_command(text: str, recording: bool, known: Callable[[str], str | None] | None = None) -> TeachCommand | None:
    t = (text or "").strip()
    if not t:
        return None
    m = _START.match(t)
    if m and not recording:
        return TeachCommand("start", m.group("name").strip(" .!?\"'"))
    if recording:
        if _CANCEL.match(t):
            return TeachCommand("cancel")
        m = _STOP.match(t)
        if m:
            return TeachCommand("stop", (m.group("name") or "").strip(" .!?\"'"))
        return None
    if _LIST.match(t):
        return TeachCommand("list")
    m = _DELETE.match(t)
    if m:
        name = known(m.group("name")) if known else m.group("name")
        return TeachCommand("delete", name or m.group("name").strip())
    m = _RUN.match(t)
    if m and known is not None:
        name = known(m.group("name"))
        if name:                      # "do the dishes" with no such skill stays a normal request
            return TeachCommand("run", name)
    return None


# --------------------------------------------------------------------------- recording

def describe(step: Step) -> tuple[str, str]:
    """(checklist label <= 6 words, full description for the model fallback)."""
    tg = step.target
    where = f" in {tg.window}" if tg.window else ""
    if step.kind == "click":
        what = tg.name or tg.text
        role = tg.role if tg.role and tg.role not in ("text", "filler", "panel") else ""
        verb = "Double-click" if step.count == 2 else "Right-click" if step.button == "right" else "Click"
        if what:
            lab = f"{verb} {what}"
            return _short(lab), f'{verb.lower()} the "{what}"{" " + role if role else ""}{where}'
        return f"{verb} {role or 'target'}", f"{verb.lower()} the {role or 'element'} shown in the recorded crop{where}"
    if step.kind == "key":
        combo = "+".join(step.keys)
        return _short(f"Press {combo}"), f"press {combo}{where}"
    if step.kind == "type":
        shown = step.text if len(step.text) <= 24 else step.text[:22] + "…"
        return _short(f"Type {shown}"), f'type "{step.text}"{where}'
    if step.kind == "scroll":
        d = "down" if step.dy > 0 else "up"
        return f"Scroll {d}", f"scroll {d} {abs(step.dy)} notches{where}"
    return step.kind.capitalize(), step.kind


def _short(label: str) -> str:
    from .plan import clean_label

    return clean_label(label)


def encode_png(rgb) -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def decode_png(b64: str):
    import numpy as np
    from PIL import Image

    return np.asarray(Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB"))


def current_frame(capture):
    """The screen as it is now. ScreenCapture.latest is a property; calling it (v0.4.0) raised, was swallowed, and left
    every recorded step without its picture and OCR text."""
    if capture is None:
        return None
    fn = getattr(capture, "latest_or_grab", None)
    if fn is not None:
        return fn()
    f = getattr(capture, "latest", None)
    return f() if callable(f) else f


def crop_around(rgb, x: int, y: int, w: int = CROP_W, h: int = CROP_H, with_origin: bool = False):
    H, W = rgb.shape[:2]
    x0 = max(0, min(W - w, x - w // 2))
    y0 = max(0, min(H - h, y - h // 2))
    c = rgb[y0:y0 + h, x0:x0 + w].copy()
    return (c, x0, y0) if with_origin else c


class Recorder:
    """Collects demonstrated steps. Feed it on_click / on_key / on_scroll from any event source (X11 RECORD here,
    tests call them directly). Enrichment (AT-SPI, OCR, crop) runs in the caller's thread but is time-boxed."""

    def __init__(self, capture=None, snapper=None, window_title: Callable[[], str] | None = None,
                 ocr: Callable[[Any], str] | None = None, exclude: Callable[[], list] | None = None,
                 screenshot_every: float = 2.0, clock: Callable[[], float] = time.monotonic):
        self.capture, self.snapper = capture, snapper
        self.window_title = window_title or (lambda: "")
        self.ocr = ocr
        self.exclude = exclude or (lambda: [])
        self.screenshot_every = screenshot_every
        self.clock = clock
        self.paused: Callable[[], bool] = lambda: False    # e.g. while OpenDive's own palette has focus
        self.ignore_combos: set = set()                    # OpenDive's own hotkeys ("super+space")
        self.active = False
        self.name = ""
        self.steps: list[Step] = []
        self.screenshots: list[str] = []
        self._t0 = 0.0
        self._last_shot = 0.0
        self._lock = threading.Lock()

    # -- lifecycle
    def start(self, name: str = "") -> None:
        with self._lock:
            self.active, self.name, self.steps, self.screenshots = True, name, [], []
            self._t0 = self.clock()
            self._last_shot = 0.0
        self.maybe_screenshot(force=True)

    def stop(self, name: str = "") -> Skill | None:
        with self._lock:
            if not self.active:
                return None
            self.active = False
            steps = [s for s in self.steps if not (s.kind == "type" and not s.text)]
            # "done, call it X" was typed into the palette / said: never keep the stop command itself as steps
            for s in steps:
                s.label, s.desc = describe(s)
            return Skill(name or self.name or f"skill {time.strftime('%H%M')}", steps, time.time(), self.screenshots[-12:])

    def cancel(self) -> None:
        with self._lock:
            self.active = False
            self.steps = []

    # -- periodic screenshots (called from a GLib timer while recording)
    def maybe_screenshot(self, force: bool = False) -> None:
        if not self.active or self.capture is None:
            return
        now = self.clock()
        if not force and now - self._last_shot < self.screenshot_every:
            return
        self._last_shot = now
        try:
            fr = current_frame(self.capture)
            if fr is None:
                return
            from PIL import Image

            img = Image.fromarray(fr.rgb()).convert("RGB")
            img.thumbnail((480, 480))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=60)
            self.screenshots.append(base64.b64encode(buf.getvalue()).decode())
            del self.screenshots[:-40]
        except Exception as e:  # pragma: no cover - host dependent
            log.debug("teach screenshot failed: %s", e)

    # -- events
    def _ours(self, x: int, y: int) -> bool:
        for (rx, ry, rw, rh) in self.exclude():
            if rx <= x < rx + rw and ry <= y < ry + rh:
                return True
        return False

    def on_click(self, x: int, y: int, button: str = "left") -> None:
        if not self.active or self.paused() or self._ours(x, y):
            return
        t = self.clock() - self._t0
        with self._lock:
            last = self.steps[-1] if self.steps else None
            if (last is not None and last.kind == "click" and last.button == button and last.count == 1
                    and t - last.t <= DOUBLE_S and abs(last.x - x) <= 6 and abs(last.y - y) <= 6):
                last.count = 2
                return
        step = Step("click", button=button, x=int(x), y=int(y), t=t, target=self._target(x, y))
        step.screen = getattr(self, "_screen", (0, 0))
        with self._lock:
            self.steps.append(step)

    def on_key(self, keysym: str, char: str = "", mods: tuple = ()) -> None:
        if not self.active or keysym in MODIFIERS or self.paused():
            return
        t = self.clock() - self._t0
        mods = tuple(m for m in mods if m in ("ctrl", "alt", "shift", "super"))     # shift: only Windows names it
        if "+".join((*mods, keysym)).lower() in self.ignore_combos:
            return
        with self._lock:
            last = self.steps[-1] if self.steps else None
            if char and not mods and char.isprintable():
                if last is not None and last.kind == "type":
                    last.text += char
                else:
                    self.steps.append(Step("type", text=char, t=t, target=Target(window=self.window_title())))
                return
            if keysym == "BackSpace" and not mods and last is not None and last.kind == "type" and last.text:
                last.text = last.text[:-1]
                return
            self.steps.append(Step("key", keys=[*mods, keysym], t=t, target=Target(window=self.window_title())))

    def on_scroll(self, x: int, y: int, dy: int) -> None:
        if not self.active or self.paused() or self._ours(x, y):
            return
        t = self.clock() - self._t0
        with self._lock:
            last = self.steps[-1] if self.steps else None
            if last is not None and last.kind == "scroll" and (last.dy > 0) == (dy > 0) and t - last.t < 1.5:
                last.dy += dy
                last.t = t
                return
            self.steps.append(Step("scroll", dy=dy, x=int(x), y=int(y), t=t))

    def _target(self, x: int, y: int) -> Target:
        tg = Target(window=self.window_title())
        if self.snapper is not None and getattr(self.snapper, "available", False):
            try:
                _, _, el = self.snapper.snap(int(x), int(y))
                if el is not None:
                    tg.name, tg.role = (el.name or "").strip()[:80], el.role or ""
            except Exception as e:  # pragma: no cover
                log.debug("AT-SPI lookup failed: %s", e)
        fr = None
        try:
            fr = current_frame(self.capture)
        except Exception:
            fr = None
        if fr is not None:
            try:
                rgb = fr.rgb()
                rx, ry = int(x - fr.region.x), int(y - fr.region.y)
                c, x0, y0 = crop_around(rgb, rx, ry, with_origin=True)
                tg.crop, tg.cx, tg.cy = encode_png(c), rx - x0, ry - y0
                if self.ocr is not None and not tg.name:
                    tg.text = (self.ocr(crop_around(rgb, rx, ry, 220, 40)) or "").strip()[:60]
            except Exception as e:  # pragma: no cover
                log.debug("teach crop failed: %s", e)
        self._screen = (fr.width, fr.height) if fr is not None else (0, 0)
        return tg


def ocr_text(rgb) -> str:
    """Words of a small crop; '' when OCR is unavailable."""
    try:
        if host.IS_MAC:
            from .platforms.macos import ocr

            return " ".join(t for *_, t in ocr.detect_text(rgb))
        import pytesseract

        return " ".join(pytesseract.image_to_string(rgb, config="--psm 7").split())
    except Exception:
        return ""


# --------------------------------------------------------------------------- X11 event source

class X11RecordSource:
    """Passive RECORD listener (like the double-Esc watcher): clicks, scrolls and keys go to the Recorder.
    Events injected by OpenDive itself are ignored. X11 only; on Wayland teach recording is unavailable."""

    def __init__(self, recorder: Recorder, injected_recently: Callable[[], bool] | None = None):
        self.rec = recorder
        self.injected_recently = injected_recently or (lambda: False)
        self._thread: threading.Thread | None = None
        self._ctrl = None
        self._ctx = None

    def start(self) -> bool:
        try:
            from Xlib import display  # noqa: F401
        except Exception:
            return False
        self._thread = threading.Thread(target=self._run, name="opendive-teach", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        try:
            if self._ctrl is not None and self._ctx is not None:
                self._ctrl.record_disable_context(self._ctx)
                self._ctrl.flush()
        except Exception:
            pass

    def _run(self) -> None:
        from Xlib import X, XK, display
        from Xlib.ext import record
        from Xlib.protocol import rq

        ctrl, data_d = display.Display(), display.Display()
        self._ctrl = ctrl
        if not data_d.has_extension("RECORD"):
            log.warning("teach mode: X server lacks RECORD")
            return
        ctx = ctrl.record_create_context(0, [record.AllClients], [{
            "core_requests": (0, 0), "core_replies": (0, 0), "ext_requests": (0, 0, 0, 0),
            "ext_replies": (0, 0, 0, 0), "delivered_events": (0, 0), "device_events": (X.KeyPress, X.ButtonPress),
            "errors": (0, 0), "client_started": False, "client_died": False}])
        self._ctx = ctx

        def cb(reply):
            if reply.category != record.FromServer or reply.client_swapped or not len(reply.data):
                return
            data = reply.data
            while len(data):
                ev, data = rq.EventField(None).parse_binary_value(data, data_d.display, None, None)
                if self.injected_recently() or not self.rec.active:
                    continue
                try:
                    if ev.type == X.ButtonPress:
                        b = ev.detail
                        if b in (4, 5):
                            self.rec.on_scroll(ev.root_x, ev.root_y, 1 if b == 5 else -1)
                        elif b in (1, 2, 3):
                            self.rec.on_click(ev.root_x, ev.root_y, {1: "left", 2: "middle", 3: "right"}[b])
                    elif ev.type == X.KeyPress:
                        shift = bool(ev.state & X.ShiftMask)
                        ks = data_d.keycode_to_keysym(ev.detail, 1 if shift else 0) or data_d.keycode_to_keysym(ev.detail, 0)
                        name = keysym_name(ks)
                        mods = tuple(m for m, mask in (("ctrl", X.ControlMask), ("alt", X.Mod1Mask), ("super", X.Mod4Mask))
                                     if ev.state & mask)
                        self.rec.on_key(name or "", keysym_char(ks), mods)
                except Exception:
                    log.debug("teach event failed", exc_info=True)

        try:
            data_d.record_enable_context(ctx, cb)
        except Exception as e:
            log.warning("teach recording stopped: %s", e)
        finally:
            try:
                ctrl.record_free_context(ctx)
            except Exception:
                pass


_KS_NAMES: dict = {}


def keysym_name(ks: int) -> str:
    """X keysym number -> name ("Return", "a", "F5"); cached reverse map of python-xlib's XK table."""
    if not ks:
        return ""
    if not _KS_NAMES:
        try:
            from Xlib import XK

            for n in dir(XK):
                if n.startswith("XK_"):
                    _KS_NAMES.setdefault(getattr(XK, n), n[3:])
        except Exception:
            pass
    return _KS_NAMES.get(ks) or f"0x{ks:x}"


def keysym_char(ks: int) -> str:
    """Printable character a keysym types ('' for function keys)."""
    if not ks:
        return ""
    if 0x20 <= ks <= 0x7E or 0xA0 <= ks <= 0xFF:
        return chr(ks)
    if ks & 0xFF000000 == 0x01000000:
        return chr(ks & 0x00FFFFFF)
    return ""


# --------------------------------------------------------------------------- replay

@dataclass
class Grounded:
    x: int
    y: int
    via: str                  # atspi | ocr | image | model


def _match_name(want: str, have: str) -> float:
    a, b = norm(want), norm(have)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.75 * min(len(a), len(b)) / max(len(a), len(b)) + 0.2
    return 0.0


def ground_in_elements(step: Step, elements: list, min_score: float = 0.6) -> Grounded | None:
    """Pick the element whose name/text matches the recorded target. Role match and closeness to the recorded
    position only break ties between equally good name matches."""
    tg = step.target
    want = tg.name or tg.text
    if not want:
        return None
    best, best_key = None, None
    sx, sy = step.screen if step.screen and step.screen[0] else (0, 0)
    for e in elements:
        sc = _match_name(want, getattr(e, "name", ""))
        if sc < min_score:
            continue
        role_ok = 1 if (tg.role and getattr(e, "role", "") == tg.role) else 0
        cx, cy = e.center
        dist = (cx - step.x) ** 2 + (cy - step.y) ** 2 if sx else 0
        key = (round(sc, 2), role_ok, -dist)
        if best_key is None or key > best_key:
            best, best_key = e, key
    if best is None:
        return None
    src = getattr(best, "source", "atspi")
    return Grounded(*best.center, "atspi" if src == "atspi" else "ocr")


def ground_by_image(step: Step, rgb, offset=(0, 0), min_score: float = MATCH_MIN) -> Grounded | None:
    if not step.target.crop:
        return None
    try:
        import cv2
        import numpy as np
    except Exception:
        return None
    try:
        tpl = decode_png(step.target.crop)
        img = np.ascontiguousarray(rgb)
        if img.shape[0] < tpl.shape[0] or img.shape[1] < tpl.shape[1]:
            return None
        res = cv2.matchTemplate(cv2.cvtColor(img, cv2.COLOR_RGB2GRAY), cv2.cvtColor(tpl, cv2.COLOR_RGB2GRAY),
                                cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= min_score)
        if len(xs) == 0:
            return None
        th, tw = tpl.shape[:2]
        # several equally good hits (a repeated icon): the strongest, ties broken by recorded position
        cands = sorted(zip(xs, ys), key=lambda p: (-round(float(res[p[1], p[0]]), 2),
                                                   (p[0] + tw // 2 - step.x) ** 2 + (p[1] + th // 2 - step.y) ** 2))
        x0, y0 = cands[0]
        cx = int(x0 + step.target.cx) + offset[0]
        cy = int(y0 + step.target.cy) + offset[1]
        return Grounded(cx, cy, "image")
    except Exception as e:  # pragma: no cover
        log.debug("image grounding failed: %s", e)
        return None


class Replayer:
    """Runs a Skill on the current screen. `engine` is the ActionEngine (used only for the model fallback)."""

    def __init__(self, engine, inp, capture, snapper=None, grounder=None, ui=None, retries: int = 3,
                 retry_wait: float = 0.7):
        self.engine, self.inp, self.capture = engine, inp, capture
        self.snapper, self.grounder, self.ui = snapper, grounder, ui
        self.retries, self.retry_wait = retries, retry_wait
        self.log: list[dict] = []

    def _plan(self, plan) -> None:
        if self.ui is not None and hasattr(self.ui, "set_plan"):
            self.ui.set_plan(plan)

    async def ground(self, step: Step) -> Grounded | None:
        for attempt in range(self.retries):
            g = await asyncio.to_thread(self._ground_once, step)
            if g is not None:
                return g
            if attempt + 1 < self.retries:
                await asyncio.sleep(self.retry_wait)        # the window may still be opening / loading
        return None

    def _ground_once(self, step: Step) -> Grounded | None:
        if self.snapper is not None and getattr(self.snapper, "available", False) and step.target.name:
            try:
                g = ground_in_elements(step, self.snapper.collect())
                if g is not None:
                    return g
            except Exception as e:  # pragma: no cover
                log.debug("AT-SPI collect failed: %s", e)
        frame = None
        try:
            frame = self.capture.grab_now() if hasattr(self.capture, "grab_now") else current_frame(self.capture)
        except Exception:
            frame = None
        if frame is None:
            return None
        want = step.target.name or step.target.text
        if want and self.grounder is not None and getattr(self.grounder, "enabled", False):
            try:
                self.grounder.submit(frame)
                es = self.grounder.get(frame, timeout=1.5, need_full=True)
                if es is not None:
                    g = ground_in_elements(step, [e for e in es.elements if e.name])
                    if g is not None:
                        return g
            except Exception as e:  # pragma: no cover
                log.debug("OCR grounding failed: %s", e)
        return ground_by_image(step, frame.rgb(), (frame.region.x, frame.region.y))

    async def run(self, skill: Skill) -> tuple[str, str]:
        from .plan import Plan

        from .input import Cancelled

        plan = Plan.from_labels([s.label or describe(s)[0] for s in skill.steps])
        self._plan(plan)
        self.inp.cancel_event.clear()
        status = "done"
        i = 0
        for i, step in enumerate(skill.steps):
            if self.inp.cancel_event.is_set():
                status = "cancelled"
                break
            try:
                ok = await self._step(skill, i, step)
            except (Cancelled, asyncio.CancelledError):
                status = "cancelled"
                break
            if self.inp.cancel_event.is_set():
                status = "cancelled"
                break
            plan.advance(i, ok)
            self._plan(plan)
            if not ok:
                status = "failed"
                break
            await asyncio.to_thread(self._settle)
        plan.finish(status)
        self._plan(plan)
        if status == "done":
            return status, f'Done: "{skill.name}" ({len(skill.steps)} steps).'
        if status == "cancelled":
            return status, "Stopped."
        return status, f'"{skill.name}" stopped at step {i + 1}: I couldn\'t find {skill.steps[i].label.lower()}.'

    def _settle(self) -> None:
        try:
            self.capture.wait_settled(time.monotonic(), 0.6, 1.5, 0.12)
        except Exception:
            time.sleep(0.3)

    async def _step(self, skill: Skill, i: int, step: Step) -> bool:
        if step.kind == "key":
            await asyncio.to_thread(self.inp.keypress, list(step.keys))
            return True
        if step.kind == "type":
            await asyncio.to_thread(self.inp.type_text, step.text)
            return True
        if step.kind == "scroll":
            x, y = self.inp.pointer()
            await asyncio.to_thread(self.inp.scroll, x, y, 0, step.dy * 100)
            return True
        if step.kind != "click":
            return True
        g = await self.ground(step)
        if g is not None:
            self.log.append({"step": i, "via": g.via, "x": g.x, "y": g.y})
            if step.count == 2:
                await asyncio.to_thread(self.inp.double_click, g.x, g.y, None)
            else:
                await asyncio.to_thread(self.inp.click, g.x, g.y, step.button, None)
            return True
        # never the recorded coordinates: hand this one step to the action model with its description
        self.log.append({"step": i, "via": "model"})
        if self.engine is None:
            return False
        req = (f"{step.desc[0].upper() + step.desc[1:] if step.desc else step.label}. This is step {i + 1} of the "
               f"saved skill \"{skill.name}\"; do only this one step, then stop. Do not call update_plan.")
        res = await self.engine.run_task(req, "", None, confirm_clicks=True)
        st = getattr(res, "status", "failed")
        if st == "cancelled":
            from .input import Cancelled

            raise Cancelled()
        return st == "done"
