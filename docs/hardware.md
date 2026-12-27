# Appliance Hardware Guide

Antinode runs either on a desktop computer or as a dedicated headless Raspberry Pi appliance that
sits in your rack, plays continuously, and resumes on boot.

This document describes the **recommended reference build**: a Raspberry Pi 5 with a
**[RASPIAUDIO 8xIN + 8xOUT](https://raspiaudio.com/product/8xin8xout/)** 8-in/8-out audio HAT, a
7-inch Touch Display 2, and a 7.1 HDMI audio extractor. It delivers eight channels of mixed-phase
room correction at **~16–20 ms end-to-end latency** with zero soldering and no TV lip-sync lag.

---

## Bill of Materials

| Component | Recommended part | Role |
|---|---|---|
| Computer | **Raspberry Pi 5** (4 GB or 8 GB) + official 27 W USB-C PSU + active cooler | Runs CamillaDSP, `antinode-remote`, AirPlay/BT/UPnP, and the display |
| 8-in / 8-out audio | **[RASPIAUDIO 8xIN + 8xOUT](https://raspiaudio.com/product/8xin8xout/)** HAT | 8 analog outputs + 8 analog inputs sharing **one crystal clock** (uses the Linux `hifiberry-dac8x` driver via its onboard HAT EEPROM, appearing as `hw:sndrpihifiberry`) |
| Display | **Raspberry Pi Touch Display 2** (7", DSI) | Native 60 fps DRM/KMS + OpenGL ES meters and analysers (no X11/Wayland) |
| Enclosure / stand | **[KKSB Display Stand for Pi 5 + Touch Display 2 (HAT Case)](https://kksb-cases.com/collections/raspberry-pi/products/kksb-display-stand-for-raspberry-pi-5-touch-display-v2-with-case-for-hats)** | Houses the Pi 5, RASPIAUDIO 8xIN+8xOUT HAT, and 7" touch screen in one tidy desktop/rack unit |
| TV / movie input | **7.1 HDMI audio extractor** (between Apple TV / source and TV, LPCM → 8× analog) | Sits *before* the TV so audio bypasses the TV's ~165 ms optical delay |
| Amplification | Any multi-channel power amp or used AVR with analog multi-channel inputs (e.g. a **used ~40 € Onkyo surround amp**) | Drives the corrected speakers directly from the 8xOUT analog outputs |
| Volume knob *(optional)* | USB HID rotary encoder (e.g. generic media-key dial) | Hardware master volume; tracked live by desktop, web remote, and display |
| Measurement mic | **miniDSP UMIK-1** (or any calibrated USB mic + `.txt` cal file) | Plugged directly into the Pi (or your Mac/PC) during calibration; not needed for daily playback |

---

## Signal Flow ("Analog Direct")

```text
HDMI source (Apple TV / console / Blu-ray)
   │
   ▼
7.1 HDMI Audio Extractor ──► HDMI out ──► TV (picture)
   │
   │  8× analog channels (FL, FR, C, LFE, RL, RR, SL, SR)
   ▼
RASPIAUDIO 8xIN  (hw:sndrpihifiberry capture, 8 ch @ 48 kHz S32_LE)
   │
   │  Same crystal clock as 8xOUT — zero resampling, zero drift servo
   ▼
antinode-tee ──(non-blocking tap)──► bus ──► live spectrum & 7" display
   │  (stdin pipe)
   ▼
CamillaDSP  (CAP modal biquads → FIR/parallel correction → crossovers → trims & delays)
   │
   ▼
RASPIAUDIO 8xOUT  (hw:sndrpihifiberry playback, 8 ch @ 48 kHz S32_LE)
   │
   ▼
Power amplifiers / active speakers + subwoofer
```

### Why the HDMI extractor + RASPIAUDIO 8xIN beats TV optical (TOSLINK)

1. **Lip sync**: Measured on the reference TV (`scripts/tv-delay.py`), the TV's optical output lags
   the HDMI source by **165 ms** before the Pi even sees a sample. Taking 7.1 analog audio out of an
   HDMI extractor *before* the TV removes the TV from the audio chain entirely, dropping total
   appliance latency to **~16–20 ms**.
2. **Single clock domain**: Because the 8xIN and 8xOUT share the Pi 5's I2S/TDM clock, CamillaDSP
   runs with `enable_rate_adjust: false` and no resampler. There is no clock drift to chase.
3. **Full 7.1 uncompressed LPCM**: Works with 2.0, 5.1, and 7.1 LPCM directly, without AC-3/DTS
   bitstream decoding or custom PIO hardware.
4. **Zero soldering**: Standard 3.5 mm / RCA interconnects between the extractor, 8xIN, and 8xOUT.

Streaming inputs (**AirPlay**, **Bluetooth A2DP**, **UPnP/DLNA**) still run on the same Pi through
the `antinode-tee` loopback bus (`src/corrector/feeder.py`, `src/corrector/arbiter.py`) and switch
automatically when you cast music.

---

## Wiring & Channel Order

The RASPIAUDIO 8xIN + 8xOUT exposes four 3.5 mm stereo jacks for input and four for output (8
channels total in each direction), mapped in standard **SMPTE/WAV order**:

| Jack | Channels | Role |
|---|---|---|
| Jack 1 | `0` / `1` | Front Left (`FL`) / Front Right (`FR`) |
| Jack 2 | `2` / `3` | Center (`C`) / Subwoofer (`LFE` / `SUB`) |
| Jack 3 | `4` / `5` | Rear Left (`RL`) / Rear Right (`RR`) |
| Jack 4 | `6` / `7` | Side Left (`SL`) / Side Right (`SR`) |

> **Shared-DAI rule (important):** On the 8xIN + 8xOUT HAT, capture and playback share four stereo
> I2S data lines. Whichever direction opens first pins the channel count and sample format for both,
> and only even channel counts open. Antinode enforces matching `8 ch @ 48000 Hz S32_LE` on both
> ends in `src/corrector/direct.py`.

---

## Raspberry Pi OS & Automatic Provisioning

Start with 64-bit Raspberry Pi OS Lite (Bookworm or newer) on the Pi 5, then run the 1-line
installer:

```bash
curl -fsSL https://raw.githubusercontent.com/sulkaharo/Antinode/main/linux/install-pi.sh | bash
```

Then reboot once (`sudo reboot`). You do **not** need to hand-edit `/boot/firmware/config.txt`,
`cmdline.txt`, or `~/.corrector/mode.json` — the installer and Antinode manage them automatically:

- **Boot & display config** (`/boot/firmware/config.txt`): automatically ensures `dtparam=audio=on`,
  `display_auto_detect=1`, `dtoverlay=vc4-kms-v3d`, `dtoverlay=nospi10` (Pi 5), and
  `dtoverlay=hifiberry-dac8x` when a RASPIAUDIO 8xIN+8xOUT (or HiFiBerry DAC8x) HAT is detected
  (or pass `ANTINODE_HAT=dac8x`). Note that the RASPIAUDIO 8xIN+8xOUT also auto-loads its driver
  via its onboard HAT EEPROM.
- **Real-time audio tuning**: reserves CPU cores 2–3 (`isolcpus=2,3 irqaffinity=0,1`), enables
  `threadirqs`, moves `journald` to RAM, and sets the performance governor via `antinode-rt.service`.
- **Services installed & enabled automatically**:
  - `antinode-remote.service` — Studio Web UI (port 80 / 8080), HTTP control/measurement API,
    CamillaDSP supervisor, volume knob, Home Assistant MQTT bridge
  - `antinode-tee.service` — Single-reader loopback fan-out (`linux/antinode-tee.c`) for streaming
    inputs + live meters
  - `antinode-display.service` — 60 fps DRM/KMS + OpenGL ES Touch Display 2 renderer (installed
    automatically when a display is present)
  - `antinode-bluealsa-aplay.service` & `antinode-btagent.service` — Bluetooth A2DP sink
  - `antinode-upnp.service` — UPnP/DLNA renderer
  - `shairport-sync` — AirPlay receiver

---

## Analog Direct & Buffer Floor (Managed Automatically)

When you select the RASPIAUDIO 8xIN + 8xOUT (which appears in ALSA as `hw:sndrpihifiberry` /
`HiFiBerry DAC8xADC8x`) or any shared-crystal full-duplex card as both your Capture Input and
Playback Device in **System Setup** and click **Save & Apply**, Antinode automatically enables
**Analog Direct** mode and enforces the hardware buffer floor:

- **Single-crystal direct path + live tap**: `antinode-tee` pipes `hw:sndrpihifiberry` directly
  into CamillaDSP's `Stdin` (`enable_rate_adjust: false`, no resampler, zero extra loopback hops in
  the audio path) while writing a non-blocking copy to the bus so the 7-inch touch screen and Studio
  Web UI spectrum stay live at all times.
- **Buffer floor (`chunksize: 512`, `MIN_CHUNK = 512`)**: Enforced in `src/corrector/direct.py`. On
  the Pi 5 RP1 DW-I2S bus with the DAC8x's four TDM stereo DACs, `chunksize` below `512`
  (`period_size <= 128`) can slip channel slots on stream reopen — sending front audio to the rear
  speakers while ALSA and CamillaDSP counters still report zero xruns.
- **Optional automatic width-profile switching**: You can optionally map stereo (`2.0`/`2.1`) vs.
  surround (`5.1`/`7.1`) programme widths to different profiles via `/api/mode` (persisted in
  `~/.corrector/mode.json`).

---

## Touch Display 2

`antinode-display` renders straight to the 720×1280 portrait panel rotated to **1280×720
landscape** via DRM/KMS + OpenGL ES at 60 fps (~4–7% of one Pi 5 core), with no X11, Wayland, or
browser. It is strictly read-only against the audio service so interacting with the screen can
never alter playback.

- **Swipe** to cycle modes: `COMPACT`, `BRIDGE`, `LAB`, `NOW PLAYING`, `SPOTLIGHT`, `STAGE`, `HAZE`.
- **Tap** a panel in `COMPACT` to enlarge it in `SPOTLIGHT`.
- **Screenshot**: `kill -USR1 $(pidof antinode-display)` writes `/dev/shm/antinode-display.ppm`.

---

## Optional: TOSLINK Optical / Pico Input

If you prefer an optical S/PDIF input instead of an HDMI audio extractor (or want the display's
live spectrum/waterfall fed from the TV's optical copy while analog direct plays the speakers), see
the standalone optical hardware notes:

- [docs/toslink-hardware.md](toslink-hardware.md) — RP1 PIO / Pico biphase-mark optical receiver
- [docs/toslink-parts.md](toslink-parts.md) — Parts list for the optical receiver board
