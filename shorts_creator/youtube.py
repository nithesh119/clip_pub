"""YouTube Data API v3: OAuth (installed-app flow), channel info, uploads, time helpers.

Setup (once): put client_secret.json (any client_secret*.json) from YOUR Google Cloud project next to
setup.bat / start.bat, then press "Connect YouTube" in the app on the PC. The OAuth token is stored in
youtube_token.json in the same folder. It is never logged, never shown in the UI and never put in the zip.

The Google libraries are imported lazily: without them (or without client_secret.json) the rest of the
app works exactly as before.
"""
from __future__ import annotations

import json
import os
import socket
import time
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

from .utils import ROOT, read_json, write_json

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]
PACIFIC = "America/Los_Angeles"   # the YouTube API quota resets at midnight Pacific time
DEFAULT_TZ = "Asia/Kolkata"


# ---------------------------------------------------------------- files
def app_dir() -> Path:
    return Path(os.environ.get("YT_APP_DIR") or ROOT)


def find_client_secret() -> Path | None:
    """YT_CLIENT_SECRET, else client_secret.json, else the newest client_secret*.json in the app folder."""
    env = os.environ.get("YT_CLIENT_SECRET")
    if env and Path(env).expanduser().is_file():
        return Path(env).expanduser()
    d = app_dir()
    exact = d / "client_secret.json"
    if exact.is_file():
        return exact
    cands = sorted((p for p in d.glob("client_secret*.json") if p.is_file()), key=lambda p: -p.stat().st_mtime)
    return cands[0] if cands else None


def token_path() -> Path:
    return Path(os.environ.get("YT_TOKEN_FILE") or (app_dir() / "youtube_token.json"))


def libs_available() -> bool:
    try:
        import google_auth_oauthlib.flow  # noqa: F401
        import googleapiclient.discovery  # noqa: F401
        return True
    except ImportError:
        return False


def _config_daily_uploads():
    """daily_uploads from config/autopilot.json (the dashboard's 'Daily YouTube upload limit')."""
    import json
    p = Path(__file__).resolve().parent.parent / "config" / "autopilot.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8")).get("daily_uploads")
        if raw not in (None, ""):
            return max(1, int(float(raw)))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def daily_cap() -> int:
    """Uploads allowed per YouTube quota day: config/autopilot.json daily_uploads, else YT_DAILY_UPLOADS, else 6."""
    cfg = _config_daily_uploads()
    if cfg is not None:
        return cfg
    try:
        return max(1, int(float(os.environ.get("YT_DAILY_UPLOADS", 6))))
    except ValueError:
        return 6


# ---------------------------------------------------------------- time helpers
def _zone(name: str) -> tzinfo | None:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:          # no tz database (Windows without the tzdata package)
        return None


def local_tz() -> tzinfo:
    """YT_TIMEZONE if set, else the PC's timezone (Asia/Kolkata on an Indian PC)."""
    name = os.environ.get("YT_TIMEZONE", "").strip()
    if name:
        z = _zone(name)
        if z:
            return z
    return datetime.now().astimezone().tzinfo or (_zone(DEFAULT_TZ) or timezone(timedelta(hours=5, minutes=30)))


def tz_label() -> str:
    name = os.environ.get("YT_TIMEZONE", "").strip()
    if name and _zone(name):
        return name
    now = datetime.now().astimezone()
    off = now.utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    label = f"UTC{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
    return f"{now.tzname()} ({label})" if now.tzname() and not now.tzname().startswith(("UTC", "+", "-")) else label


def pacific_tz() -> tzinfo:
    z = _zone(PACIFIC)
    if z:
        return z

    class _PacificFallback(tzinfo):   # US DST rules, used only if the tz database is missing
        def utcoffset(self, dt):
            return timedelta(hours=-8) + self.dst(dt)

        def dst(self, dt):
            y = dt.year
            mar = datetime(y, 3, 8 + (6 - datetime(y, 3, 8).weekday()) % 7, 2)
            nov = datetime(y, 11, 1 + (6 - datetime(y, 11, 1).weekday()) % 7, 2)
            naive = dt.replace(tzinfo=None)
            return timedelta(hours=1) if mar <= naive < nov else timedelta(0)

        def tzname(self, dt):
            return "PT"
    return _PacificFallback()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def quota_day(now: datetime | None = None) -> str:
    """The YouTube quota day (Pacific calendar date) that `now` falls in."""
    now = now or now_utc()
    return now.astimezone(pacific_tz()).date().isoformat()


def next_quota_reset(now: datetime | None = None) -> datetime:
    """Next midnight Pacific, as an aware UTC datetime."""
    now = now or now_utc()
    p = now.astimezone(pacific_tz())
    nxt = datetime.combine(p.date() + timedelta(days=1), datetime.min.time(), tzinfo=pacific_tz())
    return nxt.astimezone(timezone.utc)


def parse_local(value: str, tz: tzinfo | None = None) -> datetime:
    """'2026-11-26T09:00' / '2026-11-26 09:00' (local wall time, or with an explicit offset) -> aware UTC."""
    s = str(value or "").strip().replace(" ", "T")
    if not s:
        raise ValueError("Pick a date and time.")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError(f"Date/time not understood: {value!r} (use YYYY-MM-DD HH:MM)")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz or local_tz())
    return dt.astimezone(timezone.utc)


def format_publish_at(dt: datetime) -> str:
    """Aware (or naive = local) datetime -> RFC 3339 UTC string for status.publishAt, e.g. 2026-11-26T03:30:00Z."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz())
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)


def fmt_local(dt_or_s, tz: tzinfo | None = None) -> str:
    dt = parse_utc(dt_or_s) if isinstance(dt_or_s, str) else dt_or_s
    return dt.astimezone(tz or local_tz()).strftime("%a %d %b %Y, %I:%M %p").replace(" 0", " ")


def parse_times(times) -> list[tuple[int, int]]:
    """'09:00, 14:00, 7pm' or a list -> sorted unique [(h, m)]."""
    if isinstance(times, str):
        times = [t for t in times.replace(";", ",").split(",")]
    out = set()
    for t in times or []:
        t = str(t).strip().lower().replace(".", ":")
        if not t:
            continue
        pm, am = t.endswith("pm"), t.endswith("am")
        t = t[:-2].strip() if (pm or am) else t
        try:
            h, m = (t.split(":") + ["0"])[:2]
            h, m = int(h), int(m)
        except ValueError:
            raise ValueError(f"Time not understood: {t!r} (use HH:MM, e.g. 09:00 or 19:30)")
        if pm and h < 12:
            h += 12
        if am and h == 12:
            h = 0
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError(f"Time out of range: {t!r}")
        out.add((h, m))
    return sorted(out)


def assign_slots(n: int, per_day: int, times, start: date | str, days: int, tz: tzinfo | None = None,
                 now: datetime | None = None, taken=(), min_lead_min: int = 20) -> list[datetime]:
    """Publish slots for n clips: `per_day` posts a day at the given times of day (local), from `start`
    for `days` days. Slots in the past (or less than min_lead_min minutes away) and slots already taken
    by other scheduled uploads are skipped. Returns aware UTC datetimes in order. Raises ValueError if
    there are not enough slots."""
    tz = tz or local_tz()
    now = now or now_utc()
    if n <= 0:
        return []
    if isinstance(start, str):
        start = date.fromisoformat(start.strip())
    hm = parse_times(times)
    per_day = int(per_day)
    if per_day < 1:
        raise ValueError("Posts per day must be at least 1.")
    if len(hm) < per_day:
        raise ValueError(f"Give at least {per_day} times of day for {per_day} posts per day (you gave {len(hm)}).")
    hm = hm[:per_day] if len(hm) == per_day else _spread(hm, per_day)
    taken_keys = {_slot_key(t) for t in taken}
    earliest = now + timedelta(minutes=min_lead_min)
    slots = []
    for d in range(int(days)):
        day = start + timedelta(days=d)
        for h, m in hm:
            dt = datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(timezone.utc)
            if dt < earliest or _slot_key(dt) in taken_keys:
                continue
            slots.append(dt)
            if len(slots) == n:
                return slots
    raise ValueError(f"Only {len(slots)} free future slots for {n} clips with {per_day}/day over {days} day(s) "
                     f"from {start.isoformat()}. Add days, add posts per day, or pick a later start date.")


def _spread(hm, k):
    """More times than posts per day: use the first k."""
    return hm[:k]


def _slot_key(dt) -> str:
    if isinstance(dt, str):
        dt = parse_utc(dt)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")


# ---------------------------------------------------------------- auth
def _creds_from_file():
    from google.oauth2.credentials import Credentials
    p = token_path()
    if not p.is_file():
        return None, {}
    try:
        data = read_json(p)
    except (OSError, ValueError):
        return None, {}
    info = data.get("credentials") if isinstance(data, dict) and "credentials" in data else data
    try:
        creds = Credentials.from_authorized_user_info(info, SCOPES)
    except (ValueError, KeyError, TypeError):
        return None, {}
    return creds, (data.get("channel") or {}) if isinstance(data, dict) else {}


def _save_token(creds, channel: dict | None):
    p = token_path()
    write_json(p, {"credentials": json.loads(creds.to_json()), "channel": channel or {}}, indent=1)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


INVALID_GRANT_MSG = (
    "YouTube sign-in was revoked or expired (invalid_grant). Reconnect YouTube in the dashboard; "
    "make sure the Google app is In production."
)

RUNNER_SECRET_NAMES = ("YT_REFRESH_TOKEN", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")


def mask_in_actions(*values: str):
    """Hide secret values in GitHub Actions logs. No-op elsewhere. Never prints the value itself."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    for v in values:
        v = (v or "").strip()
        if v:
            print(f"::add-mask::{v}", flush=True)


def _dashboard_refresh_token() -> str:
    """Fallback only: the dashboard keeps an encrypted copy when it could not write the GitHub secret."""
    url = (os.environ.get("DASHBOARD_URL") or "").rstrip("/")
    secret = os.environ.get("RUNNER_SECRET") or ""
    if not url or not secret:
        return ""
    import urllib.request
    try:
        req = urllib.request.Request(f"{url}/api/runner-youtube-token",
                                     headers={"X-Runner-Secret": secret, "User-Agent": "ShortsClipCreator-runner"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""


def runner_env_credentials(fetch_dashboard: bool = True):
    """Build Google credentials from YT_REFRESH_TOKEN + GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET.

    Primary path: the dashboard's Connect YouTube button writes YT_REFRESH_TOKEN as a GitHub secret,
    and the workflow passes it to the runner as an environment variable. Fallback: ask the dashboard
    (DASHBOARD_URL + RUNNER_SECRET). Returns None when no refresh token is available anywhere.
    Does not write any token file.
    """
    if not libs_available():
        return None
    refresh = (os.environ.get("YT_REFRESH_TOKEN") or "").strip()
    if not refresh and fetch_dashboard:
        refresh = _dashboard_refresh_token()
    if not refresh:
        return None
    cid = (os.environ.get("GOOGLE_CLIENT_ID") or "").strip()
    csec = (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip()
    if not cid or not csec:
        raise NotConnected("YT_REFRESH_TOKEN is set, but GOOGLE_CLIENT_ID and/or GOOGLE_CLIENT_SECRET are missing. "
                           "Add both as GitHub secrets (the same Google web OAuth client used by the dashboard).")
    mask_in_actions(refresh, csec)
    from google.oauth2.credentials import Credentials
    return Credentials(token=None, refresh_token=refresh, token_uri="https://oauth2.googleapis.com/token",
                       client_id=cid, client_secret=csec, scopes=list(SCOPES))


def is_invalid_grant(e: Exception) -> bool:
    return "invalid_grant" in str(e).lower()


def get_credentials():
    """Valid credentials (refreshed and re-saved if needed) or None when not connected.

    Runner: environment secrets first (no token file). Local app: youtube_token.json as before.
    """
    if not libs_available():
        return None
    env_creds = runner_env_credentials()
    if env_creds is not None:
        from google.auth.transport.requests import Request as GRequest
        try:
            env_creds.refresh(GRequest())
        except Exception as e:  # noqa: BLE001
            if is_invalid_grant(e):
                raise NotConnected(INVALID_GRANT_MSG) from e
            raise
        return env_creds
    creds, channel = _creds_from_file()
    if creds is None:
        return None
    if not creds.valid and creds.refresh_token:
        from google.auth.transport.requests import Request as GRequest
        creds.refresh(GRequest())          # raises google.auth.exceptions.RefreshError when revoked
        _save_token(creds, channel)
    return creds if creds.valid else None


def build_service(creds=None):
    from googleapiclient.discovery import build
    creds = creds or get_credentials()
    if creds is None:
        raise NotConnected("YouTube is not connected. Press 'Connect YouTube' in the dashboard "
                           "(the runner reads the YT_REFRESH_TOKEN GitHub secret), or connect it in the local app.")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


class NotConnected(Exception):
    pass


def fetch_channel(service) -> dict:
    r = service.channels().list(part="snippet", mine=True).execute()
    items = r.get("items") or []
    if not items:
        return {"id": "", "title": "(no YouTube channel on this Google account)"}
    it = items[0]
    return {"id": it.get("id", ""), "title": it.get("snippet", {}).get("title", "")}


class BadClientSecret(ValueError):
    pass


def check_client_secret(path: Path):
    """Friendly errors for the usual mistakes (wrong file, 'Web application' client instead of 'Desktop app')."""
    try:
        data = read_json(path)
    except (OSError, ValueError):
        raise BadClientSecret(f"{path.name} is not a valid JSON file. Download the OAuth client JSON again from "
                              "Google Cloud > APIs & Services > Credentials.")
    if isinstance(data, dict) and "web" in data:
        raise BadClientSecret(f"{path.name} is for a 'Web application' client. Create an OAuth client of type "
                              "'Desktop app' instead and download that JSON (see README).")
    if not (isinstance(data, dict) and isinstance(data.get("installed"), dict) and data["installed"].get("client_id")):
        raise BadClientSecret(f"{path.name} doesn't look like an OAuth client file. In Google Cloud create "
                              "Credentials > OAuth client ID > Desktop app, then download the JSON.")


def connect(open_browser: bool = True, timeout: int = 300, log=print) -> dict:
    """Run the installed-app OAuth flow with a temporary local web server on this PC. Saves the token
    and returns the channel {id, title}."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    secret = find_client_secret()
    if secret is None:
        raise FileNotFoundError("client_secret.json not found next to start.bat (see README: YouTube posting).")
    check_client_secret(secret)
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    log(f"[youtube] opening Google sign-in in the browser on this PC (client file: {secret.name})")
    creds = flow.run_local_server(host="localhost", port=0, open_browser=open_browser, timeout_seconds=timeout,
                                  authorization_prompt_message="Sign in to Google in the browser window: {url}",
                                  success_message="YouTube connected. You can close this tab and go back to Shorts Creator.")
    if creds is None:
        raise TimeoutError("Google sign-in was not finished in time.")
    channel = fetch_channel(build_service(creds))
    _save_token(creds, channel)
    log(f"[youtube] connected channel: {channel.get('title')}")
    return channel


def disconnect(revoke: bool = True) -> bool:
    """Delete the local token (and revoke it at Google, best effort). Returns True if a token existed."""
    p = token_path()
    if not p.exists():
        return False
    if revoke:
        try:
            creds, _ = _creds_from_file()
            tok = creds and (creds.refresh_token or creds.token)
            if tok:
                import urllib.parse
                import urllib.request
                req = urllib.request.Request("https://oauth2.googleapis.com/revoke",
                                             data=urllib.parse.urlencode({"token": tok}).encode(), method="POST",
                                             headers={"Content-Type": "application/x-www-form-urlencoded"})
                urllib.request.urlopen(req, timeout=10).close()
        except Exception:
            pass     # token already invalid / offline: deleting the local file is what matters
    try:
        p.unlink()
    except OSError:
        pass
    return True


def status() -> dict:
    """Safe to show in the UI: never contains tokens."""
    secret = find_client_secret()
    out = {"libs": libs_available(), "client_secret": bool(secret), "client_secret_name": secret.name if secret else "",
           "connected": False, "channel": None}
    if out["libs"] and token_path().is_file():
        try:
            creds, channel = _creds_from_file()
            if creds is not None and (creds.valid or creds.refresh_token):
                out.update(connected=True, channel=channel.get("title") or "(channel)")
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- upload
def compose_description(meta: dict) -> str:
    from . import metadata as metamod
    desc = clean_text((meta.get("description") or "").strip())
    line = metamod.credit_line(meta)
    body = metamod._OLD_CREDIT.sub("", desc).replace(line, "").strip() if line else desc
    tags = [t for t in (meta.get("hashtags") or []) if t]
    missing = " ".join(t for t in tags if t.lower() not in body.lower())[:400]
    # YouTube allows 5000 characters: trim the text, never the courtesy line for the creator
    if line:
        return clean_text(metamod.fit_with_credit(body, line, 4900, tail=missing))
    return clean_text((body + ("\n\n" + missing if missing else "")).strip())[:4900]


def clean_text(s: str) -> str:
    return str(s or "").replace("<", "‹").replace(">", "›")


def video_body(meta: dict, privacy: str = "public", publish_at: str | None = None) -> dict:
    title = clean_text(meta.get("title") or "Untitled short").strip()[:100] or "Untitled short"
    tags, total = [], 0
    for h in meta.get("hashtags") or []:
        t = str(h).lstrip("#").strip()
        if t and total + len(t) + 2 <= 450:
            tags.append(t)
            total += len(t) + 2
    status = {"privacyStatus": privacy if privacy in ("public", "unlisted", "private") else "public",
              "selfDeclaredMadeForKids": False}
    if publish_at:
        status["privacyStatus"] = "private"   # YouTube makes it public at publishAt
        status["publishAt"] = publish_at
    cat = str(meta.get("categoryId") or meta.get("category_id") or os.environ.get("YT_CATEGORY_ID", "22")).strip() or "22"
    return {"snippet": {"title": title, "description": compose_description(meta), "tags": tags,
                        "categoryId": cat},
            "status": status}


def upload_video(service, file: str, meta: dict, privacy="public", publish_at: str | None = None,
                 progress=None, chunk_mb: int = 8) -> str:
    """Resumable upload; returns the new video id."""
    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(str(file), mimetype="video/mp4", chunksize=chunk_mb << 20, resumable=True)
    req = service.videos().insert(part="snippet,status", body=video_body(meta, privacy, publish_at), media_body=media)
    resp = None
    while resp is None:
        st, resp = req.next_chunk(num_retries=3)
        if st and progress:
            progress(st.progress())
    return resp["id"]


def cover_for(file) -> Path | None:
    """short_NN_cover.jpg next to short_NN.mp4, if it exists."""
    p = Path(file)
    c = p.with_name(p.stem + "_cover.jpg")
    return c if c.is_file() else None


def set_thumbnail(service, video_id: str, cover) -> str:
    """Set the custom thumbnail. Needs a verified channel; any refusal is skipped, never fatal."""
    if not cover or not Path(cover).is_file():
        return "no cover image"
    try:
        from googleapiclient.http import MediaFileUpload
        service.thumbnails().set(videoId=video_id,
                                 media_body=MediaFileUpload(str(cover), mimetype="image/jpeg")).execute()
        return "set"
    except Exception as e:  # noqa: BLE001
        status, reason, _msg = error_reason(e)
        return f"skipped (custom thumbnails need a verified channel: {status} {reason or type(e).__name__})"


# ---------------------------------------------------------------- errors
def error_reason(e) -> tuple[int, str, str]:
    """(http status, reason, message) for a googleapiclient HttpError; (0, '', str) otherwise."""
    status = getattr(getattr(e, "resp", None), "status", 0) or 0
    reason, message = "", str(e)
    content = getattr(e, "content", b"") or b""
    try:
        err = json.loads(content.decode("utf-8", "ignore")).get("error", {})
        message = err.get("message") or message
        errs = err.get("errors") or []
        if errs:
            reason = errs[0].get("reason", "")
        reason = reason or (err.get("status") or "")
    except (ValueError, AttributeError):
        pass
    return int(status), reason, message


QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded"}
TRANSIENT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError", "internalError"}


def classify_error(e) -> tuple[str, str]:
    """-> (kind, friendly message). kind: quota | transient | auth | fatal."""
    name = type(e).__name__
    if name == "RefreshError" or isinstance(e, NotConnected):
        if isinstance(e, NotConnected) and str(e):
            return "auth", str(e)
        if is_invalid_grant(e):
            return "auth", INVALID_GRANT_MSG
        return "auth", "YouTube sign-in expired or was removed. Reconnect YouTube in the dashboard, then Retry."
    if name == "HttpError" or hasattr(e, "resp"):
        status, reason, msg = error_reason(e)
        if reason in QUOTA_REASONS:
            if reason == "uploadLimitExceeded":
                return "quota", "YouTube's upload limit for this channel was reached today; trying again after the reset."
            return "quota", "Daily YouTube API quota used up; uploads continue after midnight Pacific time."
        if reason in TRANSIENT_REASONS or status in (408, 429) or status >= 500:
            return "transient", f"YouTube busy ({status} {reason or 'error'}), will retry."
        if status == 401:
            return "auth", "YouTube sign-in expired. Press 'Connect YouTube' on the PC, then Retry."
        if status == 403 and reason in ("forbidden", "insufficientPermissions"):
            return "fatal", "No permission to upload to this channel (check the OAuth scopes / channel)."
        return "fatal", f"YouTube refused the upload ({status} {reason}): {msg[:200]}"
    if isinstance(e, FileNotFoundError):
        return "fatal", "The short's video file is missing (it was moved or deleted)."
    if isinstance(e, (TimeoutError, socket.timeout, ConnectionError, OSError)) or "httplib2" in type(e).__module__:
        return "transient", f"Network problem ({name}), will retry."
    return "fatal", f"{name}: {str(e)[:200]}"
