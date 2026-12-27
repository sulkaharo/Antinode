#!/usr/bin/env bash
# antinode-spdif -- the TOSLINK optical input, as a program source on the bus.
#
# From this script's output onwards the optical input is indistinguishable from AirPlay: it writes
# its own snd-aloop cable, and the arbiter and feeder decide when that cable reaches the bus. What
# is different is that there is no receiver daemon upstream of us. The whole path is ours:
#
#   GPIO12          the board: Cliff ORJ-8 -> 74HC14 -> 101 ohm -> twisted pair
#   spdif-capture   RP1 PIO oversamples the pin at 50 MS/s through a CYCLIC DMA ring
#   spdif-decode    biphase-mark -> S/PDIF subframes -> S16_LE stereo (the IEC 61937 stream)
#   ffmpeg          demuxes IEC 61937, decodes AC-3, emits multichannel PCM
#   spdif-out       ASRC + PI loop, and writes the TOSLINK cable
#
# **Cyclic DMA is not optional here.** With the software-rearmed ring, every buffer handover costs
# about 0.3 of an AC-3 frame, and an AC-3 frame spans 3072 subframes so any loss inside it destroys
# the whole 32 ms. Measured end to end over 20 s of real 5.1: 143 corrupt frames at a 42 ms period,
# falling to zero only at ~1 s buffers. A second of latency against a picture is unwatchable, so
# that trade ruled out a TV source entirely. Cyclic mode is a hardware-looped ring with no software
# on the descriptor path, and it gives 0 corrupt frames at a 10.5 ms period. It needs a kernel from
# 2026-09-03 or later; `spdif-capture` says so and falls back rather than pretending.
#
# **Why ffmpeg rather than our own decoder.** AGENTS.md's tight-glue rule. Its spdif demuxer is the
# same code src/corrector/spdif.py was transcribed from, libavcodec is already installed here, and
# it brings what docs/backlog.md lists as traps and a hand-rolled decoder would get wrong for
# months: dialnorm, DRC, channel order (FL FR FC LFE SL SR), pause and null bursts. Our own code
# fills the gap ffmpeg cannot see -- a GPIO pin and a biphase-mark waveform.
set -uo pipefail

# Which front end brings the optical signal in. Both write the same S16_LE stereo subframe payload
# into the same downstream stages, so they are directly comparable on one set of counters.
#
#   usb   the Pico board over USB CDC. It does the biphase decode itself, so the Pi spends nothing
#         on 50 MS/s oversampling or 6.25 MB/s of DMA, and no kernel version is pinned.
#   pio   the GPIO12 board through RP1 PIO. Needs a 2026-09-03+ kernel for cyclic DMA.
FRONTEND="${ANTINODE_TOSLINK_FRONTEND:-usb}"
# Deframe on the Pico rather than on the Pi. Off by default until it has been heard: the audio is
# verified bit-exact offline, but nothing in this appliance counts as working until somebody has
# listened to it. `ANTINODE_TOSLINK_DEFRAME=1` turns it on, and it applies to the USB front end and
# the bitstream arm only -- the PIO front end has no firmware to ask, and PCM has no preambles.
# Which AC-3 decoder the native arm uses. `a52` decodes a block at a time (256 frames) where
# libavcodec returns the whole 1536-frame frame, and `spdif-out`'s ring is sized for that lump.
# Empty means libavcodec, which is what ships.
AC3_DECODER="${ANTINODE_TOSLINK_AC3_DECODER:-}"
AC3_ARG=""
[ -n "$AC3_DECODER" ] && AC3_ARG="--decoder $AC3_DECODER"
# Block-at-a-time AC-3 decode: a block leaves as soon as ITS bytes have arrived rather than when
# the frame's last byte has. Implies liba52, which is the only arm that can decode a block at a
# time. Measured on 100 captured frames of this television's 640 kbps stream: block 0 is decodable
# 675 bytes into 2560, and with the safety margin it leaves at 885 bytes -- 4.6 ms against 13.33,
# so 8.7 ms off the largest row in the budget.
#
# Both gates it had to pass were measured offline on captures, not reasoned about:
#   * byte-identical to the whole-frame liba52 decode, on 488 stereo and 244 surround frames;
#   * liba52's channel map identical to libavcodec's to 0.0 dB on every one of the six channels,
#     checked on REAL 5.1 content where each carries distinct signal. The stereo capture could not
#     clear that -- four channels were silent in both -- and the map is this arm's documented
#     hazard: wrong speakers, days later, with every counter clean.
#
# Verified LIVE on the appliance under a real 5.1 film, 150 s: 0 dropouts, 0 unlocks, 0 recentres,
# 0 xruns, 0 tee frames dropped, 21196 blocks emitted early and 0 violations. The arrival pattern
# at spdif-out genuinely changed rather than just the write size -- the worst input gap fell from
# 35.9 ms to 23.9, a 5-20 ms bucket appeared where there had been none (0 -> ~510 per 10 s), and
# the ring's fill spread collapsed from 2048 frames to 1408. That collapse was the gate the liba52
# arm's own docstring set for keeping it.
#
# --target-ms 20 was tried on the back of it and is TOO FAR: 10 dropouts in 150 s with the trough
# reaching 0. 26 stands.
#
# **OFF by default since 2026-09-27: the map hazard above happened.** Stereo music, which this
# television wraps in a 5.1 AC-3 stream, came out of this arm on C and RL. Read off spdif-out's tap
# with both decoders on the same live stream:
#     block-at-a-time liba52   [-240.0, -94.8, -22.4, -240.0, -21.5, -94.8]
#     libavcodec               [ -22.1, -21.0, -94.9, -240.0, -94.9, -94.9]
# The 5.1 gate above could not see it, because stereo was the one case it never cleared. In the room
# the graphs went dark, the goniometer drew nothing, and the routing stayed wide because C and RL
# never fell silent. 8.7 ms is not worth a wrong map. Set ANTINODE_TOSLINK_INCREMENTAL=1 to use the
# arm again, and fix its stereo map before making it the default.
AC3_INCREMENTAL="${ANTINODE_TOSLINK_INCREMENTAL:-0}"
[ "$AC3_INCREMENTAL" = 1 ] && AC3_ARG="$AC3_ARG --incremental"

DEFRAME="${ANTINODE_TOSLINK_DEFRAME:-0}"
[ "$FRONTEND" = usb ] || DEFRAME=0
USBDEV="${ANTINODE_TOSLINK_USBDEV:-/dev/ttyACM0}"

GPIO="${ANTINODE_TOSLINK_GPIO:-12}"
RATE="${ANTINODE_TOSLINK_RATE:-50000000}"        # 50 MS/s = 8x the 6.144 MHz half-cell rate
PERIOD="${ANTINODE_TOSLINK_PERIOD:-65536}"       # 10.5 ms; 0 corrupt AC-3 frames measured over 20 s
OUT="${ANTINODE_TOSLINK_OUT:-plughw:Loopback2,0,1}"
CHANNELS="${ANTINODE_TOSLINK_CHANNELS:-6}"
# spdif-out's ten-second counter line, which is how the clock loop is diagnosed at all. It costs two
# journald lines per ten seconds -- RAM here, because journald is pinned Storage=volatile, but see
# CLAUDE.md's storage table for why that must not be assumed. Set to 0 to silence it.
VERBOSE="${ANTINODE_TOSLINK_VERBOSE:-1}"
# The ring spdif-out keeps between the TV's clock and the cable's, in ms.
#
# It has to survive the worst gap in its OWN input, and that gap is the AC-3 frame structure rather
# than jitter: spdif-ac3 emits 1536 samples in one lump because that is when the data exists, so the
# reads arrive as five fast ones and a wait, 31.25 times a second. Measured 2026-09-13 on a live
# feed: worst gap 47.3 ms, in which the ring drains 2270 frames -- against a default target of 2064.
# Minimum fill touched 0 and five dropouts were logged in 45 s.
#
# 52 ms is 2496 frames: the worst observed gap plus about 10% margin. It is deliberately LARGER
# than the old default, because latency here is not free to take -- the number is set by a gap that
# has to be absorbed, and shrinking it below that gap buys milliseconds and pays in scratches.
# 52 was sized around a bug, not around the stream. `spdif-decode` was handing its output
# downstream in 2048-frame lumps 42.67 ms apart -- glibc's pipe buffer, because a `setvbuf` call
# meant to pace it passed a NULL buffer and was ignored -- so the ring had to absorb a lump half
# again as large as an AC-3 frame. With that fixed the delivery is one frame per lump (the gap
# histogram's 20-50 ms bucket went from 234 to 312 per ten seconds, which is exactly the frame
# rate, and the worst gap from 47.8 ms to 35.9).
#
# Walked down by measurement afterwards: 40, 34 and 30 all clean over 80-90 s; 26 gave 4 dropouts
# and 22 gave 94 dropouts with 19 unlocks.
#
# 34 was called the last rung with real headroom, and that was half right. The 19 unlocks at 22
# were not starvation -- starvation reports dropouts -- they were spdif-out's runaway threshold,
# then written as a MULTIPLE of the target while the swing under it is set by the 1536-frame AC-3
# delivery quantum and does not shrink with the target. With that fixed (see RUNAWAY in
# spdif-out.c) the walk-down was rerun on the appliance 2026-09-19 under a real programme:
#
#   28 ms -> 0 dropouts, 0 unlocks, 0 recentres, 0 xruns over 150 s; fill 256..2560 of 1344
#   26 ms -> 4 dropouts, 0 unlocks, 0 recentres, 8 xruns over 150 s; fill 0..2304 of 1248
#
# So 26 starves for real and the old reading of it stands -- the threshold was never what capped
# it. What the fix bought is 28 SAFELY: its peak of 2560 sat 128 frames under the old threshold of
# 2 x 1344 = 2688, close enough that ordinary audio would have tripped it. 28 is the floor-adjacent
# rung, with a 256-frame trough; at 26 the trough reaches 0, which is the definition of too far.
#
# Four chain-latency samples at 28: 87.6, 84.4, 80.4, 83.4 -- mean 84.0 against 88.3 at 34. The
# spread is the cable write end quantising to the 4 ms jiffy tick, so only the mean means anything.
#
# 26 REOPENED at CONFIG_HZ=1000 with --period 64. It gave 4 dropouts and a trough of 0 at
# CONFIG_HZ=250/--period 128, and that reading was correct for the configuration it was taken in.
# Re-measured 2026-09-20 under a live AC-3 5.1 programme, 150 s: 0 dropouts, 0 unlocks,
# 0 recentres, 0 xruns, 15 reporting windows, fill trough 128..384.
#
# The margin is THIN and stated as such: a 128-frame trough is 2.7 ms. The worst input gap is
# still 35.4-35.9 ms against a 32 ms frame, and that 4 ms of lateness is the Pico's FIFO, not the
# kernel -- proven by the tick change leaving it untouched. Shortening that flush is what would
# make this rung comfortable rather than merely clean.
#
# 26 -> 24 once the block-at-a-time decoder collapsed the sawtooth (fill spread 2048 -> 1408
# frames, worst input gap 35.9 -> 23.9 ms). 180 s under a real film at 24: 18 reporting windows,
# troughs 384 (x10) and 512 (x8) with no zeros, 0 dropouts, 0 unlocks, 0 recentres, 0 xruns,
# 0 tee frames dropped, 0 violations.
#
# 20 is too far and was measured so: 10 dropouts in 150 s with the trough reaching 0.
TARGET_MS="${ANTINODE_TOSLINK_TARGET_MS:-24}"
# `spdif-out`'s OWN ALSA ring -- the "cable write end" row of the budget.
#
# 16000 was the floor while the kernel ticked at 250 Hz: 12000 asks for a 144-frame period, 3 ms,
# less than one 4 ms tick, and it died with 427 dropouts. With CONFIG_HZ=1000 (linux/rt-kernel-
# build.sh) the tick is 1 ms and that boundary is gone -- 12000 measured clean on the appliance
# 2026-09-20 over 150 s: 0 dropouts, 0 unlocks, 0 recentres, 0 xruns, 0 tee drops, servo 508
# against a target of 512, and 15 reporting windows to prove the counters came from a live process.
#
# 12000 was the floor at --period 128: `spdif-out` enforces four write periods of ALSA ring, so
# 128 needs 512 frames = 10667 us, and below that it refuses to start and says so. That refusal is
# what made 6000 and 4000 look "clean" in a walk that only summed fault counters -- zero faults
# from a program that never started. With --period 64 (below) the floor is 5333 us and 6000 is
# measured clean.
BUFFER_US="${ANTINODE_TOSLINK_BUFFER_US:-6000}"
# `spdif-out`'s ASRC block, and the thing that sets the --buffer-us floor above. The program
# enforces four write periods of ALSA ring, so 128 needs 512 frames (10667 us) and 64 needs 256
# (5333 us). Halving it is the only way the cable write end goes below ~11 ms, and 64 is the
# program's hard minimum.
#
# Measured on the appliance 2026-09-20 at --period 64 --buffer-us 6000, over 150 s under a live
# AC-3 5.1 programme: 0 dropouts, 0 unlocks, 0 recentres, 0 xruns, 15 reporting windows to prove
# the counters came from a live process, and 6 tee frames dropped. The cable write end fell 12.0
# to 6.0 ms and the total 54.0 to 50.7.
#
# The servo also got quieter rather than busier, which was not the expectation: ratio span 298-310
# ppm against 340-358 at --period 128, and 363-1800 before CONFIG_HZ=1000.
PERIOD_OUT="${ANTINODE_TOSLINK_PERIOD:-64}"
PERIOD_ARG=""
[ -n "$PERIOD_OUT" ] && PERIOD_ARG="--period $PERIOD_OUT"
BUFFER_ARG=""
[ -n "$BUFFER_US" ] && BUFFER_ARG="--buffer-us $BUFFER_US"
# Which bitstream decoder to use. Two arms, kept side by side so they can be compared by ear:
#
#   ffmpeg  the `-f spdif` demuxer plus its AC-3 decoder. The default and the safe one: it handles
#           every burst type, not only AC-3.
#   native  `spdif-ac3` -- deframes IEC 61937 here and calls libavcodec in-process. Saves ~19 ms of
#           pure waiting (ffmpeg's demuxer skips the burst padding to the next boundary BEFORE
#           returning a packet, and on a pipe that skip blocks) and removes a pipe hop. Verified
#           against ffmpeg on the same 4 s capture: identical sample count, identical peak, maximum
#           difference 1 LSB, which is float-to-int rounding at -90 dBFS.
#
#           **AC-3 only.** It says so and skips anything else, so a TV sending DTS would go quiet
#           rather than fall back. That is why it is not the default.
DECODER="${ANTINODE_TOSLINK_DECODER:-ffmpeg}"
# A sibling cable carrying exactly what the engine gets, for the live spectrum and the bus meter.
#
# On the classic path the visualisations read `antinode-tee`'s fan-outs, so this is off. It exists
# for the DIRECT path, where there is no tee -- and it is a sibling write inside spdif-out, not a
# hop, so the audio path stays one cable deep and pays nothing for it.
#
# The meter cannot be fed from CamillaDSP's own levels instead: the engine reports only on channels
# its pipeline consumes, so an input the mixer does not route reads exact digital zero however loud
# it is. That is circular for a format follower -- narrowing the mixer erases the evidence needed to
# widen it again -- and it stranded this appliance in 2.1 with a 5.1 film playing.
TAP="${ANTINODE_TOSLINK_TAP:-}"
TAP_ARG=""
[ -n "$TAP" ] && TAP_ARG="--tap $TAP"
VERBOSE_ARG=""
[ "$VERBOSE" != "0" ] && VERBOSE_ARG="--verbose"

log() { printf '%s\n' "$*" >&2; }

# The CPU plan, as ONE declared fact in the install path rather than a `taskset` somebody typed
# into an ssh session -- which is where it was on 2026-09-06 and would have died at the next
# reboot. linux/cpu-plan.conf is explicit about which of its values are measured and which are
# today's behaviour kept until an interleaved A/B says otherwise.
[ -r /etc/antinode/cpu-plan.conf ] && . /etc/antinode/cpu-plan.conf
pin() {   # pin <cpu-list> -> the taskset prefix, or nothing when unset or taskset is absent
    [ -n "${1:-}" ] && command -v taskset >/dev/null && printf 'taskset -c %s' "$1"
}
PIN_CAP="$(pin "${ANTINODE_CPU_CAPTURE:-}")"
PIN_DEC="$(pin "${ANTINODE_CPU_DECODE:-}")"
PIN_FF="$(pin "${ANTINODE_CPU_FFMPEG:-}")"
PIN_OUT="$(pin "${ANTINODE_CPU_SPDIF_OUT:-}")"

NEED="spdif-decode spdif-out ffmpeg"
[ "$FRONTEND" = usb ] && NEED="$NEED spdif-usb-src" || NEED="$NEED spdif-capture"
for t in $NEED; do
    command -v "$t" >/dev/null || { log "missing: $t"; exit 1; }
done

# The two front ends, as shell functions, so the routing loop below is written once. `src` produces
# the S16_LE stereo payload; `dec` applies the format decision and the mute to it.
#
# The MUTE is why the usb path still goes through spdif-decode rather than straight to ffmpeg. A raw
# burst read as linear PCM is full-scale white noise at dialogue volume, and spdif-decode bounds
# that to one sample. Skipping it for the USB path would have been the same chain minus its one
# safety property.
if [ "$FRONTEND" = usb ]; then
    src() { $PIN_CAP spdif-usb-src --device "$USBDEV" --quiet "$@"; }
    dec() { $PIN_DEC spdif-decode --from-s16 "$@"; }
    probe_src() { $PIN_CAP timeout 3 spdif-usb-src --device "$USBDEV" --quiet; }
else
    src() { $PIN_CAP spdif-capture --gpio "$GPIO" --rate "$RATE" --seconds 0 --chunk "$PERIOD" --cyclic; }
    dec() { $PIN_DEC spdif-decode --stream --cell 8 --rate "$RATE" "$@"; }
    probe_src() { $PIN_CAP spdif-capture --gpio "$GPIO" --rate "$RATE" --seconds 2 --chunk 1572864 --cyclic 2>/dev/null; }
fi

# ---- the routing loop -------------------------------------------------------------------------
#
# **The TV chooses its output format from the material** -- stereo PCM for most things, a bitstream
# for surround -- and switches whenever the content does. So the format cannot be decided once at
# startup, and the two payloads need genuinely different pipelines: a bitstream has to go through
# ffmpeg's IEC 61937 demuxer and AC-3 decoder, while linear PCM is already audio the moment
# spdif-decode has it, and handing that to ffmpeg would only add a stage that cannot parse it.
#
# The two failures are not symmetrical, which is why the detection lives inside `spdif-decode`
# rather than out here:
#
#   * **A raw AC-3 burst interpreted as PCM is full-scale white noise** -- the loudest sound this
#     appliance can make, into a corrected room, at a volume the listener set for dialogue. The
#     decoder mutes on the first burst header it sees and exits on the second, so the hazard is
#     bounded by one sample rather than by how quickly this loop notices.
#   * A bitstream path fed PCM just goes quiet, so that direction only has to be prompt.
#
# Both cases exit the decoder, this loop re-probes, and the correct pipeline starts. The gap is a
# second or so -- and the TV itself mutes across a format change, so it lands inside a gap the
# listener already has.
#
# The cable is opened at a CONSTANT six channels either way (`--out-channels 6` on the PCM path puts
# stereo in 0 and 1 and silences the rest). Reopening it with a different width would break whatever
# is reading it mid-stream, which turns a brief gap into a broken consumer.

log "TOSLINK: $FRONTEND front end -> $OUT, period $((PERIOD * 8 * 1000 / (RATE / 1000)))us"

probe() {
    # One short capture, and the decoder says what the payload is. Exit 0 bitstream, 1 PCM,
    # 2 no framing at all -- which is the TV being off, not a format.
    probe_src | dec --probe 2>&1 >/dev/null | grep "^format:" >&2
    return "${PIPESTATUS[1]}"
}

while :; do
    probe; case $? in
        0) FORMAT=bitstream ;;
        1) FORMAT=pcm ;;
        *) log "no S/PDIF framing on GPIO$GPIO -- is the TV outputting, and the cable seated?"
           exit 1 ;;
    esac
    log "TOSLINK: $FORMAT (decoder: $DECODER)"

    # `--stream` is not optional: the decoder's default path reads the WHOLE input into a run-length
    # array before emitting anything, which never terminates on a live capture. The bridge failed
    # exactly that way once, with ffmpeg reporting "could not find codec parameters" because it had
    # been handed nothing at all.
    #
    # `--seconds 0` runs until killed. Each stage exits when the next closes its pipe, so a failure
    # anywhere tears the chain down and this loop re-probes.
    if [ "$FORMAT" = bitstream ] && [ "$DECODER" = native ] && [ "$DEFRAME" = 1 ]; then
        # DEFRAMED ON THE FRONT END. The Pico strips IEC 61937 itself and sends only the compressed
        # bursts, so `spdif-decode` is not in this pipeline at all -- one process and one pipe
        # fewer, and about 58% fewer bytes over USB (measured: an AC-3 capture went to 41.7% of its
        # size). Verified bit-exact against the same capture decoded the old way.
        #
        # BITSTREAM ONLY, and that is why this is inside the bitstream arm rather than around the
        # whole thing: on linear PCM there are no preambles, so the firmware's deframer emits
        # nothing and this path would be silent. The PCM arm below keeps the raw stream.
        src --deframed | $PIN_FF spdif-ac3 --framed --channels "$CHANNELS" $AC3_ARG \
          | $PIN_OUT spdif-out --device "$OUT" --rate 48000 --channels "$CHANNELS" --target-ms "$TARGET_MS" $PERIOD_ARG $BUFFER_ARG $TAP_ARG $VERBOSE_ARG
    elif [ "$FORMAT" = bitstream ] && [ "$DECODER" = native ]; then
        # The A/B arm. `spdif-ac3` deframes IEC 61937 itself and calls libavcodec in-process, so a
        # frame reaches the decoder the moment its last byte arrives instead of after ffmpeg has
        # skipped the burst padding out to the next boundary -- about 19 ms of pure waiting, plus
        # one pipe hop. AC-3 only; see the note by DECODER above.
        src | dec --expect bitstream \
          | $PIN_FF spdif-ac3 --channels "$CHANNELS" $AC3_ARG \
          | $PIN_OUT spdif-out --device "$OUT" --rate 48000 --channels "$CHANNELS" --target-ms "$TARGET_MS" $PERIOD_ARG $BUFFER_ARG $TAP_ARG $VERBOSE_ARG
    elif [ "$FORMAT" = bitstream ]; then
        src | dec --expect bitstream \
          | $PIN_FF ffmpeg -hide_banner -loglevel warning -f spdif -i - \
                   -f s16le -ar 48000 -ac "$CHANNELS" - \
          | $PIN_OUT spdif-out --device "$OUT" --rate 48000 --channels "$CHANNELS" --target-ms "$TARGET_MS" $PERIOD_ARG $BUFFER_ARG $TAP_ARG $VERBOSE_ARG
    else
        # No decoder at all: the subframe payload IS the audio. One process fewer and one buffer
        # fewer on a path whose whole budget is lip-sync.
        src | dec --expect pcm --out-channels "$CHANNELS" \
          | $PIN_OUT spdif-out --device "$OUT" --rate 48000 --channels "$CHANNELS" --target-ms "$TARGET_MS" $PERIOD_ARG $BUFFER_ARG $TAP_ARG $VERBOSE_ARG
    fi

    # A tiny pause so a hard failure cannot become a hot loop; a format change costs this and the
    # probe, not a systemd restart.
    sleep 1
done
