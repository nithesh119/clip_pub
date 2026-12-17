"""Vertical (9:16) framing: center crop, face-tracking crop, or blurred-background fit."""
from __future__ import annotations

import os
import subprocess
import urllib.request

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
from pathlib import Path

import numpy as np

from .utils import MODELS_DIR, ffmpeg_bin, popen_kwargs

YUNET_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
OUT_W, OUT_H = 1080, 1920


def _yunet_path() -> Path | None:
    p = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
    if not p.exists():
        try:
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(YUNET_URL, p)
        except Exception:
            return None
    return p


def make_detector(model: Path, size, score=0.7):
    """YuNet loaded from bytes: OpenCV's path-based loaders choke on non-ASCII Windows paths."""
    import cv2
    buf = np.fromfile(str(model), dtype=np.uint8)
    try:
        return cv2.FaceDetectorYN.create("onnx", buf, np.array([], np.uint8), size, score, 0.3, 50)
    except Exception:  # older OpenCV without the buffer overload
        return cv2.FaceDetectorYN.create(str(model), "", size, score, 0.3, 50)


def iter_frames(video, start, dur, w, h, fps, det_w=640):
    """Decode frames through ffmpeg (handles any codec, AV1 included, and any path on any OS)."""
    dh = int(round(h * det_w / w / 2) * 2)
    cmd = [ffmpeg_bin(), "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(video),
           "-vf", f"fps={fps},scale={det_w}:{dh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    from . import jobctl
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **popen_kwargs(),
                         **jobctl.popen_group_kwargs())
    size = det_w * dh * 3
    tok = jobctl.current()
    if tok:
        tok.add(p)
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(dh, det_w, 3)
    finally:
        p.stdout.close()
        if p.poll() is None:
            p.kill()
        p.wait()
        if tok:
            tok.discard(p)
    if tok:
        tok.check()


def crop_size(w, h):
    """Largest 9:16 window inside a w x h frame."""
    if w / h > 9 / 16:
        cw, ch = int(h * 9 / 16) // 2 * 2, h // 2 * 2
    else:
        cw, ch = w // 2 * 2, int(w * 16 / 9) // 2 * 2
    return cw, ch


def face_track(video: str, start: float, end: float, w: int, h: int, sample_fps: float = 2.0,
               content_h: int | None = None):
    """Return list of (t_rel, x_offset) keyframes for a piecewise-constant crop, or None."""
    model = _yunet_path()
    if model is None:
        return None
    cw, ch = crop_size(w, content_h or h)
    if cw >= w:  # nothing to pan horizontally
        return None
    scale = 640 / w
    det = None
    times = np.arange(start, end, 1 / sample_fps)
    centers = []
    for frame in iter_frames(video, start, end - start, w, h, sample_fps):
        if det is None:
            det = make_detector(model, (frame.shape[1], frame.shape[0]), 0.7)
        _, faces = det.detect(frame)
        if faces is None or len(faces) == 0:
            centers.append(None)
            continue
        # biggest face wins (usually the active / closest speaker)
        f = max(faces, key=lambda f: f[2] * f[3])
        centers.append((f[0] + f[2] / 2) / scale)
    n = min(len(times), len(centers))
    times, centers = times[:n], centers[:n]
    if not centers:
        return None
    found = [c for c in centers if c is not None]
    if len(found) < max(2, 0.25 * len(centers)):
        return None
    # fill gaps with last known value, then median-smooth
    filled, last = [], found[0]
    for c in centers:
        last = c if c is not None else last
        filled.append(last)
    arr = np.array(filled)
    k = 5
    padded = np.pad(arr, (k // 2, k // 2), mode="edge")
    smooth = np.array([np.median(padded[i:i + k]) for i in range(len(arr))])
    # "virtual camera operator": hold the shot, re-frame only on a sustained move
    dead = 0.10 * w
    hold = int(1.0 * sample_fps)
    keys = [(0.0, smooth[0])]
    cur, pending = smooth[0], 0
    for i, x in enumerate(smooth):
        if abs(x - cur) > dead:
            pending += 1
            if pending >= hold:
                cur = float(np.median(smooth[i - hold + 1:i + 1]))
                keys.append((max(times[i - hold + 1] - start, 0.0), cur))
                pending = 0
        else:
            pending = 0
    return [(t, int(np.clip(x - cw / 2, 0, w - cw))) for t, x in keys]


def build_filter(mode: str, w: int, h: int, keys=None, content=None, center_x=None) -> str:
    """ffmpeg filter chain producing a 1080x1920 [v] from [0:v] (subtitles appended later)."""
    top = 0
    if content:  # letterboxed source: drop the black bars first
        top, h = content
    cw, ch = crop_size(w, h)
    y = top + (h - ch) // 2
    src = f"[0:v]crop={w}:{h}:0:{top}," if content else "[0:v]"
    if mode == "blur":
        return (f"{src}split[a][b];[a]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,"
                f"crop={OUT_W}:{OUT_H},gblur=sigma=40,eq=brightness=-0.08[bg];"
                f"[b]scale={OUT_W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    if mode == "face" and keys:
        # nested if: x for segment i holds until keys[i+1].t
        expr = str(keys[-1][1])
        for i in range(len(keys) - 2, -1, -1):
            expr = f"if(lt(t\\,{keys[i + 1][0]:.2f})\\,{keys[i][1]}\\,{expr})"
        x = expr
    else:
        x = str(int(center_x) if center_x is not None else (w - cw) // 2)
    return f"[0:v]crop={cw}:{ch}:{x}:{y},scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1"
