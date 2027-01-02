![Antinode — room correction](docs/antinode-logo.svg)

# Antinode

**DIY mixed-phase room correction, and the appliance that plays it.** Measure your room with a
UMIK-1 (or any calibrated mic), design FIR correction toward a psychoacoustic target on your
Mac or PC, and play it on a Raspberry Pi that sits in the rack — AirPlay, Bluetooth, UPnP, the
TV's optical output or an HDMI audio extractor in, up to eight corrected outputs out, through
[CamillaDSP](https://github.com/HEnquist/camilladsp).

> Named for the *antinode* — the pressure hotspot of a standing wave, exactly the
> room resonances this tool measures and tames. (The Python package is `corrector`.)

It goes past ordinary magnitude EQ: bounded **excess-phase** correction to tighten
group delay, **common-pole modal-decay control** to shorten ringing (not just
flatten peaks), and **mode-classified low-frequency control** that identifies how each
loudspeaker couples to each room mode and drives them so the worst modes are not
excited in the first place — rather than fitting a set of measured seats.

### Watch

| How room correction works (9 min explainer) | Appliance & visualiser demo |
|---|---|
| [![Why music sounds different in every room, and how Antinode corrects for yours](https://img.youtube.com/vi/9yl6jpDeHQQ/maxresdefault.jpg)](https://youtu.be/9yl6jpDeHQQ) | [![Antinode live surround and touch-screen demo](https://img.youtube.com/vi/Z49sfZPtc1w/maxresdefault.jpg)](https://youtu.be/Z49sfZPtc1w) |
| Standing waves, phase, booming bass, multi-seat measurement, and before/after listening from a real living room (headphones help). | The 7-inch touch screen and 3D room visualisers responding in real time to multichannel audio. |

![The appliance's screen, COMPACT mode](docs/screens/panel-compact.png)

*The appliance's own screen, captured from its framebuffer: what is playing and through what on
the left, the input and output meters and four live analysers on the right.*

---

## Where it is today

The reference system is a **Raspberry Pi 5** with a **HiFiBerry DAC8x/ADC8x** (eight outputs,
eight inputs, one crystal), a 7-inch **Raspberry Pi Touch Display 2**, a **7.1 HDMI audio
extractor** feeding the ADC ("analog direct"), and an optional USB volume knob. It plays a 5.1/7.1
correction around the clock at **16 ms end-to-end latency**, resumes on boot, and is controlled
from any browser at `http://antinode.local`.

- **[Interactive Visual Tour](https://antinode.sulka.net/tour.html)** — click-through walkthrough of every screen in Antinode (Setup patchbay, Calibrate, Room acoustic planner, Playback, and the 60 fps Pi touch screen).
- **[User Guide](docs/user-guide.md)** — step-by-step manual: assembling the Pi, 1-line install, channel patchbay setup, USB mic measurement, profile generation, and using the touch screen.
- **[Hardware Guide](docs/hardware.md)** — full bill of materials, wiring, boot config, and optional TOSLINK/Pico optical input.
- **[Algorithm Guide](docs/algorithm.md)** — DSP math, psychoacoustic regularisation, modal damping, and phase alignment.
- **[MCP Server Guide](docs/mcp.md)** — point an AI assistant at Antinode (`http://antinode.local:8080/mcp` or `corrector mcp`) for read-only inspection, diagnostics, and guided setup.

| | |
|---|---|
| **Inputs** | AirPlay, Bluetooth (A2DP), UPnP/DLNA, TOSLINK optical with AC-3 5.1 decoding, and HDMI through an audio extractor into the ADC ("analog direct"). The appliance decides which is playing; `/agent/sources` says which, and why. |
| **Outputs** | Up to eight corrected channels from one card — bass management, crossovers, per-channel level and delay. A surround source uses every channel the routing has; a stereo source plays on the front pair with the subwoofer derived from it, and the screen says so ("driving 2.1 of 6.1"). |
| **Latency** | **16 ms** end to end in analog direct; **42 ms** on the optical input. See [lip sync](#lip-sync-and-why-there-are-two-hdmi-paths) for why both exist. |
| **Control** | The built-in Studio Web UI (`http://antinode.local`, works in any browser on phone, tablet, Mac, or PC — including full USB mic measurement, calibration, and routing), optional native Mac/Windows desktop launcher, a physical knob, Home Assistant over MQTT, the touch screen, and a read-only [MCP server](docs/mcp.md) (`/mcp` or `corrector mcp`) for AI assistants. |
| **Platform** | macOS is developed and used daily; the Pi appliance runs continuously. Windows and Linux desktop code paths are covered by tests but **have not been run on real hardware** — expect rough edges, and please report them. |

---

## The appliance's screen

A C program drawing straight to the display over DRM/KMS and OpenGL ES — no desktop session, no
browser, no Python in the rendering path — at 60 fps for 4 to 8% of one core, depending on the view. It reads everything
it shows from the appliance and writes nothing back, so looking at it can never change what the
room is playing. Swipe to change mode; tap a panel to enlarge it.

| | |
|---|---|
| ![BRIDGE](docs/screens/panel-bridge.png) | ![LAB](docs/screens/panel-lab.png) |
| **BRIDGE** — two analog VU meters, input and output, readable across the room. | **LAB** — live spectrum, waterfall, spectrogram and goniometer, with slim meters. |
| ![NOW PLAYING](docs/screens/panel-nowplaying.png) | ![SPOTLIGHT](docs/screens/panel-spotlight.png) |
| **NOW PLAYING** — the source and why it won, the profile, what is being driven against what the routing has, the volume, and one line when something is wrong. | **SPOTLIGHT** — any one analyser, full screen. |
| ![STAGE](docs/screens/panel-stage.png) | ![HAZE](docs/screens/panel-haze.png) |
| **STAGE** — the room from above: every speaker at its position, lit by its own output level, with a level polygon, a dot for where the mix's energy points (weighted per ITU-R BS.1770), and dialogue measured against ambience. Speakers the programme is not driving are drawn as outlines. | **HAZE** — each programme channel's spectrum as a wedge, bass at the centre and treble at the edge, with the room's speakers marked around it. |
| ![ROOM](docs/screens/panel-room.png) | |
| **ROOM** — the room in 3D: each speaker a column of bands at its own output level, sending ripples across a floor of dots, with STAGE's polygon and dot laid on it. The levels are measured per speaker; the split between bands is the programme's. | |

Plus **COMPACT** (at the top of this page), which puts NOW PLAYING's facts beside all six
instruments. With nothing playing it dims after a minute and goes dark after fifteen — the
backlight off and its data stream closed, so a dark screen costs nothing. A touch, the knob, or
sound coming back wakes it.

The analysers draw exactly what the desktop's do — the colour scales, the scroll rate and the VU
scale are one set of numbers (`src/corrector/display_constants.py`) that the C renderer reads as a
generated header, and a test fails if the two drift apart. Details:
[docs/display-plan.md](docs/display-plan.md).

To capture it, send the renderer `SIGUSR1`; it writes one frame to `/dev/shm`:

```bash
ssh antinode.local 'kill -USR1 $(systemctl show -p MainPID --value antinode-display)'
```

---

## Lip sync, and why there are two HDMI paths

For a film the sound has to arrive with the picture, and a room-correction box sits in the
middle. Measured on this system:

- **The TV's optical output runs 165 ms behind the programme** — measured by feeding the same
  programme in twice, through the TV's optical output and through an HDMI audio extractor, and
  cross-correlating on one clock (`scripts/tv-delay.py`, repeatable to 0.6 ms).
- On the **optical path**, the appliance's own chain went from 178 ms to **42 ms** — a
  block-at-a-time AC-3 decoder and buffers sized to what was measured rather than comfortable.
  Measured at the seat with a camera, that left the appliance 13% of the total error; the TV is
  the rest.
- **Analog direct** takes the TV out of the path altogether. An HDMI audio extractor sits before
  the TV, its analog outputs feed the ADC, and the engine captures the same card it plays on —
  one crystal from input to output, so there is nothing to resample and no drift to track. The
  chain is **16 ms**.

In analog direct the screen's analysers follow the TV's optical copy of the programme, 165 ms
behind the sound. That is deliberate: lip sync first, graphs second. The meters follow the engine.

---

## The Studio Web & Desktop UI

Served directly from the Pi at **`http://antinode.local`** (works in any browser on phone, tablet,
Mac, or PC) and also available as a native macOS (`Antinode.app`) or Windows (`Antinode.exe` /
`Antinode.lnk`) window via `pywebview`. Four cleanly separated views match how often each is used:

![Antinode Playback](docs/screens/ui-playback.png)

* **Playback** (daily use) — 1-click numbered filter slots, `Corrected` / `Bypass` / `Standby`
  transport, Master Output fader synced with the Pi's physical knob, and a collapsible real-time
  analyzer.

![Antinode System Setup — Visual Patchbay](docs/screens/ui-setup.png)

* **System Setup** (configure once) — visual 3-column node patchbay (`Inputs -> Logical Channels ->
  DAC Outputs`) plus 1-click Matrix Grid view, layout presets (`2.0`–`7.1` with `Phantom Center`
  and `Bass -> Sub`), per-channel trim/delay/test tone, and an explicit `Save & Apply` safety bar.

![Antinode Calibrate — Measurements & Room Diagnosis](docs/screens/ui-calibrate.png)

* **Calibrate** (measure & design) — plug a calibrated USB mic (e.g. UMIK-1) straight into the Pi,
  upload your `.txt` calibration file from the browser, sweep 1/3/5 seats, save versioned
  measurement revisions, inspect clickable Room Diagnosis findings (*What this means* + *What you
  can do*), and generate or manage profiles.

![Antinode Room — Interactive Acoustic Planner & Reflection Visualizer](docs/screens/ui-room.png)

* **Room** (physical acoustics & treatment) — model your room to tape-measure precision (`cm` /
  `in`), automatically load each profile’s speaker set, place furniture and architectural features
  (sofas, rugs, coffee tables, bookshelves, fireplaces/columns, windows, and openings), and match
  measured impulse-response reflections, SBIR nulls, and 2D bass modes directly onto the floor plan.
  Hover or click any ranked **Where Dampening Helps Most** card to spotlight reflection bounce
  rays, measured ellipses, or the 2D modal pressure heatmap, and compare versioned measurements
  (`v1 → v2`) before and after adding physical treatment.

---

## What the correction actually does

The pipeline is deliberately more than "invert the magnitude":

1. **Frequency-dependent windowing** — a long analysis window in the bass (for
   modal resolution) shortening toward HF (to reject the noisy decay tail), then
   power-averaged across all measured seats → a spatially robust source magnitude.
2. **Regularised minimum-phase inversion** (Tikhonov/Kirkeby, `G = T·M/(M²+β)`)
   toward the target, where the regularisation `β(f)` is driven by inter-seat
   variance and excursion limits — so it refuses to fill un-fillable nulls and
   backs off where seats disagree.
3. **Bounded excess-phase correction** — a coherence-weighted all-pass stage that
   tightens group delay without audible pre-ringing (only the invertible part of
   the excess phase is ever touched; cf. Neely & Allen 1979).
4. **Common-pole modal decay control** — pooled multi-position AR pole estimation
   with measured T20 decay, applied as a minimum-phase radius-reduction cascade
   that *shortens the ring* rather than only lowering the peak
   (Mäkivirta / Karjalainen / Välimäki modal equalisation, adapted here).
5. **Mode-classified low-frequency control** — a mode's coupling *direction* across
   the loudspeakers is independent of microphone position, so it can be measured from
   very few seats. Driving the sources orthogonally to that direction leaves the mode
   unexcited *everywhere in the room* rather than only where you measured; modal
   amplitudes are then shaped by audibility, ranked using level-controlled decay
   thresholds (Fazenda, Stephenson & Goldberg, *JASA* 137(3), 2015). Modes a stereo
   pair provably cannot cancel are reported as placement advice instead — moving a
   loudspeaker 30 cm can do what no filter will. The lineage is identification-based
   active noise control (Nelson & Elliott), not multi-position error fitting.

The correction is minimum-phase (and supports a **0 ms fixed-pole parallel** realization alongside
partitioned-convolution FIR), so in CamillaDSP the filter's latency is the chunk size, not the tap
count.

Targets ship as selectable in-room curves — Flat, gentle-tilt, open-baffle, and
several preference/psychoacoustic curves (vocal clarity, warm, V-shape, bass
boost, loudness) — each a tilt above a pivot plus optional shelves and a presence
bell.

For the full mathematical and psychoacoustic breakdown — including physics-derived $T_{60}$/ERB
smoothing, fixed-pole parallel regularisation (`roex` boost cap, asymmetric peak/dip IRLS, tilt
anchor, $1/f^2$ excursion penalty), multichannel L–C–R timbre matching, ITD-band all-pass phase
alignment, and freedom-to-operate notes — see **[docs/algorithm.md](docs/algorithm.md)**.

---

## Requirements

- A **measurement microphone** and its calibration file. A UMIK-1 works well.
- For desktop playback, a way for the correction to *hear* your music — see [loopback audio](#loopback-audio-the-one-manual-step). The appliance needs none of this; its inputs are built in.
- Everything else — Python, the [CamillaDSP](https://github.com/HEnquist/camilladsp) audio engine (GPLv3, not bundled) — is fetched by the installer.

## Install on Raspberry Pi (1-Line Appliance Install — Recommended)

Flash **Raspberry Pi OS Lite (64-bit)** using Raspberry Pi Imager (configure Wi-Fi/SSH and hostname `antinode` in Imager), SSH into the Pi, and run:

```bash
curl -fsSL https://raw.githubusercontent.com/sulkaharo/Antinode/main/linux/install-pi.sh | bash
```

This clones the repo, builds the Studio Web UI (`ui/dist`), installs Python via `uv`, fetches CamillaDSP, compiles `antinode-tee`, configures the audio loopback bus, and enables `antinode-remote.service` on port 80 & 8080.

Once finished, open **`http://antinode.local`** (or `http://<pi-ip>:8080`) in any browser:
1. **System Setup** — map your inputs and physical DAC outputs in the visual node patchbay (e.g. `7.1` + `Phantom Center` + `Bass → Sub`).
2. **Calibrate → Measurements** — plug a calibrated USB mic (e.g. UMIK-1) straight into the Pi, upload your `.txt` calibration file, and sweep 1, 3, or 5 seat positions.
3. **Calibrate → Generate** — pick a target curve, inspect Before/After & Room Diagnosis findings, and save the profile.
4. **Playback** — switch filter slots, adjust volume, or toggle Bypass/Corrected from any device on your network.

---

## Install on Desktop (Optional: macOS / Windows / Linux)

If you want to run Antinode directly on a Mac, Windows PC, or Linux desktop (or control a Pi from a native desktop window):

### macOS

```bash
git clone https://github.com/sulkaharo/Antinode.git antinode && cd antinode
python3 install.py
./macos/build_app.sh
```

Creates **`Antinode.app`** — a native macOS window (`pywebview` / WKWebView) with the Antinode icon. Double-click it, or drag it to `/Applications` or the Dock.

### Windows

**Source install & native shortcut:**

```cmd
git clone https://github.com/sulkaharo/Antinode.git antinode
cd antinode
windows\bootstrap.cmd
.venv\Scripts\python.exe -m corrector.desktop --web .
```

Creates **`Antinode.lnk`** with the Antinode icon targeting `pythonw.exe` (no console window).

**Standalone `.exe` (optional):** build on Windows with **`windows\build_web_exe.cmd`** (outputs `dist\Antinode\Antinode.exe`, bundling the Studio UI and Edge WebView2; CamillaDSP is downloaded into `%USERPROFILE%\.corrector\bin` on first run to respect GPLv3 vs Apache-2.0). *(Automated Windows GitHub Actions builds are disabled by default to avoid burning paid runner minutes; trigger `windows-exe` manually if needed.)*

### Linux

```bash
git clone <your-fork-url> antinode && cd antinode && ./linux/bootstrap.sh
```

Installs a **desktop entry** into `~/.local/share/applications/` with themed icons, so Antinode appears in your applications menu straight away. On Debian/Ubuntu you may also need `apt install python3-dev libportaudio2 libsndfile1`.

### If you already have Python 3.11+

```bash
python3 install.py
```

Same thing, skipping the uv bootstrap. Set `ANTINODE_NO_UV=1` to force plain `venv` + `pip`, or `ANTINODE_HEADLESS=1` to skip the desktop GUI.

Re-run the installer after a `git pull`; it's idempotent. The audio engine lands in `~/.corrector/bin/` — no administrator rights are needed on any platform.

## Loopback audio: the one manual step

This is for playing through the correction **on the desktop**. The appliance does not need it.

Antinode corrects audio coming from *other* applications, so it needs a way to capture their output. This requires a system audio driver, and an installer shouldn't put one on your machine without you choosing it.

### macOS — BlackHole

```bash
brew install blackhole-2ch
```

Or download from [existential.audio/blackhole](https://existential.audio/blackhole/). Then set your music player's output to **BlackHole 2ch**, and in Antinode set *capture* to BlackHole and *output* to your real DAC.

### Windows — two options

**Option A: no install at all.** Windows can capture what an output device is playing (WASAPI loopback). You need one output you're *not* listening on — a spare motherboard jack, an idle HDMI endpoint. Make that the Windows default playback device; apps play to it; Antinode loopback-captures it and outputs to your real DAC.

The constraints come from WASAPI itself:

- Capture and playback **must be different devices**, or the output feeds back into the input.
- Loopback is **shared mode only**, so the stream passes through the Windows mixer and volume control — it is *not* bit-perfect.
- Shared mode is always F32, and the sample rate must match that device's **Default format** in Windows Sound settings.

**Option B: [VB-CABLE](https://vb-audio.com/Cable/)** (donationware). Install, reboot, set Windows' default playback to *CABLE Input* and Antinode's capture to *CABLE Output (VB-Audio Virtual Cable)*. Tidier than Option A because the cable is guaranteed unused and makes no sound of its own.

### Linux

PipeWire and PulseAudio already provide monitor sources — nothing to install:

```bash
pactl load-module module-null-sink sink_name=antinode
```

Then capture from `antinode.monitor`.

## Quickstart

- **On a Raspberry Pi appliance**: open **`http://antinode.local`** in any browser.
- **On desktop**: double-click `Antinode.app` / `Antinode.lnk`, or run:

```bash
python -m corrector.web_app        # Studio Web/Desktop UI (recommended)
corrector gui --imgui              # Legacy Dear ImGui desktop UI
```

Then: **System Setup** (map speakers once) → **Calibrate** (measure seats, inspect diagnosis, generate profile) → **Playback** (audition & switch slots).

**Tell it about your woofer.** In *Correct*, the optional **Loudspeaker** panel takes your bass driver — pick from the built-in list or enter cone area and Xmax. Left blank, boost is limited by auditory resolution, which is the only safe assumption when the driver is unknown. Given the driver, the limit becomes real cone excursion instead: typically *more* boost through the upper bass where the cone has travel to spare, and *less* below a dipole's knee where it doesn't.

To import a driver library you already have:

```bash
python -m corrector.import_drivers ~/Documents/VituixCAD/Enclosure/VituixCAD_Drivers.txt
```

Prints a dry run showing how each column was mapped; add `--write` once it looks right.

**Command line:**

```bash
corrector list-devices
corrector measure --out "2x4 HD" --in "UMIK" --positions 5 --cal umik.txt -o room.npz
corrector design room.npz --target "Open baffle" --out-dir filters
corrector export my-profile --format wav -o corrections.wav   # for other convolvers
```

Run `corrector <command> --help` for the full flag set.

## Routing: crossovers and PEQ without a microphone

The **Routing** tab is the configured half of the app, as opposed to the measured half. It is
laid out as a mixer — input strips on the left, one output strip per channel on the right,
with rotary gain and delay controls and a level meter per channel. Drag a knob vertically to
change it, hold shift for fine adjustment, double-click to reset. The mixer row is a fixed
height: the two things that vary in size with the configuration — which inputs feed an output,
and the PEQ and crossover detail — open in a popup and a floating window, so nothing reflows.

Each output's routing is a button that opens a checklist of inputs, which scales to eight
inputs where a button per input did not. **EDIT PEQ / XO** opens a channel editor window with
a PEQ table over a live response curve, and crossovers with a choice of alignment
(Linkwitz-Riley or Butterworth), a slope from 6 to 48 dB/octave, and a plot of the resulting
high-pass, low-pass and combined response. Bessel is not offered because CamillaDSP has no
Bessel filter to build it from. Knobs can be dragged or clicked to type an exact value.

Channel counts come from the chosen devices rather than being typed. Picking an interface
with eight outputs gives you eight strips. Unplugging it does not remove them — that would
silently delete work — so shrinking is the **Match devices** button.

Each output is either **corrected** — it follows the measured room correction — or **manual**,
where the PEQ and crossover you set drive it and the correction does not apply. Per channel,
not globally, so corrected mains and a manual low-passed channel driving a tactile transducer
work at the same time.

Tick **Use this routing for playback** to make it take effect. Off by default: with it off,
nothing in this tab affects the sound. With it on, the strips own the crossovers and levels,
so the Correct tab's bass management and low-frequency mode control are not also applied —
both express crossovers, and applying both would filter the same band twice.

Three things it is for:

- **No measurement microphone yet.** Set a crossover and some PEQ and hear your system work.
- **Active crossovers.** A multi-way speaker needs the signal split before the amplifiers.
- **Outputs that are not loudspeakers.** A tactile transducer takes a low-passed feed and
  should be set to the `tactile` role — which excludes it from sweeps. Left in, a shaker
  running during a measurement puts structure-borne energy into the microphone, and the
  correction would flatten a resonance that never travelled through the air.

## Setting up the appliance

The Pi is a self-contained acoustic appliance: it hosts the Studio Web UI (`http://antinode.local`),
runs the correction, and holds the mic and speakers — measurement play and capture stay in one
process on one clock, keeping inter-channel delays exact with no desktop app required.

On a fresh Raspberry Pi OS (64-bit Lite), run the 1-line installer:

```bash
curl -fsSL https://raw.githubusercontent.com/sulkaharo/Antinode/main/linux/install-pi.sh | bash
```

*(Or from an existing checkout: `sudo ./linux/pi-setup.sh`.)*

It installs the audio libraries, gets Python via uv, fetches CamillaDSP for the Pi's CPU,
reserves two CPU cores for the audio path, keeps the journal in RAM (the root filesystem is an SD
card, and a write can stall it for tens of milliseconds), offers to name the Pi `antinode`, and
installs the service that serves the control API on the LAN. It then runs the AirPlay, Bluetooth,
optical and screen installers, skipping any whose hardware is not present. UPnP and Home Assistant
are run separately. Each can be run on its own:

| Script | What it adds |
|---|---|
| `linux/airplay-setup.sh` | AirPlay (shairport-sync), the loopback bus, and `antinode-tee`, the single reader that fans the programme out to the engine and the analysers |
| `linux/bluetooth-setup.sh` | Bluetooth A2DP (bluealsa) |
| `linux/upnp-setup.sh` | UPnP/DLNA — not run by `pi-setup.sh`; run it on the Pi if you want it |
| `linux/toslink-setup.sh` | The optical input: the Pico receiver's bridge, AC-3 decoding, and its low-latency correction |
| `linux/display-setup.sh` | The touch-screen renderer and its service |
| `linux/ha-setup.sh` (run on your Mac) | MQTT credentials, so the appliance appears in Home Assistant |

**You do not choose a capture device per source.** The engine captures the tee's fan-out, and an
arbiter decides which source owns the bus — a stream that starts takes it, and it is handed back
when the stream stops. `curl antinode.local:8080/agent/sources` says what is playing and why.
Analog direct is a mode (`"analog_direct": true` in `~/.corrector/mode.json`) in which the engine
captures the ADC itself; AirPlay, Bluetooth and UPnP still take the room back when they play.

Follow the service's logs with `journalctl -u antinode-remote -f`, and the screen's with
`journalctl -u antinode-display -f` — each reports its own counters on a ten-second tick.

While developing, push local changes to the Pi and restart it in one step (needs key-based SSH
once — `ssh-copy-id antinode.local`; set `ANTINODE_PI_USER` if your Pi user is not `pi`):

```bash
./linux/pi-deploy.sh
```

### Driving it from the desktop

```bash
corrector discover
```

The **Remote** tab lists the instances it finds (this computer always included), and two
pulldowns assign the roles — **Audio engine**, which plays music *and* the measurement sweep, and
**Microphone**, which records it. With the Pi wired to your system the mic normally stays on your
laptop: the sweep plays on the Pi and is recorded there, every channel from one stream on the Pi's
clock, with the trigger offset and clock drift measured and corrected. Send a finished profile
with **Send to Pi** in Profiles, or:

```bash
corrector push "my-profile" --play
```

`--host` is optional — omitted, it discovers the Pi, trying a remembered address, then
`antinode.local`, then a UDP broadcast, so it works whether or not mDNS is available.

A long multi-position sweep runs as a job on the Pi: the laptop shows progress and an input
meter, **Cancel sweep** stops it, and a dropped wifi packet does not lose the run.

The **web remote** is at `http://antinode.local:8080` — volume, profile, source and a live
spectrum, from any phone on the network.

## Project layout

```
src/corrector/   the package
tests/           the test suite
linux/           the appliance: installers, systemd units, and its C programs
                 (antinode-tee, the S/PDIF chain, antinode-display)
mac/, windows/   desktop entry points
scripts/         instruments -- chain-latency.sh, prove-chain.py, tv-delay.py, and the rest
docs/            design notes, the module map, change contracts, the real-time traps
install.py       dependency + engine installer (stdlib only, runs on a bare Python)
run_tests.py     test runner
```

**What each module owns** is in [docs/MAP.md](docs/MAP.md), generated from the modules' own
docstrings; a test fails when it drifts. [AGENTS.md](AGENTS.md) describes the architecture and the
rules it has learned — start there before changing the audio path — and
[docs/realtime-audio-traps.md](docs/realtime-audio-traps.md) is what has already gone wrong in it.

## Tests

```bash
uv sync --extra hw --extra gui --extra dev
uv run python run_tests.py
```

A pytest wrapper: about 1,460 tests, run in parallel with work stealing — roughly 14 s on a 10-core
laptop. Arguments pass through, so `run_tests.py tests/test_display.py` and `run_tests.py -k
routing` both work; `-n 0` forces a serial run. While iterating, run the tests for what you
touched by name — the full suite is the gate before a commit.

The suite is hermetic: it resolves no hostnames and never talks to a real appliance, whatever your
own settings say.

## License

Apache-2.0 — see [LICENSE](LICENSE). Chosen over MIT deliberately: it carries an
explicit patent grant from contributors and a defensive-termination clause, which
matters for a project whose subject matter sits close to actively patented territory.

CamillaDSP is a separate GPLv3 program invoked as a subprocess and is not distributed
with this project.
