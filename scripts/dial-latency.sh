#!/usr/bin/env bash
# Walk the optical path's latency down, one gated step at a time, and stop where it breaks.
#
#     ./scripts/dial-latency.sh [host]            the whole ladder, measuring at each rung
#     ./scripts/dial-latency.sh [host] revert     back to the shipped settings
#
# Both knobs already exist and both are reversible. What this adds is the GATE on each: a step is
# kept only if the appliance's own counters stay clean through a window, and the window is long
# because this project has been fooled by short ones before (CLAUDE.md, measurement trap 7 -- one
# 60 s window per arm once ranked two configurations backwards).
#
# THE TWO KNOBS, and why they are worth what they are worth:
#
#   chunksize   `target_level` is 2 x chunksize (export._drift_stanza), so the CamillaDSP chunk and
#               the DAC's fill move together -- they are the two biggest rows in the budget and one
#               number sets both. 1024 today = 64 ms of the two; 128 = 8 ms.
#               Measured on a real clock (CoreAudio/BlackHole): CamillaDSP itself runs clean at
#               512, 256 and 128, and only falls apart at 64. So CamillaDSP is not the limit -- the
#               platform's real-time floor is, which is what cyclictest measures.
#
#   --target-ms `spdif-out`'s ring exists to cover the worst gap between input arrivals and nothing
#               else. It is 43 ms because the USB CDC transport had a 47 ms worst gap. spdif-out
#               now prints its own margin -- "target N - worst gap M = +K" -- so this is read, not
#               guessed. Deframing on the Pico removes ~58% of the bytes; if the tail shrinks, this
#               follows it down.
#
# LISTEN AT EVERY RUNG. Chunk 512 produced audible scratches on this appliance once. The counters
# were clean.
set -uo pipefail
HOST="${1:-antinode.local}"
MODE="${2:-ladder}"
WINDOW="${DIAL_WINDOW:-120}"

mode_set() {   # chunksize into mode.json, which direct.overlay reads
    ssh "$HOST" "cd ~/corrector && .venv/bin/python -c \"
from corrector import direct
print(direct.save(direct_chunksize=$1))\" && sudo systemctl restart antinode-remote"
}
target_set() { # --target-ms via a drop-in; never by editing the installed unit
    ssh "$HOST" "sudo mkdir -p /etc/systemd/system/antinode-spdif.service.d && \
      printf '[Service]\nEnvironment=ANTINODE_TOSLINK_TARGET_MS=%s\n' '$1' \
        | sudo tee /etc/systemd/system/antinode-spdif.service.d/target.conf >/dev/null && \
      sudo systemctl daemon-reload && sudo systemctl restart antinode-spdif"
}

health() {     # counters over $WINDOW, from a cursor so nothing is counted twice
    #
    # TWO SOURCES, because the one that matters is not in the journal. CamillaDSP is spawned with
    # `stderr=self._log`, a FILE under ~/.corrector/filters/ (camilla.py:580) -- deliberately, so
    # that nobody has to drain a pipe. So a DAC underrun at a small chunk NEVER reaches journalctl,
    # and the first version of this gate greped only the journal: the one counter the whole chunk
    # ladder depends on was in a file the gate did not read. It would have reported every rung
    # clean right up to the one that made the room crackle.
    local C; C="$(ssh "$HOST" 'journalctl -n0 --show-cursor -o cat | sed -n "s/^-- cursor: //p"')"
    local ENGBEFORE; ENGBEFORE="$(engine_underruns)"
    sleep "$WINDOW"
    local L; L="$(ssh "$HOST" "journalctl --after-cursor='$C' --no-pager -o cat 2>/dev/null")"
    local xr dr ul eng
    xr=$(printf '%s' "$L" | grep -ciE "xrun|underrun|overrun")
    dr=$(printf '%s' "$L" | grep -oE "dropout\(s\)" | wc -l | tr -d ' ')
    ul=$(printf '%s' "$L" | grep -ciE "unlock")
    eng=$(( $(engine_underruns) - ENGBEFORE ))
    [ "$eng" -lt 0 ] && eng=0          # the engine restarted and truncated its log
    printf '    bridge: xruns %-4s dropouts %-4s unlocks %-4s\n' "$xr" "$dr" "$ul"
    printf '    ENGINE underruns (from its own log file): %s\n' "$eng"
    printf '%s' "$L" | grep -E "spdif-out:   ring:" | tail -1 | sed 's/^/    /'
    printf '%s' "$L" | grep -oE "fill [0-9]+ \([0-9]+\.\.[0-9]+\)" | tail -1 | sed 's/^/    fill /'
    [ "$xr" -eq 0 ] && [ "$ul" -eq 0 ] && [ "$eng" -eq 0 ]
}

# CamillaDSP's own log, which is a file and not the journal. Counted rather than tailed so a rung
# can be compared against the one before it.
engine_underruns() {
    ssh "$HOST" "cat ~/.corrector/filters/*.log 2>/dev/null | grep -ciE 'underrun|xrun|Buffer level too low' || echo 0" 2>/dev/null | tail -1
}

# THE LOAD-BEARING ASSUMPTION, read rather than assumed.
#
# The whole ladder rests on CamillaDSP's ALSA buffers scaling with chunksize. The only evidence is
# one coincidence -- the DAC ring measured 4096 frames while chunksize was 1024 -- and if the buffer
# is fixed instead, the ladder moves the chunk row alone and the arithmetic is wrong by tens of ms.
# So every rung prints what ALSA actually allocated, at both ends of the cable and at the DAC.
#
# One ssh per file with a plain awk, rather than anything nested: two earlier attempts at this
# function died in quoting before they ever ran, which is the trap CLAUDE.md names.
hwparams() {
    _hw "DAC        " /proc/asound/sndrpihifiberry/pcm0p/sub0/hw_params
    _hw "cable write" /proc/asound/Loopback2/pcm0p/sub1/hw_params
    _hw "cable read " /proc/asound/Loopback2/pcm1c/sub1/hw_params
    printf '    chunksize  %s\n' \
      "$(ssh "$HOST" "awk '/^  chunksize:/{print \$2; exit}' ~/.corrector/filters/live.yml 2>/dev/null")"
}
_hw() {
    local label="$1" path="$2" out
    out="$(ssh "$HOST" "awk '/period_size/{p=\$2} /buffer_size/{b=\$2} END{if(b==\"\")print \"not open\"; else printf \"buffer %6d frames (%6.1f ms)  period %5d\", b, b/48.0, p}' $path 2>/dev/null")"
    printf '    %s %s\n' "$label" "${out:-unreadable}"
}

if [ "$MODE" = revert ]; then
    echo "== reverting to the shipped settings =="
    mode_set 0
    ssh "$HOST" "sudo rm -f /etc/systemd/system/antinode-spdif.service.d/target.conf && \
                 sudo systemctl daemon-reload && sudo systemctl restart antinode-spdif"
    ./scripts/chain-latency.sh "$HOST" 60
    exit 0
fi

echo "== rung 0: where we start =="
hwparams
./scripts/chain-latency.sh "$HOST" 60 | tail -20

for CH in 512 256 128; do
    echo
    echo "== rung: chunksize $CH  (chunk + target = $((CH*3*1000/48000)) ms) =="
    mode_set "$CH" >/dev/null
    sleep 10
    hwparams
    if health; then
        echo "    counters clean -- KEEP if it also sounds right"
    else
        echo "    NOT clean at $CH. Step back to the last good rung and stop here:"
        echo "      ./scripts/dial-latency.sh $HOST revert   (then set the rung that worked)"
        break
    fi
done

echo
echo "== rung: the cable's WRITE end -- spdif-out's own ALSA ring =="
# 26 ms of the budget, and it has been a flag all along. BUFFER_US is 30000 with PERIOD 128, and
# the program enforces buffer >= 4 periods, so 12000 us (576 frames) is the floor it will accept.
# This is the one knob on the list that does not need the cable deleted to pay out.
echo "  set it with a drop-in, then re-measure:"
echo "    ssh $HOST \"sudo mkdir -p /etc/systemd/system/antinode-spdif.service.d && \\"
echo "      printf '[Service]\\nEnvironment=ANTINODE_TOSLINK_BUFFER_US=12000\\n' | \\"
echo "      sudo tee /etc/systemd/system/antinode-spdif.service.d/bufus.conf >/dev/null && \\"
echo "      sudo systemctl daemon-reload && sudo systemctl restart antinode-spdif\""
echo "  then: hwparams should show the cable write buffer drop from ~1440 to ~576 frames."

echo
echo "== the ring, from its own margin rather than a guess =="
ssh "$HOST" "journalctl -u antinode-spdif -n 200 --no-pager -o cat" | grep -E "ring margin" | tail -3
cat <<'TXT'
    Read the ring line: "target N - 16 ms block sawtooth - L ms lateness = T ms trough".
    The 16 ms is half an AC-3 block and is NOT negotiable -- the decoder emits 1536 frames as a
    lump, so the fill sawtooths around the mean whatever the transport does. The floor is
    therefore about 36 ms today, not 12, and `worst gap` is mostly block cadence rather than
    lateness: of 1872 reads in ten seconds, the 234 in the 20-50 ms bucket are ~75% of the 312
    blocks that arrived.
    Lower the target while the TROUGH stays above ~5 ms and `fill` min stays off the floor.

      ./scripts/dial-latency.sh <host> && \
        ssh <host> "sudo ... ANTINODE_TOSLINK_TARGET_MS=<N>"   (or edit the drop-in this wrote)
TXT
echo
./scripts/chain-latency.sh "$HOST" 90
echo
echo "Then LISTEN. Chunk 512 produced audible scratches here once with clean counters."
