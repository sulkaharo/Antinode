#!/usr/bin/env bash
# Switch the optical front end to Pico-side deframing, and prove it did something.
#
#     ./scripts/try-deframe.sh [host] [on|off|status]
#
# Everything this enables was verified offline against a real capture of the TV's bitstream --
# bit-exact audio, 41.7% of the wire bytes -- so what is left to find out here is what only the
# appliance can answer: whether the firmware keeps up, and whether it sounds right.
#
# The firmware has to be flashed once for this to do anything. Since 2026-09-15 that needs no
# physical access: press 'b' on the CDC port and the board reboots into BOOTSEL, then `picotool
# load` works over the same cable. Before that build, it needed the button held while replugging,
# which meant a trip to wherever the appliance lives.
set -uo pipefail
HOST="${1:-antinode.local}"
ACTION="${2:-on}"

ssh_() { ssh "$HOST" "$@"; }

case "$ACTION" in
status) ;;
on|off)
    want=$([ "$ACTION" = on ] && echo 1 || echo 0)
    # A drop-in rather than an edit of the unit: the installed copy carries machine-specific
    # substitutions the repo template does not have, and overwriting it has taken playback down
    # before (CLAUDE.md, "A fix that does not survive a reboot is not a fix").
    ssh_ "sudo mkdir -p /etc/systemd/system/antinode-spdif.service.d && \
          printf '[Service]\nEnvironment=ANTINODE_TOSLINK_DEFRAME=%s\n' '$want' \
            | sudo tee /etc/systemd/system/antinode-spdif.service.d/deframe.conf >/dev/null && \
          sudo systemctl daemon-reload && sudo systemctl restart antinode-spdif"
    echo "== deframing $ACTION; waiting for the chain to settle =="
    sleep 12
    ;;
*) echo "usage: $0 [host] [on|off|status]" >&2; exit 2 ;;
esac

echo "== what the bridge is actually running =="
ssh_ "ps -eo args | grep -E 'spdif-(usb-src|decode|ac3|out)' | grep -v grep | sed 's/^/  /'"

echo
echo "== is spdif-decode still in the chain? =="
if ssh_ "pgrep -x spdif-decode >/dev/null"; then
    echo "  YES -- either deframing is off, or the TV is sending PCM (which has no preambles"
    echo "  and correctly keeps the raw path)."
else
    echo "  no -- one process fewer on the optical path"
fi

echo
echo "== the front end's own counters over 20 s =="
# The bridge's report is the instrument: a burst count with no byte count cannot tell a healthy
# stream from one emitting headers whose payload never arrives.
C="$(ssh_ 'journalctl -n0 --show-cursor -o cat | sed -n "s/^-- cursor: //p"')"
sleep 20
ssh_ "journalctl -u antinode-spdif --after-cursor='$C' --no-pager -o cat" \
  | grep -iE "spdif-ac3|spdif-out: locked|framed|resync" | tail -6 | sed 's/^/  /'

echo
echo "== health, same window =="
ssh_ "journalctl -u antinode-spdif --after-cursor='$C' --no-pager -o cat" \
  | grep -ciE "dropout|unlock|parity|error" | sed 's/^/  fault lines: /'
echo
echo "Next: ./scripts/chain-latency.sh $HOST  (and listen -- nothing here counts until it is heard)"
