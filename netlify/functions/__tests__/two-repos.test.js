const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");

process.env.DASHBOARD_PASSWORD = "correct-horse";
process.env.SESSION_SECRET = "session-secret-for-tests";
process.env.ENCRYPTION_KEY = "enc-key-for-tests";
process.env.BLOB_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "shorts-blobs-two-"));
process.env.GITHUB_REPO_PRIVATE = "owner/shorts-private";
process.env.GITHUB_REPO_PUBLIC = "owner/shorts-public";
process.env.GITHUB_TOKEN = "ghs_test_token_not_real";
delete process.env.GITHUB_REPO;

const auth = require("../lib/auth");
const { handle } = require("../lib/handler");
const gh = require("../lib/github");

function ev(method, p, body) {
  const { header } = auth.login("correct-horse", "10.0.0.9");
  return { httpMethod: method, path: p, headers: { cookie: header.split(";")[0] }, body: body ? JSON.stringify(body) : undefined };
}
const reply = (status, data) => new Response(data == null ? "" : JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

test("repo selection: private is primary, fallback to GITHUB_REPO", () => {
  assert.deepEqual(gh.repoKeys(), ["private", "public"]);
  assert.equal(gh.primaryKey(), "private");
  assert.equal(gh.keyFor("public"), "public");
});

test("manual creation dispatches to the chosen repo", async () => {
  const calls = [];
  const orig = global.fetch;
  global.fetch = async (url, opt = {}) => {
    calls.push({ url: String(url), method: opt.method || "GET", body: opt.body });
    if (String(url).includes("/dispatches")) return new Response(null, { status: 204 });
    if (String(url).includes("/runs")) return reply(200, { workflow_runs: [{ id: 5, status: "queued" }] });
    return reply(404, {});
  };
  try {
    const r = await handle(ev("POST", "/api/drive-manual", { video_ids: ["dQw4w9wgXcQ"], count: 3, repo: "public" }));
    assert.equal(r.statusCode, 200);
    const d = JSON.parse(r.body);
    assert.equal(d.repo_key, "public");
    assert.ok(calls.some(c => c.url.includes("/repos/owner/shorts-public/actions/workflows/daily-drive.yml/dispatches")));
    assert.ok(!calls.some(c => c.url.includes("shorts-private") && c.url.includes("/dispatches")));
  } finally { global.fetch = orig; }
});

test("settings are synced to the other repo", async () => {
  const puts = [];
  const orig = global.fetch;
  global.fetch = async (url, opt = {}) => {
    const u = String(url);
    if ((opt.method || "GET") === "PUT") { puts.push(u); return reply(200, {}); }
    if (u.includes("/contents/")) return reply(404, {});
    return reply(200, {});
  };
  try {
    const r = await handle(ev("POST", "/api/autopilot-config", { daily_runner: "public", drive_daily_count: 9 }));
    assert.equal(r.statusCode, 200);
    assert.ok(puts.some(u => u.includes("shorts-private/contents/config/autopilot.json")));
    assert.ok(puts.some(u => u.includes("shorts-public/contents/config/autopilot.json")));
  } finally { global.fetch = orig; }
});

test("clear artifacts deletes in both repos, keeps pending retries by default", async () => {
  const deleted = [];
  const orig = global.fetch;
  const arts = {
    "shorts-private": [{ id: 1, name: "shorts-16-12-2026", size_in_bytes: 1000 }, { id: 2, name: "shorts-manual-17-12-2026-9", size_in_bytes: 500 }],
    "shorts-public": [{ id: 3, name: "shorts-17-12-2026", size_in_bytes: 2000 }],
  };
  global.fetch = async (url, opt = {}) => {
    const u = String(url);
    const repo = u.includes("shorts-public") ? "shorts-public" : "shorts-private";
    if (u.includes("/contents/state/drive_state.json")) {
      return reply(200, { content: Buffer.from(JSON.stringify({ pending: [{ artifact: "shorts-manual-17-12-2026-9" }] })).toString("base64") });
    }
    if ((opt.method || "GET") === "DELETE") { deleted.push(u); return new Response(null, { status: 204 }); }
    if (u.includes("/actions/artifacts?")) return reply(200, { artifacts: arts[repo] });
    return reply(404, {});
  };
  try {
    const r = await handle(ev("POST", "/api/artifacts-clear", { repo: "both" }));
    const d = JSON.parse(r.body);
    assert.equal(d.deleted, 2);
    assert.equal(d.freed_bytes, 3000);
    assert.ok(!deleted.some(u => u.endsWith("/artifacts/2")));
    const r2 = await handle(ev("POST", "/api/artifacts-clear", { repo: "private", keep_pending: false }));
    assert.equal(JSON.parse(r2.body).deleted, 2);
  } finally { global.fetch = orig; }
});
