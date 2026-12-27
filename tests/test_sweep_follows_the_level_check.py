"""The sweep is played at a level the level check MEASURED, not a constant nobody chose.

Reported, while calibrating: "after measuring the pink noise the sweep volume was excessively
high", and "the playback volume affects the calibration".

Both are the same gap. `_do_measure` never set `excitation_dbfs`, so the appliance fell back to a
fixed `amplitude = 0.5` -- about -9 dBFS RMS -- while the pink-noise stage normally settles at
-40 dBFS. Two stages of one measurement with unrelated levels, and the quieter one had just
finished measuring exactly how hard this room needs to be driven. The step was ~31 dB, which is
about 35x in amplitude.

It also made the calibration depend on the volume knob in a way it should not: the probe adapts to
the master gain and the sweep did not, so the gap between them was wherever the knob happened to be.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector.gui_workers import (  # noqa: E402
    SWEEP_CEIL_DBFS, SWEEP_FLOOR_DBFS, SWEEP_OVER_PROBE_DB, sweep_level_dbfs)


def test_the_ordinary_case_is_much_quieter_than_it_was():
    """A probe that settles at its starting level is the common case, and was the loud one."""
    from corrector.pinknoise import START_DBFS
    got = sweep_level_dbfs(START_DBFS)
    assert got < SWEEP_CEIL_DBFS - 15.0, (
        f"a probe settling at {START_DBFS} dBFS still sweeps at {got} dBFS")


def test_it_can_never_be_louder_than_the_old_fixed_level():
    """The safety property. Whatever the probe reports, this change only ever reduces the level."""
    for probe in range(-60, 1):
        assert sweep_level_dbfs(float(probe)) <= SWEEP_CEIL_DBFS, probe


def test_it_can_never_be_so_quiet_that_the_sweep_is_noise():
    for probe in range(-120, 1):
        assert sweep_level_dbfs(float(probe)) >= SWEEP_FLOOR_DBFS, probe


def test_it_tracks_the_probe_between_the_limits():
    """This is what makes it independent of the volume knob: the probe adapts, so the sweep does."""
    a, b = -40.0, -34.0
    assert sweep_level_dbfs(b) - sweep_level_dbfs(a) == b - a, (
        "the sweep did not follow the level check, so the two stages can still drift apart")


def test_the_margin_is_above_the_probe_not_below_it():
    """The probe measures the DIRECT sound; the sweep must also resolve the decay tail."""
    p = -40.0
    assert sweep_level_dbfs(p) == p + SWEEP_OVER_PROBE_DB
    assert SWEEP_OVER_PROBE_DB > 0


def test_the_level_check_reports_the_level_it_settled_on():
    """Without this the sweep has nothing to scale from -- the value simply was not returned."""
    from corrector import pinknoise as pn
    played = {}

    def play(ch, dbfs, band):
        played[ch] = dbfs
        return dbfs

    def record(ch):
        return -30.0, -80.0            # comfortably above the floor: no laddering

    st = pn.run_level_match([0, 1], play, record)
    assert "probe_dbfs" in st, "the level check did not report the level it used"
    assert st["probe_dbfs"] == pn.START_DBFS
