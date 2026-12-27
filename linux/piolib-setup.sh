#!/usr/bin/env bash
# piolib: the userspace API to the RP1 PIO block (Pi 5), from raspberrypi/utils.
#
# WHY THIS IS HERE. The TOSLINK optical input (docs/toslink-hardware.md) decodes biphase-mark in
# PIO, and before any of that can be believed one question has to be answered against the running
# hardware: can piolib stream continuously, or does the firmware mailbox round trip make it a
# toy? `rxsource` answers it with no board attached -- it side-sets its own pin and reads it back
# through `pio_sm_xfer_data`. So this installs before the hardware exists, on purpose.
#
# TWO DECISIONS WORTH THE LINES, because both look like corner-cutting and are not:
#
# 1. **gcc, not cmake.** Upstream ships a CMakeLists and its README says to use it. cmake is four
#    packages and tens of megabytes on a box whose root filesystem is an SD card, and this
#    project has MEASURED that SD writes are an audible fault in a real-time audio path
#    (CLAUDE.md, "The appliance's storage is an SD card"). The library is three C files. The
#    build below is transcribed from the CMakeLists, not guessed -- including
#    `-DLIBRARY_BUILD=1`, which `add_compile_definitions` sets and which a hand-rolled build
#    would silently omit. If upstream's source list changes, this breaks loudly at compile time.
#
# 2. **Built in /dev/shm.** Same reason: the appliance plays continuously, and a build in $HOME
#    is a few thousand SD writes underneath somebody's music. The artefacts installed to
#    /usr/local are ~64 kB.
#
# Verified against raspberrypi/utils @ 65bad73 on 2026-09-05: builds clean under -Wall -Wextra,
# and `rxsource` completed its 1000 DMA transfers against /dev/pio0 while the appliance was
# playing, with no drop spike in antinode-tee.
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
say()  { printf "${GREEN}==>${NC} %s\n" "$1"; }
warn() { printf "${YELLOW}!! ${NC} %s\n" "$1"; }

REPO="${ANTINODE_PIOLIB_REPO:-https://github.com/raspberrypi/utils.git}"
PREFIX="${ANTINODE_PIOLIB_PREFIX:-/usr/local}"
STAMP="$PREFIX/lib/piolib.rev"
WORK=/dev/shm/antinode-piolib

# The gate is the DEVICE, not the model string. rp1_pio has to be loaded and to have published a
# node, which is the same thing the library needs at runtime -- so a box that fails this check
# could not have used the library anyway, and a Pi 4 or a desktop skips silently rather than
# failing a provisioning run over a feature it does not have.
if [ ! -e /dev/pio0 ]; then
    warn "No /dev/pio0 -- this host has no RP1 PIO (not a Pi 5, or rp1_pio not loaded). Skipping piolib."
    exit 0
fi

for t in git gcc ar; do
    command -v "$t" >/dev/null || { warn "piolib needs '$t' and it is not installed. Skipping."; exit 0; }
done

rm -rf "$WORK"
mkdir -p "$WORK"
# Sparse and blobless: the whole utils repo is not wanted, only piolib. Keeps the clone small
# enough to live in RAM alongside the build.
git clone --depth 1 --filter=blob:none --sparse -q "$REPO" "$WORK/utils"
git -C "$WORK/utils" sparse-checkout set piolib >/dev/null
if [ -n "${ANTINODE_PIOLIB_REV:-}" ]; then
    git -C "$WORK/utils" fetch -q --depth 1 origin "$ANTINODE_PIOLIB_REV"
    git -C "$WORK/utils" checkout -q FETCH_HEAD
fi
REV="$(git -C "$WORK/utils" rev-parse --short HEAD)"

if [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$REV" ] && [ -f "$PREFIX/lib/libpio.a" ]; then
    say "piolib $REV already installed."
    rm -rf "$WORK"
    exit 0
fi

say "Building piolib $REV..."
cd "$WORK/utils/piolib"

# --- Cyclic DMA: add the wrapper upstream does not have yet -------------------------------------
#
# PIO_IOC_SM_CONFIG_XFER_V2 and its FL_DMA_CYCLE flag landed in the kernel on 2026-09-03
# (raspberrypi/linux 50000101a4 and d2a1fe8b8d). piolib knows nothing about them: at master it
# still declares only ioctls 0-3, so there is no way to reach cyclic mode through its API.
#
# WHY THIS MATTERS ENOUGH TO PATCH A DEPENDENCY. Without cyclic DMA the ring is re-armed in
# software between buffers, and each handover costs about 0.3 of an AC-3 frame -- measured end to
# end, 143 corrupt frames over 20 s at 256 kB buffers, falling to zero only at ~1 s buffers. That
# makes the S/PDIF input clean *or* low-latency, never both, and a second of latency against a
# picture is unwatchable. Cyclic mode is a hardware-looped LLI ring with no software on the path,
# which decouples buffer size from integrity entirely.
#
# Appended rather than merged: it needs `rp1_ioctl` and the RP1_PIO type, both private to
# pio_rp1.c. Idempotent, and it disappears the day upstream ships its own wrapper -- at which
# point this block should be deleted rather than left to shadow it.
if ! grep -q "pio_sm_config_xfer_cyclic" pio_rp1.c; then
    cat >> pio_rp1.c <<'CYCLIC_EOF'

/* ---- added by antinode: cyclic DMA, absent from piolib as of 2026-09-05 ---- */

struct rp1_pio_sm_config_xfer_v2_args {
    uint16_t sm;
    uint16_t dir;
    uint32_t flags;
    uint32_t buf_size;
    uint32_t buf_count;
};

#define PIO_IOC_SM_CONFIG_XFER_V2 \
    _IOW(PIO_IOC_MAGIC, 4, struct rp1_pio_sm_config_xfer_v2_args)
#define RP1_PIO_SM_CONFIG_XFER_FL_DMA_CYCLE (1 << 2)

/* Configure a hardware-looped DMA ring. FROM_SM only, per the kernel. Returns 0, or -1 with errno
 * set -- ENOTTY or EINVAL on a kernel older than 2026-09-03, which is the caller's cue to fall
 * back to pio_sm_config_xfer. */
int pio_sm_config_xfer_cyclic(PIO pio, uint sm, uint dir, uint32_t buf_size, uint32_t buf_count)
{
    struct rp1_pio_sm_config_xfer_v2_args args = {
        .sm = (uint16_t)sm,
        .dir = (uint16_t)dir,
        .flags = RP1_PIO_SM_CONFIG_XFER_FL_DMA_CYCLE,
        .buf_size = buf_size,
        .buf_count = buf_count,
    };
    check_sm_param(sm);
    return rp1_ioctl(pio, PIO_IOC_SM_CONFIG_XFER_V2, &args);
}
CYCLIC_EOF
    say "  patched in pio_sm_config_xfer_cyclic()"
fi
# Transcribed from piolib/CMakeLists.txt: add_library(pio piolib.c library_piochips.c pio_rp1.c),
# add_compile_definitions(LIBRARY_BUILD=1), -ffunction-sections, include/ as the public headers.
gcc -c -O2 -Wall -Wextra -DLIBRARY_BUILD=1 -ffunction-sections -Iinclude \
    piolib.c library_piochips.c pio_rp1.c
ar rcs libpio.a piolib.o library_piochips.o pio_rp1.o

sudo install -d "$PREFIX/lib" "$PREFIX/include/piolib/hardware" "$PREFIX/include/piolib/pico"
sudo install -m 644 libpio.a "$PREFIX/lib/"
# The header list is CMakeLists' INCLUDE_FILES, in its own layout.
sudo install -m 644 include/piolib.h include/pio_platform.h "$PREFIX/include/piolib/"
sudo install -m 644 include/hardware/clocks.h include/hardware/gpio.h include/hardware/pio.h \
     include/hardware/pio_instructions.h include/hardware/timer.h "$PREFIX/include/piolib/hardware/"
sudo install -m 644 include/pico/stdlib.h "$PREFIX/include/piolib/pico/"
echo "$REV" | sudo tee "$STAMP" >/dev/null

# `rxsource` is the streaming instrument, not a demo: it is what answers whether piolib can keep a
# state machine fed continuously. Installed so the test can be re-run months later without
# rebuilding the world -- the question is expected to come back every time the kernel moves.
gcc -O2 -Iinclude -Iexamples examples/rxsource.c -o rxsource -L. -lpio
sudo install -m 755 rxsource "$PREFIX/bin/piolib-rxsource"

cd /
rm -rf "$WORK"
say "piolib $REV installed to $PREFIX (libpio.a, headers, piolib-rxsource)."
