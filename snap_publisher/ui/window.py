"""Main window: sign-in, then a sidebar of your snaps with Releases and Listing pages."""

from __future__ import annotations

from gi.repository import Adw, Gio, GLib, Gtk

from ..creds import Credentials, CredentialStore
from ..store import Account, NeedsLogin, StoreClient
from .ai_access import WRITE_TOOLS, AIAccess, AIAccessWindow, indicator
from .common import SETTINGS, ask, command_box, copy_text, label, run_async, save_file, show_error, toast
from .listing_page import ListingPage
from .login import LoginPage
from .releases import ReleasesPage
from .submit import SubmitWizard


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Publisher Assistant", default_width=1180, default_height=780)
        self.set_size_request(360, 400)
        self.cred_store = CredentialStore()
        self.remember = True
        self.client = StoreClient(on_refresh=self._refreshed)
        self.account: Account | None = None
        self.views: dict[str, Gtk.Widget] = {}
        self.pages: dict[str, tuple] = {}
        self.ai = AIAccess(self.client, self.cred_store)
        self.ai.connect("activity", self._ai_activity)
        self.connect("close-request", lambda *_: (self.ai.shutdown(), False)[1])

        self.toasts = Adw.ToastOverlay()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts.set_child(self.stack)
        self.set_content(self.toasts)

        loading = Adw.StatusPage(icon_name="io.github.meanderpaul.SnapPublisher", title="Publisher Assistant",
                                 description="Connecting to the Snap Store…")
        self.stack.add_named(loading, "loading")
        self.login = LoginPage(self.client, self._signed_in)
        self.stack.add_named(self.login, "login")
        self.stack.add_named(self._build_main(), "main")
        self._install_actions()

        creds = self.cred_store.load()
        if creds:
            self.client.creds = creds
            self.stack.set_visible_child_name("loading")
            self._load_account()
        else:
            self.stack.set_visible_child_name("login")

    # ---------------------------------------------------------- layout

    def _build_main(self):
        self.split = Adw.NavigationSplitView(min_sidebar_width=240, max_sidebar_width=320)

        # sidebar
        side = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        new_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="New submission")
        new_btn.connect("clicked", lambda *_: self.new_submission())
        hb.pack_start(new_btn)
        menu = Gio.Menu()
        self.account_section = Gio.Menu()
        menu.append_section(None, self.account_section)
        tools = Gio.Menu()
        tools.append("Show Terminal Commands", "win.show-commands")
        tools.append("Allow AI Assistants", "win.ai-access")
        tools.append("AI Assistants…", "win.ai-settings")
        tools.append("Use Sign-In with snapcraft…", "win.export-creds")
        menu.append_section(None, tools)
        last = Gio.Menu()
        last.append("Sign Out", "win.sign-out")
        last.append("About Publisher Assistant", "app.about")
        menu.append_section(None, last)
        hb.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu",
                                   primary=True))
        hb.pack_end(indicator(self.ai, self.open_ai_settings))
        side.add_top_bar(hb)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.search = Gtk.SearchEntry(placeholder_text="Find a snap", margin_start=8, margin_end=8,
                                      margin_top=4, margin_bottom=4)
        self.search.connect("search-changed", lambda *_: self.snap_list.invalidate_filter())
        box.append(self.search)
        self.snap_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.snap_list.add_css_class("navigation-sidebar")
        self.snap_list.set_filter_func(self._filter)
        self.snap_list.connect("row-selected", self._selected)
        box.append(Gtk.ScrolledWindow(child=self.snap_list, vexpand=True,
                                      hscrollbar_policy=Gtk.PolicyType.NEVER))
        new_big = Gtk.Button(label="New Submission", margin_start=8, margin_end=8, margin_top=8, margin_bottom=8)
        new_big.add_css_class("suggested-action")
        new_big.connect("clicked", lambda *_: self.new_submission())
        box.append(new_big)
        side.set_content(box)
        self.split.set_sidebar(Adw.NavigationPage(child=side, title="My Snaps"))

        # content
        content = Adw.ToolbarView()
        self.content_header = Adw.HeaderBar()
        self.switcher = Adw.ViewSwitcher(policy=Adw.ViewSwitcherPolicy.WIDE)
        self.content_header.set_title_widget(self.switcher)
        open_web = Gtk.Button(icon_name="web-browser-symbolic", tooltip_text="Open the store page")
        open_web.connect("clicked", self._open_store_page)
        self.content_header.pack_end(open_web)
        content.add_top_bar(self.content_header)
        self.content_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.empty = Adw.StatusPage(icon_name="io.github.meanderpaul.SnapPublisher",
                                    title="Welcome to Publisher Assistant",
                                    description="Pick a snap on the left, or start a new submission.")
        start = Gtk.Button(label="New Submission", halign=Gtk.Align.CENTER)
        start.add_css_class("suggested-action")
        start.add_css_class("pill")
        start.connect("clicked", lambda *_: self.new_submission())
        self.empty.set_child(start)
        self.content_stack.add_named(self.empty, "empty")
        content.set_content(self.content_stack)
        self.content_page = Adw.NavigationPage(child=content, title="Snap")
        self.split.set_content(self.content_page)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)
        return self.split

    def _install_actions(self):
        show = Gio.SimpleAction.new_stateful("show-commands", None,
                                             GLib.Variant.new_boolean(bool(SETTINGS.get("show_commands", False))))

        def toggle(action, _):
            new = not action.get_state().get_boolean()
            action.set_state(GLib.Variant.new_boolean(new))
            SETTINGS.set("show_commands", new)

        show.connect("activate", toggle)
        self.add_action(show)

        ai = Gio.SimpleAction.new_stateful("ai-access", None, GLib.Variant.new_boolean(False))
        ai.connect("activate", lambda a, _p: self.set_ai_enabled(not a.get_state().get_boolean()))
        self.add_action(ai)
        self.ai.connect("changed", lambda *_: ai.set_state(GLib.Variant.new_boolean(self.ai.enabled)))
        settings = Gio.SimpleAction.new("ai-settings", None)
        settings.connect("activate", lambda *_: self.open_ai_settings())
        self.add_action(settings)
        if SETTINGS.get("ai_enabled", False):
            self.ai.set_enabled(True)
        for name, cb in (("sign-out", self._sign_out), ("export-creds", self._export_creds),
                         ("new-submission", lambda *_: self.new_submission())):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", cb)
            self.add_action(a)

    # ---------------------------------------------------------- account

    def _signed_in(self, creds: Credentials, remember: bool):
        self.remember = remember
        if remember:
            where = self.cred_store.save(creds)
            if where == "file":
                toast(self, "No keyring found, so your sign-in is saved in a private file instead")
        self.stack.set_visible_child_name("loading")
        self._load_account()

    def _refreshed(self, creds: Credentials):
        if self.remember:
            self.cred_store.save(creds)

    def _load_account(self, select: str | None = None):
        def ok(acc: Account):
            self.account = acc
            self._fill_snaps(select)
            self.account_section.remove_all()
            self.account_section.append(f"Signed in as {acc.display_name or acc.email}", "win.noop")
            self.stack.set_visible_child_name("main")

        def err(e):
            if isinstance(e, NeedsLogin):
                self.cred_store.forget()
                self.client.creds = None
                self.login.reset()
                self.stack.set_visible_child_name("login")
                self.login._show_error(e.message)
            else:
                self.stack.set_visible_child_name("loading")
                page = self.stack.get_child_by_name("loading")
                page.set_title("Couldn't connect")
                page.set_description(e.message)
                retry = Gtk.Button(label="Try Again", halign=Gtk.Align.CENTER)
                retry.add_css_class("pill")
                retry.connect("clicked", lambda *_: (page.set_child(None), self._load_account(select)))
                page.set_child(retry)

        run_async(self.client.account, ok, err)

    def _fill_snaps(self, select: str | None):
        while (row := self.snap_list.get_row_at_index(0)) is not None:
            self.snap_list.remove(row)
        target = None
        for s in self.account.snaps:
            row = Adw.ActionRow(title=s.name, subtitle=("Private · " if s.private else "") + (s.status or ""))
            row.snap_name = s.name
            row.add_prefix(Gtk.Image(icon_name="package-x-generic-symbolic"))
            self.snap_list.append(row)
            if s.name == select:
                target = row
        if not self.account.snaps:
            row = Gtk.ListBoxRow(selectable=False, activatable=False)
            row.set_child(label("No snaps yet. Start with New Submission.", "dim-label",
                                xalign=0.5))
            row.snap_name = None
            self.snap_list.append(row)
        if target:
            self.snap_list.select_row(target)

    def _filter(self, row):
        q = self.search.get_text().strip().lower()
        name = getattr(row, "snap_name", None)
        return not q or (name is not None and q in name)

    def _selected(self, _lb, row):
        name = getattr(row, "snap_name", None) if row else None
        if not name:
            return
        self.show_snap(name)
        self.split.set_show_content(True)

    def show_snap(self, name: str, page: str = "releases"):
        if name not in self.views:
            vs = Adw.ViewStack()
            rel = ReleasesPage(self.client, name)
            lst = ListingPage(self.client, name, self.account.display_name if self.account else "")
            vs.add_titled(rel, "releases", "Releases").set_icon_name("emblem-shared-symbolic")
            vs.add_titled(lst, "listing", "Store Listing").set_icon_name("document-edit-symbolic")
            self.views[name] = vs
            self.content_stack.add_named(vs, name)
            self.pages[name] = (rel, lst)
            rel.load()
            lst.load()
        vs = self.views[name]
        vs.set_visible_child_name(page)
        self.switcher.set_stack(vs)
        self.content_stack.set_visible_child_name(name)
        self.content_page.set_title(name)
        self.current = name

    # ---------------------------------------------------------- AI assistants

    def set_ai_enabled(self, on: bool):
        if not on:
            self.ai.set_enabled(False)
            toast(self, "AI assistants can no longer use this app")
            return

        def do():
            self.ai.set_enabled(True)
            if self.ai.error:
                show_error(self, "Couldn't turn on AI access", self.ai.error)
            else:
                toast(self, "AI assistants can now use this app while it's open")

        if SETTINGS.get("ai_explained"):
            return do()
        SETTINGS.set("ai_explained", True)
        ask(self, "Allow AI assistants?",
            "An AI app you connect (such as Claude) will be able to read your snaps, check requirements and "
            "fill in listing drafts for you to review. It can publish a listing or release a version only "
            "after you say yes in your chat with it. It can't register names or upload. You can turn this "
            "off any time.", "Allow", do, extra=None)

    def open_ai_settings(self):
        AIAccessWindow(self, self.ai).present()

    def _ai_activity(self, _ai, tool, snap, is_error):
        if is_error or tool not in WRITE_TOOLS:
            return
        last = self.ai.log[-1][1] if self.ai.log else ""
        toast(self, f"AI assistant: {last[0].lower() + last[1:] if last else tool}")
        pages = self.pages.get(snap)
        if not pages:
            return
        rel, lst = pages
        if tool == "release_revision":
            rel.load()
        elif tool in ("publish_listing", "discard_listing_draft"):
            lst.load()

    def _open_store_page(self, *_):
        name = getattr(self, "current", None)
        if name:
            Gtk.UriLauncher.new(f"https://snapcraft.io/{name}").launch(self, None, None)

    # ---------------------------------------------------------- actions

    def new_submission(self):
        if not self.account:
            return
        owned = [s.name for s in self.account.snaps]

        def finished(name, open_listing):
            if not name:
                return
            if name in self.views:  # refresh pages for the updated snap
                self.content_stack.remove(self.views.pop(name))
            self._load_account(select=name)
            if open_listing:
                GLib.timeout_add(600, lambda: (self.show_snap(name, "listing"), False)[1])

        SubmitWizard(self, self.client, owned, finished).present()

    def _sign_out(self, *_):
        def do():
            self.cred_store.forget()
            self.client.creds = None
            self.account = None
            for v in self.views.values():
                self.content_stack.remove(v)
            self.views.clear()
            self.content_stack.set_visible_child_name("empty")
            self.login.reset()
            self.stack.set_visible_child_name("login")

        ask(self, "Sign out?", "The saved sign-in will be removed from this computer.", "Sign Out", do,
            destructive=True)

    def _export_creds(self, *_):
        if not self.client.creds:
            return
        text = self.client.creds.marshal()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(label("Treat this like a password. Anyone with it can publish as you.", "warning"))
        box.append(command_box('export SNAPCRAFT_STORE_CREDENTIALS="$(cat snap-store-credentials.txt)"'))

        def write(path):
            import os
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(text)
                toast(self, "Saved. Keep this file private.")
            except OSError as exc:
                show_error(self, "Couldn't save the file", exc.strerror or str(exc))

        save = Gtk.Button(label="Save to a File…", halign=Gtk.Align.START)
        save.add_css_class("flat")
        save.connect("clicked", lambda *_: save_file(self, "Save credentials", "snap-store-credentials.txt", write))
        box.append(save)
        ask(self, "Use this sign-in with snapcraft",
            "The snapcraft command-line tool and CI (such as GitHub Actions) can use the same sign-in "
            "through the SNAPCRAFT_STORE_CREDENTIALS variable.", "Copy",
            lambda: (copy_text(self, text), toast(self, "Copied. Keep it private.")), extra=box,
            cancel_label="Close")
