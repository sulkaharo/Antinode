"""Exponential sine sweep (ESS) excitation and deconvolution to impulse response.

Reference: A. Farina, "Simultaneous Measurement of Impulse Response and
Distortion with a Swept-Sine Technique," AES 108th Convention, 2000.

The ESS has a 1/f energy density (it dwells longer at low frequencies), so a
plain matched filter would return a spectrally tilted result.  The analytic
inverse filter here is the time-reversed sweep multiplied by a whitening
envelope, so that convolving the excitation with the inverse yields a unit
impulse and the recovered impulse response is spectrally flat in-band.

A key property we rely on for time alignment: harmonic-distortion products of
the loudspeaker collapse to *negative* times (before the linear impulse), so
they are naturally separated from the causal room response.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.fft import next_fast_len
from scipy.signal import fftconvolve


@dataclass(frozen=True)
class Sweep:
    """An excitation sweep together with its matched deconvolution filter."""

    excitation: np.ndarray  # the signal to play, float32 in [-1, 1]
    inverse: np.ndarray     # deconvolution filter (whitened, time-reversed)
    fs: int
    f1: float
    f2: float
    # Index, within the full convolution `fftconvolve(recording, inverse)`, at
    # which the linear impulse response begins for a sweep that started at
    # sample 0 of the recording.
    ref_index: int


#: How far up the sweep may go, as a fraction of the narrowest Nyquist in the path. make_sweep's own
#: default is 0.90, and the last few percent is exactly where a resampler's transition band sits: the
#: measured difference on this appliance was 37 dB of top-octave SNR at 0.90 against 53 dB at 0.85,
#: for 1.1 kHz of bandwidth nobody corrects a room with.
SWEEP_TOP_FRACTION = 0.85


def usable_f2(fs: int, path_fs: int = 0) -> float:
    """The highest frequency a sweep may reach given where it will be PLAYED.

    One owner, because the two sides of a split measurement have to agree exactly: the desktop
    deconvolves with the reference it built, and a reference that disagrees with what was radiated is
    worse than a narrower one. `path_fs` is the rate the excitation is clocked out at when that is not
    `fs` -- playing through the engines puts the sweep into the program cable, which snd-aloop pins to
    AirPlay's 44.1 kHz. A sweep generated for 48 kHz then has its top end resampled through a
    transition band, and the top eighth came back at 19 dB SNR against 52-68 dB across the rest.
    """
    rate = min(int(fs), int(path_fs)) if path_fs else int(fs)
    return SWEEP_TOP_FRACTION * rate / 2.0


def make_sweep(
    f1: float = 15.0,
    f2: float | None = None,
    duration: float = 8.0,
    fs: int = 48_000,
    fade_in: float = 0.05,
    fade_out: float = 0.01,
    amplitude: float = 0.5,
    whiten_db_per_oct: float = 6.0,
) -> Sweep:
    """Build an exponential sine sweep and its analytic inverse filter.

    Args:
        f1, f2: start/end frequency in Hz. f1 defaults below the 20 Hz correction
            band so the fade-in and edge ripple of the deconvolved reference fall
            out of band (otherwise |H| is under-read near 20 Hz, demanding phantom
            boost). f2 defaults to just below Nyquist.
        duration: sweep length in seconds. Longer = more low-frequency SNR.
        fs: sample rate.
        fade_in/fade_out: raised-cosine fades (s) to avoid start/end clicks.
        amplitude: peak level of the excitation.
        whiten_db_per_oct: slope of the inverse-filter whitening envelope.
            +6 dB/oct compensates the sweep's 1/f energy tilt -> flat recovery.
    """
    if f2 is None:
        f2 = 0.45 * fs
    n = int(round(duration * fs))
    t = np.arange(n) / fs
    T = n / fs
    rate = np.log(f2 / f1)  # total number of e-folds across the sweep

    phase = 2.0 * np.pi * f1 * T / rate * (np.exp(t * rate / T) - 1.0)
    x = np.sin(phase)

    _apply_fades(x, fs, fade_in, fade_out)
    x *= amplitude

    # Whitening envelope as a function of forward time. Instantaneous frequency
    # is f(t) = f1 * exp(t*rate/T), so log2(f/f1) = t*rate/(T*ln2). A gain of
    # `slope` dB per octave becomes an exponential in t.
    slope_lin = whiten_db_per_oct / 20.0 * np.log(10.0)
    env = np.exp(slope_lin * t * rate / (T * np.log(2.0)))
    inverse = (x * env)[::-1].copy()

    # Normalise so that deconvolving the excitation yields a unit-height impulse.
    peak = np.max(np.abs(fftconvolve(x, inverse)))
    inverse /= peak

    return Sweep(
        excitation=x.astype(np.float32),
        inverse=inverse.astype(np.float64),
        fs=fs,
        f1=f1,
        f2=f2,
        ref_index=n - 1,
    )


def _apply_fades(x: np.ndarray, fs: int, fade_in: float, fade_out: float) -> None:
    ni = int(fade_in * fs)
    no = int(fade_out * fs)
    if ni > 0:
        x[:ni] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(ni) / ni))
    if no > 0:
        x[-no:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(no) / no))


def deconvolve(recording: np.ndarray, sweep: Sweep) -> np.ndarray:
    """Full deconvolution of a recording with the sweep's inverse filter.

    Returns the raw convolution. The linear impulse response for a sweep that
    started at recording sample `s` begins at index `s + sweep.ref_index`;
    harmonic distortion products sit at earlier indices.
    """
    return fftconvolve(recording, sweep.inverse)


def impulse_response(
    recording: np.ndarray,
    sweep: Sweep,
    length: int,
    start: int = 0,
    pre: int = 0,
) -> np.ndarray:
    """Extract a `length`-sample impulse response from a single-sweep recording.

    Args:
        recording: captured signal (sweep starts at sample `start`).
        length: samples of IR to return.
        start: sample offset at which the excitation began in the recording.
        pre: samples to include *before* the reference (to catch pre-ringing).
    """
    y = deconvolve(recording, sweep)
    origin = max(0, start + sweep.ref_index - pre)   # guard: never index before 0
    return y[origin: origin + length]


# --- Multi-channel, single-capture measurement (timing-reference-free) --------


@dataclass(frozen=True)
class Schedule:
    """Playback plan: each *group* of channels gets one sweep, staggered in time
    inside a single buffer so relative timing between groups is exact.

    A group is a list of output channels driven together for that segment —
    e.g. [[0], [1], [0, 1]] measures Left, Right, then the L+R acoustic sum.
    """

    buffer: np.ndarray            # shape (samples, n_channels), float32
    groups: list[list[int]]       # channels driven per segment
    starts: list[int]             # sample offset of each segment (aligned to groups)
    fs: int


def _norm_groups(groups) -> list[list[int]]:
    return [[g] if isinstance(g, int) else list(g) for g in groups]


def staggered_excitation(
    sweep: Sweep,
    n_channels: int,
    groups,
    gap: float = 1.5,
    lead: float = 0.5,
    tail: float = 1.5,
) -> Schedule:
    """Lay out one sweep per channel-group in a single multichannel buffer,
    separated by `gap` seconds of silence (must exceed room decay).

    Because everything lives in one buffer with one playback start, the relative
    sample offsets between groups are exact regardless of the (unknown, but
    common) latency between the playback and capture clocks.
    """
    groups = _norm_groups(groups)
    fs = sweep.fs
    x = sweep.excitation
    seg = len(x) + int(gap * fs)
    lead_n = int(lead * fs)
    total = lead_n + len(groups) * seg + int(tail * fs)

    widest = max((max(g) for g in groups if g), default=-1) + 1
    if widest > int(n_channels):
        # Say what is wrong rather than let numpy say "index 2 is out of bounds for axis 1 with
        # size 2" from three frames down. A caller that defaulted n_channels to 2 and then asked
        # for a 2.1's third output got exactly that, and it named neither the channel nor the
        # buffer -- so it read as a bug in the sweep rather than a request that did not fit.
        raise ValueError(f"the excitation buffer has {int(n_channels)} channels but the groups "
                         f"{groups} need {widest}; size it from the outputs being measured")
    buf = np.zeros((total, n_channels), dtype=np.float32)
    starts: list[int] = []
    pos = lead_n
    for chans in groups:
        for ch in chans:
            buf[pos : pos + len(x), ch] = x
        starts.append(pos)
        pos += seg
    return Schedule(buffer=buf, groups=groups, starts=starts, fs=fs)


#: An arrival is a TRANSIENT. These are what distinguish one from a slow oscillation that merely has
#: a maximum somewhere: how far the peak stands above the waveform's own average, and how quiet it is
#: BEFORE the peak. Measured on this appliance -- mains 35 dB crest / 38-56 dB pre-peak contrast, the
#: 80 Hz subwoofer 17.8 dB / 0.9 dB -- so the thresholds sit in a wide gap rather than on a boundary.
ARRIVAL_MIN_CREST_DB = 24.0
ARRIVAL_MIN_CONTRAST_DB = 12.0


def arrival_is_measurable(env, peak_i: int, _unused: int = 0, fs: int = 48000) -> bool:
    """Whether `env` (a magnitude envelope) contains a transient whose position means something.

    False for a band-limited channel, where it does not: the honest answer is "not from this signal",
    and a number invented anyway propagates into the delays applied to every OTHER channel.
    """
    import numpy as np
    a = np.abs(np.asarray(env, dtype=float))
    if a.size < 8 or peak_i <= 0:
        return False
    pk = float(a[peak_i]) or 0.0
    if pk <= 0.0:
        return False
    rms = float(np.sqrt(np.mean(np.square(a)))) or 1e-15
    crest = 20.0 * np.log10(pk / rms)
    guard = max(1, int(1e-3 * fs))
    ahead = a[:max(1, peak_i - guard)]
    contrast = 20.0 * np.log10(pk / max(float(ahead.max()) if ahead.size else 1e-15, 1e-15))
    return crest >= ARRIVAL_MIN_CREST_DB and contrast >= ARRIVAL_MIN_CONTRAST_DB


def extract_scheduled(
    recording: np.ndarray,
    schedule: Schedule,
    sweep: Sweep,
    length: int,
    pre: int = 0,
    search: int = 4096,
    return_arrivals: bool = False,
):
    """Recover a per-group impulse response from one staggered recording,
    keyed by group index.

    Each group's direct-sound arrival is located *independently* (peak near its
    nominal position). A single global offset would be wrong for later groups
    because the capture and playback clocks drift over the multi-sweep buffer;
    per-group search removes that error from each IR. The true relative timing
    between groups lives in the returned arrival samples (with `return_arrivals`),
    not in the aligned slices — see `estimate_drift`.
    """
    y = deconvolve(recording, sweep)
    out: dict[int, np.ndarray] = {}
    arrivals: dict[int, int] = {}
    for gi, start in enumerate(schedule.starts):
        nominal = start + sweep.ref_index
        lo = max(0, nominal - search)
        hi = min(len(y), nominal + search)
        seg = np.abs(y[lo:hi])
        gmax = int(np.argmax(seg))
        # Arrival = the FIRST significant peak (first local maximum above −10 dB
        # of the window peak), i.e. the direct sound — not the loudest sample. A
        # room mode or reflection can momentarily exceed the direct; taking the
        # global argmax then lands on it, which is unstable run-to-run and metres
        # off. The direct always arrives first, so the first strong peak is it.
        from scipy.signal import find_peaks
        thr = seg[gmax] * (10.0 ** (-10.0 / 20.0))
        pks, _ = find_peaks(seg, height=thr)
        direct = lo + int(pks[0]) if len(pks) else lo + gmax
        # ...but ONLY where there is an arrival to find. A band-limited output has none: 20-80 Hz
        # content has a 12-50 ms period, so a whole IR window of it is a slow oscillation with no
        # transient anywhere, and "the first peak above -10 dB of the window peak" triggers on the
        # first sample. Measured on this appliance's subwoofer: 0.9 dB of contrast before its "peak",
        # against 56 dB for a main. The number that came out was meaningless -- and because it was
        # the LATEST of the three, inter_channel_align made it the reference and delayed both mains
        # by 11.7 and 15.4 ms to match it, putting the crossover 338 degrees out. One unmeasurable
        # channel corrupted every channel. So an arrival is reported only when the IR has one, and a
        # caller that gets none must find the delay another way (see sync.band_lag, which times
        # band-limited channels against a full-range one INSIDE the band they share).
        if arrival_is_measurable(seg, int(gmax), int(np.argmax(seg > 0) if seg.size else 0)):
            arrivals[gi] = direct
        origin = max(0, direct - pre)
        out[gi] = y[origin: origin + length]
    if return_arrivals:
        return out, arrivals
    return out


def estimate_drift(schedule: Schedule, arrivals: dict[int, int], sweep: Sweep):
    """Fit arrival ≈ a + d·start across groups. `d` is the capture/playback clock
    ratio error (ppm = d·1e6); `a` is the common play→record latency. Returns
    (ppm, latency_samples). Meaningful only with ≥2 groups."""
    if len(arrivals) < 2:
        return 0.0, (arrivals.get(0, 0) - sweep.ref_index) if arrivals else 0
    starts = np.array([schedule.starts[gi] for gi in sorted(arrivals)], dtype=float)
    arr = np.array([arrivals[gi] - sweep.ref_index for gi in sorted(arrivals)], dtype=float)
    # arr ≈ (1 + drift)·start + latency, so the clock ratio error is slope − 1.
    slope, a = np.polyfit(starts, arr, 1)
    return float((slope - 1.0) * 1e6), float(a)


def correct_clock_drift(recording: np.ndarray, schedule: Schedule, sweep: Sweep):
    """Estimate capture/playback clock drift from the staggered groups and
    resample the recording onto the playback clock. Returns (recording, ppm).

    Fixes both the inter-group timing error and the intra-sweep HF smear a drift
    causes. Needs ≥2 groups; a no-op otherwise or for negligible drift.
    """
    if len(schedule.starts) < 2:
        return recording, 0.0
    length = min(int(0.2 * sweep.fs), len(recording))
    _, arrivals = extract_scheduled(recording, schedule, sweep, length=length,
                                    pre=0, return_arrivals=True)
    ppm, _ = estimate_drift(schedule, arrivals, sweep)
    if abs(ppm) < 2.0:
        return recording, ppm
    from scipy.signal import resample
    new_len = int(round(len(recording) / (1.0 + ppm * 1e-6)))
    return resample(recording, new_len), ppm


@dataclass
class LevelProbe:
    """A staggered per-channel burst set for the level check, plus where each burst lives."""
    buffer: np.ndarray                 # (frames, channels), float32
    slots: dict                        # {channel: (start_sample, end_sample)}
    fs: int


#: Target RMS for each burst, dBFS. Normalising to RMS rather than to PEAK is what makes the bursts
#: comparably loud: noise has a crest factor around 12 dB, so a peak-normalised burst sits far below
#: a peak-normalised sine or a mastered track, and band-limiting it drops the level again. Peak-
#: normalised at 0.25 the bursts were ~25 dB quieter than music -- easily lost in a room's noise
#: floor, which is the one thing a level CHECK must not be. -16 dBFS RMS leaves ~4 dB of peak
#: headroom for the crest factor without clipping.
PROBE_RMS_DBFS = -16.0
#: Never let a burst's peak exceed this, whatever the RMS normalisation asks for.
PROBE_PEAK_CEIL = 0.85
#: The swept burst's crest factor, measured (the fade window and the band-pass ripple put it a little
#: above a bare sine's 3 dB). Together with the peak ceiling this is what caps how loud the level
#: check can be: asking for more RMS than the peak guard allows silently returns the same sound.
PROBE_CREST_DB = 4.7


def reachable_max_dbfs() -> float:
    """The loudest burst RMS that is actually deliverable, dBFS.

    Worth being explicit about, because the old answer was a surprise: with noise bursts (crest
    ~12.5 dB) everything above about -13 dBFS came out identical, so a ceiling raised in hope did
    nothing and said nothing. A control that offers a level the signal cannot reach is a control
    that lies.
    """
    import math
    return round(20.0 * math.log10(PROBE_PEAK_CEIL) - PROBE_CREST_DB, 1)


#: Silence before the first burst. Long enough to measure the room's own noise floor from, and to
#: cover the recorder opening before the player starts; no longer the several seconds it took to
#: enter measurement mode, because measurement is now a config hot-swap and enters instantly.
PROBE_LEAD_S = 1.0
#: Silence between bursts. This is the window the pipeline swap to the next output has to land in,
#: so it is sized for that: `aplay`'s own startup put the audio ~0.4 s behind the clock the swap was
#: scheduled on, which at the old 0.35 s gap meant every burst was radiated partly by the previous
#: output and partly by its own -- the right speaker heard twice, the sub two signals at once.
PROBE_GAP_S = 0.6


def level_probe(bands: dict, fs: int = 48000, seconds: float = 0.5, gap: float = PROBE_GAP_S,
                lead: float = PROBE_LEAD_S, tail: float = 0.4,
                rms_dbfs: float = PROBE_RMS_DBFS, seed: int = 12345) -> LevelProbe:
    """One short BAND-LIMITED noise burst per output, laid out in a single buffer.

    Band-limited on purpose, per channel: a broadband burst sent to a subwoofer is mostly energy it
    cannot reproduce, so the level read back says more about the crossover than about whether the
    amplifier is on. `bands` is {channel: (lo_hz, hi_hz)} -- normally passbands.strip_passband for
    each strip -- so every output is probed with a signal it actually radiates.

    A SWEPT burst, not a tone and not noise. A single tone lands wherever a room mode puts it and
    can read 15 dB high or low from one position, which would make the "levels differ too much"
    check fire on the room instead of the system; a burst that sweeps its whole passband averages
    across the modes the same way noise does. What it does not share with noise is the crest
    factor -- and that is what decides how loud the check can get:

        band-limited noise   crest ~12.5 dB   -> full scale at about -13 dBFS RMS
        log chirp            crest ~3.5 dB    -> full scale at about  -4 dBFS RMS

    The ceiling is digital full scale either way, so with noise the peak guard below simply ate
    everything asked for above -13 dBFS: raising the level did nothing at all, silently. About 9 dB
    of usable range is the difference, which matters on a system whose speakers only clear the room
    noise by a few dB. Deterministic, so two runs are comparable.

    One buffer with one playback start, like `staggered_excitation`, so the slots are exact.
    """
    from scipy.signal import butter, sosfilt
    chans = sorted(int(c) for c in bands)
    n_ch = (max(chans) + 1) if chans else 1
    burst_n = int(seconds * fs)
    seg = burst_n + int(gap * fs)
    total = int(lead * fs) + len(chans) * seg + int(tail * fs)
    buf = np.zeros((total, n_ch), dtype=np.float32)
    slots: dict = {}
    pos = int(lead * fs)
    nyq = 0.5 * fs
    # A short fade at each end, so the burst does not click -- a click is broadband and would leak
    # into a band-limited channel's slot as energy it never actually reproduced.
    fade = max(1, int(0.02 * fs))
    win = np.ones(burst_n, dtype=np.float32)
    win[:fade] = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    win[-fade:] = np.linspace(1.0, 0.0, fade, dtype=np.float32)
    t = np.arange(burst_n, dtype=np.float64) / float(fs)
    for c in chans:
        lo, hi = bands[c]
        lo_hz = max(1.0, min(float(lo), nyq * 0.98))
        hi_hz = max(lo_hz * 1.02, min(float(hi), nyq * 0.98))
        # A log sweep across this output's own passband: equal time per octave, so the burst's RMS
        # averages the room's response over the band rather than sitting on one mode.
        dur = max(1e-6, t[-1] if len(t) > 1 else 1.0)
        k = np.log(hi_hz / lo_hz)
        phase = 2.0 * np.pi * lo_hz * dur / k * (np.exp(k * t / dur) - 1.0)
        x = np.sin(phase).astype(np.float32)
        # Still band-limited by a filter: the sweep's own start/stop transients and the edges of the
        # fade below are broadband, and in a sub's slot that leaks in as energy it never radiated.
        lo_n, hi_n = max(1e-4, lo_hz / nyq), min(0.99, hi_hz / nyq)
        if hi_n > lo_n:
            x = sosfilt(butter(4, [lo_n, hi_n], btype="bandpass", output="sos"), x)
        x = x * win
        # Normalise each burst to the same RMS, so a narrow-band one (a sub) is as LOUD as a
        # full-range one rather than merely having the same peak. Then clip-guard the peak.
        rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) or 1.0
        x = x * (10.0 ** (rms_dbfs / 20.0) / rms)
        peak = float(np.max(np.abs(x)))
        if peak > PROBE_PEAK_CEIL:
            x = x * (PROBE_PEAK_CEIL / peak)
        buf[pos:pos + burst_n, c] = x.astype(np.float32)
        slots[c] = (pos, pos + burst_n)
        pos += seg
    return LevelProbe(buffer=buf, slots=slots, fs=fs)


def probe_noise_floor(recording, probe: LevelProbe, trim: float = 0.05,
                     offset: int | None = None) -> float:
    """The recording's level, dBFS, where the probe is SILENT -- i.e. the room plus the microphone.

    Free, because the probe already leads in with silence and leaves a gap between bursts. It is
    what makes the level check meaningful across microphones: an absolute dBFS threshold says
    nothing when a UMIK-1 at 18 dB gain and a laptop microphone read the same room 30 dB apart.
    What matters is whether a burst stands ABOVE the noise this mic hears, which is measurable.
    """
    import numpy as np
    rec = np.asarray(recording, dtype=float).ravel()
    if not len(rec) or not probe.slots:
        return -1000.0
    off = probe_offset(rec, probe) if offset is None else int(offset)
    busy = np.zeros(len(rec), dtype=bool)
    pad = int(0.15 * probe.fs)                 # keep clear of each burst's edges and its decay
    for a, b in probe.slots.values():
        lo, hi = max(0, off + a - pad), min(len(rec), off + b + pad)
        busy[lo:hi] = True
    quiet = rec[~busy]
    n = int(trim * probe.fs)
    quiet = quiet[n:] if len(quiet) > 2 * n else quiet
    if len(quiet) < probe.fs // 10:
        return -1000.0
    rms = float(np.sqrt(np.mean(np.square(quiet))))
    return (20.0 * np.log10(rms)) if rms > 1e-12 else -1000.0


#: Resolution of the probe's offset search, seconds. The slots are half a second long and read with
#: a 0.1 s trim at each end, so 10 ms of alignment error changes nothing -- and searching at 10 ms
#: instead of one sample is what makes the search take a millisecond instead of five seconds.
PROBE_OFFSET_RES_S = 0.01


def probe_offset(rec, probe: LevelProbe) -> int:
    """Where the probe buffer starts inside the recording (capture opens first, over a network).

    Correlated on a DECIMATED envelope: block RMS at `PROBE_OFFSET_RES_S`, then a correlation over
    a few hundred points. `np.correlate` is a direct O(n*m) sum with no FFT, so at full rate this
    was a 160,000-tap kernel over a 320,000-sample signal -- 2.6e10 multiply-adds, about five
    seconds -- and it ran TWICE per level check, once here and once for the noise floor. Four
    auto-range rounds of that is the ~15 s of silence the user saw between test bursts. Nothing is
    lost: block RMS is exactly the envelope the old code built with a box filter, just kept at the
    resolution the answer is actually used at.
    """
    import numpy as np

    def blocks(x, n):
        m = len(x) // n
        return (np.sqrt(np.mean(np.square(x[:m * n].reshape(m, n)), axis=1))
                if m else np.zeros(0))

    n = max(1, int(PROBE_OFFSET_RES_S * probe.fs))
    env = blocks(np.abs(np.asarray(rec, dtype=float).ravel()), n)
    ref = blocks(np.abs(np.asarray(probe.buffer, dtype=float)).sum(axis=1), n)
    if len(env) <= len(ref) or not len(ref):
        return 0
    corr = np.correlate(env, ref, mode="valid")
    return int(np.argmax(corr)) * n if len(corr) else 0


def probe_levels(recording, probe: LevelProbe, trim: float = 0.1,
                offset: int | None = None) -> dict:
    """{channel: dBFS} measured from a mono recording of `probe`, aligned by its loudest slot.

    The recording's start offset relative to the buffer is unknown (capture opens before playback,
    over a network), so it is recovered the same way the sweep path does it: find the offset whose
    slot layout best explains the energy in the recording, then read each slot's RMS. Pass `offset`
    to reuse a search already done -- the noise floor needs the same answer.
    """
    import numpy as np
    rec = np.asarray(recording, dtype=float).ravel()
    if not len(rec) or not probe.slots:
        return {}
    off = probe_offset(rec, probe) if offset is None else int(offset)
    out = {}
    for c, (a, b) in probe.slots.items():
        s = off + a + int(trim * probe.fs)
        e = min(len(rec), off + b - int(trim * probe.fs))
        if e <= s:
            out[c] = -1000.0
            continue
        seg = rec[s:e]
        rms = float(np.sqrt(np.mean(np.square(seg)))) if len(seg) else 0.0
        out[c] = (20.0 * np.log10(rms)) if rms > 1e-12 else -1000.0
    return out
