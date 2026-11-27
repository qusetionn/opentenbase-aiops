@echo off
setlocal
title OpenTenBase AIOps Platform
cd /d "%~dp0"

rem Prefer pythonw.exe: no console window, behaves like a normal desktop app.
where pythonw.exe >nul 2>&1
if not errorlevel 1 (
    start "" pythonw.exe "%~dp0desktop.py"
    exit /b 0
)

rem Fallback: common install location.
if exist "E:\python\pythonw.exe" (
    start "" "E:\python\pythonw.exe" "%~dp0desktop.py"
    exit /b 0
)

echo.
echo pythonw.exe not found.
echo Please install Python 3.10+ or add its folder to PATH.
echo Or run manually:  python desktop.py
echo.
pause
exit /b 1