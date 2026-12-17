"""Postiz public API: upload a short and schedule it to connected channels.

Docs relied on (public API, current as of 2026-12):
  https://docs.postiz.com/public-api/introduction
  https://docs.postiz.com/public-api/integrations/list
  https://docs.postiz.com/public-api/uploads/upload-file
  https://docs.postiz.com/public-api/uploads/media-status
  https://docs.postiz.com/public-api/posts/create
  https://docs.postiz.com/public-api/providers/youtube
  https://docs.postiz.com/public-api/providers/instagram
  https://docs.postiz.com/cli/authentication   (POSTIZ_API_URL / POSTIZ_API_KEY)

Auth: the API key from Postiz Settings goes in the Authorization header as the
raw key (no "Bearer " prefix). The key is never logged in full; only a mask.

Base URL:
  Cloud default  POSTIZ_API_URL=https://api.postiz.com   ->  .../public/v1
  Self-hosted    POSTIZ_API_URL=https://your.domain      ->  .../api/public/v1
  Already ending in /public/v1 is used as-is.

YouTube settings require `title` and `type` (visibility: public / unlisted / private),
not a "short" type — Postiz has no Shorts-specific field. A vertical 1080×1920 MP4
is treated as a Short by YouTube itself. Instagram Reels: one video with post_type
"post". TikTok and Facebook are optional when those integrations are connected.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import metadata as metamod
from . import settings as settingsmod
from . import youtube as yt

CLOUD_HOST = "https://api.postiz.com"
DEFAULT_API_URL = CLOUD_HOST
UA = "ShortsClipCreator/1.0 (Postiz)"

# Integrations we can send a vertical short to.
VIDEO_PROVIDERS = ("youtube", "instagram", "instagram-standalone", "tiktok", "facebook")
# Friendlier labels in the UI / CLI
PROVIDER_LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram Reels",
    "instagram-standalone": "Instagram Reels",
    "tiktok": "TikTok",
    "facebook": "Facebook",
}


class PostizError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.message, self.status, self.detail = message, status, detail

    def __str__(self):
        return self.message


def mask_key(v: str | None) -> str:
    return settingsmod.mask(v or "")


def api_root(url: str | None = None) -> str:
    """Turn POSTIZ_API_URL into the public API root (…/public/v1)."""
    u = (url if url is not None else os.environ.get("POSTIZ_API_URL") or DEFAULT_API_URL).strip().rstrip("/")
    if not u:
        u = DEFAULT_API_URL
    if not u.startswith("http://") and not u.startswith("https://"):
        u = "https://" + u
    if u.endswith("/public/v1"):
        return u
    host = u.split("/")[2].split(":")[0].lower() if "://" in u else ""
    if host == "api.postiz.com" or u in (CLOUD_HOST, CLOUD_HOST + "/"):
        return CLOUD_HOST + "/public/v1"
    if u.endswith("/api"):
        return u + "/public/v1"
    return u + "/api/public/v1"


def api_key() -> str:
    return (os.environ.get("POSTIZ_API_KEY") or "").strip().strip('"').strip("'")


def configured() -> bool:
    return bool(api_key())


def _headers(key: str | None = None, content_type: str | None = None) -> dict:
    h = {"Authorization": key if key is not None else api_key(), "User-Agent": UA, "Accept": "application/json"}
    if content_type:
        h["Content-Type"] = content_type
    return h


def _scrub(text: str, key: str = "") -> str:
    text = str(text or "")
    for secret in {key, api_key()}:
        if secret and secret in text:
            text = text.replace(secret, mask_key(secret))
    return text


def request(method: str, path: str, *, body: bytes | None = None, headers: dict | None = None,
            timeout: float = 60, retries: int = 4, key: str | None = None, raw=False):
    """HTTP to the Postiz public API. Retries 429 and 5xx with backoff. Never includes the key in errors."""
    key = key if key is not None else api_key()
    if not key:
        raise PostizError("No Postiz API key. Add POSTIZ_API_KEY in Settings (or keys.txt / .env).")
    url = path if path.startswith("http") else api_root().rstrip("/") + "/" + path.lstrip("/")
    last: Exception | None = None
    for attempt in range(retries + 1):
        req = Request(url, data=body, method=method.upper(), headers=headers or _headers(key))
        try:
            with urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                if raw:
                    return resp.status, data, dict(resp.headers)
                if not data:
                    return None
                try:
                    return json.loads(data.decode("utf-8", "replace"))
                except ValueError:
                    raise PostizError("Postiz returned a non-JSON response.", status=getattr(resp, "status", None),
                                      detail=_scrub(data[:500].decode("utf-8", "replace"), key))
        except HTTPError as e:
            payload = e.read().decode("utf-8", "replace") if e.fp else ""
            last = PostizError(_explain(e.code, payload, key), status=e.code, detail=_scrub(payload, key))
            if e.code == 429 or e.code >= 500:
                wait = _retry_after(e, attempt)
                time.sleep(wait)
                continue
            raise last from None
        except URLError as e:
            last = PostizError(f"Could not reach Postiz ({_scrub(getattr(e, 'reason', e), key)}).",
                               detail=_scrub(str(e), key))
            time.sleep(min(2 ** attempt, 16))
            continue
    raise last or PostizError("Postiz request failed.")


def _retry_after(err: HTTPError, attempt: int) -> float:
    try:
        raw = err.headers.get("Retry-After") if err.headers else None
        if raw:
            return max(1.0, min(float(raw), 60.0))
    except (TypeError, ValueError):
        pass
    return min(2 ** attempt, 30)


def _explain(status: int, payload: str, key: str) -> str:
    payload = _scrub(payload, key)
    try:
        d = json.loads(payload)
        msg = d.get("message") or d.get("error") or d.get("detail") or ""
        if isinstance(msg, dict):
            msg = msg.get("message") or str(msg)
    except ValueError:
        msg = payload.strip()[:300]
    if status == 401:
        return "Postiz rejected the API key (unauthorized). Check POSTIZ_API_KEY in Settings."
    if status == 403:
        return "Postiz forbade this action (wrong organisation or a disabled channel)."
    if status == 404:
        return "Postiz could not find that resource (wrong API URL or a deleted id)."
    if status == 413:
        return "The file is too large for Postiz. Use a shorter clip or a smaller export."
    if status == 429:
        return "Postiz rate limit reached (create-post is capped per hour). Try again later."
    return f"Postiz error {status}" + (f": {msg}" if msg else ".")


# ---------------------------------------------------------------- status / channels
def status() -> dict:
    """Safe-to-show status (key is masked, never full)."""
    key = api_key()
    url = api_root()
    st = {"configured": bool(key), "api_url": url, "masked_key": mask_key(key) if key else "",
          "ok": False, "channels": [], "message": ""}
    if not key:
        st["message"] = "No POSTIZ_API_KEY set."
        return st
    try:
        ch = list_integrations(key=key)
        st.update(ok=True, channels=ch,
                  message=f"Connected to Postiz ({len(ch)} channel(s) that can take a short).")
    except PostizError as e:
        st["message"] = str(e)
    return st


def list_integrations(key: str | None = None, video_only: bool = True) -> list[dict]:
    data = request("GET", "/integrations", key=key, timeout=30)
    rows = data if isinstance(data, list) else (data.get("integrations") or data.get("data") or [])
    out = []
    for it in rows:
        if not isinstance(it, dict) or not it.get("id"):
            continue
        ident = str(it.get("identifier") or it.get("provider") or "").lower()
        if video_only and ident not in VIDEO_PROVIDERS:
            continue
        if it.get("disabled"):
            continue
        out.append({
            "id": str(it["id"]),
            "name": it.get("name") or it.get("profile") or ident,
            "identifier": ident,
            "label": PROVIDER_LABELS.get(ident, ident or "Channel"),
            "profile": it.get("profile") or "",
            "picture": it.get("picture") or "",
            "disabled": False,
        })
    return out


def resolve_channels(spec: str | list | None, integrations: list[dict] | None = None) -> list[dict]:
    """'id,id' or names / provider labels -> integration dicts. Empty spec = all video channels."""
    integrations = integrations if integrations is not None else list_integrations()
    if not integrations:
        raise PostizError("No Postiz channels that can take a short (connect YouTube in Postiz, at least).")
    if not spec:
        return list(integrations)
    wanted = [s.strip() for s in (spec.split(",") if isinstance(spec, str) else list(spec)) if str(s).strip()]
    if not wanted:
        return list(integrations)
    by_id = {c["id"]: c for c in integrations}
    by_name = {c["name"].lower(): c for c in integrations}
    by_ident = {}
    for c in integrations:
        by_ident.setdefault(c["identifier"], []).append(c)
        by_ident.setdefault(c["label"].lower(), []).append(c)
    out, seen = [], set()
    for w in wanted:
        hit = by_id.get(w) or by_name.get(w.lower())
        if not hit:
            pool = by_ident.get(w.lower()) or by_ident.get(w.lower().replace("reels", "").strip())
            if pool:
                hit = pool[0]
        if not hit:
            raise PostizError(f"No Postiz channel matching {w!r}. Use: "
                              + ", ".join(f"{c['name']} ({c['label']}, {c['id']})" for c in integrations))
        if hit["id"] not in seen:
            out.append(hit)
            seen.add(hit["id"])
    return out


# ---------------------------------------------------------------- upload
def _multipart(fields: dict, file_field: str, path: Path, content_type: str) -> tuple[bytes, str]:
    boundary = "----Shorts" + uuid.uuid4().hex
    cr = b"\r\n"
    chunks = []
    for k, v in fields.items():
        chunks += [f"--{boundary}".encode(), cr,
                   f'Content-Disposition: form-data; name="{k}"'.encode(), cr, cr,
                   str(v).encode(), cr]
    data = Path(path).read_bytes()
    chunks += [f"--{boundary}".encode(), cr,
               f'Content-Disposition: form-data; name="{file_field}"; filename="{Path(path).name}"'.encode(), cr,
               f"Content-Type: {content_type}".encode(), cr, cr, data, cr,
               f"--{boundary}--".encode(), cr]
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def upload_file(path, *, adjust: bool = False, key: str | None = None, log=None) -> dict:
    """Upload a local file. Returns {id, path, status}. Video is video/mp4; covers are image/jpeg."""
    path = Path(path)
    if not path.is_file():
        raise PostizError(f"File not found: {path}")
    mime = "video/mp4" if path.suffix.lower() in {".mp4", ".m4v", ".mov"} else \
        {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(
            path.suffix.lower(), "application/octet-stream")
    fields = {"adjust": "true"} if adjust else {}
    body, ctype = _multipart(fields, "file", path, mime)
    if log:
        log(f"  Postiz: uploading {path.name} ({path.stat().st_size / 1048576:.1f} MB)")
    data = request("POST", "/upload", body=body, headers=_headers(key, ctype), timeout=300, key=key)
    if not isinstance(data, dict) or not data.get("id") or not data.get("path"):
        raise PostizError("Postiz upload did not return an id and path.", detail=_scrub(str(data)[:400]))
    return {"id": data["id"], "path": data["path"], "status": data.get("status") or "ready"}


def media_status(media_id: str, key: str | None = None) -> dict:
    return request("GET", f"/media/{media_id}/status", key=key, timeout=30) or {}


def wait_ready(media: dict, key: str | None = None, timeout: float = 120, log=None) -> dict:
    """If upload was adjust=true and status is processing, poll until ready (or keep the original)."""
    if (media.get("status") or "ready") != "processing":
        return media
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(3)
        st = media_status(media["id"], key=key)
        media = {**media, **{k: st[k] for k in ("id", "path", "status", "warning", "error") if k in st}}
        if media.get("status") in ("ready", "failed"):
            if media.get("warning") and log:
                log(f"  Postiz: media warning: {media['warning']}")
            return media
        if log:
            log("  Postiz: waiting for media to finish adjusting…")
    if log:
        log("  Postiz: media still processing; scheduling with the file as uploaded.")
    return media


# ---------------------------------------------------------------- settings per provider
def _title(meta: dict) -> str:
    t = yt.clean_text(meta.get("title") or "Untitled short").strip()[:100]
    return t if len(t) >= 2 else (t + " short")[:100]


def _tags(meta: dict) -> list[dict]:
    out, seen = [], set()
    for h in meta.get("hashtags") or []:
        v = str(h).lstrip("#").strip()
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append({"value": v, "label": v})
        if len(out) >= 12:
            break
    return out


def _tiktok_privacy(privacy: str) -> str:
    return {"private": "SELF_ONLY", "unlisted": "SELF_ONLY"}.get(privacy, "PUBLIC_TO_EVERYONE")


def settings_for(ident: str, meta: dict, privacy: str = "public") -> dict:
    """Provider `settings` object (includes required __type)."""
    ident = (ident or "").lower()
    privacy = privacy if privacy in ("public", "unlisted", "private") else "public"
    if ident == "youtube":
        s = {"__type": "youtube", "title": _title(meta), "type": privacy,
             "selfDeclaredMadeForKids": "no", "tags": _tags(meta), "made_with_ai": False}
        thumb = meta.get("_thumbnail")
        if thumb and thumb.get("id") and thumb.get("path"):
            s["thumbnail"] = {"id": thumb["id"], "path": thumb["path"]}
        return s
    if ident in ("instagram", "instagram-standalone"):
        return {"__type": ident, "post_type": "post", "is_trial_reel": False, "collaborators": []}
    if ident == "tiktok":
        return {"__type": "tiktok", "privacy_level": _tiktok_privacy(privacy),
                "duet": True, "stitch": True, "comment": True, "autoAddMusic": "no",
                "brand_content_toggle": False, "brand_organic_toggle": False,
                "content_posting_method": "DIRECT_POST"}
    if ident == "facebook":
        return {"__type": "facebook"}
    return {"__type": ident or "youtube"}


def _caption(meta: dict) -> str:
    return yt.compose_description(meta)[:2200]


def build_post_body(channels: list[dict], media: dict, meta: dict, *,
                    typ: str = "schedule", when_iso: str | None = None, privacy: str = "public") -> dict:
    typ = typ if typ in ("now", "schedule", "draft") else "schedule"
    date = when_iso or yt.format_publish_at(yt.now_utc())
    image = [{"id": media["id"], "path": media["path"]}]
    posts = []
    for ch in channels:
        posts.append({
            "integration": {"id": ch["id"]},
            "value": [{"content": _caption(meta) if ch["identifier"] != "youtube" else _caption(meta),
                       "image": image}],
            "settings": settings_for(ch["identifier"], meta, privacy),
        })
    return {"type": typ, "date": date, "shortLink": False, "tags": [], "posts": posts}


def create_post(body: dict, key: str | None = None) -> list[dict]:
    data = request("POST", "/posts", body=json.dumps(body).encode("utf-8"),
                   headers=_headers(key, "application/json"), timeout=120, key=key)
    return parse_post_ids(data)


def parse_post_ids(data) -> list[dict]:
    """Normalise the create-post response to [{postId, integration}, ...]."""
    rows = data if isinstance(data, list) else (data.get("posts") or data.get("data") or [data] if data else [])
    out = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        pid = it.get("postId") or it.get("id") or it.get("post_id")
        integ = it.get("integration")
        if isinstance(integ, dict):
            integ = integ.get("id")
        if pid:
            out.append({"postId": str(pid), "integration": str(integ or "")})
    if not out and data:
        # some versions return a single object
        raise PostizError("Postiz accepted the request but returned no post id.", detail=str(data)[:400])
    return out


# ---------------------------------------------------------------- high-level: one short -> channels
def post_short(mp4, channels, *, when=None, privacy: str = "public", typ: str | None = None,
               key: str | None = None, log=None, adjust: bool = False) -> dict:
    """Upload short_NN.mp4 (and its cover if present) and create/schedule the post.

    `when` is an aware datetime or an ISO string; None means publish now.
    `channels` is a list of integration dicts (or ids, resolved).
    """
    mp4 = Path(mp4)
    meta = metamod.load(mp4) or metamod.save(mp4, metamod.heuristic({"title": mp4.stem, "text": ""}))
    if isinstance(channels, (str, list)) and (not channels or isinstance(channels[0] if channels else "", str)):
        channels = resolve_channels(channels)
    cover = mp4.with_name(mp4.stem + "_cover.jpg")
    if cover.is_file() and any(c["identifier"] == "youtube" for c in channels):
        try:
            thumb = upload_file(cover, key=key, log=log)
            meta = {**meta, "_thumbnail": thumb}
        except PostizError as e:
            if log:
                log(f"  Postiz: cover upload skipped ({e})")
    media = upload_file(mp4, adjust=adjust, key=key, log=log)
    media = wait_ready(media, key=key, log=log)
    if when is None and typ is None:
        typ = "now"
        when_iso = yt.format_publish_at(yt.now_utc())
    else:
        typ = typ or "schedule"
        if hasattr(when, "isoformat"):
            when_iso = yt.format_publish_at(when)
        else:
            when_iso = str(when)
    body = build_post_body(channels, media, meta, typ=typ, when_iso=when_iso, privacy=privacy)
    ids = create_post(body, key=key)
    if log:
        names = ", ".join(f"{c['name']} ({c['label']})" for c in channels)
        when_s = "now" if typ == "now" else yt.fmt_local(when_iso)
        log(f"  Postiz: scheduled {mp4.name} on {names} for {when_s} → " + ", ".join(i["postId"] for i in ids))
    return {"file": str(mp4), "title": meta.get("title"), "posts": ids, "type": typ,
            "publish_at": when_iso, "channels": [{"id": c["id"], "name": c["name"], "identifier": c["identifier"]}
                                                 for c in channels], "media": media}


def post_folder(paths, channels, *, slots=None, privacy: str = "public", typ_if_no_slot: str = "now",
                key: str | None = None, log=None) -> list[dict]:
    """Post every short_*.mp4. `slots` is a list of datetimes (or None = now) the same length as files."""
    files = _short_files(paths)
    if not files:
        raise PostizError("No shorts found (looking for short_*.mp4).")
    channels = resolve_channels(channels) if not (channels and isinstance(channels, list)
                                                  and isinstance(channels[0], dict) and "identifier" in channels[0]) \
        else channels
    slots = list(slots or [None] * len(files))
    if len(slots) < len(files):
        slots = slots + [None] * (len(files) - len(slots))
    out = []
    for f, slot in zip(files, slots):
        out.append(post_short(f, channels, when=slot, privacy=privacy,
                              typ=("schedule" if slot else typ_if_no_slot), key=key, log=log))
    return out


def _short_files(paths) -> list[Path]:
    out = []
    for p in (paths if isinstance(paths, (list, tuple)) else [paths]):
        p = Path(p).expanduser()
        if p.is_dir():
            out += sorted(p.rglob("short_*.mp4"))
        elif p.suffix.lower() == ".mp4" and p.is_file():
            out.append(p)
    return out
