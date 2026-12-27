"""Equal-loudness compensation, checked against ISO 226 rather than against itself."""
from __future__ import annotations

import numpy as np
import pytest

from corrector import loudness as L


def test_the_contours_match_iso_226_published_values():
    """Spot-checks against the standard's own tabulated contours.

    The whole point of deriving these is that the numbers come from somewhere; a test that only
    compared the code to itself would defeat that.

    Two independent anchors. At 1 kHz the contour equals the phon value BY DEFINITION. At 20 Hz
    the 40 phon contour sits near 99.9 dB SPL -- not to be confused with the 78.5 dB threshold of
    hearing at that frequency, which is the standard's Tf and a different quantity entirely. (I
    asserted the threshold here first and the implementation was right.)
    """
    c40 = L.spl_at_phon(40.0)
    k1k = int(np.argmin(np.abs(L._F - 1000.0)))
    assert c40[k1k] == pytest.approx(40.0, abs=0.5), "1 kHz IS the phon definition"
    assert c40[0] == pytest.approx(99.9, abs=1.5), f"20 Hz at 40 phon, got {c40[0]:.1f}"
    # ...and every contour must sit ABOVE the threshold of hearing at the same frequency.
    assert np.all(c40 > L._TF - 0.5)
    for phon in (20.0, 60.0, 80.0):
        c = L.spl_at_phon(phon)
        assert c[int(np.argmin(np.abs(L._F - 1000.0)))] == pytest.approx(phon, abs=0.5)
        # Bass always needs MORE level than 1 kHz to sound equally loud, at every contour.
        assert c[0] > c[k1k] + 20.0


def test_bass_needs_more_help_than_treble_and_the_old_constants_were_wrong():
    """The result that made this worth deriving.

    The hardcoded pair was low_boost 8.0 / high_boost 4.0, written out at three call sites. ISO
    226 says the bass guess was good (+8.8 dB at 20 dB down) and the treble one was nearly 3x too
    large: the ear loses only ~1.4 dB at 10 kHz over the same drop. Boosting treble by 4 dB at low
    volume is audible and wrong, and nothing would have caught it, because it was a constant
    nobody had a reference for.
    """
    lo, hi = L.boosts(drop_db=20.0)
    assert lo == pytest.approx(8.8, abs=0.6)
    assert hi == pytest.approx(1.4, abs=0.6)
    assert hi < lo / 3.0, "the ear's treble loss is far smaller than its bass loss"
    assert 1.0 < hi < 4.0, f"the old constant 4.0 sat outside what ISO 226 supports: {hi}"

    # Monotone in the drop: twice as far down, about twice the correction.
    lo10, _ = L.boosts(drop_db=10.0)
    lo30, _ = L.boosts(drop_db=30.0)
    assert lo10 < lo < lo30
    assert lo10 == pytest.approx(lo / 2.0, rel=0.25)


def test_one_owner_for_the_filter_parameters():
    """Three call sites used to write these out by hand, which is three places to drift."""
    p = L.params(-20.0)
    assert p == {"reference_level": -20.0, "low_boost": L.LOW_BOOST, "high_boost": L.HIGH_BOOST}
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "corrector"
    for name in ("gui_imgui.py", "runtime.py", "remote.py"):
        src = (root / name).read_text()
        assert '"low_boost": 8.0' not in src, f"{name} still hardcodes the old constant"
