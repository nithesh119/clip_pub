#!/usr/bin/env python3
"""CLI: python shorts.py <url-or-file> --num-clips 3 --min 15 --max 60 --out ./output"""
import argparse
import json
import sys

from shorts_creator.utils import safe_console

safe_console()   # emoji / Hindi titles must never crash a cp1252 Windows console

# Early workflow steps (gate, drive names/artifact) run BEFORE `pip install` on GitHub runners:
# dispatch them first, using only the standard library (no numpy / pipeline import).
if len(sys.argv) > 1 and sys.argv[1] in ("gate", "drive"):
    _cmd = sys.argv[1]
    _drive_action = (sys.argv[2] if len(sys.argv) > 2 else "run").lower() if _cmd == "drive" else ""
    if _cmd == "gate" or _drive_action in ("names", "artifact"):
        if _cmd == "gate":
            from shorts_creator.shared_state import main as _early_main
            sys.exit(_early_main(sys.argv[2:]))
        from shorts_creator.daily_drive import main as _early_main
        try:
            sys.exit(_early_main(sys.argv[2:]))
        except Exception as _e:  # noqa: BLE001 - never fail the job because of the artifact copy
            print(f"drive {_drive_action}: skipped ({type(_e).__name__}: {_e})", file=sys.stderr)
            if _drive_action == "artifact":
                _out = __import__("os").environ.get("GITHUB_OUTPUT")
                if _out:
                    with open(_out, "a", encoding="utf-8") as _fh:
                        _fh.write("upload=false\n")
            sys.exit(0)

from shorts_creator.settings import startup  # noqa: E402
startup(log=lambda m: print(m, file=sys.stderr))  # keys.txt -> .env (masked messages), then load .env

# pipeline (numpy, OpenCV, ...) is imported lazily inside main(), after the early commands above.


def num_clips_arg(v: str) -> int:
    """'all' / '0' -> 0 (every good moment), else a positive int."""
    if str(v).strip().lower() in ("all", "0", "unlimited"):
        return 0
    n = int(v)
    if n < 0:
        raise argparse.ArgumentTypeError("--num-clips must be >= 0 or 'all'")
    return n


def facecam_arg(v: str):
    from shorts_creator.stream import parse_facecam
    try:
        return parse_facecam(v)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def count_arg(v: str):
    """'all' / blank -> None (every short), else an int >= 0."""
    if str(v).strip().lower() in ("", "all"):
        return None
    n = int(v)
    if n < 0:
        raise argparse.ArgumentTypeError("count must be >= 0 or 'all'")
    return n


def volume_arg(v: str) -> float:
    """0.12 or 12 or 12% -> 0.12"""
    s = str(v).strip().rstrip("%")
    f = float(s)
    if f > 1 or str(v).strip().endswith("%"):
        f /= 100.0
    if not 0 <= f <= 1:
        raise argparse.ArgumentTypeError("volume must be 0-1 (or 0-100%)")
    return f


def timecode_arg(v: str):
    from shorts_creator.utils import parse_timecode
    try:
        return parse_timecode(v)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


Options = run_pipeline = effectsmod = None   # filled by _load_heavy(); placeholders so tests can patch them


def _load_heavy():
    """Import the numpy/cv2 pipeline lazily and expose it on this module (tests monkeypatch shorts.run_pipeline)."""
    global Options, run_pipeline, effectsmod
    from shorts_creator import pipeline as pipemod
    from shorts_creator import effects as _effects
    if Options is None:
        Options = pipemod.Options
    if run_pipeline is None:          # keep a patched replacement (tests)
        run_pipeline = pipemod.run_pipeline
    if effectsmod is None:
        effectsmod = _effects


def main():
    _load_heavy()
    if len(sys.argv) > 1 and sys.argv[1] in ("upload", "youtube", "postiz", "autopilot", "drive", "gate"):
        cmd = sys.argv[1]
        if cmd == "postiz":
            from shorts_creator.postizcli import cmd_status, cmd_channels
            sub = (sys.argv[2] if len(sys.argv) > 2 else "status").lower()
            if sub in ("status", "channels", "channel"):
                sys.exit(cmd_status() if sub == "status" else cmd_channels())
            print("Usage: python shorts.py postiz status|channels")
            sys.exit(2)
        if cmd == "gate":
            from shorts_creator.shared_state import main as gate_main
            sys.exit(gate_main(sys.argv[2:]))
        if cmd == "drive":
            from shorts_creator.daily_drive import main as drive_main
            sys.exit(drive_main(sys.argv[2:]))
        if cmd == "autopilot":
            from shorts_creator.autopilot import main as ap_main
            sys.exit(ap_main(sys.argv[2:]))
        if cmd == "upload":
            from shorts_creator.postizcli import upload_main
            sys.exit(upload_main(sys.argv[2:]))
        from shorts_creator.ytcli import main as yt_main
        sys.exit(yt_main(sys.argv[2:]))
    ap = argparse.ArgumentParser(description="Turn a long video into viral-style vertical shorts with captions.")
    ap.add_argument("source", nargs="?", help="Video URL (YouTube, Vimeo, X, ... anything yt-dlp supports) or local file path")
    ap.add_argument("--batch", metavar="FILE", help="text file: one link per line, optionally 'URL 00:10:00-00:40:00'; "
                    "processed one after another")
    ap.add_argument("--preset", metavar="NAME", help="use a preset saved in the web UI (presets.json); flags you "
                    "type still win")
    ap.add_argument("--list-presets", action="store_true", help="show saved presets and exit")
    ap.add_argument("--num-clips", "-n", type=num_clips_arg, default=3,
                    help="how many shorts; 0 or 'all' = every good moment (see --min-score, --max-clips)")
    ap.add_argument("--min-score", type=float, default=0.40,
                    help="all mode: minimum quality 0-1 (LLM rating/10, or normalised heuristic)")
    ap.add_argument("--max-clips", type=int, default=50, help="all mode: safety cap")
    ap.add_argument("--min", dest="min_len", type=float, default=15, help="min clip length (s)")
    ap.add_argument("--max", dest="max_len", type=float, default=60, help="max clip length (s)")
    ap.add_argument("--out", "-o", default="./output")
    ap.add_argument("--crop", choices=["auto", "stream", "speaker", "face", "center", "blur"], default="auto",
                    help="auto = stream layout if a facecam overlay is found, else speaker tracking if 2+ faces, "
                         "else face/center; stream = facecam on top + gameplay below; speaker = follow whoever "
                         "talks; face = follow the biggest face; center = center crop; blur = full frame on blurred bg")
    ap.add_argument("--facecam", type=facecam_arg, default=None, metavar="X,Y,W,H",
                    help="facecam rectangle in source pixels (forces the stream layout), e.g. 0,458,390,242")
    ap.add_argument("--hook", dest="hook", action="store_true", default=True, help="show hook title banner (default)")
    ap.add_argument("--no-hook", dest="hook", action="store_false", help="disable the hook title banner")
    ap.add_argument("--hook-duration", type=float, default=3.0, help="seconds the hook title stays on screen")
    ap.add_argument("--hook-color", choices=["red", "yellow", "blue", "black"], default="red")
    ap.add_argument("--model", default="small", help="faster-whisper model: tiny/base/small/medium/large-v3")
    ap.add_argument("--language", default=None, help="force language code, e.g. en, hi, ta")
    ap.add_argument("--no-karaoke", action="store_true", help="plain phrase captions without word highlight")
    ap.add_argument("--words-per-line", type=int, default=3)
    ap.add_argument("--no-llm", action="store_true", help="ignore API keys, heuristics only")
    ap.add_argument("--cookies", help="cookies.txt for yt-dlp (if YouTube asks to sign in)")
    g = ap.add_argument_group("background music")
    g.add_argument("--music", metavar="FILE_OR_URL", help="audio file (mp3/wav/m4a...) or a YouTube/other link (audio only). "
                   "Use royalty-free or licensed music")
    g.add_argument("--music-volume", type=volume_arg, default=0.12,
                   help="music level relative to the speech, 0-1 or %% (default 0.12 = light, about -18 dB)")
    g.add_argument("--music-count", type=count_arg, default=None, metavar="N|all", help="how many shorts get music (default all)")
    g.add_argument("--music-pick", choices=["top", "random"], default="top", help="which shorts get music: best-scoring or random")
    g = ap.add_argument_group("watermark")
    g.add_argument("--watermark", metavar="TEXT", help="text watermark on every short")
    g.add_argument("--watermark-opacity", type=float, default=0.25)
    g.add_argument("--watermark-position", default="bottom-right",
                   choices=["bottom-right", "bottom-left", "top-right", "top-left", "center", "diagonal"],
                   help="'diagonal' = tiled across the frame")
    g.add_argument("--watermark-size", default="medium", help="small | medium | large | font size in px")
    g = ap.add_argument_group("video effects (opt-in)")
    g.add_argument("--effects", action="store_true", help="enable automatic effects (Ken Burns, punch-ins, flash, grade)")
    g.add_argument("--effects-count", type=count_arg, default=None, metavar="N|all", help="how many shorts get effects (default all)")
    g.add_argument("--effects-pick", choices=["top", "random"], default="top")
    ap.add_argument("--start", type=timecode_arg, default=None, metavar="TIME",
                    help="only use the video from this time (HH:MM:SS, MM:SS or seconds)")
    ap.add_argument("--end", type=timecode_arg, default=None, metavar="TIME",
                    help="only use the video up to this time (HH:MM:SS, MM:SS or seconds)")
    ap.add_argument("--no-metadata", action="store_true", help="don't write short_XX.json (YouTube title/description/hashtags)")
    g = ap.add_argument_group("captions")
    g.add_argument("--caption-style", choices=["classic", "mrbeast", "hormozi", "karaoke"], default="classic")
    g.add_argument("--caption-font", choices=["", "poppins", "poppins black"], default="",
                   help="default: the style's font (Malayalam/Hindi always use the bundled Noto fonts)")
    g.add_argument("--caption-color", choices=["", "yellow", "green", "red", "cyan", "pink", "orange", "white"], default="",
                   help="highlight colour")
    g.add_argument("--caption-position", choices=["", "bottom", "lower", "middle"], default="")
    g.add_argument("--emoji", action="store_true", help="auto emoji above key words")
    g.add_argument("--caption-mode", choices=["original", "translate"], default="original",
                   help="translate = English speech -> Malayalam/Hindi captions (needs an AI key)")
    g.add_argument("--caption-lang", choices=["", "ml", "hi"], default="",
                   help="original: force Whisper to Malayalam/Hindi; translate: target language")
    g.add_argument("--cut", dest="cut_strength", choices=["off", "light", "medium", "aggressive"], default="off",
                   help="cut silences and filler words (um, uh, ...); captions stay in sync")
    g = ap.add_argument_group("more effects")
    g.add_argument("--effects-list", default="", metavar="A,B,...",
                   help="with --effects: which effects (ken_burns,punch_in,flash,grade,glitch,rgb_split,zoom_pulse,shake,"
                        "vignette,grain,letterbox,blur_in,light_leak,bw_punch). Empty = random mix of 2-3 per short")
    g.add_argument("--broll", action="store_true", help="auto B-roll + keyword zoom (off by default; works without keys "
                   "via Openverse)")
    g.add_argument("--broll-count", type=int, default=2, help="B-roll cutaways per short (1-4)")
    g.add_argument("--no-broll-credit", dest="broll_credit", action="store_false", default=True,
                   help="don't add B-roll credits to the YouTube description (the credits file is always written)")
    g.add_argument("--retention", action="store_true", help="progress bar + 'Follow for Part 2' end card")
    g.add_argument("--retention-count", type=count_arg, default=None, metavar="N|all",
                   help="how many random shorts get it (default all)")
    g.add_argument("--no-cover", dest="cover", action="store_false", default=True, help="don't make short_NN_cover.jpg")
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--x264-preset", dest="x264_preset", default="veryfast", help="x264 speed preset")
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--preset")
    pre.add_argument("--list-presets", action="store_true")
    pa, _ = pre.parse_known_args()
    from shorts_creator import presets as presetsmod
    if pa.list_presets:
        names = presetsmod.list_presets()
        print("\n".join(names) if names else f"No presets yet ({presetsmod.path()}). Save one in the web UI.")
        return
    if pa.preset:
        try:
            ap.set_defaults(**presetsmod.cli_defaults(presetsmod.get(pa.preset)))
        except KeyError:
            ap.error(f"No preset called '{pa.preset}'. Saved presets: {', '.join(presetsmod.list_presets()) or 'none'}")
        print(f"Using preset '{pa.preset}'", file=sys.stderr)
    a = ap.parse_args()
    if not a.source and not a.batch:
        ap.error("give a video link/file, or --batch FILE")
    try:
        from shorts_creator.utils import check_range
        check_range(a.start, a.end, None, min_len=1)
    except ValueError as e:
        ap.error(str(e))
    opt = Options(num_clips=a.num_clips, min_len=a.min_len, max_len=a.max_len, out=a.out, crop=a.crop, hook=a.hook, hook_duration=a.hook_duration, hook_color=a.hook_color,
                  whisper_model=a.model, language=a.language, karaoke=not a.no_karaoke,
                  words_per_line=a.words_per_line, use_llm=not a.no_llm, cookies=a.cookies,
                  crf=a.crf, preset=a.x264_preset, facecam=a.facecam, min_score=a.min_score,
                  max_clips=a.max_clips, music=a.music, music_volume=a.music_volume, music_count=a.music_count,
                  music_pick=a.music_pick, watermark=a.watermark, watermark_opacity=a.watermark_opacity,
                  watermark_position=a.watermark_position, watermark_size=a.watermark_size, effects=a.effects,
                  effects_count=a.effects_count, effects_pick=a.effects_pick, start=a.start, end=a.end,
                  metadata=not a.no_metadata,
                  caption_style=a.caption_style, caption_font=a.caption_font, caption_color=a.caption_color,
                  caption_position="" if a.caption_position == "bottom" else a.caption_position, emoji=a.emoji,
                  caption_mode=a.caption_mode, caption_lang=a.caption_lang, cut_strength=a.cut_strength,
                  effects_list=tuple(effectsmod.parse_list(a.effects_list)), broll=a.broll,
                  broll_count=max(1, min(a.broll_count, 4)), broll_credit_in_description=a.broll_credit,
                  retention=a.retention, retention_count=a.retention_count, cover=a.cover)
    jobs = [(a.source, opt)] if a.source else []
    if a.batch:
        from dataclasses import replace
        from shorts_creator import batch as batchmod
        try:
            items, errs = batchmod.parse(open(a.batch, encoding="utf-8-sig").read())
        except OSError as e:
            ap.error(f"can't read {a.batch}: {e}")
        for e in errs:
            print(f"batch: {e}", file=sys.stderr)
        jobs += [(it["url"], replace(opt, start=it["start"] if it["start"] is not None else opt.start,
                                     end=it["end"] if it["end"] is not None else opt.end)) for it in items]
    failed = 0
    for k, (src, o) in enumerate(jobs, 1):
        if len(jobs) > 1:
            print(f"\n=== [{k}/{len(jobs)}] {src}", file=sys.stderr, flush=True)
        try:
            res = run_pipeline(src, o, log=lambda m: print(m, file=sys.stderr, flush=True))
        except KeyboardInterrupt:
            sys.exit(130)
        except Exception as e:
            if "-v" in sys.argv or "--debug" in sys.argv:
                raise
            print(f"\nERROR: {e}", file=sys.stderr)
            failed += 1
            continue
        for c in res["clips"]:
            v = f", virality {c['virality']}" if c.get("virality") is not None else ""
            print(f"{c['file']}  [{c['clip_start']:.1f}-{c['clip_end']:.1f}s, score {c['score']:.3f}{v}]  {c['title']}")
        print(json.dumps({"out_dir": res["out_dir"], "scorer": res["scorer"]}, ensure_ascii=False))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
