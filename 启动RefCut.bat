@echo off
chcp 65001 >nul
cd /d "%~dp0app"
where pythonw >nul 2>nul
if errorlevel 1 goto trypython
start "" pythonw "main.py"
exit /b 0

:trypython
where python >nul 2>nul
if errorlevel 1 goto nopython
start "" python "main.py"
exit /b 0

:nopython
echo.
echo   没找到 Python。
echo.
echo   想要不用装 Python 的版本：用 dist\RefCut-*-open 目录，或运行 build\make_open_release.py。
echo   打包完成后双击 dist\RefCut-*-open\RefCut.bat 直接用。
echo.
echo   或者去 https://www.python.org/downloads/ 装 Python 3.9 以上，
echo   安装时勾选 "Add Python to PATH"。
echo.
pause
exit /b 1
