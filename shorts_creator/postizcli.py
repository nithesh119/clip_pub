"""CLI for Postiz posting.

  python shorts.py postiz status
  python shorts.py postiz channels
  python shorts.py upload <folder or short_XX.mp4 ...> --via postiz
        [--channels id,id|YouTube,TikTok] [--privacy public|unlisted|private]
        [--at "2026-12-07 09:00"]
        [--per-day 3 --times 09:00,13:00,18:00 --start-date 2026-12-07 --days 14]
"""
from __future__ import annotations

import argparse
from datetime import timedelta
from pathlib import Path

from . import postiz
from . import youtube as yt
from .ytcli import _files


def cmd_status() -> int:
    st = postiz.status()
    print(f"API: {st['api_url']}")
    print(f"Key: {st['masked_key'] or 'not set'} | configured: {'yes' if st['configured'] else 'no'}")
    if st["ok"]:
        print(st["message"])
        for c in st["channels"]:
            print(f"  {c['id']}  {c['name']}  ({c['label']}" + (f" @{c['profile']}" if c['profile'] else "") + ")")
        return 0
    print(st["message"] or "Not connected.")
    return 1 if st["configured"] else 1


def cmd_channels() -> int:
    if not postiz.configured():
        print("No POSTIZ_API_KEY. Add it in Settings, keys.txt, or .env.")
        return 1
    for c in postiz.list_integrations():
        print(f"{c['id']}\t{c['label']}\t{c['name']}\t{c['profile']}")
    return 0


def upload_main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="shorts.py upload",
                                 description="Post or schedule shorts (Direct YouTube or Postiz).")
    ap.add_argument("paths", nargs="+", help="output folder(s) or short_XX.mp4 files")
    ap.add_argument("--via", choices=["youtube", "postiz"], default="youtube")
    ap.add_argument("--channels", default="", help="Postiz channel ids or names (default: all video channels)")
    ap.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    ap.add_argument("--at", help="publish time (local, 'YYYY-MM-DD HH:MM')")
    ap.add_argument("--per-day", type=int, help="posts per day (with --times, --start-date, --days)")
    ap.add_argument("--times", default="09:00,14:00,19:00", help="times of day, e.g. 09:00,13:00,18:00")
    ap.add_argument("--start-date", help="first day, YYYY-MM-DD (default tomorrow)")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--queue-only", action="store_true", help="YouTube only: add to the queue and exit")
    a = ap.parse_args(argv)
    if a.via != "postiz":
        from .ytcli import main as yt_main
        rest = list(argv or [])
        if "--via" in rest:
            i = rest.index("--via")
            rest = rest[:i] + rest[i + (2 if i + 1 < len(rest) else 1):]
        return yt_main(rest)

    files = _files(a.paths)
    if not files:
        print("No shorts found.")
        return 1
    if not postiz.configured():
        print("No POSTIZ_API_KEY. Add it in Settings, keys.txt, or .env.")
        return 1
    try:
        channels = postiz.resolve_channels(a.channels)
    except postiz.PostizError as e:
        print(e)
        return 1
    slots: list = [None] * len(files)
    if a.per_day:
        start = a.start_date or (yt.now_utc().astimezone(yt.local_tz()).date() + timedelta(days=1)).isoformat()
        try:
            slots = yt.assign_slots(len(files), a.per_day, a.times, start, a.days)
        except ValueError as e:
            print(e)
            return 1
    elif a.at:
        first = yt.parse_local(a.at)
        slots = [first + timedelta(days=i) for i in range(len(files))]
    try:
        results = postiz.post_folder(files, channels, slots=slots, privacy=a.privacy, log=print)
    except postiz.PostizError as e:
        print(e)
        return 1
    for r in results:
        ids = ", ".join(p["postId"] for p in r.get("posts") or [])
        print(f"ok {Path(r['file']).name}: {r.get('title')!r}  posts={ids}")
    return 0
