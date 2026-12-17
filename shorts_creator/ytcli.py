"""CLI for YouTube posting.

  python shorts.py youtube connect            sign in (opens the browser on this PC)
  python shorts.py youtube status | queue | disconnect
  python shorts.py upload <folder or short_XX.mp4 ...> [--privacy public|unlisted|private]
        [--at "2026-11-26 09:00"]                                  one publish time for all (1 file) / first
        [--per-day 3 --times 09:00,14:00,19:00 --start-date 2026-11-26 --days 14]   spread over days
        [--queue-only]                                             only add to the queue (the web app uploads)
Uploads go through the same persistent queue as the web app, so the daily cap (YT_DAILY_UPLOADS, default 6,
resets at midnight Pacific) is respected; what doesn't fit today is uploaded by the next run / the web app.
"""
from __future__ import annotations

import argparse
from datetime import timedelta
from pathlib import Path

from . import metadata as metamod
from . import youtube as yt
from .ytqueue import UploadQueue, make_uploader


def _files(paths) -> list[Path]:
    out = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            out += sorted(p.rglob("short_*.mp4"))
        elif p.suffix.lower() == ".mp4" and p.is_file():
            out.append(p)
        else:
            print(f"skipped (not a folder or .mp4): {p}")
    return out


def _print_queue(q: UploadQueue):
    qi = q.quota_info()
    print(f"Uploads today: {qi['used']}/{qi['cap']} (resets {qi['resets_local']}, {yt.tz_label()})")
    for it in q.items():
        when = f" -> publishes {yt.fmt_local(it['publish_at'])}" if it.get("publish_at") else ""
        extra = it.get("url") or it.get("error") or it.get("note") or ""
        print(f"  [{it['id']}] {it['status']:<9} {Path(it['file']).name}{when}  {extra}")


def main(argv=None) -> int:
    argv = list(argv or [])
    if argv and argv[0] in ("connect", "disconnect", "status", "queue"):
        cmd = argv[0]
        if cmd == "connect":
            ch = yt.connect()
            print(f"Connected: {ch.get('title')}")
        elif cmd == "disconnect":
            print("Disconnected." if yt.disconnect() else "Was not connected.")
        elif cmd == "status":
            st = yt.status()
            print(f"client_secret: {st['client_secret_name'] or 'missing'} | connected: "
                  f"{st['channel'] if st['connected'] else 'no'} | libraries: {'ok' if st['libs'] else 'missing'}")
        else:
            _print_queue(UploadQueue())
        return 0

    ap = argparse.ArgumentParser(prog="shorts.py upload", description="Post or schedule shorts on YouTube")
    ap.add_argument("paths", nargs="+", help="output folder(s) or short_XX.mp4 files")
    ap.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    ap.add_argument("--at", help="publish time (local, 'YYYY-MM-DD HH:MM'); several files get +1 day each")
    ap.add_argument("--per-day", type=int, help="posts per day (with --times, --start-date, --days)")
    ap.add_argument("--times", default="09:00,14:00,19:00", help="times of day, e.g. 09:00,14:00,19:00")
    ap.add_argument("--start-date", help="first day, YYYY-MM-DD (default tomorrow)")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--queue-only", action="store_true", help="add to the queue and exit")
    a = ap.parse_args(argv)
    files = _files(a.paths)
    if not files:
        print("No shorts found.")
        return 1
    q = UploadQueue()
    slots: list = [None] * len(files)
    if a.per_day:
        start = a.start_date or (yt.now_utc().astimezone(yt.local_tz()).date() + timedelta(days=1)).isoformat()
        slots = yt.assign_slots(len(files), a.per_day, a.times, start, a.days, taken=q.taken_slots())
    elif a.at:
        first = yt.parse_local(a.at)
        slots = [first + timedelta(days=i) for i in range(len(files))]
    for f, slot in zip(files, slots):
        meta = metamod.load(f)
        if meta is None:
            meta = metamod.save(f, metamod.heuristic({"title": f.stem, "text": ""}))
        it = q.add(str(f.resolve()), privacy=a.privacy, title=meta["title"],
                   publish_at=yt.format_publish_at(slot) if slot else None)
        print(f"queued {f.name}: {meta['title']!r}" + (f" -> {yt.fmt_local(it['publish_at'])}" if slot else " (post now)"))
    if a.queue_only:
        return 0
    if not yt.status()["connected"]:
        print("YouTube is not connected: run  python shorts.py youtube connect  (items stay queued).")
        return 1
    res = q.process_all(make_uploader(on_progress=lambda it, f: print(f"  uploading {Path(it['file']).name}: {f:.0%}", end="\r")))
    print()
    _print_queue(q)
    if res.get("quota"):
        print("Daily upload cap reached; the rest uploads after the reset (run this again or keep the web app open).")
    return 0
