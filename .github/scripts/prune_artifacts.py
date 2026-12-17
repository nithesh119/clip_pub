# encoding: utf-8
"""Keep only the newest 3 daily Clipper sets as GitHub Actions artifacts.

Daily artifacts are named shorts-DD-MM-YYYY; manual ones shorts-manual-DD-MM-YYYY-<run id>.
Each group keeps its newest KEEP distinct names (default 3); older ones are deleted through
the REST API (needs `permissions: actions: write` and the workflow's GITHUB_TOKEN).
Artifacts still waiting for a Drive retry (state/drive_state.json "pending") are never deleted.
Prints names only, never the token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DAILY = re.compile(r"^shorts-\d{2}-\d{2}-\d{4}$")
MANUAL = re.compile(r"^shorts-manual-\d{2}-\d{2}-\d{4}-[\w-]+$")


def select_to_delete(artifacts: list[dict], keep: int = 3, protect: set[str] | None = None) -> list[dict]:
    protect = set(protect or [])
    out = []
    # Manual sets are kept in Drive only: any manual artifact that is not waiting for a Drive retry goes.
    for a in artifacts:
        if MANUAL.match(a.get("name") or "") and not a.get("expired") and a["name"] not in protect:
            out.append(a)
    for pattern in (DAILY,):
        group = [a for a in artifacts if pattern.match(a.get("name") or "") and not a.get("expired")]
        group.sort(key=lambda a: (a.get("created_at") or "", a.get("id") or 0), reverse=True)
        seen = []
        for a in group:
            name = a["name"]
            if name in seen:              # an older duplicate of a set we keep
                if name not in protect:
                    out.append(a)
                continue
            seen.append(name)
            if len(seen) > keep and name not in protect:
                out.append(a)
    return out


def _req(method, url, token):
    return urllib.request.Request(url, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "clipper-prune"})


def list_artifacts(repo: str, token: str) -> list[dict]:
    arts, page = [], 1
    while page <= 10:
        with urllib.request.urlopen(_req("GET", f"https://api.github.com/repos/{repo}/actions/artifacts?per_page=100&page={page}", token), timeout=30) as r:
            d = json.loads(r.read())
        batch = d.get("artifacts") or []
        arts += batch
        if len(batch) < 100:
            break
        page += 1
    return arts


def protected_names(path: Path) -> set[str]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return {p.get("artifact") for p in d.get("pending") or [] if p.get("artifact")}
    except (OSError, ValueError):
        return set()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", type=int, default=3)
    ap.add_argument("--state", default="state/drive_state.json")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    repo, token = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    if not repo or not token:
        print("GITHUB_REPOSITORY / GITHUB_TOKEN not set; nothing pruned.")
        return 0
    try:
        arts = list_artifacts(repo, token)
    except urllib.error.HTTPError as e:
        print(f"Could not list artifacts (HTTP {e.code}). Does the workflow have permissions: actions: write?")
        return 0
    doomed = select_to_delete(arts, a.keep, protected_names(Path(a.state)))
    if not doomed:
        print(f"Artifacts OK: at most {a.keep} daily sets kept; no manual artifacts waiting for a retry.")
    for x in doomed:
        if a.dry_run:
            print(f"would delete {x['name']} (created {x.get('created_at')})")
            continue
        try:
            urllib.request.urlopen(_req("DELETE", f"https://api.github.com/repos/{repo}/actions/artifacts/{x['id']}", token), timeout=30).read()
            print(f"Deleted old artifact {x['name']} (created {x.get('created_at')})")
        except urllib.error.HTTPError as e:
            print(f"Could not delete {x['name']} (HTTP {e.code}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
