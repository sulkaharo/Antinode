#!/usr/bin/env bash
# Rebuild antinode-tee from the deployed source, but ONLY when the source actually changed.
# Runs ON THE PI; `pi-deploy.sh` invokes it after the rsync.
#
# Why this exists: `pi-deploy.sh` used to rsync the tree and restart the Python service, and
# nothing else. `linux/antinode-tee.c` is C -- deploying it copied the SOURCE and left the
# appliance running whatever `airplay-setup.sh` had last compiled, possibly weeks earlier. So a
# tee change looked deployed, tested as unchanged, and the repo and the appliance disagreed with
# nobody able to tell which state the machine was in. That is the "a fix that does not survive"
# class in CLAUDE.md, one level down: it did not even survive the deploy.
#
# Two things it is careful about:
#
#   * **It restarts the tee only when the C changed.** A tee restart is a gap in the audio, so
#     doing it on every deploy would put a click in the user's music every time a docstring moved.
#     The source hash is recorded next to the binary and compared, so a no-op deploy is silent.
#   * **It writes the new binary with `mv`, not `cp`.** Overwriting a running executable is
#     ETXTBSY ("Text file busy") -- and `systemctl stop` returning is not the process being gone,
#     so stop-then-cp races and fails intermittently. `mv` is a rename: it unlinks the old inode,
#     the running process keeps it, and the next start picks up the new one. No stop needed.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
BIN="$HOME/.corrector/bin"
SRC="$HERE/antinode-tee.c"
OUT="$BIN/antinode-tee"
STAMP="$BIN/antinode-tee.src.sha"

mkdir -p "$BIN"

want="$(sha256sum "$SRC" | cut -d' ' -f1)"
have=""
[ -f "$STAMP" ] && have="$(cat "$STAMP")"

if [ -x "$OUT" ] && [ "$want" = "$have" ]; then
    echo "   antinode-tee is current (no rebuild, no audio gap)"
    exit 0
fi

echo "   antinode-tee.c changed: rebuilding"
gcc -O2 -o "$OUT.new" "$SRC" -lasound -lpthread
mv -f "$OUT.new" "$OUT"
printf '%s' "$want" > "$STAMP"

sudo systemctl restart antinode-tee
sleep 2
if systemctl is-active --quiet antinode-tee; then
    echo "   antinode-tee rebuilt and restarted"
else
    echo "   antinode-tee FAILED to start:"
    journalctl -u antinode-tee -n 20 --no-pager
    exit 1
fi
