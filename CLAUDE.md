# Working rules for this repo

See `AGENTS.md` for the architecture and its hard-won invariants. This file is about *method*.

## Write the contract before the first edit

`/change` writes it. A hook refuses the first edit to the audio path or to persisted state without
it. Evidence for every rule here: [docs/agent-workflow-plan.md](docs/agent-workflow-plan.md).

**Always:**

* **GOAL** — a checkable property, not a list of fields to change.
* **INTERPRETATION + ASSUMPTIONS** — every ambiguity and which way you resolved it. If guessing
  wrong is expensive, ask instead.
* **MEASURED** — instrument output pasted, not described. No instrument for it? Build one first.
* **ONE OWNER** — who owns this decision, and are you creating a second? If the same rule needs
  fixing in a second place, consolidate first and fix once — do that even when the second place
  is not what you were asked to touch.
* **GUARD** — name the test. Watch it fail before you fix.

**Audio path** (`linux/*.c`, tee, feeder, bridge, any buffer number in `export.py`):

* **BUFFERS** — `./scripts/chain-latency.sh` before and after, and the diff. Every write block
  ≤ ¼ of the buffer it writes into.
* **CLOCK DOMAINS** — one rate-adapting element per pair of independent clocks; none between two
  cables on the same clock.
* **RT DELTA** — syscall, filesystem touch, log line, allocation or lock added to a
  sample-carrying thread? Say why it is off the deadline.
* **FAIL-SILENT** — exception, or just wrong audio? If wrong audio, name the counter that says so,
  and add it in this change if it does not exist.

**Persisted state:** **OWNER SORT** — appliance fact / desktop preference / design artefact; a
field that is two of these is the bug. **PERSISTS** — what survives a reboot, and which installer
line lays it down.

**A value crossing a module boundary:** **UNITS** — logical or hardware channel index · card name
or index · frames, ms or ppm · absolute dBFS or dB relative to what is being sent.

**Close:** **OUTSIDE OBSERVATION** — what the user will hear or see. `Verified by ear: yes/no/N-A`.
A test count is not evidence about a room; say what is measured, what is inferred, what nobody has
checked yet.

**Then:** nothing speculative and no abstraction for single use — but a counter is never
speculative here. Touch only what the request needs, and clean up only orphans your own change
made. Stop when confused and say what is unclear. Two fixes that each only reveal the next mean
the layer is wrong, not that a third patch is missing.

## No speculation

**Every bug is diagnosed from data, and every fix is proven against the running system.** A
plausible mechanism is not a diagnosis, and a passing test suite is not proof that a change
reached the hardware.

Concretely:

1. **Measure before changing.** Get the counter, the level, the running config, the log line. If
   the instrument to answer the question does not exist, build the instrument first — that is
   real work, not a detour.
2. **State what is measured and what is inferred**, and never present the second as the first. "I
   have not verified X" is a complete and acceptable answer.
3. **Verify against the RUNNING system**, not the source and not a config file. A hot-swap goes
   over the websocket and never rewrites `live.yml`; an out-of-process client builds its own
   `PlaybackService` with no engine attached, so it reads `None` for everything. Use
   `/agent/engine`, which answers from inside the service. It exists because three separate
   investigations stalled without it.
4. **A test that fails is evidence.** When a guard refuses a change, read what it protects before
   touching it — the source-profile matrix has caught at least one change that would have been
   audibly wrong.
5. **A test that passes is not evidence until you have seen it run.** Until 2026-08-29
   `run_tests.py` printed PASS for files whose tests it never called: 325 of this repo's 766 test
   functions were in that state, including every guard around routing, the signal-path plan, the
   source-format matrix and the tuning loop. It is a pytest wrapper now, all 1339 run, and they run in parallel in about 18 s, but the
   habit it should leave behind is the point — a green suite is a claim about the RUNNER unless you
   have watched the specific guard execute. After writing one, run it by name and break the code the
   way the bug shipped to confirm it goes red. That is how the fix itself was verified: with the
   layout guard deleted, the old runner reported PASS and exit 0.
6. **Suspect the instrument before you fix it, and suspect the system before you blame it.** Both
   halves have cost time here on the same day. `prove-chain` reported CHAIN BROKEN on a healthy
   appliance, and the right first move was to measure the speaker rather than loosen the check --
   a -30 dBFS burst in the subwoofer's own band came back only 7 dB below a main, so the check was
   wrong. An hour earlier the opposite: a level check reported "the trims did not land", and the
   temptation was to widen its tolerance. The trims HAD landed; the microphone reading was the
   speaker plus the room, and near the floor that second term was most of the number. Reading it
   back from the engine's own chain gain is what separated the two cases. **Ask which of the two
   you are looking at, and answer it with a measurement, before changing either.**
7. **Audio changes need ears.** Meters, exit codes and quiet logs have each been wrong here.
   Nothing that alters the signal path is "confirmed" until it has been listened to.

### Why this is written down

This was the dominant failure mode of the session that produced most of these fixes. Announced as
fixed, then found still broken by the user:

* the measurement excitation — a fix reasoned from `staggered_excitation` shipped without checking
  that `play_sweep_hotswap` writes a *stereo* excitation, so it corrected nothing;
* the level trims — applied, then found landing on the wrong speakers, because the compiler indexed
  a logical-keyed dict with a hardware channel;
* the glitches — attributed in turn to AirPlay resampling, then a stereo-sized tee buffer, then a
  "needless" 1:1 resampler. All three were wrong, and each was settled by one command against the
  appliance. The real cause was a drift servo with no drift to correct;
* the 2.0-into-5.1 routing — three explanations offered from reading the code. The answer came in
  one request to `/agent/engine`: the mixer showed `out 4 <- in 0`, i.e. `out % 2`, which is the
  measurement excitation override leaking into a routing change.

In every case the running system had the answer immediately and reasoning from the source did not.
The cost was not the wrong fixes; it was the user having to re-report the same fault.

## The standing work list is a task, not a reference

[docs/agent-todo.md](docs/agent-todo.md) holds this repo's own testability and workflow work as
checkboxes, with the evidence for each item. It is written from a review of the whole agent history,
and it exists because the same bug classes kept coming back between sessions that had no memory of
each other.

Treat it as an assignment with a defined end:

* **Keep going until every box is ticked.** Take the first unticked item whose prerequisites are met,
  do it, verify it, tick it, commit, move on — without stopping to ask whether to continue. Stop
  early only if the user says so, if an item needs a decision only they can make (name the decision),
  or if it would interrupt playback and they have not agreed.
* **`[x]` means verified, not written.** A test is done when it has been watched to fail on the
  broken code; an audio-path change is done when it has been heard.
* **Update the file in the same commit as the work**, with what you learned under the item — the
  measured number, the report that turned out to be a different bug, the approach that did not work.
  A finding that contradicts an item rewrites the item rather than being dropped, and a new bug class
  becomes a new box with its evidence before it is fixed. Between sessions, that file is the memory.

## Answer from the instrument, not from a search

Measured over this project's own agent transcripts: 7721 tool calls, 5508 of them Bash, **2421 of
those containing a grep**. Greps for a `def`-shaped pattern account for 607 of them, and `gui_imgui.py` was read 253 times
across its two paths — agents rebuilding the same map of the same code, session after session, and then still
getting the answer wrong because the map is not where the answer was.

The rule is not "grep less". It is **know which instrument answers the question you have**:

| Question | Instrument | Not |
|---|---|---|
| What is the appliance doing right now? | `/agent/engine`, `/agent/cards`, `/agent/config`, `/agent/sources` | reading `remote.py` |
| What does this module own? | [docs/MAP.md](docs/MAP.md), then its docstring — every one names the decision and the bug behind it | greping for `^def` |
| What can I call in it? | [docs/MAP.md](docs/MAP.md) — generated, and a test fails when it drifts | greping for `^def` |
| Where is this symbol used? | one targeted grep for the symbol name | reading the file |
| Does this guard hold? | run it by name under pytest and break the code to see it go red | the suite's exit code |
| What did we already learn about this fault? | `docs/backlog.md`, then `git log` | re-deriving it |

Four habits to drop, each of which has cost real context here:

1. **Reading a 3000-line file to find one function.** There is no longer one to read: `gui_imgui.py`
   was 3795 lines and is 851, `remote.py` was 3050 and is 927, `runtime.py` was 1984 and is 548.
   `tests/split_modules.py` names the modules of both in dependency order. Grep for the symbol,
   read fifty lines around it.
2. **Greping to discover what exists.** That is map-building, and the map is section 2 of AGENTS.md
   plus the module docstrings. Read those once at the start of a task instead of forty greps during it.
3. **Repeating an ad-hoc `ssh antinode.local '...'` diagnostic.** ~500 of those were issued, most of
   them re-deriving the same ground truth with a slightly different inline script. If you find
   yourself composing that script a second time, it belongs in the repo as a command — that is the
   "build the instrument first" rule applied to your own workflow.
4. **Greping SOURCE for an identifier that also appears in PROSE.** This repository's docstrings are
   long and quote the very names you are searching for, so a regex finds the sentence about a call
   as readily as the call. Parse it instead — `ast` knows the difference between an import and a
   mention of one. Paid for four times on 2026-08-29 alone: a docstring counted as a
   `replaces_processing` caller; a comment quoting `from .runtime import X` reported `and` as a
   missing export; a renamed endpoint matched by its own prefix because the character class stopped
   at the hyphen; and a `python -c` one-liner whose nested quoting patched a different check than
   the one intended, so the wrong test went red. Use a heredoc, and read WHICH test failed rather
   than that one did. This rule was already written down — in `docs/architecture.md` section 6,
   the file AGENTS.md warns is stale, which is exactly why nobody read it.

## A fix that does not survive a reboot is not a fix

**Every fix lands in the install path, not just on the running machine.** An appliance that only
sounds right until the next power cut is worse than one that never did, because now nobody knows
which state they are in.

So for anything that changes how the appliance behaves, ask where it lives:

| what you changed | where it has to be persisted |
|---|---|
| a systemd unit directive | `linux/*.service` in the repo — the installers substitute only what differs per machine, so editing the live `/etc/systemd/system` copy is lost on reinstall |
| a system config (journald, ALSA, sysctl) | a committed drop-in file plus a line in `linux/pi-setup.sh` that installs it |
| a kernel cmdline flag | `linux/pi-setup.sh`, idempotently, with a backup — and say out loud that it needs a reboot |
| the tee's C code | committed, and remember `airplay-setup.sh` is what compiles it; a running binary cannot be overwritten while any process holds it |
| a per-machine value (capture device, user, path) | NOT the repo template — the installer patches those in, and `--capture hw:1,0` in the committed unit is a placeholder |

⚠️ **Never `cp` a repo unit template over a live appliance's unit.** The installed copy carries
machine-specific substitutions the template does not have. Doing this replaced a working
`--capture hw:Loopback,1,1 --tap-capture hw:Loopback,1,3` with the template's placeholder
`--capture hw:1,0` and took playback down. To add one directive to a live unit, use a drop-in
(`/etc/systemd/system/<unit>.d/`) or edit that line in place; to change it for good, edit the repo
template and re-run the installer.

`tests/test_pi_scripts.py` guards this: it asserts the installers install what the repo carries.
When you add a fix that has to persist, add the guard in the same commit.

## Rendering a view must never write to the appliance

The desktop is a *client*. Opening a tab, refreshing a list or drawing a control is an observation,
and an observation that changes the room is a bug however sensible its intent.

This has now bitten twice from the same root — a convenience that "helpfully" reconciles state on
render:

* the Playback tab adopts the profile the engine is playing so its own tabs have something to show,
  and that adopt fell through to a hot-swap: opening the tab rebuilt a Playback from the desktop's
  LOCAL state, restarted the engine with it and re-asserted the desktop's fader, so the appliance's
  volume jumped to a saved value and discarded what the physical knob had set;
* the routing autodetect grew the channel count every frame, so a card wider than the chosen
  speaker layout silently rewrote the layout.

Two rules follow:

1. **An action the user did not take is an argument, not an implication.** `_load_profile_worker`
   takes `engage`; the user picking a profile passes it, rendering does not. If a code path can be
   reached by drawing a frame, it may not write.
2. **The engine owns its own state; the UI reflects it.** The appliance persists its master volume
   and has a knob on it, so that number is the truth and the slider is a view of it — reflect while
   the control is idle, write only on a real edit. A write-only control shows a level the room is
   not playing at, and then pushes that stale value back.
3. **That was one field. The rule is every field.** The volume was fixed properly and the other
   fourteen fields of `Playback` were not: the desktop still composes fs, channel count, layout,
   loudness, makeup, crossover, LF drives, per-channel gains and delays and the profile name out of
   its own `settings.json`, restores them at launch, and sends the lot to whatever it connects to.
   That is why the same complaint keeps coming back in new clothes — an output that reverts to
   loopback, a 5.1 choice that comes back as 2.1 after a restart, two interfaces disagreeing about
   which profile is engaged. **When you touch any persisted field, decide which machine owns it
   before you decide anything else** (AGENTS.md, "Where state lives"). Appliance facts are stored on
   the appliance and read back; desktop preferences never travel. A field that is both is the bug.

## The appliance's storage is an SD card. Treat every write as expensive

Measured on the reference Pi: **1982 write operations accounting for 73.6 seconds of device
time** — 37 ms of device time for an average write, and far worse in the tail. That is a
wear-levelling pause, and it is long enough to be an audible fault in a real-time audio path. Two
of this project's symptoms traced straight to it: the glitches, and a physical volume knob that
felt intermittently laggy because every detent wrote a file.

Rules, in the order they matter:

1. **Never write to disk from a real-time or input path.** Not a log line, not a `stat()`, not a
   settings file. `antinode-tee`'s copy loop did both a `stat()` on its `--watch` file and an
   `fprintf` to journald; the knob's evdev reader wrote `volume.json` on every detent, so a fast
   turn blocked the reader and events queued in the kernel buffer. Both now happen on a separate
   thread. If a path can be reached while audio is flowing, it does not touch the filesystem.
2. **Debounce anything that persists user state.** One write per *gesture*, not per event: the
   knob's level is saved once the hand has been still for two seconds. The cost of that choice is
   stated plainly — a power cut within two seconds of a turn loses the last level, which is
   cheaper than the wear and the jitter.
3. **Logs go to RAM.** journald is pinned to `Storage=volatile`
   (`linux/journald-antinode.conf`), because `Storage=auto` means "persistent if
   `/var/log/journal` happens to exist" — and on this Pi it does exist, so the journal landed in
   RAM by luck rather than decision. What matters on an appliance is the last few minutes when
   something sounds wrong, not a permanent record.
4. **A chatty service is a wear problem, not just noise.** `antinode-tee` was **86% of every log
   line on this system** before its reporting was aggregated onto a ten-second tick. Counters are
   monotonic, so aggregating loses nothing but the ability to say which second inside the window.
5. **A log line written while you are measuring can be the fault you are measuring.** This is the
   SD-card rule and the instrument rule meeting: a report emitted from a real-time loop costs a
   syscall, plus a journald IPC round trip, plus — if it lands on storage — a wear-levelling pause
   averaging 37 ms. `antinode-tee`'s xruns arrived at exactly the cadence of its own once-a-second
   logging, and that match is what identified them. So when a periodic dropout shows up at
   suspiciously close to your reporting interval, suspect the report before the audio.

   Where writes actually land on the reference appliance, measured rather than assumed:

   | path | backing | safe from a real-time path? |
   |---|---|---|
   | `/tmp` | tmpfs | yes — RAM |
   | `/dev/shm` | tmpfs | yes — RAM, and what `toslink-record.sh` uses |
   | journald | `Storage=volatile` (`linux/journald-antinode.conf`) | yes — RAM, **by that drop-in only** |
   | `/` | `/dev/mmcblk0p2`, ext4 | NO — SD card |

   Two traps in that table. `/var/log/journal` EXISTS on this machine, so if the drop-in is ever
   lost the default `Storage=auto` silently means *persistent*, and every service's stderr becomes
   an SD write from the audio path. And redirecting a test's output to a file is only free because
   `/tmp` happens to be tmpfs here — on a machine where it is not, `> /tmp/run.log` inside a
   measurement is the measurement writing to the SD card. **Check `findmnt -no SOURCE,FSTYPE <path>`
   before believing a log destination is free.**

   `/proc/diskstats` gives write counts and device-time per device; `findmnt -no SOURCE /` says
   what the root filesystem actually is (`mmcblk*` is an SD card). An SSD changes the arithmetic,
   not the rules.

## The real-time traps live in one file, and it is a duty to keep it current

[docs/realtime-audio-traps.md](docs/realtime-audio-traps.md) is the accumulated list of what has
gone wrong in this appliance's audio path — buffer sizing, control loops, library contracts,
measurement method — each with the measurement that settled it. **Read it before writing or editing
anything that carries samples.**

It exists because most of its section 1 was learned twice. A finding that is not written down will
be rediscovered, and the rediscovery costs an evening of bad audio rather than an hour of reading.

Keeping it current is part of the work, in the same commit as the work:

* **Anything that took more than an hour to diagnose gets an entry**, with the measurement and the
  number that turned out to be wrong. A trap without its evidence is folklore, and folklore is what
  sent one investigation hunting the cost of a buffer doubling that had never happened.
* **A contradicting finding REWRITES the entry** rather than being appended after it. Two
  conflicting paragraphs are worse than one wrong one, because the reader cannot tell which is
  current.
* **If a code comment and that file disagree, the code wins** and the file is fixed in the same
  commit.

## A new component ships with its instruments, or it is not finished

**Every new part of the audio path arrives with the counters that would catch it failing.** Not
after the first bug — with it. This has cost this project more time than any other single habit:
something new goes in, it works, and then weeks are spent inferring its behaviour from the symptoms
of the parts around it.

`spdif-out` is the case that finally made the rule. It shipped with fill min/max, dropouts, unlocks,
xruns and a ratio trace — genuinely well instrumented for a control loop — and it still cost most of
a day, because it measured its own LOOP and not its own INPUT. The symptom was "the ring empties and
the ratio wanders ±1000 ppm". The diagnosis needed one number it did not have: how long its reads
waited. Ten lines, added at the end of that day, turned "something upstream stalls" into "1.6 times
a second a read waits 51 ms" — and along the way exonerated the SD card, the optical link, ffmpeg,
and the scheduler, each of which had been separately provoked, measured, and cleared.

So, for anything new that carries or touches audio:

1. **Count what it consumed and what it produced**, and report both on a slow tick with the window
   stated. A rate you can divide is worth more than any instantaneous reading.
2. **Time its inputs, not just its state.** A queue that empties tells you nothing about why. The
   gap between arrivals tells you which stage owns the fault, and it is the difference between a
   bisection and a week of guessing. Buckets are enough: one comparison each, and "how long, how
   often" is the only question ever asked.
3. **Report min and max over the window, never only the current value.** The current value of a
   thing that oscillates is a coin toss; `fill 2048` and `fill 2048 (0..4096)` are different facts,
   and only the second one is a fact about the system.
4. **Count every silent recovery.** `snd_pcm_recover`'s third argument is `silent`; anything that
   heals itself must say so, or every other counter honestly reads zero while the audio breaks.
5. **Say what the component could not do, not just what it did.** Frames dropped, blocks skipped,
   waits that expired — the absence of these is what makes a broken component look healthy.
6. **Keep the instrument off the deadline.** Counters on the real-time path, formatting and I/O on a
   housekeeping thread. See "Instrument the RUNNING service, from inside it".

The test of whether a component is instrumented is not whether it prints something. It is: **when
this misbehaves, will its own output name the cause, or will somebody have to bisect the pipeline
around it?** If the second, it is not finished.

## A run of layered errors means the design is wrong, not that the next patch is missing

When each fix only exposes the next one, stop. That pattern is not bad luck and it is not progress;
it is the signal that the thing being patched should not exist.

**The tell is that the errors are all in machinery you added, not in the original problem.** Fixing
them feels like progress because each one is a genuine bug with a genuine fix. It is not progress,
because the whole layer is scaffolding.

It cost most of an afternoon on 2026-09-05, building the TOSLINK clock bridge. The loop had to
reconcile the TV's crystal with the Pi's. The test set snd-aloop's `PCM Rate Shift` to 100200 --
**2660 ppm**, about twenty-five times what a real pair of 48 kHz crystals differs by. At that size
the deliberately slow control loop cannot acquire before its buffer saturates, so a feed-forward
frequency estimator went in to fix it. Then: the estimator was circular and read +0.0 ppm for forty
seconds; then its window was corrupted by elastic buffering upstream and read "TV 52001 Hz" on a
48 kHz cable; then the seed needed a validity gate; then the gate needed an agreement check. Four
rounds, every one a real bug, none of them a bug in the actual product. **The requirement they were
all serving was invented by the test.** At a realistic ±200 ppm the plain loop's buffer excursion is
about 75 frames against a 4096-frame target -- a non-problem, and the entire layer was unnecessary.

Worse, the noise drowned out the defect that *was* real and was sitting in the original design:
ffmpeg delivers AC-3 in 1536-frame blocks, so the error signal carries a ±768-frame sawtooth at
31 Hz, and the proportional gain turns that straight into ~1500 ppm of pitch modulation inside the
audible roughness band. The phase-detector filter every control loop of this kind has was simply
missing. Hours went into scaffolding while the actual fault sat untouched.

So:

1. **Establish the real operating range before any test drives a design decision.** A test harder
   than reality manufactures requirements, and requirements manufacture machinery. Test the extremes
   too -- but as a question about graceful degradation, clearly labelled, never as the case the
   architecture is sized for.
2. **Count the rounds.** Two consecutive fixes that each only reveal the next are enough. Stop,
   write down what the system is actually required to do, and ask which of the parts now present
   would exist if it were being designed from that statement.
3. **Ask what the added layer is protecting against, in numbers.** If the answer is a figure from a
   synthetic test rather than from the hardware, delete the layer.
4. **The user can see this from outside before you can.** Being told "you're in a loop of layered
   errors" is the correction landing late, not early. Treat a second failed patch as the prompt.

## Measurement traps that have already cost time here

1. **A relative log window re-counts events across overlapping trials.**
   `journalctl --since "45 sec ago"` after a test that itself takes ~25 s reports the same lines
   again on the next trial — three consecutive trials returned *exactly* 332 frames, which is what
   exposed it. Capture a timestamp at trial start and cursor from that.
2. **`ps`/`top -n1` CPU is a since-boot average, not a rate.** It quantises to multiples on short
   samples: 10%/20% alternating readings were an artefact. Take deltas from `/proc/<pid>/stat`.
3. **`avail_max` in `/proc/asound/.../status` is a high-water mark since the stream started**, not
   a current level. Reading it as "nearly wrapping" was wrong; sample `delay` over time instead.
4. **A throttled report is not the event rate.** "1 xrun per second" was the reporting cadence; the
   real rate was 4–10/s. Make aggregated lines state their own window.
5. **A quiet log proves nothing when the writer is silent by construction.** `snd_pcm_recover`'s
   third argument is `silent`; the tee healed capture xruns and told nobody, so every other counter
   honestly read zero for hours.
6. **Provoke the fault rather than waiting for it.** Six fsync'd 24 MB writes to the SD card
   reproduced the audio glitches on demand and turned a week of "random scratches" into a
   before/after number in minutes.
7. **High variance beats short windows.** Drops ranged 2–13 per 45 s with no stimulus. Any change
   judged on one short window is judged on noise.
8. **The instrument can cause the fault it reports, and in a pipeline it usually does.** This is
   not only about logging cost. Anything inserted into a real-time chain changes the chain: a
   reader that drains a pipe in 1 MB gulps sees different write sizes than one reading 1024 frames,
   and both differ from the consumer the code will actually have. Measured on this appliance, same
   ffmpeg, same TOSLINK source, two instruments: one reported 1536 frames every 32.4 ms, the other
   2013 frames every 41.9 ms. **Neither is "ffmpeg's behaviour" — each is that instrument's
   behaviour convolved with ffmpeg's.**

   The same applies to what you attach at the far end. Standing an `arecord` on a cable to act as
   its consumer gives it a non-real-time reader with a 6000-frame default period, where production
   has `antinode-tee` under SCHED_FIFO. Dropouts measured against the stand-in may be the stand-in.

   So: **prefer the numbers the production code reports about itself** — `spdif-out`'s own fill
   min/max is a better sizing input than any external probe, because it is the thing that will
   actually starve. When an external probe is unavoidable, say in the write-up which reader
   produced the number, and never size a buffer from a probe whose read pattern differs from the
   consumer's. Verify a suspected observer effect by removing the instrument and checking the
   symptom with the counters that were already there.

8. **An idle appliance is a different system, and it can rank your options backwards.** On
   2026-08-30 four CPU-affinity configurations were measured against tee drops with nothing
   playing, and pinning each real-time process to its own core looked like a 62% improvement
   (464 → 178 frames a minute). Under a real programme the ranking INVERTED: the pinned
   configuration dropped 484 frames a minute and the shipped one dropped **zero**. The change was
   deployed on the strength of the idle numbers and made the user's stereo audibly worse while
   they were listening to it.

   Silence is not a light load — it is a *different* load, with the servo hunting round a signal
   that has no content to lock to. And an A/B you can run **without restarting anything**
   (`taskset -pc` on a live pid) is worth far more than a cleaner-looking one that needs a service
   restart, because you can run it under the real conditions instead of the ones you can arrange.

   **Then trap 7 collected on the same afternoon.** The corrected A/B was one 60 s window per arm:
   484 frames pinned, 0 shipped. A five-minute window on the shipped configuration then measured
   **292 frames a minute** — so the 0 was a lucky minute of a high-variance process and the
   comparison established nothing in either direction. Two measurement errors in a row on one
   question, the second one made while writing up the first. When a quantity varies this much,
   *one window per arm is a coin toss however careful the rest of the method is* — interleave
   several long windows per configuration, or do not claim a ranking.

## Instrument the RUNNING service, from inside it

An out-of-process client builds its own `PlaybackService` with no engine attached, so `levels()`
and `GetConfigJson` both return `None` — three investigations stalled on this before `/agent/engine`
existed. `/agent/stacks` reports per-thread Python stacks and the per-part telemetry frame cost the
same way.

**And an instrument must not become the fault.** One journal line per event, inside a real-time copy
loop, is a syscall and an IPC round trip whose cost depends on how busy the logger is — the tee was
86% of every log line on this system. Aggregate onto a slow tick, and keep the filesystem and
`stderr` off the audio thread entirely (`housekeeping` in `antinode-tee.c`).

## A config that is correct is not a system that is keeping up

`prove-chain.py` asks whether the engine is configured right. It cannot see whether the engine is
DRAINING. On 2026-08-30 a rebooted appliance passed every check there is — right profile, right
routing, right filters, snapshot byte-identical to the pre-reboot capture, four PASSes — while
dropping about **5% of its input stream, continuously**, because its rate servo had locked onto a
fan-out nothing was writing to yet.

The only thing that showed it was `/agent/engine`'s servo block: buffer level 7164 against a target
of 2048, capture rate estimated at 47746 against a 48000 source. 48000 − 47746 is 254 frames a
second, and `antinode-tee` was logging about 240 dropped per second with "consumer not ready". The
arithmetic matching is what turned a suspicion into a symptom worth chasing.

**The cause is still open, and the first two answers were both wrong.** "The units are not ordered"
came from grepping the unit FILE and missing the drop-in directory beside it, where the ordering had
been since July — `systemctl show <unit> -p After` is the instrument, and *grepping one file to
conclude something about the effective configuration is the same error as reading source to answer
a runtime question*. The second answer, the program feeder, is contradicted by `run`'s own ordering.
What shipped is a watchdog on the SYMPTOM, which is the honest thing to ship when the symptom is
measurable and the cause is not.

So, after anything that restarts the engine — a reboot above all:

1. **Read the servo, not just the verdict.** `level` should sit near `target`. Far above it and
   the engine is not consuming; far below and it is starving. A flat reading is worse than a moving
   one: a servo that is not hunting is not servoing.
2. **Check the tee's drop lines against a CURSOR**, never a relative window (`--since "45 sec ago"`
   re-counts across overlapping trials — see the measurement traps above). A healthy appliance logs
   ~120 frames a tick; 2400 is a fault.
3. **CPU first, to rule it out.** Load average and a `/proc/<pid>/stat` delta take one command and
   tell you whether "consumer not ready" means starvation or a rate mismatch. It was 6% of one core.
4. **Restart ONE component to localise it.** Restarting the engine and not the tee is what
   identified a race rather than a fault in either service.
