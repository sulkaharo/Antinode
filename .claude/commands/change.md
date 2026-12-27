---
description: Write the change contract before the first edit
---

Write `docs/changes/<today>-<slug>.md` before editing anything on the audio path or on persisted
state. Slug from `$1` if given, otherwise name it after the fault.

**Why this exists.** Measured over this project's whole agent history: 10,700 tool calls, and
**zero** of them entered plan mode. Of 90 bug reports that were followed by work, **26 got an
`Edit` as the very first action** — no `/agent/` call, no ssh, no test run first. The median
number of measurements before the first edit was 2, in a system where one `/agent/engine` call
usually settles the question. Nine complaint classes then recurred for six weeks each.

The contract is the artifact that `AGENTS.md`'s "Understand before changing" never produced. It
costs about two minutes, and the next session can read it.

---

## Fill in the CORE section always

```markdown
# <slug>

Date · branch · what the user asked, quoted.

## Core

1. **GOAL** — the success criterion as a checkable PROPERTY, not a list of fields to change.
2. **INTERPRETATION + ASSUMPTIONS** — what I take the request to mean. Every ambiguity, and which
   way I resolved it. If guessing wrong would be expensive, ask instead of writing this line.
3. **MEASURED** — the instrument output, PASTED, that says the current behaviour is what I think
   it is. Not a description of it. `/agent/engine`, `/agent/cards`, `/agent/config`,
   `/agent/sources`, `prove-chain`, a test run. If no instrument answers the question, build one
   first — that is the work, not a detour.
4. **ONE OWNER** — who owns this decision today, and am I about to create a second owner? If the
   same rule needs fixing in a second place, consolidate first and fix once.
5. **GUARD** — the test that goes red if this regresses. Name it. `Watched it fail: yes/no` —
   and `no` is not an acceptable answer at the end.
```

**On GOAL.** State the property, not the fields. Agent-todo D3 is the evidence: the item named
`loudness` and `makeup_db`; asserting the actual property — *the appliance alone must build the
same engine configuration* — turned up `cap` as well, **and `cap` was the one that mattered.**
Testing the goal beat testing the fields.

## Then the sections that apply to what you are touching

The `change-contract` hook prints the applicable ones from the paths you are about to edit.

### AUDIO PATH — `linux/*.c`, the tee, the feeder, the bridge, or any buffer number in `export.py`

```markdown
6. **BUFFERS** — `./scripts/chain-latency.sh` before and after, and the diff. Every stage's write
   block ≤ ¼ of the buffer it writes into.
7. **CLOCK DOMAINS** — which domains this touches, and the ONE rate-adapting element per pair of
   independent clocks. None between two cables on the same clock.
8. **RT DELTA** — did I add a syscall, a filesystem touch, a log line, an allocation or a lock to
   a thread that carries samples? If yes, why it is not on the deadline.
9. **FAIL-SILENT** — if this is wrong, does the user get an exception or just wrong audio? If
   wrong audio, name the counter or field that will say so — and if there isn't one, add it in
   THIS change.
```

Read `docs/realtime-audio-traps.md` first. Item 6 is not "did you think about the buffers": every
change that broke this chain was locally correct and globally wrong, so it wants the chain-level
diff, not an intention.

### PERSISTED STATE — any stored field

```markdown
10. **OWNER SORT** — appliance fact / desktop preference / design artefact (AGENTS.md, "Where
    state lives"). A field that is two of these is the bug.
11. **PERSISTS** — what makes it survive a reboot, and which installer line lays it down.
```

### A VALUE CROSSING A MODULE BOUNDARY

```markdown
12. **UNITS** — name the space: logical or hardware channel index · card name or index · frames,
    ms or ppm · absolute dBFS or dB relative to what is being sent.
```

### CLOSING, for anything the user can hear

```markdown
13. **OUTSIDE OBSERVATION** — what the user will hear or see if this worked. `Verified by ear:
    yes / no / N-A`. A test count is not evidence about a room.
```

---

## Rules of construction

**Every line must be answerable WRONGLY.** "Did you read AGENTS.md", "consider performance",
"add tests where appropriate" are unfalsifiable, and adding them turns the contract into the thing
it replaces. Each line above names a space, an owner, a counter, or a measurement — something a
later reader can check and find false.

**Do not grow this file.** It replaces 74 KB of prose that was not being executed; its own failure
mode is becoming more of it.
