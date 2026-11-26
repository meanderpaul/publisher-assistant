"""Releases page: who gets which version (channel map), revisions, release/close/upload."""

from __future__ import annotations

import shlex

from gi.repository import Adw, Gtk

from ..store import RISKS, ChannelMap, Revision, StoreClient, normalize_channel
from .common import (RISK_LABELS, ProgressWindow, ask, choose_file, command_box, idle, label,
                     run_async, show_error, toast)


class ReleasesPage(Gtk.Box):
    def __init__(self, client: StoreClient, name: str):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.client = client
        self.name = name
        self.cmap: ChannelMap | None = None
        self.revs: list[Revision] = []
        self.arch: str | None = None

        self.page = Adw.PreferencesPage()
        self.page.set_vexpand(True)
        self.append(self.page)

        # actions bar
        top = Adw.PreferencesGroup()
        bar = Gtk.Box(spacing=8)
        self.arch_combo = Gtk.DropDown.new_from_strings(["—"])
        self.arch_combo.set_tooltip_text("Processor type (architecture)")
        self.arch_combo.connect("notify::selected", self._arch_changed)
        upload = Gtk.Button(label="Upload New Version…")
        upload.add_css_class("suggested-action")
        upload.connect("clicked", self._upload)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh")
        refresh.connect("clicked", lambda *_: self.load())
        bar.append(label("Show releases for", "dim-label", wrap=False))
        bar.append(self.arch_combo)
        spacer = Gtk.Box(hexpand=True)
        bar.append(spacer)
        bar.append(refresh)
        bar.append(upload)
        top.add(bar)
        self.page.add(top)

        self.groups: list[Adw.PreferencesGroup] = []
        self.status = Adw.StatusPage(icon_name="content-loading-symbolic", title="Loading releases…")
        self.status.set_vexpand(True)
        self.append(self.status)
        self.page.set_visible(False)

    # ---------------------------------------------------------- load

    def load(self):
        self.status.set_title("Loading releases…")
        self.status.set_description("")
        self.status.set_visible(True)
        self.page.set_visible(False)

        def fetch():
            return self.client.channel_map(self.name), self.client.revisions(self.name)

        def ok(res):
            self.cmap, self.revs = res
            archs = self.cmap.architectures or ["amd64"]
            if self.arch not in archs:
                self.arch = archs[0]
            self.arch_combo.set_model(Gtk.StringList.new(archs))
            self.arch_combo.set_selected(archs.index(self.arch))
            self.status.set_visible(False)
            self.page.set_visible(True)
            self._build()

        def err(e):
            self.status.set_icon_name("dialog-warning-symbolic")
            self.status.set_title("Couldn't load releases")
            self.status.set_description(e.message)

        run_async(fetch, ok, err)

    def _arch_changed(self, *_):
        if not self.cmap:
            return
        item = self.arch_combo.get_selected_item()
        if item is not None and item.get_string() != self.arch:
            self.arch = item.get_string()
            self._build()

    def _build(self):
        for g in self.groups:
            self.page.remove(g)
        self.groups = []
        cm = self.cmap
        if not cm:
            return
        if not cm.revisions:
            g = Adw.PreferencesGroup(title="Nothing uploaded yet",
                                     description="Upload a .snap file to create your first version.")
            self._add(g)
            return
        for track in cm.tracks:
            title = "Who gets which version" if len(cm.tracks) == 1 else f"Track “{track}”"
            g = Adw.PreferencesGroup(title=title,
                                     description="Each channel is a release line. People on Stable get "
                                                 "updates only when you release there.")
            for risk in RISKS:
                ch = f"{track}/{risk}"
                g.add(self._channel_row(ch, risk))
            for e in cm.entries:
                if e.architecture == self.arch and e.track == track and e.branch:
                    g.add(self._channel_row(e.channel, e.risk, branch=e.branch))
            self._add(g)

        rg = Adw.PreferencesGroup(title="Uploaded versions",
                                  description="Every upload gets a revision number. Release any of them "
                                              "to a channel, or roll back by releasing an older one.")
        shown = [r for r in self.revs if not self.arch or self.arch in r.architectures or not r.architectures]
        for r in shown[:50]:
            rg.add(self._revision_row(r))
        if not shown:
            rg.add(Adw.ActionRow(title="No versions for this processor type"))
        self._add(rg)

    def _add(self, g):
        self.page.add(g)
        self.groups.append(g)

    def _channel_row(self, channel: str, risk: str, branch: str | None = None) -> Adw.ActionRow:
        cm = self.cmap
        e = cm.lookup(self.arch, channel)
        name, explain = RISK_LABELS[risk]
        title = f"{name} › {branch}" if branch else name
        row = Adw.ActionRow(title=title)
        if e:
            sub = f"Version {e.version or '?'} (revision {e.revision})"
            if e.progressive is not None and e.progressive < 100:
                sub += f" · rolling out to {e.progressive:g}%"
            if e.expiration:
                sub += f" · expires {e.expiration[:10]}"
            row.set_subtitle(sub + f"\n{explain}")
            menu = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER,
                                  tooltip_text="More actions")
            menu.add_css_class("flat")
            pop = Gtk.Popover()
            pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                           margin_start=6, margin_end=6)
            idx = RISKS.index(risk)
            for higher in RISKS[:idx][::-1]:
                b = Gtk.Button(label=f"Promote to {RISK_LABELS[higher][0]}")
                b.add_css_class("flat")
                b.connect("clicked", lambda _b, h=higher, rev=e.revision, ver=e.version: (
                    pop.popdown(), self._release(rev, ver, [f"{e.track}/{h}"])))
                pbox.append(b)
            close = Gtk.Button(label="Close this channel")
            close.add_css_class("flat")
            close.add_css_class("error")
            close.connect("clicked", lambda *_: (pop.popdown(), self._close(channel)))
            pbox.append(close)
            pop.set_child(pbox)
            menu.set_popover(pop)
            row.add_suffix(menu)
            if idx > 0:
                promote = Gtk.Button(label=f"Promote to {RISK_LABELS[RISKS[idx - 1]][0]}",
                                     valign=Gtk.Align.CENTER)
                promote.connect("clicked", lambda *_: self._release(
                    e.revision, e.version, [f"{e.track}/{RISKS[idx - 1]}"]))
                row.add_suffix(promote)
        else:
            row.set_subtitle(f"Nothing released here\n{explain}")
            row.add_css_class("dim-label")
        return row

    def _revision_row(self, r: Revision) -> Adw.ActionRow:
        live = [e.channel for e in self.cmap.entries if e.revision == r.revision]
        row = Adw.ActionRow(title=f"Version {r.version}", subtitle=f"Revision {r.revision}"
                            + (f" · uploaded {r.created_at[:10]}" if r.created_at else "")
                            + (f" · in {', '.join(live)}" if live else "")
                            + (f" · {r.confinement}" if r.confinement else ""))
        btn = Gtk.Button(label="Release…", valign=Gtk.Align.CENTER)
        btn.connect("clicked", lambda *_: self._release_dialog(r))
        row.add_suffix(btn)
        return row

    # ---------------------------------------------------------- actions

    def _release_dialog(self, r: Revision):
        track = self.cmap.default_track if self.cmap else "latest"
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        group = Adw.PreferencesGroup(title="Release to")
        checks = {}
        for risk in RISKS:
            name, explain = RISK_LABELS[risk]
            row = Adw.ActionRow(title=name, subtitle=explain)
            chk = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            group.add(row)
            checks[risk] = chk
        checks["edge"].set_active(True)
        box.append(group)
        opts = Adw.PreferencesGroup()
        track_row = Adw.EntryRow(title="Track", text=track)
        branch_row = Adw.EntryRow(title="Branch (optional, for hotfix testing)")
        rollout = Adw.SpinRow.new_with_range(1, 100, 5)
        rollout.set_title("Roll out to this % of people")
        rollout.set_subtitle("100% releases to everyone on the channel at once")
        rollout.set_value(100)
        for w in (track_row, branch_row, rollout):
            opts.add(w)
        box.append(opts)

        def channels():
            t = track_row.get_text().strip() or "latest"
            b = branch_row.get_text().strip()
            return [f"{t}/{risk}" + (f"/{b}" if b else "") for risk, c in checks.items() if c.get_active()]

        cmd = command_box(f"snapcraft release {shlex.quote(self.name)} {r.revision} <channels, e.g. latest/edge>")
        box.append(cmd)

        def go():
            chs = channels()
            if not chs:
                return show_error(self, "Pick at least one channel", "Choose where this version should go.")
            self._release(r.revision, r.version, chs, rollout.get_value())

        ask(self, f"Release version {r.version}",
            f"Revision {r.revision}. People following the channels you pick will get it.",
            "Release", go, extra=box)

    def _release(self, revision: int, version: str, chans: list[str], percent: float = 100):
        try:
            chans = [normalize_channel(c) for c in chans]
        except ValueError as exc:
            return show_error(self, "That channel isn't valid", str(exc))
        stable = [c for c in chans if c.split("/")[1] == "stable"]

        def do():
            def ok(_):
                where = ", ".join(chans)
                toast(self, f"Version {version} is now in {where}")
                self.load()

            run_async(lambda: self.client.release(self.name, revision, chans,
                                                  percent if percent < 100 else None),
                      ok, lambda e: show_error(self, "Couldn't release", e))

        cmd = f"snapcraft release {shlex.quote(self.name)} {revision} {','.join(chans)}"
        if percent < 100:
            cmd += f" --progressive {int(percent)}"
        if stable:
            ask(self, "Release to everyone?",
                f"Version {version} will be offered to everyone on {', '.join(stable)}"
                + (f" ({percent:g}% at first)" if percent < 100 else "")
                + ". Installed copies update automatically.",
                "Release to Stable", do, extra=command_box(cmd))
        else:
            do()

    def _close(self, channel: str):
        def do():
            run_async(lambda: self.client.close(self.name, [channel]),
                      lambda _: (toast(self, f"Closed {channel}"), self.load()),
                      lambda e: show_error(self, "Couldn't close the channel", e))

        ask(self, f"Close {channel}?",
            "People on this channel will follow the next more stable channel instead. "
            "Nothing is deleted, and you can release to it again later.",
            "Close Channel", do, destructive=True,
            extra=command_box(f"snapcraft close {shlex.quote(self.name)} {channel}"))

    def _upload(self, *_):
        choose_file(self, "Snap package", ["*.snap"], ["application/vnd.snap"], self._upload_file)

    def _upload_file(self, path: str):
        from ..builder import inspect_snap
        try:
            info = inspect_snap(path)
        except ValueError as exc:
            return show_error(self, "That file can't be uploaded", exc)
        if info.name != self.name:
            return show_error(self, "This file is for a different snap",
                              f"The file is for “{info.name}”, but you're looking at “{self.name}”.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        group = Adw.PreferencesGroup()
        combo = Adw.ComboRow(title="Release after the store checks it")
        options = ["Don't release yet", "Edge (recommended)", "Beta", "Candidate", "Stable"]
        combo.set_model(Gtk.StringList.new(options))
        combo.set_selected(1)
        group.add(combo)
        box.append(group)
        box.append(command_box(f"snapcraft upload --release=edge {shlex.quote(path)}"))

        def go():
            sel = combo.get_selected()
            chans = [] if sel == 0 else [f"latest/{['edge', 'beta', 'candidate', 'stable'][sel - 1]}"]
            self._run_upload(path, chans)

        ask(self, f"Upload version {info.version}?",
            f"{info.name} {info.version} for {info.arch}, {info.size / 1e6:.1f} MB.", "Upload", go, extra=box)

    def _run_upload(self, path: str, channels: list[str]):
        win = ProgressWindow(self, "Uploading", command=f"snapcraft upload {shlex.quote(path)}")
        win.present()

        def progress(frac, msg):
            idle(win.progress, frac, f"{msg} {int(frac * 100)}%" if frac >= 0 else msg)

        def ok(res):
            if res.can_release:
                where = f" and released to {', '.join(channels)}" if channels else ""
                win.finish(f"Revision {res.revision} is ready{where}.")
            elif res.code == "need_manual_review":
                win.finish("The store team needs to review this upload by hand. This is normal for snaps "
                           "that ask for extra permissions. You'll get an email when it's done.", ok=True)
            else:
                win.finish("The store rejected this upload:\n• " + "\n• ".join(res.errors or [res.code]), ok=False)
            for e in res.errors:
                win.log(e)
            if res.url:
                win.log(f"Details: {res.url}")
            self.load()

        def err(e):
            win.finish(e.message, ok=False)

        run_async(lambda: self.client.upload_snap(self.name, path, channels or None, progress), ok, err)
