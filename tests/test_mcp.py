import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

from snap_publisher import drafts, mcp_server, store  # noqa: E402
from snap_publisher.creds import CredentialStore  # noqa: E402
from tests import fakestore  # noqa: E402
from tests.test_backend import png  # noqa: E402


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_CONFIG_HOME"] = self.tmp.name
        self.server, self.state, ep = fakestore.start()
        client = store.StoreClient(endpoints=ep, timeout=10)
        client.login("me@example.com", "pw")
        cs = CredentialStore(use_keyring=False)
        cs.save(client.creds)
        self.mcp = mcp_server.Server(client=client, cred_store=cs)

    def tearDown(self):
        self.server.shutdown()
        self.tmp.cleanup()

    def call(self, _tool, **args):
        res = self.mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": _tool, "arguments": args}})["result"]
        return json.loads(res["content"][0]["text"]), res["isError"]

    def test_tools_listed_with_safety_annotations(self):
        res = self.mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]
        tools = {t["name"]: t for t in res["tools"]}
        self.assertNotIn("register_name", tools)
        self.assertNotIn("upload", tools)
        for t in ("publish_listing", "release_revision"):
            self.assertTrue(tools[t]["annotations"]["destructiveHint"])
            self.assertIn("confirmed_by_user", tools[t]["inputSchema"]["required"])
        self.assertTrue(tools["get_listing"]["annotations"]["readOnlyHint"])

    def test_account_never_leaks_token(self):
        out, err = self.call("get_account")
        self.assertFalse(err)
        self.assertEqual(out["snaps"][0]["name"], "hello-meander")
        text = json.dumps(out)
        self.assertNotIn(self.state.root, text)
        self.assertNotIn(self.state.discharge, text)

    def test_draft_then_publish_flow(self):
        out, err = self.call("get_listing", snap="hello-meander")
        self.assertEqual(out["live"]["title"], "Hello")
        self.assertIsNone(out["pending_draft"])
        shot = os.path.join(self.tmp.name, "shot.png")
        png(shot, 1280, 720)
        out, err = self.call("save_listing_draft", snap="hello-meander", summary="Says hello, kindly",
                             description="A tiny demo app.\n\n* fast\n* friendly",
                             primary_category="utilities", secondary_category="games",
                             source_code="https://github.com/meanderpaul/hello", screenshot_paths=[shot])
        self.assertFalse(err, out)
        self.assertFalse(out["published"])
        self.assertEqual(out["blocking_errors"], 0)
        # nothing live yet
        self.assertEqual(self.state.metadata["ID1"]["summary"], "Says hello")
        # a second save merges with the first
        out, _ = self.call("save_listing_draft", snap="hello-meander", title="Hello Meander")
        self.assertEqual(out["draft"]["summary"], "Says hello, kindly")
        out, _ = self.call("get_listing", snap="hello-meander")
        self.assertEqual(out["with_draft_applied"]["title"], "Hello Meander")
        # publishing needs the user's confirmation
        out, err = self.call("publish_listing", snap="hello-meander", confirmed_by_user=False)
        self.assertTrue(err)
        self.assertEqual(self.state.metadata["ID1"]["summary"], "Says hello")
        out, err = self.call("publish_listing", snap="hello-meander", confirmed_by_user=True)
        self.assertFalse(err, out)
        self.assertTrue(out["published"])
        self.assertEqual(self.state.metadata["ID1"]["title"], "Hello Meander")
        self.assertEqual(self.state.metadata["ID1"]["categories"], ["utilities", "games"])
        self.assertEqual([m["type"] for m in self.state.media["ID1"]], ["icon", "screenshot"])
        self.assertIsNone(drafts.get_ai_draft("hello-meander"))
        # links kept locally for the yaml export
        out, _ = self.call("export_snapcraft_yaml", snap="hello-meander")
        self.assertIn("https://github.com/meanderpaul/hello", out["yaml"])

    def test_draft_validation(self):
        out, err = self.call("save_listing_draft", snap="not-mine", title="x")
        self.assertTrue(err)
        out, err = self.call("save_listing_draft", snap="hello-meander", icon_path="/nope.png")
        self.assertTrue(err)
        out, err = self.call("save_listing_draft", snap="hello-meander", summary="x" * 90)
        self.assertFalse(err)
        self.assertGreater(out["blocking_errors"], 0)
        out, err = self.call("publish_listing", snap="hello-meander", confirmed_by_user=True)
        self.assertFalse(out["published"])
        self.assertEqual(self.state.metadata["ID1"]["summary"], "Says hello")
        self.call("discard_listing_draft", snap="hello-meander")
        self.assertIsNone(drafts.get_ai_draft("hello-meander"))

    def test_release_needs_confirmation(self):
        out, err = self.call("release_revision", snap="hello-meander", revision=6, channels=["beta"],
                             confirmed_by_user=False)
        self.assertTrue(err)
        self.assertEqual(self.state.released, [])
        out, err = self.call("release_revision", snap="hello-meander", revision=6, channels=["beta"],
                             confirmed_by_user=True, progressive_percent=50)
        self.assertFalse(err)
        self.assertEqual(self.state.released[-1]["channels"], ["latest/beta"])
        out, _ = self.call("get_releases", snap="hello-meander")
        self.assertEqual(out["channels"][0]["channel"], "latest/stable")

    def test_requirements(self):
        proj = os.path.join(self.tmp.name, "proj")
        os.makedirs(os.path.join(proj, "snap"))
        with open(os.path.join(proj, "snap", "snapcraft.yaml"), "w") as fh:
            fh.write("name: My_App\nbase: core20\nversion: '1'\nsummary: " + "s" * 80 + "\n"
                     "description: hi\ngrade: devel\nconfinement: classic\n"
                     "apps:\n  my-app:\n    desktop: x.desktop\n")
        out, err = self.call("check_requirements", project_folder=proj, snap="hello-meander")
        self.assertFalse(err)
        fields = {(f["level"], f["field"]) for f in out["project"]["findings"]}
        for expected in [("error", "name"), ("error", "summary"), ("warning", "base"),
                         ("warning", "grade"), ("warning", "confinement"), ("error", "apps.my-app")]:
            self.assertIn(expected, fields)
        self.assertGreater(out["blocking_errors"], 0)
        self.assertIn("listing", out)

    def test_check_name(self):
        out, _ = self.call("check_name", name="Bad Name")
        self.assertFalse(out["valid"])
        out, _ = self.call("check_name", name="taken")
        self.assertFalse(out["available"])
        out, _ = self.call("check_name", name="fresh-name")
        self.assertTrue(out["available"])


class StdioProtocolTests(unittest.TestCase):
    def test_handshake_over_stdio(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "XDG_CONFIG_HOME": d, "XDG_RUNTIME_DIR": d}
            msgs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "get_account", "arguments": {}}},
            ]
            proc = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "snap-publisher-mcp")],
                                  input="\n".join(json.dumps(m) for m in msgs) + "\n",
                                  capture_output=True, text=True, env=env, timeout=30)
            lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
            self.assertEqual([m["id"] for m in lines], [1, 2, 3], proc.stderr)
            self.assertEqual(lines[0]["result"]["protocolVersion"], "2025-06-18")
            self.assertGreaterEqual(len(lines[1]["result"]["tools"]), 9)
            self.assertTrue(lines[2]["result"]["isError"])  # app isn't running / switch is off
            self.assertIn("Allow AI Assistants", lines[2]["result"]["content"][0]["text"])
            self.assertIn("save_listing_draft", lines[0]["result"]["instructions"])


class InAppConnectionTests(unittest.TestCase):
    """The app serves tools on a private socket; the bridge AI apps launch forwards to it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_CONFIG_HOME"] = self.tmp.name
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.server, self.state, ep = fakestore.start()
        client = store.StoreClient(endpoints=ep, timeout=10)
        client.login("me@example.com", "pw")
        self.calls = []
        mcp = mcp_server.Server(client=client, cred_store=CredentialStore(use_keyring=False),
                                on_call=lambda *a: self.calls.append(a))
        self.conn = mcp_server.AppConnection(mcp)

    def tearDown(self):
        self.conn.stop()
        self.server.shutdown()
        self.tmp.cleanup()

    def bridge(self, *msgs):
        env = {**os.environ, "XDG_CONFIG_HOME": self.tmp.name, "XDG_RUNTIME_DIR": self.tmp.name}
        proc = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "snap-publisher-mcp")],
                              input="\n".join(json.dumps(m) for m in msgs) + "\n",
                              capture_output=True, text=True, env=env, timeout=60)
        return [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]

    @staticmethod
    def tool(i, name, **args):
        return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}

    def test_switch_on_then_off(self):
        out = self.bridge(self.tool(1, "get_account"))
        self.assertIn("Allow AI Assistants", out[0]["result"]["content"][0]["text"])
        self.conn.start()
        path = mcp_server.socket_path()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)  # only this user can connect
        out = self.bridge(self.tool(1, "get_account"),
                          self.tool(2, "save_listing_draft", snap="hello-meander", title="From the bridge"))
        acc = json.loads(out[0]["result"]["content"][0]["text"])
        self.assertEqual(acc["username"], "meanderpaul")
        self.assertFalse(out[1]["result"]["isError"])
        self.assertEqual(drafts.get_ai_draft("hello-meander")["title"], "From the bridge")
        self.assertEqual([c[0] for c in self.calls], ["get_account", "save_listing_draft"])
        self.assertIsNotNone(self.conn.last_activity)
        self.conn.stop()
        self.assertFalse(path.exists())
        out = self.bridge(self.tool(1, "get_account"))
        self.assertTrue(out[0]["result"]["isError"])

    def test_bridge_without_runtime_dir_env(self):
        """AI apps may launch the bridge without XDG_RUNTIME_DIR; it must still find the app."""
        self.conn.start()
        env = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
        saved = os.environ.pop("XDG_RUNTIME_DIR")
        try:
            cands = [str(c) for c in mcp_server.socket_candidates()]
        finally:
            os.environ["XDG_RUNTIME_DIR"] = saved
        # the app's socket is under a temp runtime dir here, so point HOME-based fallback there too
        self.assertTrue(cands)
        link = mcp_server.Path(os.path.expanduser("~/.cache/snap-publisher"))
        self.assertIn(str(link / mcp_server.SOCKET_NAME), cands)
        proc = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "snap-publisher-mcp")],
                              input=json.dumps(self.tool(1, "get_listing_guide")) + "\n",
                              capture_output=True, text=True, env=env, timeout=30)
        self.assertIn('"isError": false', proc.stdout)

    def test_guide_available_even_when_off(self):
        out = self.bridge(self.tool(1, "get_listing_guide"),
                          {"jsonrpc": "2.0", "id": 2, "method": "resources/read",
                           "params": {"uri": mcp_server.GUIDE_URI}})
        self.assertFalse(out[0]["result"]["isError"])
        self.assertIn("Summary", out[0]["result"]["content"][0]["text"])
        self.assertIn("Packaging requirements", out[1]["result"]["contents"][0]["text"])

    def test_second_app_cannot_take_over(self):
        self.conn.start()
        other = mcp_server.AppConnection(self.conn.server)
        with self.assertRaises(OSError):
            other.start()
        self.assertTrue(mcp_server.socket_path().exists())

    def test_stale_socket_is_replaced(self):
        import socket as so
        path = mcp_server.socket_path()
        s = so.socket(so.AF_UNIX, so.SOCK_STREAM)
        s.bind(str(path))
        s.close()  # leftover file from a crash, nobody listening
        self.conn.start()
        out = self.bridge(self.tool(1, "get_account"))
        self.assertFalse(out[0]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
