const { test, mock } = require("node:test");
const assert = require("node:assert/strict");

process.env.YOUTUBE_API_KEY = "test-yt-key";

const ytcc = require("../lib/youtube");

function searchItems(ids) {
  return { items: ids.map((id) => ({ id: { videoId: id } })) };
}

function video({ id, license="creativeCommon", title="A useful talk about science", channel="Edu",
                 channelId="UCok", categoryId="27", views=80000, likes=1000, comments=80,
                 duration="PT12M", published, live="none", kids=false, age=false }) {
  return {
    id,
    snippet: { title, channelTitle: channel, channelId, categoryId, publishedAt: published || new Date(Date.now()-3*3600e3).toISOString(), liveBroadcastContent: live, thumbnails: { medium: { url: "http://t/i.jpg" } } },
    statistics: { viewCount: String(views), likeCount: String(likes), commentCount: String(comments) },
    contentDetails: { duration, contentRating: age ? { ytRating: "ytAgeRestricted" } : {} },
    status: { license, privacyStatus: "public", uploadStatus: "processed", madeForKids: kids },
  };
}

test("licence is verified and search-only CC is not trusted", async () => {
  const calls = [];
  mock.method(global, "fetch", async (url) => {
    const u = String(url);
    calls.push(u);
    if (u.includes("/search?")) return { ok: true, json: async () => searchItems(["GOODVIDEO1", "NOTREALLYCC"]) };
    if (u.includes("/videos?")) return { ok: true, json: async () => ({ items: [
      video({ id: "GOODVIDEO1", license: "creativeCommon", views: 90000 }),
      video({ id: "NOTREALLYCC", license: "youtube", views: 500000 }),
    ] }) };
    throw new Error("unexpected " + u);
  });
  const res = await ytcc.candidates({ max_search_calls: 1, min_views: 50000, window_days: 30, min_minutes: 3, max_minutes: 90 });
  mock.restoreAll();
  const ids = res.videos.map((v) => v.id);
  assert.deepEqual(ids, ["GOODVIDEO1"]);
  assert.equal(res.videos[0].license, "creativeCommon");
  assert.equal(res.quota.used, 101); // 100 search + 1 videos.list
  assert.ok(calls.some((c) => c.includes("videoLicense=creativeCommon")));
});

test("filters: used ids, blocklist, music, titles, live, kids, age, length, min views", async () => {
  mock.method(global, "fetch", async (url) => {
    const u = String(url);
    if (u.includes("/search?")) return { ok: true, json: async () => searchItems(["USEDXXXXXX", "BLOCKEDCH1", "MUSICTRACK1", "FULLMOVIE01", "LIVENOWXXXX", "KIDSVIDEO01", "AGERESTXXX", "SHORTCLIP01", "LOWVIEWSXXX", "KEEPERVID1"]) };
    if (u.includes("/videos?")) return { ok: true, json: async () => ({ items: [
      video({ id: "USEDXXXXXX", title: "Already used talk" }),
      video({ id: "BLOCKEDCH1", channelId: "UCblocked", title: "Blocked channel talk" }),
      video({ id: "MUSICTRACK1", categoryId: "10", title: "Some song performance" }),
      video({ id: "FULLMOVIE01", title: "The Official Trailer for a big film" }),
      video({ id: "LIVENOWXXXX", live: "live", title: "Live science stream" }),
      video({ id: "KIDSVIDEO01", kids: true, title: "A classroom science talk" }),
      video({ id: "AGERESTXXX", age: true, title: "An adult lecture series" }),
      video({ id: "SHORTCLIP01", duration: "PT1M", title: "A one minute science clip" }),
      video({ id: "LOWVIEWSXXX", views: 200, title: "A quiet science talk" }),
      video({ id: "KEEPERVID1", views: 120000, title: "A great science talk", likes: 4000, comments: 200 }),
    ] }) };
    throw new Error(u);
  });
  const res = await ytcc.candidates({
    max_search_calls: 1, min_views: 50000, used: ["USEDXXXXXX"], blocklist: ["UCblocked"],
  });
  mock.restoreAll();
  assert.deepEqual(res.videos.map((v) => v.id), ["KEEPERVID1"]);
});

test("scoring prefers faster views and engagement", () => {
  const now = Date.now();
  const a = { views: 100000, likes: 100, comments: 10, published: new Date(now - 10*3600e3).toISOString() };
  const b = { views: 100000, likes: 100, comments: 10, published: new Date(now - 100*3600e3).toISOString() };
  assert.ok(ytcc.score(a) > ytcc.score(b));
  const hot = { views: 50000, likes: 8000, comments: 2000, published: new Date(now - 10*3600e3).toISOString() };
  const cold = { views: 50000, likes: 10, comments: 1, published: new Date(now - 10*3600e3).toISOString() };
  assert.ok(ytcc.score(hot) > ytcc.score(cold));
});

test("attribution line format", () => {
  const line = ytcc.attribution({ title: "A Talk", channel: "Edu", url: "https://www.youtube.com/watch?v=VID" });
  assert.equal(line, 'Courtesy: "A Talk" by Edu (CC BY) https://www.youtube.com/watch?v=VID');
});

test("courtesy line uses the youtu.be short link for YouTube videos", () => {
  const line = ytcc.attribution({ title: 'Say "hi"', channel: "Edu", url: "https://www.youtube.com/watch?v=dQw4w9wgXcQ" });
  assert.equal(line, `Courtesy: "Say 'hi'" by Edu (CC BY) https://youtu.be/dQw4w9wgXcQ`);
});
