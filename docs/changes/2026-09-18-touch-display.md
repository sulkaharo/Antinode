# touch-display

2026-09-18 · branch `lowlat-pipeline` · the user: *"I'll be attaching a Pi Touch Display 2 onto the
Pi in horizontal mode... at least: full screen, a few different visualisation modes, super low CPU
use (no python), dim or turn off display when not playng"*, then *"The mac Antinode client has some
lovely visualisations already. I suspect we want a mode that shows them all, but also a simpler VU
only mode"*, then *"Let's keep the Pi very playback focused for now"*, then *"can you make this. We
can test on hardware tomorrow"*.

Spec: [docs/display-plan.md](../display-plan.md). Layouts reviewed and approved as mockups first;
the only change asked for was the VU dial's geometry, which was a real bug (the radius came from
the box height alone, so on a squarer box the arc ran outside the dial face).

## Core

### 1. GOAL

**A checkable property, in three parts:**

1. With the appliance playing, the attached panel shows the programme -- in landscape, full
   screen, at the panel's own refresh rate -- and what it shows tracks the room: the needles
   follow the actual input and output levels, and the spectrum follows the actual programme.
2. **Nothing the screen does changes what the room is playing.** Rendering a frame issues no
   write of any kind: not to the appliance's state, not to the filesystem, not to the engine.
3. **The audio chain is unchanged.** `chain-latency.sh` and the tee's drop rate are the same with
   the screen running as without it, and no Python process renders anything.

Plus the two behaviours that make it an appliance rather than a demo: it goes dim and then dark on
its own when nothing is playing, and it comes back on its own when something does.

### 2. INTERPRETATION + ASSUMPTIONS

Every ambiguity and which way it went. The first two are the ones that would be expensive to have
wrong, and both are stated in the spec the user has read.

* **"no python" means no Python in the RENDERING path.** The telemetry tap stays Python in this
  change; the renderer is a client of `/agent/live`. Moving the tap into C is stage two of the
  plan and is gated on a measurement, because it touches the audio path and this change must not.
  *If this reading is wrong, it changes the first commit.*
* **"a few different visualisation modes" = the five in the spec**, with the Mac's four panels as
  the vocabulary, since the user asked for an all-panels mode and a VU-only mode by name.
* **"playback focused"** is read as: the panel shows what is playing and through what, and carries
  no measurement, correction, routing or profile management, and no controls at all. A fault is
  one line, not a dashboard.
* **The panel is mounted in landscape**, so the renderer draws 1280x720 into the panel's native
  720x1280 portrait framebuffer through a rotated projection. Free on the GPU; no plane rotation
  property is assumed to exist.
* **The mode is an appliance fact**, so it is persisted on the appliance beside `volume.json` and
  never in the desktop's `settings.json`. See OWNER SORT.
* **Assumed, and verified on the hardware tomorrow before it is trusted:** the backlight sysfs
  node and its range, the DRM connector and mode, the touch device's evdev node, and that the
  panel is 60 Hz. `--probe` exists to answer all four in one command rather than four sessions of
  guessing.

### 3. MEASURED

**The appliance is not reachable from this machine today** -- `antinode.local` does not resolve
here, so no `/agent/engine`, no `/agent/stacks`, no tee drop counts. That is stated rather than
papered over: **every hardware number in docs/display-plan.md section 12 is outstanding, and
taking them is the first job tomorrow, before the ladder's timings or the CPU claim are
believed.**

What IS measured, from the running code on this machine:

**The wire format the renderer has to parse**, from the real `runtime_types` and `tee`:

```
WIRE_BANDS       480
grid dtype/size  float32 480 -> 1920 bytes
grid f0..f1      10.0 24000.0
tap cable        hw:Loopback,1,3
frame bytes      1920 (db) + 2048 (st) = 3968
```

**The baseline suite, at HEAD, on a clean tree, before this change:**

```
7 failed, 1382 passed, 15 skipped in 22.24s
```

All seven pre-date this change. One of them sits in the file this change extends, and it is an
**instrument fault, not a repo fault** -- `test_pi_scripts.py::test_provisioning_installs_the_ways
_audio_gets_in` shells out to `git ls-files`, which from pytest's subprocess context on this Mac
returns:

```
rc 1  OUT ''  ERR "xcrun: error: unable to load libxcrun (dlopen(...libxcrun.dylib, 0x0005):
     (fat file, but missing compatible architecture (have 'arm64,arm64e', need 'x86_64'))"
```

`git ls-files -s linux/airplay-setup.sh` run directly returns `100755`, which is what the guard
asserts. So the file is correctly committed and the guard is correct; `git` simply cannot run from
there in this environment. **Not touched** -- CLAUDE.md rule 6, suspect the instrument before you
fix it, and loosening this guard would delete a real protection.

### 4. ONE OWNER

**The decision at risk is "what the live audio looks like on screen", and it currently has one
owner spread across two files.** `gui_feat_playback.py` owns the spectrogram's fixed -33..+15 dB
window, the waterfall's colour ramp and transforms, the goniometer's axis cap and the VU dial's
scale; `gui_imgui.py` owns the scroll rate and the oversampling; `runtime_types` owns the wire
grid; `monitor` owns the normalisation.

**A C renderer that copies those numbers creates a second owner the moment either changes**, and
the symptom would be the laptop and the panel disagreeing about the same audio -- which is this
project's most-repeated bug shape in new clothes.

So, in THIS change and before any of them is copied: they move to
`src/corrector/display_constants.py`, the desktop reads them from there, and
`linux/display-constants.h` is GENERATED from that module with a test that fails when the two
disagree. Same discipline as `docs/MAP.md`, applied across the language boundary.

I am not creating a second owner of anything else: the renderer asks the service for every fact it
shows and re-derives none of them.

### 5. GUARD

Named, and in this change:

| guard | what it catches |
|---|---|
| `tests/test_display.py::test_the_c_header_matches_the_python_constants` | the two owners drifting -- the whole point of section 4 |
| `tests/test_display.py::test_a_rendered_frame_writes_nothing` | GOAL 2. Parses the render path for any write syscall, the same shape as `test_no_write_on_render.py`, which exists because opening a view once moved a real room's volume |
| `tests/test_display.py::test_the_renderer_never_opens_an_audio_device` | GOAL 3. The renderer is a client of the tap, never a second reader of a `hw:` capture that admits one |
| `tests/test_display.py::test_the_dim_ladder_keys_off_the_arbiter_and_not_the_level` | a screen that blanks during a quiet passage |
| `tests/test_pi_scripts.py::test_the_display_is_installed_from_the_repo` | the fix not surviving a reboot |

**`Watched it fail: yes` -- all eleven, each broken deliberately and restored:**

| the break | the guard that went red |
|---|---|
| `GON_MAX` 1.0 -> 2.0 without regenerating | `test_the_c_header_matches_the_python_constants` |
| `FEED_BANDS` 480 -> 256 | `test_the_wire_width_the_renderer_assumes_...` |
| `fopen()` added to `mode_bridge` | `test_a_rendered_frame_writes_nothing` |
| `state_save()` added to `mode_bridge` | `test_the_only_writer_of_persisted_state_is_the_housekeeping_thread` |
| an `snd_pcm_open` call added | `test_the_renderer_never_opens_an_audio_device` |
| the ladder keyed off `in_peak_db` | `test_the_dim_ladder_keys_off_the_arbiter_and_not_the_level` |
| `feed_live(want != W_DARK)` -> `feed_live(true)` | `test_going_dark_closes_the_telemetry_stream` |
| the request verb GET -> POST | `test_the_panel_has_no_write_path_to_the_appliance_at_all` |
| `VU_TAU_S` 0.30 -> 0.18 | `test_the_ballistics_are_a_time_constant_...` |
| the installer line removed from `pi-setup.sh` | `test_the_display_is_installed_from_the_repo_...` |
| `CPUAffinity=0-1` -> `2-3` | the same installer guard |

**Two of them found a fault in the guard rather than in the code, which is the point of doing it.**
`test_a_rendered_frame_writes_nothing` banned `printf` as a SUBSTRING and so fired on `snprintf`
formatting a label into a stack buffer -- a caller that does no I/O at all. A guard that fires on
the wrong thing gets loosened by the next person in a hurry, so it now matches on word boundaries
and says in a comment why `snprintf` is deliberately allowed. And the first attempt to break the
installer wiring did NOT turn the guard red: `pi-setup.sh` names the script twice and only the
first was edited, so the guard was right and the break was insufficient.

**Suite:** `7 failed, 1392 passed, 16 skipped`. The seven are the same seven that fail at HEAD on a
clean tree (section 3); the ten new tests all pass. Three existing `test_gui.py` guards had to
change: they asserted the LITERAL TEXT of the numbers that moved to `display_constants`, so each
now asserts the value AND that the source reads it from the owner, which is strictly stronger than
what it replaced. The behaviour they protect is unchanged.

## 10. OWNER SORT (persisted state)

Two fields are persisted by this change.

| field | sort | where |
|---|---|---|
| the selected mode | **appliance fact** -- it is the appliance's own screen, it must survive a reboot, and the desktop must never impose one | `~/.corrector/display.json` on the appliance, beside `volume.json` and `engaged.json` |
| the awake brightness | **appliance fact**, same argument | same file |

Neither goes in `settings.json`. Neither travels from the desktop. The renderer is the only writer
today; when the desktop or the phone page grows a control for either, it will request a change
over HTTP and the appliance will remain the owner -- the `volume.json` pattern exactly.

## 11. PERSISTS

| what | how it survives a reboot |
|---|---|
| the renderer binary | built by `linux/display-setup.sh`, called from `pi-setup.sh` |
| the service | `linux/antinode-display.service` in the repo; the installer substitutes the user and the state path |
| CPU placement | `ANTINODE_CPU_DISPLAY=0-1` in `linux/cpu-plan.conf`, read by the unit |
| backlight write permission | `linux/99-antinode-backlight.rules`, installed by `pi-setup.sh` |
| the mode and brightness | `~/.corrector/display.json`, written debounced off the render thread |

`tests/test_pi_scripts.py` asserts the installer installs what the repo carries, in this change.

## RT DELTA

This change adds no thread that carries samples, and opens no audio device. What it DOES add to a
machine that carries samples, and why each is off the deadline:

* **A continuous `/agent/live` client.** The Python tap now runs whenever the screen is awake,
  where before it ran only while somebody watched. This is the one real cost and it is
  **unmeasured** (section 3). It lands on CPU 0-1 with `spdif-decode`; cores 2-3 are `isolcpus`
  and the renderer is confined away from them by `ANTINODE_CPU_DISPLAY`. **The dark stage closes
  the stream**, so an idle screen costs nothing -- which is the mitigation, and it is testable.
* **The render loop touches no filesystem and writes no log line.** Counters accumulate on the
  loop; formatting, the mode file and the backlight write happen on a housekeeping thread, on a
  slow tick. `antinode-tee.c`'s pattern, for `antinode-tee.c`'s reason.
* **SCHED_OTHER, nice +5.** The display yields to everything. A dropped frame is invisible; a
  dropped sample is not.

## 13. OUTSIDE OBSERVATION

What the user sees if this worked: the panel lights up in landscape showing two VU meters that
move with the music, swiping cycles through the other modes, and an hour after the music stops the
screen is dark. What they should check for the failure this is most likely to cause: that the
music itself is unchanged -- no new dropouts, no glitches -- with the screen on and in LAB, which
is the densest mode.

`Verified by ear:` **N/A for this stage** (nothing in the signal path changes), and **not N/A**
for stage two, which moves the tap.

## Outcome, 2026-09-26: it is on the wall and it works

Console boot (`multi-user.target`), `antinode-display` installed and running. The spec's claim that
"the appliance boots to a service, not to a login" was false -- it booted to lightdm and labwc, and
`fuser /dev/dri/card0` settled in one second what the plan had reasoned about.

**Seven faults, every one found against the running appliance and none of them from reading the
source.** They are listed because the pattern is the point: each is locally sensible code.

| fault | what it looked like | root cause |
|---|---|---|
| both VU needles dead | meters at rest with music playing | a SECOND owner for dBFS -> dial units. The desktop maps -60..0; this mapped -20..0, and the programme sits at -21 dBFS |
| spectrogram a white block | "not working" | the shader sampled only the texture's ALPHA -- right for glyphs, wrong for an image |
| "engaged, stopped" while playing | permanent | `running` is the STRING "corrected"; it was read with a boolean parser |
| "7.1" shown while 2.1 played | wrong, but plausibly so | three different true facts -- profile 7.1, routing 6.1, driving 2.1 -- and only the first was shown |
| plots froze between songs | "stop updating" | `db: null` IS how the service says silence; the panels drew nothing. The feed was a measured 15.0/s throughout |
| swipes behaved randomly | "confused about how touch works" | on type-B multitouch the tracking id arrives BEFORE the first position, so the gesture start latched the previous gesture's endpoint |
| `cpu=99.9%` | alarming, and false | the counter divided WALL-CLOCK frame time -- almost all of it the vsync wait -- by the window. `/proc` said 9% |

**CPU: 9.7% -> 4.8% of one core**, verified against `/proc`, with the waterfall moved to a retained
mesh. One optimisation was reverted for being 2x faster and visibly worse (`GL_LINES` hairlines);
the finding is recorded in the code where the next person will try it.

`Verified by eye:` **yes** -- orientation, the meters tracking the room, the layout line, silence
between tracks, and the waterfall's recession, each confirmed by the owner at the panel.
