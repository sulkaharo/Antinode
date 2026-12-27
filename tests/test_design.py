import pytest
"""Tests for correction design and CamillaDSP export, on synthetic rooms.

A synthetic 'room' = a magnitude bump (a mode) plus a second-order all-pass
(excess phase). We design a spatially-averaged mixed-phase correction from
several positions and confirm the average corrected response is flatter in-band
and the excess-phase group delay is reduced.
"""

import os
import tempfile

import numpy as np
import yaml
from scipy.signal import lfilter, fftconvolve

from corrector.analyze import next_pow2, transfer_function, magnitude_db, group_delay_ms
from corrector.design import _min_phase_from_mag, design_channel, default_target
from corrector import export

FS = 48_000


def allpass2(f0, Q, fs=FS, n=4096):
    w0 = 2 * np.pi * f0 / fs
    alpha = np.sin(w0) / (2 * Q)
    a = np.array([1 + alpha, -2 * np.cos(w0), 1 - alpha])
    b = a[::-1].copy()
    d = np.zeros(n)
    d[0] = 1.0
    return lfilter(b / a[0], a / a[0], d)


def make_room(peak_f, peak_gain_db, allpass_f, fs=FS, taps=8192):
    """Min-phase magnitude bump convolved with an all-pass -> non-min-phase room."""
    nfft = next_pow2(taps * 4)
    f = np.fft.rfftfreq(nfft, 1 / fs)
    logf = np.log2(np.maximum(f, 1e-6))
    bump_db = peak_gain_db * np.exp(-0.5 * ((logf - np.log2(peak_f)) / 0.25) ** 2)
    mag = 10 ** (bump_db / 20)
    minphase = _min_phase_from_mag(mag, nfft, taps)
    return fftconvolve(minphase, allpass2(allpass_f, 2.0))


def band_flatness(ir, target_fn, fs=FS, lo=40, hi=500):
    f, H = transfer_function(ir, fs, nfft=1 << 16)
    mag = magnitude_db(H)
    m = (f >= lo) & (f <= hi)
    resid = (mag - np.median(mag[m])) - target_fn(f)
    return np.std(resid[m])


def test_correction_flattens_and_tightens():
    # five positions with slightly different modal peaks (spatial variation)
    peaks = [(58, 9), (61, 8), (60, 10), (63, 7), (59, 9)]
    irs = [make_room(pf, pg, allpass_f=120) for pf, pg in peaks]

    corr = design_channel(irs, FS, taps=16384, excess=True)

    # apply to each position, average the flatness metric
    before = np.mean([band_flatness(ir, default_target) for ir in irs])
    after = np.mean([band_flatness(fftconvolve(ir, corr.fir), default_target) for ir in irs])
    # regularized (Tikhonov) inversion trades a little aggressiveness for
    # robustness — still a clear improvement toward the target.
    assert after < before * 0.8, f"magnitude not flattened: {before:.2f} -> {after:.2f} dB"

    # excess-phase: residual all-pass (non-minimum-phase) energy should drop.
    # This is delay-insensitive — a pure bulk delay is a single tap, so it
    # measures genuine dispersion, unlike raw group-delay statistics.
    from corrector.analyze import excess_phase

    def excess_energy(ir):
        a = excess_phase(ir)
        pk = int(np.argmax(np.abs(a)))
        return (np.sum(a ** 2) - a[pk] ** 2) / (np.sum(a ** 2) + 1e-12)

    e_before = np.mean([excess_energy(ir) for ir in irs])
    e_after = np.mean([excess_energy(fftconvolve(ir, corr.fir)) for ir in irs])
    assert e_after < e_before, f"excess phase not reduced: {e_before:.3f} -> {e_after:.3f}"


def test_export_stereo_and_bass_configs():
    corr = design_channel([make_room(60, 8, 120)], FS, taps=4096, excess=False)
    with tempfile.TemporaryDirectory() as d:
        files = export.save_corrections(d, {0: corr, 1: corr})
        assert all(os.path.exists(p) for p in files.values())

        # stereo (miniDSP 2x4HD path): 2 in -> 2 out, no bass management
        cfg = export.build_config(
            fs=FS, out_channels=2, corr_files=files,
            capture_device="BlackHole 2ch", playback_device="2x4 HD",
        )
        dumped = yaml.safe_dump(cfg)
        loaded = yaml.safe_load(dumped)
        assert loaded["devices"]["playback"]["channels"] == 2
        assert loaded["devices"]["playback"]["format"] == "F32"
        assert "corr_0" in loaded["filters"] and "corr_1" in loaded["filters"]
        assert loaded["mixers"] == {}  # no routing needed for 2->2
        # pipeline uses the current 'channels' list form
        filt_steps = [s for s in loaded["pipeline"] if s["type"] == "Filter"]
        assert filt_steps and all(isinstance(s["channels"], list) for s in filt_steps)

        # 4-out with bass management (Focusrite path): sub on channel 2
        files4 = dict(files)
        files4[2] = files[0]  # pretend a sub correction
        cfg4 = export.build_config(
            fs=FS, out_channels=4, corr_files=files4,
            capture_device="BlackHole 2ch", playback_device="Scarlett 16i16",
            bass={"crossover_hz": 80, "sub_channel": 2, "main_channels": [0, 1],
                  "sub_from": [0, 1], "sub_gain_db": -6.0, "sub_delay_ms": 3.0},
        )
        loaded4 = yaml.safe_load(yaml.safe_dump(cfg4))
        assert "route" in loaded4["mixers"]
        dests = [m["dest"] for m in loaded4["mixers"]["route"]["mapping"]]
        assert 2 in dests  # sub destination present
        assert "xo_lp" in loaded4["filters"] and "xo_hp" in loaded4["filters"]


def test_inter_channel_alignment():
    """Louder/earlier channel is trimmed and delayed to match the other."""
    from corrector.design import design_channel
    from corrector import export

    L = [make_room(60, 8, 120) for _ in range(2)]
    R = [make_room(60, 8, 120) * 10 ** (-3 / 20) for _ in range(2)]   # 3 dB quieter
    corr = {0: design_channel(L, FS, taps=4096), 1: design_channel(R, FS, taps=4096)}
    arrivals = {0: 1000, 1: 1000 + int(0.002 * FS)}                    # R 2 ms later

    gains, delays = export.inter_channel_align(corr, FS, arrivals)
    assert gains[0] < gains[1] and abs(gains[0] - (-3)) < 1.0          # louder ch0 down
    assert delays[0] > delays[1] and abs(delays[0] - 2.0) < 0.2        # earlier ch0 delayed

    import tempfile
    with tempfile.TemporaryDirectory() as d:
        files = export.save_corrections(d, corr)
        cfg = yaml.safe_load(yaml.safe_dump(export.build_config(
            fs=FS, out_channels=2, corr_files=files, capture_device="BlackHole 2ch",
            playback_device="X", channel_gains=gains, channel_delays=delays)))
    assert "lvl_0" in cfg["filters"] and "align_0" in cfg["filters"]
    ch0 = [s for s in cfg["pipeline"] if s.get("channels") == [0]][0]["names"]
    assert "lvl_0" in ch0 and "align_0" in ch0


def test_dynamic_loudness_config():
    from corrector import export
    cfg = yaml.safe_load(yaml.safe_dump(export.build_config(
        fs=48000, out_channels=2, corr_files={}, capture_device="BlackHole 2ch",
        playback_device="X",
        loudness={"reference_level": -22.0, "low_boost": 8.0, "high_boost": 4.0})))
    assert cfg["filters"]["loudness"]["type"] == "Loudness"
    p = cfg["filters"]["loudness"]["parameters"]
    assert p["fader"] == "Main" and p["reference_level"] == -22.0
    for step in cfg["pipeline"]:
        if step["type"] == "Filter":
            assert "loudness" in step["names"]      # on every output channel


def test_target_curves():
    from corrector import targets
    f = np.array([20., 60, 200, 1000, 5000, 20000])
    assert np.allclose(targets.build("Flat", f), 0.0)
    for n in targets.names():
        c = targets.build(n, f)
        assert c[0] >= c[-1] - 0.01                       # bass >= treble (tilt/flat)
    # Harman & Open baffle boost the bass; Open baffle drops off further
    assert targets.build("Harman", f)[0] > 2
    ob = targets.build("Open baffle", f)
    assert ob[0] > 1 and ob[-1] < targets.build("B&K", f)[-1]   # steeper linear dropoff
    assert targets.build("Loudness", f)[0] > targets.build("Harman", f)[0]  # more bass


def test_a_design_that_gives_away_bass_says_so():
    """The check that would have caught it without a listener.

    A shipped correction measured 8-10 dB BELOW the uncorrected system at 25-50 Hz while sitting
    14-27 dB under its own target, and every number the app reported looked fine -- deviation
    from target is an absolute error and says nothing about the direction a band moved. It was
    found by the owner comparing against another product by ear.

    Declining to boost is legitimate (headroom, excursion, an unfillable dip). Taking a band that
    was already short of target and making it shorter is not.
    """
    import numpy as np
    from corrector.design import _bass_given_away

    f = np.linspace(0.0, 200.0, 401)
    measured = np.zeros_like(f) - 6.0          # room is 6 dB down here
    target = np.zeros_like(f)                  # target asks for 0, i.e. MORE

    # Correction that lifts toward target but not all the way: fine, nothing given away.
    assert _bass_given_away(f, measured, measured + 3.0, target) == 0.0
    # Correction that leaves it exactly as it was: also fine.
    assert _bass_given_away(f, measured, measured.copy(), target) == 0.0
    # Correction that ends BELOW the untreated room: that is the failure, and it is reported.
    worse = measured.copy()
    worse[(f >= 25) & (f <= 50)] -= 9.0
    assert _bass_given_away(f, measured, worse, target) == pytest.approx(9.0, abs=0.1)

    # Only where the target actually wanted more -- a room already above target may be cut.
    loud = np.zeros_like(f) + 6.0
    assert _bass_given_away(f, loud, loud - 9.0, target) == 0.0
    # ...and only in the bass, where the modal stages act.
    hi = measured.copy()
    hi[f > 150] -= 9.0
    assert _bass_given_away(f, measured, hi, target) == 0.0


def test_a_single_seats_comb_notch_does_not_drag_the_treble_average_down():
    """Above ~500 Hz the room's fine structure is where the microphone sat, not what the
    speaker does.

    A power mean is dominated by whichever position is loudest at a frequency, so ONE position's
    deep comb notch pulls the average down and the design spends boost filling a hole that exists
    at a single point in space. The median asks the more useful question -- what do most of these
    seats do here? -- and below the transition the opposite holds, because modal dips in a small
    room are real everywhere and averaging them away would hide the thing worth correcting.
    """
    import numpy as np
    from corrector.design import _analyze_positions, _MEDIAN_F_LO, _MEDIAN_F_HI

    fs, nfft, n = 48000, 1 << 14, 4096
    rng = np.random.default_rng(3)

    def ir(notch_hz=None):
        x = np.zeros(n)
        x[20] = 1.0
        x += rng.normal(0, 1e-4, n)
        if notch_hz is not None:
            # A comb null confined to the TREBLE. A plain delayed-inverted copy combs the whole
            # spectrum, including the bass -- which the power mean then reflects, correctly. This
            # test is about the treble rule, so the interferer is high-passed to match.
            from scipy.signal import butter, sosfilt
            d = int(round(fs / (2.0 * notch_hz)))
            echo = np.zeros(n)
            echo[20 + d] = -0.9
            x += sosfilt(butter(4, 500.0 / (fs / 2), "high", output="sos"), echo)
        return x

    clean = [ir(), ir(), ir()]
    with_one_notch = clean[:2] + [ir(notch_hz=2000.0)]

    f, base, _ = _analyze_positions(clean, fs, nfft)
    f, got, _ = _analyze_positions(with_one_notch, fs, nfft)

    hi = (f > _MEDIAN_F_HI) & (f < 8000)
    lo = (f > 40) & (f < _MEDIAN_F_LO)
    pulled_hi = float(np.max(np.abs(got[hi] - base[hi])))
    assert pulled_hi < 3.0, (
        f"one seat's notch moved the treble average by {pulled_hi:.1f} dB; the median exists "
        f"so that it cannot")

    # ...and the bass is still a genuine average: three positions, no special-casing.
    assert np.max(np.abs(got[lo] - base[lo])) < 1.0

    # Two positions is not enough for a median (it would just be the mean), and an explicitly
    # weighted set is an instruction not to treat the seats as equals.
    _, two, _ = _analyze_positions(with_one_notch[:2], fs, nfft)
    _, weighted, _ = _analyze_positions(with_one_notch, fs, nfft, weights=[3.0, 1.0, 1.0])
    assert two.shape == weighted.shape == got.shape
