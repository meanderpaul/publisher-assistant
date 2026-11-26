"""A stand-in for PyGObject so UI logic can run without a display.

Every GTK/Adw class becomes a permissive object that remembers set_x()
values, returns them from get_x(), records signal handlers and lets tests
emit signals. It checks wiring and logic, not real GTK API compatibility.
"""

import sys
import types

DEFAULTS = {"text": "", "active": False, "selected": 0, "visible": True, "value": 100.0,
            "sensitive": True, "fraction": 0.0}


class MagicMeta(type):
    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        sub = MagicMeta(name, (Magic,), {})
        setattr(cls, name, sub)
        return sub


class Buffer:
    def __init__(self):
        self.text = ""
        self.handlers = []

    def set_text(self, t, *_):
        self.text = t
        for h in self.handlers:
            h(self)

    def get_text(self, *_):
        return self.text

    def get_start_iter(self):
        return 0

    def get_end_iter(self):
        return len(self.text)

    def get_bounds(self):
        return 0, len(self.text)

    def insert(self, _it, t):
        self.text += t

    def connect(self, sig, fn, *a):
        if sig == "changed":
            self.handlers.append(fn)


class Magic(metaclass=MagicMeta):
    _all = []

    def __init__(self, *args, **kw):
        self._p = dict(kw)
        self._h = {}
        self._children = []
        if "buffer" not in kw:
            self._p["buffer"] = Buffer()
        Magic._all.append(self)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name.startswith("set_"):
            key = name[4:]

            def setter(*a):
                self._p[key] = a[0] if len(a) == 1 else a
                if key == "text":
                    self.emit("changed")
                if key in ("selected", "active"):
                    self.emit("notify::" + key, None)
            return setter
        if name.startswith("get_"):
            key = name[4:]
            return lambda *a: self._p.get(key, DEFAULTS.get(key))
        if name in ("append", "add", "add_row", "pack_start", "pack_end", "add_prefix", "add_suffix",
                    "add_named", "add_top_bar", "add_bottom_bar", "push", "add_titled"):
            return lambda *a: (self._children.extend(x for x in a if isinstance(x, Magic)), Magic())[1]
        return lambda *a, **k: Magic()

    def connect(self, sig, fn, *extra):
        self._h.setdefault(sig, []).append((fn, extra))
        return len(self._h)

    def emit(self, sig, *args):
        for fn, extra in self._h.get(sig, []):
            fn(self, *args, *extra)

    def get_root(self):
        return ROOT

    def get_clipboard(self):
        return Magic()

    def get_first_child(self):
        return None

    def get_row_at_index(self, i):
        return None

    def get_selected_item(self):
        return None

    def get_n_items(self):
        return 0

    def __bool__(self):
        return True


class _GObjectBase:
    def __init__(self, *a, **k):
        self._h = {}

    def connect(self, sig, fn, *extra):
        self._h.setdefault(sig, []).append((fn, extra))

    def emit(self, sig, *args):
        for fn, extra in self._h.get(sig, []):
            fn(self, *args, *extra)


class Root(Magic):
    def __init__(self):
        super().__init__()
        self.toasts = Magic()


ROOT = None


def install():
    global ROOT
    gi = types.ModuleType("gi")
    gi.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")

    def module(name):
        m = types.ModuleType(name)
        base = MagicMeta(name, (Magic,), {})

        def ga(attr):
            if attr.startswith("__"):
                raise AttributeError(attr)
            return getattr(base, attr)
        m.__getattr__ = ga
        return m

    for n in ("Gtk", "Adw", "Gio", "Gdk", "Pango"):
        setattr(repo, n, module(n))
    glib = module("GLib")
    glib.Error = type("GLibError", (Exception,), {})
    glib.idle_add = lambda fn, *a: fn(*a)
    glib.timeout_add = lambda ms, fn, *a: (fn(*a), 0)[1]
    glib.source_remove = lambda *a: None
    glib.Variant = Magic
    repo.GLib = glib
    gobj = module("GObject")
    gobj.Object = _GObjectBase
    gobj.Value = lambda *a: a
    gobj.SignalFlags = Magic
    repo.GObject = gobj

    def repo_getattr(name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise ImportError(name)  # e.g. Secret: no keyring in tests

    repo.__getattr__ = repo_getattr
    gi.repository = repo
    sys.modules["gi"] = gi
    sys.modules["gi.repository"] = repo
    ROOT = Root()
    return ROOT
