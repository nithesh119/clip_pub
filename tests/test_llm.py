"""LLM provider fallback with mocked HTTP (no network).

Run:  python -m pytest tests      or   python tests/test_llm.py
"""
import io
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import llm  # noqa: E402
from shorts_creator.scoring import Candidate  # noqa: E402

KEYS = {"GROQ_API_KEY": "gsk_groqgroqgroqgroqAAAA", "CEREBRAS_API_KEY": "csk-cerebrascerebrasBBBB",
        "OPENROUTER_API_KEY": "sk-or-v1-openrouterCCCC", "MISTRAL_API_KEY": "mistralmistralmistralDDDD",
        "GITHUB_MODELS_TOKEN": "github_pat_githubgithubEEEE", "GEMINI_API_KEY": "AIzageminigeminiFFFF"}
ALL_ENV = list(KEYS) + ["GITHUB_TOKEN", "GOOGLE_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY", "LLM_ORDER",
                        "LLM_PROVIDER", "LLM_MODEL", "LLM_STATE_FILE", "LLM_BATCH_DELAY"]


class Env:
    def __init__(self, **keys):
        self.keys = keys

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in ALL_ENV}
        for k in ALL_ENV:
            os.environ.pop(k, None)
        self.d = tempfile.TemporaryDirectory()
        os.environ["LLM_STATE_FILE"] = str(Path(self.d.name) / "state.json")
        os.environ.update(self.keys)
        llm.new_run()
        self.orig = urllib.request.urlopen
        self.calls = []
        return self

    def route(self, handler):
        def fake(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else req
            self.calls.append(url)
            return handler(req, url)
        urllib.request.urlopen = fake

    def __exit__(self, *a):
        urllib.request.urlopen = self.orig
        llm.new_run()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.d.cleanup()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def ok_clips(req):
    prompt = json.loads(req.data)["messages"][0]["content"]
    import re
    ids = [int(x) for x in re.findall(r"\[id (\d+)\]", prompt)]
    content = json.dumps({"clips": [{"id": i, "score": 7, "title": f"T{i}", "reason": "r"} for i in ids]})
    return _Resp(json.dumps({"choices": [{"message": {"content": content}}]}).encode())


def http_error(url, code, body="", headers=None):
    return urllib.error.HTTPError(url, code, "err", headers or {}, io.BytesIO(body.encode()))


def host(url):
    return url.split("/")[2]


def cands(n=12):
    return [Candidate(i * 20.0, i * 20.0 + 18, f"clip {i}", i, i, score=float(i)) for i in range(n)]


def test_default_order_and_llm_order():
    with Env(**KEYS):
        assert [p["name"] for p in llm.available_providers()] == ["groq", "cerebras", "openrouter", "mistral", "github", "gemini"]
        os.environ["LLM_ORDER"] = "gemini, mistral;bogus groq"
        assert [p["name"] for p in llm.available_providers()] == ["gemini", "mistral", "groq"]


def test_github_token_names():
    with Env(GITHUB_TOKEN="ghp_plaintokenplaintoken"):
        p = llm.available_providers()
        assert [x["name"] for x in p] == ["github"] and p[0]["env"] == "GITHUB_TOKEN"
        os.environ["GITHUB_MODELS_TOKEN"] = "github_pat_preferredpreferred"
        assert llm.available_providers()[0]["env"] == "GITHUB_MODELS_TOKEN"


def test_fallback_chain_quota_5xx_timeout_then_success():
    logs = []
    with Env(**KEYS) as e:
        def handler(req, url):
            h = host(url)
            if h == "api.groq.com":
                raise http_error(url, 429, '{"error":{"message":"Rate limit reached: tokens per day (TPD) exhausted"}}')
            if h == "api.cerebras.ai":
                raise http_error(url, 503, "overloaded")
            if h == "openrouter.ai":
                raise TimeoutError("The read operation timed out")
            if h == "api.mistral.ai":
                return ok_clips(req)
            raise AssertionError("should not get here: " + url)
        e.route(handler)
        t0 = time.time()
        cs = cands(25)
        used = llm.rerank(cs, "t", log=logs.append, batch_size=10, delay=0)
        assert time.time() - t0 < 2                       # no waiting on 429 / 5xx
        assert used == "mistral:mistral-small-latest"
        hosts = [host(u) for u in e.calls]
        # first batch walks the chain once; later batches go straight to mistral
        assert hosts[:4] == ["api.groq.com", "api.cerebras.ai", "openrouter.ai", "api.mistral.ai"], hosts
        assert hosts[4:] == ["api.mistral.ai", "api.mistral.ai"], hosts
        assert all(c.llm_score == 0.7 for c in cs)
        cool = llm.cooldowns()
        assert set(cool) == {"groq"} and cool["groq"]["until"] - time.time() > 2 * 3600   # daily quota: hours
        # same run: exhausted providers stay skipped
        assert [p["name"] for p in llm.available_providers()] == ["mistral", "github", "gemini"]
        # next run: 5xx/timeout get another chance, groq is still cooling down (persisted)
        llm.new_run()
        assert [p["name"] for p in llm.available_providers()][:2] == ["cerebras", "openrouter"]
        llm.clear_cooldown("groq")
        assert llm.available_providers()[0]["name"] == "groq"
    text = "\n".join(logs)
    assert "LLM used: mistral (mi...DDDD)" in text, text
    for v in KEYS.values():
        assert v not in text                               # keys only masked


def test_rate_limit_cooldown_uses_retry_after():
    with Env(GROQ_API_KEY=KEYS["GROQ_API_KEY"], GEMINI_API_KEY=KEYS["GEMINI_API_KEY"]) as e:
        def handler(req, url):
            if host(url) == "api.groq.com":
                raise http_error(url, 429, "slow down", {"Retry-After": "900"})
            return ok_clips(req)
        e.route(handler)
        assert llm.rerank(cands(5), "t", log=lambda m: None).startswith("gemini")
        left = llm.cooldowns()["groq"]["until"] - time.time()
        assert 850 < left < 950, left


def test_bad_key_and_402_credits():
    with Env(OPENROUTER_API_KEY=KEYS["OPENROUTER_API_KEY"], GEMINI_API_KEY=KEYS["GEMINI_API_KEY"],
             GROQ_API_KEY=KEYS["GROQ_API_KEY"]) as e:
        def handler(req, url):
            h = host(url)
            if h == "api.groq.com":
                raise http_error(url, 401, '{"error":{"message":"Invalid API Key"}}')
            if h == "openrouter.ai":
                raise http_error(url, 402, '{"error":{"message":"Insufficient credits"}}')
            return ok_clips(req)
        e.route(handler)
        assert llm.rerank(cands(5), "t", log=lambda m: None).startswith("gemini")
        cool = llm.cooldowns()
        assert "openrouter" in cool and "groq" not in cool   # bad key: this run only (user may fix it)


def test_openrouter_resolves_only_free_models():
    with Env(OPENROUTER_API_KEY=KEYS["OPENROUTER_API_KEY"]) as e:
        state = {"n": 0}

        def handler(req, url):
            if url.endswith("/models"):
                return _Resp(json.dumps({"data": [{"id": "openai/gpt-5"}, {"id": "liquid/lfm-3-1.7b:free"},
                                                  {"id": "nvidia/nemotron-3.5-super-vl:free"},
                                                  {"id": "meta-llama/llama-9-70b:free"}]}).encode())
            body = json.loads(req.data)
            if body["model"] == "google/gemma-4-31b-it:free":
                raise http_error(url, 404, "No endpoints found")
            state["model"] = body["model"]
            return ok_clips(req)
        e.route(handler)
        assert llm.rerank(cands(3), "t", log=lambda m: None)
        assert state["model"] == "meta-llama/llama-9-70b:free"   # paid and tiny/vision models skipped


def test_no_keys_is_instant_heuristic():
    with Env() as e:
        e.route(lambda req, url: (_ for _ in ()).throw(AssertionError("no network without keys")))
        t0 = time.time()
        assert llm.rerank(cands(5), "t", log=lambda m: None, batch_size=10) is None
        assert llm.pick_provider() is None and time.time() - t0 < 0.5 and e.calls == []


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
