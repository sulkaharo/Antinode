#!/usr/bin/env bash
# The appliance's end-to-end latency budget, and the health counters that say whether it is safe.
#
#     ./scripts/chain-latency.sh [host] [seconds]
#
# Every number is read from the RUNNING system rather than computed from config, because the two
# disagree: `target_level` is what the servo AIMS at and the DAC's `delay` is where it actually
# sits. Buffer occupancy is the thing a listener experiences.
#
# **This exists to be run twice** -- once per configuration, identically -- because the question it
# answers is always comparative, and because CLAUDE.md's measurement traps rule out the shortcuts:
# a relative journal window re-counts events across overlapping trials, so the health counters are
# read from a CURSOR captured at the start; and one short window of a high-variance quantity is a
# coin toss, so the window is a parameter and the default is not small.
#
# The budget is a SUM OF BUFFER OCCUPANCIES, not a click-to-click measurement. It is honest about
# where the time sits and it may double-count a few ms where two stages share a ring. The
# authoritative number needs a click on the optical input against the analogue output, which needs
# a loopback cable -- see docs/agent-todo.md F5.
set -uo pipefail
HOST="${1:-antinode.local}"
SECS="${2:-90}"

ms() { awk -v f="$1" 'BEGIN{printf "%.1f", f*1000/48000}'; }

echo "== chain latency on $HOST, ${SECS}s window =="
CURSOR="$(ssh "$HOST" 'journalctl -n0 --show-cursor -o cat 2>/dev/null | sed -n "s/^-- cursor: //p"')"

read -r CHUNK TARGET < <(ssh "$HOST" 'awk "/^  chunksize:/{c=\$2} /^  target_level:/{t=\$2} END{print c, t}" ~/.corrector/filters/live.yml')
# WHICH PATH IS THE LISTENER ON, decided before any row is printed so every row can say whether it
# is on that path. Read from the engine's own config, because the question is what the engine IS
# DOING and not what was asked for.
#
#   analog  -- capture and playback are the SAME card: the ADC8x beside the DAC8x, one crystal.
#              Added 2026-09-26 with analog direct mode. Before this case existed the script saw a
#              capture that was not Loopback2, concluded "engine on the tee fan-out", and summed the
#              optical, bus and fan-out rows into 114.8 ms for a path measured at ~16 ms -- none of
#              those buffers carries a sample the listener hears. An instrument that reports a
#              seven-fold regression for the change that removed them is worse than none.
#   direct  -- the optical cable.        fanout -- the tee's fan-out.
read -r ENGCAP ENGPB < <(ssh "$HOST" 'awk "/^  capture:/{c=1;p=0} /^  playback:/{p=1;c=0} c&&/^    device:/{cd=\$2} p&&/^    device:/{pd=\$2} END{print cd, pd}" ~/.corrector/filters/live.yml')
case "$ENGCAP" in
    "$ENGPB") PATHK=analog ;;
    *Loopback2*) PATHK=direct ;;
    *) PATHK=fanout ;;
esac
OPTOFF=""; [ "$PATHK" = analog ] && OPTOFF="   off the listener's path in analog direct -- not summed"
# The DAC's `delay` is SAMPLED, not read once. Measured 2026-09-20, 796 readings over 40 s on a
# steady AC-3 5.1 programme: min 172 frames, median 654, max 964 -- a range of 3.6 to 20.1 ms for
# one number. A single read of that is a coin toss, and it produced an 18.6 ms row in this very
# script against a true median of 13.6, which then looked like 8 ms of unexplained buffer sitting
# above CamillaDSP's target_level. There was no such buffer. This is CLAUDE.md's trap 7 -- high
# variance beats short windows -- arriving inside the instrument rather than the subject.
#
# The median is reported rather than the mean because the distribution is not symmetric: it is a
# sawtooth refilled once per period, so the mean sits below the middle of the range and the median
# is what a listener's audio actually sits behind most of the time.
read -r DACBUF DACPER DACDELAY DACLO DACHI < <(ssh "$HOST" 'p=/proc/asound/sndrpihifiberry/pcm0p/sub0
awk "/buffer_size/{b=\$2} /period_size/{q=\$2}END{printf \"%s %s \", b, q}" $p/hw_params
for i in $(seq 1 120); do awk "/^delay/{print \$3}" $p/status; sleep 0.02; done \
  | sort -n | awk "{v[NR]=\$1} END{printf \"%d %d %d\", v[int(NR/2)], v[1], v[NR]}"')
# `-b`, not `-n 400`: the bridge prints its budget ONCE at startup, so a tail window misses it
# entirely as soon as the counter lines push it out -- which is what "?" meant the first time.
read -r RINGT ALSAP < <(ssh "$HOST" 'journalctl -u antinode-spdif -b --no-pager -o cat 2>/dev/null | sed -nE "s/.*\(([0-9]+) ms ring \+ ([0-9]+) ms ALSA\).*/\1 \2/p" | tail -1')
# The TROUGH, which is what the ring actually costs a sample -- see the row below for why. Taken
# from spdif-out's own `fill N (min..max)` reports, which are the thing that will actually starve,
# rather than from any probe of ours. The smallest min across the last 30 windows: a single window
# is a draw from a distribution, and the whole point of this number is the worst case.
# The MEDIAN trough across recent windows, with the extremes printed beside it -- not the minimum.
#
# Taking the minimum read 0 on 2026-09-20 and put a 40.6 ms total on screen, because `-b` spans
# the whole boot and `spdif-out` primes its ring from empty at every service start. A settled
# 180 s window on the same configuration showed troughs of 256 (x2) and 384 (x16) and no zeros at
# all. One startup sample was deciding the largest correction in the budget.
#
# Same shape as the DAC row above and fixed the same way: report the middle and show the spread,
# because a single draw from a distribution is not a fact about the system.
read -r RINGLO RINGMIN RINGMAX < <(ssh "$HOST" 'journalctl -u antinode-spdif -b --no-pager -o cat 2>/dev/null \
  | grep -oE "fill [0-9]+ \(([0-9]+)\.\." | grep -oE "\(([0-9]+)" | tr -d "(" | tail -30 \
  | sort -n | awk "{v[NR]=\$1} END{if(NR)printf \"%d %d %d\", v[int((NR+1)/2)], v[1], v[NR]; else print \"0 0 0\"}"')
# BOTH ends of every cable. Only reading the capture ends undercounted the hops by ~90 ms: a
# blocking `snd_pcm_writei` with data behind it does not hold a buffer half full, it holds it FULL,
# so each write end the tee or spdif-out owns sits at the brim of its 40 ms (TEE_LATENCY_US) or
# 30 ms buffer. That fill is latency the listener pays and nothing was counting it.
fill() { ssh "$HOST" "awk '/^delay/{print \$3}' /proc/asound/$1/status 2>/dev/null"; }
TOSW="$(fill Loopback2/pcm0p/sub1)"   ; TOSR="$(fill Loopback2/pcm1c/sub1)"
BUSW="$(fill Loopback/pcm0p/sub0)"    ; BUSR="$(fill Loopback/pcm1c/sub0)"
FANW="$(fill Loopback/pcm0p/sub1)"    ; FANR="$(fill Loopback/pcm1c/sub1)"

printf '  %-34s %8s\n' "stage" "ms"

# The front end is not fixed any more, and the two cost very different amounts. Read which one is
# running rather than assuming: reporting spdif-capture's DMA period on a USB path over-counts by
# 10.5 ms and names a stage that is not in the chain.
#
#   pio   spdif-capture oversamples GPIO12 into a cyclic DMA ring, one --chunk per handover.
#   usb   the Pico did the biphase decode. What is left on the Pi is the board's own 384-word FIFO
#         block (4 ms, one IEC 60958 block, the library's DMA granularity) plus USB CDC. Measured
#         2026-09-13 by reading 64-byte blocks -- 52% returned instantly, 41% inside 1 ms, worst
#         9.3 ms -- so the transport contributes about a millisecond and the FIFO block dominates.
FE="$(ssh "$HOST" 'pgrep -x spdif-usb-src >/dev/null && echo usb || echo pio')"
if [ "$FE" = usb ]; then
    FE_MS=4.0;  FE_LABEL="Pico FIFO block (usb front end)"
else
    FE_MS=10.5; FE_LABEL="spdif-capture DMA period (pio)"
fi
printf '  %-34s %8s%s\n' "$FE_LABEL" "$FE_MS" "$OPTOFF"
# The decode stage's latency depends on WHICH ARM is running, and it is not a buffer anything
# reports -- so it is the one figure here that is reasoned rather than read. ffmpeg's spdif demuxer
# skips the burst padding to the next boundary before returning a packet, so a frame reaches the
# decoder ~32 ms after its first byte; `spdif-ac3` emits it as soon as its last byte arrives, which
# at 640 kbps (a 2560-byte burst in a 6144-byte period) is ~13 ms.
ARM="$(ssh "$HOST" 'journalctl -u antinode-spdif -b --no-pager -o cat 2>/dev/null | sed -nE "s/^TOSLINK: (pcm|bitstream) \(decoder: (.*)\)$/\2/p" | tail -1')"
# MEASURED, not assumed. `spdif-ac3` reports its burst payload size and the arrival time that
# follows from it, because an AC-3 frame cannot be decoded until its last byte is in and IEC 61937
# carries the payload at 4 bytes per 48 kHz frame. This row was a hardcoded 13.0 for the in-process
# arm, and it was the largest single item in the budget -- a guess in the biggest row is where
# effort gets aimed wrongly.
#
# It happened to be nearly right HERE: this television sends 640 kbps, 2560 bytes, 13.3 ms, steady
# at 2560..2560. On a 448 kbps source the true figure is 9.3 and the constant would have been 4 ms
# out, in the row everything else is ranked against.
#
# The ffmpeg arm still gets 32.0: it hands over a whole burst period rather than decoding on the
# last byte, so its cost is the slot, not the payload.
DEC_MEAS="$(ssh "$HOST" 'journalctl -u antinode-spdif -b --no-pager -o cat 2>/dev/null \
  | sed -nE "s/.*= ([0-9.]+) ms to arrive.*/\1/p" | tail -1')"
# With the block-at-a-time arm the frame no longer has to COMPLETE before its audio can move: the
# first block leaves once its own bytes are in. `spdif-ac3` reports the threshold it learned for
# each block, and block 0's is the binding one -- later blocks arrive ahead of their presentation
# times. Bytes/4/48 again, because IEC 61937 carries the payload at 4 bytes per 48 kHz frame.
#
# Measured live: the worst input gap at spdif-out fell from 35.9 ms to 24.0 and a 5-20 ms bucket
# appeared where there had been none, which is the arrival pattern actually changing rather than
# the write size.
INC_B0="$(ssh "$HOST" 'journalctl -u antinode-spdif -b --no-pager -o cat 2>/dev/null \
  | sed -nE "s/.*incremental:.*thresholds ([0-9]+)\/.*/\1/p" | tail -1')"
if [ -n "$INC_B0" ]; then
    DEC_MEAS="$(awk -v b="$INC_B0" 'BEGIN{printf "%.1f", b/4/48}')"
    DEC_NOTE="block 0 of 6 at $INC_B0 B (incremental)"
else
    DEC_NOTE="measured from the payload size"
fi
case "$ARM" in
  native) DEC_MS="${DEC_MEAS:-13.0}" ;;
  *)      DEC_MS=32.0 ;;
esac
printf '  %-34s %8s   %s\n' "AC-3 frame (decoder: ${ARM:-ffmpeg})" "$DEC_MS" \
    "$( [ -n "$OPTOFF" ] && echo "${OPTOFF#   }" || echo "${DEC_NOTE:-ESTIMATE -- spdif-ac3 is not reporting}" )"
# CHARGE THE TROUGH, NOT THE MEAN. This row said the mean and summed it, and that over-stated the
# whole budget by about 23 ms.
#
# The ring holds ~1344 frames on average but that is not a delay any sample suffers. Input arrives
# as 1536-frame AC-3 blocks against a continuous 48 kHz drain, so fill sawtooths; a sample sitting
# high in the sawtooth is not waiting, it is waiting for ITS OWN PRESENTATION TIME, which has not
# arrived yet. Write it out: sample k of a frame enters at t_avail with `trough + k` frames ahead
# of it, so it is read at t_avail + (trough + k)/fs while its nominal time is T + k/fs. The k
# cancels, and the ring's contribution to the source-to-output offset is trough/fs FOR EVERY
# SAMPLE. The remaining ~1088 frames of mean occupancy are early samples idling until their turn.
#
# This also explains the liba52 block-output arm "buying nothing", which was an open puzzle: it
# emits 256-frame blocks but still decodes a whole frame at once, so the ring sees the same step.
# And had it been paced, the PI loop holds the MEAN at target -- so a smaller swing would have
# RAISED the trough and made latency worse. No change was the correct prediction, not a mystery.
printf '  %-34s %8s   %s\n' "spdif-out ring trough" "$(ms "${RINGLO:-0}")" \
    "$( [ -n "$OPTOFF" ] && echo "${OPTOFF#   }" || echo "median of 30 windows ($(ms "${RINGMIN:-0}")..$(ms "${RINGMAX:-0}")); mean is ${RINGT:-?} ms and is NOT a delay" )"
# NOT SUMMED, and this was a real error in this script until 2026-09-14. `spdif-out` writes
# `plughw:Loopback2,0,1` with BUFFER_US=30000 primed half full, and the row below labelled "TOSLINK
# cable write end" reads the fill of `Loopback2/pcm0p/sub1` -- which IS that same ring. The budget
# therefore charged one buffer twice, about 15 ms, in every number this script has ever printed.
# The measured row is kept and this config-derived one is shown for context only.
printf '  %-34s %8s   %s\n' "spdif-out ALSA primed" "${ALSAP:-?}" \
    "the same ring as the cable write end below -- not summed"
printf '  %-34s %8s%s\n' "TOSLINK cable write end" "$(ms "${TOSW:-0}")" "$OPTOFF"
printf '  %-34s %8s%s\n' "TOSLINK cable read end" "$(ms "${TOSR:-0}")" "$OPTOFF"
# DIRECT MODE changes the TOPOLOGY, so it has to change the arithmetic. With the engine capturing
# the optical cable itself, the bus and the fan-out are still there and still being written -- the
# feeder copies the tap onto the bus so the meter, the spectrum and the format follower keep
# working -- but no sample the LISTENER hears passes through either. Summing them anyway reported
# 275.8 ms for a chain that had just got shorter, which is worse than not measuring: it is a real
# improvement disguised as a regression, in an instrument whose entire purpose is the before/after.
#
# Read from the engine's own config rather than from `mode.json`, because the question is what the
# engine IS DOING, not what was asked for -- those disagreed for a day (`docs/changes/
# 2026-09-13-direct-mode-engine-capture.md`). The rows are still printed, because "these buffers
# exist and are 60 ms deep" stays true and someone will want to know why the meter lags the sound.
case "$PATHK" in
    direct) DIRECT=1; OFFPATH="   off the listener's path in direct mode -- not summed" ;;
    analog) DIRECT=1; OFFPATH="$OPTOFF" ;;
    *)      DIRECT=0; OFFPATH="" ;;
esac
printf '  %-34s %8s%s\n' "bus cable write end" "$(ms "${BUSW:-0}")" "$OFFPATH"
printf '  %-34s %8s%s\n' "bus cable read end" "$(ms "${BUSR:-0}")" "$OFFPATH"
printf '  %-34s %8s%s\n' "fan-out write end" "$(ms "${FANW:-0}")" "$OFFPATH"
printf '  %-34s %8s%s\n' "fan-out read end" "$(ms "${FANR:-0}")" "$OFFPATH"
printf '  %-34s %8s\n' "CamillaDSP chunksize ($CHUNK)" "$(ms "${CHUNK:-0}")"
printf '  %-34s %8s   %s\n' "DAC playback fill (buf $DACBUF)" "$(ms "${DACDELAY:-0}")" \
    "median of 120 samples; $(ms "${DACLO:-0}")..$(ms "${DACHI:-0}") over the window"
# NOT ADDED, on purpose: `target_level` is not a separate buffer. CamillaDSP's servo feeds its PI
# controller the PLAYBACK device's delay -- the row above -- so counting both double-counted ~43 ms
# in every budget this script printed before 2026-09-06.
printf '  %-34s %8s   %s\n' "  (target_level $TARGET)" "$(ms "${TARGET:-0}")" "same buffer as the row above -- not summed"
awk -v a="$FE_MS" -v b="$DEC_MS" -v c="$(ms "${RINGLO:-0}")" -v d="${ALSAP:-0}" \
    -v e="$(ms "${TOSW:-0}")" -v f="$(ms "${TOSR:-0}")" -v g="$(ms "${BUSW:-0}")" \
    -v h="$(ms "${BUSR:-0}")" -v i="$(ms "${FANW:-0}")" -v j="$(ms "${FANR:-0}")" \
    -v k="$(ms "${CHUNK:-0}")" -v l="$(ms "${DACDELAY:-0}")" -v direct="$DIRECT" -v pathk="$PATHK" \
    'BEGIN{
        hops = direct ? 0 : g+h+i+j
        # `d` -- spdif-out ALSA primed -- is deliberately absent: it is the same ring as `e`, the
        # cable write end, which is MEASURED where `d` is merely the configured half-buffer.
        if (pathk == "analog")
            # ADC -> one chunk -> DAC. The filter delay of the converters is not in any buffer this
            # can read and is left out, stated rather than guessed.
            printf "  %-34s %8.1f   %s\n", "TOTAL (upper bound)", k+l,
                   "engine on the ADC8x, same card as the DAC (analog direct)"
        else
            printf "  %-34s %8.1f   %s\n", "TOTAL (upper bound)", a+b+c+e+f+hops+k+l,
                   direct ? "engine on the optical cable (direct mode)" : "engine on the tee fan-out"
     }'

echo "  -- watching ${SECS}s for the faults a smaller buffer would cause --"
sleep "$SECS"

echo "  health, from the cursor (so nothing is counted twice):"
ssh "$HOST" "journalctl --after-cursor='$CURSOR' --no-pager -o cat 2>/dev/null" > /tmp/chain-lat.log
drops=$(grep -oE "dropped [0-9]+" /tmp/chain-lat.log | awk '{s+=$2} END{print s+0}')
xr=$(grep -ciE "xrun|underrun|overrun" /tmp/chain-lat.log)
sd=$(grep -oE "[0-9]+ dropout" /tmp/chain-lat.log | awk '{s+=$1} END{print s+0}')
su=$(grep -oE "[0-9]+ unlock" /tmp/chain-lat.log | awk '{s+=$1} END{print s+0}')
par=$(grep -oE "[0-9]+ parity error" /tmp/chain-lat.log | awk '{s+=$1} END{print s+0}')
printf '    tee frames dropped   %s\n    xrun/overrun lines   %s\n' "$drops" "$xr"
# HOW MANY WINDOWS DID spdif-out ACTUALLY REPORT? Without this the three counters above are a
# claim about a process that may not exist. Measured the hard way 2026-09-20: walking --buffer-us
# down to 6000 and then 4000 printed "0 dropouts, 0 unlocks, 0 recentres, 0 xruns" for both, and
# was reported as a clean result -- while the room was silent. spdif-out had REFUSED TO START at
# both values, correctly, saying so on its own stderr:
#
#   --period 128 needs an ALSA ring of at least 512 frames but --buffer-us 4000 gives 192
#
# Zero faults from a program that is not running is the purest form of this repo's own trap: a
# quiet log proves nothing when the writer is silent by construction. A liveness count is the
# cheapest possible fix and it turns a perfect score into an obvious zero.
rep=$(grep -c "locked, fill" /tmp/chain-lat.log)
printf '    spdif-out dropouts   %s\n    spdif-out unlocks    %s\n    decode parity errors %s\n' "$sd" "$su" "$par"
printf '    spdif-out REPORTED   %s window(s)%s\n' "$rep" \
    "$( [ "$rep" -eq 0 ] && printf '   <-- NONE: the counters above are about a process that was not running' )"
# Spaced by seconds, not read three times in a row: a servo that is not hunting is not servoing,
# and three samples inside one of its update periods look identical whether it is working or wedged.
echo "  servo over 15 s (level should sit near target, and should MOVE):"
for _ in 1 2 3 4 5; do
  sleep 3
  curl -s --max-time 10 "http://$HOST:8080/agent/engine" \
    | python3 -c "import json,sys;d=json.load(sys.stdin);
def w(o):
 if isinstance(o,dict):
  for k,v in o.items():
   if k in ('level','target'): print('   ',k,v,end='  ')
   else: w(v)
w(d);print()"
done
