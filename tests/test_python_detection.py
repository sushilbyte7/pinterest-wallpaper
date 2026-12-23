"""Python-detection tests.

These tests (a) check the script's structure/order as text, and (b) extract
its actual regexes/literals and exercise them with sample inputs, so
the version parsing and Store-stub logic that ship are the ones tested.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FINDER = (ROOT / "find_python.ps1").read_text(encoding="utf-8")


def is_store_stub(path: str) -> bool:
    """Mirror of Test-StoreStubPath using the literal from the script."""
    m = re.search(r"Contains\('([^']+)'\)", FINDER)
    assert m, "stub literal not found in find_python.ps1"
    return m.group(1) in path.replace("/", "\\").lower()


def parse_version(text: str):
    """Mirror of ConvertFrom-PythonVersionText using its own regex."""
    m = re.search(r"\[regex\]::Match\(\$Text, '([^']+)'\)", FINDER)
    assert m, "version regex not found in find_python.ps1"
    hit = re.search(m.group(1), text)
    if not hit:
        return None
    return tuple(int(g) if g else 0 for g in hit.groups())


class CandidateOrderTests(unittest.TestCase):
    def test_search_order_path_py_registry_common(self):
        body = FINDER[FINDER.index("function Get-PythonCandidates"):]
        markers = [
            "Get-Command python -All",          # 1. PATH, every match
            "Get-Command py -ErrorAction",      # 2. py launcher
            r"SOFTWARE\Python\PythonCore",      # 3. registry
            'Programs',                         # 4. common folders
            'anaconda3',                        # 5. conda
        ]
        positions = [body.index(m) for m in markers]
        self.assertEqual(positions, sorted(positions))

    def test_registry_covers_hkcu_and_hklm(self):
        self.assertIn(r"'HKCU:\SOFTWARE\Python\PythonCore'", FINDER)
        self.assertIn(r"'HKLM:\SOFTWARE\Python\PythonCore'", FINDER)
        self.assertIn("WOW6432Node", FINDER)  # 32-bit Python view
        self.assertIn("InstallPath", FINDER)
        self.assertIn("ExecutablePath", FINDER)

    def test_common_folders_covered(self):
        self.assertIn(r"$env:LOCALAPPDATA", FINDER)
        self.assertIn(r"C:\Program Files\Python3*\python.exe", FINDER)
        self.assertIn(r"C:\Program Files (x86)\Python3*\python.exe", FINDER)
        self.assertIn(r"C:\Python3*\python.exe", FINDER)

    def test_py_launcher_asks_for_executable(self):
        self.assertIn("-3 -c", FINDER)
        self.assertIn("sys.executable", FINDER)

    def test_candidates_deduped(self):
        self.assertIn("$seen", FINDER)

    def test_conda_locations_covered(self):
        for needle in (r"$env:USERPROFILE 'anaconda3'",
                       r"$env:USERPROFILE 'miniconda3'",
                       r"C:\ProgramData\anaconda3\python.exe",
                       r"C:\ProgramData\miniconda3\python.exe"):
            self.assertIn(needle, FINDER)

    def test_broad_programs_search_is_last_resort(self):
        # Recursive search under %LOCALAPPDATA%\Programs exists, and
        # Find-Python only runs it after the normal candidates fail.
        self.assertIn("Get-BroadPythonCandidates", FINDER)
        self.assertIn("-Recurse -Filter 'python.exe'", FINDER)
        find = FINDER[FINDER.index("function Find-Python"):]
        self.assertLess(find.index("Get-PythonCandidates"),
                        find.index("Get-BroadPythonCandidates"))


class StoreStubTests(unittest.TestCase):
    def test_windowsapps_stub_rejected(self):
        stub = (r"C:\Users\user\AppData\Local\Microsoft\WindowsApps"
                r"\python.exe")
        self.assertTrue(is_store_stub(stub))
        self.assertTrue(is_store_stub(stub.replace("\\", "/")))
        self.assertTrue(is_store_stub(stub.upper()))

    def test_real_installs_not_rejected(self):
        for path in (
            r"C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe",
            r"C:\Program Files\Python312\python.exe",
            r"C:\Python311\python.exe",
        ):
            self.assertFalse(is_store_stub(path), path)

    def test_candidate_test_rejects_stub_before_running(self):
        body = FINDER[FINDER.index("function Test-PythonCandidate"):]
        self.assertLess(body.index("Test-StoreStubPath"),
                        body.index("--version"))


class VersionTests(unittest.TestCase):
    def test_parses_versions(self):
        self.assertEqual(parse_version("Python 3.12.4"), (3, 12, 4))
        self.assertEqual(parse_version("Python 3.9.0"), (3, 9, 0))
        self.assertEqual(parse_version("Python 3.11"), (3, 11, 0))
        self.assertIsNone(parse_version("not python"))
        self.assertIsNone(parse_version(""))

    def test_minimum_is_3_9(self):
        self.assertIn("[version]'3.9.0'", FINDER)
        for text, ok in [("Python 3.8.10", False), ("Python 3.9.0", True),
                         ("Python 3.12.4", True), ("Python 2.7.18", False)]:
            self.assertEqual(parse_version(text) >= (3, 9, 0), ok, text)

    def test_candidate_must_actually_run(self):
        body = FINDER[FINDER.index("function Test-PythonCandidate"):]
        self.assertIn("--version", body)
        self.assertIn("$LASTEXITCODE", body)
        self.assertIn("Test-Path", body)


class InstallerWiringTests(unittest.TestCase):
    def test_install_bat_resolves_then_uses_full_path(self):
        bat = (ROOT / "install.bat").read_text(encoding="utf-8")
        self.assertIn("resolve_python.bat", bat)
        self.assertIn('"%PYEXE%" -m pip install', bat)
        self.assertIn('-PythonPath "%PYEXE%"', bat)
        self.assertNotIn("where py", bat)
        self.assertNotIn("set PY=python", bat)

    def test_install_ps1_uses_finder_and_pythonw_sibling(self):
        ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("find_python.ps1", ps1)
        self.assertIn("Find-Python", ps1)
        self.assertIn("Test-PythonCandidate", ps1)
        self.assertIn("Get-PythonNotFoundMessage", ps1)
        # pythonw is the sibling of the resolved python.exe, used by
        # both tasks and as the Startup shortcut target for the tray.
        self.assertIn('Join-Path (Split-Path $pythonExe) "pythonw.exe"', ps1)
        self.assertEqual(ps1.count("-Execute $pythonw"), 2)
        self.assertIn("$shortcut.TargetPath = $pythonw", ps1)
        # Preload/apply use the resolved python.exe, not bare python/py.
        self.assertIn("& $pythonExe $script --refill", ps1)
        self.assertIn("& $pythonExe $script --apply", ps1)
        self.assertNotIn("Get-Command python", ps1)
        # Tasks need the interactive session; principal is explicit
        # for both, not left to Register-ScheduledTask defaults. The
        # tray gets the interactive session via the Startup shortcut.
        self.assertIn("New-ScheduledTaskPrincipal", ps1)
        self.assertIn("-LogonType Interactive", ps1)
        self.assertEqual(ps1.count("-Principal $principal"), 2)
        # Plus the SYSTEM boot (pre-logon) task principal.
        self.assertIn('-UserId "SYSTEM"', ps1)
        self.assertIn("-Principal $bootPrincipal", ps1)

    def test_resolve_bat_prints_path_or_explanation(self):
        bat = (ROOT / "resolve_python.bat").read_text(encoding="utf-8")
        self.assertIn("find_python.ps1", bat)
        self.assertIn("-PrintPath", bat)
        self.assertIn("ExecutionPolicy Bypass", bat)
        self.assertIn("set /p PYEXE=", bat)

    def test_fallback_bats_use_resolved_python(self):
        for name in ("run-now.bat", "Keep This Wallpaper.bat",
                     "Resume Wallpaper Changes.bat",
                     "Change Wallpaper Now.bat", "Not For Me.bat",
                     "Open Original Pin.bat"):
            bat = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("resolve_python.bat", bat, name)
            self.assertIn('"%PYEXE%" wallpaper.py', bat, name)
            self.assertNotIn("where py", bat, name)
            self.assertNotIn("set PY=", bat, name)

    def test_not_found_message_is_actionable(self):
        for needle in ("Python 3.9 or newer was not found",
                       "where python", "Start menu",
                       "Add python.exe to PATH", "clean fix",
                       "Microsoft Store stub", "tell Muse"):
            self.assertIn(needle, FINDER)

    def test_readme_troubleshooting(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn('"Python not found" during setup', readme)
        self.assertIn("where python", readme)
        self.assertIn("Start menu", readme)
        self.assertIn("WindowsApps", readme)
        self.assertIn("Anaconda/Miniconda", readme)


if __name__ == "__main__":
    unittest.main()
