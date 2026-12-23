#!/usr/bin/env python3
"""
Self-update for the Pinterest Wallpaper Changer.

How it works
------------
* The installed version lives in the VERSION file next to this module
  (semver, e.g. "1.1.0"). It is shown in the app window.
* Updates are published as GitHub Releases on the public repo
  sushilbyte7/pinterest-wallpaper. Each release carries two assets:
  pinterest-wallpaper-vX.Y.Z.zip and the same name + ".sha256".
* The tray checks for a newer release at startup and then at most
  once a day (state in data/update-state.json). If one exists it
  shows ONE notification and the tray menu / app banner offer
  "Update available: vX.Y.Z". Choosing "Later" snoozes that exact
  version - it is never nagged about again; the next version still
  shows. "Check for Updates" in the tray menu checks immediately.
* Updating is one click and careful:
    1. download the release zip + its .sha256 over HTTPS, only from
       that repo's release URLs;
    2. verify the SHA-256 - a mismatch aborts before anything is
       touched;
    3. extract to a temp folder (zip-slip guarded) and check the
       extracted VERSION matches the release;
    4. back up the current code to data/update-backup/;
    5. copy the new code over the install folder, NEVER touching
       config.json (your feed/feedback settings), data/ (queue,
       history, blocklist) or Favorites/;
    6. restart the tray (and re-run install.bat only if the
       installer itself changed - that is the one case a Windows
       UAC prompt may appear, for the pre-logon boot task).
  Any failure mid-copy rolls back from the backup, so the old
  version keeps running untouched.

The release zip contains privacy-scrubbed code (blank config
placeholders, no feed address or keys) plus the bundled UI fonts.
Your real config.json on this PC is preserved either way.

Manual use:
    python updater.py --check    # is a newer release available?
    python updater.py --update   # download + install it now
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
VERSION_PATH = BASE_DIR / "VERSION"
STATE_PATH = DATA_DIR / "update-state.json"
BACKUP_DIR = DATA_DIR / "update-backup"

REPO = "sushilbyte7/pinterest-wallpaper"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
MAX_ZIP_BYTES = 64 * 1024 * 1024
USER_AGENT = "PinterestWallpaper-Updater"

# Never overwritten by an update, whatever the zip contains.
PRESERVE_TOP = {"config.json", "data", "Favorites", "__pycache__"}

log = logging.getLogger("wallpaper")


# --------------------------------------------------------------------------
# versions
# --------------------------------------------------------------------------
def parse_version(text) -> tuple[int, ...] | None:
    """'v1.2.3' / '1.2' -> (1, 2, 3) / (1, 2, 0); None if not semver-ish."""
    match = re.fullmatch(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?",
                         str(text or "").strip())
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def current_version(base_dir: Path | None = None) -> str:
    try:
        text = ((base_dir or BASE_DIR) / "VERSION").read_text(
            encoding="utf-8").strip()
    except OSError:
        return "0.0.0"
    return text.lstrip("v") if parse_version(text) else "0.0.0"


def is_newer(candidate: str, current: str) -> bool:
    cand, cur = parse_version(candidate), parse_version(current)
    return bool(cand and cur and cand > cur)


# --------------------------------------------------------------------------
# state (last check, snoozed version, known update)
# --------------------------------------------------------------------------
def load_state(state_path: Path | None = None) -> dict:
    try:
        data = json.loads((state_path or STATE_PATH).read_text(
            encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict, state_path: Path | None = None) -> None:
    path = state_path or STATE_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        log.exception("Could not save update state")


def snooze(version: str, state_path: Path | None = None) -> None:
    """'Later' for this version: never nag about it again."""
    state = load_state(state_path)
    state["snoozed_version"] = str(version).lstrip("v")
    save_state(state, state_path)


def pending_update(state_path: Path | None = None,
                   base_dir: Path | None = None) -> dict | None:
    """The known, non-snoozed update from the last check (no network).
    Used by the tray menu label and the app banner."""
    state = load_state(state_path)
    info = state.get("available")
    if not isinstance(info, dict) or not info.get("version"):
        return None
    if not is_newer(info["version"], current_version(base_dir)):
        return None
    if state.get("snoozed_version") == str(info["version"]).lstrip("v"):
        return None
    return info


# --------------------------------------------------------------------------
# release lookup (GitHub Releases API, public repo, no token)
# --------------------------------------------------------------------------
def _asset_url_allowed(url: str) -> bool:
    """Only this repo's own release downloads, over HTTPS."""
    try:
        parts = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return (parts.scheme == "https"
            and parts.netloc == "github.com"
            and parts.path.startswith(f"/{REPO}/releases/download/"))


def parse_release(payload) -> dict | None:
    """Latest-release JSON -> {version, zip_url, sha256_url, notes}
    or None when it is not a usable release of this app."""
    if not isinstance(payload, dict):
        return None
    version = str(payload.get("tag_name") or "").strip().lstrip("v")
    if not parse_version(version):
        return None
    zip_url = sha_url = ""
    for asset in payload.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not _asset_url_allowed(url):
            continue
        if name.endswith(".zip"):
            zip_url = url
        elif name.endswith(".zip.sha256"):
            sha_url = url
    if not zip_url or not sha_url:
        return None
    return {"version": version, "zip_url": zip_url,
            "sha256_url": sha_url,
            "notes": str(payload.get("body") or "")[:2000]}


def _fetch(url: str, opener=None, timeout: int = 30,
           max_bytes: int = MAX_ZIP_BYTES) -> bytes:
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"download too large: {url}")
    return data


def check_for_update(opener=None, force: bool = False,
                     state_path: Path | None = None,
                     base_dir: Path | None = None,
                     now: float | None = None) -> dict | None:
    """Ask GitHub for the latest release. Returns update info when a
    newer, non-snoozed version exists, else None. Throttled to once
    a day unless force=True (manual "Check for Updates", which also
    ignores snooze). Network failure is silent: None, retry tomorrow.
    """
    now = time.time() if now is None else now
    state = load_state(state_path)
    if not force and now - float(state.get("last_check") or 0) \
            < CHECK_INTERVAL_SECONDS:
        return pending_update(state_path, base_dir)
    try:
        payload = json.loads(_fetch(
            RELEASES_API, opener=opener, max_bytes=1024 * 1024))
    except Exception:
        log.info("Update check failed (offline?); will retry later.")
        state["last_check"] = now
        save_state(state, state_path)
        return pending_update(state_path, base_dir) if not force else None
    info = parse_release(payload)
    state["last_check"] = now
    if info and is_newer(info["version"], current_version(base_dir)):
        state["available"] = info
    else:
        state.pop("available", None)
        info = None
    save_state(state, state_path)
    if info and not force and \
            state.get("snoozed_version") == info["version"]:
        return None
    if info:
        log.info("Update available: v%s (installed v%s).",
                 info["version"], current_version(base_dir))
    return info


# --------------------------------------------------------------------------
# download + verify + apply (with backup / rollback)
# --------------------------------------------------------------------------
def _safe_extract(zip_path: Path, dest: Path) -> Path:
    """Extract, refusing absolute / parent-escaping entries. Returns
    the folder that contains VERSION (zip root or one subfolder)."""
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        for name in archive.namelist():
            target = (dest / name).resolve()
            if not str(target).startswith(str(dest.resolve())):
                raise ValueError(f"unsafe path in update zip: {name}")
        archive.extractall(dest)
    if (dest / "VERSION").exists():
        return dest
    subdirs = [p for p in dest.iterdir() if p.is_dir()]
    for sub in subdirs:
        if (sub / "VERSION").exists():
            return sub
    raise ValueError("update zip has no VERSION file")


def _code_files(root: Path) -> list[Path]:
    """Relative paths of code files under root (preserved names and
    caches excluded) - the set an update may overwrite / back up."""
    files = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if rel.parts[0] in PRESERVE_TOP or "__pycache__" in rel.parts:
            continue
        files.append(rel)
    return files


def _copy_files(src_root: Path, dst_root: Path,
                rel_files: list[Path]) -> None:
    for rel in rel_files:
        target = dst_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_root / rel, target)


def apply_update(info: dict, opener=None,
                 base_dir: Path | None = None) -> tuple[bool, str]:
    """Download, verify and install one release. Returns (ok, msg).
    config.json / data / Favorites are never touched; any failure
    after the backup restores the previous code."""
    base = base_dir or BASE_DIR
    version = str(info.get("version") or "").lstrip("v")
    if not is_newer(version, current_version(base)):
        return False, f"v{version} is not newer than the installed " \
                      f"v{current_version(base)}."
    if not (_asset_url_allowed(str(info.get("zip_url") or ""))
            and _asset_url_allowed(str(info.get("sha256_url") or ""))):
        return False, "Update download address was not trusted; aborted."
    work = Path(tempfile.mkdtemp(prefix="wallpaper-update-"))
    backup = base / "data" / "update-backup"
    added: list[Path] = []
    backed_up = False
    try:
        zip_bytes = _fetch(info["zip_url"], opener=opener, timeout=120)
        sha_text = _fetch(info["sha256_url"], opener=opener,
                          max_bytes=4096).decode("utf-8", "replace")
        expected = sha_text.split()[0].lower() if sha_text.split() else ""
        actual = hashlib.sha256(zip_bytes).hexdigest()
        if not re.fullmatch(r"[0-9a-f]{64}", expected) \
                or actual != expected:
            log.warning("Update checksum mismatch; aborting untouched.")
            return False, ("Update download failed its checksum "
                           "check, so nothing was changed.")
        zip_path = work / "update.zip"
        zip_path.write_bytes(zip_bytes)
        new_root = _safe_extract(zip_path, work / "extracted")
        if current_version(new_root) != version:
            return False, ("Update package version did not match the "
                           "release; nothing was changed.")
        new_files = _code_files(new_root)
        if not new_files:
            return False, "Update package was empty; nothing changed."

        # Back up current code (one backup kept, replaced each time).
        if backup.exists():
            shutil.rmtree(backup)
        backup.mkdir(parents=True)
        old_files = _code_files(base)
        _copy_files(base, backup, old_files)
        (backup / ".backup-version").write_text(
            current_version(base), encoding="utf-8")
        backed_up = True

        added = [rel for rel in new_files if not (base / rel).exists()]
        _copy_files(new_root, base, new_files)
    except Exception as exc:
        log.exception("Update to v%s failed", version)
        if backed_up:
            try:
                for rel in added:
                    (base / rel).unlink(missing_ok=True)
                _copy_files(backup, base, _code_files(backup))
                log.info("Rolled back to v%s after failed update.",
                         current_version(base))
            except Exception:
                log.exception("Rollback also failed; backup is in %s",
                              backup)
        return False, (f"Update failed ({exc}); the previous version "
                       "was restored and keeps running.")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    state = load_state(base / "data" / "update-state.json")
    state.pop("available", None)
    state.pop("snoozed_version", None)
    state["last_check"] = time.time()
    save_state(state, base / "data" / "update-state.json")
    log.info("Updated to v%s.", version)
    return True, f"Updated to v{version}."


def installer_changed(base_dir: Path | None = None) -> bool:
    """True when the update changed install.ps1/install.bat vs the
    backup - only then must setup re-run (tasks/UAC may follow)."""
    base = base_dir or BASE_DIR
    backup = base / "data" / "update-backup"
    for name in ("install.ps1", "install.bat", "uninstall.ps1"):
        old, new = backup / name, base / name
        if old.exists() != new.exists():
            return True
        if old.exists() and old.read_bytes() != new.read_bytes():
            return True
    return False


# --------------------------------------------------------------------------
# restart helper: runs detached after the tray/app exits
# --------------------------------------------------------------------------
def spawn_restart_helper(wait_pid: int | None = None,
                         run_installer: bool = False) -> None:
    """Detached `updater.py --finish` that waits for this process to
    exit, optionally re-runs install.bat, then restarts the tray."""
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    exe = str(pythonw) if sys.platform == "win32" and pythonw.exists() \
        else sys.executable
    args = [exe, str(BASE_DIR / "updater.py"), "--finish",
            "--wait-pid", str(wait_pid or os.getpid())]
    if run_installer:
        args.append("--run-installer")
    kwargs: dict = {"cwd": str(BASE_DIR)}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP)
    subprocess.Popen(args, **kwargs)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _stop_tray_processes() -> None:
    """Stop the running tray (old code) so the new one can start.
    Only processes whose command line points at this folder's
    tray.py are touched - same rule the installer uses."""
    if sys.platform != "win32":
        return
    tray_script = str(BASE_DIR / "tray.py").replace("'", "''")
    script = (
        "Get-CimInstance Win32_Process | Where-Object { "
        f"$_.CommandLine -and $_.CommandLine.Contains('{tray_script}') "
        "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
        "-ErrorAction SilentlyContinue }")
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy",
             "Bypass", "-Command", script],
            timeout=30, capture_output=True)
    except Exception:
        log.exception("Could not stop old tray process")


def finish_update(wait_pid: int, run_installer: bool) -> int:
    time.sleep(3)  # let the caller show its "updated" message first
    deadline = time.time() + 60
    while _pid_alive(wait_pid) and time.time() < deadline:
        time.sleep(0.5)
    _stop_tray_processes()
    time.sleep(1)
    if run_installer:
        # Installer changed: re-register tasks. install.bat also
        # restarts + verifies the tray itself; a UAC prompt may
        # appear once for the pre-logon boot task.
        log.info("Installer changed in update; running install.bat.")
        subprocess.run([str(BASE_DIR / "install.bat")],
                       cwd=str(BASE_DIR), shell=(sys.platform == "win32"))
        return 0
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    exe = str(pythonw) if sys.platform == "win32" and pythonw.exists() \
        else sys.executable
    kwargs: dict = {"cwd": str(BASE_DIR)}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP)
    subprocess.Popen([exe, str(BASE_DIR / "tray.py")], **kwargs)
    log.info("Tray restarted after update (v%s).", current_version())
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Wallpaper self-update")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true",
                       help="check GitHub for a newer release")
    group.add_argument("--update", action="store_true",
                       help="download + install the newer release")
    group.add_argument("--finish", action="store_true",
                       help=argparse.SUPPRESS)
    parser.add_argument("--wait-pid", type=int, default=0)
    parser.add_argument("--run-installer", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if args.finish:
        return finish_update(args.wait_pid, args.run_installer)
    print(f"Installed version: v{current_version()}")
    info = check_for_update(force=True)
    if not info:
        print("You are on the latest version.")
        return 0
    print(f"Update available: v{info['version']}")
    if args.check:
        return 0
    ok, message = apply_update(info)
    print(message)
    if ok:
        print("Restart the tray icon (or log off/on) to run the "
              "new version.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
