"""Synthetic desktop screenshots with ground-truth target boxes (for the grounding benchmark)."""
from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = Path(__file__).resolve().parents[2] / "opendive" / "data" / "fonts"


def _font(size, weight="Medium"):
    try:
        return ImageFont.truetype(str(FONT_DIR / f"Inter-{weight}.ttf"), size)
    except Exception:
        return ImageFont.load_default()


@dataclass
class Target:
    kind: str
    label: str
    box: tuple[int, int, int, int]      # x, y, w, h (screen px)

    def contains(self, x, y) -> bool:
        bx, by, bw, bh = self.box
        return bx <= x < bx + bw and by <= y < by + bh


THEMES = {
    "light": dict(bg=(246, 246, 248), panel=(255, 255, 255), bar=(236, 237, 240), text=(30, 30, 34), muted=(110, 110, 118),
                  btn=(255, 255, 255), btn_border=(196, 196, 204), primary=(10, 132, 255), flat=(238, 238, 241)),
    "dark": dict(bg=(28, 28, 31), panel=(38, 38, 42), bar=(48, 48, 52), text=(236, 236, 240), muted=(150, 150, 158),
                 btn=(58, 58, 63), btn_border=(80, 80, 88), primary=(10, 132, 255), flat=(44, 44, 48)),
}


def make_ui(seed: int = 0, theme: str = "light", w: int = 1280, h: int = 800):
    """Return (rgb uint8 HxWx3, [Target]) for a random but realistic app layout."""
    rnd = random.Random(seed)
    T = THEMES[theme]
    im = Image.new("RGB", (w, h), T["bg"])
    d = ImageDraw.Draw(im)
    targets: list[Target] = []
    f13, f12, f15 = _font(13), _font(12), _font(15, "SemiBold")
    # title/tool bar with icon buttons
    d.rectangle([0, 0, w, 44], fill=T["bar"])
    x = 12
    for i in range(rnd.randint(5, 9)):
        s = rnd.choice([24, 28, 32])
        y = (44 - s) // 2
        d.rounded_rectangle([x, y, x + s, y + s], radius=6, outline=T["btn_border"], width=1, fill=T["btn"])
        glyph = rnd.choice(["sq", "tri", "dot", "bars"])
        cx, cy = x + s // 2, y + s // 2
        if glyph == "sq":
            d.rectangle([cx - 5, cy - 5, cx + 5, cy + 5], outline=T["text"], width=2)
        elif glyph == "tri":
            d.polygon([(cx - 5, cy - 6), (cx + 6, cy), (cx - 5, cy + 6)], fill=T["text"])
        elif glyph == "dot":
            d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=T["text"])
        else:
            for k in (-4, 0, 4):
                d.line([cx - 6, cy + k, cx + 6, cy + k], fill=T["text"], width=2)
        targets.append(Target("icon", f"icon{i}", (x, y, s + 1, s + 1)))
        x += s + rnd.choice([4, 6, 8, 12])
    # menu row (text items)
    y = 56
    x = 16
    for label in rnd.sample(["File", "Edit", "View", "Insert", "Format", "Tools", "Help", "Window"], 6):
        tw = int(d.textlength(label, font=f13))
        d.text((x, y), label, fill=T["text"], font=f13)
        targets.append(Target("menu", label, (x - 6, y - 4, tw + 12, 24)))
        x += tw + rnd.choice([18, 22, 26])
    # panel with form fields, checkboxes, links
    px0, py0 = 40, 100
    d.rounded_rectangle([px0, py0, w - 40, h - 40], radius=10, fill=T["panel"])
    y = py0 + 24
    for i in range(rnd.randint(3, 5)):
        label = rnd.choice(["Name", "Email", "Server", "Port", "Folder", "Username", "Search"]) + f" {i}"
        d.text((px0 + 24, y + 6), label, fill=T["muted"], font=f13)
        fx = px0 + 160
        fw = rnd.randint(220, 380)
        d.rounded_rectangle([fx, y, fx + fw, y + 30], radius=6, outline=T["btn_border"], width=1, fill=T["btn"])
        targets.append(Target("field", label, (fx, y, fw + 1, 31)))
        # checkbox to the right
        cx = fx + fw + 30
        d.rounded_rectangle([cx, y + 7, cx + 16, y + 23], radius=3, outline=T["btn_border"], width=2, fill=T["btn"])
        targets.append(Target("check", f"check{i}", (cx, y + 7, 17, 17)))
        d.text((cx + 24, y + 7), "Remember", fill=T["text"], font=f12)
        y += 48
    # link-style text targets
    for i in range(3):
        label = rnd.choice(["Learn more", "Privacy policy", "Forgot password?", "Advanced settings", "Show details"])
        tw = int(d.textlength(label, font=f13))
        lx = px0 + 24 + i * 220
        d.text((lx, y + 10), label, fill=T["primary"], font=f13)
        targets.append(Target("link", label, (lx - 2, y + 6, tw + 4, 22)))
    y += 60
    # list rows (wide targets)
    for i in range(4):
        d.rectangle([px0 + 16, y, w - 56, y + 34], fill=T["panel"])
        d.text((px0 + 28, y + 9), f"Document {i + 1}.txt", fill=T["text"], font=f13)
        d.line([px0 + 16, y + 34, w - 56, y + 34], fill=T["bar"], width=1)
        targets.append(Target("row", f"row{i}", (px0 + 16, y, w - 56 - px0 - 16, 34)))
        y += 35
    # buttons bottom-right: outlined, primary, and a nearly invisible FLAT button (hard for detectors)
    by = h - 96
    bx = w - 480
    flat = (bx, by, 110, 32)
    d.rounded_rectangle([bx, by, bx + 110, by + 32], radius=7, fill=T["flat"])
    d.text((bx + 30, by + 8), "Options", fill=T["muted"], font=f13)
    targets.append(Target("flat", "Options", flat))
    bx += 110 + 12
    d.rounded_rectangle([bx, by, bx + 100, by + 32], radius=7, outline=T["btn_border"], width=1, fill=T["btn"])
    d.text((bx + 26, by + 8), "Cancel", fill=T["text"], font=f13)
    targets.append(Target("button", "Cancel", (bx, by, 101, 33)))
    bx += 100 + 10
    d.rounded_rectangle([bx, by, bx + 110, by + 32], radius=7, fill=T["primary"])
    d.text((bx + 38, by + 8), "Save", fill=(255, 255, 255), font=f15)
    targets.append(Target("button", "Save", (bx, by, 111, 33)))
    return np.asarray(im), targets
