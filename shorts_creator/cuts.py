"""Silence and filler cutting from word timestamps.

plan() returns the parts of a clip to KEEP (absolute times). Gaps longer than the strength's threshold
and filler words (um, uh, erm, "like" used as a filler, "you know"...) are removed. render_segment()
joins the kept parts with ffmpeg (trim/atrim + concat) and a 12 ms audio fade at every join, so there
are no clicks. remap_words() moves the word timestamps onto the new, shorter timeline, so captions stay
in sync.
"""
from __future__ import annotations

import re
from pathlib import Path

from .utils import run

STRENGTHS = {   # gap threshold (s), silence kept at each cut (s), which fillers
    "light": {"gap": 0.75, "keep": 0.20, "fillers": "basic"},
    "medium": {"gap": 0.40, "keep": 0.12, "fillers": "most"},
    "aggressive": {"gap": 0.25, "keep": 0.06, "fillers": "all"},
}
BASIC = {"um", "umm", "uh", "uhh", "uhm", "erm", "er", "err", "ah", "ahh", "hmm", "hm", "mm", "mmm", "eh"}
FADE = 0.012


def _norm(w: str) -> str:
    return re.sub(r"[^\w']", "", (w or "").lower())


def filler_flags(words: list[dict], level: str) -> list[bool]:
    """True for words to drop. 'most' adds 'you know' / 'I mean' between commas and filler 'like';
    'all' also drops 'like' after a pause and 'so/well/basically' at the start of a phrase."""
    n = len(words)
    flags = [False] * n
    for i, w in enumerate(words):
        t = _norm(w["word"])
        if t in BASIC:
            flags[i] = True
    if level in ("most", "all"):
        for i in range(n - 1):
            a, b = _norm(words[i]["word"]), _norm(words[i + 1]["word"])
            pair_comma = words[i + 1]["word"].rstrip().endswith(",") or (i > 0 and words[i - 1]["word"].rstrip().endswith(","))
            if (a, b) in (("you", "know"), ("i", "mean")) and pair_comma:
                flags[i] = flags[i + 1] = True
        for i, w in enumerate(words):
            if _norm(w["word"]) != "like":
                continue
            comma_after = w["word"].rstrip().endswith(",")
            comma_before = i > 0 and words[i - 1]["word"].rstrip().endswith(",")
            pause_before = i > 0 and w["start"] - words[i - 1]["end"] > 0.25
            pause_after = i + 1 < n and words[i + 1]["start"] - w["end"] > 0.25
            if comma_after or (comma_before and level == "all") or (level == "all" and pause_before and pause_after):
                flags[i] = True
    if level == "all":
        for i, w in enumerate(words):
            starts_phrase = i == 0 or re.search(r"[.!?,]$", words[i - 1]["word"].strip())
            if starts_phrase and _norm(w["word"]) in ("so", "well", "basically", "actually") and w["word"].rstrip().endswith(","):
                flags[i] = True
    return flags


def plan(words: list[dict], start: float, end: float, strength: str = "medium") -> list[tuple[float, float]]:
    """Keep segments [(a, b)] (absolute seconds) covering the speech in [start, end]."""
    cfg = STRENGTHS.get(strength)
    if not cfg:
        return [(start, end)]
    ws = [w for w in words if w["start"] >= start - 0.01 and w["end"] <= end + 0.01]
    if not ws:
        return [(start, end)]
    drop = filler_flags(ws, cfg["fillers"])
    keep_pad = cfg["keep"] / 2
    segs: list[list[float]] = []
    cur, prev, removed = None, None, False
    for w, d in zip(ws, drop):
        if d:
            removed = True
            continue
        if cur is None:
            lead = w["start"] - start
            a = start if (lead <= cfg["gap"] and not removed) else max(start, w["start"] - keep_pad)
            cur = [a, w["end"]]
        else:
            gap = w["start"] - prev["end"]
            if gap > cfg["gap"] or removed:
                pad = min(keep_pad, gap / 2) if gap > 0 else 0.0
                cur[1] = prev["end"] + pad
                segs.append(cur)
                cur = [max(w["start"] - pad, cur[1]), w["end"]]
            else:
                cur[1] = w["end"]
        prev, removed = w, False
    if cur is not None:
        segs.append(cur)
    if not segs:
        return [(start, end)]
    tail = end - prev["end"]
    segs[-1][1] = end if tail <= cfg["gap"] else min(end, prev["end"] + keep_pad)
    out = [(round(a, 3), round(b, 3)) for a, b in segs if b - a >= 0.08]
    return out or [(start, end)]


def removed_seconds(keep, start, end) -> float:
    return (end - start) - sum(b - a for a, b in keep)


def remap_time(t: float, keep) -> float | None:
    off = 0.0
    for a, b in keep:
        if a - 1e-6 <= t <= b + 1e-6:
            return off + (min(max(t, a), b) - a)
        off += b - a
    return None


def remap_words(words: list[dict], keep) -> list[dict]:
    """Words fully inside one kept segment, with times on the cut timeline (0 = first kept frame)."""
    out, off = [], 0.0
    offs = []
    for a, b in keep:
        offs.append(off)
        off += b - a
    for w in words:
        for (a, b), o in zip(keep, offs):
            if a - 0.02 <= w["start"] and w["end"] <= b + 0.02:
                s = o + max(w["start"], a) - a
                e = o + min(w["end"], b) - a
                out.append({**w, "start": round(s, 3), "end": round(max(e, s + 0.02), 3)})
                break
    return out


def filter_graph(keep, start: float, has_audio: bool = True) -> str:
    """trim/atrim + concat for an input that was opened with -ss start."""
    parts, labels = [], []
    for i, (a, b) in enumerate(keep):
        ra, rb = a - start, b - start
        d = rb - ra
        parts.append(f"[0:v]trim=start={ra:.3f}:end={rb:.3f},setpts=PTS-STARTPTS[v{i}]")
        lab = f"[v{i}]"
        if has_audio:
            fo = max(d - FADE, 0)
            parts.append(f"[0:a]atrim=start={ra:.3f}:end={rb:.3f},asetpts=PTS-STARTPTS,"
                         f"afade=t=in:st=0:d={FADE},afade=t=out:st={fo:.3f}:d={FADE}[a{i}]")
            lab += f"[a{i}]"
        labels.append(lab)
    parts.append("".join(labels) + f"concat=n={len(keep)}:v=1:a={1 if has_audio else 0}"
                 + ("[cv][ca]" if has_audio else "[cv]"))
    return ";".join(parts)


def render_segment(src, keep, dst: Path, has_audio: bool = True):
    """Write the joined kept parts to dst (high quality, it is re-encoded once more by the main render)."""
    start, end = keep[0][0], keep[-1][1]
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{end - start + 0.1:.3f}",
           "-i", str(Path(src).resolve()), "-filter_complex", filter_graph(keep, start, has_audio), "-map", "[cv]"]
    if has_audio:
        cmd += ["-map", "[ca]", "-c:a", "aac", "-b:a", "192k", "-ar", "44100"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(Path(dst).resolve())]
    run(cmd)
    return dst
