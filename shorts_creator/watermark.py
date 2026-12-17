"""Low-opacity text watermark rendered with Pillow to a transparent 1080x1920 PNG (overlaid by ffmpeg).

A PNG (not ASS/drawtext) keeps any text Windows-safe: no filtergraph escaping of user text, emoji
and Hindi/Tamil etc. via per-character font fallback (bundled Poppins first, then system fonts).
Placement keeps clear of the caption band and the hook banner for both the normal and stream layouts.
"""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .utils import FONTS_DIR

W, H = 1080, 1920
POSITIONS = ("bottom-right", "bottom-left", "top-right", "top-left", "center", "diagonal")
SIZES = {"small": 34, "medium": 46, "large": 62}
MARGIN_X = 48

_WIN_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
FALLBACKS = [
    *(str(_WIN_FONTS / f) for f in ("seguiemj.ttf", "Nirmala.ttc", "Nirmala.ttf", "seguisym.ttf", "arialuni.ttf", "arial.ttf")),
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]


def size_px(size) -> int:
    if isinstance(size, (int, float)) or str(size).isdigit():
        return max(14, min(int(size), 160))
    return SIZES.get(str(size).lower(), SIZES["medium"])


def _cmap(path):
    try:
        from fontTools.ttLib import TTCollection, TTFont
        if str(path).lower().endswith(".ttc"):
            return set(TTCollection(str(path)).fonts[0].getBestCmap() or {})
        return set(TTFont(str(path), lazy=True).getBestCmap() or {})
    except Exception:
        return None


_CACHE: dict = {}


def _fonts():
    if "list" not in _CACHE:
        main = next((str(p) for p in (FONTS_DIR / "Poppins-ExtraBold.ttf", FONTS_DIR / "Poppins-Black.ttf") if p.exists()), None)
        cands = [main] + [p for p in FALLBACKS if Path(p).exists()]
        _CACHE["list"] = [(p, _cmap(p)) for p in cands if p]
    return _CACHE["list"]


def _font_for(ch):
    fonts = _fonts()
    for p, cmap in fonts:
        if cmap is None or ord(ch) in cmap:
            return p
    return fonts[0][0] if fonts else None


def _runs(text):
    runs = []
    for ch in text:
        f = _font_for(ch) if not ch.isspace() else _font_for("a")
        if runs and runs[-1][0] == f:
            runs[-1][1] += ch
        else:
            runs.append([f, ch])
    return runs


def _render_run(font_path, text, px):
    """RGBA image of one run, white text (emoji keep their colours), height normalised to px*1.4."""
    color_font = "emoji" in str(font_path).lower() or "seguiemj" in str(font_path).lower()
    try:
        f = ImageFont.truetype(font_path, px)
    except OSError:                 # bitmap colour fonts (Noto Color Emoji) only load at 109 px
        f = ImageFont.truetype(font_path, 109)
    l, t, r, b = f.getbbox(text)
    img = Image.new("RGBA", (max(1, r - l + 4), max(1, b - t + 4)), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((2 - l, 2 - t), text, font=f, fill=(255, 255, 255, 255), embedded_color=color_font)
    if f.size != px:                # rescale bitmap emoji to the text size
        s = px / f.size
        img = img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.LANCZOS)
    return img, color_font


def text_image(text: str, px: int) -> Image.Image:
    parts = [_render_run(f, t, px) for f, t in _runs(text) if f]
    if not parts:
        return Image.new("RGBA", (1, 1))
    h = max(p.height for p, _ in parts)
    out = Image.new("RGBA", (sum(p.width for p, _ in parts), h), (0, 0, 0, 0))
    x = 0
    for p, _ in parts:
        out.alpha_composite(p, (x, (h - p.height) // 2))
        x += p.width
    return out


def _with_shadow(img, opacity):
    pad = 8
    canvas = Image.new("RGBA", (img.width + pad * 2, img.height + pad * 2), (0, 0, 0, 0))
    a = img.getchannel("A")
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 255))
    shadow.putalpha(a.point(lambda v: int(v * 0.55)))
    canvas.alpha_composite(shadow, (pad + 2, pad + 3))
    canvas = canvas.filter(ImageFilter.GaussianBlur(2))
    canvas.alpha_composite(img, (pad, pad))
    alpha = canvas.getchannel("A").point(lambda v: int(v * opacity))
    canvas.putalpha(alpha)
    return canvas


def placement(position: str, w: int, h: int, layout: str = "normal"):
    """Top-left (x, y) for a w x h watermark, clear of captions and hook banner.
    normal: hook banner y~130-330, captions y~1150-1360.  stream: banner y~20-200, captions y~800-910."""
    stream = layout == "stream"
    top_y = 230 if stream else 360
    bottom_y = H - 150 - h
    centre_y = (1450 if stream else 960) - h // 2
    xs = {"left": MARGIN_X, "right": W - MARGIN_X - w, "center": (W - w) // 2}
    pos = position.lower()
    if pos == "center":
        return xs["center"], centre_y
    v, _, hz = pos.partition("-")
    return xs.get(hz, xs["right"]), (top_y if v == "top" else bottom_y)


def render(text: str, out_png: Path, opacity=0.25, position="bottom-right", size="medium",
           layout="normal") -> Path:
    position = position if position in POSITIONS else "bottom-right"
    px = size_px(size)
    opacity = max(0.02, min(float(opacity), 1.0))
    frame = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if position == "diagonal":
        tile = _with_shadow(text_image(text, px), opacity * 0.7)   # tiles add up visually
        big = Image.new("RGBA", (int(H * 1.6), int(H * 1.6)), (0, 0, 0, 0))
        sx, sy = tile.width + px * 3, tile.height + px * 4
        for j, y in enumerate(range(0, big.height, sy)):
            for x in range(-(j % 2) * sx // 2, big.width, sx):
                big.alpha_composite(tile, (max(0, x), y)) if x >= 0 else None
        big = big.rotate(30, resample=Image.BICUBIC)
        l, t = (big.width - W) // 2, (big.height - H) // 2
        frame = big.crop((l, t, l + W, t + H))
    else:
        img = _with_shadow(text_image(text, px), opacity)
        if img.width > W - 2 * MARGIN_X:              # very long text: shrink to fit
            s = (W - 2 * MARGIN_X) / img.width
            img = img.resize((int(img.width * s), max(1, int(img.height * s))), Image.LANCZOS)
        frame.alpha_composite(img, placement(position, img.width, img.height, layout))
    out_png = Path(out_png)
    tmp = out_png.with_name(out_png.stem + ".part.png")
    frame.save(tmp)
    os.replace(tmp, out_png)
    return out_png
