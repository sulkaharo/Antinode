"""Per-seat corrected views: magnitude and excess phase, one curve per mic position.

Runs the real numerics, because the interesting failure here was conceptual and only running
it found it: the first version asserted per-seat residual > coherent residual as a law, and a
minimum-phase synthetic room disproved it immediately (a seat whose excess phase is genuinely
~zero sits BELOW the coherent curve). The tests therefore build genuinely non-minimum-phase
seats (reflection louder than the direct sound) when they need per-seat excess to exist.
"""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import gui_imgui as g   # noqa: E402

FS = 48000


def _seats(n=3, nonmin=True, seed=1):
    """Synthetic seat IRs sharing a speaker, each with its own reflection."""
    rng = np.random.default_rng(seed)
    out = []
    for k in range(n):
        ir = np.zeros(8192)
        if nonmin:
            ir[64] = 0.7
            ir[64 + 180 + 70 * k] = 0.85     # louder than direct: non-minimum-phase
        else:
            ir[64] = 1.0
            ir[64 + 180 + 70 * k] = 0.35     # quieter than direct: (near) minimum-phase
        ir[300:2000] += 0.02 * rng.standard_normal(1700) * np.exp(-np.arange(1700) / 500)
        out.append(ir)
    return out


def _fir():
    """A short real correction, designed once for the module."""
    if not hasattr(_fir, "c"):
        from corrector.design import design_channel
        _fir.c = design_channel(_seats(), FS, taps=4096)
    return _fir.c.fir


def test_fill_produces_one_curve_per_seat():
    irs = _seats(3)
    g._fill_seat_graphs(0, irs, _fir(), FS)
    sd = g.U.seats.get(0)
    assert sd is not None
    assert len(sd["mags"]) == 3 and len(sd["phs"]) == 3
    for m in sd["mags"]:
        assert len(m) == len(sd["f"])
        assert np.all(np.isfinite(m))
    for p in sd["phs"]:
        assert len(p) == len(sd["pf"])
    assert len(sd["cd"]) == len(sd["cf"])


def test_single_seat_produces_no_entry():
    """One seat has no seat-to-seat story to tell; the view must simply not appear."""
    g._fill_seat_graphs(5, [_seats(1)[0]], _fir(), FS)
    assert 5 not in g.U.seats


def test_magnitudes_are_level_normalised():
    """Each seat is normalised to its own midrange, so the overlay shows shape differences
    between chairs rather than mic distance. A copy of a seat at -12 dB must land on top of
    the original, not 12 dB below it."""
    irs = _seats(2)
    irs.append(irs[0] * 0.25)                    # same seat, mic 12 dB farther
    g._fill_seat_graphs(0, irs, _fir(), FS)
    sd = g.U.seats[0]
    assert np.allclose(sd["mags"][0], sd["mags"][2], atol=0.1), (
        "a pure level difference between seats leaked into the overlay")


def test_seats_actually_differ_and_straddle_the_coherent_curve_correctly():
    """The physics the plot exists to show, on seats that genuinely have excess phase:
    different chairs have different residuals, and their mean exceeds the coherent
    (all-agree) residual, since the coherent part is what the correction targets."""
    irs = _seats(3, nonmin=True)
    g._fill_seat_graphs(0, irs, _fir(), FS)
    sd = g.U.seats[0]
    per_seat = [float(np.nanmean(p)) for p in sd["phs"]]
    coh = float(np.nanmean(sd["cd"]))
    assert len({round(x, 1) for x in per_seat}) > 1, "seats came out identical"
    assert float(np.mean(per_seat)) > coh, (per_seat, coh)


def test_minimum_phase_seats_may_sit_below_coherent():
    """The counterexample that broke the first version's assertion: near-minimum-phase seats
    have ~zero excess phase of their own, legitimately below the coherent curve. The fill
    must not 'correct' this, and nothing in the UI may promise a direction."""
    irs = _seats(3, nonmin=False)
    g._fill_seat_graphs(0, irs, _fir(), FS)
    sd = g.U.seats[0]
    per_seat = [float(np.nanmean(p)) for p in sd["phs"]]
    assert all(x < 5.0 for x in per_seat), (
        f"near-minimum-phase seats should have tiny per-seat excess, got {per_seat}")
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"), encoding="utf-8").read()
    assert "sit far above" not in src, "the caption still promises a direction"


def test_a_failed_fill_is_absent_not_broken():
    """Best-effort like every other diagnostic: garbage in -> no entry, never an exception
    that could stop a design or a profile load."""
    g.U.seats[7] = {"stale": True}
    g._fill_seat_graphs(7, [np.zeros(4), np.zeros(4)], np.array([]), FS)
    assert 7 not in g.U.seats, "a failed fill must also clear a stale entry"


def test_the_views_are_wired_into_the_graph_column():
    import ast
    import glob
    # The Correct/Profiles graph code lives in feature modules now; scan the whole gui package.
    files = sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py")))
    code = "\n".join(l for f in files for l in open(f, encoding="utf-8").read().splitlines()
                     if not l.strip().startswith("#"))
    assert '"Seats: level", "Seats: phase"' in code, "the secondary views are not offered"
    assert code.count("U.seats[ch]") >= 2, "the views do not read the seat data"
    # Both graph-fill sites must populate it, or Profiles and fresh designs diverge. Parse each
    # file separately (a concatenation would break on non-leading `from __future__` imports).
    fills = sum(len([n for n in ast.walk(ast.parse(open(f, encoding="utf-8").read()))
                     if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_fill_seat_graphs"])
                for f in files)
    assert fills >= 2, "only one of the two graph-fill paths populates seat data"
