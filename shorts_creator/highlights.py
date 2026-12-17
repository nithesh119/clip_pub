"""Pick the most viral parts of a long video by combining several signals.

Signals (each normalised to 0-1 over the video):
  heatmap   YouTube "Most replayed" graph (yt-dlp info["heatmap"]), strong weight when present
  ai        the AI transcript rating already blended into candidate.score (hook / emotion /
            punchline / self-contained story), via the existing AI chain
  text      heuristic hook / power words / questions (scoring.score)
  audio     loudness peaks and bursts (laughter, applause, shouting) from the audio track
  scenes    scene-change density (ffmpeg scene detection on a tiny, low-fps copy)
Penalties: intros / outros / sponsor segments (SponsorBlock, optional, plus chapter titles and
phrases like "sponsored by"), clips that start or end mid-sentence, weak openings.
Boundaries are whole sentences (scoring.build_sentences), so clips snap to sentence ends.
Overlapping segments are removed by scoring.select (non-overlap + repeated-text check).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import urllib.parse
import urllib.request
import wave

import numpy as np

W_HEATMAP = 0.35
W_BASE = 0.40        # AI + heuristic score already in candidate.score
W_AUDIO = 0.12
W_SCENES = 0.06
W_OPENING = 0.07     # strong first ~2 seconds

INTRO_OUTRO = re.compile(r"\b(intro|introduction|outro|end ?screen|credits|subscribe|closing)\b", re.I)
SPONSOR = re.compile(r"\b(sponsor|sponsored|ad break|advert|promotion|partner segment)\b", re.I)
SPONSOR_PHRASES = re.compile(r"(sponsor(ed)? by|thanks to .{0,40} for sponsoring|use (my )?code|link in the description|"
                             r"brought to you by|today'?s sponsor|this video is sponsored)", re.I)
SENT_END = re.compile(r"[.!?…]['\"”)]?$")


def _norm(a: np.ndarray) -> np.ndarray:
    if a.size == 0:
        return a
    lo, hi = float(np.percentile(a, 5)), float(np.percentile(a, 95))
    if hi - lo < 1e-9:
        return np.zeros_like(a)
    return np.clip((a - lo) / (hi - lo), 0, 1)


class Track:
    """A 0-1 signal over time, sampled every hop seconds."""
    def __init__(self, values, hop: float):
        self.v = np.asarray(values, dtype=np.float32)
        self.hop = hop

    def mean(self, a: float, b: float) -> float:
        if self.v.size == 0 or b <= a:
            return 0.0
        i, j = int(a / self.hop), max(int(a / self.hop) + 1, int(math.ceil(b / self.hop)))
        seg = self.v[max(0, i): min(len(self.v), j)]
        return float(seg.mean()) if seg.size else 0.0

    def peak(self, a: float, b: float) -> float:
        i, j = int(a / self.hop), max(int(a / self.hop) + 1, int(math.ceil(b / self.hop)))
        seg = self.v[max(0, i): min(len(self.v), j)]
        return float(seg.max()) if seg.size else 0.0


# ------------------------------------------------------------------ heatmap
def heatmap_track(heatmap) -> Track | None:
    pts = []
    for h in heatmap or []:
        try:
            pts.append((float(h["start_time"]), float(h["end_time"]), float(h["value"])))
        except (KeyError, TypeError, ValueError):
            continue
    if len(pts) < 5:
        return None
    hop = 0.5
    end = max(p[1] for p in pts)
    v = np.zeros(int(end / hop) + 2, dtype=np.float32)
    for a, b, val in pts:
        v[int(a / hop): max(int(a / hop) + 1, int(math.ceil(b / hop)))] = val
    return Track(_norm(v), hop)


# ------------------------------------------------------------------ audio: energy + bursts
def audio_track(wav_path: str, hop: float = 0.25) -> Track | None:
    try:
        vals = []
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            n = max(1, int(sr * hop))
            while True:
                raw = wf.readframes(n * 240)
                if not raw:
                    break
                d = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                k = len(d) // n
                if k == 0:
                    break
                fr = d[: k * n].reshape(-1, n)
                rms = np.sqrt((fr ** 2).mean(axis=1) + 1e-10)
                zcr = (np.abs(np.diff(np.sign(fr), axis=1)) > 0).mean(axis=1)
                # bursts: loud AND noisy/voiced-varied frames (laughter, applause, cheering)
                vals.append(np.stack([20 * np.log10(rms + 1e-10), zcr]))
        if not vals:
            return None
        m = np.concatenate(vals, axis=1)
        db, zcr = m[0], m[1]
        loud = _norm(db)
        voiced = db > np.percentile(db, 20)
        burst = loud * (0.5 + 0.5 * _norm(np.where(voiced, zcr, 0)))
        # local peaks: how much louder than the surrounding +-10 s
        w = max(1, int(10 / hop))
        base = np.array([np.median(db[max(0, i - w): i + w + 1]) for i in range(0, len(db), 4)])
        base = np.repeat(base, 4)[: len(db)]
        peak = np.clip((db - base) / 8.0, 0, 1)
        return Track(np.clip(0.45 * loud + 0.3 * burst + 0.25 * peak, 0, 1), hop)
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ scenes
def scene_track(video: str, duration: float, hop: float = 1.0, timeout: int = 240) -> Track | None:
    """Scene-change density per second, from ffmpeg scene detection at 2 fps and 160 px wide."""
    if not video or duration <= 0:
        return None
    try:
        from .utils import ffmpeg_bin
        ff = ffmpeg_bin()
    except Exception:  # noqa: BLE001
        ff = "ffmpeg"
    cmd = [ff, "-hide_banner", "-nostats", "-i", str(video), "-an", "-vf",
           "fps=2,scale=160:-2,select='gt(scene,0.3)',showinfo", "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    times = [float(t) for t in re.findall(r"pts_time:([\d.]+)", r.stderr or "")]
    if not times:
        return None
    v = np.zeros(int(duration / hop) + 2, dtype=np.float32)
    for t in times:
        i = int(t / hop)
        if 0 <= i < len(v):
            v[i] += 1
    # smooth over 6 s
    k = 6
    sm = np.convolve(v, np.ones(k) / k, mode="same")
    return Track(_norm(sm), hop)


# ------------------------------------------------------------------ sponsor / intro / outro
def sponsorblock(video_id: str, timeout: int = 8) -> list[tuple[float, float, str]]:
    if not video_id or os.environ.get("SPONSORBLOCK", "1").strip() in ("0", "false", "off"):
        return []
    cats = json.dumps(["sponsor", "selfpromo", "interaction", "intro", "outro", "preview", "music_offtopic"])
    url = "https://sponsor.ajay.app/api/skipSegments?" + urllib.parse.urlencode({"videoID": video_id, "categories": cats})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "shorts-clip-creator"}),
                                    timeout=timeout) as r:
            data = json.loads(r.read() or b"[]")
    except Exception:  # noqa: BLE001 - 404 = no segments; offline = skip
        return []
    out = []
    for s in data if isinstance(data, list) else []:
        seg = s.get("segment") or []
        if len(seg) == 2:
            out.append((float(seg[0]), float(seg[1]), str(s.get("category") or "sponsor")))
    return out


def chapter_segments(chapters) -> list[tuple[float, float, str]]:
    out = []
    for c in chapters or []:
        title = str((c or {}).get("title") or "")
        if INTRO_OUTRO.search(title) or SPONSOR.search(title):
            try:
                out.append((float(c["start_time"]), float(c["end_time"]), "chapter"))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _overlap(a, b, x, y) -> float:
    return max(0.0, min(b, y) - max(a, x))


def source_meta(work_dir) -> dict:
    from pathlib import Path
    p = Path(work_dir) / "source_info.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ combine
def rescore(cands, sents, *, heatmap=None, wav=None, video=None, duration=0.0, chapters=None,
            segments=None, words=None, log=print, use_scenes=True) -> dict:
    """Adjust candidate.score with the signals above. Returns which signals were used."""
    if not cands:
        return {}
    hm = heatmap_track(heatmap)
    au = audio_track(wav) if wav else None
    sc = scene_track(video, duration) if (video and use_scenes and os.environ.get("HIGHLIGHT_SCENES", "1") != "0") else None
    bad = list(segments or []) + chapter_segments(chapters)
    base = np.array([c.score for c in cands], dtype=np.float32)
    base_n = _norm(base)
    used = {"heatmap": hm is not None, "audio": au is not None, "scenes": sc is not None, "avoid": len(bad)}
    # weights: if a signal is missing its weight goes to the AI/heuristic base
    w_h = W_HEATMAP if hm is not None else 0.0
    w_a = W_AUDIO if au is not None else 0.0
    w_s = W_SCENES if sc is not None else 0.0
    w_b = W_BASE + (W_HEATMAP - w_h) + (W_AUDIO - w_a) + (W_SCENES - w_s)
    total = w_h + w_a + w_s + w_b + W_OPENING
    first_words = words or []
    for idx, c in enumerate(cands):
        a, b = c.start, c.end
        s = w_b * float(base_n[idx])
        if hm is not None:
            # most replayed: mean plus the peak inside the window
            s += w_h * (0.6 * hm.mean(a, b) + 0.4 * hm.peak(a, b))
        if au is not None:
            s += w_a * au.mean(a, b)
        if sc is not None:
            s += w_s * sc.mean(a, b)
        # strong first ~2 seconds: opening sentence hook + energy at the start
        opening = float((c.features or {}).get("hook", 0)) * 0.6 + (1 - float((c.features or {}).get("weak_start", 0))) * 0.2
        if au is not None:
            opening += 0.2 * au.mean(a, a + 2.0)
        s += W_OPENING * min(1.0, opening)
        pen = 0.0
        dur = max(b - a, 0.1)
        for x, y, _k in bad:
            pen += 0.6 * _overlap(a, b, x, y) / dur
        if SPONSOR_PHRASES.search(c.text or ""):
            pen += 0.35
        if duration and duration > 120:
            if a < min(30.0, duration * 0.03):
                pen += 0.15       # very start: intro / greetings
            if b > duration - min(25.0, duration * 0.03):
                pen += 0.15       # very end: outro
        # mid-sentence cuts: candidates are whole sentences, but check the transcript anyway
        fs = sents[c.s_idx] if 0 <= c.s_idx < len(sents) else None
        ls = sents[c.e_idx] if 0 <= c.e_idx < len(sents) else None
        if fs is not None and abs(fs.start - a) > 0.05:
            pen += 0.2
        if ls is not None and abs(ls.end - b) > 0.05:
            pen += 0.2
        if ls is not None and not SENT_END.search((ls.text or "").strip()):
            pen += 0.05
        c.features = {**(c.features or {}), "highlight_penalty": round(pen, 3),
                      "heatmap": round(hm.mean(a, b), 3) if hm is not None else None}
        c.score = s / total - min(pen, 1.0)
    del first_words
    log("Highlight signals: " + ", ".join(k for k, v in used.items() if v and k != "avoid")
        + (f"; {used['avoid']} intro/outro/sponsor segment(s) avoided" if used["avoid"] else ""))
    return used
