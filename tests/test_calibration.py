import asyncio
import math

import numpy as np

from opendive.calibration import render_board, run_calibration
from opendive.capture import ScreenCapture, StaticBackend
from opendive.geometry import CoordinateMapper, Region, calibration_targets, model_size_for


def test_calibration_corrects_systematic_bias():
    W, H, MW = 2560, 1440, 1600
    board_holder = {}
    backend = StaticBackend(lambda: board_holder.get("board", np.zeros((H, W, 3), np.uint8)))
    cap = ScreenCapture(backend=backend, fps=30)
    targets = calibration_targets(W, H)
    _, _, scale = model_size_for(W, H, MW)

    async def fake_locate(url, instruction):
        # a model that is consistently a bit off: 1.5% too far right/down + 9px offset in model space,
        # and once clicks the wrong ring entirely
        i = int(instruction.split("labelled ")[1].split(".")[0])
        tx, ty = targets[i - 1]
        if i == 7:
            tx, ty = targets[12]
        return (round(tx * scale * 1.015 + 9), round(ty * scale * 1.015 + 6))

    def show(board):
        board_holder["board"] = board

    cal = asyncio.run(run_calibration(cap, fake_locate, MW, "gpt-6.1-terra", show=show, hide=lambda: None))
    assert cal.points == 19 and cal.rms_px < 1.5
    assert cal.raw_mean_px > 20
    m = CoordinateMapper(Region(0, 0, W, H), scale, cal)
    for (tx, ty) in targets[:5]:
        mx, my = tx * scale * 1.015 + 9, ty * scale * 1.015 + 6
        sx, sy = m.model_to_screen(mx, my)
        assert math.dist((sx, sy), (tx, ty)) <= 2.0


def test_board_renders():
    b = render_board(800, 600, calibration_targets(800, 600))
    assert b.shape == (600, 800, 3)
