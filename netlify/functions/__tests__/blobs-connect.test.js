// Netlify Blobs in Lambda-compatible functions: every entrypoint must call connectLambda(event).
const { test } = require("node:test");
const assert = require("node:assert/strict");

process.env.DASHBOARD_PASSWORD = "correct-horse";
process.env.SESSION_SECRET = "session-secret-for-tests";
process.env.ENCRYPTION_KEY = "enc-key-for-tests";
process.env.RUNNER_SECRET = "runner-secret";
process.env.GOOGLE_CLIENT_ID = "cid.apps.googleusercontent.com";
process.env.GOOGLE_CLIENT_SECRET = "gocspx-test-secret";
process.env.DASHBOARD_URL = "https://clipper.example.netlify.app";
process.env.GITHUB_REPO = "owner/shorts";
process.env.GITHUB_TOKEN = "ghs_test_token_not_real";
delete process.env.BLOB_DIR;          // behave like live Netlify, not the local file store
delete process.env.NETLIFY_SITE_ID;
delete process.env.NETLIFY_AUTH_TOKEN;

const blobs = require("@netlify/blobs");
const store = require("../lib/store");
const auth = require("../lib/auth");
const api = require("../api");
const mediaFetch = require("../media-fetch");

const SITE = "site-abc";
function lambdaEvent(extra = {}) {
  return {
    headers: { "x-nf-site-id": SITE, "x-nf-deploy-id": "deploy-1", ...(extra.headers || {}) },
    blobs: Buffer.from(JSON.stringify({ url: "https://blobs.example.test", token: "blobs-token" })).toString("base64"),
    ...extra,
  };
}
function session() {
  const { header } = auth.login("correct-horse", "10.0.0.5");
  return { cookie: header.split(";")[0] };
}

// Fake Blobs edge: records requests, keeps values in memory.
function fakeBlobsFetch() {
  const data = new Map();
  const calls = [];
  const orig = global.fetch;
  global.fetch = async (url, opt = {}) => {
    const u = String(url);
    const method = (opt.method || "GET").toUpperCase();
    calls.push({ u, method, auth: (opt.headers && (opt.headers.authorization || opt.headers.Authorization)) || "" });
    const key = u.split("?")[0];
    if (method === "PUT") { data.set(key, Buffer.from(opt.body)); return new Response(null, { status: 200, headers: { etag: '"1"' } }); }
    if (method === "DELETE") { data.delete(key); return new Response(null, { status: 204 }); }
    if (data.has(key)) return new Response(data.get(key), { status: 200, headers: { etag: '"1"' } });
    return new Response(null, { status: 404 });
  };
  return { calls, restore: () => { global.fetch = orig; } };
}

test("without connectBlobs the Lambda environment throws the reported error", () => {
  delete globalThis.netlifyBlobsContext;
  try { delete process.env.NETLIFY_BLOBS_CONTEXT; } catch { /* ignore */ }
  assert.throws(() => blobs.getStore({ name: "secrets", consistency: "strong" }),
    /environment has not been configured to use Netlify Blobs/);
});

test("api.js entrypoint connects Blobs: Connect Google Drive start works", async () => {
  const r = await api.handler(lambdaEvent({ httpMethod: "GET", path: "/api/drive-oauth/start", headers: { ...session(), "x-nf-site-id": SITE } }));
  assert.equal(r.statusCode, 302, r.body);
  assert.match(r.headers.Location, /accounts\.google\.com/);
  assert.match(decodeURIComponent(r.headers.Location), /drive\.file/);
});

test("api.js entrypoint: Drive and YouTube OAuth callbacks store the refresh token in Blobs", async () => {
  const fake = fakeBlobsFetch();
  try {
    for (const purpose of ["drive", "youtube"]) {
      const state = purpose === "drive" ? auth.sign({ purpose: "drive", exp: Date.now() + 60000 }) : "";
      const orig = global.fetch;
      global.fetch = async (url, opt) => {
        const u = String(url);
        if (u.startsWith("https://oauth2.googleapis.com/token")) {
          return new Response(JSON.stringify({ refresh_token: "1//fake-refresh", access_token: "ya29.fake" }), { status: 200 });
        }
        if (u.startsWith("https://api.github.com/")) return new Response("{}", { status: 404 });
        return orig(url, opt);
      };
      const q = `code=abc${state ? `&state=${encodeURIComponent(state)}` : ""}`;
      const r = await api.handler(lambdaEvent({ httpMethod: "GET", path: "/api/youtube-oauth/callback",
        headers: { ...session(), "x-nf-site-id": SITE },
        rawUrl: `https://clipper.example.netlify.app/api/youtube-oauth/callback?${q}`, queryStringParameters: Object.fromEntries(new URLSearchParams(q)) }));
      assert.equal(r.statusCode, 302, `${purpose}: ${r.body}`);
      assert.match(r.headers.Location, new RegExp(`${purpose}=connected`));
    }
    const puts = fake.calls.filter(c => c.method === "PUT");
    assert.ok(puts.length >= 2, "refresh tokens were written to Blobs");
    assert.ok(puts.every(c => c.u.includes(SITE)), "requests go to this site's store");
  } finally { fake.restore(); }
});

test("api.js entrypoint: status reads the Drive connection from Blobs", async () => {
  const fake = fakeBlobsFetch();
  try {
    const st = await store.getStore("secrets");
    await st.set("gdrive-refresh-token", "encrypted-placeholder");
    const r = await api.handler(lambdaEvent({ httpMethod: "GET", path: "/api/status", headers: { ...session(), "x-nf-site-id": SITE } }));
    assert.equal(r.statusCode, 200, r.body);
    assert.equal(JSON.parse(r.body).drive_connected, true);
  } finally { fake.restore(); }
});

test("media-fetch.js entrypoint connects Blobs", async () => {
  delete globalThis.netlifyBlobsContext;
  const fake = fakeBlobsFetch();
  try {
    const r = await mediaFetch.handler(lambdaEvent({ httpMethod: "GET", path: "/api/media-fetch",
      headers: { "x-runner-secret": "runner-secret", "x-nf-site-id": SITE }, queryStringParameters: { id: "up_missing" } }));
    assert.equal(r.statusCode, 404, r.body);   // reached the store instead of the environment error
  } finally { fake.restore(); }
});

test("manual NETLIFY_SITE_ID + NETLIFY_AUTH_TOKEN fallback when the event has no Blobs context", async () => {
  delete globalThis.netlifyBlobsContext;
  delete process.env.NETLIFY_BLOBS_CONTEXT;
  const fresh = () => { delete require.cache[require.resolve("../lib/store")]; return require("../lib/store"); };
  const s0 = fresh();
  s0.connectBlobs({ headers: {} });              // no event.blobs: must not throw
  await assert.rejects(s0.getStore("secrets"), /not available for this request/);
  process.env.NETLIFY_SITE_ID = SITE;
  process.env.NETLIFY_AUTH_TOKEN = "pat-test";
  try {
    const s = await s0.getStore("secrets");
    assert.equal(s.constructor.name, "_Store");
  } finally {
    delete process.env.NETLIFY_SITE_ID;
    delete process.env.NETLIFY_AUTH_TOKEN;
  }
});
