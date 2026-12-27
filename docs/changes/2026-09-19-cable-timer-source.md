# Tick the optical cable on the DAC's interrupts instead of jiffies -- REVERTED

2026-09-19. The largest remaining item after the pacing fix. **Tried, and it took all
TOSLINK audio down. Reverted the same day. Section 8 is the result; read it first.**

## 1. GOAL

`Loopback2` -- the cable between `spdif-out` and the engine -- advances on the DAC8x's period
interrupts rather than on the kernel timer, so its buffers can be sized in DAC periods instead of
jiffies. Checkable: `--buffer-us` holds below 16000, and the cable's two ends fall from 21 ms.

## 2. INTERPRETATION + ASSUMPTIONS

* **snd-aloop moves data on the kernel tick.** At `CONFIG_HZ=250` that is 4 ms, 192 frames, which
  is why `--buffer-us 12000` failed with 427 dropouts while 16000 and 20000 held: 12 ms is three
  ticks and the writer cannot be woken between them. `cyclictest`'s 40-77 us is irrelevant to this
  -- the writer waits for the cable's tick, not for the scheduler.
* **`timer_source` slaves one loopback card's timer to a PCM.** Pointed at the DAC8x, the cable
  advances in 128-frame periods (2.7 ms) instead of 4 ms jiffies.
* **It also collapses a clock domain.** The cable then runs on the DAC's clock, so CamillaDSP's
  `enable_rate_adjust` between cable and DAC has nothing left to reconcile and `spdif-out`'s ASRC
  becomes the single adapter between the TV and everything else. That is the arrangement
  CLAUDE.md's CLOCK DOMAINS rule asks for, arrived at from the other direction.
* **Only `Loopback2`.** `Loopback` carries AirPlay, UPnP and Bluetooth, whose senders have their own
  clocks and no relationship to this DAC. The parameter is per-card, so the first entry stays empty.

## 3. THE COST, STATED BEFORE TRYING IT

* **The cable only advances while the DAC is running.** An engine restart freezes it, and
  `spdif-out` is then writing into a cable that does not drain. Its emit-silence-rather-than-block
  invariant is what keeps that from becoming a stall, and it is already load-bearing for the same
  reason elsewhere.
* **Rate shift stops meaning anything on that cable.** Nothing sets it there today.
* **Module parameter, so it needs the module reloaded** -- in practice a reboot, because everything
  holding a cable has to let go first.

## 4. MEASURED (before)

```
  TOSLINK cable write end   12.0 ms      --buffer-us 16000, ALSA period 192 frames = 4 ms
  TOSLINK cable read end     9.0 ms
  TOTAL                     88.3 ms
```
`--buffer-us 12000` -> 427 dropouts, 581 xruns in ten seconds. 16000 clean.

## 5. GUARD

`tests/test_pi_scripts.py`: the modprobe drop-in sets `timer_source` for the second card only, and
the installer writes it. A hand-edited `/etc/modprobe.d` file does not survive a reinstall.

## 6. FAIL-SILENT

The failure mode is a cable that stops advancing when the engine stops, which presents as silence
rather than as a counter. `spdif-out`'s dropout count is the instrument; if it climbs on every
engine restart, revert.

## 7. OUTSIDE OBSERVATION

`Verified by ear: yes -- there was no audio at all.` See section 8.

## 8. RESULT: reverted, and the reason is not the one section 3 anticipated

`spdif-out` would not start. Section 6 guessed the failure mode would be a cable that stops
advancing; it was not. The module refused the cable outright, and said so:

```
snd_aloop: Period size (192 frames) of loopback device is not corresponding to
timer resolution (10666666 nsec = 512 frames) of card timer 0,0,0.
Use period size of 512 frames for loopback device.
```

**Slaving does not offer the timer's granularity, it REQUIRES the loopback period to equal it
exactly.** Section 2's "the cable advances in 128-frame periods instead of 4 ms jiffies" was the
wrong reading of the parameter: it does not make small periods *available*, it makes every other
period *illegal*.

That turns a latency tuning knob into a coupling, and the coupling is the reason this stays
reverted rather than being retried at a matching period. The DAC's period is CamillaDSP's
`chunksize / 2`. Slaved, the cable's legal period becomes a function of the chunk size -- so
changing the chunk, which is the main latency lever this appliance has and which was changed four
times today, would silently kill the optical path. Nothing in `spdif-out`'s counters would name it;
the stream simply never opens. Buying 4 ms with a trap that disarms the bigger lever is a bad
trade even if the 4 ms is real.

The 10666666 nsec in that message is worth keeping: 512 frames at 48 kHz, i.e. the DAC's period at
the chunksize of 1024 that was live at the time. At today's chunk of 256 it would demand 128.

Reverted the modprobe option, rebooted, audio returned at `--target-ms 34 --buffer-us 16000`.
90 s afterwards: 0 dropouts, 0 unlocks.

**The guard is inverted**, and lives in `tests/test_pi_scripts.py` as
`test_no_loopback_cable_is_slaved_to_another_cards_clock` -- it refuses `timer_source` on either
card and carries the kernel's message, so the next reader finds the answer before spending the
reboot. Watched fail with the option restored.

**What is still open.** The thing this was reaching for is real: snd-aloop moves data on the 4 ms
kernel tick, which is why `--buffer-us 12000` dies with 427 dropouts while 16000 is clean. The
remaining route to it is `CONFIG_HZ=1000` in the RT kernel build, which shortens the tick for
everything without welding two cards together.
