"""Translate caption words (English -> Malayalam / Hindi) with the free-LLM fallback chain.

The text is translated phrase by phrase; each translated phrase gets the original phrase's time span,
split across its words by length, so captions stay in sync. Needs an AI key: without one the
original captions are used and a clear message is logged/shown.
"""
from __future__ import annotations

import re
import urllib.error

from . import llm

LANGS = {"ml": "Malayalam", "hi": "Hindi"}
NO_KEY = ("Translated captions need a free AI key (keys.txt, e.g. GROQ_API_KEY). Using the original "
          "captions instead.")

PROMPT = """Translate each caption line below from a short video into natural, conversational {lang},
written in {script} script (not transliterated). Keep it short like subtitles, keep names, numbers
and brand names. Return ONLY JSON: {{"lines": [{{"id": <int>, "text": "..."}}]}}

Lines:
{items}
"""


def phrases(words: list[dict], max_words: int = 7) -> list[list[dict]]:
    out, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= max_words or re.search(r"[.!?,;:]$", w["word"].strip()):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def spread(text: str, start: float, end: float) -> list[dict]:
    toks = [t for t in text.split() if t]
    if not toks:
        return []
    total = sum(len(t) for t in toks) or 1
    out, t = [], start
    for tok in toks:
        d = (end - start) * len(tok) / total
        out.append({"word": tok, "start": round(t, 3), "end": round(t + d * 0.95, 3)})
        t += d
    return out


def translate_words(words: list[dict], target: str, log=print) -> list[dict] | None:
    """Translated pseudo-words (same timeline), or None when no AI provider could do it."""
    if target not in LANGS or not words:
        return None
    provs = llm.available_providers()
    if not provs:
        log(NO_KEY)
        return None
    ph = phrases(words)
    items = "\n".join(f"[{i}] " + " ".join(w["word"] for w in p) for i, p in enumerate(ph))
    prompt = PROMPT.format(lang=LANGS[target], script="Malayalam" if target == "ml" else "Devanagari", items=items)
    for prov in provs:
        if prov["name"] in llm._RUN_DEAD:
            continue
        try:
            data = llm._call(prov, prompt, log)
            got = {}
            for it in data.get("lines") or []:
                try:
                    got[int(it["id"])] = str(it.get("text") or "").strip()
                except (KeyError, ValueError, TypeError):
                    continue
            if not got:
                llm.mark_exhausted(prov["name"], "empty answer")
                continue
            out = []
            for i, p in enumerate(ph):
                text = got.get(i) or " ".join(w["word"] for w in p)
                out += spread(text, p[0]["start"], p[-1]["end"])
            log(f"  captions translated to {LANGS[target]} by {prov['name']}")
            return out
        except (urllib.error.URLError, KeyError, ValueError, TimeoutError, OSError, IndexError, TypeError) as e:
            reason, cool = llm.classify_failure(e)
            llm.mark_exhausted(prov["name"], reason, cool)
            log(f"  translation: {prov['name']} failed ({reason}) -> next provider")
    log("  translation failed with every AI provider; using the original captions")
    return None
