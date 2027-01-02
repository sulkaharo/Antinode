"""Every number two live views of the same audio must agree on. **This is the only copy.**

The desktop reads these directly; `linux/display-constants.h` is GENERATED from them by
`scripts/gen-display-header.py`, and `tests/test_display.py` fails when the two disagree.

**Why a module rather than the numbers where they were used.** The appliance grew a second live
view -- the Touch Display 2 -- written in C, which cannot import Python. The numbers it needs were
spread across four files: the spectrogram's colour window and the waterfall's ramp in
`gui_feat_playback`, the scroll rate and the history grid in `gui_imgui`, the wire grid in
`runtime_types`, the normalisation band in `monitor`. A C renderer that COPIED them would be a
second owner of each, and the symptom -- the laptop and the panel drawing the same audio
differently -- is this project's most-repeated bug shape wearing new clothes (AGENTS.md, "One owner
per hardware fact"; the display's reference level had SEVEN owners once).

So the rule here is the one `docs/MAP.md` already lives by: one source, everything else generated,
and a test that goes red on drift.

Nothing in this module may depend on imgui, on numpy beyond `_WF_GRID`, or on anything that is not
available on the appliance.
"""
from __future__ import annotations

# ---- the history buffer and its scroll ---------------------------------------
#
# The two wants genuinely conflict: smooth motion needs a constant advance per frame, a meaningful
# time axis needs the advance proportional to elapsed time, and frames are not isochronous. The way
# out is a quantum SMALLER than a pixel -- four source rows per displayed pixel, so the scroll is
# positioned to a quarter of a pixel by shifting whole rows, which is what a nearest-neighbour
# sampler can express. Three earlier attempts traded one want for the other.

#: Source rows held per displayed pixel.
OVERSAMPLE = 4

#: Scroll rate in pixels a second, independent of the frame rate. The time axis therefore has a
#: fixed, stated length in every mode and at every panel size.
PX_PER_S = 60.0

#: Rows a second the history advances by.
ROWS_PER_S = PX_PER_S * OVERSAMPLE

#: Seconds per row.
ROW_DT = 1.0 / ROWS_PER_S

#: History capacity in rows: four per pixel for a tall panel, plus slack.
WF_FRAMES = 2560

#: Points in the history's fixed log-frequency grid. Every stored row shares this x axis, so a new
#: frame costs one interpolation instead of a re-smooth.
WF_GRID_N = 200
WF_GRID_F0 = 20.0
WF_GRID_F1 = 20000.0

#: Frequency bands each waterfall trace is split into, so colour follows energy ACROSS a trace and
#: not merely per frame.
WF_BANDS = 12

# ---- the spectrogram ---------------------------------------------------------

#: The spectrogram's colour window, dBFS relative to the midrange median.
#:
#: **Fixed, and it has to be.** Any adaptive scale recolours the whole history the moment it moves,
#: which reads as the past changing -- worse than a badly chosen constant. It can be fixed only
#: because the spectrum arrives normalised to `NORM_BAND` (below), so 0 dB is the midrange by
#: construction; measured on a real capture, the 5th-95th percentile spans -19..+9 dB.
SPECTROGRAM_LO_DB = -33.0
SPECTROGRAM_HI_DB = 15.0

#: Columns the spectrogram bins its history into. A 1/6-octave spectrum of music is spiky enough
#: frame to frame that at 200 columns the speckle is all that can be seen.
SPECTROGRAM_COLS = 64

# ---- the waterfall's colour ramp ---------------------------------------------

#: Level -> colour: deep blue, cyan, yellow, red, as (position, r, g, b) in 0..1.
#:
#: Piecewise-linear through four stops rather than a perceptual map: the job is to make energy
#: legible at a glance across a receding stack, and a monotone ramp of hue plus brightness does that
#: with no dependency and no table.
WF_COLOR_STOPS = (
    (0.00, 0.07, 0.10, 0.32),      # near-silence: deep blue, recedes
    (0.45, 0.10, 0.62, 0.75),      # cyan
    (0.75, 0.95, 0.80, 0.25),      # yellow
    (1.00, 0.93, 0.27, 0.22),      # loud: red
)

#: How far back the stack reaches, as a fraction of the plot's dB span.
WF_LIFT_FRAC = 0.42

#: How far the oldest trace is compressed toward the centre of the log axis. This is what makes the
#: stack a trapezoid rather than a parallelogram, and therefore what makes it look like it is going
#: away from you rather than sliding sideways.
WF_PERSPECTIVE = 0.26

# ---- the goniometer ----------------------------------------------------------

#: Widest the goniometer's axis may go. Beyond this the figure stops growing and only the loudest
#: peaks clip outside the view, which is deliberate: a stable scale is what makes the figure's size
#: mean anything.
#:
#: The tap carries full-scale samples ([-1, 1]) and the rotated mid/side axes reach sqrt(2) for
#: full-scale mono, so the cap sits near there. It was 0.05 -- tuned for an attenuated desktop
#: source and about 24 dB too low, so every full-scale AirPlay stream drew entirely outside the box.
GON_MAX = 1.0

#: Where the goniometer's axis starts, and the floor it releases back to.
GON_INIT = 0.03

#: How long the trace must stay a full two octaves inside the axis before it steps down one
#: power of two, seconds.
#:
#: **The panel needs this and the desktop does not, which is a real difference and not an
#: oversight.** Expand-only is right -- a decaying peak hold was tried on the desktop and still
#: tracked the music, because peaks arrive every few frames and anything that follows them at all
#: keeps breathing. The desktop gets away with never shrinking because it RESETS when playback
#: stops, and a laptop app is opened and closed. The panel is never closed and its source never
#: stops, so the axis ratcheted to full scale during one loud passage and stayed there: measured
#: on the appliance with the programme at -61 dBFS peak, the figure was 0.1% of the radius. A tiny
#: dot in the middle, reported as exactly that.
#:
#: Two octaves of hysteresis, not one, so it cannot oscillate: releasing needs `peak < lim/4`, and
#: after the step `peak < newlim/2`, so a further step needs a genuinely quieter programme. The
#: figure settles between a quarter and a half of the radius and the axis changes at most once
#: every `GON_RELEASE_S`.
GON_RELEASE_S = 6.0

#: Frames in one goniometer trace: about 11 ms at 48 k, which is what `/agent/live` carries. A
#: vectorscope shows the CURRENT trajectory; a longer window overlays so many cycles of broadband
#: material that the figure fills in solid whatever the signal is.
GON_FRAMES = 512

#: Perceptual radial compression exponent (`r_disp = (r / lim)^GON_GAMMA`). A linear vectorscope
#: axis pins on transients (12-18 dB crest factor) and shrinks the stereo body and ambience into
#: the middle 15-25% of the circle; `0.55` lifts quiet stereo width while keeping exact phase angle.
GON_GAMMA = 0.55

#: Number of recent frames kept in the goniometer's fading phosphor persistence trail (~200 ms at
#: 30 Hz), giving the continuous stereo cloud of a studio vectorscope.
GON_TRAILS = 6

#: Correlation below this is a polarity error worth calling out by name; above the second, the
#: programme is mono.
GON_POLARITY_DB = -0.2
GON_WIDE = 0.2
GON_MONO = 0.98

# ---- the analogue VU dial ----------------------------------------------------
#
# `level` is 0..1 across the dial: 0 rests at -20, and 0.80 is 0 VU.

#: Half the needle's sweep, in degrees.
VU_ARC_DEG = 50.0

#: Where the red over-0 arc begins, in dial units.
VU_RED_FROM = 0.80

#: The scale, as (label, position). `test_display` checks the C header carries the same seven.
VU_TICKS = (("-20", 0.00), ("-10", 0.30), ("-7", 0.44), ("-5", 0.55),
            ("-3", 0.66), ("0", 0.80), ("+3", 1.00))

#: The bottom of the meter's range in dBFS. Full scale (0 dBFS) is full deflection.
#:
#: **This is the dial's UNITS, and it had two owners for eight days.** `gui_data._db_to_frac` has
#: always mapped -60..0 dBFS onto 0..1; the panel renderer was written with its own -20..0 mapping
#: and 0 VU at 0 dBFS, which is a different instrument wearing the same face. Found on the
#: hardware 2026-09-26 with TOSLINK playing at -20.9 dBFS: the desktop's needle sat just under
#: -3 VU and the panel's was pinned at rest, because -20.9 is exactly the bottom of the range the
#: panel thought it had. Reported as "the vu meters are not working".
#:
#: A value crossing a module boundary needs its space named (CLAUDE.md, UNITS). This one is
#: ABSOLUTE dBFS in, dial units 0..1 out, and `db_to_frac` below is the only conversion.
VU_FLOOR_DB = -60.0


def db_to_frac(db: float) -> float:
    """Absolute dBFS -> dial position, 0..1. The ONLY place this conversion exists."""
    return max(0.0, min(1.0, (float(db) - VU_FLOOR_DB) / (0.0 - VU_FLOOR_DB)))


#: Needle ballistics as a TIME CONSTANT, seconds, not a per-frame coefficient.
#:
#: The desktop does `n += (level - n) * 0.18` once per frame, so its needle's speed depends on the
#: frame rate and a dropped frame changes the physics. A panel that can run at 60, 30 or 1 fps
#: cannot do that. 0.30 s is the classic VU integration time (IEC 60268-17).
VU_TAU_S = 0.30

# ---- how a spectrum is levelled ----------------------------------------------

#: The engine's PRE-FADER level, dBFS, above which it is unmistakably playing something.
#:
#: ONE fact with two consumers, which is why it has one name. It was TAP_BYPASS_DB, named after
#: the first of them; the second made that name wrong.
#:
#: 1. NO TAP: the engine is playing while the tap hears nothing, so the tap is not on the programme.
#: 2. SLEEP: nothing is playing, so the panel may dim. In analog direct the arbiter ALWAYS reports
#:    "HDMI" -- the ADC is the default input and always produces samples -- so "a source is chosen"
#:    never ends and the panel never slept: a whole day of nothing but `start -> awake` in its log.
#:
#: PRE-FADER, not the output level, because the knob moves the output. Measured on the appliance,
#: 2026-09-26:
#:
#:     playing   loudest output  -34 dBFS, fader -18.0  ->  pre-fader  -16 dBFS
#:     silent    loudest output -105 dBFS, fader -10.5  ->  pre-fader  -94 dBFS  (the chain's floor)
#:
#: The fader moved 7.5 dB between the two readings. A threshold on the output would have moved with
#: it, and turning the room down far enough would dim the panel mid-song. -60 sits 34 dB above the
#: floor and 44 dB below the programme.
#:
#: It replaces the rule that "playing" is never a level. That rule exists so a quiet passage cannot
#: blank the screen, and it still holds where it matters: this is judged only against the minute-long
#: DIM_AFTER_S, and a film does not sit below -60 dBFS pre-fader for a minute.
ENGINE_PLAYING_DB = -60.0

#: How long the panel holds its last live picture through a gap before it declares silence, s.
#:
#: The panel's own, and it exists for two reasons that were both visible in the room. Every null
#: frame from the tap switched the spectrum and the goniometer straight into their "silence" or
#: "no tap" states, so every pause between phrases flashed a label: reported as "flips to the no
#: source mode very aggressively from short silences". And in analog direct the graphs follow the
#: television's optical copy, 165 ms BEHIND the engine, so on every resume the engine is loud while
#: the tap is still silent -- which is exactly the no-tap condition, shown for a blink each time.
#:
#: Held for the INSTANTANEOUS panels only. The waterfall and the spectrogram are history and keep
#: recording the quiet as it happens; a held picture there would be a record of something that did
#: not occur. Three seconds is long enough to span a gap between tracks and short enough that a
#: real pause still says so.
SIGNAL_HOLD_S = 3.0

# ---- the STAGE view ----------------------------------------------------------

#: How long the STAGE view averages each speaker's energy before it works out where the image is, s.
#: The dot then follows that direction on a critically damped spring with omega = 2.2 / this, so one
#: number sets the dot's whole feel.
#:
#: Chosen by the owner from an animated mockup, 2026-09-27: the first cut computed the direction from
#: the meters' fast levels every frame and was "very nervous"; 300 ms was their pick on a slider that
#: ran from 100 ms to 2 s. The meters and the transient rings are NOT averaged -- only the dot is.
STAGE_TAU_S = 0.30

#: Where a speaker sits around the listener, degrees, 0 = straight ahead, positive = to the right.
#: Keyed by the routing's speaker NAME, ITU-R BS.775-style for the surround pairs and the usual
#: +-150 for the rears. A name missing from here has no position: the stage lists its level but
#: leaves it out of the plan and the direction, rather than inventing a place for it. Real measured
#: angles would be an appliance fact in hardware.json; none are stored today.
SPEAKER_ANGLES = {"FL": -30, "FR": 30, "C": 0, "SL": -90, "SR": 90, "RL": -150, "RR": 150,
                  "BL": -150, "BR": 150, "SBL": -150, "SBR": 150, "BC": 180}

#: ITU-R BS.1770 channel weights, for the STAGE dot. The loudness standard counts the fronts and the
#: centre at 1.0 and the surrounds at 1.41 (+1.5 dB), and leaves the LFE out. The dot already leaves
#: the sub out; with these it points where a listener hears the balance rather than where raw
#: energy sits. A speaker counts as a surround from this angle outward -- BS.1770 names Ls/Rs, and
#: a 6.1 or 7.1 room has more than two speakers behind the fronts.
STAGE_SURROUND_WEIGHT = 1.41
STAGE_SURROUND_FROM_DEG = 60

#: Where a PROGRAMME channel images, degrees -- not where this room's speakers happen to be. A 5.1
#: stream's RL/RR are its surrounds, which ITU-R BS.775 puts at +-110; in a 7.1 stream, which also
#: carries SL/SR at +-90, they are the backs at +-150. `remote_telemetry.programme_layout` applies
#: that rule. The LFE has no position.
PROGRAMME_ANGLES = {"FL": -30, "FR": 30, "C": 0, "SL": -90, "SR": 90, "RL": -110, "RR": 110}
PROGRAMME_BACK_DEG = 150

#: The STAGE dialogue readout: the programme's centre channel against its surrounds, dB, each
#: averaged over STAGE_TAU_S in the power domain. Above CLEAR the dialogue stands out; between CLOSE
#: and CLEAR it is close to the ambience; below CLOSE the ambience is louder than the speech. These
#: are starting values from the mockup, not measured on films yet -- expect to tune them.
DIALOGUE_CLEAR_DB = 6.0
DIALOGUE_CLOSE_DB = 0.0

#: The HAZE view: a spectrum per programme channel on this many log-spaced bands, drawn as rings
#: from the centre (HAZE_F0) to the edge (HAZE_F1). A 4096-point transform, because 24 bands do not
#: need more resolution and the cost is six transforms a frame; the lowest band is coarser than the
#: rest (11.7 Hz bins), which a haze can afford.
HAZE_BANDS = 24
HAZE_F0 = 20.0
HAZE_F1 = 20000.0
HAZE_FFT = 4096
#: How fast a band's glow falls back, s. The rise is immediate, as on the meters.
HAZE_RELEASE_S = 0.25

#: The band whose median is subtracted to make a programme spectrum comparable frame to frame.
#: `monitor._norm` owns the operation; this owns the numbers, because the spectrogram's fixed
#: colour window is only meaningful against this exact band.
NORM_BAND_LO_HZ = 200.0
NORM_BAND_HI_HZ = 2000.0

#: Floor for the live spectrum's expand-only auto-range. A quiet band in a normalised programme
#: spectrum can sit 90 dB down, and because the range only ever grows, one quiet passage would
#: otherwise pin the axis there for the rest of the session.
LIVE_YLIM_FLOOR_DB = -66.0
LIVE_YLIM_INIT = (-30.0, 6.0)

# ---- the panel ---------------------------------------------------------------

#: The Touch Display 2 is 720x1280 NATIVE PORTRAIT. Landscape is a 90-degree rotation the renderer
#: applies in its projection; no plane rotation property is assumed to exist.
PANEL_W = 1280
PANEL_H = 720

#: The dim/dark ladder, seconds. Defaults; they are appliance facts and settable.
#:
#: "Playing" is the arbiter's answer AND the engine making sound (ENGINE_PLAYING_DB). Never the
#: tap: in analog direct that is the television's optical copy, which can be off while the ADC
#: plays. Judged only against these minute-long timeouts, so a quiet passage does not blank it.
DIM_AFTER_S = 60.0
DARK_AFTER_S = 900.0
TOUCH_WAKE_S = 30.0

#: Backlight as a percentage of the node's own max_brightness.
DIM_BRIGHTNESS_PCT = 10
AWAKE_BRIGHTNESS_PCT = 100

#: One write per GESTURE, not per event: the mode is saved once the hand has been still this long.
#: The cost is stated plainly -- a power cut within this window loses the last mode change, which is
#: cheaper than the SD wear and the jitter. `knob.py` makes the same trade for the same reason.
PERSIST_DEBOUNCE_S = 2.0

#: How often the renderer reports its counters. Aggregated onto a slow tick because a line per
#: frame, or per event, is what made `antinode-tee` 86 per cent of every log line on this system.
REPORT_TICK_S = 10.0


def wf_grid():
    """The history's log-frequency grid. numpy, so the desktop and the tests share one array."""
    import numpy as np
    return np.geomspace(WF_GRID_F0, WF_GRID_F1, WF_GRID_N)
