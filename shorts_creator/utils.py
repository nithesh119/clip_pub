"""Shared helpers. Everything here is cross-platform (Linux, macOS, Windows).

Windows rules followed across the codebase:
  * all text files are read/written as UTF-8 explicitly (never the locale code page)
  * ffmpeg/ffprobe are called by full path (found on PATH, via FFMPEG_PATH, or in common install dirs)
  * subprocess output is decoded as UTF-8 with errors="replace"
  * no absolute paths inside ffmpeg filtergraphs (see filter_path / render_clip)
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = ROOT / "fonts"
MODELS_DIR = ROOT / "models"
IS_WINDOWS = os.name == "nt"


# ---------------------------------------------------------------- text I/O
def read_text(path) -> str:
    return Path(path).read_text(encoding="utf-8-sig", errors="replace")  # -sig: tolerate a Notepad BOM


def write_text(path, text: str):
    """Write UTF-8 atomically (temp file + os.replace works on Windows even if the target exists)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def write_json(path, obj, indent=1):
    write_text(path, json.dumps(obj, indent=indent, ensure_ascii=False))


def read_json(path):
    return json.loads(read_text(path))


def safe_console():
    """Never crash on emoji/Hindi when printing to a cp1252 console or redirected file."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="backslashreplace")
        except Exception:
            pass


def load_dotenv(path=None):
    """Minimal .env loader (KEY=VALUE lines, # comments). Existing env vars win."""
    p = Path(path) if path else ROOT / ".env"
    if not p.exists():
        return
    for line in read_text(p).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


# ---------------------------------------------------------------- ffmpeg discovery
_BIN_CACHE: dict[str, str] = {}


def _windows_candidates(name: str) -> list[str]:
    exe = name + ".exe"
    la = os.environ.get("LOCALAPPDATA", "")
    pf = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")]
    up = os.environ.get("USERPROFILE", "")
    pats = [
        os.path.join(la, "Microsoft", "WinGet", "Links", exe),
        os.path.join(la, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "**", "bin", exe),
        os.path.join(la, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "**", "bin", exe),
        os.path.join("C:\\", "ffmpeg", "bin", exe),
        os.path.join("C:\\", "ffmpeg", exe),
        os.path.join(os.environ.get("ChocolateyInstall", r"C:\ProgramData\chocolatey"), "bin", exe),
        os.path.join(up, "scoop", "shims", exe),
        os.path.join(up, "scoop", "apps", "ffmpeg", "current", "bin", exe),
        *[os.path.join(p, "ffmpeg", "bin", exe) for p in pf],
        *[os.path.join(p, "FFmpeg", "bin", exe) for p in pf],
    ]
    out = []
    for pat in pats:
        out += sorted(glob.glob(pat, recursive=True), reverse=True) if "*" in pat else [pat]
    return out


def find_bin(name: str) -> str:
    """Full path to ffmpeg/ffprobe. Order: FFMPEG_PATH (file or dir) -> PATH -> common install dirs."""
    if name in _BIN_CACHE:
        return _BIN_CACHE[name]
    exe = name + (".exe" if IS_WINDOWS else "")
    cands = []
    env = os.environ.get("FFMPEG_PATH") or os.environ.get("FFMPEG_DIR")
    if env:
        env = env.strip().strip('"')
        d = env if os.path.isdir(env) else os.path.dirname(env)
        cands += [os.path.join(d, exe), os.path.join(d, "bin", exe)]
        if name == "ffmpeg" and os.path.isfile(env):
            cands.insert(0, env)
    w = shutil.which(name)
    if w:
        cands.append(w)
    if IS_WINDOWS:
        cands += _windows_candidates(name)
    else:
        cands += [f"/usr/bin/{name}", f"/usr/local/bin/{name}", f"/opt/homebrew/bin/{name}"]
    for c in cands:
        if c and os.path.isfile(c):
            _BIN_CACHE[name] = os.path.abspath(c)
            return _BIN_CACHE[name]
    hint = ("Install it with:  winget install --id Gyan.FFmpeg -e   (then reopen the terminal), or set "
            "FFMPEG_PATH=C:\\path\\to\\ffmpeg\\bin in .env") if IS_WINDOWS else \
        "Install it (apt install ffmpeg / brew install ffmpeg) or set FFMPEG_PATH."
    raise RuntimeError(f"{name} not found. {hint}")


def ffmpeg_bin() -> str:
    return find_bin("ffmpeg")


def ffprobe_bin() -> str:
    try:
        return find_bin("ffprobe")
    except RuntimeError:  # ffprobe normally sits next to ffmpeg
        p = Path(ffmpeg_bin()).with_name("ffprobe" + (".exe" if IS_WINDOWS else ""))
        if p.exists():
            return str(p)
        raise


def require_bin(name):
    find_bin(name)


# ---------------------------------------------------------------- subprocess
def _fix_cmd(cmd):
    cmd = [str(c) for c in cmd]
    if cmd and cmd[0] == "ffmpeg":
        cmd[0] = ffmpeg_bin()
    elif cmd and cmd[0] == "ffprobe":
        cmd[0] = ffprobe_bin()
    return cmd


def popen_kwargs():
    """Hide the flashing console window for child processes on Windows."""
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def run(cmd, check=True, **kw):
    """Run a command (list, never shell=True), UTF-8 decoded; raise with stderr tail on failure."""
    from . import jobctl
    cmd = _fix_cmd(cmd)
    if jobctl.current() is None:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           **popen_kwargs(), **kw)
    else:   # web job: the Cancel button kills this process (tree) right away
        jobctl.check()
        timeout = kw.pop("timeout", None)
        stdin_data = kw.pop("input", None)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.PIPE if stdin_data is not None else None,
                                text=True, encoding="utf-8", errors="replace",
                                **popen_kwargs(), **jobctl.popen_group_kwargs(), **kw)
        with jobctl.track(proc):
            try:
                out, err = proc.communicate(stdin_data, timeout=timeout)
            except BaseException:
                jobctl.kill_tree(proc)
                proc.wait()
                raise
        jobctl.check()          # killed by Cancel: report the cancel, not "Command failed"
        p = subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    if check and p.returncode != 0:
        rc = p.returncode if p.returncode < 2 ** 31 else p.returncode - 2 ** 32  # Windows shows -22 as 4294967274
        raise RuntimeError(f"Command failed ({rc}): {subprocess.list2cmdline(cmd)}\n{(p.stderr or '')[-2000:]}")
    return p


def run_ffmpeg_progress(cmd, duration: float, on_progress=None, stall_after: float = 180.0, on_stall=None,
                        cwd=None):
    """Run an ffmpeg command and report how far it is: on_progress(fraction 0..1) from ffmpeg's own
    `-progress pipe:1` out_time (throttled to ~2 per second). on_stall(seconds) is called once when
    out_time stops advancing for `stall_after` s (a warning only: slow but advancing renders never count).
    Inside a web job the Cancel button kills ffmpeg at once (process tree), like run()."""
    import queue
    import threading
    from . import jobctl
    cmd = _fix_cmd(cmd)
    i = 1
    cmd = cmd[:i] + ["-progress", "pipe:1", "-nostats"] + cmd[i:]
    jobctl.check()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace", cwd=cwd,
                            **popen_kwargs(), **jobctl.popen_group_kwargs())
    err: list[str] = []
    q: "queue.Queue[str | None]" = queue.Queue()

    def pump_out():
        try:
            for ln in proc.stdout:
                q.put(ln)
        except (OSError, ValueError):
            pass
        q.put(None)

    def pump_err():
        try:
            err.append(proc.stderr.read())
        except (OSError, ValueError):
            pass

    for fn in (pump_out, pump_err):
        threading.Thread(target=fn, daemon=True).start()
    tok = jobctl.current()
    if tok:
        tok.add(proc)
    last_t, last_adv, last_report, warned = -1.0, time.monotonic(), 0.0, False
    try:
        while True:
            if tok and tok.cancelled:
                raise jobctl.Cancelled()
            try:
                ln = q.get(timeout=0.5)
            except queue.Empty:
                ln = ""
            if ln is None:
                break
            m = re.match(r"out_time_(?:us|ms)=(\d+)", ln.strip())
            now = time.monotonic()
            if m:
                t = int(m.group(1)) / 1e6
                if t > last_t + 1e-3:
                    last_t, last_adv = t, now
                    if warned:
                        warned = False
                    if on_progress and duration and (now - last_report >= 0.5):
                        last_report = now
                        on_progress(min(max(t / duration, 0.0), 0.999))
            if not warned and now - last_adv > stall_after:
                warned = True
                if on_stall:
                    on_stall(round(now - last_adv))
        proc.wait()
    except BaseException:
        jobctl.kill_tree(proc)
        try:
            proc.wait(10)
        except Exception:   # noqa: BLE001
            pass
        raise
    finally:
        if tok:
            tok.discard(proc)
    jobctl.check()
    if proc.returncode != 0:
        rc = proc.returncode if proc.returncode < 2 ** 31 else proc.returncode - 2 ** 32
        raise RuntimeError(f"Command failed ({rc}): {subprocess.list2cmdline(cmd)}\n{''.join(err)[-2000:]}")
    if on_progress:
        on_progress(1.0)
    return proc.returncode


def ffprobe(path):
    p = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    info = json.loads(p.stdout)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    num, den = (v.get("r_frame_rate", "30/1").split("/") if v else ("30", "1"))
    return {
        "duration": float(info["format"].get("duration", 0)),
        "width": int(v["width"]) if v else 0,
        "height": int(v["height"]) if v else 0,
        "fps": float(num) / float(den or 1) if v else 30.0,
        "has_video": v is not None,
        "has_audio": any(s.get("codec_type") == "audio" for s in info["streams"]),
    }


# ---------------------------------------------------------------- ffmpeg filter paths
def filter_escape(value: str) -> str:
    """Escape a string for use as an option value inside an ffmpeg -filter_complex graph.

    Two levels (ffmpeg-filters "Notes on filtergraph escaping"):
      1. option value: wrap in '...' ; a literal ' becomes '\\'' (close, escaped quote, reopen)
      2. graph level: backslash-escape  \\ ' [ ] , ;
    Forward slashes are used for paths, so Windows 'C:/x/y' works (the colon is inside quotes).
    """
    lvl1 = "'" + value.replace("'", "'\\''") + "'"
    out = []
    for ch in lvl1:
        if ch in "\\'[],;":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def filter_path(path, cwd=None) -> str:
    """Path for a filtergraph: relative to cwd with forward slashes when possible (no drive colon,
    no user folder names), else absolute with forward slashes; always escaped."""
    p = Path(path)
    if cwd is not None:
        try:
            rel = os.path.relpath(p, cwd)  # ValueError on Windows if on another drive
            p_str = Path(rel).as_posix()
        except ValueError:
            p_str = p.resolve().as_posix()
    else:
        p_str = p.resolve().as_posix()
    if re.fullmatch(r"[A-Za-z0-9_./-]+", p_str):
        return p_str  # plain: no escaping needed (the common case)
    return filter_escape(p_str)


# ---------------------------------------------------------------- filenames
WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_filename(name: str, max_len: int = 80, default: str = "file") -> str:
    """Make a filename valid on Windows, macOS and Linux (keeps unicode letters, drops <>:"/\\|?* etc)."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name))
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.split(".")[0].lower() in WIN_RESERVED:
        stem = "_" + stem
    ext = ext[:10]
    stem = stem[: max(1, max_len - len(ext) - 1)].rstrip(". ")
    out = f"{stem}.{ext}" if ext else stem
    return out or default


def fmt_ts(sec):
    m, s = divmod(sec, 60)
    return f"{int(m):02d}:{s:05.2f}"


def detect_letterbox(path, duration, samples=5):
    """Find black bars baked into the picture (e.g. 2.39:1 films inside a 16:9 frame).
    Returns (top, content_height) or None when there are no significant bars."""
    info = ffprobe(path)
    w, h = info["width"], info["height"]
    heights, tops = [], []
    for i in range(samples):
        t = duration * (i + 1) / (samples + 1)
        p = run(["ffmpeg", "-hide_banner", "-ss", f"{t:.2f}", "-i", str(path), "-t", "1.5",
                 "-vf", "cropdetect=limit=24:round=2:reset=0", "-an", "-f", "null", "-"], check=False)
        m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", p.stderr or "")
        if m:
            cw, ch, cx, cy = map(int, m[-1])
            if cw >= 0.9 * w:  # only trust horizontal-bar (letterbox) detections
                heights.append(ch)
                tops.append(cy)
    if len(heights) < max(2, samples // 2):
        return None
    ch = max(heights)                      # most conservative: keep the tallest content seen
    top = min(tops[i] for i in range(len(heights)) if heights[i] == ch)
    if ch >= 0.93 * h or ch < 0.4 * h:
        return None
    return top // 2 * 2, ch // 2 * 2


# ---------------------------------------------------------------- time range (--start / --end)
class TimeRangeError(ValueError):
    """Bad Start/End time (shown to the user as-is)."""


def parse_timecode(value, field: str = "Time") -> float | None:
    """'1:02:03' / '02:03' / '90' / '90.5' / '' -> seconds (None when blank)."""
    if value is None:
        return None
    s = str(value).strip().replace(",", ".")
    if not s:
        return None
    parts = s.split(":")
    if len(parts) > 3 or any(p.strip() == "" for p in parts):
        raise TimeRangeError(f"{field} '{value}' is not a valid time. Use HH:MM:SS, MM:SS or seconds (e.g. 1:05:30, 12:40 or 95).")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise TimeRangeError(f"{field} '{value}' is not a valid time. Use HH:MM:SS, MM:SS or seconds (e.g. 1:05:30, 12:40 or 95).")
    if any(n < 0 for n in nums):
        raise TimeRangeError(f"{field} can't be negative.")
    if len(nums) > 1 and (nums[-1] >= 60 or (len(nums) == 3 and nums[1] >= 60)):
        raise TimeRangeError(f"{field} '{value}': minutes and seconds must be below 60.")
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return total


def fmt_timecode(sec: float) -> str:
    sec = max(0, int(round(sec)))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def check_range(start: float | None, end: float | None, duration: float | None = None,
                min_len: float = 5.0) -> tuple[float, float | None]:
    """Validate a time range. Returns (start, end) with blanks resolved (end None if duration unknown)."""
    s = start or 0.0
    if end is not None and end <= s:
        raise TimeRangeError(f"Start time ({fmt_timecode(s)}) must be before End time ({fmt_timecode(end)}).")
    if duration:
        if s >= duration:
            raise TimeRangeError(f"Start time {fmt_timecode(s)} is after the end of the video "
                                 f"(the video is {fmt_timecode(duration)} long).")
        if end is not None and end > duration + 1.0:
            raise TimeRangeError(f"End time {fmt_timecode(end)} is past the end of the video "
                                 f"(the video is {fmt_timecode(duration)} long). Leave End blank for 'until the end'.")
        end = min(end, duration) if end is not None else duration
    if end is not None and end - s < min_len:
        raise TimeRangeError(f"The time range {fmt_timecode(s)}–{fmt_timecode(end)} is only {end - s:.0f}s; "
                             f"make it at least {min_len:.0f}s.")
    return s, end
