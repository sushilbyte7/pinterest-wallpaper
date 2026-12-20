@echo off
cd /d "%~dp0"
call "%~dp0resolve_python.bat"
if errorlevel 1 (pause & exit /b 1)
echo Refilling the queue and setting a new wallpaper...
"%PYEXE%" wallpaper.py --verbose
echo.
echo To see the log, open data\wallpaper.log
echo.
pause
