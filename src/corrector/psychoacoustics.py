"""Auditory thresholds and models: what is audible, as distinct from what is measurable.

Everything here is either a closed-form expression from a paper or a small set of published
threshold points that we interpolate. No table from a standards document is reproduced — see
docs/psychoacoustic-licensing.md for why that distinction decides what this project may
ship.

Read the hedging in each docstring as part of the API. These thresholds are averages over
listeners, programme material and presentation, and several of them are being applied
slightly outside the conditions they were measured in. Where that is true it is said so,
because a threshold quoted without its conditions is how a plausible number becomes a wrong
decision.
"""
from __future__ import annotations

import numpy as np

from .analyze import erb_hz

# ---- reflections: detection, and the separate question of echo --------------
# Two different thresholds that are constantly conflated. A reflection becomes *detectable*
# (as image shift or coloration) far below the level at which it is heard as a separate
# *echo*. Diagnose wants the first; the second is what people mean by "slap echo".

#: Detection threshold of a single reflection, dB relative to the direct sound, against
#: delay in ms. Approximated from the reflection-audibility literature for speech and music
#: in rooms (Olive & Toole, JAES 37(7), 1989, is the standard reference for reflections in
#: real rooms). Around -20 dB at short delays, easing slightly as the delay grows.
#:
#: ⚠️ Strongly programme- and angle-dependent: a lateral reflection is more detectable than
#: a median-plane one, and continuous music masks far better than speech or transients. Treat
#: a value near the threshold as "probably audible to someone", not as a measurement.
_DETECT_MS = np.array([0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 40.0, 80.0])
_DETECT_DB = np.array([-14.0, -16.0, -18.0, -20.0, -20.0, -18.0, -16.0, -14.0])

#: Echo threshold: the level at which a reflection is heard as a SEPARATE event rather than
#: fused with the direct sound. Far more tolerant than detection — the Haas region, where a
#: reflection may exceed the direct sound by ~10 dB at 5-30 ms without becoming an echo
#: (Haas 1951; Lochner & Burger 1958; summarised in Blauert, *Spatial Hearing*). Falls away
#: as the delay grows past the fusion window.
_ECHO_MS = np.array([1.0, 5.0, 10.0, 20.0, 30.0, 50.0, 80.0, 150.0])
_ECHO_DB = np.array([14.0, 10.0, 9.0, 7.0, 4.0, 0.0, -4.0, -8.0])


def reflection_detect_db(delay_ms):
    """Level (dB re direct) at which a reflection at this delay becomes detectable."""
    d = np.asarray(delay_ms, dtype=float)
    return np.interp(d, _DETECT_MS, _DETECT_DB)


def echo_threshold_db(delay_ms):
    """Level (dB re direct) at which a reflection is heard as a separate echo."""
    d = np.asarray(delay_ms, dtype=float)
    return np.interp(d, _ECHO_MS, _ECHO_DB)


def reflection_verdict(delay_ms: float, level_db: float) -> tuple[str, float]:
    """(verdict, dB above the detection threshold) for one reflection.

    Turns "-14 dB at 12 ms" — which says nothing a listener can act on — into "6 dB above
    the detection threshold, but 21 dB below an audible echo".
    """
    det = float(reflection_detect_db(delay_ms))
    echo = float(echo_threshold_db(delay_ms))
    margin = float(level_db) - det
    if level_db >= echo:
        return "audible as a distinct echo", margin
    if margin >= 6.0:
        return "clearly audible (coloration / image shift)", margin
    if margin >= 0.0:
        return "near the detection threshold", margin
    return "below the detection threshold", margin


# ---- group delay: how much is inaudible, per band ---------------------------

#: Just-audible group-delay distortion, ms, at the frequencies Blauert & Laws actually
#: measured (JASA 63(5), 1978, 1478-1483).
_GD_HZ = np.array([500.0, 1000.0, 2000.0, 4000.0, 8000.0])
_GD_MS = np.array([3.2, 2.0, 1.0, 1.5, 2.0])


def group_delay_audible_ms(freqs):
    """Just-audible group delay in ms, per frequency.

    ⚠️ **Below 500 Hz this is an extrapolation, not Blauert & Laws' data.** They measured
    500 Hz to 8 kHz; the "tens of milliseconds are inaudible in the bass" figure that this
    project (and most of the literature's readers) quotes is an extrapolation of their
    trend, not a measurement. It is a defensible one — temporal resolution scales with the
    period, so tolerance grows as frequency falls — and it is implemented here as a constant
    1.6 periods below 500 Hz, which passes through their 3.2 ms at 500 Hz continuously.
    That gives 40 ms at 40 Hz and 16 ms at 100 Hz.

    Being explicit matters because this curve is now allowed to size the excess-phase
    window, so the extrapolated region is exactly the region where it does most of its work.
    Anyone with better low-frequency data should replace `_GD_HZ`/`_GD_MS` and delete this
    paragraph.
    """
    f = np.maximum(np.asarray(freqs, dtype=float), 1e-6)
    cycles = _GD_MS[0] * 1e-3 * _GD_HZ[0]          # 1.6 periods, from their 500 Hz point
    out = np.interp(f, _GD_HZ, _GD_MS)
    lo = f < _GD_HZ[0]
    out = np.where(lo, cycles / f * 1e3, out)
    return out


# ---- how big does a spectral error have to be before anyone hears it --------

#: Just-noticeable spectral deviation in dB against the feature's width in octaves. Broad
#: tilts are the most detectable thing in the list (~0.5-1 dB); narrow features need far
#: more amplitude before they are heard, because a single auditory filter's excitation is
#: dominated by the energy around the feature rather than in it.
#:
#: Assembled from the peak/notch detectability literature — Bücklein (1981), which also
#: establishes that peaks are more audible than dips of the same depth, and Moore, Oldfield
#: & Dooley (1989) on narrow spectral features. ⚠️ Approximate and listener-dependent; the
#: point is the *shape* of the dependence, which is strong and is otherwise ignored.
_JND_OCT = np.array([0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 4.0])
_JND_DB = np.array([10.0, 6.0, 3.0, 2.0, 1.2, 0.8, 0.6])


def ripple_jnd_db(width_oct, is_peak: bool = True):
    """Just-noticeable amplitude for a spectral feature of this width, in dB.

    `is_peak=False` for a dip, which needs roughly 1.5x the depth of a peak to be equally
    audible (Bücklein) — which is also why our design caps boost at ERB resolution but keeps
    full resolution for cuts.
    """
    w = np.asarray(width_oct, dtype=float)
    v = np.interp(w, _JND_OCT, _JND_DB)
    return v if is_peak else v * 1.5


def audible(deviation_db, width_oct=1.0, is_peak: bool = True) -> bool:
    """Is a spectral deviation of this size and width above the audibility threshold?

    The counterpart to `metrics.NOISE_BAND`, which answers whether a difference is REAL.
    Real and audible are different questions, and on this project's own evidence several
    measured improvements are the former without being the latter.
    """
    return bool(abs(float(deviation_db)) >= float(ripple_jnd_db(width_oct, is_peak)))


# ---- excitation pattern: the auditory filter, not a smoothing kernel --------


def roex_p(freqs):
    """The rounded-exponential auditory filter's sharpness parameter, `p = 4f/ERB(f)`.

    Patterson's roex(p) filter, in the parameterisation Moore & Glasberg use: the filter
    weight at a normalised deviation g = |f - f0|/f0 is (1 + p·g)·exp(-p·g), whose
    equivalent rectangular bandwidth is exactly 4f/p — so setting p = 4f/ERB(f) makes the
    filter's ERB equal the measured ERB by construction.
    """
    f = np.maximum(np.asarray(freqs, dtype=float), 1e-6)
    return 4.0 * f / erb_hz(f)


def excitation_pattern(freqs, level_db, asym: float = 0.7):
    """Auditory excitation pattern (dB) of a spectrum, on the same frequency grid.

    What ERB smoothing approximates, done properly. Two differences that matter:

    * the auditory filter is a rounded exponential, not a rectangle, so it weights nearby
      energy smoothly rather than with a hard edge;
    * it is **asymmetric** — the low-frequency skirt is shallower, so energy spreads UPWARD
      in frequency more than downward. That upward spread of masking is the reason a strong
      low-frequency peak reduces the audibility of everything above it, and a symmetric
      kernel cannot represent it at all.

    `asym` scales the lower skirt's sharpness (below 1 = shallower = more upward spread).
    ⚠️ Real upward spread is level-dependent, growing at high levels; this is a
    level-independent approximation of it, which is the standard simplification and is
    stated here rather than buried.

    Summation is in the power domain, because excitation is a power quantity — summing in dB
    would be the same mistake that made the live spectrum understate narrow cuts.
    """
    f = np.maximum(np.asarray(freqs, dtype=float), 1e-6)
    lin = 10.0 ** (np.asarray(level_db, dtype=float) / 10.0)      # power
    p = roex_p(f)
    out = np.empty_like(f)
    for i in range(f.size):
        g = np.abs(f - f[i]) / f[i]
        pi = np.where(f < f[i], p[i] * asym, p[i])                # shallower below
        w = (1.0 + pi * g) * np.exp(-pi * g)
        out[i] = float(np.sum(w * lin))
    return 10.0 * np.log10(np.maximum(out, 1e-30))


def excitation_deviation_db(freqs, response_db, target_db, asym: float = 0.7) -> float:
    """RMS deviation between a response and a target, both in the excitation domain.

    The perceptually correct version of "how far from target are we": it compares what the
    ear is excited by rather than the raw spectra, so a deviation that the upward spread of
    masking hides is scored as the small error it is.
    """
    f = np.asarray(freqs, dtype=float)
    a = excitation_pattern(f, response_db, asym)
    b = excitation_pattern(f, target_db, asym)
    d = (a - b) - float(np.median(a - b))
    return float(np.sqrt(np.mean(d ** 2)))


# ---- optional: real loudness, via a compatibly licensed package -------------


def zwicker_loudness(signal, fs: int):
    """Zwicker loudness in sones via MoSQITo, or None if it is not installed.

    An optional dependency rather than vendored code: MoSQITo is Apache-2.0, which is
    compatible with ours, and depending on it keeps the licence and the attribution theirs.
    It implements ISO 532-1 from Zwicker & Fastl's published listing and validates against
    the standard's reference signals — the pattern this project follows too.

    Install with `pip install mosqito` (or `uv pip install mosqito`).
    """
    try:
        from mosqito.sq_metrics import loudness_zwtv
    except Exception:
        return None
    try:
        n, n_spec, bark, t = loudness_zwtv(np.asarray(signal, dtype=float), int(fs))
        return {"sones": float(np.mean(n)), "sones_max": float(np.max(n)),
                "time_s": np.asarray(t, dtype=float)}
    except Exception:
        return None
