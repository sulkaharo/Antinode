#!/usr/bin/env bash
# Install the PREEMPT_RT kernel built by rt-kernel-build.sh, ALONGSIDE the stock one.
#
#     ./linux/rt-kernel-install.sh [host] [install|revert|restore-boot|status]
#
# ⚠️ READ THIS BEFORE RUNNING IT.
#
# A kernel that does not boot cannot be fixed over ssh. Recovery means powering the Pi down, taking
# the SD card out, putting it in another machine and editing one line of config.txt. That is the
# worst case and it is a real one, so this script is built entirely around making it unlikely and
# making the fix a single line:
#
#   * the stock kernel is NEVER touched or overwritten. The RT kernel is installed under its own
#     name (kernel-rt-antinode.img) and its modules under their own release directory, because the
#     build sets LOCALVERSION=-rt-antinode.
#   * selecting it is ONE line appended to config.txt, and `revert` removes exactly that line.
#   * config.txt is backed up before the first edit, and the backup is kept.
#
# So the recovery, if it will not boot: mount the SD card's first partition on any machine and
# delete the line `kernel=kernel-rt-antinode.img` from config.txt. That is all.
#
# WHAT IT IS FOR. Every buffer in the latency plan is sized by the worst scheduling delay this
# machine can inflict, and a stock kernel under I/O load does milliseconds. Measure it, do not
# believe it: `cyclictest -m -S -p 80 -i 250 -D 60` under the real programme, before and after.
set -euo pipefail
HOST="${1:-antinode.local}"
ACTION="${2:-install}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${RT_KERNEL_OUT:-$HERE/build/rt-kernel}"
CFG=/boot/firmware/config.txt

case "$ACTION" in
status)
    ssh "$HOST" 'echo "  running: $(uname -r)"; echo "  preemption: $(uname -v)"; \
      echo "  installed RT modules:"; ls -d /lib/modules/*rt-antinode* 2>/dev/null || echo "    none"; \
      echo "  config.txt kernel line:"; grep -n "^kernel=" /boot/firmware/config.txt 2>/dev/null || echo "    none (stock)"'
    exit 0 ;;
revert)
    echo "== reverting to the stock kernel =="
    ssh "$HOST" "sudo sed -i '/^kernel=kernel-rt-antinode.img/d' $CFG && grep -c '^kernel=' $CFG || true"
    echo "  the line is gone. REBOOT to go back to the stock kernel:  ssh $HOST sudo reboot"
    echo
    echo "  NOTE: this reverts the KERNEL only. The device trees and overlays in /boot/firmware are"
    echo "  still the ones this script installed. They are generally compatible, but to put the"
    echo "  stock set back as well:    $0 $HOST restore-boot"
    exit 0 ;;
restore-boot)
    # The overlays are what make the sound card work, so restoring them is a separate, explicit
    # action rather than something `revert` does on your behalf while you are not looking.
    echo "== restoring the stock device trees and overlays =="
    ssh "$HOST" 'B=/var/backups/antinode-boot-firmware-prert.tar.gz
      if [ ! -f "$B" ]; then
        echo "  no backup at $B."
        echo "  The stock set can be reinstalled from the distribution instead:"
        echo "    sudo apt-get install --reinstall linux-image-rpi-2712"
        exit 1
      fi
      sudo tar --no-same-owner -C /boot/firmware -xzf "$B" && echo "  restored from $B"'
    echo "  REBOOT for it to take effect:  ssh $HOST sudo reboot"
    exit 0 ;;
install) ;;
*) echo "usage: $0 [host] [install|revert|restore-boot|status]" >&2; exit 2 ;;
esac

[ -f "$OUT/boot/kernel-rt-antinode.img" ] || { echo "no built kernel at $OUT -- run rt-kernel-build.sh first" >&2; exit 1; }
KREL="$(cat "$OUT/KERNEL_RELEASE")"
echo "== installing $KREL onto $HOST, alongside the stock kernel =="

# Modules first. If the kernel boots without its modules the machine comes up with no sound card
# and no network, which is a far worse place to debug from than not booting at all.
echo "  modules..."
tar -C "$OUT" -czf - "lib/modules/$KREL" | ssh "$HOST" 'sudo tar -C / -xzf -'
ssh "$HOST" "sudo depmod -a '$KREL'"

# BACK UP WHAT IS ABOUT TO BE OVERWRITTEN, once, and keep it.
#
# This step was missing until 2026-09-19 and it was a real hole: the tars below replace every
# device tree and every overlay in /boot/firmware with ones built from source, including
# `hifiberry-dac8x.dtbo`, which is what makes the sound card work. config.txt was backed up from
# the start and these were not, so "put it back the way it was" meant reinstalling a Debian package
# rather than restoring a file -- and that is a bad thing to discover while the appliance is silent.
#
# The backup lands on the ROOT filesystem, not in /boot/firmware: that partition is FAT and small,
# and a backup stored inside the thing it protects is not a backup. This is an install-time write
# to the SD card, which is fine -- nothing is playing through it.
echo "  backing up the stock device trees and overlays..."
ssh "$HOST" 'set -e
  B=/var/backups/antinode-boot-firmware-prert.tar.gz
  if [ -f "$B" ]; then
    echo "    a backup already exists ($B) -- keeping the FIRST one, which is the stock set"
  else
    sudo mkdir -p /var/backups
    sudo tar -C /boot/firmware -czf "$B"       $(cd /boot/firmware && ls *.dtb 2>/dev/null | tr "\n" " ") overlays 2>/dev/null || true
    echo "    saved $(sudo du -h "$B" 2>/dev/null | cut -f1) to $B"
  fi'

echo "  kernel image and device trees..."
# --no-same-owner: /boot/firmware is FAT and has no concept of ownership, so tar's chown fails on
# every file and it exits non-zero having written them anyway -- a failure that looks total and is
# not, which is worse than either.
tar -C "$OUT/boot" -czf - . | ssh "$HOST" 'sudo tar --no-same-owner -C /boot/firmware -xzf -'
if [ -d "$OUT/overlays" ]; then
    tar -C "$OUT/overlays" -czf - . | ssh "$HOST" 'sudo tar --no-same-owner -C /boot/firmware/overlays -xzf -'
fi

echo "  selecting it in config.txt (one line, reversible)..."
ssh "$HOST" "sudo cp -n $CFG $CFG.antinode-prert-bak; \
  grep -q '^kernel=kernel-rt-antinode.img' $CFG || \
  echo 'kernel=kernel-rt-antinode.img' | sudo tee -a $CFG >/dev/null"

cat <<TXT

== installed, NOT yet running ==

  reboot:   ssh $HOST sudo reboot
  check:    ./linux/rt-kernel-install.sh $HOST status      (uname -v should say PREEMPT_RT)
  measure:  ssh $HOST 'sudo cyclictest -m -S -p 80 -i 250 -D 60'   before and after, under
            the real programme, with the SD card provoked
  revert:   ./linux/rt-kernel-install.sh $HOST revert && ssh $HOST sudo reboot

  If it does not come back: power off, take the SD card out, and delete the line
  'kernel=kernel-rt-antinode.img' from config.txt on the first partition. The stock kernel and its
  modules were never touched.
TXT
