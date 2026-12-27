# Feed the engine through a pipe and delete the loopback cable

2026-09-14, branch `lowlat-pipeline`. Stage 3 of `docs/low-latency-plan.md`. **Disposable by
design** -- if it does not work it is one branch to drop.

## 1. GOAL

The engine captures the decoded programme from a **pipe** instead of an snd-aloop cable, and the
appliance has **one rate adapter instead of two**. Checkable: `live.yml` shows `capture: {type:
Stdin}`, no process holds `Loopback2` device 0 subdevice 1 for the main path, and
`scripts/lipsync.py` reads a lower end-to-end delay than the same measurement on `main`.

## 2. INTERPRETATION + ASSUMPTIONS

* **The cable does no audio work.** Its two ends measured 26.0 + 20.0 ms, and `spdif-out`'s ALSA
  ring is the same buffer as the write end (the 15 ms double count fixed on 2026-09-14). It exists
  only to connect two processes.
* **One adapter, not two.** Today `spdif-out`'s ASRC reconciles TV->cable and CamillaDSP's
  `enable_rate_adjust` reconciles cable->DAC. With a pipe there is no capture clock, so CamillaDSP
  is *pulled* by the DAC and the surviving ASRC reconciles TV->DAC directly. This is simpler against
  CLAUDE.md's clock-domain rule, not a compromise for speed.
* **`spdif-out` keeps its servo, gains and boxcar phase detector unchanged.** Same plant; the ALSA
  ring becomes a pipe. Nothing about the control loop is redesigned -- which is the point, because
  that loop already cost an afternoon of layered errors once.
* **Not changed:** the correction, the mixer, the volume, the limiter, the decoder, the Pico.

## 3. MEASURED -- CamillaDSP 4.1.3 on macOS, before writing any appliance code

Three facts established, two of them load-bearing constraints.

**Stdin capture works and is byte-exact.** 2 s of 6-channel S16_LE fed on stdin, `File` playback:
1152000 bytes in, 1152000 out.

**EOF terminates the engine.** On the writer closing, CamillaDSP logs `Capture finished` ->
`Playback finished` and exits.

```
INFO [camilladsp] <src/bin.rs:420> Capture finished
INFO [camilladsp] <src/bin.rs:399> Playback finished
```

> **Constraint: something must hold the write end open for the life of the engine.** A decoder
> restart, a format change or a source switch must not reach CamillaDSP as EOF, or the engine dies
> and the room goes silent until the supervisor notices.

**`enable_rate_adjust: true` is accepted with Stdin and says nothing.** `camilladsp -c` reports
`Config is valid`. It cannot work -- the capture has no clock -- so it is a setting that is
silently inert rather than rejected. It must be set false *deliberately*, and a guard must assert
that, because nothing in the engine will ever complain.

**The real config surface**, enumerated from the binary rather than from documentation:

* `Stdin` capture takes `channels`, `format`, `extra_samples`, `skip_bytes`, `read_bytes`, `labels`
  -- **and no rate**, which is the clock story stated in the schema.
* the device level has `queuelimit`, `silence_threshold`, `silence_timeout`, `stop_on_rate_change`,
  `multithreaded` -- `queuelimit` being the one that bounds how much the engine buffers internally.

**What this bench CANNOT answer, and must not be read as answering: starvation.** A stalled writer
was tried and CamillaDSP stopped after ~1.4 s -- but with `playback: File` there is no clock, so the
playback side consumes as fast as it can and a stalled capture is indistinguishable from a finished
stream. That is the instrument changing what it measures. **Starvation behaviour needs an ALSA
playback device and therefore the Pi.** It is the first thing to test there.

## 4. ONE OWNER

The device the engine captures is already owned by `direct.engine_capture` -- the one place that
decision is made, fixed on 2026-09-13. The pipe is a third answer from the same function, not a
fourth place that decides.

## 5. GUARD

* `enable_rate_adjust` is false and `resampler` absent whenever capture is `Stdin`. Asserted in the
  exporter's tests, because the engine will never complain.
* The exporter emits `type: Stdin` only when the mode is on AND the optical source owns the bus.
* A pipe-mode config still differs from the cable-mode config by `ALLOWED_DIFF` and nothing else.

## 6. FAIL-SILENT

* **EOF kills the engine** -- see above. The counter that says so is the supervisor's restart count;
  if it climbs, a writer closed.
* **`enable_rate_adjust` left true** does nothing and reports nothing. Guarded, not detected.
* **A starving pipe blocks the engine into a playback xrun.** `spdif-out` already emits silence
  rather than blocking when its ring empties; **that invariant becomes load-bearing here** and must
  be asserted, not assumed.

## 7. RT DELTA / BUFFERS / CLOCK DOMAINS

No new work on a sample-carrying thread: a pipe write replaces an ALSA write. Buffers shrink by the
cable's two ends. Clock domains go from three-with-two-adapters to three-with-**one**.
`F_SETPIPE_SZ` bounds the pipe so ring fill stays a valid error signal.

## 8. OUTSIDE OBSERVATION

Lower measured end-to-end delay, with the correction and the levels unchanged.
`Verified by ear: no -- no Pi access at the time of writing.`


## 11. SIMULATED ON A REAL CLOCK, 2026-09-18 -- and the design changed

The earlier bench could not answer the starvation question because `File` playback has no clock.
**BlackHole 2ch** -- a virtual CoreAudio device with a real clock and nothing attached to it --
closes that gap on a laptop. Three findings, two of which contradict what was built.

### A FIFO does not work. `Stdin` does.

`RawFile` capture pointed at a FIFO **exits within a second of starting**, and the writer then
takes EPIPE. Tried both orderings -- engine first, and writer already feeding before the engine
attached -- and it made no difference:

```
  DEBUG file_backend::device  starting captureloop
  DEBUG file_backend::device  preparing captureloop
  INFO  camilladsp            Shutting down          <- 440 ms later, no data ever read
```

A holder keeping the write end open does not save it, and needs `O_RDWR` anyway: `O_WRONLY |
O_NONBLOCK` on a FIFO with no reader is ENXIO, which is how the first attempt failed outright.

`Stdin` streams byte-exactly (1152000 bytes in, 1152000 out). **So the mechanism is stdout into the
engine's stdin, and the engine must be the feeder's CHILD.** That is the real cost of deleting the
cable, and it is an architectural constraint rather than a detail -- CamillaDSP is spawned by the
Python service today, not by the bridge.

### A starved pipe KILLS the engine. There is no recovery.

Fed in real time for 3 s, then stalled for 4 s with the pipe held open:

```
  WARN  coreaudio_backend  Playback interrupted, no data available.
  INFO  camilladsp         Shutting down
  WARN  camilladsp         Forcing a shutdown
```

It does not underrun and continue; it exits. **`spdif-out` emitting SILENCE rather than blocking
when its ring runs dry is therefore not a nicety -- it is the only thing keeping the engine
alive.** That invariant was already in the code and was already flagged load-bearing; it is now
measured. Anything that makes `spdif-out` stop producing -- a crash, a clean exit, a format change
handled badly -- takes the room silent until the supervisor restarts both.

### What this means for tomorrow

Stage 3 is **not** ready to switch on. The code now does the right thing (stdout, `Stdin` capture)
but the supervision question -- who spawns whom -- is open, and the failure mode is the whole room
going quiet rather than a glitch. Stages 1 and 2 have no such coupling and should go first.
