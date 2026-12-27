"""Spectral analysis of impulse responses.

Provides the transfer function, fractional-octave magnitude smoothing, and the
minimum-phase / excess-phase (all-pass) decomposition that underpins mixed-phase
correction (a mixed-phase corrector addresses both; pure minimum-phase EQ cannot
touch the excess-phase group delay).

The excess phase is the part of a room response that is *not* minimum phase.
Following Neely & Allen (1979) it is generally not invertible without pre-
ringing, so the design stage only ever inverts a bounded amount of it.
"""

from __future__ import annotations

import numpy as np

_EPS = 1e-12


def next_pow2(n: int) -> int:
    return 1 << int(np.ceil(np.log2(max(1, n))))


def transfer_function(ir: np.ndarray, fs: int, nfft: int | None = None):
    """Return (freqs, complex spectrum) of an impulse response."""
    if nfft is None:
        nfft = next_pow2(len(ir) * 2)
    H = np.fft.rfft(ir, nfft)
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    return f, H


def magnitude_db(H: np.ndarray) -> np.ndarray:
    return 20.0 * np.log10(np.abs(H) + _EPS)


def group_delay_ms(ir: np.ndarray, fs: int, nfft: int | None = None):
    """Group delay (ms) vs frequency, via the standard FFT method."""
    if nfft is None:
        nfft = next_pow2(len(ir) * 2)
    n = np.arange(len(ir))
    H = np.fft.rfft(ir, nfft)
    Hn = np.fft.rfft(ir * n, nfft)
    gd = np.real(Hn / (H + _EPS)) / fs
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    return f, gd * 1e3


def _smooth_loggrid(freqs, values, frac_of_f, n_grid: int = 1024):
    """Log-frequency Gaussian smoothing where the 1/N-octave fraction may vary
    with frequency. Works on a log-spaced grid (fast), then interpolates back.

    frac_of_f: callable f_hz -> octave-fraction denominator (larger = finer).
    """
    f = np.asarray(freqs, dtype=float)
    pos = f > 0
    fp = f[pos]
    gf = np.geomspace(fp[0] if fp[0] > 0 else fp[1], fp[-1], n_grid)
    lg = np.log2(gf)
    v = np.interp(np.log2(gf), np.log2(fp), values[pos])

    frac = np.asarray(frac_of_f(gf), dtype=float)
    sigma = 1.0 / (frac * 2.355)  # octave FWHM -> sigma in octaves
    out_grid = np.empty_like(v)
    for i in range(n_grid):
        w = np.exp(-0.5 * ((lg - lg[i]) / sigma[i]) ** 2)
        out_grid[i] = np.sum(w * v) / np.sum(w)

    out = np.array(values, dtype=float)
    out[pos] = np.interp(np.log2(fp), lg, out_grid)
    return out


def smooth_fractional_octave(freqs: np.ndarray, mag_db: np.ndarray,
                             fraction: float = 6.0) -> np.ndarray:
    """1/`fraction`-octave smoothing (constant fraction across frequency)."""
    return _smooth_loggrid(freqs, mag_db, lambda f: np.full_like(f, fraction))


def erb_hz(freqs: np.ndarray) -> np.ndarray:
    """Equivalent Rectangular Bandwidth of the auditory filter at each frequency,
    in Hz: ERB = 24.7·(4.37·f/kHz + 1) (Glasberg & Moore, Hear. Res. 47, 1990).

    Note the *relative* resolution this implies is the opposite of fixed-fraction
    smoothing: ~1/2 octave at 100 Hz widening in absolute terms but narrowing in
    octaves to ~1/6 octave at 10 kHz. Detail finer than this is not resolved as
    spectral shape by the ear.
    """
    f = np.asarray(freqs, dtype=float)
    return 24.7 * (4.37 * f / 1000.0 + 1.0)


def smooth_erb(freqs: np.ndarray, mag_db: np.ndarray,
               domain: str = "power") -> np.ndarray:
    """Smooth to auditory (ERB) resolution — i.e. what the ear resolves as spectral
    shape, rather than an arbitrary fixed octave fraction.

    A Gaussian of FWHM w octaves spans ≈ f·w·ln2 Hz, so matching it to ERB(f)
    means an octave-fraction denominator of f·ln2/ERB(f).
    """
    def frac(f):
        f = np.maximum(np.asarray(f, dtype=float), _EPS)
        return np.maximum(f * np.log(2.0) / erb_hz(f), 0.5)

    if domain == "power":
        p = _smooth_loggrid(freqs, 10.0 ** (np.asarray(mag_db, float) / 10.0), frac)
        return 10.0 * np.log10(np.maximum(p, 1e-12))
    return _smooth_loggrid(freqs, np.asarray(mag_db, float), frac)


#: The band every displayed response curve is levelled against: wide, mid-range, above the room's
#: modal mess and below a tweeter's rolloff.
REF_BAND = (200.0, 2000.0)


def reference_level(freqs, db, band: tuple = REF_BAND) -> float:
    """The dB offset that puts `db` on the display's 0 dB reference: its median across `band`.

    ONE owner for a decision that had seven. `spatial_stats` returns ABSOLUTE dB, so any curve drawn
    without this encodes how loud the excitation happened to be -- which is how the Correct tab's
    before/after came to sit 18 dB low the moment the measurement path changed, against a target
    curve that is always at 0 dB. It also decides whether a subwoofer plots on the same axis as the
    mains or 45 dB above them (see gui_imgui._compute_fr, which levels a whole SET against one
    reference rather than each curve against itself).

    Returns 0.0 when the band is empty, so a caller never shifts a curve by a NaN.
    """
    import numpy as np
    f = np.asarray(freqs, dtype=float)
    d = np.asarray(db, dtype=float)
    m = (f >= float(band[0])) & (f <= float(band[1])) & np.isfinite(d)
    return float(np.median(d[m])) if m.any() else 0.0


def smooth_variable_octave(freqs: np.ndarray, mag_db: np.ndarray,
                           frac_lo: float = 12.0, frac_hi: float = 1.0,
                           f_lo: float = 150.0, f_hi: float = 4000.0,
                           domain: str = "power") -> np.ndarray:
    """Psychoacoustic smoothing: fine (1/`frac_lo`-oct) in the bass, broadening
    to 1/`frac_hi`-oct above `f_hi`.

    The bass default is intentionally fine (1/12 oct at/below `f_lo`) so high-Q
    room modes (bandwidths of a few Hz) are read at their true depth rather than
    averaged away — the single biggest lever for modal correction. Narrowband
    position-specific nulls are kept safe by the spatial variance weighting, not
    by coarse smoothing.

    domain='power' smooths in the energy domain (deep interference nulls barely
    dent the average — the correct behaviour when the result drives an inversion);
    'db' smooths log-magnitude (better for display only).
    """
    def frac(f):
        t = np.clip((np.log2(np.maximum(f, _EPS)) - np.log2(f_lo)) /
                    (np.log2(f_hi) - np.log2(f_lo)), 0.0, 1.0)
        return frac_lo * (1 - t) + frac_hi * t

    if domain == "power":
        p = _smooth_loggrid(freqs, 10.0 ** (mag_db / 10.0), frac)
        return 10.0 * np.log10(np.maximum(p, 1e-12))
    return _smooth_loggrid(freqs, mag_db, frac)


def smooth_from_t60(freqs: np.ndarray, mag_db: np.ndarray, *,
                    t60_s: float = 0.45, f_schroeder: float = 250.0,
                    domain: str = "power") -> np.ndarray:
    """Physics-derived smoothing: modal bandwidth below Schroeder, ERB above.

    Below the Schroeder frequency a room's eigenmodes have bandwidth
    Δf = 2.2 / T60 Hz (constant in Hz). Setting the Gaussian FWHM to half that
    bandwidth resolves genuine modes without smearing them, while adapting
    automatically to live vs. dry rooms. Above Schroeder the field is statistical,
    so the width crossfades to auditory ERB resolution.

    Patent note (docs/patent-workarounds.md #2, US11190894): the width is an
    analytical function of `(freqs, t60_s, f_schroeder)` only — it never inspects
    or counts peaks in `mag_db`.
    """
    modal_bw = 2.2 / max(float(t60_s), 0.05)
    f_lo = max(float(f_schroeder) * 0.7, 20.0)
    f_hi = max(float(f_schroeder) * 1.4, f_lo * 1.25)

    def frac(f):
        f = np.maximum(np.asarray(f, dtype=float), _EPS)
        # Modal regime: FWHM = 0.5 * modal_bw Hz -> octave fraction = f*ln(2)/(0.5*modal_bw)
        frac_modal = np.clip(f * np.log(2.0) / (0.5 * modal_bw), 3.0, 24.0)
        # Statistical regime: auditory ERB resolution, capped to [1.0, 12.0]
        frac_erb = np.clip(f * np.log(2.0) / erb_hz(f), 1.0, 12.0)
        t = np.clip((np.log2(f) - np.log2(f_lo)) /
                    (np.log2(f_hi) - np.log2(f_lo)), 0.0, 1.0)
        t = 0.5 * (1.0 - np.cos(np.pi * t))
        return frac_modal * (1.0 - t) + frac_erb * t

    if domain == "power":
        p = _smooth_loggrid(freqs, 10.0 ** (np.asarray(mag_db, float) / 10.0), frac)
        return 10.0 * np.log10(np.maximum(p, 1e-12))
    return _smooth_loggrid(freqs, np.asarray(mag_db, float), frac)


def csd(ir: np.ndarray, fs: int, window_ms: float = 30.0, n_slices: int = 14,
        nfft: int | None = None):
    """Cumulative spectral decay (waterfall): a series of magnitude spectra taken
    from progressively later start times, showing how each frequency rings down.
    Returns (freqs, [slice_db …], [time_ms …]) with each slice normalised to the
    t=0 peak."""
    pk = int(np.argmax(np.abs(ir)))
    seg = np.asarray(ir[pk: pk + int(window_ms * 1e-3 * fs)], dtype=float)
    if nfft is None:
        nfft = next_pow2(len(seg) * 2)
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    step = max(1, len(seg) // (n_slices + 1))
    ref, slices, times = None, [], []
    for k in range(n_slices):
        s = seg[k * step:]
        if len(s) < 64:
            break
        db = 20.0 * np.log10(np.abs(np.fft.rfft(s * np.hanning(len(s)), nfft)) + _EPS)
        if ref is None:
            ref = float(np.max(db))
        slices.append((db - ref).astype(np.float32))
        times.append(k * step / fs * 1e3)
    return freqs.astype(np.float32), slices, times


def minimum_phase(ir: np.ndarray, oversample: int = 8) -> np.ndarray:
    """Minimum-phase version of `ir` (same magnitude, causal, no pre-ring).

    Real-cepstrum method: fold the cepstrum onto the causal side and re-exponentiate.
    """
    n = len(ir)
    nfft = next_pow2(n * oversample)
    H = np.fft.fft(ir, nfft)
    # Floor the magnitude at -60 dB below peak rather than an absolute epsilon:
    # a true-zero bin would otherwise contribute log(1e-12) ~ -276 dB and make
    # the cepstrum decay slowly, causing time-aliasing/ripple even oversampled.
    mag = np.abs(H)
    pk = float(mag.max())
    if pk <= 0.0:
        return np.zeros(n, dtype=float)
    mag = np.maximum(mag, pk * 1e-3)
    logmag = np.log(mag)
    cep = np.fft.ifft(logmag).real

    w = np.zeros(nfft)
    w[0] = 1.0
    half = nfft // 2
    w[1:half] = 2.0
    if nfft % 2 == 0:
        w[half] = 1.0
    else:
        w[half] = 2.0

    min_log = np.fft.fft(cep * w)
    hmp = np.fft.ifft(np.exp(min_log)).real
    return hmp[:n]


def excess_phase(ir: np.ndarray, oversample: int = 8) -> np.ndarray:
    """All-pass (excess-phase) component: ir deconvolved by its min-phase part.
    Magnitude is ~flat; it carries the non-minimum-phase group delay."""
    n = len(ir)
    nfft = next_pow2(n * oversample)
    H = np.fft.fft(ir, nfft)
    hmp = minimum_phase(ir, oversample)
    Hmp = np.fft.fft(hmp, nfft)
    # Phase-preserving magnitude floor on the denominator (adding a real epsilon
    # to a complex value would perturb the phase near nulls).
    mag = np.abs(Hmp)
    floor = mag.max() * 1e-3
    Hmp_safe = np.where(mag < floor, floor * np.exp(1j * np.angle(Hmp)), Hmp)
    A = H / Hmp_safe
    a = np.fft.ifft(A).real[:n]
    # Fade the tail to suppress truncation leakage of the all-pass sequence.
    fade = max(1, n // 4)
    a[-fade:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(fade) / fade))
    return a


# ---- ISO 3382-style measures from an impulse response -----------------------
# Energy ratios and a slope fit. ISO 3382 *defines* these, but a definition of the form
# "the ratio of energy before 50 ms to energy after it" carries no table to copy, so there
# is nothing here that is anyone's to license. See docs/psychoacoustic-licensing.md.


def _ir_from_peak(ir: np.ndarray) -> tuple[np.ndarray, int]:
    """The IR from its direct arrival onward, plus that arrival's index.

    Every measure below is defined relative to the arrival of the direct sound, not to
    sample zero: our IRs carry the capture's buffering delay, so measuring from zero would
    put hundreds of milliseconds of silence into the "early" window and report a room as
    far clearer than it is.
    """
    x = np.asarray(ir, dtype=float)
    pk = int(np.argmax(np.abs(x)))
    return x[pk:], pk


def clarity_db(ir: np.ndarray, fs: int, split_ms: float = 50.0) -> float:
    """Clarity: 10·log10(energy before `split_ms` / energy after it), in dB.

    `split_ms=50` is C50, which tracks speech clarity; 80 ms is C80, for music. Higher is
    clearer. Rough interpretation for C50: below about -2 dB dialogue is work, above about
    +4 dB it is easy. This is the one thing our metric suite could not previously say
    anything about — every other score is a magnitude or phase measure, and none of them
    distinguishes a room that is flat but smeared from one that is flat and clear.
    """
    x, _pk = _ir_from_peak(ir)
    n = int(split_ms * 1e-3 * fs)
    if len(x) <= n + 1:
        return float("nan")
    early = float(np.sum(x[:n] ** 2))
    late = float(np.sum(x[n:] ** 2))
    if late <= 0.0 or early <= 0.0:
        return float("nan")
    return 10.0 * np.log10(early / late)


def definition_pct(ir: np.ndarray, fs: int, split_ms: float = 50.0) -> float:
    """D50: early energy as a PERCENTAGE of total. The same information as C50 on a bounded
    scale, which is easier to read on a meter — 50% is C50 = 0 dB."""
    x, _pk = _ir_from_peak(ir)
    n = int(split_ms * 1e-3 * fs)
    if len(x) <= n + 1:
        return float("nan")
    tot = float(np.sum(x ** 2))
    if tot <= 0.0:
        return float("nan")
    return 100.0 * float(np.sum(x[:n] ** 2)) / tot


def edt_s(ir: np.ndarray, fs: int) -> float:
    """Early decay time: the -10 dB decay slope, extrapolated to 60 dB.

    Fitted over the first 10 dB of the Schroeder integral rather than the -5..-35 dB range
    a T30 uses. That matters here because EDT tracks *perceived* clarity and reverberance
    far better than T60 does — a room can post a respectable T60 and still sound muddy,
    because what a listener hears is the first part of the decay, which is exactly the part
    T60 averages away.
    """
    x, _pk = _ir_from_peak(ir)
    if len(x) < int(0.02 * fs):
        return float("nan")
    e = np.cumsum((x ** 2)[::-1])[::-1]        # Schroeder backward integration
    if e[0] <= 0.0:
        return float("nan")
    db = 10.0 * np.log10(np.maximum(e / e[0], 1e-20))
    lo = int(np.argmax(db <= -0.0))            # 0 dB point (the start)
    hi_idx = np.nonzero(db <= -10.0)[0]
    if hi_idx.size == 0:
        return float("nan")
    hi = int(hi_idx[0])
    if hi <= lo + 4:
        return float("nan")
    t = np.arange(lo, hi) / fs
    slope = np.polyfit(t, db[lo:hi], 1)[0]     # dB per second, negative
    if slope >= -1e-9:
        return float("nan")
    return float(-60.0 / slope)


def mtf(ir: np.ndarray, fs: int, mod_hz=None) -> tuple[np.ndarray, np.ndarray]:
    """(modulation frequencies, modulation transfer) from the impulse response.

    Schroeder's identity: for a linear time-invariant system the modulation transfer at
    modulation frequency F is the normalised Fourier transform of the squared impulse
    response,

        m(F) = |INT h^2(t) e^(-j2 pi F t) dt| / INT h^2(t) dt

    which is a formula, and safe to implement. Reverberation and late energy reduce m;
    m -> 1 means the envelope of a modulated signal survives intact.

    ⚠️ This is the MTF, **not** the Speech Transmission Index. STI additionally applies
    octave-band weightings and redundancy corrections that are tables belonging to
    IEC 60268-16, and those are not ours to ship — so we report the physical quantity and
    decline to name it STI. See docs/psychoacoustic-licensing.md.
    """
    x, _pk = _ir_from_peak(ir)
    h2 = x ** 2
    tot = float(np.sum(h2))
    if tot <= 0.0 or len(h2) < 16:
        return np.asarray([]), np.asarray([])
    # the modulation frequencies the speech-envelope literature uses (1/3 octave, 0.63-12.5)
    f = (np.asarray(mod_hz, float) if mod_hz is not None else
         np.array([0.63, 0.8, 1.0, 1.25, 1.6, 2.0, 2.5, 3.15, 4.0, 5.0, 6.3, 8.0,
                   10.0, 12.5]))
    t = np.arange(len(h2)) / fs
    m = np.abs(h2 @ np.exp(-2j * np.pi * np.outer(t, f))) / tot
    return f, np.clip(m, 0.0, 1.0)
