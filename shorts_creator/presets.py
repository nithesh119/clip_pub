"""Named generation presets, stored permanently in presets.json in the app folder.

presets.json is not in the update zip, so extracting a new version never removes your presets.
Settings are stored with the web form field names; cli_defaults() maps them to shorts.py options.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path

from .utils import ROOT, read_json, write_json

_LOCK = threading.Lock()
SKIP = {"url", "file", "upload_id", "local_path", "music_upload_id", "music_file", "batch", "start_time",
        "end_time", "preset"}
NAME_RX = re.compile(r"^[\w .,()&+\-'!#@]{1,40}$", re.UNICODE)


def path() -> Path:
    return Path(os.environ.get("SHORTS_PRESETS_FILE") or (ROOT / "presets.json"))


def _load() -> dict:
    p = path()
    try:
        d = read_json(p) if p.is_file() else {}
    except (OSError, ValueError):
        d = {}
    pre = d.get("presets") if isinstance(d, dict) else None
    return pre if isinstance(pre, dict) else {}


def _save(pre: dict):
    write_json(path(), {"version": 1, "presets": pre}, indent=2)


def clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not NAME_RX.match(name):
        raise ValueError("Preset name: 1-40 letters, numbers, spaces or simple punctuation.")
    return name


def clean_settings(settings: dict) -> dict:
    out = {}
    for k, v in (settings or {}).items():
        if k in SKIP or not re.fullmatch(r"[a-z_]{2,40}", str(k)):
            continue
        if isinstance(v, list):
            out[k] = [str(x)[:80] for x in v][:30]
        elif isinstance(v, (bool, int, float)) or v is None:
            out[k] = v
        else:
            out[k] = str(v)[:200]
    return out


def list_presets() -> dict:
    with _LOCK:
        return _load()


def get(name: str) -> dict:
    pre = list_presets()
    if name in pre:
        return pre[name]
    low = {k.lower(): k for k in pre}
    if name.lower() in low:
        return pre[low[name.lower()]]
    raise KeyError(name)


def save(name: str, settings: dict, overwrite: bool = True) -> dict:
    name = clean_name(name)
    with _LOCK:
        pre = _load()
        if name in pre and not overwrite:
            raise ValueError(f"A preset called '{name}' already exists.")
        pre[name] = clean_settings(settings)
        _save(pre)
        return pre


def rename(old: str, new: str) -> dict:
    new = clean_name(new)
    with _LOCK:
        pre = _load()
        if old not in pre:
            raise KeyError(old)
        if new != old and new in pre:
            raise ValueError(f"A preset called '{new}' already exists.")
        pre = {(new if k == old else k): v for k, v in pre.items()}
        _save(pre)
        return pre


def delete(name: str) -> dict:
    with _LOCK:
        pre = _load()
        if name not in pre:
            raise KeyError(name)
        pre.pop(name)
        _save(pre)
        return pre


def _b(v):
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "on", "yes")


def cli_defaults(s: dict) -> dict:
    """Preset (form names) -> argparse defaults for shorts.py (explicit command-line flags still win)."""
    m = {}
    num = lambda v, f=float: f(float(v))  # noqa: E731
    direct = {"min_len": float, "max_len": float, "crop": str, "hook_duration": float, "hook_color": str,
              "model": str, "min_score": float, "music_pick": str, "watermark": str, "watermark_position": str,
              "watermark_size": str, "effects_pick": str, "caption_style": str, "caption_font": str,
              "caption_color": str, "caption_position": str, "cut_strength": str, "caption_lang": str,
              "caption_mode": str, "music_url": str}
    for k, f in direct.items():
        if s.get(k) not in (None, ""):
            try:
                m[k if k not in ("music_url",) else "music"] = f(s[k]) if f is not float else num(s[k])
            except (TypeError, ValueError):
                pass
    if "num_clips" in s:
        v = str(s["num_clips"]).lower()
        m["num_clips"] = 0 if v in ("all", "0", "") else int(float(v))
    for k in ("music_count", "effects_count", "retention_count", "broll_count"):
        if str(s.get(k, "")).strip() not in ("", "all"):
            try:
                m[k] = int(float(s[k]))
            except ValueError:
                pass
    if "music_volume" in s:
        v = float(s["music_volume"])
        m["music_volume"] = v / 100 if v > 1 else v
    if "watermark_opacity" in s:
        v = float(s["watermark_opacity"])
        m["watermark_opacity"] = v / 100 if v > 1 else v
    if "hook" in s:
        m["hook"] = _b(s["hook"])
    if "karaoke" in s:
        m["no_karaoke"] = not _b(s["karaoke"])
    if "use_llm" in s:
        m["no_llm"] = not _b(s["use_llm"])
    for k in ("effects", "emoji", "broll", "retention", "cover", "broll_credit"):
        if k in s:
            m[k] = _b(s[k])
    if s.get("effects_list"):
        v = s["effects_list"]
        m["effects_list"] = ",".join(v) if isinstance(v, list) else str(v)
    if s.get("facecam"):
        from .stream import parse_facecam
        try:
            m["facecam"] = parse_facecam(s["facecam"])
        except ValueError:
            pass
    return m
