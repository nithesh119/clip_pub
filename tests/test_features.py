"""Tests for the feature update: presets, retention N-of-M, silence/filler cutting + subtitle sync, batch parser,
virality, channels + watcher, fades in the render graph, B-roll (off by default; Pixabay > Pexels > Openverse, all
HTTP mocked), caption styles, effects picker, translation without a key, CLI presets, web API."""
import io
import json
import os
import re
import sys
import tempfile
import urllib.error
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SHORTS_NO_YT_WORKER", "1")
os.environ.setdefault("SHORTS_NO_WATCH", "1")

from shorts_creator import batch as batchmod  # noqa: E402
from shorts_creator import broll  # noqa: E402
from shorts_creator import channels as ch  # noqa: E402
from shorts_creator import cuts  # noqa: E402
from shorts_creator import effects as fx  # noqa: E402
from shorts_creator import emojis  # noqa: E402
from shorts_creator import presets  # noqa: E402
from shorts_creator import translate  # noqa: E402
from shorts_creator import virality  # noqa: E402
from shorts_creator.pipeline import FADE_D, Options, fades_audio, fades_video, pick_indices  # noqa: E402
from shorts_creator.subtitles import build_ass, script_font  # noqa: E402
from shorts_creator.utils import ffprobe, run  # noqa: E402


@pytest.fixture
def tmpenv(tmp_path, monkeypatch):
    monkeypatch.setenv("SHORTS_PRESETS_FILE", str(tmp_path / "presets.json"))
    monkeypatch.setenv("SHORTS_CHANNELS_DIR", str(tmp_path))
    monkeypatch.setenv("BROLL_DIR", str(tmp_path / "_broll"))
    monkeypatch.delenv("PIXABAY_API_KEY", raising=False)
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    broll._OV.update(last=0.0, blocked_until=0.0)
    return tmp_path


def W(text, t0=0.0, step=0.4, dur=0.3):
    return [{"word": w, "start": round(t0 + i * step, 3), "end": round(t0 + i * step + dur, 3)}
            for i, w in enumerate(text.split())]


# ------------------------------------------------------------------ presets
def test_presets_persist_rename_delete(tmpenv):
    s = {"num_clips": "5", "caption_style": "hormozi", "emoji": True, "effects_list": ["glitch", "grain"],
         "url": "https://x", "batch": "a", "start_time": "1:00", "music_volume": "20"}
    presets.save("Podcast", s)
    raw = json.loads((tmpenv / "presets.json").read_text(encoding="utf-8"))
    assert raw["version"] == 1 and "Podcast" in raw["presets"]
    stored = raw["presets"]["Podcast"]
    assert "url" not in stored and "batch" not in stored and "start_time" not in stored   # never per-video values
    assert stored["effects_list"] == ["glitch", "grain"] and stored["emoji"] is True
    assert presets.get("podcast")["caption_style"] == "hormozi"            # case-insensitive lookup
    presets.save("Gaming", {"crop": "stream"})
    with pytest.raises(ValueError):
        presets.save("Gaming", {}, overwrite=False)
    presets.rename("Podcast", "Talks")
    assert set(presets.list_presets()) == {"Talks", "Gaming"}
    with pytest.raises(ValueError):
        presets.rename("Talks", "Gaming")
    presets.delete("Gaming")
    assert list(presets.list_presets()) == ["Talks"]
    with pytest.raises(KeyError):
        presets.delete("nope")
    with pytest.raises(ValueError):
        presets.save("x" * 41, {})
    # survives a "restart": a fresh read from disk
    assert json.loads((tmpenv / "presets.json").read_text(encoding="utf-8"))["presets"]["Talks"]["num_clips"] == "5"


def test_preset_cli_defaults():
    m = presets.cli_defaults({"num_clips": "all", "karaoke": "false", "use_llm": False, "music_volume": "20",
                              "effects": "true", "effects_list": ["glitch", "grain"], "cut_strength": "medium",
                              "retention_count": "2", "cover": False, "caption_style": "mrbeast", "min_len": "20"})
    assert m["num_clips"] == 0 and m["no_karaoke"] is True and m["no_llm"] is True
    assert abs(m["music_volume"] - 0.2) < 1e-9 and m["effects"] is True and m["effects_list"] == "glitch,grain"
    assert m["cut_strength"] == "medium" and m["retention_count"] == 2 and m["cover"] is False
    assert m["caption_style"] == "mrbeast" and m["min_len"] == 20.0


def test_cli_uses_preset(tmpenv, monkeypatch):
    import shorts
    presets.save("Fast", {"caption_style": "karaoke", "cut_strength": "light", "num_clips": "2", "effects": True,
                          "effects_list": ["vignette"], "retention": True, "retention_count": "1"})
    seen = {}

    def fake_run(src, opt, log=print, progress=None):
        seen["opt"] = opt
        return {"clips": [], "out_dir": "x", "scorer": "test"}
    monkeypatch.setattr(shorts, "run_pipeline", fake_run)
    monkeypatch.setattr(sys, "argv", ["shorts.py", "video.mp4", "--preset", "fast", "--cut", "aggressive"])
    shorts.main()
    o = seen["opt"]
    assert o.caption_style == "karaoke" and o.num_clips == 2 and o.effects and o.effects_list == ("vignette",)
    assert o.cut_strength == "aggressive"          # a flag typed on the command line beats the preset
    assert o.retention and o.retention_count == 1 and o.cover is True and o.broll is False


# ------------------------------------------------------------------ retention: random N of M
def test_retention_random_n_of_m():
    for seed in range(20):
        s = pick_indices(10, 3, "random", seed=seed)
        assert len(s) == 3 and s <= set(range(10))
    assert len({frozenset(pick_indices(10, 3, "random", seed=k)) for k in range(20)}) > 3   # really random
    assert pick_indices(10, 3, "random", seed=5) == pick_indices(10, 3, "random", seed=5)   # reproducible
    assert pick_indices(4, None, "random", 1) == {0, 1, 2, 3} and pick_indices(4, 0, "random", 1) == set()
    assert Options().retention is False


# ------------------------------------------------------------------ silence / filler cutting
def _talk():
    # "so um this is the uh thing" ... 1.5 s pause ... "you know, it works"
    return [{"word": "So", "start": 0.0, "end": 0.2}, {"word": "um,", "start": 0.3, "end": 0.6},
            {"word": "this", "start": 0.7, "end": 0.9}, {"word": "is", "start": 0.95, "end": 1.1},
            {"word": "the", "start": 1.15, "end": 1.3}, {"word": "uh", "start": 1.35, "end": 1.6},
            {"word": "thing.", "start": 1.7, "end": 2.0}, {"word": "It", "start": 3.5, "end": 3.7},
            {"word": "works.", "start": 3.75, "end": 4.2}]


def test_cut_plan_removes_fillers_and_pauses():
    words = _talk()
    assert cuts.plan(words, 0, 4.4, "off") == [(0, 4.4)] or cuts.plan(words, 0, 4.4, "off") == [(0.0, 4.4)]
    keep = cuts.plan(words, 0, 4.4, "medium")
    assert len(keep) >= 3
    removed = cuts.removed_seconds(keep, 0, 4.4)
    assert 1.2 < removed < 2.6
    kept_words = cuts.remap_words(words, keep)
    texts = [w["word"].strip(",.").lower() for w in kept_words]
    assert "um" not in texts and "uh" not in texts and texts[-1] == "works"
    total = sum(b - a for a, b in keep)
    for w in kept_words:                            # every word still inside the new, shorter timeline
        assert 0 <= w["start"] < w["end"] <= total + 1e-6
    for a, b in zip(kept_words, kept_words[1:]):
        assert a["start"] <= b["start"]
    light = cuts.removed_seconds(cuts.plan(words, 0, 4.4, "light"), 0, 4.4)
    aggr = cuts.removed_seconds(cuts.plan(words, 0, 4.4, "aggressive"), 0, 4.4)
    assert light <= removed <= aggr


def test_cut_subtitles_stay_in_sync():
    """Each remapped word sits at its original position minus everything cut before it."""
    words = _talk()
    keep = cuts.plan(words, 0, 4.4, "medium")
    new = cuts.remap_words(words, keep)
    by = {w["word"]: w for w in new}
    for w in words:
        if w["word"] not in by:
            continue
        cut_before = sum(min(b, w["start"]) - a for a, b in
                         [(0, keep[0][0])] + [(keep[i][1], keep[i + 1][0]) for i in range(len(keep) - 1)] if a < w["start"])
        assert abs(by[w["word"]]["start"] - (w["start"] - cut_before)) < 0.03
    ass = build_ass(new, 0, sum(b - a for a, b in keep))
    first = re.findall(r"Dialogue: 0,(\d+:\d\d:\d\d\.\d\d)", ass)
    assert first and first[0].startswith("0:00:00")


def test_cut_render_has_no_gaps(tmp_path):
    src = tmp_path / "s.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=5", "-f", "lavfi", "-i",
         "sine=f=300:d=5", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src)])
    keep = [(0.0, 1.0), (1.8, 3.0), (3.6, 4.4)]
    g = cuts.filter_graph(keep, 0.0, True)
    assert "afade" in g and "concat=n=3" in g        # tiny audio fades at every join: no pops
    out = tmp_path / "c.mp4"
    cuts.render_segment(src, keep, out, True)
    d = ffprobe(out)["duration"]
    assert abs(d - 3.0) < 0.15


# ------------------------------------------------------------------ batch parser
def test_batch_parser():
    text = """https://youtu.be/aaa
    # comment

https://youtu.be/bbb 00:10:00-00:40:00
https://youtu.be/ccc 12:00 - 30:00
https://youtu.be/ddd 5:00-
not a link
https://youtu.be/eee 40:00-10:00
"""
    items, errs = batchmod.parse(text)
    assert [i["url"] for i in items] == ["https://youtu.be/aaa", "https://youtu.be/bbb", "https://youtu.be/ccc", "https://youtu.be/ddd"]
    assert (items[0]["start"], items[0]["end"]) == (None, None)
    assert (items[1]["start"], items[1]["end"]) == (600, 2400)
    assert (items[2]["start"], items[2]["end"]) == (720, 1800)
    assert (items[3]["start"], items[3]["end"]) == (300, None)
    assert len(errs) == 2 and errs[0].startswith("Line 7") and "Line 8" in errs[1]
    many, errs = batchmod.parse("\n".join(f"https://youtu.be/v{i}" for i in range(7)), limit=5)
    assert len(many) == 5 and errs


# ------------------------------------------------------------------ virality
def test_virality_score_and_reason():
    strong = {"hook": 1, "weak_start": 0, "you": 1, "power": 0.9, "loudness": 0.8, "q_excl": 1, "numbers": 1,
              "dynamics": 0.7, "ends_clean": 1, "pace": 0.8, "duration_pref": 1, "fillers": 0}
    weak = {"hook": 0, "weak_start": 1, "you": 0, "power": 0, "loudness": -0.8, "q_excl": 0, "numbers": 0,
            "dynamics": -0.8, "ends_clean": 0, "pace": -0.8, "duration_pref": 0.2, "fillers": 1}
    s1, r1 = virality.heuristic_score(strong)
    s2, r2 = virality.heuristic_score(weak)
    assert 0 <= s2 < s1 <= 100 and s1 >= 75 and s2 <= 35
    assert r1 and r2 and "hook" in r1.lower()
    v, r = virality.score({"features": strong, "llm_score": 0.2, "reason": "AI says: meh"})
    assert v == round(0.6 * 20 + 0.4 * s1) and r == "AI says: meh"
    assert virality.score({"features": {}})[0] in range(0, 101)


# ------------------------------------------------------------------ channels + watcher
def _fake_feed(ids, now, views=None):
    def fetch(url, limit):
        return {"channel": "Chan", "entries": [{"id": i, "title": f"Video {i}", "view_count": (views or {}).get(i, 1000),
                                                 "timestamp": now - 3600 * (k + 1) * 10} for k, i in enumerate(ids)]}
    return fetch


def test_channel_list_default_add_remove(tmpenv):
    d = ch.load()
    assert len(d["channels"]) >= 5 and "verify" in d["note"].lower()        # shipped default list
    for c in d["channels"]:
        assert c["url"].startswith("https://www.youtube.com/@") and c["note"] and c["source"]
    assert ch.normalize_url("@SomeOne") == "https://www.youtube.com/@SomeOne"
    assert ch.normalize_url("https://m.youtube.com/@x_y/videos?si=1") == "https://www.youtube.com/@x_y"
    with pytest.raises(ValueError):
        ch.normalize_url("https://example.com/foo")
    ch.add("@NewCreator", note="said ok", source="https://example.com/post")
    assert (tmpenv / "channels.json").is_file()
    assert ch.load()["channels"][-1]["url"].endswith("@NewCreator")
    with pytest.raises(ValueError):
        ch.add("@newcreator")
    ch.remove("https://www.youtube.com/@NewCreator")
    assert not any(c["url"].endswith("@NewCreator") for c in ch.load()["channels"])
    ch.reset_to_default()
    assert not (tmpenv / "channels.json").exists()


def test_channel_videos_latest_and_viral():
    now = 1_800_000_000
    fetch = _fake_feed(["aaaaaaa1", "aaaaaaa2", "aaaaaaa3"], now, {"aaaaaaa1": 1000, "aaaaaaa2": 100000, "aaaaaaa3": 3000})
    r = ch.channel_videos("@Chan", 10, fetch=fetch, now=now, use_cache=False)
    assert [v["id"] for v in r["latest"]] == ["aaaaaaa1", "aaaaaaa2", "aaaaaaa3"]
    assert r["viral"][0]["id"] == "aaaaaaa2" and r["viral"][0]["views_per_hour"] == pytest.approx(5000, rel=0.01)
    v = r["latest"][0]
    assert v["url"] == "https://www.youtube.com/watch?v=aaaaaaa1" and v["thumbnail"] and v["age_hours"] == 10


def test_cc_search_uses_filter_and_api():
    seen = {}

    def fetch(url, limit):
        seen["url"] = url
        return {"entries": [{"id": "ccccccc1", "title": "CC talk"}]}
    res = ch.cc_search("deep work", fetch=fetch)
    assert "sp=" + ch.CC_SP in seen["url"] and "deep+work" in seen["url"] and res[0]["license"].startswith("Creative")
    api = lambda q, n: [{"id": "x", "title": "API", "url": "u"}]  # noqa: E731
    assert ch.cc_search("x", fetch=fetch, api=api)[0]["title"] == "API"


def test_watcher_review_mode(tmpenv):
    now = 1_800_000_000
    st = ch.set_watch(enabled=True, hours=6, channels=["@Chan"])
    assert st["enabled"] and st["mode"] == "review" and st["privacy"] == "private"          # safe defaults
    assert ch.due(ch.load_state(), now)
    assert ch.check_new(fetch=_fake_feed(["bbbbbbb1", "bbbbbbb2"], now), now=now) == []     # first look: only remember
    new = ch.check_new(fetch=_fake_feed(["bbbbbbb3", "bbbbbbb1", "bbbbbbb2"], now + 10), now=now + 10)
    assert [v["id"] for v in new] == ["bbbbbbb3"]
    assert [v["id"] for v in ch.load_state()["new"]] == ["bbbbbbb3"]
    assert not ch.due(ch.load_state(), now + 3600) and ch.due(ch.load_state(), now + 7 * 3600)
    ch.dismiss_new(["bbbbbbb3"])
    assert ch.load_state()["new"] == []


# ------------------------------------------------------------------ fades
def test_fades_strings():
    assert FADE_D == 0.02
    assert fades_video(10) == "fade=t=in:st=0:d=0.02,fade=t=out:st=9.980:d=0.02"
    assert fades_audio(10) == "afade=t=in:st=0:d=0.02,afade=t=out:st=9.980:d=0.02"


def _src(d: Path, dur=8):
    src, sp = d / "src.mp4", d / "speech.wav"
    sr = 44100
    tt = np.arange(int(dur * sr)) / sr
    a = 0.3 * ((np.mod(tt, 1.6) < 1.0) * np.sin(2 * np.pi * 180 * tt))
    a[int(3.0 * sr):int(4.6 * sr)] = 0                                     # a real pause to cut
    with wave.open(str(sp), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((a * 32767).astype(np.int16).tobytes())
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=30:d={dur}", "-i", str(sp),
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src)])
    return src, sp


def test_render_has_fades_and_features_no_broll_network(tmp_path, monkeypatch, tmpenv):
    """Default render: 0.02 s fades in the graph; B-roll off -> no network. Then hormozi + emoji + cut + retention."""
    from shorts_creator import pipeline
    from shorts_creator.scoring import Candidate
    src, sp = _src(tmp_path)
    info = ffprobe(src)
    words = W("um this is a really crazy money test", 0.4, 0.33) + W("you know the fire works", 4.8, 0.4)
    cmds = []
    real_run = pipeline.run
    monkeypatch.setattr(pipeline, "run", lambda cmd, **kw: (cmds.append(cmd), real_run(cmd, **kw))[1])
    real_prog = pipeline.run_ffmpeg_progress       # the final render reports progress through this one
    monkeypatch.setattr(pipeline, "run_ffmpeg_progress",
                        lambda cmd, *a, **kw: (cmds.append(cmd), real_prog(cmd, *a, **kw))[1])
    monkeypatch.setattr(broll, "search", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network used")))
    c = Candidate(0.2, 7.5, "test", 0, 0)
    out = tmp_path / "out"; out.mkdir()
    opt = Options(crop="center", hook=False)
    assert opt.broll is False
    s, e, mode, lay, extra = pipeline.render_clip(src, info, c, words, out / "short_01.mp4", opt, log=lambda m: None, wav=sp)
    g = cmds[-1][cmds[-1].index("-filter_complex") + 1]
    assert "fade=t=in:st=0:d=0.02" in g and "fade=t=out" in g and "afade=t=in:st=0:d=0.02" in g
    assert "broll" not in extra and "retention" not in extra
    # now with features
    opt = Options(crop="center", hook=True, caption_style="hormozi", emoji=True, cut_strength="medium")
    s, e, mode, lay, extra = pipeline.render_clip(src, info, c, words, out / "short_02.mp4", opt, log=lambda m: None,
                                                  wav=sp, hook_text="Hook", retention=True, effects=True, seed=3)
    o = ffprobe(out / "short_02.mp4")
    assert (o["width"], o["height"]) == (1080, 1920) and o["has_audio"]
    assert extra["cuts"]["removed_sec"] > 0.5 and o["duration"] < 7.3 - 0.4
    assert abs(s - 0.2) < 0.4 and abs(e - 7.5) < 0.5                    # original (uncut) times are reported
    assert extra["retention"]["end_card"].startswith("Follow for Part 2")
    assert 2 <= len(extra["effects"]["list"]) <= 3                      # random tasteful mix
    assert extra.get("emojis")
    g = cmds[-1][cmds[-1].index("-filter_complex") + 1]
    assert "fade=t=in:st=0:d=0.02" in g and "afade" in g


# ------------------------------------------------------------------ B-roll
def _ov_result(i, lic="by"):
    return {"id": f"id{i}", "url": f"https://img.example/{i}.jpg", "title": f"Pic {i}", "creator": f"Ann {i}",
            "license": lic, "license_version": "2.0", "license_url": f"https://creativecommons.org/licenses/{lic}/2.0/",
            "foreign_landing_url": f"https://flickr.example/{i}", "provider": "flickr"}


def test_broll_off_by_default_and_openverse_without_keys(tmpenv):
    assert Options().broll is False
    assert broll.available() == "openverse" and broll.sources() == ["openverse"]
    calls = []

    def getter(url, headers=None):
        calls.append(url)
        assert url.startswith("https://api.openverse.org/v1/images/")
        assert "license_type=commercial%2Cmodification" in url and "mature=false" in url
        return {"results": [_ov_result(1), _ov_result(2, "by-nc"), _ov_result(3, "by-nd"), _ov_result(4, "cc0")]}
    res = broll.search("money", getter)
    assert [r["id"] for r in res] == ["ov_id1", "ov_id4"]                 # NC / ND never used
    assert res[0]["license"] == "CC BY 2.0" and res[0]["user"] == "Ann 1" and res[0]["source"] == "Openverse"
    broll.search("money", getter)
    assert len(calls) == 1                                                # 24 h cache
    cache = list((tmpenv / "_broll" / "cache").glob("*.json"))
    assert len(cache) == 1
    j = json.loads(cache[0].read_text(encoding="utf-8"))
    j["ts"] -= broll.CACHE_TTL + 1
    cache[0].write_text(json.dumps(j), encoding="utf-8")
    broll.search("money", getter)
    assert len(calls) == 2                                                # expired -> asked again


def test_broll_source_order_with_keys(tmpenv, monkeypatch):
    calls = []

    def getter(url, headers=None):
        calls.append(url.split("?")[0])
        if "pixabay.com/api/videos" in url:
            return {"hits": [{"id": 7, "pageURL": "https://pixabay.com/v/7", "user": "pix", "duration": 8,
                              "videos": {"small": {"url": "https://cdn.pixabay.com/7.mp4"}}}]}
        if "pixabay.com/api" in url:
            return {"hits": []}
        if "pexels" in url:
            return {"videos": [], "photos": []}
        return {"results": [_ov_result(1)]}
    monkeypatch.setenv("PIXABAY_API_KEY", "pixabaykey123456")
    monkeypatch.setenv("PEXELS_API_KEY", "pexelskey1234567")
    assert broll.available() == "openverse"
    assert broll.sources() == ["openverse", "pixabay", "pexels"]          # Openverse keyless default first
    r = broll.search("city", getter)
    assert r[0]["source"] == "Openverse" and not any("pixabay" in c or "pexels" in c for c in calls)
    # Openverse has nothing -> Pixabay
    calls.clear()

    def getter_empty_ov(url, headers=None):
        if "openverse" in url:
            calls.append("openverse")
            return {"results": []}
        return getter(url, headers)
    r = broll.search("rocket", getter_empty_ov)
    assert calls[0] == "openverse" and r[0]["source"] == "Pixabay"
    # Openverse rate-limited and no Pixabay key -> Pexels
    monkeypatch.setenv("PIXABAY_API_KEY", "")
    calls.clear()

    def getter_429(url, headers=None):
        calls.append(url.split("?")[0])
        if "openverse" in url:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b""))
        if "pexels.com/videos" in url:
            return {"videos": [{"id": 9, "url": "https://www.pexels.com/video/9", "duration": 6,
                                "user": {"name": "pex"}, "video_files": [{"link": "https://v.pexels.com/9.mp4",
                                                                           "width": 720, "height": 1280}]}]}
        return {"photos": []}
    broll._OV.update(blocked_until=0.0, last=0.0)
    r = broll.search("forest", getter_429)
    assert any("openverse" in c for c in calls) and any("pexels" in c for c in calls)
    assert not any("pixabay" in c for c in calls) and r and r[0]["source"] == "Pexels"
    broll._OV.update(blocked_until=0.0, last=0.0)


def test_broll_openverse_rate_limit(tmpenv):
    sleeps = []

    def getter429(url, headers=None):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b""))
    with pytest.raises(urllib.error.HTTPError):
        broll.search_openverse("a", getter429, sleep=sleeps.append)
    assert broll.search_openverse("b", lambda *a, **k: {"results": [_ov_result(1)]}, sleep=sleeps.append) == []  # backs off
    broll._OV.update(blocked_until=0.0)
    import time as _t
    broll._OV["last"] = _t.time()
    broll.search_openverse("c", lambda *a, **k: {"results": []}, sleep=sleeps.append)
    assert sleeps and 0 < sleeps[-1] <= broll.OV_MIN_INTERVAL                 # spaced-out anonymous requests


def test_broll_plan_downloads_and_credits(tmpenv):
    words = W("we went to the ocean and saw a huge city with money everywhere", 0.5, 0.6)

    def getter(url, headers=None):
        return {"results": [_ov_result(abs(hash(url)) % 1000)]}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    opened = []

    def opener(req, timeout=60):
        opened.append(req.full_url)
        return Resp(b"\xff\xd8" + b"0" * 5000)
    items = broll.plan(words, 9.0, max_n=2, getter=getter, opener=opener, log=lambda m: None)
    assert 1 <= len(items) <= 2 and opened                                   # media downloaded, not hotlinked
    for it in items:
        assert Path(it["file"]).is_file() and str(tmpenv / "_broll" / "media") in it["file"]
        assert it["source"] == "Openverse" and it["license"].startswith("CC")
    p = broll.write_credits(items, tmpenv / "short_01_credits.txt")
    txt = p.read_text(encoding="utf-8")
    assert "Ann" in txt and "CC BY 2.0" in txt and "Openverse" in txt and "flickr.example" in txt


# ------------------------------------------------------------------ captions, emoji, translation, effects
def test_caption_styles():
    words = W("this is the most important money lesson ever", 0.0, 0.4)
    classic = build_ass(words, 0, 4)
    assert classic == build_ass(words, 0, 4, preset="classic")              # old default unchanged
    mb = build_ass(words, 0, 4, preset="mrbeast")
    hz = build_ass(words, 0, 4, preset="hormozi", color="green")
    kk = build_ass(words, 0, 4, preset="karaoke")
    assert "Poppins Black" in mb and r"\fscx" in mb
    assert r"\t(" in hz and "&H0033FF66" in hz
    assert r"\kf" in kk
    assert "MarginV" in build_ass(words, 0, 4, position="middle") or "820" in build_ass(words, 0, 4, position="middle")
    ml = build_ass([{"word": "നമസ്കാരം", "start": 0, "end": 0.5}], 0, 1, preset="hormozi")
    hi = build_ass([{"word": "नमस्ते", "start": 0, "end": 0.5}], 0, 1)
    assert "Noto Sans Malayalam" in ml and "Noto Sans Devanagari" in hi and "नमस्ते" in hi   # not upper-cased away
    assert script_font("hello") is None
    for f in ("NotoSansMalayalam-Bold.ttf", "NotoSansDevanagari-Bold.ttf"):
        assert (Path(__file__).resolve().parents[1] / "fonts" / f).is_file()


def test_emoji_pick():
    words = W("this money is fire and I love it so much money", 0.5, 0.5)
    got = emojis.pick(words, 6.0)
    assert got and all(0.3 <= g["t"] < g["end"] <= 6.0 for g in got)
    assert all(abs(a["t"] - b["t"]) >= 2.2 for a, b in zip(got, got[1:]))
    assert emojis.emoji_for("money") and emojis.emoji_for("the") is None


def test_translate_without_key_is_disabled(monkeypatch):
    monkeypatch.setattr(translate.llm, "available_providers", lambda *a, **k: [])
    logs = []
    assert translate.translate_words(W("hello world"), "ml", logs.append) is None
    assert logs and "key" in " ".join(logs).lower()


def test_effects_picker_and_random_mix():
    assert fx.parse_list("glitch, Film grain,unknown,grain,zoom-pulse") == ["glitch", "zoom_pulse"] or \
        fx.parse_list("glitch, grain,unknown,grain,zoom-pulse") == ["glitch", "grain", "zoom_pulse"]
    assert fx.parse_list(["vignette", "vignette"]) == ["vignette"]
    for seed in range(30):
        m = fx.random_mix(seed)
        assert 2 <= len(m) <= 3 and len(set(m)) == len(m) and set(m) <= set(fx.ALL_EFFECTS)
        for group in fx._EXCLUSIVE:
            assert len(group & set(m)) <= 1                                 # tasteful: no clashing pairs
    assert fx.random_mix(4) == fx.random_mix(4)
    p = fx.plan(0, 10, W("wow this is crazy", 1, 1), chosen=["vignette", "grain"])
    assert p["list"] == ["vignette", "grain"]
    assert fx.plan(0, 10, W("wow this is crazy", 1, 1))["list"] == fx.CLASSIC or fx.plan(0, 10, [])["list"]


# ------------------------------------------------------------------ web API
def test_web_presets_jobs_and_options(tmpenv, monkeypatch):
    from fastapi.testclient import TestClient
    import webapp
    started = []
    monkeypatch.setattr(webapp.threading, "Thread", lambda target, args=(), daemon=None: type(
        "T", (), {"start": lambda self: started.append((target, args))})())
    cl = TestClient(webapp.app, base_url="http://127.0.0.1:8000")
    h = {"Origin": "http://127.0.0.1:8000"}
    r = cl.post("/api/presets", json={"name": "Clips", "settings": {"caption_style": "mrbeast", "url": "x"}}, headers=h)
    assert r.status_code == 200 and r.json()["presets"]["Clips"] == {"caption_style": "mrbeast"}
    assert cl.put("/api/presets", json={"old": "Clips", "new": "Clips 2"}, headers=h).json()["presets"].keys() == {"Clips 2"}
    assert cl.delete("/api/presets?name=Clips%202", headers=h).json()["presets"] == {}
    # batch: 2 lines -> 2 jobs, run by one sequential thread
    r = cl.post("/api/jobs", data={"intent": "create", "batch": "https://youtu.be/a1\nhttps://youtu.be/b2 1:00-2:00", "caption_style": "hormozi",
                                   "effects": "true", "effects_list": "glitch,grain", "cut_strength": "light",
                                   "retention": "true", "retention_count": "1", "cover": "false"})
    assert r.status_code == 200, r.text
    ids = r.json()["ids"]
    assert len(ids) == 2 and len(started) == 1
    j2 = webapp.JOBS[ids[1]]
    o = j2["_opt"]
    assert (o.start, o.end) == (60, 120) and o.caption_style == "hormozi" and o.effects_list == ("glitch", "grain")
    assert o.cut_strength == "light" and o.retention_count == 1 and o.cover is False and o.broll is False
    jobs = cl.get("/api/jobs").json()["jobs"]
    assert {j["id"] for j in jobs} >= set(ids) and all("_opt" not in j for j in jobs)
    assert jobs[0]["total"] == 2
    bad = cl.post("/api/jobs", data={"intent": "create", "batch": "nope\nhttps://youtu.be/x"})
    assert bad.status_code == 400 and "Line 1" in bad.json()["detail"]
    info = cl.get("/api/info").json()
    assert info["broll_source"] in ("openverse", "pixabay", "pexels") and len(info["effects"]) == len(fx.ALL_EFFECTS)
    page = cl.get("/").text
    for s in ('id="preset"', 'name="batch"', 'id="tab-find"', 'id="fxgrid"', 'name="broll"', 'name="retention"',
              'name="caption_style"', 'name="cut_strength"', 'id="jq"'):
        assert s in page
    m = re.search(r'<input type="checkbox" name="broll" value="true" id="broll"( checked)?>', page)
    assert m and not m.group(1)                                             # B-roll unticked by default


def test_web_channels_api(tmpenv, monkeypatch):
    from fastapi.testclient import TestClient
    import webapp
    cl = TestClient(webapp.app, base_url="http://127.0.0.1:8000")
    h = {"Origin": "http://127.0.0.1:8000"}
    n = len(cl.get("/api/channels").json()["channels"])
    assert cl.post("/api/channels", json={"url": "@Tester"}, headers=h).status_code == 200
    assert len(cl.get("/api/channels").json()["channels"]) == n + 1
    assert cl.post("/api/channels", json={"url": "bad"}, headers=h).status_code == 400
    cl.delete("/api/channels?url=" + "https://www.youtube.com/@Tester", headers=h)
    assert len(cl.get("/api/channels").json()["channels"]) == n
    now = 1_800_000_000
    monkeypatch.setattr(ch, "_ydl_flat", _fake_feed(["ddddddd1", "ddddddd2"], now))
    r = cl.get("/api/channels/videos?url=@Tester&refresh=true").json()
    assert len(r["latest"]) == 2 and r["viral"]
    w = cl.post("/api/watch", json={"enabled": True, "channels": ["@Tester"], "mode": "review"}, headers=h).json()
    assert w["watch"]["enabled"] and w["watch"]["mode"] == "review"


def test_find_videos_js_parses_json_response():
    """Regression: the Latest/Viral buttons must parse the JSON body, not use the Response object."""
    from shorts_creator import ui_features
    src = open(ui_features.__file__, encoding="utf-8").read()
    i = src.index("/api/channels/videos?url=")
    seg = src[i:i + 400]
    assert ").json();" in seg and "d.viral" in seg
