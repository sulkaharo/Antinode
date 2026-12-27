"""A microphone reading is the speaker PLUS the room, and near the floor that second term is most
of the number.

Reported, twice: "still getting the trims did not land error", and "the second pink noise sweep
sounded LOWER volume than first, despite first being low already".

One cause. Measured on the appliance by cutting one output a known amount and reading back the
engine's own chain gain to confirm what it really did:

    engine applied                    -9.4 dB
    microphone, raw                   -6.09 dB   -> reported as a trim that did not land
    microphone, floor subtracted      -9.32 dB   -> 0.08 dB from the truth

The 3.3 dB error was not noise and not a fault in the appliance. The room's floor in that band sat
about 8 dB under the burst, so cutting the speaker 10 dB moved the reading into the floor where it
stopped following. Every stage downstream then behaved correctly on a wrong number: `landed()`
reported a real gap, the spread never closed, and the next run cut again -- which is why the level
drifted down a few dB per calibration.
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector.pinknoise import MIN_EXCESS_DB, signal_level_db  # noqa: E402


def _add(sig_db, floor_db):
    """What a microphone reads when a speaker at `sig_db` plays in a room at `floor_db`."""
    return 10.0 * math.log10(10 ** (sig_db / 10.0) + 10 ** (floor_db / 10.0))


def test_it_recovers_the_real_trim_from_the_appliances_own_numbers():
    """The measurement that identified this, replayed."""
    floor = -36.2
    before, after = signal_level_db(-27.85, floor), signal_level_db(-33.94, floor)
    assert abs((after - before) - (-9.4)) < 0.5, (
        f"a known -9.4 dB trim read as {after - before:.2f} dB")
    raw = -33.94 - (-27.85)
    assert abs(raw - (-9.4)) > 3.0, "the raw reading was fine, so this fix is unnecessary"


def test_a_clean_reading_is_barely_touched():
    """Well above the floor the correction must be negligible, or it would move good numbers."""
    got = signal_level_db(_add(-20.0, -50.0), -50.0)
    assert abs(got - (-20.0)) < 0.1, got


def test_the_correction_grows_as_the_floor_is_approached():
    floor = -40.0
    for true_sig in (-20.0, -30.0, -35.0):
        got = signal_level_db(_add(true_sig, floor), floor)
        assert abs(got - true_sig) < 0.5, (true_sig, got)


def test_a_channel_buried_in_the_room_is_refused_rather_than_guessed():
    """Within measurement noise of the floor the difference of two powers is mostly error."""
    floor = -40.0
    assert signal_level_db(floor + MIN_EXCESS_DB - 0.5, floor) == float("-inf")
    assert math.isfinite(signal_level_db(floor + MIN_EXCESS_DB + 0.5, floor))


def test_nonsense_inputs_pass_through_rather_than_raising():
    assert signal_level_db(float("-inf"), -40.0) == float("-inf")
    assert signal_level_db(-20.0, float("-inf")) == -20.0


def test_a_channel_the_room_swallowed_is_reported_not_silently_passed():
    """`landed` skips a reading it cannot use, so "verified" would quietly cover an unchecked one."""
    from corrector import pinknoise as pn
    state = {"levels_db": {0: -20.0, 1: -20.0}, "trims_db": {0: 0.0, 1: -30.0}}

    def play(ch, dbfs, band):
        return dbfs

    def record(ch):
        return (-20.0, -60.0) if ch == 0 else (-59.0, -60.0)   # ch1 is buried

    out = pn.verify_level_match(state, [0, 1], play, record)
    assert out["unverified"] == [1], out.get("unverified")
    assert 1 not in out["gaps"], "a channel that could not be read was called a failed trim"
