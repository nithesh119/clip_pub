"""On-screen hook title: a bold banner shown for the first seconds of a short."""
from __future__ import annotations

import re
from pathlib import Path

from .scoring import HOOK_PATTERNS
from .utils import FONTS_DIR

BANNER_Y = 150          # px from top of the 1080x1920 frame (above the face in most crops)
MAX_W = 900
COLORS = {"red": (255, 45, 85), "yellow": (255, 212, 0), "blue": (30, 120, 255), "black": (15, 15, 20)}


STOP_END = {"the", "a", "an", "to", "in", "of", "and", "or", "but", "so", "for", "with", "on", "at", "my", "your",
            "is", "are", "was", "that", "this", "it", "i", "you", "we", "be", "have", "put", "do"}


LEAD_FILLERS = {"so", "and", "but", "um", "uh", "like", "well", "okay", "ok", "yeah", "now", "then", "because",
                "also", "or", "just", "anyway", "basically", "actually,", "right", "see"}
VAGUE = {"that", "this", "it", "they", "them", "those", "these", "there", "thing", "things", "stuff"}
STOPS = STOP_END | VAGUE | {"he", "she", "his", "her", "me", "our", "us", "not", "no", "if", "as", "by", "from",
                            "about", "what", "when", "how", "why", "who", "will", "would", "can", "could", "get",
                            "got", "go", "going", "know", "think", "just", "really", "very", "bro", "yeah", "oh"}
HANG = {"can't", "cannot", "don't", "won't", "didn't", "isn't", "wasn't", "gonna", "wanna", "like", "just", "can", "will",
        "would", "should", "could", "he's", "she's", "it's", "i'm", "you're", "they're", "we're", "not", "never"}
FRAGMENT_START = {"is", "are", "was", "were", "by", "of", "to", "when", "if", "which", "who", "whose", "that's",
                  "than", "into", "with", "for", "from", "played", "being", "been", "and", "but", "or", "because"}
EMPHATIC = re.compile(r"\b(no way|oh my god|omg|what the|let'?s go|i can'?t believe|this is (crazy|insane|it)|"
                      r"never again|game changer|the truth|the secret|here'?s (why|how|the)|stop|don'?t)\b", re.I)


def _phrases(sents):
    """(sentence index, phrase) candidates: whole short sentences plus clause chunks split at , ; : - ! ?"""
    out = []
    for si, s in enumerate(sents):
        t = " ".join(s.text.split())
        out.append((si, t))
        parts = [p for p in re.split(r"(?<=[,;:!?])\s+|\s+[-–—]\s+", t) if len(p.split()) >= 2]
        for part in parts:
            if part != t:
                out.append((si, part))
        # run-on speech (streams, shouting) often comes back with little punctuation: also try every
        # 3-8 word window of a long clause, so "what the hell was that" can be found inside it
        for part in parts:
            w = part.split()
            if len(w) > 10:
                for i in range(len(w)):
                    for n in range(3, 9):
                        if i + n <= len(w):
                            out.append((si, " ".join(w[i:i + n]) + "\u2060"))   # marker: window, not a full clause
    return out


def _clean(phrase):
    words = phrase.split()
    while words and words[0].lower().strip(",.!?") in LEAD_FILLERS:     # "So, and um the secret..." -> "the secret..."
        words.pop(0)
    # collapse stutters / repeats: "bro bro bro" -> "bro", "what what" -> "what"
    out = []
    for w in words:
        if out and w.lower().strip(",.!?") == out[-1].lower().strip(",.!?"):
            continue
        out.append(w)
    return " ".join(out).strip(" ,;:-")


def score_phrase(text, si=0):
    """Punchiness of a short phrase, 0..~8 (no AI): hooks, power words, questions, exclamations, numbers,
    direct address, good length, content density; penalises filler, vagueness and repetition."""
    from .scoring import FILLERS, POWER_WORDS
    words = text.split()
    n = len(words)
    if n == 0:
        return -9.0
    low = text.lower()
    toks = [w.lower().strip(",.!?;:\"'") for w in words]
    sc = 0.0
    sc += 1.2 * sum(1 for p in HOOK_PATTERNS if re.search(p, low))
    sc += 0.6 * min(3, sum(1 for t in toks if t in POWER_WORDS))
    sc += 1.0 if EMPHATIC.search(low) else 0.0
    sc += 1.2 if "?" in text else 0.0
    sc += 0.8 if "!" in text else 0.0
    sc += 0.7 if re.search(r"\d|\b(one|two|three|five|ten|hundred|thousand|million|billion)\b", low) else 0.0
    sc += 0.4 if re.search(r"\byou(r|'re)?\b", low) else 0.0
    sc += 1.0 if 3 <= n <= 8 else (0.4 if n in (9, 10) else -0.2 * (n - 10) if n > 10 else -1.0)
    if n == 2:
        sc -= 0.8 if ("!" in text or "?" in text) else 1.6   # "Crazy bruh" / "Gone? What?" say little alone
    if toks[0] in FRAGMENT_START and "?" not in text:
        sc -= 1.0                                    # "is truly what...", "by this game", "when you're..."
    content = [t for t in toks if t and t not in STOPS and t not in FILLERS]
    density = len(content) / n
    sc += 1.2 * density - 0.6
    if len(set(toks)) / n < 0.6:
        sc -= 1.2                                    # "bro bro what bro"
    if toks[-1] in VAGUE or toks[-1] in STOP_END or toks[-1] in HANG:
        sc -= 0.8                                    # ends hanging: "...look at that", "...you can't"
    if toks[0] in VAGUE and n <= 4:
        sc -= 0.8                                    # "That is it."
    if sum(1 for t in toks if t in FILLERS) > 1:
        sc -= 0.6
    return sc - 0.12 * si                            # earlier in the clip is better (hooks the viewer)


def heuristic_hook(c, sents, max_words=9) -> str:
    """Local (no AI) hook title: the punchiest short phrase of the clip, preferring the opening seconds."""
    pool = sents[c.s_idx:c.e_idx + 1] if sents else []
    if not pool:
        return ""
    cands = []
    for si, ph in _phrases(pool):
        window = ph.endswith("\u2060")
        t = _clean(ph.rstrip("\u2060"))
        if not t:
            continue
        if window:
            toks = [x.lower().strip(",.!?") for x in t.split()]
            if len(toks) < 3 or toks[-1] in STOP_END | VAGUE | HANG or toks[0] in FRAGMENT_START | STOP_END - {"i", "you", "we", "it", "this", "that"}:
                continue
            cands.append((score_phrase(t, si) - 0.4, -len(t), t))
            continue
        words = t.split()
        if len(words) < 2 and "!" not in t:
            continue                                  # "He's." is not a title
        if len(words) > max_words + 2:
            # cut at max_words without a dangling stop word
            words = words[:max_words]
            while len(words) > 3 and words[-1].lower().strip(",.!?") in STOP_END | VAGUE:
                words.pop()
            t = " ".join(words).rstrip(",;:-") + "…"
        cands.append((score_phrase(t, si), -len(t), t))
    whole = " ".join(" ".join(x.text.split()) for x in pool)
    if (not cands or max(cands)[0] < 0) and 2 <= len(whole.split()) <= max_words:
        best = whole                                   # nothing punchy said: the few words there are, verbatim
    elif not cands:
        return ""
    else:
        best = max(cands)[2]
    best = re.sub(r"[.,;:]+$", "", best)               # banners read better without a trailing period
    return best[:1].upper() + best[1:]


def render_banner(text: str, out_png: Path, color: str = "red") -> tuple[Path, int]:
    """Draw a rounded, shadowed banner PNG (1080 wide, transparent). Returns (path, height)."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    font_path = FONTS_DIR / "Poppins-Black.ttf"
    size = 74
    bg = COLORS.get(color, COLORS["red"])
    fg = (20, 20, 20) if color == "yellow" else (255, 255, 255)
    while True:
        font = ImageFont.truetype(str(font_path), size)
        lines, cur = [], ""
        for w in text.split():
            trial = (cur + " " + w).strip()
            if font.getlength(trial) <= MAX_W - 80 or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) <= 3 or size <= 48:
            break
        size -= 6
    asc, desc = font.getmetrics()
    lh = int((asc + desc) * 1.02)
    tw = max(font.getlength(l) for l in lines)
    pad_x, pad_y = 44, 26
    bw, bh = int(tw + 2 * pad_x), int(lh * len(lines) + 2 * pad_y)
    W, H = 1080, bh + 60
    x0, y0 = (W - bw) // 2, 20
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((x0 + 6, y0 + 12, x0 + bw + 6, y0 + bh + 12), 34, fill=(0, 0, 0, 150))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(12)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), 34, fill=bg + (255,))
    for i, l in enumerate(lines):
        lw = font.getlength(l)
        d.text(((W - lw) / 2, y0 + pad_y + i * lh), l, font=font, fill=fg)
    img.save(out_png)
    return out_png, H
