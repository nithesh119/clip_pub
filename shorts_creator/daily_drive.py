"""Daily "Clipper" delivery: trending Creative Commons videos -> N viral shorts -> Google Drive.

  python shorts.py drive names  [--mode daily|manual]          # prints artifact=… for GITHUB_OUTPUT
  python shorts.py drive run    [--mode daily|manual] [--count 9] [--videos ID,ID] [--preset NAME]
  python shorts.py drive plan   [--count 9]                    # show which CC videos and the split

Daily:  Clipper/DD-MM-YYYY/shorts_1.mp4 + shorts_1_details.txt … shorts_N, plus credits.txt
        (date = IST date of the run)
Manual: Clipper/DD-MM-YYYY/ManualCreation/…

Re-uses the CC search (licence re-verified on videos.list), virality score and filters from
ccsearch, the render pipeline and presets from autopilot, and state/posted.json so a source
video is never used twice by the automatic run.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .utils import ROOT, read_json, write_json

IST = timezone(timedelta(hours=5, minutes=30))
MAIN_FOLDER = "Clipper"
MANUAL_FOLDER = "ManualCreation"
DEFAULT_DAILY_COUNT = 9
MAX_COUNT = 50
MAX_SOURCES = 5
MINUTES_PER_CLIP = 4.0     # one strong highlight per ~4 minutes of source, as a rule of thumb

# Edits used when no preset is named: hook, karaoke captions, emoji, light silence cuts,
# effects and retention edits (the "best edits" defaults).
BEST_EDITS = {"hook": True, "karaoke": True, "emoji": True, "effects": True, "retention": True,
              "cut_strength": "light", "caption_style": "classic", "min_len": 20, "max_len": 59,
              "cover": True}


# ---------------------------------------------------------------- naming
def ist_now(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST)


def ist_date(now: datetime | None = None) -> str:
    """DD-MM-YYYY in India time (04:47 IST is still the previous day in UTC)."""
    return ist_now(now).strftime("%d-%m-%Y")


def drive_parts(date: str, manual: bool = False) -> list[str]:
    parts = [MAIN_FOLDER, date]
    if manual:
        parts.append(MANUAL_FOLDER)
    return parts


def artifact_name(date: str, manual: bool = False, run_id: str = "") -> str:
    if manual:
        return f"shorts-manual-{date}-{run_id or 'local'}"
    return f"shorts-{date}"


def slug(title: str, limit: int = 60) -> str:
    s = re.sub(r"[^\w]+", "-", (title or "").strip(), flags=re.UNICODE).strip("-_").lower()
    s = re.sub(r"-{2,}", "-", s)
    return (s[:limit].rstrip("-") or "short")


def short_filename(n: int) -> str:
    return f"shorts_{int(n)}.mp4"


def details_filename(n: int) -> str:
    return f"shorts_{int(n)}_details.txt"


_SHORT_RE = re.compile(r"^shorts_(\d+)\.mp4$")


def short_videos(folder: Path) -> list[Path]:
    """shorts_N.mp4 in a folder, in number order (shorts_2 before shorts_10)."""
    if not folder or not Path(folder).is_dir():
        return []
    vids = [f for f in Path(folder).iterdir() if _SHORT_RE.match(f.name)]
    return sorted(vids, key=lambda f: int(_SHORT_RE.match(f.name).group(1)))


def details_for(video_file: Path) -> Path:
    n = _SHORT_RE.match(Path(video_file).name).group(1)
    return Path(video_file).with_name(details_filename(int(n)))


def _ts(sec) -> str:
    try:
        sec = float(sec)
    except (TypeError, ValueError):
        return "?"
    h, rem = divmod(int(round(sec)), 3600)
    m, s_ = divmod(rem, 60)
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m}:{s_:02d}"


def clip_info(f: Path) -> dict:
    """The clips.json entry for a rendered short_NN.mp4 (start/end, hook, duration)."""
    try:
        d = read_json(Path(f).parent / "clips.json")
    except (OSError, ValueError):
        return {}
    for c in (d or {}).get("clips") or []:
        if c.get("name") == Path(f).stem or Path(str(c.get("file") or "")).name == Path(f).name:
            return c
    return {}


def details_text(n: int, meta: dict, clip: dict, video: dict, posting: str = "") -> str:
    """Human-readable UTF-8 details for shorts_N.mp4."""
    meta, clip, video = meta or {}, clip or {}, video or {}
    tags = meta.get("tags") or meta.get("keywords") or [h.lstrip("#") for h in meta.get("hashtags") or []
                                                          if h.lower() != "#shorts"]
    start = clip.get("clip_start", clip.get("start"))
    end = clip.get("clip_end", clip.get("end"))
    dur = clip.get("duration") or ((float(end) - float(start)) if start is not None and end is not None else None)
    url = video.get("url") or (f"https://www.youtube.com/watch?v={video['id']}" if video.get("id") else "")
    lic = video.get("license") or "creativeCommon"
    lic_txt = "Creative Commons Attribution (CC BY)" if lic == "creativeCommon" else lic
    from .ccsearch import attribution_line
    lines = [
        f"shorts_{n}.mp4",
        "=" * len(f"shorts_{n}.mp4"),
        "",
        f"Title: {meta.get('title') or clip.get('title') or ''}",
        "",
        "Description (ready to paste; ends with the courtesy line for the creator):",
        description_with_credit(meta, video) or "-",
        "",
        f"Hashtags: {' '.join(meta.get('hashtags') or []) or '-'}",
        f"Tags / keywords: {', '.join(map(str, tags)) or '-'}",
        f"Hook text: {clip.get('hook') or meta.get('hook') or clip.get('title') or '-'}",
        "",
        "Source (credit the creator when you post):",
        f"  Title: {video.get('title') or video.get('source_title') or '-'}",
        f"  Channel: {video.get('channel') or video.get('source_channel') or '-'}",
        f"  URL: {url or '-'}",
        f"  Licence: {lic_txt}",
        f"  Credit line: {attribution_line(video) or '-'}",
        "",
        f"Source timestamps: {_ts(start)} – {_ts(end)}" if start is not None and end is not None else "Source timestamps: -",
        f"Duration: {float(dur):.1f} s" if dur else "Duration: -",
        f"Suggested posting time: {posting or '-'}",
    ]
    return "\n".join(lines) + "\n"


def description_with_credit(meta: dict, video: dict) -> str:
    """Description body + 'Courtesy: "<title>" by <channel> (CC BY) https://youtu.be/ID'."""
    from . import metadata as metamod
    from .ccsearch import source_fields
    src = {**source_fields(video or {}), **{k: v for k, v in (meta or {}).items() if k.startswith("source_") and v}}
    return metamod.ensure_attribution((meta or {}).get("description") or "", src)


def suggested_times(count: int, date: str, cfg: dict) -> list[str]:
    """Spread posting suggestions over the posting window (default 08:00–22:00 IST)."""
    from .daily_plan import spread_times
    try:
        t = spread_times(count, cfg.get("post_window_start") or "08:00", cfg.get("post_window_end") or "22:00")
    except ValueError:
        t = spread_times(count)
    t = (t * ((count // max(1, len(t))) + 1))[:count]
    return [f"{x} IST on {date}" for x in t]


# ---------------------------------------------------------------- split
def highlight_strength(video: dict, pool: list[dict] | None = None) -> float:
    """0-1 strength of a source for splitting: its trending score (views/hour + engagement, relative to
    the other sources) blended with its length (longer = more strong highlights)."""
    import math
    def sc(v):
        try:
            return max(0.0, float(v.get("score") or 0))
        except (TypeError, ValueError):
            return 0.0
    top = max([sc(v) for v in (pool or [video])] or [0.0])
    rel = (math.log1p(sc(video)) / math.log1p(top)) if top > 0 else 0.0
    minutes = float(video.get("duration_sec") or 0) / 60.0
    length = min(1.0, minutes / 30.0) if minutes else 0.5
    return max(0.05, 0.6 * rel + 0.4 * length) if top > 0 else max(0.05, length)


def capacity(video: dict, total: int) -> int:
    """How many strong shorts this source can probably give."""
    minutes = float(video.get("duration_sec") or 0) / 60.0
    cap = int(minutes // MINUTES_PER_CLIP) if minutes else 3
    return max(1, min(total, cap))


def _distribute(total: int, videos: list[dict]) -> list[int]:
    caps = [capacity(v, total) for v in videos]
    alloc = [0] * len(videos)
    left = total
    for i in range(len(videos)):          # every chosen source gives at least one
        if left <= 0:
            break
        alloc[i] = 1
        left -= 1
    strength = [highlight_strength(v, videos) for v in videos]
    while left > 0:
        room = [i for i in range(len(videos)) if caps[i] - alloc[i] > 0]
        if room:                           # strongest source first (highlight strength), then most room
            i = max(room, key=lambda k: (round(strength[k] / max(alloc[k], 1), 4), caps[k] - alloc[k], -k))
        else:                              # everybody is at capacity: round-robin
            i = min(range(len(videos)), key=lambda k: (alloc[k] - caps[k], k))
        alloc[i] += 1
        left -= 1
    return alloc


def plan_split(total: int, candidates: list[dict], max_sources: int = MAX_SOURCES) -> list[tuple[dict, int]]:
    """Choose sources (best score first) until their capacity covers total, then split.

    e.g. 9 from one long video, 4+5 from two ~20-minute talks, 3+3+3 from three ~12-minute ones."""
    total = max(1, min(int(total), MAX_COUNT))
    chosen, cap = [], 0
    for v in candidates:
        if len(chosen) >= max_sources:
            break
        chosen.append(v)
        cap += capacity(v, total)
        if cap >= total:
            break
    if not chosen:
        return []
    return [(v, n) for v, n in zip(chosen, _distribute(total, chosen)) if n > 0]


def plan_manual(total: int, videos: list[dict]) -> list[tuple[dict, int]]:
    total = max(1, min(int(total), MAX_COUNT))
    if not videos:
        return []
    return [(v, n) for v, n in zip(videos, _distribute(total, videos)) if n > 0]


# ---------------------------------------------------------------- credits
def credits_text(sources: list[dict], date: str, manual: bool = False) -> str:
    from .ccsearch import attribution_line
    lines = [f"Clipper — {'manual creation' if manual else 'daily shorts'} for {date} (IST)", "",
             "These shorts are clipped from videos licensed Creative Commons Attribution (CC BY).",
             "Credit the original creators when you post them:", ""]
    for s in sources:
        files = ", ".join(s.get("files") or [])
        lines.append(attribution_line(s.get("video") or {}))
        if files:
            lines.append(f"  shorts: {files}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- state
def state_path() -> Path:
    return Path(os.environ.get("SHORTS_DRIVE_STATE") or (ROOT / "state" / "drive_state.json"))


def load_state() -> dict:
    p = state_path()
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    d.setdefault("delivered", {})
    d.setdefault("pending", [])
    return d


def save_state(d: dict):
    # keep it small: last 30 delivered entries
    dl = d.get("delivered") or {}
    if len(dl) > 30:
        for k in sorted(dl, key=lambda k: dl[k].get("at", ""))[:-30]:
            dl.pop(k, None)
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json(p, d, indent=1)


def out_root() -> Path:
    return Path(os.environ.get("SHORTS_DRIVE_OUT") or (ROOT / "output" / "drive"))


def stage_dir(date: str, manual: bool) -> Path:
    return out_root().joinpath(*drive_parts(date, manual)[1:])


# ---------------------------------------------------------------- config
def drive_config(cfg: dict | None = None) -> dict:
    from .daily_plan import normalize_config
    return normalize_config(cfg if cfg is not None else load_autopilot_config())


def load_autopilot_config() -> dict:
    """config/autopilot.json (stdlib only: also used by steps that run before pip install)."""
    p = Path(os.environ.get("SHORTS_AUTOPILOT_FILE") or (ROOT / "config" / "autopilot.json"))
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


# ---------------------------------------------------------------- render
def tune_for_runner(opt, video: dict, cfg: dict, log=print):
    """Save GitHub Actions minutes: a fast CPU whisper model and, for long sources, only
    transcribe a window of drive_max_minutes (the pipeline's time-range support)."""
    if os.environ.get("GITHUB_ACTIONS") or os.environ.get("SHORTS_RUNNER_TUNING") == "1":
        model = (cfg.get("runner_whisper_model") or "base").strip()
        if model and model != "keep":
            opt.whisper_model = model
    max_min = float(cfg.get("drive_max_minutes") or 45)
    dur = float(video.get("duration_sec") or 0)
    if dur and dur > max_min * 60 and opt.start is None and opt.end is None:
        start = 60.0 if dur > max_min * 60 + 120 else 0.0      # skip a typical intro
        opt.start, opt.end = start, start + max_min * 60
        log(f"  long source ({dur / 60:.0f} min): only transcribing {start / 60:.0f}–{opt.end / 60:.0f} min")
    return opt


def _render(video: dict, n: int, out: Path, preset: str, log=print, progress=None, cfg=None) -> list[Path]:
    from . import autopilot as ap
    if preset:
        opt = ap._options_from_preset(preset, n, str(out))
    else:
        opt = ap.options_from_settings(BEST_EDITS, n, str(out))
    tune_for_runner(opt, video, cfg or drive_config(), log=log)
    os.environ["SHORTS_SOURCE_LICENSE"] = video.get("license") or "creativeCommon"
    os.environ["SHORTS_SOURCE_VIDEO_ID"] = video.get("id") or ""
    res = ap.run_pipeline(video["url"], opt, progress=progress, log=log)
    folder = Path(res.get("out") or out)
    return ap.short_files([folder])[:n]



def stage(results: list[tuple[dict, list[Path]]], date: str, manual: bool, log=print,
          cfg: dict | None = None) -> tuple[Path, list[dict]]:
    """Copy rendered clips to output/drive/<date>[/ManualCreation]/shorts_N.mp4, each with
    shorts_N_details.txt, plus credits.txt (one line per source video)."""
    from . import metadata as metamod
    dest = stage_dir(date, manual)
    dest.mkdir(parents=True, exist_ok=True)
    sources = []
    existing = short_videos(dest)
    idx = (int(_SHORT_RE.match(existing[-1].name).group(1)) + 1) if existing else 1
    total = sum(len(f) for _, f in results)
    times = suggested_times(idx - 1 + total, date, cfg or drive_config())
    for video, files in results:
        names = []
        for f in files:
            name = short_filename(idx)
            shutil.copy2(f, dest / name)
            text = details_text(idx, metamod.load(f) or {}, clip_info(f), video, times[idx - 1])
            (dest / details_filename(idx)).write_text(text, encoding="utf-8")
            names.append(name)
            idx += 1
        sources.append({"video": video, "files": names})
    (dest / "credits.txt").write_text(credits_text(sources, date, manual), encoding="utf-8")
    log(f"Staged {idx - 1} short(s) in {dest}")
    return dest, sources


# ---------------------------------------------------------------- Drive delivery
def deliver(folder: Path, date: str, manual: bool, state: dict, drive=None, log=print) -> dict:
    from .gdrive import Drive
    drive = drive or Drive(log=log)
    # Public repo: folder ids are NOT stored in the committed state. drive.file only lets the app
    # see folders it created, so a name lookup finds the same Clipper/<date> folders every run.
    leaf, known = drive.ensure_path(drive_parts(date, manual))
    state.pop("folders", None)
    state.pop("clipper_id", None)
    files = short_videos(folder)
    for f in files:
        drive.upload(f, leaf, f.name)
        det = details_for(f)
        if det.is_file():
            drive.upload_text(det.read_text(encoding="utf-8"), leaf, det.name)
    cr = folder / "credits.txt"
    if cr.is_file():
        drive.upload_text(cr.read_text(encoding="utf-8"), leaf, "credits.txt")
    return {"count": len(files), "_folder_id": leaf}


def _gh(method, path, token, accept="application/vnd.github+json"):
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}{path}", method=method,
                                 headers={"Authorization": f"Bearer {token}", "Accept": accept,
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "clipper"})
    return req


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def fetch_artifact(name: str, dest: Path, token: str | None = None) -> bool:
    """Download the newest artifact called name into dest (used to retry a failed Drive delivery).
    The GitHub token is never sent to the blob-storage redirect."""
    token = token or os.environ.get("GITHUB_TOKEN", "")
    if not token or not os.environ.get("GITHUB_REPOSITORY"):
        return False
    with urllib.request.urlopen(_gh("GET", f"/actions/artifacts?name={urllib.parse.quote(name)}&per_page=5", token),
                                timeout=60) as r:
        arts = [a for a in json.loads(r.read()).get("artifacts") or [] if not a.get("expired")]
    if not arts:
        return False
    arts.sort(key=lambda a: a.get("created_at") or "", reverse=True)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        resp = opener.open(_gh("GET", f"/actions/artifacts/{arts[0]['id']}/zip", token), timeout=60)
        data = resp.read()
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise
        loc = e.headers.get("Location")
        with urllib.request.urlopen(urllib.request.Request(loc, headers={"User-Agent": "clipper"}), timeout=300) as r2:
            data = r2.read()
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(dest)
    return True


def delete_artifacts_named(names, log=print) -> int:
    """Delete this repo's artifacts with these names (temporary manual retry copies)."""
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    names = [n for n in names or [] if n]
    if not names or not token or not repo:
        return 0
    try:
        sys.path.insert(0, str(ROOT / ".github" / "scripts"))
        import prune_artifacts as pr
        n = 0
        for a in pr.list_artifacts(repo, token):
            if a.get("name") in names:
                try:
                    urllib.request.urlopen(pr._req("DELETE", f"https://api.github.com/repos/{repo}/actions/artifacts/{a['id']}", token), timeout=30).read()
                    n += 1
                    log(f"Deleted temporary manual artifact {a['name']} (now in Drive).")
                except urllib.error.HTTPError as e:
                    log(f"Could not delete temporary artifact {a['name']} (HTTP {e.code}); it expires after 3 days.")
        return n
    except Exception as e:  # noqa: BLE001
        log(f"Could not delete temporary manual artifacts ({type(e).__name__}); they expire after 3 days.")
        return 0


def retry_pending(state: dict, drive=None, log=print, fetch=fetch_artifact) -> int:
    """Re-deliver sets whose Drive upload failed on an earlier run (from their artifact)."""
    left, done = [], 0
    state["_delete_artifacts"] = []
    for item in state.get("pending") or []:
        date, manual, art = item.get("date"), bool(item.get("manual")), item.get("artifact")
        tmp = out_root().parent / "_drive_retry" / (art or "x")
        try:
            folder = stage_dir(date, manual)
            if not short_videos(folder):
                if not fetch(art, tmp):
                    log(f"Pending Drive delivery {art}: artifact not found (expired?). Dropping it.")
                    continue
                sub = tmp.joinpath(*drive_parts(date, manual)[1:])
                folder = sub if sub.is_dir() else tmp
            info = deliver(folder, date, manual, state, drive=drive, log=log)
            key = date + ("/ManualCreation" if manual else "")
            state["delivered"][key] = {"count": info["count"], "manual": manual, "retried": True,
                                       "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            log(f"Re-delivered {art} to Drive ({info['count']} file(s)).")
            if manual and art:
                state["_delete_artifacts"].append(art)   # temporary manual retry copy is no longer needed
            done += 1
        except Exception as e:  # noqa: BLE001
            log(f"Pending Drive delivery {art} still failing: {safe_reason(e)}")
            left.append({**item, "tries": int(item.get("tries") or 0) + 1, "reason": safe_reason(e)})
    state["pending"] = left
    return done


# ---------------------------------------------------------------- language
def lang_code(x) -> str:
    """'en-US' -> 'en' (same rule as the dashboard's Manual creation language filter)."""
    return str(x or "").strip().lower().replace("_", "-").split("-")[0]


def declared_language(v: dict) -> str:
    """Declared language of a video: defaultAudioLanguage first, then defaultLanguage; '' if none."""
    return lang_code(v.get("audio_language") or v.get("default_language") or v.get("language"))


def language_filter(videos: list[dict], lang: str, mode: str = "declared", log=None) -> list[dict]:
    """Keep videos in `lang` and put confirmed ones first.

    declared: drop videos that declare a different language; keep undeclared ones (YouTube often
              omits the field), after the confirmed ones.
    strict:   keep only videos declared in `lang`.
    any:      no filtering."""
    lang = lang_code(lang)
    if not lang or mode == "any":
        return list(videos)
    confirmed, unknown, other = [], [], 0
    for v in videos:
        d = declared_language(v)
        if d == lang:
            confirmed.append(v)
        elif not d and mode != "strict":
            unknown.append(v)
        else:
            other += 1
    if log and (other or unknown):
        log(f"  language {lang}: {len(confirmed)} confirmed, {len(unknown)} with no declared language kept, "
            f"{other} in another language dropped")
    return confirmed + unknown


# ---------------------------------------------------------------- sources
def _distinct(videos: list[dict], used: set[str], seen: set[str] | None = None) -> list[dict]:
    """Drop repeats inside the list and anything already used (local or shared registry)."""
    seen = set(seen or set())
    out = []
    for v in videos or []:
        vid = str(v.get("id") or "")
        if not vid or vid in used or vid in seen:
            continue
        seen.add(vid)
        out.append(v)
    return out


WIDEN_STEPS = (   # (window multiplier, min-views multiplier) — never reuse, widen instead
    (2, 0.5), (3, 0.2), (6, 0.05), (12, 0.0),
)


def _auto_candidates(cfg: dict, used: set[str], log=print) -> list[dict]:
    """Trending CC videos, preferring sources up to drive_max_minutes (cheaper to transcribe).

    Used videos (this repo's state/posted.json + the shared Drive registry, manual picks included) are
    never returned. If nothing unused passes the filters, the search is widened step by step
    (longer window, lower minimum views) instead of reusing a video."""
    from . import ccsearch
    hi = cfg.get("max_minutes") or 90
    short_hi = min(float(hi), float(cfg.get("drive_max_minutes") or 45))
    base_window = int(cfg.get("window_days") or 30)
    base_views = int(cfg.get("min_views") or 0)
    lang = lang_code(cfg.get("drive_language", "en"))
    lmode = str(cfg.get("drive_language_mode") or "declared")
    kw = dict(topics=cfg.get("topics") or "", language=lang or cfg.get("language") or "", region=cfg.get("region") or "",
              min_minutes=cfg.get("min_minutes"), blocklist=cfg.get("blocklist") or [], used=used, limit=15, log=log)
    def keep(vs):
        return language_filter(_distinct(vs, used), lang, lmode, log=log)
    vids = keep(ccsearch.candidates(window_days=base_window, min_views=base_views, max_minutes=short_hi,
                                    **kw).get("videos") or [])
    if len(vids) < 3 and short_hi < float(hi):
        more = ccsearch.candidates(window_days=base_window, min_views=base_views, max_minutes=hi, **kw).get("videos") or []
        vids = keep(vids + more)
    for wf, mf in WIDEN_STEPS:
        if vids:
            break
        window = min(365, max(base_window + 1, int(base_window * wf)))
        views = int(base_views * mf)
        log(f"Only {len(vids)} unused CC video(s) passed the filters: widening the search to the last "
            f"{window} days and at least {views:,} views (used videos are never reused).")
        more = ccsearch.candidates(window_days=window, min_views=views, max_minutes=hi, **kw).get("videos") or []
        vids = keep(vids + more)
    if not vids:
        log("No unused Creative Commons video" + (f" in language {lang}" if lang and lmode != "any" else "")
            + " found even after widening the search. Nothing is reused.")
    return vids


def _manual_videos(ids: list[str], log=print) -> list[dict]:
    """Re-verify the licence of each chosen video on videos.list; refuse anything that is not CC."""
    from . import ccsearch
    key = ccsearch.api_key()
    if not key:
        raise SystemExit("No YOUTUBE_API_KEY: cannot verify the licence of the chosen videos.")
    vids = ccsearch.videos_by_ids(ids, key, ccsearch.Quota())
    by = {v["id"]: v for v in vids}
    out = []
    for i in ids:
        v = by.get(i)
        if not v:
            log(f"  skipped {i}: not found or private")
        elif v.get("license") != "creativeCommon":
            log(f"  skipped {i}: licence is {v.get('license')!r}, not Creative Commons")
        else:
            out.append(v)
    return out


YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be",
            "youtube-nocookie.com", "www.youtube-nocookie.com"}


def video_id_from(text: str) -> str:
    """A bare 11-char id, or a YouTube link (watch, youtu.be, shorts, embed, live; extra query
    parameters allowed) -> the video id. Anything else -> ''."""
    x = (text or "").strip().strip("<>")
    if re.fullmatch(r"[\w-]{11}", x):
        return x
    if not re.match(r"(?i)^https?://", x):
        if re.match(r"(?i)^(www\.|m\.)?(youtube\.com|youtu\.be)/", x):
            x = "https://" + x
        else:
            return ""
    try:
        u = urllib.parse.urlsplit(x)
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    if host not in YT_HOSTS:
        return ""
    vid = ""
    if host in ("youtu.be", "www.youtu.be"):
        vid = u.path.strip("/").split("/")[0]
    else:
        parts = [p for p in u.path.split("/") if p]
        if parts[:1] == ["watch"]:
            vid = (urllib.parse.parse_qs(u.query).get("v") or [""])[0]
        elif len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            vid = parts[1]
    return vid if re.fullmatch(r"[\w-]{11}", vid or "") else ""


def parse_ids(spec: str) -> list[str]:
    ids = []
    for x in re.split(r"[\s,]+", spec or ""):
        vid = video_id_from(x)
        if vid and vid not in ids:
            ids.append(vid)
    return ids[:10]


# ---------------------------------------------------------------- artifact copy (500 MB free-plan storage)
def artifact_dir() -> Path:
    return Path(os.environ.get("SHORTS_ARTIFACT_OUT") or (ROOT / "output" / "artifact"))


def make_preview(src: Path, dst: Path) -> bool:
    """Small low-bitrate copy (540x960, ~700 kbit/s): about 4 MB for a 45 s short."""
    import subprocess
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", "scale=540:-2",
           "-c:v", "libx264", "-preset", "veryfast", "-b:v", "650k", "-maxrate", "800k", "-bufsize", "1600k",
           "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(dst)]
    try:
        subprocess.run(cmd, check=True, timeout=300)
        return dst.is_file() and dst.stat().st_size > 0
    except (OSError, subprocess.SubprocessError):
        return False


def existing_artifact_bytes(exclude_name: str = "", keep: int = 3) -> int:
    """Bytes the artifacts we will keep (other than this run's) already use, via the REST API."""
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repo:
        return 0
    try:
        sys.path.insert(0, str(ROOT / ".github" / "scripts"))
        import prune_artifacts as pr
        arts = [a for a in pr.list_artifacts(repo, token) if not a.get("expired") and a.get("name") != exclude_name]
        doomed = {a["id"] for a in pr.select_to_delete(arts + [{"id": -1, "name": exclude_name,
                                                                 "created_at": "9999"}], keep)}
        return sum(int(a.get("size_in_bytes") or 0) for a in arts if a["id"] not in doomed)
    except Exception:  # noqa: BLE001
        return 0


def build_artifact(date: str, manual: bool, log=print, existing: int | None = None) -> dict:
    """Prepare output/artifact/<date>[/ManualCreation] according to artifact_mode.

    off: nothing (unless the Drive delivery failed); preview: small copies; full: the real files.
    If the Drive upload failed, the full set is always kept so the next run can retry.
    The copy is skipped with a warning when it would push storage over artifact_budget_mb."""
    cfg = drive_config()
    mode = cfg["artifact_mode"]
    st = load_state()
    art = artifact_name(date, manual, os.environ.get("GITHUB_RUN_ID", ""))
    must_keep = any(p.get("artifact") == art for p in st.get("pending") or [])
    if must_keep:
        mode = "full"
    if manual and not must_keep:
        # Manual shorts live in Drive only (Clipper/DD-MM-YYYY/ManualCreation). An artifact is kept
        # only as a temporary retry copy when the Drive upload failed.
        log("Manual run: delivered to Drive, so no artifact is kept.")
        return {"upload": False, "mode": "none", "bytes": 0}
    if manual and must_keep:
        log("Manual run: the Drive upload failed, keeping a temporary artifact for the retry.")
    src = stage_dir(date, manual)
    dest = artifact_dir().joinpath(*drive_parts(date, manual)[1:])
    if dest.exists():
        shutil.rmtree(dest)
    files = short_videos(src)
    if mode == "off" or not files:
        log("Artifact copy: off (Drive is the primary store)." if files else "Artifact copy: nothing to keep.")
        return {"upload": False, "mode": mode, "bytes": 0}
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        if mode == "full" or not make_preview(f, dest / f.name):
            shutil.copy2(f, dest / f.name)
        if details_for(f).is_file():
            shutil.copy2(details_for(f), dest / details_for(f).name)
    cr = src / "credits.txt"
    if cr.is_file():
        shutil.copy2(cr, dest / "credits.txt")
    size = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
    used = existing if existing is not None else existing_artifact_bytes(art)
    budget = int(cfg["artifact_budget_mb"]) * 1_000_000
    if used + size > budget and not must_keep:
        shutil.rmtree(dest)
        log(f"::warning::Artifact copy skipped: {size / 1e6:.0f} MB + {used / 1e6:.0f} MB already stored would "
            f"pass the {budget / 1e6:.0f} MB budget (free plan: 500 MB). The set is in Google Drive.")
        return {"upload": False, "mode": mode, "bytes": size}
    if used + size > budget:
        log(f"::warning::Keeping the full set ({size / 1e6:.0f} MB) because the Drive upload failed, "
            f"even though artifact storage is near the limit.")
    log(f"Artifact copy: {mode}, {len(files)} short(s), {size / 1e6:.1f} MB (stored before: {used / 1e6:.0f} MB).")
    return {"upload": True, "mode": mode, "bytes": size}


# ---------------------------------------------------------------- run
def _gh_output(**kv):
    p = os.environ.get("GITHUB_OUTPUT")
    lines = "".join(f"{k}={v}\n" for k, v in kv.items())
    if p:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(lines)
    else:
        sys.stdout.write(lines)


def run(args, log=print, drive_factory=None) -> int:
    from . import autopilot as ap
    cfg = drive_config()
    manual = args.mode == "manual"
    scheduled = os.environ.get("GITHUB_EVENT_NAME", "") == "schedule"
    date = args.date or ist_date()
    state = load_state()
    from . import gdrive
    drive_on = bool(cfg.get("drive_enabled", True))
    connected = gdrive.configured() or bool(os.environ.get("DASHBOARD_URL") and os.environ.get("RUNNER_SECRET"))

    from . import shared_state as sharedmod
    shared = None
    if connected and not args.dry_run:
        shared = sharedmod.open_shared(log=log)
    if scheduled and not manual and not sharedmod.should_run_scheduled(shared, cfg, log=log):
        return 0
    if scheduled and not drive_on:
        log("Send to Google Drive is OFF in the dashboard. The scheduled Drive run stops here "
            "(no download, no render, no upload).")
        return 0
    if scheduled and not connected:
        log("::warning::Google Drive is not connected (GDRIVE_REFRESH_TOKEN missing). "
            "Use Settings → Connect Google Drive in the dashboard. Nothing was made.")
        return 0
    if scheduled and not manual and date in state["delivered"]:
        log(f"Today's set ({date}) is already in Google Drive. Nothing to do (backup schedule).")
        return 0

    def make_drive():
        if drive_factory:
            return drive_factory()
        tok = gdrive_refresh_token()
        return gdrive.Drive(refresh_token=tok, log=log)

    if drive_on and connected and state.get("pending"):
        try:
            retry_pending(state, drive=make_drive(), log=log)
        except Exception as e:  # noqa: BLE001
            log(f"Could not retry pending Drive deliveries: {type(e).__name__}")
        save_state(state)
        gone = state.pop("_delete_artifacts", [])
        if gone:
            delete_artifacts_named(gone, log=log)
            save_state(state)

    count = int(args.count or (cfg.get("drive_daily_count") if not manual else 0) or DEFAULT_DAILY_COUNT)
    count = max(1, min(count, MAX_COUNT))
    ap_state = ap.load_state()
    used = sharedmod.merged_used(set(ap.used_ids(ap_state)), shared, log=log)
    if manual:
        ids = parse_ids(args.videos)
        if not ids:
            raise SystemExit("Manual creation needs one or more YouTube video ids (--videos).")
        videos = _distinct(_manual_videos(ids, log=log), set())   # within a run all sources are distinct
        if not videos:
            raise SystemExit("None of the chosen videos is a verified Creative Commons video.")
        plan = plan_manual(count, videos)
        spare = []
    else:
        cands = _auto_candidates(cfg, used, log=log)
        if not cands:
            raise SystemExit("No unused Creative Commons video passed the filters today.")
        plan = [(v, n) for v, n in plan_split(count, cands) if str(v.get("id")) not in used]
        spare = _distinct([v for v in cands if v["id"] not in {p[0]["id"] for p in plan}], used)
    log(f"Plan for {date}{' (manual)' if manual else ''}: {count} short(s) from {len(plan)} video(s): "
        + ", ".join(f"{v['id']}×{n}" for v, n in plan))
    if args.dry_run:
        return 0

    def progress(stage_name, frac, detail=None):
        ap._write_run_status(stage_name, frac, detail or "")

    work = out_root().parent / "_drive_work" / date
    results, made = [], 0
    queue = list(plan)
    tried = {str(v["id"]) for v, _ in plan}
    k = 0
    widened = False
    max_tries = MAX_SOURCES + 3
    while made < count and k < max_tries:
        if not queue:
            # Top-up: the chosen videos gave fewer usable shorts than asked. Take further unused
            # trending videos (same language filter for daily runs; never a used or tried video).
            nxt = next((v for v in spare if str(v["id"]) not in tried and str(v["id"]) not in used), None)
            if nxt is None and not widened:
                widened = True
                try:
                    more = _auto_candidates(cfg, used | tried, log=log)
                except Exception as e:  # noqa: BLE001
                    log(f"  could not search for more top-up videos: {type(e).__name__}")
                    more = []
                spare += [v for v in more if str(v["id"]) not in tried]
                nxt = next((v for v in spare if str(v["id"]) not in tried and str(v["id"]) not in used), None)
            if nxt is None:
                break
            log(f"Top-up: {made} of {count} short(s) so far; adding unused trending video {nxt['id']} "
                f"{nxt.get('title', '')!r} for the remaining {count - made}.")
            queue.append((nxt, count - made))
        video, n = queue.pop(0)
        tried.add(str(video["id"]))
        n = min(n, count - made)
        k += 1
        log(f"Rendering {n} short(s) from {video['id']} {video.get('title', '')!r}")
        try:
            files = _render(video, n, work / f"src{k}-{video['id']}", args.preset or cfg.get("preset") or "",
                            log=log, progress=progress, cfg=cfg)
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"  could not make shorts from {video['id']}: {type(e).__name__}: {e}")
            files = []
        results.append((video, files))
        made += len(files)
        if len(files) < n:
            log(f"  {video['id']} gave {len(files)} of {n} short(s).")
    results = [(v, f) for v, f in results if f]
    if not results:
        raise SystemExit("No shorts were produced.")
    if made < count:
        log(f"::warning::Made {made} of {count} short(s): no more unused "
            + ("Creative Commons videos" if manual else "English Creative Commons videos" if lang_code(cfg.get("drive_language", "en")) == "en"
               else "matching Creative Commons videos")
            + f" gave enough usable shorts after {k} source video(s). Nothing was reused.")
    if manual:
        sharedmod.push_used(shared, ids, "manual", log=log)
    folder, sources = stage(results, date, manual, log=log, cfg=cfg)
    for s in sources:
        v = s["video"]
        v.setdefault("_picked", "manual" if manual else "drive-daily")
        ap._record(ap_state, v, folder, [{"file": f, "via": "drive"} for f in s["files"]], "drive",
                   extra={"drive_date": date, "manual": manual})
    sharedmod.push_used(shared, [s["video"].get("id") for s in sources], "manual" if manual else "drive-daily", log=log)
    if shared is not None and not manual:
        try:   # keep the shared daily-runner setting in sync with this repo's config when it is missing
            if not shared.daily_runner() and cfg.get("daily_runner"):
                shared.set_daily_runner(sharedmod.config_runner(cfg))
        except Exception:  # noqa: BLE001
            pass

    key = date + ("/ManualCreation" if manual else "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    state["last"] = {"date": date, "manual": manual, "count": made, "run_id": run_id,
                     "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "delivered": False}
    rc = 0
    if not drive_on:
        log("Send to Google Drive is OFF: the shorts are kept as the run's artifact only.")
    elif not connected:
        log("::warning::Google Drive is not connected: the shorts are kept as the run's artifact only.")
    else:
        try:
            info = deliver(folder, date, manual, state, drive=make_drive(), log=log)
            state["delivered"][key] = {"count": info["count"], "at": state["last"]["at"], "manual": manual,
                                       "run_id": run_id}
            state["last"].update(delivered=True)
            log(f"Delivered {info['count']} short(s) to Google Drive: {'/'.join(drive_parts(date, manual))}")
        except Exception as e:  # noqa: BLE001
            art = artifact_name(date, manual, run_id)
            state["pending"] = [p for p in state["pending"] if p.get("artifact") != art] + [
                {"date": date, "manual": manual, "artifact": art, "run_id": run_id, "reason": safe_reason(e)}]
            state["last"]["error"] = safe_reason(e)
            log(f"::error::Google Drive upload failed ({safe_reason(e)}). The shorts are kept in the artifact "
                f"{art} and the next run retries the delivery.")
            rc = 1
    save_state(state)
    ap._write_run_status("done" if rc == 0 else "error", 1.0, f"{made} short(s) for {date}")
    return rc


def safe_reason(e: Exception) -> str:
    """Short, log-safe failure reason: no response bodies, ids or tokens (public repo)."""
    from .gdrive import DriveError, INVALID_GRANT_MSG
    if isinstance(e, DriveError):
        if str(e) == INVALID_GRANT_MSG:
            return "Drive sign-in revoked or expired: reconnect Google Drive in the dashboard"
        if "not connected" in str(e).lower() or "missing" in str(e).lower():
            return str(e).split(".")[0]
        return f"Drive API error HTTP {e.status or 'network'}"
    return type(e).__name__


def gdrive_refresh_token() -> str:
    """GDRIVE_REFRESH_TOKEN (GitHub secret), else the dashboard's encrypted copy via RUNNER_SECRET."""
    tok = (os.environ.get("GDRIVE_REFRESH_TOKEN") or "").strip()
    if tok:
        return tok
    base = (os.environ.get("DASHBOARD_URL") or "").rstrip("/")
    secret = os.environ.get("RUNNER_SECRET") or ""
    if not base or not secret:
        return ""
    try:
        req = urllib.request.Request(f"{base}/api/runner-drive-token",
                                     headers={"X-Runner-Secret": secret, "User-Agent": "clipper"})
        with urllib.request.urlopen(req, timeout=20) as r:
            tok = r.read().decode().strip()
    except Exception:  # noqa: BLE001
        return ""
    if tok and os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{tok}", flush=True)
    return tok


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="shorts.py drive", description="Daily Clipper delivery to Google Drive")
    ap.add_argument("action", nargs="?", default="run", choices=["run", "names", "plan", "artifact"])
    ap.add_argument("--mode", default="daily", choices=["daily", "manual"])
    ap.add_argument("--count", type=int, default=0, help="shorts to make (default: drive_daily_count, 9)")
    ap.add_argument("--videos", default="", help="manual: YouTube video ids, comma-separated")
    ap.add_argument("--preset", default="", help="preset name (default: config preset, else best-edit defaults)")
    ap.add_argument("--date", default="", help="override the DD-MM-YYYY folder name (testing)")
    ap.add_argument("--dry-run", action="store_true")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "names":
        date = args.date or ist_date()
        manual = args.mode == "manual"
        c = drive_config()
        _gh_output(date=date, artifact=artifact_name(date, manual, os.environ.get("GITHUB_RUN_ID", "")),
                   drive_path="/".join(drive_parts(date, manual)), artifact_mode=c["artifact_mode"],
                   keep_artifacts="true" if c["artifact_mode"] != "off" else "false")
        return 0
    if args.action == "artifact":
        date = args.date or ist_date()
        manual = args.mode == "manual"
        res = build_artifact(date, manual, log=print)
        _gh_output(upload="true" if res["upload"] else "false", artifact_mode=res["mode"],
                   artifact_mb=f"{res['bytes'] / 1e6:.1f}")
        return 0
    if args.action == "plan":
        args.dry_run = True
    from .settings import startup
    startup(log=lambda m: print(m, file=sys.stderr))
    try:
        return run(args)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"Drive run failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
