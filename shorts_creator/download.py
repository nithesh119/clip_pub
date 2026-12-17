"""Fetch a video from a URL (yt-dlp) or accept a local file.

We transcribe with Whisper ourselves, so YouTube subtitles/captions are NEVER requested:
subtitle downloads are a separate request that YouTube often rate-limits (HTTP 429).
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

import json
import queue
import subprocess
import sys
import threading

from . import jobctl
from .utils import ffmpeg_bin, popen_kwargs, read_text, run, write_json, write_text

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)


class DownloadError(RuntimeError):
    """Download failure with a short, phone-friendly message and concrete things to try."""

    def __init__(self, message: str, hints: list[str], detail: str = ""):
        super().__init__(message)
        self.message, self.hints, self.detail = message, hints, detail

    def __str__(self):
        tips = "\n".join(f"  - {h}" for h in self.hints)
        return f"{self.message}\nWhat to try:\n{tips}"


def is_url(s: str) -> bool:
    return bool(re.match(r"^https?://", s.strip(), re.I))


def extract_url(text: str) -> str:
    """Phones often share 'Check this out https://youtu.be/...?si=...': pull out the link."""
    text = text.strip()
    if is_url(text):
        return text.split()[0]
    m = URL_RE.search(text)
    return m.group(0) if m else text


COOKIE_HINT = ("Export YouTube cookies from a browser where you're signed in (extension \"Get cookies.txt "
               "LOCALLY\"), save as cookies.txt and run with --cookies cookies.txt (or set YTDLP_COOKIES).")
UPDATE_HINT = "Update the downloader: pip install -U \"yt-dlp[default,curl-cffi]\""
UPLOAD_HINT = "Or download the video yourself and upload the file instead of pasting the link."


def classify(err: str) -> DownloadError:
    e = err.lower()
    if "429" in e or "too many requests" in e:
        return DownloadError("YouTube is rate-limiting this server (too many requests).",
                             ["Wait 10-30 minutes and try again.", COOKIE_HINT, UPDATE_HINT, UPLOAD_HINT], err)
    if "not a bot" in e or "sign in to confirm" in e:
        return DownloadError("YouTube asked to confirm this server isn't a bot.",
                             [COOKIE_HINT, "Try again in a few minutes.", UPLOAD_HINT], err)
    if "private video" in e:
        return DownloadError("This video is private.", ["Use a public or unlisted video.", UPLOAD_HINT], err)
    if "age" in e and ("confirm your age" in e or "age-restricted" in e or "inappropriate" in e):
        return DownloadError("This video is age-restricted.", [COOKIE_HINT, UPLOAD_HINT], err)
    if "members-only" in e or "join this channel" in e:
        return DownloadError("This is a members-only video.", [COOKIE_HINT, UPLOAD_HINT], err)
    if any(k in e for k in ("video unavailable", "is unavailable", "not available", "has been removed",
                            "account associated with this video has been terminated", "does not exist", "http error 404")):
        return DownloadError("This video is unavailable (removed, blocked in this region, or a wrong link).",
                             ["Open the link in a browser to check it plays.", UPLOAD_HINT], err)
    if "unsupported url" in e or "not a valid url" in e:
        return DownloadError("That link isn't a supported video URL.",
                             ["Paste the full video link (e.g. https://www.youtube.com/watch?v=...).", UPLOAD_HINT], err)
    if "po token" in e or "requested format is not available" in e or "only images are available" in e:
        return DownloadError("YouTube didn't offer any downloadable formats to this server.",
                             [UPDATE_HINT, COOKIE_HINT, UPLOAD_HINT], err)
    return DownloadError("Couldn't download the video.", [UPDATE_HINT, "Try again in a few minutes.", UPLOAD_HINT], err)


def _backoff(n: int) -> float:
    """Exponential backoff used by yt-dlp's own retries (http / fragment / extractor)."""
    return min(2.0 * (2 ** n), 30.0)


AUDIO_EXT = (".m4a", ".mp3", ".webm", ".opus", ".ogg", ".wav", ".aac", ".flac", ".mp4", ".mka")


def fetch(source: str, work_dir: Path, max_height: int = 1080, cookies: str | None = None,
          log=None, audio_only: bool = False, progress=None) -> tuple[Path, str]:
    """Return (local media path, title). audio_only=True downloads just the audio track (for
    background music) and normalises it to music.wav (44.1 kHz stereo PCM).
    progress(fraction, detail) is called while downloading (fraction 0..1, detail like
    "video 42% · 12.0/28.5 MB · 2.1 MB/s · 8 s left"). Inside a web job the Cancel button kills
    the yt-dlp process tree (its ffmpeg too) and the partial files are deleted."""
    log = log or (lambda m: None)
    work_dir.mkdir(parents=True, exist_ok=True)
    source = extract_url(source)
    if not is_url(source):
        p = Path(source).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"No such file or URL: {source}")
        return p, re.sub(r"^[0-9a-f]{8}_", "", p.stem)   # drop the web-upload prefix from the title

    stem = "music" if audio_only else "source"
    cached = work_dir / ("music.wav" if audio_only else "source.mp4")
    meta = work_dir / ("music_title.txt" if audio_only else "title.txt")
    if cached.exists() and meta.exists():
        return cached, read_text(meta).strip()

    fmt = ("ba[ext=m4a]/ba/b" if audio_only else
           f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/bv*[height<={max_height}]+ba/b[height<={max_height}]/b")
    cookies = cookies or os.environ.get("YTDLP_COOKIES")
    cookiefile = None
    if cookies:
        if Path(cookies).expanduser().exists():
            cookiefile = str(Path(cookies).expanduser())
        else:
            log(f"  cookies file not found: {cookies} (continuing without)")
    # Bot checks / 429s are intermittent: retry with alternate player clients and growing pauses.
    attempts = [(None, 0), (["default", "web_safari"], 5), (["tv", "web"], 15), (["mweb", "default"], 30)]
    last = ""
    src_info = {}
    try:
        for clients, pause in attempts:
            if pause:
                log(f"  download blocked ({classify(last).message}) - retrying in {pause}s")
                jobctl.sleep(pause)
            cmd = ytdlp_args(source, fmt, str(work_dir / f"{stem}.%(ext)s"), audio_only, cookiefile, clients)
            try:
                src_info = _run_ytdlp(cmd, log=log, progress=progress, what="audio" if audio_only else "video")
                break
            except _YtdlpFailed as e:
                last = e.text
                permanent = classify(last)
                if permanent.message.startswith(("This video is", "That link", "This is a members")):
                    raise permanent from None
        else:
            if last.startswith(STALL_TAG):
                raise DownloadError(f"The download stalled: no data for {stall_seconds()} s, even after retries.",
                                    ["Check this PC's internet connection.", "Try again in a few minutes.",
                                     UPDATE_HINT, UPLOAD_HINT], last) from None
            raise classify(last) from None
    except jobctl.Cancelled:
        cleanup_partials(work_dir, stem)
        log("  download cancelled: partial files removed")
        raise
    except DownloadError:
        cleanup_partials(work_dir, stem)    # failed for good: don't leave half a video on the disk
        raise
    title = src_info.get("title") or "video"
    src_info = {"title": title, "url": src_info.get("webpage_url") or source,
                "channel": src_info.get("channel") or src_info.get("uploader") or "",
                "channel_url": src_info.get("channel_url") or src_info.get("uploader_url") or ""}
    extra = {"id": src_info.get("id") or "", "heatmap": src_info.get("heatmap") or None,
             "chapters": src_info.get("chapters") or None}
    if audio_only:
        raw = next(iter(sorted(p for p in work_dir.glob("music.*")
                               if p.suffix.lower() in AUDIO_EXT and p.name != "music.wav")), None)
        if raw is None:
            raise DownloadError("Download finished but no audio file was found.", [UPDATE_HINT, UPLOAD_HINT])
        to_wav(raw, cached)
        write_text(meta, title)
        return cached, title
    out = next(iter(sorted(p for p in work_dir.glob("source.*") if p.suffix.lower() in
                           (".mp4", ".mkv", ".webm", ".mov", ".m4v"))), None)
    if out is None:
        raise DownloadError("Download finished but no video file was found.", [UPDATE_HINT, UPLOAD_HINT])
    if out.suffix.lower() != ".mp4":  # normalise container
        mp4 = work_dir / "source.mp4"
        run(["ffmpeg", "-y", "-i", str(out), "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", str(mp4)])
        out = mp4
    write_text(meta, title)
    try:   # used for the credit line in YouTube descriptions
        write_json(work_dir / "source_info.json", {**src_info, **extra})   # + heatmap ("Most replayed")
    except OSError:
        pass
    return out, title


# ---------------------------------------------------------------- yt-dlp as a child process
# Run as `python -m yt_dlp` (not in-process) so a download can be killed at any moment (Cancel),
# its progress read line by line, and a stalled connection detected and retried.
STALL_TAG = "STALLED:"
PROG = "[scprog]"
INFO = "[scinfo]"


def stall_seconds() -> int:
    try:
        return max(1, int(float(os.environ.get("YTDLP_STALL_SEC", "90"))))
    except ValueError:
        return 90


def ytdlp_cmd() -> list[str]:
    """Command prefix that starts yt-dlp (tests swap it for a fake)."""
    return [sys.executable, "-m", "yt_dlp"]


def ytdlp_args(source: str, fmt: str, outtmpl: str, audio_only: bool, cookiefile: str | None,
               clients: list[str] | None) -> list[str]:
    exp = "exp=2:30"     # same backoff as before: 2, 4, 8 ... 30 s
    a = ytdlp_cmd() + [
        "--ignore-config", "--no-playlist", "--force-overwrites", 
        "-f", fmt, "-o", outtmpl,
        # never fetch captions/thumbnails/extra files: we only need the media (Whisper does the text)
        "--no-write-subs", "--no-write-auto-subs", "--no-write-thumbnail", "--no-write-info-json",
        "--no-write-comments",
        # resilience against 429 / flaky connections
        "--retries", "10", "--fragment-retries", "10", "--extractor-retries", "3", "--file-access-retries", "3",
        "--retry-sleep", f"http:{exp}", "--retry-sleep", f"fragment:{exp}", "--retry-sleep", f"extractor:{exp}",
        "--sleep-requests", "1", "--socket-timeout", "30",
        # progress + final info as machine-readable lines on stdout
        "--newline", "--progress", "--no-color",
        "--progress-template", "download:" + PROG + " %(progress.status)s %(progress.downloaded_bytes)s "
        "%(progress.total_bytes)s %(progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s "
        "%(progress.fragment_index)s %(progress.fragment_count)s %(progress.filename)s",
        "--print", "after_move:" + INFO + " %(.{title,webpage_url,channel,uploader,channel_url,uploader_url,id,heatmap,chapters})j",
    ]
    try:
        a += ["--ffmpeg-location", ffmpeg_bin()]
    except Exception:   # noqa: BLE001 - yt-dlp then looks on PATH itself
        pass
    if not audio_only:
        a += ["--merge-output-format", "mp4"]
    if cookiefile:
        a += ["--cookies", cookiefile]
    if clients:
        a += ["--extractor-args", "youtube:player_client=" + ",".join(clients)]
    return a + ["--", source]


class _YtdlpFailed(Exception):
    def __init__(self, text: str):
        super().__init__(text[:300])
        self.text = text


def _num(x):
    try:
        v = float(x)
        return v if v == v else None   # NaN
    except (TypeError, ValueError):
        return None


def _mb(b):
    return f"{b / 1048576:.1f}"


def _fmt_eta(s):
    s = int(s)
    return f"{s // 60} min {s % 60:02d} s" if s >= 90 else f"{s} s"


def parse_progress(line: str):
    """'[scprog] downloading 1024 4096 NA 512.0 6 NA NA /path/source.f137.mp4' -> dict, or None.
    frac uses the exact size, else fragments (HLS/DASH), else the size estimate (capped below 100%)."""
    if not line.startswith(PROG):
        return None
    parts = line[len(PROG):].strip().split(None, 8)
    if len(parts) < 6:
        return None
    st, done, total, est, speed, eta = parts[:6]
    fi, fc = (_num(parts[6]), _num(parts[7])) if len(parts) >= 8 else (None, None)
    done, total, est = _num(done) or 0.0, _num(total), _num(est)
    if st == "finished":
        frac = 1.0
    elif total:
        frac = done / total
    elif fi is not None and fc:
        frac = fi / fc
    elif est and est > done * 1.01:     # the first estimate is often just the first chunk: ignore that
        frac = done / est
    else:
        frac = 0.0
    if st != "finished":
        frac = min(frac, 0.99)
    return {"status": st, "done": done, "total": total, "est": est, "speed": _num(speed), "eta": _num(eta),
            "frac": max(0.0, frac), "file": parts[8] if len(parts) > 8 else ""}


def _run_ytdlp(cmd: list[str], log, progress=None, what="video") -> dict:
    """Run one yt-dlp attempt. Returns the info dict; raises _YtdlpFailed / jobctl.Cancelled."""
    tok = jobctl.current()
    if tok:
        tok.check()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace", env=env,
                            **popen_kwargs(), **jobctl.popen_group_kwargs())
    q: queue.Queue = queue.Queue()

    def pump(stream, tag):
        try:
            for ln in stream:
                q.put((tag, ln.rstrip("\r\n")))
        except (OSError, ValueError):
            pass
        q.put((tag, None))

    for stream, tag in ((proc.stdout, "out"), (proc.stderr, "err")):
        threading.Thread(target=pump, args=(stream, tag), daemon=True).start()
    if tok:
        tok.add(proc)
    stall = stall_seconds()
    info, errs, open_streams = {}, [], 2
    last_activity, last_bytes = time.monotonic(), -1.0
    files: list[str] = []
    last_report = 0.0
    try:
        while open_streams:
            if tok and tok.cancelled:
                raise jobctl.Cancelled()
            try:
                tag, ln = q.get(timeout=0.5)
            except queue.Empty:
                if time.monotonic() - last_activity > stall:
                    log(f"  download stalled: no data for {stall} s - stopping this attempt")
                    jobctl.kill_tree(proc)
                    raise _YtdlpFailed(f"{STALL_TAG} no data for {stall} s")
                continue
            if ln is None:
                open_streams -= 1
                continue
            if tag == "out":
                pr = parse_progress(ln)
                if pr:
                    if pr["done"] != last_bytes:          # only real data counts as activity (not repeats)
                        last_bytes, last_activity = pr["done"], time.monotonic()
                    if pr["file"] and pr["file"] not in files:
                        files.append(pr["file"])          # a new stream started (video, then audio)
                    part = max(len(files) - 1, 0)
                    frac = pr["frac"]
                    size = pr["total"] or (pr["est"] if pr["est"] and pr["est"] > pr["done"] else None)
                    if progress and (time.monotonic() - last_report > 0.4 or pr["status"] == "finished"):
                        last_report = time.monotonic()
                        bits = [f"{what if part == 0 else 'audio'} {frac * 100:.0f}%"]
                        if size:
                            bits.append(f"{_mb(pr['done'])}/{'' if pr['total'] else '~'}{_mb(size)} MB")
                        elif pr["done"]:
                            bits.append(f"{_mb(pr['done'])} MB")
                        if pr["speed"]:
                            bits.append(f"{_mb(pr['speed'])} MB/s")
                        if pr["eta"] is not None and pr["status"] == "downloading":
                            bits.append(_fmt_eta(pr["eta"]) + " left")
                        overall = frac * 0.9 if part == 0 else 0.9 + 0.08 * frac
                        progress(min(overall, 0.98), " · ".join(bits))
                elif ln.startswith(INFO):
                    last_activity = time.monotonic()
                    try:
                        info = json.loads(ln[len(INFO):].strip()) or {}
                    except ValueError:
                        info = {}
                elif ln.strip():
                    last_activity = time.monotonic()
            else:
                last_activity = time.monotonic()
                if ln.startswith("WARNING:"):
                    if "po token" not in ln.lower():
                        log(f"  yt-dlp: {ln[8:].strip()[:200]}")
                elif ln.strip():
                    errs.append(ln)
        while proc.poll() is None:
            if tok and tok.wait(0.2):
                raise jobctl.Cancelled()
            if not tok:
                time.sleep(0.1)
    except BaseException:
        jobctl.kill_tree(proc)
        try:
            proc.wait(10)
        except Exception:   # noqa: BLE001
            pass
        raise
    finally:
        if tok:
            tok.discard(proc)
    if tok and tok.cancelled:
        raise jobctl.Cancelled()
    if proc.returncode != 0:
        raise _YtdlpFailed("\n".join(errs[-20:]) or f"yt-dlp exited with code {proc.returncode}")
    if progress:
        progress(0.99, f"{what} downloaded")
    return info


def cleanup_partials(work_dir: Path, stem: str):
    """Delete what a cancelled/killed download leaves behind (never a finished cached file)."""
    for p in list(work_dir.glob(stem + ".*")):
        n = p.name
        if (n.endswith((".part", ".ytdl", ".temp")) or ".part-Frag" in n or ".temp." in n
                or re.match(re.escape(stem) + r"\.f[0-9a-z-]+\.", n)):
            try:
                p.unlink()
            except OSError:
                pass


def to_wav(src: Path, dst: Path):
    """Any audio/video file -> 44.1 kHz stereo 16-bit WAV (atomic)."""
    tmp = dst.with_name(dst.stem + ".part.wav")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(tmp)])
    os.replace(tmp, dst)
    return dst
