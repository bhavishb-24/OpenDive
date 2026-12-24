"""Click-accuracy calibration.

A full-screen board of numbered ring targets is shown over the whole virtual screen. The
action model is asked (via the same computer tool it uses for real work, same downscale)
to click the centre of each ring. Predicted points (unscaled to frame pixels) are fitted to
the true centres with a robust least-squares affine (scale, shear, offset - covers
downscale rounding, HiDPI and multi-monitor offsets). The result is saved to
~/.config/opendive/calibration.json and applied to every model coordinate afterwards.
Re-run from the tray menu or `opendive calibrate`.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Awaitable, Callable

import numpy as np

from .capture import Frame, ScreenCapture, frame_to_model_image
from .geometry import Calibration, calibration_targets, fit_affine_robust, model_size_for, residuals

log = logging.getLogger("opendive.calibration")


def render_board(width: int, height: int, targets: list[tuple[int, int]], accent=(255, 107, 74)) -> np.ndarray:
    """RGB board with numbered rings (PIL; shown by GTK and usable in headless tests)."""
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (width, height), (247, 245, 242))
    dr = ImageDraw.Draw(im)
    # BASIC layout: Pillow's RAQM/HarfBuzz layout returns garbage (or raises DecompressionBombError) once GTK has
    # loaded the system HarfBuzz into the process, which is exactly where the board is rendered (seen in testing).
    basic = getattr(getattr(ImageFont, "Layout", None), "BASIC", None)
    kw = {"layout_engine": basic} if basic is not None else {}
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 22, **kw)
        small = ImageFont.truetype("DejaVuSans.ttf", 18, **kw)
    except OSError:
        from pathlib import Path

        fdir = Path(__file__).resolve().parent / "data" / "fonts"
        try:
            font = ImageFont.truetype(str(fdir / "Inter-Bold.ttf"), 22, **kw)
            small = ImageFont.truetype(str(fdir / "Inter-Medium.ttf"), 18, **kw)
        except OSError:
            font = small = ImageFont.load_default()
    for i, (x, y) in enumerate(targets, 1):
        r = 18
        dr.ellipse((x - r, y - r, x + r, y + r), outline=(30, 30, 34), width=3)
        dr.ellipse((x - 3, y - 3, x + 3, y + 3), fill=accent)
        dr.text((x + r + 6, y - r - 18), str(i), fill=(30, 30, 34), font=font)
    msg = "OpenDive calibration - please don't touch the mouse (about 20 seconds)."
    dr.text((width // 2 - 330, height - 44), msg, fill=(90, 90, 96), font=small)
    return np.asarray(im)


LocateFn = Callable[[str, str], Awaitable["tuple[int, int] | None"]]   # (image_url, instruction) -> model xy


async def run_calibration(capture: ScreenCapture, locate: LocateFn, model_max_width: int, model_name: str,
                          show: Callable[[np.ndarray], None] | None = None, hide: Callable[[], None] | None = None,
                          cols: int = 5, rows: int = 4, concurrency: int = 5,
                          progress: Callable[[str], None] | None = None) -> Calibration:
    region = capture.region
    targets = calibration_targets(region.width, region.height, cols, rows)
    board = render_board(region.width, region.height, targets)
    if show:
        show(board)
    try:
        await asyncio.sleep(0.8)                      # let the compositor paint the board
        frame: Frame = await asyncio.to_thread(capture.fresh_frame, time.monotonic(), 2.0)
        img = frame_to_model_image(frame, model_max_width, 0)
        sem = asyncio.Semaphore(concurrency)
        done = 0

        async def one(i: int):
            nonlocal done
            async with sem:
                pt = await locate(img.url, f"Click the exact centre of the ring labelled {i}. "
                                           f"Each ring has a small orange dot in its centre.")
            done += 1
            if progress:
                progress(f"Calibrating… {done}/{len(targets)}")
            return pt

        preds = await asyncio.gather(*(one(i) for i in range(1, len(targets) + 1)))
    finally:
        if hide:
            hide()
    src, dst = [], []
    for (tx, ty), p in zip(targets, preds):
        if p is None:
            continue
        src.append((p[0] / img.scale, p[1] / img.scale))   # model -> frame (before correction)
        dst.append((float(tx), float(ty)))
    if len(src) < 4:
        raise RuntimeError(f"calibration failed: only {len(src)} usable answers")
    aff, kept = fit_affine_robust(src, dst)
    raw = [math.dist(s, d) for s, d in zip(src, dst)]
    fixed = residuals(aff, src, dst)
    cal = Calibration(affine=aff, screen_w=region.width, screen_h=region.height, model=model_name,
                      model_width=model_size_for(region.width, region.height, model_max_width)[0],
                      rms_px=float(np.sqrt(np.mean(np.square([fixed[i] for i in range(len(fixed)) if i in kept])))),
                      max_px=float(max(fixed[i] for i in kept)), points=len(kept), created=time.time())
    log.info("calibration: raw mean error %.1f px -> %.1f px rms after correction (%d/%d points)",
             float(np.mean(raw)), cal.rms_px, len(kept), len(targets))
    cal.raw_mean_px = float(np.mean(raw))  # type: ignore[attr-defined]
    return cal


class CalibrationWindow:
    """GTK POPUP covering the virtual screen and showing the board (GTK main thread only)."""

    def __init__(self):
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

        self.Gtk, self.Gdk, self.GdkPixbuf, self.GLib = Gtk, Gdk, GdkPixbuf, GLib
        self.win = None

    def show(self, board: np.ndarray, region_xy=(0, 0)):
        Gtk, GdkPixbuf, GLib = self.Gtk, self.GdkPixbuf, self.GLib
        h, w = board.shape[:2]
        data = GLib.Bytes.new(np.ascontiguousarray(board).tobytes())
        pb = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8, w, h, w * 3)
        win = Gtk.Window(type=Gtk.WindowType.POPUP)
        win.move(*region_xy)
        win.resize(w, h)
        win.set_keep_above(True)
        img = Gtk.Image.new_from_pixbuf(pb)
        win.add(img)
        win.show_all()
        self.win = win

    def hide(self):
        if self.win is not None:
            self.win.destroy()
            self.win = None
