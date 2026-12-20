@echo off
cd /d "%~dp0"
call "%~dp0resolve_python.bat"
if errorlevel 1 (pause & exit /b 1)
echo Liking this wallpaper (feedback for Muse; rotation continues)...
"%PYEXE%" wallpaper.py --like
echo.
pause
