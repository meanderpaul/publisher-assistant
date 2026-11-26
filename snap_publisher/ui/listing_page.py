"""Store listing editor with a live preview of the store page."""

from __future__ import annotations

import json
import os
import shlex
import urllib.request

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .. import drafts
from .. import listing as L
from ..store import USER_AGENT, StoreClient
from .common import (ProgressWindow, ask, cache_dir, choose_file, command_box, copy_text, idle, label,
                     run_async, save_file, show_error, toast)

IMAGE_PATTERNS = ["*.png", "*.jpg", "*.jpeg", "*.gif"]
VISIBILITY = ["Public", "Unlisted (only people with the link)", "Private (only you and collaborators)"]


def _cached(url: str) -> str | None:
    """Download a store image to the cache (call from a thread)."""
    if not url:
        return None
    name = str(abs(hash(url))) + os.path.splitext(url.split("?")[0])[1][:5]
    path = cache_dir() / name
    if not path.exists():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as r:
                path.write_bytes(r.read())
        except Exception:
            return None
    return str(path)


class ListingPage(Gtk.Box):
    def __init__(self, client: StoreClient, name: str, publisher: str = ""):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.client = client
        self.name = name
        self.publisher = publisher
        self.listing = L.Listing()
        self.original: dict = {}
        self._loading = False
        self._preview_id = 0
        self.local_files: dict[str, str] = {}  # store url -> cached path

        self.status = Adw.StatusPage(icon_name="content-loading-symbolic", title="Loading the listing…",
                                     vexpand=True)
        self.append(self.status)

        self.draft_banner = Adw.Banner(revealed=False, button_label="Discard Draft")
        self.draft_banner.connect("button-clicked", self._draft_banner_clicked)
        self.append(self.draft_banner)
        self.draft_shown: str | None = None  # _updated stamp of the draft in the editor
        self._monitor = None

        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True, visible=False,
                               wide_handle=True, shrink_start_child=False, shrink_end_child=False)
        self.paned.set_position(560)
        self.append(self.paned)

        self.editor = Adw.PreferencesPage()
        self.paned.set_start_child(self.editor)
        self.preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        prev_scroll = Gtk.ScrolledWindow(child=self.preview, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         width_request=360)
        prev_scroll.add_css_class("view")
        prev_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        head = Gtk.Box(spacing=6, margin_start=12, margin_end=12, margin_top=8, margin_bottom=8)
        head.append(label("Preview", "heading", wrap=False))
        head.append(label("How your page will look in the store", "caption", "dim-label"))
        prev_wrap.append(head)
        prev_wrap.append(Gtk.Separator())
        prev_scroll.set_vexpand(True)
        prev_wrap.append(prev_scroll)
        self.paned.set_end_child(prev_wrap)

        # bottom bar
        self.banner = Adw.Banner(revealed=False)
        self.append(self.banner)
        bar = Gtk.Box(spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
        self.save_state = label("", "dim-label", wrap=False)
        bar.append(self.save_state)
        bar.append(Gtk.Box(hexpand=True))
        export = Gtk.Button(label="Export snapcraft.yaml…")
        export.connect("clicked", self._export_yaml)
        self.revert_btn = Gtk.Button(label="Undo Changes", sensitive=False)
        self.revert_btn.connect("clicked", self._revert)
        self.save_btn = Gtk.Button(label="Publish Listing", sensitive=False)
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", self._save)
        for b in (export, self.revert_btn, self.save_btn):
            bar.append(b)
        self.bar = bar
        bar.set_visible(False)
        self.append(Gtk.Separator())
        self.append(bar)

        self._build_editor()

    # ---------------------------------------------------------- editor

    def _build_editor(self):
        g = Adw.PreferencesGroup(title="Basics", description="The words people see first.")
        self.title_row = Adw.EntryRow(title="Title")
        self.title_row.add_suffix(_counter(self.title_row, L.TITLE_MAX))
        self.summary_row = Adw.EntryRow(title="Summary (one line)")
        self.summary_row.add_suffix(_counter(self.summary_row, L.SUMMARY_MAX))
        g.add(self.title_row)
        g.add(self.summary_row)
        self.editor.add(g)

        dg = Adw.PreferencesGroup(title="Description",
                                  description="What the app does and who it's for. Plain text; blank lines "
                                              "start new paragraphs, lines starting with * become bullets.")
        self.desc = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                                 left_margin=10, right_margin=10, accepts_tab=False)
        sw = Gtk.ScrolledWindow(child=self.desc, min_content_height=180, max_content_height=400,
                                propagate_natural_height=True)
        sw.add_css_class("card")
        self.desc_count = label("", "caption", "dim-label", xalign=1)
        dbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        dbox.append(sw)
        dbox.append(self.desc_count)
        dg.add(dbox)
        self.editor.add(dg)

        mg = Adw.PreferencesGroup(title="Images")
        self.icon_row = Adw.ActionRow(title="Icon", subtitle="Square PNG or SVG, 256×256 is best")
        self.icon_img = Gtk.Picture(width_request=48, height_request=48, can_shrink=True,
                                    content_fit=Gtk.ContentFit.CONTAIN)
        self.icon_row.add_prefix(self.icon_img)
        self.icon_row.add_suffix(self._media_buttons("icon"))
        self.banner_row = Adw.ActionRow(title="Banner", subtitle="Wide 3:1 image, e.g. 1440×480 (optional)")
        self.banner_img = Gtk.Picture(width_request=96, height_request=32, can_shrink=True,
                                      content_fit=Gtk.ContentFit.COVER)
        self.banner_row.add_prefix(self.banner_img)
        self.banner_row.add_suffix(self._media_buttons("banner"))
        mg.add(self.icon_row)
        mg.add(self.banner_row)
        self.editor.add(mg)

        self.shots_group = Adw.PreferencesGroup(title="Screenshots",
                                                description=f"Up to {L.SCREENSHOTS_MAX}. The first one is "
                                                            "shown biggest.")
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add screenshots", valign=Gtk.Align.CENTER)
        add.add_css_class("flat")
        add.connect("clicked", self._add_screenshot)
        self.shots_group.set_header_suffix(add)
        self.shot_rows: list[Gtk.Widget] = []
        self.editor.add(self.shots_group)

        cg = Adw.PreferencesGroup(title="Categories", description="Where people find your app when browsing.")
        cat_names = ["None"] + [lbl for _, lbl in L.CATEGORIES]
        self.cat1 = Adw.ComboRow(title="Main category", model=Gtk.StringList.new(cat_names))
        self.cat2 = Adw.ComboRow(title="Second category", model=Gtk.StringList.new(cat_names))
        cg.add(self.cat1)
        cg.add(self.cat2)
        self.editor.add(cg)

        lg = Adw.PreferencesGroup(title="Links")
        self.website_row = Adw.EntryRow(title="Website")
        self.contact_row = Adw.EntryRow(title="Contact (email or link)")
        lg.add(self.website_row)
        lg.add(self.contact_row)
        self.editor.add(lg)

        xg = Adw.PreferencesGroup(
            title="More links",
            description="The store reads these from snapcraft.yaml when you upload. They're kept as a draft "
                        "here and included when you use “Export snapcraft.yaml”.")
        self.source_row = Adw.EntryRow(title="Source code")
        self.issues_row = Adw.EntryRow(title="Report a problem")
        self.donate_row = Adw.EntryRow(title="Donations (e.g. Ko-fi)")
        for r in (self.source_row, self.issues_row, self.donate_row):
            xg.add(r)
        self.editor.add(xg)

        og = Adw.PreferencesGroup(title="Details")
        self.license_row = Adw.ComboRow(title="Licence", model=Gtk.StringList.new(["Not set"] + L.COMMON_LICENSES
                                                                                + ["Other…"]))
        self.license_other = Adw.EntryRow(title="Licence (SPDX, e.g. GPL-3.0-or-later OR MIT)", visible=False)
        self.keywords_row = Adw.EntryRow(title="Search keywords (comma separated)")
        self.visibility = Adw.ComboRow(title="Who can find it", model=Gtk.StringList.new(VISIBILITY))
        for r in (self.license_row, self.license_other, self.keywords_row, self.visibility):
            og.add(r)
        self.editor.add(og)
        cmd = Adw.PreferencesGroup()
        cmd.add(command_box(f"snapcraft upload-metadata {shlex.quote(self.name)}_<version>_<arch>.snap --force"))
        self.editor.add(cmd)

        for row in (self.title_row, self.summary_row, self.website_row, self.contact_row, self.source_row,
                    self.issues_row, self.donate_row, self.license_other, self.keywords_row):
            row.connect("changed", self._changed)
        self.desc.get_buffer().connect("changed", self._changed)
        for combo in (self.cat1, self.cat2, self.license_row, self.visibility):
            combo.connect("notify::selected", self._changed)

    def _media_buttons(self, kind: str) -> Gtk.Box:
        box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        pick = Gtk.Button(label="Choose…")
        pick.connect("clicked", lambda *_: choose_file(
            self, "Image", IMAGE_PATTERNS + (["*.svg"] if kind == "icon" else []), None,
            lambda p: self._set_media(kind, p)))
        rm = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove")
        rm.add_css_class("flat")
        rm.connect("clicked", lambda *_: self._set_media(kind, None))
        box.append(pick)
        box.append(rm)
        return box

    # ---------------------------------------------------------- load / fill

    def load(self):
        self.status.set_visible(True)
        self.paned.set_visible(False)
        self.bar.set_visible(False)

        def fetch():
            meta = self.client.get_metadata(self.name)
            media = self.client.get_media(self.name)
            for m in media:
                if m.get("url"):
                    p = _cached(m["url"])
                    if p:
                        self.local_files[m["url"]] = p
            return meta, media

        def ok(res):
            meta, media = res
            self.listing = L.Listing.from_store(meta, media)
            drafts.apply_links(self.name, self.listing)
            self.original = self._snapshot()
            draft = drafts.get_ai_draft(self.name)
            if draft:
                drafts.apply_draft(self.listing, draft)
            self._show_draft_banner(draft)
            self._fill()
            self._watch_drafts()
            self.status.set_visible(False)
            self.paned.set_visible(True)
            self.bar.set_visible(True)

        def err(e):
            self.status.set_icon_name("dialog-warning-symbolic")
            self.status.set_title("Couldn't load the listing")
            self.status.set_description(e.message)

        run_async(fetch, ok, err)

    # ---------------------------------------------------------- AI drafts

    def _show_draft_banner(self, draft: dict | None):
        if draft:
            who = draft.get("_author", "An AI assistant")
            when = draft.get("_updated", "")
            self.draft_banner.set_title(f"{who} filled in a draft{' on ' + when if when else ''}. "
                                        "Review the changes, then press Publish Listing.")
            self.draft_banner.set_button_label("Discard Draft")
            self.draft_banner.set_revealed(True)
            self.draft_shown = draft.get("_updated") or "?"
        else:
            self.draft_banner.set_revealed(False)
            self.draft_shown = None

    def _draft_banner_clicked(self, *_):
        if self.draft_banner.get_button_label() == "Load Draft":
            self.load()
            return
        ask(self, "Discard this draft?", "The suggested changes will be thrown away. Your live listing isn't "
            "affected.", "Discard", lambda: (drafts.clear_ai_draft(self.name), self.load()), destructive=True)

    def _watch_drafts(self):
        """Notice when the assistant writes a new draft while the page is open."""
        if self._monitor is not None:
            return
        try:
            f = Gio.File.new_for_path(str(drafts.drafts_dir() / f"{self.name}.json"))
            self._monitor = f.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self._monitor.connect("changed", self._drafts_changed)
        except GLib.Error:
            self._monitor = None

    def _drafts_changed(self, *_):
        draft = drafts.get_ai_draft(self.name)
        stamp = draft.get("_updated") if draft else None
        if draft and stamp != self.draft_shown:
            who = draft.get("_author", "An AI assistant")
            self.draft_banner.set_title(f"{who} has a new draft for this listing.")
            self.draft_banner.set_button_label("Load Draft")
            self.draft_banner.set_revealed(True)

    def _fill(self):
        self._loading = True
        lst = self.listing
        self.title_row.set_text(lst.title)
        self.summary_row.set_text(lst.summary)
        self.desc.get_buffer().set_text(lst.description)
        self.website_row.set_text(lst.website)
        self.contact_row.set_text(lst.contact)
        self.source_row.set_text(lst.source_code)
        self.issues_row.set_text(lst.issues)
        self.donate_row.set_text(lst.donation)
        self.keywords_row.set_text(", ".join(lst.keywords))
        keys = [k for k, _ in L.CATEGORIES]
        self.cat1.set_selected(keys.index(lst.primary_category) + 1 if lst.primary_category in keys else 0)
        self.cat2.set_selected(keys.index(lst.secondary_category) + 1 if lst.secondary_category in keys else 0)
        if not lst.license:
            self.license_row.set_selected(0)
        elif lst.license in L.COMMON_LICENSES:
            self.license_row.set_selected(L.COMMON_LICENSES.index(lst.license) + 1)
        else:
            self.license_row.set_selected(len(L.COMMON_LICENSES) + 1)
            self.license_other.set_text(lst.license)
        self.visibility.set_selected(2 if lst.private else 1 if lst.unlisted else 0)
        self._loading = False
        self._refresh_media()
        self._update()

    def _read(self):
        """Copy widget values into self.listing."""
        lst = self.listing
        lst.title = self.title_row.get_text()
        lst.summary = self.summary_row.get_text()
        buf = self.desc.get_buffer()
        lst.description = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        lst.website = self.website_row.get_text()
        lst.contact = self.contact_row.get_text()
        lst.source_code = self.source_row.get_text()
        lst.issues = self.issues_row.get_text()
        lst.donation = self.donate_row.get_text()
        lst.keywords = [k.strip() for k in self.keywords_row.get_text().split(",") if k.strip()]
        keys = [k for k, _ in L.CATEGORIES]
        lst.primary_category = keys[self.cat1.get_selected() - 1] if self.cat1.get_selected() > 0 else ""
        lst.secondary_category = keys[self.cat2.get_selected() - 1] if self.cat2.get_selected() > 0 else ""
        sel = self.license_row.get_selected()
        other = sel == len(L.COMMON_LICENSES) + 1
        self.license_other.set_visible(other)
        lst.license = (self.license_other.get_text().strip() if other
                       else L.COMMON_LICENSES[sel - 1] if sel > 0 else "")
        vis = self.visibility.get_selected()
        lst.private, lst.unlisted = vis == 2, vis == 1

    def _snapshot(self) -> dict:
        lst = self.listing
        return {"meta": lst.metadata_payload(),
                "media": [(m.type, m.path or m.hash) for m in lst.media_items()],
                "links": (lst.source_code, lst.issues, lst.donation)}

    def _changed(self, *_):
        if self._loading:
            return
        self._read()
        self._update()

    def _update(self):
        lst = self.listing
        n = len(lst.description)
        self.desc_count.set_text(f"{n}/{L.DESCRIPTION_MAX}")
        dirty = self._snapshot() != self.original
        problems = lst.problems()
        self.save_btn.set_sensitive(dirty and not problems)
        self.revert_btn.set_sensitive(dirty)
        if problems:
            self.banner.set_title(problems[0][1] + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""))
            self.banner.set_revealed(True)
        elif lst.suggestions():
            self.banner.set_title("Tip: " + lst.suggestions()[0])
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)
        self.save_state.set_text("Unsaved changes" if dirty else "Up to date with the store")
        if self._preview_id:
            GLib.source_remove(self._preview_id)
        self._preview_id = GLib.timeout_add(250, self._render_preview)

    # ---------------------------------------------------------- media

    def _media_path(self, m: L.Media | None) -> str | None:
        if not m:
            return None
        return m.path or (self.local_files.get(m.url) if m.url else None)

    def _set_media(self, kind: str, path: str | None):
        if path:
            warnings = L.check_image(kind, path)
            if warnings and not path.lower().endswith(".svg"):
                blocking = [w for w in warnings if not w.startswith("Tip")]
                if blocking:
                    ask(self, "This image may be refused", "\n".join(blocking) +
                        "\n\nThe store makes the final check when you publish.",
                        "Use It Anyway", lambda: self._set_media_now(kind, path))
                    return
        self._set_media_now(kind, path)

    def _set_media_now(self, kind, path):
        m = L.Media(type=kind, path=path, filename=os.path.basename(path)) if path else None
        if kind == "icon":
            self.listing.icon = m
        elif kind == "banner":
            self.listing.banner = m
        self._refresh_media()
        self._update()

    def _add_screenshot(self, *_):
        dlg = Gtk.FileDialog(title="Add screenshots", modal=True)
        flt = Gtk.FileFilter()
        flt.set_name("Images")
        for p in IMAGE_PATTERNS:
            flt.add_pattern(p)
        dlg.set_default_filter(flt)

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            for i in range(files.get_n_items()):
                f = files.get_item(i)
                if f.get_path() and len(self.listing.screenshots) < L.SCREENSHOTS_MAX:
                    self.listing.screenshots.append(L.Media("screenshot", path=f.get_path(),
                                                            filename=os.path.basename(f.get_path())))
            self._refresh_media()
            self._update()

        dlg.open_multiple(self.get_root(), None, done)

    def _move_shot(self, idx: int, delta: int):
        s = self.listing.screenshots
        j = idx + delta
        if 0 <= j < len(s):
            s[idx], s[j] = s[j], s[idx]
            self._refresh_media()
            self._update()

    def _remove_shot(self, idx: int):
        del self.listing.screenshots[idx]
        self._refresh_media()
        self._update()

    def _refresh_media(self):
        self.icon_img.set_filename(self._media_path(self.listing.icon))
        self.banner_img.set_filename(self._media_path(self.listing.banner))
        for r in self.shot_rows:
            self.shots_group.remove(r)
        self.shot_rows = []
        for i, m in enumerate(self.listing.screenshots):
            row = Adw.ActionRow(title=m.filename or f"Screenshot {i + 1}",
                                subtitle="New, not published yet" if m.is_new else "In the store")
            pic = Gtk.Picture(width_request=80, height_request=50, can_shrink=True,
                              content_fit=Gtk.ContentFit.COVER)
            pic.set_filename(self._media_path(m))
            row.add_prefix(pic)
            for icon, tip, cb in (("go-up-symbolic", "Move up", lambda *_, i=i: self._move_shot(i, -1)),
                                  ("go-down-symbolic", "Move down", lambda *_, i=i: self._move_shot(i, 1)),
                                  ("user-trash-symbolic", "Remove", lambda *_, i=i: self._remove_shot(i))):
                b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER)
                b.add_css_class("flat")
                b.connect("clicked", cb)
                row.add_suffix(b)
            self.shots_group.add(row)
            self.shot_rows.append(row)
        if not self.listing.screenshots:
            row = Adw.ActionRow(title="No screenshots yet", subtitle="Use + to add some")
            self.shots_group.add(row)
            self.shot_rows.append(row)

    # ---------------------------------------------------------- preview

    def _render_preview(self):
        self._preview_id = 0
        child = self.preview.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.preview.remove(child)
            child = nxt
        lst = self.listing
        banner = self._media_path(lst.banner)
        if banner:
            pic = Gtk.Picture(height_request=120, can_shrink=True, content_fit=Gtk.ContentFit.COVER)
            pic.set_filename(banner)
            self.preview.append(pic)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18,
                      margin_start=18, margin_end=18)
        head = Gtk.Box(spacing=12)
        icon_path = self._media_path(lst.icon)
        if icon_path:
            icon = Gtk.Picture(width_request=64, height_request=64, can_shrink=True,
                               content_fit=Gtk.ContentFit.CONTAIN)
            icon.set_filename(icon_path)
        else:
            icon = Gtk.Image(icon_name="application-x-executable-symbolic", pixel_size=64)
        head.append(icon)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        tbox.append(label(lst.title or self.name, "title-2"))
        pub = label(self.publisher or "you", "dim-label")
        tbox.append(pub)
        cats = [L.CATEGORY_LABELS.get(c, c) for c in (lst.primary_category, lst.secondary_category) if c]
        if cats:
            tbox.append(label(" · ".join(cats), "caption", "dim-label"))
        head.append(tbox)
        box.append(head)
        install = Gtk.Button(label="Install", halign=Gtk.Align.START, sensitive=False)
        install.add_css_class("suggested-action")
        install.add_css_class("pill")
        box.append(install)
        if lst.summary:
            box.append(label(lst.summary, "heading"))
        shots = [self._media_path(m) for m in lst.screenshots]
        shots = [s for s in shots if s]
        if shots:
            car = Adw.Carousel(spacing=12, allow_scroll_wheel=False)
            for s in shots:
                p = Gtk.Picture(height_request=200, hexpand=True, can_shrink=True,
                                content_fit=Gtk.ContentFit.CONTAIN)
                p.set_filename(s)
                car.append(p)
            box.append(car)
            if len(shots) > 1:
                box.append(Adw.CarouselIndicatorDots(carousel=car))
        for block in _paragraphs(lst.description):
            if isinstance(block, list):
                for item in block:
                    box.append(label("•  " + item))
            else:
                box.append(label(block))
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        details.append(label("Details", "heading"))
        for k, v in (("Licence", lst.license), ("Website", lst.website), ("Contact", lst.contact),
                     ("Source code", lst.source_code), ("Report a problem", lst.issues),
                     ("Donate", lst.donation)):
            if v:
                row = Gtk.Box(spacing=8)
                row.append(label(k, "dim-label", wrap=False))
                val = label(v)
                val.set_ellipsize(Pango.EllipsizeMode.END)
                row.append(val)
                details.append(row)
        box.append(Gtk.Separator())
        box.append(details)
        if lst.private or lst.unlisted:
            box.append(label("Only people you share the link with can see this page." if lst.unlisted
                             else "Private: hidden from everyone except you and collaborators.",
                             "caption", "warning"))
        self.preview.append(box)
        return False

    # ---------------------------------------------------------- actions

    def _revert(self, *_):
        self.load()

    def _export_yaml(self, *_):
        self._read()
        text = self.listing.to_snapcraft_yaml(self.name)
        view = Gtk.TextView(editable=False, monospace=True, top_margin=8, bottom_margin=8, left_margin=8,
                            right_margin=8)
        view.get_buffer().set_text(text)
        sw = Gtk.ScrolledWindow(child=view, min_content_height=260, min_content_width=420)
        sw.add_css_class("card")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(sw)
        save = Gtk.Button(label="Save to a File…", halign=Gtk.Align.START)
        save.add_css_class("flat")

        def write(path):
            try:
                with open(path, "w") as fh:
                    fh.write(text)
                toast(self, f"Saved {os.path.basename(path)}")
            except OSError as exc:
                show_error(self, "Couldn't save the file", exc.strerror or str(exc))

        save.connect("clicked", lambda *_: save_file(self, "Save listing", "listing-snapcraft.yaml", write))
        box.append(save)
        ask(self, "Listing for snapcraft.yaml",
            "Paste these lines at the top of your snapcraft.yaml so future uploads keep the same listing.",
            "Copy", lambda: (copy_text(self, text), toast(self, "Copied")), extra=box, cancel_label="Close")

    def _save(self, *_):
        self._read()
        lst = self.listing
        problems = lst.problems()
        if problems:
            return show_error(self, "Fix these first", "\n".join(f"• {m}" for _, m in problems), False)
        meta = lst.metadata_payload()
        media_changed = self._snapshot()["media"] != self.original.get("media")
        keep, new = [], []
        for m in lst.media_items():
            if m.is_new:
                new.append((m.type, m.path))
            elif m.hash:
                keep.append({"type": m.type, "hash": m.hash, "filename": m.filename, "url": m.url})
        visibility_change = (lst.private != self.original["meta"].get("private")
                             or lst.unlisted != self.original["meta"].get("unlisted"))

        def do():
            win = ProgressWindow(self, "Publishing listing")
            win.present()

            def work():
                idle(win.progress, -1, "Saving the text…")
                self.client.set_metadata(self.name, meta)
                if media_changed:
                    self.client.set_media(self.name, keep, new,
                                          lambda f, m: idle(win.progress, f, f"Uploading images {int(f * 100)}%"))
                return True

            def ok(_):
                drafts.save_links(self.name, lst)
                drafts.clear_ai_draft(self.name)
                win.finish("Your listing is live in the store. App Center may take a little while to show it.")
                self.load()

            def err(e):
                win.finish(e.message + "\n\nYour edits are still here, so you can try again.", ok=False)

            run_async(work, ok, err)

        if visibility_change and not lst.private and not lst.unlisted:
            ask(self, "Make this snap public?", "Anyone will be able to find and install it.",
                "Make Public", do)
        else:
            do()


def _counter(row: Adw.EntryRow, limit: int) -> Gtk.Label:
    from .common import count_suffix
    return count_suffix(row, limit)


def _paragraphs(text: str):
    blocks = []
    for para in text.strip().split("\n\n"):
        lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if not lines:
            continue
        if all(ln.startswith(("* ", "- ")) for ln in lines):
            blocks.append([ln[2:] for ln in lines])
        else:
            blocks.append(" ".join(lines))
    return blocks
