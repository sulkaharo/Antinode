# Building and changing real-time audio components here

Read this before writing or editing anything that carries samples: `linux/*.c`, the feeder, the tee,
the bridge, or any buffer number in `export.py`. It is the accumulated list of things that have
gone wrong on this appliance, each with the measurement that found it, so the next attempt starts
from the answer rather than the symptom.

It is not a style guide. Every entry cost time, and most cost the owner an evening of bad audio.

**Keeping it current is a rule, not a courtesy** — see the last section.

---

## 1. Buffers and block sizes

**A stage must never hold more audio than the stage below it is sized to absorb.** This is the
single most expensive lesson here.

`spdif-decode` wrote stereo through stdio at glibc's default `BUFSIZ`. 8192 bytes at 4 bytes a
frame is **2048 frames — 42.7 ms** — so it emitted nothing, then handed over 42.7 ms at once.
`spdif-out`'s ring targets 2064 frames. One delivery period was the entire ring. Every symptom
followed: fill reaching 0 in most windows, ~1.6 dropouts a second, 94 unlock-and-recentre events an
hour, and the control loop's ratio wandering −900…+100 ppm against the ±200 its own header calls the
operating range. Measured at the decoder's output, 500 reads of 1024 frames per arm:

| stdout buffer | 20–50 ms gaps | 50–100 ms | worst |
|---|---|---|---|
| 8192 B (default) | 232 | 18 | 51.6 ms |
| 1024 B | 0 | 0 | 10.2 ms ← the DMA period, the floor |
| unbuffered | 0 | 0 | 6.3 ms |

The comment being replaced said block buffering "keeps the syscall rate sane". True, and it never
needed 42 ms of latency to do it: 1024 bytes is 187 writes a second.

**A write block must be a small fraction of the buffer it goes into.** At a 40 ms ring a 441-frame
block is fine; at 12 ms it is 1.3 blocks and nearly every write lands on a nearly-full ring. Paid
twice: 77 xruns per ten seconds in `spdif-out` with a 1024-frame period in a 1920-frame buffer, and
again when `TEE_LATENCY_US` was tried at 12 ms without moving `FRAMES`. Rule of thumb: **four
blocks minimum**, and `tests/test_tee.py` enforces three for the fan-out.

**A blocking writer with data behind it holds its buffer FULL, not half full.** `snd_pcm_writei`
returns when there is room, so a stage that always has more to write sits at the brim. Measuring
only capture ends undercounted this appliance's cable latency by ~90 ms: the three snd-aloop hops
cost 117 ms, and almost all of it is the writers' own buffers. CamillaDSP avoids this by waiting for
fill ≤ `target_level` before writing; nothing else here does.

**`target_level` is not a separate buffer.** CamillaDSP's servo feeds its controller the *playback
device's* delay, so counting `target_level` and the DAC fill separately double-counts ~43 ms. This
was wrong in two successive versions of the latency budget.

---

## 2. Control loops

**Compute the gains; do not choose them.** Linearise, get ζ and ω_n, and write the arithmetic in
the comment. The first gains in `spdif-out` were ζ = 0.045 — 87% overshoot, a 30-second oscillation
taking seven minutes to settle. That is not a stability curiosity, it is audible slow wow, the exact
fault an ASRC exists to prevent. Caught on paper before it ever ran.

**The phase detector needs a filter, and the filter's pole must sit well above ω_n.** ffmpeg
delivers AC-3 in 1536-frame blocks, so raw buffer fill carries a ±768-frame sawtooth at 31 Hz;
proportional gain turns that straight into ~1500 ppm of pitch modulation in the audible roughness
band. But at τ = 2 s the pole is only 3.3× ω_n and the loop hunts ±400 ppm. τ = 1 s (6.7×) is
stable and still attenuates 31 Hz by ~195×.

**Integrate in seconds, not in blocks.** `integ += e` once per block makes ω_n proportional to
1/√(block period), so changing `--period` silently changes the damping. Specify in continuous time,
then discretise.

**Unlock on evidence, never on a threshold inside the normal swing.** A low-side threshold at
0.75×target sat inside the arrival sawtooth and fired ~150 times per ten seconds, zeroing the
integrator each time, so the loop could never accumulate a frequency estimate at all.

**Size for the real operating range, and let extremes be a graceful-degradation question.** A test
clocked 2660 ppm off — 25× any real crystal pair — manufactured a requirement, which manufactured a
feed-forward estimator, which produced four rounds of its own bugs while the genuinely missing piece
(the filter above) sat untouched. See CLAUDE.md, "A run of layered errors".

---

## 3. Library contracts that bite

**libsamplerate: a callback returning 0 mid-stream is terminal AND hangs.** Measured against 0.2.2:
the call it happens in completes normally, and the NEXT `src_callback_read` never returns and never
calls the callback again — it spins inside the sinc converter. Return 0 only at genuine EOF, after
which nothing calls the SRC again.

**But do not block in the callback either.** That stalls the ALSA writer, so every input hiccup
becomes a cable underrun: 61–77 xruns per ten seconds. On an empty ring, return SILENCE.

**Pad only a genuinely EMPTY ring, never a short read.** Topping every partial chunk up to the
chunk size injected silence whenever the ring dipped below it — 1216 blocks in ten seconds, a third
of them — while the ring had frames to give.

**ffmpeg's spdif demuxer skips burst padding before returning a packet**, and on a pipe that skip
blocks: ~19 ms of pure waiting per frame. No CLI option changes it; the skip is unconditional.
`linux/spdif-ac3.c` does the deframing in-process instead and is bit-accurate against ffmpeg
(max 1 LSB over 1.15M samples).

**CamillaDSP reports only on channels its pipeline consumes.** An input the mixer does not route
reads exact digital zero however loud it is. Steering a format follower off that is circular —
narrowing the mixer erases the evidence needed to widen it again — and it stranded this appliance in
2.1 with a 5.1 film playing. Meters must read the SOURCE, before the mixer. No upstream change
fixes this; it is inherent to measuring inside the pipeline.

---

## 4. Measurement method

**One window per arm is a coin toss.** This cost four separate wrong conclusions in a single
session: 50 dropouts then 0; 0 then 40; 456 frames then 58; and a "fix" that the next window
refuted. The classic path's real rate is ~26 dropouts per two minutes with a range of 8–39, so any
single window can show almost anything. Use `/tmp/spread.sh` on the appliance, or several
interleaved long windows.

**Counts over unequal durations are not a comparison.** 400 reads at 4096, 1024 and 256 bytes span
8.5, 2.1 and 0.53 seconds. Comparing their event counts "showed" a fix that did not exist, in the
same session that had already been burned four times by short windows.

**Instruments change what they measure, and in a pipeline they usually do.** Two probes on the
identical ffmpeg output disagreed by 30% purely from their own read sizes. A stand-in `arecord`
consumer has a 6000-frame period where production has `antinode-tee` under SCHED_FIFO. Prefer the
numbers the production code reports about itself.

**Ears have decided three of the last four questions.** The 12 ms tee measured *no change* on every
counter — 456 frames/90 s is the baseline rate — and the owner heard it within minutes. If a change
alters the signal path, it is not settled until it has been listened to.

**A value read from a device somebody else holds is not a measurement.** `peak_dbfs` on a cable the
feeder owns returns −200.0, which is also the value for silence. The appliance looked silent for
twenty minutes while it was playing.

---

## 5. Things that are silently wrong

**A raw bitstream interpreted as PCM is full-scale white noise** — the loudest sound this appliance
can make, into a corrected room, at a volume set for dialogue. Any path that can receive a format it
does not expect must detect it IN the audio path and mute, not wait for a supervisor. `spdif-decode
--expect` mutes on the first burst header and exits on the second; measured escape is one frame.

**Channel order is a property of the SOURCE, not of the appliance.** `input_roles` describes how the
room is WIRED, which is true of a physical card and meaningless for a decoded bitstream. The analog
8-channel capture puts the centre at index 4; a decoded 5.1 stream puts it at 2. One routing matrix,
two numberings, and the centre downmix silently acted on a near-silent surround while dialogue went
nowhere.

**systemd parses `StartLimit*` only in `[Unit]`** and ignores it in `[Service]` with one journal
line at start time. The restart limit was never disabled and the service was one fast failure loop
from never coming back.

**A level threshold that does not move with the programme will accuse a healthy speaker.** Four
separate times now, and it is always the same shape: something is judged by an absolute dBFS
figure while the programme's own level moves over 60 dB. `gui_plots._compute_fr` normalised each
curve to its own median and plotted the subwoofer 44.7 dB high. `pinknoise.trims_to_match` pooled
a sub measured in 40-120 Hz with mains measured in 500-2000 and drove a real subwoofer to -35 dB
one calibration at a time. `provechain` called a healthy sub dead at -96 dBFS against a -90
threshold -- and then, once that was special-cased, called all four surrounds dead during a
dialogue scene where their inputs sat at -70 dBFS. The speaker was fine every time.

The fix that finally held is not a looser threshold, which would let a genuinely dead speaker
through, but a RELATIVE question the content cannot skew: **is this output silent while the inputs
feeding it are loud?** An output whose inputs are quiet cannot be judged at all, and saying so is
the honest answer -- `----`, not `FAIL`. Measured on the appliance to settle whether the
instrument or the speaker was wrong: a -30 dBFS burst in the sub's own 30-70 Hz band came out at
-45, only 7 dB more loss than a main at 500-2000 Hz.

**And film bass is bursty, so a short window decides nothing.** `prove-chain` sampled twice, one
second apart, which is two correlated readings. The appliance's healthy subwoofer crossed the
threshold within about ten seconds; the window is now six samples over ten. A proof tool that
takes ten seconds and is right beats one that takes one second and is not.

**A cable with a reader and no writer looks perfect from both ends.** On 2026-09-06 `tee.env` was
pinned to 2 channels while the engine held its fan-out at 8, so `antinode-tee` failed to open that
one cable about twice a second — `Channels count (2) not available for PLAYBACK` — for an hour. The
engine was RUNNING, its config valid, its filters loaded; the tee was up and reporting *matched 12
cable clocks, worst mismatch 30 ppm*. Every counter on both sides was honest and every one of them
read healthy, because neither end counts the cable BETWEEN them. `tee.writer_open()` asks the only
question that fails: is anything writing the far half of this subdevice? It is structural, so it is
decidable while the appliance is idle — which matters, because that hour started with nothing
playing. Ask `stream_open` with an explicit direction: with none it globs both halves of the card
and finds the engine's own capture, answering yes on the writer's behalf.

**An assumption ages into a bug when the world around it changes, and nothing fails at the moment it
stops being true.** `tee._bus_params` said "a loopback source is AirPlay, whose parameters are
policy" and returned 44100/S32_LE/2 for every loopback. Correct while shairport wrote the bus and
was the only cable; wrong the moment each source got its own cable and a feeder in between, which
happened in a different commit that had no reason to look at this function. Selecting the 48 kHz
six-channel optical input then pinned the bus to AirPlay's stereo 44.1. The same root had already
caused a twelve-minute outage on 2026-08-30. **When a comment states a fact about the SHAPE of the
system rather than about the code beneath it, that comment is a dependency** — and this repo's
architecture facts belong to one owner each, so the fix was to ask `sources.program_sources()`,
which had been declaring every source's true width and rate correctly the whole time.

**`devices.running()` falls back to any subdevice of the card when the named one is closed** — by
design, and correct for "what is this card carrying". It is exactly wrong for "what does THIS cable
carry". Measured while fixing the above: a closed AirPlay cable answered with the bus's 8ch/48000,
and every closed cable on the second loopback card answered with the optical bridge's 6ch/S16_LE.
Gate any per-cable probe on `stream_open`, which asks about one cable and nothing else.

**A guard that pins a value it is meant to track fails on every deliberate edit.** `assert
fanout_ring_frames(48000) == 1920` reads as a regression when the constant is changed on purpose,
and invites retyping the literal. Derive it, and assert the invariant instead.

---

### An exclusive device taken from one reader must be taken from ALL of them

A `hw:` ALSA capture admits exactly one reader. So any feature that hands an existing cable to a new
owner has to find every OTHER reader of it — and "every other" is bigger than it looks, because some
of them are not moving audio at all.

TOSLINK direct mode gives `hw:Loopback2,1,1` to CamillaDSP. Two things had been reading it: the
feeder that copies it onto the bus, and the arbiter's `_has_signal` probe that decides whether the
TV is playing. The feeder was moved to the tap; the probe was not. `peak_dbfs` then opened a device
the engine was holding, got EBUSY, **read the failure as silence**, and the arbiter concluded the
source was idle — while a film was audibly playing through that exact cable. The feeder stopped, the
bus lost its writer, and the meter, the spectrum and the format follower went blind together. The
audio kept playing the whole time, because the engine had the cable it needed; only the observers
broke, which is why nothing in the logs said anything was wrong.

Two rules:

1. **Substitute upstream of the decision, once — never per consumer.** Fixing each reader as it is
   discovered gives one bug per reader, found one at a time, by a user. Here the substitution
   belongs in `feeder.sources()`, which is where the optical input's read device is NAMED: the
   feeder's decision is built from that list and the probe reads the device in it, so the two cannot
   disagree. It must be above the decision, not below it — translating inside `_start` makes the
   recorded device and the decided device permanently unequal, so the arbiter's 2 Hz tick sees a
   change every time and rebuilds the feeder forever.
2. **A failed open is not silence.** Any probe that turns "I could not measure" into a level owes
   the caller the difference. `_has_signal` already had this right for the bus (`lvl is None` means
   "no evidence", not "quiet") and wrong for a direct read.

### A signal-gated source is not a present source

`feeder.sources` requires a source to be MAKING SOUND before it counts as live, deliberately: a
connected but silent Bluetooth laptop would otherwise hold the bus forever. So "nothing is
streaming" means "quiet", not "gone".

Anything that reopens a device on that signal will therefore reopen it on every quiet passage.
Direct mode keyed the engine's capture device on it and reopened CamillaDSP each time a film went
quiet and again when it came back — four engage/release pairs inside two minutes, each an audible
gap. A device change cannot be a config hot-swap the way a mixer change can, so the cost is a real
hole in the audio, not a reconfiguration.

The rule that fixed it: **move on a positive reason only.** Another source actually taking the bus
is a reason; an idle bus is not. With one exception that must be written down or it will be
missed — the feature being switched OFF is also a positive reason, and a hold that asks only "is
something streaming" swallows it, leaving the setting saying off and the room still in it with
nothing to reconcile them.

### A real priority inversion that costs nothing measurable (2026-09-20)

**Do not "fix" `ktimers` priority without re-running the A/B.** PREEMPT_RT runs hrtimer callbacks
in `ktimers/N` at **FIFO 1**, and snd-aloop's cables -- including the optical one between
`spdif-out` and the engine -- advance on those callbacks. So the transport every audio thread
depends on is scheduled beneath all of them: `spdif-out` 10, `antinode-tee` 20, `camilladsp` 25. A
consumer outranking its own producer, which is a textbook inversion and looks alarming.

It is real. Mean runqueue wait per wakeup, `/proc/<tid>/schedstat` field 2, over 30 s:

```
spdif-out   FIFO 10    2.6 us     ran 1531.9 ms
ktimers/2   FIFO  1   46.5 us     ran   52.9 ms,  waited 419.59 ms
ktimers/3   FIFO  1   33.7 us     ran   47.4 ms,  waited 209.30 ms
```

`ktimers/2` sits on the core carrying `camilladsp` and the tee and waits 18x longer than the audio
thread it exists to serve.

**And raising it changes nothing audible.** `scripts/rt-priority-ab.py --arms 1,30 --rounds 3
--window 60`, interleaved, under a live AC-3 5.1 programme:

```
arm        ktwait_us   faults   span_mean per window      span_mean
FIFO 1        34.5        0     584.6, 620.8, 644.1         616.5
FIFO 30        0.1        0     466.1, 878.6, 620.7         655.1
```

The control is unambiguous -- 34.5 -> 0.1 us, a 345x reduction, so the arm certainly took effect
and the inversion was fully removed. The audio did not care: zero dropouts, unlocks, recentres and
xruns in both arms.

**The reason no claim can be made from the span is worth keeping.** The between-arm difference is
38.6 (6%). The FIFO 30 arm's own WITHIN-arm spread is 466 to 879 -- a range of 412, more than ten
times the difference being claimed. This is trap 7 in CLAUDE.md arriving in a new costume: the
variance swamps the effect. FIFO 30 even reads slightly worse, and that is not a finding either.

So the layer stays unbuilt, per the rule about machinery whose justification is a number from a
synthetic worry rather than from the hardware. **What was NOT tested is a loaded machine**: this
ran on four cores with headroom, and an inversion that costs 46 us when nothing is competing is a
different proposition when something is. That is a graceful-degradation question, and it is
labelled as one rather than treated as the case the design is sized for.

Two adjacent orderings found in the same audit and also untested, both correctness rather than
measured harm:

* **`bluealsa-aplay` runs at FIFO 15, above the entire TOSLINK chain at FIFO 10**, on the same
  cores (0,1). Bluetooth is deep-buffered and latency-tolerant; the optical path has to hold
  lip-sync. It is idle -- 0 CPU ticks, sleeping -- so it costs nothing today, and the case it is
  wrong for is a phone connecting mid-film.
* **CamillaDSP's `flexi_logger-as` and `flexi_logger-fl` threads run at FIFO 25**, the same
  priority as its audio threads, because the process gets one blanket policy. That is this repo's
  own "keep the instrument off the deadline" rule broken inside a dependency: a journald IPC round
  trip at audio priority on cores 2 and 3.

### The Pico's 4 ms is the S/PDIF block, not a buffer setting (2026-09-20)

**There is no "shorter FIFO" to flash.** `STREAM_BUF_BYTES` in `toslink-rx.c` is already 128 bytes
-- 32 frames, 0.67 ms -- and its comment says why it is not smaller. The 4 ms in the latency
budget is somewhere else entirely:

```c
static uint trans_count = SPDIF_BLOCK_SIZE;          /* 384 sub-frames */
```

`SPDIF_BLOCK_SIZE` is 384 sub-frames = 192 frames = **the IEC 60958 block**, which is 4 ms at
48 kHz. The DMA completes one block at a time, so samples become visible to the firmware in 4 ms
quanta however small every buffer downstream gets. `toslink-rx.c` already says this outright:
"the floor for this design however small every other buffer gets".

That it is the block and not an arbitrary choice matters, because the library is built on it:
channel status is `c_bits[SPDIF_BLOCK_SIZE / 16]` and parity is validated per block in
`_check_block`. And `pico_spdif_rx` carries its author's own warning against shrinking the
transfer count:

```c
trans_count = (pos_syncB > SPDIF_BLOCK_SIZE / 2) ? pos_syncB : SPDIF_BLOCK_SIZE / 2;
                                  // workaround: small number of trans_count can make DMA overun
```

**This is the source of the arrival jitter**, confirmed independently: the worst input gap is
35.4-35.9 ms against a 32 ms AC-3 frame, and that ~4 ms of lateness did NOT move when the kernel
tick went from 4 ms to 1 ms. So it is the Pico, not the scheduler, and it is worth ~4 ms of the
Pico row plus whatever the ring target could come down by once the jitter shrinks.

Two ways to actually get it, both of them a FORK of a third-party library rather than a setting:

1. **Halve `trans_count`** to 192 sub-frames (2 ms). Against the author's explicit warning, and it
   breaks block alignment for channel status, which this appliance does not read but the library
   does compute.
2. **Consume ahead of the DMA** by polling `dma_channel_hw_addr(ch)->write_addr` and taking
   whatever has landed, instead of waiting for the completion IRQ. Does not change the library's
   contract or its block logic, and is the better shape -- but it needs access to the library's
   buffer and channel handle, which are `static`.

Flashing itself is not the obstacle: `picotool` is installed on the appliance and the firmware
exposes `reset_usb_boot`, so a reflash needs no physical access. Recovery from an image that does
not enumerate does.

### The pipeline was 13% of the lip-sync error (2026-09-20)

**Measure at the seat before optimising the chain.** The appliance's TOSLINK path went from 177.9
to 42 ms over one session. Measured afterwards with a phone and a 1 Hz A/V calibration pattern,
the sound still reached the room **335 ms after the picture**. Everything in `chain-latency.sh`
was 13% of the fault.

Method, and the control that makes it trustworthy: film the screen, find the visual events as the
most IMPULSIVE pixels (a full-frame average will not see a small animated marker), find the audio
onsets, and take the circular-mean phase of each since the pattern repeats every second. Then
subtract the RECORDER's own offset, measured by filming a clap close to the lens -- on this iPhone
+11.4 ms, sd 2.3 over six claps. A recorder's offset biases every clip identically, so it is
invisible in the spread between them and no amount of averaging finds it. `scripts/avsync.py`.

What moved it, corrected for the phone:

| change | audio late |
|---|---|
| baseline, chain at 42 ms | 319, 335 ms |
| Apple TV "audio sync" off, TV to bypass | 232 ms |
| TV audio format Dolby Digital Plus -> auto | 260 ms (no effect; within the +/-25 ms scatter) |

So ~85 ms came from two menu settings, and the rest is the television's own audio path.

**Measured directly on 2026-09-26, superseding the phone's estimate.** With an HDMI audio extractor
between the Apple TV and the TV, the appliance receives the same programme twice -- the extractor's
analog output on the ADC8x, the TV's optical output on the Pico -- and `scripts/tv-delay.py`
timestamps both on CLOCK_MONOTONIC in one process and cross-correlates them:

    capture 1   165.2 ms   correlation 0.959, next-best peak 0.55 of it, 719 bursts
    capture 2   165.8 ms   correlation 0.960, next-best peak 0.52 of it, 719 bursts

**The TV's optical output is 165 ms behind the extractor's analog output**, repeatable to 0.6 ms.
That is four times the entire appliance. The comparison is against the extractor's ANALOG path, whose
own latency is unmeasured: if the extractor has to decode the Apple TV's AC-3 to make that analog
signal, the TV's true delay is larger by the extractor's decode time -- which would bring it close to
the phone's figure. Measuring the extractor's optical output against its analog output settles it,
and is the production configuration anyway.

**The pairing is ambiguous modulo the repeat interval**, and two clips of the same configuration
differ by ~25 ms, which is the noise floor of the method. Nothing smaller than that is a finding.

**Reading order matters here.** A test harder than reality manufactures requirements, and so does
an instrument that cannot see the whole system: the chain was tuned against a budget that stopped
at the appliance's own output, and the budget was honest about what it summed. It was answering a
different question from the one the listener was asking.

## 6. Keeping this current

**A finding that is not written here will be rediscovered.** Most of section 1 was learned twice.

The rule, and it belongs in the same commit as the work:

* **Anything that costs more than an hour to diagnose gets an entry**, with the measurement that
  settled it and the number that was wrong. A trap without its evidence is folklore.
* **A finding that contradicts an entry rewrites that entry** rather than being appended after it.
  Two conflicting paragraphs are worse than one wrong one, because the reader cannot tell which is
  current — that is exactly how the "raised from 40" story sent an investigation looking for the
  cost of a doubling that never happened.
* **When a comment in the code and an entry here disagree, the code comment wins and this file is
  wrong** — the code is what runs. Fix this file in that same commit.
* **New components add their own section** before they are called finished, alongside the counters
  CLAUDE.md requires them to ship with.
