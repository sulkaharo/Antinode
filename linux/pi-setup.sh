#!/usr/bin/env bash
# One-shot provisioning for a Raspberry Pi. Run ON the Pi, from the repo root:
#
#     ./linux/pi-setup.sh
#
# Idempotent: run it again after a `git pull` and it re-syncs deps and restarts the service.
# It installs the OS libraries the audio stack needs, gets uv + the Python environment (via
# the shared bootstrap), names the Pi so `antinode.local` resolves, fetches the CamillaDSP
# engine for this CPU, and installs the REMOTE service so a laptop can drive it.
#
# What it deliberately does NOT do: touch anything requiring choices you should make -- it
# asks before changing the hostname, and it never opens the API to the network without the
# --lan the service already carries being your decision to keep.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
USER_NAME="$(id -un)"
GREEN='\033[0;32m'; YELLOW='\033[0;33m'; NC='\033[0m'
say() { printf "${GREEN}==>${NC} %s\n" "$1"; }
warn() { printf "${YELLOW}!! ${NC} %s\n" "$1"; }

if [ "$(id -u)" = 0 ]; then
    warn "Run this as your normal user (e.g. pi), not root -- it uses sudo only where needed."
    exit 1
fi

# --- OS libraries ------------------------------------------------------------
# PortAudio + libsndfile are the capture/playback path; alsa-utils gives aplay/arecord for
# checking the card; avahi answers antinode.local; git is for pulling updates.
say "Installing system packages (needs your sudo password)..."
sudo apt-get update
sudo apt-get install -y \
    python3-dev libportaudio2 libsndfile1 alsa-utils avahi-daemon git

# --- Python environment ------------------------------------------------------
say "Setting up the Python environment (uv fetches Python if the system has none)..."
./scripts/bootstrap.sh

VENV_PY="$ROOT/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    warn "Expected a venv at $VENV_PY but it is not there -- bootstrap may have failed above."
    exit 1
fi

# --- the audio engine --------------------------------------------------------
# Fetch it now rather than on first Play, so a headless boot has it ready. ensure_engine is
# a no-op if it is already present.
say "Fetching the CamillaDSP engine for this CPU..."
"$VENV_PY" -c "from corrector import engine; ok, why = engine.ensure_engine(print); print(why)" \
    || warn "Engine fetch failed; it will retry on first Play. Reason is above."

# --- hostname, so antinode.local resolves -----------------------------------
CUR_HOST="$(hostname)"
if [ "$CUR_HOST" != "antinode" ]; then
    printf "Set this Pi's hostname to 'antinode' so 'antinode.local' finds it? [y/N] "
    read -r ans
    if [ "${ans:-n}" = "y" ] || [ "${ans:-n}" = "Y" ]; then
        sudo hostnamectl set-hostname antinode
        say "Hostname set to 'antinode' (a reboot makes .local resolution reliable)."
    else
        say "Left hostname as '$CUR_HOST'. Discovery's UDP probe still finds the Pi."
    fi
fi

# --- the remote service ------------------------------------------------------
# Generated with the real user and path rather than the committed /home/pi template, so it
# is correct on a Pi cloned somewhere else or running as a different user.
say "Installing the antinode-remote service..."
UNIT=/etc/systemd/system/antinode-remote.service
CAP="${ANTINODE_CAPTURE:-hw:1,0}"
# Installed FROM linux/antinode-remote.service rather than written out again here. This used to be
# a heredoc, so the same unit existed twice and the two had already drifted -- the repo copy was
# missing AmbientCapabilities, and a fresh install got whichever copy nobody had edited. Only the
# things that genuinely differ per machine are substituted.
HERE="$(cd "$(dirname "$0")" && pwd)"
sed -e "s|^User=pi$|User=$USER_NAME|" \
    -e "s|/home/pi/corrector|$ROOT|g" \
    -e "s|/home/pi/.corrector|$HOME/.corrector|g" \
    -e "s|--capture hw:1,0|--capture $CAP|" \
    "$HERE/antinode-remote.service" | sudo tee "$UNIT" >/dev/null

sudo systemctl daemon-reload
sudo systemctl enable --now antinode-remote
sleep 1
say "Service status:"
systemctl --no-pager --lines=0 status antinode-remote || true

# The Pi is kept current by the dev machine's linux/pi-deploy.sh (rsync + restart), not by a
# self-updater: this Pi is provisioned by rsync and has no .git, and the repo is private, so a
# git-pull timer would only ever no-op. Update it by re-running pi-deploy from your laptop.

# --- boot configuration (/boot/firmware/config.txt) --------------------------
# Ensure audio, KMS display auto-detect (Touch Display 2), and any detected HiFiBerry HAT
# overlay are present so the user never has to hand-edit config.txt.
CONFIG_TXT=/boot/firmware/config.txt
[ -f "$CONFIG_TXT" ] || CONFIG_TXT=/boot/config.txt
if [ -f "$CONFIG_TXT" ]; then
    [ -f "$CONFIG_TXT.antinode-bak" ] || sudo cp "$CONFIG_TXT" "$CONFIG_TXT.antinode-bak"
    _ensure_cfg_line() {
        local line="$1"
        if ! grep -Eq "^[[:space:]]*${line}$" "$CONFIG_TXT"; then
            echo "$line" | sudo tee -a "$CONFIG_TXT" >/dev/null
            say "  added '$line' to $(basename "$CONFIG_TXT") (takes effect after reboot)"
        fi
    }
    _ensure_cfg_line "dtparam=audio=on"
    _ensure_cfg_line "display_auto_detect=1"
    _ensure_cfg_line "dtoverlay=vc4-kms-v3d"
    if [ -r /proc/device-tree/model ] && grep -qi "Raspberry Pi 5" /proc/device-tree/model 2>/dev/null; then
        _ensure_cfg_line "dtoverlay=nospi10"
    fi
    HAT_PROD="$(tr -d '\0' </proc/device-tree/hat/product 2>/dev/null || true)"
    HAT_VEND="$(tr -d '\0' </proc/device-tree/hat/vendor 2>/dev/null || true)"
    if [ "${ANTINODE_HAT:-}" = "dac8x" ] \
        || echo "$HAT_PROD $HAT_VEND" | grep -qiE "8xOUT|8xIN|DAC8x|ADC8x|Raspiaudio"; then
        if ! grep -Eq "^[[:space:]]*dtoverlay=hifiberry-" "$CONFIG_TXT"; then
            _ensure_cfg_line "dtoverlay=hifiberry-dac8x"
        fi
    fi
fi

# --- keep the audio path off the OS's cores, and the logs off the card -------
# Both of these were found the hard way (see docs/backlog.md, "The scratches"). They are here
# rather than in a runbook because a reboot must not silently undo them: an appliance that only
# sounds right until the next power cut is worse than one that never did.
say "Reserving cores for audio and keeping the journal in RAM..."

# The journal in RAM. `Storage=auto` means "persistent if /var/log/journal exists", so whether an
# appliance writes logs to its boot medium depends on whether a directory happens to be there --
# on the reference Pi it IS there (empty), and the journal landed in /run by luck. The medium is an
# SD card measured at 37 ms of device time per average write, and a real-time audio path should not
# share a machine with a logger writing to that.
sudo mkdir -p /etc/systemd/journald.conf.d
sudo cp "$HERE/journald-antinode.conf" /etc/systemd/journald.conf.d/antinode.conf
sudo systemctl restart systemd-journald || warn "journald restart failed -- logs may still be on disk"

# Reserve cores 2-3 for the audio path. The units already pin themselves there (CPUAffinity), but
# that only confines OUR processes; isolcpus is what keeps everything else OUT, and irqaffinity
# moves interrupt servicing to the cores we are not using. Every mmc and xhci interrupt on the
# reference board lands on CPU0 -- mmc1 alone had 3.8 million of them.
#
# Only on a board with cores to spare: isolating half of a dual-core would starve the OS.
CMDLINE=/boot/firmware/cmdline.txt
[ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
if [ "$(nproc)" -ge 4 ] && [ -f "$CMDLINE" ]; then
    if grep -q "isolcpus=" "$CMDLINE"; then
        say "  cores already reserved in $(basename "$CMDLINE")"
    else
        # One backup, kept: this file decides whether the machine boots at all.
        [ -f "$CMDLINE.antinode-bak" ] || sudo cp "$CMDLINE" "$CMDLINE.antinode-bak"
        # Appended on the SAME line -- cmdline.txt is a single line and a newline breaks boot.
        sudo sed -i "s|\$| isolcpus=2,3 irqaffinity=0,1|" "$CMDLINE"
        if [ "$(wc -l < "$CMDLINE")" -gt 1 ]; then
            warn "cmdline.txt gained a newline -- restoring the backup, cores NOT reserved"
            sudo cp "$CMDLINE.antinode-bak" "$CMDLINE"
        else
            warn "cores 2-3 reserved for audio -- takes effect on the NEXT REBOOT"
        fi
    fi
else
    say "  fewer than 4 cores (or no cmdline.txt): leaving CPU isolation alone"
fi

# THREADED IRQs. Without this a hard interrupt handler runs with interrupts disabled for as long as
# it takes, and the worst of them on this board are long; with it, handlers become schedulable
# threads that a SCHED_FIFO audio thread can preempt. It is the single largest safety multiplier
# for a small buffer short of a PREEMPT_RT kernel, and it is one word in the same file.
#
# Separate from the isolcpus block above on purpose: that one is skipped on a small board, and this
# one is worth having on any of them.
if [ -f "$CMDLINE" ]; then
    if grep -q "threadirqs" "$CMDLINE"; then
        say "  threaded IRQs already requested in $(basename "$CMDLINE")"
    else
        [ -f "$CMDLINE.antinode-bak" ] || sudo cp "$CMDLINE" "$CMDLINE.antinode-bak"
        sudo sed -i "s|\$| threadirqs|" "$CMDLINE"
        if [ "$(wc -l < "$CMDLINE")" -gt 1 ]; then
            warn "cmdline.txt gained a newline -- restoring the backup, threadirqs NOT set"
            sudo cp "$CMDLINE.antinode-bak" "$CMDLINE"
        else
            warn "threaded IRQs requested -- takes effect on the NEXT REBOOT"
        fi
    fi
fi

# The governor and USB autosuspend, as a unit so they survive a reboot and are one declared fact.
if [ -f "$HERE/antinode-rt.service" ]; then
    sudo cp "$HERE/antinode-rt.service" /etc/systemd/system/antinode-rt.service
    sudo systemctl daemon-reload
    sudo systemctl enable --now antinode-rt.service >/dev/null 2>&1 \
        && say "  real-time conditions applied (performance governor, no USB autosuspend)" \
        || warn "antinode-rt.service would not start -- governor left as it was"
fi

# --- streaming sources -------------------------------------------------------
# AirPlay and Bluetooth are how audio ENTERS this appliance, so provisioning it without them
# leaves a box that can correct a room and has nothing to correct. Both scripts are idempotent
# and both are skippable, because a Pi with no Bluetooth radio is a legitimate installation.
if [ "${ANTINODE_SKIP_AIRPLAY:-}" != "1" ] && [ -x ./linux/airplay-setup.sh ]; then
    say "Setting up AirPlay..."
    ./linux/airplay-setup.sh || warn "AirPlay setup failed -- run ./linux/airplay-setup.sh by hand"
fi
if [ "${ANTINODE_SKIP_BLUETOOTH:-}" != "1" ] && [ -x ./linux/bluetooth-setup.sh ]; then
    if [ -d /sys/class/bluetooth ] && [ -n "$(ls -A /sys/class/bluetooth 2>/dev/null)" ]; then
        say "Setting up Bluetooth..."
        ./linux/bluetooth-setup.sh || warn "Bluetooth setup failed -- run ./linux/bluetooth-setup.sh by hand"
    else
        warn "No Bluetooth adapter found -- skipping. Run ./linux/bluetooth-setup.sh if you add one."
    fi
fi
if [ "${ANTINODE_SKIP_UPNP:-}" != "1" ] && [ -x ./linux/upnp-setup.sh ]; then
    say "Setting up UPnP/DLNA..."
    ./linux/upnp-setup.sh || warn "UPnP setup failed -- run ./linux/upnp-setup.sh by hand"
fi

# --- PIO userspace, for the optical input ------------------------------------
# The TOSLINK front end decodes S/PDIF in RP1's PIO block, and piolib is the userspace side of
# that. Gated on /dev/pio0 inside the script rather than here, so a Pi 4 or a rebuild on other
# hardware skips it instead of failing. Skippable: nothing in the audio path depends on it yet.
if [ "${ANTINODE_SKIP_PIOLIB:-}" != "1" ] && [ -x ./linux/piolib-setup.sh ]; then
    ./linux/piolib-setup.sh || warn "piolib setup failed -- run ./linux/piolib-setup.sh by hand"
fi

# --- The optical input itself ------------------------------------------------
# Builds spdif-capture, spdif-decode and spdif-out, installs the bridge and its unit. Ordered after
# piolib because the capture links against it, and it skips with a reason when piolib is absent.
#
# This is what makes the TOSLINK input survive a reimage. Before it existed the three binaries were
# on the appliance only because somebody had typed a gcc line into an ssh session, which is the
# state this repo has a rule against being in.
# The CPU plan is installed by toslink-setup.sh (below) because that is where the optical chain's
# pinning is read; the tee and engine units read the same file through a drop-in the same script
# writes. It is here in a comment so somebody looking for "where does affinity come from" in the
# top-level installer finds the answer: linux/cpu-plan.conf.
if [ "${ANTINODE_SKIP_TOSLINK:-}" != "1" ] && [ -x ./linux/toslink-setup.sh ]; then
    ANTINODE_PI_USER="$USER_NAME" ./linux/toslink-setup.sh \
        || warn "TOSLINK setup failed -- run ./linux/toslink-setup.sh by hand"
fi

# --- The appliance's own screen ----------------------------------------------
# Builds antinode-display and installs its unit and its backlight rule. Gated on /dev/dri/card*
# inside the script, so a headless appliance skips it with a reason rather than failing a
# provisioning run over a panel it does not have.
#
# Last, because it is a CLIENT of antinode-remote: there is no point starting a screen before the
# service it draws is installed.
if [ "${ANTINODE_SKIP_DISPLAY:-}" != "1" ] && [ -x ./linux/display-setup.sh ]; then
    ANTINODE_PI_USER="$USER_NAME" ./linux/display-setup.sh \
        || warn "Display setup failed -- run ./linux/display-setup.sh by hand"
fi

IP="$("$VENV_PY" -c 'from corrector.discover import lan_ip; print(lan_ip())' 2>/dev/null || echo '?')"
echo
say "Done."
echo "   The Pi is serving on http://$IP:8080  (and http://antinode.local:8080 if named)."
echo "   Capture device is '$CAP' -- change it by editing $UNIT or setting"
echo "   ANTINODE_CAPTURE before re-running this, then: sudo systemctl restart antinode-remote"
echo "   On your laptop: run 'corrector discover', or set the host in the Measure/Routing tab."
echo "   AirPlay and Bluetooth: this box advertises itself for both -- see docs/sources.md."
echo "   Logs:  journalctl -u antinode-remote -f"
