"""Execute the real PowerShell scripts in a simulated Windows layout.

Skipped when no PowerShell is available. Point PWSH at a pwsh binary to
run these on Linux/macOS; on Windows they use powershell/pwsh from PATH.
Scenarios: Python not on PATH + no py launcher (per-user install),
Microsoft Store stub only, stub in front of a real Python, nothing
installed, and install.ps1 with mocked ScheduledTasks cmdlets in a
folder whose path contains spaces.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PWSH = os.environ.get("PWSH") or shutil.which("pwsh") or shutil.which("powershell")

FAKE_PYTHON = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "Python 3.12.3"; exit 0; fi
echo "$@" >> "$FAKE_PY_LOG"
exit 0
"""

# Fake pythonw: launching tray.py "starts the icon" by writing the
# exact log line tray.py writes once visible (unless FAKE_TRAY_FAIL).
FAKE_PYTHONW = """#!/bin/sh
echo "pythonw $@" >> "$FAKE_PY_LOG"
case "$1" in
  *tray.py*)
    if [ -z "$FAKE_TRAY_FAIL" ]; then
      d=$(/usr/bin/dirname "$(echo "$1" | /usr/bin/tr -d '\\"')")
      /bin/mkdir -p "$d/data"
      echo "INFO Tray icon is running (visible=True)." >> "$d/data/wallpaper.log"
    fi
    ;;
esac
exit 0
"""


def make_fake_python(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FAKE_PYTHON)
    path.chmod(0o755)
    return path


@unittest.skipUnless(PWSH, "no PowerShell available (set PWSH=/path/to/pwsh)")
@unittest.skipIf(os.name == "nt", "simulation layout is POSIX-shaped")
class PowerShellSimulationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.local = self.root / "AppData" / "Local"
        self.home = self.root / "home"
        self.empty_bin = self.root / "emptybin"
        for d in (self.local, self.home, self.empty_bin):
            d.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_pwsh(self, args, path):
        env = {"HOME": str(self.home), "PATH": path,
               "LOCALAPPDATA": str(self.local),
               "USERPROFILE": str(self.home), "USERNAME": "user",
               "FAKE_PY_LOG": str(self.root / "fake-py.log")}
        return subprocess.run([PWSH, "-NoProfile"] + args, env=env,
                              capture_output=True, text=True, timeout=60)

    def find_python(self, path):
        return self.run_pwsh(
            ["-File", str(ROOT / "find_python.ps1"), "-PrintPath"], path)

    def test_parse_all_powershell(self):
        script = self.root / "parse.ps1"
        files = [str(ROOT / "find_python.ps1"), str(ROOT / "install.ps1"),
                 str(ROOT / "uninstall.ps1")]
        script.write_text(
            "foreach ($f in @(%s)) { $t=$null; $e=$null; "
            "[void][System.Management.Automation.Language.Parser]::"
            "ParseFile($f,[ref]$t,[ref]$e); "
            "Write-Output \"$f errors=$($e.Count)\" }"
            % ",".join("'%s'" % f for f in files))
        proc = self.run_pwsh(["-File", str(script)], str(self.empty_bin))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.count("errors=0"), 3, proc.stdout)

    def test_not_on_path_no_py_per_user_install_found(self):
        # the user's exact scenario: python not on PATH, no py launcher,
        # Python 3.12.3 in the standard per-user location.
        exe = make_fake_python(
            self.local / "Programs" / "Python" / "Python312" / "python.exe")
        proc = self.find_python(str(self.empty_bin))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(exe))

    def test_py_launcher_only(self):
        exe = make_fake_python(
            self.local / "Programs" / "Python" / "Python312" / "python.exe")
        # Hide it from the folder search: point LOCALAPPDATA elsewhere
        # by using a py launcher that reports a different location.
        elsewhere = make_fake_python(self.root / "elsewhere" / "python.exe")
        py = self.root / "pybin" / "py"
        py.parent.mkdir(parents=True)
        py.write_text(f"#!/bin/sh\necho '{elsewhere}'\n")
        py.chmod(0o755)
        shutil.rmtree(self.local / "Programs")
        proc = self.find_python(str(py.parent))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(elsewhere))
        self.assertNotEqual(str(exe), str(elsewhere))

    def test_store_stub_only_is_clean_not_found(self):
        stub = make_fake_python(
            self.root / "stub" / "Microsoft" / "WindowsApps" / "python")
        proc = self.find_python(str(stub.parent))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("was not found on this PC", proc.stdout)
        self.assertIn("where python", proc.stdout)

    def test_stub_in_front_of_real_python(self):
        stub = make_fake_python(
            self.root / "stub" / "Microsoft" / "WindowsApps" / "python")
        real = make_fake_python(self.root / "realbin" / "python")
        proc = self.find_python(f"{stub.parent}:{real.parent}")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(real))

    def test_nothing_installed_clean_error_no_hang(self):
        proc = self.find_python(str(self.empty_bin))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Add python.exe to PATH", proc.stdout)

    def test_install_ps1_mocked_tasks_path_with_spaces(self):
        pkg = self.root / "My Documents" / "pinterest wallpaper"
        pkg.mkdir(parents=True)
        for name in ("install.ps1", "find_python.ps1", "wallpaper.py"):
            shutil.copy2(ROOT / name, pkg / name)
        py_dir = self.local / "Programs" / "Python" / "Python312"
        exe = make_fake_python(py_dir / "python.exe")
        pythonw = py_dir / "pythonw.exe"
        pythonw.write_text(FAKE_PYTHONW); pythonw.chmod(0o755)
        desktop = self.home / "Desktop"
        desktop.mkdir()
        old = desktop / "Keep This Wallpaper.lnk"
        old.write_text("old shortcut")
        # Re-run over an existing install: old pre-feed config (boards,
        # no feed_url), plus data/history/blocklist and a Favorite that
        # must all survive install.ps1 untouched.
        (pkg / "config.json").write_text(json.dumps({
            "boards": ["https://www.pinterest.com/example/wallpaper/"],
            "feed_url": "FEED_URL_TO_BE_SET",
            "feedback_url": "https://example.com/my-feedback",
            "feedback_key": "my-custom-key",
            "keywords": ["anime wallpapers 4K"], "queue_size": 15}))
        (pkg / "data").mkdir()
        (pkg / "data" / "history.json").write_text('["pin1", "pin2"]')
        (pkg / "data" / "blocklist.json").write_text('{"ids": ["bad"]}')
        (pkg / "Favorites").mkdir()
        (pkg / "Favorites" / "keep.jpg").write_bytes(b"favorite")

        harness = self.root / "harness.ps1"
        harness.write_text(r"""
$global:Tasks = @()
function New-ScheduledTaskSettingsSet {
    param([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries,
          [switch]$StartWhenAvailable, $ExecutionTimeLimit, [string]$MultipleInstances)
    [pscustomobject]@{ LimitMinutes = $ExecutionTimeLimit.TotalMinutes
                       MultipleInstances = $MultipleInstances } }
function New-ScheduledTaskAction {
    param($Execute, $Argument, $WorkingDirectory)
    [pscustomobject]@{ Execute = $Execute; Argument = $Argument
                       WorkingDirectory = $WorkingDirectory } }
function New-ScheduledTaskTrigger {
    param([switch]$AtLogOn, $User, [switch]$Once, $At,
          $RepetitionInterval, $RepetitionDuration)
    $rep = $null
    if ($RepetitionInterval) {
        $rep = [pscustomobject]@{
            IntervalHours = $RepetitionInterval.TotalHours
            DurationDays = $RepetitionDuration.TotalDays } }
    [pscustomobject]@{ AtLogOn = [bool]$AtLogOn; User = $User
                       Delay = $null; Repetition = $rep } }
function New-ScheduledTaskPrincipal {
    param($UserId, $LogonType)
    [pscustomobject]@{ UserId = $UserId; LogonType = $LogonType } }
function Register-ScheduledTask {
    param($TaskName, $Action, $Trigger, $Settings, $Principal,
          $Description, [switch]$Force)
    $global:Tasks += [pscustomobject]@{
        Name = $TaskName; Action = $Action; Trigger = $Trigger
        Settings = $Settings; Principal = $Principal } }
function Get-ScheduledTask {
    param($TaskName)
    # Simulate an older install: the legacy tray task still exists.
    if ($TaskName -eq "PinterestWallpaper-Tray") {
        [pscustomobject]@{ TaskName = $TaskName; State = "Ready" } }
    if ($TaskName -eq "PinterestWallpaper-PreApply" -and
            $global:PreapplyCreated) {
        [pscustomobject]@{ TaskName = $TaskName; State = "Ready" } } }
function Start-Process {
    param($FilePath, $ArgumentList, $Verb, [switch]$Wait,
          [switch]$PassThru)
    if ($Verb -ne "RunAs") {
        return Microsoft.PowerShell.Management\Start-Process @PSBoundParameters }
    # Simulate the user approving UAC: the elevated helper runs in
    # another process and creates the SYSTEM boot task.
    Add-Content $env:PKG_ELEVATED "$Verb $ArgumentList"
    $global:PreapplyCreated = $true
    [pscustomobject]@{ ExitCode = 0 } }
function Stop-ScheduledTask { param($TaskName) }
function Unregister-ScheduledTask {
    param($TaskName, [switch]$Confirm)
    Add-Content $env:PKG_UNREGISTERED $TaskName }
function Get-CimInstance { param($ClassName) @() }
function New-Object {
    param([string]$ComObject)
    if ($ComObject -ne "WScript.Shell") { throw "unexpected COM $ComObject" }
    $shell = [pscustomobject]@{}
    $shell | Add-Member -MemberType ScriptMethod -Name CreateShortcut `
        -Value {
            param($path)
            $lnk = [pscustomobject]@{
                Path = $path; TargetPath = $null; Arguments = $null
                WorkingDirectory = $null; Description = $null
                IconLocation = $null }
            $lnk | Add-Member -MemberType ScriptMethod -Name Save -Value {
                $this | ConvertTo-Json | Set-Content $env:PKG_SHORTCUT }
            $lnk }
    $shell }
& $env:PKG_INSTALL -PythonPath $env:PKG_PYTHON `
    -UserSid "S-1-5-21-111-222-333-1001" -ProfilePath $env:HOME
$global:Tasks | ConvertTo-Json -Depth 5 | Set-Content $env:PKG_TASKS
""")
        env_path = str(self.empty_bin)
        appdata = self.home / "AppData" / "Roaming"
        proc_env = {"PKG_INSTALL": str(pkg / "install.ps1"),
                    "PKG_PYTHON": str(exe),
                    "PKG_TASKS": str(self.root / "tasks.json"),
                    "PKG_SHORTCUT": str(self.root / "shortcut.json"),
                    "PKG_UNREGISTERED": str(self.root / "unregistered.txt"),
                    "PKG_ELEVATED": str(self.root / "elevated.txt"),
                    "APPDATA": str(appdata)}
        env = {"HOME": str(self.home), "PATH": env_path,
               "LOCALAPPDATA": str(self.local),
               "USERPROFILE": str(self.home), "USERNAME": "user",
               "FAKE_PY_LOG": str(self.root / "fake-py.log"), **proc_env}
        proc = subprocess.run([PWSH, "-NoProfile", "-File", str(harness)],
                              env=env, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        tasks = {t["Name"]: t for t in
                 json.loads((self.root / "tasks.json").read_text())}
        # Tray is NOT a scheduled task any more; the legacy tray task
        # from the older install was unregistered.
        self.assertEqual(set(tasks), {"PinterestWallpaper-Apply",
                                      "PinterestWallpaper-Refill"})
        self.assertEqual(
            (self.root / "unregistered.txt").read_text().split(),
            ["PinterestWallpaper-Tray"])
        # Startup shortcut: pythonw target, quoted tray.py argument,
        # package folder as working directory, in the Startup folder.
        lnk = json.loads((self.root / "shortcut.json").read_text())
        self.assertTrue(lnk["Path"].endswith(
            "Programs/Startup/Pinterest Wallpaper Tray.lnk"), lnk["Path"])
        self.assertTrue(lnk["TargetPath"].endswith("pythonw.exe"))
        self.assertEqual(lnk["Arguments"], f'"{pkg}/tray.py"')
        self.assertEqual(lnk["WorkingDirectory"], str(pkg))
        # Tray launched directly and verified via its log line.
        self.assertIn("SUCCESS: tray icon is running", proc.stdout)
        # Pre-logon boot task: setup asked for elevation (UAC) with
        # the target SID/profile, and reports it ON after approval.
        elevated = (self.root / "elevated.txt").read_text()
        self.assertIn("RunAs", elevated)
        self.assertIn("-ElevatedPreapply", elevated)
        self.assertIn("S-1-5-21-111-222-333-1001", elevated)
        self.assertIn("Pre-logon change is ON", proc.stdout)
        self.assertNotIn("FAILURE", proc.stdout)
        for task in tasks.values():
            self.assertTrue(task["Action"]["Execute"].endswith("pythonw.exe"))
            self.assertEqual(task["Principal"]["LogonType"], "Interactive")
            # Explicit user on the principal (full DOMAIN\user identity
            # on Windows; the simulation user here), never left default.
            self.assertTrue(task["Principal"]["UserId"])
            self.assertEqual(task["Trigger"]["User"],
                             task["Principal"]["UserId"])
            self.assertEqual(task["Action"]["WorkingDirectory"], str(pkg))
            # Script path is quoted, so spaces in the folder are safe.
            self.assertTrue(task["Action"]["Argument"].startswith(
                f'"{pkg}'), task["Action"]["Argument"])
        refill = tasks["PinterestWallpaper-Refill"]["Trigger"]
        self.assertEqual(refill["Delay"], "PT2M")
        self.assertEqual(refill["Repetition"]["IntervalHours"], 4)
        log = (self.root / "fake-py.log").read_text()
        self.assertIn("tray.py", log)  # direct tray launch happened
        self.assertIn("--refill --limit 15", log)
        self.assertIn("--apply", log)
        self.assertFalse(old.exists(), "old desktop shortcut removed")
        # Config migrated: feed_url/feedback/interval added, old kept.
        cfg = json.loads((pkg / "config.json").read_text(
            encoding="utf-8-sig"))
        # Placeholder feed_url filled with the live address; the
        # user-customised feedback_url/key are kept untouched.
        self.assertEqual(cfg["feed_url"], "")
        self.assertEqual(cfg["feedback_url"], "https://example.com/my-feedback")
        self.assertEqual(cfg["feedback_key"], "my-custom-key")
        self.assertEqual(cfg["min_change_interval_hours"], 6)
        self.assertEqual(cfg["keywords"], ["anime wallpapers 4K"])
        self.assertIn("boards", cfg)  # kept in file, ignored by the app
        # User data untouched by the re-install.
        self.assertEqual((pkg / "data" / "history.json").read_text(),
                         '["pin1", "pin2"]')
        self.assertEqual((pkg / "data" / "blocklist.json").read_text(),
                         '{"ids": ["bad"]}')
        self.assertEqual((pkg / "Favorites" / "keep.jpg").read_bytes(),
                         b"favorite")
        # Blank placeholder feed in the public copy: setup says so.
        self.assertIn("feed_url in config.json is not set yet",
                      proc.stdout)


    def test_install_reports_failure_when_tray_does_not_start(self):
        # Tray launch produces no "running" log line and no pythonw
        # process: install must print FAILURE and exit non-zero,
        # never a silent "Done!".
        pkg = self.root / "pkg"
        pkg.mkdir(parents=True)
        for name in ("install.ps1", "find_python.ps1", "wallpaper.py"):
            shutil.copy2(ROOT / name, pkg / name)
        py_dir = self.local / "Programs" / "Python" / "Python312"
        exe = make_fake_python(py_dir / "python.exe")
        pythonw = py_dir / "pythonw.exe"
        pythonw.write_text(FAKE_PYTHONW); pythonw.chmod(0o755)
        harness = self.root / "harness-fail.ps1"
        harness.write_text(r"""
function New-ScheduledTaskSettingsSet {
    param([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries,
          [switch]$StartWhenAvailable, $ExecutionTimeLimit, [string]$MultipleInstances)
    [pscustomobject]@{} }
function New-ScheduledTaskAction {
    param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{} }
function New-ScheduledTaskTrigger {
    param([switch]$AtLogOn, $User, [switch]$Once, $At,
          $RepetitionInterval, $RepetitionDuration)
    [pscustomobject]@{ Delay = $null; Repetition = $null } }
function New-ScheduledTaskPrincipal {
    param($UserId, $LogonType) [pscustomobject]@{} }
function Register-ScheduledTask {
    param($TaskName, $Action, $Trigger, $Settings, $Principal,
          $Description, [switch]$Force) }
function Get-ScheduledTask { param($TaskName) }
function Get-CimInstance { param($ClassName) @() }
function New-Object {
    param([string]$ComObject)
    $shell = [pscustomobject]@{}
    $shell | Add-Member -MemberType ScriptMethod -Name CreateShortcut `
        -Value {
            param($path)
            $lnk = [pscustomobject]@{
                Path = $path; TargetPath = $null; Arguments = $null
                WorkingDirectory = $null; Description = $null
                IconLocation = $null }
            $lnk | Add-Member -MemberType ScriptMethod -Name Save -Value {}
            $lnk }
    $shell }
& $env:PKG_INSTALL -PythonPath $env:PKG_PYTHON
exit $LASTEXITCODE
""")
        env = {"HOME": str(self.home), "PATH": str(self.empty_bin),
               "LOCALAPPDATA": str(self.local),
               "USERPROFILE": str(self.home), "USERNAME": "user",
               "APPDATA": str(self.home / "AppData" / "Roaming"),
               "FAKE_PY_LOG": str(self.root / "fake-py.log"),
               "FAKE_TRAY_FAIL": "1",
               "PKG_INSTALL": str(pkg / "install.ps1"),
               "PKG_PYTHON": str(exe)}
        proc = subprocess.run([PWSH, "-NoProfile", "-File", str(harness)],
                              env=env, capture_output=True, text=True,
                              timeout=90)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("FAILURE: the tray icon did not start", proc.stdout)
        self.assertNotIn("SUCCESS", proc.stdout)
        self.assertNotIn("Done!", proc.stdout)

    def test_uninstall_ps1_removes_shortcut_and_tasks(self):
        pkg = self.root / "pkg"
        pkg.mkdir(parents=True)
        shutil.copy2(ROOT / "uninstall.ps1", pkg / "uninstall.ps1")
        appdata = self.home / "AppData" / "Roaming"
        startup = (appdata / "Microsoft" / "Windows" / "Start Menu"
                   / "Programs" / "Startup")
        startup.mkdir(parents=True)
        lnk = startup / "Pinterest Wallpaper Tray.lnk"
        lnk.write_text("shortcut")
        desktop = self.home / "Desktop"
        desktop.mkdir()
        old = desktop / "Not For Me.lnk"
        old.write_text("old")
        harness = self.root / "harness-uninstall.ps1"
        harness.write_text(r"""
function Stop-ScheduledTask { param($TaskName) }
function Unregister-ScheduledTask {
    param($TaskName, [switch]$Confirm)
    Add-Content $env:PKG_UNREGISTERED $TaskName }
function Get-CimInstance { param($ClassName) @() }
function Get-ScheduledTask {
    param($TaskName)
    if ($TaskName -eq "PinterestWallpaper-PreApply" -and
            -not $global:PreapplyRemoved) {
        [pscustomobject]@{ TaskName = $TaskName; State = "Ready" } } }
function Start-Process {
    param($FilePath, $ArgumentList, $Verb, [switch]$Wait,
          [switch]$PassThru)
    # Simulate UAC approval: elevated helper unregisters boot task.
    if ($ArgumentList -match "ElevatedRemovePreapply") {
        Add-Content $env:PKG_UNREGISTERED "PinterestWallpaper-PreApply"
        $global:PreapplyRemoved = $true }
    [pscustomobject]@{ ExitCode = 0 } }
& $env:PKG_UNINSTALL
""")
        env = {"HOME": str(self.home), "PATH": str(self.empty_bin),
               "LOCALAPPDATA": str(self.local),
               "USERPROFILE": str(self.home), "USERNAME": "user",
               "APPDATA": str(appdata),
               "PKG_UNINSTALL": str(pkg / "uninstall.ps1"),
               "PKG_UNREGISTERED": str(self.root / "unregistered.txt")}
        proc = subprocess.run([PWSH, "-NoProfile", "-File", str(harness)],
                              env=env, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(lnk.exists(), "Startup shortcut removed")
        self.assertFalse(old.exists(), "old desktop shortcut removed")
        self.assertEqual(
            (self.root / "unregistered.txt").read_text().split(),
            ["PinterestWallpaper-Apply", "PinterestWallpaper-Refill",
             "PinterestWallpaper-Tray", "PinterestWallpaper-PreApply"])
        self.assertNotIn("could NOT be removed", proc.stdout)

    def test_elevated_preapply_registers_system_boot_task(self):
        pkg = self.root / "pkg"
        pkg.mkdir(parents=True)
        for name in ("install.ps1", "find_python.ps1", "wallpaper.py"):
            shutil.copy2(ROOT / name, pkg / name)
        harness = self.root / "harness-elevated.ps1"
        harness.write_text(r"""
$global:Registered = $null
function New-ScheduledTaskSettingsSet {
    param([switch]$AllowStartIfOnBatteries,
          [switch]$DontStopIfGoingOnBatteries, [switch]$StartWhenAvailable,
          $ExecutionTimeLimit, [string]$MultipleInstances)
    [pscustomobject]@{ MultipleInstances = $MultipleInstances
                       LimitMinutes = $ExecutionTimeLimit.TotalMinutes } }
function New-ScheduledTaskAction {
    param($Execute, $Argument, $WorkingDirectory)
    [pscustomobject]@{ Execute = $Execute; Argument = $Argument
                       WorkingDirectory = $WorkingDirectory } }
function New-ScheduledTaskTrigger {
    param([switch]$AtStartup, [switch]$AtLogOn, $User)
    [pscustomobject]@{ AtStartup = [bool]$AtStartup } }
function New-CimInstance {
    param($ClassName, $Namespace, [switch]$ClientOnly)
    [pscustomobject]@{ ClassName = $ClassName; Enabled = $false
                       Subscription = $null } }
function New-ScheduledTaskPrincipal {
    param($UserId, $LogonType, $RunLevel)
    [pscustomobject]@{ UserId = $UserId; LogonType = $LogonType
                       RunLevel = $RunLevel } }
function Register-ScheduledTask {
    param($TaskName, $Action, $Trigger, $Settings, $Principal,
          $Description, [switch]$Force)
    $global:Registered = [pscustomobject]@{
        Name = $TaskName; Action = $Action; Triggers = @($Trigger)
        Settings = $Settings; Principal = $Principal } }
& $env:PKG_INSTALL -ElevatedPreapply `
    -UserSid "S-1-5-21-111-222-333-1001" `
    -UserName "DESKTOP-TEST\user" -ProfilePath $env:HOME `
    -PythonwPath "C:\Python312\pythonw.exe"
$global:Registered | ConvertTo-Json -Depth 5 |
    Set-Content $env:PKG_TASKS
""")
        env = {"HOME": str(self.home), "PATH": str(self.empty_bin),
               "LOCALAPPDATA": str(self.local),
               "USERPROFILE": str(self.home), "USERNAME": "user",
               "PKG_INSTALL": str(pkg / "install.ps1"),
               "PKG_TASKS": str(self.root / "boot-task.json")}
        proc = subprocess.run([PWSH, "-NoProfile", "-File", str(harness)],
                              env=env, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = json.loads((self.root / "boot-task.json").read_text())
        self.assertEqual(task["Name"], "PinterestWallpaper-PreApply")
        self.assertEqual(task["Principal"]["UserId"], "SYSTEM")
        self.assertEqual(task["Principal"]["LogonType"], "ServiceAccount")
        self.assertEqual(task["Principal"]["RunLevel"], "Highest")
        self.assertEqual(task["Settings"]["MultipleInstances"],
                         "IgnoreNew")
        triggers = task["Triggers"]
        self.assertEqual(len(triggers), 2)
        self.assertTrue(any(t.get("AtStartup") for t in triggers),
                        triggers)
        event = [t for t in triggers if t.get("Subscription")]
        self.assertEqual(len(event), 1)
        self.assertIn("Microsoft-Windows-Kernel-Power",
                      event[0]["Subscription"])
        self.assertIn("EventID=107", event[0]["Subscription"])
        self.assertTrue(event[0]["Enabled"])
        arg = task["Action"]["Argument"]
        self.assertIn("--preapply", arg)
        self.assertIn("--user-sid S-1-5-21-111-222-333-1001", arg)
        self.assertIn('--user-name "DESKTOP-TEST\\user"', arg)
        self.assertIn("wallpaper.py", arg)

    def test_install_declined_uac_degrades_to_logon_only(self):
        # User clicks No on the UAC prompt: install still succeeds,
        # pre-logon reported OFF, logon task remains the fallback.
        pkg = self.root / "pkg"
        pkg.mkdir(parents=True)
        for name in ("install.ps1", "find_python.ps1", "wallpaper.py"):
            shutil.copy2(ROOT / name, pkg / name)
        py_dir = self.local / "Programs" / "Python" / "Python312"
        exe = make_fake_python(py_dir / "python.exe")
        pythonw = py_dir / "pythonw.exe"
        pythonw.write_text(FAKE_PYTHONW); pythonw.chmod(0o755)
        harness = self.root / "harness-declined.ps1"
        harness.write_text(r"""
function New-ScheduledTaskSettingsSet {
    param([switch]$AllowStartIfOnBatteries,
          [switch]$DontStopIfGoingOnBatteries, [switch]$StartWhenAvailable,
          $ExecutionTimeLimit, [string]$MultipleInstances)
    [pscustomobject]@{} }
function New-ScheduledTaskAction {
    param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{} }
function New-ScheduledTaskTrigger {
    param([switch]$AtLogOn, $User, [switch]$Once, $At,
          $RepetitionInterval, $RepetitionDuration)
    [pscustomobject]@{ Delay = $null; Repetition = $null } }
function New-ScheduledTaskPrincipal {
    param($UserId, $LogonType) [pscustomobject]@{} }
function Register-ScheduledTask {
    param($TaskName, $Action, $Trigger, $Settings, $Principal,
          $Description, [switch]$Force) }
function Get-ScheduledTask { param($TaskName) }
function Get-CimInstance { param($ClassName) @() }
function Start-Process {
    param($FilePath, $ArgumentList, $Verb, [switch]$Wait,
          [switch]$PassThru)
    if ($Verb -ne "RunAs") {
        return Microsoft.PowerShell.Management\Start-Process @PSBoundParameters }
    throw "The operation was canceled by the user." }
function New-Object {
    param([string]$ComObject)
    $shell = [pscustomobject]@{}
    $shell | Add-Member -MemberType ScriptMethod -Name CreateShortcut `
        -Value {
            param($path)
            $lnk = [pscustomobject]@{
                Path = $path; TargetPath = $null; Arguments = $null
                WorkingDirectory = $null; Description = $null
                IconLocation = $null }
            $lnk | Add-Member -MemberType ScriptMethod -Name Save -Value {}
            $lnk }
    $shell }
& $env:PKG_INSTALL -PythonPath $env:PKG_PYTHON `
    -UserSid "S-1-5-21-111-222-333-1001" -ProfilePath $env:HOME
""")
        env = {"HOME": str(self.home), "PATH": str(self.empty_bin),
               "LOCALAPPDATA": str(self.local),
               "USERPROFILE": str(self.home), "USERNAME": "user",
               "APPDATA": str(self.home / "AppData" / "Roaming"),
               "FAKE_PY_LOG": str(self.root / "fake-py.log"),
               "PKG_INSTALL": str(pkg / "install.ps1"),
               "PKG_PYTHON": str(exe)}
        proc = subprocess.run([PWSH, "-NoProfile", "-File", str(harness)],
                              env=env, capture_output=True, text=True,
                              timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Pre-logon change is OFF", proc.stdout)
        self.assertIn("SUCCESS: tray icon is running", proc.stdout)


if __name__ == "__main__":
    unittest.main()
