# Antinode User Guide

A practical, step-by-step manual for building the Raspberry Pi appliance, wiring your speakers and
channels, measuring your room with a calibrated microphone, generating correction profiles, and
using the Studio UI and 7-inch touch screen day to day.

> For the full hardware bill of materials and boot config see [docs/hardware.md](hardware.md).  
> For the DSP math and psychoacoustic details see [docs/algorithm.md](algorithm.md).

---

## 1. Putting Together the Raspberry Pi Appliance

### Hardware assembly (reference 7.1 / 6.1 build)

1. **Mount the active cooler** onto the Raspberry Pi 5.
2. **Mount the [RASPIAUDIO 8xIN + 8xOUT](https://raspiaudio.com/product/8xin8xout/) HAT** onto the
   40-pin GPIO header:
   - Provides 8 analog inputs and 8 analog outputs sharing **one crystal clock** (zero resampling,
     ~16–20 ms end-to-end latency for movies/TV). Uses the standard Linux `hifiberry-dac8x` driver
     via its onboard HAT EEPROM, so it appears in ALSA as `hw:sndrpihifiberry` (`HiFiBerry DAC8xADC8x`).
   - The 4 stereo 3.5 mm output jacks map cleanly to 8 channels:
     - **Port 1 L / R** → channels `0 / 1` (typically `FL` / `FR`)
     - **Port 2 L / R** → channels `2 / 3` (typically `C` / `SUB`)
     - **Port 3 L / R** → channels `4 / 5` (typically `RL` / `RR`)
     - **Port 4 L / R** → channels `6 / 7` (typically `SL` / `SR`)
3. **Mount into the enclosure & connect the 7-inch display**:
   - The reference build uses the **[KKSB Display Stand for Pi 5 + Touch Display 2 (HAT Case)](https://kksb-cases.com/collections/raspberry-pi/products/kksb-display-stand-for-raspberry-pi-5-touch-display-v2-with-case-for-hats)**, which cleanly houses the Pi 5, RASPIAUDIO 8xIN+8xOUT HAT, and 7-inch Raspberry Pi Touch Display 2 (connected via its DSI ribbon cable and 5 V power jumper) in a single tidy stand.
4. **Wire your sources & amplifiers**:
   - *TV / Movies (recommended)*: Place a **7.1 HDMI audio extractor** between your **Apple TV** (or console / Blu-ray) and the TV — HDMI out goes to the TV for picture, and the extractor's 8 analog outputs feed the RASPIAUDIO 8xIN inputs directly (bypassing the TV's ~165 ms optical delay).
   - *Music*: AirPlay, Bluetooth (A2DP), and UPnP/DLNA work over the network with no extra wiring.
   - *Speakers & amp*: Connect 8xOUT Ports 1–4 to your power amplifiers or active speakers — even an inexpensive **used surround AVR** (such as a ~40 € Onkyo with multi-channel analog inputs) works great as a pure multi-channel power amp behind Antinode.
   - *Optional*: Plug in a USB HID volume knob for tactile master volume control.
5. **Power & network**: Connect Ethernet (recommended for rock-solid reliability) or Wi-Fi, and
   power the Pi 5 with the official 27 W USB-C PSU.

### Installing Antinode (1-line install)

1. Flash **Raspberry Pi OS Lite (64-bit)** to a microSD card using **Raspberry Pi Imager**.
   - In Imager's *OS Customisation* settings, set the hostname to **`antinode`**, enable **SSH**,
     and enter your Wi-Fi credentials if not using Ethernet.
2. Boot the Pi, SSH into it (`ssh <user>@antinode.local`), and run:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/sulkaharo/Antinode/main/linux/install-pi.sh | bash
   ```

   This automatically configures the Pi end-to-end: boot config (audio, Touch Display 2, and
   detected 8xIN+8xOUT / DAC8x HATs), CPU core isolation & real-time tuning, Python via `uv`,
   CamillaDSP, `antinode-tee`, AirPlay/Bluetooth/UPnP, the 7-inch touch screen renderer, the Studio
   Web UI, self-signed HTTPS (`openssl` on port 443), and all system services (ports 80, 443, and 8080).
3. Reboot once (`sudo reboot`) so the boot and CPU-isolation settings take effect.
4. Open **`https://antinode.local`** (recommended — HTTPS is required for Browser Mic
   calibration; accept the local self-signed certificate once) or **`http://antinode.local`**
   in any browser on your phone, tablet, Mac, or PC.

---

## 2. Setting Up Your Speakers & Channels (`System Setup`)

On a fresh install with no speakers configured yet, Antinode automatically guides you to
**System Setup** (always accessible anytime via the top-right **`System Setup`** button). You only
need to configure this once.

![Antinode System Setup — Visual Patchbay](screens/ui-setup.png)

### Step-by-step channel setup

1. **Choose your Speaker Layout**:
   - Click a preset pill at the top: `2.0`, `2.1`, `3.1`, `4.0`, `4.1`, `5.1`, or `7.1` (or click
     **`+ Add`** to create a custom channel).
   - **No physical center speaker?** Pick **`7.1`** (or `5.1`) and switch **`Phantom Center`**
     **ON**. Antinode unplugs the physical center speaker and automatically routes `IN 2 (C)` into
     `FL` and `FR` at `-3 dB` (equal power).
2. **Set Crossover & Bass Management** *(if you have a subwoofer)*:
   - Set the **`LR4 XO`** slider (typically `80 Hz` for bookshelf/satellite speakers).
   - Click **`Bass → Sub`** to route low frequencies from all full-range channels into your
     subwoofer while keeping LFE at `+10 dB`.
3. **Select Capture Input & Program Format**:
   - Pick your primary **Capture Input** (e.g. `HiFiBerry DAC8xADC8x` for HDMI analog direct,
     `TOSLINK (optical)`, or `AirPlay`) and **Program Format** (`2.0`, `5.1`, `7.1`).
   - Note: AirPlay, Bluetooth, and UPnP automatically take over when you stream to them and hand
     the room back when you stop.
4. **Verify wiring in the Visual Patchbay** *(or switch to **Matrix** view)*:
   - The 3 columns show **`Inputs`** → **`Logical Channels`** → **`DAC Outputs`**.
   - Click any **Logical Channel** (e.g. `FL`, `SUB`, `SR`) to highlight its input cables (gold)
     and physical output cable (blue), and open its **Channel Strip** inspector on the right:
     - Click any **Input** on the left to patch/unpatch it, and adjust its gain in **Patched
       Inputs**.
     - Click any **DAC Output** (`Port 1 L` – `Port 4 R`) on the right (or use the **Physical DAC
       Output** dropdown) to assign the physical jack.
     - Click **`Test`** to play a short test tone on that speaker to confirm your physical cables
       match the screen.
     - Set manual **Trim (dB)** or **Delay (ms)** if needed.
5. **Save & Apply**:
   - All edits stay as a safe local draft so an accidental click can never disrupt a live stereo.
   - Click **`Save & Apply`** in the bottom bar to push the routing to the engine (or **`Discard`**
     to revert).

---

## 3. Measuring Your Room (`Calibrate → Measurements`)

You can plug your calibrated USB microphone (e.g. **miniDSP UMIK-1**) into **either**:
- **Your laptop / phone (`Browser Mic`, recommended)** — open **`https://antinode.local`**, plug
  the mic into your laptop at the listening seat (no long USB cable back to the Pi needed), and
  select **Browser Mic**.
- **The Raspberry Pi directly (`Engine Mic`)** — plug the mic into any USB port on the Pi and
  select **Engine Mic**.

### Before you sweep
- Mount the mic on a stand/tripod at **seated ear height** at your main listening position.
- Point the mic **straight up at the ceiling** (and use the manufacturer's **90° calibration
  file**, e.g. `*_90deg.txt`).
- Set the system volume to a comfortable, moderate level (~75–80 dB SPL — loud enough to sit well
  above room noise, not loud enough to strain speakers).
- Keep the room quiet (turn off fans/AC if possible).

### Capturing the measurement
1. Open **Calibrate → Measurements** and choose **Browser Mic** or **Engine Mic**.
2. Click **`Refresh Mics`** and select your calibrated USB mic (UMIK mics are sorted to the top
   with a `★`).
3. Click **`Upload`** next to **Mic Calibration (.txt)** and choose your mic's calibration file —
   it uploads straight to the Pi (`~/.corrector/mic-cal/`) and is automatically applied to all
   designs and verifications.
4. Click **`Level Check`** first (required before sweeping — this protects your speakers from
   uncalibrated full-volume sweeps):
   - Antinode plays band-limited pink-noise bursts across every speaker, automatically stepping
     up in `+6 dB` increments until every speaker clears 12 dB SNR above the room's noise floor.
   - It computes role-separated per-speaker trims (keeping mains and subwoofer in their own bands),
     saves them to your routing, and sets a safe calibrated sweep level (`Sweep: -XX dBFS`).
5. Choose **Seats** (`5` recommended for multi-seat averaging and low-frequency mode control; `1`
   for a quick single-seat check) and **Sweep** length (`4s` is the sweet spot).
6. Click **`Capture Position 1`**:
   - Antinode pauses normal playback, sweeps each configured speaker through the Pi's clock, and
     lights up position **1** on the seat map.
   - Move the mic ~40 cm to each remaining seat position (**2–5**) and repeat.
7. Enter a descriptive name (e.g. `Living Room 7.1`) and click **`Save`**.

### Reading the Room Diagnosis

![Antinode Calibrate — Measurements & Room Diagnosis](screens/ui-calibrate.png)

Select any saved measurement to inspect its multi-channel **Measured Room Response** and **Room
Diagnosis** list underneath:
- Findings are ordered worst-first with color-coded severity badges (`SEVERE`, `MODERATE`,
  `MINOR`, `GOOD`).
- **Click any finding** to expand:
  - **What this means**: plain-language explanation of the acoustic issue (e.g. a 49 Hz room mode,
    long modal ringing, an early side-wall reflection, a bass cancellation null, or polarity).
  - **What you can do**: concrete advice on what room placement/treatment can fix vs. what DSP
    correction will handle.

### Visualising Acoustic Treatment Spots (`Room` tab)

![Antinode Room — Interactive Acoustic Planner & Reflection Visualizer](screens/ui-room.png)

Open the **Room** tab to map your measured findings onto a 2D floor plan of your room:
1. **Pick a profile or measurement**: Antinode automatically loads that profile’s speaker set
   (`FL`, `FR`, `C`, `LFE`/`SUB`, `RL`, `RR`, `SL`, `SR`) and matches its impulse responses.
2. **Enter your room dimensions (`cm` or `in`)**: Type `Width × Depth × Ceiling`, or drag walls and
   corners directly (check **Custom shape** for L-shaped or irregular rooms, and click any wall to
   mark windows, doors, or open archways).
3. **Place speakers, `MIC 1`, and furniture**: Drag pieces on the floor plan or select any item to
   nudge it with **Arrow keys** (`Shift + Arrow` for 10× steps) or type exact distances from the
   nearest two walls. Add sofas, rugs, coffee tables, bookshelves, fireplaces/columns, or custom
   boxes/cylinders from **`+ Add Piece`**.
4. **Inspect where dampening helps most**:
   - **Reflections**: Draws the exact speaker → wall/object → `MIC 1` bounce rays matched against
     your measured impulse-response peaks (with fit accuracy in cm).
   - **Bass Modes**: Overlays a 2D pressure heatmap inside your room shape (bending around
     floor-to-ceiling obstacles like fireplaces/columns) matched to measured modal peaks and decay.
   - **Measured Ellipses**: Draws constant-delay ellipses from the measurement to visually verify
     wall and speaker placement.
5. **Track physical improvements with versioned measurements**: After hanging panels or moving
   speakers, save a new capture in **Calibrate** as **New revision of…** (`v2`, `v3`…) with a short
   note. Existing profiles stay safely pinned to the measurement that built them (with a 1-click
   **Redesign** prompt when you’re ready), and in the **Room** tab you can select **`Compare`** to
   see before/after dB and decay deltas and green **`✓`** badges on resolved hotspots.

---

## 4. Generating & Auto-Tuning a Correction Profile (`Calibrate → Generate`)

1. Open **Calibrate → Generate**.
2. **01 · Source Measurement**: pick the measurement you just saved.
3. **02 · Target Curve**: pick the tonal balance you prefer (the target curve previews live on the
   chart):
   - **`Vocal clarity`** / **`Harman`** / **`B&K`**: natural, slightly warm downward in-room tilt
     (great starting points for most living rooms).
   - **`Gentle tilt`** / **`Flat`**: neutral studio reference.
   - **`Warm`** / **`Bass boost`** / **`V-shape`** / **`Loudness`**: fuller bass/treble curves.
4. **Strength & Max Boost**:
   - **Strength (`100%`)**: how closely the filter pulls the room toward the target curve. Lower
     slightly (`75–85%`) if you prefer a lighter touch.
   - **Max Boost (`+6.0 dB`)**: caps how much gain the filter may add in dips so amplifiers and
     woofers are never overdriven.
5. **03 · Profile Name**: pre-filled automatically as `<measurement> (<target>)` (e.g.
   `7.1 (Vocal clarity)`), or type any name you like (leave blank for preview-only without saving).
6. **Advanced realization** *(optional — defaults are optimal for 99% of rooms)*:
   - **`Fixed-Pole Parallel (0 ms)`** *(default)*: zero filter latency — ideal for movies/TV lip
     sync while still delivering full magnitude, CAP modal decay, and subwoofer crossover alignment.
   - **`Mixed-Phase FIR (22 ms)`**: classic linear/excess-phase FIR convolution.
7. Click **`Design & Save Profile`**:
   - A live progress bar tracks each stage (CAP room modes → parallel multicore channel design →
     L–C–R / surround pair & crossover phase alignment → saving; ~10 s for 7.1 on a Pi 5).
8. **Closed-Loop Auto-Tune** *(recommended)*:
   - Leave your mic at the main listening position and click **`Auto-Tune`** (choose **Browser
     Mic** or **Engine Mic** right next to the button).
   - Antinode sweeps every speaker **plus the full-system Acoustic Sum** through the active
     correction, plots the **Verified Full System (Mains + Sub)** curve (green) directly against
     your target, automatically refines both the mains residual (seat-weighted so multi-seat
     captures never overfit one chair) and the subwoofer-to-mains bass balance, reloads the Pi, and
     re-verifies up to 3 passes — stopping automatically on convergence (`< 0.15 dB`) or reverting
     to the best pass if a pass ever regresses.
   - A green **`Saved & Active: '<name>'`** badge confirms the final profile is saved and playing.
   - You can also click **`Verify Only`** anytime to measure the running profile without modifying
     it.
9. Open **Calibrate → Library** anytime to inspect a profile's **Room Response** (including its
   saved **Verified Full System** curve), solo individual speakers on the **Per-Channel Correction
   Filters (Parallel Bank + CAP Modes)** chart, view per-speaker alignment delays and CAP modal
   counts, or delete unused profiles.

---

## 5. Daily Listening (`Playback`)

Once configured and calibrated, Antinode opens straight into **Playback** — a calm, uncluttered
daily control surface.

![Antinode Playback](screens/ui-playback.png)

- **Filter Slots (`01`–`06`)**: click any card to hot-swap profiles cleanly while music or a movie
  is playing (e.g. switching between `Vocal clarity` and `Warm` targets).
- **Signal Path**:
  - **`Corrected`**: room correction filters engaged (green LED).
  - **`Bypass`**: raw uncorrected passthrough for instant A/B auditioning (amber LED).
  - **`Standby`**: halts audio output.
  - The badge beside the profile name (e.g. `2.1 · 2.0`) shows what the programme is currently
    driving — stereo music automatically narrows a 7.1 system to `2.1` so unused surrounds stay
    quiet, and surround movies engage all speakers.
- **Master Output**: drag the brass fader, click **`0 dB`**, or toggle **Mute**. The fader stays
  continuously synced with the Pi's physical volume knob.
- **Real-Time Analyzer**: click **Expand / Collapse** to view live Input RMS, Output Peak, and
  spectrum.

---

## 6. Using the 7-Inch Touch Screen

The Raspberry Pi Touch Display 2 runs a dedicated native C/OpenGL ES renderer (`antinode-display`)
at 60 fps directly over DRM/KMS — no browser, no desktop environment, ~4–8% of one CPU core.

![The appliance's screen, COMPACT mode](screens/panel-compact.png)

### Gestures & views
- **Swipe left / right** to cycle through views:
  - **COMPACT**: active source, profile, volume, and all live analysers side by side.
  - **BRIDGE**: two large classic analog VU meters (input and output), readable across the room.
  - **LAB**: live spectrum, waterfall, spectrogram, and stereo goniometer.
  - **NOW PLAYING**: clean status view — source, active profile, speaker width (`driving 2.1 of
    6.1`), volume, and any system alert.
  - **STAGE**: top-down room map showing each speaker lit by its live output level and ITU-R
    BS.1770 energy balance.
  - **HAZE**: radial per-channel spectrum wedges positioned around the room.
  - **ROOM**: 3D room view with per-speaker frequency bands and acoustic ripples.
- **Tap any analyser panel** to enlarge it full-screen (**SPOTLIGHT**); tap again to return.
- **Read-only by design**: touching the display only changes what you are looking at — it can never
  accidentally mute, stop, or alter your playback or routing.
- **Auto-dim & sleep**: dims after 1 minute of silence and turns the backlight off after 15
  minutes. Touching the screen, turning the volume knob, or starting music wakes it immediately.

---

## 7. Optional Mac & Windows Apps + Quick Troubleshooting

### Optional native desktop apps
You don't need a desktop app to use the Pi — any browser at `http://antinode.local` has the full
Studio UI. If you also want a standalone native window on macOS or Windows (for local desktop
playback or as a Dock/Taskbar icon):
- **macOS**: run `python3 install.py && ./macos/build_app.sh` to create **`Antinode.app`**
  (drag to `/Applications` or your Dock).
- **Windows**: run `windows\bootstrap.cmd` then `.venv\Scripts\python.exe -m corrector.desktop .`
  to create **`Antinode.lnk`**, or run `windows\build_web_exe.cmd` to freeze a standalone
  `Antinode.exe`.

### Troubleshooting
- **Can't open `http://antinode.local`?**
  - Try the Pi's IP address directly (e.g. `http://<pi-ip>` or `http://<pi-ip>:8080`), or click
    **`SCAN LAN`** in the top-right target engine switcher.
  - Prefer Ethernet over Wi-Fi if your router isolates mDNS or if Pi Wi-Fi power-save drops idle
    connections.
- **No sound after setup?**
  - Open **System Setup**, verify every speaker is mapped to a valid DAC Port (`Port 1 L`–`Port 4
    R`), click **`Test`** on a speaker, and ensure you clicked **`Save & Apply`**.
  - Check **Playback** is in **`Corrected`** or **`Bypass`** (not `Standby`) and Master Output is
    not muted or at `-60 dB`.
- **Inspecting Pi service logs over SSH**:
  ```bash
  journalctl -u antinode-remote -f     # audio engine, routing, web UI
  journalctl -u antinode-display -f    # 7-inch touch screen renderer
  ```

---

## 8. Using an AI Agent with Antinode (MCP)

Antinode includes a built-in, strictly **read-only** Model Context Protocol (MCP) server so you can
point an AI assistant at your system to explain metrics, troubleshoot routing or signal-path issues,
review measurements, and guide you through the Studio UI without any risk of playing loud sweeps or
altering live playback.

- **Streamable HTTP**: connect your MCP client to `http://antinode.local:8080/mcp` (Raspberry Pi
  appliance) or `http://127.0.0.1:8765/mcp` (local Studio app).
- **Stdio**: run `corrector mcp --target antinode.local:8080` (or `corrector mcp` for local use).

See [docs/mcp.md](mcp.md) for the full list of tools, navigation guides, and client config
examples.
