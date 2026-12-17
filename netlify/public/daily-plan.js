/* Shared daily-plan helpers (dashboard browser + Node tests). Mirrors shorts_creator/daily_plan.py. */
(function (root) {
  const MAX = 50;
  function hm(s) {
    const p = String(s || "").trim().split(":");
    const h = parseInt(p[0], 10), m = parseInt(p[1] || "0", 10);
    if (!(h >= 0 && h < 24 && m >= 0 && m < 60)) throw new Error("bad time " + s);
    return h * 60 + m;
  }
  function fmt(x) { x = ((x % 1440) + 1440) % 1440; return String(Math.floor(x / 60)).padStart(2, "0") + ":" + String(x % 60).padStart(2, "0"); }
  function clampInt(v, d, lo, hi) { let n = parseInt(v, 10); if (isNaN(n)) n = d; return Math.max(lo, Math.min(hi, n)); }
  function spreadTimes(n, start, end) {
    n = clampInt(n, 3, 1, MAX);
    const a = hm(start || "08:00"), b = hm(end || "22:00");
    if (b <= a) throw new Error("The posting window end must be after its start.");
    if (n === 1) return [fmt(Math.round((a + b) / 2))];
    const step = (b - a) / (n - 1), out = [];
    for (let i = 0; i < n; i++) { const t = fmt(Math.round(a + i * step)); if (!out.includes(t)) out.push(t); }
    return out;
  }
  function backlogNote(n, lim) {
    n = clampInt(n, 3, 1, MAX); lim = clampInt(lim, 6, 1, 200);
    const today = Math.min(n, lim), roll = Math.max(0, n - lim);
    if (roll === 0) return { level: "ok", text: `${n}/day set, all ${today} can upload today (limit ${lim}).` };
    return { level: "warn", text: `${n}/day set, ${today} upload today, ${roll} roll to tomorrow — backlog will grow by about ${roll} short(s) a day.` };
  }
  function nextDailyRunIST(now) {
    now = now ? new Date(now) : new Date();
    const c = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 3, 30, 0));
    if (c <= now) c.setUTCDate(c.getUTCDate() + 1);
    const ist = new Date(c.getTime() + 330 * 60000);
    return ist.toISOString().slice(0, 16).replace("T", " ") + " IST";
  }
  const api = { spreadTimes, backlogNote, nextDailyRunIST, MAX_SHORTS_PER_DAY: MAX };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.DailyPlan = api;
})(typeof window !== "undefined" ? window : globalThis);
