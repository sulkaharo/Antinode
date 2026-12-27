"""Direct-sound correction: separating the first arrival from the reflected field."""
import numpy as np

from corrector import targets
from corrector.analyze import next_pow2
from corrector.directfield import (BLEND_HI_HZ, BLEND_LO_HZ, blend_weight,
                                   blended_source_db, design_channel_directfield,
                                   direct_and_total_db, direct_magnitude)
from tests.test_design import make_room

FS = 48_000


def test_blend_uses_steady_state_low_and_direct_high():
    f = np.array([50.0, BLEND_LO_HZ, 500.0, BLEND_HI_HZ, 5000.0])
    w = blend_weight(f)
    assert w[0] == 0.0, "below the transition the direct sound cannot be windowed out"
    assert w[-1] == 1.0
    assert np.all(np.diff(w) >= -1e-12), "blend must be monotonic"


def test_direct_window_excludes_a_late_reflection():
    """The whole premise. A reflection arriving after the window must not appear in the
    direct magnitude, while the full-length response obviously contains it."""
    nfft = next_pow2(16384 * 4)
    ir = np.zeros(FS // 4)
    ir[100] = 1.0
    ir[100 + int(0.020 * FS)] = 0.7          # 20 ms later: well outside a 3.5 ms window
    d = 20 * np.log10(direct_magnitude(ir, FS, nfft) + 1e-12)
    t = 20 * np.log10(np.abs(np.fft.rfft(ir, nfft)) + 1e-12)
    # a single reflection makes deep comb notches in the total and none in the direct
    band = slice(int(0.05 * len(d)), int(0.5 * len(d)))
    assert np.ptp(t[band]) > 12.0, "control: the total should show strong comb structure"
    assert np.ptp(d[band]) < 3.0, (
        f"direct window still contains the reflection: {np.ptp(d[band]):.1f} dB ripple")


def test_direct_and_total_differ_once_reflections_exist():
    """If these were equal the approach would be pointless — it would mean the
    steady-state response already IS the direct sound.

    Note the fixture: `make_room` models modal behaviour only and is flat above 1 kHz
    with no reflections, so direct and total are identical in it *by construction*
    (measured: 0.004 dB apart). That is a property of the fixture, not of rooms — real
    captures differ by 1.31 dB RMS above 800 Hz. So the reflections have to be added
    explicitly here, at the delays a real room would produce.
    """
    nfft = next_pow2(16384 * 4)
    rng = np.random.default_rng(3)
    irs = []
    for k in range(3):
        ir = np.zeros(FS // 4)
        ir[200] = 1.0
        for delay_ms, amp in ((6.5 + 0.7 * k, 0.5), (11.0 + 0.9 * k, -0.35),
                              (17.0 + 1.1 * k, 0.25)):
            ir[200 + int(delay_ms * 1e-3 * FS)] += amp
        ir += 1e-4 * rng.normal(size=ir.size)
        irs.append(ir)
    f, d, t = direct_and_total_db(irs, FS, nfft)
    b = (f >= 1000) & (f <= 12000)
    d = d - np.median(d[b])
    t = t - np.median(t[b])
    rms = float(np.sqrt(np.mean((d[b] - t[b]) ** 2)))
    assert rms > 1.0, f"only {rms:.2f} dB between direct and steady state"


def test_level_offset_between_windows_is_removed_before_blending():
    """A 3.5 ms window excludes the reflected energy, several dB in a real room. If that
    offset survived into the blend it would appear as a step at the crossover and the
    filter would faithfully correct a measurement artifact."""
    nfft = next_pow2(16384 * 4)
    irs = [make_room(48 + 5 * k, 9, 90) for k in range(3)]
    f, blend, d, t = blended_source_db(irs, FS, nfft)
    lo = (f >= 150) & (f <= 250)             # steady-state side of the crossover
    hi = (f >= 900) & (f <= 1500)            # direct side
    step = abs(float(np.median(blend[hi])) - float(np.median(blend[lo])))
    assert step < 8.0, f"discontinuity of {step:.1f} dB across the blend"


def test_reports_against_the_real_room_not_the_surrogate():
    """The design works against a synthetic surrogate IR, but measured_db and
    predicted_db must describe the room the user actually has or every graph and every
    metric would be scoring a fiction."""
    irs = [make_room(44 + 7 * k, 9, 91) for k in range(3)]
    tfn = lambda f: targets.build("Harman", f)
    c = design_channel_directfield(irs, FS, target_fn=tfn, taps=8192, max_boost_db=6.0)
    from corrector.design import design_channel
    ref = design_channel(irs, FS, taps=8192, target_fn=tfn, max_boost_db=6.0)
    assert np.allclose(np.asarray(c.freqs), np.asarray(ref.freqs))
    assert np.allclose(np.asarray(c.measured_db), np.asarray(ref.measured_db), atol=1e-6), \
        "measured_db must come from the real IRs, not the surrogate"
    for attr in ("direct_db", "total_db", "blend_db", "direct_freqs"):
        assert hasattr(c, attr), f"missing {attr} for the UI and metrics"


def test_objective_and_realization_are_independent():
    """Conflating them was the first mistake here: comparing 'direct-field' against
    'parallel' measured a new objective fitted by the old method against the old
    objective fitted by the better one, so neither effect was attributable."""
    irs = [make_room(46 + 6 * k, 9, 92) for k in range(3)]
    tfn = lambda f: targets.build("Harman", f)
    a = design_channel_directfield(irs, FS, target_fn=tfn, taps=8192,
                                   max_boost_db=6.0, realization="fir")
    b = design_channel_directfield(irs, FS, target_fn=tfn, taps=8192,
                                   max_boost_db=6.0, realization="parallel")
    assert len(a.fir) > 0 and len(b.fir) > 0
    assert not np.allclose(a.fir[:4096], b.fir[:4096]), \
        "the two realizations produced the same filter — the switch is not wired"
