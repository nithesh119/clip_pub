"""'Find videos': curated clip-friendly channels (editable), latest / currently-viral videos, Creative
Commons search and an optional channel watcher.

Files (app folder):
  channels.default.json  shipped list (read-only default)
  channels.json          your edited list (created on the first add/remove; not in the update zip)
  channels_state.json    watcher settings + videos already seen (not in the zip)
YouTube does not publish who allows clipping: every entry says "verify permission yourself".
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .utils import ROOT, read_json, write_json

_LOCK = threading.RLock()
CC_SP = "EgIwAQ%3D%3D"            # YouTube search filter: Creative Commons
VERIFY = "Verify permission yourself before posting."
_CACHE: dict = {}
CACHE_S = 1800


def _dir() -> Path:
    return Path(os.environ.get("SHORTS_CHANNELS_DIR") or ROOT)


def default_path() -> Path:
    return ROOT / "channels.default.json"


def user_path() -> Path:
    return _dir() / "channels.json"


def state_path() -> Path:
    return _dir() / "channels_state.json"


def normalize_url(url: str) -> str:
    u = (url or "").strip()
    if re.fullmatch(r"@[\w.\-]{2,60}", u):
        u = "https://www.youtube.com/" + u
    if not re.match(r"^https?://(www\.|m\.)?youtube\.com/(@[\w.\-]+|channel/[\w\-]+|c/[\w.\-]+|user/[\w.\-]+)", u, re.I):
        raise ValueError("Use a YouTube channel link like https://www.youtube.com/@name (or just @name).")
    u = re.sub(r"^https?://(m\.)?youtube", "https://www.youtube", u, flags=re.I)
    return re.sub(r"/(videos|shorts|streams|featured|about)/?$", "", u.split("?")[0].rstrip("/"))


def load() -> dict:
    with _LOCK:
        for p in (user_path(), default_path()):
            if p.is_file():
                try:
                    d = read_json(p)
                    if isinstance(d.get("channels"), list):
                        return d
                except (OSError, ValueError):
                    continue
        return {"version": 1, "note": VERIFY, "channels": []}


def save(data: dict):
    with _LOCK:
        write_json(user_path(), data, indent=2)


def add(url: str, name: str = "", note: str = "", source: str = "") -> dict:
    url = normalize_url(url)
    with _LOCK:
        d = load()
        if any(c["url"].lower() == url.lower() for c in d["channels"]):
            raise ValueError("That channel is already in the list.")
        d["channels"].append({"name": (name or url.rsplit("/", 1)[-1]).strip()[:80], "url": url,
                              "note": (note or "Added by you.").strip()[:300],
                              "source": (source or "Your own check - " + VERIFY).strip()[:300], "user": True})
        save(d)
        return d


def remove(url: str) -> dict:
    with _LOCK:
        d = load()
        n = len(d["channels"])
        d["channels"] = [c for c in d["channels"] if c["url"].lower() != (url or "").strip().lower()]
        if len(d["channels"]) == n:
            raise KeyError(url)
        save(d)
        return d


def reset_to_default():
    with _LOCK:
        try:
            user_path().unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- videos
def _ydl_flat(url: str, limit: int):
    import yt_dlp
    opts = {"extract_flat": "in_playlist", "playlistend": limit, "quiet": True, "no_warnings": True,
            "skip_download": True, "extractor_args": {"youtubetab": {"approximate_date": [""]}},
            "socket_timeout": 20}
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(url, download=False) or {}


def _ts(e: dict):
    if e.get("timestamp"):
        return float(e["timestamp"])
    ud = e.get("upload_date") or e.get("release_date")
    if ud and re.fullmatch(r"\d{8}", str(ud)):
        return datetime.strptime(str(ud), "%Y%m%d").replace(tzinfo=timezone.utc).timestamp() + 12 * 3600
    return None


def normalize_entry(e: dict, now: float | None = None, channel: str = "") -> dict | None:
    vid = e.get("id")
    if not vid or not re.fullmatch(r"[\w\-]{6,20}", str(vid)):
        return None
    now = now or time.time()
    ts = _ts(e)
    age_h = max((now - ts) / 3600, 1.0) if ts else None
    views = e.get("view_count")
    thumbs = e.get("thumbnails") or []
    thumb = next((t.get("url") for t in reversed(thumbs) if t.get("url") and (t.get("width") or 0) <= 720), None)
    return {"id": vid, "title": (e.get("title") or "")[:200], "url": f"https://www.youtube.com/watch?v={vid}",
            "thumbnail": thumb or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg", "views": views,
            "duration": e.get("duration"), "timestamp": ts, "age_hours": round(age_h, 1) if age_h else None,
            "views_per_hour": round(views / age_h, 1) if (views and age_h) else None,
            "channel": channel or e.get("channel") or e.get("uploader") or "",
            "license": e.get("license") or ""}


def viral(videos: list[dict], max_age_days: float = 14) -> list[dict]:
    """'Currently viral': highest views per hour since upload among recent videos."""
    recent = [v for v in videos if v.get("views_per_hour") and (v.get("age_hours") or 1e9) <= max_age_days * 24]
    pool = recent or [v for v in videos if v.get("views_per_hour")]
    return sorted(pool, key=lambda v: -v["views_per_hour"])


def channel_videos(url: str, limit: int = 30, fetch=None, now=None, use_cache=True) -> dict:
    """{"latest": [...], "viral": [...], "channel": name}. fetch(url, limit) -> yt-dlp info (mockable)."""
    url = normalize_url(url)
    key = (url, limit)
    if use_cache and key in _CACHE and time.time() - _CACHE[key][0] < CACHE_S:
        return _CACHE[key][1]
    info = (fetch or _ydl_flat)(url + "/videos", limit)
    name = info.get("channel") or info.get("uploader") or info.get("title", "").replace(" - Videos", "")
    vids = [v for v in (normalize_entry(e, now, name) for e in info.get("entries") or []) if v]
    res = {"channel": name, "url": url, "latest": vids, "viral": viral(vids)[:12]}
    _CACHE[key] = (time.time(), res)
    return res


def cc_search(query: str, limit: int = 20, fetch=None, now=None, api=None) -> list[dict]:
    """YouTube search filtered to Creative Commons (CC BY) videos: the Data API when `api(q, limit)` is given
    (YouTube connected), else yt-dlp."""
    from urllib.parse import quote_plus
    q = (query or "").strip()
    if not q:
        raise ValueError("Type something to search for.")
    if api is not None:
        try:
            res = api(q, limit)
            for v in res:
                v.setdefault("license", "Creative Commons (YouTube Data API)")
            return res[:limit]
        except Exception:   # quota / auth trouble -> fall back to yt-dlp
            pass
    url = f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={CC_SP}"
    info = (fetch or _ydl_flat)(url, limit)
    out = []
    for e in info.get("entries") or []:
        v = normalize_entry(e, now)
        if v:
            v["license"] = "Creative Commons (YouTube filter)"
            out.append(v)
    return out[:limit]


# ---------------------------------------------------------------- watcher
DEFAULT_WATCH = {"enabled": False, "hours": 6, "mode": "review", "channels": [], "preset": "", "privacy": "private"}


def load_state() -> dict:
    with _LOCK:
        try:
            st = read_json(state_path()) if state_path().is_file() else {}
        except (OSError, ValueError):
            st = {}
        st.setdefault("watch", {})
        st["watch"] = {**DEFAULT_WATCH, **st["watch"]}
        st.setdefault("seen", {})
        st.setdefault("new", [])
        st.setdefault("last_check", 0)
        return st


def save_state(st: dict):
    with _LOCK:
        write_json(state_path(), st, indent=1)


def set_watch(**kw) -> dict:
    with _LOCK:
        st = load_state()
        w = st["watch"]
        if "enabled" in kw:
            w["enabled"] = bool(kw["enabled"])
        if "hours" in kw:
            w["hours"] = max(1.0, min(float(kw["hours"]), 168.0))
        if "mode" in kw:
            w["mode"] = "autoclip" if kw["mode"] == "autoclip" else "review"
        if "channels" in kw:
            w["channels"] = [normalize_url(u) for u in kw["channels"] or []]
        if "preset" in kw:
            w["preset"] = str(kw["preset"] or "")[:40]
        if "privacy" in kw:
            w["privacy"] = kw["privacy"] if kw["privacy"] in ("public", "unlisted", "private") else "private"
        save_state(st)
        return w


def due(st: dict, now: float | None = None) -> bool:
    w = st["watch"]
    return bool(w["enabled"] and w["channels"]) and (now or time.time()) - st.get("last_check", 0) >= w["hours"] * 3600


def check_new(fetch=None, now=None) -> list[dict]:
    """Look at every watched channel; return videos not seen before. The first check of a channel only
    remembers what is there (so you get uploads from now on, not the whole back catalogue)."""
    st = load_state()
    found = []
    for url in st["watch"]["channels"]:
        try:
            res = channel_videos(url, 15, fetch=fetch, now=now, use_cache=False)
        except Exception:
            continue
        ids = [v["id"] for v in res["latest"]]
        seen = st["seen"].get(url)
        if seen is None:
            st["seen"][url] = ids
            continue
        new = [v for v in res["latest"] if v["id"] not in seen]
        st["seen"][url] = list(dict.fromkeys(ids + seen))[:300]
        for v in new:
            v["found_at"] = now or time.time()
            v["channel_url"] = url
        found += new
    existing = {v["id"] for v in st["new"]}
    st["new"] = ([v for v in found if v["id"] not in existing] + st["new"])[:100]
    st["last_check"] = now or time.time()
    save_state(st)
    return found


def dismiss_new(ids=None):
    with _LOCK:
        st = load_state()
        st["new"] = [] if ids is None else [v for v in st["new"] if v["id"] not in set(ids)]
        save_state(st)
