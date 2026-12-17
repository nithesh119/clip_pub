/** GitHub API helpers. Token never appears in responses. */
"use strict";

/* Two repos with the same code: GITHUB_REPO_PRIVATE and GITHUB_REPO_PUBLIC (GITHUB_REPO = single-repo fallback). */
const { AsyncLocalStorage } = require("async_hooks");
const ctx = new AsyncLocalStorage();

function repos() {
  const priv = (process.env.GITHUB_REPO_PRIVATE || "").trim();
  const pub = (process.env.GITHUB_REPO_PUBLIC || "").trim();
  const single = (process.env.GITHUB_REPO || "").trim();
  const out = {};
  if (priv.includes("/")) out.private = priv;
  if (pub.includes("/")) out.public = pub;
  if (!out.private && !out.public && single.includes("/")) out.single = single;
  else if (!out.private && single.includes("/") && single !== out.public) out.private = single;
  return out;
}
function repoKeys() { return Object.keys(repos()); }
function twoRepos() { const r = repos(); return Boolean(r.private && r.public); }
/** Primary repo for config/state reads: private when configured, else single, else public. */
function primaryKey() {
  const r = repos();
  if (r.private) return "private";
  if (r.single) return "single";
  if (r.public) return "public";
  return "";
}
function keyFor(want) {
  const r = repos();
  want = String(want || "").trim().toLowerCase();
  if (want && r[want]) return want;
  if (want === "private" && r.single) return "single";
  if (want === "single" && (r.private || r.public)) return primaryKey();
  if (want && !r[want]) throw Object.assign(new Error(`The ${want} repo is not configured on the Netlify site.`), { statusCode: 400 });
  return primaryKey();
}
function repoName(key) { return repos()[key] || ""; }

function repo() {
  const st = ctx.getStore();
  const key = st && st.key ? st.key : primaryKey();
  const r = repoName(key);
  if (!r) throw Object.assign(new Error("GITHUB_REPO is not set (owner/repo). For two repos set GITHUB_REPO_PRIVATE and GITHUB_REPO_PUBLIC."), { statusCode: 500 });
  return r;
}

function currentKey() { const st = ctx.getStore(); return st && st.key ? st.key : primaryKey(); }

/** Run fn with every GitHub call aimed at the given repo key ("private" | "public" | "single"). */
function withRepo(key, fn) { return ctx.run({ key: keyFor(key) }, fn); }
function forEachRepo(fn) { return Promise.all(repoKeys().map((k) => withRepo(k, () => fn(k)))); }

function token() {
  const key = currentKey();
  let t = "";
  if (key === "public" && process.env.GITHUB_TOKEN_PUBLIC) t = process.env.GITHUB_TOKEN_PUBLIC;
  t = t || process.env.GITHUB_TOKEN || process.env.GITHUB_PAT || "";
  if (!t) throw Object.assign(new Error("GITHUB_TOKEN is not set."), { statusCode: 500 });
  return t;
}

async function gh(method, path, body, headers) {
  const url = path.startsWith("http") ? path : `https://api.github.com${path}`;
  const res = await fetch(url, {
    method,
    headers: {
      Authorization: `Bearer ${token()}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "shorts-clip-creator-dashboard",
      ...(body && typeof body === "object" && !(body instanceof Buffer) ? { "Content-Type": "application/json" } : {}),
      ...headers,
    },
    body: body == null ? undefined : Buffer.isBuffer(body) ? body : typeof body === "string" ? body : JSON.stringify(body),
  });
  const text = await res.text();
  let data = text;
  try { data = text ? JSON.parse(text) : null; } catch { /* raw */ }
  if (!res.ok) {
    const msg = (data && (data.message || data.error)) || `GitHub ${res.status}`;
    const err = new Error(msg);
    err.statusCode = res.status;
    err.payload = data;
    throw err;
  }
  return { status: res.status, data, headers: res.headers, raw: text };
}

async function dispatch(workflow, inputs) {
  await gh("POST", `/repos/${repo()}/actions/workflows/${workflow}/dispatches`, {
    ref: process.env.GITHUB_REF || "main",
    inputs: inputs || {},
  });
  // Look up the run we just created (best-effort; GitHub is eventually consistent)
  const list = await gh("GET", `/repos/${repo()}/actions/workflows/${workflow}/runs?per_page=5`);
  const runs = (list.data.workflow_runs || []).sort((a, b) => b.id - a.id);
  return runs[0] || { id: null, status: "queued" };
}

async function listRuns(workflow, perPage) {
  const q = workflow
    ? `/repos/${repo()}/actions/workflows/${workflow}/runs?per_page=${perPage || 15}`
    : `/repos/${repo()}/actions/runs?per_page=${perPage || 15}`;
  const r = await gh("GET", q);
  return (r.data.workflow_runs || []).map(summarizeRun);
}

function summarizeRun(r) {
  return {
    id: r.id,
    name: r.name,
    status: r.status,
    conclusion: r.conclusion,
    html_url: r.html_url,
    created_at: r.created_at,
    updated_at: r.updated_at,
    displaying_title: r.display_title || r.name,
    event: r.event,
    path: r.path,
  };
}

async function getRun(id) {
  const r = await gh("GET", `/repos/${repo()}/actions/runs/${id}`);
  return summarizeRun(r.data);
}

async function jobs(id) {
  const r = await gh("GET", `/repos/${repo()}/actions/runs/${id}/jobs`);
  return (r.data.jobs || []).map((j) => ({
    id: j.id,
    name: j.name,
    status: j.status,
    conclusion: j.conclusion,
    steps: (j.steps || []).map((s) => ({ name: s.name, status: s.status, conclusion: s.conclusion, number: s.number })),
  }));
}

async function cancelRun(id) {
  await gh("POST", `/repos/${repo()}/actions/runs/${id}/cancel`);
  return { ok: true };
}

async function artifacts(id) {
  const r = await gh("GET", `/repos/${repo()}/actions/runs/${id}/artifacts`);
  return (r.data.artifacts || []).map((a) => ({
    id: a.id,
    name: a.name,
    size: a.size_in_bytes,
    expired: a.expired,
    created_at: a.created_at,
    expires_at: a.expires_at,
    archive_download_url: a.archive_download_url,
  }));
}

async function getFile(path) {
  try {
    const r = await gh("GET", `/repos/${repo()}/contents/${encodeURI(path)}`);
    if (r.data && r.data.content) {
      const buf = Buffer.from(String(r.data.content).replace(/\n/g, ""), "base64");
      return { sha: r.data.sha, text: buf.toString("utf8"), path };
    }
    return r.data;
  } catch (e) {
    if (e.statusCode === 404) return null;
    throw e;
  }
}

async function putFile(path, content, message, sha) {
  const body = {
    message: message || `chore: update ${path} [skip ci]`,
    content: Buffer.from(content, "utf8").toString("base64"),
  };
  if (sha) body.sha = sha;
  return gh("PUT", `/repos/${repo()}/contents/${encodeURI(path)}`, body);
}

async function setSecret(name, value) {
  const pk = await gh("GET", `/repos/${repo()}/actions/secrets/public-key`);
  const { encrypt, sealForGithub } = require("./crypto-box");
  void encrypt;
  const encrypted_value = await sealForGithub(value, pk.data.key);
  await gh("PUT", `/repos/${repo()}/actions/secrets/${name}`, {
    encrypted_value,
    key_id: pk.data.key_id,
  });
  return { ok: true, name };
}

module.exports = {
  repo, token, repos, repoKeys, twoRepos, primaryKey, keyFor, repoName, withRepo, forEachRepo, currentKey, gh, dispatch, listRuns, getRun, jobs, cancelRun, artifacts, getFile, putFile, setSecret, summarizeRun,
};
