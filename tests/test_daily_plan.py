import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from shorts_creator import autopilot as ap
from shorts_creator import daily_plan as dp
from shorts_creator import youtube as yt


def test_spread_times_evenly():
    assert dp.spread_times(1) == ["15:00"]
    assert dp.spread_times(3) == ["08:00", "15:00", "22:00"]
    assert dp.spread_times(8) == ["08:00", "10:00", "12:00", "14:00", "16:00", "18:00", "20:00", "22:00"]
    assert dp.spread_times(2, "10:00", "20:00") == ["10:00", "20:00"]
    assert len(dp.spread_times(50)) == 50
    assert len(dp.spread_times(99)) == 50            # capped at max
    with pytest.raises(ValueError):
        dp.spread_times(3, "22:00", "08:00")


def test_normalize_config_count_above_six():
    c = dp.normalize_config({"shorts_per_day": 8})
    assert c["shorts_per_day"] == 8 and c["clips"] == 8 and c["per_day"] == 8
    assert c["daily_uploads"] == 6
    assert c["uploads_enabled"] is False   # default OFF
    assert len(c["times"]) == 8 and c["times"][0] == "08:00" and c["times"][-1] == "22:00"
    assert dp.normalize_config({"shorts_per_day": 500})["shorts_per_day"] == 50
    assert dp.normalize_config({"shorts_per_day": 0})["shorts_per_day"] == 1


def test_manual_times_kept():
    c = dp.normalize_config({"shorts_per_day": 3, "times_manual": True, "times": ["09:30", "20:15"]})
    assert c["times"] == ["09:30", "20:15"]
    c2 = dp.normalize_config({"shorts_per_day": 4, "times_manual": False, "times": ["09:30"]})
    assert len(c2["times"]) == 4


def test_backlog_note_numbers():
    assert dp.backlog_note(8, 6).startswith("8/day set, 6 upload today, 2 roll to tomorrow")
    assert "backlog will grow" in dp.backlog_note(8, 6)
    assert "all 3" in dp.backlog_note(3, 6)


def test_uploads_enabled_flag():
    assert dp.uploads_enabled({}) is False   # default OFF
    assert dp.uploads_enabled({"uploads_enabled": True}) is True
    assert dp.uploads_enabled({"uploads_enabled": False}) is False
    assert dp.uploads_enabled({"uploads_enabled": "off"}) is False


def test_next_daily_run_ist():
    before = datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)
    assert dp.next_daily_run_ist(before) == "2026-12-09 09:00 IST"
    after = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
    assert dp.next_daily_run_ist(after) == "2026-12-10 09:00 IST"


def _cfg(tmp_path, monkeypatch, data):
    p = tmp_path / "autopilot.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("SHORTS_AUTOPILOT_FILE", str(p))
    return p


def test_merge_config_uses_shorts_per_day_and_spread(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch, {"shorts_per_day": 8})
    args = ap.merge_config(ap.build_parser().parse_args([]))
    assert int(args.clips) == 8
    assert int(args.per_day) == 8
    times = yt.parse_times(args.times)
    assert len(times) == 8
    args2 = ap.merge_config(ap.build_parser().parse_args(["--clips", "2"]))
    assert int(args2.clips) == 2   # explicit flag wins


def test_daily_cap_reads_config_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("YT_DAILY_UPLOADS", "6")
    monkeypatch.setattr(yt, "_config_daily_uploads", lambda: 10)
    assert yt.daily_cap() == 10
    monkeypatch.setattr(yt, "_config_daily_uploads", lambda: None)
    assert yt.daily_cap() == 6


def test_scheduled_run_exits_early_when_uploads_off(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch, {"uploads_enabled": False, "preset": "x"})
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    calls = []
    monkeypatch.setattr(ap, "pick_video", lambda *a, **k: calls.append("pick"))
    monkeypatch.setattr(ap, "run_pipeline", lambda *a, **k: calls.append("render"))
    monkeypatch.setattr(ap, "upload_youtube_queue", lambda *a, **k: calls.append("upload"))
    monkeypatch.setattr(ap, "mark_carried", lambda *a, **k: calls.append("carry") or 0)
    logs = []
    args = ap.merge_config(ap.build_parser().parse_args(["--out", str(tmp_path / "out")]))
    rc = ap.run(args, log=logs.append)
    assert rc == 0
    assert calls == []
    assert any("Uploads are OFF" in m and "no download" in m for m in logs)


def test_manual_run_when_paused_renders_but_does_not_upload(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch, {"uploads_enabled": False, "preset": "x", "shorts_per_day": 2})
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    monkeypatch.setenv("SHORTS_YT_QUEUE_FILE", str(tmp_path / "yt_queue.json"))
    monkeypatch.setenv("SHORTS_YT_CARRY_DIR", str(tmp_path / "yt_carry"))
    monkeypatch.setattr(ap, "resolve_via", lambda v, log=print: "youtube")
    picks = iter(["vidA", "vidB"])

    def fake_pick(pick, used, *a, **k):
        vid = next(picks)
        return {"id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": vid,
                "channel": "c", "license": "creativeCommon"}

    renders = []

    def fake_pipeline(url, opt, progress=None, log=print):
        d = Path(opt.out)
        d.mkdir(parents=True, exist_ok=True)
        (d / "short_01.mp4").write_bytes(b"x")
        renders.append(url)
        return {"out": str(d)}

    uploads = []
    monkeypatch.setattr(ap, "pick_video", fake_pick)
    monkeypatch.setattr(ap, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(ap, "_options_from_preset", lambda name, clips, out: SimpleNamespace(out=out, num_clips=clips))
    monkeypatch.setattr(ap, "upload_youtube_queue", lambda *a, **k: uploads.append(1) or "ok")
    monkeypatch.setattr(ap, "mark_carried", lambda *a, **k: 1)
    logs = []
    args = ap.merge_config(ap.build_parser().parse_args(["--out", str(tmp_path / "out")]))
    rc = ap.run(args, log=logs.append)
    assert rc == 0
    assert len(renders) == 2          # two source videos to reach 2 shorts
    assert uploads == []             # paused: no upload, no carry-over
    q = json.loads((tmp_path / "yt_queue.json").read_text())
    assert len(q["items"]) == 2
    st = json.loads((tmp_path / "posted.json").read_text())
    assert {"vidA", "vidB"} <= ap.used_ids(st)


def test_multi_source_when_one_video_yields_few(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch, {"uploads_enabled": True, "preset": "x", "shorts_per_day": 3})
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.setenv("SHORTS_STATE_FILE", str(tmp_path / "posted.json"))
    monkeypatch.setenv("SHORTS_YT_QUEUE_FILE", str(tmp_path / "yt_queue.json"))
    monkeypatch.setenv("SHORTS_YT_CARRY_DIR", str(tmp_path / "yt_carry"))
    monkeypatch.setattr(ap, "resolve_via", lambda v, log=print: "youtube")
    n = {"i": 0}

    def fake_pick(pick, used, *a, **k):
        n["i"] += 1
        vid = f"v{n['i']}"
        return {"id": vid, "url": vid, "title": vid, "channel": "c", "license": "creativeCommon"}

    def fake_pipeline(url, opt, progress=None, log=print):
        d = Path(opt.out)
        d.mkdir(parents=True, exist_ok=True)
        # first video gives 1 short, later ones give what is asked
        count = 1 if url == "v1" else opt.num_clips
        for i in range(count):
            (d / f"short_{i + 1:02d}.mp4").write_bytes(b"x")
        return {"out": str(d)}

    monkeypatch.setattr(ap, "pick_video", fake_pick)
    monkeypatch.setattr(ap, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(ap, "_options_from_preset", lambda name, clips, out: SimpleNamespace(out=out, num_clips=clips))
    monkeypatch.setattr(ap, "upload_youtube_queue", lambda *a, **k: "ok")
    monkeypatch.setattr(ap, "mark_carried", lambda *a, **k: 0)
    args = ap.merge_config(ap.build_parser().parse_args(["--out", str(tmp_path / "out")]))
    assert ap.run(args, log=lambda m: None) == 0
    q = json.loads((tmp_path / "yt_queue.json").read_text())
    assert len(q["items"]) == 3
    assert n["i"] == 2
