"""Web UI: paste a link (or upload a file), watch progress, preview & download shorts.

Run:  uvicorn webapp:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.requests import ClientDisconnect
from fastapi.staticfiles import StaticFiles

from urllib.parse import quote

from shorts_creator.utils import (ROOT, TimeRangeError, check_range, fmt_timecode, parse_timecode, safe_console,
                                  safe_filename)

safe_console()
from shorts_creator.settings import startup  # noqa: E402
startup()  # keys.txt -> .env (masked messages), then load .env

from shorts_creator import llm  # noqa: E402
from shorts_creator import settings as settingsmod  # noqa: E402
from shorts_creator.download import DownloadError, extract_url, is_url
from shorts_creator.pipeline import Options, run_pipeline
from shorts_creator.stream import parse_facecam
from dataclasses import replace  # noqa: E402
from shorts_creator import batch as batchmod  # noqa: E402
from shorts_creator import broll as brollmod  # noqa: E402
from shorts_creator import channels as chmod  # noqa: E402
from shorts_creator import cuts as cutsmod  # noqa: E402
from shorts_creator import effects as effectsmod  # noqa: E402
from shorts_creator import presets as presetsmod  # noqa: E402
from shorts_creator import translate as translatemod  # noqa: E402
from shorts_creator.subtitles import CAPTION_STYLES, COLORS as CAPTION_COLORS, FONTS as FONT_CHOICES  # noqa: E402
from shorts_creator.subtitles import POSITIONS as CAPTION_POSITIONS  # noqa: E402

ALLOW_LOCAL = os.environ.get("SHORTS_ALLOW_LOCAL", "") == "1"  # allow server file paths in the URL box
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".3gp"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma", ".webm", ".mp4", ".mka", ".aiff", ".aif"}


def _count(v: str, field: str):
    """Blank / 'all' -> None (all shorts), else int >= 0."""
    v = (v or "").strip().lower()
    if v in ("", "all"):
        return None
    try:
        n = int(float(v))
    except ValueError:
        raise HTTPException(400, f"{field} must be a number, or blank / 'all' for every short.")
    if n < 0:
        raise HTTPException(400, f"{field} can't be negative.")
    return n


def _pct(v: float) -> float:
    """Slider 0-100 (or already 0-1) -> 0-1."""
    v = float(v)
    return max(0.0, min(v / 100.0 if v > 1 else v, 1.0))


def friendly_error(e: Exception) -> dict:
    """Short message + things to try (shown on the phone) + raw detail (collapsed)."""
    if isinstance(e, DownloadError):
        return {"message": e.message, "hints": e.hints, "detail": (e.detail or "")[-1500:]}
    msg = str(e)
    if isinstance(e, TimeRangeError):
        return {"message": msg, "hints": ["Fix the Start / End time, or leave both blank to use the whole video."],
                "detail": ""}
    if isinstance(e, FileNotFoundError):
        return {"message": "That file or link couldn't be found.",
                "hints": ["Paste a full video link starting with https://", "Or upload the video file."], "detail": msg}
    if "Not enough speech" in msg or "Speech too short" in msg:
        return {"message": "Not enough talking in this video to make shorts.",
                "hints": ["Use a video with speech (talk, podcast, interview).", "Lower the Min seconds option."],
                "detail": msg}
    if "no video stream" in msg.lower():
        return {"message": "That file has no video track.", "hints": ["Upload a video file, not audio."], "detail": msg}
    return {"message": "Something went wrong while making the shorts.",
            "hints": ["Try again.", "If it keeps failing, try a shorter video or another link."], "detail": msg[-1500:]}

OUT = Path(os.environ.get("SHORTS_OUT") or (ROOT / "output")).resolve()  # not cwd-dependent
UPLOADS = OUT / "_uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Shorts Clip Creator")
app.mount("/files", StaticFiles(directory=str(OUT)), name="files")
JOBS: dict[str, dict] = {}


from shorts_creator import jobctl  # noqa: E402

JobCancelled = jobctl.Cancelled
RUNNING: dict[str, str] = {}   # {"id": job_id} of the job that is running now (one at a time: CPU bound)
ORDER: list[str] = []          # waiting job ids, first come first served
COND = threading.Condition()
CANCEL_GRACE = 8.0             # seconds a cancelled job gets to stop before its slot is given to the next job


def _stamp():
    return time.strftime("%H:%M:%S")


def _clean_cancelled(job: dict):
    """A cancelled job leaves nothing half-made behind: drop its (partial) output folder."""
    opt = job.get("_opt")
    try:
        d = Path(opt.out).resolve() if opt else None
        if d and d.is_dir() and d.parent == (OUT / "web").resolve():
            shutil.rmtree(d, ignore_errors=True)
    except Exception:   # noqa: BLE001
        pass


def _mark_cancelled(job: dict, msg: str):
    if job.get("status") != "cancelled":
        job.update(status="cancelled", stage="cancelled", detail="")
        job.pop("waiting", None)
        job["log"].append(f"[{_stamp()}] {msg}")
        job["updated"] = time.time()


def _release(job_id: str):
    with COND:
        if RUNNING.get("id") == job_id:
            RUNNING.pop("id", None)
        if job_id in ORDER:
            ORDER.remove(job_id)
        COND.notify_all()


def _worker(job_id: str, source: str, opt: Options):
    job = JOBS[job_id]
    token = job.setdefault("_token", jobctl.CancelToken())

    def log(m):
        job["log"].append(str(m))
        job["updated"] = time.time()

    def progress(stage, f, detail=None):
        if token.cancelled:
            raise JobCancelled()
        job["stage"], job["progress"] = stage, round(f, 3)
        job["detail"] = detail or ""
        job["updated"] = time.time()

    job["stage"] = "queued"
    last = ""
    with COND:                                   # wait for our turn (FIFO), wake up at once on finish/cancel
        if job_id not in ORDER:
            ORDER.append(job_id)
        while True:
            if token.cancelled or job.get("status") == "cancelled":
                if job_id in ORDER:
                    ORDER.remove(job_id)
                COND.notify_all()
                _mark_cancelled(job, "Cancelled while waiting (removed from the queue)")
                return
            ahead = [i for i in ORDER if JOBS.get(i, {}).get("status") == "queued"]
            if not RUNNING.get("id") and ahead and ahead[0] == job_id:
                ORDER.remove(job_id)
                RUNNING["id"] = job_id
                break
            other = JOBS.get(RUNNING.get("id", ""), {})
            if other:
                msg = (f"Waiting for job {other.get('id', '?')} to finish "
                       f"({STAGE_NAMES.get(other.get('stage'), other.get('stage', '...'))} {round(100 * other.get('progress', 0))}%)")
            else:
                pos = ahead.index(job_id) if job_id in ahead else 0
                msg = f"Waiting: {pos} job(s) ahead in the queue"
            job["waiting"] = msg
            if msg.split(" (")[0] != last:
                log(f"[{_stamp()}] {msg}. Cancel it or wait; jobs run one after another.")
                last = msg.split(" (")[0]
            COND.wait(1.0)
    job.pop("waiting", None)
    job["status"] = "running"
    log(f"[{_stamp()}] Started")
    done = threading.Event()

    def run():
        try:
            with jobctl.use(token):
                res = run_pipeline(source, opt, progress=progress, log=log)
            if token.cancelled:
                raise JobCancelled()
            for c in res["clips"]:
                # URL paths always use "/" (Path on Windows would give backslashes)
                c["url"] = "/files/" + quote(Path(c["file"]).resolve().relative_to(OUT).as_posix())
            job.update(status="done", result=res, progress=1.0, stage="done", detail="")
            log(f"[{_stamp()}] Done: {len(res['clips'])} short(s)")
        except JobCancelled:
            _mark_cancelled(job, "Cancelled")
            _clean_cancelled(job)
        except BaseException as e:   # noqa: BLE001 - a job thread must always end in a visible state
            if token.cancelled:
                _mark_cancelled(job, "Cancelled")
                _clean_cancelled(job)
            else:
                log(traceback.format_exc(limit=3))
                fe = friendly_error(e if isinstance(e, Exception) else RuntimeError(repr(e)))
                job.update(status="error", error=fe["message"], error_info=fe)
        finally:
            done.set()

    threading.Thread(target=run, daemon=True, name=f"job-{job_id}").start()
    try:
        while not done.wait(0.5):
            if token.cancelled and job.get("_cancel_at") and time.time() - job["_cancel_at"] > CANCEL_GRACE:
                # a step that can't be interrupted (e.g. a long AI call): give the slot to the next job now;
                # the old thread ends on its own at the next check and changes nothing
                _mark_cancelled(job, "Cancelled (the last step is still finishing in the background)")
                _clean_cancelled(job)
                break
    finally:
        _release(job_id)


STAGE_NAMES = {"queued": "waiting", "download": "downloading", "audio": "extracting audio",
               "transcribe": "transcribing", "score": "finding moments", "render": "rendering"}


def _is_local(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in LOCAL_HOSTS or ALLOW_LOCAL


# ---------- resumable chunked uploads: the browser sends the file in pieces (PUT raw bytes, no multipart),
# each piece is appended straight to disk. Works for 5 GB+ files, shows real progress, resumes after a
# dropped connection (and after a server restart) because the received size is simply the .part file size.
CHUNK_MAX = 64 << 20
MAX_UPLOAD = int(float(os.environ.get("MAX_UPLOAD_GB", 50)) * (1 << 30))
KEEP_HOURS = float(os.environ.get("UPLOAD_KEEP_HOURS", 48))


def _meta_path(uid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{16}", uid or ""):
        raise HTTPException(404, "Unknown upload.")
    return UPLOADS / f"{uid}.upload.json"


def _meta(uid: str) -> dict:
    mp = _meta_path(uid)
    if not mp.exists():
        raise HTTPException(404, "Upload not found (it may have expired). Choose the file again.")
    return json.loads(mp.read_text(encoding="utf-8"))


def _cleanup_uploads():
    """Remove uploads older than UPLOAD_KEEP_HOURS (default 48 h) so big videos don't fill the disk."""
    cutoff = time.time() - KEEP_HOURS * 3600
    for f in UPLOADS.glob("*"):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


_cleanup_uploads()


@app.post("/api/uploads")
def start_upload(body: dict = Body(...)):
    """body {name, size, kind: video|music, fingerprint?} -> {id, received, chunk}. Same fingerprint
    (name+size+lastModified) as an unfinished upload -> resume it."""
    kind = "music" if body.get("kind") == "music" else "video"
    raw = str(body.get("name") or "")
    default = "music.mp3" if kind == "music" else "upload.mp4"
    name = safe_filename(re.split(r"[\\/]", raw)[-1] or default, max_len=60, default=default)
    ext = Path(name).suffix.lower()
    if kind == "video" and ext not in VIDEO_EXT:
        raise HTTPException(400, "Please choose a video file (mp4, mov, mkv, webm...).")
    if kind == "music" and ext not in AUDIO_EXT:
        raise HTTPException(400, "Music must be an audio file (mp3, wav, m4a, ogg...).")
    try:
        size = int(body.get("size"))
    except (TypeError, ValueError):
        raise HTTPException(400, "Missing file size.")
    if size <= 0:
        raise HTTPException(400, "That file is empty.")
    if size > MAX_UPLOAD:
        raise HTTPException(413, f"File is larger than {MAX_UPLOAD / (1 << 30):.0f} GB (MAX_UPLOAD_GB).")
    fp = str(body.get("fingerprint") or "")[:300]
    if fp:
        for mp in sorted(UPLOADS.glob("*.upload.json"), key=lambda x: -x.stat().st_mtime):
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if m.get("fingerprint") == fp and m.get("size") == size and m.get("kind") == kind:
                part, final = Path(m["part"]), Path(m["path"])
                if final.exists():
                    return {"id": m["id"], "received": size, "done": True, "chunk": 16 << 20}
                if part.exists():
                    return {"id": m["id"], "received": part.stat().st_size, "done": False, "chunk": 16 << 20}
    free = shutil.disk_usage(UPLOADS).free
    if free < size + (1 << 30):
        raise HTTPException(507, f"Not enough free disk space for this upload: need {size / (1 << 30):.1f} GB + 1 GB, "
                                 f"free {free / (1 << 30):.1f} GB on the drive with {UPLOADS}. Free some space, or use "
                                 "'File on this PC' (no copy needed).")
    uid = uuid.uuid4().hex[:16]
    final = UPLOADS / f"{uid[:8]}_{name}"
    part = final.with_name(final.name + ".part")
    part.touch()
    m = {"id": uid, "name": name, "size": size, "kind": kind, "fingerprint": fp, "path": str(final), "part": str(part)}
    _meta_path(uid).write_text(json.dumps(m), encoding="utf-8")
    print(f"[upload] {uid} started: {name} ({size / (1 << 20):.0f} MB)", flush=True)
    return {"id": uid, "received": 0, "done": False, "chunk": 16 << 20}


@app.get("/api/uploads/{uid}")
def upload_status(uid: str):
    m = _meta(uid)
    final, part = Path(m["path"]), Path(m["part"])
    got = m["size"] if final.exists() else (part.stat().st_size if part.exists() else 0)
    return {"id": uid, "received": got, "size": m["size"], "done": final.exists()}


async def _drain(request: Request, limit: int = CHUNK_MAX):
    """Read and discard the rest of a refused chunk, so the browser gets a clean reply (not a connection reset)."""
    n = 0
    try:
        async for piece in request.stream():
            n += len(piece)
            if n > limit:
                break
    except ClientDisconnect:
        pass


@app.put("/api/uploads/{uid}")
async def upload_chunk(uid: str, request: Request, offset: int = 0):
    m = _meta(uid)
    final, part = Path(m["path"]), Path(m["part"])
    if final.exists():
        return {"received": m["size"], "done": True}
    cur = part.stat().st_size if part.exists() else 0
    if offset != cur:     # client is out of sync (retry after a drop): tell it where to continue
        await _drain(request)
        return JSONResponse({"received": cur, "done": False, "detail": "offset mismatch"}, status_code=409)
    written = 0
    too_big = False
    buf = bytearray()
    f = open(part, "ab")
    try:
        try:
            async for piece in request.stream():
                written += len(piece)
                if too_big:
                    if written > 2 * CHUNK_MAX:
                        break
                    continue                  # discard the rest so the browser gets a clean 413
                if written > CHUNK_MAX or cur + written > m["size"]:
                    too_big = True
                    buf.clear()
                    f.close()
                    os.truncate(part, cur)
                    continue
                buf += piece
                if len(buf) >= (4 << 20):
                    await asyncio.to_thread(f.write, bytes(buf))
                    buf.clear()
            if buf:
                await asyncio.to_thread(f.write, bytes(buf))
        except ClientDisconnect:
            pass          # whatever arrived is kept; the browser resumes from the .part size
        except OSError as e:
            f.close()
            os.truncate(part, cur)
            raise HTTPException(507, f"Could not write the upload to disk ({e.strerror or e}). Is the disk full?")
    finally:
        if not f.closed:
            f.close()
    if too_big:
        return JSONResponse({"received": cur, "done": False, "detail": "Chunk too large."}, status_code=413)
    got = part.stat().st_size
    if got == m["size"]:
        os.replace(part, final)
        print(f"[upload] {uid} complete: {final.name}", flush=True)
        return {"received": got, "done": True}
    return {"received": got, "done": False}


def _local_file(raw: str, request: Request, kinds: set, what: str) -> str:
    """A path on the PC running the app. Only for requests from that PC (localhost)."""
    if not _is_local(request):
        raise HTTPException(403, "File paths only work on the computer running Shorts Creator "
                                 "(open http://localhost:8000 there). From a phone, upload the file instead.")
    p = Path(os.path.expandvars(raw.strip().strip('"').strip("'"))).expanduser()
    if not p.is_file():
        raise HTTPException(400, f"{what} not found: {p}")
    if p.suffix.lower() not in kinds:
        raise HTTPException(400, f"That doesn't look like a {what.lower()} ({p.suffix or 'no extension'}).")
    return str(p.resolve())


def _uploaded(uid: str, kind: str) -> str:
    m = _meta(uid)
    if m.get("kind") != kind or not Path(m["path"]).exists():
        raise HTTPException(400, "The upload did not finish. Please choose the file again.")
    return m["path"]


@app.get("/api/browse")
def browse(request: Request, path: str = "", kind: str = "video"):
    """Folder listing for the 'File on this PC' picker (localhost only)."""
    if not _is_local(request):
        raise HTTPException(403, "Browsing files only works on the computer running Shorts Creator.")
    exts = AUDIO_EXT if kind == "music" else VIDEO_EXT
    if not path.strip():
        roots = []
        if os.name == "nt":
            import string
            roots = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
        home = Path.home()
        for sub in ("Videos", "Downloads", "Desktop", "Movies", "Music", ""):
            q = home / sub
            if q.is_dir():
                roots.append(str(q))
        if os.name != "nt":
            roots.append("/")
        return {"path": "", "parent": None, "dirs": [{"name": r, "path": r} for r in dict.fromkeys(roots)], "files": []}
    d = Path(path).expanduser()
    if not d.is_dir():
        raise HTTPException(400, f"Not a folder: {d}")
    dirs, files = [], []
    try:
        entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
    except OSError as e:
        raise HTTPException(400, f"Can't open {d}: {e.strerror or e}")
    for e in entries:
        if e.name.startswith((".", "$")):
            continue
        try:
            if e.is_dir():
                dirs.append({"name": e.name, "path": e.path})
            elif Path(e.name).suffix.lower() in exts:
                files.append({"name": e.name, "path": e.path, "size": e.stat().st_size})
        except OSError:
            continue
        if len(dirs) + len(files) > 800:
            break
    parent = str(d.parent) if d.parent != d else ""
    return {"path": str(d), "parent": parent, "dirs": dirs, "files": files}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    """Works at every stage: a waiting job leaves the queue at once; a running one has its
    yt-dlp / ffmpeg process tree killed, partial files removed, and the next job starts."""
    if job_id not in JOBS:
        raise HTTPException(404, "unknown job")
    j = JOBS[job_id]
    if j["status"] not in ("queued", "running"):
        return {"ok": True, "status": j["status"]}
    j["cancel"] = True
    j["_cancel_at"] = time.time()
    tok = j.setdefault("_token", jobctl.CancelToken())
    if j["status"] == "queued":
        with COND:
            if job_id in ORDER:
                ORDER.remove(job_id)
            tok.event.set()
            _mark_cancelled(j, "Cancelled while waiting (removed from the queue)")
            COND.notify_all()
        return {"ok": True, "status": "cancelled"}
    j["log"].append(f"[{_stamp()}] Cancel requested: stopping now")
    tok.cancel()                     # kills the running yt-dlp / ffmpeg (whole process tree)
    for _ in range(30):              # usually stops within a fraction of a second
        if j["status"] != "running":
            break
        time.sleep(0.1)
    return {"ok": True, "status": j["status"]}


@app.post("/api/jobs")
def create_job(request: Request, url: str = Form(""), file: UploadFile | None = File(None), num_clips: str = Form("3"),
               upload_id: str = Form(""), local_path: str = Form(""), music_upload_id: str = Form(""),
               music_path: str = Form(""),
                     min_len: float = Form(15), max_len: float = Form(60), crop: str = Form("auto"),
                     hook: bool = Form(True), hook_duration: float = Form(3.0), hook_color: str = Form("red"),
                     model: str = Form("small"), karaoke: bool = Form(True), use_llm: bool = Form(True),
                     min_score: float = Form(0.40), facecam: str = Form(""),
                     music_file: UploadFile | None = File(None), music_url: str = Form(""),
                     music_volume: float = Form(12), music_count: str = Form(""), music_pick: str = Form("top"),
                     watermark: str = Form(""), watermark_opacity: float = Form(25),
                     watermark_position: str = Form("bottom-right"), watermark_size: str = Form("medium"),
                     effects: bool = Form(False), effects_count: str = Form(""), effects_pick: str = Form("top"),
                     start_time: str = Form(""), end_time: str = Form(""),
                     caption_style: str = Form("classic"), caption_font: str = Form(""), caption_color: str = Form(""),
                     caption_position: str = Form(""), emoji: bool = Form(False), caption_mode: str = Form("original"),
                     caption_lang: str = Form(""), cut_strength: str = Form("off"), effects_list: str = Form(""),
                     broll: bool = Form(False), broll_count: int = Form(2), broll_credit: bool = Form(True),
                     retention: bool = Form(False), retention_count: str = Form(""), cover: bool = Form(True),
                     batch: str = Form(""), preset: str = Form(""), intent: str = Form("")):
    # Only the "Create shorts" button (and Find videos' "Proceed") sends intent=create. Anything else that
    # reaches this endpoint (Enter in a field, a stray/native form submit, a prefetch) never starts a download.
    if intent != "create":
        raise HTTPException(400, "Press Create shorts to start a job.")
    try:   # optional time range; checked against the video length once it is downloaded
        t_start = parse_timecode(start_time, "Start time")
        t_end = parse_timecode(end_time, "End time")
        check_range(t_start, t_end, None, min_len=1)
    except TimeRangeError as e:
        raise HTTPException(400, str(e))
    # sync handler: FastAPI runs it in a worker thread, so copying a big multipart upload never blocks the server
    items = None
    if batch.strip():
        items, errs = batchmod.parse(batch, limit=50)
        if errs:
            raise HTTPException(400, "Batch list: " + "; ".join(errs[:5]))
        if not items:
            raise HTTPException(400, "The batch list has no links.")
        source = ""
    elif upload_id.strip():
        source = _uploaded(upload_id.strip(), "video")
    elif local_path.strip():
        source = _local_file(local_path, request, VIDEO_EXT, "Video file")
    elif file is not None and file.filename:
        # basename regardless of the client OS separator, then make it valid on Windows too
        name = safe_filename(re.split(r"[\\/]", file.filename)[-1] or "upload.mp4", max_len=60, default="upload.mp4")
        if Path(name).suffix.lower() not in VIDEO_EXT and not (file.content_type or "").startswith("video/"):
            raise HTTPException(400, "Please upload a video file (mp4, mov, webm...).")
        if not Path(name).suffix:
            name += ".mp4"
        dest = UPLOADS / f"{uuid.uuid4().hex[:8]}_{name}"
        with dest.open("wb") as f:
            shutil.copyfileobj(file.file, f, 1024 * 1024)
        source = str(dest)
    elif url.strip():
        source = extract_url(url)
        if not is_url(source):
            if _is_local(request) and Path(source.strip().strip('"')).expanduser().is_file():
                source = _local_file(source, request, VIDEO_EXT, "Video file")   # a PC path pasted in the link box
            else:
                raise HTTPException(400, "Paste a full video link starting with https:// (or upload a file)."
                                    + (" On this PC you can also paste a file path." if _is_local(request) else ""))
    else:
        raise HTTPException(400, "Paste a video link or choose a video file.")
    if crop not in ("auto", "stream", "speaker", "face", "center", "blur"):
        raise HTTPException(400, "crop must be auto|stream|speaker|face|center|blur")
    n_raw = str(num_clips).strip().lower()
    try:
        n = 0 if n_raw in ("all", "0", "") else max(1, min(int(float(n_raw)), 20))
    except ValueError:
        raise HTTPException(400, "Number of shorts must be a number or 'all'.")
    try:
        cam = parse_facecam(facecam.strip()) if facecam.strip() else None
    except ValueError as e:
        raise HTTPException(400, str(e).replace("--facecam", "Facecam"))
    music = None
    if music_upload_id.strip():
        music = _uploaded(music_upload_id.strip(), "music")
    elif music_path.strip():
        music = _local_file(music_path, request, AUDIO_EXT, "Music file")
    elif music_file is not None and music_file.filename:
        mname = safe_filename(re.split(r"[\\/]", music_file.filename)[-1] or "music.mp3", max_len=60, default="music.mp3")
        if Path(mname).suffix.lower() not in AUDIO_EXT and not (music_file.content_type or "").startswith(("audio/", "video/")):
            raise HTTPException(400, "Music must be an audio file (mp3, wav, m4a, ogg...).")
        mdest = UPLOADS / f"{uuid.uuid4().hex[:8]}_{mname}"
        with mdest.open("wb") as f:
            shutil.copyfileobj(music_file.file, f, 1024 * 1024)
        music = str(mdest)
    elif music_url.strip():
        music = extract_url(music_url)
        if not is_url(music) and _is_local(request) and Path(music.strip().strip('"')).expanduser().is_file():
            music = _local_file(music, request, AUDIO_EXT, "Music file")
        elif not is_url(music):
            raise HTTPException(400, "Paste a full music link starting with https:// (or upload an audio file).")
    if watermark_position not in ("bottom-right", "bottom-left", "top-right", "top-left", "center", "diagonal"):
        watermark_position = "bottom-right"
    if watermark_size not in ("small", "medium", "large"):
        watermark_size = "medium"
    fields = dict(min_len=min_len, max_len=max_len, crop=crop, hook=hook, hook_duration=hook_duration,
                  hook_color=hook_color, model=model, karaoke=karaoke, use_llm=use_llm, min_score=min_score,
                  music_volume=music_volume, music_count=music_count, music_pick=music_pick, watermark=watermark,
                  watermark_opacity=watermark_opacity, watermark_position=watermark_position,
                  watermark_size=watermark_size, effects=effects, effects_count=effects_count,
                  effects_pick=effects_pick, caption_style=caption_style, caption_font=caption_font,
                  caption_color=caption_color, caption_position=caption_position, emoji=emoji,
                  caption_mode=caption_mode, caption_lang=caption_lang, cut_strength=cut_strength,
                  effects_list=effects_list, broll=broll, broll_count=broll_count, broll_credit=broll_credit,
                  retention=retention, retention_count=retention_count, cover=cover)
    base = build_options(fields, n, cam, music, t_start, t_end)
    if items is None:
        now = time.time()
        for j in JOBS.values():     # double click / double submit: reuse the job made a moment ago
            if (j.get("_source") == source and j.get("preset", "") == preset and not j.get("batch")
                    and j["status"] in ("queued", "running") and now - j.get("created", 0) < 3
                    and j.get("_opt") is not None and replace(j["_opt"], out="") == replace(base, out="")):
                return {"id": j["id"], "duplicate": True}
        return {"id": _new_job(source, base, preset=preset)}
    ids = _start_batch([(it["url"], it["start"] if it["start"] is not None else t_start,
                         it["end"] if it["end"] is not None else t_end) for it in items], base, preset=preset)
    return {"id": ids[0], "ids": ids, "batch": True}


def _fb(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "on", "yes")


def build_options(f: dict, n: int, cam=None, music=None, t_start=None, t_end=None) -> Options:
    """Web form fields (also what presets store) -> Options. Unknown / bad values fall back to the defaults."""
    g = lambda k, d=None: f.get(k, d) if f.get(k, d) is not None else d  # noqa: E731
    wpos, wsize = g("watermark_position", "bottom-right"), g("watermark_size", "medium")
    crop = g("crop", "auto")
    style = str(g("caption_style", "classic"))
    fx = tuple(effectsmod.parse_list(g("effects_list", "")))
    return Options(num_clips=n, min_len=float(g("min_len", 15)), max_len=float(g("max_len", 60)), facecam=cam,
                   min_score=max(0.0, min(float(g("min_score", 0.40)), 1.0)), max_clips=50,
                   music=music, music_volume=_pct(g("music_volume", 12)),
                   music_count=_count(str(g("music_count", "")), "Shorts with music"),
                   music_pick="random" if g("music_pick") == "random" else "top",
                   watermark=str(g("watermark", "")).strip()[:80] or None,
                   watermark_opacity=max(0.02, _pct(g("watermark_opacity", 25))),
                   watermark_position=wpos if wpos in ("bottom-right", "bottom-left", "top-right", "top-left",
                                                       "center", "diagonal") else "bottom-right",
                   watermark_size=wsize if wsize in ("small", "medium", "large") else "medium",
                   effects=_fb(g("effects", False)),
                   effects_count=_count(str(g("effects_count", "")), "Shorts with effects"),
                   effects_pick="random" if g("effects_pick") == "random" else "top",
                   effects_list=fx,
                   cache_dir=str(OUT / "_work"),   # shared: same video again -> no re-download / re-transcribe
                   crop=crop if crop in ("auto", "stream", "speaker", "face", "center", "blur") else "auto",
                   hook=_fb(g("hook", True)), hook_duration=max(0.8, min(float(g("hook_duration", 3.0)), 10)),
                   hook_color=g("hook_color") if g("hook_color") in ("red", "yellow", "blue", "black") else "red",
                   whisper_model=str(g("model", "small")), karaoke=_fb(g("karaoke", True)),
                   use_llm=_fb(g("use_llm", True)), start=t_start, end=t_end,
                   caption_style=style if style in CAPTION_STYLES else "classic",
                   caption_font=str(g("caption_font", "")) if g("caption_font") in FONT_CHOICES else "",
                   caption_color=str(g("caption_color", "")) if g("caption_color") in CAPTION_COLORS else "",
                   caption_position=str(g("caption_position", "")) if g("caption_position") in CAPTION_POSITIONS else "",
                   emoji=_fb(g("emoji", False)),
                   caption_mode="translate" if g("caption_mode") == "translate" else "original",
                   caption_lang=str(g("caption_lang", "")) if g("caption_lang") in ("ml", "hi") else "",
                   cut_strength=str(g("cut_strength", "off")) if g("cut_strength") in cutsmod.STRENGTHS else "off",
                   broll=_fb(g("broll", False)), broll_count=max(1, min(int(float(g("broll_count", 2) or 2)), 4)),
                   broll_credit_in_description=_fb(g("broll_credit", True)),
                   retention=_fb(g("retention", False)),
                   retention_count=_count(str(g("retention_count", "")), "Shorts with the end card"),
                   cover=_fb(g("cover", True)))


def _new_job(source: str, opt: Options, preset: str = "", batch_id: str = "", index: int = 0, total: int = 0,
             start_thread: bool = True) -> str:
    job_id = uuid.uuid4().hex[:10]
    opt = replace(opt, out=str(OUT / "web" / job_id))  # isolated per job so runs never overwrite each other
    shown = source if is_url(source) else Path(source).name
    if opt.start is not None or opt.end is not None:
        shown += f" [{fmt_timecode(opt.start or 0)} to {fmt_timecode(opt.end) if opt.end is not None else 'end'}]"
    size = ""
    if not is_url(source):
        try:
            size = f" ({Path(source).stat().st_size / (1 << 20):,.0f} MB)"
        except OSError:
            pass
    JOBS[job_id] = {"id": job_id, "source": shown, "status": "queued", "stage": "queued", "progress": 0.0,
                    "log": [f"[{_stamp()}] Job {job_id} created: {shown}{size}"
                            + (f" (preset '{preset}')" if preset else "")
                            + (f" - batch item {index} of {total}" if batch_id else "")],
                    "result": None, "error": None, "error_info": None, "updated": time.time(), "created": time.time(),
                    "batch": batch_id, "index": index, "total": total, "preset": preset, "_opt": opt, "_source": source}
    print(f"[job] {job_id} created: {shown}{size}", flush=True)
    with COND:
        ORDER.append(job_id)
    if start_thread:
        threading.Thread(target=_worker, args=(job_id, source, opt), daemon=True).start()
    return job_id


def _start_batch(entries: list[tuple], base: Options, preset: str = "", on_done=None) -> list[str]:
    """entries [(url, start, end)] -> job ids. One thread runs them strictly in order (one render at a time)."""
    bid = "b" + uuid.uuid4().hex[:7]
    ids = [_new_job(u, replace(base, start=s0, end=e0), preset=preset, batch_id=bid, index=i, total=len(entries),
                    start_thread=False) for i, (u, s0, e0) in enumerate(entries, 1)]

    def run():
        for jid in ids:
            j = JOBS[jid]
            if j.get("cancel") or j["status"] == "cancelled":
                _mark_cancelled(j, "Cancelled while waiting (removed from the queue)")
                _release(jid)
                continue
            _worker(jid, j["_source"], j["_opt"])
            if on_done:
                try:
                    on_done(JOBS[jid])
                except Exception as e:   # noqa: BLE001
                    JOBS[jid]["log"].append(f"[{_stamp()}] after-job step failed: {e}")
    threading.Thread(target=run, daemon=True).start()
    return ids


def _job_view(j: dict, full: bool = False) -> dict:
    v = {k: val for k, val in j.items() if not k.startswith("_")}
    v["idle"] = round(time.time() - j.get("updated", time.time())) if j.get("status") == "running" else 0
    if not full:
        v.pop("result", None)
        v["log"] = j["log"][-1:]
        v["clips"] = len((j.get("result") or {}).get("clips") or [])
    else:
        v["log"] = j["log"][-60:]
    return v


@app.get("/api/jobs")
def list_jobs():
    """Job queue (newest first): every single job and batch item with its own progress."""
    return {"jobs": [_job_view(j) for j in sorted(JOBS.values(), key=lambda j: (-j.get("created", 0), j.get("index", 0)))],
            "running": RUNNING.get("id")}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "unknown job")
    return _job_view(JOBS[job_id], full=True)


@app.get("/api/clipboard")
def clipboard():
    """Our page never calls this. Some browser extensions / download helpers probe it; answer
    'No Content' instead of filling the log with 404s."""
    return Response(status_code=204)


@app.get("/api/info")
def info(request: Request):
    p = llm.pick_provider()
    return {"llm": f"{p['name']} ({p['model']})" if p else None, "local": _is_local(request),
            "translate": bool(p), "translate_msg": None if p else translatemod.NO_KEY,
            "broll_source": brollmod.available(), "broll_sources": brollmod.sources(),
            "effects": [{"id": e, "label": effectsmod.LABELS.get(e, e)} for e in effectsmod.ALL_EFFECTS],
            "classic_effects": effectsmod.CLASSIC}


LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


def _settings_guard(request: Request, write: bool = False):
    """API keys can only be viewed/changed from the PC running the app (not phones on the Wi-Fi),
    unless ALLOW_REMOTE_SETTINGS=1. Writes must be same-origin JSON (blocks cross-site form posts)."""
    host = request.client.host if request.client else ""
    if host not in LOCAL_HOSTS and os.environ.get("ALLOW_REMOTE_SETTINGS") != "1":
        raise HTTPException(403, "Settings can only be changed on the computer running Shorts Creator "
                                 "(open http://localhost:8000 there). Set ALLOW_REMOTE_SETTINGS=1 to allow other devices.")
    if write:
        if "application/json" not in request.headers.get("content-type", ""):
            raise HTTPException(415, "Send JSON.")
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
            raise HTTPException(403, "Cross-site request blocked.")


@app.get("/api/settings")
def get_settings(request: Request):
    _settings_guard(request)
    return {"keys": settingsmod.status(), "env_file": settingsmod.env_path().name}


@app.post("/api/settings")
def save_settings(request: Request, body: dict = Body(...)):
    """body: {"keys": {"GROQ_API_KEY": "gsk_...", "GEMINI_API_KEY": null}}  (null = remove, absent = keep)"""
    _settings_guard(request, write=True)
    keys = body.get("keys") or {}
    if not isinstance(keys, dict):
        raise HTTPException(400, "keys must be an object")
    updates = {k: (None if v is None else str(v)) for k, v in keys.items() if v is None or str(v).strip()}
    try:
        st = settingsmod.save(updates)
    except ValueError as e:
        raise HTTPException(400, str(e))
    print(f"[settings] updated {', '.join(sorted(updates)) or 'nothing'} in {settingsmod.env_path().name}", flush=True)
    p = llm.pick_provider()
    return {"keys": st, "llm": f"{p['name']} ({p['model']})" if p else None}


@app.post("/api/settings/test")
def test_settings_key(request: Request, body: dict = Body(...)):
    """body: {"name": "GROQ_API_KEY", "value": "<optional unsaved key>"} -> {"ok": bool, "message": str}"""
    _settings_guard(request, write=True)
    try:
        return settingsmod.test_key(str(body.get("name", "")), (body.get("value") or "").strip() or None)
    except ValueError as e:
        return {"ok": False, "message": str(e)}


# ====================================================================== YouTube posting & scheduling
from shorts_creator import metadata as metamod  # noqa: E402
from shorts_creator import youtube as yt  # noqa: E402
from shorts_creator.ytqueue import UploadQueue, estimate_late, worker_loop  # noqa: E402

YTQ = UploadQueue()
_YT_STOP = threading.Event()
YT_CONNECT = {"state": "idle", "message": ""}
_YT_WORKER: dict = {}


def start_youtube_worker():
    if _YT_WORKER.get("t") and _YT_WORKER["t"].is_alive():
        return
    t = threading.Thread(target=worker_loop, args=(YTQ, _YT_STOP), kwargs={"log": lambda m: print(m, flush=True)},
                         daemon=True, name="youtube-uploads")
    t.start()
    _YT_WORKER["t"] = t


def _yt_startup():
    if os.environ.get("SHORTS_NO_YT_WORKER") != "1":
        start_youtube_worker()


app.router.on_startup.append(_yt_startup)   # upload worker starts with the server (and resumes the saved queue)


def _same_origin_json(request: Request):
    """Writes must be same-origin JSON (blocks cross-site form posts from other web pages). DELETE is never a
    'simple' cross-site request (browsers preflight it), so it needs no body."""
    if request.method != "DELETE" and "application/json" not in request.headers.get("content-type", ""):
        raise HTTPException(415, "Send JSON.")
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(403, "Cross-site request blocked.")


def _clip_path(rel: str) -> Path:
    rel = str(rel or "").strip().lstrip("/")
    if rel.startswith("files/"):
        from urllib.parse import unquote
        rel = unquote(rel[6:])
    try:
        p = (OUT / rel).resolve()
        p.relative_to(OUT)
    except (ValueError, OSError):
        raise HTTPException(400, "Bad clip path.")
    if p.suffix.lower() != ".mp4" or not p.is_file():
        raise HTTPException(404, "That short was not found (moved or deleted?).")
    return p


def _rel(p) -> str:
    return Path(p).resolve().relative_to(OUT).as_posix()


def _clip_context(mp4: Path) -> tuple[dict, dict]:
    """(clip dict from clips.json, source info) for a short; falls back to minimal info."""
    cj = mp4.parent / "clips.json"
    clip, source = {"name": mp4.stem, "title": mp4.stem, "text": ""}, {}
    try:
        data = json.loads(cj.read_text(encoding="utf-8"))
        source = data.get("source_info") or {"title": data.get("title", ""),
                                             "url": data.get("source", "") if is_url(data.get("source", "")) else ""}
        for c in data.get("clips", []):
            if c.get("name") == mp4.stem or Path(c.get("file", "")).name == mp4.name:
                clip = c
                break
    except (OSError, ValueError):
        pass
    return clip, source


def _meta_for(mp4: Path) -> dict:
    m = metamod.load(mp4)
    if m is None:       # shorts made before this feature: write local metadata once (no AI call here)
        clip, source = _clip_context(mp4)
        m = metamod.save(mp4, metamod.heuristic(clip, source))
    return m


def _queue_view(it: dict) -> dict:
    v = {k: it.get(k) for k in ("id", "rel", "title", "privacy", "status", "error", "note", "url", "video_id",
                                "publish_at", "attempts", "progress")}
    v["file_name"] = Path(it["file"]).name
    v["publish_local"] = yt.fmt_local(it["publish_at"]) if it.get("publish_at") else ""
    return v


def _queue_by_file() -> dict:
    out = {}
    for it in YTQ.items():
        if it["status"] != "cancelled":
            out[it["file"]] = _queue_view(it)
    return out


@app.get("/api/youtube/status")
def youtube_status(request: Request):
    st = yt.status()
    return {**st, "local": _is_local(request), "connect": dict(YT_CONNECT), "quota": YTQ.quota_info(),
            "tz": yt.tz_label()}


@app.post("/api/youtube/connect")
def youtube_connect(request: Request):
    """Runs the Google sign-in on the PC (opens its browser). Localhost-only, like the key settings."""
    _settings_guard(request, write=True)
    if not yt.libs_available():
        raise HTTPException(400, "Google libraries missing: run setup.bat again (it installs them).")
    if not yt.find_client_secret():
        raise HTTPException(400, "client_secret.json not found. Put it next to start.bat (see README: YouTube posting), "
                                 "then press Connect again.")
    if YT_CONNECT["state"] == "waiting":
        return dict(YT_CONNECT)
    YT_CONNECT.update(state="waiting", message="Finish the Google sign-in in the browser window that opened on this PC.")

    def run():
        try:
            ch = yt.connect(log=lambda m: print(m, flush=True))
            YT_CONNECT.update(state="connected", message=f"Connected: {ch.get('title')}")
            YTQ.wake.set()
        except Exception as e:      # noqa: BLE001
            msg = str(e) if isinstance(e, (FileNotFoundError, TimeoutError, yt.BadClientSecret)) else type(e).__name__
            if "access_denied" in str(e) or "denied" in str(e).lower():
                msg = ("Google said access denied. In Google Cloud > OAuth consent screen > Audience, add your Gmail "
                       "as a Test user, then try again.")
            YT_CONNECT.update(state="error", message=f"Could not connect: {msg}")
            print(f"[youtube] connect failed: {type(e).__name__}", flush=True)
    threading.Thread(target=run, daemon=True).start()
    return dict(YT_CONNECT)


@app.post("/api/youtube/disconnect")
def youtube_disconnect(request: Request):
    _settings_guard(request, write=True)
    had = yt.disconnect()
    YT_CONNECT.update(state="idle", message="Disconnected." if had else "")
    print("[youtube] disconnected", flush=True)
    return yt.status()


@app.get("/api/library")
def library(limit: int = 300):
    """All shorts in the output folder (every job), newest first, with their metadata and queue status."""
    qmap = _queue_by_file()
    groups = []
    for cj in OUT.rglob("clips.json"):
        if any(part.startswith("_") for part in cj.relative_to(OUT).parts[:-1]):
            continue
        try:
            data = json.loads(cj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        clips = []
        for c in data.get("clips", []):
            f = cj.parent / Path(c.get("file", "")).name
            if not f.is_file():
                continue
            try:
                m = _meta_for(f)
            except OSError:
                continue
            rel = _rel(f)
            cov = f.with_name(f.stem + "_cover.jpg")
            clips.append({"path": rel, "url": "/files/" + quote(rel), "name": f.stem, "meta": m,
                          "duration": c.get("duration"), "queue": qmap.get(str(f.resolve())),
                          "virality": c.get("virality", m.get("virality")),
                          "virality_reason": c.get("virality_reason", m.get("virality_reason", "")),
                          "cover_url": "/files/" + quote(_rel(cov)) if cov.is_file() else None})
        clips.sort(key=lambda c: -(c["virality"] if c["virality"] is not None else -1))   # best first
        if clips:
            groups.append({"title": data.get("title") or cj.parent.name, "dir": _rel(cj.parent),
                           "mtime": cj.stat().st_mtime, "clips": clips})
    groups.sort(key=lambda g: -g["mtime"])
    out, n = [], 0
    for g in groups:
        if n >= limit:
            break
        g["clips"] = g["clips"][:max(0, limit - n)]
        n += len(g["clips"])
        out.append(g)
    return {"groups": out, "count": n}


@app.get("/api/meta")
def get_meta(path: str):
    return _meta_for(_clip_path(path))


@app.post("/api/meta")
def save_meta(request: Request, body: dict = Body(...)):
    _same_origin_json(request)
    mp4 = _clip_path(body.get("path"))
    old = _meta_for(mp4)
    title = str(body.get("title", old["title"])).strip()
    if not title:
        raise HTTPException(400, "Title can't be empty.")
    if len(title) > 100:
        raise HTTPException(400, f"Title is {len(title)} characters; YouTube allows 100.")
    m = {**old, "title": title, "description": str(body.get("description", old["description"])),
         "hashtags": metamod.parse_hashtags(body.get("hashtags", old["hashtags"])), "edited": True}
    return metamod.save(mp4, m)


@app.post("/api/meta/regenerate")
def regenerate_meta(request: Request, body: dict = Body(...)):
    _same_origin_json(request)
    mp4 = _clip_path(body.get("path"))
    clip, source = _clip_context(mp4)
    llm.new_run()
    logs = []
    m = metamod.generate([clip], source, use_llm=True, log=logs.append)[0]
    old = metamod.load(mp4) or {}
    for k in ("virality", "virality_reason"):
        if k in old:
            m[k] = old[k]
    if clip.get("broll_credits") and "B-roll credits" in (old.get("description") or ""):
        m["description"] = (m["description"] + "\n\nB-roll credits:\n" + "\n".join(clip["broll_credits"]))[:4500]
    return metamod.save(mp4, m)


def _add_post(path: str, privacy: str, when: str | None) -> dict:
    mp4 = _clip_path(path)
    meta = _meta_for(mp4)
    publish_at = None
    if when:
        try:
            dt = yt.parse_local(when)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if dt < yt.now_utc() + yt_timedelta(minutes=15):
            raise HTTPException(400, "Pick a publish time at least 15 minutes from now.")
        publish_at = yt.format_publish_at(dt)
    return _queue_view(YTQ.add(str(mp4), rel=_rel(mp4), privacy=privacy, publish_at=publish_at, title=meta["title"]))


def yt_timedelta(**kw):
    from datetime import timedelta
    return timedelta(**kw)


@app.post("/api/youtube/post")
def youtube_post(request: Request, body: dict = Body(...)):
    """body {path, privacy: public|unlisted|private, publish_at: 'YYYY-MM-DDTHH:MM' local or null (= now)}"""
    _same_origin_json(request)
    it = _add_post(body.get("path"), str(body.get("privacy") or "public"), (body.get("publish_at") or "").strip() or None)
    st = yt.status()
    return {"item": it, "connected": st["connected"], "quota": YTQ.quota_info()}


@app.post("/api/youtube/schedule-bulk")
def youtube_schedule_bulk(request: Request, body: dict = Body(...)):
    """body {paths: [...], per_day: 3, times: '09:00,14:00,19:00', start_date: 'YYYY-MM-DD', days: 14}"""
    _same_origin_json(request)
    paths = [p for p in body.get("paths") or [] if p]
    if not paths:
        raise HTTPException(400, "Select at least one short.")
    files = [_clip_path(p) for p in paths]
    if body.get("best_first"):   # highest virality score gets the earliest slot
        files.sort(key=lambda f: -(_meta_for(f).get("virality") or 0))
    try:
        slots = yt.assign_slots(len(files), int(body.get("per_day") or 1), body.get("times") or "",
                                str(body.get("start_date") or ""), int(body.get("days") or 1),
                                taken=YTQ.taken_slots())
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    late = estimate_late(YTQ, slots)
    out = []
    for f, s in zip(files, slots):
        out.append(_queue_view(YTQ.add(str(f), rel=_rel(f), publish_at=yt.format_publish_at(s),
                                       title=_meta_for(f)["title"])))
    msg = f"Scheduled {len(out)} short(s) from {yt.fmt_local(slots[0])} to {yt.fmt_local(slots[-1])}."
    if late:
        msg += (f" Note: about {late} of them may not upload before their time because of the {YTQ.cap}/day upload "
                "limit; they will be moved to the next free day automatically (or request more quota).")
    return {"items": out, "message": msg, "late": late, "quota": YTQ.quota_info()}


@app.get("/api/youtube/queue")
def youtube_queue():
    items = sorted(YTQ.items(), key=lambda i: -i["created"])
    return {"items": [_queue_view(i) for i in items], "quota": YTQ.quota_info(), "connected": yt.status()["connected"]}


@app.post("/api/youtube/queue/{item_id}/{action}")
def youtube_queue_action(item_id: str, action: str, request: Request):
    _same_origin_json(request)
    try:
        if action == "cancel":
            it = YTQ.cancel(item_id)
        elif action == "retry":
            it = YTQ.retry(item_id)
        else:
            raise HTTPException(404, "Unknown action.")
    except KeyError:
        raise HTTPException(404, "Queue item not found.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _queue_view(it)


@app.post("/api/youtube/queue-clear")
def youtube_queue_clear(request: Request):
    _same_origin_json(request)
    YTQ.clear_finished()
    return {"ok": True}


# ====================================================================== presets
def _preset_err(e):
    if isinstance(e, KeyError):
        raise HTTPException(404, "No preset with that name.")
    raise HTTPException(400, str(e))


@app.get("/api/presets")
def get_presets():
    return {"presets": presetsmod.list_presets()}


@app.post("/api/presets")
def save_preset(request: Request, body: dict = Body(...)):
    """body {name, settings: {form field: value}, overwrite: true}"""
    _same_origin_json(request)
    try:
        pre = presetsmod.save(str(body.get("name", "")), body.get("settings") or {}, overwrite=bool(body.get("overwrite", True)))
    except (KeyError, ValueError) as e:
        _preset_err(e)
    return {"presets": pre}


@app.put("/api/presets")
def rename_preset(request: Request, body: dict = Body(...)):
    """body {old, new}"""
    _same_origin_json(request)
    try:
        pre = presetsmod.rename(str(body.get("old", "")), str(body.get("new", "")))
    except (KeyError, ValueError) as e:
        _preset_err(e)
    return {"presets": pre}


@app.delete("/api/presets")
def delete_preset(request: Request, name: str):
    _same_origin_json(request)
    try:
        pre = presetsmod.delete(name)
    except (KeyError, ValueError) as e:
        _preset_err(e)
    return {"presets": pre}


# ====================================================================== Find videos (channels, CC search, watcher)
@app.get("/api/channels")
def get_channels():
    return chmod.load()


@app.post("/api/channels")
def add_channel(request: Request, body: dict = Body(...)):
    _same_origin_json(request)
    try:
        return chmod.add(str(body.get("url", "")), str(body.get("name", "")), str(body.get("note", "")),
                         str(body.get("source", "")))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/channels")
def remove_channel(request: Request, url: str):
    _same_origin_json(request)
    return chmod.remove(url)


@app.post("/api/channels/reset")
def reset_channels(request: Request):
    _same_origin_json(request)
    chmod.reset_to_default()
    return chmod.load()


def _yt_err(e: Exception):
    msg = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
    raise HTTPException(502, f"Couldn't read YouTube right now: {msg}. Try again in a minute "
                             "(add cookies.txt if YouTube asks to confirm you're not a bot).")


@app.get("/api/channels/videos")
def channel_videos(url: str, limit: int = 30, refresh: bool = False):
    """Latest uploads + 'currently viral' (most views per hour, last 14 days) for one channel."""
    try:
        d = chmod.channel_videos(url, limit=max(5, min(limit, 60)), use_cache=not refresh)
    except Exception as e:  # noqa: BLE001
        _yt_err(e)
    return {"channel": d["channel"], "latest": d["latest"][:12], "viral": d["viral"][:8]}


@app.get("/api/cc_search")
def cc_search(q: str, limit: int = 20):
    """Creative Commons search. Uses the YouTube Data API when connected, else yt-dlp."""
    if not q.strip():
        raise HTTPException(400, "Type something to search for.")
    try:
        vids = chmod.cc_search(q.strip()[:120], limit=max(5, min(limit, 40)), api=_cc_api())
    except Exception as e:  # noqa: BLE001
        _yt_err(e)
    return {"videos": vids}


def _cc_api():
    """YouTube Data API search when the user connected YouTube (no extra quota for the upload queue: 100 units)."""
    try:
        if not yt.status().get("connected"):
            return None
        svc = yt.build_service()
    except Exception:  # noqa: BLE001
        return None

    def search(q, limit):
        r = svc.search().list(q=q, part="snippet", type="video", videoLicense="creativeCommon",
                              maxResults=min(limit, 25), order="relevance").execute()
        return [{"id": it["id"]["videoId"], "title": it["snippet"]["title"],
                 "url": f"https://www.youtube.com/watch?v={it['id']['videoId']}",
                 "channel": it["snippet"].get("channelTitle", ""),
                 "thumbnail": ((it["snippet"].get("thumbnails") or {}).get("medium") or {}).get("url", ""),
                 "published": it["snippet"].get("publishedAt", "")} for it in r.get("items", [])]
    return search


@app.get("/api/watch")
def get_watch():
    st = chmod.load_state()
    return {"watch": st["watch"], "new": st.get("new", []), "last_check": st.get("last_check")}


@app.post("/api/watch")
def set_watch(request: Request, body: dict = Body(...)):
    """body {enabled, hours, mode: review|autoclip, channels: [url...], preset, privacy}"""
    _same_origin_json(request)
    try:
        w = chmod.set_watch(**{k: body[k] for k in ("enabled", "hours", "mode", "channels", "preset", "privacy")
                               if k in body})
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"watch": w}


@app.post("/api/watch/check")
def watch_check_now(request: Request):
    _same_origin_json(request)
    try:
        new = _watch_once(force=True)
    except Exception as e:  # noqa: BLE001
        _yt_err(e)
    return {"found": len(new), **get_watch()}


@app.post("/api/watch/dismiss")
def watch_dismiss(request: Request, body: dict = Body(...)):
    _same_origin_json(request)
    chmod.dismiss_new(body.get("ids"))
    return get_watch()


def _watch_once(force: bool = False) -> list[dict]:
    st = chmod.load_state()
    if not force and not chmod.due(st):
        return []
    new = chmod.check_new()
    w = chmod.load_state()["watch"]
    if new and w.get("mode") == "autoclip":
        try:
            settings = presetsmod.get(w["preset"]) if w.get("preset") else {}
        except KeyError:
            settings = {}
        n_raw = str(settings.get("num_clips", "3")).lower()
        n = 0 if n_raw in ("all", "0", "") else max(1, min(int(float(n_raw)), 20))
        base = build_options(settings, n)
        privacy = w.get("privacy") or "private"

        def queue_clips(job):
            for c in ((job.get("result") or {}).get("clips") or []):
                _add_post(_rel(Path(c["file"])), privacy, None)
            if job.get("result"):
                job["log"].append(f"[{_stamp()}] Watch mode: added {len(job['result']['clips'])} short(s) to the "
                                  f"YouTube queue as {privacy}")
        _start_batch([(v["url"], None, None) for v in new], base, preset=w.get("preset") or "", on_done=queue_clips)
        chmod.dismiss_new([v["id"] for v in new])
    return new


def _watch_loop():
    while True:
        time.sleep(60)
        try:
            _watch_once()
        except Exception as e:  # noqa: BLE001 - never kill the thread; next check retries
            print(f"[watch] check failed: {type(e).__name__}: {str(e)[:200]}", flush=True)


def _watch_startup():
    if os.environ.get("SHORTS_NO_WATCH") != "1":
        threading.Thread(target=_watch_loop, daemon=True).start()


app.router.on_startup.append(_watch_startup)


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0e0f13"><title>Shorts Clip Creator</title>
<style>
:root{--bg:#0e0f13;--card:#171922;--fg:#e9ecf1;--mut:#8a90a2;--acc:#ffd400;--line:#2a2e3b;--err:#ff6b6b}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:1100px;margin:0 auto;padding:24px 16px calc(24px + env(safe-area-inset-bottom))}
h1{margin:0 0 4px;font-size:26px}h1 span{color:var(--acc)}.sub{color:var(--mut);margin:0 0 18px;font-size:14px}
.card{background:var(--card);border-radius:14px;padding:16px;margin-bottom:16px}
label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--mut)}
input,select,button{font:inherit;font-size:16px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px;width:100%;min-height:46px}
input[type=file]{padding:9px}.or{color:var(--mut);font-size:13px;text-align:center;margin:10px 0}
.opts{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:10px;margin-top:12px}
details.more summary{cursor:pointer;color:var(--mut);font-size:14px;margin-top:12px;padding:6px 0}
button{background:var(--acc);color:#111;font-weight:700;border:0;cursor:pointer;margin-top:14px;font-size:17px}
button:disabled{opacity:.5}.bar{height:10px;background:var(--line);border-radius:9px;overflow:hidden;margin:14px 0 6px}
.bar>div{height:100%;width:0;background:var(--acc);transition:width .4s}#stage{font-size:14px}
pre{background:#0b0c10;border-radius:9px;padding:10px;max-height:160px;overflow:auto;font-size:12px;color:var(--mut);white-space:pre-wrap;word-break:break-word}
.errbox{border:1px solid var(--err);background:#2a1416;border-radius:12px;padding:14px;margin-top:12px}
.row{display:flex;gap:8px;align-items:center;justify-content:space-between}.row input{flex:1;min-width:0}
button.sm{width:auto;margin:0;padding:8px 12px;font-size:14px;background:#2a2f3a;color:var(--fg,#eee)}
.picker{border:1px solid #333;border-radius:10px;max-height:300px;overflow:auto;margin-top:8px;font-size:14px}
.picker div{padding:8px 10px;border-bottom:1px solid #222;cursor:pointer;word-break:break-all}.picker div:hover{background:#222}
.picker .cur{color:var(--mut);cursor:default;font-size:12px}
.errbox b{color:var(--err);display:block;margin-bottom:6px}.errbox ul{margin:6px 0 0;padding-left:20px;font-size:14px}
.check{flex-direction:row;align-items:center;gap:10px;font-size:15px;color:var(--fg);min-height:46px}
.check input{width:24px;height:24px;min-height:0;accent-color:var(--acc)}
input[type=range]{padding:0;min-height:36px;accent-color:var(--acc)}.rv{color:var(--fg)}
.badges{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.badge{font-size:12px;padding:3px 9px;border-radius:99px;background:#2a2e3b;color:var(--fg)}
.badge.m{background:#1f3b2c;color:#7dffb0}.badge.e{background:#3b2f12;color:var(--acc)}.badge.w{background:#23283a;color:#9fb4ff}
.krow{border-top:1px solid var(--line);padding:12px 0}.krow:first-child{border-top:0}.kst{font-size:13px;color:var(--mut)}.kst.on{color:#7dffb0}
.kbtns{display:flex;gap:8px;flex-wrap:wrap}.kbtns button{width:auto;flex:1;min-width:90px;margin-top:8px;font-size:15px;min-height:42px}
.kbtns .ghost{background:var(--bg);color:var(--fg);border:1px solid var(--line)}.kmsg{font-size:13px;margin-top:6px;word-break:break-word}.kmsg.ok{color:#7dffb0}.kmsg.bad{color:var(--err)}
.sec{color:var(--fg);font-size:14px;font-weight:600;margin:14px 0 0}
.errbox li{margin:4px 0;word-break:break-word}.errbox details{margin-top:8px;font-size:12px;color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px}
.clip{background:var(--card);border-radius:14px;padding:10px}.clip video{width:100%;aspect-ratio:9/16;border-radius:10px;background:#000;display:block}
.clip h3{font-size:15px;margin:8px 0 2px}.clip p{margin:0 0 8px;font-size:12px;color:var(--mut)}
.clip a{display:block;text-align:center;background:var(--acc);color:#111;font-weight:700;text-decoration:none;border-radius:10px;padding:11px}
@media (max-width:520px){h1{font-size:22px}.grid{grid-template-columns:1fr 1fr;gap:10px}.clip{padding:6px}.clip h3{font-size:13px}.clip p{display:none}.clip a{padding:9px;font-size:14px}}
</style></head><body><main>
<h1>Shorts <span>Clip</span> Creator</h1>
<p class="sub">Paste a video link or upload a video. It finds the best moments and makes 9:16 shorts with captions. <span id="llm"></span></p>
<div class="card"><form id="f">
<label>Video link<input id="url" name="url" type="url" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="https://youtu.be/..."></label>
<div class="or">or</div>
<label>Upload a video from this device<input id="file" type="file" name="file" accept="video/*,.mkv,.mov,.m4v,.webm,.avi"></label>
<div id="localbox" style="display:none"><div class="or">or</div>
<label>File on this PC (no upload, best for big files)<span class="row"><input id="lpath" name="local_path" type="text" autocomplete="off" spellcheck="false" placeholder="C:\\Users\\you\\Videos\\stream.mp4"><button type="button" class="sm" id="browse">Browse</button></span></label>
<div id="picker" class="picker" style="display:none"></div></div>
<div class="sec">Only use part of the video <span style="color:var(--mut);font-weight:400">(optional)</span></div>
<div class="opts" style="margin-top:6px">
<label>Start time<input id="tstart" name="start_time" type="text" inputmode="numeric" autocomplete="off" placeholder="0:00 (beginning)"></label>
<label>End time<input id="tend" name="end_time" type="text" inputmode="numeric" autocomplete="off" placeholder="end of video"></label>
</div>
<p class="sub" style="margin:4px 0 0;font-size:12px">HH:MM:SS, MM:SS or seconds, e.g. 1:05:30, 12:40 or 95. Leave blank for the whole video.</p>
<div class="opts">
<label>Number of shorts<select name="num_clips"><option>1</option><option>2</option><option selected>3</option><option>5</option><option>8</option><option>10</option><option value="all">All good moments</option></select></label>
<label>Framing<select name="crop"><option value="auto" selected>Auto</option><option value="stream">Stream (facecam + gameplay)</option><option value="speaker">Follow speaker</option><option value="face">Biggest face</option><option value="center">Center</option><option value="blur">Full frame + blur</option></select></label>
</div>
<details class="more"><summary>More options</summary><div class="opts">
<label>Min seconds<input name="min_len" type="number" inputmode="numeric" value="15"></label>
<label>Max seconds<input name="max_len" type="number" inputmode="numeric" value="60"></label>
<label>Hook title<select name="hook"><option value="true">On</option><option value="false">Off</option></select></label>
<label>Hook seconds<input name="hook_duration" type="number" inputmode="decimal" value="3" min="1" max="10" step="0.5"></label>
<label>Hook color<select name="hook_color"><option>red</option><option>yellow</option><option>blue</option><option>black</option></select></label>
<label>Captions<select name="karaoke"><option value="true">Word highlight</option><option value="false">Plain</option></select></label>
<label>Min quality (All mode)<input name="min_score" type="number" inputmode="decimal" value="0.4" min="0" max="1" step="0.05"></label>
<label>Facecam x,y,w,h (optional)<input name="facecam" type="text" autocomplete="off" placeholder="auto-detect"></label>
<label>Speech model<select name="model"><option>tiny</option><option>base</option><option selected>small</option><option>medium</option></select></label>
</div></details>
<details class="more" id="extras"><summary>Music, watermark &amp; effects</summary>
<div class="sec">Background music</div>
<p class="sub" style="margin:4px 0 0">Use royalty-free or licensed music to avoid copyright claims. The best part of the track is used, mixed quietly under the speech.</p>
<div class="opts">
<label>Music file<input id="music_file" type="file" name="music_file" accept="audio/*,.mp3,.wav,.m4a,.ogg,.flac"></label>
<label class="localonly" style="display:none">or music file on this PC<input id="mpath" name="music_path" type="text" autocomplete="off" spellcheck="false" placeholder="D:\\Music\\track.mp3"></label>
<label>or music link<input name="music_url" type="url" inputmode="url" autocomplete="off" autocapitalize="off" placeholder="https://youtu.be/..."></label>
<label>Music volume <span class="rv" id="mvv">12%</span><input name="music_volume" type="range" min="0" max="100" value="12" oninput="mvv.textContent=this.value+'%'"></label>
<label>Shorts with music<input name="music_count" type="text" inputmode="numeric" placeholder="all"></label>
<label>Which shorts<select name="music_pick"><option value="top">Best first</option><option value="random">Random</option></select></label>
</div>
<div class="sec">Watermark</div>
<div class="opts">
<label>Watermark text<input name="watermark" type="text" maxlength="80" autocomplete="off" placeholder="@yourchannel"></label>
<label>Opacity <span class="rv" id="wov">25%</span><input name="watermark_opacity" type="range" min="5" max="80" value="25" oninput="wov.textContent=this.value+'%'"></label>
<label>Position<select name="watermark_position"><option value="bottom-right">Bottom right</option><option value="bottom-left">Bottom left</option><option value="top-right">Top right</option><option value="top-left">Top left</option><option value="center">Center</option><option value="diagonal">Diagonal tiled</option></select></label>
<label>Size<select name="watermark_size"><option value="small">Small</option><option value="medium" selected>Medium</option><option value="large">Large</option></select></label>
</div>
<div class="sec">Video effects</div>
<div class="opts">
<label class="check"><input type="checkbox" name="effects" value="true" id="fx" onchange="fxc.disabled=!this.checked">Apply video effects</label>
<label>Shorts with effects<input id="fxc" name="effects_count" type="text" inputmode="numeric" placeholder="all" disabled></label>
</div>
<p class="sub" style="margin:6px 0 0">Effects are only added when the box is ticked: slow zoom, punch-ins on loud or emphatic moments, a quick flash in, and a light colour grade.</p>
</details>
<button id="go" type="button">Create shorts</button></form>
<div id="st" style="display:none"><div class="bar"><div id="pb"></div></div><div class="row"><div id="stage"></div><button type="button" class="sm" id="cancel" style="display:none">Cancel</button></div><div id="err"></div>
<details style="margin-top:8px"><summary style="color:var(--mut);font-size:13px">Log</summary><pre id="log"></pre></details></div></div>
<div class="grid" id="clips"></div>
<details class="card" id="settings"><summary style="cursor:pointer;font-weight:600">⚙️ Settings: AI keys</summary>
<p class="sub" style="margin:8px 0">Free keys make clip picking and titles smarter (Groq or Gemini are free). Easiest: put them in <code>keys.txt</code> next to start.bat (see keys.example.txt); it is loaded every start. You can also paste a key here: it is saved to <code>.env</code> and used right away. Keys are never shown again, only the first and last 4 characters. If keys.txt has a different key, keys.txt wins on the next start.</p>
<div id="setbody">Loading…</div></details></main>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const STAGES={queued:'Starting',download:'Downloading video',audio:'Extracting audio',transcribe:'Transcribing speech',cancelled:'Cancelled',score:'Finding the best moments',render:'Rendering shorts',done:'Done'};
fetch('/api/info').then(r=>r.json()).then(d=>{$('#llm').textContent=d.llm?'AI ranking: '+d.llm+'.':'';
 if(d.local){$('#localbox').style.display='block';document.querySelectorAll('.localonly').forEach(e=>e.style.display='')}}).catch(()=>{});
const J=(u,b)=>fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(async r=>{const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||('HTTP '+r.status));return d});
function setForm(keys){$('#setbody').innerHTML=Object.entries(keys).map(([k,v])=>`<div class=krow data-k="${k}">
<label>${esc(v.label)} <span class="kst ${v.set?'on':''}">${v.set?esc(v.masked)+' set':'not set'}</span>
<input type=password autocomplete=off autocapitalize=off spellcheck=false placeholder="${v.set?'paste a new key to replace':'paste key'}"></label>
<div class=kbtns><button type=button data-a=save>Save</button><button type=button class=ghost data-a=test>Test key</button>${v.set?'<button type=button class=ghost data-a=del>Remove</button>':''}</div>
<div class=kmsg></div><div class=kst><a href="${v.get_url}" target=_blank rel=noopener style="color:var(--mut)">Get a key</a></div></div>`).join('')}
function loadSettings(){fetch('/api/settings').then(async r=>{const d=await r.json();if(!r.ok)throw new Error(d.detail||r.status);setForm(d.keys)}).catch(e=>{$('#setbody').innerHTML='<p class=kst>'+esc(e.message)+'</p>'})}
$('#settings').addEventListener('toggle',()=>{if($('#settings').open)loadSettings()});
$('#setbody').addEventListener('click',e=>{const b=e.target.closest('button[data-a]');if(!b)return;const row=b.closest('.krow'),k=row.dataset.k,inp=row.querySelector('input'),msg=row.querySelector('.kmsg'),a=b.dataset.a;
 const say=(t,ok)=>{msg.textContent=t;msg.className='kmsg '+(ok?'ok':'bad')};
 if(a==='test'){say('Testing…',true);J('/api/settings/test',{name:k,value:inp.value.trim()}).then(d=>say(d.message,d.ok)).catch(er=>say(er.message,false));return}
 if(a==='save'&&!inp.value.trim()){say('Paste a key first.',false);return}
 const keys={};keys[k]=a==='del'?null:inp.value.trim();
 J('/api/settings',{keys}).then(d=>{setForm(d.keys);$('#llm').textContent=d.llm?'AI ranking: '+d.llm+'.':'';const m=$(`.krow[data-k="${k}"] .kmsg`);if(m){m.textContent=a==='del'?'Removed.':'Saved. Active now.';m.className='kmsg ok'}}).catch(er=>say(er.message,false))});
$('#url').addEventListener('input',()=>{if($('#url').value){$('#file').value='';$('#lpath').value=''}});
$('#file').addEventListener('change',()=>{if($('#file').files.length){$('#url').value='';$('#lpath').value=''}});
$('#lpath').addEventListener('input',()=>{if($('#lpath').value){$('#url').value='';$('#file').value=''}});
function fmtB(b){return b>=1073741824?(b/1073741824).toFixed(2)+' GB':(b/1048576).toFixed(0)+' MB'}
async function browseTo(p){const pk=$('#picker');pk.style.display='block';pk.innerHTML='<div class=cur>Loading…</div>';
 try{const r=await fetch('/api/browse?path='+encodeURIComponent(p||''));const d=await r.json();if(!r.ok)throw new Error(d.detail||r.status);
  let h='<div class=cur>'+esc(d.path||'Choose a folder')+'</div>';if(d.parent!==null)h+=`<div data-d="${esc(d.parent)}">⬆ ..</div>`;
  h+=d.dirs.map(x=>`<div data-d="${esc(x.path)}">📁 ${esc(x.name)}</div>`).join('')+d.files.map(x=>`<div data-f="${esc(x.path)}">🎬 ${esc(x.name)} <span class=cur>${fmtB(x.size)}</span></div>`).join('');
  if(d.path&&!d.dirs.length&&!d.files.length)h+='<div class=cur>No videos here</div>';pk.innerHTML=h}
 catch(e){pk.innerHTML='<div class=cur>'+esc(e.message)+'</div>'}}
$('#browse').onclick=()=>{const v=$('#lpath').value.trim();browseTo(v?v.replace(/[\\\\/][^\\\\/]*\\.[^\\\\/.]+$/,''):'')};
$('#picker').onclick=e=>{const t=e.target.closest('div');if(!t)return;if(t.dataset.d!==undefined)browseTo(t.dataset.d);
 else if(t.dataset.f){$('#lpath').value=t.dataset.f;$('#url').value='';$('#file').value='';$('#picker').style.display='none'}};
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function putChunk(id,off,blob,onp){return new Promise((res,rej)=>{const x=new XMLHttpRequest();
 x.open('PUT','/api/uploads/'+id+'?offset='+off);x.setRequestHeader('Content-Type','application/octet-stream');
 x.upload.onprogress=ev=>onp(ev.loaded);x.onload=()=>{let d={};try{d=JSON.parse(x.responseText)}catch(_){}
  if(x.status===200||x.status===409)res(d);else{const e=new Error(d.detail||('Upload failed (HTTP '+x.status+')'));e.fatal=x.status>=400&&x.status<500&&x.status!==408&&x.status!==429||x.status===507;rej(e)}};
 x.onerror=()=>rej(new Error('Network error'));x.ontimeout=()=>rej(new Error('Timed out'));x.timeout=600000;x.send(blob)})}
// big files: sent in 16 MB pieces straight to disk; resumes after a drop (and when the same file is picked again)
async function upload(file,kind,label){
 const st=await J('/api/uploads',{name:file.name,size:file.size,kind,fingerprint:file.name+'|'+file.size+'|'+file.lastModified});
 let off=st.received||0;const chunk=st.chunk||16777216;const t0=performance.now(),start=off;let tries=0;
 const show=cur=>{const p=cur/file.size,sec=(performance.now()-t0)/1000,sp=(cur-start)/Math.max(sec,0.001);
  const eta=sp>0?(file.size-cur)/sp:0;$('#pb').style.width=(p*100)+'%';
  $('#stage').textContent=label+' '+(p*100).toFixed(1)+'% · '+fmtB(cur)+' / '+fmtB(file.size)+(sec>1?' · '+(sp/1048576).toFixed(1)+' MB/s · '+(eta>90?Math.round(eta/60)+' min':Math.round(eta)+' s')+' left':'')};
 if(off)$('#log').textContent+='Resuming upload at '+fmtB(off)+'\\n';
 while(off<file.size&&!st.done){show(off);
  try{const d=await putChunk(st.id,off,file.slice(off,Math.min(off+chunk,file.size)),l=>show(off+l));off=d.received;tries=0;if(d.done)break}
  catch(e){if(e.fatal||++tries>8)throw e;$('#log').textContent+='Upload hiccup ('+e.message+'), retrying…\\n';await sleep(Math.min(30000,1000*2**tries));
   try{const s2=await (await fetch('/api/uploads/'+st.id)).json();if(typeof s2.received==='number')off=s2.received}catch(_){}}}
 show(file.size);return st.id}
let JOB=null;$('#cancel').onclick=()=>{if(!JOB)return;$('#cancel').disabled=true;$('#stage').textContent='Cancelling…';fetch('/api/jobs/'+JOB+'/cancel',{method:'POST'}).finally(()=>{$('#cancel').disabled=false;if(typeof loadJobs==='function')loadJobs()})};
function showErr(info){const i=info||{message:'Something went wrong.',hints:[]};
 $('#err').innerHTML='<div class=errbox><b>'+esc(i.message)+'</b>'+(i.hints&&i.hints.length?'What to try:<ul>'+i.hints.map(h=>'<li>'+esc(h)+'</li>').join('')+'</ul>':'')+
 (i.detail?'<details><summary>Technical details</summary><pre>'+esc(i.detail)+'</pre></details>':'')+'</div>'}
// Jobs start ONLY from the Create shorts button (no submit button in the form: Enter, autofill or a
// pasted link can never start a download). The server also refuses requests without intent=create.
$('#f').onsubmit=e=>{e.preventDefault();return false};
$('#f').addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.tagName!=='TEXTAREA'&&e.target.tagName!=='BUTTON'&&e.target.type!=='submit')e.preventDefault()});
$('#go').onclick=()=>createJobs();
async function createJobs(){if($('#go').disabled)return;
 if(!$('#url').value.trim()&&!$('#file').files.length&&!$('#lpath').value.trim()){$('#st').style.display='block';showErr({message:'Paste a video link or choose a video file.',hints:[]});return}
 $('#go').disabled=true;$('#clips').innerHTML='';$('#err').innerHTML='';$('#st').style.display='block';$('#log').textContent='';$('#cancel').style.display='none';
 const fd=new FormData($('#f'));fd.delete('file');fd.delete('music_file');if(!$('#fx').checked){fd.delete('effects');fd.delete('effects_count')}
 try{if($('#file').files.length){const f=$('#file').files[0];$('#log').textContent+='Uploading '+f.name+' ('+fmtB(f.size)+')\\n';
   fd.set('upload_id',await upload(f,'video','Uploading video'));$('#log').textContent+='Upload complete\\n'}
  if($('#music_file').files.length)fd.set('music_upload_id',await upload($('#music_file').files[0],'music','Uploading music'));
  $('#stage').textContent='Starting…';
  const r=await fetch('/api/jobs',{method:'POST',body:fd});const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error((d.detail&&(typeof d.detail==='string'?d.detail:'Invalid input'))||'Request failed ('+r.status+')');
  $('#pb').style.width='0';JOB=d.id;$('#cancel').style.display='';poll(d.id)}
 catch(er){$('#go').disabled=false;$('#stage').textContent='';
  showErr({message:er.message==='Failed to fetch'||er.message==='Network error'?'Could not reach the server.':er.message,
   hints:er.message==='Failed to fetch'||er.message==='Network error'?['Check your phone is on the same network as the computer running the app.','Then reload this page.']:[]})}};
// idle warning thresholds (s): ffmpeg renders report progress themselves, so only a real stop counts
const STALL={render:180,download:90};
function jobText(j){if(j.status==='cancelled')return 'Cancelled';if(j.waiting)return j.waiting;
 let t=j.detail&&j.stage==='download'?'Downloading '+j.detail:j.detail&&j.stage==='render'?'Rendering '+j.detail:(STAGES[j.stage]||j.stage)+' ('+Math.round(j.progress*100)+'%)';
 if(j.status==='running'&&j.idle>(STALL[j.stage]||120))t+=' · no progress for '+j.idle+' s, still trying (Cancel stops it)';return t}
let misses=0;
async function poll(id){let j;try{const r=await fetch('/api/jobs/'+id);if(r.status===404){$('#go').disabled=false;$('#cancel').style.display='none';showErr({message:'This job is gone (the app was restarted).',hints:['Start it again: cached audio/transcripts make it faster.']});return}j=await r.json();misses=0}
 catch(_){if(++misses===3)$('#stage').textContent+=' · server not responding, retrying…';setTimeout(()=>poll(id),3000);return}
 $('#pb').style.width=(j.progress*100)+'%';$('#stage').textContent=jobText(j);
 $('#log').textContent=j.log.join('\\n');$('#log').scrollTop=1e9;
 if(j.status==='done'){$('#go').disabled=false;$('#cancel').style.display='none';render(j.result)}
 else if(j.status==='error'){$('#go').disabled=false;$('#cancel').style.display='none';$('#stage').textContent='Failed';showErr(j.error_info||{message:j.error})}
 else if(j.status==='cancelled'){$('#go').disabled=false;$('#cancel').style.display='none';$('#stage').textContent='Cancelled'}
 else setTimeout(()=>poll(id),1500)}
function badges(c){const b=[];if(c.music)b.push(`<span class="badge m" title="${esc(c.music.track)} from ${c.music.start}s">♪ Music ${Math.round(c.music.volume*100)}%</span>`);
if(c.effects)b.push(`<span class="badge e">✨ Effects${c.effects.punch_ins&&c.effects.punch_ins.length?' · '+c.effects.punch_ins.length+' punch-in'+(c.effects.punch_ins.length>1?'s':''):''}</span>`);
if(c.watermark)b.push(`<span class="badge w">© ${esc(c.watermark.text)}</span>`);return b.length?'<div class=badges>'+b.join('')+'</div>':''}
function render(res){$('#clips').innerHTML=res.clips.map(c=>`<div class=clip><video src="${c.url}#t=0.5" controls playsinline preload=metadata></video>
<h3>${esc(c.title)}</h3>${badges(c)}<p>${c.clip_start.toFixed(1)}s to ${c.clip_end.toFixed(1)}s, ${c.duration.toFixed(0)}s, ${esc(c.framing||'')}${c.reason?'<br>'+esc(c.reason):''}</p>
<a href="${c.url}" download>Download</a></div>`).join('');$('#clips').scrollIntoView({behavior:'smooth'})}
</script></body></html>"""


# ---------------------------------------------------------------- YouTube section of the page
YT_CSS = r"""
textarea{font:inherit;font-size:15px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px;width:100%;min-height:84px;resize:vertical}
.ythead{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between}
.ythead h2{margin:0;font-size:19px}.ytbtns{display:flex;gap:8px;flex-wrap:wrap}.ytbtns button{width:auto;margin:0;min-height:42px;font-size:15px;padding:9px 14px}
.ghost{background:var(--bg)!important;color:var(--fg)!important;border:1px solid var(--line)!important}
.ytinfo{font-size:13px;color:var(--mut);margin:8px 0}.ytinfo b{color:var(--fg)}.ytok{color:#7dffb0}.ytwarn{color:var(--acc)}
.jg{margin-top:14px}.jg>summary{cursor:pointer;font-weight:600;font-size:14px;padding:6px 0}
.yi{border:1px solid var(--line);border-radius:12px;padding:10px;margin-top:10px;display:grid;grid-template-columns:110px 1fr;gap:12px}
.yi video{width:110px;aspect-ratio:9/16;border-radius:8px;background:#000}
.yi .fields{display:flex;flex-direction:column;gap:8px;min-width:0}.yi .top{display:flex;gap:8px;align-items:center}
.yi .top input[type=checkbox]{width:22px;height:22px;min-height:0;accent-color:var(--acc);flex:none}
.yi .cnt{font-size:11px;color:var(--mut);text-align:right}.yi .acts{display:flex;flex-wrap:wrap;gap:8px}
.yi .acts button,.yi .acts select,.yi .acts input{width:auto;margin:0;min-height:40px;font-size:14px;padding:8px 10px}
.yi .acts input[type=datetime-local]{flex:1;min-width:190px}.yi .msg{font-size:13px}
.qst{font-size:13px;border-radius:8px;padding:6px 9px;background:#20232d}.qst a{color:var(--acc)}
.qst.posted,.qst.scheduled{background:#173325;color:#7dffb0}.qst.failed{background:#3a1a1c;color:#ff9b9b}.qst.uploading{background:#3b2f12;color:var(--acc)}
.qi{display:flex;gap:8px;align-items:center;justify-content:space-between;border-top:1px solid var(--line);padding:9px 0;font-size:14px}
.qi .t{min-width:0;word-break:break-word}.qi .t small{display:block;color:var(--mut)}.qi button{width:auto;margin:0;min-height:36px;padding:6px 10px;font-size:13px}
.yi.flash{outline:2px solid var(--acc)}
@media (max-width:520px){.yi{grid-template-columns:1fr}.yi video{width:100%;max-width:200px;margin:0 auto;display:block}}
"""

YT_HTML = r"""
<div class="card" id="yt"><div class="ythead"><h2>📺 Post to YouTube</h2><div class="ytbtns" id="ytbtns"></div></div>
<div class="ytinfo" id="ytinfo">Loading…</div>
<details class="more" id="bulk"><summary>Schedule selected shorts in bulk (<span id="seln">0</span> selected)</summary>
<div class="opts"><label>Posts per day<input id="bpd" type="number" inputmode="numeric" min="1" value="3"></label>
<label>Times of day<input id="btimes" type="text" value="09:00, 14:00, 19:00"></label>
<label>Start date<input id="bstart" type="date"></label>
<label>How many days<input id="bdays" type="number" inputmode="numeric" min="1" value="14"></label></div>
<button type="button" id="bgo">Schedule selected</button><div class="kmsg" id="bmsg"></div></details>
<div class="sec" style="margin-top:16px">Upload queue <button type="button" class="sm" id="qclear" style="float:right">Clear finished</button></div>
<div id="queue" class="ytinfo">Nothing queued.</div>
<div class="sec" style="margin-top:16px">Your shorts: title, description &amp; hashtags <button type="button" class="sm" id="selall" style="float:right">Select all</button></div>
<p class="ytinfo" style="margin:4px 0 0">Written automatically for every short (AI when a key is set, otherwise from the transcript). Edit anything, press Save, then Post now or Schedule. Hashtags are added at the end of the description.</p>
<div id="lib"></div></div>
"""

YT_JS = r"""
let YT={},SEL=new Set();
const jpost=(u,b)=>fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})}).then(async r=>{const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||('Error '+r.status));return d});
function pad2(n){return String(n).padStart(2,'0')}
function tomorrowAt(h){const d=new Date();d.setDate(d.getDate()+1);return `${d.getFullYear()}-${pad2(d.getMonth()+1)}-${pad2(d.getDate())}T${pad2(h)}:00`}
async function ytStatus(){try{YT=await (await fetch('/api/youtube/status')).json()}catch(_){return}
 const b=$('#ytbtns'),i=$('#ytinfo');let h='',t='';
 if(!YT.libs)t='Google libraries are missing: run <b>setup.bat</b> again.';
 else if(!YT.client_secret)t='Not set up yet: put <b>client_secret.json</b> from your Google Cloud project next to start.bat (README → YouTube posting), then press Connect on the PC.';
 if(YT.connected){t=`<span class=ytok>Connected: <b>${esc(YT.channel)}</b></span>`;if(YT.local)h='<button type=button class=ghost id=ytdis>Disconnect</button>'}
 else if(YT.libs&&YT.client_secret){if(YT.local)h='<button type=button id=ytcon>Connect YouTube</button>';else t='Not connected. Open <b>http://localhost:8000</b> on the PC and press Connect YouTube (Google sign-in happens on the PC).'}
 if(YT.connect&&YT.connect.message&&!YT.connected)t+=` <span class=${YT.connect.state==='error'?'kmsg bad':'ytwarn'}>${esc(YT.connect.message)}</span>`;
 const q=YT.quota||{};t+=`<br>Uploads today: <b>${q.used||0}/${q.cap||6}</b>${q.blocked?' <span class=ytwarn>(YouTube quota used up)</span>':''} · resets ${esc(q.resets_local||'')} · times are ${esc(YT.tz||'local')}`;
 i.innerHTML=t;b.innerHTML=h;
 if($('#ytcon'))$('#ytcon').onclick=()=>jpost('/api/youtube/connect').then(d=>{$('#ytinfo').innerHTML+=`<br><span class=ytwarn>${esc(d.message)}</span>`;pollConnect(0)}).catch(e=>alert(e.message));
 if($('#ytdis'))$('#ytdis').onclick=()=>{if(confirm('Disconnect YouTube? Queued uploads wait until you connect again.'))jpost('/api/youtube/disconnect').then(ytStatus)}}
function pollConnect(n){setTimeout(async()=>{await ytStatus();if(YT.connect&&YT.connect.state==='waiting'&&n<100)pollConnect(n+1)},3000)}
function qBadge(q){if(!q)return'';const m={pending:'⏳ Waiting to upload',uploading:'⬆️ Uploading'+(q.progress?' '+Math.round(q.progress*100)+'%':''),scheduled:'🗓️ Scheduled for '+esc(q.publish_local),posted:'✅ Posted',failed:'❌ Failed',cancelled:'Cancelled'};
 let s=m[q.status]||q.status;if(q.status==='pending'&&q.publish_local)s+=' (publishes '+esc(q.publish_local)+')';
 if(q.url&&(q.status==='posted'||q.status==='scheduled'))s+=` · <a href="${esc(q.url)}" target=_blank rel=noopener>open</a>`;
 if(q.error)s+=' · '+esc(q.error);else if(q.note)s+=' · '+esc(q.note);return `<div class="qst ${q.status}">${s}</div>`}
function yiHTML(c){const m=c.meta||{};const p=esc(c.path);
 return `<div class=yi data-path="${p}"><video src="${c.url}#t=0.5" preload=metadata controls playsinline></video><div class=fields>
<div class=top><input type=checkbox class=sel ${SEL.has(c.path)?'checked':''} title="Select for bulk scheduling"><b style="font-size:13px">${esc(c.name)}</b><span class=kst>${m.generated_by?'· '+esc(m.generated_by==='heuristic'?'auto (no AI)':'AI: '+m.generated_by):''}${m.edited?' · edited':''}</span></div>
<label>Title<input class=ft maxlength=100 value="${esc(m.title)}"></label><div class=cnt><span class=tc>${(m.title||'').length}</span>/100</div>
<label>Description<textarea class=fd>${esc(m.description)}</textarea></label>
<label>Hashtags<input class=fh value="${esc((m.hashtags||[]).join(' '))}"></label>
<div class=acts><button type=button class="ghost bsave">Save</button><button type=button class="ghost bregen">Regenerate</button></div>
<div class=acts><select class=priv><option value=public>Public</option><option value=unlisted>Unlisted</option><option value=private>Private</option></select><button type=button class=bpost>Post now</button></div>
<div class=acts><input type=datetime-local class=when value="${tomorrowAt(18)}"><button type=button class=bsched>Schedule</button></div>
<div class=msg>${qBadge(c.queue)}</div></div></div>`}
async function loadLib(){let d;try{d=await (await fetch('/api/library')).json()}catch(_){return}
 const L=$('#lib');if(!d.count){L.innerHTML='<p class=ytinfo>No shorts yet. Make some above and they appear here.</p>';return}
 L.innerHTML=d.groups.map((g,gi)=>`<details class=jg ${gi<2?'open':''}><summary>${esc(g.title)} (${g.clips.length})</summary>${g.clips.map(yiHTML).join('')}</details>`).join('');
 L.querySelectorAll('.yi').forEach(wire)}
function fields(el){return{path:el.dataset.path,title:el.querySelector('.ft').value,description:el.querySelector('.fd').value,hashtags:el.querySelector('.fh').value}}
function say(el,html,bad){el.querySelector('.msg').innerHTML=`<span class="kmsg ${bad?'bad':'ok'}">${html}</span>`}
async function saveMeta(el){return jpost('/api/meta',fields(el))}
function wire(el){const P=el.dataset.path;
 el.querySelector('.ft').oninput=e=>el.querySelector('.tc').textContent=e.target.value.length;
 el.querySelector('.sel').onchange=e=>{e.target.checked?SEL.add(P):SEL.delete(P);$('#seln').textContent=SEL.size};
 el.querySelector('.bsave').onclick=()=>saveMeta(el).then(()=>say(el,'Saved.')).catch(e=>say(el,esc(e.message),1));
 el.querySelector('.bregen').onclick=async e=>{e.target.disabled=true;say(el,'Writing new title, description and hashtags…');
  try{const m=await jpost('/api/meta/regenerate',{path:P});el.querySelector('.ft').value=m.title;el.querySelector('.tc').textContent=m.title.length;
  el.querySelector('.fd').value=m.description;el.querySelector('.fh').value=(m.hashtags||[]).join(' ');say(el,'New text written ('+(m.generated_by==='heuristic'?'no AI key: from the transcript':'AI: '+esc(m.generated_by))+'). Saved.')}
  catch(err){say(el,esc(err.message),1)}e.target.disabled=false};
 const go=async(when)=>{try{await saveMeta(el);const d=await jpost('/api/youtube/post',{path:P,privacy:el.querySelector('.priv').value,publish_at:when});
  say(el,(when?'Added to the queue, publishes '+esc(d.item.publish_local):'Added to the queue for posting now')+(d.connected?'.':'. Connect YouTube on the PC to start uploading.'));ytQueue()}catch(e){say(el,esc(e.message),1)}};
 el.querySelector('.bpost').onclick=()=>{if(confirm('Post this short on YouTube now ('+el.querySelector('.priv').value+')?'))go(null)};
 el.querySelector('.bsched').onclick=()=>{const w=el.querySelector('.when').value;if(!w)return say(el,'Pick a date and time.',1);go(w)}}
async function ytQueue(){let d;try{d=await (await fetch('/api/youtube/queue')).json()}catch(_){return}
 const Q=$('#queue');if(!d.items.length){Q.innerHTML='Nothing queued.';}
 else Q.innerHTML=d.items.map(q=>`<div class=qi><div class=t>${esc(q.title||q.file_name)}<small>${esc(q.rel||q.file_name)}</small>${qBadge(q)}</div><div>${q.status==='failed'||q.status==='cancelled'?`<button type=button class=sm data-q="${q.id}" data-a=retry>Retry</button> `:''}${q.status!=='uploading'?`<button type=button class="sm ghost" data-q="${q.id}" data-a=cancel>${q.status==='pending'||q.status==='failed'?'Cancel':'Remove'}</button>`:''}</div></div>`).join('');
 Q.querySelectorAll('button[data-q]').forEach(b=>b.onclick=()=>jpost(`/api/youtube/queue/${b.dataset.q}/${b.dataset.a}`).then(ytQueue).catch(e=>alert(e.message)));
 const by={};d.items.forEach(q=>{if(q.rel&&!(q.rel in by))by[q.rel]=q});
 document.querySelectorAll('.yi').forEach(el=>{const q=by[el.dataset.path];if(q&&!el.querySelector('.msg .kmsg'))el.querySelector('.msg').innerHTML=qBadge(q)})}
function gotoClip(url){const p=decodeURIComponent(url.replace(/^\/files\//,''));const el=document.querySelector(`.yi[data-path="${CSS.escape(p)}"]`);
 if(!el){loadLib().then(()=>gotoClip(url));return}const d=el.closest('details');if(d)d.open=true;el.scrollIntoView({behavior:'smooth',block:'center'});el.classList.add('flash');setTimeout(()=>el.classList.remove('flash'),1600)}
$('#selall').onclick=()=>{const boxes=[...document.querySelectorAll('.yi .sel')];const all=boxes.every(b=>b.checked);boxes.forEach(b=>{b.checked=!all;const p=b.closest('.yi').dataset.path;b.checked?SEL.add(p):SEL.delete(p)});$('#seln').textContent=SEL.size;if(SEL.size)$('#bulk').open=true};
$('#qclear').onclick=()=>jpost('/api/youtube/queue-clear').then(ytQueue);
(()=>{const d=new Date();d.setDate(d.getDate()+1);$('#bstart').value=`${d.getFullYear()}-${pad2(d.getMonth()+1)}-${pad2(d.getDate())}`})();
$('#bgo').onclick=async()=>{const m=$('#bmsg');if(!SEL.size){m.className='kmsg bad';m.textContent='Tick the shorts to schedule first (or Select all).';return}
 try{const d=await jpost('/api/youtube/schedule-bulk',{paths:[...SEL],per_day:+$('#bpd').value,times:$('#btimes').value,start_date:$('#bstart').value,days:+$('#bdays').value});
 m.className='kmsg '+(d.late?'':'ok');m.textContent=d.message;SEL.clear();$('#seln').textContent=0;loadLib();ytQueue()}catch(e){m.className='kmsg bad';m.textContent=e.message}};
ytStatus();ytQueue();loadLib();setInterval(()=>{if(!document.hidden){ytQueue();ytStatus()}},10000);
"""

PAGE = (PAGE.replace("</style>", YT_CSS + "</style>", 1)
            .replace('<details class="card" id="settings">', YT_HTML + '<details class="card" id="settings">', 1)
            .replace("</script></body>", YT_JS + "</script></body>", 1)
            .replace('<a href="${c.url}" download>Download</a></div>',
                     '<a href="${c.url}" download>Download</a><button type="button" class="sm" style="width:100%;margin-top:6px" '
                     'onclick="gotoClip(\'${c.url}\')">✏️ Title &amp; post</button></div>', 1)
            .replace("$('#clips').scrollIntoView({behavior:'smooth'})}", "$('#clips').scrollIntoView({behavior:'smooth'});loadLib()}", 1))

from shorts_creator.ui_features import inject as _inject_features  # noqa: E402
PAGE = _inject_features(PAGE)
from shorts_creator.ui_automate import inject as _inject_auto, register as _register_auto  # noqa: E402
PAGE = _inject_auto(PAGE)
_register_auto(app, same_origin=_same_origin_json, clip_path=_clip_path, rel=_rel, is_local=_is_local)
