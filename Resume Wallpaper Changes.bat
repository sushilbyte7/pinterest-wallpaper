@echo off
cd /d "%~dp0"
call "%~dp0resolve_python.bat"
if errorlevel 1 (pause & exit /b 1)
"%PYEXE%" wallpaper.py --resume
echo.
pause
