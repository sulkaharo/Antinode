# Decode AC-3 a block at a time, so the ring stops being sized for a lump

2026-09-19. The last large item in the optical path's budget.

## 1. GOAL

`spdif-out`'s ring fill sawtooths by ±128 frames instead of ±768, so `--target-ms` can come down
from 52. Checkable from the appliance's own log: `fill N (min..max)` where `max - min` collapses,
and the ring holds with a target it refuses today.

## 2. INTERPRETATION + ASSUMPTIONS

* **The 52 ms ring is sized for the LUMP, not for jitter.** An AC-3 frame is 1536 samples = 32 ms,
  and libavcodec hands it back as one `AVFrame`. `spdif-out` receives 1536 frames at once and
  drains continuously, so the fill sawtooths ±768 frames and the mean must sit high enough that the
  trough never reaches zero. Measured: 44 ms and 40 ms both emptied it.
* **An AC-3 frame is six 256-sample blocks**, and `liba52`'s API is built for that -- `a52_frame()`
  then `a52_block()` six times, each producing 256 samples. `liba52-0.7.4-dev` is a Debian package.
* **THE SAVING IS NOT AUTOMATIC, and this is the thing to measure rather than assume.** If all six
  blocks become available the instant the frame decodes, writing them separately changes the write
  size and not the arrival pattern, and the ring sees the same lump. The sawtooth is the gate: if
  it does not collapse, this arm buys nothing and should be dropped rather than tuned around.
* **Channel order differs between the two decoders and that is the main hazard.** liba52 emits
  planar 256-sample blocks in acmod order with LFE FIRST when present -- for 3/2+LFE that is
  `LFE, L, C, R, Ls, Rs` -- where this appliance wants `FL FR C LFE RL RR`. Getting it wrong puts
  audio in the wrong speakers, which is precisely the fault that cost this project an afternoon on
  2026-09-19 and which no counter detects.
* **Not changed:** the framing, the ASRC, the correction, the routing.

## 3. MEASURED

The existing arm, for comparison. 22 s of this TV's own bitstream, decoded by libavcodec:

```
  spdif-out: fill 2816 (512..4352) of 2496   -- a 3840-frame swing, 80 ms peak to trough
  input gaps of 1872 reads: <5ms 1638, 20-50 234, worst 47.8 ms
```

The 234 reads in the 20-50 ms bucket are ~75% of the 312 blocks arriving in ten seconds: the block
cadence, not a transport tail.

## 4. ONE OWNER

`spdif-ac3` gains a second decode arm behind `--decoder a52`, and the two share the burst reader and
the output writer that already exist (`next_burst`, and the int16 conversion). What is NOT shared is
the channel mapping, because the two decoders disagree about it -- so the mapping is a named table
next to the decoder that needs it, not a constant somewhere general.

## 5. GUARD

* Decoding the SAME capture with both arms puts the same content in the same output channels --
  compared per channel, not in aggregate, because an aggregate comparison cannot see a swap.
* The sawtooth collapses. If it does not, the arm is dropped.

## 6. FAIL-SILENT

Two ways to be wrong with every counter clean:

* **The channel map.** Nothing downstream can tell FL from Ls; it presents as "the audio is in the
  wrong speakers" days later. Guarded by the per-channel comparison above.
* **The sawtooth not collapsing.** Presents as "we changed the decoder and the latency is the same",
  which is a waste rather than a fault -- but the ring would then be lowered on a false premise and
  empty. The gate is `fill_min` over a long window, as it was for `--target-ms`.

## 7. RT DELTA

`a52_block()` is called six times per frame instead of one `avcodec_receive_frame`. Same work, same
thread, no allocation added. If the blocks are PACED rather than emitted back to back, that adds a
timer to a sample-carrying path -- not done in this change, and it must not be added without
measuring that the unpaced version is insufficient.

## 8. OUTSIDE OBSERVATION

Nothing should change audibly: the same samples in the same order, delivered in smaller pieces.
`Verified by ear: pending.`
