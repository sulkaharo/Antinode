#!/usr/bin/env bash
# One-line Raspberry Pi appliance installer for Antinode (including the browser Studio UI).
#
# Usage on a fresh Raspberry Pi OS (64-bit Lite):
#   curl -fsSL https://raw.githubusercontent.com/sulkaharo/Antinode/main/linux/install-pi.sh | bash
#
# Optional overrides:
#   ANTINODE_REPO=https://github.com/sulkaharo/Antinode.git
#   ANTINODE_BRANCH=main
#   ANTINODE_DIR=$HOME/corrector
set -euo pipefail

REPO="${ANTINODE_REPO:-https://github.com/sulkaharo/Antinode.git}"
BRANCH="${ANTINODE_BRANCH:-main}"
DIR="${ANTINODE_DIR:-$HOME/corrector}"

echo "==> Antinode Raspberry Pi 1-Line Installer"
echo "    repo:   $REPO ($BRANCH)"
echo "    target: $DIR"

# 1. Ensure git, curl, and openssl (for self-signed HTTPS on port 443) are available
if ! command -v git >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1 || ! command -v openssl >/dev/null 2>&1; then
  echo "==> Installing git, curl, and openssl"
  sudo apt-get update -qq
  sudo apt-get install -y -qq git curl openssl
fi

# 2. Clone or update checkout
if [ -d "$DIR/.git" ]; then
  echo "==> Updating existing checkout in $DIR"
  git -C "$DIR" fetch --depth=1 origin "$BRANCH"
  git -C "$DIR" checkout "$BRANCH"
  git -C "$DIR" pull --ff-only origin "$BRANCH"
else
  echo "==> Cloning Antinode into $DIR"
  git clone --depth=1 --branch "$BRANCH" "$REPO" "$DIR"
fi

cd "$DIR"

# 3. Build Studio Web UI (ui/dist) on fresh installs and updates
if [ -d "$DIR/ui" ]; then
  echo "==> Building Studio Web UI (ui/dist)"
  if ! command -v npm >/dev/null 2>&1; then
    echo "    installing nodejs & npm..."
    sudo apt-get update -qq
    sudo apt-get install -y -qq nodejs npm
  fi
  (cd "$DIR/ui" && npm ci --no-audit --no-fund && npm run build)
fi

# 4. Run full Pi audio/service setup (venv, camilladsp, antinode-tee, boot config,
#    AirPlay/Bluetooth/UPnP, Touch Display 2, and systemd units).
#    Runs as the normal user — pi-setup.sh invokes sudo only where needed.
echo "==> Provisioning Raspberry Pi audio engine & services"
bash "$DIR/linux/pi-setup.sh"

HOST_NAME="$(hostname 2>/dev/null || echo antinode)"
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"

echo ""
echo "======================================================================"
echo "  Antinode is installed and running!"
echo "  Open in any browser on your network:"
echo "    https://${HOST_NAME}.local  (HTTPS — required for Browser Mic calibration)"
echo "    http://${HOST_NAME}.local   (or http://${IP:-<pi-ip>}:8080)"
echo ""
echo "  If this is a fresh Pi, reboot once so boot & CPU-isolation settings"
echo "  take effect:  sudo reboot"
echo ""
echo "  Next steps:"
echo "    1. Open System Setup to map your DAC outputs & inputs."
echo "    2. Plug a calibrated USB mic (e.g. UMIK-1) into the Pi or your laptop."
echo "    3. Open Calibrate -> Measurements to run Level Check, sweep & Auto-Tune."
echo "======================================================================"
