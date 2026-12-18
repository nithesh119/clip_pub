"""State shared by the two repos (one public, one private) through the app's own Drive folder.

With the drive.file scope the app can see and change files it created, so both repos (which use the
same Google sign-in) can read and write:

  Clipper/.state/used_sources.json   every source video used by any workflow in either repo
  Clipper/.state/settings.json       {"daily_runner": "private"|"public", "updated_at": ...}

The used-sources file is merged with each repo's local state/posted.json, so a source video is never
used twice across repos. Failures never stop a run: the local state is still used.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

STATE_FOLDER = ".state"
USED_FILE = "used_sources.json"
SETTINGS_FILE = "settings.json"
RUNNERS = ("private", "public")
MAX_ENTRIES = 5000


def ist_day(iso: str) -> str:
    from datetime import timedelta
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return t.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%d-%m-%Y")
    except (TypeError, ValueError):
        return ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def repo_role() -> str:
    """"public" or "private" for the repo this run is in (GitHub sets REPO_VISIBILITY in the workflows)."""
    v = (os.environ.get("REPO_VISIBILITY") or os.environ.get("SHORTS_REPO_ROLE") or "").strip().lower()
    return "public" if v == "public" else "private"


class Shared:
    def __init__(self, drive, log=print):
        self.drive = drive
        self.log = log
        self._folder = ""

    def folder(self) -> str:
        if not self._folder:
            clipper = self.drive.find_or_create("Clipper", "root")
            self._folder = self.drive.find_or_create(STATE_FOLDER, clipper)
        return self._folder

    def _read(self, name: str):
        fid = self.drive.find_file(name, self.folder())
        if not fid:
            return None
        try:
            return json.loads(self.drive.download_text(fid) or "null")
        except ValueError:
            return None

    def _write(self, name: str, data) -> None:
        self.drive.upsert_text(json.dumps(data, ensure_ascii=False, indent=1), self.folder(), name)

    # -------------------------------------------------------- used sources
    def used(self) -> set[str]:
        d = self._read(USED_FILE) or {}
        ids = d.get("ids") if isinstance(d, dict) else None
        return {str(k) for k in (ids or {})} if isinstance(ids, dict) else set()

    def used_dates(self) -> dict:
        """{video id: DD-MM-YYYY (IST) when it was used} for the dashboard badge."""
        d = self._read(USED_FILE) or {}
        ids = d.get("ids") if isinstance(d, dict) and isinstance(d.get("ids"), dict) else {}
        out = {}
        for k, v in ids.items():
            out[str(k)] = ist_day((v or {}).get("at", "") if isinstance(v, dict) else "")
        return out

    def add_used(self, ids, kind: str = "", verify: bool = True) -> set[str]:
        """Merge ids into the shared file (read-merge-write, re-read to catch a concurrent writer)."""
        ids = [str(i) for i in ids if i]
        role = repo_role()
        merged: dict = {}
        for attempt in range(3):
            d = self._read(USED_FILE) or {}
            cur = d.get("ids") if isinstance(d, dict) and isinstance(d.get("ids"), dict) else {}
            merged = dict(cur)
            for i in ids:
                merged.setdefault(i, {"at": _now(), "repo": role, "kind": kind})
            if len(merged) > MAX_ENTRIES:
                keep = sorted(merged, key=lambda k: (merged[k] or {}).get("at", ""))[-MAX_ENTRIES:]
                merged = {k: merged[k] for k in keep}
            self._write(USED_FILE, {"version": 1, "updated_at": _now(), "ids": merged})
            if not verify:
                break
            time.sleep(1.0)
            back = self.used()
            if all(i in back for i in ids):
                break
        return set(merged)

    # -------------------------------------------------------- daily runner
    def daily_runner(self) -> str:
        d = self._read(SETTINGS_FILE) or {}
        v = str((d or {}).get("daily_runner") or "").strip().lower() if isinstance(d, dict) else ""
        return v if v in RUNNERS else ""

    def set_daily_runner(self, value: str) -> None:
        value = value if value in RUNNERS else "private"
        d = self._read(SETTINGS_FILE) or {}
        d = d if isinstance(d, dict) else {}
        d.update(daily_runner=value, updated_at=_now())
        self._write(SETTINGS_FILE, d)


def open_shared(log=print):
    """Shared() when Drive is connected, else None."""
    from . import gdrive
    try:
        from .daily_drive import gdrive_refresh_token
        tok = gdrive_refresh_token()
        if not tok:
            return None
        return Shared(gdrive.Drive(refresh_token=tok, log=lambda m: None), log=log)
    except Exception as e:  # noqa: BLE001
        log(f"Shared Drive state not available ({type(e).__name__}); using local state only.")
        return None


def config_runner(cfg: dict | None) -> str:
    v = str((cfg or {}).get("daily_runner") or "").strip().lower()
    return v if v in RUNNERS else "private"


def should_run_scheduled(shared, cfg: dict | None, log=print) -> bool:
    """Only the repo chosen in "Daily automation runs on" runs scheduled jobs (avoids duplicates).
    The shared Drive setting wins over the repo's own config/autopilot.json."""
    runner = ""
    if shared is not None:
        try:
            runner = shared.daily_runner()
        except Exception as e:  # noqa: BLE001
            log(f"Could not read the shared daily-runner setting ({type(e).__name__}).")
    runner = runner or config_runner(cfg)
    me = repo_role()
    if runner != me:
        log(f"Daily automation runs on the {runner} repo; this is the {me} repo. "
            "This scheduled run stops here (no download, no render).")
        return False
    return True


def merged_used(local: set[str], shared, log=print) -> set[str]:
    used = set(local)
    if shared is not None:
        try:
            remote = shared.used()
            extra = remote - used
            if extra:
                log(f"Shared used-sources list: {len(extra)} more video(s) already used by the other repo.")
            used |= remote
        except Exception as e:  # noqa: BLE001
            log(f"Could not read the shared used-sources list ({type(e).__name__}); using local state only.")
    return used


def push_used(shared, ids, kind: str = "", log=print) -> None:
    if shared is None:
        return
    try:
        shared.add_used(ids, kind=kind)
    except Exception as e:  # noqa: BLE001
        log(f"Could not update the shared used-sources list ({type(e).__name__}).")


def gate(workflow: str = "drive", log=print) -> bool:
    """Early exit for scheduled runs: the repo that is not the daily runner, Drive OFF, YouTube uploads OFF.
    Uses only the standard library + config, so it can run right after checkout (saves Actions minutes)."""
    from .daily_plan import normalize_config
    from .utils import ROOT, read_json
    cfg = {}
    for name in ("config/autopilot.json", "config/autopilot.json.example"):
        p = ROOT / name
        if p.is_file():
            try:
                cfg = read_json(p)
                break
            except (OSError, ValueError):
                cfg = {}
    cfg = normalize_config(cfg)
    scheduled = os.environ.get("GITHUB_EVENT_NAME", "") == "schedule"
    if not scheduled:
        return True
    if workflow == "youtube" and not cfg.get("uploads_enabled", False):
        log("YouTube uploads are OFF in the dashboard (default). The scheduled YouTube run stops here.")
        return False
    if workflow == "drive" and not cfg.get("drive_enabled", True):
        log("Send to Google Drive is OFF in the dashboard. The scheduled Drive run stops here.")
        return False
    shared = open_shared(log=log)
    return should_run_scheduled(shared, cfg, log=log)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="shorts.py gate")
    ap.add_argument("--workflow", default="drive", choices=["drive", "youtube"])
    a = ap.parse_args(argv)
    try:
        ok = gate(a.workflow)
    except Exception as e:  # noqa: BLE001 - the gate must never fail the job; continue and let the run decide
        print(f"Gate check failed ({type(e).__name__}: {e}); continuing with the run.")
        ok = True
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"proceed={'true' if ok else 'false'}\n")
    print(f"proceed={'true' if ok else 'false'}")
    return 0
