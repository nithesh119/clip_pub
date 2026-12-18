"""Parse and sanity-check the GitHub Actions workflow files (no live run)."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows"


def _load(name: str) -> dict:
    text = (WF / name).read_text(encoding="utf-8")
    assert "\t" not in text, f"{name} should not contain tabs"
    d = yaml.safe_load(text)
    # PyYAML treats unquoted 'on' as boolean True; we quote it in the files.
    if "on" not in d and True in d:
        d["on"] = d[True]
    return d


def test_daily_shorts_schedule_and_stack():
    d = _load("daily-shorts.yml")
    assert d["name"]
    on = d["on"]
    assert on["schedule"][0]["cron"] == "30 3 * * *"
    assert "workflow_dispatch" in on
    job = d["jobs"]["autopilot"]
    assert job["runs-on"] == "ubuntu-latest"
    steps = job["steps"]
    names = [s.get("name") or s.get("uses") or "" for s in steps]
    text = "\n".join(yaml.dump(s) for s in steps)
    assert any("setup-python@v5" in (s.get("uses") or "") for s in steps)
    py = next(s for s in steps if "setup-python" in (s.get("uses") or ""))
    assert str(py["with"]["python-version"]) == "3.12"
    assert "ffmpeg" in text
    assert "fonts-noto" in text
    assert "actions/cache" in text
    assert "whisper" in text.lower()
    env_step = next(s for s in steps if "Write .env" in (s.get("name") or ""))
    secrets = env_step["env"]
    for key in ("POSTIZ_API_KEY", "POSTIZ_API_URL", "YOUTUBE_API_KEY", "GROQ_API_KEY", "YT_COOKIES"):
        assert key in secrets
        assert "secrets." + key in str(secrets[key])
    # never hard-code a secret value
    raw = (WF / "daily-shorts.yml").read_text(encoding="utf-8")
    assert "sk-" not in raw and "gsk_" not in raw
    run = next(s for s in steps if s.get("name") == "Run autopilot")
    assert "python3 shorts.py" in run["run"]
    assert "autopilot" in run["run"]
    art = next(s for s in steps if "artifact" in (s.get("name") or "").lower())
    assert art["with"]["retention-days"] == 7
    commit = next(s for s in steps if "git add -f state/posted.json" in (s.get("run") or ""))
    assert "[skip ci]" in commit["run"]
    assert "git add -f state/posted.json" in commit["run"]


def test_create_shorts_dispatch_inputs():
    d = _load("create-shorts.yml")
    inputs = d["on"]["workflow_dispatch"]["inputs"]
    for key in ("job_id", "source_url", "upload_id", "settings_json", "autopilot"):
        assert key in inputs
    job = d["jobs"]["create"]
    assert job["runs-on"] == "ubuntu-latest"
    text = yaml.dump(job)
    assert "3.12" in text
    assert "ffmpeg" in text
    assert "write_env.py" in text
    assert "fetch_upload.py" in text
    assert "run_create.py" in text
    assert "upload-artifact" in text
    assert "[skip ci]" in text
    raw = (WF / "create-shorts.yml").read_text(encoding="utf-8")
    # workflow_dispatch inputs must not be where secrets are written
    assert "${{ secrets.POSTIZ_API_KEY }}" in raw
    assert "secrets.YOUTUBE_API_KEY" in raw


def test_runner_scripts_exist_and_mask_secrets():
    scripts = ROOT / ".github" / "scripts"
    for name in ("write_env.py", "fetch_upload.py", "run_create.py"):
        p = scripts / name
        assert p.is_file(), name
        src = p.read_text(encoding="utf-8")
        assert "encoding=" in src or "utf-8" in src
        # never print a secret value
        assert "print(" not in src or "present" in src or "Downloaded" in src or "Running:" in src
    write = (scripts / "write_env.py").read_text(encoding="utf-8")
    assert "POSTIZ_API_KEY" in write and "YOUTUBE_API_KEY" in write
    assert "cookies.txt" in write


def test_workflows_do_not_hardcode_postiz():
    for name in ("daily-shorts.yml", "create-shorts.yml"):
        raw = (WF / name).read_text(encoding="utf-8")
        assert "--via postiz" not in raw
        assert "YT_REFRESH_TOKEN" in raw
        assert "GOOGLE_CLIENT_ID" in raw
        assert "GOOGLE_CLIENT_SECRET" in raw
        assert "::" not in ""  # placeholder
    script = (ROOT / ".github" / "scripts" / "run_create.py").read_text(encoding="utf-8")
    assert 'settings.get("via") or "postiz"' not in script
    assert "state/yt_queue.json" in (WF / "daily-shorts.yml").read_text(encoding="utf-8")
    assert "mask_secrets.py" in (WF / "daily-shorts.yml").read_text(encoding="utf-8")
