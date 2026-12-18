"""Daily shorts count, posting-time spread, upload quota limit, and the uploads ON/OFF switch.

All of these live in config/autopilot.json, which the dashboard writes through the GitHub API
and the GitHub Actions workflows read. No GitHub Actions *variable* is needed, so the dashboard
token only needs the Contents permission it already has.
"""
from __future__ import annotations

import re

from datetime import datetime, timedelta, timezone

MAX_SHORTS_PER_DAY = 50
DEFAULT_WINDOW_START = "08:00"
DEFAULT_WINDOW_END = "22:00"
DEFAULT_UPLOAD_LIMIT = 6
DEFAULT_DRIVE_COUNT = 9
ARTIFACT_MODES = ("off", "preview", "full")
DEFAULT_ARTIFACT_MODE = "preview"
QUOTA_FORM = "https://support.google.com/youtube/contact/yt_api_form"


def _hm(value: str) -> int:
    s = str(value or "").strip()
    h, m = (s.split(":") + ["0"])[:2]
    h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"Time out of range: {value!r}")
    return h * 60 + m


def _fmt(minutes: int) -> str:
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def spread_times(n: int, start: str = DEFAULT_WINDOW_START, end: str = DEFAULT_WINDOW_END) -> list[str]:
    """n posting times spread evenly from start to end (inclusive). One short -> middle of the window."""
    n = max(1, min(int(n), MAX_SHORTS_PER_DAY))
    a, b = _hm(start), _hm(end)
    if b <= a:
        raise ValueError("The posting window end must be after its start (same day).")
    if n == 1:
        return [_fmt(round((a + b) / 2))]
    step = (b - a) / (n - 1)
    out = []
    for i in range(n):
        t = _fmt(round(a + i * step))
        if t not in out:
            out.append(t)
    return out


def _int(v, default, lo, hi):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _bool(v, default=True) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("0", "false", "off", "no", "paused")


def normalize_config(cfg: dict) -> dict:
    """Fill defaults and keep clips / per_day / times consistent with shorts_per_day."""
    cfg = dict(cfg or {})
    n = cfg.get("shorts_per_day", cfg.get("clips", 3))
    n = _int(n, 3, 1, MAX_SHORTS_PER_DAY)
    cfg["shorts_per_day"] = n
    cfg["clips"] = n
    cfg["per_day"] = n
    cfg["daily_uploads"] = _int(cfg.get("daily_uploads"), DEFAULT_UPLOAD_LIMIT, 1, 200)
    # YouTube auto-upload is OFF by default: Drive shorts are posted to YouTube by hand.
    cfg["uploads_enabled"] = _bool(cfg.get("uploads_enabled"), False)
    # Google Drive "Clipper" delivery (independent of the YouTube uploads switch)
    cfg["drive_enabled"] = _bool(cfg.get("drive_enabled"), True)
    # GitHub artifact copy of each Drive set: off | preview (small, low bitrate) | full
    mode = str(cfg.get("artifact_mode") or "").strip().lower()
    if mode not in ARTIFACT_MODES:
        mode = "off" if cfg.get("keep_artifacts") is False else DEFAULT_ARTIFACT_MODE
    cfg["artifact_mode"] = mode
    cfg["keep_artifacts"] = mode != "off"
    cfg["artifact_budget_mb"] = _int(cfg.get("artifact_budget_mb"), 450, 50, 2000)
    # Actions-minutes savers for the Drive run
    cfg["runner_whisper_model"] = str(cfg.get("runner_whisper_model") or "base").strip() or "base"
    cfg["drive_max_minutes"] = _int(cfg.get("drive_max_minutes"), 45, 5, 240)
    # Two repos: which one runs the daily schedules ("private" default). Shared via Drive when connected.
    runner = str(cfg.get("daily_runner") or "").strip().lower()
    cfg["daily_runner"] = runner if runner in ("private", "public") else "private"
    cfg["drive_daily_count"] = _int(cfg.get("drive_daily_count"), DEFAULT_DRIVE_COUNT, 1, MAX_SHORTS_PER_DAY)
    # Language of the daily Drive sources (default English). "" = any language.
    dl = cfg.get("drive_language")
    dl = "en" if dl is None else str(dl).strip().lower().split("-")[0]
    cfg["drive_language"] = dl if re.fullmatch(r"[a-z]{2,3}", dl or "en") else "en"
    # How daily sources are kept to that language: declared (drop other declared languages, keep undeclared),
    # strict (keep only videos declared in that language), any (no language filter).
    lm = str(cfg.get("drive_language_mode") or "declared").strip().lower()
    cfg["drive_language_mode"] = lm if lm in ("declared", "strict", "any") else "declared"
    cfg["post_window_start"] = cfg.get("post_window_start") or DEFAULT_WINDOW_START
    cfg["post_window_end"] = cfg.get("post_window_end") or DEFAULT_WINDOW_END
    cfg["times_manual"] = _bool(cfg.get("times_manual"), False)
    times = cfg.get("times")
    if isinstance(times, str):
        times = [t.strip() for t in times.split(",") if t.strip()]
    times = list(times or [])
    if not cfg["times_manual"] or not times:
        try:
            times = spread_times(n, cfg["post_window_start"], cfg["post_window_end"])
        except ValueError:
            times = spread_times(n)
    cfg["times"] = times
    return cfg


def backlog_note(shorts_per_day: int, upload_limit: int) -> str:
    n, lim = int(shorts_per_day), int(upload_limit)
    today = min(n, lim)
    roll = max(0, n - lim)
    if roll == 0:
        return f"{n}/day set, all {today} can upload today (limit {lim})."
    return (f"{n}/day set, {today} upload today, {roll} roll to tomorrow — backlog will grow "
            f"by about {roll} short(s) a day.")


def uploads_enabled(cfg: dict | None) -> bool:
    return _bool((cfg or {}).get("uploads_enabled"), False)


def next_daily_run_ist(now: datetime | None = None) -> str:
    """Next 03:30 UTC (= 09:00 IST) daily-shorts schedule, formatted in IST."""
    now = now or datetime.now(timezone.utc)
    ist = timezone(timedelta(hours=5, minutes=30))
    candidate = now.astimezone(timezone.utc).replace(hour=3, minute=30, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate.astimezone(ist).strftime("%Y-%m-%d %H:%M IST")
