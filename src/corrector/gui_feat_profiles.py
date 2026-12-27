"""The Profiles tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations

import numpy as np
import math

from .gui_imgui import (  # shared helpers, resolved at render time (no cycle)
    PAL, U, _AUTOSAVE, _AUTOSAVE_PROFILE, _SEAT_COLS, _SIG_CACHE, _bg,
    _delete_profile_worker, _filter_signature, _group_label, _load_profile_worker,
    _profile_compare_worker,
    display_band,
    _populate_graphs, _primary, _profile_sig, _profile_stale, _profile_twins, _push_worker,
    _rebuild_worker, _refresh_store, _save_settings, _secondary, _section, _styled_plot,
    _switch, _u32, math, np, re, run, time)
from .gui_data import _cached_profile_meta


def _ellipsize(imgui, text: str, width: float) -> str:
    """`text`, shortened with an ellipsis until it fits `width` pixels.

    The profile list draws its rows with the draw list rather than with widgets, and
    `add_text` neither wraps nor clips -- long labels simply ran past the edge of the card
    and off the panel. Reported as a notice that "cuts out".
    """
    if width <= 0 or not text:
        return text
    if imgui.calc_text_size(text).x <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if imgui.calc_text_size(text[:mid] + "...").x <= width:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + "...") if lo else ""


def _correction_graphs(imgui, implot, C) -> None:
    """The Correct view's graph column: before/after plus the secondary analyses.

    Shared with Profiles, which used to show only the headline before/after curve, so
    a saved profile could not be examined the way a fresh design could -- even though
    everything needed is reconstructible from its filters and its measurement. Reads
    U.ba / U.gd / U.ph / U.csd / U.etc, which `_populate_graphs` fills for either a
    fresh design or a loaded profile.
    """
    chans = sorted(U.ba)
    if chans:
        # Which channel's GRAPHS you are looking at, so it belongs with the graphs.
        # It used to sit among the design controls, where it read as something that
        # affected the correction.
        imgui.text_disabled("CHANNEL")
        for j, ch in enumerate(chans):
            lbl = _group_label([ch])
            if j == U.chan_sel:
                _primary(imgui, C, lbl + "##c", imgui.ImVec2(60, 0))
            elif _secondary(imgui, C, lbl + "##c", imgui.ImVec2(60, 0)):
                U.chan_sel = j
            imgui.same_line()
        imgui.new_line()
        imgui.spacing()
        U.chan_sel = min(U.chan_sel, len(chans) - 1)
        ch = chans[U.chan_sel]
        f, meas, pred, tgt = U.ba[ch]
        _section(imgui, C, f"Before / after - channel {_group_label([ch])}")
        ba_series = [
            ("measured", (f, meas), "meas", 2.0),
            ("predicted", (f, pred), "corr", 2.0),
            ("target", (f, tgt), "target", 1.5),
        ]
        if ch in U.verified:
            ba_series.append(("verified (measured)", U.verified[ch], "success", 1.8))
        # Fit the y-axis to what's actually shown (20 Hz-20 kHz): an open-baffle
        # dipole rolloff dives far below a fixed -24 dB floor and gets crammed
        # against the bottom. 3 dB padding, snapped to 3 dB, >=24 dB span.
        # Over the band this CHANNEL works in, not a fixed 20 Hz - 20 kHz. A subwoofer's stopband
        # is 60 dB of crossover rolloff: fitting the axis to it pinned the low end at the -48 dB
        # clamp and squashed the response that is actually being judged into a strip at the top.
        band = display_band(f, meas)
        vals = []
        for _, (xs, ys), *_ in ba_series:
            xs, ys = np.asarray(xs, float), np.asarray(ys, float)
            m = (xs >= band[0]) & (xs <= band[1]) & np.isfinite(ys)
            if m.any():
                vals.append(ys[m])
        allv = np.concatenate(vals) if vals else np.array([-24.0, 15.0])
        # The clamp is a guard against a pathological curve, not a floor for a real one, so it is
        # relative to what is on screen rather than an absolute -48 dB that only suits a main.
        lo = max(float(allv.max()) - 60.0, math.floor(float(allv.min()) / 3) * 3 - 3)
        hi = math.ceil(float(allv.max()) / 3) * 3 + 3
        if hi - lo < 24:
            hi = lo + 24
        # A secondary analysis graph shares the column - show one at a time
        # (behind a selector) so both it and the before/after stay tall.
        secondaries = []
        if ch in U.gd:
            secondaries.append("Group delay")
        if ch in U.ph:
            secondaries.append("Excess phase")
        if ch in U.csd:
            secondaries.append("Waterfall")
        elif ch in U.etc:
            secondaries.append("Energy-time")
        if ch in U.seats:
            secondaries += ["Seats: level", "Seats: phase"]
        avail_y = imgui.get_content_region_avail().y
        ba_h = -1.0 if not secondaries else max(240.0, avail_y * 0.55)
        _styled_plot(implot, imgui, C, "##ba", imgui.ImVec2(-1, ba_h), ba_series,
                     ylim=(lo, hi), xlim=band)

        if secondaries:
            if U.corr_view not in secondaries:
                U.corr_view = secondaries[0]
            for name in secondaries:
                if (_primary if U.corr_view == name else _secondary)(
                        imgui, C, name + "##cv", imgui.ImVec2(0, 0)):
                    U.corr_view = name
                imgui.same_line()
            imgui.new_line()
            if U.corr_view == "Seats: level":
                sd = U.seats[ch]
                series = [(f"seat {i + 1}", (sd["f"], y),
                           _SEAT_COLS[i % len(_SEAT_COLS)], 1.6)
                          for i, y in enumerate(sd["mags"])]
                _styled_plot(implot, imgui, C, "##seatlvl", imgui.ImVec2(-1, -1), series,
                             ylim=(-18.0, 12.0))
                imgui.text_disabled(
                    "Corrected response AT EACH measured seat, each normalised to its own "
                    "midrange - the spread between these curves is what no single filter "
                    "can remove, and is exactly what the design's variance weighting "
                    "declines to chase.")
            elif U.corr_view == "Seats: phase":
                sd = U.seats[ch]
                series = [(f"seat {i + 1}", (sd["pf"], y),
                           _SEAT_COLS[i % len(_SEAT_COLS)], 1.4)
                          for i, y in enumerate(sd["phs"])]
                series.append(("coherent (all seats)", (sd["cf"], sd["cd"]), "text", 2.4))
                _styled_plot(implot, imgui, C, "##seatph", imgui.ImVec2(-1, -1), series,
                             ylabel="deg", ylim=(0.0, 185.0),
                             xlim=(float(sd["pf"][0]), float(sd["pf"][-1])))
                imgui.text_disabled(
                    "Excess phase remaining at each seat after correction - same estimator "
                    "as the coherent plot, run per seat. The gap between a seat's curve and "
                    "the coherent one is phase specific to that chair, which the correction "
                    "leaves alone on purpose: fixing it for one seat breaks the others.")
            elif U.corr_view == "Excess phase":
                pf, pb, pa, pc = U.ph[ch]
                # Coherence is 0..1; scaled onto the degree axis so one plot carries
                # both. It is the honest answer to "why does correction stop up
                # there" — the seats stop agreeing, so there is nothing common to fix.
                _styled_plot(implot, imgui, C, "##ph", imgui.ImVec2(-1, -1), [
                    ("before", (pf, pb), "meas", 1.6),
                    ("after", (pf, pa), "corr", 2.0),
                    ("agreement between seats (x180)", (pf, pc * 180.0), "target", 1.2)],
                    ylabel="deg", ylim=(0.0, 185.0),
                    # Outside a channel's own band this is the crossover's phase, not the room's.
                    xlim=(max(float(pf[0]), band[0]), min(float(pf[-1]), band[1])))
                imgui.text_disabled(
                    "Excess phase the seats AGREE on, before and after - the part the "
                    "correction can fix without helping one chair at another's expense. "
                    "Group delay at one seat barely moves even when this does, because "
                    "it is dominated by modal delay that is deliberately left alone.")
            elif U.corr_view == "Group delay":
                fg, gm, gc = U.gd[ch]
                glo = float(min(gm.min(), gc.min()) - 1)
                ghi = float(max(gm.max(), gc.max()) + 1)
                _styled_plot(implot, imgui, C, "##gd", imgui.ImVec2(-1, -1), [
                    ("measured", (fg, gm), "meas", 1.6),
                    ("corrected", (fg, gc), "corr", 2.0)],
                    ylabel="ms", ylim=(glo, ghi),
                    # Group delay in a stopband is the filter ringing, and on a subwoofer that was
                    # most of the 20-1000 Hz this used to draw.
                    xlim=(band[0], min(1000.0, band[1])))
            elif U.corr_view == "Waterfall":
                for lbl in ("measured", "corrected"):
                    if (_primary if U.csd_show == lbl else _secondary)(
                            imgui, C, lbl + "##csd", imgui.ImVec2(96, 0)):
                        U.csd_show = lbl
                    imgui.same_line()
                imgui.new_line()
                fc, meas_sl, corr_sl, tms = U.csd[ch]
                slices = corr_sl if U.csd_show == "corrected" else meas_sl
                cs_hi = min(1000.0, band[1])
                mm = (fc >= band[0]) & (fc <= cs_hi)
                implot.push_style_color(implot.Col_.frame_bg, C("panel"))
                implot.push_style_color(implot.Col_.plot_bg, C("plot"))
                if implot.begin_plot("##csd", imgui.ImVec2(-1, -1)):
                    implot.setup_axes("Hz", "dB")
                    implot.setup_axis_scale(implot.ImAxis_.x1, implot.Scale_.log10)
                    implot.setup_axis_limits(implot.ImAxis_.x1, band[0], cs_hi)
                    implot.setup_axis_limits(implot.ImAxis_.y1, -60, 3)
                    n = max(1, len(slices) - 1)
                    for k, db in enumerate(slices):
                        fr = k / n
                        col = imgui.ImVec4(*[a * (1 - fr) + b * fr for a, b in
                                            zip(PAL["accent"], PAL["muted"])], 1.0 - 0.5 * fr)
                        spec = implot.Spec()
                        spec.line_color = col
                        spec.line_weight = 1.3
                        implot.plot_line(f"{tms[k]:.0f} ms", fc[mm],
                                         (db[mm] - k * 2.0).astype(np.float32), spec)
                    implot.end_plot()
                implot.pop_style_color(2)
            elif U.corr_view == "Energy-time":
                t, db = U.etc[ch]
                _styled_plot(implot, imgui, C, "##etc", imgui.ImVec2(-1, -1),
                             [("etc", (t, db), "accent", 1.6)],
                             ylabel="dB", ylim=(-60, 3), xlim=(0, 40),
                             logx=False, xlabel="ms")
    else:
        imgui.text_disabled("Design a correction to see before / after.")
def _profile_fir_curve(name: str):
    """Magnitude response of a stored profile's FIRs (channel-averaged, ERB-smoothed),
    for profiles saved without a before/after result. Cached by name so paging through
    the library doesn't re-read wavs every frame."""
    if name in U.prof_curve_cache:
        return U.prof_curve_cache[name]
    try:
        from . import store
        from .analyze import smooth_erb
        corrs, _meta = store.load_profile(name)
        grid = np.geomspace(20.0, 20000.0, 400)
        mags = []
        for c in corrs.values():
            nfft = 1 << 16
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
            f = np.fft.rfftfreq(nfft, 1.0 / c.fs)
            y = np.interp(grid, f, H)
            mags.append(y - np.median(y[(grid >= 200) & (grid <= 2000)]))
        out = None
        if mags:
            out = (grid.astype(np.float32),
                   smooth_erb(grid, np.mean(mags, axis=0), "db").astype(np.float32))
    except Exception:
        out = None
    U.prof_curve_cache[name] = out
    return out
def _profile_creator_pane(imgui, implot, C) -> None:
    """Clean 3-step profile creator embedded directly inside the Profiles tab.

    Replaces the separate Correct tab: pick a saved measurement, pick a target curve,
    adjust strength/max boost, click Design & Save (and optionally Send to Pi).
    Experimental algorithm-stage pickers and Thiele-Small driver forms stay out of the way.
    """
    from . import targets
    from .gui_workers import _design_worker, _load_measurement, _save_profile_worker

    _section(imgui, C, "Create new profile")
    imgui.push_text_wrap_pos(0.0)
    # 1. Measurement
    meas_list = list(U.store_meas or [])
    imgui.text_disabled("1. MEASUREMENT")
    if meas_list:
        cur_m = meas_list.index(U.meas_name) if U.meas_name in meas_list else 0
        imgui.set_next_item_width(320)
        chg, sel_m = imgui.combo("##cr_meas", cur_m, meas_list)
        if chg and 0 <= sel_m < len(meas_list):
            _bg(_load_measurement, meas_list[sel_m])
        imgui.same_line()
        if _secondary(imgui, C, "Load##crmload", imgui.ImVec2(72, 0)):
            _bg(_load_measurement, meas_list[cur_m])
        if U.positions:
            imgui.text_colored(C("success"),
                               f"loaded: {len(U.positions)} position(s), {len(U.groups)} channel(s) @ {U.fs // 1000} kHz")
    else:
        imgui.text_colored(C("warning"), "No measurements saved yet - capture one in the Measure tab first.")
    imgui.spacing()

    # 2. Target curve chips
    imgui.text_disabled("2. TARGET CURVE")
    tnames = targets.names()
    for ti, tn in enumerate(tnames):
        if ti > 0 and ti % 4 != 0:
            imgui.same_line()
        if (_primary if U.target_sel == ti else _secondary)(imgui, C, f"{tn}##crtgt{ti}", imgui.ImVec2(128, 26)):
            U.target_sel = ti
            _save_settings()
    imgui.spacing()

    # 3. Strength & Max boost
    imgui.text_disabled("3. CORRECTION STRENGTH & CEILING")
    imgui.set_next_item_width(220)
    schg, s_pct = imgui.slider_int("Strength##crstr", int(round(float(U.strength) * 100.0)), 25, 100, "%d%%")
    if schg:
        U.strength = s_pct / 100.0
    imgui.same_line()
    imgui.set_next_item_width(220)
    bchg, U.max_boost = imgui.slider_float("Max boost##crbst", float(U.max_boost), 3.0, 9.0, "+%.1f dB")
    if bchg:
        _save_settings()
    imgui.spacing()

    # Profile name + primary actions
    imgui.text_disabled("PROFILE NAME")
    imgui.set_next_item_width(260)
    _, U.profile_name = imgui.input_text("##crname", U.profile_name)
    imgui.same_line()
    if _primary(imgui, C, "Design correction##crdes", imgui.ImVec2(150, 28)):
        _bg(_design_worker)
    imgui.same_line()
    has_fresh = bool(getattr(_design_worker, "corrections", None))
    if (_primary if has_fresh else _secondary)(imgui, C, "Save profile##crsav", imgui.ImVec2(120, 28)):
        _bg(_save_profile_worker)
        U.prof_creating = False
    if U.remote_host and U.active_profile:
        imgui.same_line()
        if _secondary(imgui, C, "Send & Play on Pi##crpush", imgui.ImVec2(150, 28)):
            U.push_msg = ""
            _bg(_push_worker, U.active_profile)
    if U.modal_note:
        imgui.text_colored(C("accent"), U.modal_note)
    imgui.spacing()

    # Single collapsed Advanced drawer (closed by default)
    if imgui.collapsing_header("Advanced options (defaults are optimal for 99% of rooms)"):
        reals = [("parallel", "Fixed-Pole Parallel (0 ms - Recommended)"),
                 ("fir", "Mixed-Phase FIR (22 ms)")]
        cur_r = 0 if U.realization.startswith("parallel") else 1
        imgui.set_next_item_width(300)
        rchg, rsel = imgui.combo("Filter type##crreal", cur_r, [lbl for _, lbl in reals])
        if rchg:
            U.realization = reals[rsel][0]
            _save_settings()
        _, U.modal_enabled = _switch(imgui, C, "Modal decay damping (CAP, 20-220 Hz)##crmod", U.modal_enabled)
        _, U.lfmode_enabled = _switch(imgui, C, "Multi-source LF mode control (needs >=3 seats)##crlf", U.lfmode_enabled)
        pchg, U.pair_match = _switch(imgui, C, "L/R, L-C-R timbre & ITD phase alignment##crpm", U.pair_match)
        if pchg:
            _save_settings()
    imgui.pop_text_wrap_pos()

    # Live Before / After preview if a fresh design exists
    if U.ba:
        imgui.spacing()
        _correction_graphs(imgui, implot, C)


def _profile_status(name: str, meta: dict) -> tuple[str, str, str]:
    """Single source of truth for a profile's status in BOTH the list and detail pane.

    Returns (short_badge, detail_sentence, palette_color). Computing this in one place
    makes it structurally impossible for the left profile list and right detail panel to
    disagree about whether a profile is stale or synced.
    """
    st = _profile_stale(meta)
    sync = (U.profile_cmp or {}).get(name, "")
    if st:
        which = ", ".join(m for m in st[:4] if m != "unknown")
        extra = f" ({which})" if which else ""
        return ("older algo",
                f"built by older design code{extra} - regenerate to update",
                "warning")
    if sync == "differ":
        return ("not synced",
                "up to date locally, differs from Pi - click Send to Pi",
                "warning")
    if sync == "a":
        return ("local only",
                "up to date locally, not on Pi yet - click Send to Pi",
                "muted")
    if sync == "same":
        return ("synced",
                "up to date and identical on Pi",
                "success")
    return ("up to date",
            "up to date with the current design code",
            "success")


def _tab_profiles(imgui, implot, C) -> None:
    """Unified Profiles studio: create new corrections and manage/send saved profiles."""
    from . import store
    _refresh_store()
    names = U.store_profiles
    if not names:
        U.prof_creating = True
    if names and U.prof_sel >= len(names):
        U.prof_sel = 0
    if imgui.begin_child("pr_left", imgui.ImVec2(320, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar):
        if _primary(imgui, C, "+ New Profile##pnew", imgui.ImVec2(-1, 32)):
            U.prof_creating = True
            if not U.profile_name:
                U.profile_name = U.meas_name or "new-profile"
        imgui.spacing()
        _section(imgui, C, f"Saved profiles ({len(names)})")
        if (U.remote_host or "").strip() and not U.profile_cmp and not U.busy:
            _bg(_profile_compare_worker)     # once, so each row can say where it lives
        for i, nm in enumerate(names):
            meta = _cached_profile_meta(nm)
            active = nm == U.active_profile
            sel = (not U.prof_creating) and (i == U.prof_sel)
            avail = imgui.get_content_region_avail().x
            p0 = imgui.get_cursor_screen_pos()
            if imgui.invisible_button(f"##prof{i}", imgui.ImVec2(avail, 46)):
                U.prof_sel = i
                U.prof_creating = False
            hovered = imgui.is_item_hovered()
            dl = imgui.get_window_draw_list()
            p1 = imgui.ImVec2(p0.x + avail, p0.y + 46)
            dl.add_rect_filled(p0, p1, _u32(imgui, C, "accent", 0.14) if sel
                               else _u32(imgui, C, "panel" if hovered else "panel2"), 6.0)
            if sel:
                dl.add_rect(p0, p1, _u32(imgui, C, "accent"), 6.0, 1.4)
            if active:                                   # currently engaged
                dl.add_circle_filled(imgui.ImVec2(p0.x + 12, p0.y + 23), 4,
                                     _u32(imgui, C, "success"), 12)
            dl.add_text(imgui.ImVec2(p0.x + 24, p0.y + 7), _u32(imgui, C, "text"), nm)
            badge, _detail, col = _profile_status(nm, meta)
            sub = " - ".join(x for x in (meta.get("target", ""), badge) if x)
            dl.add_text(imgui.ImVec2(p0.x + 24, p0.y + 25),
                        _u32(imgui, C, col),
                        _ellipsize(imgui, sub, avail - 34))
        imgui.spacing()
        imgui.text_disabled("green dot = currently engaged")
    imgui.end_child()
    imgui.same_line()
    if imgui.begin_child("pr_right", imgui.ImVec2(0, 0)):
        if U.prof_creating or not names:
            _profile_creator_pane(imgui, implot, C)
            imgui.end_child()
            return
        nm = names[U.prof_sel]
        meta = _cached_profile_meta(nm)
        _section(imgui, C, nm)
        imgui.push_text_wrap_pos(0.0)
        # Clean 2-line summary + unified status line (exact same _profile_status as left rail)
        _badge, _detail, _col = _profile_status(nm, meta)
        real_lbl = "Fixed-Pole 0 ms" if str(meta.get("realization", "")).startswith("parallel") else "FIR"
        src_lbl = ("live capture" if meta.get("source_live") else meta.get("source")) or "unknown capture"
        r = meta.get("result")
        res_s = (f" | {r['dev_before']:.1f} -> {r['dev_after']:.1f} dB"
                 if r and r.get("dev_before") else "")
        imgui.text_disabled(
            f"{meta.get('target') or 'Unknown target'} | {real_lbl} | from {src_lbl} | "
            f"{meta.get('date') or ''}{res_s}")
        imgui.text_colored(C(_col), f"> {_detail}")
        if imgui.collapsing_header("Technical details##pdet"):
            rows = [
                ("Channels", ", ".join(_group_label([int(c)]) for c in
                                       sorted(meta.get("channels", {}), key=int)) or "-"),
                ("Filter length", f"{max((v.get('taps', 0) for v in meta.get('channels', {}).values()), default=0)} taps"),
                ("Dynamic loudness", "on" if meta.get("loudness") else "off"),
                ("LF mode control", f"on, crossover {meta['lf_modes']['crossover_hz']:.0f} Hz"
                                     if meta.get("lf_modes") else "off"),
                ("Algorithms", meta.get("recipe") or "(pre-registry profile)"),
                ("On disk", f"{store.profile_size_bytes(nm) // 1024} kB"),
            ]
            for k, v in rows:
                imgui.text_disabled(f"{k}:")
                imgui.same_line(140.0)
                imgui.text_colored(C("text"), str(v))
        imgui.pop_text_wrap_pos()
        imgui.spacing()
        # --- actions --------------------------------------------------------
        if nm == U.active_profile:
            imgui.text_colored(C("success"), "this profile is currently engaged")
        elif _primary(imgui, C, f"Load '{nm}'", imgui.ImVec2(200, 30)):
            _bg(_load_profile_worker, nm)
        imgui.same_line()
        if U.prof_confirm == nm:
            imgui.text_colored(C("danger"), "delete permanently?")
            imgui.same_line()
            if _secondary(imgui, C, "Yes, delete##pdy", imgui.ImVec2(110, 26)):
                U.prof_curve_cache.pop(nm, None)
                U.prof_confirm = ""
                _bg(_delete_profile_worker, nm)
            imgui.same_line()
            if _secondary(imgui, C, "Cancel##pdn", imgui.ImVec2(80, 26)):
                U.prof_confirm = ""
        elif _secondary(imgui, C, "Delete...", imgui.ImVec2(110, 30)):
            U.prof_confirm = nm
        if U.remote_host:
            # The other half of the split setup: design here, hear it there. This was CLI-only
            # (`corrector push`), which meant the loop needed a terminal even though the GUI
            # already knew the host.
            imgui.same_line()
            if _secondary(imgui, C, f"Send to Pi##snd{nm}", imgui.ImVec2(120, 30)):
                U.push_msg = ""
                _bg(_push_worker, nm)
        if U.push_msg:
            imgui.push_text_wrap_pos(0.0)
            imgui.text_colored(C("danger") if "fail" in U.push_msg else C("success"),
                               U.push_msg)
            imgui.pop_text_wrap_pos()
        imgui.spacing()
        # --- the correction itself ---------------------------------------------
        st = _profile_stale(meta)
        imgui.push_text_wrap_pos(0.0)
        if meta.get("design_inferred"):
            imgui.text_colored(C("warning"),
                               "> its parameters were INFERRED at a regeneration, not "
                               "recorded when it was designed - treat the name as the only "
                               "record of what it was meant to be")
        twins = _profile_twins(_profile_sig(nm), exclude=nm)
        if twins:
            imgui.text_colored(C("warning"),
                               "> IDENTICAL filters to " + ", ".join(twins[:3])
                               + " - these are one correction under several names, so "
                                 "switching between them will sound the same. Re-design "
                                 "each one deliberately via + New Profile and save it.")

        # One control, always present: pick the capture and regenerate. The three-way
        # branch this replaces offered a button only when the profile happened to record a
        # usable source, so the profiles that most needed rebuilding were the ones with no
        # way to do it -- and the app cannot guess which capture made them anyway.
        meas = store.measurements_newest_first()
        meas = [m for m in meas if m != _AUTOSAVE] or meas
        rec = meta.get("source") or ""
        if meas:
            if U.prof_src_for != nm:            # first look at this profile: choose a default
                U.prof_src_for = nm
                U.prof_src_sel = meas.index(rec) if rec in meas else 0   # newest otherwise
            U.prof_src_sel = min(max(U.prof_src_sel, 0), len(meas) - 1)
            imgui.text_disabled("REGENERATE FROM")
            imgui.set_next_item_width(240)
            _, U.prof_src_sel = imgui.combo("##rbsrc", U.prof_src_sel, meas)
            imgui.same_line()
            chosen = meas[U.prof_src_sel]
            faithful = bool(meta.get("design")) and chosen == rec
            if (_primary if st else _secondary)(imgui, C, "Regenerate and save##rb",
                                                imgui.ImVec2(200, 0)) and not U.busy:
                _bg(_rebuild_worker, nm, not faithful, chosen)
            has_par = bool(meta.get("design"))
            if has_par and chosen == rec:
                imgui.text_disabled("uses this profile's own parameters and its own capture, "
                                    "so it reproduces it exactly - which is also what "
                                    "happens automatically when you load it.")
            elif has_par:
                imgui.text_disabled(f"uses this profile's own parameters with '{chosen}' "
                                    f"instead of its recorded '{rec or 'none'}' - the design "
                                    f"is the profile's, only the measurement changes.")
            else:
                imgui.text_colored(C("warning"),
                                   "this profile records NO parameters, so regenerating "
                                   "takes whatever Correct is set to now and writes that in "
                                   "as if it were the profile's own. If several profiles are "
                                   "in this state, regenerating them all gives one "
                                   "correction under several names - set Correct up for this "
                                   "profile first, or better, re-design it there and Save.")
        else:
            imgui.text_disabled("no measurements available to regenerate from")
        imgui.pop_text_wrap_pos()
        imgui.spacing()
        # Both graphs, as in Playback: the room result (what the correction achieved)
        # and the filter response (what it does). They answer different questions and
        # showing only one of them was the inconsistency with the Playback view.
        # The LOADED profile gets the full analysis set - before/after, group delay,
        # excess phase, waterfall - reconstructed from its filters and its measurement on
        # load. Previously a saved profile could only ever show the stored summary curve,
        # so it could not be examined the way a fresh design could, even though everything
        # needed was already on disk.
        if nm == U.active_profile and U.ba:
            _correction_graphs(imgui, implot, C)
            # NO pop_text_wrap_pos here. Both pushes in this function are already balanced
            # by their own pops above, so popping again underflows imgui's stack -- which
            # asserts in the native layer and takes the whole app down instantly. That is
            # what "pressing Load crashes the app" was: this early return, added when
            # Profiles gained the full graph set.
            imgui.end_child()
            return
        if nm != U.active_profile:
            imgui.text_disabled("load this profile to see the full analysis - group delay, "
                                "excess phase and the waterfall are reconstructed from its "
                                "filters and measurement")
        cur = _profile_fir_curve(nm)
        half = -1.0 if not (r and cur) else max(200.0,
                                                imgui.get_content_region_avail().y / 2 - 34)
        if r:
            _section(imgui, C, "Room result - before / after")
            f = np.asarray(r["f"], np.float32)
            imp = (1 - r["dev_after"] / r["dev_before"]) * 100 if r.get("dev_before") else 0
            imgui.text_disabled(f"{r['dev_before']:.1f} -> {r['dev_after']:.1f} dB from target "
                                f"({imp:.0f}% flatter, auditory-domain)")
            _styled_plot(implot, imgui, C, "##prres", imgui.ImVec2(-1, half), [
                ("before", (f, np.asarray(r["measured"], np.float32)), "meas", 1.6),
                ("after", (f, np.asarray(r["corrected"], np.float32)), "corr", 2.4),
                ("target", (f, np.asarray(r["target"], np.float32)), "target", 1.4)],
                no_inputs=True, yalways=True, ylim=_fit_ylim(
                    [r["measured"], r["corrected"], r["target"]]))
        if cur is not None:
            _section(imgui, C, "Correction applied - filter response")
            gf, gy = cur
            imgui.text_disabled("what the filter itself does, channel-averaged"
                                if r else
                                "saved before before/after results were stored, so only the "
                                "filter can be shown")
            _styled_plot(implot, imgui, C, "##prfir", imgui.ImVec2(-1, -1),
                         [("correction", (gf, gy), "corr", 2.2)],
                         no_inputs=True, yalways=True, ylim=_fit_ylim([gy]))
        elif not r:
            imgui.text_disabled("could not read this profile's filters")
    imgui.end_child()
def _fit_ylim(series, pad=2.0, minspan=18.0):
    vals = np.concatenate([np.asarray(s, float) for s in series])
    vals = vals[np.isfinite(vals)]
    if not vals.size:
        return (-30.0, 15.0)
    lo = math.floor(float(vals.min()) / 3) * 3 - pad
    hi = math.ceil(float(vals.max()) / 3) * 3 + pad
    if hi - lo < minspan:
        hi = lo + minspan
    return (lo, hi)
