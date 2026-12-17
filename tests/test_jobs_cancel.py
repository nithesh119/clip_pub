"""Jobs start only on an explicit Create request; Cancel works at every stage (also mid-download)."""
import os
import re
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHORTS_NO_YT_WORKER", "1")
os.environ.setdefault("SHORTS_NO_WATCH", "1")

from shorts_creator import download, jobctl, utils  # noqa: E402

FAKE_YTDLP = textwrap.dedent(r'''
    import os, subprocess, sys, time
    args = sys.argv[1:]
    out = args[args.index("-o") + 1].replace("%(ext)s", "f137.mp4")
    mode = os.environ.get("FAKE_MODE", "slow")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])   # like yt-dlp's ffmpeg
    open(os.environ["FAKE_PIDS"], "w").write(f"{os.getpid()} {child.pid}")
    total = 50_000_000
    with open(out + ".part", "wb") as f:
        for i in range(1, 100000):
            if mode == "stall" and i > 3:
                time.sleep(120)          # connection hangs: no more data
            f.write(b"x" * 1000); f.flush()
            print(f"[scprog] downloading {i * 100000} {total} NA 1048576 30 NA NA {out}", flush=True)
            time.sleep(0.05)
''')


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:   # a killed child that is not reaped yet is a zombie: dead for our purposes
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return True


@pytest.fixture
def fake_ytdlp(tmp_path, monkeypatch):
    script = tmp_path / "fake_ytdlp.py"
    script.write_text(FAKE_YTDLP)
    pids = tmp_path / "pids.txt"
    monkeypatch.setattr(download, "ytdlp_cmd", lambda: [sys.executable, str(script)])
    monkeypatch.setenv("FAKE_PIDS", str(pids))
    return pids


def _wait(cond, timeout=10.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_cancel_during_download_kills_ytdlp_tree_and_cleans_up(tmp_path, fake_ytdlp):
    work = tmp_path / "work"
    tok, prog, res = jobctl.CancelToken(), [], {}

    def run():
        with jobctl.use(tok):
            try:
                download.fetch("https://www.youtube.com/watch?v=0x_O_h_MGqg", work, log=lambda m: None,
                               progress=lambda f, d: prog.append((f, d)))
            except BaseException as e:   # noqa: BLE001
                res["e"] = e
    t = threading.Thread(target=run)
    t.start()
    assert _wait(lambda: len(prog) >= 3 and fake_ytdlp.exists()), "no download progress reported"
    fracs = [f for f, _ in prog]
    assert fracs == sorted(fracs) and fracs[-1] > 0 and "video" in prog[-1][1] and "MB" in prog[-1][1]
    ytdlp_pid, child_pid = map(int, fake_ytdlp.read_text().split())
    assert _alive(ytdlp_pid) and _alive(child_pid)
    assert any(p.name.endswith(".part") for p in work.iterdir())
    t0 = time.time()
    tok.cancel()
    t.join(5)
    assert not t.is_alive() and time.time() - t0 < 3
    assert isinstance(res.get("e"), jobctl.Cancelled)
    assert ytdlp_pid in tok.killed
    assert _wait(lambda: not _alive(ytdlp_pid) and not _alive(child_pid), 5), "yt-dlp or its child still running"
    assert list(work.iterdir()) == []                      # partial download removed


def test_download_stall_is_detected_and_reported(tmp_path, fake_ytdlp, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "stall")
    monkeypatch.setenv("YTDLP_STALL_SEC", "1")
    monkeypatch.setattr(download.jobctl, "sleep", lambda s: None)     # skip the pauses between retries
    logs = []
    t0 = time.time()
    with pytest.raises(download.DownloadError) as ei:
        download.fetch("https://youtu.be/x", tmp_path / "w", log=logs.append)
    assert "stalled" in ei.value.message and time.time() - t0 < 30
    assert any("stalled" in m for m in logs)
    assert list((tmp_path / "w").iterdir()) == []          # partial file removed after the final attempt


def test_progress_parsing_ignores_tiny_first_estimate():
    p = download.parse_progress("[scprog] downloading 712 NA 712 1874.8 NA NA NA /a b/source.f616.mp4")
    assert p["frac"] == 0 and p["file"] == "/a b/source.f616.mp4"
    p = download.parse_progress("[scprog] downloading 50 NA NA 10 NA 5 20 /x/s.mp4")
    assert p["frac"] == 0.25
    assert download.parse_progress("[scprog] downloading 25 100 NA 1 2 NA NA s.mp4")["frac"] == 0.25
    assert download.parse_progress("[scprog] finished 100 100 NA NA NA NA NA s.mp4")["frac"] == 1.0
    assert download.parse_progress("[download] 5%") is None


def test_utils_run_is_killed_by_cancel():
    tok = jobctl.CancelToken()
    res = {}

    def run():
        with jobctl.use(tok):
            try:
                utils.run([sys.executable, "-c", "import time; time.sleep(60)"])
            except BaseException as e:   # noqa: BLE001
                res["e"] = e
    t = threading.Thread(target=run)
    t.start()
    assert _wait(lambda: bool(tok._procs))
    pid = next(iter(tok._procs)).pid
    tok.cancel()
    t.join(5)
    assert not t.is_alive() and isinstance(res["e"], jobctl.Cancelled) and not _alive(pid)


# ---------------------------------------------------------------- web queue
@pytest.fixture
def web(monkeypatch):
    import webapp
    webapp.RUNNING.clear()
    webapp.ORDER.clear()
    yield webapp
    for j in list(webapp.JOBS.values()):
        if j.get("status") in ("queued", "running") and j.get("_token"):
            j["_token"].cancel()
    webapp.RUNNING.clear()
    webapp.ORDER.clear()


def test_no_job_without_explicit_create_request(web):
    from starlette.testclient import TestClient
    cl = TestClient(web.app)
    before = len(web.JOBS)
    for data in ({"url": "https://www.youtube.com/watch?v=0x_O_h_MGqg"},
                 {"url": "https://youtu.be/x", "intent": "preview"},
                 {"batch": "https://youtu.be/a\nhttps://youtu.be/b"}):
        r = cl.post("/api/jobs", data=data)
        assert r.status_code == 400 and "Create shorts" in r.json()["detail"]
    assert len(web.JOBS) == before and not web.ORDER
    page = cl.get("/").text
    form = page[page.index('<form id="f"'):page.index("</form>")]
    assert 'type="submit"' not in form and '<button id="go" type="button">' in form   # Enter can't submit
    js = page[page.index("<script>"):]
    assert js.count("fetch('/api/jobs',{method:'POST'") == 1                 # one place creates jobs ...
    create = js[js.index("async function createJobs(){"):]
    assert "fetch('/api/jobs',{method:'POST'" in create[:create.index("let misses=0")]   # ... createJobs()
    assert "$('#go').onclick=()=>createJobs()" in js and "fd.set('intent','create')" in js
    assert "requestSubmit" not in js
    # nothing bound to the link box does more than clear the other source fields
    for m in re.finditer(r"\$\('#url'\)\.(?:addEventListener\('(\w+)'|on(\w+)=)", js):
        assert (m.group(1) or m.group(2)) == "input"


def test_double_click_reuses_the_same_job(web):
    from starlette.testclient import TestClient
    cl = TestClient(web.app)
    web.JOBS["busy0"] = {"id": "busy0", "stage": "render", "progress": 0.5, "status": "running", "log": []}
    web.RUNNING["id"] = "busy0"
    a = cl.post("/api/jobs", data={"intent": "create", "url": "https://youtu.be/dupe"}).json()
    b = cl.post("/api/jobs", data={"intent": "create", "url": "https://youtu.be/dupe"}).json()
    assert a["id"] == b["id"] and b.get("duplicate")
    assert cl.post(f"/api/jobs/{a['id']}/cancel").json()["status"] == "cancelled"


def _fake_pipeline(log_starts, block_ids):
    def run_pipeline(source, opt, progress=None, log=print):
        log_starts.append(source)
        progress("download", 0.1, "video 10% · 1.0/10.0 MB")
        if source in block_ids:                               # e.g. a long ffmpeg step: killed by Cancel
            utils.run([sys.executable, "-c", "import time; time.sleep(60)"])
        progress("render", 0.9)
        return {"clips": []}
    return run_pipeline


def test_cancel_waiting_job_and_running_job_queue_advances(web, monkeypatch):
    starts = []
    monkeypatch.setattr(web, "run_pipeline", _fake_pipeline(starts, {"https://youtu.be/A"}))
    o = web.Options()
    a = web._new_job("https://youtu.be/A", o)
    assert _wait(lambda: web.JOBS[a]["status"] == "running" and web.JOBS[a].get("detail"))
    assert web.JOBS[a]["detail"].startswith("video 10%")
    b = web._new_job("https://youtu.be/B", o)
    c = web._new_job("https://youtu.be/C", o)
    assert _wait(lambda: "Waiting for job " + a in web.JOBS[c].get("waiting", ""))
    assert web.ORDER == [b, c] and web.JOBS[b]["status"] == "queued"
    # cancel a WAITING job: gone from the queue at once
    r = web.cancel_job(b)
    assert r["status"] == "cancelled" and b not in web.ORDER and web.JOBS[b]["status"] == "cancelled"
    # cancel the RUNNING job (blocked in a subprocess): process killed, next job starts right away
    tok = web.JOBS[a]["_token"]
    pid = next(iter(tok._procs)).pid
    t0 = time.time()
    r = web.cancel_job(a)
    assert r["status"] == "cancelled" and time.time() - t0 < 3.5
    assert not _alive(pid)
    assert _wait(lambda: web.JOBS[c]["status"] == "done", 5)
    assert starts == ["https://youtu.be/A", "https://youtu.be/C"]             # B never started
    assert any("Cancelled" in x for x in web.JOBS[a]["log"]) and not web.RUNNING and not web.ORDER
    assert not Path(web.JOBS[a]["_opt"].out).exists()                         # partial output removed


def test_uninterruptible_step_still_frees_the_queue(web, monkeypatch):
    monkeypatch.setattr(web, "CANCEL_GRACE", 0.5)
    finished, entered = threading.Event(), threading.Event()

    def run_pipeline(source, opt, progress=None, log=print):
        if "slow" in source:
            progress("score", 0.5)
            entered.set()
            time.sleep(6)                 # e.g. a long AI call: no cancel check in here
            finished.set()
            return {"clips": []}
        return {"clips": []}
    monkeypatch.setattr(web, "run_pipeline", run_pipeline)
    a = web._new_job("https://youtu.be/slow", web.Options())
    assert entered.wait(5)
    b = web._new_job("https://youtu.be/next", web.Options())
    web.cancel_job(a)
    assert _wait(lambda: web.JOBS[b]["status"] == "done", 4) and not finished.is_set()
    assert web.JOBS[a]["status"] == "cancelled"
    assert finished.wait(10)
    time.sleep(0.2)
    assert web.JOBS[a]["status"] == "cancelled"        # the late finish doesn't turn it into "done"
