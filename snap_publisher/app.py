"""Application entry point."""

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk  # noqa: E402

from . import APP_ID, __version__  # noqa: E402


class SnapPublisherApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._about)
        self.add_action(about)
        quit_ = Gio.SimpleAction.new("quit", None)
        quit_.connect("activate", lambda *_: self.quit())
        self.add_action(quit_)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("win.new-submission", ["<Control>n"])

    def do_activate(self):
        if not self.window:
            from .ui.window import MainWindow
            self.window = MainWindow(self)
        self.window.present()

    def _about(self, *_):
        win = Adw.AboutWindow(
            transient_for=self.window, application_name="Publisher Assistant", application_icon=APP_ID,
            developer_name="Meanderpaul", version=__version__,
            website="https://github.com/meanderpaul/publisher-assistant",
            issue_url="https://github.com/meanderpaul/publisher-assistant/issues",
            license_type=Gtk.License.GPL_3_0,
            comments="Publish apps to the Snap Store without the terminal: sign in, upload, release and "
                     "build your store listing.\n\nNot affiliated with Canonical. Snap and Snapcraft are "
                     "trademarks of Canonical Ltd.")
        win.present()


def main() -> int:
    return SnapPublisherApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
