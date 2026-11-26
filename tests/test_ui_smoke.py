"""Drive the real UI code (with stub GTK) against the fake store."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests import stub_gi  # noqa: E402

stub_gi.install()

from snap_publisher import listing as L, store  # noqa: E402
from snap_publisher.creds import CredentialStore  # noqa: E402
from snap_publisher.ui import common  # noqa: E402
from tests import fakestore  # noqa: E402
from tests.test_backend import png  # noqa: E402


UI_MODULES = ("common", "login", "releases", "listing_page", "submit", "window", "ai_access")


def sync_run(fn, on_ok=None, on_err=None):
    """Run 'background' jobs inline so the test is deterministic."""
    try:
        res = fn()
    except store.StoreError as exc:
        if on_err:
            on_err(exc)
    else:
        if on_ok:
            on_ok(res)


class UISmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_CONFIG_HOME"] = self.tmp.name
        os.environ["XDG_CACHE_HOME"] = self.tmp.name
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.server, self.state, self.ep = fakestore.start()
        for mod in UI_MODULES:
            __import__(f"snap_publisher.ui.{mod}")
            m = sys.modules[f"snap_publisher.ui.{mod}"]
            if hasattr(m, "run_async"):
                m.run_async = sync_run
        self._orig_ep = store.PRODUCTION.copy()
        store.PRODUCTION.update(self.ep)
        self.errors = []
        self._orig_show_error = common.show_error

    def tearDown(self):
        store.PRODUCTION.update(self._orig_ep)
        self.server.shutdown()
        self.tmp.cleanup()

    def test_full_flow(self):
        from snap_publisher.ui import window as W
        W.CredentialStore = lambda: CredentialStore(use_keyring=False)
        win = W.MainWindow(app=None)
        # starts at sign in (no saved credentials)
        self.assertEqual(win.stack._p.get("visible_child_name"), "login")
        win.login.email.set_text("me@example.com")
        win.login.password.set_text("wrong")
        win.login._submit()
        self.assertIn("email or password", win.login.error.get_text())
        # 2-step flow
        self.state.require_otp = True
        win.login.password.set_text("pw")
        win.login._submit()
        self.assertTrue(win.login.otp.get_visible())
        win.login.otp.set_text("123456")
        win.login._submit()
        self.assertEqual(win.stack._p.get("visible_child_name"), "main")
        self.assertEqual(win.account.username, "meanderpaul")
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "snap-publisher", "credentials")))

        # an assistant left a draft before the page opens
        from snap_publisher import drafts
        drafts.set_ai_draft("hello-meander", {"title": "Hello From Claude"})

        # open a snap: releases + listing load
        win.show_snap("hello-meander")
        vs = win.views["hello-meander"]
        rel = [c for c in vs._children if c.__class__.__name__ == "ReleasesPage"][0]
        lst = [c for c in vs._children if c.__class__.__name__ == "ListingPage"][0]
        self.assertIsNotNone(rel.cmap)
        self.assertEqual(rel.arch, "amd64")

        # release edge revision to beta (no confirm needed), and stable (confirm)
        confirmed = []
        orig_ask = common.ask

        def auto_ask(parent, heading, body, ok_label, on_ok, **kw):
            confirmed.append(heading)
            if ok_label:
                on_ok()

        for mod in ("releases", "listing_page", "window", "submit", "login"):
            m = sys.modules[f"snap_publisher.ui.{mod}"]
            if hasattr(m, "ask"):
                m.ask = auto_ask
        rel._release(6, "1.1", ["beta"])
        self.assertEqual(self.state.released[-1]["channels"], ["latest/beta"])
        rel._release(6, "1.1", ["latest/stable"], 30)
        self.assertIn("Release to everyone?", confirmed)
        self.assertEqual(self.state.released[-1]["progressive"]["percentage"], 30.0)
        rel._close("latest/beta")

        # listing: loaded from store with the AI draft applied for review
        self.assertEqual(lst.listing.title, "Hello From Claude")
        self.assertTrue(lst.draft_banner.get_revealed())
        self.assertEqual(self.state.metadata["ID1"]["title"], "Hello")  # not published yet
        self.assertEqual(lst.cat1.get_selected(), [k for k, _ in L.CATEGORIES].index("utilities") + 1)
        lst.summary_row.set_text("x" * 100)
        self.assertFalse(lst.save_btn.get_sensitive())  # too long
        lst.summary_row.set_text("Says hello, nicely")
        lst.desc.get_buffer().set_text("A demo app.\n\n* fast\n* friendly")
        lst.source_row.set_text("https://github.com/meanderpaul/hello")
        shot = os.path.join(self.tmp.name, "s.png")
        png(shot, 800, 600)
        lst.listing.screenshots.append(L.Media("screenshot", path=shot, filename="s.png"))
        lst._update()
        self.assertTrue(lst.save_btn.get_sensitive())
        lst._save()
        self.assertEqual(self.state.metadata["ID1"]["summary"], "Says hello, nicely")
        self.assertEqual(self.state.metadata["ID1"]["title"], "Hello From Claude")
        self.assertIsNone(drafts.get_ai_draft("hello-meander"))
        self.assertEqual([m["type"] for m in self.state.media["ID1"]], ["icon", "screenshot"])
        yaml = lst.listing.to_snapcraft_yaml("hello-meander")
        self.assertIn("source-code", yaml)
        lst._export_yaml()

        # new submission wizard with a .snap file for a new name
        from snap_publisher.ui import submit as S
        p = os.path.join(self.tmp.name, "brand-new_0.1_amd64.snap")
        open(p, "wb").write(b"z" * 2048)
        wiz = S.SubmitWizard(win, win.client, [s.name for s in win.account.snaps], lambda n, o: None)
        wiz._picked_file(p)
        self.assertEqual(wiz.name, "brand-new")
        dry = [r for r in self.state.requests if "dry_run" in r[1]]
        self.assertTrue(dry)
        page = wiz._release_page()
        self.assertIsNotNone(page)
        self.state.polls = 0
        wiz._upload(["latest/edge"])
        self.assertEqual(wiz.revision, 7)

        # AI access: off by default, switch on (first time asks), activity is logged, switch off
        from snap_publisher import mcp_server
        self.assertFalse(win.ai.enabled)
        win.set_ai_enabled(True)
        self.assertTrue(win.ai.enabled)
        self.assertTrue(mcp_server.socket_path().exists())
        self.assertIn("Allow AI assistants?", confirmed)
        res = win.ai.server.call_tool("save_listing_draft", {"snap": "hello-meander", "title": "Via AI"})
        self.assertFalse(res["isError"])
        self.assertIn("Saved a listing draft for hello-meander", win.ai.log[-1][1])
        win.open_ai_settings()
        win.set_ai_enabled(False)
        self.assertFalse(win.ai.enabled)
        self.assertFalse(mcp_server.socket_path().exists())
        self.assertFalse(common.SETTINGS.get("ai_enabled"))

        # export credentials and sign out
        win._export_creds()
        win._sign_out()
        self.assertEqual(win.stack._p.get("visible_child_name"), "login")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "snap-publisher", "credentials")))
        common.ask = orig_ask


class RunAsyncTests(unittest.TestCase):
    """Uses the real background thread + idle hand-off (not sync_run)."""

    def _run(self, fn):
        import importlib
        import queue
        import threading
        real = importlib.reload(common)  # fresh copy of the real run_async
        q = queue.Queue()
        glib = sys.modules["gi.repository"].GLib
        old_idle = glib.idle_add
        glib.idle_add = lambda cb, *a: q.put((cb, a))  # queue like a main loop would
        got = {}
        done = threading.Event()
        try:
            real.run_async(fn, lambda r: (got.update(ok=r), done.set()),
                           lambda e: (got.update(err=e), done.set()))
            cb, a = q.get(timeout=5)  # wait for the worker thread
            cb(*a)  # run on the "main loop" after the worker's except block ended
        finally:
            glib.idle_add = old_idle
        self.assertTrue(done.is_set(), "callback never ran: the UI would be stuck")
        return got

    def test_error_reaches_ui(self):
        def bad():
            raise store.StoreError("That email or password isn't right.")
        got = self._run(bad)
        self.assertEqual(got["err"].message, "That email or password isn't right.")

    def test_two_factor_reaches_ui(self):
        def needs_code():
            raise store.TwoFactorRequired("Enter the 6-digit code.")
        self.assertIsInstance(self._run(needs_code)["err"], store.TwoFactorRequired)

    def test_unexpected_error_reaches_ui(self):
        got = self._run(lambda: 1 / 0)
        self.assertIn("Something went wrong", got["err"].message)

    def test_success_reaches_ui(self):
        self.assertEqual(self._run(lambda: 42)["ok"], 42)


if __name__ == "__main__":
    unittest.main()
