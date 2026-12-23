"""Self-update tests: version compare, release detection (mock API),
checksum abort, config/data/Favorites preservation, rollback, snooze.
No network: openers are fakes serving canned bytes."""
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tray  # noqa: E402
import updater  # noqa: E402

REPO = updater.REPO
ZIP_URL = (f"https://github.com/{REPO}/releases/download/"
           "v1.2.0/pinterest-wallpaper-v1.2.0.zip")
SHA_URL = ZIP_URL + ".sha256"


def release_payload(version="1.2.0", zip_url=ZIP_URL, sha_url=SHA_URL):
    return {
        "tag_name": f"v{version}",
        "body": "notes",
        "assets": [
            {"name": f"pinterest-wallpaper-v{version}.zip",
             "browser_download_url": zip_url},
            {"name": f"pinterest-wallpaper-v{version}.zip.sha256",
             "browser_download_url": sha_url},
        ],
    }


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def fake_opener(routes):
    def opener(request, timeout=None):
        url = request.full_url
        if url not in routes:
            raise OSError(f"no fake route for {url}")
        return FakeResponse(routes[url])
    return opener


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buf.getvalue()


class VersionTests(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(updater.parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(updater.parse_version("1.2"), (1, 2, 0))
        self.assertIsNone(updater.parse_version("latest"))
        self.assertIsNone(updater.parse_version(""))
        self.assertTrue(updater.is_newer("1.2.0", "1.1.9"))
        self.assertTrue(updater.is_newer("v2.0.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.1.0", "1.1.0"))
        self.assertFalse(updater.is_newer("1.0.9", "1.1.0"))

    def test_version_file_present(self):
        version = updater.current_version()
        self.assertIsNotNone(updater.parse_version(version))
        self.assertNotEqual(version, "0.0.0")


class ReleaseParseTests(unittest.TestCase):
    def test_parse_release_ok(self):
        info = updater.parse_release(release_payload())
        self.assertEqual(info["version"], "1.2.0")
        self.assertEqual(info["zip_url"], ZIP_URL)

    def test_foreign_urls_rejected(self):
        evil = release_payload(
            zip_url="https://github.com/evil/repo/releases/download/"
                    "v1.2.0/x.zip")
        self.assertIsNone(updater.parse_release(evil))
        http = release_payload(zip_url=ZIP_URL.replace("https", "http"))
        self.assertIsNone(updater.parse_release(http))

    def test_missing_checksum_asset_rejected(self):
        payload = release_payload()
        payload["assets"] = payload["assets"][:1]
        self.assertIsNone(updater.parse_release(payload))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "VERSION").write_text("1.1.0\n")
        self.state = self.base / "data" / "update-state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def opener(self, version="1.2.0"):
        return fake_opener({
            updater.RELEASES_API: json.dumps(
                release_payload(version)).encode()})

    def test_newer_detected_and_cached(self):
        info = updater.check_for_update(
            opener=self.opener(), force=True,
            state_path=self.state, base_dir=self.base)
        self.assertEqual(info["version"], "1.2.0")
        pending = updater.pending_update(self.state, self.base)
        self.assertEqual(pending["version"], "1.2.0")

    def test_same_version_no_update(self):
        info = updater.check_for_update(
            opener=self.opener("1.1.0"), force=True,
            state_path=self.state, base_dir=self.base)
        self.assertIsNone(info)
        self.assertIsNone(updater.pending_update(self.state, self.base))

    def test_throttle_skips_network(self):
        updater.check_for_update(
            opener=self.opener(), force=True, state_path=self.state,
            base_dir=self.base, now=1_000_000)
        # Second check within a day must not hit the network: the
        # opener would raise, and the cached update still returns.
        def boom(request, timeout=None):
            raise AssertionError("network hit despite throttle")
        info = updater.check_for_update(
            opener=boom, state_path=self.state,
            base_dir=self.base, now=1_000_000 + 3600)
        self.assertEqual(info["version"], "1.2.0")

    def test_snooze_hides_version_but_force_shows(self):
        updater.check_for_update(
            opener=self.opener(), force=True,
            state_path=self.state, base_dir=self.base)
        updater.snooze("1.2.0", self.state)
        self.assertIsNone(updater.pending_update(self.state, self.base))
        # Daily check respects snooze...
        self.assertIsNone(updater.check_for_update(
            opener=self.opener(), state_path=self.state,
            base_dir=self.base, now=9_999_999_999))
        # ...manual check still reports it.
        info = updater.check_for_update(
            opener=self.opener(), force=True,
            state_path=self.state, base_dir=self.base)
        self.assertEqual(info["version"], "1.2.0")

    def test_offline_is_silent(self):
        def boom(request, timeout=None):
            raise OSError("offline")
        self.assertIsNone(updater.check_for_update(
            opener=boom, force=True, state_path=self.state,
            base_dir=self.base))


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "install"
        (self.base / "data" / "queue").mkdir(parents=True)
        (self.base / "Favorites").mkdir()
        (self.base / "ui" / "fonts").mkdir(parents=True)
        (self.base / "VERSION").write_text("1.1.0\n")
        (self.base / "wallpaper.py").write_text("OLD CODE")
        (self.base / "config.json").write_text(
            '{"feed_url": "https://example.test/feed", '
            '"feedback_key": "secret-insert-key"}')
        (self.base / "data" / "queue" / "wp-1.jpg").write_bytes(b"img")
        (self.base / "data" / "history.json").write_text('["wp-0"]')
        (self.base / "Favorites" / "fav.jpg").write_bytes(b"fav")
        self.new_zip = make_zip({
            "VERSION": "1.2.0\n",
            "wallpaper.py": "NEW CODE",
            "updater.py": "UPDATER",
            "config.json": '{"feed_url": "", "feedback_key": ""}',
            "data/evil.json": "should not land",
            "Favorites/evil.jpg": "should not land",
            "ui/fonts/boska-700.woff2": "FONTBYTES",
        })
        self.info = updater.parse_release(release_payload())

    def tearDown(self):
        self.tmp.cleanup()

    def opener(self, zip_bytes=None, sha=None):
        zip_bytes = self.new_zip if zip_bytes is None else zip_bytes
        digest = sha or hashlib.sha256(zip_bytes).hexdigest()
        return fake_opener({
            ZIP_URL: zip_bytes,
            SHA_URL: f"{digest}  pinterest-wallpaper-v1.2.0.zip\n"
                     .encode(),
        })

    def test_apply_preserves_config_data_favorites(self):
        ok, msg = updater.apply_update(
            self.info, opener=self.opener(), base_dir=self.base)
        self.assertTrue(ok, msg)
        self.assertEqual(updater.current_version(self.base), "1.2.0")
        self.assertEqual(
            (self.base / "wallpaper.py").read_text(), "NEW CODE")
        # Personal state untouched, even though the zip carried
        # blank config + data/Favorites entries.
        self.assertIn("secret-insert-key",
                      (self.base / "config.json").read_text())
        self.assertEqual(
            (self.base / "data" / "queue" / "wp-1.jpg").read_bytes(),
            b"img")
        self.assertFalse((self.base / "data" / "evil.json").exists())
        self.assertFalse((self.base / "Favorites" / "evil.jpg").exists())
        self.assertEqual(
            (self.base / "Favorites" / "fav.jpg").read_bytes(), b"fav")
        # Fonts from the release land; backup holds the old code.
        self.assertTrue(
            (self.base / "ui" / "fonts" / "boska-700.woff2").exists())
        backup = self.base / "data" / "update-backup"
        self.assertEqual(
            (backup / "wallpaper.py").read_text(), "OLD CODE")

    def test_checksum_mismatch_aborts_untouched(self):
        ok, msg = updater.apply_update(
            self.info, opener=self.opener(sha="0" * 64),
            base_dir=self.base)
        self.assertFalse(ok)
        self.assertIn("checksum", msg)
        self.assertEqual(updater.current_version(self.base), "1.1.0")
        self.assertEqual(
            (self.base / "wallpaper.py").read_text(), "OLD CODE")

    def test_version_mismatch_in_zip_aborts(self):
        bad = make_zip({"VERSION": "9.9.9\n", "wallpaper.py": "X"})
        ok, _ = updater.apply_update(
            self.info, opener=self.opener(zip_bytes=bad),
            base_dir=self.base)
        self.assertFalse(ok)
        self.assertEqual(
            (self.base / "wallpaper.py").read_text(), "OLD CODE")

    def test_zip_slip_rejected(self):
        evil = make_zip({"VERSION": "1.2.0\n",
                         "../escape.txt": "pwned"})
        ok, _ = updater.apply_update(
            self.info, opener=self.opener(zip_bytes=evil),
            base_dir=self.base)
        self.assertFalse(ok)
        self.assertFalse((self.base.parent / "escape.txt").exists())

    def test_rollback_on_copy_failure(self):
        # Copy fails midway (after some new files already landed):
        # rollback must restore the old code and remove additions.
        real_copy2 = updater.shutil.copy2
        state = {"failed": False}

        def flaky_copy2(src, dst, *args, **kwargs):
            if (not state["failed"]
                    and Path(dst).name == "wallpaper.py"
                    and "update-backup" not in str(dst)):
                state["failed"] = True
                raise OSError("disk full (simulated)")
            return real_copy2(src, dst, *args, **kwargs)

        updater.shutil.copy2 = flaky_copy2
        try:
            ok, msg = updater.apply_update(
                self.info, opener=self.opener(), base_dir=self.base)
        finally:
            updater.shutil.copy2 = real_copy2
        self.assertFalse(ok)
        self.assertIn("restored", msg)
        # VERSION rolled back; added file removed.
        self.assertEqual(updater.current_version(self.base), "1.1.0")
        self.assertFalse((self.base / "updater.py").exists())
        self.assertIn("secret-insert-key",
                      (self.base / "config.json").read_text())

    def test_not_newer_refused(self):
        info = dict(self.info, version="1.1.0")
        ok, _ = updater.apply_update(
            info, opener=self.opener(), base_dir=self.base)
        self.assertFalse(ok)


class TrayUpdateMenuTests(unittest.TestCase):
    def test_menu_shows_check_by_default(self):
        labels = [e["label"] for e in tray.menu_spec(paused=False)]
        self.assertIn("Check for Updates", labels)

    def test_menu_offers_install_when_update_known(self):
        entries = tray.menu_spec(paused=False, update_version="1.2.0")
        update = next(e for e in entries if e["action"] == "update")
        self.assertIn("v1.2.0", update["label"])

    def test_dispatch_update_flow(self):
        calls = []
        deps = {
            "is_paused": lambda: False,
            "pending_update": lambda: {"version": "1.2.0"},
            "check_update": lambda: None,
            "apply_update": lambda info: (True, "Updated to v1.2.0."),
            "installer_changed": lambda: False,
            "spawn_restart": lambda **kw: calls.append(kw),
            "current_version": lambda: "1.1.0",
        }
        ok, msg = tray.dispatch("update", cfg={}, deps=deps)
        self.assertTrue(ok)
        self.assertIn("v1.2.0", msg)
        self.assertEqual(calls, [{"wait_pid": 0,
                                  "run_installer": False}])

    def test_dispatch_check_update_latest(self):
        deps = {
            "is_paused": lambda: False,
            "check_update": lambda: None,
            "current_version": lambda: "1.1.0",
        }
        ok, msg = tray.dispatch("check_update", cfg={}, deps=deps)
        self.assertTrue(ok)
        self.assertIn("latest", msg)


if __name__ == "__main__":
    unittest.main()
