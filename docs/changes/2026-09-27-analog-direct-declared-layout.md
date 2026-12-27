# analog-direct-declared-layout

2026-09-27 · `main` · the owner: *"I'm currently playing stereo music which should get the 2.1
routing with the FIR correction, the screen says we're on 7.1"*, and earlier *"This worked before
your merges"* -- which was right, and which I twice said was not.

## Core

### 1. GOAL

In analog direct, **stereo from the extractor reaches the 2.1 routing and its width profile
(`"7.1 FIR for 2.1"`) as promptly as it did before**, because the layout is decided by what the room
hears rather than by the television's declaration about its optical copy. Checkable: with stereo
playing in analog direct, `/api/state` reports `programme` 2.0, `driving 2.1`, and the FIR profile.

### 2. INTERPRETATION + ASSUMPTIONS

* The routing regression is **mine**. `3978483` kept the optical input on the bus in analog direct so
  the graphs would stay up. That made `owns_the_bus()` true there, and the format follower then
  applied the TV's DECLARED layout -- which is 5.1 for everything, stereo music included. Before,
  the optical feed kept dropping off the bus, the declared layout mostly did not apply, and the
  follower started from what it heard.
* It is a separate fault from the decoder mis-map below, and both have to be fixed for stereo to
  reach 2.1: with the mis-map, stereo sits on C and RL, which never go silent.
* The graphs stay on the optical feed. Only the declared layout's authority over ROUTING changes.

### 3. MEASURED

Stereo music, analog direct, block-at-a-time decoder:

```
programme '4 channel(s)'   bus [-1000, -94.2, -21.8, -1000, -21.1, -94.1]   profile '7.1'
```

Same stream, libavcodec (runtime override, 08:52:12):

```
programme '5.1'   driving 6.1 of 6.1   bus [-18.8, -17.4, -94.3, -1000, -94.2, -94.1]   profile '7.1'
```

The map is now right -- stereo on 0 and 1, the rest below `SILENT_DBFS` (-70) -- and the routing is
still 5.1, because the follower STARTED from the declared 5.1 and only drops a channel after
`NARROW_AFTER_S` = 600 s of continuous silence. That timer exists for a reason written beside it: a
real 5.1 film's quiet dialogue scene had its surrounds at -80..-84 dBFS and lost them after the old
20 s. Stereo-in-a-5.1-wrapper and a 5.1 film's quiet scene are indistinguishable by level, which is
why the timer cannot simply be shortened.

A/B of the two decoders on the same live stream, read from `spdif-out`'s own tap cable before the
bus:

```
block-at-a-time liba52   [-240.0, -94.8, -22.4, -240.0, -21.5, -94.8]   stereo on C, RL
libavcodec               [ -22.1, -21.0, -94.9, -240.0, -94.9, -94.9]   stereo on FL, FR
```

### 4. ONE OWNER

`owns_the_bus()` has exactly one caller, the declared-layout gate in `remote_srcfmt`. Its docstring
already says what it means -- "Is the optical input what the room is hearing" -- and in analog
direct the room hears the ADC, whichever cable the graphs happen to read. The fix makes it answer its
own question. No second place decides whether the declared layout applies.

### 5. GUARD

`tests/test_direct_mode.py::test_analog_direct_does_not_let_the_tvs_declaration_steer_the_routing`.
`Watched it fail: yes` -- red on the unmodified `owns_the_bus`, green after.

## AUDIO PATH

6. **BUFFERS** -- none change.
7. **CLOCK DOMAINS** -- none change. The engine stays on the ADC.
8. **RT DELTA** -- none; this is the follower's tick.
9. **FAIL-SILENT** -- the failure was fail-silent: the wrong correction profile, and nothing logged.
   `/api/state`'s `programme` block and the panel's "driving X of Y" line are what name it.

## PERSISTED STATE

10. **OWNER SORT** -- the decoder arm (`ANTINODE_TOSLINK_INCREMENTAL`) is an appliance fact. The
    owner chose libavcodec (2026-09-27), and that is now the shipped default in
    `linux/antinode-spdif.sh`.
11. **PERSISTS** -- `toslink-setup.sh`'s `install -m 755 antinode-spdif.sh
    /usr/local/bin/antinode-spdif` lays it down, and
    `tests/test_pi_scripts.py::test_the_optical_input_ships_the_libavcodec_decoder` guards it
    (watched red on the old default). On the appliance, 09:57:57: the installed copy was verified
    identical to HEAD before it was replaced, the runtime `set-environment` override was removed,
    and after the restart `spdif-ac3 --channels 6` runs without `--incremental`, from the file
    alone.

## 13. OUTSIDE OBSERVATION

Stereo music in analog direct: the panel reads "driving 2.1", the profile is the FIR one, and the
sound comes from the mains and the sub rather than the whole 5.1 array. `Verified by ear:` owner.

## Outcome, 2026-09-27

Deployed 09:23:32. At 09:23:38 the journal logged `programme is 2.0 (inputs FL, FR)`, six seconds
after the restart, where the declared 5.1 had held the routing wide until the 600 s timer. The
profile only STAYED on the FIR after the companion change,
`2026-09-27-one-owner-for-the-running-profile.md`. The decoder arm is still the runtime override,
pending the owner's decision.
