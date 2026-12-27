"""Native Dear ImGui front-end (imgui-bundle), styled from the Claude Design
spec (Corrector.dc.html): dark token system, custom-drawn knob + VU meter,
tabbed layout (Measure / Correct / Playback). Reuses the whole Python
DSP/measurement backend.

    python -m corrector.cli gui --imgui

## What is in here, and why it is still one file

The tabs were split out into `gui_feat_*` and the shared UI state into `gui_core`. What is left is
the hub: **113 names are imported from this module by the feature modules**, including `U`, `RT`,
the widgets, and every background worker.

It was measured for a further split on 2026-08-29 and there is no clean seam left. In numbers:

* 109 top-level functions, one rebindable global;
* the 29 `*_worker` functions reference **47** names defined here that are not in `gui_core`, so
  moving them out means either a cycle managed by import ordering or rewriting their bodies to use
  qualified names;
* the graph-computation cluster (`_compute_fr`, `_populate_graphs`, `_fill_seat_graphs`,
  `_result_from_ba` and friends, 359 lines) is **mutually recursive with the workers** -- it needs
  `_design_worker` and is called by eleven functions including `_design_worker`;
* the 55 genuinely leaf functions are scattered across concerns, so collecting them would produce a
  module named for what it is not.

`runtime.py` split cleanly because its three parts shared nothing but a vocabulary and no module-
level state; this one does not have that shape. **The prerequisite for splitting it is breaking the
worker <-> graph-computation recursion**, which is a design change and not a move. Until then, read
`docs/MAP.md` and grep for the symbol -- do not read this file whole.
"""

from __future__ import annotations
from . import display_constants as _dc

import math
import os
import re
import threading
import time

import numpy as np

from .sweep import make_sweep
from .analyze import next_pow2, reference_level, smooth_variable_octave
from .design import spatial_stats, design_channel, default_target
from .camilla import Camilla

# Small shared view helpers live in gui_util now; re-exported so call sites are unchanged.
from .gui_util import (  # noqa: E402,F401
    _layout, _group_label, _CAL_CACHE, _load_cal, _CHAN_COLS, _chan_color,
    display_band)


# The theme (palette + ImGui style) lives in gui_theme now; re-exported so existing call sites
# and the frame tests (which read gui_imgui.PAL) are unaffected. First step of splitting up this
# file -- see gui_theme's module docstring.
from .gui_theme import PAL, _make_C, _u32, apply_theme     # noqa: E402,F401

# The plotting and graph-computation cluster lives in `gui_plots` now -- the first module of this
# file's own split, using the seam its `__getattr__` below has named since the tabs were extracted.
# Imported by NAME here because this module calls them as bare names inside its workers, which
# `__getattr__` cannot serve: it answers attribute access on the module, not a global lookup from
# inside it. `gui_plots` imports nothing from here at load time, so there is no cycle.
from .gui_plots import (  # noqa: E402,F401
    _compute_fr, _etc, _fill_seat_graphs, _populate_graphs, _refresh_ba_from_corrections,
    _result_from_ba, _result_from_profile, _result_hero, _styled_plot, _target_badge,
    _target_preview)
from .gui_workers import (  # noqa: E402,F401
    _adopt_engine_layout, _align_crossover_from_measurement, _apply_profile, _apply_volume,
    _bt_discoverable_worker, _bt_forget_worker, _camilla_worker, _capture_worker, _cards_worker,
    _decay_check, _delete_measurement_worker, _delete_profile_worker, _design_is_stale,
    _design_worker, _diagnose_worker, _discover_worker, _do_measure, _engine_host_worker,
    _host_info_worker, _hw_apply_worker, _hw_load, _lab_build, _lab_build_worker,
    _lab_play_worker, _lab_save_worker, _levels_before_sweep, _load_measurement,
    _load_profile_worker, _measure_corrected, _meters_loop, _profile_compare_worker,
    _profile_sync_worker, _push_saved_profile, _push_worker, _rebuild_worker, _refine_worker,
    _save_autosave_profile, _save_measurement_worker, _save_profile_worker, _set_engine_host,
    _stop_spectrum, _sync_apply_worker, _sync_worker, _test_worker, _tune_worker, _verify_worker)
from .gui_hardware import (  # noqa: E402,F401
    _cap_sos_for, _card_full, _card_short, _channel_device, _channels_the_engine_actually_has,
    _driver_ceiling, _engine_out_channels, _hw_input_name, _lf_source_channels, device_card_name,
    hw_channels, lf_source_ceiling, output_cards)
from .gui_data import (  # noqa: E402,F401
    DESIGN_SETTING_KEYS, _apply_settings, _refresh_store, _save_settings, _AUTOSAVE, _AUTOSAVE_PROFILE, _SIG_CACHE, _alignment_path,
    _autosave_positions, _card_gains, _code_stamp, _db_to_frac, _design_settings,
    _design_signature, _filter_signature, _lab_key, _load_alignment, _profile_sig,
    _profile_stale, _profile_twins, _recipe_summary, _restore_design_settings, _save_alignment,
    _source_ref, _suite_name, _target_axis, alignment_age, perm_repr, store_load_meta,
    suite_axes, targets_name)


_cal_dialog = None          # pending native file-open dialog


# The GUI core -- UI/U/CAM, the runtime selectors and _bg -- lives in gui_core now.
# Re-exported so the ~1000 call sites and the tests keep resolving them here.
from .gui_core import (  # noqa: E402,F401
    UI, U, CAM, _RT_CACHE, _tport, _hw_tport, _running, _cam_error, _start_transport_poller,
    engine_routing, engine_out_channels,
    RT, REC, _split_measurement, _local_service, _bg, HW_RT, _mic_host)
# ---- data pipeline (unchanged backend) --------------------------------------

















# ---- persistence helpers ----------------------------------------------------































#: Colours for per-seat overlays, cycled. Distinct enough at 5 seats; past that the plot is
#: honest about being a crowd.
_SEAT_COLS = ("corr", "warning", "success", "L", "meas", "accent_lo", "R")
#: Per-channel plot colours, cycled by position. L then R first so a stereo pair keeps the
#: familiar blue/amber; the rest are distinct enough to tell six channels apart.


















































def _restore_session() -> None:
    """On launch: reload the working captures, clear any orphaned CamillaDSP from
    a previous run, and resume playback in the last mode. Runs off the UI thread
    so a resume that starts a subprocess doesn't stall the first frame."""
    def work():
        from . import store
        try:
            if not U.positions and _AUTOSAVE in store.list_measurements():
                _load_measurement(_AUTOSAVE)
        except Exception:
            pass
        # Load the highlighted profile's corrections so "selected" means "ready".
        #
        # Only when THIS machine is the engine. With a remote appliance, which correction is
        # engaged is the appliance's fact -- it persists it and reports it in `/api/state` -- and
        # restoring a name out of this laptop's `settings.json` overwrote it on every launch. The
        # transport poller adopts the appliance's answer once per host instead.
        if (U.remote_host or "").strip():
            U.active_profile = ""
        elif U.active_profile and U.active_profile in store.list_profiles():
            try:
                _apply_profile(U.active_profile)
            except Exception:
                U.active_profile = ""
        CAM._reap_others()                        # sweep up crash/quit orphans
        # Scan the network on boot unconditionally, so the Remote tab lists whatever is out
        # there without a manual scan -- the user reported the Pi not appearing on launch,
        # and gating this on a remembered host meant a first-ever run (or one whose host did
        # not persist) showed nothing. Listing is not connecting; a remembered host is
        # re-selected by its own persisted value, and this just verifies it.
        try:
            _discover_worker()
            if (U.remote_host or "").strip():
                _bg(_host_info_worker)
        except Exception:
            pass
        # Resume playback ONLY for a LOCAL engine. A remote appliance (a Pi) resumes itself on
        # boot and is already playing; the laptop re-pushing a start on app launch would restart
        # the Pi's engine with THIS machine's config -- which is how "open the app and the Pi
        # drops to Stop after a second" happened. Driving a remote is something the user does
        # deliberately in Playback, never a side effect of launching the window; here we only
        # observe it (the transport poller) and tap it (the live graphs).
        if not (U.remote_host or "").strip():
            if U.play_mode == "passthrough":
                _camilla_worker("passthrough")
            elif U.play_mode == "corrected" and getattr(_design_worker, "corrections", {}):
                _camilla_worker("corrected")
    threading.Thread(target=work, daemon=True).start()




# ---- styling + custom widgets -----------------------------------------------

# The state-free widgets live in gui_widgets now; re-exported so the call sites and the frame
# tests keep resolving them here.
from .gui_widgets import (                                             # noqa: E402,F401
    _primary, _secondary, _section, _arc, _knob, _reset_text_base_offset, _labeled_combo,
    _meter, _strip_head, _short_dev, _center_next, _bullet, _switch)


_VU = {"n": 0.0}   # per-meter smoothed needle positions (classic VU ballistics), keyed




# ---- panels -----------------------------------------------------------------

#: Fixed log-frequency grid the waterfall history is resampled onto, so every stored frame
#: shares an x axis and a frame costs one interp instead of a re-smooth.
_WF_GRID = _dc.wf_grid()
# One row per PIXEL, roughly. A heatmap is a nearest-neighbour sampled texture, so the
# fractional bounds offset that smooths the scroll gets rounded to whole pixels on its way to
# the screen: with 64 rows in a ~190 px panel a row is ~3 px, and the picture therefore moves in
# 3 px jumps 20 times a second however exact the underlying rate is. Beating against the frame
# cadence, that is "stable for a few seconds, then jitter, then stable".
#
# At ~1 px per row the quantisation is a pixel and there is nothing left to see. Same 3.2 s of
# history, sampled three times as often.
# ---- the history buffer, and the time-based scroll it feeds -------------------
#
# The two things wanted here genuinely conflict. Smooth motion needs a CONSTANT advance per
# frame; a meaningful time axis needs the advance to be proportional to ELAPSED TIME. Frames are
# not isochronous, so with a one-pixel quantum you can have either, and every earlier attempt
# here traded one for the other.
#
# The way out is to make the quantum smaller than a pixel. A heatmap is nearest-neighbour
# sampled and cannot render a subpixel offset, but it can be OVERSAMPLED: hold four source rows
# per displayed pixel and the scroll can be positioned to a quarter of a pixel by shifting whole
# source rows, which is what the sampler can express. Rate is then set by the clock and the
# residual quantisation is 1/4 px instead of 1 px.
#
# When a frame is slow, several source rows fall due at once and the current spectrum is repeated
# to fill them -- duplicating data to keep the motion even, which is the right way round for a
# display whose job is to be watched.
_OVERSAMPLE = _dc.OVERSAMPLE         # source rows per displayed pixel
_PX_PER_S = _dc.PX_PER_S             # scroll rate, independent of the frame rate
_ROWS_PER_S = _dc.ROWS_PER_S
_ROW_DT = _dc.ROW_DT
#: Capacity: four rows per pixel for a tall panel, plus slack. 2560 x 200 float32 is ~2 MB.
_WF_FRAMES = _dc.WF_FRAMES


#: Frequency bands each trace is split into so colour follows energy ACROSS the trace, not just
#: per frame. 12 x 64 traces is ~770 line calls, which is what the C++ side wants; per-point
#: colouring would mean building thousands of ImVec2 in Python every frame.
_WF_BANDS = _dc.WF_BANDS


#: Widest the goniometer's axis may go. Beyond this the figure stops growing and only the
#: loudest peaks clip outside the view, which is deliberate -- a stable scale is what makes the
#: size mean anything. The tap carries full-scale samples ([-1, 1]); the rotated mid/side axes
#: reach sqrt(2) for full-scale mono, so the cap must sit near there. It was 0.05 -- tuned for an
#: attenuated desktop source and ~24 dB too low, so a normal-loudness programme (and every
#: full-scale AirPlay stream) drew entirely outside the box once the remote tap carried real audio.
_GON_MAX = _dc.GON_MAX


# _reset_text_base_offset and _labeled_combo moved to gui_widgets (state-free); re-exported
# below with the other widgets.


def _logo_curve(x, y, w, h, n=44):
    """A tamed room-response curve (one mode peak + null, flattening to the target
    on the right) normalised into the given rect - the app's logo motif. Shared by
    the in-app mark and the exported icon so they stay identical."""
    pts = []
    for i in range(n):
        t = i / (n - 1)
        peak = math.exp(-((t - 0.30) / 0.12) ** 2)          # a room mode
        dip = 0.5 * math.exp(-((t - 0.57) / 0.12) ** 2)     # a null
        env = 1.0 if t < 0.70 else max(0.0, 1.0 - (t - 0.70) / 0.30)  # flatten -> target
        yy = 0.5 - 0.36 * (peak - dip) * env                # 0..1, baseline at 0.5
        pts.append((x + t * w, y + yy * h))
    return pts


def _logo_mark(dl, imgui, C, x, y, s) -> None:
    """Draw the logo mark: a rounded, teal-tinted tile with the correction curve
    settling onto a target baseline."""
    rnd = s * 0.26
    p0, p1 = imgui.ImVec2(x, y), imgui.ImVec2(x + s, y + s)
    dl.add_rect_filled(p0, p1, _u32(imgui, C, "ink"), rnd)
    dl.add_rect_filled(p0, p1, _u32(imgui, C, "accent", 0.13), rnd)     # teal wash
    pad = s * 0.20
    ix, iy, iw, ih = x + pad, y + pad, s - 2 * pad, s - 2 * pad
    by = iy + ih * 0.5
    dl.add_line(imgui.ImVec2(ix, by), imgui.ImVec2(ix + iw, by),
                _u32(imgui, C, "muted", 0.5), max(1.0, s * 0.028))       # target baseline
    th = max(2.0, s * 0.085)
    pts = _logo_curve(ix, iy, iw, ih)
    for a, b in zip(pts, pts[1:]):
        dl.add_line(imgui.ImVec2(*a), imgui.ImVec2(*b), _u32(imgui, C, "accent"), th)
    dl.add_circle_filled(imgui.ImVec2(ix + iw, by), max(1.6, s * 0.06),
                         _u32(imgui, C, "accent"), 16)                   # settles on target
    dl.add_rect(p0, p1, _u32(imgui, C, "accent", 0.85), rnd, max(1.2, s * 0.045))


def _text_tracked(dl, imgui, font, size, fs, text, x, y, col, tracking) -> float:
    """Draw text glyph-by-glyph with extra letter-spacing (a wordmark look ImGui's
    plain text() can't do). Returns the x cursor after the last glyph."""
    cx = float(x)
    scale = size / fs
    for ch in text:
        dl.add_text(font, size, imgui.ImVec2(cx, y), col, ch)
        cx += imgui.calc_text_size(ch).x * scale + tracking
    return cx - tracking


def _host_popover(imgui, C) -> None:
    """Compact connection & appliance popover opened from the top-bar Host pill.

    Replaces the old 8th 'Remote' tab so host switching, LAN discovery, mic placement,
    Bluetooth pairing, and engine recovery are one click away from every tab.
    """
    from .gui_workers import (
        _bt_discoverable_worker, _discover_worker, _engine_host_worker,
        _set_engine_host,
    )

    def _switch_both(target: str) -> None:
        _set_engine_host(target)
        U.hw_host = (target or "").strip()
        U.hw = None
        U.hw_dirty = False

    if not imgui.begin_popup("##host_popover"):
        return
    imgui.push_text_wrap_pos(340.0)
    imgui.text_colored(C("accent"), "TARGET MACHINE")
    imgui.separator()
    cur = (U.remote_host or "").strip()
    if imgui.selectable("This Mac (local)", cur == "")[0]:
        _switch_both("")
        imgui.close_current_popup()
    for d in (U.hosts_found or []):
        addr = str(d.get("address") or "")
        label = f"{d.get('hostname') or addr}  ({addr})"
        if imgui.selectable(label, cur == addr)[0]:
            _switch_both(addr)
            imgui.close_current_popup()
    if cur and not any(str(d.get("address") or "") == cur for d in (U.hosts_found or [])):
        imgui.selectable(f"{cur}  (connected)", True)
    imgui.spacing()
    if _secondary(imgui, C, "Scan network##hscan", imgui.ImVec2(140, 24)):
        _bg(_discover_worker)
    imgui.same_line()
    if _secondary(imgui, C, "Re-check##hchk", imgui.ImVec2(100, 24)):
        _bg(_engine_host_worker)
    if U.hosts_msg:
        imgui.text_disabled(U.hosts_msg)
    imgui.spacing()
    imgui.set_next_item_width(190)
    if not U.host_input and cur:
        U.host_input = cur
    _, U.host_input = imgui.input_text("##host_manual", U.host_input)
    imgui.same_line()
    if _primary(imgui, C, "Connect##hconn", imgui.ImVec2(80, 24)):
        _switch_both((U.host_input or "").strip())
        imgui.close_current_popup()
    imgui.spacing()
    imgui.separator()
    chg, U.mic_on_player = imgui.checkbox("Microphone plugged into player host", U.mic_on_player)
    if chg:
        _save_settings()
    if cur:
        imgui.spacing()
        bt_on = bool((U.bt_state or {}).get("discoverable"))
        bt_lbl = "Close Bluetooth pairing" if bt_on else "Open Bluetooth pairing"
        if _secondary(imgui, C, bt_lbl + "##hbt", imgui.ImVec2(180, 24)):
            _bg(_bt_discoverable_worker, not bt_on)
        imgui.same_line()
        if _secondary(imgui, C, "Reset engine##hrst", imgui.ImVec2(110, 24)):
            def _do_reset():
                try:
                    RT()._post("/api/reset", {}, timeout=15.0)
                    U.status = "engine reset and resumed"
                except Exception as e:
                    U.status = f"reset failed: {e}"
                finally:
                    U.busy = ""
            _bg(_do_reset)
    imgui.pop_text_wrap_pos()
    imgui.end_popup()


def _top_bar(imgui, implot, C) -> None:
    H = 38.0
    avail = imgui.get_content_region_avail().x
    p = imgui.get_cursor_screen_pos()
    imgui.dummy(imgui.ImVec2(avail, H))                 # reserve the row
    dl = imgui.get_window_draw_list()
    font, fs = imgui.get_font(), imgui.get_font_size()
    cy = p.y + H / 2.0
    # logo mark
    ms = 30.0
    _logo_mark(dl, imgui, C, p.x, p.y + (H - ms) / 2.0, ms)
    # wordmark + tagline
    wsz = fs * 1.16
    wx = p.x + ms + 13.0
    endx = _text_tracked(dl, imgui, font, wsz, fs, "ANTINODE",
                         wx, cy - wsz / 2.0, _u32(imgui, C, "text"), 2.6)
    tsz = fs * 0.80
    _text_tracked(dl, imgui, font, tsz, fs, "ROOM CORRECTION",
                  endx + 13.0, cy - tsz / 2.0, _u32(imgui, C, "muted"), 1.2)
    # right-aligned clickable Host Switcher + live engine status pill
    tp = _tport()
    ok = (not U.busy) and (not getattr(tp, "error", "")) and (not getattr(tp, "path_problems", None))
    host_tag = (U.remote_host or "").strip() or "This Mac"
    run_tag = (getattr(tp, "running", "") or "stopped").upper()
    prof_tag = getattr(tp, "profile", "") or ""
    if U.busy:
        stat = f"{host_tag}: {U.busy}".upper()
    else:
        stat = f"{host_tag}: {run_tag}" + (f" ({prof_tag})" if prof_tag else "")
        stat = stat.upper()
    pill_lbl = f"{stat}  v"
    sw, dr = imgui.calc_text_size(pill_lbl).x, 4.0
    pw = dr * 2 + 24 + sw
    rx = p.x + avail - pw
    py0, py1 = p.y + 4.0, p.y + H - 4.0
    imgui.set_cursor_screen_pos(imgui.ImVec2(rx, py0))
    if imgui.invisible_button("##host_pill", imgui.ImVec2(pw, py1 - py0)):
        imgui.open_popup("##host_popover")
    hov = imgui.is_item_hovered()
    dl.add_rect_filled(imgui.ImVec2(rx, py0), imgui.ImVec2(rx + pw, py1),
                       _u32(imgui, C, "panel" if hov else "panel2"), 6.0)
    dl.add_rect(imgui.ImVec2(rx, py0), imgui.ImVec2(rx + pw, py1),
                _u32(imgui, C, "accent" if hov else "border"), 6.0, 1.0)
    dl.add_circle_filled(imgui.ImVec2(rx + 10 + dr, cy), dr,
                         _u32(imgui, C, "success" if ok else "warning"), 16)
    dl.add_text(imgui.ImVec2(rx + 10 + dr * 2 + 7, cy - fs / 2.0),
                _u32(imgui, C, "text"), pill_lbl)
    _host_popover(imgui, C)
    imgui.set_cursor_screen_pos(imgui.ImVec2(p.x, p.y + H))





































# The 8 tab-bar icons live in gui_icons now (state-free draw functions); re-exported so
# the tab table (_tab_defs) keeps resolving them here.
from .gui_icons import (  # noqa: E402,F401
    _icon_measure, _icon_correct, _icon_playback, _icon_profiles, _icon_suite,
    _icon_diagnose, _icon_routing, _icon_remote)


def _tab_defs():
    """The one ordered definition of the 5 clean tabs: label, icon, renderer, and target badge.

    Consolidated from 8 tabs:
      - `Lab` (experimental permutation matrix) removed from the desktop UI
      - `Correct` merged into `Profiles` (single master-detail studio)
      - `Remote` moved into the persistent top-bar Host Switcher pill
    Routing stays first as the first physical step (channels & devices) before Measure.
    """
    from .gui_feat_measure import _tab_measure
    from .gui_feat_profiles import _tab_profiles
    from .gui_feat_diagnose import _tab_diagnose
    from .gui_feat_playback import _tab_playback
    from .gui_feat_routing import _tab_routing
    return (
        ("Play",     _icon_playback, _tab_playback, "engine"),
        ("Profiles", _icon_profiles, _tab_profiles, None),
        ("Measure",  _icon_measure,  _tab_measure,  "engine"),
        ("Routing",  _icon_routing,  _tab_routing,  "config"),
        ("Diagnose", _icon_diagnose, _tab_diagnose, None),
    )


def _tabs(imgui, C) -> None:
    defs = _tab_defs()
    tw, th = 168.0, 50.0
    for i, (name, icon, _fn, _kind) in enumerate(defs):
        active = U.tab == i
        p = imgui.get_cursor_screen_pos()
        if imgui.invisible_button(f"##tab{i}", imgui.ImVec2(tw, th)):
            U.tab = i
        hovered = imgui.is_item_hovered()
        dl = imgui.get_window_draw_list()
        p2 = imgui.ImVec2(p.x + tw, p.y + th)
        if active:
            dl.add_rect_filled(p, p2, _u32(imgui, C, "accent", 0.13), 8.0)
            dl.add_rect(p, p2, _u32(imgui, C, "accent"), 8.0, 1.6)
        elif hovered:
            dl.add_rect_filled(p, p2, _u32(imgui, C, "panel"), 8.0)
        col = _u32(imgui, C, "accent") if active else _u32(imgui, C, "text" if hovered else "muted")
        cy = p.y + th / 2
        icon(dl, imgui, p.x + 30, cy, col)
        dl.add_text(imgui.ImVec2(p.x + 54, cy - 7), col, name.upper())
        imgui.same_line(0.0, 10.0)
    imgui.new_line()


# Capture positions are SEATS, not head wobble: places a listener actually sits,
# 30-40 cm apart, spanning about a metre. Two reasons this scale and not tighter —
# (1) averaging over ±10 cm changes the result by only 0.07-0.33 dB (Mäkivirta &
# Lund, AES 141st, 2016), so a tight cluster is nearly the same measurement five
# times; (2) positions must be far enough apart to *decorrelate* the room's
# interference pattern, otherwise the design can't tell a real speaker mismatch
# from one spot's comb filtering. (x, y) are normalised map coords; the hint is
# shown to the user for the selected position.
POS_TEMPLATES = {
    1: [(0.50, 0.52, "Main seat", "Your usual listening spot, ears at seated height.")],
    3: [(0.50, 0.52, "Main seat", "Your usual listening spot, ears at seated height."),
        (0.28, 0.52, "Left seat", "About 40 cm to the left - the next place someone sits."),
        (0.72, 0.52, "Right seat", "About 40 cm to the right of the main seat.")],
    5: [(0.50, 0.50, "Main seat", "Your usual listening spot, ears at seated height."),
        (0.26, 0.44, "Left seat", "About 40-50 cm left of the main seat."),
        (0.74, 0.44, "Right seat", "About 40-50 cm right of the main seat."),
        (0.36, 0.72, "Back left", "A little behind and left - 30-40 cm back is plenty."),
        (0.64, 0.72, "Back right", "A little behind and right, mirroring the last one.")],
}




















# ---- the Correct tab, in panels ---------------------------------------------
# Split out of one ~200-line render function. That length was not just hard to read, it
# shaped the UI: every new control got appended to the bottom, so the primary action ended
# up 190 lines above the Save button with all of its own inputs in between. Reading
# top-to-bottom you met "Design correction" before Strength, Max Boost or Filter type.
#
# The order is now what you actually do: choose the target, set the one control most people
# need, design, save. Everything else is behind a fold, closed by default, because a
# first-time user should not have to decide about excess-phase reach to correct a room.


# ---- app entry --------------------------------------------------------------

def _set_idling(allow: bool) -> None:
    """Let hello_imgui throttle the frame rate, or not.

    hello_imgui idles at 9 fps after a few seconds without input, which is exactly right for a
    static settings window and exactly wrong for a live scrolling display: the scroll is
    time-based, so at 9 fps it advances ~6.7 px in a single step instead of a quarter of a pixel
    per frame. That is why the graph looked smooth only while the pointer was over it -- moving
    the mouse counts as input and wakes the app to full rate.

    So idling is switched off while playback is running, and back on when it stops. Keeping it on
    when nothing is playing matters: this is meant to run on a Pi, and 9 fps versus 120 is most of
    the idle power draw.
    """
    try:
        from imgui_bundle import hello_imgui
        rp = hello_imgui.get_runner_params()
        if rp is not None:
            rp.fps_idling.enable_idling = bool(allow)
    except Exception:
        pass          # a front-end without idling support: nothing to do


def gui() -> None:
    from imgui_bundle import imgui, implot
    # Idle (throttle to ~9 fps) only when nothing is playing AND no live tap is open. Tying it
    # to _running() alone was the graphs' undoing: against a remote Pi that value flaps (a slow
    # or momentarily-failed poll reads ""), so the app kept dropping to the idle rate and the
    # live spectrum/waterfall updated ~2x/s and "randomly stopped" until the mouse moved. A live
    # tap (U.spectrum) means a scrolling display is on screen and must render at full rate.
    _set_idling(U.spectrum is None and _running() == "")
    C = _make_C(imgui)
    if not U.themed:
        apply_theme(imgui)
        from . import plugins
        plugins.load_plugins()          # optional external algorithm packages
        # immapp enables this, which makes a click on a slider jump straight to
        # text entry instead of dragging - turn it off so handles drag normally.
        imgui.get_io().config_drag_click_to_input_text = False
        if not U.devices:
            U.refresh()
        _refresh_store()
        _apply_settings()
        U.themed = True
        _restore_session()

    _top_bar(imgui, implot, C)
    imgui.spacing()
    _tabs(imgui, C)
    imgui.separator()
    imgui.spacing()
    imgui.text_disabled(U.status)
    _probs = getattr(_tport(), "path_problems", None) or []
    if _probs:
        imgui.text_colored(C("warning"), "  ! " + " | ".join(str(x) for x in _probs[:2]))
    if U.progress:
        label, frac = U.progress
        imgui.push_style_color(imgui.Col_.plot_histogram, C("accent"))
        imgui.progress_bar(frac, imgui.ImVec2(-1, 20), label)
        imgui.pop_style_color()
    imgui.spacing()

    # One persistent line saying WHICH machine a tab acts on, so the remote setup is not a
    # guessing game about which device a control touches. Only the tabs that act on an engine
    # get a badge; Correct/Lab/Diagnose are pure computation on local data and deliberately
    # have none, which is itself the signal that they are never remote.
    defs = _tab_defs()
    idx = U.tab if 0 <= U.tab < len(defs) else 0
    name, _icon, render_fn, kind = defs[idx]
    # The live tap only feeds the Playback graphs. Drop it when that tab is not in view so the
    # window can idle normally elsewhere (the tap also keeps idling off), and so a remote tap
    # is not held open across the whole app. Playback re-opens it on view via _ensure_live_tap.
    if name not in ("Play", "Playback") and U.spectrum is not None:
        _stop_spectrum()
    _target_badge(imgui, C, name, kind)
    render_fn(imgui, implot, C)




# ---- Routing -----------------------------------------------------------------
#
# The configured half of the app, as opposed to the measured half. Edits a HardwareConfig
# held in U.hw and only writes it on Apply -- the runtime refuses an invalid one anyway, and
# a routing table that half-applies while you are typing would be worse than one that waits.

_ROLE_HELP = {
    "main": "a loudspeaker. Measured, and may follow the room correction.",
    "sub": "a subwoofer. Measured, and may follow the room correction.",
    "tactile": "a transducer coupled to furniture, not to air. Never measured, never "
               "corrected - there is no room in its path.",
    "aux": "anything else: a headphone feed, a recording send. Not measured.",
}






#: A channel strip. Wider than the old 96 because the content -- a "CORRECTED" toggle and a
#: "12.34 ms" readout -- was wider than the panel, which the user rightly called out.
_STRIP_W = 120.0
#: Knob diameter inside a strip. The Measure and Correct tabs use the same widget at 104.
#: Knob diameter inside a strip. Smaller than the Measure/Correct tabs' 104, so a captioned
#: knob plus its editable value box fits the strip twice over.
_KNOB_SZ = 52.0


# _meter and _strip_head moved to gui_widgets (state-free); re-exported below.


# _short_dev and _center_next moved to gui_widgets (state-free); re-exported below.




















def play_headless(mode: str | None = None, profile: str | None = None,
                  capture: str | None = None, playback: str | None = None) -> int:
    """Boot-to-playback for a headless appliance (e.g. a Raspberry Pi): load the
    local settings + the active/selected profile, start CamillaDSP in the resumed
    (or requested) mode, and stay alive so a service manager keeps it running.
    Device names come from the Pi's own settings/flags — never the calibrating
    Mac's — so only the profile needs to travel between machines. No GUI, no
    imgui_bundle import. Returns a process exit code."""
    import signal
    from . import store, plat
    U.headless = True
    U.refresh()                                   # enumerate this host's devices
    _apply_settings()                             # local settings.json (devices, volume, mode)
    if capture and capture in U.in_names:
        U.pcap_sel = U.in_names.index(capture)
    if playback and playback in U.out_names:
        U.pout_sel = U.out_names.index(playback)
    if profile:
        U.active_profile = profile
    U.play_mode = mode or U.play_mode or "corrected"     # boot default: corrected
    if U.active_profile and U.active_profile in store.list_profiles():
        try:
            _apply_profile(U.active_profile)
        except Exception as e:
            print(f"profile '{U.active_profile}' failed to load: {e}")
    CAM._reap_others()
    want = U.play_mode
    if want == "corrected" and not getattr(_design_worker, "corrections", {}):
        print("no corrections loaded; starting passthrough")
        want = "passthrough"
    _camilla_worker(want)
    if not _running():
        print(f"playback failed: {_cam_error()}")
        return 1
    out = U.out_names[U.pout_sel] if U.out_names else "?"
    print(f"playing [{_running()}]  profile={U.active_profile or '-'}  out={out}  "
          f"(Ctrl-C / SIGTERM to stop)")
    stop = threading.Event()
    for s in plat.termination_signals():
        try:
            signal.signal(s, lambda *_a: stop.set())
        except (ValueError, OSError):
            pass
    while not stop.wait(3.0):
        if not _running():                     # engine died -> bring it back
            print("camilladsp exited; restarting")
            _camilla_worker(want)
    _stop_spectrum()
    RT().stop()
    return 0


def run(port: int | None = None) -> None:
    import atexit
    import signal
    from imgui_bundle import immapp, hello_imgui
    # HelloImGui uses <assets>/app_settings/icon.png as the window/taskbar icon.
    _assets = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    if os.path.isdir(_assets):
        hello_imgui.set_assets_folder(_assets)
    U.refresh()
    # OUR engine, deliberately, not RT(): quitting the laptop must not silence a Pi that is
    # happily playing. Stopping the remote is something the user asks for, never a side
    # effect of closing a window.
    atexit.register(CAM.stop)            # never leave a CamillaDSP orphan on quit
    # Also clean up on catchable termination (crash of the window loop, kill,
    # terminal hangup) - chain the previous handler so default behaviour stands.
    from . import plat
    for _sig in plat.termination_signals():   # SIGHUP is Unix-only
        try:
            _prev = signal.getsignal(_sig)

            def _handler(signum, frame, _prev=_prev):
                # Local engine only -- same rule as the atexit and normal-quit paths below.
                # Stopping a remote Pi that is happily playing must never be a side effect of
                # this laptop catching a signal; this handler used to do it unconditionally.
                if not (U.remote_host or "").strip():
                    RT().stop()
                if callable(_prev):
                    _prev(signum, frame)
                else:
                    signal.signal(signum, signal.SIG_DFL)
                    os.kill(os.getpid(), signum)
            signal.signal(_sig, _handler)
        except (ValueError, OSError):
            pass                         # not the main thread / unsupported signal
    threading.Thread(target=_meters_loop, daemon=True).start()
    window_size=(1320, 940)
    import imgui_bundle as _ib
    _roboto = os.path.join(
        os.path.dirname(_ib.__file__), "assets", "fonts", "Roboto", "Roboto-Regular.ttf"
    )
    rp = hello_imgui.RunnerParams()
    rp.app_window_params.window_title = "Antinode"
    rp.app_window_params.window_geometry.size = window_size
    rp.callbacks.show_gui = gui
    if os.path.isfile(_roboto):
        def _load_fonts():
            fp = hello_imgui.FontLoadingParams()
            fp.inside_assets = False
            hello_imgui.load_font(_roboto, 15.5, fp)
        rp.callbacks.load_additional_fonts = _load_fonts
    addons = immapp.AddOnsParams()
    addons.with_implot = True
    immapp.run(rp, addons)
    # Close the program tap BEFORE the engine. It holds a live PortAudio input stream on
    # the loopback device; leaving it open until interpreter shutdown made quitting hang.
    _stop_spectrum()
    # Stop the engine ONLY if it is ours. Quitting the laptop must not silence a Pi that is
    # happily playing (the split setup) -- which line contradicted the comment above and did
    # exactly that -- and an HTTP stop to the Pi also stalled the quit for the round trip (the
    # "spinner for a few seconds"). A remote engine is left running; stopping it is something
    # the user asks for explicitly, never a side effect of closing a window.
    if not (U.remote_host or "").strip():
        RT().stop()


# ---- test suite -------------------------------------------------------------
# The permutation space got large enough that testing it by hand stopped being
# practical. This runs every selected combination against one measurement, scores them
# all through the same evaluator, and saves each as a loadable profile so the listening
# comparison is a dropdown away.




















#: metric key -> (column header, lower-is-better, format)
_SUITE_COLS = [
    ("dev_target_db", "dev dB", True, "{:.2f}"),
    ("interaural_db", "L/R dB", True, "{:.2f}"),
    ("peak_boost_db", "peak dB", True, "{:.2f}"),
    ("pre_ring_db", "pre-ring", True, "{:.1f}"),
    # Auditory-weighted pre-echo: energy arriving earlier than the ear's own temporal
    # resolution for that band, worst band, re an ideal impulse. The broadband
    # `pre-ring` column beside it cannot tell 40 Hz from 4 kHz; this one can, and it is
    # the column to watch when comparing phase windows. See docs/from-drc.md.
    ("pre_ring_erb_db", "pre-ring ERB", True, "{:.1f}"),
    ("excursion_effort", "excursion", True, "{:.3g}"),
    ("latency_ms", "lat ms", True, "{:.1f}"),
    ("taps", "taps", True, "{:.0f}"),
    ("sections", "sect", False, "{:.0f}"),
]


def __getattr__(name):
    """Lazily resolve names that have moved to feature modules (gui_feat_*).

    Part of the file split. A feature's tab and its private helpers live in gui_feat_<name>, and
    the dispatch imports them lazily so gui_imgui never imports a feature at load time (no
    cycle). But tests and the occasional straggler still reach for gui_imgui._<helper>; this
    finds it in whichever feature module now owns it, resolved at ACCESS time -- long after
    import, so the feature module's own `from .gui_imgui import ...` sees a fully-loaded module.
    Only ever called for a name gui_imgui does not define itself, so it never shadows anything.
    """
    import importlib
    import pkgutil
    from . import __path__ as _pkgpath
    _shared = ("gui_workers", "gui_plots", "gui_data")
    for info in pkgutil.iter_modules(_pkgpath):
        if info.name.startswith("gui_feat_") or info.name in _shared:
            mod = importlib.import_module("." + info.name, __package__)
            if name in vars(mod):
                return vars(mod)[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")









