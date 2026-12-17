"""Optional Start / End time range: parsing, validation, transcript shifting, web form validation and a
pipeline run on a generated video (transcription faked) that checks clips stay inside the range."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHORTS_NO_YT_WORKER", "1")

from shorts_creator import pipeline  # noqa: E402
from shorts_creator.utils import TimeRangeError, check_range, fmt_timecode, parse_timecode  # noqa: E402


def test_parse_timecode_formats():
    assert parse_timecode("") is None and parse_timecode(None) is None and parse_timecode("  ") is None
    assert parse_timecode("95") == 95
    assert parse_timecode("95.5") == 95.5
    assert parse_timecode("12:40") == 760
    assert parse_timecode("1:05:30") == 3930
    assert parse_timecode("01:05:30.5") == 3930.5
    assert parse_timecode("0:00") == 0
    for bad in ("abc", "1:75", "1:61:00", "1::2", "-5", "1:2:3:4", "5 min"):
        with pytest.raises(TimeRangeError):
            parse_timecode(bad, "Start time")


def test_check_range():
    assert check_range(None, None, 600) == (0.0, 600)
    assert check_range(60, None, 600) == (60, 600)            # start to end of video
    assert check_range(None, 300, 600) == (0.0, 300)          # beginning to end time
    assert check_range(10, 600.5, 600) == (10, 600)           # tiny overshoot clamped
    with pytest.raises(TimeRangeError, match="must be before"):
        check_range(300, 120, 600)
    with pytest.raises(TimeRangeError, match="after the end of the video"):
        check_range(700, None, 600)
    with pytest.raises(TimeRangeError, match="past the end"):
        check_range(10, 900, 600)
    with pytest.raises(TimeRangeError, match="at least"):
        check_range(10, 12, 600)
    assert fmt_timecode(3930) == "1:05:30" and fmt_timecode(75) == "1:15"


def test_shift_and_clip_transcript():
    tr = {"language": "en", "words": [{"word": "a", "start": 0.0, "end": 0.5}, {"word": "b", "start": 9.8, "end": 10.3}],
          "segments": [{"start": 0.0, "end": 10.3, "text": "a b"}]}
    s = pipeline.shift_transcript(tr, 100)
    assert s["words"][0]["start"] == 100 and s["segments"][0]["end"] == 110.3
    c = pipeline.clip_transcript(s, 100, 110)
    assert [w["word"] for w in c["words"]] == ["a"]           # word crossing the end is dropped
    assert c["range"] == [100, 110]


def test_web_form_validates_times():
    import webapp
    from starlette.testclient import TestClient
    cl = TestClient(webapp.app)
    r = cl.post("/api/jobs", data={"intent": "create", "url": "https://youtu.be/x", "start_time": "5:00", "end_time": "1:00"})
    assert r.status_code == 400 and "must be before" in r.json()["detail"]
    r = cl.post("/api/jobs", data={"intent": "create", "url": "https://youtu.be/x", "start_time": "ten"})
    assert r.status_code == 400 and "HH:MM:SS" in r.json()["detail"]
    html = cl.get("/").text
    assert 'name="start_time"' in html and 'name="end_time"' in html


def test_cli_parses_times():
    import shorts
    assert shorts.timecode_arg("1:30") == 90
    import argparse
    with pytest.raises(argparse.ArgumentTypeError):
        shorts.timecode_arg("x")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg needed")
def test_pipeline_only_cuts_inside_range(tmp_path, monkeypatch):
    src = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=15:duration=120",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=120", "-shortest", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
    seen = {}

    def fake_transcribe(wav, model, lang, cache=None, progress=None, log=None):
        # the range audio is ~40 s long: words at 0..40 s relative to the cut
        import wave
        with wave.open(str(wav)) as w:
            seen["dur"] = w.getnframes() / w.getframerate()
        words, t = [], 0.0
        while t < seen["dur"] - 1:
            words.append({"word": "word" + ("." if int(t * 2) % 12 == 11 else ""), "start": t, "end": t + 0.4, "prob": 0.9})
            t += 0.5
        return {"language": "en", "duration": seen["dur"], "words": words,
                "segments": [{"start": 0, "end": seen["dur"], "text": "x"}]}
    monkeypatch.setattr(pipeline, "transcribe", fake_transcribe)
    opt = pipeline.Options(num_clips=2, min_len=8, max_len=15, out=str(tmp_path / "out"), crop="center", hook=False,
                           use_llm=False, start=50, end=90, preset="ultrafast")
    res = pipeline.run_pipeline(str(src), opt, log=lambda *_: None)
    assert abs(seen["dur"] - 40) < 0.5                        # only the range was transcribed
    assert res["range"] == [50, 90] and res["clips"]
    for c in res["clips"]:
        assert 50 <= c["clip_start"] < c["clip_end"] <= 90
        assert Path(c["file"]).exists() and Path(c["file"]).with_suffix(".json").exists()
    ass = Path(res["clips"][0]["file"]).with_suffix(".ass").read_text(encoding="utf-8")
    first = [l for l in ass.splitlines() if l.startswith("Dialogue:")][0]
    assert first.split(",")[1].startswith("0:00:0")        # subtitles relative to the short, not the video
    tr = json.loads((Path(res["out_dir"]) / "transcript.json").read_text(encoding="utf-8"))
    assert min(w["start"] for w in tr["words"]) >= 50 and max(w["end"] for w in tr["words"]) <= 90
    with pytest.raises(TimeRangeError, match="after the end"):
        pipeline.run_pipeline(str(src), pipeline.Options(out=str(tmp_path / "o2"), start=500, use_llm=False),
                              log=lambda *_: None)
