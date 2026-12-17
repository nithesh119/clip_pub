# encoding: utf-8
"""Run a dashboard/create job or autopilot from workflow inputs. Writes live status."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from shorts_creator.autopilot import _write_run_status  # noqa: E402


def main() -> int:
    settings = {}
    raw = (os.environ.get("SETTINGS_JSON") or "").strip()
    if raw:
        try:
            settings = json.loads(raw)
        except ValueError as e:
            print(f"settings_json is not valid JSON: {e}", file=sys.stderr)
            return 2
    _write_run_status("start", 0.0, "starting")
    autopilot = (os.environ.get("AUTOPILOT") or "").lower() in ("1", "true", "yes") or settings.get("autopilot")
    source = (os.environ.get("SOURCE_URL") or settings.get("url") or settings.get("source_url") or "").strip()
    upload = (os.environ.get("UPLOAD_ID") or "").strip()
    if upload and Path("input/source.mp4").is_file():
        source = str(Path("input/source.mp4").resolve())

    if autopilot or (not source and settings.get("source", "cc") == "cc"):
        cmd = ["python", "shorts.py", "autopilot",
               "--source", str(settings.get("source") or "cc"),
               "--pick", str(settings.get("pick") or "viral"),
               "--tz", str(settings.get("tz") or "Asia/Kolkata"),
               "--out", "output/create"]
        if settings.get("via") in ("youtube", "postiz"):
            cmd += ["--via", str(settings["via"])]
        if settings.get("preset"):
            cmd += ["--preset", str(settings["preset"])]
        if settings.get("clips") or settings.get("num_clips"):
            cmd += ["--clips", str(settings.get("clips") or settings.get("num_clips"))]
        if settings.get("topics"):
            cmd += ["--topics", str(settings["topics"])]
        if settings.get("language"):
            cmd += ["--language", str(settings["language"])]
        if settings.get("region"):
            cmd += ["--region", str(settings["region"])]
        if settings.get("times"):
            t = settings["times"]
            cmd += ["--times", t if isinstance(t, str) else ",".join(t)]
        print("Running:", " ".join(shlex.quote(c) for c in cmd), flush=True)
        return subprocess.call(cmd)

    if not source:
        print("Give a source_url, an upload_id, or set autopilot / source=cc.", file=sys.stderr)
        _write_run_status("error", 0, "no source")
        return 2

    cmd = ["python", "shorts.py", source, "--out", "output/create"]
    # map well-known settings to flags (flags the user set win over a preset)
    if settings.get("preset"):
        cmd += ["--preset", str(settings["preset"])]
    flag_map = {
        "num_clips": "--num-clips", "min_len": "--min", "max_len": "--max",
        "crop": "--crop", "caption_style": "--caption-style", "caption_color": "--caption-color",
        "caption_lang": "--caption-lang", "caption_mode": "--caption-mode",
        "cut_strength": "--cut", "effects_list": "--effects-list",
        "watermark": "--watermark", "start_time": "--start", "end_time": "--end",
        "model": "--model",
    }
    if settings.get("num_clips") is None and settings.get("clips") is not None:
        settings["num_clips"] = settings["clips"]
    for k, flag in flag_map.items():
        if settings.get(k) not in (None, "", []):
            v = settings[k]
            cmd += [flag, ",".join(v) if isinstance(v, list) else str(v)]
    for flag, key in [("--effects", "effects"), ("--emoji", "emoji"), ("--broll", "broll"),
                      ("--retention", "retention"), ("--no-llm", "no_llm"), ("--no-cover", "no_cover")]:
        if settings.get(key) is True or str(settings.get(key, "")).lower() in ("1", "true", "yes"):
            cmd.append(flag)
    print("Running:", " ".join(shlex.quote(c) for c in cmd), flush=True)
    rc = subprocess.call(cmd)
    if rc == 0:
        _write_run_status("done", 1.0, "render finished")
    else:
        _write_run_status("error", 0, f"render exited {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
