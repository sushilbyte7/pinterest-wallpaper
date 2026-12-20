@echo off
cd /d "%~dp0"
echo Pinterest Wallpaper Changer - uninstall
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1"
pause
