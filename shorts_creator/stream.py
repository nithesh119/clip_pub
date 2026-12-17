"""Stream / facecam layout: facecam on top, gameplay below (1080x1920).

Facecam detection (no ML beyond the YuNet face detector):
  1. Sample ~1 frame/s of the clip at 640 px.
  2. Find a face that stays in (almost) the same place in most frames and is small relative to
     the frame. Gameplay characters move and come and go; the streamer's face does not.
  3. A facecam is an inset rectangle, so its border is a straight edge that exists in every frame
     at the same pixel position. We take a LOW PERCENTILE over time of the edge strength: moving
     content edges vanish, the static rectangle border (and static overlays) survive.
  4. From the face, search outward for the strongest persistent vertical edge on the left/right and
     horizontal edge above/below. It needs at least one inner vertical and one inner horizontal
     border (a cam in a corner touches two frame edges; a cam mid-left touches one).
Gameplay crop: a 1080x1152 (0.9375:1) window over the content area that avoids the facecam and
maximises *moving* detail (temporal-mean gradient minus static gradient), so flat dark backgrounds,
HUDs and chat overlays don't win.
"""
from __future__ import annotations

import numpy as np

from .crop import _yunet_path, iter_frames, make_detector

DET_W = 640
OUT_W, OUT_H = 1080, 1920
CAM_H = 768                      # top 40%
GAME_H = OUT_H - CAM_H           # bottom 60%


def _sample(video, start, end, w, h, max_frames=48):
    dur = max(end - start, 1.0)
    fps = min(1.0, max_frames / dur)
    frames = list(iter_frames(video, start, dur, w, h, round(fps, 3), DET_W))
    return frames[:max_frames]


def _faces(frames):
    model = _yunet_path()
    if model is None or not frames:
        return []
    det = make_detector(model, (frames[0].shape[1], frames[0].shape[0]), 0.6)
    out = []
    for i, f in enumerate(frames):
        _, faces = det.detect(f)
        for x, y, fw, fh in ([] if faces is None else [r[:4] for r in faces]):
            if fw > 6:
                out.append((i, x + fw / 2, y + fh / 2, fw, fh))
    return out


def _stable_face(dets, n_frames, W):
    """Largest cluster of detections at a fixed position. Returns (cx, cy, fw, fh, presence) or None."""
    best = None
    for _, cx, cy, fw, fh in dets:
        near = [d for d in dets if abs(d[1] - cx) < 1.3 * fw and abs(d[2] - cy) < 1.0 * fh
                and 0.5 < d[3] / fw < 2.0]
        frames = {d[0] for d in near}
        if best is None or len(frames) > best[0]:
            best = (len(frames), near)
    if not best:
        return None
    pres = best[0] / max(n_frames, 1)
    arr = np.array([d[1:] for d in best[1]])
    cx, cy, fw, fh = np.median(arr, axis=0)
    if pres < 0.4 or fw > 0.22 * W:
        return None
    if arr[:, 0].std() > 0.6 * fw or arr[:, 1].std() > 0.5 * fh:
        return None
    return float(cx), float(cy), float(fw), float(fh), pres


def _edge_maps(frames, top=0, bottom=None):
    g = np.stack([f.mean(axis=2) for f in frames]).astype(np.float32)
    gx = np.abs(np.diff(g, axis=2))
    gy = np.abs(np.diff(g, axis=1))
    # persistent = present in >= 75% of frames at the same pixel
    px = np.percentile(gx, 25, axis=0)
    py = np.percentile(gy, 25, axis=0)
    mean_detail = gx.mean(axis=0)[:-1, :] + gy.mean(axis=0)[:, :-1]
    static_detail = px[:-1, :] + py[:, :-1]
    return px, py, mean_detail, static_detail


def _find_border(profile, lo, hi, ratio=3.0, min_abs=6.0):
    lo, hi = max(int(lo), 0), min(int(hi), len(profile))
    if hi - lo < 3:
        return None
    seg = profile[lo:hi]
    k = int(np.argmax(seg))
    base = float(np.median(profile[max(0, lo - 20):min(len(profile), hi + 20)])) + 0.5
    if seg[k] > min_abs and seg[k] > ratio * base:
        return lo + k
    return None


def detect_facecam(video, start, end, w, h, frames=None, log=None):
    """Return dict(rect=(x, y, w, h) in source px, presence, borders) or None."""
    frames = frames if frames is not None else _sample(video, start, end, w, h)
    if len(frames) < 4:
        return None
    H, W = frames[0].shape[:2]
    face = _stable_face(_faces(frames), len(frames), W)
    if not face:
        return None
    cx, cy, fw, fh, pres = face
    px, py, _, _ = _edge_maps(frames)
    rows = slice(int(max(0, cy - 0.6 * fh)), int(min(H - 1, cy + 1.2 * fh)))
    colp = px[rows].mean(axis=0)
    right = _find_border(colp, cx + 0.9 * fw, cx + 7 * fw)
    left = _find_border(colp, cx - 7 * fw, cx - 0.9 * fw)
    l, r = (left if left is not None else 0), (right + 1 if right is not None else W)
    cols = slice(int(l + 2), int(max(l + 3, r - 2)))
    rowp = py[:, cols].mean(axis=1)
    bottom = _find_border(rowp, cy + 0.9 * fh, cy + 6 * fh)
    top = _find_border(rowp, cy - 6 * fh, cy - 0.8 * fh)
    t, b = (top + 1 if top is not None else 0), (bottom + 1 if bottom is not None else H)
    # refine vertical borders with the real vertical span
    colp2 = px[int(t + 2):int(max(t + 3, b - 2))].mean(axis=0)
    if right is not None:
        rr = _find_border(colp2, right - 6, right + 7, ratio=2.0)
        r = (rr + 1) if rr is not None else r
    if left is not None:
        ll = _find_border(colp2, left - 6, left + 7, ratio=2.0)
        l = ll if ll is not None else l
    inner_v = (left is not None) + (right is not None)
    inner_h = (top is not None) + (bottom is not None)
    rw, rh = r - l, b - t
    area = rw * rh / (W * H)
    ok = (inner_v >= 1 and inner_h >= 1 and 0.012 < area < 0.4 and rw >= 1.8 * fw and rh >= 1.5 * fh
          and 0.7 < rw / max(rh, 1) < 2.8 and l <= cx <= r and t <= cy <= b)
    if log:
        log(f"  facecam check: face@({cx:.0f},{cy:.0f}) w={fw:.0f} present {pres:.0%}, "
            f"borders L{left} R{right} T{top} B{bottom}, area {area:.1%} -> {'yes' if ok else 'no'}")
    if not ok:
        return None
    s = w / W
    rect = tuple(int(round(v * s)) // 2 * 2 for v in (l, t, rw, rh))
    return {"rect": rect, "face": (cx * s, cy * s, fw * s, fh * s), "presence": pres,
            "borders": {"left": left is not None, "right": right is not None, "top": top is not None,
                        "bottom": bottom is not None}}


def verify_rect(frames, rect, w, min_frac=0.55):
    """True when the inner borders of `rect` (source px) are persistent edges in `frames`."""
    if not frames:
        return False
    H, W = frames[0].shape[:2]
    s = W / w
    x, y, rw, rh = [v * s for v in rect]
    px, py, _, _ = _edge_maps(frames)
    checks = []
    r0, r1 = int(y + 3), int(min(H - 1, y + rh - 3))
    c0, c1 = int(x + 3), int(min(W - 2, x + rw - 3))
    def col(xc):
        xc = int(round(xc))
        band = px[r0:r1, max(0, xc - 2):min(px.shape[1], xc + 2)].max(axis=1)
        return float((band > 6).mean())
    def row(yc):
        yc = int(round(yc))
        band = py[max(0, yc - 2):min(py.shape[0], yc + 2), c0:c1].max(axis=0)
        return float((band > 6).mean())
    if x > 4: checks.append(col(x - 1))
    if x + rw < W - 4: checks.append(col(x + rw - 1))
    if y > 4: checks.append(row(y - 1))
    if y + rh < H - 4: checks.append(row(y + rh - 1))
    return bool(checks) and min(checks) >= min_frac


def sample_video(video, duration, w, h, points=8, per=5):
    """A few frames from several points across the whole video (for a video-level facecam guess)."""
    frames = []
    for k in range(points):
        t = duration * (k + 0.5) / points
        frames += list(iter_frames(video, max(0, t - per / 2), per, w, h, 1.0, DET_W))[:per]
    return frames


def best_detail_x(frames, w, h, crop_w, avoid=None, content=None, center_weight=0.5):
    """x offset (source px) of a crop_w-wide window with the most moving detail, avoiding `avoid` rect."""
    if not frames:
        return (w - crop_w) // 2
    H, W = frames[0].shape[:2]
    s = W / w
    _, _, mean_d, static_d = _edge_maps(frames)
    detail = np.clip(mean_d - static_d, 0, None)
    if content:
        top, ch = content
        detail = detail[int(top * s):int((top + ch) * s)]
    colsum = detail.sum(axis=0)
    # overlays (chat, alerts, HUD) live in the outer ~15% of a stream; count their detail less
    u = np.linspace(0, 1, len(colsum))
    colsum = colsum * np.clip(np.minimum(u, 1 - u) / 0.15, 0.25, 1.0)
    cw = max(1, int(crop_w * s))
    cs = np.concatenate([[0], np.cumsum(colsum)])
    xs = np.arange(0, max(1, W - cw), 4)
    win = np.array([cs[min(x + cw, len(cs) - 1)] - cs[x] for x in xs])
    win = win / (win.max() + 1e-6)
    centre = 1 - np.abs((xs + cw / 2) - W / 2) / (W / 2)
    score = win + center_weight * centre
    if avoid:
        ax, ay, aw, ah = [v * s for v in avoid]
        overlap = np.clip(np.minimum(xs + cw, ax + aw) - np.maximum(xs, ax), 0, None) / cw
        score = score - 3.0 * overlap
    x = int(xs[int(np.argmax(score))] / s)
    return int(np.clip(x, 0, w - crop_w)) // 2 * 2


def content_rows(frames, h):
    """(top, height) in source px of the picture between black bars, judged on the central 50% of
    columns only: streams put timers/chat/alerts inside the bars, which defeats ffmpeg cropdetect."""
    if not frames:
        return None
    H, W = frames[0].shape[:2]
    g = np.stack([f[:, W // 4:3 * W // 4].mean(axis=2) for f in frames]).astype(np.float32)
    # a bar row is >= 85% near-black (logos/timers may sit inside it) in most frames
    dark = np.median((g < 24).mean(axis=2), axis=0) >= 0.85
    top = 0
    while top < H // 4 and dark[top]:
        top += 1
    bot = H
    while bot > 3 * H // 4 and dark[bot - 1]:
        bot -= 1
    if top < 3 and H - bot < 3:
        return None
    s = h / H
    t = int(np.ceil(top * s / 2) * 2)
    b = int(np.floor(bot * s / 2) * 2)
    return t, b - t


def layout(video, start, end, w, h, content=None, facecam=None, video_cam=None, log=None):
    """Decide the stream layout. Returns dict(rect, game, source) or None (no facecam).

    facecam:   manual (x, y, w, h) override in source pixels.
    video_cam: facecam found for the whole video; used when per-clip detection fails but the
               rectangle's borders are still there in this clip.
    """
    frames = _sample(video, start, end, w, h)
    face, src = None, "manual"
    if facecam:
        rect = tuple(int(v) // 2 * 2 for v in facecam)
    else:
        # Prefer the video-level rectangle when its borders are still there: the same cam position
        # in every clip, and immune to a sticker/counter overlay next to the cam in one clip.
        if video_cam and verify_rect(frames, video_cam["rect"], w):
            rect, face, src = video_cam["rect"], None, "video"
            if log:
                log(f"  facecam: video-level rectangle {rect} confirmed in this clip")
        else:
            fc = detect_facecam(video, start, end, w, h, frames=frames, log=log)
            if not fc:
                return None
            rect, face, src = fc["rect"], fc["face"], "clip"
    if not content:
        content = content_rows(frames, h)
        if content and log:
            log(f"  stream bars trimmed: gameplay rows y={content[0]}..{content[0] + content[1]}")
    top, ch = content if content else (0, h)
    gh = ch // 2 * 2
    gw = int(gh * OUT_W / GAME_H) // 2 * 2
    if gw > w:
        gw = w // 2 * 2
        gh = int(gw * GAME_H / OUT_W) // 2 * 2
    gx = best_detail_x(frames, w, h, gw, avoid=rect, content=content)
    gy = top + (ch - gh) // 2
    return {"rect": rect, "face": face, "game": (gx, gy, gw, gh), "source": src}


def cam_crop(rect, face=None, w=None, h=None):
    """Crop inside the facecam rect with the 1080x768 aspect, centred on the face when known."""
    x, y, rw, rh = rect
    target = OUT_W / CAM_H
    if rw / rh > target:
        cw, ch = int(rh * target) // 2 * 2, rh // 2 * 2
    else:
        cw, ch = rw // 2 * 2, int(rw / target) // 2 * 2
    fx = face[0] if face else x + rw / 2
    fy = face[1] if face else y + rh / 2
    cx = int(np.clip(fx - cw / 2, x, x + rw - cw)) // 2 * 2
    cy = int(np.clip(fy - ch / 2, y, y + rh - ch)) // 2 * 2
    return cx, cy, max(cw, 2), max(ch, 2)


def build_filter(lay) -> str:
    """[0:v] -> 1080x1920 stacked layout (no output label; caller appends one)."""
    cx, cy, cw, ch = cam_crop(lay["rect"], lay.get("face"))
    gx, gy, gw, gh = lay["game"]
    return (f"[0:v]split=2[cam_src][game_src];"
            f"[cam_src]crop={cw}:{ch}:{cx}:{cy},scale={OUT_W}:{CAM_H}:flags=lanczos,setsar=1[cam];"
            f"[game_src]crop={gw}:{gh}:{gx}:{gy},scale={OUT_W}:{GAME_H}:flags=lanczos,setsar=1[game];"
            f"[cam][game]vstack=inputs=2,drawbox=x=0:y={CAM_H - 3}:w={OUT_W}:h=6:color=black@0.85:t=fill")


def parse_facecam(s: str | None):
    """'x,y,w,h' -> tuple of ints (source pixels)."""
    if not s:
        return None
    parts = [int(float(p)) for p in str(s).replace(" ", "").split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0 or min(parts) < 0:
        raise ValueError("--facecam must be x,y,w,h in source pixels, e.g. 0,460,390,244")
    return tuple(parts)
