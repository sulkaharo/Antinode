"""Crossover alignment from measured arrivals, and plugin isolation.

These two things are tested together because they are the same change: the shipped
project aligns the low-frequency path from a measurement at the listening position
rather than by searching a set of seats, and the search-based stage now lives in an
optional package that is absent unless someone installs it.
"""

import numpy as np

from corrector import algorithms, plugins
from corrector.lfalign import align_crossover, group_delay_ms
from tests.test_design import make_room

FS = 48_000


def _delayed_impulse(n=8192, delay=0, gain=1.0):
    h = np.zeros(n)
    h[int(delay)] = gain
    return h


def test_group_delay_of_a_pure_delay():
    """A pure delay of D samples must read as D/fs ms in the bass band."""
    for d in (0, 64, 480):
        gd = group_delay_ms(_delayed_impulse(4096, d), FS)
        assert abs(gd - d / FS * 1e3) < 0.05, f"delay {d}: got {gd:.3f} ms"


def test_alignment_recovers_a_known_filter_delay():
    """If the mains' filter is late by a known amount relative to the LF filter, the
    LF path must be delayed by that amount to line them up."""
    seat = {0: make_room(55, 8, 95), 1: make_room(58, 8, 92)}
    extra = 240                                  # samples of extra delay on the mains
    mains = {c: _delayed_impulse(4096, extra) for c in (0, 1)}
    lf = {c: _delayed_impulse(4096, 0) for c in (0, 1)}
    delay_ms, invert, ok, detail = align_crossover(seat, mains, lf, FS, f_xo=120.0)
    assert abs(delay_ms - extra / FS * 1e3) < 0.2, (
        f"expected ~{extra / FS * 1e3:.2f} ms of LF delay, got {delay_ms:.2f}")
    assert isinstance(invert, bool) and isinstance(ok, bool)
    assert "crossover_dip_db" in detail and "arrival_ms" in detail


def test_alignment_needs_no_extra_delay_when_paths_match():
    seat = {0: make_room(55, 8, 95), 1: make_room(58, 8, 92)}
    same = {c: _delayed_impulse(4096, 128) for c in (0, 1)}
    delay_ms, _invert, _ok, detail = align_crossover(seat, same, dict(same), FS, 120.0)
    assert delay_ms < 0.2, f"matched paths should need no delay, got {delay_ms:.2f} ms"
    assert detail["mains_delay_ms"] < 0.2


def test_polarity_inversion_is_detected():
    """An inverted low-frequency path must be flagged, since the crossover would
    cancel rather than sum."""
    seat = {0: make_room(52, 8, 95), 1: make_room(52, 8, 95)}
    mains = {c: _delayed_impulse(4096, 0) for c in (0, 1)}
    good = {c: _delayed_impulse(4096, 0) for c in (0, 1)}
    bad = {c: _delayed_impulse(4096, 0, gain=-1.0) for c in (0, 1)}
    assert align_crossover(seat, mains, good, FS, 120.0)[1] is False
    assert align_crossover(seat, mains, bad, FS, 120.0)[1] is True


def test_alignment_declines_without_a_measurement():
    delay, invert, ok, detail = align_crossover({}, {}, {}, FS, 120.0)
    assert ok is False and delay == 0.0 and "reason" in detail


def test_shipped_package_has_no_seat_fitting_stage():
    """The distributed project must not contain the least-squares-over-seats stage.
    It is available only if someone installs the research plugin, which is the point
    of the split — so this test asserts absence in a clean environment."""
    ids = [v.variant for v in algorithms.variants("lf_multisource")]
    assert ids, "there must still be at least one low-frequency stage"
    assert "ls-seats" not in ids, (
        "ls-seats is registered in the shipped package; it belongs in the optional "
        "research plugin")
    # and the shipped default must be one of the stages we actually ship
    from corrector.gui_imgui import U
    assert U.lf_algo in ids or U.lf_algo == "mode-null"


def test_plugin_loader_survives_a_missing_or_broken_plugin():
    """A plugin the user asked for but does not have must not break startup — it is
    reported instead."""
    import os
    before_failed = len(plugins.FAILED)
    os.environ["ANTINODE_PLUGINS"] = "definitely_not_installed_xyz"
    try:
        plugins.load_plugins()
    finally:
        os.environ.pop("ANTINODE_PLUGINS", None)
    assert len(plugins.FAILED) > before_failed
    assert "definitely_not_installed_xyz" in plugins.status()
