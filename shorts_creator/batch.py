"""Batch queue: parse 'one link per line', optionally followed by a time range.

  https://youtu.be/abc
  https://youtu.be/def 00:10:00-00:40:00
  https://youtu.be/ghi 12:00 - 30:00
  https://youtu.be/jkl 5:00-          (from 5:00 to the end)
  # comment lines and blank lines are ignored
"""
from __future__ import annotations

import re

from .utils import TimeRangeError, check_range, parse_timecode

URL_RX = re.compile(r"^(https?://\S+)(.*)$", re.I)
RANGE_RX = re.compile(r"^\s*([\d:.]*)\s*(?:-|–|to|\s)\s*([\d:.]*)\s*$", re.I)


def parse_line(line: str) -> dict | None:
    """-> {"url", "start", "end"} or None for blank/comment lines. Raises ValueError on bad lines."""
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    m = URL_RX.match(s)
    if not m:
        raise ValueError(f"'{s[:60]}' is not a link (each line must start with https://)")
    url, rest = m.group(1).rstrip(",;"), m.group(2).strip()
    start = end = None
    if rest:
        r = RANGE_RX.match(rest)
        if not r or not (r.group(1) or r.group(2)):
            raise ValueError(f"Time range '{rest}' not understood (use 00:10:00-00:40:00)")
        start = parse_timecode(r.group(1), "Start time")
        end = parse_timecode(r.group(2), "End time")
        check_range(start, end, None, min_len=1)
    return {"url": url, "start": start, "end": end}


def parse(text: str, limit: int = 100) -> tuple[list[dict], list[str]]:
    """(items, errors with line numbers)."""
    items, errors = [], []
    for n, line in enumerate((text or "").splitlines(), 1):
        try:
            it = parse_line(line)
        except (ValueError, TimeRangeError) as e:
            errors.append(f"Line {n}: {e}")
            continue
        if it:
            it["line"] = n
            items.append(it)
    if len(items) > limit:
        errors.append(f"Only the first {limit} links are used.")
        items = items[:limit]
    return items, errors
