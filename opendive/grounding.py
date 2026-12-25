"""Grounding layer: find clickable elements so even cheap models click precisely.

Sources (each optional, all best-effort, merged):
  * AT-SPI accessible elements (bounds + role + name) of the active window
  * OCR text boxes (tesseract via pytesseract), merged from words into phrases
  * OpenCV edge/contour boxes for icons, buttons and fields

Uses:
  * set-of-marks: numbered boxes drawn on the image sent to the MODEL (never on the user's screen) plus a
    compact legend; the model may answer with click_element(id) instead of raw coordinates
  * snapping: a raw click is moved onto an element only when that cannot turn a correct click into a wrong one
    (see snap_click and tests/bench)
  * guide anchors: annotations are anchored to the real bounds of the element they point at

Everything runs in a background thread on each new frame the engine is about to send, so the marks are ready
before the model answers. Missing tesseract/OpenCV/AT-SPI just means fewer elements, never an error.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Iterable

import numpy as np

from . import host

log = logging.getLogger("opendive.grounding")

SNAP_PX = 14                 # max distance for a near-miss snap (screen px)
SMALL_PX = 40                # inside an element this small -> click its centre
TARGET_MAX_W, TARGET_MAX_H = 420, 120


@dataclass
class UIElement:
    x: int
    y: int
    w: int
    h: int
    role: str = ""
    name: str = ""
    source: str = "cv"       # atspi | ocr | cv
    id: int = 0

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    def contains(self, px: float, py: float, pad: float = 0) -> bool:
        return self.x - pad <= px < self.x + self.w + pad and self.y - pad <= py < self.y + self.h + pad

    def target_like(self) -> bool:
        return 0 < self.w <= TARGET_MAX_W and 0 < self.h <= TARGET_MAX_H

    def dist2(self, px: float, py: float) -> float:
        cx = min(max(px, self.x), self.x + self.w - 1)
        cy = min(max(py, self.y), self.y + self.h - 1)
        return (cx - px) ** 2 + (cy - py) ** 2


def iou(a: UIElement, b: UIElement) -> float:
    x0, y0 = max(a.x, b.x), max(a.y, b.y)
    x1, y1 = min(a.x + a.w, b.x + b.w), min(a.y + a.h, b.y + b.h)
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    union = a.area + b.area - inter
    return inter / union if union else 0.0


def _excluded(e: UIElement, exclude: Iterable[tuple[float, float, float, float]]) -> bool:
    cx, cy = e.center
    return any(x <= cx < x + w and y <= cy < y + h for (x, y, w, h) in exclude)


# --------------------------------------------------------------------------- availability

def cv2_module():
    try:
        import cv2  # type: ignore
        return cv2
    except Exception:
        return None


_OCR_OK: bool | None = None


def ocr_available() -> bool:
    global _OCR_OK
    if host.IS_MAC:
        from .platforms.macos import ocr

        return ocr.available()
    if _OCR_OK is None:
        try:
            import pytesseract  # type: ignore

            if os.name == "nt" and not shutil.which("tesseract"):      # its installer does not touch PATH
                for base in ("ProgramFiles", "LOCALAPPDATA"):
                    exe = os.path.join(os.environ.get(base, ""), "Programs" if base == "LOCALAPPDATA" else "",
                                       "Tesseract-OCR", "tesseract.exe")
                    if os.path.exists(exe):
                        pytesseract.pytesseract.tesseract_cmd = exe
                        break
            pytesseract.get_tesseract_version()
            _OCR_OK = True
        except Exception:
            _OCR_OK = False
    return _OCR_OK


# --------------------------------------------------------------------------- detectors

def detect_cv(rgb: np.ndarray, offset=(0, 0), exclude=()) -> list[UIElement]:
    """Edge/contour boxes (buttons, fields, icons). rgb is H x W x 3 uint8 in frame pixels."""
    cv2 = cv2_module()
    if cv2 is None:
        return []
    gray = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 30, 90)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    out: list[UIElement] = []
    ox, oy = offset
    H, W = gray.shape
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w < 10 or h < 10 or w > TARGET_MAX_W or h > 90 or w * h < 140:
            continue
        if w / h > 30 or h / w > 4:
            continue
        if x <= 1 or y <= 1 or x + w >= W - 1 or y + h >= H - 1:
            continue
        # dilation grew the box by ~1 px on each side
        e = UIElement(ox + x + 1, oy + y + 1, max(1, w - 2), max(1, h - 2), "control", "", "cv")
        if not _excluded(e, exclude):
            out.append(e)
    return _nms(out, 0.80)


def detect_ocr(rgb: np.ndarray, offset=(0, 0), exclude=(), min_conf: float = 55.0) -> list[UIElement]:
    """Tesseract words merged into phrases (same line, small gaps)."""
    if not ocr_available():
        return []
    if host.IS_MAC:
        from .platforms.macos import ocr

        ox, oy = offset
        els = [UIElement(ox + x, oy + y, w, h, "text", t[:60], "ocr") for x, y, w, h, t in ocr.detect_text(rgb)]
        return [e for e in els if not _excluded(e, exclude)]
    import pytesseract  # type: ignore
    from PIL import Image

    d = pytesseract.image_to_data(Image.fromarray(np.ascontiguousarray(rgb)), config="--psm 11 --oem 1",
                                  output_type=pytesseract.Output.DICT)
    words = []
    for i, t in enumerate(d["text"]):
        t = (t or "").strip()
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not t or conf < min_conf or not any(ch.isalnum() for ch in t):
            continue
        words.append([d["left"][i], d["top"][i], d["width"][i], d["height"][i], t])
    words.sort(key=lambda w: (w[1] + w[3] // 2, w[0]))
    phrases: list[list] = []
    for w in words:
        for p in phrases:
            same_line = abs((p[1] + p[3] / 2) - (w[1] + w[3] / 2)) <= max(p[3], w[3]) * 0.5
            gap = w[0] - (p[0] + p[2])
            if same_line and -2 <= gap <= max(p[3], w[3]) * 0.9:
                x1 = max(p[0] + p[2], w[0] + w[2])
                y0, y1 = min(p[1], w[1]), max(p[1] + p[3], w[1] + w[3])
                p[0], p[1], p[2], p[3] = p[0], y0, x1 - p[0], y1 - y0
                p[4] += " " + w[4]
                break
        else:
            phrases.append(list(w))
    ox, oy = offset
    out = []
    for x, y, w, h, t in phrases:
        e = UIElement(ox + x, oy + y, w, h, "text", t[:60], "ocr")
        if not _excluded(e, exclude):
            out.append(e)
    return out


def _nms(els: list[UIElement], thr: float) -> list[UIElement]:
    els = sorted(els, key=lambda e: -e.area)
    keep: list[UIElement] = []
    for e in els:
        if all(iou(e, k) < thr for k in keep):
            keep.append(e)
    return keep


def merge_elements(atspi: list[UIElement], ocr: list[UIElement], cvb: list[UIElement]) -> list[UIElement]:
    """Union of all sources; AT-SPI wins over OCR wins over contours for near-duplicates."""
    out: list[UIElement] = []
    for src in (atspi, ocr, cvb):
        for e in src:
            if e.w <= 0 or e.h <= 0:
                continue
            if any(iou(e, k) > 0.6 for k in out):
                continue
            out.append(e)
    return out


def mark_candidates(elements: list[UIElement], max_marks: int = 60) -> list[UIElement]:
    """Numbered, de-cluttered subset for the set-of-marks image (ids 1..N, reading order)."""
    cands = [e for e in elements if e.target_like() and e.w >= 8 and e.h >= 8]
    # drop contour boxes that sit inside a text/accessible box (glyph fragments) or inside a bigger contour
    filtered = []
    for e in cands:
        if e.source == "cv" and len(_children(e, [o for o in cands if o.source == "cv"])) >= 2:
            continue                                  # a group of several controls, not one target
        if e.source == "cv":
            inner = any(o is not e and o.contains(e.x + 1, e.y + 1) and o.contains(e.x + e.w - 2, e.y + e.h - 2)
                        and (o.source != "cv" or o.area > e.area * 3) for o in cands)
            if inner:
                continue
        filtered.append(e)
    prio = {"atspi": 0, "ocr": 1, "cv": 2}
    filtered.sort(key=lambda e: (prio.get(e.source, 3), e.y))
    chosen = filtered[:max_marks]
    chosen.sort(key=lambda e: (round((e.y + e.h / 2) / 16), e.x))
    out = []
    for i, e in enumerate(chosen, 1):
        out.append(UIElement(e.x, e.y, e.w, e.h, e.role, e.name, e.source, i))
    return out


# --------------------------------------------------------------------------- snapping policy

def is_open_background(rgb: np.ndarray, fx: int, fy: int, radius: int = 32, tol: int = 3) -> bool:
    """True when (fx, fy) lies in a large flat region (empty space), not on/in some control.

    Flood-fills the colour-similar region around the point inside a (2r+1)^2 window and requires it to
    reach at least 3 of the 4 window borders. A flat button fill (bounded top and bottom) or a toolbar
    strip is therefore NOT open background, so a click there is never moved.
    """
    H, W = rgb.shape[:2]
    if not (0 <= fx < W and 0 <= fy < H):
        return False
    x0, y0 = max(0, fx - radius), max(0, fy - radius)
    x1, y1 = min(W, fx + radius + 1), min(H, fy + radius + 1)
    patch = np.ascontiguousarray(rgb[y0:y1, x0:x1])
    px, py = fx - x0, fy - y0
    cv2 = cv2_module()
    h, w = patch.shape[:2]
    if cv2 is not None:
        mask = np.zeros((h + 2, w + 2), np.uint8)
        img = patch.copy()
        cv2.floodFill(img, mask, (int(px), int(py)), (0, 0, 0), (tol,) * 3, (tol,) * 3,
                      4 | cv2.FLOODFILL_MASK_ONLY | cv2.FLOODFILL_FIXED_RANGE | (255 << 8))
        reg = mask[1:-1, 1:-1] > 0
    else:
        ref = patch[py, px].astype(np.int16)
        sim = (np.abs(patch.astype(np.int16) - ref).max(axis=2) <= tol)
        reg = np.zeros_like(sim)
        stack = [(py, px)]
        while stack:
            y, x = stack.pop()
            if y < 0 or x < 0 or y >= h or x >= w or reg[y, x] or not sim[y, x]:
                continue
            reg[y, x] = True
            stack += [(y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)]
    sides = 0
    # only count a border if the window really extends `radius` px on that side (not clipped by the screen)
    if fx - radius >= 0 and reg[:, 0].any():
        sides += 1
    if fx + radius < W and reg[:, -1].any():
        sides += 1
    if fy - radius >= 0 and reg[0, :].any():
        sides += 1
    if fy + radius < H and reg[-1, :].any():
        sides += 1
    clipped = (fx - radius < 0) + (fx + radius >= W) + (fy - radius < 0) + (fy + radius >= H)
    return sides >= max(1, 3 - clipped)


@dataclass
class SnapResult:
    x: int
    y: int
    element: UIElement | None
    reason: str            # inside | center-small | near-miss | none


def clear_path(rgb: np.ndarray, fx: int, fy: int, tx: int, ty: int, tol: int = 4) -> bool:
    """True when the straight segment from (fx, fy) to (tx, ty) crosses no visible edge (same container)."""
    H, W = rgb.shape[:2]
    if not (0 <= fx < W and 0 <= fy < H):
        return False
    ref = rgb[fy, fx].astype(np.int16)
    n = int(max(abs(tx - fx), abs(ty - fy)))
    for i in range(1, max(1, n - 1)):
        x = int(round(fx + (tx - fx) * i / n))
        y = int(round(fy + (ty - fy) * i / n))
        if not (0 <= x < W and 0 <= y < H):
            return False
        if np.abs(rgb[y, x].astype(np.int16) - ref).max() > tol:
            return False
    return True


def snap_click(px: int, py: int, elements: list[UIElement], open_bg: Callable[[int, int], bool] | None = None,
               path_ok: Callable[[int, int, int, int], bool] | None = None, rival_ratio: float | None = None) -> SnapResult:
    """Policy that never turns a correct click into a wrong one:

    * point inside an element: stay inside it (centre only for small targets, which keeps it in the same box)
    * point outside every element: move to the nearest element within SNAP_PX ONLY if
        - the point is on open background (an empty area: clicking there does nothing, so it was a miss),
        - that element is the only candidate nearby (no guessing between neighbours), and
        - nothing visible lies between the point and the element (same container, e.g. not across a divider)
    * otherwise: leave the point alone
    """
    inside = [e for e in elements if e.contains(px, py) and e.target_like()]
    if inside:
        e = min(inside, key=lambda e: e.area)
        if e.w <= SMALL_PX and e.h <= SMALL_PX and len(_children(e, elements)) < 2:
            # keep inside every other element that contained the point too (nested boxes)
            cx, cy = e.center
            if all(o.contains(cx, cy) for o in inside):
                return SnapResult(cx, cy, e, "center-small")
        return SnapResult(px, py, e, "inside")
    near = [e for e in elements if e.target_like() and e.contains(px, py, pad=SNAP_PX)]
    if not near:
        return SnapResult(px, py, None, "none")
    e = min(near, key=lambda e: e.dist2(px, py))
    # any other (non-nested) candidate within 2*SNAP_PX makes the near miss ambiguous: don't guess
    rivals = [o for o in elements if o is not e and o.target_like() and o.contains(px, py, pad=2 * SNAP_PX)
              and not (o.contains(*e.center) or e.contains(*o.center))]
    if rivals and rival_ratio:
        # v0.3 (Luna/Gemini): a rival that is clearly farther away (>= ratio x and >= 8 px more) is not a real
        # ambiguity. Measured on tests/bench: near-miss fixes 277 -> 475 of 2573, no new wrong targets.
        d = e.dist2(px, py) ** 0.5
        if all(o.dist2(px, py) ** 0.5 >= max(rival_ratio * d, d + 8) for o in rivals):
            rest = [o for o in elements if o not in rivals]
            return snap_click(px, py, rest, open_bg, path_ok, None)
    if rivals:
        return SnapResult(px, py, None, "ambiguous")
    # a box that holds several other boxes is a group (toolbar strip, row): its centre is not "the" target
    if len(_children(e, elements)) >= 2:
        return SnapResult(px, py, None, "group")
    if open_bg is not None and not open_bg(px, py):
        return SnapResult(px, py, None, "not-background")
    ex = int(min(max(px, e.x), e.x + e.w - 1))
    ey = int(min(max(py, e.y), e.y + e.h - 1))
    if path_ok is not None and not path_ok(px, py, ex, ey):
        return SnapResult(px, py, None, "blocked")
    if path_ok is not None and (ex, ey) != (px, py):
        # look the other way too: an (undetected) control right behind the point means we can't tell
        # which of the two was meant
        dx, dy = px - ex, py - ey
        L = max(1.0, (dx * dx + dy * dy) ** 0.5)
        bx, by = int(round(px + dx / L * 2 * SNAP_PX)), int(round(py + dy / L * 2 * SNAP_PX))
        if not path_ok(px, py, bx, by):
            return SnapResult(px, py, None, "squeezed")
    cx, cy = e.center
    return SnapResult(cx, cy, e, "near-miss")


def _children(e: UIElement, elements: list[UIElement]) -> list[UIElement]:
    return [o for o in elements if o is not e and e.contains(o.x, o.y) and e.contains(o.x + o.w - 1, o.y + o.h - 1)
            and o.area < e.area * 0.7]


def frame_snapper(rgb: np.ndarray, offset=(0, 0)):
    """(open_bg, path_ok) callables in SCREEN coordinates for one frame."""
    ox, oy = offset

    def open_bg(x, y):
        return is_open_background(rgb, int(x - ox), int(y - oy))

    def path_ok(x0, y0, x1, y1):
        return clear_path(rgb, int(x0 - ox), int(y0 - oy), int(x1 - ox), int(y1 - oy))
    return open_bg, path_ok


def is_ambiguous(e: UIElement, elements: list[UIElement]) -> bool:
    """A tiny target with close neighbours: worth a zoom-refine pass."""
    if e.w > 24 and e.h > 24:
        return False
    for o in elements:
        if o is e or o.contains(*e.center) or e.contains(*o.center):
            continue
        if o.dist2(*e.center) <= (max(e.w, e.h) / 2 + 6) ** 2:
            return True
    return False


# --------------------------------------------------------------------------- set-of-marks image

_MARK_COLORS = [(0, 102, 255), (204, 0, 153), (0, 153, 102), (153, 51, 255), (230, 0, 50), (0, 128, 160)]


def draw_marks(img_rgb: np.ndarray, marks: list[UIElement], to_model: Callable[[float, float], tuple[float, float]]) -> np.ndarray:
    """Draw numbered boxes on a copy of the MODEL image (screen elements -> model px via to_model)."""
    try:
        from . import skin

        if skin.available():
            return _draw_marks_skia(img_rgb, marks, to_model)
    except Exception as ex:  # pragma: no cover - defensive
        log.debug("skia marks failed (%s); using PIL", ex)
    return _draw_marks_pil(img_rgb, marks, to_model)


def _mark_geometry(e: UIElement, to_model, W: int, H: int, label_w: float, lh: float = 13.0):
    x0, y0 = to_model(e.x, e.y)
    x1, y1 = to_model(e.x + e.w, e.y + e.h)
    x0, x1 = sorted((float(x0), float(x1)))
    y0, y1 = sorted((float(y0), float(y1)))
    if x1 < 0 or y1 < 0 or x0 >= W or y0 >= H:
        return None
    lx = min(max(0.0, x0), max(0.0, W - label_w))
    ly = y0 - lh if y0 - lh >= 0 else y0
    return x0, y0, x1, y1, lx, ly


def _draw_marks_skia(img_rgb, marks, to_model) -> np.ndarray:
    import skia

    from . import skin

    H, W = img_rgb.shape[:2]
    rgba = np.empty((H, W, 4), np.uint8)
    rgba[..., :3] = img_rgb
    rgba[..., 3] = 255
    surf = skia.Surface(rgba, colorType=skia.kRGBA_8888_ColorType, alphaType=skia.kPremul_AlphaType)
    cv = surf.getCanvas()
    size = 10.5
    asc, _ = skin.text_metrics(size, "bold")
    for e in marks:
        label = str(e.id)
        lw = skin.measure(label, size, "bold") + 6.0
        g = _mark_geometry(e, to_model, W, H, lw)
        if g is None:
            continue
        x0, y0, x1, y1, lx, ly = g
        col = _MARK_COLORS[e.id % len(_MARK_COLORS)]
        cv.drawRect(skia.Rect.MakeLTRB(x0, y0, x1, y1),
                    skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.2, Color=skin.C(col, 0.85)))
        cv.drawRRect(skin.rrect(lx, ly, lw, 13.0, 3.0), skia.Paint(AntiAlias=True, Color=skin.C(col, 0.92)))
        skin.draw_text(cv, label, lx + 3.0, ly + (13.0 + asc) / 2 - 1.0, size, "bold", (255, 255, 255))
    del cv, surf
    return np.ascontiguousarray(rgba[..., :3])


def _draw_marks_pil(img_rgb, marks, to_model) -> np.ndarray:
    from PIL import Image, ImageDraw, ImageFont

    im = Image.fromarray(np.ascontiguousarray(img_rgb)).convert("RGBA")
    over = Image.new("RGBA", im.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(over)
    # bitmap font only: Pillow's FreeType returned garbage metrics inside the GTK process (seen in testing)
    font = ImageFont.load_default_imagefont() if hasattr(ImageFont, "load_default_imagefont") else None
    W, H = im.size
    for e in marks:
        label = str(e.id)
        lw = 6.0 * len(label) + 5
        g = _mark_geometry(e, to_model, W, H, lw)
        if g is None:
            continue
        x0, y0, x1, y1, lx, ly = g
        col = _MARK_COLORS[e.id % len(_MARK_COLORS)]
        try:
            dr.rectangle([x0, y0, x1, y1], outline=col + (210,), width=1)
            dr.rectangle([lx, ly, lx + lw, ly + 13], fill=col + (230,))
            dr.text((lx + 2.5, ly + 1), label, fill=(255, 255, 255, 255), font=font)
        except Exception as ex:          # one odd box must never cost a step
            log.warning("mark %s not drawn (%s; box=%s)", e.id, ex, e.box())
    return np.asarray(Image.alpha_composite(im, over).convert("RGB"))


def legend(marks: list[UIElement], to_model: Callable[[float, float], tuple[float, float]], limit_chars: int = 2400) -> str:
    parts = []
    for e in marks:
        cx, cy = to_model(*e.center)
        name = f' "{e.name[:28]}"' if e.name else ""
        role = e.role if e.source != "cv" else "icon/control"
        parts.append(f"[{e.id}] {role}{name} @({int(cx)},{int(cy)})")
    s = "; ".join(parts)
    return s if len(s) <= limit_chars else s[:limit_chars].rsplit(";", 1)[0] + "; …"


# --------------------------------------------------------------------------- background grounder

@dataclass
class ElementSet:
    frame_id: int
    elements: list[UIElement]
    stage: str                 # partial (atspi+cv) | full (+ocr)
    ms: dict = field(default_factory=dict)


class Grounder:
    """Computes elements for frames in a background thread; results cached per distinct screen
    content, so an unchanged screen is never analysed twice."""

    def __init__(self, use_ocr: bool = True, use_cv: bool = True, atspi_collect: Callable[[], list[UIElement]] | None = None,
                 exclude: Callable[[], list] | None = None, max_cache: int = 4):
        self.use_ocr = use_ocr and ocr_available()
        self.use_cv = use_cv and cv2_module() is not None
        self.atspi_collect = atspi_collect
        self.exclude = exclude or (lambda: [])
        self._lock = threading.Condition()
        self._results: OrderedDict[int, ElementSet] = OrderedDict()
        self._queue: list = []
        self._busy: set[int] = set()
        self._max = max_cache
        self._ocr_pool = ThreadPoolExecutor(1, thread_name_prefix="opendive-ocr")
        self._last_ocr: tuple | None = None     # (frame, elements) for re-use on unchanged regions
        self._thread = threading.Thread(target=self._run, name="opendive-grounding", daemon=True)
        self._thread.start()

    @property
    def enabled(self) -> bool:
        return self.use_cv or self.use_ocr or self.atspi_collect is not None

    def submit(self, frame) -> None:
        with self._lock:
            if frame.content_id in self._results or frame.content_id in self._busy or any(f.content_id == frame.content_id for f in self._queue):
                return
            self._queue = [frame]          # only the newest frame matters
            self._lock.notify_all()

    def get(self, frame, timeout: float = 0.4, need_full: bool = False) -> ElementSet | None:
        self.submit(frame)
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while True:
                r = self._results.get(frame.content_id)
                if r is not None and (r.stage == "full" or not need_full and time.monotonic() >= deadline):
                    return r
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return r
                self._lock.wait(remaining)

    def cached(self, frame_id: int) -> ElementSet | None:
        with self._lock:
            return self._results.get(frame_id)

    def _publish(self, es: ElementSet) -> None:
        with self._lock:
            self._results[es.frame_id] = es
            self._results.move_to_end(es.frame_id)
            while len(self._results) > self._max:
                self._results.popitem(last=False)
            self._lock.notify_all()

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._queue:
                    self._lock.wait()
                frame = self._queue.pop()
                self._busy.add(frame.content_id)
            try:
                self._compute(frame)
            except Exception:
                log.exception("grounding failed")
                self._publish(ElementSet(frame.content_id, [], "full"))
            finally:
                with self._lock:
                    self._busy.discard(frame.content_id)

    def _compute(self, frame) -> None:
        """Stages, each published as soon as it is ready: contours (+OCR boxes still valid from an older frame),
        then AT-SPI, then fresh OCR. get() returns the newest stage available at its deadline."""
        ms = {}
        rgb = frame.rgb()
        off = (frame.region.x, frame.region.y)
        excl = list(self.exclude() or [])
        text = None
        if self.use_ocr and self._last_ocr and self._same_pixels(self._last_ocr[0], frame):
            text = [e for e in self._last_ocr[1] if not _excluded(e, excl)]               # nothing moved since the text was read
        elif self.use_ocr and host.IS_MAC:               # Vision works outside the interpreter: read text meanwhile
            text = self._ocr_pool.submit(detect_ocr, rgb, off, excl)
        t1 = time.monotonic()
        cvb = detect_cv(rgb, off, excl) if self.use_cv else []
        ms["cv"] = (time.monotonic() - t1) * 1000
        reused = self._reuse_ocr(frame) if self.use_ocr else []
        last = not self.use_ocr and self.atspi_collect is None
        self._publish(ElementSet(frame.content_id, merge_elements([], reused, cvb), "full" if last else "partial", dict(ms)))
        at = []
        if self.atspi_collect is not None:
            t0 = time.monotonic()
            try:
                at = [e for e in self.atspi_collect() if not _excluded(e, excl)]
            except Exception as e:
                log.debug("atspi collect failed: %s", e)
            ms["atspi"] = (time.monotonic() - t0) * 1000
            self._publish(ElementSet(frame.content_id, merge_elements(at, reused, cvb), "partial" if self.use_ocr else "full",
                                     dict(ms)))
        if not self.use_ocr:
            return
        t2 = time.monotonic()
        ocr = detect_ocr(rgb, off, excl) if text is None else text if isinstance(text, list) else text.result()
        ms["ocr"] = (time.monotonic() - t2) * 1000
        self._last_ocr = (frame, ocr)
        self._publish(ElementSet(frame.content_id, merge_elements(at, ocr, cvb), "full", ms))

    @staticmethod
    def _same_pixels(a, b) -> bool:
        return a.region == b.region and a.bgra.shape == b.bgra.shape and np.array_equal(a.bgra, b.bgra)

    def _reuse_ocr(self, frame) -> list[UIElement]:
        """OCR boxes from an older frame whose pixels did not change (instant text marks)."""
        last = self._last_ocr
        if not last or last[0].bgra.shape != frame.bgra.shape:
            return []
        old, els = last
        out = []
        for e in els:
            x, y = e.x - frame.region.x, e.y - frame.region.y
            a = old.bgra[y:y + e.h, x:x + e.w, :3]
            b = frame.bgra[y:y + e.h, x:x + e.w, :3]
            if a.size and np.abs(a.astype(np.int16) - b.astype(np.int16)).mean() < 1.0:
                out.append(e)
        return out
