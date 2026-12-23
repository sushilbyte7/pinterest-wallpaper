# Removes everything install.ps1 set up:
#   - scheduled tasks PinterestWallpaper-PreApply (SYSTEM boot task;
#     removing it needs admin, so one UAC prompt may appear),
#     PinterestWallpaper-Apply / -Refill
#     (and the legacy PinterestWallpaper-Tray task from older versions)
#   - the "Pinterest Wallpaper Tray" Startup-folder shortcut
#   - any running tray icon process for this folder's tray.py
#   - desktop shortcuts left by very old versions
# Favorites\ and data\ are NOT touched.
param([switch]$ElevatedRemovePreapply)
$ErrorActionPreference = "Continue"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# Elevated helper: remove only the SYSTEM boot task, then return.
if ($ElevatedRemovePreapply) {
    try {
        Stop-ScheduledTask -TaskName "PinterestWallpaper-PreApply" `
            -ErrorAction SilentlyContinue
        Unregister-ScheduledTask `
            -TaskName "PinterestWallpaper-PreApply" `
            -Confirm:$false -ErrorAction Stop
        Write-Host "Boot task removed: PinterestWallpaper-PreApply"
        $global:LASTEXITCODE = 0
    } catch {
        Write-Host "Could not remove boot task: $($_.Exception.Message)"
        $global:LASTEXITCODE = 1
    }
    return
}
$trayScript = Join-Path $here "tray.py"

# Stop the running tray icon (only this folder's tray.py).
try {
    $running = Get-CimInstance Win32_Process -ErrorAction Stop |
        Where-Object { $_.CommandLine -and
            $_.CommandLine.Contains($trayScript) }
    foreach ($proc in $running) {
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped tray icon process (PID $($proc.ProcessId))."
    }
} catch {}

# Remove scheduled tasks (including the legacy tray task).
foreach ($name in @("PinterestWallpaper-Apply",
                    "PinterestWallpaper-Refill",
                    "PinterestWallpaper-Tray")) {
    try {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false `
            -ErrorAction SilentlyContinue
    } catch {}
}
Write-Host "Scheduled tasks removed (apply, refill, legacy tray)."

# The SYSTEM boot task can only be removed with admin rights.
$preapplyLeft = $false
try {
    $bootTask = Get-ScheduledTask `
        -TaskName "PinterestWallpaper-PreApply" `
        -ErrorAction SilentlyContinue
    if ($bootTask) {
        $isAdmin = $false
        try {
            $isAdmin = ([Security.Principal.WindowsPrincipal] `
                [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
                [Security.Principal.WindowsBuiltInRole]::Administrator)
        } catch {}
        if ($isAdmin) {
            & $PSCommandPath -ElevatedRemovePreapply
            $preapplyLeft = ($LASTEXITCODE -ne 0)
        } else {
            Write-Host "One Windows permission prompt (UAC) will appear"
            Write-Host "to remove the pre-logon boot task."
            try {
                $proc = Start-Process -FilePath "powershell.exe" `
                    -ArgumentList ("-NoProfile -ExecutionPolicy " +
                        "Bypass -File `"$PSCommandPath`" " +
                        "-ElevatedRemovePreapply") `
                    -Verb RunAs -Wait -PassThru
                $preapplyLeft = ($proc.ExitCode -ne 0)
            } catch {
                $preapplyLeft = $true
            }
        }
        if (-not $preapplyLeft) {
            $still = Get-ScheduledTask `
                -TaskName "PinterestWallpaper-PreApply" `
                -ErrorAction SilentlyContinue
            if ($still) { $preapplyLeft = $true }
        }
    }
} catch {
    $preapplyLeft = $true
}
if ($preapplyLeft) {
    Write-Host "WARNING: the pre-logon boot task (PinterestWallpaper-"
    Write-Host "PreApply) could NOT be removed without admin approval."
    Write-Host "It may still pre-set a wallpaper at boot. Re-run"
    Write-Host "uninstall.bat and approve the Windows prompt, or delete"
    Write-Host "the task in Task Scheduler as administrator."
}

# Remove the Startup-folder shortcut.
$startupDir = [Environment]::GetFolderPath("Startup")
if (-not $startupDir -and $env:APPDATA) {
    $startupDir = Join-Path $env:APPDATA `
        "Microsoft\Windows\Start Menu\Programs\Startup"
}
if ($startupDir) {
    $shortcutPath = Join-Path $startupDir "Pinterest Wallpaper Tray.lnk"
    if (Test-Path -LiteralPath $shortcutPath) {
        Remove-Item -LiteralPath $shortcutPath -Force `
            -ErrorAction SilentlyContinue
        Write-Host "Startup shortcut removed: $shortcutPath"
    }
}

# Remove desktop shortcuts from very old versions.
$desktop = [Environment]::GetFolderPath("Desktop")
if ($desktop) {
    foreach ($name in @("Keep This Wallpaper",
                        "Resume Wallpaper Changes",
                        "Change Wallpaper Now", "Not For Me",
                        "Open Original Pin")) {
        Remove-Item (Join-Path $desktop "$name.lnk") `
            -ErrorAction SilentlyContinue
    }
}

Write-Host "Uninstalled. The wallpaper will no longer change automatically,"
Write-Host "and the tray icon will not start at logon."
Write-Host "Wallpapers saved in the Favorites folder are safe - copy them"
Write-Host "somewhere else before deleting this folder."
