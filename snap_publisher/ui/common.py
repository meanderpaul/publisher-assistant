"""Shared UI helpers: background jobs, dialogs, progress window, settings."""

from __future__ import annotations

import json
import os
import threading
import traceback
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, GObject, Gtk  # noqa: E402

from ..store import StoreError  # noqa: E402

# ------------------------------------------------------------ settings

_SETTINGS_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")) / "snap-publisher" / "settings.json"


class Settings(GObject.Object):
    """Tiny JSON-backed settings with a change signal."""

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self):
        super().__init__()
        try:
            self._data = json.loads(_SETTINGS_PATH.read_text())
        except (OSError, ValueError):
            self._data = {}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value
        try:
            _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            _SETTINGS_PATH.write_text(json.dumps(self._data, indent=2))
        except OSError:
            pass
        self.emit("changed", key)


SETTINGS = Settings()


def drafts_dir() -> Path:
    from ..drafts import drafts_dir as _d
    return _d()


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    p = Path(base) / "snap-publisher"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ------------------------------------------------------------ jobs

def run_async(fn: Callable, on_ok: Callable | None = None, on_err: Callable | None = None) -> None:
    """Run fn() in a thread; deliver the result or a StoreError on the main loop."""

    def deliver(callback, value):
        # Bind the value now. Python deletes "except ... as exc" names when the
        # block ends, so a lambda that refers to exc later would crash and the
        # UI would never hear about the error (stuck spinner).
        def run():
            if callback:
                try:
                    callback(value)
                except Exception:
                    traceback.print_exc()
            return False
        GLib.idle_add(run)

    def worker():
        try:
            result = fn()
        except StoreError as exc:
            deliver(on_err, exc)
        except Exception as exc:  # unexpected: keep the app alive, show a plain message
            traceback.print_exc()
            deliver(on_err, StoreError(f"Something went wrong: {exc}"))
        else:
            deliver(on_ok, result)

    threading.Thread(target=worker, daemon=True).start()


def idle(fn: Callable, *args) -> None:
    GLib.idle_add(lambda: (fn(*args), False)[1])


# ------------------------------------------------------------ widgets

def label(text: str = "", *classes: str, wrap: bool = True, xalign: float = 0, selectable: bool = False) -> Gtk.Label:
    lbl = Gtk.Label(label=text, xalign=xalign, wrap=wrap, selectable=selectable)
    for c in classes:
        lbl.add_css_class(c)
    return lbl


def command_box(text: str) -> Gtk.Widget:
    """'Terminal equivalent' line, shown only when Show Terminal Commands is on."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.append(label("Terminal equivalent", "caption", "dim-label"))
    row = Gtk.Box(spacing=6)
    cmd = label(text, "monospace", selectable=True)
    cmd.set_hexpand(True)
    copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy command", valign=Gtk.Align.CENTER)
    copy.add_css_class("flat")
    copy.connect("clicked", lambda *_: copy_text(copy, text))
    row.append(cmd)
    row.append(copy)
    box.append(row)
    box.set_visible(bool(SETTINGS.get("show_commands", False)))
    SETTINGS.connect("changed", lambda s, k: box.set_visible(bool(s.get("show_commands", False))))
    return box


def copy_text(widget: Gtk.Widget, text: str) -> None:
    clip = widget.get_clipboard()
    clip.set_content(Gdk.ContentProvider.new_for_value(GObject.Value(str, text)))


def toast(widget: Gtk.Widget, text: str) -> None:
    w = widget.get_root()
    overlay = getattr(w, "toasts", None)
    if overlay is not None:
        overlay.add_toast(Adw.Toast.new(text))


def ask(parent: Gtk.Widget, heading: str, body: str, ok_label: str, on_ok: Callable[[], None],
        destructive: bool = False, extra: Gtk.Widget | None = None, cancel_label: str = "Cancel") -> None:
    """Confirm dialog: AlertDialog (libadwaita 1.5+) with MessageDialog fallback."""
    appearance = Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED

    def on_response(_dlg, response):
        if response == "ok":
            on_ok()

    root = parent.get_root() if parent else None
    if hasattr(Adw, "AlertDialog"):
        dlg = Adw.AlertDialog.new(heading, body)
    else:
        dlg = Adw.MessageDialog.new(root, heading, body)
    dlg.add_response("cancel", cancel_label)
    if ok_label:
        dlg.add_response("ok", ok_label)
        dlg.set_response_appearance("ok", appearance)
        dlg.set_default_response("ok")
    dlg.set_close_response("cancel")
    if extra is not None:
        dlg.set_extra_child(extra)
    dlg.connect("response", on_response)
    if hasattr(Adw, "AlertDialog") and isinstance(dlg, Adw.AlertDialog):
        dlg.present(root)
    else:
        dlg.present()


def show_error(parent: Gtk.Widget, heading: str, err: Exception | str, nothing_changed: bool = True) -> None:
    msg = getattr(err, "message", None) or str(err)
    if nothing_changed and "Nothing was changed" not in msg:
        msg += "\n\nNothing was changed."
    ask(parent, heading, msg, "", lambda: None, cancel_label="OK")


class ProgressWindow(Adw.Window):
    """Real progress with a plain status line and a 'Show details' log."""

    def __init__(self, parent: Gtk.Widget, title: str, command: str | None = None,
                 on_cancel: Callable[[], None] | None = None):
        super().__init__(title=title, modal=True, default_width=520, resizable=False)
        root = parent.get_root()
        if root:
            self.set_transient_for(root)
        self._pulse_id = 0
        self.on_cancel = on_cancel

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar(show_end_title_buttons=False)
        tv.add_top_bar(hb)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=18, margin_bottom=18, margin_start=18, margin_end=18)
        self.status = label("Starting…", "heading")
        self.bar = Gtk.ProgressBar(show_text=False)
        box.append(self.status)
        box.append(self.bar)
        if command:
            box.append(command_box(command))
        self.buffer = Gtk.TextBuffer()
        view = Gtk.TextView(buffer=self.buffer, editable=False, monospace=True, cursor_visible=False,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR)
        sw = Gtk.ScrolledWindow(min_content_height=180, child=view)
        self._view = view
        exp = Gtk.Expander(label="Show details", child=sw)
        box.append(exp)
        btns = Gtk.Box(halign=Gtk.Align.END, spacing=6)
        self.cancel_btn = Gtk.Button(label="Cancel")
        self.cancel_btn.connect("clicked", self._cancel)
        self.cancel_btn.set_visible(on_cancel is not None)
        self.close_btn = Gtk.Button(label="Close", visible=False)
        self.close_btn.add_css_class("suggested-action")
        self.close_btn.connect("clicked", lambda *_: self.close())
        btns.append(self.cancel_btn)
        btns.append(self.close_btn)
        box.append(btns)
        tv.set_content(box)
        self.set_content(tv)

    def _cancel(self, *_):
        if self.on_cancel:
            self.on_cancel()
        self.cancel_btn.set_sensitive(False)
        self.status.set_text("Cancelling…")

    def progress(self, fraction: float, message: str | None = None) -> None:
        """fraction < 0 means 'busy, no percentage'."""
        if message:
            self.status.set_text(message)
        if fraction is None or fraction < 0:
            if not self._pulse_id:
                self._pulse_id = GLib.timeout_add(120, self._pulse)
        else:
            self._stop_pulse()
            self.bar.set_fraction(max(0.0, min(1.0, fraction)))
            if message is None:
                self.status.set_text(f"{int(fraction * 100)}%")

    def _pulse(self):
        self.bar.pulse()
        return True

    def _stop_pulse(self):
        if self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = 0

    def log(self, line: str) -> None:
        end = self.buffer.get_end_iter()
        self.buffer.insert(end, line + "\n")
        self._view.scroll_to_iter(self.buffer.get_end_iter(), 0, False, 0, 1)

    def finish(self, message: str, ok: bool = True) -> None:
        self._stop_pulse()
        self.bar.set_fraction(1.0 if ok else self.bar.get_fraction())
        self.status.set_text(message)
        self.status.set_wrap(True)
        self.cancel_btn.set_visible(False)
        self.close_btn.set_visible(True)
        if not ok:
            self.status.add_css_class("error")


def choose_file(parent: Gtk.Widget, title: str, patterns: list[str], mime: list[str] | None,
                on_chosen: Callable[[str], None], folder: bool = False) -> None:
    dlg = Gtk.FileDialog(title=title, modal=True)
    if not folder and patterns:
        flt = Gtk.FileFilter()
        flt.set_name(title)
        for p in patterns:
            flt.add_pattern(p)
        for m in mime or []:
            flt.add_mime_type(m)
        dlg.set_default_filter(flt)

    def done(d, res):
        try:
            f = d.select_folder_finish(res) if folder else d.open_finish(res)
        except GLib.Error:
            return  # cancelled
        if f and f.get_path():
            on_chosen(f.get_path())

    root = parent.get_root()
    if folder:
        dlg.select_folder(root, None, done)
    else:
        dlg.open(root, None, done)


def save_file(parent: Gtk.Widget, title: str, name: str, on_chosen: Callable[[str], None]) -> None:
    dlg = Gtk.FileDialog(title=title, modal=True, initial_name=name)

    def done(d, res):
        try:
            f = d.save_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            on_chosen(f.get_path())

    dlg.save(parent.get_root(), None, done)


def count_suffix(entry: Gtk.Editable, limit: int) -> Gtk.Label:
    lbl = label("", "caption", "dim-label", wrap=False)
    lbl.set_valign(Gtk.Align.CENTER)

    def update(*_):
        n = len(entry.get_text())
        lbl.set_text(f"{n}/{limit}")
        if n > limit:
            lbl.add_css_class("error")
        else:
            lbl.remove_css_class("error")

    entry.connect("changed", update)
    update()
    return lbl


RISK_LABELS = {
    "stable": ("Stable", "Everyone. Use this for finished releases."),
    "candidate": ("Candidate", "Final testing before stable."),
    "beta": ("Beta", "Testers who opted in."),
    "edge": ("Edge", "Latest builds. Good for a first upload."),
}
