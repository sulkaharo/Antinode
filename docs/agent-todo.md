# Agent-workflow cleanup: the standing work list

Written 2026-08-29 from a review of this project's whole agent history — eight session transcripts,
459 user turns, 7721 tool calls — cross-checked against the code and against a full run of the test
suite. The question behind it was the user's: *"this project has a ton of unit tests, but those seem
to be of the wrong form as we constantly bump to a variety of bugs with the audio routing or
corrections being misapplied."*

The tests are not of the wrong form. **Two fifths of them were not being run** (fixed, A1), and the
bug classes that keep recurring are each governed by an invariant that no test covers at the level
where it actually breaks. That is what this list is for.

---

## How to work this list

**This document is the task.** An agent that picks up work here is not finished when one item is
done; it is finished when every box is ticked or the user says stop.

1. **Work top to bottom, and keep going.** Take the first unticked box whose prerequisites are met,
   do it, verify it, tick it, commit, and move to the next one without waiting to be asked again.
   Sections are ordered by value; within a section the order is the intended order. Stop early only
   for one of three reasons: the user says so, the item needs a decision only the user can make (say
   which decision and why), or the appliance would have to be interrupted and the user has not
   agreed to that.
2. **Tick a box only against evidence.** The rules in CLAUDE.md apply to this list before anything
   else: a test is not done until it has been watched to fail on the broken code, and an audio-path
   change is not done until it has been heard. `[x]` means verified, not written.
3. **Update this file in the same commit as the work.** Tick the box, and add what you learned under
   the item — the measured number, the report that turned out to be a different bug, the approach
   that did not work and why. An item that turned out to be wrong gets struck through with a line
   saying what replaced it, not deleted. This file is the memory between sessions, and the sessions
   are long enough apart that nothing else survives.
4. **New findings become new boxes.** If the work turns up a bug class this list does not name, add
   it here with its evidence before fixing it, so the next agent inherits the reasoning rather than
   the conclusion. Same register as the rest of the repo: name the failure, cite the report or the
   measurement.
5. **Tick the box in the same command that commits.** Twice now an edit script has matched its
   first pattern, failed a later one, and died before writing the file — while the `git commit` on
   the next line ran regardless, landing the work with the list unchanged. Chain them (`edit &&
   commit`) so a failed edit cannot produce a commit that claims to have made it.
6. **Numbers get re-measured, not copied.** Every count in this file was measured on 2026-08-29. If
   you quote one months later, re-run the measurement first — the recipe is in "How the evidence was
   gathered" below. A stale number presented as current is exactly the failure mode CLAUDE.md's
   first rule exists to stop.

**Progress: 93 of 109 boxes ticked.** Generated, not typed — `tests/test_repo_map.py::test_todo_progress` recounts and fails when this drifts.

---

## How the evidence was gathered

So it can be repeated, and so the numbers can be checked:

* **User reports.** Every `type: "user"` turn was extracted from
  `~/.claude/projects/-Users-sulka-dev-corrector/*.jsonl` (459 turns), then filtered for bug-report
  language (159). Quoted reports below carry their timestamp.
* **Tool economics.** Every `tool_use`/`tool_result` pair was counted by tool, by shell head command
  and by result size. 7721 calls; 5508 Bash; 2421 of those containing a grep; 683 Reads totalling
  5.78 MB.
* **Test reality.** Each test file was executed the way `run_tests.py` executed it, under
  `sys.settrace`, recording which `test_*` functions were actually entered. Do it this way and not
  by reading the `__main__` blocks: the first pass at this inferred 578 never-run tests from the
  call lists and was wrong by 253, because several files auto-discovered their tests with a
  `globals()` loop. The traced number is 325.

---

## A. The test harness

### A1. Make the canonical run execute every test — **DONE 2026-08-29**

- [x] `run_tests.py` delegates to pytest; `__main__` call lists removed from all 39 files;
      `dev = ["pytest>=8"]` extra added; both CI sync steps updated.

**What was measured.** `run_tests.py` invoked 441 of the 766 test functions in `tests/`. **325 never
ran**, and the files holding them printed `PASS`. Two mechanisms: twelve files had no `__main__`
block at all, so running them as scripts defined the tests and exited 0; and where a block existed it
was a hand-maintained call list that had drifted — `test_routing_view.py` kept its at line 952 of
1752, so the 28 guards below it did not exist when it ran. Among the never-run: all 51 of
`test_align.py`, all 30 of `test_tune.py`, all 25 of `test_arbiter.py`, all 14 of `test_plan.py`,
all 13 of `test_tee.py`, all 12 of `test_source_profiles.py` — every file AGENTS.md holds up as the
model for chain-level testing.

**How it was verified.** The layout guard in `gui_feat_routing.py` was deleted exactly as the bug
shipped (`if not force and U.layout_chosen and U.layout in _lay.keys(): return`). Against identical
broken code: the old runner printed `PASS  tests/test_routing_view.py`, exit 0; the new runner failed
`test_a_wide_card_does_not_overwrite_the_chosen_speaker_layout` with "the card's width overwrote the
chosen layout, assert 8 == 5". Guard restored, 799 pass in 90 s.

**Learned.** The first estimate of the damage (578) came from reading the `__main__` blocks and was
wrong by 253, because `test_runtime.py`, `test_sync.py` and others auto-discover through `globals()`.
Tracing the running process was the instrument; reading the source was the guess. Same lesson as the
rest of this repo.

### A2. A guard so this cannot come back — **DONE 2026-08-29**

- [x] `tests/test_suite_integrity.py`: four guards on the SHAPE of the suite rather than on any
      behaviour in it.

The failure it prevents is invisible by construction: the runner reports success, so nobody looks.
The four:

1. every `def test_*` anywhere in `tests/` is collected by pytest — catches a file pytest cannot
   import, a file not named `test_*.py`, a class that is not `Test*`;
2. no test file carries an `if __name__ == "__main__":` dispatch list;
3. `run_tests.py` still delegates to pytest;
4. every `uv sync` in CI takes `--extra dev`, and the `dev` extra still carries pytest (see A4).

**How each was verified.** Broken the way the regression would actually arrive, one at a time:
adding `tests/routing_matrix_tests.py` (a plausible name that pytest ignores) → guard 1 names it;
appending a `__main__` block to `test_layouts.py` → guard 2 names the file and line; stripping
`-m pytest` from the runner → guard 3; removing `--extra dev` from the workflow, then emptying the
extra → guard 4, both halves. Each restored afterwards.

**Learned.** Guard 1 cannot be written as "collected count equals defined count", which is how this
item was originally specified — `parametrize` inflates the collected count well past the number of
functions. It compares the SETS of `(file, function)` with parametrised ids folded, which is also
strictly better: it names the missing tests instead of reporting an arithmetic mismatch.

### A4. CI must sync an environment that can run the suite — **DONE 2026-08-29**

- [x] `dev = ["pytest>=8"]` extra; `--extra dev` in the workflow; `uv.lock` regenerated; guarded by
      `test_suite_integrity.py`.

**Found by the user against live CI**, the same day A1 landed, and worth recording because it is a
second instance of this list's central failure shape. Merging this work to main gave the Windows job
its first ever run of several test files: **15 of 51 failed with `ModuleNotFoundError: No module
named 'pytest'`**. Only four of the fifteen mention pytest — the other eleven import a helper from
`tests/test_design.py`, which does, so one absent module took down a third of the suite through a
transitive import:

```
FAIL  tests\test_store.py
  File "tests\test_store.py", line 9, in <module>
    from tests.test_design import make_room
  File "tests\test_design.py", line 1, in <module>
    import pytest
ModuleNotFoundError: No module named 'pytest'
```

**Diagnosed by reproduction, not by reading.** `uv sync --extra hw --extra gui --extra build` into a
scratch venv, then main's runner: the same fifteen files, in the same order, on macOS. So it is the
mechanism and not a Windows accident. The first guess from reading the sources — that only the four
files naming pytest would fail — was wrong by eleven.

**Learned, and it is the reason this became its own item.** The suite is green on a developer machine
whose venv happens to carry pytest, and red only where the environment is built from what the repo
declares. That is the same shape as A1: a runner whose coverage depends on something other than the
tests. `uv sync` also rewrote `uv.lock` when the extra was added, so the lock is part of the fix.

### A3. Keep a fast inner loop — **DONE 2026-08-29**

- [x] Eleven tests marked `slow`; `run_tests.py -m "not slow"` runs 792 of 803 in **42 s** against
      the full run's 94 s.

Measured with `--durations=0`: the 90 s is concentrated in `test_gui.py` (21.7 s), `test_discover.py`
(14.8 s), `test_perceptual.py` (10.3 s), `test_align.py` (6.7 s) and `test_parallel.py` (6.6 s) — and
within those, in a handful of individual tests, the worst being
`test_discover.py::test_a_successful_search_always_reports_something` at 11.5 s on its own. So mark
TESTS, not files; marking whole files would exile working guards from the fast loop for the sake of
one slow neighbour.

Never as a substitute for the full run. The reason the suite went unwatched for three weeks is that
something faster was reporting success — so the marker's own description says "never for a commit",
and CI runs everything.

**Learned.** Marking has a trap worth knowing: inserting `import pytest` after the last matched
import line lands it *inside* a parenthesised `from x import (a,\n b)` continuation, which is a
SyntaxError, and pytest reports it as a collection error rather than as a broken file. Caught
because the fast loop refused to collect `test_modal.py`; check the files parse after any bulk
edit to imports.

---

## B. Tests to add

Ordered by how often the class they cover has actually bitten. Each is written in the style
`test_source_profiles.py` established: a **matrix** asserting **agreement between components**, not
correctness of each in isolation.

### B1. The routing compile matrix — **DONE 2026-08-29**

- [x] `tests/test_routing_matrix.py`: 7 layouts x 4 card topologies, 189 cells.

**The recurring class.** A logical channel arriving at the wrong hardware output, or its processing
arriving somewhere its channel did not:

* 2026-07-31 *"the sub seems to just labeled '2' and is rendered as if its full range"*
* 2026-07-31 *"FL and FR still measure surprisingly different curves — they used to be almost
  identical"*
* 2026-08-14 *"4.1 still reverts to custom. 5.1 selected now and no audio or input signals"*
* 2026-08-15 *"the front speakers are weirdly muffled and the subwoofer is too strong on a 2.0
  source"*
* the rears measured 5.6 and 7.9 dB hot on a 4.1 because `build_device_config` had no
  `channel_gains` parameter at all (its own docstring records this)
* the trims that landed on the subwoofer because a logical-keyed dict was indexed with a hardware
  channel number

**Why nothing existing catches it.** `test_source_profiles.py` matrixes the *source*, and does it
well. Nothing matrixes the *sink*: the layout keys `5.1`/`4.1`/`7.1` appear almost only in
`test_layouts.py`, which tests the registry, not the compiler. The compile path is exercised for one
topology — `_stereo_21`, the user's own 2.1.

**Do.** All seven layouts in `layouts.LAYOUTS` crossed with plausible card topologies: one card wide
enough for everything; two cards (the appliance's own); a card with the sub on local channel 0; an
8-channel shared-DAI card that only opens even counts; a card narrower than the layout. Per cell,
compile the full engine group and assert:

1. every logical channel resolves to exactly one `(device, hardware channel)`, and no two share one;
2. the Conv filter for logical *N* is on the local channel *N* maps to on that card, not on local
   channel *N*;
3. the level trim and the delay for logical *N* land on the same strip as its Conv;
4. an LF mode-null drive for logical *N* reaches only the engine carrying *N*;
5. every mixer dest the layout says is driven has ≥1 source, and every dest it says is silent has
   none;
6. the union over engines covers the layout exactly — nothing dropped, nothing driven twice.

2, 3 and 4 would have caught the shipped bugs. 1 and 6 catch the next variant.

**Topologies used.** One wide card (hardware channel == logical channel); two cards (the
appliance's own shape); **reversed-mains**, where the mains are cabled to the card in the opposite
order to their logical channels; and a shared-DAI 8xOUT that only opens even channel counts.

**Verified by breaking the compiler the four ways the bug actually shipped**, one at a time:
indexing the logical-keyed trims dict with the hardware channel (12 cells red), dropping
`channel_gains` on the floor as the 4.1 rears bug did (28 red), keying corrections by the logical
channel instead of the card's local one (22 red), and looking the LF drive up by hardware channel so
`lf_source_channel` is lost (10 red). All restored; 1002 pass.

**The result that justifies the design.** With the trim indexed by hardware channel, the failures
fall out per topology as:

| topology | cells red |
|---|---|
| one-wide-card | **0** — logical == hardware here, so it is blind |
| shared-dai-even | **0** — same |
| two-cards | 5 |
| reversed-mains | 7 |

The two topologies where the two numbers coincide cannot see the bug at all. Those are the only
kind the suite had, which is the whole reason it went unnoticed: the compile path was exercised for
`_stereo_21` alone, where logical and hardware order agree for the mains. **A matrix that only adds
layouts would not have helped — it is varying the TOPOLOGY that does the work.** Keep that in mind
before adding an eighth layout in preference to a fifth topology.

**Learned, and worth recording because it cuts against the reflex.** The first run had 12 identical
failures asserting "the mixer must name every channel the card opens". That was the TEST being
wrong: `build_device_config` says in as many words that unused channels are left silent by the route
mixer, and CamillaDSP renders an unlisted dest as silence. Twelve cells failing identically is the
shape of one mistaken expectation, not of twelve bugs — "a test that fails is evidence" cuts both
ways, and the evidence has to be read before the code is changed to satisfy it.

### B2. Semantic invariants at the choke point — **DONE 2026-08-29**

- [x] Four structural checks added to `export.config_problems`, guarded by
      `tests/test_config_problems.py` (11 tests).

It was the right idea in the right place and was **structural only**: dangling filter/mixer names,
plus non-regression of Conv channels. Neither can see a config whose indices are simply wrong.

**What was added.** Four checks, each resting on the artefact alone:

* a pipeline Filter step aimed at a channel the playback stream does not have — the remap from
  logical to a card's local channels gone wrong in the direction the artefact can see;
* a mixer dest or source index outside the mixer's own declared width — this is the
  `out 4 <- in 0`, i.e. `out % 2`, measurement-excitation leak that one request to `/agent/engine`
  found after three explanations had been offered from reading the code;
* an output mapped twice, which is two answers for one speaker and is what a partial rebuild
  produces;
* a mixer whose declared width disagrees with the stream's — every index in range and the whole
  thing still wrong, which is a routing built for one layout reaching an engine opened for another.

**Each proved load-bearing** by disabling it and watching only its own test go red: 1, 1, 2 and 1
failures respectively, restored after each.

**Three checks from the original plan were deliberately NOT implemented, and that is the important
part of B2.** `config_problems` REFUSES a config, and a refused config on a live appliance means
the room keeps playing the old one — so a false positive turns a cosmetic mistake into a system
that will not accept a new correction. All three need to know the user's INTENT, and each has a
legitimate exception that would be refused:

* *"a corrected strip with no Conv"* — the LF fold legitimately replaces the front pair's per-strip
  processing;
* *"a driven output with no sources"* — a muted strip, an unrouted sub and a narrowed programme are
  all legal silences, and making this a hard problem once trapped the user for real: the routing
  auto-applies only a problem-free config, so a single unrouted sub blocked every other edit,
  including muting it, from ever reaching the engine;
* *"total gain moving more than a threshold"* — a profile change legitimately moves trims a long
  way, and no threshold separates that from the 49 dB bug without knowing which was asked for.

Intent belongs to B1's matrix, which knows it. The rule is now written into `config_problems`'s own
docstring so the next person does not re-add them: **what may go in here is what the artefact can
condemn on its own.**

**Verified against false positives before being believed**, which is the actual risk here: the new
checks were run over all 189 routing-matrix cells and the full suite before a single test was
written for them. Every test also asserts the legitimate near-miss it must NOT fire on — a filter
on the last real channel, a dest with no sources, a dest the mixer omits entirely, a capture opened
wider than the routing uses (the appliance's own normal state, since snd-aloop makes a fan-out
carrying eight channels open as eight however many the routing uses), and a config with no declared
widths at all. 1013 pass.

### B3. State ownership — the class the user named explicitly

- [x] A key-classification test over `settings.json` — **DONE 2026-08-29**,
      `tests/test_state_ownership.py`.
- [x] A no-write-on-render test, generalised to every tab and every shared field — **DONE
      2026-08-29**, `tests/test_no_write_on_render.py`.
- [x] A restart round-trip test — **DONE 2026-08-29**,
      `test_no_write_on_render.py::test_a_fresh_desktop_ends_up_agreeing_with_the_appliance`.
- [x] Extend `test_profile_sync.py`: the appliance's engaged profile is never replaced by the
      desktop's stale `active_profile` — **DONE 2026-08-29**.

**The recurring class.** Appliance state living on the desktop, restored at launch, pushed back:

* 2026-07-29 *"I've selected the USB device for output multiple times now for the Pi, but it keeps
  reverting to loopback"*
* 2026-08-02 *"the remote doesn't list a profile as selected, implying that's not persisted on the
  Pi"* → a "Pi persistence refactor" was implemented that day, and the class came back twice more
* 2026-08-15 *"I switch to the 5.1 correction, then restart and the profile reverts to the 2.1
  profile"*
* 2026-08-22 *"the web remote shows the correct 5.1 correction profile as active, the Mac app keeps
  showing the 2.1 bass profile"*
* 2026-08-22 *"when I open the mac app and go to the playback tab, it applies local settings to the
  PI. I just opened the view and it changed the volume"*

**The mechanism, located.** `gui_imgui._save_settings` persists `layout`, `volume`, `makeup`,
`loudness`, `loudness_ref`, `play_mode`, `active_profile` and `n_channels` into the *desktop's*
`~/.corrector/settings.json`, not namespaced by target host; `_apply_settings` restores them at
launch; `gui_imgui.py:1983` composes a fifteen-field `Playback` from them and `RT().start(pb)` sends
the lot. One field — the master volume — was later fixed to adopt the engine's value rather than
impose the desktop's. The other fourteen were not.

**Detail on each test.** The key-classification test is an explicit allowlist of desktop-only
`settings.json` keys; any new key fails until someone classifies it as desktop preference, appliance
fact or design artefact (AGENTS.md, "Where state lives"). Cheap, and it stops the class growing while
D3 is done.

**What the classification found.** Reading the 28 keys `_save_settings` commits to persisting, 20
are genuine desktop preferences — local device pickers, the calibration path, design parameters not
yet applied — and **8 are appliance facts**: `layout`, `n_channels`, `volume`, `makeup`, `loudness`,
`loudness_ref`, `play_mode`, `active_profile`. Those 8 are the debt list, and the guard makes it
one-way: a ninth cannot be added without someone deciding who owns it, and one cannot be quietly
dropped from the list without the test noticing it is no longer persisted. Verified by adding an
unclassified `crossover_hz` (named), and by removing `active_profile` from the dict while leaving it
on the list (named as stale debt).

The parser reads the source rather than calling `_save_settings`, which needs a populated `U` and an
imgui context. A third test guards the parser itself: a refactor that renames `save_settings` or
builds its dict programmatically would make it return an empty set, and both assertions would pass
vacuously — the exact failure this branch is about. The render test generalises `test_opening_the_playback_tab_does_not_engage_the_engine`,
which covers one tab and one action: give the fake appliance a state that differs on *every* shared
field, render every tab twice, assert no mutating call and no changed field. The round-trip test sets
layout, engaged profile and volume on the appliance, starts a desktop whose `settings.json` disagrees,
and asserts the desktop displays the appliance's values and a rendered frame does not overwrite them.

#### The line nothing was executing

`push_profile`'s own default is `play=True` — it was written for "send this to the Pi and play it",
which is a deliberate act the user asks for. A sync is not that act: if it engaged, the appliance
would end every sync playing whatever sorted last, discarding what the listener had chosen. Same
shape as *"the web remote shows the correct 5.1 profile as active, the Mac app keeps showing the 2.1
bass profile"* — a client's idea of the active profile overwriting the appliance's.

`sync_profiles` pins `play=False` at its call site, and that was correct. **But all eight existing
tests in the file inject `send=`, so the real default push had never once been executed by the
suite.** The pin was the single line nothing covered, and either way of losing it — flipping it to
`True`, or merely deleting the keyword so it falls through to the engaging default — was silent.
Both now go red.

Worth generalising: an injected seam makes the decision logic testable and makes the *default wiring*
untested, and the default wiring is where an unsafe default does its damage. When a function takes an
injectable dependency, something must still exercise the un-injected path.

#### What the round-trip test settled about ownership

Not writing to the appliance is necessary and not sufficient: a desktop that keeps its own stale
values in `settings.json` re-imposes them at the next launch, so *"I switch to the 5.1 correction,
then restart and the profile reverts"* (2026-08-15) comes back on a timer. So the test renders every
tab against a disagreeing appliance and then asserts what the desktop is left holding — **and what
it persists**, which is the anti-revert half.

**Measured, not assumed**, and the measurement corrected the plan:

| field | behaviour today | verdict |
|---|---|---|
| `volume` | adopts the appliance's | correct — the appliance persists it and has a knob on it |
| `active_profile` | adopts the playing profile | correct — the engine's answer outranks an empty local selection |
| `layout` | does **not** adopt | **also correct**, and the first draft of this test asserted otherwise |

That third row is the useful one. `U.layout` is a DESIGN preference — the layout the next correction
will be designed for — while the layout the appliance is *playing* is its own `programme` state,
shown in the Transport heading and guarded by `test_both_interfaces_say_which_layout_is_playing`.
Conflating them is precisely AGENTS.md's "a field that is both is the bug", and asserting that
`U.layout` should adopt would have written a wrong expectation into the suite. **Check what the
design says before asserting a field is broken because it did not change.**

Both adoptions were proved load-bearing: removing the fader's reflect gives "the fader shows 0.0 dB
while the appliance is at -12.0 dB", and disabling the adopt gives "the desktop shows '' while the
appliance plays '5.1 UUSI KORJATTU'".

**A sixth way to pass vacuously, found here.** `_design_worker.corrections` is module state that
outlives a test, and the picker never adopts "over an unsaved design" — so corrections left behind
by the earlier test in the same process made the adopt path unreachable and the round-trip
assertions never ran. Same failure shape as the other five, arriving through test pollution instead
of through the fixture.

#### What the no-write test cost, and why it is written down

It asserts on `RemoteRuntime`'s own seam: reads go through `_get`, writes through `_post`, so a POST
during a render IS a write to the appliance whatever tab issued it. The appliance fake answers with
a 5.1 routing at -12 dB playing a profile the desktop has never heard of, so any field that travels
travels visibly.

**It passed for the wrong reason five times before it worked.** Each iteration is a distinct way a
"nothing happened" assertion can be vacuous, and the whole set is worth knowing before writing
another one:

1. `_bg` starts a daemon thread, so a render-triggered write landed after the assertion that was
   meant to catch it. Workers are now run inline — and `_bg` is bound by name in ten modules, so
   patching `gui_core._bg` alone left nine live copies.
2. The Playback tab only ADOPTS the playing profile when nothing is loaded locally. Seeding a
   desktop that already had a profile made the branch unreachable.
3. `test_routing_view._isolated_home()` does not isolate (see below), and `_tab_playback` calls
   `_refresh_store()` and gates the whole profile block on the result — so with an empty store the
   adopt path never ran.
4. The `_apply_profile` stub returned corrections instead of PUBLISHING them to
   `_design_worker.corrections`, which is what `_camilla_worker` reads, so the engage path bailed
   with "design a correction, or select a saved profile first".
5. The stub used a `SimpleNamespace` missing `Correction.level_db`, so `inter_channel_align` raised
   and `_load_profile_worker` swallowed it.

Only after all five does reintroducing the shipped bug (`_bg(_load_profile_worker, adopt, True)`)
produce the failure it should: `POST /api/start` with the desktop's own state in the body.

**The general lesson.** A guard whose success condition is "nothing happened" is the most likely
kind to pass vacuously, because an unreachable code path and a correct one look identical from
outside. Never accept one until you have watched it fail.

### B3a. `_isolated_home()` did not isolate anything — **DONE 2026-08-29**

- [x] It sets `CORRECTOR_HOME` now, seeds profiles, restores the previous value, and
      `test_suite_integrity.py` guards that it really does.

Found while writing the no-write test. `tests/test_routing_view.py:_isolated_home` says in its
docstring "A temp CORRECTOR_HOME, so a frame cannot read or write the developer's real config", and
its body creates a `TemporaryDirectory` and never sets the variable. So every `with
_isolated_home():` in that file is decorative: the frames read the developer's own `~/.corrector`,
and `store._dir()` will create directories inside it.

Two consequences. Those render tests are machine-dependent — `test_every_tab_renders_a_frame`
exercises whatever profiles and measurements happen to be on the developer's laptop, which is not
what CI or another machine sees. And a render test can write to the real config it was written to
protect.

It was deliberately not fixed in the same commit as the discovery: turning isolation ON changes what
every render test reads, and the failures that fell out needed to be attributable.

**What actually fell out: nothing.** All 61 tests in `test_routing_view.py` pass with real
isolation, and the full suite is green at 1019. So the render tests never did depend on the
developer's home — they were merely *able* to read and write it, and were machine-dependent by
accident rather than by need. Worth stating, because the expected-blast-radius argument for
deferring the fix turned out to be wrong; the fix was free.

**"The tests still pass" is not evidence the fix worked**, though, since they passed before it too.
It was verified directly: inside the helper `store.home()` is the temp directory and
`list_profiles()` returns only what was seeded, and the previous value is restored on exit. Then
guarded in `test_suite_integrity.py`, where the rest of the suite-shape checks live, because
nothing inside a render test can notice that its own isolation is fake. Both halves proved
load-bearing: deleting the `os.environ` line gives "CORRECTOR_HOME was not redirected", deleting
the seeding gives the seeding message.

Seeding is part of the contract, not a convenience: several render paths gate whole blocks on
`store.list_profiles()` being non-empty, so an empty home makes them draw nothing and pass for the
wrong reason — the same vacuum that cost five iterations on the no-write test.

The duplicate `_home()` in `tests/test_no_write_on_render.py` is deleted; it now uses the shared
helper, as that file's own note said it should once this landed.

### B4. Gain conservation across the whole chain — **DONE 2026-08-29**

- [x] `tests/test_gain_conservation.py`, five tests, end to end on real FIR wavs and real compiled
      configs.

Three symptoms with one root — a band-limited output judged by a full-range measure — plus the
volume-drop reports. All are level bookkeeping, and all visible in the compiled artefact before
anything plays.

**The gap was never the arithmetic.** `_level_trims` was already tested in isolation and
`_chain_gain_db` was already tested in isolation. Nothing tested that they AGREE — and all three
failures lived exactly there: a correct calculation whose result did not arrive, or arrived on
another channel. So the test runs the real path end to end (measured levels →
`inter_channel_align` → `build_device_config` → `_chain_gain_db`) on real FIR wavs written to disk,
and asserts the RELATIONSHIP rather than any single number: the room measured FL 6 dB above FR, so
the compiled chain must apply 6 dB the other way. Asserting "FL gets -6.0 dB" would have passed
while measuring nothing, since -6.0 is what the fixture put in.

**Verified against all four historical bugs**, each caught by the test written for it:

| break | caught by |
|---|---|
| trims never reach the compiler (the 4.1 rears, 5.6 and 7.9 dB hot) | the imbalance-cancels test |
| band-limited exclusion removed (the mains trimmed 49 dB to a sub's stopband) | the band-limited test, and the symmetric control |
| the correction's own broadband gain stops being counted | the Conv-gain test |
| the master fader counted as a per-channel trim | the fader test |

**A control test earns its place here.** With nothing to match, nothing may be applied — without it
every other test above would still pass on a compiler that always emitted the same trim, since the
*difference* would remain correct while every absolute value was wrong.

The fader exclusion is worth knowing about: `volume` is a Gain like any other and only its NAME
distinguishes it from a level trim, so the comparison excludes it by string. That is one rename away
from the master being read as a per-channel trim, which is why it is guarded rather than trusted.

### B5. Programme format vs routing, end to end — **DONE 2026-08-29**

- [x] `tests/test_programme_width.py`, six tests on the compiled config.

`srcformat.Tracker` is pure policy and well tested in isolation (`test_sync.py`). Its consequence was
not: 2026-08-15, *"when playing a 2.0 signal, the front speakers try to route in the center"*. A
policy that decides correctly and a config that ignores it sound exactly like a policy that decides
wrongly.

**The fixture is the finding here.** A DISCRETE 5.1 — each speaker on its own source channel, which
is what `layouts.to_hardware("5.1")` builds — never folds a centre into the fronts, so it *cannot*
reproduce the report. The arrangement that can is the one the user actually configured (*"I also
don't have a way to say the centre speaker should be mixed to the front speakers"*, 2026-08-14),
where the fronts carry a deliberate centre send. A test built on the registry's own layout would
have passed with the reported fault fully present. **When a report names a symptom the default
fixture cannot produce, the fixture is wrong, not the report.**

Six tests: the centre send disappears on a stereo programme; every speaker the layout has is still
driven (narrowed means fewer speakers driven, not fewer strips — the sub is derived, so a stereo
album keeps its bass); the bass sum is re-gained for the mains that remain; the full programme
compiles to exactly the configured routing (the control, without which a variant builder that
dropped every send would pass everything); narrowing never mutates the stored routing; and the
Tracker's answer is usable as `for_active_inputs`' argument — the seam neither half's tests covered.

**A tolerance that hid the bug it was named for.** The re-gain test first narrowed 4 mains to 2, and
`-20*log10(2)` is `-6.02 dB`, which no sane tolerance distinguishes from a hardcoded `-6.0`. Removing
the re-gain entirely still passed. It narrows to THREE mains as well now (`-9.54 dB`), where the
difference is 3.5 dB and visible. **Pick the case where the quantity under test actually differs —
a test whose two branches produce nearly the same number is measuring nothing.**

### B5a. `layouts.to_hardware` summed the bass at a constant only right for two mains — **FIXED 2026-08-29**

- [x] Fixed by giving the rule ONE owner: `hardware.bass_sum_gain_db(n)`, called by both
      `bass_manage_sub` and `layouts.to_hardware`.

Found by B5's fixture. `hardware.bass_manage_sub` documents `-20*log10(n)` as the rule, arrived at
from a measurement on this appliance: the earlier `-10*log10(n)` (power-preserving, correct only for
INCOHERENT sources) put roughly **14 dB** of extra level into the sub on a 5.1, reported as bass
dynamics sounding muted. `for_active_inputs` follows that rule. `layouts.to_hardware` does not — it
emits a flat `-6.0 dB` per main whatever the count:

| layout | mains | `to_hardware` | voltage-correct | error |
|---|---|---|---|---|
| 2.1 | 2 | -6.00 dB | -6.02 dB | +0.0 |
| 3.1 | 3 | -6.00 dB | -9.54 dB | **+3.5 dB** |
| 4.1 | 4 | -6.00 dB | -12.04 dB | **+6.0 dB** |

Same shape as this project's recurring class: a constant that is correct for the one configuration
it was written against (stereo) and silently wrong for every wider one. It affects layouts newly
built from the registry, not a routing already stored in `hardware.json`.

**Not fixed here on purpose.** It changes the subwoofer level on any bass-managed layout wider than
2.1, and CLAUDE.md is explicit that nothing altering the signal path is confirmed until it has been
heard. Over-summing clips while under-summing is correctable by the sub's own trim, so the
conservative direction is already documented — but which way this lands is the user's call, and
their 5.1 is the system it would change.

**Nothing changed on the user's system, and that was measured rather than hoped.** Their appliance
is a 2.1: `/agent/engine` shows `out 3 <- [[0, -6.0], [1, -6.0]]`, and `bass_sum_gain_db(2)` is
-6.0. So the ears this item was waiting for were not needed after all — deployed, chain verdicts
and `config-diff` byte-identical. What the fix corrects is any 3.1 or 4.1 built from the registry
from now on, which this system is not and was never going to be without a deliberate rebuild.

**Fixed as one owner, not as a corrected constant.** The defect was never the number: it was that
two code paths each held an opinion about the same routing, and one of them had been right since a
measurement on this appliance. A second copy corrected to agree today is a second copy that can
drift tomorrow. `bass_sum_gain_db` carries the reasoning — voltage-preserving, not
power-preserving, because below a crossover the channels are largely the same signal — and both
callers ask it.

**Two guards, and the second exists because the first is not enough.**

* *Agreement*: for every bass-managed layout, what the registry emits equals what the
  bass-management path would. Asserted as agreement rather than against a table of expected
  numbers, because a table is a THIRD copy of the rule that would have to be edited in step with
  it.
* *Monotonicity*: 2.1 > 3.1 > 4.1, and the 2.1-to-4.1 difference is exactly 6 dB. The agreement
  test alone would still pass if both paths were changed to the same wrong constant — and a flat
  constant is precisely what shipped. It compares 2.1 against 4.1 where the difference is 6 dB and
  unmistakable, not two cases whose answers round together. **Same lesson as B5's own tolerance
  trap**: a test whose branches produce nearly the same number is measuring nothing.

Both watched to go red twice: once against the flat `-6.0` as it shipped, once against
`-10*log10(n)`, the power-preserving rule that put ~14 dB of extra level into this appliance's sub
before it was corrected.

**THE WATCHDOG SHIPPED DEAD, and nothing in this repository noticed for five days.**

It called `_servo_state(eng, None)`. With no config, that function returns the target as the STRING
`"unavailable: pass the running config to read it"` — so the numeric gate below it reset the strike
counter and returned. Every five seconds. Forever. Proven by executing it with B7's own numbers
(level 7164, rate 47746): the gate answers `False`.

It was ticked off, described in `CLAUDE.md`, `AGENTS.md` and the unit file, and guarded by a test
asserting the SOURCE contained the words `target`, `level`, `_resume_playback()` and `PLAY.stop()`.
All four were present — in code that could not run.

**This is the exact failure this repository had diagnosed twice on the day before, in other
people's guards** ("asserting that a function works proves nothing about whether anybody uses it",
recorded under D3 and under B9). Writing the rule down did not prevent making it; the rule was
written on the 29th and broken on the 30th.

Two things had to change, and the second is the general one:

* the watchdog reads the running config now, exactly as `/agent/engine` does, iterates nothing it
  cannot see, and skips while a measurement is in progress — a gate it never needed before because
  it never acted at all;
* **it was a closure inside a 160-line `run()`, which is WHY its only guard read source text.**
  There was no way to call it. It is module-level now, and the four tests drive it with a fake
  engine answering the real websocket commands. Break-checked three ways: the original
  `_servo_state(eng, None)`, the strike count removed, and the measurement gate removed.

`except Exception: pass` in that loop is now `except Exception: print(...)`. A silent exception
there disables the watchdog for the life of the process and is indistinguishable from a healthy
servo, which is the state it exists to detect.

### B8. The engine's fan-out drops ~290 frames a minute under programme — **FIXED 2026-09-05**

- [x] **Root cause: the tee copies between two snd-aloop cables running at different clock rates.**
- [x] **Fixed**: `antinode-tee.c` propagates the engine's cable clock to every cable it touches,
      once a second from the housekeeping thread. Deployed and measured.

**The result, on the appliance:**

| | frames/minute on cable 1 |
|---|---|
| five-day mean, before | ~290 |
| A/B baseline arm, before | 171 |
| **after propagation** | **6** |

A 98% reduction, and the residual is the jitter floor rather than a rate difference: all five
cables now read the same value and track together as the engine servos (100002, then 100008).

**The mechanism.** `snd-aloop`'s `PCM Rate Shift` control is a per-cable clock adjustment applied
to BOTH ends of that cable. CamillaDSP 4.1.3 servos it directly: on `SetSpeed` it writes the
loopback control when the control exists, and only falls through to the resampler otherwise. So the
engine continuously re-times the fan-out cable it captures from, while the bus cable carries a stale
value nobody owns — and `antinode-tee` copies between the two with no rate handling at all. **Its
drop counter is the rate difference.**

Sampled on the running appliance, five reads over fifteen seconds:

    bus    (numid 57):  99995  99995  99995  99995  99995    static, stale
    fanout (numid 64):  99997 100001 100003 100004 100004    the engine's servo
    difference:            20     60     80     90     90 ppm

90 ppm x 48000 = 259 frames/minute, against the ~290 measured over five days.

**The A/B**, 180 s per arm, nothing streaming:

| arm | condition | drops on cable 1 |
|---|---|---|
| A | mismatch left alone | 514 frames = **171/min** |
| B | bus tracking the fan-out every 2 s | 69 frames = **23/min** |

**-87%.** The residual is the two-second tracking interval.

**Why five sessions of experiments never found it.** Every hypothesis tried — ring sizes, wait
budgets, the servo target, FRAMES, chunk cadence, CPU affinity — changed the GEOMETRY of the copy.
None changed the ratio between two cable clocks, so none could have moved the number. The one
instrument nobody ran was `amixer -c Loopback contents`.

**Two things the repo asserts that are false**, and they are why nobody looked here:

* `export.py:452` says the shift control "stays at unity", verified on hardware. It does not.
* AGENTS.md says several engines on subdevices of one snd-aloop card "all reach for the same
  timer". They do not: the shift is per cable, applied to both ends, and each cable has its own
  timer. Two engines on two cables cannot contend this way.

So the invariant *"exactly one async resampler between two clocks, and CamillaDSP (AsyncSinc +
rate-adjust) is it"* is wrong in the OPPOSITE direction from the one it feared: on this appliance
the 1:1 AsyncSinc is never servoed at all. CamillaDSP logs the conversion as needless.

**The fix** (not yet written): every copier sets its SOURCE cable's rate shift to equal its
DESTINATION cable's, once a second from the housekeeping thread — a mixer write, off the audio
thread. The engine's servo then becomes the root of the clock tree: cable 1 follows the DAC, the
tee makes cables 0/3/4 follow cable 1, the feeder makes the source cable follow cable 0. Every
cable on the Pi ends up ticking at the DAC's rate and the copiers have zero drift by construction.
Limitation to state when writing it: a second output card's engine servos its own cable to its own
DAC, and the bus can follow only one.

**A caution paid for during the A/B.** The first attempt parsed the shift with a grep matching both
`values=1` (the value COUNT in amixer's type line) and `: values=99995` (the value), passed a
two-line string to `cset`, and clamped the bus cable to 80000 — minus twenty percent, 1.3 million
dropped frames in three minutes. Engine and tee both survived. Parse `: values=` only, and refuse
anything outside 95000-105000 before writing.

**What is measured**, on the shipped configuration with real music playing, over five minutes:

| fan-out | consumer | frames lost / minute |
|---|---|---|
| `hw:Loopback,0,1` | the engine | **292** (≈6 ms) |
| `hw:Loopback,0,2` | the bus meter | 363 |
| `hw:Loopback,0,3` | the live tap | 297 |

Zero capture xruns throughout, so nothing is being lost on the READ side. All three fan-outs lose
roughly the same amount, which points at the tee's shared bail-out (it stops waiting on any
consumer once the capture ring is half full) rather than at one slow reader.

**The servo is drifting, and that part is solid.** Sampled every 3 s for a minute, the engine's
capture level traces a sawtooth: up about 7 frames per sample for eight samples, then back ~50.
That is **≈48 ppm** of accumulation — real drift between the kernel-timed loopback and the DAC's
crystal, not noise — and the small drops coincide with the resets. `docs/backlog.md` already names
the fix: *"have `antinode-tee` do the drift tracking itself — it already sits between the two
clocks and already resamples on the write, so a slow ratio correction from the bus's fill level is
a small change in a place that has the information."*

**Two measurement errors were made on this question in one afternoon, and both are worth more than
the result.** CPU affinity was A/B'd with nothing playing, four configurations, and pinning looked
like a 62% improvement — so it was deployed, and it made the stereo audibly worse while the user
was listening. Corrected by A/B-ing under real programme with `taskset` (no restart, so the real
conditions survive the experiment) — which gave 484 frames pinned against 0 shipped, and *that* was
one 60 s window per arm. The five-minute number above then measured 292 on the arm that had scored
0. **So the affinity comparison established nothing in either direction**; the shipped
configuration is restored because it is the shipped configuration, not because it won.

**Attempt 1: a drift servo in the tee. Built properly, measured properly, FALSIFIED.**

The write ring was sampled 20 times a second for a minute, against its 1920-frame buffer and
441-frame blocks:

    p0 958   p25 1486   p50 1609   p75 1728   p95 1920 (full)
    less than ONE BLOCK of headroom 75.3% of the time

That looked conclusive, so the tee got the servo `docs/backlog.md` had called for: it measures its
own fan-out fill — a direct signal, where the engine's rate estimate is an inference — and holds it
near half the ring by writing one frame fewer or one more, at most once per eight blocks.
Bang-bang with a deadband, bounded authority, its own counter so its action was visible rather than
inferred, and **no buffer size changed**: the queue got *shorter*, which matters because the
buffers are deliberately short for lip-sync.

It did exactly what it was designed to do and **fixed nothing.** The ring came down to 1139–1392,
headroom 500–780 frames (more than a block), and drops measured **247/min against a 292/min
baseline** — unchanged within the noise of a quantity this variable. The fill was a symptom, not
the cause, and the servo was adding ~300 one-frame discontinuities a minute to the user's music for
no measured benefit. Reverted, live and in the repo.

**What survives**: the fill numbers, the falsification, and a guard on `TEE_LATENCY_US`. The
obvious answer to a full fan-out is a bigger ring, and it is ruled out on the user's own
constraint — *"we've intentionally made buffering relatively short so there's little audio lag with
movies"* — not on taste. A biased random walk fills a bigger ring just as surely, only slower.

**Characterised properly at last: FIVE DAYS of continuous uptime**, 2026-08-30 20:28 to
2026-09-04 22:43, one boot, journal intact throughout — the long window every earlier measurement
lacked.

    engine fan-out   2,276,076 frames = 47.4 s = 0.0108% of the stream
                     310 frames/min, on 39,059 of ~44,010 ten-second ticks (89%)
                     p50 1.1 ms   p90 2.2 ms   p99 3.5 ms   max 9.2 ms
    capture xruns    ZERO over the whole window

So: about one **1 ms** discontinuity every ten seconds, essentially continuously. That is "random
tiny cracks sometimes" exactly, and nothing is being lost on the READ side.

**Hypothesis 2 (the Python consumers) is FALSIFIED by that data.** Over five days the engine drops
*most*, not least:

    engine (CamillaDSP)   310 frames/min    tap (Python) 144    bus meter (Python) 57

The opposite ordering came from a single five-minute window. Trap 7 again — and note precisely what
the short window DID get right: the RATE (292/min against 310/min over five days). It was the
COMPARISON BETWEEN ARMS that was noise-limited, not the measurement of one arm. That is a sharper
statement of the trap than the one currently in CLAUDE.md.

**Hypothesis 3, and it is FALSIFIED too.** The arithmetic looked decisive: the engine's servo
targets `2 * chunksize` = 2048 frames of queued audio while the tee's fan-out ring holds 1920, so
it was asking for more than the pipe can contain — and the ring measured pinned full (p95 = 1920
exactly, less than one 441-frame block of headroom 75.3% of the time). Setting the target to 1024
and measuring for twelve minutes:

    ring fill p50    1609 -> 1571          headroom < one block   75.3% -> 67.8%
    drops on 0,1     310/min -> 300/min    engine level held 992-1051, no starvation

Nothing. Reverted. **And `export.py`'s own comment predicted it**: *"the level is set at startup and
then dominated by write-cadence jitter... The lever is the WRITER's cadence or a pre-filled ring,
not this number."* That was written after trying the number upward; it holds downward too. I read
it, judged it inapplicable because the earlier attempt moved the wrong way, and was wrong to.

**Three hypotheses falsified, and they converge.** Consumers, ring fill, queue target — every
attempt to change the queue GEOMETRY has moved nothing. The remaining candidate is the one the old
comment names and nobody has tested: **the tee's write cadence**. It writes 441-frame blocks into a
480-frame-period ring, which is not a multiple; each write straddles a period boundary and the
ring's free space is therefore never a whole block at the moment the tee asks. That is a testable
prediction — make `FRAMES` a multiple of the fan-out period and the pattern should change — and it
is the next thing to try.

**Not tried yet, and cheap**: run the tee with only the engine's fan-out, which would say whether
the other two consumers cost anything at all. It blanks the web UI meters while it runs, so ask
first.

---

**2026-09-05: the MECHANISM is now known exactly, and it is a constraint rather than a bug. Five
configurations measured; none of them wins.**

The instrument that settled it: the drop counter is now split by CAUSE. "Consumer not ready"
covered three different faults with three different fixes — an absent consumer, a late one the read
side has no slack to wait for (`noslack`), and one still late after the bounded wait (`timeout`) —
plus a fourth, `snd_pcm_wait` returning an error, which nobody had separated from a timeout. That
split is what made every step below falsifiable, and it cost about twenty lines.

**Hypothesis 4 was mine and it was FALSIFIED in the first ten seconds of data.** `FRAMES` is 441 —
one period at 44.1 kHz — while the appliance runs at 48 kHz where the period is 480. Each read
therefore leaves 39 frames behind and the capture backlog ratchets to ~921, which is 39 short of
the `g_cap_buf / 2` = 960 bail-out. Decisive-looking arithmetic, and the counter said **zero
`noslack` drops, 100% `timeout`**. The read-side guard was never firing at all. Had I shipped that
change on the strength of the arithmetic it would have measured as noise and taught nothing.

**What the split showed, and the reading of it that did NOT survive review.** The tee waits
`2 * period` = 20.0 ms for a consumer to free room, and CamillaDSP reads that ring in `chunksize`
= 1024 frames = 21.33 ms. That near-miss was read as the mechanism: the wait expiring 1.3 ms before
the consumer could free a chunk, every time.

⚠️ **Hypothesis 5 is falsified too, and by this file's own table.** The reading predicted that a
consumer with a bigger read chunk drops more. The **bus meter reads with `period_size` 6000 — a
125 ms cadence, six times the engine's — and drops LEAST of the three** (57/min against 310 and
144). The observed order is engine, tap, meter, which is exactly the order the tee WRITES them
(`0,1 0,2 0,3`): the first output waits and the later ones find a jiffy has passed. The 21.33 ≈ 20
coincidence is a coincidence.

The mechanism that fits the data instead is wake GRANULARITY. `snd-aloop`'s `timer_source` is unset,
so both ends run on jiffies; `CONFIG_HZ=250` gives 192 frames per 4 ms tick. `snd_pcm_wait` wakes
only at the play substream's `period_elapsed` (480 frames = 2.5 jiffies, so ticks alternate 8 and
12 ms) and only when `avail >= avail_min` = 480. Fill the ring and the next tick may leave only 384
free — no wake — so the first wake can be 4–6 jiffies away, i.e. **16–24 ms** against a 20 ms
budget. The 6-jiffy case times out. This is reasoned from `aloop.c`, `pcm.c` and the live
`sw_params`, and is **not yet instrumented** — a wait histogram settles it and is the next step.

Note the shape — this is the *same bug as the one the code above it documents being fixed*. A flat
4 ms wait against a 10 ms period was replaced by "two periods", which is still a guess about the
CONSUMER's cadence written in the PRODUCER's units. Right diagnosis, and the fix stopped one level
short.

**Then five configurations, each measured over 300 s of steady state, interleaved where they were
compared (trap 7):**

| # | wait budget | servo target | capture ring | engine drops/min | capture xruns/300 s |
|---|---|---|---|---|---|
| 1 | 2 periods (20 ms) — **shipped** | 2048 | 40 ms | 262 (301.8, 221.6) | **0** |
| 2 | one output ring (40 ms) | 2048 | 40 ms | **7** (0, 13.8) | 11 |
| 3 | 40 ms | 2048 | 120 ms | 314 | 0 |
| 4 | 40 ms | 1024 | 40 ms | **5.8** | 6 |
| 5 | bounded by remaining slack | 1024 | 120 ms | 310 | 0 |

Rows 1 and 2 are the A/B, two interleaved 300 s windows per arm, each arm's binary verified by sha
because **the first run of that A/B measured four windows of the SAME binary** — `cp` onto a running
executable is ETXTBSY and `systemctl stop` returning is not the process being gone. It reported two
arms and nothing checked. (`mv` is the fix, and it needs no stop at all.)

**The constraint, stated plainly: the capture slack is 20 ms and the consumer's cadence is
21.33 ms.** The tee can wait long enough for the engine, or protect the read side, but not both.
Every row above lands on one side of that. Row 2 buys a 97% cut in engine drops with 2.2 capture
xruns a minute — and that is a *losing* trade, because a capture xrun is a gap for EVERY consumer
where a fan-out drop costs one. Five days of uptime had produced zero capture xruns.

**Two attempts to escape it, both instructive:**

* **A bigger capture ring (rows 3, 5).** The reasoning was that the capture ring is TOLERANCE, not
  latency — the tee drains it as fast as frames arrive, so its steady-state fill is near zero
  however large it is, unlike a fan-out ring whose consumer drains at real time. That reasoning is
  correct and the conclusion was still wrong. At 120 ms the backlog measured **2787 frames against
  a 2880 bail**: the tee had fallen ~58 ms behind and could not recover, because catching up means
  writing a burst into a 40 ms fan-out that is drained in real time. A larger capture ring lets a
  backlog PERSIST where a small one forces an early bail that resets it. Reverted.
* **A servo target that fits its ring (rows 4, 5).** ⚠️ **This attempt was made for a reason that
  is FALSE.** The reason given was: `target_level` is `2 * chunksize` = 2048 in a fan-out ring that
  holds 1920, therefore unreachable by construction, therefore the ring pins full. Setting it to
  1024 cut engine drops to 5.8/min and brought 1.2 capture xruns a minute with it.

  **`target_level` does not measure the fan-out ring at all.** CamillaDSP feeds its PI controller
  the delay of the **PLAYBACK** device — `buf_manager.current_delay(avail)` on the DAC plus
  `chunksize` per queued chunk — and `GetBufferLevel` returns that. The DAC ring is 4096 with a 512
  period, so 2048 is half the DAC's buffer, which is exactly what "two chunks queued" should mean.

  **The disproof was on screen for hours and went unread.** `/agent/engine` reported `level` 2120,
  2076 and 2063 on a day when the fan-out ring was 1920. *A level larger than the ring cannot be a
  measurement of that ring.* The boot-race's 7164 is the same arithmetic from the other end —
  4096 + 3 × 1024 queued chunks — and has no other explanation. Both numbers were quoted in this
  file while the claim they contradict was being written into three source files.

  So 2026-09-04's "changed nothing" reading was correct, and so was 2026-09-05's; the comparison
  was simply between unrelated buffers. `export.py`'s original comment was right for the reason it
  always gave — the lever is the WRITER's cadence.

**What shipped.** The audio path is back to the five-day-proven configuration: 20 ms budget,
target 2048, 40 ms rings. Confirmed after reverting — 322 frames/min, zero capture xruns, zero
output xruns, `CHAIN OK`. What is kept:

* the **cause-split drop counters**, which is the instrument this question lacked for a week;
* **the wait is now BOUNDED by the slack remaining**, not merely refused when there is none. The
  check was a test and the budget came entirely from the output, so a single 40 ms wait could run
  20 ms past the capture's slack. `min(waitms, (g_cap_buf/2 - avail))` needs no new constant and
  measured 0 capture xruns in every configuration that had them. Strictly safer, no downside found.

**Still open, and now the question is sharp.** To have both, the capture slack must exceed the
consumer's cadence *without* letting the tee run a persistent backlog. The untried levers are the
fan-out ring (bigger absorbs the catch-up burst — but it costs real lip-sync latency, unlike the
capture ring, because its consumer drains at real time) and CamillaDSP's `chunksize` (512 halves the
cadence to 10.67 ms, which would fit inside the existing slack — **but 512 was tried and reverted
for audible reasons**, and the recorded objection is conditional on `enable_rate_adjust` being off,
which it no longer is; that makes it a hypothesis worth one listening test rather than a closed door).

⚠️ **Every number above was measured on an IDLE appliance**, because nothing was playing. Trap 8 says
that is a different system and can rank options backwards — it already did so once on this exact
question. None of this is settled until it is measured under programme and heard.

**The instrument exists now — 2026-09-05.** `scripts/tee-drops.py` over `src/corrector/teedrops.py`,
guarded by `tests/test_tee_drops.py` (8 tests). B8 had been measured by hand at least four times,
each a fresh inline `ssh ... journalctl | awk`, and both of this item's wrong answers came from how
the window was taken rather than from the tee. So the three traps are closed by construction and
each guard was watched to go RED on the broken code before being kept:

* the rate is over the window the CALLER states, never the span between the first and last
  reported line — the tee reports on a 10 s tick and only when a counter moved, so first-to-last
  excludes every quiet minute. Broken deliberately: it reported **600/min for a true 10/min**;
* a window under 300 s prints `*** not a result ***` rather than a number (trap 7);
* "no cause recorded" (a pre-split line) is never folded into "cause recorded as zero", because
  that is how a fixed fault reads as absent.

**Hypothesis 4 (the wait budget) is NOT established, and the evidence for it was conditional.**
The uncommitted `linux/antinode-tee.c` change raises the per-consumer wait from two periods (20 ms)
to one full output ring (40 ms), on the strength of a reading that "100% were this wait timing out".
Measured with the new instrument against the deployed build:

| arm | window | `hw:Loopback,0,1` | dominant cause |
|---|---|---|---|
| pre-fix (old binary, today 00:00–09:28) | 9.5 h | **312.1** frames/min | timeout (100%) |
| post-fix (09:28:35–09:33:52) | 5.3 min | **289.6** frames/min | timeout (100%) |
| next run, same source (09:34:20–) | 2.4 min | 28.4 frames/min | **noslack (100%)** |

The 9.5-hour pre-fix arm independently reproduces the five-day figure (312 against 310/min), which
is the first time this quantity has been measured twice and agreed. The post-fix arm is unchanged
within the variance — but it is 5.3 minutes, below the instrument's own threshold, so it is a
sample and not a result.

**What IS newly established, and it undermines the reasoning rather than the change:** the drop
causes are checked in the order absent → noslack → wait, and **noslack pre-empts timeout**. A block
is only ever attributed to `timeout` when the capture backlog sat *below* the bail threshold at that
moment. The two consecutive runs above are the same source, and the capture backlog high-water
differed (1059 vs 1677 of 1920, bail at 960) — and with it the cause flipped from 100% timeout to
100% noslack. So "100% were this wait timing out" was a statement about where the backlog happened
to be riding, not about which fault dominates. **The cause split is real instrumentation and it was
read as more independent than it is.** Fix before drawing anything else from it: count the noslack
pre-emptions separately from "would have timed out anyway", or check the wait first and record the
backlog alongside.

**Every measurement taken on 2026-09-05 is contaminated, and by us.** Seven
`sudo systemctl restart antinode-tee` from this workstation between 09:07 and 09:34:20 — a deploy
cycle, roughly every 5m45s — so no window before 09:34:20 is a single run of a single binary. The
5.3-minute post-fix arm above spans one of them. Recorded because the next session will otherwise
read those numbers as clean.

**And the appliance was playing DIGITAL SILENCE throughout** (`/api/state` capture −101.7 dBFS,
`running: corrected`). Trap 8 says an idle appliance is a different system that can rank options
backwards, and it cost this item a wrong deployment once already. Frames still flow and drops are
still logged under silence, but nothing measured today is comparable to the five-day figure, which
was taken under programme.

**So B8 needs, and does not have, one thing: a long window under real programme on an appliance
nobody is deploying to.** That is the user's call on both counts — exclusive use, and music
playing — which is why this box is still unticked rather than being resolved either way.

### B9. `capture_device` is stored as a card INDEX, and an index is not a name — **OPEN, urgent**

- [x] `devices.stable_device` resolves any device string to `hw:<card name>,<dev>`, and
      `HardwareConfig` applies it on the way **in and out** — so a file written before this existed
      converges the first time anything saves.
- [x] The appliance's own `hardware.json` migrated: `'... (hw:3,0)'` -> `'hw:sndrpihifiberry,0'`,
      with a diff confirming nothing else in the routing changed.
- [x] The second half: `tee.ensure` compares the wanted parameters against what the bus is
      **actually carrying**, not just against the cache file.
- [x] **The empirical index-shift test, run 2026-08-30.** `index=2,3` recreated the exact break —
      loopbacks on 2 and 3, HiFiBerry pushed to 4 — and the appliance came back **playing, on the
      right device, CHAIN OK**. Under identical conditions that morning the bus went to digital
      silence and the engine could not open its capture at all.

          capture_device  'hw:sndrpihifiberry,0'   (a name: the shift did not touch it)
          arbiter         'sndrpihifiberry'         the selected input, correctly
          tee opened      8 ch @ 48000 Hz on the first try, no mismatch warning
          bus params      channels 8, rate 48000

      Restored to `index=2,10` and rebooted again; both layouts verified.

**Found by breaking it.** Adding a second snd-aloop card for UPnP shifted the kernel's card numbers:
the loopbacks took 2 and 3 and the HiFiBerry moved from 3 to 4. `hardware.json` stores

    'snd_rpi_hifiberry_dac8x: HiFiBerry DAC8xADC8x HiFi snd-soc-dummy-dai-0 (hw:3,0)'

so the program input silently repointed at the new loopback. The bus went to digital silence, the
plan started resolving 44100/2 from the wrong device, and `prove-chain` reported the signal path
broken — **and the damage outlived the cause.** The wrong parameters were written into
`~/.corrector/tee.env`, so pinning the indices back and rebooting did NOT fix it: the tee came up
with 2ch/44100 from the poisoned file, pinned the bus at that, and the engine then could not open
its capture at all (`snd_pcm_hw_params_set_channels: Invalid argument`). It took stopping every
holder of a cable and starting them in dependency order to clear.

The immediate damage is contained: `linux/antinode-loopback.conf` pins `index=2,10`, so the
HiFiBerry keeps 3 and Loopback2 sits out of the way of anything that enumerates later.

**But the pin is a workaround for the real fault.** `devices.card_id` exists precisely so that names
get written down instead of numbers, and this is the one place that did not use it. Anything that
adds a sound card does this again — a USB DAC plugged in before boot is enough.

**Two things to fix, and the second is the one that made it expensive:**

1. Store the card NAME. `hw:sndrpihifiberry,0` survives any enumeration order.
2. **A derived cache should not outlive the fact it was derived from.** `tee.env` held parameters
   read off a device that was no longer the right device, and nothing revalidated them against the
   configured capture on the next start. A cache that can be wrong and is never checked is how a
   one-boot fault became a three-reboot one.

**Verified by simulating the shuffle rather than by reasoning.** On the appliance, with `card_id`
poisoned so that an INDEX names a different card and a NAME is untouched — which is exactly what
adding a card does:

    stored today (a NAME) : 'hw:sndrpihifiberry,0'  ->  feeder.wanted() = 'hw:sndrpihifiberry,0'
    what it USED to store : '... (hw:3,0)'          ->  feeder.wanted() = 'hw:Loopback2,0'

The second line is the bug, reproduced. The first is the fix.

**The first attempt at that proof was invalid**, and it is worth recording why: `card_id` was
poisoned for *every* input, so the name form came back wrong too and appeared to prove the fix had
not worked. A stub that breaks more than the thing under test cannot distinguish a fix from a
failure — the poison has to model the actual fault, which here is "indices move, names do not".

**The cache half.** `ensure` returned early whenever `tee.env` already held the wanted parameters,
and that was only safe if the tee had ACTED on them. On 2026-08-30 it had not: it starts before
that code runs, read an older file, and pinned the bus to 2ch/44100 — after which the file and the
bus agreed with each other about nothing, the feeder's plug layer silently converted 8 channels
down to 2 to fit, and the engine could not open its capture at all. Twelve minutes of silence with
every component reporting success. `ensure` now compares against the BUS and says so, naming the
release-and-restart sequence, because repairing it means interrupting the programme and that is not
a thing to do from a start-up path on a guess.

**That guard was wrong first, in this repo's favourite way**: the test called `_bus_disagrees`
directly, which passes on the broken code too, because the defect was that `ensure` never called
it. Same shape as the remap guard earlier the same day. It drives `ensure` now.

**Still open**: the empirical test. Recreating the shuffle proves the whole path rather than the
resolution alone, and it would find any OTHER index-dependent value in one go — but it deliberately
breaks a working appliance, and this one has been down twice today already. Worth doing at a
moment of the user's choosing, not unilaterally.

### B10. `prove-chain` judges the SUB by a full-range threshold — **OPEN, small**

- [x] Two snapshots a second apart: an output is dead only if silent in BOTH. A passage with no
      bass cannot be silent a second later; an unplugged speaker is.

Watched live on 2026-08-30 with music playing, mains against sub:

    in -48.7 | out0 -57.4  out1 -53.8  SUB -94.7
    in -42.2 | out0 -46.2  out1 -47.9  SUB -105.2
    in -37.4 | out0 -43.3  out1 -43.9  SUB -69.8

The sub is working — it swings 35 dB as bass comes and goes — but `OUTPUT_DBFS` is a flat -90, so
bass-light material reads as a dead subwoofer and the tool says CHAIN BROKEN. **This is the same
crying-wolf failure as the narrowed-programme false positive fixed earlier the same day**, and the
same reason it matters: an instrument that fails during normal operation stops being read.

AGENTS.md already names the principle it breaks — *"a band-limited output is never judged by a
full-range measure"* — and `test_align.py` and `test_gain_conservation.py` both guard it in the
design path. The chain prover is the one place that does not.

**Done 2026-09-04, and deliberately NOT by loosening the threshold** — that would have let a
genuinely dead sub pass, which is the one case the check exists for. `checks()` takes an optional
second snapshot and `main` fetches one a second later; an output counts as silent only if it is
silent in both. The second fetch is best-effort, because one snapshot is still a useful answer.

Guarded both ways: a sub quiet in one sample and producing in the next must PASS, and one silent in
both must still FAIL and name the channel. Break-checked by ignoring the second sample.

### B7. After a reboot the appliance played, passed every check, and dropped 5% — **GUARDED 2026-08-30, cause still open**

- [x] A servo watchdog re-locks a running engine whose capture buffer stays far from target.
      **It shipped unable to fire, and was found by an outside audit on 2026-09-04 — see below.**
      Fixed, lifted out of `run()` so it can be driven, and now guarded by four behavioural tests.
- [x] `linux/antinode-remote.service` carries `After=antinode-tee.service` so a base install is
      ordered without `airplay-setup.sh` having run. **This was NOT the fix** — see below.
- [ ] The root cause. Not established, and the watchdog has not yet been seen to fire against the
      real fault.

**Found by doing the thing the user asked for**, not by a test: rebooting the appliance. Everything
said it was healthy. It came back playing in 25 s, the right profile through the right routing with
the right filters, `/agent/snapshot` byte-identical to the pre-reboot capture, `prove-chain.py` four
PASSes, `config-diff` showing only the expected measurement trims.

**And it was dropping about 5% of the stream, continuously.** The only instrument that showed it was
the servo:

| | before the reboot | after it | after restarting the engine |
|---|---|---|---|
| capture buffer level | 2025 | **7164** | 2044 |
| target | 2048 | 2048 | 2048 |
| estimated capture rate | 47936 | **47746** | 47999 |
| tee drops per 10 s tick | (unknown) | **~2400 frames** | ~120 frames |

**The arithmetic is the diagnosis.** 48000 − 47746 = 254 frames a second the engine fails to
consume; the tee was losing about 240 with "consumer not ready". CPU was idle throughout — load
0.11 on two cores, CamillaDSP at 6% of one — so it was never starvation.

**Restarting the ENGINE alone fixed it, and the tee was never touched** — buffer to 2044, drops to
~120 a tick. So whatever it is, it is in the engine's view of the bus and not in the tee.

**A boot race was the first diagnosis and it was WRONG.** It rested on
`grep antinode-tee /etc/systemd/system/antinode-remote.service` returning nothing — a check that
read the unit file and not the **drop-in directory beside it**, where `airplay-setup.sh` has
written `After=antinode-tee.service` plus `Wants=` since 2026-07-29. The units were already ordered
during the reboot that failed. *Grepping one file and concluding something about the effective
configuration is the same error as reading source to answer a runtime question* — `systemctl show
antinode-remote -p After` is the instrument, and it would have answered in one line.

The `feeder` was the next hypothesis and it does not hold either: `run` calls `feeder.ensure` at
line 809 and `_resume_playback` at 851, so the program feeder is already writing before the engine
resumes.

**What is established**, and it is worth separating from what is not:

* after the reboot the servo sat at 7164/47746 for at least several minutes and the tee dropped ~5%;
* restarting `antinode-remote` cleared it completely;
* the services were already ordered, so ordering is not the missing piece;
* the second reboot **did not reproduce it** — the servo locked from the first reading and the
  watchdog never fired. So the fault is intermittent, and calling that reboot a verification of the
  fix was wrong: it verified nothing except that the fault does not happen every time.

**The watchdog is therefore the deliverable, and it targets the SYMPTOM on purpose.** Four
consecutive 5 s cycles with the buffer above 3× target and the engine is stopped, given 1.5 s to
release the fan-out, and resumed. It does not need to know why. For an appliance that is the useful
property — but it has unit tests only, and **nobody has yet watched it fire against the real
fault**. Four strikes and a relative threshold are both deliberate: a servo hunts by design, and
`target_level` moves with the chunk size, so a threshold in frames would be right on one appliance
only.

**The next step, when it recurs**: `/agent/engine` immediately, before restarting anything, and
`journalctl -u antinode-remote -b` from the top — the engine's own startup lines are the one thing
not captured last time.

**What this says about the checks that all passed.** `prove-chain.py` asks whether the config is
right. It has nothing to say about whether the engine is KEEPING UP, and every static check agreed
with it. A chain that is correct and not draining is a state this project had no instrument for
until `/agent/engine` reported the servo — which was added for a different investigation entirely.

**The persistence rule earned itself again.** `pi-deploy.sh` rsyncs source and does not reinstall
units, and the installed unit carries machine-specific substitutions the template does not — copying
the template over it took playback down once before. So the live appliance got a drop-in
(`/etc/systemd/system/antinode-remote.service.d/10-after-tee.conf`) and the repo template carries
the directive for the next install.

### B6. Survives a restart — **DONE 2026-08-29**

- [x] `tests/test_survives_restart.py`, seven tests over the routing, the master level and the
      cards.

`test_engaged.py` covers the engaged profile. Nothing else the appliance owns had an equivalent,
and each has been reported lost at least once.

**What "a restart" had to mean.** Not a subprocess. The interesting failure is not that a file
cannot be read — it is that a value lives only in a module global and is silently reconstructed as
a default. So each test writes through the real store and reads back through the path a FRESH
process uses, re-invoking the loader rather than trusting the global set at import. A test
asserting `remote._VOLUME_DB` after `_save_volume` would pass on an appliance that forgets
everything on boot.

**Two items from the plan were the wrong shape**, which is worth more than the tests:

* **Card gains are not app state.** They live on the card and survive us, so there is nothing to
  persist — the real invariant is that the appliance RE-ASSERTS full scale on start. Tested both
  ways: a card at -18 dB is raised, and a card already at unity is not written to, or this becomes
  an SD-card write on every start (its own rule in CLAUDE.md).
* **There is no `layout` field to survive, by design.** The routing IS the layout — three strips
  with a sub is a 2.1 however it got there. The test asserts the *absence*: a name stored beside
  the routing is a second answer free to drift, which is the shape of "the web remote shows 5.1
  active, the Mac keeps showing 2.1". Guarded because "add a layout field so the UI does not have
  to work it out" is an entirely reasonable-sounding change.

The routing assertions name `device`/`device_channel` per strip rather than comparing objects: a
routing that round-trips its strips and loses only those two looks completely healthy — every strip
present, every crossover right — and plays out of whatever `out` happens to index on whichever card
enumerates first. That is *"it keeps reverting to loopback"*.

Verified by breaking each: dropping `device_channel` on load, narrowing `load()`'s except clause so
a corrupt file raises, making `_save_volume` a no-op, and skipping the card raise. One failure each.

### B11. A chain proof that can be run, not just described — **DONE 2026-08-29**

> Renumbered from `B7` on 2026-09-05. Two items carried each of the IDs `B7` and `B8`, and every
> cross-reference in this file meant the OPEN one — so the completed items yielded the IDs rather
> than the live ones, whose references would all have had to move.

- [x] `scripts/prove-chain.py` over `src/corrector/provechain.py`, guarded by
      `tests/test_prove_chain.py` (11 tests), run against the live appliance.

AGENTS.md section 4 says it in words — *"know how you will prove the WHOLE chain still works, and
run that proof before and after"* — and words get done differently every time, or not at all.

**Built on `/agent/snapshot` (C1) rather than beside it.** One call, no ad-hoc ssh, and the
judgement is a pure function of the payload: `checks(snapshot) -> Report`. That split is what makes
it testable without a Pi, and it means a snapshot captured DURING a fault can be re-judged
afterwards, which no live-only tool can do.

**The comparison is one-directional on purpose.** Intent comes from the ROUTING, artefact from the
ENGINE. Asking the engine what it corrects and then checking that it corrects that proves nothing —
which is exactly how three separate configs shipped with a speaker running uncorrected while every
component reported success.

**`----` is a third verdict, and it is the one that makes the tool usable.** Half the traps here are
quiet instruments read as evidence: `avail_max` is a high-water mark, `snd_pcm_recover`'s silent
flag heals an xrun and tells nobody, an output at -100 dBFS with nothing playing is correct. A
checker calling silence FAIL would cry wolf every time the music is paused — which is most of the
time an agent runs it — and one calling it PASS would report a dead system as healthy. So when
there is no programme, the output checks are not attempted and the report says so.

**Live run, nothing playing:** signal path agrees with the plan; the engine is running; its config
would be accepted; all five corrected speakers have their correction; programme present `----`,
"nothing is playing (loudest input -102 dBFS)". CHAIN OK, exit 0.

Verified by breaking four things: removing the uncorrected-speaker check, treating silence as FAIL,
letting an unreachable appliance read as healthy, and ignoring a silent driven output while
programme plays. One failure each.

**And one break that did not fire, which is the lesson.** The silence-as-FAIL patch first hit the
wrong branch — there are three `Check("programme present", ...)` sites and the naive replace took
the first. The suite stayed green and it looked like the guard was weak, when in fact the guard was
never exercised. **When a deliberate break does not go red, suspect the break before the test:**
confirm the edit landed where it was aimed.

### B12. Re-verify the frame tests now that they run — **DONE 2026-08-29**

> Renumbered from `B8` on 2026-09-05; see the note under B11.

- [x] Coverage confirmed, the crash guard proved, and the signature validator **built**, because it
      did not exist.

**Coverage: complete.** All 8 tabs in `_tab_defs()` are exercised; no `_tab_*` function is
unreachable from it. The only other top-level render surface is
`gui_feat_routing._editor_window`, which has its own frame test.

**The crash guard works.** Injecting `raise TypeError(...)` at the top of `_tab_measure` gives
"the Measure tab died rendering (tab 2.0 / host 2.1): TypeError" — the tab is named, which is the
whole value when a render path takes the window down.

**The signature validator did not exist.** `test_draw_calls_match_the_real_imgui_signatures` says
"checked against the library's own signatures", and AGENTS.md section 5 says the frame tests "run
real frames against fakes that validate against the library's own pybind11 signatures — a
permissive mock passed while the app crashed". Neither was true: `FakeImgui.__getattr__` returned
`def call(*a, **k)`, which accepts any call with any arguments. **The fake WAS the permissive mock
the documentation held it up as the fix for.** Measured by injecting
`imgui.text_disabled("a", "b", "c")` into `_tab_routing` — the suite stayed green.

So it is built now. pybind11 gives every function `(*args, **kwargs)` for `inspect.signature`, so
the real shape has to come from `__doc__`, one line per overload; the parser accepts a call if ANY
overload could take it, and PERMITS anything it cannot parse or does not recognise. All 61 render
tests pass unchanged with validation on, so no production draw call was wrong — the guard was
simply absent. Both halves proved: a wrong arity gives "called with 3 positional ... which no real
overload accepts: text_disabled(fmt)", and the subtler wrong-keyword case gives the same for
`same_line(offset=...)` against `offset_from_start_x`.

**The lesson is about the documentation, not the fake.** AGENTS.md described this guard in detail,
with the bug that motivated it, and was believed — by me, twice, while working next to it. A
capability asserted in a document and absent from the code is worse than an undocumented gap,
because nobody goes looking. Section E1's symptom → invariant → guard index exists for exactly this,
and this entry is evidence it should name `(none)` honestly.

## C. Agent tooling and rules

The measured cost these address: **2421 grep-bearing Bash calls, 607 of them greping for a
`def`-shaped pattern**, `gui_imgui.py` read 253 times across its two paths, and roughly 500 ad-hoc
`ssh antinode.local '...'` diagnostics, most re-deriving the same ground truth with a slightly
different inline script.

### C1. One appliance snapshot — **DONE 2026-08-29**

- [x] `/agent/snapshot` in `remote.py`, guarded by `tests/test_agent_snapshot.py`, deployed to
      `antinode.local` and verified against the running system.

One call returning, compactly and diffably: `hello`; the signal-path `plan` and `plan.verify`; per
engine — running, capture/playback params, config digest, Conv channels, levels; the cards and their
running `hw_params`; tee and feeder state; the arbiter's current bus owner; the engaged profile, the
master volume, the selected layout, and `srcformat`'s current view of the programme. That is exactly
the set an agent currently assembles by hand over five to fifteen ssh round trips at the start of
every investigation. Emitting it as one diffable block also makes "before and after" mechanical
instead of a matter of remembering what you looked at first.

**Three design rules, each verified by breaking it.** It never raises — every section is guarded
independently and a failure is recorded IN its section, because the moment it is most wanted is the
moment something is broken. It carries no timestamp and no uptime. And volatile readings (levels,
the resampler servo) live under `live`, so a structural diff is not drowned in noise. Guards:
reporting the routing's channels instead of the engine's for `conv_channels` goes red; a clock in
the payload goes red; removing one section's `try` goes red.

**Verified on the appliance, not just locally.** Deployed with `ANTINODE_PI_USER=sulka
./linux/pi-deploy.sh`; the whole state came back in 3375 bytes. Two live calls three seconds apart
produced a **zero-line structural diff** while `live` moved on both axes — `playback_peak` shifted
about 0.8 dB and the servo's `capture_rate` moved 48127 → 47999 — which is the diffability property
working, and it could not have been established anywhere but on the running system. `plan.problems`
was empty, the single engine reported `conv_channels [0, 1, 3, 4, 5]` for its five outputs (nothing
uncorrected), and levels sat near −100 dBFS, which is correct: the user confirmed nothing was
playing. A quiet meter was not read as a fault.

#### Found by the instrument on its first live run

Recorded as boxes rather than fixed inline, per this list's own rule.

- [x] **`GetTargetLevel` fails on this engine** — **FIXED 2026-08-29.** It is not implemented by
      CamillaDSP 4.1.3: it answers `{}` with no `result` field, so `_cmd` raised and `_servo_state`
      reported the string `"?: GetTargetLevel: {}"` where a number belongs — an error shaped like a
      value, in the one place three numbers have to be read together. The target was never the
      engine's to give: `export._drift_stanza` writes it into the config as `target_level`, and the
      caller has already fetched that config. Live now: `level 2119, target 2048, capture_rate
      47999` — the ring sits just above target and the servo is trimming down, which is a complete
      picture for the first time. **Ask the artefact that holds the number, not the process that
      happens to be nearby.**
- [x] **The `the bus` link in `plan.describe()` has an empty device** — **FIXED 2026-08-29.** It
      printed `the bus:  @ 48000 Hz S32_LE x8`, a hole where the device belongs, and "which cable
      IS the bus" is exactly the question a link exists to answer. It names both ends now
      (`hw:Loopback,0,0 -> hw:Loopback,1,0`) from `feeder.BUS_WRITE`/`BUS_READ` rather than a fresh
      literal, because the bus is a cable PAIR and naming one end is how "read side or write side"
      gets guessed.

### C2. A read-only permission allowlist — **DONE 2026-08-29**

- [x] `.claude/settings.json` (23 allow, 9 ask) and `.claude/README.md` explaining why each side is
      drawn where it is.

There was no `.claude/` directory in this repo at all. Allowed: reading files, the appliance's
`/agent/*` GET endpoints, the suite, read-only `git`, and a narrow list of `ssh antinode.local`
diagnostics. Asked: deploys, `sudo`, service restarts, `scp`/`rsync`, POSTs and `git push` — anything
that interrupts the user's music or leaves the machine.

**Two decisions worth keeping.** The `ssh` entries name the remote command rather than being a
blanket `ssh antinode.local:*`, because rules are PREFIX matches and a blanket rule would permit
every write to the appliance under a heading that says read-only. And the dangerous operations are
listed explicitly under `ask` rather than merely left out of `allow`, so a later broader rule cannot
quietly swallow them.

**Known limitation.** A prefix rule does not match a quoted remote command, so
`ssh antinode.local 'cat /proc/asound/...'` still prompts while the unquoted form does not. Prefer
the unquoted form; do not widen the rule to cover the quoting. Note also that the settings watcher
only picks up `.claude/` if it existed when the session started, so this takes effect from the next
session.

The real fix is C1: one allowed `/agent/snapshot` call replacing the five to fifteen ad-hoc ssh round
trips this allowlist currently smooths over. When it lands, most of the `ssh` entries here should be
deleted rather than extended.

### C3 and C4. The two commands — **DONE 2026-08-29**

- [x] `.claude/commands/appliance.md` — snapshot plus the rules for reading it.
- [x] `.claude/commands/prove-chain.md` — B11 before and after, with the diff.
- [x] `tests/test_agent_commands.py` guards that both keep naming things that exist.

**The reading rules ARE the command.** Without them `/appliance` is a `curl`. `avail_max` is a
high-water mark, `ps` CPU is a since-boot average, an empty `running` block means idle, a quiet
meter with nothing playing is correct, and a `----` verdict is neither a pass nor a failure. Every
one of those has cost a session here, and every one bites at the moment the output is READ, not at
the moment the documentation is read — so they travel with the numbers.

**Guarded like `test_pi_scripts.py` guards the installers.** A command that names a deleted script
reads as a broken tool rather than a stale reference, and one that curls a renamed endpoint prints
an error the agent then has to diagnose while it was busy diagnosing something else. So: every
`./scripts/…` exists and is executable; every `/agent/…` is actually served (read out of
`remote.py`'s dispatch); the reading rules are still present; and no command contains a write to
the appliance, since both are documented as safe to run while the user is listening.

**Two things the verification caught that review would not have.**

*The endpoint check did not work.* Renaming `/agent/snapshot` to `/agent/snapshot-v2` left the
suite green: the regex `[\w/]+` stops at the hyphen, so it matched the served prefix. Third time on
this branch that a deliberate break failed to go red and the fault was in the break or the test
rather than the code. **When a break does not fail, suspect the test first.**

*The command itself was wrong, and only running it showed that.* The before/after text diff reported
a difference between two runs three seconds apart with nothing changed — the loudest input read
-100 dBFS then -104, and the level sits inside the verdict line. The diff now strips everything
after ` -- `: the verdict is the claim, the detail carries live numbers. A before/after tool that
reports a difference when nothing differs trains its reader to ignore it.

### C5. A generated module map — **DONE 2026-08-29**

- [x] `docs/MAP.md` (433 lines), generated by `scripts/gen-map.py` from
      `src/corrector/repomap.py`, guarded by `tests/test_repo_map.py` (6 tests).

The information was always there — spread across seventy module docstrings and reachable only by
opening seventy files, which is what the 607 `def`-shaped greps were doing the hard way.

**The test is the point, not the map.** `docs/architecture.md` went stale because nothing enforced
it, and AGENTS.md now has to introduce that file with a list of its own errors. A stale map is not
a neutral loss — it is read first, believed, and sends the reader to a module that no longer owns
what it claims. So the generator is the source of truth and the test fails the moment the committed
file drifts. Verified both ways it can drift: adding a module without regenerating, and editing a
single docstring. Both give "run ./scripts/gen-map.py and commit it with the change that moved it".

**Public symbols are in it, deliberately.** "What can I call here" is the question the `def` greps
were actually asking, so a map of one-line summaries would relocate the cost rather than remove it.
Signatures are NOT in it: they change constantly, they would make the diff noisy enough that nobody
regenerates it, and one targeted grep answers a signature question once you know the name.

**The "do not read this whole" list is measured, not opinion.** Anything at or over 1000 lines is
flagged from its actual line count, so a file that gets split stops being flagged and a file that
grows starts. Today: `gui_imgui.py` 3769, `remote.py` 3050, `runtime.py` 1995, `export.py` 1158,
`gui_feat_routing.py` 1136, `design.py` 1093. The first three are also the three most re-read files
in the transcripts (253, 43 and 18 reads).

Linked from CLAUDE.md's instrument table and AGENTS.md's investigation-economy section, since a map
nothing points at is a map nobody opens.

### C6. A live-config diff — **DONE 2026-08-29**

- [x] `scripts/config-diff.py` over `src/corrector/configdiff.py`, guarded by
      `tests/test_config_diff.py` (11 tests), run against the live appliance.

The question CLAUDE.md's opening exists because of, and the one behind *"changing profile no longer
causes the music to pause, so I think the profile is not actually being applied"*. A hot-swap goes
over the websocket and never rewrites `live.yml`, so the file on disk cannot answer it.

**No appliance change was needed.** `/agent/config` has the routing, `/agent/engine` has what each
engine is running, `/agent/snapshot` has which inputs are live. Read-only, so it is safe while the
user is listening — and the item's original plan (compile the expected config and diff it) would
have meant a new endpoint and a restart for no extra truth.

**Most of the work was NOT reporting differences.** Two large legitimate sources of difference are
built into the system, both observed live while writing this:

* the running config is the NARROWED variant — outputs 4 and 5 had empty sends because the
  programme was stereo, and nothing was wrong. A diff that did not know that would report two dead
  speakers every time an album played;
* the compiler FOLDS the measurement's level trims and alignment delays into each strip's own gain
  and delay — the sub was delayed 6.125 ms and the front-left trimmed 0.20 dB with the routing
  asking for neither. Those are reported as notes, because flagging them would bury the real ones
  and hiding them would lose the answer to "why is this speaker quieter".

**Two bugs the live run caught that review would not have.**

*Five false differences on the first run.* It was built against the snapshot's `routing` block,
which is a SUMMARY and omits crossovers — so every main "has a high-pass the routing does not ask
for", when the routing had them all along. **A diff is only as truthful as the completeness of both
sides**, and the incomplete side was the one that looked authoritative. It reads `/agent/config` now.

*The mute check could never have fired.* `/agent/config` spells it `mute` (the dataclass field);
the snapshot summary spells it `muted`; the checker read only `muted`. The test passed because the
FIXTURE happened to use the spelling the code read — a test confirming its own assumption rather
than the behaviour. Both spellings are now accepted and both are asserted.

**And a third break that patched the wrong thing.** The mute regression was first "verified" with a
`python -c` one-liner whose nested quoting mangled a different check, so the wrong test went red and
the guard looked weak. Re-run through a heredoc it fails correctly with `('mute', [])`. That is the
fourth time on this branch — **use a heredoc, and read which test failed, not just that one did.**

### C7. Light-touch hooks — **DONE 2026-08-29**

- [x] `install-path-reminder.py` (`PostToolUse` on `Write|Edit`) — an edit under `linux/` says
      which install path that kind of file needs.
- [x] `suite-reminder.py` (`Stop`) — how many uncommitted changes sit under code.
- [x] Guarded by `tests/test_agent_commands.py`, including that they stay advisory.

Both print and neither blocks. **`todo-guard.py` is the only hook allowed to stop a turn, and a
test now asserts that** — a second blocking hook would make a session unendable for an independent
reason, and these two have a weaker claim anyway: they can see WHAT changed, not whether it was
verified.

The install-path reminder repeats the specific disaster for a `.service` edit, because that one
took playback down: copying a repo unit template over a live unit replaced a working
`--capture hw:Loopback,1,1` with the template's placeholder. `docs/` and `.claude/` are excluded
from the suite reminder deliberately — a test reminder after a documentation edit is noise, and
noise is how a reminder becomes something people stop reading.

**The PostToolUse hook was proved to actually fire**, not just to behave when piped. Writing a file
under `linux/` produced no visible message, which is indistinguishable from the hook not running —
so a sentinel was appended to its command, the write repeated, and the sentinel read back:
`fired 13:01:01`. Removed afterwards. **A hook that emits only a `systemMessage` cannot be verified
from the transcript; use a sentinel or you are trusting it.**

Verified by breaking four things: a wired hook naming a missing script, an advisory hook growing
`decision: block`, the install-path reminder speaking about every file rather than `linux/`, and a
hook raising on malformed stdin instead of exiting 0. One failure each.

### C8. Rules in the always-loaded docs — **DONE 2026-08-29**

- [x] The instrument-selection table, the three habits to drop, the "a passing suite is a claim about
      the runner" rule, and the state-ownership rule are in `CLAUDE.md` and `AGENTS.md`.

Listed so the set is complete, not as outstanding work.

---

## D. Refactoring for comprehensibility

Ordered by how much of the recurring bug surface each removes.

### D1. One owner for the logical -> hardware remap — **DONE 2026-08-29**

- [x] `HardwareConfig.remapped_for_device` is the single place a logical channel becomes a
      hardware one; both compilers use it; guarded in `tests/test_routing_matrix.py`.

~~`LogicalCh` / `HwCh` as distinct types~~ — **the specification was wrong, and this is the useful
part of the item.** `NewType` and type annotations are checked by a type checker, and this
repository has none: no mypy, no pyright, nothing in `pyproject.toml` or in CI. Adding them would
have produced a large diff, the appearance of a guard, and **zero** protection against the bug —
`export.py` would still have compiled and shipped a config with the rears' trims on the subwoofer.
A guard that cannot fail is the thing this whole branch keeps finding.

**What was actually wrong was ownership, not naming.** The rewrite lived in TWO compilers — the
per-card builder in `export.py` and the playback path in `runtime.py` — each with its own copy of
the reasoning and its own `object.__setattr__` smuggling the original channel onto a frozen
dataclass, because the dataclass had no slot for it. That is AGENTS.md's "if you find yourself
fixing the same rule in a second place, consolidate the owners first", and the two drifting is
precisely how a logical-keyed dict got indexed with a hardware number.

So: `lf_source_channel` is a real field with a `logical` property (which closes **D8** too), both
`object.__setattr__` calls are gone, and `remapped_for_device` owns the rewrite. It is deliberately
NOT persisted — a derived value stored beside the routing is a second answer to "which channel is
this" that is free to drift from the first.

**Guarded structurally, because the failure is structural**: a second remap would be locally
correct and still be the bug. The test scans the sources for another `dataclasses.replace(..., out=)`
or any `object.__setattr__`, and fails naming the file.

Verified by breaking four things. A second owner appearing, and the smuggle returning, each trip the
structural guard. Dropping `lf_source_channel` from the remap — the historical bug exactly — turns
**36 cells** of the routing matrix red, and again only on `two-cards` and `reversed-mains`, the
topologies where logical and hardware numbers differ. Letting the artefact leak into `as_dict`
trips its own guard. 1076 pass, and the live appliance still reports its engines matching its
routing.

**If a type checker is ever added**, the runtime-distinct form is the one to reach for — `class
LogicalCh(int)` with `remapped_for_device` refusing a bare int — because that one fails without a
checker too. Naming alone does not.

### D2. One config compiler — **DONE 2026-08-29, by not doing it**

- [x] `tests/test_config_paths.py` (5 tests) records what is actually true and guards it.

~~Collapse the five builders into `compile(intent) -> {device: config}`~~ — **following this
instruction would have reintroduced the worst of the three bugs it was meant to prevent.** Verified,
not argued: making `_reroute_mixer_only` return its build instead of splicing into a copy of the
running config fails both the structural guard AND
`test_a_splice_preserves_every_correction_it_found`.

**There is already one builder.** `_assemble_config` assembles; `build_config` wraps it so
`enforce_rate_adjust` is applied exactly once — its own docstring records that `_assemble_config`
returns from four places and the flag came to be set independently in four, correct in each and
wrong as a whole. `build_device_config`, `camilla._config`, `cli` and `gui` all go through
`build_config`. That consolidation happened long ago.

**The other three are not builders and must never become them.** `_hotswap_pipeline` carries the
RUNNING devices section over untouched, because CamillaDSP only hot-swaps seamlessly when devices
are unchanged — and unchanged devices is also what guarantees no cable is reopened.
`_reroute_mixer_only` replaces the route mixer and nothing else. `_retrim_levels` splices one number
per channel. The last two exist *because* rebuilding was tried: `_hotswap_pipeline` asks
`PLAY.corrections()` for the FIRs and silently returns a config with none when it cannot answer, so
following the programme once stripped the room correction and left bare crossovers.

**Where the wrong instruction came from.** `config_problems`' own docstring says "FIVE independent
paths build a CamillaDSP config". They are five paths that SEND a config; only one builds. A
sentence written to justify a choke point was read as a description of the architecture — by
whoever wrote this item, which was me.

**What was actually missing** was the structural guard, since each path already had a behavioural
test: nothing asserted that no SIXTH path appears, or that the surgical three stay surgical. Now
guarded — one assembler with one wrapper; the splices start from `copy.deepcopy(live)`; the hot-swap
keeps the running devices section; and `replaces_processing=True`, which switches the non-regression
check OFF, may not spread beyond the measurement paths.

**Two of these guards were wrong before they were right**, both from scanning source badly. The
first asserted the splices never call the builder — but `_reroute_mixer_only` legitimately builds a
throwaway to extract a correctly-compiled route mixer, and it is the RETURN that matters, not the
call. The second read docstrings as code and counted a backticked mention in `camilla.py` as a
third `replaces_processing` caller; it strips literals with `ast` now — except the check that is
looking FOR a string literal, which must read the raw source. **Different question, different
instrument** — the same mistake in miniature as reading a source to answer a runtime question.

### D3. `Playback` becomes a command — **DONE 2026-08-30, and testing the GOAL found three gaps, not one**

- [x] The rate is overlaid from the appliance's routing like every other routing-derived field,
      deployed and chain-proved.
- [x] The user gave the spec, 2026-08-30: *"I can shut down the mac, reboot the Pi and keep
      hearing the calibrated audio."* Tested as a PROPERTY in `tests/test_appliance_stands_alone.py`
      — does the appliance alone produce the same engine configuration? — and that found **three**
      fields the desktop owned, where the item recorded one.
- [x] `cap` (modal decay shaping) — the serious one. Read off the profile now, threaded to the
      engine, and remapped to the card's channels.
- [x] `makeup_db` — persisted on the appliance beside the master volume.
- [x] `bass` — a false entry: `runtime_local` clears it whenever a routing is present, so it is
      inert on the appliance by construction.

~~"the desktop still composes fifteen fields and sends the lot; the other fourteen have not been
fixed"~~ — **measured, and wrong.** What the desktop actually sends on `/api/start`, captured from
the real path:

| field | who owns it now |
|---|---|
| `firs`, `channel_gains`, `channel_delays`, `cap`, `profile`, `mode`, `bass`, `lf` | the DESIGN — the desktop legitimately produces these and must send them |
| `capture`, `output` | forced empty for a remote target, then overlaid |
| `hw`, `n_channels`, `in_channels` | **persisted** by `/api/start` (`put_config`) then **overlaid** from the appliance's own routing |
| `volume` | not sent at all; the desktop adopts, and `_restore_volume()` re-asserts the appliance's after every start |
| `fs` | **was the desktop's** — the one real gap, fixed here |
| `loudness`, `makeup_db` | still the desktop's — see below |
| `capture_loopback` | a Windows desktop flag, inert on the appliance |

`/api/start` already persists the incoming routing and then plays from what is persisted, and
`_correction_gaps` refuses a correction that does not cover the routing. The appliance is already
the owner of its own system. The item was written from the shape of the bug reports rather than
from the code, and the code had moved.

**The one real gap.** `_overlay_current_routing` replaced `pb["hw"]` with the appliance's routing
and took the devices, capture and channel counts from it — but not the RATE. So `cfg.fs` downstream
was the appliance's while `pb["fs"]` stayed the desktop's, and `LocalRuntime.start` uses `pb.fs` for
the engine and for writing the LF drives. They agree at 48000 today, which is why nothing had
noticed; a field that is both machines' is the bug whether or not they currently differ, and it
would have diverged silently the first time either changed. One line, guarded, deployed, and the
chain proved identical before and after.

**What is left needs a decision, not a refactor.** `loudness` and `makeup_db` travel with the
request. The design note in `_play` says the split deliberately: *"the profile owns the CORRECTION
(filters, delays, loudness, LF mode control); hardware.json owns the SYSTEM"* — so loudness
arriving with the correction is arguably correct, and `makeup_db` is part of that correction's
level. Making the appliance own them instead means persisting them there and would change what
plays when the two disagree. **That is an audible change on the user's system and theirs to call.**

**Testing the goal beat testing the fields.** The item named `loudness` and `makeup_db`. Asserting
the actual property — *the appliance alone must build the same config* — turned up `cap` as well,
and `cap` was the one that mattered.

**The modal decay shaping was never applied by any fresh start, on any machine.**
`export.build_config` has taken `cap_sections` since it was written; only `_hotswap_pipeline` and
the measurement path ever supplied it. `Camilla._config` did not, so every boot resume, every
profile change and every desktop `/api/start` built a config with no shaping at all — while
`Playback.cap` carried the coefficients the whole way and was dropped at the last step.

Found on the appliance, not by reading: its engaged profile's `meta.json` carries a section for a
**68.15 Hz mode with T60 0.517 s, targeted to 0.25 s**, and `/agent/engine` showed the sub's chain
as `corr, lp, dly, volume, limiter`. No `cap` filter anywhere. It reads `cap_3_0, corr_3, lp_3,
dly_3, volume, limiter` now.

**And then it landed on the wrong speaker, which is the older fault in this repo.** `cap` is keyed
by LOGICAL channel; the compiler keys filters by the CARD's channel. On this appliance the sub is
logical 4 and hardware 3 (`device_channel`), so the first deploy put the sub's 68 Hz section on
hardware 4 — a rear whose mixer row is `[]`. Caught within a minute by reading `/agent/engine` and
noticing `cap_4_0` on a channel with an empty route. `runtime_local` already carried a comment
about exactly this happening to the level trims; **adding a second logical-keyed dict and remapping
only the first is how that comment came to exist, and it is how it nearly happened again.**

**The guard for it was wrong first, too, and in this repo's most expensive way.** The first version
asserted that remapping a dict remaps it — true of the broken code as well, since the defect was
that nobody called the remap. It drives the real `LocalRuntime.start` with a recording engine now,
and goes red on the exact line that shipped.

**`makeup_db` lives in `volume.json` beside the master level**, because it is the same kind of fact
and lands in the same place: `export` builds the volume filter at `volume_db + makeup_db`. A
desktop `/api/start` persists what it carries — pressing play is deliberate, and rendering a view
sends no `/api/start`, so this cannot fire from drawing a frame. Unlike the master volume it is not
re-asserted after start: makeup is baked in at config-build time, so it has to be right when the
config is built. `_save_volume(db)` with no makeup argument keeps the stored one, or every knob
detent would silently zero it — guarded.

**`loudness` needed nothing.** `_play` already read it off the profile. Half the item was untrue
before it was written, and checking beat assuming.

**Survives a real power cycle.** Rebooted twice on 2026-08-30 with the Mac uninvolved: the engine
config comes back byte-identical, `cap_3_0` included. The first of those reboots is what found B7.

**Not verified: the sound.** `cap_3_0` is in the chain with the right coefficients on the right
speaker, the chain proves and `config-diff` shows only the expected measurement trims. Nobody has
listened. It is a 68 Hz decay section on the subwoofer, so what it should sound like is bass that
stops sooner — and if anything sounds wrong, `git revert` of this commit restores exactly what was
playing before.

### D4. Split `remote.py` — **the page extracted; the blocker REMOVED 2026-08-29; the split itself still open**

- [x] The 13 kB embedded web page is now `src/corrector/assets/remote.html`. 3050 -> 2834 lines,
      byte-identical, deployed and verified from the appliance.
- [x] **The prerequisite is done: `src/corrector/service_state.py`.** The fifteen rebindable
      globals are fields on one slotted `ServiceState`, and `remote.py` now has **zero** `global`
      statements — the same property that made D5 safe.
- [x] **Stage 1 of the code split: the three leaf clusters are out.** `remote_volume.py` (193),
      `remote_profiles.py` (127), `remote_telemetry.py` (282), plus `service_engine.py` (19) for
      the shared `CAM`/`PLAY`. `remote.py` 2781 -> 2308 lines.
- [x] **Stage 2: the split is done.** `remote_base` (56), `remote_play` (556), `remote_srcfmt`
      (117), `remote_measure` (554), `remote_agent` (206). `remote.py` is 927 lines -- the HTTP
      handler, the run loop and the page -- down from 3050 before any of this started.

**What the blocker was.** `remote.py` had **15 module-level names rebound from inside functions**
via `global`: `_CAPTURE`, `_VOLUME_DB`, `_WANT_PLAYBACK`, `_FORMAT`, `_FORMAT_ACTIVE`,
`_FORMAT_AT`, `_TAP`, `_TAP_CLIENTS`, `_TAP_CAPTURE`, `_BUS`, `_KNOB`, `_PLAYBACK`, `_PORT`,
`_PRE_MUTE_DB`, `_RT`.

In Python, `from .other import _VOLUME_DB` binds a **copy**. Rebinding it in one module leaves every
other module holding the old value, and nothing raises — the appliance keeps playing with a stale
master level, a stale format tracker, a stale tap-client count. **That is this project's signature
failure exactly**: a value with two owners that silently diverge. Splitting these across module
boundaries would have manufactured fifteen new instances of it in the service that runs the user's
stereo. An object, by contrast, is shared by **reference**: `STATE.volume_db` is one slot from
every module that can see `STATE`.

**`slots=True` is the part that is not tidiness.** Without it, `STATE.volume_bd = -20` succeeds,
creates a sixteenth piece of state that one writer updates and no reader ever sees, and the
appliance plays at the old level — the same bug, reintroduced by a typo. Slotted, that line raises
where it is written. Guarded by
`test_config_paths.py::test_a_typo_on_the_shared_state_raises_rather_than_inventing_a_field`.

**`service_state.py` imports nothing from the package**, and that is guarded too. It is imported by
everything a split `remote.py` would become, so a dependency on `plat`, `store` or `camilla` would
make the import order load-bearing. The one platform-dependent default — `capture`, which is
`plat.default_loopback_capture()` — is therefore filled in by `remote.py` at import, and
`volume_db` likewise from `volume.json`. Both are the *only* two module-level `STATE.` assignments
left in `remote.py`; everything else starts at the default declared beside its documentation.

**How the move was made verifiable.** Not by reading: the 15 names were found with `ast` (`Global`
nodes), and the rewrite was a word-boundary substitution whose per-name site count was printed and
checked — 109 sites. The old names then had to be **absent** from the module, which is a stronger
check than the new ones being present: a half-done rename leaves a module global that still
resolves, so nothing raises until the one path that reads it runs. `remote.py` 2833 → 2781 lines.

**The field comments moved with the fields, deliberately.** Each of those globals carried a `#:`
block recording the fault that made it not-a-constant — the volume that jumped to unity on
respawn, the capture hardcoded to a macOS-only device, the watchdog's `want_playback`. Those are
now the field docs in `service_state.py`, which is where the next reader meets the value.

**Verified against the running appliance**, not the source: 1097 pass; deployed; chain verdicts
identical before and after; `config-diff` byte-identical; and the state itself round-tripped a
restart — `STATE.volume_db` came back as −4.5 dB matching `volume.json`, with the engaged profile
and `want_playback` intact. A refactor of the state that forgets a value looks exactly like this
one if you only run the suite.

**Three break-checks, all watched to go red**: a reintroduced `global _KNOB`; `slots=True` removed;
a package import added to `service_state.py`.

**What was safe, and was done.** The page crossed no shared state at all. It is HTML, CSS and
JavaScript, and as a file an editor treats it as such — a diff to the page stops being a diff to
the service.

**One wrong turn, recorded.** The first version kept `PAGE` as a lazy proxy object implementing
`encode`, `__str__` and `__len__`, to avoid a disk read at import. Wrong twice: this module already
reads `volume.json` at import, so the read is not novel — and a proxy that implements *some* of
`str` breaks the first caller using a method nobody thought of, which happened immediately
(`test_the_live_spectrum_is_readable` went `AttributeError`). **A thing that is almost a string is
worse than the string.** It is a plain `str` read once at import now.

**Verified end to end.** Byte-identical to the original literal by sha256; served from the
appliance after a deploy and `cmp`-identical to the file; chain verdicts unchanged before and
after; the running engines still match the routing. (13697 bytes on disk against 13695 characters —
two non-ASCII characters, not a discrepancy.) Guarded so the page stays a file, stays out of
`remote.py`, and stays listed in `package-data` — a data file missing from `package-data` is
present in the checkout and absent on the appliance.

**Stage 1, and why these three.** The whole call graph of `remote.py` was checked for cycles
first (Tarjan over the top-level definitions): **there are none** — with the globals gone it is a
DAG, which is what turned "a redesign" into "a move". Three clusters depend on nothing else in the
module at all: the master level and its knob, the saved profiles, and the telemetry the appliance
reports while it plays. Those went first because a leaf cannot form a cycle however it is placed.

**Proved a move, not a rewrite.** All 89 top-level definitions were compared by `ast.dump` between
the original file and the union of the five resulting ones: 89 before, 89 after, **none altered,
none lost, none duplicated**. Same technique as D5, and the same reason — a split that quietly
reformats while it moves cannot be told from one that changes behaviour.

**`CAM` and `PLAY` had to move too**, into `service_engine.py`. All three clusters need the engine,
and the cheap way for a new module to get one is to build one — which would be a second opinion
about what the appliance is playing, held by a module nobody thinks to look at. It is separate from
`service_state.py` because that one deliberately imports nothing from the package; this is the same
rule one layer up. Guarded: the package may contain exactly one `PlaybackService(...)`.

**A false positive, caught by the guard failing on correct code.** The facade guard scans for every
`remote.X` a caller uses, and reported `get_profile`, `profiles` and `transport` missing. They were
never on the module: `tests/test_runtime.py` binds a local named `remote` to a `RemoteRuntime`, so
`remote.profiles()` there is a method call. **Fifth time on this branch that a scan has matched on
the NAME rather than on what the name is bound to** — and the first four were all prose, so this is
the same lesson in a new hat: `ast` knowing it is an `Attribute` is not enough, it has to know the
scope too. The guard now skips any function that rebinds `remote`.

**Stage 2's layering, measured.** Three clusters remain entangled, and the edges are few enough to
name: `play -> measure` is only `_local` (3 sites) and `srcfmt -> measure` only `_measuring`, so
both dissolve if those two move to a shared base. That leaves `play <-> srcfmt`: `_play` and
`_resume_playback` call `_format_forget` (7 lines, and all it does is reset `STATE` fields — it
wants to be a method on `ServiceState`), and `_follow_programme_format` calls
`_reroute_mixer_only`. With `_format_forget` on `STATE`, the order becomes base -> play -> srcfmt ->
measure and the cycle is gone. **Not attempted in the same commit as stage 1 on purpose**: each
stage is separately deployable and separately chain-proved, and this is the service running the
user's stereo.

**Verified against the appliance**, not the source: 1100 pass; deployed; chain verdicts and
`config-diff` identical to the pre-refactor baseline; and each moved cluster answered from the
RUNNING service — the engaged profile from `remote_profiles`, `volume_db` -4.5 matching
`volume.json` from `remote_volume`, the servo and input levels from `remote_telemetry`.

**Stage 2, and the one cycle that had to be designed away.** `_local` and `_measuring` moved down
into `remote_base` — two names, and they were two of the three cycles. The third was real:
`_play`/`_resume_playback` called `_format_forget`, and `_follow_programme_format` called
`_reroute_mixer_only`. `_format_forget` is now `ServiceState.forget_format()`, which is where it
belonged anyway: it sets one field of `STATE` and nothing else. **That is the difference between a
cycle you break by shuffling imports and one you break by putting a thing where it lives.** With it
moved, the order is base -> play -> srcfmt -> measure -> agent -> server, and Tarjan finds nothing.

All 57 remaining definitions again compared by `ast.dump`: none altered, none lost, none duplicated.

**The split is invisible to callers and NOT invisible to tests, and that distinction cost the most
time here.** `remote.py` re-exports everything, so production code never moved. But
`monkeypatch.setattr(remote, "_resume_playback", stub)` rebinds the FACADE's copy, while
`rebind_engines` — now in `remote_play` — calls its own module-level name and never sees it. Ten
tests failed that way. **The eleventh did not**: `test_service.py`'s output-preference test patched
`remote._outputs` and went on passing, exercising the real enumeration with an unused stub beside
it. It was found by the guard written for the class, not by the suite.

That guard is `test_no_test_patches_a_name_remote_only_re_exports`. The rule it encodes: **patch the
module that CALLS the function.** Usually that is the one that defines it; for `snapshot`, which
imports its helpers into `remote_agent`, it is `remote_agent`.

**A second trap, guarded the same way.** Four guards scan the service's SOURCE — every playback path
forgets the cached routing belief, a splice starts from the running config, only the engine's
builder configures a resampler. After a split, `inspect.getsource(remote)` still succeeds, still
returns real source, and now covers a ninth of the service. That is the 325-of-766 failure in
miniature. `tests/split_modules.py` names every module once and
`test_every_service_module_is_named_in_the_source_scan_list` fails when a new `remote_*.py` is not
in it.

**Sixth prose false-positive on this branch**: the async-resampler guard went red on correct code
because `remote_base.py` and `remote_measure.py` each mention `AsyncSinc` in a `#` comment about the
servo. It stripped docstrings but not comments. It uses the `ast` code-only helper now.

**Verified**: 1104 pass; deployed; chain and `config-diff` identical; each layer answered from the
running service.

### D5. Split `runtime.py` — **DONE 2026-08-29**

- [x] 1984 lines -> four modules: `runtime_types` (473), `runtime_local` (520),
      `runtime_remote` (507), and `runtime.py` (548) as the facade plus the measurement flow.

**Safe where D4 was not, and the difference is measurable.** `remote.py` has 15 module-level names
rebound from inside functions; `runtime.py` has **zero**. That is the whole risk assessment: with no
rebindable globals there is no state to diverge across a module boundary, so the split is a move
rather than a redesign. Measured before touching anything, not assumed.

**Verbatim, and proved so.** Every one of the 26 top-level definitions was compared by `ast.dump`
between the original file and the union of the four new ones: 26 before, 26 after, **none altered**.
A split that "moves" code while quietly reformatting it cannot be told from one that changes
behaviour.

**A facade, deliberately.** Every caller says `from .runtime import X`, and they still can — a
refactor that made seventy call sites move would be a rename dressed up as a refactor. Guarded by
reading what the sources actually import (via `ast`) and checking the facade still exports all of
it, so a new call site is covered the day it is written. And a second guard asserts none of the four
modules grows a rebindable global, or the split quietly becomes D4's problem.

**Two things caught in the doing.** `_safe_size` is used by BOTH runtimes — the dependency scan that
cleared the split had only checked the DTOs and the free functions, so it went to `runtime_remote`
and `LocalRuntime` broke with a `NameError`. Caught by the suite immediately; it lives with the
shared vocabulary now. And the facade guard failed on a clean tree because its regex matched
`runtime.py`'s own comment quoting the phrase `from .runtime import X` — reporting `and` as a
missing export. **Third time on this branch that scanning source with a regex has found prose.** It
parses now. The parser knows the difference between an import and a mention of one.

Deployed and chain-proved: verdicts identical before and after, the running engines still match the
routing, `/agent/hello` answering. 1085 pass.

### D6. Split `gui_imgui.py` — **DONE 2026-08-29; the reason it was refused was a measurement error**

- [x] Measured for a split, found to have no clean seam, and the finding recorded in the module's
      own docstring where the next reader meets it.
- [x] `gui_plots.py` (465) — the plotting and graph-computation cluster.
- [x] `gui_data.py` (443) — signatures, design settings, the stored alignment, the suite axes.
- [x] `gui_hardware.py` (303) — cards, their channels, and what each driver can take.
      All three moved verbatim, all three proved by `ast.dump`, and each group measured to have
      **zero edges out** before it was touched.
- [x] `gui_workers.py` (2029) — all 46 of them, and the three-function cycle with them, where it
      is ordinary code rather than an obstacle. `_apply_settings`, `_save_settings` and
      `_refresh_store` went to `gui_data`, being stored facts rather than work.
- [x] **`gui_imgui.py` is 851 lines**: the frame, the tab dispatch, the chrome, `run`,
      `play_headless`, `_restore_session`, and the `__getattr__` that ties the package together.
      From 3795. Every definition in every stage moved verbatim, proved by `ast.dump`.
- [ ] Optional now, and **needs a decision, not a refactor**: `_apply_profile` spawns
      `_bg(_rebuild_worker, ...)` in violation of its own docstring. Cutting that edge means the
      four callers each decide — and one of them is `_camilla_worker`, which must not, so playing a
      stale profile from the transport path would stop auto-regenerating. See below.

**The recorded prerequisite was wrong, and the way it was wrong is the point.** This item said the
graph-computation cluster "is mutually recursive with the workers: it needs `_design_worker` and is
called by eleven functions, one of which is `_design_worker`". Measured scope-aware, none of the
four calls `_design_worker` — they are leaves, called BY workers. The earlier analysis matched on
the NAME `_design_worker`, which those functions mention as an attribute holder
(`_design_worker.corrections`), not as a call.

Re-deriving it naively produced a different wrong answer: a six-function cycle including `gui` and
`run`. The edge into `run` was `run = t.running`, a LOCAL in `_camilla_worker` shadowing the
module-level function. **Seventh name-versus-binding false positive on this branch**, and this one
had been believed for long enough to be written into the plan as a reason not to act.

`scripts/callgraph.py` is that measurement as a command, `symtable`-based like
`undefined-names.py`. **A split refused on a measurement that was never scoped is a split refused
for no reason** — a more expensive mistake than doing it badly, because nobody revisits it.

**The seam was already built and never used.** `gui_imgui.__getattr__` has named `gui_plots`,
`gui_workers` and `gui_data` since the feature tabs were extracted, and resolves any name it does
not define by searching those modules at ACCESS time. So `gui_imgui._styled_plot` and every
`from .gui_imgui import _styled_plot` in a `gui_feat_*` tab kept working with **nothing
re-exported**. Three modules designed, none created.

**A lazy import is a note saying the layering is wrong.** `gui_plots` needed `targets_name` and
`_AUTOSAVE`, which lived only in `gui_imgui`, so for one commit it reached back into it inside the
functions — safe, documented, and still a smell. The next module out, `gui_data`, is where a fact
about what is stored belongs, and both became plain imports. Paying that off immediately is cheaper
than the comment explaining it.

**The facade-patching guard, extended to the GUI, and then narrowed twice.** `gui_hardware` broke
`test_tune.py`'s LF-sources test, which patched `gui_imgui.engine_routing` while
`_lf_source_channels` — newly next door — went on reading its own. Same trap as the service split.
But the first version of the extended guard flagged five sites that were **correct**: `gui_core`
re-exports `RT` into `gui_imgui` deliberately, and `test_align.py` patches BOTH. Two refinements
followed, and each is a claim worth stating:

1. A facade patch only misfires when the OWNING module calls the name ITSELF — then the stub
   changes some callers and not others, which is worse than changing none.
2. A test that patches the owner as well is the careful form, not the trap.

**A noisy guard gets deleted**, so a guard that cannot tell those apart is worth less than no guard.

**Then it was widened once more, and that one matters most.** The `gui_workers` stage broke seven
tests, and the last was in `test_no_write_on_render.py` — the file that guards the bug class the
user has reported six times. It said `from corrector import gui_imgui as g` and then
`monkeypatch.setattr(g, "_apply_profile", ...)`, and the guard matched on the literal module name
and walked past it. **A guard that can be evaded by `as` is a guard about spelling.** It resolves
import aliases now.

**The seven tests that broke were the same two classes, every time**: a scan pinned to a filename,
or a patch aimed at a facade. `test_runtime.py::test_gui_goes_through_the_runtime` had already been
widened once by hand — from `gui_imgui.py` to `gui_imgui.py` plus `gui_core.py` — and went red
again the moment `_set_engine_host` moved a third time. **Naming files is the losing move**; it now
names the package and the list lives in `tests/split_modules.py`. `test_state_ownership.py`, which
guards the most-reported bug class in this repository, followed `_save_settings` the same way.

**And the module-list guard earned itself on the very next commit.** `test_every_service_module_is_named_in_the
_source_scan_list` went red the moment `gui_data.py` existed and was not listed — written two
commits earlier, for exactly this, and it did not need anyone to remember.

**One thing `__getattr__` cannot do**, learned by trying: it answers attribute access on the module,
not a global lookup from inside it. `_design_worker` calls `_etc` and `_fill_seat_graphs` as bare
names, so `gui_imgui` imports the moved names back by name. That is a real import and would be a
cycle — except `gui_plots` imports nothing from `gui_imgui` at load time; its two references reach
back lazily, inside the functions, which is exactly the reasoning `__getattr__`'s own docstring
gives.

**And the same blind guard, a second time.** `test_align.py::test_one_owner_for_the_display
_reference` scanned `inspect.getsource(gui_imgui)` and would have gone green while looking at a
module containing none of the curve paths it is about. It was caught only because the identical
trap in the service split had already produced `tests/split_modules.py` and a red test for it a few
commits earlier. Both module lists live there now, and both are guarded.

**The cycle does not block `gui_workers`, and that is the second thing this item was wrong about.**
A cycle only obstructs a split if its members must land in DIFFERENT modules. All three are
workers: `_camilla_worker` is the transport worker, `_rebuild_worker` regenerates a stale profile,
and `_apply_profile` is the state update both of them and the profile buttons share. In
`gui_workers` together, the cycle is ordinary code that happens to call in a ring — it needs no
import ordering, no lazy import and no redesign. **What blocks `gui_workers` is its size and the
small app-shell helpers it leans on** (`_refresh_store`, `_save_settings`, `_apply_settings`,
`_apply_volume`, `_stop_spectrum`), which want a home below it first.

**Which edge to cut anyway, if the three are ever separated.** `_apply_profile`'s own docstring already says
what it should be: *"Pure state update - no threading/status side effects."* It is not — it spawns
`_bg(_rebuild_worker, name)` when the profile is stale. Removing that edge restores the stated
contract and leaves a chain (`_rebuild_worker` -> `_camilla_worker` -> `_apply_profile`). **It is
not free**: the four callers would each have to decide whether to rebuild, and one of them IS
`_camilla_worker`, so it must not — which means playing a stale profile from the transport path
would stop auto-regenerating. That is a behaviour change on the desktop and wants deciding, not
assuming.

**The numbers.** 109 top-level functions, one rebindable global — so unlike `remote.py` (D4) the
obstacle is not shared state. It is entanglement:

* the 29 `*_worker` functions reference **47** names defined in `gui_imgui` and available from
  nowhere else — not one of them is in `gui_core`;
* the graph-computation cluster (`_compute_fr`, `_populate_graphs`, `_fill_seat_graphs`,
  `_result_from_ba`, 359 lines) is **mutually recursive with the workers**: it needs `_design_worker`
  and is called by eleven functions, one of which is `_design_worker`;
* 55 functions are genuine leaves (1013 lines) but scattered across concerns, so gathering them
  produces a module named for what it is not. "gui_helpers" is a line count, not an owner.

**Why that rules the split out rather than merely making it hard.** The options are a cycle managed
by import ordering — in a codebase whose signature failure is two owners diverging — or rewriting
1349 lines of worker bodies to use qualified names, which destroys the property that made D5
verifiable: every definition moved *verbatim*, proved by `ast.dump`. A split you cannot prove is a
move is a split you cannot trust.

**`runtime.py` split cleanly because it had the shape**: three parts sharing a vocabulary and no
module-level state. This one does not, and the coherent boundary it did have — the tabs — was
extracted long ago into `gui_feat_*`.

**What was delivered instead.** The measurement lives in the module docstring, in this repository's
own register: what is in the file, why it is one file, and what would have to change first. That is
where someone opening it will actually meet it — `docs/MAP.md` cannot help much here, because
almost every symbol in this module is private and the map lists public ones.

**What was NOT verified, plainly.** 1106 tests pass, every definition was proved verbatim by
`ast.dump`, the whole package passes the undefined-name scan, all eight tabs still resolve through
the dispatch, and the frozen build's own selftest runs. **Nobody has opened the window.** The
desktop needs a display and this was done headlessly, so "the app still launches and draws" is
untested — the most likely residue is an import-time failure on a path no test imports, or a tab
that raises on first render. Worth one launch before trusting it.

### D7. Split `U` by ownership — **NOT DONE, and the reasoning is the deliverable**

- [ ] Still not worth the rename. D3 is done, and what it delivered instead is the pattern:
      **`makeup` now behaves the way a `U.appliance` mirror was supposed to make everything
      behave** — the appliance stores it, `Transport` reports it, the desktop reflects it and
      writes only on a deliberate edit. That is enforcement by contract rather than by namespace,
      and it took one field's worth of work rather than a 153-field rename.

~~`U.desktop`, `U.view`, `U.appliance`, the last a read-only mirror~~ — the same trap as D1's
`NewType`. Renaming attributes across a 3768-line module and eight feature modules changes where
values live and nothing about what may read them: `U.appliance.volume` is exactly as assignable as
`U.volume` unless something refuses the write. It would be a very large diff, a plausible-looking
guard, and no protection.

**The protective form already exists**, and it is behavioural rather than structural: B3's
key-classification test makes every persisted key declare which machine owns it and lets the debt
list only shrink, and `test_no_write_on_render.py` renders every tab against an appliance that
disagrees on every shared field and fails on any POST. Those two catch the actual bug — a value
travelling — which a namespace split does not.

**If it is done, do it enforceably**: `U.appliance` as an object whose `__setattr__` raises, so a
line that writes to the mirror fails when it runs rather than when someone reads the diff. That is
worth having; the rename alone is not.

**D3 answered this by doing it one field at a time, which is the better shape.** `volume` and now
`makeup` both work the way a read-only `U.appliance` was meant to force: the appliance stores the
value, `Transport` reports it, the desktop REFLECTS it while the control is idle, and writes only
on a real edit. Nothing about that needed a namespace — it needed the engine to be asked.

The six still on `test_state_ownership.APPLIANCE_FACTS_STILL_ON_THE_DESKTOP` (`layout`,
`n_channels`, `loudness`, `loudness_ref`, `play_mode`, `active_profile`) each want the same
treatment, and the debt list may only shrink. **Do them one at a time in that pattern; the rename
buys nothing that the reflect-and-adopt contract does not already buy, and `U` is 153 fields.**

### D8. Make `lf_source_channel` a real field — **DONE 2026-08-29**

- [x] Done as part of D1: a real field with a `logical` property, both `object.__setattr__` calls
      removed, excluded from the persisted routing.

### D9. `docs/architecture.md` — **DONE 2026-08-29**

- [x] The stale parts corrected, the part that will re-stale replaced by a pointer to the generated
      map, and a guard so no document can name a module that does not exist.

**How stale it was, measured.** Its hand-written source-layout table named **2 modules that no
longer exist** and omitted **30 that do** — every `gui_feat_*` tab, `devices.py`, `playback.py`, the
whole loopback-tee path. Its testing section still said "each file is also directly runnable", which
is exactly the property that silently ran 441 of 766 tests. And its process topology still asserted
"exactly one `Camilla` instance per process", which multi-card support superseded.

**The listing is gone rather than fixed.** A hand-written module table re-stales the week after it
is corrected; `docs/MAP.md` is generated and guarded, so §3 now points at it and keeps only what a
generated listing cannot say — the groupings that carry meaning, and the pointer to AGENTS.md §2 for
the audio path.

**Guarded**: no document may name a `*.py` that does not exist, with a short allowlist for the two
legitimate exceptions — `alsamerge.py`, which really existed and whose *removal* `backlog.md`
records, and `freqpoles.py`, which belongs to DRC and is discussed in `from-drc.md` as a thing
learned from. A post-mortem that cannot name the module it is about is not a post-mortem, so the
guard catches typos and renames rather than forbidding history.

**The finding that matters most.** §6 already contained this rule, in these words: *"Never grep for
an identifier that appears in your own docstrings. Check the call via AST, or strip comments first.
(Five false-positive tests in one session.)"* It was written down, in a file AGENTS.md warns is
stale — so nobody reads it — and the same lesson was paid for **four more times on this branch
alone**. It is now habit 4 in CLAUDE.md, which is loaded every session.

**That is the general argument for E1.** A rule in a document nobody opens is not a rule, and a
document introduced with a list of its own errors is a document nobody opens.

### D10. `scripts/undefined-names.py` — an instrument the split paid for immediately

- [x] Added, guarded over the whole package by
      `test_config_paths.py::test_no_module_uses_a_name_it_never_binds`.

Splitting `remote.py` meant checking each new module for names it used but did not bind. Written as
a throwaway, it found **three live bugs on paths the 1104-test suite never drove**:

| where | what | what it actually did |
|---|---|---|
| `_follow_programme_format` | `sorted(active)`, no `active` in scope | every successful format change raised into `run`'s bare `except`; the re-route happened and the appliance never said what it switched to |
| `_save_autosave_profile` | `"filter_sig": sig`, never computed | the whole body raised into its own bare `except`, so **the autosave never ran** — the on-the-fly correction it exists to preserve was lost on quit anyway |
| `runtime_remote.py` | `import base64` lost in D5 | **measuring the room from the desktop returned no impulse responses**, with the message "could not decode impulse responses: name 'base64' is not defined" |

The third was introduced on this branch, by me, five commits earlier — which is the strongest
argument for the instrument that could be made. Reproduced against the live appliance in one call,
before and after.

**Why none of them is visible in a code read.** Each undefined name looks exactly like a local
assigned a few lines up under a different spelling — `want` vs `active`, `sig` computed at the two
sibling call sites but not this one. And a **bare `except` turns each from a crash into silence**,
which is why they lived so long. The fix is the name in all three cases; the swallowing is
deliberate and correct.

`symtable` rather than a regex or a hand-rolled scope walk: it is the compiler's own analysis, so it
already knows every way a name can be bound (arguments, comprehension targets, `for`/`with`/`except`
targets, nested imports) and asks exactly the question the interpreter will ask at runtime — without
waiting for the branch to be taken. It cannot see names bound via `globals()[...]`; that is stated
in the script.

### F1. Home Assistant, discovered rather than configured — **DONE 2026-08-30**

- [x] `src/corrector/homeassistant.py`: an MQTT bridge that publishes one retained
      device-discovery message, so an **Antinode** device appears in Home Assistant with nothing
      added to `configuration.yaml`.
- [x] `--mqtt`, `--mqtt-user`, `--mqtt-pass`, an optional `mqtt.env` read by the unit, and the
      `ha` extra installed by `pi-deploy`, `pi-setup` and `install.py`.
- [ ] Credentials on the reference appliance. A stock HA Mosquitto refuses anonymous clients and
      **this one does** — the appliance reports it in one line and is waiting for a user account.

**There is no MQTT `media_player`, and that was checked rather than assumed.** HA's MQTT discovery
covers about twenty-five platforms and `media_player` is not among them, so this publishes the
CONTROLS — a switch, a `number` in dB, two `select`s and three sensors — under one HA device. A
media card, if wanted, is a `universal` media_player in YAML composing them, which is a choice for
whoever wants it rather than something the appliance should presume. Track titles are better taken
from shairport-sync's own MQTT output than invented here.

**Volume is published in dB, not as a 0–1 fraction.** HA's `number` takes a real range and a unit,
so the appliance can publish the level it actually plays at. A fraction would put the dB-to-linear
curve in someone's YAML as a second opinion about the master level — the fault this project keeps
paying for, most recently with `makeup_db` two commits earlier.

**Home Assistant is a THIRD client**, and what makes a third client safe is the rule the other two
now follow: the appliance owns the value, the client reflects it, and it writes only when a person
asks. The state tick is read-only and guarded as such — an open dashboard polling forever must not
reconcile the room, which is `test_no_write_on_render.py`'s rule arriving from a new direction. The
bridge is handed two callables rather than the HTTP handler, so the four things HA may do are one
readable table, and it cannot upload a profile or rewrite the routing.

**No `zeroconf` dependency**, for the licence reason `discover.py` records. The broker is found by
the conventional `.local` names the OS already resolves — and `homeassistant.local` answered on the
first try here.

**`start()` announced success while the broker was saying "Not authorized".** `connect_async` opens
a socket; the CONNACK arrives later. **Announcing success before the thing has succeeded is this
project's signature failure**, and it went into a brand new module on the first attempt — caught
only by subscribing from another machine and being refused. It waits for the CONNACK now, and the
refusal names its own fix rather than leaving it in a docstring nobody reads at boot.

**Two shell-quoting bugs in `pi-deploy.sh`, both mine, one silent.** The block is
`ssh "$TARGET" "bash -lc '...'"`: a backtick runs on the LOCAL machine, and a single quote closes
the `bash -lc` string so everything after it — including the restart — is dropped while the script
still prints "done". **Two deploys appeared to succeed while the appliance ran the previous code.**
The comment that caused it was a comment warning about the backticks, with quotes around the error
message it was describing. Guarded now: no backticks, no single quotes, and the block must still
contain its restart.

## G. From the external audit, 2026-09-04

An outside model was asked to audit this repository cold and critique it without taking any of its
self-description on trust. Its headline finding was that **the B7 servo watchdog had shipped unable
to fire** and had been dead for five days while being ticked off, described in three documents, and
"guarded" by a test that asserted the SOURCE contained the right words. That is written up under B7;
what follows is everything else it found, each verified here before being written down.

Its summary judgement, which is worth keeping verbatim because it is the thing to disprove: *"the
DSP and routing core is well-tested and genuinely solid; the appliance SERVICE — the part that runs
24/7 in the living room — is guarded mostly by prose and by tests that read source text."*

**One recommendation was considered and REJECTED by the owner**: the audit proposed moving
`./linux/pi-deploy.sh` from the permission allow-list to `ask`, on the grounds that an agent under
pressure to close boxes should not hold unprompted deploy rights to a live stereo. The owner has
kept it explicitly allowed. Recorded because the reasoning was sound and the decision is theirs, and
because the next agent should not "helpfully" re-tighten it.

### G1. The config choke point guarded hot-swaps only, and INVERTED on refusal — **DONE, 2026-09-05**

- [x] Check on the spawn path, and stop a refused config being spawned.

`export.config_problems` has exactly one production caller: `CamillaWS.set_config_json`
(`camilla.py:245`). Verified by grep — the only other use is `remote_agent.py:185`, which reports
rather than gates.

`Camilla.start` (`camilla.py:636`) attempts the websocket path **only when `devices_key` and
`content_key` are both unchanged** — i.e. when nothing but the master gain moved. Any real content
change falls through to `self.stop()` and `_spawn`, which writes YAML and checks nothing. So the
boot resume, every profile change, and every secondary-engine build via `_group_reconcile` ->
`start_config` bypass the choke point entirely.

**And the failure mode is inverted, which is worse.** When the hot-swap IS attempted and
`set_config_json` raises — *including the deliberate `RuntimeError("refusing to apply this
config...")`* — the `except Exception: pass  # fall through to a full restart` at `camilla.py:644`
stops the engine and spawns the config that was just refused. AGENTS.md 2z says the choke point
"REFUSES one, because playing on uncorrected is worse than not swapping". That is true for reroute,
retrim and measurement, and exactly backwards everywhere else.

The non-regression half could not fire on a fresh spawn either: there was no `previous` to compare
against, so "a channel that WAS corrected and now is not" — the bug that shipped three times — was
unguarded on precisely the path that plays after a reboot.

**Fixed, three parts.** `ConfigRefused(RuntimeError)` now names a refusal distinctly from a
transport failure, and both fall-through sites catch it *before* `except Exception: pass`, so a
refused config is no longer spawned by the recovery path. `config_problems` runs inside `_spawn`
before `write_config`, so the boot resume, every profile change and every secondary-engine build go
through it. And a successful `_spawn` records `self.ws._last_cfg = cfg`, which is what gives the
non-regression half a `previous` across respawns — without it the comparison reset to "nothing" on
every profile change, and only consecutive hot-swaps were ever compared.

Two things worth carrying forward:

* **`_last_cfg` lives on `CamillaWS`, not on `Camilla`.** The first draft wrote `self._last_cfg`
  inside `Camilla._spawn`, which would have been an `AttributeError` on *every* spawn — i.e. total
  playback failure. It survived only because the read was written as `getattr(self.ws, ..., None)`
  and the mismatch showed up when the assignment was written next to it. The websocket object owns
  the running config because it is the thing that applies swaps; anything reasoning about "what is
  playing now" has to ask it.
* **On the very first spawn there is still no `previous`**, and that is correct rather than a gap:
  there is nothing to regress *from*. The structural half — a mixer wider than its stream, a filter
  on a channel that does not exist, the shapes that become "Invalid argument (22)" and silence —
  runs on that path too, and is the half that matters at boot.

Guards: `test_a_refused_config_is_never_spawned_instead` and
`test_the_choke_point_also_runs_before_a_fresh_spawn` in `tests/test_config_paths.py`. Break-checked
three ways (drop the `ConfigRefused` catch; drop the `config_problems` call in `_spawn`; drop the
`_last_cfg` assignment) — red each time. Suite 1161 passed. Deployed: the engine came back
`corrected` through the guarded path with no refusal logged, `config-diff` byte-identical,
`CHAIN OK`.

### G2. The service loop is tested by string matching — **OPEN, the biggest one**

- [ ] Lift `run()`'s bodies out, build one engine fake, replace the source-text assertions.

`remote.run` holds the boot resume, the 5 s watchdog, the arbiter loop and the HA bridge, and it is
covered only by `inspect.getsource` assertions (`test_service.py:69`, `:216`, `:247`,
`test_discover.py:258`, `test_sync.py:1146`). **One of them is literally `assert ... or True`** —
verified at `tests/test_sync.py:1146`.

The audit counted ~22% of test functions asserting on source text or AST rather than behaviour, and
seventeen modules with no behavioural test importing them at all, including `remote_telemetry.py`,
`remote_profiles.py`, `remote_base.py` and `runtime_local.py`.

**This is not a style complaint, it is the mechanism behind the dead watchdog.** That function was a
closure inside a 160-line `run()`; there was no way to call it, so its guard read source text, so
the guard passed against code that could not execute. Fixing it required lifting it to module level
FIRST. Everything else in `run()` is in the same position right now.

The shape that worked: a module-level function with its dependencies patchable, plus a fake engine
answering the real websocket commands (`GetBufferLevel`, `GetCaptureRate`, `GetConfigJson`,
`SetConfigJson`, `SetVolume`, `levels`). Build that fake ONCE and reuse it.

### G3. A fan-out and the bus meter are the same subdevice — **DONE, 2026-09-05**

- [x] Separate them, and stop `_FANOUTS` naming cables the tee never writes.

Verified:

    remote_base.py:32        _FANOUTS = [hw:Loopback,1,1, hw:Loopback,1,2, hw:Loopback,1,4, hw:Loopback,1,5]
    remote_telemetry.py:139  BUS_METER_DEVICE = "hw:Loopback,1,2"
    antinode-tee.service     writes 0,1  0,2  0,3   <- and nothing else

Two faults in three lines. `_FANOUTS[1]` and the bus meter are the SAME cable, and a `hw:` capture
admits one reader — dormant only because this appliance has one output card, and the day a second
one is added the sub's engine and the bus meter fight for it. And `_FANOUTS[2]`/`[3]` name cables
`1,4` and `1,5` that the tee is never told to write, so a third or fourth card would read a cable
nobody feeds — which is the "DAC dutifully plays an empty cable" failure this project already has a
name for.

**Fixed by giving the map one owner.** `tee.FANOUT_ROLES` is now the only place a cable is
allocated; `remote_base._FANOUTS` and `remote_telemetry.BUS_METER_DEVICE` derive from it, and
`tee.fanout(role, i)` is the only way to name one. It RAISES past the end instead of falling back —
the code it replaces was `_FANOUTS[i] if i < len(_FANOUTS) else _FANOUTS[-1]`, which handed a second
card the *first* card's cable, i.e. two CamillaDSP instances on one `hw:` capture.

**The first fix was the wrong one, and a guard caught it.** I resolved the collision by cutting the
engine to a single cable and refusing a second card — reasoning that multi-card was speculative.
`test_a_secondary_engine_takes_the_buss_parameters_from_the_tee_not_from_its_fanout` went red, and
it was right: this appliance *has* run mains and sub on separate USB cards, which is the entire
reason a per-card engine exists. Two cards is a supported configuration, so the **bus meter** is
what moves. Final allocation, with the unit given a fourth output to match:

    0  the bus (programme in)     3  live tap
    1  engine, card 1             4  bus meter      <- moved here, was 2
    2  engine, card 2             6  AirPlay   7  Bluetooth

Cable 5 is deliberately left unallocated: a third card fits the budget but has never been run, and
a refusal is better than a cable nobody writes. Adding one means a role, a `TEE_OUTPUTS` entry and
a unit output — the guard fails until all three agree.

**One consequence, handled.** On a one-card appliance cable 2 now has no reader and refuses every
block forever, which the tee would have reported as a continuous fault on a cable that is merely
spare — and that would hide a real fault on it. The report now distinguishes "no consumer" from
"consumer late", which is only possible because B8's cause-split counters exist. A fix in one place
paying for a fix in another.

Guards: four in `tests/test_tee.py` (roles disjoint; every role's cable is one the *unit* writes,
parsed out of `ExecStart`; `fanout()` raises rather than falling back; both consumers derive rather
than repeat a literal). Break-checked four ways, red each time.

### G4. `antinode-tee.c` fragilities — **DONE, 2026-09-05**

- [x] `g_cap_buf` is read once and never refreshed after a capture reopen, so the half-full slack
      guard is computed against the OLD ring after a source rate change. → `note_capture_ring()`,
      called at open **and** after every reopen. A 44.1 kHz source gives a 1764-frame ring where
      48 kHz gives 1920, so after a source change the budget was a fraction of a ring that no
      longer existed — too generous (the read side overruns before the guard fires) or too mean
      (blocks discarded that had room), and neither shows up as anything but unexplained drops.
- [x] A negative `snd_pcm_avail` disables that guard silently rather than being reported. → counted
      and reported. The test is `av > 0 && ...`, so an errored capture turned the read-side
      protection **off** and left the loop waiting with no budget at all. "The guard is not
      running" and "the guard never fires" read identically otherwise — the same shape as
      `snd_pcm_recover`'s silent flag hiding capture xruns for hours.
- [x] Output xruns go through `snd_pcm_recover(..., 1)` with no counter. → `g_out_xruns[]`, reported
      per output on the ten-second tick.
- [x] No signal handling, so SIGTERM never drains the outputs. → `SIGTERM`/`SIGINT` set the same
      `g_reload` flag a `--watch` change does, so the loop winds up and closes its PCMs. Flag only:
      nothing in a handler may allocate, log or lock. Before this, every `systemctl stop` — so
      every restart and every shutdown — killed the tee mid-write, and snd-aloop holds the
      subdevice until the kernel reaps it, which is exactly the window in which a restarting tee
      finds its own fan-out busy. `TimeoutStopSec=5` was absorbing that rather than the tee exiting.
- [x] Three comments in the file disagree with `TEE_LATENCY_US 40000` (they say 80 ms, 40, 30). →
      one description, at the define. **The "80 ms, raised from 40" story was about a value that
      has been 40 the whole time**, and it sent one investigation looking for the cost of a
      doubling that never happened. A comment that disagrees with the code is worse than no comment,
      because it is what the next person measures against.

All five landed in the same C change as B8's fix, as this item predicted they should.

### G5. The deploy cannot fail visibly, and cannot be rolled back — **DONE, 2026-09-05**

- [x] **The deploy did not deploy the tee at all.** `antinode-tee.c` is C; `pi-deploy.sh` rsynced
      the tree and restarted the *Python* service, so a tee change reached the Pi as source and the
      appliance went on running whatever `airplay-setup.sh` had compiled — which on this machine
      was weeks old. The deploy printed "done", the repo and the appliance disagreed, and no
      instrument anywhere said so.

      Found by tripping over it: a B8 A/B swapped two tee binaries and the first run measured four
      windows of the *same* one, because the swap failed and nothing checked. `linux/tee-rebuild.sh`
      now compares the source hash against what the installed binary was built from and rebuilds
      only on a real change — a tee restart is a gap in the audio, so a docstring edit must not
      cause one. It installs with `mv`, never `cp`: overwriting a running executable is ETXTBSY,
      and `systemctl stop` returning is *not* the process being gone, which is precisely how that
      first A/B run died. Guarded by `test_the_deploy_actually_deploys_the_tee`, break-checked
      three ways.

      **And the guard was wrong first, in this repo's own documented way.** It began as
      `"tee-rebuild.sh" in deploy`, which passed against a `pi-deploy.sh` whose call had been
      replaced by `true` — the six-line comment above the call still contained the name. Strip
      comments before asserting on code; CLAUDE.md says so and it still caught me.

- [x] `uv sync ... || true` swallows a dependency failure. → it fails the deploy and prints the
      log. A dependency that did not install means the service cannot start, so this swallowed the
      one error that matters and then reported success.
- [x] `rsync --delete` in place with no previous tree kept. → `cp -al` keeps a hardlinked
      `$PI_DIR.prev` before `--delete` touches anything, and a failed deploy prints the one-line
      rollback command. Hardlinks cost disk only for the files the next rsync replaces, which
      matters on an SD card.
- [x] The only verification is `systemctl is-active` after 1.5 s, which passes during a restart
      LOOP. → it asks `/agent/engine`, retrying for 20 s, and reads the **servo**.
- [x] The quoting guard covers backticks and apostrophes; the same block has an unescaped `"`. →
      **the block is gone.** The remote work is `linux/pi-apply.sh`, a file bash parses once, so
      there is no nested quoting for any character to escape from. Guarding the hazard's absence
      beats auditing its contents — the old assertion would have passed against any new inline
      block that happened to dodge two characters.
- [x] `linux/antinode.service` is a stale unit referenced by zero tests. → deleted. It told the
      reader to `sudo cp deploy/antinode.service`, a path long gone, while README.md and
      `docs/backlog.md` both pointed at it as the appliance's unit. Both corrected to
      `antinode-remote.service`, which D3 taught to resume corrected playback at boot.

**Two things this found the moment it ran, which is the argument for the item.**

*The first real deploy through the new path FAILED* — `uv: command not found`. `bash -lc` was a
**login** shell, and the `-l` was quietly what put `~/.local/bin` on PATH. So a nested quoted block
hides a DEPENDENCY as well as a quoting hazard, and moving the logic into a file is what made it
visible. `pi-apply.sh` now resolves PATH itself rather than relying on how it is invoked. It failed
*safely*: it stopped before restarting anything, said exactly why, and printed the rollback command.
The appliance never moved. Under the old script this would have been a silent "done".

*And the servo check passed a starving engine.* Its first success line read
`corrected; level=0 target=2048` — a servo that has not filled, reported as healthy, which is the
exact fault the whole check exists to catch (the 2026-08-30 boot race). It had only been asked too
early; the caller retries now, and `level > 0` is required before the deploy is called good.

### G6. CI is Windows-only — **DONE, 2026-09-05**

- [x] Add an `ubuntu-latest` job.

`.github/workflows/windows-exe.yml` is the only workflow. Every `plat.IS_LINUX` branch — the tee,
the feeder, the arbiter loop, the whole appliance path — is exercised only on developer Macs where
`IS_LINUX` is False. The four Windows CI failures fixed on 2026-08-30 are what a platform gap looks
like when it finally reports.

`.github/workflows/linux-tests.yml` adds it, and it does three things the Windows job cannot:

* **compiles `antinode-tee.c`**, with `-Wall -Wextra -Werror`. The one piece of C in this project
  was built nowhere but on the Pi, so a syntax error reached the appliance and was found by a
  deploy failing. Verified to pass clean on the current source, including the 2026-09-05 changes.
* **`bash -n` on `linux/*.sh`.** `tests/test_pi_scripts.py` skips those when no working bash exists,
  and on Windows CI that is exactly what happens — the guard was reporting a skip as a pass.
* runs the suite on the platform this software actually ships on.

No PyInstaller step: there is no frozen Linux build, and this should stay fast enough to run on
every push and pull request.

### G7. Passthrough hardcodes 48000 and 2 channels — **DONE, 2026-09-05**

- [x] Derive them, as D3 did for `fs`.

`remote.py`'s `/api/passthrough` and `_ha_command` both call
`PLAY.primary.start("passthrough", 48000, 2, ...)`. Same class as the `fs` field D3 fixed: inert
while everything is 48 kHz stereo, and wrong the first time it is not. A field that is both
machines' is the bug whether or not they currently differ.

**Three numbers, not two.** `in_channels` was left at `Camilla.start`'s default of 2 while this
appliance's bus is EIGHT channels wide — the snd-aloop pin mismatch this project already has a name
for, sitting in plain sight next to the two the item named. `runtime_local.passthrough` was a third
call site with the same literals.

`remote_play.passthrough_params()` derives all three from the machines that own them: `fs` and
`in_channels` from `tee.bus_params()`, `out_channels` from the CARD via `export._card_out_channels`.
That last distinction is the one worth stating — **`out_channels` is a HARDWARE width, not a strip
count**. A sub on channel 0 of a stereo card still needs a 2-channel stream, and confusing the two
is precisely what put `cap_3_0` on the wrong speaker. `runtime_local` derives from the capture
DEVICE instead, since a desktop has no tee bus to ask.

Guards in `tests/test_state_ownership.py`, break-checked both ways. The first walks the AST rather
than grepping, because the docstrings around these call sites quote the very literals it looks for —
this repo has paid four times for a regex that could not tell a call from a sentence about one.

### G8. Bare `except` in the service loops hides the thing it is catching — **DONE, 2026-09-05**

- [x] Log every swallowed exception in `run()`'s loops; audit the ~80% that are bare `pass`.

The audit counted 242 `except Exception` in the package, ~80% of those in the service modules being
bare `pass`/`return`. The watchdog's own loop was one of them until 2026-09-04: a persistent
exception there disabled it for the life of the process with no line anywhere, and looked exactly
like a healthy servo.

**Counted properly: 113 silent handlers across the package, 13 of them inside a service LOOP.**
That distinction is the whole of the fix. A handler on a one-shot request path fails that request
and the caller sees it; a handler inside a loop disables that loop's function for the life of the
process. So the 13 were addressed and the other 100 were left alone — auditing all of them would
have been a large edit with most of its value in the first 13.

`swallowed(where, exc)` in `src/corrector/swallowed.py` reports one. It exists rather than a bare
`print` because **an instrument must not become the fault**: a handler in a 5 s loop that fails
every tick would be 12 lines a minute forever, on a machine whose journal is in RAM and whose root
filesystem is an SD card — and `antinode-tee` was once 86% of every log line here. So the first
occurrence speaks immediately (that is the one that tells you something broke) and repeats are
counted and reported at most once a minute with the count. It cannot raise, because a reporter that
throws turns a swallowed exception into a dead loop.

**And the audit's real finding is that silence is sometimes correct.** The broker probe in
`homeassistant.py` and the `/dev/input` walk in `knob.py` both expect most attempts to fail —
"no broker on this host" is the normal answer for every candidate but one — so logging them would
print failures on every SUCCESS. Same for two teardown handlers. Those now carry a comment saying
the silence is deliberate and why, and `test_no_service_loop_swallows_an_exception_in_silence`
reads it: a handler that is silent for a reason states the reason, and one that is silent by
accident is what the guard catches. Break-checked by restoring the watchdog's own `except
Exception: pass` — red.

`playback.corrections()` returning `{}, 0.0` on any exception feeds `_group_reconcile`, which feeds
`start_config` — that path is now covered by G1's choke point on the spawn side.

### G9. Nothing propagates a tee restart to the engines — **OPEN, needs a decision**

- [ ] Decide whether `PartOf=antinode-tee.service` is wanted.

Only `After=` orders `antinode-remote` and `antinode-tee`; there is no `PartOf=`/`BindsTo=`.
`feeder.py:37` says restarting the tee kills every engine's capture, and recovery depends on
CamillaDSP actually EXITING — while `docs/backlog.md:553` records a reader that instead received
digital silence while reporting RUNNING. **This is an audible trade and the owner's call**: binding
them converts a possible silent wedge into a deliberate ~3 s gap on every tee restart.

### G10. Documentation that has gone stale, including the orientation page — **DONE, 2026-09-05**

- [x] AGENTS.md section 1 still describes "a real 2.1 across two USB cards". → corrected against
      `aplay -l`: one HiFiBerry DAC8x (`sndrpihifiberry`), eight channels on one DAI, five of them
      corrected. The stale text is kept as history rather than deleted, because it explains why the
      multi-card machinery exists and is not dead code — that layout was real and can be again. The
      diagram gained fan-out 4 (the bus meter) and a line saying which cables are idle today. The
      memory file `appliance-hardware.md` was stale the same way and is rewritten.
- [x] `B7` and `B8` are each used twice as item IDs in this file. → the two COMPLETED items became
      `B11` and `B12`. Every cross-reference in the file meant the open one, so moving the finished
      ones cost nothing and moving the live ones would have touched eight references.
- [x] The "Progress: N of M" line is hand-maintained and wrong. → generated. `test_todo_progress`
      in `tests/test_repo_map.py` recounts the boxes and fails when the header drifts, which is the
      same treatment `docs/MAP.md` already gets. A number a human maintains is a number that is
      wrong; the point of this file is that it is the memory between sessions.

**CLAUDE.md itself records that a rule living in a stale document is why the AST rule was paid for
four times.** The primary orientation page is now that stale document, which makes this less
cosmetic than it looks.

## F. The TOSLINK optical input: from a working bridge to a usable source

Added 2026-09-05. `linux/spdif-out.c` closes the TV-to-Pi clock boundary and the chain runs locked
end to end (see `docs/backlog.md`, "The TOSLINK clock bridge"). **But nothing in the appliance knows
the input exists.** It writes a cable that no arbiter considers, no feeder routes and no UI lists,
so from Antinode's point of view the optical port is still not an input. This section is that gap.

**This section outranks the rest of this file.** The appliance's owner states that optical is the
primary way audio reaches Antinode — the TV is the main source — so when effort has to go somewhere,
it goes here before AirPlay, UPnP or Bluetooth work.

Order matters here: F1-F3 are what make it a source at all, F4-F6 are the verifications that decide
whether it is a source anyone would want to use, and F7-F10 are cleanup with evidence already
gathered.

### F1. The bridge writes a cable nothing routes

- [x] **F1a — enumerated and arbitrated.** `arbiter.STREAM_KINDS` gains `"toslink"`;
      `feeder.sources()` enumerates it from the constants it already owned.
- [x] **F1b — it takes the bus.** Verified 2026-09-06 with the TV playing AC-3 5.1.

**Verified against the running appliance, 2026-09-06.** `/agent/sources` lists it:

```
{"name": "TOSLINK", "kind": "toslink", "device": "hw:Loopback2,1,1", "active": false}
```

and with a writer opened on the cable, the appliance's own code answers

```
writer end  hw:Loopback2,0,1 open: True        <- the question the detector asks
reader end  hw:Loopback2,1,1 open: False
```

so the device string is right and the writer-end question works. `active` stayed False because the
writer was sending silence, which is the rule that stops an idle source holding the bus — correct
behaviour, and the reason this is only half a verification.

**F1b, verified against the running appliance with a movie playing:**

```
playing: TOSLINK    device: hw:Loopback2,1,1    why: TOSLINK is streaming
antinode-tee  hw:Loopback2,1,1 -> plughw:Loopback,0,0        (the feeder, copying it to the bus)
prove-chain: CHAIN OK, programme present -27 dBFS, servo level 2065 / target 2048
```

**A measurement trap worth keeping, because it cost twenty minutes here.** While the feeder holds the
cable, calling `devices.peak_dbfs()` on it from OUTSIDE returns -200.0 — which is the value for
silence, not for "could not open". `_has_signal` handles exactly this by asking `_bus_level()`
instead when the feeder holds the device, and CLAUDE.md already warns that None and -200 are
different answers; the mistake was reaching past that logic and reading the raw number. The
appliance looked silent while it was in fact playing. Three guards cover the code (`test_arbiter.py` ×3, `test_feeder.py` ×1), each
watched failing on its own bug: `toslink` removed from `STREAM_KINDS`, the detector asking the
cable's capture end instead of the writer's, and the cable pointed at the first card — where cable 1
is a real cable belonging to the mains engine's fan-out, so the wrong question gets a confident
answer.

`feeder.py` already owns the constants — `TOSLINK_CARD = "Loopback2"`, `TOSLINK_CABLE = 1`,
`TOSLINK_WRITE_PLUG`, `TOSLINK_READ` — and they are used by nothing. The enumeration in
`feeder.sources()` is a literal tuple of `("AirPlay", "airplay", ...)`, `("Bluetooth", ...)`,
`("UPnP", ...)`; TOSLINK is simply absent from it, and `STREAM_KINDS = ("airplay", "bluetooth",
"upnp")` likewise.

Two traps that already have scar tissue in this repo, and both apply directly:

* **Activity must ask about the WRITER**, never whether the cable is open — snd-aloop mirrors a
  cable's two ends, so the feeder's own reading answers yes, the arbiter detects itself and the bus
  is never handed back. The existing loop does this correctly; a new entry must not open-code it.
* **`_has_signal` is necessary as well as open.** A source that is merely open takes the bus
  permanently — that is the bluealsa/idle-Mac bug. The TOSLINK bridge exits when the TV is dark, so
  "open" is a better proxy here than for Bluetooth, but the service restarts every 10 s and will be
  open-with-silence during a re-probe.

`channels` is 6, not 2: the TV sends 5.1. AirPlay's entry carries `channels=2` precisely because
the loopback device lies about its width, and a missing value here would draw 32 input strips.

### F2. Loopback2 gets no rate propagation, so the TOSLINK cable runs ~60 ppm off the bus

- [ ] Make the DAC's rate reach `Loopback2`, or state why the feeder should absorb it instead.

**Measured 2026-09-05 on the running appliance:**

```
Loopback  cable 0..4, device 1 : 100004 - 100006     (CamillaDSP's servo, slaved to the DAC)
Loopback2 cable 0 and 1, both ends : 100000          (nothing writes these)
```

`propagate_shift()` in `antinode-tee.c` skips any cable whose card differs from the reference
(`strcmp(card, refcard)`), and every one of the tee's outputs is on `Loopback`. So the second card
is untouched by design-accident.

That leaves ~60 ppm between the TOSLINK cable and the bus, with a plain copy in between that cannot
absorb it: about 2100 seconds to wrap a 6144-frame cable, i.e. an audible fault roughly every
35 minutes. **This is not TOSLINK-specific — UPnP is on the same card and has the same gap today**,
which makes it worth checking whether a long-standing UPnP complaint is this.

Note the subtlety before "fix" is assumed to mean "propagate": `spdif-out`'s loop already servos the
TV against the cable it writes. If that cable's rate then moves under it, the loop must re-acquire —
which it is built to do (a 50 ppm step is a small excursion), but the interaction should be reasoned
about rather than discovered. The alternative is that the feeder's copy of this cable becomes
rate-aware, which is a larger change and duplicates work `spdif-out` already does.

### F3. The service has never been observed starting at boot

- [x] Reboot and confirm `antinode-spdif` comes up on its own. **Done 2026-09-06, and it found a bug.**

`toslink-setup.sh` installs and enables the unit, and the unit is written for an off TV to be the
normal idle state (`Restart=always`, `RestartSec=10`, `StartLimitIntervalSec=0` so systemd cannot
give up after five tries).

**The idle half is now observed** (2026-09-05, ~23:55, TV switched off mid-session): the service
gates, logs `no S/PDIF framing on GPIO12 -- is the TV outputting, and the cable seated?`, exits, and
systemd brings it back ten seconds later without ever giving up. Confirmed independently that the
fibre was genuinely dark — a direct capture returned 0 subframes — so the gate was right rather
than broken. **The boot half is now watched too, and it found a real defect.** The unit came back enabled and
started on its own — but the journal carried
`Unknown key 'StartLimitIntervalSec' in section [Service], ignoring`. **systemd only parses
`StartLimit*` in `[Unit]`**, so the directive did nothing and the default (burst 5 in 10 s) was in
force, which for this service means "the TV was off for a minute, so never come back". It had
survived only because `RestartSec=10` happens to space restarts exactly at the limit boundary —
luck, not design, and `NRestarts` was already at 6 when this was found. Fixed by moving it to
`[Unit]`; confirmed live with `systemctl show -p StartLimitIntervalUSec` reading 0 and
`systemd-analyze verify` clean.

The guard that should have caught it asserted the STRING was present and passed happily while the
directive sat in the wrong section. It parses the file with `configparser` now and checks the
section — this repo's rule about greping for text rather than meaning, in a config file this time.

Also observed on this reboot: the appliance came back healthy with the servo at level 2065 against
target 2048 (the documented boot race showed 7164), and the tee logging
`matched 12 cable clock(s) to the engine's in the last 10s, worst mismatch 50 ppm`.

### F4. The ring target is sized against a stand-in, not the real consumer

- [ ] Re-size `--target-ms` from `spdif-out`'s own fill min/max with `antinode-tee` as the consumer.

Currently 43 ms of ring + 15 ms of ALSA = 58 ms, against a lip-sync guard of 60. The measured
arrival tail is p50 41.9 ms, p99 51.9 ms, p100 53.1 ms, which argues for a larger target — but every
dropout number so far was taken with an `arecord` stand-in on the cable: a non-real-time reader with
a 6000-frame default period, where production is `antinode-tee` under SCHED_FIFO. Sizing a buffer
from that is the trap in CLAUDE.md about instruments causing the fault they report. Prerequisite: F1.

**Do not size against the current dropout numbers — three suspects have been eliminated and the
harness is now the leading one.** Bursts of ~8 blocks (21 ms) appear a few times per three minutes.
An SD provocation of 2600 ms/s device time produced none, and a burst arrived during total disk
quiet; the optical link showed 0 parity errors and 0 resyncs over 200 s with 0 capture overruns.
What is left between the decoder and `spdif-out` is ffmpeg and the scheduler — **and every
measurement so far ran the chain at DEFAULT priority while the unit specifies `Nice=-5`**, sharing
cores 0 and 1 with everything else including CPU0's mmc and xhci interrupts. Re-measure under the
service before touching a buffer size. (Attempted 2026-09-05 and blocked: the TV went off.)

### F5. Nobody has measured the end-to-end latency, only this stage's share

- [ ] Measure optical-in to DAC-out and write the number in `docs/toslink-hardware.md`.

`spdif-out` reports its own 58 ms. The rest — PIO capture period, ffmpeg's AC-3 block, the tee,
CamillaDSP's chunks, the DAC — is unmeasured, and the total is what lip-sync is spent against.
Broadcast practice puts detectable lag near 100-125 ms, and the TV's own video processing spends
part of the budget before this chain starts. A click on the optical input against the analogue
output settles it; nothing else does.

**The instrument exists as of 2026-09-13: `scripts/lipsync.py`. The measurement still needs one
physical connection.**

It does not inject a click. Whatever is playing is the stimulus — cross-correlating a loopback
cable against the programme read back through the ADC8x — because a chain measured while doing
something unusual is a chain measured in a state the listener never hears.

Three things it needed that were not obvious:

* **A shared clock between two cards.** The reference and the observation are on different crystals,
  started by different processes, so a raw correlation lag is the delay PLUS an unknown start
  offset. `/proc/asound/<card>/pcm*/sub*/status` publishes `trigger_time` in CLOCK_MONOTONIC for
  every card, which makes sample `i` of a stream an absolute instant and the offset subtractable.
  No extra library, and `pyalsaaudio` is not installed on the appliance anyway.
* **GCC-PHAT rather than plain correlation.** The engine is an EQ, so the two signals do not share a
  spectrum and a broadband correlation is dominated by whichever band the filters and the room
  disagree about most. Normalising away magnitude makes the peak depend on arrival time.
* **Repeats, and a calibrated quality gate.** Validated against a path whose true delay is ~0 — two
  fan-outs of one tee — it returned 0.6 ms median with a 2.8 ms spread over five windows, so its
  accuracy is about ±1.5 ms. In the same series one window returned **27.7 ms**, wrong by the width
  of the whole budget, from a correlation peak that still looked like a peak at 54.9 against a
  median of 157–205 for the good ones. Hence `MIN_PEAK_RATIO = 100`, sitting well above the bad run
  and well below the good. A single window of this would have been a coin toss, exactly as
  CLAUDE.md's measurement trap 7 says.

**What it cannot see**, and this is the honest half: it spans the reference cable to the ADC pin, so
it excludes the Pico, the USB hop, the decoder and `spdif-out`'s ring — the LARGER half of this
appliance's budget. Those come from `spdif-out`'s own live counters. The two halves are printed
apart and must not be quietly added.

Blocked on hardware: nothing is connected to the ADC8x inputs (all eight read -92 dBFS peak,
-107 rms, the converter's own floor, with a film playing). Needs either a patch cable from a DAC
output to an ADC input — precise, no acoustics, and both ends share one DAI so there is no drift —
or a microphone on an ADC input, which includes the room and the speaker and is the number a
listener actually experiences.

### F6. It has not been listened to

- [x] Play real programme through the optical input and listen.

**Done 2026-09-06, over several hours of films.** No pitch modulation, no drift artefacts. What the
listening actually found was everything *around* the clock loop: the level check driving the
subwoofer to -35 dB, the sweep running 31 dB above the level check, the bus meter dying and taking
the format follower with it, and the centre channel reaching no speaker while the routing said it
did. The bridge itself was never the complaint. Worth recording, because F6 was written expecting
the servo to be the thing at fault and it was the only part that was not.

CLAUDE.md: nothing that alters the signal path is confirmed until it has been heard. A clock loop's
failure mode is slow pitch modulation, which is exactly what meters do not show — and this one has
a filtered phase detector, a lock state machine and a re-centring path, none of which has been
judged by ear. Prerequisite: F1, so it can be selected normally.

### F7. The TV changes format with the material, and the bridge must follow

- [x] **The bridge detects the payload and routes to the right pipeline, at runtime.**
- [x] Watch an actual format change happen end to end, with the TV switching material.

**Done 2026-09-06, twice, and the second one needed an instrument that did not exist.** PCM 2.0 ->
AC-3 -> AC-3 5.1 was followed live: the router re-probed and swapped pipelines on its own, and
`spdif-decode`'s subframe count identified the PCM leg exactly (958,347 in 10 s = 48000 x 2).

The AC-3 leg could not be read at all. `spdif-ac3` knew the stream's width the whole time --
`frame->ch_layout.nb_channels` -- and mentioned it only while truncating, so a Dolby Digital 2.0
track and a 5.1 track were indistinguishable from outside: same codec, same cable, same rate, and a
routing that narrows to stereo on one of them is correct behaviour that reads exactly like a fault.
It now names the stream on arrival, on a ten-second tick, and separately the moment it CHANGES.

That instrument then settled a live question in one line -- `stream is AC-3 5.1 -- 6 channel(s) at
48000 Hz` -- and moved the search off the television, where it had been aimed for an hour, and on
to the bus meter, which was the actual fault (F14).

**The TV picks its format from the material and switches whenever the content does** — the owner
cannot lock it to one, and would not want to, because not everything is surround. So this was never
a setup question. It surfaced the hard way: overnight the TV went from AC-3 to PCM, and the whole
chain then failed in a way that named nothing — ffmpeg's spdif demuxer found no codec parameters and
produced no output, so `spdif-out` sat in its priming wait having never printed a line, while
capture and decode both reported perfect health. Four processes alive, zero audio, no error
anywhere.

What shipped:

* **`spdif-decode --probe`** answers what the payload is, from the only thing that distinguishes
  them — IEC 61937 burst headers (Pa=0xF872, Pb=0x4E1F). The verdict rests on bursts alone and
  reports the level beside it as evidence: a silent PCM stream is zeros, but a silent BITSTREAM
  still carries pause bursts, so a level test would hand a bitstream to the wrong path.
* **`--expect pcm|bitstream`** watches for the format changing under the running pipeline, one
  comparison per sample. This has to live in the audio path rather than in a supervisor because the
  two failures are not symmetrical: **a raw AC-3 burst interpreted as PCM is full-scale white
  noise**, the loudest sound this appliance can make, into a corrected room, at a volume set for
  dialogue. So the first burst header MUTES and the second confirms and exits. Measured: exactly one
  frame escapes — the header sample pair itself, 21 microseconds. The other direction just goes
  quiet, so it only has to be prompt.
* **`--out-channels`** keeps the cable at a constant six channels either way, stereo in 0 and 1.
  Reopening it with a different width on every format change would break whatever is reading it
  mid-stream — a brief gap becomes a broken consumer.
* The bridge is a **routing loop**: probe, run the matching pipeline, and when the decoder exits on
  a format change, re-probe and start the other one. The gap is about a second, and the TV mutes
  across its own format change, so it lands inside a gap the listener already has.
* The PCM path drops ffmpeg entirely — the subframe payload *is* the audio. One process and one
  buffer fewer on a path whose whole budget is lip-sync.

`tests/test_spdif_format_switch.py` compiles the decoder and runs it: four tests, each watched
failing on its own bug (never muting; deciding on level so a silent bitstream reads as PCM; emitting
two channels so the cable width changes; muting PCM by a fluke).

**Verified running on the appliance**: probe said `pcm`, the PCM pipeline came up, and `spdif-out`
reported locked with 0 dropouts, 0 unlocks, 0 re-centres, 0 xruns. What is NOT yet watched is a live
switch — the TV has to change material for that.

### F8. The DMACTRL workaround in `spdif-capture.c` is now redundant

- [ ] Remove it, and confirm against the calibrator rather than by reasoning.

The rp1-pio DREQ-threshold underflow was fixed upstream in `f31ed0ba33` (2026-06-17) and this
appliance now runs a kernel newer than that. `pio_sm_set_dmactrl(pio, sm, false, 0x80000100 | 8)`
is therefore setting a threshold the driver already sets. Removing it is safe only if
`pio-calibrate --delay 6` still returns a faithful capture — **`--delay 6`, not 7**: a period of 16
divides the 32-sample DMA word and hides the fault, which is how a 99.919% "pass" was once reported
for a path that was actually returning 29.46%.

### F9. The EOVERFLOW startup transient is survived rather than prevented

- [ ] Start the DMA only once the downstream is ready.

`spdif-capture` counts overruns and reports them on a ten-second tick, which is the right thing to
do with a fault it cannot prevent. But the startup burst is preventable: the ring is armed before
anything is reading it. This is cosmetic while the counter is honest, and it is listed so it stops
being re-diagnosed.

### F10. The LG TV may be encoding its volume into the optical output

- [ ] Establish which mode the set is in, and whether it can simply be turned off.

Full write-up in `docs/backlog.md` ("OPEN: the LG TV encodes volume into its optical output").
The short version: Antinode's correction assumes a fixed-level source, and a TV whose volume acts
on the optical feed puts two volume controls in series and moves the reference the room was
corrected against. Check the set's menu before writing any code — if it can be pinned to fixed
output, this is a setup step in `docs/toslink-hardware.md` and nothing more.

### F11. The optical port should behave like the hardware input, not like a guest stream

- [ ] Decide whether TOSLINK becomes the default input, and how continuously it is listened to.

**Stated by the appliance's owner, 2026-09-06:** *"the TOSLINK port will need to be considered the
hardware audio port that plays if something is coming in, so we need to listen to it all the time."*

Today it is a `STREAM_KINDS` member, arbitrated against AirPlay, Bluetooth and UPnP by which started
most recently, and it works — it took the bus the first time a movie played. What is not settled is
whether that is the right SHAPE, and there are two separable questions inside the request:

1. **Should TOSLINK be the default rather than a stream?** The `hardware` kind is what plays when
   nothing is streaming, and it is currently `hw:sndrpihifiberry,0` — the DAC card's own input. If
   the TV is the primary source (it is; see the note at the top of this section), then arguably
   TOSLINK is the hardware input and the DAC's input is the guest. **This is a decision only the
   owner can make**, because it depends on what is actually wired to the DAC's input and whether
   that ever needs to win.
2. **How quickly must it notice?** `_has_signal` listens every `LISTEN_EVERY_S` (2 s) and requires
   two consecutive readings above `SILENCE_DBFS`, so audio starting is noticed in about four
   seconds. That is deliberate — one loud reading is how a stale ring buffer starts a switch — but
   four seconds of silence after pressing play on a film is a different judgement from four seconds
   before a music stream takes over. Note the cost is paid ONCE per viewing session, not per gap.

A trap to carry into whatever is decided: **activity must keep asking about the WRITER.** snd-aloop
mirrors a cable's two ends, so "is the cable open" answers yes to the feeder's own reading — the
arbiter then detects itself and never hands the bus back. And the bridge is a good citizen here
already: it exits when the fibre goes dark, so its cable has no writer at all when the TV is off,
which is a cleaner idle signal than any level test.

### F12. It is a source the appliance plays, but not a device the interface can offer

- [x] **Every named source is now its own entry in `/agent/devices`, correctly addressed.**

**Asked by the owner, 2026-09-06: "what's needed to have the TOSLINK appear as an audio device?"**
The answer turned out to be three separate things, two of them bugs that were already shipped.

**1. There are two source lists, and they disagreed.** `feeder.sources()` — what the arbiter plays
from — had all five. `sources.program_sources()` — what `annotate()` labels capture devices from,
and therefore what the interface shows — had **only AirPlay**. UPnP and Bluetooth had been missing
since they were built. The cable strings now come from `feeder`'s constants rather than being
spelled a second time, because two lists enumerating the same fact is the invariant this repo has a
rule about.

**2. The matcher could not see a second sound card, and mislabelled across cards.** `_same_loopback`
used the regex `Loopback,\s*(\d+)` — which cannot match `Loopback2,1,1` at all — and compared only
the DEV half, never the card. Live on the appliance, before any change:

```
"Loopback: PCM (hw:2,1)"  -> source_label AirPlay, source_device plughw:Loopback,1,6   correct
"Loopback: PCM (hw:10,1)" -> source_label AirPlay, source_device plughw:Loopback,1,6   WRONG
```

Card 10 is `Loopback2`, carrying UPnP and the optical input. **`source_device` is what the Routing
tab hands the engine**, so this was not a cosmetic label: choosing that entry pointed the engine at
a cable on a different card, with the input width clamped to the wrong source's two channels.

**3. A PortAudio device name cannot address a subdevice.** It carries the card and the half —
`hw:10,1` — but snd-aloop puts eight cables on each half. UPnP (`,1,0`) and the optical input
(`,1,1`) are one device entry, and only one of them could ever be named there. So a device carrying
several sources is left unlabelled and **one entry is synthesised per source**, each with its own
full ALSA string and real channel count. Their PortAudio index is deliberately negative: everything
downstream uses `source_device`, and an invalid index fails loudly rather than opening something
unrelated.

Verified against the running appliance:

```
  -1  in=2  AirPlay (plughw:Loopback,1,6)          -> plughw:Loopback,1,6
  -2  in=2  Bluetooth (hw:Loopback,1,7)            -> hw:Loopback,1,7
  -3  in=2  UPnP (hw:Loopback2,1,0)                -> hw:Loopback2,1,0
  -4  in=6  TOSLINK (optical) (hw:Loopback2,1,1)   -> hw:Loopback2,1,1
```

Note the **six** channels on the optical input. The width clamp had been a de-facto constant 2,
because every source before this one was stereo; `spdif-out` opens its cable at six whatever the TV
is sending, so clamping would have drawn two input strips and lost four channels of a film.

Three guards in `tests/test_sync.py`, each watched failing on its own bug: the DEV-only matcher, a
shared device tagged from its first source, and the stereo clamp hard-coded.

**Still open, and it is a design question rather than a defect:** the desktop's Routing tab has not
been looked at with these entries in place. They appear in `/agent/devices`, which is what it reads,
but whether four extra rows read well in that picker — and whether the raw unlabelled loopback
entries should now be hidden — has not been judged by looking at it.

### F13. Routing sends must name ROLES, not input numbers

- [ ] Move strip sends from `{input: 4}` to `{role: "C"}`, resolved per source at compile time.
- [ ] Keep a user-editable role map for sources whose channels cannot be inferred.
- [ ] Revert the temporary `hardware.json` edit below once this lands.

**Decided by the owner, 2026-09-06**, after the missing centre channel: *"routing for 5.1 should use
the logical channels — the current config uses the hardware channels and those changed across the
analog inputs vs toslink"*, and *"when the roles are not obvious, allow user to map the roles."*

The diagnosis is in `docs/backlog.md` ("The routing matrix is written in one source's channel
numbering"). The short version: `input_roles` is documented as describing how the room is WIRED,
which is true of a physical multi-channel card and meaningless for a decoded bitstream. The optical
input arrives in `layouts.INPUT_FORMATS["5.1"]` order — FL FR C LFE RL RR — while the analog card
delivers ALSA's 8-channel order with the centre at 4. One routing matrix, two channel numberings,
and the sends are written in indices.

**Both halves of the decision matter.** Role-based sends alone would push the problem into "which
index is the C for this source", and for a bare eight-channel card there is no answer software can
know — that is a wiring fact and the user owns it. So the design is: sends name roles; each SOURCE
carries a role→index map; a format supplies that map by default (`INPUT_FORMATS`), and the user can
override it where the format cannot say. `hardware.py`'s existing comment already argues this and
says the first version got the direction backwards by deriving a role from SMPTE position, which
"silently turned a description into a requirement".

Where it reaches, all of which speak in indices today: the config model (`hardware.py` strips and
sends), the compiler, the routing UI, `mix_input_into_fronts()`, and every persisted profile — so it
needs a migration that reads old index-based sends and writes role-based ones.

**Temporary state on the appliance, 2026-09-06.** `~/.corrector/hardware.json` has been repointed by
hand at the optical source's order (centre `in2`, LFE `in3`, surrounds `in4`/`in5`), with
`input_roles` set to the canonical 5.1 map and a timestamped `.bak-` beside it. Verified live: the
bus measures `in2` at -9.8 dBFS and it now reaches both fronts. **This is correct only while TOSLINK
is the source and wrong the moment the analog input is selected** — which is precisely the bug — so
it must be undone when this item lands.

### F14. A source that DECLARES its layout should not have it inferred from levels

- [x] Feed the decoded stream's declared channel layout to `srcformat.Tracker` instead of guessing.

**Done 2026-09-19, and the trigger was the listener, not the todo.** Reported as *"the audio is now
flipping between front and rear"*, during the low-latency work. The log:

```
22:09:43  engine starts, 8 channels
22:09:46  programme is 5.0            <- decided 3 s in
22:11:54  programme is 5.1
22:11:58  watchdog: capture buffer stuck at 2026 against a target of 512 -- restarting the engine
22:12:01  watchdog: engine re-locked
```

The 5.0 at 22:09:46 was taken from levels on a stream **whose servo was stuck at 2026 against a
target of 512** -- i.e. not running. Three audible reconfigurations followed, none of which needed
to happen, because `spdif-ac3` had already logged `stream is AC-3 5.1` off the bitstream.

`spdif-ac3` now publishes the declared count to `/dev/shm/antinode-toslink-layout` (tmpfs, so no SD
write) inside the `nch != last_nch` branch, so once per layout change and never per frame. The unit
clears it on `ExecStartPre` and `ExecStopPost`: the hint means "a decoder is running right now and
this is what it said", and a file outliving its pipeline would assert a layout from something other
than the stream in front of it -- the same class of fault being fixed.

`remote_srcfmt` checks the declaration **before** the levels, not after. That ordering is
deliberate and is the second half of the fix: `_input_levels` has its own documented failure mode
(the bus meter dying, the engine then reporting exact zero for every input the mixer dropped, which
closes the loop that would widen again). A declared layout must not be reachable only when the
instrument it replaces is healthy.

Two things learned in the doing:

* **A default argument is not an owner.** `declared_active(n, path=DECLARED_LAYOUT_PATH)` bound the
  path at definition time, so the module constant could never be reassigned -- by a guard or by
  anything else. Resolved at call time instead. The guard caught it, which is the only reason it is
  not still there.
* **The hypothesis that got here first was wrong.** The 5.0 -> 5.1 change looked like it must
  renumber the inputs and move the rears by one slot. It does not: `want` is a set of REAL indices
  (5.0 is `{0,1,2,4,5}` with the LFE dropped), and `for_active_inputs` preserves them. The flips
  are the rebuilds themselves, not an index shift. Checked by watching `/agent/engine`'s route for
  three minutes and seeing it hold identical.

Guards: `tests/test_declared_layout.py` (four, the key one built from the measured 2026-09-06
dialogue-scene levels and watched failing on the levels-only path) and
`test_the_declared_layout_hint_is_published_and_cleared_with_the_pipeline` in `test_pi_scripts.py`
(watched failing with the publish removed and with `ExecStopPost` removed).

**Verified against a live stream, and by ear, 2026-09-20.** The decoder declared 5.1 at
07:43:05.151 and the supervisor followed at 07:43:05.882 -- 0.73 s -- reporting `5.1` WITH the LFE,
which is exactly what the levels path got wrong. 120 s under a live AC-3 5.1 programme afterwards:
0 dropouts, 0 unlocks, 0 recentres, 0 xruns, servo 507 against a target of 512, ratio span 363-449
ppm against 600-1800 during the fault, and no layout decision in the window at all. The listener
confirmed: *"Dialogue is in the front, sounds right."*

**Now possible, and cheaper than when this was written.** `spdif-ac3` reports the declared channel
count as of 2026-09-06 (see F7), so the layout no longer has to be inferred from levels at all for
a bitstream source -- the decoder is holding the answer.

**And the levels path had a second fault that this would have masked.** `_start_busmeter` opened
the fan-out at `cfg.inputs` channels; snd-aloop pins a cable to whoever opened it first and refuses
any other geometry, so on an 8-channel bus carrying a 6-channel optical feed the open simply
failed. The meter died, `_input_levels` fell back to the ENGINE, and CamillaDSP reports exact zero
for every input the current mixer does not consume -- which closes a loop: narrowing to 2.0 removes
the evidence needed to widen again. Measured while stuck: -45 dBFS of dialogue on bus channel 2
with the appliance calling the programme stereo and the centre reaching no speaker. Fixed by
opening at the CABLE's width. Do this item anyway -- a declared layout beats a measured one -- but
it is now an improvement rather than a rescue.

**Found by ear, 2026-09-06:** *"the automated 2.1 detection seemed to just misfire in the middle of
the movie."* It had not misfired — it did exactly what it was written to do, with a value that did
not match its own stated intent.

`srcformat` drops a channel once it has been under `SILENT_DBFS` (-70) for `NARROW_AFTER_S`.
Measured on the bus during a dialogue scene of the film:

```
in3 LFE -84.3 dBFS      in4 RL -80.8 dBFS      in5 RR -84.3 dBFS
```

all three below the threshold. Twenty seconds later the active set was `{FL, FR, C}`,
`for_active_inputs()` dropped the RL and RR strips, and the two mains plus the sub that remained
were reported — correctly, for what they were — as **2.1**. The module docstring had said the timer
was "minutes-tolerant by intent rather than seconds-twitchy"; the constant said 20 seconds.

**Mitigated** by raising it to 600 s, which is cheap: the only cost of waiting is a source that
DERIVES a centre and then stops, where the fronts keep `L + C(-3 dB)` until the timer expires. A
genuinely silent C contributes silence, and the first reading takes only what it hears, so a stereo
album never starts wide and waits. Two guards added, one watched failing at the old 20 s.

**The real fix is not a longer timer.** A decoded AC-3 stream *declares* its layout — ffmpeg reads
`5.1(side)` straight off the bitstream and the bridge already knows it — so for this source there is
nothing to infer from levels at all. Inference is right for an analog multi-channel card, where
nobody can know what is plugged in; it is wrong for a source that has told us. The tracker should
take a declared layout when one exists and fall back to levels when it does not, which is the same
shape as F13's role map: **a format supplies the answer, and inference is only for when it cannot.**

One behaviour to keep in mind either way: the tracker's FIRST reading takes only what it hears, so
restarting the engine during a quiet scene starts narrow until the next effect arrives. Widening is
immediate, so it self-corrects within a block — but it means a restart mid-dialogue looks briefly
like the same bug.

### F15. Two rules choosing the engine's profile, each with its own memo of what it chose

- [x] One function answers "which profile should the engine run"; every path that engages one
  asks it and compares against the fact (`STATE.running_profile`), never against its own memo.

**Done 2026-09-27, found by the owner.** They reported: *"playing stereo music which should get the
2.1 routing with the FIR correction, the screen says we're on 7.1"*. The journal:

```
08:59:49  programme is 2.0 (inputs FL, FR); profile -> '7.1 FIR for 2.1'
08:59:51  direct mode engaged (engine capture hw:sndrpihifiberry -> hw:sndrpihifiberry)
```

The capture device did not change, so the profile was the only trigger. `_play` writes
`direct_profile` on every call. `_follow_direct_mode` compared that against `profile_for(owner)`,
which is only the latency half of the answer, so it undid the width rule. The width rule's memo
still said FIR, so it never re-engaged. The engine ran fifteen minutes on the wrong correction, and
the last log line said the right one was engaged.

The existing guards on both rules checked the SOURCE (call ordering, `remember=False` in the text),
and every one of them passed throughout. What holds now:

* `direct.wanted_profile(owner, programme)` is the one owner. Precedence is lip sync first: the
  optical low-latency profile, then `width_profiles`, then `engaged.json`.
* `tests/test_profile_owner.py` ticks both followers together across source × width, and asserts
  the settled profile and that no restart follows it. **Watched it fail** on the old code with the
  appliance's exact sequence, `Plays, in order: ['7.1 FIR for 2.1', '7.1']`.
* `prove-chain` has a new check, "the engine runs the profile the rules choose", fed by
  `/agent/snapshot` `playing.running_profile` / `playing.wanted_profile`. Watched it go red with
  the comparison forced to PASS. On the appliance after deploy it passes, and `live.profile_plays`
  held at 2 for 8 minutes.

**The class, stated so it is recognised next time:** a decision with two writers, each comparing
against a private belief rather than the running fact. The volume slider (2026-08) and the Playback
tab's adopt were the same shape on other fields.

## E. Documentation follow-ups

### E1. A symptom → invariant → guard index — **DONE 2026-08-29**

- [x] AGENTS.md §3 has a third column naming the guard for all 21 invariants, and
      `tests/test_repo_map.py` fails if a named test stops existing.

**Two gaps found by writing the column rather than by believing the table:**

* **`rebind_engines` has no test at all.** "Whoever changes the bus's parameters makes the engines
  let go" is called from `runtime_local.py` and guarded nowhere. Broken, it is a permanent deadlock
  that reads as a channel going quiet rather than as an error — the tee retries a fan-out once a
  second forever and an engine has no reason to exit, while the DAC keeps running.
* **"Exactly one async resampler" is `(partial)`, which is worse than `(none)`** because the row
  reads as covered. Its rate-adjust half is guarded; its "the tee copies, it never resamples" half
  is only implied by a test about opening parameters.

**Guarded against rotting.** A pointer to a renamed test is a `(none)` in disguise and nothing else
can notice, so the map test now checks every `test_*.py::test_*` named in any document still exists.
Verified by renaming one in the table and watching it fail.

### E1a. Two invariants with no guard — **DONE 2026-08-29**

- [x] `tests/test_bus_invariants.py` (10 tests) guards both; AGENTS.md's column names them now.

**`rebind_engines`.** Three tests, and the one that matters asserts the ORDER: stop, wait past one
retry, start. Restarting before the engines have let go leaves the fan-out pinned to the old triple,
which is the deadlock the function exists to prevent — so "both happened" is not the claim. Also
guarded: it must NOT stop playback that was not running (that would be a gap in the audio invented
for nothing, on every bus parameter change), and a release that cannot restart must say so rather
than return cheerfully, since silence with a success value is this bug class exactly.

**The tee copies; it never resamples.** Four tests across the three places conversion could enter:
`source_for` must never resolve to a `plughw:` device, the service unit must hand the tee only raw
devices, the C must keep soft-resample off the capture side (only the OUTPUT may ask, because a DAC
may not accept the bus's rate), and `AsyncSinc` may appear only in the modules that build or read an
engine config.

Verified by breaking all six: a too-short wait, a rebind that stops idle playback, a swallowed
restart failure, a `plughw:` fan-out in the unit, a second soft-resample call in the C, and an
`AsyncSinc` added to `feeder.py`. One failure each.

**Three wrong assumptions on the way, all mine.** `remote` imports `time` inside the function, so
patching `remote.time` raised `AttributeError`; the tee's resolver is `source_for`, not the
`capture_for`/`resolve` I invented; and `camilla.py` legitimately configures a resampler, because it
is a config builder too. Each was a guess about an API instead of a look at it — and each cost one
run of a ten-test file, which is the cheap version of the same mistake.

**One case I invented outright.** I parametrised the source test with a bare `"Loopback"`, which
`source_for` correctly answers with `""` — it is not a resolvable source, and
`test_tee.py::test_an_unresolvable_source_changes_nothing` already covers that. The test asserts the
narrower true thing now: whatever it DOES resolve to must not convert.

### E2. Fold the transcript findings into `docs/backlog.md` — **DONE 2026-08-29**

- [x] The state-ownership class has an entry: six reports across three sessions, the mechanism, what
      2026-08-29 fixed, what still travels, and why each earlier fix closed only one field.

The entry answers the question the backlog exists for — *why did this keep coming back* — and the
answer is that each report was a different FIELD of one fault, so each fix closed one field. That is
what the general guards are for.

## Suggested order

1. ~~**A1, A2, A3, A4**~~ — done. The harness is trustworthy now; everything below can be verified.
2. ~~**B3's key-classification test, C1, C2**~~ — done.
3. ~~**B1, B2**~~ — done.
4. **D3 + D7** — the state-ownership refactor, with B3's remaining tests written first.
5. **D1, D2** — the type split and the single compiler; large, and they make B1/B2 cheaper to
   maintain rather than more expensive.
6. **D4–D6, C5, E1, E2** — comprehensibility work; steady background value, no urgency.
