"""Tests for the DRC-derived changes (see docs/from-drc.md).

Each test pins the *property* the change was made for, not the numbers it happened to
produce, so it stays meaningful when the design is tuned.
"""
from __future__ import annotations

import numpy as np
from scipy.signal import fftconvolve

from corrector import metrics
from corrector.analyze import next_pow2
from corrector.design import (Correction, _budget, _erb_half_width_s,
                              _excess_correction, design_channel,
                              match_channel_pair, refine_from_measured,
                              default_target)
from corrector.parallel import erb_weight

FS = 48000


# ---- item 2: frequency-dependent pre-echo sensitivity ----------------------


def test_erb_half_width_matches_auditory_duration():
    """tau(f) = 1/(2·ERB(f)): the analysis derivation, spot-checked."""
    for f, want_ms in ((20.0, 18.6), (100.0, 14.1), (1000.0, 3.8), (8000.0, 0.55)):
        got = float(_erb_half_width_s(f)[0]) * 1e3
        assert abs(got - want_ms) < 0.1 * want_ms, (f, got, want_ms)


def test_pre_ring_erb_is_zero_for_a_pure_delay():
    """The metric is normalised against the analysis floor, so a filter that is just a
    delay must read ~0 dB — no early energy beyond what an ideal impulse shows through
    the same auditory filters. Without the floor normalisation this read -22 dB and the
    number would have been an artefact of the analysis bandwidth, not of the filter."""
    lat = 4096
    h = np.zeros(16384)
    h[lat] = 1.0
    c = Correction(fir=h, fs=FS, taps=len(h), latency_samples=lat)
    v = metrics.pre_ring_erb_db({0: c})
    assert abs(v) < 0.5, v


def test_pre_ring_erb_penalises_treble_more_than_bass():
    """The whole point of the redefinition: equal-duration pre-ring must score far
    worse in the treble than in the bass, which the broadband `pre_ring_db` cannot
    distinguish at all."""
    lat, n = 4096, 16384
    nf = 1 << 16
    f = np.fft.rfftfreq(nf, 1.0 / FS)
    out = {}
    for label, fc in (("bass", 40.0), ("treble", 4000.0)):
        # a symmetric (zero-phase) burst at fc, 6 ms half-width, centred on the arrival
        t = (np.arange(nf) - lat) / FS
        env = np.exp(-0.5 * (t / 6e-3) ** 2)
        h = (np.cos(2 * np.pi * fc * t) * env)[:n]
        c = Correction(fir=h, fs=FS, taps=n, latency_samples=lat)
        out[label] = (metrics.pre_ring_erb_db({0: c}), metrics.pre_ring_db({0: c}))
    (erb_b, flat_b), (erb_t, flat_t) = out["bass"], out["treble"]
    # the broadband metric sees essentially the same thing for both
    assert abs(flat_b - flat_t) < 2.0, (flat_b, flat_t)
    # the auditory one separates them by a wide margin, treble worse
    assert erb_t - erb_b > 10.0, (erb_b, erb_t)


def test_erb_fdw_rule_only_ever_tightens_and_shortens_latency():
    """The `erb` rule is capped by the cycles rule, so it can never widen a window —
    and because the latency budget follows from the longest window, it must also cut
    latency rather than leaving it at the old value."""
    irs = [np.zeros(8192) for _ in range(2)]
    for i, ir in enumerate(irs):
        ir[100 + i] = 1.0
        ir[900 + 7 * i] = 0.35
    kw = dict(f_lo=20.0, f_hi=500.0, cycles_lo=3.0, cycles_hi=1.0)
    _seg_c, pre_c = _excess_correction(irs, FS, 8192, fdw_rule="cycles", **kw)
    _seg_e, pre_e = _excess_correction(irs, FS, 8192, fdw_rule="erb", **kw)
    assert pre_e < pre_c, (pre_e, pre_c)
    # 1/(2·ERB(20)) = 18.6 ms, +20% taper -> ~22 ms, against the cycles rule's 85 ms
    assert 18.0 < pre_e / FS * 1e3 < 26.0, pre_e / FS * 1e3


# ---- item 3: the tap budget must survive every post-design stage -----------


def test_tap_budget_holds_through_matching_and_refinement():
    """Every trim stage used to truncate to `c.taps + c.latency_samples` and then set
    `taps = len(fir)`, so the filter grew by one latency per stage: a 16384-tap request
    shipped at 20480, then 24576 after matching, then 4096 more per refine. The budget
    is now separate from the current length, so the ceiling is
    `budget + latency` however many stages run."""
    taps = 4096
    nfft = next_pow2(taps * 4)
    rng = np.random.default_rng(3)
    irs = {}
    for ch in (0, 1):
        ir = np.zeros(4096)
        ir[80] = 1.0
        ir[300 + 40 * ch] = 0.4
        ir += 1e-4 * rng.standard_normal(4096)
        irs[ch] = [ir]
    corrs = {ch: design_channel(v, FS, taps=taps, target_fn=default_target)
             for ch, v in irs.items()}
    ceiling = taps + corrs[0].latency_samples
    assert all(c.budget_taps == taps for c in corrs.values())
    assert all(c.taps <= ceiling for c in corrs.values()), \
        {ch: c.taps for ch, c in corrs.items()}

    matched = match_channel_pair(corrs, max_boost_db=6.0)
    assert all(c.taps <= ceiling for c in matched.values()), \
        {ch: c.taps for ch, c in matched.items()}

    # two refinement rounds, which is what the UI invites the user to do
    cur = matched
    for _ in range(2):
        achieved = {}
        for ch, c in cur.items():
            f = np.asarray(c.freqs, float)
            achieved[ch] = (f, np.asarray(c.predicted_db, float) + 0.3)
        cur = refine_from_measured(cur, achieved, default_target, max_boost_db=6.0)
        assert all(c.taps <= ceiling for c in cur.values()), \
            {ch: c.taps for ch, c in cur.items()}


def test_budget_falls_back_to_taps_for_old_profiles():
    """A profile saved before `budget_taps` existed reports 0, which must mean
    'use taps' — i.e. exactly the old behaviour, not a zero-length truncation."""
    c = Correction(fir=np.zeros(1024), fs=FS, taps=1024, latency_samples=0)
    assert _budget(c) == 1024
    assert _budget(Correction(fir=np.zeros(8), fs=FS, taps=8, latency_samples=0,
                              budget_taps=4096)) == 4096


# ---- item 4: the fit weighting has to undo the grid's own density ----------


def test_erb_weight_grid_aware_equalises_effort_per_critical_band():
    """`N·w² = const` with `N = ERB/df` is the property; check it holds on BOTH a
    linear and a log grid, which the closed form cannot do."""
    from corrector.analyze import erb_hz
    for grid in (np.linspace(20.0, 20000.0, 3000), np.geomspace(20.0, 20000.0, 3000)):
        w = erb_weight(grid, grid_aware=True)
        effort = (erb_hz(grid) / np.gradient(grid)) * w ** 2
        band = (grid >= 50) & (grid <= 16000)
        e = effort[band]
        assert e.std() / e.mean() < 0.02, (e.min(), e.max())


def test_erb_weight_closed_form_is_the_linear_grid_special_case():
    """The two forms must agree up to normalisation on a linear grid — that is what
    makes `grid_aware` a correction rather than a different idea."""
    grid = np.linspace(20.0, 20000.0, 3000)
    a = erb_weight(grid, grid_aware=False)
    b = erb_weight(grid, grid_aware=True)
    assert np.allclose(a, b, rtol=1e-9), float(np.abs(a - b).max())


# ---- item 5: microphone compensation must cancel out of an SNR -------------


class _TiltCal:
    """A magnitude-only mic calibration, in the shape design_channel expects."""

    def __init__(self, db_at_20k: float):
        self.db_at_20k = float(db_at_20k)

    def response_db(self, freqs):
        f = np.asarray(freqs, float)
        return self.db_at_20k * np.clip(np.log2(np.maximum(f, 1.0) / 20.0), 0, None) / 10.0


def test_compensated_mic_error_does_not_change_the_design():
    """A microphone error that is *exactly* described by the calibration file must not
    change the correction: measure through the tilted mic, hand over the matching cal,
    and the design should land where it would have with a flat mic.

    This is DRC v3.1.0's point. It failed before the fix because the SNR term compared
    a compensated signal against an uncompensated noise floor, so the mic's response
    entered a ratio it must cancel out of. Deliberately run at a LOW SNR, because the
    SNR term only engages below 12 dB — on a clean capture the bug is real but inert.
    """
    rng = np.random.default_rng(11)
    taps, n = 4096, 8192
    nfft = next_pow2(taps * 4)
    base = np.zeros(n)
    base[120] = 1.0
    base[700] = 0.45
    base += 0.02 * rng.standard_normal(n)          # noisy on purpose: SNR ~ 15 dB

    cal = _TiltCal(-9.0)
    f = np.fft.rfftfreq(nfft, 1.0 / FS)
    # the mic's own (magnitude-only, minimum-phase) error, applied to the measurement
    from corrector.design import _min_phase_from_mag
    mic = _min_phase_from_mag(10.0 ** (cal.response_db(f) / 20.0), nfft, 2048)
    through_mic = fftconvolve(base, mic)[:n]

    flat = design_channel([base], FS, taps=taps, target_fn=default_target)
    comp = design_channel([through_mic], FS, taps=taps, target_fn=default_target, cal=cal)

    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    band = (ff >= 60) & (ff <= 16000)

    def mag(c):
        H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
        return H - np.median(H[(ff >= 200) & (ff <= 2000)])

    d = mag(comp) - mag(flat)
    rms = float(np.sqrt(np.mean(d[band] ** 2)))
    # Not bit-identical: the mic is realised as a truncated min-phase FIR, so the
    # measurement is not the cal curve to the last dB. It must be close, though —
    # the pre-fix run of this same comparison was several dB out in the treble.
    assert rms < 1.5, rms


# ---- display consistency: the live panel and the result graph, same filter ----


def test_live_spectrum_shows_the_same_correction_as_the_result_graph():
    """The gap between the live panel's two traces IS the filter magnitude, so it must be
    smoothed exactly as the Correction Result graph smooths it. It was not: 1/6 octave in
    the POWER domain filled in modal notches, understating the correction by up to ~1.8 dB
    in 80-320 Hz, which is where correction matters most and is what a user noticed.
    """
    from corrector.analyze import smooth_variable_octave
    from corrector.monitor import corrected_bands

    fs, nf = FS, 1 << 16
    ff = np.fft.rfftfreq(nf, 1.0 / fs)
    rng = np.random.default_rng(5)
    corrs = {}
    for ch in (0, 1):
        # a filter with a genuine narrow modal cut, which is what power smoothing hides
        db = -6.0 * np.exp(-0.5 * ((np.log2(np.maximum(ff, 1e-6) / 105.0)) / 0.08) ** 2)
        fir = np.fft.irfft(10.0 ** (db / 20.0), nf)[:16384]
        corrs[ch] = Correction(fir=fir, fs=fs, taps=16384, latency_samples=0,
                               budget_taps=16384)

    fm = np.fft.rfftfreq(1 << 14, 1.0 / fs)          # the monitor's grid
    silence = np.zeros(len(fm))                      # isolate the filter's contribution
    live = np.asarray(corrected_bands(fm, silence, corrs), float)

    mags = [np.interp(fm, ff, 20.0 * np.log10(
        np.abs(np.fft.rfft(np.asarray(c.fir, float), nf)) + 1e-12)) for c in corrs.values()]
    want = smooth_variable_octave(fm, np.mean(mags, axis=0), frac_lo=12.0, frac_hi=3.0,
                                  f_hi=2000.0, domain="db")
    want = want - np.median(want[(fm >= 200) & (fm <= 2000)])

    band = (fm >= 20) & (fm <= 20000)
    assert np.abs(live - want)[band].max() < 1e-6, float(np.abs(live - want)[band].max())

    # And the reason it was wrong, stated as a property rather than a threshold: the old
    # kernel (1/6 octave, POWER domain) reports a shallower cut than the new one, because
    # power averaging inside a window is dominated by its loudest bins. Compared on the
    # same filter, so this holds regardless of how deep the test notch happens to be.
    old = smooth_variable_octave(fm, np.mean(mags, axis=0), frac_lo=6.0, frac_hi=6.0,
                                 domain="power")
    old = old - np.median(old[(fm >= 200) & (fm <= 2000)])
    lo = (fm >= 60) & (fm < 200)
    assert want[lo].min() < old[lo].min(), (want[lo].min(), old[lo].min())


# ---- visualising the phase correction ---------------------------------------


def test_excess_phase_report_shows_what_group_delay_hides():
    """The stage corrects excess phase the SEATS AGREE ON, and a single-seat group-delay
    plot cannot show that: measured on real captures it moves 31.9 -> 31.4 ms, which reads
    as "nothing happened". The report must show the reduction, and must expose coherence
    so the falloff has a visible reason.
    """
    from corrector.design import excess_phase_report
    from tests.test_design import make_room

    # five seats sharing one all-pass (coherent excess phase) plus per-seat variation
    irs = [make_room(pf, pg, allpass_f=140) for pf, pg in
           ((58, 9), (61, 8), (60, 10), (63, 7), (59, 9))]
    corr = design_channel(irs, FS, taps=8192, excess=True, excess_f_hi=500.0)

    f, before, _c = excess_phase_report(irs, FS, f_hi=1000.0, nfft=1 << 16)
    f2, after, coh = excess_phase_report(irs, FS, fir=corr.fir, f_hi=1000.0, nfft=1 << 16)
    assert np.array_equal(f, f2), "before/after must land on the same grid"
    assert len(f) > 20 and np.all(np.isfinite(before)) and np.all(np.isfinite(after))

    band = (f >= 40) & (f <= 400)                 # inside the correction's reach
    assert after[band].mean() < before[band].mean(), (before[band].mean(),
                                                      after[band].mean())
    # degrees, so bounded; coherence is a vector strength, so in [0, 1]
    assert before.max() <= 180.0001 and after.max() <= 180.0001
    assert coh.min() >= 0.0 and coh.max() <= 1.0

    # These IRs share one all-pass exactly, so the seats should agree strongly in the
    # corrected band -- that is what makes the correction legitimate rather than a
    # single-seat fit.
    assert coh[band].mean() > 0.5, coh[band].mean()


def test_residual_trim_can_express_the_ripple_it_exists_to_remove():
    """The constraint that made an audibility-derived excess-phase window unusable, and that was
    quietly limiting the shipping rule too.

    Windowing an all-pass in time cannot keep it all-pass, so the excess-phase corrector leaves
    magnitude ripple -- measured 3.4-4.5 dB rms raw and 2.3-2.8 dB after ERB smoothing, 8-10 dB
    peak-to-peak, against a ~1.2 dB audibility threshold for a broad feature. The trim after it
    exists to null that. Its clip was +/-6 dB while half-excursions reach 9, so it could not
    express the correction and left the rest in place.
    """
    import numpy as np
    from scipy.signal import fftconvolve
    from corrector.design import _TRIM_CLIP_DB, design_channel, default_target
    from tests.test_design import make_room, band_flatness

    assert _TRIM_CLIP_DB >= 12.0, f"{_TRIM_CLIP_DB} dB cannot express a 9 dB half-excursion"

    irs = [make_room(pf, pg, allpass_f=120)
           for pf, pg in ((58, 9), (61, 8), (60, 10), (63, 7), (59, 9))]
    before = float(np.mean([band_flatness(ir, default_target) for ir in irs]))

    # every window rule must now flatten the room, including the short ones: that equivalence is
    # the point. Before the clip was raised these read 0.93 / 2.05 / 1.47 against 1.24 uncorrected
    # -- two of the three made it WORSE.
    for rule in ("cycles", "erb", "audibility"):
        c = design_channel(irs, 48000, taps=16384, excess=True, excess_fdw_rule=rule)
        after = float(np.mean([band_flatness(fftconvolve(ir, c.fir), default_target)
                               for ir in irs]))
        assert after < before * 0.5, f"{rule}: {before:.2f} -> {after:.2f} dB"


def test_audibility_window_is_the_default_and_earns_it():
    """With the trim able to do its job, the audibility-derived window matches the cycles rule on
    magnitude and beats it on everything the window is chosen FOR.

    Measured on both real captures: pre_ring_erb_db 18.0/16.2 -> 8.6/8.9, latency 85.3 -> 22.3 ms,
    coherent excess phase remaining in 20-80 Hz 38/51 -> 27/31 degrees, magnitude deviation
    unchanged inside the noise band (2.682/3.471 vs 2.690/3.469). It gives up 4 degrees in
    300 Hz-1 kHz.
    """
    import inspect
    from corrector import design
    sig = inspect.signature(design.design_channel)
    assert sig.parameters["excess_fdw_rule"].default == "audibility"
    # and the alternatives stay selectable rather than being removed
    src = inspect.getsource(design._fdw)
    for rule in ("cycles", "erb", "audibility"):
        assert f'"{rule}"' in src or f"``\"{rule}\"``" in src, rule
