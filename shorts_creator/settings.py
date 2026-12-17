"""API keys from the web UI: masked status, save to .env (atomic, other lines kept), live reload, test.

Security rules (enforced here and in webapp.py):
  * full key values are never returned to the browser or written to logs; only a mask like "gsk_…abcd"
  * error messages from a key test are scrubbed of the key before they are shown
  * the HTTP endpoints are localhost-only unless ALLOW_REMOTE_SETTINGS=1
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from .utils import ROOT, read_text, write_text

KEYS = {   # env var -> (label, provider name in llm.PROVIDERS, where to get one); fallback order is llm.DEFAULT_ORDER
    "GROQ_API_KEY": ("Groq", "groq", "https://console.groq.com/keys"),
    "CEREBRAS_API_KEY": ("Cerebras", "cerebras", "https://cloud.cerebras.ai"),
    "OPENROUTER_API_KEY": ("OpenRouter", "openrouter", "https://openrouter.ai/keys"),
    "MISTRAL_API_KEY": ("Mistral", "mistral", "https://console.mistral.ai/api-keys"),
    "GITHUB_MODELS_TOKEN": ("GitHub Models", "github", "https://github.com/settings/personal-access-tokens"),
    "GEMINI_API_KEY": ("Google Gemini", "gemini", "https://aistudio.google.com/apikey"),
    "OPENAI_API_KEY": ("OpenAI (optional)", "openai", "https://platform.openai.com/api-keys"),
    "XAI_API_KEY": ("xAI (optional)", "xai", "https://console.x.ai"),
    # B-roll (optional: without keys B-roll uses Openverse, no key needed)
    "PIXABAY_API_KEY": ("Pixabay B-roll (optional)", "pixabay", "https://pixabay.com/api/docs/"),
    "PEXELS_API_KEY": ("Pexels B-roll (optional)", "pexels", "https://www.pexels.com/api/"),
    # Postiz (optional: only for posting through Postiz instead of, or as well as, Direct YouTube)
    "POSTIZ_API_KEY": ("Postiz API key (optional)", "postiz", "https://docs.postiz.com/public-api/introduction"),
    "POSTIZ_API_URL": ("Postiz API URL (cloud default, or your self-hosted URL)", "postiz_url",
                       "https://docs.postiz.com/public-api/introduction"),
    "YOUTUBE_API_KEY": ("YouTube Data API key (optional, Creative Commons search)", "youtube_api",
                        "https://console.cloud.google.com/apis/credentials"),
}
MEDIA_KEYS = {"PIXABAY_API_KEY", "PEXELS_API_KEY"}
POSTIZ_KEYS = {"POSTIZ_API_KEY", "POSTIZ_API_URL"}
VALID = re.compile(r"^[A-Za-z0-9_\-.:]{8,300}$")
VALID_URL = re.compile(r"^https?://[A-Za-z0-9._~:/#\[\]@!$&'()*+,;=%\-]+$")
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def env_path() -> Path:
    return Path(os.environ.get("SHORTS_ENV_FILE") or (ROOT / ".env"))


def mask(v: str | None, ascii_only: bool = False) -> str:
    """'gsk_…abcd' (or 'gsk_...abcd' for consoles). Never more than 4+4 characters of the key."""
    if not v:
        return ""
    v = str(v)
    dots = "..." if ascii_only else "…"
    if len(v) < 12:
        return dots + v[-2:]
    prefix = v[:4] if re.match(r"^[A-Za-z]{2,4}[_-]", v) else v[:2]   # never more than 4 + 4 characters
    return f"{prefix}{dots}{v[-4:]}"


def status() -> dict:
    out = {}
    for k, (label, _, url) in KEYS.items():
        v = os.environ.get(k, "")
        out[k] = {"label": label, "set": bool(v), "masked": mask(v), "get_url": url}
    return out


def validate(name: str, value: str) -> str:
    if name not in KEYS:
        raise ValueError(f"Unknown setting {name}")
    value = (value or "").strip().strip('"').strip("'")
    if name == "POSTIZ_API_URL":
        if not VALID_URL.match(value) or not (8 <= len(value) <= 300):
            raise ValueError("Postiz API URL looks wrong (use https://api.postiz.com or https://your-domain).")
        return value.rstrip("/")
    if not VALID.match(value):
        raise ValueError(f"{KEYS[name][0]} key looks wrong (no spaces or quotes; paste just the key).")
    return value


def update_env(updates: dict, path: Path | None = None) -> Path:
    """updates: {NAME: value} to set, {NAME: None} to remove. Keeps every other line and comment,
    replaces the first NAME=... line in place (dropping duplicates), appends new names. Atomic, UTF-8."""
    path = path or env_path()
    lines = read_text(path).splitlines() if path.exists() else []
    done, out = set(), []
    for line in lines:
        m = _LINE.match(line)
        name = m.group(1) if m else None
        if name in updates:
            if name in done:
                continue                       # duplicate line for the same key
            done.add(name)
            if updates[name] is not None:
                out.append(f"{name}={updates[name]}")
            continue
        out.append(line)
    for name, v in updates.items():
        if name not in done and v is not None:
            out.append(f"{name}={v}")
    write_text(path, "\n".join(out).rstrip("\n") + "\n")   # utils.write_text: UTF-8 + os.replace
    return path


def save(updates: dict) -> dict:
    """Validate, write .env, and apply to this process at once (no restart)."""
    clean = {}
    for name, v in updates.items():
        if name not in KEYS:
            raise ValueError(f"Unknown setting {name}")
        clean[name] = None if v is None else validate(name, v)
    if clean:
        update_env(clean)
        for name, v in clean.items():
            if v is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = v
    return status()


def _scrub(text: str, secret: str) -> str:
    text = str(text)
    if secret:
        text = text.replace(secret, mask(secret))
    return re.sub(r"(sk|gsk|csk|xai|AIza|ghp|github_pat)[A-Za-z0-9_\-]{12,}", lambda m: mask(m.group(0)), text)


def test_key(name: str, value: str | None = None, timeout=15) -> dict:
    """One tiny request (list models: no tokens used). Uses `value` if given, else the saved key."""
    from .llm import PROVIDERS, UA
    if name not in KEYS:
        return {"ok": False, "message": "Unknown key"}
    key = validate(name, value) if value else os.environ.get(name, "")
    if not key:
        return {"ok": False, "message": "No key saved yet."}
    if name == "POSTIZ_API_URL":
        return {"ok": True, "message": "OK - saved. The key test lives on POSTIZ_API_KEY."}
    if name == "POSTIZ_API_KEY":
        from . import postiz
        try:
            ch = postiz.list_integrations(key=key)
            return {"ok": True, "message": f"OK - Postiz key works ({len(ch)} channel(s) that can take a short)."}
        except Exception as e:
            return {"ok": False, "message": _scrub(str(e), key)[:300]}
    if name == "YOUTUBE_API_KEY":
        # i18nRegions.list costs 1 unit (search.list would cost 100 — too much for a test).
        from urllib.parse import urlencode
        url = "https://www.googleapis.com/youtube/v3/i18nRegions?" + urlencode({"part": "snippet", "key": key})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ShortsClipCreator"}),
                                        timeout=timeout) as r:
                data = json.loads(r.read() or b"{}")
            n = len(data.get("items") or [])
            return {"ok": True, "message": f"OK - YouTube Data API key works ({n} regions)."}
        except Exception as e:
            return {"ok": False, "message": _scrub(str(e), key)[:300]}
    prov = KEYS[name][1]
    if name in MEDIA_KEYS:
        from urllib.parse import urlencode
        if prov == "pixabay":
            req = urllib.request.Request("https://pixabay.com/api/?" + urlencode({"key": key, "q": "city", "per_page": 3}),
                                         headers={"User-Agent": UA})
        else:
            req = urllib.request.Request("https://api.pexels.com/v1/search?query=city&per_page=1",
                                         headers={"Authorization": key, "User-Agent": UA})
        base = model = ""
        headers = {}
    else:
        _, base, model = PROVIDERS[prov]
        headers = {"Authorization": f"Bearer {key}", "User-Agent": UA}
    if name in MEDIA_KEYS:
        pass
    elif prov == "openrouter":        # /models is public there; /key really checks the key
        req = urllib.request.Request(base.rstrip("/") + "/key", headers=headers)
    elif prov == "github":          # no /models on the inference host: 1-token chat call
        body = json.dumps({"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}).encode()
        req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body, method="POST",
                                     headers={**headers, "Content-Type": "application/json"})
    else:
        req = urllib.request.Request(base.rstrip("/") + "/models", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read() or b"{}")
        if name in MEDIA_KEYS:
            return {"ok": True, "message": "OK - key works (B-roll uses it when Openverse has nothing)."}
        if prov in ("openrouter", "github"):
            return {"ok": True, "message": "OK - key works."}
        n = len(data.get("data", []) or [])
        return {"ok": True, "message": f"OK - key works ({n} models available)."}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300]
        msg = {401: "Key rejected (401): wrong or revoked key.", 403: "Key not allowed (403).",
               429: "Key works but is rate-limited right now (429)."}.get(e.code, f"HTTP {e.code}")
        try:
            detail = json.loads(body)
            detail = (detail[0] if isinstance(detail, list) else detail).get("error", {}).get("message", "")
        except Exception:
            detail = body
        return {"ok": e.code == 429, "message": _scrub(f"{msg} {detail}".strip(), key)[:300]}
    except Exception as e:
        return {"ok": False, "message": _scrub(f"Couldn't reach the API: {e}", key)[:300]}


# ---------------------------------------------------------------- keys.txt (user-provided key file)
KEY_FILES = ("keys.txt", "api_keys.txt", "keys.env", "keys.txt.txt")  # .txt.txt: Windows hides extensions
ALIASES = {"GOOGLE_API_KEY": "GEMINI_API_KEY", "GROQ_KEY": "GROQ_API_KEY", "GEMINI_KEY": "GEMINI_API_KEY",
           "OPENAI_KEY": "OPENAI_API_KEY", "XAI_KEY": "XAI_API_KEY", "GROK_API_KEY": "XAI_API_KEY",
           "GITHUB_TOKEN": "GITHUB_MODELS_TOKEN", "GITHUB_MODELS_KEY": "GITHUB_MODELS_TOKEN", "CEREBRAS_KEY": "CEREBRAS_API_KEY",
           "OPENROUTER_KEY": "OPENROUTER_API_KEY", "MISTRAL_KEY": "MISTRAL_API_KEY",
           "PIXABAY_KEY": "PIXABAY_API_KEY", "PEXELS_KEY": "PEXELS_API_KEY"}
# bare keys recognised by prefix (order matters: sk-or- before sk-). Mistral keys have no prefix: use NAME=value.
PREFIXES = (("gsk_", "GROQ_API_KEY"), ("csk-", "CEREBRAS_API_KEY"), ("sk-or-", "OPENROUTER_API_KEY"),
            ("github_pat_", "GITHUB_MODELS_TOKEN"), ("ghp_", "GITHUB_MODELS_TOKEN"), ("AIza", "GEMINI_API_KEY"),
            ("xai-", "XAI_API_KEY"), ("sk-", "OPENAI_API_KEY"))


def key_files(folder: Path | None = None):
    folder = Path(folder or ROOT)
    return [folder / n for n in KEY_FILES if (folder / n).is_file()]


def parse_key_file(path: Path, warn=None):
    """{NAME: value} from lines like GROQ_API_KEY=gsk_..., 'export X=..', 'X: ..', quoted values,
    or a bare key (recognised by its prefix: gsk_ Groq, AIza Gemini, xai- xAI, sk- OpenAI).
    Empty values, comments and placeholders are skipped. Never logs values."""
    warn = warn or (lambda m: None)
    out = {}
    for n, raw in enumerate(read_text(path).splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", ";", "//")):
            continue
        m = re.match(r"^(?:export\s+|set\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*(.*)$", line)
        if m:
            name, value = m.group(1).upper(), m.group(2).strip().strip('"').strip("'").strip()
            name = ALIASES.get(name, name)
        else:
            value = line.strip('"').strip("'")
            name = next((k for p_, k in PREFIXES if value.startswith(p_)), None)
            if not name:
                warn(f"  {path.name} line {n}: not a KEY=value line, skipped")
                continue
        if not value or value.lower().startswith(("paste", "your", "<", "xxx")):
            continue
        if name not in KEYS:
            warn(f"  {path.name} line {n}: unknown name {name}, skipped")
            continue
        if not VALID.match(value):
            warn(f"  {path.name} line {n}: {KEYS[name][0]} key looks wrong (spaces or odd characters), skipped")
            continue
        out[name] = value
    return out


def env_values(path: Path | None = None) -> dict:
    path = path or env_path()
    vals = {}
    if path.exists():
        for line in read_text(path).splitlines():
            m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
            if m:
                vals.setdefault(m.group(1), m.group(2).strip().strip('"').strip("'"))
    return vals


def merge_key_files(folder: Path | None = None, log=print, quiet_if_unchanged=False) -> dict:
    """Merge keys.txt / api_keys.txt / keys.env into .env (create it if missing, update key lines in
    place, keep everything else) and apply them to this process. The key file wins over the
    environment, so a new key placed there is always the one used. Returns {NAME: masked}."""
    files = key_files(folder)
    if not files:
        return {}
    keys, warns = {}, []
    for f in files:                                 # later files override earlier ones
        keys.update(parse_key_file(f, warn=warns.append))
    if not keys:
        for w in warns:
            log(w)
        log(f"  {', '.join(f.name for f in files)}: no keys found (expected lines like GROQ_API_KEY=gsk_...)")
        return {}
    current = env_values()
    changed = {k: v for k, v in keys.items() if current.get(k) != v}
    if changed:
        update_env(changed)
    for k, v in keys.items():
        os.environ[k] = v
    if changed or not quiet_if_unchanged:
        for w in warns:
            log(w)
        src = ", ".join(f.name for f in files)
        for k, v in keys.items():
            state = "loaded" if k in changed else "already in .env"
            log(f"{KEYS[k][0].replace(' (optional)', '')} key {state} ({mask(v, ascii_only=True)}) from {src}")
    return {k: mask(v) for k, v in keys.items()}


def startup(log=print):
    """Called by the CLI and web app before anything else: merge the key file, then load .env."""
    from .utils import load_dotenv
    try:
        merge_key_files(log=log, quiet_if_unchanged=True)
    except Exception as e:                          # a broken key file must never stop the app
        log(f"Could not read the key file: {type(e).__name__}")
    load_dotenv(env_path())


def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Merge keys.txt into .env and show key status (masked).")
    ap.add_argument("--merge-keys", action="store_true", help="merge keys.txt / api_keys.txt / keys.env into .env")
    ap.add_argument("--status", action="store_true", help="show which keys are set (masked)")
    a = ap.parse_args(argv)
    from .utils import load_dotenv, safe_console
    safe_console()
    if a.merge_keys:
        if not key_files():
            print("No keys.txt found next to setup.bat (optional). Copy keys.example.txt to keys.txt and paste your key to enable AI ranking.")
        else:
            merge_key_files()
    load_dotenv(env_path())
    if a.status or not a.merge_keys:
        for k, (label, _, _) in KEYS.items():
            v = os.environ.get(k)
            print(f"{label}: {('set (' + mask(v, ascii_only=True) + ')') if v else 'not set'}")


if __name__ == "__main__":
    _main()
