#!/usr/bin/env python3
"""Stop: a test count is not evidence about a room, and an owed chain proof is not optional.

**The measurement.** 40 turns in this project's history match "the assistant claims a fix"
immediately followed by "the user says it is still broken". Reading them, the closing messages
share a shape: the evidence offered is a TEST COUNT.

    "770 tests green, 35 commits."
    "1319 tests, all committed and deployed."
    "**26 commits, 763 tests green, all deployed.**"

Each of those preceded a user turn reporting the same fault. CLAUDE.md's rule 7 already says
"audio changes need ears" and AGENTS.md already asks for observed / inferred / unknown to be
distinguished. Both are paragraphs in 74 KB of prose, and the substitution kept happening -- the
suite is being offered as proof of something it cannot hear.

**Two jobs, and only the first one blocks hard.**

1. An owed after-proof from `deploy-gate.py`. Always dischargeable in one command, which is what
   makes it safe to block on: run the After block of `/prove-chain` and diff.
2. A closing claim that pairs a fix with a test count while this session edited the audio path.
   Dischargeable too -- by rewriting the close with what was and was not verified -- so it
   blocks, but at most twice: a model that cannot satisfy it must not be pinned by a shell script.

Anything unexpected exits 0. An instrument must not become the fault, and that goes double on the
stop path.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHAIN_DIR = os.path.join(tempfile.gettempdir(), "antinode-chain")
OWED = os.path.join(CHAIN_DIR, "after-owed")
MAX_CLAIM_BLOCKS = 2

#: Areas whose change the user experiences as sound. A claim about these is a claim about a room.
#: Names must match `change-contract.py`'s AREAS.
AUDIO_AREAS = ("AUDIO PATH", "PERSISTED STATE / ROUTING", "INSTALL PATH")

#: The trigger is the TEST COUNT itself, not a list of claim verbs.
#:
#: The first version required a verb from `fixed|now works|resolved|verified|...` alongside the
#: count. Exercising it against a realistic close -- *"The centre channel now routes correctly.
#: 1319 tests, all committed and deployed."* -- it did not fire: that is a fix claim containing
#: none of those verbs, and enumerating English is a losing game. Every real close in the 40
#: pushback pairs is phrased differently ("is in and rendering", "landed", "now routes
#: correctly", "measuring clean").
#:
#: So drop the verb list. A test count in a CLOSING summary is already the assertion -- nobody
#: cites "1319 tests" except to say the work is good -- and the two other conditions (this session
#: edited the audio path; no verification status given) carry the specificity.
TEST_COUNT = re.compile(r"\b\d{2,5}\s*(tests?|passing|green)\b|\btests? (green|pass(ing)?)\b", re.I)
#: The discharge. Either the three labelled lines, or an explicit admission.
DISCHARGED = re.compile(r"not verified by ear|NOT VERIFIED|unverified|"
                        r"(measured\b.*\n?.*\binferred\b)|by ear\b", re.I)


def _counter(session_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:64] or "nosession"
    return os.path.join(tempfile.gettempdir(), f"antinode-claim-{safe}")


def _last_assistant_text(transcript: str) -> str:
    """The final assistant prose of the turn. Read from the transcript rather than guessed."""
    last = ""
    try:
        with open(transcript, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") != "assistant" or d.get("isSidechain"):
                    continue
                content = (d.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                text = "".join(b.get("text", "") for b in content
                               if isinstance(b, dict) and b.get("type") == "text")
                if text.strip():
                    last = text
    except OSError:
        return ""
    return last


def _touched_audio_areas(session_id: str) -> list[str]:
    """Which signal-path areas THIS SESSION edited, per `change-contract.py`'s record.

    **Not** a git diff. The first version of this asked `git diff --name-only main...HEAD`, and
    measuring it on the branch it was written on returned **90 files including every audio-path
    file** -- so it would have fired on every turn, docs edits included. An instrument that cries
    wolf during normal work stops being read; this repository has that written down about
    `prove-chain` accusing a healthy subwoofer.

    So the question has one owner: `change-contract.py` already records the areas a session edits,
    for exactly this reason, and both this hook and `deploy-gate.py` read that one record.
    """
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:64] or "nosession"
    path = os.path.join(tempfile.gettempdir(), f"antinode-contract-{safe}.json")
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(state, dict):
        return []
    return sorted(a for a in (state.get("areas") or {}) if a in AUDIO_AREAS)


def _block(reason: str) -> int:
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    # --- 1. an owed after-proof ------------------------------------------------------------
    if os.path.exists(OWED):
        try:
            os.remove(OWED)          # ask once; the next deploy re-arms it
        except OSError:
            pass
        return _block(
            "A deploy went out this session and the AFTER chain proof has not been run.\n\n"
            "`prove-chain` before a change proves nothing on its own -- the diff is the evidence, "
            "and on 2026-08-30 a rebooted appliance passed every check there is while dropping "
            "about 5% of its input stream continuously. Run the After block of `/prove-chain`, "
            "diff it against the before, and say what changed.\n\n"
            "If both runs skipped the output checks (`----` verdicts), say so: that run has told "
            "you nothing about whether sound is still leaving the box, and it needs the user to "
            "play something.")

    # --- 2. a test count standing in for a listener ----------------------------------------
    text = _last_assistant_text(str(payload.get("transcript_path", "")))
    if not text:
        return 0
    tail = text[-2500:]
    if not TEST_COUNT.search(tail):
        return 0
    if DISCHARGED.search(tail):
        return 0
    changed = _touched_audio_areas(str(payload.get("session_id", "")))
    if not changed:
        return 0

    path = _counter(str(payload.get("session_id", "")))
    try:
        with open(path, encoding="utf-8") as fh:
            n = int(fh.read().strip() or 0)
    except (OSError, ValueError):
        n = 0
    if n >= MAX_CLAIM_BLOCKS:
        print(json.dumps({"systemMessage":
                          "claim-check: a test count is still standing in as evidence for an "
                          "audio-path change. Not blocking again this session."}))
        return 0
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(n + 1))
    except OSError:
        pass

    shown = ", ".join(changed)
    return _block(
        "The closing message offers a TEST COUNT as its evidence, for a session that edited "
        f"{shown}, and says nothing about what has actually been verified.\n\n"
        "Measured: 40 turns in this project's history match a fix claim followed immediately by "
        "the user reporting the same fault, and the closes share exactly this shape -- \"770 "
        "tests green, 35 commits\", \"1319 tests, all committed and deployed\". The suite cannot "
        "hear the room. It is evidence about the RUNNER.\n\n"
        "Rewrite the close with three labelled lines, which is what AGENTS.md's \"Evidence and "
        "uncertainty\" has always asked for:\n\n"
        "  Measured:     <what an instrument actually returned, with the number>\n"
        "  Inferred:     <what follows from that but was not observed>\n"
        "  Not verified: <what nobody has heard or seen yet -- and say who has to>\n\n"
        "\"I have not verified X\" is a complete and acceptable answer. Naming the gap is the "
        "whole point: it is what stops the user having to re-report the same fault.")


if __name__ == "__main__":
    raise SystemExit(main())
