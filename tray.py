#!/usr/bin/env python3
"""
System tray app for the Pinterest Wallpaper Changer (Windows).
Wallpapers come from Muse's curated feed (see wallpaper.py). Menu:
change now / I like this (feedback only, rotation continues) / keep
(save + pause) / resume / not for me (block + dislike feedback) /
open original pin / favorites / settings / exit. Automatic changes
happen only at startup, subject to the minimum change interval;
Change Now and Not For Me here work anytime and reset that timer.

One small icon near the clock; right-click for all actions. No desktop
shortcuts. Started at logon by the "Pinterest Wallpaper Tray"
Startup-folder shortcut (pythonw, so no console window). "Exit" in
the menu stops only
this tray icon - the scheduled apply/refill tasks keep running, so the
wallpaper still changes at startup. Use uninstall.bat to remove all.

The menu/dispatch logic is kept free of pystray imports so it can be
unit-tested headless; pystray is imported lazily in run().
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import updater
import wallpaper as wp

APP_NAME = "Pinterest Wallpaper"
MUTEX_NAME = "PinterestWallpaperTrayMutex"


# --------------------------------------------------------------------------
# single instance
# --------------------------------------------------------------------------
class SingleInstance:
    """Guard so starting the tray twice does not create two icons.

    Windows: named mutex. Other platforms (tests): O_EXCL lock file.
    """

    def __init__(self, lock_path: Path | None = None,
                 mutex_name: str = MUTEX_NAME):
        self.lock_path = lock_path or (wp.DATA_DIR / "tray.lock")
        self.mutex_name = mutex_name
        self._mutex_handle = None
        self._acquired = False

    def acquire(self) -> bool:
        if sys.platform == "win32" and (
                self.mutex_name != MUTEX_NAME
                or self.lock_path == wp.DATA_DIR / "tray.lock"):
            return self._acquire_mutex()
        return self._acquire_file()

    def _acquire_mutex(self) -> bool:
        import ctypes

        # use_last_error + get_last_error: calling GetLastError through
        # ctypes directly is unreliable (ctypes itself may reset it).
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        if not handle:
            return False
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        self._mutex_handle = handle
        self._acquired = True
        return True

    def _acquire_file(self) -> bool:
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        self._acquired = True
        return True

    def release(self) -> None:
        if not self._acquired:
            return
        self._acquired = False
        if self._mutex_handle:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(self._mutex_handle)
            self._mutex_handle = None
        else:
            try:
                self.lock_path.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------
# icon + status
# --------------------------------------------------------------------------
def make_icon_image(size: int = 64):
    """Simple landscape mark (sun + mountains), readable at 16px."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64.0
    d.rounded_rectangle([2 * s, 2 * s, 62 * s, 62 * s],
                        radius=14 * s, fill=(198, 0, 36, 255))  # deep red
    d.ellipse([40 * s, 10 * s, 54 * s, 24 * s], fill=(255, 214, 120, 255))
    d.polygon([(6 * s, 56 * s), (26 * s, 28 * s), (40 * s, 56 * s)],
              fill=(255, 255, 255, 255))
    d.polygon([(28 * s, 56 * s), (44 * s, 36 * s), (58 * s, 56 * s)],
              fill=(255, 205, 205, 255))
    return img


def status_text() -> str:
    """Tooltip: app name + queue count + paused / pending-feedback
    state (max 127 chars)."""
    try:
        ready = len(wp.load_queue())
    except Exception:
        ready = 0
    text = f"{APP_NAME} - {ready} wallpaper(s) ready"
    if wp.is_paused():
        text += " (paused)"
    try:
        pending = wp.pending_feedback_count()
    except Exception:
        pending = 0
    if pending:
        text += f" - {pending} feedback pending"
    return text[:127]


# --------------------------------------------------------------------------
# menu spec + action dispatch (pystray-free, unit-testable)
# --------------------------------------------------------------------------
def menu_spec(paused: bool,
              update_version: str | None = None) -> list[dict]:
    """Menu entries in order. 'separator' entries have action=None.
    When a newer release is known, the update entry offers it
    directly; otherwise it is a plain manual check."""
    update_entry = (
        {"label": f"Update Available: v{update_version} - Install",
         "action": "update", "enabled": True, "checked": False}
        if update_version else
        {"label": "Check for Updates", "action": "check_update",
         "enabled": True, "checked": False})
    return [
        {"label": "Open Wallpaper App", "action": "open_app",
         "enabled": True, "checked": False},
        {"label": "Change Wallpaper Now", "action": "change",
         "enabled": True, "checked": False},
        {"label": "I Like This Wallpaper", "action": "like",
         "enabled": True, "checked": False},
        {"label": "Keep This Wallpaper", "action": "keep",
         "enabled": True, "checked": paused},
        {"label": "Resume Wallpaper Changes", "action": "resume",
         "enabled": paused, "checked": False},
        {"label": "Not For Me", "action": "not_for_me",
         "enabled": True, "checked": False},
        {"label": "Open Original Pin", "action": "open_pin",
         "enabled": True, "checked": False},
        {"label": "-", "action": None, "enabled": True, "checked": False},
        {"label": "Open Favorites Folder", "action": "favorites",
         "enabled": True, "checked": False},
        {"label": "Edit Settings", "action": "settings",
         "enabled": True, "checked": False},
        update_entry,
        {"label": "-", "action": None, "enabled": True, "checked": False},
        {"label": "Exit", "action": "exit",
         "enabled": True, "checked": False},
    ]


def _launch_app() -> bool:
    """Open the app window (app_ui.py) as a separate process, so the
    webview mainloop can never freeze or crash the tray. The app is
    single-instance itself: a second launch focuses the open window."""
    import subprocess

    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    exe = str(pythonw) if sys.platform == "win32" and pythonw.exists() \
        else sys.executable
    kwargs: dict = {"cwd": str(wp.BASE_DIR)}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP)
    subprocess.Popen([exe, str(wp.BASE_DIR / "app_ui.py")], **kwargs)
    return True


def _open_path(path: Path) -> bool:
    path = Path(path)
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - user-initiated, local path
        return True
    import subprocess

    opener = "open" if sys.platform == "darwin" else "xdg-open"
    return subprocess.call([opener, str(path)]) == 0


def dispatch(action: str, cfg: dict | None = None, deps: dict | None = None):
    """Run one menu action. Returns (ok, message) for a tray notification.

    deps can override the wallpaper functions / path opener for tests.
    'exit' is handled by the caller and returns (True, 'exit').
    """
    cfg = cfg if cfg is not None else wp.load_config()
    d = {
        "change_now": wp.change_now,
        "like_current": wp.like_current,
        "send_feedback_async": wp.send_feedback_async,
        "keep_current": wp.keep_current,
        "set_paused": wp.set_paused,
        "is_paused": wp.is_paused,
        "not_for_me": wp.not_for_me,
        "open_original_pin": wp.open_original_pin,
        "open_path": _open_path,
        "launch_app": _launch_app,
        "check_update": lambda: updater.check_for_update(force=True),
        "pending_update": updater.pending_update,
        "apply_update": updater.apply_update,
        "snooze_update": updater.snooze,
        "installer_changed": updater.installer_changed,
        "spawn_restart": updater.spawn_restart_helper,
        "current_version": updater.current_version,
    }
    if deps:
        d.update(deps)

    if action == "open_app":
        return bool(d["launch_app"]()), "Opening Wallpaper App..."
    if action == "change":
        if d["is_paused"]():
            d["set_paused"](False)
        # change_now fetches a fresh wallpaper first when the queue
        # is empty, so this only fails offline / nothing suitable.
        if d["change_now"](cfg):
            return True, "New wallpaper set."
        return False, ("Couldn't fetch a fresh wallpaper - check your "
                       "internet connection. Current wallpaper kept.")
    if action == "like":
        # Feedback only: no save, no pause, rotation continues. The
        # send runs on a background thread; the tray never freezes.
        if d["like_current"]():
            d["send_feedback_async"](cfg)
            return True, ("Liked! Thanks - Muse will learn your taste. "
                          "Rotation continues as normal.")
        return False, "No wallpaper has been set yet, so there is nothing to like."
    if action == "keep":
        saved = d["keep_current"]()  # also records like feedback
        if saved:
            d["send_feedback_async"](cfg)
            return True, "Saved to Favorites. Wallpaper changes are paused."
        return False, "No wallpaper has been set yet, so nothing was saved."
    if action == "resume":
        d["set_paused"](False)
        return True, "Rotation resumed. A new wallpaper will be set at next startup."
    if action == "not_for_me":
        # wp.not_for_me also records dislike feedback; send it in the
        # background (queued locally if offline / endpoint not set).
        replaced = d["not_for_me"](cfg, try_refill=True)
        d["send_feedback_async"](cfg)
        if replaced:
            return True, ("Blocked. That wallpaper will never come back. "
                          "Muse noted the dislike.")
        return False, ("Blocked, but no fresh wallpaper could be "
                       "fetched (offline?), so it stays until a refill "
                       "replaces it. Muse noted the dislike.")
    if action == "open_pin":
        if d["open_original_pin"]():
            return True, "Opening the original pin in your browser..."
        return False, "No original pin link is stored for the current wallpaper yet."
    if action == "favorites":
        wp.FAVORITES_DIR.mkdir(parents=True, exist_ok=True)
        return bool(d["open_path"](wp.FAVORITES_DIR)), "Opening Favorites folder..."
    if action == "settings":
        return bool(d["open_path"](wp.CONFIG_PATH)), "Opening config.json..."
    if action == "check_update":
        info = d["check_update"]()
        if info:
            return True, (f"Update available: v{info['version']} "
                          f"(installed v{d['current_version']()}). "
                          "Use 'Update Available' in this menu or "
                          "the app banner to install it.")
        return True, (f"You are on the latest version "
                      f"(v{d['current_version']()}).")
    if action == "snooze_update":
        info = d["pending_update"]()
        if info:
            d["snooze_update"](info["version"])
            return True, (f"OK, v{info['version']} will not be "
                          "offered again. The next version will.")
        return True, "No update is pending."
    if action == "update":
        info = d["pending_update"]() or d["check_update"]()
        if not info:
            return True, (f"You are on the latest version "
                          f"(v{d['current_version']()}).")
        ok, message = d["apply_update"](info)
        if not ok:
            return False, message
        # Restart the tray on the new code. install.bat re-runs only
        # when the installer itself changed (a UAC prompt may then
        # appear once, for the pre-logon boot task).
        d["spawn_restart"](wait_pid=0,
                           run_installer=d["installer_changed"]())
        return True, (f"{message} The tray icon is restarting; "
                      "reopen the app window to see the new version.")
    if action == "exit":
        return True, "exit"
    return False, f"Unknown action: {action}"


# --------------------------------------------------------------------------
# pystray glue (Windows; imported lazily)
# --------------------------------------------------------------------------
def _current_menu_spec() -> list[dict]:
    info = None
    try:
        info = updater.pending_update()
    except Exception:
        pass
    return menu_spec(wp.is_paused(),
                     info["version"] if info else None)


def build_menu(pystray, on_action):
    """Build a pystray Menu from menu_spec, re-reading paused state
    each time pystray evaluates the callables (menu open / update)."""
    items = []

    # Factories, not default-arg lambdas: pystray validates the action
    # callback's parameter count (co_argcount, defaults included) and
    # raises ValueError above 2, so
    # `lambda icon, item, _action=action: ...` (3 params) crashed menu
    # creation and the tray died silently under pythonw - the icon
    # never appeared. Each factory returns a callback with exactly the
    # arity pystray calls: action(icon, item), enabled(item),
    # checked(item).
    def make_action(action):
        def callback(icon, item):
            on_action(action)
        return callback

    def make_enabled(action):
        def _enabled(item):
            for e in _current_menu_spec():
                if e["action"] == action:
                    return e["enabled"]
            return True
        return _enabled

    def make_checked(action):
        def _checked(item):
            for e in _current_menu_spec():
                if e["action"] == action:
                    return e["checked"]
            return False
        return _checked

    for entry in _current_menu_spec():
        if entry["action"] is None:
            items.append(pystray.Menu.SEPARATOR)
            continue
        action = entry["action"]

        items.append(pystray.MenuItem(
            entry["label"],
            make_action(action),
            enabled=make_enabled(action),
            checked=make_checked(action),
            # Left-click / double-click on the tray icon opens the app
            # window (pystray's default-item behaviour on Windows).
            default=(action == "open_app"),
        ))
    return pystray.Menu(*items)


def run() -> int:
    wp.setup_logging()
    # Log every stage: under pythonw there is no console, so without
    # these lines a tray that never appears leaves no trace at all and
    # "task never ran" cannot be told apart from "tray crashed".
    wp.log.info("Tray starting (python %s, %s).",
                sys.version.split()[0], sys.executable)
    guard = SingleInstance()
    if not guard.acquire():
        wp.log.info("Tray already running; not starting a second icon.")
        return 0
    try:
        import pystray
    except Exception:
        wp.log.exception(
            "Could not import pystray; run install.bat again.")
        guard.release()
        return 1

    icon_holder: dict = {}

    def on_action(action: str) -> None:
        if action == "exit":
            icon_holder["icon"].stop()
            return

        def work() -> None:
            try:
                ok, message = dispatch(action)
            except Exception as exc:  # never let the tray die on an action
                wp.log.exception("Tray action %s failed", action)
                ok, message = False, f"Something went wrong: {exc}"
            icon = icon_holder.get("icon")
            if icon is not None:
                try:
                    icon.notify(message, APP_NAME)
                except Exception:
                    pass
                icon.title = status_text()
                try:
                    icon.update_menu()
                except Exception:
                    pass
            if action == "update" and ok:
                # New code is in place and the restart helper is
                # running; stop this (old-code) tray so the helper
                # starts the new one.
                icon_holder["icon"].stop()

        threading.Thread(target=work, daemon=True).start()

    def update_watch() -> None:
        """Check GitHub Releases at startup, then daily (the check
        itself is throttled inside updater). One notification per
        new version; snoozed versions are never re-announced."""
        announced: set[str] = set()
        while True:
            try:
                info = updater.check_for_update()
            except Exception:
                info = None
            if info and info["version"] not in announced:
                announced.add(info["version"])
                icon = icon_holder.get("icon")
                if icon is not None:
                    try:
                        icon.notify(
                            f"Update available: v{info['version']} "
                            f"(installed v{updater.current_version()}). "
                            "Right-click the tray icon to install it.",
                            APP_NAME)
                        icon.update_menu()
                    except Exception:
                        pass
            threading.Event().wait(3600)

    def _setup(icon) -> None:
        # pystray calls this once its message loop is up; a custom
        # setup must set visible itself (the default setup does).
        icon.visible = True
        wp.log.info("Tray icon is running (visible=%s).", icon.visible)

    try:
        icon = pystray.Icon(
            "pinterest-wallpaper",
            make_icon_image(),
            status_text(),
            menu=build_menu(pystray, on_action),
        )
        icon_holder["icon"] = icon
        threading.Thread(target=update_watch, daemon=True,
                         name="update-watch").start()
        icon.run(setup=_setup)
    except Exception:
        # Icon creation / message loop failures must land in
        # data/wallpaper.log, not vanish with the pythonw console.
        wp.log.exception("Tray icon failed to start or crashed.")
        return 1
    finally:
        guard.release()
    wp.log.info("Tray stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
