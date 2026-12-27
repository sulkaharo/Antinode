@echo off
rem Build Antinode.exe on Windows. Double-click, or run from a shell.
rem
rem Must run ON Windows: PyInstaller freezes the interpreter and DLLs of the machine it runs
rem on, so it cannot cross-compile from a Mac or a Linux box. Nothing here works elsewhere.
rem
rem Output: dist\Antinode\Antinode.exe plus its DLLs, and dist\Antinode-windows.zip.
rem The folder is the deliverable, not just the exe -- move the whole thing.
setlocal
cd /d "%~dp0.."
echo Antinode Windows build
echo ============================================================

where uv >nul 2>&1
if %errorlevel% neq 0 (
  echo uv not found. Run windows\bootstrap.cmd first, or:
  echo     winget install --id astral-sh.uv
  pause
  exit /b 1
)

echo.
echo Installing build dependencies...
rem The `hw` and `gui` extras are what the app actually needs frozen in; pyinstaller is
rem build-only and deliberately not a project dependency.
uv sync --extra hw --extra gui --extra build
if errorlevel 1 goto failed

echo.
echo Freezing...
rem --noconfirm so a rebuild does not stop to ask about the existing dist\ directory.
uv run pyinstaller --noconfirm --clean windows\Antinode.spec
if errorlevel 1 goto failed

if not exist "dist\Antinode\Antinode.exe" (
  echo.
  echo Build reported success but dist\Antinode\Antinode.exe is missing.
  goto failed
)

echo.
echo Checking the frozen build...
rem Start /wait, not a bare call: the exe is a GUI-subsystem binary, so cmd does not block on
rem it and never sees its exit code. Output goes to the log, which is why it is printed after.
start /wait "" "dist\Antinode\Antinode.exe" --selftest
if errorlevel 1 (
  echo.
  echo The build starts but its selftest failed:
  type "%USERPROFILE%\.corrector\antinode.log"
  goto failed
)
type "%USERPROFILE%\.corrector\antinode.log"

echo.
echo Zipping...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\Antinode\*' -DestinationPath 'dist\Antinode-windows.zip' -Force"

echo.
echo ============================================================
echo Built: dist\Antinode\Antinode.exe
echo Zip:   dist\Antinode-windows.zip
echo.
echo The audio engine (CamillaDSP, GPLv3) is NOT inside the exe. It downloads
echo itself into %%USERPROFILE%%\.corrector\bin the first time you press Play.
echo If the app fails to start, read %%USERPROFILE%%\.corrector\antinode.log
pause
exit /b 0

:failed
echo.
echo Build failed - the output above says why.
pause
exit /b 1
