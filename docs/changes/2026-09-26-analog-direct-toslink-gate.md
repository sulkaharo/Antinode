# analog-direct-toslink-gate

2026-09-26 · branch `lowlat-pipeline` · the owner, at the panel: *"The graphs breaking is an
unexpected regression from your suggestion, fix it"*, then *"having slightly different latency on
the graphs and playback is fine. Prioritise lip sync, graphs next"*.

## Core

### 1. GOAL

In analog direct, **the optical input stays on the bus for as long as `spdif-out` is locked**, so
the live spectrum, the bus meter and the format follower have a programme to read -- and **the
engine never leaves the ADC because of it**, so lip sync is unchanged. Checkable on the appliance:
with the television's optical output locked, `/agent/sources` reports TOSLINK active and
`/agent/live` carries `db`, continuously, across quiet passages, while `/agent/sources` still says
the engine is on the HDMI extractor.

### 2. INTERPRETATION + ASSUMPTIONS

* **"Prioritise lip sync, graphs next"** rules out the fix I had proposed an hour earlier -- putting
  `antinode-tee` in front of the ADC. It measured at 16.2 ms end to end in analog direct, and a
  fan-out hop is 31.6 ms more. Spending lip sync on the graphs is the wrong way round. Withdrawn.
* **"Slightly different latency on the graphs is fine"** is what makes the right fix available: the
  graphs may follow the television's optical copy of the programme, 165 ms behind the extractor.
  That path already exists -- `spdif-out` writes a `--tap` cable for exactly this -- and it WAS
  working between 20:23 and 20:27.
* The owner attributes the regression to my suggestion. The analog-direct code predates this
  session's deploys (first log line 17:16:23; `feeder.py` last touched 19:17). Whatever its origin,
  the fault is real, reproducible and in the arbiter, and it is fixed here.

### 3. MEASURED

The graphs lost data at 20:27:21-51, which lined up with the television's optical feed stopping
at 20:27:20 -- every stage downstream went quiet at once, no process restarted, the Pico stayed
enumerated, and none of my stray `pkill` signals matched the chain (all `match=0`). That first loss
was the TV. **The second is the bug**:

```
21:01:06        spdif-out  locked, AC-3 flowing, 0 dropouts        (after restarting the bridge)
21:01:01        feeder: Loopback2,1,1 -> Loopback,0,0 -- TOSLINK is streaming
21:01:38        feeder stopped -- nothing is streaming             <- spdif-out STILL LOCKED
now             /agent/sources  TOSLINK active=False
                /agent/live     {"db": null, "st": null}
```

The optical input is locked and delivering, and the arbiter says it is not streaming. The same
start-then-stop shape appears seven times between 20:20:59 and 20:22:39, ~15 s a cycle.

**The mechanism is already written down in `feeder.sources`**, for TOSLINK direct mode: the probe
reads the tap, the feeder holds the tap while it runs, so `_has_signal` falls through to the bus
level -- and the bus is what the feeder itself fills. One transient quiet passage stops the feeder
and the bus stays dead. The fix there is to skip the level gate, because `spdif-out` writes its
cable only while locked: "the writer being open IS the signal".

That skip is keyed on `_direct.applies_to(TOSLINK_READ)`, and `direct.py` documents that it is
**False while analog direct is on**. So in analog direct the optical input falls back to the
circular gate -- the documented failure, reintroduced by the mode that switched the old fix off.

### 4. ONE OWNER

`feeder.sources` owns "is this source playing". I am not adding a second place that decides it; I
am widening the condition under which the ONE existing exception applies, so the reason for it
(`spdif-out` writes only while locked) is stated once and covers both direct modes.

### 5. GUARD

`tests/test_direct_mode.py::test_the_optical_input_is_not_level_gated_in_analog_direct` -- the
existing TOSLINK-direct guard's twin, on the `analog_on` fixture, which mirrors the appliance's
`mode.json` (`analog_direct` and `toslink_direct` both true).

**`Watched it fail: yes`**, on the unmodified code, for exactly the right reason:

```
AssertionError: the optical input was level-gated in analog direct ...
    probed: ['AirPlay', 'Bluetooth', 'UPnP', 'TOSLINK']
```

Green after the one-condition change, alongside the original TOSLINK-direct guard. Suite 1453.

## AUDIO PATH

6. **BUFFERS** -- none change. The engine's capture is untouched; the bus carries what it carried
   between 20:23 and 20:27. `chain-latency.sh`, engine on the ADC8x in both:

   ```
   before   CamillaDSP chunk 5.3   DAC fill 10.9   TOTAL 16.2 ms   tee frames dropped 0
   after    CamillaDSP chunk 5.3   DAC fill 10.8   TOTAL 16.1 ms   tee frames dropped 0
   ```
7. **CLOCK DOMAINS** -- none added. The feeder copies the optical tap onto the bus exactly as it
   does in TOSLINK direct mode; the engine stays on the ADC, one crystal ADC to DAC.
8. **RT DELTA** -- none. No code on a sample-carrying thread changes; this is the 2 Hz arbiter.
9. **FAIL-SILENT** -- the failure being fixed WAS fail-silent: graphs dark, meters fine, nothing
   logged as a fault. The panel's `no tap` state (added today) is the counter that names it, and
   the feeder's `source:` log lines give the start/stop times.

## 13. OUTSIDE OBSERVATION

With the television's optical output on: the graphs carry the programme, 165 ms behind the sound,
and keep carrying it through quiet passages. The sound itself is unchanged -- still analog direct,
still 16.2 ms. `Verified by ear:` required that the room sounds the same; `Verified by eye:` that
the graphs stay up.

## Outcome, 2026-09-26

**Seventy minutes, zero feeder stops.** Before the change the feeder stopped seven times in 100 s
(20:20:59 - 20:22:39), after 37 s (21:01:38) and after 50 s (21:04:52), each time over a locked
optical input. The fix loaded at 21:05:19 -- the file landed at 21:04:09 and the service restarted
after it -- and from then to 22:15 there was one start and no stop.

The live watch (22:10 - 22:13, 12 samples) held TOSLINK active and the engine on the ADC throughout.
It also caught 2.5 minutes of `db: null` followed by data, with no feeder decision in between: a
quiet passage below the tap's -70 dBFS gate. That is the fix demonstrated rather than a new fault.
Under the old gate a quiet passage is exactly what stopped the feeder for good; here it stayed up and
the graphs resumed the moment the programme did.

**A false alarm on the way, recorded because it is the instrument lesson again.** Reading the watch,
I concluded the fix could not be running: the service's start time said 21:05:19 and I believed I had
deployed at about 22:09. I had not. Real time had passed between my calls, and the 21:05 restart WAS
the deploy. Comparing the file's mtime with the service's start settled it in one command, where my
recollection of the timeline had already produced a confident, wrong conclusion. Time the event from
the system's clock, never from memory of when you did something.

`Verified by ear:` owner to confirm the room is unchanged -- the numbers above say it should be.
`Verified by eye:` owner to confirm the graphs stay up through quiet passages.
