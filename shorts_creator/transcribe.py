"""Speech-to-text with faster-whisper (local CPU, no AI service needed).

Long videos: only a 16 kHz mono WAV is extracted (with progress), then transcribed in ~10 minute chunks
cut at quiet points. Each chunk is cached, so memory stays flat for 1-3 h videos and an interrupted run
resumes where it stopped.
"""
import os
import re
import subprocess
import wave
from pathlib import Path

import numpy as np

from .utils import ffmpeg_bin, read_json, write_json

SR = 16000
CHUNK_S = float(os.environ.get("WHISPER_CHUNK_S", 600))
SEARCH_S = 20.0          # look this far back from a chunk end for the quietest point


def extract_audio(video: Path, wav: Path, duration: float | None = None, progress=None):
    """video -> 16 kHz mono 16-bit WAV. Reuses a complete earlier extraction. progress(f) by audio time."""
    wav = Path(wav)
    done = wav.with_suffix(".done")
    if wav.exists() and done.exists():
        return wav
    part = wav.with_name(wav.stem + ".part.wav")
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(video), "-vn", "-sn", "-dn", "-ac", "1",
           "-ar", str(SR), "-c:a", "pcm_s16le", "-progress", "pipe:1", "-nostats", "-loglevel", "error", str(part)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    from . import jobctl
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         errors="replace", creationflags=flags, **jobctl.popen_group_kwargs())
    _tok = jobctl.current()
    if _tok:
        _tok.add(p)
    import threading
    err = []
    t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    t.start()
    try:
        for line in p.stdout:
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
            if m and progress and duration:
                progress(min(int(m.group(1)) / 1e6 / duration, 1.0))   # may raise (job cancelled)
        p.wait()
    except BaseException:
        jobctl.kill_tree(p)
        p.wait()
        part.unlink(missing_ok=True)
        raise
    finally:
        if _tok:
            _tok.discard(p)
    if _tok and _tok.cancelled:
        part.unlink(missing_ok=True)
        raise jobctl.Cancelled()
    t.join(5)
    if p.returncode != 0 or not part.exists():
        part.unlink(missing_ok=True)
        raise RuntimeError("Could not extract the audio: " + ("".join(err)[-800:] or f"ffmpeg exit {p.returncode}"))
    os.replace(part, wav)
    done.write_text("ok", encoding="utf-8")
    if progress:
        progress(1.0)
    return wav


def _read(wf, start_s, dur_s):
    wf.setpos(min(int(start_s * SR), wf.getnframes()))
    raw = wf.readframes(int(dur_s * SR))
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def plan_chunks(wav: Path, chunk_s: float = CHUNK_S):
    """[(start, end)] seconds, each ending at the quietest 0.1 s near the nominal boundary."""
    with wave.open(str(wav), "rb") as wf:
        total = wf.getnframes() / wf.getframerate()
        out, t = [], 0.0
        while total - t > chunk_s * 1.25:
            lo = t + chunk_s - SEARCH_S
            a = _read(wf, lo, SEARCH_S)
            k = int(0.1 * SR)
            n = len(a) // k
            if n:
                e = (a[: n * k].reshape(n, k) ** 2).mean(axis=1)
                cut = lo + (int(np.argmin(e)) + 0.5) * 0.1
            else:
                cut = t + chunk_s
            out.append((round(t, 2), round(cut, 2)))
            t = cut
        out.append((round(t, 2), round(total, 3)))
    return out, total


def transcribe(wav: Path, model_size: str = "small", language: str | None = None, cache: Path | None = None,
               progress=None, log=None) -> dict:
    if cache and cache.exists():
        return read_json(cache)
    from faster_whisper import WhisperModel

    device = os.environ.get("WHISPER_DEVICE", "cpu")
    compute = os.environ.get("WHISPER_COMPUTE", "int8" if device == "cpu" else "float16")
    # >4 threads made CTranslate2 int8 output unstable in testing (dropped words), so cap it by default
    threads = int(os.environ.get("WHISPER_THREADS", min(4, os.cpu_count() or 4)))
    chunks, total = plan_chunks(wav)
    cdir = (cache.parent / (cache.stem + "_chunks")) if cache else None
    if cdir:
        cdir.mkdir(parents=True, exist_ok=True)
    model = None
    words, segs, lang = [], [], language
    for i, (a, b) in enumerate(chunks):
        cf = cdir / f"{i:04d}_{a:.2f}_{b:.2f}.json" if cdir else None
        if cf and cf.exists():
            part = read_json(cf)
        else:
            if model is None:
                model = WhisperModel(model_size, device=device, compute_type=compute, cpu_threads=threads)
            with wave.open(str(wav), "rb") as wf:
                audio = _read(wf, a, b - a)

            def sub(f, a=a, b=b):
                if progress and total:
                    progress(min((a + f * (b - a)) / total, 1.0))
            part = _run(model, audio, lang, sub, vad=True)
            # sanity check: real speech is ~100-180 wpm; very low coverage means a decode failure -> retry without VAD
            minutes = max((b - a) / 60, 0.1)
            loud = float(np.sqrt((audio ** 2).mean() + 1e-12)) > 0.01 if len(audio) else False
            if len(part["words"]) / minutes < 40 and loud:
                retry = _run(model, audio, lang, sub, vad=False)
                if len(retry["words"]) > len(part["words"]):
                    part = retry
            del audio
            if cf:
                write_json(cf, part)
        lang = lang or part.get("language")        # chunk 1 decides; later chunks keep it (consistent + faster)
        for s in part["segments"]:
            segs.append({**s, "start": s["start"] + a, "end": s["end"] + a})
        for w in part["words"]:
            words.append({**w, "start": w["start"] + a, "end": w["end"] + a})
        if progress and total:
            progress(min(b / total, 1.0))
        if log and len(chunks) > 1:
            log(f"  transcribed {_hms(b)} / {_hms(total)} ({b / total:.0%})")
    result = {"language": lang or "en", "duration": total, "segments": segs, "words": words}
    if cache:
        write_json(cache, result)
    return result


def _hms(s):
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _run(model, audio, language, progress, vad=True):
    segments, info = model.transcribe(audio, language=language, word_timestamps=True, vad_filter=vad,
                                      beam_size=5, condition_on_previous_text=False)
    words, segs = [], []
    for seg in segments:
        segs.append({"start": seg.start, "end": seg.end, "text": seg.text.strip()})
        for w in seg.words or []:
            t = w.word.strip()
            if t:
                words.append({"word": t, "start": float(w.start), "end": float(w.end), "prob": float(w.probability)})
        if progress and info.duration:
            progress(min(seg.end / info.duration, 1.0))
    return {"language": info.language, "duration": info.duration, "segments": segs, "words": words}
