@echo off
rem Build the standalone Windows Antinode desktop app (Edge WebView2 + studio Web UI).
rem Output: dist\Antinode\Antinode.exe  (zip dist\Antinode to distribute — no Python needed)
setlocal enabledelayedexpansion

set "ROOT=%~dp0.."
pushd "%ROOT%"

echo ==> Building Web UI (ui\dist)
pushd ui
call npm run build
if errorlevel 1 (
    popd
    popd
    exit /b 1
)
popd

set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo ERROR: .venv not found. Run 'py install.py' first.
    popd
    exit /b 1
)

echo ==> Ensuring pywebview and pyinstaller are installed
"%PY%" -m pip install --quiet pywebview pyinstaller
if errorlevel 1 (
    popd
    exit /b 1
)

echo ==> Freezing dist\Antinode\Antinode.exe
"%PY%" -m PyInstaller --noconfirm --clean windows\AntinodeWeb.spec
if errorlevel 1 (
    popd
    exit /b 1
)

echo ==> Running frozen bundle selftest
"dist\Antinode\Antinode.exe" --selftest
if errorlevel 1 (
    popd
    exit /b 1
)

echo.
echo Done! Built dist\Antinode\Antinode.exe
echo You can also create a source-install Windows shortcut (Antinode.lnk) with:
echo   .venv\Scripts\python.exe -m corrector.desktop --web .
popd
exit /b 0
