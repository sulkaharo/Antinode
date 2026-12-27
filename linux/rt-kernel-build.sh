#!/usr/bin/env bash
# Build a PREEMPT_RT kernel for the Pi 5, on a machine with Docker. Produces a tarball to install.
#
#     ./linux/rt-kernel-build.sh [outdir]
#
# WHY A BUILD AND NOT A PACKAGE. Debian ships `linux-image-rt-arm64`, and it is the wrong kernel:
# it is the generic arm64 one, so it carries no bcm2712 device tree, no RP1 southbridge support and
# no HiFiBerry overlays. It would most likely not boot this appliance and certainly would not drive
# the DAC8x. The Raspberry Pi kernel is the one that has to be rebuilt.
#
# WHY IT IS WORTH IT. Every buffer in the latency plan is sized by the worst scheduling delay the
# machine can inflict. A stock kernel under I/O load does milliseconds; PREEMPT_RT turns the worst
# case into roughly 100 microseconds, which is what makes a small DAC ring safe rather than lucky.
# `cyclictest` before and after is the measurement -- not this file's claims.
#
# On Apple Silicon the container is aarch64 and this is a NATIVE build, not emulation.
set -euo pipefail
OUT="${1:-$(cd "$(dirname "$0")/.." && pwd)/build/rt-kernel}"
# The branch must track the appliance's STOCK kernel series, not lag it. This said rpi-6.12.y
# while the Pi runs 6.18.x and the installed RT kernel is 6.18.52-rt-antinode+ -- so the default
# would have quietly built a DOWNGRADE, with modules and device trees for a kernel older than the
# one already on the machine. The override that produced the working build lived only in somebody's
# shell history, which is exactly the state this repo's install-path rule exists to prevent.
BRANCH="${RT_KERNEL_BRANCH:-rpi-6.18.y}"
mkdir -p "$OUT"

command -v docker >/dev/null || { echo "docker is required" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "the docker daemon is not running" >&2; exit 1; }

echo "== building a PREEMPT_RT kernel for bcm2712 from $BRANCH =="
echo "   output -> $OUT"

docker run --rm -v "$OUT":/out -w /work debian:bookworm bash -lc "
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null
apt-get install -y -qq git bc bison flex libssl-dev make libc6-dev libncurses5-dev kmod \
    build-essential >/dev/null
git clone --depth 1 --branch $BRANCH --filter=blob:none \
    https://github.com/raspberrypi/linux.git /work/linux 2>&1 | tail -1
cd /work/linux

make bcm2712_defconfig

# PREEMPT_RT is behind EXPERT, and the preemption model is a choice -- so the other members of that
# choice have to be turned off explicitly or olddefconfig will keep the default and silently build
# a kernel that is not RT at all. That failure is invisible until cyclictest says nothing improved.
scripts/config --enable EXPERT
scripts/config --disable PREEMPT_NONE
scripts/config --disable PREEMPT_VOLUNTARY
scripts/config --disable PREEMPT
scripts/config --enable PREEMPT_RT
# High-resolution timers and full tickless are what RT wants underneath it.
scripts/config --enable HIGH_RES_TIMERS
scripts/config --enable NO_HZ_FULL
# The tick rate, and this is the one that buys LATENCY rather than jitter.
#
# bcm2712_defconfig leaves CONFIG_HZ at 250, so the kernel tick is 4 ms -- measured on the running
# appliance 2026-09-20 by sampling `jiffies` from /proc/timer_list. snd-aloop's cables advance on
# that tick, and they cannot be serviced faster than it. That is the whole reason the optical
# cable's buffer will not come down: `--buffer-us 12000` asks for a 144-frame period, which is
# 3 ms, less than one tick, and it fails with 427 dropouts. 16000 asks for 192 frames = 4 ms
# exactly, and it is clean. The boundary IS the tick.
#
# At 1000 the tick is 1 ms and a 48-frame period becomes serviceable. The cable is 18.1 ms of an
# 82.3 ms budget (12.0 write end + 6.1 read end, measured), and it is the largest remaining item
# that is not structural -- the 28 ms ring is half an AC-3 burst and does not compress.
#
# CONFIG_HZ is a CHOICE, exactly like the preemption model above, so the other members have to be
# disabled explicitly or `olddefconfig` silently keeps 250 and the build looks fine. That lesson is
# already written twenty lines up; this is the same trap in the same file.
scripts/config --disable HZ_100
scripts/config --disable HZ_250
scripts/config --disable HZ_300
scripts/config --enable HZ_1000
scripts/config --set-val HZ 1000
# A local version so the installed modules cannot collide with the stock kernel's.
scripts/config --set-str LOCALVERSION '-rt-antinode'
make olddefconfig

echo '--- the preemption model actually selected ---'
grep -E '^CONFIG_PREEMPT(_RT|_NONE|_VOLUNTARY)?=' .config || true
grep -q '^CONFIG_PREEMPT_RT=y' .config || { echo 'PREEMPT_RT did NOT stick -- refusing to build a kernel that is not RT'; exit 1; }

echo '--- the tick rate actually selected ---'
grep -E '^CONFIG_HZ(_100|_250|_300|_1000)?=' .config || true
grep -q '^CONFIG_HZ=1000' .config || { echo 'CONFIG_HZ did NOT stick -- the cable cannot be serviced faster than the tick, so this build would not move the latency it is being built for'; exit 1; }

echo '--- building (native aarch64) ---'
make -j\$(nproc) Image modules dtbs

echo '--- staging ---'
mkdir -p /out/boot /out/overlays
make INSTALL_MOD_PATH=/out modules_install >/dev/null
cp arch/arm64/boot/Image /out/boot/kernel-rt-antinode.img
cp arch/arm64/boot/dts/broadcom/*.dtb /out/boot/ 2>/dev/null || true
cp arch/arm64/boot/dts/overlays/*.dtb* /out/overlays/ 2>/dev/null || true
cp arch/arm64/boot/dts/overlays/README /out/overlays/ 2>/dev/null || true
KREL=\$(make -s kernelrelease)
echo \"\$KREL\" > /out/KERNEL_RELEASE
echo \"built \$KREL\"
"

echo
echo "== built =="
cat "$OUT/KERNEL_RELEASE" 2>/dev/null
ls -la "$OUT/boot/kernel-rt-antinode.img" 2>/dev/null
du -sh "$OUT" 2>/dev/null
echo
echo "Next: ./linux/rt-kernel-install.sh <host>   (read its warnings first)"
