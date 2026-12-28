"""Fixed-pole parallel filters: correction with long memory and zero latency.

The realisation is a bank of second-order sections driven by the same input, their
outputs summed, plus a short FIR:

    H(z) = sum_k (b_k0 + b_k1 z^-1) / (1 + a_k1 z^-1 + a_k2 z^-2)  +  sum_m c_m z^-m

with the **denominators fixed in advance** and never fitted. That single choice is
what makes the method interesting, and it resolves a trilemma we have been living
with:

* an FIR puts every pole at the origin, so its memory is bounded by its tap count —
  5 Hz resolution at 48 kHz needs ~9800 taps and, if linear phase, ~100 ms of latency;
* a fitted IIR gets long memory cheaply, but the parameters appear in a denominator,
  so the objective is non-convex: local minima, iterative fitting, and stability that
  must be checked and repaired;
* poles placed analytically and left alone give **both**. H is linear in the unknown
  numerators, so design is one ordinary least-squares solve — convex, unique, no
  initialisation — and stability is structural rather than verified, because the poles
  are inputs. Nothing in the fit can move them out of the unit disc.

Memory is then decoupled from coefficient count: radii near 0.9999 give ~1 s of decay
at a few hundred multiply-accumulates per sample and **no latency at all**, where an
equal-memory FIR costs 48000 MAC/sample and half a second of delay.

Basis and derivations: Bank, "Direct Design of Parallel Second-Order Filters for
Instrument Body Modeling", ICMC 2007; "Logarithmic Frequency Scale Parallel Filter
Design...", IEEE SPL 18(2), 2011; "Audio Equalization with Fixed-Pole Parallel
Filters", JAES 61(1/2), 2013. Kautz relatives: Paatero & Karjalainen, JAES 51(1),
2003; Karjalainen & Paatero, EURASIP JASP 2007.

Three things here go beyond a direct implementation of that method, and each is
measured in tests/test_parallel.py:

1. **Poles placed on the room's measured modes.** Uniform linear spacing at the modal
   bandwidth needs ~47 sections below the Schroeder frequency to guarantee that every
   mode falls inside the basis. But we already identify the actual modal frequencies
   (corrector/modal.py, pooled common-pole estimation), so poles can be placed *on*
   them and the uniform grid thinned. Same or better fit for materially fewer sections.
2. **Multi-position fitting.** The source method designs against a power average of the
   measurements. Because the corrected response at position p is R_p · Φw — still
   linear in w — one can instead minimise the error across all positions directly, as
   one stacked least-squares problem. That is a different and generally better optimum,
   and it declines to boost nulls of its own accord, since a boost that helps one
   position hurts another.
3. **Auditory-domain weighting**, consistent with the rest of this project: the fit
   weight follows ERB bandwidth rather than a plain log grid.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .analyze import _EPS, erb_hz, smooth_erb

#: How far the delivered response may sit above the requested Max Boost before the
#: outer re-aim loop tries again. Tight enough that the cap means what it says.
_CAP_TOL_DB = 0.1


def erb_rate(f):
    """ERB-number scale (Glasberg & Moore 1990)."""
    return 21.4 * np.log10(1.0 + 0.00437 * np.asarray(f, dtype=float))


def erb_rate_inv(e):
    return (10.0 ** (np.asarray(e, dtype=float) / 21.4) - 1.0) / 0.00437


def place_poles(fs: float, *, f_min: float = 18.0, f_max: float = 20000.0,
                f_schroeder: float = 250.0, t60_hint: float = 0.45,
                poles_per_erb: float = 2.0, bw_factor: float = 1.1,
                mode_freqs=None, thin_modal: float = 1.0) -> np.ndarray:
    """Conjugate pole pairs spanning the band, one representative per pair.

    Frequencies follow the room's two regimes, split at the Schroeder frequency:

    * **below** it the field is modal — discrete resonances whose bandwidth is set by
      decay time, Δf = 2.2/T60 Hz, *constant in Hz*. Spacing must therefore be linear.
      Log or ERB spacing under-populates exactly the region where the room is worst: at
      100 Hz, 2 poles/ERB sits them ~14 Hz apart, so a 5 Hz mode is not in the span of
      the basis at all, and the fit error then plateaus no matter how many poles are
      added.
    * **above** it the field is statistical — individual peaks are neither stable across
      position nor separately audible — so ERB-rate spacing is exactly enough.

    Radii come from local spacing rather than a chosen Q: bw_k = bw_factor × (distance
    to neighbours), r = exp(−π·bw/fs). Adjacent sections then cross near their −3 dB
    points, giving continuous coverage with no gaps and no redundancy, and Q becomes a
    derived quantity (high at LF, low at HF) rather than a parameter.

    mode_freqs: measured modal frequencies. Given these, poles are placed *on* the
    modes and the uniform modal grid is thinned by `thin_modal` (1.0 = keep it as
    well, 2.0 = keep every other point, etc.) — the basis then spends its sections
    where the room actually resonates instead of covering the band blindly.
    """
    f_max = min(f_max, 0.47 * fs)
    f_schroeder = float(np.clip(f_schroeder, f_min, f_max))
    modal_bw = 2.2 / max(t60_hint, 1e-3)
    step = modal_bw * max(thin_modal, 1e-6)
    f_modal = np.arange(f_min, f_schroeder, step)
    if mode_freqs is not None and len(mode_freqs):
        mf = np.asarray([f for f in np.atleast_1d(mode_freqs)
                         if f_min <= f < f_schroeder], dtype=float)
        f_modal = np.concatenate([f_modal, mf])
    e0, e1 = erb_rate(f_schroeder), erb_rate(f_max)
    n_hi = max(int(np.ceil((e1 - e0) * poles_per_erb)) + 1, 2)
    f_stat = erb_rate_inv(np.linspace(e0, e1, n_hi))
    f = np.unique(np.concatenate([f_modal, f_stat]))
    f = f[(f > 0) & (f < 0.5 * fs)]
    bw = bw_factor * np.gradient(f)
    r = np.exp(-np.pi * np.maximum(bw, 0.05) / fs)
    return np.clip(r, 0.0, 0.99999) * np.exp(2j * np.pi * f / fs)


def denominators(poles: np.ndarray) -> np.ndarray:
    """(a0, a1, a2) per conjugate pair: 1 − 2·Re(p)·z⁻¹ + |p|²·z⁻²."""
    p = np.atleast_1d(np.asarray(poles, dtype=complex))
    return np.column_stack([np.ones(p.size), -2.0 * p.real, np.abs(p) ** 2])


def design_matrix(poles: np.ndarray, freqs: np.ndarray, fs: float,
                  n_fir: int = 12) -> np.ndarray:
    """Basis responses on the grid: two columns per section (its numerator has two
    free coefficients), plus n_fir delay columns. H is a linear combination of these,
    which is the entire reason the design is convex."""
    z1 = np.exp(-1j * 2.0 * np.pi * np.asarray(freqs, float) / fs)
    cols = []
    for a0, a1, a2 in denominators(poles):
        A = a0 + a1 * z1 + a2 * z1 ** 2
        cols.append(1.0 / A)
        cols.append(z1 / A)
    cols.extend(z1 ** m for m in range(n_fir))
    return np.column_stack(cols)


def _solve(A: np.ndarray, b: np.ndarray, ridge: float) -> np.ndarray:
    """Equilibrated, lightly ridged least squares.

    Column equilibration is not optional: a high-Q low-frequency column is enormous
    near its own pole and negligible elsewhere, so raw column norms span some five
    orders of magnitude and the condition number runs to ~1e7. Dividing each column by
    its norm recovers three orders of it.

    The ridge is measured against the **spectral norm of the equilibrated matrix**, so
    it stays a numerical safety net. Scaling it by the row count instead — the natural-
    looking choice — over-regularises by orders of magnitude and produces a fit error
    that plateaus as poles are added, which is very easy to misread as a resolution
    limit of the basis rather than as a bug in the regulariser.
    """
    scale = np.linalg.norm(A, axis=0)
    scale[scale == 0] = 1.0
    An = A / scale
    n = An.shape[1]
    if ridge > 0:
        # Normal equations (An^T An + lam I) x = An^T b: exact Tikhonov solution in
        # O(m*n^2 + n^3/3) via BLAS dsyrk + Cholesky instead of two O(m*n^2) SVDs.
        G = An.T @ An
        # Largest eigenvalue of G equals ||An||_2^2.
        max_eig = float(np.linalg.eigvalsh(G)[-1])
        lam = float(ridge) * max(max_eig, 0.0)
        G_reg = G.copy()
        G_reg.flat[:: n + 1] += lam
        rhs = An.T @ b
        try:
            from scipy.linalg import cho_factor, cho_solve
            x = cho_solve(cho_factor(G_reg, overwrite_a=True, check_finite=False),
                          rhs, check_finite=False)
            return x / scale
        except Exception:
            An = np.vstack([An, np.sqrt(lam) * np.eye(n)])
            b = np.concatenate([b, np.zeros(n)])
    return np.linalg.lstsq(An, b, rcond=1e-14)[0] / scale


def fit_weights(Phi: np.ndarray, target: np.ndarray, weight=None, *,
                n_irls: int = 4, ridge: float = 1e-10) -> np.ndarray:
    """Real-coefficient complex least squares, IRLS toward decibel error.

    Minimising |T − H|² over-weights high-gain regions: the same 1 dB error counts four
    times as much where |T| is doubled. Since 20·log10(|H|/|T|) ≈ 8.686·|H−T|/|T|,
    weighting each residual by 1/|T| turns the objective into squared dB error, and
    reweighting by the *achieved* response iterates it — a Gauss–Newton step on the
    log-magnitude objective. Every subproblem stays convex, so there is no
    local-minimum risk; four iterations suffice.
    """
    w = np.ones(target.size) if weight is None else np.asarray(weight, float).copy()
    w = w / max(np.mean(w), _EPS)
    coef = None
    for it in range(max(1, n_irls)):
        ref = np.abs(target) if it == 0 else np.abs(Phi @ coef)
        wt = w / np.maximum(ref, 1e-3)
        wt = wt / max(np.mean(wt), _EPS)
        Pw = Phi * wt[:, None]
        A = np.vstack([Pw.real, Pw.imag])
        b = np.concatenate([(target * wt).real, (target * wt).imag])
        coef = _solve(A, b, ridge)
    return coef


def fit_multiposition(Phi: np.ndarray, responses: list, desired: np.ndarray,
                      weight=None, *, n_irls: int = 4, ridge: float = 1e-10):
    """Fit the correction against every measured position at once.

    Rather than correcting a power average, minimise

        sum_p sum_i W_i² | D_i − R_p,i · [Φw]_i |²

    which is still linear in w — one stacked solve with design matrix
    [diag(R_1)Φ; …; diag(R_P)Φ]. This is a different optimum from correcting the
    average, and a better-behaved one: it **declines to boost nulls without being
    told to**, because a boost that flatters the position where the null sits makes
    every other position worse. Cost is P× the rows, the same solve.
    """
    R = [np.asarray(r, dtype=complex) for r in responses]
    if not R:
        raise ValueError("need at least one measured response")
    w = np.ones(desired.size) if weight is None else np.asarray(weight, float).copy()
    w = w / max(np.mean(w), _EPS)
    coef = None
    for it in range(max(1, n_irls)):
        # reference for the dB reweighting: the achieved corrected response, averaged
        # in power over positions (on the first pass, the uncorrected average)
        if it == 0:
            ref = np.sqrt(np.mean([np.abs(r) ** 2 for r in R], axis=0))
            ref = np.maximum(np.abs(desired) / np.maximum(ref, _EPS), 1e-3)
        else:
            H = Phi @ coef
            ref = np.sqrt(np.mean([np.abs(r * H) ** 2 for r in R], axis=0))
        wt = w / np.maximum(ref, 1e-3)
        wt = wt / max(np.mean(wt), _EPS)
        rows, rhs = [], []
        for r in R:
            Pw = (Phi * r[:, None]) * wt[:, None]
            rows.append(np.vstack([Pw.real, Pw.imag]))
            rhs.append(np.concatenate([(desired * wt).real, (desired * wt).imag]))
        coef = _solve(np.vstack(rows), np.concatenate(rhs), ridge)
    return coef


def to_sos(poles: np.ndarray, coef: np.ndarray, n_fir: int = 12):
    """Split the weight vector into a biquad SOS array and the FIR tail."""
    k = np.atleast_1d(poles).size
    dens = denominators(poles)
    b = coef[: 2 * k].reshape(k, 2)
    fir = np.asarray(coef[2 * k: 2 * k + n_fir], dtype=float)
    sos = np.column_stack([b[:, 0], b[:, 1], np.zeros(k), dens])
    return sos, fir


def response(sos: np.ndarray, fir: np.ndarray, freqs: np.ndarray, fs: float):
    """Complex response of the parallel bank plus FIR tail."""
    z1 = np.exp(-1j * 2.0 * np.pi * np.asarray(freqs, float) / fs)
    H = np.zeros(z1.size, dtype=complex)
    for b0, b1, _b2, a0, a1, a2 in np.atleast_2d(sos):
        H += (b0 + b1 * z1) / (a0 + a1 * z1 + a2 * z1 ** 2)
    for m, c in enumerate(np.atleast_1d(fir)):
        H += c * z1 ** m
    return H


def to_fir(sos: np.ndarray, fir: np.ndarray, fs: float, taps: int = 16384):
    """Impulse response of the bank, for runtimes that convolve rather than run
    biquads. This throws away the method's headline advantage — truncating to `taps`
    reimposes exactly the memory limit the fixed poles were chosen to escape — so it
    exists to make the design auditionable in an FIR pipeline, not as the intended
    realisation.
    """
    from scipy.signal import sosfilt
    x = np.zeros(int(taps))
    x[0] = 1.0
    y = np.zeros_like(x)
    for row in np.atleast_2d(sos):
        y += sosfilt(np.atleast_2d(row), x)
    for m, c in enumerate(np.atleast_1d(fir)):
        if m < y.size:
            y[m] += c
    return y


def stability(sos: np.ndarray) -> dict:
    """Structural stability check. Should be vacuous — the poles were chosen, not
    fitted — but worth asserting once, because "stability is guaranteed" is the load-
    bearing claim of the whole approach."""
    s = np.atleast_2d(sos)
    radii = np.sqrt(np.maximum(s[:, 5] / np.maximum(s[:, 3], _EPS), 0.0))
    return {"max_radius": float(radii.max()) if radii.size else 0.0,
            "stable": bool(radii.size and radii.max() < 1.0),
            "n_sections": int(s.shape[0])}


def erb_weight(freqs: np.ndarray, f_lo: float = 20.0, f_hi: float = 20000.0,
               grid_aware: bool = False):
    """Fit weight per grid point, allocating fit effort per *critical band*.

    A weighted least-squares fit spends effort in proportion to how many grid points
    a region contributes, so the weight has to undo the grid's own density before it
    can mean anything perceptual. With `N(f) = ERB(f)/df` points per critical band,
    equal effort per critical band needs `N·w² = const`, i.e.

        w(f) = sqrt(df(f) / ERB(f))

    which is what `grid_aware=True` computes, from the local spacing of whatever grid
    it is handed.

    `grid_aware=False` — still the default — is the closed form `1/sqrt(ERB)`. That is
    the same expression with `df` constant, so it is exactly right on a LINEAR grid and
    wrong on the log grid the parallel path actually uses (`design_channel_parallel`
    builds `geomspace(15, 20000, 3000)`). On a log grid `df ∝ f`, so the closed form
    under-weights by `sqrt(f)` and the delivered allocation per critical band goes as
    `1/f`: a ~30 dB tilt toward the bass across the audio band, arrived at by accident
    rather than chosen.

    Kept as the default anyway, because it was measured and the accident is benign —
    see `docs/from-drc.md`. Room correction's errors ARE in the bass, and the
    grid-aware version trades bass accuracy for treble accuracy that the target does
    not need. Exposed rather than silently fixed so the tilt is now a decision.

    Rolled off outside the correction band, where the target has been tapered to unity
    anyway.
    """
    f = np.asarray(freqs, dtype=float)
    w = np.zeros_like(f)
    m = f > 0
    if grid_aware and f.size > 2:
        df = np.gradient(f)
        w[m] = np.sqrt(np.maximum(df[m], _EPS) / erb_hz(f[m]))
    else:
        w[m] = 1.0 / np.sqrt(erb_hz(f[m]))
    band = (f >= f_lo) & (f <= f_hi)
    w = np.where(band, w, w * 0.05)
    return w / max(np.mean(w[band]) if band.any() else 1.0, _EPS)


@dataclass
class ParallelDesign:
    sos: np.ndarray
    fir: np.ndarray
    poles: np.ndarray
    fs: int
    freqs: np.ndarray = field(default=None)
    target_db: np.ndarray = field(default=None)
    achieved_db: np.ndarray = field(default=None)
    fit_rms_db: float = 0.0
    info: dict = field(default_factory=dict)

    @property
    def mac_per_sample(self) -> int:
        """4 multiplies per section (b0, b1, a1, a2) plus the FIR tail."""
        return int(4 * np.atleast_2d(self.sos).shape[0] + np.atleast_1d(self.fir).size)


def design_parallel(target_db, freqs, fs: int, *, poles=None, responses=None,
                    desired=None, t60_hint: float = 0.45, f_schroeder: float = 250.0,
                    mode_freqs=None, thin_modal: float = 1.0, n_fir: int = 12,
                    n_irls: int = 4, ridge: float = 1e-10) -> ParallelDesign:
    """Design a fixed-pole parallel correction filter.

    Two modes. Given `target_db` only, it fits that magnitude with minimum phase — the
    single-target case. Given `responses` (per-position complex responses) and
    `desired`, it instead fits across positions directly (see fit_multiposition),
    which is the better-conditioned objective and the one that resists boosting nulls.
    """
    from .analyze import next_pow2  # noqa: F401  (kept for parity with the FIR path)
    freqs = np.asarray(freqs, dtype=float)
    if poles is None:
        poles = place_poles(fs, t60_hint=t60_hint, f_schroeder=f_schroeder,
                            mode_freqs=mode_freqs, thin_modal=thin_modal)
    Phi = design_matrix(poles, freqs, fs, n_fir=n_fir)
    w = erb_weight(freqs)
    if responses is not None and desired is not None:
        coef = fit_multiposition(Phi, responses, np.asarray(desired, complex), w,
                                 n_irls=n_irls, ridge=ridge)
        tgt = np.asarray(desired, complex)
    else:
        mag = 10.0 ** (np.asarray(target_db, float) / 20.0)
        tgt = _min_phase_spectrum(mag, freqs=freqs, fs=fs)
        coef = fit_weights(Phi, tgt, w, n_irls=n_irls, ridge=ridge)
    sos, fir = to_sos(poles, coef, n_fir=n_fir)
    ach = response(sos, fir, freqs, fs)
    band = (freqs >= 25) & (freqs <= 16000)
    err = 20.0 * np.log10(np.abs(ach)[band] + _EPS) - 20.0 * np.log10(np.abs(tgt)[band] + _EPS)
    return ParallelDesign(
        sos=sos, fir=fir, poles=np.asarray(poles), fs=int(fs), freqs=freqs,
        target_db=20.0 * np.log10(np.abs(tgt) + _EPS),
        achieved_db=20.0 * np.log10(np.abs(ach) + _EPS),
        fit_rms_db=float(np.sqrt(np.mean(err ** 2))),
        info={**stability(sos), "n_poles": int(np.atleast_1d(poles).size),
              "multiposition": responses is not None and desired is not None})


def _min_phase_spectrum(mag: np.ndarray, freqs: np.ndarray | None = None,
                        fs: float | None = None, nfft: int = 1 << 16) -> np.ndarray:
    """Minimum-phase spectrum for a magnitude, by cepstral folding.

    Causality couples phase to magnitude: for each magnitude there is exactly one
    minimum-phase spectrum, whose phase is the Hilbert transform of its log magnitude,
    and every other phase for the same magnitude has strictly more delay. That is what
    makes a zero-latency correction possible at all.

    When `freqs` and `fs` are given, the log-magnitude is interpolated onto a uniform
    linear rfft grid [0, fs/2] before cepstral folding, and the resulting continuous
    minimum-phase angle is interpolated back onto `freqs`. Running the FFT cepstrum
    directly on a logarithmic grid computes the Hilbert transform with respect to
    log(f) rather than ω, which yields a non-causal phase target that a causal
    fixed-pole bank cannot represent without distortion.
    """
    m = np.maximum(np.asarray(mag, dtype=float), 1e-8)
    if freqs is not None and fs is not None and m.size > 2:
        f = np.asarray(freqs, dtype=float)
        ff = np.fft.rfftfreq(int(nfft), 1.0 / float(fs))
        log_lin = np.interp(ff, f, np.log(m))
        log_sym = np.concatenate([log_lin, log_lin[-2:0:-1]])
        c = np.real(np.fft.ifft(log_sym))
        half = c.size // 2
        cf = np.zeros_like(c)
        cf[0] = c[0]
        cf[1:half] = 2.0 * c[1:half]
        if half < c.size:
            cf[half] = c[half]
        phi_lin = np.imag(np.fft.fft(cf))[: ff.size]
        phi = np.interp(f, ff, phi_lin)
        return m * np.exp(1j * phi)
    logm = np.concatenate([np.log(m), np.log(m[-2:0:-1])]) if m.size > 2 else np.log(m)
    c = np.real(np.fft.ifft(logm))
    half = c.size // 2
    cf = np.zeros_like(c)
    cf[0] = c[0]
    cf[1:half] = 2.0 * c[1:half]
    if half < c.size:
        cf[half] = c[half]
    return np.exp(np.fft.fft(cf))[: m.size]


# ---- constrained design -----------------------------------------------------
# The comparison against the FIR path was instructive: unconstrained, the parallel fit
# tracked the target far better AND reached 12.6 dB of boost where the FIR is capped at
# 6 - i.e. it "won" by doing what we deliberately forbid. Under a matched ceiling,
# enforced by scaling the whole target back, it then lost. Neither result is about the
# filter class: the FIR path's advantage IS its constraint machinery, and none of it had
# been ported. That is what follows.

def boost_ceiling(freqs: np.ndarray, max_boost_db: float = 6.0,
                  protect_f: float = 35.0, rolloff_oct: float = 1.0) -> np.ndarray:
    """Per-frequency boost ceiling, in dB: the full allowance in band, tapering to zero
    an octave below `protect_f`. Cone excursion for a given SPL grows as 1/f², so equal
    dB of boost is not equal risk and the deep bass must be protected explicitly."""
    f = np.maximum(np.asarray(freqs, dtype=float), _EPS)
    frac = np.clip(1.0 + np.log2(f / max(protect_f, _EPS)) / max(rolloff_oct, 1e-6), 0.0, 1.0)
    return max_boost_db * frac


def _roex_boost_cap(freqs: np.ndarray, delta_db: np.ndarray,
                    asym: float = 0.7, n_grid: int = 512) -> np.ndarray:
    """Asymmetric auditory-filter (Patterson/Moore-Glasberg roex(p)) boost cap.

    Normalised roex(p) smoothing of the positive boost demand `max(delta_db, 0)`
    with shallower lower skirt (`asym < 1`, upward spread of masking). Normalising
    by the kernel sum avoids target-tilt bias while rejecting narrow and
    upward-masked dips.
    """
    from .psychoacoustics import roex_p
    f = np.asarray(freqs, dtype=float)
    lo = max(float(f[f > 0].min()) if np.any(f > 0) else 15.0, 10.0)
    hi = float(f.max())
    g = np.geomspace(lo, hi, int(n_grid))
    d_g = np.maximum(np.interp(g, f, np.asarray(delta_db, dtype=float)), 0.0)
    p = roex_p(g)
    out = np.empty_like(g)
    for i in range(g.size):
        dev = np.abs(g - g[i]) / g[i]
        pi = np.where(g < g[i], p[i] * asym, p[i])
        w = (1.0 + pi * dev) * np.exp(-pi * dev)
        out[i] = float(np.sum(w * d_g) / max(np.sum(w), _EPS))
    return np.interp(f, g, out)


def build_target_db(meas_db: np.ndarray, freqs: np.ndarray, target_fn, *,
                    max_boost_db: float = 6.0, max_cut_db: float = 18.0,
                    protect_f: float = 35.0, adapt_rolloff: bool = True,
                    perceptual: bool = True,
                    excursion_ceiling_db=None,
                    std_db=None, snr_db=None, coherence=None,
                    robust_var_k: float = 0.05,
                    roex: bool = True,
                    no_boost_mask=None,
                    raw_meas_db=None,
                    strength: float = 1.0,
                    f_lo: float = 20.0,
                    f_hi: float = 20000.0) -> np.ndarray:
    """Correction target in dB, with the same guards the FIR path applies.

    Guards:
    * **rolloff adaptation** — follows the speaker's natural LF/HF rolloff (detected on
      `raw_meas_db` when a CAP modal prefilter is active so a deliberate modal notch is
      never mistaken for speaker rolloff).
    * **unity-biased regularisation** — when `std_db`, `snr_db`, or cross-seat complex
      `coherence` is supplied, regularises toward unity (`G = (T·M + β)/(M² + β)`) so
      the filter backs off where seats disagree, phase is incoherent, or SNR is poor.
      Patent note (US8094826): variance/coherence only adds regularisation, never sets
      the boost ceiling.
    * **cut narrow, boost broad (asymmetric roex(p))** — cuts stay at full resolution
      while positive boost is capped by the asymmetric auditory excitation difference
      (or symmetric ERB when `roex=False`), refusing narrow and upward-masked dips.
    * **excursion-tapered C1 soft-knee ceiling** — see `boost_ceiling` and `soft_min_db`.
    """
    from .design import _adapt_target_to_rolloff, _log_taper, soft_min_db
    f = np.asarray(freqs, dtype=float)
    meas = np.asarray(meas_db, dtype=float)
    want = np.asarray(target_fn(f), dtype=float)
    if adapt_rolloff:
        roll_src = np.asarray(raw_meas_db, dtype=float) if raw_meas_db is not None else meas
        want, _lo, _hi = _adapt_target_to_rolloff(f, roll_src, want)

    if std_db is not None or snr_db is not None or coherence is not None:
        M = 10.0 ** (meas / 20.0)
        T = 10.0 ** (want / 20.0)
        beta0 = 1.0 / (4.0 * 10.0 ** (max_boost_db / 10.0))
        beta = np.full_like(f, beta0)
        if std_db is not None:
            beta = beta + robust_var_k * np.maximum(
                10.0 ** (np.asarray(std_db, float) / 10.0) - 1.0, 0.0)
        if coherence is not None:
            coh = np.clip(np.asarray(coherence, float), 0.0, 1.0)
            beta = beta + robust_var_k * ((1.0 - coh) / np.maximum(coh, 0.25)) ** 2
        prot = np.clip(boost_ceiling(f, 1.0, protect_f), 0.02, 1.0)
        beta = beta / prot
        if snr_db is not None:
            beta = np.maximum(
                beta, beta0 * 10.0 ** (np.clip(12.0 - np.asarray(snr_db, float), 0.0, 40.0) / 10.0))
        G = (T * M + beta) / (M ** 2 + beta)
        delta = 20.0 * np.log10(G + _EPS)
    else:
        delta = want - meas

    if perceptual:
        if roex and f.size >= 16:
            coarse = _roex_boost_cap(f, delta)
        else:
            coarse = smooth_erb(f, delta, domain="db")
        # cuts at full resolution, boosts only as broad as auditory excitation
        delta = np.where(delta > 0, np.minimum(delta, np.maximum(coarse, 0.0)), delta)

    ceil = (np.asarray(excursion_ceiling_db, float) if excursion_ceiling_db is not None
            else boost_ceiling(f, max_boost_db, protect_f))
    # Soft knee against the ceiling rather than np.clip: a kink in the target becomes
    # ripple in the fitted response, which for a pole bank means sections spent on a
    # corner that carries no acoustic information. See design.soft_min_db.
    out = np.maximum(soft_min_db(delta, ceil), -max_cut_db)
    if no_boost_mask is not None:
        m_nb = np.asarray(no_boost_mask, dtype=bool)
        out = np.where(m_nb & (out > 0.0), 0.0, out)
    if f_lo > 20.0 or f_hi < 20000.0 or float(strength) != 1.0:
        out = out * _log_taper(f, f_lo, f_hi) * float(strength)
    return out


def _tilt_matrix(freqs: np.ndarray, n_bands: int = 16,
                 f_lo: float = 40.0, f_hi: float = 12000.0) -> np.ndarray:
    """Coarse 1-octave log-Gaussian averaging matrix for macroscopic tonal balance.

    Broad spectral tilts (~0.6-0.8 dB over 1-2 octaves) are far more audible than
    narrow ripples (Bücklein 1981). Adding these ~16 band-averaged rows to the
    convex solve locks overall tonal balance while leaving local modal resolution
    untouched.
    """
    f = np.maximum(np.asarray(freqs, dtype=float), _EPS)
    lf = np.log2(f)
    centres = np.log2(np.geomspace(f_lo, min(f_hi, float(f.max()) * 0.9), n_bands))
    sigma = 1.0 / 2.355                           # 1-octave FWHM
    B = np.exp(-0.5 * ((centres[:, None] - lf[None, :]) / sigma) ** 2)
    B /= np.maximum(B.sum(axis=1, keepdims=True), _EPS)
    return B


def fit_weights_capped(Phi: np.ndarray, target: np.ndarray, weight=None, *,
                       ceiling_db=None, n_irls: int = 6, ridge: float = 1e-10,
                       barrier: float = 8.0, lf_effort: float = 0.0,
                       freqs=None, lf_corner_hz: float = 100.0,
                       peak_weight: float = 1.6,
                       tilt_weight: float = 0.35) -> np.ndarray:
    """Least-squares fit with a per-frequency ceiling on the REALISED gain.

    Scaling the whole target back until the realised peak fits is blunt: it gives up
    correction everywhere to fix an overshoot in one band. Instead, penalise the
    response only where it currently exceeds the ceiling, with a weight proportional to
    the overshoot, and re-solve. Each iteration stays an ordinary convex least-squares
    problem — the method's central property is preserved — and the constraint is
    enforced where it is actually violated.

    Psychoacoustic refinements (all strictly convex per IRLS step, zero latency):
    * `peak_weight > 1.0`: asymmetric error weighting (Bücklein 1981) — residual
      peaks (`|H| > |target|`) are penalised harder than dips.
    * `tilt_weight > 0.0`: multi-scale 1-octave broadband-tilt anchor so local
      modal fits do not drift macroscopic tonal balance.
    * `lf_effort > 0.0`: convex 1/f² penalty on excess LF boost (`|H| > 1` below
      `lf_corner_hz`) to reduce cone excursion effort.
    """
    w = np.ones(target.size) if weight is None else np.asarray(weight, float).copy()
    w = w / max(np.mean(w), _EPS)
    cap = None if ceiling_db is None else 10.0 ** (np.asarray(ceiling_db, float) / 20.0)
    f_arr = None if freqs is None else np.asarray(freqs, dtype=float)
    B_tilt = (_tilt_matrix(f_arr) if (tilt_weight > 0.0 and f_arr is not None
                                      and f_arr.size >= 64) else None)
    if B_tilt is not None:
        tw = float(tilt_weight) * np.sqrt(target.size / B_tilt.shape[0])
        Bt_Phi = (B_tilt @ Phi) * tw
        Bt_tgt = (B_tilt @ target) * tw
    else:
        Bt_Phi = Bt_tgt = None
    pw_scale = float(np.sqrt(max(peak_weight, 1.0)))
    coef = None
    for it in range(max(1, n_irls)):
        H = None if coef is None else (Phi @ coef)
        ref = np.abs(target) if H is None else np.abs(H)
        wt = w / np.maximum(ref, 1e-3)
        if H is not None and pw_scale > 1.0:
            # Penalise residual peaks harder than residual dips (Bücklein 1981).
            wt = np.where(np.abs(H) > np.abs(target), wt * pw_scale, wt)
        wt = wt / max(np.mean(wt), _EPS)
        Pw = Phi * wt[:, None]
        A = [Pw.real, Pw.imag]
        b = [(target * wt).real, (target * wt).imag]
        if Bt_Phi is not None:
            A += [Bt_Phi.real, Bt_Phi.imag]
            b += [Bt_tgt.real, Bt_tgt.imag]
        if cap is not None and H is not None:
            over = np.abs(H) / np.maximum(cap, _EPS)
            hot = over > 1.0
            if hot.any():
                g = (barrier * (1.6 ** it)) * np.maximum(over[hot] - 1.0, 0.08)
                tgt_hot = cap[hot] * np.exp(1j * np.angle(H[hot]))
                Ph = Phi[hot] * g[:, None]
                A += [Ph.real, Ph.imag]
                b += [(tgt_hot * g).real, (tgt_hot * g).imag]
        if lf_effort > 0.0 and f_arr is not None and H is not None:
            mag_h = np.abs(H)
            lf_hot = (f_arr < lf_corner_hz) & (mag_h > 1.0)
            if lf_hot.any():
                # Pull excess LF boost gently toward unity with current phase,
                # weighted by 1/f^2 (cone excursion cost).
                f_clamped = np.maximum(f_arr[lf_hot], 20.0)
                w_lf = float(lf_effort) * ((lf_corner_hz / f_clamped) ** 2) * (mag_h[lf_hot] - 1.0)
                tgt_lf = np.exp(1j * np.angle(H[lf_hot]))
                Pl = Phi[lf_hot] * w_lf[:, None]
                A += [Pl.real, Pl.imag]
                b += [(tgt_lf * w_lf).real, (tgt_lf * w_lf).imag]
        coef = _solve(np.vstack(A), np.concatenate(b), ridge)
    return coef


def _fit_to_cap(Phi, tgt, poles, freqs, fs, ceil0, n_fir, *, lf_effort: float = 0.0,
                peak_weight: float = 1.6, tilt_weight: float = 0.35):
    """Fit under a realised-gain ceiling, then verify and re-aim until it actually fits.

    Returns (sos, fir, achieved_response).
    """
    aim = np.asarray(ceil0, float).copy()
    sos = fir = ach = None
    for _ in range(4):
        coef = fit_weights_capped(Phi, tgt, erb_weight(freqs), ceiling_db=aim,
                                  lf_effort=lf_effort, freqs=freqs,
                                  peak_weight=peak_weight, tilt_weight=tilt_weight)
        sos, fir = to_sos(poles, coef, n_fir=n_fir)
        ach = response(sos, fir, freqs, fs)
        over = 20.0 * np.log10(np.abs(ach) + _EPS) - ceil0
        if float(over.max()) <= _CAP_TOL_DB:
            break
        aim = aim - np.maximum(over, 0.0) - 0.02      # re-aim only where it overshot
    return sos, fir, ach


def design_correction(meas_db: np.ndarray, freqs: np.ndarray, fs: int, target_fn, *,
                      poles=None, mode_freqs=None, t60_hint: float = 0.45,
                      thin_modal: float = 2.5, max_boost_db: float = 6.0,
                      max_cut_db: float = 18.0, protect_f: float = 35.0,
                      n_fir: int = 12, f_schroeder: float = 250.0,
                      excursion_ceiling_db=None,
                      std_db=None, snr_db=None, coherence=None,
                      roex: bool = True, no_boost_mask=None, raw_meas_db=None,
                      lf_effort: float = 0.0, strength: float = 1.0,
                      f_lo: float = 20.0, f_hi: float = 20000.0) -> ParallelDesign:
    """Full parallel-filter correction: guarded target, gain-capped convex fit.

    This is the variant meant for comparison against the FIR path, because it faces the
    same constraints. `meas_db` is the measured (power-averaged, smoothed) response in
    dB relative to the midrange, on `freqs`.
    """
    freqs = np.asarray(freqs, dtype=float)
    if excursion_ceiling_db is not None:
        perceptual_here = False        # physics supersedes the auditory proxy
    else:
        perceptual_here = True
    tgt_db = build_target_db(meas_db, freqs, target_fn, max_boost_db=max_boost_db,
                             perceptual=perceptual_here,
                             excursion_ceiling_db=excursion_ceiling_db,
                             max_cut_db=max_cut_db, protect_f=protect_f,
                             std_db=std_db, snr_db=snr_db, coherence=coherence,
                             roex=roex, no_boost_mask=no_boost_mask,
                             raw_meas_db=raw_meas_db, strength=strength,
                             f_lo=f_lo, f_hi=f_hi)
    if poles is None:
        poles = place_poles(fs, t60_hint=t60_hint, f_schroeder=f_schroeder,
                            mode_freqs=mode_freqs, thin_modal=thin_modal)
    Phi = design_matrix(poles, freqs, fs, n_fir=n_fir)
    tgt = _min_phase_spectrum(10.0 ** (tgt_db / 20.0), freqs=freqs, fs=fs)
    # A measured-driver ceiling supersedes the flat taper: it is the real constraint,
    # generous through the upper bass and strict below a dipole's knee.
    ceil = (np.asarray(excursion_ceiling_db, float) if excursion_ceiling_db is not None
            else boost_ceiling(freqs, max_boost_db, protect_f))
    sos, fir, ach = _fit_to_cap(Phi, tgt, poles, freqs, fs, ceil, n_fir,
                                lf_effort=lf_effort)
    band = (freqs >= 25) & (freqs <= 16000)
    err = (20.0 * np.log10(np.abs(ach)[band] + _EPS)
           - 20.0 * np.log10(np.abs(tgt)[band] + _EPS))
    return ParallelDesign(
        sos=sos, fir=fir, poles=np.asarray(poles), fs=int(fs), freqs=freqs,
        target_db=tgt_db, achieved_db=20.0 * np.log10(np.abs(ach) + _EPS),
        fit_rms_db=float(np.sqrt(np.mean(err ** 2))),
        info={**stability(sos), "n_poles": int(np.atleast_1d(poles).size),
              "peak_boost_db": float(20.0 * np.log10(np.abs(ach).max() + _EPS)),
              "guarded": True})




def _enforce_realised_ceiling(fir, fs: int, max_boost_db: float, protect_f: float,
                              taps: int, tol_db: float = 0.5):
    """Hold the REALISED filter to the boost ceiling, not just the target. (fir, overshoot_db).

    `build_target_db` clamps the target, but a least-squares fit over fixed poles is free to
    overshoot it -- worst exactly where the target was clamped hardest, because a clamped null is
    a corner the fit rounds off by going past it. Measured on a real 5.1 designed with
    `max_boost = 6`: the FIR realisation of the same design peaked at 5.7 and 7.2 dB, the parallel
    one at 12.0 on both rears, and the sub reached +10.7 dB at 20 kHz -- in its own stopband, which
    is the fit ringing outside the band it was fitted over.

    That is not a filter-quality question, it is a headroom one, and it is silent. `headroom_volumes`
    takes the WORST peak across channels, so one channel's overshoot attenuates the whole system:
    12 dB of boost became 26 dB baked out of every channel, and the result was reported as bass
    dynamics sounding muted. The module's own note already knew the shape of this -- "unconstrained,
    the parallel fit ... reached 12.6 dB of boost where the FIR is capped at 6, i.e. it 'won' by
    doing what we deliberately forbid" -- but the constraint it added was on the target.

    Applied as a flat attenuation of the excess rather than a re-fit: it is exact against the
    ceiling, it cannot introduce a new shape the fit never saw, and the level it costs is level the
    system was never going to be able to use. A re-fit would track the target better and is the
    better answer if this ever needs to be tighter.
    """
    import numpy as _np
    nf = 1 << 16
    H = 20.0 * _np.log10(_np.abs(_np.fft.rfft(_np.asarray(fir, dtype=float), nf)) + _EPS)
    f = _np.fft.rfftfreq(nf, 1.0 / fs)
    # Judged over the audible band only: below the protection corner the ceiling already tapers to
    # zero, and DC/Nyquist bins are not somewhere a loudspeaker is asked to do anything.
    band = (f >= 20.0) & (f <= 20000.0)
    ceil = boost_ceiling(f[band], max_boost_db, protect_f)
    over = float(_np.max(H[band] - ceil))
    if over <= tol_db:
        return fir, 0.0
    return _np.asarray(fir, dtype=float) * (10.0 ** (-over / 20.0)), round(over, 2)


def design_channel_parallel(irs: list, fs: int, *, target_fn, taps: int = 16384,
                            cal=None, max_boost_db: float = 6.0,
                            max_cut_db: float = 18.0, protect_f: float = 35.0,
                            mode_freqs=None, t60_hint: float = 0.45,
                            thin_modal: float = 2.5, weights=None,
                            phase_strength: float = 0.0,
                            reflections_ms=None, excess_f_hi: float = 500.0,
                            excursion_ceiling_db=None,
                            prefilter_sos=None, no_boost_mask=None,
                            strength: float = 1.0, f_lo: float = 20.0,
                            f_hi: float = 20000.0, lf_effort: float = 0.25,
                            roex: bool = True, adaptive_smooth: bool = True,
                            direct_preserve: bool = True,
                            precedence: bool = False):
    """Design a channel with the parallel bank, returned as a `Correction`.

    A drop-in for design_channel, so the parallel design flows through the existing
    export, profile and metric paths unchanged and can be A/B'd by ear.

    On realisation: the bank is converted to an impulse response and run through the
    same convolution engine. That keeps the *frequency response* the comparison
    measured — which is what a listener hears.

    The arithmetic saving was attempted natively and **abandoned on measurement.** A
    parallel sum can be expressed in CamillaDSP by fanning each input out to one channel
    per section and summing back, and that configuration is valid — but measured
    processing load on this machine was:

        16 channels  ( K=8 )   30%
        32 channels  ( K=16)  113%
        64 channels  ( K=32)  149%
        96 channels  ( K=48)  337%
        16384-tap FIR          57%

    So it exceeds real time above roughly K=10, where the resolution needs K≈95, and is
    ~6x *more* expensive than the convolution it was supposed to replace. Two reasons,
    both structural rather than fixable here:

    * the 390-vs-16384 MAC/sample comparison assumes *direct-form* FIR convolution, and
      nobody does that — partitioned FFT convolution is O(log N), so 16k taps costs tens
      of operations per sample, not 16384. The source material's own complexity section
      concedes this and falls back to latency as the remaining argument;
    * expressing a parallel sum needs one channel per section, and CamillaDSP's
      per-channel cost (buffers, two mixer passes over ~96 channels) swamps the 4 MAC of
      arithmetic the section actually performs.

    The saving is therefore real only where there is no FFT convolution and no
    per-channel overhead — a bare-metal DSP or microcontroller, which is a legitimate
    target but not this one. The sos array is still carried on the returned object so
    such a runtime can use it without redesigning anything.

    Note also that the latency comparison belongs against a linear- or mixed-phase FIR.
    Our own FIR path's latency comes from its excess-phase stage, not from convolution:
    a magnitude-only FIR is already zero-latency. This design is magnitude-only and
    minimum-phase, so it is zero-latency for the same reason, not a better one.

    Why this mode does no phase correction
    --------------------------------------
    Not because the basis cannot represent it. The bank's overall numerator is a sum
    over sections, of degree up to 2K-1, and its roots may lie anywhere — including
    outside the unit circle — so a parallel bank can realise a non-minimum-phase
    response perfectly well. The restriction is causality, and it applies to any filter
    class:

    A room's excess phase comes from zeros outside the unit circle. Inverting those
    exactly would require poles outside the unit circle: unstable. The stable
    approximation is the time-reversed response, truncated — and a time-reversed
    response *pre-rings*. Pre-ringing is energy arriving before the impulse, i.e.
    negative time, which a causal zero-latency filter cannot produce. So excess-phase
    correction has to be paid for in latency, and the price is the length of the
    pre-ring you allow.

    That is exactly what our FIR path's 85 ms is: a pre-ring budget. It is not overhead,
    it is the thing being bought. This mode declines the purchase, and gets zero latency
    in exchange.

    It is therefore a *choice*, and a reversible one. Giving the target a group-delay
    budget tau(omega) — spending delay only where it is inaudible, which below 100 Hz is
    tens of milliseconds (Blauert & Laws 1978) — would let this same basis fit a
    phase-correcting target, with frequency-dependent latency and no crossover. That is
    the natural next step for this path and needs no new mathematics.
    """
    from .design import (Correction, _analyze_positions, _mask_on, _noise_floor_db,
                         _robust_excess_spectrum)
    from .analyze import smooth_from_t60, smooth_variable_octave

    nfft = 1 << 16
    raw_irs = list(irs)
    work_irs = raw_irs
    if prefilter_sos is not None and len(prefilter_sos):
        from scipy.signal import sosfilt
        _sos = np.asarray(prefilter_sos, dtype=float)
        work_irs = [sosfilt(_sos, np.asarray(ir, dtype=float)) for ir in raw_irs]

    fr, db, mags_db = _analyze_positions(work_irs, fs, nfft, weights=weights)
    if precedence:
        # Opt-in Haas/precedence-weighted magnitude above Schroeder (experimental).
        from .directfield import precedence_window_mag
        pmags = [precedence_window_mag(ir, fs, nfft, f_schroeder=250.0) for ir in work_irs]
        w_p = (np.ones(len(pmags)) if weights is None
               else np.asarray(weights, dtype=float))
        w_p = w_p / max(float(w_p.sum()), _EPS)
        db = 10.0 * np.log10(np.sum([wi * pm ** 2 for wi, pm in zip(w_p, pmags)], axis=0) + _EPS)
        mags_db = [20.0 * np.log10(pm + _EPS) for pm in pmags]
    if cal is not None:
        corr_c = cal.response_db(fr)
        db = db - corr_c
        mags_db = [m_i - corr_c for m_i in mags_db]
    m = fr > 0
    if adaptive_smooth:
        sm = smooth_from_t60(fr[m], db[m], t60_s=t60_hint, f_schroeder=250.0,
                             domain="power")
    else:
        sm = smooth_variable_octave(fr[m], db[m], frac_lo=12.0, frac_hi=3.0,
                                    f_hi=2000.0, domain="db")

    # Across-seat variance and complex cross-seat coherence (for unity-biased backoff)
    if len(work_irs) > 1:
        sm_pos = [smooth_variable_octave(fr[m], m_i[m], frac_lo=12.0, frac_hi=3.0,
                                         f_hi=2000.0, domain="power")
                  for m_i in mags_db]
        std_m = smooth_variable_octave(fr[m], np.std(np.asarray(sm_pos), axis=0),
                                       frac_lo=3, frac_hi=3, domain="db")
        std = np.zeros_like(fr)
        std[m] = std_m
        A_exc = _robust_excess_spectrum(work_irs, nfft)
        coh_full = np.clip(np.abs(A_exc), 0.0, 1.0)
    else:
        std = np.zeros_like(fr)
        coh_full = None

    # SNR estimate (cal applied to both sides, matching design.py)
    noise_db = _noise_floor_db(work_irs, nfft)
    if cal is not None:
        noise_db = noise_db - cal.response_db(fr)
    noise_db = smooth_variable_octave(fr, noise_db, frac_lo=3, frac_hi=1, domain="power")
    snr_m = sm - noise_db[m]

    grid = np.geomspace(15.0, min(20000.0, 0.47 * fs), 3000)
    meas = np.interp(grid, fr[m], sm)
    mid = (grid >= 200) & (grid <= 2000)
    ref_mid = float(np.median(meas[mid]))
    meas = meas - ref_mid

    # Direct-sound preservation above ~1 kHz (Toole / Olive): keep the 1-octave
    # steady-state tonal balance anchored to the target, while taking fine/narrowband
    # deviations above 800-2000 Hz from the gated direct arrival (~6 ms) so the filter
    # corrects speaker resonances without inverting asymmetric room comb reflections.
    if direct_preserve and not precedence and len(work_irs):
        from .directfield import blend_weight, direct_magnitude
        w_dir = (np.ones(len(work_irs)) if weights is None
                 else np.asarray(weights, dtype=float))
        w_dir = w_dir / max(float(w_dir.sum()), _EPS)
        dpow = np.zeros(len(fr), dtype=float)
        for wi, ir_i in zip(w_dir, work_irs):
            dpow += wi * (direct_magnitude(ir_i, fs, nfft, direct_ms=6.0) ** 2)
        d_db = 10.0 * np.log10(dpow + _EPS)
        if cal is not None:
            d_db = d_db - cal.response_db(fr)
        d_sm = smooth_variable_octave(fr[m], d_db[m], frac_lo=6.0, frac_hi=3.0,
                                      f_hi=2000.0, domain="power")
        d_1oct = smooth_variable_octave(fr[m], d_db[m], frac_lo=1.0, frac_hi=1.0,
                                        f_hi=2000.0, domain="power")
        s_1oct = smooth_variable_octave(fr[m], db[m], frac_lo=1.0, frac_hi=1.0,
                                        f_hi=2000.0, domain="power")
        dir_eff_m = s_1oct + (d_sm - d_1oct)
        dir_eff = np.interp(grid, fr[m], dir_eff_m) - ref_mid
        wb = blend_weight(grid, lo=800.0, hi=2000.0)
        meas = meas * (1.0 - wb) + dir_eff * wb

    # Raw response for rolloff detection when a CAP prefilter is active
    raw_meas_grid = None
    if prefilter_sos is not None and len(prefilter_sos):
        _, raw_db, _ = _analyze_positions(raw_irs, fs, nfft, weights=weights)
        if cal is not None:
            raw_db = raw_db - cal.response_db(fr)
        raw_sm = smooth_from_t60(fr[m], raw_db[m], t60_s=t60_hint, f_schroeder=250.0,
                                 domain="power") if adaptive_smooth else \
            smooth_variable_octave(fr[m], raw_db[m], frac_lo=12.0, frac_hi=3.0,
                                   f_hi=2000.0, domain="db")
        raw_meas_grid = np.interp(grid, fr[m], raw_sm)
        raw_meas_grid = raw_meas_grid - float(np.median(raw_meas_grid[mid]))

    std_grid = np.interp(grid, fr[m], std[m]) if len(work_irs) > 1 else None
    coh_grid = np.interp(grid, fr[m], coh_full[m]) if coh_full is not None else None
    snr_grid = np.interp(grid, fr[m], snr_m)
    nb_grid = None
    if no_boost_mask is not None:
        m_nb = _mask_on(no_boost_mask, fr, fs)
        nb_grid = np.interp(grid, fr, m_nb.astype(float)) > 0.5

    common_kw = dict(
        mode_freqs=mode_freqs, t60_hint=t60_hint, thin_modal=thin_modal,
        max_boost_db=max_boost_db, max_cut_db=max_cut_db, protect_f=protect_f,
        std_db=std_grid, snr_db=snr_grid, coherence=coh_grid,
        roex=roex, no_boost_mask=nb_grid, raw_meas_db=raw_meas_grid,
        lf_effort=lf_effort, strength=strength, f_lo=f_lo, f_hi=f_hi,
    )

    if phase_strength > 0.0:
        exc = (np.interp(grid, np.asarray(excursion_ceiling_db[0], float),
                         np.asarray(excursion_ceiling_db[1], float))
               if excursion_ceiling_db is not None else None)
        d = design_correction_phase(meas, grid, fs, target_fn, work_irs,
                                    excursion_ceiling_db=exc,
                                    reflections_ms=reflections_ms,
                                    phase_strength=phase_strength,
                                    excess_f_hi=excess_f_hi, **common_kw)
    else:
        exc = (np.interp(grid, np.asarray(excursion_ceiling_db[0], float),
                         np.asarray(excursion_ceiling_db[1], float))
               if excursion_ceiling_db is not None else None)
        d = design_correction(meas, grid, fs, target_fn,
                              excursion_ceiling_db=exc, **common_kw)
    fir = to_fir(d.sos, d.fir, fs, taps=taps)
    fir, over_db = _enforce_realised_ceiling(fir, fs, max_boost_db, protect_f, taps)

    Hc = np.fft.rfft(fir, nfft)
    ff = np.fft.rfftfreq(nfft, 1.0 / fs)
    if prefilter_sos is not None and len(prefilter_sos):
        from scipy.signal import sosfreqz
        _, Hs = sosfreqz(np.asarray(prefilter_sos, dtype=float), worN=ff, fs=fs)
        Hc = Hc * Hs
        meas_full = np.interp(fr, grid, raw_meas_grid)
        level_db = float(np.median(raw_db[m][(fr[m] >= 200) & (fr[m] <= 2000)]))
    else:
        meas_full = np.interp(fr, grid, meas)      # DC clamps to the lowest design bin
        level_db = float(np.median(db[m][(fr[m] >= 200) & (fr[m] <= 2000)]))
    H = np.abs(Hc) + _EPS
    pred = meas_full + 20.0 * np.log10(np.interp(fr, ff, H))
    pred = pred - np.median(pred[(fr >= 200) & (fr <= 2000)])
    # A phase-corrected design deliberately spends delay; a magnitude-only one does not.
    lat = 0
    if d.info.get("phase_corrected"):
        lat = int(round(d.info.get("budget_lf_ms", 0.0) * 1e-3 * fs))
    c = Correction(
        fir=np.asarray(fir, dtype=np.float64), fs=int(fs), taps=len(fir),
        budget_taps=int(taps), latency_samples=lat,
        predicted_db=pred, measured_db=meas_full, freqs=fr,
        weight=1.0 / (1.0 + (std / 4.0) ** 2), std_db=std,
        level_db=level_db,
    )
    # carry the native realisation for a future biquad runtime
    c.parallel = d          # type: ignore[attr-defined]
    return c


# ---- phase correction with a measured latency budget ------------------------
# The obstacle to inverting a room's excess phase is not knowing where its zeros are -
# we measure that - but that a zero outside the unit circle inverts to a pole outside
# it, which diverges however precisely it is known. The way through is standard: factor
# such a zero into an all-pass times a mirrored zero inside; the all-pass inverse is
# anti-causal, so truncating and shifting it gives a stable causal approximation. The
# shift IS the latency, and its length is set by how far the reflection arrives after
# the direct sound. Measured reflection times therefore size the budget rather than
# leaving it to be guessed.

def group_delay_budget(freqs: np.ndarray, *, lf_ms: float = 20.0, hf_ms: float = 0.4,
                       corner_hz: float = 250.0, reflections_ms=None,
                       headroom: float = 0.5) -> np.ndarray:
    """Latency we are willing to spend at each frequency, in ms.

    Group-delay change is audible above a frequency-dependent threshold: roughly a
    fraction of a millisecond at high frequency, rising to tens of milliseconds in the
    bass, where loudspeakers and rooms already impose large group delay that listeners
    accept (Blauert & Laws 1978; tightened at mid/high frequency by Liski, Mäkivirta &
    Välimäki, IEEE/ACM TASLP 29, 2021, to about ±0.6 ms). So delay is spent where it is
    free and withheld where it is not — frequency-dependent latency, with no crossover
    and no structural delay.

    reflections_ms: measured early-reflection arrival times. The budget is capped at
    `headroom` × the longest of them, because that is the length of anti-causal tail an
    inverse actually needs: allowing more delay than the reflections require buys
    nothing and risks audible pre-ring.
    """
    f = np.maximum(np.asarray(freqs, dtype=float), _EPS)
    # smooth transition on a log axis from the bass allowance to the treble one
    t = np.clip(np.log2(f / corner_hz) / 3.0, 0.0, 1.0)
    tau = lf_ms * (1.0 - t) + hf_ms * t
    if reflections_ms is not None and len(np.atleast_1d(reflections_ms)):
        cap = headroom * float(np.max(np.atleast_1d(reflections_ms)))
        tau = np.minimum(tau, max(cap, hf_ms))
    return tau


def phase_from_budget(freqs: np.ndarray, tau_ms: np.ndarray) -> np.ndarray:
    """Phase of an allpass whose group delay follows `tau_ms`: phi = -integral(tau dw).

    Cumulative trapezoid on the grid, so the realised group delay is the budget by
    construction rather than by iteration.
    """
    f = np.asarray(freqs, dtype=float)
    w = 2.0 * np.pi * f
    tau = np.asarray(tau_ms, dtype=float) * 1e-3
    phi = np.zeros_like(f)
    if f.size > 1:
        phi[1:] = np.cumsum(0.5 * (tau[1:] + tau[:-1]) * np.diff(w))
    return -phi


def measured_excess_phase(irs: list, fs: int, freqs: np.ndarray, nfft: int = 1 << 16):
    """(excess phase in radians, coherence 0..1) of the room, on the design grid.

    Reuses the per-channel machinery: positions are aligned to the direct sound to
    sub-sample precision and their all-pass spectra averaged, so the magnitude of the
    average is a vector-strength coherence — high where the excess phase is the same at
    every seat (the loudspeaker's own, and the earliest reflections) and low where it is
    position-specific interference we must not chase.
    """
    from .design import _robust_excess_spectrum
    A = _robust_excess_spectrum(list(irs), nfft)
    ff = np.fft.rfftfreq(nfft, 1.0 / fs)
    ph = np.unwrap(np.angle(A))
    coh = np.abs(A)
    f = np.asarray(freqs, dtype=float)
    return np.interp(f, ff, ph), np.clip(np.interp(f, ff, coh), 0.0, 1.0)


def design_correction_phase(meas_db: np.ndarray, freqs: np.ndarray, fs: int, target_fn,
                            irs: list, *, poles=None, mode_freqs=None,
                            t60_hint: float = 0.45, thin_modal: float = 2.5,
                            max_boost_db: float = 6.0, max_cut_db: float = 18.0,
                            protect_f: float = 35.0, n_fir: int = 12,
                            f_schroeder: float = 250.0, reflections_ms=None,
                            phase_strength: float = 0.4,
                            excursion_ceiling_db=None,
                            excess_f_hi: float = 500.0,
                            std_db=None, snr_db=None, coherence=None,
                            roex: bool = True, no_boost_mask=None, raw_meas_db=None,
                            lf_effort: float = 0.0, strength: float = 1.0,
                            f_lo: float = 20.0, f_hi: float = 20000.0) -> ParallelDesign:
    """Parallel design that corrects magnitude AND bounded excess phase.

    The target is the same guarded magnitude as design_correction, given a phase equal
    to the *negative* of the room's measured excess phase — weighted by across-position
    coherence, band-limited, and scaled by `phase_strength` — plus the bulk delay of a
    group-delay budget, which is what makes that phase causally realisable.

    Nothing about the fit changes: it is the same convex least-squares solve on the same
    fixed-pole basis. Only the target's phase is different, which is the point — the
    basis was never the obstacle.

    Measured on a real capture (Taneli, 40-500 Hz, coherence-weighted excess group-delay
    spread; the room itself is 26.2 ms, and the deliberate budget delay is excluded):

        phase_strength   0.0   0.2   0.3   0.4   0.5   0.6   0.8
        excess GD spread 103%   93%   87%   82%   76%   72%  137%
        magnitude fit    0.35  0.42  0.54  0.70  1.10  1.49  0.78 dB

    So it works, and it is a genuine trade rather than a free win: phase correction is
    bought with magnitude accuracy, monotonically, up to about 0.6 — and then falls off
    a cliff, because the basis can no longer realise the requested phase within the
    latency budget and the fit degrades into error. `phase_strength` therefore has to be
    bounded; the 0.4 default keeps a clear phase improvement (82% of the room's spread)
    while the magnitude fit is still 0.70 dB. Do not raise it past ~0.6 without
    re-measuring both numbers.
    """
    freqs = np.asarray(freqs, dtype=float)
    if excursion_ceiling_db is not None:
        perceptual_here = False        # physics supersedes the auditory proxy
    else:
        perceptual_here = True
    tgt_db = build_target_db(meas_db, freqs, target_fn, max_boost_db=max_boost_db,
                             perceptual=perceptual_here,
                             excursion_ceiling_db=excursion_ceiling_db,
                             max_cut_db=max_cut_db, protect_f=protect_f,
                             std_db=std_db, snr_db=snr_db, coherence=coherence,
                             roex=roex, no_boost_mask=no_boost_mask,
                             raw_meas_db=raw_meas_db, strength=strength,
                             f_lo=f_lo, f_hi=f_hi)
    if poles is None:
        poles = place_poles(fs, t60_hint=t60_hint, f_schroeder=f_schroeder,
                            mode_freqs=mode_freqs, thin_modal=thin_modal)
    Phi = design_matrix(poles, freqs, fs, n_fir=n_fir)

    # minimum-phase magnitude, then bend the phase
    base = _min_phase_spectrum(10.0 ** (tgt_db / 20.0), freqs=freqs, fs=fs)
    ph, coh = measured_excess_phase(irs, fs, freqs)
    # correct only where positions agree, only in band, and only as hard as asked
    band = 1.0 / (1.0 + (freqs / max(excess_f_hi, 1.0)) ** 4)
    corr_ph = -ph * coh * band * float(np.clip(phase_strength, 0.0, 1.0))
    tau = group_delay_budget(freqs, reflections_ms=reflections_ms)
    tgt = base * np.exp(1j * (corr_ph + phase_from_budget(freqs, tau)))

    ceil = (np.asarray(excursion_ceiling_db, float) if excursion_ceiling_db is not None
            else boost_ceiling(freqs, max_boost_db, protect_f))
    sos, fir, ach = _fit_to_cap(Phi, tgt, poles, freqs, fs, ceil, n_fir,
                                lf_effort=lf_effort)
    b = (freqs >= 25) & (freqs <= 16000)
    err = (20.0 * np.log10(np.abs(ach)[b] + _EPS) - 20.0 * np.log10(np.abs(tgt)[b] + _EPS))
    return ParallelDesign(
        sos=sos, fir=fir, poles=np.asarray(poles), fs=int(fs), freqs=freqs,
        target_db=tgt_db, achieved_db=20.0 * np.log10(np.abs(ach) + _EPS),
        fit_rms_db=float(np.sqrt(np.mean(err ** 2))),
        info={**stability(sos), "n_poles": int(np.atleast_1d(poles).size),
              "peak_boost_db": float(20.0 * np.log10(np.abs(ach).max() + _EPS)),
              "guarded": True, "phase_corrected": True,
              "budget_lf_ms": float(tau[0]), "budget_hf_ms": float(tau[-1]),
              "mean_coherence": float(np.mean(coh[(freqs >= 40) & (freqs <= excess_f_hi)]))})
