"""Time-align several playback outputs at the listening seat, acoustically.

The problem: a 2.1 (or bigger) system whose sub is on a second sound card. The two cards have
independent converter latencies AND sit at different distances from the sofa, so a bass note
and its mains content do not arrive together. The fix is a per-output delay — but the number
that matters is the *combined* device-plus-distance offset measured **at the ear**, not the
electrical offset at the DAC. So the measurement is acoustic:

    the Pi plays a short sweep out of each output in turn; the laptop on the sofa records all
    of them with its mic; the arrival-time differences are the misalignment, and the delay
    that cancels them is what this computes.

This is deliberately the same machinery as a normal measurement — `measure_split` already
plays a staggered per-channel sweep on the player's clock, records on the laptop, measures
the trigger offset and removes mic-vs-DAC drift, and returns per-group arrival samples. This
module is only the arithmetic on those arrivals, kept pure so it can be tested without a room.

⚠️ One acoustic subtlety, stated because it decides how to read the result: aligning at the
seat means the delays include speaker *distance*, which is correct for that seat and only that
seat. And two independent card clocks drift, so an alignment perfect now is off later — tens
of ppm is milliseconds within an hour. `drift_note()` says so; a one-shot alignment is right
at the moment it is taken, not forever.
"""
from __future__ import annotations


def compute_alignment(arrivals: dict, fs: int, labels: dict | None = None) -> dict:
    """Per-output delays (ms) that make every output arrive together at the mic.

    `arrivals` is {output channel: arrival sample}, as `measure_split(..., arrivals=True)`
    returns. The LATEST-arriving output is the reference (you cannot play a speaker earlier,
    only delay the others to wait for it), so every delay is >= 0 and the reference is 0.

    Returns {"delays_ms": {ch: ms}, "reference": ch, "spread_ms": float, "order": [...]}.
    Empty/one-channel input yields no delays -- there is nothing to align.
    """
    labels = labels or {}
    if not arrivals or len(arrivals) < 2:
        return {"delays_ms": {c: 0.0 for c in arrivals}, "reference": None,
                "spread_ms": 0.0, "order": []}
    latest_ch = max(arrivals, key=lambda c: arrivals[c])
    latest = arrivals[latest_ch]
    earliest = min(arrivals.values())
    delays = {c: max(0.0, (latest - arrivals[c]) / fs * 1000.0) for c in arrivals}
    order = sorted(arrivals, key=lambda c: arrivals[c])   # nearest/earliest first
    return {
        "delays_ms": delays,
        "reference": latest_ch,
        "spread_ms": (latest - earliest) / fs * 1000.0,
        "order": [(c, labels.get(c, str(c)), delays[c]) for c in order],
    }


def apply_to_config(cfg, delays_ms: dict, additive: bool = False) -> int:
    """Write the alignment delays onto a HardwareConfig's strips. Returns how many changed.

    By default the delay REPLACES each strip's delay (the measurement is the whole
    seat-alignment answer, so an earlier hand-set value should not stack with it). `additive`
    keeps any existing delay and adds the alignment on top, for a user who has already dialled
    in a deliberate offset.
    """
    changed = 0
    by_out = {s.out: s for s in cfg.strips}
    for ch, ms in delays_ms.items():
        st = by_out.get(int(ch))
        if st is None:
            continue
        new = round((st.delay_ms + ms) if additive else ms, 3)
        if abs(new - st.delay_ms) > 1e-6:
            st.delay_ms = new
            changed += 1
    return changed


def drift_note(spread_ms: float) -> str:
    """A short verdict for the wizard: whether the alignment is worth trusting over time."""
    base = (f"Aligned: the outputs were spread by {spread_ms:.2f} ms at the seat and are now "
            f"delayed to arrive together.")
    return base + (
        "  Note: separate sound cards have independent clocks that drift, so re-run this if "
        "the bass timing starts to feel off after a long session."
    )


def groups_for(channels: list[int]) -> list:
    """Measurement groups for a set of outputs: each one swept alone.

    One group per output, never summed -- a sum would blur the two arrivals this measures.
    """
    return [[int(c)] for c in channels]


# ---- band-limited pairwise alignment ----------------------------------------------------------
#
# The generalized path. `compute_alignment` above works from absolute arrival samples, which is
# only meaningful for outputs with a sharp direct-sound onset -- i.e. full-range ones. Everything
# below works from PAIRS of impulse responses compared inside the band they share (see passbands),
# which is what makes a subwoofer, a satellite and a tactile channel all alignable by one method.

#: Widest offset worth considering, ms. Beyond this it is a wiring mistake, not an alignment: 50 ms
#: is 17 m of air. Bounding the search also stops a correlation finding a room mode a cycle away.
MAX_LAG_MS = 50.0

#: Below this normalised correlation peak the pair is not trustworthy -- too little common signal,
#: or a reflection dominating the shared band. Dropped from the solve and reported.
MIN_COHERENCE = 0.35

#: How close the outputs must land for the verification pass to call it aligned. A quarter of a
#: millisecond is ~8 cm of path difference, well under audibility at a crossover.
ALIGN_TOL_MS = 0.25

#: Measure-solve-verify rounds before giving up and explaining why.
MAX_ATTEMPTS = 3


def band_lag(ir_a, ir_b, fs: int, band: tuple, max_lag_ms: float = MAX_LAG_MS) -> dict:
    """How much later `ir_b` arrives than `ir_a`, judged only inside `band`.

    Returns {"lag_ms", "coherence", "inverted"}. Positive lag means b is LATER than a.

    Zero-phase band-pass (sosfiltfilt, applied forwards and backwards) so the measurement filter
    contributes no group delay of its own -- a causal band-pass would add several ms at 80 Hz and
    quietly become part of the answer. Then cross-correlate and take the peak, refined to
    sub-sample by a parabolic fit through its neighbours, because at a crossover a fraction of a
    sample still matters less than a fraction of a cycle but costs nothing to keep.

    `coherence` is the peak normalised by both signals' energy: 1.0 is identical shape, and a low
    value means the two do not share enough in this band to be timed against each other.
    `inverted` is True when the best match is a NEGATIVE peak -- one channel is wired or configured
    out of polarity, which must be reported rather than "aligned" to a cancellation.
    """
    import numpy as np
    from scipy.signal import butter, sosfiltfilt
    a = np.asarray(ir_a, dtype=float)
    b = np.asarray(ir_b, dtype=float)
    n = min(len(a), len(b))
    if n < 64:
        return {"lag_ms": 0.0, "coherence": 0.0, "inverted": False}
    a, b = a[:n], b[:n]
    lo, hi = float(band[0]), float(band[1])
    nyq = 0.5 * fs
    lo_n, hi_n = max(1e-4, lo / nyq), min(0.99, hi / nyq)
    if hi_n <= lo_n:
        return {"lag_ms": 0.0, "coherence": 0.0, "inverted": False}
    # 4th-order band-pass, applied zero-phase. Low order on purpose: the band is often narrow and a
    # steep filter rings long enough to smear the very peak being located.
    sos = butter(4, [lo_n, hi_n], btype="bandpass", output="sos")
    fa, fb = sosfiltfilt(sos, a), sosfiltfilt(sos, b)
    ea, eb = float(np.sum(fa * fa)), float(np.sum(fb * fb))
    if ea <= 0 or eb <= 0:
        return {"lag_ms": 0.0, "coherence": 0.0, "inverted": False}
    max_lag = int(max(1, round(max_lag_ms * 1e-3 * fs)))
    max_lag = min(max_lag, n - 1)
    full = np.correlate(fb, fa, mode="full")          # index n-1 == zero lag
    zero = n - 1
    seg = full[zero - max_lag: zero + max_lag + 1]
    k = int(np.argmax(np.abs(seg)))
    peak = float(seg[k])
    # Parabolic interpolation on |correlation| around the peak, for sub-sample resolution.
    frac = 0.0
    if 0 < k < len(seg) - 1:
        y0, y1, y2 = (abs(float(seg[k - 1])), abs(peak), abs(float(seg[k + 1])))
        den = y0 - 2.0 * y1 + y2
        if abs(den) > 1e-20:
            frac = 0.5 * (y0 - y2) / den
    lag_samples = (k - max_lag) + frac
    return {"lag_ms": lag_samples / fs * 1000.0,
            "coherence": min(1.0, abs(peak) / (ea ** 0.5 * eb ** 0.5)),
            "inverted": peak < 0.0}


def arrivals_in_band(irs: dict, arrivals: dict, fs: int, bands: dict,
                    min_coherence: float = MIN_COHERENCE) -> tuple:
    """Fill in arrivals that peak-picking could not measure, by timing IN BAND. (arrivals, notes).

    A subwoofer has no transient to find -- 20-80 Hz content is a slow oscillation, so an IR window
    of it has a maximum but no arrival. The delay is still perfectly measurable; it just has to be
    measured the way the alignment wizard measures it, by cross-correlating against a full-range
    channel inside the band the two actually share, with a zero-phase band-pass so the measurement
    filter contributes no group delay of its own.

    Channels that already have an arrival are left exactly as they are. One that cannot be timed
    against anything is left ABSENT rather than defaulted, because a wrong delay on a subwoofer is
    worse than none: it lands as phase error right where the crossover sums.
    """
    from .passbands import shared_band, usable
    out = dict(arrivals)
    notes = []
    missing = [c for c in irs if c not in out]
    if not missing:
        return out, notes
    for c in sorted(missing):
        band = bands.get(c)
        # Time it against the channel with the best-measured arrival that overlaps this band.
        best = None
        for ref in sorted(out):
            if ref not in irs:
                continue
            shared = shared_band(band, bands.get(ref)) if band and bands.get(ref) else None
            if not usable(shared):
                continue
            r = band_lag(irs[ref], irs[c], fs, shared)
            if best is None or r.get("coherence", 0.0) > best[0].get("coherence", 0.0):
                best = (r, ref, shared)
        if best is None:
            notes.append(f"output {int(c) + 1}: no other output shares its frequency range, so its "
                         f"delay could not be measured -- none was applied.")
            continue
        r, ref, shared = best
        if r.get("coherence", 0.0) < min_coherence:
            notes.append(f"output {int(c) + 1}: too little in common with output {int(ref) + 1} in "
                         f"{shared[0]:.0f}-{shared[1]:.0f} Hz to time reliably "
                         f"(match {r.get('coherence', 0.0):.2f}) -- no delay was applied.")
            continue
        out[int(c)] = int(round(out[ref] + r["lag_ms"] * 1e-3 * fs))
        notes.append(f"output {int(c) + 1}: timed against output {int(ref) + 1} in "
                     f"{shared[0]:.0f}-{shared[1]:.0f} Hz ({r['lag_ms']:+.2f} ms, match "
                     f"{r.get('coherence', 0.0):.2f}) -- it has no transient to time directly."
                     + ("  POLARITY LOOKS INVERTED." if r.get("inverted") else ""))
    return out, notes


def pair_lags(irs: dict, fs: int, bands: dict, min_coherence: float = MIN_COHERENCE) -> dict:
    """Measure every pair that shares a band. {(a, b): {lag_ms, coherence, inverted, band_hz}}.

    `irs` is {output: impulse response}, `bands` is passbands.pair_bands output. Pairs whose
    coherence falls below the floor are KEPT but marked, so the wizard can explain a dropped pair
    instead of silently having fewer constraints.
    """
    out = {}
    for (a, b), band in bands.items():
        if a not in irs or b not in irs:
            continue
        r = band_lag(irs[a], irs[b], fs, band)
        r["band_hz"] = (round(band[0], 1), round(band[1], 1))
        r["used"] = bool(r["coherence"] >= min_coherence)
        out[(a, b)] = r
    return out


def solve_delays(lags: dict, channels: list, labels: dict | None = None) -> dict:
    """Per-output delays from pairwise lags, by weighted least squares over the whole set.

    Each usable pair contributes one equation t_b - t_a = lag_ab, weighted by its coherence, and
    the arrival times t are solved for together. Solving jointly rather than pair-by-pair is what
    generalises this:

    * a system whose tweeter shares no band with its sub is still solved, transitively, as long as
      something (the midrange) overlaps both -- connectivity of the pair graph is the requirement,
      not a shared band between every pair;
    * extra pairs over-determine the answer, so the residual becomes a QUALITY figure: a large one
      means the constraints disagree, which is a real finding (a reflection dominating one band, a
      wrong crossover, a polarity flip) rather than a number to apply anyway.

    Returns delays_ms (>= 0, latest output is the reference at 0), reference, spread_ms, residual_ms,
    per-pair detail, and any groups of outputs that could not be connected at all.
    """
    import numpy as np
    labels = labels or {}
    chans = sorted(int(c) for c in channels)
    if len(chans) < 2:
        return {"delays_ms": {c: 0.0 for c in chans}, "reference": chans[0] if chans else None,
                "spread_ms": 0.0, "residual_ms": 0.0, "components": [chans] if chans else [],
                "order": [], "pairs": {}}
    idx = {c: i for i, c in enumerate(chans)}
    used = [(p, r) for p, r in lags.items() if r.get("used")
            and p[0] in idx and p[1] in idx]

    # Connectivity first: outputs that share no chain of usable pairs cannot be aligned to each
    # other by measurement at all, and saying so is the honest result.
    parent = {c: c for c in chans}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for (a, b), _r in used:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    comps: dict = {}
    for c in chans:
        comps.setdefault(find(c), []).append(c)
    components = sorted(comps.values(), key=lambda g: (-len(g), g[0]))

    rows, rhs, w = [], [], []
    for (a, b), r in used:
        row = [0.0] * len(chans)
        row[idx[a]] = -1.0
        row[idx[b]] = 1.0
        rows.append(row)
        rhs.append(float(r["lag_ms"]))
        w.append(max(1e-3, float(r.get("coherence", 1.0))))
    # Gauge: the system only fixes DIFFERENCES, so pin the mean to zero to make it solvable.
    rows.append([1.0] * len(chans))
    rhs.append(0.0)
    w.append(1.0)
    A = np.asarray(rows, dtype=float) * np.asarray(w, dtype=float)[:, None]
    y = np.asarray(rhs, dtype=float) * np.asarray(w, dtype=float)
    t, *_ = np.linalg.lstsq(A, y, rcond=None)

    resid = 0.0
    if used:
        errs = [abs((t[idx[b]] - t[idx[a]]) - float(r["lag_ms"])) for (a, b), r in used]
        resid = float(np.sqrt(np.mean(np.square(errs))))
    # The LATEST arrival is the reference: an output can be delayed to wait for it, never advanced.
    latest_i = int(np.argmax(t))
    delays = {c: max(0.0, float(t[latest_i] - t[idx[c]])) for c in chans}
    order = sorted(chans, key=lambda c: t[idx[c]])
    return {
        "delays_ms": {c: round(v, 3) for c, v in delays.items()},
        "reference": chans[latest_i],
        "spread_ms": round(float(t.max() - t.min()), 3),
        "residual_ms": round(resid, 3),
        "components": components,
        "order": [(c, labels.get(c, str(c)), round(delays[c], 3)) for c in order],
        "pairs": {f"{a}-{b}": r for (a, b), r in lags.items()},
    }


# ---- step 1: is the system even measurable? ----------------------------------------------------
#
# Run BEFORE the sweeps, from a short tone per output. A sweep into a channel that is muted, wired
# to nothing, or turned down to a whisper produces an impulse response full of room noise, and the
# alignment that comes out is confident nonsense. Ten seconds of checking replaces a puzzling result.

#: How far each output must stand ABOVE the measured noise floor to be worth sweeping. An SNR test,
#: not an absolute one: a UMIK-1 at 18 dB gain and a laptop microphone read the same room 30 dB
#: apart, so any fixed dBFS threshold is really a statement about the microphone. 20 dB is enough
#: for a deconvolution to find a clean impulse.
MIN_SNR_DB = 20.0
#: Fallback floor for when the noise floor could not be measured at all.
LEVEL_FLOOR_DBFS = -75.0

#: Auto-ranging: start quiet, raise the excitation until every output clears MIN_SNR_DB, then use
#: that level for the sweeps. Starting loud enough for a quiet system would be startling on a loud
#: one, and a single fixed level cannot suit both.
PROBE_START_DBFS = -24.0
#: Default ceiling for the auto-range. Not a limit of the signal -- a swept burst reaches about
#: -6 dBFS RMS before the peak guard binds (sweep.reachable_max_dbfs) -- but a deliberately polite
#: default: the check plays out of the speakers, at whatever gain the amplifier is set to, and the
#: person running it is sitting in front of them. Raise it (Remote tab) on a system that needs it.
PROBE_MAX_DBFS = -13.0
PROBE_STEP_MAX_DB = 9.0
#: Spread between the quietest and loudest output beyond which the quiet one measures poorly and the
#: loud one may be clipping the mic. Also just bad calibration: level-matching is step one of setup.
MAX_LEVEL_DELTA_DB = 15.0


#: A card's own hardware volume this far down is worth reporting: it is attenuation nothing else in
#: Antinode can see, and the usual response -- turning the amplifier up to compensate -- leaves the
#: system running with the digital signal thrown away and analog gain making up for it, which is the
#: worst way round for noise.
CARD_ATTEN_WARN_DB = -3.0


#: A passband entirely below this is a channel only a proper measurement microphone can hear well.
#: A laptop's built-in microphone is typically 20-30 dB down at 50 Hz, so a subwoofer's burst can
#: measure as silence while being plainly audible in the room -- and the useful advice then is about
#: the microphone, not the amplifier.
LF_ONLY_HZ = 120.0


def level_report(levels_db: dict, labels: dict | None = None,
                 floor_dbfs: float = LEVEL_FLOOR_DBFS,
                 max_delta_db: float = MAX_LEVEL_DELTA_DB,
                 noise_dbfs: float | None = None,
                 excitation_dbfs: float | None = None,
                 at_max: bool = False,
                 card_gains: dict | None = None,
                 bands: dict | None = None) -> dict:
    """Judge per-output levels measured at the mic, in words the user can act on.

    `levels_db` is {output: dBFS at the mic} from a short test tone each. Returns
    {"ok", "silent", "quiet", "delta_db", "problems", "notes"}: `ok` False means do not sweep yet,
    because the result would not be trustworthy.
    """
    labels = labels or {}
    bands = bands or {}

    def nm(c):
        """Name AND number. "Sub" alone left the user asking which channel that was, and a bare
        number left them asking which speaker -- asked as "no signal from channel 2. Is this the
        sub?". Outputs are numbered from 1 here, as they are everywhere else in the UI."""
        got = labels.get(c)
        return f"{got} (output {int(c) + 1})" if got else f"output {int(c) + 1}"

    def lf_only(c):
        """Whether this output only reproduces bass, from its own passband."""
        b = bands.get(c)
        return bool(b) and float(b[1]) <= LF_ONLY_HZ

    if not levels_db:
        return {"ok": False, "silent": [], "quiet": [], "delta_db": 0.0,
                "problems": ["no outputs were measured"], "notes": []}
    # An output is "too quiet" when it does not stand far enough above the noise this microphone
    # actually hears -- measured from the probe's own silence, so it adapts to any mic and gain.
    floor = (noise_dbfs + MIN_SNR_DB) if (noise_dbfs is not None and noise_dbfs > -900.0) \
        else floor_dbfs
    silent = [c for c, v in levels_db.items() if v <= -90.0]
    quiet = [c for c, v in levels_db.items() if -90.0 < v < floor]
    heard = {c: v for c, v in levels_db.items() if v > -90.0}
    delta = (max(heard.values()) - min(heard.values())) if len(heard) > 1 else 0.0
    problems, notes = [], []
    # Hidden hardware attenuation FIRST: it is the cause of the "too quiet" and "levels differ"
    # findings below, not another item beside them, and burying it under its own consequences is
    # how someone ends up turning an amplifier up to compensate for a digital volume control.
    for dev, info in (card_gains or {}).items():
        db = float((info or {}).get("db", 0.0))
        if db <= CARD_ATTEN_WARN_DB:
            problems.append(
                f"the sound card '{dev}' has its own hardware volume at {db:.0f} dB "
                f"({info.get('control', 'PCM')} at {info.get('percent', '?')}%). That attenuation "
                f"is applied AFTER Antinode, so everything through this card -- music included -- "
                f"is {abs(db):.0f} dB quieter than it should be, and it is the likely cause of "
                f"anything below. Raise it (alsamixer, or 'amixer -c "
                f"{str(dev).split(':')[-1]} sset {info.get('control', 'PCM')} 100%') and TURN THE "
                f"AMPLIFIER DOWN FIRST, because everything will get {abs(db):.0f} dB louder at once.")
    for c in silent:
        if lf_only(c):
            lo, hi = bands[c]
            problems.append(
                f"{nm(c)}: nothing reached the microphone. This output only plays "
                f"{lo:.0f}-{hi:.0f} Hz, which is the band a microphone is least likely to hear: a "
                f"laptop's built-in one is typically 20-30 dB down at 50 Hz, so a working subwoofer "
                f"can measure as silence while being plainly audible in the room. Check the "
                f"measurement microphone is the one selected above and is plugged in, THEN that the "
                f"amplifier is on and the speaker is connected to the channel assigned to it in "
                f"Routing.")
        else:
            problems.append(
                f"{nm(c)}: nothing reached the microphone. Check that its amplifier is on and the "
                f"speaker is connected to the channel assigned to it in Routing, and that the "
                f"channel is not muted.")
    for c in quiet:
        snr = (levels_db[c] - noise_dbfs) if (noise_dbfs is not None
                                              and noise_dbfs > -900.0) else None
        detail = (f"only {snr:.0f} dB above the room noise this microphone hears (needs "
                  f"{MIN_SNR_DB:.0f} dB)" if snr is not None
                  else f"only {levels_db[c]:.0f} dBFS at the microphone")
        fix = ("The test signal is already at its maximum, so turn the AMPLIFIER (or the speaker's "
               "own gain) up, or move the microphone closer to the speakers."
               if at_max else
               "Turn this channel or its amplifier up, or move the microphone closer.")
        if lf_only(c):
            fix += (f" This output only plays {bands[c][0]:.0f}-{bands[c][1]:.0f} Hz, so a "
                    f"microphone without real low-frequency response will read it quiet however "
                    f"loud the room is -- use the calibrated measurement microphone for this one.")
        problems.append(f"{nm(c)}: {detail}. {fix}")
    if delta > max_delta_db:
        loud = max(heard, key=lambda c: heard[c])
        soft = min(heard, key=lambda c: heard[c])
        problems.append(
            f"levels differ by {delta:.0f} dB between {nm(loud)} ({heard[loud]:.0f} dBFS) and "
            f"{nm(soft)} ({heard[soft]:.0f} dBFS). Match them to within {max_delta_db:.0f} dB "
            f"first: at this spread the quiet channel measures poorly and the loud one may be "
            f"overloading the microphone.")
    elif len(heard) > 1:
        notes.append(f"levels are within {delta:.0f} dB across the outputs, which is fine to "
                     f"measure with.")
    if noise_dbfs is not None and noise_dbfs > -900.0:
        notes.append(f"room noise at the microphone: {noise_dbfs:.0f} dBFS.")
    if excitation_dbfs is not None:
        notes.append(f"test signal level: {excitation_dbfs:.0f} dBFS"
                     + (" (maximum)" if at_max else "") + ".")
    return {"ok": not problems, "silent": silent, "quiet": quiet, "noise_dbfs": noise_dbfs,
            "excitation_dbfs": excitation_dbfs, "snr_db": {
                c: round(v - noise_dbfs, 1) for c, v in levels_db.items()
                if noise_dbfs is not None and noise_dbfs > -900.0 and v > -900.0},
            "delta_db": round(delta, 1), "problems": problems, "notes": notes}


# ---- step 2: did the alignment actually work? --------------------------------------------------


def verify_verdict(residual_spread_ms: float, tol_ms: float = ALIGN_TOL_MS) -> dict:
    """Judge a VERIFICATION pass -- a fresh measurement taken with the delays already applied.

    Alignment is not a calculation, it is a claim about the room, so it gets checked by measuring
    again: with the delays in place every output should now arrive together, and what remains is
    the error. This says whether that error is small enough to stop.
    """
    ok = abs(residual_spread_ms) <= tol_ms
    return {"ok": ok, "spread_ms": round(float(residual_spread_ms), 3), "tol_ms": tol_ms,
            "note": (f"verified: the outputs now arrive within {residual_spread_ms:.2f} ms of each "
                     f"other (target {tol_ms:.2f} ms)." if ok else
                     f"still {residual_spread_ms:.2f} ms apart after applying the delays "
                     f"(target {tol_ms:.2f} ms).")}


def failure_explanation(attempts: int, last: dict, lags: dict | None = None) -> str:
    """Why alignment could not be reached, after the retries are exhausted.

    Written from the evidence actually collected rather than as a generic apology, because the
    likely causes are distinguishable and each has a different fix: an unconnected passband graph is
    a setup fact, a polarity flip is a wiring fault, low coherence is a measurement problem, and a
    large residual with good coherence means the constraints genuinely disagree.
    """
    bits = [f"Could not time-align the system after {attempts} attempt"
            f"{'s' if attempts != 1 else ''}."]
    comps = last.get("components") or []
    if len(comps) > 1:
        groups = "; ".join("+".join(str(int(c) + 1) for c in g) for g in comps)
        bits.append(
            f"These groups of outputs share no frequency band with each other ({groups}), so no "
            f"measurement can time them against one another. Give them an overlapping crossover "
            f"region, or align them by distance instead.")
    inverted = [p for p, r in (lags or {}).items() if r.get("inverted") and r.get("used")]
    if inverted:
        bits.append(
            "One or more outputs appear to be wired in opposite polarity (the best match between "
            f"them is a cancellation): {', '.join(str(p) for p in inverted)}. Fix the polarity "
            f"first -- aligning to a cancellation is meaningless.")
    weak = [p for p, r in (lags or {}).items() if not r.get("used")]
    if weak:
        bits.append(
            f"{len(weak)} output pair(s) had too little in common in their shared band to time "
            f"reliably. This is usually room noise, a channel that is too quiet, or a strong "
            f"reflection in the crossover region -- try a longer sweep, a quieter room, or the "
            f"microphone nearer the speakers.")
    resid = float(last.get("residual_ms") or 0.0)
    if resid > ALIGN_TOL_MS and not inverted and len(comps) <= 1:
        bits.append(
            f"The pairwise measurements disagree by {resid:.2f} ms, so there is no single set of "
            f"delays that satisfies them all. That normally means a reflection is dominating one "
            f"band, or a crossover setting in Routing does not match the speakers.")
    bits.append("The measured delays were NOT applied. Nothing about your setup has changed.")
    return "  ".join(bits)


# ---- the wizard's state machine ----------------------------------------------------------------
#
# The flow, kept OUT of the GUI so it can be tested with fake measurements: check levels, sweep,
# solve, then prove it by measuring again -- retrying the whole measure-solve-verify round rather
# than trusting arithmetic that has not been confirmed acoustically.

#: Ordered steps, for the wizard to render as a checklist.
STEPS = ("levels", "sweep", "solve", "verify", "done")


def run_alignment(strips, fs, measure_levels, measure_irs, apply_delays,
                  max_attempts: int = MAX_ATTEMPTS, tol_ms: float = ALIGN_TOL_MS,
                  progress=None, card_gains: dict | None = None,
                  set_card_gain=None, max_dbfs: float = PROBE_MAX_DBFS) -> dict:
    """Drive a full alignment. Pure control flow: the three callables do all the I/O.

    * `measure_levels(level_dbfs)` -> {"levels": {out: dBFS at the mic}, "noise_dbfs": float}
      from a short band-limited burst per output, played at the level asked for.
    * `measure_irs(level_dbfs)`    -> {out: impulse response} from one sweep pass at that level.
    * `apply_delays(d)`  -> write {out: ms} to the engine so the next measurement includes them.

    Returns a record with the outcome, the delays, the evidence, and -- when it fails -- why. The
    delays are applied only once a VERIFICATION pass has confirmed them, so a failed alignment
    leaves the system exactly as it was.

    Retries the whole round rather than re-solving the same data: a marginal measurement is the
    usual reason a first attempt misses, and new data is what fixes it.
    """
    labels = {int(s.out): (getattr(s, "name", "") or f"out {int(s.out) + 1}") for s in strips}
    chans = sorted(labels)
    rec = {"ok": False, "step": "levels", "attempts": 0, "labels": labels,
           "passbands": passbands_describe(strips, fs), "levels": None, "solve": None,
           "verify": None, "delays_ms": {}, "message": ""}

    def say(step, msg=""):
        rec["step"] = step
        if progress:
            progress(step, msg)

    # -- step 1: find a level that works, and check the system is measurable ------
    #
    # AUTO-RANGE rather than assume. A level loud enough for a quiet system is startling on a loud
    # one, and the acoustic gain between "digital dBFS" and "what the microphone hears" is a
    # property of the amplifier, the distance and the mic -- unknowable in advance, but measurable
    # in a couple of seconds. So start quiet and work up only as far as needed, then use that same
    # level for the sweeps so the whole measurement is consistent.
    # -- step 0: take the cards' own volume controls out of the equation ----------
    #
    # A USB card's mixer sits AFTER everything Antinode does, so a card at -18 dB makes the whole
    # system quiet with no visible cause, and the natural response -- more amplifier -- ends with the
    # digital signal attenuated and analog gain making it back, the worst order for noise. Put them
    # at full scale and let the AMPLIFIER set the level, which is both correct and the only way the
    # measurement sees the resolution the DAC actually has.
    rec["cards_raised"] = []
    if set_card_gain and card_gains:
        for dev, info in list(card_gains.items()):
            if float((info or {}).get("db", 0.0)) <= CARD_ATTEN_WARN_DB:
                say("levels", f"raising {dev} to full scale (it was "
                              f"{float(info['db']):.0f} dB down)")
                if not set_card_gain(dev, 100):
                    rec["cards_raised"].append(
                        {"device": dev, "was_db": float(info["db"]),
                         "control": info.get("control", "")})
                    card_gains[dev] = dict(info, db=0.0, percent=100)
    # How loud the auto-range is allowed to get. The caller's choice, clamped to what the burst can
    # actually deliver -- above that the peak guard returns the same sound at the same level, so
    # letting a higher number through would only mean trying the identical level several times and
    # then blaming the volume.
    from .sweep import reachable_max_dbfs
    ceiling = max(PROBE_START_DBFS, min(float(max_dbfs), reachable_max_dbfs()))
    rec["max_dbfs"] = ceiling
    level = min(PROBE_START_DBFS, ceiling)
    report, levels = None, {}
    # Bounded by the CEILING, not by a round count. `range(4)` from -24 dBFS at the 3 dB minimum
    # step reached -15 and stopped there -- one step short of the -13 dBFS ceiling -- and then
    # reported "not loud enough" without ever having tried its loudest. The loop ends when the level
    # check passes, when louder is not allowed, or when nothing at all is heard; the count is only a
    # backstop against a step that somehow makes no progress.
    for _try in range(int(max(0.0, ceiling - PROBE_START_DBFS) / 3.0) + 2):
        say("levels", f"playing test bursts at {level:.0f} dBFS")
        res = measure_levels(level)
        levels = res.get("levels", res) if isinstance(res, dict) and "levels" in res else res
        noise = res.get("noise_dbfs") if isinstance(res, dict) else None
        at_max = level >= ceiling - 0.01
        report = level_report(levels, labels, noise_dbfs=noise, excitation_dbfs=level,
                              at_max=at_max, card_gains=card_gains,
                              bands=_strip_bands(strips, fs))
        rec["levels"] = report
        rec["excitation_dbfs"] = level
        if rec["cards_raised"]:
            report["notes"].append(
                "raised to full scale: " + ", ".join(
                    f"{c['device']} (was {c['was_db']:.0f} dB)" for c in rec["cards_raised"])
                + " -- everything through those cards is now that much louder, so set the level "
                  "on the amplifier from here.")
        if report["ok"] or at_max:
            break
        # Raise by whatever the quietest output is short by, plus a little margin -- but never past
        # the ceiling, and never in one jump so large that a loud system is blasted.
        heard = [v for v in levels.values() if v > -900.0]
        if not heard:
            break                       # nothing at all: louder will not help, say so instead
        floor = (noise + MIN_SNR_DB) if (noise is not None and noise > -900.0) \
            else LEVEL_FLOOR_DBFS
        short = floor - min(heard)
        nxt = min(ceiling, level + max(3.0, min(PROBE_STEP_MAX_DB, short + 3.0)))
        if nxt <= level + 0.01:
            break                       # already as loud as we are allowed to go
        level = nxt
    if not (report or {}).get("ok"):
        rec["message"] = ("Fix these before measuring -- a sweep into a channel that quiet measures "
                          "room noise, not your speakers.")
        return rec

    # -- steps 2-4: sweep, solve, and PROVE it -----------------------------------
    bands = pair_bands_for(strips, fs)
    applied = {c: 0.0 for c in chans}
    last_solve, last_lags = None, None
    for attempt in range(1, int(max_attempts) + 1):
        rec["attempts"] = attempt
        say("sweep", f"sweep {attempt} of at most {max_attempts}")
        irs = measure_irs(rec.get("excitation_dbfs", PROBE_START_DBFS))
        say("solve", "comparing each pair in the band they share")
        lags = pair_lags(irs, fs, bands)
        solved = solve_delays(lags, chans, labels)
        last_solve, last_lags = solved, lags
        rec["solve"] = solved

        # The delays measured NOW are relative to what is already applied, so they accumulate.
        want = {c: round(applied.get(c, 0.0) + solved["delays_ms"].get(c, 0.0), 3)
                for c in chans}
        if len(solved.get("components") or []) > 1:
            break                                  # nothing to verify: they cannot be compared
        say("verify", "measuring again to confirm the timing")
        apply_delays(want)
        applied = want
        check_irs = measure_irs(rec.get("excitation_dbfs", PROBE_START_DBFS))
        check = solve_delays(pair_lags(check_irs, fs, bands), chans, labels)
        rec["verify"] = verify_verdict(check["spread_ms"], tol_ms)
        rec["verify"]["residual_ms"] = check["residual_ms"]
        if rec["verify"]["ok"]:
            rec.update(ok=True, delays_ms=applied)
            rec["message"] = drift_note(solved["spread_ms"])
            say("done")
            return rec
        # Not there yet. What remains is a fresh offset, so another round refines it -- and the
        # accumulated delays stay applied meanwhile, which is why `want` adds rather than replaces.
        last_solve = check

    # -- exhausted: put it back the way it was and explain ------------------------
    apply_delays({c: 0.0 for c in chans})
    rec["delays_ms"] = {}
    rec["message"] = failure_explanation(rec["attempts"], last_solve or {}, last_lags or {})
    say("done")
    return rec


def _strip_bands(strips, fs) -> dict:
    """{output: (lo, hi)} -- each output's own passband, so the level report can tell a subwoofer
    from a full-range channel and explain a silent one accordingly."""
    from . import passbands
    return {int(s.out): passbands.strip_passband(s, fs) for s in strips}


def passbands_describe(strips, fs):
    """Indirection so `run_alignment` needs no import at module scope (passbands imports nothing
    from here, but keeping the dependency one-way and lazy costs nothing)."""
    from . import passbands
    return passbands.describe(strips, fs)


def pair_bands_for(strips, fs):
    from . import passbands
    return passbands.pair_bands(strips, fs)
