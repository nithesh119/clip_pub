"""Settings panel: masked keys, .env editing, live reload, localhost-only guard, key test scrubbing.

Run:  python -m pytest tests      or   python tests/test_settings.py
Uses a temporary .env (SHORTS_ENV_FILE) and restores os.environ; the real .env is never touched.
"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from starlette.requests import Request  # noqa: E402

from shorts_creator import llm  # noqa: E402
from shorts_creator import settings as st  # noqa: E402

FAKE = "gsk_TESTabcdefghijklmnopqrstuvwxyz1234WXYZ"
NAMES = list(st.KEYS)


class _Env:
    """Temp .env + snapshot/restore of the key env vars."""
    def __enter__(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = Path(self.d.name) / ".env"
        self.saved = {k: os.environ.get(k) for k in NAMES + ["SHORTS_ENV_FILE", "ALLOW_REMOTE_SETTINGS", "LLM_PROVIDER"]}
        for k in NAMES + ["ALLOW_REMOTE_SETTINGS", "LLM_PROVIDER"]:
            os.environ.pop(k, None)
        os.environ["SHORTS_ENV_FILE"] = str(self.path)
        return self

    def __exit__(self, *a):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.d.cleanup()


def _req(host="127.0.0.1", json_body=True, origin=None, hostname="localhost:8000"):
    headers = [(b"host", hostname.encode())]
    if json_body:
        headers.append((b"content-type", b"application/json"))
    if origin:
        headers.append((b"origin", origin.encode()))
    return Request({"type": "http", "method": "POST", "path": "/api/settings", "headers": headers,
                    "client": (host, 50000), "query_string": b""})


def test_mask_never_reveals_key():
    m = st.mask(FAKE)
    assert m == "gsk_…WXYZ" and FAKE not in m and len(m) < 12
    assert st.mask("AIzaSyA1234567890abcdef") .startswith("AI") and st.mask("") == ""


def test_update_env_preserves_other_lines_atomically():
    with _Env() as e:
        e.path.write_text("\ufeff# my settings\nFFMPEG_PATH=C:\\ffmpeg\\bin\\ffmpeg.exe\nGROQ_API_KEY=old\n"
                          "export GEMINI_API_KEY=x\nGROQ_API_KEY=dup\nYTDLP_COOKIES=c.txt\n", encoding="utf-8")
        st.update_env({"GROQ_API_KEY": "newvalue123", "GEMINI_API_KEY": None, "XAI_API_KEY": "xai-123456789"}, e.path)
        lines = e.path.read_text(encoding="utf-8").splitlines()
        assert lines == ["# my settings", "FFMPEG_PATH=C:\\ffmpeg\\bin\\ffmpeg.exe", "GROQ_API_KEY=newvalue123",
                         "YTDLP_COOKIES=c.txt", "XAI_API_KEY=xai-123456789"], lines
        assert not list(Path(e.path.parent).glob("*.tmp"))


def test_save_applies_immediately_without_restart():
    with _Env() as e:
        assert not any(p["name"] == "groq" for p in llm.available_providers())
        status = st.save({"GROQ_API_KEY": FAKE})
        assert os.environ["GROQ_API_KEY"] == FAKE
        assert any(p["name"] == "groq" for p in llm.available_providers())      # live, no restart
        assert FAKE not in json.dumps(status) and status["GROQ_API_KEY"]["set"]
        assert f"GROQ_API_KEY={FAKE}" in e.path.read_text(encoding="utf-8")
        st.save({"GROQ_API_KEY": None})
        assert "GROQ_API_KEY" not in os.environ and "GROQ_API_KEY" not in e.path.read_text(encoding="utf-8")


def test_save_rejects_bad_values():
    with _Env():
        for bad in ("has space key123", "short", "line\nbreak12345", ""):
            try:
                st.save({"GROQ_API_KEY": bad})
            except ValueError:
                continue
            raise AssertionError(bad)
        try:
            st.save({"PATH": "C:\\evil"})
        except ValueError:
            pass
        else:
            raise AssertionError("arbitrary env var accepted")


def test_endpoints_localhost_only_and_masked():
    import webapp
    from fastapi import HTTPException
    with _Env():
        r = webapp.save_settings(_req(), {"keys": {"GROQ_API_KEY": FAKE}})
        assert FAKE not in json.dumps(r) and r["keys"]["GROQ_API_KEY"]["masked"] == "gsk_…WXYZ"
        g = webapp.get_settings(_req())
        assert FAKE not in json.dumps(g)
        for call in (lambda: webapp.get_settings(_req(host="192.168.1.23")),
                     lambda: webapp.save_settings(_req(host="192.168.1.23"), {"keys": {"GROQ_API_KEY": "gsk_xxxxxxxxxxxx"}}),
                     lambda: webapp.test_settings_key(_req(host="10.0.0.5"), {"name": "GROQ_API_KEY"})):
            try:
                call()
            except HTTPException as ex:
                assert ex.status_code == 403
            else:
                raise AssertionError("remote request allowed")
        assert os.environ["GROQ_API_KEY"] == FAKE        # remote write didn't change anything
        os.environ["ALLOW_REMOTE_SETTINGS"] = "1"
        assert webapp.get_settings(_req(host="192.168.1.23"))["keys"]["GROQ_API_KEY"]["set"]
        os.environ.pop("ALLOW_REMOTE_SETTINGS")
        # cross-site form post / foreign origin blocked even from localhost
        for req, code in ((_req(json_body=False), 415), (_req(origin="https://evil.example"), 403)):
            try:
                webapp.save_settings(req, {"keys": {"GROQ_API_KEY": None}})
            except HTTPException as ex:
                assert ex.status_code == code
            else:
                raise AssertionError("cross-site write allowed")
        assert webapp.save_settings(_req(origin="http://localhost:8000"), {"keys": {}})["keys"]


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_key_test_ok_and_error_scrubbed():
    import urllib.request
    calls = []
    orig = urllib.request.urlopen

    def fake_ok(req, timeout=None):
        calls.append(req.full_url)
        return _Resp(json.dumps({"data": [{"id": "m1"}, {"id": "m2"}]}).encode())

    def fake_401(req, timeout=None):
        body = json.dumps({"error": {"message": f"Invalid API Key {FAKE}"}}).encode()
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(body))

    with _Env():
        try:
            urllib.request.urlopen = fake_ok
            r = st.test_key("GROQ_API_KEY", FAKE)
            assert r["ok"] and "2 models" in r["message"] and calls[0].endswith("/models")
            urllib.request.urlopen = fake_401
            r = st.test_key("GROQ_API_KEY", FAKE)
            assert not r["ok"] and "401" in r["message"] and FAKE not in r["message"]
            assert st.test_key("GROQ_API_KEY")["message"].startswith("No key")
        finally:
            urllib.request.urlopen = orig


def test_key_file_merge_into_env():
    """keys.txt next to setup.bat -> .env: created if missing, key lines updated in place, others kept."""
    with _Env() as e:
        folder = e.path.parent
        kf = folder / "keys.txt"
        kf.write_text("\ufeff# my keys\r\nGROQ_API_KEY = \"" + FAKE + "\"\r\nGEMINI_API_KEY=\r\n"
                      "OPENAI_API_KEY=paste-your-key-here\r\nAIzaSyB_bare_key_1234567890abcdefg\r\nFOO=bar\r\n", encoding="utf-8")
        logs = []
        got = st.merge_key_files(folder, log=logs.append)
        assert set(got) == {"GROQ_API_KEY", "GEMINI_API_KEY"}, got        # bare AIza key -> Gemini; blanks/placeholders skipped
        env = e.path.read_text(encoding="utf-8")
        assert f"GROQ_API_KEY={FAKE}" in env and "GEMINI_API_KEY=AIzaSyB_bare_key_1234567890abcdefg" in env
        assert os.environ["GROQ_API_KEY"] == FAKE                           # applied to the running process
        text = "\n".join(logs)
        assert "Groq key loaded (gsk_...WXYZ)" in text and FAKE not in text and "1234567890abcdefg" not in text
        assert "unknown name FOO" in text
        # existing .env: other lines preserved, key updated in place, unchanged run is quiet
        e.path.write_text("FFMPEG_PATH=C:\\ffmpeg\\bin\nGROQ_API_KEY=old_value_123456\nYTDLP_COOKIES=c.txt\n", encoding="utf-8")
        st.merge_key_files(folder, log=lambda m: None)
        lines = e.path.read_text(encoding="utf-8").splitlines()
        assert lines[0] == "FFMPEG_PATH=C:\\ffmpeg\\bin" and lines[1] == f"GROQ_API_KEY={FAKE}" and lines[2] == "YTDLP_COOKIES=c.txt"
        quiet = []
        st.merge_key_files(folder, log=quiet.append, quiet_if_unchanged=True)
        assert quiet == []


def test_key_file_wins_over_stale_environment_and_alt_names():
    with _Env() as e:
        os.environ["GROQ_API_KEY"] = "gsk_stale_key_from_windows_env_0000"
        (e.path.parent / "api_keys.txt").write_text("export GROQ_KEY: " + FAKE + "\n", encoding="utf-8")
        st.merge_key_files(e.path.parent, log=lambda m: None)
        assert os.environ["GROQ_API_KEY"] == FAKE
        assert [p.name for p in st.key_files(e.path.parent)] == ["api_keys.txt"]


def test_startup_never_crashes_on_bad_key_file():
    with _Env() as e:
        (e.path.parent / "keys.txt").write_bytes(b"\xff\xfe\x00garbage\nGROQ_API_KEY=has spaces in it\n")
        logs = []
        st.merge_key_files(e.path.parent, log=logs.append)
        assert "GROQ_API_KEY" not in os.environ and any("looks wrong" in m or "no keys" in m for m in logs)


def test_zip_and_template_hygiene():
    ex = (ROOT / "keys.example.txt").read_text(encoding="utf-8")
    assert "GROQ_API_KEY=" in ex and not st.parse_key_file(ROOT / "keys.example.txt")   # template has no real keys
    ign = (ROOT / ".gitignore").read_text(encoding="utf-8") + (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for name in (".env", "keys.txt", "api_keys.txt", "keys.env"):
        assert name in ign
    for bat in ("setup.bat", "start.bat"):
        b = (ROOT / bat).read_bytes()
        assert b"shorts_creator.settings --merge-keys" in b and b.count(b"\r\n") == b.count(b"\n")   # CRLF


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
