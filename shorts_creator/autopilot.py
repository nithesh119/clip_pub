"""Unattended 'find a video, make shorts, schedule them' run.

By default picks a viral YouTube video licensed Creative Commons (YouTube Data
API v3, licence verified). The curated clip-friendly channel list remains an
optional second source (--source channels). Renders with a saved preset and
schedules via Postiz or direct YouTube. Records everything in state/posted.json
so the same video is never used twice.

  python shorts.py autopilot --preset NAME --via youtube --clips 3 \
      --times 09:00,13:00,18:00 --tz Asia/Kolkata

Posting goes directly to YouTube by default (via=youtube). Postiz is an optional
alternative, used only when via=postiz and POSTIZ_API_KEY is set.

Exit status is non-zero with a clear message on any failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import channels as chmod
from . import metadata as metamod
from . import postiz
from . import presets as presetsmod
from . import youtube as yt
from .pipeline import Options, run_pipeline
from .settings import startup
from .utils import ROOT, read_json, write_json
from .ytcli import _files as short_files
from .ytqueue import UploadQueue, make_uploader


def state_path() -> Path:
    return Path(os.environ.get("SHORTS_STATE_FILE") or (ROOT / "state" / "posted.json"))


def config_path() -> Path:
    return Path(os.environ.get("SHORTS_AUTOPILOT_FILE") or (ROOT / "config" / "autopilot.json"))


def load_state() -> dict:
    p = state_path()
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("videos", [])
    d.setdefault("video_ids", [])
    return d


def save_state(d: dict):
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json(p, d, indent=2)


def used_ids(state: dict | None = None) -> set[str]:
    state = state or load_state()
    ids = set(str(x) for x in state.get("video_ids") or [])
    for v in state.get("videos") or []:
        if v.get("video_id"):
            ids.add(str(v["video_id"]))
        if v.get("id"):
            ids.add(str(v["id"]))
    return ids


def load_config() -> dict:
    p = config_path()
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


def merge_config(args: argparse.Namespace) -> argparse.Namespace:
    """Config file fills in flags the user (or the workflow) left blank."""
    cfg = load_config()
    from .daily_plan import normalize_config
    cfg = normalize_config(cfg) if cfg else normalize_config({})
    if not cfg:
        return args
    defaults = {
        "preset": cfg.get("preset"),
        "via": cfg.get("via"),
        "clips": cfg.get("clips") or cfg.get("num_clips"),
        "times": ",".join(cfg["times"]) if isinstance(cfg.get("times"), list) else cfg.get("times"),
        "tz": cfg.get("tz"),
        "pick": cfg.get("pick"),
        "privacy": cfg.get("privacy"),
        "per_day": cfg.get("per_day"),
        "channels": cfg.get("postiz_channels") or cfg.get("channels_postiz"),
        "source_channels": cfg.get("source_channels") or cfg.get("channels"),
        "out": cfg.get("out"),
        "start_date": cfg.get("start_date"),
        "source": cfg.get("source"),
        "topics": cfg.get("topics"),
        "language": cfg.get("language") or cfg.get("relevance_language"),
        "region": cfg.get("region") or cfg.get("region_code"),
        "min_views": cfg.get("min_views"),
        "window": cfg.get("window_days") or cfg.get("window"),
        "min_minutes": cfg.get("min_minutes"),
        "max_minutes": cfg.get("max_minutes"),
        "blocklist": cfg.get("blocklist"),
    }
    for k, v in defaults.items():
        if v in (None, "", []):
            continue
        cur = getattr(args, k, None)
        # argparse defaults: via=postiz, pick=viral, times has a default, clips=3…
        # Only fill when the user didn't pass the flag. We can't always tell; we
        # treat "still the parser default AND config has a value" as "use config"
        # for the fields the daily workflow is expected to take from the file.
        if k in ("preset", "source_channels", "channels", "start_date", "out") and not cur:
            setattr(args, k, v if not isinstance(v, list) else ",".join(map(str, v)))
        elif k == "via":
            if not cur:   # explicit --via wins; otherwise the dashboard's saved choice
                setattr(args, "via", v)
        elif k in ("clips", "per_day", "times") and not cur:
            # Saved dashboard settings apply unless the flag was given explicitly.
            setattr(args, k, v if not isinstance(v, list) else ",".join(map(str, v)))
        elif k in ("pick", "tz", "privacy") and os.environ.get("AUTOPILOT_PREFER_CONFIG") == "1":
            setattr(args, k, v if not isinstance(v, list) else ",".join(map(str, v)))
    return args


def _source_channel_list(spec) -> list[dict]:
    all_ch = chmod.load().get("channels") or []
    if not all_ch:
        raise SystemExit("No clip-friendly channels in channels.json or channels.default.json.")
    if not spec:
        return all_ch
    wanted = [s.strip().lower() for s in (spec.split(",") if isinstance(spec, str) else spec) if str(s).strip()]
    out = []
    for c in all_ch:
        blob = " ".join(str(c.get(k) or "") for k in ("name", "url")).lower()
        if any(w in blob or w in (c.get("url") or "").lower() for w in wanted):
            out.append(c)
    if not out:
        raise SystemExit("No matching channel in the clip-friendly list (check --source-channels).")
    return out


def _pick_widening(ccsearch, used: set[str], kw: dict, log=print) -> dict:
    """ccsearch.pick, but when no unused video passes the filters, widen the search step by step
    (longer window, lower minimum views) instead of ever reusing a used video."""
    from .daily_drive import WIDEN_STEPS
    try:
        return ccsearch.pick(used, **kw)
    except (ccsearch.CCSearchError, SystemExit) as first:
        base_window = int(kw.get("window_days") or 30)
        base_views = int(kw.get("min_views") if kw.get("min_views") is not None else 50000)
        for wf, mf in WIDEN_STEPS:
            w2 = dict(kw)
            w2["window_days"] = min(365, max(base_window + 1, int(base_window * wf)))
            w2["min_views"] = int(base_views * mf)
            log(f"No unused CC video passed the filters: widening the search to the last {w2['window_days']} "
                f"days and at least {w2['min_views']:,} views (used videos are never reused).")
            try:
                v = ccsearch.pick(used, **w2)
            except (ccsearch.CCSearchError, SystemExit):
                continue
            if str(v.get("id") or "") not in used:
                return v
        raise first


def pick_video(pick: str, used: set[str], source_channels=None, log=print, *,
               source: str = "cc", topics: str = "", language: str = "", region: str = "",
               min_views=None, window=None, min_minutes=None, max_minutes=None,
               blocklist=None, **_kw) -> dict:
    """Return a normalised video dict (id, url, title, channel, …) not in `used`.

    source='cc' (default) uses the Creative Commons viral search; source='channels'
    uses the curated clip-friendly list (newest or most viral unused upload).
    """
    source = (source or "cc").lower()
    if source in ("cc", "creative", "creativecommon", "creativecommons", "commons"):
        from . import ccsearch
        try:
            bl = blocklist if isinstance(blocklist, list) else [x.strip() for x in str(blocklist or "").split(",") if x.strip()]
            v = _pick_widening(ccsearch, used, dict(topics=topics, language=language, region=region,
                              window_days=int(window) if window else None,
                              min_views=int(min_views) if min_views not in (None, "") else None,
                              min_minutes=float(min_minutes) if min_minutes not in (None, "") else None,
                              max_minutes=float(max_minutes) if max_minutes not in (None, "") else None,
                              blocklist=bl, log=log,
                              # latest = favour the date-ordered pass by still scoring, but
                              # the search plan already includes a date pass; we just sort later
                              ))
        except ccsearch.CCSearchError as e:
            raise SystemExit(str(e))
        if (pick or "viral").lower() in ("latest", "newest"):
            # re-pick the newest unused from the same candidate pool
            res = ccsearch.candidates(used=used, topics=topics, language=language, region=region,
                                      window_days=int(window) if window else None,
                                      min_views=int(min_views) if min_views not in (None, "") else None,
                                      min_minutes=float(min_minutes) if min_minutes not in (None, "") else None,
                                      max_minutes=float(max_minutes) if max_minutes not in (None, "") else None,
                                      blocklist=bl, log=log)
            pool = res["videos"]
            if pool:
                pool = sorted(pool, key=lambda x: x.get("published") or "", reverse=True)
                v = pool[0]
                v["_picked"] = "cc-latest"
                log(f"Picked newest CC video {v['id']}  {v.get('title', '')!r}")
        return v
    # ---- curated channel list (optional second source)
    pick = (pick or "viral").lower()
    if pick not in ("viral", "latest", "newest"):
        raise SystemExit("--pick must be viral or latest.")
    videos = []
    for ch in _source_channel_list(source_channels):
        try:
            data = chmod.channel_videos(ch["url"], limit=30)
        except Exception as e:  # noqa: BLE001
            log(f"  skip channel {ch.get('name') or ch.get('url')}: {e}")
            continue
        bucket = data.get("viral") if pick == "viral" else data.get("latest")
        # fall back to the other sort so a quiet channel still yields something
        if not bucket:
            bucket = data.get("latest") or data.get("viral") or []
        for v in bucket:
            if v.get("id") and v["id"] not in used:
                videos.append(v)
                break
    if not videos:
        raise SystemExit("No unused videos found on the clip-friendly list (everything in state/posted.json already).")
    if pick == "viral":
        videos.sort(key=lambda v: -(v.get("views_per_hour") or v.get("views") or 0))
    else:
        videos.sort(key=lambda v: -(v.get("timestamp") or 0))
    chosen = videos[0]
    log(f"Picked {chosen['id']}  {chosen.get('title', '')!r}  ({chosen.get('channel', '')})  "
        f"{'viral' if pick == 'viral' else 'latest'}")
    return chosen


def _options_from_preset(name: str, clips: int, out: str) -> Options:
    try:
        settings = presetsmod.get(name)
    except KeyError:
        have = ", ".join(presetsmod.list_presets()) or "none saved"
        raise SystemExit(f"No preset called {name!r}. Saved presets: {have}")
    return options_from_settings(settings, clips, out)


def options_from_settings(settings: dict, clips: int, out: str) -> Options:
    """Preset-style settings dict -> pipeline Options (same mapping as the CLI)."""
    # Reuse the CLI mapping, then build Options the same way shorts.py does.
    d = presetsmod.cli_defaults(settings or {})
    d["num_clips"] = clips if clips is not None else d.get("num_clips", 3)
    from shorts_creator import effects as effectsmod
    hook = d.get("hook", True)
    return Options(
        num_clips=int(d.get("num_clips") or 3),
        min_len=float(d.get("min_len", 15)), max_len=float(d.get("max_len", 60)),
        out=out, crop=d.get("crop", "auto"), hook=hook,
        hook_duration=float(d.get("hook_duration", 3)), hook_color=d.get("hook_color", "red"),
        whisper_model=d.get("model", "small"),
        karaoke=not d.get("no_karaoke", False),
        use_llm=not d.get("no_llm", False),
        cookies=os.environ.get("YTDLP_COOKIES") or None,
        facecam=d.get("facecam"), min_score=float(d.get("min_score", 0.4)),
        music=d.get("music"), music_volume=float(d.get("music_volume", 0.12)),
        music_count=d.get("music_count"), music_pick=d.get("music_pick", "top"),
        watermark=d.get("watermark") or "",
        watermark_opacity=float(d.get("watermark_opacity", 0.25)),
        watermark_position=d.get("watermark_position", "bottom-right"),
        watermark_size=d.get("watermark_size", "medium"),
        effects=bool(d.get("effects")), effects_count=d.get("effects_count"),
        effects_pick=d.get("effects_pick", "top"),
        caption_style=d.get("caption_style", "classic"),
        caption_font=d.get("caption_font") or "",
        caption_color=d.get("caption_color") or "",
        caption_position=d.get("caption_position") or "",
        emoji=bool(d.get("emoji")),
        caption_mode=d.get("caption_mode", "original"),
        caption_lang=d.get("caption_lang") or "",
        cut_strength=d.get("cut_strength", "off"),
        effects_list=tuple(effectsmod.parse_list(d.get("effects_list") or "")),
        broll=bool(d.get("broll")), broll_count=int(d.get("broll_count") or 2),
        broll_credit_in_description=d.get("broll_credit", True) is not False,
        retention=bool(d.get("retention")), retention_count=d.get("retention_count"),
        cover=d.get("cover", True) is not False,
        metadata=True,
    )


def _slots(n: int, per_day: int, times: str, start_date: str | None, tz_name: str):
    zone = yt._zone(tz_name) or yt.local_tz()
    start = start_date or datetime.now(zone).date().isoformat()  # today, so 09:00 IST can be "now"
    # If today's first slot is already in the past, assign_slots should skip to the next future one.
    # youtube.assign_slots uses the given start date and given times; it does not skip past times
    # within today unless `taken` covers them. We mark past times today as taken.
    taken = []
    now = yt.now_utc()
    try:
        from datetime import date as date_cls
        d0 = date_cls.fromisoformat(start)
        for h, m in yt.parse_times(times):
            dt = datetime(d0.year, d0.month, d0.day, h, m, tzinfo=zone).astimezone(yt._zone("UTC") or zone)
            if dt <= now + timedelta(minutes=10):
                taken.append(yt.format_publish_at(dt))
    except Exception:  # noqa: BLE001
        pass
    return yt.assign_slots(n, per_day, times, start, days=14, tz=zone, taken=taken)


def _record(state: dict, video: dict, folder: Path, clips: list[dict], via: str, extra=None) -> dict:
    if video.get("id") and os.environ.get("GITHUB_ACTIONS"):
        try:   # shared used-sources list in Drive (both repos), best effort
            from . import shared_state as sharedmod
            sharedmod.push_used(sharedmod.open_shared(log=lambda m: None), [video.get("id")], via, log=lambda m: None)
        except Exception:  # noqa: BLE001
            pass
    entry = {
        "video_id": video.get("id"),
        "url": video.get("url"),
        "title": video.get("title"),
        "channel": video.get("channel"),
        "picked": video.get("_picked") or "",
        "when": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "folder": str(folder),
        "via": via,
        "clips": clips,
    }
    if extra:
        entry.update(extra)
    state.setdefault("videos", []).append(entry)
    ids = list(state.get("video_ids") or [])
    if video.get("id") and video["id"] not in ids:
        ids.append(video["id"])
    state["video_ids"] = ids
    save_state(state)
    return entry


def resolve_via(requested, log=print) -> str:
    """youtube (default) or postiz. Postiz is only used when asked for AND POSTIZ_API_KEY is set."""
    via = (requested or "youtube").strip().lower()
    if via not in ("youtube", "postiz"):
        raise SystemExit("--via must be youtube or postiz.")
    if via == "postiz" and not postiz.configured():
        log("Posting method was Postiz, but POSTIZ_API_KEY is not set: posting directly to YouTube instead.")
        via = "youtube"
    return via


def yt_queue_path() -> Path:
    return Path(os.environ.get("SHORTS_YT_QUEUE_FILE") or (ROOT / "state" / "yt_queue.json"))


def carry_dir() -> Path:
    return Path(os.environ.get("SHORTS_YT_CARRY_DIR") or (ROOT / "state" / "yt_carry"))


def _rel_root(p: Path) -> str:
    try:
        return p.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(p)


def _abs_root(p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else ROOT / q


def mark_carried(q) -> int:
    n = 0
    with q.lock:
        for it in q.state["items"]:
            if it.get("status") in ("pending", "failed") and not it.get("carried"):
                it["carried"] = True
                n += 1
        if n:
            q.save()
    return n


def persist_carry(q, log=print) -> None:
    """Copy still-pending clips (and covers) into state/yt_carry so the next run can upload them,
    and drop carry files for items that are done."""
    import shutil
    cdir = carry_dir()
    keep = set()
    with q.lock:
        for it in q.state["items"]:
            if it.get("status") not in ("pending", "failed", "uploading"):
                continue
            src = _abs_root(it["file"])
            if not src.is_file():
                it["note"] = "Clip file is missing; it cannot be uploaded."
                it["status"] = "failed"
                continue
            cdir.mkdir(parents=True, exist_ok=True)
            dst = cdir / f"{it['id']}{src.suffix or '.mp4'}"
            if src.resolve() != dst.resolve():
                shutil.copy2(src, dst)
            it["file"] = _rel_root(dst)
            keep.add(dst.name)
            side = src.with_suffix(".json")          # short_NN.json: title, description, tags, source credit
            if side.is_file():
                shutil.copy2(side, dst.with_suffix(".json"))
                keep.add(dst.with_suffix(".json").name)
            cover = it.get("cover") or ""
            csrc = _abs_root(cover) if cover else yt.cover_for(src)
            if csrc and Path(csrc).is_file():
                cdst = cdir / f"{it['id']}_cover.jpg"
                if Path(csrc).resolve() != cdst.resolve():
                    shutil.copy2(csrc, cdst)
                it["cover"] = _rel_root(cdst)
                keep.add(cdst.name)
        q.save()
    if cdir.is_dir():
        for f in cdir.iterdir():
            if f.is_file() and f.name not in keep:
                f.unlink()
    pending = sum(1 for it in q.state["items"] if it.get("status") == "pending")
    if pending:
        log(f"{pending} clip(s) carried over in {_rel_root(yt_queue_path())} for the next run.")


def youtube_queue() -> UploadQueue:
    cap = None
    try:
        raw = load_config().get("daily_uploads")
        if raw not in (None, ""):
            cap = max(1, int(raw))
    except (TypeError, ValueError):
        cap = None
    return UploadQueue(yt_queue_path(), cap=cap)


def youtube_connected() -> bool:
    """True when runner secrets (or the dashboard fallback) or a local token can upload."""
    if (os.environ.get("YT_REFRESH_TOKEN") or "").strip():
        return True
    if (os.environ.get("DASHBOARD_URL") or "").strip() and (os.environ.get("RUNNER_SECRET") or "").strip():
        return True
    return bool(yt.status().get("connected"))


def _slots_avoiding(n, per_day, times, start_date, tz_name, taken):
    zone = yt._zone(tz_name) or yt.local_tz()
    start = start_date or datetime.now(zone).date().isoformat()
    taken_list = list(taken or [])
    now = yt.now_utc()
    try:
        from datetime import date as date_cls
        d0 = date_cls.fromisoformat(start)
        for h, m in yt.parse_times(times):
            dt = datetime(d0.year, d0.month, d0.day, h, m, tzinfo=zone).astimezone(timezone.utc)
            if dt <= now + timedelta(minutes=15):
                taken_list.append(yt.format_publish_at(dt))
    except Exception:  # noqa: BLE001
        pass
    return yt.assign_slots(n, per_day, times, start, days=30, tz=zone, taken=taken_list)


def upload_youtube_queue(q: UploadQueue, log=print, uploader=None) -> str:
    """Upload due items until idle, the daily cap, a quota error, or an auth error.
    Returns the stopping reason: idle | quota | auth | retry | failed."""
    if uploader is None:
        if not youtube_connected():
            log("Direct YouTube is not connected. Press Connect YouTube in the dashboard "
                "(it saves the YT_REFRESH_TOKEN GitHub secret). Clips stay queued for the next run.")
            return "auth"
        uploader = make_uploader(on_progress=lambda it, f: log(f"  uploading {Path(it['file']).name}: {f:.0%}"))
    last = "idle"
    while True:
        last = q.process_one(uploader)
        if last in ("idle", "quota", "auth", "retry"):
            break
    info = q.quota_info()
    log(f"YouTube uploads this quota day: {info.get('used', '?')}/{info.get('cap', yt.daily_cap())} (stopped: {last}).")
    return last


def auth_failure_message(q: UploadQueue) -> str:
    for it in q.items():
        if it.get("error") and ("invalid_grant" in it["error"] or "Reconnect YouTube" in it["error"]):
            return it["error"]
    return yt.INVALID_GRANT_MSG if False else (
        "Direct YouTube is not connected or the sign-in failed. Reconnect YouTube in the dashboard; "
        "make sure the Google app is In production.")


def sync_posted_uploads(state: dict, q: UploadQueue) -> None:
    """Write uploaded YouTube video ids back into state/posted.json clip records."""
    uploaded = {it["id"]: it for it in q.items() if it.get("video_id")}
    changed = False
    for v in state.get("videos") or []:
        for c in v.get("clips") or []:
            it = uploaded.get(c.get("queue_id"))
            if it and c.get("youtube_video_id") != it["video_id"]:
                c["youtube_video_id"] = it["video_id"]
                c["status"] = it.get("status")
                c["post_ids"] = [it["video_id"]]
                changed = True
    if changed:
        save_state(state)


def run(args, log=print) -> int:
    """Run one autopilot cycle. Returns a process exit code (0 ok, 1 failed)."""
    via = resolve_via(args.via, log=log)
    log(f"Posting method: {'direct YouTube' if via == 'youtube' else 'Postiz'}")
    from .daily_plan import normalize_config, uploads_enabled, backlog_note
    plan = normalize_config(load_config())
    paused = not uploads_enabled(plan)
    scheduled = os.environ.get("GITHUB_EVENT_NAME", "") == "schedule"
    if paused and scheduled:
        log("Uploads are OFF in the dashboard. The scheduled daily run stops here: "
            "no download, no render, no upload, no YouTube quota used. "
            "Carried-over uploads stay paused too. Turn uploads ON in the dashboard to resume.")
        _write_run_status("paused", 1.0, "uploads OFF")
        return 0
    if paused:
        log("Uploads are OFF in the dashboard. This manual run will still make shorts, "
            "but it will not upload them. They are queued and upload on a later run after you turn uploads ON.")
    log(backlog_note(plan["shorts_per_day"], plan["daily_uploads"]))
    out = Path(args.out or (ROOT / "output" / "autopilot")).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    state = load_state()
    if via == "youtube" and not paused:
        q0 = youtube_queue()
        carried = mark_carried(q0)
        if carried:
            log(f"Uploading {carried} carried-over clip(s) first.")
            outcome = upload_youtube_queue(q0, log=log)
            sync_posted_uploads(state, q0)
            persist_carry(q0, log=log)
            if outcome == "auth":
                raise SystemExit(auth_failure_message(q0))
    elif via == "youtube" and paused:
        log("Carried-over queue is paused (uploads OFF).")
    if not args.preset:
        raise SystemExit("Give --preset NAME (a preset saved in the web UI / presets.json, or config/autopilot.json).")
    want = max(1, int(args.clips or plan.get("shorts_per_day") or 3))
    pick_kw = dict(
        source=getattr(args, "source", "cc"), topics=getattr(args, "topics", "") or "",
        language=getattr(args, "language", "") or "", region=getattr(args, "region", "") or "",
        min_views=getattr(args, "min_views", None), window=getattr(args, "window", None),
        min_minutes=getattr(args, "min_minutes", None), max_minutes=getattr(args, "max_minutes", None),
        blocklist=getattr(args, "blocklist", None),
    )
    used = set(used_ids(state))
    shared = None
    try:
        from . import shared_state as sharedmod
        shared = sharedmod.open_shared(log=log)
        if scheduled and not sharedmod.should_run_scheduled(shared, plan, log=log):
            return 0
        used = sharedmod.merged_used(used, shared, log=log)
    except Exception as e:  # noqa: BLE001
        log(f"Shared Drive state skipped ({type(e).__name__}).")
    sources = []          # (video, folder, files)
    files = []
    max_sources = 6
    video = None
    folder = out
    def progress(stage, frac, detail=None):
        # One compact line the dashboard / Actions log can parse.
        pct = int(round((frac or 0) * 100))
        note = detail or ""
        line = f"STATUS {stage} {pct}% {note}".strip()
        log(line)
        _write_run_status(stage, frac, note)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            try:
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
                    fh.write(f"- {stage}: {pct}% {note}\n")
            except OSError:
                pass

    while len(files) < want and len(sources) < max_sources:
        try:
            video = pick_video(args.pick, used, getattr(args, "source_channels", ""), log=log, **pick_kw)
        except SystemExit as e:
            if sources:
                log(f"No more source videos ({e}). Continuing with {len(files)} short(s).")
                break
            raise
        used.add(str(video.get("id") or ""))
        need = want - len(files)
        opt = _options_from_preset(args.preset, need, str(out / f"src{len(sources) + 1}"))
        os.environ["SHORTS_SOURCE_LICENSE"] = video.get("license") or "creativeCommon"
        os.environ["SHORTS_SOURCE_VIDEO_ID"] = video.get("id") or ""
        log(f"Rendering up to {need} short(s) from {video.get('id')} with preset {args.preset!r}")
        try:
            res = run_pipeline(video["url"], opt, progress=progress, log=log)
        except Exception as e:  # noqa: BLE001
            log(f"Could not make shorts from {video.get('id')}: {type(e).__name__}: {e}")
            sources.append((video, None, []))
            continue
        vfolder = Path(res.get("out") or out)
        vfiles = short_files([vfolder])[:need]
        sources.append((video, vfolder, vfiles))
        files.extend(vfiles)
        log(f"  got {len(vfiles)} short(s) from this video ({len(files)}/{want}).")
    if not files:
        raise SystemExit("Render finished but no short_*.mp4 files were produced.")
    if len(files) < want:
        log(f"Made {len(files)} of {want} requested short(s) after {len(sources)} source video(s).")

    clips_rec = []
    if via == "postiz":
        if not postiz.configured():
            raise SystemExit("POSTIZ_API_KEY is not set. Add it as a GitHub secret (or in keys.txt for a local run).")
        ch = postiz.resolve_channels(args.channels)
        per_day = int(args.per_day or max(1, min(len(files), len(yt.parse_times(args.times)))))
        slots = _slots(len(files), per_day, args.times, args.start_date, args.tz)
        if paused:
            log("Uploads are OFF: not posting to Postiz. The rendered shorts stay in the output folder.")
            posted = [{} for _ in files]
        else:
            posted = postiz.post_folder(files, ch, slots=slots, privacy=args.privacy or "public", log=log)
        for f, p, slot in zip(files, posted, slots):
            clips_rec.append({"file": f.name, "title": (metamod.load(f) or {}).get("title"),
                              "post_ids": [x["postId"] for x in p.get("posts") or []],
                              "channel_ids": [c["id"] for c in p.get("channels") or []],
                              "publish_at": p.get("publish_at"), "via": "postiz"})
    else:
        q = youtube_queue()
        n_times = len(yt.parse_times(args.times)) or 1
        per_day = int(args.per_day or n_times)
        per_day = max(1, min(per_day, n_times))
        taken = q.taken_slots()
        slots = _slots_avoiding(len(files), per_day, args.times, args.start_date, args.tz, taken)
        for f, slot in zip(files, slots):
            meta = metamod.load(f) or {}
            it = q.add(str(f.resolve()), privacy=args.privacy or "public", title=meta.get("title"),
                       publish_at=yt.format_publish_at(slot) if slot else None)
            it_full = q.get(it["id"])
            if it_full is not None:
                src_v = None
                for v, _vf, vfiles in sources:
                    if any(Path(x).resolve() == Path(f).resolve() for x in vfiles):
                        src_v = v
                        break
                it_full["source_video_id"] = (src_v or video or {}).get("id")
                cover = yt.cover_for(f)
                if cover:
                    it_full["cover"] = str(cover)
                q.save()
            log(f"  queued {f.name} → {yt.fmt_local(slot)}")
            clips_rec.append({"file": f.name, "title": meta.get("title"), "post_ids": [],
                              "channel_ids": [], "publish_at": it.get("publish_at"), "via": "youtube",
                              "queue_id": it.get("id"), "youtube_video_id": "", "status": "queued"})
        if paused:
            outcome = "paused"
            log("Uploads are OFF: new shorts are queued in state/yt_queue.json and will upload after uploads are turned ON.")
        else:
            outcome = upload_youtube_queue(q, log=log)
        by_q = {c.get("queue_id"): c for c in clips_rec}
        for it in q.items():
            c = by_q.get(it.get("id"))
            if c is not None:
                c["youtube_video_id"] = it.get("video_id") or ""
                c["status"] = it.get("status")
                if it.get("video_id"):
                    c["post_ids"] = [it["video_id"]]
        sync_posted_uploads(state, q)
        persist_carry(q, log=log)
        if outcome == "auth":
            _record(state, video, folder, clips_rec, via)
            sync_posted_uploads(state, q)
            raise SystemExit(auth_failure_message(q))
    # Record every source video used this run so none is picked again.
    file_source = {}
    for v, vfolder, vfiles in sources:
        for f in vfiles:
            file_source[str(Path(f).resolve())] = v
    recorded = set()
    for v, vfolder, vfiles in sources:
        if not v or not v.get("id") or v["id"] in recorded:
            continue
        recorded.add(v["id"])
        names = {Path(f).name for f in vfiles}
        mine = [c for c in clips_rec if c.get("file") in names]
        _record(state, v, vfolder or out, mine, via)
    if not recorded and video:
        _record(state, video, folder, clips_rec, via)
    log(f"Recorded in {state_path()} ({len(clips_rec)} clip(s), {len(recorded)} source video(s)).")
    _write_run_status("done", 1.0, f"{len(clips_rec)} clip(s) scheduled")
    return 0


def _write_run_status(stage: str, frac: float, detail: str = ""):
    p = os.environ.get("SHORTS_RUN_STATUS")
    if not p:
        return
    try:
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        write_json(Path(p), {"stage": stage, "progress": round(float(frac), 3),
                             "detail": detail, "updated": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")})
    except OSError:
        pass
    # Optional live push to the Netlify dashboard (no secrets in the body).
    hook = os.environ.get("DASHBOARD_STATUS_URL")
    secret = os.environ.get("RUNNER_SECRET")
    if hook and secret:
        try:
            from urllib.request import Request, urlopen
            body = json.dumps({"stage": stage, "progress": round(float(frac), 3), "detail": detail,
                               "run_id": os.environ.get("GITHUB_RUN_ID", "")}).encode()
            req = Request(hook, data=body, method="POST",
                          headers={"Content-Type": "application/json", "X-Runner-Secret": secret,
                                   "User-Agent": "ShortsClipCreator-runner"})
            urlopen(req, timeout=8).read()
        except Exception:  # noqa: BLE001 — status is best-effort
            pass


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="shorts.py autopilot",
                                 description="Pick an unused clip-friendly video, make shorts, schedule them.")
    ap.add_argument("--preset", help="preset name saved in the web UI")
    ap.add_argument("--via", choices=["postiz", "youtube"], default=None,
                    help="posting method; default: config/autopilot.json 'via', else youtube "
                         "(postiz falls back to youtube when POSTIZ_API_KEY is not set)")
    ap.add_argument("--clips", type=int, default=None,
                    help="shorts to make this run (default: shorts_per_day in config/autopilot.json, else 3)")
    ap.add_argument("--times", default="", help="local publish times of day")
    ap.add_argument("--tz", default="Asia/Kolkata", help="time zone for --times (default Asia/Kolkata)")
    ap.add_argument("--pick", choices=["viral", "latest"], default="viral",
                    help="most viral (views/hour, default) or newest unused video")
    ap.add_argument("--channels", default="", help="Postiz channel ids or names (default: every video channel)")
    ap.add_argument("--source", choices=["cc", "channels"], default="cc",
                    help="cc = viral Creative Commons search (default); channels = curated clip-friendly list")
    ap.add_argument("--topics", default="", help="CC search keywords / topics (comma-separated)")
    ap.add_argument("--language", default="", help="CC search relevanceLanguage, e.g. en, hi, ml")
    ap.add_argument("--region", default="", help="CC search regionCode, e.g. US, IN, GB")
    ap.add_argument("--min-views", type=int, default=None, help="CC: minimum views (default 50000)")
    ap.add_argument("--window", type=int, default=None, metavar="DAYS", help="CC: published in the last N days (default 30)")
    ap.add_argument("--min-minutes", type=float, default=None, help="CC: minimum source length in minutes (default 3)")
    ap.add_argument("--max-minutes", type=float, default=None, help="CC: maximum source length in minutes (default 90)")
    ap.add_argument("--blocklist", default="", help="CC: comma-separated channel names or ids to skip")
    ap.add_argument("--source-channels", default="", help="channels mode: only consider these from the list")
    ap.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    ap.add_argument("--per-day", type=int, default=0, help="posts per day (default: one per time of day, up to N clips)")
    ap.add_argument("--start-date", default="", help="first day YYYY-MM-DD (default: today; past times skipped)")
    ap.add_argument("--out", default="", help="output folder (default output/autopilot)")
    ap.add_argument("--dry-run", action="store_true", help="pick the video and print it, do not render or post")
    return ap


def main(argv=None) -> int:
    startup(log=lambda m: print(m, file=sys.stderr))
    args = build_parser().parse_args(argv)
    args = merge_config(args)
    if not getattr(args, "clips", None):
        args.clips = 3
    if not getattr(args, "times", None):
        args.times = "09:00,13:00,18:00"
    if args.tz:
        os.environ.setdefault("YT_TIMEZONE", args.tz)
    try:
        if args.dry_run:
            video = pick_video(args.pick, used_ids(), getattr(args, 'source_channels', ''),
                               source=getattr(args, 'source', 'cc'), topics=getattr(args, 'topics', ''),
                               language=getattr(args, 'language', ''), region=getattr(args, 'region', ''),
                               min_views=getattr(args, 'min_views', None), window=getattr(args, 'window', None),
                               min_minutes=getattr(args, 'min_minutes', None), max_minutes=getattr(args, 'max_minutes', None),
                               blocklist=getattr(args, 'blocklist', None))
            print(json.dumps({"id": video["id"], "url": video["url"], "title": video.get("title"),
                              "channel": video.get("channel")}, ensure_ascii=False, indent=2))
            return 0
        return run(args)
    except SystemExit:
        raise
    except postiz.PostizError as e:
        print(f"Autopilot failed: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"Autopilot failed: {e}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
