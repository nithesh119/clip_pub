"""Find a viral Creative Commons YouTube video for autopilot (the default source).

Uses YouTube Data API v3 (YOUTUBE_API_KEY):
  search.list  type=video, videoLicense=creativeCommon, order=viewCount (and a
               date pass), publishedAfter, optional videoDuration / q / language / region
  videos.list  snippet,statistics,contentDetails,status
and then *verifies* status.license == 'creativeCommon' (search alone is not enough).

search.list costs 100 quota units; a run makes only a few calls and caches the
result. Units used are logged.
Docs: https://developers.google.com/youtube/v3/docs/search/list
      https://developers.google.com/youtube/v3/docs/videos/list
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .utils import ROOT, read_json, write_json

API = "https://www.googleapis.com/youtube/v3"
UA = "ShortsClipCreator/1.0 (CC search)"
SEARCH_COST = 100
VIDEOS_COST = 1
CACHE_TTL = 6 * 3600
DEFAULTS = {
    "window_days": 30,
    "min_views": 50_000,
    "min_minutes": 3,
    "max_minutes": 90,
    "max_search_calls": 3,
    "skip_music": True,          # categoryId 10
    "skip_title_filters": True,
    "limit": 15,
}
# Titles that are usually a bad source for a short clip (full works, official music, trailers).
TITLE_SKIP = re.compile(
    r"(?i)\b("
    r"official\s+(music\s+)?video|official\s+audio|official\s+trailer|music\s+video|"
    r"full\s+(movie|film|album|episode|concert)|watch\s+online|"
    r"s\d{1,2}\s*e\d{1,3}|season\s+\d+\s+episode|"
    r"lyrics?\s+video|soundtrack|ost\b|audio\s+only|"
    r"(teaser|trailer)\b"
    r")\b"
)
CATEGORY_MUSIC = "10"


class CCSearchError(RuntimeError):
    pass


def api_key() -> str:
    return (os.environ.get("YOUTUBE_API_KEY") or os.environ.get("YT_API_KEY") or "").strip()


def cache_path() -> Path:
    return Path(os.environ.get("SHORTS_CC_CACHE") or (ROOT / "state" / "cc-cache.json"))


def _cfg(overrides: dict | None = None) -> dict:
    c = dict(DEFAULTS)
    if overrides:
        for k, v in overrides.items():
            if v is not None and v != "":
                c[k] = v
    return c


def parse_iso_duration(s: str) -> float:
    """ISO 8601 duration like PT1H2M3S -> seconds."""
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", (s or "").strip(), re.I)
    if not m:
        return 0.0
    h, mi, sec = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + sec


def parse_published(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def video_id_from_url(url: str) -> str:
    m = re.search(r"(?:v=|/shorts/|youtu\.be/)([\w-]{11})", url or "")
    return m.group(1) if m else ""


def short_link(url: str) -> str:
    """https://youtu.be/ID for YouTube links (shorter, survives copy/paste); other URLs unchanged."""
    vid = video_id_from_url(url or "")
    return f"https://youtu.be/{vid}" if vid else (url or "")


def attribution_line(source: dict) -> str:
    """Courtesy: \"<original title>\" by <channel> (CC BY) https://youtu.be/ID"""
    url = (source or {}).get("url") or (source or {}).get("source_url") or ""
    if not url and (source or {}).get("id"):
        url = f"https://www.youtube.com/watch?v={source['id']}"
    if not url:
        return ""
    title = (source.get("source_title") or source.get("title") or "video").strip().replace('"', "'")
    channel = (source.get("source_channel") or source.get("channel") or "the creator").strip()
    line = f'Courtesy: "{title}" by {channel} (CC BY) {short_link(url)}'
    return line.replace("<", "").replace(">", "")


def source_fields(video: dict) -> dict:
    vid = video.get("id") or video_id_from_url(video.get("url") or "")
    url = video.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
    return {
        "id": vid,
        "source_video_id": vid,
        "title": video.get("title") or "",
        "channel": video.get("channel") or "",
        "channel_id": video.get("channel_id") or "",
        "url": url,
        "license": video.get("license") or "creativeCommon",
        "source_title": video.get("title") or "",
        "source_channel": video.get("channel") or "",
        "source_url": url,
        "source_license": "creativeCommon",
    }


# ---------------------------------------------------------------- HTTP + quota
class Quota:
    def __init__(self):
        self.units = 0
        self.calls: list[str] = []

    def add(self, name: str, cost: int):
        self.units += cost
        self.calls.append(f"{name} (+{cost})")


def _request(path: str, params: dict, quota: Quota, cost: int, fetch=None) -> dict:
    q = {k: v for k, v in params.items() if v not in (None, "")}
    url = f"{API}/{path}?{urlencode(q, safe=',')}"
    quota.add(path, cost)
    if fetch:
        return fetch(path, q)
    req = Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except HTTPError as e:
        body = e.read().decode("utf-8", "replace") if e.fp else ""
        if e.code == 403 and "quota" in body.lower():
            raise CCSearchError(f"YouTube API quota exceeded after {quota.units} units this run. "
                                "Wait for the daily reset (midnight Pacific) or use a different key.") from None
        if e.code in (400, 403, 401):
            raise CCSearchError(_api_message(e.code, body)) from None
        raise CCSearchError(f"YouTube API HTTP {e.code}: {body[:200]}") from None
    except URLError as e:
        raise CCSearchError(f"Could not reach the YouTube API: {e.reason}") from None


def _api_message(code: int, body: str) -> str:
    try:
        err = json.loads(body)["error"]
        msg = err.get("message") or body
        reason = ""
        for it in err.get("errors") or []:
            reason = it.get("reason") or reason
    except Exception:
        msg, reason = body[:200], ""
    if code == 400 and "API key not valid" in (msg or ""):
        return "YOUTUBE_API_KEY was rejected. Check the key in Settings / GitHub secrets."
    if reason in ("keyInvalid", "keyExpired"):
        return "YOUTUBE_API_KEY is invalid or expired."
    if reason == "dailyLimitExceeded" or "quota" in (msg or "").lower():
        return "YouTube API daily quota used up (search.list costs 100 units each)."
    return f"YouTube API error {code}: {msg}"


# ---------------------------------------------------------------- scoring + filters
def score_video(v: dict, now: datetime | None = None) -> float:
    """views per hour since publish + engagement (likes+comments per view)."""
    now = now or datetime.now(timezone.utc)
    pub = v.get("published") or v.get("published_dt")
    if isinstance(pub, str):
        pub = parse_published(pub)
    age_h = 1.0
    if isinstance(pub, datetime):
        age_h = max((now - pub.astimezone(timezone.utc)).total_seconds() / 3600.0, 1.0)
    views = float(v.get("views") or 0)
    likes = float(v.get("likes") or 0)
    comments = float(v.get("comments") or 0)
    vph = views / age_h
    engagement = (likes + comments) / views if views else 0.0
    v["views_per_hour"] = round(vph, 1)
    v["engagement"] = round(engagement, 5)
    v["age_hours"] = round(age_h, 1)
    v["score"] = round(vph + engagement * 10_000, 1)
    return v["score"]


def _title_is_skipped(title: str) -> bool:
    return bool(TITLE_SKIP.search(title or ""))


def _channel_blocked(v: dict, blocklist: list[str]) -> bool:
    if not blocklist:
        return False
    blob = " ".join(str(v.get(k) or "") for k in ("channel", "channel_id", "channel_title", "id")).lower()
    return any(str(b).strip().lower() in blob or blob.find(str(b).strip().lower()) >= 0
               for b in blocklist if str(b).strip())


def passes_filters(v: dict, cfg: dict, used: set[str], blocklist: list[str]) -> tuple[bool, str]:
    if not v.get("id"):
        return False, "no id"
    if v["id"] in used:
        return False, "already used"
    if (v.get("license") or "") != "creativeCommon":
        return False, f"license={v.get('license') or 'missing'}"
    if v.get("live") in ("live", "upcoming") or v.get("duration_sec", 1) == 0 and v.get("live"):
        return False, "live/upcoming"
    if v.get("age_restricted"):
        return False, "age-restricted"
    if v.get("made_for_kids"):
        return False, "made-for-kids"
    views = int(v.get("views") or 0)
    if views < int(cfg["min_views"]):
        return False, f"views {views} < {cfg['min_views']}"
    dur = float(v.get("duration_sec") or 0)
    lo, hi = float(cfg["min_minutes"]) * 60, float(cfg["max_minutes"]) * 60
    if dur and (dur < lo or dur > hi):
        return False, f"length {dur:.0f}s outside {cfg['min_minutes']}-{cfg['max_minutes']} min"
    if cfg.get("skip_music", True) and str(v.get("category_id") or "") == CATEGORY_MUSIC:
        return False, "Music category"
    if cfg.get("skip_title_filters", True) and _title_is_skipped(v.get("title") or ""):
        return False, "title looks like a movie/episode/song/trailer"
    if _channel_blocked(v, blocklist):
        return False, "blocklisted channel"
    return True, "ok"


def _from_search_item(it: dict) -> str:
    ident = it.get("id")
    if isinstance(ident, dict):
        return ident.get("videoId") or ""
    return str(ident or "")


def _from_video_item(it: dict, now: datetime) -> dict | None:
    vid = it.get("id")
    if not vid:
        return None
    sn, st, cd, stats = it.get("snippet") or {}, it.get("status") or {}, it.get("contentDetails") or {}, it.get("statistics") or {}
    rating = (cd.get("contentRating") or {})
    thumbs = sn.get("thumbnails") or {}
    thumb = (thumbs.get("medium") or thumbs.get("high") or thumbs.get("default") or {}).get("url", "")
    pub = parse_published(sn.get("publishedAt") or "")
    v = {
        "id": vid,
        "title": sn.get("title") or "",
        "url": f"https://www.youtube.com/watch?v={vid}",
        "channel": sn.get("channelTitle") or "",
        "channel_id": sn.get("channelId") or "",
        "thumbnail": thumb,
        "published": sn.get("publishedAt") or "",
        "published_dt": pub,
        "category_id": str(sn.get("categoryId") or ""),
        "license": st.get("license") or "",
        "made_for_kids": bool(st.get("madeForKids") or st.get("selfDeclaredMadeForKids")),
        "age_restricted": (rating.get("ytRating") == "ytAgeRestricted"),
        "live": sn.get("liveBroadcastContent") or "none",
        "views": int(stats.get("viewCount") or 0),
        "likes": int(stats.get("likeCount") or 0),
        "comments": int(stats.get("commentCount") or 0),
        "duration_sec": parse_iso_duration(cd.get("duration") or ""),
        "privacy": st.get("privacyStatus") or "",
        # Declared language: audio language first, then the metadata language ("" = not declared).
        "audio_language": sn.get("defaultAudioLanguage") or "",
        "default_language": sn.get("defaultLanguage") or "",
    }
    if v["live"] == "none":
        v["live"] = ""
    score_video(v, now)
    return v


# ---------------------------------------------------------------- search
def _search_ids(order: str, params: dict, quota: Quota, fetch=None, log=None) -> list[str]:
    data = _request("search", params, quota, SEARCH_COST, fetch=fetch)
    ids, seen = [], set()
    for it in data.get("items") or []:
        vid = _from_search_item(it)
        if vid and vid not in seen:
            seen.add(vid)
            ids.append(vid)
    if log:
        log(f"  YouTube search order={order} duration={params.get('videoDuration') or 'any'} "
            f"q={params.get('q') or '∅'} → {len(ids)} id(s) (quota {quota.units})")
    return ids


def videos_by_ids(ids: list[str], key: str, quota: Quota, fetch=None, now=None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out, seen = [], set()
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        data = _request("videos", {"part": "snippet,statistics,contentDetails,status",
                                   "id": ",".join(chunk), "key": key}, quota, VIDEOS_COST, fetch=fetch)
        for it in data.get("items") or []:
            v = _from_video_item(it, now)
            if v and v["id"] not in seen:
                seen.add(v["id"])
                out.append(v)
    return out


def _cache_key(obj: dict) -> str:
    blob = json.dumps(obj, sort_keys=True, default=str)
    import hashlib
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _load_cache(key: str) -> list[dict] | None:
    p = cache_path()
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    row = (d or {}).get(key)
    if not row or time.time() - float(row.get("t") or 0) > float(os.environ.get("SHORTS_CC_CACHE_TTL") or CACHE_TTL):
        return None
    return row.get("videos")


def _save_cache(key: str, videos: list[dict]):
    p = cache_path()
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    # drop expired
    now = time.time()
    ttl = float(os.environ.get("SHORTS_CC_CACHE_TTL") or CACHE_TTL)
    d = {k: v for k, v in d.items() if isinstance(v, dict) and now - float(v.get("t") or 0) <= ttl}
    slim = []
    for v in videos:
        slim.append({k: v[k] for k in v if k != "published_dt"})
    d[key] = {"t": now, "videos": slim}
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json(p, d, indent=0)


def candidates(*, topics: str = "", language: str = "", region: str = "",
               window_days: int | None = None, min_views: int | None = None,
               min_minutes: float | None = None, max_minutes: float | None = None,
               blocklist: list[str] | None = None, used: set[str] | None = None,
               skip_music: bool | None = None, skip_title_filters: bool | None = None,
               max_search_calls: int | None = None, limit: int | None = None,
               key: str | None = None, fetch=None, now=None, use_cache: bool = True,
               log=None) -> dict:
    """Return {videos, skipped, quota, message}. videos are already filtered and scored, best first."""
    key = (key if key is not None else api_key()).strip()
    if not key:
        raise CCSearchError("No YOUTUBE_API_KEY. Add it as a GitHub secret (or in keys.txt / Settings) "
                            "so autopilot can search Creative Commons videos.")
    cfg = _cfg({"window_days": window_days, "min_views": min_views, "min_minutes": min_minutes,
                "max_minutes": max_minutes, "skip_music": skip_music,
                "skip_title_filters": skip_title_filters, "max_search_calls": max_search_calls,
                "limit": limit})
    used = set(used or [])
    blocklist = list(blocklist or [])
    now = now or datetime.now(timezone.utc)
    published = (now - timedelta(days=int(cfg["window_days"]))).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = ", ".join(t.strip() for t in re.split(r"[,\n]+", topics or "") if t.strip())
    ck = _cache_key({"q": q, "lang": language, "region": region, "pub": published[:10],
                     "mv": cfg["min_views"], "lo": cfg["min_minutes"], "hi": cfg["max_minutes"]})
    if use_cache and fetch is None:
        cached = _load_cache(ck)
        if cached is not None:
            vids, skipped = [], []
            for v in cached:
                ok, why = passes_filters(v, cfg, used, blocklist)
                (vids if ok else skipped).append(v if ok else {**v, "skip": why})
            vids.sort(key=lambda x: -x.get("score", 0))
            if log:
                log(f"  CC search: using cached results ({len(vids)} passed, 0 API units this time)")
            return {"videos": vids[: int(cfg["limit"])], "skipped": skipped, "quota": 0,
                    "cached": True, "message": f"{len(vids)} CC candidate(s) from cache."}

    quota = Quota()
    # A few search calls only: viewCount medium, viewCount long, then date medium.
    # (medium = 4–20 min, long = 20+ min; we still apply 3–90 min after videos.list)
    plan = [
        ("viewCount", "medium"),
        ("viewCount", "long"),
        ("date", "medium"),
    ][: int(cfg["max_search_calls"] or 3)]
    ids, seen = [], set()
    for order, dur in plan:
        params = {"part": "snippet", "type": "video", "videoLicense": "creativeCommon",
                  "order": order, "publishedAfter": published, "videoDuration": dur,
                  "maxResults": 50, "key": key}
        if q:
            params["q"] = q
        if language:
            params["relevanceLanguage"] = language
        if region:
            params["regionCode"] = region
        try:
            for vid in _search_ids(order, params, quota, fetch=fetch, log=log):
                if vid not in seen:
                    seen.add(vid)
                    ids.append(vid)
        except CCSearchError as e:
            if quota.units and "quota" in str(e).lower():
                if log:
                    log(f"  stopping further searches: {e}")
                break
            raise
    if not ids:
        return {"videos": [], "skipped": [], "quota": quota.units, "cached": False,
                "message": "YouTube CC search returned no videos. Try a wider window, fewer topics, or another region."}

    raw = videos_by_ids(ids, key, quota, fetch=fetch, now=now)
    if use_cache and fetch is None:
        _save_cache(ck, raw)
    vids, skipped = [], []
    for v in raw:
        ok, why = passes_filters(v, cfg, used, blocklist)
        if ok:
            vids.append(v)
        else:
            skipped.append({**v, "skip": why})
    vids.sort(key=lambda x: -x.get("score", 0))
    msg = (f"{len(vids)} CC candidate(s) after filters "
           f"(looked at {len(raw)} verified videos, {quota.units} API units this run).")
    if log:
        log("  " + msg + "  calls: " + ", ".join(quota.calls))
    return {"videos": vids[: int(cfg["limit"])], "skipped": skipped, "quota": quota.units,
            "cached": False, "message": msg, "calls": quota.calls}


def pick(used: set[str], **kw) -> dict:
    """Best unused CC candidate, or raise CCSearchError / SystemExit-friendly error."""
    log = kw.get("log") or (lambda *_: None)
    res = candidates(used=used, **kw)
    if not res["videos"]:
        raise CCSearchError(res["message"] or "No unused Creative Commons videos passed the filters.")
    v = res["videos"][0]
    log(f"Picked CC video {v['id']}  {v.get('title', '')!r}  by {v.get('channel', '')}  "
        f"{v.get('views', 0):,} views, {v.get('views_per_hour', 0):.0f}/h, score={v.get('score')}")
    v["_picked"] = "cc-viral"
    v["_quota"] = res["quota"]
    return v
