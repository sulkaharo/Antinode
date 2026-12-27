# Extracting the optical input as a standalone open-source project

**Status: DONE. The repo exists at https://github.com/sulkaharo/toslink-box (Apache-2.0) and is
public. This file is kept as the reasoning that produced it, not as a live plan.**

**The firmware lives there, not here.** `pico/` was deleted from this repo on 2026-09-16: it had
gone stale at the stage-1 version whose own header still said "it has never locked yet", 181 lines
behind upstream, while the working firmware had gained the LG Sound Sync decoder, the streaming
mode and the IEC 61937 deframer. Two copies of a thing that gets flashed to hardware is a trap --
the failure is someone building the wrong one and finding a board that does not lock.

Nothing in this repo referenced it. To work on the firmware, use `~/dev/toslink-box`.

Asked for by the owner: a public repo carrying the wiring instructions for the box and the audio
decoder software, usable in any project. This file is the proposal to review before anything exists.

## What goes, what stays

The line is **"a bit-exact 2-channel S/PDIF capture device"**. Everything up to that is general;
everything after it is this appliance.

| goes | stays here |
|---|---|
| The board: ORJ-8 + two caps, both mount orientations, pad maps, bring-up ladder | The snd-aloop bus and `antinode-tee` |
| Pico firmware `toslink-rx.c` and its instruments | CamillaDSP config generation, room correction |
| **Pi 5 RP1 PIO receiver** — `spdif-capture.c`, `spdif-decode.c` | `spdif-out.c`'s ASRC and PI loop (appliance clock policy) |
| `spdif-ac3.c` — IEC 61937 deframing and in-process AC-3 decode | The arbiter, feeder, routing matrix |
| `pico/listen.py`, the host-side listening test | `prove-chain`, `/agent/*` |

**The Pi-side RP1 PIO receiver is the most novel piece** and the strongest reason to publish.
S/PDIF *input* on a Pi 5 through RP1 PIO does not appear to exist elsewhere — RASPIAUDIO's
prototype does output only, and elehobica's work is RP2040. Someone searching for this today finds
nothing.

## Licensing: already clean, no action needed

* This repo is **Apache-2.0**; `pico_spdif_rx` is **BSD-2-Clause**. Compatible, attribution kept.
* **No codec licensing follows the hardware.** Bitstreams are passed through untouched and decode
  is handed to ffmpeg, so no Dolby or DTS implementation is distributed. That distinction is worth
  stating in the README, because it is the first thing a careful reader will ask.

## Shape

```
spdif-in/
  README.md
  hardware/    the board: BOM, pad maps for both orientations, bring-up ladder, the parts errata
  pico/        RP2040 firmware: toslink-rx.c, CMakeLists.txt, build.sh, listen.py
  pi5/         RP1 PIO: spdif-capture.c, spdif-decode.c, spdif-ac3.c, piolib notes
  docs/        choosing a front end; the IEC 61937 notes; the instrument catalogue
```

One repo, not two. The Pico and the Pi 5 are two answers to the same question, and **the comparison
is the most useful content** — the cheapest-first ranking in `backlog.md` is real engineering
reasoning that a reader facing the same problem would otherwise have to redo.

## Extraction method

`git filter-repo` over the paths above, preserving history. The history is worth keeping: three
bench faults found in sequence by measurement, and **two instrument flaws that would each have given
a confident wrong answer**, are better documentation of how to debug this class of hardware than any
prose written afterwards.

Review before it becomes public: commit messages mention `antinode.local`, the appliance's
topology, and `ANTINODE_PI_USER`. None is a secret, but a scan is warranted.

## Sequencing

Publish after stage 2, so the README describes something that works. Publishing a USB capture
device that is not yet a USB capture device would be the one genuinely misleading thing here.

---

# Draft README for the new repo

> **spdif-in — a TOSLINK optical input for Raspberry Pi**
>
> Two ways to get S/PDIF into a Raspberry Pi, bit-exactly, so Dolby Digital survives to a decoder:
> a **Pi 5** receiver that decodes biphase-mark in RP1 PIO, and an **RP2040/Pico** receiver that
> presents itself as a USB capture device. Plus the board they both sit behind — one optical jack,
> two capacitors, and either three wires or one.
>
> **Bit-exact is the whole point.** Optical carries two channels of PCM *or* a compressed
> Dolby/DTS bitstream stuffed into 16-bit frames. Anything that helpfully resamples, applies
> volume, dithers or converts destroys every AC-3 frame it touches — which is why most USB cards
> with optical inputs are useless for surround, and why nothing in this project interprets the
> payload. It carries bytes and hands them to a decoder.
>
> **What works**
> - The board, with pad maps for both mount orientations and a four-step bring-up needing only a
>   multimeter
> - Pico firmware: locks, reports the measured sample rate, counts IEC 61937 bursts, names the
>   encoding from the `Pc` word, and streams raw PCM to a host for a listening test
> - Pi 5: RP1 PIO capture, biphase-mark decode, IEC 61937 deframing, AC-3 decode
>
> **What does not work yet** — the Pico's UAC2 endpoint. Today it reports and streams over a serial
> port; it is not yet an ALSA capture device.
>
> **No codec code is distributed.** Bitstreams pass through untouched; decoding is ffmpeg's job.
>
> **Things that cost us a day each, so they need not cost you one**
> - `ORJ-8 pin 1 is Vout, not Vcc.` Feeding it 3V3 can destroy the part. Port facing you, pins
>   down: they read 3-2-1 left to right.
> - A mirrored jack swaps both *outer* pins, so the **capacitors are wrong too** — fixing only the
>   wires puts 100 nF across the signal, 0.26 Ω at the 6.144 MHz cell rate.
> - Homebrew's `arm-none-eabi-gcc` ships no newlib; the SDK's first link fails on `nosys.specs`.
> - On macOS 26, `cp`ing a `.uf2` to the BOOTSEL volume fails with ENXIO. Use `picotool load`.
> - `pico_spdif_rx` links `pico_audio_32b` unconditionally and never uses it.
> - A pull-up probe that settles for 50 µs cannot tell a short from a 100 nF.
