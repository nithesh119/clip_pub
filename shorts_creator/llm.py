"""Optional LLM re-ranker with automatic fallback across free providers.

Default order (override with LLM_ORDER=groq,cerebras,... in .env):
  GROQ_API_KEY        Groq (free)                  https://api.groq.com/openai/v1        openai/gpt-oss-120b
  CEREBRAS_API_KEY    Cerebras (free tier)         https://api.cerebras.ai/v1            gpt-oss-120b
  OPENROUTER_API_KEY  OpenRouter ':free' models    https://openrouter.ai/api/v1          picked from the live free list
  MISTRAL_API_KEY     Mistral (free "Experiment")  https://api.mistral.ai/v1             mistral-small-latest
  GITHUB_MODELS_TOKEN GitHub Models (free, PAT)    https://models.github.ai/inference    openai/gpt-4.1-mini
   (or GITHUB_TOKEN)
  GEMINI_API_KEY      Google AI Studio (free)      generativelanguage.../v1beta/openai   gemini-flash-latest
  OPENAI_API_KEY      OpenAI (paid)                                                      gpt-4o-mini
  XAI_API_KEY         xAI (paid)                                                         grok-3-mini
then the heuristic ranking.

On 429 / quota or token exhaustion / 402 / 5xx / timeouts the next provider is tried at once. An
exhausted provider is skipped for the rest of the run, and quota/rate-limit cooldowns are remembered
in a small state file (output/.llm_state.json, LLM_STATE_FILE) so the next runs don't hit it again.
LLM_PROVIDER=<name> pins one provider (with LLM_MODEL / LLM_BASE_URL). Keys are only ever logged masked.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from .utils import ROOT, read_json, write_json

PROVIDERS = {   # name: (env var names, base url, default model)
    "groq": (("GROQ_API_KEY",), "https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "cerebras": (("CEREBRAS_API_KEY",), "https://api.cerebras.ai/v1", "gpt-oss-120b"),
    "openrouter": (("OPENROUTER_API_KEY",), "https://openrouter.ai/api/v1", "google/gemma-4-31b-it:free"),
    "mistral": (("MISTRAL_API_KEY",), "https://api.mistral.ai/v1", "mistral-small-latest"),
    "github": (("GITHUB_MODELS_TOKEN", "GITHUB_TOKEN"), "https://models.github.ai/inference", "openai/gpt-4.1-mini"),
    "gemini": (("GEMINI_API_KEY", "GOOGLE_API_KEY"), "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-flash-latest"),
    "openai": (("OPENAI_API_KEY",), "https://api.openai.com/v1", "gpt-4o-mini"),
    "xai": (("XAI_API_KEY",), "https://api.x.ai/v1", "grok-3-mini"),
}
DEFAULT_ORDER = ["groq", "cerebras", "openrouter", "mistral", "github", "gemini", "openai", "xai"]
# If the default model is retired, pick the first available model matching these (regex, in order).
FALLBACK_PATTERNS = {
    "gemini": [r"^gemini-flash-latest$", r"^gemini-[\d.]+-flash$", r"^gemini-.*flash(?!.*(tts|image|live|audio|lite))"],
    "groq": [r"gpt-oss-120b", r"llama-3\.3-70b", r"llama.*70b", r"llama-4", r"qwen", r"gpt-oss"],
    "cerebras": [r"gpt-oss-120b", r"llama", r"qwen"],
    "openrouter": [r"gemma-4-31b.*:free$", r"nemotron-3.*super.*:free$", r"nemotron-3-ultra.*:free$", r"gemma.*:free$",
                   r"(llama|qwen|deepseek|mistral|gpt-oss).*:free$", r"nemotron.*:free$", r":free$"],
    "mistral": [r"^mistral-small-latest$", r"^mistral-medium-latest$", r"^mistral-small"],
    "github": [r"gpt-4\.1-mini", r"gpt-4o-mini", r"gpt-4\.1"],
    "openai": [r"^gpt-4o-mini$", r"^gpt-4\.1-mini$", r"^gpt-.*mini$"],
    "xai": [r"^grok-.*mini", r"^grok-"],
}
SKIP = re.compile(r"whisper|guard|orpheus|tts|embedding|image|audio|live|transcribe|lyria|robotics|safeguard|"
                  r"1\.7b|nano|omni|\bvl\b|-vl", re.I)
JSON_MODE = {"openai", "groq", "gemini", "cerebras", "mistral", "github"}
UA = "shorts-creator/0.1 (+python)"
ORDER = DEFAULT_ORDER  # backwards compatible name


def provider_order():
    raw = os.environ.get("LLM_ORDER", "")
    names = [n.strip().lower() for n in re.split(r"[,\s;>]+", raw) if n.strip()]
    names = [n for n in names if n in PROVIDERS]
    return list(dict.fromkeys(names)) or list(DEFAULT_ORDER)


# ---------------------------------------------------------------- exhausted / cooldown tracking
_RUN_DEAD: dict = {}     # name -> reason, for the current run


def _state_file() -> Path:
    return Path(os.environ.get("LLM_STATE_FILE") or (ROOT / "output" / ".llm_state.json"))


def _load_state() -> dict:
    try:
        st = read_json(_state_file())
        now = time.time()
        return {k: v for k, v in st.items() if isinstance(v, dict) and v.get("until", 0) > now}
    except Exception:
        return {}


def cooldowns() -> dict:
    """{name: {"until": ts, "reason": str}} still active (persisted across runs)."""
    return _load_state()


def new_run():
    """Forget per-run failures (the web app calls this at the start of every job)."""
    _RUN_DEAD.clear()


def mark_exhausted(name: str, reason: str, cooldown: float = 0.0):
    _RUN_DEAD[name] = reason
    if cooldown >= 60:
        st = _load_state()
        st[name] = {"until": time.time() + cooldown, "reason": reason[:120]}
        try:
            _state_file().parent.mkdir(parents=True, exist_ok=True)
            write_json(_state_file(), st, indent=1)
        except OSError:
            pass


def clear_cooldown(name: str | None = None):
    st = _load_state()
    for k in ([name] if name else list(st)):
        st.pop(k, None)
        _RUN_DEAD.pop(k, None)
    try:
        write_json(_state_file(), st, indent=1)
    except OSError:
        pass


def _key_for(name):
    for env in PROVIDERS[name][0]:
        v = os.environ.get(env)
        if v:
            return v, env
    return None, None


def available_providers(include_exhausted=False):
    """Providers with a key, in fallback order, minus the ones exhausted this run or cooling down."""
    forced = os.environ.get("LLM_PROVIDER", "").lower()
    names = [forced] if forced in PROVIDERS else provider_order()
    cool = {} if include_exhausted else _load_state()
    out = []
    for name in names:
        envs, base, model = PROVIDERS[name]
        key, env = _key_for(name)
        if not key or (not include_exhausted and (name in _RUN_DEAD or name in cool)):
            continue
        pinned = forced == name
        out.append({"name": name, "key": key, "env": env,
                    "base": os.environ.get("LLM_BASE_URL", base) if pinned else base,
                    "model": os.environ.get("LLM_MODEL", model) if pinned else model,
                    "pinned_model": pinned and "LLM_MODEL" in os.environ})
    return out


def pick_provider():
    provs = available_providers()
    return provs[0] if provs else None


def describe(prov) -> str:
    from .settings import mask
    return f"{prov['name']} ({mask(prov['key'], ascii_only=True)}) {prov['model']}"


# ---------------------------------------------------------------- HTTP
def _get(url, key=None, timeout=20):
    h = {"User-Agent": UA}
    if key:
        h["Authorization"] = f"Bearer {key}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        return json.loads(r.read())


def resolve_model(prov) -> str | None:
    """Pick a currently available model when the configured one is gone (OpenRouter: ':free' only)."""
    try:
        url = prov["base"].rstrip("/") + "/models"
        if prov["name"] == "github":
            url = "https://models.github.ai/catalog/models"
        data = _get(url, prov["key"])
        items = data.get("data", data) if isinstance(data, dict) else data
        ids = [m["id"].split("/", 1)[1] if m["id"].startswith("models/") else m["id"] for m in items]
    except Exception:
        return None
    ids = [i for i in ids if not SKIP.search(i)]
    if prov["name"] == "openrouter":
        ids = [i for i in ids if i.endswith(":free")]
    for pat in FALLBACK_PATTERNS.get(prov["name"], []):
        hits = sorted((i for i in ids if re.search(pat, i)), reverse=True)
        if hits:
            return hits[0]
    return ids[0] if ids else None


def _post(url, key, payload, timeout=None):
    timeout = timeout or float(os.environ.get("LLM_TIMEOUT", 60))
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _parse(content: str):
    m = re.search(r"\{.*\}", content or "", re.S)
    return json.loads(m.group(0)) if m else {}


def _call(prov, prompt, log):
    payload = {"model": prov["model"], "temperature": 0.2, "messages": [{"role": "user", "content": prompt}]}
    if prov["name"] in JSON_MODE:
        payload["response_format"] = {"type": "json_object"}
    if prov["name"] == "gemini":
        payload["reasoning_effort"] = os.environ.get("LLM_REASONING", "low")  # keeps flash fast
    elif "gpt-oss" in prov["model"] and prov["name"] in ("groq", "cerebras"):
        payload["reasoning_effort"] = "low"
    url = prov["base"].rstrip("/") + "/chat/completions"
    try:
        resp = _post(url, prov["key"], payload)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 404) or prov.get("pinned_model"):
            raise
        alt = resolve_model(prov)
        if not alt or alt == prov["model"]:
            raise
        log(f"Model {prov['model']} unavailable on {prov['name']}, retrying with {alt}")
        prov["model"] = payload["model"] = alt
        resp = _post(url, prov["key"], payload)
    return _parse(resp["choices"][0]["message"]["content"])


QUOTA_WORDS = re.compile(r"quota|exhaust|per day|daily|tokens per|credits|insufficient|limit reached|billing|"
                         r"free-models-per|rate.?limit", re.I)


def classify_failure(e) -> tuple[str, float]:
    """(reason, cooldown seconds) for a failed call. Cooldown >= 60 s is persisted across runs."""
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", "ignore")[:400]
        except Exception:
            body = ""
        try:
            ra = float((e.headers or {}).get("Retry-After", "") or 0)
        except (TypeError, ValueError):
            ra = 0.0
        daily = bool(re.search(r"per day|daily|quota|exhaust|credits|insufficient|billing", body, re.I))
        if e.code == 429:
            return (f"429 {'quota exhausted' if daily else 'rate-limited'}",
                    min(max(ra, 3 * 3600 if daily else 120), 12 * 3600))
        if e.code == 402:
            return "402 out of credits", 6 * 3600
        if e.code == 413 or (e.code == 400 and QUOTA_WORDS.search(body) and "token" in body.lower()):
            return f"{e.code} request too large / token limit", 0
        if e.code in (401, 403):
            return f"{e.code} key rejected", 0
        if e.code >= 500:
            return f"{e.code} server busy", 0
        if QUOTA_WORDS.search(body):
            return f"{e.code} quota", 3 * 3600
        return f"HTTP {e.code}", 0
    if isinstance(e, (TimeoutError,)) or "timed out" in str(e).lower():
        return "timeout", 0
    if isinstance(e, urllib.error.URLError):
        return f"network error ({getattr(e, 'reason', e)})", 0
    return f"{type(e).__name__}", 0


PROMPT = """You are a short-form video editor (TikTok / YouTube Shorts / Reels).
Below are candidate clips cut from one long video. Rate each for viral potential as a standalone short:
strong hook in the first 3 seconds, self-contained (no missing context), emotional or surprising payoff,
quotable / shareable, clear single idea. Penalise clips that start mid-thought or end unresolved.
In gaming / reaction / live-stream videos the viral moments are big emotional reactions (shock, screaming,
laughing, rage, disbelief) to what happens on screen, even when the words are simple: rate those highly,
and use the voice energy hint (how loud/excited the speaker is compared with the rest of the video).
The text is an automatic transcript and may contain recognition errors or song lyrics: judge the moment,
and NEVER mention transcript quality, mumbling, or errors in the title. Write the title in the video's language
style (Hindi/Hinglish video -> Hinglish title is fine), like a real creator would.

Return ONLY JSON: {{"clips": [{{"id": <int>, "score": <0-10>, "title": "<catchy title, max 8 words>", "reason": "<short>"}}]}}

Video title: {title}

Candidates:
{items}
"""


def _retry_after(e, attempt):
    """Seconds to wait after a 429/503: the server's Retry-After when given, else backoff."""
    try:
        ra = float(e.headers.get("Retry-After", ""))
    except (TypeError, ValueError, AttributeError):
        ra = 0
    return min(max(ra, 4.0 * (attempt + 1)), 40.0)


def _energy(c):
    v = (c.features or {}).get("loudness")
    if v is None:
        return ""
    return ", voice energy " + ("high" if v >= 0.66 else "medium" if v >= 0.33 else "low")


def _rate_batch(batch, title, provs, text_chars, log, sleep=time.sleep):
    """Rate one batch. Returns (provider used, clips list) or (None, None).
    A provider that fails is marked exhausted at once and the next one is tried (no waiting)."""
    items = "\n\n".join(f"[id {i}] ({c.duration:.0f}s{_energy(c)}) {c.text[:text_chars]}" for i, c in enumerate(batch))
    prompt = PROMPT.format(title=title, items=items)
    for prov in provs:
        if prov["name"] in _RUN_DEAD:
            continue
        try:
            data = _call(prov, prompt, log)
            if data.get("clips"):
                return prov, data["clips"]
            log(f"LLM {prov['name']} returned no clips, trying the next provider")
            mark_exhausted(prov["name"], "empty answer")
        except (urllib.error.URLError, KeyError, ValueError, TimeoutError, OSError, IndexError, TypeError) as e:
            reason, cool = classify_failure(e)
            mark_exhausted(prov["name"], reason, cool)
            extra = f", skipped for {cool / 3600:.1f} h" if cool >= 3600 else (f", skipped for {cool / 60:.0f} min" if cool >= 60 else ", skipped for this run")
            log(f"LLM {prov['name']} failed: {reason}{extra} -> next provider")
    return None, None


def rerank(cands, title="", log=print, batch_size=None, text_chars=1500, delay=None, sleep=time.sleep):
    """Mutates candidates with llm_score/title/reason and a blended score. Returns 'provider:model' or None.

    batch_size=None rates everything in one call (normal mode). For "all good moments" mode the pool
    is rated in batches (default 10 windows, ~900 chars each) with a pause between calls so the free
    tiers (Groq ~6-12k tokens/min, Gemini ~10-15 requests/min) are not exceeded. A provider that fails
    is skipped for the rest of the run; windows from batches nobody could rate keep their heuristic score.
    """
    if not cands:
        return None
    provs = list(available_providers())
    cool = cooldowns()
    if cool:
        log("LLM cooling down: " + ", ".join(f"{k} ({v['reason']}, {max(0, v['until'] - time.time()) / 60:.0f} min left)"
                                             for k, v in cool.items()))
    if not provs:
        log("No LLM available, using heuristic ranking only")
        return None
    bs = batch_size or len(cands)
    delay = float(os.environ.get("LLM_BATCH_DELAY", 2.5)) if delay is None else delay
    used, n_batches = [], (len(cands) + bs - 1) // bs
    for b in range(n_batches):
        batch = cands[b * bs:(b + 1) * bs]
        if b and delay > 0:
            sleep(delay)
        prov, clips = _rate_batch(batch, title, provs, text_chars, log, sleep)
        if prov is None:
            if n_batches > 1:
                log(f"LLM batch {b + 1}/{n_batches} unrated; those windows keep the heuristic score")
            continue
        provs = [prov] + [p for p in provs if p is not prov and p["name"] not in _RUN_DEAD]  # stick to what works
        tag = f"{prov['name']}:{prov['model']}"
        if tag not in used:
            used.append(tag)
            log(f"LLM used: {describe(prov)}")
        for item in clips:
            try:
                c = batch[int(item["id"])]
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            c.llm_score = max(0.0, min(float(item.get("score", 0)) / 10.0, 1.0))
            c.title = str(item.get("title", ""))[:80]
            c.reason = str(item.get("reason", ""))[:300]
        if n_batches > 1:
            log(f"LLM batch {b + 1}/{n_batches} rated by {prov['name']}")
    if not used:
        log("No LLM available, using heuristic ranking only")
        return None
    blend(cands, unrated_as_heuristic=batch_size is not None)
    return ",".join(used)


def blend(cands, unrated_as_heuristic=False):
    """score = 0.7*LLM + 0.3*heuristic (min-max within cands).
    quality (0-1, compared with --min-score) = 0.6 * absolute LLM rating + 0.4 * how the window ranks
    within this video; unrated windows use the normalised heuristic. Mixing in the in-video rank keeps
    "all good moments" useful for videos the LLM rates low across the board (reaction streams), while
    the absolute part still filters weak windows."""
    hs = [c.score for c in cands]
    lo, hi = min(hs), max(hs)
    for c in cands:
        h = (c.score - lo) / (hi - lo + 1e-9)
        if c.llm_score is not None:
            c.score = 0.7 * c.llm_score + 0.3 * h
        elif unrated_as_heuristic:
            c.score, c.quality = h, h
        else:
            c.score, c.quality = 0.7 * 0.3 + 0.3 * h, h
    rated = [c for c in cands if c.llm_score is not None]
    if rated:
        ss = [c.score for c in rated]
        slo, shi = min(ss), max(ss)
        for c in rated:
            c.quality = 0.6 * c.llm_score + 0.4 * (c.score - slo) / (shi - slo + 1e-9)
