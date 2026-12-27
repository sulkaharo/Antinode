# Change contracts

One file per change to the audio path or to persisted state, written BEFORE the first edit.
`/change` writes one; `.claude/hooks/change-contract.py` refuses the first edit without one.

These are not documentation. They are the artifact that `AGENTS.md`'s "Understand before changing"
never produced: measured over this project's whole agent history, 10,700 tool calls contained zero
uses of plan mode, and 28% of bug reports got an `Edit` as the very first action. See
`docs/agent-workflow-plan.md`.

Keep them. Between sessions this directory is what says why a number is the number it is — which
is the question `TEE_LATENCY_US`, `FRAMES` and the servo target have each cost a session.
