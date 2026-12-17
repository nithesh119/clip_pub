const { test, beforeEach } = require("node:test");
const assert = require("node:assert/strict");
const path = require("path");

process.env.DASHBOARD_PASSWORD = "correct-horse";
process.env.SESSION_SECRET = "session-secret-for-tests";
process.env.ENCRYPTION_KEY = "enc-key-for-tests";
process.env.RUNNER_SECRET = "runner-secret";
process.env.BLOB_DIR = path.join(__dirname, "..", "..", "..", "..", "tmp-blobs-test");

const auth = require("../lib/auth");

beforeEach(() => { auth.attempts.clear(); });

test("login rejects a wrong password and accepts the right one", () => {
  assert.throws(() => auth.login("nope", "1.2.3.4"), /Wrong password/);
  const { token, header } = auth.login("correct-horse", "1.2.3.4");
  assert.ok(token.includes("."));
  assert.match(header, /shorts_session=/);
  assert.ok(auth.verify(token));
});

test("login is rate-limited after 5 failures", () => {
  for (let i = 0; i < 5; i++) {
    try { auth.login("bad", "9.9.9.9"); } catch { /* expected */ }
  }
  assert.throws(() => auth.login("correct-horse", "9.9.9.9"), /Too many sign-in tries/);
});

test("session cookie is required on API routes", async () => {
  const { handle } = require("../lib/handler");
  const r = await handle({ httpMethod: "GET", path: "/api/status", headers: {} });
  assert.equal(r.statusCode, 401);
});

test("runner secret protects media-fetch and runner-status", async () => {
  const { handle } = require("../lib/handler");
  const denied = await handle({ httpMethod: "POST", path: "/api/runner-status", headers: {}, body: JSON.stringify({ stage: "x" }) });
  assert.equal(denied.statusCode, 401);
  const ok = await handle({
    httpMethod: "POST",
    path: "/api/runner-status",
    headers: { "x-runner-secret": "runner-secret" },
    body: JSON.stringify({ job_id: "j1", stage: "render", frac: 0.4 }),
  });
  assert.equal(ok.statusCode, 200);
});
