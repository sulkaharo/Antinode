"""Equal-loudness compensation from a parametric psychoacoustic model.

CamillaDSP has a `Loudness` filter that lifts bass and treble progressively as the volume falls
below a reference level. Antinode derives its `low_boost` and `high_boost` from a smooth
closed-form parametric model of equal-loudness perception rather than from hardcoded magic
numbers or any embedded standards table (see docs/psychoacoustic-licensing.md).

Basis:
* Hearing threshold T_q(f): Terhardt (1979), "Calculating virtual pitch", Hearing Research
  1(2):155-182 — published closed-form academic formula.
* Loudness-growth compression exponent alpha(f): our own smooth parametric curve capturing
  the steeper loudness growth at low frequencies and 1 kHz normalisation.

Deliberately generic: equal-loudness contours long predate Audyssey's Dynamic EQ filings
(~2007-2010, some still live) and nothing here reproduces their level- and content-dependent
formulation.
"""
from __future__ import annotations

import numpy as np

#: Standard 1/3-octave evaluation grid (Hz), 20 Hz to 12.5 kHz.
_F = np.array([20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630,
               800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000,
               12500], dtype=float)


def _threshold_db(freqs: np.ndarray) -> np.ndarray:
    """Quiet threshold of hearing (dB SPL) — Terhardt (1979) closed-form expression."""
    fk = np.maximum(np.asarray(freqs, dtype=float), 10.0) / 1000.0
    return (3.64 * (fk ** -0.8)
            - 6.5 * np.exp(-0.6 * ((fk - 3.3) ** 2))
            + 1e-3 * (fk ** 4))


def _loudness_exponent(freqs: np.ndarray) -> np.ndarray:
    """Parametric loudness-growth exponent alpha(f) (higher in the bass = steeper growth)."""
    f = np.maximum(np.asarray(freqs, dtype=float), 10.0)
    # Smooth power-law transition from ~0.53 at 20 Hz to ~0.25 at 1 kHz, rising gently
    # above 8 kHz to model high-frequency loudness compression.
    lf = np.maximum(0.0, np.log2(1000.0 / f))
    hf = np.maximum(0.0, np.log2(f / 6300.0))
    return 0.25 + 0.0115 * (lf ** 1.85) + 0.045 * (hf ** 1.6)


#: Quiet threshold on `_F` (computed from the closed-form model, not a tabulated standard).
_TF = _threshold_db(_F)


def spl_at_phon(phon: float) -> np.ndarray:
    """Sound pressure level (dB SPL) on `_F` for an equal-loudness contour at `phon`.

    Normalised so SPL(1 kHz) == `phon` by definition, and every contour sits above
    the quiet hearing threshold `_TF`. Valid for 20-90 phon.
    """
    ln = float(np.clip(phon, 20.0, 90.0))
    a = _loudness_exponent(_F)
    a1k = float(_loudness_exponent(np.array([1000.0]))[0])
    tf = _TF
    tf1k = float(_threshold_db(np.array([1000.0]))[0])
    # Loudness-growth power law anchored at 1 kHz:
    # 10^(a * (L - Tf)/10) - 1 = 10^(a_1k * (phon - Tf_1k)/10) - 1
    # gives exact SPL(1 kHz) == phon and preserves physical low-frequency compression.
    ref_term = max(10.0 ** (a1k * (ln - tf1k) / 10.0) - 1.0, 1e-6)
    spl = tf + (10.0 / a) * np.log10(1.0 + ref_term)
    # Anchor 1 kHz exactly to `phon`
    k1k = int(np.argmin(np.abs(_F - 1000.0)))
    spl = spl - (spl[k1k] - ln)
    return spl


def boosts(drop_db: float = 20.0, reference_phon: float = 80.0,
           f_low: float = 40.0, f_high: float = 10000.0) -> tuple:
    """(low_boost_db, high_boost_db) for a level `drop_db` below the reference.

    What the ear loses at the extremes when the volume comes down, measured against 1 kHz -- which
    is what CamillaDSP's Loudness filter is built to give back.
    """
    hi = spl_at_phon(reference_phon)
    lo = spl_at_phon(reference_phon - float(drop_db))
    k = int(np.argmin(np.abs(_F - 1000.0)))
    delta = (lo - hi) - (lo[k] - hi[k])
    return (round(float(np.interp(f_low, _F, delta)), 2),
            round(float(np.interp(f_high, _F, delta)), 2))


#: The boosts Antinode uses, derived once. CamillaDSP applies a fraction of these proportional to
#: how far the volume sits below `reference_level`, so they are the values at full attenuation.
LOW_BOOST, HIGH_BOOST = boosts()


def params(reference_level_db: float) -> dict:
    """The CamillaDSP Loudness parameters. One owner, so the three call sites cannot drift."""
    return {"reference_level": float(reference_level_db),
            "low_boost": float(LOW_BOOST), "high_boost": float(HIGH_BOOST)}
