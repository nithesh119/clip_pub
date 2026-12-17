/* Server-side Google Drive helpers for the dashboard (link lookup only; uploads happen on GitHub Actions).
   The refresh token stays encrypted in Netlify Blobs; access tokens live only in this function call. */
const SCOPE = "https://www.googleapis.com/auth/drive.file";
const FOLDER = "application/vnd.google-apps.folder";

async function accessToken(refresh) {
  const r = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: process.env.GOOGLE_CLIENT_ID || "",
      client_secret: process.env.GOOGLE_CLIENT_SECRET || "",
      refresh_token: refresh,
      grant_type: "refresh_token",
    }),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.access_token) {
    const e = new Error(d.error === "invalid_grant" ? "Google Drive sign-in expired: press Connect Google Drive again." : "Could not refresh the Google Drive sign-in.");
    e.statusCode = 502;
    throw e;
  }
  return d.access_token;
}

function esc(s) { return String(s).replace(/\\/g, "\\\\").replace(/'/g, "\\'"); }

async function findFolder(token, name, parent) {
  const q = `name = '${esc(name)}' and '${esc(parent)}' in parents and trashed = false and mimeType = '${FOLDER}'`;
  const u = "https://www.googleapis.com/drive/v3/files?" + new URLSearchParams({ q, fields: "files(id)", pageSize: "5" });
  const r = await fetch(u, { headers: { Authorization: `Bearer ${token}` } });
  if (!r.ok) return "";
  const d = await r.json().catch(() => ({}));
  return (d.files && d.files[0] && d.files[0].id) || "";
}

/** Links for Clipper, Clipper/<date>, Clipper/<date>/ManualCreation (empty string when not there yet). */
async function folderLinks(refresh, date) {
  const token = await accessToken(refresh);
  const link = id => (id ? `https://drive.google.com/drive/folders/${id}` : "");
  const clipper = await findFolder(token, "Clipper", "root");
  const day = clipper ? await findFolder(token, date, clipper) : "";
  const manual = day ? await findFolder(token, "ManualCreation", day) : "";
  return { clipper: link(clipper), day: link(day), manual: link(manual) };
}

async function driveGet(token, url) {
  const r = await fetch(url, { headers: { Authorization: `Bearer ${token}` } });
  if (!r.ok) return null;
  return r;
}
async function findFile(token, name, parent) {
  const q = `name = '${esc(name)}' and '${esc(parent)}' in parents and trashed = false`;
  const r = await driveGet(token, "https://www.googleapis.com/drive/v3/files?" + new URLSearchParams({ q, fields: "files(id)", pageSize: "5" }));
  if (!r) return "";
  const d = await r.json().catch(() => ({}));
  return (d.files && d.files[0] && d.files[0].id) || "";
}
async function readJsonFile(token, id) {
  const r = await driveGet(token, `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(id)}?alt=media`);
  if (!r) return null;
  try { return JSON.parse(await r.text()); } catch { return null; }
}
async function writeJsonFile(token, parent, name, data) {
  const existing = await findFile(token, name, parent);
  const boundary = "clipperstate7MA4YWxk";
  const text = JSON.stringify(data, null, 1);
  const meta = existing ? "{}" : JSON.stringify({ name, parents: [parent] });
  const body = `--${boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${meta}\r\n--${boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${text}\r\n--${boundary}--`;
  const url = existing
    ? `https://www.googleapis.com/upload/drive/v3/files/${encodeURIComponent(existing)}?uploadType=multipart&fields=id`
    : "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id";
  const r = await fetch(url, { method: existing ? "PATCH" : "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": `multipart/related; boundary=${boundary}` }, body });
  return r.ok;
}
async function stateFolder(token, create) {
  let clipper = await findFolder(token, "Clipper", "root");
  if (!clipper && create) {
    const r = await fetch("https://www.googleapis.com/drive/v3/files?fields=id", { method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ name: "Clipper", mimeType: FOLDER, parents: ["root"] }) });
    clipper = r.ok ? ((await r.json().catch(() => ({}))).id || "") : "";
  }
  if (!clipper) return "";
  let st = await findFolder(token, ".state", clipper);
  if (!st && create) {
    const r = await fetch("https://www.googleapis.com/drive/v3/files?fields=id", { method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ name: ".state", mimeType: FOLDER, parents: [clipper] }) });
    st = r.ok ? ((await r.json().catch(() => ({}))).id || "") : "";
  }
  return st;
}

/** Shared state in Clipper/.state (both repos). Returns {used: {id: "DD-MM-YYYY"}, daily_runner} or null. */
async function sharedState(refresh) {
  const token = await accessToken(refresh);
  const st = await stateFolder(token, false);
  if (!st) return { used: {}, daily_runner: "" };
  const uf = await findFile(token, "used_sources.json", st);
  const sf = await findFile(token, "settings.json", st);
  const u = uf ? await readJsonFile(token, uf) : null;
  const s = sf ? await readJsonFile(token, sf) : null;
  const used = {};
  for (const [id, v] of Object.entries((u && u.ids) || {})) {
    const t = v && v.at ? new Date(v.at) : null;
    used[id] = t && !isNaN(t) ? new Date(t.getTime() + 330 * 60000).toISOString().slice(0, 10).split("-").reverse().join("-") : "";
  }
  const runner = s && (s.daily_runner === "public" || s.daily_runner === "private") ? s.daily_runner : "";
  return { used, daily_runner: runner };
}

async function setSharedDailyRunner(refresh, value) {
  const token = await accessToken(refresh);
  const st = await stateFolder(token, true);
  if (!st) return false;
  const sf = await findFile(token, "settings.json", st);
  const cur = (sf && await readJsonFile(token, sf)) || {};
  cur.daily_runner = value === "public" ? "public" : "private";
  cur.updated_at = new Date().toISOString();
  return writeJsonFile(token, st, "settings.json", cur);
}

function authUrl(clientId, redirect, state) {
  const u = new URL("https://accounts.google.com/o/oauth2/v2/auth");
  u.searchParams.set("client_id", clientId);
  u.searchParams.set("redirect_uri", redirect);
  u.searchParams.set("response_type", "code");
  u.searchParams.set("access_type", "offline");
  u.searchParams.set("prompt", "consent");
  u.searchParams.set("scope", SCOPE);
  u.searchParams.set("state", state);
  return u.toString();
}

module.exports = { SCOPE, accessToken, findFolder, folderLinks, authUrl, sharedState, setSharedDailyRunner };
