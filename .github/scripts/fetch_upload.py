# encoding: utf-8
"""Download a dashboard-uploaded source file the runner can read. No PC involved."""
from __future__ import annotations

import os
import sys
import urllib.request
from pathlib import Path

url = (os.environ.get("DASHBOARD_URL") or "").rstrip("/")
secret = os.environ.get("RUNNER_SECRET") or ""
uid = os.environ.get("UPLOAD_ID") or ""
if not url or not secret or not uid:
    print("DASHBOARD_URL, RUNNER_SECRET and UPLOAD_ID are required to fetch an uploaded file.", file=sys.stderr)
    sys.exit(1)
out = Path("input")
out.mkdir(exist_ok=True)
dest = out / "source.mp4"
req = urllib.request.Request(f"{url}/api/media-fetch?id={uid}",
                             headers={"X-Runner-Secret": secret, "User-Agent": "ShortsClipCreator-runner"})
with urllib.request.urlopen(req, timeout=600) as r, open(dest, "wb") as f:
    while True:
        chunk = r.read(1024 * 1024)
        if not chunk:
            break
        f.write(chunk)
print(f"Downloaded upload {uid} -> {dest} ({dest.stat().st_size} bytes)")
