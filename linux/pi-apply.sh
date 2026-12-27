#!/usr/bin/env bash
# Apply a freshly-rsynced tree on the Pi: dependencies, the tee, the service, and a real check
# that the appliance came back. Runs ON THE PI; `pi-deploy.sh` invokes it after the transfer.
#
# **This file exists mostly to not be a quoted string.** It used to be the body of a
# double-quoted ssh argument wrapping a single-quoted `bash -lc`, where a backtick is command
# substitution on the LOCAL machine and an apostrophe closes the block. Two separate deploys were
# silently truncated by that -- both printed "done" without restarting anything, and one of the
# two was truncated by a quote inside a comment WARNING about quotes. A third character, an
# unescaped `"`, was still sitting in that comment when this was written. Logic belongs in a file
# bash parses once (docs/agent-todo.md G5).
set -euo pipefail

cd "$(dirname "$0")/.."

# `uv` lives in ~/.local/bin, which is on PATH only for a LOGIN shell. The block this replaced was
# `ssh "$TARGET" "bash -lc '...'"`, and the `-l` was doing that quietly -- so the first run of this
# script failed with `uv: command not found`. Two lessons, both kept:
#
#   * a nested quoted block hides a DEPENDENCY as well as a quoting hazard. Moving the logic to a
#     file made the dependency visible, which is the point of moving it;
#   * resolving PATH here rather than relying on how the script is invoked means it works from a
#     login shell, a non-login ssh, cron, or a systemd unit. Depending on the caller's shell is
#     the same class of assumption as depending on the caller's working directory.
#
# It failed SAFELY, which is the whole of G5: it stopped before restarting anything, said exactly
# why, and printed the rollback command. The appliance never moved.
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
    echo "   uv is not on PATH (looked in ~/.local/bin, ~/.cargo/bin, /usr/local/bin)"
    exit 1
fi

# --- dependencies -------------------------------------------------------------------------------
# NOT `|| true`. That swallowed the one failure that matters: a dependency that did not install
# means the service fails to start, and the deploy would go on to report success and then show a
# restart loop as "running". If uv cannot sync, stop here and say so.
#
# --extra ha: the Home Assistant bridge is optional, and a Pi that has it installed but no broker
# to talk to simply reports so. Cheap to carry; the alternative is the feature silently not
# existing on the one machine it is for.
if ! uv sync --extra hw --extra ha >/tmp/antinode-uvsync.log 2>&1; then
    echo "   uv sync FAILED -- not restarting anything:"
    tail -20 /tmp/antinode-uvsync.log
    exit 1
fi

# --- the tee ------------------------------------------------------------------------------------
bash linux/tee-rebuild.sh

# --- the service --------------------------------------------------------------------------------
sudo systemctl restart antinode-remote

# --- and check it actually came back ------------------------------------------------------------
# `systemctl is-active` after 1.5 s was the only verification, and it PASSES DURING A RESTART LOOP:
# systemd reports `activating`/`active` for a unit that is about to die again, so a deploy that
# broke the appliance reported success. Ask the service itself, through the endpoint that answers
# from inside it -- an out-of-process client builds its own PlaybackService with no engine attached
# and reads None for everything, which is why /agent/engine exists.
#
# Retried rather than sampled once: the engine takes a few seconds to spawn and lock its servo, and
# a single early sample would fail a healthy deploy.
for i in $(seq 1 20); do
    sleep 1
    out=$(curl -s --max-time 3 http://localhost:8080/agent/engine 2>/dev/null || true)
    [ -n "$out" ] || continue
    verdict=$(printf '%s' "$out" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(1)
run = d.get("primary_running") or ""
eng = d.get("engines") or {}
# A servo that is present, numeric and NOT EMPTY. A config can be perfect while the engine
# drains: on 2026-08-30 a rebooted appliance passed every check there is while losing 5% of
# its stream, and the only thing that showed it was this block. See AGENTS.md and CLAUDE.md.
#
# `level > 0` specifically, and it is not pedantry -- the first run of this check reported
# "running -- corrected; level=0 target=2048" as a success, which is a STARVING engine
# described as healthy. It had simply been asked too early (it read 2076 a moment later), so
# the caller retries; but an engine that never fills would otherwise have passed.
servos, filled = [], False
for name, e in eng.items():
    s = (e or {}).get("servo") or {}
    lvl, tgt = s.get("level"), s.get("target")
    if isinstance(lvl, (int, float)) and isinstance(tgt, (int, float)):
        servos.append(f"{name} level={lvl} target={tgt}")
        if lvl > 0:
            filled = True
if not run:
    sys.exit(1)
if servos and not filled:
    sys.exit(1)          # started but empty: ask again rather than call it healthy
print(f"{run}; " + ("; ".join(servos) if servos else "no servo reported"))
' 2>/dev/null) || continue
    if [ -n "$verdict" ]; then
        echo "   antinode-remote is running -- $verdict"
        exit 0
    fi
done

echo "   antinode-remote did NOT come back healthy (no engine answer in 20 s):"
systemctl is-active antinode-remote || true
journalctl -u antinode-remote -n 20 --no-pager
exit 1
