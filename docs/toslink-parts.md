# TOSLINK input: parts list for a clean build

For rebuilding the optical input properly, after the prototype proved the design on 2026-09-05.
The circuit and layout are in [toslink-hardware.md](toslink-hardware.md); this is what to buy and
what to leave out.

It covers three things now: the **clean rebuild** of the working board, a **project box** to put it
in, and the parts for the **Pico experiment** — the same receiver presented to the Pi over USB
instead of through its own PIO. The last two have their own sections below the bill of materials,
because each has a way of going wrong that a table row cannot carry: the cheaper enclosure is 9 mm
too short on the inside, and the Pico needs a data cable rather than the charge-only lead that looks
identical.

**Read this first, because it changes how to read every "not needed" below.** The prototype grew a
series resistor, a repositioned supply bypass and a plan for an inductor, all chasing a 5-13% glitch
population that turned out to be **fabricated by a kernel DMA bug** (the rp1-pio driver read an
empty FIFO six or seven times per request). With that fixed the signal is clean: 13 spurious runs in
a 20 s capture against 31341 before.

**But the A/B tests that dismissed those parts were run with that same broken instrument.** The
101 ohm series resistor "changed nothing, 5.09% to 5.39%" -- both numbers were driver noise, so the
test measured nothing whatsoever. The same goes for moving C1. Those conclusions are NOT
established, they are merely unmeasured, and the difference matters when you are deciding what to
put in a basket.

What survives is what did not depend on the capture: **C2 is necessary** (proven by a pull test with
`pinctrl`, which the DMA bug could not touch), and the 74HC14 pin 5/6 error was a real fault.

So the rule for this list is the cheap one: **buy it unless we are certain it is useless.** Nothing
here is certain enough to skip at these prices.

---

## Proven necessary

Everything here was measured on the bench, and the board does not work without it.

| Ref | Part | Notes |
|---|---|---|
| **J1** | Cliff **ORJ-8** optical receiver, `FCR684208R` | Partco SKU `TORX-ORJ8`. 2.7-5.5 V, 16 Mbps, TTL output. |
| **C1** | 100 nF ceramic (`104`) | Supply bypass, J1 Vcc to GND. Datasheet says **within 7 mm** of the lead frame. |
| **C2** | **33 pF ceramic** (`330`; 22-47 pF all fine) | J1 Vout to GND. **Do not omit this.** |
| — | Two lengths of insulated hookup wire, twisted | Signal and ground to the Pi header. |

### Why C2 is not optional, with the measurement

The source document this project started from omits it; the Cliff datasheet requires it. Without
it, **with no light on the receiver**, the output free-runs at 16-25 MHz:

    no C2:   3,259,008 transitions in 0.1 s, and GPIO12 ignored both an applied
             pull-up and an applied pull-down -- actively driven garbage
    with C2: ZERO transitions, pin sits driven at a rail

The second is what [toslink-hardware.md](toslink-hardware.md)'s bring-up check 3 says a receiver
with no light should do. This is the single most important part on the board after the receiver
itself, and it costs pennies.

## The 74HC14: optional, and probably leave it out

`toslink-hardware.md` already called the buffer "insurance, not a requirement" — the ORJ-8 is a
complete receiver with a comparator on board, specified `tr/tf <= 25 ns` against a 163 ns minimum
cell, and at a 3V3 supply its output is already 3V3 logic. Known RP2040 receivers drive a GPIO
straight from a module like this.

The prototype has one fitted and works. **It was never tested without one**, so "leave it out" is a
recommendation from the datasheets and not a measurement. If you fit one anyway:

| Ref | Part | Notes |
|---|---|---|
| IC1 | 74HC14 hex Schmitt inverter, DIP-14 | Run at **3V3**, not 5 V. |
| C3 | 100 nF ceramic | Supply bypass at pin 14. |

⚠️ **Tie the unused gate INPUTS to ground — pins 3, 5, 9, 11, 13.** Leave the unused *outputs*
(4, 6, 8, 10, 12) connected to nothing. The prototype had pin 6 grounded instead of pin 5, which
left one gate's input floating (it oscillates) while shorting that gate's output driver to ground
(it draws current and heats the chip). A real fault, and easy to repeat.

Inverting the signal is harmless: biphase-mark carries no polarity information, and run lengths are
identical either way.

## Do NOT fit these

Each was added to the prototype for a good reason that turned out to be wrong.

| Part | Why it was added | Why to skip it |
|---|---|---|
| 33-100 Ω series resistor | Suspected reflections on the wire to the header | Measured: 101 Ω changed the glitch rate by nothing (5.09% to 5.39%). It could not have helped — a reflection on 50 cm of twisted pair has a **~5 ns** round trip, and the pulses were 20-122 ns. Explaining them by reflection needs about **12 m** of cable. |
| 47 µH + 10 µF supply filter | The Toshiba TORX147 app note requires a power-line filter, and the Pi's 3V3 is a switching rail shared with the SoC and the audio HAT | Sound advice in general, and it addressed a fault that did not exist. Fit it only if a rebuild actually shows supply-related noise. |
| Anything to shield the module | Same reasoning | Same answer. |

## Wiring

```
 3V3 (Pi pin 1 or 17) ──┬── J1 pin 3 (Vcc)
                        └── [IC1 pin 14, if fitted]

 GND (Pi pin 34)  ──────┬── J1 pin 2
                        ├── C1, C2 other ends
                        └── [IC1 pin 7 and pins 3,5,9,11,13, if fitted]

 J1 pin 1 (Vout) ───────┬── C2 (33 pF) ── GND
                        └── signal ──→ Pi header pin 32 (GPIO12)
                            (via IC1 gate 1: in pin 1, out pin 2, if fitted)
```

**J1 pinout, because this is the error that destroys the part.** Port facing you, pins pointing
down, they read **3 · 2 · 1** left to right: **pin 1 = Vout, pin 2 = GND, pin 3 = Vcc.** Pin 1 is
the *output*. The source document names the ORJ-5, whose datasheet has no numbered pinout at all,
so following it means guessing; treating pin 1 as Vcc puts 3V3 into the receiver's output stage.

**Twist the signal and ground wires together** along their whole length, and keep the run short.
Not because reflections matter at this length — they demonstrably do not — but because a signal and
its return travelling together is simply the right way to run a 6 MHz edge past a Pi.

**Pi header**: pin 32 is GPIO12, pin 34 is GND, and they are adjacent in the even row. Pin 1 is at
the corner nearest the SD card slot. Pins 2 and 4 are 5V; pins 1 and 17 are 3V3.

## Bring-up, in order

From [toslink-hardware.md](toslink-hardware.md), and worth repeating because check 2 is what saves
the receiver:

1. **Rails, board unpopulated.** >1 MΩ cold between 3V3 and GND, then 3.30 V ±0.1 powered.
2. **Jack alone, through a 100 Ω resistor, IC out.** Under 1 V across the resistor is normal draw.
   Anything near 3.3 V means the pins are reversed — stop. That resistor is the cheap insurance
   against the pin-1 error.
3. **DC voltmeter on Vout, TV outputting.** Biphase-mark is DC-balanced, so a live carrier sits at
   **half supply, ~1.65 V**. One reading proves the TV, the cable, the jack and the supply at once.
4. **Then software**: `pio-calibrate --delay 6` must report ~0.00% wrong runs before you believe
   any capture measurement. Use delay 6, not 7 — a period of 16 samples divides the 32-sample DMA
   word, so it hides exactly the class of fault the calibration exists to find.

## The full bill of materials

Everything needed to build the board from nothing. One table, no side-lists — if it is not here,
it is not needed. Links marked **product** are a specific Partco item; **category** means Partco
lists a page per value and you pick, because guessing those URLs would give you dead links.

Partco serves the same catalogue under `/fi/` and `/en/`; either works, and the site has a language
toggle.

| # | Part | Qty | Partco | Notes |
|---|---|---|---|---|
| 1 | **Cliff ORJ-8 TOSLINK receiver** `FCR684208R` | **3** | [TORX-ORJ8](https://www.partco.fi/en/electronic-components/actives/opto-components/fiber-optic-modules/2724-torx-orj8.html) — product | The long-lead-time part, and the one a reversed pin destroys. Spare turns that from a week into an evening. **Three, not two**, so the Pico experiment below can be built without dismantling a working board. |
| 2 | **33 pF ceramic** (C2) | 10 | [Ceramic capacitors](https://www.partco.fi/fi/1616-keraamiset-kondensaattorit) — category | **The part that stopped the build.** Without it the receiver free-runs at 16-25 MHz with no light. |
| 3 | 22 / 47 / 68 / 100 pF ceramic | 5 each | same category | Brackets C2, so its value is a two-minute swap and not another order. |
| 4 | **100 nF ceramic 50 V** (C1, C3) | 20 | [KERKO-100N-50V](https://www.partco.fi/en/electronic-components/passives/capacitors/ceramic-capacitors/ceramic-capacitors-500v/16082-kerko-100n-50v.html) — product | Supply bypass, within **7 mm** of J1's leads. No reason to own fewer than twenty. |
| 5 | 10 µF electrolytic | 5 | [Electrolytics](https://www.partco.fi/fi/1615-elektrolyyttikondensaattorit) — category | Bulk half of the supply filter, if it turns out to be needed. |
| 6 | **Assorted ceramic capacitor kit** | 1 | [Ceramic capacitors](https://www.partco.fi/fi/1616-keraamiset-kondensaattorit) — category | Ends the "one value away from finished" problem permanently. |
| 7 | **100 Ω resistor** ¼ W | 5 | [Metal film resistors](https://www.partco.fi/fi/1329-metallikalvovastukset) — category | **Bring-up check 2.** Power the jack through it first; near 3.3 V across it means reversed pins. Do not build without one. |
| 8 | 33 / 47 / 68 Ω resistors ¼ W | 5 each | same category | Series termination. Unmeasured rather than disproven — see below. |
| 9 | **Resistor assortment kit** | 1 | [Resistor kits](https://www.partco.fi/en/1333-resistor-kits) — category | Cheaper than ordering four values separately. |
| 10 | **47 µH inductor** | 2 | [Inductors / kelat](https://www.partco.fi/fi/1330-kelat) — category | The Toshiba application circuit puts this in series with Vcc and calls a supply filter *required*. |
| 11 | Ferrite bead, through-hole | 5 | Partco ferrite / suodatin category | Alternative to the inductor for the same job. |
| 12 | **74HC14** hex Schmitt inverter DIP-14 | 2 | [74HC14](https://www.partco.fi/en/electronic-components/actives/ttlcmos-logic/logic-74xx/2216-74hc14.html) — product | Optional (see above). **Was out of stock** when this was written. |
| 13 | **DIP-14 IC socket** | 2 | [Pin header connectors](https://www.partco.fi/fi/1921-piikkirima-liittimet) — category | Never solder an IC you might swap. |
| 14 | **Perfboard**, pertinax, 45 × 91 mm | 3 | [KL-PT45](https://www.partco.fi/en/prototyping/stripboards/15664-kl-pt45.html) — product | Individual pads on 2.54 mm. **Not** a solderless breadboard. |
| 15 | Stripboard, as an alternative | 1 | [Stripboards](https://www.partco.fi/en/1905-stripboards) — category | If you would rather cut tracks than run wires. |
| 16 | **Female-female jumper leads** 2.54 mm | 1 set of 40 | [JMP-NN40-SEK](https://partco.fi/fi/protoilu/hyppylangat/17371-jmp-nn40-sek.html) — product | Board to Pi header **without soldering to the GPIO pins**. Pins 32 and 34. |
| 17 | Jumper leads, single colours 25 cm | 1-2 sets | [Jumper wires](https://partco.fi/kategoria/tee-se-itse/protoilu/hyppylangat) — category | Longer runs, and colour discipline on a board with 3V3 and GND next to each other. |
| 18 | **Pin header strip**, male, 2.54 mm | 3 strips | [Pin header connectors](https://www.partco.fi/fi/1921-piikkirima-liittimet) — category | Solder to the perfboard so the jumper leads plug in rather than solder on. **Three strips, not one:** a bare Pico ships with no headers fitted and needs 2 × 20 pins of its own to meet the sockets in row 24. A Pico H already has them. |
| 19 | **Hookup wire**, solid core, 2+ colours | a reel each | Partco `asennuslanka` / hookup wire | Solid core twists neatly and stays where you put it. |
| 20 | Heat-shrink assortment | 1 | Partco heat-shrink category | The open far end of a stub, and anything that must not short. |

| 21 | **Enclosure, ABS 22 × 56 × 110 mm** `KOT-22X56X110` | 1-2 | [KOT-22X56X110](https://www.partco.fi/fi/mekaniikka/kotelointi/muovikotelot/17745-kot-22x56x110.html) — product | **The one that fits.** 7,89 €, and fewer than 5 in stock when this was written. See the sizing arithmetic below before substituting anything. |
| 22 | M3 nylon standoffs + screws | 1 pack | [Korotushylsyt](https://www.partco.fi/fi/mekaniikka/ruuvitarvikkeet/korotushylsyt/9333-m-kr-su3-5.html) — product, and [PCB mounting](https://www.partco.fi/fi/2273-piirilevykiinnitys) — category | 5 mm lifts the board off the floor of the box. Nylon because a metal pillar under a pad is a short waiting to happen. |
| 23 | **Raspberry Pi Pico** | 1 spare | [Raspberry Pico](https://www.partco.fi/fi/raspberry-pi/raspberry-pi-pico/22356-raspberry-pico.html) — product (4,37 €) | You already have one, so this is the spare. [Pico 2](https://www.partco.fi/en/raspberry-pi/27121-raspberry-pico-2.html) if you want RP2350 instead; either has the PIO and the USB device mode this needs. |
| 24 | **Female header strip** 2.54 mm | 2 strips | [Pin header connectors](https://www.partco.fi/fi/1921-piikkirima-liittimet) — category | Socket the Pico rather than solder it down: it is the part you will reflash and swap. Two 20-way rows. |
| 25 | **micro-USB cable, DATA capable**, 0,5 m | 1 | [USB cables](https://www.partco.fi/fi/1416-usb-kaapelit) — category, or [with a switch](https://www.partco.fi/fi/arduino/arduino-tarvikkeet/22129-dk-usb-rpa06086l.html) — product | **Charge-only micro-USB cables are everywhere and will fail silently** — the Pico enumerates as nothing at all. The switched one is worth the extra: power-cycling a Pico into BOOTSEL without unplugging it is a nice thing to own. |

**Not on the list, and the only thing that is not:** a shielding can — it is not a stock part, and
if radiated noise ever matters, kitchen foil and a ground wire test the idea for nothing.

## The box, and the measurement that decides it

The board is **45 × 91 mm** of perfboard. Enclosures are advertised by their OUTSIDE dimensions, and
the inside is what has to hold the board — which is exactly how the wrong one gets bought:

| Enclosure | External | Internal | Verdict |
|---|---|---|---|
| `KOT-25X50X100`, 4,41 €, 15 in stock | 25 × 50 × 100 mm | ~20 × 47 × 82 mm | **Does not fit.** 91 mm of board into 82 mm of box. It is the cheaper one and the one in stock, which is precisely why it is named here. |
| `KOT-22X56X110`, 7,89 €, <5 in stock | 22 × 56 × 110 mm | height 17 mm | **Buy this one.** ~5 mm clear each side of a 45 mm board, ~9 mm each end of 91 mm. |

**Check the height against the jack you already have before ordering.** 17 mm internal has to swallow
a 5 mm standoff, 1.6 mm of board and the ORJ-8's body — which is roughly 10 mm on a TORX-style
module, leaving very little. That is a two-minute measurement with the prototype in front of you and
a week's wait if it is wrong, so measure rather than trust this paragraph. If it is tight, the
standoff can go to 3 mm, or the board can sit on corner blocks
([kulmapala](https://www.partco.fi/fi/mekaniikka/piirilevykiinnitys/16201-kulmapala-1.html)) instead.

**The jack needs a rectangular cut-out, not a drilled hole.** A TOSLINK plug has to seat in the
receiver's face, so the ORJ-8 must reach the wall and protrude through it. Mount the board with the
jack at one end and cut the opening to the jack, not to the fibre.

Two boxes if the Pico variant below is built as a parallel unit rather than by robbing the first
board. Partco's [muovikotelot](https://www.partco.fi/fi/1516-muovikotelot) category has the rest of
the range if neither size suits.

## The Pico experiment: the same receiver, presented over USB

A second, parallel build to answer a question the current design cannot: **can the optical front end
be a USB device instead of the Pi's own PIO?** The case for it is in
[backlog.md](backlog.md) — it would take 50 MS/s of oversampling, 6.25 MB/s of DMA and the biphase
decode off the Pi entirely, which is the chain whose scheduling is the leading remaining suspect for
the bridge's dropout bursts, and it drops the kernel and `piolib` dependencies with it.

**The thing that makes this far smaller than it sounds: the USB device only ever needs TWO
channels.** S/PDIF carries two channels whatever the material is — surround rides inside them as an
IEC 61937 bitstream, and the 5.1 only exists after ffmpeg decodes it on the Pi. So the Pico is not
being asked to be a 5.1 sound card. It has to be a 2-channel, 16-bit, 48 kHz capture device that is
**bit-exact**, and that is a much easier thing to build than to buy: the reason commercial USB cards
with optical input are rare and expensive here is bit-transparency, not channel count. Most consumer
ones decode or refuse a bitstream, which destroys every AC-3 frame they touch.

What the experiment needs, beyond what is already in the table:

* **No level shifter.** The ORJ-8's output is 3V3 logic and the Pico is 3V3 native, so the 74HC14 is
  not merely optional here (as it is on the Pi) but pointless.
* **Its own receiver, its own 33 pF and 100 nF.** Same circuit, same values — C2 is necessary for the
  same reason it is necessary on the Pi, and the quantities in the table already cover a second
  build.
* **A socketed Pico**, because it is the part that gets reflashed twenty times.
* **A data-capable micro-USB cable**, which is worth saying twice: a charge-only lead makes the Pico
  enumerate as nothing at all, and that failure looks exactly like broken firmware.

**Not bought yet, and deliberately:** a USB isolator. The optical input already isolates the TV end,
and the Pico-to-Pi link is inside one appliance, so there is no ground loop to break — buy one only
if a measurement says so, which is the same rule the 101 Ω resistor is on.

## Why the quantities look generous

The build stalled on a missing **30 pF capacitor** — about thirty cents, a week's delivery. It was
worked around with an improvised stub of twisted wire, which functions and is not something to
leave in a finished appliance. An afternoon and a rebuild went into that gap.

So: **anything under a euro, buy ten.** The part is never the cost, the wait is. Two ORJ-8s rather
than one for the same reason in a different currency — it is the long-lead-time item and the one a
reversed-pin mistake destroys, so a spare turns that error from a week into an evening.

## What still needs re-measuring, now that the instrument works

Everything hardware-related concluded on 2026-09-05 that used the capture as its instrument is
provisional, because the capture was fabricating data until late that evening. Worth re-running on
a rebuilt board, each of which is a ten-second measurement now:

1. **Series termination** — glitch rate with and without, with a trustworthy capture.
2. **Supply filtering** — the same, with the board on batteries versus the Pi's 3V3. The battery
   test was proposed, prepared and never actually run.
3. **The 74HC14** — in path versus bypassed. Never tested either way.

Run `pio-calibrate --delay 6` first, every time. If it does not report ~0.00% wrong runs, nothing
measured afterwards means anything.

## Things that are software, not parts

Worth knowing before blaming a rebuild for a bad signal:

- The appliance needs a kernel **newer than 2026-06-17** or the rp1-pio driver fabricates data from
  an empty FIFO. It currently runs 6.18.48 via `rpi-update`.
- Cyclic DMA needs a kernel from **2026-09-03** or later, and piolib needs the wrapper
  `linux/piolib-setup.sh` patches in. Without it the capture is clean only at ~1 s of buffering.
- If a capture looks noisy, **run `pio-calibrate` before touching the iron.** That instrument exists
  because a whole afternoon of soldering went into chasing a driver bug.
