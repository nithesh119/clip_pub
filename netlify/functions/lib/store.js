/** Netlify Blobs, or a directory on disk for tests (BLOB_DIR). */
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

async function getStore(name) {
  if (process.env.BLOB_DIR) return fsStore(path.join(process.env.BLOB_DIR, name || "shorts"));
  const { getStore: blobs } = require("@netlify/blobs");
  return blobs({ name: name || "shorts", consistency: "strong" });
}

module.exports = { getStore };
