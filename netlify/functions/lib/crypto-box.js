/** AES-GCM for refresh tokens / cookies in Blobs, and libsodium sealed-box for GitHub secrets. */
"use strict";

const crypto = require("crypto");

function keyBytes() {
  const raw = process.env.ENCRYPTION_KEY || process.env.SESSION_SECRET || "";
  if (!raw) throw new Error("ENCRYPTION_KEY is not set.");
  return crypto.createHash("sha256").update(raw).digest();
}

function encrypt(plain) {
  const iv = crypto.randomBytes(12);
  const c = crypto.createCipheriv("aes-256-gcm", keyBytes(), iv);
  const enc = Buffer.concat([c.update(String(plain), "utf8"), c.final()]);
  const tag = c.getAuthTag();
  return Buffer.concat([iv, tag, enc]).toString("base64");
}

function decrypt(blob) {
  const buf = Buffer.from(String(blob), "base64");
  const iv = buf.subarray(0, 12);
  const tag = buf.subarray(12, 28);
  const enc = buf.subarray(28);
  const d = crypto.createDecipheriv("aes-256-gcm", keyBytes(), iv);
  d.setAuthTag(tag);
  return Buffer.concat([d.update(enc), d.final()]).toString("utf8");
}

async function sealForGithub(plaintext, publicKeyB64) {
  const sodium = require("libsodium-wrappers");
  await sodium.ready;
  const pub = sodium.from_base64(publicKeyB64, sodium.base64_variants.ORIGINAL);
  const sealed = sodium.crypto_box_seal(sodium.from_string(String(plaintext)), pub);
  return sodium.to_base64(sealed, sodium.base64_variants.ORIGINAL);
}

module.exports = { encrypt, decrypt, sealForGithub };
