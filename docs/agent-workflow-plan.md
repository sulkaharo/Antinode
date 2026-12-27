# Why the same bugs kept shipping, and the plan to stop it

Written 2026-09-07 from a pass over the whole agent history: 11 sessions, 542 human turns,
23,055 assistant turns, 10,700 tool calls. Everything numbered below is measured from the
transcripts or from the repo, not recalled. The parsing scripts are throwaway; the numbers are
reproducible from `~/.claude/projects/-Users-sulka-dev-corrector/*.jsonl`.

This file is deliberately short. The diagnosis is partly that this project answers every problem
by writing more prose, and there is now 74 KB of always-loaded prose.

---

## 1. What actually happened, in numbers

**The same nine complaint classes, for six weeks.** Counting user turns by the fault they report:

| class | reports | first | last | span |
|---|---:|---|---|---:|
| routing / channel mapping wrong | 33 | 07-24 | 09-06 | 44 d |
| audio artefacts (clicks, glitches, drops) | 28 | 07-24 | 09-06 | 44 d |
| GUI layout: content wider/taller than its panel | 21 | 07-24 | 08-14 | 21 d |
| measurement wrong (distance, sweep, channel) | 20 | 07-23 | 08-15 | 23 d |
| graphs/meters do not update | 16 | 07-24 | 08-15 | 22 d |
| state ownership: a setting reverts on restart | 10 | 07-26 | 09-06 | 42 d |
| volume/level wrong | 9 | 07-24 | 09-06 | 44 d |
| the agent asserted something false about the hardware | 5 | 07-31 | 09-05 | 36 d |
| a fix did not survive a reboot | 2 | 08-22 | 08-30 | 8 d |

The GUI class did not get fixed. It stopped because GUI work stopped.

**Fixes were announced and were not fixes.** 40 turns match "assistant claims a fix" immediately
followed by "user says it is still broken". Several close with a test count as the evidence —
*"770 tests green, 35 commits"*, *"1319 tests, all committed and deployed"* — offered in support of
a claim about audio in a room, which the suite cannot hear. CLAUDE.md's rule 7 says exactly this.

**No agent, in this project's entire history, ever planned.** Of 10,700 tool calls: zero
`EnterPlanMode`, zero `ExitPlanMode`, zero `TodoWrite`. `AskUserQuestion` was used 35 times against
542 human turns.

**Diagnosis came after the edit, or not at all.** Of 90 bug-shaped user turns that were followed by
work, **26 (28%) got an `Edit` as the very first action** — no `/agent/` call, no ssh, no test run
beforehand. The median number of measurements before the first edit was **2**, in a system where
one `/agent/engine` call usually settles the question.

**Deploys outran their proof by 2.4×.** 249 `pi-deploy.sh` runs against 104 `prove-chain` runs.
`prove-chain.md` says to run it before and after every audio-path change.

**Searching, not reading.** 8,335 Bash calls, **3,399 of them containing a grep** (41%).
`gui_imgui.py` and `remote.py` carry 148 and 103 commits; both were repeatedly re-mapped from
scratch.

---

## 2. Four root causes

### C1. There is no planning step, so nothing can be checked before it is written

The guidance asks for the right thing — AGENTS.md "Understand before changing", CLAUDE.md "Measure
before changing" — but asks for it as a **state of mind**, which produces no artifact. Nothing
records what the agent believed, nothing carries it to the next session, and nothing can gate on it.
The 28% edit-first figure is what a rule with no artifact achieves.

The user's own framing is the correct one: *"most of these have been classes of bugs a bit of
planning would have prevented."*

### C2. The guidance is a memoir, not a procedure

`CLAUDE.md` (442 lines / 31 KB) plus `AGENTS.md` (554 lines / 43 KB) are always or nearly always
loaded. Both are excellent post-mortem writing. But every operative instruction is embedded inside
the story of the incident that produced it, the files only ever grow, and the same rule lives in up
to four places (CLAUDE.md, AGENTS.md, `docs/architecture.md`, `docs/realtime-audio-traps.md`,
`docs/backlog.md` at 104 KB, `docs/agent-todo.md` at 202 KB).

This has already been paid for once, and AGENTS.md says so: the AST-vs-grep rule sat in
architecture.md §6 for months and cost four more incidents on 2026-08-29 alone, **because it lived
in a file AGENTS.md marks as stale, so nobody opened it.** That is not an argument for writing the
rule again somewhere else. It is an argument that a rule which is not executable is decoration.

### C3. Every gate fires after the change is already written

Three hooks exist. Two run on `Stop`; one runs `PostToolUse` and is explicitly advisory. So:

* nothing gates the **start** of a change;
* nothing gates **deploy** at all — `pi-deploy.sh` is in the allowlist and ran 249 times;
* the one blocking hook (`todo-guard`) blocks on an unrelated condition (unticked boxes anywhere in
  a 3,001-line file) and has been suppressed by `.claude/todo-hold` since 09-05.

A gate on the wrong condition gets held open, and then it protects nothing. That is written in
`install-path-reminder.py`'s own docstring as the reason it does not block — correct reasoning,
applied to the wrong gate.

### C4. Invariants get retired one user report at a time

The state-ownership class is the clearest case, because it is **completely diagnosed in writing and
still shipping**. `tests/test_state_ownership.py` names the mechanism, names all eight offending
fields, and is honest that it only stops the class growing. Then:

* 07-29 — `volume` fixed (one field);
* 08-22 — "opening the Playback tab must not move its volume" (one path);
* 09-06 — `active_profile` fixed (one field), after the user reported it for the sixth time.

Three fixes, six weeks, one field each, while `_save_settings` in `src/corrector/gui_data.py:510`
still persists `layout`, `n_channels`, `makeup`, `loudness`, `loudness_ref` and `play_mode` —
appliance facts on the desktop, un-namespaced by host, restored into `U` at launch by
`_apply_settings`. The debt list has not shrunk since 08-29.

Nobody ever scheduled the remaining seven. There was no mechanism that could, because the debt list
is a Python constant that no work list points at.

---

## 3. The plan

Ordered by leverage per hour. Items 1–3 stop the bleeding and are a day's work together.

**Rule zero for all of it: no item below is satisfied by adding prose to CLAUDE.md.** That is this
project's reflex, and the reflex is C2.

### P1. A change contract, written before the first edit — *the missing planning step*

Add `/change <slug>`, which writes `docs/changes/<date>-<slug>.md` containing six lines and nothing
else. Then a `PreToolUse` hook on `Edit|Write` refuses the **first** edit of a session touching
`src/corrector/{playback,runtime,camilla,tee,plan,export,layouts,gui_data}.py` or `linux/` unless a
contract was written this session.

The six lines, each of which maps to a class in §1:

1. **FACT + OWNER** — which fact am I changing, and which machine owns it? Sort it into
   appliance-fact / desktop-preference / design-artefact (AGENTS.md, "Where state lives"). *Kills
   the state-ownership class.*
2. **MEASURED** — paste the instrument output that says the current behaviour is what I think it
   is. Not a description of it. *Kills the 28% edit-first.*
3. **ONE OWNER** — is there already an owner for this decision, and am I about to create a second?
   *Kills the routing/measurement/level classes, which are all two-owners-disagreeing.*
4. **GUARD** — the test that will go red if this regresses. Write it first and watch it fail.
5. **OUTSIDE OBSERVATION** — how the user will know it worked, stated as something they hear or
   see. *Kills "770 tests green" as evidence.*
6. **PERSISTS** — what makes it survive a reboot, or "N/A, not an appliance change".

Six lines, roughly two minutes, and it leaves an artifact the next session can read — which is what
nothing else here does.

### P2. Gate the deploy, not the stop

* `PreToolUse` on `pi-deploy.sh`: refuse unless a chain proof exists from the last 30 minutes, then
  write an "after-proof owed" marker.
* `Stop`: block while that marker is outstanding. This is a condition an agent can always discharge
  in one command, which is what makes it safe to block on.
* Retire `todo-guard`'s blocking (keep the reminder). It blocks on a condition the agent frequently
  cannot discharge, which is why it is currently held open.

### P3. Make the closing claim checkable

Require the completion report to end with three labelled lines — **Measured / Inferred / Not
verified** — which AGENTS.md already asks for in prose ("Evidence and uncertainty") and which the
40 claim-then-pushback pairs show is not happening.

A `Stop` hook can check the cheap half mechanically: if the final message contains a test count
within a few lines of "fixed"/"works"/"verified" **and** the diff touched the audio path, it prints
one line asking for the ear-check or an explicit `NOT VERIFIED BY EAR`. It does not need to be
clever. It needs to make the substitution visible at the moment it is made.

### P4. Make AGENTS.md §3's "Guarded by" column executable

That table is the single best artifact in this repo, and AGENTS.md records that merely *writing*
the column found two unguarded invariants immediately. It is still only a document.

Add a test — same shape as `tests/test_repo_map.py`, which already does this for `docs/MAP.md` —
that parses the table and fails when a named guard does not exist, when a cell is empty, or when a
cell says `(partial)`. That converts the best thing here from something that decays silently into
something that cannot.

### P5. Take the state-ownership debt in one change, not one field per report

Six fields remain on the desktop: `layout`, `n_channels`, `makeup`, `loudness`, `loudness_ref`,
`play_mode`. Two of them (`loudness`, `makeup`) need a decision from the user, not a refactor —
agent-todo D3 states that correctly and it has been sitting unasked since 08-30. **Ask it.** The
other four are a refactor with an existing test to shrink.

Then make the debt visible: have the suite print the remaining count on every run. A list that goes
quiet is a list that stops shrinking.

### P6. Cut the always-loaded guidance to a procedure, and move the stories

* `CLAUDE.md` → **≤ 80 lines**: one imperative line per rule, each linking to its incident.
* The incidents move to `docs/why/<rule>.md`. Keep every word — the stories are why the rules are
  believed, and deleting them would recreate the folklore problem. They just must not be in the
  context budget.
* One rule, one home. Fold the rule sections of `docs/architecture.md` (the file marked stale) and
  the overlaps in `realtime-audio-traps.md` into the single home, and leave a pointer.
* Add a line-budget test on CLAUDE.md. Nothing else has ever stopped these files growing.

### P7. Give the GUI class an instrument

21 reports in 21 days, all one shape: content wider or taller than its panel, or an unexpected
scrollbar. The repo already learned the lesson on 07-26 — *"that's the third time this session that
launching the app found what the suite couldn't"* — and never built the instrument.

A headless render pass that asserts no panel's content extent exceeds its allocation, and that no
scrollbar appears where none is intended. `tests/_gui_ast.py` and `tests/test_no_write_on_render.py`
show the harness already half exists. Do this before the next GUI push, not after it.

---

## 3a. What else the contract needs, and what it must refuse to grow into

The contract's own failure mode is C2: it becomes eighteen lines, and then it is skimmed. So the
structure is **a 4-line core that is always written, plus conditional blocks the hook selects from
the paths being edited.** The `PreToolUse` hook already sees the file path, so it can print the
applicable block rather than asking the agent to choose — which also means the always-cost of a
docs edit stays near zero while an edit to `linux/spdif-out.c` is genuinely expensive to do
carelessly.

**Core, always (from §3 P1):** FACT + OWNER · MEASURED · ONE OWNER · GUARD.
`OUTSIDE OBSERVATION` and `PERSISTS` move into the conditional blocks below, since they are only
meaningful for an appliance-affecting change.

Three additions, each earned by a class in §1 that the six original lines do not catch:

### +1. UNITS AND INDEX SPACE — *which space is this number in?*

Four separate incidents, four different confusions, and none of them is a "one owner" problem —
each had exactly one owner, holding the value in the wrong space:

* `capture_device` stored as a card **INDEX** where a **NAME** was needed (agent-todo B9, still open);
* `layouts.to_hardware` indexing a **logical-keyed** dict with a **hardware** channel, so the level
  trims landed on the wrong speakers;
* the mixer showing `out 4 <- in 0`, i.e. `out % 2` — the measurement excitation's channel space
  leaking into a routing change;
* levels compared in **fixed dBFS** where the meaningful space is **dB relative to what is being
  sent** (four healthy speakers accused, per AGENTS.md §3).

Add to that frames vs ms vs ppm, which `chain-latency.sh` converts in one direction only. So: for
every value this change moves across a module boundary, name its space — logical or hardware
channel, card name or index, frames or ms, absolute or programme-relative dB.

### +2. FAIL-SILENT — *if this is wrong, is it an exception or is it wrong audio?*

This is the most project-specific practice available, and the evidence is the strongest in the
repo. This appliance's default failure mode is **not** an error:

* *"`conv_channels` is the load-bearing field. A channel absent from it is a speaker playing
  UNCORRECTED. That has shipped three times and was silent every time"*;
* a subwoofer played an empty cable for a whole session while every component reported success;
* *"a cable with a reader and no writer looks perfect from both ends"*;
* `snd_pcm_recover`'s third argument is `silent`, so the tee healed capture xruns and told nobody
  while every other counter honestly read zero.

So the line is: **if this change is wrong, what does the user experience — an exception, or audio
that is merely wrong? If the second, name the counter or field that will say so, and if there
isn't one, add it in this change.** That is CLAUDE.md's "a new component ships with its
instruments" applied per *change* rather than per *component*, which is the granularity the
failures actually arrive at.

### +3. REAL-TIME DELTA — *what did I add to a thread that carries samples?*

A syscall, a filesystem touch, a log line, an allocation, a lock, or a lock-free structure that
is now contended. Measured evidence: `antinode-tee`'s copy loop did a `stat()` and an `fprintf`
per iteration; the volume knob's evdev reader wrote `volume.json` on every detent, so a fast turn
blocked the reader; 1,982 writes accounting for 73.6 s of device time on the reference SD card,
~37 ms average; and `spdif-out`'s xruns arriving at exactly the cadence of its own once-a-second
logging.

### What the contract must NOT grow

No line that cannot be answered wrongly. "Did you read AGENTS.md", "consider performance",
"add tests where appropriate" are unfalsifiable and would turn the contract into the thing it
replaces. Every line above names a space, an owner, a counter or a measurement — something a
reviewer or a later session can check and find false.

---

## P8. The signal chain needs a declared topology, not another local rule

This is the buffer question, and it is the one place where the contract is the wrong tool. A
contract line asking "did you think about the buffers?" would be answered yes, correctly, by every
one of the changes that broke the chain — because **each of those changes was locally right.**

**What already exists.** `scripts/chain-latency.sh` (09-06) reads every stage's actual buffer
occupancy from the running system, both ends of every cable, and is careful about the traps
(cursor-based journal reads, a window that is not small, and the note that `target_level` is not a
separate buffer). It is a good instrument. `docs/realtime-audio-traps.md` §1 is the accumulated
buffer discipline. Two stage-local guards exist: `spdif-out` self-checks
`PERIOD ≤ RING_FRAMES/4` at startup, and `test_tee.py::test_pythons_idea_of_the_fanout_ring_matches_the_C`
cross-checks one stage's two owners.

**What does not exist.** Anything that relates the stages to each other. The chain's numbers live
in six unconnected places:

| stage | where its numbers live |
|---|---|
| PIO capture DMA ring | `linux/spdif-capture.c` (period, buf_count) |
| AC-3 / PCM decode | `linux/spdif-ac3.c`, `linux/spdif-decode.c` (frame latency, stdout buffering) |
| `spdif-out` ring + ALSA | `linux/spdif-out.c` (`RING_FRAMES 8192`, `PERIOD`, servo target) |
| snd-aloop cables | `TEE_LATENCY_US 40000`, and each writer sitting at the brim |
| the tee's copy block | `linux/antinode-tee.c` (`FRAMES 441`) |
| engine chunk + servo target | `src/corrector/export.py` (`chunksize`, `target_level`) |
| DAC | ALSA `buffer_size` / `period_size` |

And every expensive lesson in traps §1 is a **cross-stage** mistake made by editing one of those
locally: `spdif-decode`'s 8192-byte stdout against `spdif-out`'s 2064-frame ring (one delivery
period was the entire ring); `TEE_LATENCY_US` moved to 12 ms without moving `FRAMES`; the tee
copying between two cables 90 ppm apart, which was B8 and cost ~290 dropped frames a minute for
five days. The comment on `FRAMES` even says *"had to move with TEE_LATENCY_US"* — the coupling is
known, written next to one of the two constants, and enforced nowhere.

### The proposal

**`docs/signal-chain.md`: generated, committed, and guarded the way `docs/MAP.md` already is.**
One table per mode, rows being the stages in order:

| stage | write block | buffer | ratio | clock domain | ms |
|---|---|---|---|---|---|

with a new guard — tests/test_signal_chain.py, which does not exist yet — doing two things:

1. **Drift, the way test_repo_map.py already works.** Regenerate and compare; fail when a constant in any of the
   six places moves without the table being regenerated. This is the whole point: you cannot touch
   `TEE_LATENCY_US` without being shown the chain it sits in. The pattern is already proven here —
   MAP.md is generated and guarded, and it works.
2. **Arithmetic, needing no appliance.** Assert the three chain rules that are currently prose:
   * every stage's write block is **≤ ¼** of the buffer it writes into (traps §1's "four blocks
     minimum"; today `spdif-out` self-checks and `test_tee` enforces three for the fan-out, and
     nothing checks the *upstream* stage's delivery block against a downstream ring — which is
     exactly the 8192-byte failure);
   * **exactly one rate-adapting element per pair of independent clocks**, placed where they meet,
     and none between two cables on the same clock. This is already an AGENTS.md invariant, guarded
     only for the engine config. Making clock domain a **column** is what turns "are these two
     clocks independent?" into a lookup instead of a re-derivation — and it should carry the
     09-05 correction that `PCM Rate Shift` is per cable, so two engines on two cables cannot
     contend;
   * the **surround** sum stays under the lip-sync budget while the **music** path is unconstrained.
     AGENTS.md states this asymmetry as an invariant and
     `test_pi_scripts.py::test_the_toslink_bridge_is_sized_for_lip_sync` guards one stage of it.

Then the contract's audio-path block asks for **the diff of that table, before and after** — which
is the actual buffer-planning step, in a form that cannot be answered from good intentions. It
costs one command.

One honest limit: the table's `ms` column is a **sum of buffer occupancies**, which
`chain-latency.sh` says may double-count a few ms where two stages share a ring, and the
authoritative end-to-end figure still needs a click on the optical input measured against the
analogue output (agent-todo F5, open). The table is for **ratios and clock domains**, which are
exact and are what the failures were about; treat the total as indicative until F5 lands.

---

## 5. The four general rules, and the one that is wrong here

Karpathy's coding-agent guidelines, as published in the CLAUDE.md/AGENTS.md that circulated in
early 2026. Folded into the contract as **behaviour**, not quoted into CLAUDE.md as a section:
duplicating a rule into a fourth file is how the AST-vs-grep rule died in `architecture.md`.

| rule | where it lands, and what it adds |
|---|---|
| **Think before coding** — state assumptions, present interpretations rather than picking silently, push back, stop when confused | New here as an artifact. The contract's GOAL / INTERPRETATION + ASSUMPTIONS / MEASURED lines. *"Stop when confused"* is the half this project has lost most often — the layered-errors afternoon, and the exchange that ended in *"I JUST TOLD YOU HOW ITS WIRED"* |
| **Goal-driven execution** — define success criteria, loop until verified | New here, and the repo's own sharpest lesson already agrees: agent-todo D3 named two fields; asserting the **property** instead ("the appliance alone must build the same engine configuration") turned up a third, `cap`, **and `cap` was the one that mattered.** Hence "GOAL — a checkable property, not a list of fields" |
| **Simplicity first** — nothing speculative, no abstraction for single use | Already AGENTS.md "Implementation". Local sharpening in traps §"size for the real operating range": a test harder than reality manufactures requirements, and requirements manufacture machinery. **One carve-out — a counter is never speculative here**, because fail-silent is this appliance's default failure mode |
| **Surgical changes** — touch only what you must, don't refactor what isn't broken | Already AGENTS.md "Scope" — **and on one axis this project's measured history contradicts it** |

### Where "surgical changes" is wrong here

*"Don't refactor things that aren't broken"* is precisely the reasoning that let the
state-ownership class be retired **one field per user report**: `volume` on 07-29, the tab-render
path on 08-22, `active_profile` on 09-06. Three fixes, six weeks, while the mechanism and all
eight offending fields sat fully documented in `tests/test_state_ownership.py`. Six reports of one
bug wearing different clothes (§C4).

AGENTS.md's rule wins on this axis, and the contract encodes AGENTS.md's version: **"if you find
yourself fixing the same rule in a second place, the task has changed: consolidate the owners
first, then fix once"** — explicitly including when the second place is not what you were asked to
touch. Surgical applies to code you happen to be passing. It does not license fixing one instance
of a class you have just identified.

---

## 6. What is built, as of 2026-09-07

P1, P2, P3 and the three contract additions are implemented and guarded. P4–P8 are not.

| | artifact |
|---|---|
| P1 | `.claude/commands/change.md` (`/change`) · `.claude/hooks/change-contract.py` — `PreToolUse` on `Edit\|Write`, denies the first edit to a gated area without a contract, once per area per session. `docs/changes/` |
| P2 | `.claude/hooks/deploy-gate.py` — denies `pi-deploy.sh` without a chain proof under 30 minutes old, **only** when the session edited a signal-path area; records the owed after-proof. `todo-guard.py` retired to advisory (`BLOCKING = False`) |
| P3 | `.claude/hooks/claim-check.py` — blocks on the owed after-proof, and on a close that offers a test count with no verification status after a signal-path session |
| +1..+3 | UNITS, FAIL-SILENT and RT DELTA are sections of the contract, printed by the hook for the area being edited |
| guards | `tests/test_agent_hooks.py` (26) · `test_agent_commands.py::test_every_blocking_hook_carries_its_three_valves` |

**Two defects were found by exercising these rather than by reading them**, both worth keeping
because they are the failure modes this document is about:

1. `claim-check` first required a claim VERB alongside the test count, and did not fire on *"The
   centre channel now routes correctly. 1319 tests, all committed and deployed."* — a fix claim
   containing none of the listed verbs. Enumerating English is a losing game; the test count in a
   closing summary is itself the assertion, so the verb list was deleted.
2. It first asked `git diff --name-only main...HEAD` for "did this touch the audio path", which on
   this branch returns **90 files including every audio-path file** — it would have fired on every
   turn, documentation edits included. An instrument that cries wolf stops being read. Replaced by
   one owner for the question: `change-contract.py` records the areas a session edits, and both
   other hooks read that record.

And one in the guard itself: `test_every_blocking_hook_carries_its_three_valves` first asserted
`"deploy-hold" in src`, which stayed green after the hold branch was deleted entirely — the string
survives in the docstring and the denial message. That is exactly the trap CLAUDE.md documents
("greping SOURCE for an identifier that also appears in PROSE"), walked into while writing the
guard against it. It parses the AST now, and was watched to go red.

`todo-guard`'s old companion guard asserted `blocking == ["todo-guard.py"]`. Its reasoning was
sound and its target was wrong: the one hook permitted to block was blocking on a condition an
agent usually cannot discharge, so it was held open and protected nothing. The invariant worth
guarding was never "only this file may block" — it is that **any** blocking gate carries an escape
hatch, a cap, and a fail-open.

---

## 4. What this is not

It is not a claim that the existing guidance is wrong. Read as prose, `CLAUDE.md` and `AGENTS.md`
are the best account of this system that exists, and most of §1's numbers came out of instruments
those documents argued for.

The claim is narrower: **every rule here is stated as something to remember, at a moment when the
agent has already decided what to do.** The seven items above move the same rules to a moment when
they can still change the outcome, and attach them to something that fails.
