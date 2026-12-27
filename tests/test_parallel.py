"""Fixed-pole parallel filters.

Tests the properties that make the method worth having, and marks the one claim that
did not reproduce here so it is not mistaken for verified.
"""

import numpy as np

from corrector import algorithms as A
from corrector.parallel import (design_parallel, erb_rate, erb_rate_inv, place_poles,
                                response, stability, to_fir)
from tests.test_design import make_room

FS = 48_000


def _room_target(n=3000, seed=0):
    """A synthetic room magnitude on a log grid, and the correction it implies."""
    rng = np.random.default_rng(seed)
    f = np.geomspace(15, 20000, n)
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    irs = [np.r_[np.zeros(200), make_room(48 + 7 * k + rng.uniform(-2, 2), 8, 95)]
           for k in range(4)]
    avg = np.sqrt(np.mean([np.abs(np.fft.rfft(ir, nfft)) ** 2 for ir in irs], axis=0))
    meas = np.interp(f, ff, 20 * np.log10(avg + 1e-12))
    meas -= np.median(meas[(f >= 200) & (f <= 2000)])
    return f, np.clip(-0.9 * meas, -18, 6)


def test_erb_scale_roundtrip():
    f = np.array([50.0, 500.0, 5000.0])
    assert np.allclose(erb_rate_inv(erb_rate(f)), f, rtol=1e-6)


def test_poles_are_stable_by_construction():
    """The load-bearing claim: poles are inputs, not fit outputs, so stability cannot
    be lost and never has to be repaired."""
    p = place_poles(FS, t60_hint=0.45)
    assert p.size > 50
    assert np.all(np.abs(p) < 1.0), "every pole must be inside the unit circle"
    # Radii follow local spacing, which means BANDWIDTH is the controlled quantity,
    # not Q: constant in Hz through the modal region (set by decay time) and
    # proportional to ERB above it. Since ERB is roughly proportional to frequency at
    # high frequency, that comes out as near-constant Q there - so Q is a derived
    # quantity that rises across the modal region and then flattens, and asserting
    # "Q falls with frequency" would be wrong.
    f = np.angle(p) * FS / (2 * np.pi)
    bw = -np.log(np.abs(p)) * FS / np.pi
    modal_bw = bw[(f > 40) & (f < 240)]
    assert modal_bw.std() / modal_bw.mean() < 0.15, "modal bandwidth should be ~constant in Hz"
    from corrector.parallel import erb_hz
    hi = (f > 2000) & (f < 16000)
    ratio = bw[hi] / erb_hz(f[hi])
    assert ratio.std() / ratio.mean() < 0.35, "above Schroeder, bandwidth should track ERB"
    assert bw[f > 5000].mean() > modal_bw.mean() * 20, "and be far wider than modal"


def test_modal_region_needs_linear_spacing():
    """ERB spacing under-populates the modal region, which is the whole reason for the
    two-regime split: below the Schroeder frequency a 5 Hz mode must be inside the span
    of the basis, and ERB spacing at 100 Hz puts poles ~14 Hz apart."""
    p = place_poles(FS, t60_hint=0.45, f_schroeder=250.0)
    f = np.sort(np.angle(p) * FS / (2 * np.pi))
    modal = f[(f >= 30) & (f < 240)]
    gaps = np.diff(modal)
    assert gaps.max() < 8.0, f"modal spacing must stay near the modal bandwidth, got {gaps.max():.1f} Hz"
    # above it, spacing widens (statistical regime)
    stat = f[f > 2000]
    assert np.diff(stat).mean() > 10 * gaps.mean()


def test_design_is_one_solve_and_fits_the_target():
    f, tgt = _room_target()
    d = design_parallel(tgt, f, FS, t60_hint=0.45)
    assert d.fit_rms_db < 0.5, f"fit should track the target closely, got {d.fit_rms_db:.3f} dB"
    assert d.info["stable"] and d.info["max_radius"] < 1.0
    # and the fit is reproducible - convex problem, unique minimum, no initialisation
    d2 = design_parallel(tgt, f, FS, t60_hint=0.45)
    assert abs(d.fit_rms_db - d2.fit_rms_db) < 1e-9


def test_weights_cannot_destabilise_the_filter():
    """Even absurd numerator weights leave the poles where they were put."""
    f, tgt = _room_target()
    d = design_parallel(tgt, f, FS)
    bad = np.array(d.sos, dtype=float)
    bad[:, 0] *= 1e6                       # wreck the numerators
    st = stability(bad)
    assert st["stable"], "numerator values must not affect stability"


def test_mode_informed_placement_costs_less_for_the_same_fit():
    """Our improvement: we already identify real modal frequencies, so poles can be put
    ON them and the blind uniform grid thinned."""
    f, tgt = _room_target()
    uni = place_poles(FS, t60_hint=0.45)
    modes = [48.0, 55.0, 62.0, 69.0, 76.0, 90.0, 104.0]
    inf = place_poles(FS, t60_hint=0.45, mode_freqs=modes, thin_modal=2.5)
    d_u = design_parallel(tgt, f, FS, poles=uni)
    d_i = design_parallel(tgt, f, FS, poles=inf)
    assert inf.size < uni.size * 0.9, "mode-informed placement should need fewer sections"
    assert d_i.fit_rms_db < d_u.fit_rms_db * 1.25, (
        f"and keep a comparable fit ({d_i.fit_rms_db:.3f} vs {d_u.fit_rms_db:.3f} dB)")
    assert d_i.mac_per_sample < d_u.mac_per_sample


def test_memory_is_decoupled_from_cost_and_latency_is_zero():
    """The headline property: ~1 s of memory at a few hundred MAC/sample, and the
    impulse response starts immediately - no bulk delay to compensate."""
    f, tgt = _room_target()
    d = design_parallel(tgt, f, FS, t60_hint=0.45)
    assert d.mac_per_sample < 800, f"{d.mac_per_sample} MAC/sample"
    h = to_fir(d.sos, d.fir, FS, taps=1 << 15)
    pk = int(np.argmax(np.abs(h)))
    assert pk < 64, f"minimum phase: energy must arrive at once, peak at {pk} samples"
    # an equal-resolution linear-phase FIR would need this many taps, and half that
    # many samples of latency
    modal_bw = 2.2 / 0.45
    assert FS / modal_bw > 9000                      # ~9800 taps, ~100 ms if linear phase
    # The memory AVAILABLE is what is decoupled from cost, not the memory any given
    # fit uses: this correction target is broadly smooth, so the fitted filter decays
    # in ~10 ms even though the basis could ring for ~0.5 s. Assert the capability,
    # which is the property the pole radii buy.
    r_max = d.info["max_radius"]
    implied_t60 = 6.908 / (-FS * np.log(min(r_max, 1 - 1e-12)))
    assert implied_t60 > 0.3, f"basis should afford long memory, got T60 {implied_t60:.2f} s"
    assert d.mac_per_sample < FS * implied_t60 / 20, (
        "and do it for far less than an equal-memory FIR would cost")


def test_registered_as_an_experimental_realization():
    ids = {v.variant: v for v in A.variants("realization")}
    assert "parallel-fixed-pole" in ids and ids["parallel-fixed-pole"].experimental
    assert "fir-minphase" in ids and not ids["fir-minphase"].experimental
    assert "Bank" in ids["parallel-fixed-pole"].basis


def test_multiposition_fit_runs_but_is_not_yet_a_win():
    """UNVERIFIED. The source method claims fitting all positions jointly is better than
    correcting their power average, and that it declines to boost nulls unprompted. On
    this synthetic set it did neither - it boosted hard and generalised worse. The most
    likely reason is that these synthetic positions share too much null structure for
    the self-regularisation to appear, so the claim needs real multi-position captures
    to test. Asserting only that it produces a stable filter, so the code path stays
    exercised without implying the benefit."""
    f, _ = _room_target()
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    H = []
    for k in range(3):
        ir = np.r_[np.zeros(200), make_room(50 + 8 * k, 8, 95)]
        S = np.fft.rfft(ir, nfft)
        H.append(np.interp(f, ff, S.real) + 1j * np.interp(f, ff, S.imag))
    tilt = np.where(f < 200, 0.0, -0.8 * np.log2(np.maximum(f, 200) / 200))
    d = design_parallel(None, f, FS, responses=H, desired=10 ** (tilt / 20))
    assert d.info["multiposition"] and d.info["stable"]


def test_boost_ceiling_protects_the_sub_bass():
    from corrector.parallel import boost_ceiling
    f = np.array([15.0, 20.0, 35.0, 100.0, 1000.0])
    c = boost_ceiling(f, max_boost_db=6.0, protect_f=35.0)
    assert c[-1] == 6.0 and c[3] == 6.0, "full allowance in band"
    assert c[0] == 0.0, "no boost an octave below protect_f"
    assert 0.0 < c[1] < 6.0, "and a taper between"


def test_guarded_target_declines_what_the_speaker_cannot_do():
    """The target must follow a rolloff rather than trying to invert it, and must not
    take boosts at full resolution."""
    from corrector.parallel import build_target_db
    from corrector import targets
    f = np.geomspace(15, 20000, 1500)
    # a speaker down 20 dB at 25 Hz and 20 dB at 16 kHz
    meas = np.zeros_like(f)
    meas[f < 60] = -20 * (1 - (f[f < 60] - 15) / 45)
    meas[f > 8000] = -20 * (f[f > 8000] - 8000) / 12000
    # plus one very narrow deep null
    meas -= 15.0 * np.exp(-((f - 120) / 1.5) ** 2)
    t = build_target_db(meas, f, targets.target_fn("Harman"), max_boost_db=6.0,
                        protect_f=35.0)
    assert t.max() <= 6.01, f"ceiling must hold, got {t.max():.2f} dB"
    assert t[f < 22].max() < 1.0, "must not demand boost below the excursion taper"
    k = np.argmin(np.abs(f - 120))
    assert t[k] < 4.0, "a 1.5 Hz-wide null must not attract a full-resolution boost"


def test_gain_cap_beats_scaling_the_whole_target_back():
    """The improvement: penalise the response only where it exceeds the ceiling, rather
    than giving up correction everywhere to fix an overshoot in one band."""
    from corrector.parallel import (design_matrix, fit_weights, fit_weights_capped,
                                    boost_ceiling, erb_weight, place_poles, response,
                                    to_sos, _min_phase_spectrum)
    f, tgt_db = _room_target()
    poles = place_poles(FS, t60_hint=0.45)
    Phi = design_matrix(poles, f, FS)
    tgt = _min_phase_spectrum(10.0 ** (tgt_db / 20.0))
    ceil = boost_ceiling(f, 6.0, 35.0) + 0.5
    w = erb_weight(f)
    free = fit_weights(Phi, tgt, w)
    capped = fit_weights_capped(Phi, tgt, w, ceiling_db=ceil)
    pk = lambda c: float(20 * np.log10(np.abs(Phi @ c).max() + 1e-12))
    assert pk(capped) < pk(free) + 0.01
    assert pk(capped) < 8.0, f"cap should bring the realised peak near the ceiling, got {pk(capped):.1f}"
    # and it should not simply have turned the correction off
    rms = lambda c: float(np.std(20 * np.log10(np.abs(Phi @ c) + 1e-12)))
    assert rms(capped) > 0.4 * rms(free), "capping must not flatten the correction away"


def test_guarded_design_is_stable_and_bounded():
    from corrector.parallel import design_correction, response
    from corrector import targets
    f, _ = _room_target()
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    ir = np.r_[np.zeros(200), make_room(52, 8, 95)]
    meas = np.interp(f, ff, 20 * np.log10(np.abs(np.fft.rfft(ir, nfft)) + 1e-12))
    meas -= np.median(meas[(f >= 200) & (f <= 2000)])
    d = design_correction(meas, f, FS, targets.target_fn("Harman"), max_boost_db=6.0)
    assert d.info["stable"] and d.info["guarded"]
    assert d.info["peak_boost_db"] < 8.0, f"{d.info['peak_boost_db']:.2f} dB"
    assert d.mac_per_sample < 800


def test_phase_correction_works_and_has_a_cliff():
    """Phase correction IS available in this basis - the obstacle was never the poles,
    it was causality, and a latency budget pays for it. But it is a trade against
    magnitude accuracy, and past a certain strength the basis cannot realise the
    requested phase within the budget and the fit degrades instead. Both halves are
    asserted, because shipping only the first would be misleading."""
    from corrector import targets
    from corrector.parallel import (design_correction_phase, group_delay_budget,
                                    measured_excess_phase, phase_from_budget, response)
    f = np.geomspace(15, 20000, 1500)
    rng = np.random.default_rng(3)
    irs = [np.r_[np.zeros(200), make_room(52 + 5 * k + rng.uniform(-2, 2), 8, 95)]
           for k in range(3)]
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    avg = np.sqrt(np.mean([np.abs(np.fft.rfft(ir, nfft)) ** 2 for ir in irs], axis=0))
    meas = np.interp(f, ff, 20 * np.log10(avg + 1e-12))
    meas -= np.median(meas[(f >= 200) & (f <= 2000)])
    ph, coh = measured_excess_phase(irs, FS, f)
    band = (f >= 40) & (f <= 500)
    w = 2 * np.pi * f
    tau = group_delay_budget(f, reflections_ms=[5.0])
    bp = phase_from_budget(f, tau)
    room = float(np.std((np.gradient(ph * coh, w) * 1e3)[band]))

    def spread(strength):
        d = design_correction_phase(meas, f, FS, targets.target_fn("Harman"), irs,
                                    phase_strength=strength, reflections_ms=[5.0],
                                    max_boost_db=6.0)
        H = response(d.sos, d.fir, f, FS)
        resid = (ph + np.unwrap(np.angle(H)) - bp) * coh
        return float(np.std((np.gradient(resid, w) * 1e3)[band])), d

    off, d_off = spread(0.0)
    mid, d_mid = spread(0.4)
    assert mid < off * 0.95, f"phase correction should reduce excess GD ({mid:.1f} vs {off:.1f} ms)"
    assert room > 0, "sanity: the synthetic room has excess phase to correct"
    # the trade: magnitude fit is worse than magnitude-only, which is the honest cost
    assert d_mid.fit_rms_db > d_off.fit_rms_db
    # the budget is real and frequency-dependent: generous in the bass, tight up high
    assert d_mid.info["budget_lf_ms"] > 5 * d_mid.info["budget_hf_ms"]
    assert d_mid.info["phase_corrected"] and d_mid.info["stable"]
    # and it must stay inside the boost ceiling like every other path
    assert d_mid.info["peak_boost_db"] < 8.0


def test_min_phase_spectrum_on_log_grid_matches_causal_hilbert():
    """Cepstral folding must run on a linear frequency grid, not a log grid.

    Running FFT cepstrum directly on `geomspace(15, 20000, 3000)` computes the
    Hilbert transform wrt log(f) rather than ω, producing a non-causal phase
    target that wastes fixed-pole degrees of freedom. Passing `(freqs, fs)`
    must materially tighten the causal fit.
    """
    from corrector.parallel import (_min_phase_spectrum, design_matrix,
                                    erb_weight, fit_weights, place_poles,
                                    response, to_sos)
    f, tgt_db = _room_target()
    mag = 10.0 ** (tgt_db / 20.0)
    poles = place_poles(FS, t60_hint=0.45)
    Phi = design_matrix(poles, f, FS)
    w = erb_weight(f)
    band = (f >= 25) & (f <= 16000)

    def fit_err(tgt):
        coef = fit_weights(Phi, tgt, w)
        sos, fir_t = to_sos(poles, coef)
        ach = response(sos, fir_t, f, FS)
        err = 20 * np.log10(np.abs(ach[band]) + 1e-12) - tgt_db[band]
        return float(np.sqrt(np.mean(err ** 2)))

    err_warped = fit_err(_min_phase_spectrum(mag))
    err_linear = fit_err(_min_phase_spectrum(mag, freqs=f, fs=FS))
    assert err_linear < err_warped * 0.5, (
        f"linear-grid minimum-phase should cut fit error >2x "
        f"({err_linear:.4f} vs {err_warped:.4f} dB)")


def test_parallel_lf_effort_reduces_excursion():
    """LF excursion penalty lowers sub-bass displacement cost while keeping latency zero."""
    from corrector import metrics as M, targets
    from corrector.parallel import design_channel_parallel

    tfn = targets.target_fn("Harman")
    irs = [np.r_[np.zeros(200), make_room(42 + 8 * k, 14, 92)] for k in range(3)]
    c_free = design_channel_parallel(irs, FS, target_fn=tfn, taps=8192,
                                     max_boost_db=6.0, lf_effort=0.0)
    c_reg = design_channel_parallel(irs, FS, target_fn=tfn, taps=8192,
                                    max_boost_db=6.0, lf_effort=1.0)
    e_free = M.excursion_effort({0: c_free})
    e_reg = M.excursion_effort({0: c_reg})
    assert e_reg < e_free, f"lf_effort should lower excursion ({e_reg:.2e} vs {e_free:.2e})"
    assert c_reg.latency_samples == 0


def test_parallel_respects_weights_prefilter_sos_and_no_boost_mask():
    """design_channel_parallel must honour seat weights, CAP prefilter_sos, and no_boost_mask."""
    from scipy.signal import iirpeak
    from corrector import targets
    from corrector.parallel import design_channel_parallel

    tfn = targets.target_fn("Harman")
    irs = [np.r_[np.zeros(200), make_room(45, 10, 92)],
           np.r_[np.zeros(200), make_room(85, 10, 92)]]

    # 1. Weights must change the designed filter
    c_eq = design_channel_parallel(irs, FS, target_fn=tfn, taps=4096, weights=[1.0, 1.0])
    c_wt = design_channel_parallel(irs, FS, target_fn=tfn, taps=4096, weights=[5.0, 1.0])
    assert not np.allclose(c_eq.fir, c_wt.fir, atol=1e-4), "weights were ignored"

    # 2. no_boost_mask must suppress boost in the masked band
    nfft = 1 << 16
    fr = np.fft.rfftfreq(nfft, 1.0 / FS)
    mask = (fr >= 50.0) & (fr <= 70.0)
    c_masked = design_channel_parallel(irs, FS, target_fn=tfn, taps=4096,
                                       no_boost_mask=mask)
    H_db = 20.0 * np.log10(np.abs(np.fft.rfft(c_masked.fir, nfft)) + 1e-12)
    assert float(H_db[mask].max()) <= 0.5, (
        f"no_boost_mask breached: {H_db[mask].max():.2f} dB")

    # 3. prefilter_sos must run cleanly and report against the raw room
    b, a = iirpeak(60.0 / (FS / 2), 10.0)
    sos = np.array([[b[0], b[1], b[2], a[0], a[1], a[2]]])
    c_cap = design_channel_parallel(irs, FS, target_fn=tfn, taps=4096, prefilter_sos=sos)
    assert np.all(np.isfinite(c_cap.fir)) and np.all(np.isfinite(c_cap.predicted_db))


def test_parallel_phase_honours_excursion_ceiling():
    """design_correction_phase must enforce excursion_ceiling_db, not ignore it."""
    from corrector import targets
    from corrector.parallel import design_correction_phase

    f = np.geomspace(15, 20000, 1500)
    irs = [np.r_[np.zeros(200), make_room(55, 10, 94)]]
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    meas = np.interp(f, ff, 20 * np.log10(np.abs(np.fft.rfft(irs[0], nfft)) + 1e-12))
    meas -= np.median(meas[(f >= 200) & (f <= 2000)])
    tight_ceil = np.full_like(f, 2.0)
    d = design_correction_phase(meas, f, FS, targets.target_fn("Harman"), irs,
                                phase_strength=0.3, reflections_ms=[5.0],
                                max_boost_db=6.0, excursion_ceiling_db=tight_ceil)
    assert d.info["peak_boost_db"] <= 2.25, (
        f"excursion_ceiling_db ignored in phase design: peak {d.info['peak_boost_db']:.2f} dB")


def test_asymmetric_peak_weight_reduces_positive_overshoot():
    """Bücklein (1981): peak_weight > 1 steers the convex fit away from residual peaks."""
    from corrector.parallel import (_min_phase_spectrum, design_matrix,
                                    erb_weight, fit_weights_capped, place_poles)
    f, tgt_db = _room_target()
    # Sparse pole bank so the fit has genuine residual trade-offs
    poles = place_poles(FS, t60_hint=0.35, thin_modal=2.5)
    Phi = design_matrix(poles, f, FS)
    tgt = _min_phase_spectrum(10.0 ** (tgt_db / 20.0), freqs=f, fs=FS)
    w = erb_weight(f)
    c_sym = fit_weights_capped(Phi, tgt, w, freqs=f, peak_weight=1.0, tilt_weight=0.0)
    c_asy = fit_weights_capped(Phi, tgt, w, freqs=f, peak_weight=2.0, tilt_weight=0.0)
    band = (f >= 40) & (f <= 12000)
    pos_sym = float(np.mean(np.maximum(20 * np.log10(np.abs(Phi @ c_sym)[band] + 1e-12) - tgt_db[band], 0.0)))
    pos_asy = float(np.mean(np.maximum(20 * np.log10(np.abs(Phi @ c_asy)[band] + 1e-12) - tgt_db[band], 0.0)))
    assert pos_asy < pos_sym, (
        f"asymmetric peak weighting should reduce positive overshoot ({pos_asy:.4f} vs {pos_sym:.4f} dB)")


def test_precedence_window_rejects_late_echo_above_schroeder():
    """Precedence (Haas) window excludes late reverberation above Schroeder while keeping bass."""
    from corrector.directfield import precedence_window_mag
    nfft = 1 << 15
    ir_clean = np.zeros(8192)
    ir_clean[200] = 1.0
    ir_echo = ir_clean.copy()
    ir_echo[200 + int(0.060 * FS)] = 0.5          # 60 ms late reflection (past 30 ms Haas window)
    f = np.fft.rfftfreq(nfft, 1.0 / FS)
    m_clean = 20 * np.log10(precedence_window_mag(ir_clean, FS, nfft) + 1e-12)
    m_echo = 20 * np.log10(precedence_window_mag(ir_echo, FS, nfft) + 1e-12)
    hf = (f >= 1000.0) & (f <= 12000.0)
    assert float(np.max(np.abs(m_echo[hf] - m_clean[hf]))) < 0.05, (
        "60 ms late reflection leaked through precedence window at HF")
