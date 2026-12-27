#!/usr/bin/env bash
# Push the working tree to the Pi and restart its service. Run ON YOUR MAC/dev machine:
#
#     ./linux/pi-deploy.sh [host]
#
# This is the rapid-iteration loop: edit here, run this, the Pi is running your changes a
# couple of seconds later. It rsyncs the source (not .git, not the venv), re-syncs Python
# deps only when pyproject changed, restarts antinode-remote, and tails a few log lines so a
# failure is visible immediately.
#
# Prerequisites, once:
#   * the Pi provisioned with ./linux/pi-setup.sh
#   * key-based SSH so this does not prompt for a password every run:
#       ssh-copy-id pi@antinode.local
#
# Override the defaults with env vars or the argument:
#   host:  first argument, else $ANTINODE_PI_HOST, else antinode.local
#   user:  $ANTINODE_PI_USER (default pi)
#   dir:   $ANTINODE_PI_DIR  (default /home/<user>/corrector)
set -euo pipefail

cd "$(dirname "$0")/.."

HOST="${1:-${ANTINODE_PI_HOST:-antinode.local}}"
PI_USER="${ANTINODE_PI_USER:-pi}"
PI_DIR="${ANTINODE_PI_DIR:-/home/$PI_USER/corrector}"
TARGET="$PI_USER@$HOST"

echo "==> deploying to $TARGET:$PI_DIR"

# Keep the PREVIOUS tree, hardlinked, before --delete removes anything.
#
# `rsync --delete` in place, with no .git on the Pi and no copy kept, meant recovery from a bad
# deploy required the Mac -- and the Mac is exactly what is not to hand when the stereo stops
# working. `cp -al` is a hardlink farm: near-instant, and it costs disk only for the files the
# next rsync actually replaces, which matters on an SD card (docs/agent-todo.md G5).
ssh "$TARGET" "rm -rf '$PI_DIR.prev'; [ -d '$PI_DIR' ] && cp -al '$PI_DIR' '$PI_DIR.prev' || true"

# --delete so a file removed here is removed there; the excludes keep the Pi's environment,
# its git history and the developer machine's build junk out of the transfer. `filters/` is
# the Pi's own live config and captures -- never overwrite those from here.
rsync -az --delete \
    --exclude '.git' \
    --exclude '.venv' \
    --exclude '__pycache__' --exclude '*.pyc' --exclude '.pytest_cache' \
    --exclude 'dist' --exclude 'build' \
    --exclude 'filters' \
    --exclude '*.egg-info' \
    ./ "$TARGET:$PI_DIR/"

# Everything that happens ON the Pi is in linux/pi-apply.sh, which the rsync above just delivered.
# It is a FILE rather than an inline block on purpose: this used to be a double-quoted ssh argument
# wrapping a single-quoted `bash -lc`, and two separate deploys were silently truncated by a stray
# quote inside it -- both of which still printed "done". One was truncated by a quote in the
# comment warning about quotes.
if ! ssh "$TARGET" "cd '$PI_DIR' && bash linux/pi-apply.sh"; then
    echo "==> deploy FAILED. The previous tree is at $PI_DIR.prev on the Pi:"
    echo "      ssh $TARGET \"rm -rf '$PI_DIR' && mv '$PI_DIR.prev' '$PI_DIR' && bash '$PI_DIR/linux/pi-apply.sh'\""
    exit 1
fi

echo "==> done. Follow logs with:  ssh $TARGET journalctl -u antinode-remote -f"
