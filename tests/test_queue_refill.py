"""Queue-empty fix tests (23 Dec 2026): rapid Change Now clicks burned
the whole pack and stranded the queue at 0/15 with a dead-end error.

Covered: empty-queue Change Now / Not For Me fetch one fresh wallpaper
synchronously then apply; feed-down keeps the current wallpaper; a
change leaving the queue low schedules a background top-up (healthy
queue does not); background refill is single-flight; one refill run
fills the queue back to full 15 (refill_max_per_run is a floor);
rapid Change Now clicks serialise instead of racing."""
import random
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import wallpaper as wp  # noqa: E402
from test_feed import FeedServer, TempDataMixin, manifest_item, \
    make_jpeg_bytes  # noqa: E402


class CaptureStarter:
    """refill_starter injection: capture background work, run on demand
    (must be run, or the single-flight lock stays held)."""

    def __init__(self):
        self.works = []

    def __call__(self, work):
        self.works.append(work)
        return work

    def run_all(self):
        works, self.works = self.works, []
        for work in works:
            work()


class QueueRefillTests(TempDataMixin, unittest.TestCase):
    def server_cfg(self, count, **over):
        items = [manifest_item(f"pin{n}") for n in range(count)]
        server = FeedServer(items)
        self.cfg.update(feed_url=server.manifest_url, **over)
        return server

    def test_empty_queue_change_now_fetches_then_applies(self):
        starter = CaptureStarter()
        with self.server_cfg(6) as server:
            self.assertEqual(wp.load_queue(), [])
            self.assertTrue(wp.change_now(
                self.cfg, setter=lambda p: True,
                rng=random.Random(1), refill_starter=starter))
            current = wp.read_json(wp.CURRENT_PATH, {})
            self.assertTrue(current.get("file"))
            self.assertTrue((wp.QUEUE_DIR / current["file"]).exists())
            # One fetched + applied; queue low again -> top-up scheduled.
            self.assertEqual(len(starter.works), 1)
            starter.run_all()
            self.assertEqual(len(wp.load_queue()), self.cfg["queue_size"])

    def test_empty_queue_feed_down_keeps_current(self):
        starter = CaptureStarter()
        with self.server_cfg(2, queue_size=2) as server:
            self.assertEqual(wp.refill(self.cfg, limit=1,
                                       rng=random.Random(2)), 1)
            self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        before = wp.read_json(wp.CURRENT_PATH, {})
        self.assertEqual(wp.load_queue(), [])
        # Server gone (offline): no dead-end crash, current kept.
        self.assertFalse(wp.change_now(
            self.cfg, setter=lambda p: True, rng=random.Random(3),
            refill_starter=starter))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {}), before)
        self.assertEqual(starter.works, [])

    def test_low_queue_change_schedules_background_refill(self):
        starter = CaptureStarter()
        with self.server_cfg(8) as server:
            self.assertEqual(wp.refill(self.cfg, limit=2,
                                       rng=random.Random(4)), 2)
            # Queue 2 -> apply -> 1, below threshold 2: top-up scheduled.
            self.assertTrue(wp.change_now(
                self.cfg, setter=lambda p: True, refill_starter=starter))
            self.assertEqual(len(starter.works), 1)
            starter.run_all()
            self.assertEqual(len(wp.load_queue()), self.cfg["queue_size"])

    def test_healthy_queue_change_schedules_nothing(self):
        starter = CaptureStarter()
        with self.server_cfg(8) as server:
            self.assertEqual(wp.refill(self.cfg, rng=random.Random(5)), 4)
            self.assertTrue(wp.change_now(
                self.cfg, setter=lambda p: True, refill_starter=starter))
            self.assertEqual(starter.works, [])

    def test_background_refill_single_flight(self):
        starter = CaptureStarter()
        with self.server_cfg(6) as server:
            first = wp.refill_async(self.cfg, starter=starter)
            self.assertIsNotNone(first)
            # Rapid clicks while one refill is scheduled: no parallel run.
            self.assertIsNone(wp.refill_async(self.cfg, starter=starter))
            self.assertIsNone(wp.maybe_refill_async(
                self.cfg, starter=starter))
            self.assertEqual(len(starter.works), 1)
            starter.run_all()  # releases the lock
            self.assertIsNotNone(wp.refill_async(self.cfg, starter=starter))
            starter.run_all()

    def test_refill_fills_to_full_15_in_one_run(self):
        # refill_max_per_run=5 (old config) must not cap recovery at 5.
        self.cfg.update(queue_size=15, refill_max_per_run=5,
                        feed_url="https://example.com/manifest.json")
        jpeg = make_jpeg_bytes()
        candidates = [{
            "id": f"pin{n}", "key": f"pin{n}",
            "url": f"https://example.com/img/pin{n}.jpg",
            "pin_url": f"https://www.pinterest.com/pin/pin{n}/",
            "category": "anime", "tags": [], "source": "anime",
            "width": 1920, "height": 1080, "luminance": 0.2,
        } for n in range(20)]

        def downloader(url, dest):
            dest.write_bytes(jpeg)
            return True

        added = wp.refill(self.cfg, rng=random.Random(6),
                          fetcher=lambda cfg: candidates,
                          downloader=downloader)
        self.assertEqual(added, 15)
        self.assertEqual(len(wp.load_queue()), 15)

    def test_not_for_me_empty_queue_fetches_then_replaces(self):
        starter = CaptureStarter()
        with self.server_cfg(6) as server:
            self.assertEqual(wp.refill(self.cfg, limit=1,
                                       rng=random.Random(7)), 1)
            self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
            blocked_id = wp.read_json(wp.CURRENT_PATH, {})["id"]
            self.assertEqual(wp.load_queue(), [])
            self.assertTrue(wp.not_for_me(
                self.cfg, setter=lambda p: True, try_refill=True,
                rng=random.Random(8), refill_starter=starter))
            current = wp.read_json(wp.CURRENT_PATH, {})
            self.assertNotEqual(current["id"], blocked_id)
            self.assertIn(blocked_id, wp.load_blocklist()["ids"])
            starter.run_all()

    def test_rapid_change_now_clicks_serialise(self):
        starter = CaptureStarter()
        with self.server_cfg(8) as server:
            self.assertEqual(wp.refill(self.cfg, rng=random.Random(9)), 4)
            active = {"now": 0, "max": 0}
            guard = threading.Lock()

            def slow_setter(path):
                with guard:
                    active["now"] += 1
                    active["max"] = max(active["max"], active["now"])
                time.sleep(0.05)
                with guard:
                    active["now"] -= 1
                return True

            results = []
            threads = [threading.Thread(
                target=lambda: results.append(wp.change_now(
                    self.cfg, setter=slow_setter,
                    refill_starter=starter)))
                for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(results, [True] * 4)
            self.assertEqual(active["max"], 1)  # never two applies at once
            starter.run_all()


if __name__ == "__main__":
    unittest.main()
