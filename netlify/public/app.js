const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s??"").replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

const EFFECTS = ["zoom","shake","flash","beat zoom","whoosh zoom","slow mo","glitch","rgb split","film grain","blur-in","light leak","vignette","speed ramp","punch zoom"];

async function api(path, opts={}) {
  const r = await fetch(path, {
    credentials: "same-origin",
    headers: {"Content-Type":"application/json", ...(opts.headers||{})},
    ...opts,
    body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body,
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || d.detail || ("Error " + r.status));
  return d;
}

function say(el, msg, bad) { if(!el) return; el.className = "kmsg " + (bad?"bad":"ok"); el.textContent = msg; }


function applyPostizVisibility(enabled) {
  window.POSTIZ_ENABLED = !!enabled;
  document.querySelectorAll(".postiz-only").forEach(el => {
    el.hidden = !enabled;
    if (el.tagName === "OPTION") el.disabled = !enabled;
  });
  const sel = $("#avia");
  if (sel && !enabled && sel.value === "postiz") sel.value = "youtube";
}

async function boot() {
  try {
    await api("/api/session");
    $("#gate").classList.add("hidden");
    $("#app").classList.remove("hidden");
    initApp();
  } catch {
    $("#gate").classList.remove("hidden");
    $("#app").classList.add("hidden");
  }
}

$("#signin").onclick = async () => {
  say($("#gmsg"), "Signing in…");
  try {
    await api("/api/login", {method:"POST", body:{password: $("#pw").value}});
    $("#pw").value = "";
    boot();
  } catch (e) { say($("#gmsg"), e.message, 1); }
};
$("#pw").addEventListener("keydown", e => { if (e.key==="Enter") $("#signin").click(); });
$("#signout").onclick = async () => { await api("/api/logout", {method:"POST"}).catch(()=>{}); boot(); };

function tab(t) {
  $$(".tabs button").forEach(b => b.classList.toggle("on", b.dataset.tab===t));
  ["create","find","auto","drive","lib","set"].forEach(id => {
    const el = $("#tab-"+id);
    if (el) el.classList.toggle("hidden", id!==t);
  });
  if (t==="auto") loadAuto();
  if (t==="drive") loadDrive();
  if (t==="lib") loadLib();
  if (t==="set") loadSettings();
  location.hash = t==="create" ? "" : t;
}
$$(".tabs button").forEach(b => b.onclick = () => tab(b.dataset.tab));

const FX = $("#fxgrid");
if (FX) FX.innerHTML = EFFECTS.map(n => `<label><input type=checkbox class=fxi value="${esc(n)}">${esc(n)}</label>`).join("");

function collectSettings() {
  return {
    url: $("#url").value.trim(),
    start_time: $("#start").value.trim(),
    end_time: $("#end").value.trim(),
    clips: $("#clips").value.trim(),
    num_clips: $("#clips").value.trim(),
    min_len: $("#minlen").value,
    max_len: $("#maxlen").value,
    preset: $("#preset").value,
    crop: $("#crop").value,
    caption_style: $("#capstyle").value,
    caption_color: $("#capcolor").value,
    caption_mode: $("#capmode").value,
    caption_lang: $("#caplang").value,
    emoji: $("#emoji").checked,
    cut_strength: $("#cut").value,
    effects_list: $$(".fxi:checked").map(x => x.value),
    broll: $("#broll").checked,
    retention: $("#retention").checked,
    music: $("#music").value.trim(),
    watermark: $("#wm").value.trim(),
    end_card: $("#endcard").value.trim(),
    no_cover: !$("#cover").checked,
    batch: $("#batch").value.trim(),
    via: ($("#avia") && $("#avia").value) || "youtube",
  };
}

let CURRENT_RUN = null, UPLOAD_ID = "";

async function uploadFile(file) {
  const init = await api("/api/upload-init", {method:"POST", body:{name:file.name, size:file.size}});
  const chunk = 4 * 1024 * 1024;
  let offset = 0;
  while (offset < file.size) {
    const blob = file.slice(offset, offset + chunk);
    const buf = await blob.arrayBuffer();
    const r = await fetch(`/api/upload-chunk?id=${encodeURIComponent(init.id)}&offset=${offset}`, {
      method: "PUT", credentials: "same-origin",
      headers: {"Content-Type":"application/octet-stream"},
      body: buf,
    });
    const d = await r.json().catch(()=>({}));
    if (!r.ok) throw new Error(d.error || "Upload failed");
    offset = d.received || (offset + blob.size);
    say($("#cmsg"), `Uploaded ${Math.min(100, Math.round(offset/file.size*100))}%…`);
  }
  return init.id;
}

$("#go").onclick = async () => {
  const m = $("#cmsg");
  try {
    const s = collectSettings();
    UPLOAD_ID = "";
    const f = $("#file").files[0];
    if (f) {
      say(m, "Uploading the file to dashboard storage (the runner will download it)…");
      UPLOAD_ID = await uploadFile(f);
    }
    if (!s.url && !UPLOAD_ID && !s.batch) throw new Error("Paste a link, upload a file, or use Autopilot.");
    const lines = (s.batch||"").split(/\n/).map(x=>x.trim()).filter(Boolean);
    const body = { settings: s, source_url: s.url, upload_id: UPLOAD_ID, autopilot: false };
    if (lines.length > 1) body.settings.batch_lines = lines;
    say(m, "Starting a GitHub Actions run…");
    const d = await api("/api/create", {method:"POST", body});
    CURRENT_RUN = d.run && d.run.id;
    $("#runbox").classList.remove("hidden");
    say(m, "Run queued. This computer can be closed; progress is on GitHub Actions.");
    pollRun();
  } catch (e) { say(m, e.message, 1); }
};

async function pollRun() {
  if (!CURRENT_RUN) return;
  try {
    const d = await api("/api/runs/" + CURRENT_RUN);
    const st = (d.live && (d.live.detail || d.live.stage)) || (d.run && (d.run.status + (d.run.conclusion? " · "+d.run.conclusion:""))) || "running";
    $("#rstage").textContent = st;
    const frac = (d.live && d.live.frac) || (d.run && d.run.status==="completed" ? 1 : 0.15);
    $("#rbar").style.width = Math.round(frac*100) + "%";
    if (d.run && d.run.status === "completed") {
      say($("#cmsg"), d.run.conclusion==="success" ? "Finished. Open Library to download the artifact." : "The run ended: "+d.run.conclusion, d.run.conclusion!=="success");
      return;
    }
  } catch (e) { $("#rstage").textContent = e.message; }
  setTimeout(pollRun, 8000);
}
$("#rcancel").onclick = async () => {
  if (!CURRENT_RUN) return;
  try { await api("/api/runs/"+CURRENT_RUN+"/cancel", {method:"POST"}); say($("#cmsg"), "Cancel requested."); }
  catch (e) { say($("#cmsg"), e.message, 1); }
};

$("#ccgo").onclick = async () => {
  const box = $("#cfind");
  box.textContent = "Searching…";
  try {
    const q = $("#ccq").value.trim();
    const d = await api("/api/cc-preview?topics="+encodeURIComponent(q));
    renderCands(box, d);
  } catch (e) { box.textContent = e.message; }
};

function autoBody() {
  return {
    source: $("#asrc").value, topics: $("#atopics").value, language: $("#alang").value, region: $("#aregion").value,
    min_views: +$("#aminv").value, window_days: +$("#awin").value, min_minutes: +$("#aminm").value, max_minutes: +$("#amaxm").value,
    pick: $("#apick").value, shorts_per_day: Math.max(1, Math.min(50, +$("#aspd").value || 3)),
    clips: Math.max(1, Math.min(50, +$("#aspd").value || 3)),
    times: $("#atimes").value, times_manual: $("#atmanual").checked,
    post_window_start: $("#awstart").value || "08:00", post_window_end: $("#awend").value || "22:00",
    daily_uploads: Math.max(1, Math.min(200, +$("#auplim").value || 6)), preset: $("#apreset").value,
    blocklist: $("#ablk").value.split(/\n/).map(s=>s.trim()).filter(Boolean),
    skip_music: $("#askipm").checked, skip_title_filters: $("#askipm").checked, via: ($("#avia") && $("#avia").value) || "youtube",
  };
}
function fillAuto(c) {
  const set = (id,v) => { const el=$(id); if(!el||v==null) return; if(el.type==="checkbox") el.checked=!!v; else el.value=v; };
  set("#asrc", c.source||"cc"); set("#atopics", c.topics||""); set("#alang", c.language||"");
  set("#aregion", c.region||""); set("#aminv", c.min_views??50000); set("#awin", c.window_days??30);
  set("#aminm", c.min_minutes??3); set("#amaxm", c.max_minutes??90); set("#apick", c.pick||"viral");
  set("#aspd", c.shorts_per_day ?? c.clips ?? 3); set("#awstart", c.post_window_start||"08:00");
  set("#awend", c.post_window_end||"22:00"); set("#auplim", c.daily_uploads ?? 6);
  { const el=$("#atmanual"); if (el) el.checked = !!c.times_manual; } set("#atimes", Array.isArray(c.times)?c.times.join(", "): (c.times||"09:00, 13:00, 18:00"));
  set("#apreset", c.preset||""); set("#ablk", (c.blocklist||[]).join("\n")); set("#askipm", c.skip_music!==false);
  set("#avia", c.via || "youtube");
}
async function loadAuto() {
  try { const d = await api("/api/autopilot-config"); fillAuto(d.config||{}); refreshPlan(false); }
  catch (e) { say($("#amsg"), e.message, 1); }
  loadUploadState();
  try {
    const h = await api("/api/history");
    const box = $("#ahist");
    if (!h.items || !h.items.length) { box.textContent = "No posts recorded yet (state/posted.json in the repo)."; return; }
    box.innerHTML = h.items.slice().reverse().slice(0,40).map(it =>
      `<div class=chi><div class=t><b>${esc(it.title||it.video_id||"video")}</b><small>${esc(it.when||"")} · ${esc(it.source||"")} · ${esc(String((it.clips||[]).length))} clip(s)</small></div></div>`
    ).join("");
  } catch (e) { $("#ahist").textContent = e.message; }
}
$("#asave").onclick = async () => {
  say($("#amsg"), "Saving to config/autopilot.json in the repo…");
  try { await api("/api/autopilot-config", {method:"POST", body: autoBody()}); say($("#amsg"), "Saved. The daily Action will use these settings."); loadAuto(); }
  catch (e) { say($("#amsg"), e.message, 1); }
};
$("#apreview").onclick = async () => {
  say($("#amsg"), "Searching (a few YouTube API units; licence is verified on each video)…");
  try {
    const b = autoBody();
    const q = new URLSearchParams({
      topics:b.topics, language:b.language, region:b.region, min_views:b.min_views,
      window_days:b.window_days, min_minutes:b.min_minutes, max_minutes:b.max_minutes,
      blocklist:(b.blocklist||[]).join(","),
    });
    const d = await api("/api/cc-preview?"+q);
    say($("#amsg"), "Candidates updated.");
    renderCands($("#acands"), d);
  } catch (e) { say($("#amsg"), e.message, 1); }
};
$("#arun").onclick = async () => {
  if (!confirm("Start an autopilot run on GitHub Actions now? Your PC is not used.")) return;
  say($("#amsg"), "Starting…");
  try {
    const d = await api("/api/create", {method:"POST", body:{autopilot:true, settings: autoBody()}});
    CURRENT_RUN = d.run && d.run.id;
    say($("#amsg"), "Autopilot queued on GitHub Actions" + (CURRENT_RUN? " (run "+CURRENT_RUN+").":"."));
    tab("create"); $("#runbox").classList.remove("hidden"); pollRun();
  } catch (e) { say($("#amsg"), e.message, 1); }
};

function renderCands(box, d) {
  const vids = (d && (d.videos||d.candidates)) || [];
  if (!vids.length) { box.innerHTML = "No unused Creative Commons videos matched the filters. Try a wider date window, lower min views, or different topics."; return; }
  const q = d.quota ? ` <span>· API units used this call: ${d.quota.used||d.quota}</span>` : "";
  box.innerHTML = `<p class=ytinfo style="margin:0 0 8px">${vids.length} candidate(s)${q}. Licence is verified on each video.</p><div class=vgrid>` +
    vids.map(v => `<div class=vc><img src="${esc(v.thumbnail||"")}" alt=""><div class=b>
      <b>${esc(v.title||"")}</b>
      <div class=m>${esc(v.channel||"")} · ${Number(v.views||0).toLocaleString()} views · ${esc(v.license||"creativeCommon")} · ${esc(v.duration||"")}</div>
      <a href="${esc(v.url||("https://www.youtube.com/watch?v="+v.id))}" target=_blank rel=noopener>Open on YouTube</a>
    </div></div>`).join("") + "</div>";
}

async function loadLib() {
  const box = $("#runs");
  box.textContent = "Loading runs…";
  try {
    const d = await api("/api/runs");
    if (!d.runs || !d.runs.length) { box.textContent = "No runs yet."; return; }
    box.innerHTML = d.runs.map(r => `<div class=chi><div class=t><b>${esc(r.name||r.displaying_title||"run")}</b>
      <small>${esc(r.status||"")} ${esc(r.conclusion||"")} · ${esc(r.created_at||"")} · id ${r.id}</small></div>
      <div class=acts style="flex:none"><button type=button class="sm ghost" data-arts="${r.id}">Artifacts</button>
      ${r.status!=="completed"?`<button type=button class="sm ghost" data-cx="${r.id}">Cancel</button>`:""}</div></div>`).join("");
    box.querySelectorAll("[data-arts]").forEach(b => b.onclick = async () => {
      try {
        const a = await api("/api/runs/"+b.dataset.arts+"/artifacts");
        if (!a.artifacts.length) return alert("No artifacts for this run (they expire after 7 days).");
        location.href = "/api/artifacts/download?id="+a.artifacts[0].id;
      } catch (e) { alert(e.message); }
    });
    box.querySelectorAll("[data-cx]").forEach(b => b.onclick = async () => {
      try { await api("/api/runs/"+b.dataset.cx+"/cancel", {method:"POST"}); loadLib(); }
      catch (e) { alert(e.message); }
    });
  } catch (e) { box.textContent = e.message; }
  if (window.POSTIZ_ENABLED) {
    try {
      const p = await api("/api/postiz");
      const el = $("#pzch");
      if (!p.configured) { el.textContent = ""; return; }
      el.innerHTML = (p.channels||[]).map(c => `<div>${esc(c.name)} · ${esc(c.identifier)}</div>`).join("") || "No video channels connected in Postiz.";
    } catch (e) { $("#pzch").textContent = e.message; }
  }
}

async function loadSettings() {
  try {
    const s = await api("/api/status");
    applyPostizVisibility(s.postiz);
    $("#ststatus").innerHTML = `<div class=chi><div class=t>
      <b>Connections on this site</b>
      <small>GitHub repo: ${esc(s.repo||"(not set)")} · YouTube Data API: ${s.youtube_api?"set":"missing"} · Direct YouTube OAuth: ${s.youtube_oauth?"configured":"not configured"} · GitHub token: ${s.github?"set":"missing"}${s.postiz?" · Postiz key: set":""}</small>
    </div></div>
    <p class=ytinfo>Set these as Netlify environment variables (Site settings → Environment variables). See docs/AUTOMATION.md for the full list.</p>`;
    if (!s.youtube_oauth) {
      $("#ytoauth").textContent = "Direct YouTube is not configured on this site yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET (a Google web OAuth client, redirect URL /api/youtube-oauth/callback) in the Netlify environment variables. See docs/AUTOMATION.md.";
    }
  } catch (e) { $("#ststatus").textContent = e.message; }
}
$("#cksave").onclick = async () => {
  say($("#ckmsg"), "Saving…");
  try {
    const d = await api("/api/cookies", {method:"POST", body:{cookies: $("#ck").value}});
    $("#ck").value = "";
    say($("#ckmsg"), "Saved encrypted." + (d.github && d.github.ok ? " Also wrote GitHub secret YT_COOKIES." : d.github && d.github.error ? " GitHub secret could not be written: "+d.github.error+" (the runner can still fetch cookies from this site with RUNNER_SECRET)." : ""));
  } catch (e) { say($("#ckmsg"), e.message, 1); }
};
$("#ytconnect").onclick = () => { location.href = "/api/youtube-oauth/start"; };

function initApp() {
  api("/api/status").then(s => applyPostizVisibility(s.postiz)).catch(() => applyPostizVisibility(false));
  const h = (location.hash||"").replace("#","");
  if (["find","auto","drive","lib","set"].includes(h)) tab(h);
  const qs = new URLSearchParams(location.search);
  if (qs.get("youtube")==="connected") {
    tab("set");
    const gh = qs.get("github_secret");
    say($("#ckmsg"), gh === "0"
      ? "YouTube connected, but the GitHub secret YT_REFRESH_TOKEN could not be written. Give the dashboard GitHub token Secrets: write, then press Connect YouTube again. The runner can still use the encrypted copy on this site if DASHBOARD_URL and RUNNER_SECRET are set."
      : "YouTube connected. The refresh token was saved as the GitHub secret YT_REFRESH_TOKEN.");
  }
  if (qs.get("drive")==="connected") {
    tab("drive");
    say($("#drmsg"), qs.get("github_secret") === "0"
      ? "Google Drive connected, but the GitHub secret GDRIVE_REFRESH_TOKEN could not be written. Give the dashboard GitHub token Secrets: write and press Connect Google Drive again (or set DASHBOARD_URL + RUNNER_SECRET so the runner can use the encrypted copy on this site)."
      : "Google Drive connected. The refresh token was saved as the GitHub secret GDRIVE_REFRESH_TOKEN.", qs.get("github_secret") === "0");
  }
  loadDriveHeader();
}

boot();

/* ---- Daily shorts count + uploads ON/OFF ---- */
let AUTO_CFG = {};
function planInputs() {
  const n = Math.max(1, Math.min(50, +$("#aspd").value || 3));
  const lim = Math.max(1, Math.min(200, +$("#auplim").value || 6));
  return { n, lim, start: ($("#awstart") && $("#awstart").value) || "08:00", end: ($("#awend") && $("#awend").value) || "22:00" };
}
function refreshPlan(respread) {
  if (!window.DailyPlan || !$("#aspd")) return;
  const { n, lim, start, end } = planInputs();
  if (respread && !$("#atmanual").checked) {
    try { $("#atimes").value = DailyPlan.spreadTimes(n, start, end).join(", "); }
    catch (e) { /* bad window: keep current times */ }
  }
  const note = DailyPlan.backlogNote(n, lim);
  const box = $("#abacklog");
  if (box) { box.textContent = note.text; box.className = "note " + note.level; }
}
["#aspd", "#awstart", "#awend", "#auplim"].forEach(id => { const el = $(id); if (el) el.addEventListener("input", () => refreshPlan(id !== "#auplim")); });
{ const el = $("#atimes"); if (el) el.addEventListener("input", () => { if (document.activeElement === el) $("#atmanual").checked = true; }); }
{ const el = $("#atmanual"); if (el) el.addEventListener("change", () => { if (!el.checked) refreshPlan(true); }); }

function renderUploadState(st) {
  const on = st.uploads_enabled === true;
  const label = on ? "ON" : "OFF";
  const pill = $("#upstate"); if (pill) { pill.textContent = label; pill.className = "pill " + (on ? "on" : "off"); }
  const hp = $("#hupstate"); if (hp) { hp.textContent = "Uploads " + label; hp.className = "pill " + (on ? "on" : "off"); hp.title = on ? "Automation and uploads are ON" : "Automation and uploads are OFF (scheduled daily run and carry-over paused)"; }
  const btn = $("#uptoggle");
  if (btn) { btn.textContent = on ? "Turn OFF" : "Turn ON"; btn.className = "toggle " + (on ? "on" : "off"); btn.setAttribute("aria-checked", String(on)); }
  const info = $("#upinfo");
  if (info) {
    const last = st.last_run ? `${st.last_run.ist || st.last_run.created_at || ""} (${st.last_run.conclusion || st.last_run.status || ""}${st.last_run.event === "schedule" ? ", scheduled" : ""})` : (st.last_run_error ? "unavailable" : "none yet");
    info.textContent = `Last daily run: ${last} · Next daily run: ${st.next_run_ist || DailyPlan.nextDailyRunIST()}` +
      (on ? "" : " · Scheduled daily run and queued carry-over uploads are paused. Manual Run now / Create still make shorts but don't upload.");
  }
}
async function loadUploadState() {
  try { const st = await api("/api/automation-status"); AUTO_CFG = st.config || {}; renderUploadState(st); }
  catch (e) { const info = $("#upinfo"); if (info) info.textContent = "Could not read automation status: " + e.message; }
}
{ const btn = $("#uptoggle"); if (btn) btn.onclick = async () => {
  const want = btn.getAttribute("aria-checked") !== "true";
  if (!confirm(want ? "Turn automation & uploads ON? The scheduled daily run and queued uploads resume." :
    "Turn automation & uploads OFF? The scheduled daily run will stop before downloading, rendering or uploading, and queued carry-over uploads pause.")) return;
  btn.disabled = true;
  try {
    await api("/api/autopilot-config", { method: "POST", body: { uploads_enabled: want } });
    await loadUploadState();
    say($("#amsg"), want ? "Uploads are ON." : "Uploads are OFF. The next scheduled daily run will exit early.");
  } catch (e) { say($("#amsg"), e.message, 1); }
  finally { btn.disabled = false; }
}; }
refreshPlan(false);
loadUploadState();


/* ---- Google Drive delivery + manual creation ---- */
let DRIVE = {}, MRUN = null;
function linkA(href, text) { return href ? `<a href="${esc(href)}" target="_blank" rel="noopener">${esc(text)}</a>` : esc(text) + " (not created yet)"; }
function renderDrive(d) {
  DRIVE = d;
  const on = d.drive_enabled !== false;
  const pill = $("#drstate"); if (pill) { pill.textContent = on ? "ON" : "OFF"; pill.className = "pill " + (on ? "on" : "off"); }
  const hp = $("#hdrive"); if (hp) { hp.textContent = "Drive " + (on ? "ON" : "OFF"); hp.className = "pill " + (on ? "on" : "off"); }
  const btn = $("#drtoggle"); if (btn) { btn.textContent = on ? "Turn OFF" : "Turn ON"; btn.className = "toggle " + (on ? "on" : "off"); btn.setAttribute("aria-checked", String(on)); }
  const c = $("#drcount"); if (c && document.activeElement !== c) c.value = d.drive_daily_count || 9;
  const lg = $("#drlang"); if (lg && document.activeElement !== lg) lg.value = d.drive_language === undefined ? "en" : d.drive_language;
  const k = $("#drart"); if (k) k.value = d.artifact_mode || "preview";
  const rr = $("#drrunner"); if (rr && d.daily_runner) rr.value = d.daily_runner;
  const repos = (d.repos || []).map(r => r.key);
  const two = repos.includes("private") && repos.includes("public");
  ["#mrepo", "#artrepo"].forEach(sel => { const e = $(sel); if (!e) return; e.closest("label").style.display = two ? "" : "none"; });
  if (!two && $("#mrepo")) $("#mrepo").value = repos[0] === "public" ? "public" : "private";
  const rp = $("#drrepos");
  if (rp && repos.length) rp.textContent = `Repos: ${repos.join(" + ")}. Daily automation runs on the ${d.daily_repo || d.daily_runner || "private"} repo` +
    (two ? "; the other repo's scheduled runs stop after a few seconds." : ".") + " Manual runs can use either repo.";
  const au = $("#artuse");
  if (au && d.artifacts) au.textContent = Object.entries(d.artifacts).map(([k2, a]) => a.error ? `${k2}: ${a.error}` :
    `${k2}: ${a.count} artifact(s), ${(a.bytes / 1e6).toFixed(1)} MB${a.pending ? `, ${a.pending} waiting for a Drive retry` : ""}`).join(" · ") || "No artifacts.";
  const mb = $("#drmin");
  if (mb && d.minutes_by_repo && two) setTimeout(() => {
    const parts = Object.entries(d.minutes_by_repo).filter(([, m]) => m).map(([k2, m]) => `${k2}: ~${m.used} min`);
    if (parts.length) mb.textContent += " · by repo: " + parts.join(", ") + (d.minutes_by_repo.public ? " (public repo minutes are free)" : "");
  }, 0);
  const mn = $("#drmin");
  if (mn) {
    const m = d.minutes;
    if (m) {
      mn.textContent = `Actions minutes ${m.month}: ~${m.used} used in ${m.runs} run(s) · projected ~${m.projected} of ${m.free} (free private plan)` + (m.over ? " — over the limit: lower the daily counts or turn a schedule off" : "");
      mn.className = "note " + (m.over ? "warn" : "ok");
    } else mn.textContent = "Actions minutes: no runs recorded yet.";
  }
  const t = $("#drtoday"); if (t) t.textContent = d.today || "";
  const last = d.last_run ? `${d.last_run.ist} (${d.last_run.conclusion || d.last_run.status}${d.last_run.event === "schedule" ? ", scheduled" : ""})` : "none yet";
  const conn = d.connected ? "Google Drive connected" : "Google Drive NOT connected — press Connect Google Drive";
  const info = $("#drinfo");
  if (info) info.textContent = `${conn} · Last run: ${last} · Next run: ${d.next_run_ist} (done by 09:00 IST)` + (d.pending && d.pending.length ? ` · ${d.pending.length} delivery(ies) waiting to retry` : "");
  const gc = $("#gdconnect"); if (gc) gc.textContent = d.connected ? "Reconnect Google Drive" : "Connect Google Drive";
  const box = $("#drlinks");
  if (box) {
    const L = d.links || {};
    const today = d.delivered && d.delivered[d.today];
    box.innerHTML = `<div>Today: ${linkA(L.day, d.path_daily)}${today ? ` — ${today.count} short(s) delivered` : ""}</div>` +
      `<div>Manual: ${linkA(L.manual, d.path_manual)}</div><div>Main folder: ${linkA(L.clipper, "Clipper")}</div>` +
      (d.links_error ? `<div class=bad>${esc(d.links_error)}</div>` : "");
  }
}
async function loadDrive() {
  try { renderDrive(await api("/api/drive-status")); }
  catch (e) { say($("#drmsg"), e.message, 1); }
}
async function loadDriveHeader() {
  try { renderDrive(await api("/api/drive-status?links=0")); } catch { /* header pill only */ }
}
async function saveDrive(extra) {
  const body = Object.assign({
    drive_daily_count: Math.max(1, Math.min(50, +$("#drcount").value || 9)),
    artifact_mode: $("#drart").value,
  }, extra || {});
  if ($("#drlang")) body.drive_language = $("#drlang").value;
  const rr = $("#drrunner"); if (rr && rr.closest("label").style.display !== "none") body.daily_runner = rr.value;
  await api("/api/autopilot-config", { method: "POST", body });
}
{ const b = $("#drsave"); if (b) b.onclick = async () => {
  say($("#drmsg"), "Saving to config/autopilot.json…");
  try { await saveDrive(); say($("#drmsg"), "Saved."); loadDrive(); } catch (e) { say($("#drmsg"), e.message, 1); }
}; }
{ const b = $("#drtoggle"); if (b) b.onclick = async () => {
  const want = b.getAttribute("aria-checked") !== "true";
  if (!confirm(want ? "Turn Send to Google Drive ON?" : "Turn Send to Google Drive OFF? The daily Drive run will stop before downloading or rendering.")) return;
  b.disabled = true;
  try { await saveDrive({ drive_enabled: want }); await loadDrive(); say($("#drmsg"), want ? "Drive delivery is ON." : "Drive delivery is OFF."); }
  catch (e) { say($("#drmsg"), e.message, 1); } finally { b.disabled = false; }
}; }
["#gdconnect", "#gdconnect2"].forEach(id => { const b = $(id); if (b) b.onclick = () => { location.href = "/api/drive-oauth/start"; }; });

let MREPO = "";
function updateSel() { const n = $$(".msel:checked").length; $("#msel").value = n + " video(s)"; }
let MLINK = null;   // pasted YouTube link resolved by the server: {id, ...} when Creative Commons
{ const b = $("#mlinkadd"); if (b) b.onclick = async () => {
  const box = $("#mlinkbox"); const link = ($("#mlink").value || "").trim();
  MLINK = null;
  if (!link) { box.textContent = "Paste a YouTube link first."; return; }
  box.textContent = "Checking the link and its licence…";
  try {
    const d = await api("/api/drive-lookup?url=" + encodeURIComponent(link));
    const v = d.video || {};
    const cc = !!v.creative_commons && !v.error;
    box.innerHTML = `<div class=vgrid><label class="vc mpick"><img src="${esc(v.thumbnail || "")}" alt=""><div class=b>
      <span class=mrow>${cc ? `<input type=checkbox class="msel mlinksel" value="${esc(v.id)}" checked>` : ""} <b>${esc(v.title || "")}</b></span>
      <div class=m>${esc(v.channel || "")} · ${Number(v.views || 0).toLocaleString()} views · ${esc(v.duration || "")}</div>
      <div class=m>${cc ? "<b>Creative Commons</b> (licence verified)" : `<b style="color:#f66">${esc(v.error || d.error || "Not Creative Commons")}</b>`}</div>
      ${v.used ? `<div class=m><b>used${v.used_on ? " on " + esc(v.used_on) : ""}</b> — already clipped before (manual pick still allowed)</div>` : ""}
      <a href="${esc(v.url || "")}" target=_blank rel=noopener>Open on YouTube</a></div></label></div>`;
    if (cc) { MLINK = v; $$(".mlinksel").forEach(c => c.addEventListener("change", updateSel)); }
    updateSel();
  } catch (e) { box.textContent = e.message; }
}; }
{ const i = $("#mlink"); if (i) i.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("#mlinkadd").click(); } }); }
{ const b = $("#mload"); if (b) b.onclick = async () => {
  const box = $("#mlist"); box.textContent = "Searching (licence verified on each video)…";
  try {
    const lang = $("#mlang") ? $("#mlang").value : "";
    const d = await api("/api/cc-preview?include_used=1&topics=" + encodeURIComponent($("#mtopics").value.trim()) +
      "&language=" + encodeURIComponent(lang));
    const vids = (d && (d.videos || d.candidates)) || [];
    if (!vids.length) { box.textContent = "No unused Creative Commons videos matched. Try other topics."; return; }
    box.innerHTML = `<div class=vgrid>` + vids.map(v => `<label class="vc mpick"><img src="${esc(v.thumbnail||"")}" alt=""><div class=b>
      <span class=mrow><input type=checkbox class=msel value="${esc(v.id)}"> <b>${esc(v.title||"")}</b></span>
      <div class=m>${esc(v.channel||"")} · ${Number(v.views||0).toLocaleString()} views · ${esc(v.duration||"")} · ${esc(v.license||"creativeCommon")}</div>
      ${v.used ? `<div class=m><b>used${v.used_on ? " on " + esc(v.used_on) : ""}</b> — already clipped before (manual pick still allowed)</div>` : ""}
      <a href="${esc(v.url||("https://www.youtube.com/watch?v="+v.id))}" target=_blank rel=noopener>Open on YouTube</a></div></label>`).join("") + "</div>";
    $$(".msel").forEach(c => c.addEventListener("change", updateSel)); updateSel();
  } catch (e) { box.textContent = e.message; }
}; }
async function pollManual() {
  if (!MRUN) return;
  try {
    const d = await api("/api/runs/" + MRUN + (MREPO ? "?repo=" + encodeURIComponent(MREPO) : ""));
    const r = d.run || {};
    const link = r.html_url ? ` <a href="${esc(r.html_url)}" target=_blank rel=noopener>Open run</a>` : "";
    if (r.status === "completed") {
      const ok = r.conclusion === "success";
      $("#mmsg").innerHTML = (ok ? "Done. " : "The run ended: " + esc(r.conclusion) + ". ") + link;
      $("#mmsg").className = "kmsg " + (ok ? "ok" : "bad");
      if (ok) { const s = await api("/api/drive-status").catch(() => null); if (s) { renderDrive(s); if (s.links && s.links.manual) $("#mmsg").innerHTML += ` · <a href="${esc(s.links.manual)}" target=_blank rel=noopener>Open ${esc(s.path_manual)}</a>`; } }
      return;
    }
    $("#mmsg").innerHTML = "Running on GitHub Actions: " + esc((d.live && (d.live.detail || d.live.stage)) || r.status || "queued") + link;
  } catch (e) { $("#mmsg").textContent = e.message; }
  setTimeout(pollManual, 10000);
}
{ const b = $("#mgo"); if (b) b.onclick = async () => {
  const ids = [...new Set($$(".msel:checked").map(c => c.value))];
  if (!ids.length) { say($("#mmsg"), "Tick one or more videos, or add a Creative Commons YouTube link first.", 1); return; }
  const links = MLINK && ids.includes(MLINK.id) ? [MLINK.url] : [];
  const count = Math.max(1, Math.min(50, +$("#mcount").value || 9));
  if (!confirm(`Make ${count} short(s) from ${ids.length} video(s) on GitHub Actions and put them in Google Drive?`)) return;
  say($("#mmsg"), "Starting…");
  try {
    const repo = ($("#mrepo") && $("#mrepo").value) || "";
    const d = await api("/api/drive-manual", { method: "POST", body: { video_ids: ids, links, count, repo } });
    MRUN = d.run && d.run.id; MREPO = d.repo_key || repo;
    say($("#mmsg"), `Queued: ${count} short(s) → ${d.drive_path}`);
    pollManual();
  } catch (e) { say($("#mmsg"), e.message, 1); }
}; }

{ const b = $("#artclear"); if (b) b.onclick = async () => {
  const repo = ($("#artrepo") && $("#artrepo").value) || "both";
  const keep = !$("#artkeep") || $("#artkeep").checked;
  const where = repo === "both" ? "both repos" : `the ${repo} repo`;
  if (!confirm(`Delete all GitHub Actions artifacts in ${where}?\n\n` + (keep
      ? "Sets waiting for a Drive retry are kept."
      : "WARNING: sets waiting for a Drive retry will be lost if they are not in Drive yet.") + "\nFiles already in Google Drive are not touched.")) return;
  b.disabled = true; say($("#artmsg"), "Clearing…");
  try {
    const d = await api("/api/artifacts-clear", { method: "POST", body: { repo, keep_pending: keep } });
    const detail = (d.results || []).map(r => `${r.repo_key}: ${r.error || `${r.deleted} deleted, ${(r.freed_bytes / 1e6).toFixed(1)} MB freed` + (r.kept_pending ? `, ${r.kept_pending} kept for retry` : "")}`).join(" · ");
    say($("#artmsg"), `Deleted ${d.deleted} artifact(s), ${(d.freed_bytes / 1e6).toFixed(1)} MB freed. ${detail}`, d.ok ? 0 : 1);
    loadDrive();
  } catch (e) { say($("#artmsg"), e.message, 1); } finally { b.disabled = false; }
}; }

(async () => {
  const sel = $("#mlang"); if (!sel) return;
  try {
    const d = await api("/api/autopilot-config");
    const lang = String((d.config && d.config.language) || "en").trim().toLowerCase().split("-")[0];
    if ([...sel.options].some(o => o.value === lang)) sel.value = lang;
  } catch { /* keep English */ }
})();
