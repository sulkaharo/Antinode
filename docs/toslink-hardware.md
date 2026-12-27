# The TOSLINK input board

**Status: BUILT AND WORKING, 2026-09-05.** Real 5.1 Dolby Digital from the TV decodes off this
board with 62 of 62 AC-3 bursts CRC-valid. See "What happened when it was built" below.

The ranking that said not to build it still stands on its own terms -- a USB card would have been
cheaper and would have brought its own receiver and supply -- but this is the front end that
exists and it passes the gate `docs/backlog.md` defined.

This file is the version of record for the hardware. The published build sheet
(<https://claude.ai/code/artifact/a38a14bb-f8a4-4957-8aac-dff8329cc3f7>) is the same content laid
out for the bench, with drawings; it is a rendering, not a second source. **Why** this exists, and
whether it should be built at all, lives in [backlog.md](backlog.md) under *Capturing real 5.1 from
a TV* and *The TOSLINK port* -- deliberately not repeated here, because this repo has already been
bitten by a second document that drifted (`architecture.md`, which AGENTS.md warns is stale, and
which is exactly why a rule written there went unread).

## Read this before soldering

This board is **front end 3 of 3** in the ordering set out in `backlog.md`. The other two are
cheaper:

1. A USB capture device with an optical input. No board, no PIO, no DMA question, and it lands on
   `feeder.py`'s existing supervised "a hardware input copied onto the bus" path.
2. A hardware S/PDIF receiver (DIR9001 / WM8804) emitting I2S, captured by PIO as an I2S slave.
3. **This** -- biphase-mark decode in PIO.

The gate before building: put a USB card in, count `0xF872` / `0x4E1F` sync words for ten minutes,
expect 31.25/s and zero CRC failures. If that passes, this document is history rather than a plan.

## Parts

| Ref | Part | Note |
|---|---|---|
| J1 | Cliff **ORJ-8** / `FCR684208R` | Partco SKU `TORX-ORJ8`. 2.7-5.5 V, 16 Mbps, TTL out |
| IC1 | **74HC14** hex Schmitt inverter, DIP-14 | Run at **3V3**, not 5 V |
| C1 | 100 nF ceramic (`104`) | Supply bypass at J1. Datasheet: within **7 mm** of the lead frame |
| C2 | 30 pF ceramic (`300`/`30`), 33 pF (`330`) fine | Vout-to-GND. **Datasheet-specified** |
| C3 | 100 nF ceramic (`104`) | Supply bypass at IC1 pin 14 |
| — | Perfboard, ~20 x 12 holes on 2.54 mm (about 51 x 31 mm) | Individual pads, not stripboard |
| — | Insulated hookup wire, plus bare tinned wire for two rails | |

### Two errors in the source document, either of which costs a rebuild

`pi5_toslink_spdif_input.md`, the brief this project started from, is wrong twice on parts:

1. **It names `FCR684205R` / ORJ-5 in prose but a Partco SKU of `TORX-ORJ8`.** These are different
   Cliff parts with different datasheets. Only the ORJ-8 drawing (`FCR684208R`, rev 2, 2023-06-29)
   carries a numbered pinout. It is:

   ```
   Pin 1 = Vout      Pin 2 = GND      Pin 3 = Vcc
   ```

   **Pin 1 is the OUTPUT.** Treating it as Vcc puts 3V3 into the receiver's output stage. The
   ORJ-5 datasheet has no numbered view at all -- only an unlabelled Vcc/GND/Vout block -- so
   following the prose means guessing.

   Orientation, from the drawing's front elevation: **hold the part with the optical port facing
   you and the pins pointing down; they read 3 - 2 - 1 left to right, so Vcc is on your left.**
   Mounted with the port hanging off the left edge of the board and seen from above, that puts Vcc
   at the top of the column and Vout at the bottom.

2. **It omits two things the parts require.** Cliff's *Precautions for Using Method* call for a
   **30 pF between GND and Vout** ("avoid loading effect") as well as the 100 nF on the supply --
   the brief says "no pull-up, pull-down, or series resistor is currently specified" and skips it.
   And it says "four gates remain unused" without tying their inputs: floating CMOS inputs
   oscillate and draw supply current, on the same 3V3 rail as the signal gate, centimetres away.
   **Tie pins 5, 9, 11 and 13 to GND.**

### The 74HC14 is insurance, not a requirement

The ORJ-8 is a complete receiver -- photodiode, transimpedance amp and comparator in one moulding
-- specified `tr / tf <= 25 ns` against a 163 ns minimum cell, and at a 3V3 supply its output is
already 3V3 logic. So the buffer is neither a Schmitt necessity nor a level translator; known
RP2040 S/PDIF receivers drive GPIO straight from a module like this. Two inverters are used rather
than one only so the polarity comes back (and biphase-mark is polarity-insensitive anyway, so even
that is belt-and-braces).

Keep `J1 Vout` direct to `GPIO12` as a first-class diagnostic. Running with and without the buffer
separates a signal-integrity problem from a decode problem in one move.

## The circuit

```
  TV ──optical, 660 nm──▶ J1 ORJ-8 ──▶ IC1 pin 1 ▷o pin 2 ──▶ pin 3 ▷o pin 4 ──▶ GPIO12
                          (Vout = pin 1)   inverter 1            inverter 2       (header pin 32)
```

Every component sits between two of five nets. **Nothing is cut and spliced** -- the capacitors are
shunts, added *across* pads that are already connected. Ceramics are not polarised.

| Net | Everything on it |
|---|---|
| **+3V3** | Pi pin 1 · rail (row 2) · J1 pin 3 · IC1 pin 14 · C1 · C3 |
| **GND** | Pi pin 34 · rail (row 11) · J1 pin 2 · IC1 pin 7 · IC1 pins 5, 9, 11, 13 · C1 · C2 · C3 |
| **SIG A** | J1 pin 1 (Vout) · IC1 pin 1 (1A) · C2 |
| **SIG B** | IC1 pin 2 (1Y) · IC1 pin 3 (2A) |
| **SIG OUT** | IC1 pin 4 (2Y) · Pi pin 32 (GPIO12) |
| *(open)* | IC1 pins 6, 8, 10, 12 — unused gate outputs, correctly left floating |

**All three capacitors have one leg on GND.** C1 and C3 put the other leg on +3V3; C2 puts it on
the signal. C1 and C3 are therefore the *same* connection made twice — that is not redundancy, it
is locality: each is a local charge reservoir for its own chip, and the rail between them has
enough inductance at 6 MHz to matter. Which is why the datasheet says "within 7 mm of the lead
frame" rather than "somewhere on the board".

**A decoupling cap never sits between the rail and the supply pin.** IC1 pin 14 is joined to the
3V3 rail by a plain wire (connection 8); C3 branches off that junction down to ground. A capacitor
placed *in series* there would block DC and the part would never power up.

**Never substitute 100 nF for C2.** At the 6.144 MHz cell rate, 30 pF is about 860 ohms — a light
load — and 100 nF is about **0.26 ohms**, which is a short across the signal. Same shape of part,
same "to ground" description, 3000x different behaviour. If C2 is not to hand, fit C1 and C3 and
leave C2's spot empty; that is a correct build, not a compromise, and the retrofit is two pads on
the solder side.

## Perfboard layout

Component side, 2.54 mm grid, twenty columns by twelve rows. The jack's port hangs off the **left**
edge so a cable pulls against the board edge rather than against three solder joints.

```
       1  2  3  4  5  6  7  8  9 10 11 12 13 14 15 16 17 18 19 20
  1    .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .
  2    .  P  P  P  P  P  P  P  P  P  P  P  P  P  P  P  P  P  .  .   →  Pi pin 1
  3    .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .
  4    .  V  o  O  .  .  .  .  .  .  b  b  b  b  b  b  b  .  .  .
  5    .  G  .  .  .  .  .  .  c  A  A  A  A  A  A  A  b  .  .  .
  6    .  S  o  O  .  .  .  .  .  .  .  .  .  .  .  .  b  .  .  .
  7    .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  b  .  .  .
  8    .  .  .  .  .  .  .  .  .  B  B  B  B  B  B  B  b  .  .  .
  9    .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  b  .  .  .
 10    .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  b  .  .  .
 11    .  N  N  N  N  N  N  N  N  N  N  N  N  N  N  N  N  N  .  .   →  Pi pin 34
 12    .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .  .
```

| | |
|---|---|
| `P` | +3V3 rail — **bare** tinned link along row 2, cols 2-18 |
| `N` | GND rail — **bare** tinned link along row 11, cols 2-18 |
| `V` `G` `S` | J1 pin 3 (Vcc), pin 2 (GND), pin 1 (Vout). The body covers cols 1-6, rows 3-7 |
| `o` `O` | Jack locating holes: ream `o` to ⌀1.1 mm, `O` to ⌀1.7 mm |
| `A` | IC1 top row, cols 10-16 = pins **14 13 12 11 10 9 8** |
| `B` | IC1 bottom row, cols 10-16 = pins **1 2 3 4 5 6 7**. Notch to the left |
| `c` | Ground post for C3 (col 9, row 5) |
| `b` | Unused-input bus: along row 4 tapping IC pins 13, 11, 9 (cols 11, 13, 15), turning down col 17 to the GND rail |

**Only the two rails are bare links.** Everything else is insulated hookup wire, point to point,
so crossings do not matter — and in practice you run those wires on the **solder side**, underneath.
The build sheet's Fig. 2 draws them on the component side purely so they are visible against the
parts; the nets are identical either way.

**The jack does drop onto ordinary perfboard.** Its locating holes sit 2.60 mm and 5.10 mm from the
pin line, within a tenth of a millimetre of one and two grid pitches. Ream those four and the part
seats. Confirm against the part in your hand before drilling.

### C1 and C2 mount on the solder side

Both go directly across J1's pads, which keeps them ~2.5 mm from the lead frame (comfortably inside
Cliff's 7 mm rule) and clears the jack body entirely. **J1 pin 2 ends up carrying three joints:**
the GND wire, C1's leg from above, C2's leg from below. Solder the wire first and take it off the
pad at an angle, so copper is left directly above and below for the two cap legs.

Lead length is a real number, not a ritual: leads are roughly **1 nH per mm**, in series with the
cap. C1 with short legs is ~0.26 ohms at 6 MHz; with 10 mm of total lead the added 10 nH more than
doubles that. Trim to what reaches and bend flat. C2, being an 860-ohm element, does not care.

Remember the solder side is **mirrored**: the port that hangs off the left edge above is on the
right when you turn the board over.

## Connection list

Build order. Two bare links first, then the jack, then the IC, then the three wires to the Pi last,
so the board is finished before it is ever attached to a running appliance.

| # | Net | From | To | Note |
|---|---|---|---|---|
| 1 | +3V3 | row 2, col 2 | row 2, col 18 | Bare tinned link |
| 2 | GND | row 11, col 2 | row 11, col 18 | Bare tinned link |
| 3 | +3V3 | J1 pin 3 (Vcc) | 3V3 rail | Short, straight up |
| 4 | GND | J1 pin 2 (GND) | GND rail | Down the left edge |
| 5 | **3V3 ↔ GND** | C1 100 nF | J1 pin 3 — pin 2 | Solder side, across the pads. A shunt, not in series |
| 6 | **SIG A ↔ GND** | C2 30 pF | J1 pin 1 — pin 2 | Solder side. Omit today, retrofit later, if needed |
| 7 | SIG A | J1 pin 1 (Vout) | IC1 pin 1 (1A) | Shortest route available |
| 8 | +3V3 | IC1 pin 14 | 3V3 rail | Straight up col 10 |
| 9 | GND | IC1 pin 7 | GND rail | Straight down col 16 |
| 10 | GND | row 5, col 9 | GND rail | Ground post beside pin 14, for C3 |
| 11 | **3V3 ↔ GND** | C3 100 nF | row 5 col 9 — IC1 pin 14 | Pin 14 *is* the 3V3 net; col 9 is the ground post. Adjacent holes, a 2.5 mm loop |
| 12 | SIG B | IC1 pin 2 (1Y) | IC1 pin 3 (2A) | Adjacent pins |
| 13 | GND | IC1 pin 5 (3A) | GND rail | Unused input |
| 14 | GND | IC1 pins 13, 11, 9 | row 4 bus → col 17 → GND rail | Unused inputs 6A, 5A, 4A |
| 15 | +3V3 | 3V3 rail, col 18 | Pi header **pin 1** | Pin 17 is the alternate |
| 16 | GND | GND rail, col 18 | Pi header **pin 34** | Twist with #17 |
| 17 | SIG OUT | IC1 pin 4 (2Y) | Pi header **pin 32** | GPIO12. Twist with #16, keep the pair under 100 mm |

## The Pi 5 header

Measured on the appliance 2026-09-05, not assumed.

| Pin | Function | State |
|---|---|---|
| 1 | 3V3 | Supply. Pin 17 is the same rail |
| 32 | **GPIO12** | `pinctrl get 12` → `GPIO12 = none`, pull-down. **Unclaimed** — the RASPIAUDIO experimental S/PDIF-out module the brief warns about is not in the way |
| 34 | GND | Directly beside pin 32 — the return for the twisted pair |
| 12, 13, 15, 16, 18, 22, 35, 37, 38, 40 | GPIO18-27 = `I2S0` | SCLK, WS and four SDI/SDO pairs. The 8xOUT HAT. Do not touch |
| 27, 28 | ID_SD / ID_SC | HAT EEPROM: `Raspiaudio.com` / `8xOUT` / `0x2400` |
| 29 | GPIO5 | Configured as an input by something. Leave alone |

**Physical access is an open question.** The 40-pin header is underneath the 8xOUT HAT. Pins 1, 32
and 34 are only reachable if that HAT has a stacking or pass-through header; the alternative is a
stacking extender and a taller stack, which is a purchasing decision rather than a soldering one.

**The Pi 5's second I2S is unreachable**, which is why even the hardware-receiver option (front end
2) would still need PIO. `i2s-gpio28-31.dtbo` is `compatible = "brcm,bcm2835"` — Pi 4 and earlier —
and on a Pi 5, GPIO28-31 are `PCIE_RP1_WAKE`, `FAN_TACH`, `HOST_SDA` and `HOST_SCL`, none of them on
the 40-pin header.

## Bring-up

Four checks in order. Each either passes or says which half is wrong. A multimeter is enough for
the first three.

1. **Rails, board unpopulated.** IC and jack out, board connected to the Pi. 3V3 rail to GND rail:
   `>1 Mohm`. Then powered, 3.30 V ±0.1 at both ends of the rail.
2. **Jack alone, through 100 ohms.** Fit the jack, leave the IC out. Draw should be ~2.5 mA typical,
   10 mA worst case — under 1 V across the resistor. Anything near 3.3 V across it means the pins
   are reversed; stop. (Feeding through the resistor on first power is the cheap insurance against
   exactly the pin-1-is-Vout error above.)
3. **The link is live, with a DC voltmeter.** Plug the TV in and set it to output over optical.
   Biphase-mark coding is DC-balanced by construction, so a working carrier makes `Vout` sit at
   **half the supply, about 1.65 V**, on an ordinary DMM. No light and it rests at a rail. This one
   reading proves the TV, the cable, the jack and the supply at once, and needs no scope.
4. **Edges, if a scope is available.** At 48 kHz the cell rate is 6.144 MHz and the shortest pulse
   is **163 ns** (longest, in preambles, 3 cells / 488 ns). The jack is specified at `tr/tf <= 25 ns`
   — about 15% of a cell — so clean edges are expected. Fit the IC and confirm pin 4 matches pin 1
   in polarity and beats it on rise time.

## Numbers worth not re-deriving

- **48 kHz S/PDIF:** frame = 2 subframes x 32 bits = 64 bits; biphase-mark = 2 cells per bit; so
  **6.144 MHz cells**, **163 ns** minimum pulse, 488 ns longest.
- **RP1 PIO at 200 MHz** = about **32 clocks per cell**. One PIO block, four state machines,
  **32 instruction slots for the whole system** — budget them in writing if this ships, so a future
  fan-PWM overlay does not silently break the TV input.
- **Stream out of PIO:** ~384 kB/s if PIO decodes to 32-bit subframes; ~3 MB/s if it hands over raw
  oversampled edges.
- **AC-3:** a frame is 1536 samples. At 640 kbps the burst is 2560 bytes of the 3072 available
  16-bit slots per period, so it has fully arrived about **13 ms** in (~9 ms at 448 kbps) and can be
  decoded then. The full 32 ms is only paid by a parser that waits for the next preamble instead of
  using the `Pd` length field.

## What happened when it was built, 2026-09-05

**The board works.** The chain ORJ-8 -> 74HC14 -> 101 ohm -> twisted pair -> GPIO12 -> RP1 PIO ->
biphase decode -> IEC 61937 delivers the TV's bitstream intact:

    captured 12500000 bytes = 2.0000 s of samples in 2.0014 s wall (0.1% lost)
    subframes 192013   parity errors 0   frame rate 48003.0 Hz
    62 AC-3 bursts at 31.00/s against 31.25 expected
    crc ok=62  fail=0

The stream is 640 kbps AC-3 at 48 kHz (`fscod=0`, `frmsizecod=36`, `bsid=4`, and
640000 x 1536 / 48000 / 8 = 2560 bytes, exactly the `Pd` the burst header declares). The validity
bit is set on 96543 of 96552 subframes, a compressed bitstream correctly asserting it is not
suitable for direct conversion.

Predictions from this document that the hardware confirmed:

* Run lengths cluster at exactly one half-cell, one bit period and the three-half-cell coding
  violation -- 8/16/24 samples at 50 MS/s, 16/33/49 at 100.
* The 1.65 V half-supply reading. Done electrically instead: GPIO12 sampled 99 hi / 101 lo over
  200 reads while a control pin on the same pull-down read 200 lo.
* B preambles at 48000/192: 53 in 0.2097 s against 52.4 expected.

### The 30 pF was real, and so was one wiring error

`C2` matters exactly as the datasheet says. Without it, with **no light**, the receiver output
free-ran at 16-25 MHz: 3,259,008 transitions in 0.1 s, and GPIO12 ignored both an applied pull-up
and pull-down. With it, zero transitions and the pin sits driven at a rail -- which is what this
document's bring-up check 3 says a receiver with no light should do. An improvised stub (twisted
wire or open-ended coax, ~50 cm) works; a real 33 pF ceramic is still worth fitting.

The 74HC14's unused gates: one gate had its **input floating and its output shorted to ground**
(pin 6 grounded instead of pin 5). Real fault, drawing current and heating the chip. Grounding
unused *inputs* is right; grounding an unused *output* is a short.

### The 101 ohm and the supply-bypass move fixed nothing, and could not have

Both were sound engineering against a fault that did not exist. Recorded so they are not tried
again for the same reason:

* **Series termination cannot address a 20-120 ns pulse.** A reflection on 50 cm of twisted pair
  has a ~5 ns round trip; explaining a 122 ns pulse by reflection needs about 12 m of cable.
* The glitch population those changes were chasing was **not on the wire at all** -- see below.

## The fault that cost the day was a kernel DMA bug, not this board

Every "glitch" measurement -- 5-13% of transitions, flat across 1-6 samples, content-independent,
untouched by four hardware changes -- was **fabricated by the rp1-pio driver**.

This kernel programs the RX FIFO's DREQ threshold to 1 word while the DMA channel bursts 8 (RP1
channels 0 and 1 carry `snps,axi-max-burst-len = 8`). Each request pulls one or two real words and
then reads the **empty FIFO** six or seven more times; those reads return stale data
indistinguishable from samples. 8 words per ~1.08 real is 7.4x, which is exactly what the capture
was measured returning -- 1.0066 s of "samples" acquired in 0.1355 s of wall clock, stable across
every rate and capture length.

Fixed upstream in `raspberrypi/linux` `f31ed0ba33`, **2026-06-17**. This appliance's kernel was
built **2026-06-09** from `c8c74941`, eight days too early. The workaround is one call, after
`pio_sm_config_xfer` (which is what writes DMACTRL):

    pio_sm_set_dmactrl(pio, sm, false, 0x80000100 | 8);

Never call `pio_sm_get_dmactrl` to check it: piolib's wrapper `pio_panic()`s and this kernel has no
`GET_DMACTRL` ioctl. **Updating the kernel past 2026-06-17 removes the need for the line**, which
is harmless to leave either way.

Measured, same wire and same signal:

| | before | after |
|---|---|---|
| glitch runs (1-6 samples) | 31341 (13.35%) | 13 (0.00%) |
| wall clock vs stream time | 360% | 99.9% |
| known square wave, period 14 | 29.46% wrong | 0.002% |
| subframe yield | 7% | 99.9% |

### How to not lose a day to this again

`linux/pio-calibrate.c` generates a square wave on one state machine and captures it on another
through the identical DMA path, so the right answer is known exactly rather than statistically.
**Run it before trusting any capture measurement.**

Its first version reported 99.919% correct and would have cleared the driver. With `delay 7` the
period is 16 samples, which divides the 32-sample DMA word, so every duplicated word was
phase-aligned and invisible. Periods that do not divide the word exposed it at once:

    period 16 (divides the word)   0.075% wrong
    period 14                      29.46% wrong
    period 12                      23.41% wrong
    period 10                      16.41% wrong

**A calibration signal that shares a symmetry with the fault cannot see the fault.** Use `--delay 6`
(period 14) or another value coprime with 32.

### The calling pattern matters as much as the fix

Capturing in 64 kB chunks with a write between each puts a full stop at every descriptor boundary.
The state machine keeps sampling through it and the joined RX FIFO holds only 16 words, so each
stop costs samples -- enough to corrupt nearly every AC-3 frame, since one frame spans 3072
subframes and parity cannot see a subframe that never arrived:

    64 kB chunks, fwrite between   1.0% lost   crc  0/31
    1 MB chunks                    0.8% lost   crc 29/31
    one transfer for the capture   0.1% lost   crc 62/62

Do one `pio_sm_xfer_data` for the whole capture and write to disk afterwards. Keep any single
descriptor under 1 s of audio: `rp1_pio_sm_rx_user` gives each a 1000 ms `down_timeout`.

## What is not settled


Software-side questions live in [backlog.md](backlog.md). The hardware-adjacent ones:

- **Whether piolib can stream this continuously.** STILL OPEN, but now runnable. The "~10 us per
  operation" figure often quoted is the firmware mailbox round trip for *register* operations, not
  a bound on `pio_sm_xfer_data`. The RX FIFO is 4 words (8 joined) = about 83 us of slack at one
  word per 10.4 us, and `push noblock` drops silently. Run a counter program for an hour before
  believing either way -- `piolib-rxsource` is installed for exactly this and needs no board, since
  it side-sets its own pin and reads it back. **Not yet run for an hour**; a 1000-transfer smoke
  run passed on 2026-09-05.
- **Whether the HAT has a pass-through header** (above).
- **Continuous, gapless capture.** 0.1% loss is fine for measurement and not for playing music.
  Cyclic DMA (`PIO_IOC_SM_CONFIG_XFER_V2` with `FL_DMA_CYCLE`, hardware-looped LLIs with no
  software on the path) landed upstream 2026-09-03, is in no release, and piolib at `65bad73` has
  no wrapper for it. Until then the ceiling is one big transfer per capture.
- **12.5 MB/s (100 MS/s) is untested since the DMA fix.** It failed before it, but that failure is
  now known to have been the underflow bug.
- ~~**piolib is not installed on the appliance.**~~ **Installed 2026-09-05** and verified against
  `/dev/pio0` while the appliance was playing: `libpio.a` plus headers under `/usr/local`, and
  `piolib-rxsource`. `linux/piolib-setup.sh` carries it, `pi-setup.sh` runs it, and
  `tests/test_pi_scripts.py` guards the build line. It is built with gcc rather than upstream's
  cmake -- see the script's header for why, and note that the transcription is the cost of that
  choice, which is what the guard exists for.

---

# The Pico variant: wiring

**Status: wiring designed 2026-09-09, nothing built.** The case for it, and the two constraints
that decide whether it is worth finishing, are in [backlog.md](backlog.md) under *OPEN: a Pico as
the optical front end*. Parts are in [toslink-parts.md](toslink-parts.md) — the quantities there
already cover this as a **parallel** build, so the working Pi board does not have to be robbed.

The board is far smaller than the Pi one, because two of its three active parts go away:

* **No 74HC14.** On the Pi it is optional insurance; here it is pointless. The ORJ-8's output is
  already 3V3 logic and the Pico is 3V3 native, and elehobica's own documentation connects a
  receiver module straight to a GPIO.
* **No connection to the Pi's 40-pin header at all.** The Pico's micro-USB lead is the only
  supply and the only data path. Nothing touches `GPIO12`, `piolib`, or the RP1 PIO.

That leaves one jack, two capacitors, three wires and a socketed Pico.

## Nets

Four, and only one of them carries a signal.

| Net | Everything on it |
|---|---|
| **+3V3** | Pico **pin 36** (`3V3(OUT)`) · J1 pin 3 (Vcc) · C1 |
| **GND** | Pico **pin 18** (GND) · J1 pin 2 (GND) · C1 · C2 |
| **SIG** | J1 pin 1 (Vout) · Pico **pin 20** (`GP15`) · C2 |
| **USB** | Pico micro-USB → any Pi USB port. Power *and* data |

`GP15` is not an arbitrary choice: it is `pico_spdif_rx`'s own default data pin, so the reference
firmware runs unmodified. Change one variable at a time and this is the one not to change.

## Connection list

| # | Net | From | To | Note |
|---|---|---|---|---|
| 1 | +3V3 | J1 pin 3 (Vcc) | Pico pin 36 `3V3(OUT)` | Length does not matter; C1 is the local reservoir |
| 2 | GND | J1 pin 2 (GND) | Pico pin 18 (GND) | Two pins from GP15 — the signal's return |
| 3 | **SIG** | J1 pin 1 (Vout) | Pico pin 20 `GP15` | **Keep under ~100 mm.** 163 ns minimum pulse |
| 4 | 3V3 ↔ GND | C1 100 nF | J1 pin 3 — pin 2 | Solder side. Within **7 mm** of the lead frame |
| 5 | SIG ↔ GND | C2 33 pF | J1 pin 1 — pin 2 | Solder side. Datasheet-required, same as the Pi board |
| 6 | USB | Pico micro-USB | Pi USB port | **Data-capable cable.** A charge-only lead enumerates as nothing |

Not fitted, deliberately: no level shifter, no series resistor, no pull-up or pull-down, no USB
isolator. `VBUS` and `VSYS` are left alone — USB powers the Pico, the Pico powers the jack. The
ORJ-8 draws 2.5 mA typical against `3V3(OUT)`'s few hundred mA, so the budget is not a question.

## Layout

USB out one end, optical in the other, so the two cables never fight. The Pico sits in two 20-way
female strips 7 hole-pitches apart (17.78 mm — that is the Pico's own row spacing), and the jack
goes at the far edge beside `GP15`.

```
  USB lead                                                            optical
  ◄────────┐                                                     ┌──────────►
           │   ┌── pins 40 … 21 ──────────────────────────────┐   │
           │   │   ·   ·   ·   ·   ⊕   ·   ·   ·   ·   ·   ·  │   │
           └───┤             pin 36                           │  ┌┴────────┐
               │        RASPBERRY PI PICO   (socketed)        │  │   J1    │
               │   ·   ·   ·   ·   ·   ·   ·   ·   ·   ⊖   ⊗  │  │  ORJ-8  │
               └── pins 1 … 20 ───────────────────────────────┘  └─────────┘
                                            pin 18 ─┘   └─ pin 20 (GP15)
                                            ⊕ +3V3   ⊖ GND   ⊗ signal
```

### The pad map, so nobody has to mirror anything in their head

The first build of this board came out **inverted**, 2026-09-09, and the previous version of this
section is why: it said the order "mirrors the Pi board" and left the reader to perform the
transform. A prose warning about a spatial flip does not survive a soldering iron. So here is the
Pico board's own map, absolute, requiring no reasoning:

**Viewed from above, component side, with the optical port hanging off the RIGHT edge:**

| pad, top → bottom | jack pin | wire to | cap between it and the MIDDLE pad |
|---|---|---|---|
| **top** | **P1 = Vout** | Pico **pin 20** (`GP15`) | **C2, 30 pF** |
| middle | P2 = GND | Pico **pin 18** (GND) | — |
| **bottom** | **P3 = Vcc** | Pico **pin 36** (`3V3(OUT)`) | **C1, 100 nF** |

For the Pi board, whose port hangs off the LEFT edge, top and bottom are the other way round:
top = Vcc + C1, bottom = Vout + C2. That is the only difference between the two boards, and it is
why the two tables exist instead of one table and a warning.

```
     component side, port off the RIGHT edge
                                              ┌───────────┐
     top     ○ P1 Vout ──► GP15  (pin 20)  ───┤           │
                  ╤  C2 30 pF                 │    J1     │══► optical
     middle  ○ P2 GND  ──► GND   (pin 18)  ───┤   ORJ-8   │    off the right edge
                  ╤  C1 100 nF                │           │
     bottom  ○ P3 Vcc  ──► 3V3   (pin 36)  ───┤           │
                                              └───────────┘
     both caps on the SOLDER side, across the pads
```

**GND is the middle pin, so a mirror swaps the roles of the two OUTER pins and leaves the middle
alone. Everything attached to them is therefore wrong together — both wires AND both capacitors.**
Correcting only the wires leaves the 100 nF across the signal, which is 0.26 Ω at the 6.144 MHz
cell rate and kills every AC-3 frame. Four joints, not two.

**And the orientation-independent rule, from the Cliff drawing, which beats any diagram here:**
hold the part with the optical port facing you and the pins pointing down — they read
**3 - 2 - 1 left to right, so Vcc is on your left.** Pin 1 is Vout. Feeding it 3V3 can destroy the
part: it puts current through the output stage's ESD structure with no supply to clamp against,
which is why the parts list carries spares and why bring-up step 2 feeds it through 100 Ω.

## Bring-up

Five checks. The first four cost nothing and each isolates one thing; only the fifth needs firmware
that does not exist yet.

1. **The cable is a data cable.** Plug the bare Pico into the Pi, `lsusb` on the Pi. Nothing listed
   means the lead, not the board — and that failure is indistinguishable from broken firmware,
   which is why it is checked before anything is soldered.
2. **Supply at the jack.** 3.30 V ±0.1 at J1 pin 3, and about 2.5 mA drawn. Feed it through 100 Ω
   the first time: if the pins are reversed the resistor limits the damage, and the drop is under a
   millivolt when they are right.
3. **The optical link is live, with a DC voltmeter.** Biphase-mark coding is DC-balanced by
   construction, so a working carrier holds `Vout` at **half the supply, about 1.65 V** on an
   ordinary DMM. No light and it rests at a rail. One reading clears the TV, the cable, the jack
   and the supply, and needs no scope. Same test as the Pi board.
4. **`pico_spdif_rx` locks, reported over USB serial.** Before any USB-audio work: flash the
   stock example, confirm it reports LOCK and a measured sample rate. The rate is the interesting
   number — the Pi has measured this TV at **47993.7 Hz** consistently, so the Pico should agree to
   within a few ppm. Two independent receivers agreeing on the TV's crystal is worth more than
   either reading alone.
5. **Bit-exactness, which is the whole gate.** Add the UAC2 IN endpoint, then on the Pi:
   `arecord -D hw:<card> -f S16_LE -c2 -r48000` — `hw:`, never `plughw:` — and run
   `spdif-decode --probe` over the capture. Sync words present at 31.25/s with zero CRC failures
   means the path is transparent. Absent means something in it converted, and surround is dead.

Steps 1-4 are hardware and are settled by this wiring. **Step 5 is the experiment**, and the
firmware for it does not exist: `pico_spdif_rx` hands you subframes, TinyUSB does UAC2 device mode,
and nobody has joined them. That join is the work, not the soldering.

## What this wiring does not fix

Repeating it here because the wiring is seductive and the constraint is not visible in it: **the
clock boundary stays exactly where it is.** The TV's crystal is still not the Pi's. USB Audio's
capture direction delivers whatever the device produces at the device's rate, so `spdif-out`'s ASRC
and PI loop remain as load-bearing as they are today — only their input changes from a pipe to a
capture device. **The Pico must not resample to its own clock to hide this**, because that is not
bit-transparent and it would take every AC-3 frame with it.
