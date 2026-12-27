# one-owner-for-the-running-profile

2026-09-27 · `main` · the owner: *"I'm currently playing stereo music which should get the 2.1
routing with the FIR correction, the screen says we're on 7.1"*, then *"Can we add validation or
something to prevent these routing issues from re-occurring all the time"*.

## Core

### 1. GOAL

**The engine runs the profile the rules choose, and stays on it.** For every combination of source
and programme width, ticking the arbiter settles on ONE profile: the direct-mode latency
substitution if it applies, else `width_profiles`' choice for the programme, else the owner's
selection. Once it has settled it restarts nothing. Checkable two ways: a behavioural test that ticks
both followers together across that matrix, and a `prove-chain` check that the running profile
matches the chosen one on the live appliance.

### 2. INTERPRETATION + ASSUMPTIONS

* "Validation" is read as two instruments. One is a test that fails on the class of bug, not just
  on today's instance. The other is a live check that names the fault when it happens anyway. A
  third source-text guard would repeat what `test_declared_layout.py` already does, and those guards
  all passed while this was broken.
* **Precedence, lip sync first**, per the owner's standing priority ("Prioritise lip sync"):
  1. the TOSLINK low-latency profile (`direct.profile_for`), while the optical input owns the bus;
  2. `width_profiles` for the programme;
  3. `engaged.json`.

  Before this change the width rule compared against the owner's profile and did not look at the
  substitution. So on the optical input with both configured, the two rules would have fought as
  well. That combination is not configured on the appliance today (`toslink_profile` is unset).
* The one fact is `STATE.running_profile`, which `_play` writes after a successful start.

### 3. MEASURED

The follower did swap, and something undid it two seconds later. From the appliance journal:

```
08:59:49  programme is 2.0 (inputs FL, FR); profile -> '7.1 FIR for 2.1'
08:59:51  direct mode engaged -- the HDMI extractor on the ADC
          (engine capture hw:sndrpihifiberry -> hw:sndrpihifiberry)
08:59:51  programme is 2.0 (inputs FL, FR)
```

The capture device did not change. The only thing that could restart the engine was
`_follow_direct_mode`'s profile comparison.

At 09:14, `/api/state` read `running_profile '7.1'` and `programme 2.0, playing 2.1, narrowed`. That
is 15 minutes on the wrong correction, and nothing logged it.

The mechanism, from the code:

1. `_play` writes `STATE.direct_profile = profile` on every call, including the width rule's.
2. `_follow_direct_mode` wants `profile_for('7.1') = '7.1'`, sees `direct_profile` = the FIR, and
   restarts on `'7.1'`.
3. The width rule's memo, `STATE.width_profile`, still says the FIR, so it never re-engages.

**Two rules decide one fact, and each keeps its own belief about it.**

### 4. ONE OWNER

This is the consolidation. `direct.wanted_profile(owner, programme)` becomes the only function that
answers "which profile should the engine run". Both followers and `_resume_playback` call it:

* The width rule compares against `STATE.running_profile`, the fact, not against its own memo.
* `_follow_direct_mode` compares against the composed choice, not against half of it.

`STATE.width_profile` survives only as the reason string in `running_profile_view`.

### 5. GUARD

* `tests/test_profile_owner.py`: both followers ticking together across the source × width matrix.
  Asserts the settled profile and that no restart follows it. `Watched it fail:` recorded below.
* `provechain`: new check "the engine runs the profile the rules choose", fed by two new fields in
  `/agent/snapshot`'s `playing` block, `running_profile` and `wanted_profile`.

## AUDIO PATH

6. **BUFFERS** -- none change.
7. **CLOCK DOMAINS** -- none change.
8. **RT DELTA** -- none. Both followers run on the 2 Hz arbiter tick, and the counter is an integer
   increment in `_play`.
9. **FAIL-SILENT** -- yes, this was fail-silent: the wrong correction, and a log that said the right
   one had been engaged. Two changes name it now:
   * `STATE.profile_plays`, a count of engine starts through `_play`, exposed in the snapshot. A fight
     between rules shows up as this number climbing while nothing is being chosen.
   * The `prove-chain` check.

## PERSISTED STATE

10. **OWNER SORT** -- nothing new persisted. `_resume_playback`'s direct branch now passes
    `remember=False` when it plays a substitution. Before, it wrote the TOSLINK low-latency profile
    into `last_playback.json`: the 2026-09-20 "substitution becomes the owner's setting" bug, on the
    other rule's path.

## 13. OUTSIDE OBSERVATION

Stereo music in analog direct: the panel's profile line reads `7.1 FIR for 2.1` and stays there, and
`prove-chain` passes the new check. `Verified by ear:` owner.

## Outcome, 2026-09-27

`Watched it fail: yes`. On the unmodified code, both stereo cases settled on '7.1' with
`Plays, in order: ['7.1 FIR for 2.1', '7.1']`, the appliance's journal sequence reproduced exactly.
They are green after the change. Suite: 1473 passed.

Deployed 09:23:32 together with the analog-direct `owns_the_bus` fix. Read from the service itself:

```
09:23:38  programme is 2.0 (inputs FL, FR); profile -> '7.1 FIR for 2.1'
09:29:01 .. 09:31:54  running '7.1 FIR for 2.1' wanted '7.1 FIR for 2.1'
                      programme 2.0 driving 2.1 of 6.1   profile_plays 2
prove-chain  [PASS] the engine runs the profile the rules choose -- '7.1 FIR for 2.1'
             (chosen automatically for this programme's width)       CHAIN OK
```

Narrowing took 6 s after the restart rather than the 600 s timer, which is the `owns_the_bus` fix.
The profile held, with no second restart, which is this one. `Verified by ear:` owner, not yet.
