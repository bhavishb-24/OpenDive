"""H.264 for the live screen video on Windows.

"auto" is the software encoder: at the few frames per second OpenDive sends it costs little and works on every PC.
video_encoder = "hardware" tries the GPU (NVIDIA NVENC, Intel Quick Sync, AMD AMF, then Media Foundation). Drivers
differ, so each candidate must first encode test frames with the exact low-latency behaviour we need.
"""
from __future__ import annotations

import logging

import numpy as np

log = logging.getLogger("opendive.windows.video")

CANDIDATES = (
    ("h264_nvenc", {"preset": "p1", "tune": "ull", "zerolatency": "1", "rc": "cbr", "forced-idr": "1"}),
    ("h264_qsv", {"preset": "veryfast", "async_depth": "1", "low_power": "1", "forced_idr": "1"}),
    ("h264_amf", {"usage": "ultralowlatency", "quality": "speed", "forced_idr": "1"}),
    ("h264_mf", {"rate_control": "cbr", "scenario": "display_remoting", "hw_encoding": "1"}),
)


class HardwareH264:
    def __init__(self, codec: str, options: dict, w: int, h: int, fps: int):
        import av

        from ...videoenc import TIME_BASE

        self.av, self.time_base, self.name = av, TIME_BASE, codec
        c = av.CodecContext.create(codec, "w")
        c.width, c.height, c.time_base = w, h, TIME_BASE
        c.pix_fmt = "nv12" if codec != "h264_nvenc" else "yuv420p"
        c.framerate = max(1, int(fps))
        c.bit_rate = max(400_000, int(w * h * fps * 0.12))
        c.gop_size = max(1, int(fps) * 4)
        c.max_b_frames = 0
        c.options = options
        self.ctx = c

    def encode(self, yuv: np.ndarray, pts: int, keyframe: bool = False) -> list:
        vf = self.av.VideoFrame.from_ndarray(np.ascontiguousarray(yuv), format="yuv420p")
        if self.ctx.pix_fmt != "yuv420p":
            vf = vf.reformat(format=self.ctx.pix_fmt)
        vf.pts, vf.time_base = pts, self.time_base
        if keyframe:
            vf.pict_type = self.av.video.frame.PictureType.I
        out = list(self.ctx.encode(vf))
        for p in out:
            p.pts, p.time_base = pts, self.time_base
        return out

    def close(self) -> None:
        self.ctx = None


def _works(enc, w: int, h: int) -> bool:
    """One packet out for every frame in, starting with a self-contained Annex B key frame."""
    for i in range(3):
        yuv = np.full((h * 3 // 2, w), 60 + 40 * i, np.uint8)
        pkts = enc.encode(yuv, i * 18000, i == 0)
        if not pkts:
            return False
        if i == 0:
            data = b"".join(bytes(p) for p in pkts)
            nals = {data[j + 3] & 0x1F for j in range(len(data) - 3) if data[j:j + 3] == b"\0\0\1"}
            if not {5, 7, 8} <= nals:             # IDR, SPS, PPS
                return False
    return True


def make_video_encoder(mode: str, w: int, h: int, fps: int, device: str = ""):
    from ...videoenc import SoftwareH264

    if mode in ("hardware", "vaapi"):
        for codec, options in CANDIDATES:
            try:
                enc = HardwareH264(codec, options, w, h, fps)
                if _works(enc, w, h):
                    enc = HardwareH264(codec, options, w, h, fps)      # fresh: the test frames must not be seen
                    log.info("video encoder: %s (%dx%d @ %d fps)", codec, w, h, fps)
                    return enc
            except Exception as e:
                log.debug("%s unavailable: %s", codec, e)
        log.info("no usable hardware H.264 encoder; using software")
    log.info("video encoder: software x264 (%dx%d @ %d fps)", w, h, fps)
    return SoftwareH264(w, h, fps)
