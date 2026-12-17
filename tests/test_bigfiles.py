"""Large uploads, local file paths, queue visibility and long-audio transcription plumbing.

A real uvicorn server on a free port is used (real HTTP streaming), no extra test dependencies.
Run:  python -m pytest tests      or   python tests/test_bigfiles.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="shorts_big_"))
os.environ["SHORTS_OUT"] = str(TMP / "out")

import uvicorn  # noqa: E402

import webapp  # noqa: E402
from shorts_creator import pipeline, scoring, transcribe as tr  # noqa: E402
from shorts_creator.utils import ffmpeg_bin  # noqa: E402

_SRV = {}


def base():
    if "url" not in _SRV:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        srv = uvicorn.Server(uvicorn.Config(webapp.app, host="127.0.0.1", port=port, log_level=os.environ.get("TEST_LOG", "warning")))
        threading.Thread(target=srv.run, daemon=True).start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        _SRV.update(url=f"http://127.0.0.1:{port}", srv=srv)
    return _SRV["url"]


def call(method, path, body=None, data=None, ctype=None):
    headers = {}
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif ctype:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(base() + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def form(fields, intent="create"):
    fields = ({"intent": intent} if intent else {}) | dict(fields)
    b = "----t" + os.urandom(6).hex()
    out = b""
    for k, v in fields.items():
        out += f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    out += f"--{b}--\r\n".encode()
    return out, f"multipart/form-data; boundary={b}"


class remote:
    """Pretend requests come from another device on the Wi-Fi."""
    def __enter__(self):
        self.saved = set(webapp.LOCAL_HOSTS)
        webapp.LOCAL_HOSTS.clear()

    def __exit__(self, *a):
        webapp.LOCAL_HOSTS.update(self.saved)


def test_chunked_upload_resume_and_guards():
    payload = os.urandom(5 * 1024 * 1024 + 123)
    code, st = call("POST", "/api/uploads", {"name": "C:\\Users\\me\\Videos\\my stream.mp4", "size": len(payload),
                                             "kind": "video", "fingerprint": "my stream.mp4|x|1"})
    assert code == 200 and st["received"] == 0, st
    uid, n = st["id"], 2 * 1024 * 1024
    code, r = call("PUT", f"/api/uploads/{uid}?offset=0", data=payload[:n], ctype="application/octet-stream")
    assert code == 200 and r == {"received": n, "done": False}
    # a retried / out-of-order chunk is refused with the real position (no corruption)
    code, r = call("PUT", f"/api/uploads/{uid}?offset=0", data=payload[:n], ctype="application/octet-stream")
    assert code == 409 and r["received"] == n
    # picking the same file again resumes instead of starting over
    code, again = call("POST", "/api/uploads", {"name": "my stream.mp4", "size": len(payload), "kind": "video",
                                                "fingerprint": "my stream.mp4|x|1"})
    assert again["id"] == uid and again["received"] == n
    # oversize chunk -> 413 and the file is left as it was
    code, r = call("PUT", f"/api/uploads/{uid}?offset={n}", data=payload[n:] + b"extra", ctype="application/octet-stream")
    assert code == 413
    assert call("GET", f"/api/uploads/{uid}")[1]["received"] == n
    code, r = call("PUT", f"/api/uploads/{uid}?offset={n}", data=payload[n:], ctype="application/octet-stream")
    assert code == 200 and r["done"] is True
    m = webapp._meta(uid)
    assert Path(m["path"]).read_bytes() == payload and not Path(m["part"]).exists()
    assert Path(m["path"]).name.endswith("_my stream.mp4")          # basename only, Windows-safe
    # wrong type, empty, too big for the disk
    assert call("POST", "/api/uploads", {"name": "x.exe", "size": 10, "kind": "video"})[0] == 400
    assert call("POST", "/api/uploads", {"name": "x.mp4", "size": 0, "kind": "video"})[0] == 400
    code, r = call("POST", "/api/uploads", {"name": "x.mp4", "size": 10 ** 15, "kind": "video"})
    assert code in (413, 507) and "GB" in r["detail"]
    assert call("PUT", "/api/uploads/../../etc?offset=0", data=b"x")[0] == 404


def test_local_path_only_from_this_pc():
    vid = TMP / "local video.mp4"
    vid.write_bytes(b"\0" * 100)
    for field in ("local_path", "url"):
        with remote():
            data, ct = form({field: str(vid), "num_clips": "1"})
            code, r = call("POST", "/api/jobs", data=data, ctype=ct)
            assert code in (400, 403), (field, code, r)
            assert str(TMP) not in json.dumps(r)                     # nothing about the PC's files leaks
        with remote():
            assert call("GET", "/api/browse?path=" + str(TMP))[0] == 403
            assert call("GET", "/api/info")[1]["local"] is False
    assert call("GET", "/api/info")[1]["local"] is True
    code, r = call("GET", "/api/browse?path=" + urllib.request.quote(str(TMP)))
    assert code == 200 and [f["name"] for f in r["files"]] == ["local video.mp4"], r
    assert call("GET", "/api/browse")[0] == 200
    data, ct = form({"local_path": str(TMP / "missing.mp4")})
    code, r = call("POST", "/api/jobs", data=data, ctype=ct)
    assert code == 400 and "not found" in r["detail"]


def test_job_logs_immediately_and_queue_is_visible():
    vid = TMP / "q.mp4"
    vid.write_bytes(b"\0" * 100)
    webapp.RUNNING["id"] = "busyjob"     # another job is "running"
    webapp.JOBS["busyjob"] = {"id": "busyjob", "stage": "transcribe", "progress": 0.42, "status": "running", "log": []}
    try:
        data, ct = form({"local_path": f'"{vid}"', "num_clips": "1"})
        code, r = call("POST", "/api/jobs", data=data, ctype=ct)
        assert code == 200, r
        jid = r["id"]
        j = call("GET", f"/api/jobs/{jid}")[1]
        assert "created" in j["log"][0] and "q.mp4" in j["log"][0]
        time.sleep(1.5)
        j = call("GET", f"/api/jobs/{jid}")[1]
        assert "Waiting for job busyjob" in j["waiting"] and "transcribing 42%" in j["waiting"], j
        assert any("Waiting for job busyjob" in x for x in j["log"])
        assert call("POST", f"/api/jobs/{jid}/cancel")[0] == 200
        assert call("GET", f"/api/jobs/{jid}")[1]["status"] == "cancelled"     # immediately, no waiting
        assert jid not in webapp.ORDER
    finally:
        webapp.RUNNING.pop("id", None)


def test_failing_job_reports_error_not_waiting():
    bad = TMP / "broken.mp4"
    bad.write_bytes(b"not a video at all" * 100)
    data, ct = form({"local_path": str(bad), "num_clips": "1", "use_llm": "false"})
    code, r = call("POST", "/api/jobs", data=data, ctype=ct)
    assert code == 200
    for _ in range(100):
        j = call("GET", f"/api/jobs/{r['id']}")[1]
        if j["status"] in ("error", "done"):
            break
        time.sleep(0.2)
    assert j["status"] == "error" and j["error"], j


def _speech_wav(path, secs, gaps):
    sr = 16000
    t = np.arange(int(secs * sr)) / sr
    a = 0.3 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
    for g in gaps:                                   # silent gaps = natural cut points
        a[int(g * sr):int((g + 0.4) * sr)] = 0
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((a * 32767).astype(np.int16).tobytes())


def test_chunks_cut_at_quiet_points():
    wav = TMP / "long.wav"
    _speech_wav(wav, 130, gaps=[52.3, 101.7])
    chunks, total = tr.plan_chunks(wav, chunk_s=60)
    assert abs(total - 130) < 0.01
    assert chunks[0][0] == 0 and chunks[-1][1] == round(total, 3)
    assert all(a[1] == b[0] for a, b in zip(chunks, chunks[1:]))         # contiguous, nothing lost
    assert 52.3 <= chunks[0][1] <= 52.7 and 101.7 <= chunks[1][1] <= 102.1, chunks
    db, hop = scoring.loudness_profile(wav)                               # streamed in blocks
    assert len(db) == int(130 / hop)


def test_extract_audio_progress_and_cache():
    vid = TMP / "tone.mp4"
    subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=10", "-f", "lavfi",
                    "-i", "sine=frequency=300", "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    str(vid)], check=True)
    seen = []
    wav = tr.extract_audio(vid, TMP / "a" / "audio.wav" if (TMP / "a").mkdir() is None else None, duration=20,
                           progress=seen.append)
    with wave.open(str(wav)) as w:
        assert (w.getframerate(), w.getnchannels()) == (16000, 1)
    assert seen[-1] == 1.0 and len(seen) >= 2 and seen == sorted(seen)
    t0 = time.time()
    tr.extract_audio(vid, wav, duration=20, progress=lambda f: None)       # cached -> instant
    assert time.time() - t0 < 0.2

    def boom(f):
        raise RuntimeError("cancel")
    (TMP / "b").mkdir()
    try:
        tr.extract_audio(vid, TMP / "b" / "audio.wav", duration=20, progress=boom)
        raise AssertionError("should raise")
    except RuntimeError:
        pass
    assert not any((TMP / "b").iterdir())                                 # no half-written audio left behind


def test_source_key_same_content_same_cache():
    a, b, c = TMP / "k1.mp4", TMP / "k2_copy.mp4", TMP / "k3.mp4"
    data = os.urandom(9 << 20)
    a.write_bytes(data)
    b.write_bytes(data)
    c.write_bytes(data[:-1] + b"\x00" if data[-1] else data[:-1] + b"\x01")
    assert pipeline.source_key(str(a)) == pipeline.source_key(str(b))      # re-upload hits the transcript cache
    assert pipeline.source_key(str(a)) != pipeline.source_key(str(c))
    assert pipeline.source_key("https://youtu.be/x") != pipeline.source_key("https://youtu.be/y")


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
