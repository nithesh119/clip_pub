"""Creative Commons viral search: licence verification, filters, scoring, attribution."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import ccsearch, metadata as metamod  # noqa: E402

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def _item(vid, *, title="A useful talk about work", channel="TEDx", channel_id="UC1",
          license="creativeCommon", views=200_000, likes=4000, comments=200,
          minutes=18, published_hours_ago=48, category="22", live="none",
          kids=False, age=False):
    pub = (NOW - timedelta(hours=published_hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    h, m = divmod(int(minutes), 60)
    dur = f"PT{h}H{m}M" if h else f"PT{m}M"
    return {
        "id": vid,
        "snippet": {"title": title, "channelTitle": channel, "channelId": channel_id,
                    "publishedAt": pub, "categoryId": category, "liveBroadcastContent": live,
                    "thumbnails": {"medium": {"url": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"}}},
        "statistics": {"viewCount": str(views), "likeCount": str(likes), "commentCount": str(comments)},
        "contentDetails": {"duration": dur, "contentRating": {"ytRating": "ytAgeRestricted"} if age else {}},
        "status": {"license": license, "madeForKids": kids, "privacyStatus": "public"},
    }


def _fetch(search_ids, items):
    def fetch(path, params):
        if path == "search":
            assert params.get("videoLicense") == "creativeCommon"
            assert params.get("type") == "video"
            return {"items": [{"id": {"videoId": i}} for i in search_ids]}
        if path == "videos":
            ids = params["id"].split(",")
            return {"items": [items[i] for i in ids if i in items]}
        raise AssertionError(path)
    return fetch


def test_licence_is_verified_not_trusted_from_search():
    items = {
        "good": _item("good"),
        "fake": _item("fake", license="youtube"),   # search said CC, videos.list says no
    }
    res = ccsearch.candidates(fetch=_fetch(["good", "fake"], items), key="k", used=set(),
                              use_cache=False, now=NOW, min_views=50_000)
    ids = [v["id"] for v in res["videos"]]
    assert ids == ["good"]
    assert any(s["id"] == "fake" and s["skip"].startswith("license=") for s in res["skipped"])


def test_filters_music_title_kids_age_length_views_used_blocklist():
    items = {
        "ok": _item("okXXXXXXXXX"),  # 11-char-ish
        "mus": _item("musXXXXXXXX", category="10", title="A calm piano lesson talk"),
        "mov": _item("movXXXXXXXX", title="The Official Trailer for a big film"),
        "kid": _item("kidXXXXXXXX", kids=True),
        "age": _item("ageXXXXXXXX", age=True),
        "shor": _item("shoXXXXXXXX", minutes=1),
        "long": _item("lonXXXXXXXX", minutes=200),
        "low": _item("lowXXXXXXXX", views=1000),
        "used": _item("usdXXXXXXXX"),
        "blk": _item("blkXXXXXXXX", channel="BlockedChan", channel_id="UCblock"),
    }
    # ids must be unique keys; YouTube ids are 11 chars but our helper doesn't care
    res = ccsearch.candidates(fetch=_fetch(list(items), items), key="k", used={"usdXXXXXXXX"},
                              blocklist=["UCblock"], use_cache=False, now=NOW, min_views=50_000)
    assert [v["id"] for v in res["videos"]] == ["okXXXXXXXXX"]
    why = {s["id"]: s["skip"] for s in res["skipped"]}
    assert "Music" in why["musXXXXXXXX"]
    assert "title" in why["movXXXXXXXX"]
    assert "kids" in why["kidXXXXXXXX"]
    assert "age-restricted" in why["ageXXXXXXXX"]
    assert "length" in why["shoXXXXXXXX"] and "length" in why["lonXXXXXXXX"]
    assert "views" in why["lowXXXXXXXX"]
    assert "already used" in why["usdXXXXXXXX"]
    assert "blocklisted" in why["blkXXXXXXXX"]


def test_scoring_views_per_hour_and_engagement():
    # same views, newer = higher vph
    new = ccsearch._from_video_item(_item("new", views=100_000, published_hours_ago=10, likes=0, comments=0), NOW)
    old = ccsearch._from_video_item(_item("old", views=100_000, published_hours_ago=100, likes=0, comments=0), NOW)
    assert new["views_per_hour"] > old["views_per_hour"] and new["score"] > old["score"]
    # engagement boosts a same-age, same-view video
    quiet = ccsearch._from_video_item(_item("q", views=100_000, published_hours_ago=10, likes=0, comments=0), NOW)
    loud = ccsearch._from_video_item(_item("l", views=100_000, published_hours_ago=10, likes=20_000, comments=5_000), NOW)
    assert loud["engagement"] > quiet["engagement"] and loud["score"] > quiet["score"]


def test_quota_logged_few_search_calls():
    items = {"aaaaaaaaaaa": _item("aaaaaaaaaaa")}
    logs = []
    res = ccsearch.candidates(fetch=_fetch(["aaaaaaaaaaa"], items), key="k", used=set(),
                              use_cache=False, now=NOW, max_search_calls=3, log=logs.append)
    # 3 search * 100 + 1 videos.list * 1
    assert res["quota"] == 301
    assert any("100" in c or "search" in c for c in res["calls"])
    assert "API units" in res["message"]


def test_pick_skips_used_and_returns_best():
    items = {
        "slow": _item("slowXXXXXXX", views=60_000, published_hours_ago=200),
        "hot": _item("hotXXXXXXXX", views=500_000, published_hours_ago=20),
        "used": _item("usedXXXXXXX", views=9_000_000, published_hours_ago=5),
    }
    v = ccsearch.pick({"usedXXXXXXX"}, fetch=_fetch(list(items), items), key="k",
                      use_cache=False, now=NOW, log=lambda *_: None)
    assert v["id"] == "hotXXXXXXXX"


def test_attribution_line_and_meta_fields():
    src = {"id": "dQw4w9wgXcQ", "title": "Talk: How to start", "channel": "TEDxYouth",
           "url": "https://www.youtube.com/watch?v=dQw4w9wgXcQ", "license": "creativeCommon"}
    line = ccsearch.attribution_line(src)
    assert line == 'Courtesy: "Talk: How to start" by TEDxYouth (CC BY) https://youtu.be/dQw4w9wgXcQ'
    desc = metamod.ensure_attribution("A short summary of the idea.", src)
    assert line in desc
    # idempotent
    assert metamod.ensure_attribution(desc, src) == desc
    m = metamod.normalize({"title": "Hook", "description": "Hi", "hashtags": ["#shorts"],
                           "source_video_id": "dQw4w9wgXcQ", "source_title": "Talk: How to start",
                           "source_channel": "TEDxYouth",
                           "source_url": "https://www.youtube.com/watch?v=dQw4w9wgXcQ",
                           "source_license": "creativeCommon"})
    assert m["source_video_id"] == "dQw4w9wgXcQ"
    assert "CC BY" in m["description"] and "TEDxYouth" in m["description"]


def test_iso_duration_and_id_from_url():
    assert ccsearch.parse_iso_duration("PT1H2M3S") == 3723
    assert ccsearch.parse_iso_duration("PT15M") == 900
    assert ccsearch.video_id_from_url("https://www.youtube.com/watch?v=dQw4w9wgXcQ") == "dQw4w9wgXcQ"
    assert ccsearch.video_id_from_url("https://youtu.be/dQw4w9wgXcQ") == "dQw4w9wgXcQ"
