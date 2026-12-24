"""Overlay scene: layout, animation state and sprite production (no GTK here).

The GTK overlay (overlay.py) and the headless previewer (preview.py) both drive this class:
  scene.set_status("Thinking", now) ... items = scene.frame(now)  ->  [DrawItem(key, sprite)]
so previews are pixel-identical to what the overlay blits.

Motion design (owner's spec): breathing 1.00-1.04 over ~2.5 s, gentle glow drift, a few px of
audio-reactive lobe wobble, faster shimmer/rotation while thinking/working, 150-250 ms ease-out
pill text/width transitions, ~200 ms fade+scale-in on appear. Noticeable, never distracting.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from . import bus
from .wording import casual

# --------------------------------------------------------------------------- geometry (logical px)

ORB_R = 22.0            # visual orb radius (≈44 px wide, like Skydive)
ORB_SURFACE = 84.0      # sprite size incl. glow
ORB_TOP_GAP = 8.0       # orb top edge below the screen top
PILL_OVERLAP = 6.0      # the orb overlaps the pill a little
PILL_H = 27.0
STOP_D = 18.0
COST_H = 24.0
SHADOW_PAD = 14.0       # sprite margin for soft shadows


@dataclass
class Rect:
    x: float
    y: float
    w: float
    h: float

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def int_tuple(self) -> tuple[int, int, int, int]:
        return int(math.floor(self.x)), int(math.floor(self.y)), int(math.ceil(self.w)), int(math.ceil(self.h))

    def inflate(self, d: float) -> "Rect":
        return Rect(self.x - d, self.y - d, self.w + 2 * d, self.h + 2 * d)

    def union(self, o: "Rect") -> "Rect":
        x0, y0 = min(self.x, o.x), min(self.y, o.y)
        x1, y1 = max(self.x + self.w, o.x + o.w), max(self.y + self.h, o.y + o.h)
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def intersects(self, o: "Rect") -> bool:
        return self.x < o.x + o.w and o.x < self.x + self.w and self.y < o.y + o.h and o.y < self.y + self.h


@dataclass
class Layout:
    orb: Rect
    pill: Rect
    stop: Rect
    cost: Rect | None
    cost_x: Rect | None
    yes: Rect | None
    no: Rect | None
    plan: Rect | None = None          # v0.4 live checklist under the pill (current, possibly half-open, size)

    def hit_rects(self) -> list[Rect]:
        """Only these receive clicks; everything else is click-through (same set as v0.1)."""
        return [r for r in (self.pill, self.cost_x, self.yes, self.no) if r is not None]

    def bottom(self) -> float:
        b = self.pill.y + self.pill.h
        for r in (self.cost, self.yes, self.no, self.plan):
            if r is not None:
                b = max(b, r.y + r.h)
        return b


def pill_width(text_w: float) -> float:
    return 12.0 + text_w + 8.0 + STOP_D + (PILL_H - STOP_D) / 2


def cost_width(text_w: float) -> float:
    return 10 + 12 + 8 + text_w + 13


def compute_layout(mon_x: int, mon_y: int, mon_w: int, pill_text_w: float, cost_text_w: float | None,
                   confirm: bool = False, ui_scale: float = 1.0, plan_w: float = 0.0, plan_h: float = 0.0) -> Layout:
    """Pure geometry (unit-tested). Monitor = the primary monitor the orb sits on."""
    k = ui_scale
    cx = mon_x + mon_w / 2.0
    orb_cy = mon_y + (ORB_TOP_GAP + ORB_R) * k
    S = ORB_SURFACE * k
    orb = Rect(cx - S / 2, orb_cy - S / 2, S, S)
    pill_w = pill_width(pill_text_w / k) * k if k != 1 else pill_width(pill_text_w)
    ph = PILL_H * k
    pill_y = orb_cy + ORB_R * k - PILL_OVERLAP * k
    pill = Rect(cx - pill_w / 2, pill_y, pill_w, ph)
    sd = STOP_D * k
    inset = (ph - sd) / 2
    stop = Rect(pill.x + pill.w - inset - sd, pill.y + inset, sd, sd)
    y = pill.y + ph + 6 * k
    cost = cost_x = yes = no = plan = None
    if plan_h > 0.5:
        plan = Rect(cx - plan_w * k / 2, y, plan_w * k, plan_h * k)
        y += plan_h * k + 6 * k
    if confirm:
        bw, bh = 58 * k, 26 * k
        yes = Rect(cx - bw - 4 * k, y, bw, bh)
        no = Rect(cx + 4 * k, y, bw, bh)
        y += bh + 6 * k
    if cost_text_w is not None:
        cw = cost_width(cost_text_w / k) * k if k != 1 else cost_width(cost_text_w)
        ch = COST_H * k
        cost = Rect(cx - cw / 2, y, cw, ch)
        cost_x = Rect(cost.x + 4 * k, cost.y + 2 * k, 26 * k, ch - 4 * k)
    return Layout(orb, pill, stop, cost, cost_x, yes, no, plan)


# --------------------------------------------------------------------------- easing

def clamp01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ease_out_cubic(t: float) -> float:
    t = clamp01(t)
    return 1 - (1 - t) ** 3


def ease_in_out(t: float) -> float:
    t = clamp01(t)
    return t * t * (3 - 2 * t)


def ease_out_back(t: float, s: float = 1.4) -> float:
    t = clamp01(t) - 1
    return 1 + t * t * ((s + 1) * t + s)


class Tween:
    """A value that eases from its current value to a target over `dur` seconds."""

    def __init__(self, value: float = 0.0, dur: float = 0.2, ease=ease_out_cubic):
        self.a = self.b = float(value)
        self.t0 = -1e9
        self.dur = dur
        self.ease = ease

    def set(self, target: float, now: float, dur: float | None = None) -> None:
        if abs(target - self.b) < 1e-6:
            return
        self.a = self.value(now)
        self.b = float(target)
        self.t0 = now
        if dur is not None:
            self.dur = dur

    def snap(self, value: float) -> None:
        self.a = self.b = float(value)
        self.t0 = -1e9

    def value(self, now: float) -> float:
        if self.dur <= 0:
            return self.b
        k = self.ease((now - self.t0) / self.dur)
        return self.a + (self.b - self.a) * k

    def active(self, now: float) -> bool:
        return now - self.t0 < self.dur


# --------------------------------------------------------------------------- orb motion per state

@dataclass
class _Motion:
    glow: float
    rot_speed: float        # rad/s lobe rotation
    shimmer: float
    shimmer_speed: float
    hot_offset: float
    hot_speed: float
    heat: float
    sat: float
    breathe_amp: float      # scale = 1 + amp + amp*sin  (1.00 .. 1.00+2*amp)
    breathe_period: float


MOTION = {
    "listening": _Motion(0.55, 0.10, 0.00, 0.0, 0.10, 0.6, 0.00, 1.0, 0.020, 2.5),
    "thinking": _Motion(0.68, 0.55, 0.65, 2.6, 0.55, 2.2, 0.15, 1.0, 0.016, 1.7),
    "working": _Motion(0.80, 0.95, 0.85, 3.8, 0.70, 3.4, 0.45, 1.0, 0.018, 1.3),
    "ready": _Motion(0.42, 0.0, 0.00, 0.0, 0.10, 0.0, 0.00, 1.0, 0.0, 2.5),
    "paused": _Motion(0.12, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 2.5),
    "connecting": _Motion(0.40, 0.45, 0.45, 2.0, 0.40, 1.8, 0.0, 0.85, 0.012, 1.6),
}


def state_key(status: str) -> str:
    if status == bus.WORKING:
        return "working"
    if status in (bus.THINKING, bus.CONFIRM):
        return "thinking"
    if status == bus.CONNECTING:
        return "connecting"
    if status == bus.PAUSED:
        return "paused"
    if status == bus.READY:
        return "ready"
    return "listening"


# --------------------------------------------------------------------------- scene

@dataclass
class DrawItem:
    key: str
    sprite: object          # skin.Sprite
    rect: Rect              # logical rect covered
    animating: bool = False


@dataclass
class Bubble:
    text: str
    created: float
    until: float            # fade-out starts here (inf while streaming)
    kind: str = "reply"     # reply | toast


class OverlayScene:
    FADE_IN = 0.20
    FADE_OUT = 0.25

    def __init__(self, accent: str = "#FF6B4A", show_cost: bool = True, scale: float = 1.0, ui_scale: float = 1.0):
        from . import skin

        self.skin = skin
        self.accent = accent
        self.scale = scale              # device px per logical px (HiDPI)
        self.ui_scale = ui_scale        # user multiplier
        self.status = bus.CONNECTING
        self.cost_label: str | None = "Session cost · $0.00" if show_cost else None
        self.model_label = ""
        self.confirm_text: str | None = None
        self.level = 0.0
        self._level_s = 0.0
        self.appear_t0: float | None = None
        self.mon = (0, 0, 1920)
        now = time.monotonic()
        # orb motion (integrated phases so speed changes never jump)
        self._phase_t = now
        self._rot = 0.0
        self._sh = 0.0
        self._hot = 0.0
        self._m = {k: Tween(getattr(MOTION["connecting"], k), 0.35, ease_in_out) for k in MOTION["connecting"].__dataclass_fields__}
        # pill
        self._texts: list[list] = [[self.status, Tween(1.0, 0.18)]]
        self._width = Tween(0.0, 0.22)
        self._width_init = False
        self.stop_hover = Tween(0.0, 0.12)
        self.stop_press = Tween(0.0, 0.08)
        self.cost_hover = Tween(0.0, 0.15)
        self.cost_x_hover = Tween(0.0, 0.12)
        self._tooltip = Tween(0.0, 0.15)
        self.bubbles: list[Bubble] = []
        self._cache: dict[str, tuple] = {}
        self.cursor: tuple[int, int] | None = None
        self.cursor_seen = 0.0
        # v0.3: the Ember cursor is shown while a task runs (fade in/out), not for 1.6 s after each move
        # (v0.2 made it blink off between model steps); `cursor_task` = None means v0.2 behaviour (tests)
        self.cursor_task: bool | None = None
        self.cursor_fade = Tween(0.0, 0.2)
        self.idle_animation = True
        self._orb_cache: dict = {}
        self.ripples: list[tuple[float, int, int]] = []
        self.layout: Layout | None = None
        # v0.4 live plan
        self.plan = None                    # plan.Plan currently shown (kept while collapsing)
        self._plan_open = Tween(0.0, 0.26, ease_in_out)
        self._plan_rows: dict[int, tuple[str, Tween]] = {}
        self.plan_close_at = math.inf
        self.PLAN_HOLD = 1.3                # finished plan stays visible this long, then collapses

    # ------------------------------------------------------------------ state setters
    def appear(self, now: float) -> None:
        self.appear_t0 = now

    def set_status(self, status: str, now: float) -> None:
        if status == self.status:
            return
        self.status = status
        m = MOTION[state_key(status)]
        for k, tw in self._m.items():
            tw.set(getattr(m, k), now)
        cur = self._texts[-1]
        if cur[0] != status:
            for t in self._texts:
                t[1].set(0.0, now, 0.15)
            tw = Tween(0.0, 0.20)
            tw.set(1.0, now)
            self._texts.append([status, tw])
            self._texts = self._texts[-3:]
        self._width.set(self.skin.status_text_w(status), now)

    def set_plan(self, plan, now: float) -> None:
        """Show / update / finish the checklist. None collapses it; a finished plan collapses after PLAN_HOLD."""
        if plan is None or not getattr(plan, "steps", None):
            self._plan_open.set(0.0, now)
            self.plan_close_at = math.inf
            return
        import copy

        self.plan = copy.deepcopy(plan)     # the engine mutates its own copy from another thread
        for i, st in enumerate(self.plan.steps):
            prev = self._plan_rows.get(i)
            if prev is None or prev[0] != st.status:
                tw = Tween(1.0, 0.3) if prev is None else prev[1]
                tw.set(0.55 if st.status == "done" else 1.0, now)
                self._plan_rows[i] = (st.status, tw)
        if self._plan_open.b < 1.0:
            self._plan_open.set(1.0, now)
        self.plan_close_at = now + self.PLAN_HOLD if self.plan.outcome else math.inf

    def _plan_geometry(self, now: float):
        if now >= self.plan_close_at:
            self.plan_close_at = math.inf
            self._plan_open.set(0.0, now)
        k_open = self._plan_open.value(now)
        if self.plan is None or k_open <= 0.01:
            if self.plan is not None and self._plan_open.b == 0.0 and not self._plan_open.active(now):
                self.plan, self._plan_rows = None, {}
            return None
        from .plan import MAX_VISIBLE

        win = self.plan.window(MAX_VISIBLE)
        w, h = self.skin.plan_size([s.label for _, s in win])
        return win, w, h, k_open

    def plan_animating(self, now: float) -> bool:
        if self._plan_open.active(now) or any(tw.active(now) for _, tw in self._plan_rows.values()):
            return True
        return self.plan is not None and self._plan_open.b > 0 and any(
            s.status == "active" for s in self.plan.steps) and not self.plan.outcome

    def set_task_cursor(self, on: bool, now: float) -> None:
        self.cursor_task = bool(on)
        self.cursor_fade.set(1.0 if on else 0.0, now, 0.18 if on else 0.45)

    def _cursor_alpha(self, now: float) -> float:
        if self.cursor is None:
            return 0.0
        if self.cursor_task is None:                       # v0.2 behaviour
            age = now - self.cursor_seen
            if age >= 1.6:
                return 0.0
            return 1.0 if age < 1.0 else max(0.0, 1 - (age - 1.0) / 0.6)
        return max(0.0, min(1.0, self.cursor_fade.value(now)))

    def set_level(self, level: float) -> None:
        self.level = max(0.0, min(1.0, float(level)))

    def add_bubble(self, text: str, now: float, kind: str = "reply", final: bool = True, seconds: float | None = None) -> None:
        text = casual(" ".join(text.split()))
        if not text:
            return
        read = seconds if seconds is not None else min(12.0, 2.6 + 0.055 * len(text))
        same = [b for b in self.bubbles if b.kind == kind]
        if same and same[-1].until > now and (kind == "reply" and not final or same[-1].until == math.inf):
            b = same[-1]                    # streaming update of the current bubble
            b.text = text
            b.until = math.inf if not final else now + read
            return
        for b in same:                       # replace the previous one of this kind
            b.until = min(b.until, now)
        self.bubbles.append(Bubble(text, now, math.inf if not final else now + read, kind))
        self.bubbles = self.bubbles[-6:]

    # ------------------------------------------------------------------ helpers
    def _orb_style(self, now: float):
        sk = self.skin
        dt = max(0.0, min(0.1, now - self._phase_t))
        self._phase_t = now
        m = {k: tw.value(now) for k, tw in self._m.items()}
        self._rot += m["rot_speed"] * dt
        self._sh += m["shimmer_speed"] * dt
        self._hot += m["hot_speed"] * dt
        self._level_s += (min(1.0, self.level * 3.0) - self._level_s) * (0.35 if self.level * 3 > self._level_s else 0.12)
        breathe = 1.0 + m["breathe_amp"] * (1 + math.sin(2 * math.pi * now / m["breathe_period"]))
        glow = m["glow"] * (0.88 + 0.12 * math.sin(2 * math.pi * now / 3.7)) + 0.15 * self._level_s
        heat = m["heat"] * (0.5 + 0.5 * math.sin(now * 5.0))
        wob = (0.010 + 0.11 * self._level_s) if m["sat"] > 0.05 else 0.0
        a_scale, a_op = 1.0, 1.0
        if self.appear_t0 is not None:
            k = (now - self.appear_t0) / 0.22
            a_scale = 0.55 + 0.45 * ease_out_back(k, 1.6)
            a_op = ease_out_cubic(k * 1.15)
        return sk.OrbStyle(breathe=breathe * a_scale, glow=glow, core_heat=heat, rot=self._rot, wobble=wob,
                           shimmer=m["shimmer"], shimmer_angle=self._sh, hot_angle=self._hot,
                           hot_offset=m["hot_offset"], saturation=m["sat"], opacity=a_op, t=now)

    def _loop_style(self, st, t: float, L: float, m):
        """Periodic variant of the steady orb style (period L) so cached frames loop seamlessly."""
        import dataclasses as _dc

        breathe = 1.0 + m.breathe_amp * (1 + math.sin(2 * math.pi * t / m.breathe_period))
        glow = m.glow * (0.88 + 0.12 * math.sin(2 * math.pi * t / (L / 3)))
        heat = m.heat * (0.5 + 0.5 * math.sin(2 * math.pi * t / (L / 8)))
        hot = 2 * math.pi * t / L if m.hot_speed else st.hot_angle
        sh = 2 * math.pi * t / L if m.shimmer_speed else st.shimmer_angle
        try:
            return _dc.replace(st, breathe=breathe, glow=glow, core_heat=heat, hot_angle=hot, shimmer_angle=sh, t=t)
        except Exception:
            return st

    def _appear_op(self, now: float, delay: float = 0.06) -> float:
        if self.appear_t0 is None:
            return 1.0
        return ease_out_cubic((now - self.appear_t0 - delay) / 0.2)

    def _cached(self, key: str, sig, make):
        hit = self._cache.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
        sp = make()
        self._cache[key] = (sig, sp)
        return sp

    def transitions_active(self, now: float) -> bool:
        if self.appear_t0 is not None and now - self.appear_t0 < 0.5:
            return True
        if self._plan_open.active(now) or any(tw.active(now) for _, tw in self._plan_rows.values()) or \
                now >= self.plan_close_at:
            return True
        tws = [self._width, self.stop_hover, self.stop_press, self.cost_hover, self.cost_x_hover, self._tooltip]
        tws += [t[1] for t in self._texts] + list(self._m.values())
        if any(t.active(now) for t in tws):
            return True
        for b in self.bubbles:
            if now - b.created < self.FADE_IN + 0.05 or (b.until != math.inf and b.until - 0.05 < now < b.until + self.FADE_OUT + 0.05):
                return True
        if self.cursor_task is None:
            return bool(self.ripples) or (self.cursor is not None and now - self.cursor_seen < 1.7)
        return bool(self.ripples) or self.cursor_fade.active(now) or (
            self.cursor is not None and self.cursor_fade.b > 0 and now - self.cursor_seen < 0.25)

    def orb_animating(self) -> bool:
        return state_key(self.status) != "paused" or any(t.active(time.monotonic()) for t in self._m.values())

    # ------------------------------------------------------------------ frame
    def frame(self, now: float) -> list[DrawItem]:
        sk = self.skin
        S = self.scale
        k = self.ui_scale
        if not self._width_init:
            self._width.snap(sk.status_text_w(self.status))
            self._texts = [[self.status, Tween(1.0, 0.18)]]
            st = MOTION[state_key(self.status)]
            for name, tw in self._m.items():
                tw.snap(getattr(st, name))
            self._width_init = True
        mx, my, mw = self.mon
        text_w = self._width.value(now)
        cost_w = sk.measure(self.cost_label, 12.0, "medium") if self.cost_label else None
        pg = self._plan_geometry(now)
        L = compute_layout(mx, my, mw, text_w * k, cost_w * k if cost_w is not None else None,
                           confirm=self.confirm_text is not None, ui_scale=k,
                           plan_w=pg[1] if pg else 0.0, plan_h=(pg[2] * pg[3]) if pg else 0.0)
        self.layout = L
        items: list[DrawItem] = []
        op = self._appear_op(now)

        # orb
        st = self._orb_style(now)
        o = L.orb
        steady = (self.appear_t0 is None or now - self.appear_t0 > 0.5) and self._level_s < 0.01 and \
            not any(t.active(now) for t in self._m.values())
        mk_orb = lambda: sk.render_sprite(o.x, o.y, o.w, o.h, S, lambda cv: (  # noqa: E731
            cv.save(), _scale_about(cv, k, o), sk.paint_orb(cv, o.x + o.w / 2, o.y + o.h / 2, ORB_R, self.accent, st),
            cv.restore()))
        if steady and not self.idle_animation:
            sp = self._cached("orb-static", (self.status, round(o.x, 1), round(o.y, 1), S, k), mk_orb)
        elif steady:
            # v0.3 CPU: the steady breathing loop repeats, so cache one period of sprites (quantised phase)
            # instead of re-rendering skia blur/gradients every frame (the biggest idle cost in v0.2)
            m = MOTION[state_key(self.status)]
            period = max(0.5, float(m.breathe_period))
            loop_s = period * 4                  # loop: 4 breaths; hot spot / glow drift re-phased to fit it
            fps_q = 12.0
            n = max(8, int(loop_s * fps_q))
            ph = int(((now % loop_s) / loop_s) * n) % n
            key = (self.status, ph, round(o.x, 1), round(o.y, 1), S, k, self.accent)
            sp = self._orb_cache.get(key)
            if sp is None:
                lst = self._loop_style(st, ph / n * loop_s, loop_s, m)
                sp = sk.render_sprite(o.x, o.y, o.w, o.h, S, lambda cv: (
                    cv.save(), _scale_about(cv, k, o), sk.paint_orb(cv, o.x + o.w / 2, o.y + o.h / 2, ORB_R, self.accent, lst),
                    cv.restore()))
                if len(self._orb_cache) > 2 * n:
                    self._orb_cache.clear()
                self._orb_cache[key] = sp
        else:
            sp = mk_orb()
        items.append(DrawItem("orb", sp, o, True))

        # status pill (drawn after the orb so the orb's glow sits behind; the orb overlaps from above)
        p = L.pill.inflate(SHADOW_PAD * k)
        self._texts = [t for t in self._texts if t[1].value(now) > 0.01 or t is self._texts[-1]]
        texts = tuple((t[0], round(t[1].value(now), 2)) for t in self._texts)
        sig = (texts, round(L.pill.w, 1), round(self.stop_hover.value(now), 2), round(self.stop_press.value(now), 2),
               round(op, 2), S, k, round(p.x, 1), round(p.y, 1))
        pill = L.pill

        def mk_pill():
            return sk.render_sprite(p.x, p.y, p.w, p.h, S, lambda cv: (
                cv.save(), _scale_about(cv, k, pill, anchor=(pill.x + pill.w / 2, pill.y)),
                sk.paint_status_pill(cv, pill.x + (pill.w - pill.w / k) / 2, pill.y, pill.w / k, list(texts),
                                     self.stop_hover.value(now), self.stop_press.value(now), op),
                cv.restore()))
        items.append(DrawItem("pill", self._cached("pill", sig, mk_pill), p))

        # v0.4 live plan (one cached sprite; the active dot pulses on 8 quantised phases at the idle frame rate)
        if pg is not None and L.plan is not None:
            win, pw, ph_full, k_open = pg
            rows = tuple((s.label, s.status, round(self._plan_rows.get(i, (None, Tween(1.0)))[1].value(now), 2))
                         for i, s in win)
            phase = (int(now * 8 / 1.6) % 8) / 8.0 if any(s.status == "active" for _, s in win) else 0.0
            more_above, more_below = win[0][0] > 0, win[-1][0] < len(self.plan.steps) - 1
            pr = Rect(L.plan.x, L.plan.y, L.plan.w, ph_full * k).inflate(SHADOW_PAD * k)
            sig = (rows, round(k_open, 2), phase, more_above, more_below, round(L.plan.x, 1), round(L.plan.y, 1), S, k)
            plan_rect = L.plan

            def mk_plan():
                return sk.render_sprite(pr.x, pr.y, pr.w, pr.h, S, lambda cv: (
                    cv.save(), _scale_about(cv, k, plan_rect, anchor=(plan_rect.x + plan_rect.w / 2, plan_rect.y)),
                    sk.paint_plan(cv, plan_rect.x + (plan_rect.w - plan_rect.w / k) / 2, plan_rect.y, plan_rect.w / k,
                                  list(rows), k_open, self.accent, phase, more_above, more_below),
                    cv.restore()))
            items.append(DrawItem("plan", self._cached("plan", sig, mk_plan), pr))

        # confirm buttons (OpenAI safety checks only)
        if L.yes is not None and L.no is not None:
            r = L.yes.union(L.no).inflate(SHADOW_PAD)
            sig = (round(r.x, 1), round(r.y, 1), round(op, 2), S)
            items.append(DrawItem("confirm", self._cached("confirm", sig, lambda: sk.render_sprite(
                r.x, r.y, r.w, r.h, S, lambda cv: _paint_confirm(sk, cv, L, self.accent, op))), r))

        # cost pill
        if self.cost_label and L.cost is not None:
            c = L.cost
            r = c.inflate(SHADOW_PAD)
            # position included: the pill moves down while Yes / No is shown (it used to cover the buttons)
            sig = (self.cost_label, round(c.w, 1), round(self.cost_x_hover.value(now), 2), round(op, 2), S, k,
                   round(c.x, 1), round(c.y, 1))
            label = self.cost_label
            items.append(DrawItem("cost", self._cached("cost", sig, lambda: sk.render_sprite(
                r.x, r.y, r.w, r.h, S, lambda cv: (cv.save(), _scale_about(cv, k, c, anchor=(c.x + c.w / 2, c.y)),
                                                   sk.paint_cost_pill(cv, c.x + (c.w - c.w / k) / 2, c.y, c.w / k, label, op,
                                                                      self.cost_x_hover.value(now)),
                                                   cv.restore()))), r))
            # model tooltip (hover)
            self._tooltip.set(1.0 if (self.cost_hover.b > 0.5 and self.model_label) else 0.0, now)
            ta = self._tooltip.value(now)
            if ta > 0.01 and self.model_label:
                tw = sk.measure(self.model_label, 11.5, "medium") + 16
                tr = Rect(c.x + c.w / 2 - tw / 2, c.y + c.h + 6, tw, 22).inflate(10)
                sig = (self.model_label, round(ta, 2), S, round(tr.x, 1), round(tr.y, 1))
                items.append(DrawItem("tooltip", self._cached("tooltip", sig, lambda: sk.render_sprite(
                    tr.x, tr.y, tr.w, tr.h, S, lambda cv: sk.paint_tooltip(cv, c.x + c.w / 2, c.y + c.h + 6,
                                                                          self.model_label, ta))), tr))

        # bubbles: replies (Skydive black pill) and toasts, stacked under the cluster
        y = L.bottom() + 12
        if self._tooltip.value(now) > 0.01:
            y += 28
        cx = mx + mw / 2
        self.bubbles = [b for b in self.bubbles if now < b.until + self.FADE_OUT]
        for b in sorted(self.bubbles, key=lambda b: ("question", "reply").index(b.kind) if b.kind in ("question", "reply") else 2):
            if b.kind != "toast":
                size, weight, maxw = 17.0, "bold", 620.0
            else:
                size, weight, maxw = 13.5, "semibold", 520.0
            lines, bw, bh, _ = sk.bubble_size(b.text, size, weight, maxw)
            fin = ease_out_cubic((now - b.created) / self.FADE_IN)
            fout = 1.0 if b.until == math.inf else 1.0 - ease_out_cubic((now - b.until) / self.FADE_OUT)
            a = max(0.0, min(fin, fout))
            sc = 0.94 + 0.06 * fin
            bx, by = cx - bw / 2, y - 6 * (1 - fin)
            r = Rect(bx, by, bw, bh).inflate(22)
            sig = (b.text, round(a, 2), round(sc, 3), round(by, 1), S, b.kind)
            text, kind = b.text, b.kind

            def mk(bx=bx, by=by, a=a, sc=sc, text=text, size=size, weight=weight, maxw=maxw, r=r, kind=kind):
                return sk.render_sprite(r.x, r.y, r.w, r.h, S, lambda cv: sk.paint_bubble(
                    cv, bx, by, text, size, weight, a, sc, maxw,
                    fill=(10, 10, 11) if kind != "toast" else (28, 28, 30), fill_a=0.94 if kind != "toast" else 0.88))
            items.append(DrawItem(f"bubble-{id(b)}", self._cached(f"bubble-{id(b)}", sig, mk), r))
            y += bh + 8

        # agent cursor + click ripples
        self.ripples = [(t0, x, yy) for (t0, x, yy) in self.ripples if now - t0 < 0.6]
        for i, (t0, x, yy) in enumerate(self.ripples):
            kk = (now - t0) / 0.6
            rr = Rect(x - 40, yy - 40, 80, 80)
            items.append(DrawItem(f"ripple-{i}", sk.render_sprite(rr.x, rr.y, rr.w, rr.h, S, lambda cv, x=x, yy=yy, kk=kk:
                                                                    _paint_ripple(sk, cv, x, yy, kk, self.accent)), rr, True))
        a = self._cursor_alpha(now)
        if a > 0.01 and self.cursor is not None:
            x, yy = self.cursor
            # generous box: halo r=20 + rotated pointer glyph + its shadow (v0.2's 60 px box clipped the shadow)
            rr = Rect(x - 34, yy - 34, 80, 80)
            sig = (round(x, 1), round(yy, 1), round(a, 2), S)
            items.append(DrawItem("cursor", self._cached("cursor", sig, lambda: sk.render_sprite(
                rr.x, rr.y, rr.w, rr.h, S, lambda cv: _paint_cursor(sk, cv, x, yy, a, self.accent))), rr, True))
        return items

    def desired_fps(self, now: float, max_fps: int = 60, idle_fps: int = 30) -> int:
        if self.transitions_active(now):
            return max_fps
        if self._level_s > 0.02:
            return idle_fps
        if self.plan_animating(now):
            return min(idle_fps, 10)          # the active step's dot pulses gently; nothing else redraws
        if state_key(self.status) not in ("paused", "ready"):
            # v0.3: idle "Listening" breathing is drawn from cached sprites; off entirely -> 0 fps
            return idle_fps if self.idle_animation else 0
        return 0


def _scale_about(cv, k: float, r: Rect, anchor=None) -> None:
    if k == 1.0:
        return
    import skia

    ax, ay = anchor if anchor else (r.x + r.w / 2, r.y + r.h / 2)
    m = skia.Matrix()
    m.setScale(k, k, ax, ay)
    cv.concat(m)


def _paint_confirm(sk, cv, L: Layout, accent: str, op: float) -> None:
    import skia

    for rect, label, fill, txt in ((L.yes, "Yes", sk.hex_rgb(accent), (255, 255, 255)),
                                   (L.no, "No", (255, 255, 255), (30, 30, 32))):
        rr = sk.rrect(rect.x, rect.y, rect.w, rect.h, rect.h / 2)
        sk.soft_shadow(cv, rr, ((4.0, 1.5, 0.12),))
        cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=sk.C(fill, op)))
        tw = sk.measure(label, 12.5, "semibold")
        asc, desc = sk.text_metrics(12.5, "semibold")
        sk.draw_text(cv, label, rect.x + (rect.w - tw) / 2, rect.y + rect.h / 2 + (asc - desc) / 2 - 0.5, 12.5,
                     "semibold", txt, op)


def _paint_ripple(sk, cv, x, y, k, accent) -> None:
    import skia

    e = ease_out_cubic(k)
    cv.drawCircle(x, y, 6 + 22 * e, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=2.4,
                                               Color=sk.C(sk.hex_rgb(accent), 0.6 * (1 - k))))
    cv.drawCircle(x, y, 5 * (1 - e) + 1, skia.Paint(AntiAlias=True, Color=sk.C(sk.hex_rgb(accent), 0.5 * (1 - k))))


def _paint_cursor(sk, cv, x, y, a, accent) -> None:
    import skia

    acc = sk.hex_rgb(accent)
    halo = skia.Paint(AntiAlias=True)
    halo.setShader(skia.GradientShader.MakeRadial(skia.Point(x, y), 20, [sk.C(acc, 0.30 * a), sk.C(acc, 0.0)]))
    cv.drawCircle(x, y, 20, halo)
    sk.paint_pointer(cv, x + 1, y + 1, accent, a, size=17, angle=-2.25)
