"""Minimum change interval tests: wallpaper changes ONLY at startup,
never while the PC is on, and only if min_change_interval_hours
(default 6) passed since the last change. Manual Change Now / Not
For Me bypass and reset the timer; Keep/pause always wins."""
import json
import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wallpaper as wp  # noqa: E402
from test_feedback import TempDataMixin  # noqa: E402

T0 = datetime(2026, 12, 19, 9, 0, 0).astimezone()


class IntervalTests(TempDataMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.cfg.update(min_change_interval_hours=6)

    def queue_two(self):
        wp.write_json_atomic(wp.QUEUE_MANIFEST,
                             [self.queue_item("aaa"),
                              self.queue_item("bbb")])

    def logon_apply(self, now_dt):
        """Simulate the logon task (main --apply path)."""
        return wp.apply_next(self.cfg, setter=lambda p: True,
                             now_dt=now_dt, respect_interval=True)

    def test_first_run_no_timestamp_allows_change(self):
        self.queue_two()
        self.assertIsNone(wp.last_changed_at())
        self.assertTrue(wp.change_due(self.cfg, now_dt=T0))
        self.assertTrue(self.logon_apply(T0))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        self.assertEqual(wp.last_changed_at(), T0)

    def test_restart_within_interval_keeps_wallpaper_and_queue(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        queue_before = wp.load_queue()
        for minutes in (5, 60, 5 * 60 + 59):
            now = T0 + timedelta(minutes=minutes)
            self.assertFalse(wp.change_due(self.cfg, now_dt=now))
            self.assertFalse(self.logon_apply(now))
            # Current untouched, queue not consumed/deleted.
            self.assertEqual(
                wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
            self.assertEqual(wp.load_queue(), queue_before)
            self.assertTrue((wp.QUEUE_DIR / "wp-aaa.jpg").exists())
            self.assertTrue((wp.QUEUE_DIR / "wp-bbb.jpg").exists())
            self.assertEqual(wp.last_changed_at(), T0)
        eligible = wp.next_eligible_at(self.cfg, now_dt=T0)
        self.assertEqual(eligible, T0 + timedelta(hours=6))

    def test_logon_after_interval_changes(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        later = T0 + timedelta(hours=6)  # exactly at the interval
        self.assertTrue(wp.change_due(self.cfg, now_dt=later))
        self.assertTrue(self.logon_apply(later))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")
        self.assertEqual(wp.last_changed_at(), later)

    def test_long_session_past_interval_refill_does_not_apply(self):
        # PC stays on for 10 hours: refill runs (every 4h) must never
        # change the wallpaper, even though the interval has passed.
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        cfg = dict(self.cfg, queue_size=1)
        added = wp.refill(cfg, rng=random.Random(1),
                          fetcher=lambda c: [])
        self.assertEqual(added, 0)  # queue full, nothing to do
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        self.assertEqual(wp.last_changed_at(), T0)
        # And a refill that does add to the queue still does not apply.
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [])
        from PIL import Image

        def dl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1920, 1080), (30, 60, 90)).save(dest, "JPEG")
            return True
        pool = [{"id": "ccc", "key": "ccc", "url": "https://i/ccc.jpg",
                 "pin_url": "https://www.pinterest.com/pin/ccc/",
                 "category": "anime", "source": "anime", "width": 1920,
                 "height": 1080, "luminance": 0.2}]
        cfg = dict(self.cfg, queue_size=2)
        self.assertEqual(wp.refill(cfg, rng=random.Random(2),
                                   fetcher=lambda c: pool,
                                   downloader=dl), 1)
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        self.assertEqual(wp.last_changed_at(), T0)

    def test_manual_change_bypasses_and_resets_timer(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [self.queue_item("bbb"),
                                                 self.queue_item("ccc")])
        manual_at = T0 + timedelta(minutes=30)
        # Tray Change Wallpaper Now = force=True.
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True,
                                      force=True, now_dt=manual_at))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")
        self.assertEqual(wp.last_changed_at(), manual_at)
        # Timer reset: a restart 5h after the manual change still keeps.
        self.assertFalse(self.logon_apply(manual_at + timedelta(hours=5)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")

    def test_not_for_me_bypasses_interval_and_resets_timer(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [self.queue_item("bbb")])
        at = T0 + timedelta(minutes=10)
        self.assertTrue(wp.not_for_me(self.cfg, setter=lambda p: True,
                                      now_dt=at))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")
        self.assertEqual(wp.last_changed_at(), at)

    def test_paused_never_changes_even_after_interval(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.keep_current()
        self.assertTrue(wp.is_paused())
        much_later = T0 + timedelta(days=3)
        self.assertFalse(self.logon_apply(much_later))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        # Resume: next startup after the interval changes again.
        wp.set_paused(False)
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [self.queue_item("bbb")])
        self.assertTrue(self.logon_apply(much_later))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")

    def test_interval_zero_disables(self):
        cfg = dict(self.cfg, min_change_interval_hours=0)
        self.queue_two()
        self.assertTrue(wp.apply_next(cfg, setter=lambda p: True,
                                      now_dt=T0, respect_interval=True))
        self.assertTrue(wp.apply_next(
            cfg, setter=lambda p: True,
            now_dt=T0 + timedelta(minutes=1), respect_interval=True))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")
        self.assertIsNone(wp.next_eligible_at(cfg, now_dt=T0))

    def test_corrupt_timestamp_allows_change(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.write_json_atomic(wp.STATE_PATH,
                             {"last_changed_at": "not-a-timestamp"})
        current = wp.read_json(wp.CURRENT_PATH, {})
        current["set_at"] = "garbage"
        wp.write_json_atomic(wp.CURRENT_PATH, current)
        self.assertIsNone(wp.last_changed_at())
        self.assertTrue(self.logon_apply(T0 + timedelta(minutes=5)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")

    def test_future_timestamp_clock_skew_allows_change(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.write_json_atomic(wp.STATE_PATH, {
            "last_changed_at": (T0 + timedelta(days=2)).isoformat()})
        self.assertTrue(wp.change_due(self.cfg, now_dt=T0))
        self.assertTrue(self.logon_apply(T0 + timedelta(minutes=5)))

    def test_legacy_set_at_fallback(self):
        # Upgrade path: no state timestamp, only current.json set_at.
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.write_json_atomic(wp.STATE_PATH, {})
        self.assertEqual(wp.last_changed_at(), T0)
        self.assertFalse(self.logon_apply(T0 + timedelta(hours=1)))

    def test_config_interval_string_number_tolerant(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            for raw, expected in (('"6"', 6.0), (4, 4.0), (4.5, 4.5),
                                  (0, 0.0), ("0", 0.0), (-3, 0.0),
                                  ("soon", 6.0), (None, 6.0)):
                p.write_text(json.dumps(
                    {"min_change_interval_hours": raw}))
                self.assertEqual(
                    wp.load_config(p)["min_change_interval_hours"],
                    expected, raw)
            cfg = wp.load_config(Path("/nonexistent/config.json"))
            self.assertEqual(cfg["min_change_interval_hours"], 6)
            self.assertEqual(cfg["feedback_url"], "")
            self.assertEqual(cfg["feedback_key"], "")
            self.assertFalse(wp.feedback_is_configured(cfg))


if __name__ == "__main__":
    unittest.main()
