const { test, mock, before } = require("node:test");
const assert = require("node:assert/strict");
const path = require("path");
const fs = require("fs");
const os = require("os");

const blobDir = fs.mkdtempSync(path.join(os.tmpdir(), "shorts-blobs-"));
process.env.DASHBOARD_PASSWORD = "correct-horse";
process.env.SESSION_SECRET = "session-secret-for-tests";
process.env.ENCRYPTION_KEY = "enc-key-for-tests";
process.env.RUNNER_SECRET = "runner-secret";
process.env.BLOB_DIR = blobDir;
process.env.GITHUB_REPO = "owner/shorts";
process.env.GITHUB_TOKEN = "ghs_test_token_not_real";
process.env.POSTIZ_API_KEY = "postiz-test-key";
process.env.POSTIZ_API_URL = "https://api.postiz.com";
process.env.YOUTUBE_API_KEY = "yt-test-key";

const auth = require("../lib/auth");
const { handle } = require("../lib/handler");

function cookieEvent(extra={}) {
  const { header } = auth.login("correct-horse", "10.0.0.1");
  const cookie = header.split(";")[0];
  return { headers: { cookie, ...(extra.headers||{}) }, ...extra };
}

test("login sets a session cookie", async () => {
  const r = await handle({ httpMethod: "POST", path: "/api/login", headers: {}, body: JSON.stringify({ password: "correct-horse" }) });
  assert.equal(r.statusCode, 200);
  assert.match(r.headers["Set-Cookie"], /shorts_session=/);
});

test("create dispatches a workflow and does not echo the token", async () => {
  const calls = [];
  mock.method(global, "fetch", async (url, opts) => {
    calls.push({ url: String(url), method: opts && opts.method, body: opts && opts.body });
    if (String(url).includes("/dispatches")) return { ok: true, status: 204, text: async () => "" };
    if (String(url).includes("/runs")) return { ok: true, status: 200, text: async () => JSON.stringify({ workflow_runs: [{ id: 99, name: "Create shorts", status: "queued", conclusion: null, html_url: "https://github.com/owner/shorts/actions/runs/99", created_at: "2026-12-06T00:00:00Z", updated_at: "2026-12-06T00:00:00Z", path: ".github/workflows/create-shorts.yml", event: "workflow_dispatch" }] }), headers: new Map() };
    return { ok: false, status: 404, text: async () => "no" };
  });
  const r = await handle(cookieEvent({ httpMethod: "POST", path: "/api/create", body: JSON.stringify({ source_url: "https://youtu.be/aaaaaaaaaaa", settings: { clips: 3 } }) }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  const d = JSON.parse(r.body);
  assert.equal(d.run.id, 99);
  assert.ok(!JSON.stringify(d).includes("ghs_test_token"));
  assert.ok(calls[0].url.includes("create-shorts.yml/dispatches"));
});

test("cancel run posts to GitHub", async () => {
  mock.method(global, "fetch", async (url, opts) => {
    assert.ok(String(url).endsWith("/actions/runs/55/cancel"));
    assert.equal(opts.method, "POST");
    return { ok: true, status: 202, text: async () => "" };
  });
  const r = await handle(cookieEvent({ httpMethod: "POST", path: "/api/runs/55/cancel" }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200);
});

test("autopilot-config GET/POST uses GitHub contents API", async () => {
  let stored = null;
  mock.method(global, "fetch", async (url, opts) => {
    const u = String(url);
    if (u.includes("/contents/config/autopilot.json") && (!opts || opts.method === "GET" || !opts.method)) {
      if (!stored) return { ok: false, status: 404, text: async () => JSON.stringify({ message: "Not Found" }) };
      return { ok: true, status: 200, text: async () => JSON.stringify({ sha: "abc", content: Buffer.from(stored).toString("base64") }) };
    }
    if (u.includes("/contents/config/autopilot.json.example")) {
      const ex = JSON.stringify({ source: "cc", min_views: 50000 });
      return { ok: true, status: 200, text: async () => JSON.stringify({ sha: "ex", content: Buffer.from(ex).toString("base64") }) };
    }
    if (u.includes("/contents/config/autopilot.json") && opts && opts.method === "PUT") {
      const body = JSON.parse(opts.body);
      stored = Buffer.from(body.content, "base64").toString("utf8");
      return { ok: true, status: 200, text: async () => JSON.stringify({ content: { sha: "new" } }) };
    }
    return { ok: false, status: 404, text: async () => "no" };
  });
  const g = await handle(cookieEvent({ httpMethod: "GET", path: "/api/autopilot-config" }));
  assert.equal(JSON.parse(g.body).config.source, "cc");
  const p = await handle(cookieEvent({ httpMethod: "POST", path: "/api/autopilot-config", body: JSON.stringify({ topics: "science", source: "cc" }) }));
  mock.restoreAll();
  assert.equal(p.statusCode, 200, p.body);
  assert.equal(JSON.parse(p.body).config.topics, "science");
  assert.ok(stored.includes("science"));
});

test("Postiz list is proxied and the key is not returned", async () => {
  mock.method(global, "fetch", async (url, opts) => {
    assert.ok(String(url).includes("/public/v1/integrations"));
    assert.equal(opts.headers.Authorization, "postiz-test-key");
    return { ok: true, json: async () => [{ id: "ch1", name: "My YT", identifier: "youtube" }] };
  });
  const r = await handle(cookieEvent({ httpMethod: "GET", path: "/api/postiz" }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200);
  const d = JSON.parse(r.body);
  assert.equal(d.channels[0].id, "ch1");
  assert.ok(!r.body.includes("postiz-test-key"));
});

test("upload-init rejects oversized files", async () => {
  process.env.MAX_UPLOAD_MB = "1";
  const r = await handle(cookieEvent({ httpMethod: "POST", path: "/api/upload-init", body: JSON.stringify({ name: "big.mp4", size: 5 * 1024 * 1024 }) }));
  assert.equal(r.statusCode, 400);
  assert.match(r.body, /too large/i);
});

test("status never includes secret values", async () => {
  const r = await handle(cookieEvent({ httpMethod: "GET", path: "/api/status" }));
  assert.equal(r.statusCode, 200);
  const d = JSON.parse(r.body);
  assert.equal(d.postiz, true);
  assert.equal(d.youtube_api, true);
  assert.ok(!r.body.includes("postiz-test-key"));
  assert.ok(!r.body.includes("yt-test-key"));
  assert.ok(!r.body.includes("ghs_test"));
});
