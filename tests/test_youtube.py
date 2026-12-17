"""YouTube posting: publishAt formatting, Pacific quota day, slot assignment, persistent queue with daily cap,
retries, metadata generation (heuristic + mocked LLM), mocked YouTube API uploads, localhost-only guard.
No network: the YouTube service and LLM calls are fakes."""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHORTS_NO_YT_WORKER", "1")

from shorts_creator import llm  # noqa: E402
from shorts_creator import metadata as meta  # noqa: E402
from shorts_creator import youtube as yt  # noqa: E402
from shorts_creator.ytqueue import MAX_ATTEMPTS, UploadQueue, estimate_late, make_uploader  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc


@pytest.fixture(autouse=True)
def iso_env(tmp_path, monkeypatch):
    monkeypatch.setenv("YT_APP_DIR", str(tmp_path))
    monkeypatch.setenv("YT_TIMEZONE", "Asia/Kolkata")
    monkeypatch.delenv("YT_DAILY_UPLOADS", raising=False)
    monkeypatch.delenv("YT_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("YT_TOKEN_FILE", raising=False)
    monkeypatch.setenv("YT_QUEUE_FILE", str(tmp_path / "youtube_queue.json"))
    monkeypatch.setenv("LLM_STATE_FILE", str(tmp_path / "llm_state.json"))
    for k in list(os.environ):
        if k.endswith(("_API_KEY", "_TOKEN")) and k != "YT_TOKEN_FILE":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    llm.new_run()
    yield


def http_error(status, reason, message="x"):
    import httplib2
    from googleapiclient.errors import HttpError
    body = json.dumps({"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}).encode()
    return HttpError(httplib2.Response({"status": status}), body)


# ------------------------------------------------------------------ time helpers
def test_publish_at_rfc3339_utc():
    assert yt.format_publish_at(datetime(2026, 11, 26, 9, 0, tzinfo=IST)) == "2026-11-26T03:30:00Z"
    assert yt.format_publish_at(datetime(2026, 11, 26, 9, 0)) == "2026-11-26T03:30:00Z"   # naive = YT_TIMEZONE
    assert yt.format_publish_at(datetime(2026, 11, 26, 3, 30, 15, 999, tzinfo=UTC)) == "2026-11-26T03:30:15Z"
    assert yt.parse_local("2026-11-26T09:00") == datetime(2026, 11, 26, 3, 30, tzinfo=UTC)
    assert yt.parse_local("2026-11-26 19:45") == datetime(2026, 11, 26, 14, 15, tzinfo=UTC)
    with pytest.raises(ValueError):
        yt.parse_local("tomorrow")


def test_quota_day_resets_at_pacific_midnight():
    # 25 Nov is PST (UTC-8): the day flips at 08:00 UTC = 13:30 IST
    assert yt.quota_day(datetime(2026, 11, 25, 7, 59, tzinfo=UTC)) == "2026-11-24"
    assert yt.quota_day(datetime(2026, 11, 25, 8, 0, tzinfo=UTC)) == "2026-11-25"
    assert yt.next_quota_reset(datetime(2026, 11, 25, 12, 0, tzinfo=UTC)) == datetime(2026, 11, 26, 8, 0, tzinfo=UTC)
    # summer (PDT, UTC-7)
    assert yt.next_quota_reset(datetime(2026, 7, 1, 12, 0, tzinfo=UTC)) == datetime(2026, 7, 2, 7, 0, tzinfo=UTC)


def test_parse_times():
    assert yt.parse_times("09:00, 14:00, 19:00") == [(9, 0), (14, 0), (19, 0)]
    assert yt.parse_times(["7pm", "9", "12am", "9:00"]) == [(0, 0), (9, 0), (19, 0)]
    with pytest.raises(ValueError):
        yt.parse_times("25:00")


# ------------------------------------------------------------------ slot assignment
NOW = datetime(2026, 11, 25, 6, 0, tzinfo=UTC)      # 11:30 IST


def test_assign_slots_spreads_per_day():
    s = yt.assign_slots(7, 3, "09:00,14:00,19:00", "2026-11-26", 14, now=NOW)
    local = [x.astimezone(IST).strftime("%m-%d %H:%M") for x in s]
    assert local == ["11-26 09:00", "11-26 14:00", "11-26 19:00", "11-27 09:00", "11-27 14:00", "11-27 19:00",
                     "11-28 09:00"]
    assert yt.format_publish_at(s[0]) == "2026-11-26T03:30:00Z"


def test_assign_slots_skips_past_and_taken_and_capacity():
    s = yt.assign_slots(3, 3, "09:00,14:00,19:00", date(2026, 11, 25), 2, now=NOW,
                        taken=["2026-11-25T13:30:00Z"])       # 19:00 IST today taken
    local = [x.astimezone(IST).strftime("%d %H:%M") for x in s]
    assert local == ["25 14:00", "26 09:00", "26 14:00"]       # 09:00 today already passed
    with pytest.raises(ValueError, match="free future slots"):
        yt.assign_slots(42, 3, "09:00,14:00,19:00", "2026-11-26", 13, now=NOW)
    assert len(yt.assign_slots(42, 3, "09:00,14:00,19:00", "2026-11-26", 14, now=NOW)) == 42   # 3 x 14
    with pytest.raises(ValueError, match="at least 3 times"):
        yt.assign_slots(3, 3, "09:00,14:00", "2026-11-26", 2, now=NOW)
    assert yt.assign_slots(0, 3, "9,14,19", "2026-11-26", 1, now=NOW) == []


# ------------------------------------------------------------------ queue
def _clip(tmp_path, name="short_01"):
    f = tmp_path / f"{name}.mp4"
    f.write_bytes(b"\0" * 1024)
    meta.save(f, {"title": f"Title {name}", "description": "desc", "hashtags": ["#shorts", "#test"]})
    return f


class FakeUploader:
    def __init__(self, errors=()):
        self.errors = list(errors)
        self.calls = []

    def __call__(self, item, m):
        self.calls.append((item["file"], m["title"], item.get("publish_at"), item.get("privacy")))
        if self.errors:
            e = self.errors.pop(0)
            if e:
                raise e
        return f"vid{len(self.calls)}"


def test_queue_daily_cap_and_pacific_reset(tmp_path):
    q = UploadQueue(cap=6)
    for i in range(8):
        q.add(str(_clip(tmp_path, f"short_{i:02d}")))
    up = FakeUploader()
    day1 = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)
    res = q.process_all(up, now_fn=lambda: day1)
    assert res == {"posted": 6, "quota": 1}
    assert q.used_today(day1) == 6 and q.remaining(day1) == 0
    st = [i["status"] for i in q.items()]
    assert st.count("posted") == 6 and st.count("pending") == 2
    assert q.items()[0]["url"] == "https://youtube.com/shorts/vid1"
    # still the same Pacific day at 07:59 UTC next day
    assert q.process_one(up, now=datetime(2026, 11, 26, 7, 59, tzinfo=UTC)) == "quota"
    day2 = datetime(2026, 11, 26, 8, 1, tzinfo=UTC)
    assert q.remaining(day2) == 6
    assert q.process_all(up, now_fn=lambda: day2) == {"posted": 2, "idle": 1}


def test_cap_from_env(monkeypatch):
    monkeypatch.setenv("YT_DAILY_UPLOADS", "10")
    assert UploadQueue().cap == 10
    monkeypatch.setenv("YT_DAILY_UPLOADS", "oops")
    assert UploadQueue().cap == 6


def test_queue_persists_and_resumes(tmp_path):
    q = UploadQueue()
    a = q.add(str(_clip(tmp_path, "short_01")), publish_at="2026-11-26T03:30:00Z", privacy="public")
    b = q.add(str(_clip(tmp_path, "short_02")))
    assert a["privacy"] == "private" and a["publish_at"] == "2026-11-26T03:30:00Z"   # scheduled -> private + publishAt
    q.get(b["id"])["status"] = "uploading"         # app killed mid-upload
    q.count_upload(NOW)
    q.save()
    q2 = UploadQueue()
    assert [i["status"] for i in q2.items()] == ["pending", "pending"]
    assert "Resumed" in q2.get(b["id"])["note"]
    assert q2.used_today(NOW) == 1                  # counter survives restarts
    # adding the same clip again updates instead of duplicating
    q2.add(str(tmp_path / "short_02.mp4"), privacy="unlisted")
    assert len(q2.items()) == 2 and q2.get(b["id"])["privacy"] == "unlisted"


def test_scheduled_upload_and_past_time_moved(tmp_path):
    q = UploadQueue()
    q.add(str(_clip(tmp_path, "short_01")), publish_at="2026-11-26T03:30:00Z")      # 26 Nov 09:00 IST
    late = datetime(2026, 11, 26, 4, 0, tzinfo=UTC)                                  # app was off until 09:30 IST
    up = FakeUploader()
    assert q.process_one(up, now=late) == "scheduled"
    it = q.items()[0]
    assert it["publish_at"] == "2026-11-27T03:30:00Z"                                # same time next day
    assert "moved to" in it["note"] and up.calls[0][2] == "2026-11-27T03:30:00Z"
    assert it["status"] == "scheduled"


def test_quota_exceeded_stops_for_the_day(tmp_path):
    q = UploadQueue(cap=6)
    q.add(str(_clip(tmp_path, "short_01")))
    q.add(str(_clip(tmp_path, "short_02")))
    up = FakeUploader([http_error(403, "quotaExceeded")])
    assert q.process_one(up, now=NOW) == "quota"
    assert q.remaining(NOW) == 0 and q.items()[0]["status"] == "pending"
    assert q.process_one(up, now=NOW) == "quota" and len(up.calls) == 1       # no more calls today
    assert q.process_one(up, now=NOW + timedelta(days=1)) == "posted"


def test_transient_retry_then_fail_and_manual_retry(tmp_path):
    q = UploadQueue()
    q.add(str(_clip(tmp_path)))
    up = FakeUploader([http_error(503, "backendError")] * MAX_ATTEMPTS)
    t = NOW
    assert q.process_one(up, now=t) == "retry"
    it = q.items()[0]
    assert it["status"] == "pending" and it["next_try"] > t.timestamp()
    assert q.process_one(up, now=t) == "idle"            # waits for the backoff
    for _ in range(MAX_ATTEMPTS - 1):
        t = t + timedelta(hours=2)
        r = q.process_one(up, now=t)
    assert r == "failed" and q.items()[0]["status"] == "failed" and "Gave up" in q.items()[0]["error"]
    q.retry(it["id"])
    assert q.process_one(up, now=t) == "posted"


def test_fatal_and_auth_errors_and_cancel(tmp_path):
    q = UploadQueue()
    a = q.add(str(_clip(tmp_path, "short_01")))
    up = FakeUploader([http_error(400, "invalidTitle", "bad title")])
    assert q.process_one(up, now=NOW) == "failed"
    assert "invalidTitle" in q.get(a["id"])["error"]
    from google.auth.exceptions import RefreshError
    b = q.add(str(_clip(tmp_path, "short_02")))
    assert q.process_one(FakeUploader([RefreshError("invalid_grant")]), now=NOW) == "auth"
    assert "Reconnect YouTube in the dashboard" in q.get(b["id"])["error"]
    q.cancel(b["id"])
    assert q.get(b["id"])["status"] == "cancelled"
    assert q.process_one(FakeUploader(), now=NOW) == "idle"


def test_estimate_late_warns_when_cap_too_small(tmp_path):
    q = UploadQueue(cap=6)
    now = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)
    slots = yt.assign_slots(9, 9, ",".join(f"{h}:00" for h in range(9, 18)), "2026-11-26", 1, now=now)
    assert estimate_late(q, slots, now=now) == 0           # 6 today + 3 tomorrow morning (after reset) fine
    slots = yt.assign_slots(20, 10, ",".join(f"{h}:00" for h in range(8, 18)), "2026-11-26", 2, now=now)
    assert estimate_late(q, slots, now=now) > 0


def test_error_classification():
    assert yt.classify_error(http_error(403, "quotaExceeded"))[0] == "quota"
    assert yt.classify_error(http_error(400, "uploadLimitExceeded"))[0] == "quota"
    assert yt.classify_error(http_error(500, "backendError"))[0] == "transient"
    assert yt.classify_error(http_error(403, "rateLimitExceeded"))[0] == "transient"
    assert yt.classify_error(http_error(401, "authError"))[0] == "auth"
    assert yt.classify_error(ConnectionResetError())[0] == "transient"
    assert yt.classify_error(FileNotFoundError("x"))[0] == "fatal"


# ------------------------------------------------------------------ mocked YouTube API
class FakeInsert:
    def __init__(self, svc, body, media):
        self.svc, self.body, self.media, self.n = svc, body, media, 0

    def next_chunk(self, num_retries=0):
        self.n += 1
        if self.n < 2:
            class S:
                def progress(self):
                    return 0.5
            return S(), None
        return None, {"id": "abc123XYZ"}


class FakeService:
    def __init__(self):
        self.inserted = []

    def videos(self):
        svc = self

        class V:
            def insert(self, part, body, media_body):
                svc.inserted.append((part, body))
                return FakeInsert(svc, body, media_body)
        return V()

    def channels(self):
        class C:
            def list(self, part, mine):
                class E:
                    def execute(self):
                        return {"items": [{"id": "UC1", "snippet": {"title": "Nithesh Clips"}}]}
                return E()
        return C()


def test_upload_video_body_with_mock_api(tmp_path):
    f = _clip(tmp_path)
    svc = FakeService()
    m = {"title": "T" * 130, "description": "Great clip <b>", "hashtags": ["#shorts", "#podcast", "#Life"]}
    prog = []
    vid = yt.upload_video(svc, str(f), m, privacy="unlisted", publish_at="2026-11-26T03:30:00Z", progress=prog.append)
    assert vid == "abc123XYZ" and prog == [0.5]
    part, body = svc.inserted[0]
    assert part == "snippet,status"
    assert len(body["snippet"]["title"]) == 100
    assert body["snippet"]["tags"] == ["shorts", "podcast", "Life"]
    assert body["snippet"]["description"].endswith("#shorts #podcast #Life") and "<" not in body["snippet"]["description"]
    assert body["status"]["privacyStatus"] == "private" and body["status"]["publishAt"] == "2026-11-26T03:30:00Z"
    assert yt.video_body(m, "unlisted")["status"] == {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False}
    assert yt.fetch_channel(svc) == {"id": "UC1", "title": "Nithesh Clips"}
    # the real queue uploader with the mocked service
    q = UploadQueue()
    q.add(str(f))
    assert q.process_one(make_uploader(service_factory=lambda: svc), now=NOW) == "posted"
    assert q.items()[0]["video_id"] == "abc123XYZ"


def test_status_never_exposes_token(tmp_path):
    assert yt.status()["connected"] is False and yt.status()["client_secret"] is False
    (tmp_path / "client_secret_123-abc.apps.googleusercontent.com.json").write_text("{}")
    assert yt.find_client_secret().name.startswith("client_secret_123")
    from google.oauth2.credentials import Credentials
    creds = Credentials(token="ya29.SECRET-ACCESS", refresh_token="1//SECRET-REFRESH", client_id="cid",
                        client_secret="csecret", token_uri="https://oauth2.googleapis.com/token", scopes=yt.SCOPES)
    yt._save_token(creds, {"id": "UC1", "title": "Nithesh Clips"})
    st = yt.status()
    assert st["connected"] and st["channel"] == "Nithesh Clips"
    assert "SECRET" not in json.dumps(st)
    assert yt.disconnect(revoke=False) and not yt.token_path().exists()


# ------------------------------------------------------------------ metadata
CLIP = {"text": "Most people quit right before the breakthrough. Consistency beats talent every single time. "
                "Show up every day and the results compound.", "hook": "Why most people quit too early", "title": "x"}
SRC = {"title": "The Discipline Podcast #12", "url": "https://www.youtube.com/watch?v=abc", "channel": "Discipline Talks"}


def test_metadata_heuristic_without_key():
    m = meta.generate([CLIP], SRC)[0]
    assert m["generated_by"] == "heuristic"
    assert m["title"] == "Why most people quit too early" and len(m["title"]) <= 100
    assert 5 <= len(m["hashtags"]) <= 10 and m["hashtags"][0] == "#shorts"
    assert "Clip from Discipline Talks – full video: https://www.youtube.com/watch?v=abc" in m["description"]
    assert "Consistency" in m["description"]
    local = meta.heuristic({"text": "hello there friends", "hook": "A" * 150}, {"title": "my file", "url": ""})
    assert len(local["title"]) <= 100 and "Clip from" not in local["description"]


def test_metadata_with_mocked_llm(monkeypatch):
    monkeypatch.setattr(llm, "available_providers", lambda: [{"name": "groq", "key": "k", "model": "m", "base": "b"}])
    monkeypatch.setattr(llm, "_call", lambda prov, prompt, log: {"clips": [
        {"id": 0, "title": "Talent loses to this 😮", "summary": "Why showing up daily beats raw talent.",
         "hashtags": ["#discipline", "consistency", "#mindset"]}]})
    m = meta.generate([CLIP], SRC)[0]
    assert m["generated_by"] == "groq" and m["title"] == "Talent loses to this 😮"
    assert m["description"].startswith("Why showing up daily") and "Clip from Discipline Talks" in m["description"]
    assert m["hashtags"][0] == "#shorts" and "#consistency" in m["hashtags"] and 5 <= len(m["hashtags"]) <= 10


def test_metadata_llm_failure_falls_back(monkeypatch):
    import urllib.error
    monkeypatch.setattr(llm, "available_providers", lambda: [{"name": "groq", "key": "k", "model": "m", "base": "b"}])

    def boom(*a):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(llm, "_call", boom)
    m = meta.generate([CLIP], SRC, log=lambda *_: None)[0]
    assert m["generated_by"] == "heuristic" and m["title"]


def test_metadata_save_load_roundtrip(tmp_path):
    f = tmp_path / "short_01.mp4"
    f.write_bytes(b"0")
    meta.save(f, {"title": "  Hi  there ", "description": "d", "hashtags": "#a b, #a c"})
    m = meta.load(f)
    assert (tmp_path / "short_01.json").exists() and m["title"] == "Hi there" and m["hashtags"] == ["#a", "#b", "#c"]


# ------------------------------------------------------------------ web app
@pytest.fixture
def web(tmp_path, monkeypatch):
    import webapp
    from starlette.testclient import TestClient
    out = tmp_path / "out"
    job = out / "web" / "j1" / "My_Video"
    job.mkdir(parents=True)
    (job / "short_01.mp4").write_bytes(b"\0" * 2048)
    (job / "short_02.mp4").write_bytes(b"\0" * 2048)
    (job / "clips.json").write_text(json.dumps({"title": "My Video", "source": SRC["url"], "source_info": SRC, "clips": [
        {**CLIP, "name": "short_01", "file": str(job / "short_01.mp4"), "duration": 30},
        {**CLIP, "name": "short_02", "file": str(job / "short_02.mp4"), "duration": 40}]}), encoding="utf-8")
    monkeypatch.setattr(webapp, "OUT", out.resolve())
    monkeypatch.setattr(webapp, "YTQ", UploadQueue(tmp_path / "q.json"))
    remote = TestClient(webapp.app)                                   # host "testclient" = a phone on the Wi-Fi
    local = TestClient(webapp.app, client=("127.0.0.1", 50000))
    return webapp, remote, local


def test_connect_is_localhost_only(web):
    _, remote, local = web
    for path in ("/api/youtube/connect", "/api/youtube/disconnect"):
        r = remote.post(path, json={})
        assert r.status_code == 403 and "computer running" in r.json()["detail"]
    r = local.post("/api/youtube/connect", json={})
    assert r.status_code == 400 and "client_secret.json" in r.json()["detail"]   # allowed, just not set up
    assert local.post("/api/youtube/disconnect", json={}).status_code == 200
    st = remote.get("/api/youtube/status").json()
    assert st["local"] is False and st["connected"] is False and st["quota"]["cap"] == 6


def test_library_edit_regenerate_post_and_bulk(web):
    webapp, remote, local = web
    lib = remote.get("/api/library").json()
    assert lib["count"] == 2
    c = lib["groups"][0]["clips"][0]
    assert c["path"] == "web/j1/My_Video/short_01.mp4" and c["meta"]["hashtags"][0] == "#shorts"
    r = remote.post("/api/meta", json={"path": c["path"], "title": "My edit", "description": "Mine",
                                       "hashtags": "#shorts #edit"})
    assert r.status_code == 200 and r.json()["edited"] is True
    assert remote.get("/api/meta", params={"path": c["path"]}).json()["title"] == "My edit"
    assert remote.post("/api/meta", json={"path": c["path"], "title": "x" * 101}).status_code == 400
    assert remote.post("/api/meta", json={"path": "../../etc/passwd.mp4", "title": "x"}).status_code in (400, 404)
    assert remote.post("/api/meta", content="path=x", headers={"content-type": "application/x-www-form-urlencoded"}).status_code in (415, 422)
    g = remote.post("/api/meta/regenerate", json={"path": c["path"]}).json()
    assert g["generated_by"] == "heuristic" and g["title"] == CLIP["hook"]
    r = remote.post("/api/youtube/post", json={"path": c["path"], "privacy": "unlisted", "publish_at": None}).json()
    assert r["item"]["status"] == "pending" and r["item"]["privacy"] == "unlisted" and r["connected"] is False
    when = (datetime.now(IST) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    r = remote.post("/api/youtube/post", json={"path": lib["groups"][0]["clips"][1]["path"], "publish_at": when}).json()
    assert r["item"]["publish_at"].endswith("Z") and r["item"]["privacy"] == "private"
    past = (datetime.now(IST) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert remote.post("/api/youtube/post", json={"path": c["path"], "publish_at": past}).status_code == 400
    start = (datetime.now(IST) + timedelta(days=3)).date().isoformat()
    r = remote.post("/api/youtube/schedule-bulk", json={"paths": [x["path"] for x in lib["groups"][0]["clips"]],
                                                        "per_day": 3, "times": "09:00,14:00,19:00",
                                                        "start_date": start, "days": 14})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [yt.parse_utc(i["publish_at"]).astimezone(IST).strftime("%H:%M") for i in items] == ["09:00", "14:00"]
    q = remote.get("/api/youtube/queue").json()
    assert len(q["items"]) == 2 and all(i["status"] == "pending" for i in q["items"])   # same clips updated
    iid = q["items"][0]["id"]
    assert remote.post(f"/api/youtube/queue/{iid}/cancel", json={}).json()["status"] == "cancelled"
    assert remote.post(f"/api/youtube/queue/{iid}/retry", json={}).json()["status"] == "pending"
    lib2 = remote.get("/api/library").json()
    assert all(x["queue"] for x in lib2["groups"][0]["clips"])


def test_page_has_youtube_section(web):
    _, remote, _ = web
    html = remote.get("/").text
    for s in ("Post to YouTube", "Schedule selected", "Upload queue", "start_time", "end_time", "gotoClip("):
        assert s in html


def test_cli_upload_queue_only(tmp_path, monkeypatch, capsys):
    from shorts_creator import ytcli
    d = tmp_path / "job"
    d.mkdir()
    for n in ("short_01", "short_02", "short_03"):
        (d / f"{n}.mp4").write_bytes(b"0")
    start = (datetime.now(IST) + timedelta(days=1)).date().isoformat()
    assert ytcli.main([str(d), "--per-day", "2", "--times", "09:00,19:00", "--start-date", start, "--days", "3",
                       "--queue-only"]) == 0
    items = UploadQueue().items()
    assert len(items) == 3 and all(i["publish_at"] for i in items)
    assert (d / "short_01.json").exists()


def test_client_secret_checks(tmp_path):
    p = tmp_path / "client_secret.json"
    p.write_text(json.dumps({"web": {"client_id": "x"}}))
    with pytest.raises(yt.BadClientSecret, match="Desktop app"):
        yt.check_client_secret(p)
    p.write_text("{}")
    with pytest.raises(yt.BadClientSecret):
        yt.check_client_secret(p)
    p.write_text(json.dumps({"installed": {"client_id": "x.apps.googleusercontent.com", "client_secret": "s"}}))
    yt.check_client_secret(p)
