#!/usr/bin/env bash
# Switch the TOSLINK bitstream decoder arm, so the two can be compared by ear and by counters.
#
#     ./scripts/toslink-decoder.sh [host] ffmpeg|native|show
#
#   ffmpeg  ffmpeg's `-f spdif` demuxer + AC-3 decoder. The default and the safe arm: it decodes
#           every burst type.
#   native  `spdif-ac3` -- IEC 61937 deframed here, libavcodec called in-process. About 19 ms less
#           latency, because ffmpeg's demuxer skips the burst padding to the next boundary BEFORE
#           returning a packet and on a pipe that skip blocks. AC-3 ONLY: a TV switching to DTS
#           would go quiet on this arm rather than fall back.
#
# Written as a drop-in, never by editing the installed unit -- that unit carries machine-specific
# substitutions, and copying a template over it took playback down once already.
set -euo pipefail
HOST="${1:-antinode.local}"
ARM="${2:-show}"
D=/etc/systemd/system/antinode-spdif.service.d/decoder.conf

case "$ARM" in
  show)
    ssh "$HOST" "cat $D 2>/dev/null || echo '  (no override -- the unit default, ffmpeg)'"
    ssh "$HOST" "journalctl -u antinode-spdif -b --no-pager -o cat | grep -E '^TOSLINK: (pcm|bitstream)' | tail -3"
    ;;
  ffmpeg|native)
    ssh "$HOST" "sudo install -d ${D%/*} && printf '# Written by scripts/toslink-decoder.sh. Two arms kept side by side on purpose.\n[Service]\nEnvironment=ANTINODE_TOSLINK_DECODER=%s\n' '$ARM' | sudo tee $D >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart antinode-spdif"
    echo "  arm: $ARM -- give it ~20 s, then ./scripts/chain-latency.sh $HOST"
    ;;
  *) echo "usage: $0 [host] ffmpeg|native|show" >&2; exit 2 ;;
esac
