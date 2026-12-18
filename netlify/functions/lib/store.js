/** Netlify Blobs, or a directory on disk for tests (BLOB_DIR).
 *
 * The entrypoints (api.js, media-fetch.js) use the Lambda-compatible format `exports.handler(event)`.
 * In that mode Netlify does NOT configure the Blobs environment automatically: every entrypoint must
 * call connectBlobs(event) first, which runs `connectLambda(event)` from @netlify/blobs (it reads the
 * Blobs URL/token from `event.blobs`). Without it getStore() throws MissingBlobsEnvironmentError:
 * "The environment has not been configured to use Netlify Blobs ... siteID, token".
 *
 * Consistency: connectLambda only provides the cached edge URL, and @netlify/blobs throws
 * BlobsConsistencyError ("... not been configured with a 'uncachedEdgeURL' property") on any read from
 * a store opened with consistency "strong" in that mode. Stores are therefore opened with the default
 * (eventual) consistency, which Lambda-mode Blobs supports.
 *
 * Optional fallback: if the Lambda event has no Blobs context, NETLIFY_SITE_ID (or SITE_ID) and
 * NETLIFY_AUTH_TOKEN (a Netlify personal access token) set as Netlify environment variables are used. */
"use strict";

const fs = require("fs");
const path = require("path");

function fsStore(root) {
  fs.mkdirSync(root, { recursive: true });
  const safe = (k) => path.join(root, encodeURIComponent(k));
  return {
    async get(key, opts) {
      const p = safe(key);
      if (!fs.existsSync(p)) return null;
      if (opts && opts.type === "stream") return fs.createReadStream(p);
      const buf = fs.readFileSync(p);
      if (opts && opts.type === "text") return buf.toString("utf8");
      if (opts && (opts.type === "json")) return JSON.parse(buf.toString("utf8"));
      return buf;
    },
    async set(key, value) {
      const p = safe(key);
      const data = Buffer.isBuffer(value) ? value : Buffer.from(typeof value === "string" ? value : JSON.stringify(value));
      fs.writeFileSync(p, data);
    },
    async delete(key) {
      const p = safe(key);
      if (fs.existsSync(p)) fs.unlinkSync(p);
    },
  };
}

let lambdaConnected = false;

/** Call once at the start of every Lambda-style function invocation. Never throws. */
function connectBlobs(event) {
  if (process.env.BLOB_DIR) return false;            // local test mode: files on disk
  if (!event || typeof event !== "object" || !event.blobs) return false;
  try {
    const { connectLambda } = require("@netlify/blobs");
    connectLambda(event);
    lambdaConnected = true;
    return true;
  } catch {
    return false;                                     // getStore falls back to manual credentials
  }
}

function manualCreds() {
  const siteID = (process.env.NETLIFY_SITE_ID || process.env.SITE_ID || "").trim();
  const token = (process.env.NETLIFY_AUTH_TOKEN || "").trim();
  return siteID && token ? { siteID, token } : null;
}

async function getStore(name) {
  if (process.env.BLOB_DIR) return fsStore(path.join(process.env.BLOB_DIR, name || "shorts"));
  const { getStore: blobs } = require("@netlify/blobs");
  const storeName = name || "shorts";
  try {
    return blobs({ name: storeName });
  } catch (e) {
    const manual = manualCreds();
    if (manual && e && (e.name === "MissingBlobsEnvironmentError" || /not been configured to use Netlify Blobs/.test(String(e.message)))) {
      return blobs({ name: storeName, ...manual, ...(lambdaConnected ? {} : { consistency: "strong" }) });
    }
    if (e && /not been configured to use Netlify Blobs/.test(String(e.message))) {
      const err = new Error("Storage for the dashboard (Netlify Blobs) is not available for this request. " +
        "Redeploy the site with the latest netlify/functions files, or set NETLIFY_SITE_ID and NETLIFY_AUTH_TOKEN " +
        "in the Netlify environment variables.");
      err.statusCode = 500;
      throw err;
    }
    throw e;
  }
}

module.exports = { getStore, connectBlobs, isLambdaConnected: () => lambdaConnected };
