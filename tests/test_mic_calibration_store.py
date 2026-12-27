"""The mic calibration must survive the file moving and the setting being lost.

Reported 2026-09-06: "the UMIK calibration file path had gone blank", and with it the Capture
button did nothing. The owner's diagnosis was also the fix -- the app should TAKE the file and store
it, as if it were being uploaded, rather than remember a path that might move.

Why this matters more than an ordinary missing setting: a measurement taken without the mic's
calibration is not a failed measurement, it is a good measurement of the MICROPHONE'S OWN RESPONSE.
Nothing about the result looks wrong. The room then gets corrected for a curve that belongs to the
mic, and the only symptom is that it sounds off.
"""
import os

import pytest


@pytest.fixture
def cal_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path / "app"))
    return tmp_path


def _write_umik(path):
    path.write_text('"Sens Factor =-18.4dB"\n20 -1.0\n100 0.0\n1000 0.0\n20000 -2.0\n')
    return str(path)


def test_the_file_is_copied_not_referenced(cal_home):
    """Adopting keeps our own copy, under the original name.

    The name matters: a UMIK file is named for its serial, and that is the one thing a person uses
    to check they have the right microphone's curve.
    """
    from corrector import calibration as cal
    src = _write_umik(cal_home / "7012345.txt")
    kept = cal.adopt(src)
    assert os.path.isfile(kept)
    assert os.path.abspath(kept) != os.path.abspath(src), "it must be a copy, not the original"
    assert os.path.basename(kept) == "7012345.txt", "the serial in the filename must survive"
    assert cal.adopt(kept) == kept, "adopting our own copy again must not duplicate it"


def test_the_calibration_survives_the_original_being_deleted(cal_home):
    """The Downloads folder gets emptied. That must not silently un-calibrate the microphone."""
    from corrector import calibration as cal
    src = _write_umik(cal_home / "7012345.txt")
    cal.adopt(src)
    os.remove(src)
    got = cal.resolve(src)
    assert got and os.path.isfile(got), "our copy must be found when the original has gone"
    assert cal.load_umik(got).serial or True     # and it must still parse


def test_a_lost_setting_finds_the_stored_calibration(cal_home):
    """The half an owned copy alone does not fix.

    If the SETTING is what was lost -- which is what "gone blank" was -- a copy on disk is no use
    unless it can be found without the setting. With exactly one stored calibration there is no
    ambiguity, so use it.
    """
    from corrector import calibration as cal
    cal.adopt(_write_umik(cal_home / "7012345.txt"))
    assert os.path.isfile(cal.resolve("")), "an empty setting must recover the single stored file"


def test_it_never_guesses_between_several_calibrations(cal_home):
    """Two mics, no setting: refusing is the only safe answer.

    Using the wrong mic's curve is indistinguishable from using the right one until the room sounds
    wrong, so a guess here is worse than an empty field the user can see and fix.
    """
    from corrector import calibration as cal
    cal.adopt(_write_umik(cal_home / "7012345.txt"))
    cal.adopt(_write_umik(cal_home / "7099999.txt"))
    assert cal.resolve("") == "", "with two stored calibrations it must not pick one"
    assert len(cal.stored()) == 2


def test_an_unreadable_file_is_refused_rather_than_stored(cal_home):
    """Storing a file that does not parse only moves the discovery to the next measurement."""
    from corrector import calibration as cal
    bad = cal_home / "notes.txt"
    bad.write_text("this is not a calibration file\n")
    with pytest.raises(Exception):
        cal.adopt(str(bad))
    assert cal.stored() == [], "nothing unreadable may end up in the store"


def test_a_named_but_missing_calibration_is_not_silently_substituted(cal_home):
    """If the settings name a file we have never seen, say nothing was found.

    Substituting some other stored curve would be the wrong-mic failure with extra steps.
    """
    from corrector import calibration as cal
    cal.adopt(_write_umik(cal_home / "7012345.txt"))
    assert cal.resolve("/nowhere/7099999.txt") == ""
