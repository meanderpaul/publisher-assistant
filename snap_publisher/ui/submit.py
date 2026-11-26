"""New submission wizard: build or pick a .snap → name → release → done."""

from __future__ import annotations

import os
import shlex
from typing import Callable

from gi.repository import Adw, GLib, Gtk

from .. import builder
from ..listing import check_snap_name
from ..store import StoreClient, StoreError
from .common import (RISK_LABELS, ProgressWindow, choose_file, command_box, idle, label, run_async,
                     show_error)


class SubmitWizard(Adw.Window):
    def __init__(self, parent: Gtk.Widget, client: StoreClient, owned: list[str],
                 on_finished: Callable[[str, bool], None]):
        super().__init__(title="New Submission", modal=True, default_width=620, default_height=640)
        self.set_transient_for(parent.get_root())
        self.client = client
        self.owned = set(owned)
        self.on_finished = on_finished
        self.snap: builder.SnapFile | None = None
        self.name = ""
        self.revision: int | None = None
        self.nav = Adw.NavigationView()
        self.set_content(self.nav)
        self.nav.add(self._start_page())

    # ---------------------------------------------------------- helpers

    def _page(self, title: str, tag: str, content: Gtk.Widget, footer: Gtk.Widget | None = None):
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        clamp = Adw.Clamp(maximum_size=520, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12,
                          child=content)
        tv.set_content(Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True))
        if footer:
            fb = Gtk.Box(margin_top=8, margin_bottom=8, margin_start=12, margin_end=12, halign=Gtk.Align.END,
                         spacing=8)
            fb.append(footer)
            tv.add_bottom_bar(fb)
        return Adw.NavigationPage(child=tv, title=title, tag=tag)

    @staticmethod
    def _steps(current: int) -> Gtk.Widget:
        names = ["Package", "Name", "Release", "Done"]
        box = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, margin_bottom=6)
        for i, n in enumerate(names):
            lbl = label(f"{i + 1}. {n}", "caption", wrap=False)
            if i == current:
                lbl.add_css_class("accent")
                lbl.add_css_class("heading")
            else:
                lbl.add_css_class("dim-label")
            box.append(lbl)
        return box

    # ---------------------------------------------------------- 1. package

    def _start_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.append(self._steps(0))
        box.append(label("What do you want to publish?", "title-2"))
        g = Adw.PreferencesGroup()
        have = Adw.ActionRow(title="I already have a .snap file", subtitle="Upload a package you built",
                             activatable=True)
        have.add_prefix(Gtk.Image(icon_name="package-x-generic-symbolic"))
        have.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        have.connect("activated", lambda *_: choose_file(self, "Snap package", ["*.snap"],
                                                         ["application/vnd.snap"], self._picked_file))
        build = Adw.ActionRow(title="Build from a project folder",
                              subtitle="A folder with snap/snapcraft.yaml. Runs snapcraft for you.",
                              activatable=True)
        build.add_prefix(Gtk.Image(icon_name="applications-engineering-symbolic"))
        build.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        build.connect("activated", lambda *_: choose_file(self, "Project folder", [], None, self._picked_folder,
                                                          folder=True))
        if not builder.snapcraft_available():
            build.set_sensitive(False)
            if os.environ.get("SNAP"):
                build.set_subtitle("Not available in the snap version. Build with snapcraft, then pick the "
                                   ".snap file, or install the .deb version of this app.")
            else:
                build.set_subtitle("Needs snapcraft. Install it with: sudo snap install snapcraft --classic")
        g.add(have)
        g.add(build)
        box.append(g)
        name_only = Adw.PreferencesGroup(description="Just want to reserve a name for later?")
        reserve = Adw.ActionRow(title="Register a name only", activatable=True)
        reserve.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        reserve.connect("activated", lambda *_: self.nav.push(self._name_page(reserve_only=True)))
        name_only.add(reserve)
        box.append(name_only)
        return self._page("New Submission", "start", box)

    def _picked_file(self, path: str):
        try:
            self.snap = builder.inspect_snap(path)
        except ValueError as exc:
            return show_error(self, "That file can't be used", exc)
        self.name = self.snap.name
        self.nav.push(self._name_page())

    def _picked_folder(self, folder: str):
        if not builder.find_project_file(folder):
            return show_error(self, "No snapcraft.yaml in that folder",
                              "Pick the folder that contains snap/snapcraft.yaml (or snapcraft.yaml).")
        self.nav.push(self._build_page(folder))

    def _build_page(self, folder: str):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self._steps(0))
        pname = builder.project_name(folder) or "?"
        box.append(label(f"Build “{pname}”", "title-2"))
        box.append(label(folder, "dim-label", "caption"))
        g = Adw.PreferencesGroup()
        destructive = Adw.SwitchRow(
            title="Build directly on this computer",
            subtitle="Faster, but installs build tools here. Off builds in a clean container (recommended).")
        g.add(destructive)
        box.append(g)
        cmd_holder = Gtk.Box()
        cmd_holder.append(command_box(builder.command_text(builder.pack_command(False), folder)))
        destructive.connect("notify::active", lambda r, _p: (
            cmd_holder.remove(cmd_holder.get_first_child()),
            cmd_holder.append(command_box(builder.command_text(builder.pack_command(r.get_active()), folder)))))
        box.append(cmd_holder)
        box.append(label("The first build can take several minutes while snapcraft prepares a build "
                         "environment.", "dim-label"))
        go = Gtk.Button(label="Build")
        go.add_css_class("suggested-action")

        def start(*_):
            win = ProgressWindow(self, "Building", command=builder.command_text(
                builder.pack_command(destructive.get_active()), folder))

            def done(path, error):
                if error:
                    idle(win.finish, error, False)
                    return
                idle(win.finish, "Built successfully.")
                idle(self._picked_file, path)
                GLib.timeout_add(800, lambda: (win.close(), False)[1])

            b = builder.Build(folder, lambda ln: idle(win.log, ln),
                              lambda f, m: idle(win.progress, f, m), done, destructive.get_active())
            win.on_cancel = b.cancel
            win.cancel_btn.set_visible(True)
            win.present()
            win.progress(-1, "Starting snapcraft…")
            b.start()

        go.connect("clicked", start)
        return self._page("Build", "build", box, go)

    # ---------------------------------------------------------- 2. name

    def _name_page(self, reserve_only: bool = False):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self._steps(1))
        nxt = Gtk.Button(label="Register Name" if reserve_only else "Next")
        nxt.add_css_class("suggested-action")

        if self.snap and self.name in self.owned:
            box.append(label(f"Update to “{self.name}”", "title-2"))
            box.append(label(f"You already own this name. Version {self.snap.version} will be added as a new "
                             "revision.", "dim-label"))
            box.append(self._snap_summary())
            nxt.connect("clicked", lambda *_: self.nav.push(self._release_page()))
            return self._page("Name", "name", box, nxt)

        box.append(label("Register the name", "title-2"))
        box.append(label("Every snap needs a unique name in the store. It's also the install command: "
                         "snap install <name>.", "dim-label"))
        if self.snap:
            box.append(self._snap_summary())
        g = Adw.PreferencesGroup()
        entry = Adw.EntryRow(title="Snap name", text=self.name)
        entry.set_sensitive(self.snap is None)  # name is fixed by the package
        state = Gtk.Image(valign=Gtk.Align.CENTER)
        entry.add_suffix(state)
        private = Adw.SwitchRow(title="Private", subtitle="Hide it from the store until you're ready")
        g.add(entry)
        g.add(private)
        box.append(g)
        msg = label("", "caption")
        box.append(msg)
        cmd_holder = Gtk.Box()
        box.append(cmd_holder)
        pending = {"id": 0, "ok": False}

        def check(*_):
            name = entry.get_text().strip()
            child = cmd_holder.get_first_child()
            if child:
                cmd_holder.remove(child)
            cmd_holder.append(command_box(f"snapcraft register {shlex.quote(name) if name else '<name>'}"
                                          + (" --private" if private.get_active() else "")))
            problem = check_snap_name(name)
            pending["ok"] = False
            nxt.set_sensitive(False)
            if problem:
                state.set_from_icon_name("dialog-warning-symbolic")
                msg.set_text(problem)
                return
            if name in self.owned:
                state.set_from_icon_name("emblem-ok-symbolic")
                msg.set_text("You already own this name.")
                pending["ok"] = True
                nxt.set_sensitive(True)
                return
            state.set_from_icon_name("content-loading-symbolic")
            msg.set_text("Checking…")
            if pending["id"]:
                GLib.source_remove(pending["id"])

            def query():
                pending["id"] = 0

                def ok(_):
                    if entry.get_text().strip() == name:
                        state.set_from_icon_name("emblem-ok-symbolic")
                        msg.set_text(f"“{name}” is available.")
                        pending["ok"] = True
                        nxt.set_sensitive(True)

                def err(e: StoreError):
                    if entry.get_text().strip() == name:
                        state.set_from_icon_name("dialog-warning-symbolic")
                        msg.set_text(e.message)

                run_async(lambda: self.client.check_name(name), ok, err)
                return False

            pending["id"] = GLib.timeout_add(500, query)

        entry.connect("changed", check)
        private.connect("notify::active", check)
        check()

        def register(*_):
            name = entry.get_text().strip()
            if name in self.owned:
                self.name = name
                return self._after_name(reserve_only)
            nxt.set_sensitive(False)

            def ok(_sid):
                self.owned.add(name)
                self.name = name
                self._after_name(reserve_only)

            def err(e):
                nxt.set_sensitive(True)
                show_error(self, "Couldn't register the name", e)

            run_async(lambda: self.client.register(name, private.get_active()), ok, err)

        nxt.connect("clicked", register)
        return self._page("Name", "name", box, nxt)

    def _after_name(self, reserve_only: bool):
        if reserve_only:
            self.nav.push(self._done_page(f"“{self.name}” is yours",
                                          "Next, build your snap and upload it, then set up the store listing."))
        else:
            self.nav.push(self._release_page())

    def _snap_summary(self):
        s = self.snap
        g = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=f"{s.name} {s.version}",
                            subtitle=f"{s.arch} · {s.size / 1e6:.1f} MB"
                            + (f" · {s.confinement} confinement" if s.confinement else "")
                            + (f" · {s.base}" if s.base else ""))
        row.add_prefix(Gtk.Image(icon_name="package-x-generic-symbolic"))
        g.add(row)
        if s.confinement == "classic":
            warn = Adw.ActionRow(title="Classic confinement needs approval",
                                 subtitle="The store team must approve classic snaps before they can be "
                                          "released. Ask on forum.snapcraft.io after uploading.")
            warn.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
            g.add(warn)
        if s.grade == "devel":
            warn = Adw.ActionRow(title="Development grade",
                                 subtitle="grade: devel snaps can only go to Beta or Edge.")
            warn.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
            g.add(warn)
        return g

    # ---------------------------------------------------------- 3. release

    def _release_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self._steps(2))
        box.append(label("Who should get it?", "title-2"))
        box.append(label("After uploading, the store checks the package automatically (usually a minute or "
                         "two). Then it goes to the channel you pick.", "dim-label"))
        g = Adw.PreferencesGroup()
        first = None
        radios = {}
        options = [("none", "Don't release yet", "Upload only. Release later from the Releases page.")]
        options += [(r, RISK_LABELS[r][0] + (" (recommended)" if r == "edge" else ""), RISK_LABELS[r][1])
                    for r in ("edge", "beta", "candidate", "stable")]
        for key, title, sub in options:
            row = Adw.ActionRow(title=title, subtitle=sub)
            rb = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            if first:
                rb.set_group(first)
            else:
                first = rb
            row.add_prefix(rb)
            row.set_activatable_widget(rb)
            if key in ("stable", "candidate") and self.snap and self.snap.grade == "devel":
                row.set_sensitive(False)
            g.add(row)
            radios[key] = rb
        radios["edge"].set_active(True)
        box.append(g)
        tg = Adw.PreferencesGroup()
        track = Adw.EntryRow(title="Track", text="latest")
        tg.add(track)
        box.append(tg)
        box.append(command_box(f"snapcraft upload --release=edge {shlex.quote(self.snap.path)}"))
        go = Gtk.Button(label="Upload")
        go.add_css_class("suggested-action")

        def start(*_):
            risk = next(k for k, rb in radios.items() if rb.get_active())
            chans = [] if risk == "none" else [f"{track.get_text().strip() or 'latest'}/{risk}"]
            self._upload(chans)

        go.connect("clicked", start)
        return self._page("Release", "release", box, go)

    def _upload(self, channels):
        win = ProgressWindow(self, "Uploading",
                             command=f"snapcraft upload {shlex.quote(self.snap.path)}"
                             + (f" --release={','.join(channels)}" if channels else ""))
        win.present()

        def progress(f, m):
            idle(win.progress, f, f"{m} {int(f * 100)}%" if f >= 0 else m)

        def ok(res):
            self.revision = res.revision
            for e in res.errors:
                win.log(e)
            if res.can_release:
                where = f" It's now in {', '.join(channels)}." if channels else ""
                win.close()
                self.nav.push(self._done_page(f"Revision {res.revision} uploaded",
                                              f"{self.snap.name} {self.snap.version} passed the store checks."
                                              + where))
            elif res.code == "need_manual_review":
                win.close()
                self.nav.push(self._done_page(
                    "Uploaded, waiting for review",
                    "The store team needs to look at this one by hand (common for snaps that ask for extra "
                    "permissions). You'll get an email. Once approved, it goes to the channel you picked."))
            else:
                win.finish("The store rejected this upload:\n• " + "\n• ".join(res.errors or [res.code]), False)
                if res.url:
                    win.log(f"Details: {res.url}")

        run_async(lambda: self.client.upload_snap(self.snap.name, self.snap.path, channels or None, progress),
                  ok, lambda e: win.finish(e.message, False))

    # ---------------------------------------------------------- 4. done

    def _done_page(self, title: str, body: str):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self._steps(3))
        st = Adw.StatusPage(icon_name="emblem-ok-symbolic", title=title, description=body)
        box.append(st)
        btns = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        listing = Gtk.Button(label="Set Up the Store Listing")
        listing.add_css_class("suggested-action")
        listing.add_css_class("pill")
        listing.connect("clicked", lambda *_: self._finish(True))
        close = Gtk.Button(label="Close")
        close.add_css_class("pill")
        close.connect("clicked", lambda *_: self._finish(False))
        btns.append(listing)
        btns.append(close)
        box.append(btns)
        page = self._page("Done", "done", box)
        page.set_can_pop(False)
        return page

    def _finish(self, open_listing: bool):
        self.close()
        self.on_finished(self.name, open_listing)
