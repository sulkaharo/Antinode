# Getting the optical path to low latency

2026-09-14. Asked for by the owner, who does not accept that 212 ms is what this costs, and is
right not to.

## 1. The reframe: the correction is not what you are paying for

The comparison that prompted this was Dirac, which applies deeper corrections at far lower latency.
The implied diagnosis -- that our filters are expensive -- is wrong, and it is worth killing first
because every hour spent on filter design is an hour not spent on the actual cost.

* The room correction is **already minimum-phase FIR** (`design._min_phase_from_mag`, realization
  `fir-minphase`). A minimum-phase filter adds essentially no group delay of its own; a
  linear-phase FIR of the same tap count would add half its length, which at a useful tap count is
  hundreds of milliseconds. That mistake has already been avoided.
* CamillaDSP convolves in partitions, so **filter latency is the chunk size, not the tap count**.
  Doubling the taps costs CPU and buys frequency resolution. It costs no latency at all.
* Therefore the tap count and the correction depth are **free parameters with respect to latency**,
  and the owner's actual request -- low latency *with the corrections applied* -- has no tension in
  it. Nothing in the plan below trades correction quality for milliseconds.

**Every millisecond in the budget is a buffer.** That is the whole problem and the whole
opportunity.

## 2. Where the 212 ms is, and what each buffer is FOR

Measured on the running appliance in direct mode, 2026-09-13. The right-hand column is the reason
the number is that size, because a buffer without its reason cannot be shrunk safely.

| stage | ms | why it is that big |
|---|---:|---|
| Pico FIFO block | 4.0 | one IEC 60958 block; the PIO library's DMA granularity |
| AC-3 frame | 13.0 | the decoder emits on the burst's last byte; a codec property |
| `spdif-out` ring target | 52 | **to survive a 47 ms USB CDC read gap** |
| `spdif-out` ALSA primed | 15 | its output ring |
| loopback cable, write end | 26.0 | snd-aloop ring; a blocking writer holds it full |
| loopback cable, read end | 20.0 | the other end of the same cable |
| CamillaDSP chunk (1024) | 21.3 | chunk size; 512 once caused audible scratches |
| DAC playback fill (4096) | 60.6 | xrun headroom on a machine whose SD writes cost 37 ms |
| **total** | **211.9** | |

Two observations decide the plan.

**The 52 ms ring is not a design choice, it is a symptom.** It was raised from 40 to 52 specifically
to absorb a measured worst-case gap of 47.3 ms in reads from the Pico. The gap distribution is the
tell: of 1872 reads, 1638 completed in under 5 ms and **234 took 20-50 ms**. That is not audio
behaviour, it is USB *bulk* transfer scheduling. Fix the transport and 40 ms falls out of the budget
without touching a single audio parameter.

**Half the budget is stages that exist only to connect processes.** The cable's two ends (46 ms) and
`spdif-out`'s ALSA ring (15 ms) carry no audio work whatsoever. They are plumbing.

## 2b. The budget is an UPPER BOUND, and was over-counted (Fable, 2026-09-14)

Reviewed by Fable, which found two errors in the table above before any of the plan was worth
discussing. Both check out against the source:

* **One ring is charged twice.** `spdif-out` writes `plughw:Loopback2,0,1` with `BUFFER_US = 30000`
  "primed half full" (`spdif-out.c:116`), and `chain-latency.sh`'s "TOSLINK cable write end" reads
  the fill of `Loopback2/pcm0p/sub1` -- the same ring. **~15 ms, in every budget this script has
  printed.** Fixed: the configured row is now shown for context and excluded from the total.
* **The ring target is a MEAN, not a delay.** `spdif-out` accumulates fill over the whole block as a
  boxcar (`spdif-out.c:49`); AC-3 lands in 1536-frame blocks, so the true fill sawtooths ±768 frames
  (±16 ms) around 52. A sample leaves after the *trough* drains, and part of that half-block is
  already charged as the 13 ms "AC-3 frame" row.

```
  reported                          211.9 ms
  - ALSA primed (same ring)          -15.0
  - ring mean vs trough              -16.0
  = likely true total                ~181 ms
```

**So the real starting point is probably ~181 ms, not 212**, and every saving below is against that.
`scripts/lipsync.py` settles it; until then this budget is an upper bound and should be read as one.

## 3. The plan

Staged so each step is independently verifiable and revertible. **Reordered on Fable's advice**: the
DAC ring is the biggest single line and the smallest change, and the transport work is far cheaper
than "write UAC2 firmware" once the tail is attributed.

### Stage 0 -- instruments, one day, no audio changes

Nothing below should be reported as a win on buffer arithmetic.

* **`cyclictest` max latency under real load** -- programme playing, SD writes provoked with the six
  fsync'd 24 MB writes, WiFi as actually used. **This one number sizes every buffer in this plan.**
  Under ~500 µs an 8 ms ring is safe; at the 5-20 ms a stock Pi kernel does under I/O load, it is
  not, and no tuning around it will help.
* **Attribute the USB gap tail**, rather than assuming it is the bus. The bus is 1 ms polled full
  speed, so 20-50 ms is not USB framing. Two candidates, and the Pico already has the instrument:
  correlate host-observed gaps against `stream_fifo_max` / `stream_overflows` in toslink-box's
  `pico/toslink-rx.c` (the firmware lives in that repo, not this one). If
  the Pico's FIFO climbs during a host gap, the Pico stalls; if not, suspect the host, where
  `cdc_acm` hands data to the tty layer and `tty_flip_buffer_push` schedules `flush_to_ldisc` on
  `system_unbound_wq` -- a SCHED_OTHER workqueue, which no `VMIN` setting can rescue.
* **Reconcile the table against F5**, per 2b.
* **Check the TV's own settings.** Picture mode changes the VIDEO delay it is being matched against
  -- roughly 10 ms in game mode against 60-100 ms in cinema modes -- and the A/V-sync control. None
  of that is in our budget and all of it is in what the owner sees.

### Stage 1 -- the DAC ring and the chunk. **~-45 ms, gated on cyclictest**

The biggest single line, and the smallest change: DAC buffer 4096 -> 1024, `target_level` ~768,
chunksize 1024 -> 512. CPU is not the obstacle (`test_pi_scripts.py` records 4096 -> 1.0%,
512 -> 2.2% on this Pi).

**The "512 caused scratches" report must be root-caused, not respected.** It dates from the fan-out
era, with an snd-aloop capture and `target_level` shrinking in lockstep with the chunk (the overlay
ties them 2x), on a non-RT kernel. Re-measure it rather than inheriting it.

To eliminate, in order: CPU frequency scaling (`performance` governor), everything else off the
audio core (`isolcpus`/`nohz_full`, IRQ affinity for mmc/xhci/ethernet/RP1), WiFi if it is on
(`brcmfmac` has long IRQ handlers), and -- the largest single safety multiplier -- `threadirqs` or a
PREEMPT_RT kernel, which turns a 10 ms worst case into ~100 µs. Persisted via `pi-setup.sh`, and it
needs a reboot.

### Stage 2 -- the transport. **~-30 ms, and far cheaper than expected**

The 52 ms ring is sized for the transport's worst gap and nothing else.

**Try libusb before writing any firmware.** Detach `cdc_acm`, claim the interface via usbfs and bulk-
read the same endpoint from an RT thread with several 64-byte URBs in flight. Same firmware, no tty
layer, about half a day. If the tail vanishes, the transport is fixed for zero firmware risk and
`spdif-usb-src` becomes a libusb reader. Then `--target-ms` 43 -> ~20.

**UAC2 remains the right end state** even so: RP2040 is full speed, one isochronous IN packet per
1 ms frame at 192 B/ms, comfortably inside the 1023-byte limit. Make the endpoint **asynchronous /
device-clocked** so the Pico sizes each packet from its FIFO and the TV's clock rides through.
Replacement jitter ~3-6 ms against 47 today. It also deletes `spdif-usb-src` **and** `spdif-decode`:
`snd-usb-audio` does not care what S16_LE words mean, and `spdif-ac3` already deframes IEC 61937
itself, so it would open `hw:Pico` directly. Watch for: a rate change needing a stream reopen; a
desktop audio stack adopting a class-compliant "microphone"; and whether `pico_spdif_rx` can expose
data sub-block, without which the 4 ms DMA lump stays.

### Stage 3 -- delete the loopback cable. **~-45 ms, and it makes the clock story honest**

Replace `spdif-out` -> cable -> CamillaDSP with a pipe into CamillaDSP's `Stdin` capture. **Verified
on 4.1.3: `type: Stdin` with `S16_LE` loads as a valid config.**

With a pipe there is no capture clock: the pipeline is *pulled* by the playback device and the pipe
back-pressures the writer. So **`enable_rate_adjust` off and `resampler` off** for that profile --
its servo adjusts a capture rate that no longer exists, and its behaviour on a blocking stdin is not
something to discover in production. The surviving part of `spdif-out` becomes the one rate adapter,
its ring sitting between the decoder (TV clock, by arrival) and the pipe writer (DAC clock, by
back-pressure). Its existing servo, gains and boxcar phase detector carry over unchanged -- same
plant, a pipe instead of an ALSA ring.

Practical constraints, all load-bearing:

* `fcntl(F_SETPIPE_SZ)` to ~16 KB, so ring fill stays a valid error signal.
* `Stdin` needs the feeder to be CamillaDSP's **parent** (`feeder | camilladsp`, one unit). A named
  FIFO with `File` capture works too, but gives EOF when the writer closes and CamillaDSP then
  exits, so the feeder must outlive every source switch.
* **`spdif-out` emits silence rather than blocking when its ring empties. That invariant becomes
  load-bearing**: with a pipe, a starving feeder blocks CamillaDSP straight into a playback xrun.
* Keep the `--tap` sibling cable for the spectrum and meter; it is off the main path.

### Stage 4 -- optional

Chunk 256, DAC ~8 ms, Pico DMA block 1 ms. The single-process engine only on an explicit decision,
with the loss list below written into a contract first.

## 4. What this adds up to

```
  corrected starting point (see 2b)        ~181 ms
  Stage 1  DAC ring + chunk           -45   ~136 ms
  Stage 2  transport                  -30   ~106 ms
  Stage 3  delete the cable           -45    ~61 ms   (Fable: call it 75-90 honestly)
```

**Fable's recommendation, which I accept: stop at Stage 3.** That keeps CamillaDSP, one rate
adapter, no cable, and every instrument, and lands under the ~100-125 ms lag-detectability line that
AGENTS.md already treats as the invariant. Go further only if the owner, watching faces, says it is
still visibly out.

**Why our absolute number matters where an AVR's does not.** An AVR does not win by being fast: it
sits in the video path or declares its audio latency over EDID/CEC, and **the television delays the
VIDEO to match**. Over TOSLINK there is no back-channel, and a TV can delay its audio output but can
never advance it. So latency we fail to remove here cannot be compensated anywhere else.

What an AVR does structurally, and what is portable: one clock domain with the receiver's recovered
PLL clocking the DAC directly (zero rate adapters -- possible in principle if the Pico mastered
BCLK/LRCLK into the Pi's I2S in slave mode, but that depends on RP1 slave-clock support and whether
the DAC8x expects to be master; not worth it before the software floor); filters on a bare DSP at
32-64 sample blocks with no OS (partly portable -- small blocks plus SCHED_FIFO on an isolated core
get within ~2x); and they eat the same AC-3 frame we do.

## 5. The pole corrections -- I had this WRONG, and the correction is a finding

**Retracted.** I wrote that `parallel-fixed-pole` "has never reached the engine" because `export.py`
emits only `Conv` and `BiquadCombo`. Wrong, and wrong in the way this repo keeps warning about: I
grepped `export.py` for "parallel", found nothing, and concluded the feature was unwired instead of
reading what the design returns.

`design_channel_parallel` is **"a drop-in for `design_channel`, so the parallel design flows through
the existing export, profile and metric paths unchanged"**. The bank is converted to an impulse
response and convolved by the same engine. **The UI option works and always has.**

Its docstring also records that the *native* parallel realisation was tried and **abandoned on
measurement**, which is better evidence than my guess:

```
  16 channels (K=8)    30%          16384-tap FIR   57%
  32 channels (K=16)  113%
  96 channels (K=48)  337%
```

It exceeds real time above about K=10 where the resolution needs K~95 -- roughly 6x *more* expensive
than the convolution it was meant to replace. Partitioned FFT convolution is O(log N), so 16k taps
costs tens of operations per sample rather than 16384; and a parallel sum needs one CamillaDSP
channel per section, whose per-channel overhead swamps the 4 MAC the section performs. The `sos`
array is still carried on the returned object for a runtime that has neither cost.

### The finding underneath it: the correction DOES carry latency, and the budget never counted it

From the same docstring: *"Our own FIR path's latency comes from its excess-phase stage, not from
convolution: a magnitude-only FIR is already zero-latency."*

`design.py` tracks this as `latency_samples`, per correction, surfaced in the CLI and GUI as
`latency_ms`. `_excess_correction` returns `(fir, latency_samples)`, and the window rules are
measured against each other at `design.py:365`:

```
  cycles      85.3 ms   preERB 18.0   dev 2.726   20-80Hz 35.4 deg   300-1k 60.2
  erb         22.3 ms   preERB  9.1   dev 2.798   20-80Hz 26.0       300-1k 62.3
  audibility  22.3 ms   preERB  8.9   dev 2.727   20-80Hz 25.4       300-1k 67.3
```

**The appliance is therefore carrying filter latency that `chain-latency.sh` has never included --
about 22 ms, or 85 ms if the phase window is set to `cycles`.** `audibility` is documented as the
default, so 22 ms is the likely figure, but **the appliance's actual setting is unverified** and is
the first thing to read when Pi access returns.

This vindicates the original instinct, though not by the stated mechanism. The saving is not the
pole bank's structure; it is that **magnitude-only correction has no excess-phase pre-ring at all**.
The trade is explicit rather than free:

| realization | excess phase | added latency |
|---|---|---|
| `fir` (current) | bounded, windowed | **22 ms**, or 85 on `cycles` |
| `parallel` | none, magnitude only | **0 ms** |
| `parallel-phase` | on a measured budget | between |

Two actions fall out:

1. **Read the appliance's `realization` and `excess_fdw` first.** If it is on `cycles`, moving to
   `audibility` is **-63 ms**, and the measured table says it is *better* on pre-echo, magnitude
   deviation and deep-bass residual -- worse only in 300 Hz-1 kHz. That would be the cheapest large
   win in this document, and it is a settings change.
2. **`chain-latency.sh` needs a filter-latency row.** Omitting a stage it could read from the
   correction it already loads is the same class of error as the 15 ms double count.

### The single-process option, and the constraint that decides it

## 6. What must be verified before building

* CamillaDSP's behaviour on a starved `Stdin` capture, and whether it can hold a target pipe fill.
* Whether an IEC 61937 bitstream survives a UAC2 endpoint presented as plain S16 PCM.
* The real xrun floor on this Pi 5 + HAT under SCHED_FIFO, measured rather than assumed.
* Every one of the above against `scripts/lipsync.py`, not against a sum of buffers.


## 7. If the single process is ever built, what it costs

Fable's floor arithmetic lands at ~40 ms theoretical, 45-55 with honest margin: one process doing
USB -> deframe -> decode -> ASRC -> correction -> DAC, two real-time threads (a reader into an
elastic ring, a writer pulling through the ASRC and the convolution to `hw:DAC8x` at 128/384) and
one housekeeping thread. Everything in `spdif-out.c` -- the servo, the boxcar phase detector, the
gap histogram -- carries over verbatim; the new code is the convolution and the DAC writer.

What it gives up, and the third item is the one that actually decides it:

* CamillaDSP's websocket hot-swap, its config format, and the whole filter-authoring path into it.
  `/agent/engine`'s view of the servo and the levels would have to be rebuilt.
* The spectrum and meter taps, and every instrument that reads CamillaDSP.
* **One engine for all sources.** The DAC8x pins its channel count to the first stream that opens
  it, in both directions -- this appliance has already been bitten by that. So a dedicated TOSLINK
  engine and CamillaDSP for AirPlay/UPnP/Bluetooth **cannot both hold the DAC**. It would need an
  arbiter that hands the device over on a source switch, with a gap. Today the arbiter feeds one
  engine, and that simplicity is what is at stake.

## 8. Uncertainties, collected rather than buried

* The tty-workqueue attribution of the USB gap tail is a hypothesis, testable in half a day.
* CamillaDSP's behaviour on a starved or blocking `Stdin` capture is unknown -- turn
  `enable_rate_adjust` off rather than relying on it.
* Whether `pico_spdif_rx` can expose FIFO data sub-block, without which the 4 ms lump stays.
* Whether the Pi 5's RP1 I2S supports slave clocking, and whether the DAC8x carries its own master
  oscillator. Both would have to be true for the zero-adapter AVR topology.
* **Every millisecond above is a projection from buffer arithmetic** until `scripts/lipsync.py` has
  measured it and someone has watched a face speak.


## 9. The route to imperceptible does NOT go through Stage 3 (2026-09-18)

Stage 3 was blocking the number and it should not have been, because the two biggest rows in the
budget are reachable with knobs that already exist.

**`target_level` is `2 x chunksize`** (`export._drift_stanza`), so the CamillaDSP chunk and the
DAC's fill are one decision, not two -- and together they are 81.9 of the 176 ms. Measured on a
real clock (CoreAudio into BlackHole), CamillaDSP runs **clean at 512, 256 and 128** and only falls
apart at 64:

```
  chunk 1024  ->  chunk + target 64.0 ms    4 warnings
  chunk  512  ->                 32.0 ms    0
  chunk  256  ->                 16.0 ms    0
  chunk  128  ->                  8.0 ms    0
  chunk   64  ->                  4.0 ms   33 warnings
```

So CamillaDSP is not the limit; the platform's real-time floor is, which is what `cyclictest`
measures and why that is step 1 on the appliance.

**`--target-ms` is sized by one number that `spdif-out` already measures** -- the worst gap between
input arrivals -- and never printed next to it, so the sizing was a guess against a figure in a
different log line. It now prints its own margin (`target N - worst gap M = +K`), which turns the
dial-in into reading rather than guessing.

```
  today, buffers only, minus deframing        175.9 ms
  chunk 1024 -> 128                           104.2 ms
  + --target-ms 43 -> 20                       85.0 ms
  + --target-ms 12                             78.3 ms
  (Stage 3 on top of that, if it is ever safe)  32.3 ms
```

**~78-85 ms without deleting the cable**, from two reversible config values and no new
architecture. That is below ITU-R BT.1359's 125 ms detectability threshold outright, and what the
viewer actually experiences is this number MINUS the television's own video delay -- roughly 10 ms
in game mode and 60-100 ms in cinema modes, which is why checking the picture mode is free and on
the list.

`scripts/dial-latency.sh` walks the ladder with a gate at each rung and a revert. The gate is
counters over a long window plus ears, because chunk 512 produced audible scratches on this
appliance once while the counters stayed clean.


## 10. Corrected by review, 2026-09-18 -- supersedes section 9

Section 9's ladder was reviewed and three things in it are wrong. All three were checked against
the repo before being accepted.

### The `--target-ms` rows were fiction

`spdif-ac3` emits one AC-3 frame -- 1536 frames, 32 ms -- as a LUMP, because that is when the data
exists. The ring fill therefore sawtooths +-768 frames around the mean whatever the transport does,
and the target must satisfy

```
  target >= 768 frames + (worst gap - 32 ms) x 48 + margin
```

which is the sizing `spdif-out.c`'s own header already derives. At today's 47.3 ms worst gap that is
about **36 ms**, not 12. So "43 -> 20 -> 12" was never available; the real room is 52 -> ~36-38,
about **-14 ms**.

**And the "USB scheduling tail" was the block cadence.** Of 1872 reads in ten seconds, the 234 in
the 20-50 ms bucket are ~75% of the 312 AC-3 blocks that arrived -- six reads per block, one of
which waits for the next block. The raw tty read gap measured on 2026-09-13 had a worst of 9.3 ms.
So deframing and UAC2 buy **correctness**, not milliseconds, and section 3's Stage 2 saving was
argued from a misread histogram.

The "ring margin" line this plan added was mis-specified for the same reason -- it printed
`target - worst gap`, reporting -4 ms on a stream that was dropping nothing. It now prints the
TROUGH, which is what a sample experiences.

### The cable comes down without Stage 3, and further than section 9 said

The write end is `spdif-out`'s own `BUFFER_US` (30 ms, held at the brim by a blocking writer),
floor 4 x PERIOD = 12 ms. The read end is CamillaDSP's read granularity and **falls with chunksize
automatically** -- section 9 held it constant at 20 ms, which was wrong in its own favour. At chunk
256 with `BUFFER_US=12000` the cable is roughly **8 + 5 = 13 ms, not 46**, with no topology change.

After that, Stage 3 is worth about 10 ms, and it is abandoned: the routing loop tears the pipeline
down on every TV format change by design, which starves a pipe-fed engine for over a second and
exits it; and one engine serves every source, so a Stdin engine needs a devices hot-swap on every
AirPlay takeover. Ten milliseconds does not buy that.

### The ladder's gate was blind

`dial-latency.sh` greped `journalctl`. CamillaDSP is spawned with `stderr=self._log`, a FILE under
`~/.corrector/filters/` (`camilla.py:580`), so a DAC underrun at a small chunk never reaches the
journal at all. **The one counter the whole chunk ladder gates on was in a file the gate did not
read**, and it would have reported every rung clean up to the one that made the room crackle. Fixed
to diff the engine's own log across the window.

### Corrected budget

chunk 256, target 38, `BUFFER_US=12000`, deframed, magnitude-only correction, direct mode:

```
  Pico FIFO block                       4.0
  USB CDC (raw worst 9.3, typically <1) ~1
  AC-3 frame arrival                   13.0
  spdif-out ring, experienced (38-16)  ~22
  cable write end                       ~8
  cable read end                        ~5
  CamillaDSP chunk                      5.3
  DAC fill (servo at 2 x chunk)        10.7
  correction (magnitude-only)           0     (+22.3 if `audibility`, +85.3 if `cycles`)
                                       ~69 ms
  chunk 128, if the RT floor allows    ~61
```

Similar total to section 9's 78-85, different composition: the target saving was overstated by
~20 ms and the cable-in-place saving understated by ~35.

### And 69-85 ms is NOT "imperceptible"

The honest claim is "not noticed by most viewers on most content". ITU-R BT.1359-1 puts
detectability of audio lag at 125 ms and acceptability at 185; **EBU R37 wants lag under 60 and
ATSC IS-191 under 45**. An attentive viewer on close-up dialogue will catch 80 ms. Under 60 is
where it becomes safe.

**The "minus the TV's video delay" framing was probably backwards**, and it was told to the owner
that way. A television delays its own AUDIO OUTPUT to match its picture processing so its speakers
stay in sync, and the optical output usually comes off that same delayed path -- so picture mode
moves both by roughly the same amount. Where TVs do misalign it is usually with motion
interpolation, where optical audio ends up EARLY and would partially cancel our lag. None of this
is known for this television, and one phone slow-mo of a flash-and-beep clip replaces all of it
with a number.
