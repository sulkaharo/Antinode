"""The three gates that fire before a claim reaches the user must actually fire.

These hooks are the enforcement half of `docs/agent-workflow-plan.md`, and they are guarded here
for the reason that document gives: this project's rules kept being written as prose and then not
executed. A hook is worse than a paragraph if it is broken, because everyone assumes it is working.

What each one is for, in one line and with its number:

* `change-contract.py` -- 28% of bug reports in this project's history got an `Edit` as the very
  first action, with no measurement and no test beforehand.
* `deploy-gate.py` -- 249 deploys against 104 `prove-chain` runs.
* `claim-check.py` -- 40 turns match "assistant claims a fix" then "user says still broken", and
  the closes offer a test count as the evidence.

**Two of these tests exist because writing them found a real defect**, and both are noted at the
assertion:

1. `claim-check` originally required a claim VERB alongside the test count and did not fire on
   *"The centre channel now routes correctly. 1319 tests, all committed and deployed."* -- a fix
   claim containing none of the listed verbs.
2. It also originally asked `git diff --name-only main...HEAD` for "did this touch the audio
   path", which on the branch it was written on returned 90 files including every audio-path file,
   so it would have fired on every turn including documentation edits.

Every hook must exit 0 and emit nothing on a malformed payload. An instrument must not become the
fault, and these sit on the edit and stop paths.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(ROOT, ".claude", "hooks")
CHAIN_DIR = os.path.join(tempfile.gettempdir(), "antinode-chain")


def run(hook: str, payload: dict) -> dict | None:
    """Run a hook exactly as the harness does, and return its parsed stdout (or None)."""
    r = subprocess.run([sys.executable, os.path.join(HOOKS, hook)],
                       input=json.dumps(payload), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"{hook} exited {r.returncode}: {r.stderr}"
    out = r.stdout.strip()
    if not out:
        return None
    return json.loads(out)          # a hook emitting invalid JSON is silently ignored by the host


def decision(res: dict | None) -> str | None:
    if not res:
        return None
    if "hookSpecificOutput" in res:
        return res["hookSpecificOutput"].get("permissionDecision")
    return res.get("decision")


def edit(session: str, relpath: str) -> dict:
    return {"session_id": session, "tool_name": "Edit",
            "tool_input": {"file_path": os.path.join(ROOT, relpath)}}


@pytest.fixture
def session(tmp_path):
    """A fresh session id, with its scratch state removed afterwards."""
    sid = f"pytest-{uuid.uuid4().hex[:12]}"
    yield sid
    for name in (f"antinode-contract-{sid}.json", f"antinode-claim-{sid}"):
        try:
            os.remove(os.path.join(tempfile.gettempdir(), name))
        except OSError:
            pass


# --- change-contract ------------------------------------------------------------------------

def test_an_audio_path_edit_without_a_contract_is_refused(session):
    res = run("change-contract.py", edit(session, "linux/antinode-tee.c"))
    assert decision(res) == "deny"
    reason = res["hookSpecificOutput"]["permissionDecisionReason"]
    # The refusal must say what to write, not merely that something is missing. A gate that does
    # not name its discharge gets held open.
    assert "AUDIO PATH" in reason and "/change" in reason
    assert "BUFFERS" in reason and "FAIL-SILENT" in reason


def test_a_persisted_state_edit_asks_for_the_owner_sort(session):
    res = run("change-contract.py", edit(session, "src/corrector/gui_data.py"))
    assert decision(res) == "deny"
    reason = res["hookSpecificOutput"]["permissionDecisionReason"]
    assert "OWNER SORT" in reason, "the state-ownership class is the one the user reported six times"


def test_it_asks_once_per_area_and_then_gets_out_of_the_way(session):
    assert decision(run("change-contract.py", edit(session, "linux/antinode-tee.c"))) == "deny"
    for _ in range(3):
        assert run("change-contract.py", edit(session, "linux/antinode-tee.c")) is None


def test_writing_the_contract_unlocks_the_area(session):
    run("change-contract.py", {"session_id": session, "tool_name": "Write",
                               "tool_input": {"file_path": os.path.join(
                                   ROOT, "docs/changes/2026-01-01-x.md")}})
    assert run("change-contract.py", edit(session, "linux/antinode-tee.c")) is None


def test_tests_and_docs_are_never_gated(session):
    """The contract asks for the guard test FIRST, watched to fail. Gating tests would deadlock
    the workflow this hook exists to cause."""
    for path in ("tests/test_tee.py", "docs/backlog.md", "AGENTS.md", ".claude/settings.json"):
        assert run("change-contract.py", edit(session, path)) is None, path


def test_a_file_outside_the_gated_areas_is_left_alone(session):
    """Not "important files" -- files whose edits produced the recurring complaint classes. An
    edit to the psychoacoustic targets cannot make a speaker play uncorrected."""
    assert run("change-contract.py", edit(session, "src/corrector/psychoacoustics.py")) is None


def test_the_hold_file_suppresses_the_contract_but_not_the_RECORD(session, monkeypatch):
    """A hold placed for a one-line appliance fix must not also blind the chain proof and the
    claim check -- those are the two gates that catch the fix being wrong."""
    hold = os.path.join(ROOT, ".claude", "contract-hold")
    existed = os.path.exists(hold)
    if not existed:
        open(hold, "w").close()
    try:
        assert run("change-contract.py", edit(session, "linux/antinode-tee.c")) is None
        state = os.path.join(tempfile.gettempdir(), f"antinode-contract-{session}.json")
        with open(state, encoding="utf-8") as fh:
            assert "AUDIO PATH" in (json.load(fh).get("areas") or {})
    finally:
        if not existed:
            os.remove(hold)


# --- deploy-gate ----------------------------------------------------------------------------

def test_a_deploy_that_changed_nothing_audible_is_not_interrogated(session):
    """A gate that fires on everything is a gate that gets held open."""
    assert run("deploy-gate.py", {"session_id": session, "tool_name": "Bash",
                                  "tool_input": {"command": "./linux/pi-deploy.sh"}}) is None


def test_a_deploy_after_an_audio_edit_needs_a_chain_proof(session, monkeypatch):
    run("change-contract.py", edit(session, "linux/spdif-out.c"))
    before = os.path.join(CHAIN_DIR, "before.txt")
    saved = None
    if os.path.exists(before):
        with open(before, "rb") as fh:
            saved = fh.read()
        os.remove(before)
    try:
        res = run("deploy-gate.py", {"session_id": session, "tool_name": "Bash",
                                     "tool_input": {"command": "bash linux/pi-deploy.sh"}})
        assert decision(res) == "deny"
        assert "prove-chain" in res["hookSpecificOutput"]["permissionDecisionReason"]
    finally:
        if saved is not None:
            os.makedirs(CHAIN_DIR, exist_ok=True)
            with open(before, "wb") as fh:
                fh.write(saved)


def test_a_fresh_proof_lets_the_deploy_through_and_records_the_debt(session):
    run("change-contract.py", edit(session, "linux/spdif-out.c"))
    os.makedirs(CHAIN_DIR, exist_ok=True)
    with open(os.path.join(CHAIN_DIR, "before.txt"), "w", encoding="utf-8") as fh:
        fh.write("PASS  routing\n")
    owed = os.path.join(CHAIN_DIR, "after-owed")
    try:
        os.remove(owed)
    except OSError:
        pass
    assert run("deploy-gate.py", {"session_id": session, "tool_name": "Bash",
                                  "tool_input": {"command": "./linux/pi-deploy.sh"}}) is None
    assert os.path.exists(owed), "the AFTER proof is the evidence; the before alone proves nothing"
    os.remove(owed)


def test_an_unrelated_bash_command_is_ignored(session):
    run("change-contract.py", edit(session, "linux/spdif-out.c"))
    assert run("deploy-gate.py", {"session_id": session, "tool_name": "Bash",
                                  "tool_input": {"command": "git status"}}) is None


# --- claim-check ----------------------------------------------------------------------------

def _transcript(tmp_path, text: str) -> str:
    path = os.path.join(tmp_path, "t.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "assistant", "message": {
            "role": "assistant", "content": [{"type": "text", "text": text}]}}) + "\n")
    return path


#: The exact close that the FIRST version of this hook failed to catch. It contains no verb from
#: `fixed|now works|resolved|verified`, which is why the verb list was dropped: the test count in
#: a closing summary is itself the assertion.
REAL_SHAPED_CLOSE = ("The centre channel now routes correctly. "
                     "**1319 tests, all committed and deployed.**")


def test_a_test_count_is_not_evidence_for_an_audio_change(session, tmp_path):
    run("change-contract.py", edit(session, "linux/spdif-out.c"))
    res = run("claim-check.py", {"session_id": session,
                                 "transcript_path": _transcript(tmp_path, REAL_SHAPED_CLOSE)})
    assert decision(res) == "block"
    assert "Not verified" in res["reason"]


def test_the_same_close_is_fine_when_nothing_audible_changed(session, tmp_path):
    """The over-trigger this hook was rewritten to avoid: asking git for "did this touch the
    audio path" returned 90 files on the branch it was written on, so it would have fired on
    documentation edits."""
    assert run("claim-check.py", {"session_id": session,
                                  "transcript_path": _transcript(tmp_path, REAL_SHAPED_CLOSE)}) is None


def test_naming_what_is_unverified_discharges_it(session, tmp_path):
    run("change-contract.py", edit(session, "linux/spdif-out.c"))
    close = ("Measured: /agent/engine reports conv_channels 0-6, all seven present. 1319 tests "
             "green.\nInferred: the centre carries correction on every start.\n"
             "Not verified: nobody has listened yet -- play a 5.1 scene and confirm dialogue.")
    assert run("claim-check.py", {"session_id": session,
                                  "transcript_path": _transcript(tmp_path, close)}) is None


def test_an_owed_chain_proof_blocks_the_turn_ending_once(session, tmp_path):
    os.makedirs(CHAIN_DIR, exist_ok=True)
    open(os.path.join(CHAIN_DIR, "after-owed"), "w").close()
    t = _transcript(tmp_path, "All done.")
    res = run("claim-check.py", {"session_id": session, "transcript_path": t})
    assert decision(res) == "block" and "AFTER chain proof" in res["reason"]
    # Asked once. The next deploy re-arms it; a permanent block would be unendable.
    assert run("claim-check.py", {"session_id": session, "transcript_path": t}) is None


def test_the_claim_block_has_a_cap(session, tmp_path):
    run("change-contract.py", edit(session, "linux/spdif-out.c"))
    t = _transcript(tmp_path, REAL_SHAPED_CLOSE)
    payload = {"session_id": session, "transcript_path": t}
    for _ in range(2):
        assert decision(run("claim-check.py", payload)) == "block"
    res = run("claim-check.py", payload)
    assert decision(res) is None and "systemMessage" in res


# --- all of them ----------------------------------------------------------------------------

@pytest.mark.parametrize("hook", ["change-contract.py", "deploy-gate.py", "claim-check.py"])
def test_a_malformed_payload_blocks_nothing(hook):
    r = subprocess.run([sys.executable, os.path.join(HOOKS, hook)],
                       input="not json at all", capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and not r.stdout.strip()


@pytest.mark.parametrize("hook", ["change-contract.py", "deploy-gate.py", "claim-check.py",
                                  "todo-guard.py", "suite-reminder.py",
                                  "install-path-reminder.py"])
def test_every_hook_is_wired_into_settings(hook):
    """A hook that exists and is not registered is the worst of both worlds: it looks like
    protection and is not. `docs/architecture.md` went stale the same way."""
    with open(os.path.join(ROOT, ".claude", "settings.json"), encoding="utf-8") as fh:
        assert hook in fh.read()


def test_todo_guard_no_longer_blocks():
    """Retired to advisory (plan P2). It blocked on "every box in a 3001-line list is ticked",
    which the agent frequently cannot discharge, so it was held open instead -- protecting
    nothing. Blocking moved to the two dischargeable conditions."""
    with open(os.path.join(HOOKS, "todo-guard.py"), encoding="utf-8") as fh:
        assert "BLOCKING = False" in fh.read()
