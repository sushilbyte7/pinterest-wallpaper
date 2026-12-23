"""Pre-logon apply tests: the SYSTEM boot task (--preapply) must set
the wallpaper BEFORE sign-in so the change is never seen, while every
existing rule still holds - minimum interval, pause/Keep wins, never
change while the user is signed in (sleep wake / fast sign-in),
logon --apply stays an idempotent fallback, queue/history/delete-used
behave exactly like a logon apply.

The Windows registry is faked (in-memory winreg stand-in) so the hive
load/write/unload and TranscodedWallpaper cache logic run for real
on any OS. What only a real Windows PC can prove: that Explorer at
sign-in shows the pre-set image (registry + cache) with no visible
change, and that the boot/resume triggers fire before sign-in."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wallpaper as wp  # noqa: E402
from test_feedback import TempDataMixin  # noqa: E402

T0 = datetime(2026, 12, 20, 9, 0, 0).astimezone()
SID = "S-1-5-21-111-222-333-1001"
USER = "DESKTOP-TEST\\user"


class FakeKey:
    def __init__(self, reg, path):
        self.reg, self.path = reg, path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWinreg:
    """Minimal winreg: dict of (hive_root, subkey) -> {name: value}.
    HKEY_USERS roots are SID / loaded-hive names; LoadKey records the
    NTUSER.DAT path and makes the hive appear, UnLoadKey removes it
    (values under it are kept in `persisted` for assertions)."""
    HKEY_USERS = "HKU"
    HKEY_LOCAL_MACHINE = "HKLM"
    REG_SZ = 1
    KEY_SET_VALUE = 0x0002
    KEY_QUERY_VALUE = 0x0001

    def __init__(self, loaded_sids=(), profile_path=None):
        self.values = {}          # (root, subkey, name) -> value
        self.loaded = set(loaded_sids)
        self.load_calls = []
        self.unload_calls = []
        self.fail_writes = False
        if profile_path is not None:
            self.values[("HKLM",
                         "SOFTWARE\\Microsoft\\Windows NT\\"
                         f"CurrentVersion\\ProfileList\\{SID}",
                         "ProfileImagePath")] = str(profile_path)

    def _root_of(self, key):
        return key.path[0] if isinstance(key, FakeKey) else key

    def OpenKey(self, key, subkey, reserved=0, access=0):
        if key == self.HKEY_USERS and subkey not in self.loaded:
            raise OSError(f"hive not loaded: {subkey}")
        if isinstance(key, FakeKey):
            return FakeKey(self, key.path + (subkey,))
        if key == self.HKEY_USERS:
            return FakeKey(self, (subkey,))  # hive root = SID/name
        return FakeKey(self, (key, subkey))

    def CreateKeyEx(self, key, subkey, reserved=0, access=0):
        return FakeKey(self, key.path + (subkey,))

    def SetValueEx(self, key, name, reserved, type_, value):
        if self.fail_writes:
            raise OSError("simulated registry write failure")
        root, subkey = key.path[0], key.path[1]
        self.values[(root, subkey, name)] = value

    def QueryValueEx(self, key, name):
        root, subkey = key.path[0], key.path[1]
        try:
            return self.values[(root, subkey, name)], self.REG_SZ
        except KeyError:
            raise OSError(f"no value {name}") from None

    def LoadKey(self, key, subkey, filename):
        self.load_calls.append((subkey, filename))
        self.loaded.add(subkey)

    def UnLoadKey(self, key, subkey):
        self.unload_calls.append(subkey)
        self.loaded.discard(subkey)

    def CloseKey(self, key):
        pass

    def FlushKey(self, key):
        pass

    def desktop(self, root):
        return {name: value for (r, sub, name), value
                in self.values.items()
                if r == root and sub == "Control Panel\\Desktop"}


class PreapplyTests(TempDataMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.cfg.update(min_change_interval_hours=6)
        self.profile = Path(self.tmp.name) / "profile"
        (self.profile / "AppData" / "Roaming" / "Microsoft"
         / "Windows" / "Themes" / "CachedFiles").mkdir(parents=True)
        (self.profile / "NTUSER.DAT").write_bytes(b"hive")
        self.themes = (self.profile / "AppData" / "Roaming"
                       / "Microsoft" / "Windows" / "Themes")
        (self.themes / "TranscodedWallpaper").write_bytes(b"OLD")
        (self.themes / "CachedFiles" / "CachedImage_1920_1080.jpg") \
            .write_bytes(b"OLD-CACHED")

    def queue_two(self):
        wp.write_json_atomic(wp.QUEUE_MANIFEST,
                             [self.queue_item("aaa"),
                              self.queue_item("bbb")])

    def preapply(self, now_dt, signed_in=False, setter=None):
        return wp.preapply_next(
            self.cfg, sid=SID, user_name=USER,
            profile_path=self.profile,
            setter=setter or (lambda p: True),
            signed_in_checker=lambda name: signed_in,
            now_dt=now_dt)

    def logon_apply(self, now_dt):
        return wp.apply_next(self.cfg, setter=lambda p: True,
                             now_dt=now_dt, respect_interval=True)

    # -- decision logic -------------------------------------------------
    def test_due_and_signed_out_changes_and_logon_noops(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))          # aaa shown
        boot = T0 + timedelta(hours=7)                  # next morning
        self.assertTrue(self.preapply(boot))            # bbb pre-set
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")
        self.assertEqual(wp.last_changed_at(), boot)
        self.assertFalse((wp.QUEUE_DIR / "wp-aaa.jpg").exists(),
                         "previous file deleted after preapply")
        self.assertEqual(wp.load_queue(), [])
        # Logon fallback a minute later: idempotent no-op.
        self.assertFalse(self.logon_apply(boot + timedelta(minutes=1)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")

    def test_within_interval_boot_keeps_everything(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        queue_before = wp.load_queue()
        for minutes in (5, 359):  # quick restarts
            self.assertFalse(
                self.preapply(T0 + timedelta(minutes=minutes)))
            self.assertEqual(wp.load_queue(), queue_before)
            self.assertEqual(
                wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
            self.assertTrue((wp.QUEUE_DIR / "wp-bbb.jpg").exists())

    def test_signed_in_never_changes_sleep_wake(self):
        # Slept 10 hours, wakes with session alive: interval passed
        # but the user would SEE the change -> must not happen.
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        self.assertFalse(self.preapply(T0 + timedelta(hours=10),
                                       signed_in=True))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        self.assertEqual(len(wp.load_queue()), 1)

    def test_unknown_signin_state_skips(self):
        self.queue_two()
        self.assertFalse(self.preapply(T0, signed_in=None))
        self.assertEqual(len(wp.load_queue()), 2)

    def test_paused_never_preapplies(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.keep_current()
        self.assertFalse(self.preapply(T0 + timedelta(days=2)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")

    def test_setter_failure_requeues_for_logon_fallback(self):
        self.queue_two()
        self.assertFalse(self.preapply(T0, setter=lambda p: False))
        self.assertEqual([i["id"] for i in wp.load_queue()],
                         ["aaa", "bbb"])
        # Logon fallback then applies visibly, as before this feature.
        self.assertTrue(self.logon_apply(T0 + timedelta(minutes=1)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")

    def test_double_boot_trigger_applies_once(self):
        # AtStartup + resume event both fire: second run no-ops.
        self.queue_two()
        self.assertTrue(self.preapply(T0))
        self.assertFalse(self.preapply(T0 + timedelta(seconds=30)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        self.assertEqual(len(wp.load_queue()), 1)

    def test_empty_queue_keeps_current(self):
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [])
        self.assertFalse(self.preapply(T0 + timedelta(hours=7)))
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")

    # -- registry + cache setter ---------------------------------------
    def test_setter_loads_hive_writes_values_and_cache(self):
        image = wp.QUEUE_DIR / "wp-aaa.jpg"
        image.write_bytes(b"NEW-IMAGE-BYTES")
        reg = FakeWinreg()
        self.assertTrue(wp.set_wallpaper_prelogon(
            image, SID, self.profile, winreg_module=reg))
        self.assertEqual(len(reg.load_calls), 1)
        self.assertTrue(reg.load_calls[0][1].endswith("NTUSER.DAT"))
        self.assertEqual(reg.unload_calls, [reg.load_calls[0][0]])
        root = reg.load_calls[0][0]
        desktop = reg.desktop(root)
        self.assertEqual(desktop["Wallpaper"], str(image.resolve()))
        self.assertEqual(desktop["WallpaperStyle"], "10")  # fill
        self.assertEqual(desktop["TileWallpaper"], "0")
        # Cache now holds the new image; stale cached copies cleared.
        self.assertEqual(
            (self.themes / "TranscodedWallpaper").read_bytes(),
            b"NEW-IMAGE-BYTES")
        self.assertEqual(list((self.themes / "CachedFiles").iterdir()),
                         [])

    def test_setter_uses_loaded_hive_and_preserves_style(self):
        image = wp.QUEUE_DIR / "wp-aaa.jpg"
        image.write_bytes(b"NEW")
        reg = FakeWinreg(loaded_sids={SID})
        reg.values[(SID, "Control Panel\\Desktop",
                    "WallpaperStyle")] = "6"   # user chose Fit
        reg.values[(SID, "Control Panel\\Desktop",
                    "TileWallpaper")] = "0"
        self.assertTrue(wp.set_wallpaper_prelogon(
            image, SID, self.profile, winreg_module=reg))
        self.assertEqual(reg.load_calls, [])       # no hive load
        self.assertEqual(reg.unload_calls, [])     # and no unload
        desktop = reg.desktop(SID)
        self.assertEqual(desktop["Wallpaper"], str(image.resolve()))
        self.assertEqual(desktop["WallpaperStyle"], "6")  # preserved

    def test_setter_registry_failure_returns_false_and_unloads(self):
        image = wp.QUEUE_DIR / "wp-aaa.jpg"
        image.write_bytes(b"NEW")
        reg = FakeWinreg()
        reg.fail_writes = True
        self.assertFalse(wp.set_wallpaper_prelogon(
            image, SID, self.profile, winreg_module=reg))
        self.assertEqual(len(reg.unload_calls), 1,
                         "hive unloaded even on failure")
        self.assertEqual(
            (self.themes / "TranscodedWallpaper").read_bytes(), b"OLD",
            "cache untouched when registry write failed")

    def test_setter_missing_ntuser_returns_false(self):
        (self.profile / "NTUSER.DAT").unlink()
        image = wp.QUEUE_DIR / "wp-aaa.jpg"
        image.write_bytes(b"NEW")
        self.assertFalse(wp.set_wallpaper_prelogon(
            image, SID, self.profile, winreg_module=FakeWinreg()))

    def test_profile_path_from_registry(self):
        reg = FakeWinreg(profile_path=self.profile)
        self.assertEqual(wp.profile_path_for_sid(SID, reg), self.profile)
        self.assertIsNone(wp.profile_path_for_sid("S-1-5-21-x", reg))

    def test_preapply_end_to_end_with_fake_registry(self):
        # Full path: due + signed out -> hive + cache + state, then
        # logon fallback no-ops.
        self.queue_two()
        self.assertTrue(self.logon_apply(T0))
        reg = FakeWinreg()
        boot = T0 + timedelta(hours=8)
        changed = wp.preapply_next(
            self.cfg, sid=SID, user_name=USER,
            profile_path=self.profile,
            setter=lambda p: wp.set_wallpaper_prelogon(
                p, SID, self.profile, winreg_module=reg),
            signed_in_checker=lambda name: False, now_dt=boot)
        self.assertTrue(changed)
        root = reg.load_calls[0][0]
        self.assertTrue(reg.desktop(root)["Wallpaper"]
                        .endswith("wp-bbb.jpg"))
        self.assertEqual(
            (self.themes / "TranscodedWallpaper").read_bytes(),
            b"x" * 1000)
        self.assertFalse(self.logon_apply(boot + timedelta(minutes=2)))


if __name__ == "__main__":
    unittest.main()
