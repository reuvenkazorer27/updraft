"""Drawing: preview markers, element tags, encoding for the conversation."""
from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = Path(__file__).resolve().parent / "assets" / "NotoSansHebrew.ttf"

SKY = (10, 16, 48)
SIGNAL = (255, 214, 10)      # parachute yellow: normal actions
DANGER = (255, 61, 104)      # irreversible
ICE = (90, 200, 255)         # guide markers / elements
WHITE = (255, 255, 255)


@lru_cache(maxsize=8)
def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), size)


def visual(text: str) -> str:
    """Unicode bidi so Hebrew (and mixed Hebrew/English) draws correctly in PIL."""
    if not any("\u0590" <= c <= "\u05ff" for c in text):
        return text
    from bidi import get_display

    return get_display(text)


def downscale(img: Image.Image, max_side: int = 1280) -> tuple[Image.Image, float]:
    """Return (image, scale) where screen_px = image_px * scale."""
    w, h = img.size
    longest = max(w, h)
    if longest <= max_side:
        return img, 1.0
    k = max_side / longest
    small = img.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
    return small, w / small.size[0]


def encode(img: Image.Image) -> tuple[bytes, str]:
    """PNG when it is small enough (crisp UI text), else high-quality JPEG."""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG", optimize=False, compress_level=6)
    data = buf.getvalue()
    if len(data) <= 900_000:
        return data, "png"
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85, optimize=True)
    return buf.getvalue(), "jpeg"


def _chip(d: ImageDraw.ImageDraw, x: int, y: int, text: str, fg, bg, size: int) -> tuple[int, int, int, int]:
    f = font(size)
    t = visual(text)
    w = d.textlength(t, font=f)
    pad = size // 2
    box = (x, y, x + int(w) + 2 * pad, y + int(size * 1.45))
    d.rounded_rectangle((box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2), radius=size, fill=SKY + (200,))
    d.rounded_rectangle(box, radius=size, fill=bg)
    d.text((x + pad, y + size * 0.12), t, font=f, fill=fg)
    return box


def _badge(d: ImageDraw.ImageDraw, x: int, y: int, n: str, color, r: int) -> None:
    d.ellipse((x - r - 3, y - r - 3, x + r + 3, y + r + 3), fill=WHITE)
    d.ellipse((x - r, y - r, x + r, y + r), fill=color)
    f = font(int(r * 1.35))
    tw = d.textlength(n, font=f)
    d.text((x - tw / 2, y - r * 1.02), n, font=f, fill=SKY)


def draw_marker(img: Image.Image, x: int, y: int, kind: str = "circle", label: str | None = None,
                number: str | None = None, color=SIGNAL, to: tuple[int, int] | None = None) -> None:
    """Draw in place on a full-resolution frame. Sizes scale with the image so
    they stay readable after the 1280 px downscale."""
    d = ImageDraw.Draw(img, "RGBA")
    s = max(12, min(img.size) // 55)  # base unit
    ring = int(s * 1.8)
    lw = max(3, s // 3)
    if kind == "crosshair":
        L = ring * 2
        for c, w in ((SKY, lw + 4), (color, lw)):
            d.line((x - L, y, x + L, y), fill=c, width=w)
            d.line((x, y - L, x, y + L), fill=c, width=w)
    elif kind == "arrow":
        sx, sy = x - ring * 4, y - ring * 4
        for c, w in ((SKY, lw + 5), (color, lw + 1)):
            d.line((sx, sy, x - s, y - s), fill=c, width=w)
        d.polygon([(x, y), (x - ring * 1.2, y - ring * 0.35), (x - ring * 0.35, y - ring * 1.2)], fill=color, outline=SKY)
    elif kind == "box":
        for c, w in ((SKY, lw + 4), (color, lw)):
            d.rectangle((x - ring * 2, y - ring, x + ring * 2, y + ring), outline=c, width=w)
    else:
        d.ellipse((x - ring * 1.7, y - ring * 1.7, x + ring * 1.7, y + ring * 1.7), fill=color + (55,))
        d.ellipse((x - ring - 3, y - ring - 3, x + ring + 3, y + ring + 3), outline=SKY, width=lw + 6)
        d.ellipse((x - ring, y - ring, x + ring, y + ring), outline=color, width=lw)
        d.ellipse((x - lw, y - lw, x + lw, y + lw), fill=color, outline=SKY, width=2)
    if to is not None:
        tx, ty = to
        for c, w in ((SKY, lw + 4), (color, lw)):
            d.line((x, y, tx, ty), fill=c, width=w)
        d.ellipse((tx - ring // 2, ty - ring // 2, tx + ring // 2, ty + ring // 2), outline=color, width=lw)
    if number:
        _badge(d, x + int(ring * 1.25), y - int(ring * 1.25), number, color, max(11, int(s * 0.95)))
    if label:
        _chip(d, x + int(ring * 1.6), y + s // 2, label, SKY, color + (245,), max(15, int(s * 0.95)))


def draw_text_banner(img: Image.Image, text: str, color=SIGNAL) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    s = max(18, min(img.size) // 40)
    _chip(d, s, img.size[1] - int(s * 2.6), text, SKY, color + (245,), s)


def draw_elements(img: Image.Image, elements, origin: tuple[int, int]) -> None:
    """Set-of-marks: numbered boxes over UI Automation elements."""
    d = ImageDraw.Draw(img, "RGBA")
    ox, oy = origin
    s = max(17, min(img.size) // 46)
    f = font(s)
    for e in elements:
        l, t, r, b = e.rect
        l, t, r, b = l - ox, t - oy, r - ox, b - oy
        col = ICE if e.enabled else (150, 160, 190)
        d.rectangle((l, t, r, b), outline=col + (230,), width=3)
        tag = e.id
        tw = d.textlength(tag, font=f)
        h = int(s * 1.35)
        tx, ty = max(0, l), (t - h if t - h >= 0 else t)
        d.rectangle((tx, ty, tx + tw + 12, ty + h), fill=col + (245,), outline=SKY, width=1)
        d.text((tx + 6, ty + s * 0.08), tag, font=f, fill=SKY)
