# Registers three scheduled tasks plus a Startup-folder shortcut
# (NO desktop shortcuts):
#   PinterestWallpaper-PreApply  at boot, as SYSTEM, BEFORE logon:
#                              if the minimum interval passed, the
#                              next wallpaper is pre-set (registry
#                              hive + TranscodedWallpaper cache) so
#                              the desktop already shows it at
#                              sign-in - the change is never seen.
#                              Creating a SYSTEM task needs admin, so
#                              setup asks once via UAC; declining is
#                              fine, the logon task below still works
#                              (wallpaper then changes just after
#                              logon, as in older versions).
#   PinterestWallpaper-Apply   at logon only (offline, from queue;
#                              changes only if min_change_interval_hours
#                              passed since the last change - the
#                              wallpaper NEVER changes while the PC is on)
#   PinterestWallpaper-Refill  2 min after logon, then every 4 hours
#                              (tops the queue up from Muse's curated
#                              feed - "feed_url" in config.json - and
#                              sends queued Like/Not For Me feedback;
#                              it never changes the wallpaper)
#   Startup shortcut           "Pinterest Wallpaper Tray" in the
#                              user's Startup folder launches the tray
#                              icon at logon (pythonw, windowless).
# The tray deliberately does NOT use a scheduled task: on a real PC
# the task-launched tray never appeared and no pythonw process ran,
# even with an Interactive principal and after a restart. A Startup
# shortcut runs in the logged-on user's interactive session exactly
# like double-clicking it, which is the reliable route for a tray
# icon. Any old PinterestWallpaper-Tray task from earlier versions
# is removed below, so there is exactly one tray launch route
# (tray.py's mutex also guards against a second icon).
#
# Safe to re-run over an existing folder: config.json settings, data\
# (queue, history, blocklist) and Favorites\ are kept; the tasks and
# shortcut are recreated and the queue is topped up from the feed.
param([string]$PythonPath,
      [switch]$ElevatedPreapply,
      [string]$UserSid,
      [string]$UserName,
      [string]$ProfilePath,
      [string]$PythonwPath)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# --- Elevated helper: create the SYSTEM boot (pre-logon) task ---
# Re-invoked by the main setup below via UAC (or run directly when
# setup itself is already elevated). Only this step needs admin.
if ($ElevatedPreapply) {
    $script = Join-Path $here "wallpaper.py"
    $argument = "`"$script`" --preapply --user-sid $UserSid " +
        "--user-name `"$UserName`" --profile-path `"$ProfilePath`""
    $action = New-ScheduledTaskAction -Execute $PythonwPath `
        -Argument $argument -WorkingDirectory $here
    # AtStartup covers restart/full boot. Fast Startup shutdown is a
    # hybrid hibernate resume and does NOT fire boot triggers, so an
    # event trigger on Kernel-Power 107 (resumed) covers power-on
    # after shutdown; wallpaper.py itself refuses to run while the
    # user is signed in, so sleep-wake resumes change nothing.
    $bootTrigger = New-ScheduledTaskTrigger -AtStartup
    $resumeTrigger = New-CimInstance `
        -ClassName MSFT_TaskEventTrigger `
        -Namespace Root/Microsoft/Windows/TaskScheduler `
        -ClientOnly
    $resumeTrigger.Enabled = $true
    $resumeTrigger.Subscription = '<QueryList><Query Id="0" ' +
        'Path="System"><Select Path="System">*[System[Provider' +
        '[@Name=''Microsoft-Windows-Kernel-Power''] and ' +
        '(EventID=107)]]</Select></Query></QueryList>'
    $bootPrincipal = New-ScheduledTaskPrincipal -UserId "SYSTEM" `
        -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
        -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "PinterestWallpaper-PreApply" `
        -Action $action -Trigger @($bootTrigger, $resumeTrigger) `
        -Settings $settings -Principal $bootPrincipal `
        -Description "Before logon (SYSTEM): pre-set the next queued wallpaper if the minimum change interval passed, so it is already on the desktop at sign-in. Does nothing while the user is signed in." `
        -Force | Out-Null
    # Files the SYSTEM task writes in data\ must stay writable by
    # the user's own tasks: grant the user inheritable Modify.
    try {
        $dataDir = Join-Path $here "data"
        if (-not (Test-Path -LiteralPath $dataDir)) {
            New-Item -ItemType Directory -Path $dataDir -Force |
                Out-Null
        }
        & icacls $dataDir /grant "*${UserSid}:(OI)(CI)M" /T /Q |
            Out-Null
    } catch {}
    Write-Host "Task created: PinterestWallpaper-PreApply (at boot, before logon, as SYSTEM)"
    $global:LASTEXITCODE = 0
    return
}

# Find a real Python 3.9+ (PATH, py launcher, registry, common folders;
# the Microsoft Store stub is rejected). install.bat passes the path it
# already resolved so pip and the tasks use the exact same Python.
. (Join-Path $here "find_python.ps1")
$pythonExe = $null
if ($PythonPath -and (Test-PythonCandidate $PythonPath)) {
    $pythonExe = $PythonPath
} else {
    $pythonExe = Find-Python
}
if (-not $pythonExe) {
    Write-Host (Get-PythonNotFoundMessage)
    exit 1
}
$pythonw = Join-Path (Split-Path $pythonExe) "pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = $pythonExe }
Write-Host "Python: $pythonExe"

$script = Join-Path $here "wallpaper.py"

# --- config.json: keep existing settings, migrate old configs ---
# Missing keys are added with defaults and everything else is kept:
# feed_url / feedback_url / feedback_key (real defaults; only
# missing/placeholder/empty values are filled, custom values kept), and
# min_change_interval_hours (6). Old keys are ignored by wallpaper.py.
# A config that cannot be parsed is left untouched (wallpaper.py falls
# back to defaults and logs it).
$configPath = Join-Path $here "config.json"
$feedUrl = $null
if (Test-Path -LiteralPath $configPath) {
    try {
        $cfgObj = Get-Content -Raw -LiteralPath $configPath | ConvertFrom-Json
        $added = @()
        foreach ($pair in @(
                @("feed_url", "", "FEED_URL_TO_BE_SET"),
                @("feedback_url", "", "FEEDBACK_URL_TO_BE_SET"),
                @("feedback_key", "", ""),
                @("min_change_interval_hours", 6, $null))) {
            $name = $pair[0]
            $current = $null
            if ($cfgObj.PSObject.Properties.Name -contains $name) {
                $current = $cfgObj.$name
            }
            # Fill missing / placeholder / empty values with the real
            # defaults; a value the user customised is always kept.
            if ($null -eq $current -or
                    ($pair[2] -and [string]$current -eq $pair[2]) -or
                    ($name -eq "feedback_key" -and -not [string]$current)) {
                if ($cfgObj.PSObject.Properties.Name -contains $name) {
                    $cfgObj.$name = $pair[1]
                } else {
                    $cfgObj | Add-Member -NotePropertyName $name `
                        -NotePropertyValue $pair[1]
                }
                $added += $name
            }
        }
        if ($added.Count -gt 0) {
            $cfgObj | ConvertTo-Json -Depth 10 |
                Set-Content -LiteralPath $configPath -Encoding UTF8
            Write-Host "Updated config.json: added $($added -join ', ') (your existing settings were kept)."
        }
        $feedUrl = [string]$cfgObj.feed_url
    } catch {
        Write-Host "Warning: config.json could not be read; it was left untouched."
    }
} else {
    @'
{
  "feed_url": "",
  "feedback_url": "",
  "feedback_key": "",
  "min_change_interval_hours": 6,
  "keywords": [],
  "queue_size": 15
}
'@ | Set-Content -LiteralPath $configPath -Encoding Ascii
    $feedUrl = ""
    Write-Host "Created config.json with the live feed and feedback addresses."
}
if (-not $feedUrl -or $feedUrl -eq "FEED_URL_TO_BE_SET") {
    Write-Host "NOTE: feed_url in config.json is not set yet, so no new wallpapers"
    Write-Host "      can be downloaded until the real feed address is put there."
    Write-Host "      Tasks and the tray icon are still set up normally."
}

# Run as the logged-on user in their interactive session, so the
# apply task can set the wallpaper on the visible desktop.
$me = $env:USERNAME
try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    if ($identity) { $me = $identity }
} catch {}
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

# --- Apply at logon (no delay: queue is local, works offline) ---
$applyAction = New-ScheduledTaskAction -Execute $pythonw `
    -Argument "`"$script`" --apply" -WorkingDirectory $here
$applyTrigger = New-ScheduledTaskTrigger -AtLogOn -User $me
Register-ScheduledTask -TaskName "PinterestWallpaper-Apply" `
    -Action $applyAction -Trigger $applyTrigger -Settings $settings `
    -Principal $principal `
    -Description "At logon only: set next queued wallpaper if the minimum change interval passed (offline, from local queue). Never changes while the PC is on." `
    -Force | Out-Null
Write-Host "Task created: PinterestWallpaper-Apply (at logon, minimum interval applies)"

# --- Refill: 2 min after logon (time for internet to connect), then every 4 hours ---
$refillAction = New-ScheduledTaskAction -Execute $pythonw `
    -Argument "`"$script`" --refill" -WorkingDirectory $here
$refillTrigger = New-ScheduledTaskTrigger -AtLogOn -User $me
$refillTrigger.Delay = "PT2M"
$refillTrigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Hours 4) `
    -RepetitionDuration (New-TimeSpan -Days 3650)).Repetition
Register-ScheduledTask -TaskName "PinterestWallpaper-Refill" `
    -Action $refillAction -Trigger $refillTrigger -Settings $settings `
    -Principal $principal `
    -Description "Top up wallpaper queue from the curated feed and send queued feedback in background. Never changes the wallpaper." `
    -Force | Out-Null
Write-Host "Task created: PinterestWallpaper-Refill (2 min after logon, then every 4 hours)"

# --- Pre-logon boot task (SYSTEM): wallpaper already set at sign-in ---
# Needs admin once (UAC). Any failure/decline degrades gracefully:
# the logon Apply task above remains the fallback.
$preapplyDone = $false
try {
    $sid = $UserSid
    $profilePath = $ProfilePath
    if (-not $sid) {
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    }
    if (-not $profilePath) { $profilePath = $env:USERPROFILE }
    if (-not $sid -or -not $profilePath) {
        throw "could not determine user SID/profile"
    }
    $isAdmin = $false
    try {
        $isAdmin = ([Security.Principal.WindowsPrincipal] `
            [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {}
    if ($isAdmin) {
        & $PSCommandPath -ElevatedPreapply -UserSid $sid `
            -UserName $me -ProfilePath $profilePath `
            -PythonwPath $pythonw
        $preapplyDone = ($LASTEXITCODE -eq 0)
    } else {
        Write-Host ""
        Write-Host "One Windows permission prompt (UAC) will appear now."
        Write-Host "It creates the boot task that sets the new wallpaper"
        Write-Host "BEFORE you sign in, so you never see it change."
        Write-Host "Declining is OK - the wallpaper will then change"
        Write-Host "just after logon instead, like before."
        $elevatedArgs = "-NoProfile -ExecutionPolicy Bypass " +
            "-File `"$PSCommandPath`" -ElevatedPreapply " +
            "-UserSid $sid -UserName `"$me`" " +
            "-ProfilePath `"$profilePath`" " +
            "-PythonwPath `"$pythonw`""
        $proc = Start-Process -FilePath "powershell.exe" `
            -ArgumentList $elevatedArgs -Verb RunAs -Wait -PassThru
        $preapplyDone = ($proc.ExitCode -eq 0)
    }
    if ($preapplyDone) {
        $check = Get-ScheduledTask `
            -TaskName "PinterestWallpaper-PreApply" `
            -ErrorAction SilentlyContinue
        if (-not $check) { $preapplyDone = $false }
    }
} catch {
    Write-Host "Pre-logon boot task not created: $($_.Exception.Message)"
    $preapplyDone = $false
}
if ($preapplyDone) {
    Write-Host "Pre-logon change is ON: after the minimum interval, the"
    Write-Host "new wallpaper will already be set when you sign in."
} else {
    Write-Host "Pre-logon change is OFF (no admin approval). The wallpaper"
    Write-Host "will change just after logon instead. Re-run install.bat"
    Write-Host "and approve the Windows prompt to turn pre-logon on."
}

# --- System tray icon at logon: Startup-folder shortcut ---
# Remove the tray scheduled task from older versions first, so the
# Startup shortcut below is the only tray launch route.
try {
    $legacyTray = Get-ScheduledTask -TaskName "PinterestWallpaper-Tray" `
        -ErrorAction SilentlyContinue
    if ($legacyTray) {
        Stop-ScheduledTask -TaskName "PinterestWallpaper-Tray" `
            -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName "PinterestWallpaper-Tray" `
            -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Removed old PinterestWallpaper-Tray scheduled task (tray now starts from the Startup folder)."
    }
} catch {
    Write-Host "Warning: could not check for the old tray task: $($_.Exception.Message)"
}

$trayScript = Join-Path $here "tray.py"
$startupDir = [Environment]::GetFolderPath("Startup")
if (-not $startupDir -and $env:APPDATA) {
    $startupDir = Join-Path $env:APPDATA `
        "Microsoft\Windows\Start Menu\Programs\Startup"
}
$shortcutPath = $null
if ($startupDir) {
    if (-not (Test-Path -LiteralPath $startupDir)) {
        New-Item -ItemType Directory -Path $startupDir -Force | Out-Null
    }
    $shortcutPath = Join-Path $startupDir "Pinterest Wallpaper Tray.lnk"
    try {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $pythonw
        $shortcut.Arguments = "`"$trayScript`""
        $shortcut.WorkingDirectory = $here
        $shortcut.Description = "Pinterest Wallpaper tray icon"
        $appIcon = Join-Path $here "assets\app-icon.ico"
        if (Test-Path -LiteralPath $appIcon) {
            $shortcut.IconLocation = "$appIcon,0"
        } else {
            $shortcut.IconLocation = "$pythonw,0"
        }
        $shortcut.Save()
        Write-Host "Startup shortcut created: $shortcutPath"
        Write-Host "  (tray icon starts at every logon; no desktop shortcut)"
    } catch {
        Write-Host "Warning: could not create the Startup shortcut: $($_.Exception.Message)"
        Write-Host "         The tray icon will still be started now, but may not"
        Write-Host "         come back after a restart until setup is re-run."
        $shortcutPath = $null
    }
} else {
    Write-Host "Warning: could not find the Startup folder; tray autostart not set up."
}

# --- Clean up desktop shortcuts from older versions (none are created) ---
$desktop = [Environment]::GetFolderPath("Desktop")
if ($desktop) { foreach ($name in @("Keep This Wallpaper", "Resume Wallpaper Changes", "Change Wallpaper Now", "Not For Me", "Open Original Pin")) {
    Remove-Item (Join-Path $desktop "$name.lnk") -ErrorAction SilentlyContinue
} }
Write-Host "No desktop shortcuts created. Right-click the tray icon near the clock for all options."

Write-Host ""
Write-Host "Topping up the queue from the feed (up to 15 wallpapers, this may take a minute)..."
& $pythonExe $script --refill --limit 15
Write-Host "Setting the first wallpaper..."
& $pythonExe $script --apply
Write-Host "Starting the tray icon..."
# Launch tray.py directly (same command the Startup shortcut runs)
# and VERIFY it: poll data\wallpaper.log for the fresh
# "Tray icon is running" line tray.py writes once the icon is
# visible, and check a pythonw process for this tray.py exists.
# Setup must never print a silent "Done!" when the icon failed.
$logPath = Join-Path (Join-Path $here "data") "wallpaper.log"

# Stop any tray from an older install of THIS folder first, so a
# stale/invisible instance cannot hold the mutex and make the new
# tray exit with "already running". Only processes whose command
# line points at this folder's tray.py are touched.
try {
    $stale = Get-CimInstance Win32_Process -ErrorAction Stop |
        Where-Object { $_.CommandLine -and
            $_.CommandLine.Contains($trayScript) }
    foreach ($proc in $stale) {
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped old tray process (PID $($proc.ProcessId))."
    }
    if ($stale) { Start-Sleep -Milliseconds 500 }
} catch {
    # Get-CimInstance unavailable (non-Windows simulation): skip.
}

$logBefore = 0
if (Test-Path -LiteralPath $logPath) {
    $logBefore = (Get-Item -LiteralPath $logPath).Length
}
$trayLaunched = $false
try {
    Start-Process -FilePath $pythonw `
        -ArgumentList "`"$trayScript`"" `
        -WorkingDirectory $here -ErrorAction Stop
    $trayLaunched = $true
} catch {
    Write-Host "ERROR: could not launch the tray icon: $($_.Exception.Message)"
}

$trayVerified = $false
if ($trayLaunched) {
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline -and -not $trayVerified) {
        Start-Sleep -Milliseconds 500
        if (Test-Path -LiteralPath $logPath) {
            try {
                # Byte-accurate: only log written after this launch
                # counts, so a "running" line from an old session can
                # never fake success. (Log rotation can shrink the
                # file; then read all of it.)
                $bytes = [IO.File]::ReadAllBytes($logPath)
                $start = 0
                if ($bytes.Length -gt $logBefore) { $start = $logBefore }
                $fresh = [Text.Encoding]::UTF8.GetString(
                    $bytes, $start, $bytes.Length - $start)
                if ($fresh -match "Tray icon is running" -or
                        $fresh -match "Tray already running") {
                    $trayVerified = $true
                    break
                }
            } catch {}
        }
        try {
            $running = Get-CimInstance Win32_Process -ErrorAction Stop |
                Where-Object { $_.Name -eq "pythonw.exe" -and
                    $_.CommandLine -and
                    $_.CommandLine.Contains($trayScript) }
            if ($running) { $trayVerified = $true }
        } catch {}
    }
}

Write-Host ""
if ($trayVerified) {
    Write-Host "SUCCESS: tray icon is running - look for the red icon near the clock."
    Write-Host "         It will also start automatically at every logon"
    Write-Host "         (Startup folder shortcut, no restart needed now)."
    Write-Host ""
    Write-Host "Done! The wallpaper changes only at PC startup (never while the PC is on),"
    if ($preapplyDone) {
        Write-Host "pre-set before sign-in, so it is already there when the desktop appears,"
    }
    Write-Host "and only if at least min_change_interval_hours (default 6) passed since the last change."
    Write-Host "Left-click the red tray icon near the clock for the app window;"
    Write-Host "right-click it for Like / Keep / Not For Me / Change Now and more."
    Write-Host "If the icon is hidden, click the ^ arrow near the clock and drag it out to pin it."
} else {
    Write-Host "FAILURE: the tray icon did not start. Wallpaper queue and tasks"
    Write-Host "         are installed, but the tray icon is NOT running."
    if (Test-Path -LiteralPath $logPath) {
        Write-Host "Last lines of data\wallpaper.log:"
        Get-Content -LiteralPath $logPath -Tail 10 `
            -ErrorAction SilentlyContinue |
            ForEach-Object { Write-Host "  $_" }
    } else {
        Write-Host "No data\wallpaper.log was created - tray.py did not run at all."
    }
    Write-Host "Please send the lines above (or the whole data\wallpaper.log)"
    Write-Host "so the cause can be fixed. Re-running install.bat is safe."
    exit 1
}
