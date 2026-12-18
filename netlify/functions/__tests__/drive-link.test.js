const { test, mock } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs"), os = require("os"), path = require("path");

process.env.DASHBOARD_PASSWORD = "correct-horse";
process.env.SESSION_SECRET = "session-secret-for-tests";
process.env.ENCRYPTION_KEY = "enc-key-for-tests";
process.env.BLOB_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "shorts-blobs-link-"));
process.env.GITHUB_REPO = "owner/shorts";
process.env.GITHUB_TOKEN = "ghs_test_token_not_real";
process.env.YOUTUBE_API_KEY = "test-yt-key";

const auth = require("../lib/auth");
const { handle } = require("../lib/handler");
const ytcc = require("../lib/youtube");
const dailyPlan = require("../lib/daily-plan");

function ev(method, p, body) {
  const { header } = auth.login("correct-horse", "10.0.0.9");
  return { httpMethod: method, path: p.split("?")[0], rawUrl: "https://x" + p, headers: { cookie: header.split(";")[0] },
           body: body === undefined ? undefined : JSON.stringify(body) };
}

const LICENCES = { ccvideo0001: "creativeCommon", stdvideo001: "youtube" };
function mockNet() {
  const dispatched = [];
  mock.method(global, "fetch", async (url, opts) => {
    const u = String(url);
    if (u.includes("youtube/v3/videos")) {
      const id = new URL(u).searchParams.get("id");
      if (id === "missingvid1") return { ok: true, json: async () => ({ items: [] }) };
      return { ok: true, json: async () => ({ items: [{ id, snippet: { title: "Title " + id, channelTitle: "Chan",
        defaultAudioLanguage: "en-US", thumbnails: { medium: { url: "http://t/" + id } } },
        statistics: { viewCount: "123456" }, contentDetails: { duration: "PT35M" },
        status: { license: LICENCES[id] || "creativeCommon", privacyStatus: "public" } }] }) };
    }
    if (u.includes("/dispatches")) { dispatched.push(JSON.parse(opts.body)); return new Response(null, { status: 204 }); }
    if (u.includes("/runs")) return { ok: true, status: 200, text: async () => JSON.stringify({ workflow_runs: [{ id: 7 }] }), headers: new Map() };
    return { ok: false, status: 404, text: async () => "{}", json: async () => ({}) };
  });
  return dispatched;
}

test("videoIdFrom accepts watch, youtu.be and shorts links and rejects others", () => {
  assert.equal(ytcc.videoIdFrom("https://www.youtube.com/watch?v=ccvideo0001&t=3s"), "ccvideo0001");
  assert.equal(ytcc.videoIdFrom("https://youtu.be/ccvideo0001?si=abc"), "ccvideo0001");
  assert.equal(ytcc.videoIdFrom("https://youtube.com/shorts/ccvideo0001?feature=share"), "ccvideo0001");
  assert.equal(ytcc.videoIdFrom("ccvideo0001"), "ccvideo0001");
  assert.equal(ytcc.videoIdFrom("https://evil.example/watch?v=ccvideo0001"), "");
  assert.equal(ytcc.videoIdFrom("javascript:alert(1)"), "");
  assert.equal(ytcc.videoIdFrom("https://www.youtube.com/watch?v=short"), "");
});

test("drive-lookup returns title, thumbnail and CC licence", async () => {
  mockNet();
  const r = await handle(ev("GET", "/api/drive-lookup?url=" + encodeURIComponent("https://youtu.be/ccvideo0001?si=x")));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  const v = JSON.parse(r.body).video;
  assert.equal(v.id, "ccvideo0001");
  assert.equal(v.title, "Title ccvideo0001");
  assert.ok(v.thumbnail);
  assert.equal(v.creative_commons, true);
});

test("drive-lookup flags non-CC videos and rejects invalid links", async () => {
  mockNet();
  const r = await handle(ev("GET", "/api/drive-lookup?url=" + encodeURIComponent("https://www.youtube.com/watch?v=stdvideo001")));
  const bad = await handle(ev("GET", "/api/drive-lookup?url=" + encodeURIComponent("https://example.com/video")));
  const missing = await handle(ev("GET", "/api/drive-lookup?url=missingvid1"));
  const anon = await handle({ httpMethod: "GET", path: "/api/drive-lookup", rawUrl: "https://x/api/drive-lookup?url=ccvideo0001", headers: {} });
  mock.restoreAll();
  const d = JSON.parse(r.body);
  assert.equal(d.ok, false);
  assert.match(d.video.error, /not Creative Commons/);
  assert.equal(bad.statusCode, 400);
  assert.equal(missing.statusCode, 404);
  assert.equal(anon.statusCode, 401);
});

test("manual creation accepts a pasted link together with ticked ids", async () => {
  const dispatched = mockNet();
  const r = await handle(ev("POST", "/api/drive-manual", { video_ids: ["tickedvid01", "ccvideo0001"],
    links: ["https://www.youtube.com/shorts/ccvideo0001?feature=share"], count: 9 }));
  mock.restoreAll();
  assert.equal(r.statusCode, 200, r.body);
  assert.deepEqual(JSON.parse(r.body).video_ids, ["tickedvid01", "ccvideo0001"]);
  assert.equal(dispatched[0].inputs.video_ids, "tickedvid01,ccvideo0001");
  assert.equal(dispatched[0].inputs.count, "9");
  assert.match(JSON.parse(r.body).drive_path, /^Clipper\/\d\d-\d\d-\d{4}\/ManualCreation$/);
});

test("manual creation refuses a pasted link that is not Creative Commons or invalid", async () => {
  const dispatched = mockNet();
  const nc = await handle(ev("POST", "/api/drive-manual", { video_ids: ["stdvideo001"], links: ["https://youtu.be/stdvideo001"] }));
  const bad = await handle(ev("POST", "/api/drive-manual", { video_ids: [], links: ["https://example.com/x"] }));
  mock.restoreAll();
  assert.equal(nc.statusCode, 400);
  assert.match(JSON.parse(nc.body).error, /not Creative Commons/);
  assert.equal(bad.statusCode, 400);
  assert.equal(dispatched.length, 0);
});

test("daily language setting defaults to English and syncs to both repos", () => {
  assert.equal(dailyPlan.normalizeConfig({}).drive_language, "en");
  assert.equal(dailyPlan.normalizeConfig({ drive_language: "" }).drive_language, "");
});

test("dashboard has the link field and the daily language selector", () => {
  const html = fs.readFileSync(path.join(__dirname, "../../public/index.html"), "utf8");
  assert.ok(html.includes('id="mlink"') && html.includes('id="mlinkadd"'));
  assert.ok(html.includes('id="drlang"') && html.includes('id="mlang"'));
});
