# encoding: utf-8
"""Mask OAuth secrets in GitHub Actions logs. Prints only the mask command, which GitHub redacts."""
from __future__ import annotations

import os

for name in ("YT_REFRESH_TOKEN", "GDRIVE_REFRESH_TOKEN", "GOOGLE_CLIENT_SECRET", "GOOGLE_CLIENT_ID", "POSTIZ_API_KEY", "RUNNER_SECRET"):
    v = (os.environ.get(name) or "").strip()
    if v and os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{v}")
print("Secret masking requested for the names that are set (values are not printed).")
