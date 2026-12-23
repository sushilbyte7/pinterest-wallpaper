#!/usr/bin/env python3
"""
Pinterest Wallpaper Changer (Windows).

How it works
------------
* Muse curates the wallpapers and publishes them as a feed: a
  manifest.json over HTTPS listing items
  {id, image_url, pin_url, category, luminance, width, height}.
  This program does NOT fetch Pinterest itself and needs no Pinterest
  login. The feed address is "feed_url" in config.json.
* A local queue of ~15 wallpapers is kept in data/queue/ (bounded by
  queue_size and max_queue_mb in config.json).
* The wallpaper changes ONLY at startup, never while the PC is on,
  and only if at least "min_change_interval_hours" (default 6) have
  passed since the last change, so repeated restarts a few minutes
  apart keep the same wallpaper. A SYSTEM boot task (--preapply)
  sets it BEFORE logon - registry hive + TranscodedWallpaper cache -
  so the desktop already shows the new wallpaper at sign-in and the
  change is never seen happening. The logon --apply task remains as
  an idempotent fallback (it no-ops if the boot task already ran).
  The previously displayed file is deleted only after the new one
  is successfully set, and its feed ID is recorded in history so
  wallpapers never repeat.
* A separate background --refill (2 minutes after logon, then every
  4 hours) tops the queue back up to full from the feed. It NEVER
  changes the wallpaper mid-session. Downloaded images are verified
  with Pillow (real dimensions, landscape) and converted to JPEG
  before they enter the queue. Manual Change Now / Not For Me never
  dead-end on an empty queue either: they fetch a fresh wallpaper
  first, then apply it, and any change that leaves the queue low
  kicks off a background top-up right away - so rapid Change Now
  clicks cannot strand the queue at 0/15.
* Like / Not For Me feedback (tray menu) is queued locally in
  data/feedback-queue.json and sent to "feedback_url" in config.json
  so Muse can learn your taste. Payload is only: wallpaper id,
  category, pin_url, verdict (like/dislike), timestamp. Nothing else.
* If the queue is empty and there is no internet, the current wallpaper
  is left untouched.

Manual use:
    python wallpaper.py            # refill (if needed) + apply next
    python wallpaper.py --apply    # logon apply (respects the interval)
    python wallpaper.py --preapply --user-sid <SID> --user-name <DOMAIN\\user>
                                   # boot task (SYSTEM, before logon):
                                   # pre-set wallpaper so it is already
                                   # there at sign-in; --profile-path
                                   # optional (default: from registry)
    python wallpaper.py --refill   # top up the queue from the feed only
    python wallpaper.py --dry-run  # fetch the feed, download nothing
    python wallpaper.py --like        # like current wallpaper (feedback)
    python wallpaper.py --not-for-me  # block current wallpaper, replace it
    python wallpaper.py --open-pin    # open current wallpaper's pin page
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import logging.handlers
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
QUEUE_DIR = DATA_DIR / "queue"
CONFIG_PATH = BASE_DIR / "config.json"
QUEUE_MANIFEST = DATA_DIR / "queue.json"
CURRENT_PATH = DATA_DIR / "current.json"
HISTORY_PATH = DATA_DIR / "history.json"
LOG_PATH = DATA_DIR / "wallpaper.log"
LOCK_PATH = DATA_DIR / ".lock"
STATE_PATH = DATA_DIR / "state.json"
BLOCKLIST_PATH = DATA_DIR / "blocklist.json"
FEEDBACK_QUEUE_PATH = DATA_DIR / "feedback-queue.json"
FEEDBACK_HISTORY_PATH = DATA_DIR / "feedback-history.json"
FAVORITES_DIR = BASE_DIR / "Favorites"  # never auto-deleted

# The ONE place the feed address lives is "feed_url" in config.json.
# Until the real URL is put there, refill is a safe no-op (the local
# queue still applies at logon).
FEED_URL_PLACEHOLDER = "FEED_URL_TO_BE_SET"

# Same pattern for feedback: until the real endpoint is put in
# "feedback_url" in config.json, Like / Not For Me feedback is queued
# locally only (data/feedback-queue.json) and sent once it is set.
FEEDBACK_URL_PLACEHOLDER = "FEEDBACK_URL_TO_BE_SET"

DEFAULT_CONFIG = {
    "feed_url": "",
    # Where Like / Not For Me feedback is POSTed (JSON) so Muse can
    # learn your taste. Placeholder = queue locally only, no sending.
    "feedback_url": "",
    # Optional public, INSERT-ONLY key for the feedback endpoint, sent
    # as the X-Feedback-Key header. It must never be a private/admin
    # key: anyone with this folder can read it.
    "feedback_key": "",
    # Wallpaper changes only at startup, and only if at least this many
    # hours passed since the last change. 0 = change at every startup.
    "min_change_interval_hours": 6,
    # Taste reference only: curation is done by Muse when building the
    # feed, this program does not search by keyword. Edit freely / tell
    # Muse to change what goes into the feed.
    "keywords": [],
    "queue_size": 15,
    "max_queue_mb": 300,
    "min_width": 1920,
    "min_height": 1080,
    "fallback_min_width": 1024,
    "fallback_min_height": 576,
    # Floor, not a cap: a refill always fills the queue back to
    # queue_size in one run (at least this many), so an empty queue
    # recovers fully instead of 5-at-a-time over 12 hours.
    "refill_max_per_run": 5,
    "download_pause_seconds": 1.0,
    "history_limit": 1000,
    "day_night_enabled": True,
    "day_start_hour": 7,
    "night_start_hour": 19,
    "luminance_threshold": 0.45,
}

# Keys from the old Pinterest-fetching design. They are ignored (not an
# error) so an old config.json keeps working after upgrading; they can
# be deleted from config.json by hand.
LEGACY_CONFIG_KEYS = (
    "boards", "board_weight", "keyword_weight", "candidates_per_source",
    "candidate_offset_max", "max_sources_per_refill", "cookies_from_browser",
)

MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
MAX_MANIFEST_BYTES = 5 * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 PinterestWallpaper/2.0"
)

log = logging.getLogger("wallpaper")

# Serialises manual applies (Change Now / Not For Me) inside one
# process, so rapid clicks queue up one-at-a-time instead of racing
# the queue manifest. RLock: not_for_me -> apply paths re-enter.
_apply_lock = threading.RLock()
# Single-flight guard for background refills: held from the moment a
# refill is scheduled until it finishes, so rapid Change Now clicks
# (each leaving the queue low) spawn at most one refill thread.
_refill_lock = threading.Lock()


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def setup_logging(verbose: bool = False) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=200_000, backupCount=2, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    log.addHandler(file_handler)
    if sys.stdout and sys.stdout.isatty():
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(fmt)
        log.addHandler(stream)


def _str_list(value) -> list[str]:
    """Normalise a config/state value to a list of non-empty strings.

    Accepts a single string (a common hand-editing mistake: "cars"
    instead of ["cars"]) as a one-item list; anything else -> []."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def load_config(path: Path | None = None) -> dict:
    """Load config.json merged over defaults; tolerate a missing file
    and old (pre-feed) config keys."""
    path = CONFIG_PATH if path is None else path
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            # utf-8-sig: tolerate a BOM from Notepad/PowerShell edits.
            user_cfg = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
            else:
                log.warning("config.json is not an object; using defaults")
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Could not read config.json (%s); using defaults", exc)
    for key in LEGACY_CONFIG_KEYS:
        cfg.pop(key, None)
    # Normalise / validate the fields we rely on.
    feed_url = cfg.get("feed_url")
    cfg["feed_url"] = feed_url.strip() if isinstance(feed_url, str) \
        else FEED_URL_PLACEHOLDER
    feedback_url = cfg.get("feedback_url")
    cfg["feedback_url"] = feedback_url.strip() \
        if isinstance(feedback_url, str) else FEEDBACK_URL_PLACEHOLDER
    feedback_key = cfg.get("feedback_key")
    cfg["feedback_key"] = feedback_key.strip() \
        if isinstance(feedback_key, str) else ""
    try:
        # String/number tolerant ("6", 6, 4.5); 0 disables the interval.
        cfg["min_change_interval_hours"] = min(
            24 * 30, max(0.0, float(cfg["min_change_interval_hours"])))
    except (TypeError, ValueError):
        cfg["min_change_interval_hours"] = \
            DEFAULT_CONFIG["min_change_interval_hours"]
    cfg["keywords"] = _str_list(cfg.get("keywords"))
    for key in ("queue_size", "refill_max_per_run", "history_limit",
                "min_width", "min_height",
                "fallback_min_width", "fallback_min_height"):
        try:
            cfg[key] = max(1, int(cfg[key]))
        except (TypeError, ValueError):
            cfg[key] = DEFAULT_CONFIG[key]
    for key in ("max_queue_mb", "download_pause_seconds"):
        try:
            cfg[key] = max(0.0, float(cfg[key]))
        except (TypeError, ValueError):
            cfg[key] = DEFAULT_CONFIG[key]
    cfg["day_night_enabled"] = bool(cfg.get("day_night_enabled", True))
    for key, default in (("day_start_hour", 7), ("night_start_hour", 19)):
        try:
            cfg[key] = min(23, max(0, int(cfg[key])))
        except (TypeError, ValueError):
            cfg[key] = default
    try:
        cfg["luminance_threshold"] = min(1.0, max(0.0, float(cfg["luminance_threshold"])))
    except (TypeError, ValueError):
        cfg["luminance_threshold"] = DEFAULT_CONFIG["luminance_threshold"]
    return cfg


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class FileLock:
    """Tiny cross-process lock (O_EXCL file), stale after 10 minutes."""

    def __init__(self, path: Path = LOCK_PATH, timeout: float = 15.0):
        self.path = path
        self.timeout = timeout
        self.acquired = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + self.timeout
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 600:
                        self.path.unlink()  # stale lock from a crashed run
                        continue
                except OSError:
                    pass
                if time.time() >= deadline:
                    raise TimeoutError(f"Another wallpaper run is active ({self.path})")
                time.sleep(0.25)

    def __exit__(self, *exc):
        if self.acquired:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.acquired = False
        return False


def candidate_key(value: str) -> str:
    """Stable short hash (used for on-disk filenames, which must be safe
    whatever characters a feed ID contains)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def safe_slug(value: str, fallback: str = "wallpaper") -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value)).strip("-_")[:40]
    return slug or fallback


# --------------------------------------------------------------------------
# feed fetching (Muse's curated manifest.json over HTTPS)
# --------------------------------------------------------------------------
def feed_is_configured(cfg: dict) -> bool:
    url = str(cfg.get("feed_url") or "").strip()
    return bool(url) and url != FEED_URL_PLACEHOLDER


def _feed_url_allowed(url: str) -> bool:
    """HTTPS anywhere; plain HTTP only for a local test server.
    Used for both feed_url and feedback_url."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme == "https" and parts.netloc:
        return True
    if parts.scheme == "http" and parts.hostname in (
            "localhost", "127.0.0.1", "::1"):
        return True
    return False


def feedback_is_configured(cfg: dict) -> bool:
    url = str(cfg.get("feedback_url") or "").strip()
    return bool(url) and url != FEEDBACK_URL_PLACEHOLDER


def _parse_luminance(value) -> float | None:
    """Manifest luminance is 0.0-1.0; tolerate a 0-255 value too."""
    try:
        lum = float(value)
    except (TypeError, ValueError):
        return None
    if 1.0 < lum <= 255.0:
        lum /= 255.0
    return round(lum, 4) if 0.0 <= lum <= 1.0 else None


def _parse_dimension(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def parse_feed(payload, base_url: str = "") -> list[dict]:
    """Extract wallpaper candidates from a feed manifest.

    Expected shape: {"items": [{"id", "image_url", "pin_url",
    "category", "luminance", "width", "height"}, ...]}. A bare list of
    items is also accepted. Malformed entries are skipped, duplicate
    IDs keep the first occurrence, and relative image_url values are
    resolved against the manifest URL."""
    if isinstance(payload, dict):
        items = payload.get("items")
    else:
        items = payload
    if not isinstance(items, list):
        return []
    candidates = []
    seen_ids = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "").strip()
        if not item_id or item_id in seen_ids:
            continue
        image_url = str(entry.get("image_url") or "").strip()
        if base_url and image_url:
            image_url = urllib.parse.urljoin(base_url, image_url)
        parts = urllib.parse.urlparse(image_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        pin_url = str(entry.get("pin_url") or "").strip()
        pin_parts = urllib.parse.urlparse(pin_url)
        if pin_parts.scheme not in ("http", "https") or not pin_parts.netloc:
            pin_url = ""
        category = str(entry.get("category") or "").strip()
        seen_ids.add(item_id)
        candidates.append({
            "id": item_id,
            "key": item_id,  # history/blocklist identity = feed ID
            "url": image_url,
            "pin_url": pin_url,
            "category": category,
            "tags": _str_list(entry.get("tags"))[:20],
            "source": category or "feed",
            "width": _parse_dimension(entry.get("width")),
            "height": _parse_dimension(entry.get("height")),
            "luminance": _parse_luminance(entry.get("luminance")),
        })
    return candidates


def fetch_feed(cfg: dict, timeout: int = 30, opener=None) -> list[dict]:
    """Download and parse the feed manifest. Returns [] (never raises)
    when the feed URL is not set yet, the PC is offline, or the
    manifest is unreadable - the local queue keeps working regardless."""
    if not feed_is_configured(cfg):
        log.warning("feed_url is not set in config.json yet (%s); "
                    "skipping refill. The local queue still applies.",
                    FEED_URL_PLACEHOLDER)
        return []
    url = cfg["feed_url"]
    if not _feed_url_allowed(url):
        log.error("feed_url must be an https:// address; refusing %r", url)
        return []
    log.info("Fetching wallpaper feed: %s", url)
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT,
                      "Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=timeout) as response:
            data = response.read(MAX_MANIFEST_BYTES + 1)
    except Exception as exc:  # offline, 404, timeout, TLS, ...
        log.warning("Feed fetch failed: %s", exc)
        return []
    if len(data) > MAX_MANIFEST_BYTES:
        log.warning("Feed manifest too large (>5 MB); ignoring it.")
        return []
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        log.warning("Feed manifest is not valid JSON: %s", exc)
        return []
    candidates = parse_feed(payload, base_url=url)
    log.info("  %d wallpapers in feed", len(candidates))
    return candidates


def quality_tiers(cfg: dict) -> list[tuple[int, int]]:
    """Best-first size tiers; originals are often < 1920 wide, so we
    prefer 1920x1080 but fall back instead of failing."""
    tiers = [(cfg["min_width"], cfg["min_height"]),
             (1600, 900), (1280, 720),
             (cfg["fallback_min_width"], cfg["fallback_min_height"])]
    seen, out = set(), []
    for tier in tiers:
        if tier not in seen:
            seen.add(tier)
            out.append(tier)
    return out


def tier_index(cand: dict, tiers: list[tuple[int, int]]) -> int | None:
    """Index of the best tier this candidate satisfies, else None.
    Unknown dimensions (0) rank last instead of being rejected: the
    feed is curated, and the real size is verified after download."""
    width, height = cand.get("width", 0), cand.get("height", 0)
    if not width or not height:
        return len(tiers)
    if width <= height:  # landscape only
        return None
    for i, (min_w, min_h) in enumerate(tiers):
        if width >= min_w and height >= min_h:
            return i
    return None


def rank_candidates(candidates: list[dict], cfg: dict,
                    exclude_keys: set[str], rng: random.Random) -> list[dict]:
    """Unseen, landscape, big-enough candidates, best tier first,
    shuffled within a tier so the queue stays varied. Exclusion is by
    feed ID (history + blocklist + already queued/current)."""
    tiers = quality_tiers(cfg)
    ranked = []
    for cand in candidates:
        if cand["key"] in exclude_keys or cand.get("id") in exclude_keys:
            continue
        idx = tier_index(cand, tiers)
        if idx is None:
            continue
        ranked.append((idx, rng.random(), cand))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [cand for _, _, cand in ranked]


# --------------------------------------------------------------------------
# queue / history / current state
# --------------------------------------------------------------------------
def load_queue() -> list[dict]:
    """Queued wallpapers, with corrupt manifest entries dropped.

    An entry only counts if it is an object with a plain filename (no
    path separators) and an ID/key; anything else is ignored instead of
    crashing apply/refill."""
    queue = read_json(QUEUE_MANIFEST, [])
    if not isinstance(queue, list):
        return []
    clean = []
    for item in queue:
        if not isinstance(item, dict):
            continue
        name = item.get("file")
        key = str(item.get("key") or item.get("id") or "").strip()
        if not isinstance(name, str) or not name or not key:
            continue
        if Path(name).name != name:  # no directories / traversal
            continue
        item = dict(item)
        item["key"] = key
        item.setdefault("id", key)
        clean.append(item)
    return clean


def load_history() -> list[str]:
    return _str_list(read_json(HISTORY_PATH, []))


def load_state() -> dict:
    state = read_json(STATE_PATH, {})
    return state if isinstance(state, dict) else {}


def load_blocklist() -> dict:
    data = read_json(BLOCKLIST_PATH, {})
    if not isinstance(data, dict):
        data = {}
    return {"ids": _str_list(data.get("ids")),
            "pin_ids": _str_list(data.get("pin_ids")),
            "keys": _str_list(data.get("keys"))}


def block_wallpaper(item_id: str = "", pin_id: str = "", key: str = "") -> None:
    """Permanently block a wallpaper (Not For Me), by feed ID (and by
    legacy pin_id/key for queues from the old design)."""
    with FileLock():
        blocked = load_blocklist()
        for field, value in (("ids", item_id), ("pin_ids", pin_id),
                             ("keys", key)):
            if value and value not in blocked[field]:
                blocked[field].append(value)
        write_json_atomic(BLOCKLIST_PATH, blocked)
        # Remove any queued copies of the blocked wallpaper.
        queue = load_queue()
        kept = []
        for item in queue:
            if (item_id and item.get("id") == item_id) or \
                    (key and item.get("key") == key) or \
                    (pin_id and item.get("pin_id") == pin_id):
                try:
                    (QUEUE_DIR / item.get("file", "")).unlink()
                except OSError:
                    pass
                log.info("Removed queued copy of blocked wallpaper %s",
                         item.get("key"))
            else:
                kept.append(item)
        if len(kept) != len(queue):
            write_json_atomic(QUEUE_MANIFEST, kept)
    log.info("Blocked wallpaper id=%s pin_id=%s key=%s",
             item_id or "-", pin_id or "-", key or "-")


def is_paused() -> bool:
    return bool(load_state().get("paused"))


def set_paused(paused: bool) -> None:
    with FileLock():
        state = load_state()
        state["paused"] = paused
        state["paused_at" if paused else "resumed_at"] = \
            time.strftime("%Y-%m-%d %H:%M:%S")
        write_json_atomic(STATE_PATH, state)
    log.info("Rotation %s", "PAUSED (keeping current wallpaper)" if paused else "resumed")


# --------------------------------------------------------------------------
# minimum change interval (startup-only changes)
# --------------------------------------------------------------------------
def _parse_timestamp(value) -> datetime | None:
    """Parse an ISO timestamp (with offset) or the legacy naive
    'YYYY-MM-DD HH:MM:SS' set_at format. Corrupt -> None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()  # interpret as local time
    return parsed


def last_changed_at() -> datetime | None:
    """When the wallpaper last actually changed (state.json, falling
    back to current.json set_at). None on first run / corrupt data,
    which means a change is allowed."""
    parsed = _parse_timestamp(load_state().get("last_changed_at"))
    if parsed is not None:
        return parsed
    current = read_json(CURRENT_PATH, {})
    if isinstance(current, dict):
        return _parse_timestamp(current.get("set_at"))
    return None


def _record_last_changed(now_dt: datetime) -> None:
    """Caller holds the lock."""
    state = load_state()
    state["last_changed_at"] = now_dt.astimezone().isoformat(
        timespec="seconds")
    write_json_atomic(STATE_PATH, state)


def min_change_interval(cfg: dict) -> float:
    try:
        return max(0.0, float(cfg.get("min_change_interval_hours", 6)))
    except (TypeError, ValueError):
        return 6.0


def next_eligible_at(cfg: dict,
                     now_dt: datetime | None = None) -> datetime | None:
    """Earliest time a startup change is allowed again, or None if a
    change is already due (interval disabled, first run, corrupt or
    future/clock-skewed timestamp, or interval already passed)."""
    interval = min_change_interval(cfg)
    if interval <= 0:
        return None
    last = last_changed_at()
    if last is None:
        return None
    now_dt = (now_dt or datetime.now().astimezone()).astimezone()
    if last > now_dt:
        return None  # clock moved backwards; do not lock the user out
    eligible = last + timedelta(hours=interval)
    return eligible if eligible > now_dt else None


def change_due(cfg: dict, now_dt: datetime | None = None) -> bool:
    """True if a startup (logon) change may happen now. Manual Change
    Wallpaper Now / Not For Me bypass this entirely; Keep/pause wins
    over everything and is checked separately."""
    return next_eligible_at(cfg, now_dt=now_dt) is None


def keep_current() -> Path | None:
    """Copy current wallpaper to Favorites/ (never auto-deleted) and
    pause rotation until resume. Returns the saved copy path."""
    current = read_json(CURRENT_PATH, {})
    if not isinstance(current, dict) or not current.get("file"):
        log.warning("No wallpaper has been set yet; let it run once first.")
        return None
    src = QUEUE_DIR / Path(str(current["file"])).name
    if not src.exists():
        log.warning("Current wallpaper file not found: %s", src)
        return None
    FAVORITES_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d")
    ident = str(current.get("id") or current.get("key") or "fav")
    dest = FAVORITES_DIR / (
        f"wallpaper-{stamp}-{safe_slug(ident)}-{candidate_key(ident)[:8]}.jpg")
    if not dest.exists():
        shutil.copy2(src, dest)
    try:
        record_feedback("like", current=current)  # Keep counts as like
    except Exception:
        log.exception("Could not record like feedback for Keep")
    set_paused(True)
    log.info("Saved current wallpaper to Favorites and paused rotation: %s", dest)
    return dest


def queue_bytes(queue: list[dict]) -> int:
    total = 0
    for item in queue:
        try:
            total += (QUEUE_DIR / item["file"]).stat().st_size
        except (OSError, KeyError, TypeError):
            pass
    return total


def trim_queue(cfg: dict) -> list[dict]:
    """Enforce queue_size / max_queue_mb by dropping oldest queued files
    (never the currently displayed wallpaper). Caller holds the lock."""
    raw = read_json(QUEUE_MANIFEST, [])
    queue = load_queue()
    max_bytes = int(cfg["max_queue_mb"] * 1024 * 1024)
    changed = not isinstance(raw, list) or len(raw) != len(queue)
    # Drop manifest entries whose file vanished.
    alive = []
    for item in queue:
        if (QUEUE_DIR / item["file"]).exists():
            alive.append(item)
        else:
            changed = True
    queue = alive
    while len(queue) > cfg["queue_size"] or (
            queue and max_bytes and queue_bytes(queue) > max_bytes):
        oldest = queue.pop(0)
        try:
            (QUEUE_DIR / oldest["file"]).unlink()
        except OSError:
            pass
        changed = True
        log.info("Trimmed queued wallpaper %s (queue/size cap)", oldest.get("key"))
    if changed:
        write_json_atomic(QUEUE_MANIFEST, queue)
    return queue


# --------------------------------------------------------------------------
# download + verify + set
# --------------------------------------------------------------------------
def download_image(url: str, dest: Path, timeout: int = 60) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(MAX_DOWNLOAD_BYTES + 1)
    except Exception as exc:  # offline, 403, timeout, ...
        log.warning("Download failed (%s): %s", url, exc)
        return False
    if len(data) > MAX_DOWNLOAD_BYTES:
        log.warning("Image too large (>25 MB), skipping: %s", url)
        return False
    if len(data) < 10_000:
        log.warning("Image suspiciously small (%d bytes), skipping", len(data))
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return True


def verify_and_convert(src: Path, dest: Path, cfg: dict) -> tuple[int, int] | None:
    """Verify real dimensions (landscape, >= fallback) and save as JPEG
    (Windows always accepts JPEG; WebP support is spotty). The manifest
    dimensions are never trusted on their own."""
    try:
        from PIL import Image
    except ImportError:
        log.error("Pillow not installed. Run install.bat (pip install Pillow).")
        return None
    try:
        with Image.open(src) as img:
            img.load()
            width, height = img.size
            if width <= height:
                log.warning("Not landscape (%dx%d), skipping", width, height)
                return None
            if width < cfg["fallback_min_width"] or height < cfg["fallback_min_height"]:
                log.warning("Too small (%dx%d), skipping", width, height)
                return None
            dest.parent.mkdir(parents=True, exist_ok=True)
            img.convert("RGB").save(dest, "JPEG", quality=92)
            return width, height
    except Exception as exc:
        log.warning("Could not read downloaded image: %s", exc)
        return None


def average_luminance(path: Path) -> float | None:
    """Average brightness 0.0 (black) to 1.0 (white), or None."""
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as img:
            small = img.convert("L").resize((64, 64))
            return ImageStat.Stat(small).mean[0] / 255.0
    except Exception:
        return None


def prefers_dark(cfg: dict, hour: int) -> bool:
    day_start, night_start = cfg["day_start_hour"], cfg["night_start_hour"]
    if day_start <= night_start:
        return not (day_start <= hour < night_start)
    return night_start <= hour < day_start


def pick_queue_index(queue: list[dict], cfg: dict,
                     hour: int | None = None) -> int:
    """Day: prefer light wallpapers. Night: prefer dark ones (using the
    manifest luminance stored at queue time, computed with Pillow as a
    fallback). Falls back to the front of the queue if none match, so
    day/night preference never blocks a change."""
    if not cfg.get("day_night_enabled", True) or not queue:
        return 0
    if hour is None:
        hour = datetime.now().hour
    dark = prefers_dark(cfg, hour)
    threshold = cfg.get("luminance_threshold", 0.45)
    for i, item in enumerate(queue):
        lum = item.get("luminance")
        if lum is None:
            lum = average_luminance(QUEUE_DIR / item.get("file", ""))
            if lum is not None:
                item["luminance"] = round(lum, 4)
        if lum is None:
            continue
        if dark and lum < threshold:
            return i
        if not dark and lum >= threshold:
            return i
    return 0


def set_wallpaper(path: Path) -> bool:
    """Windows: SystemParametersInfoW(SPI_SETDESKWALLPAPER). Guarded so
    this module imports and tests fine on Linux/macOS."""
    if sys.platform != "win32":
        log.warning("set_wallpaper is Windows-only; not setting %s", path)
        return False
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SystemParametersInfoW.argtypes = [
        ctypes.c_uint, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    user32.SystemParametersInfoW.restype = ctypes.c_int
    SPI_SETDESKWALLPAPER = 0x0014
    SPIF_UPDATEINIFILE = 0x01
    SPIF_SENDCHANGE = 0x02
    result = user32.SystemParametersInfoW(
        SPI_SETDESKWALLPAPER, 0, str(path.resolve()),
        SPIF_UPDATEINIFILE | SPIF_SENDCHANGE,
    )
    if not result:
        log.error("SystemParametersInfoW failed for %s", path)
        return False
    return True


# --------------------------------------------------------------------------
# pre-logon apply (SYSTEM boot task): wallpaper already set at sign-in
# --------------------------------------------------------------------------
# The boot task runs as SYSTEM at startup (and on resume-from-hybrid-
# shutdown, which Fast Startup uses instead of a real boot). Nobody is
# signed in yet, so SystemParametersInfo has no desktop to act on.
# Instead we write what Explorer will read at sign-in:
#   1. the user's registry hive: Control Panel\Desktop\Wallpaper
#      (loaded from NTUSER.DAT, or HKU\<SID> if already loaded), and
#   2. the rendered cache %APPDATA%\Microsoft\Windows\Themes\
#      TranscodedWallpaper (+ clear CachedFiles), because Explorer
#      displays the cache and a stale cache can show the old picture
#      even when the registry already points at the new one.
# If the target user is ALREADY signed in (sleep wake, or they signed
# in faster than the boot task ran), preapply does nothing: changing
# then would be seen, and the logon --apply fallback handles it.
def _enable_privileges(names=("SeBackupPrivilege", "SeRestorePrivilege")):
    """Enable token privileges needed to load another user's hive.
    SYSTEM holds them; they just are not enabled by default."""
    import ctypes
    from ctypes import wintypes

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD),
                    ("HighPart", wintypes.LONG)]

    class LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

    class TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD),
                    ("Privileges", LUID_AND_ATTRIBUTES * len(names))]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    token = wintypes.HANDLE()
    TOKEN_ADJUST_PRIVILEGES = 0x0020
    TOKEN_QUERY = 0x0008
    if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(token)):
        raise OSError("OpenProcessToken failed: "
                      f"{ctypes.get_last_error()}")
    try:
        privs = TOKEN_PRIVILEGES()
        privs.PrivilegeCount = len(names)
        SE_PRIVILEGE_ENABLED = 0x00000002
        for i, name in enumerate(names):
            if not advapi32.LookupPrivilegeValueW(
                    None, name, ctypes.byref(privs.Privileges[i].Luid)):
                raise OSError(f"LookupPrivilegeValueW({name}) failed: "
                              f"{ctypes.get_last_error()}")
            privs.Privileges[i].Attributes = SE_PRIVILEGE_ENABLED
        if not advapi32.AdjustTokenPrivileges(
                token, False, ctypes.byref(privs), 0, None, None):
            raise OSError("AdjustTokenPrivileges failed: "
                          f"{ctypes.get_last_error()}")
    finally:
        kernel32.CloseHandle(token)


def user_is_signed_in(user_name: str) -> bool | None:
    """True if the target user has a live session (active or
    disconnected/locked), False if nobody/they are not signed in,
    None if it cannot be determined (caller must then skip, so a
    wallpaper is never changed in front of the user)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    target = (user_name or "").split("\\")[-1].strip().lower()
    if not target:
        return None

    class WTS_SESSION_INFO(ctypes.Structure):
        _fields_ = [("SessionId", wintypes.DWORD),
                    ("pWinStationName", wintypes.LPWSTR),
                    ("State", ctypes.c_int)]

    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    WTS_CURRENT_SERVER_HANDLE = None
    sessions = ctypes.POINTER(WTS_SESSION_INFO)()
    count = wintypes.DWORD()
    if not wtsapi32.WTSEnumerateSessionsW(
            WTS_CURRENT_SERVER_HANDLE, 0, 1,
            ctypes.byref(sessions), ctypes.byref(count)):
        log.warning("WTSEnumerateSessionsW failed: %s",
                    ctypes.get_last_error())
        return None
    # WTSActive=0, WTSConnected=1, WTSConnectQuery=2, WTSShadow=3,
    # WTSDisconnected=4: all mean the user session exists. Listen/
    # Reset/Down/Init (5-9) and the services session 0 do not.
    signed_in_states = {0, 1, 2, 3, 4}
    try:
        for i in range(count.value):
            info = sessions[i]
            if info.SessionId == 0 or info.State not in signed_in_states:
                continue
            buf = wintypes.LPWSTR()
            size = wintypes.DWORD()
            WTSUserName = 5
            if not wtsapi32.WTSQuerySessionInformationW(
                    WTS_CURRENT_SERVER_HANDLE, info.SessionId,
                    WTSUserName, ctypes.byref(buf), ctypes.byref(size)):
                continue
            try:
                name = (buf.value or "").strip().lower()
            finally:
                wtsapi32.WTSFreeMemory(buf)
            if name == target:
                return True
        return False
    finally:
        wtsapi32.WTSFreeMemory(sessions)


def profile_path_for_sid(sid: str, winreg_module=None) -> Path | None:
    """ProfileImagePath from HKLM ProfileList (authoritative, unlike
    guessing C:\\Users\\<name>)."""
    if winreg_module is None:
        if sys.platform != "win32":
            return None
        import winreg as winreg_module
    try:
        with winreg_module.OpenKey(
                winreg_module.HKEY_LOCAL_MACHINE,
                "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\"
                f"ProfileList\\{sid}") as key:
            value, _ = winreg_module.QueryValueEx(key, "ProfileImagePath")
        # REG_EXPAND_SZ may contain %SystemDrive% etc.
        return Path(os.path.expandvars(str(value)))
    except OSError:
        return None


def _write_wallpaper_values(winreg_module, root_key, image_path: Path):
    """Set Control Panel\\Desktop wallpaper values under an open hive
    root. Existing style (fill/fit/...) is preserved; only missing
    values get the fill default the logon setter effectively uses."""
    with winreg_module.CreateKeyEx(
            root_key, "Control Panel\\Desktop", 0,
            winreg_module.KEY_SET_VALUE | winreg_module.KEY_QUERY_VALUE) as key:
        winreg_module.SetValueEx(key, "Wallpaper", 0,
                                 winreg_module.REG_SZ, str(image_path))
        for name, default in (("WallpaperStyle", "10"),
                              ("TileWallpaper", "0")):
            try:
                winreg_module.QueryValueEx(key, name)
            except OSError:
                winreg_module.SetValueEx(key, name, 0,
                                         winreg_module.REG_SZ, default)
    # Settings > Background history (best effort, cosmetic).
    try:
        with winreg_module.CreateKeyEx(
                root_key,
                "Software\\Microsoft\\Windows\\CurrentVersion\\"
                "Explorer\\Wallpapers", 0,
                winreg_module.KEY_SET_VALUE) as key:
            winreg_module.SetValueEx(key, "BackgroundHistoryPath0", 0,
                                     winreg_module.REG_SZ, str(image_path))
    except OSError:
        pass


def _replace_transcoded_cache(image_path: Path, profile_path: Path) -> bool:
    """Overwrite Explorer's rendered wallpaper cache with the new
    image and clear per-resolution cached copies, so the desktop at
    sign-in shows the new picture even if Explorer trusts the cache
    over the registry path. Best effort: registry is authoritative."""
    themes = (profile_path / "AppData" / "Roaming" / "Microsoft"
              / "Windows" / "Themes")
    try:
        themes.mkdir(parents=True, exist_ok=True)
        tmp = themes / "TranscodedWallpaper.tmp"
        shutil.copyfile(image_path, tmp)
        os.replace(tmp, themes / "TranscodedWallpaper")
        cached = themes / "CachedFiles"
        if cached.is_dir():
            for old in cached.iterdir():
                try:
                    if old.is_file():
                        old.unlink()
                except OSError:
                    pass
        return True
    except OSError:
        log.warning("Could not refresh TranscodedWallpaper cache in %s",
                    themes, exc_info=True)
        return False


def set_wallpaper_prelogon(image_path: Path, sid: str,
                           profile_path: Path,
                           winreg_module=None) -> bool:
    """Point the target user's desktop at image_path before sign-in.
    Returns False (logon fallback will apply visibly instead) on any
    registry failure; the queue item is then put back by apply_next."""
    if winreg_module is None:
        if sys.platform != "win32":
            log.warning("preapply is Windows-only; not setting %s",
                        image_path)
            return False
        import winreg as winreg_module
        try:
            _enable_privileges()
        except OSError:
            log.warning("Could not enable hive privileges",
                        exc_info=True)
    image_path = image_path.resolve()
    loaded_name = None
    root_key = None
    try:
        try:
            root_key = winreg_module.OpenKey(
                winreg_module.HKEY_USERS, sid, 0,
                winreg_module.KEY_SET_VALUE
                | winreg_module.KEY_QUERY_VALUE)
            log.info("Preapply: profile hive already loaded (HKU\\%s)",
                     sid)
        except OSError:
            ntuser = profile_path / "NTUSER.DAT"
            if not ntuser.exists():
                log.error("Preapply: %s not found", ntuser)
                return False
            loaded_name = f"PinterestWallpaper-{os.getpid()}"
            winreg_module.LoadKey(winreg_module.HKEY_USERS,
                                  loaded_name, str(ntuser))
            root_key = winreg_module.OpenKey(
                winreg_module.HKEY_USERS, loaded_name, 0,
                winreg_module.KEY_SET_VALUE
                | winreg_module.KEY_QUERY_VALUE)
            log.info("Preapply: loaded hive %s", ntuser)
        _write_wallpaper_values(winreg_module, root_key, image_path)
        winreg_module.FlushKey(root_key)
    except OSError:
        log.exception("Preapply: registry write failed for %s",
                      image_path)
        return False
    finally:
        if root_key is not None:
            try:
                winreg_module.CloseKey(root_key)
            except OSError:
                pass
        if loaded_name:
            try:
                winreg_module.UnLoadKey(winreg_module.HKEY_USERS,
                                        loaded_name)
            except OSError:
                log.warning("Preapply: could not unload hive %s",
                            loaded_name, exc_info=True)
    _replace_transcoded_cache(image_path, profile_path)
    log.info("Preapply: wallpaper pre-set for sign-in: %s", image_path)
    return True


def _grant_user_modify(sid: str, runner=None) -> None:
    """Files the SYSTEM boot task writes (state/queue/history/log)
    must stay writable by the user tasks. New files inherit the data
    folder ACL, so grant the user Modify (inheritable) there. Best
    effort; failure only logs."""
    if sys.platform != "win32" or not sid:
        return
    run = runner or (lambda cmd: subprocess.run(
        cmd, capture_output=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))
    try:
        run(["icacls", str(DATA_DIR), "/grant",
             f"*{sid}:(OI)(CI)M", "/T", "/Q"])
    except Exception:
        log.warning("Preapply: icacls grant failed", exc_info=True)


def preapply_next(cfg: dict, sid: str, user_name: str,
                  profile_path: Path | None = None, setter=None,
                  signed_in_checker=None,
                  now_dt: datetime | None = None) -> bool:
    """Boot-task entry: if a change is due and the user is not signed
    in, pre-set the next wallpaper so it is already there at sign-in.
    Every skip leaves the queue untouched; the logon --apply task is
    the fallback and no-ops after a successful preapply because the
    interval timer was reset."""
    now_dt = (now_dt or datetime.now().astimezone()).astimezone()
    if is_paused():
        log.info("Preapply: rotation paused; not changing wallpaper.")
        return False
    if not change_due(cfg, now_dt=now_dt):
        log.info("Preapply: minimum interval not reached; keeping "
                 "current wallpaper.")
        return False
    checker = signed_in_checker or user_is_signed_in
    signed_in = checker(user_name)
    if signed_in is not False:
        log.info("Preapply: user %s (signed_in=%s); leaving it to the "
                 "logon apply so nothing changes in front of them.",
                 "already signed in" if signed_in else
                 "sign-in state unknown", signed_in)
        return False
    if profile_path is None:
        profile_path = profile_path_for_sid(sid)
    if profile_path is None:
        log.error("Preapply: no profile path for SID %s; leaving it "
                  "to the logon apply.", sid)
        return False
    if setter is None:
        def setter(path, _sid=sid, _profile=profile_path):
            return set_wallpaper_prelogon(path, _sid, _profile)
    changed = apply_next(cfg, setter=setter, respect_interval=True,
                         now_dt=now_dt)
    if changed:
        _grant_user_modify(sid)
    return changed



# --------------------------------------------------------------------------
# apply (logon, offline, instant)
# --------------------------------------------------------------------------
def apply_next(cfg: dict, setter=set_wallpaper, force: bool = False,
               hour: int | None = None,
               now_dt: datetime | None = None,
               respect_interval: bool = False) -> bool:
    """Set the next queued wallpaper; delete the previous file only after
    the new one is successfully set. Queue empty -> keep current.
    Paused (user kept this wallpaper) -> do nothing, unless force.

    respect_interval=True is the logon/startup path: if less than
    min_change_interval_hours passed since the last change, the
    current wallpaper and the queue are left completely untouched.
    Manual Change Wallpaper Now / Not For Me call with force=True and
    bypass the interval (and reset its timer on success)."""
    if is_paused() and not force:
        log.info("Rotation is paused (kept wallpaper); not changing it.")
        return False
    now_dt = (now_dt or datetime.now().astimezone()).astimezone()
    if respect_interval and not force:
        eligible = next_eligible_at(cfg, now_dt=now_dt)
        if eligible is not None:
            log.info("Startup apply: only %.1f of %.1f hours since the "
                     "last change (last %s, next eligible %s); keeping "
                     "current wallpaper and queue untouched.",
                     (now_dt - last_changed_at()).total_seconds() / 3600,
                     min_change_interval(cfg),
                     last_changed_at().strftime("%Y-%m-%d %H:%M"),
                     eligible.strftime("%Y-%m-%d %H:%M"))
            return False
    with FileLock():
        # Re-check under the lock: a racing boot/logon apply that
        # already changed the wallpaper reset the interval (or the
        # user paused in between), so this run must do nothing.
        if is_paused() and not force:
            log.info("Rotation is paused (kept wallpaper); not changing it.")
            return False
        if respect_interval and not force and \
                next_eligible_at(cfg, now_dt=now_dt) is not None:
            log.info("Startup apply: interval no longer due (another "
                     "apply just ran); keeping current wallpaper.")
            return False
        queue = trim_queue(cfg)
        if not queue:
            log.info("Queue empty; keeping current wallpaper.")
            return False
        item = queue.pop(pick_queue_index(
            queue, cfg, hour=hour if hour is not None else now_dt.hour))
        write_json_atomic(QUEUE_MANIFEST, queue)
        current = read_json(CURRENT_PATH, {})

    new_file = QUEUE_DIR / item["file"]
    if not new_file.exists():
        log.warning("Queued file missing: %s", new_file)
        return apply_next(cfg, setter=setter, force=force, hour=hour,
                          now_dt=now_dt,
                          respect_interval=respect_interval) \
            if load_queue() else False

    if not setter(new_file):
        # Put it back at the front; current wallpaper stays as-is.
        with FileLock():
            queue = load_queue()
            queue.insert(0, item)
            write_json_atomic(QUEUE_MANIFEST, queue)
        log.error("Failed to set wallpaper; kept current one.")
        return False

    with FileLock():
        pin_url = item.get("pin_url") or (
            f"https://www.pinterest.com/pin/{item['pin_id']}/"
            if item.get("pin_id") else "")
        write_json_atomic(CURRENT_PATH,
                          {"file": item["file"], "id": item.get("id", item["key"]),
                           "key": item["key"],
                           "pin_id": item.get("pin_id", ""),
                           "pin_url": pin_url,
                           "category": item.get("category", ""),
                           "tags": _str_list(item.get("tags"))[:20],
                           "luminance": item.get("luminance"),
                           "source": item.get("source", ""),
                           "set_at": now_dt.strftime("%Y-%m-%d %H:%M:%S")})
        _record_last_changed(now_dt)  # resets the interval timer
        history = load_history()
        if item["key"] not in history:
            history.append(item["key"])
        write_json_atomic(HISTORY_PATH, history[-cfg["history_limit"]:])
        # Delete the previously displayed file (only now, after success).
        prev_file = current.get("file") if isinstance(current, dict) else None
        if prev_file and prev_file != item["file"]:
            try:
                (QUEUE_DIR / Path(str(prev_file)).name).unlink()
                log.info("Deleted previous wallpaper %s", prev_file)
            except OSError:
                pass
    log.info("Wallpaper set from queue: %s (%s)", item["file"],
             item.get("source", ""))
    return True


def not_for_me(cfg: dict, setter=set_wallpaper,
               try_refill: bool = False, rng=None,
               now_dt: datetime | None = None,
               refill_starter=None) -> bool:
    """Block the current wallpaper forever (by feed ID), record dislike
    feedback for Muse, and replace it right away (manual action: it
    bypasses the minimum change interval and resets its timer).
    Returns True if a new wallpaper was set. An empty queue is not a
    dead end when try_refill is set: one fresh wallpaper is fetched
    synchronously, then applied. Only if the feed is unreachable (or
    has nothing suitable) does the blocked wallpaper stay on screen
    for now (deleted when the next one is set) with False returned."""
    with _apply_lock:
        current = read_json(CURRENT_PATH, {})
        if not isinstance(current, dict) or not current.get("file"):
            log.warning("No wallpaper has been set yet; nothing to block.")
            return False
        try:
            record_feedback("dislike", current=current, now_dt=now_dt)
        except Exception:  # feedback must never block the block/replace
            log.exception("Could not record dislike feedback")
        block_wallpaper(item_id=str(current.get("id") or ""),
                        pin_id=str(current.get("pin_id") or ""),
                        key=str(current.get("key") or ""))
        if is_paused():
            set_paused(False)
        if apply_next(cfg, setter=setter, force=True, now_dt=now_dt):
            maybe_refill_async(cfg, starter=refill_starter)
            return True
        if try_refill:
            log.info("Queue empty; fetching a fresh wallpaper before "
                     "replacing.")
            if _refill_one_sync(cfg, rng=rng) and apply_next(
                    cfg, setter=setter, force=True, now_dt=now_dt):
                maybe_refill_async(cfg, starter=refill_starter)
                return True
        log.warning("Blocked, but no fresh wallpaper could be fetched, "
                    "so the current wallpaper stays until a refill "
                    "replaces and deletes it.")
        return False


def open_original_pin(opener=None) -> bool:
    """Open the current wallpaper's original Pinterest pin (pin_url from
    the feed manifest) in the browser."""
    current = read_json(CURRENT_PATH, {})
    url = ""
    if isinstance(current, dict):
        url = str(current.get("pin_url") or "")
        if not url and current.get("pin_id"):
            url = f"https://www.pinterest.com/pin/{current['pin_id']}/"
    if not url:
        log.warning("No original pin link is stored for the current wallpaper.")
        return False
    log.info("Opening original pin: %s", url)
    return bool((opener or webbrowser.open)(url))


# --------------------------------------------------------------------------
# like / dislike feedback (queued locally, sent to Muse)
# --------------------------------------------------------------------------
# Wire format (server schema): one POST per feedback entry, JSON body
# with EXACTLY these keys: {"id", "category", "tags", "pin_url",
# "verdict", "ts"}. verdict is "like" or "dislike" (Keep counts as
# like, Not For Me as dislike); ts is ISO 8601 with local offset.
# Nothing personal is sent (no username, hostname or file paths).
# Config "feedback_key" is sent as the x-feedback-key header; it is a
# public append-only insert key, never a read/admin key. Keywords
# updates are NOT accepted by the server, so they are queued locally
# only (local_only) and never POSTed.
# Queue entries on disk carry extra local-only fields (_qid, _attempts,
# _next_try_at) that are stripped before sending.
FEEDBACK_PAYLOAD_KEYS = ("id", "category", "tags", "pin_url",
                         "verdict", "ts")
FEEDBACK_MAX_PER_RUN = 10       # max POST attempts per sender run
FEEDBACK_BACKOFF_BASE = 60      # seconds, doubled per failed attempt
FEEDBACK_BACKOFF_CAP = 6 * 3600
FEEDBACK_HISTORY_LIMIT = 1000


def _feedback_entries(path: Path) -> list[dict]:
    data = read_json(path, [])
    if not isinstance(data, list):
        return []
    entries = []
    for e in data:
        if not isinstance(e, dict):
            continue
        if e.get("id") and e.get("verdict") in ("like", "dislike"):
            entries.append(e)
        elif e.get("type") == "keywords" and isinstance(
                e.get("keywords"), list):
            entries.append(e)
    return entries


def load_feedback_queue() -> list[dict]:
    return _feedback_entries(FEEDBACK_QUEUE_PATH)


def load_feedback_history() -> list[dict]:
    return _feedback_entries(FEEDBACK_HISTORY_PATH)


def pending_feedback_count() -> int:
    """Entries waiting to be POSTed (local-only keywords excluded)."""
    return sum(1 for e in load_feedback_queue() if not e.get("local_only"))


def feedback_counts() -> dict:
    history = load_feedback_history()
    return {
        "liked": sum(1 for e in history if e.get("verdict") == "like"),
        "disliked": sum(1 for e in history if e.get("verdict") == "dislike"),
        "sent": sum(1 for e in history if e.get("sent")),
        "pending": pending_feedback_count(),
    }


def record_feedback(verdict: str, current: dict | None = None,
                    now_dt: datetime | None = None) -> dict | None:
    """Queue like/dislike feedback for the current wallpaper and log it
    in feedback-history.json. Returns the payload, or None if no
    wallpaper has been set yet. Sending is the caller's job (see
    send_pending_feedback / send_feedback_async); the queue is durable,
    so feedback survives restarts and offline periods."""
    if verdict not in ("like", "dislike"):
        raise ValueError(f"verdict must be 'like' or 'dislike', got {verdict!r}")
    if current is None:
        current = read_json(CURRENT_PATH, {})
    if not isinstance(current, dict) or not current.get("file"):
        log.warning("No wallpaper has been set yet; no feedback recorded.")
        return None
    wallpaper_id = str(current.get("id") or current.get("key") or "").strip()
    if not wallpaper_id:
        log.warning("Current wallpaper has no id; no feedback recorded.")
        return None
    pin_url = str(current.get("pin_url") or "")
    if not pin_url and current.get("pin_id"):
        pin_url = f"https://www.pinterest.com/pin/{current['pin_id']}/"
    now_dt = (now_dt or datetime.now().astimezone()).astimezone()
    payload = {
        "id": wallpaper_id,
        "category": str(current.get("category")
                        or current.get("source") or ""),
        "tags": _str_list(current.get("tags"))[:20],
        "pin_url": pin_url,
        "verdict": verdict,
        "ts": now_dt.isoformat(timespec="seconds"),
    }
    qid = uuid.uuid4().hex
    with FileLock():
        queue = load_feedback_queue()
        queue.append({**payload, "_qid": qid, "_attempts": 0,
                      "_next_try_at": 0})
        write_json_atomic(FEEDBACK_QUEUE_PATH, queue)
        history = load_feedback_history()
        history.append({**payload, "_qid": qid, "sent": False})
        write_json_atomic(FEEDBACK_HISTORY_PATH,
                          history[-FEEDBACK_HISTORY_LIMIT:])
    log.info("Feedback queued: %s %s (%d pending)", verdict, wallpaper_id,
             len(queue))
    return payload


def like_current(now_dt: datetime | None = None) -> dict | None:
    """'I Like This Wallpaper': feedback only. Does NOT save to
    Favorites, does NOT pause rotation, does NOT change the wallpaper
    (that is what Keep This Wallpaper is for)."""
    return record_feedback("like", now_dt=now_dt)


def record_keywords_feedback(keywords: list[str],
                             now_dt: datetime | None = None) -> dict:
    """Record a taste-keywords update locally. The feedback server
    only accepts like/dislike verdicts, so keywords entries are
    local_only: kept in the queue/history files for the record, never
    POSTed. Muse reads config keywords when the user tells her."""
    now_dt = (now_dt or datetime.now().astimezone()).astimezone()
    payload = {"type": "keywords",
               "keywords": [str(k) for k in keywords],
               "ts": now_dt.isoformat(timespec="seconds")}
    qid = uuid.uuid4().hex
    with FileLock():
        queue = load_feedback_queue()
        queue.append({**payload, "_qid": qid, "_attempts": 0,
                      "_next_try_at": 0, "local_only": True})
        write_json_atomic(FEEDBACK_QUEUE_PATH, queue)
        history = load_feedback_history()
        history.append({**payload, "_qid": qid, "sent": False,
                        "local_only": True})
        write_json_atomic(FEEDBACK_HISTORY_PATH,
                          history[-FEEDBACK_HISTORY_LIMIT:])
    log.info("Keywords update recorded locally: %s", payload["keywords"])
    return payload


def _feedback_payload(entry: dict) -> dict:
    payload = {key: entry.get(key, "") for key in FEEDBACK_PAYLOAD_KEYS}
    payload["tags"] = _str_list(entry.get("tags"))[:20]
    return payload


def send_pending_feedback(cfg: dict, opener=None, timeout: float = 10,
                          max_per_run: int = FEEDBACK_MAX_PER_RUN,
                          now_epoch: float | None = None,
                          force: bool = False) -> int:
    """POST queued feedback to config feedback_url, one JSON object per
    entry. Returns how many were sent. Sent entries are removed from
    the queue and marked sent in history; on the first failure the run
    stops (no hammering), that entry stays queued with exponential
    backoff, and the rest wait for the next run. Placeholder/unset URL
    = queue locally only, no network, no error spam. HTTPS is enforced
    except localhost (tests). Never raises."""
    queue = [e for e in load_feedback_queue() if not e.get("local_only")]
    if not queue:
        return 0
    if not feedback_is_configured(cfg):
        log.info("feedback_url is not set yet (%s); %d feedback "
                 "entr%s queued locally only.",
                 FEEDBACK_URL_PLACEHOLDER, len(queue),
                 "y" if len(queue) == 1 else "ies")
        return 0
    url = str(cfg["feedback_url"]).strip()
    if not _feed_url_allowed(url):
        log.warning("feedback_url must be an https:// address; "
                    "refusing %r (feedback stays queued)", url)
        return 0
    now_epoch = time.time() if now_epoch is None else now_epoch
    due = [e for e in queue
           if force or float(e.get("_next_try_at") or 0) <= now_epoch]
    if not due:
        log.info("Feedback send backed off; %d entr%s still queued.",
                 len(queue), "y" if len(queue) == 1 else "ies")
        return 0
    # One sender at a time across processes (tray thread vs refill vs
    # logon apply); if another sender is active, leave it to them.
    send_lock = FileLock(FEEDBACK_QUEUE_PATH.parent / ".feedback-send.lock",
                         timeout=0)
    try:
        send_lock.__enter__()
    except TimeoutError:
        log.info("Another feedback sender is active; skipping.")
        return 0
    sent_qids: list[str] = []
    failed: tuple[str, int, float] | None = None  # qid, attempts, next_try
    try:
        headers = {"Content-Type": "application/json",
                   "User-Agent": USER_AGENT}
        key = str(cfg.get("feedback_key") or "").strip()
        if key:
            headers["X-Feedback-Key"] = key
        for entry in due[:max(1, max_per_run)]:
            body = json.dumps(_feedback_payload(entry)).encode("utf-8")
            request = urllib.request.Request(
                url, data=body, headers=headers, method="POST")
            try:
                with (opener or urllib.request.urlopen)(
                        request, timeout=timeout) as response:
                    status = getattr(response, "status", None)
                    if status is None and hasattr(response, "getcode"):
                        status = response.getcode()
                    try:
                        response.read(4096)
                    except Exception:
                        pass
                if status is None or not (200 <= int(status) < 300):
                    raise OSError(f"feedback endpoint returned {status}")
            except Exception as exc:  # offline, HTTP error, timeout, ...
                attempts = int(entry.get("_attempts") or 0) + 1
                backoff = min(FEEDBACK_BACKOFF_CAP,
                              FEEDBACK_BACKOFF_BASE * (2 ** (attempts - 1)))
                failed = (str(entry.get("_qid") or ""), attempts,
                          now_epoch + backoff)
                log.warning("Feedback send failed (%s); keeping %d "
                            "queued, next try in %ds.",
                            exc, len(queue) - len(sent_qids), backoff)
                break
            sent_qids.append(str(entry.get("_qid") or ""))
    finally:
        if sent_qids or failed:
            # Re-read under the main lock so entries recorded while we
            # were sending are not lost.
            with FileLock():
                fresh = load_feedback_queue()
                kept = []
                for entry in fresh:
                    qid = str(entry.get("_qid") or "")
                    if qid and qid in sent_qids:
                        continue
                    if failed and qid == failed[0]:
                        entry = {**entry, "_attempts": failed[1],
                                 "_next_try_at": failed[2]}
                    kept.append(entry)
                write_json_atomic(FEEDBACK_QUEUE_PATH, kept)
                if sent_qids:
                    history = load_feedback_history()
                    for entry in history:
                        if str(entry.get("_qid") or "") in sent_qids:
                            entry["sent"] = True
                            entry["sent_at"] = datetime.now().astimezone(
                                ).isoformat(timespec="seconds")
                    write_json_atomic(FEEDBACK_HISTORY_PATH, history)
        send_lock.__exit__()
    if sent_qids:
        log.info("Feedback sent: %d entr%s, %d still queued.",
                 len(sent_qids), "y" if len(sent_qids) == 1 else "ies",
                 pending_feedback_count())
    return len(sent_qids)


def send_feedback_async(cfg: dict, starter=None):
    """Send queued feedback on a background daemon thread so the tray
    never freezes. Returns the thread, or None if there is nothing to
    send / no endpoint configured yet (feedback stays queued)."""
    if not feedback_is_configured(cfg) or not pending_feedback_count():
        return None

    def work() -> None:
        try:
            send_pending_feedback(cfg)
        except Exception:
            log.exception("Background feedback send failed")

    if starter is not None:
        return starter(work)
    thread = threading.Thread(target=work, daemon=True,
                              name="feedback-sender")
    thread.start()
    return thread


# --------------------------------------------------------------------------
# refill (background, gentle, online)
# --------------------------------------------------------------------------
def refill(cfg: dict, limit: int | None = None,
           rng: random.Random | None = None, fetcher=fetch_feed,
           downloader=download_image, feedback_opener=None) -> int:
    """Top the queue up to queue_size from the feed. Returns how many
    were added. One run fills the queue back to full: refill_max_per_run
    is only a floor (an explicit limit overrides it, e.g. limit=1 for
    the fetch-one-then-apply path, or the install preload), with pauses
    between downloads. Also sends any queued Like/Not For Me feedback.
    Refill NEVER changes the wallpaper: changes happen only at startup
    (subject to the minimum interval) or by manual tray action."""
    try:
        send_pending_feedback(cfg, opener=feedback_opener)
    except Exception:  # feedback must never break refill
        log.exception("Feedback send during refill failed")
    rng = rng or random.Random()
    with FileLock():
        queue = trim_queue(cfg)
    needed = cfg["queue_size"] - len(queue)
    if needed <= 0:
        log.info("Queue already full (%d).", len(queue))
        return 0
    # Fill to full in one run; refill_max_per_run (default 5) is a
    # floor so old configs keep working, never a reason to leave an
    # empty queue at 5/15 for hours.
    cap = max(cfg["refill_max_per_run"], needed) if limit is None else limit
    target = min(needed, cap)
    log.info("Refill: queue %d/%d, adding up to %d",
             len(queue), cfg["queue_size"], target)

    blocked = load_blocklist()
    exclude = set(load_history()) \
        | {item["key"] for item in queue} \
        | {str(item.get("id")) for item in queue} \
        | set(blocked["ids"]) | set(blocked["keys"]) \
        | set(blocked["pin_ids"])
    current = read_json(CURRENT_PATH, {})
    if isinstance(current, dict):
        for field in ("key", "id", "pin_id"):
            if current.get(field):
                exclude.add(str(current[field]))

    pool = fetcher(cfg)
    if not pool:
        log.warning("No wallpapers from the feed (offline, feed_url not "
                    "set, or empty manifest); queue unchanged.")
        return 0

    ranked = rank_candidates(pool, cfg, exclude, rng)
    if not ranked:
        log.warning("No suitable new wallpapers in the feed (all already "
                    "seen, blocked, portrait, or too small).")
        return 0

    added = 0
    attempts = 0
    max_bytes = int(cfg["max_queue_mb"] * 1024 * 1024)
    for cand in ranked:
        if added >= target or attempts >= target * 4:
            break
        attempts += 1
        file_stem = candidate_key(cand["id"])
        tmp_file = QUEUE_DIR / f".tmp-{file_stem}.img"
        final_name = f"wp-{file_stem}.jpg"
        final_file = QUEUE_DIR / final_name
        if not downloader(cand["url"], tmp_file):
            continue
        size = verify_and_convert(tmp_file, final_file, cfg)
        try:
            tmp_file.unlink()
        except OSError:
            pass
        if size is None:
            try:
                final_file.unlink()
            except OSError:
                pass
            continue
        with FileLock():
            queue = load_queue()
            if cand["id"] in {i["key"] for i in queue}:
                final_file.unlink(missing_ok=True)
                continue
            if max_bytes and queue_bytes(queue) + final_file.stat().st_size > max_bytes:
                log.info("Queue size cap reached; stopping refill.")
                final_file.unlink(missing_ok=True)
                break
            # Manifest luminance wins; compute with Pillow only as fallback.
            lum = cand.get("luminance")
            if lum is None:
                lum = average_luminance(final_file)
            queue.append({"id": cand["id"], "key": cand["id"],
                          "pin_url": cand.get("pin_url", ""),
                          "url": cand["url"],
                          "category": cand.get("category", ""),
                          "tags": _str_list(cand.get("tags"))[:20],
                          "source": cand.get("source", "feed"),
                          "width": size[0], "height": size[1],
                          "luminance": round(lum, 4) if lum is not None else None,
                          "file": final_name,
                          "added": time.strftime("%Y-%m-%d %H:%M:%S")})
            write_json_atomic(QUEUE_MANIFEST, queue)
        exclude.add(cand["id"])
        added += 1
        log.info("Queued %s (%dx%d, %s)", final_name, size[0], size[1],
                 cand.get("source", "feed"))
        if cfg["download_pause_seconds"] and added < target:
            time.sleep(cfg["download_pause_seconds"])

    with FileLock():
        trim_queue(cfg)
    log.info("Refill done: added %d, queue now %d/%d",
             added, len(load_queue()), cfg["queue_size"])
    return added


def refill_threshold(cfg: dict) -> int:
    """Queue level below which a change triggers a background top-up
    (10 for the default queue of 15)."""
    return max(1, (cfg["queue_size"] * 2) // 3)


def refill_async(cfg: dict, starter=None):
    """Top the queue up on a background daemon thread, single-flight:
    if a refill is already running (or scheduled), returns None and
    spawns nothing, however many rapid clicks ask. Returns the thread
    (or the starter's return value in tests)."""
    if not _refill_lock.acquire(blocking=False):
        log.info("Refill already running; not starting another.")
        return None

    def work() -> None:
        try:
            refill(cfg)
        except Exception:
            log.exception("Background refill failed")
        finally:
            _refill_lock.release()

    try:
        if starter is not None:
            return starter(work)
        thread = threading.Thread(target=work, daemon=True,
                                  name="queue-refill")
        thread.start()
        return thread
    except Exception:
        _refill_lock.release()
        raise


def maybe_refill_async(cfg: dict, starter=None):
    """After a successful change: if the queue dropped below the
    threshold, start a background top-up immediately instead of
    waiting hours for the scheduled refill. No-op when the queue is
    healthy or no feed is configured."""
    if not feed_is_configured(cfg):
        return None
    queued = len(load_queue())
    if queued >= refill_threshold(cfg):
        return None
    log.info("Queue low (%d/%d); refilling in the background.",
             queued, cfg["queue_size"])
    return refill_async(cfg, starter=starter)


def _refill_one_sync(cfg: dict, rng=None) -> int:
    """Fetch ONE fresh wallpaper synchronously (the empty-queue
    Change Now / Not For Me path: a few seconds' wait, then apply).
    Waits for an already-running background refill instead of racing
    it; returns how many were added (0 = feed unreachable / nothing
    suitable, caller keeps the current wallpaper)."""
    if not _refill_lock.acquire(timeout=120):
        log.warning("Background refill still running; not fetching "
                    "another wallpaper in parallel.")
        return 0
    try:
        if load_queue():
            return 0  # the background refill already delivered
        return refill(cfg, limit=1, rng=rng)
    finally:
        _refill_lock.release()


def change_now(cfg: dict, setter=set_wallpaper, rng=None,
               now_dt: datetime | None = None,
               refill_starter=None) -> bool:
    """Manual Change Wallpaper Now. Bypasses the startup interval and
    the pause (the tray unpauses first), resets the interval timer.
    An empty queue is never a dead end: one fresh wallpaper is
    fetched synchronously and then applied. Returns False only when
    nothing could be set (feed unreachable / nothing suitable /
    setter failed) - the current wallpaper is kept then. After a
    successful change that leaves the queue low, a background refill
    tops it back up. Rapid clicks serialise on _apply_lock."""
    with _apply_lock:
        if not load_queue():
            log.info("Queue empty; fetching a fresh wallpaper first.")
            _refill_one_sync(cfg, rng=rng)
        if not apply_next(cfg, setter=setter, force=True,
                          now_dt=now_dt):
            return False
        maybe_refill_async(cfg, starter=refill_starter)
        return True


# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pinterest wallpaper changer (curated feed edition)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preapply", action="store_true",
                      help="boot task (SYSTEM, before logon): pre-set "
                           "the next wallpaper if the interval passed "
                           "and the user is not signed in yet")
    mode.add_argument("--apply", action="store_true",
                      help="startup apply: set next queued wallpaper if "
                           "the minimum change interval has passed "
                           "(logon task, offline)")
    mode.add_argument("--like", action="store_true",
                      help="like the current wallpaper (feedback for "
                           "Muse; rotation continues, nothing is saved)")
    mode.add_argument("--refill", action="store_true",
                      help="top up the queue from the feed (background task)")
    mode.add_argument("--dry-run", action="store_true",
                      help="fetch the feed and show what would be queued")
    mode.add_argument("--keep", action="store_true",
                      help="save current wallpaper to Favorites + pause rotation")
    mode.add_argument("--resume", action="store_true",
                      help="resume rotation after --keep")
    mode.add_argument("--not-for-me", action="store_true",
                      help="block current wallpaper forever and replace it now")
    mode.add_argument("--open-pin", action="store_true",
                      help="open the current wallpaper's original Pinterest pin")
    mode.add_argument("--status", action="store_true",
                      help="show paused/current/queue/favorites status")
    parser.add_argument("--force", action="store_true",
                        help="with --apply: change even if paused (and unpause)")
    parser.add_argument("--limit", type=int, default=None,
                        help="max downloads this refill run (install preload)")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--user-sid", default="",
                        help="with --preapply: target user SID")
    parser.add_argument("--user-name", default="",
                        help="with --preapply: target user DOMAIN\\name")
    parser.add_argument("--profile-path", default="",
                        help="with --preapply: target profile folder "
                             "(default: read from the registry)")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    cfg = load_config()
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random()

    try:
        if args.dry_run:
            if not feed_is_configured(cfg):
                print("feed_url is not set in config.json yet "
                      f"({FEED_URL_PLACEHOLDER}), so there is no feed to check.")
                return 1
            cands = fetch_feed(cfg)
            ranked = rank_candidates(cands, cfg, set(load_history()), rng)
            print(f"Feed: {len(cands)} wallpapers, {len(ranked)} usable "
                  f"(not seen before, landscape, big enough)")
            for cand in ranked[:5]:
                print(f"  {cand['width']}x{cand['height']}  "
                      f"[{cand['category'] or 'feed'}] {cand['id']}  {cand['url']}")
            return 0
        if args.keep:
            saved = keep_current()
            if saved:
                send_pending_feedback(cfg, timeout=8)
                print(f"Saved: {saved}")
                print("The wallpaper will not change now. To start again, run "
                      "'Resume Wallpaper Changes'.")
                return 0
            print("No wallpaper has been set yet, so nothing was saved.")
            return 1
        if args.resume:
            set_paused(False)
            print("Rotation resumed. A new wallpaper will be set at next PC startup.")
            print("To change it right now, run 'Change Wallpaper Now'.")
            return 0
        if args.like:
            if not like_current():
                print("No wallpaper has been set yet, so there is "
                      "nothing to like.")
                return 1
            send_pending_feedback(cfg, timeout=8)
            if feedback_is_configured(cfg) and not pending_feedback_count():
                print("Liked! Thanks - Muse will learn your taste. "
                      "Rotation continues as normal.")
            else:
                print("Liked! Thanks - Muse will learn your taste. "
                      "Feedback is saved and will be sent when the "
                      "feedback endpoint is set / you are online. "
                      "Rotation continues as normal.")
            return 0
        if args.not_for_me:
            replaced = not_for_me(cfg, try_refill=True, rng=rng)
            send_pending_feedback(cfg, timeout=8)
            if replaced:
                print("Blocked. That wallpaper will never come back, and a "
                      "new one has been set. Muse noted the dislike.")
                return 0
            current = read_json(CURRENT_PATH, {})
            if isinstance(current, dict) and current.get("file"):
                print("Blocked. That wallpaper will never come back. No "
                      "fresh wallpaper could be fetched right now "
                      "(offline, or nothing new in the feed), so it "
                      "stays on screen until a refill replaces and "
                      "deletes it. Muse noted the dislike.")
            else:
                print("No wallpaper has been set yet, so nothing was blocked.")
            return 0
        if args.open_pin:
            if open_original_pin():
                print("Opening the original pin in your browser...")
                return 0
            print("No original pin link is stored for the current wallpaper yet.")
            return 1
        if args.status:
            current = read_json(CURRENT_PATH, {})
            favs = len(list(FAVORITES_DIR.glob("*.jpg"))) if FAVORITES_DIR.exists() else 0
            print(f"Feed URL set: {'yes' if feed_is_configured(cfg) else 'NO - feed_url in config.json still needs the real address'}")
            print(f"Taste keywords (reference): {', '.join(cfg['keywords']) or '-'}")
            print(f"Paused (keeping current): {'YES' if is_paused() else 'no'}")
            print(f"Current wallpaper: {current.get('file', '-') if isinstance(current, dict) else '-'}"
                  f"  ({current.get('source', '') if isinstance(current, dict) else ''})")
            print(f"Ready in queue: {len(load_queue())}/{cfg['queue_size']}")
            print(f"Saved in Favorites: {favs}")
            blocked = load_blocklist()
            print(f"Blocked with 'Not For Me': {len(set(blocked['ids']) | set(blocked['keys']))}")
            interval = min_change_interval(cfg)
            if interval > 0:
                print(f"Minimum change interval: {interval:g} hours "
                      f"(changes only at startup, never while the PC is on)")
            else:
                print("Minimum change interval: off (changes at every "
                      "startup, never while the PC is on)")
            last = last_changed_at()
            print(f"Last wallpaper change: "
                  f"{last.strftime('%Y-%m-%d %H:%M') if last else 'never yet'}")
            eligible = next_eligible_at(cfg)
            if is_paused():
                print("Next change: none while paused (kept wallpaper)")
            elif eligible is not None:
                print(f"Next change eligible: at the first startup after "
                      f"{eligible.strftime('%Y-%m-%d %H:%M')}")
            else:
                print("Next change eligible: at next startup "
                      "(pre-set before sign-in by the boot task)")
            counts = feedback_counts()
            print(f"Feedback endpoint set: "
                  f"{'yes' if feedback_is_configured(cfg) else 'NO - feedback_url in config.json still needs the real address; feedback is queued locally'}")
            print(f"Pending feedback to send: {counts['pending']}")
            print(f"Feedback given: {counts['liked']} liked, "
                  f"{counts['disliked']} disliked ({counts['sent']} sent)")
            if isinstance(current, dict) and current.get("pin_url"):
                print(f"Original pin: {current['pin_url']}")
            return 0
        if args.preapply:
            if not args.user_sid or not args.user_name:
                log.error("--preapply needs --user-sid and --user-name")
                return 2
            preapply_next(
                cfg, sid=args.user_sid, user_name=args.user_name,
                profile_path=(Path(args.profile_path)
                              if args.profile_path else None))
            return 0  # never fail boot
        if args.apply:
            # Startup/logon path: the ONLY automatic change, gated by
            # the minimum interval. --force is a manual bypass.
            if args.force and is_paused():
                set_paused(False)
            apply_next(cfg, force=args.force,
                       respect_interval=not args.force)
            if pending_feedback_count():
                send_pending_feedback(cfg, timeout=8)
            # Startup change (or a skipped one) must not leave a low
            # queue waiting hours for the scheduled refill. This task
            # runs hidden after logon and the wallpaper is already
            # set, so topping up here blocks nobody. Refill never
            # changes the wallpaper itself.
            if feed_is_configured(cfg) and \
                    len(load_queue()) < refill_threshold(cfg):
                log.info("Queue low after startup apply (%d/%d); "
                         "refilling now.", len(load_queue()),
                         cfg["queue_size"])
                refill(cfg, rng=rng)
            return 0  # never fail logon
        if args.refill:
            refill(cfg, limit=args.limit, rng=rng)
            return 0
        # Manual run: make sure the queue has something, then apply.
        if not load_queue():
            refill(cfg, limit=args.limit or cfg["queue_size"], rng=rng)
        else:
            refill(cfg, limit=args.limit, rng=rng)
        if sys.platform == "win32":
            apply_next(cfg)
        else:
            log.info("Not Windows: queue refilled, wallpaper not set.")
            print(f"Queue: {len(load_queue())}/{cfg['queue_size']} wallpapers ready.")
        return 0
    except TimeoutError as exc:
        log.warning(str(exc))
        return 0
    except Exception:
        log.exception("Unexpected error")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
