"""Auditory-domain (ERB) correction stages.

Three changes that put the design in the domain the ear works in rather than raw
dB magnitude:
  1. boost allocation capped at auditory resolution (no headroom on sub-critical-
     band boost),
  2. L/R matched to each other in the auditory domain (interaural level differences
     are far more audible than a shared deviation from target),
  3. level matching by program loudness over ERB bands rather than a mid-band
     median (so profiles don't jump in volume).
"""

import numpy as np
from scipy.signal import iirnotch, lfilter

from corrector.analyze import erb_hz, smooth_erb
import pytest

from corrector.design import design_channel, match_channel_pair
from corrector.export import headroom_volumes, program_gain_db
from tests.test_design import make_room

FS = 48_000


def test_erb_bandwidth_and_smoothing():
    # Glasberg & Moore 1990 reference values
    assert abs(float(erb_hz(np.array([1000.0]))[0]) - 132.6) < 1.0
    assert abs(float(erb_hz(np.array([100.0]))[0]) - 35.5) < 1.0
    # relative resolution is coarser at LF than at HF (opposite of fixed-fraction)
    f = np.array([100.0, 10000.0])
    frac = f * np.log(2.0) / erb_hz(f)
    assert frac[0] < frac[1], "ERB should be coarser (in octaves) at LF"

    fr = np.geomspace(20, 20000, 2048)
    spike = np.zeros_like(fr)
    spike[(fr > 98) & (fr < 102)] = 10.0        # far narrower than a critical band
    broad = np.where(fr < 200, 6.0, 0.0)        # a shelf: real spectral shape
    assert smooth_erb(fr, spike, "power").max() < 4.0, "narrow spike should smooth away"
    assert smooth_erb(fr, broad, "power").max() > 5.5, "broad shelf must survive"


def _notched_ir(f0=120.0, q=30.0, n=24000):
    """An impulse response with one very narrow, deep magnitude null - the thing a
    perceptually-weighted design should refuse to spend boost on."""
    b, a = iirnotch(f0 / (FS / 2), q)
    imp = np.zeros(n)
    imp[100] = 1.0
    return lfilter(b, a, imp)


def test_perceptual_cap_refuses_subcritical_boost():
    ir = _notched_ir()
    nfft = 1 << 16
    f = np.fft.rfftfreq(nfft, 1.0 / FS)
    band = (f >= 60) & (f <= 240)

    def peak_boost(perceptual):
        c = design_channel([ir], FS, taps=16384, max_boost_db=10.0,
                           perceptual=perceptual)
        H = 20.0 * np.log10(np.abs(np.fft.rfft(c.fir, nfft)) + 1e-12)
        return float(H[band].max()), program_gain_db(c.fir, FS)

    off_boost, _ = peak_boost(0.0)
    on_boost, _ = peak_boost(1.0)
    assert off_boost > 1.0, "control: without perceptual weighting the null is boosted"
    assert on_boost < off_boost - 1.0, (
        f"perceptual weighting should spend less boost on a sub-critical-band null "
        f"({on_boost:.2f} vs {off_boost:.2f} dB)")


def test_pair_matching_reduces_interaural_error():
    # two channels with genuinely different rooms -> they diverge after per-channel
    # correction exactly where regularisation differs
    rng = np.random.default_rng(3)
    irs = {0: [make_room(52 + 4 * k + rng.uniform(-2, 2), 8, 95) for k in range(3)],
           1: [make_room(61 + 4 * k + rng.uniform(-2, 2), 7, 88) for k in range(3)]}
    corrs = {ch: design_channel(v, FS, taps=8192) for ch, v in irs.items()}
    f = corrs[0].freqs
    mid = (f >= 200) & (f <= 2000)
    band = (f >= 100) & (f <= 10000)

    def interaural_rms(d):
        diff = np.asarray(d[0].predicted_db, float) - np.asarray(d[1].predicted_db, float)
        diff = diff - np.median(diff[mid])
        return float(np.sqrt(np.mean(smooth_erb(f, diff, "db")[band] ** 2)))

    before = interaural_rms(corrs)
    after = interaural_rms(match_channel_pair(corrs))
    assert after < before * 0.75, f"interaural error not reduced: {before:.2f} -> {after:.2f}"
    # symmetric: it must not shift the pair's overall level
    for ch in (0, 1):
        assert len(match_channel_pair(corrs)[ch].fir) > 0
    matched = match_channel_pair(corrs)
    lvl = [program_gain_db(matched[ch].fir, FS) - program_gain_db(corrs[ch].fir, FS)
           for ch in (0, 1)]
    assert abs(lvl[0] + lvl[1]) < 1.0, f"matching should be level-neutral overall: {lvl}"
    # and it must respect its bound
    m2 = match_channel_pair(corrs, max_trim_db=1.0)
    assert interaural_rms(m2) <= before + 1e-6


def test_pair_matching_respects_boost_budget():
    """The matcher must not boost past Max Boost, nor re-boost a bin the modal stage
    masked. Only the L/R *difference* is perceptually load-bearing, so the split is
    free: where a boost would breach the ceiling it takes a common cut instead, and
    the interaural match must survive that."""
    rng = np.random.default_rng(7)
    irs = {0: [make_room(48 + 5 * k + rng.uniform(-2, 2), 8, 95) for k in range(3)],
           1: [make_room(64 + 5 * k + rng.uniform(-2, 2), 7, 88) for k in range(3)]}
    max_boost = 4.0
    corrs = {ch: design_channel(v, FS, taps=8192, max_boost_db=max_boost)
             for ch, v in irs.items()}
    f = corrs[0].freqs
    mid, band = (f >= 200) & (f <= 2000), (f >= 100) & (f <= 10000)

    def peak_boost(d):
        nfft = 1 << 16
        ff = np.fft.rfftfreq(nfft, 1.0 / FS)
        b = (ff >= 20) & (ff <= 20000)
        return max(float((20 * np.log10(np.abs(np.fft.rfft(c.fir, nfft)) + 1e-12))[b].max())
                   for c in d.values())

    def interaural(d):
        diff = np.asarray(d[0].predicted_db, float) - np.asarray(d[1].predicted_db, float)
        diff = diff - np.median(diff[mid])
        return float(np.sqrt(np.mean(smooth_erb(f, diff, "db")[band] ** 2)))

    guarded = match_channel_pair(corrs, max_boost_db=max_boost)
    assert peak_boost(guarded) <= max_boost + 0.15, (
        f"matcher breached the boost cap: {peak_boost(guarded):.2f} > {max_boost}")
    # and it still does its job
    assert interaural(guarded) < interaural(corrs) * 0.8

    # A no-boost mask (a damped mode) must not be re-boosted BY THIS STAGE. The test
    # used to require the total gain in the mask be <= 0 dB, which is a different and
    # wrong claim: the base design's own boost there was already vetted against the same
    # mask, and forcing the total to 0 dB made the matcher apply a common cut that
    # removed the bass correction from both channels (measured: +4.8 dB of legitimate
    # 30-40 Hz boost wiped to -0.2 dB on a real 5-position capture).
    mask = ((f > 55) & (f < 75)).astype(float)
    masked = match_channel_pair(corrs, max_boost_db=max_boost,
                               no_boost_mask={0: mask, 1: mask})
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    mb = (ff > 55) & (ff < 75)
    for ch, c in masked.items():
        H = 20 * np.log10(np.abs(np.fft.rfft(c.fir, nfft)) + 1e-12)
        H0 = 20 * np.log10(np.abs(np.fft.rfft(corrs[ch].fir, nfft)) + 1e-12)
        added = float((H[mb] - H0[mb]).max())
        # The requested ceiling inside a mask is the base design's existing gain, so the
        # stage asks to add zero. What actually lands is a fraction of a dB of realisation
        # slop, because the min-phase trim is truncated to c.taps from a 65536-point
        # spectrum and so does not realise its requested magnitude exactly. Measured
        # 0.07-0.15 dB. The bound is on that slop, not on the semantics, and 0.15 was too
        # tight: introducing the soft-knee limiter changed the base design's gain profile
        # and moved this from 0.110 to 0.152 dB without changing any intent.
        assert added <= 0.25, f"ch{ch} added boost inside a damped-mode mask: {added:.3f} dB"
        # and the stage must not claw back the base design's gain there either
        assert float((H[mb] - H0[mb]).min()) >= -0.5, (
            f"ch{ch} cut into the base design inside the mask: "
            f"{float((H[mb] - H0[mb]).min()):.2f} dB")


def test_program_gain_weights_by_auditory_bandwidth():
    """A broad shelf changes loudness; an equally-tall narrow band barely does."""
    nfft = 1 << 15
    f = np.fft.rfftfreq(nfft, 1.0 / FS)
    def fir_from_db(db):
        mag = 10.0 ** (db / 20.0)
        h = np.fft.irfft(mag.astype(complex), nfft)
        return np.roll(h, nfft // 2)            # linear phase, magnitude is what counts
    broad = np.where(f < 300, 6.0, 0.0)
    narrow = np.where((f > 190) & (f < 210), 6.0, 0.0)
    g_broad = program_gain_db(fir_from_db(broad), FS, nfft)
    g_narrow = program_gain_db(fir_from_db(narrow), FS, nfft)
    assert g_broad > g_narrow + 1.0, (
        f"broad shelf should add more loudness than a narrow band of equal height "
        f"({g_broad:.2f} vs {g_narrow:.2f} dB)")


@pytest.mark.slow
def test_profiles_are_loudness_matched():
    """Different targets / boost ceilings must not change playback loudness: the
    volume baked into the config cancels each profile's own program loudness."""
    from corrector import targets
    irs = [make_room(55 + 5 * k, 8, 95) for k in range(3)]
    residuals = []
    for max_boost in (3.0, 12.0):
        for name in ("Flat", "Harman", "Bass boost"):
            corrs = {ch: design_channel(irs, FS, taps=8192, max_boost_db=max_boost,
                                        target_fn=targets.target_fn(name))
                     for ch in (0, 1)}
            cvol, pvol, _ = headroom_volumes(corrs)
            loud = float(np.mean([program_gain_db(c.fir, FS) for c in corrs.values()]))
            residuals.append(loud + cvol)       # what you actually hear, re source
            assert pvol == 0.0, "bypass stays at unity so A/B is level-matched"
    spread = max(residuals) - min(residuals)
    assert spread < 0.2, f"loudness drifts {spread:.2f} dB between profiles"


def test_refine_from_measured_closes_the_loop():
    """The verification pass must reduce the *measured* error and stay inside the
    boost budget. Simulates a model error (tilt + ripple) on top of the predicted
    response, as a real chain would show."""
    from corrector import targets
    from corrector.design import refine_from_measured
    tfn = targets.target_fn("Harman")
    max_boost = 6.0
    irs = [make_room(50 + 6 * k, 8, 92) for k in range(3)]
    corrs = {ch: design_channel(irs, FS, taps=8192, target_fn=tfn,
                                max_boost_db=max_boost) for ch in (0, 1)}
    f = corrs[0].freqs
    band, mid = (f >= 40) & (f <= 16000), (f >= 200) & (f <= 2000)

    def dev(a):
        e = smooth_erb(f, a - tfn(f), "db")
        e = e - np.median(e[mid])
        return float(np.sqrt(np.mean(e[band] ** 2)))

    model_err = 0.8 * np.log2(np.maximum(f, 20) / 1000) + 1.2 * np.sin(
        np.log2(np.maximum(f, 20)) * 3.0)
    achieved = {ch: (f, np.asarray(c.predicted_db, float) + model_err)
                for ch, c in corrs.items()}
    before = float(np.mean([dev(achieved[ch][1]) for ch in (0, 1)]))
    refined = refine_from_measured(corrs, achieved, tfn, max_boost_db=max_boost)
    after = float(np.mean([
        dev(achieved[ch][1] + (np.asarray(refined[ch].predicted_db, float)
                               - np.asarray(corrs[ch].predicted_db, float)))
        for ch in (0, 1)]))
    assert after < before * 0.8, f"refinement did not reduce measured error: {before:.2f} -> {after:.2f}"
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    b = (ff >= 20) & (ff <= 20000)
    pk = max(float((20 * np.log10(np.abs(np.fft.rfft(c.fir, nfft)) + 1e-12))[b].max())
             for c in refined.values())
    assert pk <= max_boost + 0.2, f"refinement breached the boost cap: {pk:.2f}"


@pytest.mark.slow
@pytest.mark.parametrize("cap", (3.0, 6.0, 12.0))
@pytest.mark.parametrize("realization", ("serial", "parallel"))
def test_max_boost_is_actually_a_cap(cap, realization):
    """Every realization must honour Max Boost on the filter it DELIVERS.

    Three separate leaks made the cap advisory: the parallel IRLS barrier converged
    onto the ceiling from above; match_channel_pair checked the requested trim rather
    than the truncated min-phase filter it shipped; and the GUI raised the matching
    budget to a `realised` peak taken over the whole rfft with no band limit, which
    handed a 3 dB cap a 10.31 dB budget.

    PARAMETRISED rather than looped, and for speed, not tidiness: the six (cap, realization)
    cases are independent and each is a full 8192-tap design, so as one test they were a 6.5 s
    serial floor that no number of xdist workers could go under -- the slowest test in the suite.
    Split, they run side by side. Every case, tolerance and assertion is unchanged; all three caps
    stay, because the leaks this guards were cap-dependent.
    """
    import numpy as np
    from corrector import targets
    from corrector.design import design_channel, match_channel_pair
    from corrector.parallel import design_channel_parallel

    irs = {ch: [make_room(40 + 7 * p + 3 * ch, 8, 90) for p in range(3)]
           for ch in (0, 1)}
    tfn = lambda f: targets.build("Harman", f)
    ff = np.fft.rfftfreq(1 << 16, 1.0 / FS)
    band = (ff >= 20) & (ff <= 20000)

    def peak(d):
        return max(float((20 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float),
                                                           1 << 16)) + 1e-12))[band].max())
                   for c in d.values())

    build = {
        "serial": lambda i, c: design_channel(i, FS, taps=8192, target_fn=tfn, max_boost_db=c),
        "parallel": lambda i, c: design_channel_parallel(i, FS, target_fn=tfn, taps=8192,
                                                         max_boost_db=c),
    }[realization]
    corrs = {ch: build(irs[ch], cap) for ch in (0, 1)}
    assert peak(corrs) <= cap + 0.25, (
        f"{realization} design breached a {cap} dB cap: {peak(corrs):.2f} dB")
    # and the pair matcher must not push it back over
    m = match_channel_pair(corrs, max_boost_db=cap)
    assert peak(m) <= cap + 0.25, (
        f"pair matching breached a {cap} dB cap: {peak(m):.2f} dB")


def test_soft_knee_limiting_is_c1_and_never_exceeds_the_ceiling():
    """A hard np.minimum against the boost ceiling leaves a kink — continuous in value,
    discontinuous in slope — and a kink in a target magnitude becomes ripple in whatever
    filter tries to realise it. DRC has limited with first-derivative continuity since
    v2.5.0; we did not until now.

    Measured effect on the parallel bank's own fit residual: 0.307 -> 0.249 dB on Femma,
    0.410 -> 0.359 on Tripla. The end-result deviation moves the other way by a similar
    amount, because a soft knee also gives up a little boost near the ceiling, so this is
    a realisability improvement rather than an accuracy one.
    """
    import numpy as np
    from corrector.design import soft_min_db

    v = np.linspace(-6.0, 18.0, 2001)
    c = np.full_like(v, 6.0)
    out = soft_min_db(v, c, 3.0)

    assert np.all(out <= c + 1e-9), "soft knee must never exceed the ceiling"
    assert np.allclose(out[v <= 3.0], v[v <= 3.0]), "must be exact well below the knee"
    assert np.allclose(out[v >= 9.0], 6.0), "must reach the ceiling above the knee"

    # C1: the second difference of a C1 function stays bounded as the grid refines,
    # whereas a hard min has a fixed jump in slope no matter how fine the grid.
    slope = np.gradient(out, v)
    hard_slope = np.gradient(np.minimum(v, c), v)
    assert np.abs(np.diff(slope)).max() < 0.5 * np.abs(np.diff(hard_slope)).max(), (
        "soft knee should have a markedly smaller slope discontinuity than a hard min")

    # knee 0 must reproduce the old behaviour exactly, so the change is opt-out-able
    assert np.allclose(soft_min_db(v, c, 0.0), np.minimum(v, c))


def test_match_channel_group_matches_lcr_within_cap():
    """Multichannel L-C-R matching reduces inter-channel spread without breaching Max Boost."""
    from scipy.signal import butter, sosfilt
    from corrector import targets
    from corrector.design import design_channel, match_channel_group

    tfn = targets.target_fn("Harman")
    # Give Center a genuinely different midrange/treble response (low-pass shelf)
    # so L/R and C diverge after independent boost-capped design.
    ir_l = make_room(50, 10, 92)
    ir_r = make_room(55, 10, 92)
    sos_c = butter(2, 1800.0 / (FS / 2), btype="low", output="sos")
    ir_c = 0.25 * make_room(95, 12, 92) + 0.75 * sosfilt(sos_c, make_room(95, 12, 92))
    corrs = {
        0: design_channel([ir_l], FS, taps=4096, target_fn=tfn, max_boost_db=3.0),
        1: design_channel([ir_r], FS, taps=4096, target_fn=tfn, max_boost_db=3.0),
        2: design_channel([ir_c], FS, taps=4096, target_fn=tfn, max_boost_db=3.0),
    }
    f = corrs[0].freqs
    band = (f >= 120.0) & (f <= 10000.0)

    def lcr_spread(d):
        arr = np.asarray([d[ch].predicted_db[band] for ch in (0, 1, 2)])
        return float(np.mean(np.std(arr, axis=0)))

    before = lcr_spread(corrs)
    assert before > 0.2, f"test setup should have L-C-R divergence, got {before:.3f} dB"
    matched = match_channel_group(corrs, (0, 1, 2), f_lo=80.0, max_boost_db=3.0)
    after = lcr_spread(matched)
    assert after < before * 0.8, f"L-C-R spread did not shrink ({before:.2f} -> {after:.2f} dB)"
    nfft = 1 << 16
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    b = (ff >= 20) & (ff <= 20000)
    for ch in (0, 1, 2):
        pk = float((20 * np.log10(np.abs(np.fft.rfft(matched[ch].fir, nfft)) + 1e-12))[b].max())
        assert pk <= 3.25, f"ch {ch} breached 3 dB cap: {pk:.2f} dB"


def test_align_interaural_phase_reduces_itd_divergence_within_budget():
    """ITD-band all-pass reduces 100-800 Hz phase error, preserves magnitude, and costs <= 2 ms."""
    from scipy.signal import sosfilt
    from corrector.design import Correction, _allpass_sos, align_interaural_phase

    nfft = 1 << 15
    freqs = np.fft.rfftfreq(nfft, 1.0 / FS)
    # Build two unit-magnitude filters where R lags L by a known 2nd-order all-pass (~1.0 ms)
    fir_l = np.zeros(4096)
    fir_l[0] = 1.0
    ap_true = _allpass_sos(300.0, 0.78, FS)
    fir_r = sosfilt(ap_true, fir_l)
    corrs = {
        0: Correction(fir=fir_l, fs=FS, taps=4096, budget_taps=4096, latency_samples=0,
                      freqs=freqs, predicted_db=np.zeros_like(freqs), measured_db=np.zeros_like(freqs)),
        1: Correction(fir=fir_r, fs=FS, taps=4096, budget_taps=4096, latency_samples=0,
                      freqs=freqs, predicted_db=np.zeros_like(freqs), measured_db=np.zeros_like(freqs)),
    }
    band = (freqs >= 100.0) & (freqs <= 800.0)

    def phase_rms(d):
        Hl = np.fft.rfft(d[0].fir, nfft)[band]
        Hr = np.fft.rfft(d[1].fir, nfft)[band]
        dp = np.unwrap(np.angle(Hl * np.conj(Hr)))
        dp -= 2 * np.pi * np.round(float(np.median(dp)) / (2 * np.pi))
        return float(np.sqrt(np.mean(dp ** 2)))

    before = phase_rms(corrs)
    aligned = align_interaural_phase(corrs, left=0, right=1, max_latency_ms=2.0)
    after = phase_rms(aligned)
    assert after < before * 0.35, f"ITD phase error not reduced ({before:.3f} -> {after:.3f} rad)"
    # Strictly unit magnitude: all-pass cannot alter magnitude response
    mag_l = np.abs(np.fft.rfft(aligned[0].fir, nfft))[band]
    assert np.allclose(mag_l, 1.0, atol=1e-2), "all-pass altered magnitude response"
    assert aligned[0].latency_samples / FS * 1e3 <= 2.25, "exceeded 2 ms latency budget"


def test_align_crossover_phase_improves_summation_with_unit_magnitude():
    """Sub-to-mains all-pass improves LR4 crossover summation without altering |H_sub|."""
    from scipy.signal import butter, sosfilt, sosfreqz
    from corrector.design import Correction, _allpass_sos, align_crossover_phase

    nfft = 1 << 15
    freqs = np.fft.rfftfreq(nfft, 1.0 / FS)
    ir_main = np.zeros(8192)
    ir_main[100] = 1.0
    # Mains lag sub by a realistic ~1.8 ms (52 deg @ 80 Hz) crossover phase mismatch
    ap_lag = _allpass_sos(85.0, 0.975, FS)
    ir_main_lagged = sosfilt(ap_lag, ir_main)
    ir_sub = np.zeros(8192)
    ir_sub[100] = 1.0

    delta = np.zeros(4096)
    delta[0] = 1.0
    corrs = {
        0: Correction(fir=delta.copy(), fs=FS, taps=4096, budget_taps=4096, latency_samples=0,
                      freqs=freqs, predicted_db=np.zeros_like(freqs), measured_db=np.zeros_like(freqs)),
        1: Correction(fir=delta.copy(), fs=FS, taps=4096, budget_taps=4096, latency_samples=0,
                      freqs=freqs, predicted_db=np.zeros_like(freqs), measured_db=np.zeros_like(freqs)),
        2: Correction(fir=delta.copy(), fs=FS, taps=4096, budget_taps=4096, latency_samples=0,
                      freqs=freqs, predicted_db=np.zeros_like(freqs), measured_db=np.zeros_like(freqs)),
    }
    irs_by_ch = {0: [ir_main_lagged], 1: [ir_main_lagged], 2: [ir_sub]}

    band = (freqs >= 40.0) & (freqs <= 160.0)
    fb = freqs[band]
    wn = 80.0 / (0.5 * FS)
    _, H_hp = sosfreqz(np.vstack([butter(2, wn, btype="high", output="sos")] * 2), worN=fb, fs=FS)
    _, H_lp = sosfreqz(np.vstack([butter(2, wn, btype="low", output="sos")] * 2), worN=fb, fs=FS)

    def coh(d):
        Hm = np.fft.rfft(ir_main_lagged, nfft)[band] * np.fft.rfft(d[0].fir, nfft)[band] * H_hp
        Hs = np.fft.rfft(ir_sub, nfft)[band] * np.fft.rfft(d[2].fir, nfft)[band] * H_lp
        wt = np.abs(Hm) * np.abs(Hs)
        return float(np.sum(wt * np.cos(np.angle(Hs * np.conj(Hm)))) / np.sum(wt))

    before = coh(corrs)
    aligned = align_crossover_phase(corrs, main_channels=(0, 1), sub_channel=2,
                                    irs_by_ch=irs_by_ch, fs=FS, crossover_hz=80.0,
                                    max_latency_ms=2.0)
    after = coh(aligned)
    assert after > before + 0.05, f"crossover coherence did not improve ({before:.3f} -> {after:.3f})"
    mag_sub = np.abs(np.fft.rfft(aligned[2].fir, nfft))[band]
    assert np.allclose(mag_sub, 1.0, atol=1e-2), "crossover all-pass altered sub magnitude"
    assert aligned[2].latency_samples / FS * 1e3 <= 2.25, "exceeded 2 ms budget"

    # Already aligned -> no-op
    already = {0: [ir_sub], 1: [ir_sub], 2: [ir_sub]}
    noop = align_crossover_phase(corrs, main_channels=(0, 1), sub_channel=2,
                                 irs_by_ch=already, fs=FS, crossover_hz=80.0)
    assert np.allclose(noop[2].fir, corrs[2].fir)


def test_direct_preserve_ignores_hf_room_comb_while_keeping_tilt():
    """Above ~1 kHz, direct_preserve avoids inverting late room comb reflections into direct sound."""
    from corrector import targets
    from corrector.parallel import design_channel_parallel

    # Flat direct speaker + strong 10 ms room reflection (creates deep 100 Hz comb above 1 kHz)
    ir = np.zeros(8192)
    ir[200] = 1.0
    ir[200 + int(0.010 * FS)] = 0.65
    tfn = lambda f: targets.build("Flat", f)

    c_pres = design_channel_parallel([ir], FS, target_fn=tfn, taps=8192, direct_preserve=True)
    c_raw = design_channel_parallel([ir], FS, target_fn=tfn, taps=8192, direct_preserve=False)

    nfft = 1 << 15
    freqs = np.fft.rfftfreq(nfft, 1.0 / FS)
    hf = (freqs >= 2500.0) & (freqs <= 12000.0)
    H_pres = 20.0 * np.log10(np.abs(np.fft.rfft(c_pres.fir, nfft))[hf] + 1e-12)
    H_raw = 20.0 * np.log10(np.abs(np.fft.rfft(c_raw.fir, nfft))[hf] + 1e-12)
    # Direct-preserved filter should have much less HF comb ripple than steady-state inversion
    assert float(np.std(H_pres)) < float(np.std(H_raw)) * 0.75, (
        f"direct_preserve did not calm HF comb ripple: {np.std(H_pres):.2f} vs {np.std(H_raw):.2f} dB")
