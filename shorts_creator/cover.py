"""Cover frame (thumbnail) for each short: the best face frame + big bold hook text -> short_NN_cover.jpg.

Frame score = sharpness (Laplacian variance of the face) x face size x eyes-open estimate (contrast in
small patches around YuNet's eye landmarks; closed eyes / blinks look flat). Without a face it falls
back to the sharpest frame. The chosen frame is cut to 9:16 around the face at full resolution.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np

from .utils import FONTS_DIR, ffmpeg_bin, popen_kwargs

W, H = 1080, 1920


def _score_frame(img, det):
    import cv2
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharp_all = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    faces = None
    if det is not None:
        det.setInputSize((img.shape[1], img.shape[0]))
        _, faces = det.detect(img)
    if faces is None or len(faces) == 0:
        return 0.15 * min(sharp_all / 400.0, 1.0), None
    f = max(faces, key=lambda r: r[2] * r[3])
    x, y, w, h = [int(v) for v in f[:4]]
    x0, y0 = max(x, 0), max(y, 0)
    face = gray[y0:y0 + max(h, 1), x0:x0 + max(w, 1)]
    if face.size < 100:
        return 0.1, None
    sharp = min(float(cv2.Laplacian(face, cv2.CV_64F).var()) / 300.0, 1.0)
    size = min((w * h) / (img.shape[0] * img.shape[1]) / 0.06, 1.0)
    eyes = []
    r = max(3, int(w * 0.07))
    fstd = float(face.std()) + 1e-6
    for ex, ey in ((f[4], f[5]), (f[6], f[7])):
        ex, ey = int(ex), int(ey)
        patch = gray[max(ey - r, 0):ey + r, max(ex - r, 0):ex + r]
        if patch.size:
            eyes.append(min(float(patch.std()) / fstd, 1.5) / 1.5)
    eye_open = float(np.mean(eyes)) if eyes else 0.5
    score = (0.45 * sharp + 0.3 * size + 0.25 * eye_open) * (0.6 + 0.4 * float(f[-1]))
    cx = (x + w / 2) / img.shape[1]
    return score, {"cx": cx, "cy": (y + h / 2) / img.shape[0], "sharp": round(sharp, 3), "size": round(size, 3),
                   "eyes": round(eye_open, 3)}


def best_frame(video, start: float, end: float, width: int, height: int, n: int = 14):
    """(time, info) of the best frame between start and end (info has cx/cy or None)."""
    from .crop import _yunet_path, iter_frames, make_detector
    dur = max(end - start, 0.5)
    fps = max(n / dur, 0.2)
    det = None
    model = _yunet_path()
    if model:
        try:
            det = make_detector(model, (640, 360), score=0.6)
        except Exception:
            det = None
    best = (-1.0, start + dur / 3, None)
    for i, fr in enumerate(iter_frames(video, start, dur, width, height, fps)):
        t = start + i / fps
        if t < start + 0.3 or t > end - 0.2:
            continue
        sc, info = _score_frame(fr, det)
        if sc > best[0]:
            best = (sc, t, info)
    return best[1], best[2], best[0]


def _font(px, text):
    from PIL import ImageFont
    from .subtitles import script_font
    sf = script_font(text)
    name = {"Noto Sans Malayalam": "NotoSansMalayalam-Bold.ttf", "Noto Sans Devanagari": "NotoSansDevanagari-Bold.ttf"}.get(sf, "Poppins-Black.ttf")
    return ImageFont.truetype(str(FONTS_DIR / name), px)


def draw_hook(img, text: str, color=(255, 214, 0)):
    """Big bold hook text (max 3 lines) on the top part of a 1080x1920 PIL image."""
    from PIL import Image, ImageDraw
    from .subtitles import script_font
    text = " ".join((text or "").split())
    if not text:
        return img
    upper = script_font(text) is None
    if upper:
        text = text.upper()
    px = 118
    while True:
        font = _font(px, text)
        lines, cur = [], ""
        for w in text.split():
            trial = (cur + " " + w).strip()
            if font.getlength(trial) <= W - 120 or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) <= 3 or px <= 64:
            break
        px -= 8
    asc, desc = font.getmetrics()
    lh = int((asc + desc) * 1.0)
    top = 210
    shade = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for yy in range(0, top + lh * len(lines) + 160):
        a = int(170 * max(0.0, 1 - yy / (top + lh * len(lines) + 160)))
        sd.line([(0, yy), (W, yy)], fill=(0, 0, 0, a))
    img = Image.alpha_composite(img.convert("RGBA"), shade)
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        lw = font.getlength(line)
        fill = color if i % 2 == 0 else (255, 255, 255)
        d.text(((W - lw) / 2, top + i * lh), line, font=font, fill=fill, stroke_width=max(6, px // 12),
               stroke_fill=(0, 0, 0))
    return img


def make_cover(video, start: float, end: float, width: int, height: int, hook_text: str, out_jpg: Path,
               content=None) -> dict:
    """Write out_jpg; returns {time, face, score}."""
    from PIL import Image
    from .crop import crop_size
    t, info, sc = best_frame(video, start, end, width, height)
    top, ch_full = (content if content else (0, height))
    cw, ch = crop_size(width, ch_full)
    cx = (info["cx"] if info else 0.5) * width
    x = int(min(max(cx - cw / 2, 0), width - cw)) // 2 * 2
    y = int(top) // 2 * 2
    out_jpg = Path(out_jpg)
    tmp_png = out_jpg.with_name(out_jpg.stem + ".frame.png")
    cmd = [ffmpeg_bin(), "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(Path(video).resolve()), "-frames:v", "1",
           "-vf", f"crop={cw}:{ch}:{x}:{y},scale={W}:{H}:flags=lanczos", str(tmp_png)]
    subprocess.run(cmd, check=True, **popen_kwargs())
    img = Image.open(tmp_png).convert("RGB")
    img = draw_hook(img, hook_text).convert("RGB")
    tmp = out_jpg.with_name(out_jpg.stem + ".part.jpg")
    img.save(tmp, "JPEG", quality=90)
    os.replace(tmp, out_jpg)
    try:
        tmp_png.unlink()
    except OSError:
        pass
    return {"time": round(t, 2), "face": bool(info), "score": round(float(sc), 3)}
