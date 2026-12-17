"""Retention tricks: a progress bar along the bottom and a 'Follow for Part 2 👉' end card.

Only N randomly chosen shorts get them (the others get neither); which ones is saved in clips.json.
"""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

END_CARD_TEXT = "Follow for Part 2 👉"
BAR_H = 14
END_SECONDS = 2.0


def render_end_card(out_png: Path, text: str = END_CARD_TEXT) -> Path:
    """Rounded yellow pill with bold text (emoji via the watermark font fallback), transparent 1080 wide."""
    from .watermark import text_image
    txt = text_image(text, 74)
    # recolour the white text to near-black for the yellow pill, keep emoji colours
    px = txt.load()
    for y in range(txt.height):
        for x in range(txt.width):
            r, g, b, a = px[x, y]
            if a and r > 200 and g > 200 and b > 200 and abs(r - g) < 25 and abs(g - b) < 25:
                px[x, y] = (18, 18, 18, a)
    pad_x, pad_y = 56, 30
    bw, bh = txt.width + 2 * pad_x, txt.height + 2 * pad_y
    W, H = 1080, bh + 60
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    x0, y0 = (W - bw) // 2, 20
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x0 + 6, y0 + 10, x0 + bw + 6, y0 + bh + 10), bh // 2, fill=(0, 0, 0, 150))
    img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(10)))
    ImageDraw.Draw(img).rounded_rectangle((x0, y0, x0 + bw, y0 + bh), bh // 2, fill=(255, 212, 0, 255))
    img.alpha_composite(txt, (x0 + pad_x, y0 + pad_y))
    out_png = Path(out_png)
    tmp = out_png.with_name(out_png.stem + ".part.png")
    img.save(tmp)
    os.replace(tmp, out_png)
    return out_png


def progress_graph(last: str, dur: float, out: str = "pbar", color: str = "0xFFD400") -> str:
    """Bar grows left->right over the clip at the very bottom (dark track behind it)."""
    return (f"color=c={color}:s=1080x{BAR_H}:r=30:d={dur:.3f}[pbc];"
            f"[{last}]drawbox=x=0:y=ih-{BAR_H}:w=iw:h={BAR_H}:color=black@0.45:t=fill[pbt];"
            f"[pbt][pbc]overlay=x='-w+w*t/{max(dur, 0.1):.3f}':y=H-{BAR_H}:eval=frame:eof_action=pass[{out}];")


def end_card_graph(idx: int, last: str, dur: float, y: int = 1380, out: str = "endc") -> str:
    st = max(0.0, dur - END_SECONDS)
    return (f"[{idx}:v]format=rgba,fade=t=in:st=0:d=0.25:alpha=1,setpts=PTS-STARTPTS+{st:.3f}/TB[ec];"
            f"[{last}][ec]overlay=x=0:y='{y}+60*max(0,1-(t-{st:.3f})/0.25)':eval=frame:eof_action=pass:"
            f"enable='gte(t,{st:.3f})'[{out}];")
