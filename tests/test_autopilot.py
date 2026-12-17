"""Autopilot: CC is the default source, channel list is optional, used ids are skipped, state is recorded."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import autopilot as ap  # noqa: E402
from shorts_creator import ccsearch  # noqa: E402


def test_default_source_is_cc(tmp_path, monkeypatch):
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    picked = {}

    def fake_pick(used, **kw):
        picked["used"] = set(used)
        picked["kw"] = kw
        return {"id": "newVideo111", "url": "https://www.youtube.com/watch?v=newVideo111",
                "title": "A CC talk", "channel": "TEDx", "license": "creativeCommon"}

    monkeypatch.setattr(ccsearch, "pick", fake_pick)
    v = ap.pick_video("viral", used={"oldVideo000"}, source="cc", topics="motivation")
    assert v["id"] == "newVideo111"
    assert "oldVideo000" in picked["used"]
    assert picked["kw"]["topics"] == "motivation"


def test_dedupe_from_posted_json(tmp_path, monkeypatch):
    st = {"video_ids": ["aaa"], "videos": [{"video_id": "bbb"}]}
    p = tmp_path / "posted.json"
    p.write_text(json.dumps(st))
    monkeypatch.setenv("SHORTS_STATE_FILE", str(p))
    assert ap.used_ids() == {"aaa", "bbb"}
    seen = {}

    def fake_pick(used, **kw):
        seen["used"] = set(used)
        raise ccsearch.CCSearchError("No unused Creative Commons videos passed the filters.")

    monkeypatch.setattr(ccsearch, "pick", fake_pick)
    with pytest.raises(SystemExit) as ei:
        ap.pick_video("viral", ap.used_ids(), source="cc")
    assert "aaa" in seen["used"] and "bbb" in seen["used"]
    assert "No unused" in str(ei.value)


def test_record_writes_ids_and_post_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    state = ap.load_state()
    video = {"id": "vidCC11111", "url": "https://www.youtube.com/watch?v=vidCC11111",
             "title": "Talk", "channel": "TEDx", "_picked": "cc-viral"}
    clips = [{"file": "short_01.mp4", "title": "Hook", "post_ids": ["p1"], "channel_ids": ["yt1"],
              "publish_at": "2026-12-07T03:30:00Z", "via": "postiz"}]
    ap._record(state, video, tmp_path, clips, "postiz")
    got = json.loads((tmp_path / "posted.json").read_text())
    assert "vidCC11111" in got["video_ids"]
    assert got["videos"][0]["clips"][0]["post_ids"] == ["p1"]
    assert got["videos"][0]["video_id"] == "vidCC11111"


def test_channels_source_still_available(monkeypatch):
    """The curated list is optional and must still work when --source channels."""
    monkeypatch.setattr(ap.chmod, "load", lambda: {"channels": [{"name": "Hormozi", "url": "https://www.youtube.com/@AlexHormozi"}]})

    def fake_videos(url, limit=30):
        return {"channel": "Hormozi", "latest": [{"id": "fresh000001", "title": "New", "url": "https://youtu.be/fresh000001",
                                                   "channel": "Hormozi", "timestamp": 200, "views_per_hour": 10}],
                "viral": [{"id": "viral000001", "title": "Hot", "url": "https://youtu.be/viral000001",
                           "channel": "Hormozi", "timestamp": 100, "views_per_hour": 99}]}
    monkeypatch.setattr(ap.chmod, "channel_videos", fake_videos)
    v = ap.pick_video("viral", used=set(), source="channels")
    assert v["id"] == "viral000001"
    v2 = ap.pick_video("latest", used={"viral000001"}, source="channels")
    assert v2["id"] == "fresh000001"
