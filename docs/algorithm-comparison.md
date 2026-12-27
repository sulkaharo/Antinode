# Algorithm comparison

All five captures in the corpus, all three realizations, Harman target, Max Boost 6 dB,
modal control and L/R matching on, LF mode stage off. Scored by `corrector/metrics.py`
(suite version 2), which is the single evaluator no design stage imports.

**Read the margins against the noise band, not against zero.** `metrics.NOISE_BAND` was
measured by leave-one-position-out resampling (see `docs/metric-noise-band.json`): a
difference smaller than the band is a fact about which seats were measured, not about the
algorithm.

    dev_target_db  0.57      interaural_db  0.24      peak_boost_db  0.22

## Scores

| capture | seats | realization | dev (dB) | L/R (dB) | peak boost (dB) |
|---|---|---|---|---|---|
| Femma | 5 | fir | 3.49 | 0.30 | 4.65 |
| Femma | 5 | **parallel** | **2.11** | **0.03** | 5.99 |
| Femma | 5 | parallel-phase | 2.35 | 0.26 | 6.04 |
| Tripla | 3 | fir | 3.75 | 0.44 | 5.34 |
| Tripla | 3 | **parallel** | **2.71** | **0.05** | 6.02 |
| Tripla | 3 | parallel-phase | 3.35 | 0.38 | 5.90 |
| Taneli | 1 | fir | 2.99 | 0.96 | 6.02 |
| Taneli | 1 | **parallel** | **2.19** | **0.19** | 6.04 |
| Taneli | 1 | parallel-phase | 2.68 | 0.23 | 6.01 |
| Ilman diskanttia | 1 | fir | 4.97 | 0.99 | 4.79 |
| Ilman diskanttia | 1 | **parallel** | **3.85** | **0.09** | 6.03 |
| Ilman diskanttia | 1 | parallel-phase | 5.92 | 0.51 | 6.04 |
| Etäisyydellä | 1 | fir | 5.30 | 0.67 | 6.03 |
| Etäisyydellä | 1 | **parallel** | **4.22** | **0.07** | 6.03 |
| Etäisyydellä | 1 | parallel-phase | 4.73 | 0.94 | 6.00 |

## Head to head against FIR

| capture | realization | Δdev | verdict | ΔL/R | verdict |
|---|---|---|---|---|---|
| Femma | parallel | −1.38 | better | −0.27 | better |
| Femma | parallel-phase | −1.14 | better | −0.04 | tie |
| Tripla | parallel | −1.03 | better | −0.39 | better |
| Tripla | parallel-phase | −0.40 | tie | −0.06 | tie |
| Taneli | parallel | −0.80 | better | −0.77 | better |
| Taneli | parallel-phase | −0.32 | tie | −0.73 | better |
| Ilman diskanttia | parallel | −1.12 | better | −0.90 | better |
| Ilman diskanttia | parallel-phase | **+0.94** | **worse** | −0.48 | better |
| Etäisyydellä | parallel | −1.08 | better | −0.60 | better |
| Etäisyydellä | parallel-phase | −0.57 | better | **+0.27** | **worse** |

## What this supports

**Parallel (fixed-pole) beats FIR on every capture**, on both flatness and interaural
match, with every margin outside the noise band. 5 of 5 is not a coin flip.

**It is not winning by spending more boost.** Parallel uses its full budget (5.99–6.04 dB)
where FIR often stops short (4.65 dB on Femma), so the obvious objection is that the
comparison is not headroom-matched. It survives the check: FIR given a 12 dB cap on Femma
realises 6.95 dB and still only reaches dev 3.14, against parallel's 2.11 at 6 dB. More
headroom does not close the gap.

**The costs are real and consistent.** `excursion_effort` regresses on almost every
capture — the same flatness is bought with more low-frequency drive, which matters for
driver protection, and is exactly why the metric suite returns the whole vector rather
than a single score.

**parallel-phase is not a winner.** Better on Femma, a tie on Tripla and Taneli, *worse*
than FIR on Ilman diskanttia, and it regresses interaural on Etäisyydellä. It also
regresses `pre_ring_db` everywhere, which is the audible cost of the latency budget that
buys the phase correction. Its leave-one-out spread is the worst of the three (dev
±0.99 on Tripla vs ±0.19 for parallel), i.e. it is the least stable to which seats you
measure. Keep it experimental.

## What this does not support

- **Any claim about how it sounds.** These are numbers. Listening has happened and all
  three were reported as good, but no controlled preference test has been run.
- **`seat_spread_db` is uninformative for these designs.** It is a room descriptor: a
  per-channel filter adds the same dB at every seat, so it cancels out of the across-seat
  standard deviation and reads identically for corrected and uncorrected responses. It
  only becomes meaningful for the multi-source LF stages, where sources are driven
  differently. See `corrector/metrics.py`.
- **The single-seat rows** (Taneli, Ilman diskanttia, Etäisyydellä) have no seat-spread
  figure at all and their interaural numbers may be partly fitted noise: ERB smoothing
  does not remove mid-band comb structure, and above ~1 kHz one microphone point predicts
  neither ear. Treat the 5-seat and 3-seat rows as the load-bearing evidence.
- **Repeatability at a fixed seat** is unmeasured — the corpus has no repeated sweeps, so
  the noise band covers seat selection only, not sweep-to-sweep or session-to-session
  variation.
