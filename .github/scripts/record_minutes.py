# encoding: utf-8
"""Estimate GitHub Actions minutes used by this job and keep a monthly running total.

Writes state/minutes-<workflow>.json (small, no secrets) and a line in the run summary. GitHub bills each
job rounded up to the whole minute; the private free plan includes 2,000 minutes a month on
2-core Linux runners (public repositories: unlimited). This is an estimate: steps after this one
(artifact upload, commit) add about a minute.
"""
from __future__ import annotations

import calendar
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

FREE_MINUTES = 2000
OVERHEAD_MIN = 1          # runner start-up + the last steps


def add_run(state: dict, workflow: str, minutes: int, now: datetime) -> dict:
    month = now.strftime("%Y-%m")
    months = state.setdefault("months", {})
    m = months.setdefault(month, {"minutes": 0, "runs": 0, "by_workflow": {}})
    m["minutes"] += int(minutes)
    m["runs"] += 1
    m["by_workflow"][workflow] = m["by_workflow"].get(workflow, 0) + int(minutes)
    recent = state.setdefault("recent", [])
    recent.append({"at": now.isoformat(timespec="minutes"), "workflow": workflow, "minutes": int(minutes)})
    del recent[:-40]
    for k in sorted(months)[:-6]:          # keep six months
        months.pop(k, None)
    return state


def merge_files(paths) -> dict:
    """Sum the per-workflow minute files into one state for the monthly projection."""
    total = {"months": {}}
    for p in paths:
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for month, m in (d.get("months") or {}).items():
            t = total["months"].setdefault(month, {"minutes": 0, "runs": 0, "by_workflow": {}})
            t["minutes"] += int(m.get("minutes") or 0)
            t["runs"] += int(m.get("runs") or 0)
            for k, v in (m.get("by_workflow") or {}).items():
                t["by_workflow"][k] = t["by_workflow"].get(k, 0) + int(v)
    return total


def projection(state: dict, now: datetime) -> dict:
    month = now.strftime("%Y-%m")
    used = int(((state.get("months") or {}).get(month) or {}).get("minutes") or 0)
    days = calendar.monthrange(now.year, now.month)[1]
    day = max(1, now.day)
    projected = int(round(used / day * days))
    return {"month": month, "used": used, "projected": projected, "free": FREE_MINUTES,
            "over": projected > FREE_MINUTES}


def summary_line(minutes: int, p: dict) -> str:
    warn = " ⚠️ projected to pass the 2,000 free minutes (private repo)" if p["over"] else ""
    return (f"⏱️ This run: ~{minutes} min · {p['month']} so far: ~{p['used']} min · "
            f"projected month: ~{p['projected']} / {p['free']} min{warn}")


def main() -> int:
    start = int(os.environ.get("JOB_STARTED") or 0)
    minutes = math.ceil(max(0, time.time() - start) / 60) + OVERHEAD_MIN if start else 0
    if not minutes:
        print("JOB_STARTED not set; minutes not recorded.")
        return 0
    wf = os.environ.get("GITHUB_WORKFLOW") or "workflow"
    slug = re.sub(r"[^a-z0-9]+", "-", wf.lower()).strip("-") or "workflow"
    # one file per workflow, so two workflows committing at the same time never conflict
    path = Path(os.environ.get("MINUTES_FILE") or f"state/minutes-{slug}.json")
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        state = {}
    now = datetime.now(timezone.utc)
    add_run(state, wf, minutes, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
    line = summary_line(minutes, projection(merge_files(path.parent.glob("minutes-*.json")), now))
    print(line)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
