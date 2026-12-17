/** Session cookie + login rate-limit. Never logs the password. */
"use strict";

const crypto = require("crypto");

const COOKIE = "shorts_session";
const WINDOW_MS = 15 * 60 * 1000;
const MAX_TRIES = 5;
const attempts = new Map();

function secret() {
  const s = process.env.SESSION_SECRET || process.env.DASHBOARD_PASSWORD || "";
  if (!s) throw new Error("SESSION_SECRET or DASHBOARD_PASSWORD is not set.");
  return s;
}

function sign(payload) {
  const body = Buffer.from(JSON.stringify(payload)).toString("base64url");
  const mac = crypto.createHmac("sha256", secret()).update(body).digest("base64url");
  return `${body}.${mac}`;
}

function verify(token) {
  if (!token || !token.includes(".")) return null;
  const [body, mac] = token.split(".");
  const expect = crypto.createHmac("sha256", secret()).update(body).digest("base64url");
  const a = Buffer.from(mac);
  const b = Buffer.from(expect);
  if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) return null;
  const data = JSON.parse(Buffer.from(body, "base64url").toString("utf8"));
  if (!data.exp || data.exp < Date.now()) return null;
  return data;
}

function parseCookies(header) {
  const out = {};
  for (const part of String(header || "").split(";")) {
    const i = part.indexOf("=");
    if (i > 0) out[part.slice(0, i).trim()] = decodeURIComponent(part.slice(i + 1).trim());
  }
  return out;
}

function cookieHeader(token, maxAgeSec) {
  const parts = [
    `${COOKIE}=${token}`,
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
    `Max-Age=${maxAgeSec}`,
  ];
  if (process.env.CONTEXT === "production" || process.env.NODE_ENV === "production") {
    parts.push("Secure");
  }
  return parts.join("; ");
}

function clientIp(event) {
  return (
    event.headers["x-nf-client-connection-ip"] ||
    event.headers["x-forwarded-for"] ||
    event.headers["client-ip"] ||
    "unknown"
  ).split(",")[0].trim();
}

function rateLimit(ip) {
  const now = Date.now();
  const rec = attempts.get(ip) || { n: 0, start: now };
  if (now - rec.start > WINDOW_MS) {
    rec.n = 0;
    rec.start = now;
  }
  rec.n += 1;
  attempts.set(ip, rec);
  return rec.n <= MAX_TRIES;
}

function resetAttempts(ip) {
  attempts.delete(ip);
}

function sessionFrom(event) {
  const c = parseCookies(event.headers.cookie || event.headers.Cookie);
  return verify(c[COOKIE]);
}

function requireSession(event) {
  const s = sessionFrom(event);
  if (!s) {
    const err = new Error("Please sign in.");
    err.statusCode = 401;
    throw err;
  }
  return s;
}

function tooMany(ip) {
  const rec = attempts.get(ip);
  return rec && rec.n >= MAX_TRIES && (Date.now() - rec.start) <= WINDOW_MS;
}

function login(password, ip) {
  if (tooMany(ip)) {
    const err = new Error("Too many sign-in tries. Wait 15 minutes and try again.");
    err.statusCode = 429;
    throw err;
  }
  const expected = process.env.DASHBOARD_PASSWORD || "";
  if (!expected) {
    const err = new Error("DASHBOARD_PASSWORD is not set on the Netlify site.");
    err.statusCode = 500;
    throw err;
  }
  const a = Buffer.from(String(password || ""));
  const b = Buffer.from(expected);
  // length-safe compare
  const ok =
    a.length === b.length && a.length > 0 && crypto.timingSafeEqual(a, b);
  if (!ok) {
    rateLimit(ip);
    if (tooMany(ip)) {
      const err = new Error("Too many sign-in tries. Wait 15 minutes and try again.");
      err.statusCode = 429;
      throw err;
    }
    const err = new Error("Wrong password.");
    err.statusCode = 401;
    throw err;
  }
  resetAttempts(ip);
  const token = sign({ v: 1, exp: Date.now() + 7 * 24 * 3600 * 1000 });
  return { token, header: cookieHeader(token, 7 * 24 * 3600) };
}

function logoutHeader() {
  return cookieHeader("", 0);
}

function runnerOk(event) {
  const got = event.headers["x-runner-secret"] || event.headers["X-Runner-Secret"] || "";
  const want = process.env.RUNNER_SECRET || "";
  if (!want || !got) return false;
  const a = Buffer.from(got);
  const b = Buffer.from(want);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

module.exports = {
  COOKIE,
  sign,
  verify,
  sessionFrom,
  requireSession,
  login,
  logoutHeader,
  clientIp,
  runnerOk,
  rateLimit,
  resetAttempts,
  attempts,
};
