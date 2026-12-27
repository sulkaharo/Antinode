#!/usr/bin/env python3
"""Stop hook: do not end the turn while docs/agent-todo.md still has unticked boxes.

The todo is written as an assignment with a defined end ("How to work this list"), and the reason
it needs enforcing rather than merely stating is the reason the list exists at all: this project's
work happens in sessions days apart with no memory of each other, and every previous attempt to
carry a work list across them was carried by intention alone. Six user reports of the same
state-ownership bug, across three sessions, is what intention alone achieves here.

So this reads the list and blocks the stop while work remains, naming the next box.

THREE SAFETY VALVES, because a Stop hook that always blocks is a session that can never end, and
that is a worse failure than an unfinished list:

1. `.claude/todo-hold` -- if that file exists, the hook does nothing. This is the escape hatch for
   a conversational turn, a question, or a deliberate pause. `touch .claude/todo-hold` to stop the
   nagging; delete it to resume.
2. A consecutive-block cap. After MAX_BLOCKS blocks in one session the hook stops blocking and
   only prints a reminder. A model that cannot make progress must not be pinned in a loop by a
   shell script -- if it is stuck, a human needs to see the turn end and say why.
3. Anything unexpected -- no todo file, a parse failure, an unreadable counter -- exits 0 and
   blocks nothing. An instrument must not become the fault (CLAUDE.md), and that goes double for
   one wired into the stop path.

Counter state lives in the system temp directory keyed by session id, never in the repo: it is
per-session scratch, and a repo file would be committed by accident and then confuse the next
session.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

#: Retired to advisory on 2026-09-07 (docs/agent-workflow-plan.md P2). The reasoning is the
#: reasoning this file already gives for its own valves, applied to itself: a gate must block on a
#: condition the agent can always discharge, and "every box in a 3001-line list is ticked" is not
#: one. So it was held open instead -- `.claude/todo-hold` has suppressed it since 2026-09-05,
#: which means it has been protecting nothing for two days rather than blocking wrongly for two
#: days. Blocking moved to the two conditions that ARE dischargeable in one command: the change
#: contract (`change-contract.py`, before the edit) and the owed chain proof (`claim-check.py`).
#: The reminder stays, because the list is still the memory between sessions.
BLOCKING = False
MAX_BLOCKS = 8

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TODO = os.path.join(ROOT, "docs", "agent-todo.md")
HOLD = os.path.join(ROOT, ".claude", "todo-hold")


def _counter_path(session_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:64] or "nosession"
    return os.path.join(tempfile.gettempdir(), f"antinode-todo-guard-{safe}")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    session_id = str(payload.get("session_id", ""))

    if os.path.exists(HOLD):
        return 0

    try:
        with open(TODO, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return 0                                  # no list, nothing to enforce

    open_boxes = [ln.strip()[6:].strip() for ln in lines if ln.strip().startswith("- [ ]")]
    done = sum(1 for ln in lines if ln.strip().startswith("- [x]"))
    if not open_boxes:
        print(json.dumps({"systemMessage":
                          f"docs/agent-todo.md: all {done} boxes ticked."}))
        return 0

    path = _counter_path(session_id)
    try:
        with open(path, encoding="utf-8") as fh:
            blocked = int(fh.read().strip() or 0)
    except (OSError, ValueError):
        blocked = 0

    total = done + len(open_boxes)
    if not BLOCKING:
        nxt = open_boxes[0]
        print(json.dumps({"systemMessage":
                          f"docs/agent-todo.md: {len(open_boxes)} of {total} boxes open. "
                          f"Next: {nxt[:120]}"}))
        return 0
    if blocked >= MAX_BLOCKS:
        # Stop nagging, but say so, so the turn ending is a decision and not an oversight.
        print(json.dumps({"systemMessage":
                          f"docs/agent-todo.md: {len(open_boxes)} of {total} boxes still open. "
                          f"Not blocking again this session (hit the {MAX_BLOCKS}-block cap)."}))
        return 0

    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(blocked + 1))
    except OSError:
        pass

    nxt = open_boxes[0]
    if len(nxt) > 160:
        nxt = nxt[:157] + "..."
    print(json.dumps({
        "decision": "block",
        "reason": (
            f"docs/agent-todo.md has {len(open_boxes)} of {total} boxes still unticked, and its "
            f"own rules say to work it to completion rather than an item at a time.\n\n"
            f"Next unticked box: {nxt}\n\n"
            "Continue with it: take the first unticked box whose prerequisites are met, do it, "
            "verify it (a test is not done until it has been watched to fail on the broken code), "
            "tick it, update the item with what you learned, and commit. Stop only if the user "
            "says so, if the item needs a decision only they can make, or if it would interrupt "
            "playback without their agreement -- and if you are stopping for one of those, say "
            "which, then create .claude/todo-hold so this hook does not ask again."),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
