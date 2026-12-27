"""The Routing tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations

import numpy as np
import re

from .gui_imgui import (  # shared helpers from gui_imgui, resolved at render time -- no cycle
    U, UI, _KNOB_SZ, _ROLE_HELP, _STRIP_W, _bg, _card_full, _card_short, _cards_worker, _center_next,
    _channel_device, _hw_apply_worker, _hw_input_name, _hw_load, _knob, _labeled_combo, _meter,
    _primary, _save_settings, _secondary, _section, _short_dev, _strip_head, _switch, _tport,
    _hw_tport, _bt_forget_worker, _bt_discoverable_worker,
    device_card_name, hw_channels, np, output_cards, re, time)


def _apply_layout(key: str) -> None:
    """Make the named setup the single source of truth for the settings it implies.

    One place, so the channel count, the sub channel and the bass-management default can
    never disagree with the layout -- which is the whole point of having named setups
    instead of three separate controls the user had to keep consistent by hand. Picking a
    setup also engages its routing for playback (see below): the user expects the routing
    they just selected to be what plays, not a stereo-fold fallback that ignores it.
    """
    from . import layouts
    # `U.layout` is the ENGINE's setup (see shown_layout). Writing it while configuring a
    # different instance is how the Pi's 7.1 reached the Mac, so it moves only when the instance
    # being configured IS the machine that plays.
    if (U.hw_host or "").strip() == (U.remote_host or "").strip():
        U.layout = key
    lay = layouts.get(key)
    if lay is None:                      # custom keeps whatever count the user sets
        return
    U.n_channels = lay.n_channels
    U.bass_enabled = lay.has_sub
    if lay.sub_channel is not None:
        U.sub_channel = lay.sub_channel
    # Rebuild the routing to match, immediately -- the user expects picking "2.1" to lay out
    # three strips there and then. This builds the routing for the instance being configured,
    # local OR remote: the speaker-setup picker lives in Routing precisely so you can set a
    # remote Pi's layout, and the change auto-persists to it. The device selection carries
    # across the rebuild, so choosing a layout does not wipe the capture/playback devices.
    prev = U.hw
    U.hw = layouts.to_hardware(key, fs=U.fs, crossover=U.crossover)
    if prev is not None:
        U.hw.capture_device = prev.capture_device
        U.hw.playback_device = prev.playback_device
    # Use it for playback. Picking a named setup is a statement of intent -- "play through
    # this" -- so engage the strips path rather than the legacy stereo-fold recipe, which
    # assumes a 2-channel source and mishandles a discrete 5.1's LFE. The strips compiler is
    # general across channel counts and folds in LF mode-nulling, so every named layout uses
    # its own routing.
    U.hw.enabled = True
    U.hw_dirty = True
    _save_settings()
def _hw_resize(outputs: int) -> None:
    """Grow or shrink the strip list to match the output count."""
    from .hardware import Send, Strip
    cfg = U.hw
    outputs = max(1, min(64, int(outputs)))
    cfg.outputs = outputs
    have = {st.out for st in cfg.strips}
    for i in range(outputs):
        if i not in have:
            # A new output starts routed from the input it lines up with, muted-by-nothing.
            # Silent-by-default would be safer but reads as broken, and the validator already
            # refuses an unrouted output.
            cfg.strips.append(Strip(out=i, sends=[Send(input=min(i, cfg.inputs - 1))]))
    cfg.strips = sorted([st for st in cfg.strips if st.out < outputs], key=lambda s: s.out)
def _biquad_mag_db(band, fs, w):
    """Magnitude response of one RBJ biquad, in dB, at angular frequencies `w` (rad/sample).

    The standard Audio-EQ cookbook coefficients. This is a preview for the editor -- the
    actual filtering is CamillaDSP's own Biquad, from the same formulae, so the curve shown
    is the curve applied.
    """
    import numpy as np
    f = float(band.freq)
    Q = max(1e-3, float(band.q))
    A = 10.0 ** (float(band.gain) / 40.0)
    w0 = 2.0 * np.pi * f / fs
    cw, sw = np.cos(w0), np.sin(w0)
    alpha = sw / (2.0 * Q)
    t = band.type
    if t == "Peaking":
        b0, b1, b2 = 1 + alpha * A, -2 * cw, 1 - alpha * A
        a0, a1, a2 = 1 + alpha / A, -2 * cw, 1 - alpha / A
    elif t == "Lowshelf":
        s2 = 2 * np.sqrt(A) * alpha
        b0 = A * ((A + 1) - (A - 1) * cw + s2)
        b1 = 2 * A * ((A - 1) - (A + 1) * cw)
        b2 = A * ((A + 1) - (A - 1) * cw - s2)
        a0 = (A + 1) + (A - 1) * cw + s2
        a1 = -2 * ((A - 1) + (A + 1) * cw)
        a2 = (A + 1) + (A - 1) * cw - s2
    elif t == "Highshelf":
        s2 = 2 * np.sqrt(A) * alpha
        b0 = A * ((A + 1) + (A - 1) * cw + s2)
        b1 = -2 * A * ((A - 1) + (A + 1) * cw)
        b2 = A * ((A + 1) + (A - 1) * cw - s2)
        a0 = (A + 1) - (A - 1) * cw + s2
        a1 = 2 * ((A - 1) - (A + 1) * cw)
        a2 = (A + 1) - (A - 1) * cw - s2
    elif t == "Notch":
        b0, b1, b2 = 1, -2 * cw, 1
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    elif t == "Highpass":
        b0, b1, b2 = (1 + cw) / 2, -(1 + cw), (1 + cw) / 2
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    elif t == "Lowpass":
        b0, b1, b2 = (1 - cw) / 2, 1 - cw, (1 - cw) / 2
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    else:
        return np.zeros_like(w)
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    h = (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)
    return 20.0 * np.log10(np.maximum(np.abs(h), 1e-9))
def _peq_total_db(bands, fs, freqs):
    """Summed dB response of every enabled band, on a frequency grid."""
    import numpy as np
    w = 2.0 * np.pi * np.asarray(freqs, dtype=float) / fs
    total = np.zeros_like(w)
    for b in bands:
        if b.enabled:
            total += _biquad_mag_db(b, fs, w)
    return total
def _toggle(imgui, C, label, on, w=-1.0, on_col="success") -> tuple:
    """A latching button that looks pressed when on. Returns (clicked, state)."""
    imgui.push_style_color(imgui.Col_.button, C(on_col) if on else C("panel"))
    imgui.push_style_color(imgui.Col_.text, C("ink") if on else C("muted"))
    clicked = imgui.button(label, imgui.ImVec2(w, 20))
    imgui.pop_style_color(2)
    return clicked, (not on) if clicked else on
def _capture_source_options(capture_device: str):
    """(options, current) for the capture card's input selector, cached per device.

    Asked of the machine that OWNS the card, which is not necessarily this one -- the appliance's
    inputs are not visible from a laptop. Cached because this shells out to amixer and the routing
    panel renders every frame.
    """
    if not capture_device:
        return ([], "")
    cache = getattr(_capture_source_options, "_cache", None)
    if cache is None:
        cache = _capture_source_options._cache = {}
    hit = cache.get(capture_device)
    # An EMPTY answer is not cached the same way as a real one. "This card has no selector" and
    # "nobody could be asked just then" look identical here, and the second happens easily: the
    # Routing tab may be showing this Mac's own config, where there is no amixer at all, or the
    # appliance may not have answered yet. Caching that permanently means the picker never appears
    # again for that device even after the tab is pointed at the machine that owns the card.
    if hit is not None and (hit[1][0] or time.time() - hit[0] < 5.0):
        return hit[1]
    got = ([], "")
    try:
        from .gui_core import HW_RT        # the runtime whose ROUTING is being edited
        rt = HW_RT()
        got = rt.capture_sources(capture_device) if hasattr(rt, "capture_sources") else ([], "")
    except Exception:
        got = ([], "")
    cache[capture_device] = (time.time(), got)
    return got


def shown_layout(cfg) -> str:
    """The layout key describing `cfg` -- the routing ON SCREEN, whoever's machine it belongs to.

    The Routing tab used `U.layout`, which by design follows the ENGINE: `_adopt_engine_layout`
    keeps it pointed at the machine that plays, because Measure and Playback both want the setup
    of the speakers being driven. Routing configures a DIFFERENT instance -- that is what the
    CONFIGURING picker at the top of this tab is for -- so reading the engine's layout there put
    two machines behind one variable.

    Reported as "when Mac is selected, the new 7.1 settings have spilled to the Mac side even
    though these should be entirely separate settings domains": with the Pi as the engine and the
    Mac being configured, the setup combo read 7.1 from the Pi and `_hw_autoshape` grew the Mac's
    routing to match.

    Derived from the config rather than remembered, so it cannot drift from what is drawn below
    it -- the same rule the appliance's own state follows: the model owns it, the UI reflects it.
    """
    from . import layouts as _lay
    if cfg is None:
        return U.layout
    sub = next((int(st.out) for st in getattr(cfg, "strips", []) if st.role == "sub"), None)
    return _lay.infer(len(getattr(cfg, "strips", []) or []), sub is not None,
                      2 if sub is None else sub)


def select_stored(devs: list, labels: list, stored: str, ident) -> tuple:
    """(devs, labels, index) with `stored` SELECTED -- listed explicitly when it is not offered.

    The picker stores a device string, not an index, so the stored value can name something this
    machine's scan does not list: a cable behind a receiver that is not running, a card that was
    unplugged, or -- the case that produced this -- an address written before `stable_device` kept
    its subdevice, which no longer matches any entry.

    It used to fall back to index 0. Reported as "when I choose the Antinode pi it still shows the
    hifiberry as the source, and input graphs that list the hifiberry channels show input volume
    levels for a device that's most definitely not playing anything": index 0 on that appliance is
    the eight-channel DAC8x, so an unresolvable capture displayed as the DAC and drew eight meters
    for it.

    Showing the wrong device is worse than showing an unknown one, because the combo writes what it
    is showing on the next edit -- a view that substitutes silently is a repointed programme input
    waiting to happen. So an unlisted value gets an entry saying so, exactly as the CONFIGURING
    combo does for a host the scan did not find.
    """
    i = next((n for n, d in enumerate(devs) if ident(d) == stored), -1)
    if i >= 0:
        return devs, labels, i
    if not (stored or "").strip():
        return devs, labels, 0
    return (devs + [{"name": stored, "in": 0, "out": 0}],
            labels + [f"{stored}  -  not offered by this machine"],
            len(devs))


def _patchbay_panel(imgui, C, cfg, t, col_h: float) -> None:
    """Clean horizontal patchbay replacing the cramped vertical mixer strips.

    Top: live hardware input strip (IN 0..N-1 with live levels).
    Body: one horizontal row per logical speaker with inline Input Send chips (+ Input),
    Output DAC channel picker, Filter/PEQ button, Trim (dB), Delay (ms), Test, and Remove (x).
    """
    from .hardware import Send, Strip

    imgui.begin_child("##mixer", imgui.ImVec2(0, col_h), True,
                      imgui.WindowFlags_.always_vertical_scrollbar)
    # 1. Live Hardware Inputs strip (with Port 1 L .. Port 4 R physical jack labels for 8-ch cards)
    in_lvls = list(getattr(t, "capture_rms", None) or [])
    imgui.text_colored(C("accent"), f"HARDWARE INPUTS ({cfg.inputs} ch)")
    for i in range(cfg.inputs):
        if i > 0 and i % 8 != 0:
            imgui.same_line(0.0, 8.0)
        lbl = cfg.input_label(i) if hasattr(cfg, "input_label") else f"IN {i}"
        port_s = f"P{i // 2 + 1}{'L' if i % 2 == 0 else 'R'}"
        lv = in_lvls[i] if i < len(in_lvls) else -100.0
        active = lv > -65.0
        txt = f"{port_s} IN{i} {lbl}: {lv:.0f} dB" if active else f"{port_s} IN{i} {lbl}"
        imgui.text_colored(C("success") if active else C("muted"), f"[{txt}]")
    imgui.spacing()
    imgui.separator()
    imgui.spacing()

    # 2. Logical Channel Patchbay header + Add Speaker button
    imgui.text_colored(C("accent"), f"LOGICAL CHANNELS ({len(cfg.strips)} speakers)")
    imgui.same_line(260.0)
    if _secondary(imgui, C, "+ Add Logical Channel##addstrip", imgui.ImVec2(180, 24)):
        next_out = max((st.out for st in cfg.strips), default=-1) + 1
        devs = cfg.output_devices()
        dev = devs[0] if devs else (cfg.playback_device or "")
        cfg.strips.append(Strip(out=next_out, name=f"CH {next_out + 1}",
                                sends=[Send(input=min(next_out, max(0, cfg.inputs - 1)))],
                                device=dev, device_channel=next_out))
        cfg.outputs = max(cfg.outputs, next_out + 1)
        U.hw_dirty = True
    imgui.spacing()

    # Build list of selectable output hardware channels across enabled cards
    hw_opts = [("", 0, "(unassigned)")]
    cards = (U.cards or {}).get("cards") or []
    enabled_devs = [d for d, on in (cfg.device_use or {}).items() if on]
    if not enabled_devs:
        enabled_devs = cfg.output_devices() or ([cfg.playback_device] if cfg.playback_device else [])
    for d_id in enabled_devs:
        width = next((int(c.get("out") or 0) for c in cards if c.get("id") == d_id), 0)
        width = max(width, 8 if "hifiberry" in d_id.lower() else 2)
        short = cfg.device_label(d_id)
        for ch_i in range(width):
            port_s = f"Port {ch_i // 2 + 1} {'L' if ch_i % 2 == 0 else 'R'}"
            lbl_out = f"{port_s} (ch {ch_i})" if len(enabled_devs) == 1 else f"{short} {port_s}"
            hw_opts.append((d_id, ch_i, lbl_out))

    in_names = [f"P{i // 2 + 1}{'L' if i % 2 == 0 else 'R'} IN {i} ({cfg.input_label(i) if hasattr(cfg, 'input_label') else i})"
                for i in range(max(1, cfg.inputs))]

    # 3. One clean row per logical speaker strip
    to_remove = None
    for idx, st in enumerate(sorted(cfg.strips, key=lambda x: x.out)):
        imgui.push_id(f"pbrow_{st.out}_{idx}")
        # Speaker name + role
        role_s = getattr(st, "role", "main") or "main"
        nm_s = st.name or f"Ch {st.out + 1}"
        imgui.text_colored(C("text"), f"{nm_s} ({role_s})")

        # Input Send chips (click to inspect/edit gain/invert/remove) + "+ Input" picker
        imgui.same_line(130.0)
        rem_send = None
        for si, s in enumerate(st.sends):
            ilbl = cfg.input_label(s.input) if hasattr(cfg, "input_label") else str(s.input)
            g_str = f" {s.gain_db:+.0f}dB" if abs(float(s.gain_db)) > 0.05 else ""
            inv_str = " inv" if getattr(s, "invert", False) else ""
            chip_lbl = f"IN {s.input} {ilbl}{g_str}{inv_str}##ed{si}"
            if _secondary(imgui, C, chip_lbl, imgui.ImVec2(0, 22)):
                imgui.open_popup(f"##sedit_{si}")
            if imgui.begin_popup(f"##sedit_{si}"):
                imgui.text_colored(C("accent"), f"IN {s.input} ({ilbl}) -> {nm_s}")
                imgui.separator()
                imgui.set_next_item_width(120.0)
                sg_ch, s.gain_db = imgui.input_float("Gain dB##sg", float(s.gain_db), 0.5, 1.0, "%.1f")
                if sg_ch:
                    s.gain_db = max(-24.0, min(12.0, float(s.gain_db)))
                    U.hw_dirty = True
                inv_ch, s.invert = imgui.checkbox("Invert polarity##sinv", bool(getattr(s, "invert", False)))
                if inv_ch:
                    U.hw_dirty = True
                imgui.spacing()
                if _secondary(imgui, C, "Remove send##srem", imgui.ImVec2(120, 22)):
                    rem_send = si
                    imgui.close_current_popup()
                imgui.end_popup()
            imgui.same_line(0.0, 4.0)
        if rem_send is not None:
            st.sends.pop(rem_send)
            U.hw_dirty = True
        imgui.set_next_item_width(115.0)
        ach, apick = imgui.combo("##addin", 0, ["+ Input"] + in_names)
        if ach and apick > 0:
            in_ch = apick - 1
            if not any(s.input == in_ch for s in st.sends):
                def_g = 10.0 if (role_s == "sub" and in_ch == 3) else (-6.0 if role_s == "sub" else 0.0)
                st.sends.append(Send(input=in_ch, gain_db=def_g))
                U.hw_dirty = True

        # Output DAC + Filter/PEQ + Trim + Delay + Test + Remove:
        # On full-width patchbay, keep 1-2 send rows on ONE clean horizontal line;
        # wrap multi-send rows (like a bass-managed sub) cleanly onto a second line.
        cur_dev, cur_ch = cfg.resolved_output(st)
        cur_oi = next((i for i, (d, c, _l) in enumerate(hw_opts) if d == cur_dev and c == cur_ch), 0)
        if len(st.sends) <= 2:
            imgui.same_line(520.0)
            imgui.text_disabled("Out:")
        else:
            imgui.text_disabled("            Out:")
        imgui.same_line()
        imgui.set_next_item_width(175.0)
        och, opick = imgui.combo("##outdac", cur_oi, [lbl for _d, _c, lbl in hw_opts])
        if och and 0 <= opick < len(hw_opts):
            st.device, st.device_channel = hw_opts[opick][0], hw_opts[opick][1]
            U.hw_dirty = True

        # Filter / PEQ button
        imgui.same_line()
        flt = (f"LP {st.lowpass.freq:.0f}Hz" if st.lowpass else
               f"HP {st.highpass.freq:.0f}Hz" if st.highpass else "Full")
        if _secondary(imgui, C, f"{flt}##flt", imgui.ImVec2(82, 24)):
            U.hw_edit = st.out
        # Trim (dB)
        imgui.same_line()
        imgui.set_next_item_width(68.0)
        tch, st.gain_db = imgui.input_float("dB##tr", float(st.gain_db), 0.0, 0.0, "%.1f")
        if tch:
            st.gain_db = max(-24.0, min(12.0, float(st.gain_db)))
            U.hw_dirty = True
        # Delay (ms)
        imgui.same_line()
        imgui.set_next_item_width(68.0)
        dch, st.delay_ms = imgui.input_float("ms##dl", float(st.delay_ms), 0.0, 0.0, "%.2f")
        if dch:
            st.delay_ms = max(0.0, min(50.0, float(st.delay_ms)))
            U.hw_dirty = True
        # Test tone
        imgui.same_line()
        if _secondary(imgui, C, "Test##tst", imgui.ImVec2(50, 24)):
            from .gui_workers import _test_worker
            _bg(_test_worker, st.out)
        # Remove logical channel
        if len(cfg.strips) > 1:
            imgui.same_line()
            if _secondary(imgui, C, "x##rmst", imgui.ImVec2(26, 24)):
                to_remove = st
        imgui.pop_id()
        imgui.separator()

    if to_remove is not None:
        was_c = (to_remove.name or "").upper() in ("C", "FC", "CENTER", "CENTRE")
        cfg.strips = [s for s in cfg.strips if s is not to_remove]
        cfg.outputs = len(cfg.strips)
        if was_c:
            # Removing physical C -> auto-route IN 2 (C) to FL + FR at -3 dB (Phantom Center)
            ci_c = cfg.input_channel_for("C")
            if ci_c is not None:
                cfg.mix_input_into_fronts(ci_c)
        U.hw_dirty = True

    imgui.end_child()


def _tab_routing(imgui, implot, C) -> None:
    """The mixer: a fixed-width options panel on the left, the channel strips on the right.

    The strips are laid out the way audio hardware is, because that is what it is: input
    strips then output strips, every strip the same height, so you read the mixer by scanning
    across at one height -- anything that would make a strip taller (a routing choice, a PEQ
    editor) is a popup or a floating window, never inline. The setup controls (instance,
    speaker setup, devices, output cards) live in the side panel rather than stacked above,
    so adding an option scrolls the panel, never shortens the channels.
    """
    _hw_load()
    if U.hw is None:                     # a remote fetch is in flight (async, off the UI thread)
        _section(imgui, C, "Routing")
        imgui.text_disabled(f"loading routing from {(U.hw_host or 'this computer').strip()}...")
        return
    cfg = U.hw
    cfg.normalise()      # a role changed anywhere must not leave a shaker in the sweep set
    _hw_autodetect()

    _section(imgui, C, "Routing")
    avail = imgui.get_content_region_avail()
    top_h = 152.0
    left_w = max(420.0, (avail.x - 12.0) * 0.50)

    # ---- Top-left card: Speaker Setup pills, LR4 Crossover, Phantom Center ----
    imgui.begin_child("##routeopts", imgui.ImVec2(left_w, top_h), True)
    cur_hw = (U.hw_host or "").strip()
    imgui.text_disabled(f"CONFIGURING: {cur_hw or 'this computer'}")
    _why = cfg.why_not_configured()
    imgui.same_line(max(240.0, left_w - 150.0))
    if _why:
        imgui.text_colored(C("warning"), "Routing incomplete")
        if imgui.is_item_hovered():
            imgui.set_tooltip(_why)
    else:
        imgui.text_colored(C("success"), "Routing ready")
    imgui.spacing()

    from . import layouts as _lay
    imgui.text_disabled("SPEAKER SETUP")
    lkeys = _lay.keys() + [_lay.CUSTOM]
    shown = shown_layout(U.hw)
    pill_lbls = {"2.0": "2.0", "2.1": "2.1", "5.1": "5.1", "7.1": "7.1", _lay.CUSTOM: "Custom"}
    for idx_l, lk in enumerate(lkeys):
        if idx_l > 0:
            imgui.same_line(0.0, 5.0)
        lbl_p = pill_lbls.get(lk, lk)
        pw = 62.0 if lk == _lay.CUSTOM else 48.0
        if (_primary if shown == lk else _secondary)(imgui, C, f"{lbl_p}##lp_{lk}", imgui.ImVec2(pw, 26)):
            U.layout_chosen = True
            _apply_layout(lk)
    if shown == _lay.CUSTOM:
        imgui.same_line(0.0, 6.0)
        imgui.set_next_item_width(42)
        nch, U.n_channels = imgui.input_int("ch##rch", U.n_channels, 0, 0)
        if nch:
            U.n_channels = max(1, min(64, U.n_channels))
    imgui.spacing()

    if any(st.role == "sub" for st in cfg.strips):
        imgui.text_disabled("LR4 Crossover:")
        imgui.same_line()
        imgui.set_next_item_width(140.0)
        xchg, U.crossover = imgui.slider_float("##rxo", float(U.crossover), 40.0, 150.0, "%.0f Hz")
        if xchg:
            for st in cfg.strips:
                if st.lowpass is not None:
                    st.lowpass.freq = float(U.crossover)
                if st.highpass is not None:
                    st.highpass.freq = float(U.crossover)
            U.hw_dirty = True

    fl = cfg.strip(0)
    fr = cfg.strip(1)
    has_c_strip = any(st.out not in (0, 1) and any(s.input == 2 for s in st.sends)
                      and getattr(st, "role", "") != "sub" for st in cfg.strips)
    if cfg.inputs >= 3 and fl is not None and fr is not None and not has_c_strip:
        if any(st.role == "sub" for st in cfg.strips):
            imgui.same_line(0.0, 18.0)
        ph_on = any(s.input == 2 for s in fl.sends) and any(s.input == 2 for s in fr.sends)
        ph_chg, ph_new = _switch(imgui, C, "Phantom Center (IN 2 -> FL+FR)", ph_on)
        if ph_chg:
            from .hardware import Send
            for st_lr in (fl, fr):
                st_lr.sends = [s for s in st_lr.sends if s.input != 2]
                if ph_new:
                    st_lr.sends.append(Send(2, -3.0))
            U.hw_dirty = True
    imgui.end_child()

    # ---- Top-right card: Capture Device, Program Format, Output Devices & Actions ----
    imgui.same_line(0.0, 12.0)
    imgui.begin_child("##routeio", imgui.ImVec2(0, top_h), True)

    def _in_label(d):
        src = d.get("source_label")
        if src:
            return f"{src}  ->  {d['name']}"
        card = device_card_name(d.get("name", ""), cfg)
        if card and card not in d["name"]:
            return f"{card}  ({d['in']} ch)  -  {d['name']}"
        return f"{d['name']}  ({d['in']} ch)"

    hw_devs = U.hw_devices or []
    in_devs = [d for d in hw_devs if d["in"] > 0]
    in_labels = [_in_label(d) for d in in_devs]

    def _cap_id(d):
        return d.get("source_device") or d.get("name", "")

    in_devs, in_labels, in_idx = select_stored(in_devs, in_labels, cfg.capture_device, _cap_id)
    imgui.text_disabled("CAPTURE INPUT")
    imgui.same_line(146.0)
    imgui.set_next_item_width(-1)
    ci, in_idx = imgui.combo("##capdev", in_idx, in_labels or ["(scanning...)"])
    if ci and in_devs:
        cfg.capture_device = _cap_id(in_devs[min(in_idx, len(in_devs) - 1)])
        cfg.capture_source = ""
        U.hw_dirty = True

    ifmt = _lay.input_format_titles()
    ikeys = [k for k, _t in ifmt]
    cur_if = cfg.input_format or _lay.infer_input_format(cfg.inputs)
    ii = ikeys.index(cur_if) if cur_if in ikeys else len(ikeys) - 1
    imgui.text_disabled("PROGRAM FORMAT")
    imgui.same_line(146.0)
    imgui.set_next_item_width(-1)
    ich, ii = imgui.combo("##rinfmt", ii, [t for _k, t in ifmt])
    if ich:
        cfg.assign_input_preset(ikeys[ii])
        U.hw_dirty = True

    layout_owns = shown in _lay.keys()
    if ci and not layout_owns:
        _hw_autodetect(force=True)

    imgui.spacing()
    # Quick action row
    if any(st.role == "sub" for st in cfg.strips):
        if _secondary(imgui, C, "Bass -> Sub##bm", imgui.ImVec2(98, 26)):
            U.hw_note = cfg.bass_manage_sub(crossover=U.crossover)
            U.hw_dirty = True
        imgui.same_line(0.0, 6.0)
    ci_c = cfg.input_channel_for("C")
    if ci_c is not None and cfg.front_strips():
        if _secondary(imgui, C, "Mix C -> L/R##mixc", imgui.ImVec2(102, 26)):
            U.hw_dirty = bool(cfg.mix_input_into_fronts(ci_c)) or U.hw_dirty
        imgui.same_line(0.0, 6.0)
    if _secondary(imgui, C, "Output devices & sources...##odevs", imgui.ImVec2(192, 26)):
        imgui.open_popup("##hw_devs_pop")
    imgui.same_line(0.0, 6.0)
    if _secondary(imgui, C, "Align delays...##aldel", imgui.ImVec2(114, 26)):
        U.sync_open = True
        U.sync_result = None
        U.sync_msg = ""

    # Output devices & capture socket popup (keeps top bar sleek, full hardware control 1 click away)
    if imgui.begin_popup("##hw_devs_pop"):
        imgui.begin_child("##hw_devs_inner", imgui.ImVec2(480, 380), False)
        imgui.push_text_wrap_pos(0.0)
        opts, live = _capture_source_options(cfg.capture_device)
        if opts:
            labels = ["(leave as the card is set)"] + list(opts)
            cur = labels.index(cfg.capture_source) if cfg.capture_source in labels else 0
            cs, pick = _labeled_combo(imgui, "Capture input on that card", cur, labels, -1)
            if cs:
                cfg.capture_source = "" if pick == 0 else labels[pick]
                U.hw_dirty = True
            if live:
                imgui.text_disabled(f"     the card is on '{live}' right now")
        _sources_panel(imgui, C)
        _output_devices(imgui, C)
        if _secondary(imgui, C, "Match devices##matchpop", imgui.ImVec2(130, 26)):
            _hw_autodetect(force=True)
        imgui.pop_text_wrap_pos()
        imgui.end_child()
        imgui.end_popup()

    devs_used = cfg.output_devices()
    out_summary = ", ".join(f"{cfg.device_label(d)} ({len(cfg.strips_for_device(d))}ch)"
                            for d in devs_used) if devs_used else "no output assigned"
    imgui.text_disabled(f"Outputs: {out_summary}  |  {cfg.inputs} in / {cfg.outputs} out")
    imgui.end_child()

    imgui.spacing()
    # ---- Full-width Patchbay below ----
    t = _hw_tport()
    col_h = max(220.0, avail.y - top_h - 110.0)
    _patchbay_panel(imgui, C, cfg, t, col_h)

    # Floating filter/PEQ detail editor
    _editor_window(imgui, implot, C, cfg)

    problems = cfg.problems()
    if problems:
        imgui.push_text_wrap_pos(0.0)
        for pr in problems[:6]:
            imgui.text_colored(C("danger"), f"- {pr}")
        imgui.pop_text_wrap_pos()
    else:
        imgui.text_colored(C("success"),
                           f"valid - {len(cfg.measured_outputs())} measured, "
                           f"{len(cfg.corrected_outputs())} corrected")
    for w in cfg.warnings()[:4]:
        imgui.text_colored(C("warning"), f"- {w}")

    # Bottom action bar: explicit Save & Apply / Discard + Reload
    if U.hw_dirty:
        if not problems and not U.busy:
            if _primary(imgui, C, "Save & Apply##hwapply", imgui.ImVec2(140, 28)):
                _bg(_hw_apply_worker)
            imgui.same_line()
        if _secondary(imgui, C, "Discard changes##hwdisc", imgui.ImVec2(140, 28)):
            _hw_load(force=True)
            U.hw_dirty = False
        imgui.same_line()
    if _secondary(imgui, C, "Reload", imgui.ImVec2(82, 26)):
        _hw_load(force=True)
        U.hw_dirty = False
    imgui.same_line(0.0, 12.0)
    if U.hw_note and "could not" in U.hw_note:
        imgui.text_colored(C("danger"), U.hw_note)
    elif U.hw_dirty and problems:
        imgui.text_colored(C("danger"), "NOT saved - fix the problem(s) above first")
    elif U.hw_dirty:
        imgui.text_colored(C("warning"), "Unsaved changes - click Save & Apply to push to appliance")
    else:
        imgui.text_disabled("saved")
    if getattr(U, "sync_open", False):
        from .gui_feat_remote import _sync_modal
        _sync_modal(imgui, C)
def _multi_device_target() -> bool:
    """Can the instance being configured drive SEVERAL sound cards at once?

    Only on Linux. Each extra card is an extra clock and therefore an extra CamillaDSP engine, and
    what makes that survivable here is the loopback tee plus a per-card engine group -- Linux-only
    machinery. On macOS and Windows an output is one device, so the panel offers one picker rather
    than a column of ticks that could only ever have one ticked. The flag comes from the TARGET
    (`cards().multi_device` is the remote's own IS_LINUX), not from whatever runs the GUI: a Mac
    configuring the Pi still gets the Pi's UI.

    Unknown -- the card scan has not arrived or failed -- reads as single-device, because offering
    a column of ticks for cards we could not enumerate is the more misleading of the two guesses.
    """
    return bool((U.cards or {}).get("multi_device"))


def _one_device(imgui, C, cfg, playable) -> None:
    """One output device, chosen from a list. macOS and Windows.

    The per-channel pickers read the same patchbay either way; all this does is make sure exactly
    one device is ticked, so the strips below offer that device's channels and nothing else. Any
    strip already pointing somewhere else follows the move -- keeping its channel where the new
    device is wide enough and losing it where it is not -- because a picker that silently unassigns
    every output is a worse answer than one that says which channels it could not keep.
    """
    ids = [c["id"] for c in playable]
    cur = next((d for d in cfg.output_devices() if d in ids), "")
    labels = ["(none -- nothing will play)"] + [
        f"{_card_full(c.get('name') or c['id'])}  ({c.get('out', 0)} ch)" for c in playable]
    idx = ids.index(cur) + 1 if cur in ids else 0
    ch, idx = _labeled_combo(imgui, "Output device", idx, labels, -1)
    if ch:
        chosen = ids[idx - 1] if idx > 0 else ""
        cfg.device_use = {i: (i == chosen) for i in ids}
        width = next((int(c.get("out", 0) or 0) for c in playable if c["id"] == chosen), 0)
        for st in cfg.strips:
            dev, hwch = cfg.resolved_output(st)
            if not dev:
                continue
            st.device = chosen if hwch < width else ""
            st.device_channel = hwch if hwch < width else 0
        U.hw_dirty = True
    imgui.text_disabled("then pick its channels on the output strips")
    if len(playable) > 1:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled(
            "One device at a time here: splitting a routing across two sound cards needs a separate "
            "engine per card to hold each one's clock, which this build only does on Linux. To use "
            "more channels than one device has, make an Aggregate Device (macOS: Audio MIDI Setup) "
            "and pick that.")
        imgui.pop_text_wrap_pos()
    imgui.spacing()


def _output_devices(imgui, C) -> None:
    """The OUTPUT DEVICES panel: name each card, and see what the routing does with it.

    Cards are never combined into one ALSA `type multi` device. That was tried and removed: the
    merge had no inter-card clock compensation, so two cards drifted apart until one xrun'd
    (audible on a sub crossover within a session), and it added a second way to describe a
    routing that the per-strip patchbay already described better. Every card a strip points at
    becomes its OWN CamillaDSP engine, each disciplining its own DAC -- so the job here is to
    make the cards identifiable and show the resulting wiring. The per-channel assignment itself
    lives on each output strip.
    """
    cfg = U.hw
    # No fold. It was one while a device picker above it looked like the real control and this was
    # the advanced alternative; now it IS the control -- the only place that says where sound goes
    # -- so hiding it behind a twisty only makes the first run harder.
    if cfg is None:
        return
    imgui.spacing()
    imgui.text_disabled("OUTPUT DEVICES")
    imgui.indent(12.0)
    imgui.push_text_wrap_pos(0.0)
    if U.cards is None and not (U.hw_devices or []):
        if _secondary(imgui, C, "Scan sound cards", imgui.ImVec2(-1, 24)):
            _bg(_cards_worker)
        imgui.text_disabled("lists the output devices of the instance selected above")
        imgui.pop_text_wrap_pos()
        imgui.unindent(12.0)
        imgui.spacing()
        return

    if _secondary(imgui, C, "Re-scan##devrescan", imgui.ImVec2(-1, 22)):
        _bg(_cards_worker)

    playable = output_cards(cfg)
    if not playable and U.cards is None:
        # Nothing scanned yet. Saying "no cards" here would be a claim we cannot support, and the
        # device the routing is already using would look as though it had gone away.
        imgui.text_colored(C("warning"), "  reading this instance's sound cards...")
        if _secondary(imgui, C, "Scan now##devrescan2", imgui.ImVec2(-1, 22)):
            _bg(_cards_worker)
    elif not playable:
        imgui.text_disabled("  no playback-capable cards reported")
    elif not _multi_device_target():
        _one_device(imgui, C, cfg, playable)
        playable = []
    else:
        imgui.text_disabled("name each card, then pick its channels on the output strips")
    for c in playable:
        cid = c["id"]
        hw_name = str(c.get("name", ""))
        # Whether this card is a place to connect a speaker at all. Only ticked cards reach the
        # per-channel pickers, which keeps the loopback the program arrives on and idle HDMI
        # endpoints out of a list whose useful entries are the two wired DACs. Defaults per kind:
        # on for real sound cards, off for virtual ones.
        # A card reads as a HEADLINE and then its details. The headline is the hardware's OWN name,
        # because that is what identifies which box on the shelf this row is about -- you scan for
        # the device you recognise, then see what you have called it. The row used to lead with the
        # checkbox, which put the control ahead of the thing it controls.
        # Minus the bus suffix: "Feixiang USB HIFI Audio at usb-xhci-hcd.1-2, high speed" was
        # truncated to "...at usb-xh...", so the identifying half was cut to make room for where
        # the thing happens to be plugged in. The full string is still on hover.
        head = _card_full(hw_name) or cid
        imgui.text(head if len(head) <= 34 else head[:33] + "...")
        if imgui.is_item_hovered():
            imgui.set_tooltip(hw_name or cid)
        imgui.indent(12.0)
        # YOUR name for it, prefilled from the hardware. This is the one used in the per-channel
        # pickers, where a rack of identical USB DACs is otherwise indistinguishable. device_label
        # resolves either id form, so a name set against "Audio" is still found as "hw:Audio".
        cur = cfg.device_label(cid, _card_full(hw_name) or cid)
        imgui.set_next_item_width(-1)
        changed, val = imgui.input_text(f"##devname{cid}", cur)
        if changed:
            cfg.device_names[cid] = val
            U.hw_dirty = True
        imgui.text_disabled(f"{c.get('out', 0)} out / {c.get('in', 0)} in")
        # ...and last the control. Only ticked cards reach the per-channel pickers, which keeps the
        # loopback the program arrives on and idle HDMI endpoints out of a list whose useful entries
        # are the DACs actually wired to speakers.
        use = cfg.use_output(cid, hw_name)
        ch_use, use2 = imgui.checkbox(f"use for output##devuse{cid}", use)
        if ch_use:
            cfg.device_use[cid] = bool(use2)
            U.hw_dirty = True
        imgui.unindent(12.0)
        imgui.spacing()

    # The derived wiring: which cards the routing actually drives, and therefore how many engines
    # run. One card is one engine however many channels it has; each extra card is an extra engine
    # precisely because it is an extra clock.
    devs = cfg.output_devices()
    if devs:
        imgui.spacing()
        imgui.text_disabled("THIS ROUTING DRIVES")
        for i, d in enumerate(devs):
            used = [s for s in cfg.strips if cfg.resolved_output(s)[0] == d]
            names = ", ".join(s.label() for s in sorted(used, key=lambda s: cfg.resolved_output(s)[1]))
            imgui.text_disabled(f"  {cfg.device_label(d)}:  {names}")
        imgui.text_disabled(f"  -> {len(devs)} engine" + ("s" if len(devs) != 1 else "")
                            + ", one per card, each on its own clock")
    imgui.pop_text_wrap_pos()
    if U.cards_msg:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("danger") if ("could not" in U.cards_msg
                                           or "failed" in U.cards_msg) else C("success"),
                           U.cards_msg)
        imgui.pop_text_wrap_pos()
    imgui.unindent(12.0)
    imgui.spacing()



def _hw_autodetect(force: bool = False) -> None:
    """Size the routing from the selected devices rather than asking the user to count.

    The channel counts are already known -- `query_devices` reports them per device and the
    runtime hands them over typed. Making someone type "8" next to a device that has just
    told us it has eight outputs is asking for a number we hold.

    Only grows automatically. Shrinking would silently delete configured strips the moment a
    USB interface was unplugged, so that needs the explicit Match devices button.
    """
    cfg = U.hw
    if cfg is None:
        return
    ins = outs = 0
    try:
        devs = U.hw_devices or U.devices
        for d in devs:
            cid = d.get("source_device") or d.get("name", "")
            if cfg.capture_device and cid == cfg.capture_device:
                ins = int(d.get("in", 0))
            if cfg.playback_device and d.get("name", "") == cfg.playback_device:
                outs = int(d.get("out", 0))
        # Size ONLY from an explicitly-chosen device. There is no "size from the first device"
        # fallback: on the Pi the first input device is the 32-channel loopback write half, and
        # since the per-frame autodetect only GROWS, that fallback grew the routing to 32 input
        # strips every frame -- the AirPlay "32 channels" regression. No selection -> no autosize;
        # the count then comes from the speaker layout or the default.
    except (IndexError, KeyError, TypeError):
        return
    if not ins and not outs:
        return
    U.hw_detected = f"devices offer {ins} in / {outs} out"
    # A named speaker layout OWNS the channel count, so a wide card must not overwrite it. This
    # runs every frame, and "only grows" was safe only while devices under-reported themselves:
    # once the 8xOUT stopped claiming to be stereo, picking 4.1 (5 outputs) was resized to the
    # card's 8 on the very next frame, `layouts.infer` had no name for 8, and the picker snapped
    # back to "custom" before the user's hand left the mouse. A device's width is a CEILING -- how
    # many channels it could carry -- not an instruction to use all of them.
    #
    # Only a PICKED layout, not the default "2.0" or one inferred from a loaded config: those are
    # descriptions of what is there, and sizing a fresh setup from the card it is plugged into is
    # the helpful thing autodetect exists to do. `force` overrides either way, because that is the
    # Match devices button asking for exactly this.
    from . import layouts as _lay
    # ONLY the outputs. A speaker layout describes SPEAKERS; it says nothing about how many
    # channels arrive, so gating the inputs on it too was wrong -- and immediately bit: with the
    # program source opened at the card's full 8 channels, a routing frozen at 2 inputs could not
    # open the bus at all ("Capture error: snd_pcm_hw_params_set_channels ... Invalid argument"),
    # which is the same class of failure one hop upstream.
    if ins and (ins > cfg.inputs or force):
        cfg.inputs = ins
        U.hw_dirty = True
    if not force and U.layout_chosen and U.layout in _lay.keys():
        return
    if outs and (outs > cfg.outputs or force):
        _hw_resize(outs)
        U.hw_dirty = True
def _input_strip(imgui, C, cfg, i, t, strip_h) -> None:
    imgui.begin_group()
    imgui.push_id(f"in{i}")
    imgui.begin_child(f"##instrip{i}", imgui.ImVec2(_STRIP_W, strip_h), True)
    # The SOCKET is the heading, because it is the fact that does not move: it is where the cable
    # is. The ROLE below it is the one the user assigns -- "Port 2 L carries the centre" -- and
    # that direction matters. The first attempt had it the other way round, deriving the socket
    # from a channel's position in SMPTE order, which turned a description of the wiring into a
    # requirement on it: the app decided where the centre was and the user was expected to go and
    # move the cable.
    from . import layouts as _lay
    _strip_head(imgui, C, cfg.input_socket(i), "muted")
    dev = _hw_input_name()
    if dev:
        _center_next(imgui, min(_STRIP_W - 12, imgui.calc_text_size(_short_dev(dev)).x))
        imgui.text_disabled(_short_dev(dev))
    role = cfg.input_role(i)
    choices = list(_lay.INPUT_ROLE_CHOICES)
    if role not in choices:
        choices.append(role)           # an inferred "in 7" stays selectable until it is assigned
    imgui.set_next_item_width(_STRIP_W - 16)
    # Spelled out in the list itself. RL/RR (rear) and SL/SR (side) are different positions, and
    # as bare abbreviations that was unguessable -- someone wiring 5.1 read "SL" as a surround.
    rch, ri = imgui.combo(f"##inrole{i}", choices.index(role),
                          [_lay.input_role_title(c) for c in choices])
    if rch:
        cfg.input_roles[str(i)] = choices[ri]
        U.hw_dirty = True
    if imgui.is_item_hovered():
        imgui.set_tooltip(f"What is wired to {cfg.input_socket(i)} (input {i + 1})?"
                          + (f"  Currently {_lay.INPUT_ROLE_NAMES[role]}."
                             if role in _lay.INPUT_ROLE_NAMES else ""))
    rms = t.capture_rms[i] if i < len(t.capture_rms) else None
    txt = f"{rms:.0f} dBFS" if rms is not None and rms > -100 else "- dBFS"
    _center_next(imgui, imgui.calc_text_size(txt).x)
    imgui.text_disabled(txt)
    # Capped and vertically centred rather than filling the strip -- a full-height bar next
    # to the short output meters looked broken. The remaining space is split above and below.
    avail = imgui.get_content_region_avail().y
    mh = min(avail - 6.0, 300.0)
    mw = 20.0
    imgui.dummy(imgui.ImVec2(1, max(0.0, (avail - mh) / 2.0)))
    _center_next(imgui, mw)
    _meter(imgui, C, rms, height=max(60.0, mh), width=mw)
    imgui.end_child()
    imgui.pop_id()
    imgui.end_group()
def _sources_panel(imgui, C) -> None:
    """What is playing, and the Bluetooth devices that have accumulated.

    Next to the capture picker on purpose: that picker no longer chooses THE source, it chooses the
    one to fall back to. AirPlay and Bluetooth take over on their own when someone streams, so
    without this the picker would look like it was being ignored.
    """
    st = U.src_state or {}
    imgui.spacing()
    if st.get("playing"):
        imgui.text_disabled("NOW PLAYING")
        imgui.text_colored(C("accent"), str(st["playing"]))
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled(str(st.get("why") or ""))
        imgui.pop_text_wrap_pos()
    elif st.get("sources"):
        imgui.text_colored(C("warning"), "nothing is playing")
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled(str(st.get("why") or ""))
        imgui.pop_text_wrap_pos()
    for s in st.get("sources", []):
        if s.get("kind") == "hardware":
            continue
        mark = "streaming" if s.get("active") else "idle"
        imgui.text_disabled(f"  {s.get('name')}: {mark}")

    bt = U.bt_state or {}
    if not bt.get("available"):
        return
    imgui.spacing()
    ad = bt.get("adapter") or {}
    imgui.text_disabled("BLUETOOTH")
    imgui.text_disabled(f"  discoverable as '{ad.get('name') or '?'}' - pair from any phone, "
                        f"no PIN, and it reconnects on its own afterwards")
    disc = bool(ad.get("discoverable"))
    changed, disc = imgui.checkbox("open for pairing##btdisc", disc)
    if changed:
        _bg(_bt_discoverable_worker, disc)
    for d in bt.get("devices", []):
        imgui.push_id(str(d.get("mac")))
        label = d.get("name") or d.get("mac")
        imgui.text_disabled(f"  {label}" + ("  (connected)" if d.get("connected") else ""))
        imgui.same_line()
        if _secondary(imgui, C, "forget##btf", imgui.ImVec2(70, 0)):
            _bg(_bt_forget_worker, str(d.get("mac")))
        imgui.pop_id()
    if not bt.get("devices"):
        imgui.text_disabled("  nothing paired yet")


def _route_summary(cfg, st) -> str:
    """The one-line label on a strip's routing button."""
    ins = sorted(s.input for s in st.sends)
    if not ins:
        return "- no input"
    if len(ins) == cfg.inputs and cfg.inputs > 2:
        return "IN all"
    return "IN " + "+".join(str(i + 1) for i in ins)
def _route_popup(imgui, C, cfg, st) -> None:
    """A popup listing every input as a checkbox, with per-send trim.

    A popup rather than one button per input on the strip: at eight inputs the row of
    buttons was taller than the strip and the layout fell apart. A vertical list in a popup
    scales to any channel count and does not touch the strip's height.
    """
    from .hardware import Send
    pid = f"route{st.out}"
    if imgui.button(_route_summary(cfg, st) + f"##rt{st.out}", imgui.ImVec2(-1, 20)):
        imgui.open_popup(pid)
    if imgui.begin_popup(pid):
        imgui.text_disabled(f"SOURCES FOR {st.label().upper()}")
        for i in range(cfg.inputs):
            send = next((x for x in st.sends if x.input == i), None)
            ch, on = imgui.checkbox(f"{cfg.input_label(i)}##rp{st.out}_{i}", send is not None)
            if imgui.is_item_hovered():
                imgui.set_tooltip(f"input {i + 1}  -  {cfg.input_socket(i)}")
            if ch:
                if on and send is None:
                    st.sends.append(Send(input=i))
                elif not on and send is not None:
                    st.sends.remove(send)
                U.hw_dirty = True
            send = next((x for x in st.sends if x.input == i), None)
            if send is not None:
                imgui.same_line()
                imgui.set_next_item_width(80)
                ch, send.gain_db = imgui.input_float(f"dB##rpg{st.out}_{i}", send.gain_db,
                                                     0.0, 0.0, "%.1f")
                U.hw_dirty = U.hw_dirty or ch
                imgui.same_line()
                ch, send.invert = imgui.checkbox(f"invert##rpi{st.out}_{i}", send.invert)
                U.hw_dirty = U.hw_dirty or ch
        imgui.end_popup()
def _output_strip(imgui, C, cfg, st, t, strip_h) -> None:
    """One output's strip: routing, source, edit, knobs, invert/mute, meter.

    Everything here is fixed-size and horizontally centred. The routing choice and the
    PEQ/crossover detail -- the two things that vary in size with the configuration -- open
    in a popup and a window, never inline, so the strip's height is constant.
    """
    imgui.begin_group()
    imgui.push_id(f"out{st.out}")
    imgui.begin_child(f"##outstrip{st.out}", imgui.ImVec2(_STRIP_W, strip_h), True)
    _strip_head(imgui, C, st.label().upper()[:13], "muted" if st.mute else "accent")
    # THE PATCHBAY: which physical jack this logical channel plays out of. A picker, not a label --
    # so FL/FR/Sub are assigned to individual hardware channels across whatever cards are present,
    # which is what a 2.1 split over two stereo DACs (or an 8-channel HAT) actually needs. Cards
    # with strips on them each become their own drift-safe engine.
    chans = hw_channels(cfg)
    if chans:
        # The STORED assignment, never the resolved one. resolved_output fills both halves in from
        # playback_device and the strip's own index -- correct for "where would this play", and
        # wrong as a picker's current value: it made an unassigned output indistinguishable from an
        # assigned one, so a 4.1 was measured with two channels that only worked by the fallback.
        assigned = cfg.output_assigned(st)
        labels = [e["label"] for e in chans] + ["(none)"]
        cur = next((i for i, e in enumerate(chans)
                    if e["device"] == st.device and e["channel"] == st.device_channel),
                   len(chans)) if assigned else len(chans)
        imgui.set_next_item_width(-1)
        changed, pick = imgui.combo(f"##dev{st.out}", cur, labels, len(labels))
        if not assigned:
            # The fallback is not hidden either -- it is still what would play, and silently
            # dropping that would swap one confusion for another.
            dev, hwch = cfg.resolved_output(st)
            fb = next((e["label"] for e in chans
                       if e["device"] == dev and e["channel"] == hwch), f"{dev} ch {hwch + 1}")
            imgui.push_text_wrap_pos(0.0)
            imgui.text_colored(C("warning"), f"not assigned - would default to {fb}")
            imgui.pop_text_wrap_pos()
        if changed:
            if pick >= len(chans):
                st.device, st.device_channel = "", -1
            else:
                st.device = chans[pick]["device"]
                st.device_channel = chans[pick]["channel"]
            U.hw_dirty = True
    else:
        imgui.push_style_color(imgui.Col_.text, C("muted"))
        imgui.text_wrapped(_channel_device(cfg, st.out))
        imgui.pop_style_color()

    _route_popup(imgui, C, cfg, st)

    src_on = st.source == "corrected"
    if st.acoustic:
        clicked, _ = _toggle(imgui, C, "CORRECTED" if src_on else "MANUAL", src_on,
                             on_col="accent")
        if clicked:
            st.source = "manual" if src_on else "corrected"
            U.hw_dirty = True
    else:
        imgui.button("MANUAL##fixed", imgui.ImVec2(-1, 20))

    if _secondary(imgui, C, "PEQ / XO", imgui.ImVec2(-1, 20)):
        U.hw_edit = st.out

    imgui.spacing()
    for lbl, attr, lo, hi, cap, fmt in (("g", "gain_db", -30.0, 12.0, "GAIN", "%.1f dB"),
                                        ("d", "delay_ms", 0.0, 50.0, "DELAY", "%.2f ms")):
        _center_next(imgui, _KNOB_SZ)
        imgui.begin_group()
        ch, v = _knob(imgui, C, f"##{lbl}{st.out}", getattr(st, attr), lo, hi,
                      size=_KNOB_SZ, default=0.0, readout=fmt, caption=cap, editable=True)
        imgui.end_group()
        if ch:
            setattr(st, attr, v)
            U.hw_dirty = True

    clicked, st.invert = _toggle(imgui, C, "INVERT", st.invert, on_col="warning")
    U.hw_dirty = U.hw_dirty or clicked
    clicked, st.mute = _toggle(imgui, C, "MUTE", st.mute, on_col="danger")
    U.hw_dirty = U.hw_dirty or clicked

    imgui.spacing()
    # By LOGICAL channel, which is what a strip is. `playback_peak` is the cards' channels laid
    # end to end -- a 2.1 whose sub sits on hardware channel 1 of its own card reports
    # [mains 0, mains 1, sub 0, sub 1], so entry 2 is that card's unused channel and the sub read
    # as permanently silent while it was in fact playing. The positional read stays as the fallback
    # for an engine too old to publish the mapping, where it is still right for the common
    # one-card, channels-from-zero case.
    by_out = getattr(t, "playback_peak_by_out", None) or {}
    if by_out:
        pk = by_out.get(st.out)
    else:
        pk = t.playback_peak[st.out] if st.out < len(t.playback_peak) else None
    txt = f"{pk:.0f}" if pk is not None and pk > -100 else "-"
    # The meter takes exactly the space left after the controls -- measured, not guessed at
    # 366, which is what left every strip with a scrollbar. 22 reserves the readout line.
    mh = max(40.0, imgui.get_content_region_avail().y - 22.0)
    mw = 20.0
    _center_next(imgui, mw)
    _meter(imgui, C, pk, height=mh, width=mw)
    _center_next(imgui, imgui.calc_text_size(txt).x)
    imgui.text_disabled(txt)
    imgui.end_child()
    imgui.pop_id()
    imgui.end_group()
def _editor_window(imgui, implot, C, cfg) -> None:
    """A floating window with the full detail for one strip: role, crossovers, PEQ + curve.

    A real window rather than an inline panel, for two reasons the user named: it must not
    move the mixer's layout when it opens, and PEQ deserves proper room -- a response curve
    and a table you can read, not four cramped fields per band squeezed under the strips.
    """
    if U.hw_edit is None:
        return
    st = cfg.strip(U.hw_edit)
    if st is None:
        U.hw_edit = None
        return
    from .hardware import Crossover, PEQ, PEQ_TYPES, ROLES
    imgui.set_next_window_size(imgui.ImVec2(620, 640), imgui.Cond_.first_use_ever)
    # A constant ### id with a changing visible title, so the window keeps its place and
    # size when you switch which channel you are editing.
    visible, open_ = imgui.begin(f"Channel editor - {st.label()}###chan_editor", True)
    if visible:
        imgui.set_next_item_width(200)
        ch, name = imgui.input_text("name", st.name)
        if ch:
            st.name, U.hw_dirty = name, True
        imgui.same_line(0.0, 16.0)
        imgui.set_next_item_width(120)
        ri = ROLES.index(st.role) if st.role in ROLES else 0
        ch, ri = imgui.combo("role", ri, list(ROLES))
        if ch:
            st.role = ROLES[ri]
            if not st.acoustic:
                st.source, st.measure = "manual", False
            U.hw_dirty = True
        imgui.same_line(0.0, 16.0)
        ch, m = imgui.checkbox("measured", st.measure)
        if ch:
            st.measure = m and st.acoustic
            U.hw_dirty = True
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled(_ROLE_HELP.get(st.role, ""))
        imgui.pop_text_wrap_pos()

        imgui.separator()
        imgui.text_disabled("CROSSOVER")
        for label, attr, dflt in (("high-pass", "highpass", 80.0),
                                  ("low-pass", "lowpass", 2000.0)):
            _crossover_row(imgui, C, st, label, attr, dflt)
        if st.highpass or st.lowpass:
            _crossover_plot(imgui, implot, C, cfg, st)

        imgui.separator()
        if st.source == "corrected":
            imgui.text_colored(C("accent"),
                               "This output follows the room correction, so its manual PEQ "
                               "is not applied. Set it to MANUAL on the strip to use PEQ.")
        else:
            _peq_editor(imgui, implot, C, cfg, st)
    imgui.end()
    if open_ is False:            # the window's own close box
        U.hw_edit = None
def _crossover_row(imgui, C, st, label, attr, dflt) -> None:
    """One crossover corner: enable, frequency, alignment type, and slope.

    Type and slope are chosen here rather than fixed. The slope dropdown shows dB/octave
    (which is what a crossover is specified by) and lists only the orders the chosen type
    accepts -- Butterworth allows odd orders, Linkwitz-Riley does not. Switching to LR while
    an odd order is set snaps up to the next even one rather than leaving an invalid config.

    Bessel is not offered: CamillaDSP has no Bessel BiquadCombo, so it is not something this
    can build. That is a limitation of the engine, stated rather than hidden behind a control
    that would fail on Apply.
    """
    from .hardware import Crossover, XO_ORDERS, XO_TYPES
    xo = getattr(st, attr)
    ch, on = imgui.checkbox(f"{label}##ed{attr}", xo is not None)
    if ch:
        setattr(st, attr, Crossover(freq=dflt) if on else None)
        U.hw_dirty = True
    xo = getattr(st, attr)
    if xo is None:
        return
    imgui.same_line()
    imgui.set_next_item_width(80)
    ch, xo.freq = imgui.input_float(f"Hz##ed{attr}f", xo.freq, 0.0, 0.0, "%.0f")
    U.hw_dirty = U.hw_dirty or ch

    imgui.same_line()
    imgui.set_next_item_width(120)
    labels = {"LinkwitzRiley": "Linkwitz-Riley", "Butterworth": "Butterworth"}
    types = list(XO_TYPES)
    ti = types.index(xo.type) if xo.type in types else 0
    ch, ti = imgui.combo(f"##ed{attr}t", ti, [labels[t] for t in types])
    if ch:
        xo.type = types[ti]
        if xo.order not in XO_ORDERS[xo.type]:
            # Snap to the nearest legal order for the new type (odd -> next even for LR).
            xo.order = min(XO_ORDERS[xo.type], key=lambda o: (abs(o - xo.order), o))
        U.hw_dirty = True

    imgui.same_line()
    imgui.set_next_item_width(130)
    orders = list(XO_ORDERS[xo.type])
    slopes = [f"{6 * o} dB/oct" for o in orders]
    oi = orders.index(xo.order) if xo.order in orders else 0
    ch, oi = imgui.combo(f"##ed{attr}o", oi, slopes)
    if ch:
        xo.order, U.hw_dirty = orders[oi], True
def _crossover_plot(imgui, implot, C, cfg, st) -> None:
    """A magnitude plot of the configured crossover: high-pass, low-pass, and their sum.

    The sum is what actually reaches the driver, so it is the honest thing to show -- a pair
    of corners that overlap or leave a gap is obvious as a dip or a bump in the combined
    curve, which two separate slopes do not make visible.
    """
    if implot is None:
        return
    import numpy as np
    freqs = np.geomspace(20.0, 20000.0, 256)
    fx = freqs.astype(np.float32)
    hp = st.highpass.mag_db(freqs, "highpass") if st.highpass else np.zeros_like(freqs)
    lp = st.lowpass.mag_db(freqs, "lowpass") if st.lowpass else np.zeros_like(freqs)
    total = (hp + lp).astype(np.float32)
    if implot.begin_plot("##xocurve", imgui.ImVec2(-1, 170), int(implot.Flags_.no_inputs)):
        implot.setup_axes("Hz", "dB", 0, 0)
        implot.setup_axis_scale(implot.ImAxis_.x1, implot.Scale_.log10)
        implot.setup_axis_limits(implot.ImAxis_.x1, 20.0, 20000.0, int(implot.Cond_.always))
        implot.setup_axis_limits(implot.ImAxis_.y1, -36.0, 6.0, int(implot.Cond_.always))
        if st.highpass:
            implot.plot_line("high-pass", fx, hp.astype(np.float32))
        if st.lowpass:
            implot.plot_line("low-pass", fx, lp.astype(np.float32))
        if st.highpass and st.lowpass:
            implot.plot_line("sum", fx, total)
        implot.end_plot()
def _peq_editor(imgui, implot, C, cfg, st) -> None:
    """The PEQ section of the editor window: a response curve over a table of bands."""
    from .hardware import PEQ, PEQ_TYPES
    fs = cfg.fs

    if implot is not None:
        import numpy as np
        freqs = np.geomspace(20.0, 20000.0, 256)
        total = _peq_total_db(st.peq, fs, freqs).astype(np.float32)
        fx = freqs.astype(np.float32)
        if implot.begin_plot("##peqcurve", imgui.ImVec2(-1, 200),
                             int(implot.Flags_.no_inputs)):
            implot.setup_axes("Hz", "dB", 0, 0)
            implot.setup_axis_scale(implot.ImAxis_.x1, implot.Scale_.log10)
            implot.setup_axis_limits(implot.ImAxis_.x1, 20.0, 20000.0,
                                     int(implot.Cond_.always))
            implot.setup_axis_limits(implot.ImAxis_.y1, -18.0, 18.0,
                                     int(implot.Cond_.always))
            implot.plot_line("response", fx, total)
            implot.end_plot()

    imgui.text_disabled("PEQ BANDS")
    drop = None
    if imgui.begin_table("##peqtbl", 6,
                         int(imgui.TableFlags_.borders_inner_h)
                         | int(imgui.TableFlags_.sizing_stretch_prop)):
        imgui.table_setup_column("on")
        imgui.table_setup_column("type")
        imgui.table_setup_column("freq")
        imgui.table_setup_column("Q")
        imgui.table_setup_column("gain")
        imgui.table_setup_column("")
        imgui.table_headers_row()
        for i, band in enumerate(st.peq):
            imgui.table_next_row()
            imgui.table_next_column()
            ch, band.enabled = imgui.checkbox(f"##en{i}", band.enabled)
            U.hw_dirty = U.hw_dirty or ch
            imgui.table_next_column()
            imgui.set_next_item_width(-1)
            ti = PEQ_TYPES.index(band.type) if band.type in PEQ_TYPES else 0
            ch, ti = imgui.combo(f"##t{i}", ti, list(PEQ_TYPES))
            if ch:
                band.type, U.hw_dirty = PEQ_TYPES[ti], True
            for col, attr, f in (("freq", "freq", "%.0f"), ("Q", "q", "%.2f"),
                                 ("gain", "gain", "%.1f")):
                imgui.table_next_column()
                imgui.set_next_item_width(-1)
                ch, v = imgui.input_float(f"##{attr}{i}", getattr(band, attr), 0.0, 0.0, f)
                if ch:
                    setattr(band, attr, v)
                    U.hw_dirty = True
            imgui.table_next_column()
            if _secondary(imgui, C, f"remove##rm{i}", imgui.ImVec2(-1, 0)):
                drop = i
        imgui.end_table()
    if drop is not None:
        st.peq.pop(drop)
        U.hw_dirty = True
    if _secondary(imgui, C, "Add band", imgui.ImVec2(120, 0)):
        st.peq.append(PEQ())
        U.hw_dirty = True
