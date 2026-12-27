# Refusing to excite a room mode

### Notes from building an open-source room-correction system, and what forty years of the literature says about where the remaining headroom is

> **Draft — not published. Every number in this post is stale and must be re-measured
> before it goes anywhere.** Four correctness fixes landed after this text was written:
> the modal no-boost mask was roughly four times too wide, the mask made the L/R matcher
> cut bass out of both channels, the speaker-rolloff detector was reading our own modal
> notch as the speaker's limit, and Max Boost was not actually a cap on any realization.
> All four changed the deviation, boost and bass-response figures quoted here. The
> loudness claim (3.91 dB -> 0.00 dB) is additionally circular and has since been
> re-checked against ITU-R BS.1770, which puts the honest figure at 0.11 dB spread with a
> -1.19 dB absolute bias. Current measured results live in `docs/algorithm-comparison.md`
> with error bars; treat that file as the source of truth and this post as prose awaiting
> a numbers pass.
>
> The central low-frequency algorithm described in §7 has been
> verified in simulation but not yet auditioned on real loudspeakers, and one validation
> experiment (§11) is outstanding. Numbers marked *simulated* are exactly that.

---

## 1. What this is

Antinode is an open-source room-correction system: measure a room with a calibrated
microphone, design FIR correction filters toward a chosen in-room target, and audition
them live through [CamillaDSP](https://github.com/HEnquist/camilladsp). It runs on
macOS, Windows and Linux, including a headless Raspberry Pi playback appliance.

This post is not a feature tour. It is an account of what we learned building it: which
parts of the published state of the art actually matter, four bugs that were more
instructive than the features, one genuine gap in the literature that we think is worth
attacking, and a new low-frequency algorithm that follows from taking that gap
seriously.

Two claims up front, because they frame everything else:

1. **Magnitude-domain room correction has been essentially solved since about 2008**, and
   the published evidence says the *derivation method* is not where audible differences
   live. Devantier, Hess & Olive (AES 124th Convention, preprint 7492, 2008) compared
   three quite different equalisation derivations in blind listening: all were preferred
   over no correction, and **none was reliably distinguishable from the others**. That
   result should discipline anyone claiming a better inversion.
2. **The remaining audible headroom is in low-frequency decay, spatial behaviour, and the
   objective function** — what you ask the filter to achieve, not how cleverly you solve
   for it.

---

## 2. The pipeline, and whose work it stands on

Almost nothing in the core pipeline is ours. It is worth being explicit about that,
because a lot of audio software presents forty-year-old signal processing as invention.

**Measurement.** Exponential sine sweep with an analytic inverse filter (Farina, AES
108th Convention, 2000; the swept-measurement idea goes back to Aoshima, *JASA* 69(5),
1981). Sub-sample arrival estimation by parabolic interpolation of the cross-correlation
peak — standard since Knapp & Carter, *IEEE T-ASSP*, 1976. We add recovery of the
playback/capture buffering delay from host DAC/ADC timestamps, which turns arrival times
into absolute distances.

**Frequency-dependent windowing.** A long analysis window in the bass for modal
resolution, shortening toward high frequencies to reject the noisy decay tail. The
refereed backbone is complex smoothing: Hatziantoniou & Mourjopoulos, "Generalized
Fractional-Octave Smoothing of Audio and Acoustic Responses," *JAES* 48(4):259–280,
2000. One implementation detail that matters and is easy to get wrong: **do not window
into the modal region.** Below roughly 200 Hz we use the full-length response;
windowing there discards the modal decay you are trying to measure and systematically
under-corrects the bass.

**Regularised inversion.** Tikhonov/Kirkeby regularisation (Kirkeby, Nelson, Hamada &
Orduña-Bustamante, *JAES* 46(11), 1998), with the regularisation weight β(f) driven by
inter-position variance, measured signal-to-noise margin, band edges, and an excursion
taper. Multi-position least-squares equalisation as a concept dates to Elliott & Nelson,
*JAES* 37(11):899–907, 1989.

**Bounded excess-phase correction.** A room response is not minimum phase (Neely &
Allen, *JASA* 66(1):165–169, 1979 — though read that paper narrowly: it is a numerical
study of synthetic image-method responses in one geometry). Full inversion of the
excess-phase component causes pre-ringing, so only a bounded, spatially-coherent part is
corrected; the precedent is Maamar, Kale, Krukowski & Daoud, "Partial Equalization of
Non-Minimum-Phase Impulse Responses," *EURASIP JASP* 2006:067467. Two audibility numbers
bound the design: backward masking of pre-echo is largely gone after about 5 ms (Dolan &
Small, *JASA* 75:932–936, 1984), and group-delay change is audible from about
−0.56/+0.64 ms (Liski, Mäkivirta & Välimäki, *IEEE/ACM TASLP* 29, 2021).

**Modal decay control.** This is the stage that most audibly improves boomy bass, and
almost no open-source corrector implements it. A room's poles are common to every
source–receiver pair; only the residues are position-specific (Haneda, Makino & Kaneda,
*IEEE T-SAP* 2(4):320–328, 1994). Pooling measurements to estimate one shared pole set,
then applying a cascade with the same pole angles at *reduced radius*, shortens each
mode's ring-down at every seat at once — and because both numerator and denominator have
roots inside the unit circle, the correction is minimum-phase: no pre-ringing, no
latency. The method is Mäkivirta, Antsalo, Karjalainen & Välimäki, *JAES*
51(5):324–343, 2003 (AES preprint 5480, 2001), with the estimator from Karjalainen et
al., *JAES* 50(11):867–878, 2002.

An analytical point from that literature deserves emphasis, because it is often muddled:
for an isolated pole pair, peak height is proportional to T60, so **decay and magnitude
are locked together** — the attenuation required to reach a target decay is exactly
20·log₁₀(T_target/T_original) dB. Halving decay costs 6.02 dB, and there is no second
mechanism. What differs between a decay-targeted filter and a magnitude notch is
*precision* (modal Q of 45–75 means −3 dB bandwidths around 1 Hz, where third-octave
fitting is seventeen bandwidths too wide) and *spatial validity* (a zero on a true room
pole reduces excitation everywhere; a notch fitted to one seat's magnitude fits that
seat's interference pattern).

**Target curves.** Selectable in-room targets — a gentle downward tilt with frequency,
plus optional shelves. The research consensus for the tilt traces to the Brüel & Kjær
listening-test work of the 1970s and the Harman research line (Olive/Welti).

---

## 3. Four bugs worth more than the features

The most useful engineering in this project came from things being wrong in ways that
were audible before they were understood.

### 3.1 Regularising toward silence

The textbook regularised inversion is

    G = T·M / (M² + β)

which is Tikhonov regularisation **toward zero**. Where β is large — a band edge, low
SNR, the excursion-protected sub-bass — this pulls the filter toward *silence* rather
than toward *leaving the signal alone*. On open-baffle speakers with a natural 20 dB
rolloff at 20 Hz, the correction **cut another 15 dB below that**. Excursion protection,
meant only to withhold boost, was actively removing bass.

The fix is to regularise toward unity:

    G = (T·M + β) / (M² + β)

β→0 still gives the full correction; β→∞ now gives 0 dB. Mathematically this is
Tikhonov regularisation toward a reference solution rather than toward the origin — a
standard construction in the inverse-problems literature, which is exactly why it is
worth writing down for audio: the silence-biased form is what everyone copies.

### 3.2 Scoring a metric with the metric

We changed playback level matching from a mid-band median to a program-loudness measure
summed over auditory bands, then reported that loudness drift between profiles fell from
3.91 dB to 0.00 dB.

That number is circular: the new method is *defined* as zeroing the new metric. The
honest support is different and weaker — the drift was noticed by ear before it was
measured, twice, as profiles switching audibly in level. The measurement that would
close the loop is an independent referee (ISO 532-3 loudness on rendered program, or
listener matching with repeats). We report the drift as a real bug that was really
fixed, and the 0.00 dB as a definition, not a result.

The broader lesson is the one every optimisation project eventually learns: **an
algorithm evaluated on the objective it optimises is not evaluated.** Our response was
architectural (§10).

### 3.3 A metric that moved when you looked at it harder

Our interaural-mismatch metric read 1.51 dB on a 320-point evaluation grid, 0.95 dB at
1024 points, and 0.88 dB at 4096. A sparse logarithmic grid *samples* narrow dips
instead of letting the auditory smoother average them, inflating every deviation
measure. The grid is now 2048 points, past the knee. Had we not checked, every algorithm
comparison would have carried a grid-dependent bias.

### 3.4 Correcting a target that guaranteed failure

This one is from the new algorithm and is the most interesting. §7 designs source drive
weights that leave a room mode unexcited while still delivering a target response at the
listening position. We set that target to preserve the *naive* response — the obvious
choice, since the stage is meant to redistribute bass rather than change its level.

It made the mode worse: measured excitation rose 6 dB, and stayed wrong even given a
24 dB effort budget. The reason is embarrassing in hindsight. **At a mode's peak
frequency, the seat response essentially *is* the mode.** Demanding that it be preserved
demands that the resonance be preserved. The two constraints were contradictory and the
solver did as it was told.

The fix is to make the seat target follow the smoothed trend (third-octave, phase kept),
so broad level and tonal balance are held while the resonance is free to disappear.
After the change, the same case reduced modal excitation 4.3 dB while requiring **no
boost at all** — peak filter gain +0.0 dB. A constraint that looked conservative was
the thing preventing the result.

---

## 4. Where the literature has a hole

Room correction has a comprehensive review of its own: Cecchi, Carini & Spors,
"Room Response Equalization — A Review," *Applied Sciences* 8(1):16, 2018, with roughly
281 references. Reading it alongside the primary sources, one absence stands out.

**No published room-equalisation method uses an auditory-domain quantity as its error
norm.** Psychoacoustics enters the field in exactly three ways: as the *resolution of the
design basis* (fractional-octave, Bark or ERB smoothing; warped and Kautz filters — see
Bank, "Warped, Kautz, and Fixed-Pole Parallel Filters: A Review," *JAES* 70(6):414–434,
2022); as the *shape of a time-domain target* (masking-shaped windows in the
impulse-response-reshaping literature — Kallinger & Mertins, ICASSP 2006; Mertins, Mei &
Kallinger, *IEEE TASLP* 18(2):249–259, 2010); and as *hard constraints* (gain caps, delay
below the echo threshold). The review's own catalogue of instrumental measures — spectral
deviation, energy decay relief, D50, C80, EDT, direct-to-reverberant ratio — is entirely
dB- or energy-domain. No loudness model. No excitation pattern. And its "emerging topics"
section does not list one.

The distinction matters and is easy to blur: auditory *smoothing* is common; an auditory
*objective* is absent.

It is not absent because it is a bad idea. Hearing-aid fitting has optimised per-band
gain against Moore–Glasberg loudness models for two decades — NAL-NL2 (Keidser et al.,
*Audiology Research*, 2011) is literally "choose gains by optimising a loudness-model
objective under constraints." Same mathematics, different field, no contact.

We took three cheap steps into that space.

**Auditory boost allocation.** Boost is capped at its ERB-smoothed value (bandwidths per
Glasberg & Moore, *Hearing Research* 47, 1990), so no headroom is spent on boost narrower
than a critical band. A deep narrow null is not resolved as spectral shape, is the least
position-robust part of the response, and is the least fillable. Cuts keep full
resolution, because a narrow *peak* is audible where a dip is not (Bücklein, *JAES*
29(3):126–131, 1981). Note the ERB profile is the opposite of fixed-fraction smoothing:
roughly half an octave at 100 Hz narrowing to a sixth of an octave at 10 kHz.
*Measured effect: it saves 0.08–1.17 dB of peak boost across three real captures — near
nothing on a well-behaved measurement, about a decibel on a difficult one. It is
insurance, not a headline.*

**Interaural matching as a design objective.** Independent per-channel correction lets
the channels diverge wherever their regularisation differs — a null in one channel that
β refuses to fill, absent in the other. But the ear is far more sensitive to an
interaural level difference (just-noticeable around 0.5–1 dB) than to both channels being
equally off-target; a shared deviation is a tonal-balance choice, whereas a difference
pulls the phantom image sideways frequency by frequency. So we correct the difference
harder than either channel's absolute flatness: ERB-smoothed, bounded, applied
symmetrically so it costs no level, and clipped to the boost budget. The nearest
published relative is Bahne & Ahlén, *IEEE/ACM TASLP* 24, 2015, which optimises
inter-channel similarity but asserts rather than tests the perceptual case.
*Measured on three real captures: interaural mismatch fell from 1.80/1.27/1.77 dB RMS to
0.44/0.54/0.60 dB — from well above the just-noticeable difference to at it.*

**Program-loudness level matching.** Playback level cancels each profile's program
loudness, summed over auditory bands, so switching profiles does not change perceived
volume. This one is mostly *evaluation infrastructure*: level mismatch is the single
largest confound in informal listening comparison, and removing it is what makes an A/B
worth running at all.

### An honest caveat on all three

Two of these results come from single-position captures, and interaural mismatch measured
at one microphone point conflates three things: genuine channel mismatch (broadband,
visible in the first few milliseconds), real placement asymmetry in the steady
transmission (correctable, and robust at low frequencies), and position-specific comb
filtering from early reflections. ERB smoothing does *not* remove the third in the
mid-band — a one-metre path difference gives a comb period comparable to the auditory
bandwidth at 2–3 kHz — and above roughly 1 kHz a single microphone point does not
predict either ear, since the ears are 17 cm apart. Part of that 1.8 dB may be fitted
noise. The fix is to derive the high-frequency part of the trim from a short-gated
quasi-anechoic response and gate the rest by across-position coherence; that work is
pending a multi-position capture.

---

## 5. What the physics forbids

Several attractive ideas are not merely hard but foreclosed, and knowing which saves a
great deal of time.

**Single-source dereverberation does not work outside a tiny volume.** Radlović,
Williamson & Kennedy, *IEEE T-SAP* 8(3):311–319, 2000: the region over which inverse
filtering achieves 10 dB of reverberation reduction is a sphere on the order of a tenth
of a wavelength — centimetres at kilohertz frequencies — and *outside* it performance can
be worse than no equalisation at all. Kallinger & Mertins (ICASSP 2006) found that with
one loudspeaker and ten microphones they could not observe any important influence of the
equaliser. Two channels are not meaningfully more robust than one.

**Which is why every credible system is band-split.** Half-wavelength spacing is 1.7 m at
100 Hz and 17 cm at 1 kHz. A stereo pair is adequately dense to control the sound field
below a couple of hundred hertz and hopeless above it. So the honest architecture is:
correct exactly below the transition region, statistically above it. The question "should
we deliberately over-fit one seat?" is therefore not open — it is answered per frequency
by the wavelength.

**Sound-field reconstruction needs far more microphones than anyone will place.** Verburg
& Fernandez-Grande, *JASA* 143(6):3770–3779, 2018: in a damped listening room, 102
microphones in 0.52 m³ reconstruct 1.43 m³ up to 1 kHz; in a reverberant room the useful
ceiling drops to a few hundred hertz, and going from 35 to 102 microphones did not help
at single points, because the limitation is the field's lack of sparsity rather than
undersampling.

**And spatial averaging over a head buys very little.** Mäkivirta & Lund (AES 141st
Convention, paper 9630, 2016; 12 rooms, 432 measurements) measured mean differences of
0.07/0.19/0.33 dB between a single point and a spatial average over ±0.1/0.25/0.5 m.
This is why our capture wizard asks for *seats* 40 cm apart rather than a tight cluster
around one head: a tight cluster is nearly the same measurement five times, and
positions must be far enough apart to decorrelate the interference pattern if the design
is to distinguish a real channel mismatch from one spot's comb filtering.

**Decay, unlike magnitude flatness, has a calibrated stopping point.** Level-controlled
experiments give audibility thresholds for modal decay: Fazenda, Stephenson & Goldberg,
*JASA* 137(3):1088–1098, 2015 report roughly 0.51 s at 63 Hz, 0.30 s at 125 Hz and 0.12 s
at 250 Hz for music; Avis, Fazenda & Davies, *JAES* 55(7/8):611–622, 2007 give an
absolute threshold near Q ≈ 16; Antsalo et al. (AES 116th, preprint 6083, 2004) found
that at 50 Hz even a 2 s decay went unnoticed. Magnitude flatness has no equivalent —
which is itself an argument for using decay as the dial. Our modal stage now scores
itself against those thresholds rather than damping as hard as it can.

A tempting apparent contradiction in that literature resolves on normalisation. Toole &
Olive (*JAES* 36(3):122–142, 1988) and Olive et al. (*JAES* 45(3):116–128, 1997) held
*peak level* constant, where low-Q resonances inject more energy over a wider band and
are more detectable, so thresholds *rise* with Q. Fazenda's group compensated level and
used transient program, where high Q means long decay and decay is what is heard, so
detectability *rises* with Q. Both are right in their own normalisation, and the
practical rule follows: equalise magnitude peaks toward target *and* damp decay where it
exceeds the thresholds.

---

## 6. Structural observations

Some patterns only become visible after reading the literature and the patent record
together.

**Patents cluster where infringement is observable, not where the physics is
interesting.** What is currently live is multi-source low-frequency control, sensing and
setup automation, and nonlinear driver protection. Core single-channel linear
time-invariant correction — the actual acoustics — passed out of patent by the early
2020s. That is not because it stopped mattering; a pure-DSP method claim is hard to
detect inside a competitor's product and easy to design around, whereas claims that
recite a microphone, a trigger and a classifier map onto observable product behaviour.
The consequence is encouraging for open source: **the structurally under-patented zone is
sophisticated design objectives inside one- and two-channel correction** — precisely
where §4 found the literature's hole.

**The academic and commercial branches do not cite each other because they optimise
different things.** Papers minimise norms; products minimise setup time and support
load. A vendor's compressed prior over a population of rooms is not a lesser algorithm —
it is an engineering answer to "the customer will not place a microphone at nine
positions." An open project inverts that constraint: one room, unbounded patience,
verifiable placement. Fleet priors versus bespoke depth. Neither can easily do the
other's job.

**Products cannot publish their objective functions**, for competitive and liability
reasons, so the market cannot select on fidelity — which is why marketing converges on
"AI" while the companies' own technical documents describe genetic algorithms and
gradient descent on biquad coefficients. As of mid-2026 we could not verify any consumer
correction product that uses a neural network in its correction path. The most literally
machine-learning approach in the field is a fuzzy c-means clustering scheme from 2001.

**A cautionary tale about chilling effects.** The modal-decay work of §2 was published in
September 2001, patented, never shipped in the patent holder's own product line, and the
foundational patent was ultimately abandoned for unpaid maintenance fees. Net effect:
plausibly no enforceable protection, no products, and two decades in which nobody built
open modal-decay correction. Patents are cheap to chill with and expensive to challenge.
That asymmetry is the strongest argument we know for publishing openly and early.

---

## 7. The new algorithm: refusing to excite a mode

Everything above is prior art plus engineering. This section is the part we believe is
new.

### 7.1 The idea

Near an isolated resonance, the transfer function from source *s* to any point **x** is

    H_s(x, ω) ≈ ψ_m(x) · c_{m,s} / (jω − s_m) + …

where the pole s_m and the mode shape ψ_m(**x**) belong to the room, and c_{m,s} is how
strongly source *s* couples into that mode. With N independently driven sources carrying
complex weights **q**, the mode is excited in proportion to

    c_m · q.

Choose **q** *orthogonal to* **c**_m and that inner product is zero — so the mode is not
excited **anywhere in the room**, because the position-dependent factor ψ_m(**x**)
multiplies a zero.

This is categorically different from what magnitude correction or even modal decay
control does. Decay control shortens a mode's ring-down. This declines to ring it in the
first place, and its spatial validity is structural rather than statistical: it does not
depend on which positions were measured.

### 7.2 Why it is measurable from very few seats

The residue of mode *m* for source *s* measured at seat **x** is r_{m,s} =
ψ_m(**x**)·c_{m,s}. The seat-dependent factor is common to all sources, so the
*direction* of the residue vector in ℂᴺ is **independent of microphone position**. For
two sources this reduces to a scalar invariant:

    ρ_m = r_{m,L} / r_{m,R} = c_{m,L} / c_{m,R}

ρ_m is a property of the room and the loudspeaker placement, not of where the microphone
was. Per-source sweeps — which every capture already contains — are enough to classify
every mode. In practice we estimate it at several seats anyway and use the *disagreement*
between them as the confidence measure: a mode whose coupling direction differs between
seats is one where the modal model is failing (overlapping modes, a seat near a nodal
surface, a misidentified pole), and the correct response is to decline to act.

### 7.3 What two sources can and cannot do

The null requires **q** ∝ [1, −ρ_m]:

- **ρ_m ≈ −1** — anti-phase coupling, typical of odd-order lateral modes where the
  speakers sit on opposite sides of a nodal plane. The null is ordinary common-mode
  drive. Nullable, and cheap.
- **ρ_m ≈ +1** — in-phase coupling: even-order lateral modes and *every* front-back and
  vertical mode. The null is pure differential drive, which radiates almost nothing
  toward a centre seat. **Not nullable with two front loudspeakers.** These modes fall
  through to decay control.

An honesty note that belongs beside the idea: in a *perfectly symmetric* room, symmetric
mono bass already fails to excite anti-phase modes — the naive drive is already
orthogonal. The real content of the stage is measuring a real room's asymmetry and
applying the exact complex trim that turns an approximate null into a real one. Expected
benefit therefore scales with asymmetry, which should be measured rather than assumed.

### 7.4 Adding a subwoofer changes the character of the problem

Each frequency provides N complex degrees of freedom. An exact null costs one; meeting a
target at the listening position costs one.

- **N = 2**: one null plus the seat target, nothing spare. In-phase modes are
  unreachable, because their null direction and the seat constraint are nearly parallel.
- **N = 3** (two mains and a subwoofer): the null space is two-dimensional, and
  generically contains drives with non-zero seat pressure. **In-phase modes become
  nullable** — including the front-back axial modes that are often a room's worst
  offenders. *Simulated: the same in-phase mode that two sources cannot null at all
  (achieved depth −0.0 dB) is nulled by more than 20 dB with three, with the seat target
  still met exactly.*
- **N = 4**: enough constraint budget that modal overlap stops binding.

Sub placement becomes an actionable measurement rather than folklore: what matters is
that the sub's coupling pattern *differs* from the mains', and the identification
measures exactly that.

### 7.5 The design as an optimisation

At each frequency we solve

    min  qᴴWq + Σ_m λ_m(ω)|ĉ_mᵀq|²    subject to    hᵀq = T(ω)

with the closed-form Lagrange solution, one small linear solve per bin:

    q = A⁻¹h* · (hᵀA⁻¹h*)⁻¹ · T,     A = W + Σ_m λ_m ĉ_m* ĉ_mᵀ

- **h** is the measured per-source transfer at the listening position, and T the target —
  one equality constraint, following the *smoothed* trend rather than the raw response
  (§3.4).
- **λ_m** is a per-mode null penalty, active only within that mode's own bandwidth, so
  the correction is surgical: between modes the drive returns to its naive distribution.
- **W** is a per-source effort/excursion weight. It is also, quietly, the bass
  management: between modal bands the solution reduces to the minimum-effort vector that
  delivers the target coherently at the seat, which *is* per-frequency level, phase and
  delay allocation across mains and subwoofers, derived from measurement. There is no
  designed crossover point.

Note what the objective does **not** contain: any term measuring pressure error at
sampled positions. The room enters as physics-derived constraints; measured positions
estimate the modal parameters and their confidence rather than serving as error samples.

Degrees of freedom are spent in priority order: the seat constraint always; then nulls
ranked by audibility (level at the seat × decay time × classifier confidence); then
minimum weighted effort. Where a null and the seat constraint conflict, the required
drive rises sharply — that is the signal to null partially rather than gut the level, so
the penalty is backed off and the problem re-solved.

### 7.6 Lineage

The honest ancestry is not commercial room correction but **identification-based active
noise control with secondary sources** (the enclosure-control work of Nelson and Elliott,
late 1980s). It differs from that too: this is feed-forward on program audio from an
identified model, with no runtime error microphones. The modal expansion itself is
classical acoustics.

---

## 8. The prior-art landscape

We researched this carefully, and the results shaped the design. Presenting them
factually seems more useful than the usual silence.

**Two caveats, stated plainly.** First, neither the authors nor the AI systems that
assisted this research are lawyers; this is engineering analysis, not legal advice, and a
freedom-to-operate opinion requires qualified counsel and formal claim construction.
Second, and more importantly: *expiry dates and legal-status fields are checkable facts;
claim scope is not.* Everything below in the "dates" column was verified against patent
office records; every statement about what a patent *covers* is a lay reading of
published descriptions and should be treated as unverified.

**Expired, and therefore public domain.** The two modal-equalisation patents underlying
our decay-control stage have expired — one serving its full term in June 2025, the other
lapsing earlier for unpaid maintenance fees.

> **Correction.** The sentence above originally continued "with no continuations", and
> that was wrong. A later claims-level search found a **live successor granted in 2019
> and running to roughly 2036**, whose broadest claims recite no room, no mode and no
> measurement — only "delay a copy of the input, invert its phase, add it back". Our
> stage is very likely still clear, because it modifies pole *radii* rather than summing
> a delayed inverted echo, and because those claims recite a two-path architecture we do
> not have. But "the family has expired" was an overstatement built on reading
> descriptions instead of claims, which is the exact error this section warns about. See
> `docs/patent-watch.md`.

So has the multi-position clustering family from the
early 2000s (one member only in February 2026 — note that patent term adjustment can
push expiry years past a naive filing-plus-twenty calculation, so the arithmetic is worth
checking rather than assuming). The regularised-inversion and crosstalk-cancellation
filings of the 1990s have expired. We could find no indication that the exponential
sine sweep method was ever patented.

**Live, and clustered.** Multi-source low-frequency control optimised over multiple
listening positions is actively patented, with several families running into the 2030s
and one to 2040. Sum-and-difference mode-selective equalisation, fleet-scale calibration
matching, room classification from a device microphone, room-change detection from
echo-canceller drift, and model-based excursion protection are all live. This is the
cluster described in §6.

**What we did about it.** Our low-frequency spatial stage is the mode-classified
projection of §7, whose inputs, objective, measurement geometry, guarantee and failure
mode all differ from least-squares fitting of measured seats — see the comparison in
§7.5. Whether that distinction is legally as well as technically meaningful is not
something we can determine, and we do not claim it is. What we can say is that we
designed toward the formulation we think is *better acoustics*: a closed-form,
physics-derived drive constraint that holds away from the microphone positions, rather
than a numerical fit that holds near them.

**A note on licensing.** For a project whose subject matter is this patent-adjacent,
Apache-2.0 — with its contributor patent grant and defensive termination — is a better
choice than MIT, which carries no patent provisions at all.

---

## 9. Where this is honestly worse than the commercial state of the art

A release that only lists strengths is not trustworthy.

1. **Secondary seats.** Multi-position least-squares demonstrably reduces error across a
   sofa. We optimise one seat exactly; other positions benefit through the nulls (which
   are global by construction) but their non-modal residual is uncontrolled. A
   multi-subwoofer commercial system will measure several decibels better seat-to-seat
   variance at the frequencies our nulls do not cover.
2. **The transition region.** The modal model degrades exactly where mode density rises,
   so between roughly 80 and 200 Hz we fall back to conventional variance-regularised
   magnitude EQ — i.e. we are ordinary precisely where methods that never assumed a model
   degrade gracefully.
3. **Model risk.** A misidentified coupling direction aims a null wrongly and can make
   some locations *worse* than no correction — a failure mode that sampled-pressure
   fitting cannot have at its own sample points. Consistency filtering, confidence
   gating and the verification sweep exist to buy this down, and they cost aggressiveness.
4. **No online adaptation.** Move the sofa and the filters are stale until you sweep
   again. Continuous recalibration needs an always-on microphone.
5. **Excursion protection without driver parameters.** We know a measured rolloff and a
   policy weight, not a motor model, so we are conservative — which costs deep-bass
   output that a parameterised system could safely extract. Guessing driver parameters is
   worse than not having them: manufacturing tolerance on suspension stiffness is around
   ±30%, and voice-coil resistance varies −30%/+60% over operating temperature.
6. **Latency.** Long low-frequency FIRs cost tens of milliseconds. IIR-only products win
   for lip-sync-critical use.
7. **Two-source systems.** Without a subwoofer, in-phase modes get decay control only.
   The algebra genuinely rewards adding one — which is a more honest reason to recommend
   a subwoofer than the usual.

---

## 10. Keeping ourselves honest

Given §3.2, we built the evaluation apparatus before building more algorithms.

**A per-stage algorithm registry.** Stage implementations are addressed by
`(kind, variant, version)` and are immutable: behaviour never changes under an existing
identifier, so a saved profile's recipe means the same thing next year. The shipping
pipeline is a *pinned* recipe, never "the latest", and a test asserts the pin — a new
algorithm cannot become the default by accident. Experimental variants can be auditioned
but are refused as a device default.

**One evaluator, imported by no design stage.** It always returns the whole metric
vector — deviation from target, interaural mismatch, peak boost, pre-ring energy,
excursion-weighted low-frequency effort, seat spread, and model error — so a variant that
improves one number while wrecking another has nowhere to hide. Comparisons flag any
regression beyond a measurement-noise band. Seat spread returns *undefined* rather than
zero for a single-position capture, because that is the honest answer.

**A closed loop.** After correction we re-measure through the running filters and report
two numbers: deviation from target, and **achieved versus predicted**. The second is the
only metric in the suite that is not self-referential — it audits the model rather than
the wish. A bounded refinement pass folds the remaining error back in, gated to where the
model error is small, because chasing what the model cannot explain is how you overfit
one microphone position. *Measured on a simulated model error: 4.07 dB → 1.89 dB in one
pass, within the boost budget.*

**Listening tests sized for the question.** Our first blind test used 8 trials, which can
only detect near-perfect discrimination — at n=8 you need 7 correct for p<0.05, and power
to detect a genuine 75% preference is around 37%. Comparing corrected against
uncorrected is also a waste of trials, since that difference is obvious. The useful
comparison is between corrected profiles, gated first by an audibility test and then by
paired preference, with adaptive elimination so trials are not spent on settled
comparisons. This is also where the program-loudness matching of §4 earns its keep: an
unmatched A/B measures loudness preference.

---

## 11. What is validated, and what is not

**Measured on real captures (three rooms/configurations):** the unity-biased inversion
against the textbook form (deviation from target 2.99 vs 3.67 dB, with less pre-ring);
interaural matching (1.80/1.27/1.77 → 0.44/0.54/0.60 dB RMS); auditory boost allocation
(0.08–1.17 dB of peak boost saved); loudness drift between profiles (3.11–3.91 dB,
eliminated by construction); flatness improvement toward target (28–37%); and correct
refusal to chase a missing tweeter (maximum 1.2 dB of boost above 10 kHz against a
response 21 dB down).

**Simulated only:** the mode-classified nulling. The classifier recovers known coupling
directions and is invariant across synthetic seats; the constrained solve nulls a mode
exactly while meeting the seat target; three sources null an in-phase mode by more than
20 dB where two cannot touch it; and the realised filters are surgical (unity outside
the bass to ±0.5 dB) and stay inside the boost budget.

**Not yet done, and required before we would publish this as a result:**

1. **Across-seat coupling dispersion from real multi-position measurements.** Our
   invariance test scales both channels' responses, which verifies the *algebra* — the
   ratio is invariant by construction. It does not verify the *physics*: that coupling
   directions estimated at genuinely different seats agree despite noise, overlapping
   modes and model error. That dispersion figure is simultaneously the validation and the
   most informative plot in this post, and it is missing.
2. **Listening.** Nothing here has been auditioned on real loudspeakers.
3. **The three-source result on hardware.** The headline claim needs a subwoofer.

We would rather publish this list than omit it.

---

## 12. Reproducing any of it

The project is open source. Measurements, profiles and the algorithms that produced them
are stored together; every correction records the target, source measurement, filter
length and algorithm recipe. The metric suite is versioned so old scores are never
silently compared with new ones, and design is deterministic — same inputs, byte-identical
filters.

If you want to check a specific claim, the tests are organised by the property they
assert rather than by module, and the numbers quoted in this post come from scripts run
against the stored captures rather than from memory.

---

*Written alongside Claude (Anthropic), which did the implementation, literature research
and patent-record retrieval described here. The errors in §3 were found by reading the
code and the measurements adversarially; two of the four were found by a second model
reviewing the first model's work, which is a workflow we would recommend.*
