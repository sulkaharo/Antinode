"""The Correct tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations

import numpy as np

from .gui_imgui import (  # shared helpers, resolved at render time (no cycle)
    U, _bg, _correction_graphs, _design_is_stale, _design_settings, _design_signature,
    _design_worker, _driver_ceiling, _knob, _primary, _refine_worker, _running,
    _tune_worker,
    _save_profile_worker, _save_settings, _secondary, _section, _target_preview,
    _verify_worker, np, re, run, time)


def _verify_panel(imgui, C) -> None:
    """The closed loop, spelled out: measure -> correct -> verify -> refine. Each step
    says what it will do, what the numbers mean, and what to do next."""
    _section(imgui, C, "Verify & refine")
    playing = _running() == "corrected"
    have = bool(getattr(_design_worker, "corrections", {}))
    imgui.push_text_wrap_pos(0.0)
    if not have:
        imgui.text_disabled("Design a correction first, then verify it by re-measuring the "
                            "room through the running filters.")
        imgui.pop_text_wrap_pos()
        return
    if not playing:
        imgui.text_disabled("1. Start CORRECTED playback (Playback tab).")
        imgui.text_disabled("2. Put the mic back at the main seat.")
        imgui.text_colored(C("warning"), "verification needs corrected playback running")
        imgui.pop_text_wrap_pos()
        return
    imgui.text_disabled("Put the mic back at the MAIN SEAT, pointing at the ceiling, then "
                        "verify: it plays a sweep through the live correction and measures "
                        "what actually arrives.")
    if _secondary(imgui, C, "Verify (re-measure through the correction)", imgui.ImVec2(-1, 30)):
        _bg(_verify_worker)
    imgui.spacing()
    imgui.text_disabled("Or let it run the loop itself: measure, fold in what is left, re-engage, "
                        "measure again. It keeps the BEST pass rather than the last one, stops as "
                        "soon as the gain is inside what re-measuring the same room would move, "
                        "and times the sub against the mains first - the one thing a per-channel "
                        "design cannot do, since what you hear through a crossover is the sum.")
    imgui.set_next_item_width(120)
    _changed, U.tune_passes = imgui.slider_int("max passes##tunep",
                                               int(getattr(U, "tune_passes", 5) or 5), 2, 5)
    if _primary(imgui, C, "Auto-tune (measures repeatedly)", imgui.ImVec2(-1, 30)):
        _bg(_tune_worker, int(getattr(U, "tune_passes", 5) or 5))
    if U.tune_log:
        imgui.spacing()
        for line in U.tune_log:
            imgui.text_disabled("  " + str(line))
    v = U.verify
    if v:
        imgui.spacing()
        d = v["dev_target"]
        col = "success" if d < 3.0 else "warning" if d < 5.0 else "danger"
        imgui.text_colored(C(col), f"{d:.1f} dB RMS from target")
        imgui.same_line()
        imgui.text_disabled("<- what the mic actually hears")
        if v.get("residual") is not None:
            r = v["residual"]
            imgui.text_colored(C("success") if r < 2.0 else C("warning"),
                               f"{r:.1f} dB vs predicted")
            imgui.same_line()
            imgui.text_disabled("<- model error")
            imgui.text_disabled("A small model error means the design predicted reality well. "
                                "A large one points at the chain (levels, latency, a device "
                                "resampling) rather than at the room.")
        decay = v.get("decay") or {}
        if decay:
            imgui.spacing()
            imgui.text("Modal decay at the seat")
            imgui.same_line()
            imgui.text_disabled("<- T20, before vs after")
            # The number every other line here cannot give you. Everything above is MAGNITUDE:
            # how far the response sits from a target curve. A mode flattened in magnitude can
            # still ring for a second, and a correction can make the room ring LONGER while every
            # figure above improves -- measured on a real 2.1, a 36 Hz mode went 703 -> 1694 ms
            # with nothing on screen to say so.
            worse = 0
            for f in sorted(decay):
                v = decay[f]
                b, a = v[0], v[1]
                lvl = (v[3] - v[2]) if len(v) > 3 and v[2] == v[2] and v[3] == v[3] else None
                pct = (a - b) / b * 100.0 if b else 0.0
                if pct > 5.0:
                    worse += 1
                col = "success" if pct < -5.0 else "danger" if pct > 5.0 else "muted"
                # Level beside decay, always. A mode can be made to stop ringing by simply
                # removing it, and below ~50 Hz in a small room the modes largely ARE the
                # bass -- so a decay figure on its own can look like a win while the low end
                # quietly leaves. That is what happened here, and only an A/B against another
                # product caught it.
                lt = "" if lvl is None else f"   level {lvl:+5.1f} dB"
                lcol = C("danger") if (lvl is not None and lvl < -3.0) else C(col)
                imgui.text_colored(lcol, f"   {f:6.1f} Hz   {b:5.0f} -> {a:5.0f} ms"
                                         f"   {pct:+5.0f}%{lt}")
            imgui.text_disabled("Shorter is better: it is how long the room keeps ringing after "
                                "the music stops. A mode can be flat in level and still ring, "
                                "which is why the dB figures above cannot answer this.")
            if worse:
                imgui.text_colored(C("danger"),
                                   f"{worse} mode(s) ring LONGER than before the correction")
                imgui.text_disabled("Boost at a modal frequency does this, and so does a very "
                                    "long FIR doing narrow work down low. Check the design's "
                                    "boost limit before trusting the bass.")
        imgui.spacing()
        imgui.text_disabled("Refine folds the remaining error back into the filters - "
                            "ERB-smoothed, bounded to 3 dB, inside your boost budget - then "
                            "re-engages so you can verify again.")
        if _primary(imgui, C, "Refine from this measurement", imgui.ImVec2(-1, 30)):
            _bg(_refine_worker)
        imgui.text_disabled("measured at one seat, so the refinement is deliberately gentle; "
                            "run verify -> refine twice at most, then stop")
    elif U.refined:
        imgui.text_colored(C("accent"), "refined - verify again to confirm it improved")
    imgui.pop_text_wrap_pos()
def _fold(imgui, C, label: str, hint: str = "", default_open: bool = False) -> bool:
    """A foldable section. Returns True when open.

    `default_open` for the two that shape the filter itself — its type and its curve.
    Those are not "advanced"; they are the second and third things anyone changes after
    the target. The rest stay closed so the panel opens short.
    """
    flags = int(imgui.TreeNodeFlags_.default_open) if default_open else 0
    open_ = imgui.collapsing_header(label, flags)
    if open_ and hint:
        imgui.text_disabled(hint)
    return open_
def _correct_source_and_target(imgui, implot, C, targets) -> None:
    src = (U.meas_name + " - " if U.meas_name else "live - ") + f"{len(U.positions)} positions"
    imgui.text_disabled("SOURCE:  " + src)
    imgui.text_disabled("TARGET CURVE")
    imgui.set_next_item_width(-1)
    _, U.target_sel = imgui.combo("##target", U.target_sel, targets.names())
    _target_preview(imgui, implot, C, targets, targets.names()[U.target_sel], "##tgtprev")
    imgui.push_style_color(imgui.Col_.text, C("muted"))
    imgui.text_wrapped(targets.DESCRIPTIONS[targets.names()[U.target_sel]])
    imgui.pop_style_color()
    imgui.spacing()
def _correct_filter_type(imgui, C) -> None:
    """Realisation, and the two controls that decide latency. Folded: the default is the
    tested one, and the choice only matters if you care about lip-sync or bass phase."""
    imgui.push_text_wrap_pos(0.0)
    for key, label, blurb in (
        ("fir", "Convolution FIR (default)",
         "16k-tap minimum-phase FIR plus the bounded excess-phase stage. The "
         "excess-phase correction is what costs 85 ms of latency; magnitude-only "
         "would be zero."),
        ("parallel-phase", "Parallel + phase correction  *experimental",
         "The same bank, but the target's phase is set to minus the room's measured "
         "excess phase - weighted by how consistent it is across positions, so only "
         "the position-stable part is chased - and made realisable by spending a "
         "latency budget sized from your measured reflection arrivals. Delay is spent "
         "where it is inaudible (tens of ms in the bass, a fraction of a ms up high), "
         "so latency is frequency-dependent with no crossover. Measured: 18% less "
         "excess group delay for 0.35 dB of magnitude accuracy."),
        ("parallel", "Parallel fixed-pole  *experimental",
         "A bank of ~95 second-order sections with poles placed analytically on the "
         "room's measured modes and never fitted, so the fit is one convex solve and "
         "stability is structural. Magnitude-only and minimum-phase, so zero latency. "
         "Measured on the stored captures it tracks the target better than the FIR "
         "path under the same 6 dB budget (mean 3.52 vs 3.99 dB). It runs through "
         "the same convolution engine for now, so the arithmetic saving (390 vs "
         "16384 MAC/sample) is not yet realised - that needs a runtime that can sum "
         "sections in parallel."),
    ):
        on = U.realization == key
        if (_primary if on else _secondary)(imgui, C, label + "##real",
                                            imgui.ImVec2(-1, 0)):
            U.realization = key
            _save_settings()
        if on:
            imgui.text_disabled(blurb)
    if U.realization == "parallel":
        imgui.text_colored(C("warning"), "no excess-phase correction in this mode")
    if U.realization == "parallel-phase":
        imgui.text_disabled("PHASE-CORRECTION STRENGTH")
        imgui.set_next_item_width(-1)
        ch_, U.par_phase = imgui.slider_float("##parph", U.par_phase, 0.0, 0.6, "%.2f")
        if imgui.is_item_deactivated_after_edit():
            _save_settings()
        imgui.text_disabled("more phase correction costs magnitude accuracy, and the "
                            "trade is monotonic only to about 0.6 - past that the "
                            "basis cannot realise the requested phase inside the "
                            "budget and the fit degrades instead, which is why the "
                            "slider stops there")
    imgui.pop_text_wrap_pos()
    imgui.spacing()
    _, U.excess_fhi = _knob(imgui, C, "##reach", U.excess_fhi, 300.0, 4000.0)
    imgui.same_line()
    imgui.begin_group()
    imgui.text_disabled("EXCESS-PHASE REACH")
    imgui.text(f"{U.excess_fhi:.0f} Hz")
    imgui.end_group()
    imgui.text_disabled("PHASE WINDOW (sets latency)")
    _RULES = ["cycles - fullest bass phase (85 ms)",
              "auditory - lower latency (22 ms)"]
    _ri = 1 if U.excess_fdw == "erb" else 0
    imgui.set_next_item_width(-1)
    _ch, _ri = imgui.combo("##fdwrule", _ri, _RULES)
    if _ch:
        U.excess_fdw = ("cycles", "erb")[_ri]
    imgui.text_disabled("85 ms of lip-sync error is visible on a TV; 22 ms is not. "
                        "The short window measured BETTER phase correction below "
                        "80 Hz and slightly worse from 80 Hz up - see "
                        "docs/from-drc.md")
    imgui.spacing()
def _correct_strength(imgui, C) -> None:
    """How hard to correct, and where. Folded because the defaults are deliberate."""
    imgui.text_disabled("STRENGTH")
    imgui.set_next_item_width(-1)
    _, U.strength = imgui.slider_float("##strength", U.strength, 0.0, 1.0)
    imgui.text_disabled("how hard to lift dips toward target - higher fills more bass "
                        "but spends headroom and driver excursion. Max Boost, the ceiling "
                        "this works under, is above the Design button.")
    imgui.text_disabled("CURTAIN (correct below)")
    imgui.set_next_item_width(-1)
    _, U.curtain = imgui.slider_float("##curtain", U.curtain, 200.0, 20000.0,
                                      "%.0f Hz")
    imgui.text_disabled("MAIN-SEAT PRIORITY")
    imgui.set_next_item_width(-1)
    _, U.main_seat_boost = imgui.slider_float("##mainseat", U.main_seat_boost, 1.0, 4.0,
                                              "%.1fx")
    if U.main_seat_boost > 1.0:
        imgui.text_disabled("weights the first-captured seat higher - best at your chair, "
                            "still robust elsewhere")
    imgui.spacing()
def _correct_room_and_bass(imgui, C) -> None:
    """Decay and multi-source bass - the two stages that are not magnitude EQ."""
    imgui.spacing()
    _, U.modal_enabled = imgui.checkbox("Modal decay control (shorten bass ringing)",
                                        U.modal_enabled)
    imgui.text_disabled("estimates the room's ringing modes and shortens their decay at every "
                        "seat - tightens boomy/one-note bass (beyond magnitude EQ). Redesign "
                        "to apply.")
    if U.modal_enabled and U.modal_note:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("accent"), U.modal_note)
        imgui.pop_text_wrap_pos()
    imgui.spacing()
    _, U.lfmode_enabled = imgui.checkbox("Low-frequency mode control (mono bass below "
                                       "crossover)", U.lfmode_enabled)
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled("identifies how each speaker couples to each room mode and drives "
                        "them so the worst modes are not excited anywhere in the room. "
                        "TRADE-OFF: the bass is folded to MONO below the crossover. Only "
                        "applies if it measurably helps.")
    imgui.text_disabled("NEEDS >=3 MEASURED POSITIONS, and every speaker that reaches below "
                        "the crossover counts as a source - a subwoofer included. Two sources "
                        "give one degree of freedom and usually null nothing in a symmetric "
                        "room; a third is what makes most nulls cheap, so a 2.1 measured at "
                        "three seats can do what a stereo pair cannot.")
    if U.lfmode_note:
        imgui.text_colored(C("accent"), U.lfmode_note)
    if U.lfmode_enabled:
        imgui.set_next_item_width(-1)
        _, U.lfmode_xo = imgui.slider_float("crossover Hz##lfmxo", U.lfmode_xo, 60.0, 200.0,
                                          "%.0f Hz")
        # which low-frequency algorithm designs the bass. Selectable so the two can
        # be A/B'd by ear on the same measurement; the default stays the tested one.
        imgui.text_disabled("LF ALGORITHM")
        from .algorithms import variants as _lf_variants
        algos = [(v.variant, v.variant + (" (experimental)" if v.experimental else ""))
                 for v in _lf_variants("lf_multisource")]
        if U.lf_algo not in [k for k, _ in algos] and algos:
            U.lf_algo = algos[0][0]
        # stacked full-width rows: two 196 px buttons side by side overflowed the
        # column, which is what made it scroll sideways
        for key, label in algos:
            on = U.lf_algo == key
            if (_primary if on else _secondary)(imgui, C, label + "##lfa",
                                                imgui.ImVec2(-1, 0)):
                U.lf_algo = key
        if U.lf_algo == "mode-null":
            imgui.text_disabled("EXPERIMENTAL. Identifies each room mode's coupling to the "
                                "two speakers and drives them so the mode is not excited "
                                "anywhere in the room, rather than fitting the measured "
                                "seats. Preserves the seat's level and tonal balance, so any "
                                "difference you hear is the modal behaviour itself. Expect "
                                "few nullable modes with two speakers in a symmetric room - "
                                "a subwoofer as a third source is what unlocks the rest.")
        else:
            imgui.text_disabled("least-squares fit across the measured seats (the tested "
                                "default)")
        if U.lfmode_note:
            imgui.text_colored(C("accent"), U.lfmode_note)
        r = U.modenull_report
        if U.lf_algo == "mode-null" and r and r.get("modes"):
            imgui.text_disabled(f"{r['n_nullable']} of {r['n_total']} modes nullable:")
            for row in r["modes"][:6]:
                col = "success" if row["nullable"] else "muted"
                imgui.text_colored(C(col),
                                   f"  {row['f_hz']:.0f} Hz  coupling {'/'.join(row['coupling'])}"
                                   f"  spread {row['dispersion']:.2f}"
                                   f"  {'null' if row['nullable'] else 'damp only'}")
    imgui.pop_text_wrap_pos()
    imgui.spacing()
def _correct_advanced(imgui, C) -> None:
    """Per-stage algorithm choice and L/R matching."""
    _algorithm_picker(imgui, C)
    imgui.spacing()
    _, U.pair_match = imgui.checkbox("Match L/R to each other (auditory)", U.pair_match)
    imgui.text_disabled("corrects the left/right difference harder than either channel's "
                        "absolute flatness - the ear hears an interaural mismatch from about "
                        "0.5 dB, but shares a deviation as tonal balance. Sharpens the centre "
                        "image. Redesign to apply.")
def _correct_save(imgui, C) -> None:
    """Name and keep the current design. Sits directly under Design correction, because
    designing and keeping are one thought — they used to be 190 lines apart."""
    stale = _design_is_stale()
    if stale:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("warning"),
                           "settings have changed since this correction was "
                           "designed - press Design correction first, or you will "
                           "save the previous filters under a new name")
        imgui.pop_text_wrap_pos()
    imgui.text_disabled("SAVE AS")
    imgui.set_next_item_width(-1)
    _, U.profile_name = imgui.input_text("##pname", U.profile_name)
    if stale:
        imgui.text_disabled("Save is disabled until you re-design - saving now would store "
                            "the previous filters under a new name, which is how four "
                            "identical profiles happened.")
    elif _primary(imgui, C, "Save profile", imgui.ImVec2(-1, 0)):
        _bg(_save_profile_worker)
def _tab_correct(imgui, implot, C) -> None:
    from . import targets
    # Wider than the other columns on purpose: this panel carries the most
    # controls, and at 300 px content was clipped and the child scrolled
    # sideways. The graphs on the right do not need the width.
    if imgui.begin_child("c_left", imgui.ImVec2(420, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar):
        imgui.push_text_wrap_pos(0.0)            # wrap hint text at the panel edge
        _section(imgui, C, "Correction")
        _correct_source_and_target(imgui, implot, C, targets)
        imgui.text_disabled("MAX BOOST")
        imgui.set_next_item_width(-1)
        _, U.max_boost = imgui.slider_float("##maxboost", U.max_boost, 3.0, 12.0, "%.0f dB")
        if _driver_ceiling(np.array([40.0])) is not None:
            imgui.text_colored(C("muted"),
                               "(driver data present - excursion limit is in charge)")
        imgui.spacing()
        # Design and Save, adjacent and in that order. They are one thought - make the
        # filters, keep the filters - and they used to sit 190 lines apart.
        if _primary(imgui, C, "Design correction", imgui.ImVec2(-1, 44)):
            _bg(_design_worker)
        if sorted(U.ba):
            _correct_save(imgui, C)
        imgui.spacing()
        _verify_panel(imgui, C)
        imgui.spacing()
        # Everything below is optional. Closed by default: correcting a room should not
        # require an opinion about excess-phase reach.
        if _fold(imgui, C, "Filter type & latency",
                 "convolution vs pole bank, and what the phase correction costs",
                 default_open=True):
            _correct_filter_type(imgui, C)
        if _fold(imgui, C, "Correction strength",
                 "how hard, how high, and which seat wins", default_open=True):
            _correct_strength(imgui, C)
        if _fold(imgui, C, "Room decay & bass",
                 "modal ringing and multi-source low frequencies"):
            _correct_room_and_bass(imgui, C)
        if _fold(imgui, C, "Speaker limits",
                 "driver data, so the boost ceiling comes from physics"):
            _driver_panel(imgui, C)
        if _fold(imgui, C, "Algorithms (advanced)",
                 "swap one design stage at a time to A/B it"):
            _correct_advanced(imgui, C)
        imgui.pop_text_wrap_pos()
    imgui.end_child()
    imgui.same_line()
    if imgui.begin_child("c_right", imgui.ImVec2(0, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar):
        _correction_graphs(imgui, implot, C)
    imgui.end_child()
def _algorithm_picker(imgui, C) -> None:
    """Choose which algorithm implements each design stage.

    Only stages with more than one registered implementation are shown, so this panel
    is empty on a default install and grows as variants (or plugins) appear. The pinned
    shipping recipe is always offered as "default" and is what you get unless you pick
    something else — a selection here never persists into the shipping default, it only
    applies to the next design.
    """
    from . import algorithms as A
    from . import plugins
    kinds = [(k, A.variants(k))
             for k in ("inversion", "source_domain", "pair_match", "refine")]
    kinds = [(k, v) for k, v in kinds if len(v) > 1]
    if not kinds:
        return
    _section(imgui, C, "Algorithms")
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled("swap one stage at a time and re-design to A/B it. 'default' is the "
                        "pinned shipping recipe.")
    stable = {sp.kind: sp.variant for sp in A.RECIPE_STABLE.stages}
    for kind, vs in kinds:
        imgui.text_disabled(kind.replace("_", " ").upper())
        # Stacked full-width rows: this panel lives in a narrow column, and fixed
        # button widths overflowed it as soon as a stage had two alternatives.
        cur = U.algo_sel.get(kind, "")
        alts = [v for v in vs if v.variant != stable.get(kind)]
        if (_primary if not cur else _secondary)(imgui, C, "default##a" + kind,
                                                 imgui.ImVec2(-1, 0)):
            U.algo_sel.pop(kind, None)
        for v in alts:
            label = v.variant + ("  *experimental" if v.experimental else "")
            if (_primary if cur == v.variant else _secondary)(
                    imgui, C, label + "##a" + kind, imgui.ImVec2(-1, 0)):
                U.algo_sel[kind] = v.variant
        pick = next((v for v in vs if v.variant == (cur or stable.get(kind))), None)
        if pick is not None:
            imgui.text_disabled(pick.doc.strip().replace("\n", " "))
            if pick.basis:
                imgui.text_disabled("basis: " + pick.basis)
    if any(U.algo_sel.values()):
        imgui.text_colored(C("warning"), "non-default algorithms selected - for comparison "
                                         "only, and recorded with any profile you save")
    st = plugins.status()
    if st:
        imgui.text_disabled(st)
    imgui.pop_text_wrap_pos()
def _driver_panel(imgui, C):
    """Optional loudspeaker data. Blank = safe default."""
    _section(imgui, C, "Loudspeaker (optional)")
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled(
        "Leave blank and boost is limited by auditory resolution - the safe choice when "
        "the driver is unknown. Pick your bass driver, or enter cone area and Xmax, and "
        "the limit becomes real excursion instead: more boost where the cone has travel, "
        "less where it doesn't.")
    imgui.pop_text_wrap_pos()
    from . import drivers as _drv
    labels = _drv.names()
    if labels:
        imgui.text_disabled("PICK A DRIVER")
        imgui.set_next_item_width(-1)
        cur = next((i for i, L in enumerate(labels)
                    if L.replace("  (unverified)", "") == U.driver.get("name")), -1)
        changed, sel = imgui.combo("##drvpick", cur, labels)
        if changed and 0 <= sel < len(labels):
            rec = _drv.by_name(labels[sel])
            if rec:
                U.driver = {**U.driver, **_drv.to_fields(rec)}
                U.status = f"driver: {rec.get('name')}"
        rec = _drv.by_name(U.driver.get("name", "")) if U.driver.get("name") else None
        if rec:
            if not rec.get("verified"):
                imgui.text_colored(C("warning"),
                                   "unverified entry - check against the datasheet")
            if rec.get("notes"):
                imgui.push_text_wrap_pos(0.0)
                imgui.text_disabled(str(rec["notes"]))
                imgui.pop_text_wrap_pos()
    for key, label, hint in (("sd_cm2", "Cone area Sd", "cm2"),
                             ("xmax_mm", "Xmax (one-way)", "mm"),
                             ("baffle_cm", "Baffle width", "cm, blank = sealed box"),
                             ("n_drivers", "Drivers per side", ""),
                             ("ref_spl", "Design level", "dB SPL at 1 m")):
        imgui.text_disabled(label + ("  (" + hint + ")" if hint else ""))
        imgui.set_next_item_width(-1)
        _, U.driver[key] = imgui.input_text("##drv_" + key, U.driver[key])
    from .excursion import from_user_fields
    drv = from_user_fields(U.driver)
    if drv is None:
        imgui.text_colored(C("muted"), "using auditory (ERB) boost limit")
        return
    try:
        import numpy as _np
        from .excursion import max_spl
        bc = float(U.driver.get("baffle_cm") or 0.0)
        n = max(1, int(float(U.driver.get("n_drivers") or 1)))
        f = _np.array([30.0, 40.0, 63.0])
        ms = max_spl(f, drv, baffle_m=(bc / 100.0) if bc > 0 else None, n_drivers=n)
        imgui.text_colored(C("accent"), "excursion limit active")
        imgui.text_disabled("max SPL at Xmax, 1 m:  " + "   ".join(
            f"{fi:.0f} Hz {v:.0f} dB" for fi, v in zip(f, ms)))
        ceil = _driver_ceiling(f)
        if ceil is not None:
            imgui.text_disabled("boost allowed:  " + "   ".join(
                f"{fi:.0f} Hz {v:+.1f} dB" for fi, v in zip(f, ceil)))
    except Exception as exc:                      # never let a bad field break the tab
        imgui.text_colored(C("warning"), f"check the numbers: {exc}")
