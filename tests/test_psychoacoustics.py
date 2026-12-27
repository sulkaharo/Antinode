"""Auditory thresholds, the IR clarity measures, and the excess-phase taper defect.

Everything asserted here is a PROPERTY (a direction, a bound, an invariant), not a value
copied from the implementation — these curves are approximations of listener averages and
their exact numbers should be free to improve.
"""
from __future__ import annotations

import os
import sys

import numpy as np
from scipy.signal import fftconvolve

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_ROOT, os.path.join(_ROOT, "src")]   # src layout

from corrector import psychoacoustics as P
from corrector.analyze import clarity_db, definition_pct, edt_s, mtf

FS = 48000


def _delta(n=8192, at=100):
    x = np.zeros(n)
    x[at] = 1.0
    return x


# ---- tier 1: IR measures ----------------------------------------------------


def test_clarity_is_measured_from_the_ARRIVAL_not_from_sample_zero():
    """Our IRs carry the capture's buffering delay. Measuring from zero would count that
    silence as early energy and report any room as near-perfectly clear."""
    early = _delta(at=50)
    late = _delta(n=32768, at=int(0.30 * FS))   # same IR, arriving 300 ms later
    assert definition_pct(early, FS) == definition_pct(late, FS) == 100.0


def test_clarity_falls_as_late_energy_grows():
    n = int(0.5 * FS)
    for tail_gain, expect_lower in ((0.0, False), (0.3, True)):
        x = _delta(n=n, at=100)
        if tail_gain:
            rng = np.random.default_rng(1)
            x[int(0.1 * FS):] += tail_gain * rng.standard_normal(n - int(0.1 * FS))
        v = clarity_db(x, FS)
        if not expect_lower:
            base = v
        else:
            assert v < base or not np.isfinite(base), (base, v)


def test_edt_tracks_a_known_decay_and_is_not_t60():
    """A synthetic exponential decay of known T60 must read back close to it; the point of
    EDT is that it follows the FIRST 10 dB, so it differs when the decay is not linear."""
    n = int(1.0 * FS)
    t = np.arange(n) / FS
    for t60 in (0.3, 0.6):
        env = 10.0 ** (-3.0 * t / t60)        # -60 dB in t60 seconds
        rng = np.random.default_rng(2)
        x = env * rng.standard_normal(n)
        got = edt_s(x, FS)
        assert abs(got - t60) < 0.25 * t60, (t60, got)


def test_mtf_is_unity_for_a_delta_and_falls_with_reverberation():
    f, m = mtf(_delta(), FS)
    assert f.size and np.allclose(m, 1.0, atol=1e-6), m.min()
    n = int(0.6 * FS)
    t = np.arange(n) / FS
    rng = np.random.default_rng(3)
    rev = (10.0 ** (-3.0 * t / 0.5)) * rng.standard_normal(n)
    _f2, m2 = mtf(rev, FS)
    assert m2.mean() < 0.9, m2.mean()
    # and lower modulation frequencies must survive better than higher ones
    assert m2[0] > m2[-1], (m2[0], m2[-1])


# ---- tier 2: audibility thresholds -----------------------------------------


def test_group_delay_tolerance_grows_as_frequency_falls():
    f = np.array([20.0, 40.0, 100.0, 500.0, 1000.0, 2000.0])
    ms = P.group_delay_audible_ms(f)
    assert np.all(np.diff(ms[:5]) < 0), ms       # monotonic down to their 500 Hz point
    # passes through Blauert & Laws' measured 500 Hz value
    assert abs(float(P.group_delay_audible_ms([500.0])[0]) - 3.2) < 0.01
    # the sub-500 Hz region is a constant-cycles extrapolation, so f*tau is constant there
    lo = np.array([20.0, 50.0, 200.0])
    cycles = lo * P.group_delay_audible_ms(lo) * 1e-3
    assert np.allclose(cycles, cycles[0], rtol=1e-6), cycles


def test_echo_threshold_is_far_above_the_detection_threshold():
    """The two are constantly conflated. A reflection is detectable long before it is heard
    as a separate echo, and the fusion window tolerates a reflection LOUDER than the direct
    sound."""
    for d in (2.0, 5.0, 10.0, 20.0):
        assert float(P.echo_threshold_db(d)) > float(P.reflection_detect_db(d)) + 15.0, d
    assert float(P.echo_threshold_db(5.0)) > 0.0, "the Haas region tolerates > 0 dB"
    assert float(P.echo_threshold_db(150.0)) < float(P.echo_threshold_db(5.0))


def test_reflection_verdict_separates_the_three_regimes():
    assert "below" in P.reflection_verdict(10.0, -40.0)[0]
    assert "echo" in P.reflection_verdict(30.0, +8.0)[0]
    mid = P.reflection_verdict(10.0, -8.0)
    assert "echo" not in mid[0] and mid[1] > 0
    # the margin is signed and relative to the detection threshold
    assert P.reflection_verdict(10.0, -40.0)[1] < 0 < P.reflection_verdict(10.0, 0.0)[1]


def test_ripple_jnd_makes_broad_errors_easier_to_hear_than_narrow_ones():
    """The shape is the point: a broad tilt of 1 dB is audible where a very narrow notch of
    6 dB is not, which is why our design caps BOOST at ERB resolution but not cuts."""
    wide, narrow = P.ripple_jnd_db(2.0), P.ripple_jnd_db(0.1)
    assert wide < narrow, (wide, narrow)
    assert P.ripple_jnd_db(1.0, is_peak=False) > P.ripple_jnd_db(1.0, is_peak=True)
    assert not P.audible(0.3, 1.0) and P.audible(3.0, 1.0)


# ---- tier 3: excitation pattern --------------------------------------------


def test_roex_bandwidth_matches_the_measured_erb_by_construction():
    from corrector.analyze import erb_hz
    f = np.array([100.0, 1000.0, 8000.0])
    assert np.allclose(4.0 * f / P.roex_p(f), erb_hz(f), rtol=1e-9)


def test_excitation_spreads_upward_more_than_downward():
    """The asymmetry is the whole reason to prefer this over ERB smoothing: a symmetric
    kernel cannot represent the upward spread of masking at all."""
    f = np.geomspace(50.0, 10000.0, 240)
    flat = np.zeros_like(f)
    peak = 12.0 * np.exp(-0.5 * (np.log2(f / 200.0) / 0.15) ** 2)
    d = P.excitation_pattern(f, peak) - P.excitation_pattern(f, flat)
    below = d[(f > 100) & (f < 160)].mean()
    above = d[(f > 250) & (f < 400)].mean()
    assert above > below * 1.5, (below, above)


def test_excitation_deviation_is_zero_on_a_match_and_positive_otherwise():
    f = np.geomspace(50.0, 10000.0, 200)
    t = -0.8 * np.log2(np.maximum(f, 1e-6) / 200.0)
    assert P.excitation_deviation_db(f, t, t) < 1e-9
    assert P.excitation_deviation_db(f, t + 3.0 * np.sin(np.log2(f)), t) > 0.3


def test_zwicker_loudness_degrades_gracefully_when_mosqito_is_absent():
    """An optional dependency must be optional. MoSQITo is Apache-2.0 and compatible, but
    it is not required, and its absence must not raise."""
    out = P.zwicker_loudness(np.zeros(4096), FS)
    assert out is None or ("sones" in out)


# ---- the defect the audibility rule exposed --------------------------------


def test_excess_phase_taper_does_not_eat_the_arrival():
    """`tukey(len(seg), alpha=0.3)` ramps 15% of the TOTAL length at each end, which runs
    past the arrival once the pre-ring budget is short — attenuating the correction kernel's
    own direct peak and putting the whole pre-ring region on the rising edge. Measured, that
    turned a correction into a de-correction (1.24 dB uncorrected -> 4.06 dB "corrected").
    Each edge must now be tapered over a fraction of its own extent.
    """
    from corrector.design import _excess_correction
    irs = [np.zeros(8192) for _ in range(3)]
    for i, ir in enumerate(irs):
        ir[200 + i] = 1.0
        ir[900 + 11 * i] = 0.4
    for rule in ("cycles", "erb", "audibility"):
        seg, pre = _excess_correction(irs, FS, 8192, f_lo=20.0, f_hi=500.0,
                                      cycles_lo=3.0, cycles_hi=1.0, fdw_rule=rule)
        assert 0 < pre < len(seg)
        # the kernel's own arrival sits at `pre`; the taper must leave it intact
        peak = float(np.max(np.abs(seg)))
        near = float(np.max(np.abs(seg[max(0, pre - 8):pre + 8])))
        assert near > 0.98 * peak, (rule, pre, near, peak)
