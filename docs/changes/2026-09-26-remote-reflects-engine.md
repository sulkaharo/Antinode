# remote-reflects-engine

2026-09-26 · lowlat-pipeline · *"Fix the four correctness issues first"* -- the web remote showing
something other than what the engine is doing.

## Core

1. **GOAL** — every status the remote shows is derived from what the ENGINE is doing, never from
   what was asked for or from the arbiter's bus decision: the source it names is the device the
   engine captures; the profile it names as running is the one `_play` last engaged; the spectrum
   says which signal it is drawing; and the two appliance modes that change what plays
   (`analog_direct`, `width_profiles`) can be seen and set without editing JSON. Rendering never
   writes.

2. **INTERPRETATION + ASSUMPTIONS**
   * `playing` in `/agent/sources` keeps its NAME and JSON shape but becomes what the listener
     hears. Three clients read it (web remote, desktop `runtime_remote.py`, touch display
     `display-feed.c`) and all three mean "what is playing", so fixing it at the server fixes all
     three at once. The arbiter's winner moves to a new `bus` field; `active` keeps its meaning
     (a writer is live) and a new `heard` flags the source the engine is on.
   * The spectrum cannot be made to read the analog input: the engine holds the ADC exclusively
     and CamillaDSP has one capture and one playback. A `dsnoop` on the ADC would, but it inserts
     a ring into the audio path for the sake of a picture -- out of scope, and stated. So the fix
     is that the spectrum SAYS what it is drawing.
   * The mode endpoint writes `mode.json` only on a real edit (a POST from a change event), never
     on a GET or a render.

3. **MEASURED**
   ```
   engine capture (live.yml)        hw:sndrpihifiberry          analog direct, the ADC8x
   /agent/sources  playing          "TOSLINK"                   the arbiter's bus winner: WRONG
   /api/state      profile          _load_engaged()["profile"]  the owner's selection, not what runs
   spectrum        /agent/live      the bus tap, hw:Loopback,1,3 -> the TV's optical copy
   mode controls   none             analog_direct, width_profiles exist only in mode.json
   ```
   after, on the appliance:
   ```
   /agent/sources  playing "HDMI"  bus "TOSLINK"  input "analog"
                   TOSLINK active true heard false;  HDMI active true heard true
                   spectrum "the TV's optical copy on the bus, about 165 ms behind what you hear"
   /api/state      profile "7.1"  running_profile "7.1"  running_why ""   (5.1 programme, no substitute)
   POST /api/mode {"width_profiles":{"7.1":"7.1"}} -> 400; {"analog_direct":"yes"} -> 400;
                   mode.json md5 unchanged across both
   ```

4. **ONE OWNER**
   * What the engine captures: `STATE.direct_capture`, written in `_overlay_current_routing`, the
     one place every start path (`_play`, `/api/start`, resume) decides the capture.
   * Which input kind that device is: `direct.input_kind`, beside `analog_device`, not re-derived
     in the handler.
   * What profile is running: `STATE.running_profile`, written at `_play`'s success return, the
     one function every profile engage goes through (four handlers, the width rule, resume).
   * Width labels: `srcformat.WIDTHS`, beside `describe()` that produces them.

5. **GUARD** — `tests/test_remote_reflects_engine.py`: the sources view names the ADC as playing
   and the optical input as merely live in analog direct, and is unchanged otherwise; the running
   profile's reason names the width rule; the mode validator refuses unknown profiles, unknown
   widths and non-boolean flags; `describe()` can only emit a label in `WIDTHS`.
   `Watched it fail: yes` -- seven mutations, each reverting one fix the way it shipped (playing
   left as the bus winner, the HDMI row not heard, `_play` not recording, the width reason lost,
   the profile and width checks skipped, a label dropped from WIDTHS); each turned its guard red.
   Suite 1442 passed.

## Persisted state

10. **OWNER SORT** — `analog_direct` and `width_profiles` are appliance facts in `mode.json`. The
    remote reflects them and writes them only on an edit.
11. **PERSISTS** — `mode.json` under `~/.corrector`, read at every engine build. No installer line.

## Units

12. **UNITS** — `playing` / `bus` are source NAMES; `device` is an ALSA device string; width labels
    are `srcformat.describe()` strings ("2.0", "5.1").

## Close

13. **OUTSIDE OBSERVATION** — the remote names HDMI as playing while the Apple TV is on the ADC,
    shows "running: 7.1 FIR for 2.1" when the width rule substitutes, labels the spectrum as the
    TV's copy, and offers the two modes. `Verified by ear:` N/A (no audio path change).
    `Verified by eye: yes` in the browser pane -- HDMI chip "playing", TOSLINK "live", the
    spectrum caption, the rules card with analog direct ticked and 2.0/2.1 mapped; opening the card
    issued one GET and no POST. **Not checked live:** the "running ... chosen automatically for
    this programme's width" line (the programme was 5.1, which has no mapping), and a successful
    POST (toggling either mode changes the audio, so it waits for the owner).
