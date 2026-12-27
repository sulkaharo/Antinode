# analog-fallback

2026-09-26 · lowlat-pipeline · *"Does the path still support the hot swapping if the HDMI extractor
goes silent?"*, then *"Fix the four correctness issues first, then the hot-swap fallback"*.

## Core

1. **GOAL** — with `analog_direct` on, the engine captures the tee's fan-out while an AirPlay,
   Bluetooth or UPnP stream owns the bus, and the ADC whenever none does. With `analog_direct` off
   the engine's capture decision is unchanged from today. No input to that decision is read from
   the engine's own capture, so the engine moving cannot change the answer that moved it.

2. **INTERPRETATION + ASSUMPTIONS**
   * "Hot swap" = the room follows a stream someone starts, as it does without analog direct, and
     comes back to the HDMI extractor when the stream ends. It does NOT mean detecting a silent
     extractor: the ADC always produces samples, and the TV's optical copy on the bus is the only
     independent witness of the extractor's programme -- so TOSLINK winning the bus is the reason
     to be on the ADC, and so is nothing winning it (the extractor is the default input).
   * Arbitration between streams and the TV stays the arbiter's: the most recently STARTED wins.
     A film started after an AirPlay stream takes the room back, as it does today on the bus.
   * Each move is an engine restart, an audible gap of about a second. It happens only when a
     stream starts or ends past the arbiter's 6 s hold, so a pause between tracks does not move it;
     a pause longer than 6 s does, once, in silence. `_DIRECT_MIN_S` (5 s) floors the rate.

3. **MEASURED**
   ```
   feeder._has_signal, for the cable the feeder is copying:  lvl = _bus_level()
   feeder._bus_level():   max(PLAY.levels()["capture_rms"])  -- the ENGINE's capture
   engine capture now:    hw:sndrpihifiberry (the ADC)
   /api/state capture_rms (STATE.bus meter):  [-33.5, -33.2, -33.4, -1000.0, -53.9, -53.7]
   /api/state capture (engine max):           -33.87
   ```
   So in analog direct the gate for the fed source reads the ADC, not the bus. Today that is
   right by coincidence (the fed source is TOSLINK, the same programme). With a fallback it is the
   documented circular trap: AirPlay's gate would read the Apple TV until the engine moved, and
   an idle extractor would read as a silent stream.

   After deploying, film paused, TV optical still connected:
   ```
   /agent/sources   playing HDMI  input analog  (bus flapping TOSLINK <-> nothing)
   bus meter        -94.7 dBFS    engine (ADC) -96.4 dBFS    -- the programme is silent
   log              "program feeder stopped -- nothing is streaming" / "TOSLINK is streaming"
                    every ~15 s, the same pattern in the log of the process BEFORE the deploy
   ```
   The flapping predates this change (TOSLINK's signal gate on a paused film, -94.7 against the
   -90 threshold) and does not move the engine here: TOSLINK and nothing both mean the ADC.

4. **ONE OWNER**
   * "What is on the bus, how loud": `STATE.bus` (`busmeter`), already preferred by
     `remote_telemetry._input_levels`. `feeder._bus_level` is a second reader that went straight to
     the engine; it now asks the meter first and the engine only while the engine IS on the bus.
   * Which device the engine captures: `direct.engine_capture`, unchanged as the only decider.
   * What kind of source won the bus: the arbiter's decision, recorded by `feeder.tick`, the one
     place it is formed; read through `feeder.winner_kind()`.

5. **GUARD** — `tests/test_remote_reflects_engine.py` (fallback section): engine_capture yields
   the fan-out to each stream kind and the ADC to TOSLINK, hardware and nothing; unchanged with
   analog off; tick records the winner's kind; `_bus_level` prefers the bus meter and refuses the
   engine's reading while the engine is on the ADC. `Watched it fail: yes` -- five mutations
   (the yield removed, TOSLINK added to the yield list, tick not recording the kind, the meter
   skipped, the engine's ADC reading allowed through), each red in its own guard. Suite 1452 passed.

## Audio path

6. **BUFFERS** — no buffer changes. While a stream plays the chain is today's bus chain;
   `chain-latency.sh` picks its path from live.yml, so it reports whichever is running.
7. **CLOCK DOMAINS** — on the ADC: none to reconcile (one crystal). On the fan-out: the existing
   bus chain and its one resampler. The overlay is keyed on the device, so the fan-out gets the
   ordinary bus config, resampler included, and the ADC gets none.
8. **RT DELTA** — none. The decision runs on the arbiter's 2 Hz thread; nothing on a sample path.
9. **FAIL-SILENT** — a stream that owns the bus while the engine stays on the ADC is silence in
   the room with the stream "playing". `/agent/sources` now says which: `bus` against `playing`,
   and `heard` per row. `_follow_direct_mode` logs every move.

## Persisted state

10. **OWNER SORT** — no new field. `analog_direct` stays the appliance fact it was.
11. **PERSISTS** — nothing new to persist; the winner's kind is runtime state.

## Units

12. **UNITS** — `winner_kind()` is an arbiter kind string ("airplay", "toslink", "hardware", "");
    `_bus_level` is dBFS, absolute, or None for "no evidence".

## Close

13. **OUTSIDE OBSERVATION** — AirPlay a track while the film plays: the room switches to it after a
    gap of about a second, the remote names AirPlay playing; stop it and ~6 s later the room is back
    on the film. `Verified by ear:` pending -- needs a stream started in the room.
