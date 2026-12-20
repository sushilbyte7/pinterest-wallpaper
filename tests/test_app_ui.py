"""App window tests (headless): settings validation/save round-trip,
keywords add/remove + local-only feedback record, bridge actions
sharing tray.dispatch paths, state building, single-instance focus
logic, and packaging of the pywebview UI + bundled fonts."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app_ui  # noqa: E402
import tray  # noqa: E402
import wallpaper as wp  # noqa: E402
from test_feedback import TempDataMixin  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class SettingsTests(TempDataMixin, unittest.TestCase):
    def write_config(self, data):
        wp.CONFIG_PATH.write_text(json.dumps(data))

    def test_save_round_trip_preserves_other_keys(self):
        self.write_config({"feed_url": "https://example.com/m.json",
                           "custom_key": {"keep": [1, 2]},
                           "keywords": ["anime"]})
        ok, msg = app_ui.save_settings({
            "min_change_interval_hours": "4.5",
            "day_night_enabled": False,
            "day_start_hour": "6", "night_start_hour": 20})
        self.assertTrue(ok, msg)
        saved = json.loads(wp.CONFIG_PATH.read_text())
        self.assertEqual(saved["feed_url"], "https://example.com/m.json")
        self.assertEqual(saved["custom_key"], {"keep": [1, 2]})
        self.assertEqual(saved["keywords"], ["anime"])
        self.assertEqual(saved["min_change_interval_hours"], 4.5)
        self.assertFalse(saved["day_night_enabled"])
        self.assertEqual((saved["day_start_hour"],
                          saved["night_start_hour"]), (6, 20))
        cfg = wp.load_config()
        self.assertEqual(cfg["min_change_interval_hours"], 4.5)

    def test_invalid_values_rejected_config_untouched(self):
        self.write_config({"keywords": ["anime"],
                           "min_change_interval_hours": 6})
        before = wp.CONFIG_PATH.read_text()
        for bad in ({"min_change_interval_hours": "soon"},
                    {"min_change_interval_hours": -1},
                    {"min_change_interval_hours": 9999},
                    {"day_start_hour": 24},
                    {"night_start_hour": "late"},
                    {"day_start_hour": 7.5},
                    {"keywords": ["x" * 61]},
                    {"keywords": [f"k{i}" for i in range(31)]}):
            ok, msg = app_ui.save_settings(bad)
            self.assertFalse(ok, bad)
            self.assertTrue(msg)
            self.assertEqual(wp.CONFIG_PATH.read_text(), before)

    def test_corrupt_config_never_overwritten(self):
        wp.CONFIG_PATH.write_text("{corrupt json")
        ok, msg = app_ui.save_settings({"min_change_interval_hours": 4})
        self.assertFalse(ok)
        self.assertIn("could not be read", msg)
        self.assertEqual(wp.CONFIG_PATH.read_text(), "{corrupt json")

    def test_keywords_add_remove_and_local_only_record(self):
        self.write_config({"keywords": ["anime", "cars"],
                           "feedback_url": "https://feedback.example/h"})
        ok, _ = app_ui.add_keyword("Dark City")
        self.assertTrue(ok)
        self.assertEqual(wp.load_config()["keywords"],
                         ["anime", "cars", "Dark City"])
        # Recorded locally; server only accepts like/dislike, so it is
        # local_only and never counts as pending / never POSTed.
        entries = wp.load_feedback_queue()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["type"], "keywords")
        self.assertEqual(entries[0]["keywords"],
                         ["anime", "cars", "Dark City"])
        self.assertTrue(entries[0]["local_only"])
        self.assertEqual(wp.pending_feedback_count(), 0)
        sent = wp.send_pending_feedback(
            dict(self.cfg, feedback_url="https://feedback.example/h"),
            opener=lambda r, timeout=None: (_ for _ in ()).throw(
                AssertionError("keywords must never be POSTed")))
        self.assertEqual(sent, 0)
        # Duplicate (case-insensitive) and missing removals are friendly.
        self.assertFalse(app_ui.add_keyword("dark city")[0])
        self.assertFalse(app_ui.remove_keyword("nature")[0])
        ok, _ = app_ui.remove_keyword("CARS")
        self.assertTrue(ok)
        self.assertEqual(wp.load_config()["keywords"],
                         ["anime", "Dark City"])


class BridgeTests(TempDataMixin, unittest.TestCase):
    def test_actions_share_tray_dispatch_paths(self):
        calls = []

        def fake_dispatch(action):
            calls.append(action)
            return True, f"did {action}"
        api = app_ui.WallpaperApi(dispatch=fake_dispatch,
                                  state_builder=lambda: {"s": 1})
        for method, action in ((api.like, "like"),
                               (api.not_for_me, "not_for_me"),
                               (api.keep, "keep"),
                               (api.change_now, "change"),
                               (api.resume, "resume"),
                               (api.open_pin, "open_pin"),
                               (api.open_favorites, "favorites")):
            result = method()
            self.assertTrue(result["ok"])
            self.assertEqual(result["state"], {"s": 1})
        self.assertEqual(calls, ["like", "not_for_me", "keep", "change",
                                 "resume", "open_pin", "favorites"])
        # The real default dispatch is tray.dispatch itself.
        self.assertIs(app_ui.WallpaperApi()._dispatch, tray.dispatch)

    def test_bridge_settings_and_keywords(self):
        wp.CONFIG_PATH.write_text(json.dumps({"keywords": ["anime"]}))
        api = app_ui.WallpaperApi(state_builder=lambda: app_ui.build_state())
        result = api.add_keyword("cars")
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"]["keywords"], ["anime", "cars"])
        result = api.save_settings({"min_change_interval_hours": "0"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"]["min_change_interval_hours"], 0)
        result = api.save_settings({"min_change_interval_hours": "nope"})
        self.assertFalse(result["ok"])
        self.assertIn("number of hours", result["message"])

    def test_build_state_shape_and_previews(self):
        from PIL import Image
        item = self.queue_item("aaa", category="cars")
        Image.new("RGB", (640, 360), (20, 40, 80)).save(
            wp.QUEUE_DIR / item["file"], "JPEG")
        nxt = self.queue_item("bbb", category="anime")
        Image.new("RGB", (640, 360), (80, 40, 20)).save(
            wp.QUEUE_DIR / nxt["file"], "JPEG")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [item, nxt])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        state = app_ui.build_state(self.cfg)
        self.assertTrue(state["current"]["has_wallpaper"])
        self.assertEqual(state["current"]["category"], "cars")
        self.assertTrue(state["current"]["preview"].startswith(
            "data:image/jpeg;base64,"))
        self.assertEqual(state["queue_count"], 1)
        self.assertTrue(state["queue"][0]["thumb"].startswith(
            "data:image/jpeg;base64,"))
        self.assertFalse(state["paused"])
        self.assertEqual(state["keywords"], [])
        json.dumps(state)  # must be bridge-serialisable


class SingleInstanceFocusTests(TempDataMixin, unittest.TestCase):
    def test_focus_request_round_trip(self):
        started = time.time()
        self.assertFalse(app_ui.consume_focus_request(started))
        app_ui.request_focus()
        self.assertTrue(app_ui.consume_focus_request(started))
        self.assertFalse(app_ui.consume_focus_request(started))  # once

    def test_app_lock_second_acquire_fails(self):
        lock = wp.DATA_DIR / "app.lock"
        first = tray.SingleInstance(lock_path=lock,
                                    mutex_name=app_ui.APP_MUTEX_NAME)
        second = tray.SingleInstance(lock_path=lock,
                                     mutex_name=app_ui.APP_MUTEX_NAME)
        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())
        first.release()
        self.assertTrue(second.acquire())
        second.release()


class PackagingTests(unittest.TestCase):
    def test_ui_assets_and_fonts_bundled(self):
        index = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for name in ("zodiak-700.woff2", "mona-sans-variable.woff2"):
            font = ROOT / "ui" / "fonts" / name
            # Fonts are not stored in the public repo (see TYPOGRAPHY.md);
            # when present locally they must be real files.
            if font.exists():
                self.assertGreater(font.stat().st_size, 5000, name)
            self.assertIn(name, index)
        # No external requests from the window (offline-safe).
        self.assertNotIn("https://", index)
        self.assertNotIn("http://", index)
        self.assertIn("prefers-reduced-motion", index)
        self.assertIn("--r-inner: calc(var(--r-card)", index)

    def test_requirements_pywebview_pillow_pin_kept(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("pywebview>=5,<7", req)
        self.assertIn("Pillow>=10,<12", req)
        self.assertIn("pystray", req)

    def test_tray_menu_open_app_first_and_dispatch(self):
        labels = [e["label"] for e in tray.menu_spec(paused=False)]
        self.assertEqual(labels[0], "Open Wallpaper App")
        calls = []
        ok, msg = tray.dispatch(
            "open_app", cfg={},
            deps={"launch_app": lambda: calls.append(1) or True})
        self.assertTrue(ok)
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
