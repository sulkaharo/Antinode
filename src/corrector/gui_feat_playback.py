"""The Playback tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations

from . import display_constants as _dc

import numpy as np
import math
import time

from .gui_data import _cached_profile_meta
from .gui_imgui import (  # shared helpers from gui_imgui, resolved at render time -- no cycle
    RT, U, UI, _AUTOSAVE_PROFILE, _GON_MAX, _OVERSAMPLE, _PX_PER_S, _ROW_DT, _VU, _WF_BANDS,
    _WF_FRAMES, _WF_GRID, _apply_volume, _bg, _cam_error, _camilla_worker, _design_worker,
    _hw_input_name, _layout, _load_profile_worker, _primary, _refresh_store, _running,
    _save_settings, _secondary, _section, _stop_spectrum, _styled_plot, _switch,
    _tport, _u32, math, np, run, time)


def _ensure_live_tap(run) -> None:
    """Open the live tap when the engine is playing but this app did not start it.

    The graphs read U.spectrum, which is created only when playback is STARTED from here. But an
    appliance (a Pi) auto-plays AirPlay on its own, so viewing the Playback tab while the remote
    engine was already running found no tap and every graph stayed empty -- the "graphs show
    nothing" report. Establish it on view whenever something is playing, and re-establish it if
    the stream dropped (a remote tap ends when the Pi restarts the engine). Drop it when playback
    stops. Skipped headless (no GUI to feed) and when a tap is already live.
    """
    if U.headless:
        return
    # For a REMOTE appliance, open the tap whenever the Playback tab is in view -- do NOT gate
    # on `run`. The transport poll flaps against a Pi, and tying the tap to it created/destroyed
    # it repeatedly, which is half of why the graphs stuttered and stopped. The RemoteTap
    # reconnects on its own and simply shows "no signal" when the Pi is idle, so keeping it open
    # is cheap and steady. Locally there is no engine to tap unless something is playing.
    remote = bool((U.remote_host or "").strip())
    want = bool(run) or remote
    if want and U.spectrum is None:
        tap = RT().spectrum(_hw_input_name() or "", U.fs)
        if tap is not None:
            tap.start()
            U.spectrum = tap
    elif not want and U.spectrum is not None:
        _stop_spectrum()


def _relive_if_playing() -> None:
    """Rebuild the pipeline in-place after a live parameter change (loudness,
    bass management, ...) so toggles take effect immediately while playing. Same
    devices -> CamillaDSP hot-swaps over the WebSocket with no audible gap."""
    run = _running()
    if run:
        _bg(_camilla_worker, run)
def _blind_start(n: int = 8) -> None:
    import random
    trials = []
    for _ in range(n):
        modes = ["corrected", "passthrough"]
        random.shuffle(modes)
        trials.append({"A": modes[0], "B": modes[1]})
    U.blind = {"trials": trials, "i": 0, "answers": [], "cur": None, "done": False}
    U.status = f"blind test - {n} trials; listen to A vs B, then guess which is corrected"
def _blind_pick(x: str) -> None:
    """Audition side x of the current trial (hot-swaps)."""
    if U.blind and not U.blind["done"]:
        U.blind["cur"] = x
        _camilla_worker(U.blind["trials"][U.blind["i"]][x])
def _blind_guess(x: str) -> None:
    """Record that side x was judged to be the corrected one, then advance."""
    b = U.blind
    if not b or b["done"]:
        return
    b["answers"].append(b["trials"][b["i"]][x] == "corrected")
    b["i"] += 1
    b["cur"] = None
    if b["i"] >= len(b["trials"]):
        b["done"] = True
        s, n = sum(b["answers"]), len(b["answers"])
        U.status = f"blind test done: {s}/{n} correct"
def _blind_pvalue(correct: int, n: int) -> float:
    """One-sided binomial p (chance = 0.5) of scoring >= correct."""
    from math import comb
    return sum(comb(n, k) for k in range(correct, n + 1)) / (2 ** n)
def _vu_analog(imgui, C, level, w=276.0, h=160.0, key="out", brand="ANTINODE"):
    """Classic moving-needle VU meter: warm dial, red over-0 zone, traditional
    slow needle ballistics, framed to sit in the app (accent bezel, glass sheen,
    corner screws, a PEAK lamp). `level` is 0..1 (0 rests at -20, ~0.8 = 0 VU).
    `key` gives each meter its own needle ballistics so two can run at once."""
    dl = imgui.get_window_draw_list()
    p = imgui.get_cursor_screen_pos()
    imgui.dummy(imgui.ImVec2(w, h))

    def col(r, g, b, a=255):
        return (a << 24) | (b << 16) | (g << 8) | r
    V = imgui.ImVec2
    face, ink, red = col(233, 223, 197), col(40, 35, 28), col(182, 55, 44)
    needle, hub = col(26, 24, 20), col(72, 66, 58)
    clear = col(255, 255, 255, 0)

    # outer bezel + accent hairline (ties the retro dial to the dark UI)
    dl.add_rect_filled(V(p.x, p.y), V(p.x + w, p.y + h), col(17, 19, 22), 13.0)
    dl.add_rect(V(p.x + 3, p.y + 3), V(p.x + w - 3, p.y + h - 3),
                _u32(imgui, C, "accent", 0.45), 11.0, 1.4)
    # dial face + a soft glass sheen across the top third
    fx0, fy0, fx1, fy1 = p.x + 15, p.y + 15, p.x + w - 15, p.y + h - 15
    dl.add_rect_filled(V(fx0, fy0), V(fx1, fy1), face, 7.0)
    dl.add_rect(V(fx0, fy0), V(fx1, fy1), col(150, 140, 118), 7.0, 1.4)
    dl.add_rect_filled_multi_color(V(fx0 + 2, fy0 + 2), V(fx1 - 2, fy0 + (fy1 - fy0) * 0.42),
                                   col(255, 255, 255, 46), col(255, 255, 255, 46), clear, clear)

    cx, cy = (fx0 + fx1) / 2.0, fy1 - 13.0
    R, A = (cy - fy0) - 14.0, _dc.VU_ARC_DEG                 # radius keeps the arc inside the face

    def tip(t, r):
        a = math.radians(-A + t * 2.0 * A)
        return V(cx + r * math.sin(a), cy - r * math.cos(a))

    dl.add_polyline([tip(i / 48.0, R) for i in range(49)], ink, 2.0, 0)
    _rf = _dc.VU_RED_FROM
    dl.add_polyline([tip(_rf + (1.0 - _rf) * i / 12.0, R) for i in range(13)], red, 3.5, 0)
    for lbl, t in _dc.VU_TICKS:
        c = red if lbl in ("0", "+3") else ink
        dl.add_line(tip(t, R - 9), tip(t, R), c, 2.0)
        lp, sz = tip(t, R - 20), imgui.calc_text_size(lbl)
        dl.add_text(V(lp.x - sz.x / 2, lp.y - sz.y / 2), c, lbl)
    vs = imgui.calc_text_size("VU")
    dl.add_text(V(cx - vs.x / 2, cy - 30), ink, "VU")
    if brand:
        dl.add_text(V(fx0 + 8, fy1 - 16), col(120, 110, 92), brand)   # dial branding

    # needle position with classic slow ballistics (per-meter state)
    n = _VU.get(key, 0.0) + (max(0.0, min(1.0, level)) - _VU.get(key, 0.0)) * 0.18
    _VU[key] = n

    # PEAK lamp (top-right) — glows when the needle is in the red
    hot = n > _dc.VU_RED_FROM
    lx, ly = fx1 - 15, fy0 + 15
    if hot:
        dl.add_circle_filled(V(lx, ly), 9.0, _u32(imgui, C, "danger", 0.30), 16)
    dl.add_circle_filled(V(lx, ly), 4.5, red if hot else col(96, 74, 70), 16)
    ps = imgui.calc_text_size("PK")
    dl.add_text(V(lx - ps.x - 8, ly - ps.y / 2), col(120, 110, 92), "PK")

    nt = tip(n, R * 0.95)
    dl.add_line(V(cx, cy), nt, needle, 2.6)
    dl.add_circle_filled(V(cx, cy), 7.0, hub)
    dl.add_circle_filled(V(cx, cy), 3.0, needle)

    # bezel corner screws
    for sx, sy in ((p.x + 9, p.y + 9), (p.x + w - 9, p.y + 9),
                   (p.x + 9, p.y + h - 9), (p.x + w - 9, p.y + h - 9)):
        dl.add_circle_filled(V(sx, sy), 3.6, col(32, 34, 38), 12)
        dl.add_circle(V(sx, sy), 3.6, col(74, 78, 84), 12, 1.0)
        dl.add_line(V(sx - 2.2, sy - 2.2), V(sx + 2.2, sy + 2.2), col(96, 100, 106), 1.0)
def _bigbtn(imgui, C, ident, title, sub, active, accent, width):
    p = imgui.get_cursor_screen_pos()
    clicked = imgui.invisible_button(ident, imgui.ImVec2(width, 68))
    hovered = imgui.is_item_hovered()
    dl = imgui.get_window_draw_list()
    p2 = imgui.ImVec2(p.x + width, p.y + 68)
    bg = (_u32(imgui, C, accent, 0.16) if active else
          _u32(imgui, C, "panel2") if hovered else _u32(imgui, C, "panel"))
    bd = _u32(imgui, C, accent, 0.90) if active else _u32(imgui, C, "border")
    dl.add_rect_filled(p, p2, bg, 10.0)
    dl.add_rect(p, p2, bd, 10.0)
    tcol = _u32(imgui, C, accent) if active else _u32(imgui, C, "text")
    dl.add_text(imgui.ImVec2(p.x + 14, p.y + 15), tcol, title)
    dl.add_text(imgui.ImVec2(p.x + 14, p.y + 39), _u32(imgui, C, "muted"), sub)
    if active:
        dl.add_circle_filled(imgui.ImVec2(p2.x - 14, p.y + 22), 4.0, _u32(imgui, C, accent), 16)
    return clicked


def _profile_card(imgui, C, ident, title, sub, active, width):
    """1-click rounded profile card for the Play tab (matches mockup)."""
    p = imgui.get_cursor_screen_pos()
    h = 58.0
    clicked = imgui.invisible_button(ident, imgui.ImVec2(width, h))
    hovered = imgui.is_item_hovered()
    dl = imgui.get_window_draw_list()
    p2 = imgui.ImVec2(p.x + width, p.y + h)
    bg = (_u32(imgui, C, "accent", 0.14) if active else
          _u32(imgui, C, "panel2") if hovered else _u32(imgui, C, "panel"))
    bd = _u32(imgui, C, "accent", 0.90) if active else _u32(imgui, C, "border")
    dl.add_rect_filled(p, p2, bg, 10.0)
    dl.add_rect(p, p2, bd, 10.0)
    tcol = _u32(imgui, C, "accent") if active else _u32(imgui, C, "text")
    short_title = title if len(title) <= 22 else title[:20] + ".."
    short_sub = sub if len(sub) <= 28 else sub[:26] + ".."
    dl.add_text(imgui.ImVec2(p.x + 12, p.y + 11), tcol, short_title)
    dl.add_text(imgui.ImVec2(p.x + 12, p.y + 34), _u32(imgui, C, "muted"), short_sub)
    if active:
        dl.add_circle_filled(imgui.ImVec2(p2.x - 13, p.y + 18), 4.0, _u32(imgui, C, "success"), 16)
    return clicked
def _waterfall_push(f, db) -> None:
    """Advance the history by however many source rows have fallen due, from the clock.

    Time-based: the scroll runs at `_PX_PER_S` pixels a second whatever the frame rate does, so
    the time axis has a fixed and stated length. Smoothness comes from the oversampling rather
    than from locking to frames -- each source row is a quarter of a pixel, so a frame that took
    twice as long advances twice as many rows and the difference is a fraction of a pixel rather
    than a whole one.

    A slow frame repeats the current spectrum across the rows it owes. That duplicates data, on
    purpose: there is one measurement for that instant and the alternative is a visible hitch.
    """
    now = time.monotonic()
    if U.wf_next is None:
        U.wf_next = now
    n_due = int((now - U.wf_next) / _ROW_DT) + 1
    if n_due <= 0:
        return
    if n_due > _OVERSAMPLE * 60:               # stalled or resumed: resync rather than backfill
        n_due, U.wf_next = 1, now
    else:
        U.wf_next += n_due * _ROW_DT
    row = np.interp(_WF_GRID, np.asarray(f, float),
                    np.asarray(db, float)).astype(np.float32)
    U.wf.extend([row] * n_due)
    U.wf_t.extend([now] * n_due)
    del U.wf[:-_WF_FRAMES]
    del U.wf_t[:-_WF_FRAMES]
def _wf_span_s() -> float:
    """Seconds of history actually held, measured. 0 if there is not enough to say."""
    return (U.wf_t[-1] - U.wf_t[0]) if len(U.wf_t) > 1 else 0.0
def _wf_color(imgui, t: float, alpha: float):
    """Level -> colour, dark blue through cyan and yellow to red. `t` is 0..1.

    Piecewise-linear through four stops rather than a perceptual map: the job is to make energy
    legible at a glance across a receding stack, and a monotone ramp of hue plus brightness does
    that with no dependency and no table.
    """
    stops = tuple((p, (r, g, b)) for p, r, g, b in _dc.WF_COLOR_STOPS)
    t = min(max(t, 0.0), 1.0)
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        if t <= b or b == 1.0:
            u = 0.0 if b == a else (t - a) / (b - a)
            u = min(max(u, 0.0), 1.0)
            return imgui.ImVec4(ca[0] + (cb[0] - ca[0]) * u,
                                ca[1] + (cb[1] - ca[1]) * u,
                                ca[2] + (cb[2] - ca[2]) * u, alpha)
    return imgui.ImVec4(*stops[-1][1], alpha)
def _empty_plot(implot, imgui, C, ident, size, xlabel="", ylabel="") -> None:
    """Axes and nothing else, at exactly the size a populated plot would take.

    The live panels are visible at all times, so "no data" has to occupy the same space as
    data. Replacing a plot with a line of text changes the cell's height, and that is what
    made the Playback grid rearrange itself on every dropout.
    """
    implot.push_style_color(implot.Col_.frame_bg, C("panel"))
    implot.push_style_color(implot.Col_.plot_bg, C("plot"))
    implot.push_style_color(implot.Col_.plot_border, C("border"))
    implot.push_style_color(implot.Col_.axis_grid, C("border_soft"))
    if implot.begin_plot(ident, size, int(implot.Flags_.no_inputs)
                         | int(implot.Flags_.no_legend)):
        implot.setup_axes(xlabel, ylabel, 0, 0)
        implot.end_plot()
    implot.pop_style_color(4)
def _waterfall(implot, imgui, C, size, ylim) -> None:
    """The history as a receding stack, coloured by energy.

    Perspective comes from three transforms applied per frame by age, no 3D projection:

    * the trace is compressed toward the centre of the LOG-frequency axis, so the stack
      forms a trapezoid rather than a parallelogram — this is what makes it look like it is
      going away from you rather than sliding sideways;
    * it is lifted by a constant dB step, so older frames sit further up the plot;
    * it fades with age.

    Colour follows LEVEL, per band, so a loud bass note reads red at the bottom of the plot
    while a quiet top octave stays blue — the spectrogram cue, on a perspective stack. Bands
    overlap by one point so the trace has no visible gaps at the joins.
    """
    # Every third frame only. The spectrogram needs a row per pixel to scroll smoothly; a stack
    # of traces does not -- 64 is already more than can be told apart -- and drawing 192 would
    # triple this panel's line count for nothing. Measured before the change: four panels 5.87 ms
    # of an 8.42 ms frame, most of it here.
    hist = U.wf[-_OVERSAMPLE * 192::_OVERSAMPLE * 3]
    if not hist:
        _empty_plot(implot, imgui, C, "##wf", size, "Hz", "dB")
        return
    n = len(hist)
    lg = np.log10(_WF_GRID)
    centre = 0.5 * (lg[0] + lg[-1])
    lift = (ylim[1] - ylim[0]) * _dc.WF_LIFT_FRAC   # how far back the stack reaches, in dB
    lo, hi = float(ylim[0]), float(ylim[1])
    span = max(hi - lo, 1e-6)
    edges = np.linspace(0, len(_WF_GRID), _WF_BANDS + 1).astype(int)
    implot.push_style_color(implot.Col_.frame_bg, C("panel"))
    implot.push_style_color(implot.Col_.plot_bg, C("plot"))
    implot.push_style_color(implot.Col_.plot_border, C("border"))
    implot.push_style_color(implot.Col_.axis_grid, C("border_soft"))
    if implot.begin_plot("##wf", size, int(implot.Flags_.no_inputs)
                         | int(implot.Flags_.no_legend)):
        implot.setup_axes("Hz", "dB", 0, 0)
        implot.setup_axis_scale(implot.ImAxis_.x1, implot.Scale_.log10)
        implot.setup_axis_limits(implot.ImAxis_.x1, 20.0, 20000.0,
                                 int(implot.Cond_.always))
        implot.setup_axis_limits(implot.ImAxis_.y1, lo, hi + lift,
                                 int(implot.Cond_.always))
    # No fractional phase any more: the history advances one row per FRAME, so the stack already
    # recedes by exactly one trace per frame and there is no sub-frame remainder to interpolate.
    frac = 0.0
    if hist:
        for i, ys in enumerate(hist):                       # oldest first
            age = (n - 1 - i + frac) / n                    # 0 = newest, fractional
            xs = (10.0 ** (centre + (lg - centre)
                           * (1.0 - _dc.WF_PERSPECTIVE * age))).astype(np.float32)
            yl = (ys + lift * age).astype(np.float32)
            alpha = 0.92 * (1.0 - age) ** 1.6 + 0.05
            weight = 2.4 if age < 1e-6 else 1.2
            for k in range(_WF_BANDS):
                a, b = edges[k], min(edges[k + 1] + 1, len(xs))   # +1: overlap the joins
                if b - a < 2:
                    continue
                level = float(np.mean(ys[a:b]))
                spec = implot.Spec()
                spec.line_color = _wf_color(imgui, (level - lo) / span, alpha)
                spec.line_weight = weight
                implot.plot_line(f"##wf{i}_{k}", xs[a:b], yl[a:b], spec)
        implot.end_plot()
    implot.pop_style_color(4)
def _spectrogram(implot, imgui, C, size) -> None:
    """History as a heatmap: frequency across, time down, colour by level.

    ONE ROW PER PIXEL, measured from the plot at draw time. That is the whole trick, and it is
    what the previous three attempts at smooth scrolling were substitutes for.

    A heatmap is a nearest-neighbour sampled texture, so it cannot render a subpixel offset: any
    fractional bounds shift is rounded on its way to the screen. Sliding the bounds therefore
    could not smooth anything, and a fixed 192 rows in a ~190 px panel gave 1.01 rows per pixel,
    so a one-row advance moved 0 px or 2 px depending on where the rounding fell -- the residual
    jitter. Matching the row count to the pixel count exactly makes every advance exactly one
    pixel, which is the smallest step the display can express, and removes the rounding rather
    than trying to compensate for it.

    The buffer is kept longer than any panel needs so this can take the newest `rows` of it
    whatever height it is given, and the window resizes freely.
    """
    if not U.wf:
        # An EMPTY PLOT, not a line of text. Text has a different size, so swapping to it
        # resized the cell and the whole 2x2 panel grid jumped whenever audio stopped.
        _empty_plot(implot, imgui, C, "##spg", size, "20 Hz  ->  20 kHz", "time")
        return
    # A FIXED colour window. Any adaptive scale recolours the whole history the moment it moves,
    # which reads as the past changing -- worse than a badly chosen constant. It can be fixed
    # because monitor.bands() normalises to the 200 Hz-2 kHz median, so 0 dB is the midrange by
    # construction; measured on a real capture the 5th-95th percentile spans -19..+9 dB.
    lo, hi = _dc.SPECTROGRAM_LO_DB, _dc.SPECTROGRAM_HI_DB
    implot.push_style_color(implot.Col_.frame_bg, C("panel"))
    implot.push_style_color(implot.Col_.plot_bg, C("plot"))
    implot.push_style_color(implot.Col_.plot_border, C("border"))
    implot.push_colormap(implot.Colormap_.jet)
    if implot.begin_plot("##spg", size, int(implot.Flags_.no_inputs)
                         | int(implot.Flags_.no_legend)):
        _f = int(implot.AxisFlags_.no_tick_labels) | int(implot.AxisFlags_.no_grid_lines)
        implot.setup_axes("20 Hz  ->  20 kHz",
                          f"now  <-  {_wf_span_s():.1f} s", _f, _f)
        implot.setup_axis_limits(implot.ImAxis_.x1, 0.0, 1.0, int(implot.Cond_.always))
        implot.setup_axis_limits(implot.ImAxis_.y1, 0.0, 1.0, int(implot.Cond_.always))
        px = max(8, int(round(implot.get_plot_size().y)))
        rows = px * _OVERSAMPLE                       # four source rows per displayed pixel
        raw = np.asarray(U.wf[-rows:], dtype=np.float32)
        # If there is not yet a row for every pixel, show the rows at their TRUE height at the
        # top instead of stretching them to fill. Stretching is what makes a part-full buffer
        # scroll fast with tall lines; anchoring keeps one row per pixel at every stage, so the
        # only difference while filling is how much of the panel is used.
        used = min(raw.shape[0] / float(rows), 1.0)
        # Bin to 64 columns: a 1/6-octave spectrum of music is spiky enough frame to frame that
        # at 200 columns the speckle is all you can see. Power domain, since these are levels.
        edges = np.linspace(0, raw.shape[1], _dc.SPECTROGRAM_COLS + 1).astype(int)
        binned = np.stack([10.0 * np.log10(np.mean(10.0 ** (raw[:, i:j] / 10.0), axis=1) + 1e-12)
                           for i, j in zip(edges[:-1], edges[1:]) if j > i], axis=1)
        # C-contiguous: np.flipud / a [::-1] VIEW has a negative row stride, and plot_heatmap
        # reads the buffer row-major, so a view is read from the last row forward and runs off
        # the end of the allocation. That was this panel's original defect.
        img = np.ascontiguousarray(binned[::-1], dtype=np.float32)   # row 0 = newest, at the top
        implot.plot_heatmap("##h", img, lo, hi, "",
                            implot.Point(0.0, 1.0 - used), implot.Point(1.0, 1.0))
        implot.end_plot()
    implot.pop_colormap()
    implot.pop_style_color(3)
def _goniometer(implot, imgui, C, size) -> None:
    """Stereo vectorscope: L and R plotted against each other, rotated 45 degrees.

    Replaces a cone-excursion meter that only worked for the few people who have entered Sd
    and Xmax. This needs nothing configured and says something useful about every stereo
    recording, which is a better trade for one of four panels.

    The rotation is what makes it readable: plotting L against R directly puts mono on a
    diagonal, so instead the axes are the mid and side signals, (L+R)/sqrt(2) vertical and
    (L-R)/sqrt(2) horizontal. Then a mono signal is a vertical line, a wide stereo mix is a
    fat blob, and one channel inverted is a HORIZONTAL line -- which is a polarity error you
    would otherwise only find by measuring.

    The correlation figure underneath is the same information as a number: +1 mono, 0
    uncorrelated, negative means the channels are fighting and the bass will partly cancel
    acoustically.
    """
    # ~11 ms, not 43. A vectorscope shows the CURRENT trajectory; a longer window overlays so
    # many cycles of broadband material that the figure fills in solid whatever the signal is.
    st = U.spectrum.stereo(_dc.GON_FRAMES) if U.spectrum else None
    if st is None:
        # Draw the empty scope rather than a line of text. Replacing a plot with text resizes
        # the cell, so a dropout used to make the whole panel grid jump.
        mid = side = np.zeros(0, dtype=np.float32)
    else:
        l, r = np.asarray(st[0], float), np.asarray(st[1], float)
        mid = ((l + r) / np.sqrt(2.0)).astype(np.float32)
        side = ((l - r) / np.sqrt(2.0)).astype(np.float32)
    # QUANTISED and EXPAND-ONLY, so the axis genuinely stops moving instead of moving less.
    # A decaying peak hold was the previous attempt and it still tracked the music: peaks
    # arrive every few frames, so anything that follows them at all keeps breathing. Snapping
    # to a power-of-two range and never shrinking during a session means the axis changes a
    # handful of times when playback starts and then never again -- the same pattern the live
    # spectrum's y-range already uses, and it is the one that worked.
    # `1e-4` is also the empty-array guard: max() of an empty array raises, and this panel now
    # renders with no data whenever playback is stopped.
    peak = float(max(np.abs(mid).max() if mid.size else 0.0,
                     np.abs(side).max() if side.size else 0.0, 1e-4))
    while peak > U.gon_lim:
        U.gon_lim *= 2.0
    # Capped, so it has two possible values and is effectively static. Loud material runs
    # outside the view, which is a better trade than an axis that moves: the figure's size is
    # only readable against a scale that stays put.
    lim = min(U.gon_lim, _GON_MAX)
    if st is None:
        corr = 0.0
    else:
        sl, sr = float(np.std(l)), float(np.std(r))
        corr = (float(np.mean((l - l.mean()) * (r - r.mean())) / (sl * sr))
                if sl > 1e-9 and sr > 1e-9 else 0.0)

    implot.push_style_color(implot.Col_.frame_bg, C("panel"))
    implot.push_style_color(implot.Col_.plot_bg, C("plot"))
    implot.push_style_color(implot.Col_.plot_border, C("border"))
    implot.push_style_color(implot.Col_.axis_grid, C("border_soft"))
    if implot.begin_plot("##gon", size, int(implot.Flags_.no_inputs)
                         | int(implot.Flags_.no_legend) | int(implot.Flags_.equal)):
        implot.setup_axes("side (L-R)", "mid (L+R)", 0, 0)
        for ax in (implot.ImAxis_.x1, implot.ImAxis_.y1):
            implot.setup_axis_limits(ax, -lim, lim, int(implot.Cond_.always))
        # Only trace when there is data. plot_line rejects an empty array ("must be 1D and
        # contiguous"), which is what crashed the Playback tab the moment it started rendering
        # the panels with no signal -- the frame harness's fake plot_line accepted it, the
        # real one does not. ascontiguousarray guards the other half of that message, since
        # the stereo tap returns non-contiguous column slices.
        if side.size and mid.size:
            spec = implot.Spec()
            spec.line_color = C("corr", 0.55)
            spec.line_weight = 1.0
            implot.plot_line("##lissajous", np.ascontiguousarray(side),
                             np.ascontiguousarray(mid), spec)
        implot.end_plot()
    implot.pop_style_color(4)
    # The correlation goes in the panel's TITLE, not on a line under the plot: that line did
    # not fit the panel width, and the title is already drawn and has room. Same information,
    # no extra vertical space, and the polarity case -- the one finding here you cannot get
    # any other way without measuring -- is not lost.
    U.gon_corr = None if (U.spectrum and getattr(U.spectrum, "ch", 2) < 2) else corr
def _profile_picker(names, active, has_design, autoloaded, autosave_name, playing=""):
    """Decide what the Playback profile picker shows: (items, index, adopt_name).

    Pure, because it is the part that was wrong twice and the imgui panels have no render
    coverage. `imgui.combo` renders BLANK at index -1, so the rule is that the returned
    index is never -1 while anything is loadable.

    * `adopt_name` is a profile to load, or None. Set only when nothing is loaded AND
      nothing is designed, so the control shows what playback would actually use instead
      of an empty selection. Never over an unsaved design.
    * A state that is loadable but absent from the saved list gets a pseudo-entry at
      index 0: the on-the-fly autosave profile (filtered out of the list), an unsaved
      fresh design, or a profile since deleted.
    """
    names = list(names)
    pseudo = None
    if active and active == autosave_name:
        pseudo = "on-the-fly correction (unsaved)"
    elif active and active not in names:
        pseudo = f"{active} (missing)"
    elif not active and has_design:
        pseudo = "current design (unsaved)"
    items = ([pseudo] + names) if pseudo else names
    off = len(items) - len(names)            # 1 when a pseudo-entry sits at index 0

    # WHAT TO SHOW, in order of authority. The engine's own answer ranks above the saved list's
    # order, and that is the whole point: this machine may have loaded nothing, while the appliance
    # across the room is definitely playing something.
    #
    # Two fixes collided here and produced the bug this ordering removes. `adopt` was taught to
    # prefer the playing profile, but it only fires while `autoloaded` is false -- and the separate
    # never-render-blank guard then fell back to index 0, which is ALPHABETICAL. So with nothing
    # loaded locally and an adopt already attempted, the desktop sat on "2.1 BASS" while the web
    # remote and the engine both said "5.1 UUSI KORJATTU". The knowledge was already in `want`; the
    # display simply did not consult it.
    if pseudo:
        cur = 0
    elif active in names:
        cur = off + names.index(active)      # this machine has loaded one: that is the truth here
    elif playing in names:
        cur = off + names.index(playing)     # nothing loaded, so follow the ENGINE
    elif items:
        cur = 0                              # last resort: never -1, which imgui renders blank
    else:
        cur = -1                             # nothing loadable at all; the caller shows a hint

    # ADOPTING is a real action -- _load_profile_worker runs and pushes to the engine -- so it is
    # deliberately narrower than the display: only when this machine has loaded nothing and
    # designed nothing, and only once (`autoloaded`). It takes what the engine is playing, never
    # the alphabetically first profile: `names[0]` meant every restart loaded whatever sorted
    # first, so choosing a profile, quitting and reopening silently put the old one back.
    want = playing if playing in names else (names[0] if names else None)
    adopt = want if (not active and not has_design and names and not autoloaded) else None
    return items, cur, adopt
def _tab_playback(imgui, implot, C) -> None:
    # Capture and output devices are chosen in Routing, not here. They used to be duplicated
    # as two pulldowns on this tab, but Routing already owns them (same U.pcap_sel/U.pout_sel),
    # and driving a remote engine they listed the LAPTOP's devices -- mixing local and remote.
    # One place, on the machine being configured. A short pointer stands in for the pulldowns.
    from . import plat as _plat
    if _plat.IS_WIN:
        _, U.win_loopback = imgui.checkbox(
            "Capture an output device directly (no virtual cable)", U.win_loopback)
        imgui.text_disabled("WASAPI loopback: captures what the chosen capture device is "
                            "PLAYING, so no VB-CABLE is needed. It must be a different, "
                            "unused output than your playback device, shared-mode only "
                            "(not bit-perfect), and its Windows 'Default format' "
                            "samplerate must match.")
    imgui.spacing()
    imgui.begin_child("p_left", imgui.ImVec2(460, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar)   # controls scroll in their own column
    imgui.push_text_wrap_pos(0.0)                # wrap hint text at the panel edge (no h-scroll)
    _refresh_store()                             # keep the list current
    _section(imgui, C, "Correction profile")
    if U.store_profiles or U.active_profile:
        names = list(U.store_profiles)
        # imgui.combo renders BLANK at index -1, so the control must never be left there.
        # Everything currently loadable that is NOT in the saved list put it there: the
        # on-the-fly autosave profile (which _refresh_store filters out), an unsaved fresh
        # design, or a profile since deleted. So the picker went blank precisely when
        # something WAS active. Give those states their own entry instead of no entry.
        _playing = getattr(_tport(), "profile", "") or ""
        items, cur, adopt = _profile_picker(
            names, U.active_profile, bool(getattr(_design_worker, "corrections", {})),
            U.profile_autoloaded, _AUTOSAVE_PROFILE,
            playing=_playing)
        if adopt and (not (U.remote_host or "").strip() or adopt == _playing):
            U.profile_autoloaded = True
            # engage=False: this is the tab being OPENED, not the user choosing something. See
            # _load_profile_worker -- adopting used to restart the engine from local state and
            # reset its volume, which is a write caused purely by rendering a view.
            _bg(_load_profile_worker, adopt, False)
        active_name = items[cur] if 0 <= cur < len(items) else ""
        avail_w = max(200.0, imgui.get_content_region_avail().x - 8.0)
        card_w = (avail_w - 8.0) / 2.0
        # Pseudo-entry (e.g. unsaved on-the-fly correction) gets a full-width card at top
        off = len(items) - len(names)
        if off > 0:
            _profile_card(imgui, C, "##pcard_pseudo", items[0], "unsaved design",
                          cur == 0, avail_w)
            imgui.spacing()
        for i, nm in enumerate(names):
            meta = _cached_profile_meta(nm) or {}
            tgt = meta.get("target") or "default"
            real = meta.get("realization") or "fir"
            lat = "0 ms" if str(real).startswith("parallel") else "FIR"
            sub = f"{tgt} | {lat}"
            is_act = (nm == active_name)
            if i % 2 == 1:
                imgui.same_line(0.0, 8.0)
            if _profile_card(imgui, C, f"##pcard_{i}", nm, sub, is_act, card_w):
                if names[i] != U.active_profile:
                    _bg(_load_profile_worker, names[i])
        imgui.text_disabled("Click any profile to hot-swap instantly. Manage profiles in the Profiles tab.")
        note = U.stale_note
        if note and note[0] == U.active_profile:
            which = ", ".join(note[1][:4]) + ("..." if len(note[1]) > 4 else "")
            imgui.text_colored(C("warning"),
                               f"> built by older design code ({which}) - rebuild in Profiles")
    else:
        imgui.text_disabled("no saved profiles yet - create one in the Profiles tab")
    if U.active_profile == _AUTOSAVE_PROFILE:
        imgui.text_colored(C("accent"), "> on-the-fly correction active (unsaved - save it in Profiles)")
    imgui.spacing()
    _section(imgui, C, "Dynamic loudness")
    lchg, U.loudness = _switch(imgui, C, "Equal-loudness compensation (tracks volume)", U.loudness)
    if U.loudness:
        imgui.text_disabled("REFERENCE LEVEL")
        imgui.set_next_item_width(-1)
        _, U.loudness_ref = imgui.slider_float("##lref", U.loudness_ref, -50.0, 0.0, "%.0f dB")
        lchg = lchg or imgui.is_item_deactivated_after_edit()
    imgui.text_disabled("boosts bass/treble as you turn the main volume down below the reference")
    if lchg:
        _save_settings()
        _relive_if_playing()                     # apply on the running stream now
    imgui.spacing()
    # WHICH LAYOUT is playing, above the transport rather than buried under it. The routing
    # follows the programme, so a 5.1 setup plays a stereo album as 2.1 with the rears
    # deliberately silent -- and a silent rear has to be distinguishable from a broken one at a
    # glance. Shown whatever the transport is doing, and in the section heading itself so it reads
    # as a statement of fact rather than a note.
    _pg = (_tport().programme or {}) if hasattr(_tport(), "programme") else {}
    if _pg.get("playing"):
        _narrow = bool(_pg.get("narrowed"))
        _section(imgui, C, f"Transport   -   playing as {_pg['playing']}")
        imgui.text_colored(C("warning") if _narrow else C("success"),
                           (f"source is {_pg.get('name')}, so {_pg.get('full')} is narrowed to "
                            f"{_pg['playing']} - the unused speakers are silent on purpose"
                            if _narrow else
                            f"source is {_pg.get('name')} - every speaker in use"))
        if imgui.is_item_hovered():
            imgui.set_tooltip(
                f"{_pg.get('speakers')} speaker(s) driven. Inputs in use: "
                f"{', '.join(_pg.get('inputs') or []) or 'none'}.\n\n"
                "A channel joins the moment it carries anything, and is only dropped after 20 s "
                "of continuous silence, so a quiet scene does not switch the routing.")
    else:
        _section(imgui, C, "Transport")
    run = _running()
    _ensure_live_tap(run)          # tap a remote engine that is already playing (auto-play)
    if U.spectrum is not None:
        U.spectrum.pump()          # release one queued telemetry frame per rendered frame
    w = (imgui.get_content_region_avail().x - 28) / 3
    if _bigbtn(imgui, C, "##pass", "Passthrough", "monitor raw input",
               run == "passthrough", "warning", w):
        _bg(_camilla_worker, "passthrough")
    imgui.same_line()
    if _bigbtn(imgui, C, "##corr", "Corrected", "engage filters",
               run == "corrected", "accent", w):
        _bg(_camilla_worker, "corrected")
    imgui.same_line()
    if _bigbtn(imgui, C, "##stop", "Stop", "halt output", not run, "danger", w):
        _bg(_camilla_worker, "stop")
    imgui.spacing()

    _section(imgui, C, "Output volume")
    mlabel = "Unmute" if U.muted else "Mute"
    if (_primary if U.muted else _secondary)(imgui, C, mlabel + "##mute", imgui.ImVec2(80, 0)):
        U.muted = not U.muted
        _apply_volume()
        _save_settings()
    imgui.same_line()
    # REFLECT the engine's own level rather than imposing this machine's. The appliance persists
    # its master volume and has a physical knob on it, so the number in the engine is the truth and
    # this slider is a view of it -- it was write-only before, so the desktop showed a level the
    # room was not playing at, and the next action pushed that stale value back over the knob's.
    #
    # Only while the slider is idle, and only for a difference worth showing: adopting mid-drag
    # would fight the user's hand, and the engine echoes what we set, so the two converge.
    _eng_vol = getattr(_tport(), "volume_db", None)
    if (_eng_vol is not None and not U.muted and not imgui.is_any_item_active()
            and abs(float(_eng_vol) - float(U.volume)) > 0.05):
        U.volume = float(_eng_vol)
    imgui.set_next_item_width(imgui.get_content_region_avail().x - 108)
    disp = "muted" if U.muted else "%.1f dB"
    ch, U.volume = imgui.slider_float("##vol", U.volume, -60.0, 0.0, disp)
    if ch:
        if U.muted:                              # dragging the slider un-mutes
            U.muted = False
        _apply_volume()
        _save_settings()
    imgui.same_line()
    if _secondary(imgui, C, "0 dB##vol0", imgui.ImVec2(60, 0)):
        U.volume, U.muted = 0.0, False
        _apply_volume()
        _save_settings()
    hr = _tport().headroom_db
    if U.loudness:
        imgui.text_disabled(f"below {U.loudness_ref:.0f} dB loudness boosts bass/treble · headroom {hr:.1f} dB")
    else:
        imgui.text_disabled(f"mirrors physical knob · clip-safety headroom {hr:.1f} dB (auto-managed)")
    imgui.spacing()
    if run == "corrected":
        dot, lbl, sub = "accent", "CORRECTED", "Correction filters engaged"
    elif run == "passthrough":
        dot, lbl, sub = "warning", "PASSTHROUGH", "Uncorrected - monitoring raw room response"
    elif _cam_error():
        dot, lbl, sub = "danger", "ERROR", _cam_error()
    else:
        dot, lbl, sub = "muted", "STOPPED", "No signal routed to output"
    imgui.text_colored(C(dot), "*")
    imgui.same_line()
    imgui.text(lbl)
    if run == "corrected":
        # the single most useful fact on this screen, and it was missing
        prof = U.active_profile or "(unsaved on-the-fly correction)"
        if prof == _AUTOSAVE_PROFILE:
            prof = "on-the-fly correction (unsaved)"
        imgui.text_colored(C("accent"), "playing: " + prof)
        # WHICH LAYOUT is playing, as distinct from which the routing describes. The appliance
        # follows the programme -- a stereo album on a 5.1 routing collapses to 2.1 so a derived
        # centre is not folded into the fronts -- and without saying so, a silent rear reads as a
        # broken speaker rather than as the system doing its job.
        pg = (_tport().programme or {}) if hasattr(_tport(), "programme") else {}
        if pg.get("playing"):
            # The layout being DRIVEN, stated plainly and always -- not only when it narrows. A
            # rear that is deliberately silent has to be distinguishable from a broken one, and
            # that is only readable if the normal case says so too.
            narrowed = bool(pg.get("narrowed"))
            imgui.text_colored(C("warning") if narrowed else C("success"),
                               f"routing: {pg['playing']}"
                               + (f"  (source is {pg.get('name')}, "
                                  f"so {pg.get('full')} is narrowed)" if narrowed
                                  else f"  (source is {pg.get('name')})"))
            if imgui.is_item_hovered():
                imgui.set_tooltip(
                    f"{pg.get('speakers')} speaker(s) driven. The routing follows the programme: a "
                    f"channel is adopted the instant it carries anything, and only dropped after "
                    f"20 s of continuous silence, so a quiet scene does not switch it. Inputs in "
                    f"use: {', '.join(pg.get('inputs') or []) or 'none'}.")
        det = []
        if U.realization != "fir":
            det.append(U.realization)
        if _tport().headroom_db > 0.1:
            det.append(f"peaks +{_tport().headroom_db:.1f} dB")
        if det:
            imgui.text_disabled(" - ".join(det))
    imgui.text_disabled(sub)
    if _tport().headroom_db > 0.1:
        imgui.text_disabled(f"loudness-matched to source; bass peaks +{_tport().headroom_db:.1f} dB "
                            "held by the limiter")
    if U.clipped > 0:
        imgui.text_colored(C("danger"), f"{U.clipped} clipped samples")

    imgui.pop_text_wrap_pos()
    imgui.end_child()                            # end left controls column
    imgui.same_line()
    imgui.begin_child("p_right", imgui.ImVec2(0, 0))
    # meter bridge — input (from apps) and output (to speakers), both live
    # Exactly half the column each, so the pair spans the same width as the plots
    # below them (a fixed max width left them visibly narrower than the graphs).
    mw = max(160.0, (imgui.get_content_region_avail().x - 14) / 2)
    # Height must NOT depend on the width. It used to, and that closed a feedback loop:
    # the live plot below fills the remaining space, so content exactly filled the
    # column; a scrollbar appearing shrank the available width, which shrank the meter
    # height, which removed the scrollbar again - visible as continuous jitter during
    # playback. A constant height breaks the loop.
    mh = 152.0
    imgui.begin_group()
    imgui.text_disabled("INPUT  -  from apps")
    _vu_analog(imgui, C, U.level, w=mw, h=mh, key="in")
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_disabled("OUTPUT  -  to speakers")
    _vu_analog(imgui, C, U.play_level, w=mw, h=mh, key="out")
    imgui.end_group()
    imgui.spacing()
    imgui.spacing()
    # Side by side under the meters, not stacked: splitting the height gave each plot ~150 px
    # once the meter bridge and two section headers were paid for, which is too short to read
    # a spectrum in. Sharing the WIDTH instead lets both keep the full remaining height.
    # Four live panels in a 2x2 grid, and no correction-result hero here. The hero is a
    # property of the DESIGN, not of what is playing, and it is already shown in Correct and in
    # Profiles; giving its space to two more live instruments is a straight trade up for a view
    # whose whole job is watching audio go past.
    #
    # Rows split the remaining height, columns the width. Both halves are measured, so nothing
    # depends on predicting chrome -- which is what produced three layout regressions in a row.
    # The panels render ALWAYS, empty when there is nothing to show. They used to be replaced
    # by a line of text whenever the signal dropped or playback stopped, so the view rearranged
    # itself exactly when you were watching it -- and a momentary dropout made the whole 2x2
    # grid vanish and come back.
    b = U.spectrum.bands() if U.spectrum else None
    series: list = []
    if b is not None:
        f, unc = b
        series = [("uncorrected", (f, unc), "muted", 1.5)]
        corrs = getattr(_design_worker, "corrections", {})
        shown = unc
        if corrs and run == "corrected":
            from .monitor import corrected_bands
            shown = corrected_bands(f, unc, corrs)
            series.append(("corrected", (f, shown), "corr", 2.0))
        # Expand-only auto-range, floored: a quiet band in a normalised programme spectrum
        # can sit 90 dB down, and because the range only ever grows, one quiet passage
        # would pin the axis there for the rest of the session.
        band = (f >= 20) & (f <= 20000)
        for _, (_, ys), *_ in series:
            yb = np.asarray(ys)[band]
            yb = yb[np.isfinite(yb)]
            if yb.size:
                U.live_ylim[0] = max(_dc.LIVE_YLIM_FLOOR_DB, min(U.live_ylim[0],
                                                math.floor(float(yb.min()) / 3) * 3 - 3))
                U.live_ylim[1] = max(U.live_ylim[1], math.ceil(float(yb.max()) / 3) * 3 + 3)
        _waterfall_push(f, shown)
    elif U.spectrum is not None:
        # A tap exists but hears nothing. Push a SILENCE row rather than nothing: exactly one
        # row per frame is what makes the scroll smooth, and skipping the push froze the
        # picture for as many frames as the dropout lasted. The floor is also truthful -- the
        # gate trips below -70 dBFS -- and reads as the dark band it should be.
        _waterfall_push(_WF_GRID, np.full(_WF_GRID.size, -60.0))
    else:
        # No tap at all (playback stopped). Forget history so the next session starts clean,
        # and reset ranges grown by the previous programme.
        U.wf.clear(); U.wf_t.clear(); U.wf_next = None
        U.live_ylim = list(_dc.LIVE_YLIM_INIT)
        U.gon_lim = _dc.GON_INIT

    quiet = "" if b is not None else (
        "  -  no signal" if U.spectrum is not None else "  -  not playing")
    colw = max(200.0, (imgui.get_content_region_avail().x - 10.0) / 2.0)
    hdr = imgui.get_text_line_height_with_spacing() + imgui.get_style().item_spacing.y
    rowh = max(150.0, (imgui.get_content_region_avail().y - 2.0 * hdr
                       - imgui.get_style().item_spacing.y) / 2.0)

    def cell(title, draw):
        imgui.begin_group()
        _section(imgui, C, title)
        draw(imgui.ImVec2(colw, rowh))
        imgui.end_group()

    cell("Live spectrum" + quiet, lambda sz: _styled_plot(
        implot, imgui, C, "##live", sz, series, ylim=tuple(U.live_ylim),
        yalways=True, no_inputs=True, legend_loc=implot.Location_.south_east))
    imgui.same_line()
    cell(f"Waterfall - {_wf_span_s():.1f} s of history",
         lambda sz: _waterfall(implot, imgui, C, sz, tuple(U.live_ylim)))
    cell("Spectrogram - decay over time",
         lambda sz: _spectrogram(implot, imgui, C, sz))
    imgui.same_line()
    _gc = U.gon_corr
    _gtitle = ("Goniometer" + quiet if b is None else
               "Goniometer - capture is mono" if _gc is None else
               f"Goniometer - correlation {_gc:+.2f}"
               + ("  CHECK POLARITY" if _gc < _dc.GON_POLARITY_DB else
                  "  wide" if _gc < _dc.GON_WIDE else
                  "  mono" if _gc > _dc.GON_MONO else ""))
    cell(_gtitle, lambda sz: _goniometer(implot, imgui, C, sz))
    imgui.end_child()
def _hw_output_name() -> str:
    """The playback device label for the instance being configured (U.hw_devices). Same reason
    as _hw_input_name: name the machine that PLAYS, not the local list, matched by the config's
    stored device rather than a UI index."""
    devs = [d for d in (U.hw_devices or []) if d.get("out", 0) > 0]
    if not devs:
        return ""
    want = U.hw.playback_device if U.hw is not None else ""
    d = next((x for x in devs if x.get("name", "") == want), devs[0])
    return d.get("name", "")
