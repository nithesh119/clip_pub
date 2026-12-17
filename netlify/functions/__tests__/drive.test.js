const { test, mock } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");

process.env.DASHBOARD_PASSWORD = "correct-horse";
process.env.SESSION_SECRET = "session-secret-for-tests";
process.env.ENCRYPTION_KEY = "enc-key-for-tests";
process.env.RUNNER_SECRET = "runner-secret";
process.env.BLOB_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "shorts-blobs-drive-"));
process.env.GITHUB_REPO = "owner/shorts";
process.env.GITHUB_TOKEN = "ghs_test_token_not_real";
process.env.GOOGLE_CLIENT_ID = "cid.apps.googleusercontent.com";
process.env.GOOGLE_CLIENT_SECRET = "gocspx-test-secret";
process.env.DASHBOARD_URL = "https://clipper.example.netlify.app";

const auth = require("../lib/auth");
const { handle } = require("../lib/handler");
const plan = require("../lib/daily-plan");
const store = require("../lib/store");
const box = require("../lib/crypto-box");

const REFRESH = "1//refresh-token-SECRET";

function cookieEvent(extra = {}) {
  const { header } = auth.login("correct-horse", "10.0.0.3");
  return { headers: { cookie: header.split(";")[0], ...(extra.headers || {}) }, ...extra };
}
const b64 = s => Buffer.from(s).toString("base64");

test("IST date folder and next Drive run (04:47 IST)", () => {
  assert.equal(plan.istDate("2026-12-16T23:17:00Z"), "17-12-2026");
  assert.equal(plan.istDate("2026-12-17T18:31:00Z"), "18-12-2026");
  assert.equal(plan.nextDriveRunIST("2026-12-16T20:00:00Z"), "2026-12-17 04:47 IST");
  assert.equal(plan.nextDriveRunIST("2026-12-16T23:30:00Z"), "2026-12-18 04:47 IST");
});

test("config defaults: Drive ON, 9 a day, preview artifacts, base whisper, 45 min sources", () => {
  const c = plan.normalizeConfig({}, {});
  assert.equal(c.drive_enabled, true);
  assert.equal(c.drive_daily_count, 9);
  assert.equal(c.artifact_mode, "preview");
  assert.equal(c.runner_whisper_model, "base");
  assert.equal(c.drive_max_minutes, 45);
  assert.equal(plan.normalizeConfig({ keep_artifacts: false }, {}).artifact_mode, "off");
  assert.equal(plan.normalizeConfig({ uploads_enabled: false }, {}).drive_enabled, true);   // independent
});

test("minutes summary projects the month", () => {
  const files = [{ months: { "2026-12": { minutes: 170, runs: 5, by_workflow: { "Daily Drive shorts": 170 } } } },
                 { months: { "2026-12": { minutes: 30, runs: 1, by_workflow: { "Create shorts": 30 } } } }];
  const m = plan.minutesSummary(files, "2026-12-10T12:00:00Z");
  assert.equal(m.used, 200);
  assert.equal(m.projected, 620);
  assert.equal(m.over, false);
});

test("Connect Google Drive: drive.file, offline, consent, signed state, same redirect URL", async () => {
  const r = await handle(cookieEvent({ httpMethod: "GET", path: "/api/drive-oauth/start" }));
  assert.equal(r.statusCode, 302);
  const u = new URL(r.headers.Location);
  assert.equal(u.searchParams.get("scope"), "https://www.googleapis.com/auth/drive.file");
  assert.equal(u.searchParams.get("access_type"), "offline");
  assert.equal(u.searchParams.get("prompt"), "consent");
  assert.equal(u.searchParams.get("redirect_uri"), "https://clipper.example.netlify.app/api/youtube-oauth/callback");
  assert.equal(auth.verify(u.searchParams.get("state")).purpose, "drive");
  const anon = await handle({ httpMethod: "GET", path: "/api/drive-oauth/start", headers: {} });
  assert.equal(anon.statusCode, 401);
});

test("Drive callback stores the token encrypted + as GDRIVE_REFRESH_TOKEN and never returns it", async () => {
  const secrets = [];
  const ghmod = require("../lib/github");
  mock.method(ghmod, "setSecret", async (name, value) => { secrets.push(name); assert.equal(value, REFRESH); return { ok: true, name }; });
  mock.method(global, "fetch", async (url) => {
    if (String(url).startsWith("https://oauth2.googleapis.com/token"))
      return { ok: true, status: 200, json: async () => ({ access_token: "ya29.x", refresh_token: REFRESH }) };
    return { ok: false, status: 404, text: async () => "no" };
  });
  const state = auth.sign({ purpose: "drive", exp: Date.now() + 60000 });
  const r = await handle(cookieEvent({ httpMethod: "GET", path: "/api/youtube-oauth/callback",
    queryStringParameters: { code: "c", state }, rawUrl: `https://x/api/youtube-oauth/callback?code=c&state=${state}` }));
  mock.restoreAll();
  assert.equal(r.statusCode, 302, r.body);
  assert.match(r.headers.Location, /drive=connected&github_secret=1/);
  assert.deepEqual(secrets, ["GDRIVE_REFRESH_TOKEN"]);
  assert.ok(!JSON.stringify(r).includes(REFRESH));
  const blobs = await store.getStore("secrets");
  assert.equal(box.decrypt(await blobs.get("gdrive-refresh-token", { type: "text" })), REFRESH);
  assert.equal(await blobs.get("yt-refresh-token", { type: "text" }), null);   // YouTube untouched
});

test("runner Drive token needs the runner secret", async () => {
  const bad = await handle({ httpMethod: "GET", path: "/api/runner-drive-token", headers: {} });
  assert.equal(bad.statusCode, 401);
  const ok = await handle({ httpMethod: "GET", path: "/api/runner-drive-token", headers: { "x-runner-secret": "runner-secret" } });
  assert.equal(ok.statusCode, 200);
  assert.equal(ok.body, REFRESH);
});

test("manual creation dispatches daily-drive.yml with filtered ids + count", async () => {
  const calls = [];
  mock.method(global, "fetch", async (url, opts) => {
    calls.push({ url: String(url), body: opts && opts.body });
    if (String(url).includes("/dispatches")) return { ok: true, status: 204, text: async () => "", headers: new Map() };
    if (String(url).includes("/runs")) return { ok: true, status: 200, text: async () => JSON.stringify({ workflow_runs: [{ id: 5, status: "queued" }] }), headers: new Map() };
    return { ok: false, status: 404, text: async () => "no" };
  });
  const r = await handle(cookieEvent({ httpMethod: "POST", path: "/api/drive-manual",
    body: JSON.stringify({ video_ids: ["abcdefghijk", "bad id; rm -rf", "ZYXWVUTSRQP", "abcdefghijk"], count: 99 }) }));
  const none = await handle(cookieEvent({ httpMethod: "POST", path: "/api/drive-manual", body: JSON.stringify({ video_ids: ["x"] }) }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  assert.equal(none.statusCode, 400);
  const d = JSON.parse(r.body);
  assert.match(d.drive_path, /^Clipper\/\d{2}-\d{2}-\d{4}\/ManualCreation$/);
  const disp = calls.find(c => c.url.includes("daily-drive.yml/dispatches"));
  const inputs = JSON.parse(disp.body).inputs;
  assert.equal(inputs.mode, "manual");
  assert.equal(inputs.video_ids, "abcdefghijk,ZYXWVUTSRQP");
  assert.equal(inputs.count, "50");
  assert.ok(!r.body.includes("ghs_test_token"));
});

test("drive-status returns links and minutes but never a token", async () => {
  mock.method(global, "fetch", async (url, opts) => {
    const u = String(url);
    const file = (obj) => ({ ok: true, status: 200, text: async () => JSON.stringify({ sha: "s", content: b64(JSON.stringify(obj)) }), headers: new Map() });
    if (u.includes("/contents/config/autopilot.json") && !u.includes("example")) return file({ drive_daily_count: 9 });
    if (u.includes("/contents/state/drive_state.json")) return file({ delivered: { "17-12-2026": { count: 9 } }, pending: [{ date: "16-12-2026", artifact: "shorts-16-12-2026", reason: "Drive API error HTTP 500", error: "x" }] });
    if (u.endsWith("/contents/state")) return { ok: true, status: 200, text: async () => JSON.stringify([{ name: "minutes-daily-drive-shorts.json" }, { name: "posted.json" }]), headers: new Map() };
    if (u.includes("/contents/state/minutes-daily-drive-shorts.json")) return file({ months: { [new Date().toISOString().slice(0, 7)]: { minutes: 35, runs: 1, by_workflow: {} } } });
    if (u.includes("/actions/workflows/daily-drive.yml/runs")) return { ok: true, status: 200, text: async () => JSON.stringify({ workflow_runs: [{ id: 9, status: "completed", conclusion: "success", event: "schedule", created_at: "2026-12-16T23:20:00Z", html_url: "https://github.com/owner/shorts/actions/runs/9" }] }), headers: new Map() };
    if (u.startsWith("https://oauth2.googleapis.com/token")) {
      assert.match(String(opts.body), /refresh_token=1%2F%2Frefresh-token-SECRET/);
      return { ok: true, status: 200, json: async () => ({ access_token: "ya29.ACCESS" }) };
    }
    if (u.startsWith("https://www.googleapis.com/drive/v3/files")) {
      assert.equal(opts.headers.Authorization, "Bearer ya29.ACCESS");
      const q = new URL(u).searchParams.get("q");
      const id = q.includes("'Clipper'") ? "CLIP" : q.includes("ManualCreation") ? "" : "DAY";
      return { ok: true, status: 200, json: async () => ({ files: id ? [{ id }] : [] }) };
    }
    return { ok: false, status: 404, text: async () => "no" };
  });
  const r = await handle(cookieEvent({ httpMethod: "GET", path: "/api/drive-status", queryStringParameters: { date: "17-12-2026" }, rawUrl: "https://x/api/drive-status?date=17-12-2026" }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  const d = JSON.parse(r.body);
  assert.equal(d.connected, true);
  assert.equal(d.links.clipper, "https://drive.google.com/drive/folders/CLIP");
  assert.equal(d.links.day, "https://drive.google.com/drive/folders/DAY");
  assert.equal(d.links.manual, "");
  assert.equal(d.path_manual, "Clipper/17-12-2026/ManualCreation");
  assert.equal(d.delivered["17-12-2026"].count, 9);
  assert.equal(d.pending[0].error, undefined);
  assert.equal(d.minutes.used, 35);
  assert.equal(d.last_run.ist, "2026-12-17 04:50 IST");
  for (const s of [REFRESH, "ya29.ACCESS", "ghs_test_token", "gocspx-test-secret"]) assert.ok(!r.body.includes(s), s);
});

test("dashboard has the Drive tab, toggle, artifact mode and manual creation", () => {
  const html = fs.readFileSync(path.join(__dirname, "../../public/index.html"), "utf8");
  for (const id of ["t-drive", "tab-drive", "drtoggle", "drcount", "drart", "gdconnect", "mload", "mcount", "mgo", "hdrive"])
    assert.match(html, new RegExp(`id="${id}"`), id);
  assert.match(html, /ManualCreation/);
});
