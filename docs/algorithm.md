# The Room-Correction Algorithm

Antinode is a **mixed-phase, perceptually regularised room-correction pipeline** designed to run
at very low latency (down to **0 ms filter latency** in fixed-pole parallel mode) inside
[CamillaDSP](https://github.com/HEnquist/camilladsp).

Unlike magnitude-only EQ, the pipeline separates four distinct physical problems and solves each
with the right tool:

1. **Modal ringing** (slow time-domain decay at room resonances) → minimum-phase common-pole decay control (`modal.py`)
2. **Spatial mode excitation** (subwoofer/mains coupling into room modes) → orthogonal source driving (`modenull.py`)
3. **Perceptual magnitude & minimum-phase response** (tonal balance, narrow dips, headroom) → regularised Kirkeby inversion with fixed-pole parallel or FIR realization (`parallel.py`, `design.py`)
4. **Inter-channel coherence & imaging** (L/R and L–C–R timbre, ITD phase, group delay) → ERB-domain channel matching + causal all-pass phase alignment (`design.py`)

---

## Pipeline Overview

```text
Multi-position log-sweep IRs (per speaker + mic calibration)
   │
   ├─► 1. Analysis (analyze.py)
   │       • Frequency-dependent windowing (FDW)
   │       • Power-averaged magnitude + inter-seat variance (std_db)
   │       • Complex cross-seat coherence γ²(f) + SNR estimate
   │       • Physics-derived smoothing: Δf = 2.2 / T60 below Schroeder, ERB above
   │
   ├─► 2. Common-Pole Modal Decay Control (modal.py)
   │       • Pooled multi-position AR pole estimation (20–220 Hz)
   │       • Measured T20 decay vs Fazenda (2015) perceptual decay threshold
   │       • Minimum-phase pole-radius reduction biquad cascade (CAP)
   │
   ├─► 3. Mode-Classified LF Control (modenull.py)  [when ≥2 LF sources & ≥3 seats]
   │       • Identifies source-to-mode coupling vectors
   │       • Drives sources orthogonally to un-damped modes everywhere in the room
   │
   ├─► 4. Per-Channel Correction (parallel.py or design.py)
   │       • Fixed-pole parallel (0 ms latency, default for surround/lip-sync)
   │         OR minimum/mixed-phase FIR (design.py)
   │       • Unity-biased Kirkeby regularisation (variance + coherence + SNR)
   │       • Normalised asymmetric roex boost cap (Patterson / Moore–Glasberg)
   │       • Asymmetric peak-vs-dip IRLS weighting (Bücklein 1981)
   │       • Broadband 1-octave tilt anchor + convex 1/f² LF excursion penalty
   │       • Bounded excess-phase correction (audibility-gated)
   │
   └─► 5. Multichannel Coherence & Output (design.py, export.py, loudness.py)
           • Symmetric L/R and surround pair matching
           • ERB-domain L–C–R front-stage timbre matching (>80 Hz)
           • Unit-magnitude 2-biquad causal all-pass ITD phase alignment (100–800 Hz, ≤2 ms)
           • Inter-channel level trims, arrival delays, crossovers, Terhardt loudness
```

---

## Stage 1: Measurement Analysis & Smoothing (`analyze.py`)

- **Frequency-dependent windowing (FDW)**: Long analysis windows at low frequencies preserve modal
  resolution, while progressively shorter windows at high frequencies reject late room reflections
  and measurement noise.
- **Spatial statistics**: Across multiple microphone positions, Antinode computes the
  power-averaged magnitude, inter-seat standard deviation `std_db(f)`, and complex cross-seat
  coherence $\gamma^2(f)$. Narrow cancellations that shift from seat to seat have high `std_db` and
  low coherence.
- **Physics-derived smoothing (`smooth_from_t60`)**: Below the Schroeder frequency, smoothing
  bandwidth follows the room's analytical modal bandwidth $\Delta f = 2.2 / T_{60}$ (Schroeder
  1954), keeping true room modes intact without peak-counting heuristics. Above Schroeder, it
  transitions smoothly to auditory ERB (Equivalent Rectangular Bandwidth) smoothing.

---

## Stage 2: Common-Pole Modal Decay Control (`modal.py`)

Flattening a modal peak in steady-state magnitude does not by itself guarantee short decay if the
room pole remains close to the unit circle.

- **Common-pole estimation**: Impulse responses across channels and seats are downsampled and
  analysed with pooled autoregressive (AR) estimation over **20–220 Hz** to find poles shared by
  the room (not an individual driver).
- **Perceptual decay threshold (`modal_decay_threshold_s`)**: Each mode's measured $T_{20}$ decay
  is compared against a frequency-dependent audibility threshold based on Fazenda, Stephenson &
  Goldberg (*JASA* 137(3), 2015) — stricter in the upper bass (100–220 Hz) where ringing is more
  audible, and more permissive in the deep bass.
- **CAP biquad cascade**: Ringing modes above threshold receive a minimum-phase second-order
  section whose zeros cancel the room's high-$Q$ pole and whose replacement poles sit further
  inside the unit circle, shortening the audible decay tail. Frequencies handled by CAP are masked
  (`no_boost_mask`) so the downstream EQ stage never boosts back into a damped mode.

---

## Stage 3: Mode-Classified Low-Frequency Control (`modenull.py`)

When the room has at least 2 low-frequency sources (e.g., mains + subwoofer) and ≥3 measured
positions:

- A room mode's relative coupling across loudspeakers is a property of speaker placement,
  independent of where the microphone sits.
- `modenull.py` identifies that coupling direction and drives the sources orthogonally to it below
  the crossover, preventing the mode from being excited **everywhere in the room** rather than
  fitting only the measured seats.
- Modes that a given speaker geometry cannot cancel are reported as placement advice instead of
  being chased with hopeless boost.

---

## Stage 4: Per-Channel Inversion (`parallel.py` & `design.py`)

Antinode supports two realizations:

### A. Fixed-Pole Parallel Filter (`parallel.py` — 0 ms filter latency)

Designed for lip-sync-critical surround and live monitoring, the fixed-pole parallel bank (Bank /
Kautz lineage) places logarithmically spaced complex poles on the auditory ERB scale and solves
for the optimal numerator weights via convex least squares:

1. **Exact uniform-grid minimum phase (`_min_phase_spectrum`)**: Target and measured magnitudes are
   interpolated onto a dense uniform linear `rfft` grid `[0, fs/2]` before cepstral folding,
   eliminating log-grid warping error in the causal phase target.
2. **Unity-biased Kirkeby regularisation**: Pulls the filter smoothly toward unity gain ($0\text{ dB}$)
   where inter-seat variance `std_db` is high, complex cross-seat coherence is low, or measurement
   SNR is poor — refusing to waste headroom on un-fillable spatial nulls.
3. **Normalised asymmetric `roex` boost cap (`_roex_boost_cap`)**: Applies a Patterson /
   Moore–Glasberg rounded-exponential auditory filter to positive boost demand only (normalised to
   prevent target tilt bias), ensuring narrow dips inside one auditory filter are never over-boosted.
4. **Asymmetric peak-vs-dip IRLS (`peak_weight=1.6`)**: Following Bücklein (1981) — peaks are
   more audible than narrow dips of equal depth — iteratively reweighted least squares weights
   positive deviations harder than dips while respecting `max_boost_db`.
5. **Broadband tilt anchor (`_tilt_matrix`, `tilt_weight=0.35`)**: A 16-band 1-octave energy anchor
   preserves overall tonal balance across the full spectrum even when narrowband regularisation
   backs off.
6. **Convex $1/f^2$ LF excursion penalty (`lf_effort=0.25`)**: Penalises low-frequency boost
   quadratically with $1/f^2$ (proportional to cone displacement) and enforces `excursion_ceiling_db`
   so small speakers are never over-driven.
7. **Direct-sound preservation above ~1 kHz (`direct_preserve=True`)**: Reuses `directfield.py`'s
   gated direct-arrival magnitude (~6 ms) above 800–2000 Hz while keeping the 1-octave steady-state
   tonal balance anchored to the target. Genuine speaker resonances in the direct sound are
   corrected, while narrowband asymmetric room comb reflections above 1 kHz are never inverted into
   the first arrival.
8. **Optional bounded excess-phase correction (`par_phase`)**: Applies a controlled fraction of
   invertible excess-phase correction without adding pre-ringing.

### B. Minimum / Mixed-Phase FIR (`design.py`)

Constructs a partitioned-convolution FIR filter (16,384 taps at 48 kHz) using the same
regularised Kirkeby inversion, excursion ceiling, and audibility-gated FDW excess-phase stage.

---

## Stage 5: Multichannel Coherence, Imaging & Loudness

- **Symmetric pair matching (`match_channel_pair`)**: Corrects inter-channel level differences
  between `FL`/`FR` (and symmetric surround pairs `RL`/`RR`, `SL`/`SR`) more tightly than absolute
  flatness, because interaural level differences are audible from ~0.5–1 dB while a shared curve
  reads as tonal balance.
- **Multichannel L–C–R timbre matching (`match_channel_group`)**: Matches the Center channel to the
  front L/R mean above 80 Hz in the ERB domain (0 ms latency) so panned dialogue and effects stay
  timbrally seamless across the front stage. Subwoofer/LFE channels are strictly excluded.
- **ITD-band interaural phase alignment (`align_interaural_phase`)**: Fits a strictly
  unit-magnitude 2-biquad causal all-pass filter across **100–800 Hz** (capped at ≤2 ms group
  delay) to reduce interaural phase error between `FL` and `FR` without altering magnitude response.
- **Subwoofer-to-mains crossover phase alignment (`align_crossover_phase`)**: Fits a strictly
  unit-magnitude 2-biquad causal all-pass filter on the subwoofer across `[0.5·fc, 2·fc]` (capped
  at ≤2 ms) to maximise energy-weighted coherent summation $|H_{\text{mains}}(f) + H_{\text{sub}}(f) A(f)|$
  through the 4th-order Linkwitz-Riley crossover.
- **Dynamic loudness (`loudness.py`)**: Uses Terhardt's (1979) closed-form hearing threshold
  approximation plus a smooth parametric loudness-growth exponent to apply playback-level-dependent
  loudness compensation.

---

## Freedom to Operate & Licensing

All algorithms in Antinode are derived from published academic acoustics and signal-processing
literature, avoiding patented formulations and proprietary standard tables. The automated test
suite (`tests/test_patent_constraints.py`) continuously enforces these boundaries.
