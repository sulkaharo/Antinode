"""Crossover alignment between the low-frequency path and the mains.

When bass is handled by a separate signal path (a subwoofer, or a mono-folded
low-frequency channel), that path has to arrive time-aligned and in the right
polarity or the crossover region cancels instead of summing. This is the oldest
problem in subwoofer integration and the fix is correspondingly old: measure when
each path arrives, delay the early one, and check the polarity.

We derive the delay from **measured arrival times at the listening position** — time
of flight plus whatever latency the filters add — rather than searching for the delay
that best combines a set of measured seats. Two reasons, one practical and one
principled:

* practical: a single arrival measurement is robust, needs one position, and cannot
  overfit; a search across seats can land on a compromise that is wrong everywhere.
* principled: the alignment is a property of the signal paths (their delays), not of
  the room, so it should be measured as one.

The crossover-region check is retained, but as *validation*: if the aligned sum still
dips, we say so and the caller falls back to full-range mains rather than shipping a
suck-out.
"""
from __future__ import annotations

import numpy as np


def _arrival_samples(ir: np.ndarray, fs: int, f_hi: float = 200.0) -> float:
    """Sub-sample arrival time of a low-frequency path.

    Low-passed first: a broadband peak-pick on a band-limited path is dominated by
    whatever high-frequency content leaked through, and the quantity we want is when
    the *bass* arrives. Parabolic interpolation gives sub-sample resolution, which
    matters because a 0.1 ms error is several degrees of phase at the crossover.
    """
    from scipy.signal import butter, sosfiltfilt
    x = np.asarray(ir, dtype=float)
    if x.size < 32:
        return 0.0
    sos = butter(4, min(f_hi / (fs / 2), 0.99), btype="low", output="sos")
    env = np.abs(sosfiltfilt(sos, x))
    k = int(np.argmax(env))
    if 0 < k < len(env) - 1:                       # parabolic sub-sample refinement
        a, b, c = env[k - 1], env[k], env[k + 1]
        den = a - 2.0 * b + c
        if abs(den) > 1e-30:
            k = k + 0.5 * (a - c) / den
    return float(k)


def group_delay_ms(fir: np.ndarray, fs: int, f_lo: float = 30.0,
                   f_hi: float = 150.0) -> float:
    """Mean group delay of a filter across the bass band, in ms — the delay the filter
    itself contributes, which has to be counted alongside acoustic time of flight."""
    h = np.asarray(fir, dtype=float)
    if h.size < 8:
        return 0.0
    nfft = 1 << int(np.ceil(np.log2(max(h.size * 2, 1024))))
    H = np.fft.rfft(h, nfft)
    Hn = np.fft.rfft(h * np.arange(h.size), nfft)
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    band = (f >= f_lo) & (f <= f_hi)
    if not band.any():
        return 0.0
    gd = np.real(Hn[band] / (H[band] + 1e-30)) / fs
    return float(np.median(gd) * 1e3)


#: How much filter group delay may be compensated. Generous, because the quantity is known exactly
#: and the alternative is a hole in the crossover; a filter needing more than this is broken, not
#: long. For scale, the appliance's engines already buffer ~85 ms at 4096 samples.
FILTER_DELAY_CEILING_MS = 250.0


def align_crossover(seat_irs: dict, main_firs: dict, lf_firs: dict, fs: int,
                    f_xo: float, sources=(0, 1), max_delay_ms: float = 30.0):
    """Delay and polarity for the low-frequency path, from measured arrivals.

    seat_irs: {source -> impulse response} at the listening position.
    main_firs / lf_firs: the correction filters on each path (their own group delay is
    part of the total, so it is included rather than assumed equal).

    Returns (delay_ms, invert, ok, detail). `delay_ms` is applied to whichever path is
    early — reported as a non-negative delay for the LF path, which is the usual case
    because low-frequency filters are longer. `ok` is False when the aligned sum still
    dips through the crossover, in which case the caller should not use the split.
    """
    srcs = [s for s in sources if s in seat_irs]
    if not srcs:
        return 0.0, False, False, {"reason": "no measurement at the listening position"}

    # acoustic arrival of the bass at the seat, averaged over the contributing sources
    arr = float(np.mean([_arrival_samples(seat_irs[s], fs) for s in srcs])) / fs * 1e3
    main_gd = float(np.mean([group_delay_ms(main_firs[s], fs) for s in srcs
                             if s in main_firs])) if main_firs else 0.0
    lf_gd = float(np.mean([group_delay_ms(lf_firs[s], fs) for s in srcs
                           if s in lf_firs])) if lf_firs else 0.0
    # both paths share the same acoustic arrival here (same loudspeakers), so what is
    # left is the difference the filters introduce.
    #
    # That difference is DETERMINISTIC: it is the group delay of filters this program designed,
    # measured from their own coefficients, not an estimate from a room measurement. Capping it at
    # `max_delay_ms` -- a limit meant to stop a bad acoustic estimate running away -- refuses to
    # compensate a delay we created ourselves, and the residual lands squarely in the crossover.
    # A mode-null drive is a long filter: 43.9 ms against a 30 ms cap left 13.9 ms uncompensated,
    # a 10.2 dB dip through 80 Hz, and the whole stage was then discarded as "crossover would suck
    # out" -- so the better the LF filter, the more certainly it was thrown away.
    #
    # The ceiling stays, far enough out to catch a pathological filter rather than a long one.
    delta = main_gd - lf_gd
    ceiling = max(float(max_delay_ms), min(abs(delta), FILTER_DELAY_CEILING_MS))
    delay_ms = float(np.clip(delta, 0.0, ceiling))
    lead_ms = float(np.clip(-delta, 0.0, ceiling))        # mains early instead

    # Choose the polarity and trim the delay by the SUM they produce, rather than guessing both
    # and only checking afterwards. `_check_sum` was already the arbiter; it simply was not allowed
    # to decide anything. The guess it replaced took the inner product of the two paths WITHOUT
    # applying the delay -- so it judged the polarity of two signals 42 ms apart, and on this room
    # it chose the flip that turned a 4.3 dB crossover dip into 23.6 dB and then vetoed the stage
    # for the dip it had just created.
    #
    # The group-delay figure stays as the centre of the search: it is exact for the bulk delay and
    # only the residual phase is in question, so a couple of milliseconds either side is enough.
    base = delay_ms - lead_ms
    best = None
    for inv in (False, True):
        for trim in np.arange(-3.0, 3.0 + 1e-9, 0.25):
            ok_i, det_i = _check_sum(seat_irs, main_firs, lf_firs, fs, f_xo, srcs,
                                     base + float(trim), inv)
            dip = det_i.get("crossover_dip_db", 1e9)
            if best is None or dip < best[0]:
                best = (dip, float(trim), inv, ok_i, det_i)
    _dip, trim, invert, ok, detail = best
    if trim >= 0:
        delay_ms += trim
    else:
        lead_ms += -trim
    detail["alignment_trim_ms"] = round(float(trim), 3)
    detail.update({"arrival_ms": round(arr, 3), "main_group_delay_ms": round(main_gd, 3),
                   "lf_group_delay_ms": round(lf_gd, 3),
                   "mains_delay_ms": round(lead_ms, 3)})
    return delay_ms, invert, ok, detail


def _bands(fs: int, f_xo: float, nfft: int):
    from scipy.signal import butter, freqz
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    b_lp, a_lp = butter(2, f_xo / (fs / 2), "low")
    b_hp, a_hp = butter(2, f_xo / (fs / 2), "high")
    lp = freqz(b_lp, a_lp, worN=freqs, fs=fs)[1] ** 2      # LR4 = Butterworth squared
    hp = freqz(b_hp, a_hp, worN=freqs, fs=fs)[1] ** 2
    return freqs, lp, hp


def _paths(seat_irs, main_firs, lf_firs, fs, f_xo, srcs, nfft=1 << 14):
    freqs, lp, hp = _bands(fs, f_xo, nfft)
    main = np.zeros(freqs.size, dtype=complex)
    low = np.zeros(freqs.size, dtype=complex)
    for s in srcs:
        if s not in seat_irs:
            continue
        H = np.fft.rfft(np.asarray(seat_irs[s], float), nfft)
        wl = np.fft.rfft(np.asarray(lf_firs[s], float), nfft) if s in lf_firs else 1.0
        low += lp * wl * H
        # A source with no main-path correction is LF-ONLY -- a subwoofer. It has no high-passed
        # branch to contribute, and adding one credits the crossover with output the speaker
        # cannot make.
        if s in main_firs:
            main += hp * np.fft.rfft(np.asarray(main_firs[s], float), nfft) * H
    return freqs, main, low


def _polarity_opposed(seat_irs, main_firs, lf_firs, fs, f_xo, srcs) -> bool:
    freqs, main, low = _paths(seat_irs, main_firs, lf_firs, fs, f_xo, srcs)
    band = (freqs >= f_xo * 0.7) & (freqs <= f_xo * 1.4)
    if not band.any():
        return False
    # a negative real inner product through the crossover means the paths oppose
    return bool(np.real(np.vdot(main[band], low[band])) < 0.0)


def _check_sum(seat_irs, main_firs, lf_firs, fs, f_xo, srcs, delay_ms, invert,
               max_dip_db: float = 3.0):
    """Validate the aligned sum through the crossover. Not a search — a veto."""
    freqs, main, low = _paths(seat_irs, main_firs, lf_firs, fs, f_xo, srcs)
    ph = np.exp(-2j * np.pi * freqs * (delay_ms * 1e-3))
    tot = main + (-1.0 if invert else 1.0) * ph * low
    band = (freqs >= f_xo * 0.5) & (freqs <= f_xo * 2.0)
    if not band.any():
        return True, {}
    mag = 20.0 * np.log10(np.abs(tot[band]) + 1e-30)
    ref = 20.0 * np.log10(np.abs(np.abs(main[band]) + np.abs(low[band])) + 1e-30)
    dip = float(np.max(ref - mag))
    return dip <= max_dip_db, {"crossover_dip_db": round(dip, 2)}
