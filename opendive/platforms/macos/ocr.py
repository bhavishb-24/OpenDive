"""On-device text recognition with Apple's Vision framework (the tesseract counterpart, nothing to install)."""
from __future__ import annotations

import numpy as np

from .frameworks import load_frameworks


def available() -> bool:
    try:
        import Vision  # noqa: F401
        return True
    except ImportError:
        return False


def rgb_to_cgimage(rgb: np.ndarray):
    import Quartz

    h, w = rgb.shape[:2]
    rgba = np.full((h, w, 4), 255, np.uint8)
    rgba[:, :, :3] = rgb
    data = rgba.tobytes()
    prov = Quartz.CGDataProviderCreateWithCFData(data)
    return Quartz.CGImageCreate(w, h, 8, 32, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
                                Quartz.kCGImageAlphaNoneSkipLast, prov, None, False, Quartz.kCGRenderingIntentDefault)


def detect_text(rgb: np.ndarray, min_conf: float = 0.3) -> list[tuple[int, int, int, int, str]]:
    """[(x, y, w, h, text)] in image pixels, one entry per line of text."""
    load_frameworks()
    import objc
    import Vision

    H, W = rgb.shape[:2]
    out = []
    with objc.autorelease_pool():
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(False)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(rgb_to_cgimage(rgb), None)
        ok, err = handler.performRequests_error_([req], None)
        if not ok:
            raise RuntimeError(f"text recognition failed: {err}")
        for obs in req.results() or []:
            best = obs.topCandidates_(1)
            if not best or best[0].confidence() < min_conf:
                continue
            b = obs.boundingBox()                          # normalised, origin bottom-left
            x, y = b.origin.x * W, (1 - b.origin.y - b.size.height) * H
            out.append((int(x), int(y), max(1, int(round(b.size.width * W))), max(1, int(round(b.size.height * H))),
                        str(best[0].string())))
    return out
