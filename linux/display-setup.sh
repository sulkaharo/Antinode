#!/usr/bin/env bash
# Build and install antinode-display: the appliance's own screen.
#
# Mirrors airplay-setup.sh's job for the tee -- compile the C, install the unit with this machine's
# user and paths substituted in, and put the one system file it needs where udev will read it.
#
# TWO THINGS THIS DOES THAT LOOK LIKE CORNER-CUTTING AND ARE NOT:
#
# 1. **Built in /dev/shm.** The appliance plays continuously and its root filesystem is an SD card
#    whose average write parks the device for 37 ms. A build in $HOME is a few thousand writes
#    underneath somebody's music. piolib-setup.sh makes the same choice for the same reason.
#
# 2. **The generated header is checked, not regenerated.** linux/display-constants.h is generated
#    from src/corrector/display_constants.py by scripts/gen-display-header.py, and a provisioning
#    run is the wrong place to regenerate it: if it differs from the module, the checkout is
#    inconsistent and the right answer is to say so loudly rather than to paper over it with a file
#    nobody committed. tests/test_display.py is the guard; this is the second line of defence.
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
say()  { printf "${GREEN}==>${NC} %s\n" "$1"; }
warn() { printf "${YELLOW}!! ${NC} %s\n" "$1"; }
die()  { printf "${RED}!! ${NC} %s\n" "$1"; exit 1; }

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${ANTINODE_PI_USER:-$(id -un)}"
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"
[ -n "$USER_HOME" ] || die "no home directory for user '$USER_NAME'"
BIN_DIR="$USER_HOME/.corrector/bin"
WORK=/dev/shm/antinode-display-build

# The gate is the DEVICE, not the model string: a box with no DRM node could not run this anyway,
# and a desktop or a headless Pi skips silently rather than failing a provisioning run over a
# feature it does not have. Same reasoning as piolib-setup.sh's /dev/pio0 check.
if [ ! -e /dev/dri/card0 ] && [ ! -e /dev/dri/card1 ]; then
    warn "No /dev/dri/card* -- this host has no DRM device. Skipping the display."
    exit 0
fi

# ASK pkg-config what is missing before reaching for apt, and judge the result by whether the
# libraries are there rather than by apt's exit code.
#
# Measured on the appliance 2026-09-26: `apt-get install` exited 1 while installing NOTHING this
# needs -- nine unrelated packages were half-configured from an interrupted system update
# (initramfs-tools failing "to determine device for /", taking the kernel packages with it), and
# dpkg reports that failure for the whole run. All six dependencies here were already present. An
# installer that cannot tell "your dependency is missing" from "an unrelated package on this
# machine is broken" refuses to do work it could perfectly well do.
DEPS="libdrm gbm egl glesv2 freetype2"
if pkg-config --exists $DEPS; then
    say "Build dependencies already present."
else
    say "Installing build dependencies for the display..."
    sudo apt-get install -y --no-install-recommends \
        libdrm-dev libgbm-dev libegl-dev libgles2-mesa-dev libfreetype-dev fonts-dejavu-core \
        >/dev/null 2>&1 || warn "apt reported an error -- checking whether it mattered"
    pkg-config --exists $DEPS || die "still missing one of: $DEPS
    Install them by hand, then re-run this script:
      sudo apt-get install libdrm-dev libgbm-dev libegl-dev libgles2-mesa-dev libfreetype-dev"
fi

# See note 2 above.
if command -v python3 >/dev/null && [ -f "$REPO_DIR/scripts/gen-display-header.py" ]; then
    BEFORE="$(sha1sum "$REPO_DIR/linux/display-constants.h" | cut -d' ' -f1)"
    python3 "$REPO_DIR/scripts/gen-display-header.py" >/dev/null 2>&1 || true
    AFTER="$(sha1sum "$REPO_DIR/linux/display-constants.h" | cut -d' ' -f1)"
    if [ "$BEFORE" != "$AFTER" ]; then
        die "linux/display-constants.h did not match src/corrector/display_constants.py.
    It has been regenerated, but this checkout is inconsistent -- commit the regenerated header.
    Two live views of the same audio that disagree about the scale is a bug this project has
    already paid for."
    fi
fi

say "Building antinode-display..."
rm -rf "$WORK"; mkdir -p "$WORK"
gcc -O2 -Wall -Wextra -std=gnu11 \
    -I"$REPO_DIR/linux" \
    $(pkg-config --cflags libdrm gbm egl glesv2 freetype2) \
    -o "$WORK/antinode-display" \
    "$REPO_DIR/linux/antinode-display.c" \
    "$REPO_DIR/linux/display-gfx.c" \
    "$REPO_DIR/linux/display-feed.c" \
    "$REPO_DIR/linux/display-room.c" \
    $(pkg-config --libs libdrm gbm egl glesv2 freetype2) -lm -lpthread \
    || die "the display failed to build"

mkdir -p "$BIN_DIR"
# A running binary cannot be overwritten while a process holds it, so stop first. This cost an
# afternoon with the tee before anyone wrote it down.
sudo systemctl stop antinode-display 2>/dev/null || true
install -m 0755 "$WORK/antinode-display" "$BIN_DIR/antinode-display"
rm -rf "$WORK"

# The backlight: CHECK, do not "fix".
#
# This shipped a udev rule to chgrp the brightness node to `video`, until the appliance was
# measured on 2026-09-26 and Raspberry Pi OS turned out to ship that exact rule already, in
# /usr/lib/udev/rules.d/60-backlight.rules, character for character. A second copy of a mechanism
# that already exists is the "one owner" rule broken in the install path, so the rule is gone and
# what is left is the PROPERTY it was there to produce -- verified, and named loudly when absent.
#
# Measured on the reference panel: /sys/class/backlight/panel_backlight@1/brightness,
# max_brightness 31 (not 255 -- the ladder works in per cent for exactly this reason),
# mode rw-rw-r-- root:video, and the service's user is in `video`.
BL_NODE="$(ls -d /sys/class/backlight/*/ 2>/dev/null | head -1)"
if [ -z "$BL_NODE" ]; then
    warn "No /sys/class/backlight/* -- the dim/dark ladder cannot work on this machine."
elif sudo -u "$USER_NAME" test -w "$BL_NODE/brightness"; then
    say "Backlight is writable by $USER_NAME ($(basename "$BL_NODE"), max $(cat "$BL_NODE/max_brightness" 2>/dev/null))."
else
    warn "$BL_NODE/brightness is not writable by $USER_NAME, so the screen will never dim."
    warn "  Expected /usr/lib/udev/rules.d/60-backlight.rules to have made it group 'video'."
    warn "  Check:  ls -l $BL_NODE/brightness   and   id -nG $USER_NAME"
fi

say "Installing the antinode-display service..."
# Substituted, never copied: the template carries `pi` and `/home/pi` as placeholders and this
# machine's user is whatever it is. Copying the template verbatim onto a live appliance is the
# mistake that took playback down once; see the warning at the top of the unit.
sed -e "s|^User=pi$|User=$USER_NAME|" \
    -e "s|/home/pi/|$USER_HOME/|g" \
    "$REPO_DIR/linux/antinode-display.service" | sudo tee /etc/systemd/system/antinode-display.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable antinode-display >/dev/null
sudo systemctl restart antinode-display

sleep 1
if systemctl is-active --quiet antinode-display; then
    say "The display is running. What it reports about itself:"
    printf "    journalctl -u antinode-display -f\n"
    printf "    %s/antinode-display --probe   # panel, backlight and touch device\n" "$BIN_DIR"
else
    warn "antinode-display did not start. Run it by hand to see why:"
    printf "    %s/antinode-display --probe\n" "$BIN_DIR"
    printf "    journalctl -u antinode-display -n 40 --no-pager\n"
fi
