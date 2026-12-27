"""Turning a measurement or a correction into something on screen.

The first module of the `gui_imgui.py` split, and the split's mechanism was already here: its
`__getattr__` has named `gui_plots`, `gui_workers` and `gui_data` since the feature tabs were
extracted, and resolves a name it does not define by searching those modules at ACCESS time. So
`gui_imgui._styled_plot` and every `from .gui_imgui import _styled_plot` in a `gui_feat_*` tab keep
working with nothing re-exported. The modules were designed and never created.

**Why this cluster went first.** Measured, not guessed: with a scope-aware call graph
(`scripts/callgraph.py`) every function here is a leaf or calls only its neighbours. Its two edges
out — `targets_name` and `_AUTOSAVE` — were lazy imports back into `gui_imgui` for one commit,
because that was the only place they lived; they are plain imports from `gui_data` now, which is
where a fact about what is stored belongs. **A lazy import is a note saying the layering is wrong**,
and this one was worth paying off rather than documenting.

**What these functions must not do.** They are called while a frame is being drawn. Rendering a
view is an OBSERVATION: none of this may write to the appliance, to `settings.json`, or to disk.
`tests/test_no_write_on_render.py` renders every tab against an appliance that disagrees on every
shared field and fails on any POST, which is the general guard for that rule.

**A display curve must not encode the excitation level.** `_result_from_ba` and `_result_from_profile`
both hand back before/after curves, and they share one reference so two measurements taken at
different sweep levels can be compared at all -- `tests/test_align.py` guards it.
"""
from __future__ import annotations

import math

import numpy as np

from .analyze import next_pow2, reference_level, smooth_variable_octave
from .design import spatial_stats
from .gui_core import U, _split_measurement
from .gui_data import _AUTOSAVE, targets_name
from .gui_theme import _u32
from .gui_util import _group_label, _load_cal
from .gui_widgets import _section

#: The band every curve is levelled against. Wide and mid-range, so it is unaffected by the room's
#: modal region below it or by the mic's own top-end rise, and it moved here with the curves it
#: normalises rather than staying behind as a constant nothing near it uses.
_FR_REF_BAND = (200.0, 2000.0)

def _compute_fr() -> None:
    """Frequency response per group, all curves on ONE reference level.

    The reference matters more than it sounds. Each curve used to be shifted so that ITS OWN median
    across 200-2000 Hz sat at 0 dB -- which for a subwoofer is its STOPBAND, where it has nothing.
    Measured on this appliance's own capture: the sub's median there is 86 dB down, the mains' 42, so
    the sub's curve was lifted 44.7 dB and its 25 Hz output plotted level with the mains' midrange.
    Reported as "the sub is plotted 40 dB higher on the axis than intended", and the estimate was
    good. Worse than ugly: a crossover is a statement about the RELATIVE level of two outputs, and
    per-curve normalisation destroys exactly that -- there was no way to see where the sub and the
    mains actually cross.

    So the offset is computed once, from the groups that have real content in the reference band, and
    applied to all of them. A band-limited output then plots where it belongs: on this capture, level
    with the mains at 25-80 Hz and 33 dB down by 300 Hz.
    """
    lo, hi = _FR_REF_BAND
    raw, levels = {}, {}
    for gi, chans in enumerate(U.groups):
        irs = [p[gi] for p in U.positions.values() if gi in p]
        if not irs:
            continue
        nfft = next_pow2(max(len(ir) for ir in irs) * 2)
        f, mean_db, _ = spatial_stats(irs, U.fs, nfft)
        raw[gi] = (chans, f, mean_db)
        levels[gi] = reference_level(f, mean_db, (lo, hi))
    # The reference is the LOUDEST group's level in that band, not the average: a band-limited output
    # in the set would drag an average down and lift everything else with it. The loudest group there
    # is by definition one that reproduces it.
    ref = max(levels.values()) if levels else 0.0
    fr = {}
    for gi, (chans, f, mean_db) in raw.items():
        sm = smooth_variable_octave(f, mean_db - ref)
        m = f > 0
        fr[_group_label(chans)] = (f[m].astype(np.float32), sm[m].astype(np.float32))
    U.fr = fr


def _etc(ir: np.ndarray, fs: int, ms: float = 40.0):
    from scipy.signal import hilbert
    pk = int(np.argmax(np.abs(ir)))
    n = int(ms * 1e-3 * fs)
    seg = ir[pk: pk + n]
    env = np.abs(hilbert(seg))
    db = 20 * np.log10(env / (np.max(env) + 1e-12) + 1e-6)
    t = np.arange(len(seg)) / fs * 1e3
    return t.astype(np.float32), db.astype(np.float32)


def _fill_seat_graphs(ch: int, irs: list, fir, fs: int, nfft: int = 1 << 16) -> None:
    """Per-seat corrected views for one channel: magnitude and excess phase, one curve per
    measurement position. Fills U.seats[ch]; silently absent below two seats.

    Every other graph collapses the positions -- magnitude to a spatial average, group delay
    and CSD to the reference seat, excess phase to the coherent average. Those are the right
    defaults for judging a design, but they cannot answer "what does each chair actually
    get", which is a question worth asking of exactly the quantities the design trades
    between seats.

    The per-seat phase curve reuses excess_phase_report with a ONE-seat list: the coherent
    average of a single position is that position's own excess spectrum with coherence 1, so
    the estimator is identical to the multi-seat plot's and the numbers are commensurable.
    The gap between a seat's curve and the coherent one is that chair's own residual --
    phase the correction deliberately declines to touch, because fixing it for one seat
    breaks the others. Measured on synthetic rooms: near-minimum-phase seats can sit BELOW
    the coherent curve (their excess is genuinely ~zero), so the caption must not promise a
    direction; the gap, whichever way, is the story.
    """
    U.seats.pop(ch, None)
    if len(irs) < 2:
        return
    try:
        from .analyze import smooth_variable_octave
        from .design import excess_phase_report
        h = np.asarray(fir, float)
        Hdb = 20.0 * np.log10(np.abs(np.fft.rfft(h, nfft)) + 1e-12)
        f = np.fft.rfftfreq(nfft, 1.0 / fs)
        m = f > 0
        fm = f[m].astype(np.float32)
        mags, phs = [], []
        pf = None
        for ir in irs:
            db = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(ir, float), nfft)) + 1e-12)
            cur = (db + Hdb)[m]
            # Each seat sits at its own level (mic distance); normalise to its own midrange
            # so the overlay shows SHAPE differences between chairs, not distance.
            band = (fm >= 200) & (fm <= 2000)
            cur = cur - float(np.median(cur[band]))
            mags.append(smooth_variable_octave(fm, cur, frac_lo=12.0, frac_hi=3.0,
                                               f_hi=2000.0, domain="db").astype(np.float32))
            sf, sd, _sc = excess_phase_report([ir], fs, fir=h)
            pf = sf.astype(np.float32)
            phs.append(sd.astype(np.float32))
        cf, cd, _cc = excess_phase_report(irs, fs, fir=h)   # the coherent reference curve
        U.seats[ch] = {"f": fm, "mags": mags, "pf": pf, "phs": phs,
                       "cf": cf.astype(np.float32), "cd": cd.astype(np.float32)}
    except Exception:
        U.seats.pop(ch, None)          # a diagnostic must never fail a design or a load


def _populate_graphs(corrs: dict, meta: dict | None = None) -> bool:
    """Fill U.ba / U.gd / U.ph / U.csd / U.etc for a correction set, from its measurement.

    The design worker computes these as a side effect of designing. A loaded profile never
    had them, so Profiles could only ever show the stored before/after summary -- yet the
    filters and the measurement are both on disk, so every one of those graphs is
    reconstructible. This is that reconstruction, and it is deliberately best-effort: a
    diagnostic view must not be able to stop a profile from loading or playing.
    """
    from . import store, targets
    from .analyze import csd, group_delay_ms, smooth_variable_octave
    from .design import excess_phase_report, spatial_stats
    from scipy.signal import fftconvolve
    meta = meta or {}
    src = meta.get("source") or U.meas_name or _AUTOSAVE
    try:
        if src in store.list_measurements():
            pos, groups, _arr, fs, cal_path, _lat = store.load_measurement(src)
            positions = {i: d for i, d in enumerate(pos)}
            cal = _load_cal(cal_path)
        elif U.positions:
            positions, groups, fs, cal = U.positions, U.groups, U.fs, _load_cal(U.cal_path)
        else:
            return False
    except Exception:
        return False

    nfft, tname = 1 << 16, meta.get("target") or targets_name()
    ok = False
    for ch, c in corrs.items():
        gi = next((i for i, g in enumerate(groups) if g == [ch]), None)
        if gi is None:
            continue
        irs = [positions[t][gi] for t in sorted(positions) if gi in positions[t]]
        if not irs:
            continue
        try:
            f, db, _std = spatial_stats(irs, fs, nfft)
            if cal:
                db = cal.correct_magnitude_db(f, db)
            m = f > 0
            fm = f[m]
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
            ff = np.fft.rfftfreq(nfft, 1.0 / fs)

            def _disp(x):
                return smooth_variable_octave(fm, x, frac_lo=12.0, frac_hi=3.0,
                                              f_hi=2000.0, domain="db").astype(np.float32)
            meas = db[m]
            pred = meas + np.interp(fm, ff, H)
            # Levelled to the display's reference, and by the SAME offset for both, so the
            # correction's effect -- the whole point of the graph -- is untouched while the pair no
            # longer floats with the excitation level. spatial_stats is absolute, and the target
            # curve plotted beside these is always at 0 dB, so an unlevelled pair sat wherever the
            # sweep happened to be loud: reported as "the plotted frequency response is clearly
            # plotted too low" after the measurement path got quieter.
            _off = reference_level(fm, meas)
            meas = meas - _off
            pred = pred - _off
            U.ba[ch] = (fm.astype(np.float32), _disp(meas), _disp(pred),
                        targets.build(tname, f)[m].astype(np.float32))
            rep = irs[0]        # the reference seat, as everywhere else
            U.etc[ch] = _etc(rep, fs)
            fg, gm = group_delay_ms(rep, fs, nfft=1 << 15)
            _, gc = group_delay_ms(fftconvolve(rep, c.fir), fs, nfft=1 << 15)
            mg = (fg >= 20) & (fg <= 1000)
            U.gd[ch] = (fg[mg].astype(np.float32),
                        (gm - np.median(gm[mg]))[mg].astype(np.float32),
                        (gc - np.median(gc[mg]))[mg].astype(np.float32))
            fc, meas_sl, tms = csd(rep, fs)
            _, corr_sl, _ = csd(fftconvolve(rep, c.fir), fs)
            U.csd[ch] = (fc, meas_sl, corr_sl, tms)
            pf, pb, pc = excess_phase_report(irs, fs)
            _pf2, pa, _pc2 = excess_phase_report(irs, fs, fir=c.fir)
            U.ph[ch] = (pf.astype(np.float32), pb.astype(np.float32),
                        pa.astype(np.float32), pc.astype(np.float32))
            _fill_seat_graphs(ch, irs, c.fir, fs)
            ok = True
        except Exception:
            continue
    return ok


def _refresh_ba_from_corrections(corrections: dict) -> None:
    """Redraw the before/after predictions from a set of filters."""
    for ch, c in corrections.items():
        if ch in U.ba and c.predicted_db is not None:
            fm, me, _pr, tg = U.ba[ch]
            pr = np.interp(fm, np.asarray(c.freqs, float), np.asarray(c.predicted_db, float))
            U.ba[ch] = (fm, me, smooth_variable_octave(fm, pr, frac_lo=12.0, frac_hi=3.0,
                                                       f_hi=2000.0, domain="db").astype(np.float32),
                        tg)


def _result_from_ba(ba: dict) -> dict | None:
    """Condense the per-channel before/after (U.ba) into one channel-averaged
    result for the Playback hero: measured vs corrected vs target on a common log
    grid, plus RMS deviation-from-target before/after (the flatness score). Stored
    with the profile so a loaded profile shows its result without re-designing."""
    if not ba:
        return None
    grid = np.geomspace(20.0, 20000.0, 160)
    meas, corr, tgt = [], [], []
    for f, m, p, t in ba.values():
        f = np.asarray(f, float)
        meas.append(np.interp(grid, f, np.asarray(m, float)))
        corr.append(np.interp(grid, f, np.asarray(p, float)))
        tgt.append(np.interp(grid, f, np.asarray(t, float)))
    meas = np.mean(meas, axis=0); corr = np.mean(corr, axis=0); tgt = np.mean(tgt, axis=0)
    band = (grid >= 30) & (grid <= 16000)

    def dev(y):
        # Deviation measured at auditory (ERB) resolution: what is heard as
        # spectral shape. Narrow interference detail neither sounds like tonal
        # error nor survives a small head movement, so scoring it raw would flatter
        # or punish a profile for something inaudible.
        from .analyze import smooth_erb
        return float(np.sqrt(np.mean((smooth_erb(grid, y - tgt, "db")[band]) ** 2)))
    return {"f": grid.round(1).tolist(),
            "measured": meas.round(2).tolist(), "corrected": corr.round(2).tolist(),
            "target": tgt.round(2).tolist(),
            "dev_before": round(dev(meas), 2), "dev_after": round(dev(corr), 2)}


def _result_from_profile(corrs: dict, meta: dict, name: str = "") -> dict | None:
    """Reconstruct a profile's before/after from its FIRs + source measurement, for
    profiles saved before the result was stored. Corrected shape = measured + the
    FIR's magnitude; both mid-referenced (a flatness/shape comparison). Cheap (a few
    FFTs); returns None if no matching measurement can be found."""
    try:
        from . import store, targets
        from .design import spatial_stats
        meas_list = store.list_measurements()
        src = meta.get("source")
        if not src or src not in meas_list:
            # older profiles stored no (or an empty) source: match by profile-name
            # prefix ("Taneli V" -> "Taneli"), else the loaded set, else the only one
            byname = [m for m in meas_list if name and name.startswith(m)]
            src = (byname[0] if byname else
                   U.meas_name if U.meas_name in meas_list else
                   meas_list[0] if len(meas_list) == 1 else None)
        if not src:
            return None
        pos, groups, _arr, fs, cal_path, _lat = store.load_measurement(src)
        cal = _load_cal(cal_path)
        grid, nfft = np.geomspace(20.0, 20000.0, 160), 1 << 16
        ff = np.fft.rfftfreq(nfft, 1.0 / fs)
        mid = (grid >= 200) & (grid <= 2000)
        meas_all, corr_all = [], []
        for ch, c in corrs.items():
            gi = next((i for i, g in enumerate(groups) if g == [ch]), None)
            irs = [p[gi] for p in pos if gi in p] if gi is not None else []
            if not irs:
                continue
            f, db, _ = spatial_stats(irs, fs, nfft)
            if cal:
                db = cal.correct_magnitude_db(f, db)
            m = f > 0
            mdb = smooth_variable_octave(f[m], db[m], frac_lo=12.0, frac_hi=3.0,
                                         f_hi=2000.0, domain="db")
            meas_i = np.interp(grid, f[m], mdb)
            meas_i -= np.median(meas_i[mid])
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-9)
            hh = np.interp(grid, ff, H)
            hh -= np.median(hh[mid])
            meas_all.append(meas_i)
            corr_all.append(meas_i + hh)
        if not meas_all:
            return None
        meas, corr = np.mean(meas_all, axis=0), np.mean(corr_all, axis=0)
        tgt = targets.build(meta.get("target", targets.DEFAULT), grid)
        band = (grid >= 30) & (grid <= 16000)

        def dev(y):
            return float(np.sqrt(np.mean(((y - tgt)[band]) ** 2)))
        return {"f": grid.round(1).tolist(), "measured": meas.round(2).tolist(),
                "corrected": corr.round(2).tolist(), "target": tgt.round(2).tolist(),
                "dev_before": round(dev(meas), 2), "dev_after": round(dev(corr), 2)}
    except Exception:
        return None


def _styled_plot(implot, imgui, C, ident, size, series, *, ylabel="dB",
                 ylim=(-30, 15), xlim=(20, 20000), logx=True, xlabel="Hz",
                 yauto=False, yalways=False, vmarks=None, legend_out=False,
                 no_inputs=False, no_legend=False, legend_loc=None):
    implot.push_style_color(implot.Col_.frame_bg, C("panel"))
    implot.push_style_color(implot.Col_.plot_bg, C("plot"))
    implot.push_style_color(implot.Col_.plot_border, C("border"))
    implot.push_style_color(implot.Col_.axis_grid, C("border_soft"))
    pflags = int(implot.Flags_.no_inputs) if no_inputs else 0   # static (no pan/zoom)
    if no_legend:
        pflags |= int(implot.Flags_.no_legend)
    if implot.begin_plot(ident, size, pflags):
        yflags = int(implot.AxisFlags_.auto_fit) if yauto else 0
        implot.setup_axes(xlabel, ylabel, 0, yflags)
        if legend_out:                            # key to the right, off the data
            implot.setup_legend(implot.Location_.east, int(implot.LegendFlags_.outside))
        elif legend_loc is not None:
            # implot puts the legend north-west by default, which on a room response is
            # directly over the bass -- the loudest, most corrected and most interesting part
            # of the plot. Bottom-right is empty on every curve we draw here.
            implot.setup_legend(legend_loc, 0)
        if logx:
            implot.setup_axis_scale(implot.ImAxis_.x1, implot.Scale_.log10)
        # no_inputs plots reuse plot IDs across differing specs (e.g. Diagnose
        # findings reorder by severity); re-assert x-limits so a stale range
        # from a prior finding can't leak in and push the curve off-frame.
        xcond = int(implot.Cond_.always) if no_inputs else int(implot.Cond_.once)
        implot.setup_axis_limits(implot.ImAxis_.x1, xlim[0], xlim[1], xcond)
        if not yauto:
            # yalways re-asserts the (expand-only) limits every frame; default
            # 'once' lets the user pan/zoom freely after the first frame.
            cond = int(implot.Cond_.always) if yalways else int(implot.Cond_.once)
            implot.setup_axis_limits(implot.ImAxis_.y1, ylim[0], ylim[1], cond)
        for label, (xs, ys), cname, weight in series:
            spec = implot.Spec()
            spec.line_color = C(cname)
            spec.line_weight = weight
            implot.plot_line(label, xs, ys, spec)
        for mx, mlabel in (vmarks or []):          # vertical markers (mode/null freqs)
            spec = implot.Spec()
            spec.line_color = C("warning")
            spec.line_weight = 1.2
            implot.plot_line(mlabel or "##vm",
                             np.array([mx, mx], np.float32),
                             np.array([-1e3, 1e3], np.float32), spec)
        implot.end_plot()
    implot.pop_style_color(4)


def _result_hero(imgui, implot, C) -> None:
    """The 'is it working?' payoff: the room response before vs after correction
    collapsing toward the target, with a headline flatness improvement."""
    _section(imgui, C, "Correction result")
    r = U.result
    if r and r.get("profile"):
        imgui.text_disabled("for: " + str(r["profile"])
                            + ("" if r.get("realization", "fir") == "fir"
                               else f"  ({r['realization']})"))
    if not r:
        if U.active_profile:
            imgui.text_disabled("Before / after unavailable for this profile - its source "
                                "measurement is missing. Re-design it from a measurement to see it.")
        else:
            imgui.text_disabled("Design or load a profile to see the before / after.")
        return
    f = np.asarray(r["f"], np.float32)
    meas, corr, tgt = (np.asarray(r[k], np.float32) for k in ("measured", "corrected", "target"))
    before, after = float(r.get("dev_before", 0.0)), float(r.get("dev_after", 0.0))
    improve = max(0.0, (1.0 - after / before) * 100.0) if before > 1e-6 else 0.0
    # headline numbers
    imgui.text(f"{before:.1f} dB")
    imgui.same_line(); imgui.text_disabled("->"); imgui.same_line()
    imgui.text_colored(C("accent"), f"{after:.1f} dB")
    imgui.same_line(); imgui.text_disabled("deviation from target")
    # flatness bar — fills up with how much flatter the room got
    if improve >= 1.0:
        imgui.push_style_color(imgui.Col_.plot_histogram, C("success"))
        imgui.push_style_color(imgui.Col_.frame_bg, C("panel"))
        imgui.progress_bar(min(1.0, improve / 100.0), imgui.ImVec2(-1, 14), f"{improve:.0f}% flatter")
        imgui.pop_style_color(2)
    else:
        imgui.text_disabled("magnitude flatness roughly unchanged (this profile may target "
                            "decay/phase rather than level)")
    # before / after / target
    vals = np.concatenate([meas, corr, tgt])
    lo = math.floor(float(vals.min()) / 3) * 3 - 2
    hi = math.ceil(float(vals.max()) / 3) * 3 + 2
    if hi - lo < 24:
        hi = lo + 24
    # Fill whatever is left of the container rather than claiming a fixed 208 px. The hero
    # lives in a fixed-height child so it cannot push the live graphs off the bottom, and a
    # fixed plot height inside a fixed container is over-determined: the text above it came
    # to ~100 px, the plot asked for 208, and the 250 px child therefore always showed a
    # scrollbar of its own. Flexing means the sum closes by construction at any budget.
    _h = max(110.0, imgui.get_content_region_avail().y - 4.0)
    _styled_plot(implot, imgui, C, "##result", imgui.ImVec2(-1, _h), [
        ("before", (f, meas), "meas", 1.6),
        ("after", (f, corr), "corr", 2.6),
        ("target", (f, tgt), "target", 1.4)],
        ylim=(lo, hi), no_inputs=True, yalways=True,
        legend_loc=implot.Location_.south_east)


def _target_preview(imgui, implot, C, targets, name, ident, height=92.0) -> None:
    """A small static plot of the selected target curve's shape (dB re midrange,
    20 Hz-20 kHz log) so its tilt/shelves are visible before designing."""
    f = np.geomspace(20.0, 20000.0, 220).astype(np.float32)
    y = targets.build(name, f).astype(np.float32)
    lo = min(-9.0, math.floor(float(y.min()) / 3) * 3 - 1)
    hi = max(9.0, math.ceil(float(y.max()) / 3) * 3 + 1)
    _styled_plot(implot, imgui, C, ident, imgui.ImVec2(-1, height),
                 [("target", (f, y), "accent", 2.4)], xlim=(20, 20000), ylim=(lo, hi),
                 ylabel="dB", xlabel="", no_inputs=True, yalways=True, no_legend=True)


def _target_badge(imgui, C, name, kind) -> None:
    """A one-line "acting on X" indicator for the tabs that touch a machine's engine.

    Playback and Measure act on the AUDIO ENGINE (kind "engine"); Routing acts on the instance
    being CONFIGURED (kind "config"), which can differ. Everything else is local computation
    and gets no badge -- the absence is the point, so the never-remote tabs read as never-
    remote. The kind comes from _tab_defs, so this never has to know the tab order.
    """
    engine = (U.remote_host or "").strip()
    eng_name = engine or "this computer"
    if kind == "engine":                 # Measure, Playback -> the audio engine
        who = eng_name
        if name == "Measure" and _split_measurement():
            who = f"{eng_name} plays, this computer records"
        label, col = f"engine: {who}", ("accent" if engine else "muted")
    elif kind == "config":               # Routing -> the configured instance
        hw = (U.hw_host or "").strip()
        label, col = f"configuring: {hw or 'this computer'}", ("accent" if hw else "muted")
    else:
        return                           # Correct / Profiles / Lab / Diagnose / Remote: none
    p = imgui.get_cursor_screen_pos()
    dl = imgui.get_window_draw_list()
    dl.add_text(imgui.ImVec2(p.x, p.y), _u32(imgui, C, col), "> " + label)
    imgui.dummy(imgui.ImVec2(0, imgui.get_text_line_height() + 2))

