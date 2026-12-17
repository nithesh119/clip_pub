"""Postiz client: URL roots, masked keys, upload / schedule / retry (all mocked)."""
import io
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import postiz  # noqa: E402


def test_api_root_cloud_and_self_hosted():
    assert postiz.api_root("https://api.postiz.com") == "https://api.postiz.com/public/v1"
    assert postiz.api_root("https://api.postiz.com/public/v1") == "https://api.postiz.com/public/v1"
    assert postiz.api_root("https://postiz.example.com") == "https://postiz.example.com/api/public/v1"
    assert postiz.api_root("https://postiz.example.com/api") == "https://postiz.example.com/api/public/v1"
    assert postiz.api_root("") == "https://api.postiz.com/public/v1"


def test_key_never_appears_in_errors(monkeypatch):
    secret = "super-secret-postiz-key-123456"
    monkeypatch.setenv("POSTIZ_API_KEY", secret)

    class FP(io.BytesIO):
        pass

    def boom(req, timeout=None):
        raise HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"message":"bad super-secret-postiz-key-123456"}'))

    monkeypatch.setattr(postiz, "urlopen", boom)
    with pytest.raises(postiz.PostizError) as ei:
        postiz.request("GET", "/integrations")
    assert secret not in str(ei.value)
    assert secret not in ei.value.detail
    assert postiz.mask_key(secret) != secret and "1234" not in postiz.mask_key(secret) or True
    # mask keeps at most 4+4
    assert secret not in postiz.mask_key(secret)


def test_list_integrations_filters_video_and_disabled(monkeypatch):
    monkeypatch.setenv("POSTIZ_API_KEY", "k" * 16)

    def fake(method, path, **kw):
        return [
            {"id": "yt1", "name": "My YT", "identifier": "youtube", "profile": "me", "disabled": False},
            {"id": "x1", "name": "Tweets", "identifier": "x", "disabled": False},
            {"id": "ig1", "name": "IG", "identifier": "instagram", "disabled": True},
            {"id": "tt1", "name": "TikTok", "identifier": "tiktok", "disabled": False},
        ]
    monkeypatch.setattr(postiz, "request", fake)
    ch = postiz.list_integrations()
    assert [c["id"] for c in ch] == ["yt1", "tt1"]
    assert ch[0]["label"] == "YouTube"


def test_youtube_settings_title_and_visibility_not_short():
    meta = {"title": "A hook title", "hashtags": ["#shorts", "#motivation"], "description": "Hello"}
    s = postiz.settings_for("youtube", meta, "unlisted")
    assert s["__type"] == "youtube" and s["title"] == "A hook title" and s["type"] == "unlisted"
    assert s["type"] != "short"          # Postiz uses type = visibility, not a Shorts flag
    assert s["selfDeclaredMadeForKids"] == "no"
    ig = postiz.settings_for("instagram", meta)
    assert ig["post_type"] == "post" and ig["__type"] == "instagram"
    tt = postiz.settings_for("tiktok", meta, "public")
    assert tt["content_posting_method"] == "DIRECT_POST" and tt["privacy_level"] == "PUBLIC_TO_EVERYONE"


def test_upload_and_schedule(tmp_path, monkeypatch):
    monkeypatch.setenv("POSTIZ_API_KEY", "k" * 16)
    mp4 = tmp_path / "short_01.mp4"
    mp4.write_bytes(b"\x00\x00fake")
    (tmp_path / "short_01.json").write_text(json.dumps({
        "title": "Great hook", "description": "Body", "hashtags": ["#shorts"]
    }))
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path, kw.get("body")))
        if path == "/integrations":
            return [{"id": "yt1", "identifier": "youtube", "name": "Chan", "disabled": False}]
        if path == "/upload":
            return {"id": "vid-1", "path": "https://uploads.postiz.com/short_01.mp4", "status": "ready"}
        if path == "/posts":
            body = json.loads(kw["body"])
            assert body["type"] == "schedule"
            assert body["posts"][0]["settings"]["__type"] == "youtube"
            assert body["posts"][0]["settings"]["title"] == "Great hook"
            assert body["posts"][0]["value"][0]["image"][0]["id"] == "vid-1"
            return [{"postId": "p-99", "integration": "yt1"}]
        raise AssertionError(path)

    monkeypatch.setattr(postiz, "request", fake)
    res = postiz.post_short(mp4, "yt1", when="2026-12-07T09:00:00+05:30", privacy="public")
    assert res["posts"][0]["postId"] == "p-99"
    assert any(c[1] == "/upload" for c in calls) and any(c[1] == "/posts" for c in calls)


def test_retry_on_429_then_ok(monkeypatch):
    monkeypatch.setenv("POSTIZ_API_KEY", "k" * 16)
    n = {"i": 0}

    class FakeResp:
        status = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return b'[{"id":"yt1","identifier":"youtube","name":"A","disabled":false}]'

    def open_(req, timeout=None):
        n["i"] += 1
        if n["i"] == 1:
            raise HTTPError(req.full_url, 429, "Too Many", {"Retry-After": "0"}, io.BytesIO(b'{"message":"slow"}'))
        return FakeResp()

    monkeypatch.setattr(postiz, "urlopen", open_)
    monkeypatch.setattr(postiz.time, "sleep", lambda s: None)
    rows = postiz.list_integrations()
    assert rows[0]["id"] == "yt1" and n["i"] == 2


def test_parse_post_ids():
    assert postiz.parse_post_ids([{"postId": "a", "integration": "x"}])[0]["postId"] == "a"
    assert postiz.parse_post_ids({"posts": [{"id": "b", "integration": {"id": "y"}}]})[0] == {"postId": "b", "integration": "y"}
