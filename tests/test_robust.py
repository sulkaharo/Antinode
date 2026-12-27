"""Tests for the 'pushed' stereo correction: variance-weighted regularisation,
excursion protection, and band-limited excess correction."""

import numpy as np
from scipy.signal import fftconvolve

from corrector.analyze import transfer_function, magnitude_db, next_pow2
from corrector.design import design_channel, default_target, spatial_stats
from tests.test_design import make_room, band_flatness

FS = 48_000
RNG = np.random.default_rng(1)


def _hf_variant_room(seed):
    """A shared 60 Hz mode (consistent across seats) plus random HF comb
    coloration (differs per seat) — the classic 'don't overfit HF' case.

    Short reflections (sub-millisecond) comb the treble but barely move the
    bass, so inter-seat variance concentrates at high frequencies.
    """
    rng = np.random.default_rng(seed)
    base = make_room(60, 9, allpass_f=120)
    r = np.zeros(len(base))
    r[0] = 1.0
    for _ in range(8):
        idx = rng.integers(2, 40)           # 0.04–0.8 ms -> HF comb
        r[idx] += rng.uniform(-0.4, 0.4)
    room = fftconvolve(base, r)[: len(base)]
    # match bass level across seats (as SPL-calibrated measurements would be),
    # so the remaining inter-seat variance is the HF comb, not a level offset
    f, H = transfer_function(room, FS, nfft=1 << 15)
    room /= np.mean(np.abs(H)[(f >= 40) & (f <= 80)]) + 1e-12
    return room


def test_variance_weighting_backs_off_where_seats_disagree():
    irs = [_hf_variant_room(s) for s in range(6)]
    corr = design_channel(irs, FS, taps=8192)

    f = corr.freqs
    # weight should be high at the consistent mode (~60 Hz) and low in the
    # HF region where the comb varies seat-to-seat.
    w_mode = np.mean(corr.weight[(f >= 50) & (f <= 80)])
    w_hf = np.mean(corr.weight[(f >= 3000) & (f <= 8000)])
    assert w_mode > w_hf, f"expected less correction where seats disagree: {w_mode:.2f} vs {w_hf:.2f}"

    # and it must still flatten the shared bass mode on average. Measure the mode
    # band against a FLAT reference so this isolates modal flattening from the
    # house-curve bass shelf (which intentionally *adds* LF level).
    flat = lambda fr: np.zeros_like(fr)  # noqa: E731
    before = np.mean([band_flatness(ir, flat, lo=45, hi=90) for ir in irs])
    after = np.mean([band_flatness(fftconvolve(ir, corr.fir), flat, lo=45, hi=90)
                     for ir in irs])
    assert after < before, f"bass mode not flattened: {before:.2f} -> {after:.2f}"


def _boost_at(corr, hz):
    f, H = transfer_function(corr.fir, FS, nfft=next_pow2(corr.taps * 4))
    return magnitude_db(H)[np.argmin(np.abs(f - hz))]


def test_excursion_protection_limits_deep_bass_boost():
    # a deep dip at 25 Hz that a naive inverse would try to boost hard
    irs = [make_room(25, -12, allpass_f=120) for _ in range(3)]
    protected = design_channel(irs, FS, taps=8192, protect_f=50.0, max_boost_db=10.0)
    unprotected = design_channel(irs, FS, taps=8192, protect_f=12.0, max_boost_db=10.0)

    b_prot = _boost_at(protected, 25)
    b_unprot = _boost_at(unprotected, 25)
    # protection must both cap the boost and clearly beat the unprotected design
    assert b_prot < 1.5, f"deep-bass boost not limited: {b_prot:.1f} dB at 25 Hz"
    assert b_prot < b_unprot - 3.0, f"protection ineffective: {b_prot:.1f} vs {b_unprot:.1f} dB"


def test_excess_correction_is_bounded_pre_ring():
    irs = [make_room(60, 8, allpass_f=120) for _ in range(3)]
    corr = design_channel(irs, FS, taps=8192, excess=True, excess_taps=4096)
    # energy before the main peak (pre-ring) must be a small fraction of total
    peak = int(np.argmax(np.abs(corr.fir)))
    pre = np.sum(corr.fir[:peak] ** 2)
    total = np.sum(corr.fir ** 2)
    assert pre / total < 0.5, f"excess pre-ring too large: {pre/total:.2f}"


def test_fuller_band_extends_excess_correction():
    """Excess phase at 800 Hz: the fuller-band correction (f_hi=1500) reaches it;
    the old LF-only cap (f_hi=300) cannot."""
    from corrector.analyze import excess_phase
    from tests.test_design import allpass2

    sysir = allpass2(800, 1.0, n=8192)

    def excess_energy(ir):
        a = excess_phase(ir)
        pk = int(np.argmax(np.abs(a)))
        return (np.sum(a ** 2) - a[pk] ** 2) / (np.sum(a ** 2) + 1e-12)

    lf = design_channel([sysir], FS, taps=16384, excess_f_hi=300)
    full = design_channel([sysir], FS, taps=16384, excess_f_hi=1500)
    e0 = excess_energy(sysir)
    e_lf = excess_energy(fftconvolve(sysir, lf.fir))
    e_full = excess_energy(fftconvolve(sysir, full.fir))
    assert e_full < e_lf, f"fuller should beat LF-only: {e_full:.3f} vs {e_lf:.3f}"
    assert e_full < 0.5 * e0, f"fuller should roughly halve excess: {e0:.3f}->{e_full:.3f}"


def test_snr_regularization_backs_off_in_noise():
    """Correction activity in a band buried in measurement noise is no greater
    than for the same system measured cleanly."""
    rng = np.random.default_rng(0)
    base = make_room(60, 6, allpass_f=120)
    noisy = []
    for _ in range(3):
        ir = base.copy()
        tail = int(0.06 * FS)
        ir[tail:] += 0.02 * rng.standard_normal(len(ir) - tail)
        noisy.append(ir)

    def hf_activity(corr):
        f = np.fft.rfftfreq(1 << 16, 1 / FS)
        mag = 20 * np.log10(np.abs(np.fft.rfft(corr.fir, 1 << 16)) + 1e-9)
        return float(np.std(mag[(f >= 8000) & (f <= 16000)]))

    clean = design_channel([base] * 3, FS, taps=8192)
    noised = design_channel(noisy, FS, taps=8192)
    assert hf_activity(noised) <= hf_activity(clean) + 0.05
