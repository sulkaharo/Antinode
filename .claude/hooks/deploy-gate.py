#!/usr/bin/env python3
"""PreToolUse: a deploy that changed the audio path needs a chain proof before it, and owes one after.

**The measurement.** 249 `pi-deploy.sh` runs across this project's agent history against 104
`prove-chain` runs -- deploys outran their proof by 2.4x. `.claude/commands/prove-chain.md` says to
run it *before* touching the audio path and *again after*, and says why it had to become a command:
"AGENTS.md section 4 asks for exactly this and, as a paragraph, it got done differently every time
or not at all."

A paragraph became a command and was still skipped. This is the command with a gate on it.

**What it gates, and what it deliberately does not.** Only a deploy from a session that has edited
the audio path or the routing/persisted-state area -- `change-contract.py` records that, so the
question "which areas has this session touched" has one owner instead of two hooks guessing from
paths. A docs or GUI-only deploy is not interrogated. A gate that fires on everything is a gate
that gets held open, which is what `.claude/todo-hold` has done to `todo-guard` since 2026-09-05.

**The after-proof is the point.** `prove-chain` before a change tells you nothing on its own; the
diff is the evidence. So an allowed deploy writes a marker, and `claim-check.py` blocks the turn
ending while it is outstanding -- a condition that is always dischargeable in one command, which is
what makes it safe to block on.

Valves, as everywhere here: `.claude/deploy-hold` disables it, and anything unexpected exits 0 and
blocks nothing. An instrument must not become the fault.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOLD = os.path.join(ROOT, ".claude", "deploy-hold")

#: Where `.claude/commands/prove-chain.md` puts its captures. One owner for the path.
CHAIN_DIR = os.path.join(tempfile.gettempdir(), "antinode-chain")
BEFORE = os.path.join(CHAIN_DIR, "before.txt")

#: How old a "before" capture may be and still describe the system you are about to change.
#: 30 minutes is long enough for a real diagnose-and-fix loop and short enough that it cannot be
#: last session's file. The appliance is live; its state moves.
MAX_AGE_S = 30 * 60

#: Areas whose edits make a deploy an audio-path deploy. Must match `change-contract.py`'s names.
GATED_AREAS = ("AUDIO PATH", "PERSISTED STATE / ROUTING", "PERSISTED STATE", "INSTALL PATH")

DEPLOY = re.compile(r"pi-deploy\.sh")


def _state_path(session_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:64] or "nosession"
    return os.path.join(tempfile.gettempdir(), f"antinode-contract-{safe}.json")


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    cmd = str((payload.get("tool_input") or {}).get("command") or "")
    if not DEPLOY.search(cmd):
        return 0
    if os.path.exists(HOLD):
        return 0

    state_path = _state_path(str(payload.get("session_id", "")))
    state = _load(state_path)
    touched = [a for a in state.get("areas", {}) if a in GATED_AREAS]
    if not touched:
        return 0                                  # nothing signal-path shaped changed here

    try:
        age = time.time() - os.path.getmtime(BEFORE)
    except OSError:
        age = None

    if age is None or age > MAX_AGE_S:
        stale = "is missing" if age is None else f"is {int(age // 60)} minutes old"
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"This session edited {', '.join(sorted(touched))}, and the chain proof "
                f"({BEFORE}) {stale}.\n\n"
                "Measured across this project's history: 249 deploys against 104 prove-chain "
                "runs. Every regression in the bad session was a LOCALLY CORRECT change -- the "
                "code was right and the chain was broken -- which is why the evidence has to be a "
                "before/after diff rather than a reading.\n\n"
                "Capture the 'before' first:\n\n"
                f"  mkdir -p {CHAIN_DIR} && ./scripts/prove-chain.py antinode.local | tee {BEFORE} "
                f"&& curl -s --max-time 15 "
                f"\"http://antinode.local:8080/agent/snapshot\" > {CHAIN_DIR}/before.json\n\n"
                "Then deploy, then run the 'After' block in `/prove-chain` and diff. A `----` "
                "verdict is 'could not be decided', usually because nothing is playing -- it is "
                "not a pass, so if the output checks were skipped both times the run has told you "
                "nothing and you should ask the user to play something.\n\n"
                "If this deploy genuinely cannot touch the signal path, say why out loud and "
                "`touch .claude/deploy-hold`.")}}))
        return 0

    # Fresh enough. Let it through, and record that the after-proof is owed.
    try:
        os.makedirs(CHAIN_DIR, exist_ok=True)
        with open(os.path.join(CHAIN_DIR, "after-owed"), "w", encoding="utf-8") as fh:
            fh.write(str(payload.get("session_id", "")))
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
