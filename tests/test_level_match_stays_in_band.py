"""A subwoofer's level is not comparable with a main's, so they are not matched against each other.

Reported on 2026-09-06, calibrating a seven-speaker room: "after the pink noise round, the
calibration says 'error: the level trims did not land'". The appliance's subwoofer trim was found
at **-35.24 dB**, effectively muted, having been driven there one run at a time.

One cause behind both. Each channel is probed in the band it actually radiates -- a sub in
40-120 Hz, a main in 500-2000 -- because a broadband burst sent to a sub says more about the
crossover than about the amplifier. That makes the two readings different QUANTITIES. Pooling them
compared a sub's in-band output against a main's midband output; the sub, being far more efficient
there and helped by room gain, read hot, was cut, read hot again on the next run because
efficiency is not something a trim changes, and was cut again. Once it neared the room's own
low-frequency noise floor a further cut moved the reading by much less than asked, and stage two
correctly reported that the trims had not landed.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector.pinknoise import MAIN_BAND, SUB_BAND, band_for, trims_to_match  # noqa: E402

ROLES = {0: "main", 1: "main", 2: "main", 3: "main", 4: "sub", 5: "main", 6: "main"}


def test_a_sub_reading_hot_in_its_own_band_is_not_cut():
    """The runaway, in one assertion. The sub reads 30 dB above the mains -- in a different band."""
    levels = {0: -40.0, 1: -40.0, 2: -40.0, 3: -40.0, 4: -10.0, 5: -40.0, 6: -40.0}
    trims = trims_to_match(levels, roles=ROLES)
    assert trims[4] == 0.0, (
        f"the subwoofer was trimmed {trims[4]} dB for being loud in a band no main was measured "
        "in; repeated, that is how it reached -35 dB")


def test_the_mains_are_still_matched_to_each_other():
    """The feature must survive the fix: an 8 dB hot channel is still the problem it always was."""
    levels = {0: -40.0, 1: -32.0, 4: -10.0}
    trims = trims_to_match(levels, roles={0: "main", 1: "main", 4: "sub"})
    assert trims[0] == 0.0 and trims[1] == -8.0
    assert trims[4] == 0.0


def test_matching_is_cut_only_within_the_band():
    levels = {0: -30.0, 1: -40.0, 2: -35.0}
    trims = trims_to_match(levels, roles={c: "main" for c in (0, 1, 2)})
    assert all(v <= 0.0 for v in trims.values()), trims
    assert trims[1] == 0.0, "the quietest main is the reference"


def test_several_subs_are_matched_to_EACH_OTHER():
    """Two subwoofers are comparable -- same band, same kind of measurement."""
    levels = {0: -40.0, 4: -10.0, 5: -16.0}
    trims = trims_to_match(levels, roles={0: "main", 4: "sub", 5: "sub"})
    assert trims[4] == -6.0 and trims[5] == 0.0, trims
    assert trims[0] == 0.0


def test_headroom_still_applies_to_every_group():
    levels = {0: -40.0, 1: -40.0, 4: -10.0}
    trims = trims_to_match(levels, roles={0: "main", 1: "main", 4: "sub"}, headroom_db=3.0)
    assert trims[0] == -3.0 and trims[1] == -3.0 and trims[4] == -3.0


def test_no_roles_at_all_behaves_as_one_group():
    """Callers that never had roles keep the old meaning, which was right when all were mains."""
    levels = {0: -40.0, 1: -32.0}
    assert trims_to_match(levels) == {0: 0.0, 1: -8.0}


def test_the_two_bands_really_are_different():
    """If these ever became the same band the pooling would be harmless -- and this test wrong."""
    assert band_for("sub") == SUB_BAND and band_for("main") == MAIN_BAND
    assert SUB_BAND != MAIN_BAND
