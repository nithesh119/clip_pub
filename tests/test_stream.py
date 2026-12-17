"""Stream layout + all-good-moments mode. Synthetic data only (no samples, no network).

Run:  python -m pytest tests      or   python tests/test_stream.py
"""
import io
import sys
import urllib.error
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import llm, scoring, stream  # noqa: E402
from shorts_creator.scoring import Candidate  # noqa: E402
from shorts_creator.utils import run  # noqa: E402

W, H = 640, 360
CAM = (0, 150, 130, 80)          # facecam rect at 640x360, flush with the left edge (like iShowSpeed)


def _frames(n=20, cam=True, seed=0):
    """Moving 'gameplay' noise + (optionally) a static-bordered facecam inset with a face blob."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        f = np.full((H, W, 3), 40, np.uint8)
        # big moving bright blocks = gameplay content edges that move every frame
        for _ in range(6):
            x, y = rng.integers(0, W - 60), rng.integers(0, H - 60)
            f[y:y + 60, x:x + 60] = rng.integers(80, 255)
        if cam:
            x, y, w, h = CAM
            f[y:y + h, x:x + w] = 120 + rng.integers(-20, 20)    # cam picture (changes a little)
            f[y:y + h, x + w - 2:x + w] = 250                     # border lines (static)
            f[y:y + 2, x:x + w] = 250
            f[y + h - 2:y + h, x:x + w] = 250
        out.append(f)
    return out


def _fake_faces(frames):
    # streamer's face jiggles a little inside the cam; a gameplay face shows up sometimes
    out = []
    for i in range(len(frames)):
        out.append((i, 50 + (i % 5), 190 + (i % 3), 24, 28))
        if i % 4 == 0:
            out.append((i, 400 + 10 * i, 120, 40, 46))
    return out


def test_detect_facecam_synthetic(monkeypatch=None):
    orig = stream._faces
    stream._faces = _fake_faces
    try:
        fc = stream.detect_facecam("x", 0, 10, 1920, 1080, frames=_frames())
        assert fc, "facecam not found"
        x, y, w, h = fc["rect"]
        # 640 -> 1920 is x3; allow a few px of slack
        assert abs(x - 0) <= 6 and abs(y - 450) <= 9 and abs(w - 390) <= 12 and abs(h - 240) <= 12, fc["rect"]
        assert fc["borders"]["right"] and fc["borders"]["top"] and fc["borders"]["bottom"]
        assert not fc["borders"]["left"]   # touches the frame edge
    finally:
        stream._faces = orig


def test_no_facecam_without_inset():
    orig = stream._faces
    stream._faces = _fake_faces
    try:
        assert stream.detect_facecam("x", 0, 10, 1920, 1080, frames=_frames(cam=False)) is None
    finally:
        stream._faces = orig


def test_no_facecam_when_face_moves():
    orig = stream._faces
    stream._faces = lambda fr: [(i, 60 + 25 * i, 100 + 5 * i, 30, 34) for i in range(len(fr))]
    try:
        assert stream.detect_facecam("x", 0, 10, 1920, 1080, frames=_frames()) is None
    finally:
        stream._faces = orig


def test_verify_rect():
    fr = _frames()
    assert stream.verify_rect(fr, (0, 450, 390, 240), 1920)
    assert not stream.verify_rect(fr, (900, 300, 390, 240), 1920)
    assert not stream.verify_rect(_frames(cam=False), (0, 450, 390, 240), 1920)


def test_detail_crop_avoids_flat_area():
    # left 2/3 flat dark, right third has moving detail -> window should go right
    rng = np.random.default_rng(1)
    fr = []
    for _ in range(12):
        f = np.full((H, W, 3), 25, np.uint8)
        f[:, 430:600] = rng.integers(0, 255, (H, 170, 3), dtype=np.uint8)
        fr.append(f)
    x = stream.best_detail_x(fr, 1920, 1080, 1012, center_weight=0.1)
    assert x + 1012 >= 1650 and x > 454, x
    # and it never overlaps a facecam when it can avoid it
    x2 = stream.best_detail_x(_frames(), 1920, 1080, 1012, avoid=(0, 450, 390, 240))
    assert x2 >= 390, x2


def test_cam_crop_aspect_and_bounds():
    cx, cy, cw, ch = stream.cam_crop((0, 458, 390, 242), face=(150, 560, 70, 80))
    assert abs(cw / ch - 1080 / 768) < 0.02
    assert 0 <= cx and cx + cw <= 390 and 458 <= cy and cy + ch <= 458 + 242


def test_stream_filter_renders_1080x1920():
    lay = {"rect": (0, 458, 390, 242), "face": None, "game": (454, 0, 1012, 1080)}
    g = stream.build_filter(lay) + "[v]"
    assert "vstack" in g and "/" not in g and "\\" not in g   # no file paths in the graph (Windows-safe)
    import tempfile
    from shorts_creator.utils import ffprobe
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "f.png"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:d=0.2", "-filter_complex", g,
             "-map", "[v]", "-frames:v", "1", str(out)])
        info = ffprobe(out)
        assert (info["width"], info["height"]) == (1080, 1920), info


def test_content_rows_ignores_overlays_in_bars():
    fr = []
    for f in _frames(8):
        f = f.copy()
        f[:20] = 0; f[-20:] = 0                  # black bars (20 px at 360 -> 60 px at 1080)
        f[-18:-4, 560:640] = 230                 # a timer overlay inside the bottom bar, at the edge
        fr.append(f)
    top, ch = stream.content_rows(fr, 1080)
    assert abs(top - 60) <= 4 and abs(top + ch - 1020) <= 4, (top, ch)
    assert stream.content_rows(_frames(8), 1080) is None


def test_parse_facecam():
    assert stream.parse_facecam("0,458,390,242") == (0, 458, 390, 242)
    assert stream.parse_facecam(" 10, 20, 30.0, 40 ") == (10, 20, 30, 40)
    for bad in ("1,2,3", "a,b,c,d", "0,0,0,10", "-1,0,10,10"):
        try:
            stream.parse_facecam(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_cli_num_clips_all():
    import shorts
    assert shorts.num_clips_arg("all") == 0 and shorts.num_clips_arg("0") == 0 and shorts.num_clips_arg("5") == 5


def _cands(n=30, step=20.0, dur=18.0):
    return [Candidate(i * step, i * step + dur, f"clip {i}", i, i, score=float(i % 7)) for i in range(n)]


def test_select_all_threshold_and_cap():
    cs = _cands()
    scoring.normalise_quality(cs)
    for c in cs:
        c.score = c.quality
    got = scoring.select_all(cs, min_score=0.5, cap=50)
    assert got and all(c.quality >= 0.5 for c in got)
    assert [c.score for c in got] == sorted([c.score for c in got], reverse=True)
    for a in got:   # non-overlapping
        for b in got:
            assert a is b or a.end + 1.0 <= b.start or b.end + 1.0 <= a.start
    assert len(scoring.select_all(cs, min_score=0.0, cap=5)) == 5
    # always at least one, even if nothing passes
    assert len(scoring.select_all(cs, min_score=2.0, cap=50)) == 1


def test_select_all_overlapping_windows():
    cs = [Candidate(0, 20, "a", 0, 0, score=0.9, quality=0.9), Candidate(5, 25, "b", 0, 0, score=0.8, quality=0.8),
          Candidate(30, 50, "c", 0, 0, score=0.7, quality=0.7)]
    assert [c.text for c in scoring.select_all(cs, 0.5, 50)] == ["a", "c"]


class _HTTP429(urllib.error.HTTPError):
    def __init__(self):
        super().__init__("u", 429, "Too Many Requests", {"Retry-After": "1"}, io.BytesIO(b"rate"))


def test_rerank_batches_and_rate_limit():
    """A 429 moves to the next provider at once (no waiting), and the exhausted one is not retried."""
    import os
    import tempfile
    cs = _cands(25)
    calls, sleeps = [], []
    state = {"fail_once": True}

    def fake_call(prov, prompt, log):
        if prov["name"] == "groq" and state["fail_once"]:
            state["fail_once"] = False
            raise _HTTP429()
        ids = [int(x) for x in __import__("re").findall(r"\[id (\d+)\]", prompt)]
        calls.append((prov["name"], len(ids)))
        return {"clips": [{"id": i, "score": 8 if i % 2 else 3, "title": f"t{i}", "reason": "r"} for i in ids]}

    provs = [{"name": "groq", "model": "m", "key": "gsk_k" * 4, "base": "b"},
             {"name": "gemini", "model": "g", "key": "AIzak" * 4, "base": "b"}]
    o_call, o_av = llm._call, llm.available_providers
    with tempfile.TemporaryDirectory() as d:
        old = os.environ.get("LLM_STATE_FILE")
        os.environ["LLM_STATE_FILE"] = str(Path(d) / "state.json")
        llm.new_run()
        llm._call, llm.available_providers = fake_call, lambda: [dict(p) for p in provs]
        try:
            used = llm.rerank(cs, "t", log=lambda m: None, batch_size=10, text_chars=900, delay=2.5, sleep=sleeps.append)
            cool = llm.cooldowns()
        finally:
            llm._call, llm.available_providers = o_call, o_av
            llm.new_run()
            if old is None:
                os.environ.pop("LLM_STATE_FILE", None)
            else:
                os.environ["LLM_STATE_FILE"] = old
    assert used == "gemini:g"
    assert [n for _, n in calls] == [10, 10, 5]           # 3 batches, each id-local
    assert all(p == "gemini" for p, _ in calls)            # groq exhausted after its 429, never retried
    assert sleeps == [2.5, 2.5]                            # only the polite batch delay, no 429 waiting
    assert "groq" in cool and cool["groq"]["reason"].startswith("429")   # cooldown persisted
    assert all(c.llm_score is not None and 0 <= c.quality <= 1 for c in cs)
    assert max(c.quality for c in cs) > max(c.llm_score for c in cs) - 1e-9  # best window ranks top in-video


def test_rerank_unrated_batch_keeps_heuristic():
    cs = _cands(20)

    def fake_call(prov, prompt, log):
        if "clip 10" in prompt:
            raise ValueError("bad json")
        ids = [int(x) for x in __import__("re").findall(r"\[id (\d+)\]", prompt)]
        return {"clips": [{"id": i, "score": 7} for i in ids]}

    o_call, o_av = llm._call, llm.available_providers
    llm._call, llm.available_providers = fake_call, lambda: [{"name": "gemini", "model": "g", "key": "k", "base": "b"}]
    try:
        used = llm.rerank(cs, "t", log=lambda m: None, batch_size=10, delay=0, sleep=lambda s: None)
    finally:
        llm._call, llm.available_providers = o_call, o_av
    assert used
    assert all(c.llm_score == 0.7 for c in cs[:10]) and all(c.llm_score is None for c in cs[10:])
    assert all(0 <= c.quality <= 1 for c in cs[10:])


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
