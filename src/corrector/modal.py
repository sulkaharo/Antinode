"""Common-acoustical-pole (CAP) modal decay cancellation.

A room's transfer function from any source to any seat is B(z)/A(z): the poles
A(z) are *common* to every source/seat pair (they are the room's eigenmodes —
frequency and damping), while the zeros B are position-specific. Pooling all the
measured impulse responses (L and R at every position) lets us estimate one
shared A(z); a per-channel cascade A(z)/A'(z) — same pole angles, *reduced radii*
— then shortens each mode's ring-down at **every seat at once**, something
magnitude EQ can never guarantee. Because A and A' both have all roots inside the
unit circle, the correction is minimum-phase → it adds no pre-ringing and no
latency (Mäkivirta/Karjalainen/Välimäki modal equalisation, adapted to pooled
multi-position estimation and an FIR runtime).

This is the piece conventional magnitude correction and our own inversion don't
do: they flatten the peak; this shortens the decay.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .analyze import next_pow2, _EPS

#: A bin counts as "damped" — and so protected from re-boosting — once the modal
#: prefilter cuts it by this much. Chosen at the edge of audibility for a narrow
#: notch, so the mask tracks the actual damping rather than a nominal skirt.
_MASK_CUT_DB = 3.0

_LN60 = 6.907755278982137        # -ln(1e-3) = ln(1000); 60 dB in nepers ×… (r^n=1e-3)


@dataclass
class Mode:
    f_hz: float
    t60_s: float
    t60_target_s: float
    q: float
    consistent: bool = True
    channels: set = field(default_factory=set)   # channels the correction applies to


def _decimate(ir, fs, fs_d_target):
    from scipy.signal import resample_poly
    D = max(1, int(round(fs / fs_d_target)))
    return resample_poly(np.asarray(ir, dtype=float), 1, D), fs / D


def _tail(h_d, fs_d, skip_s=0.050, max_s=0.7):
    """Modal tail: past the early reflections/zeros, noise-gated, unit-energy."""
    pk = int(np.argmax(np.abs(h_d)))
    lo = pk + int(round(skip_s * fs_d))
    hi = min(len(h_d), pk + int(round(max_s * fs_d)))
    if hi - lo < 32:
        return None
    seg = h_d[lo:hi]
    # noise gate: trim once the local RMS approaches the final-10% noise RMS
    noise = np.sqrt(np.mean(seg[int(0.9 * len(seg)):] ** 2)) + 1e-12
    win = max(16, int(0.05 * fs_d))
    for i in range(win, len(seg), win):
        if np.sqrt(np.mean(seg[i - win:i] ** 2)) < 2.0 * noise:
            seg = seg[:i]
            break
    if len(seg) < 32:
        return None
    return seg / (np.sqrt(np.sum(seg ** 2)) + 1e-12)


def _ar_poles(tails, order):
    """Common-denominator AR via pooled covariance (Prony) with ridge; one
    Steiglitz–McBride refinement. Returns the pole polynomial coefficients."""
    def solve(sigs):
        X, y = [], []
        for h in sigs:
            for n in range(order, len(h)):
                X.append(h[n - order:n][::-1])
                y.append(-h[n])
        if len(X) < order + 4:
            return None
        X = np.asarray(X)
        y = np.asarray(y)
        lam = 1e-3 * np.trace(X.T @ X) / order
        if not np.isfinite(lam) or lam <= 1e-18:
            return None
        a = np.linalg.solve(X.T @ X + lam * np.eye(order), X.T @ y)
        return np.concatenate([[1.0], a])                 # 1 + a1 z^-1 + …

    apoly = solve(tails)
    if apoly is None:
        return None
    # one Steiglitz–McBride iteration: prefilter by 1/Â, re-solve
    from scipy.signal import lfilter
    pref = [lfilter([1.0], apoly, h) for h in tails]
    apoly2 = solve(pref)
    if apoly2 is not None and np.all(np.abs(np.roots(apoly2)) < 1.0):
        return apoly2
    return apoly


def _refine_freq(tails, fs_d, f0, span=8.0):
    """Snap an AR frequency estimate to the true spectral peak of the pooled modal
    tails within ±span Hz (parabolic-interpolated). AR nails *which* modes exist
    but its exact frequency drifts for the higher ones; the spectrum is exact."""
    nfft = 8192
    p = np.zeros(nfft // 2 + 1)
    for h in tails:
        p += np.abs(np.fft.rfft(h, nfft)) ** 2
    fr = np.fft.rfftfreq(nfft, 1.0 / fs_d)
    band = np.where((fr >= f0 - span) & (fr <= f0 + span))[0]
    if len(band) < 3:
        return f0
    i = band[int(np.argmax(p[band]))]
    if 0 < i < len(p) - 1:
        a, b, c = p[i - 1], p[i], p[i + 1]
        denom = a - 2.0 * b + c
        d = 0.5 * (a - c) / denom if abs(denom) > 1e-30 else 0.0
        return float(fr[i] + np.clip(d, -0.5, 0.5) * (fr[1] - fr[0]))
    return float(fr[i])


def _poles_to_modes(apoly, fs_d, f_lo, f_hi, t60_min, q_min):
    out = []
    for z in np.roots(apoly):
        if z.imag <= 1e-9:                                # keep one of each conj pair
            continue
        r, th = abs(z), np.angle(z)
        if r >= 0.9995 or r <= 0.0:
            continue
        f = th * fs_d / (2.0 * np.pi)
        t60 = -_LN60 / (fs_d * np.log(r))
        if t60 <= 0:
            continue
        bw = 2.2 / t60
        q = f / bw if bw > 0 else 0.0
        if f_lo <= f <= f_hi and t60 >= t60_min and q >= q_min:
            out.append((f, t60, q))
    return out


#: Frequency-dependent modal-decay audibility thresholds (s) at octave centres —
#: Fazenda, Stephenson & Goldberg, JASA 137(3):1088-1098, 2015. Below this curve a
#: room mode's decay is not audibly distinct from the programme, so damping it further
#: wastes headroom and adds phase shift for no perceptual gain.
_FAZENDA_HZ = np.array([32.0, 63.0, 125.0, 250.0])
_FAZENDA_T60_S = np.array([0.90, 0.51, 0.30, 0.12])


def modal_decay_threshold_s(f_hz: float) -> float:
    """Audible T60 threshold (s) at `f_hz`, interpolated on log-frequency."""
    return float(np.interp(np.log2(max(float(f_hz), 1e-6)),
                           np.log2(_FAZENDA_HZ), _FAZENDA_T60_S))


def estimate_common_poles(irs_by_channel: dict, fs: int, *, f_lo=25.0, f_hi=220.0,
                          order=48, fs_d_target=1000.0, t60_min=None, q_min=5.0,
                          n_max=8, t60_goal=None, max_notch_db=12.0,
                          perceptual_threshold: bool = True) -> list:
    """Estimate the room's common low-frequency modes from pooled IRs.

    irs_by_channel: {channel: [ir_pos1, ir_pos2, …]}. Returns a list of `Mode`,
    strongest (longest-ringing) first, each already assigned a decay target and
    the channels it should be applied to (per-channel excitation gate).

    When `perceptual_threshold=True` (default) and `t60_min`/`t60_goal` are not
    overridden, each candidate mode is gated and targeted against Fazenda et al.
    (2015)'s frequency-dependent audibility threshold rather than a flat T60 —
    avoiding unnecessary cuts on inaudible sub-bass decay while catching audible
    upper-bass ringing.
    """
    tails, per_ch = [], {}
    for ch, irs in irs_by_channel.items():
        per_ch[ch] = []
        for ir in irs:
            h_d, fs_d = _decimate(ir, fs, fs_d_target)
            t = _tail(h_d, fs_d)
            if t is not None:
                tails.append(t)
                per_ch[ch].append(t)
    if len(tails) < 2:
        return []
    apoly = _ar_poles(tails, order)
    if apoly is None:
        return []
    _, fs_d = _decimate(irs_by_channel[next(iter(irs_by_channel))][0], fs, fs_d_target)
    # AR gives accurate mode FREQUENCIES; its pole radius (hence T60) is biased, so
    # only the frequencies are trusted (loose gate here) and the actual decay is
    # measured from the band-filtered Schroeder T20 below.
    cand = _poles_to_modes(apoly, fs_d, f_lo, f_hi, t60_min=0.02, q_min=0.5)
    if not cand:
        return []
    half_a = _ar_poles(tails[0::2], order)
    half_b = _ar_poles(tails[1::2], order)
    fa = [f for f, _, _ in _poles_to_modes(half_a, fs_d, f_lo, f_hi, 0.02, 0.5)] if half_a is not None else []
    fb = [f for f, _, _ in _poles_to_modes(half_b, fs_d, f_lo, f_hi, 0.02, 0.5)] if half_b is not None else []

    def consistent(f):
        return (any(abs(x - f) <= 2.0 for x in fa)) and (any(abs(x - f) <= 2.0 for x in fb))

    all_irs = [ir for irs in irs_by_channel.values() for ir in irs]
    n_keep = n_max if len(next(iter(irs_by_channel.values()))) > 1 else max(3, n_max - 3)
    strict = len(tails) >= 4                              # enough data to trust split-half
    r_max = 10.0 ** (max_notch_db / 20.0)
    modes = []
    for f_ar, t60_ar, _ in cand:
        cons = consistent(f_ar)
        if strict and not cons:                          # reject unstable/spurious poles
            continue
        f = _refine_freq(tails, fs_d, f_ar)              # snap to the true spectral peak
        bw_f = max(8.0, 6.6 / max(t60_ar, 0.2))          # T20 filter bandwidth
        t20s = [x for x in (_t20_at(ir, fs, f, bw_f) for ir in all_irs) if x > 0]
        if not t20s:
            continue
        t60 = float(np.median(t20s))                     # MEASURED decay (accurate)
        q = f * t60 / 2.2
        if t60_min is not None:
            min_here = float(t60_min)
        elif perceptual_threshold:
            min_here = modal_decay_threshold_s(f)
        else:
            min_here = 0.35
        if t60_goal is not None:
            goal_here = float(t60_goal)
        elif perceptual_threshold:
            goal_here = 0.75 * modal_decay_threshold_s(f)
        else:
            goal_here = 0.25
        if t60 < min_here or q < q_min:                  # only genuinely audible ringing modes
            continue
        m = Mode(f_hz=f, t60_s=t60, t60_target_s=max(goal_here, t60 / r_max),
                 q=q, consistent=cons)
        for ch, irs in irs_by_channel.items():           # per-channel excitation gate
            ct = [x for x in (_t20_at(ir, fs, f, bw_f) for ir in irs) if x > 0]
            if ct and float(np.median(ct)) >= min_here:
                m.channels.add(ch)
        if m.channels:
            modes.append(m)
    # merge near-duplicate poles (same physical mode split by the AR fit)
    modes.sort(key=lambda m: m.f_hz)
    merged = []
    for m in modes:
        if merged and abs(m.f_hz - merged[-1].f_hz) < 5.0:
            if m.t60_s > merged[-1].t60_s:               # keep the longer-ringing estimate
                merged[-1] = m
        else:
            merged.append(m)
    merged.sort(key=lambda m: -m.t60_s)                  # longest ring first
    return merged[:n_keep]


#: In-band peak-to-noise a decay must show before a T20 is believed, dB.
#:
#: Calibrated against both a synthetic mode of known T60 and this project's real measurements.
#: Synthetic: exact to ~50 dB, and at 40 dB it returned 2.3 s for a 0.8 s decay -- the noise tail
#: adds a slow, straight-looking segment the fit is happy to call a long decay. Real room sweeps
#: at the listening position measure 53-73 dB, so refusing below 45 costs nothing real and rules
#: out the band where the answer is confidently wrong.
_MIN_SNR_DB = 45.0


def _t20_at(ir, fs, f, bw, want_quality: bool = False):
    """Band-filtered Schroeder T20 (s) at frequency f — decay time, robust to level.

    With `want_quality`, returns (t20_s, snr_db). 0.0 means "cannot be measured here", which is
    NOT the same as "decays quickly".

    The integration is TRUNCATED at the noise floor before the fit (the essence of Lundeby's
    method, ISO 3382's recommendation). Without that, this is measuring the wrong thing in the
    one case that matters. A backward Schroeder integral always falls to -inf at the end of the
    record whatever the noise -- the last samples carry almost no cumulative energy -- so "the EDC
    dropped a long way" says nothing about SNR, and integrating a noise tail adds a slow,
    straight-looking segment that the fit happily reports as a long decay. Measured on a 0.8 s
    synthetic mode: at moderate noise this returned 2.34 s while looking perfectly healthy.

    The failure is directional in the worst possible way for this project. An ATTENUATED mode
    decays from a lower peak into the SAME floor, so a correction that successfully quietened a
    mode makes the ringing look LONGER. Any before/after decay comparison is exposed to it.
    """
    from scipy.signal import butter, sosfiltfilt
    bad = (0.0, 0.0)
    lo = max(1.0, f - bw / 2.0)
    hi = min(fs / 2.0 - 1.0, f + bw / 2.0)
    try:
        # SOS (not b,a): a 4th-order bandpass at ~0.002·Nyquist is numerically
        # unstable in transfer-function form and overflows.
        sos = butter(4, [lo / (fs / 2.0), hi / (fs / 2.0)], "band", output="sos")
        x = sosfiltfilt(sos, np.asarray(ir, dtype=float))
    except Exception:
        return bad if want_quality else 0.0
    pk = int(np.argmax(np.abs(x)))
    x = x[pk:]
    if x.size < int(0.05 * fs):
        return bad if want_quality else 0.0
    # NORMALISE before measuring anything. These impulse responses arrive at whatever absolute
    # scale the capture chain produced -- a real one here peaks around 4e-6 -- and _EPS is
    # 1e-12, so an epsilon added for numerical safety silently BECAME the noise floor: a
    # measurement with 65 dB of real headroom reported 13 dB and was refused. Scale-free from
    # here on, so the guard measures the recording and not the units.
    peak_amp = float(np.max(np.abs(x)))
    if peak_amp <= 0.0:
        return bad if want_quality else 0.0
    x = x / peak_amp

    # Noise floor from the last tenth of the record, against the peak. Both in-band, so this is
    # the ratio the fit actually has to work with -- an 8 Hz analysis band rejects all but a tiny
    # fraction of a broadband floor, which is why a raw wideband SNR flatters it.
    env2 = x ** 2
    noise = float(np.mean(env2[int(len(env2) * 0.9):]))
    snr_db = 10.0 * np.log10(1.0 / noise) if noise > 0 else 200.0
    if snr_db < _MIN_SNR_DB:
        return (0.0, snr_db) if want_quality else 0.0

    # Truncate at the FIRST crossing down through 5 dB above the floor, not the last. Noise
    # fluctuates above any threshold occasionally, so "the last sample that was loud" is almost
    # the end of the record however quiet the tail is -- which is no truncation at all, and is
    # why this returned 2.34 s for a 0.8 s decay at 52 dB SNR. The smoothing window spans a few
    # cycles of the mode itself, or the envelope of a 40 Hz tone is mostly its own zero
    # crossings.
    win = max(1, int(fs * max(0.05, 3.0 / max(f, 1.0))))
    sm = np.convolve(env2, np.ones(win) / win, mode="same")
    thresh = noise * 10.0 ** (5.0 / 10.0)
    below = np.nonzero(sm[: len(sm) - win] <= thresh)[0]
    end = int(below[0]) if below.size else len(x)
    if end < int(0.05 * fs):
        return (0.0, snr_db) if want_quality else 0.0
    x = x[:end]

    e = np.cumsum(x[::-1] ** 2)[::-1]
    edc = 10.0 * np.log10(e / (e.max() + _EPS) + _EPS)
    t = np.arange(len(edc)) / fs
    m = (edc <= -5.0) & (edc >= -25.0)
    if m.sum() < 8:
        return (0.0, snr_db) if want_quality else 0.0
    slope = np.polyfit(t[m], edc[m], 1)[0]               # dB/s (negative)
    if slope >= 0:
        return (0.0, snr_db) if want_quality else 0.0
    t20 = 3.0 * (20.0 / -slope)
    return (t20, snr_db) if want_quality else t20


def cap_sections(modes: list, channel: int, fs: int) -> list:
    """The modal decay shaping for `channel` as BIQUAD sections: [{f_hz, b, a}, ...].

    Same design as design_cap_fir has always used -- a zero on the room's pole and a new pole at
    a shorter decay -- but shipped as the IIR it actually is, instead of being rendered into a
    16384-tap FIR.

    Why that matters, and it is not tidiness. A 36 Hz mode with T60 ~1 s has a -3 dB bandwidth of
    about 2.2 Hz (BW ~ 2.2/T60), while a 16k-tap FIR at 48 kHz resolves ~2.9 Hz. The filter
    cannot place a zero INSIDE the mode; it can only approximate it, and the cheapest way for an
    approximation to satisfy a magnitude cost function is to pull the whole region down. That is
    the mechanism behind a correction that shortened modal decay 15% while taking 8-10 dB of deep
    bass with it. A pole is exact at any frequency, costs five coefficients, and gives the tap
    budget back to the broadband correction.

    Published ground, and deliberately so: Karjalainen, Makivirta, Antsalo and Valimaki, "Modal
    Equalization of Loudspeaker-Room Responses at Low Frequencies" (JAES 2003). The Genelec
    patents on it (US 7,286,674 / US 7,742,607, priority 2001-02) have expired.

    The gain normalisation is unity at DC, so this stage changes DECAY and not level -- the level
    it does remove at the mode's own peak is what the downstream magnitude inversion then sees as
    a smooth response and restores. Cost moves from seat level to driver excursion, which the
    excursion ceiling already governs.
    """
    out = []
    for m in modes:
        if channel not in m.channels or not m.consistent:
            continue
        th = 2.0 * np.pi * m.f_hz / fs
        r = np.exp(-_LN60 / (fs * m.t60_s))              # the room's pole
        rp = np.exp(-_LN60 / (fs * m.t60_target_s))      # where we want it
        b = np.array([1.0, -2.0 * r * np.cos(th), r * r])
        a = np.array([1.0, -2.0 * rp * np.cos(th), rp * rp])
        b = b * (a.sum() / b.sum())                      # unity at DC
        out.append({"f_hz": float(m.f_hz), "t60_s": float(m.t60_s),
                    "t60_target_s": float(m.t60_target_s),
                    "b": [float(x) for x in b], "a": [float(x) for x in a]})
    return out


def cap_sos(sections: list) -> np.ndarray:
    """`cap_sections` output as a plain SOS array for scipy. Empty -> shape (0, 6).

    The sections carry their frequency and decay alongside the coefficients, because a profile
    that stores them should be readable by a human and checkable against the room it was designed
    for. scipy wants six bare numbers per row, so the two forms are kept apart rather than one
    being bent into the other.
    """
    if not sections:
        return np.zeros((0, 6))
    return np.asarray([[*sc["b"], *sc["a"]] for sc in sections], dtype=float)


def cap_no_boost_mask(sections: list, fs: int, nfft: int) -> np.ndarray:
    """Where the shaping attenuates, so a later magnitude stage cannot re-install the pole.

    Computed from the sections EXACTLY (sosfreqz), not from a rendered FIR -- the point of
    moving to biquads is that there is no rendering error to inherit.
    """
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    if not sections:
        return np.zeros(len(freqs))
    from scipy.signal import sosfreqz
    _, H = sosfreqz(cap_sos(sections), worN=freqs, fs=fs)
    db = 20.0 * np.log10(np.abs(H) + 1e-12)
    return np.clip((db <= -_MASK_CUT_DB).astype(float), 0.0, 1.0)


def design_cap_fir(modes: list, channel: int, fs: int, taps: int = 16384,
                   nfft: int | None = None):
    """Build the minimum-phase radius-reduction FIR for `channel`, plus a
    no-boost mask (on the design rfft grid) marking the corrected modes so the
    downstream inversion doesn't re-install the pole with a narrow boost.

    Returns (cap_fir or None, no_boost_mask). cap_fir peaks at n=0 (no latency)."""
    from scipy.signal import sosfilt
    mine = [m for m in modes if channel in m.channels and m.consistent]
    nfft = nfft or next_pow2(taps * 4)
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    mask = np.zeros(len(freqs))
    if not mine:
        return None, mask
    sos = []
    for m in mine:
        th = 2.0 * np.pi * m.f_hz / fs
        r = np.exp(-_LN60 / (fs * m.t60_s))
        rp = np.exp(-_LN60 / (fs * m.t60_target_s))
        b = np.array([1.0, -2.0 * r * np.cos(th), r * r])
        a = np.array([1.0, -2.0 * rp * np.cos(th), rp * rp])
        g = a.sum() / b.sum()                            # unity at DC
        sos.append([b[0] * g, b[1] * g, b[2] * g, a[0], a[1], a[2]])
    imp = np.zeros(taps)
    imp[0] = 1.0
    fir = sosfilt(np.asarray(sos), imp)
    fade = min(taps // 8, 1024)                          # tame truncation
    fir[-fade:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(fade) / fade))
    # The mask exists for exactly one reason: a later magnitude stage must not boost a
    # pole back up that this prefilter just damped. So derive it from what the filter
    # ACTUALLY attenuates rather than from a nominal bandwidth. It previously spanned
    # +-1.5 * (2.2 / t60_target) — the bandwidth of the *shortened* decay, which is far
    # wider than the narrow pole being damped: a 35 Hz mode masked 24-46 Hz while the
    # prefilter cut 11.6 dB at 35 Hz and only 1.7 dB at 30 Hz. That forbade boost across
    # most of an octave, so a genuine broadband bass dip under a mode could never be
    # lifted and the correction read as flat through the low bass.
    H = 20.0 * np.log10(np.abs(np.fft.rfft(fir, nfft)) + 1e-12)
    mask = (H <= -_MASK_CUT_DB).astype(float)
    return fir, np.clip(mask, 0.0, 1.0)


def modal_decay_report(irs: list, fs: int, modes: list, fir=None,
                       n_boot: int = 400, seed: int = 0) -> dict:
    """Per-mode median T20 (s) across positions, optionally through a correction FIR.

    The before/after validation metric -- now with an interval, because it was being quoted
    without one. The UMIK-1's own noise floor at 25-40 Hz plus whatever the house is doing puts
    real variance on a decay estimate, and "-15% median" over five modes and a handful of
    positions is not obviously outside it. `ci_lo_s`/`ci_hi_s` are a percentile bootstrap over
    the positions; with a single position there is nothing to resample and they equal the point
    estimate, which is itself the honest answer.

    `n` is how many positions produced a USABLE fit. Positions where the energy-decay curve
    flattens into the noise before the fit window are excluded rather than averaged in -- see
    _t20_at. A mode reported from one position of five is a much weaker claim than one reported
    from five, and the caller can now see which it has.
    """
    from scipy.signal import fftconvolve
    rng = np.random.default_rng(seed)
    out = {}
    for m in modes:
        bw = max(8.0, 3.0 * (2.2 / m.t60_s))
        vals, floors = [], []
        for ir in irs:
            x = fftconvolve(ir, fir)[:len(ir)] if fir is not None else ir
            v, usable = _t20_at(x, fs, m.f_hz, bw, want_quality=True)
            floors.append(usable)
            if v > 0:
                vals.append(v)
        if not vals:
            continue
        a = np.asarray(vals, float)
        point = float(np.median(a))
        if a.size > 1:
            boot = np.median(rng.choice(a, size=(int(n_boot), a.size), replace=True), axis=1)
            lo, hi = (float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5)))
        else:
            lo = hi = point
        out[round(m.f_hz, 1)] = {"t20_s": point, "t20_max_s": float(np.max(a)),
                                 "ci_lo_s": lo, "ci_hi_s": hi,
                                 "n": int(a.size), "n_offered": int(len(irs)),
                                 # Worst in-band peak-to-noise across positions, dB. This is the
                                 # ratio the fit actually had to work with.
                                 "snr_db": float(np.min(floors)) if floors else 0.0}
    return out
