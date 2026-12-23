#!/usr/bin/env python3
"""
Wallpaper App window (pywebview + local HTML/CSS/JS in ui/).

Opened from the tray menu ("Open Wallpaper App") or by left/double
clicking the tray icon, as its own process (pythonw app_ui.py) so the
webview mainloop can never freeze the tray. Single-instance: a second
launch asks the open window to come to the front and exits. Closing
the window only closes the window - tray, rotation and scheduled
tasks are unaffected.

All actions go through tray.dispatch (the exact same code paths as
the tray menu); this file only adds window state, settings
validation/save, and the JS bridge. Settings are written atomically
to config.json, preserving every other key; invalid values are
rejected with a friendly message and the file is never corrupted.
Keyword changes are also queued on the feedback channel
(type="keywords") so Muse reads them for the next wallpaper pack.
"""
from __future__ import annotations

import base64
import io
import json
import sys
import threading
import time
from pathlib import Path

import tray
import updater
import wallpaper as wp

APP_TITLE = "Wallpaper App"
UI_INDEX = wp.BASE_DIR / "ui" / "index.html"
APP_MUTEX_NAME = "PinterestWallpaperAppMutex"
FOCUS_REQUEST_NAME = "app-focus.request"
MAX_KEYWORDS = 30
MAX_KEYWORD_LENGTH = 60


# --------------------------------------------------------------------------
# state for the window
# --------------------------------------------------------------------------
def _image_data_uri(path: Path, max_width: int) -> str:
    """Small JPEG data URI for preview/thumbnails ('' if unreadable).
    Data URIs avoid WebView2 local-file restrictions entirely."""
    try:
        from PIL import Image
        with Image.open(path) as img:
            img = img.convert("RGB")
            if img.width > max_width:
                height = max(1, round(img.height * max_width / img.width))
                img = img.resize((max_width, height), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=82)
        return "data:image/jpeg;base64," + base64.b64encode(
            buf.getvalue()).decode("ascii")
    except Exception:
        return ""


def build_state(cfg: dict | None = None) -> dict:
    """Everything the window shows, as plain JSON-able data."""
    cfg = cfg if cfg is not None else wp.load_config()
    current = wp.read_json(wp.CURRENT_PATH, {})
    if not isinstance(current, dict):
        current = {}
    preview = ""
    if current.get("file"):
        preview = _image_data_uri(
            wp.QUEUE_DIR / Path(str(current["file"])).name, 1280)
    queue = wp.load_queue()
    thumbs = [{
        "id": str(item.get("id") or item.get("key") or ""),
        "category": str(item.get("category") or item.get("source") or ""),
        "thumb": _image_data_uri(wp.QUEUE_DIR / item["file"], 320),
    } for item in queue[:8]]
    favorites = len(list(wp.FAVORITES_DIR.glob("*.jpg"))) \
        if wp.FAVORITES_DIR.exists() else 0
    last = wp.last_changed_at()
    eligible = wp.next_eligible_at(cfg)
    counts = wp.feedback_counts()
    return {
        "current": {
            "id": str(current.get("id") or current.get("key") or ""),
            "category": str(current.get("category")
                            or current.get("source") or ""),
            "pin_url": str(current.get("pin_url") or ""),
            "preview": preview,
            "has_wallpaper": bool(current.get("file")),
        },
        "queue_count": len(queue),
        "queue_size": cfg["queue_size"],
        "queue": thumbs,
        "favorites_count": favorites,
        "paused": wp.is_paused(),
        "keywords": list(cfg["keywords"]),
        "min_change_interval_hours": wp.min_change_interval(cfg),
        "day_night_enabled": bool(cfg["day_night_enabled"]),
        "day_start_hour": cfg["day_start_hour"],
        "night_start_hour": cfg["night_start_hour"],
        "pending_feedback": counts["pending"],
        "liked": counts["liked"],
        "disliked": counts["disliked"],
        "last_changed": last.strftime("%d %b, %H:%M") if last else "",
        "next_eligible": (eligible.strftime("%d %b, %H:%M")
                          if eligible else ""),
        "feed_configured": wp.feed_is_configured(cfg),
        "feedback_configured": wp.feedback_is_configured(cfg),
        "version": updater.current_version(),
        "update": ({"version": info["version"]}
                   if (info := updater.pending_update()) else None),
    }


# --------------------------------------------------------------------------
# settings validation + save (atomic, other keys preserved)
# --------------------------------------------------------------------------
def validate_keywords(value) -> tuple[list[str] | None, str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return None, "Keywords must be a list of words."
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in value:
        word = str(raw).strip()
        if not word:
            continue
        if len(word) > MAX_KEYWORD_LENGTH:
            return None, (f"Keyword '{word[:24]}...' is too long "
                          f"(max {MAX_KEYWORD_LENGTH} characters).")
        if word.lower() in seen:
            continue
        seen.add(word.lower())
        cleaned.append(word)
    if len(cleaned) > MAX_KEYWORDS:
        return None, f"Too many keywords (max {MAX_KEYWORDS})."
    return cleaned, ""


def validate_settings(updates: dict) -> tuple[dict | None, str]:
    """Validate a settings payload from the UI. Returns (clean, error);
    clean is None when anything is invalid (nothing is saved then)."""
    if not isinstance(updates, dict):
        return None, "Settings payload was not understood."
    clean: dict = {}
    if "keywords" in updates:
        keywords, error = validate_keywords(updates["keywords"])
        if keywords is None:
            return None, error
        clean["keywords"] = keywords
    if "min_change_interval_hours" in updates:
        try:
            interval = float(updates["min_change_interval_hours"])
        except (TypeError, ValueError):
            return None, ("Minimum change interval must be a number of "
                          "hours (for example 6, or 0 for every startup).")
        if not (0 <= interval <= 24 * 30):
            return None, ("Minimum change interval must be between 0 "
                          "and 720 hours.")
        clean["min_change_interval_hours"] = \
            int(interval) if interval == int(interval) else interval
    if "day_night_enabled" in updates:
        clean["day_night_enabled"] = bool(updates["day_night_enabled"])
    for key in ("day_start_hour", "night_start_hour"):
        if key in updates:
            try:
                hour = int(updates[key])
            except (TypeError, ValueError):
                return None, f"{key.replace('_', ' ')} must be an hour (0-23)."
            if isinstance(updates[key], float) and \
                    updates[key] != hour:
                return None, f"{key.replace('_', ' ')} must be a whole hour (0-23)."
            if not (0 <= hour <= 23):
                return None, f"{key.replace('_', ' ')} must be between 0 and 23."
            clean[key] = hour
    return clean, ""


def save_settings(updates: dict,
                  config_path: Path | None = None) -> tuple[bool, str]:
    """Validate + atomically save settings to config.json, preserving
    every other key. A corrupt existing config is never overwritten.
    Keyword changes are queued on the feedback channel for Muse."""
    clean, error = validate_settings(updates)
    if clean is None:
        return False, error
    path = config_path or wp.CONFIG_PATH
    raw: dict = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return False, ("config.json could not be read, so nothing "
                           "was saved. Fix or delete config.json, then "
                           "try again.")
        if not isinstance(raw, dict):
            return False, ("config.json is not in the expected format, "
                           "so nothing was saved.")
    old_keywords = wp._str_list(raw.get("keywords")) \
        if "keywords" in raw else list(wp.DEFAULT_CONFIG["keywords"])
    merged = {**raw, **clean}
    wp.write_json_atomic(path, merged)
    if "keywords" in clean and clean["keywords"] != old_keywords:
        try:
            wp.record_keywords_feedback(clean["keywords"])
            wp.send_feedback_async(wp.load_config(path))
        except Exception:
            wp.log.exception("Could not queue keywords feedback")
    wp.log.info("Settings saved from app window: %s",
                ", ".join(sorted(clean)) or "nothing")
    return True, "Settings saved."


def add_keyword(word: str,
                config_path: Path | None = None) -> tuple[bool, str]:
    cfg = wp.load_config(config_path)
    keywords = list(cfg["keywords"])
    cleaned, error = validate_keywords(keywords + [word])
    if cleaned is None:
        return False, error
    if cleaned == keywords:
        return False, f"'{str(word).strip()}' is already in your keywords."
    return save_settings({"keywords": cleaned}, config_path=config_path)


def remove_keyword(word: str,
                   config_path: Path | None = None) -> tuple[bool, str]:
    cfg = wp.load_config(config_path)
    target = str(word).strip().lower()
    keywords = [k for k in cfg["keywords"] if k.lower() != target]
    if keywords == list(cfg["keywords"]):
        return False, f"'{str(word).strip()}' is not in your keywords."
    return save_settings({"keywords": keywords}, config_path=config_path)


# --------------------------------------------------------------------------
# single instance + focus-existing-window
# --------------------------------------------------------------------------
def focus_request_path() -> Path:
    return wp.DATA_DIR / FOCUS_REQUEST_NAME


def request_focus() -> None:
    """Second launch: ask the already-open window to come forward."""
    try:
        focus_request_path().parent.mkdir(parents=True, exist_ok=True)
        focus_request_path().write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def consume_focus_request(since: float) -> bool:
    """True (once) if a focus request arrived after `since`."""
    try:
        stamp = float(focus_request_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if stamp <= since:
        return False
    try:
        focus_request_path().unlink()
    except OSError:
        pass
    return True


def _check_update_quietly() -> None:
    try:
        updater.check_for_update()
    except Exception:
        pass


# --------------------------------------------------------------------------
# JS bridge (pywebview js_api). Actions share tray.dispatch exactly.
# --------------------------------------------------------------------------
class WallpaperApi:
    def __init__(self, dispatch=None, state_builder=None):
        self._dispatch = dispatch or tray.dispatch
        self._state_builder = state_builder or build_state

    def _result(self, ok: bool, message: str) -> dict:
        return {"ok": bool(ok), "message": message,
                "state": self._state_builder()}

    def get_state(self) -> dict:
        # Kick a throttled background update check (at most daily);
        # the banner appears on the next state refresh if one lands.
        threading.Thread(target=_check_update_quietly, daemon=True,
                         name="app-update-check").start()
        return self._state_builder()

    def check_update(self) -> dict:
        return self._action("check_update")

    def update_now(self) -> dict:
        return self._action("update")

    def snooze_update(self) -> dict:
        return self._action("snooze_update")

    def _action(self, action: str) -> dict:
        try:
            ok, message = self._dispatch(action)
        except Exception as exc:
            wp.log.exception("App action %s failed", action)
            ok, message = False, f"Something went wrong: {exc}"
        return self._result(ok, message)

    def like(self) -> dict:
        return self._action("like")

    def not_for_me(self) -> dict:
        return self._action("not_for_me")

    def keep(self) -> dict:
        return self._action("keep")

    def change_now(self) -> dict:
        return self._action("change")

    def resume(self) -> dict:
        return self._action("resume")

    def open_pin(self) -> dict:
        return self._action("open_pin")

    def open_favorites(self) -> dict:
        return self._action("favorites")

    def save_settings(self, payload) -> dict:
        ok, message = save_settings(payload or {})
        return self._result(ok, message)

    def add_keyword(self, word) -> dict:
        ok, message = add_keyword(str(word or ""))
        return self._result(ok, message)

    def remove_keyword(self, word) -> dict:
        ok, message = remove_keyword(str(word or ""))
        return self._result(ok, message)


# --------------------------------------------------------------------------
# window
# --------------------------------------------------------------------------
def run() -> int:
    # Own taskbar identity first, before any window exists, so the
    # taskbar/Alt-Tab show the app icon instead of Python's.
    tray.set_app_user_model_id()
    wp.setup_logging()
    guard = tray.SingleInstance(
        lock_path=wp.DATA_DIR / "app.lock", mutex_name=APP_MUTEX_NAME)
    if not guard.acquire():
        wp.log.info("Wallpaper App already open; focusing it.")
        request_focus()
        return 0
    try:
        import webview
    except ImportError:
        wp.log.error("pywebview is not installed; run install.bat again "
                     "(pip install pywebview).")
        guard.release()
        return 1

    started = time.time()
    window = webview.create_window(
        APP_TITLE,
        url=str(UI_INDEX),
        js_api=WallpaperApi(),
        width=1100,
        height=720,
        min_size=(900, 600),
        background_color="#07090f",
        text_select=False,
    )

    def watch_focus() -> None:
        # A second launch drops a focus request; bring this window up.
        while True:
            time.sleep(0.5)
            if consume_focus_request(started):
                try:
                    window.restore()
                    window.show()
                except Exception:
                    pass

    threading.Thread(target=watch_focus, daemon=True,
                     name="app-focus-watch").start()
    try:
        # pywebview >= 6.2 applies this .ico to the WinForms window
        # (title bar + taskbar + Alt-Tab); without it, it extracts
        # the icon from sys.executable - the Python logo.
        icon = str(tray.ICON_ICO) if tray.ICON_ICO.is_file() else None
        webview.start(icon=icon)
    finally:
        guard.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
