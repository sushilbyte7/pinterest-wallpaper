@echo off
cd /d "%~dp0"
call "%~dp0resolve_python.bat"
if errorlevel 1 (pause & exit /b 1)
echo Blocking this wallpaper and setting a new one...
"%PYEXE%" wallpaper.py --not-for-me
echo.
pause
