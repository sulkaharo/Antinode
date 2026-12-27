"""Excursion model: the physics that makes a boost decision checkable."""
import numpy as np

FS = 48_000

from corrector.excursion import (BIANCO_15OB350 as D, dipole_factor_db,
                                 excursion_for_spl, max_spl, spl_from_excursion,
                                 voltage_for_excursion)


def test_dipole_max_spl_falls_18db_per_octave():
    """The headline fact for an open baffle: 12 dB/oct from constant-excursion SPL
    (p proportional to f squared) plus 6 dB/oct of dipole rolloff. This is why deep-bass
    boost is expensive on a dipole and why the rolloff-adaptive target protecting the
    region below the knee is correct rather than timid."""
    for W in (0.40, 0.45, 0.50):
        a = float(max_spl(20.0, D, baffle_m=W))
        b = float(max_spl(40.0, D, baffle_m=W))
        assert abs((b - a) - 18.0) < 0.3, f"D={W}: {b-a:.2f} dB/octave, expected 18"
    # and a sealed/half-space reference falls only 12 dB/oct — the extra 6 is the dipole
    a = float(max_spl(20.0, D, baffle_m=None))
    b = float(max_spl(40.0, D, baffle_m=None))
    assert abs((b - a) - 12.0) < 0.1, f"half-space should be 12 dB/oct, got {b-a:.2f}"


def test_dipole_factor_peaks_at_6db_at_c_over_2d():
    W = 0.45
    fpk = 343.0 / (2.0 * W)
    assert abs(float(dipole_factor_db(fpk, W)) - 6.02) < 0.05
    # 6 dB/octave slope well below the peak
    lo, hi = float(dipole_factor_db(25.0, W)), float(dipole_factor_db(50.0, W))
    assert abs((hi - lo) - 6.0) < 0.2, f"{hi-lo:.2f} dB/octave below the peak"


def test_spl_and_excursion_are_inverses():
    f = np.array([25.0, 40.0, 63.0, 100.0])
    x = np.array([1.0, 3.0, 6.0, 11.02])
    spl = spl_from_excursion(f, x, D, baffle_m=0.45)
    back = excursion_for_spl(f, spl, D, baffle_m=0.45)
    assert np.allclose(back, x, rtol=1e-9)


def test_compliance_limited_voltage_below_fs():
    """Below Fs the driver is spring-limited: x tends to Bl*Cms*V/Re. Checked against
    that closed form, which is independent of the second-order model's Mms path."""
    v = float(voltage_for_excursion(2.0, 1.0, D))          # 2 Hz, far below Fs=41
    expect = 1e-3 * D.re_ohm / (D.bl * D.cms_mm_per_n * 1e-3)
    assert abs(v - expect) / expect < 0.02, f"{v:.3f} V vs closed form {expect:.3f} V"


def test_xdamage_leaves_little_margin_beyond_xmax():
    """Xdamage is 25 mm peak-to-peak, i.e. 12.5 mm one-way against Xmax 11.02 — only
    ~13% of margin. Exceeding Xmax on this driver is not merely distortion, so the
    headroom report must be read as a real limit."""
    margin = (0.5 * D.xdamage_mm_pp) / D.xmax_mm - 1.0
    assert 0.05 < margin < 0.25, f"margin {100*margin:.0f}% — datasheet numbers changed?"


def test_ceiling_is_permissive_up_high_and_strict_down_low():
    """The point of using physics instead of the ERB proxy: a flat dB cap is wrong in
    BOTH directions on a dipole. Excursion has travel to spare in the upper bass and
    none below the knee, so the ceiling must rise steeply with frequency."""
    from corrector.excursion import boost_ceiling_db
    f = np.array([25.0, 30.0, 40.0, 63.0, 100.0])
    c = boost_ceiling_db(f, D, baffle_m=0.45, ref_spl_db=90.0, max_boost_db=12.0)
    assert np.all(np.diff(c) >= -1e-9), f"ceiling must be non-decreasing in f: {c}"
    assert c[0] <= 0.5, f"25 Hz should be all but forbidden on this dipole, got {c[0]:.1f}"
    assert c[3] > 8.0, f"63 Hz has excursion to spare, got {c[3]:.1f}"
    # asking for more SPL must never allow more boost
    hi = boost_ceiling_db(f, D, baffle_m=0.45, ref_spl_db=100.0, max_boost_db=12.0)
    assert np.all(hi <= c + 1e-9), "a louder design level cannot raise the ceiling"


def test_from_user_fields_needs_only_sd_and_xmax():
    from corrector.excursion import from_user_fields
    assert from_user_fields({}) is None
    assert from_user_fields({"sd_cm2": "855.3"}) is None          # xmax missing
    assert from_user_fields({"sd_cm2": "0", "xmax_mm": "11"}) is None
    assert from_user_fields({"sd_cm2": "abc", "xmax_mm": "11"}) is None
    d = from_user_fields({"sd_cm2": "855.3", "xmax_mm": "11.02"})
    assert d is not None and abs(d.sd_cm2 - 855.3) < 1e-9 and abs(d.xmax_mm - 11.02) < 1e-9
    # defaults must not affect the ceiling, only the reported voltage
    from corrector.excursion import boost_ceiling_db
    a = boost_ceiling_db([40.0], d, baffle_m=0.45, ref_spl_db=90.0)
    b = boost_ceiling_db([40.0], D, baffle_m=0.45, ref_spl_db=90.0)
    assert abs(float(a[0]) - float(b[0])) < 1e-9, "ceiling should need only Sd and Xmax"


def test_excursion_ceiling_replaces_the_erb_cap_in_design():
    """Wiring check: with driver data the design must boost MORE in the upper bass and
    LESS in the deep bass than the ERB default. Both directions matter."""
    from corrector import targets
    from corrector.design import design_channel
    from corrector.excursion import boost_ceiling_db
    from tests.test_design import make_room
    irs = [make_room(44.0, 10, 92), make_room(52.0, 9, 90)]
    tfn = lambda f: targets.build("Harman", f)
    base = design_channel(irs, FS, taps=8192, target_fn=tfn, max_boost_db=6.0)
    ceil = boost_ceiling_db(base.freqs, D, baffle_m=0.45, ref_spl_db=90.0,
                            max_boost_db=12.0)
    phys = design_channel(irs, FS, taps=8192, target_fn=tfn, max_boost_db=12.0,
                          excursion_ceiling_db=ceil)
    ff = np.fft.rfftfreq(1 << 16, 1.0 / FS)
    def g(c, f0):
        H = 20 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), 1 << 16)) + 1e-12)
        return float(np.interp(f0, ff, H))
    assert g(phys, 25.0) <= g(base, 25.0) + 0.1, (
        f"deep bass must not gain: {g(base,25.):.2f} -> {g(phys,25.):.2f}")
    assert g(phys, 63.0) >= g(base, 63.0) - 0.1
