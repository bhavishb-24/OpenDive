"""`opendive doctor --cpu`: measure CPU use over ~10 s (v0.3).

* If OpenDive is running, samples that process (and its threads) from /proc for N seconds.
* Otherwise runs a self-test of the screen-video pipeline (capture -> resize/convert -> H.264) the way v0.2 did it
  and the way v0.3 does it, and reports both, plus which encoder (VAAPI / software) is used.
CPU % is of ONE core (100% = one core busy), like `top`.
"""
from __future__ import annotations

import os
import subprocess
import time

import numpy as np


def _ticks(pid: int) -> int:
    with open(f"/proc/{pid}/stat") as fh:
        parts = fh.read().rsplit(")", 1)[1].split()
    return int(parts[11]) + int(parts[12])           # utime + stime


def proc_cpu_percent(pid: int, seconds: float = 10.0) -> float:
    hz = os.sysconf("SC_CLK_TCK")
    t0, c0 = time.monotonic(), _ticks(pid)
    time.sleep(seconds)
    t1, c1 = time.monotonic(), _ticks(pid)
    return (c1 - c0) / hz / max(1e-6, t1 - t0) * 100.0


def self_cpu_seconds() -> float:
    t = os.times()
    return t.user + t.system


def find_running() -> list[int]:
    me = os.getpid()
    try:
        out = subprocess.run(["pgrep", "-f", r"python.* -m opendive( |$)"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        return []
    pids = []
    for p in out.split():
        if int(p) == me:
            continue
        try:
            cmd = open(f"/proc/{p}/cmdline").read().replace("\0", " ")
        except OSError:
            continue
        if "doctor" not in cmd and "settings" not in cmd and "preview" not in cmd:
            pids.append(int(p))
    return pids


def synthetic_screen(w: int = 1366, h: int = 768, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 4), 236, np.uint8)
    for _ in range(40):
        x, y = int(rng.integers(0, w - 200)), int(rng.integers(0, h - 60))
        img[y:y + int(rng.integers(10, 60)), x:x + int(rng.integers(40, 200)), :3] = rng.integers(0, 255, 3)
    img[:, :, 3] = 255
    return img


def bench_pipeline(mode: str, seconds: float = 5.0, w: int = 1366, h: int = 768, change_every: int = 3) -> dict:
    """Encode a mostly static screen (a region changes every `change_every` frames) for `seconds`.

    mode 'v02': PIL LANCZOS to 1280 px + aiortc's libx264 settings at 8 fps, every frame.
    mode 'v03': cv2 INTER_AREA + I420 to 1024 px, our encoder (VAAPI if available, else x264 ultrafast)
                at 5 fps, unchanged frames re-sent only every 0.5 s."""
    import fractions

    import av

    from . import videoenc
    from .capture import resize_rgb

    base = synthetic_screen(w, h)
    frames, encoded = 0, 0
    cpu0, t0 = self_cpu_seconds(), time.monotonic()
    enc_name = ""
    if mode == "v02":
        fps, mw = 8, 1280
        ow, oh = videoenc.target_size(w, h, mw)
        c = av.CodecContext.create("libx264", "w")
        c.width, c.height, c.pix_fmt, c.bit_rate = ow, oh, "yuv420p", 1_000_000
        c.framerate = fractions.Fraction(30, 1)
        c.time_base = fractions.Fraction(1, 30)
        c.options = {"level": "31", "tune": "zerolatency"}
        c.profile = "Baseline"
        enc_name = "libx264 (aiortc defaults)"
    else:
        fps, mw = 5, 1024
        ow, oh = videoenc.target_size(w, h, mw)
        enc = videoenc.make_encoder("auto", ow, oh, fps)
        enc_name = enc.name
        if enc.name == "software":
            fps, mw = 4, 960
            ow, oh = videoenc.target_size(w, h, mw)
            enc = videoenc.SoftwareH264(ow, oh, fps)
    last_sent = -1e9
    i = 0
    while time.monotonic() - t0 < seconds:
        tick = time.monotonic()
        changed = (i % change_every == 0)
        if changed:
            base[100:160, 100 + (i % 50):400 + (i % 50), :3] = (i * 7) % 255
        if mode == "v02":
            rgb = resize_rgb(base[:, :, 2::-1], ow, oh)
            vf = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb), format="rgb24")
            vf.pts = i
            for _ in c.encode(vf):
                encoded += 1
            frames += 1
        else:
            if changed or tick - last_sent >= 0.5:
                yuv = videoenc.bgra_to_i420(base, ow, oh)
                encoded += len(enc.encode(yuv, i * 3000, i == 0))
                frames += 1
                last_sent = tick
        i += 1
        dt = 1.0 / fps - (time.monotonic() - tick)
        if dt > 0:
            time.sleep(dt)
    el = time.monotonic() - t0
    cpu = (self_cpu_seconds() - cpu0) / el * 100.0
    if mode != "v02":
        enc.close()
    return {"mode": mode, "encoder": enc_name, "cpu_percent": round(cpu, 1), "frames_encoded": frames,
            "seconds": round(el, 1), "size": f"{ow}x{oh}", "fps": fps}


def cpu_report(seconds: float = 10.0, out=print) -> int:
    pids = find_running()
    if pids:
        for pid in pids:
            out(f"OpenDive process {pid}: measuring for {seconds:.0f} s ...")
            pct = proc_cpu_percent(pid, seconds)
            ncpu = os.cpu_count() or 1
            out(f"  CPU: {pct:.1f}% of one core ({pct / ncpu:.1f}% of all {ncpu} cores)")
            out("  tip: idle should be well under 15% with video paused; 'video_encoder', 'overlay_idle_animation',"
                " 'video_fps' in config.toml trade looks for CPU")
        return 0
    out("OpenDive is not running: measuring the screen-video pipeline instead (v0.2 vs v0.3), "
        f"{seconds / 2:.0f} s each ...")
    for mode in ("v02", "v03"):
        r = bench_pipeline(mode, seconds / 2)
        out(f"  {mode}: {r['cpu_percent']:5.1f}% of one core  ({r['encoder']}, {r['size']} @ {r['fps']} fps, "
            f"{r['frames_encoded']} frames encoded)")
    out("  (start `opendive` in another terminal and run `opendive doctor --cpu` again to measure the real app)")
    return 0
