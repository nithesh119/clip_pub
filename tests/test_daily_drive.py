import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))

from shorts_creator import daily_drive as dd  # noqa: E402
from shorts_creator import gdrive  # noqa: E402
import prune_artifacts as prune  # noqa: E402


def V(i, minutes, score=1.0):
    return {"id": i, "url": f"https://www.youtube.com/watch?v={i}", "title": f"Talk {i}", "channel": "Chan",
            "duration_sec": minutes * 60, "score": score, "license": "creativeCommon"}


# ---------------------------------------------------------------- split
def test_split_nine_across_sources():
    assert [(v["id"], n) for v, n in dd.plan_split(9, [V("aaaaaaaaaaa", 60)])] == [("aaaaaaaaaaa", 9)]
    two = dd.plan_split(9, [V("a", 20), V("b", 20), V("c", 20)])
    assert sorted(n for _, n in two) == [4, 5] and len(two) == 2
    three = dd.plan_split(9, [V("a", 12), V("b", 12), V("c", 12), V("d", 12)])
    assert [n for _, n in three] == [3, 3, 3]
    assert sum(n for _, n in dd.plan_split(9, [V(str(i), 5) for i in range(8)])) == 9
    assert len(dd.plan_split(9, [V(str(i), 5) for i in range(8)])) <= dd.MAX_SOURCES


def test_manual_split_uses_every_chosen_video():
    plan = dd.plan_manual(5, [V("a", 60), V("b", 8)])
    assert sum(n for _, n in plan) == 5
    assert all(n >= 1 for _, n in plan)
    assert dd.plan_manual(1, [V("a", 60), V("b", 60)]) == [(V("a", 60), 1)]


# ---------------------------------------------------------------- naming
def test_ist_date_and_paths():
    # 23:17 UTC on 16 Dec is 04:47 IST on 17 Dec
    assert dd.ist_date(datetime(2026, 12, 16, 23, 17, tzinfo=timezone.utc)) == "17-12-2026"
    assert dd.ist_date(datetime(2026, 12, 17, 18, 29, tzinfo=timezone.utc)) == "17-12-2026"
    assert dd.ist_date(datetime(2026, 12, 17, 18, 31, tzinfo=timezone.utc)) == "18-12-2026"
    assert dd.drive_parts("17-12-2026") == ["Clipper", "17-12-2026"]
    assert dd.drive_parts("17-12-2026", manual=True) == ["Clipper", "17-12-2026", "ManualCreation"]
    assert dd.artifact_name("17-12-2026") == "shorts-17-12-2026"
    assert dd.artifact_name("17-12-2026", True, "123") == "shorts-manual-17-12-2026-123"


def test_short_naming_and_pairing(tmp_path):
    assert dd.short_filename(1) == "shorts_1.mp4"
    assert dd.details_filename(12) == "shorts_12_details.txt"
    for n in (10, 2, 1):
        (tmp_path / dd.short_filename(n)).write_bytes(b"x")
        (tmp_path / dd.details_filename(n)).write_text("d")
    (tmp_path / "credits.txt").write_text("c")
    (tmp_path / "shorts_x.mp4").write_bytes(b"x")
    vids = dd.short_videos(tmp_path)
    assert [v.name for v in vids] == ["shorts_1.mp4", "shorts_2.mp4", "shorts_10.mp4"]
    assert [dd.details_for(v).name for v in vids] == ["shorts_1_details.txt", "shorts_2_details.txt",
                                                      "shorts_10_details.txt"]


def test_details_text_has_every_field():
    t = dd.details_text(3, {"title": "Big idea", "description": "Why it works", "hashtags": ["#shorts", "#science"],
                            "tags": ["science", "talk"]},
                        {"clip_start": 170.75, "clip_end": 191.86, "duration": 21.1, "hook": "Wait for it"},
                        V("abcdefghijk", 30) | {"title": "Café talk", "channel": "TEDx"}, "10:00 IST on 17-12-2026")
    for want in ("shorts_3.mp4", "Title: Big idea", "Why it works", "Hashtags: #shorts #science",
                 "Tags / keywords: science, talk", "Hook text: Wait for it", "Title: Café talk", "Channel: TEDx",
                 "URL: https://www.youtube.com/watch?v=abcdefghijk", "Licence: Creative Commons Attribution (CC BY)",
                 "Source timestamps: 2:51 – 3:12", "Duration: 21.1 s", "Suggested posting time: 10:00 IST on 17-12-2026"):
        assert want in t, want
    assert dd.suggested_times(9, "17-12-2026", {})[0] == "08:00 IST on 17-12-2026"
    assert len(dd.suggested_times(9, "17-12-2026", {})) == 9
    assert dd.parse_ids("abcdefghijk, bad, abcdefghijk  ZYXWVUTSRQP") == ["abcdefghijk", "ZYXWVUTSRQP"]


# ---------------------------------------------------------------- pruning
def _art(i, name, day):
    return {"id": i, "name": name, "created_at": f"2026-12-{day:02d}T00:30:00Z", "expired": False}


def test_prune_keeps_newest_three_daily_sets():
    arts = [_art(1, "shorts-14-12-2026", 14), _art(2, "shorts-15-12-2026", 15), _art(3, "shorts-16-12-2026", 16),
            _art(4, "shorts-17-12-2026", 17), _art(5, "daily-shorts-999", 10), _art(6, "shorts-job-1", 9)]
    gone = prune.select_to_delete(arts, keep=3)
    assert [a["name"] for a in gone] == ["shorts-14-12-2026"]


def test_prune_manual_group_duplicates_and_protect():
    arts = [_art(i, f"shorts-manual-{d:02d}-12-2026-{i}", d) for i, d in enumerate([11, 12, 13, 14, 15], 1)]
    arts += [_art(20, "shorts-17-12-2026", 17), _art(21, "shorts-17-12-2026", 16)]   # rerun same day
    gone = {a["id"] for a in prune.select_to_delete(arts, keep=3, protect={"shorts-manual-11-12-2026-1"})}
    # manual artifacts are temporary retry copies only: every manual one not waiting for a retry is deleted
    assert gone == {2, 3, 4, 5, 21}


# ---------------------------------------------------------------- workflows (public repo hardening)
def _wf(name):
    d = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    d["on"] = d.pop(True, d.get("on"))
    return d


def test_daily_drive_workflow():
    d = _wf("daily-drive.yml")
    crons = [c["cron"] for c in d["on"]["schedule"]]
    assert "17 23 * * *" in crons      # 04:47 IST
    inputs = d["on"]["workflow_dispatch"]["inputs"]
    assert {"mode", "video_ids", "count"} <= set(inputs)
    assert inputs["mode"]["options"] == ["daily", "manual"]
    job = d["jobs"]["drive"]
    assert d["permissions"] == {}
    assert job["permissions"] == {"contents": "write", "actions": "write"}
    assert "github.repository_owner" in job["if"]
    names = [s.get("name", "") for s in job["steps"]]
    art = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact"))
    assert art["with"]["retention-days"] == 3
    assert art["with"]["name"] == "${{ steps.names.outputs.artifact }}"
    assert "steps.art.outputs.upload == 'true'" in art["if"] and "!cancelled()" in art["if"]
    assert "steps.gate.outcome == 'success'" in art["if"]
    gate = next(s for s in job["steps"] if s.get("id") == "gate")
    assert "gate --workflow drive" in gate["run"] and gate["env"]["REPO_VISIBILITY"]
    assert art["with"]["path"] == "output/artifact/"
    prep = next(s for s in job["steps"] if s.get("id") == "art")
    assert "drive artifact" in prep["run"] and "always()" in prep["if"]
    assert "inputs.mode == 'manual' && 60 || 75" in job["timeout-minutes"]
    assert any("record_minutes.py" in (s.get("run") or "") for s in job["steps"])
    assert any("prune_artifacts.py --keep 3" in (s.get("run") or "") for s in job["steps"])
    assert any("Delete artifacts" in n for n in names)


def test_all_workflows_public_repo_safe():
    for p in (ROOT / ".github" / "workflows").glob("*.yml"):
        d = _wf(p.name)
        trig = set(d["on"]) if isinstance(d["on"], dict) else set(d["on"])
        assert trig <= {"schedule", "workflow_dispatch"}, p.name
        assert d.get("permissions") == {}, p.name
        for job in d["jobs"].values():
            assert "permissions" in job, p.name
            assert "timeout-minutes" in job, p.name
            assert "repository_owner" in job.get("if", ""), p.name
            for s in job["steps"]:
                run = s.get("run") or ""
                assert "${{ inputs." not in run, (p.name, s.get("name"))
                assert "${{ secrets." not in run, (p.name, s.get("name"))
                assert not re.search(r"^\s*(env|printenv|set -x)\s*$", run, re.M), p.name


def test_mask_script_covers_drive_token():
    assert "GDRIVE_REFRESH_TOKEN" in (ROOT / ".github" / "scripts" / "mask_secrets.py").read_text()


# ---------------------------------------------------------------- fake Drive
class FakeDrive:
    def __init__(self, fail_chunks=0):
        self.files = {}          # id -> {name, parents, mime, data}
        self.n = 0
        self.sessions = {}
        self.fail_chunks = fail_chunks
        self.token_calls = 0
        self.calls = []

    def _id(self):
        self.n += 1
        return f"id{self.n}"

    def __call__(self, method, url, headers=None, data=None, timeout=0):
        self.calls.append((method, url.split("?")[0]))
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        if url == gdrive.TOKEN_URL:
            self.token_calls += 1
            return 200, {}, json.dumps({"access_token": "ya29.fake"}).encode()
        assert headers.get("Authorization") == "Bearer ya29.fake" or u.path.startswith("/session")
        if u.path == "/drive/v3/files" and method == "GET":
            qq = q["q"][0]
            name = re.search(r"name = '([^']*)'", qq).group(1)
            parent = re.search(r"'([^']*)' in parents", qq).group(1)
            folder = "mimeType" in qq
            hits = [{"id": i, "name": f["name"]} for i, f in self.files.items()
                    if f["name"] == name and parent in f["parents"]
                    and (not folder or f["mime"] == gdrive.FOLDER_MIME)]
            return 200, {}, json.dumps({"files": hits}).encode()
        if u.path == "/drive/v3/files" and method == "POST":
            body = json.loads(data)
            i = self._id()
            self.files[i] = {"name": body["name"], "parents": body["parents"], "mime": body["mimeType"]}
            return 200, {}, json.dumps({"id": i}).encode()
        if u.path.startswith("/drive/v3/files/") and method == "GET":
            i = u.path.rsplit("/", 1)[1]
            if i not in self.files:
                return 404, {}, b"{}"
            return 200, {}, json.dumps({"id": i, "trashed": False}).encode()
        if u.path == "/upload/drive/v3/files" and q.get("uploadType") == ["resumable"]:
            body = json.loads(data)
            sid = f"s{len(self.sessions)}"
            self.sessions[sid] = {"meta": body, "buf": b"", "size": int(headers["X-Upload-Content-Length"])}
            return 200, {"Location": f"https://www.googleapis.com/session/{sid}"}, b""
        if u.path.startswith("/session/"):
            s = self.sessions[u.path.rsplit("/", 1)[1]]
            rng = headers["Content-Range"]
            if rng.startswith("bytes */"):
                if len(s["buf"]) >= s["size"]:
                    return 200, {}, json.dumps({"id": s.get("id", "")}).encode()
                return 308, ({"Range": f"bytes=0-{len(s['buf']) - 1}"} if s["buf"] else {}), b""
            if self.fail_chunks:
                self.fail_chunks -= 1
                return 503, {}, b""
            s["buf"] += data
            if len(s["buf"]) >= s["size"]:
                i = self._id()
                s["id"] = i
                self.files[i] = {"name": s["meta"]["name"], "parents": s["meta"]["parents"], "mime": "video/mp4",
                                 "data": s["buf"]}
                return 200, {}, json.dumps({"id": i}).encode()
            return 308, {"Range": f"bytes=0-{len(s['buf']) - 1}"}, b""
        if u.path.startswith("/upload/drive/v3/files") and q.get("uploadType") == ["multipart"]:
            i = u.path.rsplit("/", 1)[1] if method == "PATCH" else self._id()
            if method == "POST":
                meta = json.loads(data.split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0])
                self.files[i] = {"name": meta["name"], "parents": meta["parents"], "mime": "text/plain"}
            return 200, {}, json.dumps({"id": i}).encode()
        return 404, {}, b"{}"


def _drive(fake, **kw):
    return gdrive.Drive(refresh_token="1//refresh", client_id="cid", client_secret="csec", http=fake,
                        sleep=lambda s: None, log=lambda m: None, **kw)


def test_find_or_create_reuses_folders():
    fake = FakeDrive()
    d = _drive(fake)
    leaf, known = d.ensure_path(["Clipper", "17-12-2026"])
    leaf2, _ = d.ensure_path(["Clipper", "17-12-2026", "ManualCreation"])
    folders = [f["name"] for f in fake.files.values() if f["mime"] == gdrive.FOLDER_MIME]
    assert folders.count("Clipper") == 1 and folders.count("17-12-2026") == 1
    assert "ManualCreation" in folders
    assert fake.files[leaf2]["parents"] == [leaf]
    assert fake.token_calls == 1


def test_resumable_upload_retries_and_skips_duplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(gdrive, "CHUNK", 256 * 1024)
    f = tmp_path / "shorts_1.mp4"
    f.write_bytes(b"v" * (600 * 1024))
    fake = FakeDrive(fail_chunks=1)
    d = _drive(fake)
    parent = d.create_folder("Clipper")
    fid = d.upload(f, parent)
    assert fake.files[fid]["data"] == f.read_bytes()
    again = d.upload(f, parent)
    assert again == fid
    assert sum(1 for x in fake.files.values() if x["name"] == "shorts_1.mp4") == 1


def test_drive_error_has_no_response_body():
    def http(method, url, headers=None, data=None, timeout=0):
        if url == gdrive.TOKEN_URL:
            return 200, {}, b'{"access_token":"t"}'
        return 400, {}, b'{"error":{"errors":[{"reason":"badRequest"}],"message":"secret-ish folder id XYZ"}}'
    d = gdrive.Drive(refresh_token="r", client_id="c", client_secret="s", http=http, sleep=lambda s: None)
    with pytest.raises(gdrive.DriveError) as e:
        d.find("Clipper")
    assert "XYZ" not in str(e.value) and "badRequest" in str(e.value)


def test_invalid_grant_message():
    def http(method, url, headers=None, data=None, timeout=0):
        return 400, {}, b'{"error":"invalid_grant"}'
    d = gdrive.Drive(refresh_token="r", client_id="c", client_secret="s", http=http)
    with pytest.raises(gdrive.DriveError) as e:
        d.access_token()
    assert "Reconnect Google Drive" in str(e.value)


# ---------------------------------------------------------------- run()
def _env(tmp_path, monkeypatch, cfg):
    c = tmp_path / "autopilot.json"
    c.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("SHORTS_AUTOPILOT_FILE", str(c))
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    monkeypatch.setenv("SHORTS_DRIVE_STATE", str(tmp_path / "drive_state.json"))
    monkeypatch.setenv("SHORTS_DRIVE_OUT", str(tmp_path / "output" / "drive"))
    monkeypatch.setenv("GDRIVE_REFRESH_TOKEN", "1//refresh")
    monkeypatch.delenv("SHORTS_RUN_STATUS", raising=False)


def _fake_render(video, n, out, preset, log=print, progress=None, **kw):
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for i in range(n):
        f = out / f"short_{i + 1:02d}.mp4"
        f.write_bytes(b"x" * 10)
        (out / f"short_{i + 1:02d}.json").write_text(json.dumps({"title": f"Hook {video['id']} {i + 1}"}))
        files.append(f)
    return files


def _args(**kw):
    a = dd.build_parser().parse_args([])
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def test_manual_run_goes_to_manual_folder(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {"drive_enabled": True})
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setattr(dd, "_manual_videos", lambda ids, log=print: [V(i, 30) for i in ids])
    monkeypatch.setattr(dd, "_render", _fake_render)
    fake = FakeDrive()
    rc = dd.run(_args(mode="manual", videos="abcdefghijk,ZYXWVUTSRQP", count=4, date="17-12-2026"),
                log=lambda m: None, drive_factory=lambda: _drive(fake))
    assert rc == 0
    staged = tmp_path / "output" / "drive" / "17-12-2026" / "ManualCreation"
    names = [p.name for p in dd.short_videos(staged)]
    assert names == ["shorts_1.mp4", "shorts_2.mp4", "shorts_3.mp4", "shorts_4.mp4"]
    for n in range(1, 5):
        det = (staged / f"shorts_{n}_details.txt").read_text(encoding="utf-8")
        assert f"shorts_{n}.mp4" in det and "Hook " in det and "Licence: Creative Commons" in det
        assert "Suggested posting time:" in det and "Source timestamps:" in det
    credits = (staged / "credits.txt").read_text()
    assert "abcdefghijk" in credits and "CC BY" in credits
    # Drive got Clipper/17-12-2026/ManualCreation with 4 videos + credits
    by_name = {f["name"]: (i, f) for i, f in fake.files.items()}
    man_id = by_name["ManualCreation"][0]
    in_manual = sorted(f["name"] for f in fake.files.values() if man_id in f["parents"])
    assert len(in_manual) == 9      # 4 videos + 4 details + credits.txt
    assert "shorts_4_details.txt" in in_manual and "shorts_4.mp4" in in_manual
    st = json.loads((tmp_path / "drive_state.json").read_text())
    assert st["delivered"]["17-12-2026/ManualCreation"]["count"] == 4
    raw = json.dumps(st)
    assert "folders" not in st and "drive.google.com" not in raw and man_id not in raw   # no ids in the public repo
    posted = json.loads((tmp_path / "posted.json").read_text())
    assert {"abcdefghijk", "ZYXWVUTSRQP"} <= set(posted["video_ids"])


def test_daily_run_never_reuses_posted_sources(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {"drive_daily_count": 9})
    (tmp_path / "posted.json").write_text(json.dumps({"video_ids": ["usedusedXXX"]}))
    seen = {}

    def cands(cfg, used, log=print):
        seen["used"] = set(used)
        return [V("a1234567890", 20), V("b1234567890", 20)]
    monkeypatch.setattr(dd, "_auto_candidates", cands)
    monkeypatch.setattr(dd, "_render", _fake_render)
    fake = FakeDrive()
    rc = dd.run(_args(date="17-12-2026"), log=lambda m: None, drive_factory=lambda: _drive(fake))
    assert rc == 0 and "usedusedXXX" in seen["used"]
    staged = tmp_path / "output" / "drive" / "17-12-2026"
    assert len(list(staged.glob("*.mp4"))) == 9
    assert "ManualCreation" not in [f["name"] for f in fake.files.values()]


def test_drive_failure_keeps_clips_and_queues_retry(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {})
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setattr(dd, "_auto_candidates", lambda cfg, used, log=print: [V("a1234567890", 60)])
    monkeypatch.setattr(dd, "_render", _fake_render)

    def broken():
        raise gdrive.DriveError("Drive API POST failed (HTTP 500).", 500)
    logs = []
    rc = dd.run(_args(date="17-12-2026", count=2), log=logs.append, drive_factory=broken)
    assert rc == 1
    assert len(list((tmp_path / "output" / "drive" / "17-12-2026").glob("*.mp4"))) == 2
    st = json.loads((tmp_path / "drive_state.json").read_text())
    assert st["pending"][0]["artifact"] == "shorts-17-12-2026"
    assert st["pending"][0]["reason"] == "Drive API error HTTP 500"
    # next run: the staged files are still there (or come from the artifact) -> delivered
    fake = FakeDrive()
    done = dd.retry_pending(st, drive=_drive(fake), log=lambda m: None, fetch=lambda n, d: False)
    assert done == 1 and st["pending"] == []
    assert st["delivered"]["17-12-2026"]["count"] == 2


def test_scheduled_run_skips_when_drive_off_or_already_done(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {"drive_enabled": False})
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setattr(dd, "_auto_candidates", lambda *a, **k: pytest.fail("should not search"))
    logs = []
    assert dd.run(_args(date="17-12-2026"), log=logs.append) == 0
    assert any("OFF" in m for m in logs)
    _env(tmp_path, monkeypatch, {"drive_enabled": True})
    (tmp_path / "drive_state.json").write_text(json.dumps({"delivered": {"17-12-2026": {"count": 9}}}))
    logs.clear()
    assert dd.run(_args(date="17-12-2026"), log=logs.append) == 0
    assert any("already in Google Drive" in m for m in logs)


def test_names_output_for_workflow(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {"keep_artifacts": False})
    out = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    assert dd.main(["names", "--mode", "manual", "--date", "17-12-2026"]) == 0
    text = out.read_text()
    assert "artifact=shorts-manual-17-12-2026-77" in text
    assert "drive_path=Clipper/17-12-2026/ManualCreation" in text
    assert "keep_artifacts=false" in text


# ---------------------------------------------------------------- minutes + storage
import record_minutes as rm  # noqa: E402


def _staged(tmp_path, monkeypatch, cfg, n=3, size=1000):
    _env(tmp_path, monkeypatch, cfg)
    monkeypatch.setenv("SHORTS_ARTIFACT_OUT", str(tmp_path / "output" / "artifact"))
    d = tmp_path / "output" / "drive" / "17-12-2026"
    d.mkdir(parents=True)
    for i in range(n):
        (d / f"shorts_{i + 1}.mp4").write_bytes(b"v" * size)
        (d / f"shorts_{i + 1}_details.txt").write_text("details")
    (d / "credits.txt").write_text("credits")


def test_artifact_off_preview_full_and_budget(tmp_path, monkeypatch):
    _staged(tmp_path, monkeypatch, {"artifact_mode": "off"})
    assert dd.build_artifact("17-12-2026", False, log=lambda m: None, existing=0)["upload"] is False

    def fake_preview(src, dst):
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"p" * 10)
        return True
    monkeypatch.setattr(dd, "make_preview", fake_preview)
    (tmp_path / "autopilot.json").write_text(json.dumps({"artifact_mode": "preview"}))
    r = dd.build_artifact("17-12-2026", False, log=lambda m: None, existing=0)
    assert r["upload"] and r["mode"] == "preview" and r["bytes"] < 3000
    (tmp_path / "autopilot.json").write_text(json.dumps({"artifact_mode": "full", "artifact_budget_mb": 50}))
    logs = []
    r = dd.build_artifact("17-12-2026", False, log=logs.append, existing=49_999_000)
    assert r["upload"] is False and any("skipped" in m for m in logs)


def test_artifact_forced_full_when_drive_failed(tmp_path, monkeypatch):
    _staged(tmp_path, monkeypatch, {"artifact_mode": "off"})
    (tmp_path / "drive_state.json").write_text(json.dumps({"pending": [{"artifact": "shorts-17-12-2026"}]}))
    r = dd.build_artifact("17-12-2026", False, log=lambda m: None, existing=10**12)
    assert r["upload"] and r["mode"] == "full"
    art = tmp_path / "output" / "artifact" / "17-12-2026"
    assert [p.name for p in dd.short_videos(art)] == ["shorts_1.mp4", "shorts_2.mp4", "shorts_3.mp4"]
    assert (art / "shorts_3_details.txt").is_file()


def test_runner_tuning_fast_whisper_and_window(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    opt = SimpleNamespace(whisper_model="small", start=None, end=None)
    dd.tune_for_runner(opt, V("a", 90), {"runner_whisper_model": "base", "drive_max_minutes": 45}, log=lambda m: None)
    assert opt.whisper_model == "base" and opt.start == 60 and opt.end == 60 + 45 * 60
    opt2 = SimpleNamespace(whisper_model="small", start=None, end=None)
    dd.tune_for_runner(opt2, V("b", 20), {"runner_whisper_model": "tiny", "drive_max_minutes": 45}, log=lambda m: None)
    assert opt2.whisper_model == "tiny" and opt2.start is None


def test_auto_candidates_prefer_short_sources(monkeypatch):
    from shorts_creator import ccsearch
    calls = []

    def fake(**kw):
        calls.append(kw["max_minutes"])
        return {"videos": [V("s1", 30)] if kw["max_minutes"] <= 45 else [V("s1", 30), V("l1", 80), V("l2", 70)]}
    monkeypatch.setattr(ccsearch, "candidates", fake)
    vids = dd._auto_candidates({"max_minutes": 90, "drive_max_minutes": 45}, set(), log=lambda m: None)
    assert calls == [45, 90]
    assert [v["id"] for v in vids] == ["s1", "l1", "l2"]


def test_minutes_running_total_and_projection():
    now = datetime(2026, 12, 10, 1, 0, tzinfo=timezone.utc)
    st = {}
    for _ in range(10):
        rm.add_run(st, "Daily Drive shorts", 35, now)
    p = rm.projection(st, now)
    assert p["used"] == 350 and p["projected"] == 1085 and not p["over"]
    rm.add_run(st, "Daily shorts", 400, now)
    assert rm.projection(st, now)["over"]
    assert "projected month" in rm.summary_line(35, p)
    merged = rm.merge_files([])
    assert merged == {"months": {}}
