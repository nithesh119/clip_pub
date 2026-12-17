"""Render progress from ffmpeg, stall warning only on a real stop, Cancel during rendering, effect caps."""
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import effects as fx, jobctl, pipeline, utils  # noqa: E402


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return True


def _wait(cond, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_ffmpeg_progress_is_reported_from_out_time(tmp_path):
    seen = []
    utils.run_ffmpeg_progress(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4",
                               "-vf", "noise=alls=20:allf=t", "-c:v", "libx264", "-preset", "medium",
                               str(tmp_path / "o.mp4")], 4.0, on_progress=seen.append)
    assert seen[-1] == 1.0 and len(seen) >= 2 and seen == sorted(seen)


FAKE = """#!/usr/bin/env python3
import sys, time
mode = sys.argv[-1]
t = 0
for i in range(8):
    if mode == "advancing":
        t += 100000                       # slow but moving: 0.1 s of video per 0.4 s
    elif i == 0:
        t = 1000000                       # one update, then frozen
    print(f"out_time_us={t}", flush=True)
    print("progress=continue", flush=True)
    time.sleep(0.4)
"""


@pytest.mark.parametrize("mode,expect_stall", [("advancing", False), ("frozen", True)])
def test_stall_warning_only_when_out_time_stops(tmp_path, mode, expect_stall):
    fake = tmp_path / "fake_ffmpeg"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    stalls, seen = [], []
    utils.run_ffmpeg_progress([str(fake), mode], 10.0, on_progress=seen.append, stall_after=1.0,
                              on_stall=stalls.append)
    assert bool(stalls) is expect_stall
    if not expect_stall:
        assert len(seen) >= 3          # progress kept coming although the render is slow


@pytest.fixture(scope="module")
def src_video(tmp_path_factory):
    d = tmp_path_factory.mktemp("rp")
    p = d / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=40",
                    "-f", "lavfi", "-i", "sine=f=220:d=40", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-shortest", str(p)], check=True)
    return p


def test_cancel_kills_running_ffmpeg_render(src_video, tmp_path):
    info = utils.ffprobe(src_video)
    words = [{"word": w, "start": 1 + i * 0.5, "end": 1.4 + i * 0.5} for i, w in enumerate("this is amazing! wow".split())]
    opt = pipeline.Options(out=str(tmp_path), effects=True, effects_list=tuple(fx.ALL_EFFECTS), hook=False,
                           crop="center", use_llm=False, preset="slow")
    tok, prog, res, logs = jobctl.CancelToken(), [], {}, []

    def run():
        with jobctl.use(tok):
            try:
                pipeline.render_clip(src_video, info, SimpleNamespace(start=0.5, end=39.0), words,
                                     tmp_path / "short_01.mp4", opt, log=logs.append, effects=True, seed=1,
                                     progress=lambda f, note=None: prog.append((f, note)))
            except BaseException as e:   # noqa: BLE001
                res["e"] = e
    t = threading.Thread(target=run)
    t.start()
    assert _wait(lambda: any(f > 0.01 for f, n in prog) or not t.is_alive(), 60), (prog, res)
    assert t.is_alive(), res
    procs = list(tok._procs)
    assert procs and all(_alive(p.pid) for p in procs)          # the ffmpeg render is running
    t0 = time.time()
    tok.cancel()
    t.join(10)
    assert not t.is_alive() and time.time() - t0 < 5
    assert isinstance(res.get("e"), jobctl.Cancelled)
    assert _wait(lambda: not any(_alive(p.pid) for p in procs), 5)
    fr = [f for f, n in prog if n is None]
    assert fr == sorted(fr) and 0 < fr[-1] < 1
    assert any("max 2 heavy effects" in m for m in logs)


def test_heavy_effects_capped_but_picks_kept():
    kept, dropped = fx.cap_heavy(fx.ALL_EFFECTS, seed=5)
    heavy_kept = [e for e in kept if e in fx.HEAVY]
    assert len(heavy_kept) == 2 and len(dropped) == len(fx.HEAVY) - 2
    assert [e for e in kept if e not in fx.HEAVY] == [e for e in fx.ALL_EFFECTS if e not in fx.HEAVY]
    assert fx.cap_heavy(["glitch", "grain", "grade"], 1) == (["glitch", "grain", "grade"], [])
    assert fx.cap_heavy(fx.ALL_EFFECTS, 5) == fx.cap_heavy(fx.ALL_EFFECTS, 5)          # reproducible
    for s in range(300):                                    # random / none picked: 2-3, never all
        mix = fx.random_mix(s)
        assert 2 <= len(mix) <= 3


def _run_graph(chain, tmp_path, vig=False):
    png = fx.vignette_png(tmp_path / "v.png") if vig else None
    inputs = ["-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=3"]
    g = ""
    if vig:
        inputs += ["-loop", "1", "-framerate", "30", "-t", "3", "-i", str(png)]
        g = "[1:v]format=yuva420p[vig];"
    g += f"[0:v]{chain}[v]"
    r = subprocess.run(["ffmpeg", "-v", "error", *inputs, "-filter_complex", g, "-map", "[v]", "-t", "3", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-500:]


def test_effect_combinations_render_and_never_hang(tmp_path):
    words = [{"word": "wow!", "start": 0.6 + i, "end": 0.9 + i} for i in range(3)]
    combos = [fx.ALL_EFFECTS, fx.cap_heavy(fx.ALL_EFFECTS, 3)[0]] + [fx.random_mix(s) for s in range(4)]
    rnd = random.Random(7)
    combos += [rnd.sample(fx.ALL_EFFECTS, rnd.randint(1, 14)) for _ in range(3)]
    for k, combo in enumerate(combos):
        p = fx.plan(0, 3.0, words, None, chosen=combo)
        use_vig = bool(fx.needs_vignette(p)) and k % 2 == 0
        t0 = time.time()
        _run_graph(fx.build_filter(p, 3.0, vig="vig" if use_vig else None), tmp_path, vig=use_vig)
        assert time.time() - t0 < 60
    # no RGB-only or per-pixel filters that slow every frame of the clip
    chain = fx.build_filter(fx.plan(0, 3.0, words, None, chosen=fx.ALL_EFFECTS), 3.0, vig="vig")
    for slow in ("rgbashift", "colorbalance", "color=white", "vignette="):
        assert slow not in chain
