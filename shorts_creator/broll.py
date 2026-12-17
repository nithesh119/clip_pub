"""Auto B-roll: stock photos / videos over the speaker for 1-2 s when a visual topic is mentioned.

OFF unless enabled before generating. Works WITHOUT any key. Source order (first one with results wins):
  1. Openverse always, keyless (default)   https://api.openverse.org/v1/images/
     filtered to license_type=commercial,modification (OK for monetized, edited use; most need credit)
  2. Pixabay   if PIXABAY_API_KEY is set   https://pixabay.com/api/docs/   (videos + images)
  3. Pexels    if PEXELS_API_KEY is set    https://www.pexels.com/api/      (videos + photos)
Pixabay / Pexels are only asked when Openverse has nothing for a keyword, is rate-limited or offline.
Search results are cached for 24 hours and media is downloaded to this PC (output/_broll), never
hotlinked. Openverse's anonymous rate limit is respected (requests spaced out, stop for the run on 429).
Credits (creator, licence, link) are written to short_NN_credits.txt and returned for the description.
Keywords come from the AI (when a key is set) or a noun heuristic with a list of "visual" words.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .utils import ROOT, read_json, write_json

CACHE_TTL = 24 * 3600
UA = "shorts-creator/1.0 (+local app)"
NO_RESULTS = "B-roll: no stock media found (or the image service is busy/offline); clip made without B-roll."
OPENVERSE_URL = "https://api.openverse.org/v1/images/"
OV_MIN_INTERVAL = 2.0          # seconds between anonymous Openverse requests
_OV = {"last": 0.0, "blocked_until": 0.0}
VISUAL = set("""money cash car cars house home city ocean sea beach mountain mountains forest food pizza burger coffee
phone computer laptop office gym workout running dog cat baby family kids school student book books city
airplane plane travel road street rain snow fire space rocket earth moon sun stars brain doctor hospital
medicine pills bank gold diamond watch shoes fashion music guitar piano concert party wedding love couple
heart sport football soccer cricket basketball tennis game gaming chess robot ai technology code business
meeting team market stock stocks crypto bitcoin chart graph shop shopping store restaurant kitchen chef cook
farm tree flowers garden river lake desert island hotel bed sleep night sunrise sunset clock time camera
movie cinema police prison court jail army war gun money wallet credit card house boat ship train bus bike
""".split())
STOP = set("""the a an and or but if then this that these those with from into about your you our we they them
there here what when where which who whom why how have has had been being were was are is am will would can
could should might must just like really very much more most some any every each other such only own same
than too also back even still well know think going want said says thing things people time year years day
because always never maybe actually really right little getting gonna doing being found makes made make take took give gave get got let lets put keep kept start started around through while without before after again once ever something nothing everything anything someone everyone anyone others another yourself myself feel felt mean okay yeah sure whole
""".split())


def _key(name):
    v = os.environ.get(name, "").strip()
    return v or None


def available() -> str:
    """Source tried first: always 'openverse' (keyless). Pixabay / Pexels are fallbacks when keys are set."""
    return "openverse"


def sources() -> list[str]:
    """Fallback order: Openverse (keyless) -> Pixabay (key) -> Pexels (key)."""
    return ["openverse"] + [s for s, k in (("pixabay", "PIXABAY_API_KEY"), ("pexels", "PEXELS_API_KEY")) if _key(k)]


def broll_dir() -> Path:
    return Path(os.environ.get("BROLL_DIR") or (ROOT / "output" / "_broll"))


# ---------------------------------------------------------------- keywords & moments
def heuristic_keywords(words: list[dict], n: int = 3) -> list[tuple[str, float]]:
    """[(keyword, time)] - visual nouns first, then longer content words. Times as in `words`."""
    seen, vis, other = set(), [], []
    for w in words:
        t = re.sub(r"[^\w]", "", w["word"].lower())
        if len(t) < 3 or t in STOP or t in seen or t.isdigit():
            continue
        base = t[:-1] if t.endswith("s") and t[:-1] in VISUAL else t
        if base in VISUAL:
            seen.add(t)
            vis.append((base, w["start"]))
        elif len(t) >= 6:
            other.append((t, w["start"]))
    return (vis + other)[:n] if vis else other[:max(0, n - 1)]


def ai_keywords(text: str, log=print) -> list[str]:
    from . import llm
    for prov in llm.available_providers():
        try:
            data = llm._call(prov, "From this short video transcript, pick up to 3 concrete, visual nouns that a "
                                   "stock photo could show (e.g. 'money', 'gym', 'city'). Return ONLY JSON "
                                   '{"keywords": ["..."]}. Transcript: ' + text[:1500], log)
            kws = [str(k).lower().strip() for k in data.get("keywords") or [] if str(k).strip()]
            if kws:
                return kws[:3]
        except Exception:
            continue
    return []


def moments(words: list[dict], clip_len: float, max_n: int = 2, use_ai: bool = False, log=print,
            show: float = 1.6) -> list[dict]:
    """[{kw, t, dur}] clip-relative moments for B-roll (words must be clip-relative)."""
    cands = []
    if use_ai:
        for kw in ai_keywords(" ".join(w["word"] for w in words), log):
            for w in words:
                if kw.split()[0] in w["word"].lower():
                    cands.append((kw, w["start"]))
                    break
    cands += heuristic_keywords(words, 5)
    out = []
    for kw, t in cands:
        if t < 1.5 or t > clip_len - show - 0.8:
            continue
        if all(abs(t - o["t"]) >= 4.0 for o in out) and kw not in [o["kw"] for o in out]:
            out.append({"kw": kw, "t": round(t, 2), "dur": show})
        if len(out) >= max_n:
            break
    return sorted(out, key=lambda o: o["t"])


# ---------------------------------------------------------------- search (cached 24 h) & download
def _get_json(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _cached(kind: str, query: str, fetch, now=None):
    now = now or time.time()
    d = broll_dir() / "cache"
    p = d / (hashlib.sha1(f"{kind}:{query}".encode()).hexdigest()[:16] + ".json")
    if p.is_file():
        try:
            c = read_json(p)
            if now - c.get("ts", 0) < CACHE_TTL:
                return c["results"]
        except (OSError, ValueError, KeyError):
            pass
    res = fetch()
    d.mkdir(parents=True, exist_ok=True)
    write_json(p, {"ts": now, "query": query, "kind": kind, "results": res})
    return res


def search_pixabay(q: str, getter=_get_json) -> list[dict]:
    key = _key("PIXABAY_API_KEY")
    base = {"key": key, "q": q[:100], "safesearch": "true", "per_page": 10}
    out = []
    try:
        v = getter("https://pixabay.com/api/videos/?" + urllib.parse.urlencode(base))
        for h in v.get("hits", []):
            vids = h.get("videos") or {}
            pick = vids.get("small") or vids.get("tiny") or vids.get("medium")
            if pick and pick.get("url"):
                out.append({"type": "video", "url": pick["url"], "id": f"pxb_v{h.get('id')}", "page": h.get("pageURL", ""),
                            "user": h.get("user", ""), "source": "Pixabay", "duration": h.get("duration", 0)})
    except Exception:
        pass
    try:
        im = getter("https://pixabay.com/api/?" + urllib.parse.urlencode({**base, "image_type": "photo",
                                                                           "orientation": "vertical"}))
        for h in im.get("hits", []):
            u = h.get("largeImageURL") or h.get("webformatURL")
            if u:
                out.append({"type": "image", "url": u, "id": f"pxb_i{h.get('id')}", "page": h.get("pageURL", ""),
                            "user": h.get("user", ""), "source": "Pixabay"})
    except Exception:
        pass
    return out


def search_pexels(q: str, getter=_get_json) -> list[dict]:
    key = _key("PEXELS_API_KEY")
    hdr = {"Authorization": key}
    out = []
    try:
        v = getter("https://api.pexels.com/videos/search?" + urllib.parse.urlencode({"query": q, "per_page": 8,
                                                                                    "orientation": "portrait"}), hdr)
        for h in v.get("videos", []):
            files = sorted([f for f in h.get("video_files", []) if f.get("link") and (f.get("height") or 0) <= 1920],
                           key=lambda f: -(f.get("height") or 0))
            if files:
                out.append({"type": "video", "url": files[0]["link"], "id": f"pex_v{h.get('id')}", "page": h.get("url", ""),
                            "user": (h.get("user") or {}).get("name", ""), "source": "Pexels"})
    except Exception:
        pass
    try:
        im = getter("https://api.pexels.com/v1/search?" + urllib.parse.urlencode({"query": q, "per_page": 8,
                                                                                 "orientation": "portrait"}), hdr)
        for h in im.get("photos", []):
            u = (h.get("src") or {}).get("portrait") or (h.get("src") or {}).get("large")
            if u:
                out.append({"type": "image", "url": u, "id": f"pex_i{h.get('id')}", "page": h.get("url", ""),
                            "user": h.get("photographer", ""), "source": "Pexels"})
    except Exception:
        pass
    return out


LICENSE_NAMES = {"by": "CC BY", "by-sa": "CC BY-SA", "cc0": "CC0", "pdm": "Public Domain Mark", "by-nd": "CC BY-ND"}


def search_openverse(q: str, getter=_get_json, sleep=time.sleep) -> list[dict]:
    """Anonymous Openverse image search, commercial + modification allowed licences only."""
    now = time.time()
    if now < _OV["blocked_until"]:
        return []
    wait = OV_MIN_INTERVAL - (now - _OV["last"])
    if wait > 0:
        sleep(wait)
    _OV["last"] = time.time()
    params = {"q": q[:200], "license_type": "commercial,modification", "page_size": 12, "mature": "false",
              "aspect_ratio": "tall"}
    try:
        data = getter(OPENVERSE_URL + "?" + urllib.parse.urlencode(params))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            _OV["blocked_until"] = time.time() + 3600      # anonymous quota used: stop asking for an hour
        raise
    out = []
    for h in data.get("results") or []:
        lic = str(h.get("license") or "").lower()
        if lic in ("by-nd", "by-nc", "by-nc-sa", "by-nc-nd", "nc", "nd") or "nc" in lic.split("-") or "nd" in lic.split("-"):
            continue                                     # never non-commercial / no-derivatives
        if not h.get("url"):
            continue
        out.append({"type": "image", "url": h["url"], "id": f"ov_{h.get('id', '')}"[:60],
                    "page": h.get("foreign_landing_url") or "", "user": h.get("creator") or "unknown",
                    "source": "Openverse", "title": h.get("title") or "",
                    "license": LICENSE_NAMES.get(lic, lic.upper()) + (f" {h.get('license_version')}" if h.get("license_version") else ""),
                    "license_url": h.get("license_url") or "", "provider": h.get("provider") or ""})
    return out


def search(q: str, getter=_get_json, log=None) -> list[dict]:
    """Openverse (keyless) -> Pixabay (key) -> Pexels (key). Each result list is cached for 24 hours.
    A source that fails (rate limit, offline) is skipped and the next one is tried."""
    finders = {"openverse": lambda: search_openverse(q, getter), "pixabay": lambda: search_pixabay(q, getter),
               "pexels": lambda: search_pexels(q, getter)}
    last_err = None
    for src in sources():
        try:
            res = _cached(src, q, finders[src])
        except Exception as e:      # noqa: BLE001 - try the next source
            last_err = e
            if log:
                log(f"B-roll: {src} unavailable ({type(e).__name__}), trying the next source")
            continue
        if res:
            return res
    if last_err is not None and len(sources()) == 1:
        raise last_err
    return []


def credit_line(it: dict) -> str:
    """Human-readable attribution for one B-roll item."""
    kind = "Video" if it.get("type") == "video" else "Photo"
    if it.get("source") == "Openverse":
        title = f'"{it["title"]}" ' if it.get("title") else ""
        lic = it.get("license") or "CC"
        extra = f" ({it['license_url']})" if it.get("license_url") else ""
        return f"{kind}: {title}by {it.get('user') or 'unknown'}, {lic}{extra}, via Openverse - {it.get('page', '')}".strip(" -")
    return f"{kind} by {it.get('user') or 'unknown'} on {it.get('source')} - {it.get('page', '')}".strip(" -")


def write_credits(items: list[dict], path: Path) -> Path | None:
    if not items:
        return None
    lines = ["B-roll credits for this short (keep these when you post; add them to the description if the licence asks for attribution):", ""]
    lines += [f"{k + 1}. [{it['kw']} @ {it['t']:.1f}s] {credit_line(it)}" for k, it in enumerate(items)]
    path = Path(path)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def download(item: dict, opener=urllib.request.urlopen) -> Path | None:
    ext = ".mp4" if item["type"] == "video" else ".jpg"
    d = broll_dir() / "media"
    d.mkdir(parents=True, exist_ok=True)
    p = d / (re.sub(r"[^\w]", "_", item["id"]) + ext)
    if p.is_file() and p.stat().st_size > 1000:
        return p
    tmp = p.with_name(p.name + ".part")
    try:
        with opener(urllib.request.Request(item["url"], headers={"User-Agent": UA}), timeout=60) as r, open(tmp, "wb") as f:
            while True:
                b = r.read(1 << 16)
                if not b:
                    break
                f.write(b)
        os.replace(tmp, p)
        return p
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        return None


def plan(words_rel: list[dict], clip_len: float, max_n: int = 2, use_ai: bool = False, log=print,
         getter=_get_json, opener=urllib.request.urlopen, seed: int = 0) -> list[dict]:
    """Moments with downloaded media: [{kw, t, dur, file, type, source, page, user}]."""
    import random
    rnd = random.Random(seed)
    out = []
    for m in moments(words_rel, clip_len, max_n, use_ai, log):
        try:
            res = search(m["kw"], getter)
        except Exception as e:
            log(f"  B-roll search failed for '{m['kw']}' ({type(e).__name__})")
            continue
        if not res:
            continue
        vids = [r for r in res if r["type"] == "video"][:4]
        pool = vids or res[:5]
        item = rnd.choice(pool)
        f = download(item, opener)
        if f:
            out.append({**m, "file": str(f), **{k: item.get(k, "") for k in ("type", "source", "page", "user", "title",
                                                                               "license", "license_url")}})
    if not out:
        log(NO_RESULTS)
    return out


def overlay_graph(items: list[dict], first_input: int, last: str, out_label: str = "br") -> tuple[str, str]:
    """Filtergraph overlaying each B-roll input (indices from first_input) at its time. Returns (graph, label)."""
    g = ""
    for k, it in enumerate(items):
        idx = first_input + k
        t, d = it["t"], it["dur"]
        g += (f"[{idx}:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,"
              f"format=yuva420p,trim=duration={d:.2f},fade=t=in:st=0:d=0.18:alpha=1,"
              f"fade=t=out:st={d - 0.22:.2f}:d=0.22:alpha=1,setpts=PTS-STARTPTS+{t:.2f}/TB[b{k}];"
              f"[{last}][b{k}]overlay=0:0:eof_action=pass:enable='between(t,{t:.2f},{t + d:.2f})'[{out_label}{k}];")
        last = f"{out_label}{k}"
    return g, last


def inputs_for(items: list[dict]) -> list[str]:
    args = []
    for it in items:
        if it["type"] == "video":
            args += ["-stream_loop", "-1", "-t", f"{it['dur'] + 0.2:.2f}", "-i", str(Path(it["file"]).resolve())]
        else:
            args += ["-loop", "1", "-framerate", "30", "-t", f"{it['dur'] + 0.2:.2f}", "-i", str(Path(it["file"]).resolve())]
    return args
