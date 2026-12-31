# AGENTS.md — read this before touching anything

Core rules

1. Do not speculate about the codebase.
    * Read the relevant code before making claims about how it works.
    * Search for definitions, callers, tests, configuration, and related implementations as needed.
    * Do not invent APIs, functions, files, configuration options, behavior, or architectural constraints.
    * If something cannot be verified from the repository or authoritative documentation, say that it is unknown.
2. Understand before changing.
    * Identify the root cause or required behavior before editing code.
    * Inspect nearby code and existing patterns before introducing a new pattern.
    * Prefer the smallest change that correctly solves the task.
    * Do not refactor unrelated code unless necessary for correctness.
3. Test behavior, not assumptions — **always aim to prove implementations actually work**.
    * Never stop at "it compiles" or a narrow mock when the real path can be exercised locally.
    * Prove changes through the real entry points: end-to-end backend/API calls against a real temp store, real DSP/C binary execution, and live browser inspection for UI changes.
    * For bug fixes, add or update a test that reproduces the bug when practical.
    * For new behavior, add tests covering the expected behavior and important edge cases.
    * Run the relevant tests after making changes.
    * Run broader checks when the change could affect other components.
    * Never claim that code works unless it has been verified; explicitly call out anything that could not be proven (e.g. hardware off-network).
4. Treat failing tests as evidence.
    * Do not dismiss, disable, loosen, or delete a failing test merely to make the suite pass.
    * Determine whether the failure exposes a defect in the implementation, the test, or an outdated expectation.
    * If an existing test must change, explain why the intended behavior changed.

Verification

Before declaring a task complete:

* Inspect the final diff.
* Run the tests relevant to the changed code.
* Run formatting, linting, type checking, or build checks used by the project when applicable.
* Check for unintended changes.
* Confirm that the implementation satisfies the original request.

If a check cannot be run, explicitly state:

* which check was not run;
* why it could not be run;
* what remains unverified.

Do not describe work as “done”, “fixed”, or “working” when relevant verification has not succeeded.

Evidence and uncertainty

Distinguish clearly between:

* Observed: directly verified from code, tests, logs, or documentation.
* Inferred: strongly implied by observed evidence but not directly verified.
* Unknown: insufficient evidence exists.

When investigating a problem, prefer gathering evidence over proposing explanations.

Do not turn a plausible explanation into a factual statement.

Repository navigation

Before implementing a change:

1. Read the relevant AGENTS.md files and repository documentation.
2. Locate the implementation being changed.
3. Locate its callers or consumers when relevant.
4. Locate existing tests.
5. Search for analogous implementations elsewhere in the repository.
6. Check configuration, schemas, interfaces, and generated types when relevant.

Do not assume that a filename, symbol name, comment, or user description accurately reflects runtime behavior.

Implementation

Follow existing repository conventions unless there is a concrete reason not to.

Prefer:

* existing abstractions over parallel abstractions;
* existing dependencies over new dependencies;
* explicit code over clever code;
* local changes over broad rewrites;
* fixing root causes over masking symptoms.

Avoid:

* speculative defensive code for scenarios not demonstrated by evidence;
* compatibility layers without an identified compatibility requirement;
* silent fallbacks that hide errors;
* catch-all exception handling;
* unrelated cleanup mixed into functional changes;
* comments that merely restate the code.
* duplication of logic - create reusable services instead

If requirements are ambiguous but the repository provides a clear established pattern, follow that pattern. If a consequential ambiguity cannot be resolved from available evidence, surface it rather than silently choosing an interpretation.

Tests

Tests should demonstrate externally meaningful behavior whenever practical.

For a bug fix:

1. Identify the failure mechanism.
2. Add a regression test that fails for the broken behavior when practical.
3. Implement the fix.
4. Confirm the regression test passes.
5. Run relevant surrounding tests.

Do not overfit tests to the implementation.

Avoid mocks when a lightweight real implementation provides a more meaningful test. Mock external systems, nondeterministic dependencies, or expensive boundaries where appropriate.

Test important failure paths and boundary conditions, not only the happy path.

Documentation

Update documentation when the change alters:

* public behavior;
* APIs;
* configuration;
* deployment procedures;
* architectural assumptions;
* developer workflows.

Do not document behavior that has not been implemented and verified.

Scope

Stay within the requested scope.

You may fix an adjacent issue without asking only when it is:

* clearly a defect;
* low risk;
* directly related to the requested change; and
* necessary for the requested implementation or verification.

Otherwise, mention the issue separately instead of modifying it.

Completion report

At completion, summarize:

* what changed;
* why it changed;
* tests/checks that were run and their results;
* any remaining uncertainty, limitation, or follow-up.

Keep the report factual. Do not claim successful verification without evidence.

The full development manual is [docs/architecture.md](docs/architecture.md) — read it second.
**Know that it is stale on the appliance's audio path**: it predates the loopback tee
(`linux/antinode-tee.c`, `src/corrector/tee.py`), `src/corrector/devices.py`, and the engine
group (`src/corrector/playback.py`). In particular its rule "exactly one `Camilla` instance per
process" is superseded on multi-card systems: it is one engine per *output card*, and
`PlaybackService` owns the group. Section 2 below is the corrected map. If you change the
architecture, update architecture.md — it went stale because nobody did.

[docs/backlog.md](docs/backlog.md) holds detailed post-mortems (the tee, the source-follows-routing
work, the wedged-cable investigation). When something audio-path-shaped goes wrong, check whether
it has already gone wrong there.

[docs/agent-todo.md](docs/agent-todo.md) is the standing work list for this repo's own
testability and agent workflow, written from a review of the whole agent history. It is a checkbox
list to be worked to completion, not a reference — see its "How to work this list", and CLAUDE.md.
Read it before adding a test or reaching for a refactor: it says which guards are missing and why.

---

## 1. What this is

**Antinode** (Python package `corrector`): DIY mixed-phase room correction. Measure a room with a
calibrated mic, design FIR correction toward a psychoacoustic target, play through it live via
CamillaDSP. It goes past magnitude EQ on purpose — bounded excess-phase correction, common-pole
modal *decay* control (shorten the ring, not just flatten the peak), and mode-classified
low-frequency control that drives the loudspeakers so the worst room modes are not excited in the
first place. The flow is Measure → Correct → Playback → Diagnose, with a Routing tab for the
configured (unmeasured) half — crossovers, PEQ, tactile outputs.

Deployment reality: a macOS desktop app that also drives a **headless Raspberry Pi appliance**
(`antinode.local`) over HTTP. The appliance plays continuously, resumes its last playback on boot,
and currently drives **five corrected outputs from ONE card** — a HiFiBerry DAC8x
(`hw:sndrpihifiberry`), with an LR4 crossover at 80 Hz to the subwoofer on logical channel 3.
**It is somebody's actual stereo. Breaking it is breaking their music.**

It was a 2.1 across two USB cards (`Audio` and `Audio_1`) and this page said so until 2026-09-05,
which is why the multi-card machinery below is not hypothetical: the per-card engine, the clock
independence, the `remapped_for_device` split between logical and hardware channels all exist
because that configuration was real and can be again. `tests/test_source_profiles.py`'s
`_stereo_21` fixture still mirrors it, deliberately.

## 2. The mental model

The pipeline has a seam in the middle, and the seam is absolute: **Python never touches a sample
in real time.** It measures, designs, compiles a CamillaDSP YAML config plus FIR wavs, and
supervises the engine process over its websocket. Real-time audio is entirely CamillaDSP's job.

Process topology: the GUI is always a client. It talks HTTP to the audio service (`remote.py`),
locally over 127.0.0.1 or across the LAN to the Pi — same API either way (`runtime.py` is the
seam; `RT()` in `gui_imgui.py` is the only place that decides local vs remote).

### The appliance's audio path — the part architecture.md does not have

```
AirPlay (shairport) ─┐                      a measurement writes here too,
                     │                      with the feeder paused
hardware input ──────┤ feeder.py            (one snd-aloop cable, one writer)
  (optical, line)    │ copies it            │
                     ▼                      ▼
                   THE BUS: hw:Loopback,0,0 (written) / hw:Loopback,1,0 (read)
                     │
                     │  ONE reader -- a hw: capture admits exactly one
                     ▼
antinode-tee (linux/antinode-tee.c)     negotiates rate/format/channels with the
      |  copies every frame to           bus, re-asks on every reopen; never
      |  private snd-aloop fan-outs      resamples (see invariants)
      +--> fan-out 1 --> CamillaDSP engine A --> output card 1, its own clock
      +--> fan-out 2 --> CamillaDSP engine B --> output card 2, its own clock
      +--> fan-out 3 --> live tap (spectrum / meters)
      +--> fan-out 4 --> bus meter (routing-independent per-input levels)
                          opened at the CABLE's width, never the routing's -- snd-aloop pins a
                          cable to whoever opened it first and refuses any other geometry, so
                          asking for `cfg.inputs` channels on a wider bus fails outright

  On the reference appliance today there is ONE output card, so engine B and fan-out 2 are idle.
  `tee.FANOUT_ROLES` owns which cable is which and a test fails when the unit disagrees with it.
```

Four facts, each verified in source, each of which the 2026-07-31 session broke by not knowing:

1. **The tee is the single reader of the program source** (`linux/antinode-tee.c`). It exists
   because dsnoop's shared ring jitters delivery when two clients read it (40–48 kHz capture-clock
   excursions, dropouts, the moment a live tap attached), and a raw `hw:` capture admits one reader
   anyway. Each engine and the live tap read their own private fan-out subdevice. On a multi-card
   system the tee is what makes a non-loopback source work *at all* — without it the mains engine
   holds the DAC's input and the sub engine finds it busy.

2. **One CamillaDSP engine per output card** — the "engine group", owned by
   `playback.py:PlaybackService`. A card is a clock domain: its own crystal, drifting tens of ppm
   against every other, and ALSA `type multi` does no compensation. The rule of the module: a
   caller names *what it wants playing*, never how many engines that is. `CAM.running()` is the
   primary engine only; before `PlaybackService` existed, a dead second card left the API
   reporting `corrected` while the sub was silent. **Merging cards into one `type multi` PCM was
   tried and removed** — no clock compensation, and it gave the system a second way to describe a
   routing that the per-strip patchbay already describes better.

2a. **A running value is not a capability, and a range is not a value.** ALSA reports the *pinned*
   parameters to everyone once a stream is open, so a card the appliance is itself using answers
   with whatever it happens to be doing. `devices.card_channels` asks `--dump-hw-params`, takes the
   TOP of the range, and keeps the widest answer ever seen — a narrower one is always a pin, since
   hardware does not lose channels. This is not theoretical: the 8xOUT HAT reported 2 channels in
   both directions for weeks because our own programme feeder held its capture at 2, and the
   Routing tab drew L and R for an eight-output card.

2b. **On a shared-DAI card, capture and playback width is ONE decision.** The 8xOUT is four stereo
   I2S data lines; whichever direction opens first pins the channel count for both, and only even
   counts open at all. So a 2.1's three channels can never be opened on it (rounded up to four),
   and the programme feeder's channel count silently decides the DAC's.

2z. **Every config is checked at the choke point, not by its builder.** FIVE paths build a
   CamillaDSP config -- the primary start, the per-card builder, the measurement hot-swap, the
   routing follow, the volume-only swap -- and each is correct in isolation, which is precisely why
   unit tests never caught any of the three times one shipped a config missing something essential
   (a secondary engine with no Conv filters, so a sub ran uncorrected for a session; a routing
   change carrying the measurement excitation's sends; a routing change that dropped every Conv
   filter). `export.config_problems` states what a config must never be and
   `CamillaWS.set_config_json` REFUSES one, because playing on uncorrected is worse than not
   swapping. Non-regression is the half self-consistency cannot reach: a config with no
   corrections is well-formed, and wrong only against the one it displaces. Measurement passes
   `replaces_processing=True` -- an explicit statement of intent, so a new caller has to say what
   it is doing rather than inherit a licence to strip filters.

2c. **What the design computes must reach the engine.** `inter_channel_align` produces per-channel
   level trims and delays; they are keyed by LOGICAL channel and every compiler remaps strips onto
   a card's local channels, so `lf_source_channel` is what carries the logical number across that
   remap. Both halves have been dropped on the floor at different times — once by a compiler branch
   that took neither argument, once by indexing a logical-keyed dict with a hardware number, which
   put the rears' trims on the subwoofer. Verify against the RUNNING config, not the source.

3. **The tee's source is ALWAYS the bus; the program is brought TO the bus** (`feeder.py`). The
   tee's source used to follow the routing's capture device, and that coupled everything sharing
   the tee to where the music came from — measurement broke whenever the program was not the
   loopback, and measuring the speakers then required changing the program source, which is
   backwards. AirPlay writes the bus directly (shairport's output device already is
   `plughw:Loopback,0,0`); a hardware input is copied onto it by the same `antinode-tee` binary in
   a one-output role, supervised as a child of the audio service. A measurement pauses that child.
   Consequences worth knowing: the tee never restarts for a source change, the fan-outs never
   change parameters, and the engines are never touched by a measurement. **Do not try to switch
   the tee for a measurement** — it was tried three times and silenced every output each time,
   because restarting the tee closes the fan-outs and every engine's capture dies with them. The
   bus's *parameters* do still follow the program source, because snd-aloop pins a cable to
   whoever opens it first and the tee opens first.

4. **`devices.py` is the single owner of "what is this audio device"** — address parsing,
   `running()` (from /proc/asound, empty when idle), `capabilities()` (from
   `--dump-hw-params`, answers in RANGES), `params()` (running if running, else capabilities).
   Nothing outside it parses an ALSA device string or reads /proc/asound. This question previously
   had five independent implementations; when the source changed from a 44.1 kHz S32_LE loopback
   to a 48 kHz S24_3LE optical input, three of them were still answering for the loopback and the
   appliance went silent from both cards.

### Where state lives, and who owns it

The desktop is a client (section 2). That is stated everywhere and enforced almost nowhere, because
the desktop *also* persists its own copy of the appliance's state and restores it on launch. This is
the source of a bug class the user has reported at least six times across three sessions — "I select
the USB output for the Pi and it keeps reverting to loopback", "I switch to the 5.1 correction, then
restart and the profile reverts to the 2.1 profile", "the web remote shows the 5.1 profile active and
the Mac keeps showing the 2.1 one", "opening the Playback tab changed the volume".

Every one of those is the same shape: **a fact about the appliance is stored on the desktop, restored
from there at launch, and pushed back.** The stores, and who genuinely owns each:

| Store | Where | Owns | Also holds, wrongly |
|---|---|---|---|
| `hardware.json` | both, per host | the routing. Read/written through `Runtime.get_config`/`put_config`, so the appliance's copy is authoritative when the target is the appliance | — this one is right, and is the model |
| `engaged.json` | appliance | which profile/mode is engaged; survives the desktop being closed | — |
| `volume.json` | appliance | the master fader, including what the physical knob set | — |
| `profiles/` | both | the desktop DESIGNS them, the appliance PLAYS them; `test_profile_sync.py` states the direction | — |
| `settings.json` | **desktop only** | desktop preferences: window state, calibration file path, design parameters | **`layout`, `volume`, `makeup`, `loudness`, `loudness_ref`, `play_mode`, `active_profile`, `n_channels`** — all appliance facts, not namespaced by host, restored at launch and imposed on whatever the desktop then connects to |

And `Playback` is a whole-state snapshot, not a command: `gui_imgui.py` composes fifteen fields from
the desktop's `U` — fs, channel count, loudness, makeup, crossover, LF drives, per-channel gains and
delays, profile name — and `RT().start(pb)` sends the lot. `_overlay_current_routing` on the appliance
then patches back the few fields it must defend. One field has been fixed properly: the master volume
now ADOPTS the engine's level rather than imposing the desktop's (`gui_imgui.py`, and the reasoning
in CLAUDE.md). The other fourteen have not.

**The rule.** When the target is the appliance, the appliance is where the state lives and the desktop
is a view of it. Concretely, before you add or touch a persisted field, ask which of the three it is:

1. **An appliance fact** (what is playing, at what level, through which routing, in which layout) —
   it is persisted on the appliance, read back through `Runtime`, and the desktop reflects it. It does
   not belong in `settings.json`.
2. **A desktop preference** (which tab is open, where the calibration file is, design parameters not
   yet applied) — `settings.json`, and it must never reach the appliance.
3. **A design artefact** (a measurement, a profile) — authored on the desktop, sent explicitly, and
   never deleted from the appliance by a sync.

If a field cannot be sorted into one of those, that is the bug: it is being used as two things at once.

## 3. Load-bearing invariants

Break any of these and the result is not an exception — it is wrong audio or a wrong measurement,
silently. Each one is enforced somewhere; each was bought with a real failure.

| Rule | Broken, it looks like | Guarded by |
|---|---|---|
| One owner per hardware fact. `devices.py` answers device questions; `analyze.reference_level` owns the display's 0 dB; one author for the CamillaDSP `devices` stanza; `layouts.py` decides channel counts. | The 0 dB decision had SEVEN independent owners; fixing the sub's plot in one put the Correct tab 18 dB out of step with Measure. The device question had five; a source change had to be fixed in each separately. | `test_align.py::test_one_owner_for_the_display_reference`, `test_source_profiles.py::test_the_devices_stanza_has_one_author` |
| The appliance owns every fact about what it is playing; the desktop reflects it and requests changes. A desktop launch is not a reason to change what the room is doing. | Six reports across three sessions: an output device that reverted to loopback, a 5.1 selection that came back as 2.1 after a restart, the Mac and the web remote disagreeing about which profile was engaged, and opening a tab moving the volume. See "Where state lives" above. | `test_no_write_on_render.py` (all 4), `test_survives_restart.py`, `test_state_ownership.py` |
| **Latency is free for music and load-bearing for surround.** A 2.0/2.1 music source (AirPlay, UPnP, Bluetooth) may buffer as deeply as it likes; the TOSLINK surround path may not, because its audio has to stay in lip-sync with the picture the TV is showing. Size `spdif-out`'s ring and ALSA buffer against that budget, not against comfort. | Audio drifting visibly behind the picture. It degrades gracefully and silently -- no xrun, no counter, no meter moves -- so it is only ever caught by a person watching a face speak. Broadcast practice puts detectable lag near 100-125 ms and objectionable near 185 ms, and the TV's own video processing spends part of that before this chain starts. | `test_pi_scripts.py::test_the_toslink_bridge_is_sized_for_lip_sync` |
| The bus has ONE writer and therefore one owner (`arbiter.py` decides, `feeder.py` executes). Every producer gets its own cable. | shairport wrote the bus directly and so did the feeder, so "whoever opened first wins" was the actual policy: a probe returned EBUSY, and a hardware input and AirPlay could not coexist at all. | `test_arbiter.py::test_a_stream_takes_the_bus_from_the_hardware_input` |
| Activity is "is a WRITER streaming", never "is this cable open". | snd-aloop mirrors a cable's two ends, so asking about either end means the feeder's own reading answers yes — the arbiter detects itself, the source never looks idle, and the bus is never handed back. Observed live. | `test_arbiter.py::test_activity_asks_about_the_WRITER_and_not_about_the_cable` |
| **A level is judged against what is being SENT to it, never against a fixed dBFS figure.** The programme's own level moves over 60 dB and every output moves with it. | Four times, always a healthy speaker accused: the response plot lifted the subwoofer 44.7 dB; the level matcher pooled a sub probed at 40-120 Hz with mains probed at 500-2000 and drove a real subwoofer to -35 dB one calibration at a time; `prove-chain` called that same healthy sub dead at -96 dBFS, and then called all four surrounds dead during a dialogue scene. An instrument that cries wolf during normal listening stops being read. | `test_level_match_stays_in_band.py`, `test_level_reading_subtracts_the_room.py`, `test_prove_chain.py::test_a_quiet_passage_does_not_call_a_subwoofer_dead` |
| The signal path is solved ONCE, as a chain (`plan.py`), and checked against the machine (`plan.verify`). A device answers about itself; only the plan answers about the system. | The links are coupled — snd-aloop fixes a cable to whoever opens it first — so two correct local answers can be an incompatible system. The tee read the optical input right (48000/S24_3LE), the sub's engine read its fan-out right (its own stale pin), the tee could then never open its end, and the sub played an empty cable for a session while every component reported success. | `test_plan.py::test_verify_names_the_link_that_is_carrying_something_else` (+2 verify tests) |
| An already-pinned cable is a CONSTRAINT, not a preference. | `-r/-f/-c` are what the tee ASKS for; shairport-sync holds the bus permanently, so it stays at 44100/S32_LE regardless. Planning the preference put a secondary engine on a rate the bus was never going to have. | `test_plan.py::test_an_already_pinned_bus_is_a_constraint_and_not_a_preference` |
| Whoever changes the bus's parameters makes the engines let go (`remote.rebind_engines`). | The tee retries a fan-out once a second forever and an engine has no reason to exit, so the deadlock is permanent — and the DAC keeps running, so it reads as a channel that went quiet rather than as an error. | `test_bus_invariants.py::test_a_running_group_is_actually_released_and_put_back` (+2) |
| "Said nothing" and "said things, none usable" are different answers; only the second is a fault (`devices.Offer.formats_offered`). Likewise a busy device is read from what it HAS open. | Conflating them planned two DACs sitting at S24_3LE for the default S32_LE, because `--dump-hw-params` cannot open a device an engine holds. | `test_plan.py::test_a_device_that_is_neither_askable_nor_open_stays_unknown`, `test_plan.py::test_a_busy_device_is_read_from_what_it_HAS_open` |
| A capability RANGE is never a value (`devices.pick_in_range`). | An idle snd-aloop reports `CHANNELS: [1 8]`; reading "1" opened a stereo programme as mono — and snd-aloop PINNED the cable, shairport adapted, and the mistake outlived the code fix. | `test_source_profiles.py::test_a_range_endpoint_is_never_the_answer` |
| Rate and format are separate facts. | Capture format was read from the device only when its rate also differed; a 48 kHz source matched rates, got the default F32_LE, and the fan-out refused it. Silence. | `test_camilla.py::test_the_capture_format_follows_the_device_even_when_the_rate_matches` |
| `enable_rate_adjust` only where a resampler exists to trim. | It does not discipline a clock — it shifts the CAPTURE DEVICE's rate. ~~and several engines on subdevices of one snd-aloop card all reach for the same timer~~ **FALSE, corrected 2026-09-05**: `PCM Rate Shift` is PER CABLE and applies to both ends; each cable has its own timer, so two engines on two cables cannot contend. | `test_source_profiles.py::test_rate_adjust_exists_only_where_a_resampler_does`, `test_source_profiles.py::test_every_config_shape_decides_rate_adjust_the_same_way` |
| One rate-adapting element per pair of INDEPENDENT clocks, placed where they meet. A copier may only sit between two cables on the same clock. **Restated 2026-09-05**; the old wording named CamillaDSP's AsyncSinc as that element, and on a loopback capture CamillaDSP never servos it — it writes the cable's `PCM Rate Shift` instead and reaches the resampler only when no such control exists. | A fixed-ratio converter in the tee fights the engine's servo. And the failure the old wording could not even describe: the tee copying between two cables at 90 ppm apart, which was B8 — ~290 dropped frames a minute for five days, now 6 (`antinode-tee.c` propagates the engine's cable clock to every cable it touches). Corollary: a loopback source gets AirPlay's 44.1 kHz as POLICY (the tee opens first and would otherwise pin the cable at 48 k, pushing shairport through ALSA's worse plug resampler); hardware is ASKED and never pinned. | `test_bus_invariants.py::test_only_the_engine_config_carries_an_async_resampler`, `test_bus_invariants.py::test_the_c_tee_keeps_soft_resample_off_for_the_capture` |
| Fan-out formats are what the WHOLE chain carries: S32_LE, S24_3LE, S16_LE. CamillaDSP 4.1.3 rejects S24_LE outright (measured by feeding it each one). | A cable that opens but that nothing downstream can read — a harder fault to see than a failed open. | `test_source_profiles.py::test_the_tee_only_opens_a_source_every_consumer_can_read` |
| Both sides of a split measurement build the excitation from the same parameters. `sweep.usable_f2` (85% of the narrowest Nyquist in the path) is called by player and deconvolver alike. | A reference that disagrees with what was radiated gives a plausible, wrong IR. Measured: sweeping to 90% of 48 k Nyquist through a 44.1 k cable put the top eighth at 19 dB SNR against 52–68 elsewhere. | `test_source_profiles.py::test_the_sweep_is_capped_to_the_rate_it_will_be_played_at`, `test_source_profiles.py::test_capping_the_sweep_actually_recovers_the_top_octave` |
| A display curve must not encode the excitation level. Level a whole SET against one `reference_level`, never each curve against itself. | The before/after graph moved 18 dB when the measurement path got quieter; the sub plotted 44.7 dB above the mains. | `test_align.py::test_every_response_curve_shares_one_reference_level`, `test_align.py::test_a_response_plot_does_not_depend_on_how_loud_the_sweep_was` |
| An arrival is only measurable where there is a transient. A 20–80 Hz subwoofer IR has no onset to find. | A sub's noise-floor "arrival" became the alignment reference and dictated every channel's delay. "The bass does not sound great." | `test_align.py::test_an_output_with_no_transient_does_not_get_a_made_up_arrival` |
| A swept channel is judged by ENERGY, not peak (`runtime.py`, `tests/test_align.py`). | A healthy 80 Hz sub's IR peaks 48 dB below a full-range main's; the old 40 dB peak cut declared working subwoofers dead. | `test_align.py::test_a_subwoofer_is_not_mistaken_for_a_disconnected_channel` |
| A band-limited output is never judged by a full-range measure — not its arrival, not its plotted level, not its channel trim (`export._level_trims`). | Three symptoms, one root: a sub's noise-floor "arrival" became the alignment reference (338° at the crossover); its curve plotted 44.7 dB high; and level-matching on the 200–2000 Hz median trimmed both mains 49 dB to match a channel that does not reproduce that band. | `test_align.py::test_a_subwoofer_does_not_drag_the_mains_down_fifty_decibels`, `test_gain_conservation.py::test_a_band_limited_output_is_left_alone_rather_than_matched_into_the_mains` |
| A cancelled sweep RAISES, never returns a half buffer. | Deconvolving half a sweep gives a plausible, wrong IR. | `test_runtime.py::test_cancel_flag_reaches_the_audio_callback` |
| A loopback capture source always resolves to subdevice 0 (`tee.py`). | Anything else is the tee reading its own fan-out: a feedback loop that presents as a hang. | `test_tee.py::test_a_loopback_source_is_always_subdevice_zero` |
| A non-acoustic output (`tactile` role) is never corrected and never measured (`hardware.py:problems()`). | A shaker running during a sweep puts structure-borne energy into the mic, and the correction flattens a resonance that never travelled through the air. | `test_hardware.py::test_a_tactile_output_may_not_follow_the_room_correction` |

**The third column is a work list, and it worked immediately.** An invariant with no guard is one
this project has already been bitten by and has nothing stopping it happening again -- and one whose
guard is `(partial)` is worse, because the row reads as covered. Writing the column found two, and
both are now guarded by `tests/test_bus_invariants.py`. They were: `rebind_engines` is called from `runtime_local.py` and tested nowhere, and the
"exactly one async resampler" rule has its rate-adjust half guarded and its "the tee copies, it
never resamples" half only implied.

This column exists because of what `docs/architecture.md` cost. Section 6 of that file has said for
months: *"Never grep for an identifier that appears in your own docstrings. Check the call via AST,
or strip comments first. (Five false-positive tests in one session.)"* -- and the same mistake was
made four more times on 2026-08-29, because the rule lived in a document AGENTS.md warns is stale, so
nobody opens it. **A rule in a document nobody reads is not a rule, and an invariant with no test is
a sentence.**

## 4. How to work on this

**The appliance is live.** Deploying (`./linux/pi-deploy.sh`) restarts `antinode-remote`;
changing the tee's source restarts the tee. Both are gaps in the user's audio. Ask before
interrupting playback, and verify health after every deploy — at minimum that the service came
back (pi-deploy checks this) and that *every* engine in the group is running with signal, not
just the primary.

**Measure, don't reason, when the question is about hardware behaviour.** The appliance answers
in seconds, and every technique below settled a question during the bad session that code-reading
had answered wrongly:

- Read **each engine's own `playback_peak`** (websocket levels, which `PlaybackService` collects
  per engine) — proves sound is leaving the box on every card, no microphone needed. The primary
  alone proves half a 2.1.
- `cat /proc/asound/<card>/pcm*/sub*/hw_params` — what a device is doing RIGHT NOW
  (`devices.running`). Empty means idle.
- `arecord -D hw:... --dump-hw-params` — what it COULD do (`devices.capabilities`). Answers in
  ranges; see the invariant.
- Play a quiet burst and read back each engine's capture RMS — proves each engine actually hears
  the source. This is how measurement mode verifies the chain before sweeping.

**Before changing the audio path, know how you will prove the WHOLE chain still works** — source
through tee through every engine through every card — and run that proof before and after. Every
regression in the bad session was a locally-correct change: the code was right, the chain was
broken.

**When a fix fails, stop.** Test the simplest possible case before writing the next patch. Three
consecutive fixes were deployed to the live system when a 30-second test of the simple case would
have settled it after the first.

**Never say a capability works without having exercised it end to end on the target.** "Measuring
supports N channels" was claimed repeatedly from reading the algorithms — which did. The WIRING
took the channel count from a UI field that follows whichever tab is open, so a 2.1 was measured
as stereo. One measurement would have found it in a minute.

**One owner per decision.** If you find yourself fixing the same rule in a second place, the task
has changed: consolidate the owners first, then fix once. Fixing N copies in step never survives
the next change.

**Do not rebuild the map every session.** Measured across this project's agent transcripts: 7721 tool
calls, of which 5508 were Bash, of which 2421 contained a grep. Greps for a `def`-shaped pattern account for 607 of
them, and `gui_imgui.py` was read 253 times across its two paths. That is agents re-deriving the same structure from
scratch, session after session, and it is the single largest avoidable cost here. Before you search:

- **Structure questions** — what a module owns, what it exports, which file holds a decision — are
  answered by [docs/MAP.md](docs/MAP.md), which is generated from the docstrings and guarded by a
  test that fails when it drifts. Read it first, then the module's own docstring; every one is
  written to name the decision and the bug that made the rule.
- **Runtime questions** — what is the engine playing, what rate is the bus at, what does the config
  actually contain — are answered by `/agent/engine`, `/agent/cards`, `/agent/config`,
  `/agent/sources`, `/agent/stacks`, and never by reading source. See section 4's opening.
- **A grep is for finding one symbol you already know the name of.** If you are greping to find out
  what exists, you are building a map that already exists in the docstrings.
- **The three files this warned about are gone.** `gui_imgui.py` was 3795 lines and is 851;
  `remote.py` was 3050 and is 927; `runtime.py` was 1984 and is 548. Each is now a facade plus
  several modules, and `tests/split_modules.py` names both sets in dependency order — start there
  rather than opening the biggest file. Grep for the symbol, read fifty lines around it.

**Update `docs/architecture.md` when the architecture changes.** Same commit, not "later".

## 5. Testing

Philosophy and the hard-won rules: architecture.md section 6.

### The canonical run

```
uv sync --extra hw --extra gui --extra dev
uv run python run_tests.py          # a pytest wrapper; ~1460 tests, ~14 s on a 10-core laptop
```

Arguments pass through, so `run_tests.py tests/test_camilla.py` and `run_tests.py -k routing -x`
both work.

**It runs in PARALLEL by default** (`-n auto --dist worksteal`, `pytest-xdist`, in the `dev` extra).
Measured: 120 s before any of this, 71 s once the suite stopped talking to the network, ~18 s across
workers, and on 2026-09-26 on a 10-core laptop 19.5 s -> **13.8 s** from two things. Work stealing
(an idle worker takes queued tests from a busy one; the default batching left workers idle behind a
slow cluster) was 19.5 -> 15.7, confirmed over three interleaved runs per arm with no overlap. And
the two slowest tests stopped being serial floors: xdist never splits one test across workers, so a
6.5 s test bounds the wall time however many cores there are. One looped over six independent
(cap, realization) cases and is now parametrised -- identical assertions, now parallel; the other
pushed 3x the history cap to prove the cap, and now pushes cap+64, which fails on an unbounded
history exactly as before (checked by removing the bound). Wall time is what decides whether the
suite is run DURING a change or after one, which is the whole argument for caring about it.

**While iterating, run the tests for what you touched, by name** -- a file or `-k` runs in about a
second. The full suite is the gate before a commit, not the loop after every edit. Running it after
every small change was a large share of why iteration here felt slow on 2026-09-26.

Three escape hatches, each deliberate:

* **`-n 0` forces the serial run.** Use it when a failure might be an interaction between tests and
  you want the output in order.
* **`-x` implies serial**, because "stop at the first failure" means the first one, and with
  several workers in flight that is whichever lost the race.
* **No xdist, no `-n`.** An environment synced before it was added is a working environment and
  must not start erroring.

⚠️ **Parallelism is safe here only because the suite is hermetic**, and it was not until
2026-09-06. Each worker is its own process with its own scratch `CORRECTOR_HOME`, its own
`gui_core.U` and no name resolution. Put shared mutable state back and this is where it will
surface -- as a failure that moves between workers and cannot be reproduced from its own message.

**The suite is hermetic, and `tests/conftest.py` is what makes it so.** Until 2026-09-06 it was
not: there was no conftest, `store.home()` resolved to the developer's real `~/.corrector`, and
the `settings.json` there carried `remote_host = "antinode.local"` — so every code path that asks
the ENGINE something made HTTP calls to a Raspberry Pi in the next room. One test *about layout*
spent 16.6 s in `gethostbyname`. Worse than slow: the result depended on which machine ran it and
whether the appliance was switched on, and `test_no_write_on_render.py` — which exists because
opening a view once rewrote the appliance's volume — was pointed at a real appliance.

Four rules follow, all enforced there rather than remembered:

* `CORRECTOR_HOME` is a scratch directory, so nothing is carried in from the machine.
* **Name resolution is refused** for anything that is not a literal address or loopback. Tests name
  hosts that do not exist because that is what the code takes, and resolving one costs about five
  seconds — or connects to something real, on a network where `pi.local` happens to exist.
* **A test host is `127.0.0.1:9`**: an IP literal, so nothing is resolved, on a port nothing
  listens on, so the connection is refused at once. Both obvious alternatives cost seconds each —
  an absent `.local` name blocks on mDNS, and an unroutable literal like TEST-NET-1 is worse
  because it black-holes and waits out the full connect timeout.
* **`gui_core.U` is snapshotted and restored around every test.** It is one mutable object shared
  by the whole desktop and tests set fields on it directly, so setup leaked into everything that
  ran afterwards. Two order-dependent failures landed within an hour of each other, both passing
  alone and failing in the suite. A failure that depends on collection order is not reproducible
  from its own message, which costs more time than any slow test.

**Why the wrapper is a wrapper, and why that matters to you.** Until 2026-08-29 each test file was a
script with its own `if __name__ == "__main__":` block and the runner executed the files as scripts.
Measured by tracing the actual calls: **325 of the 766 test functions were never invoked**, and the
files holding them printed PASS. Two silent mechanisms — a pytest-style file with no `__main__` block
defines its tests and exits 0, and a `__main__` block that *is* a call list drifts, most sharply in
`test_routing_view.py`, which kept its block at line 952 of 1752 so that the 28 guards below it did
not exist when it ran. Among the never-invoked were all 51 of `test_align.py`, all 30 of
`test_tune.py`, all 25 of `test_arbiter.py`, all 14 of `test_plan.py`, all 13 of `test_tee.py` and
all 12 of `test_source_profiles.py` — every file this document holds up as the model.

None were failing. There had simply been no protection, and that is the honest answer to "we have a
lot of tests and keep shipping routing bugs". Verified on the way out by deleting the layout guard in
`gui_feat_routing.py` exactly as the bug shipped: the old runner reported PASS and exit 0, the new one
fails on `test_a_wide_card_does_not_overwrite_the_chosen_speaker_layout`.

The lesson generalises past this one bug: **a guard you have not watched execute is not a guard.**
After writing one, run it by name and break the code to see it go red.

Never diagnose a failure without confirming you ran through uv with the extras synced — the base
env has no sounddevice/imgui-bundle and fails spuriously. Commit only with the suite green.

What the bad session added to the philosophy:

- **Per-component tests cannot catch chain-level disagreement.** Every one of the source-change
  bugs passed every existing test, because every component was locally reasonable and every test
  used the one source the appliance had ever had. The pattern that catches this class is
  `tests/test_source_profiles.py`: a MATRIX of plausible sources crossed with every consumer of
  the program, asserting AGREEMENT between components rather than correctness of each in
  isolation. Imitate it whenever two modules must answer the same question the same way.
- **Every GUI tab needs a frame test.** A TypeError in one tab's render path takes the whole
  window down. `tests/test_routing_view.py` runs real frames against fakes that validate every draw
  call against imgui's own pybind11 signatures, parsed from its docstrings — a permissive mock
  passed while the app crashed. That validation was itself absent until 2026-08-29 while this
  paragraph claimed it: an unknown name is still permitted, so the guarantee is "no call is made in
  a shape the real library would reject", not "every call reaches a real function".
- **A guard must be shown to fail.** After writing one, break the code the way it shipped and
  confirm the test catches it.

## 6. Conventions

- **Comments explain WHY and cite the failure that motivated the rule.** Read any module
  docstring in `devices.py`, `tee.py` or `playback.py` for the register: name the bug, name the
  date if it helps, state the rule the code enforces. Match it.
- **ASCII only in any string that reaches Dear ImGui.** The built-in font stops at Latin-1 and
  draws everything beyond it as the fallback glyph — a literal "?". So `...`, not an ellipsis
  character; `test_gui.py` has a guard.
- **Test names are sentences**: `test_a_dead_channel_is_named_by_its_output_not_its_group_index`.
  The name should state the behaviour, so a failure reads as a claim being falsified.
- **Commit messages carry the reasoning at length** — they are the project's memory. Subject line
  states the behaviour change; body quotes the user's report where there was one, gives the
  measured numbers, and says why this fix and not the nearer one. `git log` here is worth
  reading as documentation.
- British-ish spelling, no emoji, no marketing language.
