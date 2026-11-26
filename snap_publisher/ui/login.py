"""Sign-in page: Ubuntu One email + password (+ 2-step code), or exported credentials."""

from __future__ import annotations

from typing import Callable

from gi.repository import Adw, Gtk

from ..creds import Credentials, CredentialsError
from ..store import StoreClient, StoreError, TwoFactorRequired
from .common import ask, choose_file, command_box, label, run_async


class LoginPage(Gtk.Box):
    def __init__(self, client: StoreClient, on_signed_in: Callable[[Credentials, bool], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.client = client
        self.on_signed_in = on_signed_in

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        hb.set_title_widget(Adw.WindowTitle(title="Publisher Assistant"))
        tv.add_top_bar(hb)
        tv.set_vexpand(True)
        self.append(tv)

        clamp = Adw.Clamp(maximum_size=440, margin_top=24, margin_bottom=24, margin_start=12, margin_end=12)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        clamp.set_child(box)
        scroller = Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        tv.set_content(scroller)

        icon = Gtk.Image(icon_name="io.github.meanderpaul.SnapPublisher", pixel_size=96)
        box.append(icon)
        box.append(label("Sign in to the Snap Store", "title-1", xalign=0.5))
        box.append(label("Use your Ubuntu One account, the same one you use on snapcraft.io.",
                         "dim-label", xalign=0.5))

        group = Adw.PreferencesGroup()
        self.email = Adw.EntryRow(title="Email")
        self.email.set_input_purpose(Gtk.InputPurpose.EMAIL)
        self.password = Adw.PasswordEntryRow(title="Password")
        self.otp = Adw.EntryRow(title="2-step verification code", visible=False)
        self.otp.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self.remember = Adw.SwitchRow(title="Stay signed in",
                                      subtitle="Saved in your system keyring, not in a plain file",
                                      active=True)
        for row in (self.email, self.password, self.otp, self.remember):
            group.add(row)
        for row in (self.email, self.password, self.otp):
            row.connect("entry-activated", self._submit)
        box.append(group)

        self.error = label("", "error")
        self.error.set_visible(False)
        box.append(self.error)

        self.button = Gtk.Button(label="Sign In", halign=Gtk.Align.CENTER)
        self.button.add_css_class("suggested-action")
        self.button.add_css_class("pill")
        self.button.connect("clicked", self._submit)
        self.spinner = Gtk.Spinner(visible=False)
        btn_box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        btn_box.append(self.button)
        btn_box.append(self.spinner)
        box.append(btn_box)

        box.append(label("Your password goes straight to Ubuntu One (login.ubuntu.com) and is never saved. "
                         "The app keeps only the sign-in token the store gives back.",
                         "caption", "dim-label", xalign=0.5))

        links = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, homogeneous=False)
        create = Gtk.LinkButton(uri="https://login.ubuntu.com/+login", label="Create an account")
        exported = Gtk.Button(label="Use exported credentials…")
        exported.add_css_class("flat")
        exported.connect("clicked", self._use_exported)
        links.append(create)
        links.append(exported)
        box.append(links)
        box.append(command_box("snapcraft login"))

    # --------------------------------------------------------------

    def reset(self):
        self.password.set_text("")
        self.otp.set_text("")
        self.otp.set_visible(False)
        self._busy(False)
        self.error.set_visible(False)

    def _busy(self, busy: bool):
        self.button.set_sensitive(not busy)
        self.spinner.set_visible(busy)
        self.spinner.set_spinning(busy)
        for row in (self.email, self.password, self.otp):
            row.set_sensitive(not busy)

    def _show_error(self, text: str):
        self.error.set_text(text)
        self.error.set_visible(True)

    def _submit(self, *_):
        email, pw = self.email.get_text().strip(), self.password.get_text()
        otp = self.otp.get_text().strip() if self.otp.get_visible() else None
        if not email or "@" not in email:
            return self._show_error("Enter the email address of your Ubuntu One account.")
        if not pw:
            return self._show_error("Enter your password.")
        self.error.set_visible(False)
        self._busy(True)

        def ok(creds):
            self.password.set_text("")
            self._busy(False)
            self.on_signed_in(creds, self.remember.get_active())

        def err(e: StoreError):
            self._busy(False)
            if isinstance(e, TwoFactorRequired):
                self.otp.set_visible(True)
                self.otp.grab_focus()
                self._show_error("This account uses 2-step verification. " + e.message)
            else:
                self._show_error(e.message)

        run_async(lambda: self.client.login(email, pw, otp or None), ok, err)

    def _use_exported(self, *_):
        entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.CHAR, monospace=True, top_margin=6, bottom_margin=6,
                             left_margin=6, right_margin=6)
        sw = Gtk.ScrolledWindow(child=entry, min_content_height=100, min_content_width=360)
        sw.add_css_class("card")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(sw)
        pick = Gtk.Button(label="Open a credentials file…", halign=Gtk.Align.START)
        pick.add_css_class("flat")

        def load_file(path):
            try:
                with open(path) as fh:
                    entry.get_buffer().set_text(fh.read().strip())
            except OSError as exc:
                self._show_error(f"Couldn't open that file: {exc.strerror}")

        pick.connect("clicked", lambda *_: choose_file(self, "Credentials file", ["*"], None, load_file))
        box.append(pick)
        box.append(command_box("snapcraft export-login credentials.txt"))

        def use():
            buf = entry.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            try:
                creds = Credentials.unmarshal(text)
            except CredentialsError as exc:
                return self._show_error(str(exc))
            self.client.creds = creds
            self._busy(True)

            def ok(_acc):
                self._busy(False)
                self.on_signed_in(creds, self.remember.get_active())

            def err(e):
                self._busy(False)
                self.client.creds = None
                self._show_error("Those credentials didn't work: " + e.message)

            run_async(self.client.account, ok, err)

        ask(self, "Use exported credentials",
            "Paste the contents of a file made with “snapcraft export-login”, or open the file. "
            "Useful for accounts that can't sign in with a password here.",
            "Sign In", use, extra=box)
