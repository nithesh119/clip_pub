/** Runner-only: stream a dashboard upload (or cookies) with RUNNER_SECRET. */
"use strict";

const auth = require("./lib/auth");
const store = require("./lib/store");
const box = require("./lib/crypto-box");

exports.handler = async (event) => {
  store.connectBlobs(event);   // Lambda-compatible format: Blobs must be connected from the event
  if (!auth.runnerOk(event)) {
    return { statusCode: 401, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ error: "runner secret missing or wrong" }) };
  }
  const url = new URL(event.rawUrl || `https://x${event.path}?${event.rawQuery || ""}`);
  // rawQuery may be empty; parse queryStringParameters too
  const id = (event.queryStringParameters && event.queryStringParameters.id) || url.searchParams.get("id");
  if (!id) return { statusCode: 400, body: JSON.stringify({ error: "missing id" }) };
  if (id === "cookies" || id === "yt-cookies") {
    const blobs = await store.getStore("secrets");
    const enc = await blobs.get("yt-cookies", { type: "text" });
    if (!enc) return { statusCode: 404, body: JSON.stringify({ error: "no cookies saved" }) };
    return { statusCode: 200, headers: { "Content-Type": "text/plain; charset=utf-8" }, body: box.decrypt(enc) };
  }
  const blobs = await store.getStore("uploads");
  const buf = await blobs.get(id);
  if (!buf) return { statusCode: 404, body: JSON.stringify({ error: "upload not found" }) };
  const body = Buffer.isBuffer(buf) ? buf : Buffer.from(buf);
  return {
    statusCode: 200,
    headers: { "Content-Type": "video/mp4", "Content-Length": String(body.length) },
    body: body.toString("base64"),
    isBase64Encoded: true,
  };
};
