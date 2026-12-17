"""Direct YouTube autopilot: via selection, runner credentials, invalid_grant, quota carry-over."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shorts_creator import autopilot as ap  # noqa: E402
from shorts_creator import youtube as yt  # noqa: E402
from shorts_creator.ytqueue import UploadQueue  # noqa: E402


def test_via_defaults_to_youtube_and_postiz_falls_back_without_key(monkeypatch):
    monkeypatch.delenv("POSTIZ_API_KEY", raising=False)
    monkeypatch.setattr(ap.postiz, "configured", lambda: False)
    assert ap.resolve_via(None, log=lambda m: None) == "youtube"
    assert ap.resolve_via("", log=lambda m: None) == "youtube"
    assert ap.resolve_via("postiz", log=lambda m: None) == "youtube"
    monkeypatch.setattr(ap.postiz, "configured", lambda: True)
    assert ap.resolve_via("postiz", log=lambda m: None) == "postiz"


def test_config_via_used_when_flag_absent(tmp_path, monkeypatch):
    cfg = tmp_path / "autopilot.json"
    cfg.write_text(json.dumps({"via": "youtube", "preset": "Mine"}), encoding="utf-8")
    monkeypatch.setenv("SHORTS_AUTOPILOT_FILE", str(cfg))
    args = ap.build_parser().parse_args([])
    assert args.via is None
    args = ap.merge_config(args)
    assert args.via == "youtube"
    args2 = ap.build_parser().parse_args(["--via", "postiz"])
    args2 = ap.merge_config(args2)
    assert args2.via == "postiz"   # explicit flag wins over config


def test_runner_credentials_from_env(monkeypatch):
    monkeypatch.setenv("YT_REFRESH_TOKEN", "refresh-abc")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret-xyz")
    creds = yt.runner_env_credentials(fetch_dashboard=False)
    assert creds is not None
    assert creds.refresh_token == "refresh-abc"
    assert creds.client_id == "client-id.apps.googleusercontent.com"
    assert creds.token_uri == "https://oauth2.googleapis.com/token"
    assert "https://www.googleapis.com/auth/youtube.upload" in (creds.scopes or [])


def test_runner_credentials_missing_client(monkeypatch):
    monkeypatch.setenv("YT_REFRESH_TOKEN", "refresh-abc")
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    with pytest.raises(yt.NotConnected) as ei:
        yt.runner_env_credentials(fetch_dashboard=False)
    assert "GOOGLE_CLIENT_ID" in str(ei.value)


def test_invalid_grant_message(monkeypatch):
    class RefreshError(Exception):
        pass

    err = RefreshError("('invalid_grant: Token has been expired or revoked.', {})")
    kind, msg = yt.classify_error(err)
    # class name must be RefreshError for classify
    assert kind == "auth"
    assert "Reconnect YouTube in the dashboard" in msg
    assert "In production" in msg


def test_category_from_short_json():
    body = yt.video_body({"title": "Hello title here", "description": "Desc", "hashtags": ["#fun"],
                          "categoryId": "27"}, privacy="public", publish_at="2026-12-09T03:30:00Z")
    assert body["snippet"]["categoryId"] == "27"
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == "2026-12-09T03:30:00Z"
    assert "fun" in body["snippet"]["tags"]


def _clip(folder: Path, name: str) -> Path:
    mp4 = folder / name
    mp4.write_bytes(b"fake-mp4")
    mp4.with_suffix(".json").write_text(json.dumps({
        "title": "A short title", "description": "Body", "hashtags": ["#cc"],
        "source_license": "creativeCommon", "source_title": "Orig", "source_channel": "Chan",
        "source_url": "https://www.youtube.com/watch?v=src12345678",
    }), encoding="utf-8")
    mp4.with_name(mp4.stem + "_cover.jpg").write_bytes(b"jpg")
    return mp4


def test_quota_carry_over_uploads_carried_first(tmp_path, monkeypatch):
    monkeypatch.setenv("SHORTS_YT_QUEUE_FILE", str(tmp_path / "yt_queue.json"))
    monkeypatch.setenv("SHORTS_YT_CARRY_DIR", str(tmp_path / "yt_carry"))
    q = UploadQueue(tmp_path / "yt_queue.json", cap=1)
    old = _clip(tmp_path, "old_short.mp4")
    new = _clip(tmp_path, "new_short.mp4")
    it_old = q.add(str(old), publish_at="2026-12-10T03:30:00Z", title="old")
    ap.mark_carried(q)
    q.add(str(new), publish_at="2026-12-09T03:30:00Z", title="new")  # earlier slot, but newer item

    order = []

    def uploader(item, meta):
        order.append(Path(item["file"]).name)
        return "yt_" + Path(item["file"]).stem

    reason = ap.upload_youtube_queue(q, log=lambda m: None, uploader=uploader)
    assert reason == "quota"
    assert order == ["old_short.mp4"], order   # carried-over first, and daily cap 1 stops the rest

    ap.persist_carry(q, log=lambda m: None)
    saved = json.loads((tmp_path / "yt_queue.json").read_text(encoding="utf-8"))
    pending = [i for i in saved["items"] if i["status"] == "pending"]
    assert len(pending) == 1
    assert pending[0]["title"] == "new"
    carry_files = list((tmp_path / "yt_carry").glob("*.mp4"))
    assert len(carry_files) == 1
    assert carry_files[0].with_suffix(".json").is_file()

    # next quota day: carried item uploads
    q2 = UploadQueue(tmp_path / "yt_queue.json", cap=1)
    with q2.lock:
        q2.state["quota"] = {"day": "", "count": 0, "blocked": False}
        q2.save()
    order.clear()
    reason = ap.upload_youtube_queue(q2, log=lambda m: None, uploader=uploader)
    assert order and order[0].endswith(".mp4")
    done = [i for i in q2.items() if i.get("video_id")]
    assert done


def test_quota_exceeded_keeps_item_pending(tmp_path):
    q = UploadQueue(tmp_path / "q.json", cap=6)
    f = _clip(tmp_path, "short_01.mp4")
    q.add(str(f), title="x")

    class HttpError(Exception):
        def __init__(self):
            self.resp = type("R", (), {"status": 403})()
            self.content = json.dumps({"error": {"errors": [{"reason": "quotaExceeded"}], "message": "quota"}}).encode()

    def uploader(item, meta):
        raise HttpError()

    reason = q.process_one(uploader)
    assert reason == "quota"
    assert q.items()[0]["status"] == "pending"
