# The appliance grows a face: Touch Display 2, landscape

2026-09-18. A Raspberry Pi Touch Display 2 (7-inch) is being attached to the appliance, mounted
horizontally. This is the spec for what it renders and what it is allowed to do.

Asked for: full screen, several visualisation modes, very low CPU, no Python in the rendering
path, and a screen that dims or goes dark when nothing is playing.

**Scope: the Pi stays playback focused.** Asked for on 2026-09-18, and it settles a pile of open
questions at once. The screen is the face of a thing playing music -- not a diagnostics terminal
and not a control surface. So: no measurement, no correction design, no routing editor, no profile
management on the panel. Faults appear as one honest line and the full story stays where it
already lives (`/agent/*`, `prove-chain`, the desktop). And **the appliance takes on no new
analysis work to feed the screen** -- it draws what the service already computes, or the design is
wrong.

**Status, 2026-09-18: stage one is BUILT and UNMEASURED on the target.** The renderer, its unit,
its installer, its counters and eleven guards are in the repo (contract:
[docs/changes/2026-09-18-touch-display.md](changes/2026-09-18-touch-display.md)); the layouts were
reviewed as mockups first. **Nothing has run on the panel** -- the appliance was not reachable from
the development machine, so section 12's measurements are all outstanding and are the first job
when the hardware is attached. `antinode-display --probe` answers items 1, 2 and the touch device
in one command.

Every number below is labelled with where it came from. What is built is described in the present
tense; what is assumed is marked.

---

## 1. What the display IS, in this architecture

**A client.** The same word AGENTS.md uses for the desktop, and it carries the same debt: the
desktop is nominally a client and persists fifteen of the appliance's own facts anyway, which is
the bug class the user has reported at least six times. The screen is bolted to the appliance's
own case, which makes it *feel* like part of the appliance, and that feeling is exactly the trap.

Three rules, restated for this component because they are what a screen gets wrong:

1. **Rendering a frame may not write anything.** Not to the appliance's state, not to the
   filesystem, not to the engine. CLAUDE.md's rule exists because opening the Playback tab moved a
   real room's volume. A screen redraws sixty times a second; it is the worst possible place for a
   reconcile-on-render.
2. **The appliance owns every value the screen shows.** The screen has no opinion about the
   profile, the layout, the volume or the source. It asks, it draws the answer. When the physical
   knob moves, the needle follows because the *appliance's* level changed -- never the other way
   round from a cached number.
3. **A touch is an action; a redraw is not.** If the screen offers controls, a deliberate press
   sends a request over the same HTTP API the phone page uses. Nothing else sends anything.

The screen is also the first Antinode surface that is physically **in the room**, viewed from the
listening position rather than from a desk. That changes the design brief more than the pixel
count does -- see section 4.

## 2. The hardware, as far as it is known

Confirmed from the Raspberry Pi documentation (accessories/touch-display-2, read 2026-09-18):

| fact | value | consequence |
|---|---|---|
| Panel | **720 x 1280, native portrait**, 24-bit | "horizontal" is a 90-degree rotation, not a mode the panel has |
| Size (7-inch) | active area 87 x 154.5 mm | landscape 154.5 x 87 mm; ~209 ppi |
| Touch | 5-point capacitive | one finger is the design target |
| Video + touch | DSI, 22-way to 15-way FFC on a Pi 5 | no HDMI, no GPIO pins consumed |
| Power | GPIO **pin 2 (5V) and pin 6 (GND)** | see below |
| Auto-detect | Pi B+ and later detect the panel | no `dtoverlay` line expected on a Pi 5 |

**The GPIO power cable does not collide with the optical input.** The TOSLINK front end uses pins
1 (3V3), 32 (GPIO12) and 34 (GND) (`docs/toslink-hardware.md`, connection table); the display uses
2 and 6. Disjoint. This was worth checking rather than assuming, because the failure mode is a
display "that damages the board" per the vendor's own warning.

**MEASURED on the assembled appliance, 2026-09-26** -- these were the bench unknowns and they are
now answered:

| question | answer |
|---|---|
| DRM connector | `card0-DSI-2`, connected, sole output (both HDMI disconnected) |
| mode | **720x1280 @ 60.038 Hz**, preferred and current. Portrait, as the vendor says |
| physical size reported | 90 x 151 mm, which matches the 7-inch panel |
| backlight | `/sys/class/backlight/panel_backlight@1/brightness`, **max_brightness 31** -- not 255, which is why the ladder works in per cent |
| backlight permission | already `rw-rw-r-- root:video`, from Pi OS's own `60-backlight.rules`. The repo's duplicate of that rule has been deleted |
| touch | `11-005d Goodix Capacitive TouchScreen`, `event5` |
| which way round | the panel needs Wayland `transform 270`; `90` came out upside down |

**The mount question is still open** -- whether the panel's standoffs clear a HiFiBerry DAC8x plus
the TOSLINK breadboard. The vendor's standoff mounting probably does not; that is a bracket problem, not a
software one, but it decides where the screen physically is and therefore how far away it is read
from.

## 3. What the appliance already publishes, and at what cost

This is the part that decides the architecture, so it comes before the modes.

**`GET /agent/live`** (`remote_telemetry.live_frames`) is an open-ended NDJSON stream, one JSON
object per line, at **15 Hz**:

| field | contents | size |
|---|---|---|
| `f` | sent **once, on the first frame**: the log frequency grid, float32 base64. `runtime_types.log_grid` -- 480 points, geomspace 10 Hz to Nyquist | 1920 B |
| `db` | the current spectrum on that grid, float32 base64, or `null` for silence. Normalised to the 200 Hz - 2 kHz median by `monitor._norm`, so 0 dB is the midrange by construction | 1920 B |
| `st` | 512 stereo frames, int16 interleaved base64, or `null`. ~11 ms at 48 k -- deliberately short, a vectorscope shows the current trajectory | 2048 B |

About 5.3 kB a frame base64'd, ~80 kB/s. Over loopback that is nothing.

**The 15 Hz is a decision with evidence behind it**, not a default: it was 30, and the docstring
records that halving it is the single biggest lever on the cost of having graphs open, because
most of the cost is contention with the tap's reader thread for the ring lock and the GIL --
543 us of spectrum work with the thread to itself, 1198 us in service. Do not raise it for the
screen. The renderer keeps its own clock and duplicates rows between frames, exactly as the Mac
client does.

**One tap, reference-counted** (`_tap_acquire`). It reads the tee's own fan-out cable
`hw:Loopback,1,3` (`tee.FANOUT_ROLES["tap"]`) -- a private single-reader capture. A `hw:` capture
admits exactly one reader, which is why this matters in section 7.

**`GET /api/state`** carries everything the status line needs: `running`, `error`, `profile`,
`programme`, `volume`, `makeup_db`, `headroom`, `clipped`, `path_problems`, `capture`,
`capture_rms` (per input, from the **bus meter**, not the engine), `playback_peak`,
`playback_peak_by_out`, `trims`, `outputs`.

**`GET /agent/sources`** answers "is anything playing, and why this source": `playing`, `why`, and
per-source `active`, from `arbiter`/`feeder`. Its rule is the one the blanking policy needs --
*activity is "is a WRITER streaming", never "is this cable open"*, because snd-aloop mirrors a
cable's two ends and anything else detects itself.

**The cost nobody has paid yet.** Today the tap runs only while somebody is watching, and stops
when the last client disconnects. A screen that is on all day makes that cost **continuous**, and
it lands on CPU 0-1 -- which `linux/cpu-plan.conf` already gives to `spdif-decode` (16.7% of a
core since boot, measured) and to every mmc and xhci interrupt on the board (mmc1 alone, 3.8
million). Cores 2 and 3 are `isolcpus`, reserved for audio, and the display may not touch them.

That single change -- occasional cost becomes permanent cost, on the busy pair of cores -- is the
real risk in this whole project, and it is the one the measurements in section 12 exist to size.

## 4. Reading distance decides the modes

A 7-inch panel at 209 ppi is a *close* instrument. The Mac's 2x2 grid of live panels is designed
for a laptop screen an arm's length away. Put the same grid on 154 mm of glass across a room and
it is four grey smudges.

So the modes are not "the Mac's panels, smaller". They are sorted by how far away they are
readable:

* **across the room** -- one big thing, high contrast, no text under about 40 px.
* **from the sofa, if you look** -- two things, or one thing with a legend.
* **standing in front of it** -- the dense grid of live panels.

Every mode below states which of the three it is. A mode that claims one and delivers another is
the defect this section exists to prevent.

## 5. The modes

Five. The user asked for "a few", explicitly for an all-panels mode and a VU-only mode; the other
three are the ones the appliance's own behaviour argues for. Modes cycle by horizontal swipe, and
a two-second press anywhere opens the mode picker.

### 5.1 BRIDGE -- the VU mode. Default. *Across the room.*

The two analog meters from `gui_feat_playback._vu_analog`, INPUT (from apps) and OUTPUT (to
speakers), at full height side by side. Same dial: warm face, -20 to +3 scale, red over-0 arc,
PK lamp, corner screws. At 1280 x 720 each meter is roughly 600 x 560 -- about four times the
linear size it has on the Mac, which is what makes it legible from a listening position.

Under them, one line, small: profile name, source, volume in dB.

Two things must change from the Mac's implementation rather than be ported:

* **Ballistics must be time-based, not frame-based.** The Mac does `n += (level - n) * 0.18` once
  per frame, so its needle's speed depends on the frame rate. On a 60 Hz panel that is a 90 ms
  time constant; a dropped frame changes the physics. The display uses an explicit time constant
  in seconds against measured `dt`. *This is a defect in the desktop too -- noted in section 13,
  not fixed here.*
* **Say what is being metered.** These dials are fed by `playback_peak` and the capture level --
  peaks, not the quasi-RMS a VU meter's ballistics imply. Either feed them an RMS integration
  (correct, and the wire already carries the samples for INPUT) or stop calling the scale VU.
  Decide this before drawing the dial, because the number on the face is a claim.

### 5.2 LAB -- all the panels. *Standing in front of it.*

The Mac's four, in a 2x2, plus a slim meter strip across the top:

1. **Live spectrum** -- 480-point log curve, 20 Hz to 20 kHz, expand-only auto-range floored at
   -66 dB. The corrected overlay is a desktop-side computation (`monitor.corrected_bands`, the
   uncorrected spectrum times the known FIR magnitude) and the appliance does not send the
   corrections; on the screen this shows the **uncorrected programme only** unless section 13's
   follow-up happens. Label it honestly rather than implying it is the corrected curve.
2. **Waterfall** -- the receding stack. Compression toward the centre of the log axis for
   perspective, a constant dB lift by age, alpha fade, colour by level through the four-stop ramp
   (deep blue / cyan / yellow / red). The Mac draws 64 traces in 12 frequency bands, ~770 line
   calls, and throttles to every third frame because that cost 5.87 ms of an 8.42 ms frame in
   ImGui. On the GPU this is a vertex buffer and the throttle is probably unnecessary -- but it is
   a measurement, not an assumption (section 12).
3. **Spectrogram** -- frequency across, time down, **one history row per pixel**, colour window
   fixed at -33..+15 dB. Both constants are load-bearing: one row per pixel is what made the
   scroll smooth after three failed attempts, and a fixed window is what stops the past appearing
   to change. The fixed window is only legitimate because `db` arrives normalised to the midrange
   median.
4. **Goniometer** -- mid/side Lissajous, 512 frames, quantised expand-only axis capped at
   `_GON_MAX = 1.0`, correlation figure in the title with the `CHECK POLARITY` call-out below
   -0.2.

At this size each cell is about 620 x 300. That is legible with your nose near it and not from the
sofa, which is what the mode is for.

### 5.3 SPOTLIGHT -- any one panel, full bleed. *Sofa.*

Not a fifth panel: a promotion. Tap a cell in LAB and it fills the screen; tap again to go back.
A full-bleed spectrogram on 1280 x 720 is genuinely the nicest thing this screen can do, and a
full-bleed goniometer is the one instrument here that is both beautiful and diagnostic.

The scroll rate stays `_PX_PER_S = 60` px/s whatever the panel size, so the time axis means the
same thing in every mode and the label can state it.

### 5.4 NOW PLAYING -- what is coming out of the speakers. *Sofa, large type.*

No visualisation, and no diagnostics. The question somebody in the room actually has, which is
"what am I listening to, and through what":

* the **source**, and why it won the bus (`/agent/sources`: `playing`, `why`). "AirPlay", "the
  TV took the bus" -- this is the single most useful line on the screen, and it is the one thing
  nothing else in the house tells you
* the **engaged profile**, and whether it is running or merely engaged
* **programme layout vs routing layout** -- 5.1 material through a 5.1 routing, or a stereo album
  through it. Different questions, and a silent rear reads as a broken speaker when they disagree,
  so both are named
* **volume** in dB
* **one fault line, only when there is a fault**: the first of `path_problems`, or the clip count,
  in the danger colour. Not a panel, not a list, not a verdict.

It draws what the service already answers with and re-derives nothing. The full diagnostic picture
is deliberately NOT here -- it lives in `/agent/engine`, `prove-chain` and the desktop. A second,
smaller copy of it on the panel is the second owner this project keeps paying for.

### 5.5 SLEEP -- the dark mode. *Across the room, or not at all.*

See section 6. Not a blank screen: at the dim stage it is a very low-brightness clock and source
line, which is what an appliance sitting in a dark room should look like. At the off stage the
backlight is off and nothing is rendered at all.

### Which mode is showing is an APPLIANCE fact

The selected mode persists across a reboot, is visible to the desktop and the phone page, and is
settable from them. It is the appliance's own screen. Concretely: stored on the appliance beside
`volume.json` and `engaged.json`, never in the desktop's `settings.json` (AGENTS.md, "Where state
lives" -- this is precisely the sort behaviour that table exists to force).

## 6. Dim and dark

### What counts as "playing"

**Not** "is the spectrum above a threshold". A quiet passage is not silence, and a screen that
blanks during the soft part of a track is worse than one that never blanks. The appliance already
owns this question and answers it the right way:

* **`/agent/sources`** -- `arbiter`'s rule, *is a WRITER streaming*. This is the primary signal.
  It is true across a gap between tracks and false when the source genuinely goes away.
* **`/api/state.running`** -- is an engine up at all.

The level is used only as a *secondary* input for the long timeout, never for the short one.

**Revised 2026-09-26, because the arbiter alone never says "stopped" in analog direct.** There the
ADC is the default input and always produces samples, so `/agent/sources` answers `HDMI` forever and
the panel's log showed nothing but `start -> awake` for a whole day. "Playing" is now the arbiter's
answer AND the engine's PRE-FADER level above -60 dBFS (`display_constants.ENGINE_PLAYING_DB`),
through one helper that the no-tap state shares. Pre-fader because the knob moves the output: the
programme measured -16 dBFS and the chain's floor -94, with the fader at two different settings.
Never the tap, which in analog direct is the TV's optical copy and can be off while the ADC plays.

### The ladder

| state | entered when | backlight | rendering |
|---|---|---|---|
| **awake** | playing, or touched within `TOUCH_WAKE_S` | user-set brightness | full rate |
| **dim** | not playing for `DIM_AFTER_S` (default 60 s) | ~10% | SLEEP mode, 1 fps |
| **dark** | not playing for `DARK_AFTER_S` (default 15 min) | **off** | nothing drawn, no frames submitted, no telemetry stream held open |
| **night** | optional, by clock | dim ceiling regardless of playback | as above |

Defaults are proposals; they are appliance facts and settable.

**Dark must actually be dark.** Backlight off via sysfs, not a black frame -- a black LCD frame
still lights the panel and it is visibly grey in a dark room. And it must **close the `/agent/live`
stream**, because an open stream keeps the Python tap alive and that is the whole continuous cost
from section 3. A screen that is off and still costs CPU is the worst of both.

Waking:

* **touch** -- any touch wakes, and that first touch is consumed by the wake, not delivered to
  whatever was under the finger. Otherwise the first thing a sleeping screen does when you brush
  it is something you did not ask for.
* **playback starting** -- the arbiter's decision changes, the screen comes up.
* **the volume knob** -- the knob's evdev device is read non-exclusively by design (`knob.py`:
  "Read-only, and never exclusive", not `EVIOCGRAB`), so the renderer can open the same node
  read-only as a second reader and treat a detent as a wake. That property is documented and
  deliberate, so relying on it is fair -- but a test should pin it, because it would be easy to
  "tidy" into an exclusive grab and break this silently.

No ambient light sensor exists on this panel, so auto-brightness is not available. Do not
approximate one from the clock and call it automatic.

## 7. Where the frames come from -- the decision that matters

Three candidate designs. The constraint that rules is AGENTS.md's: **one owner per fact**, and a
`hw:` capture admits exactly one reader.

### A. The renderer is a client of `/agent/live` (recommended first stage)

The C renderer opens `http://127.0.0.1:<port>/agent/live` and draws what arrives. The Python tap
stays the single owner of "what the live audio looks like"; the desktop and the screen are both
clients of it and can watch simultaneously, because the tap is reference-counted.

* No change to the audio path, no new cable, no change to `tee.FANOUT_ROLES`, no contract against
  the audio-path rules.
* Costs: the Python tap now runs whenever the screen is awake. **Unmeasured.** This is the number
  section 12 needs first, and it is the number that decides whether B is needed.
* The renderer must reconnect quietly and count its reconnections -- the service restarts on every
  deploy.

### B. The tap moves into C, and serves both (the likely end state)

A small C daemon owns `hw:Loopback,1,3`, does the FFT and the band reduction, and publishes frames
on a Unix socket. The renderer reads it. `remote_telemetry.live_frames` becomes a *client* of the
same socket instead of doing the work itself, so `/agent/live` keeps its wire format and the
desktop notices nothing.

* Still one owner of the tap, just written in a different language.
* Removes Python from the continuous path entirely, which is what was asked for.
* The work is small -- a 2048-point real FFT at 15-30 Hz, a log-grid reduction, and a stereo
  ring. It is the kind of thing `antinode-tee.c` already does the plumbing for.
* **But it is an audio-path change**, so it needs the full contract: BUFFERS, CLOCK DOMAINS, RT
  DELTA, FAIL-SILENT, and a before/after `./scripts/chain-latency.sh`.

### C. The renderer reads the tap cable directly, on its own

Rejected. It makes the screen and `/agent/live` fight over a capture that admits one reader: the
Mac's Playback tab goes dark whenever the screen is awake, and the loser of the race plays or
draws an empty cable while reporting success -- the failure mode this project already has a name
for.

**Recommendation: build A, measure it, and let the measurement decide B.** The playback-focused
scope points the same way: A asks the appliance for no analysis it does not already do, and pays
only for keeping an existing stream open, which is the smallest footprint of the three. A is correct today and
is not thrown away by B, because in B only the source of the frames changes and the renderer's
input is a byte stream either way. Design the renderer's feed behind one function so the swap is
local.

**The output VU is the one thing A does not carry.** `playback_peak` comes from CamillaDSP over
its websocket and today appears only in `/api/state`. Three options, in order of preference:

1. add the output peak to the live frame, once the cost of `PLAY.levels()` at 15 Hz is **measured**
   (the `/api/state` precedent is a warning: one line in it -- device enumeration -- was 48.7 ms
   per call and ~30% of a core at 4 Hz, until it was cached);
2. poll `/api/state` at 2-4 Hz and interpolate the needle between samples (a VU's 300 ms
   ballistics make 4 Hz nearly sufficient -- but "nearly" should be looked at, not asserted);
3. drive the output needle from the input tap plus the known chain gain. **No.** That is a second
   owner of a number the engine already knows, and it would read plausibly wrong.

## 7a. The appliance boots to a DESKTOP, and that was not in the plan (2026-09-26)

This section exists because the spec above asserted something about the appliance that turned out
not to be true of it, and the assertion was never checked: *"the appliance boots to a service, not
to a login"*.

It does not. Measured:

```
lightdm -> labwc (Wayland), pcmanfm --desktop, kanshi, session on tty1
sudo fuser -v /dev/dri/card0
  sulka  1374  F....  labwc
```

**labwc holds DRM master on card0**, and a KMS client needs master to set a CRTC. So
`antinode-display` as specified -- straight onto DRM/KMS with no compositor -- cannot run while
the desktop session does. Not a bug in either; they are two programs asking to own one panel.

This is exactly the failure mode CLAUDE.md warns about in "Verify against the RUNNING system": the
plan reasoned from what the appliance *ought* to be and one `fuser` settled it in a second.

Three ways out, and the choice is the owner's rather than the design's:

1. **Boot to console** (`systemctl set-default multi-user.target`). The designed path: the panel
   belongs to the appliance, it lights up in about a second with no session and no login, and
   there is no compositor to crash behind it. Costs the desktop on that screen -- SSH, the web
   page and the Mac app all still work. Reversible with one command.
2. **Render as a Wayland client** instead, fullscreen on labwc. Keeps the desktop, and the
   compositing cost on a 1280x720 panel is small. Costs a change to `gfx_init`: `wl_egl_window`
   and xdg-shell in place of GBM plus `drmModeSetCrtc`, and a libwayland dependency. Perhaps two
   hundred lines, and the rest of the renderer is untouched.
3. **Keep the desktop and do not run the panel app.** Honest, and worth naming so it is a choice
   rather than a default.

Until this is settled the unit is installed but should not be enabled, or it will fail and restart
in a loop against a compositor that is not going to let go.

## 8. How it renders -- no Python, and no compositor either

**C, DRM/KMS + GBM + EGL + OpenGL ES 2/3, no X, no Wayland, no browser.**

* The Pi 5's V3D is a separate block from the four CPU cores. Work moved onto it is work that is
  not competing with `spdif-decode` on CPU 0-1 or with anything on the isolated pair. This is the
  main argument for GLES over a software renderer, and it is stronger here than on a general
  machine because of `isolcpus`.
* A kiosk browser is the obvious shortcut and is disqualified by the request. So is anything that
  pulls in a desktop session: the appliance boots to a service, not to a login.
* **Rotation is free.** The panel is natively portrait; the renderer draws landscape through a
  90-degree projection matrix into the 720 x 1280 framebuffer. No plane rotation property, no
  compositor transform, no cost. (If KMS turns out to expose a rotation property on this panel,
  prefer it -- but do not depend on it before checking.)
* Touch comes from the DSI panel's evdev node directly (`libinput` is not needed for one finger
  and a swipe).
* Fonts: one embedded bitmap or SDF atlas, no fontconfig. **ASCII only** -- the same constraint
  the ImGui side already has, for the same reason, and `test_gui.py` already guards the desktop
  half of it.

Dependencies: `libdrm`, `libgbm`, `libEGL`, `libGLESv2`, all in Raspberry Pi OS already. No new
apt packages beyond dev headers, which `pi-setup.sh` installs.

### What the render loop may not do

Straight from CLAUDE.md's SD-card rules, because a 60 Hz loop is the most dangerous place in the
system to break them:

* **no filesystem access of any kind in the frame path** -- not a `stat`, not a settings write,
  not a log line. The knob's evdev reader blocked on exactly this and made a physical control feel
  laggy.
* **no logging per frame or per event.** Counters on the loop, formatting and output on a
  housekeeping thread on a slow tick, exactly as `antinode-tee.c` does it. `journald` is
  `Storage=volatile` on this machine **by drop-in only** (`linux/journald-antinode.conf`); if that
  drop-in is ever lost, every line becomes an SD write.
* **persist on a gesture, debounced, on another thread.** A mode change writes once, two seconds
  after the hand has stopped -- the same policy and the same stated trade as `volume.json`.
* **SCHED_OTHER, positive nice, CPU 0-1.** Add `ANTINODE_CPU_DISPLAY=0-1` to
  `linux/cpu-plan.conf` so the placement is a declared fact in the install path rather than a
  `taskset` somebody typed. The display yields to everything; a dropped frame is invisible and a
  dropped sample is not.

## 9. One owner, across a language boundary

The Mac client owns several decisions that the screen must not re-decide, or the two surfaces will
drift and somebody will spend an evening on why the spectrogram looks different on the screen than
on the laptop:

| decision | current owner | value |
|---|---|---|
| wire grid | `runtime_types.log_grid` / `WIRE_BANDS` | 480 points, 10 Hz to Nyquist |
| spectrum normalisation | `monitor._norm` | median of 200 Hz - 2 kHz |
| spectrogram colour window | `gui_feat_playback._spectrogram` | -33 .. +15 dB |
| waterfall colour ramp | `_wf_color` | four stops |
| scroll rate, oversampling | `_PX_PER_S`, `_OVERSAMPLE` | 60 px/s, 4 rows/px |
| goniometer axis cap | `_GON_MAX` | 1.0 |
| VU scale and the 0 VU point | `_vu_analog` | -20 rests, 0.80 = 0 VU |

A C program cannot import them. So: **one Python module holds them, and the build generates a C
header from it**, with a test that fails when the header and the module disagree. That is this
project's existing discipline (`docs/MAP.md` is generated and guarded the same way) applied across
the language boundary, and it costs about thirty lines.

Some of those constants currently live in `gui_imgui.py` and in the panel functions. Moving them
to one place is a prerequisite, not a nicety -- if the screen copies the numbers, there are two
owners the moment either changes.

## 10. The instruments it ships with

CLAUDE.md: *a new component ships with its instruments, or it is not finished*, and `spdif-out` is
the cautionary tale -- well instrumented about its own loop, silent about its own input, and it
cost most of a day.

So the renderer counts, and reports on a **10-second tick** with the window stated, min and max
over the window, never only the current value:

* **frames presented**, and frames **late** (missed the panel's vblank). Rate, not total.
* **time per phase** -- feed decode, geometry build, GPU submit -- accumulated on the loop,
  divided on the housekeeping thread.
* **the input, not just the state**: the gap between telemetry frames, bucketed. This is the
  `spdif-out` lesson exactly. When the picture stutters, the question is always "is it us or is it
  the feed", and one bucket histogram answers it. Ten lines of code, and it is the difference
  between a bisection and a week.
* **silent recoveries counted**: feed reconnects, EGL surface recreations, evdev reopens.
* **what it could not do**: frames dropped because the feed was empty, rows duplicated to fill a
  late frame, touches discarded during wake.
* **backlight state transitions**, with the reason (`no source`, `timeout`, `touch`, `night`).

And it answers from **inside itself**: a Unix socket the service reads, surfaced as
**`/agent/display`**, so "what is the screen doing" is one request and not an ssh session. That
endpoint is the reason not to skip this -- three investigations in this repo stalled before
`/agent/engine` existed, and the fix is always the same fix.

The test of whether this is instrumented is not whether it prints. It is: when the picture
stutters, does its own output name the cause?

## 11. Persistence and the install path

A fix that does not survive a reboot is not a fix. Everything below is in the repo and installed
by the installer, and `tests/test_pi_scripts.py` asserts the installers install what the repo
carries -- in the same commit as the work.

| what | where it lives |
|---|---|
| the renderer | `linux/antinode-display.c` (+ its shaders/atlas), built by a `linux/display-setup.sh` the way `airplay-setup.sh` compiles the tee |
| the service | `linux/antinode-display.service`, in the repo. Wants network, after `antinode-remote`, restarts on failure |
| CPU placement | `ANTINODE_CPU_DISPLAY=0-1` in `linux/cpu-plan.conf` |
| backlight permission | a committed udev rule making `/sys/class/backlight/*/brightness` writable by the service's user, plus its line in `pi-setup.sh`. Do not run the renderer as root for this |
| panel config (if any turns out to be needed) | `pi-setup.sh`, idempotently, with a backup -- the `cmdline.txt` pattern already there |
| the selected mode and brightness | an appliance state file beside `volume.json`, written debounced, off the render thread |

**Never `cp` the repo's unit over a live appliance's unit.** The installed copy carries
machine-specific substitutions; that mistake has already taken playback down once.

## 12. Measure these before building anything

In rough order. None takes more than a few minutes, and each one closes a question this document
had to leave open.

**On the assembled hardware:**

1. ~~The backlight node and its range~~ **DONE 2026-09-26**: `panel_backlight@1`, max 31. Still
   worth timing an on/off transition; some panels take a noticeable moment and the ladder should
   know.
2. ~~Connector, native mode, refresh rate~~ **DONE 2026-09-26**: `DSI-2`, 720x1280 @ 60.038 Hz.
   Whether a KMS plane rotation property exists is still unchecked, and does not matter while the
   renderer rotates in its projection.
3. Does the panel physically fit behind a DAC8x and the TOSLINK board, and how far is it from the
   listening position? That number decides section 4's type sizes. **Still open.**

3a. **Which way `--rotate` goes is NOT yet known.** The desktop needs Wayland `transform 270`, but
   that is wlr-randr's convention for mapping a buffer onto an output and this renderer's is its
   own projection matrix. The two are not the same statement, so the unit's `--rotate 90` stands
   until one run on the panel settles it -- one flag, one restart. Do not "fix" it from the
   compositor's number.

**MEASURED on the appliance 2026-09-26, with the panel live:**

| quantity | value |
|---|---|
| LAB at 60 fps, the densest mode | **9.7% of one core**, draw 1.61 ms mean / 13.2 ms worst, `late=0` |
| the Python service, with the panel running | **6% of one core** (tap, 4 Hz polls, everything) |
| `/api/state` | **11.7 ms median, 40.6 ms worst** (n=12). Each hertz of polling is about 1.2% of a core, which is why the OUTPUT needle sits at 4 Hz and not higher |
| the live feed | a steady **15.0/s**, every gap in the <100 ms bucket (the 15 Hz period is 67 ms), zero reconnects |
| the INPUT needle | now off the live stream's own stereo block at 15 Hz, so it costs nothing |

**Where a frame's time goes, and what was done about it (2026-09-26).** The report splits the
frame per panel, in microseconds and vertices, because "the graphs are expensive" is a prompt to
guess and a breakdown is a finding:

```
before   spec=339us  wf=849us  spg=67us  gon=68us  chrome=337us   44k verts   9.7% of a core
after    spec=114us  wf=437us  spg=30us  gon=48us  chrome=135us   45k verts   8.2% of a core
```

Three changes, none of which alter a pixel:

* `fx()` called `log10` three times per point, two of them on the constants 20 and 20000 --
  1440 calls a frame. Hoisted, and the per-band x positions cached, since the wire grid arrives
  once per connection and never moves. The spectrum cost a third of what it did.
* The colour was converted from four floats to four bytes ONCE PER VERTEX. It is constant for a
  primitive, and the waterfall submits 37000 vertices a frame. Packed once per polyline.
* `gfx_polyline` called `gfx_line` per segment; the segment maths is now inlined, one `sqrtf` and
  a reciprocal instead of a call and two divides.

**And one that was reverted, which is the entry worth keeping.** Drawing the 31 receding waterfall
traces as `GL_LINES` hairlines took the panel from 663 us to 279 and its geometry from 36864
vertices to 13086 -- a clean 2x on the dominant cost. The owner looked at it: *"it used to look
like the spectrum graphs sliding toward the horizon, now the historic lines are a lot more nervous
looking."* A 1 px `GL_LINE` has binary coverage and snaps to the pixel grid, so a trace drifting
sub-pixel between frames shimmers; a 1.3 px stroked quad covers its edge pixels partially and,
because these traces carry alpha, that partial coverage blends. **Meters and exit codes are not
the test.** This project already writes that down about audio and ears; a display is judged by
looking at it, and a 2x saving that makes the picture worse is not a saving.

**Then the owner asked the right question -- "why is the waterfall so heavy? you should be able to
reuse the generated spectrum lines" -- and the answer was that a trace is a FINISHED PICTURE being
rebuilt sixty times a second.** It is now baked into a retained mesh at birth and the recession is
three uniforms: a scale toward the centre of the log axis, a lift, and an alpha.

```
                 time      vertices
per-frame        437 us      36894
retained mesh    119 us       1182     (only the live front trace is built each frame)
```

| stage | CPU, one core | frame build |
|---|---|---|
| as first written | 9.7% | 1.61 ms |
| the three quality-neutral fixes | 8.2% | 1.29 ms |
| one shared font atlas (24 -> 20 flushes) | 8.0% | 1.25 ms |
| the retained-mesh waterfall | **4.8%** (`/proc`: 4%) | **0.68 ms** |

Two things that design had to get right, both of them the same lesson in different clothes:

* **The geometry steps; the age must not.** A trace is reborn every 80 history rows, about three
  times a second. If the transform stepped with it the whole stack would jerk backwards at that
  rate -- the reverted GL_LINES fault again. So each trace's age carries the fraction of the way
  to the next birth: the shape refreshes discretely, the recession is continuous. Confirmed by
  eye: *"waterfall looks great now"*.
* **Baked geometry is in screen coordinates**, so a panel resize invalidates every trace. LAB ->
  SPOTLIGHT is exactly that. Rather than blank the stack for the ten seconds it takes to refill,
  each slot records the history row it came from and the stack is re-baked at the new size.

Flushes rose from 20 a frame to 52, which is the point rather than a cost: 31 draw calls that
upload nothing are far cheaper than 36000 vertices rebuilt.

What is left, if it is ever wanted: `chrome` is 134 us for 1254 vertices, so it is nearly all
flush overhead from solid-to-text transitions. Collapsing those means deferring all text to the
end of the frame, which reorders the VU dial's needle and its labels -- a visible change for about
one per cent of a core, and therefore not worth taking without being asked.

**The A/B is still outstanding**, and it is the one that isolates this component's real cost: the
service's CPU with the panel STOPPED, against the 6% above. Interleave several long windows under
a real programme -- one window per arm settles nothing here (measurement trap 7, and trap 8's
correction of it on the same afternoon).

**Two instruments lied before any of these numbers were believable**, which is the reason the
table is short and late rather than long and early:

* the report divided a WALL-CLOCK frame time by the window and called it CPU. With vsync almost
  all of a frame is spent blocked in the page flip, so it read **99.9%** for a program `/proc`
  measured at **9%**. It now reads `CLOCK_PROCESS_CPUTIME_ID` and agrees with `/proc` to within
  half a point.
* `late` compared that same inflated figure against the refresh period and reported ~110 late
  frames in windows running at a measured 60.1 fps. It now measures the interval between
  presents, and reads 0.

**On the software, before committing to section 7's option A:**

4. **The continuous cost of the tap.** Open `/agent/live`, leave it open, and read `/agent/stacks`
   -- it already reports `us_per_frame` split into spectrum / gonio / encode, and per-thread Python
   stacks. Take a `/proc/<pid>/stat` delta over a long window, not `top -n1`: `ps`/`top` CPU is a
   since-boot average and quantises to artefacts on short samples (measurement trap 2).
5. **The audio cost of the tap.** With the stream open and a real programme playing, count the
   tee's dropped frames from a **cursor**, never `--since "45 sec ago"` (trap 1: a relative window
   re-counts across overlapping trials, and three trials returned exactly 332 frames, which is
   what exposed it). Interleave several long windows with the stream open and closed -- one window
   per arm settles nothing here (trap 7, and trap 8's correction of it on the same afternoon).
6. **`PLAY.levels()` at 15 Hz** -- cost per call, before deciding to put the output peak on the
   wire.
7. **Under a real programme, not an idle box.** Trap 8: four CPU-affinity arms measured on an idle
   appliance ranked *backwards* against a real programme, and shipping on the idle numbers made
   the user's stereo audibly worse while they were listening to it. Silence is not a light load.

**After building:**

8. The renderer's own frame cost and late-frame rate, from its own counters, at 60 Hz in LAB mode
   -- the densest thing it draws.
9. `./scripts/chain-latency.sh` before and after the screen exists, several interleaved windows.
   The screen must not change the audio chain at all; that is a claim, and it needs a number.

## 13. Out of scope, and what this touches that is already broken

Named rather than quietly fixed, per AGENTS.md's scope rule:

* **The desktop's VU ballistics are frame-rate coupled** (`_VU` lerps 0.18 per frame). The screen
  will do it properly; the Mac should follow, separately.
* **The "corrected" overlay is a desktop-side computation.** The appliance does not send the
  corrections, so the screen's live spectrum shows the uncorrected programme. Putting the
  correction magnitude on the wire once per profile change would fix it for both surfaces -- a
  separate, small change.
* **Anything that is not playback.** Measurement, correction design, the routing editor, profile
  management, the tuning loop: none of them go on the panel. They want a mouse, a keyboard and a
  microphone stand, and they are the desktop's job. This is the 2026-09-18 scope decision, and it
  is why 5.4 is a now-playing card rather than a dashboard.
* **Controls on the screen** (volume, profile select, source) are deliberately not specified here.
  They are a second interface to state the appliance owns, and that is the exact territory where
  this project's worst bug class lives. Worth doing, worth doing as its own change with its own
  contract, and after the read-only screen has been living in the room for a while.
* **The 10-inch panel** is a different resolution (1200 x 1920) and would need the layout to be
  resolution-driven rather than fixed. Cheap to allow for now, expensive to retrofit: no absolute
  pixel positions in the layout code.

## 14. The contract for the first change

For whoever starts this, the `/change` contract for stage one, as far as it can be written before
section 12's measurements exist:

* **GOAL** -- with the appliance playing, the attached panel shows a full-screen landscape VU
  bridge that tracks the room's actual input and output levels, and goes dark on its own when
  nothing is playing. No Python process renders anything, the audio chain's measured latency and
  drop rate are unchanged, and the mode survives a reboot.
* **INTERPRETATION** -- "no Python" is read as *no Python in the rendering path*; the telemetry tap
  remains Python in stage one and section 7 states the condition under which it moves. If that
  reading is wrong, it changes the first commit and should be settled before it.
* **MEASURED** -- section 12 items 1, 2, 4, 5 pasted in, not described.
* **ONE OWNER** -- section 9's constants move to one module and the C header is generated from it,
  in this change, before any of them is copied.
* **GUARD** -- `tests/test_pi_scripts.py` for the install path; a guard that the display process
  never opens an ALSA device; a guard that a rendered frame issues no write (the
  `test_no_write_on_render.py` family, which exists for exactly this and was written after a view
  moved a real room's volume).
* **OUTSIDE OBSERVATION** -- somebody looks at the screen from the sofa while music plays, and
  again an hour after it stops. `Verified by ear: N/A` for stage one; **not** N/A for stage two,
  which touches the tap.
