"""Tray tests: menu spec, dispatch, single-instance, installer text.

pystray is not required here - tray.py imports it lazily, and the menu
builder is exercised with a fake pystray module.
"""
import inspect
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tray  # noqa: E402
import wallpaper as wp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class MenuSpecTests(unittest.TestCase):
    def test_menu_order_and_labels(self):
        labels = [e["label"] for e in tray.menu_spec(paused=False)]
        self.assertEqual(labels, [
            "Open Wallpaper App", "Change Wallpaper Now",
            "I Like This Wallpaper",
            "Keep This Wallpaper",
            "Resume Wallpaper Changes", "Not For Me", "Open Original Pin",
            "-", "Open Favorites Folder", "Edit Settings",
            "Check for Updates", "-", "Exit",
        ])

    def test_resume_only_enabled_when_paused(self):
        def entry(paused, action):
            return next(e for e in tray.menu_spec(paused)
                        if e["action"] == action)
        self.assertFalse(entry(False, "resume")["enabled"])
        self.assertTrue(entry(True, "resume")["enabled"])
        self.assertTrue(entry(True, "keep")["checked"])
        self.assertFalse(entry(False, "keep")["checked"])


class DispatchTests(unittest.TestCase):
    def deps(self, **over):
        calls = []
        base = {
            "change_now": lambda cfg: calls.append(
                ("change_now",)) or True,
            "like_current": lambda: calls.append(("like",)) or {"verdict": "like"},
            "send_feedback_async": lambda cfg: calls.append(("send_async",)),
            "keep_current": lambda: calls.append(("keep",)) or Path("fav.jpg"),
            "set_paused": lambda p: calls.append(("paused", p)),
            "is_paused": lambda: False,
            "not_for_me": lambda cfg, try_refill=False: calls.append(
                ("not_for_me", try_refill)) or True,
            "open_original_pin": lambda: calls.append(("pin",)) or True,
            "open_path": lambda p: calls.append(("open", str(p))) or True,
            "launch_app": lambda: calls.append(("launch_app",)) or True,
        }
        base.update(over)
        return base, calls

    def test_change_unpauses_then_applies(self):
        deps, calls = self.deps(is_paused=lambda: True)
        ok, msg = tray.dispatch("change", cfg={}, deps=deps)
        self.assertTrue(ok)
        self.assertEqual(calls, [("paused", False), ("change_now",)])
        self.assertIn("New wallpaper", msg)

    def test_change_fetch_failed_message(self):
        # change_now already tried fetching on an empty queue; failure
        # means offline / nothing suitable, current wallpaper kept.
        deps, _ = self.deps(change_now=lambda cfg: False)
        ok, msg = tray.dispatch("change", cfg={}, deps=deps)
        self.assertFalse(ok)
        self.assertIn("internet", msg)
        self.assertIn("kept", msg)

    def test_like_records_feedback_and_sends_async(self):
        deps, calls = self.deps()
        ok, msg = tray.dispatch("like", cfg={}, deps=deps)
        self.assertTrue(ok)
        self.assertIn("Liked", msg)
        self.assertIn("Rotation continues", msg)
        # Feedback only: no keep/pause/apply calls.
        self.assertEqual(calls, [("like",), ("send_async",)])

    def test_like_without_current(self):
        deps, calls = self.deps(like_current=lambda: None)
        ok, msg = tray.dispatch("like", cfg={}, deps=deps)
        self.assertFalse(ok)
        self.assertIn("nothing to like", msg)
        self.assertEqual(calls, [])  # no send attempted

    def test_keep_resume_not_for_me_open_pin(self):
        deps, calls = self.deps()
        self.assertTrue(tray.dispatch("keep", cfg={}, deps=deps)[0])
        self.assertTrue(tray.dispatch("resume", cfg={}, deps=deps)[0])
        ok, msg = tray.dispatch("not_for_me", cfg={}, deps=deps)
        self.assertTrue(ok)
        self.assertIn("dislike", msg)
        self.assertTrue(tray.dispatch("open_pin", cfg={}, deps=deps)[0])
        self.assertEqual(calls, [("keep",), ("send_async",),
                                 ("paused", False),
                                 ("not_for_me", True), ("send_async",),
                                 ("pin",)])

    def test_favorites_and_settings_open_paths(self):
        deps, calls = self.deps()
        with tempfile.TemporaryDirectory() as td:
            saved = wp.FAVORITES_DIR
            wp.FAVORITES_DIR = Path(td) / "Favorites"
            try:
                self.assertTrue(tray.dispatch("favorites", cfg={}, deps=deps)[0])
                self.assertTrue(wp.FAVORITES_DIR.exists())
            finally:
                wp.FAVORITES_DIR = saved
        self.assertTrue(tray.dispatch("settings", cfg={}, deps=deps)[0])
        self.assertTrue(calls[0][1].endswith("Favorites"))
        self.assertTrue(calls[1][1].endswith("config.json"))

    def test_exit_and_unknown(self):
        self.assertEqual(tray.dispatch("exit", cfg={}, deps={}), (True, "exit"))
        self.assertFalse(tray.dispatch("nope", cfg={}, deps={})[0])


class SingleInstanceTests(unittest.TestCase):
    def test_second_acquire_fails_until_release(self):
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "tray.lock"
            first, second = tray.SingleInstance(lock), tray.SingleInstance(lock)
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            first.release()
            self.assertTrue(second.acquire())
            second.release()
            self.assertFalse(lock.exists())


class IconAndStatusTests(unittest.TestCase):
    def test_icon_image(self):
        img = tray.make_icon_image()
        self.assertEqual(img.size, (64, 64))
        self.assertEqual(img.mode, "RGBA")
        small = img.resize((16, 16))
        self.assertEqual(small.size, (16, 16))

    def test_status_text(self):
        with tempfile.TemporaryDirectory() as td:
            saved = (wp.QUEUE_MANIFEST, wp.STATE_PATH,
                     wp.FEEDBACK_QUEUE_PATH)
            wp.QUEUE_MANIFEST = Path(td) / "queue.json"
            wp.STATE_PATH = Path(td) / "state.json"
            wp.FEEDBACK_QUEUE_PATH = Path(td) / "feedback-queue.json"
            try:
                wp.write_json_atomic(wp.QUEUE_MANIFEST, [
                    {"id": f"pin{n}", "key": f"pin{n}",
                     "file": f"wp-pin{n}.jpg"} for n in range(3)])
                wp.write_json_atomic(wp.STATE_PATH, {"paused": True})
                text = tray.status_text()
                wp.write_json_atomic(wp.FEEDBACK_QUEUE_PATH, [
                    {"id": "pin0", "verdict": "like"},
                    {"id": "pin1", "verdict": "dislike"}])
                text_pending = tray.status_text()
            finally:
                (wp.QUEUE_MANIFEST, wp.STATE_PATH,
                 wp.FEEDBACK_QUEUE_PATH) = saved
        self.assertIn("3 wallpaper(s) ready", text)
        self.assertIn("(paused)", text)
        self.assertNotIn("feedback pending", text)
        self.assertIn("2 feedback pending", text_pending)
        self.assertLessEqual(len(text_pending), 127)


def assert_pystray_action(action):
    """Mirror pystray 0.19.5 MenuItem._assert_action: it counts
    co_argcount (defaulted parameters included) and raises ValueError
    when the action callback takes more than 2 parameters. The old
    `lambda icon, item, _action=action: ...` had 3, so real pystray
    raised during menu creation and the tray died silently under
    pythonw - no icon ever appeared. A fake that does not enforce
    this cannot catch that regression."""
    if action is None or not hasattr(action, "__code__"):
        return action
    argcount = action.__code__.co_argcount - (
        1 if inspect.ismethod(action) else 0)
    if argcount > 2:
        raise ValueError(action)
    return action


class FakePystrayMenuTests(unittest.TestCase):
    def test_build_menu_with_fake_pystray(self):
        class FakeItem:
            def __init__(self, text, action, enabled=True, checked=None,
                         default=False):
                self.text = text
                self.action = assert_pystray_action(action)
                self.enabled, self.checked = enabled, checked
                self.default = default

        fake = types.SimpleNamespace(
            MenuItem=FakeItem,
            Menu=type("Menu", (), {
                "SEPARATOR": "SEP",
                "__init__": lambda self, *items: setattr(self, "items", items),
            }),
        )
        clicked = []
        menu = tray.build_menu(fake, clicked.append)
        texts = [getattr(i, "text", i) for i in menu.items]
        self.assertEqual(texts[0], "Open Wallpaper App")
        # Default item = left/double-click opens the app window.
        self.assertTrue(menu.items[0].default)
        self.assertFalse(menu.items[1].default)
        self.assertEqual(texts[-1], "Exit")
        self.assertEqual(texts.count("SEP"), 2)
        # Clicking an item dispatches its action; enabled/checked are
        # callables re-reading paused state.
        menu.items[0].action(None, None)
        self.assertEqual(clicked, ["open_app"])
        menu.items[1].action(None, None)
        self.assertEqual(clicked, ["open_app", "change"])
        like = next(i for i in menu.items
                    if getattr(i, "text", "") == "I Like This Wallpaper")
        like.action(None, None)
        self.assertEqual(clicked, ["open_app", "change", "like"])
        resume = next(i for i in menu.items
                      if getattr(i, "text", "") == "Resume Wallpaper Changes")
        self.assertIn(resume.enabled(resume), (True, False))

    def test_callback_arities_and_every_item_dispatches_its_action(self):
        """Regression: every action callback must take exactly
        (icon, item) and enabled/checked exactly (item) - pystray's
        calling convention - and clicking each item must dispatch
        that item's own action (closure correctness)."""
        class FakeItem:
            def __init__(self, text, action, enabled=True, checked=None,
                         default=False):
                self.text = text
                self.action = assert_pystray_action(action)
                self.enabled, self.checked = enabled, checked
                self.default = default

        fake = types.SimpleNamespace(
            MenuItem=FakeItem,
            Menu=type("Menu", (), {
                "SEPARATOR": "SEP",
                "__init__": lambda self, *items: setattr(self, "items", items),
            }),
        )
        clicked = []
        menu = tray.build_menu(fake, clicked.append)
        spec = [e for e in tray.menu_spec(wp.is_paused())
                if e["action"] is not None]
        items = [i for i in menu.items if i != "SEP"]
        self.assertEqual(len(items), len(spec))
        for item, entry in zip(items, spec):
            self.assertEqual(
                len(inspect.signature(item.action).parameters), 2,
                f"{entry['label']}: action must take exactly (icon, item)")
            self.assertEqual(
                len(inspect.signature(item.enabled).parameters), 1,
                f"{entry['label']}: enabled must take exactly (item)")
            self.assertEqual(
                len(inspect.signature(item.checked).parameters), 1,
                f"{entry['label']}: checked must take exactly (item)")
            # pystray calls enabled/checked with the item only.
            self.assertEqual(item.enabled(item), entry["enabled"])
            self.assertEqual(item.checked(item), entry["checked"])
            item.action(None, item)
        self.assertEqual(clicked, [e["action"] for e in spec])


class TrayRunLoggingTests(unittest.TestCase):
    """run() must leave a log trace at every stage: under pythonw a
    silent crash / never-started tray is otherwise undiagnosable."""

    def _fake_pystray(self, icon_cls):
        class FakeItem:
            def __init__(self, text, action, enabled=True, checked=None,
                         default=False):
                self.text = text
                self.action = assert_pystray_action(action)
                self.enabled, self.checked = enabled, checked
                self.default = default

        return types.SimpleNamespace(
            Icon=icon_cls,
            MenuItem=FakeItem,
            Menu=type("Menu", (), {
                "SEPARATOR": "SEP",
                "__init__": lambda self, *items: setattr(self, "items", items),
            }),
        )

    def _run_with(self, fake):
        old_module = sys.modules.get("pystray")
        old_setup = wp.setup_logging
        old_guard = tray.SingleInstance
        sys.modules["pystray"] = fake
        wp.setup_logging = lambda *a, **k: None
        tray.SingleInstance = lambda: types.SimpleNamespace(
            acquire=lambda: True, release=lambda: None)
        try:
            with self.assertLogs("wallpaper", level="INFO") as logs:
                code = tray.run()
            return code, "\n".join(logs.output)
        finally:
            if old_module is None:
                sys.modules.pop("pystray", None)
            else:
                sys.modules["pystray"] = old_module
            wp.setup_logging = old_setup
            tray.SingleInstance = old_guard

    def test_run_logs_start_and_running(self):
        class FakeIcon:
            def __init__(self, name, image, title, menu=None):
                self.visible = False

            def run(self, setup=None):
                setup(self)

        code, out = self._run_with(self._fake_pystray(FakeIcon))
        self.assertEqual(code, 0)
        self.assertIn("Tray starting", out)
        self.assertIn("Tray icon is running", out)

    def test_run_logs_icon_crash_instead_of_vanishing(self):
        class CrashingIcon:
            def __init__(self, *a, **k):
                raise RuntimeError("boom")

        code, out = self._run_with(self._fake_pystray(CrashingIcon))
        self.assertEqual(code, 1)
        self.assertIn("Tray icon failed to start or crashed", out)
        self.assertIn("RuntimeError: boom", out)


class InstallerTextTests(unittest.TestCase):
    def test_installer_creates_no_desktop_shortcuts(self):
        ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        # The only shortcut created is the Startup-folder tray one:
        # WScript.Shell CreateShortcut into GetFolderPath("Startup"),
        # target pythonw, quoted tray.py argument, package folder as
        # working directory. Nothing goes on the Desktop.
        self.assertIn("WScript.Shell", ps1)
        self.assertIn("CreateShortcut", ps1)
        self.assertIn('GetFolderPath("Startup")', ps1)
        self.assertIn("Pinterest Wallpaper Tray.lnk", ps1)
        self.assertIn("$shortcut.TargetPath = $pythonw", ps1)
        self.assertIn('$shortcut.Arguments = "`"$trayScript`""', ps1)
        self.assertIn("$shortcut.WorkingDirectory = $here", ps1)
        # No tray scheduled task is registered any more (task-launched
        # tray never appeared on a real PC); the legacy one is removed.
        self.assertNotIn(
            'Register-ScheduledTask -TaskName "PinterestWallpaper-Tray"',
            ps1)
        self.assertIn(
            'Unregister-ScheduledTask -TaskName "PinterestWallpaper-Tray"',
            ps1)
        # Old desktop shortcuts are cleaned up on upgrade.
        self.assertIn("Remove-Item", ps1)
        # Tray start is launched directly and VERIFIED (fresh
        # "Tray icon is running" log line / pythonw process), with a
        # clear SUCCESS/FAILURE result - never a silent "Done!".
        self.assertIn("Start-Process -FilePath $pythonw", ps1)
        self.assertIn("Tray icon is running", ps1)
        self.assertIn("SUCCESS: tray icon is running", ps1)
        self.assertIn("FAILURE: the tray icon did not start", ps1)
        self.assertNotIn("Start-ScheduledTask", ps1)

    def test_uninstaller_removes_tray_and_old_shortcuts(self):
        bat = (ROOT / "uninstall.bat").read_text(encoding="utf-8")
        self.assertIn("uninstall.ps1", bat)
        ps1 = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
        for name in ("PinterestWallpaper-Apply", "PinterestWallpaper-Refill",
                     "PinterestWallpaper-Tray", "Keep This Wallpaper",
                     "Not For Me", "Open Original Pin",
                     "Pinterest Wallpaper Tray.lnk",
                     'GetFolderPath("Startup")'):
            self.assertIn(name, ps1)

    def test_requirements_include_pystray(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("pystray", req)
        self.assertIn("Pillow>=10,<12", req)   # pinned: gradio needs <12
        self.assertNotIn("gallery", req.lower())  # feed design: no fetcher


if __name__ == "__main__":
    unittest.main()
