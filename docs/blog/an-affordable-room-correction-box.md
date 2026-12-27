# The room correction box that should already exist

### Notes on building an open-source alternative to a €1000 upgrade path

> **Draft — not published.** Numbers here are measured and current, but the hardware
> configuration described in §7 has not been built or tested, and there is no listening
> test beyond informal impressions. Nothing in this post should be read as a product
> announcement.

If you play music through loudspeakers in an ordinary room, the room is changing the sound
more than your speakers are.

Sound leaves a speaker and hits walls, floor and ceiling, and the reflections arrive back at
your ears milliseconds later, adding to and cancelling the original. At low frequencies the
room behaves like an organ pipe: certain notes get trapped and boom, others cancel out
almost entirely. Measured in a typical living room, the bass varies by **20 to 30 decibels**
depending on the note and where you sit — a difference of ten times in loudness between one
bass note and the next. Some notes ring on for a second after they should have stopped, which
is what people mean when bass sounds "boomy" or "one-note".

No loudspeaker fixes this, at any price. It isn't the speaker; it's the room.

**Room correction** is the practice of measuring what the room does with a microphone, then
applying the inverse as a digital filter before the sound reaches the speakers — so that the
room's boom gets turned down, its ringing gets shortened, and what reaches your ears is
closer to what was recorded. It is the single biggest improvement most people can make to a
hi-fi or home-cinema setup, and the underlying maths has been in the audio engineering
literature since the 1990s.

What it costs to actually do, today, is the problem.

---

## 1. The gap

If you want proper correction you are choosing between a licensed DSP platform bundled with
a receiver you may not want, a standalone processor plus a licence, or a miniDSP box plus a
correction licence plus a measurement microphone plus a Windows PC to run the tooling. The
cheapest credible path lands around a thousand euros, most of it software licence, and the
licence is usually tied to the hardware you bought it with.

Meanwhile: a Raspberry Pi 5 is inexpensive, a DAC+ADC HAT adds a modest amount,
[CamillaDSP](https://github.com/HEnquist/camilladsp) is a free, excellent, actively
maintained convolution engine that runs on it comfortably, and a USB measurement microphone
costs less than a decent interconnect. Every component of a correction box is already cheap
and free.

There is also a free path today, and it is worth being precise about why it is not enough.
You can measure with [REW](https://www.roomeqwizard.com/), export filters, and load them into
a convolver. People do, and it works. But the process is genuinely difficult: many windows and
parameters, decisions you need to already understand the theory to make, no guidance on whether
what you just produced is any good, and a long feedback loop between changing something and
hearing the result. It is a toolkit for someone who already knows what they are doing, and
getting a *good* result out of it is a project rather than a task.

So the missing piece is not the maths. It is the part that decides what filter to build without
asking the user to know why, tells them plainly what is wrong with their room and what it could
and could not fix, and turns the whole thing into five minutes instead of a weekend. That is
what we are building, and it is where we think the real gap is — not in the filter design,
where the open-source work is already good, but in everything around it.

---

## 2. Standing on public ground

An open-source correction system is possible at all because most of the foundational work is
now in the public domain. Worth spelling out, because "room correction is patented" is
something people say, and it is not really true — what is patented are specific methods, and
the important early ones have run their term.

**Regularised inversion** — the core operation, turning a measured response into a filter
without demanding the impossible — traces to Kirkeby, Nelson and Hamada's work in the
mid-1990s, published in the *JAES*. An earlier version of this post called that "academic
publication, prior art rather than property", and that was sloppy: there *was* a patent,
US5862227, filed July 1997 and granted January 1999 to Adaptive Audio Limited with those same
authors as inventors. A 1997 filing runs out around 2017, so it is very likely expired — but
"the academics published it so nobody owns it" was an assumption, not a finding, and it is
exactly the assumption this section is supposed to warn against.

**Modal equalisation**, the technique that shortens how long a resonance rings rather than
merely flattening its peak, was patented by Genelec. Both of those patents are now dead: one
served its full term to June 2025, the other lapsed early for unpaid maintenance fees. The
underlying research — Mäkivirta, Karjalainen and Välimäki, and Haneda's common-acoustical-pole
modelling before it — was published in the journals throughout the 1990s.

**Multi-position averaging** — measuring several seats and correcting their average rather
than one chair — was claimed by Audyssey, in the family underpinning MultEQ. Those have
expired too; the parent went out in March 2026. That one is now not merely harmless but
actively *useful*: a published expired patent is prior art, so it helps establish that
weighted averaging across listening positions is common property.

**Crosstalk cancellation** filings from the 1990s have expired. The **exponential sine
sweep**, which is how essentially everyone measures a room, appears never to have been
patented at all.

**Fixed-pole parallel filters** — our best-performing realisation, a bank of second-order
sections whose poles are placed analytically and never fitted — has been in open source since
2012, in PORC, which ports Balázs Bank's published work and places poles explicitly in
`freqpoles.py`. Bank's papers are from 2007 and 2008. Well-trodden ground.

There is also the evidence of what has simply been shipped. **DRC** (Denis Sbragion) has
distributed regularised inversion, frequency-dependent windowing and full mixed-phase
correction — separating minimum-phase from excess-phase components by homomorphic
deconvolution and correcting both — under GPL v2 **since 2002**, with a psychoacoustic
target-computation stage added in version 3. Twenty-plus years of public distribution with no
visible enforcement is not a licence, and a patent holder ignoring a hobbyist project says
little about what happens to a commercial appliance. But it is meaningful in a second, stronger
way: a technique published and shipped in 2002 is **prior art**, and a later patent claiming it
has a validity problem. That argument has real legal weight, where "nobody sued" has little.

That is a large and genuinely free foundation. A careful implementation of *only* expired
and published methods would already be a good room-correction system.

### The part a naive reading gets wrong

We initially wrote that Genelec's modal-equalisation family "has expired, with no
continuations". That was wrong, and it is instructive about how this kind of reasoning fails.

There is a live successor, granted 2019 and running to roughly 2036, and its broadest claims
mention no room, no mode, no microphone and no measurement — only signal structure: delay a
copy of the input, invert its phase, add it back. Claims that abstract are broad by
construction.

Our modal stage is very likely still clear of it, because it modifies the *radii* of measured
poles rather than summing a delayed inverted echo, and because those claims recite a two-path
architecture we don't have. But we only know that because we went and read the claims. We had
been reading *descriptions*, which is how you end up confidently wrong.

Two other things we learned the same way. A summarising tool once returned an independent
claim that **does not exist** — plausible-sounding language about separating direct and
reflected components — which, had we believed it, would have talked us out of a technique
that turned out to be unencumbered. And a manufacturer's own datasheet contradicted another
revision of itself, so "the datasheet says" needs a revision number attached.

None of this is legal advice, and we have not cleared large parts of several portfolios.
Where we found risk we changed the design; where we found none, we wrote down which specific
claim element we are relying on, so a future change that breaks the argument breaks a test
rather than passing silently.

---

## 3. What we are not claiming

Being clear about this early, because the field is full of overclaiming.

We are not claiming a breakthrough algorithm. The pipeline is careful and it includes some
things the cheap options don't do — modal decay control, bounded excess-phase correction,
interaural matching, a driver-aware boost ceiling — but the differences between good
implementations are small, and we have measured them rather than asserted them. On real
captures, the gap between our best and second-best realisation is under 1.4 dB of RMS
deviation, and several comparisons we ran came out as statistical ties.

We are not claiming it sounds better than the commercial options. We have not run a
controlled listening test. That is an honest gap, not a modest one.

What we are claiming is that this should not cost a thousand euros, and that a careful
open-source implementation on cheap hardware can be genuinely good.

---

## 4. What the correction actually does

Six stages, each doing something the previous one can't.

**Frequency-dependent windowing.** A long analysis window in the bass, for modal
resolution; a short one at high frequencies, to reject the noisy decay tail. Then power-
averaged across every measured seat, which gives a magnitude that is robust to exactly the
interference nulls that move when you do.

**Regularised inversion toward a target.** `G = (T·M + β)/(M² + β)`, where the
regularisation `β(f)` rises with inter-seat variance. The effect is that the filter refuses
to fill nulls it cannot fill and backs off where the seats disagree with each other — one
term doing the work of a pile of heuristics.

Note the `+β` in the numerator. Without it, regularisation pulls the correction toward
*zero* rather than toward *unity*, and the result is a system that cuts your deep bass by
15 dB below the speaker's natural rolloff. We shipped that bug and had to be told the bass
sounded wrong before we found it.

**Bounded excess-phase correction.** A coherence-weighted all-pass stage that tightens
group delay, touching only the part of the excess phase that is consistent across seats.
Chasing the rest buys pre-ringing in exchange for a number on a graph.

**Common-pole modal decay control.** This is the one that separates real correction from
EQ. A room's resonances are poles shared by every source–seat pair, so they can be estimated
from pooled measurements and then *shortened* — not merely flattened. Magnitude EQ lowers
the height of a 63 Hz peak; this reduces how long it rings, which is what makes bass sound
one-note.

**A driver-aware boost ceiling.** Tell it your bass driver's cone area and Xmax and the
boost limit becomes real cone excursion instead of a flat number of dB. On an open baffle
the maximum SPL falls at **18 dB per octave** going down — 12 from constant-excursion
physics plus 6 from dipole rolloff — so a flat dB cap is simultaneously too generous at
25 Hz and far too stingy at 60. Measured on a real 15-inch driver, the physics-derived
ceiling allowed 9.3 dB at 40 Hz where a flat 6 dB cap allowed 6, and allowed **0 dB** at
25 Hz where the flat cap would have permitted 3.1.

**Interaural matching.** The difference between your two channels is far more audible than
a deviation both share — an interaural level difference is detectable from about half a
decibel. So the channels are matched to each other in the auditory domain as an explicit
objective. Measured, this takes the L/R mismatch from 0.31 dB to 0.03 on a five-seat
capture.

---

## 5. Which correction to use, and why TV changes the answer

There is one choice the user has to make, and it is not really about sound quality. It is
about **delay**.

Correcting a room's *frequency response* — turning down the boom, filling what can be
filled — costs nothing in delay. Correcting its *timing* is different. A room smears
different frequencies to arrive at slightly different moments, and undoing that requires the
filter to react to sound it hasn't received yet. There is exactly one way to buy that:
delay everything, so the filter has a head start. It is a real improvement and it has a real
price.

Measured on our own hardware, the four things a user can pick:

| Correction | Delay | Good for |
|---|---|---|
| Magnitude only, convolution filter | **0 ms** | anything, including video |
| Magnitude only, recursive filter bank | **0 ms** | anything, including video |
| Recursive bank + timing correction | **20 ms** | music; usually fine for video |
| Convolution + timing correction | **85 ms** | music only |

Twenty and eighty-five milliseconds sound similarly small. They are not, and the difference
only shows up when there is a picture.

Audio arriving late against video becomes noticeable to most people somewhere around 45 ms
and is plainly objectionable past about 100 — a talking head whose lips lead the sound.
So 20 ms is comfortably inside tolerance; **85 ms is not**. For music with no picture, 85 ms
is completely inaudible: it is a fifth of the delay you get from sitting a metre further back.

The interesting part is that this matters *more* for the box we want to build, not less. An
HDMI or AVR setup can negotiate lip-sync automatically, and most TVs have an audio-delay
setting to compensate by hand. But a box sitting in an **analog** signal path has no way to
tell the television that the sound is late, and the television has no way to find out. There
is nothing to negotiate. The delay you choose is the delay you get.

So the honest advice for an analog correction box is: **if a screen is anywhere in the
system, use one of the zero-delay options.** They are not a lesser choice — the timing
correction is worth around 0.4 dB on our measurements and it is the least perceptually
proven part of the whole pipeline. A music-only system can have it for free.

That is also why the default is what it is. The recursive filter bank reaches full
correction with 20 ms where the convolution path needs 85, because its long memory does part
of the work that would otherwise have to be bought with delay. Same job, quarter of the
price.

*(A footnote on the engineering, since it confused us too: none of this delay comes from
choosing convolution over recursive filters. A convolution filter designed to be
minimum-phase is causal and adds no delay at all — measured, 0 samples. The 85 ms is the
timing-correction budget, and a recursive design doing the same job pays it too. We had this
muddled internally before measuring it properly, and while measuring it we found that asking
for zero timing correction crashed rather than giving you a zero-latency filter.)*

---

## 6. The measurement, and where it can lie to you

Most of the difficulty in this project has not been designing filters. It has been learning
not to fool ourselves.

Every algorithm looks best on the metric it happens to optimise, so there is exactly one
evaluator, no design stage imports it, and it always returns the whole vector of metrics —
flatness, interaural match, peak boost, excursion effort, pre-ringing — so an improvement
cannot be reported without its cost.

That discipline paid for itself repeatedly:

- A metric read 1.51 dB on a sparse frequency grid and 0.88 on a dense one. The grid, not
  the algorithm.
- Our seat-to-seat spread metric turned out to be **mathematically incapable** of scoring a
  single-channel correction — the same filter is added at every seat, so it cancels out of a
  standard deviation across seats. It read 4.219 corrected against 4.221 uncorrected. We had
  cited it as evidence.
- We estimated the measurement noise band by resampling: **0.57 dB** on the headline metric,
  where the placeholder had been 0.1. Most differences we had been quietly pleased about were
  inside the noise.
- And then the reverse error: that 0.57 dB band applies to *unpaired* comparisons. For two
  designs evaluated on identical seats, the seat-selection variance cancels, and a properly
  paired test resolved an effect of **0.380 ± 0.046 dB** that the unpaired band had been
  calling a tie.

One idea died outright. We built an event-driven scheme that predicts modal ringing from a
transient and fires a synthesised burst to cancel it, gated so the burst hides under
forward masking. The mechanism works — a single burst cut a 35 Hz tail from 0.54 s to
0.17 s. But forward masking releases in about 200 ms while modal ringing lasts about 1000,
so of 197 packets worth firing, **one** could be hidden. The zero-latency filter we already
had beat it, −8.0 dB against −4.1. Writing that down was more useful than shipping it.

---

## 7. Why a Pi, and why analog in

Here is the part that changed our mind about what this project is.

Every desktop version of this software has the same worst step: to correct audio from other
applications, you must install a virtual audio driver. BlackHole on macOS, VB-CABLE on
Windows with a reboot, a null sink on Linux. It is the one thing an installer should not do
silently, it is where setup goes wrong, and it is a strange thing to ask of someone who just
wants their speakers to sound right.

Put an ADC on the box and the entire problem disappears.

With an analog input, audio arrives as audio. There is no virtual device, no default-device
juggling, no reboot, no "which app is playing to what". The box sits in the signal chain the
way a miniDSP does: source in, corrected signal out. Nothing to install on the computer,
because there is no computer in the path.

And if the measurement microphone plugs into the same box, the loop closes: measure,
correct, and play from one appliance, with a phone or laptop used only as a screen. That is
one fewer requirement than the commercial equivalents, which generally still need a Windows
PC to run the measurement tooling.

So the target is an SD-card image. Write it, boot it, open a page in a browser, run the
wizard from your listening seat, done.

One hardware constraint we learned rather than assumed. Analog *program* input is
straightforward. Analog input for the **microphone** is not: measurement microphones are
condenser types needing phantom power, which a bare line-level ADC input does not supply. This
is why every existing Pi measurement workflow — including HiFiBerry's own, on their own
combined DAC+ADC boards — uses a **USB** microphone instead. So the likely shape is analog in
and out for the music, USB for the mic.

A survey of what already exists found the appliance itself to be genuine white space. moOde,
piCorePlayer and DietPi all expect you to measure on a PC with REW and import the result;
Volumio can play a sweep but the capture and design happen on a phone or PC. The closest
existing thing is HiFiBerryOS, which does run the sweep and capture the microphone *on the
Pi* — but then uploads the measurement to HiFiBerry's own cloud server to compute the filter,
and offers only a choice among preset target curves. There is even a 2022 Volumio feature
request asking for exactly the self-contained version, which the plugin maintainer declined as
too complex.

**None of this is built yet.** The current release runs on macOS with the Pi as a
playback-only appliance, and the analog-input path is a plan, not a measurement. The
specific HAT to standardise on is undecided; ADC quality, input headroom and the added
A/D–D/A latency all need checking against real hardware before any of this is a claim.

---

## 8. What we still do not know

- **No controlled listening test.** Everything above is measurement.
- **Windows and Linux are untested on hardware.** The code paths are complete and covered
  by tests, but tests verify our logic, not those platforms' behaviour.
- **How good a cheap microphone has to be.** Correction quality depends on the microphone's
  own accuracy, most of all in the bass where we are making six-decibel decisions. A
  well-calibrated inexpensive mic may be entirely sufficient; we are about to find out, and
  it matters more for accessibility than any algorithm here.
- **Fixed-seat repeatability.** Our noise estimate covers which seats you measured, not how
  much a repeated sweep at one seat varies.
- **Patent landscape.** We read claims rather than abstracts, found no genuine risk for what
  we ship, and recorded three design constraints that keep it that way. But large parts of
  several portfolios remain unsearched, and that is an unknown rather than a clearance. Not
  legal advice.

That last section is longer than we would like. It is also the reason to trust the rest of
it.

---

## 9. Where the remaining headroom is

Three honest observations about what is left, because the interesting question is not "can we
tune this further" but "what is still un-exploited".

**A room is linear, and that is a harder ceiling than it sounds.** At listening levels, a
room is a linear time-invariant system to a very good approximation. Measure its impulse
response and you have characterised it *completely*. Which means that for a fixed set of
loudspeakers and a fixed seat, the best possible correction is already determined — there is
no hidden physics left to model. A cleverer nonlinear or time-varying processor is not
accessing more physics; it is departing from it. That is exactly what our
counter-excitation experiment discovered the expensive way.

**The real wall is degrees of freedom.** You have as many independent controls as you have
independently driven loudspeakers, and no algorithm changes that count. We proved this to
ourselves accidentally: our seat-to-seat spread metric turned out to be mathematically
unable to respond to a single-channel filter, because the same correction is added at every
seat. One filter cannot make seats that disagree agree. **Adding a subwoofer buys more
correction than any amount of mathematics**, and that is worth saying plainly in a project
that could easily spend a year on the mathematics instead.

**What is genuinely unexploited is not in the transfer function.** It is in what a single
microphone point throws away:

- *Direct sound versus the reflected field.* The first arrival is what the ear judges timbre
  from; the reflected field's spectrum should follow from the loudspeaker's directivity rather
  than be forced flat. Separating them explicitly is worth a real if small amount — 0.38 dB on
  the direct sound, measured paired. **We are not going to claim this is novel.** We tried three
  times to characterise how new it is and got it wrong three times, which is itself the useful
  finding. DRC has stated the same goal since 2002 — "good compensation of magnitude and phase of
  the frequency response of the direct sound, good control of the magnitude of the frequency
  response of the stationary field" — pursued through a single frequency-dependent window.
  XPDRC, published in March 2026, splits at the Schroeder frequency and applies "quasi-anechoic
  magnitude correction for mains above Schroeder" against modal correction below it, which is
  our architecture in all but implementation. Our version computes two separately time-gated
  magnitudes and blends them, which we have not found elsewhere, and that distinction is far too
  thin to build a claim on. Several people are converging on the same idea at once, which usually
  means the idea is ripe rather than anyone's.
- *Two ears, not one microphone.* Above roughly 1 kHz, a single omnidirectional pressure point
  predicts neither ear. Nothing in our pipeline models a head. This is the largest gap in the
  list and the least explored.
- *Geometry.* We already derive a rough room map from the measurements. A wave model below the
  transition frequency could predict the field at seats nobody measured, letting the design
  optimise over a continuous region rather than three to five sampled points — which is a
  different and better-posed problem than the one we currently solve.

And one methodological point that outranks all three: **none of it can be evaluated properly
until the measurement is trustworthy.** Our headline metric has a noise band of 0.57 dB. Most
candidate improvements are smaller than that. Until an evaluation can distinguish a real
effect from which chairs happened to get measured — and until something has been heard in a
controlled comparison — a new idea's result is unfalsifiable in either direction. That is the
binding constraint on this project, not imagination.

---

## 10. Where it is going

An SD-card image with analog in and out, a measurement wizard you can drive from your
listening position, and no licence. If we get that right, correction stops being an upgrade
you save for and becomes a part you buy.

The code is Apache-2.0 and the measurements are in the repository, including the ones that
made our own ideas look bad.
