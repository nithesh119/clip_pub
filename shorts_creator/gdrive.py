"""Google Drive upload for the daily "Clipper" delivery (runner side, standard library only).

Auth: the user's own Google account through OAuth (scope drive.file). The dashboard's
"Connect Google Drive" button stores the refresh token as the GitHub secret GDRIVE_REFRESH_TOKEN.
The runner swaps it for a short-lived access token in memory. Nothing is written to disk.

With drive.file the app can only see files and folders it created itself, so it creates and
owns the "Clipper" folder (find-or-create). A "Clipper" folder you made by hand is invisible to
the app; it will create its own.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCOPE = "https://www.googleapis.com/auth/drive.file"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
CHUNK = 8 * 1024 * 1024          # must be a multiple of 256 KiB
RETRY_STATUS = {429, 500, 502, 503, 504}
INVALID_GRANT_MSG = ("Google Drive sign-in was revoked or expired (invalid_grant). Reconnect Google Drive in the "
                     "dashboard (Settings → Connect Google Drive); make sure the Google app is In production.")


class DriveError(RuntimeError):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.status = status


def folder_link(folder_id: str) -> str:
    return f"https://drive.google.com/drive/folders/{folder_id}" if folder_id else ""


def _default_http(method, url, headers=None, data=None, timeout=120):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:      # 308 Resume Incomplete arrives here too
        return e.code, dict(e.headers or {}), e.read() or b""


def _mask(*values):
    if os.environ.get("GITHUB_ACTIONS"):
        for v in values:
            if v:
                print(f"::add-mask::{v}", flush=True)


def configured() -> bool:
    return bool((os.environ.get("GDRIVE_REFRESH_TOKEN") or "").strip())


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


class Drive:
    def __init__(self, refresh_token=None, client_id=None, client_secret=None, http=None, sleep=time.sleep,
                 log=print):
        self.refresh_token = (refresh_token if refresh_token is not None else os.environ.get("GDRIVE_REFRESH_TOKEN", "")).strip()
        self.client_id = (client_id if client_id is not None else os.environ.get("GOOGLE_CLIENT_ID", "")).strip()
        self.client_secret = (client_secret if client_secret is not None else os.environ.get("GOOGLE_CLIENT_SECRET", "")).strip()
        self.http = http or _default_http
        self.sleep = sleep
        self.log = log
        self._token = ""
        if not self.refresh_token:
            raise DriveError("Google Drive is not connected: GDRIVE_REFRESH_TOKEN is missing. "
                             "Use Settings → Connect Google Drive in the dashboard.")
        if not self.client_id or not self.client_secret:
            raise DriveError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are missing (GitHub secrets).")
        _mask(self.refresh_token, self.client_secret)

    # ------------------------------------------------------------ auth
    def access_token(self, force=False) -> str:
        if self._token and not force:
            return self._token
        body = urllib.parse.urlencode({
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.refresh_token, "grant_type": "refresh_token",
        }).encode()
        st, _h, raw = self.http("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, body)
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            data = {}
        if st != 200 or not data.get("access_token"):
            if "invalid_grant" in json.dumps(data):
                raise DriveError(INVALID_GRANT_MSG, st)
            raise DriveError(f"Google token refresh failed (HTTP {st}).", st)
        self._token = data["access_token"]
        _mask(self._token)
        return self._token

    def _call(self, method, url, headers=None, data=None, ok=(200,), retries=5):
        delay = 1.0
        for attempt in range(retries + 1):
            h = {"Authorization": f"Bearer {self.access_token()}", **(headers or {})}
            try:
                st, rh, raw = self.http(method, url, h, data)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                st, rh, raw = 0, {}, str(e).encode()
            if st in ok:
                return st, rh, raw
            if st == 401 and attempt == 0:
                self.access_token(force=True)
                continue
            if (st in RETRY_STATUS or st == 0 or (st == 403 and b"rateLimit" in (raw or b""))) and attempt < retries:
                self.sleep(delay)
                delay = min(delay * 2, 32)
                continue
            reason = ""
            try:
                reason = (json.loads(raw or b"{}").get("error") or {}).get("errors", [{}])[0].get("reason", "")
            except (ValueError, AttributeError, IndexError, TypeError):
                pass
            # no response body in the message: logs of a public repo are readable by anyone
            raise DriveError(f"Drive API {method} failed (HTTP {st}{', ' + reason if reason else ''}).", st)
        raise DriveError("Drive API: too many retries")

    def _json(self, method, url, body=None, ok=(200,)):
        data = json.dumps(body).encode() if body is not None else None
        hdr = {"Content-Type": "application/json; charset=UTF-8"} if body is not None else {}
        _st, _h, raw = self._call(method, url, hdr, data, ok=ok)
        return json.loads(raw or b"{}")

    # ------------------------------------------------------------ folders
    def find(self, name: str, parent: str = "root", folder: bool = True) -> str:
        q = f"name = '{_q(name)}' and '{_q(parent)}' in parents and trashed = false"
        if folder:
            q += f" and mimeType = '{FOLDER_MIME}'"
        url = f"{API}/files?" + urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "spaces": "drive",
                                                         "pageSize": 10})
        files = self._json("GET", url).get("files") or []
        return files[0]["id"] if files else ""

    def alive(self, file_id: str) -> bool:
        if not file_id:
            return False
        try:
            d = self._json("GET", f"{API}/files/{urllib.parse.quote(file_id)}?fields=id,trashed,mimeType")
        except DriveError as e:
            if e.status in (404, 403):
                return False
            raise
        return bool(d.get("id")) and not d.get("trashed")

    def create_folder(self, name: str, parent: str = "root") -> str:
        body = {"name": name, "mimeType": FOLDER_MIME, "parents": [parent]}
        return self._json("POST", f"{API}/files?fields=id", body)["id"]

    def find_or_create(self, name: str, parent: str = "root", known_id: str = "") -> str:
        if known_id and self.alive(known_id):
            return known_id
        fid = self.find(name, parent)
        if fid:
            return fid
        fid = self.create_folder(name, parent)
        self.log(f"  Drive: created folder {name!r}")
        return fid

    def ensure_path(self, parts: list[str], known: dict | None = None) -> tuple[str, dict]:
        """Find-or-create each folder in parts (e.g. ["Clipper", "17-12-2026", "ManualCreation"]).
        known maps "Clipper/17-12-2026" -> id (remembered between runs). Returns (leaf_id, updated_known)."""
        known = dict(known or {})
        parent = "root"
        path = []
        for name in parts:
            path.append(name)
            key = "/".join(path)
            fid = self.find_or_create(name, parent, known.get(key, ""))
            known[key] = fid
            parent = fid
        return parent, known

    # ------------------------------------------------------------ upload
    def upload(self, file: Path, parent: str, name: str | None = None, mime: str = "video/mp4",
               skip_existing: bool = True) -> str:
        """Resumable upload with retries. Returns the Drive file id. A file with the same name
        already in the folder is kept (so a retried delivery does not make duplicates)."""
        file = Path(file)
        name = name or file.name
        if skip_existing:
            existing = self.find(name, parent, folder=False)
            if existing:
                self.log(f"  Drive: {name} already there, skipped")
                return existing
        size = file.stat().st_size
        meta = json.dumps({"name": name, "parents": [parent]}).encode()
        _st, rh, _raw = self._call("POST", f"{UPLOAD}?uploadType=resumable&fields=id",
                                   {"Content-Type": "application/json; charset=UTF-8",
                                    "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)},
                                   meta)
        session = rh.get("Location") or rh.get("location")
        if not session:
            raise DriveError("Drive did not return a resumable upload session.")
        pos = 0
        failures = 0
        with open(file, "rb") as fh:
            while True:
                fh.seek(pos)
                chunk = fh.read(CHUNK)
                end = pos + len(chunk) - 1
                rng = f"bytes {pos}-{end}/{size}" if size else "bytes */0"
                try:
                    st, h, raw = self.http("PUT", session, {"Content-Length": str(len(chunk)),
                                                            "Content-Range": rng}, chunk)
                except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                    st, h, raw = 0, {}, b""
                if st in (200, 201):
                    fid = json.loads(raw or b"{}").get("id", "")
                    self.log(f"  Drive: uploaded {name} ({size / 1e6:.1f} MB)")
                    return fid
                if st == 308:
                    r = h.get("Range") or h.get("range") or ""
                    pos = int(r.rsplit("-", 1)[1]) + 1 if r else 0
                    failures = 0
                    continue
                failures += 1
                if failures > 6 or (st and st not in RETRY_STATUS):
                    raise DriveError(f"Drive upload of {name} failed (HTTP {st}).", st)
                self.sleep(min(2 ** failures, 32))
                # ask Drive how much it has
                st2, h2, _ = self.http("PUT", session, {"Content-Length": "0", "Content-Range": f"bytes */{size}"}, b"")
                if st2 in (200, 201):
                    return ""
                r = (h2 or {}).get("Range") or (h2 or {}).get("range") or ""
                pos = int(r.rsplit("-", 1)[1]) + 1 if (st2 == 308 and r) else (0 if st2 == 308 else pos)

    def upload_text(self, text: str, parent: str, name: str) -> str:
        existing = self.find(name, parent, folder=False)
        boundary = "clipperboundary7MA4YWxk"
        meta = {"name": name, "parents": [parent]}
        if existing:
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{{}}\r\n"
                    f"--{boundary}\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n{text}\r\n--{boundary}--").encode()
            url = f"{UPLOAD}/{existing}?uploadType=multipart&fields=id"
            method = "PATCH"
        else:
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                    f"--{boundary}\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n{text}\r\n--{boundary}--").encode()
            url = f"{UPLOAD}?uploadType=multipart&fields=id"
            method = "POST"
        _st, _h, raw = self._call(method, url, {"Content-Type": f"multipart/related; boundary={boundary}"}, body)
        return json.loads(raw or b"{}").get("id", "")


# ------------------------------------------------------------ small JSON files (shared state)
def _extend_drive_json():
    def download_text(self, file_id: str) -> str:
        _st, _h, raw = self._call("GET", f"{API}/files/{urllib.parse.quote(file_id)}?alt=media", ok=(200,))
        return (raw or b"").decode("utf-8", "replace")

    def find_file(self, name: str, parent: str) -> str:
        return self.find(name, parent, folder=False)

    def upsert_text(self, text: str, parent: str, name: str, mime: str = "application/json") -> str:
        """Create or overwrite a small text/JSON file."""
        existing = self.find(name, parent, folder=False)
        boundary = "clipperstate7MA4YWxk"
        meta = {"name": name, "parents": [parent]}
        if existing:
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{{}}\r\n"
                    f"--{boundary}\r\nContent-Type: {mime}; charset=UTF-8\r\n\r\n{text}\r\n--{boundary}--").encode()
            _st, _h, raw = self._call("PATCH", f"{UPLOAD}/{existing}?uploadType=multipart&fields=id",
                                      {"Content-Type": f"multipart/related; boundary={boundary}"}, body)
        else:
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                    f"--{boundary}\r\nContent-Type: {mime}; charset=UTF-8\r\n\r\n{text}\r\n--{boundary}--").encode()
            _st, _h, raw = self._call("POST", f"{UPLOAD}?uploadType=multipart&fields=id",
                                      {"Content-Type": f"multipart/related; boundary={boundary}"}, body)
        return json.loads(raw or b"{}").get("id", "")

    def delete(self, file_id: str) -> None:
        self._call("DELETE", f"{API}/files/{urllib.parse.quote(file_id)}", ok=(200, 204))

    Drive.download_text = download_text
    Drive.find_file = find_file
    Drive.upsert_text = upsert_text
    Drive.delete = delete


_extend_drive_json()
