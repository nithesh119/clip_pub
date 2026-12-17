"""Persistent YouTube upload queue with a daily upload cap that resets at midnight Pacific time.

State lives in youtube_queue.json (app folder; YT_QUEUE_FILE overrides). Items survive restarts: an item
that was 'uploading' when the app stopped goes back to 'pending'. The web app runs `worker_loop` in a
background thread; the CLI calls `process_all`.

Item status: pending -> uploading -> scheduled (publishAt set) | posted ; failed ; cancelled.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import metadata as metamod
from . import youtube as yt
from .utils import read_json, write_json

MAX_ATTEMPTS = 5
MIN_LEAD = timedelta(minutes=15)   # YouTube needs publishAt in the future; keep a margin for the upload itself


def queue_path() -> Path:
    return Path(os.environ.get("YT_QUEUE_FILE") or (yt.app_dir() / "youtube_queue.json"))


class UploadQueue:
    def __init__(self, path: Path | None = None, cap: int | None = None):
        self.path = Path(path) if path else queue_path()
        self._cap = cap
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.state = {"items": [], "quota": {"day": "", "count": 0, "blocked": False}}
        self.load()

    # ------------------------------------------------------------ persistence
    def load(self):
        with self.lock:
            try:
                st = read_json(self.path) if self.path.is_file() else {}
            except (OSError, ValueError):
                st = {}
            items = st.get("items") if isinstance(st.get("items"), list) else []
            for it in items:
                if it.get("status") == "uploading":     # app stopped mid-upload: resume
                    it["status"] = "pending"
                    it["note"] = "Resumed after the app restarted."
            q = st.get("quota") if isinstance(st.get("quota"), dict) else {}
            self.state = {"items": items, "quota": {"day": q.get("day", ""), "count": int(q.get("count", 0) or 0),
                                                   "blocked": bool(q.get("blocked"))}}

    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, self.state, indent=1)

    # ------------------------------------------------------------ quota
    @property
    def cap(self) -> int:
        return self._cap or yt.daily_cap()

    def _roll(self, now=None):
        day = yt.quota_day(now)
        q = self.state["quota"]
        if q.get("day") != day:
            q.update(day=day, count=0, blocked=False)

    def used_today(self, now=None) -> int:
        with self.lock:
            self._roll(now)
            return self.state["quota"]["count"]

    def remaining(self, now=None) -> int:
        with self.lock:
            self._roll(now)
            q = self.state["quota"]
            return 0 if q["blocked"] else max(0, self.cap - q["count"])

    def count_upload(self, now=None):
        with self.lock:
            self._roll(now)
            self.state["quota"]["count"] += 1

    def block_today(self, now=None):
        """quotaExceeded from YouTube: stop until the next Pacific midnight."""
        with self.lock:
            self._roll(now)
            self.state["quota"]["blocked"] = True

    def quota_info(self, now=None) -> dict:
        with self.lock:
            self._roll(now)
            q = self.state["quota"]
            reset = yt.next_quota_reset(now)
            return {"cap": self.cap, "used": q["count"], "remaining": self.remaining(now), "blocked": q["blocked"],
                    "resets_at": reset.isoformat(), "resets_local": yt.fmt_local(reset)}

    # ------------------------------------------------------------ items
    def items(self) -> list[dict]:
        with self.lock:
            return [dict(i) for i in self.state["items"]]

    def get(self, item_id: str) -> dict | None:
        with self.lock:
            return next((i for i in self.state["items"] if i["id"] == item_id), None)

    def taken_slots(self) -> list[str]:
        with self.lock:
            return [i["publish_at"] for i in self.state["items"]
                    if i.get("publish_at") and i["status"] in ("pending", "uploading", "scheduled")]

    def add(self, file: str, rel: str = "", privacy: str = "public", publish_at: str | None = None,
            title: str = "") -> dict:
        """publish_at: RFC3339 UTC string (from youtube.format_publish_at) or None for 'post now'."""
        if privacy not in ("public", "unlisted", "private"):
            privacy = "public"
        with self.lock:
            for i in self.state["items"]:    # same clip already waiting -> update instead of duplicating
                if i["file"] == str(file) and i["status"] in ("pending", "failed"):
                    i.update(privacy=privacy, publish_at=publish_at, status="pending", error="", note="",
                             attempts=0, next_try=0, title=title or i.get("title", ""))
                    self.save()
                    self.wake.set()
                    return dict(i)
            it = {"id": uuid.uuid4().hex[:10], "file": str(file), "rel": rel, "title": title,
                  "privacy": "private" if publish_at else privacy, "publish_at": publish_at,
                  "status": "pending", "attempts": 0, "next_try": 0, "error": "", "note": "",
                  "video_id": "", "url": "", "created": time.time(), "done_at": 0}
            self.state["items"].append(it)
            self.save()
        self.wake.set()
        return dict(it)

    def cancel(self, item_id: str) -> dict:
        with self.lock:
            it = self.get(item_id)
            if not it:
                raise KeyError(item_id)
            if it["status"] == "uploading":
                raise ValueError("This short is uploading right now; wait for it to finish.")
            if it["status"] in ("pending", "failed"):
                it["status"] = "cancelled"
                it["note"] = "Cancelled."
            elif it["status"] in ("cancelled", "posted", "scheduled"):
                self.state["items"].remove(it)      # clear it from the list (YouTube video is untouched)
            self.save()
            return dict(it)

    def retry(self, item_id: str) -> dict:
        with self.lock:
            it = self.get(item_id)
            if not it:
                raise KeyError(item_id)
            if it["status"] not in ("failed", "cancelled"):
                raise ValueError("Only failed or cancelled items can be retried.")
            it.update(status="pending", attempts=0, next_try=0, error="", note="Retry requested.")
            self.save()
        self.wake.set()
        return dict(it)

    def clear_finished(self):
        with self.lock:
            self.state["items"] = [i for i in self.state["items"] if i["status"] not in ("posted", "scheduled", "cancelled")]
            self.save()

    # ------------------------------------------------------------ processing
    def next_due(self, now=None):
        now_ts = (now or yt.now_utc()).timestamp()
        with self.lock:
            pend = [i for i in self.state["items"] if i["status"] == "pending" and i.get("next_try", 0) <= now_ts]
            # scheduled ones with the earliest publish time first, then post-now items in the order added
            # carried-over items (queued by an earlier run) go first, then earliest publish time
            pend.sort(key=lambda i: (0 if i.get("carried") else 1, i["publish_at"] or "0", i["created"]))
            return pend[0] if pend else None

    def fix_publish_time(self, it: dict, now=None) -> str | None:
        """Make sure a scheduled publish time is still in the future. If not, move it to the same time of
        day on the next day that is free and tell the user (returned note)."""
        if not it.get("publish_at"):
            return None
        now = now or yt.now_utc()
        pa = yt.parse_utc(it["publish_at"])
        if pa >= now + MIN_LEAD:
            return None
        taken = {yt._slot_key(s) for s in self.taken_slots() if s != it["publish_at"]}
        new = pa
        while new < now + MIN_LEAD or yt._slot_key(new) in taken:
            new += timedelta(days=1)
        old_txt = yt.fmt_local(pa)
        it["publish_at"] = yt.format_publish_at(new)
        it["note"] = f"Publish time {old_txt} had already passed, moved to {yt.fmt_local(new)}."
        return it["note"]

    def process_one(self, uploader, now=None) -> str:
        """Upload the next due item. uploader(item, meta) -> video_id. Returns
        'idle' | 'quota' | 'posted' | 'scheduled' | 'retry' | 'failed' | 'auth'."""
        with self.lock:
            it = self.next_due(now)
            if it is None:
                return "idle"
            if self.remaining(now) <= 0:
                return "quota"
            self.fix_publish_time(it, now)
            it["status"] = "uploading"
            it["error"] = ""
            it["progress"] = 0.0
            self.save()
        meta_file = Path(it["file"])
        if not meta_file.is_absolute():
            from .utils import ROOT
            meta_file = ROOT / meta_file
        meta = metamod.load(meta_file)
        if meta is None:
            meta = metamod.heuristic({"title": it.get("title") or meta_file.stem, "text": ""})
        try:
            vid = uploader(it, meta)
        except Exception as e:      # noqa: BLE001
            kind, msg = yt.classify_error(e)
            with self.lock:
                if kind == "quota":
                    self.block_today(now)
                    it.update(status="pending", note=msg + f" (next try after {self.quota_info(now)['resets_local']})")
                elif kind == "transient":
                    it["attempts"] = it.get("attempts", 0) + 1
                    if it["attempts"] >= MAX_ATTEMPTS:
                        it.update(status="failed", error=msg + f" Gave up after {it['attempts']} tries.")
                        kind = "failed"
                    else:
                        delay = min(60 * 2 ** (it["attempts"] - 1), 3600)
                        it.update(status="pending", next_try=(now or yt.now_utc()).timestamp() + delay,
                                  note=f"{msg} Next try in {delay // 60 or 1} min.")
                        kind = "retry"
                elif kind == "auth":
                    # Sign-in problem, not a problem with the clip: keep it queued for the next run.
                    it.update(status="pending", error=msg, note=msg)
                else:
                    it.update(status="failed", error=msg)
                    kind = "failed"
                it.pop("progress", None)
                self.save()
            return kind
        with self.lock:
            self.count_upload(now)
            it.pop("progress", None)
            it.update(video_id=vid, url=f"https://youtube.com/shorts/{vid}", error="", done_at=time.time(),
                      status="scheduled" if it.get("publish_at") else "posted")
            self.save()
            return it["status"]

    def process_all(self, uploader, log=print, now_fn=None) -> dict:
        """Upload everything due until the queue is idle or today's cap is reached (CLI)."""
        counts = {}
        while True:
            r = self.process_one(uploader, now=now_fn() if now_fn else None)
            counts[r] = counts.get(r, 0) + 1
            if r in ("idle", "quota", "auth", "retry"):
                return counts


def make_uploader(service_factory=None, on_progress=None):
    """The real uploader: builds the YouTube service once per call (refreshing the token)."""
    def up(item, meta):
        svc = (service_factory or yt.build_service)()
        f = Path(item["file"])
        if not f.is_absolute():
            from .utils import ROOT
            f = ROOT / f
        item = dict(item, file=str(f))
        if not f.is_file():
            raise FileNotFoundError(item["file"])

        def prog(f):
            item["progress"] = round(f, 3)
            if on_progress:
                on_progress(item, f)
        vid = yt.upload_video(svc, item["file"], meta, privacy=item.get("privacy", "public"),
                              publish_at=item.get("publish_at"), progress=prog)
        cover = item.get("cover") or yt.cover_for(item["file"])
        if cover and not Path(cover).is_absolute():
            from .utils import ROOT
            cover = ROOT / cover
        item["thumbnail"] = yt.set_thumbnail(svc, vid, cover)
        return vid
    return up


def worker_loop(q: UploadQueue, stop: threading.Event, uploader=None, idle_sleep=30.0, log=print):
    """Background thread for the web app: uploads due items while YouTube is connected."""
    uploader = uploader or make_uploader()
    while not stop.is_set():
        result = "idle"
        try:
            if yt.status().get("connected"):
                result = q.process_one(uploader)
                if result in ("posted", "scheduled"):
                    log(f"[youtube] upload {result}")
                elif result in ("failed", "auth"):
                    log(f"[youtube] upload {result}")
        except Exception as e:      # noqa: BLE001 - the worker must never die
            log(f"[youtube] worker error: {type(e).__name__}")
            result = "idle"
        if result in ("posted", "scheduled", "failed"):
            continue                      # next item straight away
        q.wake.wait(idle_sleep if result != "quota" else 300)
        q.wake.clear()


def estimate_late(q: UploadQueue, publish_times: list[datetime], now=None) -> int:
    """How many of these new scheduled slots probably can't be uploaded before their publish time
    because of the daily cap (queue order = publish time). Used only to warn the user."""
    now = now or yt.now_utc()
    ahead = sum(1 for i in q.items() if i["status"] == "pending")
    used = q.used_today(now)
    cap = q.cap
    late = 0
    reset = yt.next_quota_reset(now)
    for k, pa in enumerate(sorted(publish_times)):
        n = used + ahead + k            # uploads before this one
        day_index = n // cap
        upload_by = now if day_index == 0 else reset + timedelta(days=day_index - 1)
        if pa < upload_by + MIN_LEAD:
            late += 1
    return late
