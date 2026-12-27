# Things DRC does that we don't

[DRC](https://drc-fir.sourceforge.net/) (Denis Sbragion, GPL v2+, 2002–2019) is the
long-running open-source room-correction package. Its changelog is twenty years of someone
solving the same problems we are, and several of its solutions are better than ours. Recorded
here from the version history rather than the source, so each item needs verifying against
the code before implementing.

Ordered by value-for-effort as judged from our own known weaknesses.

**Status, after working through all six.** Every item was checked against the code and
measured on the Femma (5 seats) and Tripla (3 seats) captures rather than adopted on
DRC's authority. Two items were real defects and are fixed (1, 5); two produced a new
capability that is registered but not yet the default (2, 4); one had nothing to fix and
the reason is recorded (3); one is declined with reasoning (6). Item 4's premise as
originally written here was **wrong** — see the correction in its section. Looking for
item 3 turned up an unrelated defect, the tap-budget creep, which is fixed.

Numbers below are from `tests/test_from_drc.py` and the bench in the commit message.

## 1. First-derivative continuity at limiting transitions — v2.5.0

> "Enhanced peak/dip limiting with first-derivative continuity at magnitude response
> transition points."

**This is a defect in ours.** We clip the correction against the boost ceiling with
`np.minimum(des_db, ceil)` (`design.py`, and `np.clip` in `parallel.build_target_db`). Where
the demand crosses the ceiling that produces a *kink* — the value is continuous but the slope
is not. A kink in a target magnitude becomes ripple in the filter that tries to realise it,
which is wasted filter effort and, in the parallel bank, wasted sections.

DRC blends across the transition so the first derivative is continuous. Cheap to adopt, and
it should show up directly in our `fit_rms_db` — the parallel fit's residual against its own
target.

**Done** — `design.soft_min_db`, a quadratic soft knee exactly C1 at both joins, used
against the boost ceiling in `design.py` and `parallel.build_target_db`. `knee_db=0`
reproduces the old hard minimum exactly. The prediction held: the pole bank's own fit
residual dropped 0.307 → 0.249 dB (Femma) and 0.410 → 0.359 (Tripla), 12–19%. Target
deviation moved the other way by a similar amount (2.13 → 2.20, 2.71 → 2.75), because a
soft knee also gives up ~0.75 dB of boost right at the ceiling. Both movements are inside
the 0.57 dB noise band, so this is a realisability improvement that does not translate
into a measurable end-result gain. Kept because the target is smoother; the knee width is
the thing to tune if the lost boost ever matters.

## 2. Frequency-dependent pre-echo sensitivity — v2.2.0

> "Sliding lowpass procedure added to pre-echo truncation inversion, much more similar to
> pre-echo sensitivity of our hearing."

Our `metrics.pre_ring_db` is a single broadband energy ratio. But pre-echo audibility is
strongly frequency-dependent — a few milliseconds of pre-ring at 2 kHz is far more audible
than the same at 40 Hz, which is precisely why our phase correction can afford tens of
milliseconds of budget in the bass. DRC weights the truncation by that sensitivity.

Two payoffs: a better pre-ring *metric* (ours currently under-penalises HF pre-ring and
over-penalises LF), and a better basis for spending the phase budget than the flat
reflection-arrival rule we use now.

**Both payoffs delivered, and the second one is the largest practical result of this
whole pass.**

*The yardstick.* Rather than borrow DRC's sliding lowpass, the sensitivity is derived
from the auditory filter's own equivalent rectangular duration. Analysing a band with a
Gaussian whose equivalent rectangular bandwidth is ERB(f) fixes the matched time constant
exactly: for a Gaussian amplitude response of width σ, ERB = σ·√π while the equivalent
rectangular duration of the power envelope is 1/(2σ√π), so

    tau(f) = 1 / (2 · ERB(f))

18.6 ms at 20 Hz, 14.1 ms at 100 Hz, 3.8 ms at 1 kHz, 0.55 ms at 8 kHz. Energy arriving
earlier than tau(f) is spread further than that band's auditory filter smears it anyway.

*The metric* — `metrics.pre_ring_erb_db`, reported relative to the floor an ideal impulse
shows through the same analysis, so 0 dB means "no worse than a perfect filter" and the
number is not an artefact of the analysis bandwidth. Combined as the worst band, with
bands more than 40 dB below the loudest excluded (the ratio is scale-free, so a band
carrying only numerical residue can otherwise take over the maximum — that gate does not
fire on any real filter here). Deliberately *not* the rule the design uses, so it cannot
merely agree with the stage it scores.

It immediately found something specific. The shipping FIR reads **+18.0 dB** worst-band,
and the per-band profile localises it: +11 dB at 30 Hz rising to **+16 dB at 39 Hz**, a
second bump of **+8.6 dB at 794 Hz**, and essentially nothing above 1 kHz. So the treble is
clean and the excess is a bass phenomenon — which the old broadband `pre_ring_db`
(−12.96 dB, one number) could not have told us.

*The design rule* — `design._fdw(rule="erb")`, registered as `excess_phase/fdw-erb`,
windowing each band to tau(f) but **capped by the cycles rule so it can only ever
tighten**. The measured crossover between the two rules is near 135 Hz: above it the
cycles ramp is already stricter, so this changes the bass only. Because the latency budget
is a consequence of the longest window rather than a separate setting, it falls out:

| | cycles (shipping) | erb |
|---|---|---|
| latency | 85.3 ms | **22.3 ms** |
| `pre_ring_erb_db` Femma / Tripla | 18.0 / 16.2 | **9.1 / 9.2** |
| `dev_target_db` Femma / Tripla | 2.726 / 3.453 | 2.798 / 3.447 |

Magnitude accuracy is unchanged inside the noise band. On the **stage's own objective** —
coherent excess phase still present in the corrected responses, measured by applying our
own `_robust_excess_spectrum` to room ⊛ filter, coherence-weighted RMS in degrees:

| band | uncorrected | cycles | erb |
|---|---|---|---|
| 20–40 Hz | 83 / 95 | 17 / 43 | **14 / 18** |
| 40–80 Hz | 137 / 111 | 45 / 51 | **33 / 37** |
| 80–160 Hz | 152 / 146 | **46 / 48** | 56 / 60 |
| 160–320 Hz | 167 / 165 | **20 / 35** | 22 / 41 |
| 320–640 Hz | 149 / 150 | **61 / 75** | 63 / 79 |

(Femma / Tripla.) The short window is *better* in the two octaves that matter most and
modestly worse from 80 Hz up. The deep-bass gain is not a paradox: a 150 ms window reaches
past the span over which the room's decay is coherent across seats, so the extra reach
fits position-specific detail that does not generalise. A shorter window is a form of
regularisation.

**Now the default**, and the reason it could not be before turned out to be a defect elsewhere.

The short window was making the correction *worse* on the synthetic multi-position room —
1.24 dB uncorrected, 0.93 with the cycles rule, 1.47 with audibility — which no
perceptual argument could excuse. Tracing it: windowing an all-pass in time cannot keep it
all-pass, so the excess-phase corrector leaves magnitude ripple, measured at 3.4–4.5 dB rms
raw and **2.3–2.8 dB after ERB smoothing with 8–10 dB peak-to-peak** — well above the ~1.2 dB
at which a broad spectral feature is audible, so not a technicality. The residual-magnitude
trim that follows exists precisely to null that ripple, and its clip was **±6 dB while
half-excursions reach 9**, so it could not express the correction and silently left the rest
in place. The shorter the window the larger the ripple, so the short rules were penalised
hardest — but the shipping rule was being limited too.

Raising the clip to ±18 dB (results saturate; ±24 is identical) gives, on that room:

| | before | after |
|---|---|---|
| cycles | 0.93 dB | **0.31** |
| erb | 2.05 | **0.38** |
| audibility | 1.47 | **0.31** |

Not a boost-cap risk, and checked rather than assumed — the trim moves the filter *toward*
`des_db`, which already respects the ceiling, and measured delivered peak boost stays
4.2–4.7 dB against a 6 dB setting at every clip value tried.

With that fixed the two rules tie on magnitude, and audibility wins on everything the window
is chosen for: `pre_ring_erb_db` 18.0/16.2 → **8.6/8.9**, latency 85.3 → **22.3 ms**, coherent
excess phase remaining at 20–80 Hz 38/51 → **27/31°**, magnitude deviation unchanged inside the
noise band. It still gives up ~4° in 300 Hz–1 kHz. `cycles` and `erb` remain selectable.

Still unheard. The measurements say it should be the default; a listening test would say
whether they are measuring the right thing.

## 3. Ringing truncation as its own stage — v2.5.0

> "Ringing truncation stage to remove excessive ringing caused by pre-echo truncation."

We bound the excess-phase correction but never explicitly truncate the ringing that the
bounding itself introduces. DRC treats these as two separate operations: truncate the
pre-echo, then clean up the ringing that truncation caused. Worth checking whether our
windowed excess-phase stage leaves this on the table.

**Nothing to fix, and the reason is worth keeping.** We already have both halves, in a
form that is arguably better than a heuristic window:

* the pre-echo truncation is tapered, not rectangular — `tukey(alpha=0.3)` on the
  extracted segment in `_excess_correction`;
* the clean-up after it is `design.py`'s residual-magnitude trim, which measures the
  ripple the FDW-windowed corrector actually left (it is not perfectly all-pass) and nulls
  it with a min-phase trim. That is DRC's ringing-truncation stage done from the measured
  residual rather than from a guessed window.

Measured directly: the delivered filter's tail sits at **−150 to −180 dB re peak** at every
truncation point, carrying 1e-13 to 1e-17 of the total energy. There is no ringing there to
truncate. Deleting the 4096 wasted taps (below) changed every metric by exactly zero, which
is the same fact from the other side.

### What looking for it did find: the tap budget was not a budget

`Correction.taps` was doing double duty as "the budget the design was asked for" and "the
current length", and every post-design stage truncates to `taps + latency_samples` and then
sets `taps = len(fir)`. So each stage let the filter grow by one latency:

    16384 requested -> 20480 out of design_channel -> 24576 after match_channel_pair
                    -> +4096 per verify -> refine cycle

A 16384-tap request was shipping at 24576 — 1.5x the convolution cost the user asked for,
with the exported filter longer than the tap count the UI states, and unbounded growth
across refinement rounds. `Correction.budget_taps` now carries the request separately and
every stage cuts against that; it is persisted in the profile, and reads as 0 (meaning
"use `taps`", i.e. the old behaviour) for profiles saved before it existed. Delivered
length is now 20480 = budget + latency, which is correct — the pre-ring is real content
that has to live somewhere.

## 4. Log-frequency weighting in the peak-limiting RMS — v3.2.0 / v3.2.1

> "New RMS computation method based on logarithmic frequency weighting of magnitude response.
> Enhanced filter magnitude response peak limiting accuracy."

⚠️ **The paragraph that was here was wrong.** It claimed `_fit_to_cap` measures overshoot
as an RMS on a linear rfft grid. It does neither: it uses `over.max()`, and it runs on the
log grid `design_channel_parallel` builds (`geomspace(15, 20000, 3000)`). A maximum has no
grid-density bias, so there was no limiter bug of the kind described. The claim came from
misreading the earlier `freqs=fr` fix, which was in the *reporting* path, not the fit.
Left in place rather than deleted, because a wrong premise recorded as fact is the thing
worth flagging.

**There is a real weighting bug next door, though.** `parallel.erb_weight` returns
`1/sqrt(ERB(f))`. Derive what "equal fit effort per critical band" requires: with
`N(f) = ERB(f)/df` grid points per critical band and weighted-least-squares effort going as
`N·w²`, equality needs `w = sqrt(df/ERB)`. The closed form is that expression with `df`
constant — **exactly right on a linear grid, and wrong on the log grid the parallel path
actually uses.** On a log grid `df ∝ f`, so the delivered allocation per critical band goes
as `1/f`: a ~30 dB tilt toward the bass across the audio band, arrived at by accident. The
docstring claimed per-critical-band allocation and did not deliver it.

Measured, with `erb_weight(grid_aware=True)`:

| | fit_rms_db | dev_target_db | direct_dev | interaural |
|---|---|---|---|---|
| as shipped, Femma | 0.2237 | 2.258 | 2.534 | 0.032 |
| grid-aware, Femma | **0.1867** | 2.275 | 2.540 | 0.032 |
| as shipped, Tripla | 0.2611 | 3.178 | 2.482 | 0.054 |
| grid-aware, Tripla | **0.2180** | 3.201 | 2.492 | 0.054 |

A 17% reduction in the fit's own residual on both captures, and perceptual metrics that
move by 0.02 dB against a 0.57 dB noise band. So: mathematically correct, and it does not
matter yet. Default left unchanged — `fit_rms_db` is self-referential, and the accidental
bass tilt happens to suit room correction, whose errors *are* in the bass. Exposed as a
documented flag so the tilt is now a decision rather than an accident.

## 5. Microphone compensation applied first — v3.1.0

> "Moved microphone compensation to procedure beginning."

We subtract the calibration mid-procedure (`db = db - cal.response_db(fr)` in `design.py` and
again in `parallel.design_channel_parallel`). DRC concluded it belongs at the very start.
Plausibly it matters because anything computed before compensation — noise floor, windowing
decisions, rolloff detection — is then made on a response that still has the microphone's
error in it. Our rolloff-knee detector is exactly that kind of consumer, and we already know
it is sensitive to what it is fed.

Cheap to test: compensate first, compare the detected knee.

**Tested, and the rolloff detector was already fine** — `design_channel` subtracts the cal
immediately after `_analyze_positions`, before smoothing, before rolloff detection,
before everything downstream of the magnitude. The detected knee does not move.

**But there was one place where it genuinely was inconsistent, and it is now fixed.** The
SNR term that drives β compared a *compensated* signal against an *uncompensated* noise
floor:

    noise_db = _noise_floor_db(irs, nfft)      # raw
    snr_db   = smooth - noise_db               # smooth already had the cal subtracted

An SNR is a ratio of two signals through the same microphone, so the mic response has to
cancel. Subtracting the cal from only one side gives `snr = true_snr − cal`, a bias equal to
the entire cal curve — a few dB across the band and more at the extremes. β then backs the
correction off in the wrong places. The noise floor is now compensated the same way.

Honest caveat: **this changes nothing on the captures we have.** The SNR term only engages
below 12 dB and these captures run 65–80 dB, so every metric is bit-identical. It will
matter on a noisy measurement — a quiet room, a short sweep, a cheap microphone — which is
exactly the case the pending cheap-mic-versus-UMIK comparison will produce.
`test_compensated_mic_error_does_not_change_the_design` pins the property at ~15 dB SNR,
where the bug does bite: a mic error the cal file describes exactly must not change the
design.

Also worth stating plainly, since it bounds how far this item can go: our cal files are
**magnitude-only** (frequency/dB text). "Compensate the IRs first", the fully literal
reading of DRC v3.1.0, would mean convolving a min-phase filter built from that magnitude
into the IRs — which *adds* phase the microphone never had. The excess-phase stage and the
sub-sample peak alignment run on the raw IRs and should keep doing so. There is no
correctness gap left here, only an unavoidable one.

## 6. Psychoacoustic target from the spectral envelope — v3.0.0

> "Optimized psychoacoustic target response computation based on spectral envelope of
> corrected impulse response."

Derives the target from the measured response's own envelope rather than using a fixed curve.
Substantially more work than the items above, and it changes what "target" means, so it is a
research item rather than a fix. Noted because it is the direction our rolloff-adaptive target
is already crawling toward.

**Declined, with reasons rather than for effort.** Two of them.

First, we already do the part that is clearly right. `_adapt_target_to_rolloff` derives the
*extremes* of the target — the bass knee and the top octave — from the measured envelope, so
we never demand output the speaker cannot produce. That is the specific case where following
the measurement beats a fixed curve.

Second, extending it across the whole band is probably wrong *for us*, not merely expensive.
DRC corrects a **single position** and its manual warns that positions "even few millimeters
apart" degrade the result, so its spectral envelope is dominated by the loudspeaker. Ours is
a power average over 3–5 seats, where the broad midrange envelope is dominated by the room.
Following it there means preserving the room's coloration — the opposite of the objective.
The narrower application is the better choice for a multi-position correction, and that is a
design decision, not a gap.

Revisit if a single-seat mode ever ships, where DRC's premise would hold.

## Also worth knowing

- **v2.7.0** inverts the excess-phase component by a *time-reversal* method; we use bounded
  coherence-weighted spectral construction. Different approach to the same problem, worth
  reading for comparison.
- **v2.6.0** added an ERB-scale approximation, so auditory-domain weighting has been in
  open-source correction since well before we did it.
- **v2.3.0** does soft-clipping gain limiting to avoid ringing at truncations — we have the
  equivalent (`-max_cut_db * tanh(-des_db / max_cut_db)`), so that one we did get right.


---

# The competitive landscape, from the same survey

Two findings that bear on the product rather than the algorithm.

**No open-source convolution engine designs filters.** CamillaDSP, BruteFIR, jconvolver /
zita-convolver, PipeWire's filter-chain, and the LV2 convolution plugins are all pure
*execution* engines. CamillaDSP's own README says filter design happens in "some dedicated
application" and points at rePhase, REW and DRC. So the split in this ecosystem is real and
long-standing: excellent engines, competent design tools, and nothing joining them up.

**Nobody appears to do measurement on the device.** CamillaGUI is a config editor and plot
viewer with no measurement or auto-EQ capability. The Pi distros that integrate CamillaDSP
(piCorePlayer, moOde) integrate it as an *execution* target — you still measure elsewhere.
This was the question that could have invalidated the appliance idea, and the survey did not
find anyone who has built it. Stated carefully: the survey covered engines thoroughly and
distros only in passing, so this is "not found" rather than "does not exist", and moOde /
Volumio / HiFiBerryOS deserve a direct check before we rely on it.

**A Pi is not remotely the bottleneck.** Documented CamillaDSP benchmark: a Pi 4 runs
8 channels of FIR at **262,000 taps per channel, 192 kHz, at about 55% CPU**. Our filters are
16,384 taps at 48 kHz. Two orders of magnitude of headroom, which also means the
convolution-versus-recursive CPU question we agonised over is irrelevant on this hardware.

**A licensing note worth knowing.** BruteFIR moved from GPL to ISC specifically, in Torger's
words, "to make it easier to use by commercial projects". If we ever want a permissively
licensed convolution engine, that is the one.

DRC's changelog shows v2.0.0 introducing a "pre-echo truncation inversion procedure loosely
derived from Kirkeby fast deconvolution", so DRC *does* use Kirkeby-derived inversion.

**Technique 6 is now settled, from the manual.** DRC states the same *goal* we do — "good
compensation of magnitude and phase of the frequency response of the direct sound, good control
of the magnitude of the frequency response of the stationary field" — but achieves it with a
**single** frequency-dependent window whose length shrinks with frequency. Not two separately
gated measurements with an independent target for each. So our construction does appear
distinct; the goal does not. No open-source implementation of the dual-target form was found
anywhere, and it appears in the closed paid Audiolense.

⚠️ **Before relying on that**: US9264834 (Harman International, granted 2016-02-16, expiry
2028-10-27, 22 claims / 3 independent) surfaced as possibly relevant to direct-versus-reverberant
targets. We have fetched it but not read its claims against our implementation. Do that before
promoting `source_domain/direct-field` out of experimental.

What DRC does NOT do, per its manual: multi-position averaging (it corrects a *single* position
and warns that positions "even few millimeters apart" degrade the result), modal or pole-radius
decay control ("modal" and "pole" return zero hits), multi-subwoofer optimisation, or interaural
matching. Its peak limiting is a filter-gain ceiling of about 6 dB, not an excursion model.
Those five remain ours.

**rePhase is not open source**, despite a stale SourceForge licence tag. The author, Thomas
Drugeon: "rePhase is free software, but not open source, and I intend to keep it that way."
SourceForge delisted it in 2018 for distributing binaries only. Do not treat it as prior art.


---

# What the wider GitHub survey found

**Our direct-field construction is not novel, and I mis-stated its novelty three times.**
XPDRC (`xPoiler/XPDRC`, published 2026-03-06) does "magnitude correction below Schroeder to
mitigate room modes across all channels separately" versus "quasi-anechoic magnitude correction
for mains above Schroeder ... for tone balancing without dulling the sound". That is our
architecture. It also explicitly names "Kirkeby regularized spectral inversion", multi-position
averaging over 9 positions, frequency-dependent windowing, and excess-phase inversion with
ringing-prevention. Ours differs in computing two separately *time-gated* magnitudes rather than
splitting in the magnitude domain at Schroeder — too thin a distinction to claim on.

⚠️ XPDRC is under a **custom non-commercial share-alike licence** (GitHub reports NOASSERTION),
so it cannot be copied from. Read it for ideas, not for code.

**Fixed-pole parallel filters have open-source precedent since 2012.** PORC
(`greenm01/porc`) ports Balázs Bank's fixed-pole parallel second-order filter work, placing
poles as `exp(-dwp/2) * exp(j*wp)` in `freqpoles.py` — pole-radius control, the same family as
our `parallel.py`. Useful prior-art evidence for our best-performing realisation. ⚠️ PORC has
**no licence file at all**, so it is legally "all rights reserved" — do not copy from it either.

**Also surveyed, briefly:** OptiMIMO (MIT, June 2026, zero adoption) does genuine Tikhonov MIMO
multi-subwoofer solving — the closest thing to the multi-source work we moved to the research
repo. MSO, the multi-sub tool the community actually uses, is closed source under CC BY-ND.
DecayCore / CamillaFIR markets "temporal decay control" and "phase-aware correction" but its own
technical docs do not support most of it, and its measurement engine is proprietary — a caution
about reading marketing as capability. pyroomacoustics simulates rooms rather than correcting
them; AutoEQ is headphones and uses plain unregularised subtraction with octave smoothing, not
ERB.

**No patent dispute, lawsuit, DMCA or cease-and-desist was found for any project surveyed** —
pyroomacoustics, AutoEQ, DRC, PORC, XPDRC, OptiMIMO, DecayCore, MSO, SubOptimizerGPU,
CamillaDSP, BruteFIR. That is the de facto safety evidence the survey was for. It is
absence-of-evidence, not clearance.
