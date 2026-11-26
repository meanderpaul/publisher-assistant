import base64
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from snap_publisher import builder, creds, listing, macaroons as M, store  # noqa: E402
from tests import fakestore  # noqa: E402


def png(path, w, h):
    raw = b"".join(b"\0" + b"\0\0\0" * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class MacaroonTests(unittest.TestCase):
    def test_roundtrip_and_caveat(self):
        root = fakestore.make_root()
        m = M.deserialize(root)
        self.assertEqual(m.identifier, b"root-id")
        self.assertEqual(M.serialize(m), root)
        self.assertEqual(M.sso_caveat_id(root), "sso-caveat-123")

    def test_bind_matches_libmacaroons_formula(self):
        import hashlib, hmac
        root, dis = fakestore.make_root(), fakestore.make_discharge()
        r, d = M.deserialize(root), M.deserialize(dis)
        z = b"\0" * 32
        h = lambda k, x: hmac.new(k, x, hashlib.sha256).digest()  # noqa: E731
        expected = h(z, h(z, r.signature) + h(z, d.signature))
        bound = M.deserialize(M.bind_discharge(root, dis))
        self.assertEqual(bound.signature, expected)
        self.assertEqual(bound.identifier, d.identifier)

    def test_garbage_rejected(self):
        with self.assertRaises(M.MacaroonError):
            M.deserialize("bm90IGEgbWFjYXJvb24")


class CredentialTests(unittest.TestCase):
    def test_marshal_matches_snapcraft_format(self):
        c = creds.Credentials("R", "D")
        data = json.loads(base64.b64decode(c.marshal()))
        self.assertEqual(data, {"t": "u1-macaroon", "v": {"r": "R", "d": "D"}})
        self.assertEqual(creds.Credentials.unmarshal(c.marshal()), c)

    def test_rejects_candid_and_junk(self):
        cand = base64.b64encode(json.dumps({"t": "macaroon", "v": "x"}).encode()).decode()
        with self.assertRaises(creds.CredentialsError):
            creds.Credentials.unmarshal(cand)
        with self.assertRaises(creds.CredentialsError):
            creds.Credentials.unmarshal("hello world")

    def test_file_fallback_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["XDG_CONFIG_HOME"] = d
            cs = creds.CredentialStore(use_keyring=False)
            self.assertEqual(cs.save(creds.Credentials("R", "D")), "file")
            path = os.path.join(d, "snap-publisher", "credentials")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(cs.load(), creds.Credentials("R", "D"))
            cs.forget()
            self.assertFalse(os.path.exists(path))
            self.assertIsNone(cs.load())


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.server, self.state, self.ep = fakestore.start()
        self.client = store.StoreClient(endpoints=self.ep, timeout=10)

    def tearDown(self):
        self.server.shutdown()

    def login(self):
        return self.client.login("me@example.com", "pw")

    def test_login_and_account(self):
        c = self.login()
        self.assertEqual(c.discharge, self.state.discharge)
        acl = self.state.requests[0][2]
        self.assertIn("package_push", acl["permissions"])
        acc = self.client.account()
        self.assertEqual(acc.username, "meanderpaul")
        self.assertEqual([s.name for s in acc.snaps], ["hello-meander"])
        # password never reaches the dashboard
        for method, path, body, _ in self.state.requests:
            if path != "/api/v2/tokens/discharge":
                self.assertNotIn("pw", json.dumps(body) if isinstance(body, dict) else "")

    def test_wrong_password_and_2fa(self):
        with self.assertRaises(store.StoreError) as e:
            self.client.login("me@example.com", "bad")
        self.assertIn("email or password", e.exception.message)
        self.state.require_otp = True
        with self.assertRaises(store.TwoFactorRequired):
            self.login()
        with self.assertRaises(store.StoreError) as e:
            self.client.login("me@example.com", "pw", otp="000000")
        self.assertIn("2-step", e.exception.message)
        self.client.login("me@example.com", "pw", otp="123 456")

    def test_refresh_on_expired_discharge(self):
        self.login()
        old = self.client.creds.discharge
        self.state.expired_discharge = old
        self.state.discharge = fakestore.make_discharge(b"d2")
        refreshed = []
        self.client.on_refresh = refreshed.append
        self.client.account()
        self.assertEqual(self.client.creds.discharge, self.state.discharge)
        self.assertEqual(len(refreshed), 1)

    def test_register(self):
        self.login()
        self.client.check_name("new-app")
        self.assertEqual(self.client.register("new-app"), "ID2")
        with self.assertRaises(store.StoreError) as e:
            self.client.register("taken")
        self.assertIn("already registered", e.exception.message)

    def test_upload_and_release(self):
        self.login()
        with tempfile.NamedTemporaryFile(suffix=".snap") as f:
            f.write(b"x" * 100000)
            f.flush()
            seen = []
            res = self.client.upload_snap("hello-meander", f.name, ["latest/edge"],
                                          progress=lambda p, m: seen.append((p, m)), sleep=lambda s: None)
        self.assertEqual(res.revision, 7)
        self.assertTrue(res.can_release)
        self.assertTrue(any(p == 1.0 for p, _ in seen))
        push = [b for m, p, b, _ in self.state.requests if p == "/dev/api/snap-push/"][0]
        self.assertEqual(push["channels"], ["latest/edge"])
        self.assertEqual(push["binary_filesize"], 100000)
        self.client.release("hello-meander", 7, ["latest/stable"], progressive=25)
        self.assertEqual(self.state.released[-1]["progressive"]["percentage"], 25.0)
        self.client.release("hello-meander", 7, ["latest/beta"])
        self.assertNotIn("progressive", self.state.released[-1])
        out = self.client.close("hello-meander", ["latest/beta"])
        self.assertEqual(out["closed_channels"], ["latest/beta"])

    def test_channel_map(self):
        self.login()
        cm = self.client.channel_map("hello-meander")
        self.assertEqual(cm.architectures, ["amd64"])
        self.assertEqual(cm.default_track, "latest")
        e = cm.lookup("amd64", "latest/edge")
        self.assertEqual((e.revision, e.version, e.progressive, e.risk), (6, "1.1", 20, "edge"))
        self.assertEqual([r.revision for r in self.client.revisions("hello-meander")], [6, 5])

    def test_listing_roundtrip(self):
        self.login()
        lst = listing.Listing.from_store(self.client.get_metadata("hello-meander"),
                                         self.client.get_media("hello-meander"))
        self.assertEqual((lst.title, lst.primary_category, lst.icon.filename), ("Hello", "utilities", "icon.png"))
        lst.summary = "A friendly hello"
        lst.secondary_category = "games"
        self.client.set_metadata("hello-meander", lst.metadata_payload())
        self.assertEqual(self.state.metadata["ID1"]["categories"], ["utilities", "games"])
        with tempfile.TemporaryDirectory() as d:
            shot = os.path.join(d, "shot.png")
            png(shot, 800, 600)
            keep = [{"type": "icon", "hash": "abc", "filename": "icon.png", "url": "https://example/icon.png"}]
            self.client.set_media("hello-meander", keep, [("screenshot", shot)])
        types = [m["type"] for m in self.state.media["ID1"]]
        self.assertEqual(types, ["icon", "screenshot"])
        self.assertIn(b"\x89PNG", self.state.last_multipart)

    def test_offline_message(self):
        c = store.StoreClient(endpoints={"dashboard": "http://127.0.0.1:9", "sso": "http://127.0.0.1:9",
                                         "storage": "http://127.0.0.1:9"}, timeout=2)
        with self.assertRaises(store.StoreError) as e:
            c.login("a@b.c", "x")
        self.assertIn("internet connection", e.exception.message)

    def test_normalize_channel(self):
        self.assertEqual(store.normalize_channel("edge"), "latest/edge")
        self.assertEqual(store.normalize_channel("2.0/beta/fix-1"), "2.0/beta/fix-1")
        self.assertEqual(store.normalize_channel("beta/hotfix"), "latest/beta/hotfix")
        with self.assertRaises(ValueError):
            store.normalize_channel("latest/nightly")


class ListingTests(unittest.TestCase):
    def test_names(self):
        self.assertIsNone(listing.check_snap_name("my-app2"))
        for bad in ("My-App", "-app", "app-", "a--b", "123", "x" * 41, ""):
            self.assertIsNotNone(listing.check_snap_name(bad), bad)

    def test_validation_and_tips(self):
        lst = listing.Listing(title="T" * 41, summary="", description="hi", website="example.com",
                              contact="me@example.com", primary_category="games", secondary_category="games")
        fields = {f for f, _ in lst.problems()}
        self.assertEqual(fields, {"title", "summary", "website", "secondary_category"})
        self.assertTrue(any("icon" in t for t in lst.suggestions()))

    def test_yaml_export(self):
        lst = listing.Listing(title="Publisher Assistant", summary="Publish snaps: the easy way",
                              description="Line one\n\nLine two", license="GPL-3.0-or-later",
                              website="https://example.com", source_code="https://github.com/x/y")
        y = lst.to_snapcraft_yaml("snap-publisher")
        self.assertIn('summary: "Publish snaps: the easy way"', y)
        self.assertIn("description: |\n  Line one\n\n  Line two", y)
        self.assertIn("links:\n  website:\n    - https://example.com\n  source-code:", y)

    def test_image_checks(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "i.png")
            png(p, 256, 256)
            self.assertEqual(listing.image_size(p), (256, 256))
            self.assertEqual(listing.check_image("icon", p), [])
            png(p, 300, 200)
            self.assertTrue(listing.check_image("icon", p))
            png(p, 1440, 480)
            self.assertEqual(listing.check_image("banner", p), [])


class BuilderTests(unittest.TestCase):
    def test_inspect_and_project(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "my-app_1.2.3_amd64.snap")
            open(p, "wb").write(b"0" * 10)
            info = builder.inspect_snap(p)
            self.assertEqual((info.name, info.version, info.arch, info.size), ("my-app", "1.2.3", "amd64", 10))
            os.makedirs(os.path.join(d, "snap"))
            open(os.path.join(d, "snap", "snapcraft.yaml"), "w").write("name: my-app\nbase: core24\n")
            self.assertEqual(builder.project_name(d), "my-app")

    def test_build_with_fake_snapcraft(self):
        import threading
        with tempfile.TemporaryDirectory() as d:
            bindir = os.path.join(d, "bin")
            os.makedirs(bindir)
            fake = os.path.join(bindir, "snapcraft")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\necho 'Pulling app'\necho 'Building app'\necho 'Packing...'\n"
                         "touch demo_1.0_amd64.snap\necho 'Created snap package demo_1.0_amd64.snap'\n")
            os.chmod(fake, 0o755)
            old = os.environ["PATH"]
            os.environ["PATH"] = bindir + os.pathsep + old
            done = threading.Event()
            result = {}
            lines, prog = [], []
            b = builder.Build(d, lines.append, lambda p, m: prog.append(p),
                              lambda path, err: (result.update(path=path, err=err), done.set()))
            b.start()
            done.wait(10)
            os.environ["PATH"] = old
            self.assertIsNone(result["err"])
            self.assertTrue(result["path"].endswith("demo_1.0_amd64.snap"))
            self.assertEqual(prog, [0.2, 0.45, 0.95])


if __name__ == "__main__":
    unittest.main()
