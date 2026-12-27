"""Common-acoustical-pole modal decay cancellation: estimate the room's modes
and shorten their ring-down without pre-ringing."""

import numpy as np
import pytest

from corrector.modal import (estimate_common_poles, design_cap_fir,
                             modal_decay_report)

FS = 48_000


def _room(modes, n=48000, seed=0, direct=60):
    """Direct impulse + decaying modal sinusoids (f_hz, T60_s) + noise."""
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    x[direct] = 1.0
    t = np.arange(n - direct) / FS
    for f, t60 in modes:
        amp = rng.uniform(0.4, 0.9)
        ph = rng.uniform(0, 2 * np.pi)
        x[direct:] += amp * np.exp(-6.907755 * t / t60) * np.cos(2 * np.pi * f * t + ph)
    return x + rng.normal(0, 1e-3, n)


TRUE = [(45.0, 0.8), (71.0, 0.6), (110.0, 0.5)]


def test_estimates_modes_and_is_minimum_phase():
    irs_l = [_room(TRUE, seed=k) for k in range(3)]
    irs_r = [_room(TRUE, seed=k + 10) for k in range(3)]
    modes = estimate_common_poles({0: irs_l, 1: irs_r}, FS)
    found = sorted(m.f_hz for m in modes)
    for tf, _ in TRUE:
        assert any(abs(mf - tf) < 2.0 for mf in found), f"missed mode {tf} Hz (found {found})"
    cap, mask = design_cap_fir(modes, 0, FS, taps=16384)
    assert cap is not None
    assert int(np.argmax(np.abs(cap))) == 0                  # min-phase → no pre-ring
    assert np.sum(cap[:64] ** 2) >= np.sum(cap[64:128] ** 2)  # energy front-loaded


def test_shortens_decay_at_every_mode():
    irs_l = [_room(TRUE, seed=k) for k in range(3)]
    irs_r = [_room(TRUE, seed=k + 20) for k in range(3)]     # L and R differ (realistic)
    modes = estimate_common_poles({0: irs_l, 1: irs_r}, FS)
    cap, _ = design_cap_fir(modes, 0, FS, taps=16384)
    before = modal_decay_report(irs_l, FS, modes)
    after = modal_decay_report(irs_l, FS, modes, fir=cap)
    assert before and after
    for f in before:
        assert after[f]["t20_s"] < before[f]["t20_s"] * 0.85, \
            f"decay not shortened at {f} Hz: {before[f]['t20_s']:.2f} -> {after[f]['t20_s']:.2f}"


def test_low_q_bump_not_selected():
    # a broad, well-damped hump (short T60) must NOT be treated as a ringing mode
    irs_l = [_room([(55.0, 0.12)], seed=k) for k in range(3)]
    irs_r = [_room([(55.0, 0.12)], seed=k + 20) for k in range(3)]
    modes = estimate_common_poles({0: irs_l, 1: irs_r}, FS)
    assert not any(abs(m.f_hz - 55.0) < 4.0 for m in modes)


def test_fazenda_frequency_dependent_threshold():
    """Fazenda et al. (2015): 0.50 s at 35 Hz is inaudible, while 0.34 s at 135 Hz is audible."""
    from corrector.modal import modal_decay_threshold_s
    assert modal_decay_threshold_s(35.0) > 0.75
    assert modal_decay_threshold_s(135.0) < 0.30
    irs_l = [_room([(35.0, 0.48), (135.0, 0.36)], seed=k) for k in range(3)]
    irs_r = [_room([(35.0, 0.48), (135.0, 0.36)], seed=k + 20) for k in range(3)]
    modes = estimate_common_poles({0: irs_l, 1: irs_r}, FS)
    found = [m.f_hz for m in modes]
    assert not any(abs(f - 35.0) < 5.0 for f in found), f"inaudible 35 Hz mode selected: {found}"
    assert any(abs(f - 135.0) < 5.0 for f in found), f"audible 135 Hz mode missed: {found}"


@pytest.mark.slow
def test_prefilter_composes_with_design_channel():
    from corrector.design import design_channel
    irs_l = [_room(TRUE, seed=k) for k in range(3)]
    irs_r = [_room(TRUE, seed=k + 20) for k in range(3)]
    modes = estimate_common_poles({0: irs_l, 1: irs_r}, FS)
    cap, mask = design_cap_fir(modes, 0, FS, taps=16384)
    corr = design_channel(irs_l, FS, taps=16384, excess=False,
                          prefilter=cap, no_boost_mask=mask)
    # the delivered FIR still shortens the modal decay end-to-end
    after = modal_decay_report(irs_l, FS, modes, fir=corr.fir)
    before = modal_decay_report(irs_l, FS, modes)
    assert all(after[f]["t20_s"] < before[f]["t20_s"] for f in before)


def test_a_decay_number_carries_its_uncertainty_and_refuses_the_noise_floor():
    """Two ways a T20 lies, and both were being reported as fact.

    (a) NO ERROR BAR. "-15% median" across five modes was quoted as a result all evening; the
    UMIK-1's floor at 25-40 Hz plus house noise puts real variance on that. A percentile
    bootstrap over positions costs nothing and says how much of the change is signal.

    (b) THE NOISE FLOOR READS AS SLOW DECAY. The fit runs -5..-25 dB. If the energy-decay curve
    flattens before that, the line is fitted to noise -- and the failure is directional in the
    worst way: an ATTENUATED mode decays from a lower peak into the SAME floor, so a correction
    that quietened a mode makes it look like it made the ringing worse. That is exactly the
    artefact hypothesis raised against tonight's measurement, and it deserved a guard rather than
    a hand-check.
    """
    import numpy as np
    from corrector import modal

    fs = 48000
    n = fs                                     # 1 s
    t = np.arange(n) / fs
    f0, t60 = 40.0, 0.8

    def ringing(amp, noise):
        rng = np.random.default_rng(1)
        x = amp * np.exp(-6.91 * t / t60) * np.sin(2 * np.pi * f0 * t)
        return x + rng.normal(0, noise, n)

    class M:
        f_hz, t60_s = f0, t60

    # Clean, several positions: a usable fit, an interval, and the interval brackets the point.
    irs = [ringing(1.0, 1e-6) for _ in range(5)]
    rep = modal.modal_decay_report(irs, fs, [M()])
    key = round(f0, 1)
    assert key in rep, rep
    r = rep[key]
    assert r["n"] == 5 and r["n_offered"] == 5
    assert r["ci_lo_s"] <= r["t20_s"] <= r["ci_hi_s"]
    assert r["snr_db"] > 60.0, "a clean decay must report plenty of in-band headroom"
    assert abs(r["t20_s"] - t60) < 0.25 * t60, f"T20 should recover T60 here, got {r['t20_s']}"

    # Buried in noise: REFUSED, not reported as a slow decay. The noise has to be large, because
    # the analysis bandpass is ~8 Hz wide and throws away all but a tiny fraction of a broadband
    # floor -- which is itself why this guard never looked necessary and quietly was. At 40 dB
    # in-band SNR the old code returned 2.3 s for this 0.8 s decay.
    buried = [ringing(1.0, 3.0) for _ in range(3)]
    rep2 = modal.modal_decay_report(buried, fs, [M()])
    assert key not in rep2 or rep2[key]["n"] == 0, (
        "a decay that flattens into the noise must not be reported as a measurement")


def test_modal_shaping_reaches_its_target_where_the_rendered_fir_cannot():
    """The reason the shaping is shipped as biquads rather than rendered into the FIR.

    A shaping section's own impulse response is as long as the decay it aims for, and 16384 taps
    at 48 kHz is 341 ms. So rendering works for AGGRESSIVE damping and fails for gentle damping --
    which is the wrong way round, because partial damping is far more robust to pole-frequency
    error than trying to critically damp a Q-30 mode, and is what should be used.

    Measured on a 30 Hz mode with T60 2.0 s asked to come down to 1.2 s: the FIR achieved 1938 ms
    (i.e. nothing) where the sections achieve ~1240. Peak magnitude error between the two is under
    1 dB, so this failure is invisible in the frequency response and shows only in DECAY -- the
    one quantity the stage exists to change.
    """
    import numpy as np
    from scipy.signal import lfilter, sosfilt
    from corrector import modal

    fs, f0, t60, target = 48000, 30.0, 2.0, 1.2
    th = 2 * np.pi * f0 / fs
    r = np.exp(-modal._LN60 / (fs * t60))
    room = lfilter([1.0], [1.0, -2 * r * np.cos(th), r * r],
                   np.concatenate(([1.0], np.zeros(3 * fs))))

    m = modal.Mode(f_hz=f0, t60_s=t60, t60_target_s=target, q=30.0,
                   consistent=True, channels={0})
    secs = modal.cap_sections([m], 0, fs)
    assert len(secs) == 1 and len(secs[0]["b"]) == 3 and len(secs[0]["a"]) == 3
    sos = modal.cap_sos(secs)
    assert sos.shape == (1, 6), "scipy wants six bare numbers per row"

    bw = max(8.0, 3.0 * (2.2 / t60))
    before, _ = modal._t20_at(room, fs, f0, bw, want_quality=True)
    after, _ = modal._t20_at(sosfilt(sos, room), fs, f0, bw, want_quality=True)
    fir, _ = modal.design_cap_fir([m], 0, fs, taps=16384)
    fir_after, _ = modal._t20_at(np.convolve(room, fir)[:len(room)], fs, f0, bw,
                                 want_quality=True)

    assert before > 1.8, f"the synthetic room should ring ~2 s, got {before:.2f}"
    assert abs(after - target) < 0.25 * target, (
        f"sections should land near the {target}s target, got {after:.2f}")
    assert after < 0.75 * fir_after, (
        f"sections {after:.2f}s must beat the rendered FIR {fir_after:.2f}s -- if this ever "
        f"stops being true the whole reason for shipping biquads has gone")

    # Unity at DC: this stage changes DECAY, not level. The level it removes at the mode's own
    # peak is what the magnitude stage then sees as a smooth response and restores.
    from scipy.signal import sosfreqz
    _, H = sosfreqz(sos, worN=np.array([0.0, 1.0, 5.0]), fs=fs)
    assert abs(20 * np.log10(abs(H[0]) + 1e-12)) < 0.05
