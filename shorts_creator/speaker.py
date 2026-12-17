"""Active-speaker framing for multi-person videos (podcasts, interviews, panels).

How it works (no extra dependencies, just OpenCV + the YuNet face model):
  1. Decode the clip at 10 fps / 640 px through an ffmpeg pipe.
  2. Detect faces + 5 landmarks (eyes, nose, mouth corners) with YuNet and
     link them into tracks by position (re-linked after every scene cut).
  3. Lip activity per face = frame-to-frame change of a normalised mouth patch,
     minus the change of the eye patch (so head motion is not counted as talking).
  4. Weight it by voice activity from the audio track (talking only counts while
     someone is actually speaking).
  5. Pick the most active face over a sliding ~1 s window, with hysteresis:
     a new speaker must lead clearly for 0.6 s and every shot is held >= 1.5 s.
     Speaker changes are hard cuts, like a human editor would make.
"""
from __future__ import annotations

import os
import subprocess
import wave

import numpy as np

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")

from .crop import _yunet_path, crop_size, iter_frames, make_detector
from .utils import ffmpeg_bin, popen_kwargs

FPS = 10.0
DET_W = 640


def _frames(video, start, dur, w, h):
    return iter_frames(video, start, dur, w, h, FPS, DET_W)


def _vad(wav_path, start, n, hop=1 / FPS):
    """Per-frame voice activity in [0,1] from RMS loudness."""
    if not wav_path:
        return np.ones(n)
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        wf.setpos(min(int(start * sr), wf.getnframes()))
        data = np.frombuffer(wf.readframes(int((n + 1) * hop * sr)), np.int16).astype(np.float32) / 32768
    k = int(sr * hop)
    if len(data) < k:
        return np.ones(n)
    fr = data[: len(data) // k * k].reshape(-1, k)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(1)) + 1e-9)
    lo, hi = np.percentile(db, 15), np.percentile(db, 90)
    v = np.clip((db - lo) / (hi - lo + 1e-6), 0, 1)
    out = np.zeros(n)
    out[: min(n, len(v))] = v[:n]
    return out


def _patch(gray, cx, cy, pw, ph, size=(24, 16)):
    import cv2
    x0, x1 = int(cx - pw / 2), int(cx + pw / 2)
    y0, y1 = int(cy - ph / 2), int(cy + ph / 2)
    H, W = gray.shape
    if x0 < 0 or y0 < 0 or x1 > W or y1 > H or x1 - x0 < 4 or y1 - y0 < 4:
        return None
    p = cv2.resize(gray[y0:y1, x0:x1], size, interpolation=cv2.INTER_AREA).astype(np.float32)
    return (p - p.mean()) / (p.std() + 8.0)


def analyze(video, start, end, w, h, wav_path=None, log=None, content_h=None):
    """Return dict(n_faces, keys=[(t_rel, x_offset)], timeline=[(t_rel, track_id)]) or None."""
    import cv2

    model = _yunet_path()
    if model is None:
        return None
    scale = w / DET_W
    det = None
    tracks = []          # dict(id, cx, cy, fw, last, prev_mouth, prev_eye)
    obs = []             # per frame: {track_id: (cx_full, fw_full, activity)}
    prev_small = None
    next_id = 0
    for fi, fr in enumerate(_frames(video, start, end - start, w, h)):
        if det is None:
            det = make_detector(model, (fr.shape[1], fr.shape[0]), 0.75)
        gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (64, 36)).astype(np.float32)
        cut = prev_small is not None and np.abs(small - prev_small).mean() > 28
        prev_small = small
        if cut:  # new shot: positions are meaningless across a cut
            tracks = []
        _, faces = det.detect(fr)
        faces = [] if faces is None else [f for f in faces if f[2] > DET_W * 0.035]
        frame_obs = {}
        used = set()
        for f in sorted(faces, key=lambda f: -f[2] * f[3]):
            x, y, fw, fh = f[:4]
            cx, cy = x + fw / 2, y + fh / 2
            best = None
            for t in tracks:
                if t["id"] in used or fi - t["last"] > 15:
                    continue
                d = np.hypot(cx - t["cx"], cy - t["cy"])
                if d < 0.6 * max(fw, t["fw"]) and (best is None or d < best[0]):
                    best = (d, t)
            if best:
                t = best[1]
            else:
                t = {"id": next_id, "prev_mouth": None, "prev_eye": None}
                next_id += 1
                tracks.append(t)
            used.add(t["id"])
            re_, le_, nose = f[4:6], f[6:8], f[8:10]
            rm, lm = f[10:12], f[12:14]
            mcx, mcy = (rm[0] + lm[0]) / 2, (rm[1] + lm[1]) / 2
            mw = max(abs(lm[0] - rm[0]) * 1.7, fw * 0.45)
            mh = max((mcy - nose[1]) * 1.9, fh * 0.22)
            mouth = _patch(gray, mcx, (nose[1] + mcy) / 2 + mh * 0.25, mw, mh)
            ecx, ecy = (re_[0] + le_[0]) / 2, (re_[1] + le_[1]) / 2
            eye = _patch(gray, ecx, ecy, fw * 0.8, fh * 0.25)
            act = 0.0
            if mouth is not None and t["prev_mouth"] is not None and fi - t["last"] == 1:
                dm = np.abs(mouth - t["prev_mouth"]).mean()
                de = np.abs(eye - t["prev_eye"]).mean() if eye is not None and t["prev_eye"] is not None else 0
                act = max(dm - 0.8 * de, 0.0)
            t.update(cx=cx, cy=cy, fw=fw, last=fi, prev_mouth=mouth, prev_eye=eye)
            frame_obs[t["id"]] = (cx * scale, fw * scale, act)
        obs.append(frame_obs)
    n = len(obs)
    if n == 0:
        return None
    counts = np.array([len(o) for o in obs])
    multi = float((counts >= 2).mean())
    n_faces = 2 if multi >= 0.3 else (1 if (counts >= 1).mean() >= 0.25 else 0)
    vad = _vad(wav_path, start, n)
    ids = sorted({i for o in obs for i in o})
    A = np.zeros((len(ids), n))
    P = np.zeros((len(ids), n), bool)
    X = np.full((len(ids), n), np.nan)
    for fi, o in enumerate(obs):
        for i, (x, fw, a) in o.items():
            k = ids.index(i)
            A[k, fi] = a * (0.15 + 0.85 * vad[fi])
            P[k, fi] = True
            X[k, fi] = x
    win = int(FPS * 1.0)
    ker = np.ones(win) / win
    S = np.array([np.convolve(a, ker, mode="same") for a in A]) if len(ids) else A
    # audio-visual sync: the speaker's lip motion rises and falls with the speech envelope,
    # a listener's nodding / smiling does not. Rolling Pearson correlation over ~2 s.
    R = np.zeros_like(A)
    half = int(FPS)
    raw = np.zeros_like(A)
    for fi, o in enumerate(obs):
        for i, (_, _, a) in o.items():
            raw[ids.index(i), fi] = a
    for k in range(len(ids)):
        for fi in range(n):
            lo, hi = max(0, fi - half), min(n, fi + half + 1)
            m = P[k, lo:hi]
            if m.sum() < half:
                continue
            x, y = raw[k, lo:hi][m], vad[lo:hi][m]
            if x.std() < 1e-6 or y.std() < 1e-6:
                continue
            R[k, fi] = np.corrcoef(x, y)[0, 1]
    S = S * (0.4 + np.clip(R, 0, 1))
    S[~P] = -1  # absent faces can't be chosen
    # --- hysteresis segmentation ---
    hold_min, lead_need = int(1.5 * FPS), int(0.6 * FPS)
    cur, since, lead_k, lead_cnt = None, 0, None, 0
    timeline = []
    for fi in range(n):
        present = [k for k in range(len(ids)) if P[k, fi]]
        if not present:
            timeline.append(cur)
            continue
        best = max(present, key=lambda k: S[k, fi])
        if cur is None or not P[cur, fi] and fi - since > 2:
            # first frame or current speaker left the shot -> take the best/biggest present face
            cur, since, lead_cnt = best, fi, 0
        elif best != cur and S[best, fi] > 1.25 * max(S[cur, fi], 1e-3) + 0.02:
            lead_cnt = lead_cnt + 1 if lead_k == best else 1
            lead_k = best
            if lead_cnt >= lead_need and fi - since >= hold_min:
                cur, since, lead_cnt = best, fi - lead_need + 1, 0
        else:
            lead_cnt = 0
        timeline.append(cur)
    # --- turn timeline into crop keyframes (one x per held shot) ---
    cw, _ = crop_size(w, content_h or h)
    segs = []
    for fi, k in enumerate(timeline):
        if k is None:
            continue
        if segs and segs[-1][2] == k:
            segs[-1][1] = fi
        else:
            segs.append([fi, fi, k])
    # no flash cuts: fold shots shorter than 1 s into the following (or previous) shot
    min_seg = int(1.0 * FPS)
    merged = []
    pending_start = None
    for i, (s0, s1, k) in enumerate(segs):
        if pending_start is not None:
            s0, pending_start = pending_start, None
        if s1 - s0 + 1 < min_seg and i + 1 < len(segs):
            pending_start = s0
            continue
        if s1 - s0 + 1 < min_seg and merged:
            merged[-1][1] = s1
            continue
        merged.append([s0, s1, k])
    segs = merged
    keys, tl = [], []
    for s0, s1, k in segs:
        xs = X[k, s0:s1 + 1]
        xs = xs[~np.isnan(xs)]
        if not len(xs):  # merged-in frames from another shot: use whoever is present
            xs = X[:, s0:s1 + 1][~np.isnan(X[:, s0:s1 + 1])]
        if not len(xs):
            continue
        xc = float(np.median(xs))
        x_off = int(np.clip(xc - cw / 2, 0, w - cw))
        t_rel = 0.0 if not keys else s0 / FPS
        if keys and abs(keys[-1][1] - x_off) < 0.04 * w:
            continue  # same framing, no cut needed
        keys.append((t_rel, x_off))
        tl.append((round(t_rel, 2), int(ids[k])))
    if not keys:
        return None
    return {"n_faces": n_faces, "keys": keys, "timeline": tl, "multi_ratio": round(multi, 2)}
