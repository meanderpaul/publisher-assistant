"""Snap Store API client (standard library only).

Covers what a publisher needs from the dashboard:

* sign in with Ubuntu One (email, password, optional 2-step code)
* account and registered snaps
* register a new name
* upload a .snap and follow store review
* channel map, revisions, release, close channels
* listing text (metadata) and listing media (icon, banner, screenshots)

Endpoints follow https://dashboard.snapcraft.io/docs/ and the flow used by
snapcraft/craft-store. Every error is turned into a StoreError with a plain
message for the UI.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Callable, Iterable

from . import __version__, macaroons
from .creds import Credentials

PRODUCTION = {
    "dashboard": "https://dashboard.snapcraft.io",
    "sso": "https://login.ubuntu.com",
    "storage": "https://storage.snapcraftcontent.com",
}
STAGING = {
    "dashboard": "https://dashboard.staging.snapcraft.io",
    "sso": "https://login.staging.ubuntu.com",
    "storage": "https://storage.staging.snapcraftcontent.com",
}

# Same set snapcraft asks for by default.
DEFAULT_PERMISSIONS = [
    "package_access", "package_manage", "package_metrics", "package_push",
    "package_register", "package_release", "package_update",
]

SERIES = "16"
USER_AGENT = f"snap-publisher/{__version__} (+https://github.com/meanderpaul/publisher-assistant)"

ProgressFn = Callable[[float, str], None]

# Friendly versions of Ubuntu One / store error codes.
FRIENDLY = {
    "INVALID_CREDENTIALS": "That email or password isn't right.",
    "TWOFACTOR_FAILURE": "That 2-step verification code isn't right. Check your authenticator app and try again.",
    "ACCOUNT_SUSPENDED": "This Ubuntu One account is suspended.",
    "ACCOUNT_DEACTIVATED": "This Ubuntu One account is deactivated.",
    "EMAIL_INVALIDATED": "This account's email address needs to be confirmed at login.ubuntu.com first.",
    "user-not-ready": "Your developer account isn't ready yet. Sign in once at snapcraft.io and accept the developer agreement, then try again.",
    "already_registered": "That name is already registered by someone else.",
    "already_owned": "You already own that name.",
    "reserved_name": "That name is reserved. You can ask the store team for it at snapcraft.io/register-snap.",
    "already_claimed": "Someone has already asked for that name.",
    "revoked_name": "That name was revoked and can't be registered.",
    "invalid": "That name isn't allowed. Use lowercase letters, numbers and hyphens.",
    "register_window": "You've registered names too quickly. Wait a little and try again.",
}


class StoreError(Exception):
    def __init__(self, message: str, *, code: str | None = None, status: int | None = None,
                 details: list | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.details = details or []


class TwoFactorRequired(StoreError):
    pass


class NeedsLogin(StoreError):
    pass


# --------------------------------------------------------------- models

@dataclass
class SnapSummary:
    name: str
    snap_id: str
    status: str = ""
    private: bool = False
    since: str = ""


@dataclass
class Account:
    account_id: str
    username: str
    email: str
    display_name: str
    snaps: list[SnapSummary] = field(default_factory=list)


@dataclass
class Revision:
    revision: int
    version: str
    architectures: list[str]
    created_at: str = ""
    status: str = ""
    confinement: str = ""
    grade: str = ""
    base: str = ""


@dataclass
class ChannelEntry:
    architecture: str
    channel: str  # "track/risk[/branch]"
    revision: int
    version: str = ""
    progressive: float | None = None
    expiration: str | None = None

    @property
    def track(self) -> str:
        return self.channel.split("/")[0]

    @property
    def risk(self) -> str:
        parts = self.channel.split("/")
        return parts[1] if len(parts) > 1 else parts[0]

    @property
    def branch(self) -> str | None:
        parts = self.channel.split("/")
        return parts[2] if len(parts) > 2 else None


@dataclass
class ChannelMap:
    name: str
    tracks: list[str]
    default_track: str
    architectures: list[str]
    entries: list[ChannelEntry]
    revisions: dict[int, Revision]

    def lookup(self, arch: str, channel: str) -> ChannelEntry | None:
        for e in self.entries:
            if e.architecture == arch and e.channel == channel:
                return e
        return None


@dataclass
class UploadResult:
    revision: int | None
    code: str
    can_release: bool
    errors: list[str]
    url: str | None = None


RISKS = ["stable", "candidate", "beta", "edge"]


def normalize_channel(channel: str, default_track: str = "latest") -> str:
    """'edge' -> 'latest/edge', 'beta/fix' stays 'latest/beta/fix'."""
    parts = [p for p in channel.strip().split("/") if p]
    if not parts:
        raise ValueError("empty channel")
    if parts[0] in RISKS:
        parts = [default_track] + parts
    if len(parts) < 2 or parts[1] not in RISKS or len(parts) > 3:
        raise ValueError(f"'{channel}' isn't a valid channel. Use track/risk, e.g. latest/stable.")
    return "/".join(parts)


# --------------------------------------------------------------- multipart

class _MultipartBody:
    """A file-like multipart body that reports upload progress."""

    def __init__(self, fields: dict[str, str], files: list[tuple[str, str, str]],
                 progress: ProgressFn | None = None, label: str = "Uploading"):
        self._args = (fields, files, progress, label)
        self.boundary = "----snappublisher" + uuid.uuid4().hex
        self._chunks: list[object] = []
        b = self.boundary.encode()
        for k, v in fields.items():
            self._chunks.append(
                b"--" + b + b"\r\n" +
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode() +
                v.encode() + b"\r\n")
        for key, path, filename in files:
            ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            self._chunks.append(
                b"--" + b + b"\r\n" +
                f'Content-Disposition: form-data; name="{key}"; filename="{filename}"\r\n'.encode() +
                f"Content-Type: {ctype}\r\n\r\n".encode())
            self._chunks.append(path)  # streamed from disk
            self._chunks.append(b"\r\n")
        self._chunks.append(b"--" + b + b"--\r\n")
        self.length = sum(os.path.getsize(c) if isinstance(c, str) else len(c) for c in self._chunks)
        self._idx = 0
        self._fh = None
        self._buf = b""
        self.sent = 0
        self._reported = 0.0
        self.progress = progress
        self.label = label

    def clone(self) -> "_MultipartBody":
        return _MultipartBody(*self._args)

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = 1 << 30
        out = b""
        while len(out) < size and self._idx < len(self._chunks):
            chunk = self._chunks[self._idx]
            if isinstance(chunk, bytes):
                out += chunk
                self._idx += 1
            else:
                if self._fh is None:
                    self._fh = open(chunk, "rb")
                data = self._fh.read(size - len(out))
                if not data:
                    self._fh.close()
                    self._fh = None
                    self._idx += 1
                out += data
        self.sent += len(out)
        if self.progress and self.length:
            frac = min(self.sent / self.length, 1.0)
            if frac >= 1.0 or frac - self._reported >= 0.005:  # at most ~200 UI updates
                self._reported = frac
                self.progress(frac, self.label)
        return out


# --------------------------------------------------------------- client

class StoreClient:
    def __init__(self, creds: Credentials | None = None, *, endpoints: dict | None = None,
                 on_refresh: Callable[[Credentials], None] | None = None, timeout: float = 60):
        if endpoints is None:
            endpoints = STAGING if os.environ.get("SNAP_PUBLISHER_STAGING") == "1" else PRODUCTION
        self.ep = dict(endpoints)
        self.creds = creds
        self.on_refresh = on_refresh
        self.timeout = timeout
        self._snap_ids: dict[str, str] = {}

    # ---------------- low level

    def _raw(self, method: str, url: str, *, body=None, headers=None, auth=True) -> tuple[int, dict, bytes]:
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        data = None
        if isinstance(body, _MultipartBody):
            data = body
            hdrs["Content-Type"] = body.content_type
            hdrs["Content-Length"] = str(body.length)
        elif body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        if auth:
            if not self.creds:
                raise NeedsLogin("Please sign in first.")
            hdrs["Authorization"] = macaroons.authorization_header(self.creds.root, self.creds.discharge)
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, dict(err.headers or {}), err.read() or b""
        except urllib.error.URLError as err:
            raise StoreError(
                "Couldn't reach the Snap Store. Check your internet connection and try again. "
                f"({err.reason})") from err
        except TimeoutError as err:
            raise StoreError("The Snap Store took too long to answer. Try again in a moment.") from err
        except (http.client.HTTPException, ConnectionError, OSError) as err:
            raise StoreError("The connection to the Snap Store dropped. Nothing was changed. "
                             "Check your internet connection and try again.") from err

    def request(self, method: str, path: str, *, body=None, base: str = "dashboard",
                auth: bool = True, ok=(200, 201, 202, 204), _retry: bool = True):
        url = path if path.startswith("http") else self.ep[base] + path
        status, headers, raw = self._raw(method, url, body=body, auth=auth)
        if status == 401 and auth and _retry and self._needs_refresh(headers):
            self.refresh()
            if isinstance(body, _MultipartBody):
                body = body.clone()
            return self.request(method, path, body=body, base=base, auth=auth, ok=ok, _retry=False)
        payload = None
        if raw:
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
        if status in ok:
            return payload if payload is not None else {}
        raise self._error(status, payload, raw)

    @staticmethod
    def _needs_refresh(headers: dict) -> bool:
        for k, v in headers.items():
            if k.lower() == "www-authenticate" and "needs_refresh" in str(v):
                return True
        return False

    @staticmethod
    def _error(status: int, payload, raw: bytes) -> StoreError:
        code = None
        messages: list[str] = []
        details: list = []
        if isinstance(payload, dict):
            lst = payload.get("error_list") or payload.get("error-list")
            if isinstance(lst, list) and lst:
                details = lst
                code = lst[0].get("code")
                for item in lst:
                    c = item.get("code")
                    messages.append(FRIENDLY.get(c) or item.get("message") or str(c))
            elif "code" in payload:
                code = payload.get("code")
                messages.append(FRIENDLY.get(code) or payload.get("message") or str(code))
            elif "detail" in payload:
                messages.append(str(payload["detail"]))
        if not messages:
            if status == 401:
                messages.append("Your sign-in has expired. Please sign in again.")
            elif status == 403:
                messages.append("Your account isn't allowed to do that for this snap.")
            elif status == 404:
                messages.append("The store couldn't find that. It may have been removed or renamed.")
            elif status >= 500:
                messages.append("The Snap Store is having problems right now. Nothing was changed. Try again later.")
            else:
                messages.append(f"The store refused the request (HTTP {status}).")
        msg = " ".join(dict.fromkeys(messages))
        if code == "TWOFACTOR_REQUIRED":
            return TwoFactorRequired("Enter the 6-digit code from your authenticator app.",
                                     code=code, status=status, details=details)
        if status == 401 and code not in ("INVALID_CREDENTIALS", "TWOFACTOR_FAILURE"):
            return NeedsLogin(msg, code=code, status=status, details=details)
        return StoreError(msg, code=code, status=status, details=details)

    # ---------------- sign in

    def login(self, email: str, password: str, otp: str | None = None,
              description: str = "Publisher Assistant", permissions: Iterable[str] = DEFAULT_PERMISSIONS,
              expires_days: int = 365) -> Credentials:
        """Request a root macaroon, discharge it with Ubuntu One, keep both.

        Raises TwoFactorRequired when the account needs a 2-step code.
        The password is only ever sent to login.ubuntu.com and is not kept.
        """
        expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + expires_days * 86400))
        root_resp = self.request("POST", "/dev/api/acl/", auth=False, body={
            "permissions": list(permissions),
            "description": f"{description} on {os.uname().nodename}",
            "expires": expires,
        })
        root = root_resp.get("macaroon")
        if not root:
            raise StoreError("The store didn't return a sign-in token. Try again later.")
        caveat_id = macaroons.sso_caveat_id(root)
        body = {"email": email.strip(), "password": password, "caveat_id": caveat_id}
        if otp:
            body["otp"] = otp.strip().replace(" ", "")
        dis = self.request("POST", "/api/v2/tokens/discharge", base="sso", auth=False, body=body)
        discharge = dis.get("discharge_macaroon")
        if not discharge:
            raise StoreError("Ubuntu One didn't confirm the sign-in. Try again.")
        self.creds = Credentials(root, discharge)
        return self.creds

    def refresh(self) -> Credentials:
        if not self.creds:
            raise NeedsLogin("Please sign in first.")
        resp = self.request("POST", "/api/v2/tokens/refresh", base="sso", auth=False,
                            body={"discharge_macaroon": self.creds.discharge})
        new = resp.get("discharge_macaroon")
        if not new:
            raise NeedsLogin("Your sign-in has expired. Please sign in again.")
        self.creds = Credentials(self.creds.root, new)
        if self.on_refresh:
            self.on_refresh(self.creds)
        return self.creds

    # ---------------- account / names

    def account(self) -> Account:
        data = self.request("GET", "/dev/api/account")
        snaps = []
        for name, info in sorted((data.get("snaps", {}).get(SERIES) or {}).items()):
            sid = info.get("snap-id") or info.get("snap_id") or ""
            self._snap_ids[name] = sid
            snaps.append(SnapSummary(name=name, snap_id=sid, status=info.get("status", ""),
                                     private=bool(info.get("private")), since=info.get("since", "")))
        return Account(
            account_id=data.get("account_id", ""), username=data.get("username", ""),
            email=data.get("email", ""), display_name=data.get("displayname") or data.get("username", ""),
            snaps=snaps)

    def snap_id(self, name: str) -> str:
        if name not in self._snap_ids:
            self.account()
        if name not in self._snap_ids:
            raise StoreError(f"'{name}' isn't registered to your account.")
        return self._snap_ids[name]

    def check_name(self, name: str) -> None:
        """Dry-run registration. Raises StoreError with the reason if not available."""
        self.request("POST", "/dev/api/register-name/?dry_run=1", body={"snap_name": name})

    def register(self, name: str, private: bool = False, store: str | None = None) -> str:
        body = {"snap_name": name, "is_private": private}
        if store:
            body["store"] = store
        resp = self.request("POST", "/dev/api/register-name/", body=body)
        sid = resp.get("snap_id", "")
        if sid:
            self._snap_ids[name] = sid
        return sid

    # ---------------- upload

    def upload_file(self, path: str, progress: ProgressFn | None = None) -> str:
        body = _MultipartBody({}, [("binary", path, os.path.basename(path))], progress, "Uploading")
        resp = self.request("POST", "/unscanned-upload/", base="storage", auth=False, body=body)
        if not resp.get("successful", True) or not resp.get("upload_id"):
            raise StoreError("The upload didn't finish. Check your connection and try again.")
        return resp["upload_id"]

    def push(self, name: str, upload_id: str, size: int, channels: list[str] | None = None) -> str:
        body = {"name": name, "updown_id": upload_id, "series": SERIES,
                "binary_filesize": size, "source_uploaded": False}
        if channels:
            body["channels"] = channels
        resp = self.request("POST", "/dev/api/snap-push/", body=body)
        url = resp.get("status_details_url") or resp.get("status_url")
        if not url:
            raise StoreError("The store accepted the upload but didn't say how to follow it.")
        return url

    def wait_for_review(self, status_url: str, progress: ProgressFn | None = None,
                        interval: float = 5, timeout: float = 1800, sleep=time.sleep) -> UploadResult:
        start = time.monotonic()
        labels = {
            "being_processed": "The store is checking your snap…",
            "processing_upload_delta": "The store is checking your snap…",
        }
        while True:
            try:
                st = self.request("GET", status_url)
            except StoreError as err:
                # Spurious errors while polling shouldn't fail the upload.
                if err.status and err.status >= 500:
                    st = {"processed": False, "code": "being_processed"}
                else:
                    raise
            code = st.get("code", "")
            if st.get("processed"):
                errors = [e.get("message") or str(e.get("code")) for e in (st.get("errors") or [])]
                return UploadResult(revision=st.get("revision"), code=code,
                                    can_release=bool(st.get("can_release")), errors=errors, url=st.get("url"))
            if progress:
                progress(-1, labels.get(code, "Waiting for the store…"))
            if time.monotonic() - start > timeout:
                raise StoreError("The store is still checking the snap. Look at the Releases page in a few minutes.")
            sleep(interval)

    def upload_snap(self, name: str, path: str, channels: list[str] | None = None,
                    progress: ProgressFn | None = None, sleep=time.sleep) -> UploadResult:
        upload_id = self.upload_file(path, progress)
        if progress:
            progress(-1, "Telling the store about the new revision…")
        url = self.push(name, upload_id, os.path.getsize(path), channels)
        return self.wait_for_review(url, progress, sleep=sleep)

    # ---------------- releases

    def channel_map(self, name: str) -> ChannelMap:
        data = self.request("GET", f"/api/v2/snaps/{urllib.parse.quote(name)}/channel-map")
        snap = data.get("snap", {})
        revisions = {}
        for r in data.get("revisions", []):
            rev = _revision(r)
            revisions[rev.revision] = rev
        entries = []
        for e in data.get("channel-map", []):
            rev = int(e.get("revision", 0))
            prog = (e.get("progressive") or {}).get("percentage")
            entries.append(ChannelEntry(
                architecture=e.get("architecture", ""), channel=e.get("channel", ""), revision=rev,
                version=revisions.get(rev).version if rev in revisions else "",
                progressive=prog, expiration=e.get("expiration-date")))
        tracks = [t.get("name") for t in snap.get("tracks", []) if t.get("name")] or ["latest"]
        archs = sorted({e.architecture for e in entries} |
                       {a for r in revisions.values() for a in r.architectures})
        return ChannelMap(name=snap.get("name", name), tracks=tracks,
                          default_track=snap.get("default-track") or "latest",
                          architectures=archs, entries=entries, revisions=revisions)

    def revisions(self, name: str) -> list[Revision]:
        data = self.request("GET", f"/api/v2/snaps/{urllib.parse.quote(name)}/releases")
        revs = [_revision(r) for r in data.get("revisions", [])]
        return sorted(revs, key=lambda r: r.revision, reverse=True)

    def release(self, name: str, revision: int, channels: list[str],
                progressive: float | None = None) -> dict:
        body: dict = {"name": name, "revision": int(revision), "channels": channels}
        if progressive is not None and progressive < 100:
            body["progressive"] = {"percentage": float(progressive), "paused": False}
        return self.request("POST", "/dev/api/snap-release/", body=body)

    def close(self, name: str, channels: list[str]) -> dict:
        sid = self.snap_id(name)
        return self.request("POST", f"/dev/api/snaps/{sid}/close", body={"channels": channels})

    # ---------------- listing

    def get_metadata(self, name: str) -> dict:
        return self.request("GET", f"/dev/api/snaps/{self.snap_id(name)}/metadata")

    def set_metadata(self, name: str, fields: dict) -> dict:
        return self.request("PUT", f"/dev/api/snaps/{self.snap_id(name)}/metadata?conflict_on_update=false",
                            body=fields)

    def get_media(self, name: str) -> list[dict]:
        data = self.request("GET", f"/dev/api/snaps/{self.snap_id(name)}/binary-metadata")
        return data if isinstance(data, list) else data.get("info", []) if isinstance(data, dict) else []

    def set_media(self, name: str, keep: list[dict], new: list[tuple[str, str]],
                  progress: ProgressFn | None = None) -> list[dict]:
        """Replace the listing media.

        keep: existing items from get_media() to keep, in display order.
        new:  (type, path) for new files; type is icon, banner or screenshot.
        """
        info = [{"type": m["type"], "hash": m["hash"], "filename": m.get("filename", ""),
                 **({"url": m["url"]} if m.get("url") else {})} for m in keep]
        files = []
        for i, (kind, path) in enumerate(new):
            key = f"{kind}-{i}"
            info.append({"key": key, "type": kind, "filename": os.path.basename(path), "hash": sha256(path)})
            files.append((key, path, os.path.basename(path)))
        body = _MultipartBody({"info": json.dumps(info)}, files, progress, "Uploading images")
        data = self.request("PUT", f"/dev/api/snaps/{self.snap_id(name)}/binary-metadata?conflict_on_update=false",
                            body=body)
        return data if isinstance(data, list) else []


def _revision(r: dict) -> Revision:
    return Revision(
        revision=int(r.get("revision", 0)), version=str(r.get("version", "")),
        architectures=list(r.get("architectures") or []), created_at=r.get("created-at", ""),
        status=r.get("status", ""), confinement=r.get("confinement", ""), grade=r.get("grade", ""),
        base=r.get("base") or "")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
