"""'Allow AI Assistants': the switch, status, activity log and setup for AI apps."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Callable

from gi.repository import Adw, GLib, GObject, Gtk

from ..mcp_server import AppConnection, Server
from .common import SETTINGS, copy_text, idle, label, toast

WRITE_TOOLS = {
    "save_listing_draft": "saved a listing draft for {snap}. Review it on the Store Listing page.",
    "discard_listing_draft": "discarded the listing draft for {snap}",
    "publish_listing": "published the store listing for {snap}",
    "release_revision": "released revision {revision} of {snap} to {channels}",
}
FRIENDLY_TOOL = {
    "get_account": "Looked at your snaps", "get_listing": "Read the listing for {snap}",
    "check_requirements": "Checked requirements", "get_releases": "Read releases for {snap}",
    "check_name": "Checked the name {name}", "get_listing_guide": "Read the listing guide",
    "export_snapcraft_yaml": "Exported snapcraft.yaml for {snap}",
    "save_listing_draft": "Saved a listing draft for {snap}",
    "discard_listing_draft": "Discarded the draft for {snap}",
    "publish_listing": "Published the listing for {snap}",
    "release_revision": "Released revision {revision} of {snap} to {channels}",
}


def bridge_command() -> str:
    """The command an AI app should launch."""
    if os.environ.get("SNAP"):  # snap version: the bridge is a second app in the same snap
        return "/snap/bin/publisher-assistant.mcp"
    found = shutil.which("snap-publisher-mcp")
    if found:
        return found
    here = Path(__file__).resolve().parents[2] / "bin" / "snap-publisher-mcp"
    return str(here)


def client_config() -> dict:
    return {"mcpServers": {"snap-publisher": {"command": bridge_command(), "args": []}}}


def claude_desktop_config_path() -> Path | None:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")) / "Claude"
    return base / "claude_desktop_config.json" if base.is_dir() else None


def add_to_claude_desktop() -> str:
    """Merge our entry into Claude Desktop's config (keeping a backup). Returns the path."""
    path = claude_desktop_config_path()
    if path is None:
        raise OSError("Claude Desktop's settings folder wasn't found.")
    data = {}
    if path.exists():
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
        shutil.copy2(path, path.with_suffix(".json.bak"))
    data.setdefault("mcpServers", {})["snap-publisher"] = client_config()["mcpServers"]["snap-publisher"]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return str(path)


def _fmt(template: str, args: dict) -> str:
    vals = {k: (", ".join(v) if isinstance(v, list) else v) for k, v in args.items()}
    try:
        return template.format(**{"snap": "", "name": "", "revision": "", "channels": "", **vals})
    except (KeyError, IndexError, ValueError):
        return template


class AIAccess(GObject.Object):
    """Owns the connection and the activity log; emits 'changed' and 'activity'."""

    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "activity": (GObject.SignalFlags.RUN_FIRST, None, (str, str, bool)),  # tool, snap, is_error
    }

    def __init__(self, client, cred_store):
        super().__init__()
        self.server = Server(client=client, cred_store=cred_store, on_call=self._on_call)
        self.conn = AppConnection(self.server)
        self.log: list[tuple[float, str, bool]] = []
        self.error: str | None = None

    @property
    def enabled(self) -> bool:
        return self.conn.running

    def set_enabled(self, on: bool) -> None:
        self.error = None
        if on and not self.conn.running:
            try:
                self.conn.start()
            except OSError as exc:
                self.error = str(exc)
                on = False
        elif not on and self.conn.running:
            self.conn.stop()
        SETTINGS.set("ai_enabled", bool(on and self.conn.running))
        self.emit("changed")

    def shutdown(self):
        if self.conn.running:
            self.conn.stop()

    def _on_call(self, tool, args, result, is_error):  # called on a connection thread
        text = _fmt(FRIENDLY_TOOL.get(tool, tool), args)
        if is_error:
            text += f" (failed: {result.get('error', '')[:120]})"
        elif tool == "publish_listing" and not result.get("published"):
            text = f"Tried to publish the listing for {args.get('snap', '')}, but it needs fixes first"
            is_error = True
        idle(self._record, tool, args.get("snap", ""), text, is_error)

    def _record(self, tool, snap, text, is_error):
        self.log.append((time.time(), text, is_error))
        del self.log[:-100]
        self.emit("activity", tool, snap, is_error)
        self.emit("changed")


class AIAccessWindow(Adw.Window):
    def __init__(self, parent: Gtk.Widget, access: AIAccess):
        super().__init__(title="AI Assistants", modal=True, default_width=560, default_height=680)
        self.set_transient_for(parent.get_root())
        self.access = access
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        tv.set_content(page)
        self.set_content(tv)
        self.toasts = None

        g = Adw.PreferencesGroup(
            description="Let an AI assistant such as Claude help with your snaps while this app is open. "
                        "It uses this app's sign-in; it never sees your password or sign-in token.")
        self.switch = Adw.SwitchRow(title="Allow AI Assistants", active=access.enabled)
        self.switch.connect("notify::active", lambda r, _p: access.set_enabled(r.get_active()))
        self.status = Adw.ActionRow(title="Status")
        g.add(self.switch)
        g.add(self.status)
        page.add(g)

        can = Adw.PreferencesGroup(title="What the assistant can do")
        for icon, title, sub in (
                ("emblem-ok-symbolic", "Read", "Your snaps, listings and which version is on each channel"),
                ("emblem-ok-symbolic", "Check requirements", "Your snapcraft.yaml, .snap files and listings"),
                ("emblem-ok-symbolic", "Fill in listing drafts",
                 "Saved on this computer for you to review on the Store Listing page. Nothing goes live."),
                ("dialog-warning-symbolic", "Publish a listing or release a version",
                 "Only after you say yes in your chat with the assistant"),
                ("action-unavailable-symbolic", "Register names or upload packages", "Not allowed")):
            row = Adw.ActionRow(title=title, subtitle=sub)
            row.add_prefix(Gtk.Image(icon_name=icon))
            can.add(row)
        page.add(can)

        setup = Adw.PreferencesGroup(
            title="Connect an AI app",
            description="Add Publisher Assistant as a local MCP server in your AI app. It only works while this "
                        "app is open and the switch above is on.")
        cfg = json.dumps(client_config(), indent=2)
        view = Gtk.TextView(editable=False, monospace=True, top_margin=8, bottom_margin=8, left_margin=8,
                            right_margin=8, wrap_mode=Gtk.WrapMode.CHAR)
        view.get_buffer().set_text(cfg)
        frame = Gtk.ScrolledWindow(child=view, min_content_height=110)
        frame.add_css_class("card")
        setup.add(frame)
        btns = Gtk.Box(spacing=8, margin_top=8)
        copy = Gtk.Button(label="Copy Settings")
        copy.connect("clicked", lambda *_: (copy_text(self, cfg), self._toast("Copied")))
        btns.append(copy)
        if claude_desktop_config_path() is not None:
            add = Gtk.Button(label="Add to Claude Desktop")
            add.add_css_class("suggested-action")
            add.connect("clicked", self._add_claude)
            btns.append(add)
        setup.add(btns)
        setup.add(label("After adding it, restart the AI app so it picks up the new connection.",
                        "caption", "dim-label"))
        page.add(setup)

        self.log_group = Adw.PreferencesGroup(title="Recent activity")
        self.log_rows: list[Gtk.Widget] = []
        page.add(self.log_group)

        self._hid = access.connect("changed", lambda *_: self._refresh())
        self.connect("close-request", lambda *_: (access.disconnect(self._hid), False)[1])
        self._refresh()

    def _toast(self, text):
        toast(self.get_transient_for() or self, text)

    def _add_claude(self, *_):
        try:
            path = add_to_claude_desktop()
        except (OSError, ValueError) as exc:
            self._toast(f"Couldn't update Claude Desktop's settings: {exc}")
            return
        self._toast("Added. Restart Claude Desktop to connect.")
        self.status.set_subtitle(f"Added to {path} (a backup was kept). Restart Claude Desktop.")

    def _refresh(self):
        a = self.access
        if self.switch.get_active() != a.enabled:
            self.switch.set_active(a.enabled)
        if a.error:
            self.status.set_subtitle(a.error)
        elif a.enabled:
            last = a.conn.last_activity
            when = time.strftime("%H:%M", time.localtime(last)) if last else "not yet"
            self.status.set_subtitle(f"On. AI apps can connect while Publisher Assistant is open. Last request: {when}.")
        else:
            self.status.set_subtitle("Off. AI apps can't reach your Snap Store account through this app.")
        for r in self.log_rows:
            self.log_group.remove(r)
        self.log_rows = []
        for ts, text, err in reversed(a.log[-30:]):
            row = Adw.ActionRow(title=text, subtitle=time.strftime("%H:%M:%S", time.localtime(ts)))
            row.set_title_lines(3)
            if err:
                row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
            self.log_group.add(row)
            self.log_rows.append(row)
        if not a.log:
            row = Adw.ActionRow(title="Nothing yet")
            self.log_group.add(row)
            self.log_rows.append(row)


def indicator(access: AIAccess, on_click: Callable[[], None]) -> Gtk.Button:
    """Small 'AI on' pill for the header bar, visible only while access is on."""
    btn = Gtk.Button(label="AI on", tooltip_text="AI assistants can use this app. Click for details.",
                     valign=Gtk.Align.CENTER)
    btn.add_css_class("pill")
    btn.add_css_class("accent")
    btn.add_css_class("caption")
    btn.connect("clicked", lambda *_: on_click())

    def sync(*_):
        btn.set_visible(access.enabled)

    access.connect("changed", sync)
    sync()
    GLib.idle_add(lambda: (sync(), False)[1])
    return btn
