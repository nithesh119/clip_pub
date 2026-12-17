"""Per-short YouTube metadata: title, description (summary + credit line) and hashtags.

Written by default when shorts are made (short_01.json next to short_01.mp4) and editable in the web UI.
Uses the same free-LLM fallback chain as clip ranking (llm.py); with no key, or when every provider fails,
a local heuristic writes them from the transcript so posting always works.
"""
from __future__ import annotations

import re
import time
import urllib.error
from collections import Counter
from pathlib import Path

from . import llm
from .utils import read_json, write_json

MAX_TITLE = 100
STOP = set("""a about above after again against all also am an and any are aren't as at be because been before being
below between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each few
for from further get got gonna had hadn't has hasn't have haven't having he he'd he'll he's her here here's hers herself
him himself his how how's i i'd i'll i'm i've if in into is isn't it it's its itself just know let's like me more most
mustn't my myself no nor not now of off on once only or other ought our ours ourselves out over own really right same
say said she she'd she'll she's should shouldn't so some such than that that's the their theirs them themselves then
there there's these they they'd they'll they're they've thing things think this those through to too um uh under until
up us very was wasn't we we'd we'll we're we've were weren't what what's when when's where where's which while who
who's whom why why's will with won't would wouldn't yeah yes you you'd you'll you're you've your yours yourself
yourselves okay ok oh go going want wanna mean actually basically literally something someone everyone people one two
three lot kind sort way well even still back make made much many every never always maybe because thats dont im youre
""".split())
GENERIC_TAGS = ["#shorts", "#viral", "#shortsfeed", "#trending", "#clips", "#motivation", "#podcast"]


# ---------------------------------------------------------------- helpers
def meta_path(mp4) -> Path:
    return Path(mp4).with_suffix(".json")


def load(mp4) -> dict | None:
    p = meta_path(mp4)
    if not p.is_file():
        return None
    try:
        d = read_json(p)
        return d if isinstance(d, dict) and "title" in d else None
    except (OSError, ValueError):
        return None


def save(mp4, meta: dict) -> dict:
    meta = normalize(meta)
    meta["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    write_json(meta_path(mp4), meta, indent=2)
    return meta


def norm_tag(t: str) -> str:
    t = re.sub(r"[^\w]", "", str(t).strip().lstrip("#"), flags=re.UNICODE)
    return ("#" + t) if t else ""


def parse_hashtags(v) -> list[str]:
    """'#a #b, c' or ['a', '#b'] -> ['#a', '#b', '#c'] (unique, keeps order)."""
    items = re.split(r"[\s,;]+", v) if isinstance(v, str) else list(v or [])
    out, seen = [], set()
    for t in items:
        t = norm_tag(t)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def ensure_tags(tags, extra=(), lo=5, hi=10) -> list[str]:
    tags = parse_hashtags(tags)
    if "#shorts" not in [t.lower() for t in tags]:
        tags.insert(0, "#shorts")
    for t in list(extra) + GENERIC_TAGS:
        if len(tags) >= lo:
            break
        t = norm_tag(t)
        if t and t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    return tags[:hi]


def clean_title(t: str) -> str:
    t = re.sub(r"\s+", " ", str(t or "")).strip().strip('"').strip()
    t = t.replace("<", "").replace(">", "")
    if len(t) > MAX_TITLE:
        t = t[:MAX_TITLE - 1].rsplit(" ", 1)[0].rstrip(",.;:-") + "…"
    return t


def is_cc(source: dict | None) -> bool:
    lic = str((source or {}).get("license") or (source or {}).get("source_license") or "")
    return "creative" in lic.lower() or lic.upper().startswith("CC")


def credit_line(source: dict) -> str:
    """Credit at the end of a short's description. CC sources use a fixed attribution line."""
    source = source or {}
    url = source.get("url") or source.get("source_url") or ""
    if not url and (source.get("id") or source.get("source_video_id")):
        vid = source.get("id") or source.get("source_video_id")
        if vid and not str(vid).startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
    if not re.match(r"^https?://", url or "", re.I):
        return ""
    if is_cc(source) or source.get("source_license"):
        from .ccsearch import attribution_line
        return attribution_line({**source, "url": url})
    who = (source.get("channel") or source.get("source_channel") or source.get("title") or "").strip()
    return f"Clip from {who} – full video: {url}" if who else f"Full video: {url}"


MAX_DESCRIPTION = 4500
_OLD_CREDIT = re.compile(r'^\s*(?:Source|Courtesy): ".*" by .* \(CC BY\) \S+\s*$', re.M)


def fit_with_credit(body: str, credit: str, limit: int = MAX_DESCRIPTION, tail: str = "") -> str:
    """body + credit (+ tail, e.g. hashtags) within limit. Only the body is trimmed, never the credit."""
    body = str(body or "").rstrip()
    sep = "\n\n"
    fixed = (sep + credit if credit else "") + (sep + tail if tail else "")
    room = max(0, limit - len(fixed))
    if len(body) > room:
        cut = body[:max(0, room - 1)].rstrip()
        if " " in cut[-40:]:
            cut = cut.rsplit(" ", 1)[0]
        body = (cut + "…") if cut else ""
    out = body + fixed if body else fixed.lstrip()
    return out


def ensure_attribution(description: str, source: dict | None, limit: int = MAX_DESCRIPTION) -> str:
    """The description body followed by the courtesy/credit line for the original creator.

    Any older credit line is replaced; if the text is too long the AI text is trimmed, never the credit."""
    line = credit_line(source or {})
    desc = str(description or "")
    if not line:
        return desc[:limit]
    body = _OLD_CREDIT.sub("", desc)
    body = body.replace(line, "")
    url = (source or {}).get("url") or (source or {}).get("source_url") or ""
    if not is_cc(source) and url and url in body:
        return desc[:limit]        # non-CC source already credited with its link
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return fit_with_credit(body, line, limit)


def build_description(summary: str, source: dict) -> str:
    return ensure_attribution((summary or "").strip().replace("<", "").replace(">", ""), source)


def normalize(meta: dict) -> dict:
    m = dict(meta or {})
    m["title"] = clean_title(m.get("title") or "") or "Watch this 🔥"
    m["description"] = str(m.get("description") or "").replace("<", "").replace(">", "")
    m["hashtags"] = parse_hashtags(m.get("hashtags") or [])[:15]
    # keep source attribution fields so they survive a save
    for k in ("source_video_id", "source_title", "source_channel", "source_url", "source_license",
              "source_channel_id"):
        if k in (meta or {}) and meta[k] not in (None, ""):
            m[k] = meta[k]
    if m.get("source_url") or m.get("source_license"):
        m["description"] = ensure_attribution(m["description"], m)
    return m


# ---------------------------------------------------------------- heuristic
def keywords(text: str, k: int = 6) -> list[str]:
    words = re.findall(r"[^\W\d_][\w']{3,}", (text or "").lower(), flags=re.UNICODE)
    cnt = Counter(w.strip("'") for w in words if w not in STOP and w.strip("'") not in STOP)
    return [w for w, _ in cnt.most_common(k)]


def summarize(text: str, max_chars: int = 220) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if not text:
        return ""
    sents = re.split(r"(?<=[.!?…])\s+", text)
    out = ""
    for s in sents:
        if len(out) + len(s) + 1 > max_chars:
            break
        out = (out + " " + s).strip()
    if not out:
        out = text[:max_chars].rsplit(" ", 1)[0] + "…"
    return out


def heuristic(clip: dict, source: dict | None = None) -> dict:
    source = source or {}
    text = clip.get("text") or ""
    title = clean_title(clip.get("hook") or clip.get("title") or summarize(text, 80) or source.get("title") or "")
    kws = keywords(text + " " + (source.get("title") or ""), 8)
    tags = ensure_tags(["#shorts"] + kws[:6])
    summ = summarize(text)
    summ = f"“{summ}”" if summ else ""
    return normalize({"title": title, "description": build_description(summ, source), "hashtags": tags,
                      "generated_by": "heuristic"})


# ---------------------------------------------------------------- LLM
PROMPT = """You write YouTube Shorts metadata. For each clip below (an automatic transcript of a short cut
from a longer video) write:
- "title": catchy, curiosity-driven, max 70 characters, in the clip's language style, no clickbait lies,
  no hashtags, may reuse the given hook idea.
- "summary": 1-2 sentences describing what happens / the key idea (max 240 characters).
- "hashtags": 6-9 relevant hashtags (topic, people, niche), each starting with #, always include #shorts.
Never mention transcript quality. Return ONLY JSON:
{{"clips": [{{"id": <int>, "title": "...", "summary": "...", "hashtags": ["#shorts", "..."]}}]}}

Source video: {title}{channel}

Clips:
{items}
"""


def _llm_batch(batch, source, log):
    """One LLM call for up to ~8 clips. Returns ({id: item}, provider name) or ({}, None)."""
    provs = llm.available_providers()
    if not provs:
        return {}, None
    items = "\n\n".join(f"[id {i}] hook: {c.get('hook') or c.get('title') or '-'}\n{(c.get('text') or '')[:900]}"
                        for i, c in enumerate(batch))
    ch = f" (channel: {source['channel']})" if source.get("channel") else ""
    prompt = PROMPT.format(title=source.get("title") or "-", channel=ch, items=items)
    for prov in provs:
        if prov["name"] in llm._RUN_DEAD:
            continue
        try:
            data = llm._call(prov, prompt, log)
            got = {}
            for it in data.get("clips") or []:
                try:
                    got[int(it["id"])] = it
                except (KeyError, ValueError, TypeError):
                    continue
            if got:
                return got, prov["name"]
            llm.mark_exhausted(prov["name"], "empty answer")
        except (urllib.error.URLError, KeyError, ValueError, TimeoutError, OSError, IndexError, TypeError) as e:
            reason, cool = llm.classify_failure(e)
            llm.mark_exhausted(prov["name"], reason, cool)
            log(f"Metadata: LLM {prov['name']} failed ({reason}) -> next provider")
    return {}, None


def generate(clips: list[dict], source: dict | None = None, use_llm: bool = True, log=print,
             batch_size: int = 8) -> list[dict]:
    """Metadata for each clip dict (needs 'text'; uses 'hook'/'title'). Never raises for LLM problems."""
    source = source or {}
    out = [heuristic(c, source) for c in clips]
    if not use_llm or not clips:
        return out
    for b in range(0, len(clips), batch_size):
        batch = clips[b:b + batch_size]
        try:
            got, prov = _llm_batch(batch, source, log)
        except Exception as e:      # metadata must never break rendering
            log(f"Metadata: LLM error {type(e).__name__}, using local titles")
            got, prov = {}, None
        for i, c in enumerate(batch):
            it = got.get(i)
            if not it:
                continue
            h = out[b + i]
            title = clean_title(it.get("title") or "") or h["title"]
            summ = str(it.get("summary") or "").strip()[:400]
            tags = ensure_tags(it.get("hashtags") or [], extra=h["hashtags"])
            out[b + i] = normalize({"title": title, "description": build_description(summ, source) if summ else h["description"],
                                    "hashtags": tags, "generated_by": prov})
    return out
