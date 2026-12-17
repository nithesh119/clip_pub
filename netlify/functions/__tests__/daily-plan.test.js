const { test, mock } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");

process.env.DASHBOARD_PASSWORD = process.env.DASHBOARD_PASSWORD || "correct-horse";
process.env.SESSION_SECRET = process.env.SESSION_SECRET || "session-secret-for-tests";
process.env.ENCRYPTION_KEY = process.env.ENCRYPTION_KEY || "enc-key-for-tests";
process.env.BLOB_DIR = process.env.BLOB_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "shorts-blobs-"));
process.env.GITHUB_REPO = process.env.GITHUB_REPO || "owner/shorts";
process.env.GITHUB_TOKEN = process.env.GITHUB_TOKEN || "ghs_test_token_not_real";

const auth = require("../lib/auth");
const { handle } = require("../lib/handler");
const plan = require("../lib/daily-plan");
const browser = require("../../public/daily-plan.js");

function cookieEvent(extra = {}) {
  const { header } = auth.login("correct-horse", "10.0.0.2");
  const cookie = header.split(";")[0];
  return { headers: { cookie, ...(extra.headers || {}) }, ...extra };
}

test("spread times evenly across 08:00-22:00", () => {
  assert.deepEqual(plan.spreadTimes(1), ["15:00"]);
  assert.deepEqual(plan.spreadTimes(3), ["08:00", "15:00", "22:00"]);
  assert.deepEqual(plan.spreadTimes(8), ["08:00", "10:00", "12:00", "14:00", "16:00", "18:00", "20:00", "22:00"]);
  assert.deepEqual(browser.spreadTimes(8), plan.spreadTimes(8));
});

test("backlog note shows computed numbers above the limit", () => {
  const n = browser.backlogNote(8, 6);
  assert.equal(n.level, "warn");
  assert.equal(n.text, "8/day set, 6 upload today, 2 roll to tomorrow — backlog will grow by about 2 short(s) a day.");
  assert.equal(browser.backlogNote(3, 6).level, "ok");
});

test("next daily run is 09:00 IST", () => {
  assert.equal(plan.nextDailyRunIST("2026-12-09T01:00:00Z"), "2026-12-09 09:00 IST");
  assert.equal(plan.nextDailyRunIST("2026-12-09T04:00:00Z"), "2026-12-10 09:00 IST");
});

test("normalize keeps manual times and clamps count to 1..50", () => {
  const m = plan.normalizeConfig({ shorts_per_day: 5, times_manual: true, times: "09:00, 21:00" }, {});
  assert.deepEqual(m.times, ["09:00", "21:00"]);
  assert.equal(plan.normalizeConfig({ shorts_per_day: 99 }, {}).shorts_per_day, 50);
  assert.equal(plan.normalizeConfig({ shorts_per_day: 0 }, {}).shorts_per_day, 1);
});

function githubMock(initial) {
  const state = { stored: initial ? JSON.stringify(initial) : null, puts: [] };
  mock.method(global, "fetch", async (url, opts) => {
    const u = String(url);
    const method = (opts && opts.method) || "GET";
    if (u.includes("/actions/workflows/daily-shorts.yml/runs")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ workflow_runs: [
        { id: 7, status: "completed", conclusion: "success", event: "schedule", created_at: "2026-12-08T03:30:00Z" }] }), headers: new Map() };
    }
    if (u.includes("/contents/config/autopilot.json") && method === "GET") {
      if (!state.stored) return { ok: false, status: 404, text: async () => JSON.stringify({ message: "Not Found" }) };
      return { ok: true, status: 200, text: async () => JSON.stringify({ sha: "abc", content: Buffer.from(state.stored).toString("base64") }) };
    }
    if (u.includes("/contents/config/autopilot.json.example")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ sha: "ex", content: Buffer.from("{}").toString("base64") }) };
    }
    if (u.includes("/contents/config/autopilot.json") && method === "PUT") {
      const body = JSON.parse(opts.body);
      state.stored = Buffer.from(body.content, "base64").toString("utf8");
      state.puts.push(state.stored);
      return { ok: true, status: 200, text: async () => JSON.stringify({ content: { sha: "new" } }) };
    }
    return { ok: false, status: 404, text: async () => "no" };
  });
  return state;
}

test("saving shorts_per_day 8 spreads 8 times and keeps upload limit", async () => {
  const st = githubMock({ uploads_enabled: true });
  const r = await handle(cookieEvent({ httpMethod: "POST", path: "/api/autopilot-config",
    body: JSON.stringify({ shorts_per_day: 8, daily_uploads: 6, times_manual: false }) }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  const c = JSON.parse(st.stored);
  assert.equal(c.shorts_per_day, 8);
  assert.equal(c.clips, 8);
  assert.equal(c.times.length, 8);
  assert.equal(c.daily_uploads, 6);
});

test("uploads toggle persists uploads_enabled without changing the count", async () => {
  const st = githubMock({ shorts_per_day: 8, uploads_enabled: true });
  const r = await handle(cookieEvent({ httpMethod: "POST", path: "/api/autopilot-config",
    body: JSON.stringify({ uploads_enabled: false }) }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  const c = JSON.parse(st.stored);
  assert.equal(c.uploads_enabled, false);
  assert.equal(c.shorts_per_day, 8);
});

test("automation-status reports ON/OFF, last run and next run in IST, needs login", async () => {
  const anon = await handle({ httpMethod: "GET", path: "/api/automation-status", headers: {} });
  assert.equal(anon.statusCode, 401);
  githubMock({ uploads_enabled: false, shorts_per_day: 8, daily_uploads: 6 });
  const r = await handle(cookieEvent({ httpMethod: "GET", path: "/api/automation-status" }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  const d = JSON.parse(r.body);
  assert.equal(d.uploads_enabled, false);
  assert.equal(d.shorts_per_day, 8);
  assert.equal(d.last_run.ist, "2026-12-08 09:00 IST");
  assert.match(d.next_run_ist, /09:00 IST$/);
  assert.ok(!r.body.includes("ghs_test_token"));
});

test("dashboard has Shorts per day input and uploads toggle", () => {
  const html = fs.readFileSync(path.join(__dirname, "../../public/index.html"), "utf8");
  assert.match(html, /Shorts per day/);
  assert.match(html, /id="aspd"[^>]*max="50"/);
  assert.match(html, /Daily YouTube upload limit \(quota\)/);
  assert.match(html, /yt_api_form/);
  assert.match(html, /id="uptoggle"/);
  assert.match(html, /id="hupstate"/);
});
