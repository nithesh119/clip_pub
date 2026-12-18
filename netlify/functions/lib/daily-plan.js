/* Server-side daily-plan normalisation (mirrors shorts_creator/daily_plan.py). */
const MAX_SHORTS_PER_DAY = 50;

function hm(s) {
  const p = String(s || "").trim().split(":");
  const h = parseInt(p[0], 10), m = parseInt(p[1] || "0", 10);
  if (!(h >= 0 && h < 24 && m >= 0 && m < 60)) throw new Error("bad time " + s);
  return h * 60 + m;
}
function fmt(x) { x = ((x % 1440) + 1440) % 1440; return String(Math.floor(x / 60)).padStart(2, "0") + ":" + String(x % 60).padStart(2, "0"); }
function intIn(v, d, lo, hi) { const n = parseInt(v, 10); if (isNaN(n)) return d; return Math.max(lo, Math.min(hi, n)); }
function boolOf(v, d) {
  if (v === undefined || v === null || v === "") return d;
  if (typeof v === "boolean") return v;
  return !["0", "false", "off", "no", "paused"].includes(String(v).trim().toLowerCase());
}
function spreadTimes(n, start, end) {
  n = intIn(n, 3, 1, MAX_SHORTS_PER_DAY);
  const a = hm(start || "08:00"), b = hm(end || "22:00");
  if (b <= a) throw new Error("window end must be after start");
  if (n === 1) return [fmt(Math.round((a + b) / 2))];
  const step = (b - a) / (n - 1), out = [];
  for (let i = 0; i < n; i++) { const t = fmt(Math.round(a + i * step)); if (!out.includes(t)) out.push(t); }
  return out;
}
function normalizeConfig(cfg, incoming) {
  cfg = { ...(cfg || {}) };
  incoming = incoming || {};
  // shorts_per_day wins; a legacy "clips" only change (old dashboards) maps to it.
  let n;
  if (incoming.shorts_per_day !== undefined) n = incoming.shorts_per_day;
  else if (incoming.clips !== undefined) n = incoming.clips;
  else if (cfg.shorts_per_day !== undefined) n = cfg.shorts_per_day;
  else n = cfg.clips !== undefined ? cfg.clips : 3;
  n = intIn(n, 3, 1, MAX_SHORTS_PER_DAY);
  cfg.shorts_per_day = n;
  cfg.clips = n;
  cfg.per_day = n;
  cfg.daily_uploads = intIn(cfg.daily_uploads, 6, 1, 200);
  cfg.uploads_enabled = boolOf(cfg.uploads_enabled, false);   // default OFF: Drive shorts are posted by hand
  cfg.drive_enabled = boolOf(cfg.drive_enabled, true);
  let mode = String(cfg.artifact_mode || "").trim().toLowerCase();
  if (!["off", "preview", "full"].includes(mode)) mode = cfg.keep_artifacts === false ? "off" : "preview";
  cfg.artifact_mode = mode;
  cfg.keep_artifacts = mode !== "off";
  cfg.artifact_budget_mb = intIn(cfg.artifact_budget_mb, 450, 50, 2000);
  cfg.runner_whisper_model = String(cfg.runner_whisper_model || "base").trim() || "base";
  cfg.drive_max_minutes = intIn(cfg.drive_max_minutes, 45, 5, 240);
  { const r = String(cfg.daily_runner || "").trim().toLowerCase(); cfg.daily_runner = r === "public" ? "public" : "private"; }
  cfg.drive_daily_count = intIn(cfg.drive_daily_count, 9, 1, MAX_SHORTS_PER_DAY);
  let dl = cfg.drive_language === undefined || cfg.drive_language === null ? "en"
    : String(cfg.drive_language).trim().toLowerCase().split("-")[0];
  cfg.drive_language = /^[a-z]{2,3}$/.test(dl || "en") ? dl : "en";
  const lm = String(cfg.drive_language_mode || "declared").trim().toLowerCase();
  cfg.drive_language_mode = ["declared", "strict", "any"].includes(lm) ? lm : "declared";
  cfg.post_window_start = cfg.post_window_start || "08:00";
  cfg.post_window_end = cfg.post_window_end || "22:00";
  if (incoming.times !== undefined && incoming.times_manual === undefined) {
    // Older dashboards only send times: treat them as the user's own times.
    cfg.times_manual = true;
  }
  cfg.times_manual = boolOf(cfg.times_manual, false);
  let times = cfg.times;
  if (typeof times === "string") times = times.split(",").map(t => t.trim()).filter(Boolean);
  times = Array.isArray(times) ? times : [];
  if (!cfg.times_manual || !times.length) {
    try { times = spreadTimes(n, cfg.post_window_start, cfg.post_window_end); } catch { times = spreadTimes(n); }
  }
  cfg.times = times;
  return cfg;
}
function nextDailyRunIST(now) {
  now = now ? new Date(now) : new Date();
  const c = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 3, 30, 0));
  if (c <= now) c.setUTCDate(c.getUTCDate() + 1);
  const ist = new Date(c.getTime() + 330 * 60000);
  return ist.toISOString().slice(0, 16).replace("T", " ") + " IST";
}
function toIST(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return new Date(d.getTime() + 330 * 60000).toISOString().slice(0, 16).replace("T", " ") + " IST";
}
// Daily Drive schedule: 23:17 UTC = 04:47 IST (backup 00:47 UTC = 06:17 IST).
function nextDriveRunIST(now) {
  now = now ? new Date(now) : new Date();
  const c = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 23, 17, 0));
  if (c <= now) c.setUTCDate(c.getUTCDate() + 1);
  return new Date(c.getTime() + 330 * 60000).toISOString().slice(0, 16).replace("T", " ") + " IST";
}
function istDate(now) {
  const d = new Date((now ? new Date(now) : new Date()).getTime() + 330 * 60000);
  return String(d.getUTCDate()).padStart(2, "0") + "-" + String(d.getUTCMonth() + 1).padStart(2, "0") + "-" + d.getUTCFullYear();
}
// Actions minutes estimate from state/minutes-<workflow>.json files (mirrors record_minutes.py).
function minutesSummary(files, now) {
  now = now ? new Date(now) : new Date();
  const month = now.toISOString().slice(0, 7);
  let used = 0, runs = 0; const by = {};
  for (const d of files || []) {
    const m = d && d.months && d.months[month];
    if (!m) continue;
    used += +m.minutes || 0; runs += +m.runs || 0;
    for (const [k, v] of Object.entries(m.by_workflow || {})) by[k] = (by[k] || 0) + (+v || 0);
  }
  const days = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 0)).getUTCDate();
  const projected = Math.round(used / Math.max(1, now.getUTCDate()) * days);
  return { month, used, runs, projected, free: 2000, over: projected > 2000, by_workflow: by };
}
module.exports = { minutesSummary, nextDriveRunIST, istDate, normalizeConfig, spreadTimes, nextDailyRunIST, toIST, MAX_SHORTS_PER_DAY };
