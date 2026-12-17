"""Background music: fetch (file or link), find the best section, mix it quietly under speech.

Best section (numpy only, no librosa):
  * energy   = RMS loudness per 0.5 s
  * onsets   = spectral flux (how much new sound starts), i.e. rhythm / activity
  * chorus   = repetition: a chroma-like 12-bin pitch profile per second, compared with every other
               part of the track at least 8 s away. A chorus is loud AND repeats.
  Silent intros/outros (>= 20 dB below the loud parts) are excluded.
Mixing (one ffmpeg graph): the music is gain-matched to this clip's speech level, then scaled by the
user volume (0.12 = 12% => about -18 dB under the speech), ducked by sidechaincompress while
someone talks, faded in 0.5 s / out 1 s, and looped if the track is shorter than the clip.
"""
from __future__ import annotations

import hashlib
import re
import wave
from pathlib import Path

import numpy as np

from .download import extract_url, fetch, is_url, to_wav
from .utils import read_json, write_json

SR = 11025          # analysis rate
FADE_IN, FADE_OUT = 0.5, 1.0


def load_mono(path, sr=SR, start=None, dur=None):
    """16-bit PCM WAV -> mono float32 at `sr` (simple decimation; fine for analysis)."""
    with wave.open(str(path), "rb") as w:
        rate, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        if start:
            w.setpos(min(int(start * rate), n))
        cnt = n if dur is None else int(dur * rate)
        raw = w.readframes(cnt)
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        a = a[: len(a) // ch * ch].reshape(-1, ch).mean(axis=1)
    step = max(1, int(round(rate / sr)))
    if step > 1:
        a = a[: len(a) // step * step].reshape(-1, step).mean(axis=1)
    return a, rate / step


def rms_db(a):
    return float(20 * np.log10(np.sqrt(np.mean(a.astype(np.float64) ** 2)) + 1e-9)) if len(a) else -120.0


def prepare(source: str, cache_root: Path, cookies=None, log=print):
    """Return (music.wav path, title). Links are downloaded audio-only (cached), files converted."""
    source = extract_url(source)
    key = hashlib.sha1(source.encode("utf-8")).hexdigest()[:12]
    d = Path(cache_root) / f"music_{key}"
    d.mkdir(parents=True, exist_ok=True)
    if is_url(source):
        log(f"Fetching music (audio only): {source}")
        return fetch(source, d, cookies=cookies, log=log, audio_only=True)
    p = Path(source).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"Music file not found: {source}")
    out = d / "music.wav"
    if not out.exists() or out.stat().st_mtime < p.stat().st_mtime:
        to_wav(p, out)
    title = re.sub(r"^[0-9a-f]{8}_", "", p.stem)   # strip the web upload prefix
    return out, title


def analyze(wav: Path, cache: Path | None = None):
    """Per-second section score (0..1) + track duration. Cached as JSON next to the wav."""
    cache = cache or Path(wav).with_suffix(".analysis.json")
    if cache.exists() and cache.stat().st_mtime >= Path(wav).stat().st_mtime:
        d = read_json(cache)
        return np.array(d["score"]), d["duration"]
    a, sr = load_mono(wav)
    dur = len(a) / sr
    n_fft, hop = 2048, int(sr * 0.25)
    if len(a) < n_fft * 2:
        return np.ones(max(1, int(dur))), dur
    frames = np.lib.stride_tricks.sliding_window_view(a, n_fft)[::hop] * np.hanning(n_fft)
    mag = np.abs(np.fft.rfft(frames, axis=1)).astype(np.float32)
    power = (frames ** 2).mean(axis=1)
    logm = np.log1p(mag)
    flux = np.r_[0, np.clip(np.diff(logm, axis=0), 0, None).sum(axis=1)]
    # chroma-ish: fold FFT bins 55 Hz .. 4 kHz into 12 pitch classes
    freqs = np.fft.rfftfreq(n_fft, 1 / sr)
    sel = (freqs > 55) & (freqs < 4000)
    pc = (np.round(12 * np.log2(freqs[sel] / 440.0)) % 12).astype(int)
    chroma = np.zeros((len(mag), 12), np.float32)
    for k in range(12):
        chroma[:, k] = mag[:, sel][:, pc == k].sum(axis=1)
    per = 4  # frames per second
    n_s = len(power) // per
    if n_s < 2:
        return np.ones(max(1, n_s)), dur
    n_s = len(power) // per
    # average POWER per second, then dB (averaging dB would let gaps between beats sink loud parts)
    E = 10 * np.log10(power[: n_s * per].reshape(n_s, per).mean(axis=1) + 1e-12)
    F = flux[: n_s * per].reshape(n_s, per).mean(axis=1)
    C = chroma[: n_s * per].reshape(n_s, per, 12).mean(axis=1)
    C = C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)
    # repetition: smoothed self-similarity over 6 s windows, best match >= 8 s away
    S = C @ C.T
    k = 6
    ker = np.eye(k) / k
    from numpy.lib.stride_tricks import sliding_window_view as swv
    if n_s > k:
        diag = swv(np.pad(S, ((0, k - 1), (0, k - 1)), mode="edge"), (k, k)).reshape(n_s, n_s, k * k) @ ker.ravel()
    else:
        diag = S
    lag = np.abs(np.arange(n_s)[:, None] - np.arange(n_s)[None, :])
    diag = np.where(lag >= 8, diag, 0)
    R = diag.max(axis=1) if n_s > 8 else np.zeros(n_s)

    def z(x):
        return (x - np.median(x)) / (x.std() + 1e-9)
    score = z(E) + 0.5 * z(F) + 0.6 * z(R)
    loud = np.percentile(E, 90)
    score[E < loud - 20] = -5          # silence / long quiet intro
    score = (score - score.min()) / (score.max() - score.min() + 1e-9)
    write_json(cache, {"score": [round(float(v), 4) for v in score], "duration": dur})
    return score, dur


def pick_starts(score, track_dur, clip_durs):
    """One start offset per clip: the best-scoring windows, spread out so clips don't all reuse the
    same segment (unless the track is too short to offer alternatives)."""
    score = np.asarray(score, dtype=float)
    out, used = [], []
    for L in clip_durs:
        Li = max(1, int(round(L)))
        if track_dur < L + 4 or len(score) <= Li:
            out.append(0.0)       # short track: start at the top, it loops
            continue
        cs = np.r_[0, np.cumsum(score)]
        win = (cs[Li:] - cs[:-Li]) / Li          # mean score of window starting at s
        win = win[: max(1, int(track_dur - L) + 1)]
        pen = np.zeros_like(win)
        for u in used:                            # push away from windows already used
            pen += 0.35 * np.exp(-(((np.arange(len(win)) - u) / max(Li * 0.6, 4)) ** 2))
        s = int(np.argmax(win - pen))
        used.append(s)
        out.append(float(s))
    return out


def audio_filter(music_idx: int, start_gap: float, dur: float, gain: float, stem=False,
                 has_speech_audio=True) -> str:
    """Filter graph text producing [aout] from [0:a] (speech) and [music_idx:a] (music, already
    seeked/looped by input options). stem=True outputs only the ducked music (for measuring)."""
    fo = max(0.0, dur - FADE_OUT)
    m = (f"[{music_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
         f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,volume={gain:.5f},"
         f"afade=t=in:st=0:d={FADE_IN},afade=t=out:st={fo:.3f}:d={FADE_OUT}[mus];")
    if not has_speech_audio:
        return m + "[mus]anull[aout]"
    g = (m + "[0:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit=2[sp][sc];"
         # ducking: while speech is present the music drops a further ~6-10 dB
         "[mus][sc]sidechaincompress=threshold=0.015:ratio=6:attack=15:release=450:makeup=1[duck];")
    if stem:
        return g + "[sp]anullsink;[duck]anull[aout]"
    return g + "[sp][duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"


def gain_for(speech_wav, clip_start, clip_dur, music_wav, music_start, volume):
    """Linear gain so the music sits `volume` (0..1, e.g. 0.12) relative to this clip's speech level.
    0.12 -> about -18 dB under the speech before ducking. Capped to avoid boosting noise."""
    sp, _ = load_mono(speech_wav, start=clip_start, dur=clip_dur)
    mu, _ = load_mono(music_wav, start=music_start, dur=min(clip_dur, 30))
    if len(mu) == 0:
        mu, _ = load_mono(music_wav, dur=30)
    # speech level from its louder half (pauses would drag the average down)
    if len(sp):
        fr = sp[: len(sp) // 1102 * 1102].reshape(-1, 1102)
        e = np.sqrt((fr ** 2).mean(axis=1))
        sp_db = 20 * np.log10(np.sqrt(np.mean(np.sort(e)[len(e) // 2:] ** 2)) + 1e-9) if len(e) else -30
    else:
        sp_db = -20.0
    mu_db = rms_db(mu)
    vol = max(0.0, min(float(volume), 1.0))
    if vol <= 0:
        return 0.0
    rel_db = 20 * np.log10(vol)
    gain_db = (sp_db - mu_db) + rel_db
    return float(10 ** (min(gain_db, 12) / 20))
