"""Daily Drive: English-only sources (setting), 9 shorts per run with single-video-first + top-up,
and YouTube links for manual creation."""
import json

import pytest

from shorts_creator import daily_drive as dd
from shorts_creator import daily_plan


def V(i, minutes=30, score=1.0, audio="", meta=""):
    return {"id": i, "title": f"Video {i}", "url": f"https://www.youtube.com/watch?v={i}", "duration_sec": minutes * 60,
            "score": score, "license": "creativeCommon", "audio_language": audio, "default_language": meta}


# ---------------------------------------------------------------- language
def test_drive_language_setting_defaults_to_english():
    assert daily_plan.normalize_config({})["drive_language"] == "en"
    assert daily_plan.normalize_config({"drive_language": ""})["drive_language"] == ""
    assert daily_plan.normalize_config({"drive_language": "HI"})["drive_language"] == "hi"
    assert daily_plan.normalize_config({"drive_language_mode": "strict"})["drive_language_mode"] == "strict"
    assert daily_plan.normalize_config({"drive_language_mode": "bogus"})["drive_language_mode"] == "declared"
    assert daily_plan.normalize_config({})["drive_daily_count"] == 9


def test_language_filter_rules():
    vids = [V("en_us", audio="en-US"), V("hindi", audio="hi"), V("undeclared"),
            V("meta_en", meta="en"), V("audio_wins", audio="hi", meta="en"), V("meta_hi", meta="hi")]
    kept = dd.language_filter(vids, "en", "declared")
    assert [v["id"] for v in kept] == ["en_us", "meta_en", "undeclared"]      # confirmed first, undeclared kept
    assert [v["id"] for v in dd.language_filter(vids, "en", "strict")] == ["en_us", "meta_en"]
    assert len(dd.language_filter(vids, "en", "any")) == 6
    assert len(dd.language_filter(vids, "", "declared")) == 6


def test_daily_candidates_use_drive_language_and_keep_unique(monkeypatch):
    from shorts_creator import ccsearch
    seen_lang = []

    def fake(**kw):
        seen_lang.append(kw.get("language"))
        pool = [V("hindividAAA", audio="hi"), V("usedengBBBB", audio="en"), V("englishCCCC", audio="en-GB"),
                V("nolangDDDDD")]
        return {"videos": [v for v in pool if v["id"] not in kw["used"]]}
    monkeypatch.setattr(ccsearch, "candidates", fake)
    vids = dd._auto_candidates({"drive_language": "en", "language": "hi"}, {"usedengBBBB"}, log=lambda m: None)
    assert [v["id"] for v in vids] == ["englishCCCC", "nolangDDDDD"]
    assert seen_lang and all(l == "en" for l in seen_lang)        # relevanceLanguage=en, not the autopilot language


# ---------------------------------------------------------------- single video first, total 9
def test_single_long_video_supplies_all_nine():
    plan = dd.plan_split(9, [V("bigvideo001", 60), V("other00002", 40), V("other00003", 40)])
    assert [(v["id"], n) for v, n in plan] == [("bigvideo001", 9)]


def test_short_videos_are_combined_to_nine():
    plan = dd.plan_split(9, [V("twenty_min1", 20), V("twenty_min2", 20), V("twelve_min3", 12)])
    assert len(plan) >= 2 and sum(n for _, n in plan) == 9


def _env(tmp_path, monkeypatch, cfg):
    c = tmp_path / "autopilot.json"
    c.write_text(json.dumps({"drive_enabled": False, **cfg}), encoding="utf-8")
    monkeypatch.setenv("SHORTS_AUTOPILOT_FILE", str(c))
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    monkeypatch.setenv("SHORTS_DRIVE_STATE", str(tmp_path / "drive_state.json"))
    monkeypatch.setenv("SHORTS_DRIVE_OUT", str(tmp_path / "output" / "drive"))
    monkeypatch.setenv("SHORTS_ARTIFACT_OUT", str(tmp_path / "artifact"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.delenv("SHORTS_RUN_STATUS", raising=False)
    monkeypatch.delenv("GDRIVE_REFRESH_TOKEN", raising=False)


def _render_limited(limits):
    calls = []

    def render(video, n, out, preset, log=print, progress=None, **kw):
        calls.append((video["id"], n))
        out.mkdir(parents=True, exist_ok=True)
        got = min(n, limits.get(video["id"], n))
        files = []
        for i in range(got):
            f = out / f"short_{i + 1:02d}.mp4"
            f.write_bytes(b"x")
            files.append(f)
        return files
    render.calls = calls
    return render


def test_daily_tops_up_to_nine_from_unused_videos(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {"drive_daily_count": 9})
    pool = [V("bigvideo001", 60), V("sparevid002", 30), V("sparevid003", 30)]
    monkeypatch.setattr(dd, "_auto_candidates", lambda cfg, used, log=print: [v for v in pool if v["id"] not in used])
    r = _render_limited({"bigvideo001": 5})        # the long video only yields 5 good shorts
    monkeypatch.setattr(dd, "_render", r)
    logs = []
    assert dd.run(dd.build_parser().parse_args(["--date", "18-12-2026"]), log=logs.append) == 0
    staged = tmp_path / "output" / "drive" / "18-12-2026"
    assert len(list(staged.glob("shorts_*.mp4"))) == 9
    assert r.calls[0] == ("bigvideo001", 9)         # single video tried for all 9 first
    assert len({c[0] for c in r.calls}) >= 2
    assert any("Top-up" in m for m in logs)


def test_daily_single_video_when_it_gives_nine(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {})
    pool = [V("bigvideo001", 60), V("sparevid002", 30)]
    monkeypatch.setattr(dd, "_auto_candidates", lambda cfg, used, log=print: pool)
    r = _render_limited({})
    monkeypatch.setattr(dd, "_render", r)
    assert dd.run(dd.build_parser().parse_args(["--date", "18-12-2026"]), log=lambda m: None) == 0
    assert r.calls == [("bigvideo001", 9)]


def test_shortfall_is_logged_and_nothing_reused(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {})
    (tmp_path / "posted.json").write_text(json.dumps({"video_ids": ["usedvid0001"]}))
    pool = [V("bigvideo001", 60), V("usedvid0001", 60)]
    monkeypatch.setattr(dd, "_auto_candidates", lambda cfg, used, log=print: [v for v in pool if v["id"] not in used])
    r = _render_limited({"bigvideo001": 4})
    monkeypatch.setattr(dd, "_render", r)
    logs = []
    dd.run(dd.build_parser().parse_args(["--date", "18-12-2026"]), log=logs.append)
    assert {c[0] for c in r.calls} == {"bigvideo001"}
    assert any("Made 4 of 9" in m for m in logs)


def test_manual_without_count_defaults_to_nine_and_tops_up(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, {})
    monkeypatch.setattr(dd, "_manual_videos", lambda ids, log=print: [V(i, 30) for i in ids])
    monkeypatch.setattr(dd, "_auto_candidates", lambda cfg, used, log=print: [V("sparevid002", 40)])
    r = _render_limited({"abcdefghijk": 6})
    monkeypatch.setattr(dd, "_render", r)
    rc = dd.run(dd.build_parser().parse_args(["--mode", "manual", "--videos", "https://youtu.be/abcdefghijk",
                                              "--date", "18-12-2026"]), log=lambda m: None)
    assert rc == 0
    staged = tmp_path / "output" / "drive" / "18-12-2026" / "ManualCreation"
    assert len(list(staged.glob("shorts_*.mp4"))) == 9
    assert [c[0] for c in r.calls] == ["abcdefghijk", "sparevid002"]


# ---------------------------------------------------------------- links
@pytest.mark.parametrize("link,vid", [
    ("dQw4w9wgXcQ", "dQw4w9wgXcQ"),
    ("https://www.youtube.com/watch?v=dQw4w9wgXcQ&t=42s&list=PL1", "dQw4w9wgXcQ"),
    ("https://youtu.be/dQw4w9wgXcQ?si=xyz", "dQw4w9wgXcQ"),
    ("https://youtube.com/shorts/dQw4w9wgXcQ?feature=share", "dQw4w9wgXcQ"),
    ("https://m.youtube.com/watch?v=dQw4w9wgXcQ", "dQw4w9wgXcQ"),
    ("youtu.be/dQw4w9wgXcQ", "dQw4w9wgXcQ"),
    ("https://evil.example/watch?v=dQw4w9wgXcQ", ""),
    ("https://www.youtube.com/@somechannel", ""),
    ("$(rm -rf /)", ""),
])
def test_video_id_from_links(link, vid):
    assert dd.video_id_from(link) == vid


def test_parse_ids_accepts_links_and_dedupes():
    assert dd.parse_ids("https://youtu.be/dQw4w9wgXcQ, dQw4w9wgXcQ https://www.youtube.com/shorts/abcdefghijk") == \
        ["dQw4w9wgXcQ", "abcdefghijk"]
