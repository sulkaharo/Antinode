# sound-stage-view

2026-09-27 · `main` · the owner, after the mockup: *"I like that I can see the outputs per channel
and the layout, the dot feels very nervous"*, then *"Try 300ms smoothing, add it as a new view"*.

## Core

### 1. GOAL

A new panel view, **STAGE**, in the swipe cycle. It shows:

* each speaker of the routing at its position around the listener, glowing with its own output
  level;
* a faint polygon joining those levels, RTW-analyser style;
* an image dot: the energy-weighted direction of the mains, averaged over 300 ms and followed on a
  damped spring;
* a bar per output with peak hold.

Speakers the programme is not driving are drawn as outlines.

Checkable:

* on the appliance, STAGE draws seven outputs named as the routing names them;
* with stereo playing, only FL, FR and SUB are lit and the other four read "not driven";
* the panel's per-part cost line reports `stage=` at or below the heaviest existing view.

### 2. INTERPRETATION + ASSUMPTIONS

* **"300 ms smoothing" is the dot's energy averaging.** The meters and rings stay fast. The spring's
  natural frequency comes from the same constant (ω = 2.2 / τ), so one number sets the dot's feel,
  as in the mockup.
* **Levels are the engine's playback levels, post-fader**, the same quantity the OUTPUT VU shows.
  So the stage and the VU agree about the room.
* **Angles by speaker name**, ITU-style: FL/FR ±30°, C 0°, SL/SR ±90°, RL/RR ±150°. The owner's
  routing names them FL FR RL RR SUB SL SR. An unknown name gets no angle: it is drawn in the bar
  list and left out of the plan and the direction. Real per-speaker angles would be an appliance
  fact for `hardware.json`. They are not added here.
* **Also borrowed from pro tools, at the owner's prompt:** the RTW surround analyser's level polygon
  is drawn faintly behind the dot. Its pair-correlation lines need each output's AUDIO, which the
  engine does not expose, so they are left out.

### 3. MEASURED

On the appliance (CamillaDSP 4.1.3), one websocket round trip gives RMS and peak for all eight DAC
channels:

```
GetSignalLevels: 0.20 ms -> playback_rms [-47.2, -44.8, -1000.0, -126.4, -83.8, -84.3, -80.2, -76.6],
                           playback_peak [...], capture_rms [...], capture_peak [...]
```

At the stream's 15 Hz that is 3 ms of wall time a second, spent waiting on a socket, not computing.
Today `PLAY.levels()` makes three calls for less.

### 4. ONE OWNER

* **Which outputs are driven:** `_programme_state` already decides this from the routing variant the
  follower applied (strips with sends that are not muted and are acoustic). It is extracted as
  `_driven_outputs()`, and both the programme block and the stage descriptor call it. The display
  does not re-derive it.
* **Logical output to hardware channel:** `peaks_by_out` already owns that mapping. The new levels
  go through the same function, so the stage is indexed by LOGICAL output, as `/api/state`'s
  `playback_peak_by_out` is.
* **The dot's time constant:** `display_constants.STAGE_TAU_S`, generated into the C header.

### 5. GUARD

`tests/test_stage.py`:

* the descriptor names, orders and flags outputs from the routing, including a narrowed stereo
  programme driving three of seven;
* levels are mapped by logical output, with a sub on a hardware channel that differs from its
  logical index;
* the constant crosses into C;
* the stage's update integrates against `dt`, not per frame.

`Watched it fail: yes` -- all seven red before the code existed, and the one that matters red
for the right reason: with `stage_levels` indexing by logical output instead of hardware channel,
`logical order FL FR RL RR SUB SL SR must read hardware channels 0 1 4 5 3 6 7`.

## AUDIO PATH

`linux/antinode-display.c` and `display-feed.c` carry no samples. They are in scope only because
the rule names `linux/*.c`.

6. **BUFFERS** -- none.
7. **CLOCK DOMAINS** -- none.
8. **RT DELTA** -- none on a sample-carrying thread. The new websocket call runs on the
   `/agent/live` handler thread, which already makes the tap calls.
9. **FAIL-SILENT** -- a missing descriptor or level array draws "no output levels", never a silent
   room. The display's feed counts frames that arrived without levels (`nolv=`). The service
   accounts the call's cost as `outputs` in `/agent/stacks`' live-frame costs.

## 13. OUTSIDE OBSERVATION

A swipe reaches STAGE. On stereo the rears and sides go to outlines and the dot sits between the
fronts. On a 5.1 film the dot holds at the phantom centre for dialogue and moves on effects.
`Verified by eye:` owner.

## Outcome, 2026-09-27

The display built clean on the appliance with `-Wall -Wextra` and was installed by
`display-setup.sh` (10:23:08). The service files were deployed at 10:22:38.

`remote.py`'s one-line change (the `outputs` cost in `/agent/stacks`) is **not** deployed. The Pi's
copy predates `ad2276f`, a watchdog change from a parallel session that says "Not run on the
appliance", and deploying `remote.py` would have shipped that change as well. The stage does not
need the line.

The live stream, read on the appliance:

```
descriptor: n [FL, FR, RL, RR, SUB, SL, SR]   a [-30, 30, -150, 150, None, -90, 90]
            sub [F, F, F, F, T, F, F]          on [all True -- a 5.1 programme]
or [-67.6, -63.5, -73.7, -78.1, -132.9, -76.6, -78.4]      frames with levels: 20 of 20
```

The panel's own report, STAGE compared with COMPACT, both healthy:

```
stage    fps=60.1 late=0  cpu=5.3%      draw=0.76ms     stage=696us/7523v  nolv=0
compact  fps=60.0 late=0  cpu=7.0-7.2%  draw=1.05-1.3ms total=9067v
```

**Corrected the same day.** The first version of this table compared STAGE with COMPACT at
`late=300` and credited STAGE with `late=0`. Both numbers were artefacts. The late count came from
a screenshot knocking the flip loop a frame out of step, which STAGE also suffered once it had been
screenshotted (`docs/changes/2026-09-27-display-flip-tracking.md`). STAGE's `late=0` was only its
first minute.

A framebuffer capture confirms the layout. Not yet seen: a stereo programme narrowing the view to
FL, FR and SUB, and anything louder than a near-silent passage. `Verified by eye:` owner.
