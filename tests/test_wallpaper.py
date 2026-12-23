"""Unit tests (run: python -m unittest discover -s tests -v).

Windows-only parts (wallpaper setting, Task Scheduler) are faked/guarded;
everything else runs on Linux with local fixtures. The feed is Muse's
curated manifest.json: {items: [{id, image_url, pin_url, category,
luminance, width, height}]}.
"""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wallpaper as wp  # noqa: E402


def cand(url, w, h, pin="1", luminance=None):
    return {"id": pin, "key": pin, "url": url,
            "pin_url": f"https://www.pinterest.com/pin/{pin}/",
            "category": "anime", "width": w, "height": h,
            "luminance": luminance, "source": "anime"}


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
        self.cfg = dict(wp.DEFAULT_CONFIG,
                        feed_url="FEED_URL_TO_BE_SET",
                        feedback_url="FEEDBACK_URL_TO_BE_SET",
                        feedback_key="")

    def tearDown(self):
        (wp.DATA_DIR, wp.QUEUE_DIR, wp.QUEUE_MANIFEST,
         wp.CURRENT_PATH, wp.HISTORY_PATH, wp.LOCK_PATH,
         wp.STATE_PATH, wp.BLOCKLIST_PATH, wp.FAVORITES_DIR,
                       wp.FEEDBACK_QUEUE_PATH, wp.FEEDBACK_HISTORY_PATH) = self._saved
        self.tmp.cleanup()

    def queue_item(self, key, size=1000, pin_id=None, luminance=None):
        name = f"wp-{key}.jpg"
        (wp.QUEUE_DIR / name).write_bytes(b"x" * size)
        return {"id": key, "key": key, "pin_id": pin_id or key,
                "pin_url": f"https://www.pinterest.com/pin/{pin_id or key}/",
                "url": f"https://i/{key}.jpg", "category": "anime",
                "source": "anime", "width": 1920, "height": 1080,
                "luminance": luminance, "file": name}


class ConfigTests(unittest.TestCase):
    def test_defaults_live_feed_and_keywords(self):
        cfg = wp.load_config(Path("/nonexistent/config.json"))
        self.assertEqual(cfg["queue_size"], 15)
        self.assertEqual(cfg["feed_url"], "")
        self.assertEqual(cfg["feedback_url"], "")
        self.assertEqual(cfg["feedback_key"], "")
        self.assertFalse(wp.feed_is_configured(cfg))
        self.assertFalse(wp.feedback_is_configured(cfg))
        self.assertEqual(cfg["keywords"], [])

    def test_user_config_merges_and_validates(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps({
                "feed_url": " https://example.com/manifest.json ",
                "keywords": ["cars", " "], "queue_size": "10"}))
            cfg = wp.load_config(p)
            self.assertEqual(cfg["feed_url"],
                             "https://example.com/manifest.json")
            self.assertTrue(wp.feed_is_configured(cfg))
            self.assertEqual(cfg["keywords"], ["cars"])
            self.assertEqual(cfg["queue_size"], 10)

    def test_broken_config_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text("{not json")
            self.assertEqual(wp.load_config(p)["queue_size"], 15)

    def test_old_pinterest_config_ignored_gracefully(self):
        # Pre-feed config: boards/cookies/weights, no feed_url.
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps({
                "boards": ["https://www.pinterest.com/example/wallpaper/"],
                "keywords": ["wallpaper 4K", "anime wallpapers 4K"],
                "board_weight": 1, "cookies_from_browser": "brave",
                "candidates_per_source": 60, "queue_size": 15}))
            cfg = wp.load_config(p)
            self.assertEqual(cfg["feed_url"], "")
            for legacy in ("boards", "board_weight", "cookies_from_browser",
                           "candidates_per_source"):
                self.assertNotIn(legacy, cfg)
            self.assertEqual(cfg["keywords"],
                             ["wallpaper 4K", "anime wallpapers 4K"])

    def test_config_string_vs_list_and_bad_feed_url(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps({"keywords": "cars",
                                     "feed_url": 12345}))
            cfg = wp.load_config(p)
            self.assertEqual(cfg["keywords"], ["cars"])  # not ['c','a',...]
            self.assertEqual(cfg["feed_url"], "FEED_URL_TO_BE_SET")
            p.write_text(json.dumps({"keywords": {"nope": 1}}))
            self.assertEqual(wp.load_config(p)["keywords"], [])


class FeedParseTests(unittest.TestCase):
    def test_parse_manifest_items(self):
        payload = {"items": [
            {"id": "pin1", "image_url": "https://i.pinimg.com/a.jpg",
             "pin_url": "https://www.pinterest.com/pin/111/",
             "category": "anime", "luminance": 0.2,
             "width": 1920, "height": 1080},
            {"id": 222, "image_url": "/img/b.jpg",  # relative + numeric id
             "pin_url": "not a url", "category": "cars",
             "luminance": 200, "width": "2560", "height": "1440"},
            {"id": "pin1", "image_url": "https://i.pinimg.com/dup.jpg"},
            {"id": "", "image_url": "https://i.pinimg.com/noid.jpg"},
            {"id": "bad", "image_url": "ftp://example.com/x.jpg"},
            {"id": "bad2"},
            "junk",
        ]}
        out = wp.parse_feed(payload, base_url="https://feed.example/manifest.json")
        self.assertEqual([c["id"] for c in out], ["pin1", "222"])
        self.assertEqual(out[0]["key"], "pin1")
        self.assertEqual(out[0]["pin_url"],
                         "https://www.pinterest.com/pin/111/")
        self.assertEqual(out[0]["luminance"], 0.2)
        self.assertEqual(out[1]["url"], "https://feed.example/img/b.jpg")
        self.assertEqual(out[1]["pin_url"], "")       # invalid pin dropped
        self.assertAlmostEqual(out[1]["luminance"], 200 / 255, places=3)
        self.assertEqual((out[1]["width"], out[1]["height"]), (2560, 1440))

    def test_parse_bare_list_and_garbage(self):
        out = wp.parse_feed([{"id": "a", "image_url": "https://i/a.jpg"}])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["width"], 0)           # unknown dims kept
        self.assertIsNone(out[0]["luminance"])
        for garbage in (None, 42, "x", {"items": "nope"}, {"other": []}):
            self.assertEqual(wp.parse_feed(garbage), [])

    def test_fetch_feed_placeholder_and_bad_scheme_no_network(self):
        cfg = dict(wp.DEFAULT_CONFIG, feed_url="FEED_URL_TO_BE_SET")
        self.assertEqual(wp.fetch_feed(cfg), [])
        cfg["feed_url"] = "http://example.com/manifest.json"  # not https
        self.assertEqual(wp.fetch_feed(cfg), [])
        cfg["feed_url"] = ""
        self.assertEqual(wp.fetch_feed(cfg), [])

    def test_fetch_feed_offline_returns_empty(self):
        cfg = dict(wp.DEFAULT_CONFIG,
                   feed_url="https://feed.invalid/manifest.json")

        def boom(request, timeout=None):
            raise OSError("offline")
        self.assertEqual(wp.fetch_feed(cfg, opener=boom), [])


class RankTests(unittest.TestCase):
    def test_rank_prefers_big_landscape_and_skips_seen(self):
        cfg = dict(wp.DEFAULT_CONFIG)
        cands = [cand("https://i/small.jpg", 1200, 675, pin="small"),
                 cand("https://i/big.jpg", 2560, 1440, pin="big"),
                 cand("https://i/portrait.jpg", 1080, 1920, pin="portrait"),
                 cand("https://i/tiny.jpg", 800, 450, pin="tiny"),
                 cand("https://i/seen.jpg", 3840, 2160, pin="seen"),
                 cand("https://i/unknown.jpg", 0, 0, pin="unknown")]
        ranked = wp.rank_candidates(cands, cfg, {"seen"}, random.Random(1))
        ids = [c["id"] for c in ranked]
        self.assertEqual(ids[0], "big")          # best tier first
        self.assertIn("small", ids)              # fallback tier ok
        self.assertEqual(ids[-1], "unknown")     # unknown dims last
        self.assertNotIn("portrait", ids)        # landscape only
        self.assertNotIn("tiny", ids)            # below fallback
        self.assertNotIn("seen", ids)            # history excluded by id


class ApplyTests(TempDataMixin, unittest.TestCase):
    def test_apply_deletes_previous_only_after_success(self):
        first, second = self.queue_item("aaa"), self.queue_item("bbb")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [first, second])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        self.assertTrue((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
        self.assertEqual([i["key"] for i in wp.load_queue()], ["bbb"])
        self.assertEqual(wp.load_history(), ["aaa"])  # history by feed id
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        self.assertFalse((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
        self.assertTrue((wp.QUEUE_DIR / "wp-bbb.jpg").exists())
        self.assertEqual(wp.load_history(), ["aaa", "bbb"])
        current = wp.read_json(wp.CURRENT_PATH, {})
        self.assertEqual(current["id"], "bbb")
        self.assertEqual(current["pin_url"],
                         "https://www.pinterest.com/pin/bbb/")

    def test_apply_failure_keeps_current_and_requeues(self):
        first, second = self.queue_item("aaa"), self.queue_item("bbb")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [first, second])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        self.assertFalse(wp.apply_next(self.cfg, setter=lambda p: False))
        self.assertTrue((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
        self.assertTrue((wp.QUEUE_DIR / "wp-bbb.jpg").exists())
        self.assertEqual([i["key"] for i in wp.load_queue()], ["bbb"])
        self.assertEqual(wp.load_history(), ["aaa"])

    def test_apply_empty_queue_keeps_current(self):
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [])
        self.assertFalse(wp.apply_next(self.cfg, setter=lambda p: True))


class RefillTests(TempDataMixin, unittest.TestCase):
    def fake_fetcher(self, pool):
        return lambda cfg: list(pool)

    def fake_downloader(self, url, dest):
        from PIL import Image
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1920, 1080), (30, 60, 90)).save(dest, "JPEG")
        return True

    def test_refill_tops_up_to_queue_size_and_dedupes(self):
        self.cfg.update(queue_size=3, refill_max_per_run=5,
                        download_pause_seconds=0)
        pool = [cand(f"https://i/{n}.jpg", 1920, 1080, pin=f"id{n}")
                for n in range(6)]
        added = wp.refill(self.cfg, rng=random.Random(2),
                          fetcher=self.fake_fetcher(pool),
                          downloader=self.fake_downloader)
        self.assertEqual(added, 3)
        queue = wp.load_queue()
        self.assertEqual(len(queue), 3)
        self.assertEqual(len(list(wp.QUEUE_DIR.glob("wp-*.jpg"))), 3)
        for item in queue:  # manifest fields carried into the queue
            self.assertEqual(item["id"], item["key"])
            self.assertEqual(item["category"], "anime")
            self.assertTrue(item["pin_url"].startswith(
                "https://www.pinterest.com/pin/"))
        added = wp.refill(self.cfg, rng=random.Random(3),
                          fetcher=self.fake_fetcher(pool),
                          downloader=self.fake_downloader)
        self.assertEqual(added, 0)  # queue full

    def test_refill_fills_to_full_and_respects_history(self):
        # refill_max_per_run is a floor, not a cap (23 Dec 2026 fix):
        # one run fills toward queue_size so an empty queue recovers
        # fully; history IDs still never come back.
        self.cfg.update(queue_size=15, refill_max_per_run=2,
                        download_pause_seconds=0)
        pool = [cand(f"https://i/{n}.jpg", 1920, 1080, pin=f"id{n}")
                for n in range(6)]
        wp.write_json_atomic(wp.HISTORY_PATH, ["id0"])
        added = wp.refill(self.cfg, rng=random.Random(4),
                          fetcher=self.fake_fetcher(pool),
                          downloader=self.fake_downloader)
        self.assertEqual(added, 5)  # all suitable, not capped at 2
        self.assertNotIn("id0", {i["id"] for i in wp.load_queue()})

    def test_refill_placeholder_feed_is_noop(self):
        cfg = dict(self.cfg, feed_url="FEED_URL_TO_BE_SET",
                   feedback_url="FEEDBACK_URL_TO_BE_SET")
        self.assertEqual(wp.refill(cfg), 0)
        self.assertEqual(wp.load_queue(), [])

    def test_refill_uses_manifest_luminance_else_computes(self):
        self.cfg.update(queue_size=2, refill_max_per_run=5,
                        download_pause_seconds=0)
        pool = [cand("https://i/dark.jpg", 1920, 1080, pin="dark",
                     luminance=0.11),
                cand("https://i/light.jpg", 1920, 1080, pin="light")]
        from PIL import Image

        def dl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1920, 1080), (250, 250, 250)).save(dest, "JPEG")
            return True
        self.assertEqual(wp.refill(self.cfg, rng=random.Random(6),
                                   fetcher=self.fake_fetcher(pool),
                                   downloader=dl), 2)
        by_id = {i["id"]: i for i in wp.load_queue()}
        self.assertEqual(by_id["dark"]["luminance"], 0.11)   # from manifest
        self.assertGreater(by_id["light"]["luminance"], 0.9)  # computed

    def test_trim_enforces_count_and_size_caps(self):
        self.cfg.update(queue_size=2, max_queue_mb=300)
        items = [self.queue_item(k) for k in ("a1", "a2", "a3")]
        wp.write_json_atomic(wp.QUEUE_MANIFEST, items)
        with wp.FileLock():
            queue = wp.trim_queue(self.cfg)
        self.assertEqual([i["key"] for i in queue], ["a2", "a3"])
        self.assertFalse((wp.QUEUE_DIR / "wp-a1.jpg").exists())


class ImageVerifyTests(TempDataMixin, unittest.TestCase):
    def make_image(self, name, size):
        from PIL import Image
        p = wp.QUEUE_DIR / name
        Image.new("RGB", size, (10, 20, 30)).save(p)
        return p

    def test_landscape_big_passes_portrait_and_small_fail(self):
        dest = wp.QUEUE_DIR / "out.jpg"
        src = self.make_image("big.png", (1920, 1080))
        self.assertEqual(wp.verify_and_convert(src, dest, self.cfg),
                         (1920, 1080))
        self.assertTrue(dest.exists())
        src = self.make_image("portrait.png", (1080, 1920))
        self.assertIsNone(wp.verify_and_convert(src, dest, self.cfg))
        src = self.make_image("small.png", (800, 450))
        self.assertIsNone(wp.verify_and_convert(src, dest, self.cfg))


class KeepPauseTests(TempDataMixin, unittest.TestCase):
    def test_keep_copies_to_favorites_and_pauses(self):
        first, second = self.queue_item("aaa"), self.queue_item("bbb")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [first, second])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        saved = wp.keep_current()
        self.assertIsNotNone(saved)
        self.assertTrue(saved.exists())
        self.assertEqual(saved.parent, wp.FAVORITES_DIR)
        self.assertTrue(wp.is_paused())
        self.assertFalse(wp.apply_next(self.cfg, setter=lambda p: True))
        self.assertEqual([i["key"] for i in wp.load_queue()], ["bbb"])
        self.assertTrue((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
        wp.set_paused(False)
        self.assertFalse(wp.is_paused())
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        self.assertFalse((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
        self.assertTrue(saved.exists())  # never auto-deleted

    def test_force_apply_while_paused(self):
        first, second = self.queue_item("aaa"), self.queue_item("bbb")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [first, second])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        wp.keep_current()
        self.assertTrue(wp.is_paused())
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True,
                                      force=True))
        self.assertEqual(wp.load_history(), ["aaa", "bbb"])

    def test_keep_without_current_returns_none(self):
        self.assertIsNone(wp.keep_current())
        self.assertFalse(wp.is_paused())


class NotForMeTests(TempDataMixin, unittest.TestCase):
    def test_blocks_replaces_deletes_and_clears_pause(self):
        items = [self.queue_item("aaa", pin_id="p1"),
                 self.queue_item("aaa2", pin_id="p1"),
                 self.queue_item("bbb", pin_id="p2")]
        wp.write_json_atomic(wp.QUEUE_MANIFEST, items)
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        wp.set_paused(True)
        self.assertTrue(wp.not_for_me(self.cfg, setter=lambda p: True))
        blocked = wp.load_blocklist()
        self.assertIn("aaa", blocked["ids"])      # blocked by feed id
        self.assertIn("p1", blocked["pin_ids"])   # legacy pin id too
        self.assertFalse(wp.is_paused())
        self.assertFalse((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
        self.assertFalse((wp.QUEUE_DIR / "wp-aaa2.jpg").exists())
        self.assertTrue((wp.QUEUE_DIR / "wp-bbb.jpg").exists())
        current = wp.read_json(wp.CURRENT_PATH, {})
        self.assertEqual(current["id"], "bbb")

    def test_empty_queue_blocks_but_keeps_current(self):
        wp.write_json_atomic(wp.QUEUE_MANIFEST,
                             [self.queue_item("aaa", pin_id="p1")])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        self.assertFalse(wp.not_for_me(self.cfg, setter=lambda p: True))
        self.assertIn("aaa", wp.load_blocklist()["ids"])
        self.assertTrue((wp.QUEUE_DIR / "wp-aaa.jpg").exists())

    def test_no_current_is_safe(self):
        self.assertFalse(wp.not_for_me(self.cfg, setter=lambda p: True))

    def test_refill_never_queues_blocked_id(self):
        self.cfg.update(queue_size=2, refill_max_per_run=5,
                        download_pause_seconds=0)
        wp.block_wallpaper(item_id="badid")
        pool = [cand("https://i/bad.jpg", 1920, 1080, pin="badid"),
                cand("https://i/good1.jpg", 1920, 1080, pin="g1"),
                cand("https://i/good2.jpg", 1920, 1080, pin="g2")]
        from PIL import Image

        def dl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1920, 1080), (200, 200, 200)).save(dest, "JPEG")
            return True
        added = wp.refill(self.cfg, rng=random.Random(5),
                          fetcher=lambda cfg: list(pool), downloader=dl)
        self.assertEqual(added, 2)
        self.assertNotIn("badid", {i["id"] for i in wp.load_queue()})


class OpenPinTests(TempDataMixin, unittest.TestCase):
    def test_opens_stored_pin_url(self):
        wp.write_json_atomic(wp.QUEUE_MANIFEST,
                             [self.queue_item("aaa", pin_id="p9")])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        opened = []
        self.assertTrue(wp.open_original_pin(
            opener=lambda url: opened.append(url) or True))
        self.assertEqual(opened, ["https://www.pinterest.com/pin/p9/"])

    def test_missing_pin_url_returns_false(self):
        opened = []
        self.assertFalse(wp.open_original_pin(
            opener=lambda url: opened.append(url) or True))
        self.assertEqual(opened, [])


class DayNightTests(TempDataMixin, unittest.TestCase):
    def test_luminance_dark_vs_light(self):
        from PIL import Image
        dark = wp.QUEUE_DIR / "dark.jpg"
        light = wp.QUEUE_DIR / "light.jpg"
        Image.new("RGB", (320, 180), (5, 5, 10)).save(dark)
        Image.new("RGB", (320, 180), (250, 248, 240)).save(light)
        self.assertLess(wp.average_luminance(dark), 0.1)
        self.assertGreater(wp.average_luminance(light), 0.9)
        self.assertIsNone(wp.average_luminance(wp.QUEUE_DIR / "nope.jpg"))

    def test_pick_index_day_light_night_dark(self):
        queue = [self.queue_item("dark", luminance=0.1),
                 self.queue_item("light", luminance=0.9)]
        self.assertEqual(wp.pick_queue_index(queue, self.cfg, hour=12), 1)
        self.assertEqual(wp.pick_queue_index(queue, self.cfg, hour=23), 0)
        self.assertEqual(wp.pick_queue_index(queue, self.cfg, hour=3), 0)
        self.assertEqual(wp.pick_queue_index(queue, self.cfg, hour=7), 1)
        self.assertEqual(wp.pick_queue_index(queue, self.cfg, hour=19), 0)

    def test_pick_fallback_and_disabled(self):
        queue = [self.queue_item("dark", luminance=0.1)]
        self.assertEqual(wp.pick_queue_index(queue, self.cfg, hour=12), 0)
        cfg = dict(self.cfg, day_night_enabled=False)
        queue = [self.queue_item("dark", luminance=0.1),
                 self.queue_item("light", luminance=0.9)]
        self.assertEqual(wp.pick_queue_index(queue, cfg, hour=12), 0)

    def test_apply_respects_day_night(self):
        items = [self.queue_item("dark", luminance=0.1),
                 self.queue_item("light", luminance=0.9)]
        wp.write_json_atomic(wp.QUEUE_MANIFEST, items)
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True,
                                      hour=12))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["key"], "light")
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True,
                                      hour=23))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["key"], "dark")

    def test_config_day_night_defaults_and_validation(self):
        cfg = wp.load_config(Path("/nonexistent/config.json"))
        self.assertTrue(cfg["day_night_enabled"])
        self.assertEqual((cfg["day_start_hour"], cfg["night_start_hour"]),
                         (7, 19))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps({"day_start_hour": 99,
                                     "luminance_threshold": 5,
                                     "day_night_enabled": False}))
            cfg = wp.load_config(p)
            self.assertEqual(cfg["day_start_hour"], 23)
            self.assertEqual(cfg["luminance_threshold"], 1.0)
            self.assertFalse(cfg["day_night_enabled"])


class RobustnessTests(TempDataMixin, unittest.TestCase):
    def test_trim_drops_corrupt_manifest_entries(self):
        good = self.queue_item("good")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [
            {"key": "nofile"}, "junk", 42, None,
            {"file": "../evil.jpg", "key": "evil"},
            {"file": "wp-nokey.jpg"},
            good])
        queue = wp.trim_queue(self.cfg)
        self.assertEqual([i["key"] for i in queue], ["good"])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))

    def test_corrupt_queue_manifest_file(self):
        wp.QUEUE_MANIFEST.write_text("{not json at all")
        self.assertEqual(wp.load_queue(), [])
        self.assertFalse(wp.apply_next(self.cfg, setter=lambda p: True))
        wp.QUEUE_MANIFEST.write_text(json.dumps({"not": "a list"}))
        self.assertEqual(wp.load_queue(), [])

    def test_corrupt_blocklist_and_history_guards(self):
        wp.write_json_atomic(wp.BLOCKLIST_PATH,
                             {"ids": "single-id", "keys": [1, 2]})
        blocked = wp.load_blocklist()
        self.assertEqual(blocked["ids"], ["single-id"])  # not per-char
        self.assertEqual(blocked["keys"], ["1", "2"])
        wp.write_json_atomic(wp.HISTORY_PATH, "one-id")
        self.assertEqual(wp.load_history(), ["one-id"])


if __name__ == "__main__":
    unittest.main()
