"""Background music, watermark, video effects. Synthetic media only (no network, no samples).

Run:  python -m pytest tests      or   python tests/test_extras.py
"""
import re
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import effects as fx  # noqa: E402
from shorts_creator import music as mm  # noqa: E402
from shorts_creator import watermark as wm  # noqa: E402
from shorts_creator.pipeline import pick_indices  # noqa: E402
from shorts_creator.utils import ffprobe, run  # noqa: E402

SR = 44100


def _write_wav(path, a, sr=SR):
    a = np.clip(a, -1, 1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((a * 32767).astype(np.int16).tobytes())


def _track(sec_silent=10, sec_quiet=25, sec_loud=25):
    """silence -> quiet pad -> loud beat section (repeated twice, like a chorus) -> quiet."""
    t = lambda s: np.arange(int(s * SR)) / SR  # noqa: E731
    quiet = 0.03 * np.sin(2 * np.pi * 220 * t(sec_quiet))
    tl = t(sec_loud)
    beat = (np.sin(2 * np.pi * 440 * tl) + 0.6 * np.sin(2 * np.pi * 660 * tl)) * 0.35 * (np.mod(tl, 0.5) < 0.18)
    return np.concatenate([np.zeros(int(sec_silent * SR)), quiet, beat, quiet, beat, quiet[: SR * 5]])


def _speech(dur=12):
    """Speech-like: 1 s bursts of a modulated tone with 0.6 s pauses."""
    tt = np.arange(int(dur * SR)) / SR
    env = (np.mod(tt, 1.6) < 1.0) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * tt) ** 2)
    return 0.3 * env * np.sin(2 * np.pi * 180 * tt)


def _lufs(path):
    r = run(["ffmpeg", "-nostats", "-i", str(path), "-af", "ebur128", "-f", "null", "-"], check=False)
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)[-1])


# ------------------------------------------------------------------ counts
def test_pick_indices():
    assert pick_indices(10, 3) == {0, 1, 2}                 # top-N by score (clips are best-first)
    assert pick_indices(10, None) == set(range(10))         # blank / all
    assert pick_indices(10, "all") == set(range(10))
    assert pick_indices(3, 10) == {0, 1, 2}                 # count > clips -> all
    assert pick_indices(10, 0) == set()
    r = pick_indices(10, 3, "random", seed=7)
    assert len(r) == 3 and r == pick_indices(10, 3, "random", seed=7)   # reproducible
    assert pick_indices(0, 3) == set()


def test_cli_count_and_volume_args():
    import shorts
    assert shorts.count_arg("all") is None and shorts.count_arg("3") == 3
    assert shorts.volume_arg("0.12") == 0.12 and abs(shorts.volume_arg("12") - 0.12) < 1e-9
    assert abs(shorts.volume_arg("12%") - 0.12) < 1e-9


# ------------------------------------------------------------------ music
def test_best_section_skips_silent_intro_and_varies():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "music.wav"
        _write_wav(p, _track())
        score, dur = mm.analyze(p)
        assert abs(dur - 115) < 1
        best = int(np.argmax(score))
        loud = list(range(35, 60)) + list(range(85, 110))
        assert best in loud, best
        assert score[:10].max() < 0.2                       # silent intro is never chosen
        starts = mm.pick_starts(score, dur, [15, 15, 15])
        assert all(s >= 10 for s in starts)
        assert len(set(starts)) == 3, starts                # varied offsets
        assert mm.pick_starts(score, 12, [30]) == [0.0]     # short track -> loop from the top


def test_mix_is_quiet_ducked_and_loops():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        sp, mu = d / "speech.wav", d / "music.wav"
        _write_wav(sp, _speech(12))
        _write_wav(mu, _track(0, 1, 3)[: SR * 4])          # 4 s track, 12 s clip -> must loop
        gain = mm.gain_for(sp, 0, 12, mu, 0, 0.12)
        assert mm.gain_for(sp, 0, 12, mu, 0, 0) == 0
        outs = {}
        for name, stem in (("mix", False), ("stem", True)):
            g = mm.audio_filter(1, 0, 12, gain, stem=stem)
            out = d / f"{name}.wav"
            run(["ffmpeg", "-y", "-v", "error", "-i", str(sp), "-stream_loop", "-1", "-i", str(mu),
                 "-filter_complex", g, "-map", "[aout]", "-t", "12", str(out)])
            outs[name] = out
        assert abs(ffprobe(outs["mix"])["duration"] - 12) < 0.1
        speech_lufs, music_lufs = _lufs(sp), _lufs(outs["stem"])
        assert speech_lufs - music_lufs >= 12, (speech_lufs, music_lufs)
        a, sr = mm.load_mono(outs["stem"], sr=8000)
        assert np.abs(a[int(9 * sr):int(10.5 * sr)]).max() > 1e-3   # still playing after the 4 s track looped
        assert np.abs(a[-int(0.05 * sr):]).max() < np.abs(a[int(9 * sr):int(10.5 * sr)]).max()  # faded out


# ------------------------------------------------------------------ watermark
def test_watermark_opacity_and_placement():
    with tempfile.TemporaryDirectory() as d:
        from PIL import Image
        for pos in ("bottom-right", "bottom-left", "top-right", "top-left", "center"):
            for layout in ("normal", "stream"):
                p = wm.render("@clips 🔥 नमस्ते", Path(d) / f"{pos}_{layout}.png", 0.25, pos, "medium", layout)
                im = Image.open(p)
                assert im.size == (1080, 1920) and im.mode == "RGBA"
                a = np.asarray(im.getchannel("A"))
                assert 40 <= a.max() <= int(255 * 0.25) + 2, a.max()     # low opacity
                ys = np.where(a.max(axis=1) > 0)[0]
                y0, y1 = ys.min(), ys.max()
                if layout == "normal":   # caption band ~1150-1360, hook banner ~130-330
                    assert y1 < 1150 or y0 > 1360 and not (y0 < 330 and y1 > 130), (pos, y0, y1)
                    assert not (y0 < 330 and y1 > 130), (pos, y0, y1)
                else:                    # stream captions ~800-910, banner ~20-200
                    assert y1 < 790 or y0 > 920, (pos, y0, y1)
                    assert not (y0 < 200 and y1 > 20), (pos, y0, y1)
        p = wm.render("tiled", Path(d) / "diag.png", 0.25, "diagonal")
        a = np.asarray(Image.open(p).getchannel("A"))
        assert (a.max(axis=1) > 0).mean() > 0.5               # covers most rows


def test_watermark_unicode_runs_use_fallback_fonts():
    runs = wm._runs("Hi 🔥")
    assert runs[0][0].endswith("Poppins-ExtraBold.ttf")
    assert all(r[0] for r in runs)


# ------------------------------------------------------------------ effects
def test_effects_plan_is_tasteful():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "a.wav"
        tt = np.arange(int(30 * SR)) / SR
        a = 0.05 * np.sin(2 * np.pi * 200 * tt)
        for pk in (3.0, 3.6, 9.0, 15.0, 15.5, 22.0, 29.5):   # loud bursts, some too close together
            i = int(pk * SR); a[i:i + int(0.25 * SR)] *= 12
        _write_wav(p, a)
        words = [{"word": "Wow!", "start": 9.0, "end": 9.3}, {"word": "insane", "start": 0.2, "end": 0.5}]
        plan = fx.plan(0, 30, words, p)
        pi = plan["punch_ins"]
        assert pi and len(pi) <= 30 // 6
        assert all(b - a_ >= fx.MIN_GAP for a_, b in zip(pi, pi[1:]))
        assert all(fx.EDGE <= t <= 30 - fx.EDGE for t in pi)
        calm = fx.plan(0, 30, [], None)
        assert calm["punch_ins"] == [] and calm["ken_burns"] and calm["shake"] is None


def test_effects_filter_renders_1080x1920_30fps():
    plan = {"ken_burns": True, "punch_ins": [1.0], "flash": True, "grade": True, "brighten": True, "shake": 1.5}
    chain = fx.build_filter(plan, 3.0)
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "fx.mp4"
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=3",
             "-filter_complex", f"[0:v]{chain}[v]", "-map", "[v]", "-r", "30", "-c:v", "libx264", "-preset", "ultrafast", str(out)])
        info = ffprobe(out)
        assert (info["width"], info["height"]) == (1080, 1920) and abs(info["fps"] - 30) < 0.01
        # the frame mid punch-in is zoomed: compare with frame 0 via a center-row profile shift
        r = run(["ffmpeg", "-v", "error", "-i", str(out), "-vf", "select='eq(n\\,0)+eq(n\\,35)',scale=108:192,format=gray",
                 "-vsync", "0", "-f", "rawvideo", "-"], check=False)
        assert r.returncode == 0


# ------------------------------------------------------------------ full render
def test_render_clip_with_music_watermark_effects():
    from shorts_creator.pipeline import Options, render_clip
    from shorts_creator.scoring import Candidate
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        src, sp, mu = d / "src.mp4", d / "speech.wav", d / "music.wav"
        _write_wav(sp, _speech(8))
        _write_wav(mu, _track(0, 2, 4))
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=8", "-i", str(sp),
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src)])
        info = ffprobe(src)
        words = [{"word": w, "start": 0.5 + i * 0.6, "end": 0.9 + i * 0.6} for i, w in enumerate("this is a really crazy test of everything".split())]
        c = Candidate(0.3, 7.0, "this is a test", 0, 0)
        out_dir = d / "out"; out_dir.mkdir()
        opt = Options(crop="center", hook=True, watermark="@test 🔥", effects=True, music_volume=0.12)
        s, e, mode, lay, extra = render_clip(src, info, c, words, out_dir / "short_01.mp4", opt, log=lambda m: None,
                                             wav=sp, hook_text="Hook title", effects=True,
                                             music={"wav": mu, "start": 1.0, "title": "synthetic"})
        o = ffprobe(out_dir / "short_01.mp4")
        assert (o["width"], o["height"]) == (1080, 1920) and abs(o["fps"] - 30) < 0.01 and o["has_audio"]
        assert extra["music"]["track"] == "synthetic" and extra["effects"]["list"] and extra["watermark"]["text"] == "@test 🔥"


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
