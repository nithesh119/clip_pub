"""Write .env and cookies.txt from environment (GitHub secrets). Never prints secret values."""
from __future__ import annotations

import os
from pathlib import Path

KEYS = [
    "POSTIZ_API_KEY", "POSTIZ_API_URL", "YOUTUBE_API_KEY",
    "GROQ_API_KEY", "CEREBRAS_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY",
    "GITHUB_MODELS_TOKEN", "GEMINI_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY",
    "PIXABAY_API_KEY", "PEXELS_API_KEY",
]

lines = ["# generated on the runner; not committed", "YT_TIMEZONE=Asia/Kolkata"]
present = []
for k in KEYS:
    v = (os.environ.get(k) or "").strip()
    if v:
        lines.append(f"{k}={v}")
        present.append(k)

cookies = os.environ.get("YT_COOKIES") or ""
if cookies.strip():
    Path("cookies.txt").write_text(cookies if cookies.endswith("\n") else cookies + "\n", encoding="utf-8")
    lines.append("YTDLP_COOKIES=cookies.txt")
    present.append("YT_COOKIES")

Path(".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
# names only — never values
print("Wrote .env with: " + (", ".join(present) if present else "(no secrets set)"))
if "POSTIZ_API_KEY" not in present:
    print("Note: POSTIZ_API_KEY is missing; rendering still works, posting will fail.")
if "YOUTUBE_API_KEY" not in present:
    print("Note: YOUTUBE_API_KEY is missing; Creative Commons search will fail.")

# If YT_COOKIES secret is empty, try the dashboard (encrypted Blob), using RUNNER_SECRET.
if "YT_COOKIES" not in present:
    import urllib.request
    url = (os.environ.get("DASHBOARD_URL") or "").rstrip("/")
    secret = os.environ.get("RUNNER_SECRET") or ""
    if url and secret:
        try:
            req = urllib.request.Request(
                f"{url}/api/runner-cookies",
                headers={"X-Runner-Secret": secret, "User-Agent": "ShortsClipCreator-runner"},
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                cookies = r.read().decode("utf-8", "replace")
            if cookies.strip():
                Path("cookies.txt").write_text(cookies if cookies.endswith("\n") else cookies + "\n", encoding="utf-8")
                # append to .env
                envp = Path(".env")
                extra = "YTDLP_COOKIES=cookies.txt\n"
                envp.write_text(envp.read_text(encoding="utf-8") + extra, encoding="utf-8")
                present.append("YT_COOKIES(dashboard)")
                print("Loaded cookies.txt from the dashboard.")
        except Exception as e:  # noqa: BLE001
            print(f"No dashboard cookies ({type(e).__name__}).")
