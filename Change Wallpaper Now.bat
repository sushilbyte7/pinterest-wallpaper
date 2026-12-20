@echo off
cd /d "%~dp0"
call "%~dp0resolve_python.bat"
if errorlevel 1 (pause & exit /b 1)
echo Setting a new wallpaper...
"%PYEXE%" wallpaper.py --apply --force
"%PYEXE%" wallpaper.py --status
echo.
pause
