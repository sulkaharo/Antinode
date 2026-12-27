"""Test UMIK-1 calibration parsing and application against a synthetic file."""

import numpy as np

from corrector.calibration import load_umik


SAMPLE = """\
"Sens Factor =-1.9880dB, SERNO: 7031234"
20.000\t-3.5000
100.000\t-1.0000
1000.000\t0.0000
10000.000\t2.0000
20000.000\t4.0000
"""


def test_parse(tmp_path):
    p = tmp_path / "umik.txt"
    p.write_text(SAMPLE, encoding="utf-8")
    cal = load_umik(str(p))

    assert cal.serial == "7031234"
    assert abs(cal.sens_factor_db - (-1.9880)) < 1e-6
    assert len(cal.freqs) == 5
    assert cal.freqs[0] == 20.0 and cal.freqs[-1] == 20000.0

    # exact points interpolate to themselves
    assert abs(cal.response_db(np.array([1000.0]))[0]) < 1e-9
    # log-interp midpoint between 100 (-1) and 1000 (0) at ~316 Hz -> ~-0.5
    mid = cal.response_db(np.array([316.23]))[0]
    assert -0.6 < mid < -0.4

    # correcting a measured curve removes the mic response
    freqs = np.array([100.0, 10000.0])
    measured = np.array([50.0, 50.0])  # flat measured SPL
    corrected = cal.correct_magnitude_db(freqs, measured)
    # mic reads +... at those freqs, so true = measured - miccal
    assert abs(corrected[0] - (50.0 - (-1.0))) < 1e-6
    assert abs(corrected[1] - (50.0 - (2.0))) < 1e-6
