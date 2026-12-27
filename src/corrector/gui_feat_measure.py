"""The Measure tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations

import math

from .gui_imgui import (  # shared helpers, resolved at render time (no cycle)
    POS_TEMPLATES, U, _autosave_positions, _bg, _cal_dialog, _capture_worker, _chan_color,
    _delete_measurement_worker, _knob, _labeled_combo, _load_cal, _load_measurement, _primary,
    _refresh_store, _reset_text_base_offset, _save_measurement_worker, _secondary, _section,
    _styled_plot, _test_worker, _u32, engine_out_channels as _engine_out_channels,
    engine_routing, math, np, run)


def _cal_ok(path: str) -> bool:
    return _load_cal(path) is not None
def _vu(imgui, C, level, n=24, seg_w=6, h=18, gap=2, pad=3):
    dl = imgui.get_window_draw_list()
    p = imgui.get_cursor_screen_pos()
    total_w = n * seg_w + (n - 1) * gap + pad * 2
    dl.add_rect_filled(p, imgui.ImVec2(p.x + total_w, p.y + h + pad * 2), _u32(imgui, C, "plot"))
    dl.add_rect(p, imgui.ImVec2(p.x + total_w, p.y + h + pad * 2), _u32(imgui, C, "border"))
    lit = int(level * n)
    for i in range(n):
        x = p.x + pad + i * (seg_w + gap)
        if i < 16:
            base, dim = "success", "success_dim"
        elif i < 20:
            base, dim = "warning", "warning_dim"
        else:
            base, dim = "danger", "danger_dim"
        dl.add_rect_filled(imgui.ImVec2(x, p.y + pad), imgui.ImVec2(x + seg_w, p.y + pad + h),
                           _u32(imgui, C, base if i < lit else dim))
    imgui.dummy(imgui.ImVec2(total_w, h + pad * 2))
def _measure_devices(imgui, C) -> None:
    """The microphone, the setup being measured, and mic calibration.

    No OUTPUT picker. Which speakers a sweep comes out of is the routing's answer and only the
    routing's: on a system with more than one output device -- this appliance drives its mains and
    its sub from two separate cards -- "the output device" is not a thing that exists. The picker
    that used to be here also drew from a different list than Routing does, so it offered
    `antinode_out`, missed one of the USB DACs, and named them differently: it read PortAudio's
    enumeration of THIS machine while the routing names cards on the machine that plays.
    """
    imgui.begin_group()
    _reset_text_base_offset(imgui)
    imgui.text_disabled("PLAYS OUT OF")
    eng = engine_routing(cached_ok=True)
    devs = []
    try:
        devs = list(eng.output_devices()) if eng is not None else []
    except Exception:
        devs = []
    if devs:
        for d in devs:
            n = len(eng.strips_for_device(d))
            imgui.text_colored(C("text"),
                               f"{eng.device_label(d)}  ({n} channel{'s' if n != 1 else ''})")
    else:
        imgui.text_colored(C("warning"), "no outputs assigned - set them up in Routing")
    imgui.text_disabled("set in the Routing tab")
    imgui.end_group()
    imgui.same_line()
    _, U.in_sel = _labeled_combo(imgui, "Input - measurement mic", U.in_sel, U.in_names, 256)
    imgui.same_line()
    imgui.begin_group()
    _reset_text_base_offset(imgui)
    # The speaker setup is chosen in Routing -- it defines the routing, so it belongs where the
    # routing is. What is shown here is the setup of the machine that will PLAY: U.layout follows
    # whichever instance the Routing tab has open, so this said "2.0" (the Mac's) while a 2.1
    # appliance was about to be measured, which is the one number a person checks before pressing
    # Measure.
    imgui.text_disabled("SPEAKER SETUP")
    from . import layouts
    eng = engine_routing(cached_ok=True)
    n_eng = None
    if eng is not None:
        try:
            n_eng = max((int(st.out) for st in eng.strips), default=-1) + 1
        except Exception:
            n_eng = None
    # `Layout.n_channels`, not `.channels` -- that is the ((label, role), ...) tuple, and int() of a
    # tuple is a TypeError that took the whole Measure tab down. Named layouts are matched to the
    # host's output count by their OWN accessor rather than by a field name guessed at.
    _lay = layouts.get(U.layout)
    lay_n = getattr(_lay, "n_channels", None) if _lay is not None else None
    if n_eng and lay_n is not None and int(lay_n) != int(n_eng):
        # The named layout on screen is not the one that will be measured: say the truth, which is
        # the channel count of the machine holding the speakers.
        host = layouts.infer(n_eng, False, None) if hasattr(layouts, "infer") else None
        named = layouts.get(host) if host else None
        imgui.text_colored(C("warning"),
                           f"{n_eng} outputs on the playback host"
                           + (f" ({named.title})" if named is not None else ""))
    else:
        imgui.text_colored(C("text"), _lay.title if _lay else f"custom, {n_eng or U.n_channels} ch")
    imgui.text_disabled("change in the Routing tab")
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    _reset_text_base_offset(imgui)
    imgui.text_disabled(" ")                     # spacer to align with the combos
    if _secondary(imgui, C, "Refresh"):
        U.refresh(rescan=True)
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    _reset_text_base_offset(imgui)
    imgui.text_disabled("INPUT LEVEL")
    imgui.dummy(imgui.ImVec2(0, 4))
    _vu(imgui, C, U.level)
    imgui.end_group()
    # mic calibration file
    global _cal_dialog
    imgui.text_disabled("MIC CALIBRATION FILE (UMIK-1 .txt)")
    imgui.set_next_item_width(460)
    _, U.cal_path = imgui.input_text("##cal", U.cal_path)
    imgui.same_line()
    if _secondary(imgui, C, "Browse..."):
        from imgui_bundle import portable_file_dialogs as pfd
        _cal_dialog = pfd.open_file("Select UMIK-1 calibration file", "",
                                    ["Calibration (*.txt)", "*.txt", "All files", "*"])
    if _cal_dialog is not None and _cal_dialog.ready():
        res = _cal_dialog.result()
        if res:
            # TAKE the file, do not remember where it was. A stored path is a reference to
            # something this app does not control: the file moves, Downloads is emptied, and the
            # calibration is silently gone -- which is worse than obviously gone, because every
            # measurement afterwards is a fine measurement of the microphone's own response and
            # nothing about it looks wrong. Reported 2026-09-06 as the cal path "gone blank".
            #
            # Adopting here rather than on every frame: this is the user picking a file, which is
            # an action. A copy made while drawing would be a write on render.
            from . import calibration as _cal
            try:
                U.cal_path = _cal.adopt(res[0])
                U.cal_note = ""
            except Exception as e:
                U.cal_path = res[0]      # keep what they chose, and say why it is not usable
                U.cal_note = str(e)
        _cal_dialog = None
    if U.cal_path:
        imgui.same_line()
        imgui.text_colored(C("success") if _cal_ok(U.cal_path) else C("danger"),
                           "loaded" if _cal_ok(U.cal_path) else "not found / invalid")
    if getattr(U, "cal_note", ""):
        imgui.text_colored(C("danger"), str(U.cal_note))
    # The remote arrangement lives in the Remote tab now -- host discovery, which instance is
    # the audio engine, and where the microphone is. Repeating those controls here is what
    # made the split setup read as scattered options instead of one arrangement; this is the
    # one line Measure needs, so the current setup is visible without being editable twice.
    imgui.spacing()
    if (U.remote_host or "").strip():
        who = "this computer" if not U.mic_on_player else "the same host"
        imgui.text_disabled(f"AUDIO ENGINE  {U.remote_host}    "
                            f"MICROPHONE  {who}    (switch in top-right bar)")
    else:
        imgui.text_disabled("Everything runs on this computer.  "
                            "Click the top-right host pill to connect a Raspberry Pi.")
def _position_map(imgui, C) -> None:
    coords = POS_TEMPLATES[U.n_plan]
    dl = imgui.get_window_draw_list()
    p = imgui.get_cursor_screen_pos()
    w = min(imgui.get_content_region_avail().x, 280.0)
    h = w * 0.62
    imgui.invisible_button("posmap", imgui.ImVec2(w, h))
    clicked = imgui.is_item_clicked()
    mp = imgui.get_io().mouse_pos
    dl.add_rect_filled(p, imgui.ImVec2(p.x + w, p.y + h), _u32(imgui, C, "plot"))
    dl.add_rect(p, imgui.ImVec2(p.x + w, p.y + h), _u32(imgui, C, "border"))
    for sx in (0.16, 0.84):                       # speakers along the top
        cx = p.x + sx * w
        dl.add_rect_filled(imgui.ImVec2(cx - 9, p.y + 5), imgui.ImVec2(cx + 9, p.y + 17),
                           _u32(imgui, C, "muted"))
    dl.add_text(imgui.ImVec2(p.x + 6, p.y + 20), _u32(imgui, C, "muted", 0.7), "speakers ^")
    # seating area + a 1 m scale bar, so the spacing reads as furniture not head wobble
    if U.n_plan > 1:
        s0 = imgui.ImVec2(p.x + 0.16 * w, p.y + 0.34 * h)
        s1 = imgui.ImVec2(p.x + 0.84 * w, p.y + 0.86 * h)
        dl.add_rect(s0, s1, _u32(imgui, C, "border_soft"), 6.0, 1.0)
        dl.add_text(imgui.ImVec2(s0.x + 4, s1.y - 15), _u32(imgui, C, "muted", 0.6), "seating")
        bx, by = p.x + 0.16 * w, p.y + h - 7
        dl.add_line(imgui.ImVec2(bx, by), imgui.ImVec2(bx + 0.34 * w, by),
                    _u32(imgui, C, "muted", 0.8), 1.5)
        dl.add_text(imgui.ImVec2(bx + 0.10 * w, by - 15), _u32(imgui, C, "muted", 0.8), "~1 m")
    best, bestd = None, 1e18
    for i, (nx, ny, _lbl, _hint) in enumerate(coords):
        cx, cy = p.x + nx * w, p.y + ny * h
        if clicked:
            d = (mp.x - cx) ** 2 + (mp.y - cy) ** 2
            if d < bestd:
                bestd, best = d, i
        captured = i in U.positions
        col = "success" if captured else "muted"
        dl.add_circle_filled(imgui.ImVec2(cx, cy), 15, _u32(imgui, C, col, 0.22))
        dl.add_circle(imgui.ImVec2(cx, cy), 15, _u32(imgui, C, col), 28, 2.0)
        if i == U.sel_pos:                        # selection ring
            dl.add_circle(imgui.ImVec2(cx, cy), 19, _u32(imgui, C, "accent"), 28, 2.5)
        dl.add_text(imgui.ImVec2(cx - 3.5, cy - 7), _u32(imgui, C, col), str(i + 1))
    # clicking a dot SELECTS it (does not capture); a button captures the selection
    if clicked and best is not None and bestd < 36 ** 2:
        U.sel_pos = best
def _wizard(imgui, C) -> None:
    _section(imgui, C, "Capture wizard")
    imgui.text_disabled("POSITIONS")
    imgui.same_line()
    for n in (1, 3, 5):
        if (_primary if U.n_plan == n else _secondary)(imgui, C, str(n) + "##np",
                                                       imgui.ImVec2(46, 0)):
            U.n_plan = n
        imgui.same_line()
    imgui.new_line()
    imgui.text_disabled("measure the seats people actually use - about 40 cm apart, "
                        "not small head movements")
    _position_map(imgui, C)
    if U.sel_pos >= U.n_plan:
        U.sel_pos = 0
    done = sum(1 for s in U.positions if s < U.n_plan)
    imgui.push_style_color(imgui.Col_.text, C("accent"))
    imgui.text(f"{done} / {U.n_plan} positions captured")
    imgui.pop_style_color()
    # what to do RIGHT NOW for the selected dot
    _nx, _ny, lbl, hint = POS_TEMPLATES[U.n_plan][U.sel_pos]
    imgui.text_colored(C("text"), f"{U.sel_pos + 1}. {lbl}")
    imgui.text_disabled(hint)
    verb = "Re-measure" if U.sel_pos in U.positions else "Capture"
    # BEGIN_DISABLED, not a grey label. Reported as "I tried pressing the calibration button in
    # the Mac UI, nothing happens": the button was fully clickable and only its TEXT was muted, so
    # the press landed, was discarded by `and not dis`, and produced no motion and no message. A
    # control that accepts a click and does nothing with it reads as a broken application, which is
    # a worse failure than one that plainly cannot be pressed -- and the reason was already written
    # underneath, where nobody looks after a button has apparently failed.
    dis = not _cal_ok(U.cal_path)
    imgui.begin_disabled(dis)
    if _primary(imgui, C, f"{verb} {lbl.lower()}", imgui.ImVec2(-1, 36)):
        _bg(_capture_worker, U.sel_pos)
    imgui.end_disabled()
    if dis:
        imgui.text_colored(C("warning"),
                           "no microphone calibration loaded -- nothing can be measured without "
                           "one. Browse... for the UMIK file above.")
    else:
        imgui.text_disabled("point the mic at the ceiling, at seated ear height, and keep "
                            "the room quiet while it sweeps")
    if U.n_plan == 1:
        imgui.text_colored(C("warning"), "one position: seat-variance weighting and stereo-bass "
                                         "LF mode control stay off (both need 3+)")
    imgui.spacing()
def _tab_measure(imgui, implot, C) -> None:
    _measure_devices(imgui, C)                   # devices/mic/cal live here now
    imgui.separator()
    imgui.spacing()
    if imgui.begin_child("m_left", imgui.ImVec2(300, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar):
        imgui.push_text_wrap_pos(0.0)            # wrap hint text at the panel edge
        _wizard(imgui, C)
        _section(imgui, C, "Measurement")
        _, U.duration = _knob(imgui, C, "##sweep", U.duration, 0.5, 8.0)
        imgui.same_line()
        imgui.begin_group()
        imgui.text_disabled("SWEEP LENGTH")
        imgui.text(f"{U.duration:.1f} s")
        from .gui_workers import mixed_sum_applies
        n_out = _engine_out_channels()
        applies = mixed_sum_applies(n_out)
        imgui.begin_disabled(not applies)
        _, U.measure_mixed = imgui.checkbox("Include L+R sum", U.measure_mixed)
        imgui.end_disabled()
        if not applies:
            imgui.text_disabled(f"{n_out} outputs: the L+R sum is a stereo-path check, and a "
                                f"summed pair is not a speaker - measuring the real ones only")
        _, U.level_match = imgui.checkbox("Match levels first", U.level_match)
        if imgui.is_item_hovered():
            imgui.set_tooltip(
                "Plays a short, quiet pink burst out of each speaker, trims the loud ones down to "
                "match, then re-measures to confirm the trims landed -- and only then sweeps.\n\n"
                "Channels on different amplifiers can differ by 8 dB or more, which makes the "
                "sweep unpleasantly loud out of the hot ones and measures every quieter one "
                "further into the noise. Split measurements only.")
        imgui.end_group()
        imgui.spacing()
        if _secondary(imgui, C, "Clear all positions", imgui.ImVec2(-1, 0)):
            U.positions.clear()
            U.fr, U.ba, U.etc = {}, {}, {}
            _autosave_positions()               # drops the hidden slot too
            U.status = "cleared"
        if U.busy and U.meas_monitor:
            imgui.spacing()
            imgui.progress_bar(U.meas_monitor.get("play_frac", 0.0),
                               imgui.ImVec2(-1, 16), "sweeping")
            pk = U.meas_monitor.get("in_peak", 0.0)
            pk_db = 20.0 * math.log10(pk + 1e-9)
            spl = pk_db + U.spl_ref
            if pk > 0.9:
                imgui.text_colored(C("danger"), f"MIC CLIPPING {pk_db:+.0f} dBFS - reduce gain")
            else:
                imgui.text_disabled(f"mic peak {pk_db:+.0f} dBFS  ~ {spl:.0f} dB SPL"
                                    + ("  ! quiet" if spl < 70 else ""))
            # Stopping a sweep used to mean quitting the app. It matters most on the Pi,
            # where a multi-position run across eight channels is minutes long -- and it
            # works there now because measurement is a job rather than a blocking POST.
            if U.meas_cancel:
                imgui.text_disabled("stopping...")
            elif _secondary(imgui, C, "Cancel sweep", imgui.ImVec2(-1, 0)):
                U.meas_cancel = True
                U.status = "cancelling the sweep..."
        imgui.spacing()
        if _secondary(imgui, C, "Test L"):
            _bg(_test_worker, 0)
        imgui.same_line()
        if _secondary(imgui, C, "Test R"):
            _bg(_test_worker, 1)
        imgui.set_next_item_width(120)
        _, U.spl_ref = imgui.input_float("SPL @ 0 dBFS", U.spl_ref, 0.0, 0.0, "%.0f dB")
        imgui.same_line()
        imgui.text_disabled("calibrate vs a meter")
        imgui.spacing()
        _refresh_store()
        _section(imgui, C, "Measurement set (save / load)")
        imgui.set_next_item_width(-1)
        _, U.meas_name = imgui.input_text("##mname", U.meas_name)
        if _primary(imgui, C, "Save measurement", imgui.ImVec2(-1, 0)):
            _bg(_save_measurement_worker)
        if U.positions and _secondary(imgui, C, "Create Profile from this ->##mtoprof", imgui.ImVec2(-1, 0)):
            U.prof_creating = True
            if not U.profile_name and U.meas_name:
                U.profile_name = U.meas_name
            U.tab = 1
        for name in U.store_meas:
            if _secondary(imgui, C, name + "##load",
                          imgui.ImVec2(imgui.get_content_region_avail().x - 44, 0)):
                _load_measurement(name)
            imgui.same_line()
            if _secondary(imgui, C, "x##dm" + name, imgui.ImVec2(34, 0)):
                _bg(_delete_measurement_worker, name)
        imgui.text_disabled("load an old measurement, then Profiles -> + New Profile to recompute")
        imgui.pop_text_wrap_pos()
    imgui.end_child()
    imgui.same_line()
    if imgui.begin_child("m_plot", imgui.ImVec2(0, 0)):
        _section(imgui, C, "Frequency response")
        imgui.text_disabled(f"{len([s for s in U.positions if s < U.n_plan] or U.positions)} "
                            f"position(s) averaged - {U.capture_count} sweeps captured this session")
        # Colour by POSITION, not by label. The old {"L","R","L+R"} map keyed on the
        # channel *names*, which the named-layout labels changed to "FL"/"FR"/... -- so every
        # series fell through to one accent colour and the whole plot went blue. Cycling a
        # fixed palette gives each channel its own colour whatever the layout calls it, with
        # a summed group (a label with "+") pinned to green so it always reads as the mix.
        series = []
        for i, (label, (xs, ys)) in enumerate(U.fr.items()):
            series.append((label, (xs, ys), _chan_color(i, label), 2.0))
        _styled_plot(implot, imgui, C, "##resp", imgui.ImVec2(-1, -1), series)
    imgui.end_child()
