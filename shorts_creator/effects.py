"""Tasteful automatic video effects, all inside the one render filtergraph.

Per clip it picks:
  * Ken Burns: slow push-in 1.00 -> 1.06 over the clip
  * punch-ins: 0.15 s ease to +12% and back (0.4 s) on emphasis moments: audio peaks well above the
    clip's speech level, boosted when an exclamatory/power word lands there. At least 4.5 s apart,
    at most ~1 per 6 s, none in the first/last 1.2 s; calm clips may get none
  * start flash: 0.2 s fade from white (a quick "cut-in")
  * light grade: +6% contrast, +12% saturation (+ a touch of brightness for dark footage), soft vignette
  * shake: only on the single biggest audio peak, and only when it is really big (screams, hype)
Everything is a time expression on scale/crop/eq/vignette/fade, so no extra passes or files.

More effects (pick them in the UI / --effects-list; with none picked each clip gets a random tasteful
mix of 2-3): glitch, rgb_split, zoom_pulse, shake, vignette, grain, letterbox, blur_in, light_leak,
bw_punch. They are timeline expressions on cheap filters (chromashift, noise, hue, lutyuv, boxblur,
drawbox), still one render pass. Moments come from the same audio-peak / emphasis-word analysis.

Speed: every filter here works on the YUV picture directly. RGB-only filters (rgbashift, colorbalance,
fade to white) and the per-pixel `vignette` filter made ffmpeg convert or recompute every 1080x1920 frame
for the whole clip, even when the effect was only "on" for half a second: all 14 together rendered ~7x
slower than no effects. The vignette is now a pre-made PNG overlaid once per frame (3x cheaper), and the
flash / light leak only run inside their short time windows. Heavy effects are capped at 2 per clip.
"""
from __future__ import annotations

import re

import numpy as np

from .music import load_mono

KB_ZOOM = 0.06
PUNCH = 0.12
PUNCH_IN, PUNCH_OUT = 0.15, 0.40
MIN_GAP = 4.5
EDGE = 1.2
EMPHASIS = re.compile(r"(!|\b(no way|oh my god|what|crazy|insane|never|always|secret|best|worst|huge|"
                      r"amazing|unbelievable|wow|bro|literally|everything|nothing|biggest|love)\b)", re.I)
OUT_W, OUT_H = 1080, 1920


def _peaks(wav, start, dur):
    """[(t, z)] loudness peaks inside the clip (t relative to the clip start)."""
    try:
        a, sr = load_mono(wav, sr=8000, start=start, dur=dur)
    except Exception:
        return []
    hop = int(sr * 0.1)
    if len(a) < hop * 10:
        return []
    fr = a[: len(a) // hop * hop].reshape(-1, hop)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-6)
    voiced = db[db >= np.percentile(db, 30)]
    med = float(np.median(voiced)) if len(voiced) else float(np.median(db))
    sd = max(float(voiced.std()) if len(voiced) else 0.0, 3.0)   # floor: steady audio must not explode z
    z = (db - med) / sd
    out = []
    for i in range(1, len(z) - 1):
        if z[i] >= z[i - 1] and z[i] >= z[i + 1] and z[i] > 1.5 and db[i] > med + 5:
            out.append((i * 0.1, float(z[i])))
    return out


ALL_EFFECTS = ["ken_burns", "punch_in", "flash", "grade", "glitch", "rgb_split", "zoom_pulse", "shake",
               "vignette", "grain", "letterbox", "blur_in", "light_leak", "bw_punch"]
LABELS = {"ken_burns": "Ken Burns zoom", "punch_in": "Punch-in zoom", "flash": "Flash in", "grade": "Colour grade",
          "glitch": "Glitch", "rgb_split": "RGB split", "zoom_pulse": "Zoom pulse", "shake": "Shake",
          "vignette": "Vignette", "grain": "Film grain", "letterbox": "Letterbox bars", "blur_in": "Blur-in",
          "light_leak": "Light leak", "bw_punch": "B&W punch"}
CLASSIC = ["ken_burns", "punch_in", "flash", "grade", "shake"]
_EXCLUSIVE = [{"glitch", "rgb_split"}, {"flash", "blur_in", "light_leak"}, {"ken_burns", "zoom_pulse"}]
HEAVY = ["glitch", "rgb_split", "grain", "blur_in", "shake", "light_leak"]
MAX_HEAVY = 2


def cap_heavy(chosen, seed: int = 0, limit: int = MAX_HEAVY) -> tuple[list[str], list[str]]:
    """Keep every picked effect, but at most `limit` heavy ones per clip (a different pair per clip,
    reproducible by seed). Returns (kept list in the original order, dropped heavy effects)."""
    import random
    chosen = parse_list(chosen)
    heavy = [e for e in chosen if e in HEAVY]
    if len(heavy) <= limit:
        return chosen, []
    keep = set(random.Random(seed).sample(heavy, limit))
    dropped = [e for e in heavy if e not in keep]
    return [e for e in chosen if e not in dropped], dropped


def vignette_png(path, strong: bool = False):
    """Black PNG with a soft radial alpha (the vignette), overlaid instead of the slow vignette filter."""
    from pathlib import Path
    from PIL import Image
    path = Path(path)
    h, w = OUT_H // 4, OUT_W // 4          # small and smooth: ffmpeg scales it up once
    y, x = np.mgrid[0:h, 0:w]
    d = np.sqrt(((x - w / 2) / (w / 2)) ** 2 + ((y - h / 2) / (h / 2)) ** 2) / np.sqrt(2)
    a = np.clip((d - 0.35) / 0.65, 0, 1) ** 1.7 * (175 if strong else 105)
    im = np.zeros((h, w, 4), np.uint8)
    im[..., 3] = a.astype(np.uint8)
    Image.fromarray(im, "RGBA").resize((OUT_W, OUT_H), Image.BILINEAR).save(path)
    return path


def needs_vignette(p) -> str | None:
    """None, 'soft' (colour grade) or 'strong' (Vignette effect)."""
    lst = p.get("list") or []
    if "vignette" in lst:
        return "strong"
    return "soft" if p.get("grade") else None


def parse_list(v) -> list[str]:
    items = v if isinstance(v, (list, tuple)) else str(v or "").replace(";", ",").split(",")
    out = []
    for x in items:
        x = str(x).strip().lower().replace("-", "_").replace(" ", "_")
        if x in ALL_EFFECTS and x not in out:
            out.append(x)
    return out


def random_mix(seed: int, k: int | None = None) -> list[str]:
    """2-3 compatible effects, reproducible per clip."""
    import random
    rnd = random.Random(seed)
    k = k or rnd.choice([2, 3])
    pool = ["ken_burns", "punch_in", "zoom_pulse", "grade", "vignette", "grain", "flash", "blur_in", "glitch",
            "rgb_split", "light_leak", "bw_punch", "letterbox", "shake"]
    out = []
    for e in rnd.sample(pool, len(pool)):
        if any(e in grp and (grp & set(out)) for grp in _EXCLUSIVE):
            continue
        out.append(e)
        if len(out) >= k:
            break
    return out


def plan(clip_start, clip_end, words, wav=None, dark=False, chosen=None):
    """Decide the effects for one clip. chosen: list of effect names (None = the classic set).
    Returns a JSON-friendly dict (also stored in clips.json)."""
    dur = clip_end - clip_start
    peaks = _peaks(wav, clip_start, dur) if wav else []
    cands = list(peaks)
    for w in words:
        if clip_start <= w["start"] < clip_end and EMPHASIS.search(w["word"]):
            t = w["start"] - clip_start
            near = max([z for pt, z in peaks if abs(pt - t) <= 0.4] or [0.0])
            # an emphasis word counts only when the voice actually rises there
            cands.append((t, near + (0.8 if "!" in w["word"] else 0.5)))
    punches = []
    cap = max(1, int(dur // 6))
    for t, z in sorted(cands, key=lambda x: -x[1]):
        if z < 2.0:
            break
        if EDGE <= t <= dur - EDGE and all(abs(t - p) >= MIN_GAP for p in punches):
            punches.append(round(t, 2))
        if len(punches) >= cap:
            break
    if not punches:   # energetic clips (constant shouting) have no outlier: punch the loudest clear moment
        top = [(t, z) for t, z in sorted(peaks, key=lambda x: -x[1]) if EDGE <= t <= dur - EDGE]
        if top and top[0][1] >= 1.5:
            punches.append(round(top[0][0], 2))
    punches.sort()
    big = max(peaks, key=lambda x: x[1]) if peaks else None
    shake = round(big[0], 2) if big and big[1] >= 3.0 and EDGE <= big[0] <= dur - EDGE else None
    explicit = chosen is not None
    chosen = list(CLASSIC) if chosen is None else parse_list(chosen)
    # moments for the one-shot effects: biggest emphasis points, else 35% / 70% of the clip
    moments = sorted(punches, key=lambda t: t)[:2] or [round(dur * 0.35, 2), round(dur * 0.7, 2)]
    moments = [m for m in moments if 0.3 <= m <= dur - 0.6] or [round(dur / 2, 2)]
    if explicit and "shake" in chosen and shake is None:   # picked by hand / random mix: shake once
        shake = moments[0] if EDGE <= moments[0] <= dur - EDGE else None
    pulses = []
    if "zoom_pulse" in chosen:
        for w in words:
            t = w["start"] - clip_start
            if 0.8 <= t <= dur - 0.6 and (EMPHASIS.search(w["word"]) or re.search(r"[!?]$", w["word"])):
                if all(abs(t - p) >= 2.0 for p in pulses):
                    pulses.append(round(t, 2))
        if not pulses:
            pulses = [round(x, 2) for x in np.arange(2.0, dur - 1.0, 3.0)][:8]
    return {"list": chosen, "ken_burns": "ken_burns" in chosen,
            "punch_ins": punches if "punch_in" in chosen else [], "flash": "flash" in chosen,
            "grade": "grade" in chosen, "brighten": bool(dark), "shake": shake if "shake" in chosen else None,
            "moments": moments, "pulses": pulses[:10]}



def _zoom_expr(p, dur):
    z = f"1+{KB_ZOOM}*t/{max(dur, 1):.2f}" if p.get("ken_burns", True) else "1"
    for t0 in p.get("pulses") or []:
        z += f"+0.045*if(between(t,{t0:.2f},{t0 + 0.3:.2f}),sin((t-{t0:.2f})/0.3*PI),0)"
    for t0 in p["punch_ins"]:
        a, b = t0 + PUNCH_IN, t0 + PUNCH_IN + PUNCH_OUT
        z += (f"+{PUNCH}*if(between(t,{t0:.2f},{a:.2f}),sin((t-{t0:.2f})/{PUNCH_IN}*PI/2),"
              f"if(between(t,{a:.2f},{b:.2f}),cos((t-{a:.2f})/{PUNCH_OUT}*PI/2),0))")
    return z


def build_filter(p, dur, vig: str | None = None) -> str:
    """Filter chain applied to the 1080x1920 base picture. vig: label of a ready vignette overlay
    stream (see vignette_png); without it the (slower) vignette filter is used."""
    parts = []
    lst = p.get("list") or [k for k in ("ken_burns", "flash", "grade") if p.get(k)]
    mom = p.get("moments") or []
    if p.get("grade"):
        br = 0.03 if p.get("brighten") else 0.0
        parts.append(f"eq=contrast=1.06:saturation=1.12:brightness={br}")
        if not vig and "vignette" not in (p.get("list") or []):
            parts.append("vignette=angle=0.45")
    if p.get("ken_burns") or p.get("punch_ins") or p.get("shake") is not None or p.get("pulses"):
        z = _zoom_expr(p, dur)
        if p.get("shake") is not None:
            s0 = p["shake"]
            z += f"+0.02*between(t,{s0:.2f},{s0 + 0.3:.2f})"      # headroom for the shake offset
            sx = f"+9*sin(2*PI*21*t)*between(t,{s0:.2f},{s0 + 0.3:.2f})*(1-(t-{s0:.2f})/0.3)"
            sy = f"+7*cos(2*PI*17*t)*between(t,{s0:.2f},{s0 + 0.3:.2f})*(1-(t-{s0:.2f})/0.3)"
        else:
            sx = sy = ""
        # bilinear: the size changes every few frames (re-init each time); bicubic was ~25% slower, same look
        parts.append(f"scale=w='trunc({OUT_W}*({z})/2)*2':h='trunc({OUT_H}*({z})/2)*2':eval=frame:flags=bilinear")
        parts.append(f"crop={OUT_W}:{OUT_H}:'(iw-{OUT_W})/2{sx}':'(ih-{OUT_H})/2{sy}'")
    en = lambda a, b: f"enable='between(t,{a:.2f},{b:.2f})'"  # noqa: E731
    # chromashift works on YUV (rgbashift forced an RGB conversion of every frame of the clip)
    if "glitch" in lst:
        for m in mom:
            parts.append(f"chromashift=crh=-8:cbh=8:cbv=3:{en(m, m + 0.18)}")
            parts.append(f"noise=alls=45:allf=t:{en(m, m + 0.18)}")
    if "rgb_split" in lst:
        for m in mom:
            parts.append(f"chromashift=crh=4:cbh=-4:crv=2:{en(m, m + 0.5)}")
    if "bw_punch" in lst and mom:
        m = mom[0]
        parts.append(f"hue=s=0:{en(m, m + 0.7)}")
        parts.append(f"eq=contrast=1.25:{en(m, m + 0.7)}")
    if "light_leak" in lst:
        c = mom[0] if mom else 0.3
        # warm tint in YUV (more red, less blue) + a brightness bump, both only inside the window
        parts.append(f"lutyuv=u='clipval-14':v='clipval+22':{en(c - 0.3, c + 0.35)}")
        parts.append(f"eq=brightness='0.16*max(0,1-abs(t-{c:.2f})/0.32)':eval=frame:{en(c - 0.33, c + 0.33)}")
    if vig and needs_vignette(p):
        parts.append(f"null[fxv];[fxv][{vig}]overlay=format=yuv420:eof_action=pass")
    elif "vignette" in lst:
        parts.append("vignette=angle=PI/4.2")
    if "grain" in lst:
        parts.append("noise=alls=9:allf=t+u")
    if "letterbox" in lst:
        parts.append("drawbox=x=0:y=0:w=iw:h=100:color=black:t=fill,drawbox=x=0:y=ih-100:w=iw:h=100:color=black:t=fill")
    if "blur_in" in lst:
        parts.append("boxblur=22:1:enable='lt(t,0.12)',boxblur=10:1:enable='between(t,0.12,0.24)',"
                     "boxblur=4:1:enable='between(t,0.24,0.36)'")
    if p.get("flash"):   # fade from white, YUV only and only for the first 0.22 s (fade:color=white was RGB)
        parts.append("eq=brightness='0.85*max(0,1-t/0.2)':saturation='1-0.8*max(0,1-t/0.2)':eval=frame:"
                     "enable='lt(t,0.22)'")
    parts.append("setsar=1")
    return ",".join(parts)


def zoom_filter(times, dur, amount=0.07) -> str:
    """Subtle zoom (in and back out over 0.5 s) at the given times; used for keyword zoom with B-roll."""
    z = "1" + "".join(f"+{amount}*if(between(t,{t:.2f},{t + 0.5:.2f}),sin((t-{t:.2f})/0.5*PI),0)" for t in times)
    return (f"scale=w='trunc({OUT_W}*({z})/2)*2':h='trunc({OUT_H}*({z})/2)*2':eval=frame:flags=bicubic,"
            f"crop={OUT_W}:{OUT_H}:'(iw-{OUT_W})/2':'(ih-{OUT_H})/2',setsar=1")


def describe(p) -> str:
    return ", ".join(LABELS.get(e, e) for e in (p.get("list") or [])) or "none"
