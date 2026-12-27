"""Direct-sound correction: separate the first arrival from the reflected field.

Every other realisation in this project inverts the *steady-state* response — direct
sound and reflected energy summed into one magnitude, driven toward one target. That is
the standard approach and it contains a hidden assumption: that the sum is the thing the
ear judges timbre by. It isn't.

The listener localises on, and judges tonal balance from, the **first arrival**. The
reflected energy that follows contributes loudness and spaciousness, and its spectrum
should be allowed to follow from the loudspeaker's directivity rather than being forced
flat. Correcting their sum to a single target therefore lands both of them wrong: the
direct sound acquires whatever error the room's reflected spectrum had, inverted.
(Toole, *Sound Reproduction*, 3rd ed., ch. 4 and 12; Olive et al., *JAES* 1994 on the
audibility of reflections; Devantier, AES 113 on in-room spatial averaging.)

Why this is not what our frequency-dependent windowing already does
-------------------------------------------------------------------
`design._windowed_mag` uses a ~50 ms window above 400 Hz. That rejects the noisy decay
tail, but 50 ms includes *every early reflection* — a 50 ms window at a 3 m listening
distance contains reflections from surfaces up to about 8 m of extra path. It is a
noise-rejection window, not a direct/reflected separation. The window here is ~3.5 ms,
which at typical distances contains the direct sound and nothing else.

The frequency split is forced by physics, not chosen
----------------------------------------------------
A 3.5 ms window has a frequency resolution of roughly 1/3.5 ms ≈ 290 Hz, so a windowed
magnitude is meaningless below a few hundred Hz. And that limit is not an inconvenience —
it coincides with the reason the separation is *conceptually* impossible down there. Below
the Schroeder frequency the field is modal: the "reflected" energy is a set of resonances
whose decay is hundreds of milliseconds, so no window shorter than the decay can isolate
the direct sound, and the steady-state response is the physically meaningful one anyway.

So the design is:

* **below the transition** — correct the total (steady-state) response, exactly as the
  existing realisations do. Nothing changes; that region is where they are right.
* **above the transition** — correct the *direct sound* toward the target, and leave the
  reflected field's own spectrum alone.
* **across the transition** — crossfade in the log-frequency domain.

What this predicts, and why the usual metric will call it worse
--------------------------------------------------------------
Deliberately not flattening the steady-state response means `metrics.dev_target_db`,
which measures exactly that, must get WORSE. That is the design intent, not a regression,
and it is precisely the trap `metrics.py` was written to prevent: an algorithm judged on
the metric it happens to optimise. So `metrics.direct_dev_target_db` scores the direct
sound as well, and both numbers have to be read together. If this realisation does not
improve the direct-sound number it has no argument at all.
"""
from __future__ import annotations

import numpy as np

from .analyze import _EPS, next_pow2, smooth_variable_octave

#: Direct-sound window, milliseconds after the impulse peak. 3.5 ms is a compromise:
#: long enough for ~290 Hz resolution, short enough to exclude a floor or ceiling bounce
#: at normal listening distances (a 1 m extra path is 2.9 ms).
DIRECT_MS = 3.5

#: Crossfade band. The lower edge is set by the window's own resolution limit; the upper
#: by where the field is reliably statistical. Between them the two magnitudes are blended.
BLEND_LO_HZ = 300.0
BLEND_HI_HZ = 800.0


def direct_magnitude(ir: np.ndarray, fs: int, nfft: int, *,
                     direct_ms: float = DIRECT_MS,
                     fade_frac: float = 0.35) -> np.ndarray:
    """Linear magnitude of the first arrival alone.

    The window starts a little *before* the peak, because a minimum-phase-ish driver has
    real energy in the leading edge and clipping it would fabricate a high-frequency
    rolloff. The tail is half-cosine faded rather than truncated, since a hard edge
    convolves the spectrum with a sinc and puts ripple across the whole band.
    """
    ir = np.asarray(ir, dtype=float)
    pk = int(np.argmax(np.abs(ir)))
    n = max(8, int(round(direct_ms * 1e-3 * fs)))
    pre = min(pk, max(2, n // 8))
    seg = np.zeros(nfft)
    take = min(n, len(ir) - (pk - pre))
    seg[:take] = ir[pk - pre: pk - pre + take]
    fade = min(take, max(2, int(round(take * fade_frac))))
    if fade >= 2:
        seg[take - fade:take] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(fade) / fade))
    return np.abs(np.fft.rfft(seg, nfft))


def blend_weight(freqs: np.ndarray, lo: float = BLEND_LO_HZ,
                 hi: float = BLEND_HI_HZ) -> np.ndarray:
    """0 where the steady-state response should be corrected, 1 where the direct sound
    should be, raised-cosine between. Both limits are physical: see the module docstring."""
    f = np.asarray(freqs, dtype=float)
    x = np.clip((np.log2(np.maximum(f, _EPS)) - np.log2(lo)) /
                (np.log2(hi) - np.log2(lo)), 0.0, 1.0)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def direct_and_total_db(irs: list, fs: int, nfft: int, *,
                        direct_ms: float = DIRECT_MS, weights=None):
    """(freqs, direct dB, total dB), both power-averaged across positions.

    Averaging the direct sound across seats is meaningful in a way that averaging the
    steady-state response is not quite: the first arrival differs between seats mainly by
    the loudspeaker's off-axis response and by distance, both of which are smooth, whereas
    the steady-state differs by interference nulls that move.
    """
    from .design import _analyze_positions
    freqs, total_db, _ = _analyze_positions(list(irs), fs, nfft, weights=weights)
    w = np.ones(len(irs)) if weights is None else np.asarray(weights, float)
    w = w / w.sum()
    power = np.zeros(len(freqs))
    for wi, ir in zip(w, irs):
        power += wi * direct_magnitude(ir, fs, nfft, direct_ms=direct_ms) ** 2
    direct_db = 10.0 * np.log10(power + _EPS)
    return freqs, direct_db, total_db


def blended_source_db(irs: list, fs: int, nfft: int, *, direct_ms: float = DIRECT_MS,
                      lo: float = BLEND_LO_HZ, hi: float = BLEND_HI_HZ, weights=None,
                      smooth: bool = True):
    """The magnitude the inversion should actually work against.

    Steady-state below the transition, direct sound above it, crossfaded. Both are
    referenced to their own midband median before blending — otherwise the level offset
    between a 3.5 ms window and a full-length one (the reflected energy the short window
    excludes, several dB in a normal room) would appear as a step at the crossover and the
    filter would dutifully correct it.
    """
    freqs, d_db, t_db = direct_and_total_db(irs, fs, nfft, direct_ms=direct_ms,
                                            weights=weights)
    if smooth:
        m = freqs > 0
        d_s = np.array(d_db)
        t_s = np.array(t_db)
        d_s[m] = smooth_variable_octave(freqs[m], d_db[m], frac_lo=6.0, frac_hi=3.0,
                                        f_hi=2000.0, domain="db")
        t_s[m] = smooth_variable_octave(freqs[m], t_db[m], frac_lo=12.0, frac_hi=3.0,
                                        f_hi=2000.0, domain="db")
        d_db, t_db = d_s, t_s
    ref = (freqs >= 200) & (freqs <= 2000)
    if ref.any():
        d_db = d_db - np.median(d_db[ref])
        t_db = t_db - np.median(t_db[ref])
    w = blend_weight(freqs, lo, hi)
    return freqs, t_db * (1.0 - w) + d_db * w, d_db, t_db


def design_channel_directfield(irs: list, fs: int, *, target_fn, taps: int = 16384,
                               cal=None, direct_ms: float = DIRECT_MS,
                               lo: float = BLEND_LO_HZ, hi: float = BLEND_HI_HZ,
                               realization: str = "fir", **kw):
    """Design a channel against the blended direct/steady-state magnitude.

    Implemented by handing `design_channel` a *substitute measurement* rather than by
    duplicating the inversion: everything downstream — regularisation, the boost ceiling,
    the ERB or excursion cap, the modal prefilter, L/R matching — is unchanged and still
    applies. The only thing this realisation changes is which magnitude the inversion is
    asked to flatten, which is the whole hypothesis.
    """
    from scipy.signal import fftconvolve

    from .design import design_channel
    nfft = next_pow2(taps * 4)
    freqs, blend_db, d_db, t_db = blended_source_db(
        irs, fs, nfft, direct_ms=direct_ms, lo=lo, hi=hi,
        weights=kw.get("weights"))

    # Build a synthetic IR whose steady-state magnitude IS the blended magnitude, so the
    # existing pipeline can consume it unmodified. Minimum phase keeps it causal and
    # compact; the design only ever looks at magnitude anyway.
    from .design import _min_phase_from_mag
    mag = 10.0 ** (blend_db / 20.0)
    surrogate = _min_phase_from_mag(mag, nfft, taps)

    # The realisation is orthogonal to the objective, and conflating them was my first
    # mistake here: measuring "direct-field vs parallel" compared a new objective fitted
    # by the OLD method against the old objective fitted by the BETTER method, so the two
    # effects were inseparable. Both must be selectable to attribute anything.
    if realization.startswith("parallel"):
        from .parallel import design_channel_parallel
        corr = design_channel_parallel(
            [surrogate], fs, target_fn=target_fn, taps=taps, cal=cal,
            phase_strength=(0.4 if realization == "parallel-phase" else 0.0),
            **{k: v for k, v in kw.items()
               if k in ("max_boost_db", "max_cut_db", "protect_f", "mode_freqs",
                        "t60_hint", "thin_modal", "weights", "excursion_ceiling_db")})
    else:
        corr = design_channel([surrogate], fs, taps=taps, target_fn=target_fn,
                              cal=cal, **kw)

    # Report against the REAL measurement, not the surrogate: measured_db and
    # predicted_db must describe the room the user has, or the graphs and the metric
    # suite would be scoring a fiction.
    real = design_channel(list(irs), fs, taps=taps, target_fn=target_fn, cal=cal,
                          max_boost_db=0.0, strength=0.0, **{
                              k: v for k, v in kw.items()
                              if k not in ("max_boost_db", "strength")})
    H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(corr.fir, float), nfft)) + _EPS)
    pred = np.asarray(real.measured_db, float) + H[: len(real.measured_db)]
    mid = (np.asarray(real.freqs) >= 200) & (np.asarray(real.freqs) <= 2000)
    if mid.any():
        pred = pred - np.median(pred[mid])
    out = corr.__class__(
        fir=np.asarray(corr.fir, dtype=np.float64), fs=int(fs), taps=corr.taps,
        # Carry the tap BUDGET, not just the current length. Dropping it here made
        # _budget() fall back to `taps`, so match_channel_pair truncated to
        # len(fir) + latency and the filter grew by one latency per stage -- a 16384-tap
        # request shipped at 24576 on this path while the steady-state path held 20480.
        # It surfaced the moment source_domain became reachable from the app.
        budget_taps=int(getattr(corr, "budget_taps", 0) or taps),
        latency_samples=corr.latency_samples,
        predicted_db=pred, measured_db=np.asarray(real.measured_db, float),
        freqs=np.asarray(real.freqs, float), weight=real.weight, std_db=real.std_db,
        level_db=real.level_db,
    )
    # carried for the UI and for metrics.direct_dev_target_db
    out.direct_db = d_db          # type: ignore[attr-defined]
    out.total_db = t_db           # type: ignore[attr-defined]
    out.blend_db = blend_db       # type: ignore[attr-defined]
    out.direct_freqs = freqs      # type: ignore[attr-defined]
    return out


def precedence_window_mag(ir: np.ndarray, fs: int, nfft: int, *,
                          f_schroeder: float = 250.0,
                          direct_ms: float = 5.0,
                          haas_ms: float = 30.0) -> np.ndarray:
    """Precedence-effect (Haas) temporally weighted magnitude of one impulse response.

    Below `f_schroeder` the field is modal and the full steady-state response is used.
    Above `f_schroeder`, the IR is multiplied by a smooth temporal fusion envelope:
    full weight across the direct arrival (`0..direct_ms`), smooth raised-cosine decay
    across early reflections (`direct_ms..haas_ms`), and zero beyond `haas_ms` so late
    reverberation does not skew direct-sound timbre. Crossfades smoothly in log-f.

    Kept opt-in (experimental) alongside `directfield` per docs/patent-watch.md.
    """
    x = np.asarray(ir, dtype=float)
    pk = int(np.argmax(np.abs(x)))
    long_mag = np.abs(np.fft.rfft(x, nfft))

    env = np.zeros_like(x)
    n_dir = max(1, int(round(direct_ms * 1e-3 * fs)))
    n_haas = max(n_dir + 1, int(round(haas_ms * 1e-3 * fs)))
    pre_start = max(0, pk - max(4, int(0.0005 * fs)))
    dir_end = min(len(x), pk + n_dir)
    haas_end = min(len(x), pk + n_haas)
    env[pre_start:dir_end] = 1.0
    if haas_end > dir_end:
        t = np.linspace(0.0, 1.0, haas_end - dir_end, endpoint=False)
        env[dir_end:haas_end] = 0.5 * (1.0 + np.cos(np.pi * t))
    prec_mag = np.abs(np.fft.rfft(x * env, nfft))

    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    f_lo = max(float(f_schroeder) * 0.8, 80.0)
    f_hi = max(float(f_schroeder) * 1.8, f_lo * 1.5)
    cf = np.clip((np.log2(np.maximum(freqs, _EPS)) - np.log2(f_lo)) /
                 (np.log2(f_hi) - np.log2(f_lo)), 0.0, 1.0)
    cf = 0.5 * (1.0 - np.cos(np.pi * cf))
    return long_mag * (1.0 - cf) + prec_mag * cf
