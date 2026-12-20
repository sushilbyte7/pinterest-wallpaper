@echo off
cd /d "%~dp0"
echo Pinterest Wallpaper Changer - setup
echo.

rem Find a real Python 3.9+ even if it is not on PATH
rem (py launcher, registry and common folders are checked too,
rem and the Microsoft Store stub is ignored). See find_python.ps1.
call "%~dp0resolve_python.bat"
if errorlevel 1 (
    pause
    exit /b 1
)
echo Python: %PYEXE%
echo.

rem No --upgrade on purpose: requirements.txt pins Pillow to >=10,<12,
rem so re-running this also puts Pillow back to 11.x if a newer Pillow
rem (12/13) is installed - some other tools (e.g. gradio) need <12.
echo Installing Pillow, pystray and pywebview...
"%PYEXE%" -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo pip install failed. Check your internet and run it again.
    pause
    exit /b 1
)

echo.
echo Creating tasks, Startup tray shortcut and preloading the queue...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -PythonPath "%PYEXE%"
if %errorlevel% neq 0 (
    echo Something went wrong during setup. See the error above.
    pause
    exit /b 1
)

echo.
pause
