# analog-direct

2026-09-26 · lowlat-pipeline · *"Move the default audio in to the analog ports so we can eliminate
the latency for now"*, choosing *"Analog direct, one flag"* over routing it through the bus.

## Core

1. **GOAL** — with `analog_direct` on, the engine's capture is the ADC8x on the DAC8x's own card,
   the TV is not in the audio path, and the chain carries **no resampler and no rate-adjust
   servo**: one crystal from ADC to DAC. With the flag off, the built engine config is
   byte-identical to today's (`tests/test_direct_mode.py` already asserts the TOSLINK overlay is a
   no-op when off; the same must hold for this one).

2. **INTERPRETATION + ASSUMPTIONS**
   * "Default audio in" = the engine's capture. AirPlay, UPnP and Bluetooth are **silent** while
     the flag is on. Asked, and chosen by the owner, over "through the bus" (~70 ms of bus and
     fan-out buffering kept) and "direct with automatic fallback" (touches the arbiter/feeder
     logic with the documented 2 Hz oscillation history).
   * The extractor's analog side is **5.1 on three stereo pairs** (owner, 2026-09-26): port 1 FL/FR,
     port 2 back surround, port 3 sub/centre. The routing's inputs are AC-3 order
     `0 FL, 1 FR, 2 C, 3 LFE, 4 RL, 5 RR`, so ports 2 and 3 are SWAPPED relative to it.
     Resolution recommended to the owner: swap those two cables at the ADC, so the order is fixed
     in copper and the routing stays the single owner of channel order. **Within-pair order of
     C/LFE is unmeasured** and gets measured, not assumed — see MEASURED, "channel map".
   * Layout detection is left exactly as it is: the declared-layout hint from `spdif-ac3` and the
     bus meter, both fed by the TV's optical copy of the same Apple TV programme. That copy is
     165 ms late, which is irrelevant to a 600 s narrow timer. **It requires the TV's optical cable
     to stay connected** — without it layout detection is blind. Reading the engine's own levels
     instead is the documented circular trap (narrowing zeroes the inputs needed to widen again).
   * `toslink_direct` is forced OFF while `analog_direct` is on, so the feeder copies the optical
     cable onto the bus exactly as in plain bus mode and never moves to the tap.

3. **MEASURED**
   ```
   ADC8x 8 ch S32_LE 48 kHz, opened beside running playback (stereo programme):
     1: -23.1  2: -23.2  3: -97.8  4:-100.1  5:-100.9  6: -99.4  7:-106.0  8:-106.5 dBFS
   devices.running("hw:sndrpihifiberry") -> Params(rate=48000, format='S32_LE', channels=8)
   enforce_rate_adjust, Alsa branch: enable_rate_adjust = bool(resampler)

   before, engine on the optical cable:
     servo {'level': 412, 'capture_rate': 48032, 'target': 384}
     resampler AsyncSinc/Balanced, rate_adjust True
     chain-latency TOTAL 43.7 ms  (+ the TV's own 165 ms, scripts/tv-delay.py)
   ```
   after, engine on the ADC8x (live.yml as built):
     capture  hw:sndrpihifiberry  8 ch  S32_LE      playback  hw:sndrpihifiberry  8 ch  S32_LE
     enable_rate_adjust: false   no resampler   chunksize 256   target_level 384
     90 s: state Running throughout, buffer level 396/396/396 (min/median/max), DAC delay
     378/479/649 frames, 0 clipped, 0 xrun/underrun lines
     chain-latency TOTAL 16.2 ms, "engine on the ADC8x, same card as the DAC (analog direct)"
   ```
   The buffer level is FLAT, and that is correct here, not a stalled servo: there is no servo,
   because ADC and DAC are one crystal and nothing drifts. Live levels and a moving DAC delay rule
   out a stall.

   Found while building, and it would have stopped the engine on first use: a hardware capture's
   format fell through to `fmts[0]`, which is **F32_LE** on this binary. The ADC8x takes S32_LE only.

   **Channel map: MEASURED, matches AC-3 order** after the owner swapped the port-2 and port-3
   cables. `scripts/channel-map.py`, 40 s of a 5.1 film, each ADC input's RMS envelope against each
   optical channel's (order verified to 0.0 dB against libavcodec), all at a common 300 ms lag:
   ```
   input 0 -> FL  r=0.93   input 1 -> FR r=0.93   input 2 -> C  r=0.93
   input 3 -> LFE r=0.41   input 4 -> RL r=0.94   input 5 -> RR r=0.94
   ```
   Centre is the LEFT of the sub/centre pair.

   **LFE level: MEASURED on an explosion scene, correct.** Analog minus optical over each channel's
   active windows, at the common 300 ms lag: LFE sits **-0.0 dB** relative to the other five. The
   extractor's sub output does NOT carry the +10 dB replay gain, so the routing's own +10 is right
   and not doubled.

   **Front level: ~1 dB low on the analog path, repeatable.** FL/FR read -4.0/-4.0, -4.0/-4.0 and
   -4.1/-4.2 dB below the optical copy over three runs, against -2.7 to -3.5 for C, LFE and the
   surrounds. Reported once as noise, which was wrong -- the third run made it a pattern. Left
   untrimmed: it is at the threshold of audibility and the owner reports it sounding right.

   The mapping step needed fixing to be trusted on loud content. Each pair chose its own lag, so an
   explosion -- every channel loud at once -- aligned inputs at 0 ms and reported a correct map as a
   MISMATCH. It now estimates ONE lag jointly from all six diagonals (the delay is physical and the
   same for every channel) and says INCONCLUSIVE when a match barely beats its runner-up, which is
   what the two near-identical surrounds of that scene correctly produced.
   ```

4. **ONE OWNER** — `direct.py` owns "which device the engine captures" (`engine_capture`) and the
   low-latency overlay. This extends it rather than adding a second place. The analog device is
   DERIVED from `hardware.playback_device` — the capture side of the card being played on — so
   "same card, same crystal" is true by construction rather than by a second hard-coded name.
   Channel ORDER stays owned by the routing's input roles (hence the cable swap, not a remap).

5. **GUARD** — `tests/test_direct_mode.py`: analog on captures the playback card with its
   geometry, no resampler, no servo, a stated target_level; analog on switches optical direct off;
   the whole-config diff is bounded by `ANALOG_ALLOWED_DIFF`; the existing off-is-a-no-op test
   still holds. `test_pi_scripts.py`: chain-latency sums the analog path on its own.
   `Watched it fail: yes` — each property broken in turn (F32 capture format, resampler kept,
   optical direct left on, target_level implicit, analog case removed from the script), one red
   test apiece.

## Audio path

6. **BUFFERS** — 43.7 ms -> **16.2 ms** in the appliance, and the TV's 165 ms is out of the path.
   Removed: Pico FIFO 4.0, AC-3 frame 4.4, spdif-out ring 10.7, TOSLINK cable 4.0 + 4.2. Left:
   chunk 5.3 and DAC fill 10.9. The converters' filter delay is in no buffer and is not counted.
7. **CLOCK DOMAINS** — before: TV crystal → ASRC (spdif-out) → Pi. After: the extractor's DAC runs
   on the Apple TV's clock, and the ADC8x samples that analog voltage on the DAC8x's crystal. An
   analog hop has no clock to reconcile; drift between the two crystals is a few ppm of pitch,
   inaudible. **Zero** rate-adapting elements, because ADC and DAC are one crystal.
8. **RT DELTA** — none. No new code on a sample-carrying thread; CamillaDSP's own capture thread
   reads a different device.
9. **FAIL-SILENT** — wrong channel order is wrong audio with every counter clean. The channel-map
   measurement is the check, and it is run before the flag stays on. If the TV optical is
   unplugged, the layout follower narrows to the always-channels without saying why — named in
   the report to the owner, not fixed in this change.

## Persisted state

10. **OWNER SORT** — `analog_direct` is an appliance fact, like `toslink_direct`: it describes what
    this room's appliance is wired to. Lives in `mode.json` on the appliance. Never travels.
11. **PERSISTS** — `mode.json` is under `~/.corrector` and survives a reboot; no installer line is
    needed because `direct.load()` reads it at every engine build.

## Units

12. **UNITS** — ADC channel index is a HARDWARE capture channel on card `sndrpihifiberry`, 0-based;
    it equals the routing's logical input index only once the cable order matches AC-3 order.

## Close

13. **OUTSIDE OBSERVATION** — lip-sync at the seat through `scripts/avsync.py` with a clap control;
    dialogue from the centre, surrounds from the rears. `Verified by ear: yes` -- the owner, 2026-09-26:
    *"I can hear surround. Lip sync is good now."* Lip-sync judged by eye, not yet measured with
    `scripts/avsync.py`.
