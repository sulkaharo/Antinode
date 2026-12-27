# Backlog

Work that is wanted but not started, with enough context to pick up cold. Things that are
merely *possible* do not belong here — only things someone actually asked for, with the
reason they asked.

---

## The desktop imposing its own state on the appliance (2026-07-29 .. 2026-08-22, still open)

**Reported six times, in three sessions, wearing different clothes each time.** One attempted fix
("implement the Pi persistence refactor", 2026-08-02) did not close it, because the reports were
treated as separate bugs rather than as one class.

* 2026-07-29 *"I've selected the USB device for output multiple times now for the Pi, but it keeps
  reverting to loopback"*
* 2026-08-02 *"the remote doesn't list a profile as selected, implying that's not persisted on the
  Pi"*
* 2026-08-15 *"I switch to the 5.1 correction, then restart and the profile reverts to the 2.1
  profile"*
* 2026-08-22 *"the web remote shows the correct 5.1 correction profile as active, the Mac app keeps
  showing the 2.1 bass profile"*
* 2026-08-22 *"when I open the mac app and go to the playback tab, it applies local settings to the
  PI. I just opened the view and it changed the volume"*

**The mechanism.** `gui_imgui._save_settings` persists eight APPLIANCE facts into the DESKTOP's
`~/.corrector/settings.json` -- `layout`, `n_channels`, `volume`, `makeup`, `loudness`,
`loudness_ref`, `play_mode`, `active_profile` -- not namespaced by target host. `_apply_settings`
restores them at launch, and the Playback composer builds a request out of them. A desktop that has
ever driven a local engine therefore carries local values and imposes them on whatever it connects
to next.

**What is fixed (2026-08-29).** Measured rather than assumed, by capturing an actual `/api/start`
body: `/api/start` persists the incoming routing and then plays from what is persisted; the overlay
replaces the routing, devices, capture and channel counts with the appliance's own -- and now the
sample RATE too, which was the one routing-derived field it did not take. Volume is not sent at all:
the desktop adopts, and `_restore_volume()` re-asserts the appliance's after every start.

**What is not.** `loudness` and `makeup_db` still travel with the request. That may be correct --
`_play`'s design note says the profile owns the CORRECTION (filters, delays, loudness, LF mode) while
`hardware.json` owns the SYSTEM -- and deciding otherwise changes what plays, so it needs ears.

**Why it kept coming back.** Each report was a different FIELD of the same fault, so each fix closed
one field. The general guards are what stop the seventh: `test_state_ownership.py` makes every
persisted key declare which machine owns it and lets the debt list only shrink, and
`test_no_write_on_render.py` renders every tab against an appliance that disagrees on every shared
field and fails on any POST.


## Open items, numbered

Kept here because a session task list does not survive the session. Numbers match the working
list from 2026-08-02; closed items are listed with their outcome so the numbering stays stable
and a reader can see what was tried.

| # | Item | State |
|---|---|---|
| 19 | Differential phase wander between the two rate-adjusted engines | **measured, inconclusive** |
| 20 | Pole-zero modal decay shaping as biquads | done |
| 21 | A mode is nulled *or* shaped, never both | done |
| 22 | Frequency-dependent sub-to-mains phase match, 40-160 Hz | **open, blocked on #19** |
| 23 | Position-variance regularisation + per-band averaging | done |
| 24 | ISO 226 loudness-keyed compensation | done |
| 25 | T20 confidence intervals, noise-floor truncation, room temperature | done |
| 26 | Frame-accurate drop counting in antinode-tee | done |
| 27 | Floor: never end below the uncorrected response | done |
| 28 | Re-measure "kolme" -- contaminated by the short-write clicks | **open** |

**#19 -- differential wander, measured 2026-08-02, NOT settled.** 65 samples over 128 s of normal
playback: mains buffer 2039 +/- 85 frames, sub 2044 +/- 24; rate adjust +4 and -59 ppm. That is a
differential of sd 1.80 ms, span 9.06 ms -- at 80 Hz, 52 deg sd, if it is real acoustic delay.
`GetBufferLevel` is an instantaneous counter sampled every 2 s, and the mains sd is 3.5x the
sub's while the mains engine does far more work, so this may be load-driven counter jitter rather
than output timing. **To settle:** ten crossover-region sweeps over twenty minutes in a quiet
house, and see whether the acoustic phase moves.

**#22 -- sub-to-mains phase.** The inter-channel stage does broadband delay, polarity and level
only; a single lag cannot align a phase curve that rotates 180+ deg across the overlap octave.
Fit a low-order all-pass or short FIR on the sub engine maximising |complex sum| at the seat
across 40-160 Hz, from multi-position complex data already captured. Worth 2-4 dB of
crossover-region smoothness -- **but if #19 turns out to be real acoustic wander, this is
chasing a moving target and the servo must be tightened first.**

**#28 -- re-measure.** The "kolme" capture predates the antinode-tee short-write fix, so its
impulse responses contain truncation clicks: broadband energy in the IR, which corrupts the noise
floor, the AR pole estimation and any T20 fitted from it. Any correction designed on it inherits
that. Delete or clearly mark it so it cannot be designed from by accident.

**Not in the numbered list, and worth stating: the two-DAC arrangement is the root of a
disproportionate share of this project's bugs.** Two independent crystals forced the per-engine
resampler and servo, and the *secondary engine* is where the faults live -- in one session, the
sub silently running with no correction and no mode-null, the modal biquads needing a
logical-to-local channel remap, and a dead fan-out stealing waits from the mains. One
multichannel card deletes that class outright. It would not remove the source-clock resampler
(AirPlay is 44.1 from a phone), but it would give it one job instead of three.


## Multichannel music: stereo → 4 corrected speakers

**Want:** two rear speakers added to the stereo pair, all room-corrected, for music. Asked
2026-07-27, to try once the 8×8-HAT Pi is running.

**What already works** (verified, not aspirational): the sweep engine measures an arbitrary
number of output channels — `record_sweep`/`measure` take `n_out_channels` and `groups`, play
a staggered sweep out of each channel in turn, and return one impulse response per channel
from a single mic position. The design pipeline is per-channel, and the routing model plus its
compiler already handle N outputs. So *correcting* four speakers is a solved path; drive
`groups = [[0],[1],[2],[3]]` and design each.

**The two missing pieces are the source and the upmix, not the correction:**

- **Getting four channels of signal.** A TV's optical out carries at most **two channels of
  PCM**, or a *compressed* Dolby Digital / DTS bitstream for 5.1 -- never more than stereo as
  uncompressed PCM. That is a fact about the carrier and it stands. The conclusion this note used
  to draw from it did not: it said optical "does not help" and pointed at HDMI eARC as the clean
  multichannel-PCM path. Reversed 2026-09-05 -- see *Capturing real 5.1 from a TV* below. For
  *music* specifically there is still usually no surround source at all, which points at the
  upmix instead.
- **Upmixing stereo to four.** Most music is stereo, so the rears are a creative reconstruction,
  not a decode. Options, cheap to rich: a matrix (rears = a gain-scaled, delayed L−R
  difference — the Hafler/Dolby-Surround trick, ~20 lines), or a proper ambience extractor.
  This is a new processing block; it belongs on the capture side, before the per-channel
  correction, and would live as a routing/source option rather than in the correction math.

**Measurement caveat to design in:** rear speakers get measured from the main seat like the
mains, which is right for level/delay/timbre matching but means the correction assumes that
one seat. Fine for a first experiment; worth stating so it is a choice, not a surprise.

**Rough order:** confirm 4-channel measure+design+play end to end on the HAT with a
test-tone source (no upmix) → add the simple matrix upmixer as a source option → judge by ear
whether a richer extractor is worth it.

**Capturing real 5.1 from a TV (film/TV, not music).** Investigated 2026-07-27, **reversed
2026-09-05.** The chain this note recommended -- TV -> (e)ARC -> an extractor that decodes to 6
analog RCA outputs -> 6 of the HAT's analog inputs -- is no longer the plan, and the reasoning
that produced it was the wrong way round.

**What the carrier does is not in dispute.** Optical carries two channels of PCM or a compressed
DD/DTS bitstream, never more than stereo as uncompressed PCM. The error was treating "needs a
software AC-3 decoder in front" as a disqualification. Nearly all TV content *is* DD 5.1 over
optical, the decoder is one dependency (ffmpeg/liba52), and everything downstream of it -- burst
parsing, level plan, rate conversion, source arbitration -- has to be built for the eARC path too.
So the decoder was never the thing that separated the two options.

**Consequence: the CM6206 rejection has expired.** This note said "its S/PDIF-in can receive 5.1
only as a compressed DD/DTS bitstream, which then needs software AC-3/DTS decode -- avoid." That
premise is now the design. A USB card with a TOSLINK input is back on the table and is the
cheapest front end by a wide margin, because `feeder.py` already treats "a hardware input copied
onto the bus" as a first-class, supervised case. The PIO route has no such precedent in the box.

**Front ends, cheapest first.** All three deliver the same 32-bit subframes; the ~90% of the work
downstream is identical, so build the bridge front-end-agnostic and choose late.

1. **USB capture with optical in.** No board, no PIO, no DMA question, lands on an existing path.
   The one thing that kills it is device firmware muting or resampling non-audio data. That is a
   test, not a research project -- count 0xF872/0x4E1F sync words over ten minutes, expect 31.25/s
   and zero CRC failures. **Not yet run.**
2. **A hardware S/PDIF receiver (DIR9001 / WM8804) emitting I2S, captured by PIO as an I2S
   slave.** Clock recovery, BMC decode, lock detection and rate indication in silicon, several as
   pins rather than registers. The PIO program collapses to roughly five instructions and is
   rate-agnostic because it follows BCLK. It does NOT help with the clock domain -- the receiver
   must be I2S master, which is why it cannot land on I2S0's free SDI0 line.
3. **PIO biphase decode** (elehobica/pico_spdif_rx ported to RP1). Last resort. Sized as the main
   event in the original plan; it is the smallest part.

**A DIR+ASRC part (SRC4392, CS8422) is a dead end here.** It would re-clock S/PDIF onto the Pi's
I2S0 clock and need no servo at all -- but ASRC destroys an IEC61937 bitstream, and its bypass
mode puts the receiver back in charge of the clock.

**Why not eARC.** It buys DD+ native instead of a DD transcode, TrueHD from disc players, and
multichannel LPCM from consoles (which can bitstream DD anyway). Against that: an HDMI handshake
that is notoriously flaky, a decoder whose dialnorm/DRC/bass management is not ours to control,
six analog channels and therefore six ADCs plus an extra analog stage inside a room-correction
system, and the extractor's DACs as a **fourth** free-running clock.

**Still true from the 2026-07-27 investigation:** the TV must be set to Bitstream/Dolby, not PCM,
or it downmixes to stereo first. Capture takes arbitrary `in_channels`, routing maps each surround
channel to its speaker as a `corrected` passthrough, and the sweep measures each speaker
independently.

**Failure modes to design in up front** (from a second-opinion review, 2026-09-05; none measured
here yet):

- **Pause and null bursts** (IEC61937 data types 0 and 3) are silence with a valid clock, not lock
  loss. Use libavformat's `spdifdec.c` as the reference rather than writing a burst parser -- it
  also handles the byte-swapped payload case (0x770B vs 0x0B77).
- **PCM<->bitstream flapping.** The TV emits PCM for menu clicks and AC-3 for content, sometimes
  within a second. The sync word is truth; the channel-status non-audio bit lags by up to a
  192-frame block and is a hint. Hysteresis plus a short fade each way.
- **Dialnorm.** ffmpeg/liba52 apply it by default (target -31 dBFS), so the AC-3 and PCM paths sit
  at different levels while the TV flips between them. Decide DRC explicitly (probably off).
- **Channel order is a trap this project has already fallen into once.** liba52 interleaves LFE
  FIRST (LFE, L, C, R, Ls, Rs); ffmpeg gives FL FR FC LFE BL BR. The level trims that landed on
  the subwoofer were the same shape of bug. This wants a per-channel test-tone guard, not a
  comment.
- **A permanently-lit source.** A TV that is on but silent emits valid digital zero all day. It
  must not steal the bus from AirPlay by being lit, and "a servo hunting round digital silence" is
  measurement trap 8 exactly.
- **acmod changes per frame** (a 2.0 advert inside a 5.1 programme). Keep the bus format fixed and
  remap per frame. Reject bsid > 10; E-AC-3 should never appear over optical.
- **Burst extraction detail:** the payload occupies the 16 MSBs of the 24-bit audio field,
  transmitted LSB-first per subframe. Wrong here gives valid-looking words and no sync.

**The clock domain is the hard part, and the engine's servo cannot do it.** CamillaDSP's servo
measures the aloop cable timer, not the TV, so the TV->bus conversion has to live inside the
bridge, after AC-3 decode -- the bitstream stays in the TV's clock domain until it is PCM. One
ASRC, one code path, PCM and decoded alike. What to build: a Fons Adriaensen DLL driving
zita-resampler's `VResampler`, which is designed for continuously varying ratios in small steps
(zita-ajbridge's problem exactly). Never drop or insert samples -- 100 ppm is about five clicks a
second. Design for **steps**, not only drift: switching TV inputs may step f_TV rather than drift
it, so the loop must re-seed within a second without an artefact.

Two claims worth an hour each, neither verified:

- aloop's timer runs on jiffies, i.e. the same oscillator as `CLOCK_MONOTONIC`. If so, f_TV/48000
  is measurable by timestamping capture buffers against `CLOCK_MONOTONIC` over 10-30 s windows.
- snd-aloop's `timer_source` could slave the bus to `hw:sndrpihifiberry`, which would remove one of
  the three clock bridges outright and make a flat engine servo *correct* rather than broken. This
  is a system-wide change while the boot-race fault is still open, so it is a separate decision.

**Measure in this order:** (a) bit-exact bitstream pass-through through whichever front end;
(b) f_TV - 48000 in ppm, its wander over an hour, and its behaviour across a TV input switch;
(c) transport gap test; (d) end-to-end latency with a clap/flash test.

**Bus width: asked 2026-09-05, and it is not a blocker.** The concern raised was that a surround
source would force the bus, the tee's fan-outs and every existing writer onto a wider fixed
format, with AirPlay writing FL/FR into it -- a change to AirPlay and the hardware capture rather
than to the TV input. **Measured on the appliance the same day: the bus is already
8 channels, S32_LE, 48000** (`/proc/asound/Loopback/pcm1c/sub0/hw_params`), as is the DAC8x in
both directions. The single-DAC8x move did this work already. 5.1 fits with two channels spare,
the DAC8x's even-count constraint is satisfied, and shairport's 44.1 stereo continues to reach the
bus through `plughw`. Nothing to do -- recorded so it is not re-raised as an unknown.

**Practical gotchas for the 5.1-TV chain:**

- **Lip-sync is the real limiter for video — and the low-latency correction already exists.**
  (An earlier version of this note claimed it needed building; that was wrong.) Latency in this
  project comes from exactly one place: the **excess-phase stage**, which deliberately spends
  pre-delay to correct group delay. Both realisations are causal without it — a magnitude-only
  design has `latency_samples = 0` on the FIR path *and* on the fixed-pole parallel path
  (`parallel.py`, whose whole premise is long modal memory at zero latency). So the TV chain is
  served today by designing a profile with excess-phase off (or the parallel realisation, which
  is its natural fit). What is actually missing is only **packaging**: a "low latency (video)"
  preset in the Correct tab that pins those choices, and the profile's total latency displayed
  in the UI so lip-sync is a number, not a guess.
- **Input level** — *applies only to the analog-extractor path, which was dropped 2026-09-05.*
  Consumer 5.1 analog is line level (~2 Vrms); the HAT's ADC would have to be a line input, not
  mic. Kept because it is the one gotcha that comes back if that path is ever revived.
- **LFE:** discrete, already low-passed; route to the sub output. The standard adds +10 dB to
  LFE, so a per-send trim on that channel is usually wanted.

---

## AC-3 dynamic range compression: measured, NOT a problem, do not chase it again (2026-09-13)

**Negative result, recorded so the next session does not re-derive it.** The hypothesis was mine and
it was wrong.

ffmpeg's AC-3 decoder defaults `drc_scale` to 1, meaning it applies whatever dynamic-range
compression the stream requests -- where an AV receiver in normal mode would not. That looks like a
ready explanation for "the bass is not there", and it is worth exactly nothing on this appliance:

* 22 s of the TV's OWN bitstream, captured off the Pico (stop `antinode-spdif`, run
  `spdif-usb-src | spdif-decode --from-s16 --expect bitstream > /dev/shm/cap.spdif`), decoded twice
  with `-drc_scale 1` and `-drc_scale 0`: **0.00 dB difference on all six channels, and on every
  one of 439 fifty-millisecond blocks.** Max |delta| 0.00.
* The same file downmixed to stereo, in case ffmpeg only applies DRC on a downmix: **max sample
  difference 0.000e+00.**

**The instrument was checked before the result was believed**, and this is the part worth copying.
A first "positive control" -- ffmpeg-encoded AC-3 with a deliberate 34 dB level alternation -- also
showed 0.00 dB across `drc_scale` 0, 1 and 6, which proves nothing either way, because ffmpeg's own
AC-3 ENCODER writes no `dynrng`. Two identical nulls, one meaningful and one vacuous. What settled
it was asking the decoder to reject the option: `-drc_scale 99` returns

```
[ac3 @ ...] Value 99.000000 for parameter 'drc_scale' out of range [0 - 6]
```

which proves the option reaches the AC-3 decoder's own option table. Only then is a null a finding.

**So: the stream carries no DRC metadata, and no code was changed.** Adding a `--drc` flag would be
machinery for a requirement nothing measured.

**What would reopen it.** One capture, of one 22 s window, of ONE kind of content -- a film through
a TV app. Broadcast television routinely does carry `dynrng`. If dynamics ever seem squashed on live
TV specifically, re-run the capture above on a broadcast channel; a non-zero delta then is real, and
the flag earns its place with evidence. The capture recipe is the whole cost.

Stream for the record: `ac3, 48000 Hz, 5.1(side), fltp, 640 kb/s` -- full rate, six channels.

## The TOSLINK input WORKS, 2026-09-05 -- and the gate finally ran

`backlog.md` has defined one measurement as the decision between the three front ends since this
branch opened, and recorded it as never run: *count 0xF872/0x4E1F sync words for ten minutes,
expect 31.25/s and zero CRC failures*. It runs now, and **front end 3 -- the one ranked last --
is the one that passed it**:

    captured 12500000 bytes = 2.0000 s of samples in 2.0014 s wall (0.1% lost)
    subframes 192013   parity errors 0   frame rate 48003.0 Hz
    62 AC-3 bursts at 31.00/s against 31.25 expected
    crc ok=62  fail=0  ->  PASS

640 kbps AC-3 at 48 kHz, validity bit set as a bitstream should. The full hardware story is in
[toslink-hardware.md](toslink-hardware.md); the software is `linux/spdif-capture.c` (PIO capture),
`linux/spdif-decode.c` (biphase -> subframes -> S16_LE), `linux/pio-calibrate.c` (proves the
capture), `src/corrector/spdif.py` (IEC 61937 framing, test oracle only -- never runtime) and
`scripts/spdif-gate.py`.

**The ranking in the section below is not wrong, and it is now moot for this appliance.** A USB
card would have been cheaper and brought its own receiver and supply. But the board exists, it
passes, and the ~90% of downstream work -- burst parsing, AC-3 decode, the level plan, the clock
conversion -- was always going to be identical whichever front end won. That is why it was built
front-end-agnostic.

**What the day actually cost, and the lesson worth more than the result.** Four soldering sessions
were spent chasing a 5-13% "glitch" population that was **fabricated by a kernel DMA bug**: the
rp1-pio driver sets the RX FIFO DREQ threshold to 1 word while the channel bursts 8, so six or
seven reads per request come from an empty FIFO and return stale data. Fixed upstream 2026-06-17;
this appliance's kernel predates that by eight days. One call after `pio_sm_config_xfer` fixes it:

    pio_sm_set_dmactrl(pio, sm, false, 0x80000100 | 8);

The decoder had been validated against a synthetic stream and passed 799/800 -- but that stream
went in as a FILE, so the path from pin to bytes was never calibrated, and an uncalibrated
instrument was used all day to draw conclusions about hardware. `linux/pio-calibrate.c` exists so
that cannot recur: it generates a square wave on one state machine and captures it on another
through the identical DMA path. **Run it before believing any capture measurement.**

Two of the four hardware changes were real fixes that would have been needed anyway: the 30 pF
output cap (without it the receiver free-runs at 16-25 MHz with no light) and a 74HC14 gate whose
input floated while its output was shorted to ground. The other two -- 101 ohm of series
termination and moving the supply bypass -- addressed a fault that did not exist, and series
termination could not have mattered anyway: a reflection on 50 cm of twisted pair has a 5 ns round
trip against a 122 ns pulse.

### Still to build

1. **AC-3 decode to 6 channels.** Use liba52 or ffmpeg; the traps are already recorded below --
   liba52 interleaves LFE FIRST (LFE, L, C, R, Ls, Rs) while ffmpeg gives FL FR FC LFE BL BR, and
   dialnorm moves the level between the AC-3 and PCM paths.
2. **The clock conversion**, after decode, inside the bridge. CamillaDSP's servo measures the aloop
   cable timer and structurally cannot bridge the TV's clock.
3. **Continuous capture.** 0.1% loss is fine for measurement, not for music. Cyclic DMA landed
   upstream 2026-09-03, is in no release, and piolib has no wrapper.
4. **PCM/bitstream flapping**, pause and null bursts, acmod changes per frame -- all recorded below
   and all still unimplemented.

## The TOSLINK port: hardware for the optical input

**Started 2026-09-05. Designed, costed and drawn; nothing soldered.** This is front end **3** in
the ordering above -- the last resort, not the first move. It is written down in full because the
design work is done and should not be re-derived, and because two of the parts facts are wrong in
the source document this project was handed.

**The hardware is documented in full in [toslink-hardware.md](toslink-hardware.md)** -- parts, the
pinout, the circuit, the perfboard layout, the connection list and the bring-up checks. That file is
the version of record; this section is the reasoning, and the two do not overlap. The published
build sheet at https://claude.ai/code/artifact/a38a14bb-f8a4-4957-8aac-dff8329cc3f7 is the same
content laid out for the bench, with drawings.

**Do not build it yet.** The USB front end costs a card and an evening and lands on `feeder.py`'s
existing supervised path; this costs a board, a PIO port and a transport that has no precedent in
the appliance. Run the sync-word test on a USB card first. If that passes, this section is
history rather than a plan.

**Chain:** Cliff ORJ-8 optical receiver -> 74HC14 Schmitt buffer at 3V3 -> GPIO12 (header pin 32)
-> RP1 PIO -> DMA -> S/PDIF subframes -> IEC61937 -> AC-3 -> 6ch PCM -> the bus.

**Measured on the appliance 2026-09-05**, not assumed:

- Pi 5 Model B Rev 1.1, kernel `6.18.34+rpt-rpi-2712`.
- `rp1_pio` loaded, `/dev/pio0` present. ~~piolib userspace is not installed.~~ **Installed and verified 2026-09-05** (`linux/piolib-setup.sh`); see [toslink-hardware.md](toslink-hardware.md).
- `pinctrl get 12` -> `GPIO12 = none`, pull-down. Unclaimed, so the RASPIAUDIO experimental
  S/PDIF-out module the source doc warns about is not in the way.
- GPIO18-27 are all `I2S0` (SCLK, WS, four SDI/SDO pairs) -- the HAT. GPIO0/1 are its EEPROM,
  reading `Raspiaudio.com / 8xOUT / 0x2400`. GPIO5 is configured as an input by something.
- `pwm-pio.dtbo` and `ws2812-pio.dtbo` ship in `/boot/firmware/overlays`, so kernel-side PIO
  clients exist as precedent. There is no spdif overlay.
- **The Pi 5's second I2S is unreachable**, which is why a hardware receiver would still need PIO.
  `i2s-gpio28-31.dtbo` is `compatible = "brcm,bcm2835"` -- Pi 4 and earlier -- and on a Pi 5
  GPIO28-31 are PCIE_RP1_WAKE, FAN_TACH, HOST_SDA and HOST_SCL, none of them on the 40-pin header.

**Two parts facts the source document gets wrong.** Both would cost a rebuild:

- It names `FCR684205R` / ORJ-5 in prose but a Partco SKU of `TORX-ORJ8`, which is Cliff
  `FCR684208R`. Only the ORJ-8 drawing carries a numbered pinout, and it is **1 = Vout, 2 = GND,
  3 = Vcc** -- pin 1 is the OUTPUT. Port facing you, pins down, they read 3-2-1 left to right.
  Treating pin 1 as Vcc puts 3V3 into the receiver's output stage. The ORJ-5 datasheet has no
  numbered view at all, only an unlabelled Vcc/GND/Vout block, so following it means guessing.
- It omits the **30 pF between GND and Vout** that Cliff's precautions call for, and it says
  "four gates remain unused" without tying their inputs. Floating CMOS inputs oscillate and draw
  supply current on the same 3V3 rail as the signal gate -- pins 5, 9, 11, 13 to GND.

**The 74HC14 is insurance, not a requirement.** The ORJ-8 is a complete receiver with a comparator
on board, specified `tr/tf <= 25 ns` against a 163 ns minimum cell, and at a 3V3 supply its output
is already 3V3 logic -- so the buffer is neither a Schmitt necessity nor a level translator. Known
RP2040 receivers drive GPIO straight from a module like this. Keep the bypass (`J1 Vout` direct to
GPIO12) as a first-class diagnostic: running with and against the buffer separates a
signal-integrity problem from a decode problem in one move.

**Arithmetic, settled:** at 48 kHz a frame is 2 subframes x 32 bits, biphase-mark doubles it, so
6.144 MHz cells and a **163 ns minimum pulse** (longest, in preambles, 3 cells / 488 ns). RP1 PIO
at 200 MHz gives ~32 clocks per cell. Decoding to 32-bit subframes in PIO is ~384 kB/s out; handing
over raw oversampled edges is nearer 3 MB/s.

**AC-3 latency is smaller than first written.** An earlier note here said "~32 ms plus buffering".
At 640 kbps the burst is 2560 bytes of the 3072 available 16-bit slots per 1536-frame period, so it
has fully arrived about **13 ms** in (~9 ms at 448 kbps) and can be decoded then. The full 32 ms is
only paid by a parser that waits for the next preamble to delimit the burst -- use the Pd length
field. Against that, lip-sync has headroom: a magnitude-only design already has
`latency_samples = 0`, so the "low latency (video)" profile noted above is what pays for this.

**The open question that decides feasibility, and it is not the PIO program.** Whether piolib can
stream this continuously. The "~10 us per operation" figure quoted early is the firmware mailbox
round trip for register operations, **not** a bound on `pio_sm_xfer_data`, which is a DMA transfer
per ioctl with buffers configured ahead. Reviewed opinion is that it is probably gapless when
buffers are queued, at roughly 60% confidence, since RASPIAUDIO's S/PDIF *output* would click
otherwise. Against that, the RX FIFO is 4 words (8 joined) = about 83 us of slack at one word per
10.4 us, and `push noblock` drops silently. **Run a counter program for an hour before believing
either way.** A kernel ALSA driver on the in-kernel PIO API is the proper version and yields a real
capture device, but an out-of-tree module breaks on every rpt kernel update -- which the
install-path rule in CLAUDE.md would rightly flag.

**PIO is a shared, tiny resource:** one block, four state machines, 32 instruction slots for the
whole system. If this ships, the budget goes in writing so a future fan-PWM overlay does not
silently break the TV input.

**LG C8 behaviours not yet established:** whether its optical output is fixed at 48 kHz, whether
DD+ from apps is transcoded to DD 5.1, whether DVB AAC is transcoded, and whether the C8 got eARC
by firmware. The sync-word counter answers all four in one afternoon of channel-flipping, on
whichever front end is in place.

---

## Binary framing for the telemetry stream (only if it ever matters)

Telemetry frames are JSON with base64 payloads over a long HTTP response. Measured cost of
that choice: **34% bandwidth overhead** (5313 vs 3968 bytes a frame) and **37 microseconds**
to encode and decode one, which at 30 Hz is 0.11% of one core. 156 kB/s where raw binary
would be 116 kB/s.

So there is nothing to fix yet. If there ever is — many more channels, a much higher frame
rate, a link that cannot carry it — the cheap answer is length-prefixed binary frames over
the same HTTP response: a 4-byte length and a 1-byte type ahead of the raw arrays. That
recovers the whole 34% and the parse cost, and changes one function on each side.

**Not gRPC**, including for the desktop UI's own link to the backend, which is the form of
the question worth answering carefully:

* **The GUI link and the Pi link are the same link.** The UI is a client of the same API
  whether the service is on this machine or across the room. So "gRPC for the GUI layer"
  means the Pi serves gRPC for the desktop and HTTP for the phone remote — the second
  protocol does not go away, it relocates onto the Pi.
* **Its flow control is the wrong shape for meters.** Telemetry deliberately keeps the newest
  frame and drops the rest; a meter showing a queued frame from two seconds ago is worse than
  one that skipped. gRPC would buffer them and we would be defeating what we paid for.
* **The real win is a declared schema, and that already exists** — the dataclasses in
  `runtime.py` with `as_dict`/`from_dict`, round-trip tested, plus a conformance suite that
  runs both implementations against each other.

Where it would genuinely be cleaner: job progress as a server-stream rather than polling.
That is about twenty lines of polling today.

(A secondary reason: grpcio is a large binary wheel per platform, inside a frozen Windows exe
and on ARM.)

---

## Split measurement: speakers on the Pi, microphone on the laptop

**Built 2026-07-28.** The natural arrangement once the Pi is wired to the system: the
calibration mic is a USB device on the laptop you are sitting with, and moving it to the Pi
would mean moving the Pi. `runtime.measure_split(player, params, in_device)` plays on the
player and captures here; the agent's `/agent/play_sweep` plays the excitation and captures
nothing.

Why two machines and two clocks is sound, rather than the compromise it looks like:

- **Inter-channel timing survives** because every channel is played from ONE staggered buffer
  on the player's own clock. Only the *global* start instant is unknown, and nothing
  downstream uses it — arrivals are reported relative to each group's scheduled start, and
  absolute distance comes from a user-set anchor. A per-channel HTTP trigger WOULD destroy
  this, which is why the endpoint plays the whole schedule in one call.
- **Clock drift is already handled**: `correct_clock_drift` estimates DAC-vs-ADC drift from
  the spread of the staggered arrivals and resamples onto the playback clock. It was written
  for a mic and an interface with independent crystals, which is exactly this case.
- **The trigger offset is measured**: capture starts first and runs long, then the recording
  is aligned by locating the first group's actual arrival. After that the ordinary per-group
  search runs, so the pipeline is the single-machine one unchanged.

Two things learned making it work on real hardware:

- **`aplay`, not PortAudio, on Linux.** PortAudio enumerates only `hw:` devices plus
  default/pulse, so it cannot address an ALSA *plugin* — which is exactly what a merged
  multi-card device is. This endpoint only plays, so giving up PortAudio's callback machinery
  costs nothing and buys any device name in `asound.conf`.
- **Silence is reported, not deconvolved.** The first real run had the speakers unplugged, and
  the deconvolution cheerfully locked onto the noise floor: four impulse responses with peaks
  around 1e-5 and arrival times that were pure chance. There are now two guards — an overall
  "the microphone heard nothing" check, and a per-channel one for a speaker that is silent
  while others are not.

**Still to do:** the GUI does not expose this yet — the Measure tab still assumes the
measuring machine also plays. The model to present is per-host capability: each Antinode
declares what it HAS (outputs, inputs, a mic), and a measurement pairs a player with a
capturer. Also unverified acoustically: the split path has run end to end but never with real
speakers connected, so the numbers it produces are still unproven.

---

## Two USB cards as one device: REMOVED 2026-08-14

**The whole card-merging feature is gone** — `alsamerge.py`, `/agent/merge`, `/agent/unmerge`,
`merge_devices`/`unmerge_device`, and the GUI workers behind them. It was a bad idea and it had
already been abandoned in practice: the Routing tab stopped creating merges some time ago (each
card a strip points at becomes its own CamillaDSP engine), so what remained was dead code with
live plumbing — the merge UI's workers had no callers at all.

Two reasons it was wrong, beyond being unused. The clock problem below was never solved and could
not be, and the merge gave the system a *second* way to describe a routing that the per-strip
patchbay already described better — an N-channel blob whose member map had to be reconstructed for
the user, against a strip that simply names its card and channel.

What was NOT merging and survived, rehomed into `devices.py` because they are device facts:
`list_cards()` (with its channel reader **fixed** — see the note on the 8xOUT below),
`card_attenuation()` and `set_card_volume()`. The `cards()` payload's `supported` flag is now
`multi_device`, which is what it had quietly come to mean: "this target can drive several output
cards at once, one engine each", i.e. the remote's own `IS_LINUX`. Both ends need deploying
together for that rename.

The original note follows, since it is the record of what was measured.

**Done 2026-07-28** on the first Pi: `/etc/asound.conf` defines `antinode4` as an ALSA
`type multi` device binding card "Audio" (ch 0-1, mains) and card "Device" (ch 2-3, sub
line-out) into ONE 4-channel playback device. CamillaDSP opens it and runs corrected 4-channel
playback with bass management -- verified, `running='corrected'`. The `antinode4p` plug wrapper
exists because `multi` demands a single format both cards speak.

**The unresolved part is clocks, and it decides whether this is livable.** `type multi` does no
rate compensation: the two USB cards have independent crystals, so a startup alignment walks
away at the drift rate and one card eventually xruns. `scripts/latency_diff.py` measures both
numbers electrically -- patch card A's out to its own input L and card B's out to input R, and
one capture stream sees both arrivals, so unknown stream-start offsets cancel and the
inter-channel difference IS the inter-card offset. It fires two bursts 20 s apart, so it also
reports drift in ppm and ms/minute.

If drift is a few ppm, a fixed sub delay holds for a session. If it is tens of ppm (likely for
two cheap dongles), the honest options are: put the sub on the SAME card as the mains (what the
8-in HAT solves), or resample one card against the other (an `snd-aloop` + rate plugin chain,
or CamillaDSP's own rate adjust, which corrects capture-vs-playback and not
playback-vs-playback). Nothing in Antinode papers over it.

Also learned: card A ("Hifi Audio") plays 44.1-192 kHz but its ADC is 8 kHz mono-grade; card B
("USB Audio Device") is S16_LE only, 44.1/48 kHz, with a MONO input. Neither is a measurement
input. Fine for the latency script (8 kHz is ample for 900 Hz burst onsets at ~±30 us).

---

## The Pi appliance's device model: one card in, one card out

How Routing works today, so the 8x8-HAT question has a written answer:

**We list the channels of the ONE selected input device and the ONE selected output device**
-- not a merged view across every device on the machine. The two dropdowns pick a capture
device and a playback device; the input strips are that capture device's channels, the output
strips that playback device's. When a laptop drives a Pi, the devices listed are the *Pi's*
(over `/agent/devices`), which is correct.

This is a CamillaDSP constraint, not ours: the engine has exactly one capture and one playback
device. So on a Pi with an 8-in/8-out HAT, you select the HAT for both and get eight input and
eight output strips -- that case works.

**What does NOT work as-is: spanning two cards from ONE engine.** The Pi's onboard audio jack and
the HAT are separate ALSA devices, and no single CamillaDSP instance can send some channels to one
and some to the other. The answer is **one engine per card** — which is what the routing does
today: every card a strip points at gets its own CamillaDSP, each disciplining its own DAC against
the shared loopback bus.

⚠️ **The ALSA aggregate below is NOT the answer, and is no longer implemented** (see "Two USB cards
as one device: REMOVED"). It is kept here only to explain why: `type multi` does no clock
compensation, so the member cards drift apart until one xruns.

    pcm.antinode_out {
        type multi
        slaves.a { pcm "hw:HAT"  channels 8 }
        slaves.b { pcm "hw:0"    channels 2 }   # onboard
        # ... bindings mapping 10 logical channels onto the two cards ...
    }

Then `antinode_out` shows up as a single 10-channel device and Routing gives ten strips. This
is Pi-image work -- generating that stanza from the detected cards, and probably a "combine
these devices" button in Routing that writes it -- not something the current code does.

**Clock domains.** Capturing from one card and playing to another means two clocks; the config
already sets `enable_rate_adjust`, so it resamples rather than drifting, but same-card in/out
(the normal HAT case) avoids the resampler entirely and is what to prefer.

**Capture default.** `pcap_sel` defaults to the first device whose name contains "BlackHole",
which is a macOS loopback that does not exist on a Pi -- there it falls back to device 0. The
appliance's own capture for the phone-remote path is set by `remote --capture` instead. A
Pi-aware default (the HAT's line-in, or an AirPlay/Bluetooth loopback once those exist) is
worth doing when the Pi image is built.

---

## Standing auto-update for the Pi — waiting on the repo going public

**Status 2026-07-28: deferred by decision until the repo is public.** Asked for as "ensure
the Pi is running the latest at all time." It was built (a `linux/antinode-update.sh` +
systemd timer that `git fetch`es origin/main and `reset --hard`s to it — deterministic so an
appliance never stops on a conflict, dep-sync only when `uv.lock` moves, engine-restart only
when the tree moves) and then **removed**, because it cannot work yet: this Pi is
rsync-provisioned (no `.git`) and the repo is **private**, so the timer only ever no-ops
("not a git checkout — skipping"). Until then the Pi is kept current by re-running
`linux/pi-deploy.sh` (rsync + restart) from the dev machine — that is the whole update story.

**To pick it up once the repo is public** (git history holds the removed version — see the
commit that added it, `8d05e86`, and the one that reverted it):
1. On the Pi, make `/home/sulka/corrector` a real checkout: `git init`, add
   `https://github.com/sulkaharo/Antinode.git` as origin (public → keyless HTTPS fetch, no
   deploy key needed once public), `git fetch`, `git reset --hard origin/main` (the rsync'd
   tree already equals origin/main, so nothing is lost).
2. Restore `antinode-update.sh` + the pi-setup timer block + the two `test_pi_scripts` guards.
3. Keep pi-deploy as the *dev* path; the timer is the *standing* path. They coexist because
   the timer only acts when origin/main moves, so a mid-session rsync (unpushed) is untouched.

If the repo stays private but hands-off is still wanted, the alternative is a read-only GitHub
**deploy key** on the Pi (generate on the Pi, paste the public half into repo → Settings →
Deploy keys) plus SSH origin — more moving parts, which is why public-repo HTTPS is preferred.

## Live spectrum panels on a remote (Pi) engine — shared capture (DONE)

**Status 2026-07-29: DONE and verified on the Pi (commit "share the AirPlay loopback ... via
dsnoop").** CamillaDSP's websocket exposes per-channel levels only (already the VU source), not
samples, so the spectrum/waterfall/spectrogram/goniometer cannot be fed from it — they need the
waveform. The engine and the live tap now share ONE snd-aloop capture through `dsnoop` (module
`capshare`): engine, `arecord` and the sounddevice tap all read the same ~-62 dBFS floor from the
one ring. This is the design; the notes below are the snd-aloop/dsnoop hazards it had to clear,
kept because every one of them is counter-intuitive and cost a hardware hammer-test to find.

1. **The tap could not open its device at all.** `--capture` is a CamillaDSP ALSA string
   (`plughw:Loopback,1,0`); `SpectrumMonitor` runs through sounddevice/PortAudio, which matches
   its OWN names ("Loopback: PCM (hw:2,1)") and raises "No input device matching" on an ALSA
   string. `monitor._portaudio_input` maps hw/plughw to the PortAudio index (and passes a named
   PCM like the dsnoop straight through). Also fixes LOCAL and analog (non-loopback) remote taps.

2. **A second RAW open is worse than exclusive.** Opening `hw:Loopback,1,0` again while the engine
   holds it does not EBUSY — snd-aloop hands a different, EMPTY subdevice, so the tap read exact
   -180 dBFS. Sharing has to be at the dsnoop layer, not a second device open.

3. **Same dsnoop NAME conflicts; a different name on the same ipc_key shares.** A second opener of
   the same PCM name fails "unable to open slave" (the snd-aloop slave is exclusive). Two bare
   dsnoop names on one `ipc_key`: engine `antinode_cap`, tap `antinode_snoop`. Bare, not a plug —
   PortAudio enumerates a bare dsnoop but not a plug, and a plug over the dsnoop broke the engine
   (EINVAL). The engine captures at the loopback's native 44.1k and resamples up (`capshare.native()`
   feeds the rate, since the PCM name has no /proc card to read).

4. **A fresh dsnoop open ALTERNATES open/EINVAL** — snd-aloop toggles internal state per attempt,
   so a hard restart landed FAIL half the time (6/6 alternating, independent of any SysV ring:
   the segment key is ALSA-offset from `ipc_key`, and none persists between states). `camilla.start`
   re-spawns on exactly that error (`_capture_open_race`) and lands on the working attempt: 10/10.

5. **CamillaDSP must be the ring's CREATOR.** A tap attached across an engine restart holds the
   ring so the new engine cannot take it over (0/6). The engine drops the tap first via
   `pre_shared_capture` (the remote wires it to the tap release), and the tap opens only while the
   engine is running (attach, never create). In-process restarts with the live view held: 4/4.

6. **PortAudio caches its device list at init**, so the dsnoop must exist before init (pre-created
   in `remote.run`) AND the tap re-enumerates (`sd._terminate/_initialize`) before opening.

A `clear_stale_ring()` (ipcrm of an orphaned SysV segment) is also present as belt-and-suspenders,
though the real fix for the alternation was the re-spawn, not IPC cleanup.

## The Pi as an AirPlay and Bluetooth receiver

**Status 2026-07-29: AirPlay + continuous appliance playback working, pi-setup TODO.**
The engine auto-resumes the last playback on boot (remote.py persists last_playback.json)
and steps aside for a measurement sweep, resuming after. Two ALSA lessons for pi-setup to
encode, both learned the hard way live:
* **Do NOT set shairport `disable_standby_mode = "always"`.** It holds the loopback open, so
  the engine cannot reopen it. Leave the loopback free.
* **Do NOT set shairport `output_rate = 48000` -- it is impossible.** Correction of the
  original mistake (2026-07-28): shairport-sync accepts only 44100 and its multiples
  (88200/176400/352800), and REJECTS 48000 ("Invalid output rate ... remains set to auto"),
  so it silently kept writing 44.1 kHz. The loopback therefore sits at 44.1 kHz while the
  correction runs at 48 kHz, and demanding 48 kHz of it failed `snd_pcm_hw_params ... Invalid
  argument` (masked as a generic "Message channel error"). **The fix is engine-side, not
  shairport-side:** capture the loopback at its OWN 44.1 kHz with a raw `hw:` device (no ALSA
  plug resample) and let CamillaDSP resample up to 48 kHz (`resampler: AsyncSinc/Balanced`,
  `capture_samplerate: 44100`, `enable_rate_adjust: false`). See `sources.loopback_native` +
  `camilla._config`. Verified live: `hw:Loopback,1,0 S32_LE @44100 -> 48000 -> hw:Audio
  S24_3_LE`, audio flowing. The "always-on engine becomes the 48 kHz rate master" idea does
  not work -- it cannot make shairport produce 48 kHz.
This is now handled by the code, not by shairport.conf.

**Status 2026-07-28: AirPlay is LIVE on the first Pi.** shairport-sync 4.3.7 →
`plughw:Loopback,0,0` → CamillaDSP captures `plughw:Loopback,1,0` at 48 kHz (speexrate
converts the 44.1) → correction → `hw:Audio` (the USB card). Verified end to end with an
injected 44.1 kHz tone and live telemetry. What the setup taught, for the eventual installer:

- **snd-aloop's first opener fixes format and rate for both ends.** Raw `hw:` on either side
  deadlocks against the other's needs; BOTH sides go through `plughw` so either can open
  first. This cost one debugging round and will cost anyone else the same.
- **Cheap USB dongles capture at 8 kHz.** This card plays 44.1–192 kHz stereo but its ADC is
  a comms-grade 8 kHz mono-ish thing — fine as an output, useless as a music input. Detect
  and say so rather than letting a measurement fail mysteriously.
- After a Pi reboot the remote service returns **idle**; playback is re-engaged from the
  phone page (http://antinode.local:8080) since profile, capture and output all live on the
  Pi. Boot-straight-into-corrected is `antinode-remote.service` (D3 made it resume without a
  resume-last-state behaviour for the remote service — still open.
- Remaining from the original note: Bluetooth (bluez-alsa, same loopback pattern), a proper
  installer step for all of the above (it was done by hand over SSH this time), and the
  lip-sync question for video sources (magnitude-only / parallel profiles).


**Want:** stream from a phone or laptop straight to the Pi and have the room correction apply
to it. No cable, no loopback device on the sending machine, nothing to configure per source.

**Why this is the right shape for the Pi.** Every other way of getting audio in requires
something of the *sender* — a virtual loopback device (BlackHole, VB-CABLE), or a physical
cable into the HAT's line input. A receiver requires nothing: the Pi advertises itself, and
anything on the network can play to it. For an appliance that is the whole point, and it is
the one thing a miniDSP cannot do at all.

**What it means technically.** Both of these are just *another capture source* as far as the
correction is concerned. The engine already takes a capture device and applies the pipeline;
the work is making the received stream appear as one, and making that survive a reboot.

- **AirPlay** — [shairport-sync](https://github.com/mikebrady/shairport-sync) is the mature
  option and supports AirPlay 2. It can output to an ALSA device or a pipe, so the natural
  arrangement is shairport-sync → a loopback/`snd-aloop` device → CamillaDSP's capture. It
  resamples to a fixed rate, which matters: the correction FIRs are designed at one sample
  rate, so pinning everything to 48 kHz avoids a resampler in the middle of the chain.
- **Bluetooth** — BlueZ plus `bluez-alsa` (or a PipeWire setup) puts an A2DP sink on the Pi.
  Codec choice is audible here: SBC is the floor, AAC/aptX depend on the sender. Worth
  saying plainly in the UI what the source is, because no amount of room correction fixes a
  bad Bluetooth link, and it would otherwise get blamed on the correction.

**The awkward parts, so they are not a surprise:**

- **Sample rate.** AirPlay is 44.1 kHz, Bluetooth is usually 44.1 or 48. The correction is
  designed at a fixed rate. Either resample into a fixed-rate pipeline or design per rate;
  resampling once at the receiver is almost certainly right, but it is a real decision.
- **Two sources at once.** A phone connecting over Bluetooth while AirPlay is playing needs
  a defined answer. Probably last-one-wins with the UI saying who has the stream.
- **Latency.** Irrelevant for music, fatal for video. AirPlay carries timing for lip-sync;
  a FIR of 16k taps adds ~170 ms at 48 kHz, which is enough to matter. Worth measuring and
  reporting, and possibly a shorter-filter mode for video sources.
- **It is systemd work, not DSP work.** Services, an ALSA loopback, boot ordering, and a way
  to turn each on from the UI. That last part is why it wants the `HardwareConfig` /
  routing model to exist first — the receiver is an input, and inputs are about to become a
  first-class concept.

**Depends on:** transport through the Runtime (so the UI can configure a Pi it is not running
on), and the routing model (so "AirPlay" is selectable as an input).

**Asked for:** 2026-07-27.

---

## OPEN BUG: a measurement engine intermittently receives nothing (multi-card only)

**Symptom.** During the alignment wizard's sweep step on a 2.1 (two output cards, therefore two
CamillaDSP instances), one engine intermittently produces silence — roughly a third of runs. The
engine reports `Running`, its config is correct, its loopback subdevices report `RUNNING`, and its
own `GetCaptureSignalRms` shows silence on every input. Music playback is unaffected: it never uses
the measurement chain.

**Scope.** Multi-card systems only. A single output card is one engine and has never failed.

**What the evidence rules OUT** (each tested, most with a standalone reproducer that uses no
Antinode code and sends playback to ALSA `null`, so no sound card is involved):

| Hypothesis | Verdict |
|---|---|
| snd-aloop transport itself | `aplay`→loopback→`arecord`: **12/12 OK**, either open order |
| the tee's fan-out | `aplay`→tee→2×`arecord` opening 2 s apart: **6/6 OK** |
| `enable_rate_adjust` fighting over one card's timer | fails with it on *and* off |
| ring overflow before a reader attaches (ordering) | four orderings tried, all ~equally bad |
| the second/last engine specifically | failures hit the FIRST engine as often as the second |
| rapid teardown/rebuild not settling | 5 s settle between cycles did not help |
| local-vs-remote config mixing | reproduced entirely on the Pi via curl, no desktop involved |
| the DACs | reproduces with playback to `null` |

**What is still unexplained.** `aplay`→tee→2×**camilladsp** fails 20–60% of runs, while the same
chain with `arecord` as the consumers is reliable — yet PRODUCTION runs two CamillaDSP instances
capturing two subdevices of the same snd-aloop card continuously, for hours, without fault. The
difference between the two is repeated teardown/rebuild (which measurement mode does and steady-state
playback does not), but making the reproducer's config identical to production's (44.1 kHz +
AsyncSinc) did not fix it.

⚠️ **Caveat on that last result:** the reproducer samples the level ONCE, ~4 s in, so a chain that
stabilises slightly later reads as a false failure. Fix the reproducer to poll continuously before
trusting it. Several earlier experiments in this investigation had exactly this class of flaw.

**Reproducers** (on the Pi, spare loopback subdevices 4–6, production untouched):
`/tmp/lbtest.sh` (bare pair), `/tmp/teetest.sh` (tee + arecord), `/tmp/ratest.sh` (tee + 2 camilladsp,
rate_adjust A/B), `/tmp/prodlike.sh` (production-like config).

**ROOT CAUSE FIXED (measurement no longer builds cables).**

Measurement is now a config HOT-SWAP on the standing production chain: the engines keep their
production capture, the production tee keeps feeding them, and entering measurement replaces only
the processing -- the devices section is read back from the RUNNING config and reused byte-for-byte,
so CamillaDSP swaps the pipeline without touching ALSA. Outputs are isolated one at a time by a mute
pattern swapped during the silent gaps between segments, which needs no sample accuracy. The race
cannot be entered because nothing is ever opened. Measured: **0 of 10 runs silent**, with the levels
now identical run to run (the sub reads -7.3 dBFS every time), where before it was ~40% silent.

The spare-cable machinery (`_measure_chain_enter`, `_SourceFeeder`, the second tee, the hold/retry
scaffolding) is deleted rather than kept behind a flag -- ~350 lines gone.

The earlier workaround, for the record: The missing weight was on *when* it fails: the only
failing combination needs the cable to be freshly STARTED. Bringing one up is a race -- the reader
opens its capture, then spends real time building filters and opening its playback card before it
drains a chunk, so a fresh cable can overflow and be recovered, i.e. a capture-side restart while the
writer is already running. Lose that race and the cable wedges: both ends report RUNNING, both
pointers advance, and the reader receives digital silence for the rest of the run. `arecord` never
enters that window (it opens and drains immediately); production never re-enters it (its cables are
started once, at boot, and then run for days); measurement mode rebuilds them per run and so pays the
odds every time.

Measurement mode now PROVES each engine hears the source -- a quiet burst, then read back each
engine's capture RMS -- and restarts any engine that heard nothing, up to twice. Measured on the rig:
**0 failures in 10 runs**, against ~40% before. Two of those ten needed one restart.

That retry counter is also the diagnosis: restarting the ENGINE healed it every time, and a tee
bounce was never required, so **the wedged state lives in the capture (reader) end of the cable**.

**Still worth doing**, in order:
1. Make measurement a config HOT-SWAP on the standing production chain (same engines, same cables,
   devices section unchanged so CamillaDSP swaps pipeline/mixers without touching ALSA). That retires
   this bug class entirely rather than retrying around it, and measures the real production latency
   instead of reconstructing it on spare cables.
2. Teach the tee to notice a consumer that has stopped draining (a permanently-EAGAIN output today
   drops forever, silently) and re-open just that output.
3. Update the Pi kernel and re-test: there are post-2020 aloop race fixes upstream.
4. If a `/proc/asound/.../status` snapshot of a wedged cable ever shows BOTH ends advancing while the
   reader gets zeros, report it to alsa-devel; the reproducers below are the attachment.


## The live graphs are wired to the loopback, not to the configured capture -- FIXED

Reported 2026-07-31: with the routing's capture set to the DAC's own input (its optical in) rather
than the AirPlay loopback, playback works but every Playback graph stays dark.

The service was started with `--tap-capture hw:Loopback,1,3` -- the tee's third fan-out -- and the
tee's own source was pinned in its unit to `hw:Loopback,1,0`. So the tap read the LOOPBACK whatever
the routing captured from, and when the program arrived on a real card the fan-outs carried silence.
The engine's own capture level still moved, which is why the meters could look alive while the sample
graphs were empty.

It was never only the graphs: a `hw:` capture admits ONE reader, so on this 2.1 the tee is what makes
a non-loopback source work at all -- otherwise the mains engine holds the DAC's input and the sub
engine finds it busy.

**Fixed by making the source configuration rather than a boot argument** (`corrector/tee.py`): it is
derived from the routing's capture device, applied when a routing is saved and at service start, and
written to `~/.corrector/tee.env` which the unit reads via `EnvironmentFile=`. Applying it needs no
privileges -- `antinode-tee --watch` exits when that file changes and `Restart=always` brings it back
with the new source. Nothing is written when the source is unchanged, because the restart is a gap in
the audio.

**Verified on the appliance 2026-07-31** with the routing capturing the DAC's optical input: both
engines ran, both DACs played, and the live tap streamed real audio at -30 dBFS from the optical feed.
Four things had to be fixed along the way, each of which had made the whole system silent:

1. `camilla._config` read the capture FORMAT from the device only when its RATE also differed from
   the correction's. True for as long as the source was AirPlay (44.1 vs 48 kHz, so the branch always
   ran); the moment the source was a 48 kHz card the rates matched, the format stayed at the default
   F32_LE, and the fan-out refused it. Rate and format are separate facts now.
2. The same path then asked for `enable_rate_adjust` with no resampler to trim, which does not
   discipline a clock -- it shifts the CAPTURE DEVICE's rate, and several engines on subdevices of one
   snd-aloop card all reach for the same timer. `build_device_config` already guarded this on the
   measurement path; the playback path never needed it until the rates could match.
3. The live tap asked `arecord` for S32_LE and nothing else. It follows the device's own format now
   (`monitor._device_format`), unpacking 3-byte S24_3LE without a plug layer in the path.
4. `CHANNELS: [1 8]` from an idle device was read as ONE, so the tee opened the program as mono.
   Worse, snd-aloop then PINNED the cable to 1ch/S24_3LE/48000 and shairport (writing through
   `plughw:`) adapted to it -- so the residue outlived the fix and had to be cleared by restarting
   shairport with the tee holding the cable at the right parameters. A range is not a value.

Two things still to watch on a non-loopback source:

* **Drift.** The tee now reads a HARDWARE clock and writes to snd-aloop. The engines already
  discipline their playback against their capture (AsyncSinc + `enable_rate_adjust`), so the drift is
  absorbed downstream, but the tee's own writes into the loopback are the new place an xrun could
  appear. Its recovery path handles one; a steady stream of them would mean this needs a real
  resampler rather than a copy.
* **Parameters.** Solved, but worth knowing how: `tee.ensure` asks the driver with `arecord
  --dump-hw-params` and writes `-r`/`-f`/`-c`. It matters more than it sounds -- this appliance's DAC
  optical input offers S16_LE and S24_3LE only, and the tee's default is AirPlay's S32_LE, so the
  open would simply have failed. A rate the source is already streaming at wins over its capability
  range, because an S/PDIF receiver is locked to what is arriving.



## Varying rates and bit depths: what the chain does, and the two locking rules

Asked for on 2026-07-31 after the source became configurable: make the tee and everything downstream
work across hardware that differs in rate and resolution — and, on this appliance specifically, across
a source that *changes* while running, since both music (44.1 kHz) and TV (48 kHz) arrive on the same
optical input.

**The tee negotiates instead of being told.** `-r/-f/-c` are preferences now; `negotiate()` asks the
device what it will accept and takes that, re-asking on every reopen and reopening the fan-outs when
the answer changes. Formats offered are the ones the WHOLE chain can carry — measured, not assumed, by
feeding CamillaDSP 4.1.3 each one: it accepts `S16_LE`, `S24_3_LE`, `S32_LE`, `F32_LE` and rejects
`S24_LE` outright. A format outside that set would give a cable that opens and that nothing downstream
can read, which is a harder fault to see than a failed open.

Two snd-aloop rules turned out to be load-bearing, and they point in opposite directions:

1. **A cable's parameters are fixed while EITHER end is open.** So while the tee holds a loopback, the
   *writer* must adapt: `aplay` at 44.1/S16 into a cable the tee opened at 48/S32 is refused outright
   ("Sample format non available. Available: S32_LE"). Observed directly.
2. Therefore **a loopback source must be given AirPlay's parameters as policy, not probed.** The tee
   opens long before shairport streams, so negotiation means the tee chooses — and it chose 48 kHz,
   the correction's rate, which then pushed shairport's 44.1 kHz through ALSA's plug resampler in
   place of CamillaDSP's AsyncSinc (the better resampler, and the one the drift servo acts on).
   Hardware is the opposite: it dictates, so it is asked and never pinned.

Rule 1 also bounds recovery on a hardware rate change: a fan-out cannot be reopened at the new rate
while an engine still holds the capture side. The sequence resolves itself — the tee's close starves
the engine, CamillaDSP exits, the watchdog restarts it, and the tee's once-a-second retry has the
fan-out open at the new rate by then — so the tee treats those failed opens as normal. The watchdog
went from 15 s to 5 s because it is now what closes that loop.

**Verified on the appliance:** negotiation on real hardware with no flags (S24_3LE @ 48 kHz on the
DAC's optical input) and with a deliberately impossible preference (`-f S32_LE` on a card with no
S32 — adapts instead of wedging); adoption of a writer-pinned rate over its own preference; fan-outs
carrying exactly what the capture settled on; a 75 s soak with no xrun and no renegotiation. **Not
observed firing:** the source-changed branch itself, which needs a real relock — it cannot be provoked
on a loopback, because of rule 1.

## Patents

**See `docs/patent-watch.md`.** It reads verbatim claim text against this codebase and is far
more careful than anything summarised here; a section in this file was briefly duplicating it
badly and has been removed.

Two things it already knew that were re-derived the slow way on 2026-08-02, via a model consult
that got one of them wrong:

* **US8094826 (Lyngdorf RoomPerfect) is live to 2029-01-07**, and is a *binding design
  constraint* in patent-watch: never derive the boost ceiling from a spatially-averaged or
  spatial-variance response. It was relayed here as "expiring ~2025-26, low confidence" from a
  consult. Sulka corrected it from the filing. The project's own document had it right.
* **The Genelec modal-equalisation family is not simply expired.** US7286674 and US7742607 are,
  but there is a live successor, **US10490180 B2, ~2036**, whose claims recite only signal
  structure. What keeps this project clear is the pole-radius framing -- A(z)/A'(z), same angle,
  smaller radius -- rather than a delayed inverted copy added to a direct path. A commit message
  on 2026-08-02 described that ground as "expired", which is true of the two old patents and
  incomplete in exactly the way patent-watch was written to correct.

**Open question from that same day's work:** the modal shaping moved from a rendered FIR to
explicit biquad sections. That should if anything STRENGTHEN the distinction -- a biquad pair is
literally A(z)/A'(z) and is not a delayed-inverted-copy adder -- but the argument in patent-watch
is phrased around "a single monolithic convolution with no separable delayed branch", which is no
longer an accurate description of the code. Re-read claim 10 against the new form and update that
paragraph either way.

## RESOLVED: the AirPlay cracks were truncated writes, not clocks

**2026-08-02.** Sharp small cracks on AirPlay, absent when the same DAC was fed the same song from
an Apple TV over optical. Confirmed fixed by ear.

**Cause:** `antinode-tee` read `snd_pcm_writei`'s return as pass/fail. A SHORT COUNT is not an
error -- it is the normal answer when the ring had room for part of the block -- so the remainder
was discarded on every partial write. A discontinuity mid-block is a click, and no xrun, no
`-EAGAIN` and no counter recorded it.

It bit AirPlay and essentially nothing else because AirPlay is the only path with a rate
conversion: shairport-sync cannot emit 48 kHz, so 44.1 reaches the bus through plughw, and a
converting write returns partial counts as a matter of course.

**Fix:** a single-output tee (the source feeder -- no siblings to protect) writes BLOCKING and
writes the whole block. The multi-output fan-out tee loops as well but keeps its bounded budget of
one wait per output per block. `ABSENT_AFTER`: an output that refuses several blocks in a row has
no consumer, and waiting on it steals time from the ones that do -- with the sub engine stopped,
its dead fan-out alone was making the MAINS fan-out drop 12 blocks in 75 s.

**Three things this cost, worth remembering:**

* **The tee's buffer was tuned on a blind measurement.** 30 ms was chosen over 40 while truncated
  writes were still reporting success, so the drops being traded away were invisible. Counted
  properly: 43 in 75 s at 30 ms, 26 at 40. It is back at 40.
* **Two intermediate fixes made it audibly worse**, both by starving the READ side -- first a loop
  with no bound, then a loop with a global deadline that waited on a fan-out whose engine was
  stopped. Never spend the capture's time on a consumer that is not there.
* **The counter still conflates "lost a whole block" with "lost the tail of one".** It reports
  non-zero on a system that sounds clean. Counting FRAMES lost rather than blocks would make the
  instrument honest; until then the number is an upper bound on the damage, not a measure of it.

**Not the cause, though both were real and are fixed:** the two-crystal drift (now reconciled by a
per-engine 1:1 async resampler and rate-adjust servo), and a 16-bit downgrade plus -18 dB of
analogue attenuation left behind by a DAC power cycle.

## Clock drift on the loopback path is uncompensated, and a buffer is hiding it

**The chain has two independent clocks and nothing that reconciles them.** The bus is written by
`antinode-tee` on whatever clock the SOURCE has -- an AirPlay sender's 44.1 kHz, converted to the
bus's 48 kHz by `plughw` at a FIXED ratio -- and read by CamillaDSP, which writes a USB DAC running
on its own crystal. Nothing tracks the difference, so it accumulates until a ring wraps.

`enable_rate_adjust` is `false`, and correctly so: CamillaDSP's servo trims a RESAMPLER's ratio,
and with capture and playback both at 48 kHz there is no resampler in the pipeline. Setting the
flag without one makes it reach for the capture device's own rate instead, and several engines
reading subdevices of one snd-aloop card then fight over the same timer -- see
`export.enforce_rate_adjust`, which derives the flag rather than setting it, for why.

**What is absorbing the drift today is the ALSA playback buffer**, which makes that buffer
load-bearing rather than a latency knob. Demonstrated the hard way: CamillaDSP's chunk was reduced
1024 -> 512 (playback buffer 4096 -> 2048 frames, 85 -> 43 ms) on measurements that all looked
clean -- zero xruns, 5.6% of a core, no dropped blocks anywhere -- and it was audibly wrong within
minutes: *"scratchy noises... multiple times a second, as if there's a small electric disturbance"*
and *"a tiny bit of vibrato sometimes as if a packet is being replayed"*. Half the margin, twice
the wrap rate. Reverted.

Note what no instrument caught: the tee counts dropped blocks and reported none, CamillaDSP counts
xruns and reported none, and shairport logged nothing. **Nothing counts a ring wrap**, so the only
detector was a listener. That is worth fixing on its own.

The real fix is one of:

* give the loopback capture an async resampler so `enable_rate_adjust` has a ratio to trim, and
  confirm the multi-engine timer contention that motivated the current rule does not return;
* or have `antinode-tee` do the drift tracking itself -- it already sits between the two clocks and
  already resamples on the write, so a slow ratio correction from the bus's fill level is a small
  change in a place that has the information;
* or accept the buffer as the mechanism, and say so where the chunk size is chosen, so the next
  person who sees "85 ms for 0.4% of a core" does not take the same trade again.

Until then, do not treat CHUNKSIZE as a latency knob, and do not trust a quiet log to mean the
audio is clean.

## Room modes: measured at last, and the magnitude correction is fighting the null

**Measured 2026-08-02**, mic at the listening position, 2.1 sum, sweeps through the engines so
crossover/trims/delays are identical in every run. Modes estimated from the UNTREATED room, then
T20 measured at those frequencies in each condition. Per-mode T20 in ms:

    mode Hz     bypass    correction only    correction + mode-null
      35.9         703               1694                      1177
      69.6         479                785                       666
      79.1         302                490                       342
     133.3         758                613                       849
     146.8         978                736                       671

**The mode-null stage does work.** Compare the last two columns -- its own contribution, with
everything else held fixed: -30%, -15%, -30%, +38%, -9%. Four modes of five improved, median -15%,
and it drops modal LEVEL by 5-11 dB (35.9 Hz: -107.0 -> -118.4 dB). This is the first evidence
either way; every previous claim about mode nulling was the design predicting its own result.

**But the correction as a whole leaves LF decay worse than no correction at all.** At 35.9, 69.6
and 79.1 Hz the corrected system rings LONGER than the bypassed one. The middle column is where it
comes from -- the magnitude correction alone takes 35.9 Hz from 703 ms to 1694 ms. The null then
claws about a third of that back and still ends above bypass.

Two contributors, and only one of them is understood:

* **Boost at a modal frequency.** Channel 1's correction applies **+6.3 dB at 69.6 Hz** -- boosting
  a mode is the one thing that must not happen. `no_boost_mask` exists for exactly this and IS
  wired (gui_imgui sets it, design.py honours it), so the likely cause is that the design damped a
  different set of frequencies than the room actually has at this seat: the profile stores no mode
  list, so this cannot be checked after the fact. **Store the design-time modes in the profile.**
* **The filter's own time spread.** At 35.9 Hz the correction is within 1 dB of flat on both mains,
  so boost does not explain +141% decay. A 16k-tap FIR is ~341 ms, which at 36 Hz is only ~12
  cycles; narrow LF work with a filter that long has real post-ring. Not yet separated from the
  room's own behaviour, and it is the more interesting of the two.

**Verify cannot see any of this.** It scores deviation from a target curve -- a MAGNITUDE metric --
and a mode flattened in magnitude can still ring for a second. Decay is a different axis and the
app has never measured it. `modal.modal_decay_report` already exists and takes raw IRs; wiring it
into the verify pass, before/after, is the missing piece.

**Found while doing this, not yet fixed:** after two measurements in one session the mains engine
came back running a config from the FIRST one -- its mode-null chain gone, while the sub kept its
own. `PlaybackService.measure_focus` only records the pre-measurement config when
`self._saved.get(dev) is None`, so a stale entry from an earlier measurement survives and
`measure_restore` puts THAT back. Harmless-looking (the next play fixes it) and exactly the kind of
thing that silently changes what a later measurement is measuring.

**Method, so this is repeatable:** measure the 2.1 sum with `through_engines=True` and
`include_correction` toggled, `excitation_dbfs=-12` (the default 0.5 amplitude put the 30-120 Hz
band ~20 dB down -- a T20 fitted to that fits noise), several IRs into `estimate_common_poles`
(it needs >= 2 tails or it silently returns none), and check the EDC floor sits below -25 dB before
believing any T20. Here SNR was 41-60 dB, so the numbers above are not noise-limited.

## aptX for Bluetooth: the TV will not stream it, and that is not ours to fix

**Status (2026-08-02):** off by default, and this is closed unless someone has a device that
behaves differently. `ANTINODE_BT_CODECS="sbc aptx" ./linux/bluetooth-setup.sh` turns it on with
no rebuild, for anyone who wants to try their own hardware.

**Never a licensing problem.** `libfreeaptx` (0.2.2, LGPL, a clean-room reimplementation) is in
Debian **main**, `bluez-alsa-utils` 4.3.1 is built against it, and `bluealsa --help` lists aptX
under `a2dp-sink`. Nothing non-free, nothing to compile, nothing to backport.

**What actually happens**, traced with `btmon` on an LG webOS TV:

    TV advertises aptX caps  4f000000010013    48 kHz, stereo | joint stereo
    bluealsa selects         4f000000010012    48 kHz, stereo  -- a valid subset
    AVDTP Set Configuration  ... Accept
    AVDTP Open               ... Accept
    (ten seconds of nothing -- no AVDTP Start, ever)
    AVDTP Close

The TV accepts an aptX configuration and then will not stream it. bluealsa's decode thread starts
and its FIRST read of the BT socket returns 0, so it exits before decoding a byte:

    a2dp-aptx.c:292: PCM IO loop: EXIT: a2dp_aptx_dec_thread: A2DP Sink (apt-X)

**Two earlier conclusions here were wrong**, and both are worth keeping visible:

* *"libfreeaptx's decoder is broken, try Qualcomm's libopenaptx."* No decoding ever happens -- the
  socket yields nothing -- so the decoder library is not implicated and swapping it would change
  nothing. `PCM IO loop: EXIT` is also what a normal teardown prints.
* *"bluealsa cannot set RT priority, maybe that is it."* `Couldn't set IO thread RT priority` shows
  up on the SBC path too, and SBC streams fine. Eliminated by control rather than by argument.

**The control that settles it:** SBC over the same device, the same socket and the same session
streams (loopback cable 7 goes `RUNNING`). Only the codec differs.

**Why it must stay off by default rather than merely be discouraged:** the TV *prefers* aptX when
it is offered. Offering it means the device connects, negotiates, plays nothing, and drops -- which
presents as a broken speaker, and is strictly worse than the SBC that works.

If someone wants to pursue it: the question is why the TV declines to send AVDTP Start for a
configuration it just accepted, which is a question about that TV, not about Antinode.


## Open, specified 2026-08-15 (5.1-in / 4.1-out appliance)

Three asked for directly, with the diagnosis behind each, because the diagnosis is the
expensive part and it is not derivable from the code.

**1. Pink-noise level check in the calibration flow. — CORE BUILT 2026-08-15**, as
`pinknoise.py` (two-stage: read, cut-only trims, re-read to prove they landed) plus
`/agent/play_noise` as the player half. **Still to wire:** the Measure tab must run it before the
sweeps and apply the trims between the two stages, and the sub's ABSOLUTE level against the mains
still needs an SPL meter reading — matching the channels to each other is not the same as setting
them to a reference. Original note follows.

**1 (original). Pink-noise level check in the calibration flow.** The one number the sweep cannot give:
the sub's absolute level against the mains. `_level_trims` matches full-range channels to each
other and deliberately excludes a band-limited one (its mid-band median is its STOPBAND -- that
mistake once trimmed both mains 49 dB), so the sub's level relative to the mains is still
unset. The reference is defined with band-limited pink noise on an SPL meter -- 85 dB C-weighted
per screen channel at -20 dBFS, sub +10 dB in band -- and deriving it from IR energy across two
different bandwidths is a different measurement, not a harder one. **Build:** per-channel pink
noise at a stated dBFS, one channel at a time through the same `_focus`/mute isolation the sweep
uses, with the user reading a meter and entering dB SPL. Store the result as the sub's trim.
Measured evidence it is needed: the design cut the sub 14.7 dB in-band and nothing checked it.

**2. `/api/play` must be "start play", nothing more. — DONE 2026-08-15.**
`_remember_playback` now stores the IDENTITY (mode + profile name) whenever this host has that
profile, so a resume reloads the appliance's own copy instead of replaying another machine's
snapshot; the self-contained blob remains only for a design that exists solely in a desktop's
memory. A start whose filters do not cover every CORRECTED output is refused by name. Verified on
the appliance: a three-filter push onto the five-output routing is rejected naming outputs 4 and
5, the running playback is untouched, and a service restart resumes 4.1 with all five corrections,
trims and delays intact. Original note follows.

**2 (original). `/api/play` must be "start play", nothing more.** Today it accepts a whole Playback dict
pushed from the desktop -- profile, FIRs, channel count -- and persists it to
`last_playback.json` (remote.py ~1637), silently, with no log line. `_overlay_current_routing`
then replaces the DEVICES and channel counts with the appliance's own while leaving the pushed
profile and FIRs alone. The two halves disagree and nothing notices: observed
`profile: "2.1 BASS"` + `n_channels: 5` + three FIRs, i.e. a five-output routing convolving a
2.1 correction, with RL/RR silently uncorrected. It is also why setting the profile ON the Pi
does not stick -- the Mac overwrites it on its next push. **Build:** `/api/play` takes a profile
NAME (and mode) and loads the appliance's own copy; the appliance owns profile, routing and
FIRs. Pushing a profile's CONTENT is a separate, explicit sync. Refuse -- with a plain message
-- any request whose FIR count disagrees with the routing's channel count, rather than combining
half of each.

**3. The volume knob must reach the UI live.** `knob.py` drives the master fader and persists it
(verified: the fader moved -12.0 -> -1.5 dB by hand), but nothing pushes that to a client, so
the desktop and the phone page show a stale number until something else refreshes. `/api/state`
already carries `volume`, so the poll path is right; what is missing is the telemetry stream
carrying a level change, or the UI reading `volume` from the state it already polls. Note the
knob deliberately does NOT log successful steps -- one line per detent -- so "no log output" is
not evidence it is idle.

**Also unfixed, and older:** the loopback cable's width only changes when EVERY holder releases
it (snd-aloop pins a cable while either end is open), so widening the bus needed
`antinode-remote`, `antinode-tee` and `shairport-sync` stopped together, by hand. Nothing
orchestrates that, so the next width change will silently not apply.

## The scratches: SD-card stalls, and what actually helped (2026-08-22)

**The environmental cause is the boot medium.** Measured on the appliance: 1982 write operations
accounting for **73.6 seconds of device time** -- 37 ms of device time per average operation, which
is what an SD card's wear-levelling pause looks like. An SSD is the real fix and is the plan.

**Proved by provocation, not by waiting.** Six fsync'd 24 MB writes to the card, with the tee's
drop counters read per fan-out and per non-overlapping journal cursor. Frames lost on the LIVE
consumer's fan-out (`hw:Loopback,0,1`, CamillaDSP), one hammer each:

| build | frames lost |
|---|---|
| original | **1258** (26 ms of audio destroyed) |
| + housekeeping thread (fs/logging off the audio loop) | 110-123 |
| + capture-slack wait budget | **0, 32, 26, 44** |

**What each change was, and why.** The copy loop did two things that could block for as long as the
storage felt like: a `stat()` on the `--watch` file (on the SD card) and `fprintf` to journald. Both
moved to a housekeeping thread, so the worst the storage can do is delay a REPORT. Then the
wait-or-drop budget: a consumer refusing a block is usually not absent but LATE, and after a stall
the tee has a backlog it pushes downstream faster than CamillaDSP drains in real time, so the
fan-out ring fills. Dropping is the wrong answer -- the data is early, not stale -- so the tee now
spends the CAPTURE ring's slack waiting, and stops only at half full, since overrunning the capture
loses samples for every consumer rather than one.

**Four of my own hypotheses died here, and each cost time. Written down so they are not re-run:**

* *journald reads cause it.* Refuted: 13 drops in a quiet 60 s window and 13 in one where the
  full-boot journal was re-read 25 times.
* *the `stat()` in the loop causes the xruns.* Refuted: hammering the card produced 1336 frames of
  drops and **zero** xruns.
* *"~1 xrun per second" is the stat's cadence.* No -- that was the throttled REPORT cadence. The
  real rate is 4-10 per second, which the aggregated line now states outright.
* *pinning the audio path off the IRQ core (CPU0) fixes it.* Refuted, and it measured BACKWARDS:
  everything on CPU0 lost 0 frames, spread over CPU1-3 lost 110-123. Sharing a core serialises the
  tee with the engine so it cannot race ahead and overfill a fan-out. Isolation is still configured,
  for worst-case latency rather than average throughput -- but it is not what fixed this.

⚠️ **A measurement trap that produced three wrong numbers:** `journalctl --since "45 sec ago"` after
a hammer that itself takes ~25 s re-counts the same lines on consecutive trials. Three trials
returned *exactly* 332 frames, which is what exposed it. Always cursor from a timestamp captured at
trial start.

**Also done:** journald pinned to `Storage=volatile` (`linux/journald-antinode.conf`) so logs can
never reach the card -- `Storage=auto` had it landing in RAM by luck, since `/var/log/journal`
exists but is empty. The tee's reporting is throttled to one aggregated line per 10 s; it had been
86% of every log line on this system. And `CPUAffinity=2 3` on both units plus
`isolcpus=2,3 irqaffinity=0,1` in cmdline.txt (backup at `cmdline.txt.antinode-bak`), so cores 2-3
are the audio path's and 0-1 are the OS's.

**Still outstanding:** two of the three fan-outs have no consumer at all -- `0,2` is a second card's
engine this system does not have, `0,3` only matters while the graphs are open -- and the tee writes
and reports them forever, which inflates every drop number including the ones above.

## The TOSLINK clock bridge, and four bugs that all looked like "locked"

**2026-09-05.** The optical input's last stage was `aplay`, which copies 1:1. The TV's S/PDIF
crystal and the Pi's are independent, so that path accumulates the difference until the ring wraps
-- about every 17 minutes at 100 ppm on a 100 ms buffer, with lip-sync wandering by the buffer depth
in between. Nothing downstream can recover it: CamillaDSP's servo compares the aloop cable against
the DAC, and `PCM Rate Shift` retimes the cable, which is already the Pi's side of the boundary.
`linux/spdif-out.c` replaces `aplay` with an ASRC and a control loop.

Verified against a known answer, not by inspection: the input cable is deliberately clocked off
nominal and the loop must land on the arithmetic ratio. With the input cable at `PCM Rate Shift`
100200 it measured TV 48128.0 Hz against cable 48000.0 Hz and settled at **-2659.6 ppm** where
48000/48128 is **-2660.0 ppm**. `/tmp/loop-test.sh` in the transcript; the rig is worth rebuilding
rather than trusting a graph.

Four things went wrong, and **every one of them presented as a working loop.**

**1. The gains were computed by feel, and were unstable.** KP=4e-7, KI=2e-8 linearises to
`e'' = -R*KP*e' - (R*KI/T)*e`, which is zeta = 0.045: 87% overshoot, a 30-second oscillation, seven
minutes to settle. That is not a stability curiosity, it is audible slow wow -- the exact fault an
ASRC exists to prevent. Caught on paper before it ever ran, by doing the arithmetic instead of
picking numbers that looked gentle. Shipped pair is KP=2e-6, KI=1e-9: zeta = 1.01, no overshoot.

**2. A zero return from a libsamplerate callback is terminal, and hangs.** Not "returns short" --
measured against libsamplerate 0.2.2 with a six-block probe: after the callback returns 0 once, the
call it is in completes normally (1024 frames, error 0), and then the NEXT `src_callback_read`
**never returns**, and never calls the callback again. It spins inside the sinc converter. The
first version treated a momentarily empty ring as a transient and had a recovery path for it; that
path was unreachable. Symptom: `spdif-out` pegging a core at 98.8% while its reader thread stopped
draining stdin, which overran `arecord`'s capture ring two stages upstream. **So the pull callback
blocks, and returns 0 only at genuine EOF after which nothing calls the SRC again.**

**3. The feed-forward measurement was circular and reported +0.0 ppm for forty seconds.** The plan
was right -- measure the frequency, let the loop trim only the phase, which is what stops a slow
integrator from having to *acquire* an offset large enough to saturate the ring. The implementation
divided frames-written by frames-arrived. Frames written are, by construction, the input times the
ratio, so that quotient returns the ratio already in force and measures nothing. The cable's rate
has to come from ALSA's HARDWARE pointer: `frames_out - (buffer - avail)`. **A number that never
moves is the shape this class of bug takes** -- and the servo, left to acquire alone, meanwhile ran
to its +5000 ppm clamp with the ring slamming between 0 and 8191 every 90 seconds.

**4. The test rig clocked one end of the cable.** snd-aloop carries a `PCM Rate Shift` control per
END (`device=0` and `device=1` for the same subdevice), not per cable. Setting only one produced a
rig whose capture end outran its playback end, and the measured "TV rate" fell steadily from
47937 Hz to 46079 Hz. **No crystal does that**, which is how the broken rig announced itself -- the
instrument was measuring starvation and reporting it as a clock.

Two smaller findings, both from the same trace:

* **The ALSA ring must be primed too.** `snd_pcm_writei` blocks only when the ring is FULL, so a
  stream that starts with it empty runs permanently at zero underrun margin and the output cable
  XRUNs within seconds. Priming half the ring with silence costs 50 ms of startup latency, which is
  latency rather than corruption -- it happens before any audio is written.
* **A new frequency estimate supersedes the integrator.** At the moment of the first seed the
  integrator was holding +2516 ppm against a measured -2660 ppm; keeping it would have doubled the
  correction. Its entire job up to that point was to discover that number the slow way.

**Still to do:** it has not been listened to with real programme. CLAUDE.md is explicit that nothing
altering the signal path is confirmed until it has been heard, and a clock loop is precisely the
kind of change whose failure mode -- slow pitch modulation -- meters do not show.

## OPEN: the LG TV encodes volume into its optical output

**Raised 2026-09-05 by the appliance's owner.** LG sets have a mode in which the TV's own volume
control acts on what leaves the optical port, rather than the port carrying a fixed-level feed. The
TOSLINK input needs specific support for it.

Why it matters here: Antinode's whole correction chain assumes a **fixed-level** source. Room
correction is calibrated against an absolute reference (`analyze.reference_level` owns the display's
0 dB), and the master volume is the appliance's own, persisted and knobbed. A source whose level
moves underneath that means the measured correction no longer matches the signal, the loudness
compensation is applied at the wrong reference, and two volume controls are in series with each
other -- the TV remote and the appliance's knob -- which is exactly the "one owner per fact"
invariant broken at the input.

Not yet investigated. What needs finding out, roughly in order:

1. **Which mode the set is actually in.** LG's menu has *Sound Out -> Optical* with a digital output
   format (PCM / Auto / Pass-through) and, separately, whether the TV's volume is applied. Read the
   set, do not guess from the model number.
2. **Whether it is detectable from the stream.** IEC 60958 channel status has bits for this class of
   thing, and `src/corrector/spdif.py` already parses the burst headers -- check whether the channel
   status carries a volume or "variable output" indication, and whether the AC-3 bitstream's
   `dialnorm` moves with the TV's volume (it should not, but LG may be re-encoding).
3. **Whether it can simply be turned off.** If the set can be put in fixed/pass-through output, that
   is the correct answer and the rest is unnecessary -- say so in `docs/toslink-hardware.md` as a
   setup step rather than writing code for it.
4. **Only if it cannot:** decide who owns the level. Almost certainly the appliance, with the TV
   pinned to a known output level, because a correction engine cannot chase a source gain it cannot
   measure.

Related: `docs/toslink-hardware.md` for the input, and the "Where state lives" rule in AGENTS.md for
why two owners of a volume is the shape of this bug.

### Where the clock bridge landed, and the one number still open

The shipped design, after the feed-forward was deleted (see above) and Fable reviewed it:

* **A lock state machine, not one loop doing both jobs.** In lock a ±200 ppm crystal pair produces
  a ~24-frame excursion, which is a non-problem. What happens every evening is the other thing:
  ffmpeg re-probing a format change, a pause burst, the TV switching source. Those present a phase
  step of most of the ring, and no gain walks that back in under half a minute. So ACQUIRE re-centres
  the buffer outright while the stream is silent anyway, and LOCKED runs the PI. Dropping frames is
  forbidden as CORRECTION; discarding a stale backlog during a dropout is not correction.
* **Unlock keys on evidence, never on a threshold inside the normal swing.** A low-side threshold at
  0.75×target sat inside the ±768-frame arrival sawtooth and fired ~150 times per ten seconds,
  zeroing the integrator each time; the loop sat at +7 ppm against an offset needing −200 and could
  never accumulate an estimate at all.
* **The callback returns silence on an empty ring, and never blocks.** Blocking was the obvious
  repair for the libsamplerate hang and was also wrong: it stalls the ALSA writer, so every input
  hiccup became a cable underrun -- 61 to 77 xruns per ten seconds. Note the subtlety that cost a
  round: pad only a genuinely EMPTY ring, never a short read. Topping every partial chunk up to 256
  frames threw away frames the ring actually had, 1216 blocks in ten seconds.
* **The phase detector is boxcar-averaged over the block, then one-poled at τ = 1 s.** The pole must
  stay well above the loop's own ω_n = 0.15 rad/s: at τ = 2 s the separation is 3.3× and the ratio
  wandered ±400 ppm.
* **The controller integrates in SECONDS.** Written the obvious way -- `integ += e` per block --
  ω_n scales with 1/sqrt(block period), so `--period` silently changes the damping.
* **Sized for lip-sync, not comfort.** 43 ms ring + 15 ms ALSA = 58 ms in this stage. See AGENTS.md's
  latency invariant; `tests/test_pi_scripts.py::test_the_toslink_bridge_is_sized_for_lip_sync`
  fails if it grows past 60 ms.

Measured on the real TV, real chain: **locked, 0 unlocks, 0 re-centres, 0 xruns**, fill holding
around target.

**Open: the ring target.** Against a stand-in `arecord` consumer the bridge still shows 1-2 dropouts
per ten seconds with fill touching 0, which argues for a bigger target -- the measured arrival tail
is p50 41.9 ms, p99 51.9 ms, p100 53.1 ms, so covering p99.9 needs about 2539 frames (53 ms) and
would put this stage at 68 ms, past the lip-sync guard.

**That number should not be settled against a stand-in.** `arecord` is a non-real-time reader with a
6000-frame default period; production is `antinode-tee` under SCHED_FIFO. The dropouts may belong to
the harness -- see CLAUDE.md's trap on instruments causing the fault they report. Settle it once the
arbiter routes this cable to the tee, using `spdif-out`'s own fill min/max rather than any external
probe, and remember `--target-ms` tunes it without a rebuild.

**Also still open: it has not been listened to.** CLAUDE.md is explicit that nothing altering the
signal path is confirmed until it has been heard, and a clock loop's failure mode -- slow pitch
modulation -- is precisely what meters do not show.

### The TOSLINK dropouts are NOT the SD card, and the card no longer reaches the audio path at all

**2026-09-05, provoked rather than waited for.** The bridge showed intermittent bursts of starvation
— typically 8 blocks, about 21 ms — with no obvious cause. 21 ms is close enough to this card's
37 ms average write to make storage the obvious suspect, and the appliance's whole glitch history
points that way.

It is wrong, and provocation settled it in one run:

```
t+0..45   baseline      0 writes/s,       0 ms/s device time
t+46..50  PROVOKED  10-26 writes/s,  ~2600 ms/s device time   (6 x 24 MB, fsync'd)
t+52..    after          0 writes/s,       0 ms/s

dropouts per 10 s window, in order:   6   0  16   0   0   0   0   0
                                      ^       ^        ^
                                  startup   quiet   the provoked window
```

**The 16-dropout burst arrived during total disk quiet, and the 300x storage stall produced none.**
Two conclusions, and the second is the more valuable:

1. Whatever causes the bursts is not storage, so no amount of buffer sizing or servo tuning aimed at
   storage jitter will touch it. The next candidate is the optical link itself: the same run logged
   exactly one resync — the decoder losing biphase lock — and exactly one burst. `spdif-decode` now
   reports resyncs on the same ten-second tick as everything else so the two columns can be read
   against each other instead of inferred.
2. **The appliance's audio path is now genuinely insulated from its own SD card.** That is a
   measured result for fixes that were previously argued: `antinode-tee`'s stat() and logging moved
   to housekeeping, journald pinned `Storage=volatile`, the knob's writes debounced. A provocation
   that once reproduced audible scratches on demand now does nothing observable — and the owner,
   listening throughout the experiment, reported the output "remarkably stable".

Worth keeping the provocation script's shape in mind for the next suspicion of this class: six
fsync'd 24 MB writes, a baseline and an after window, and `/proc/diskstats` sampled alongside so the
provocation is data rather than an assertion.

### ...and it is not the optical link either. Three suspects down, scheduling left

**Same afternoon, same method.** With both stages reporting on a common ten-second tick, the two
columns can simply be read against each other. 200 s of real TV:

```
window   decode: parity, resyncs      spdif-out: dropouts, unlocks
   1     0 parity, 1 resync            6 dropouts, 43 unlocks     <- startup
   2-8   0 parity, 0 resyncs           0 dropouts,  0 unlocks
   9     0 parity, 0 resyncs           8 dropouts,  1 unlock
  10     0 parity, 0 resyncs           8 dropouts,  1 unlock
  11-15  0 parity, 0 resyncs           0 dropouts,  0 unlocks
  16     0 parity, 0 resyncs           9 dropouts,  1 unlock
  18     0 parity, 0 resyncs           8 dropouts,  1 unlock
capture overruns over the whole run: 0
```

**The optical link is flawless — zero parity errors in 200 seconds — and the bursts happen anyway.**
So the front end is exonerated along with the SD card: the data reaches the decoder intact, the
decoder never loses lock, the capture never overruns, and yet ~21 ms of input fails to arrive at the
last stage four times in three minutes.

What is left between the decoder and `spdif-out` is ffmpeg and the scheduler. And there is a
specific reason to suspect the measurement rather than the code: **every one of these runs drove the
chain at DEFAULT priority, while `antinode-spdif.service` specifies `Nice=-5`.** Cores 2 and 3 are
`isolcpus`'d for the tee and the engine, so this chain shares 0 and 1 with everything else on the
box — including CPU0, which services every mmc and xhci interrupt on this board. A 21 ms
descheduling of a non-real-time ffmpeg on a shared core is entirely ordinary.

Which makes the harness the next thing to fix, not the loop: numbers taken from a configuration the
appliance never runs cannot size its buffers. See CLAUDE.md on instruments, and note this is the
same lesson in a third costume — first the probe's read pattern, then the stand-in consumer, now the
scheduling class.

## OPEN: a Pico as the optical front end, presenting the input as a USB capture device

**Raised 2026-09-06 by the appliance's owner**, alongside the standing priority that **optical is the
primary way audio reaches this appliance** — the TV is the main source, so the TOSLINK path outranks
AirPlay, UPnP and Bluetooth when effort has to be spent somewhere.

The idea: put the optical receiver on a Pico, decode S/PDIF there, and have it appear to the Pi as a
USB audio capture device, instead of the Pi oversampling GPIO12 in its own PIO.

**It is feasible.** RP2040/RP2350 PIO can receive S/PDIF, and TinyUSB (in the Pico SDK) does USB
Audio Class 2 device mode. Neither half is novel.

**What it would genuinely fix**, and this is the strong part of the case:

* **It removes the whole real-time capture burden from the Pi** — 50 MS/s oversampling, 6.25 MB/s of
  DMA, and biphase decode. That is exactly the chain whose scheduling is the leading remaining
  suspect for the dropout bursts, and it currently shares cores 0 and 1 with everything else on the
  box because 2 and 3 are `isolcpus`'d.
* **It drops the kernel dependency.** Cyclic DMA needed a kernel from 2026-09-03, and `piolib` had to
  be built from source with a hand-patched wrapper. None of that is load-bearing any more if the
  front end is a USB device.
* **The input becomes an ordinary ALSA capture device**, which the arbiter and feeder already know
  how to treat.
* Electrical separation: the receiver's switching noise stays off the Pi's board.

**What it does NOT fix, and it is worth being clear about: the clock boundary.** The TV's crystal is
still not the Pi's. USB Audio's capture direction delivers whatever the device produces, at the
device's rate, so the mismatch still has to be absorbed somewhere — the ASRC and PI loop in
`spdif-out` stay exactly as relevant, only their input changes from a pipe to a capture device. The
Pico must NOT resample to its own clock to hide this, for the reason below.

**Two sharp constraints to settle before building anything:**

1. **Bit-exactness, or surround dies.** IEC 61937 is a bitstream stuffed into 16-bit PCM frames, so
   the path has to be bit-transparent end to end: no volume, no resampling, no dither, no format
   conversion, `hw:` and not `plughw:` on the Pi side. USB Audio can do this, but anything in the
   chain that "helpfully" converts destroys every AC-3 frame it touches. And isochronous transfers
   have no retry — a dropped packet kills the 32 ms frame it lands in, the same arithmetic as a lost
   subframe today.
2. **Sample-rate changes.** Over S/PDIF a rate change is just a different bit rate and the decoder
   measures it. Over UAC2 the rate is negotiated by the HOST, and a change needs the stream closed
   and reopened — there is no clean "my source changed rate" signal. The crude fix is for the Pico
   to force re-enumeration, giving a gap much like today's re-probe loop. **Measure first whether
   this TV ever leaves 48 kHz** (it has measured 47993.7 Hz consistently); if it does not, this
   constraint may be theoretical. Note that it switches FORMAT freely, which is a different thing
   and is already handled.

**Worth pricing the buy option first.** USB sound cards with optical input exist. Most consumer ones
either refuse a bitstream or decode it rather than passing it through, which makes them useless
here — but the test is cheap and decisive: capture from the card with `arecord -D hw:...` and run
`spdif-decode --probe` over the result. Sync words present means bit-transparent; absent means the
card ate them. One afternoon with a card in hand beats a firmware project.

**Wiring is drawn**, 2026-09-09, in [toslink-hardware.md](toslink-hardware.md) under *The Pico
variant* — one jack, two capacitors, three wires to a socketed Pico, and nothing on the Pi's header.
Steps 1-4 of its bring-up are settled by that wiring; step 5, joining `pico_spdif_rx`'s subframes to
a TinyUSB UAC2 endpoint, is the actual experiment and does not exist yet.

## Switching the TOSLINK input from GPIO12/PIO to the USB receiver

**Asked 2026-09-09, after stage 1 of the Pico firmware locked. Nothing done; the appliance has been
unreachable since 2026-09-05.**

**The seam is already in the right place, which is most of the good news.** `spdif-decode` emits
S16_LE stereo, and that is exactly what a UAC2 capture device gives. So the swap is the FIRST TWO
STAGES ONLY:

```
  today:  GPIO12 board -> spdif-capture -> spdif-decode -> ffmpeg -> spdif-out -> Loopback2,0,1
  after:  ORJ-8 -> Pico ---- USB ------> arecord      -> ffmpeg -> spdif-out -> Loopback2,0,1
                                          hw:, never plughw:
```

Everything from `ffmpeg` rightwards is untouched, the cable is the same, so **the arbiter, the
feeder, the routing matrix and the correction should not need to know.** `src/corrector/spdif.py`
was deliberately written front-end-agnostic ("the input here is BYTES") and
`spdifgate.arecord_source` already exists and already refuses a `plughw:` device. That was the right
call and it pays here.

### What drops out entirely

* `spdif-capture` and the biphase half of `spdif-decode`.
* **50 MS/s oversampling and 6.25 MB/s of DMA** -- named above as the leading remaining suspect for
  the dropout bursts, and it shares cores 0 and 1 with everything else because 2 and 3 are
  `isolcpus`'d.
* **The kernel dependency.** Cyclic DMA needs a kernel from 2026-09-03 or later, and `piolib` had to
  be built from source with a hand-patched wrapper. Both gone.
* GPIO12, the `gpio` supplementary group in the unit, and the `ANTINODE_CPU_CAPTURE` /
  `ANTINODE_CPU_DECODE` pins in `cpu-plan.conf`.

### What has to be built

1. **Stage 2: the UAC2 endpoint.** Does not exist. `pico_spdif_rx` gives subframes, TinyUSB does
   UAC2 device mode, nobody has joined them. Asynchronous IN endpoint, device-clocked, variable
   packet size -- a synchronous one would have to resample to USB SOF, and resampling a bitstream
   destroys it.
2. **Run the gate.** `spdifgate.py` is written and has never been run. `hw:<pico>`, ten minutes,
   expect 31.25 sync words/s and zero CRC failures. **This is the decision, not a formality:**
   isochronous transfers have no retry, and a single dropped packet kills the 32 ms AC-3 frame it
   lands in.
3. **A home for the format-safety rule.** This is the subtle one. Today `spdif-decode` owns
   "bitstream or PCM" via `--probe`/`--expect`, AND owns the hazard bound: *a raw AC-3 burst
   interpreted as PCM is full-scale white noise, the loudest sound this appliance can make, into a
   corrected room at a volume set for dialogue.* It mutes on the first burst header and exits on the
   second, so the exposure is one sample rather than however long a supervising loop takes to
   notice. Delete `spdif-decode` from the chain and that protection goes with it. It needs a stage
   that takes S16 on stdin and keeps the same one-sample bound -- `BurstScanner` in
   `src/corrector/spdif.py` is already the parser, so this is the muting half, not the detection.
   **Do not let the Pico report the format instead**: it reads `Pc` today for evidence, but making
   the audio path depend on a side channel from the front end creates the second owner the narrow
   interface exists to prevent.
4. **A stable device name.** `hw:Pico` is not stable across reboots or ports. A udev rule keyed on
   the USB serial (`E6635C08CB5A932C` on this unit) or on the ALSA card id, installed by
   `toslink-setup.sh`.
5. **`antinode-spdif.sh`, the unit, `toslink-setup.sh` and `tests/test_pi_scripts.py` in ONE
   commit** -- the install-path rule. The unit also loses its `gpio` group and its GPIO12 wording.

### What must be re-measured rather than assumed

* **The PI loop's tuning, and this is the biggest hidden risk.** CLAUDE.md records that ffmpeg
  delivers AC-3 in 1536-frame blocks, so the error signal carries a +/-768-frame sawtooth at 31 Hz,
  and the phase-detector filter is what stopped that becoming ~1500 ppm of audible pitch modulation.
  **A USB capture device delivers in different-sized chunks, so the shape of that error signal
  changes.** The filter may need retuning, and the failure mode is audible rather than an exception.
* **Latency.** Today the path carries ~230 ms end to end, dominated by buffering it cannot give up.
  The USB path could be better (no 50 MS/s capture ring, no 10.5 ms period) or worse (isochronous
  plus ALSA buffering). Lip-sync is the budget and `chain-latency.sh` is the instrument.
* **The format-change gap.** Today a format switch tears the whole pipe down, the loop re-probes,
  and the ~1 s gap hides inside the mute the TV does anyway. With `arecord` holding a USB device
  open, reopening may be slower or may glitch. Measure before assuming it is still free.
* **Sample-rate changes.** UAC2 negotiates rate HOST-side, so a source leaving 48 kHz needs the
  stream closed and reopened. The firmware now counts `rate-changes` for exactly this. If it stays
  at zero across real use, this is theoretical.

### Do not switch. Run both.

The two front ends write the same cable through the same downstream stages, so
`ANTINODE_TOSLINK_FRONTEND=pio|usb` in `antinode-spdif.sh` makes them A/B-comparable **on the same
counters** -- which is what this section asked for when it said keeping the interface narrow would
make them directly comparable. Keep the GPIO12 board wired. Deciding by an interleaved comparison
under a real programme is the whole lesson of measurement trap 8, where four affinity
configurations were ranked backwards by measuring an idle appliance.

**If it is built, keep the interface narrow**: the Pico's job ends at "a bit-exact 2-channel 48 kHz
capture device". Everything downstream — the burst probe, the PCM/bitstream routing, the ASRC — is
unchanged and already tested, which also makes the two front ends directly comparable on the same
counters.


## The routing matrix is written in one source's channel numbering, and there are now two

**2026-09-06, found by ear while the first film played through the optical input.** Reported as
"the center channel mixing to FL+FR seems to not be working at all, despite the user interface
claiming it's active" — and the interface was telling the truth. The downmix works; it is
downmixing the wrong channel.

The routing, read from the running appliance:

```
out0 FL   <- in0@+0.0dB, in4@-3.0dB          out2 RL  <- in6
out1 FR   <- in1@+0.0dB, in4@-3.0dB          out3 RR  <- in7
out4 SUB  <- in5, + the four mains @ -7.0dB
```

The bus, measured over four seconds of the same film:

```
in0  peak  -64.7 dBFS      in4  peak  -80.8 dBFS   <- mixed into the fronts as "centre"
in1  peak  -68.0 dBFS      in5  peak  -84.3 dBFS   <- sent to SUB as "LFE"
in2  peak  -11.7 dBFS  <-- THE CENTRE. Dialogue. 70 dB louder than in4, routed NOWHERE.
in3  peak  -84.3 dBFS      in6  peak -200.0 dBFS   <- RL reads this: digital silence
                           in7  peak -200.0 dBFS   <- RR reads this: digital silence
```

**Cause.** `input_roles` is documented in `hardware.py` as *"{hardware input index: role} … the
authoritative fact and the user owns it, because it describes how the room is WIRED"*. That is a
true statement about a physical multi-channel input, and the appliance's config is built on it: the
analog 8-channel HiFiBerry capture delivers ALSA's 8-channel order, where the centre is at 4 and
the LFE at 5, and the routing matrix says exactly that.

**The optical input is not wired, it is FORMATTED.** It arrives as AC-3 decoded to 5.1, in the order
`layouts.INPUT_FORMATS["5.1"]` already declares canonical — `("FL","FR","C","LFE","RL","RR")` —
which is what ffmpeg emits and what the measurement above shows. So the SOURCE is canonical and the
CONFIG is the thing expressed in one particular card's numbering. `layouts.py` even warns about this
in the comment above that table: *"Getting it wrong is not cosmetic — it decides which channel the
LFE trim and the centre downmix act on."*

**The owner's read of it, and it is the right one:** routing for 5.1 should be expressed in LOGICAL
channels; the current config uses hardware channels, and those changed between the analog inputs and
TOSLINK.

**The design question, which is what makes this more than a config edit.** The bus has ONE channel
order — that is the invariant the whole fan-out rests on — but two sources now write different
orders into it. Three places could own the reconciliation, and they are not equally good:

1. **The sends become role-based** (`C -> fronts` rather than `in4 -> fronts`), resolved to indices
   at compile time from the active source's channel map. Cleanest, and it is what the owner
   described. Largest change: the config model, the compiler, the routing UI and the persisted
   profiles all speak in indices today.
2. **The feeder normalises every source into the canonical bus order**, so `in2` is always the
   centre no matter what is playing. This makes "what a bus channel means" a fact with one owner,
   which is very much this repo's shape — and it makes the ANALOG input the special case that needs
   `input_roles` to remap, which is correct, because that one really is a wiring fact.
3. **The TOSLINK path emits in the analog card's order.** Smallest, and wrong: it makes a digital
   source impersonate one particular room's wiring, and it breaks the moment anything is rewired.

(2) and (1) compose — normalise at the bus, and the sends can stay indices for now. **Not chosen
yet; it needs the owner's call**, because it decides whether `input_roles` remains "the authoritative
fact" for every source or becomes the analog input's own remap.

**Immediate mitigation, if a film is waiting:** re-point the sends at the channels the optical source
actually uses — centre `in2`, LFE `in3`, surrounds `in4`/`in5`. That is a config edit, correct for
as long as TOSLINK is the source and wrong the moment the analog input is selected, which is exactly
the bug being described.
