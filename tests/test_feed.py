"""End-to-end feed simulation + packaging checks.

A local HTTP server serves a manifest.json and real JPEG images exactly
like Muse's curated feed will (HTTPS in production; plain HTTP is only
allowed by wallpaper.py for localhost, which is what makes this test
possible). Exercises the real fetch -> download -> Pillow verify ->
queue -> apply -> keep -> not-for-me -> open-pin path with a fake
wallpaper setter (the Windows API call itself cannot run here).
"""
import io
import json
import random
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wallpaper as wp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def make_jpeg_bytes(size=(1920, 1080), base=40):
    """A real JPEG over the 10 KB download floor (noise, not solid)."""
    from PIL import Image
    img = Image.effect_noise(size, 60).convert("RGB")
    img = img.point(lambda v: max(0, min(255, v // 3 + base)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    data = buf.getvalue()
    assert len(data) > 10_000, len(data)
    return data


class FeedServer:
    """Serves /manifest.json + /img/<id>.jpg for the given items."""

    def __init__(self, items):
        self.items = items          # list of manifest dicts (image_url set later)
        self.images = {}            # id -> bytes
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.requests.append(self.path)
                if self.path == "/manifest.json":
                    body = json.dumps({"items": outer.items}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/img/"):
                    data = outer.images.get(self.path[5:-4])
                    if data is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)

    @property
    def manifest_url(self):
        return f"http://127.0.0.1:{self.port}/manifest.json"

    def __enter__(self):
        for item in self.items:
            item["image_url"] = f"/img/{item['id']}.jpg"  # relative URL
            self.images.setdefault(item["id"], make_jpeg_bytes())
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def manifest_item(item_id, category="anime", luminance=0.2,
                  width=1920, height=1080):
    return {"id": item_id,
            "pin_url": f"https://www.pinterest.com/pin/{item_id}/",
            "category": category, "luminance": luminance,
            "width": width, "height": height}


class TempDataMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._saved = (wp.DATA_DIR, wp.QUEUE_DIR, wp.QUEUE_MANIFEST,
                       wp.CURRENT_PATH, wp.HISTORY_PATH, wp.LOCK_PATH,
                       wp.STATE_PATH, wp.BLOCKLIST_PATH, wp.FAVORITES_DIR,
                       wp.FEEDBACK_QUEUE_PATH, wp.FEEDBACK_HISTORY_PATH)
        wp.DATA_DIR = root / "data"
        wp.QUEUE_DIR = wp.DATA_DIR / "queue"
        wp.QUEUE_MANIFEST = wp.DATA_DIR / "queue.json"
        wp.CURRENT_PATH = wp.DATA_DIR / "current.json"
        wp.HISTORY_PATH = wp.DATA_DIR / "history.json"
        wp.LOCK_PATH = wp.DATA_DIR / ".lock"
        wp.STATE_PATH = wp.DATA_DIR / "state.json"
        wp.BLOCKLIST_PATH = wp.DATA_DIR / "blocklist.json"
        wp.FEEDBACK_QUEUE_PATH = wp.DATA_DIR / "feedback-queue.json"
        wp.FEEDBACK_HISTORY_PATH = wp.DATA_DIR / "feedback-history.json"
        wp.FAVORITES_DIR = root / "Favorites"
        wp.QUEUE_DIR.mkdir(parents=True)
        self.cfg = dict(wp.DEFAULT_CONFIG, queue_size=4,
                        feedback_url="FEEDBACK_URL_TO_BE_SET",
                        feedback_key="",
                        refill_max_per_run=5, download_pause_seconds=0,
                        day_night_enabled=False)

    def tearDown(self):
        (wp.DATA_DIR, wp.QUEUE_DIR, wp.QUEUE_MANIFEST,
         wp.CURRENT_PATH, wp.HISTORY_PATH, wp.LOCK_PATH,
         wp.STATE_PATH, wp.BLOCKLIST_PATH, wp.FAVORITES_DIR,
                       wp.FEEDBACK_QUEUE_PATH, wp.FEEDBACK_HISTORY_PATH) = self._saved
        self.tmp.cleanup()


class FeedEndToEndTests(TempDataMixin, unittest.TestCase):
    def test_refill_apply_keep_not_for_me_open_pin(self):
        items = [manifest_item(f"pin{n}", category="anime" if n % 2 else "cars",
                               luminance=0.15 + n * 0.1)
                 for n in range(8)]
        with FeedServer(items) as server:
            self.cfg["feed_url"] = server.manifest_url

            # Refill over real HTTP: downloads, verifies, queues JPEGs.
            added = wp.refill(self.cfg, rng=random.Random(1))
            self.assertEqual(added, 4)
            queue = wp.load_queue()
            self.assertEqual(len(queue), 4)
            for item in queue:
                self.assertTrue((wp.QUEUE_DIR / item["file"]).exists())
                self.assertEqual((item["width"], item["height"]), (1920, 1080))
                self.assertIsNotNone(item["luminance"])  # from manifest
            self.assertIn("/manifest.json", server.requests)

            # Apply (fake Windows setter), then open-pin dry-run.
            set_paths = []
            self.assertTrue(wp.apply_next(
                self.cfg, setter=lambda p: set_paths.append(p) or True))
            current = wp.read_json(wp.CURRENT_PATH, {})
            opened = []
            self.assertTrue(wp.open_original_pin(
                opener=lambda url: opened.append(url) or True))
            self.assertEqual(opened, [current["pin_url"]])
            self.assertTrue(opened[0].startswith(
                "https://www.pinterest.com/pin/"))

            # Keep: Favorites copy + pause; logon apply does nothing.
            saved = wp.keep_current()
            self.assertTrue(saved.exists())
            self.assertTrue(wp.is_paused())
            self.assertFalse(wp.apply_next(self.cfg, setter=lambda p: True))

            # Not For Me: blocks by id, replaces immediately, unpauses.
            blocked_id = current["id"]
            self.assertTrue(wp.not_for_me(self.cfg, setter=lambda p: True))
            self.assertIn(blocked_id, wp.load_blocklist()["ids"])
            self.assertFalse(wp.is_paused())
            self.assertNotEqual(
                wp.read_json(wp.CURRENT_PATH, {})["id"], blocked_id)
            self.assertTrue(saved.exists())  # Favorites never auto-deleted

            # Refill again: history + blocklist ids never come back.
            wp.refill(self.cfg, rng=random.Random(2))
            seen = set(wp.load_history()) | {blocked_id}
            queued_ids = {i["id"] for i in wp.load_queue()}
            self.assertFalse(queued_ids & seen)
            self.assertNotIn(blocked_id, queued_ids)

    def test_no_repeats_across_full_cycle(self):
        items = [manifest_item(f"pin{n}") for n in range(6)]
        with FeedServer(items) as server:
            self.cfg.update(feed_url=server.manifest_url, queue_size=6)
            self.assertEqual(wp.refill(self.cfg, limit=6,
                                       rng=random.Random(3)), 6)
            applied = []
            for _ in range(6):
                self.assertTrue(wp.apply_next(self.cfg,
                                              setter=lambda p: True))
                applied.append(wp.read_json(wp.CURRENT_PATH, {})["id"])
            self.assertEqual(len(set(applied)), 6)  # no repeats
            # Feed exhausted for us: everything is in history now.
            self.assertEqual(wp.refill(self.cfg, limit=6,
                                       rng=random.Random(4)), 0)
            self.assertEqual(wp.load_queue(), [])

    def test_bad_images_rejected_by_real_dimension_check(self):
        items = [manifest_item("good"),
                 # Manifest lies: claims 1920x1080, file is portrait.
                 manifest_item("liar"),
                 # Manifest lies the other way: claims small, file is big.
                 manifest_item("humble", width=800, height=450)]
        with FeedServer(items) as server:
            server.images["liar"] = make_jpeg_bytes(size=(1080, 1920))
            self.cfg.update(feed_url=server.manifest_url, queue_size=5)
            added = wp.refill(self.cfg, rng=random.Random(5))
            ids = {i["id"] for i in wp.load_queue()}
            self.assertIn("good", ids)
            self.assertNotIn("liar", ids)    # Pillow check caught it
            self.assertNotIn("humble", ids)  # ranked out by manifest size
            self.assertEqual(added, 1)

    def test_feed_down_keeps_queue_and_current(self):
        items = [manifest_item("pin0"), manifest_item("pin1")]
        with FeedServer(items) as server:
            self.cfg.update(feed_url=server.manifest_url, queue_size=2)
            self.assertEqual(wp.refill(self.cfg, rng=random.Random(6)), 2)
            self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        # Server is gone now (offline): refill no-ops, apply still works.
        self.assertEqual(wp.refill(self.cfg, rng=random.Random(7)), 0)
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))


class PackagingTests(unittest.TestCase):
    def test_requirements_pillow_pinned_no_gallery_dl(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("Pillow>=10,<12", req)
        self.assertIn("pystray", req)
        self.assertNotIn("gallery", req.lower())

    def test_install_bat_no_pip_upgrade_no_gallery_dl(self):
        bat = (ROOT / "install.bat").read_text(encoding="utf-8")
        self.assertIn('"%PYEXE%" -m pip install -r requirements.txt', bat)
        # The only --upgrade mention allowed is the explanatory comment:
        # pip must be free to downgrade Pillow 13 -> 11.x on re-run.
        for line in bat.splitlines():
            if "--upgrade" in line:
                self.assertTrue(line.strip().startswith("rem"), line)
        self.assertNotIn("gallery", bat.lower())

    def test_no_gallery_dl_anywhere_in_code(self):
        for name in ("wallpaper.py", "tray.py", "install.ps1",
                     "config.json"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("gallery_dl", text, name)
            self.assertNotIn("gallery-dl", text, name)

    def test_shipped_config_live_endpoints_and_keywords(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["feed_url"], "")
        self.assertEqual(cfg["feedback_url"], "")
        self.assertEqual(cfg["feedback_key"], "")
        self.assertEqual(cfg["min_change_interval_hours"], 6)
        self.assertEqual(cfg["keywords"], [])
        self.assertEqual(cfg["queue_size"], 15)
        self.assertNotIn("boards", cfg)

    def test_install_ps1_interactive_principal_all_tasks(self):
        ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        # Full DOMAIN\user identity, explicit Interactive principal on
        # both tasks (apply/refill), not Register defaults. The tray
        # is not a task: it starts from the Startup-folder shortcut.
        self.assertIn("WindowsIdentity]::GetCurrent().Name", ps1)
        self.assertIn("New-ScheduledTaskPrincipal -UserId $me "
                      "-LogonType Interactive", ps1)
        self.assertEqual(ps1.count("-Principal $principal"), 2)
        # Plus the SYSTEM boot (pre-logon) task principal.
        self.assertIn('-UserId "SYSTEM"', ps1)
        self.assertIn("-Principal $bootPrincipal", ps1)
        self.assertEqual(ps1.count("Register-ScheduledTask"), 3)  # boot + apply + refill
        self.assertEqual(ps1.count("-AtLogOn -User $me"), 2)

    def test_install_ps1_preserves_user_data(self):
        ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        # Re-run safety: nothing deletes config/data/Favorites/history/
        # blocklist; the only Remove-Item is old desktop shortcuts.
        for line in ps1.splitlines():
            if "Remove-Item" in line:
                self.assertIn("desktop", line.lower(), line)
        self.assertNotIn("Remove-Item (Join-Path $here", ps1)
        self.assertIn("feed_url", ps1)  # config migration present


if __name__ == "__main__":
    unittest.main()
