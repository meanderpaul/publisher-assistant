"""Publisher Assistant's built-in AI connection (Model Context Protocol).

Lets an assistant such as Claude read your snaps, check requirements and fill
in store listing drafts while Publisher Assistant is open and "Allow AI Assistants"
is switched on.

How it connects:
  * The app (when the switch is on) serves the tools on a private Unix socket
    in your runtime folder, readable only by you.
  * `snap-publisher-mcp` is what an AI app launches (MCP over stdio). It's a
    thin bridge that forwards each request to the running app. When the app is
    closed or the switch is off, every tool answers with how to turn it on.

Safety rules built into the tools:
  * Drafts are saved locally for you to review in Publisher Assistant.
  * publish_listing and release_revision only run with confirmed_by_user=true,
    which the assistant may set only after you said yes in the conversation.
  * Registering names and uploading packages are not available here.
  * The sign-in token is never returned to the assistant.

Standard library only: newline-delimited JSON-RPC 2.0 on stdin/stdout.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from . import __version__, drafts, requirements
from .creds import CredentialStore
from .listing import CATEGORIES, COMMON_LICENSES, Listing
from .store import NeedsLogin, StoreClient, StoreError, normalize_channel

PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]
GUIDE_URI = "snap-publisher://guide/listing"
GUIDE_PATH = Path(__file__).with_name("ai_guide.md")

INSTRUCTIONS = """Snap Store publishing for the user signed in to Publisher Assistant.

Rules:
- Fill in listings with save_listing_draft. Drafts stay on the user's computer and appear in Snap
  Publisher (snap -> Store Listing) with a banner, where the user reviews and presses Publish Listing.
- Call publish_listing or release_revision with confirmed_by_user=true ONLY after the user clearly
  said, in this conversation, to do that specific action. Approving wording is not approval to publish.
  Show what will change first; for Stable say it reaches every user.
- Registering names and uploading are not available here; point the user to Publisher Assistant -> New Submission.
- Never invent features, licences or links. Base listings on the project's README/snapcraft.yaml or
  what the user said; ask when unsure.
- Read get_listing_guide (store limits, categories, image sizes, how to write a good description,
  packaging requirements) before writing a listing or explaining requirement findings.

Typical listing flow: get_account -> get_listing -> (read the project, check_requirements with
project_folder) -> show the proposed fields in chat -> save_listing_draft -> fix any 'error'
findings -> tell the user to review it in Publisher Assistant, or publish when they say so ->
offer export_snapcraft_yaml so the project file stays in sync."""

NOT_RUNNING = ("Publisher Assistant's AI access is off. Ask the user to open Publisher Assistant and turn on "
               "Menu -> Allow AI Assistants, then try again.")
CATEGORY_KEYS = [k for k, _ in CATEGORIES]

_STR = {"type": "string"}
LISTING_PROPS = {
    "title": {"type": "string", "description": "Friendly name, max 40 characters."},
    "summary": {"type": "string", "description": "One line, max 78 characters."},
    "description": {"type": "string", "description": "Plain text, max 4096 characters. Blank lines separate "
                                                       "paragraphs; lines starting with '* ' are bullets."},
    "license": {"type": "string", "description": "SPDX expression, e.g. GPL-3.0-or-later or MIT."},
    "website": {"type": "string", "description": "https:// link."},
    "contact": {"type": "string", "description": "Email address or https:// link."},
    "source_code": {"type": "string", "description": "https:// link to the code (goes in snapcraft.yaml)."},
    "issues": {"type": "string", "description": "https:// link for bug reports (goes in snapcraft.yaml)."},
    "donation": {"type": "string", "description": "https:// donation link (goes in snapcraft.yaml)."},
    "keywords": {"type": "array", "items": _STR, "description": "Search keywords."},
    "primary_category": {"type": "string", "enum": CATEGORY_KEYS + [""]},
    "secondary_category": {"type": "string", "enum": CATEGORY_KEYS + [""]},
    "icon_path": {"type": "string", "description": "Absolute path to a local PNG/SVG icon (256x256 best)."},
    "banner_path": {"type": "string", "description": "Absolute path to a local 3:1 banner, e.g. 1440x480."},
    "screenshot_paths": {"type": "array", "items": _STR,
                         "description": "Absolute paths to local screenshots, added after existing ones (max 5 total)."},
}

TOOLS = [
    {"name": "get_account", "title": "Who is signed in",
     "description": "The signed-in Snap Store account and the snaps registered to it.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "get_listing", "title": "Read a store listing",
     "description": "Current store listing for a snap, any pending AI draft, problems and tips, and the "
                    "store's limits and allowed categories/licences.",
     "inputSchema": {"type": "object", "properties": {"snap": _STR}, "required": ["snap"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "check_requirements", "title": "Check store requirements",
     "description": "Check a project folder (snapcraft.yaml), a .snap file, and/or a snap's listing against "
                    "Snap Store requirements. Returns errors, warnings and tips.",
     "inputSchema": {"type": "object", "properties": {
         "project_folder": {"type": "string", "description": "Folder containing snap/snapcraft.yaml."},
         "snap_file": {"type": "string", "description": "Path to a .snap file."},
         "snap": {"type": "string", "description": "Registered snap name, to check its listing (with any draft)."}}},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "save_listing_draft", "title": "Fill in a listing draft",
     "description": "Save listing fields as a draft on this computer. Nothing is published. The user reviews "
                    "it in Publisher Assistant (Store Listing page) and publishes there, or asks you to publish. "
                    "Only include fields you want to change; omitted fields keep their current value. "
                    "Calling again replaces the previous draft fields you send.",
     "inputSchema": {"type": "object", "properties": {"snap": _STR, **LISTING_PROPS}, "required": ["snap"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
                     "openWorldHint": False}},
    {"name": "discard_listing_draft", "title": "Discard a listing draft",
     "description": "Delete the pending AI draft for a snap.",
     "inputSchema": {"type": "object", "properties": {"snap": _STR}, "required": ["snap"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False}},
    {"name": "publish_listing", "title": "Publish the listing draft",
     "description": "Publish the pending draft to the live store page. ONLY call this after the user has "
                    "explicitly told you, in this conversation, to publish this snap's listing; then set "
                    "confirmed_by_user=true. Show the user the final draft first.",
     "inputSchema": {"type": "object", "properties": {
         "snap": _STR, "confirmed_by_user": {"type": "boolean"}}, "required": ["snap", "confirmed_by_user"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}},
    {"name": "get_releases", "title": "Read releases",
     "description": "Which revision/version is on each channel per architecture, and the uploaded revisions.",
     "inputSchema": {"type": "object", "properties": {"snap": _STR}, "required": ["snap"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "release_revision", "title": "Release a revision",
     "description": "Release an uploaded revision to channels (e.g. latest/beta). ONLY call after the user "
                    "explicitly asked for this exact release in this conversation; then set "
                    "confirmed_by_user=true. Stable reaches every user, so state that before asking.",
     "inputSchema": {"type": "object", "properties": {
         "snap": _STR, "revision": {"type": "integer"},
         "channels": {"type": "array", "items": _STR, "description": "e.g. ['latest/edge'] or ['beta']"},
         "progressive_percent": {"type": "number", "minimum": 1, "maximum": 100,
                                 "description": "Roll out to only this % at first (optional)."},
         "confirmed_by_user": {"type": "boolean"}},
         "required": ["snap", "revision", "channels", "confirmed_by_user"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}},
    {"name": "check_name", "title": "Check a name",
     "description": "Check whether a snap name is valid and available to register (does not register it).",
     "inputSchema": {"type": "object", "properties": {"name": _STR}, "required": ["name"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "get_listing_guide", "title": "Listing and requirements guide",
     "description": "Store limits, categories, image sizes, how to write a good listing and what the packaging "
                    "requirements mean. Read this before writing a listing.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "export_snapcraft_yaml", "title": "Listing as snapcraft.yaml",
     "description": "The listing (with any draft) as top-level snapcraft.yaml keys, to keep the project in sync.",
     "inputSchema": {"type": "object", "properties": {"snap": _STR}, "required": ["snap"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
]


class ToolError(Exception):
    pass


class Server:
    def __init__(self, client: StoreClient | None = None, cred_store: CredentialStore | None = None,
                 on_call: Callable[[str, dict, dict, bool], None] | None = None):
        self.on_call = on_call  # (tool, args, result, is_error) -> None, for the app's activity log
        self.cred_store = cred_store or CredentialStore()
        if client is None:
            client = StoreClient(on_refresh=lambda c: self.cred_store.save(c))
            client.creds = self.cred_store.load()
        self.client = client
        self.handlers = {t["name"]: getattr(self, "t_" + t["name"]) for t in TOOLS}

    # ---------------------------------------------------------- helpers

    def _need_login(self):
        if not self.client.creds:
            self.client.creds = self.cred_store.load()
        if not self.client.creds:
            raise ToolError("Not signed in. Ask the user to open Publisher Assistant and sign in, then try again.")

    def _listing(self, snap: str, with_draft: bool = True) -> tuple[Listing, dict | None]:
        self._need_login()
        lst = Listing.from_store(self.client.get_metadata(snap), self.client.get_media(snap))
        drafts.apply_links(snap, lst)
        d = drafts.get_ai_draft(snap) if with_draft else None
        if d:
            drafts.apply_draft(lst, d)
        return lst, d

    @staticmethod
    def _listing_dict(lst: Listing) -> dict:
        return {
            "title": lst.title, "summary": lst.summary, "description": lst.description,
            "license": lst.license, "website": lst.website, "contact": lst.contact,
            "source_code": lst.source_code, "issues": lst.issues, "donation": lst.donation,
            "keywords": lst.keywords, "primary_category": lst.primary_category,
            "secondary_category": lst.secondary_category,
            "visibility": "private" if lst.private else "unlisted" if lst.unlisted else "public",
            "icon": (lst.icon.path or lst.icon.url) if lst.icon else None,
            "banner": (lst.banner.path or lst.banner.url) if lst.banner else None,
            "screenshots": [m.path or m.url for m in lst.screenshots],
        }

    # ---------------------------------------------------------- tools

    def t_get_account(self, args):
        self._need_login()
        acc = self.client.account()
        return {"username": acc.username, "display_name": acc.display_name, "email": acc.email,
                "snaps": [{"name": s.name, "status": s.status, "private": s.private,
                           "has_ai_draft": drafts.get_ai_draft(s.name) is not None} for s in acc.snaps]}

    def t_get_listing(self, args):
        snap = args["snap"]
        live, _ = self._listing(snap, with_draft=False)
        draft = drafts.get_ai_draft(snap)
        merged, _ = self._listing(snap) if draft else (live, None)
        return {"snap": snap, "store_page": f"https://snapcraft.io/{snap}",
                "live": self._listing_dict(live),
                "pending_draft": {k: v for k, v in (draft or {}).items()} or None,
                "with_draft_applied": self._listing_dict(merged) if draft else None,
                "findings": requirements.check_listing(merged),
                "limits": requirements.LIMITS, "categories": CATEGORY_KEYS,
                "common_licenses": COMMON_LICENSES}

    def t_check_requirements(self, args):
        out = {}
        if args.get("project_folder"):
            folder = os.path.expanduser(args["project_folder"])
            if not os.path.isdir(folder):
                raise ToolError(f"Folder not found: {folder}")
            out["project"] = requirements.check_project(folder)
        if args.get("snap_file"):
            path = os.path.expanduser(args["snap_file"])
            if not os.path.isfile(path):
                raise ToolError(f"File not found: {path}")
            out["snap_file"] = requirements.check_snap_file(path)
        if args.get("snap"):
            lst, _ = self._listing(args["snap"])
            out["listing"] = {"snap": args["snap"], "findings": requirements.check_listing(lst)}
        if not out:
            raise ToolError("Give project_folder, snap_file and/or snap.")
        out["blocking_errors"] = sum(1 for part in out.values() if isinstance(part, dict)
                                     for f in part.get("findings", []) if f["level"] == "error")
        return out

    def t_save_listing_draft(self, args):
        snap = args["snap"]
        self._need_login()
        if snap not in {s.name for s in self.client.account().snaps}:
            raise ToolError(f"'{snap}' isn't registered to this account.")
        fields = {k: v for k, v in args.items() if k in LISTING_PROPS}
        if not fields:
            raise ToolError("Nothing to save: include at least one listing field.")
        for k in ("icon_path", "banner_path"):
            if fields.get(k):
                fields[k] = os.path.abspath(os.path.expanduser(fields[k]))
                if not os.path.isfile(fields[k]):
                    raise ToolError(f"{k}: file not found: {fields[k]}")
        if fields.get("screenshot_paths"):
            paths = [os.path.abspath(os.path.expanduser(p)) for p in fields["screenshot_paths"]]
            missing = [p for p in paths if not os.path.isfile(p)]
            if missing:
                raise ToolError("screenshot_paths: files not found: " + ", ".join(missing))
            fields["screenshot_paths"] = paths
        for k in ("primary_category", "secondary_category"):
            if fields.get(k) and fields[k] not in CATEGORY_KEYS:
                raise ToolError(f"{k} must be one of: {', '.join(CATEGORY_KEYS)}")
        previous = drafts.get_ai_draft(snap) or {}
        merged = {**{k: v for k, v in previous.items() if not k.startswith("_")}, **fields}
        drafts.set_ai_draft(snap, merged)
        lst, _ = self._listing(snap)
        findings = requirements.check_listing(lst)
        return {"saved": True, "published": False, "snap": snap, "draft": merged,
                "findings": findings,
                "blocking_errors": sum(1 for f in findings if f["level"] == "error"),
                "next_step": "Tell the user the draft is ready to review in Publisher Assistant → their snap → "
                             "Store Listing, where they can edit and press Publish Listing. Or they can ask "
                             "you to publish it."}

    def t_discard_listing_draft(self, args):
        drafts.clear_ai_draft(args["snap"])
        return {"discarded": True}

    def t_publish_listing(self, args):
        snap = args["snap"]
        if args.get("confirmed_by_user") is not True:
            raise ToolError("Not published. Ask the user to confirm publishing this listing, then call again "
                            "with confirmed_by_user=true.")
        draft = drafts.get_ai_draft(snap)
        if not draft:
            raise ToolError("There's no pending draft to publish. Save one with save_listing_draft first.")
        lst, _ = self._listing(snap)
        errors = [f for f in requirements.check_listing(lst) if f["level"] == "error"]
        if errors:
            return {"published": False, "errors": errors,
                    "message": "Fix these first; nothing was published."}
        self.client.set_metadata(snap, lst.metadata_payload())
        new = [(m.type, m.path) for m in lst.media_items() if m.is_new]
        if new:
            keep = [{"type": m.type, "hash": m.hash, "filename": m.filename, "url": m.url}
                    for m in lst.media_items() if not m.is_new and m.hash]
            self.client.set_media(snap, keep, new)
        drafts.save_links(snap, lst)
        drafts.clear_ai_draft(snap)
        return {"published": True, "store_page": f"https://snapcraft.io/{snap}",
                "images_uploaded": len(new),
                "note": "Links for source code, issues and donations are not part of the store's listing API; "
                        "add them to snapcraft.yaml (see export_snapcraft_yaml) so the next upload sets them."}

    def t_get_releases(self, args):
        self._need_login()
        snap = args["snap"]
        cm = self.client.channel_map(snap)
        return {"snap": snap, "tracks": cm.tracks, "default_track": cm.default_track,
                "architectures": cm.architectures,
                "channels": [{"architecture": e.architecture, "channel": e.channel, "revision": e.revision,
                              "version": e.version, "progressive_percent": e.progressive}
                             for e in cm.entries],
                "revisions": [{"revision": r.revision, "version": r.version, "architectures": r.architectures,
                               "created_at": r.created_at, "status": r.status}
                              for r in self.client.revisions(snap)[:25]]}

    def t_release_revision(self, args):
        if args.get("confirmed_by_user") is not True:
            raise ToolError("Not released. Ask the user to confirm this exact release, then call again with "
                            "confirmed_by_user=true.")
        self._need_login()
        try:
            chans = [normalize_channel(c) for c in args["channels"]]
        except ValueError as exc:
            raise ToolError(str(exc))
        if not chans:
            raise ToolError("Give at least one channel.")
        pct = args.get("progressive_percent")
        self.client.release(args["snap"], int(args["revision"]), chans, pct if pct and pct < 100 else None)
        return {"released": True, "snap": args["snap"], "revision": int(args["revision"]), "channels": chans,
                "progressive_percent": pct if pct and pct < 100 else None}

    def t_check_name(self, args):
        from .listing import check_snap_name
        name = args["name"].strip()
        problem = check_snap_name(name)
        if problem:
            return {"name": name, "valid": False, "available": False, "reason": problem}
        self._need_login()
        try:
            self.client.check_name(name)
            return {"name": name, "valid": True, "available": True}
        except StoreError as e:
            return {"name": name, "valid": True, "available": False, "reason": e.message}

    def t_get_listing_guide(self, args):
        return {"guide": GUIDE_PATH.read_text(encoding="utf-8")}

    def t_export_snapcraft_yaml(self, args):
        lst, _ = self._listing(args["snap"])
        return {"yaml": lst.to_snapcraft_yaml(args["snap"])}

    # ---------------------------------------------------------- protocol

    def call_tool(self, name: str, args: dict) -> dict:
        args = args or {}
        if name not in self.handlers:
            obj, err = {"error": f"Unknown tool {name}"}, True
        else:
            try:
                obj, err = self.handlers[name](args), False
            except ToolError as exc:
                obj, err = {"error": str(exc)}, True
            except NeedsLogin as exc:
                obj, err = {"error": exc.message + " Ask the user to sign in again in Publisher Assistant."}, True
            except StoreError as exc:
                obj, err = {"error": exc.message}, True
            except KeyError as exc:
                obj, err = {"error": f"Missing argument: {exc}"}, True
        if self.on_call:
            try:
                self.on_call(name, args, obj, err)
            except Exception:
                traceback.print_exc(file=sys.stderr)
        return _text_result(obj, err)

    def handle(self, msg: dict) -> dict | None:
        return handle_message(msg, self)


def _text_result(obj, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, indent=2, ensure_ascii=False)}],
            "structuredContent": obj if isinstance(obj, dict) else {"result": obj}, "isError": is_error}


def _rpc_result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _rpc_error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle_message(msg: dict, server: "Server | None", forward: Callable[[dict], dict] | None = None):
    """Answer one JSON-RPC message.

    Protocol basics (initialize, tools/list, resources) are answered locally so an AI app always sees
    the tools. tools/call goes to `server` (inside the app) or `forward` (the bridge)."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # notification
        return None
    try:
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return _rpc_result(mid, {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}, "resources": {}},
                "serverInfo": {"name": "snap-publisher", "title": "Publisher Assistant", "version": __version__},
                "instructions": INSTRUCTIONS})
        if method == "ping":
            return _rpc_result(mid, {})
        if method == "tools/list":
            return _rpc_result(mid, {"tools": TOOLS})
        if method == "resources/list":
            return _rpc_result(mid, {"resources": [{"uri": GUIDE_URI, "name": "listing-guide",
                                                    "title": "Snap Store listing and requirements guide",
                                                    "mimeType": "text/markdown"}]})
        if method == "resources/read":
            uri = (msg.get("params") or {}).get("uri")
            if uri != GUIDE_URI:
                return _rpc_error(mid, -32002, f"Resource not found: {uri}")
            return _rpc_result(mid, {"contents": [{"uri": GUIDE_URI, "mimeType": "text/markdown",
                                                   "text": GUIDE_PATH.read_text(encoding="utf-8")}]})
        if method == "tools/call":
            p = msg.get("params") or {}
            if server is not None:
                return _rpc_result(mid, server.call_tool(p.get("name", ""), p.get("arguments") or {}))
            if p.get("name") == "get_listing_guide":  # works even when the app is closed
                return _rpc_result(mid, _text_result({"guide": GUIDE_PATH.read_text(encoding="utf-8")}))
            return forward(msg) if forward else _rpc_result(mid, _text_result({"error": NOT_RUNNING}, True))
        return _rpc_error(mid, -32601, f"Unknown method {method}")
    except Exception as exc:  # never crash the connection
        traceback.print_exc(file=sys.stderr)
        return _rpc_error(mid, -32603, str(exc))


# ---------------------------------------------------------------- the app side

SOCKET_NAME = "snap-publisher-ai.sock"


def _runtime_dirs() -> list[str]:
    """Where the app's socket may live, most likely first.

    AI apps often start the bridge with a trimmed environment (no XDG_RUNTIME_DIR), so both sides
    also check the standard per-user runtime folder and a private cache folder."""
    dirs = []
    for d in (os.environ.get("XDG_RUNTIME_DIR"), f"/run/user/{os.getuid()}"):
        if d and os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK) and d not in dirs:
            dirs.append(d)
    dirs.append(os.path.join(os.path.expanduser("~/.cache"), "snap-publisher"))
    return dirs


def socket_path() -> Path:
    """Where the app creates its socket."""
    base = _runtime_dirs()[0]
    os.makedirs(base, mode=0o700, exist_ok=True)
    return Path(base) / SOCKET_NAME


def socket_candidates() -> list[Path]:
    """Where the bridge looks for the app's socket."""
    return [Path(d) / SOCKET_NAME for d in _runtime_dirs()]


class AppConnection:
    """Serves the tools on a private Unix socket while AI access is switched on in the app."""

    def __init__(self, server: Server):
        self.server = server
        self.path = socket_path()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.running = False
        self.last_activity: float | None = None

    def start(self) -> None:
        if self.running:
            return
        if self.path.exists():
            if _socket_alive(self.path):
                raise OSError("Another copy of Publisher Assistant already has AI access switched on.")
            self.path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)  # socket file is created 0600: only this user can connect
        try:
            sock.bind(str(self.path))
        finally:
            os.umask(old)
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
        sock.listen(8)
        sock.settimeout(0.5)
        self._sock = sock
        self.running = True
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def _accept_loop(self):
        while self.running and self._sock:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not _same_user(conn):
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket):
        with conn, conn.makefile("rwb") as f:
            for line in f:
                if not self.running:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                self.last_activity = time.time()
                out = handle_message(msg, self.server) if isinstance(msg, dict) else None
                if out is not None:
                    f.write((json.dumps(out) + "\n").encode())
                    f.flush()


def _same_user(conn: socket.socket) -> bool:
    try:
        import struct
        creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", creds)
        return uid == os.getuid()
    except (OSError, AttributeError):
        return True  # file permissions (0600) already restrict access


def _socket_alive(path: Path) -> bool:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1)
    try:
        s.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        s.close()


# ---------------------------------------------------------------- the bridge (what AI apps launch)

def _connect() -> socket.socket | None:
    for path in socket_candidates():
        if not path.exists():
            continue
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(300)  # publishing images can take a while
        try:
            s.connect(str(path))
            return s
        except OSError:
            s.close()
    return None


def _forward(msg: dict) -> dict:
    mid = msg.get("id")
    s = _connect()
    if s is None:
        return _rpc_result(mid, _text_result({"error": NOT_RUNNING}, True))
    try:
        with s, s.makefile("rwb") as f:
            f.write((json.dumps(msg) + "\n").encode())
            f.flush()
            line = f.readline()
        if not line:
            return _rpc_result(mid, _text_result({"error": NOT_RUNNING}, True))
        return json.loads(line)
    except (OSError, ValueError) as exc:
        return _rpc_result(mid, _text_result({"error": f"Lost the connection to Publisher Assistant: {exc}"}, True))


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out = _rpc_error(None, -32700, "Parse error")
        else:
            out = handle_message(msg, None, _forward) if isinstance(msg, dict) else None
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
