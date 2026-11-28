@echo off
chcp 65001 >nul 2>nul
cd /d "%~dp0.."
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PYCMD="
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD goto run
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if defined PYCMD goto run
python3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYCMD=python3"
if defined PYCMD goto run

echo.
echo   Python not found. Installing...
echo.
winget install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements
echo.
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD goto run
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if defined PYCMD goto run
echo.
echo   [X] Python still not found.
echo   Install from https://www.python.org/downloads/ and tick "Add to PATH".
echo.
pause
exit /b 1

:run
start "" %PYCMD% "build\build_gui.py"
exit /b 0
