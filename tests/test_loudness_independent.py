"""Cross-check level matching against a measure it was not designed against.

The earlier claim -- profile-switch level drift 3.91 dB -> 0.00 dB -- is circular: the
new method is *defined* as zeroing the ERB program-loudness metric, so scoring it with
that same metric proves nothing. This checks the same filters with ITU-R BS.1770
K-weighting instead: a different weighting (shelf + high-pass, not ERB bands), a
different integration (mean square over a real signal, not a spectral sum), and a
standard nobody here tuned. Agreement between the two is evidence; agreement of the
metric with itself was not.
"""
import numpy as np
from scipy.signal import bilinear_zpk, fftconvolve, lfilter, zpk2tf

from corrector.export import program_gain_db
from corrector.design import design_channel
from tests.test_design import make_room

FS = 48_000


def _k_weight(fs):
    """BS.1770 pre-filter: +4 dB high-shelf at ~1.5 kHz, then a 38 Hz high-pass.

    Coefficients are the standard's own 48 kHz values, used directly rather than
    re-derived, so this stage is not something this project can tune.
    """
    b1 = np.array([1.53512485958697, -2.69169618940638, 1.19839281085285])
    a1 = np.array([1.0, -1.69065929318241, 0.73248077421585])
    b2 = np.array([1.0, -2.0, 1.0])
    a2 = np.array([1.0, -1.99004745483398, 0.99007225036621])
    assert fs == 48_000, "the tabulated coefficients are the 48 kHz ones"
    return (b1, a1), (b2, a2)


def lufs(x, fs=FS):
    """Gated-free integrated loudness, in LUFS, of a mono signal."""
    (b1, a1), (b2, a2) = _k_weight(fs)
    y = lfilter(b2, a2, lfilter(b1, a1, np.asarray(x, float)))
    return -0.691 + 10.0 * np.log10(np.mean(y ** 2) + 1e-30)


def _program(n=FS * 4, seed=11):
    """Pink-ish broadband noise: a stand-in for program material with real bass."""
    rng = np.random.default_rng(seed)
    w = rng.normal(0.0, 1.0, n)
    # -3 dB/oct via a one-pole cascade, then normalise
    y = lfilter([0.049922035, -0.095993537, 0.050612699, -0.004408786],
                [1.0, -2.494956002, 2.017265875, -0.522189400], w)
    return y / (np.sqrt(np.mean(y ** 2)) + 1e-30)


def test_program_gain_agrees_with_k_weighted_loudness():
    """program_gain_db must predict the K-weighted level change of real material.

    If the two disagree, the level matching that keeps profiles from jumping in volume
    is measuring something the ear does not care about.
    """
    prog = _program()
    base = lufs(prog)
    rows = []
    for fpk in (38.0, 52.0, 67.0):
        for boost in (3.0, 6.0, 12.0):
            c = design_channel([make_room(fpk, 8, 92)], FS, taps=8192,
                               max_boost_db=boost)
            out = fftconvolve(prog, np.asarray(c.fir, float))[: len(prog)]
            measured = lufs(out) - base                 # what BS.1770 says happened
            predicted = program_gain_db(c.fir, FS)      # what we told ourselves
            rows.append((fpk, boost, predicted, measured, measured - predicted))
    err = np.array([r[4] for r in rows])
    for fpk, boost, p, m, d in rows:
        print(f"  {fpk:5.1f} Hz cap {boost:4.1f}: predicted {p:+6.2f}  "
              f"K-weighted {m:+6.2f}  delta {d:+6.2f} dB")
    print(f"  bias {err.mean():+.2f} dB, spread {err.std(ddof=1):.2f} dB, "
          f"worst {np.abs(err).max():.2f} dB")
    # What the feature actually promises is RELATIVE: switching profiles must not jump
    # in volume. That is the spread, and it is the tight assertion. Measured 0.11 dB,
    # far below the ~0.5-1 dB step where a level change becomes noticeable.
    assert err.std(ddof=1) < 0.4, (
        f"program_gain_db does not track BS.1770 across profiles: "
        f"spread {err.std(ddof=1):.2f} dB")
    # The ABSOLUTE figure carries a measured bias of about -1.2 dB against pink-weighted
    # BS.1770: program_gain_db sums over ERB bands without assuming a program spectrum,
    # while BS.1770 integrates real material that has far more low-frequency energy, so
    # a bass-heavy correction costs more loudness than the unweighted sum predicts. This
    # is a known offset, not a defect - nothing in the app uses the absolute value, only
    # differences between profiles - but it is bounded here so it cannot drift unnoticed.
    assert abs(err.mean()) < 2.0, f"bias vs BS.1770 has drifted: {err.mean():+.2f} dB"
