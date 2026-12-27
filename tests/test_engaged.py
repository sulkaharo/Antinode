"""The appliance's own answer to "which correction is engaged?".

This existed nowhere. The Pi held a working correction and could not name it, so the remote's
profile picker showed nothing selected no matter what was playing -- and a profile chosen ON the
appliance was forgotten the moment it rebooted, because only the desktop's fully-specified
/api/start was ever remembered.
"""
from __future__ import annotations

import json
import os

import pytest

from corrector import remote


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("corrector.store.home", lambda: str(tmp_path))
    return tmp_path


def test_nothing_engaged_reads_as_nothing_not_as_an_error(home):
    assert remote._load_engaged() == {"profile": "", "mode": ""}


def test_a_selection_survives_the_process(home):
    remote._save_engaged("corrected", "living room")
    assert remote._load_engaged() == {"profile": "living room", "mode": "corrected"}
    # On disk, and readable -- the appliance is meant to be inspectable over ssh.
    with open(os.path.join(home, "engaged.json"), encoding="utf-8") as fh:
        assert json.load(fh)["profile"] == "living room"


def test_stopping_changes_the_mode_and_keeps_the_choice(home):
    """The user paused; they did not un-choose their correction.

    Clearing the name here would empty the remote's picker every time anyone pressed Stop or
    Passthrough, which is exactly the "nothing is selected" symptom this file exists for.
    """
    remote._save_engaged("corrected", "living room")
    remote._save_engaged("passthrough")
    assert remote._load_engaged() == {"profile": "living room", "mode": "passthrough"}
    remote._save_engaged("")
    assert remote._load_engaged() == {"profile": "living room", "mode": ""}


def test_a_selection_can_be_replaced(home):
    remote._save_engaged("corrected", "old")
    remote._save_engaged("corrected", "new")
    assert remote._load_engaged()["profile"] == "new"


def test_unreadable_state_is_not_fatal(home):
    """An appliance with a truncated file must still play, and still answer the question."""
    with open(os.path.join(home, "engaged.json"), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert remote._load_engaged() == {"profile": "", "mode": ""}


def test_the_remote_page_offers_a_way_back_to_corrected():
    """A dropdown alone cannot re-engage a correction.

    Re-choosing the option that is already selected fires no `change` event, so after Stop or
    Passthrough there was no way back to Corrected from the remote at all -- the only route was
    to pick a different profile and then pick the right one again.
    """
    page = remote.PAGE
    assert "id=\"bCorr\"" in page and "corrected()" in page, "the remote needs a Corrected button"
    assert "/api/play" in page
    # The SERVER decides what is selected. A page-local variable cannot survive a reload, which
    # is why a freshly-opened remote showed no selection even while corrected audio was playing.
    assert "s.profile" in page, "the picker must be driven by the appliance's engaged profile"


def test_the_live_spectrum_is_readable():
    """Axes, and a range the signal actually fits in.

    monitor._norm subtracts the 200-2000 Hz median, so these are RELATIVE dB centred on zero and
    real programme runs well above it -- a measured frame peaked at +38. The old mapping put 0 dB
    at the top of the canvas, so every band at or above the midband median was flattened against
    the ceiling.
    """
    page = remote.PAGE
    assert "DB_TOP" in page and "DB_BOT" in page
    top = int(page.split("DB_TOP=")[1].split(",")[0])
    bot = int(page.split("DB_BOT=")[1].split(";")[0])
    assert top > 0, "0 dB must not be the ceiling: programme sits above the midband median"
    assert bot < -24 and top - bot >= 48, "needs enough range to show a real spectrum"
    # Both axes labelled, and the frequency ticks placed via the grid the first frame carries --
    # the trace is one point per log-spaced band, so index alone is not a frequency.
    assert "F_TICKS" in page and "xOfFreq" in page
    assert "'20k'" in page and "'1k'" in page


def test_verify_shows_level_beside_decay():
    """Decay alone is not a verdict.

    A mode can be stopped from ringing by removing it, and below ~50 Hz in a small room the
    modes largely ARE the bass. The mode-null stage scored well on decay (-15% median) while
    taking 11 dB of level off 36 Hz, and nothing in the app computed the second number -- the
    detector was Sulka comparing against Dirac by ear: "substantially more bass on the very
    low frequencies".
    """
    page_src = __import__("inspect").getsource(
        __import__("corrector.gui_feat_correct", fromlist=["x"]))
    assert "level" in page_src and "Modal decay at the seat" in page_src
    assert "lvl < -3.0" in page_src, "a real level loss must be called out, not just shown"
