"""Commensurable metrics for comparing correction algorithms.

The trap this exists to avoid: every new algorithm looks best on the metric it
happens to optimise. So no stage computes its own score. This module is the single
evaluator, it is never imported by a design stage, and it always returns the *whole*
vector — a variant that improves one number while quietly wrecking another has
nowhere to hide.

`SUITE_VERSION` is bumped whenever a metric's definition changes, and is stored with
any recorded result, so old scores are never silently compared against new ones.

Everything is measured at auditory (ERB) resolution where a perceptual reading is
intended, because narrow interference detail neither sounds like tonal error nor
survives a small head movement.
"""
from __future__ import annotations

import numpy as np

from .analyze import erb_hz, smooth_erb

SUITE_VERSION = "4"   # added clarity_c50_db, edt_s, mtf_mean, excitation_dev_db

#: Measured uncertainty per metric — the band inside which two algorithms are NOT
#: distinguishable. Estimated by leave-one-position-out resampling over two real
#: captures (5 seats and 3 seats) across all three realizations: design from every
#: subset with one seat removed, take the std of each metric, pool as RMS. That
#: measures how much a score depends on *which seats happened to be measured*, which
#: is the dominant uncertainty when ranking algorithms on a room — larger than sweep
#: noise, and the thing that actually decides whether a difference is real.
#:
#: This replaces a 0.1 dB placeholder that was never measured and was ~6x too tight
#: for the headline metric, so small differences read as wins when they were not.
#: What it does NOT cover: pure repeatability at a fixed seat (no repeated sweeps
#: exist in the corpus) and any drift between capture sessions.
#:
#: ⚠️ **This band applies to UNPAIRED comparisons only** — two designs scored on whatever
#: seats each happened to get. For a PAIRED comparison, where two designs are evaluated on
#: the identical seat subset, seat-selection uncertainty is common-mode and cancels, so
#: this band is far too conservative and will report real effects as ties. Measured case:
#: the direct-field objective improves direct-sound accuracy by 0.38 dB, which is a "tie"
#: against the 0.57 dB band here, but paired leave-one-out over the same subsets gives
#: -0.380 +- 0.046 dB (SE, n=8, all 8 the same sign) - an effect 8x its own error bar.
#: Use `paired_effect()` for that case.
NOISE_BAND = {
    "dev_target_db": 0.57,
    "interaural_db": 0.24,
    "interaural_worst_db": 0.56,
    "peak_boost_db": 0.22,
    "excursion_effort": 7.4e6,
}

#: Metrics where a LOWER value is better. Anything not listed is informational.
LOWER_IS_BETTER = {
    "dev_target_db", "interaural_db", "interaural_worst_db", "seat_spread_db",
    "pre_ring_db", "pre_ring_erb_db", "peak_boost_db", "excursion_effort",
    "model_error_db", "direct_dev_target_db", "excitation_dev_db",
}

#: Metrics where a HIGHER value is better, so `compare` does not read an improvement as a
#: regression. Clarity and modulation transfer both go the other way from every deviation
#: metric here, which is exactly the trap a single LOWER_IS_BETTER set invites.
HIGHER_IS_BETTER = {"clarity_c50_db", "clarity_c80_db", "definition_pct", "mtf_mean"}


#: Evaluation grid density. Measured convergence: interaural error reads 1.51 dB at
#: n=320, 0.95 at 1024, 0.88 at 4096 — a sparse grid *samples* narrow dips instead of
#: letting the ERB smoother average them, inflating every deviation metric. 2048 is
#: past the knee, so scores don't depend on the grid. Changing this changes all
#: scores: bump SUITE_VERSION with it.
_GRID_N = 2048


def _grid(lo=20.0, hi=20000.0, n=None):
    return np.geomspace(lo, hi, n or _GRID_N)


def _at(freqs, values, grid):
    return np.interp(grid, np.asarray(freqs, float), np.asarray(values, float))


def deviation_from_target(corrections: dict, target_fn, lo=30.0, hi=16000.0) -> float:
    """RMS deviation of the predicted corrected response from target, ERB-domain,
    channel-averaged. The headline 'how flat did we get' number."""
    g = _grid()
    band = (g >= lo) & (g <= hi)
    devs = []
    for c in corrections.values():
        if c.predicted_db is None:
            continue
        y = _at(c.freqs, c.predicted_db, g) - target_fn(g)
        y = smooth_erb(g, y, "db")
        mid = (g >= 200) & (g <= 2000)
        if mid.any():
            y = y - np.median(y[mid])
        devs.append(float(np.sqrt(np.mean(y[band] ** 2))))
    return float(np.mean(devs)) if devs else float("nan")


def direct_dev_target_db(corrections: dict, irs_by_ch: dict, fs: int,
                         target_fn, lo=500.0, hi=16000.0) -> float:
    """RMS deviation of the corrected DIRECT SOUND from target, ERB domain.

    The counterpart to `deviation_from_target`, which scores the steady-state response.
    Both are needed, and neither alone settles anything: a design that flattens the
    steady state generally leaves the direct sound wrong by whatever the reflected
    spectrum was, and a design that flattens the direct sound deliberately leaves the
    steady state unflat. Reporting only one would be exactly the "every algorithm wins on
    its own metric" failure this module exists to prevent.

    Band starts at 500 Hz because below the transition the direct sound cannot be
    separated from the reflected field by any window shorter than the modal decay, so
    the number would be meaningless down there.
    """
    from .directfield import direct_and_total_db
    g = _grid()
    band = (g >= lo) & (g <= hi)
    devs = []
    for ch, c in corrections.items():
        irs = irs_by_ch.get(ch)
        if not irs:
            continue
        nfft = 1 << 16
        f, d_db, _t = direct_and_total_db(list(irs), fs, nfft)
        H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
        corrected = _at(f, d_db + H[: len(f)], g)
        y = corrected - target_fn(g)
        y = smooth_erb(g, y, "db")
        mid = (g >= 500) & (g <= 2000)
        if mid.any():
            y = y - np.median(y[mid])
        devs.append(float(np.sqrt(np.mean(y[band] ** 2))))
    return float(np.mean(devs)) if devs else float("nan")


def interaural(corrections: dict, left=0, right=1, lo=100.0, hi=10000.0):
    """(RMS, worst-case) interaural spectral mismatch in the auditory domain.
    ILD JND is ~0.5-1 dB, so this is a hard perceptual yardstick, not a proxy."""
    if left not in corrections or right not in corrections:
        return float("nan"), float("nan")
    g = _grid()
    band = (g >= lo) & (g <= hi)
    a, b = corrections[left], corrections[right]
    if a.predicted_db is None or b.predicted_db is None:
        return float("nan"), float("nan")
    d = _at(a.freqs, a.predicted_db, g) - _at(b.freqs, b.predicted_db, g)
    mid = (g >= 200) & (g <= 2000)
    if mid.any():
        d = d - np.median(d[mid])
    e = smooth_erb(g, d, "db")[band]
    return float(np.sqrt(np.mean(e ** 2))), float(np.abs(e).max())


def peak_boost_db(corrections: dict, nfft: int = 1 << 16) -> float:
    """Largest boost any channel applies — the headroom the limiter must absorb."""
    peaks = []
    for c in corrections.values():
        H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
        f = np.fft.rfftfreq(nfft, 1.0 / c.fs)
        peaks.append(float(H[(f >= 20) & (f <= 20000)].max()))
    return max(peaks) if peaks else float("nan")


def pre_ring_db(corrections: dict) -> float:
    """Energy arriving before the filter's *intended* arrival, dB re total.

    Pre-echo is only masked within a few ms (Dolan & Small, JASA 75, 1984), so this is
    the audible cost of buying phase correction with latency. It must be measured against
    the intended arrival, not against wherever the impulse happens to peak: a causal
    zero-latency filter has its arrival at n=0 and everything after it is legitimate
    build-up, so measuring "energy before the peak" reported such a filter as having
    -3 dB of pre-ring when it has none by construction.
    """
    out = []
    for c in corrections.values():
        h = np.asarray(c.fir, float)
        arrival = int(getattr(c, "latency_samples", 0) or 0)
        if arrival <= 0:                    # causal, no deliberate delay -> no pre-ring
            out.append(-120.0)
            continue
        pre = float(np.sum(h[:arrival] ** 2))
        tot = float(np.sum(h ** 2)) + 1e-30
        out.append(10.0 * np.log10(max(pre / tot, 1e-12)))
    return float(np.mean(out)) if out else float("nan")


def pre_ring_erb_db(corrections: dict, lo=30.0, hi=16000.0, n_bands: int = 24,
                    nfft: int = 1 << 16, floor_db: float = 40.0) -> float:
    """Pre-echo audibility, weighted by the ear's own temporal resolution per band.

    `pre_ring_db` counts *all* energy before the intended arrival equally, which is
    wrong in both directions: it under-penalises treble pre-ring (a millisecond at
    4 kHz is plainly audible) and over-penalises bass pre-ring (twenty milliseconds
    at 30 Hz is not, which is the whole reason a phase correction can afford a
    latency budget at all). DRC reached the same conclusion in v2.2.0 and made its
    pre-echo truncation frequency-dependent.

    The yardstick used here is the auditory filter's *own* equivalent rectangular
    duration. Analysing band `fc` with a Gaussian of equivalent rectangular
    bandwidth ERB(fc) fixes the matched time constant exactly — for a Gaussian
    amplitude response of width sigma, ERB = sigma·sqrt(pi) and the equivalent
    rectangular duration of the power envelope is 1/(2·sigma·sqrt(pi)), so

        tau(f) = 1 / (2 · ERB(f))

    18.6 ms at 20 Hz, 3.8 ms at 1 kHz, 0.55 ms at 8 kHz. Energy arriving earlier
    than tau(f) before the intended arrival is spread further than that band's
    auditory filter smears it anyway, so it is a candidate for being heard as a
    separate event; energy inside tau(f) is not distinguishable from the filter's
    own ringing.

    Reported relative to the floor an ideal impulse shows through the same analysis
    (a Gaussian tail, ~22 dB down), so 0 dB means "no more early energy than a
    perfect filter" and the number is not an artefact of the analysis bandwidth.
    Combined as the worst band, because pre-echo detection is a per-band detection
    task: one audible band is audible. Bands more than `floor_db` below the loudest
    band are excluded first — the ratio is scale-free, so a band carrying no
    meaningful energy can post a large pre-echo fraction on numerical residue alone
    and take over a plain maximum. That gate does not fire on a real correction
    filter, whose bands sit within ~10 dB of each other; it exists so the metric
    cannot be dominated by something inaudible.

    Deliberately NOT the same rule the design uses to size its windows
    (`design._fdw`'s cycles ramp). A metric that shares its criterion with the stage
    it scores can only agree with it. These two disagree — ERB-matched windows are
    several times *shorter* in the bass than the cycles ramp — which is what makes
    this worth measuring.
    """
    fcs = np.geomspace(lo, hi, n_bands)
    out = []
    for c in corrections.values():
        h = np.asarray(c.fir, float)
        arrival = int(getattr(c, "latency_samples", 0) or 0)
        if arrival <= 0:
            out.append(-120.0)          # causal: no deliberate delay, no pre-ring
            continue
        fs = int(c.fs)
        f = np.fft.rfftfreq(nfft, 1.0 / fs)
        H = np.fft.rfft(h, nfft)
        d = np.zeros(nfft)
        d[arrival] = 1.0
        D = np.fft.rfft(d)
        rows = []
        for fc in fcs:
            erb = float(erb_hz(np.array([fc]))[0])
            sigma = erb / np.sqrt(np.pi)
            W = np.exp(-0.5 * ((f - fc) / sigma) ** 2)
            tau_n = int(round(fs / (2.0 * erb)))
            cut = arrival - tau_n
            if cut <= 0:                # window reaches back past t=0: nothing to see
                continue
            def ratio(X):
                x = np.fft.irfft(X * W, nfft)
                pre = float(np.sum(x[:cut] ** 2))
                tot = float(np.sum(x ** 2)) + 1e-30
                return pre / tot, tot
            (r, tot), (r0, _) = ratio(H), ratio(D)
            rows.append((tot, 10.0 * np.log10(max(r, 1e-12) / max(r0, 1e-12))))
        if not rows:
            out.append(-120.0)
            continue
        loudest = max(t for t, _ in rows)
        keep = [v for t, v in rows
                if t >= loudest * 10.0 ** (-floor_db / 10.0)]
        out.append(max(keep) if keep else -120.0)
    return float(np.mean(out)) if out else float("nan")


def excursion_effort(corrections: dict, lo=20.0, hi=200.0) -> float:
    """Low-frequency drive weighted by displacement cost. Cone excursion for a given
    SPL grows as 1/f², so equal dB of boost is not equal risk: this integrates
    |G(f)|²/f⁴ over the bass. Comparative only — it is not an absolute mm figure,
    which would need driver parameters we deliberately do not guess at."""
    g = _grid(lo, hi, 512)
    tot = []
    for c in corrections.values():
        H = np.abs(np.fft.rfft(np.asarray(c.fir, float), 1 << 16))
        f = np.fft.rfftfreq(1 << 16, 1.0 / c.fs)
        mag = np.interp(g, f, H)
        tot.append(float(np.trapezoid((mag ** 2) / (g ** 4), g) * 1e12))
    return float(np.mean(tot)) if tot else float("nan")


def seat_spread_db(position_responses: list, lo=30.0, hi=300.0) -> float:
    """Seat-to-seat spread (std across positions) of the LF response.

    ⚠️ **This is a property of the ROOM, not of a single-channel correction, and it
    cannot be used to score one.** A per-channel filter adds the same dB at every seat,
    so it drops out of a standard deviation taken across seats:
    ``std_p(m_p + H) == std_p(m_p)``. Measured on real captures, the value is identical
    for corrected and uncorrected responses to three decimals (Femma 4.219 corrected vs
    4.221 uncorrected; Tripla 3.046 vs 3.049), and identical across Max Boost 6 vs 9 and
    ERB cap on vs off. Any apparent difference is rounding in the per-seat median
    referencing.

    It becomes informative only when sources are driven *differently* — the multi-source
    LF stages — because then the applied gain is not common across seats. Use it there,
    and read it as a room descriptor everywhere else.

    `position_responses` is a list of (freqs, db). Needs >=2 positions; NaN otherwise —
    a NaN is the honest answer for a single-position capture, not a zero.
    """
    if len(position_responses) < 2:
        return float("nan")
    g = _grid(lo, hi, 512)
    stack = np.stack([_at(f, db, g) for f, db in position_responses])
    stack = stack - np.median(stack, axis=1, keepdims=True)
    return float(np.mean(np.std(stack, axis=0)))


def modal_decay_report(modes, thresholds=None) -> dict:
    """Pass/fail of modal decay against measured audibility thresholds, so the modal
    stage has a calibrated stopping point rather than 'as much damping as possible'.

    Thresholds are the level-controlled ones from Fazenda, Stephenson & Goldberg,
    JASA 137(3):1088-1098, 2015 (music program), which is the experiment that
    isolates decay from level: 0.51 s at 63 Hz, 0.30 s at 125 Hz, 0.12 s at 250 Hz,
    interpolated on a log-frequency axis and held flat outside.
    """
    tf = np.array([32.0, 63.0, 125.0, 250.0])
    tt = np.array([0.90, 0.51, 0.30, 0.12])
    if thresholds is not None:
        tf, tt = thresholds
    rows, over = [], 0
    for m in modes or []:
        f = float(getattr(m, "f_hz", np.nan))
        t = float(getattr(m, "t60_s", np.nan))
        lim = float(np.interp(np.log2(max(f, 1e-6)), np.log2(tf), tt))
        bad = t > lim
        over += int(bad)
        rows.append({"f_hz": round(f, 1), "t60_s": round(t, 3),
                     "threshold_s": round(lim, 3), "audible": bad})
    return {"modes": rows, "n_over_threshold": over}


def room_clarity(irs_by_ch: dict, fs: int) -> dict:
    """C50/C80, D50, EDT and mean MTF of the CORRECTED responses, channel-averaged.

    The first metrics here that say anything about clarity rather than about spectrum. A
    room can score well on every deviation metric and still smear dialogue, and until now
    nothing in this suite could see that.

    Computed on the reference seat, like every other single-point measure (see
    diagnose._ref_seat for why that has to be consistent).
    """
    from .analyze import clarity_db, definition_pct, edt_s, mtf
    c50, c80, d50, edt, mm = [], [], [], [], []
    for irs in (irs_by_ch or {}).values():
        if not irs:
            continue
        ir = np.asarray(irs[0], dtype=float)      # reference seat
        for acc, v in ((c50, clarity_db(ir, fs, 50.0)), (c80, clarity_db(ir, fs, 80.0)),
                       (d50, definition_pct(ir, fs)), (edt, edt_s(ir, fs))):
            if v == v:
                acc.append(v)
        _f, m = mtf(ir, fs)
        if m.size:
            mm.append(float(np.mean(m)))

    def avg(a, nd=2):
        return round(float(np.mean(a)), nd) if a else None
    return {"clarity_c50_db": avg(c50), "clarity_c80_db": avg(c80),
            "definition_pct": avg(d50, 1), "edt_s": avg(edt, 3), "mtf_mean": avg(mm, 3)}


def excitation_dev_db(corrections: dict, target_fn, lo=30.0, hi=16000.0) -> float:
    """Deviation from target in the AUDITORY EXCITATION domain, channel-averaged.

    `deviation_from_target` compares ERB-smoothed spectra, which approximates the auditory
    filter with a rectangle and cannot represent the upward spread of masking at all. This
    compares excitation patterns through asymmetric roex filters instead, so a deviation the
    ear's own masking hides scores as the small error it is.

    Reported alongside the ERB version rather than replacing it: they answer the same
    question with different fidelity, and a metric that silently changed definition would
    make every stored score incomparable.
    """
    from .psychoacoustics import excitation_deviation_db
    g = _grid(lo, hi, 256)                    # coarser: the roex sum is O(n^2)
    out = []
    for c in corrections.values():
        if c.predicted_db is None:
            continue
        y = _at(c.freqs, c.predicted_db, g)
        out.append(excitation_deviation_db(g, y, target_fn(g)))
    return float(np.mean(out)) if out else float("nan")


def evaluate(corrections: dict, target_fn, *, position_responses=None,
             achieved=None, irs_by_ch=None, fs=None) -> dict:
    """Score a correction set. Always returns every metric, so improvements can't be
    reported without their costs.

    achieved: optional {ch: (freqs, db)} re-measured through the running chain, which
        adds `model_error_db` — the only metric here that is not self-referential,
        because it compares the prediction against reality.
    """
    rms, worst = interaural(corrections)
    out = {
        "suite_version": SUITE_VERSION,
        "dev_target_db": round(deviation_from_target(corrections, target_fn), 3),
        "interaural_db": round(rms, 3) if rms == rms else None,
        "interaural_worst_db": round(worst, 3) if worst == worst else None,
        "peak_boost_db": round(peak_boost_db(corrections), 3),
        "pre_ring_db": round(pre_ring_db(corrections), 2),
        "pre_ring_erb_db": round(pre_ring_erb_db(corrections), 2),
        "excursion_effort": round(excursion_effort(corrections), 4),
        "seat_spread_db": None,
        "model_error_db": None,
        "direct_dev_target_db": None,
        "excitation_dev_db": round(excitation_dev_db(corrections, target_fn), 3),
    }
    if irs_by_ch and fs:
        out.update(room_clarity(irs_by_ch, int(fs)))
        v = direct_dev_target_db(corrections, irs_by_ch, int(fs), target_fn)
        out["direct_dev_target_db"] = round(v, 3) if v == v else None
    if position_responses:
        s = seat_spread_db(position_responses)
        out["seat_spread_db"] = round(s, 3) if s == s else None
    if achieved:
        g = _grid()
        band = (g >= 40) & (g <= 16000)
        errs = []
        for ch, c in corrections.items():
            if ch not in achieved or c.predicted_db is None:
                continue
            af, adb = achieved[ch]
            r = _at(af, adb, g) - _at(c.freqs, c.predicted_db, g)
            r = smooth_erb(g, r, "db")
            mid = (g >= 200) & (g <= 2000)
            if mid.any():
                r = r - np.median(r[mid])
            errs.append(float(np.sqrt(np.mean(r[band] ** 2))))
        if errs:
            out["model_error_db"] = round(float(np.mean(errs)), 3)
    return out


def paired_effect(diffs) -> dict:
    """Summarise a PAIRED comparison: the per-subset difference between two designs
    evaluated on identical data.

    Use this, not NOISE_BAND, whenever both designs saw the same seats. The unpaired band
    includes seat-selection variance that a paired comparison cancels, and applying it
    here reports real effects as ties (see the note on NOISE_BAND).

    `diffs` is a sequence of (candidate - baseline) values, one per resampled subset.
    """
    d = np.asarray(list(diffs), dtype=float)
    d = d[np.isfinite(d)]
    if d.size < 2:
        return {"n": int(d.size), "mean": float(d.mean()) if d.size else float("nan"),
                "se": float("nan"), "consistent": None, "significant": None}
    se = float(d.std(ddof=1) / np.sqrt(d.size))
    mean = float(d.mean())
    return {"n": int(d.size), "mean": round(mean, 4), "se": round(se, 4),
            "ci95": [round(mean - 2 * se, 4), round(mean + 2 * se, 4)],
            "consistent": bool(np.all(d < 0) or np.all(d > 0)),
            "significant": bool(se > 0 and abs(mean) > 2 * se)}


def compare(baseline: dict, candidate: dict, noise_band: dict | None = None) -> dict:
    """Compare two metric dicts. A candidate 'wins' only if it improves its declared
    target metric AND regresses no other metric beyond the measurement noise band.

    noise_band: {metric: tolerance}, overriding the measured `NOISE_BAND` per metric.
    Metrics with no measured band fall back to 0.1, which is a guess — treat a
    'win' on one of those as unproven.
    """
    nb = {k: 0.1 for k in LOWER_IS_BETTER}
    nb.update(NOISE_BAND)
    nb.update(noise_band or {})
    from .psychoacoustics import ripple_jnd_db
    audible_db = float(ripple_jnd_db(1.0))     # a broad, octave-wide spectral error
    rows, regressions = {}, []
    for k in sorted(LOWER_IS_BETTER | HIGHER_IS_BETTER):
        a, b = baseline.get(k), candidate.get(k)
        if a is None or b is None:
            continue
        # Direction matters: clarity and modulation transfer improve UPWARD, and treating
        # them like a deviation would report every real improvement as a regression.
        delta = (b - a) if k in LOWER_IS_BETTER else (a - b)
        worse = delta > nb.get(k, 0.1)
        row = {"baseline": a, "candidate": b, "delta": round(b - a, 3), "regressed": worse}
        if k in ("dev_target_db", "direct_dev_target_db", "excitation_dev_db",
                 "interaural_db", "interaural_worst_db"):
            # Real and AUDIBLE are different questions. NOISE_BAND answers the first; this
            # answers the second, and on this project's own evidence several measured
            # improvements are real without being audible.
            row["audible"] = bool(abs(b - a) >= audible_db)
        rows[k] = row
        if worse:
            regressions.append(k)
    return {"metrics": rows, "regressions": regressions,
            "audibility_threshold_db": round(audible_db, 2)}
