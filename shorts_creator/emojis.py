"""Auto emoji above key words: a keyword -> emoji map (English + common Hinglish), shown as PNG overlays."""
from __future__ import annotations

import re

EMOJI_MAP = [
    (r"money|cash|rich|dollars?|paid|salary|profit|income|paisa|rupees?|crore|lakh|millions?|billions?", "💰"),
    (r"fire|hot|lit|crazy|insane|wild", "🔥"),
    (r"love|heart|romantic|pyaar|pyar|wife|husband|girlfriend|boyfriend|married|marriage", "❤️"),
    (r"laugh|funny|joke|hilarious|lol|haha", "😂"),
    (r"shock|shocked|unbelievable|no way|omg|wow|whoa", "😱"),
    (r"sad|cry|crying|tears|died|death|lost", "😢"),
    (r"angry|mad|hate|furious|rage", "😡"),
    (r"think|idea|smart|brain|genius|learn|lesson|secret", "🧠"),
    (r"win|won|winner|champion|victory|best|goal|success|successful", "🏆"),
    (r"rocket|grow|growth|fast|faster|launch|scale", "🚀"),
    (r"time|clock|hours?|minutes?|years?|deadline", "⏰"),
    (r"work|job|business|company|boss|office|startup", "💼"),
    (r"phone|call|text|instagram|youtube|tiktok|social", "📱"),
    (r"food|eat|eating|hungry|pizza|dinner|lunch|khana", "🍕"),
    (r"car|drive|driving|speed", "🚗"),
    (r"gym|workout|muscle|strong|fitness|train", "💪"),
    (r"game|gaming|play|player|gta|minecraft", "🎮"),
    (r"music|song|sing|dance", "🎵"),
    (r"stop|never|don't|dont|no\b", "🚫"),
    (r"yes|right|correct|exactly|true", "✅"),
    (r"warning|danger|careful|mistake|wrong|problem", "⚠️"),
    (r"look|see|watch|eyes", "👀"),
    (r"world|earth|country|india|global", "🌍"),
    (r"happy|smile|good|great|amazing|awesome", "😄"),
    (r"question|why|how|what", "🤔"),
]
_RX = [(re.compile(r"^(" + p + r")$", re.I), e) for p, e in EMOJI_MAP]


def emoji_for(word: str) -> str | None:
    w = re.sub(r"[^\w']", "", word or "").lower()
    if len(w) < 2:
        return None
    for rx, e in _RX:
        if rx.match(w):
            return e
    return None


def pick(words: list[dict], clip_len: float, max_n: int | None = None, min_gap: float = 2.2,
         show: float = 1.1) -> list[dict]:
    """[{t, end, emoji, word}] with times relative to the clip (words must already be relative)."""
    max_n = max_n or max(1, int(clip_len // 7) + 1)
    out, last = [], -99.0
    weak = {"🤔", "✅", "🚫", "😄", "⏰"}            # very common words: only when nothing better is near
    cands = []
    for w in words:
        e = emoji_for(w["word"])
        if e and 0.3 <= w["start"] <= clip_len - 0.6:
            cands.append((w["start"], e, w["word"], 0 if e in weak else 1))
    for t, e, word, strong in sorted(cands, key=lambda x: (-x[3], x[0])):
        if len(out) >= max_n:
            break
        if all(abs(t - o["t"]) >= min_gap for o in out):
            out.append({"t": round(t, 2), "end": round(min(t + show, clip_len), 2), "emoji": e, "word": word})
    del last
    return sorted(out, key=lambda o: o["t"])
