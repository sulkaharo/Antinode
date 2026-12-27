"""The branding motif must be safe to play through speakers a listener is sitting in front of:
bounded below the requested amplitude, the right length, no NaNs, and a clean fade so it never
clicks. Whether it is *pleasant* is a listening question, not a test one."""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_ROOT, os.path.join(_ROOT, "src")]

import numpy as np

from corrector import branding


def test_tune_is_bounded_audible_and_the_right_length():
    fs = 48000
    x = branding.tune(fs, amplitude=0.22)
    assert x.dtype == np.float32
    assert abs(len(x) / fs - branding._DURATION) < 0.05, "about three seconds"
    peak = float(np.max(np.abs(x)))
    assert peak <= 0.2201, "must not exceed the requested amplitude (it plays at measurement level)"
    assert peak > 0.1, "but must actually be audible"
    assert np.isfinite(x).all(), "no NaN/inf to spit at a tweeter"
    assert abs(float(x[-1])) < 1e-3, "fades to silence so the tail never clicks"


def test_stereo_is_two_identical_channels():
    st = branding.stereo(48000)
    assert st.shape == (len(branding.tune(48000)), 2)
    assert np.array_equal(st[:, 0], st[:, 1])


def test_amplitude_scales():
    quiet = branding.tune(48000, amplitude=0.05)
    loud = branding.tune(48000, amplitude=0.22)
    assert float(np.max(np.abs(quiet))) < float(np.max(np.abs(loud)))
