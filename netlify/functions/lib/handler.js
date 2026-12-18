/** Route /api/* for the Netlify dashboard. Secrets never go to the browser. */
"use strict";

const auth = require("./auth");
const gh = require("./github");
const store = require("./store");
const box = require("./crypto-box");
const ytcc = require("./youtube");
const dailyPlan = require("./daily-plan");
const gdrive = require("./gdrive");

function json(status, body, extraHeaders) {
  return {
    statusCode: status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...(extraHeaders || {}) },
    body: JSON.stringify(body),
  };
}

function pathOf(event) {
  const raw = event.path || event.rawUrl || "";
  const u = raw.startsWith("http") ? new URL(raw) : new URL(raw, "https://example.com");
  // Netlify gives the query string in rawUrl / queryStringParameters, not in event.path
  if (event.rawUrl && event.rawUrl.includes("?")) {
    try { for (const [k, v] of new URL(event.rawUrl).searchParams) if (!u.searchParams.has(k)) u.searchParams.set(k, v); } catch { /* ignore */ }
  }
  for (const [k, v] of Object.entries(event.queryStringParameters || {})) {
    if (v != null && !u.searchParams.has(k)) u.searchParams.set(k, String(v));
  }
  let p = u.pathname.replace("/.netlify/functions/api", "/api");
  if (!p.startsWith("/api")) p = "/api" + (p.startsWith("/") ? p : "/" + p);
  return { path: p.replace(/\/+$/, "") || "/api", url: u };
}

function readBody(event) {
  if (!event.body) return {};
  const raw = event.isBase64Encoded ? Buffer.from(event.body, "base64").toString("utf8") : event.body;
  try { return JSON.parse(raw); } catch { return { _raw: raw }; }
}

function qs(url, name, fallback) {
  const v = url.searchParams.get(name);
  return v == null || v === "" ? fallback : v;
}

async function handle(event) {
  const { path, url } = pathOf(event);
  const method = (event.httpMethod || event.method || "GET").toUpperCase();

  try {
    if (path === "/api/login" && method === "POST") {
      const body = readBody(event);
      const { header } = auth.login(body.password, auth.clientIp(event));
      return json(200, { ok: true }, { "Set-Cookie": header });
    }
    if (path === "/api/logout" && method === "POST") {
      return json(200, { ok: true }, { "Set-Cookie": auth.logoutHeader() });
    }
    if (path === "/api/session" && method === "GET") {
      const s = auth.sessionFrom(event);
      return json(s ? 200 : 401, { ok: !!s });
    }

    // Runner hooks — shared secret, not the user session
    if (path === "/api/runner-status" && method === "POST") {
      if (!auth.runnerOk(event)) return json(401, { error: "runner secret missing or wrong" });
      const body = readBody(event);
      const blobs = await store.getStore("status");
      const id = body.job_id || body.id || "latest";
      await blobs.set(id, { ...body, received_at: new Date().toISOString() });
      return json(200, { ok: true });
    }
    if (path === "/api/runner-cookies" && method === "GET") {
      if (!auth.runnerOk(event)) return json(401, { error: "runner secret missing or wrong" });
      const blobs = await store.getStore("secrets");
      const enc = await blobs.get("yt-cookies", { type: "text" });
      if (!enc) return json(404, { error: "no cookies saved" });
      return { statusCode: 200, headers: { "Content-Type": "text/plain; charset=utf-8" }, body: box.decrypt(enc) };
    }

    if (path === "/api/runner-drive-token" && method === "GET") {
      // Fallback only. Primary path: Connect Google Drive writes the GDRIVE_REFRESH_TOKEN GitHub secret.
      if (!auth.runnerOk(event)) return json(401, { error: "runner secret missing or wrong" });
      const blobs = await store.getStore("secrets");
      const enc = await blobs.get("gdrive-refresh-token", { type: "text" });
      if (!enc) return json(404, { error: "no Google Drive refresh token saved" });
      return { statusCode: 200, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" }, body: box.decrypt(enc) };
    }

    if (path === "/api/runner-youtube-token" && method === "GET") {
      // Fallback only. Primary path: dashboard Connect writes the YT_REFRESH_TOKEN GitHub secret.
      if (!auth.runnerOk(event)) return json(401, { error: "runner secret missing or wrong" });
      const blobs = await store.getStore("secrets");
      const enc = await blobs.get("yt-refresh-token", { type: "text" });
      if (!enc) return json(404, { error: "no YouTube refresh token saved" });
      return { statusCode: 200, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" }, body: box.decrypt(enc) };
    }

    auth.requireSession(event);

    if (path === "/api/status" && method === "GET") {
      return json(200, {
        ok: true,
        repo: gh.repoName(gh.primaryKey()) || "",
        repos: repoList(),
        postiz: Boolean(process.env.POSTIZ_API_KEY),
        youtube_api: Boolean(process.env.YOUTUBE_API_KEY),
        youtube_oauth: Boolean(process.env.GOOGLE_CLIENT_ID && process.env.GOOGLE_CLIENT_SECRET),
        github: Boolean(process.env.GITHUB_TOKEN),
        drive_connected: await driveConnected(),
        dashboard_url_set: Boolean(process.env.URL || process.env.DASHBOARD_URL),
      });
    }

    if (path === "/api/create" && method === "POST") {
      const body = readBody(event);
      const inputs = {
        job_id: String(body.job_id || `job-${Date.now()}`),
        source_url: String(body.source_url || body.url || ""),
        upload_id: String(body.upload_id || ""),
        settings_json: JSON.stringify(body.settings || body.settings_json || body),
        autopilot: body.autopilot ? "true" : "false",
      };
      const workflow = body.autopilot ? "daily-shorts.yml" : "create-shorts.yml";
      // Autopilot "Run now" uses create-shorts with autopilot=true so inputs are consistent
      const run = await gh.withRepo(body.repo, () => gh.dispatch(body.force_daily ? "daily-shorts.yml" : "create-shorts.yml",
                                    body.force_daily ? {
                                      source: (body.settings && body.settings.source) || "cc",
                                      topics: (body.settings && body.settings.topics) || "",
                                      preset: (body.settings && body.settings.preset) || "",
                                      clips: String((body.settings && body.settings.clips) || ""),
                                      dry_run: body.dry_run ? "true" : "false",
                                    } : inputs));
      return json(200, { ok: true, run: { ...run, repo_key: gh.keyFor(body.repo) }, job_id: inputs.job_id, workflow });
    }

    if (path === "/api/runs" && method === "GET") {
      const wf = qs(url, "workflow", "");
      const key = gh.keyFor(qs(url, "repo", ""));
      const runs = await gh.withRepo(key, () => gh.listRuns(wf || undefined));
      return json(200, { runs: runs.map(r => ({ ...r, repo_key: key })) });
    }
    if (path.startsWith("/api/runs/") && method === "GET") {
      const id = path.split("/")[3];
      const rk = gh.keyFor(qs(url, "repo", ""));
      if (path.endsWith("/jobs")) return json(200, { jobs: await gh.withRepo(rk, () => gh.jobs(id)) });
      if (path.endsWith("/artifacts")) return json(200, { artifacts: await gh.withRepo(rk, () => gh.artifacts(id)) });
      const run = await gh.withRepo(rk, () => gh.getRun(id));
      let live = null;
      try {
        const blobs = await store.getStore("status");
        live = await blobs.get(qs(url, "job_id", "latest"), { type: "json" });
      } catch { /* no live status yet */ }
      return json(200, { run, live });
    }
    if (path.startsWith("/api/runs/") && path.endsWith("/cancel") && method === "POST") {
      const id = path.split("/")[3];
      return json(200, await gh.withRepo(qs(url, "repo", ""), () => gh.cancelRun(id)));
    }

    if (path === "/api/artifacts/download" && method === "GET") {
      const id = qs(url, "id", "");
      if (!id) return json(400, { error: "missing artifact id" });
      // 302 to GitHub's short-lived URL would leak the token if we appended it.
      // Instead stream is too heavy; return a dashboard-proxied note. The UI links to
      // /api/artifacts/download?id= which we fetch with the token and bounce as a zip.
      const r = await gh.withRepo(qs(url, "repo", ""), async () => fetch(`https://api.github.com/repos/${gh.repo()}/actions/artifacts/${id}/zip`, {
        headers: { Authorization: `Bearer ${gh.token()}`, Accept: "application/vnd.github+json", "User-Agent": "shorts-clip-creator-dashboard" },
        redirect: "manual",
      }));
      const loc = r.headers.get("location");
      if (loc && !loc.includes("github.com") === false) {
        // Redirect the *browser* to GitHub's expiring signed URL (no token in the URL we log).
        return { statusCode: 302, headers: { Location: loc, "Cache-Control": "no-store" }, body: "" };
      }
      if (r.status >= 300 && r.status < 400 && loc) {
        return { statusCode: 302, headers: { Location: loc, "Cache-Control": "no-store" }, body: "" };
      }
      return json(r.status, { error: "Could not get the artifact download link." });
    }

    if (path === "/api/upload-init" && method === "POST") {
      const body = readBody(event);
      const size = +(body.size || 0);
      const MAX = +(process.env.MAX_UPLOAD_MB || 200) * 1024 * 1024;
      if (size > MAX) return json(400, { error: `File is too large (limit ${Math.round(MAX / 1024 / 1024)} MB). Upload a smaller file, or paste a YouTube link instead.` });
      const id = `up_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      const blobs = await store.getStore("uploads");
      await blobs.set(id + ".meta", { id, name: body.name || "source.mp4", size, received: 0, created: new Date().toISOString() });
      return json(200, { id, max: MAX });
    }
    if (path === "/api/upload-chunk" && method === "PUT") {
      const id = qs(url, "id", "");
      const offset = +(qs(url, "offset", "0"));
      if (!id) return json(400, { error: "missing id" });
      const blobs = await store.getStore("uploads");
      const meta = await blobs.get(id + ".meta", { type: "json" });
      if (!meta) return json(404, { error: "unknown upload" });
      const raw = event.isBase64Encoded ? Buffer.from(event.body, "base64") : Buffer.from(event.body || "", "binary");
      const prev = (await blobs.get(id, { type: "arrayBuffer" }).catch(() => null)) || Buffer.alloc(0);
      const prevBuf = Buffer.isBuffer(prev) ? prev : Buffer.from(prev || []);
      const next = Buffer.concat([
        prevBuf.subarray(0, offset),
        raw,
        prevBuf.subarray(Math.max(offset + raw.length, prevBuf.length)),
      ].filter((b) => b && b.length));
      // simpler: if offset is prev length, append
      let out;
      if (offset === prevBuf.length) out = Buffer.concat([prevBuf, raw]);
      else {
        out = Buffer.alloc(Math.max(prevBuf.length, offset + raw.length));
        prevBuf.copy(out, 0);
        raw.copy(out, offset);
      }
      await blobs.set(id, out);
      meta.received = out.length;
      await blobs.set(id + ".meta", meta);
      return json(200, { id, received: out.length });
    }

    if (path === "/api/postiz" && method === "GET") {
      const root = postizRoot();
      const key = process.env.POSTIZ_API_KEY;
      if (!key) return json(200, { configured: false, channels: [], message: "POSTIZ_API_KEY is not set on the Netlify site." });
      const res = await fetch(`${root}/integrations`, { headers: { Authorization: key } });
      const data = await res.json().catch(() => []);
      if (!res.ok) return json(502, { error: "Postiz could not list channels." });
      const channels = (Array.isArray(data) ? data : data.integrations || []).map((c) => ({
        id: c.id, name: c.name, identifier: c.identifier, picture: c.picture,
      }));
      return json(200, { configured: true, channels });
    }
    if (path === "/api/postiz/post" && method === "POST") {
      return json(400, { error: "Posting is done on the GitHub runner after you click Post (the file is too large for a Netlify function). Queue it from the Library after a run, or use Run now / Autopilot with via=postiz." });
    }

    if (path === "/api/cc-preview" && method === "GET") {
      const used = await usedVideoIds();
      const blocklist = (qs(url, "blocklist", "") || "").split(/[\s,]+/).filter(Boolean);
      const res = await ytcc.candidates({
        topics: qs(url, "topics", ""),
        language: qs(url, "language", ""),
        region: qs(url, "region", ""),
        min_views: qs(url, "min_views", 50000),
        window_days: qs(url, "window_days", 30),
        min_minutes: qs(url, "min_minutes", 3),
        max_minutes: qs(url, "max_minutes", 90),
        blocklist,
        used: qs(url, "include_used", "") === "1" ? [] : [...used],
      });
      if (qs(url, "include_used", "") === "1") {
        for (const v of (res && res.videos) || []) {
          if (used.has(v.id)) { v.used = true; v.used_on = (used.dates || {})[v.id] || ""; }
        }
      }
      return json(200, res);
    }

    if (path === "/api/repos" && method === "GET") {
      return json(200, await reposStatus());
    }
    if (path === "/api/artifacts-usage" && method === "GET") {
      return json(200, { repos: await artifactsUsage() });
    }
    if (path === "/api/artifacts-clear" && method === "POST") {
      const body = readBody(event);
      const want = String(body.repo || "both").toLowerCase();
      const keepPending = body.keep_pending !== false;
      const keys = gh.repoKeys().filter(k => want === "both" || k === want || (k === "single" && want === "private"));
      if (!keys.length) return json(400, { error: "That repo is not configured on the Netlify site." });
      const results = [];
      for (const k of keys) results.push(await gh.withRepo(k, () => clearArtifacts(k, keepPending)));
      return json(200, { ok: results.every(r => r.ok), keep_pending: keepPending, results,
                         deleted: results.reduce((a, r) => a + r.deleted, 0),
                         freed_bytes: results.reduce((a, r) => a + r.freed_bytes, 0) });
    }

    if (path === "/api/automation-status" && method === "GET") {
      const f = await gh.getFile("config/autopilot.json") || await gh.getFile("config/autopilot.json.example");
      let config = {};
      if (f && f.text) try { config = JSON.parse(f.text); } catch { config = {}; }
      config = dailyPlan.normalizeConfig(config, {});
      const out = {
        uploads_enabled: config.uploads_enabled,
        shorts_per_day: config.shorts_per_day,
        daily_uploads: config.daily_uploads,
        next_run_ist: dailyPlan.nextDailyRunIST(),
        config,
      };
      try {
        const runs = await gh.listRuns("daily-shorts.yml", 10);
        const r = (runs || [])[0];
        if (r) out.last_run = { id: r.id, status: r.status, conclusion: r.conclusion, event: r.event,
                                created_at: r.created_at, ist: dailyPlan.toIST(r.created_at) };
      } catch (e) {
        out.last_run_error = "Could not list workflow runs (the GitHub token may lack Actions: read).";
      }
      return json(200, out);
    }

    if (path === "/api/autopilot-config" && method === "GET") {
      const f = await gh.getFile("config/autopilot.json");
      let config = {};
      if (f && f.text) {
        try { config = JSON.parse(f.text); } catch { config = {}; }
      } else {
        const ex = await gh.getFile("config/autopilot.json.example");
        if (ex && ex.text) try { config = JSON.parse(ex.text); } catch { config = {}; }
      }
      if (!config.source) config.source = "cc";
      config = dailyPlan.normalizeConfig(config, {});
      return json(200, { config, sha: f && f.sha });
    }
    if (path === "/api/autopilot-config" && (method === "POST" || method === "PUT")) {
      const body = readBody(event);
      const cur = await gh.getFile("config/autopilot.json");
      let config = {};
      if (cur && cur.text) try { config = JSON.parse(cur.text); } catch { config = {}; }
      const incoming = body.config || body;
      config = { ...config, ...incoming };
      if (!config.source) config.source = "cc";
      config = dailyPlan.normalizeConfig(config, incoming);
      await gh.putFile("config/autopilot.json", JSON.stringify(config, null, 2) + "\n",
                       "chore: update autopilot settings [skip ci]", cur && cur.sha);
      const synced = await syncSharedKeys(incoming, config);
      let shared = null;
      if (incoming.daily_runner !== undefined) shared = await writeSharedRunner(config.daily_runner);
      return json(200, { config, synced_repos: synced, shared_drive_setting: shared });
    }

    if (path === "/api/history" && method === "GET") {
      const f = await gh.getFile("state/posted.json");
      let items = [];
      if (f && f.text) {
        try {
          const d = JSON.parse(f.text);
          items = d.videos || d.posts || (Array.isArray(d) ? d : []);
        } catch { items = []; }
      }
      return json(200, { items });
    }

    if (path === "/api/cookies" && method === "POST") {
      const body = readBody(event);
      const text = body.cookies || body.text || body._raw || "";
      if (!String(text).includes("#") && !String(text).toLowerCase().includes("cookie")) {
        // Netscape cookies.txt usually starts with a comment or has tab-separated fields; still accept raw
      }
      if (!String(text).trim()) return json(400, { error: "Paste the contents of cookies.txt." });
      const blobs = await store.getStore("secrets");
      await blobs.set("yt-cookies", box.encrypt(String(text)));
      let github = null;
      if (body.sync_github !== false) {
        try { github = await setSecretEverywhere("YT_COOKIES", String(text)); }
        catch (e) { github = { ok: false, error: e.message }; }
      }
      return json(200, { ok: true, saved: "blob", github });
    }

    if (path === "/api/drive-status" && method === "GET") {
      // Settings, state and runs come from the repo that runs the daily automation.
      const dk = await dailyRunnerKey();
      const d = JSON.parse((await gh.withRepo(dk, () => driveStatus(url))).body);
      d.daily_repo = dk;
      d.repos = repoList();
      d.repo_runs = {};
      for (const k of gh.repoKeys()) {
        try {
          const runs = await gh.withRepo(k, () => gh.listRuns("daily-drive.yml", 5));
          const r = (runs || [])[0];
          if (r) d.repo_runs[k] = { id: r.id, status: r.status, conclusion: r.conclusion, event: r.event,
                                   html_url: r.html_url, ist: dailyPlan.toIST(r.created_at) };
        } catch { /* token may lack access to that repo */ }
      }
      d.minutes_by_repo = await minutesByRepo();
      d.artifacts = await artifactsUsage();
      return json(200, d);
    }

    if (path === "/api/drive-lookup" && method === "GET") {
      const link = String(qs(url, "url", "") || "").trim();
      if (!link || link.length > 500) return json(400, { error: "Paste a YouTube link." });
      const id = ytcc.videoIdFrom(link);
      if (!id) return json(400, { error: "That is not a valid YouTube video link. Use a watch, youtu.be or shorts link." });
      const v = await ytcc.lookup(id);
      if (!v) return json(404, { error: "That video was not found (it may be private or deleted).", video_id: id });
      try {
        const used = await usedVideoIds();
        if (used.has(id)) { v.used = true; v.used_on = (used.dates || {})[id] || ""; }
      } catch { /* badge only */ }
      if (!v.creative_commons) {
        v.error = `This video is not Creative Commons (licence: ${v.license === "youtube" ? "standard YouTube licence" : (v.license || "unknown")}). Only Creative Commons videos can be used.`;
      } else if (v.privacy && v.privacy !== "public" && v.privacy !== "unlisted") {
        v.error = "This video is not available (private).";
      }
      return json(200, { ok: !v.error, video: v });
    }

    if (path === "/api/drive-manual" && method === "POST") {
      const body = readBody(event);
      const raw = Array.isArray(body.video_ids) ? body.video_ids : String(body.video_ids || "").split(/[\s,]+/);
      const links = Array.isArray(body.links) ? body.links : String(body.links || "").split(/\s+/).filter(Boolean);
      const parsed = [];
      for (const x of [...raw, ...links]) {
        const t = String(x).trim();
        if (!t) continue;
        const id = ytcc.videoIdFrom(t);
        if (!id) {
          if (links.includes(x) || /[\/.]|^https?:/i.test(t)) {
            return json(400, { error: `Not a valid YouTube video link: ${t.slice(0, 80)}` });
          }
          continue;   // stray text among ids is dropped, as before
        }
        parsed.push(id);
      }
      const ids = [...new Set(parsed)].slice(0, 10);
      if (!ids.length) return json(400, { error: "Choose one or more videos." });
      if (links.length) {
        // Pasted links: verify the licence here too (the workflow re-checks it as well).
        for (const id of [...new Set(links.map(l => ytcc.videoIdFrom(l)).filter(Boolean))]) {
          const v = await ytcc.lookup(id);
          if (!v) return json(400, { error: `Video ${id} was not found (it may be private or deleted).` });
          if (!v.creative_commons) return json(400, { error: `"${v.title}" is not Creative Commons. Only Creative Commons videos can be used.` });
        }
      }
      const count = Math.max(1, Math.min(50, parseInt(body.count, 10) || 9));
      const rk = gh.keyFor(body.repo || "");
      const run = await gh.withRepo(rk, () => gh.dispatch("daily-drive.yml", {
        mode: "manual", video_ids: ids.join(","), count: String(count),
        job_id: String(body.job_id || `manual-${Date.now()}`).replace(/[^\w-]/g, "").slice(0, 40),
      }));
      const date = dailyPlan.istDate();
      return json(200, { ok: true, run: { ...run, repo_key: rk }, repo_key: rk, video_ids: ids, count,
                         drive_path: `Clipper/${date}/ManualCreation` });
    }

    if (path === "/api/drive-oauth/start" && method === "GET") {
      const id = process.env.GOOGLE_CLIENT_ID;
      const redir = `${publicUrl(event)}/api/youtube-oauth/callback`;
      if (!id || !process.env.GOOGLE_CLIENT_SECRET) {
        return json(400, { error: "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET on the Netlify site first (see docs/AUTOMATION.md).", redirect_url: redir });
      }
      // Same redirect URL as Connect YouTube (no extra URI to register); a signed state marks it as Drive.
      const state = auth.sign({ purpose: "drive", exp: Date.now() + 10 * 60 * 1000 });
      return { statusCode: 302, headers: { Location: gdrive.authUrl(id, redir, state) }, body: "" };
    }

    if (path === "/api/youtube-oauth/start" && method === "GET") {
      const id = process.env.GOOGLE_CLIENT_ID;
      if (!id) {
        return json(400, {
          error: "Direct YouTube is not configured. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET (web OAuth client, redirect URL below) on the Netlify site (see docs/AUTOMATION.md).",
          redirect_url: `${publicUrl(event)}/api/youtube-oauth/callback`,
          direct_youtube_configured: false,
        });
      }
      const redir = `${publicUrl(event)}/api/youtube-oauth/callback`;
      const u = new URL("https://accounts.google.com/o/oauth2/v2/auth");
      u.searchParams.set("client_id", id);
      u.searchParams.set("redirect_uri", redir);
      u.searchParams.set("response_type", "code");
      u.searchParams.set("access_type", "offline");
      u.searchParams.set("prompt", "consent");
      u.searchParams.set("scope", "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly");
      return { statusCode: 302, headers: { Location: u.toString() }, body: "" };
    }
    if (path === "/api/youtube-oauth/callback" && method === "GET") {
      const code = qs(url, "code", "");
      if (!code) return json(400, { error: "Google did not return a code." });
      const redir = `${publicUrl(event)}/api/youtube-oauth/callback`;
      const res = await fetch("https://oauth2.googleapis.com/token", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({
          code,
          client_id: process.env.GOOGLE_CLIENT_ID,
          client_secret: process.env.GOOGLE_CLIENT_SECRET,
          redirect_uri: redir,
          grant_type: "authorization_code",
        }),
      });
      const data = await res.json();
      if (!data.refresh_token) return json(400, { error: "Google did not return a refresh token. Try Connect again and accept the prompt." });
      const blobs = await store.getStore("secrets");
      const stateTok = qs(url, "state", "");
      const st = stateTok ? auth.verify(stateTok) : null;
      if (stateTok && !(st && st.purpose === "drive")) return json(400, { error: "Sign-in link expired. Press Connect Google Drive again." });
      if (st && st.purpose === "drive") {
        await blobs.set("gdrive-refresh-token", box.encrypt(data.refresh_token));
        const gres = await setSecretEverywhere("GDRIVE_REFRESH_TOKEN", data.refresh_token);
        return { statusCode: 302, headers: { Location: `/?drive=connected&github_secret=${gres && gres.ok ? "1" : "0"}` }, body: "" };
      }
      await blobs.set("yt-refresh-token", box.encrypt(data.refresh_token));
      const github = await setSecretEverywhere("YT_REFRESH_TOKEN", data.refresh_token);
      const ghOk = github && github.ok ? "1" : "0";
      return {
        statusCode: 302,
        headers: { Location: `/?youtube=connected&github_secret=${ghOk}` },
        body: "",
      };
    }

    return json(404, { error: `Unknown API path ${path}` });
  } catch (e) {
    const status = e.statusCode || 500;
    return json(status, { error: e.message || "Server error" });
  }
}

function postizRoot() {
  let u = (process.env.POSTIZ_API_URL || "https://api.postiz.com").replace(/\/+$/, "");
  if (!u.endsWith("/public/v1")) u += "/public/v1";
  return u;
}

function publicUrl(event) {
  if (process.env.DASHBOARD_URL) return process.env.DASHBOARD_URL.replace(/\/+$/, "");
  if (process.env.URL) return process.env.URL.replace(/\/+$/, "");
  const proto = event.headers["x-forwarded-proto"] || "https";
  const host = event.headers.host || event.headers.Host;
  return `${proto}://${host}`;
}

async function driveConnected() {
  try {
    const blobs = await store.getStore("secrets");
    return Boolean(await blobs.get("gdrive-refresh-token", { type: "text" }));
  } catch { return false; }
}

async function usedVideoIds() {
  const ids = new Set();
  const dates = {};
  const readRepo = async () => {
    try {
      const f = await gh.getFile("state/posted.json");
      if (f && f.text) {
        const d = JSON.parse(f.text);
        for (const v of d.videos || []) {
          const id = v.video_id || v.id;
          if (id) { ids.add(id); dates[id] = dates[id] || istDay(v.picked_at || v.at || v.date || v.created_at || ""); }
        }
        for (const x of d.video_ids || []) ids.add(String(x));
      }
    } catch { /* first run */ }
  };
  const keys = gh.repoKeys();
  for (const k of keys) await gh.withRepo(k, readRepo);
  if (!keys.length) await readRepo();
  try {
    const refresh = await driveRefresh();
    if (refresh) {
      const sh = await gdrive.sharedState(refresh);
      for (const [id, day] of Object.entries((sh && sh.used) || {})) { ids.add(id); if (day) dates[id] = day; }
    }
  } catch { /* Drive not connected or unreadable: repo state still applies */ }
  ids.dates = dates;
  return ids;
}

function istDay(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return /^\d{2}-\d{2}-\d{4}$/.test(String(iso)) ? String(iso) : "";
  return new Date(d.getTime() + 330 * 60000).toISOString().slice(0, 10).split("-").reverse().join("-");
}

function repoList() {
  return gh.repoKeys().map(k => ({ key: k, repo: gh.repoName(k), public: k === "public" }));
}

async function reposStatus() {
  const daily = await dailyRunnerKey();
  return { repos: repoList(), two_repos: gh.twoRepos(), primary: gh.primaryKey(), daily_repo: daily };
}

const SHARED_KEYS = ["drive_enabled", "drive_daily_count", "drive_language", "drive_language_mode", "artifact_mode", "keep_artifacts", "artifact_budget_mb",
  "runner_whisper_model", "drive_max_minutes", "daily_runner", "uploads_enabled", "shorts_per_day", "clips",
  "per_day", "daily_uploads", "post_window_start", "post_window_end", "times", "times_manual", "topics",
  "language", "region", "min_views", "window_days", "min_minutes", "max_minutes", "blocklist", "preset"];

/** Copy the settings the user just changed into the other repo(s), so both repos behave the same. */
async function syncSharedKeys(incoming, config) {
  const keys = Object.keys(incoming || {}).filter(k => SHARED_KEYS.includes(k));
  const out = {};
  if (!keys.length) return out;
  for (const k of gh.repoKeys()) {
    if (k === gh.primaryKey()) continue;
    try {
      await gh.withRepo(k, async () => {
        const cur = await gh.getFile("config/autopilot.json");
        let c = {};
        if (cur && cur.text) try { c = JSON.parse(cur.text); } catch { c = {}; }
        for (const key of keys) c[key] = config[key];
        c = dailyPlan.normalizeConfig(c, {});
        await gh.putFile("config/autopilot.json", JSON.stringify(c, null, 2) + "\n",
                         "chore: sync dashboard settings [skip ci]", cur && cur.sha);
      });
      out[k] = true;
    } catch { out[k] = false; }
  }
  return out;
}

async function driveRefresh() {
  try {
    const blobs = await store.getStore("secrets");
    const enc = await blobs.get("gdrive-refresh-token", { type: "text" });
    return enc ? box.decrypt(enc) : "";
  } catch { return ""; }
}

async function writeSharedRunner(value) {
  const refresh = await driveRefresh();
  if (!refresh) return false;
  try { return await gdrive.setSharedDailyRunner(refresh, value); } catch { return false; }
}

/** Repo key that runs the daily schedules: shared Drive setting, else config daily_runner, else private. */
async function dailyRunnerKey() {
  let runner = "";
  const refresh = await driveRefresh();
  if (refresh) {
    try { runner = ((await gdrive.sharedState(refresh)) || {}).daily_runner || ""; } catch { runner = ""; }
  }
  if (!runner) {
    try {
      const f = await gh.getFile("config/autopilot.json");
      if (f && f.text) runner = dailyPlan.normalizeConfig(JSON.parse(f.text), {}).daily_runner;
    } catch { /* default */ }
  }
  runner = runner === "public" ? "public" : "private";
  const keys = gh.repoKeys();
  if (keys.includes(runner)) return runner;
  return gh.primaryKey();
}

async function setSecretEverywhere(name, value) {
  const keys = gh.repoKeys();
  if (!keys.length) {
    try { return await gh.setSecret(name, value); } catch (e) { return { ok: false, error: e.message }; }
  }
  const repos = {};
  for (const k of keys) {
    try { await gh.withRepo(k, () => gh.setSecret(name, value)); repos[k] = true; }
    catch { repos[k] = false; }
  }
  return { ok: Object.values(repos).every(Boolean), repos };
}

async function listArtifactsAll() {
  const arts = [];
  for (let page = 1; page <= 10; page++) {
    const r = await gh.gh("GET", `/repos/${gh.repo()}/actions/artifacts?per_page=100&page=${page}`);
    const batch = (r.data && r.data.artifacts) || [];
    arts.push(...batch);
    if (batch.length < 100) break;
  }
  return arts;
}

async function pendingArtifacts() {
  try {
    const f = await gh.getFile("state/drive_state.json");
    const d = f && f.text ? JSON.parse(f.text) : {};
    return new Set((d.pending || []).map(p => p.artifact).filter(Boolean));
  } catch { return new Set(); }
}

async function artifactsUsage() {
  const out = {};
  for (const k of gh.repoKeys()) {
    try {
      const arts = (await gh.withRepo(k, listArtifactsAll)).filter(a => !a.expired);
      const pend = await gh.withRepo(k, pendingArtifacts);
      out[k] = { count: arts.length, bytes: arts.reduce((a, x) => a + (+x.size_in_bytes || 0), 0),
                 pending: arts.filter(a => pend.has(a.name)).length };
    } catch (e) {
      out[k] = { error: e.statusCode === 403 ? "The GitHub token needs Actions: read and write." : "Could not list artifacts." };
    }
  }
  return out;
}

async function clearArtifacts(k, keepPending) {
  const res = { repo_key: k, ok: true, deleted: 0, freed_bytes: 0, kept_pending: 0, failed: 0 };
  try {
    const arts = (await listArtifactsAll()).filter(a => !a.expired);
    const pend = keepPending ? await pendingArtifacts() : new Set();
    for (const a of arts) {
      if (pend.has(a.name)) { res.kept_pending++; continue; }
      try {
        await gh.gh("DELETE", `/repos/${gh.repo()}/actions/artifacts/${a.id}`);
        res.deleted++;
        res.freed_bytes += +a.size_in_bytes || 0;
      } catch { res.failed++; }
    }
    if (res.failed) res.ok = false;
  } catch (e) {
    res.ok = false;
    res.error = e.statusCode === 403 ? "The GitHub token needs Actions: read and write to delete artifacts." : "Could not list artifacts.";
  }
  return res;
}

async function minutesByRepo() {
  const out = {};
  for (const k of gh.repoKeys()) {
    try {
      out[k] = await gh.withRepo(k, async () => {
        const dir = await gh.getFile("state");
        const names = (Array.isArray(dir) ? dir : []).map(e => e.name).filter(n => /^minutes-[\w-]+\.json$/.test(n));
        const files = [];
        for (const n of names) {
          const f2 = await gh.getFile(`state/${n}`);
          if (f2 && f2.text) try { files.push(JSON.parse(f2.text)); } catch { /* skip */ }
        }
        return dailyPlan.minutesSummary(files);
      });
    } catch { out[k] = null; }
  }
  return out;
}

module.exports = { handle, json, pathOf, postizRoot };

async function driveStatus(url) {
    const f = await gh.getFile("config/autopilot.json") || await gh.getFile("config/autopilot.json.example");
    let config = {};
    if (f && f.text) try { config = JSON.parse(f.text); } catch { config = {}; }
    config = dailyPlan.normalizeConfig(config, {});
    let st = {};
    try { const s2 = await gh.getFile("state/drive_state.json"); if (s2 && s2.text) st = JSON.parse(s2.text); } catch { st = {}; }
    const date = qs(url, "date", "") || dailyPlan.istDate();
    const out = {
      connected: await driveConnected(),
      drive_enabled: config.drive_enabled,
      drive_daily_count: config.drive_daily_count,
      drive_language: config.drive_language === undefined ? "en" : config.drive_language,
      drive_language_mode: config.drive_language_mode || "declared",
      keep_artifacts: config.keep_artifacts,
      today: date,
      path_daily: `Clipper/${date}`,
      path_manual: `Clipper/${date}/ManualCreation`,
      next_run_ist: dailyPlan.nextDriveRunIST(),
      delivered: st.delivered || {},
      last: st.last || null,
      pending: (st.pending || []).map(p => ({ date: p.date, manual: !!p.manual, reason: p.reason || "" })),
      links: null,
    };
    try {
      const runs = await gh.listRuns("daily-drive.yml", 10);
      const r = (runs || [])[0];
      if (r) out.last_run = { id: r.id, status: r.status, conclusion: r.conclusion, event: r.event,
                              html_url: r.html_url, ist: dailyPlan.toIST(r.created_at) };
    } catch { out.last_run_error = "Could not list workflow runs."; }
    try {
      const dir = await gh.getFile("state");
      const names = (Array.isArray(dir) ? dir : []).map(e => e.name).filter(n => /^minutes-[\w-]+\.json$/.test(n));
      const files = [];
      for (const n of names) {
        const f2 = await gh.getFile(`state/${n}`);
        if (f2 && f2.text) try { files.push(JSON.parse(f2.text)); } catch { /* skip */ }
      }
      out.minutes = dailyPlan.minutesSummary(files);
    } catch { out.minutes = null; }
    out.artifact_mode = config.artifact_mode;
    out.daily_runner = config.daily_runner;
    if (out.connected && qs(url, "links", "1") !== "0") {
      try {
        const blobs = await store.getStore("secrets");
        const refresh = box.decrypt(await blobs.get("gdrive-refresh-token", { type: "text" }));
        out.links = await gdrive.folderLinks(refresh, date);   // links only; never the token
      } catch (e) { out.links_error = e.message; }
    }
    return json(200, out);
  }

