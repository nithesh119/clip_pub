/** YouTube Data API v3 Creative Commons search (server-side, quota-aware). */
"use strict";

const TITLE_SKIP = /official\s+(music\s+)?video|official\s+audio|official\s+trailer|\bfull\s+(movie|film|album|episode)\b|\bS\d{2}E\d{2}\b|\blyrics?\b|\bsoundtrack\b|\b(teaser|trailer)\b|\bofficial\s+mv\b/i;

function key() {
  const k = process.env.YOUTUBE_API_KEY || "";
  if (!k) {
    const err = new Error("YOUTUBE_API_KEY is not set on the Netlify site (or GitHub secret).");
    err.statusCode = 400;
    throw err;
  }
  return k;
}

function isoDuration(s) {
  const m = /PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?/.exec(s || "");
  if (!m) return 0;
  return +(m[1] || 0) * 3600 + +(m[2] || 0) * 60 + +(m[3] || 0);
}

function hoursSince(iso) {
  const t = Date.parse(iso || "");
  if (!t) return 1;
  return Math.max((Date.now() - t) / 3600000, 1 / 60);
}

function score(v) {
  const views = +v.views || 0;
  const vph = views / hoursSince(v.published);
  const eng = views ? ((+v.likes || 0) + (+v.comments || 0)) / views : 0;
  return vph + eng * 10000;
}

function skipTitle(title, enabled) {
  if (!enabled) return false;
  return TITLE_SKIP.test(title || "");
}

async function yt(path, params, quota) {
  const u = new URL(`https://www.googleapis.com/youtube/v3/${path}`);
  u.searchParams.set("key", key());
  for (const [k, v] of Object.entries(params || {})) {
    if (v !== undefined && v !== null && v !== "") u.searchParams.set(k, String(v));
  }
  const res = await fetch(u);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = (data.error && data.error.message) || `YouTube API ${res.status}`;
    const err = new Error(msg);
    err.statusCode = res.status;
    throw err;
  }
  return data;
}

async function candidates(opts) {
  const o = opts || {};
  const windowDays = +(o.window_days || 30);
  const minViews = +(o.min_views || 50000);
  const minSec = +(o.min_minutes || 3) * 60;
  const maxSec = +(o.max_minutes || 90) * 60;
  const skipMusic = o.skip_music !== false;
  const skipTitles = o.skip_title_filters !== false;
  const publishedAfter = new Date(Date.now() - windowDays * 86400000).toISOString();
  const used = new Set(o.used || []);
  const block = new Set(o.blocklist || []);
  const quota = { used: 0, searches: 0, videos_list: 0 };
  const plan = [
    { order: "viewCount", videoDuration: "medium" },
    { order: "viewCount", videoDuration: "long" },
    { order: "date", videoDuration: "medium" },
  ].slice(0, Math.max(1, Math.min(+(o.max_search_calls || 3), 4)));

  const ids = [];
  const seen = new Set();
  for (const pass of plan) {
    const data = await yt("search", {
      part: "id",
      type: "video",
      videoLicense: "creativeCommon",
      order: pass.order,
      videoDuration: pass.videoDuration,
      publishedAfter,
      maxResults: 25,
      q: o.topics || undefined,
      relevanceLanguage: o.language || undefined,
      regionCode: o.region || undefined,
    });
    quota.used += 100;
    quota.searches += 1;
    for (const it of data.items || []) {
      const id = it.id && it.id.videoId;
      if (id && !seen.has(id) && !used.has(id)) {
        seen.add(id);
        ids.push(id);
      }
    }
  }
  const videos = [];
  for (let i = 0; i < ids.length; i += 50) {
    const batch = ids.slice(i, i + 50);
    const data = await yt("videos", {
      part: "snippet,statistics,contentDetails,status",
      id: batch.join(","),
    });
    quota.used += 1;
    quota.videos_list += 1;
    for (const it of data.items || []) {
      const st = it.status || {};
      if (used.has(it.id)) continue;
      if (st.license !== "creativeCommon") continue;
      if (st.privacyStatus && st.privacyStatus !== "public") continue;
      if (st.uploadStatus && st.uploadStatus !== "processed") continue;
      if (st.rejectionReason) continue;
      if (st.madeForKids || st.selfDeclaredMadeForKids) continue;
      if ((it.snippet || {}).liveBroadcastContent && it.snippet.liveBroadcastContent !== "none") continue;
      if (st.ageGated || st.contentRating) {
        // age-restricted videos often have ytRating:ytAgeRestricted in contentRating
        const cr = st.ageGated || (it.contentDetails && it.contentDetails.contentRating && it.contentDetails.contentRating.ytRating);
        if (cr === "ytAgeRestricted") continue;
      }
      const det = it.contentDetails || {};
      if (det.contentRating && det.contentRating.ytRating === "ytAgeRestricted") continue;
      const sn = it.snippet || {};
      if (skipMusic && String(sn.categoryId) === "10") continue;
      if (skipTitles && skipTitle(sn.title, true)) continue;
      const ch = sn.channelId || "";
      if (block.has(ch)) continue;
      const dur = isoDuration(det.duration);
      if (dur < minSec || dur > maxSec) continue;
      const views = +((it.statistics || {}).viewCount || 0);
      if (views < minViews) continue;
      const rec = {
        id: it.id,
        title: sn.title,
        channel: sn.channelTitle,
        channel_id: ch,
        published: sn.publishedAt,
        views,
        likes: +((it.statistics || {}).likeCount || 0),
        comments: +((it.statistics || {}).commentCount || 0),
        duration_sec: dur,
        duration: `${Math.round(dur / 60)} min`,
        license: st.license,
        url: `https://www.youtube.com/watch?v=${it.id}`,
        thumbnail: (sn.thumbnails && (sn.thumbnails.medium || sn.thumbnails.default) || {}).url || "",
        categoryId: sn.categoryId,
      };
      rec.score = score(rec);
      videos.push(rec);
    }
  }
  videos.sort((a, b) => b.score - a.score);
  return { videos, quota, publishedAfter };
}

function attribution(v) {
  const url = v.url || v.source_url || "";
  const m = /(?:v=|\/shorts\/|youtu\.be\/)([\w-]{11})/.exec(url);
  const link = m ? `https://youtu.be/${m[1]}` : url;
  return `Courtesy: "${String(v.title || v.source_title || "").replace(/"/g, "'")}" by ${v.channel || v.source_channel || ""} (CC BY) ${link}`;
}

module.exports = { candidates, score, isoDuration, skipTitle, TITLE_SKIP, attribution };
