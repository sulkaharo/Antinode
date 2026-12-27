#!/usr/bin/env python3
"""PreToolUse: no edit to the audio path or to persisted state before the contract is written.

**The measurement this exists for.** Over this project's whole agent history -- 11 sessions,
10,700 tool calls -- there were **zero** uses of plan mode and zero of any todo tool. Of 90
bug-shaped user turns that were followed by work, **26 (28%) got an `Edit` as the very first
action**: no `/agent/` call, no ssh, no test run beforehand. The median number of measurements
before the first edit was 2, on an appliance where one `/agent/engine` call usually settles the
question. Nine complaint classes then recurred for six weeks each.

AGENTS.md has asked for "Understand before changing" the whole time. It asks for it as a state of
mind, which produces no artifact, so nothing could check it and nothing carried between sessions.
This is that rule with an artifact attached.

**Why a PreToolUse hook and not another paragraph.** Every gate in this repo before now fired
AFTER the change was written: two Stop hooks and one advisory PostToolUse. A rule that arrives
after the edit cannot change the edit.

FOUR SAFETY VALVES, because a gate on the wrong condition gets held open and then protects nothing
-- which is the state `.claude/todo-hold` has kept `todo-guard` in since 2026-09-05:

1. It fires ONCE per session per area. The contract is written once; the twenty edits that
   implement it are not each interrogated.
2. `tests/` and `docs/` are never gated. The contract asks for the guard test to be written FIRST
   and watched to fail, so gating tests would deadlock the workflow it is trying to cause. Same
   for writing the contract itself.
3. `.claude/contract-hold` exists -> the hook does nothing. For a one-line fix on a live appliance
   at the wrong hour, which is a real situation here and will otherwise be worked around.
4. Anything unexpected -- unreadable payload, missing directory, an odd tool shape -- exits 0 and
   blocks nothing. An instrument must not become the fault (CLAUDE.md), and that goes double for
   one wired into the edit path.

Session state lives in the system temp directory, never in the repo: a repo file would be
committed by accident and then confuse the next session.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOLD = os.path.join(ROOT, ".claude", "contract-hold")
CONTRACTS = os.path.join("docs", "changes")

#: Areas that gate, and the contract sections each one adds to the core. The keys are matched
#: against the repo-relative path. Ordered most specific first.
#:
#: These are not "important files" -- they are the files whose edits produced the nine recurring
#: complaint classes in docs/agent-workflow-plan.md. An edit to `psychoacoustics.py` cannot make a
#: speaker play uncorrected; an edit to `layouts.py` has.
AREAS: list[tuple[str, str, str]] = [
    (r"^linux/.*\.c$", "AUDIO PATH",
     "6 BUFFERS (chain-latency diff; every write block <= 1/4 of the buffer it writes into) - "
     "7 CLOCK DOMAINS (one rate-adapting element per independent pair) - "
     "8 RT DELTA (syscall/fs/log/alloc/lock added to a sample-carrying thread?) - "
     "9 FAIL-SILENT (exception, or just wrong audio? name the counter that says so)"),
    (r"^src/corrector/(tee|feeder|arbiter|plan|camilla|export|spdif)\w*\.py$", "AUDIO PATH",
     "6 BUFFERS - 7 CLOCK DOMAINS - 8 RT DELTA - 9 FAIL-SILENT (name the counter). "
     "Read docs/realtime-audio-traps.md first."),
    (r"^src/corrector/(runtime|playback|remote|hardware|layouts|devices)\w*\.py$",
     "PERSISTED STATE / ROUTING",
     "10 OWNER SORT (appliance fact / desktop preference / design artefact -- a field that is two "
     "of these IS the bug) - 11 PERSISTS (survives a reboot, and which installer line) - "
     "12 UNITS (logical vs hardware channel; card name vs index; frames/ms/ppm; absolute dBFS vs "
     "dB relative to what is being sent)"),
    (r"^src/corrector/gui_data\.py$", "PERSISTED STATE",
     "10 OWNER SORT - 12 UNITS. `_save_settings` lives here and still writes six appliance facts "
     "into the desktop's settings.json; see tests/test_state_ownership.py."),
    (r"^linux/.*\.(service|sh|conf)$", "INSTALL PATH",
     "11 PERSISTS -- a fix that only reaches the running machine is not a fix. NEVER cp a repo "
     "unit template over a live unit."),
]

#: Never gated. Writing the contract, writing the guard test that must fail first, and writing
#: down what was learned all have to stay free.
EXEMPT = (CONTRACTS, "tests/", "docs/", ".claude/", "README", "AGENTS.md", "CLAUDE.md")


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


def _save(path: str, state: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    except OSError:
        pass


def _relpath(path: str) -> str:
    try:
        rel = os.path.relpath(os.path.abspath(path), ROOT)
    except ValueError:
        return ""
    return "" if rel.startswith("..") else rel.replace(os.sep, "/")


def _area(rel: str) -> tuple[str, str] | None:
    for pattern, name, sections in AREAS:
        if re.match(pattern, rel):
            return name, sections
    return None


def _deny(reason: str) -> int:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason}}))
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if payload.get("tool_name") not in ("Edit", "Write", "NotebookEdit"):
        return 0

    rel = _relpath(str((payload.get("tool_input") or {}).get("file_path") or ""))
    if not rel or rel.startswith(EXEMPT):
        # Writing the contract itself counts as writing it. Record that and get out of the way.
        if rel.startswith(CONTRACTS):
            state_path = _state_path(str(payload.get("session_id", "")))
            state = _load(state_path)
            state["contract"] = rel
            _save(state_path, state)
        return 0

    area = _area(rel)
    if area is None:
        return 0
    name, sections = area

    state_path = _state_path(str(payload.get("session_id", "")))
    state = _load(state_path)
    # Record the area whether or not this call blocks. `deploy-gate.py` reads it to decide
    # whether a deploy needs a chain proof, so that "which areas has this session touched" has
    # ONE owner rather than two hooks each guessing from paths.
    state.setdefault("areas", {})[name] = True
    _save(state_path, state)
    # The hold suppresses the CONTRACT, not the record. `deploy-gate.py` and `claim-check.py` both
    # ask "what did this session touch", and a hold placed for a one-line appliance fix must not
    # also blind the chain proof and the claim check -- those are the two gates that catch the
    # fix being wrong.
    if os.path.exists(HOLD):
        return 0
    if state.get("contract"):
        return 0                                  # written this session; stay out of the way
    if state.get("blocked", {}).get(name):
        return 0                                  # asked once for this area already; do not nag

    state.setdefault("blocked", {})[name] = True
    _save(state_path, state)

    return _deny(
        f"`{rel}` is in the {name} area, and no change contract has been written this session.\n\n"
        "This is the one gate in this repo that fires BEFORE the edit, because measured over the "
        "whole agent history, 28% of bug reports here got an Edit as the very first action -- no "
        "measurement, no test -- and nine complaint classes then recurred for six weeks each.\n\n"
        f"Run `/change <slug>`, or write docs/changes/<date>-<slug>.md yourself with:\n\n"
        "  CORE: 1 GOAL (a checkable property, not a list of fields) - 2 INTERPRETATION + "
        "ASSUMPTIONS - 3 MEASURED (instrument output PASTED, not described) - 4 ONE OWNER - "
        "5 GUARD (named; watched to fail)\n"
        f"  {name}: {sections}\n"
        "  CLOSING: 13 OUTSIDE OBSERVATION (what the user will hear; a test count is not "
        "evidence about a room)\n\n"
        "Then make this edit again -- the gate asks once per session. If this is a one-line fix "
        "on a live appliance and the contract is genuinely the wrong tool, say so out loud and "
        "`touch .claude/contract-hold`.")


if __name__ == "__main__":
    raise SystemExit(main())
