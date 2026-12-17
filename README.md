# Shorts Clip Creator

Paste a video link → get vertical **1080×1920 shorts** of the most engaging moments, with:
- **burned-in karaoke-style captions** (bold, outlined, 2-4 words per line, current word highlighted in yellow)
- an **on-screen hook title** for the first ~3 s (bold text on a rounded colored banner that fades and slides in, then fades out)
- **active-speaker framing** for podcasts and interviews: the 9:16 crop cuts to whoever is talking

> **Works 100% on your PC. AI is optional.** Clip picking, hook titles, music best-part detection, video
> effects, captions, framing and transcription all run locally (faster-whisper + ffmpeg + numpy + OpenCV), with
> no account, no internet (except to download a link) and no API key. A free LLM key only adds a second opinion
> for ranking and titles; if every provider is missing, out of quota or offline, the app notices instantly and
> carries on with the local path. See [Local-first](#local-first-what-runs-without-ai).

```
URL / file ─► yt-dlp ─► ffmpeg (16 kHz wav) ─► faster-whisper (word timestamps)
          ─► sentences ─► candidate windows (15-60 s, sentence-aligned)
          ─► local heuristic score (+ optional LLM re-rank: Groq / Cerebras / OpenRouter / Mistral / GitHub / Gemini …)
          ─► 9:16 framing (active speaker / face / center / blur) ─► hook banner + ASS captions
          ─► ffmpeg/libx264 ─► short_XX.mp4
```

## Setup (local)

Requires Python 3.10+ and `ffmpeg` built with libass (the Debian/Ubuntu `ffmpeg` package is).

```bash
cd shorts-creator
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## CLI

```bash
python shorts.py "https://www.youtube.com/watch?v=VIDEO_ID" --num-clips 3 --min 15 --max 60 --out ./output
python shorts.py ./my_podcast.mp4 -n 5 --crop blur          # local files work too
python shorts.py "https://youtu.be/Cz3AaDWQ_Fs" -n all          # every good moment (stream layout auto-detected)
python shorts.py ./stream.mp4 --crop stream --facecam 0,458,390,242   # manual facecam rectangle
# 10 shorts: 3 get background music, 3 get effects, all get a watermark
python shorts.py ./talk.mp4 -n 10 --music ./music.mp3 --music-volume 0.12 --music-count 3 \
       --effects --effects-count 3 --watermark "@mychannel"
```

| flag | default | |
|---|---|---|
| `--num-clips/-n` | 3 | number of shorts. `0` or `all` = **every good moment** (see below) |
| `--min-score` | 0.40 | `all` mode: minimum quality 0-1 a moment needs |
| `--max-clips` | 50 | `all` mode: safety cap |
| `--min` / `--max` | 15 / 60 | clip length bounds (seconds) |
| `--out/-o` | `./output` | output root; clips go to `output/<video-title>/short_01.mp4 …` |
| `--crop` | `auto` | `auto` = `stream` when a facecam overlay is found, else `speaker` when 2+ faces are on screen, else `face`, else a detail-aware `center`. `stream` = facecam on top, gameplay below. `speaker` = follow whoever is talking. `face` = follow the biggest face. `center`. `blur` = whole frame over a blurred background (good for slides and wide shots) |
| `--facecam X,Y,W,H` | auto | facecam rectangle in source pixels; forces the stream layout (use it if detection misses) |
| `--music FILE_OR_URL` | | background music: an audio file or a YouTube/other link (audio only). **Use royalty-free or licensed music** |
| `--music-volume` | 0.12 | music level relative to the speech (0-1, or `12%`). 0.12 ≈ 18 dB under the voice |
| `--music-count` | all | how many shorts get music (`3` = the 3 best-scoring shorts) |
| `--music-pick` | `top` | `top` (best-scoring shorts) or `random` |
| `--watermark TEXT` | | low-opacity text watermark on every short (emoji / Hindi OK) |
| `--watermark-opacity` | 0.25 | 0-1 |
| `--watermark-position` | `bottom-right` | `bottom-left`, `top-right`, `top-left`, `center`, `diagonal` (tiled) |
| `--watermark-size` | `medium` | `small`, `medium`, `large` or a font size in px |
| `--effects` | off | **opt-in** automatic video effects (see below) |
| `--effects-count` | all | how many shorts get effects (best-scoring first) |
| `--effects-pick` | `top` | `top` or `random` |
| `--hook` / `--no-hook` | on | hook title banner at the top of the first seconds (AI title, or the catchiest opening sentence without an LLM) |
| `--hook-duration` | 3.0 | seconds the banner stays on screen |
| `--hook-color` | `red` | banner color: `red`, `yellow`, `blue`, `black` |
| `--model` | `small` | faster-whisper size: `tiny`, `base`, `small`, `medium`, `large-v3` |
| `--language` | auto | force e.g. `en`, `hi`, `ta` |
| `--no-karaoke` | | plain phrase captions without the word highlight |
| `--words-per-line` | 3 | caption chunk size |
| `--no-llm` | | ignore API keys and use the local heuristics only |
| `--cookies` | | `cookies.txt` for yt-dlp when YouTube asks to "confirm you're not a bot" |

Each run writes `clips.json` (times, scores, feature breakdown, LLM title & reason), `transcript.json`, the `.ass` subtitle file per clip, and the mp4s. Downloads, extracted audio and transcripts are cached in `output/_work/` (shared by the CLI and every web job), so re-running on the same video only re-scores and re-renders. Local files are recognised by content (size + first/last 4 MB), so the same video uploaded again or picked by path reuses the cache.

## Web UI

```bash
uvicorn webapp:app --host 0.0.0.0 --port 8000
# open http://localhost:8000  (on the same PC)
# from your phone on the same Wi-Fi: http://<PC-IP>:8000  (Windows: run `ipconfig`, use the IPv4 address)
```

The page is mobile-friendly. On a phone you can paste a link (shared text like "Check this out https://youtu.be/…" works too) or pick a video from the gallery with upload progress. Clips play inline and have a Download button. Errors appear as a short message with "What to try" steps; the raw log is under "Technical details". For safety, from phones and other devices the link box only accepts http(s) links; on the PC running the app you can also paste a file path (see *Big videos*). `SHORTS_ALLOW_LOCAL=1` allows file paths from every device (only on a trusted network). *Number of shorts* has an **All good moments** option, and *Framing* has **Stream (facecam + gameplay)**. *More options* has *Min quality* for All mode and an optional manual *Facecam x,y,w,h*.

Paste a link (or upload a file), choose the options, watch the progress bar and log, then preview and download each clip in the browser. Jobs run one at a time because the work is CPU-bound: a job that has to wait says so (*Waiting for job … to finish (transcribing 42%)*) and every job has a **Cancel** button. A job only starts when you press **Create shorts** (pasting a link, clicking elsewhere or pressing Enter never starts one). Cancel works at every stage: a waiting job is removed from the queue at once; a running one has its download (yt-dlp) or ffmpeg process tree killed, partial files deleted, and the next job in the queue starts straight away. While downloading you see live progress (*Downloading video 42% · 120/~280 MB · 3.1 MB/s · 50 s left*); if no data arrives for 90 s the attempt is stopped and retried (change with `YTDLP_STALL_SEC`). The log starts the moment the job is created, and any upload or job error is shown on the page. Web results go to `output/web/<job-id>/`.

### Big videos (2-5 GB+, 1-3 hours)

- **File on this PC (no upload)**: when you open the page on the computer running the app (`http://localhost:8000`), a *File on this PC* box appears. Paste a path such as `D:\Videos\stream.mp4` (quotes are fine) or click **Browse** to pick it. The server reads the file where it is, with no copy, so this is the fastest option for big files. You can also paste a path into the link box. For safety this only works for requests from that PC; phones and other Wi-Fi devices get *"File paths only work on the computer running Shorts Creator"* and must upload. The music field has the same option.
- **Uploads** (phones, other devices) are sent in 16 MB pieces that are written straight to `output/_uploads/` (no temp copy in `%TEMP%`, no full read into memory; the server stays under ~100 MB RAM during a 2.5 GB upload). The page shows real percent, MB/s and time left. If the Wi-Fi drops, each piece is retried with backoff and the upload continues where it stopped; choosing the same file again also resumes it, or skips the upload if it already finished. Before starting, the server checks there is enough free disk space and says so if not. Limits: `MAX_UPLOAD_GB` (default 50). Uploads older than `UPLOAD_KEEP_HOURS` (default 48) are deleted at startup.
- **Long videos**: only the audio is extracted (16 kHz mono WAV, with progress), then transcribed in ~10-minute chunks cut at quiet moments. Memory stays flat (~40 MB of audio at a time, whatever the length), progress is shown by audio time (*transcribed 40:00 / 2:31:00*), and every chunk is cached, so an interrupted 3-hour run resumes at the last finished chunk. `WHISPER_CHUNK_S` changes the chunk length. For 1-3 h videos the `base` or `tiny` model is much faster on CPU than `small`.

## More creator tools (captions, cutting, presets, B-roll, Find videos…)

Everything below runs on your PC with **no key**. An AI key only improves keywords, titles and
translations. Most options are under **Captions, language & cutting** and **Music, watermark & effects**.

1. **Caption styles + emoji**: Classic, **MrBeast** (big pop-in words), **Hormozi** (bounce + highlight),
   **Karaoke** (word fill). You can pick the font, highlight colour and position, and tick **Auto emoji**
   to put an emoji above key words (money 💰, fire 🔥, love ❤️ …). CLI: `--caption-style hormozi
   --caption-color yellow --emoji`.
2. **Cut silences & fillers**: Off / Light / Medium / Aggressive removes long pauses and "um/uh/like".
   Captions stay in sync. CLI: `--cut medium`.
3. **Malayalam & Hindi captions**: *Original* makes Whisper write what's spoken in Malayalam or Hindi
   script. *Translate* turns English speech into Malayalam or Hindi captions (this one needs an AI key).
   The Noto fonts are bundled. CLI: `--caption-lang ml` / `--caption-mode translate --caption-lang hi`.
4. **Batch queue**: under **Batch**, paste many links (one per line, optionally `00:10:00-00:40:00`).
   Each becomes its own job, run one after another, with progress shown in the job list.
   CLI: `--batch links.txt`.
5. **Virality score 0–100** with a short reason (strong hook, high emotion …) on every short and in
   `clips.json`.
6. **Cover image**: `short_NN_cover.jpg`, the best face frame with the hook text, ready for a thumbnail.
   On by default; CLI `--no-cover` turns it off.
7. **Saved presets**: the **Preset** dropdown at the top: **Save as…**, Rename, Delete. Presets are kept
   in `presets.json` and survive updates. CLI: `--preset "My style"`, `--list-presets`.
8. **0.02 s fade in/out** on every short, always on, so there's no click or flash at the cut.
9. **Effects picker**: with Effects ticked, choose from 14 effects (Ken Burns, punch-in, flash, grade,
   glitch, RGB split, zoom pulse, shake, vignette, grain, letterbox, blur-in, light leak, B&W punch).
   If none are ticked, each short gets a random tasteful mix of 2–3. CLI: `--effects --effects-list glitch,shake`.
   Heavy effects (Glitch, RGB split, Film grain, Blur-in, Shake, Light leak) are capped at 2 per short even when
   you tick more (the log says which were skipped); everything else you tick is applied. While rendering, the
   job shows *Rendering short 1/3 · 42%* from ffmpeg's own progress; it only warns when ffmpeg truly stops
   advancing for 3 minutes, and Cancel stops the render (ffmpeg is killed) at any point.
10. **Auto B-roll + keyword zoom** (off by default; tick it before Create): 1–3 short stock cutaways
    when a visual word is spoken. Sources are tried in this order:
    **Openverse** (keyless, always, the default; only licences that allow commercial use and changes)
    → **Pixabay** (`PIXABAY_API_KEY`, optional) → **Pexels** (`PEXELS_API_KEY`, optional).
    Pixabay and Pexels are only asked when Openverse has nothing for a word or is busy.
    Results are cached for 24 h, and media is downloaded rather than hotlinked. Credits go to
    `short_NN_credits.txt` and, unless you untick it, into the YouTube description. CLI: `--broll --broll-count 2`.
11. **Retention**: a progress bar plus a "Follow for Part 2 👉" end card on N random shorts.
    CLI: `--retention --retention-count 3`.
12. **🔎 Find videos tab**:
    - a curated list of channels that have publicly allowed clipping (`channels.default.json`). Add or
      remove your own; they're saved in `channels.json`.
    - each channel's latest and most-viewed videos.
    - a **Creative Commons search**.
    - **Watch mode**, which checks the ticked channels every N hours. *Review* (the default) lists new
      uploads. *Auto-clip* (opt-in) makes shorts with a preset and adds them to the YouTube queue.

    Tick videos and press **Proceed** to make shorts from them. ⚠️ The list is only a starting point:
    always verify permission yourself and credit the creator.

## Only part of the video (Start / End time)

In the web UI, fill **Start time** and/or **End time** under the video box (works for links, uploads and
"File on this PC"). Accepted: `HH:MM:SS`, `MM:SS` or plain seconds, e.g. `1:05:30`, `12:40`, `95`.
Blank = whole video (same as before). Only Start = from there to the end; only End = from the beginning.
CLI: `py shorts.py "https://youtu.be/..." --start 12:00 --end 45:30`.

Shorts are only found and cut inside that range. Clip times in the results and `clips.json` are times in the
full video, and subtitles stay in sync. Only the chosen part is transcribed, so it's much faster on long
streams. Links are still downloaded in full once (cached), because downloading only a section with
yt-dlp is unreliable on YouTube. Picking another range of the same video later reuses that download.

## Post & schedule on YouTube

Every short gets an automatic **title** (100 characters max), **description** (summary + credit line
`Clip from <channel> – full video: <link>`) and **5-10 hashtags** (always `#shorts`). They are saved
next to the video as `short_01.json` etc. A free AI key (keys.txt) writes better ones; without a key
they are made from the transcript on your PC. In the web UI, under **📺 Post to YouTube**, you can
edit them, use **Regenerate**, and press **Save**. Posting always uses the saved text.

- **Post now**: uploads right away as Public, Unlisted or Private.
- **Schedule**: pick a date and time. Times use this PC's time zone (India: IST); set `YT_TIMEZONE=...`
  in `.env` to change it. The video is uploaded as private and YouTube makes it public at that time.
- **Schedule selected in bulk**: tick shorts from any job, then set posts per day (e.g. 3), times of day
  (`09:00, 14:00, 19:00`), a start date and how many days. Slots are assigned automatically.
- **Upload queue**: everything goes through a saved queue (`youtube_queue.json`). Each item shows
  waiting / uploading / scheduled for … / posted (with link) / failed (with reason), with Cancel and Retry
  buttons. Keep `start.bat` running: it uploads in the background, continues after a restart, retries
  network errors, and stops for the day when YouTube says the quota is used up. If the app was off and a
  scheduled time already passed, the short is moved to the same time on the next free day, and the
  queue says so.
- **Daily limit**: the free API quota (10,000 units/day) allows **about 6 uploads per day**. The counter
  resets at **midnight Pacific time** (1:30 PM IST, or 12:30 PM IST in US summer time). The default cap
  is `YT_DAILY_UPLOADS=6` in `.env`. Scheduling 42 shorts is fine: they are queued and uploaded 6 a day,
  each with its own publish time. Raise the cap only after Google gives you more quota.
- CLI: `py shorts.py youtube connect`, then
  `py shorts.py upload output\my-video --per-day 3 --times 09:00,14:00,19:00 --start-date 2026-12-01 --days 14`
  (or `--at "2026-12-01 18:00"`, `--privacy unlisted`, `--queue-only`; see the queue with `py shorts.py youtube queue`).

### One-time Google setup (about 10 minutes, free)

1. Open <https://console.cloud.google.com/> with the Google account that owns your YouTube channel.
   Top bar → project picker → **New project** → name it `Shorts Creator` → **Create**, then select it.
2. **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.
3. **APIs & Services → OAuth consent screen** (in the new console: **Google Auth Platform**) → **Get started**:
   app name `Shorts Creator`, your Gmail as support email → Audience **External** → your email as contact →
   **Create**. Leave it in **Testing**. Under **Audience → Test users** press **Add users** and add **your
   own Gmail** (the one with the channel).
4. **APIs & Services → Credentials → Create credentials → OAuth client ID** → Application type
   **Desktop app** → name `Shorts Creator` → **Create** → **Download JSON**.
5. Rename the downloaded file to `client_secret.json` (any `client_secret*.json` name also works) and put it
   in the app folder next to `keys.txt`, `setup.bat` and `start.bat`.
6. Run `setup.bat` once (it installs the Google libraries), then `start.bat`. On the **PC** open
   <http://localhost:8000> → **Connect YouTube** → pick your account → "Google hasn't verified this app" →
   **Continue** (it's your own app) → allow access. The page then shows "Connected: <your channel>".
   On the phone you can edit, post and schedule, but connecting has to be done on the PC.

Notes:
- The sign-in is saved in `youtube_token.json` in the app folder. It is never shown or logged, and it is
  not in the update zip, so updates keep you connected. **Disconnect** deletes it. Never share
  `client_secret.json` or `youtube_token.json`.
- **Unverified projects:** Google may lock videos uploaded by an unverified API project to **private**
  (you will see the video as private in YouTube Studio). Fix: in Studio, switch it to public yourself, or
  request an audit / verification for your project ("YouTube API Services – Audit and Quota Extension
  Form"). Test-mode sign-ins can also expire after 7 days: just press Connect again.
- **More uploads per day:** request a quota increase with the same form:
  <https://support.google.com/youtube/contact/yt_api_form>. Use one project only. Using several
  projects to get around the limit breaks YouTube's API terms.
- **Reused content:** only post clips you have the right to use (clipping programs, Creative Commons,
  written permission). Add value (hook title, captions, your edits), and keep the credit line in the
  description. Channels that only re-upload other people's clips are usually not monetized.
- Anyone on your Wi-Fi who opens the app can post to your connected channel. Only run it on a trusted
  network.

## Docker

```bash
docker build -t shorts-creator .
docker run --rm -p 8000:8000 -v "$PWD/output:/app/output" --env-file .env shorts-creator
# CLI inside the container:
docker run --rm -v "$PWD/output:/app/output" --env-file .env shorts-creator \
  python shorts.py "https://youtu.be/VIDEO_ID" -n 3 --out /app/output
```

## How the "viral moment" scoring works

1. **Sentences**: words are grouped into sentences on `. ! ?` or pauses longer than 1 s, so clips always start and end on a sentence boundary instead of mid-word.
2. **Candidates**: every run of consecutive sentences whose length is between `--min` and `--max`.
3. **Heuristic score** (weights in `shorts_creator/scoring.py → WEIGHTS`):
   - **hook** (+0.24): does the first sentence open with a question, "imagine…", "here's why…", "the secret is…", "nobody/never/most people…", a personal story, a number, a "mistake/myth/actually" contrarian line?
   - **power words** (+0.14): emotional or high-stakes vocabulary (money, fail, secret, love, fear, impossible, …)
   - **questions and exclamations** (+0.08), **numbers and stats** (+0.07), **direct "you" address** (+0.07)
   - **audio energy** (+0.12) and **dynamics** (+0.05): RMS loudness of the window compared with the whole video's voiced median
   - **speech pace** (+0.07) compared with the speaker's median words per second
   - **ends on a full stop** (+0.05), **length close to ~35-45 s** (+0.08)
   - penalties: **filler words** (−0.10), **starts on "and/but/so/because"** (−0.12, usually means missing context)
4. **LLM re-rank (optional)**: the top non-overlapping candidates go to an LLM in batches, which rates each 0-10 for hook, standalone context, payoff and shareability, and returns a catchy title and a reason. Final score = 0.7 × LLM + 0.3 × heuristic. Any API error, timeout or missing key falls back to the next provider, then to heuristics only.
5. **Selection**: greedy pick of the best non-overlapping windows, skipping **repeats** (a window whose content words are ≥70% the same as an already picked clip, e.g. replays, a repeated intro or a looped segment).

## Local-first: what runs without AI

The app is designed to give good results on PC resources alone. Every feature has a local path, and the LLM is only an optional extra:

| Feature | Local method (always available) | What an LLM adds |
|---|---|---|
| Transcription & captions | faster-whisper on your CPU | nothing (never uses AI services) |
| Clip selection | sentence-aligned windows scored on hooks, power words, questions, numbers, "you" address, voice loudness and dynamics, pace, clean endings and length; fillers and context-less starts penalised; repeats skipped | a second opinion on standalone context and payoff |
| Hook titles | the **punchiest short phrase** of the clip (see *Hook title*) | a rewritten, catchier title |
| Music best part | numpy loudness + onset + repetition (chorus) analysis | nothing |
| Effects choice | audio peaks + emphatic words, spacing rules | nothing |
| Framing | YuNet faces, lip/voice sync, facecam detection | nothing |

With no key, or `--no-llm`, `clips.json` records `"scorer": "heuristic"`. When keys exist but every provider fails (no internet, quota, bad key), each provider is tried once, fails fast (connection errors are instant; `LLM_TIMEOUT` caps slow ones) and is skipped for the rest of the run, so a run never stalls on AI. Tested end to end with all keys unset and with every network call refused: same clips, no errors, no waiting.

### Free LLM keys (optional but recommended)

**Easiest way (Windows): a key file.** Copy `keys.example.txt` to **`keys.txt`** in the same folder as `setup.bat` and `start.bat`, paste your key after `GROQ_API_KEY=` (and/or `GEMINI_API_KEY=`), and run `setup.bat` or `start.bat`. It prints a masked confirmation such as `Groq key loaded (gsk_...abcd) from keys.txt`.
- The keys are merged into `.env`: it is created if missing, existing key lines are updated in place, and all other lines are kept. They are used every time: `start.bat`, the CLI and the web app all load `.env` at startup and re-merge `keys.txt` whenever it changed. A key in `keys.txt` wins over an old one in the Windows environment.
- `api_keys.txt`, `keys.env` (and `keys.txt.txt`, which Notepad creates when extensions are hidden) work too. Lines may be `NAME=value`, `NAME: value`, `export NAME=value` or just the bare key: `gsk_…` → Groq, `csk-…` → Cerebras, `sk-or-…` → OpenRouter, `github_pat_…`/`ghp_…` → GitHub Models, `AIza…` → Gemini, `xai-…` → xAI, `sk-…` → OpenAI. Mistral keys have no prefix, so write `MISTRAL_API_KEY=…`.
- **The update zip never contains `.env` or `keys.txt`**, so extracting a new version over your folder keeps your keys. Full keys are never printed: the console, logs and web UI only show the first and last 4 characters. Don't share these files.
- Optional **web Settings panel** (⚙️ at the bottom of the page) shows which keys are set (masked), can test a key with one tiny request (lists models, no tokens used), and can paste or replace a key. Saving writes `.env` atomically and takes effect at once, with no restart. It only works **on the PC running the app** (`localhost`); phones and other devices on the Wi-Fi get 403 unless you set `ALLOW_REMOTE_SETTINGS=1`. If `keys.txt` holds a different key, `keys.txt` wins at the next start.
- Status from a terminal: `python -m shorts_creator.settings --status`.

**Providers and fallback order.** One free key is enough; more keys mean more fallbacks. The default order is
**Groq → Cerebras → OpenRouter → Mistral → GitHub Models → Gemini → OpenAI → xAI → local heuristics**:

| Provider | env var | free? | get a key | default model |
|---|---|---|---|---|
| Groq | `GROQ_API_KEY` | free tier | <https://console.groq.com/keys> | `llama-3.3-70b-versatile` (auto-picks a live one if retired) |
| Cerebras | `CEREBRAS_API_KEY` | free tier | <https://cloud.cerebras.ai> → API Keys | a live Llama / gpt-oss model from `/models` |
| OpenRouter | `OPENROUTER_API_KEY` | free `:free` models | <https://openrouter.ai/keys> | the best live **`:free`** text model (paid models are never used) |
| Mistral | `MISTRAL_API_KEY` | free "Experiment" plan | <https://console.mistral.ai/api-keys> | `mistral-small-latest` |
| GitHub Models | `GITHUB_MODELS_TOKEN` or `GITHUB_TOKEN` | free with a GitHub account | fine-grained token with *Models: read* at <https://github.com/settings/personal-access-tokens> | `openai/gpt-4.1-mini` |
| Google Gemini | `GEMINI_API_KEY` | free tier | <https://aistudio.google.com/apikey> | `gemini-flash-latest` |
| OpenAI / xAI | `OPENAI_API_KEY` / `XAI_API_KEY` | paid | | gpt-4o-mini / grok-3-mini |

- **Automatic fallback**: on a quota or rate limit (429), exhausted tokens or credits (402), a bad key (401/403), a server error (5xx) or a timeout, the app moves to the next provider **immediately** (no waiting) and doesn't retry that provider for the rest of the run. Rate limits and quotas are also remembered in `output/.llm_state.json` (provider name, reason and expiry only, never keys), so the next runs skip it until it resets: a rate limit uses the provider's `Retry-After` (at least 2 min), a daily quota at least 3 h (max 12 h), and "out of credits" 6 h. A bad key or a network error only skips it for the current run.
- The log says which provider was used, with the key masked: `LLM used: groq (gs...abcd) openai/gpt-oss-120b`.
- **Change the order** in `.env`: `LLM_ORDER=gemini,groq,mistral` (only those, in that order). Names: `groq cerebras openrouter mistral github gemini openai xai`.
- To pin a provider or model: `LLM_PROVIDER=groq LLM_MODEL=openai/gpt-oss-120b`. Other settings: `LLM_TIMEOUT` (default 60 s), `LLM_REASONING` (Gemini, default `low`), `LLM_BATCH_DELAY`.

## Unlimited clips ("All good moments")

`-n all` (web UI: *Number of shorts → All good moments*) renders every non-overlapping moment that passes `--min-score`, best first, up to `--max-clips` (50).

- **Quality (0-1)**: with an LLM key it is `0.6 × LLM rating/10 + 0.4 × how the moment ranks within this video`. Without a key it is the heuristic score normalised across the video. The in-video part keeps reaction streams usable: the LLM only reads the transcript ("bro, what was that bro…") and rates those low across the board. Raise `--min-score` (e.g. 0.6) for fewer, stronger clips, or lower it (0.3) for more. Clips never overlap, so the count is also limited by length: a 3-minute talk fits only about 3-6 clips. Use `--max 30` for more, shorter clips.
- **Free-tier friendly LLM ranking**: up to 60 windows (`LLM_MAX_RATED`) are rated in batches of 10 with ~900 characters each and a 2.5 s pause between calls (`LLM_BATCH_DELAY`). On a 429/503 it waits (Retry-After or backoff) and retries once, then falls through to the next provider (Gemini, Groq, …) and sticks with whichever works. Batches nobody could rate keep their heuristic score.
- At least one clip is always produced. How many you get depends on how much talking the video has: clips are built from speech, so silent gameplay stretches don't become clips.
- Each clip takes ~10-15 s to render on an 8-core CPU, so 20 clips is about 4-5 minutes.

## Background music

- **Source**: upload an audio file (mp3, wav, m4a, ogg, flac…) or paste a link. Links are downloaded **audio only** with the same retries, cookies and bot-check handling as videos (subtitles are never requested), converted to WAV and cached in `output/_work/music_*`.
- **Copyright**: use royalty-free or properly licensed music (YouTube Audio Library, Pixabay Music, Kevin MacLeod / incompetech under CC BY with credit, music you own). Popular songs will get Content ID claims or muted audio on YouTube, Instagram and TikTok. Credit CC-BY tracks in your description.
- **Best part**: the track is analysed with numpy (no extra packages). It combines loudness per second, onset strength (spectral flux, i.e. rhythm/activity), and a chorus estimate: a 12-bin pitch profile compared with every other part of the track, since the chorus is the loud part that repeats. Silent or very quiet intros and outros are skipped. Each short gets a window that matches its length, and different shorts get **different start offsets**. A track shorter than the clip starts at the top and loops.
- **Mix**: the music is first matched to the speech level of that clip, then set to your volume: 12% (default) ≈ 18 dB under the voice. `sidechaincompress` ducks it a further 3-6 dB while someone talks, with a 0.5 s fade-in and 1 s fade-out. Measured on the TEDx sample at 12%: speech −31.7 LUFS, music −50.1 LUFS (**18.4 LU below**), music during speech about 26 dB below, and the final mix is within 0.1 LU of the speech alone.
- **Count**: `--music-count 3` with 10 shorts → the 3 best-scoring shorts get music and 7 don't (`--music-pick random` for a random 3). Counts apply to the shorts actually produced; a count above that means all. Blank or `all` means every short.
- Web UI: *Music, watermark & effects* → file or link, volume slider (0-100%), *Shorts with music*, *Best first / Random*.

## Watermark

Rendered with Pillow to a transparent PNG and overlaid by ffmpeg. The text never goes into the filtergraph, so quotes, emoji and Hindi are Windows-safe. It is white text with a soft shadow at 25% opacity (default). Bundled Poppins is used first; characters it lacks fall back to Segoe UI Emoji / Nirmala UI on Windows, or Noto/DejaVu on Linux. Positions stay clear of the caption band and the hook banner in both the normal and the stream layout. `diagonal` tiles the text at 30° across the whole frame (slightly fainter per tile). It applies to **all** shorts.

## Video effects (opt-in)

Nothing is added unless you tick **Apply video effects** (web) or pass `--effects` (CLI). `--effects-count N` limits it to the N best shorts. Everything is chosen per clip and rendered in the same single ffmpeg pass as the crop, hook, watermark and captions (1080×1920, 30 fps):

- **Ken Burns**: slow push-in from 1.00× to 1.06× over the clip.
- **Punch-ins**: a 0.15 s ease to +12% and a 0.4 s ease back, on emphasis moments. These are audio peaks clearly above that clip's speech level, boosted when an exclamatory or power word ("!", "crazy", "no way", "never"…) lands there. They are at least 4.5 s apart, at most about one per 6 s, and never in the first or last 1.2 s. Calm clips may get none; a constantly loud clip gets one on its clearest peak if there is one.
- **Flash-in**: a 0.2 s fade from white at the start.
- **Light grade**: +6% contrast, +12% saturation (a touch brighter for dark footage), and a soft vignette.
- **Shake**: a 0.3 s subtle shake, only on one really big audio peak (screams, hype).
- Captions, hook and watermark are drawn after the zoom, so they never move.

What each short got is stored in `clips.json` (`music`: track, start offset, volume, gain; `effects`: punch-in times, shake…; `watermark`), and the web UI shows badges (♪ Music, ✨ Effects, © watermark) on each clip.

## Hook title

Each short opens with a banner near the top (y≈150 px, clear of the phone status bar) showing the LLM's catchy title. **Without an LLM** (the default with no key) it picks the **punchiest short phrase** of the clip, not just its first words: every sentence and clause (split at `, ; : - ! ?`) is scored for hook phrases, power words, emphatic lines ("no way", "what the…", "here's why"), questions, exclamations, numbers and "you" address. Phrases of 3-8 words score best, and earlier phrases get a small bonus because they hook the viewer. Run-on speech without punctuation (common in streams) is also searched in 3-8 word windows, so *"What the hell"* is found inside a long shouted sentence. If a clip says almost nothing, its few words are used as they are. Leading fillers ("so, um, and…") and stutters ("bro bro") are stripped; vague endings ("…look at that"), fragments without a subject ("is truly what…") and low-content phrases are penalised; long phrases are cut at ~9 words without ending on a filler. Examples from the test videos: *"I haven't slept in 52 hours bruh"*, *"What the hell"*, *"You have the passion to affect change"*. The banner is drawn with Pillow (Poppins Black, rounded box, soft shadow) and composited by ffmpeg with a 0.25 s fade and slide-in and a 0.35 s fade-out. In the web UI it is on/off with a duration and a color.

## Framing

- `stream` (picked automatically by `auto` when a facecam overlay is found), in `shorts_creator/stream.py`:
  1. **Facecam detection**: ~40 frames across the whole video (and ~1/s of each clip) go through YuNet. The streamer's face stays in roughly the same spot in most frames; gameplay characters move or disappear.
  2. A facecam is an inset rectangle, so its border is an edge at the same pixel in every frame. A low percentile over time of the edge maps removes moving gameplay edges and keeps static borders. From the face it searches outward for the strongest persistent left/right and top/bottom borders. It needs at least one inner vertical and one inner horizontal border (a cam flush with a frame edge is fine), a plausible size (1-40% of the frame), and the face inside.
  3. The video-level rectangle is re-checked in every clip (its borders must still be there), so all clips use the **same** facecam and nothing jumps between game and face. If the cam moves in one part of the video, that clip gets its own detection. If neither works, that clip falls back to `speaker` / `face` / `center`.
  4. **Output**: facecam scaled into the top 40% (1080×768, centred on the face), gameplay in the bottom 60% (1080×1152) with a thin divider. Captions sit just under the split; the hook banner sits at the very top.
  5. **Gameplay window**: the black bars streams add (with timers/chat inside them, which fools ffmpeg cropdetect) are trimmed by checking the central columns only. The window is placed where there is the most *moving* detail (temporal-mean gradient minus static gradient, with chat/HUD columns at the frame edges down-weighted) and never over the facecam. A flat dark background doesn't attract it.
  6. Manual override: `--facecam x,y,w,h` (source pixels; in the web UI under *More options*). For the iShowSpeed GTA 6 video it is `0,458,390,242`.
- **Detail-aware center**: when `auto` finds no face at all, the 9:16 window goes where the moving detail is instead of the exact centre, so a crop isn't mostly empty background. Explicit `--crop center` is still the exact centre.

- `speaker` (used automatically by `auto` when 2+ faces are on screen) is in `shorts_creator/speaker.py`:
  1. The clip is decoded at 10 fps / 640 px. YuNet finds faces plus 5 landmarks, and they are linked into tracks by position (reset at every scene cut).
  2. **Lip activity** per face = frame-to-frame change of a normalized mouth patch, minus the change of the eye patch (so nodding or head turns don't count as talking).
  3. It is weighted by **voice activity** from the audio track, and multiplied by the rolling **audio-visual sync** (correlation between that face's lip motion and the speech envelope over ~2 s). The speaker's lips move with the sound; a listener's smile or nod doesn't.
  4. **Hysteresis**: a new speaker has to lead clearly for 0.6 s, every shot is held at least 1.5 s, and any shot shorter than 1 s is merged away. Speaker changes are hard cuts, like an editor's.
  5. If only one face is on screen, or the shot is a close-up, it frames that person. With no faces it falls back to a center crop.
- `face`: OpenCV **YuNet** face detector (a 230 KB ONNX model, downloaded automatically to `models/`) samples 2 frames per second. A "virtual camera operator" holds the shot and only re-frames when the biggest face moves more than 10% of the frame width for over 1 s, so there is no jittery panning. If no stable face is found, it falls back to a center crop.
- `center`: plain 9:16 center crop.
- **Letterbox removal**: black bars baked into the picture (e.g. 2.39:1 film/music videos inside 16:9) are detected with ffmpeg `cropdetect` and removed before framing, so the vertical crop uses the full picture height.
- Captions and hook titles render any script (Hindi/Devanagari, Tamil, Arabic…) using HarfBuzz shaping in libass and Pillow/raqm. Poppins covers Latin and Devanagari; for other scripts drop a suitable bold .ttf into `fonts/` and set `STYLE["font"]` in `subtitles.py`.
- `blur`: the full 16:9 frame centered over a blurred, zoomed copy of itself.

## Performance (8-core CPU, no GPU)

A 17-minute, 2.4 GB 1080p video with `tiny` took 56 s for 3 shorts (audio extraction ~2 s, transcription ~20 s, peak RAM ~1.2 GB including ffmpeg); a second job on the same file reused the cached transcript. A 3-minute talk takes about 1-1.5 min end to end with `small` (transcription ~20 s, about 8-10 s per 30 s clip render, plus up to 60 s if an LLM provider is slow). Whisper runs on 4 threads by default (`WHISPER_THREADS`); more than 4 made CTranslate2's int8 output unstable in testing. Use `--model base` or `tiny` for long podcasts, or a GPU with `WHISPER_DEVICE=cuda`.

## Troubleshooting downloads

This app downloads **only the video**. It never asks YouTube for subtitles or captions (Whisper makes the captions), so errors like `Unable to download video subtitles ... HTTP Error 429` don't come from this app. If you see `Writing video subtitles to: ...\Downloads\AnyVideoDownloader\...`, that log is from a different downloader app, or from a modified copy.

| Message | Meaning | Fix |
|---|---|---|
| `HTTP Error 429: Too Many Requests` | YouTube is rate-limiting your IP | Wait 10-30 min. Use cookies (below). Update yt-dlp. Or upload the file instead |
| `Sign in to confirm you're not a bot` | bot check (common on cloud/VPN IPs) | Use cookies (below), or turn off the VPN |
| `GVS PO Token which was not provided ... skipped` | just a warning; yt-dlp falls back to other clients | Update yt-dlp. Ignore if the download still works |
| `no impersonate target is available` | `curl_cffi` is missing | `pip install -U "yt-dlp[default,curl-cffi]"` |
| `Requested format is not available` | YouTube changed something | Update yt-dlp |

The downloader already retries automatically: up to 10 HTTP retries with exponential backoff, 1 s between requests, then 3 more attempts with different YouTube clients after 5 s, 15 s and 30 s pauses.

**Update yt-dlp** (fixes most YouTube breakages; YouTube changes often):

```bash
pip install -U "yt-dlp[default,curl-cffi]"
```

**Use your browser cookies** (fixes 429 and the bot check for most people):

1. Install the browser extension **"Get cookies.txt LOCALLY"** (Chrome/Edge/Firefox).
2. Open youtube.com while signed in, click the extension, then **Export**, and save as `cookies.txt` in the project folder.
3. CLI: `python shorts.py "<url>" --cookies cookies.txt`
   Web UI: set the env var before starting the server (see the Windows steps below), or on Linux/macOS: `YTDLP_COOKIES=$PWD/cookies.txt uvicorn webapp:app --host 0.0.0.0 --port 8000`

Keep `cookies.txt` private, since it signs you in to YouTube. It is in `.gitignore`.

### Windows (10/11): quick start

1. Install **Python 3.12** (`winget install -e --id Python.Python.3.12`, or python.org with "Add python.exe to PATH" ticked) and **ffmpeg** (`winget install --id Gyan.FFmpeg -e`). Close and reopen the terminal afterwards.
2. *(Optional, recommended)* Copy `keys.example.txt` to **`keys.txt`** and paste a free Groq and/or Gemini key into it.
3. Double-click **`setup.bat`** (or run it in cmd). It creates `.venv`, installs everything, copies `.env.example` to `.env`, merges `keys.txt` into `.env` (masked confirmation), and runs a self-check.
4. Double-click **`start.bat`**. It re-merges `keys.txt` if it changed, finds ffmpeg, starts the web UI, opens your browser, and prints the `http://<PC-IP>:8000` address to open on your phone. Use `start.bat 8080` for another port.

Notes:
- **ffmpeg** is found automatically on PATH, in the WinGet packages folder (`%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\...\bin`), `WinGet\Links`, `C:\ffmpeg\bin`, Chocolatey, Scoop and Program Files. To use a specific build, add `FFMPEG_PATH=C:\path\to\ffmpeg\bin` to `.env`.
- **Self-check** any time: `.venv\Scripts\python -m shorts_creator.doctor` (shows the Python, ffmpeg and libass versions, fonts, yt-dlp, curl_cffi, and phone URLs).
- **Unicode** (emoji or Hindi titles, non-English user folders) works without `PYTHONUTF8`: every file is read and written as UTF-8 explicitly. `start.bat` sets it anyway.
- **Paths**: ffmpeg runs inside each clip's folder with relative, forward-slash paths in its filters, so `C:\Users\...` paths, spaces, apostrophes and brackets in folder names are all fine.
- **API keys**: put them in `keys.txt` (see *Free LLM keys*). **Cookies**: `YTDLP_COOKIES=C:\path\cookies.txt` in `.env`.
- **CLI** (cmd):
  ```bat
  .venv\Scripts\activate
  python shorts.py "https://www.youtube.com/watch?v=VIDEO_ID" -n 3 --cookies cookies.txt
  ```
- **Update the downloader** when YouTube breaks: `.venv\Scripts\python -m pip install -U "yt-dlp[default,curl-cffi]"` (or just run `setup.bat` again).
- **Updating the app**: extract the new zip over the existing folder (the zip has no `.venv`, `.env`, `keys.txt`, `cookies.txt` or `output`, so yours are kept), then run `setup.bat` once and `start.bat`.
- **Phone can't connect?** Allow Python in the Windows Firewall prompt, or in an admin cmd: `netsh advfirewall firewall add rule name="Shorts Creator" dir=in action=allow protocol=TCP localport=8000`.
- **Long paths**: keep the folder reasonably short (e.g. `C:\shorts-creator`). Output folder names are capped at 40 ASCII characters, but deep Downloads paths can still approach Windows' 260-character limit.

## Known limitations

- **YouTube blocking**: from datacenter or cloud IPs YouTube often rate-limits (429) or bot-checks. See *Troubleshooting downloads*. Other sites supported by yt-dlp (Vimeo, X, Instagram, TikTok, direct .mp4 links…) and uploaded files work as well.
- The web UI has no login. Run it on your own PC or LAN only; do not expose it to the internet without adding auth.
- Speaker tracking is a lightweight heuristic (no deep lip-sync model). On the test interview about 80% of shots framed the person whose voice was heard; errors happen when both people talk over each other, or in very short turns (< 1.5 s, which the hold time deliberately ignores). Profile or very small faces (< 3.5% of frame width) are not tracked.
- In wide shots where both people fit inside the 9:16 window, both stay visible; otherwise it is one person at a time (no split-screen yet).
- **Stream layout**: detection needs the streamer's face visible in about 40% or more of the sampled frames and a facecam with visible straight borders. Borderless/circular cams, cams with a transparent background, or a streamer who is mostly off-camera are not detected; use `--facecam x,y,w,h`. The gameplay window is fixed for each clip (no panning to follow the action). Only one facecam is supported.
- **All good moments** is built from speech: long silent gameplay or music sections produce no candidate windows, and the LLM judges the transcript, not the picture. A reaction to something on screen with few words can be underrated.
- **Music**: the "best part" detector is a heuristic (loudness + onsets + repetition). It finds loud, repeating sections well but has no real beat or vocal detection, and clip cuts aren't aligned to bars or beats. The level is matched to the speech, so a very quiet source gives very quiet music; the overall loudness of the short is not normalised to −14 LUFS. Links have the same YouTube bot-check and region limits as video links; uploading the audio file is the most reliable.
- **Effects** are rule-based (audio peaks + emphasis words), not learned. A punch-in zooms the centre of the frame, so in the stream layout it zooms the whole stacked frame (facecam and gameplay together).
- **Watermark** emoji need a colour emoji font on the PC (Segoe UI Emoji is built into Windows 10/11).
- **Local hook titles** are chosen from the speaker's own words, so they can't be better than the best line actually said. Speech-recognition mistakes show up in them too (the `small` model heard one TEDx line as "404 page town"); use `--model medium` for cleaner text. Without an LLM you won't get a rewritten title like "Both Characters DIE After 52 Hours!", and the scoring vocabulary is English (other languages fall back to length, punctuation and content density).
- **Web jobs are kept in memory**: restarting the app forgets running and finished jobs (the files in `output/web/` stay, and the cache makes a re-run fast). Uploads resume after a restart; jobs do not.
- The hook banner sits at a fixed height, so in very tight close-ups it can overlap the top of a head. Use `--hook-color` / `--no-hook`, or adjust `BANNER_Y` in `hook.py`.


## Automate from the browser (optional)

The included local app is unchanged and still optional. To create, schedule, and post shorts **without leaving a PC on**, use the Netlify dashboard plus GitHub Actions. Autopilot’s default source is a viral YouTube video licensed Creative Commons (your curated channel list is a second mode).

Step-by-step setup, all in the browser (GitHub / Netlify / Google Cloud — no CLI required): **[docs/AUTOMATION.md](docs/AUTOMATION.md)**.

## Ideas / next steps

Audio-peak (scream/laughter) and visual-event detection for reaction streams, panning gameplay crop that follows the action, a learned lip-sync model (e.g. TalkNet / Light-ASD) for speaker detection, split-screen layout when both people talk, smart banner placement that avoids faces, emoji/keyword emphasis in captions, B-roll/zoom punch-ins on emphasis words, GPU whisper, a job queue (Redis/RQ) for multi-user use, and direct upload to YouTube Shorts / Instagram via their APIs.
