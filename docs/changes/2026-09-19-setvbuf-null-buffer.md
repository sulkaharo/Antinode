# The pacing buffer was never applied: setvbuf with a NULL buffer ignores the size

2026-09-19. The 2048-frame delivery quantum that the ring has been sized around.

## 1. GOAL

`spdif-decode` and `spdif-ac3` hand their output downstream in the small blocks their comments
already claim, so `spdif-out`'s ring stops being sized for a 42.67 ms lump. Checkable with
`strace -e trace=write`: writes of ~1024 bytes, not 8192.

## 2. INTERPRETATION + ASSUMPTIONS

* **`setvbuf(stream, NULL, _IOFBF, size)` does not give you `size`.** With a NULL buffer glibc
  allocates its own on the next operation and takes the length from the stream's block size -- for
  a pipe, 8192. The size argument is advisory at best. The call at `spdif-decode.c:412` therefore
  did nothing, while the one at `:542` passes a real array (`outbuf_mem`) and works. One file, two
  calls, the same intent, and only the one with a real buffer took effect.
* **`spdif-ac3` never called `setvbuf` at all**, so it inherits the same 8192.
* **This is a bug against the code's own stated intent**, not a new design: the comment at :412
  reads "5.3 ms of pacing" and the program delivers 42.67 ms.

## 3. MEASURED

`strace -e trace=write` on the running pipeline, 3 s per stage:

```
  spdif-usb-src :   64-byte writes  x8612      (fine -- the USB read size)
  spdif-decode  : 8192-byte writes  x70        = 2048 frames = 42.67 ms of stereo S16
  spdif-ac3     : 8192-byte writes  x209       = 682 frames of 6-channel S16
```

2048 frames per lump is exactly what the gap histogram implied: 234 gaps of 20-50 ms per 10 s, and
480000/234 = 2051. This repo found the same number once before (c0d208b, "it was glibc's BUFSIZ on
the decoder's stdout") and the fix did not hold, because it was written with a NULL buffer.

Consequences, all of which were being treated as separate problems:

* the ring's fill swings 3584 frames rather than the 1536 one AC-3 frame would give;
* `--target-ms` 44 and 40 empty it, so 52 looked structural;
* the ASRC's ratio wanders +-500 ppm -- a forced response to a 7.8 Hz, +-1536-frame disturbance,
  not a mis-tuned loop.

## 4. ONE OWNER

The rule "a stage on this path writes in small blocks" now has one expression per program, each
with a real buffer. The NULL form is the trap and is called out where it was.

## 5. GUARD

`tests/test_pi_scripts.py`: neither program may call `setvbuf` with a NULL buffer on stdout.
Source-level, because the failure is invisible at runtime -- the call returns 0 and the program
looks paced.

## 6. RT DELTA

More, smaller writes on a sample-carrying thread: 8192 -> 1024 bytes is 8x the syscalls, about 47/s
per stage. Against a 256-frame chunk and a 5 ms DAC period that is noise, and it is the cost the
comment already intended to pay.

## 7. OUTSIDE OBSERVATION

Lower latency once `--target-ms` follows the smaller lump down. Nothing should change audibly at
the same target.
`Verified by ear: pending.`
