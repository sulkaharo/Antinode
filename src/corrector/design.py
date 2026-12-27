"""Correction filter design — the per-channel mixed-phase stage.

Given per-position impulse responses for a channel, design a mixed-phase FIR
correction toward a target curve:

  1. Per-position magnitudes are frequency-dependently windowed (long window in
     the bass for modal resolution, short at HF to reject the noisy decay tail),
     then power-averaged across positions -> a spatially robust source magnitude.
  2. A regularised (Tikhonov / Kirkeby) minimum-phase inversion toward the target:
     G = T·M/(M² + β), where β(f) is driven by inter-seat variance, excursion
     protection, and band edges — so it refuses to fill un-fillable nulls and
     backs off where seats disagree, all in one principled knob.
  3. A *bounded*, spatially-coherence-weighted excess-phase (all-pass) correction
     with frequency-dependent windowing to tighten group delay without audible
     pre-ringing.

The multi-source low-frequency mode controller is a separate stage that
consumes the same per-position measurements; this module is the per-channel
foundation.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.signal import fftconvolve
from scipy.signal.windows import tukey

from .analyze import _EPS, next_pow2, smooth_erb, smooth_variable_octave

#: How far a delivered filter may sit above the requested Max Boost before the
#: pair-matching stage re-cuts. Tight enough that the cap means what it says.
_CAP_TOL_DB = 0.1

#: Bound on the measured-residual magnitude trim that follows the excess-phase stage. See the
#: long note at its use: at 6 dB this could not express the ripple it exists to remove.
_TRIM_CLIP_DB = 18.0

# ---- target curve -----------------------------------------------------------


def default_target(freqs: np.ndarray) -> np.ndarray:
    """The default (Harman) in-room target. See corrector.targets for the full
    selectable set."""
    from .targets import build, DEFAULT
    return build(DEFAULT, freqs)


# ---- per-position analysis (windowed) ---------------------------------------


def _windowed_mag(ir: np.ndarray, fs: int, nfft: int) -> np.ndarray:
    """Linear magnitude of one IR with frequency-dependent time windowing:
    the full slice (long window) is used below ~200 Hz for modal resolution and
    full decay; a ~50 ms window is used above ~400 Hz to reject the noise tail;
    the two magnitudes are crossfaded between. (Karjalainen FDW, two-band form.)"""
    ir = np.asarray(ir, dtype=float)
    pk = int(np.argmax(np.abs(ir)))
    long_mag = np.abs(np.fft.rfft(ir, nfft))

    short = ir.copy()
    edge = pk + int(0.050 * fs)
    fade = int(0.005 * fs)
    if edge + fade < len(short):
        short[edge:edge + fade] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(fade) / fade))
        short[edge + fade:] = 0.0
    short_mag = np.abs(np.fft.rfft(short, nfft))

    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    cf = np.clip((np.log2(np.maximum(freqs, _EPS)) - np.log2(200.0)) /
                 (np.log2(400.0) - np.log2(200.0)), 0.0, 1.0)
    cf = 0.5 - 0.5 * np.cos(np.pi * cf)
    return long_mag * (1.0 - cf) + short_mag * cf


#: Where the combination method changes. Below this the seat's own interference pattern is the
#: thing being corrected and every position should count; above it, a single position's comb
#: notch is an artefact of where that microphone happened to sit.
_MEDIAN_F_LO = 300.0
_MEDIAN_F_HI = 500.0


def _blend_median_hf(freqs, mean_db, mags, w):
    """Power mean in the bass, MEDIAN magnitude in the treble, blended across 300-500 Hz.

    A power mean is dominated by whichever position is loudest at a given frequency, so one
    position's deep comb notch pulls the average down and the design tries to fill a hole that
    exists at one point in space. Above the transition the room's fine structure is
    position-dependent interference, not a property of the speaker, and the median asks the more
    useful question: what do MOST of these seats do here?

    Below the transition the opposite holds. Modal behaviour is coherent across a small room, the
    deep dips are real everywhere, and averaging them away would hide the thing worth correcting.

    Left alone when there are fewer than three positions (a median of two is just the mean) or
    when the caller weighted the seats -- a weighted median is a different and more arguable
    object, and main-seat priority is an explicit instruction not to treat the seats as equals.
    """
    if len(mags) < 3 or not np.allclose(w, w[0]):
        return mean_db
    med_db = np.median(np.asarray([20.0 * np.log10(m + _EPS) for m in mags]), axis=0)
    # Smooth cosine crossfade, so nothing steps at the boundary.
    t = np.clip((freqs - _MEDIAN_F_LO) / max(_MEDIAN_F_HI - _MEDIAN_F_LO, 1e-9), 0.0, 1.0)
    t = 0.5 * (1.0 - np.cos(np.pi * t))
    return (1.0 - t) * mean_db + t * med_db


def _analyze_positions(irs: list[np.ndarray], fs: int, nfft: int, weights=None):
    """Return (freqs, power-averaged windowed magnitude in dB, list of per-position
    windowed magnitudes in dB). `weights` optionally weights positions (e.g. main
    seat higher)."""
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    mags = [_windowed_mag(ir, fs, nfft) for ir in irs]
    if weights is None:
        weights = np.ones(len(mags))
    w = np.asarray(weights, dtype=float)
    w = w / w.sum()
    power = np.sum([wi * m ** 2 for wi, m in zip(w, mags)], axis=0)
    mean_db = 10.0 * np.log10(power + _EPS)
    mean_db = _blend_median_hf(freqs, mean_db, mags, w)
    floor = 20.0 * np.log10(np.array([m for m in mags]).max() + _EPS) - 80.0
    mags_db = [np.maximum(20.0 * np.log10(m + _EPS), floor) for m in mags]
    return freqs, mean_db, mags_db


def _noise_floor_db(irs: list[np.ndarray], nfft: int) -> np.ndarray:
    """Estimate the measurement noise magnitude (dB), scaled to full-length energy,
    to back off correction where SNR is poor.

    Uses the per-bin MINIMUM of the *pre-arrival* segment (before the direct
    sound — pure noise, no modal decay) and the late tail. The old tail-only
    estimate overreads the bass, where room modes are still ringing in the tail,
    which inflated β and systematically under-corrected the bass."""
    powers = []
    for ir in irs:
        ir = np.asarray(ir)
        n = len(ir)
        pk = int(np.argmax(np.abs(ir)))
        segs = []
        pre = ir[: max(0, pk - 16)]                 # pre-arrival: noise, no modes
        if len(pre) >= 32:
            segs.append(pre)
        tail = ir[int(0.85 * n):]                    # late tail: modes mostly decayed
        if len(tail) >= 32:
            segs.append(tail)
        if not segs:
            continue
        ps = [np.abs(np.fft.rfft(s, nfft)) ** 2 * (n / len(s)) for s in segs]
        powers.append(np.minimum.reduce(ps) if len(ps) > 1 else ps[0])
    if not powers:
        return np.full(nfft // 2 + 1, -300.0)
    return 10.0 * np.log10(np.mean(powers, axis=0) + _EPS)


def spatial_stats(irs: list[np.ndarray], fs: int, nfft: int):
    """(freqs, power-averaged magnitude dB, per-position std in dB) — for display.
    Design uses the smoothed-domain variance internally (see design_channel)."""
    freqs, mean_db, mags_db = _analyze_positions(irs, fs, nfft)
    std_db = np.std(np.asarray(mags_db), axis=0) if len(irs) > 1 else np.zeros(len(freqs))
    return freqs, mean_db, std_db


def energy_average_magnitude(irs: list[np.ndarray], fs: int, nfft: int):
    f, mean_db, _ = spatial_stats(irs, fs, nfft)
    return f, mean_db


# ---- helpers ----------------------------------------------------------------


def _boost_limit(freqs: np.ndarray, max_boost_db: float, protect_f: float,
                 rolloff_oct: float = 1.0) -> np.ndarray:
    """Allowed-boost fraction (×`max_boost_db`): full at/above `protect_f`,
    tapering to 0 an octave below (excursion protection)."""
    below = np.log2(np.maximum(freqs, _EPS) / protect_f)
    frac = np.clip(1.0 + below / rolloff_oct, 0.0, 1.0)
    return max_boost_db * frac


def soft_min_db(value, ceiling, knee_db: float = 3.0):
    """`min(value, ceiling)` with a continuous first derivative.

    A hard `np.minimum` against a boost ceiling is continuous in value but not in slope:
    where the demand crosses the ceiling there is a kink. A kink in a target magnitude
    becomes ripple in whatever filter tries to realise it — wasted taps in an FIR, wasted
    sections in a pole bank — because the fit spends effort chasing a corner that carries
    no acoustic information. DRC has limited with first-derivative continuity since its
    v2.5.0; we were not.

    Quadratic soft knee of half-width `knee_db`, which is exactly C1 at both joins:

        d = value - ceiling
        d <= -knee   ->  value                    (slope 1)
        d >=  knee   ->  ceiling                  (slope 0)
        otherwise    ->  value - (d + knee)^2 / (4*knee)

    At d = -knee the correction term and its derivative are both zero; at d = +knee the
    result equals `ceiling` and the slope has reached zero. So the transition is smooth
    rather than merely joined.
    """
    v = np.asarray(value, dtype=float)
    c = np.broadcast_to(np.asarray(ceiling, dtype=float), v.shape)
    k = float(knee_db)
    if k <= 0.0:
        return np.minimum(v, c)
    d = v - c
    soft = v - (d + k) ** 2 / (4.0 * k)
    return np.where(d <= -k, v, np.where(d >= k, c, soft))


def _adapt_target_to_rolloff(freqs: np.ndarray, meas_rel: np.ndarray,
                             target_db: np.ndarray, drop_db: float = 6.0,
                             blend_oct: float = 0.5) -> tuple[np.ndarray, float, float]:
    """Room/speaker-adaptive target: below the speaker's natural LF rolloff (and
    above its HF rolloff), blend the target toward the *measured* response so the
    inversion asks for ~0 dB there instead of demanding boost the driver can't
    deliver. That boost would otherwise be refused by β (wasted filter shape) or,
    where granted, burn system headroom and push the driver toward excursion —
    exactly the trap open-baffle mains fall into. `meas_rel` is the smoothed
    measured magnitude in dB relative to the midrange. Returns (target, f_lo, f_hi)."""
    out = np.array(target_db, dtype=float)
    f = np.asarray(freqs, dtype=float)

    lo = np.where((f > 0) & (f <= 300))[0]
    f_roll_lo = next((f[i] for i in lo if meas_rel[i] > -drop_db), 0.0)
    if f_roll_lo > 20.0:                             # genuine LF rolloff detected
        oct_below = np.log2(f_roll_lo / np.maximum(f, _EPS))
        s = np.clip(oct_below / blend_oct, 0.0, 1.0)
        out = out * (1.0 - s) + meas_rel * s

    hi = np.where(f >= 3000)[0]
    f_roll_hi = next((f[i] for i in hi[::-1] if meas_rel[i] > -drop_db), 0.0)
    if 0.0 < f_roll_hi < f[-1]:                      # HF rolloff (tweeter/room air loss)
        oct_above = np.log2(np.maximum(f, _EPS) / f_roll_hi)
        s = np.clip(oct_above / blend_oct, 0.0, 1.0)
        out = out * (1.0 - s) + meas_rel * s
    return out, f_roll_lo, f_roll_hi


def _log_taper(freqs: np.ndarray, f_lo: float, f_hi: float,
               oct_lo: float = 0.5, oct_hi: float = 0.5) -> np.ndarray:
    """Raised-cosine window (0..1) in log-frequency: 1 inside [f_lo, f_hi],
    fading to 0 over `oct_*` octaves outside."""
    f = np.asarray(freqs, dtype=float)
    w = np.ones_like(f)
    with np.errstate(divide="ignore"):
        lo = np.log2(np.maximum(f, _EPS) / f_lo)
        hi = np.log2(np.maximum(f, _EPS) / f_hi)
    m = lo < 0
    w[m] = 0.5 - 0.5 * np.cos(np.pi * np.clip(1.0 + lo[m] / oct_lo, 0.0, 1.0))
    m = hi > 0
    w[m] = 0.5 - 0.5 * np.cos(np.pi * np.clip(1.0 - hi[m] / oct_hi, 0.0, 1.0))
    return w


def _min_phase_from_mag(mag_rfft: np.ndarray, nfft: int, taps: int) -> np.ndarray:
    """Build a minimum-phase FIR (length `taps`) with the given rfft magnitude."""
    mag = np.maximum(mag_rfft, mag_rfft.max() * 1e-3)   # -60 dB floor, not abs eps
    logmag = np.log(mag)
    full = np.concatenate([logmag, logmag[-2:0:-1]])
    cep = np.fft.ifft(full).real
    w = np.zeros(nfft)
    w[0] = 1.0
    half = nfft // 2
    w[1:half] = 2.0
    w[half] = 1.0 if nfft % 2 == 0 else 2.0
    h = np.fft.ifft(np.exp(np.fft.fft(cep * w))).real
    fir = h[:taps].copy()
    fade = min(taps // 8, 512)
    fir[-fade:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(fade) / fade))
    return fir


# ---- excess-phase (bounded, coherence-weighted) correction ------------------


def _robust_excess_spectrum(irs: list[np.ndarray], nfft: int):
    """Average the per-position *excess* (all-pass) spectra. |A_avg| -> 1 where
    positions agree (coherent excess phase), -> 0 where they disagree — this
    magnitude is the vector-strength coherence used to weight the correction.

    Positions are aligned to the direct peak to *sub-sample* precision: a residual
    ±0.5-sample delay is ±11° at 1.5 kHz, which would erode the coherence exactly
    where the corrector fades out and bias it toward under-correction."""
    from .analyze import excess_phase
    fbin = np.fft.rfftfreq(nfft)                    # cycles/sample
    acc = np.zeros(nfft // 2 + 1, dtype=complex)
    for ir in irs:
        ir = np.asarray(ir)
        a = np.abs(ir)
        pk = int(np.argmax(a))
        if 0 < pk < len(a) - 1:                     # parabolic sub-sample peak offset
            denom = a[pk - 1] - 2.0 * a[pk] + a[pk + 1]
            d = 0.5 * (a[pk - 1] - a[pk + 1]) / denom if abs(denom) > 1e-30 else 0.0
            d = float(np.clip(d, -0.5, 0.5))
        else:
            d = 0.0
        X = np.fft.rfft(excess_phase(np.roll(ir, -pk)), nfft)
        X *= np.exp(1j * 2.0 * np.pi * fbin * d)    # remove the residual fractional delay
        acc += X
    return acc / len(irs)


def _centered_hann(nfft: int, center: int, half_width: int) -> np.ndarray:
    w = np.zeros(nfft)
    hw = max(2, half_width)
    lo, hi = max(0, center - hw), min(nfft, center + hw)
    idx = np.arange(lo, hi)
    w[lo:hi] = 0.5 * (1.0 + np.cos(np.pi * (idx - center) / hw))
    return w


def _erb_half_width_s(fc) -> np.ndarray:
    """Half-window matched to the auditory filter's own equivalent rectangular
    duration, `tau(f) = 1/(2·ERB(f))`.

    Derivation (see `metrics.pre_ring_erb_db`, which uses the same yardstick as an
    independent score): analysing band `fc` with a Gaussian of equivalent rectangular
    bandwidth ERB(fc) forces a matched time constant, because for a Gaussian
    amplitude response of width sigma, ERB = sigma·sqrt(pi) while the equivalent
    rectangular duration of the power envelope is 1/(2·sigma·sqrt(pi)). 18.6 ms at
    20 Hz, 14.1 ms at 100 Hz, 3.8 ms at 1 kHz, 0.55 ms at 8 kHz.

    This is DRC's v2.2.0 "sliding lowpass" principle stated in terms of a measured
    auditory quantity rather than a hand-picked cycle count.
    """
    from .analyze import erb_hz
    return 1.0 / (2.0 * erb_hz(np.atleast_1d(np.asarray(fc, float))))


def _fdw(kernel: np.ndarray, center: int, fs: int, f_lo: float, f_hi: float,
         cycles_lo: float, cycles_hi: float, n_bands: int = 32,
         rule: str = "cycles") -> np.ndarray:
    """Frequency-dependent windowing of the *in-band* correction only.

    Splits the kernel into an in-band part (the phase correction, [f_lo, f_hi])
    and an out-of-band passthrough (a delta — where the correction is unity). The
    in-band part is windowed per log band; the passthrough is added back
    *unwindowed* so it is never corrupted.

    Two rules for the per-band window length:

    * ``"cycles"`` — ~cycles(f) periods, ramped `cycles_lo` at `f_lo` to `cycles_hi`
      at `f_hi`. More cycles in the bass means fuller phase correction, fewer in the
      treble means a tighter pre-ring bound.
    * ``"erb"`` — the auditory filter's own duration `1/(2·ERB(f))`, capped by the
      cycles rule so it can only ever *tighten*. Measured crossover between the two
      is near 150 Hz: above it the cycles ramp is already the stricter of the two, so
      this rule changes the bass only. Costs bass phase correction to buy latency.
    * ``"audibility"`` — the default. Drops the hand-picked cycles ramp entirely and
      derives the window from two measured auditory quantities instead:

          half-width(f) = min( audible group delay(f), 1/(2·ERB(f)) )

      The first is how much group-delay error is worth correcting at all (Blauert & Laws
      1978, extrapolated below 500 Hz — see `psychoacoustics.group_delay_audible_ms`, which
      is explicit about that). The second is how much pre-echo that band tolerates. So the
      window is as long as the audible error justifies and no longer than the pre-echo
      budget allows, which is the question the cycles ramp was a stand-in for.

      Measured on two captures against the other two rules — latency, auditory pre-echo,
      magnitude deviation, and residual coherent excess phase in two bands:

          cycles      85.3 ms   preERB 18.0   dev 2.726   20-80Hz 35.4 deg   300-1k 60.2
          erb         22.3 ms   preERB  9.1   dev 2.798   20-80Hz 26.0       300-1k 62.3
          audibility  22.3 ms   preERB  8.9   dev 2.727   20-80Hz 25.4       300-1k 67.3

      Best of the three on latency, pre-echo, magnitude deviation and the deep-bass
      residual; worst in 300 Hz-1 kHz.

      ⚠️ A prediction that did NOT hold, recorded because it was written here as fact
      first: the audible group delay at 500 Hz (3.2 ms) is longer than the cycles ramp
      allowed (2 ms), so this rule uses a wider window there and I expected the 300 Hz-1 kHz
      residual to improve. It got worse. The reason is the same regularisation argument that
      explains the deep-bass result — extra reach fits position-specific detail that does
      not generalise across seats. So the audibility curve bounds what is WORTH correcting;
      it is not a licence to use more window than the coherence supports. The band would
      likely improve if the window there were also capped by measured coherence, which is
      the obvious next experiment.
    """
    nfft = len(kernel)
    F = np.fft.rfft(kernel)
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    logf = np.log2(np.maximum(freqs, 1e-6))
    cover = _log_taper(freqs, f_lo, f_hi, oct_lo=0.5, oct_hi=1.0)
    F_in = F * cover
    out = np.fft.irfft(F * (1.0 - cover), nfft)        # unwindowed passthrough

    fcs = np.geomspace(f_lo, f_hi, n_bands)
    width = np.log2(fcs[1] / fcs[0]) * 1.2
    weights = np.stack([np.exp(-0.5 * ((logf - np.log2(fc)) / width) ** 2) for fc in fcs])
    colsum = weights.sum(0) + 1e-12
    for i, fc in enumerate(fcs):
        band = np.fft.irfft(F_in * (weights[i] / colsum), nfft)
        t = np.clip(np.log2(fc / f_lo) / np.log2(f_hi / f_lo), 0.0, 1.0)
        cyc = cycles_lo * (1 - t) + cycles_hi * t
        half = cyc / fc
        if rule == "erb":
            half = min(half, float(_erb_half_width_s(fc)[0]))
        elif rule == "audibility":
            from .psychoacoustics import group_delay_audible_ms
            half = min(float(group_delay_audible_ms([fc])[0]) * 1e-3,
                       float(_erb_half_width_s(fc)[0]))
        out += band * _centered_hann(nfft, center, int(half * fs))
    return out


def _excess_correction(irs: list[np.ndarray], fs: int, taps: int,
                       f_lo: float = 20.0, f_hi: float = 1500.0,
                       cycles_lo: float = 3.0, cycles_hi: float = 1.0,
                       oversample: int = 8, fdw_rule: str = "cycles"):
    """Coherence-weighted, frequency-dependently-windowed inverse of the excess-
    phase (all-pass) part. Returns (fir, latency_samples).

    The correction phase is applied at strength |A_avg| (spatial coherence), so
    incoherent reflection phase is left alone. Extraction is asymmetric — only as
    much pre-ring budget as the lowest band needs — to minimise latency.
    """
    n = max(len(ir) for ir in irs)
    nfft = next_pow2(n * oversample)
    center = nfft // 2
    A = _robust_excess_spectrum(irs, nfft)
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)

    band = _log_taper(freqs, f_lo, f_hi, oct_lo=0.5, oct_hi=1.0)
    coh = np.clip(np.abs(A), 0.0, 1.0)
    w = band * coh                                  # apply only coherent excess phase
    # NOTE: Fable flagged that scaling the *wrapped* phase by w can create 2πw
    # discontinuities at partial coherence. An unwrap-based fix (even coherence-
    # gated) regressed the synthetic multi-position dispersion metric, so it's held
    # back pending real-measurement validation; the wrapped form is kept for now.
    phi = np.angle(A)
    C = np.exp(-1j * w * phi)                        # |C| == 1 exactly (all-pass)
    c = np.fft.fftshift(np.fft.irfft(C, nfft))
    c = _fdw(c, center, fs, f_lo, f_hi, cycles_lo, cycles_hi, rule=fdw_rule)

    # Latency budget = the longest window any band was actually allowed, +20% for the
    # taper. Under the "erb" rule that is 1/(2·ERB(f_lo)) rather than cycles_lo/f_lo,
    # which is where the latency saving comes from — the budget is not a separate
    # setting, it is a consequence of the window rule.
    if fdw_rule == "erb":
        half_lo = min(cycles_lo / f_lo, float(_erb_half_width_s(f_lo)[0]))
    elif fdw_rule == "audibility":
        from .psychoacoustics import group_delay_audible_ms
        half_lo = min(float(group_delay_audible_ms([f_lo])[0]) * 1e-3,
                      float(_erb_half_width_s(f_lo)[0]))
    else:
        half_lo = cycles_lo / f_lo
    pre = min(int(half_lo * fs * 1.2), taps // 2)   # only what the LF band needs
    post = taps - pre
    seg = c[center - pre: center + post].copy()
    # Taper each edge over a fraction of ITS OWN extent, not of the whole segment.
    #
    # `tukey(len(seg), alpha=0.3)` ramps 15% of the total length at each end, which is fine
    # when `pre` is half the segment and catastrophic when it is not: with the short windows
    # the audibility and erb rules ask for, pre = 1072 against a 1228-sample ramp, so the
    # ramp ran PAST the arrival -- attenuating the correction kernel's own direct peak to
    # 0.96 and leaving the entire pre-ring region on the rising edge of the taper. Measured
    # on the synthetic multi-position room, that turned a correction into a
    # de-correction: band flatness 1.24 dB uncorrected, 4.06 dB "corrected".
    w = np.ones(len(seg))
    for n_ramp, sl in ((max(2, int(pre * 0.30)), slice(0, None)),):
        r = 0.5 * (1.0 - np.cos(np.pi * np.arange(n_ramp) / n_ramp))
        w[:n_ramp] = r                              # leading edge, scaled to `pre`
    n_post = max(2, int(post * 0.30))
    w[-n_post:] = 0.5 * (1.0 + np.cos(np.pi * np.arange(n_post) / n_post))
    seg *= w
    return seg, pre


def excess_phase_report(irs: list, fs: int, fir=None, *, nfft: int = 1 << 17,
                        f_lo: float = 20.0, f_hi: float = 2000.0, n_bands: int = 64):
    """(freqs, deviation_deg, coherence) of the COHERENT excess phase across positions.

    This is what the excess-phase stage actually works on, and it is not what a group-delay
    plot shows. Group delay at one seat is dominated by *modal* delay that the correction
    deliberately declines to touch (it is incoherent across seats, so correcting it would
    help one chair and hurt the rest) — measured, the stage moves single-seat group-delay
    spread only 31.9 -> 31.4 ms, which reads as "the phase correction does nothing" when in
    fact it is doing precisely its job.

    So report the stage's own quantity instead. `_robust_excess_spectrum` averages the
    per-position excess (all-pass) spectra: the ANGLE of that average is the excess phase
    the positions agree about, and its MAGNITUDE is the vector-strength coherence, i.e. how
    much they agree at all. Pass `fir` to measure the corrected system (room convolved with
    the delivered filter) through the identical estimator, so before and after are
    commensurable by construction.

    Coherence doubles as the explanation for where correction stops: it falls away above
    the transition region, which is why the reach control has the range it has.

    Returned as a coherence-weighted RMS in degrees per log band, because an unweighted
    average over bins where the positions disagree is dominated by noise.
    """
    from scipy.signal import fftconvolve
    src = [np.asarray(ir, float) for ir in irs]
    if fir is not None:
        h = np.asarray(fir, float)
        src = [fftconvolve(ir, h)[: len(ir) + len(h)] for ir in src]
    A = _robust_excess_spectrum(src, nfft)
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    coh = np.clip(np.abs(A), 0.0, 1.0)
    dev = np.degrees(np.abs(np.angle(A)))

    hi = min(float(f_hi), 0.45 * fs)
    edges = np.geomspace(float(f_lo), hi, n_bands + 1)
    centres = np.sqrt(edges[:-1] * edges[1:])
    idx = np.digitize(f, edges) - 1
    out_dev = np.full(n_bands, np.nan)
    out_coh = np.zeros(n_bands)
    for i in range(n_bands):
        m = idx == i
        if not m.any():
            continue
        w = coh[m]
        out_coh[i] = float(w.mean())
        sw = float(w.sum())
        out_dev[i] = (float(np.sqrt(np.sum(w * dev[m] ** 2) / sw)) if sw > 1e-12
                      else float(np.sqrt(np.mean(dev[m] ** 2))))
    ok = np.isfinite(out_dev)
    return centres[ok], out_dev[ok], out_coh[ok]


# ---- top-level design -------------------------------------------------------


@dataclass
class Correction:
    fir: np.ndarray
    fs: int
    taps: int
    latency_samples: int
    #: The tap budget the design was ASKED for, as distinct from `taps`, which is the
    #: current length. They diverge because every post-design stage truncates to
    #: `taps + latency_samples` and then sets `taps = len(fir)`, so each stage let the
    #: filter grow by one latency. Measured: a 16384-tap request shipped at 20480 out
    #: of `design_channel`, 24576 after `match_channel_pair`, and 4096 more per
    #: verify -> refine cycle — 1.5x the convolution cost the user asked for, with the
    #: exported filter longer than the UI's stated tap count. Stages now cut against
    #: this instead, so the budget holds however many trims are applied. 0 means
    #: "unset", in which case `taps` is used and behaviour is unchanged.
    budget_taps: int = 0
    #: Worst amount, in dB, by which the design predicts LESS output than the untreated system in
    #: a band where the target asked for MORE. 0.0 when it never does. See _bass_given_away.
    bass_given_away_db: float = 0.0
    predicted_db: np.ndarray = field(default=None)
    measured_db: np.ndarray = field(default=None)
    freqs: np.ndarray = field(default=None)
    weight: np.ndarray = field(default=None)
    std_db: np.ndarray = field(default=None)
    level_db: float = 0.0            # absolute mid-band level (for inter-channel match)


def _bass_given_away(freqs, measured_db, predicted_db, target_db,
                     f_hi: float = 120.0, tol_db: float = 1.0) -> float:
    """Worst dB by which the design ends BELOW the untreated room where the target wanted MORE.

    The check that would have caught a real failure without anyone listening. A correction was
    shipped that measured 8-10 dB below the UNCORRECTED system at 25-50 Hz while sitting 14-27 dB
    under its own target -- and every number the app reported looked fine, because deviation from
    target is an absolute error and says nothing about the DIRECTION a band moved. It was found by
    the owner comparing against another product by ear.

    Nothing legitimate looks like this. A correction may decline to boost -- headroom, excursion,
    a dip it cannot fill -- and it may cut where the room is loud. What it must not do is take a
    band that was already short of target and make it shorter. Where that happens the stage
    responsible is spending output it was not asked to spend.

    Restricted to the bass, where the modal stages act and where the failure mode lives. Returns
    0.0 when the design is clean, so callers can treat it as "how much was given away".
    """
    band = (freqs > 0) & (freqs <= float(f_hi))
    if not np.any(band):
        return 0.0
    want_more = target_db[band] > measured_db[band] + tol_db
    if not np.any(want_more):
        return 0.0                                   # nothing was asked for down here
    shortfall = measured_db[band][want_more] - predicted_db[band][want_more]
    worst = float(np.max(shortfall)) if shortfall.size else 0.0
    return round(worst, 2) if worst > tol_db else 0.0


def design_channel(
    irs: list[np.ndarray],
    fs: int,
    taps: int = 16384,
    target_fn=default_target,
    f_lo: float = 20.0,
    f_hi: float = 20_000.0,
    max_boost_db: float = 6.0,
    max_cut_db: float = 18.0,
    protect_f: float = 35.0,
    robust_var_k: float = 0.05,
    smooth_lo: float = 12.0,
    smooth_hi: float = 1.0,
    excess: bool = True,
    excess_taps: int = 8192,
    excess_f_hi: float = 500.0,
    excess_cycles: float = 3.0,
    excess_fdw_rule: str = "audibility",
    cal=None,
    progress=None,
    strength: float = 1.0,
    weights=None,
    adapt_rolloff: bool = True,
    prefilter=None,
    prefilter_sos=None,
    no_boost_mask=None,
    perceptual: float = 1.0,
    inversion: tuple | None = None,
    excursion_ceiling_db=None,
) -> Correction:
    """Design a mixed-phase correction FIR for one channel from its per-position
    impulse responses (Tikhonov inversion toward the target; coherence-weighted
    mixed-phase correction). `cal` (MicCal) removes the mic's own response.

    perceptual: 0..1 — how strongly boost is limited to auditory (ERB) resolution,
        so headroom is spent only on spectral errors the ear resolves as shape. This is
        the SAFE DEFAULT: with no knowledge of the loudspeaker, refusing boost on
        sub-critical-band dips is the only defensible way to protect a driver we know
        nothing about.

    excursion_ceiling_db: optional per-frequency boost ceiling on `freqs`, from measured
        driver parameters (corrector.excursion.boost_ceiling_db). When supplied it
        REPLACES both the flat max_boost taper and the ERB cap, because it is the real
        constraint rather than a proxy for it: the ERB cap declines boost on narrow dips
        as a stand-in for "we might hurt the driver", and once excursion is actually
        known that guess is strictly worse than the physics. Typically far more
        permissive through the upper bass and far stricter below a dipole's knee.

    progress: optional callable(stage: str, fraction: float) for UI feedback.
    """
    def _p(stage, frac):
        if progress:
            progress(stage, frac)

    _p("analyzing positions", 0.1)
    nfft = next_pow2(taps * 4)
    # A `prefilter` (e.g. the CAP modal-decay corrector) is applied to the
    # measurements first, so the whole pipeline designs on the *already-improved*
    # room and only handles the residual — no double-correction. Raw IRs are kept
    # for honest measured/predicted reporting.
    raw_irs = irs
    if prefilter_sos is not None and len(prefilter_sos):
        # The modal shaping as the IIR it actually is. Applied EXACTLY here, and shipped as
        # biquads rather than folded into the delivered FIR -- see the note at the fold below
        # for the measurement that forced this.
        from scipy.signal import sosfilt
        _sos = np.asarray(prefilter_sos, dtype=float)
        irs = [sosfilt(_sos, np.asarray(ir, dtype=float)) for ir in irs]
    elif prefilter is not None:
        irs = [fftconvolve(ir, prefilter)[: len(ir)] for ir in irs]
    freqs, meas_db, mags_db = _analyze_positions(irs, fs, nfft, weights=weights)
    if cal is not None:
        corr_c = cal.response_db(freqs)
        meas_db = meas_db - corr_c
        mags_db = [m - corr_c for m in mags_db]

    # smoothed source magnitude (power-domain, fine in the bass) + robust variance
    smooth = smooth_variable_octave(freqs, meas_db, frac_lo=smooth_lo, frac_hi=smooth_hi)
    if len(irs) > 1:
        sm_pos = [smooth_variable_octave(freqs, m, frac_lo=smooth_lo, frac_hi=smooth_hi)
                  for m in mags_db]
        std_db = np.std(np.asarray(sm_pos), axis=0)
        std_db = smooth_variable_octave(freqs, std_db, frac_lo=3, frac_hi=3, domain="db")
    else:
        std_db = np.zeros(len(freqs))

    mid = (freqs >= 200) & (freqs <= 2000)
    level_db = float(np.median(meas_db[mid]))
    ref = float(np.median(smooth[mid]))
    target_db = target_fn(freqs)
    if adapt_rolloff:
        # Don't demand bass (or top-octave) the speaker can't deliver — follow its
        # natural rolloff, preserving headroom and protecting the driver.
        #
        # Detect that rolloff on the RAW response, never on the prefiltered one. Low
        # frequency extension is a property of the speaker; the modal prefilter carves a
        # deliberate narrow notch, and reading that notch as a rolloff moved the detected
        # knee from 33 Hz to 46.9 Hz on a real capture — which collapsed the adapted
        # target onto the measured curve and dropped the boost demand at 25 and 30 Hz
        # from +4.5 and +12.8 dB to exactly zero. That is how enabling modal control
        # silently flattened the low bass.
        roll = smooth - ref
        if prefilter is not None or prefilter_sos is not None:
            f_raw, raw_db, _ = _analyze_positions(raw_irs, fs, nfft, weights=weights)
            if cal is not None:
                raw_db = raw_db - cal.response_db(f_raw)
            raw_sm = smooth_variable_octave(f_raw, raw_db, frac_lo=smooth_lo,
                                            frac_hi=smooth_hi)
            roll = raw_sm - float(np.median(raw_sm[mid]))
        target_db, _, _ = _adapt_target_to_rolloff(freqs, roll, target_db)
    taper = _log_taper(freqs, f_lo, f_hi)

    exc = None
    latency = 0
    if excess:
        _p("excess-phase correction", 0.35)
        # A reach of 0 Hz means "no excess-phase stage", which is a legitimate request:
        # it is how you get a zero-latency magnitude-only FIR for a video path. Without
        # this guard the band centres are built with geomspace(0, 0) and it raises
        # ValueError instead.
        exc, latency = (None, 0) if not excess_f_hi else _excess_correction(
            irs, fs, excess_taps, f_lo=f_lo, f_hi=excess_f_hi,
            cycles_lo=excess_cycles, cycles_hi=1.0, fdw_rule=excess_fdw_rule)

    _p("inverting toward target", 0.6)
    # --- Tikhonov inversion: G = T·M / (M² + β) --------------------------------
    M = 10.0 ** ((smooth - ref) / 20.0)             # normalised measured magnitude
    T = 10.0 ** (target_db / 20.0)
    # β0 chosen so max boost = 1/(2√β0) equals max_boost_db in-band
    beta0 = 1.0 / (4.0 * 10.0 ** (max_boost_db / 10.0))
    beta = beta0 + robust_var_k * (10.0 ** (std_db / 10.0) - 1.0)   # variance -> refuse
    prot = np.clip(_boost_limit(freqs, 1.0, protect_f), 0.02, 1.0)  # excursion
    beta = beta / prot
    # SNR: back off where the measured level is close to the noise floor
    noise_db = _noise_floor_db(irs, nfft)
    if cal is not None:
        # Compensate the noise floor too. `smooth` is already compensated, so
        # subtracting the cal from only one side of an SNR *introduces* the microphone
        # error into it: SNR = (meas - cal) - noise = true_SNR - cal, a bias equal to
        # the whole cal curve (a few dB across the band, more at the extremes). SNR is
        # a ratio of two signals through the same microphone, so the response cancels —
        # it has to be applied to both sides or neither.
        #
        # This is DRC v3.1.0's "moved microphone compensation to procedure beginning" in
        # the one place where our mid-procedure compensation was actually inconsistent.
        noise_db = noise_db - cal.response_db(freqs)
    noise_db = smooth_variable_octave(freqs, noise_db, frac_lo=3, frac_hi=1,
                                      domain="power")
    snr_db = smooth - noise_db
    beta = np.maximum(beta, beta0 * 10.0 ** (np.clip(12.0 - snr_db, 0.0, 40.0) / 10.0))
    beta = np.maximum(beta, (1.0 - taper) * 10.0)                   # band edges -> unity
    # Regularise toward UNITY, not zero. Where β is large — a band edge, low SNR, the
    # excursion-protected sub-bass, or below the speaker's natural rolloff — the
    # filter approaches 0 dB and LEAVES the measured response alone, instead of
    # pulling it toward silence. The toward-zero form G = T·M/(M²+β) cut open-baffle
    # sub-bass ~15 dB *below* its already-rolled-off level (and with the adapted
    # target = measured it gave M³/(M²+β), a deep cut, where we want exactly M).
    # β→0 gives the full T/M correction; β→∞ gives unity — response stays at M.
    if inversion is None:
        G = (T * M + beta) / (M ** 2 + beta)
    else:                        # A/B a registered inversion variant (see algorithms.py)
        from .algorithms import get
        G = get("inversion", *inversion).fn(T, M, beta)
    des_db = 20.0 * np.log10(G + _EPS)
    # Bound boost explicitly (unity-biased G no longer caps it via β0 alone): full
    # max_boost in-band, tapering to 0 an octave below protect_f (excursion).
    if excursion_ceiling_db is not None:
        ceil_ex = np.interp(freqs, freqs, np.asarray(excursion_ceiling_db, float)) \
            if np.ndim(excursion_ceiling_db) and len(np.atleast_1d(excursion_ceiling_db)) == len(freqs) \
            else np.full_like(freqs, float(np.max(excursion_ceiling_db)))
        des_db = soft_min_db(des_db, ceil_ex)
        perceptual = 0.0          # physics supersedes the auditory proxy
    else:
        des_db = soft_min_db(des_db, _boost_limit(freqs, max_boost_db, protect_f))
    if perceptual > 0.0:
        # Auditory-domain boost allocation: cap boost at its ERB-smoothed value, so
        # no headroom is spent on boost NARROWER THAN A CRITICAL BAND. A deep narrow
        # null is not resolved as spectral shape by the ear (its band's excitation is
        # dominated by the surrounding energy), it is the least position-robust part
        # of the response, and it is the least fillable. Cuts keep full resolution:
        # a narrow *peak* is audible (Bücklein 1981: peaks worse than dips) and costs
        # nothing to remove. Broad shelves/tilts pass through untouched.
        boost = np.maximum(des_db, 0.0)
        cap = np.maximum(smooth_erb(freqs, boost, domain="power"), 0.0)
        capped = np.minimum(des_db, cap)
        des_db = np.where(des_db > 0.0,
                          des_db + perceptual * (capped - des_db), des_db)
    # soft cut floor; fade to unity out of band
    des_db = np.where(des_db >= 0, des_db, -max_cut_db * np.tanh(-des_db / max_cut_db))
    if no_boost_mask is not None:
        # don't re-install a mode the prefilter just shortened (a narrow boost
        # would put the pole back); cuts stay allowed.
        m = _mask_on(no_boost_mask, freqs, fs)
        des_db = np.where(m & (des_db > 0), 0.0, des_db)
    des_db *= taper * float(strength)          # correction-strength macro (0..1)

    fir = _min_phase_from_mag(10.0 ** (des_db / 20.0), nfft, taps)
    if exc is not None:
        _p("refining magnitude", 0.85)
        fir = fftconvolve(fir, exc)
        if len(fir) > taps + latency:
            fir = fir[: taps + latency]
        # Measured refinement: the FDW-windowed excess corrector is not perfectly
        # all-pass, so null its residual magnitude ripple (and any truncation
        # error) by trimming toward the desired magnitude — exact, not a capped
        # pre-guess.
        actual = 20.0 * np.log10(np.abs(np.fft.rfft(fir, nfft)) + _EPS)
        resid = (des_db - np.median(des_db[mid])) - (actual - np.median(actual[mid]))
        # The clip was +/-6 dB and that was the binding constraint on this whole stage.
        #
        # Windowing an all-pass in time cannot keep it all-pass -- the shorter the window the
        # more magnitude ripple it leaves -- and this trim exists to null that ripple. Measured
        # on the synthetic multi-position room, the corrector's own ripple is 3.4-4.5 dB rms
        # RAW and 2.3-2.8 dB after ERB smoothing, with 8-10 dB peak-to-peak: well above the
        # ~1.2 dB at which a broad spectral feature is audible, so it is not a technicality.
        # Half-excursions reach 9 dB, so a +/-6 dB clip could not express the correction and
        # silently left the rest in place.
        #
        # At +/-18 the residual is expressible and the results saturate (+/-24 is identical).
        # Band flatness on that room, uncorrected 1.24 dB: the shipping "cycles" rule goes
        # 0.93 -> 0.31, and the short-window rules go from 1.47-2.05 to 0.31-0.38, which is
        # what makes an audibility-derived window viable at all.
        #
        # Not a boost-cap risk, and checked rather than assumed: the trim moves the filter
        # TOWARD `des_db`, which already respects the ceiling, so a large residual means the
        # corrector had drifted far from a compliant target rather than that the target is being
        # exceeded. Measured on both real captures at Max Boost 6 dB, delivered peak boost stays
        # 4.2-4.7 dB at every clip value tried.
        resid = smooth_variable_octave(freqs, np.clip(resid, -_TRIM_CLIP_DB, _TRIM_CLIP_DB),
                                       frac_lo=6, frac_hi=3, domain="db") * taper
        fir = fftconvolve(fir, _min_phase_from_mag(10.0 ** (resid / 20.0), nfft, taps))
        if len(fir) > taps + latency:
            fir = fir[: taps + latency]

    # Fold the prefilter into the delivered FIR -- unless it is an IIR, in which case DO NOT.
    #
    # A modal shaping section's own impulse response is as long as the decay it is aiming for,
    # and 16384 taps at 48 kHz is 341 ms. Rendering it into the FIR therefore works only when
    # the damping is aggressive. Measured against the exact IIR on a 30 Hz mode with T60 2.0 s
    # asked to come down to 1.2 s: the FIR achieved 1938 ms (i.e. nothing) where the biquads
    # achieved 1213 ms. Peak magnitude error between the two was 0.8 dB -- so the failure is
    # invisible in the frequency response and shows up only in DECAY, which is precisely the
    # quantity the stage exists to change and the one nothing was measuring.
    #
    # It fails hardest in the regime that is otherwise the right one: partial damping is far
    # more robust to pole-frequency error than trying to critically damp a Q-30 mode.
    if prefilter is not None and prefilter_sos is None:
        fir = fftconvolve(np.asarray(prefilter, dtype=float), fir)
        if len(fir) > taps + latency:
            fir = fir[: taps + latency]
    if prefilter is not None or prefilter_sos is not None:
        raw_freqs, raw_meas_db, _ = _analyze_positions(raw_irs, fs, nfft, weights=weights)
        if cal is not None:
            raw_meas_db = raw_meas_db - cal.response_db(raw_freqs)
        meas_db, level_db = raw_meas_db, float(np.median(raw_meas_db[mid]))

    Hc = np.fft.rfft(fir, nfft)
    if prefilter_sos is not None and len(prefilter_sos):
        # The shaping is no longer inside `fir`, so the prediction has to pick it up here or it
        # would report the room WITHOUT the stage that is about to be applied to it -- against a
        # measurement that has already been re-based on the raw room just above.
        from scipy.signal import sosfreqz
        _, Hs = sosfreqz(np.asarray(prefilter_sos, dtype=float), worN=freqs, fs=fs)
        Hc = Hc * Hs
    predicted = meas_db + 20.0 * np.log10(np.abs(Hc) + _EPS)
    predicted -= np.median(predicted[mid])
    weight = 1.0 / (1.0 + (std_db / 4.0) ** 2)       # reporting only
    lost = _bass_given_away(freqs, meas_db - np.median(meas_db[mid]), predicted,
                            target_db - np.median(target_db[mid]))
    _p("done", 1.0)

    return Correction(
        fir=fir.astype(np.float64), fs=fs, taps=len(fir), budget_taps=int(taps),
        latency_samples=latency, predicted_db=predicted,
        measured_db=meas_db - np.median(meas_db[mid]),
        freqs=freqs, weight=weight, std_db=std_db, level_db=level_db,
        bass_given_away_db=lost,
    )


def _budget(c: Correction) -> int:
    """The tap budget a post-design stage may truncate to. See `Correction.budget_taps`
    — using `c.taps` here is what let the filter grow by one latency per stage."""
    return int(getattr(c, "budget_taps", 0) or c.taps)


def _apply_trim(c: Correction, trim_db: np.ndarray, freqs: np.ndarray, nfft: int):
    """Fold a minimum-phase magnitude trim into a Correction, refreshing its
    predicted response. Shared by the matching and refinement stages."""
    from dataclasses import replace as _replace
    budget = _budget(c)
    fir = fftconvolve(np.asarray(c.fir, float),
                      _min_phase_from_mag(10.0 ** (trim_db / 20.0), nfft, budget))
    fir = fir[: budget + c.latency_samples]
    mid = (freqs >= 200) & (freqs <= 2000)
    pred = np.asarray(c.measured_db, float) + 20.0 * np.log10(
        np.abs(np.fft.rfft(fir, nfft))[: len(freqs)] + _EPS)
    if mid.any():
        pred = pred - np.median(pred[mid])
    return _replace(c, fir=fir, taps=len(fir), predicted_db=pred)


def _boost_headroom(c: Correction, trim_db: np.ndarray, freqs: np.ndarray, nfft: int,
                    max_boost_db: float | None, mask=None) -> np.ndarray:
    """How much of `trim_db` is still allowed before this channel breaches its boost
    ceiling (Max Boost, or 0 dB inside a damped-mode mask). <=0 where it must give."""
    if max_boost_db is None:
        return np.zeros_like(freqs)
    H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + _EPS)
    ceil = np.full_like(freqs, float(max_boost_db))
    if mask is not None:
        ceil = np.where(np.asarray(mask) > 0.5, np.minimum(ceil, 0.0), ceil)
    return ceil - (H[: len(freqs)] + trim_db)


def refine_from_measured(corrections: dict, achieved: dict, target_fn,
                         max_trim_db: float = 3.0, max_boost_db: float | None = None,
                         no_boost_mask: dict | None = None,
                         damping: float = 1.0, seat_weighted: bool = False) -> dict:
    """Second pass: fold the *measured* error back into the filters.

    `achieved` maps channel -> (freqs, dB) re-measured THROUGH the running correction
    (the verification sweep). The remaining error target−achieved is real: it contains
    everything the model got wrong — engine gain/latency, driver nonlinearity, the
    difference between predicted and actual convolution — which no in-sample metric
    can see. Folding a bounded amount of it back is the classic closed-loop step.

    Deliberately conservative, because the verification sweep is ONE mic position and
    chasing it hard would overfit that spot: the error is ERB-smoothed (audible shape
    only), bounded to ±max_trim_db, tapered out of band, and clipped to the same boost
    ceiling the first pass respected.

    `damping` applies a FRACTION of the residual. Under an automatic loop that runs this
    repeatedly, applying all of a partly-random error overshoots and then oscillates about
    the target instead of settling; a fraction converges, because the next pass gets
    another look at whatever is left.

    `seat_weighted` is what makes iterating at ONE position safe when the design was
    measured at several. The other seats cannot be re-measured every pass -- that would
    mean moving the microphone between passes, which is the opposite of automatic -- but
    they already said where they DISAGREE, and `Correction.std_db` carries it. Scaling the
    residual by that agreement means the loop is free to chase what every seat saw and
    declines to chase what only the middle one did, which is exactly the difference
    between refining a correction and overfitting a chair. The weight already existed and
    was computed "for reporting only"; this is the use it was waiting for.
    """
    out = dict(corrections)
    for ch, c in corrections.items():
        if ch not in achieved or c.freqs is None:
            continue
        freqs = np.asarray(c.freqs, dtype=float)
        nfft = 2 * (len(freqs) - 1)
        af, adb = achieved[ch]
        got = np.interp(freqs, np.asarray(af, float), np.asarray(adb, float))
        mid = (freqs >= 200) & (freqs <= 2000)
        err = target_fn(freqs) - got
        if mid.any():                          # shape only; level is the master fader's job
            err = err - np.median(err[mid])
        err = smooth_erb(freqs, err, domain="db")
        err = np.clip(err, -max_trim_db, max_trim_db) * _log_taper(freqs, 30.0, 16000.0)
        err = err * float(damping)
        if seat_weighted and getattr(c, "std_db", None) is not None:
            # 1/(1+(std/4)^2): full strength where the seats agreed, fading out where they
            # did not. A 4 dB spread halves the correction, which is about the point where a
            # feature is one chair's rather than the room's.
            std = np.asarray(c.std_db, dtype=float)
            if std.shape == freqs.shape:
                err = err * (1.0 / (1.0 + (std / 4.0) ** 2))
        head = _boost_headroom(c, err, freqs, nfft, max_boost_db,
                               (no_boost_mask or {}).get(ch))
        err = err + np.minimum(0.0, head)      # never breach the boost budget
        out[ch] = _apply_trim(c, err, freqs, nfft)
    return out


def _mask_on(mask, freqs, fs) -> np.ndarray:
    """A no-boost mask resampled onto `freqs`.

    The mask names *frequency bands* whose modes a prefilter already damped, so it is
    grid-independent information that happens to arrive as an rfft-length array. It was
    previously indexed positionally, which meant a design reporting a different number
    of bins (the parallel bank omitted the DC bin) could not broadcast against it at
    all. Interpolating as a float and re-thresholding keeps the masked bands and widens
    each edge by at most one bin.
    """
    m = np.asarray(mask, dtype=float)
    f = np.asarray(freqs, dtype=float)
    if m.shape == f.shape:
        return m > 0.5
    mf = np.fft.rfftfreq(2 * (len(m) - 1), 1.0 / float(fs))
    return np.interp(f, mf, m) > 0.5


def match_channel_pair(corrections: dict, left: int = 0, right: int = 1,
                       max_trim_db: float = 5.0, strength: float = 1.0,
                       max_boost_db: float | None = None,
                       no_boost_mask: dict | None = None) -> dict:
    """Match the two front channels to *each other* in the auditory domain.

    Per-channel correction aims each channel at the target independently, so the
    two channels diverge exactly where regularisation differs between them (a null
    in L that β refuses to fill, absent in R). But the ear is far more sensitive to
    an interaural level difference (ILD JND ≈ 0.5-1 dB) than to both channels being
    equally off-target: a shared deviation is a tonal-balance choice, whereas a
    *difference* pulls the phantom image sideways and smears it frequency-by-
    frequency. So we correct the L/R difference harder than either channel's
    absolute flatness.

    The residual difference is ERB-smoothed (matching only what is heard as shape,
    not narrow interference detail that moves with the mic), bounded to
    ±max_trim_db, and applied *symmetrically* — half to each channel, minimum-phase
    — so it costs no net level and adds no latency. The ±5 dB default is where the
    bound stops binding on real measurements: across three captures a ±8 dB limit
    gave results identical to ±5, so nothing is being chased without end. The broadband level offset is
    removed first: that is inter_channel_align's job (a gain, not a filter).

    Returns a new dict of Corrections; inputs are not modified.

    KNOWN INTERACTION (found by the test suite, not yet fixed): when the modal stage is
    active its no_boost_mask sets the ceiling to 0 dB across the masked bins, and since
    the common-cut fallback then has no headroom anywhere in those bands it can cancel
    the whole trim - so on a design already sitting at its cap, L/R matching silently
    does nothing. Evidence: with modal control off the interaural error goes 0.500 ->
    0.189 dB; with it on, both read 0.500. The fix is to let the cut side of the trim
    through where the mask only forbids boost, which needs its own measurement.
    """
    from dataclasses import replace as _replace
    if left not in corrections or right not in corrections:
        return corrections
    cl, cr = corrections[left], corrections[right]
    if cl.predicted_db is None or cr.predicted_db is None or cl.freqs is None:
        return corrections
    freqs = np.asarray(cl.freqs, dtype=float)
    mid = (freqs >= 200) & (freqs <= 2000)
    diff = np.asarray(cl.predicted_db, float) - np.asarray(cr.predicted_db, float)
    if mid.any():                       # shape only - level match is a separate gain
        diff = diff - np.median(diff[mid])
    diff = smooth_erb(freqs, diff, domain="db")
    diff = np.clip(diff, -max_trim_db, max_trim_db) * float(strength)
    # in-band only: never fight the band edges or the un-measured extremes
    diff *= _log_taper(freqs, 30.0, 16000.0)
    nfft = 2 * (len(freqs) - 1)
    # Respect the boost budget. Only the DIFFERENCE between the channels matters
    # perceptually, and the split between them is free, so where +diff/2 would push
    # a channel past its boost ceiling (the user's Max Boost, or a modal
    # no_boost_mask bin whose pole we just damped and must not reinstall) we add a
    # COMMON cut to both channels instead. That keeps the interaural correction
    # exact while never boosting past the cap — the alternative, clamping one
    # channel, would silently give up the match it was asked for.
    trims = {left: -0.5 * diff, right: +0.5 * diff}
    if max_boost_db is not None:
        head = []
        for ch in (left, right):
            c = corrections[ch]
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + _EPS)
            ceil = np.full_like(freqs, float(max_boost_db))
            m = (no_boost_mask or {}).get(ch)
            if m is not None:
                # A damped mode must not be re-installed, so this stage may not ADD
                # boost here — but it must not claw back gain the base design already
                # placed and already vetted against the same mask. Forcing the ceiling
                # to 0 dB did the latter: where the design legitimately boosted +4.8 dB
                # under a masked bin, head went to -4.8 and the common cut removed the
                # bass correction from BOTH channels.
                hold = np.maximum(H[: len(freqs)], 0.0)
                ceil = np.where(_mask_on(m, freqs, c.fs), np.minimum(ceil, hold), ceil)
            head.append(ceil - (H[: len(freqs)] + trims[ch]))
        common = np.minimum(0.0, np.minimum(head[0], head[1]))
        trims = {ch: trims[ch] + common for ch in (left, right)}
    def _build(tr):
        """Realise the trims. Returns {ch: (fir, Hc)}."""
        got = {}
        for ch in (left, right):
            c = corrections[ch]
            budget = _budget(c)
            trim = _min_phase_from_mag(10.0 ** (tr[ch] / 20.0), nfft, budget)
            fir = fftconvolve(np.asarray(c.fir, float), trim)[: budget + c.latency_samples]
            got[ch] = (fir, np.fft.rfft(fir, nfft))
        return got

    built = _build(trims)
    if max_boost_db is not None:
        # Verify the cap on the filter actually DELIVERED, not on the requested trim.
        # The trim is a min-phase filter truncated to c.taps from an nfft-point spectrum,
        # so its realised magnitude is not the requested one; checking the request let a
        # 3 dB cap ship at 4.21 dB. Re-cut by the measured overshoot and rebuild. Cheap:
        # one extra pair of FFTs per pass, and it converges in one or two.
        band = (freqs >= 20.0) & (freqs <= 20000.0)
        for _ in range(3):
            over = max(
                float((20.0 * np.log10(np.abs(built[ch][1][: len(freqs)]) + _EPS)
                       - float(max_boost_db))[band].max())
                for ch in (left, right))
            if over <= _CAP_TOL_DB:
                break
            trims = {ch: trims[ch] - (over + 0.02) for ch in (left, right)}
            built = _build(trims)
    out = dict(corrections)
    for ch in (left, right):
        c = corrections[ch]
        fir, Hc = built[ch]
        pred = np.asarray(c.measured_db, float) + 20.0 * np.log10(np.abs(Hc) + _EPS)
        if mid.any():
            pred = pred - np.median(pred[mid])
        new = _replace(c, fir=fir, taps=len(fir), predicted_db=pred)
        if hasattr(c, "parallel"):      # dataclasses.replace drops dynamic attrs
            new.parallel = c.parallel
        out[ch] = new
    return out


def match_channel_group(corrections: dict, channels: tuple[int, ...] | list[int],
                        max_trim_db: float = 5.0, strength: float = 1.0,
                        max_boost_db: float | None = None,
                        no_boost_mask: dict | None = None,
                        f_lo: float = 80.0, f_hi: float = 16000.0) -> dict:
    """Match a group of channels (e.g. L-C-R or surround pairs) in the ERB domain.

    Generalises `match_channel_pair` to K >= 2 channels so panning across Front
    L-C-R or surround pairs has consistent timbre. Each channel is trimmed toward
    the group's mean ERB-smoothed response, with the same boost-budget-aware common
    cut so the inter-channel match never breaches `max_boost_db` or `no_boost_mask`.
    Zero added latency.
    """
    from dataclasses import replace as _replace
    chs = [ch for ch in channels if ch in corrections
           and corrections[ch].predicted_db is not None
           and corrections[ch].freqs is not None]
    if len(chs) < 2:
        return corrections
    if len(chs) == 2 and f_lo <= 35.0:
        return match_channel_pair(corrections, left=chs[0], right=chs[1],
                                  max_trim_db=max_trim_db, strength=strength,
                                  max_boost_db=max_boost_db,
                                  no_boost_mask=no_boost_mask)
    freqs = np.asarray(corrections[chs[0]].freqs, dtype=float)
    mid = (freqs >= 200) & (freqs <= 2000)
    preds = {}
    for ch in chs:
        p = np.asarray(corrections[ch].predicted_db, dtype=float)
        if mid.any():
            p = p - np.median(p[mid])
        preds[ch] = p
    mean_p = np.mean(np.asarray([preds[ch] for ch in chs]), axis=0)
    taper = _log_taper(freqs, f_lo, f_hi)
    trims = {}
    for ch in chs:
        d = smooth_erb(freqs, mean_p - preds[ch], domain="db")
        d = np.clip(d, -max_trim_db, max_trim_db) * float(strength) * taper
        trims[ch] = d

    nfft = 2 * (len(freqs) - 1)
    if max_boost_db is not None:
        heads = []
        for ch in chs:
            c = corrections[ch]
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + _EPS)
            ceil = np.full_like(freqs, float(max_boost_db))
            m = (no_boost_mask or {}).get(ch)
            if m is not None:
                hold = np.maximum(H[: len(freqs)], 0.0)
                ceil = np.where(_mask_on(m, freqs, c.fs), np.minimum(ceil, hold), ceil)
            heads.append(ceil - (H[: len(freqs)] + trims[ch]))
        common = np.minimum(0.0, np.minimum.reduce(heads))
        trims = {ch: trims[ch] + common for ch in chs}

    def _build(tr):
        got = {}
        for ch in chs:
            c = corrections[ch]
            budget = _budget(c)
            trim = _min_phase_from_mag(10.0 ** (tr[ch] / 20.0), nfft, budget)
            fir = fftconvolve(np.asarray(c.fir, float), trim)[: budget + c.latency_samples]
            got[ch] = (fir, np.fft.rfft(fir, nfft))
        return got

    built = _build(trims)
    if max_boost_db is not None:
        band = (freqs >= 20.0) & (freqs <= 20000.0)
        for _ in range(3):
            over = max(
                float((20.0 * np.log10(np.abs(built[ch][1][: len(freqs)]) + _EPS)
                       - float(max_boost_db))[band].max())
                for ch in chs)
            if over <= _CAP_TOL_DB:
                break
            trims = {ch: trims[ch] - (over + 0.02) for ch in chs}
            built = _build(trims)

    out = dict(corrections)
    for ch in chs:
        c = corrections[ch]
        fir, Hc = built[ch]
        pred = np.asarray(c.measured_db, float) + 20.0 * np.log10(np.abs(Hc) + _EPS)
        if mid.any():
            pred = pred - np.median(pred[mid])
        new = _replace(c, fir=fir, taps=len(fir), predicted_db=pred)
        if hasattr(c, "parallel"):
            new.parallel = c.parallel
        out[ch] = new
    return out


def _allpass_sos(f0_hz: float, r: float, fs: float) -> np.ndarray:
    """Single 2nd-order causal unit-magnitude all-pass section (poles at r·e^{±jω0})."""
    w0 = 2.0 * np.pi * float(f0_hz) / float(fs)
    a1 = -2.0 * float(r) * np.cos(w0)
    a2 = float(r) ** 2
    return np.array([[a2, a1, 1.0, 1.0, a1, a2]], dtype=float)


def align_interaural_phase(corrections: dict, left: int = 0, right: int = 1,
                           f_lo: float = 100.0, f_hi: float = 800.0,
                           max_latency_ms: float = 2.0) -> dict:
    """Align L/R interaural phase in the ITD band (100-800 Hz) via a 2-biquad all-pass.

    By Rayleigh's Duplex Theory, horizontal localisation below ~1.5 kHz is governed
    by Interaural Time Difference (ITD, audible down to ~10-20 us). Asymmetric
    minimum-phase room corrections on L and R introduce divergent group delays in
    100-800 Hz that blur the phantom centre.

    Fits a strictly unit-magnitude (|A(e^jω)| = 1) 2-section causal all-pass on the
    leading channel within a `max_latency_ms` (<= 2 ms) group-delay budget. Leaves
    magnitudes, boost caps, and excursion effort mathematically unchanged, and only
    applies the all-pass when it reduces ITD-band RMS phase divergence by >10%.
    """
    from dataclasses import replace as _replace
    from scipy.optimize import minimize
    from scipy.signal import sosfilt, sosfreqz

    if left not in corrections or right not in corrections:
        return corrections
    cl, cr = corrections[left], corrections[right]
    fs = int(cl.fs)
    nfft = 1 << 15
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    band = (freqs >= f_lo) & (freqs <= f_hi)
    if not band.any():
        return corrections

    Hl = np.fft.rfft(np.asarray(cl.fir, float), nfft)
    Hr = np.fft.rfft(np.asarray(cr.fir, float), nfft)
    dphi = np.unwrap(np.angle(Hl[band] * np.conj(Hr[band])))
    w = 2.0 * np.pi * freqs[band]
    # Remove any pure constant 2*pi*k offset while keeping relative slope & shape
    dphi = dphi - 2.0 * np.pi * np.round(float(np.median(dphi)) / (2.0 * np.pi))
    rms_before = float(np.sqrt(np.mean(dphi ** 2)))
    if rms_before < 0.05:                  # already aligned within ~3 deg
        return corrections

    # Mean group-delay difference: negative slope of (phi_L - phi_R) means L lags R.
    gd_diff_s = -float(np.median(np.gradient(dphi, w)))
    # Apply the causal all-pass (which adds positive delay, i.e., negative phase) to
    # whichever channel currently LEADS.
    if gd_diff_s <= 0.0:
        target_ch = left                   # L leads R -> delay L to match R
        want_phi = -dphi
    else:
        target_ch = right                  # R leads L -> delay R to match L
        want_phi = dphi

    # Ensure want_phi is non-positive (causal delay) on average
    want_phi = want_phi - float(np.max(want_phi)) if float(np.median(want_phi)) > 0 else want_phi

    def _ap_phase(params):
        f1, r1, f2, r2 = params
        sos = np.vstack([_allpass_sos(f1, r1, fs), _allpass_sos(f2, r2, fs)])
        _, H = sosfreqz(sos, worN=freqs[band], fs=fs)
        return np.unwrap(np.angle(H))

    def _loss(params):
        ph = _ap_phase(params)
        gd_ms = -np.gradient(ph, w) * 1e3
        over = np.maximum(float(np.max(gd_ms)) - float(max_latency_ms), 0.0)
        # Allow a tiny constant phase offset (mean) only as 0 (keep absolute phase tight)
        err = ph - want_phi
        return float(np.mean(err ** 2)) + 10.0 * (over ** 2)

    x0 = np.array([220.0, 0.72, 520.0, 0.65], dtype=float)
    bounds = [(80.0, 450.0), (0.20, 0.90), (300.0, 1200.0), (0.20, 0.90)]
    res = minimize(_loss, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 60})
    f1, r1, f2, r2 = res.x
    sos = np.vstack([_allpass_sos(f1, r1, fs), _allpass_sos(f2, r2, fs)])
    ph_ap = _ap_phase(res.x)
    gd_max_ms = float(np.max(-np.gradient(ph_ap, w) * 1e3))
    resid = dphi + ph_ap if target_ch == left else dphi - ph_ap
    resid = resid - 2.0 * np.pi * np.round(float(np.median(resid)) / (2.0 * np.pi))
    rms_after = float(np.sqrt(np.mean(resid ** 2)))

    if rms_after >= rms_before * 0.90 or gd_max_ms > max_latency_ms + 0.25:
        return corrections

    c = corrections[target_ch]
    extra = int(np.ceil(max(gd_max_ms, 0.0) * 1e-3 * fs))
    fir_in = np.asarray(c.fir, dtype=float)
    fir_pad = np.pad(fir_in, (0, extra))
    fir_out = sosfilt(sos, fir_pad)[: _budget(c) + c.latency_samples + extra]
    out = dict(corrections)
    new = _replace(c, fir=fir_out, taps=len(fir_out),
                   latency_samples=c.latency_samples + extra)
    if hasattr(c, "parallel"):
        new.parallel = c.parallel
    out[target_ch] = new
    return out


def align_crossover_phase(corrections: dict, main_channels: tuple[int, ...] | list[int],
                          sub_channel: int, irs_by_ch: dict, fs: int,
                          crossover_hz: float = 80.0,
                          delays_ms: dict | None = None,
                          max_latency_ms: float = 2.0) -> dict:
    """Align subwoofer-to-mains phase across the LR4 crossover band via a causal all-pass.

    Even after bulk arrival-delay alignment, the subwoofer + LR4 crossover + room bass
    phase can sit 60-180 deg out of phase with the mains across [0.5*fc, 2*fc], causing
    a dip or sluggishness through the crossover. Fits a strictly unit-magnitude 2-biquad
    causal all-pass on `sub_channel` within `max_latency_ms` to maximise energy-weighted
    coherent summation |H_mains(f) + H_sub(f) * A(f)| across the crossover band.

    Leaves subwoofer magnitude, boost caps, and excursion effort unchanged, and only
    applies the all-pass when it improves weighted crossover coherence by >0.05.
    """
    from dataclasses import replace as _replace
    from scipy.optimize import minimize
    from scipy.signal import butter, sosfilt, sosfreqz

    if sub_channel not in corrections or sub_channel not in irs_by_ch:
        return corrections
    mains = [m for m in main_channels
             if m != sub_channel and m in corrections and m in irs_by_ch]
    if not mains or crossover_hz <= 20.0:
        return corrections

    nfft = 1 << 15
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    f_lo = max(25.0, 0.5 * float(crossover_hz))
    f_hi = min(300.0, 2.0 * float(crossover_hz))
    band = (freqs >= f_lo) & (freqs <= f_hi)
    if int(band.sum()) < 8:
        return corrections
    fb = freqs[band]
    w = 2.0 * np.pi * fb

    # Exact 4th-order Linkwitz-Riley (two cascaded 2nd-order Butterworth sections)
    wn = float(crossover_hz) / (0.5 * fs)
    if not (0.0 < wn < 0.99):
        return corrections
    hp2 = butter(2, wn, btype="high", output="sos")
    lp2 = butter(2, wn, btype="low", output="sos")
    _, H_hp = sosfreqz(np.vstack([hp2, hp2]), worN=fb, fs=fs)
    _, H_lp = sosfreqz(np.vstack([lp2, lp2]), worN=fb, fs=fs)

    dmap = delays_ms or {}

    def _chan_resp(ch, H_xo):
        irs = irs_by_ch[ch]
        ir_list = irs if isinstance(irs, (list, tuple)) else [irs]
        # Representative IR (position 0 = primary seat)
        ir0 = np.asarray(ir_list[0], dtype=float)
        H_ir = np.fft.rfft(ir0, nfft)[band]
        H_corr = np.fft.rfft(np.asarray(corrections[ch].fir, dtype=float), nfft)[band]
        d_s = float(dmap.get(ch, dmap.get(str(ch), 0.0)) or 0.0) * 1e-3
        H_dly = np.exp(-1j * w * d_s)
        return H_ir * H_corr * H_xo * H_dly

    H_mains = np.mean([_chan_resp(m, H_hp) for m in mains], axis=0)
    H_sub = _chan_resp(sub_channel, H_lp)

    # Weight by the geometric overlap |H_mains| * |H_sub| so the crossover point dominates
    wt = np.abs(H_mains) * np.abs(H_sub)
    wt_sum = float(np.sum(wt))
    if wt_sum <= _EPS:
        return corrections
    wt = wt / wt_sum

    dphi = np.angle(H_sub * np.conj(H_mains))
    coh_before = float(np.sum(wt * np.cos(dphi)))
    if coh_before > 0.96:
        return corrections

    def _ap_phase(params):
        f1, r1, f2, r2 = params
        sos = np.vstack([_allpass_sos(f1, r1, fs), _allpass_sos(f2, r2, fs)])
        _, H = sosfreqz(sos, worN=fb, fs=fs)
        return np.unwrap(np.angle(H))

    def _loss(params):
        ph = _ap_phase(params)
        gd_ms = -np.gradient(ph, w) * 1e3
        over = np.maximum(float(np.max(gd_ms)) - float(max_latency_ms), 0.0)
        coh = float(np.sum(wt * np.cos(dphi + ph)))
        return -coh + 10.0 * (over ** 2)

    x0 = np.array([float(crossover_hz) * 0.9, 0.95, float(crossover_hz) * 1.4, 0.92],
                  dtype=float)
    bounds = [(max(25.0, crossover_hz * 0.4), crossover_hz * 1.8), (0.50, 0.992),
              (max(35.0, crossover_hz * 0.6), min(400.0, crossover_hz * 3.0)), (0.50, 0.992)]
    res = minimize(_loss, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 80})
    f1, r1, f2, r2 = res.x
    sos = np.vstack([_allpass_sos(f1, r1, fs), _allpass_sos(f2, r2, fs)])
    ph_ap = _ap_phase(res.x)
    gd_max_ms = float(np.max(-np.gradient(ph_ap, w) * 1e3))
    coh_after = float(np.sum(wt * np.cos(dphi + ph_ap)))

    if coh_after < coh_before + 0.05 or gd_max_ms > max_latency_ms + 0.25:
        return corrections

    c = corrections[sub_channel]
    extra = int(np.ceil(max(gd_max_ms, 0.0) * 1e-3 * fs))
    fir_in = np.asarray(c.fir, dtype=float)
    fir_pad = np.pad(fir_in, (0, extra))
    fir_out = sosfilt(sos, fir_pad)[: _budget(c) + c.latency_samples + extra]
    out = dict(corrections)
    new = _replace(c, fir=fir_out, taps=len(fir_out),
                   latency_samples=c.latency_samples + extra)
    if hasattr(c, "parallel"):
        new.parallel = c.parallel
    out[sub_channel] = new
    return out
