# Pinterest Wallpaper Changer

A new wallpaper at PC startup — even if the internet is not connected
yet. The wallpapers are **curated by Muse** (anime, cars, and whatever
taste you tell Muse) and published as a small feed; this program
simply downloads from that feed. It does not fetch Pinterest itself,
needs no Pinterest login or password, and never asks for one.

**The wallpaper changes only at startup, never while the PC is on.**
And only if enough time has passed since the last change (see
"Minimum change interval" below), so restarting the PC a few times in
a row does not burn through wallpapers. The new wallpaper is set
**before you sign in**, so it is already on the desktop when it
appears — you never watch it change a few seconds after logon.

## How it works

- **Muse curates, the software fetches.** Muse picks wallpapers and
  publishes them as a feed (`manifest.json` over HTTPS) listing each
  wallpaper's image address, original Pinterest pin link, category and
  brightness. The feed address is `feed_url` in `config.json` — that is
  the one place it lives, and it is already filled in.
- A local **queue of 15 wallpapers** is kept ready in `data\queue\`
  (you can change the count in `config.json`; total size is capped at
  300 MB, so the folder never grows without limit).
- **At boot, before logon**, a small SYSTEM task pre-sets the next
  queued wallpaper from the
  local queue — no download, no internet needed — **only if at least
  `min_change_interval_hours` (default 6) have passed since the last
  change**. Otherwise the current wallpaper and the queue are left
  completely untouched. It also refuses to run while you are signed
  in, so waking from sleep never changes the wallpaper in front of
  you. A logon task remains as a fallback if the boot task could
  not run (or you declined its one-time Windows permission prompt
  during setup); if the boot task already ran, it does nothing.
  The previous wallpaper file is deleted only
  after a new one is set, and its ID is saved in a small history file
  so wallpapers do not repeat.
- **In the background** (2 minutes after logon, then every 4 hours) the
  queue is topped back up to full from the feed in one run, with pauses
  between downloads, and any queued feedback is sent. A change that
  leaves the queue low also kicks off a background top-up right away,
  so even rapid Change Now clicks cannot strand the queue at empty. This
  background work **never changes the wallpaper** — a long session
  keeps the same wallpaper all day, even after the interval passes.
  Every download is checked (real size, landscape) and converted to
  JPEG before it joins the queue.
- If the queue is empty, **Change Wallpaper Now** / **Not For Me** fetch
  a fresh wallpaper first (a few seconds, the app says "Fetching a fresh
  wallpaper...") and then apply it. Only with no internet (or nothing
  new in the feed) does your current wallpaper stay as it is.
- **Day/night brightness:** light wallpapers are preferred during the
  day and dark ones at night, so a bright white wallpaper does not hit
  your eyes at night. Day is 07:00–19:00 by default; change it in the
  app window Settings or in `config.json`, or turn it off.
- Only landscape images are used. 1920×1080 or bigger is preferred; if
  the feed has nothing that big, it falls back to smaller sizes (down
  to 1024×576) instead of failing.

### Minimum change interval

`min_change_interval_hours` in `config.json` (default **6**, editable
in the app window Settings or via tray → Edit Settings):

- Startup change happens only if at least this many hours passed
  since the last change. Repeated restarts every few minutes keep the
  same wallpaper.
- `0` disables the interval: a new wallpaper at every startup.
- It never causes a change while the PC is on — there is no periodic
  or hourly change, by design.
- **Change Wallpaper Now** and **Not For Me** (tray or app window)
  work anytime, bypass the interval, and reset its timer.
- **Keep This Wallpaper** (paused) wins over everything: no automatic
  change at all until you resume.
- `--status` shows the last change and when the next change becomes
  eligible.

## Setup (one time)

1. You need Python 3.9 or newer. If it is already installed, setup will
   find it even if it is not on PATH (it checks the `py` launcher, the
   registry and the usual install folders, and ignores the Microsoft
   Store stub). If you install it fresh from
   https://www.python.org/downloads/, tick **"Add python.exe to PATH"**
   during install — that makes everything simplest.
2. Unzip this folder somewhere permanent (for example `Documents\`), not
   in Downloads if you clean that often. Do not move it after installing;
   if you do move it, run `install.bat` again.
3. Double-click **`install.bat`**. It installs `Pillow`, `pystray` and
   `pywebview` (Pillow is pinned below version 12 on purpose — some
   other tools like gradio need that, and re-running setup puts Pillow
   back to 11.x if a newer one crept in), creates the scheduled tasks
   (pre-logon boot task, logon apply fallback, refill — creating the
   boot task needs admin once, so **one Windows permission prompt
   (UAC) appears**; approve it for the already-set-at-sign-in
   behaviour, or decline and the wallpaper will change just after
   logon instead), puts a **"Pinterest Wallpaper Tray" shortcut in
   your Startup folder** so the tray icon starts at every logon,
   preloads up to 15 wallpapers from the feed, sets the first one,
   starts the tray icon immediately and verifies it is running —
   setup prints **SUCCESS** only if the icon really started, and a
   clear **FAILURE** with the log lines if it did not. **No desktop
   shortcuts are created** — everything lives in the system tray. The app window uses Microsoft
   Edge WebView2, which is already part of Windows 11.
4. Done. Restart the PC and check: if 6+ hours passed since the last
   change, the new wallpaper is already on the desktop the moment
   you sign in. (Setup prints whether pre-logon change is ON/OFF.)

**Updating / re-running setup:** running `install.bat` again over the
same folder is safe. Your `config.json` settings, the queue, history,
blocked wallpapers, feedback queue and everything in `Favorites\` are
kept; the tasks and Startup shortcut are recreated, any old tray
scheduled task from earlier versions is removed, and the queue is
topped up. Missing or
placeholder config values (feed/feedback addresses, interval) are
filled with the real defaults; values you customised are kept. (If
you unzip a new copy over the old folder, `config.json` from the zip
replaces yours — check your keywords and interval afterwards. `data\`
and `Favorites\` are not in the zip, so they are never overwritten.)

## The app window

**Left-click (or double-click) the tray icon**, or right-click →
**Open Wallpaper App**. A dark, futuristic window opens showing:

- The **current wallpaper** large, with its category, when it last
  changed, when the next startup change is eligible, and buttons for
  **Open Original Pin** and **Favorites**.
- **Your call:** **I Like This**, **Not For Me**, **Keep This**,
  **Change Now** — the same actions as the tray menu. If rotation is
  paused, a banner offers **Resume**.
- **Up next:** how many wallpapers are ready, with thumbnails of the
  upcoming ones.
- **Settings:** taste **keywords** (add/remove chips), the minimum
  change interval, and day/night on/off with day/night start hours.
  Press **Save settings**; invalid values are rejected with a friendly
  message and `config.json` is never corrupted (other keys are kept).

Closing the window just closes the window — the tray icon, rotation
and scheduled tasks keep running. Opening it again while it is already
open brings the existing window to the front.

## The tray icon

After setup, a small red icon sits in the system tray near the clock.
**Left/double-click** opens the app window. **Right-click** for:

- **Open Wallpaper App**, **Change Wallpaper Now**,
  **I Like This Wallpaper**, **Keep This Wallpaper**,
  **Resume Wallpaper Changes** (greyed out unless rotation is paused;
  Keep shows a tick while paused), **Not For Me**,
  **Open Original Pin**, **Open Favorites Folder**,
  **Edit Settings** (opens `config.json`), and **Exit**.
- Hovering the icon shows how many wallpapers are ready, whether
  rotation is paused, and if feedback is waiting to send. After each
  action a small notification confirms what happened.

**Icon hidden?** Windows 11 often hides new tray icons. Click the
**^** arrow near the clock, then drag the red icon out onto the taskbar
to pin it. (Or: Settings > Personalization > Taskbar > Other system
tray icons > turn on the wallpaper app.)

**Exit is not uninstall.** Exit only closes the tray icon for this
session; the wallpaper still changes at startup (subject to the
interval) and the icon comes back at next logon. To remove everything,
use `uninstall.bat` (below).

## Like vs Keep vs Not For Me

- **I Like This Wallpaper** — feedback only. It tells Muse "more like
  this" so the next curated pack matches your taste better. It does
  **not** save the wallpaper, does **not** pause rotation, and does
  not change anything on screen.
- **Keep This Wallpaper** — copies the current wallpaper into the
  `Favorites\` folder (never auto-deleted) and **pauses** rotation:
  startup will not change it until you resume. It also counts as a
  "like" for Muse's taste learning. Background refill keeps running
  while paused, so the queue stays fresh.
- **Resume Wallpaper Changes** — ends the pause. The next startup
  (once the interval has passed) will set a new wallpaper again. It
  does not change the wallpaper immediately.
- **Not For Me** — do not like the current wallpaper? This blocks it
  forever (it will never be downloaded again), records a "dislike" so
  Muse avoids similar ones, deletes it, and sets the next queued
  wallpaper right away (bypassing the interval). If the queue is
  empty, it fetches a fresh wallpaper first and applies that; only if
  that fails too (offline) does the blocked wallpaper stay on screen
  until the next refill replaces and deletes it.
- **Change Wallpaper Now** — sets the next queued wallpaper right
  away, anytime, and resets the interval timer. If rotation was
  paused, this also resumes it. On an empty queue it fetches a fresh
  wallpaper first instead of erroring.
- **Open Original Pin** — opens the current wallpaper's Pinterest page
  in your browser, so you can save it to a board or see similar pins.

### What feedback is sent (transparency)

Like / Keep / Not For Me feedback goes to Muse to learn your taste.
Each event is one small JSON POST to `feedback_url` in `config.json`
(already filled in) containing **only**:

```json
{"id": "<wallpaper id>", "category": "anime", "tags": ["dark"],
 "pin_url": "https://www.pinterest.com/pin/<id>/",
 "verdict": "like", "ts": "2026-12-19T21:40:00+05:30"}
```

Nothing personal is sent — no username, hostname, or file paths. The
`feedback_key` in `config.json` is a public, append-only insert key
(it can only add feedback, never read it); never replace it with a
private/admin key.

Feedback is queued locally first (`data\feedback-queue.json`, with a
history in `data\feedback-history.json`), so it survives restarts and
offline periods. Sending is tried right after a click (in the
background, the tray never freezes), during background refill runs,
and at startup apply. Failures stay queued with backoff — nothing is
lost, and the endpoint is never hammered. `--status` shows how much
feedback is pending.

Keyword changes in the app window are saved to `config.json` and
recorded locally. The feedback server only accepts like/dislike
verdicts, so **tell Muse after changing keywords** and Muse reads
them for your next pack.

## Changing what kind of wallpapers you get (keywords)

Curation is done by **Muse**, not by this program: Muse decides what
goes into the feed. Your current taste is recorded in `config.json`:

```json
"keywords": [
  "anime",
  "cars"
]
```

Edit them in the app window Settings (or in `config.json`), then
**tell Muse** (for example "wallpaper me dark nature bhi add kar do")
and Muse updates the next pack. Editing the file alone does not change
the feed, because the program on your PC only downloads what Muse
already curated — but your Like / Not For Me feedback is read
automatically when Muse builds each new pack.

Other settings in `config.json`:

- `feed_url` / `feedback_url` / `feedback_key` — already filled in;
  do not change them unless Muse gives you new ones.
- `min_change_interval_hours` — see above (default 6, `0` = off).
- `queue_size` — how many wallpapers are kept ready (default 15).
- `day_start_hour` / `night_start_hour` / `day_night_enabled` —
  day/night brightness preference (see above).
- Changes apply from the next refill/startup; no reinstall needed.
- Old settings from the previous version (`boards`, `board_weight`,
  `cookies_from_browser`, …) are ignored if they are still in your
  file; you can delete those lines.

To check the current state any time, run in this folder:

```
py -3 wallpaper.py --status
```

It shows the feed/feedback setup, taste keywords, paused state,
current wallpaper, queue and Favorites counts, blocked count, the
minimum interval with last change and next eligible time, pending
feedback, and the original pin link. (If `py` is not recognized
either, see "Python not found" below.)

## Manual test / troubleshooting

### "Python not found" during setup

Python is probably installed but not on PATH, or only the Microsoft
Store stub is on PATH (that stub is not real Python — running it just
opens the Store, so setup ignores it). Setup already searches, in
order: `python` on PATH, the `py -3` launcher, the registry
(`HKCU`/`HKLM` `SOFTWARE\Python\PythonCore`), the common folders
`%LOCALAPPDATA%\Programs\Python`, `C:\Program Files\Python3*`,
`C:\Python3*`, Anaconda/Miniconda folders (your user profile and
`C:\ProgramData`), and finally any `python.exe` under
`%LOCALAPPDATA%\Programs`. A candidate only counts if it actually runs
and reports Python 3.9 or newer.

If setup still cannot find it:

1. Open Command Prompt and run `where python`. Tell Muse the exact
   output, even if it says it cannot find anything. (A path under
   `...\Microsoft\WindowsApps\` means only the Store stub is on PATH.)
2. Check the Start menu: search for **Python**. If a "Python 3.x" app
   or folder shows up, Python is installed somewhere — tell Muse the
   exact name you see.
3. The clean fix: reinstall Python from
   https://www.python.org/downloads/ and tick **"Add python.exe to
   PATH"** during install, then run `install.bat` again. This also
   makes `python` and `py` work in Command Prompt.

### Other checks

- `run-now.bat` — refill the queue and set a new wallpaper now, with
  messages on screen.
- `py -3 wallpaper.py --dry-run` — only fetch the feed list and show
  what would be queued; downloads nothing.
- `py -3 wallpaper.py --status` — full state (see above).
- `py -3 wallpaper.py --like` — like the current wallpaper from the
  command line.
- Log file: `data\wallpaper.log` (small, auto-rotating). Check it first
  if something does not work.
- Wallpaper changes a few seconds after logon instead of being
  already set? The pre-logon boot task is off (UAC declined during
  setup) or could not run — re-run `install.bat` and approve the
  Windows prompt. `data\wallpaper.log` shows `Preapply:` lines.
- Wallpaper not changing at startup? Check `--status`: paused? Or has
  the minimum interval (default 6 hours) not passed yet? That is by
  design — it changes at the first startup after the interval. Then
  check the log, then Task Scheduler for `PinterestWallpaper-Apply`
  and `PinterestWallpaper-Refill`.
- Wallpaper changed while the PC was on? It should never do that on
  its own. Only Change Wallpaper Now / Not For Me change it mid-session.
- Queue not refilling? You need internet during a refill run; it
  retries every 4 hours, 2 minutes after each logon, and right after
  any change that leaves the queue low. Check the log.
- App window does not open? It needs `pywebview` (installed by
  `install.bat`) and Microsoft Edge WebView2 (built into Windows 11).
  Re-run `install.bat`, then check `data\wallpaper.log`.
- Tray icon missing? It may be hidden behind the **^** arrow near the
  clock (drag it out to pin it), or you chose Exit — it returns at
  next logon via the **"Pinterest Wallpaper Tray"** shortcut in your
  Startup folder (press `Win+R`, type `shell:startup`, double-click
  it to start the icon right away). Still missing? Re-run
  `install.bat` — it starts the icon, verifies it, and prints the
  log lines if it fails. Also check `data\wallpaper.log` for
  "Tray icon is running" / crash lines.

## Updates (self-update)

The installed version is in the `VERSION` file and shown in the app
window (Settings card, bottom). When a new version is published as a
GitHub Release on
[github.com/sushilbyte7/pinterest-wallpaper](https://github.com/sushilbyte7/pinterest-wallpaper),
the tray checks at startup and once a day, shows one notification,
and the tray menu / app banner offer **"Update available: vX.Y.Z"**.
**Update Now** downloads the release, verifies its SHA-256 checksum
before touching anything, backs up the current code to
`data\update-backup\`, installs the new code, and restarts the tray.
Your `config.json` (feed/feedback settings), `data\` (queue,
history, blocklist) and `Favorites\` are never overwritten, and any
failure rolls back to the previous version automatically.
**Later** snoozes that version for good — the next version will
still be offered. **Check for Updates** (tray menu or app) checks
immediately. Only if the installer itself changed in an update does
setup re-run, and a Windows UAC prompt may appear once then (for the
pre-logon boot task).

## Uninstall

Double-click `uninstall.bat` — it stops the tray icon, removes the
scheduled tasks (pre-logon boot task — one UAC prompt may appear to
remove it — apply, refill, and the legacy tray task from older
versions), removes the **"Pinterest Wallpaper Tray"** Startup-folder
shortcut, and removes any desktop shortcuts left by older versions.
Then delete this folder if you want. (Menu **Exit** only closes the
tray icon; it does not uninstall anything.)
Wallpapers in `Favorites\` are yours and are **safe on uninstall** —
nothing deletes them; copy them out before deleting the folder if you
want to keep them elsewhere.

## Files

- `wallpaper.py` — the core program (`--preapply` boot task,
  `--apply`, `--refill`, `--like`,
  `--keep`, `--resume`, `--not-for-me`, `--open-pin`, `--status`,
  `--dry-run`)
- `tray.py` — the system tray icon and right-click menu
- `updater.py` + `VERSION` — self-update from GitHub Releases
  (daily check, checksum-verified, backup + rollback;
  `python updater.py --check` / `--update`)
- `app_ui.py` + `ui\` — the app window (pywebview + local HTML/CSS/JS,
  bundled Boska/Switzer fonts in `ui\fonts\`; see `TYPOGRAPHY.md`)
- `config.json` — feed/feedback addresses, taste `keywords`, minimum
  change interval, queue size and day/night settings
- `install.bat` / `install.ps1` — setup: tasks, Startup-folder tray
  shortcut, verified tray start, preload
  (safe to re-run; keeps config, queue, history, blocklist, Favorites)
- `uninstall.bat` / `uninstall.ps1` — removes tasks, Startup
  shortcut and tray process (Favorites/data untouched)
- `find_python.ps1` / `resolve_python.bat` — finds a real Python 3.9+
  (PATH, `py` launcher, registry, common folders; Store stub ignored)
- `uninstall.bat`, `run-now.bat`
- `Change Wallpaper Now.bat`, `I Like This Wallpaper.bat`,
  `Keep This Wallpaper.bat`, `Resume Wallpaper Changes.bat`,
  `Not For Me.bat`, `Open Original Pin.bat` — fallback commands inside
  this folder (the tray/app run the same actions; nothing goes on the
  desktop)
- `data\` — queue, history, feedback queue/history, log, state
  (created automatically; bounded)
- `Favorites\` — wallpapers you kept (never auto-deleted)
- `tests\` — unit tests (`python -m unittest discover -s tests -v`)


## Notes for this repository

- `feedback_key` in `config.json` is left blank here. It is only used to
  send Like / Not For Me feedback to the feed; without it the wallpaper
  rotation works exactly the same, feedback just stays queued locally.
- The app window fonts (Boska Bold and Switzer Variable, both free)
  are not stored in this repo; see `TYPOGRAPHY.md` for where they come
  from. Without them the window falls back to a system font.
- The app icon (`assets/app-icon.ico` / `.png`, purple gradient mark
  used in the taskbar, title bar, Alt-Tab, tray and Startup shortcut)
  ships in the release zip; regenerate it anytime with
  `python tools/make_icon.py`.

Created with ❤ by Sushil

## Bring your own feed

This program is feed-based: it downloads wallpapers from a small JSON
manifest that you control. No personal feed, photos, accounts or keys
are included in this repository, and the shipped `config.json` has
`feed_url`, `feedback_url` and `feedback_key` left blank.

To use it, host a `manifest.json` anywhere over HTTPS listing your
wallpapers (image URL, original page link, category, brightness), set
`feed_url` to its address, and run `install.bat`. Feedback
(Like / Not For Me) is optional: set `feedback_url`/`feedback_key`
only if you run your own feedback endpoint.
