# toslink-pico-front-end

**2026-09-09 · branch `spdif-bridge`**

User: *"Done and the Pico is attached. Make the software for it"* — following
*"give me the wiring for the experiment on using the Pico as a TOSLINK USB port"*, which shipped as
`docs/toslink-hardware.md` § *The Pico variant* in `2218123`.

## Core

### 1. GOAL

Two properties, staged, because the first one's answer changes the second one's design.

**Stage 1 (this change).** With the board wired per `toslink-hardware.md` § *The Pico variant* and
the TV playing, the firmware reports **S/PDIF LOCK and a stable measured sample rate in
[47900, 48100] Hz** over USB CDC; with the fibre pulled it reports **UNLOCK within 100 ms**, and
reports LOCK again within 500 ms of the fibre being replaced. Both directions exercised, because a
lock flag that never clears proves nothing (`verify-by-exercising-not-by-absence`).

**Stage 2 (NOT this change).** On the Pi: `arecord -D hw:<pico> -f S16_LE -c2 -r48000` piped to
`spdif-decode --probe` finds **31.25 sync words/s with zero CRC failures** over ten minutes. That is
the gate `backlog.md` already defines, and it is the only statement of bit-exactness that counts.

### 2. INTERPRETATION + ASSUMPTIONS

* **"Make the software" = the Pico firmware**, not a change to the Pi-side chain. The backlog's
  instruction is to keep the interface narrow: the Pico's job ends at "a bit-exact 2-channel
  48 kHz capture device", and `spdif-ac3`, `spdif-out` and the gate stay untouched so the two front
  ends are comparable on the same counters.
* **Staged, and stage 2 is deliberately not written yet.** Stage 1 is ~20 lines of `main()` over
  stock `pico_spdif_rx`; stage 2 is a TinyUSB UAC2 IN endpoint that nobody has joined to it. Writing
  both before stage 1 has ever locked is the `layered-errors-mean-wrong-design` trap in its exact
  documented shape — machinery built to satisfy a requirement that has not been shown to exist.
  Stage 1 also *measures* the thing stage 2 has to be sized for: the TV's real rate and whether it
  ever moves.
* **The Pico is RP2040, not RP2350** — measured below. `pico_spdif_rx` main branch, `PICO_BOARD=pico`.
* **Assumed and NOT verified: the wiring is correct.** The board was built while the appliance was
  unreachable and I have not seen the 1.65 V DC reading from bring-up step 3. Stage 1's LOCK *is*
  the test of the wiring; if it never locks, suspect the jack's pin order first — its port faces the
  opposite way from the Pi board, so the column reads Vout-GND-Vcc, which is the trap already
  written into the doc.

### 3. MEASURED

**The Pico, attached to this Mac in BOOTSEL:**

```
$ cat /Volumes/RPI-RP2/INFO_UF2.TXT
UF2 Bootloader v3.0
Model: Raspberry Pi RP2
Board-ID: RPI-RP2

$ df -h /Volumes/RPI-RP2 | tail -1
/dev/disk8s1   128Mi   1.0Mi   127Mi     1%       0     0     -   /Volumes/RPI-RP2
```

`Board-ID: RPI-RP2` and the 128 MiB drive are RP2040. An RP2350 reports `RPI-RP2350`. No
`/dev/tty.usbmodem*` exists, which is consistent with BOOTSEL being mass-storage rather than CDC —
so the Pico is on the **Mac**, not on the Pi, and is ready to be flashed.

**No build toolchain on this machine:**

```
$ for t in arm-none-eabi-gcc cmake ninja picotool; do printf "%-22s " "$t"; command -v "$t" || echo MISSING; done
arm-none-eabi-gcc      MISSING
cmake                  MISSING
ninja                  /opt/homebrew/bin/ninja
picotool               MISSING
$ echo "PICO_SDK_PATH=${PICO_SDK_PATH:-unset}"
PICO_SDK_PATH=unset
```

**The appliance is unreachable, so nothing on the Pi side was measured:**

```
$ for h in antinode.local antinode antinode.lan; do printf "%-16s " "$h"; ping -c1 -W1500 "$h" 2>&1 | head -1; done
antinode.local   ping: cannot resolve antinode.local: Unknown host
antinode         ping: cannot resolve antinode: Unknown host
antinode.lan     ping: cannot resolve antinode.lan: Unknown host
```

It resolved fine on 2026-09-05 in this same session's earlier work. **Consequences, stated rather
than worked around:** no `chain-latency.sh` before/after, no `/agent/engine`, no comparison of the
Pico's measured rate against the Pi's 47993.7 Hz, and stage 2's gate cannot be run. Stage 1 needs
none of them — it is Mac, Pico, and an optical cable.

### 4. ONE OWNER

**I am creating a second owner, and it is worth naming precisely rather than denying.** Today
`linux/spdif-decode.c` owns *how an S/PDIF subframe becomes S16_LE stereo* — the 16-bit payload
extraction and the L/R alignment that follows from the B/M/W preambles. Stage 2's firmware would own
the same rule a second time, on a different chip, in a different language.

What is NOT duplicated, and must not become so: IEC 61937 deframing, AC-3 decode, the PCM/bitstream
routing and the ASRC all stay exactly where they are. The Pico does not parse bursts and does not
decode anything.

**Consolidation:** the packing rule is extracted as a pure function with no I/O, and both
implementations are held to the same vectors by the guard below. Two implementations of one rule is
acceptable only while one test judges both; the day that stops being true, one of them goes.

### 5. GUARD

`tests/test_pico_subframe_pack.py` — feeds a known IEC 61937 burst, as S/PDIF subframes with correct
B/M/W preambles, through the packing rule and asserts `0xF872 0x4E1F` appear at 31.25/s in the S16_LE
output. Broken the two ways this actually fails: **L/R swapped** (Pa/Pb land in the wrong slot) and
**payload taken from the wrong 16 of the 24 audio bits**.

`Watched it fail: no — not yet written.` Stage 1 carries no packing rule, so this guard belongs to
stage 2 and is named here so it cannot be skipped later.

Stage 1's own check is the GOAL statement itself, run by hand against the serial output, both
directions.

## Audio path

### 6. BUFFERS

`./scripts/chain-latency.sh` **not run — appliance unreachable.** Stage 1 adds nothing to the Pi's
chain, so the before/after diff is empty by construction; stage 2 must run it, and that is recorded
as a blocker on stage 2 rather than waived.

On the Pico, stage 1: `pico_spdif_rx`'s own DMA ring, stock size, no second buffer added. Stage 2
adds one ring between the DMA ring and the USB endpoint, and the ¼ rule applies to it — a
full-speed UAC2 IN endpoint sends 48 frames per 1 ms, so that ring is ≥ 192 frames.

### 7. CLOCK DOMAINS

Three crystals: **the TV's**, **the Pico's**, **the Pi's**. The rule for this change is a negative
one and it is the whole design:

> **The Pico contains no rate-adapting element.** Not a resampler, not a drop/insert, not a PLL to
> its own clock. It is a conduit.

The single ASRC for the TV↔Pi pair stays in `spdif-out.c`, where it is today and where its filtered
PI loop already lives. Stage 2's endpoint is therefore **asynchronous** — device-clocked, variable
packet size, sending however many frames actually arrived. A synchronous endpoint would have to
resample to USB SOF, and resampling an IEC 61937 bitstream destroys every AC-3 frame it touches.

Stage 1 has no output stream at all, so it crosses no boundary.

### 8. RT DELTA

Stage 1: the DMA completion path increments counters only. All formatting and every CDC write happen
on the main loop, on a slow tick with the window stated. Same split as `housekeeping` in
`antinode-tee.c`, and for the same reason — an instrument that costs a syscall inside a sample path
becomes the fault it is measuring (`instruments-change-what-they-measure`).

No filesystem on the Pico at all, which removes that whole class.

### 9. FAIL-SILENT

**Wrong audio, not an exception.** A mis-packed subframe yields a stream that captures cleanly, plays
at the right rate, and contains no decodable AC-3 — silence or noise, with every ALSA counter honest
and zero.

Counters, all added in this change because none of them exists yet, reported on a slow tick with the
window stated (per *a new component ships with its instruments*):

| counter | catches |
|---|---|
| `subframes` | the receiver running at all, and its rate when divided |
| `lock` / `unlock` transitions | the fibre, the jack, the TV sleeping |
| `parity_err` | wiring marginal rather than dead |
| `block_align_lost` | B-preamble resync, i.e. the L/R rule slipping |
| `ring_overflow` | stage 2's consumer not keeping up |
| `rate_hz` min/max over the window | the TV moving, and never a bare instantaneous value |

Min/max not just current: `rate 48000` and `rate 48000 (47993..47995)` are different facts and only
the second is a fact about the system.

## 13. OUTSIDE OBSERVATION

Stage 1 is not audible — nothing reaches a speaker. What the user sees is a serial line saying
`LOCK rate 47993.7 (47993.1..47994.2) subframes 96000/s parity 0`, and that number agreeing with
what the Pi's own front end measured is the point of the exercise.

`Verified by ear: N-A` for stage 1. Stage 2 is audible and cannot be signed off without the
appliance.

## Blockers, explicit

1. **Toolchain absent.** `cmake`, `arm-none-eabi-gcc`, `picotool` and the Pico SDK all need
   installing (~1.5 GB, network). Required by the request; flagged because it is a real change to
   this machine.
2. **Appliance unreachable.** Blocks stage 2's gate, `chain-latency.sh`, and the rate comparison.
   Does not block stage 1.
3. **Wiring unverified.** Stage 1's LOCK is the test.


---

## Stage 1 result, 2026-09-09

**The firmware works. The board is not wired to it yet.**

Toolchain, build, flash, enumeration and reporting are all verified end to end. Three environment
faults were found and fixed on the way, each written where it will be hit again: Homebrew's
`arm-none-eabi-gcc` carries no newlib (build.sh fetches ARM's tarball), `pico_spdif_rx` links a
vestigial `pico_audio_32b` (stubbed, after checking it uses no symbol from it), and macOS 26's FSKit
msdos driver fails a `cp` of the UF2 (build.sh uses `picotool load`).

**One real firmware fault, found and fixed.** The first flash enumerated and then hung:

```
+-o Pico@02100000  <class IOUSBHostDevice, !registered, !matched, ...>
   "USB Product Name" = "Pico"   "USB Address" = 2   interface children: 0
```

Zero interface children means USB configuration never completed. Fixed by removing
`set_sys_clock_khz()` -- RP2040 already boots at the 125 MHz the library wants, so the call could
only reconfigure the PLL to the value it already held on the way into USB init -- and by replacing
the idle busy-spin with `sleep_ms(1)`. Which of the two it was is NOT established; both were
removed together, and the honest statement is that the combination fixed it.

**The measurement that stage 1 exists to make, and its answer:**

```
[  12.0s] NO_SIGNAL  stage 3  locks 0 unlocks 0  GP15: edges 0/ms  duty 0%  (6784 samples)  [selftest: pull-up duty 100%]
           -> GP15 is UNDRIVEN (floats high under a pull-up, so the probe is sound)
```

`duty 0%` under the pad's pull-down and `100%` under a pull-up is a floating pin. **GP15 is not
being driven by anything.** The user confirmed separately that the optical fibre is not plugged in --
but that does not explain this reading: a powered ORJ-8 with no light drives its output HIGH
(`VOH >= 2.4 V`), so a correctly wired, powered board with no fibre would read ~100%, not floating.

So the receiver's Vout is not reaching Pico pin 20. Not distinguishable from this reading alone:
the board is not wired to the Pico at all / that one wire is missing / the board has no supply --
an unpowered CMOS output floats too.

**The instrument was self-tested before its verdict was trusted**, per CLAUDE.md's "suspect the
instrument before you fix it": `edges 0, duty 0%` is also exactly what a probe reading the wrong pin
reports. Briefly enabling the pad's pull-up moves it to 100%, which proves the probe and the pad
read correctly and that the pin genuinely floats.

**One honest limitation of that probe.** It samples at a MEASURED ~6.8 MS/s (6784 samples per 1 ms
window), not the 25-30 MS/s first assumed. That is barely above the 6.144 M transitions/s of a
48 kHz carrier, so once a carrier IS present `edges` aliases and is not a quantitative reading. It
remains decisive for the question asked -- zero edges at 0% or 100% duty cannot be a carrier -- and
it only runs while unlocked, after which `STABLE` and the measured rate are the real instruments.

**Next rungs, each of which this firmware reports on its own:**

1. Wire J1 to the Pico: pin 3 -> Pico pin 36, pin 2 -> Pico pin 18, pin 1 -> Pico pin 20.
2. With power and NO fibre, GP15 must read **duty ~100%** -- the receiver idling high. That rung
   proves the supply and the signal wire without involving the TV at all.
3. Then the fibre and the TV: expect `STABLE`, rate near 47993.7, `bursts ~31.2/s`.
4. Only then stage 2, whose design depends on step 3's rate reading.


## STAGE 1 LOCKS, 2026-09-09

```
[  14.0s] STABLE  rate 48001.5 (47997.0..48006.0)  nominal 48000  sub 96000/s
          bursts 0.0/s  parity 0  peak 2751  fifo 0..384/3072  nearovf 0  locks 1 unlocks 0  cbit-nonaudio 0
```

`sub 96000/s` is exactly 2 subframes x 48000 frames. Parity clean, FIFO peaking at 384 of 3072,
no near-overflows. **The GOAL's lock half is met; the UNLOCK half has not been exercised yet, so
stage 1 is not signed off.**

**The bench faults, in the order they were found, each by a measurement rather than a guess:**

1. Pin floating -- `pull-up duty 100%`. Bad solder joint on the GP15 wire.
2. Pin held low -- `pull-up duty 0%` after the joint was fixed. The jack was **inverted**.
3. The owner then reasoned out the part the instrument could not: a mirror swaps the two OUTER
   pins, so **both capacitors were also wrong**, and correcting only the wires would have put C1's
   100 nF across the signal -- 0.26 ohms at the cell rate. Four joints, not two.

**Two instrument flaws found on the way, both now fixed**, and worth recording because each would
have produced a confident wrong answer:

* The pull-up self-test settled 50 us, which cannot distinguish a short from a 100 nF (tau 5.5 ms).
  It would have said "held low, something is pulling it down" about a capacitor at exactly the
  moment that was most misleading. Two settle times now, 100 us and 25 ms.
* The edge counter samples ~6.8 MS/s against 6.144 M transitions/s, so its count aliases. A
  run-length capture was added to answer the question that actually mattered -- min/mode/max pulse
  width against the 163 ns cell -- which separates "correct carrier, our config is wrong" from "the
  receiver is damaged". In the event the reflash locked before that reading was needed.

**The TV is sending PCM, not Dolby Digital.** `bursts 0.0/s`, `cbit-nonaudio 0`, and `peak` between
517 and 5550 of 32767 -- real programme material at a modest level, where a bitstream sits near full
scale. The optical path is fine; the TV's output format has to be set to Bitstream/Dolby, which
backlog.md already records as required.

**Rate reads 48001.5 Hz against the Pi's 47993.7** -- about 163 ppm apart. Not yet a finding: the
within-second spread is +/-6 Hz (+/-125 ppm), which is the library's estimator resolution rather
than wander, so the two are roughly one spread apart with the Pico's own crystal error on top.
Needs a long window before it means anything, and stage 2's design depends on the answer.

**STAGE 1 IS SIGNED OFF.** The fibre was pulled and replaced: `locks 2 unlocks 1`, back to STABLE.
Both directions of the GOAL are exercised.

**A suspicion recorded here earlier is FALSIFIED and is retracted rather than left standing.** The
note said a carrier had been present on the pin while the library reported NO_SIGNAL and never
WAITING_STABLE, and wondered whether the receiver fails to re-acquire when the carrier arrives after
start-up. It does re-acquire, in under a second. The earlier reading was the rework in progress.

**Open:**

1. **AC-3 has never been seen through this path.** Needs the TV set to Bitstream. The firmware now
   names the format from the IEC 61937 `Pc` word, so this is one TV setting away from a measurement
   rather than an assumption.
2. Appliance still unreachable, so stage 2's gate is still not runnable.

## "Support all encoding types", 2026-09-09

Asked by the owner. It is a requirement about the PI, and the way to satisfy it on the Pico is to
add nothing:

* **The Pico stays format-blind, and that is the mechanism rather than a limitation.** Every
  encoding works precisely because nothing on the chip interprets the payload. Format awareness
  added here is how the formats nobody anticipated get broken -- an encoder-specific path is a
  chance to convert, and any conversion destroys a bitstream.
* **Format support lives where it already is**: `spdif-ac3.c` deframes IEC 61937 and decodes AC-3,
  and the gate and routing already handle PCM/bitstream switching.
* **What the Pico now contributes is evidence.** It reads `Pc` -- the only word in the stream that
  names the payload -- and accumulates a bitmask of every data type seen since boot, so the Pi's
  format support is designed against what this TV measurably emits rather than against the spec's
  full list.

Realistic scope over TOSLINK, which is narrower than "all":

| encoding | over optical? | status |
|---|---|---|
| PCM 2.0 | yes | working now, measured `fmt PCM` |
| AC-3 (Dolby Digital) 5.1 | yes | decoded on the Pi already; never yet seen through the Pico |
| DTS | yes, as a bitstream | **pass-through is free; DECODING is patent-encumbered** (backlog.md). A licensing decision, not a coding task |
| E-AC-3 / DD+ | no -- LG transcodes to DD for optical | backlog.md already says reject `bsid > 10` |
| TrueHD, Atmos, DTS-HD | no -- bandwidth | out of scope for this carrier |
| MPEG / AAC (DVB) | rare -- TV normally transcodes | named by `Pc` if it ever appears |

**The one place the requirement genuinely touches the Pico is sample rate**, not encoding: PCM can
arrive at 32 or 44.1 kHz, and backlog.md's second sharp constraint is that UAC2 negotiates the rate
HOST-side, so a change needs the stream closed and reopened. A `rate-changes` counter was added for
exactly this. If it stays at zero across real use, that constraint is theoretical and stage 2 gets
materially simpler.
