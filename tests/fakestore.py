"""A fake Snap Store + Ubuntu One server for tests."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from snap_publisher import macaroons as M

ROOT_KEY = b"root-secret"


def make_root() -> str:
    m = M.mint("dashboard.snapcraft.io", b"root-id", ROOT_KEY)
    M.add_first_party(m, b"permissions = package_access")
    M.add_third_party(m, "login.ubuntu.com", b"sso-caveat-123")
    return M.serialize(m)


def make_discharge(tag: bytes = b"d1") -> str:
    m = M.mint("login.ubuntu.com", b"sso-caveat-123", b"sso-" + tag)
    M.add_first_party(m, b"time-before 2099-01-01")
    return M.serialize(m)


class State:
    def __init__(self):
        self.root = make_root()
        self.discharge = make_discharge()
        self.require_otp = False
        self.expired_discharge: str | None = None
        self.requests: list[tuple[str, str, object, dict]] = []
        self.snaps = {"hello-meander": {"snap-id": "ID1", "status": "Approved", "private": False,
                                        "since": "2026-01-01T00:00:00Z"}}
        self.metadata = {"ID1": {"title": "Hello", "summary": "Says hello", "description": "A demo.",
                                 "license": "MIT", "categories": {"locked": False, "items": [
                                     {"name": "utilities", "featured": False}]},
                                 "private": False, "unlisted": False}}
        self.media = {"ID1": [{"type": "icon", "hash": "abc", "filename": "icon.png",
                               "url": "https://example/icon.png"}]}
        self.polls = 0
        self.released: list[dict] = []
        self.last_multipart: bytes = b""


class Handler(BaseHTTPRequestHandler):
    state: State

    def log_message(self, *a):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        ctype = self.headers.get("Content-Type", "")
        if ctype.startswith("application/json"):
            return json.loads(raw)
        self.state.last_multipart = raw
        return raw

    def _send(self, code, obj, headers=None):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _authed(self) -> bool:
        auth = self.headers.get("Authorization", "")
        m = re.match(r'Macaroon root="([^"]+)", discharge="([^"]+)"', auth)
        if not m or m.group(1) != self.state.root:
            self._send(401, {"error_list": [{"code": "auth", "message": "bad"}]})
            return False
        expected = M.bind_discharge(self.state.root, self.state.discharge)
        if self.state.expired_discharge and m.group(2) == M.bind_discharge(self.state.root, self.state.expired_discharge):
            self._send(401, {"error_list": [{"code": "macaroon-needs-refresh", "message": "refresh"}]},
                       {"WWW-Authenticate": "Macaroon needs_refresh=1"})
            return False
        if m.group(2) != expected:
            self._send(401, {"error_list": [{"code": "auth", "message": "bad discharge"}]})
            return False
        return True

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def handle_any(self, method):
        s = self.state
        path = self.path
        body = self._body() if method in ("POST", "PUT") else None
        s.requests.append((method, path, body, dict(self.headers)))
        if path == "/dev/api/acl/":
            return self._send(200, {"macaroon": s.root})
        if path == "/api/v2/tokens/discharge":
            if body["email"] != "me@example.com" or body["password"] != "pw":
                return self._send(401, {"code": "INVALID_CREDENTIALS", "message": "nope"})
            if s.require_otp and not body.get("otp"):
                return self._send(401, {"code": "TWOFACTOR_REQUIRED", "message": "2fa"})
            if s.require_otp and body.get("otp") != "123456":
                return self._send(403, {"code": "TWOFACTOR_FAILURE", "message": "bad"})
            assert body["caveat_id"] == "sso-caveat-123"
            return self._send(200, {"discharge_macaroon": s.discharge})
        if path == "/api/v2/tokens/refresh":
            s.expired_discharge = None
            return self._send(200, {"discharge_macaroon": s.discharge})
        if path == "/unscanned-upload/":
            assert b'name="binary"' in body
            return self._send(200, {"successful": True, "upload_id": "UP-1"})
        if not self._authed():
            return
        if path == "/dev/api/account":
            return self._send(200, {"account_id": "acc", "username": "meanderpaul", "email": "me@example.com",
                                    "displayname": "Meanderpaul", "snaps": {"16": s.snaps}})
        if path.startswith("/dev/api/register-name/"):
            name = body["snap_name"]
            if name == "taken":
                return self._send(409, {"error_list": [{"code": "already_registered", "message": "x"}]})
            if "dry_run" in path:
                return self._send(200, {"snap_id": None, "snap_name": name})
            s.snaps[name] = {"snap-id": "ID2", "status": "Approved", "private": body.get("is_private", False)}
            s.metadata["ID2"] = {}
            s.media["ID2"] = []
            return self._send(201, {"snap_id": "ID2", "snap_name": name})
        if path == "/dev/api/snap-push/":
            assert body["updown_id"] == "UP-1"
            return self._send(202, {"success": True, "status_details_url":
                                    f"http://{self.headers['Host']}/dev/api/snaps/ID1/builds/UP-1/status"})
        if path.endswith("/builds/UP-1/status"):
            s.polls += 1
            if s.polls < 2:
                return self._send(200, {"processed": False, "code": "being_processed"})
            return self._send(200, {"processed": True, "code": "ready_to_release", "can_release": True,
                                    "revision": 7})
        if path == "/dev/api/snap-release/":
            s.released.append(body)
            return self._send(200, {"success": True, "channel_map": []})
        m = re.match(r"^/dev/api/snaps/(\w+)/close$", path)
        if m:
            return self._send(200, {"closed_channels": body["channels"], "channel_maps": {}})
        m = re.match(r"^/api/v2/snaps/([\w-]+)/channel-map$", path)
        if m:
            return self._send(200, {
                "channel-map": [
                    {"architecture": "amd64", "channel": "latest/stable", "revision": 5},
                    {"architecture": "amd64", "channel": "latest/edge", "revision": 6,
                     "progressive": {"percentage": 20}},
                ],
                "revisions": [
                    {"revision": 5, "version": "1.0", "architectures": ["amd64"], "status": "Published"},
                    {"revision": 6, "version": "1.1", "architectures": ["amd64"], "status": "Published"},
                ],
                "snap": {"name": m.group(1), "tracks": [{"name": "latest"}], "default-track": None}})
        m = re.match(r"^/api/v2/snaps/([\w-]+)/releases$", path)
        if m:
            return self._send(200, {"releases": [], "revisions": [
                {"revision": 5, "version": "1.0", "architectures": ["amd64"]},
                {"revision": 6, "version": "1.1", "architectures": ["amd64"]}]})
        m = re.match(r"^/dev/api/snaps/(\w+)/metadata", path)
        if m:
            sid = m.group(1)
            if method == "PUT":
                s.metadata[sid].update(body)
            return self._send(200, s.metadata[sid])
        m = re.match(r"^/dev/api/snaps/(\w+)/binary-metadata", path)
        if m:
            sid = m.group(1)
            if method == "PUT":
                text = body.decode("latin-1")
                info = json.loads(re.search(r'name="info"\r\n\r\n(.*?)\r\n--', text, re.S).group(1))
                s.media[sid] = [{k: v for k, v in i.items() if k != "key"} for i in info]
            return self._send(200, s.media[sid])
        self._send(404, {"error_list": [{"code": "not-found", "message": path}]})


def start():
    state = State()
    handler = type("H", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    return server, state, {"dashboard": base, "sso": base, "storage": base}
