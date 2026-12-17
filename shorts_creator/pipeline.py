"""End-to-end pipeline: source -> transcript -> scored clips -> rendered 9:16 shorts."""
from __future__ import annotations

import hashlib
import os
import random
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from . import crop as cropmod
from . import llm, scoring
from . import metadata as metamod
from . import speaker as speakermod
from . import stream as streammod
from . import broll as brollmod
from . import cover as covermod
from . import cuts as cutsmod
from . import effects as fxmod
from . import emojis as emojimod
from . import retention as retentionmod
from . import translate as translatemod
from . import virality as viralmod
from . import music as musicmod
from . import watermark as wmmod
from .hook import BANNER_Y, heuristic_hook, render_banner
from .download import extract_url, fetch
from .subtitles import POSITIONS as POS_MARGIN
from .subtitles import build_ass
from .transcribe import extract_audio, transcribe
from .utils import (FONTS_DIR, WIN_RESERVED, detect_letterbox, ffprobe, filter_path, require_bin, run,
                    run_ffmpeg_progress,
                    TimeRangeError, check_range, fmt_timecode, read_json, write_json, write_text)


@dataclass
class Options:
    num_clips: int = 3          # 0 = all good moments (see min_score / max_clips)
    min_len: float = 15
    max_len: float = 60
    out: str = "./output"
    crop: str = "auto"          # auto | stream | speaker | face | center | blur
    facecam: tuple | None = None  # manual facecam rect (x, y, w, h) in source pixels -> stream layout
    min_score: float = 0.40     # all-moments mode: minimum 0-1 quality
    max_clips: int = 50         # all-moments mode: safety cap
    # background music
    music: str | None = None    # file path or link (audio only)
    music_volume: float = 0.12  # 0-1 relative to the speech level (0.12 = light, ~-18 dB)
    music_count: int | None = None   # how many shorts get music; None = all
    music_pick: str = "top"     # top (best-scoring clips) | random
    # watermark (all shorts)
    watermark: str | None = None
    watermark_opacity: float = 0.25
    watermark_position: str = "bottom-right"
    watermark_size: str = "medium"
    # video effects (opt-in)
    effects: bool = False
    effects_count: int | None = None  # None = all
    effects_pick: str = "top"
    cache_dir: str | None = None     # shared download/audio/transcript cache (default <out>/_work)
    hook: bool = True           # on-screen hook title banner
    hook_duration: float = 3.0
    hook_color: str = "red"
    whisper_model: str = "small"
    language: str | None = None
    karaoke: bool = True
    words_per_line: int = 3
    use_llm: bool = True
    start: float | None = None  # optional time range (seconds): only cut shorts from inside it
    end: float | None = None
    metadata: bool = True       # write short_XX.json (YouTube title, description, hashtags)
    # captions
    caption_style: str = "classic"   # classic | mrbeast | hormozi | karaoke
    caption_font: str = ""           # "" = style default (Poppins); Malayalam/Hindi use Noto automatically
    caption_color: str = ""          # highlight colour: yellow green red cyan pink orange white
    caption_position: str = ""       # bottom (default) | lower | middle
    emoji: bool = False              # auto emoji above key words
    caption_mode: str = "original"   # original | translate
    caption_lang: str = ""           # "" auto | ml | hi  (original: force Whisper language; translate: target)
    cut_strength: str = "off"        # off | light | medium | aggressive  (silence + filler cutting)
    effects_list: tuple = ()         # manual effects; empty + effects=True -> random 2-3 per clip
    broll: bool = False              # auto B-roll + keyword zoom (OFF by default)
    broll_count: int = 2
    broll_credit_in_description: bool = True
    retention: bool = False          # progress bar + 'Follow for Part 2' end card
    retention_count: int | None = None   # how many (random) shorts get it; None = all
    cover: bool = True               # short_NN_cover.jpg
    cookies: str | None = None
    crf: int = 20
    preset: str = "veryfast"


def slugify(s: str, n=40):
    """ASCII folder name, safe on every OS. Non-Latin titles (Hindi...) get a stable hash suffix."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()[:n].strip("-")
    if len(slug) < 4:
        slug = (slug + "-" if slug else "video-") + hashlib.sha1(s.encode("utf-8")).hexdigest()[:8]
    if slug.split("-")[0] in WIN_RESERVED and slug == slug.split("-")[0]:
        slug = "_" + slug
    return slug


def subtitle_filter(ass_path: Path, fonts_dir: Path, cwd: Path) -> str:
    """ass=... filter with paths relative to the ffmpeg working dir (forward slashes, no drive colon).
    Absolute Windows paths like C:\\Users\\... break filtergraph parsing, so we never embed them raw."""
    return f"ass={filter_path(ass_path, cwd)}:fontsdir={filter_path(fonts_dir, cwd)}"

STREAM_CAPTION_MARGIN = 1000   # captions just below the facecam/gameplay split (y ~ 800-910)
STREAM_BANNER_Y = 40           # hook banner at the very top in the stream layout


def _content(info):
    return (info["content_top"], info["content_h"]) if info.get("content_h") else None


def choose_framing(src, info, start, end, mode, wav, log, facecam=None):
    """Resolve the crop mode to (mode, keys).
    auto: stream if a facecam overlay is found, else speaker if 2+ faces, face if 1, else a
    detail-aware centre crop (avoids flat/empty areas)."""
    w, h = info["width"], info["height"]
    content = _content(info)
    if facecam or mode in ("auto", "stream"):
        try:
            lay = streammod.layout(str(src), start, end, w, h, content=content, facecam=facecam,
                                   video_cam=info.get("video_facecam"), log=log)
        except Exception as e:
            log(f"  facecam detection failed ({e})")
            lay = None
        if lay:
            log(f"  stream layout: facecam {lay['rect']} ({lay['source']}), gameplay crop x={lay['game'][0]}")
            return "stream", lay
        if mode == "stream":
            log("  no facecam overlay found; falling back to auto framing")
            mode = "auto"
    if mode in ("center", "blur"):
        return mode, None
    if mode in ("auto", "speaker"):
        try:
            r = speakermod.analyze(str(src), start, end, w, h, wav_path=wav, content_h=info.get("content_h"))
        except Exception as e:
            log(f"  speaker analysis failed ({e})")
            r = None
        if r and (r["n_faces"] >= 2 or mode == "speaker"):
            log(f"  active-speaker crop: {r['n_faces']}+ faces, {len(r['keys'])} shot(s), "
                f"switches at {[t for t, _ in r['timeline']]}s")
            return "speaker", r["keys"]
        if r is None and mode == "speaker":
            log("  no faces for speaker tracking; using center crop")
            return "center", None
    try:
        keys = cropmod.face_track(str(src), start, end, w, h, content_h=info.get("content_h"))
    except Exception as e:
        log(f"  face tracking failed ({e})")
        keys = None
    if keys:
        log(f"  single-face crop with {len(keys)} shot(s)")
        return "face", keys
    try:
        cw, _ = cropmod.crop_size(w, content[1] if content else h)
        frames = streammod._sample(str(src), start, end, w, h, max_frames=24)
        x = streammod.best_detail_x(frames, w, h, cw, content=content)
    except Exception:
        x = None
    log(f"  no stable face found; using a detail-aware crop (x={x})")
    return "center", x


def pick_indices(n_clips: int, count, how="top", seed=0):
    """Which clip indices (0-based, clips are sorted best-first) get a feature.
    count None/'all' or >= n_clips -> all; top -> the first `count`; random -> a seeded sample."""
    if n_clips <= 0:
        return set()
    if count is None or str(count).strip().lower() in ("", "all") or int(count) >= n_clips:
        return set(range(n_clips))
    k = max(0, int(count))
    if how == "random":
        return set(random.Random(seed).sample(range(n_clips), k))
    return set(range(k))


def _is_dark(src, start, end, w, h):
    try:
        fr = streammod._sample(str(src), start, end, w, h, max_frames=5)
        return bool(fr) and float(sum(f.mean() for f in fr) / len(fr)) < 70
    except Exception:
        return False


FADE_D = 0.02   # every short starts and ends with a 0.02 s video fade + matching audio fade


def fades_video(dur: float) -> str:
    return f"fade=t=in:st=0:d={FADE_D},fade=t=out:st={max(dur - FADE_D, 0):.3f}:d={FADE_D}"


def fades_audio(dur: float) -> str:
    return f"afade=t=in:st=0:d={FADE_D},afade=t=out:st={max(dur - FADE_D, 0):.3f}:d={FADE_D}"


def _emoji_png(emoji: str, path: Path) -> Path:
    from PIL import Image
    img = wmmod.text_image(emoji, 120)
    if img.width < 4:
        raise ValueError("no emoji font")
    if img.height != 170:   # colour-emoji fonts are bitmap: normalise to ~170 px so it reads on a phone
        img = img.resize((max(1, round(img.width * 170 / img.height)), 170), Image.LANCZOS)
    pad = Image.new("RGBA", (img.width + 20, img.height + 20), (0, 0, 0, 0))
    pad.alpha_composite(img, (10, 10))
    pad.save(path)
    return path


def render_clip(src: Path, info: dict, c, words, out_mp4: Path, opt: Options, log=print, wav=None,
                hook_text: str = "", music=None, effects=False, retention=False, seed: int = 0, progress=None,
                stall_after: float = 180.0):
    """music: None or dict(wav, start, title). effects: False | True (manual list or random mix) | list.
    retention: add the progress bar + 'Follow for Part 2' end card to this clip.
    progress(fraction, note=None): how far this clip's render is (from ffmpeg's own progress output)."""
    def cp(f, note=None):
        if progress:
            progress(f, note)
    pad_start, pad_end = 0.15, 0.4
    lo, hi = info.get("range") or (0, info["duration"])     # never pad outside the chosen time range
    start = max(c.start - pad_start, lo, 0)
    end = min(c.end + pad_end, hi, info["duration"])
    orig_start, orig_end = start, end
    extra = {"music": None, "effects": None, "watermark": None}
    # ---- silence / filler cutting: build a shorter source segment first, then render it like a clip
    r_src, r_info, r_words, r_wav = src, info, words, wav
    if opt.cut_strength and opt.cut_strength != "off":
        keep = cutsmod.plan(words, start, end, opt.cut_strength)
        removed = cutsmod.removed_seconds(keep, start, end)
        if removed >= 0.25 and len(keep) >= 1:
            seg = out_mp4.with_name(out_mp4.stem + ".cut.mp4")
            cutsmod.render_segment(src, keep, seg, has_audio=info.get("has_audio", True))
            r_src = seg
            new_dur = sum(b_ - a_ for a_, b_ in keep)
            r_info = {**info, "duration": new_dur}
            r_info.pop("range", None)
            r_words = cutsmod.remap_words(words, keep)
            if wav and info.get("has_audio", True):
                r_wav = out_mp4.with_name(out_mp4.stem + ".cut.wav")
                extract_audio(seg, r_wav, duration=new_dur)
            start, end = 0.0, new_dur
            extra["cuts"] = {"strength": opt.cut_strength, "removed_sec": round(removed, 2), "parts": len(keep)}
            log(f"  cut {removed:.1f}s of pauses/fillers ({opt.cut_strength}, {len(keep)} parts)")
    src, info, words, wav = r_src, r_info, r_words, r_wav
    dur = end - start
    ass_path = out_mp4.with_suffix(".ass")
    cp(0.0, "finding the framing")
    mode, keys = choose_framing(src, info, start, end, opt.crop, wav, log, facecam=opt.facecam)
    cp(0.0, "preparing")
    style = {"margin_v": STREAM_CAPTION_MARGIN} if mode == "stream" else None
    cap_words = words
    if opt.caption_mode == "translate" and opt.caption_lang in ("ml", "hi"):
        clip_words = [w for w in words if w["end"] > start and w["start"] < end]
        tw = translatemod.translate_words(clip_words, opt.caption_lang, log=log)
        if tw:
            cap_words = tw
            extra["captions_translated"] = opt.caption_lang
    write_text(ass_path, build_ass(cap_words, start, end, style=style, karaoke=opt.karaoke, max_words=opt.words_per_line,
                                   preset=opt.caption_style, font=opt.caption_font or None,
                                   color=opt.caption_color or None, position=opt.caption_position or None))
    extra["caption_style"] = opt.caption_style
    content = _content(info)
    if mode == "stream":
        graph = streammod.build_filter(keys)
    elif mode == "center":
        graph = cropmod.build_filter("center", info["width"], info["height"], None, content, center_x=keys)
    else:
        graph = cropmod.build_filter("face" if mode == "speaker" else mode, info["width"], info["height"], keys, content)
    graph += "[base];"
    inputs = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(Path(src).resolve())]
    n_in = [1]

    def add_input(args):
        inputs.extend(args)
        n_in[0] += 1
        return n_in[0] - 1

    last = "base"
    rel_words = [{**w, "start": w["start"] - start, "end": w["end"] - start} for w in words
                 if w["end"] > start and w["start"] < end]
    if effects:
        chosen = (effects if isinstance(effects, (list, tuple)) else
                  (list(opt.effects_list) if opt.effects_list else fxmod.random_mix(seed)))
        chosen, dropped = fxmod.cap_heavy(chosen, seed)
        if dropped:
            log(f"  effects: max {fxmod.MAX_HEAVY} heavy effects per short; skipped "
                f"{', '.join(fxmod.LABELS[e] for e in dropped)} on this one (keeps rendering fast)")
        p = fxmod.plan(start, end, words, wav, dark=_is_dark(src, start, end, info["width"], info["height"]),
                       chosen=chosen)
        vig = None
        kind = fxmod.needs_vignette(p)
        if kind:
            vpng = fxmod.vignette_png(out_mp4.with_name(out_mp4.stem + ".vig.png"), strong=(kind == "strong"))
            vidx = add_input(["-loop", "1", "-framerate", "30", "-t", f"{dur:.3f}", "-i", str(vpng.resolve())])
            graph += f"[{vidx}:v]format=yuva420p[vig];"
            vig = "vig"
        if dropped:
            p["skipped_heavy"] = dropped
        graph += f"[{last}]{fxmod.build_filter(p, dur, vig=vig)}[fx];"
        last = "fx"
        extra["effects"] = p
        log(f"  effects: {fxmod.describe(p)}")
    # ---- B-roll + keyword zoom (only when enabled)
    if opt.broll:
        items = brollmod.plan(rel_words, dur, max_n=max(1, int(opt.broll_count or 2)), use_ai=opt.use_llm, log=log,
                              seed=seed)
        if items:
            if not (extra.get("effects") or {}).get("punch_ins") and not (extra.get("effects") or {}).get("pulses"):
                zt = [it["t"] + it["dur"] + 0.1 for it in items if it["t"] + it["dur"] + 0.7 < dur]
                emph = [w["start"] for w in rel_words if fxmod.EMPHASIS.search(w["word"])][:2]
                zt = sorted(set(round(t, 2) for t in zt + emph if 0.5 < t < dur - 0.6))[:4]
                if zt:
                    graph += f"[{last}]{fxmod.zoom_filter(zt, dur)}[kz];"
                    last = "kz"
            first = n_in[0]
            for it in items:
                add_input(brollmod.inputs_for([it]))
            g, last = brollmod.overlay_graph(items, first, last)
            graph += g
            cred = brollmod.write_credits(items, out_mp4.with_name(out_mp4.stem + "_credits.txt"))
            extra["broll"] = [{k: it.get(k) for k in ("kw", "t", "dur", "type", "source", "page", "user", "license")}
                              for it in items]
            extra["broll_credits"] = [brollmod.credit_line(it) for it in items]
            extra["credits_file"] = str(cred) if cred else None
            log(f"  B-roll: {', '.join(it['kw'] + ' (' + it['source'] + ')' for it in items)}")
    # ---- emoji above key words
    if opt.emoji:
        ems = emojimod.pick(rel_words, dur)
        y_emoji = (STREAM_CAPTION_MARGIN if mode == "stream" else 1920 - (POS_MARGIN.get(opt.caption_position, 560))) - 330
        placed = []
        for k, em in enumerate(ems):
            try:
                png = _emoji_png(em["emoji"], out_mp4.with_name(f"{out_mp4.stem}.emoji{k}.png"))
            except Exception:
                continue
            idx = add_input(["-loop", "1", "-framerate", "30", "-t", f"{dur:.3f}", "-i", str(png.resolve())])
            t0, t1 = em["t"], em["end"]
            graph += (f"[{idx}:v]format=rgba,scale=w='iw*min(1,0.4+(t-{t0:.2f})/0.12*0.6)':h=-1:eval=frame[em{k}];"
                      f"[{last}][em{k}]overlay=x='(W-w)/2':y='{y_emoji}-h/2':eval=frame:enable='between(t,{t0:.2f},{t1:.2f})'[emo{k}];")
            last = f"emo{k}"
            placed.append(em)
        extra["emojis"] = placed
    if opt.hook and hook_text:
        png, _ = render_banner(hook_text, out_mp4.with_suffix(".hook.png"), opt.hook_color)
        hd = max(min(opt.hook_duration, dur), 0.8)
        idx = add_input(["-loop", "1", "-t", f"{hd:.2f}", "-i", str(Path(png).resolve())])
        y = (STREAM_BANNER_Y if mode == "stream" else BANNER_Y) - 20
        graph += (f"[{idx}:v]format=rgba,fade=t=in:st=0:d=0.25:alpha=1,fade=t=out:st={hd - 0.35:.2f}:d=0.35:alpha=1[hk];"
                  f"[{last}][hk]overlay=x=0:y='{y}-70*max(0,1-t/0.25)':eval=frame:eof_action=pass[hooked];")
        last = "hooked"
    if opt.watermark and opt.watermark.strip():
        wm_png = wmmod.render(opt.watermark.strip(), out_mp4.with_suffix(".wm.png"), opt.watermark_opacity,
                              opt.watermark_position, opt.watermark_size, layout="stream" if mode == "stream" else "normal")
        idx = add_input(["-loop", "1", "-t", f"{dur:.3f}", "-i", str(Path(wm_png).resolve())])
        graph += f"[{idx}:v]format=rgba[wm];[{last}][wm]overlay=0:0:eof_action=pass:format=auto[wmk];"
        last = "wmk"
        extra["watermark"] = {"text": opt.watermark.strip(), "opacity": opt.watermark_opacity,
                              "position": opt.watermark_position, "size": opt.watermark_size}
    workdir = out_mp4.parent.resolve()
    graph += f"[{last}]{subtitle_filter(ass_path, FONTS_DIR, workdir)}[subs];"
    last = "subs"
    if retention:
        graph += retentionmod.progress_graph(last, dur)
        last = "pbar"
        ec = retentionmod.render_end_card(out_mp4.with_suffix(".end.png"))
        idx = add_input(["-loop", "1", "-framerate", "30", "-t", f"{dur:.3f}", "-i", str(Path(ec).resolve())])
        graph += retentionmod.end_card_graph(idx, last, dur, y=(1500 if mode != "stream" else 1600))
        last = "endc"
        extra["retention"] = {"progress_bar": True, "end_card": retentionmod.END_CARD_TEXT}
    graph += f"[{last}]{fades_video(dur)}[v]"
    has_a = info.get("has_audio", True)
    amap = []
    if music:
        gain = musicmod.gain_for(wav, start, dur, music["wav"], music["start"], opt.music_volume) if wav else opt.music_volume
        midx = add_input(["-ss", f"{music['start']:.3f}", "-stream_loop", "-1", "-i", str(Path(music["wav"]).resolve())])
        graph += ";" + musicmod.audio_filter(midx, 0, dur, gain, has_speech_audio=has_a)
        graph += f";[aout]{fades_audio(dur)}[afin]"
        amap = ["-map", "[afin]"]
        extra["music"] = {"track": music.get("title", ""), "start": round(music["start"], 2),
                          "volume": opt.music_volume, "gain_db": round(20 * np.log10(gain + 1e-9), 1)}
        log(f"  music: '{music.get('title', '')}' from {music['start']:.0f}s, volume {opt.music_volume:.0%}, ducked under speech")
    elif has_a:
        graph += f";[0:a]{fades_audio(dur)}[afin]"
        amap = ["-map", "[afin]"]
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", graph,
           "-map", "[v]", *amap, "-t", f"{dur:.3f}",
           "-c:v", "libx264", "-preset", opt.preset, "-crf", str(opt.crf), "-pix_fmt", "yuv420p",
           "-r", "30", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart", str(out_mp4.resolve())]
    stalled = {}

    def on_stall(sec):
        stalled["sec"] = sec
        log(f"  ffmpeg has made no progress for {sec} s on {out_mp4.name} (still waiting; Cancel stops it)")
        cp(stalled.get("f", 0.0), f"ffmpeg not advancing for {sec} s")

    def on_prog(f):
        stalled["f"] = f
        cp(f)
    # filter paths are relative to workdir; progress comes from ffmpeg itself (out_time / clip length)
    run_ffmpeg_progress(cmd, dur, on_progress=on_prog, stall_after=stall_after, on_stall=on_stall, cwd=str(workdir))
    for tmpf in list(out_mp4.parent.glob(out_mp4.stem + ".cut.*")) + list(out_mp4.parent.glob(out_mp4.stem + ".emoji*.png")) + list(out_mp4.parent.glob(out_mp4.stem + ".end.png")) + list(out_mp4.parent.glob(out_mp4.stem + ".vig.png")):
        try:
            tmpf.unlink()
        except OSError:
            pass
    return orig_start, orig_end, mode, (keys if mode == "stream" else None), extra


def source_key(source: str) -> str:
    """Cache folder name. Links: hash of the URL. Local files: size + hash of the first and last 4 MB, so the
    same video uploaded twice (or picked by path) reuses the extracted audio and transcript; fast even at 5 GB+."""
    p = Path(source)
    if not re.match(r"^https?://", source, re.I) and p.is_file():
        size = p.stat().st_size
        h = hashlib.sha1(f"file:{size}:".encode())
        with open(p, "rb") as f:
            h.update(f.read(4 << 20))
            if size > 8 << 20:
                f.seek(-(4 << 20), os.SEEK_END)
                h.update(f.read())
        return "f_" + h.hexdigest()[:12]
    return hashlib.sha1(source.encode()).hexdigest()[:12]


def _tc_slug(sec: float) -> str:
    return fmt_timecode(sec).replace(":", ".")


def shift_transcript(tr: dict, offset: float) -> dict:
    """Times of a transcript made from a cut-out range -> times in the full video."""
    return {**tr, "segments": [{**x, "start": x["start"] + offset, "end": x["end"] + offset} for x in tr.get("segments", [])],
            "words": [{**w, "start": w["start"] + offset, "end": w["end"] + offset} for w in tr.get("words", [])]}


def clip_transcript(tr: dict, start: float, end: float) -> dict:
    """Keep only words / segments fully inside [start, end] (full-video times)."""
    return {**tr, "range": [start, end],
            "segments": [x for x in tr.get("segments", []) if x["end"] > start and x["start"] < end],
            "words": [w for w in tr.get("words", []) if w["start"] >= start - 0.01 and w["end"] <= end + 0.01]}


def cut_wav(wav: Path, dst: Path, start: float, end: float):
    """Sample-accurate cut of the 16 kHz audio for transcribing just the chosen range."""
    tmpf = dst.with_name(dst.stem + ".part.wav")
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(wav),
         "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(tmpf)])
    os.replace(tmpf, dst)
    return dst


def source_details(source: str, title: str, work_dir: Path) -> dict:
    """{title, url, channel} for the credit line. Links: from yt-dlp (source_info.json); files: title only."""
    d = {"title": title, "url": source if re.match(r"^https?://", source, re.I) else "", "channel": ""}
    try:
        p = Path(work_dir) / "source_info.json"
        if d["url"] and p.is_file():
            got = read_json(p)
            d.update({k: v for k, v in got.items() if v and k in ("title", "url", "channel", "channel_url",
                                                                   "id", "license")})
    except (OSError, ValueError):
        pass
    if d.get("url") and not d.get("id"):
        from .ccsearch import video_id_from_url
        d["id"] = video_id_from_url(d["url"])
    import os as _os
    if _os.environ.get("SHORTS_SOURCE_VIDEO_ID") and not d.get("id"):
        d["id"] = _os.environ["SHORTS_SOURCE_VIDEO_ID"]
    if _os.environ.get("SHORTS_SOURCE_LICENSE"):
        d["license"] = _os.environ["SHORTS_SOURCE_LICENSE"]
    return d


def run_pipeline(source: str, opt: Options, progress=None, log=print) -> dict:
    """progress(stage:str, fraction:float) is called as work advances."""
    def prog(stage, f, detail=None):
        if progress:
            if detail is None:
                progress(stage, f)
            else:
                progress(stage, f, detail)

    require_bin("ffmpeg")
    if opt.caption_mode != "translate" and opt.caption_lang in ("ml", "hi") and not opt.language:
        opt = replace(opt, language=opt.caption_lang)     # native-script Malayalam / Hindi transcription
    if opt.caption_mode == "translate" and opt.caption_lang in ("ml", "hi") and not llm.available_providers():
        log(translatemod.NO_KEY)
    t0 = time.time()
    llm.new_run()   # providers that failed in a previous web job get another chance (cooldowns still apply)
    out_root = Path(opt.out).expanduser().resolve()
    source = extract_url(source)
    if not re.match(r"^https?://", source, re.I) and Path(source).expanduser().exists():
        source = str(Path(source).expanduser().resolve())  # stable cache key for local files
    cache_root = Path(opt.cache_dir).expanduser().resolve() if opt.cache_dir else out_root / "_work"
    tmp = cache_root / source_key(source)
    tmp.mkdir(parents=True, exist_ok=True)

    prog("download", 0.0)
    log(f"Fetching {source}")
    shown = {"step": -1}

    def dl_progress(f, detail):
        prog("download", f, detail)
        if not progress and int(f * 10) > shown["step"]:     # CLI: one line per 10%
            shown["step"] = int(f * 10)
            log(f"  {detail}")
    src, title = fetch(source, tmp, cookies=opt.cookies, log=log, progress=dl_progress)
    info = ffprobe(src)
    try:
        lb = detect_letterbox(src, info["duration"])
    except Exception:
        lb = None
    if lb:
        info["content_top"], info["content_h"] = lb
        log(f"Letterbox detected: using picture area y={lb[0]}..{lb[0] + lb[1]} (black bars removed)")
    if not info["has_video"]:
        raise RuntimeError("Source has no video stream")
    log(f"Source: {title} ({info['duration']:.0f}s, {info['width']}x{info['height']})")
    rng = None
    if opt.start is not None or opt.end is not None:
        rng = check_range(opt.start, opt.end, info["duration"])
        if rng[0] <= 0.05 and rng[1] >= info["duration"] - 0.05:
            rng = None                      # the range is the whole video
        else:
            info["range"] = rng
            log(f"Time range: {fmt_timecode(rng[0])} to {fmt_timecode(rng[1])} "
                f"({(rng[1] - rng[0]) / 60:.1f} min); shorts are only cut from inside it")
    if opt.crop in ("auto", "stream") and not opt.facecam:
        try:
            fr = streammod.sample_video(str(src), info["duration"], info["width"], info["height"])
            vc = streammod.detect_facecam(str(src), 0, 0, info["width"], info["height"], frames=fr)
        except Exception as e:
            vc = None
            log(f"Facecam scan failed ({e})")
        if vc:
            info["video_facecam"] = vc
            log(f"Facecam overlay found at {vc['rect']} (x,y,w,h) -> stream layout")
    music_track = None
    if opt.music:
        mw, mt = musicmod.prepare(opt.music, cache_root, cookies=opt.cookies, log=log)
        sc, mdur = musicmod.analyze(mw)
        music_track = {"wav": mw, "title": mt, "score": sc, "duration": mdur}
        log(f"Music: '{mt}' ({mdur:.0f}s); best section starts at {int(np.argmax(sc))}s")
    job_dir = out_root / (slugify(title) + (f"_{_tc_slug(rng[0])}-{_tc_slug(rng[1])}" if rng else ""))
    job_dir.mkdir(parents=True, exist_ok=True)
    for old in [f for pat in ("short_*.mp4", "short_*.ass", "short_*.png", "short_*.jpg", "short_*.json", "short_*_credits.txt") for f in job_dir.glob(pat)]:
        old.unlink()  # don't mix clips from a previous run

    wav = tmp / "audio.wav"
    tcache = tmp / f"transcript_{opt.whisper_model}{'_' + opt.language if opt.language else ''}.json"
    if not tcache.exists():
        prog("audio", 0.02)
        if not (wav.exists() and wav.with_suffix(".done").exists()):
            log(f"Extracting audio (16 kHz mono) from {info['duration'] / 60:.0f} min of video ...")
        t1 = time.time()
        extract_audio(src, wav, duration=info["duration"], progress=lambda f: prog("audio", 0.02 + 0.03 * f))
        if time.time() - t1 > 2:
            log(f"  audio ready in {time.time() - t1:.0f}s")
        log(f"Transcribing with faster-whisper '{opt.whisper_model}' (CPU, runs on this PC) ...")
    else:
        extract_audio(src, wav, duration=info["duration"])     # instant when cached
        log("Transcript found in cache (same video as an earlier run)")
    prog("transcribe", 0.05)
    if rng is None:
        tr = transcribe(wav, opt.whisper_model, opt.language, cache=tcache,
                        progress=lambda f: prog("transcribe", 0.05 + 0.55 * f), log=log)
    elif tcache.exists():                   # whole video already transcribed earlier: just take the range
        tr = clip_transcript(read_json(tcache), *rng)
    else:                                   # transcribe only the range (fast), times shifted back to the full video
        rkey = f"{int(rng[0] * 1000)}-{int(rng[1] * 1000)}"
        rwav = tmp / f"audio_r{rkey}.wav"
        if not rwav.exists():
            cut_wav(wav, rwav, rng[0], rng[1])
        rcache = tmp / f"transcript_{opt.whisper_model}{'_' + opt.language if opt.language else ''}_r{rkey}.json"
        tr = transcribe(rwav, opt.whisper_model, opt.language, cache=rcache,
                        progress=lambda f: prog("transcribe", 0.05 + 0.55 * f), log=log)
        tr = clip_transcript(shift_transcript(tr, rng[0]), *rng)
    words = tr["words"]
    if len(words) < 10:
        raise RuntimeError("Not enough speech found in the video to make shorts"
                           + (" (inside the chosen time range)" if rng else ""))
    write_json(job_dir / "transcript.json", tr)

    prog("score", 0.62)
    sents = scoring.build_sentences(words)
    max_len = min(opt.max_len, (rng[1] - rng[0]) if rng else info["duration"])
    min_len = min(opt.min_len, max_len)
    cands = scoring.generate_candidates(sents, min_len, max_len)
    if not cands:  # e.g. unpunctuated speech: fall back to word-snapped fixed windows
        target = (min_len + max_len) / 2
        for i, s in enumerate(sents):
            ws = [w for w in words if s.start <= w["start"] and w["end"] <= s.start + target]
            if ws and ws[-1]["end"] - s.start >= min_len:
                cands.append(scoring.Candidate(s.start, ws[-1]["end"], " ".join(w["word"] for w in ws), i, i))
    if not cands:
        raise RuntimeError(f"Speech too short for a {min_len:.0f}s clip; try a lower --min")
    scoring.score_candidates(cands, sents, words, str(wav), min_len, max_len)
    log(f"{len(sents)} sentences, {len(cands)} candidate windows")
    scorer = "heuristic"
    if opt.num_clips <= 0:  # all good moments
        cap = max(1, int(opt.max_clips))
        pool = scoring.top_unique(cands, min(max(cap * 2, 20), 90))
        scoring.normalise_quality(pool)
        if opt.use_llm and llm.pick_provider():
            n_rate = int(os.environ.get("LLM_MAX_RATED", 60))
            rated = pool[:n_rate]
            log(f"Rating {len(rated)} windows with the LLM in batches of 10 (free-tier friendly)")
            used = llm.rerank(rated, title, log=log, batch_size=10, text_chars=900)
            if used:
                scorer = f"llm({used})+heuristic"
                # unrated windows: heuristic quality, scaled to sit below an equally good LLM-rated one
                for c in pool[n_rate:]:
                    c.score = 0.9 * c.quality
        if scorer == "heuristic":
            for c in pool:
                c.score = c.quality
        chosen = scoring.select_all(pool, opt.min_score, cap)
        log(f"All-moments mode: {len(chosen)} clip(s) with quality >= {opt.min_score:.2f} (cap {cap})")
    else:
        pool = cands
        if opt.use_llm and llm.pick_provider():
            short = scoring.top_unique(cands, max(12, opt.num_clips * 4))
            used = llm.rerank(short, title, log=log)
            if used:
                scorer, pool = f"llm({used})+heuristic", short
                log(f"Re-ranked shortlist with {used}")
        chosen = scoring.select(pool, opt.num_clips)
        if len(chosen) < opt.num_clips and pool is not cands:
            extra = scoring.select([c for c in cands if c not in chosen], opt.num_clips)
            for c in extra:
                if len(chosen) < opt.num_clips and all(c.end <= o.start or c.start >= o.end for o in chosen):
                    chosen.append(c)
        chosen.sort(key=lambda c: -c.score)

    # most-viral highlight selection: Most-replayed heatmap + AI/heuristic score + audio bursts +
    # scene density, minus intro/outro/sponsor and mid-sentence penalties; then re-pick without overlaps
    try:
        from . import highlights as hl
        meta_src = hl.source_meta(tmp)
        vid_id = meta_src.get("id") or ""
        if not vid_id:
            m_id = re.search(r"(?:v=|/shorts/|youtu\.be/)([\w-]{11})", str(source))
            vid_id = m_id.group(1) if m_id else ""
        segs = hl.sponsorblock(vid_id) if vid_id else []
        hl.rescore(cands, sents, heatmap=meta_src.get("heatmap"), wav=str(wav), video=str(src),
                   duration=info["duration"], chapters=meta_src.get("chapters"), segments=segs, log=log)
        n_want = len(chosen)
        if opt.num_clips <= 0:
            for c in cands:
                c.quality = None
            scoring.normalise_quality(cands)
            chosen = scoring.select_all(cands, opt.min_score, max(1, int(opt.max_clips)))
        else:
            chosen = scoring.select(cands, opt.num_clips)
            if len(chosen) < n_want:
                for c in scoring.select([c for c in cands if c not in chosen], n_want):
                    if len(chosen) < n_want and all(c.end <= o.start or c.start >= o.end for o in chosen):
                        chosen.append(c)
    except Exception as e:  # noqa: BLE001 - never fail a render because a signal is missing
        log(f"Highlight re-ranking skipped ({type(e).__name__})")

    # virality score 0-100 + reason; best first (short_01 = the strongest)
    for c in chosen:
        c.virality, c.virality_reason = viralmod.score(c)
    chosen.sort(key=lambda c: -c.virality)
    # which clips get music / effects (counts relative to the clips actually produced)
    seed = int(hashlib.sha1(source.encode()).hexdigest()[:8], 16)
    ret_set = pick_indices(len(chosen), opt.retention_count, "random", seed + 2) if opt.retention else set()
    if opt.retention:
        log(f"Progress bar + end card on {len(ret_set)} of {len(chosen)} shorts (random): "
            + ", ".join(f"short_{i + 1:02d}" for i in sorted(ret_set)))
    music_set = pick_indices(len(chosen), opt.music_count, opt.music_pick, seed) if music_track else set()
    fx_set = pick_indices(len(chosen), opt.effects_count, opt.effects_pick, seed + 1) if opt.effects else set()
    music_starts = {}
    if music_set:
        order = sorted(music_set)
        starts = musicmod.pick_starts(music_track["score"], music_track["duration"],
                                      [min(chosen[i].end + 0.4, info["duration"]) - max(chosen[i].start - 0.15, 0) for i in order])
        music_starts = dict(zip(order, starts))
        log(f"Music on {len(music_set)} of {len(chosen)} shorts ({opt.music_pick}); effects on {len(fx_set)}")
    elif fx_set:
        log(f"Effects on {len(fx_set)} of {len(chosen)} shorts ({opt.effects_pick})")

    results = []
    n_clips = max(len(chosen), 1)
    for i, c in enumerate(chosen, 1):
        cli_step = {"q": 0}

        def clip_prog(f, note=None, i=i, cli_step=cli_step):
            # each short gets an equal slice of 65%..98%; the text says which short and how far it is
            prog("render", 0.65 + 0.33 * (i - 1 + f) / n_clips,
                 f"short {i}/{len(chosen)} · " + (note if note else f"{f * 100:.0f}%"))
            if not progress and int(f * 4) > cli_step["q"] and f < 1:      # CLI: a line at 25/50/75%
                cli_step["q"] = int(f * 4)
                log(f"  rendering short {i}/{len(chosen)}: {int(f * 4) * 25}%")
        clip_prog(0.0, "starting")
        name = f"short_{i:02d}"
        out_mp4 = job_dir / f"{name}.mp4"
        log(f"Rendering {name}: {c.start:.1f}-{c.end:.1f}s ({c.duration:.0f}s) score={c.score:.3f}")
        hook_text = c.title or heuristic_hook(c, sents)
        if opt.hook:
            log(f"  hook title: {hook_text!r}")
        m = None
        if (i - 1) in music_set:
            m = {"wav": music_track["wav"], "start": music_starts[i - 1], "title": music_track["title"]}
        s, e, mode, lay, extra = render_clip(src, info, c, words, out_mp4, opt, log=log, wav=wav,
                                             hook_text=hook_text, music=m, effects=(i - 1) in fx_set,
                                             retention=(i - 1) in ret_set, seed=seed + 7919 * i,
                                             progress=clip_prog)
        d = c.to_dict()
        d.update(extra)
        d["virality"], d["virality_reason"] = c.virality, c.virality_reason
        d["retention"] = (i - 1) in ret_set
        if opt.cover:
            try:
                cj = job_dir / f"{name}_cover.jpg"
                d["cover"] = {**covermod.make_cover(src, s, e, info["width"], info["height"], hook_text, cj,
                                                    content=_content(info)), "file": str(cj)}
            except Exception as ex:   # a cover must never cost a rendered short
                log(f"  cover failed: {type(ex).__name__}")
        if lay:
            d["facecam"] = list(lay["rect"])
        d.update({"file": str(out_mp4), "name": name, "clip_start": s, "clip_end": e, "framing": mode,
                  "title": hook_text, "hook": hook_text if opt.hook else ""})
        results.append(d)

    src_meta = source_details(source, title, tmp)
    if opt.metadata and results:
        prog("render", 0.99)
        try:
            metas = metamod.generate(results, src_meta, use_llm=opt.use_llm, log=log)
            for d, m in zip(results, metas):
                m["virality"], m["virality_reason"] = d.get("virality"), d.get("virality_reason")
                if src_meta.get("id"):
                    m["source_video_id"] = src_meta.get("id")
                    m["source_title"] = src_meta.get("title") or title
                    m["source_channel"] = src_meta.get("channel") or ""
                    m["source_url"] = src_meta.get("url") or ""
                    m["source_license"] = src_meta.get("license") or m.get("source_license") or ""
                    m["source_channel_id"] = src_meta.get("channel_id") or ""
                    m["description"] = metamod.ensure_attribution(m.get("description") or "", {**src_meta, **m})
                if d.get("broll_credits") and opt.broll_credit_in_description:
                    m["description"] = (m["description"] + "\n\nB-roll credits:\n" + "\n".join(d["broll_credits"]))[:4500]
                d["meta"] = metamod.save(d["file"], m)
            by = sorted({m.get("generated_by") or "heuristic" for m in metas})
            log(f"YouTube title, description & hashtags written for {len(metas)} short(s) ({', '.join(by)})")
        except Exception as e:   # never lose rendered shorts over metadata
            log(f"Could not write titles/descriptions: {type(e).__name__}: {e}")

    summary = {"source": source, "title": title, "scorer": scorer, "duration": info["duration"],
               "source_info": src_meta, "range": list(rng) if rng else None,
               "out_dir": str(job_dir), "clips": results, "elapsed_sec": round(time.time() - t0, 1)}
    write_json(job_dir / "clips.json", summary, indent=2)
    prog("done", 1.0)
    log(f"Done in {summary['elapsed_sec']}s -> {job_dir}")
    return summary
