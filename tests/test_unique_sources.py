"""Daily runs always use unique long videos: within a run, across days, across both repos."""
import json

from shorts_creator import daily_drive as dd, shared_state as ss


def V(i):
    return {"id": i, "title": i, "duration_sec": 1200, "score": 10}


class FakeDrive:
    def __init__(self, files=None, fail=False):
        self.files = dict(files or {})
        self.fail = fail

    def find_or_create(self, name, parent="root"):
        if self.fail:
            raise RuntimeError("drive down")
        return f"{parent}/{name}"

    def find_file(self, name, parent):
        if self.fail:
            raise RuntimeError("drive down")
        return name if name in self.files else ""

    def download_text(self, fid):
        return self.files[fid]

    def upsert_text(self, text, parent, name, mime="application/json"):
        self.files[name] = text
        return name


def test_shared_registry_merges_both_repos():
    d = FakeDrive({"used_sources.json": json.dumps({"ids": {"aaaaaaaaaaa": {"at": "2026-12-16T00:00:00+00:00"}}})})
    sh = ss.Shared(d, log=lambda m: None)
    merged = ss.merged_used({"bbbbbbbbbbb"}, sh, log=lambda m: None)
    assert merged == {"aaaaaaaaaaa", "bbbbbbbbbbb"}
    sh.add_used(["ccccccccccc"], kind="manual", verify=False)
    assert "ccccccccccc" in json.loads(d.files["used_sources.json"])["ids"]
    assert sh.used_dates()["aaaaaaaaaaa"] == "16-12-2026"


def test_drive_error_falls_back_to_local_state():
    sh = ss.Shared(FakeDrive(fail=True), log=lambda m: None)
    logs = []
    merged = ss.merged_used({"local000001"}, sh, log=logs.append)
    assert merged == {"local000001"}
    assert any("local state" in m for m in logs)


def test_other_repo_scheduled_run_exits(monkeypatch):
    d = FakeDrive({"settings.json": json.dumps({"daily_runner": "private"})})
    sh = ss.Shared(d, log=lambda m: None)
    monkeypatch.setenv("REPO_VISIBILITY", "public")
    assert ss.should_run_scheduled(sh, {"daily_runner": "public"}, log=lambda m: None) is False
    monkeypatch.setenv("REPO_VISIBILITY", "private")
    assert ss.should_run_scheduled(sh, {}, log=lambda m: None) is True
    # Drive unreadable: the repo's own config decides
    bad = ss.Shared(FakeDrive(fail=True), log=lambda m: None)
    monkeypatch.setenv("REPO_VISIBILITY", "public")
    assert ss.should_run_scheduled(bad, {"daily_runner": "private"}, log=lambda m: None) is False


def test_distinct_within_run_and_never_used():
    out = dd._distinct([V("a"), V("a"), V("b"), V("used")], {"used"})
    assert [v["id"] for v in out] == ["a", "b"]


def test_widen_search_instead_of_reuse(monkeypatch):
    from shorts_creator import ccsearch
    calls = []

    def fake(**kw):
        calls.append((kw.get("window_days"), kw.get("min_views"), kw.get("max_minutes")))
        if kw.get("window_days", 30) >= 60:
            return {"videos": [V("old1"), V("new1"), V("new1")]}
        return {"videos": [V("old1")]}     # filtered out below because it is used
    monkeypatch.setattr(ccsearch, "candidates", lambda **kw: {"videos": [v for v in fake(**kw)["videos"] if v["id"] not in kw["used"]]})
    logs = []
    vids = dd._auto_candidates({"window_days": 30, "min_views": 50000, "max_minutes": 90, "drive_max_minutes": 45},
                               {"old1"}, log=logs.append)
    assert [v["id"] for v in vids] == ["new1"]
    assert any("widening" in m for m in logs)
    assert any(w >= 60 for w, _, _ in calls)


def test_nothing_unused_returns_empty_not_reuse(monkeypatch):
    from shorts_creator import ccsearch
    monkeypatch.setattr(ccsearch, "candidates", lambda **kw: {"videos": []})
    logs = []
    assert dd._auto_candidates({"window_days": 30, "min_views": 1000}, {"x"}, log=logs.append) == []
    assert any("never" in m or "Nothing is reused" in m for m in logs)


def test_manual_artifacts_only_when_drive_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("SHORTS_DRIVE_STATE", str(tmp_path / "drive_state.json"))
    monkeypatch.setenv("SHORTS_DRIVE_OUT", str(tmp_path / "drive"))
    monkeypatch.setenv("SHORTS_ARTIFACT_OUT", str(tmp_path / "artifact"))
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    date = "17-12-2026"
    src = dd.stage_dir(date, True)
    src.mkdir(parents=True)
    (src / "shorts_1.mp4").write_bytes(b"x" * 100)
    r = dd.build_artifact(date, True, log=lambda m: None, existing=0)
    assert r["upload"] is False                      # delivered manual run: no artifact
    art = dd.artifact_name(date, True, "77")
    dd.save_state({"delivered": {}, "pending": [{"date": date, "manual": True, "artifact": art}]})
    r = dd.build_artifact(date, True, log=lambda m: None, existing=0)
    assert r["upload"] is True                       # failed delivery: temporary retry copy


def test_prune_removes_manual_artifacts_but_keeps_pending():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github" / "scripts"))
    import prune_artifacts as pr
    arts = [{"id": 1, "name": "shorts-manual-17-12-2026-1", "created_at": "1", "expired": False},
            {"id": 2, "name": "shorts-manual-17-12-2026-2", "created_at": "2", "expired": False},
            {"id": 3, "name": "shorts-17-12-2026", "created_at": "3", "expired": False}]
    gone = {a["id"] for a in pr.select_to_delete(arts, 3, {"shorts-manual-17-12-2026-2"})}
    assert gone == {1}
