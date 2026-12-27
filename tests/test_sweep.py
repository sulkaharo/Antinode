"""Self-tests for the sweep/deconvolution core. No hardware required.

We synthesise a known 'room' impulse response, render what the mic would have
recorded (excitation convolved with the room, plus noise and a little harmonic
distortion), then check that the toolchain recovers the room response and,
crucially, the *relative* timing between channels.
"""

import numpy as np
from scipy.signal import fftconvolve

from corrector.sweep import (
    make_sweep,
    impulse_response,
    staggered_excitation,
    extract_scheduled,
)

FS = 48_000
RNG = np.random.default_rng(0)


def synth_room(delay, fs=FS, reflections=((0.0, 1.0), (0.007, 0.4), (0.021, -0.25))):
    """A simple impulse response: a delayed direct sound plus a few reflections,
    band-limited to emulate a loudspeaker's rolloff."""
    length = int(0.20 * fs)
    h = np.zeros(length)
    for t, g in reflections:
        idx = int(round((delay + t) * fs))
        if 0 <= idx < length:
            h[idx] += g
    # crude 2nd-order lowpass around 18 kHz to mimic a tweeter rolloff
    from scipy.signal import butter, lfilter

    b, a = butter(2, 18_000 / (fs / 2))
    return lfilter(b, a, h)


def record(excitation, room, noise_db=-60.0, distortion=0.02):
    """Emulate playing `excitation` through a speaker+room and capturing it."""
    dry = fftconvolve(excitation, room)[: len(excitation) + len(room)]
    # add a touch of 2nd/3rd harmonic distortion (should NOT leak into the IR)
    dist = distortion * (excitation**2) + 0.5 * distortion * (excitation**3)
    dist = fftconvolve(dist, room)[: len(dry)]
    sig = dry + dist
    noise = 10 ** (noise_db / 20) * RNG.standard_normal(len(sig))
    return sig + noise


def test_single_sweep_recovers_ir():
    sweep = make_sweep(f1=20, f2=20_000, duration=4.0, fs=FS)
    room = synth_room(delay=0.005)
    rec = record(sweep.excitation, room)

    est = impulse_response(rec, sweep, length=len(room), pre=0)

    # Align (the estimate starts at the reference = direct-sound arrival region)
    # and compare magnitude responses over the excited band.
    n = 1 << 15
    f = np.fft.rfftfreq(n, 1 / FS)
    band = (f >= 40) & (f <= 16_000)
    H_true = np.abs(np.fft.rfft(room, n))
    H_est = np.abs(np.fft.rfft(est, n))
    # normalise and compare in dB
    H_true /= np.median(H_true[band])
    H_est /= np.median(H_est[band])
    err_db = 20 * np.log10(H_est[band] + 1e-9) - 20 * np.log10(H_true[band] + 1e-9)
    rms = np.sqrt(np.mean(err_db**2))
    assert rms < 1.0, f"magnitude recovery error {rms:.2f} dB too high"


def test_flat_system_is_flat():
    """Delta 'room' -> recovered IR must be spectrally flat (validates the
    whitening envelope sign/slope)."""
    sweep = make_sweep(f1=20, f2=20_000, duration=4.0, fs=FS)
    delta = np.zeros(256)
    delta[10] = 1.0
    rec = record(sweep.excitation, delta, distortion=0.0)
    est = impulse_response(rec, sweep, length=4096, pre=64)

    n = 1 << 15
    f = np.fft.rfftfreq(n, 1 / FS)
    band = (f >= 60) & (f <= 15_000)
    mag = 20 * np.log10(np.abs(np.fft.rfft(est, n)) + 1e-9)
    mag -= np.median(mag[band])
    assert np.std(mag[band]) < 1.0, f"flat-system ripple {np.std(mag[band]):.2f} dB"


def test_staggered_preserves_relative_timing():
    """Three channels with different acoustic delays, measured in ONE capture
    with an unknown constant capture/playback offset. Relative delays must come
    back correctly."""
    sweep = make_sweep(f1=20, f2=20_000, duration=2.0, fs=FS)
    active = [0, 1, 2]
    sched = staggered_excitation(sweep, n_channels=3, groups=active, gap=1.0)

    # true per-channel delays (seconds): L and R equal, sub 4 ms later + farther
    delays = {0: 0.010, 1: 0.010, 2: 0.014}
    rooms = {ch: synth_room(delay=d) for ch, d in delays.items()}

    # Render the multichannel buffer through each channel's room into one mic,
    # then splice in an arbitrary constant capture latency common to all.
    mic = np.zeros(len(sched.buffer) + FS)
    for ch in active:
        played = sched.buffer[:, ch]
        resp = fftconvolve(played, rooms[ch])[: len(mic)]
        mic[: len(resp)] += resp
    latency = 733  # unknown constant offset in samples
    mic = np.concatenate([np.zeros(latency), mic])[: len(sched.buffer) + FS]

    irs, arrivals = extract_scheduled(mic, sched, sweep, length=int(0.05 * FS),
                                      pre=32, return_arrivals=True)

    # True relative timing = arrival minus that group's start (removes the
    # staggered buffer spacing). Compare *differences*.
    rel = {gi: arrivals[gi] - sched.starts[gi] for gi in arrivals}
    d_sub_vs_l = (rel[2] - rel[0]) / FS
    expected = delays[2] - delays[0]
    assert abs(d_sub_vs_l - expected) < 0.2e-3, (
        f"relative delay off: got {d_sub_vs_l*1e3:.2f} ms, want {expected*1e3:.2f} ms"
    )
    # L and R should land within a sample of each other.
    assert abs(rel[0] - rel[1]) <= 1


def test_clock_drift_correction():
    """A stretched recording (simulated 60 ppm capture/playback drift) is
    detected and resampled back onto the playback clock."""
    from scipy.signal import resample
    from corrector.sweep import estimate_drift, correct_clock_drift

    sweep = make_sweep(20, 20_000, 1.0, FS)
    sched = staggered_excitation(sweep, 3, [[0], [1], [2]], gap=1.0)
    room = np.zeros(2000)
    room[int(0.005 * FS)] = 1.0
    mic = np.zeros(len(sched.buffer) + FS)
    for ch in (0, 1, 2):
        r = fftconvolve(sched.buffer[:, ch], room)[: len(mic)]
        mic[: len(r)] += r
    drifted = resample(mic, int(round(len(mic) * (1 + 60e-6))))

    _, a0 = extract_scheduled(drifted, sched, sweep, length=int(0.05 * FS),
                              pre=8, return_arrivals=True)
    assert 40 < estimate_drift(sched, a0, sweep)[0] < 80         # ~60 ppm

    fixed, _ = correct_clock_drift(drifted, sched, sweep)
    _, a1 = extract_scheduled(fixed, sched, sweep, length=int(0.05 * FS),
                              pre=8, return_arrivals=True)
    rel = [a1[g] - sched.starts[g] for g in (0, 1, 2)]
    assert max(rel) - min(rel) <= 2                              # groups realign
