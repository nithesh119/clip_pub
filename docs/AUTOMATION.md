# Automate shorts from the browser: direct YouTube posting (no PC required)

This guide is for Windows, but every step happens in a web browser: Google Cloud, GitHub, and Netlify. You do **not** install Python or ffmpeg on your computer, and your PC does not need to stay on.

- **GitHub Actions** does the work: finds a viral Creative Commons video, makes the shorts, and **uploads them directly to your YouTube channel** with your own Google sign-in.
- **The Netlify dashboard** is the control panel. It starts runs, shows progress, previews Creative Commons candidates, saves autopilot settings, and connects YouTube. Deploy it as **its own Netlify site**, not on nitheshtharian.com.

Postiz is **not required** and is not part of this setup. It remains in the code as an optional alternative (see the appendix at the end).

The local app in this zip is optional.

---

## 1. Google Cloud: enable the API and create the sign-in

1. Open [Google Cloud Console](https://console.cloud.google.com/) and sign in with the Google account that owns the YouTube channel (for example the SamsonFlix Gmail).
2. Create a project (or pick one). Top bar → project picker → **New project** → name it → **Create**.
3. Enable the API: **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.
4. OAuth consent screen: **APIs & Services → OAuth consent screen** (Google may call it **Google Auth Platform → Branding / Audience**).
   - User type: **External**.
   - App name: e.g. `Shorts Clip Creator`. Support email and developer email: your Gmail.
   - **Audience / Test users:** add the SamsonFlix Gmail (the account you will sign in with).
   - Scopes: the dashboard asks for `https://www.googleapis.com/auth/youtube.upload` and `https://www.googleapis.com/auth/youtube.readonly`. You do not have to add them by hand.
5. **Publish the app: set Publishing status to In production** (OAuth consent screen → **Publish app**).
   While the app is in **Testing**, Google refresh tokens **expire after 7 days**, and the daily job would stop with “invalid_grant”. In production they keep working until you revoke access.
6. Create the web client: **APIs & Services → Credentials → Create credentials → OAuth client ID**.
   - Application type: **Web application**.
   - **Authorized redirect URIs:** `https://YOUR-SITE.netlify.app/api/youtube-oauth/callback` (replace with your real Netlify address once you know it; you can edit it later).
   - Copy the **Client ID** and **Client secret**. These are `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
7. Create an API key for Creative Commons search: **Credentials → Create credentials → API key**. Restrict it to **YouTube Data API v3** if you like. This is `YOUTUBE_API_KEY`.

**Unverified-app warning.** When you press Connect YouTube, Google may show “Google hasn’t verified this app”. Click **Advanced**, then **Go to … (unsafe)** / continue. This is your own app, so that is expected.

**Uploads stuck on private.** YouTube may lock videos uploaded through an API project that has not passed its audit to **private**, even if you scheduled them public. If your scheduled shorts never become public, request an audit: [YouTube API Services – Audit and Quota Extension Form](https://support.google.com/youtube/contact/yt_api_form). Until then you can change visibility by hand in YouTube Studio.

---

## 2. GitHub: repository and secrets

1. On [github.com](https://github.com), create a repository and upload this project (drag and drop the unzipped folder; no git needed on your PC). Include `.github/`, `docs/`, `netlify/`, `config/`. For the two-repo setup (one private, one public) see section 6d.
2. Do **not** upload `.env`, `keys.txt`, `cookies.txt`, `client_secret*.json`, `youtube_token.json`, `state/posted.json`, or `state/yt_queue.json`.
3. Repo → **Settings → Secrets and variables → Actions → New repository secret**.

| GitHub secret | Required for direct YouTube? | Where it comes from |
| --- | --- | --- |
| `YT_REFRESH_TOKEN` | Yes | Written **automatically** when you press **Connect YouTube** in the dashboard. Do not paste it by hand. |
| `GOOGLE_CLIENT_ID` | Yes | Google Cloud → Credentials → your **Web application** OAuth client → Client ID |
| `GOOGLE_CLIENT_SECRET` | Yes | Same OAuth client → Client secret |
| `YOUTUBE_API_KEY` | Yes, for the Creative Commons search | Google Cloud → Credentials → API key |
| `DASHBOARD_URL` | Recommended | Your Netlify site URL, e.g. `https://your-site.netlify.app`. Used for live progress and as a fallback if the refresh token could not be saved as a GitHub secret. |
| `RUNNER_SECRET` | Recommended (with `DASHBOARD_URL`) | A long random string you invent. Same value in Netlify. |
| `GDRIVE_REFRESH_TOKEN` | For Google Drive delivery | Written **automatically** when you press **Connect Google Drive** in the dashboard (section 6c). Do not paste it by hand. |
| `YT_COOKIES` | Only if YouTube blocks the runner’s download | Contents of a browser-exported `cookies.txt`. You can paste it in the dashboard instead. |
| `GROQ_API_KEY` (or another AI key) | No | Better titles/captions |
| `PIXABAY_API_KEY`, `PEXELS_API_KEY` | No | Extra B-roll |

The workflows hide these values in the logs with `::add-mask::`. They are never written to artifacts or committed.

**How the runner signs in (one primary path).** The dashboard’s **Connect YouTube** button saves your refresh token as the GitHub secret `YT_REFRESH_TOKEN`. Each run reads that secret together with `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` and refreshes an access token at Google’s token endpoint. No token file is written. Fallback only: if the dashboard could not write the GitHub secret, it keeps an encrypted copy, and the runner fetches it with `DASHBOARD_URL` + `RUNNER_SECRET`.

If Google answers `invalid_grant`, the run stops with: *“YouTube sign-in was revoked or expired (invalid_grant). Reconnect YouTube in the dashboard; make sure the Google app is In production.”* Queued clips stay in the queue for the next run.

---

## 3. GitHub token for the dashboard

The dashboard needs permission to start workflows and to save `YT_REFRESH_TOKEN`.

1. GitHub → your avatar → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Repository access: **Only select repositories** → this repo.
3. Permissions:
   - **Actions: Read and write**
   - **Contents: Read and write**
   - **Secrets: Read and write** (needed so Connect YouTube can save `YT_REFRESH_TOKEN` and Connect Google Drive can save `GDRIVE_REFRESH_TOKEN`)
4. Generate and copy the token. This is the Netlify variable `GITHUB_TOKEN`.

Public repos get unlimited GitHub Actions minutes on standard runners. Private repos on a free account get **2,000 minutes per month**.

---

## 4. Netlify: import the site and set environment variables

1. [app.netlify.com](https://app.netlify.com) → **Add new site → Import an existing project → GitHub** → this repo.
2. `netlify.toml` sets: publish `netlify/public`, functions `netlify/functions`, build `cd netlify && npm install --omit=dev`. Click **Deploy**.
3. **Site configuration → Environment variables**:

| Netlify variable | Required? | What it is |
| --- | --- | --- |
| `DASHBOARD_PASSWORD` | Yes | Password to open the dashboard |
| `SESSION_SECRET` | Yes | Long random string that signs the login cookie |
| `ENCRYPTION_KEY` | Yes | Long random string that encrypts the stored refresh token and cookies |
| `GITHUB_TOKEN` | Yes | The fine-grained token from step 3 |
| `GITHUB_REPO` | Yes, for a single repo | `owner/repository` (fallback when the two variables below are not set) |
| `GITHUB_REPO_PRIVATE` | Two-repo setup | `owner/private-repository` |
| `GITHUB_REPO_PUBLIC` | Two-repo setup | `owner/public-repository` |
| `GITHUB_TOKEN_PUBLIC` | No | Only if the public repo needs its own token; otherwise `GITHUB_TOKEN` is used for both |
| `GOOGLE_CLIENT_ID` | Yes | Same web client ID as the GitHub secret |
| `GOOGLE_CLIENT_SECRET` | Yes | Same web client secret as the GitHub secret |
| `YOUTUBE_API_KEY` | Yes, for Preview candidates | Same API key as the GitHub secret |
| `RUNNER_SECRET` | Recommended | Same random string as the GitHub secret |
| `MAX_UPLOAD_MB` | No | Browser upload limit (default 200) |

4. **Deploys → Trigger deploy** after adding variables.
5. If the redirect URI in Google Cloud still says `YOUR-SITE`, edit the OAuth client and set `https://<your-real-site>.netlify.app/api/youtube-oauth/callback`.

---

## 5. Connect YouTube, run, check

1. Open your Netlify site and sign in with `DASHBOARD_PASSWORD`.
2. **Settings → Connect YouTube**. Sign in with the SamsonFlix Gmail and allow access. If you see the unverified-app screen, **Advanced → continue**.
3. You should land back with “YouTube connected. The refresh token was saved as the GitHub secret YT_REFRESH_TOKEN.” If it says the secret could not be written, the GitHub token is missing **Secrets: write**.
4. **Autopilot** tab:
   - **Video source:** Creative Commons search (default) or your channel list.
   - **Posting method:** Direct YouTube (default).
   - Topics, language, region, minimum views (50,000), date window (30 days), length (3–90 minutes), blocklist.
   - **Preview candidates** shows the top Creative Commons picks with views and the verified licence.
   - **Save to repo** writes `config/autopilot.json`.
5. Press **Run now**. The job runs on GitHub Actions.
6. Check: **Library** lists runs. In [YouTube Studio](https://studio.youtube.com) the shorts appear as **Private** with a scheduled publish time, and become public at that time (unless the project is locked to private — see the audit note above). The Creative Commons credit is appended to the description text itself: `Courtesy: "<original title>" by <channel> (CC BY) https://youtu.be/ID`. If the AI description is too long (YouTube max 5000 characters; the app caps at 4900), the AI text is trimmed, never the courtesy line. The same description (with the courtesy line) is in each Drive `shorts_N_details.txt`. Angle brackets are not allowed in YouTube descriptions, so the link is written without them.

The daily workflow runs at **03:30 UTC = 09:00 IST**.

---

## 6. Shorts per day, upload limit and carry-over

Open **Autopilot** in the dashboard. At the top is the **Automation & uploads** switch (also shown as an **Uploads ON/OFF** pill in the header). Below the video-source settings are:

- **Shorts per day (clips per run)** — 1 to 50. This is how many shorts the daily run makes. It can be higher than 6.
- **Posting window start / end (IST)** — default 08:00–22:00. When the count or the window changes, **Times of day** is filled in automatically, spread evenly across the window (for example 8 → 08:00, 10:00, 12:00, 14:00, 16:00, 18:00, 20:00, 22:00; 1 → 15:00). If you edit the times yourself, **I edited the times myself** is ticked and your times are kept until you untick it.
- **Daily YouTube upload limit (quota)** — default 6. The free YouTube Data API quota allows about 6 uploads per day (the quota day resets at midnight Pacific). Anything above the limit is still made and queued, then uploaded automatically on the following days (carry-over). Raise this number once Google approves a quota increase: [YouTube API quota request form](https://support.google.com/youtube/contact/yt_api_form).

Under the buttons a note shows the effect, for example: *“8/day set, 6 upload today, 2 roll to tomorrow — backlog will grow by about 2 short(s) a day.”*

**Save to repo** writes all of these to `config/autopilot.json` through the GitHub API (the same **Contents: write** permission the dashboard already uses). The GitHub Actions workflows read that file. No GitHub Actions variable and no extra token permission are needed.

How the run uses them:

- The run makes `shorts_per_day` shorts. If one Creative Commons video does not give enough good clips, it picks the next unused CC video (up to 6 source videos per run) until it has enough. Every source video used is recorded in `state/posted.json` so it is not picked again. If there are still not enough, the log says how many were made.
- Posting slots are assigned from **Times of day**, one per time, per day.
- The uploader's daily cap is **Daily YouTube upload limit** from `config/autopilot.json` (then `YT_DAILY_UPLOADS`, then 6).
- If a run makes more shorts than the remaining uploads, or YouTube returns `quotaExceeded`, the extra clips are saved in `state/yt_queue.json` plus `state/yt_carry/` and committed to the repo. **The next run uploads those carried-over clips first**, then makes new ones.
- Uploaded YouTube video ids are recorded in `state/posted.json`, and source videos are never picked twice.
- Cover thumbnails are set when the channel is allowed to use custom thumbnails (verified channel). Otherwise the cover is skipped and the upload still counts as done.

## 6b. Uploads ON/OFF switch

**Default: OFF.** The Drive shorts are meant to be posted to YouTube by hand. While OFF, the scheduled YouTube run stops within seconds, before installing anything (no minutes beyond startup). Turn it ON here if you want automatic YouTube uploads again.

The switch is saved as `uploads_enabled` in `config/autopilot.json`. The status box shows **ON/OFF**, the **last daily run** (time in IST and result) and the **next daily run** (09:00 IST).

| | Uploads ON | Uploads OFF |
| --- | --- | --- |
| Scheduled daily run (03:30 UTC) | Picks videos, renders, uploads | Exits early with “Uploads are OFF in the dashboard…” — no download, no render, no upload, no YouTube quota used |
| Carried-over queue | Uploaded first | Stays queued, paused |
| Manual **Run now** / Create (autopilot) | Renders and uploads | Still renders the shorts, but does **not** upload them. They are queued and upload on a later run after you turn uploads ON |
| Create with your own URL | Only renders (unchanged) | Only renders (unchanged) |

The choice: manual runs keep working while paused so you can check the output, but they never upload while the switch is OFF, so turning it OFF really stops all uploads.

---

## 6c. Google Drive delivery (“Clipper”)

Every day a GitHub Action picks one or more trending Creative Commons videos, makes **9 shorts** (change it in the dashboard) and puts them in your Google Drive:

```
Clipper/
  17-12-2026/                 ← India date of the run (DD-MM-YYYY)
    shorts_1.mp4
    shorts_1_details.txt      ← title, description (with courtesy line), hashtags, tags, hook,
    …                           CC attribution, source timestamps, duration, suggested posting time
    shorts_9.mp4
    shorts_9_details.txt
    credits.txt               ← one line per source video (optional extra)
    ManualCreation/           ← shorts you start from the dashboard (section 6c.4)
```

The app decides how many source videos it needs (one long video can give all 9; otherwise it adds more). A video already used (by any workflow) is never used again (`state/posted.json`). Drive files are **never deleted** by the app.

### 6c.1 One-time Google setup

1. Google Cloud Console, **same project** as YouTube → **APIs & Services → Library** → search **Google Drive API** → **Enable**.
2. OAuth consent screen (Google Auth Platform → **Data access**) → **Add or remove scopes** → add `https://www.googleapis.com/auth/drive.file` → **Update → Save**. (`drive.file` only lets the app see files and folders **it created**; it cannot read the rest of your Drive.)
3. Keep the app **In production** (section 1, step 5), otherwise the Drive sign-in expires after 7 days.
4. No new redirect URI is needed: Drive sign-in reuses `https://YOUR-SITE.netlify.app/api/youtube-oauth/callback`.
5. The GitHub token for the dashboard (section 3) needs **Secrets: Read and write** (it already has it for YouTube).

### 6c.2 Connect Google Drive

Dashboard → **Settings → Connect Google Drive** (or the **Drive** tab → Connect Google Drive). Sign in with the Google account whose Drive should receive the shorts and allow access. The dashboard saves the refresh token as the GitHub secret `GDRIVE_REFRESH_TOKEN` (it is never sent to the browser). The first run creates the **Clipper** folder itself.

If Google answers `invalid_grant`, the run reports *“Drive sign-in revoked or expired: reconnect Google Drive in the dashboard”*. The shorts are not lost (section 6c.5).

### 6c.3 Dashboard controls (Drive tab)

![Drive tab](screenshots/dashboard-drive-desktop.png)

| Control | Where | Default |
| --- | --- | --- |
| **Send to Google Drive** ON/OFF | Drive tab (header shows **Drive ON/OFF**) | ON. OFF = the daily Drive run stops before downloading or rendering (no minutes used beyond startup). |
| **Daily shorts to Drive** | Drive tab | 9 (1–50) |
| **GitHub artifact copy** | Drive tab | Small preview copies (section 6c.6) |
| Uploads ON/OFF (YouTube) | Autopilot tab | Independent of the Drive switch |
| Links to today’s folder, ManualCreation and Clipper | Drive tab | Looked up by the dashboard with its own token; never written to logs or the repo |
| Actions minutes this month + projection | Drive tab | Section 9.7 |

Settings are saved in `config/autopilot.json` (`drive_enabled`, `drive_daily_count`, `artifact_mode`, `artifact_budget_mb`, `runner_whisper_model`, `drive_max_minutes`; see `config/autopilot.json.example`).

### 6c.4 Manual creation

Drive tab → **Manual creation**: optional topics → **Language** (English, Hindi, Malayalam, Spanish, Tamil, Telugu, French, German, or Any language; defaults to the saved autopilot language, else English) → **List trending CC videos** (title, channel, views, length, licence; the licence is re-checked on GitHub) → tick one or more → set **Shorts count** → choose **Run on: Private repo / Public repo** (two-repo setup) → **Create shorts → Google Drive**. Videos already clipped before are shown with a **used on DD-MM-YYYY** badge; you may still pick them manually, and they are recorded so daily runs skip them. With a language chosen, the YouTube search uses `relevanceLanguage`, and videos whose declared language (`defaultAudioLanguage`, or `defaultLanguage` if that is missing) is a different language are hidden; videos that declare no language are kept, so English videos without language metadata still appear. **Any language** turns this filter off. This starts `daily-drive.yml` with `mode=manual`; the shorts go to `Clipper/DD-MM-YYYY/ManualCreation`. The page shows the run status and, when done, a link to the folder.

![Drive tab on a phone](screenshots/dashboard-drive-mobile.png)

### 6c.5 Schedule and failures

- Workflow: `.github/workflows/daily-drive.yml`. Cron `17 23 * * *` = **04:47 IST**. A run takes about 25–45 minutes; GitHub often starts scheduled runs 5–30 minutes late (worse at the top of the hour), so the start is early and on an off-peak minute. Even a 45-minute delay plus the 75-minute limit ends ~06:45 IST, well before **09:00 IST**.
- Backup cron `47 0 * * *` = 06:17 IST: exits within seconds if today’s set is already delivered, otherwise makes it.
- If the Drive upload fails, the full set is kept as a GitHub artifact and listed as pending in `state/drive_state.json`; the next run uploads it first (files already in Drive are skipped). Nothing is lost.

### 6c.6 Artifacts (only the newest 3 days)

Google Drive is the main store. Free private repos have **500 MB** of Actions artifact storage. Each run keeps an artifact named `shorts-DD-MM-YYYY` (for **3 days** (`retention-days: 3`), and a cleanup step deletes everything older than the newest 3 sets through the GitHub API (`actions: write`), except sets still waiting for a Drive retry.

**Manual runs keep no artifact.** Their shorts go to `Clipper/DD-MM-YYYY/ManualCreation` only. If the Drive upload fails, a temporary artifact `shorts-manual-DD-MM-YYYY-<run id>` is kept for the retry; the run that re-delivers it deletes it, and the cleanup step removes any manual artifact that is not waiting for a retry.

**Clear artifacts** (Drive tab → Artifact storage): choose private / public / both, then **Clear artifacts** and confirm. It deletes all Actions artifacts through the GitHub API and shows how many were deleted and how much space was freed. **Keep sets waiting for a Drive retry** is checked by default; unchecking it deletes those too (they are lost if not in Drive yet). Drive files are never touched. The dashboard token needs **Actions: Read and write**.

| `artifact_mode` | Artifact contents | Approx. size for 9 shorts |
| --- | --- | --- |
| `off` | Nothing (only kept when the Drive upload failed) | 0 |
| `preview` (default) | 540p low-bitrate copies + details files | ~25–40 MB/day → ~120 MB for 3 days |
| `full` | The real files | ~150–250 MB/day — 3 days can pass 500 MB |

Before uploading, the run adds up existing artifacts; if the new copy would pass `artifact_budget_mb` (450 MB), it is skipped with a warning (the set is in Drive). A failed-Drive set is always kept.

### 6c.7 GitHub Actions minutes (free private plan: 2,000/month)

| Run | Typical minutes |
| --- | --- |
| Daily Drive, 9 shorts (cached packages/models, faster-whisper `base` int8) | 25–45 |
| Backup trigger when already delivered | ~1 |
| Manual Drive run (per 9 shorts) | 20–40 (limit 60) |
| Daily YouTube autopilot (`daily-shorts.yml`) | 20–40 |

With the defaults (YouTube uploads OFF, daily Drive on the private repo): daily Drive ≈ 30 × 35 ≈ **1,050 min/month**, plus ~1 min for each backup check that finds the set already delivered (≈ 30), plus manual runs on the private repo (20–40 each). Total ≈ **1,100–1,300 min/month**, well within 2,000. The scheduled YouTube run and the other repo's scheduled runs stop after a few seconds. Runs on the public repo do not count against the private limit. Lower one of the daily counts, turn one schedule OFF, set `runner_whisper_model` to `tiny`, or make the repo public (unlimited minutes on standard runners). Each run writes its minutes to the run summary and to `state/minutes-<workflow>.json`; the Drive tab shows the month’s total and projection.

Speed settings: sources up to `drive_max_minutes` (45) are preferred; for a longer source only a `drive_max_minutes` window is transcribed (skipping a 1-minute intro). Jobs stop at 75 minutes (manual: 60).

### 6c.8 Public repository notes

The workflows are hardened in case you make the repo public: they run only on `schedule` and `workflow_dispatch` (no `pull_request` triggers), dispatch is limited to the repository owner, every job has least-privilege `permissions:`, tokens are masked, and Drive folder IDs, links and OAuth responses are never printed or committed. **In a public repo, anyone with a GitHub account can download artifacts and read run logs** — set `artifact_mode` to `off` if you do not want the shorts there.

### 6c.9 Credit line in every description

Each description — in `shorts_N_details.txt` and in YouTube uploads — ends with a courtesy line, for example:

`Courtesy: "How Bees Talk" by Nature Lab (CC BY) https://youtu.be/dQw4w9wgXcQ`

If the description is too long, the AI text is trimmed, never the courtesy line.

### 6c.10 Always unique source videos

- Within a run every source is distinct, and a source used before is never picked again by a daily run — across days and across **both repos**.
- Used videos are the union of the repo's `state/posted.json` and the shared registry **`Clipper/.state/used_sources.json`** in your Drive (created by the app; both repos use the same Google Drive sign-in). Manual picks are recorded there too.
- If the registry cannot be read (Drive error or Drive not connected), the run uses the local `state/posted.json` and never reuses anything in it.
- If no unused video passes the filters, the search is widened step by step (longer window, lower minimum views) instead of reusing a video, and the log says so.

### 6c.11 Most viral part of the long video

Each short is chosen by combining: the YouTube **Most replayed** graph (yt-dlp `heatmap`, strong weight when the video has one), the AI transcript rating (hook, emotion, punchline, self-contained story) through the existing AI chain, loud moments and bursts (laughter, applause, shouting), and scene-change density. Intros, outros and sponsor segments are penalised (SponsorBlock data when available, chapter titles, phrases like “sponsored by”), as are weak openings; clips are whole sentences, so they start and end at sentence ends, and overlapping clips are removed. The existing edits stay: word-highlight subtitles, hook banner, speaker crop, effects, retention edits, music/SFX when set. When several sources are used, the 9 shorts are split by source strength (trending score and length). SponsorBlock can be turned off with `SPONSORBLOCK=0`, scene detection with `HIGHLIGHT_SCENES=0`.

---

### 6c.12 English daily sources, 9 shorts per run, and pasting a link

- **Daily language.** The scheduled Drive run picks viral Creative Commons long videos in the language set by **Daily video language** on the Drive tab (`drive_language` in `config/autopilot.json`, default `en`). The search sends `relevanceLanguage`, then each video's declared language is checked: `defaultAudioLanguage`, or `defaultLanguage` if that is missing (`en-US`/`en-GB` count as `en`). Videos declared in another language are dropped. Videos that declare no language are kept but ranked after confirmed English ones. `drive_language_mode` can be `declared` (default), `strict` (only videos declared in that language) or `any`. Set `drive_language` to `""` for any language. The unique-source rule is unchanged: used videos are never reused, and the search widens instead.
- **9 shorts per run.** Each run makes `drive_daily_count` shorts in total (Drive tab → **Daily shorts to Drive**, default 9). A manual run without a count also makes 9. The app decides how many long videos to use: if the best single video is long enough to give 9 strong shorts (about 4 minutes of source per short), only that video is used. Otherwise it adds the next unused videos until their combined length can cover 9, and splits the 9 by highlight strength. If the chosen videos actually produce fewer usable shorts, the run tops up from further unused videos in the same language (never a used one) until it reaches 9, or until no more are found or 8 sources were tried. If it still falls short, the log shows a warning with the number made.
- **Paste a YouTube link (Manual creation).** Under the trending list, paste a watch, youtu.be or shorts link (extra parameters such as `?si=` or `&t=` are fine) and press **Check link**. The dashboard resolves it on the server and shows the title, thumbnail, channel, views, length and licence. A Creative Commons video is ticked and can be used alone or together with ticked trending videos, with the same **Shorts count** and **Run on** choice, and goes to `Clipper/DD-MM-YYYY/ManualCreation`. A video that is not Creative Commons shows a clear error and cannot be selected; an invalid link or a missing/private video is reported too. Links are validated on the server (only YouTube hosts), only the 11-character video id is sent to the workflow, and the licence is checked again there.

## 6d. Two repos, same code (one private, one public)

1. On GitHub create **two** repositories with the same content: one **Private** (e.g. `shorts-private`) and one **Public** (e.g. `shorts-public`). Upload the unzipped project to each (include `.github/`, `docs/`, `netlify/`, `config/`).
2. **Secrets in each repo** (Settings → Secrets and variables → Actions): `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `YOUTUBE_API_KEY`, and optionally the AI keys, `YT_COOKIES`, `DASHBOARD_URL`, `RUNNER_SECRET`. `YT_REFRESH_TOKEN` and `GDRIVE_REFRESH_TOKEN` are written to **both** repos automatically by **Connect YouTube** / **Connect Google Drive**.
3. **Fine-grained token**: Repository access → **Only select repositories** → both repos. Permissions: **Actions: Read and write** (start runs, list and delete artifacts), **Contents: Read and write**, **Secrets: Read and write**. Put it in Netlify as `GITHUB_TOKEN`. (Optional: a separate `GITHUB_TOKEN_PUBLIC` for the public repo.)
4. **Netlify environment variables**: `GITHUB_REPO_PRIVATE=owner/shorts-private`, `GITHUB_REPO_PUBLIC=owner/shorts-public`. `GITHUB_REPO` can stay as a fallback for a single repo.
5. **Which repo runs daily**: Drive tab → **Daily automation runs on: Private repo (default) / Public repo**. The setting is saved to both repos' `config/autopilot.json` (`daily_runner`) and to `Clipper/.state/settings.json` in Drive. Scheduled runs in the other repo stop after a few seconds (before installing anything). Manual runs can use either repo.
6. **Manual creation → Run on**: Public repo = unlimited free Actions minutes, but its logs and artifacts can be seen by anyone on GitHub. Private repo = 2,000 free minutes a month.
7. Status, last runs per repo, minutes per repo and artifact usage per repo are shown on the Drive tab. The shared used-sources list (6c.10) makes sure the two repos never clip the same video.

---

## 7. Nothing needs your PC

| Step | Where |
| --- | --- |
| Google Cloud setup, secrets, Netlify deploy | Browser |
| Connect YouTube | Dashboard → Google → GitHub secret `YT_REFRESH_TOKEN` |
| Download, transcribe, render, upload to YouTube | GitHub Actions |
| Carry-over queue | Committed to the repo by the Action |
| Connect Google Drive | Dashboard → Google → GitHub secret `GDRIVE_REFRESH_TOKEN` |
| Daily/manual shorts to Google Drive | GitHub Actions |

---

## 8. Not verified live

No real Google sign-in, no real YouTube or Google Drive upload, no real artifact cleanup, no SponsorBlock/heatmap fetch on a real video, and no real GitHub Actions run were performed while building this (all tested with mocks). After setup, use **Run now** once and check YouTube Studio.

---

## Appendix: Postiz (optional alternative, not required)

The code still contains a Postiz client. You do not need it. Postiz options stay hidden in the dashboard and the local UI unless `POSTIZ_API_KEY` is set. If you ever set that key and choose **Posting method: Postiz** in autopilot settings, posts go through Postiz instead of direct YouTube. If `via` is `postiz` but the key is missing, the run posts directly to YouTube.

Postiz docs: https://docs.postiz.com/public-api/introduction
