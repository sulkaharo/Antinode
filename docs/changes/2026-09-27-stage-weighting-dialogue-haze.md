# stage-weighting-dialogue-haze

2026-09-27 · `main` · the owner: *"build 1, 3 and 4"*. These are recommendations 1, 3 and 4 of the
surround-metering survey (https://claude.ai/artifact/182Wc8g5kgB3LcwPCGnHnA), after the animated
mockups.

## Core

1. **GOAL**
   * STAGE's dot is weighted per ITU-R BS.1770 (surrounds 1.41).
   * STAGE shows the programme's centre channel against its surrounds as clear, close or buried.
   * A new HAZE view shows each programme channel's spectrum as a wedge: bass at the centre, treble
     at the edge.
2. **INTERPRETATION + ASSUMPTIONS**
   * **The dialogue readout and HAZE describe the PROGRAMME**: the bus channels as they arrive,
     before routing and correction. So HAZE's wedges sit at the stream's angles (5.1 surrounds at
     ±110, per BS.775), not at the room's speakers.
   * "Surround" means 60° or more off-axis, because a 6.1 room has more than BS.1770's two
     surround speakers.
   * The dialogue thresholds (clear above +6 dB, buried below 0) come from the mockup and have not
     been tuned on films.
3. **MEASURED** on the appliance: haze 668 µs per frame, 1.0% of a core, only while HAZE is on
   screen. Dialogue levels 194 µs per frame, 0.3% of a core, while the live stream is open. The
   live stream carries `w [1, 1, 1.41, 1.41, None, 1.41, 1.41]`, and
   `p {n: [FL, FR, C, LFE, RL, RR], a: [-30, 30, 0, None, -110, 110]}` with the LFE off in a 5.0
   programme.
4. **ONE OWNER**
   * Which programme channel is dialogue or ambience, and where it images:
     `remote_telemetry.programme_layout`, the only place. The display draws what it is sent.
   * Whether a channel is in play: `STATE.format_active`, the format follower's. This is what stops
     a stereo album's silent 5.1 centre reading as "buried".
   * The weights, angles and bands: `display_constants`, generated into C.
5. **GUARD** -- `tests/test_stage.py`. Each behaviour was broken on purpose and its guard went red:
   ignoring `on` (the wrapper test), averaging decibels instead of power (the power-mean test),
   dropping the window energy (the haze level test), and weighting only speakers past 90° (the
   BS.1770 test).

## Audio path

The tap's per-channel buffer is written on its pump thread, a circular copy of the block already in
hand. The haze transforms run there too, rate-limited and gated on an ask in the last 2 s, the same
way the spectrum is. Nothing touches a sample-carrying thread of the engine.

## Deploy and outcome

The owner chose to deploy main's `remote.py` with HAZE, which also ships `ad2276f` (the watchdog
back-off). Before the restart the appliance's `remote.py`, `remote_agent.py` and `service_state.py`
were verified identical to `37aa1d2`. After it (11:01:23):
* `playback: resumed the previous config`: corrected, profile 7.1, volume -10.5 unchanged;
* the watchdog's new block reported 0 failures, not backing off.

Measured on the appliance:

```
panel    HAZE   60.1 fps, 0 late, 4.0% CPU, 0.51 ms/frame (0.63 with the speaker markers)
         STAGE  60.1 fps, 0 late, 5.4% CPU, 0.77 ms/frame
service  antinode-remote 6.0% of a core with HAZE on screen, 5.5% with STAGE
         (from /proc deltas over 30 s; the morning's baseline was 6%)
```

The per-channel read went from a gather to slices: dialogue levels 194 -> 119 us, haze 668 -> 599 us.
The live stream's `outputs` bucket still reads about 0.9 ms per frame, but that is wall time,
mostly waiting on the engine's socket and the interpreter lock, which the CPU figure above confirms.

**A miss the owner caught:** *"Haze is missing indicators for some speakers."* The first cut
labelled only the programme's channels, so SL, SR, SUB and the real rears never appeared. HAZE now
draws the room's speakers as STAGE does. It also labels any programme channel with no speaker at
its position: C, and a 5.1 stream's surrounds as Ls/Rs, so "RL" never names two places on one
screen.
