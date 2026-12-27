"""The Suite tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations


from .gui_imgui import (  # shared helpers, resolved at render time (no cycle)
    U, _SUITE_COLS, _bg, _lab_build_worker, _lab_key, _lab_play_worker, _lab_save_worker,
    _primary, _running, _secondary, _section, _suite_name, design_channel, run, suite_axes,
    targets_name)


def _suite_default_axes() -> dict:
    """Start with the shipping configuration plus the one alternative most worth
    hearing, rather than the full cross product - which is 24 designs before anyone has
    chosen anything."""
    return {"realization": {"fir", "parallel"},
            "source_domain": {"steady-state"}, "refine": {"erb-bounded"},
            # the target currently chosen, so adding this axis did not multiply the default
            "target": {targets_name()},
            # BOTH phase windows by default. This is the newest choice and the only one
            # with a clear measured difference and no listening verdict yet (85 ms vs
            # 22 ms latency, 18 -> 9 dB auditory pre-echo), so leaving it out of the
            # default run made the one comparison worth doing the one you had to know to
            # ask for. Costs one extra design; the parallel row is unaffected.
            "excess_fdw": {"audibility", "cycles"},
            "inversion": {""},
            "pair_match": {True}, "modal_enabled": {True}}
def _suite_permutations() -> list[dict]:
    import itertools
    axes = U.suite_axes or _suite_default_axes()
    keys = [k for k, _lbl, _vals in suite_axes()]
    chosen = [sorted(axes.get(k, set()), key=repr) or [None] for k in keys]
    out, seen = [], set()
    for combo in itertools.product(*chosen):
        d = {k: v for k, v in zip(keys, combo) if v is not None}
        if not d:
            continue
        # The inversion axis only exists in the FIR path - the parallel realisations
        # solve for their numerators instead, so pairing them with it produced two
        # profiles with byte-identical filters. Identical filters also hot-swap without
        # interrupting playback, which makes a profile switch look like it did nothing.
        if d.get("realization", "fir") != "fir":
            d.pop("inversion", None)
            d.pop("excess_fdw", None)
            d.pop("source_domain", None)   # substitutes a measurement into design_channel
        key = tuple(sorted((k, repr(v)) for k, v in d.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out
def _tab_suite(imgui, implot, C) -> None:
    """The Lab: build candidate corrections on demand, audition them here, keep the winner.

    It used to run every combination at once and write each one to disk as a "suite: ..."
    profile whether you wanted it or not, then send you to Playback to hear them. Now a
    combination is a row: build it when you want it, play it without saving it, and save
    only the one you settle on. Built candidates stay cached in memory, so going back to
    one you already heard is instant.
    """
    if not U.suite_axes:
        U.suite_axes = _suite_default_axes()
    # The Build button is OUTSIDE the scrolling child on purpose. It used to live at the
    # bottom of a long scrolling list of axes, so the primary action scrolled away and you
    # had to hunt for it. Pinned above the columns instead, with the count beside it.
    perms = _suite_permutations()
    n = len(perms)
    built = sum(1 for p in perms if _lab_key(p) in U.lab)
    dis = bool(U.busy) or not U.positions
    imgui.begin_group()
    if _primary(imgui, C, f"Build {n - built} missing##buildall", imgui.ImVec2(240, 38)) \
            and not dis and n > built:
        _bg(_lab_build_worker, perms)
    imgui.same_line()
    if U.lab and _secondary(imgui, C, "Discard built##labclear", imgui.ImVec2(150, 38)) \
            and not U.busy:
        U.lab, U.lab_playing = {}, ""
        U.status = "discarded the cached candidates"
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(C("accent") if n <= 12 else C("warning"),
                       f"{n} combination(s) to compare, {built} built")
    imgui.text_disabled(f"source: {U.meas_name or 'live'} - {len(U.positions)} position(s)"
                        f", target {targets_name()}")
    imgui.end_group()
    imgui.end_group()
    if not U.positions:
        imgui.text_colored(C("warning"), "capture or load a measurement first")
    elif U.busy:
        imgui.text_disabled(U.busy)
    imgui.spacing()
    if imgui.begin_child("s_left", imgui.ImVec2(360, 0), 0,
                          imgui.WindowFlags_.always_vertical_scrollbar):
        _section(imgui, C, "What to compare")
        imgui.push_text_wrap_pos(0.0)
        # One box per axis, each stating how many of its values are on and what that does to
        # the combination count. Flat lists of buttons gave no clue that the axes MULTIPLY —
        # picking a second value anywhere doubles the work, and nothing said so.
        imgui.text_disabled("each box is one choice; the boxes MULTIPLY, so turning on a "
                            "second value in any box doubles the number of combinations")
        for key, label, vals in suite_axes():
            sel = U.suite_axes.setdefault(key, set())
            on_n = sum(1 for v, _s, _h in vals if v in sel)
            imgui.spacing()
            if not imgui.begin_table(f"##ax{key}", 1,
                                     int(imgui.TableFlags_.borders)
                                     | int(imgui.TableFlags_.row_bg)):
                continue
            imgui.table_next_row()
            imgui.table_next_column()
            imgui.text_colored(C("text"), label.upper())
            imgui.same_line()
            imgui.text_colored(C("accent") if on_n > 1 else C("muted"),
                               f"x{on_n}" if on_n > 1 else "fixed")
            for v, short, hint in vals:
                imgui.table_next_row()
                imgui.table_next_column()
                on = v in sel
                if (_primary if on else _secondary)(imgui, C, f"{short}##sx{key}{short}",
                                                    imgui.ImVec2(-1, 0)):
                    sel.symmetric_difference_update({v})
                    if not sel:                    # never leave an axis empty
                        sel.add(v)
                if on:
                    imgui.text_disabled(hint)
            imgui.end_table()
        imgui.spacing()
        imgui.text_disabled("nothing is written to disk until you press Save on a row")
        imgui.pop_text_wrap_pos()
    imgui.end_child()
    imgui.same_line()
    if imgui.begin_child("s_right", imgui.ImVec2(0, 0)):
        _lab_table(imgui, C)
    imgui.end_child()
def _lab_table(imgui, C) -> None:
    _section(imgui, C, "Candidates")
    perms = _suite_permutations()
    if not perms:
        imgui.text_disabled("choose at least one value per axis on the left")
        return
    # A real imgui table, not text padded with same_line(): the old fixed-width layout came
    # to ~130 characters and was a large part of why the window scrolled sideways. This
    # scrolls inside itself instead.
    cols = [("combination", 210.0)] + [(h, 78.0) for _k, h, _l, _f in _SUITE_COLS] \
        + [("", 190.0)]
    flags = (int(imgui.TableFlags_.borders_inner_h) | int(imgui.TableFlags_.row_bg)
             | int(imgui.TableFlags_.scroll_x) | int(imgui.TableFlags_.scroll_y)
             | int(imgui.TableFlags_.resizable))
    rows = [(p, U.lab.get(_lab_key(p))) for p in perms]
    best = {}
    for k, _h, lower, _f in _SUITE_COLS:
        if not lower:
            continue
        vals = [e["met"].get(k) for _p, e in rows
                if e and "met" in e and e["met"].get(k) is not None]
        if vals:
            best[k] = min(vals)
    if not imgui.begin_table("##lab", len(cols), flags):
        return
    for name, w in cols:
        imgui.table_setup_column(name, int(imgui.TableColumnFlags_.width_fixed), w)
    imgui.table_headers_row()
    for perm, entry in rows:
        key, name = _lab_key(perm), _suite_name(perm)
        imgui.table_next_row()
        imgui.table_next_column()
        playing = U.lab_playing == key and _running() == "corrected"
        imgui.text_colored(C("accent") if playing else C("text"),
                           ("> " if playing else "") + name[:34])
        if entry and entry.get("saved"):
            imgui.text_colored(C("success"), "  saved")
        for k, _h, lower, fmt in _SUITE_COLS:
            imgui.table_next_column()
            v = (entry or {}).get("met", {}).get(k) if entry else None
            if entry and "error" in entry:
                imgui.text_colored(C("danger"), "-")
            elif v is None:
                imgui.text_disabled("-")
            else:
                hit = lower and k in best and abs(v - best[k]) < 1e-9
                imgui.text_colored(C("success") if hit else C("muted"), fmt.format(v))
        imgui.table_next_column()
        dis = bool(U.busy) or not U.positions
        if entry is None:
            if _secondary(imgui, C, f"Build##b{key}", imgui.ImVec2(58, 0)) and not dis:
                _bg(_lab_build_worker, [perm])
        elif "error" in entry:
            if _secondary(imgui, C, f"Retry##b{key}", imgui.ImVec2(58, 0)) and not dis:
                U.lab.pop(key, None)
                _bg(_lab_build_worker, [perm])
        else:
            if (_primary if playing else _secondary)(
                    imgui, C, f"Play##p{key}", imgui.ImVec2(58, 0)) and not dis:
                _bg(_lab_play_worker, key)
            imgui.same_line()
            if _secondary(imgui, C, f"Save##s{key}", imgui.ImVec2(58, 0)) and not dis:
                _bg(_lab_save_worker, key)
    imgui.end_table()
    if any(e and "error" in e for _p, e in rows):
        imgui.spacing()
        for perm, e in rows:
            if e and "error" in e:
                imgui.text_colored(C("danger"), f"{_suite_name(perm)}: {e['error'][:90]}")
    imgui.spacing()
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled("Play engages a candidate straight from memory - no profile is "
                        "written, and switching back to one you already built is instant. "
                        "Green is best in column. Flatness is not the whole story: the "
                        "phase variants trade magnitude accuracy for group delay, and modal "
                        "decay control changes ringing without moving these numbers much.")
    imgui.pop_text_wrap_pos()
