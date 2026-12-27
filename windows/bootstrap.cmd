@echo off
rem Antinode bootstrap for Windows - double-click this file.
rem
rem Solves the chicken-and-egg problem: install.py needs Python, and Windows ships none.
rem uv is a single static binary that can fetch Python itself, so getting uv is the only
rem real step. We ask winget for it - a signed package from the OS package manager - rather
rem than piping a downloaded script into a shell.
setlocal
rem Repo root, not this script's directory: the runners live in windows/ now.
cd /d "%~dp0.."
echo Antinode bootstrap
echo ============================================================

where uv >nul 2>&1
if %errorlevel%==0 goto haveuv

echo.
echo uv not found. Installing it with winget...
winget install --id astral-sh.uv --accept-source-agreements --accept-package-agreements
where uv >nul 2>&1
if %errorlevel%==0 goto haveuv

rem winget may have installed it without refreshing this shell's PATH.
set "UVGUESS=%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe"
if exist "%UVGUESS%" goto haveuvpath

echo.
echo Could not install uv automatically.
echo Install it yourself with either of:
echo     winget install --id astral-sh.uv
echo     powershell -c "irm https://astral.sh/uv/install.ps1 ^| iex"
echo then run this file again.
pause
exit /b 1

:haveuvpath
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"

:haveuv
echo.
echo Using uv:
uv --version
echo.
rem `uv run` fetches a suitable Python by itself, so no system Python is needed.
uv run --no-project --python ">=3.11" install.py
if errorlevel 1 (
  echo.
  echo Install failed - the output above says why.
  pause
  exit /b 1
)
echo.
echo Done. Double-click Antinode.cmd to start.
pause
