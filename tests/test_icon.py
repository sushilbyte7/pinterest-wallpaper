"""App icon tests: taskbar/title-bar/Alt-Tab must show the app icon,
not Python's. Covers the .ico/.png assets, the AppUserModelID, the
pywebview window icon wiring, tray artwork, and the Startup
shortcut IconLocation in install.ps1."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app_ui  # noqa: E402
import tray  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class IconAssetTests(unittest.TestCase):
    def test_ico_exists_with_all_sizes(self):
        from PIL import Image
        self.assertTrue(tray.ICON_ICO.is_file(), tray.ICON_ICO)
        with Image.open(tray.ICON_ICO) as ico:
            sizes = {w for w, _h in ico.ico.sizes()}
        self.assertTrue({16, 24, 32, 48, 64, 128, 256} <= sizes, sizes)

    def test_png_exists_and_is_purple_mark(self):
        from PIL import Image
        self.assertTrue(tray.ICON_PNG.is_file(), tray.ICON_PNG)
        with Image.open(tray.ICON_PNG) as img:
            self.assertEqual(img.size, (256, 256))
            r, g, b, a = img.convert("RGBA").getpixel((128, 20))
        self.assertEqual(a, 255)
        self.assertGreater(b, r)  # purple, not the old red tray mark
        self.assertGreater(r, g)

    def test_tray_icon_uses_app_artwork(self):
        img = tray.make_icon_image(64)
        self.assertEqual(img.size, (64, 64))
        r, g, b, _a = img.getpixel((32, 4))
        self.assertGreater(b, r)


class AppUserModelIdTests(unittest.TestCase):
    def test_noop_off_windows(self):
        with mock.patch.object(tray.sys, "platform", "linux"):
            self.assertFalse(tray.set_app_user_model_id())

    def test_sets_id_on_windows(self):
        calls = []
        fake_ctypes = types.SimpleNamespace(
            windll=types.SimpleNamespace(
                shell32=types.SimpleNamespace(
                    SetCurrentProcessExplicitAppUserModelID=(
                        lambda app_id: calls.append(app_id) or 0))))
        with mock.patch.object(tray.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            self.assertTrue(tray.set_app_user_model_id())
        self.assertEqual(calls, [tray.APP_USER_MODEL_ID])

    def test_failure_never_blocks_startup(self):
        with mock.patch.object(tray.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"ctypes": None}):
            self.assertFalse(tray.set_app_user_model_id())


class WindowIconWiringTests(unittest.TestCase):
    def test_run_sets_app_id_and_passes_icon_to_webview(self):
        events = []
        fake_webview = types.SimpleNamespace(
            create_window=lambda *a, **k: events.append(
                ("create", a, k)) or object(),
            start=lambda **k: events.append(("start", k)))
        guard = mock.Mock()
        guard.acquire.return_value = True
        with mock.patch.object(
                tray, "set_app_user_model_id",
                side_effect=lambda: events.append(("appid",))), \
                mock.patch.object(tray, "SingleInstance",
                                  return_value=guard), \
                mock.patch.dict(sys.modules, {"webview": fake_webview}):
            self.assertEqual(app_ui.run(), 0)
        self.assertEqual(events[0], ("appid",))  # before window creation
        start_kwargs = events[-1][1]
        self.assertEqual(start_kwargs.get("icon"), str(tray.ICON_ICO))

    def test_installer_shortcut_uses_app_icon(self):
        text = (ROOT / "install.ps1").read_text(encoding="utf-8")
        self.assertIn('Join-Path $here "assets\\app-icon.ico"', text)
        self.assertIn('$shortcut.IconLocation = "$appIcon,0"', text)


if __name__ == "__main__":
    unittest.main()
