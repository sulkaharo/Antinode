#!/usr/bin/env bash
# The on-device sequence for the low-latency work, in dependency order, with the gates stated.
#
#     ./scripts/tomorrow.sh [host] [step]
#
# Ordered so that each step's result decides whether the next one is worth doing, and so that the
# cheapest and most reversible changes come first. Nothing here turns anything on by itself except
# where it says so; steps 0-2 only READ.
#
# Everything that could be settled on a laptop already has been, and is NOT repeated here:
# the deframer is bit-exact against a real capture of this TV (41.7% of the wire bytes), the
# refactored decoder is byte-identical to its predecessor, and CamillaDSP's pipe behaviour was
# measured against a real clock. What is left is what only the appliance can answer.
set -uo pipefail
HOST="${1:-antinode.local}"
STEP="${2:-all}"
run() { [ "$STEP" = all ] || [ "$STEP" = "$1" ]; }

hdr() { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }

if run 0; then
hdr "0. What correction is the appliance actually running? (READ ONLY)"
# The single cheapest large win in the whole plan, and it is a settings change. `cycles` is 85.3 ms
# of filter latency; `audibility` is 22.3. The profile NAME encodes the rule unless it is cycles.
ssh "$HOST" 'cd ~/corrector && .venv/bin/python -c "
from corrector import store
import json, os
try:
    from corrector.remote_play import STATE
except Exception:
    pass
print(\"profiles:\", store.list_profiles())
for n in store.list_profiles():
    try:
        _, meta = store.load_profile(n)
        ch = meta.get(\"channels\") or {}
        worst = max((int(v.get(\"latency_samples\") or 0) for v in ch.values()), default=0)
        fs = next((int(v.get(\"fs\") or 48000) for v in ch.values()), 48000)
        print(f\"  {n:28} {worst*1000.0/fs:6.1f} ms filter latency\")
    except Exception as e:
        print(f\"  {n:28} unreadable: {e}\")
"'
echo "  -> 85 ms means it is on 'cycles'. 22 ms means 'audibility'. 0 ms means magnitude-only."
echo "  -> if it is 85, redesigning at 'audibility' is -63 ms and measures BETTER on pre-echo."
fi

if run 1; then
hdr "1. What is the real-time floor? (READ ONLY -- this number sizes every buffer)"
# Fable's point: whether an 8 ms ring is safe is not an opinion, it is cyclictest under real load.
ssh "$HOST" 'command -v cyclictest >/dev/null || { echo "  cyclictest not installed:"; \
  echo "    sudo apt-get install -y rt-tests"; exit 0; }
  echo "  60 s under the programme that is actually playing:"
  sudo cyclictest -q -m -S -p 80 -i 250 -d 0 -D 60 2>/dev/null | tail -4'
echo "  -> max < 500 us: an 8-11 ms DAC ring is safe, go to step 2."
echo "  -> max 5-20 ms:  a stock kernel under I/O load. Fix that FIRST (governor, isolcpus,"
echo "     IRQ affinity, threadirqs/PREEMPT_RT) or the ring cannot come down at all."
fi

if run 1b; then
hdr "1b. PREEMPT_RT -- the gate for every small buffer below"
cat <<'TXT'
  If step 1's cyclictest max is milliseconds rather than microseconds, nothing below this line is
  safe and no amount of tuning around it will help. PREEMPT_RT turns a stock kernel's worst case
  into roughly 100 us.

  Built on the dev machine (Docker, native aarch64 on Apple Silicon), NOT on the Pi:

    ./linux/rt-kernel-build.sh                     # ~20-40 min, refuses to ship a non-RT kernel
    ./linux/rt-kernel-install.sh <host> install    # alongside the stock kernel, never over it
    ssh <host> sudo reboot
    ./linux/rt-kernel-install.sh <host> status     # uname -v must say PREEMPT_RT

  Then cyclictest again, same load, and compare. That delta is the whole justification.

  ⚠️ A kernel that does not boot cannot be fixed over ssh. The stock kernel is never touched and
  selecting the RT one is a single line in config.txt, so recovery is: power off, SD card into
  another machine, delete the line `kernel=kernel-rt-antinode.img`. Know that before rebooting.

    ./linux/rt-kernel-install.sh <host> revert && ssh <host> sudo reboot
TXT
fi

if run 2; then
hdr "2. Baseline, before changing anything"
./scripts/chain-latency.sh "$HOST" 90
echo "  -> note the TOTAL. It is an UPPER BOUND (docs/low-latency-plan.md section 2b)."
fi

if run 3; then
hdr "3. Deframe on the Pico  -- a CORRECTNESS change, not a latency one"
cat <<'TXT'
  Reviewed 2026-09-18 and the latency argument for this was wrong. The 20-50 ms "tail" in
  spdif-out's gap histogram is the AC-3 BLOCK CADENCE, not USB scheduling: of 1872 reads in ten
  seconds, the 234 in that bucket are ~75% of the 312 blocks that arrived, six reads per block with
  one waiting for the next. The raw tty read gap measured 9.3 ms worst.

  What deframing does buy: 58% fewer bytes, so the tty's 4 kB buffer holds 51 ms of stream instead
  of 21 before it throttles the Pico into a busy-wait -- fewer host stalls reaching the board, and
  fewer samples lost. Ship it for that.
TXT
echo "  Flash once (physical BOOTSEL the first time; after that press 'b' on the port):"
echo "    cd ~/dev/toslink-box/pico && ./build.sh --flash"
echo "    ./scripts/try-deframe.sh $HOST on"
echo "  Gate: 0 skipped bursts, 0 parity errors, and ears."
fi

if run 3b; then
hdr "3b. Is the lateness the READER's scheduling class?  (20 min, decides whether target can drop)"
cat <<'TXT'
  spdif-usb-src and spdif-ac3 are SCHED_OTHER on cores 0-1 -- the cores carrying every mmc and
  xhci interrupt by our own irqaffinity. Before blaming USB, give them a real-time class:

    sudo mkdir -p /etc/systemd/system/antinode-spdif.service.d
    printf '[Service]\nCPUSchedulingPolicy=fifo\nCPUSchedulingPriority=10\n' \
      | sudo tee /etc/systemd/system/antinode-spdif.service.d/rt.conf
    sudo systemctl daemon-reload && sudo systemctl restart antinode-spdif

  Two interleaved 5-minute windows per arm. Compare `worst` in the gap histogram and `fill` min.
  If the lateness collapses, --target-ms can come down; if it does not, the Pico's own
  stream_fifo_max (printed when a stream stops) says whether the BOARD stalled -- and only then is
  libusb or UAC2 worth writing.
TXT
fi

if run 4; then
hdr "4. The chunk -- and with it the DAC fill AND the cable's read end"
echo "  Only if cyclictest said the floor allows it. Then, on the appliance:"
echo "    ./scripts/dial-latency.sh $HOST      # ladders 512 -> 256, gated at each rung"
echo
echo "  buffer = 4 x chunk and target_level = 2 x chunk (export.py:385 records the measurements:"
echo "  1024 -> ALSA buffer 4096 = 85 ms; 512 -> 2048 = 43 ms), so ONE number moves the chunk row,"
echo "  the DAC fill and the cable's read end together."
echo "  STOP AT 256 tomorrow. 128 buys 8 ms more and doubles the exposure; it needs cyclictest"
echo "  under provoked SD writes and a 24 h soak with zero underruns in the ENGINE'S OWN log."
echo "    sudo systemctl restart antinode-remote"
echo "  and re-run ./scripts/chain-latency.sh. THIS IS THE ONE WITH A HISTORY: 512 produced"
echo "  audible scratches before. Listen, do not just read the counters."
fi

if run 5; then
hdr "5. Stage 3, the pipe -- ABANDONED, and here is why"
cat <<'TXT'
  Measured on 2026-09-18 against a real clock (BlackHole), not assumed:

    * CamillaDSP's RawFile capture from a FIFO exits within a second. Only Stdin works,
      so the feeder must be the ENGINE'S PARENT -- and today the Python service spawns
      CamillaDSP, not the bridge. That supervision question is open.
    * A starved pipe does not glitch, it KILLS the engine:
        WARN Playback interrupted, no data available. / INFO Shutting down
      So spdif-out emitting silence rather than blocking is the only thing keeping the
      engine alive, and the failure mode is the whole room going quiet.

  And reviewed 2026-09-18, two more reasons it is not worth solving:

    * antinode-spdif.sh's routing loop tears the whole pipeline down on every TV FORMAT CHANGE by
      design (probe -> decoder exits -> sleep 1 -> re-probe). A pipe-fed engine starves for over a
      second on every stereo<->5.1 switch and, as measured, exits.
    * One engine serves every source, so a Stdin engine needs a devices hot-swap to Alsa capture on
      every AirPlay/UPnP/Bluetooth takeover and back.

  And with BUFFER_US set and the chunk down, the cable is ~13 ms, so Stage 3 is worth about 10.
  That does not buy the above. Do steps 4 and 6 instead.
TXT
fi

hdr "After any change"
echo "  ./scripts/chain-latency.sh $HOST 90     the budget, before and after"
echo "  ./scripts/input-channels.py $HOST       per-channel levels, independent of the engine"
echo "  and LISTEN. Nothing in this appliance counts as working until it has been heard."
