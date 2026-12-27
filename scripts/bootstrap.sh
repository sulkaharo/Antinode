#!/bin/sh
# Antinode bootstrap for macOS and Linux. Shared by mac/ and linux/, which each
# hold a thin per-platform entry point pointing here.
#
# uv is a single static binary that can fetch Python itself, so getting uv is the only
# real step. Preference order deliberately avoids piping a downloaded script into a
# shell: an existing uv, then a system package manager, then pip, and only if all of
# those fail do we print the upstream one-liner for you to run yourself.
set -e
# Repo root, not this script's directory: the runners live in scripts/ now.
cd "$(dirname "$0")/.."
echo "Antinode bootstrap"
echo "============================================================"

have() { command -v "$1" >/dev/null 2>&1; }

if ! have uv; then
  echo
  echo "uv not found. Trying to install it..."
  if have brew; then
    brew install uv || true
  elif have apt-get && [ "$(id -u)" = 0 ]; then
    apt-get update && apt-get install -y pipx && pipx install uv || true
  fi
  if ! have uv && have python3; then
    echo "trying pip..."
    python3 -m pip install --user --quiet uv || true
    # pip --user installs land outside PATH on many systems
    for d in "$HOME/.local/bin" "$HOME/Library/Python/3."*/bin; do
      [ -x "$d/uv" ] && PATH="$d:$PATH" && export PATH && break
    done
  fi
fi

if ! have uv; then
  echo
  echo "Could not install uv automatically. Install it with one of:"
  echo "    brew install uv"
  echo "    pipx install uv"
  echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
  echo "then run this script again."
  exit 1
fi

echo
echo "Using uv: $(uv --version)"
echo
# uv fetches a suitable Python itself, so no system Python is required.
uv run --no-project --python ">=3.11" install.py

echo
case "$(uname -s)" in
  Darwin) echo "Done. Double-click Antinode.command to start." ;;
  *)      echo "Done. Run ./Antinode or the antinode.desktop entry to start." ;;
esac
