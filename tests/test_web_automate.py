"""Local UI inject + Postiz / CC / autopilot API routes (mocked network)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient


@pytest.fixture
def app(monkeypatch, tmp_path):
    import webapp
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "state").mkdir()
    # copy example so load_config works
    src = Path(__file__).resolve().parents[1] / "config" / "autopilot.json.example"
    (tmp_path / "config" / "autopilot.json.example").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    out = tmp_path / "output" / "job"
    out.mkdir(parents=True)
    mp4 = out / "short_01.mp4"
    mp4.write_bytes(b"\x00\x00fake")
    (out / "short_01.json").write_text(
        json.dumps({"title": "Hello world video title ok", "description": "A description.",
                    "hashtags": ["#a"], "source_video_id": "AAAAAAAAAAA",
                    "source_title": "Orig", "source_channel": "Chan",
                    "source_url": "https://www.youtube.com/watch?v=AAAAAAAAAAA",
                    "source_license": "creativeCommon"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(webapp, "OUT", (tmp_path / "output").resolve())
    local = TestClient(webapp.app, base_url="http://127.0.0.1:8000")
    return webapp, local, mp4


def test_page_has_post_via_and_cc_source(app):
    webapp, _, _ = app
    page = webapp.PAGE
    assert "id=\"t-auto\"" in page
    assert "Creative Commons search (default)" in page
    assert "Preview candidates" in page
    assert "class=pvia" in page
    assert "id=\"bvia\"" in page
    # existing features still present
    assert "id=\"t-find\"" in page
    assert "Post now" in page


def test_autopilot_config_roundtrip(app):
    _, cl, _ = app
    r = cl.get("/api/autopilot/config")
    assert r.status_code == 200
    assert r.json()["config"]["source"] == "cc"
    r = cl.post("/api/autopilot/config", json={
        "source": "cc", "topics": "science", "min_views": 80000, "window_days": 14,
        "blocklist": "UCabc\nUCdef", "times": "09:00, 18:00",
    })
    assert r.status_code == 200
    cfg = r.json()["config"]
    assert cfg["topics"] == "science"
    assert cfg["min_views"] == 80000
    assert cfg["blocklist"] == ["UCabc", "UCdef"]
    assert cfg["times"] == ["09:00", "18:00"]
    saved = json.loads((Path("config") / "autopilot.json").read_text(encoding="utf-8"))
    assert saved["topics"] == "science"


def test_cc_candidates_mocked(app, monkeypatch):
    _, cl, _ = app
    from shorts_creator import ccsearch, autopilot as ap

    def fake(**kw):
        return {"videos": [{
            "id": "VIDVIDVID11", "title": "A great talk", "channel": "Edu",
            "views": 120000, "license": "creativeCommon",
            "url": "https://www.youtube.com/watch?v=VIDVIDVID11", "thumbnail": "",
        }], "quota": {"used": 101, "searches": 1}}

    monkeypatch.setattr(ccsearch, "candidates", lambda **kw: fake(**kw))
    monkeypatch.setattr(ap, "used_ids", lambda: {"OLD"})
    r = cl.get("/api/cc_candidates?topics=talk&min_views=50000")
    assert r.status_code == 200
    d = r.json()
    assert d["videos"][0]["license"] == "creativeCommon"
    assert d["videos"][0]["views"] == 120000
    assert d["quota"]["used"] == 101


def test_postiz_status_and_post(app, monkeypatch):
    webapp, cl, mp4 = app
    from shorts_creator import postiz as pz

    monkeypatch.setattr(pz, "configured", lambda: True)
    monkeypatch.setattr(pz, "status", lambda: {"configured": True, "ok": True, "channels": 2})
    monkeypatch.setattr(pz, "list_integrations", lambda: [
        {"id": "ch1", "name": "My YT", "identifier": "youtube", "label": "YouTube"},
    ])

    def fake_post(path, channels, **kw):
        return {"file": str(path), "posts": [{"postId": "p1", "integration": "ch1"}], "type": "now"}

    monkeypatch.setattr(pz, "post_short", fake_post)
    assert cl.get("/api/postiz/status").json()["ok"] is True
    assert cl.get("/api/postiz/channels").json()["channels"][0]["id"] == "ch1"
    rel = str(mp4.relative_to(webapp.OUT)).replace("\\", "/")
    r = cl.post("/api/postiz/post", json={"path": rel, "channels": ["ch1"], "privacy": "public"})
    assert r.status_code == 200
    assert r.json()["posts"][0]["postId"] == "p1"
