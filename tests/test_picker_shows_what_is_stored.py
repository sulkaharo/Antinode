"""A device picker must never substitute a different device for the one that is stored.

Reported: "in the mac app when I choose the Antinode pi, it still shows the hifiberry as the
source, and input graphs that list the hifiberry channels show input volume levels for the device
that's most definitely not playing anything".

The selection is stored as a device STRING, so it can name something the current scan does not
list. The lookup ended `, 0)` -- and index 0 on that appliance is the eight-channel DAC8x, so an
unresolvable capture displayed as the DAC and drew eight meters for it.

Showing the wrong device is worse than showing an unknown one: the combo writes what it is showing
on the next edit, so a silent substitution is a repointed programme input waiting to happen.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector.gui_feat_routing import select_stored  # noqa: E402


def _ident(d):
    return d.get("source_device") or d.get("name", "")


#: The appliance's real list, in its real order: the DAC8x first, then the loopback cards, then
#: the named receivers as synthetic entries.
DEVS = [
    {"name": "snd_rpi_hifiberry_dac8x: HiFiBerry DAC8xADC8x (hw:0,0)", "in": 8},
    {"name": "Loopback: PCM (hw:2,1)", "in": 32},
    {"name": "Loopback: PCM (hw:10,1)", "in": 32},
    {"name": "AirPlay (plughw:Loopback,1,6)", "in": 2, "source_device": "plughw:Loopback,1,6"},
    {"name": "TOSLINK (hw:Loopback2,1,1)", "in": 6, "source_device": "hw:Loopback2,1,1"},
]
LABELS = [d["name"] for d in DEVS]


def test_a_stored_device_that_is_listed_is_selected():
    devs, labels, i = select_stored(DEVS, LABELS, "hw:Loopback2,1,1", _ident)
    assert _ident(devs[i]) == "hw:Loopback2,1,1"
    assert len(devs) == len(DEVS), "an entry was added for a device that was already there"


def test_an_unlisted_device_is_NOT_shown_as_the_first_one_in_the_list():
    """The fault. `hw:Loopback2,1` is what was stored before the subdevice was kept."""
    devs, labels, i = select_stored(DEVS, LABELS, "hw:Loopback2,1", _ident)
    assert "hifiberry" not in labels[i].lower(), (
        f"an unresolvable capture device was displayed as {labels[i]!r} -- the picker substituted "
        "the first device in the list, which is the eight-channel DAC")
    assert "hw:Loopback2,1" in labels[i]


def test_an_unlisted_device_says_it_is_not_offered():
    devs, labels, i = select_stored(DEVS, LABELS, "hw:GoneAway,0", _ident)
    assert "not offered" in labels[i], labels[i]
    assert _ident(devs[i]) == "hw:GoneAway,0", (
        "the entry must carry the stored string, or selecting it would rewrite the config")


def test_the_added_entry_does_not_disturb_the_real_ones():
    devs, labels, i = select_stored(DEVS, LABELS, "hw:GoneAway,0", _ident)
    assert devs[:len(DEVS)] == DEVS and labels[:len(LABELS)] == LABELS
    assert i == len(DEVS)


def test_nothing_stored_selects_the_first_device():
    """A fresh routing has no opinion yet, and an "unknown" entry would be noise."""
    _devs, _labels, i = select_stored(DEVS, LABELS, "", _ident)
    assert i == 0


def test_an_empty_scan_does_not_crash():
    devs, labels, i = select_stored([], [], "hw:Loopback2,1,1", _ident)
    assert i == 0 and _ident(devs[0]) == "hw:Loopback2,1,1"
