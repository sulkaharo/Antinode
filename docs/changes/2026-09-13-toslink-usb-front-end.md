# toslink-usb-front-end

**2026-09-13 · branch `spdif-bridge`**

User: *"Add support for that"* — LG volume control, and getting Antinode to support the USB device.
The GPIO12 extension board has been removed and the Pico is plugged into the Pi over USB.

## Core

### 1. GOAL

**The TV's audio reaches the bus through the Pico instead of GPIO12, with the bitstream/PCM safety
property intact.** Concretely: with the TV sending AC-3, `Loopback2,0,1` carries 6-channel decoded
PCM; when the TV switches to PCM the chain follows within a second or two; and **at no point can a
bitstream be emitted as linear PCM**, which is the full-scale-noise hazard.

Not in this change: LG volume control of the appliance's fader. The signature is absent from this
TV today (measured below), so there is nothing to drive it with.

### 2. INTERPRETATION + ASSUMPTIONS

* **The seam is `spdif-decode`'s output**, S16_LE stereo. The Pico replaces `spdif-capture |
  spdif-decode`; `ffmpeg`/`spdif-ac3` and `spdif-out` are untouched, and the cable is the same, so
  the arbiter and feeder should not notice.
* **The transport is USB CDC, not UAC.** The UAC endpoint does not exist. CDC carries 192 kB/s
  comfortably and `spdif-out`'s ASRC already absorbs the TV-vs-Pi rate difference — that is its job
  and it does not care whether its input arrived over a pipe or a tty.
* **Both front ends stay selectable** via `ANTINODE_TOSLINK_FRONTEND=pio|usb`, defaulting to `usb`
  now that the board is out. Keeping `pio` costs nothing and makes them comparable on one set of
  counters.

### 3. MEASURED

Appliance, 2026-09-13 — the old path is dead and the new one is live:

```
$ lsusb
Bus 001 Device 002: ID 2e8a:000a Raspberry Pi Pico
$ systemctl is-active antinode-spdif ; systemctl show antinode-spdif -p NRestarts --value
activating
8
$ cat /proc/asound/cards          # no new card: the Pico is CDC only, there is no UAC endpoint
 0 [sndrpihifiberry]  1 [vc4hdmi0]  2 [Loopback]  3 [vc4hdmi1]  10 [Loopback2]
```

The Pico, reading `/dev/ttyACM0`, with the TV on Bitstream:

```
[  17.0s] STABLE  rate 48001.5 (47992.5..48009.0)  nominal 48000  sub 96000/s  bursts 31.0/s
          parity 0  peak 32768  fifo 0..384/3072  nearovf 0  cbit-nonaudio 1  fmt AC-3 (Pc 0001)
```

31.25/s is the AC-3 burst rate exactly; the non-audio C bit is set; full-scale peak is what a
bitstream looks like read as PCM. **This is the first AC-3 ever seen through the Pico.**

Channel status, forced dump: `06 0c 00 02 00 00 ...` — all zero from `cs[4]`. **No LG Sound Sync
signature**, so that half of the request is blocked on a TV setting, not on code.

### 4. ONE OWNER

`spdif-decode` owns two things today: *how a subframe becomes S16_LE stereo*, and — load-bearing —
*the bitstream/PCM decision and the hazard bound on getting it wrong*. It mutes on the first burst
header and exits on the second, so exposure is one sample rather than however long a supervising
loop takes to notice.

Feeding the pipeline from the Pico removes the first job and would silently remove the second with
it. **So the safety half stays in `spdif-decode`**, reached by a new `--from-s16` mode that skips
the biphase stage and keeps the probe, the `--expect` check and the mute. One owner, one
implementation, both front ends judged by it.

Rejected: having the Pico report the format over a side channel. It reads `Pc` for evidence, but
making the audio path depend on that creates the second owner the narrow interface exists to prevent.

### 5. GUARD

`tests/test_spdif_format_switch.py` already covers the mute-on-burst rule. Extend it to drive
`--from-s16` with the same vectors, so the guard judges both entry points rather than only the
biphase one. **Watch it fail** by feeding a bitstream with `--expect pcm` and asserting non-silence.

`Watched it fail: not yet.`

## Audio path

### 6. BUFFERS

`./scripts/chain-latency.sh` before and after. The USB path removes `spdif-capture`'s 10.5 ms
period and its 50 MS/s ring, and adds the Pico's 4 ms FIFO block plus CDC. Expected net reduction;
**measure, do not assume**, and lip-sync is the budget.

### 7. CLOCK DOMAINS

Unchanged in count: TV, Pi. The single rate-adapting element stays `spdif-out`'s ASRC. **The Pico
adds none** — it is a conduit. The risk is not the number of domains but the SHAPE of the error
signal: the PI loop's phase-detector filter was tuned against ffmpeg's 1536-frame blocks arriving
from a local pipe, and CDC delivers in USB-sized chunks. Retuning may be needed; the failure mode
is audible, not an exception.

### 8. RT DELTA

The new reader is a byte pump: no allocation after start-up, no filesystem, no logging in the copy
loop. It replaces two CPU-heavy stages (50 MS/s oversampling and biphase decode), so the net is
strongly negative.

### 9. FAIL-SILENT

Wrong audio, not an exception, in two ways — and both have counters:

* **Bitstream emitted as PCM** — full-scale noise. Bounded by `spdif-decode`'s mute, which is why
  it stays.
* **Byte misalignment in the CDC stream** — the payload is 16-bit and a half-sample offset makes
  hash. The Pico emits a 16-byte magic marker on entering stream mode; the reader syncs on it and
  **exits rather than guessing** if it never arrives.

## 13. OUTSIDE OBSERVATION

Film audio through the optical input again, in 5.1, with the correction engaged.
`Verified by ear: not yet.`

---

## Latency findings, 2026-09-13

### Clock domains: three, with two adapters. Clean negative.

`/sys/module/snd_aloop/parameters/timer_source` is `(null)` on all 32 cables, so aloop runs its own
jiffies timer and is a domain of its own. But `live.yml` shows the engine already adapting it:

```yaml
capture: hw:Loopback,1,1     playback: hw:sndrpihifiberry
resampler: AsyncSinc         enable_rate_adjust: true     target_level: 2048
```

`spdif-out`'s ASRC covers TV↔aloop; CamillaDSP's rate adjust covers aloop↔DAC. One adapter per
independent pair. The tee logged **zero** drop lines in 40 s — an earlier count of 4 was a grep for
"drop" matching the tee's own `drops avoided` success lines. `timer_source` is not needed.

### Direct mode already exists, and it is OFF

`src/corrector/direct.py` implements the engine capturing the TOSLINK cable directly, skipping the
bus and the fan-out, with `direct_chunksize` and `target_level = 2 x chunk`. It is guarded by
`tests/test_direct_mode.py`, which asserts the overlay is byte-for-byte a no-op when off. The flag
lives in `mode.json` as an appliance fact.

The engine is capturing `hw:Loopback,1,1` — the tee's fan-out — so the mode is off. Turning it on
removes the bus and fan-out hops from the lip-sync path: **33.2 + 0.0 + 36.2 + 9.6 = 79 ms** of the
268. That is the largest single item available and it is already built.

### `spdif-out`'s ring is too SMALL, not too big

The suggestion was to re-size it down from its minimum fill. The data says the opposite. The worst
input gap is **47.3 ms**, during which the ring drains 2270 frames — against a target of **2064**.
Minimum fill touched **0** in one window. That is why the earlier five dropouts happened.

To survive the gap it has to absorb, the target wants to be nearer **2400-2600**, costing ~5-10 ms.
Smaller is only safe once the input jitter is smaller, and the jitter is the AC-3 frame structure.

### Reducing chunksize is the documented cause of the reported symptom

`export._drift_stanza` records it in the appliance's own words:

> *"scratchy noises, multiple times a second... a tiny bit of vibrato as if a packet is being
> replayed". The ALSA playback buffer was absorbing it, **which is why halving the chunk made it
> audible** and why that buffer could not be treated as a latency knob.*

That is the symptom reported today. The cause has since been fixed -- the tee now propagates the
engine's cable clock to every cable it touches, and drops went from ~290/minute to 6/minute -- so
halving the chunk may now be safe. **May.** It is the riskiest item on the list, its failure mode is
audible rather than an exception, and the table in `export.py` prices it at 1024 -> 512 = 85 ms ->
43 ms for 1.4% -> 2.2% of a core.

### Revised order

1. **Direct mode on** — ~79 ms, already built and guarded, reversible by one flag.
2. **Raise `spdif-out --target-ms`** to cover the 47.3 ms gap — costs ~5-10 ms, buys the dropouts.
3. **Chunksize 1024 -> 512** — ~42 ms, and the one that needs ears on it.
4. End-to-end instrument, because every number above is a buffer occupancy sampled at an unrelated
   instant, and the sum says 268 where the listener says 300.
