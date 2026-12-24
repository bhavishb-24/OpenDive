"""Headless previews of the overlay: `opendive preview [DIR]`.

Uses exactly the scene/skin/guide code the GTK overlay uses (OverlayScene.frame -> sprites), composited
onto synthetic desktops, so the PNGs are what you will see on screen. No X server or GTK needed.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from . import bus

ACCENT = "#FF6B4A"


# --------------------------------------------------------------------------- synthetic desktops

def _desk(w, h, scale, dark=False):
    from . import skin
    import skia

    def draw(cv):
        if dark:
            cv.drawColor(skia.Color(18, 18, 20))
            cv.drawRRect(skin.rrect(70, 40, w - 140, h - 60, 14), skia.Paint(AntiAlias=True, Color=skia.Color(30, 30, 32)))
            y = 120
            for label, val in (("Speed", "Standard (default)"), ("Task limits", ""), ("Model context window (tokens)", ""),
                               ("Auto-compaction limit (tokens)", "")):
                skin.draw_text(cv, label, 120, y, 14, "semibold", (236, 236, 240))
                if val:
                    cv.drawRRect(skin.rrect(w - 330, y - 20, 200, 30, 7), skia.Paint(AntiAlias=True, Color=skia.Color(44, 44, 47)))
                    skin.draw_text(cv, val, w - 318, y, 13, "medium", (220, 220, 224))
                cv.drawLine(110, y + 22, w - 110, y + 22, skia.Paint(Color=skia.Color(50, 50, 54), StrokeWidth=1))
                y += 72
            skin.draw_text(cv, "Configuration", 120, 78, 22, "semibold", (245, 245, 247))
            return
        cv.drawColor(skia.Color(212, 222, 236))
        sh = skin.rrect(60, 46, w - 120, h - 80, 12)
        skin.soft_shadow(cv, sh, ((16, 6, 0.20),))
        cv.drawRRect(sh, skia.Paint(AntiAlias=True, Color=skia.Color(250, 250, 251)))
        cv.save()
        cv.clipRRect(sh, True)
        cv.drawRect(skia.Rect.MakeXYWH(60, 46, w - 120, 46), skia.Paint(Color=skia.Color(236, 237, 240)))
        for i, c in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
            cv.drawCircle(84 + i * 20, 69, 6, skia.Paint(AntiAlias=True, Color=skia.Color(*c)))
        skin.draw_text(cv, "Untitled document — Text Editor", w / 2 - 110, 74, 13, "medium", (90, 90, 96))
        x = 80
        for label in ("File", "Edit", "View", "Insert", "Format", "Tools"):
            skin.draw_text(cv, label, x, 120, 13, "medium", (60, 60, 66))
            x += skin.measure(label, 13) + 26
        cv.drawLine(60, 136, w - 60, 136, skia.Paint(Color=skia.Color(226, 226, 230), StrokeWidth=1))
        for i in range(9):
            ww = (w - 300) * (0.55 + 0.4 * ((i * 37) % 10) / 10)
            cv.drawRRect(skin.rrect(110, 176 + i * 30, ww, 9, 4.5), skia.Paint(AntiAlias=True, Color=skia.Color(222, 224, 229)))
        cv.restore()
        # buttons used as guide targets
        for (bx, by, bw, label, primary) in BUTTONS(w, h):
            rr = skin.rrect(bx, by, bw, 32, 8)
            cv.drawRRect(rr, skia.Paint(AntiAlias=True, Color=skia.Color(10, 132, 255) if primary else skia.Color(255, 255, 255)))
            if not primary:
                cv.drawRRect(rr, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1, Color=skia.Color(200, 200, 206)))
            tw = skin.measure(label, 13, "semibold")
            skin.draw_text(cv, label, bx + (bw - tw) / 2, by + 21, 13, "semibold", (255, 255, 255) if primary else (40, 40, 44))

    return skin.render_sprite(0, 0, w, h, scale, draw)


def BUTTONS(w, h):
    return [(w - 300, h - 92, 100, "Cancel", False), (w - 188, h - 92, 110, "Save", True)]


def _to_rgb(sprite) -> np.ndarray:
    d = sprite.data
    return np.ascontiguousarray(d[..., 2::-1])


def _save(rgb: np.ndarray, path: Path) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb).save(path)
    return path


def _render_scene(scene, now, w, h, scale, dark=False, annotations=(), extra=None) -> np.ndarray:
    from . import guide, skin

    bg = _to_rgb(_desk(w, h, scale, dark))
    for a in annotations:
        skin.composite(bg, guide.annotation_sprite(a, ACCENT, now, scale, (0, 0, w, h)))
    for it in scene.frame(now):
        skin.composite(bg, it.sprite)
    if extra:
        extra(bg)
    return bg


def _crop(rgb, scale, x, y, w, h):
    return rgb[int(y * scale):int((y + h) * scale), int(x * scale):int((x + w) * scale)]


def _new_scene(status, w, scale, show_cost=True, cost="Session cost · $0.42"):
    from .scene import OverlayScene

    sc = OverlayScene(ACCENT, show_cost=show_cost, scale=scale)
    sc.mon = (0, 0, w)
    sc.status = status
    if show_cost:
        sc.cost_label = cost
    sc.model_label = "gpt-6.1-terra · default speed"
    return sc


def render_previews(out_dir: str | Path) -> list[Path]:
    """Render every state / annotation to PNGs. Returns the written paths."""
    from . import guide, skin
    from .annotations import Annotation

    out = Path(out_dir)
    paths: list[Path] = []
    W, H = 1280, 720
    T = 1000.0

    # 1. cluster states (2x, cropped around the top centre)
    for status, name in ((bus.LISTENING, "listening"), (bus.THINKING, "thinking"), (bus.WORKING, "working"),
                         (bus.PAUSED, "paused")):
        sc = _new_scene(status, W, 2.0)
        sc.frame(T - 2)
        img = _render_scene(sc, T, W, H, 2.0)
        paths.append(_save(_crop(img, 2.0, W / 2 - 120, 0, 240, 120), out / f"cluster-{name}@2x.png"))

    # 2. orb close-ups (6x) for each state
    tiles = []
    for status in (bus.LISTENING, bus.THINKING, bus.WORKING, bus.PAUSED):
        sc = _new_scene(status, 200, 6.0)
        sc.frame(T - 1)
        st = sc._orb_style(T)
        bg = np.full((int(84 * 6), int(84 * 6), 3), (246, 244, 240), np.uint8)
        sp = skin.render_sprite(0, 0, 84, 84, 6.0, lambda cv: skin.paint_orb(cv, 42, 42, 22, ACCENT, st))
        skin.composite(bg, sp)
        tiles.append(bg)
    paths.append(_save(np.concatenate(tiles, axis=1), out / "orb-states-listening-thinking-working-paused@6x.png"))

    # 3. full desktop, light: cluster + cost + reply bubble + guide pointer/bubble on the Save button
    sc = _new_scene(bus.LISTENING, W, 1.0)
    sc.frame(T - 2)
    sc.add_bubble("Your document is saved ✅", T - 0.6, "reply", final=True)
    bx, by, bw, _, _ = BUTTONS(W, H)[1]
    box = (bx, by, bw, 32)
    pointer = Annotation("pointer", [(bx + bw / 2, by + 16)], text="Save is right here 👇", bounds=box, duration=0,
                         pinned=True, created=T - 2.2)
    img = _render_scene(sc, T, W, H, 1.0, annotations=[pointer])
    paths.append(_save(img, out / "desktop-light-guide-pointer.png"))
    img2 = _render_scene(_scene_at(bus.LISTENING, W, 2.0, T), T, W, H, 2.0, annotations=[pointer])
    paths.append(_save(_crop(img2, 2.0, bx - 170, by - 90, 380, 160), out / "guide-pointer-ring@2x.png"))

    # 4. dark desktop with a Skydive-style big black bubble near the top
    sc = _new_scene(bus.LISTENING, W, 1.0, show_cost=False)
    sc.frame(T - 2)
    bubble = Annotation("bubble", [], text="Special enough to get lost in settings 😄", placement="top", duration=0,
                        pinned=True, created=T - 1)
    img = _render_scene(sc, T, W, H, 1.0, dark=True, annotations=[bubble])
    paths.append(_save(img, out / "desktop-dark-guide-bubble.png"))

    # 5. all drawing kinds on the light desktop
    sc = _new_scene(bus.WORKING, W, 1.0)
    sc.frame(T - 2)
    anns = [
        Annotation("circle", [(146, 116)], radius=20, bounds=(124, 104, 44, 22), duration=0, pinned=True, created=T - 2),
        Annotation("underline", [(110, 222), (520, 222)], duration=0, pinned=True, created=T - 2),
        Annotation("strike", [(110, 274), (420, 274)], duration=0, pinned=True, created=T - 2),
        Annotation("rect", [(0, 0)], bounds=(BUTTONS(W, H)[0][0], BUTTONS(W, H)[0][1], 100, 32), duration=0, pinned=True,
                   created=T - 2),
        Annotation("arrow", [(760, 420), (BUTTONS(W, H)[0][0] - 10, BUTTONS(W, H)[0][1] + 6)], duration=0, pinned=True,
                   created=T - 2),
        Annotation("check", [(600, 340)], radius=22, duration=0, pinned=True, created=T - 2),
        Annotation("hand", [(640, 470)], text="Saved here first!", duration=0, pinned=True, created=T - 3),
        Annotation("ink", [(820, 200), (860, 170), (910, 190), (940, 240), (900, 280), (850, 260)], duration=0,
                   pinned=True, created=T - 3),
    ]
    img = _render_scene(sc, T, W, H, 1.0, annotations=anns)
    paths.append(_save(img, out / "desktop-light-drawings.png"))

    # 6. draw-on animation filmstrip (circle + handwriting at 25/50/75/100 %)
    strip = []
    for f in (0.25, 0.5, 0.75, 1.0):
        a1 = Annotation("circle", [(150, 70)], radius=30, bounds=(110, 52, 80, 36), duration=0, pinned=True, draw_ms=480)
        a1.created = T - 0.48 * f
        a2 = Annotation("hand", [(40, 150)], text="Click here", duration=0, pinned=True, draw_ms=960)
        a2.created = T - 0.96 * f
        bg = np.full((int(190 * 2), int(300 * 2), 3), (250, 250, 251), np.uint8)
        for a in (a1, a2):
            skin.composite(bg, guide.annotation_sprite(a, ACCENT, T, 2.0, (0, 0, 300, 190)))
        strip.append(bg)
    paths.append(_save(np.concatenate(strip, axis=1), out / "draw-on-animation-strip@2x.png"))

    # 7. appear animation filmstrip (0, 50, 100, 150, 220 ms) and breathing (0 .. 2.5 s)
    for name, times, prep in (("appear", (0.0, 0.05, 0.10, 0.15, 0.22, 0.40), "appear"),
                              ("breathing", (0.0, 0.42, 0.83, 1.25, 1.67, 2.08), None)):
        frames = []
        for dt in times:
            sc = _new_scene(bus.LISTENING, 240, 2.0, show_cost=False)
            sc.frame(T - 3)
            if prep:
                sc.appear(T)
            bg = np.full((int(110 * 2), int(240 * 2), 3), (246, 244, 240), np.uint8)
            for it in sc.frame(T + dt + (0 if prep else 0.0)):
                skin.composite(bg, it.sprite)
            frames.append(bg)
        paths.append(_save(np.concatenate(frames, axis=1), out / f"{name}-strip@2x.png"))

    # 8. pill transition midpoint (Listening -> Working…) + hover on stop + model tooltip
    sc = _new_scene(bus.LISTENING, 300, 2.0)
    sc.frame(T - 2)
    sc.set_status(bus.WORKING, T)
    a = []
    for dt in (0.0, 0.08, 0.16, 0.3, 0.7):
        bg = np.full((int(150 * 2), int(300 * 2), 3), (246, 244, 240), np.uint8)
        if dt >= 0.3:
            sc.stop_hover.set(1.0, T + 0.1)
            sc.cost_hover.set(1.0, T + 0.1)
        for it in sc.frame(T + dt):
            skin.composite(bg, it.sprite)
        a.append(bg)
    paths.append(_save(np.concatenate(a, axis=1), out / "pill-transition-hover-tooltip@2x.png"))

    # 9. HiDPI check: the same cluster rendered at 1x and 2x
    for s in (1.0, 2.0):
        sc = _new_scene(bus.LISTENING, 300, s)
        sc.frame(T - 2)
        bg = np.full((int(110 * s), int(300 * s), 3), (255, 255, 255), np.uint8)
        for it in sc.frame(T):
            skin.composite(bg, it.sprite)
        paths.append(_save(bg, out / f"cluster-on-white@{int(s)}x.png"))
    return paths


def _scene_at(status, w, scale, T):
    sc = _new_scene(status, w, scale)
    sc.frame(T - 2)
    return sc


def render_v04_previews(out_dir: str | Path) -> list[Path]:
    """v0.4 states: live plan under the pill; teach-mode Recording pill; spend-cap warning / pause."""
    from .plan import Plan

    out = Path(out_dir)
    W, H, S, T = 1280, 720, 2.0, 1000.0
    paths: list[Path] = []

    # live plan: two steps done, one active (pulsing dot), one pending; a 5th step scrolled out of view
    sc = _new_scene(bus.WORKING, W, S)
    sc.frame(T - 3)
    p = Plan.from_labels(["Open Firefox", "Search YouTube for lofi", "Open the first video", "Turn on captions",
                          "Go fullscreen"])
    p.advance(0)
    p.advance(1)
    sc.set_plan(p, T - 2)
    sc.frame(T - 1)
    img = _render_scene(sc, T + 0.4, W, H, S)
    paths.append(_save(_crop(img, S, W / 2 - 170, 0, 340, 230), out / "pill-live-plan@2x.png"))

    # failed step variant
    sc = _new_scene(bus.WORKING, W, S, show_cost=False)
    sc.frame(T - 3)
    p = Plan.from_labels(["Open Settings", "Find Wi-Fi", "Join HomeNet"])
    p.advance(0)
    p.advance(1, ok=False)
    p.finish("failed")
    sc.set_plan(p, T - 2)
    img2 = _render_scene(sc, T - 1.5, W, H, S)
    paths.append(_save(_crop(img2, S, W / 2 - 150, 0, 300, 190), out / "pill-live-plan-failed@2x.png"))

    # teach mode + spend cap, side by side
    left = _new_scene(bus.RECORDING, W, S)
    left.frame(T - 2)
    left.add_bubble("Recording - show me the task, then say “done, call it …”.", T - 1, "toast", final=True)
    a = _crop(_render_scene(left, T, W, H, S), S, W / 2 - 280, 0, 560, 200)
    right = _new_scene(bus.WORKING, W, S, cost="Session cost · $1.62")
    right.frame(T - 2)
    right.add_bubble("Heads-up: $1.62 of $2.00 today - 80% of your daily cap.", T - 1, "toast", final=True)
    b = _crop(_render_scene(right, T, W, H, S), S, W / 2 - 280, 0, 560, 200)
    third = _new_scene(bus.PAUSED, W, S, cost="Session cost · $2.00")
    third.frame(T - 2)
    third.add_bubble("Daily cap reached ($2.00 of $2.00). Paused until midnight - raise it in Settings → General.",
                     T - 1, "toast", final=True)
    c = _crop(_render_scene(third, T, W, H, S), S, W / 2 - 280, 0, 560, 200)
    gap = np.full((a.shape[0], 12, 3), 255, np.uint8)
    paths.append(_save(np.concatenate([a, gap, b, gap, c], axis=1), out / "teach-recording-and-spend-cap@2x.png"))
    return paths
