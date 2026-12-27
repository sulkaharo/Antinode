#!/usr/bin/env bash
# toslink-setup -- build and install the optical S/PDIF input, so it survives a reinstall.
#
# WHY THIS FILE EXISTS. Until it did, `spdif-capture` and `spdif-decode` were on the appliance
# because somebody typed a gcc line into an ssh session. That is the failure this repo has a rule
# about: a fix that does not land in the install path is not a fix, because after the next power cut
# or reimage nobody knows which state the machine is in. Everything the TOSLINK input needs is here.
#
# What it installs, and what each part is for:
#
#   spdif-capture    RP1 PIO oversamples GPIO12 at 50 MS/s through a cyclic DMA ring
#   spdif-decode     biphase-mark -> S/PDIF subframes -> the IEC 61937 byte stream
#   spdif-out        ASRC + PI loop; the ONLY place the TV's clock and the Pi's are reconciled
#   antinode-spdif   the bridge script that chains those with ffmpeg onto a snd-aloop cable
#   toslink-record   an offline recorder, for looking at what the TV is actually sending
#   antinode-spdif.service
#
# It is idempotent and safe to re-run, and it SKIPS rather than fails when the hardware is absent --
# piolib-setup.sh installs before the receiver board exists, on purpose, and so does this.
set -euo pipefail

PREFIX="${ANTINODE_PREFIX:-/usr/local}"
USER_NAME="${ANTINODE_PI_USER:-$(id -un)}"
HERE="$(cd "$(dirname "$0")" && pwd)"

say()  { printf '  %s\n' "$*"; }
warn() { printf '  !! %s\n' "$*" >&2; }

echo "== TOSLINK optical input =="

for t in gcc; do
    command -v "$t" >/dev/null || { warn "needs '$t'. Skipping."; exit 0; }
done

# The capture half needs piolib; the writer half needs ALSA and libsamplerate. Check each group
# separately so a machine missing only one still gets the other -- and say WHICH is missing, since
# "TOSLINK setup failed" on its own has no remedy in it.
have_pio=1
[ -f "$PREFIX/lib/libpio.a" ] && [ -f "$PREFIX/include/piolib/piolib.h" ] || have_pio=0
if [ "$have_pio" = 0 ]; then
    warn "piolib is not installed -- run ./linux/piolib-setup.sh first. Skipping TOSLINK."
    exit 0
fi

have_snd=1
echo '#include <alsa/asoundlib.h>
#include <samplerate.h>
int main(void){return 0;}' > /tmp/.toslink-probe.c
gcc -o /tmp/.toslink-probe /tmp/.toslink-probe.c -lasound -lsamplerate 2>/dev/null || have_snd=0
rm -f /tmp/.toslink-probe /tmp/.toslink-probe.c
if [ "$have_snd" = 0 ]; then
    warn "needs libasound2-dev and libsamplerate0-dev:"
    warn "  sudo apt-get install -y libasound2-dev libsamplerate0-dev"
    exit 1
fi

# A running binary cannot be overwritten while a process holds it (ETXTBSY) -- the same trap the
# tee rebuild has. Stop first, install, start again at the end.
was_active=0
if systemctl is-active --quiet antinode-spdif 2>/dev/null; then
    was_active=1
    say "stopping antinode-spdif to replace its binaries"
    sudo systemctl stop antinode-spdif
fi

BUILD="$(mktemp -d)"
trap 'rm -rf "$BUILD"' EXIT

say "compiling spdif-capture (piolib)"
gcc -O2 -Wall -I"$PREFIX/include/piolib" -o "$BUILD/spdif-capture" \
    "$HERE/spdif-capture.c" -L"$PREFIX/lib" -lpio

say "compiling spdif-decode"
gcc -O2 -Wall -o "$BUILD/spdif-decode" "$HERE/spdif-decode.c" -lm

say "compiling spdif-out (ALSA + libsamplerate)"
gcc -O2 -Wall -o "$BUILD/spdif-out" "$HERE/spdif-out.c" -lasound -lsamplerate -lpthread

# The in-process deframer. Optional: without libavcodec's headers the bridge still runs, on the
# ffmpeg arm, which is the default anyway -- so a missing dev package costs 19 ms and not the input.
# liba52 when it is there: it decodes a block at a time (256 frames) where libavcodec returns the
# whole 1536-frame lump, and spdif-out's ring is sized for that lump. Optional, because the arm is
# selected at runtime with `--decoder a52` and the libavcodec path is what ships.
A52_FLAGS=""
if [ -f /usr/include/a52dec/a52.h ]; then
    A52_FLAGS="-DHAVE_A52 -la52"
    say "  liba52 found: building the block-at-a-time decode arm as well"
else
    say "  liba52 not installed: --decoder a52 will fall back (apt-get install liba52-0.7.4-dev)"
fi
if gcc -O2 -Wall -o "$BUILD/spdif-ac3" "$HERE/spdif-ac3.c" -lavcodec -lavutil $A52_FLAGS -lm 2>/dev/null; then
    say "compiling spdif-ac3 (in-process IEC 61937 deframe + libavcodec)"
else
    warn "libavcodec headers absent -- skipping spdif-ac3; the ffmpeg decoder arm still works."
    warn "  sudo apt-get install -y libavcodec-dev libavutil-dev"
fi

sudo install -d "$PREFIX/bin"
sudo install -m 755 "$BUILD/spdif-capture" "$BUILD/spdif-decode" "$BUILD/spdif-out" "$PREFIX/bin/"
[ -x "$BUILD/spdif-ac3" ] && sudo install -m 755 "$BUILD/spdif-ac3" "$PREFIX/bin/"

# The CPU plan, so the placement is a declared fact in the install path and not a `taskset` typed
# into an ssh session -- which is where it was, and which dies at the next reboot.
sudo install -d /etc/antinode
sudo install -m 644 "$HERE/cpu-plan.conf" /etc/antinode/cpu-plan.conf
say "installed the CPU plan to /etc/antinode/cpu-plan.conf"

# systemd cannot read CPUAffinity from an EnvironmentFile, so the plan is materialised into
# drop-ins. Drop-ins rather than edits to the unit: the installed unit carries machine-specific
# substitutions that a template copy would destroy, which took playback down once already.
. "$HERE/cpu-plan.conf"
for pair in "antinode-tee:${ANTINODE_CPU_TEE:-}" "antinode-remote:${ANTINODE_CPU_ENGINE:-}"; do
    unit="${pair%%:*}"; cpus="${pair##*:}"
    [ -n "$cpus" ] || continue
    sudo install -d "/etc/systemd/system/$unit.service.d"
    printf '# Generated from /etc/antinode/cpu-plan.conf by toslink-setup.sh. Edit the plan, not this.\n[Service]\nCPUAffinity=%s\n' "$cpus" \
      | sudo tee "/etc/systemd/system/$unit.service.d/cpu.conf" >/dev/null
    say "$unit pinned to CPU $cpus"
done
sudo systemctl daemon-reload
sudo install -m 755 "$HERE/antinode-spdif.sh" "$PREFIX/bin/antinode-spdif"
sudo install -m 755 "$HERE/toslink-record.sh" "$PREFIX/bin/toslink-record"
say "installed to $PREFIX/bin"

# /dev/pio0 is root:gpio, so the service user must be in that group or the capture cannot open it.
if getent group gpio >/dev/null && ! id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx gpio; then
    say "adding $USER_NAME to the gpio group (needed to open /dev/pio0)"
    sudo usermod -aG gpio "$USER_NAME"
    warn "$USER_NAME must log out and back in, or reboot, before the group takes effect."
fi

# The unit template carries User=pi as a placeholder, exactly like the tee's. Substitute, never copy.
say "installing antinode-spdif.service for user $USER_NAME"
sed "s/^User=pi$/User=$USER_NAME/" "$HERE/antinode-spdif.service" \
    | sudo tee /etc/systemd/system/antinode-spdif.service >/dev/null
sudo systemctl daemon-reload

# Enabled, but started only if it was running or the receiver is already seeing light. Starting a
# service that will immediately exit "no S/PDIF framing" during a first install on a machine with no
# board attached is noise, not information.
sudo systemctl enable antinode-spdif >/dev/null 2>&1 || true
if [ "$was_active" = 1 ]; then
    sudo systemctl start antinode-spdif
    say "antinode-spdif restarted."
elif [ -c /dev/pio0 ]; then
    say "enabled. Start it when the TV is outputting:  sudo systemctl start antinode-spdif"
else
    say "enabled. /dev/pio0 is absent -- it will come up on the next boot with the PIO available."
fi

echo "== TOSLINK input installed =="
