"""The Diagnose tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations

import numpy as np
import math

from .gui_imgui import (  # shared helpers, resolved at render time (no cycle)
    U, _bg, _bullet, _diagnose_worker, _group_label, _primary, _save_settings, _secondary,
    _section,
    _styled_plot, _u32, math, np, re, run)


def _finding_plot(implot, imgui, C, plot, ident, height=-1.0) -> None:
    """Render a Finding's graph spec (series + optional vertical markers)."""
    ylim = plot.get("ylim")
    if ylim is None:
        # Fit the y-axis to the SERIES data only (within the shown x-range) and
        # pass fixed limits - otherwise the vertical marker lines (drawn full-
        # height) would dominate an auto-fit and flatten the real curves.
        lo_x, hi_x = plot["xlim"]
        vals = []
        for _, (xs, ys), *_ in plot["series"]:
            xs, ys = np.asarray(xs), np.asarray(ys)
            m = (xs >= lo_x) & (xs <= hi_x) & np.isfinite(ys)
            if m.any():
                vals.append(ys[m])
        if vals:
            allv = np.concatenate(vals)
            lo = math.floor(float(allv.min()) / 3) * 3 - 2
            hi = math.ceil(float(allv.max()) / 3) * 3 + 2
            if hi - lo < 8:
                hi = lo + 8
            ylim = (lo, hi)
        else:
            ylim = (-30, 15)
    _styled_plot(implot, imgui, C, ident, imgui.ImVec2(-1, height), plot["series"],
                 xlim=plot["xlim"], logx=plot.get("logx", True),
                 ylabel=plot.get("ylabel", "dB"), xlabel=plot.get("xlabel", "Hz"),
                 ylim=ylim, vmarks=plot.get("vmarks"), legend_out=True,
                 no_inputs=True, yalways=True)
def _finding_card(imgui, implot, C, f, i) -> None:
    """One finding as a self-contained card: a coloured severity spine, a
    title/detail header, the fix, and the finding's graph filling the rest."""
    from .diagnose import SEVERITY_COLOR
    col = SEVERITY_COLOR.get(f.severity, "muted")
    avail = imgui.get_content_region_avail().x
    imgui.push_style_color(imgui.Col_.child_bg, C("panel2"))
    imgui.push_style_var(imgui.StyleVar_.child_rounding, 8.0)
    imgui.push_style_var(imgui.StyleVar_.window_padding, imgui.ImVec2(16, 12))
    # Height fits the content (auto_resize_y): the graph is a fixed height and the
    # text above it varies, so cards are as tall as they need to be - no scrollbar,
    # no squished plot.
    imgui.begin_child(f"card{i}", imgui.ImVec2(avail, 0),
                      int(imgui.ChildFlags_.borders | imgui.ChildFlags_.auto_resize_y))
    # header
    imgui.text_colored(C(col), f.severity.upper())
    imgui.same_line()
    imgui.push_style_color(imgui.Col_.text, C("text"))
    imgui.text(f.title)
    imgui.pop_style_color()
    # detail + fix (wrapped), then a fixed-height graph
    imgui.push_text_wrap_pos(0.0)
    imgui.text_colored(C("muted"), f.detail)
    imgui.spacing()
    imgui.text_colored(C("accent"), "FIX")
    imgui.same_line()
    imgui.text_colored(C("muted"), f.fix)
    imgui.pop_text_wrap_pos()
    imgui.spacing()
    _finding_plot(implot, imgui, C, f.plot, f"##dfp{i}", height=200.0)
    # Severity spine on the card's OWN draw list (inside the child) so it composites
    # on top of the card background - a child window renders above the parent's
    # draw list, so a spine drawn after end_child would be hidden behind the card.
    # Sharp corners (rounding 0): on a 4px-wide rect a large radius leaves the
    # middle unfilled and only the corner arcs draw.
    wp, wh = imgui.get_window_pos(), imgui.get_window_size().y
    imgui.get_window_draw_list().add_rect_filled(
        imgui.ImVec2(wp.x, wp.y), imgui.ImVec2(wp.x + 4, wp.y + wh), _u32(imgui, C, col), 0.0)
    imgui.end_child()
    imgui.pop_style_var(2)
    imgui.pop_style_color()
    imgui.spacing()
def _reanchor_room() -> None:
    """Recompute the room geometry with the current listening-distance anchor
    (cheap - no re-measurement; only the absolute scale changes)."""
    from .diagnose import room_geometry
    if U.positions:
        pos = [U.positions[s] for s in sorted(U.positions)]
        U.room = room_geometry(pos, U.groups, U.fs, listen_m=U.listen_m,
                               arrivals=U.arrivals or None, latency_s=U.latency_s,
                               dist_override=U.dist_override or None)
def _room_map(imgui, C, geo, compact=False) -> None:
    """Top-down room canvas: seat at centre, speakers at measured distance, and -
    for the selected channel - each reflection drawn as its ellipse locus.
    `compact` fits the narrow Diagnose left column and tucks the long legend
    behind a collapsing header."""
    spk = geo["speakers"]
    refls = geo["reflections"]
    chans = [s["ch"] for s in spk]
    if U.room_chan is not None and U.room_chan not in chans:
        U.room_chan = None

    # channel selector - flip which speaker's reflections are shown
    imgui.text_disabled("show reflections for:")
    imgui.same_line()
    if (_primary if U.room_chan is None else _secondary)(imgui, C, "All##rc", imgui.ImVec2(56, 0)):
        U.room_chan = None
    for ch in chans:
        imgui.same_line()
        lbl = _group_label([ch])
        if (_primary if U.room_chan == ch else _secondary)(imgui, C, lbl + "##rc", imgui.ImVec2(50, 0)):
            U.room_chan = ch
    sel = U.room_chan

    avail_x = imgui.get_content_region_avail().x
    h = min(avail_x, 300.0) if compact else 420.0
    p = imgui.get_cursor_screen_pos()
    imgui.invisible_button("roommap", imgui.ImVec2(avail_x, h))
    dl = imgui.get_window_draw_list()
    dl.push_clip_rect(p, imgui.ImVec2(p.x + avail_x, p.y + h), True)
    dl.add_rect_filled(p, imgui.ImVec2(p.x + avail_x, p.y + h), _u32(imgui, C, "plot"), 6.0)
    cx, cy = p.x + avail_x / 2.0, p.y + h / 2.0

    shown = [s for s in spk if sel is None or s["ch"] == sel]
    maxr = 3.0
    for s in shown:
        rr = [r["surplus"] for r in refls.get(s["ch"], [])]
        maxr = max(maxr, s["dist"] + (max(rr) if rr else 0.0) * 0.5)
    scale = (min(avail_x, h) * 0.44) / maxr        # px per metre

    for m in range(1, int(maxr) + 1):              # distance rings (1 m grid)
        dl.add_circle(imgui.ImVec2(cx, cy), m * scale, _u32(imgui, C, "border_soft"), 64, 1.0)
        dl.add_text(imgui.ImVec2(cx + m * scale + 2, cy - 7), _u32(imgui, C, "muted"), f"{m} m")

    def pt(angle_deg, dist):
        a = math.radians(angle_deg)
        return (cx + math.sin(a) * dist * scale, cy - math.cos(a) * dist * scale)

    # reflection ellipses (foci = seat + speaker), opacity by level
    for s in shown:
        sx, sy = pt(s["angle"], s["dist"])
        ang = math.atan2(sy - cy, sx - cx)
        c_half = s["dist"] * scale / 2.0
        mx, my = (cx + sx) / 2.0, (cy + sy) / 2.0
        for r in refls.get(s["ch"], []):
            a_half = (s["dist"] + r["surplus"]) * scale / 2.0
            b_half = math.sqrt(max(a_half * a_half - c_half * c_half, 0.0))
            alpha = max(0.12, min(0.80, (r["level"] + 26.0) / 26.0))
            col = _u32(imgui, C, "warning", alpha)
            N, prev = 48, None
            for k in range(N + 1):
                th = 2.0 * math.pi * k / N
                ex, ey = a_half * math.cos(th), b_half * math.sin(th)
                rx = mx + ex * math.cos(ang) - ey * math.sin(ang)
                ry = my + ex * math.sin(ang) + ey * math.cos(ang)
                if prev is not None:
                    dl.add_line(imgui.ImVec2(*prev), imgui.ImVec2(rx, ry), col, 1.4)
                prev = (rx, ry)

    # direct paths + speakers (dim the ones whose reflections are hidden)
    for s in spk:
        active = sel is None or s["ch"] == sel
        sx, sy = pt(s["angle"], s["dist"])
        dl.add_line(imgui.ImVec2(cx, cy), imgui.ImVec2(sx, sy),
                    _u32(imgui, C, "border", 1.0 if active else 0.35), 1.5)
        base = "L" if s["ch"] == 0 else "R" if s["ch"] == 1 else "accent"
        col = _u32(imgui, C, base, 1.0 if active else 0.35)
        dl.add_circle_filled(imgui.ImVec2(sx, sy), 8.0 if active else 6.0, col, 20)
        lbl = _group_label([s["ch"]])
        dl.add_text(imgui.ImVec2(sx + 10, sy - 7),
                    _u32(imgui, C, "text", 1.0 if active else 0.4), f"{lbl}  {s['dist']:.2f} m")
        if s["delay_ms"] > 0.05 and active:
            dl.add_text(imgui.ImVec2(sx + 10, sy + 8), _u32(imgui, C, "muted"),
                        f"+{s['delay_ms']:.2f} ms vs nearest")

    dl.add_circle_filled(imgui.ImVec2(cx, cy), 5.0, _u32(imgui, C, "text"), 16)   # seat
    dl.add_text(imgui.ImVec2(cx + 8, cy + 6), _u32(imgui, C, "muted"), "seat")
    dl.pop_clip_rect()

    # legend + what the shapes mean - tucked behind a header when compact so the
    # left column stays tidy.
    imgui.spacing()
    show_legend = imgui.collapsing_header("What am I seeing?") if compact else True
    if not compact:
        imgui.text_colored(C("text"), "What you're seeing")
    if show_legend:
        imgui.push_text_wrap_pos(0.0)
        _bullet(imgui, "Concentric grey circles = distance rings from the seat, one per metre "
                          "(the scale grid).")
        _bullet(imgui, "Dots = loudspeakers at their measured distance; the centre dot is the "
                          "listening seat. Line = the direct speaker->seat path.")
        _bullet(imgui, "Coloured ellipse = one reflection (echo). Every point on it is a place "
                          "the sound could have bounced: seat->wall->speaker equals the direct path "
                          "plus the echo's extra distance. Brighter = louder. An omni mic measures "
                          "the echo's timing/level but not its direction, so it's a curve of "
                          "possibilities, not a single spot.")
        # exact echo distances for the selected channel
        if sel is not None and refls.get(sel):
            d0 = next((s["dist"] for s in spk if s["ch"] == sel), 0.0)
            imgui.spacing()
            imgui.text_disabled(f"Echoes from {_group_label([sel])} (sub-sample timing):")
            for r in refls[sel]:
                imgui.text_disabled(f"   {r['delay_ms']:.2f} ms later - +{r['surplus']:.2f} m extra "
                                    f"path (total {d0 + r['surplus']:.2f} m) - {r['level']:.0f} dB")
        imgui.pop_text_wrap_pos()
    scale_note = ("absolute distances recovered from the measurement's buffering delay"
                  if geo.get("absolute") else
                  "absolute scale anchored by the nearest-speaker field above")
    imgui.text_disabled(f"distances from arrival times - {scale_note}; angles assume a standard layout.")
def _tab_diagnose(imgui, implot, C) -> None:
    ready = bool(U.positions)
    lbl = "Re-run diagnosis" if U.diag else "Run diagnosis"
    if _primary(imgui, C, lbl, imgui.ImVec2(220, 40)) and ready and not U.busy:
        _bg(_diagnose_worker)
    imgui.same_line()
    imgui.begin_group()
    if not ready:
        imgui.text_disabled("capture or load a measurement first (Measure tab)")
    else:
        src = (U.meas_name + " - " if U.meas_name else "") + f"{len(U.positions)} position(s)"
        imgui.text_disabled("SOURCE:  " + src)
        imgui.text_disabled("analyzes tonal balance - room modes - bass nulls - extension - "
                            "seat variance - channel match - reflections")
    imgui.end_group()
    imgui.spacing()
    if U.diag is None:
        imgui.text_disabled("Run a diagnosis to see plain-language findings, each with its graph.")
        return
    if U.diag.summary:
        worst = U.diag.findings[0].severity if U.diag.findings else "good"
        from .diagnose import SEVERITY_COLOR
        imgui.text_colored(C(SEVERITY_COLOR.get(worst, "accent")), U.diag.summary)
    imgui.spacing()
    # Two columns: room map + distance controls on the left, finding cards on the
    # right. Fall back to a single findings column when there's no map.
    has_map = bool(U.room and U.room.get("speakers"))
    if has_map:
        if imgui.begin_child("d_left", imgui.ImVec2(348, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar):
            _diag_room_panel(imgui, C)
        imgui.end_child()
        imgui.same_line()
    if imgui.begin_child("d_right", imgui.ImVec2(0, 0)):
        _placement_panel(imgui, C)
        if not U.diag.findings:
            imgui.text_disabled("Nothing to report.")
        for i, f in enumerate(U.diag.findings):
            _finding_card(imgui, implot, C, f, i)
    imgui.end_child()
def _diag_room_panel(imgui, C) -> None:
    """Left Diagnose column: scale controls, per-speaker distance overrides and
    the compact top-down room map."""
    _section(imgui, C, "Room map (top-down)")
    n_seats = int(U.room.get("n_seats") or 1)
    if n_seats > 1:
        imgui.push_text_wrap_pos(0.0)
        # A geometry describes ONE point in the room. Say which, because with several
        # captured seats it is otherwise ambiguous - and it used to be the middle of the
        # list while the distances came from the reference seat.
        imgui.text_disabled(f"measured at the reference seat (position 1 of {n_seats}) - "
                            f"reflection distances belong to that chair, not to the average")
        imgui.pop_text_wrap_pos()
    if U.room.get("absolute"):
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("success"), "* distances auto-calibrated from measurement "
                                          "timing (buffering delay removed)")
        imgui.pop_text_wrap_pos()
    else:
        imgui.set_next_item_width(130)
        _, U.listen_m = imgui.input_float("nearest speaker (m)", U.listen_m,
                                          0.1, 0.5, "%.2f m")
        if imgui.is_item_deactivated_after_edit():
            U.listen_m = min(15.0, max(0.3, U.listen_m))
            _reanchor_room()
            _save_settings()
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled("auto-calibration unavailable (needs a common mic/output clock or a "
                            "loopback) - anchor the scale above, or set each speaker's real "
                            "distance below")
        imgui.pop_text_wrap_pos()
    # Per-speaker distance override - overrides the map and persists across sessions.
    imgui.text_disabled("CORRECT DISTANCES (tape-measure; overrides the map)")
    for s in U.room["speakers"]:
        ch = s["ch"]
        imgui.set_next_item_width(120)
        cur = float(U.dist_override.get(ch, s["dist"]))
        _, cur = imgui.input_float(f"{_group_label([ch])}##dov{ch}", cur, 0.0, 0.0, "%.2f m")
        if imgui.is_item_deactivated_after_edit():
            U.dist_override[ch] = min(15.0, max(0.2, cur))
            _reanchor_room()
            _save_settings()
        imgui.same_line()
    if U.dist_override and _secondary(imgui, C, "reset##dovreset", imgui.ImVec2(60, 0)):
        U.dist_override = {}
        _reanchor_room()
        _save_settings()
    imgui.new_line()
    _room_map(imgui, C, U.room, compact=True)
def _placement_panel(imgui, C) -> None:
    """Physical suggestions from the low-frequency analysis.

    Some modes cannot be corrected by any filter a stereo pair can produce — both
    speakers drive them equally, so cancelling one cancels the sound. For those the
    honest advice is to move something, and a 30 cm shift can do what no amount of DSP
    will. Shown here rather than in Correct because it is a room finding, not a filter
    setting.
    """
    adv = [a for a in (U.place_advice or []) if not a.get("nullable")]
    if not adv:
        return
    _section(imgui, C, "Speaker placement")
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled("from the low-frequency mode analysis - these are the modes filters "
                        "cannot reach")
    for a in adv[:4]:
        if "nothing to do" in a["advice"]:
            continue
        imgui.text_colored(C("warning"), f"{a['f_hz']:.0f} Hz")
        imgui.same_line()
        imgui.text_colored(C("muted"), a["advice"])
        if a.get("confidence") == "low":
            imgui.text_disabled("   (low confidence - measure more positions to be sure)")
    imgui.pop_text_wrap_pos()
    imgui.spacing()
