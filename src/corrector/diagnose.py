"""Room diagnosis - turn a set of measured impulse responses into human-language
findings, each paired with the measurement graph that shows it.

Each detector inspects the *uncorrected* room response and returns a `Finding`:
a severity, a plain-English explanation of what's wrong (and why it matters), a
concrete fix, and a `plot` describing the graph to draw alongside the text. The
GUI's Diagnose tab renders one card per finding.

Detectors are deliberately independent and additive - new ones can be dropped in
without touching the others. `diagnose()` runs them all and sorts by severity.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .analyze import next_pow2, smooth_variable_octave, _EPS

# severity -> rank (higher = worse) and palette colour name used by the GUI
SEVERITY_RANK = {"good": 0, "minor": 1, "moderate": 2, "severe": 3}
SEVERITY_COLOR = {"good": "success", "minor": "accent",
                  "moderate": "warning", "severe": "danger"}


@dataclass
class Finding:
    key: str                       # detector id
    severity: str                  # good | minor | moderate | severe
    title: str                     # short headline
    detail: str                    # human-language explanation (what + why)
    fix: str                       # what to do about it
    metric: float = 0.0            # the headline number
    plot: dict = field(default_factory=dict)   # graph spec (see _plot helpers)


@dataclass
class Diagnosis:
    findings: list                 # list[Finding], worst first
    summary: str = ""


# ---- shared analysis --------------------------------------------------------

def _channel_response(irs: list, fs: int, nfft: int | None = None):
    """Power-average the magnitude over positions, normalise to the midrange, and
    return (freqs, broad_db, fine_db, level_db). broad = tonal (1/6-oct), fine =
    modal (1/24-oct in the bass so room modes read at their true height). level_db
    is the *absolute* mid-band level (before normalisation) so channel level
    imbalance is still detectable after each channel is normalised to its own mid."""
    nfft = nfft or next_pow2(max(len(x) for x in irs) * 2)
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    p = np.zeros(len(freqs))
    for ir in irs:
        p += np.abs(np.fft.rfft(ir, nfft)) ** 2
    p /= len(irs)
    db = 10.0 * np.log10(p + _EPS)
    mid = (freqs >= 200) & (freqs <= 2000)
    level_db = float(np.median(db[mid])) if np.any(mid) else 0.0
    db -= level_db
    broad = smooth_variable_octave(freqs, db, frac_lo=6, frac_hi=3, domain="power")
    fine = smooth_variable_octave(freqs, db, frac_lo=24, frac_hi=6, domain="power")
    return freqs, broad, fine, level_db


def _band(freqs, lo, hi):
    return (freqs >= lo) & (freqs <= hi)


def _group_label(chans) -> str:
    names = {0: "L", 1: "R", 2: "Sub"}
    return "+".join(names.get(c, str(c)) for c in chans)


def _plot(series, *, xlim, logx=True, ylabel="dB", xlabel="Hz", ylim=None, vmarks=None):
    """Build a graph spec. series: [(label, xs, ys, color, weight)]. vmarks: list
    of (x, label) vertical markers."""
    return {"series": [(lbl, (np.asarray(xs, np.float32), np.asarray(ys, np.float32)),
                        col, w) for lbl, xs, ys, col, w in series],
            "xlim": xlim, "ylim": ylim, "logx": logx, "xlabel": xlabel,
            "ylabel": ylabel, "vmarks": vmarks or []}


# ---- detectors --------------------------------------------------------------
# Each takes the prepared per-channel responses and returns a Finding or None.

def _detect_tonal(freqs, broad):
    """Overall spectral tilt vs the neutral in-room slope (~-0.8 dB/oct)."""
    m = _band(freqs, 100, 10000)
    x, y = np.log2(freqs[m]), broad[m]
    slope, intercept = np.polyfit(x, y, 1)
    dev = slope + 0.8
    if slope > -0.2:
        sev, word = ("moderate" if slope > 0.3 else "minor"), "bright / thin"
        why = ("Highs sit high relative to the lows, which reads as thin, forward "
               "or fatiguing - a flat in-room measurement already sounds bright "
               "because the room adds reflected treble energy.")
    elif slope < -1.6:
        sev, word = ("moderate" if slope < -2.0 else "minor"), "dark / dull"
        why = "The top end falls away steeply, which reads as dull, closed-in or muffled."
    else:
        sev, word = "good", "well balanced"
        why = "The broad tilt sits close to the preferred gentle downslope - a neutral start."
    fit = slope * x + intercept
    detail = (f"Overall spectral tilt is {slope:+.2f} dB/octave (a neutral room sits "
              f"near -0.8). {why}")
    fix = ("Pick a target curve to set the tilt you like - 'Vocal clarity' or 'Harman' "
           "to warm a bright room, 'Gentle tilt' if it's already close." if sev != "good"
           else "No action needed; choose a target curve to taste.")
    plot = _plot([("measured", freqs[m], y, "meas", 2.0),
                  ("tilt fit", freqs[m], fit, "accent", 1.5)],
                 xlim=(100, 10000), ylabel="dB re mid")
    return Finding("tonal", sev, f"Tonal balance: {word}", detail, fix, float(slope), plot)


def _local_trend(y, frac=0.15):
    """A smooth trend line via a wide moving average (in samples)."""
    n = max(3, int(len(y) * frac) | 1)
    k = np.ones(n) / n
    return np.convolve(np.pad(y, n // 2, mode="edge"), k, mode="valid")[:len(y)]


def _detect_modes(freqs, fine):
    """Bass peaks that stand proud of the local trend - room modes / boom."""
    from scipy.signal import find_peaks
    m = _band(freqs, 20, 250)
    f, y = freqs[m], fine[m]
    trend = _local_trend(y)
    excess = y - trend
    idx, _ = find_peaks(excess, prominence=2.0, distance=max(1, len(f) // 40))
    peaks = sorted(((float(f[i]), float(excess[i])) for i in idx
                    if excess[i] >= 3.0), key=lambda p: -p[1])
    if not peaks:
        return Finding("modes", "good", "Room modes: none prominent",
                       "No strong bass peaks stand out - the low end is even.",
                       "Nothing to do here.", 0.0,
                       _plot([("bass response", f, y, "meas", 2.0)], xlim=(20, 250)))
    worst_f, worst_h = peaks[0]
    sev = "severe" if worst_h > 8 else "moderate" if worst_h > 5 else "minor"
    lst = ", ".join(f"{int(pf)} Hz (+{ph:.0f} dB)" for pf, ph in peaks[:4])
    detail = (f"Bass peaks stand above the surrounding level at: {lst}. These are room "
              f"modes - standing waves that pile up energy at specific frequencies, heard "
              f"as boom or one-note bass. The worst is {int(worst_f)} Hz at +{worst_h:.0f} dB.")
    fix = ("EQ can pull these down cleanly (the correction does this automatically). For the "
           "decay as well as the level, a bit of bass trapping or sub placement helps.")
    plot = _plot([("bass response", f, y, "meas", 2.0),
                  ("local trend", f, trend, "muted", 1.2)],
                 xlim=(20, 250), vmarks=[(pf, f"{int(pf)}Hz") for pf, _ in peaks[:4]])
    return Finding("modes", sev, f"Room modes: peak at {int(worst_f)} Hz (+{worst_h:.0f} dB)",
                   detail, fix, worst_h, plot)


def _detect_nulls(freqs, fine):
    """Deep bass dips - cancellation nulls that EQ cannot safely fill."""
    from scipy.signal import find_peaks
    m = _band(freqs, 25, 250)
    f, y = freqs[m], fine[m]
    trend = _local_trend(y)
    depth = trend - y
    idx, _ = find_peaks(depth, prominence=3.0, distance=max(1, len(f) // 40))
    nulls = sorted(((float(f[i]), float(depth[i])) for i in idx
                    if depth[i] >= 6.0), key=lambda p: -p[1])
    if not nulls:
        return None
    worst_f, worst_d = nulls[0]
    sev = "moderate" if worst_d > 12 else "minor"
    lst = ", ".join(f"{int(nf)} Hz (-{nd:.0f} dB)" for nf, nd in nulls[:3])
    detail = (f"Deep bass dips at: {lst}. These are cancellation nulls - a reflection "
              f"arriving out of phase with the direct sound. Unlike peaks, they are a "
              f"position/geometry problem, not a level one.")
    fix = ("Do NOT try to EQ these up - filling a null wastes huge headroom for little "
           "audible gain and can overload the driver. Move the sub, the speaker, or the "
           "listening seat by 20-50 cm; a second sub or the multi-sub controller fills them.")
    plot = _plot([("bass response", f, y, "meas", 2.0),
                  ("local trend", f, trend, "muted", 1.2)],
                 xlim=(25, 250), vmarks=[(nf, f"{int(nf)}Hz") for nf, _ in nulls[:3]])
    return Finding("nulls", sev, f"Bass null at {int(worst_f)} Hz (-{worst_d:.0f} dB)",
                   detail, fix, worst_d, plot)


def _detect_extension(freqs, broad):
    """Where the bass rolls off (-6 dB below the midrange level)."""
    m = _band(freqs, 15, 200)
    f, y = freqs[m], broad[m]
    below = np.where(y <= -6.0)[0]
    # scan up from the bottom for the first frequency that recovers to -6 dB
    f6 = None
    for i in range(len(f)):
        if y[i] > -6.0:
            f6 = float(f[i])
            break
    if f6 is None:
        f6 = float(f[-1])
    sev = "good" if f6 <= 35 else "minor" if f6 <= 50 else "moderate"
    detail = (f"Usable output reaches down to about {int(f6)} Hz (the -6 dB point). "
              + ("That's deep, full-range bass." if f6 <= 35 else
                 "Sub-bass below this is rolled off - kick and low synths will feel light."
                 if f6 > 50 else "Solid bass extension for most music."))
    fix = ("Room gain and sub placement can extend this; a subwoofer crossed in low is the "
           "reliable fix." if f6 > 45 else "No action needed.")
    plot = _plot([("bass response", f, y, "meas", 2.0),
                  ("-6 dB", f, np.full_like(f, -6.0), "muted", 1.0)],
                 xlim=(15, 200), vmarks=[(f6, f"{int(f6)}Hz")])
    return Finding("extension", sev, f"Bass extension: ~{int(f6)} Hz (-6 dB)",
                   detail, fix, f6, plot)


def _detect_seat_variance(per_pos, freqs):
    """Seat-to-seat magnitude spread in the bass (needs >1 position)."""
    if len(per_pos) < 2:
        return None
    arr = np.asarray(per_pos)                       # positions x freqs (smoothed dB)
    std = np.std(arr, axis=0)
    m = _band(freqs, 20, 300)
    mean_std = float(np.mean(std[m]))
    sev = "severe" if mean_std > 6 else "moderate" if mean_std > 3.5 else \
          "minor" if mean_std > 2 else "good"
    detail = (f"Across your {len(per_pos)} measured positions the bass response varies by "
              f"{mean_std:.1f} dB on average. "
              + ("Seats hear very different bass - one boomy, another thin - so a single EQ "
                 "can only be right for one of them." if mean_std > 3.5 else
                 "The bass is fairly consistent from seat to seat - a single correction "
                 "will serve the whole area well."))
    fix = ("Spatial averaging (already used when you measure multiple points) trades a little "
           "per-seat accuracy for consistency. To actually shrink the spread, add a second "
           "sub and enable low-frequency mode control." if mean_std > 3.5
           else "No action needed.")
    plot = _plot([("seat-to-seat spread", freqs[m], std[m], "warning", 2.0)],
                 xlim=(20, 300), ylabel="dB std", ylim=(0, max(6.0, mean_std * 1.5 + 2)))
    return Finding("seat_variance", sev, f"Seat-to-seat bass spread: {mean_std:.1f} dB",
                   detail, fix, mean_std, plot)


def _detect_imbalance(resp_by_ch):
    """Left/right level and spectral match (needs channels 0 and 1)."""
    if 0 not in resp_by_ch or 1 not in resp_by_ch:
        return None
    f, l_broad, _, l_level = resp_by_ch[0]
    _, r_broad, _, r_level = resp_by_ch[1]
    level_diff = float(l_level - r_level)          # absolute mid-band level gap
    spectral = float(np.sqrt(np.mean((l_broad[_band(f, 100, 10000)]
                                      - r_broad[_band(f, 100, 10000)]) ** 2)))
    sev = "moderate" if abs(level_diff) > 2.5 or spectral > 3.5 else \
          "minor" if abs(level_diff) > 1.2 or spectral > 2.0 else "good"
    louder = "left" if level_diff > 0 else "right"
    detail = (f"Left vs right differ by {level_diff:+.1f} dB in level (the {louder} channel is "
              f"louder in the mids) and {spectral:.1f} dB RMS across the spectrum. "
              + ("Enough to pull the stereo image off-centre and blur it." if sev != "good"
                 else "That's a good match - the image should sit centred and stable."))
    fix = ("Check speaker toe-in, distances and any level trim; asymmetric side walls/furniture "
           "cause spectral mismatch. The correction level-matches the channels automatically."
           if sev != "good" else "No action needed.")
    band = _band(f, 40, 16000)
    plot = _plot([("left", f[band], l_broad[band], "L", 2.0),
                  ("right", f[band], r_broad[band], "R", 2.0)],
                 xlim=(40, 16000), ylabel="dB re mid")
    return Finding("imbalance", sev, f"Channel match: {level_diff:+.1f} dB L/R",
                   detail, fix, abs(level_diff), plot)


def _detect_reflections(ir, fs, label=""):
    """Strongest early reflection for one channel: its extra path length and level."""
    from scipy.signal import hilbert
    tag = f" [{label}]" if label else ""
    key = f"reflections_{label}" if label else "reflections"
    ir = np.asarray(ir, dtype=float)
    pk = int(np.argmax(np.abs(ir)))
    seg = ir[pk: pk + int(0.030 * fs)]
    if len(seg) < 32:
        return None
    env = np.abs(hilbert(seg))
    db = 20.0 * np.log10(env / (env.max() + _EPS) + _EPS)
    t = np.arange(len(seg)) / fs * 1e3
    etc = [("energy-time", t, db, "accent", 1.8),
           ("-18 dB", t, np.full_like(t, -18.0), "muted", 1.0)]
    base_plot = dict(xlim=(0, 30), logx=False, xlabel="ms", ylabel="dB", ylim=(-60, 3))
    # sub-sample reflections; ignore <1 ms (that's the direct sound's own spread)
    refls = [(d, lv) for d, lv in _reflections_list(ir, fs, pk, max_ms=30.0, floor_db=-18.0, top=6)
             if d >= 1.0]
    if not refls:
        return Finding(key, "good", f"Early reflections{tag}: well controlled",
                       f"The {label or 'speaker'} channel has no strong early reflection within "
                       "30 ms of the direct sound - imaging should stay clean.",
                       "Nothing to do here.", 0.0, _plot(etc, **base_plot))
    r_t, r_db = refls[0]
    surplus_m = r_t / 1e3 * C_SOUND
    # Severity from AUDIBILITY, not from a fixed level. A reflection's audibility depends on
    # its delay as well as its level -- the fusion window tolerates a great deal -- so fixed
    # -10/-15 dB cuts called the same level "moderate" at 2 ms and at 25 ms, where the
    # perceptual reality is quite different. See psychoacoustics.reflection_verdict.
    from .psychoacoustics import echo_threshold_db, reflection_verdict
    verdict, margin = reflection_verdict(r_t, r_db)
    sev = ("moderate" if (r_db >= float(echo_threshold_db(r_t)) or margin >= 6.0)
           else "minor" if margin >= 0.0 else "good")
    lines = "\n".join(
        f"   - {rt:.2f} ms  -  +{rt / 1e3 * C_SOUND:.2f} m extra path  -  {rl:.0f} dB"
        f"  ({reflection_verdict(rt, rl)[1]:+.0f} dB re audibility)"
        for rt, rl in refls)
    detail = (f"Early reflections on the {label or 'speaker'} channel (extra path = how much "
              "farther the echo travelled, speaker->surface->seat):\n" + lines +
              f"\nThe strongest is {surplus_m:.2f} m / {r_db:.0f} dB. Reflections this strong and "
              "early comb-filter the direct sound (a hollow, phasey colouration) and smear imaging.")
    fix = ("A ~{:.2f} m extra path points at a nearby boundary - a side wall, the ceiling, or a "
           "desk/console bounce. Treat that first-reflection point with absorption, or move the "
           "speaker off the boundary. Mixed-phase correction eases the timing but can't remove "
           "the reflection itself.".format(surplus_m) if sev != "good"
           else "Early reflections are well controlled.")
    plot = _plot(etc, vmarks=[(r_t, f"+{surplus_m:.2f} m")], **base_plot)
    return Finding(key, sev,
                   f"Early reflection{tag}: +{surplus_m:.2f} m path ({r_db:.0f} dB, "
                   f"{r_t:.1f} ms) - {verdict}",
                   detail, fix, r_db, plot)


def _detect_polarity(positions, groups, fs):
    """Relative L/R polarity - a channel wired backwards inverts its impulse."""
    single = [(gi, g[0]) for gi, g in enumerate(groups) if len(g) == 1]
    rep = positions[_ref_seat(positions)]
    peak_sign, early = {}, {}
    for gi, ch in single:
        ir = rep.get(gi)
        if ir is None:
            continue
        ir = np.asarray(ir, dtype=float)
        pk = int(np.argmax(np.abs(ir)))
        peak_sign[ch] = 1.0 if ir[pk] >= 0 else -1.0
        early[ch] = (ir, pk)
    if 0 not in peak_sign or 1 not in peak_sign:
        return None
    lo, hi = early[0][1], early[1][1]
    tl = (np.arange(-40, 80) / fs * 1e3)
    yl = early[0][0][lo - 40: lo + 80]
    yr = early[1][0][hi - 40: hi + 80]
    norm = lambda y: y / (np.max(np.abs(y)) + _EPS)
    plot = _plot([("L direct", tl[:len(yl)], norm(yl), "L", 2.0),
                  ("R direct", tl[:len(yr)], norm(yr), "R", 2.0)],
                 xlim=(-0.8, 1.6), logx=False, xlabel="ms", ylabel="norm.", ylim=(-1.1, 1.1))
    if peak_sign[0] != peak_sign[1]:
        return Finding("polarity", "severe", "Polarity: L and R are opposite",
                       "The left and right impulses point in opposite directions - one channel "
                       "is wired in reverse polarity (swapped +/- at the speaker or in the cable/"
                       "amp). Bass partially cancels between the speakers and the centre image "
                       "becomes vague and phasey.",
                       "Swap the + and - terminals on ONE speaker (or fix the reversed cable) so "
                       "both channels match. Re-measure to confirm the impulses align.", 1.0, plot)
    return Finding("polarity", "good", "Polarity: L and R match",
                   "Both channels' impulses point the same way - polarity is consistent, so the "
                   "centre image and bass sum correctly.", "No action needed.", 0.0, plot)


def _detect_driver_notch(per_pos, freqs):
    """A deep notch that is the SAME at every seat is in the speaker (a crossover/
    driver phase cancellation - two drivers fighting), not the room (whose notches
    move with position)."""
    from scipy.signal import find_peaks
    out = None
    for ch, mags in per_pos.items():
        if len(mags) < 2:
            continue
        arr = np.asarray(mags)
        avg = arr.mean(axis=0)
        std = arr.std(axis=0)
        m = np.where((freqs >= 1000) & (freqs <= 6000))[0]
        f, y, sd = freqs[m], avg[m], std[m]
        trend = _local_trend(y, frac=0.25)
        depth = trend - y
        idx, _ = find_peaks(depth, prominence=4.0, distance=max(1, len(f) // 30))
        cand = [(f[i], depth[i], sd[i]) for i in idx if depth[i] >= 10.0 and sd[i] < 2.5]
        if not cand:
            continue
        nf, nd, nsd = max(cand, key=lambda c: c[1])
        sev = "moderate" if nd > 15 else "minor"
        if out is None or nd > out[0]:
            lbl = _group_label([ch])
            detail = (f"Channel {lbl} has a deep notch at {int(nf)} Hz (-{nd:.0f} dB) that barely "
                      f"changes between seats (+/-{nsd:.1f} dB). A room reflection would move from "
                      f"seat to seat; a *fixed* notch here points at the speaker itself - most "
                      f"likely two drivers cancelling around the crossover (a driver wired out of "
                      f"polarity, or a crossover phase/overlap problem).")
            fix = ("Check that speaker's crossover region: try reversing the polarity of one "
                   "driver (tweeter or mid) and re-measure - if the notch fills in, that was it. "
                   "Otherwise it's a crossover phase-overlap issue (component drift or design). "
                   "EQ can't fix a cancellation notch; it must be corrected acoustically.")
            plot = _plot([(f"{lbl} avg", f, y, "meas", 2.0),
                          ("seat spread +/-", f, sd - 30.0, "muted", 1.2)],
                         xlim=(1000, 6000), vmarks=[(nf, f"{int(nf)}Hz")])
            out = (nd, Finding("driver_notch", sev,
                               f"Speaker notch: {lbl} -{nd:.0f} dB at {int(nf)} Hz (fixed)",
                               detail, fix, nd, plot))
    return out[1] if out else None


def _detect_ringing(ir, fs):
    """How long bass modes ring - the 'boom that lingers' (decay, not just level)."""
    from .analyze import csd
    freqs, slices, times = csd(ir, fs, window_ms=220.0, n_slices=22)
    if len(slices) < 4:
        return None
    arr = np.asarray(slices)                       # (n_slices, n_freq) dB re global peak
    times = np.asarray(times, dtype=float)
    band = np.where((freqs >= 20) & (freqs <= 200))[0]
    if not len(band):
        return None
    decay = {}
    for bi in band:
        c = arr[:, bi]
        pk = int(np.argmax(c))                     # modal energy peaks as it rings up
        rel = c[pk:] - c[pk]                        # dB below this bin's own peak
        below = np.nonzero(rel <= -15.0)[0]
        # ring time = from the modal peak down to -15 dB (not from t=0: a mode can
        # build up after the direct sound, so t=0 isn't the reference).
        decay[float(freqs[bi])] = (float(times[pk + below[0]] - times[pk])
                                   if len(below) else float(times[-1] - times[pk]))
    worst_f = max(decay, key=decay.get)
    worst_t = decay[worst_f]
    sev = ("severe" if worst_t > 350 else "moderate" if worst_t > 200 else
           "minor" if worst_t > 130 else "good")
    detail = (f"The {int(worst_f)} Hz region takes about {worst_t:.0f} ms to decay 15 dB. "
              + ("That's a long ring - heard as boomy, one-note or 'lingering' bass that "
                 "smears kick drums and bass lines together." if sev != "good" else
                 "That's well damped: bass notes start and stop cleanly."))
    fix = ("Ringing is a decay problem, not just a level one - EQ lowers the peak height but "
           "porous bass trapping in the room corners (or a second sub) "
           "actually shortens the decay. Mixed-phase correction tightens the onset."
           if sev != "good" else "No action needed.")
    col = arr[:, int(np.argmin(np.abs(freqs - worst_f)))]
    col = col - col.max()                          # 0 dB at the modal peak, decays down
    plot = _plot([(f"{int(worst_f)} Hz decay", times, col, "warning", 2.0),
                  ("-15 dB", times, np.full_like(times, -15.0), "muted", 1.0)],
                 xlim=(0, float(times[-1]) or 200.0), logx=False, xlabel="ms",
                 ylabel="dB re peak", ylim=(-40, 2))
    return Finding("ringing", sev, f"Modal ringing: {int(worst_f)} Hz rings ~{worst_t:.0f} ms",
                   detail, fix, worst_t, plot)


def _detect_quality(positions, groups, fs):
    """Is the measurement itself trustworthy? SNR (signal vs noise floor) and the
    number of positions averaged."""
    single = [gi for gi, g in enumerate(groups) if len(g) == 1]
    rep_ir, snrs = None, []
    for pos in positions:
        for gi in single:
            ir = pos.get(gi)
            if ir is None:
                continue
            ir = np.asarray(ir, dtype=float)
            if rep_ir is None:
                rep_ir = ir
            sig = float(np.max(np.abs(ir)))
            noise = float(np.sqrt(np.mean(ir[int(0.75 * len(ir)):] ** 2))) + 1e-12
            snrs.append(20.0 * np.log10(sig / noise + _EPS))
    if not snrs or rep_ir is None:
        return None
    snr = float(np.median(snrs))
    npos = len(positions)
    sev = ("moderate" if snr < 25 else "minor" if snr < 38 or npos < 3 else "good")
    detail = (f"Signal-to-noise is about {snr:.0f} dB across {npos} position(s). "
              + ("That's low - background noise is competing with the measurement, so the "
                 "correction below ~100 Hz may chase noise. Measure quieter/louder." if snr < 25
                 else "Plenty of dynamic range for a clean correction." if snr >= 38
                 else "Adequate, though more level or a quieter room would firm up the bass.")
              + ("" if npos >= 3 else " Only a few positions - averaging more (3-5) makes the "
                 "correction robust across the seating area rather than one exact spot."))
    fix = ("Raise the playback level (without clipping the mic), quiet the room, and capture "
           "3-5 positions ~30-50 cm apart." if sev != "good" else "Measurement quality is good.")
    # energy-decay curve (Schroeder): shows where the response sinks into the noise floor
    pk = int(np.argmax(np.abs(rep_ir)))
    seg = rep_ir[pk: pk + int(0.4 * fs)] ** 2
    edc = np.cumsum(seg[::-1])[::-1]
    edc_db = 10.0 * np.log10(edc / (edc.max() + _EPS) + _EPS)
    t = np.arange(len(edc_db)) / fs * 1e3
    plot = _plot([("energy decay", t, edc_db, "accent", 2.0),
                  (f"noise floor ~ -{snr:.0f} dB", t, np.full_like(t, -snr), "muted", 1.0)],
                 xlim=(0, 400), logx=False, xlabel="ms", ylabel="dB", ylim=(-80, 3))
    return Finding("quality", sev, f"Measurement quality: {snr:.0f} dB SNR, {npos} position(s)",
                   detail, fix, snr, plot)


# ---- room geometry (top-down map) -------------------------------------------

C_SOUND = 343.0                    # m/s (room temperature)


def _layout_angle(idx: int, n: int) -> float:
    """Assumed loudspeaker angle (deg, 0 = front, + = right) for a standard
    layout. Distances are measured; only the angle is a convention."""
    if n <= 1:
        return 0.0
    if n == 2:
        return (-28.0, 28.0)[idx]
    if n == 3:
        return (-28.0, 28.0, 0.0)[idx]
    return -40.0 + 80.0 * idx / (n - 1)


def _parabolic(y, i):
    """Sub-sample peak location offset (+/-0.5) and refined value via a 3-point
    parabolic fit around index i - pushes timing resolution below one sample."""
    if i <= 0 or i >= len(y) - 1:
        return 0.0, float(y[i])
    a, b, c = float(y[i - 1]), float(y[i]), float(y[i + 1])
    denom = a - 2.0 * b + c
    if abs(denom) < 1e-12:
        return 0.0, b
    d = 0.5 * (a - c) / denom
    d = max(-0.5, min(0.5, d))
    return d, b - 0.25 * (a - c) * d


def _ref_seat(positions: list, seat: int | None = None) -> int:
    """Index of the seat single-point analyses should use: the reference (first) one.

    Everything that describes ONE point in the room -- geometry, reflection surplus,
    polarity -- has to agree on which point. The reference seat is the one the arrival
    times were captured at, and the one the correction weights highest, so it is the only
    consistent choice. `seat` overrides it for deliberately inspecting another chair.
    """
    if not positions:
        return 0
    if seat is None:
        return 0
    return int(min(max(seat, 0), len(positions) - 1))


def _reflections_list(ir, fs, pk, max_ms=25.0, floor_db=-22.0, top=4):
    """Early reflections after the direct sound as (delay_ms, level_db).

    Both the direct peak and each reflection peak are located to sub-sample
    precision (parabolic interpolation), so the delay - and therefore the echo
    path length - is far more accurate than the 1/fs (~7 mm at 48 kHz) grid."""
    from scipy.signal import hilbert, find_peaks
    ir = np.asarray(ir, dtype=float)
    # sub-sample position of the direct sound (on the raw IR magnitude)
    dd, _ = _parabolic(np.abs(ir), pk)
    direct_pos = pk + dd
    seg = ir[pk: pk + int(max_ms * 1e-3 * fs)]
    if len(seg) < 16:
        return []
    env = np.abs(hilbert(seg))
    db = 20.0 * np.log10(env / (env.max() + _EPS) + _EPS)
    idx, _ = find_peaks(db, height=floor_db, distance=max(1, int(0.0004 * fs)))
    out = []
    for i in idx:
        jd, val = _parabolic(db, i)               # sub-sample reflection peak
        delay_ms = ((pk + i + jd) - direct_pos) / fs * 1e3
        # keep 0.8 ms .. (window - 1 ms): the tail edge of the envelope is an artifact
        if 0.8 < delay_ms < max_ms - 1.0:
            out.append((delay_ms, val))
    out.sort(key=lambda r: -r[1])
    return out[:top]


def room_geometry(positions: list, groups: list, fs: int, listen_m: float = 2.2,
                  arrivals: dict | None = None, latency_s: float | None = None,
                  dist_override: dict | None = None,
                  seat: int | None = None) -> dict | None:
    """Top-down geometry recoverable from a single omni mic at one seat.

    Returns {absolute, listen_m, speakers:[{ch, angle, dist, rel, delay_ms}],
    reflections:{ch:[{delay_ms, surplus, level}]}}. Speaker *relative* distances
    (from the direct-sound arrival times) are always exact. If `arrivals` and the
    measured buffering delay `latency_s` are given, distances are ABSOLUTE
    (dist = (arrival/fs - latency_s)-c); otherwise the absolute scale is anchored
    at `listen_m` for the nearest speaker. Angles follow a standard layout.
    Reflection surplus = extra path length vs the direct sound (direction unknown)."""
    single = [(gi, g[0]) for gi, g in enumerate(groups) if len(g) == 1]
    if not positions or not single:
        return None
    # The REFERENCE seat, not the middle of the list.
    #
    # This is a geometry of one point in the room, and the two halves of it have to come
    # from the SAME point. Absolute speaker distances are derived from `arrivals`, and
    # arrivals are only ever captured at the first seat (store.save_measurement writes one
    # arrival per channel; the capture worker records it at the lowest slot). Taking the
    # reflections from `positions[len // 2]` therefore combined distances measured at seat 0
    # with reflections measured at some other chair as soon as there were three or more
    # positions -- so every reflection surplus was referenced to a direct path that did not
    # belong to it. It is also the seat the rest of the app calls the main one, and weights
    # highest.
    rep = positions[_ref_seat(positions, seat)]
    refl = {}
    chans = []
    for gi, ch in single:
        ir = rep.get(gi)
        if ir is None:
            continue
        # Reflections are found relative to THIS IR's own direct peak (robust
        # locally); the inter-channel *distance* comes from `arrivals`, not the
        # windowed-IR argmax (which can land on a reflection or the noise floor).
        pk = int(np.argmax(np.abs(np.asarray(ir))))
        refl[ch] = _reflections_list(ir, fs, pk)
        chans.append(ch)
    if not chans:
        return None
    chans.sort()

    # Direct-sound arrival samples per channel: prefer the authoritative
    # schedule-relative `arrivals` (used for the correction's time alignment);
    # only if they're absent fall back to the per-IR peak.
    have_arr = arrivals is not None and all(ch in arrivals for ch in chans)
    if have_arr:
        direct = {ch: float(arrivals[ch]) for ch in chans}
    else:
        direct = {ch: float(np.argmax(np.abs(np.asarray(rep[gi]))))
                  for gi, ch in single if ch in chans}

    # Absolute distances need the buffering delay + arrivals, and must be
    # physically plausible (separate device clocks give a meaningless delay).
    PLAUSIBLE = (0.2, 15.0)                                      # metres
    absolute = latency_s is not None and have_arr
    abs_dist = {}
    if absolute:
        for ch in chans:
            abs_dist[ch] = (direct[ch] / fs - float(latency_s)) * C_SOUND
        if not all(PLAUSIBLE[0] <= d <= PLAUSIBLE[1] for d in abs_dist.values()):
            absolute, abs_dist = False, {}                      # timing unreliable -> anchor
    if not absolute:
        d_min = min(direct.values())
        for ch in chans:
            abs_dist[ch] = listen_m + (direct[ch] - d_min) / fs * C_SOUND
        anchor = listen_m
    else:
        anchor = min(abs_dist.values())

    # User overrides win outright (per-speaker, persisted) - for setups where the
    # auto scale can't be recovered.
    overridden = set()
    if dist_override:
        for ch in chans:
            if ch in dist_override:
                abs_dist[ch] = float(dist_override[ch])
                overridden.add(ch)
        anchor = min(abs_dist.values())

    speakers = []
    for i, ch in enumerate(chans):
        speakers.append({"ch": ch, "angle": _layout_angle(i, len(chans)),
                         "dist": abs_dist[ch], "rel": abs_dist[ch] - anchor,
                         "delay_ms": (abs_dist[ch] - anchor) / C_SOUND * 1e3,
                         "override": ch in overridden})
    reflections = {ch: [{"delay_ms": d, "surplus": d / 1e3 * C_SOUND, "level": lv}
                        for d, lv in refl[ch]] for ch in chans}
    return {"listen_m": listen_m, "absolute": absolute,
            # Which seat this describes, and how many were available. A geometry is a
            # property of one point in the room, so a multi-point capture has to say which.
            "seat": _ref_seat(positions, seat), "n_seats": len(positions),
            "speakers": speakers, "reflections": reflections}


# ---- entry ------------------------------------------------------------------

def diagnose(positions: list, groups: list, fs: int) -> Diagnosis:
    """Run all detectors over the measured positions and return a sorted Diagnosis.

    positions: list over mic positions of {group_index: impulse_response}.
    groups:    list of channel-lists (the measurement layout).
    """
    single = [(gi, g[0]) for gi, g in enumerate(groups) if len(g) == 1]
    resp_by_ch: dict = {}
    per_pos_bass: dict = {}
    rep_by_ch: dict = {}
    rep_ir = None
    for gi, ch in single:
        irs = [p[gi] for p in positions if gi in p]
        if not irs:
            continue
        resp_by_ch[ch] = _channel_response(irs, fs)
        # The reference seat for anything single-point, matching room_geometry: the
        # reflection and polarity findings describe ONE chair, and it has to be the same
        # chair the arrival times and the correction weighting refer to. Measured on a
        # 5-seat capture, the old middle-seat pick reported a strongest reflection of
        # +2.73 m / 7.9 ms where the reference seat has +0.28 m / 0.8 ms.
        rep_by_ch[ch] = irs[_ref_seat(irs)]
        if rep_ir is None:
            rep_ir = irs[_ref_seat(irs)]
        # per-position smoothed magnitude for the variance detector
        freqs = resp_by_ch[ch][0]
        mags = []
        nfft = next_pow2(max(len(x) for x in irs) * 2)
        for ir in irs:
            H = np.abs(np.fft.rfft(ir, nfft))
            db = 20.0 * np.log10(H + _EPS)
            db -= np.median(db[_band(freqs, 200, 2000)])
            mags.append(smooth_variable_octave(freqs, db, frac_lo=6, frac_hi=3, domain="power"))
        per_pos_bass[ch] = mags

    findings: list = []
    if not resp_by_ch:
        return Diagnosis([], "No single-channel measurements to analyse.")

    # primary channel for per-channel detectors (left, or the lowest index present)
    pch = 0 if 0 in resp_by_ch else min(resp_by_ch)
    freqs, broad, fine, _ = resp_by_ch[pch]

    for fn in (_detect_tonal(freqs, broad),
               _detect_modes(freqs, fine),
               _detect_nulls(freqs, fine),
               (_detect_ringing(rep_ir, fs) if rep_ir is not None else None),
               _detect_extension(freqs, broad),
               _detect_seat_variance(per_pos_bass.get(pch, []), freqs),
               _detect_imbalance(resp_by_ch),
               _detect_polarity(positions, groups, fs),
               _detect_driver_notch(per_pos_bass, freqs),
               _detect_quality(positions, groups, fs)):
        if fn is not None:
            findings.append(fn)
    # reflections reported per channel (L and R can differ)
    for ch in sorted(rep_by_ch):
        fn = _detect_reflections(rep_by_ch[ch], fs, label=_group_label([ch]))
        if fn is not None:
            findings.append(fn)

    findings.sort(key=lambda x: -SEVERITY_RANK[x.severity])
    worst = [f for f in findings if SEVERITY_RANK[f.severity] >= 2]
    if worst:
        summary = f"{len(worst)} issue(s) worth attention - worst: {worst[0].title}."
    else:
        summary = "No serious problems detected - the room is in good shape."
    return Diagnosis(findings, summary)
