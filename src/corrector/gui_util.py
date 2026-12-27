"""Small shared view helpers used across the GUI tabs and plots: the selected speaker layout,
channel-group labels, mic-calibration loading, and channel colours.

Leaf module in the gui split -- depends on gui_core (U) and, lazily, layouts/calibration; nothing
here depends back on gui_imgui. Re-exported from gui_imgui so call sites are unchanged.
"""
from __future__ import annotations

import os

from .gui_core import U


def _layout():
    """The selected Layout object, or None under "custom"."""
    from . import layouts
    return layouts.get(U.layout)


def _channel_name(ch: int) -> str:
    """What to call output `ch`. The ROUTING's own name first.

    Reported while correcting a seven-speaker room: "Correction UI didn't know how to name all the
    channels". It asked the named LAYOUT, and a system with seven outputs and a subwoofer is not
    one: `layouts.infer` returns "custom" for it, because the table jumps from 5.1 to 7.1 and 7.1
    means eight channels. `_layout()` then returned None and the fallback named only three.

    Worse than unnamed. The fallback was {0: "L", 1: "R", 2: "Sub"}, which is right for a 2.1 and
    wrong for anything wider -- on this room it labelled output 2 "Sub" when 2 is the REAR LEFT and
    the subwoofer is output 4. A correction panel that points at the wrong speaker is not a
    cosmetic problem.

    The routing already holds the answer: the user named these outputs FL, FR, RL, RR, SUB, SL, SR
    when they wired them, and it has a name for every output whether or not a layout covers the
    shape. Asked of the machine that PLAYS, so the labels describe the speakers being corrected
    rather than whichever instance the Routing tab happens to show.
    """
    from .gui_core import engine_routing
    try:
        cfg = engine_routing(cached_ok=True)          # render path: never a network call
        if cfg is not None:
            st = cfg.strip(int(ch))
            name = str(getattr(st, "name", "") or "").strip()
            if name:
                return name
    except Exception:
        pass
    lay = _layout()
    if lay is not None:
        return lay.label(int(ch))
    # Only for a system narrow enough that these are the channels it can have. Beyond that the
    # guess is what mislabelled a rear speaker as the subwoofer.
    return {0: "L", 1: "R", 2: "Sub"}.get(int(ch), str(ch))


def _group_label(chans: list[int]) -> str:
    return "+".join(_channel_name(c) for c in chans)


#: How far below a channel's own peak still counts as "this channel is working here". A crossover
#: corner is -6 dB and an LR4 is -24 dB an octave out, so 25 dB reaches comfortably past the corner
#: without admitting the stopband, where the numbers are the filter rather than the room.
DISPLAY_FLOOR_DB = 25.0


def display_band(freqs, db, floor_db: float = DISPLAY_FLOOR_DB) -> tuple:
    """(lo_hz, hi_hz) worth SHOWING for one channel, from its own response.

    A subwoofer's plots were drawn over the same 20 Hz - 20 kHz as a full-range channel, so nine
    tenths of every graph was stopband: the y-axis stretched to cover 60 dB of rolloff and squashed
    the actual response into a band at the top, group delay and excess phase were plotted across a
    region where they are the filter's ringing rather than the room's behaviour, and the whole thing
    read as a broken measurement. Reported as "the SUB graph uses same dB scale as FR and FL even
    when the data is out of bounds. The group delay, excess phase and waterfall graphs look odd for
    the sub too".

    Derived from the DATA rather than from the crossover settings, so it is right for a channel
    whose routing is not to hand -- an old measurement, or one made on another machine -- and for a
    driver that rolls off on its own without anyone filtering it. A channel that works everywhere
    gets the full span back, so nothing changes for the ordinary case.
    """
    import numpy as _np
    f = _np.asarray(freqs, float)
    y = _np.asarray(db, float)
    m = _np.isfinite(y) & (f > 0)
    if not m.any():
        return (20.0, 20000.0)
    f, y = f[m], y[m]
    strong = y >= (float(y.max()) - float(floor_db))
    if not strong.any():
        return (20.0, 20000.0)
    lo = max(20.0, float(f[strong][0]))
    hi = min(20000.0, float(f[strong][-1]))
    # Half an octave of margin, so the corner itself is visible rather than sitting on the frame.
    lo, hi = max(20.0, lo / 1.41), min(20000.0, hi * 1.41)
    return (lo, hi) if hi > lo * 1.2 else (20.0, 20000.0)


_CAL_CACHE: dict = {}


def _load_cal(path: str):
    """Load (and cache by path+mtime) a UMIK-1 calibration file, or None."""
    if not path:
        return None
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if key not in _CAL_CACHE:
        from .calibration import load_umik
        try:
            _CAL_CACHE[key] = load_umik(path)
        except Exception:
            _CAL_CACHE[key] = None
    return _CAL_CACHE[key]


#: Eight hues chosen to be distinct from each other AND from LR, the summed group's colour. Built
#: from semantic names before -- "success", "warning", "corr" and so on -- which quietly gave three
#: pairs of channels the same hex, and gave channel 2 (the subwoofer on a 2.1) exactly the colour of
#: the FL+FR sum drawn next to it.
_CHAN_COLS = ("ch0", "ch1", "ch2", "ch3", "ch4", "ch5", "ch6", "ch7")


def _chan_color(i: int, label: str) -> str:
    """Colour for channel `i` of the frequency-response plot. A summed group (label with a
    "+") is always green so it reads as the mix; everything else cycles the palette by
    position, which is what keeps a multichannel plot from collapsing to one colour."""
    return "LR" if "+" in label else _CHAN_COLS[i % len(_CHAN_COLS)]
