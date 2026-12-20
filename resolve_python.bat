@echo off
rem Sets PYEXE to the full path of a real Python 3.9+ python.exe.
rem Search order and Store-stub rejection live in find_python.ps1.
rem On failure the explanation from find_python.ps1 is printed and
rem this file returns exit code 1.
set "PYEXE="
set "_PYTMP=%TEMP%\pinterest-wallpaper-python-%RANDOM%%RANDOM%.txt"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0find_python.ps1" -PrintPath > "%_PYTMP%" 2>&1
if errorlevel 1 (
    type "%_PYTMP%"
    del "%_PYTMP%" >nul 2>nul
    exit /b 1
)
set /p PYEXE=<"%_PYTMP%"
del "%_PYTMP%" >nul 2>nul
if not defined PYEXE (
    echo Python not found. See the "Python not found" section in README.md.
    exit /b 1
)
exit /b 0
