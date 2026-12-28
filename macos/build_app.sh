#!/usr/bin/env bash
# Build the Antinode Web UI and generate a native macOS Antinode.app bundle.
# Double-click Antinode.app (or drag it to /Applications or your Dock) to launch
# Antinode in a native macOS window via pywebview (WKWebView, no browser chrome).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "==> Building Web UI (ui/dist)"
(cd ui && npm run build)

PY="$ROOT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "ERROR: $PY not found. Run 'python3 install.py' first." >&2
  exit 1
fi

if ! "$PY" -c "import webview" >/dev/null 2>&1; then
  echo "==> Installing pywebview into .venv"
  uv pip install --python "$PY" pywebview
fi

echo "==> Generating Antinode.app"
APP="$("$PY" -c "
import os
from corrector import desktop
print(desktop.make_macos_app(os.getcwd(), '$PY', mode='web'))
")"
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
echo "Done: $APP"
echo "Double-click Antinode.app or drag it to /Applications."
