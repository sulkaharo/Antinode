#!/usr/bin/env bash
# Record the TV's optical input as a multichannel WAV, through the whole chain.
#
#     ./toslink-record.sh out.wav 10          # 10 seconds
#     ./toslink-record.sh out.wav 10 --pcm    # the TV is sending stereo PCM, not a bitstream
#
# The chain, and who does which part:
#
#   ORJ-8 -> 74HC14 -> GPIO12        the board (docs/toslink-hardware.md)
#   spdif-capture                    RP1 PIO oversamples the pin, one big DMA transfer
#   spdif-decode                     biphase-mark -> S/PDIF subframes -> S16_LE stereo
#   ffmpeg -f spdif                  IEC 61937 burst framing -> AC-3 -> 6 channels
#
# **Why ffmpeg rather than linking a decoder.** AGENTS.md's tight-glue rule: use components as
# designed, and write custom glue only for a real gap. ffmpeg's spdif demuxer is the same code
# `src/corrector/spdif.py` was transcribed from, it is already installed on this appliance, and it
# brings the things a hand-rolled decoder would get wrong for months -- dialnorm, DRC, channel
# order (FL FR FC LFE SL SR), pause and null bursts, and PCM/bitstream flapping. The gap our own
# code fills is everything ffmpeg cannot see: a GPIO pin and a biphase-mark waveform.
#
# NOT CONTINUOUS, and that is a hard limit rather than an omission. The capture is one DMA
# transfer, because this kernel's rp1-pio has no cyclic mode -- it landed upstream 2026-09-03 and
# is in no release. So this records a bounded window; it cannot yet feed the bus for playback.
# See docs/toslink-hardware.md, "What is not settled".
set -euo pipefail

OUT="${1:-toslink.wav}"
SECS="${2:-5}"
MODE="${3:-}"
GPIO="${ANTINODE_TOSLINK_GPIO:-12}"
RATE="${ANTINODE_TOSLINK_RATE:-50000000}"          # 50 MS/s = 8x the 6.144 MHz half-cell rate

CAP="$(command -v spdif-capture || echo /usr/local/bin/spdif-capture)"
DEC="$(command -v spdif-decode || echo /usr/local/bin/spdif-decode)"
for t in "$CAP" "$DEC" ffmpeg; do
    command -v "$t" >/dev/null || [ -x "$t" ] || { echo "missing: $t" >&2; exit 1; }
done

TMP="$(mktemp -d /dev/shm/toslink.XXXXXX)"         # RAM: the root filesystem is an SD card
trap 'rm -rf "$TMP"' EXIT

# One transfer, then written out. Chunking with a write between costs samples at every descriptor
# boundary -- measured at 1.0%, which corrupts nearly every AC-3 frame, since one frame spans 3072
# subframes and parity cannot see a subframe that never arrived.
echo "capturing ${SECS}s from GPIO${GPIO}..." >&2
"$CAP" --gpio "$GPIO" --rate "$RATE" --seconds "$SECS" --chunk 1572864 \
       > "$TMP/raw.bin" 2> "$TMP/cap.err" || { cat "$TMP/cap.err" >&2; exit 1; }
grep -E "captured|LOST" "$TMP/cap.err" >&2 || true

echo "decoding biphase-mark..." >&2
"$DEC" --deglitch 0 --cell 8 --rate "$RATE" < "$TMP/raw.bin" > "$TMP/spdif.pcm" 2> "$TMP/dec.err"
grep -E "^subframes|^parity|frame rate" "$TMP/dec.err" >&2 || true

if [ "$MODE" = "--pcm" ]; then
    # The TV is sending linear stereo. The subframe payload IS the audio; nothing to demux.
    echo "wrapping stereo PCM..." >&2
    ffmpeg -hide_banner -loglevel error -y \
           -f s16le -ar 48000 -ac 2 -i "$TMP/spdif.pcm" -c:a pcm_s16le "$OUT"
else
    # The TV is sending a bitstream. ffmpeg demuxes IEC 61937 and decodes it.
    echo "demuxing IEC 61937 and decoding..." >&2
    ffmpeg -hide_banner -loglevel error -y \
           -f spdif -i "$TMP/spdif.pcm" -c:a pcm_s24le "$OUT" 2> "$TMP/ff.err" || {
        echo "ffmpeg could not decode the stream. If the TV is set to PCM rather than" >&2
        echo "Bitstream/Dolby, re-run with --pcm as the third argument." >&2
        cat "$TMP/ff.err" >&2
        exit 1
    }
fi

ffprobe -hide_banner -loglevel error -show_entries \
        stream=codec_name,sample_rate,channels,channel_layout,duration \
        -of default=noprint_wrappers=1 "$OUT" >&2
echo "wrote $OUT" >&2
